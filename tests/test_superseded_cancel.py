"""A quest's queued job nobody can use any more is cancelled, with its reason, when its quest queues
jobs or lands (`retire`, `superseded`; docs/v3/superseded-cancel.md). Detent msg-110: "superseded
jobs should automatically be canceled; we never want to waste resources". Running jobs, jobs with
no quest, deferred landing checks and jobs another quest asked for are never cancelled."""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import threading
import time
import unittest
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from unittest import mock

import harness  # noqa: F401  # first: it puts the tools' directory on sys.path
from harness import CampaignCase, campaign_module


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

    def commit(self, repo: Path, files: dict[str, str], message: str = "change") -> str:
        time.sleep(1 - time.time() % 1)  # a second after the jobs queued before it: `ran_at` tells them apart
        return super().commit(repo, files, message)

    @contextlib.contextmanager
    def tool(self) -> Iterator[tuple[Any, Any]]:
        """The campaign tool, in this process, run from the home: (its module, the campaign)."""
        with mock.patch.dict(os.environ, dict(self.env, CAMPAIGN="demo"), clear=True):
            cwd = os.getcwd()
            os.chdir(self.home)
            try:
                tool = campaign_module()
                yield tool, tool.campaign.find_campaign(self.home)
            finally:
                os.chdir(cwd)

    def retire(self, hook: Callable[[Any, Any, dict[str, Any], str], None]) -> list[tuple[str, str]]:
        """Fix's `retire`, run here, HOOK called after each `superseded` verdict."""
        with self.tool() as (tool, c):
            real = tool.jobcmds.superseded

            def judged(job: dict[str, Any], *a: Any, **k: Any) -> str:
                why = str(real(job, *a, **k))
                hook(tool, c, job, why)
                return why

            with mock.patch.object(tool.jobcmds, "superseded", judged):
                return list(tool.jobcmds.retire(c, [(c.ident, "fix")]))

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

    def test_a_job_queued_behind_the_head_on_purpose_is_kept(self) -> None:
        """Review C1: the head did not move after this job was queued at round 1's commit (an A/B side,
        a bisect step, a reviewer's run at the reviewed commit); the next submit keeps it."""
        c2 = self.commit(self.fix, {"app.py": "print(22)\n"}, "round 2")
        side = self.queued("--commit", self.c1, "--what", "A/B: round 1 side", "--", "python3 app.py")
        scratch = self.queued("--commit", self.c1, "--", "true scratch")  # queued before the next move
        self.queued("--what", "A/B: round 2 side", "--", "python3 app.py --b")
        self.assert_queued(side, scratch)
        c3 = self.commit(self.fix, {"app.py": "print(3)\n"}, "round 3")
        self.tick()
        self.assert_queued(side, scratch)  # still behind c2, where it was asked for
        self.assertNotEqual(c2, c3)

    def test_a_job_queued_at_the_head_goes_once_the_head_moves(self) -> None:
        """C1's other side: a job asked for at the head is judged from there."""
        c2 = self.commit(self.fix, {"app.py": "print(22)\n"}, "round 2")
        at_head = self.queued("--", "true at the head")
        c3 = self.commit(self.fix, {"app.py": "print(3)\n"}, "round 3")
        self.tick()
        self.assert_cancelled(at_head, f"fix's head moved to {c3[:12]}")
        self.assertNotEqual(c2, c3)

    # A2

    def test_an_asker_recorded_while_retire_judges_keeps_the_job(self) -> None:
        """Review C2: quest other's submit is handed fix's job after `retire` judged it superseded and
        before it claimed it; retire reads the askers again once claimed and keeps it."""
        self.started("other", files="docs/**")
        mine = self.queued("--commit", self.c1, "--", "python3 app.py")
        alone = self.queued("--commit", self.c1, "--", "true alone")
        self.commit(self.fix, {"app.py": "print(22)\n"})

        def hand(tool: Any, c: Any, job: dict[str, Any], why: str) -> None:
            if job["id"] == mine and why:
                tool.jobs.ask(mine, c.ident, "other")

        done = self.retire(hand)
        self.assert_queued(mine)
        self.assertEqual([jid for jid, _ in done], [alone])
        self.assertFalse((self.root / "jobs" / mine / "claim").exists(), "the kept job is still claimed")

    def handed_while_retiring(self, verdict: Callable[[Any, dict[str, Any], dict[str, Any]], None]) -> tuple[str, str]:
        """Quest other submits fix's job while a retire holds its claim to cancel it; VERDICT(tool, job,
        token) is that retire's, a second later. Returns (fix's job, the id other's submit printed)."""
        self.started("other", files="docs/**")
        mine = self.queued("--commit", self.c1, "--", "python3 app.py")
        printed: list[str] = []
        with self.tool() as (tool, _):
            job = tool.jobs.load_job(self.root / "jobs" / mine)
            self.assertTrue(tool.jobs.claim(job, retiring=True))
            token = tool.jobs.load_job(job["dir"])["state"]
            args = ("--quest", "other", "--commit", self.c1, "--", "python3 app.py")
            other = threading.Thread(target=lambda: printed.append(self.queued(*args, cwd="other")))
            other.start()
            time.sleep(1)
            self.assertTrue(other.is_alive(), "the submit did not wait for the retire's verdict")
            verdict(tool, job, token)
            other.join(60)
        return mine, printed[0]

    def test_a_submit_handed_a_job_being_retired_gets_it_when_retire_keeps_it(self) -> None:
        """C2's other side, and review R2-4: the submit asks first, then waits for retire's verdict; a
        kept job is handed, not twinned."""
        mine, theirs = self.handed_while_retiring(lambda tool, job, token: tool.jobs.unclaim(job, token))
        self.assertEqual(theirs, mine)
        self.assert_queued(mine)
        askers = [json.loads(f.read_text())[1] for f in (self.root / "jobs" / mine / "askers").iterdir()]
        self.assertEqual(askers, ["other"], "the submit's ask was not recorded")

    def test_a_submit_handed_a_job_retire_cancels_queues_its_own(self) -> None:
        def cancel(tool: Any, job: dict[str, Any], token: dict[str, Any]) -> None:
            self.assertTrue(tool.jobs.claim_holds(job, token))
            tool.jobs.finish(tool.jobs.load_job(job["dir"]), -1, "cancelled", note="superseded")

        mine, theirs = self.handed_while_retiring(cancel)
        self.assertNotEqual(theirs, mine)
        self.assert_queued(theirs)

    def test_an_evidence_row_written_while_retire_judges_keeps_the_job(self) -> None:
        """Review R2-5: the second verdict reads the Evidence section afresh."""
        mine = self.queued("--commit", self.c1, "--", "true cited")
        self.commit(self.fix, {"app.py": "print(22)\n"})
        journal = self.fix / ".campaign/demo/journal/fix.md"
        calls: list[str] = []

        def cite(tool: Any, c: Any, job: dict[str, Any], why: str) -> None:
            calls.append(job["id"])
            if job["id"] == mine and why and calls.count(mine) == 1:
                journal.write_text(
                    re.sub(r"^## Evidence\n", f"## Evidence\n\n| A1 | {mine} |\n", journal.read_text(), flags=re.M)
                )

        self.assertEqual(self.retire(cite), [])
        self.assert_queued(mine)

    def slow_retire(self, mine: str, *, ask: bool) -> list[tuple[str, str]]:
        """Review R2a/R2b: fix's retire, whose second verdict on MINE comes only after the reaper took
        its claim for dead (as it may past the stale limit, a holder it cannot see) and a worker started
        MINE; with ASK, an asker appeared meanwhile."""
        calls: list[str] = []

        def dead(_pid: int) -> bool:
            return False

        def reaped(tool: Any, c: Any, job: dict[str, Any], why: str) -> None:
            calls.append(job["id"])
            if job["id"] != mine or calls.count(mine) != 2:
                return
            beat = self.root / "jobs" / mine / "heartbeat"
            os.utime(beat, (time.time() - 3600, time.time() - 3600))
            with mock.patch.object(tool.runner, "alive", dead):
                tool.runner.reap()
            self.go.touch()
            self.wait_until(lambda: bool(self.job(mine).get("runner")), timeout=60)
            if ask:
                tool.jobs.ask(mine, c.ident, "other")

        return self.retire(reaped)

    def assert_started_once(self, mine: str) -> None:
        state = self.job(mine)
        self.assertEqual((state["state"], state["attempt"]), ("running", 2), state)
        self.assertTrue((self.root / "jobs" / mine / "claim").exists(), "the running attempt lost its claim")
        self.wait_until(lambda: self.job(mine)["state"] != "running", timeout=60)
        self.assertEqual((self.job(mine)["state"], self.job(mine)["attempt"]), ("done", 2), "a second runner ran it")

    def test_a_slow_verdict_never_cancels_a_job_a_worker_started(self) -> None:
        """Review R2a: the cancel is fenced on retire's own claim."""
        mine = self.queued("--commit", self.c1, "--", "sleep 5; python3 app.py")
        self.commit(self.fix, {"app.py": "print(22)\n"})
        self.assertEqual(self.slow_retire(mine, ask=False), [])
        self.assert_started_once(mine)

    def test_a_slow_keep_never_requeues_a_job_a_worker_started(self) -> None:
        """Review R2b: unclaim is fenced on retire's own claim."""
        self.started("other", files="docs/**")
        mine = self.queued("--commit", self.c1, "--", "sleep 5; python3 app.py")
        self.commit(self.fix, {"app.py": "print(22)\n"})
        self.assertEqual(self.slow_retire(mine, ask=True), [])
        self.assert_started_once(mine)

    def test_the_reaper_leaves_a_live_retires_claim(self) -> None:
        """Review R2-2: past the stale limit, a claim to cancel whose holder runs stays; a dead holder's
        is requeued (R2-3: one unstarted attempt)."""
        mine = self.queued("--commit", self.c1, "--", "python3 app.py")
        beat = self.root / "jobs" / mine / "heartbeat"
        with self.tool() as (tool, _):
            job = tool.jobs.load_job(self.root / "jobs" / mine)
            self.assertTrue(tool.jobs.claim(job, retiring=True))
            os.utime(beat, (time.time() - 3600, time.time() - 3600))
            tool.runner.reap()
            self.assertEqual(self.job(mine)["retiring"], os.getpid())
            gone = subprocess.Popen(["true"])
            gone.wait()
            state = self.root / "jobs" / mine / "state.json"
            state.write_text(json.dumps({**self.job(mine), "retiring": gone.pid}))
            tool.runner.reap()
        self.assertEqual((self.job(mine)["state"], self.job(mine)["attempt"]), ("queued", 2))

    def shared(self) -> str:
        """Fix's job at c1, handed to quest other's identical submit."""
        self.started("other", files="docs/**")
        mine = self.queued("--commit", self.c1, "--", "python3 app.py")
        self.assertEqual(
            self.queued("--quest", "other", "--commit", self.c1, "--", "python3 app.py", cwd="other"), mine
        )
        return mine

    @unittest.skipIf(os.geteuid() == 0, "root reads a directory of mode 000")
    def test_an_unreadable_askers_record_keeps_the_job(self) -> None:
        """Review C3: when the tool cannot tell who asked, it keeps the job."""
        mine = self.shared()
        folder = self.root / "jobs" / mine / "askers"
        folder.chmod(0)
        try:
            self.commit(self.fix, {"app.py": "print(22)\n"})
            self.tick()
            self.assert_queued(mine)
        finally:
            folder.chmod(0o755)

    def test_a_corrupt_askers_file_keeps_the_job(self) -> None:
        mine = self.shared()
        files = list((self.root / "jobs" / mine / "askers").iterdir())
        self.commit(self.fix, {"app.py": "print(22)\n"})
        for n, text in enumerate(['["', '{"campaign": "demo"}', '["demo", "other", "extra"]']):
            for f in files:
                f.write_text(text)
            self.tick("--what", f"tick {n}")  # never raises out of the submit
            self.assert_queued(mine)

    def test_a_long_job_is_never_cancelled(self) -> None:
        """The lead's ruling on review N2: a --long job is deferred, like a deferred landing check."""
        soak = self.queued("--long", "an overnight soak", "--minutes", "90", "--", "true soak")
        self.commit(self.fix, {"app.py": "print(22)\n"})
        self.tick()
        self.assert_queued(soak)

    def test_retire_touches_only_its_own_campaigns_jobs(self) -> None:
        """The lead's ruling on review N1: campaign two's job, tagged for fix, is never demo's to cancel,
        whatever its askers say."""
        self.ok(self.home, "init", "--name", "two")
        demo = self.env
        self.env = dict(demo, CAMPAIGN="two")
        self.ok(self.home, "new", "qb", "--title", "qb", "--risk", "low", "--check", "unit=python3 app.py")
        self.ok(self.home, "start", "qb")
        theirs = self.submit(
            self.root / "app-wt" / "two" / "qb",
            "--quest",
            "qb",
            "--commit",
            self.c1,
            "--after",
            self.gate,
            "--",
            "python3 app.py",
        )
        self.env = demo
        self.assertEqual(self.queued("--for", "A1", "--commit", self.c1, "--", "python3 app.py"), theirs)
        mine = self.queued("--", "true mine")

        def gone(*_a: Any, **_k: Any) -> str:
            return "gone"

        with self.tool() as (tool, c), mock.patch.object(tool.jobcmds, "superseded", gone):
            done = tool.jobcmds.retire(c, [(c.ident, "fix")])
        self.assertEqual(done, [(mine, "gone")])
        self.assert_queued(theirs)

    def test_a_head_git_cannot_read_keeps_the_job(self) -> None:
        """The lead's ruling on review N4: a git error reading the head keeps the job."""
        mine = self.queued("--", "true mine")
        c2 = self.commit(self.fix, {"app.py": "print(22)\n"})
        tree = self.git(self.fix, "rev-parse", f"{c2}^{{tree}}")
        objects = Path(self.git(self.fix, "rev-parse", "--path-format=absolute", "--git-common-dir")) / "objects"
        (objects / tree[:2] / tree[2:]).unlink()
        with self.tool() as (tool, c):
            job = tool.jobs.load_job(self.root / "jobs" / mine)
            self.assertEqual(tool.jobcmds.done_with(job, (c.ident, "fix"), c, {(c.ident, "fix"): set()}), "")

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

    def test_a_recorded_landing_cancels_the_quests_queued_jobs(self) -> None:
        """The lead's ruling on review N3: `land --record` retires after the landing is saved."""
        leftover = self.submit(self.ship, "--quest", "ship", "--after", self.gate, "--", "true leftover")
        head = self.git(self.ship, "rev-parse", "HEAD")
        self.git(self.home, "merge", "-q", "--no-ff", "-m", "by hand", head)
        r = self.ok(self.home, "land", "ship", "--record", head, "--reason", "merged by hand")
        self.assert_cancelled(leftover, "quest landed")
        self.assertIn(f"ship: recorded {head[:12]}", r.out)

    def tearDown(self) -> None:
        self.go.touch()
        super().tearDown()

    def assert_cancelled(self, jid: str, reason: str) -> None:
        state = self.job(jid)
        self.assertEqual((state["state"], state.get("note")), ("cancelled", reason))
