"""A quest's queued job nobody can use any more is cancelled, with its reason, when its quest queues
jobs or lands (`retire`, `superseded`; docs/v3/superseded-cancel.md). Detent msg-110: "superseded
jobs should automatically be canceled; we never want to waste resources". Running jobs, jobs with
no quest, deferred landing checks and jobs another quest asked for are never cancelled."""

from __future__ import annotations

import re

import harness  # noqa: F401  # first: it puts the tools' directory on sys.path
from harness import CampaignCase


class Superseded(CampaignCase):
    """Quest fix (criterion A1) with its jobs queued --after a running gate that has no quest, so
    they stay queued until the test touches `go`."""

    def setUp(self) -> None:
        super().setUp()
        self.base = self.git(self.home, "rev-parse", "HEAD")
        self.fix = self.started("fix", files="app.py,lib/**")
        brief = self.home / ".campaign/demo/quests/fix.md"
        brief.write_text(brief.read_text().replace("None in this test.", "- A1 prints two: a probe"))
        self.git(self.home, "commit", "-qam", "criteria")
        self.c1 = self.commit(self.fix, {"app.py": "print(2)\n"}, "the fix")
        self.go = self.root / "go"
        self.gate = self.submit(self.fix, "--", f"while [ ! -e {self.go} ]; do sleep 0.1; done")
        self.wait_until(lambda: self.job(self.gate)["state"] == "running")

    def tearDown(self) -> None:
        for f in (self.go, self.root / "hold"):  # the held jobs end before the harness removes the root
            f.touch()
        super().tearDown()

    def queued(self, *args: str, cwd: str = "") -> str:
        """A job of quest fix (unless ARGS name another) queued --after the gate."""
        quest = () if "--quest" in args else ("--quest", "fix")
        return self.submit(self.fix if not cwd else self.wt(cwd), *quest, "--after", self.gate, *args)

    def tick(self, *args: str) -> str:
        """Fix queues one more job, so the tool looks at its queued ones; returns what it said."""
        r = self.ok(self.fix, "job", "submit", "--quest", "fix", "--after", self.gate, *args, "--", "true tick")
        return r.text

    def note(self, jid: str) -> str:
        return str(self.job(jid).get("note", ""))

    def assert_queued(self, *ids: str) -> None:
        for jid in ids:
            self.assertEqual(self.job(jid)["state"], "queued", f"{jid} was cancelled: {self.note(jid)}")

    def assert_cancelled(self, jid: str, reason: str) -> None:
        self.assertEqual((self.job(jid)["state"], self.note(jid)), ("cancelled", reason))

    # A1

    def test_a_head_move_cancels_the_quests_older_queued_jobs(self) -> None:
        probe = self.queued("--for", "A1", "--what", "A1 probe", "--", "python3 app.py")
        scratch = self.queued("--what", "scratch run", "--", "true scratch")
        c2 = self.commit(self.fix, {"app.py": "print(22)\n"})
        r = self.ok(
            self.fix,
            "job",
            "submit",
            "--quest",
            "fix",
            "--for",
            "A1",
            "--what",
            "A1 probe",
            "--after",
            self.gate,
            "--",
            "python3 app.py",
        )
        new = r.out.split()[0]
        self.assert_cancelled(probe, f"superseded by {new}")
        self.assert_cancelled(scratch, f"fix's head moved to {c2[:12]}")
        self.assertIn(f"superseded {probe} (A1 probe): cancelled, superseded by {new}", r.err)
        self.assertIn("campaign: cancelled 2 queued jobs no quest can use any more", r.err)
        self.assertEqual(r.out.split(), [new], "a cancel line on stdout breaks a script that captures the id")
        self.assert_queued(new)

    def test_a_head_move_that_keeps_the_code_keeps_them(self) -> None:
        """Documentation and the journal move the head without moving the code its result counts at."""
        probe = self.queued("--for", "A1", "--", "python3 app.py")
        self.commit(self.fix, {"README.md": "notes\n", ".campaign/demo/journal/fix.md": "State: working\n"})
        self.assertNotIn("superseded", self.tick())
        self.assert_queued(probe)

    def test_an_evidence_row_keeps_the_job_it_cites(self) -> None:
        cited = self.queued("--for", "A1", "--", "python3 app.py")
        other = self.queued("--for", "A1", "--", "python3 app.py --again")
        rel = ".campaign/demo/journal/fix.md"
        journal = re.sub(
            r"^## Evidence\n", f"## Evidence\n\n| A1 | {cited} |\n", (self.fix / rel).read_text(), flags=re.M
        )
        c2 = self.commit(self.fix, {"app.py": "print(22)\n", rel: journal})
        self.tick()
        self.assert_queued(cited)
        self.assert_cancelled(other, f"fix's head moved to {c2[:12]}")

    def test_a_fails_without_job_is_kept_while_its_mutation_holds(self) -> None:
        """Evidence's own rule (`mutant_moved`): a mutant goes once the code it reverts changes; a run
        at main's code, the reference the fix is measured against, stays."""
        self.git(self.fix, "checkout", "-q", "--detach")
        mutant = self.commit(self.fix, {"app.py": "print(1)\n"}, "revert the fix")
        self.git(self.fix, "checkout", "-q", "quest/demo/fix")
        test = ("--for", "A1", "--fails-without", "--", "python3 app.py")
        reverted = self.queued("--commit", mutant, *test)
        reference = self.queued(
            "--commit", self.base, *test[:-1], "python3 app.py --reference"
        )  # the mutant's tree is main's
        self.commit(self.fix, {"lib/util.py": "X = 2\n"}, "elsewhere")
        self.tick()
        self.assert_queued(reverted, reference)
        c3 = self.commit(self.fix, {"app.py": "print(3)\n"}, "the code the mutant reverts")
        self.tick("--what", "tick 2")
        self.assert_cancelled(reverted, f"the code its mutation reverts, or its test, changed by {c3[:12]} (app.py)")
        self.assert_queued(reference)

    # A2

    def test_a_running_job_is_never_cancelled(self) -> None:
        hold = self.root / "hold"
        busy = self.submit(
            self.fix,
            "--quest",
            "fix",
            "--for",
            "A1",
            "--what",
            "A1 soak",
            "--",
            f"while [ ! -e {hold} ]; do sleep 0.1; done",
        )
        self.wait_until(lambda: self.job(busy)["state"] == "running")
        self.commit(self.fix, {"app.py": "print(22)\n"})
        out = self.ok(
            self.fix,
            "job",
            "submit",
            "--quest",
            "fix",
            "--for",
            "A1",
            "--what",
            "A1 soak",
            "--after",
            self.gate,
            "--",
            "true soak",
        ).text
        self.assertNotIn(busy, out)
        self.assertEqual(self.job(busy)["state"], "running")
        self.assertFalse((self.root / "jobs" / busy / "cancel").exists(), "a running job was told to stop")

    def test_a_job_another_quest_asked_for_is_kept(self) -> None:
        """A reused job serves every submitter: quest other's submit was handed fix's queued job."""
        self.started("other", files="docs/**")
        mine = self.queued("--commit", self.c1, "--", "python3 app.py")
        theirs = self.queued("--quest", "other", "--commit", self.c1, "--", "python3 app.py", cwd="other")
        self.assertEqual(theirs, mine)
        self.assertTrue(any((self.root / "jobs" / mine / "askers").iterdir()), "the reuse was not recorded")
        alone = self.queued("--commit", self.c1, "--", "python3 app.py --alone")
        c2 = self.commit(self.fix, {"app.py": "print(22)\n"})
        self.tick()
        self.assert_queued(mine)
        self.assert_cancelled(alone, f"fix's head moved to {c2[:12]}")

    def test_a_job_with_no_quest_is_never_cancelled(self) -> None:
        """The lead's 2026-12-07 ruling: a job no quest queued (a backlog submit, a sampler, an
        experiment) is never cancelled, nor a quest's job a submit with no quest was handed."""
        free = self.submit(self.fix, "--after", self.gate, "--", "true experiment")
        mine = self.queued("--commit", self.c1, "--", "python3 app.py")
        self.assertEqual(
            self.submit(self.home, "--commit", self.c1, "--after", self.gate, "--", "python3 app.py"), mine
        )
        self.commit(self.fix, {"app.py": "print(22)\n"})
        self.tick()
        self.assert_queued(free, mine)


class Landing(CampaignCase):
    """Quest ship lands while jobs it queued wait behind a running gate on the one light slot."""

    def setUp(self) -> None:
        super().setUp()
        self.env["CAMPAIGN_LIGHT_JOBS"] = "1"
        self.ship = self.started("ship", files="lib/**", later="soak=python3 app.py --soak")
        self.commit(self.ship, {"lib/util.py": "X = 2\n"})
        self.verified("ship")
        self.go = self.root / "go"
        self.gate = self.submit(self.home, "--", f"while [ ! -e {self.go} ]; do sleep 0.1; done")
        self.wait_until(lambda: self.job(self.gate)["state"] == "running")

    def test_landing_cancels_the_quests_queued_jobs_but_its_deferred_checks(self) -> None:
        leftover = self.submit(self.ship, "--quest", "ship", "--after", self.gate, "--", "true leftover")
        out = self.ok(self.home, "verify", "ship", "--all").out
        soak = next(x.split()[1] for x in out.splitlines() if x.startswith("soak"))
        self.assertEqual(self.job(soak)["state"], "queued")
        free = self.submit(self.home, "--after", self.gate, "--", "true experiment")
        r = self.ok(self.home, "land", "ship")
        self.assert_cancelled(leftover, "quest landed")
        self.assertIn(f"superseded {leftover} (true leftover at ", r.err)
        self.assertIn("): cancelled, quest landed\ncampaign: cancelled 1 queued job no quest can use any more", r.err)
        for jid in (soak, free):
            self.assertEqual(self.job(jid)["state"], "queued", f"{jid} was cancelled at landing")
        landed = ("--quest", "ship", "--commit", "main", "--after", self.gate)  # its branch is gone
        after = self.submit(self.home, *landed, "--", "true after landing")
        self.submit(self.home, *landed, "--", "true one more")
        self.assertEqual(self.job(after)["state"], "queued", "a job asked for after landing was cancelled")

    def tearDown(self) -> None:
        self.go.touch()
        super().tearDown()

    def assert_cancelled(self, jid: str, reason: str) -> None:
        state = self.job(jid)
        self.assertEqual((state["state"], state.get("note")), ("cancelled", reason))
