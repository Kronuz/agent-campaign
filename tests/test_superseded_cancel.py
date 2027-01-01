"""A quest's queued job nobody can use any more is cancelled, with its reason, by the worker within a
tick of the move that makes it so (`worker.cancel_superseded`, `superseded`; docs/v3/superseded-
cancel.md). Detent msg-110: "superseded jobs should automatically be canceled; we never want to
waste resources". Running jobs, jobs with no quest, deferred landing checks and jobs another quest
asked for are never cancelled."""

from __future__ import annotations

import contextlib
import json
import os
import re
import signal
import time
import unittest
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from unittest import mock

import harness  # noqa: F401  # first: it puts the tools' directory on sys.path
from harness import CampaignCase, Result, campaign_module


@contextlib.contextmanager
def in_process(case: CampaignCase) -> Iterator[tuple[Any, Any]]:
    """The campaign tool, in this process, run from CASE's home: (its module, the campaign)."""
    with mock.patch.dict(os.environ, dict(case.env, CAMPAIGN="demo"), clear=True):
        cwd = os.getcwd()
        os.chdir(case.home)
        try:
            tool = campaign_module()
            yield tool, tool.campaign.find_campaign(case.home)
        finally:
            os.chdir(cwd)


class Superseded(CampaignCase):
    """Quest fix (criterion A1) with its jobs queued --after a running gate that has no quest, so
    they stay queued until the test touches `go`."""

    def setUp(self) -> None:
        super().setUp()
        self.base = self.git(self.home, "rev-parse", "HEAD")
        self.fix = self.started("fix", files="app.py,lib/**")
        brief = self.records / ".campaign/demo/quests/fix.md"
        brief.write_text(brief.read_text().replace("None in this test.", "- A1 prints two: a probe"))
        self.git(self.records, "commit", "-qam", "criteria")
        self.c1 = self.commit(self.fix, {"app.py": "print(2)\n"}, "the fix")
        self.go = self.root / "go"
        self.gate = self.submit(self.fix, "--", f"while [ ! -e {self.go} ]; do sleep 0.1; done")
        self.wait_until(lambda: self.job(self.gate)["state"] == "running")

    def tearDown(self) -> None:
        for f in (self.go, self.root / "hold"):  # the held jobs end before the harness removes the root
            f.touch()
        super().tearDown()

    dated = 0  # the newest commit's date: a job queued after it is dated from that second on

    def commit(self, repo: Path, files: dict[str, str], message: str = "change", after: float = 0.0) -> str:
        """Dated a second after every job queued and every ask recorded before it, so `ran_at` tells
        them apart."""
        jobs = self.root / "jobs"
        queued = [self.submitted(d.name) for d in jobs.glob("*") if (d / "spec.json").exists()]
        asked = [float(json.loads(f.read_text())[-1]) for f in jobs.glob("*/askers/[!.]*")]
        newest = max([*queued, *asked], default=after)
        sha = super().commit(repo, files, message, after=max(after, newest))
        self.dated = int(self.git(repo, "log", "-1", "--format=%ct", sha))
        return sha

    def run_cli(self, cwd: Path, *args: str, timeout: float = 120) -> Result:
        """The tool; a job it queued, or an ask it recorded (`jobs.ask`), in a second before the newest
        commit's date is dated in that second, as it came after that commit."""
        jobs = self.root / "jobs"
        before = {d.name for d in jobs.glob("*")}
        asks = {f: f.read_text() for f in jobs.glob("*/askers/[!.]*")}
        r = super().run_cli(cwd, *args, timeout=timeout)
        for d in sorted(jobs.glob("*")):
            if d.name not in before and (d / "spec.json").exists() and self.submitted(d.name) < self.dated:
                self.queued_at(d.name, self.dated + 0.5)
        for f in jobs.glob("*/askers/[!.]*"):
            if asks.get(f) != (text := f.read_text()) and (rec := json.loads(text))[-1] < self.dated:
                f.write_text(json.dumps([*rec[:-1], self.dated + 0.5]))
        return r

    def staged(self, files: dict[str, str]) -> str:
        """A commit on fix's line that its branch does not hold yet (`advance` moves it there)."""
        self.git(self.fix, "checkout", "-q", "--detach")
        sha = self.commit(self.fix, files)
        self.git(self.fix, "checkout", "-q", "quest/demo/fix")
        return sha

    def advance(self, sha: str) -> None:
        self.git(self.fix, "merge", "-q", "--ff-only", sha)

    def stop_worker(self) -> None:
        """Stops the worker between ticks, so the test drives `cancel_superseded` itself. No command
        may run after it: one would start another worker, as a job is queued."""
        home = self.root / "jobs" / ".worker"
        os.kill(int((home / "pid").read_text()), signal.SIGTERM)
        self.wait_until(lambda: not home.exists())

    def tool(self) -> contextlib.AbstractContextManager[tuple[Any, Any]]:
        return in_process(self)

    def queued(self, *args: str, cwd: str = "") -> str:
        """A job of quest fix (unless ARGS name another) queued --after the gate."""
        quest = () if "--quest" in args else ("--quest", "fix")
        return self.submit(self.fix if not cwd else self.wt(cwd), *quest, "--after", self.gate, *args)

    def note(self, jid: str) -> str:
        return str(self.job(jid).get("note", ""))

    def assert_queued(self, *ids: str) -> None:
        for jid in ids:
            self.assertEqual(self.job(jid)["state"], "queued", f"{jid} was cancelled: {self.note(jid)}")

    def assert_cancelled(self, jid: str, reason: str) -> None:
        self.wait_until(lambda: self.job(jid)["state"] not in ("queued", "running"))  # running: claimed to cancel
        self.assertEqual((self.job(jid)["state"], self.note(jid)), ("cancelled", reason))

    def shared(self) -> str:
        """Fix's job at c1, handed to quest other's identical submit."""
        self.started("other", files="docs/**")
        mine = self.queued("--commit", self.c1, "--", "python3 app.py")
        self.assertEqual(
            self.queued("--quest", "other", "--commit", self.c1, "--", "python3 app.py", cwd="other"), mine
        )
        return mine

    # A1

    def test_a_head_move_cancels_the_quests_older_queued_jobs(self) -> None:
        """Within a tick of the head's move: the job a newer same-criterion submit replaces, named, and
        a job whose code no longer counts at the head. The newer submit alone cancels nothing."""
        probe = self.queued("--for", "A1", "--what", "A1 probe", "--", "python3 app.py")
        scratch = self.queued("--what", "scratch run", "--", "true scratch")
        c2 = self.staged({"app.py": "print(22)\n"})
        new = self.queued("--commit", c2, "--for", "A1", "--what", "A1 probe", "--", "python3 app.py")
        self.worker_ticked()
        self.assert_queued(probe, scratch, new)
        self.advance(c2)
        self.assert_cancelled(probe, f"superseded by {new}")
        self.assert_cancelled(scratch, f"fix's head moved to {c2[:12]}")
        self.worker_ticked()
        self.assert_queued(new)

    def test_a_head_move_that_keeps_the_code_keeps_them(self) -> None:
        """Documentation and the journal move the head without moving the code its result counts at."""
        probe = self.queued("--for", "A1", "--", "python3 app.py")
        self.commit(self.fix, {"README.md": "notes\n", ".campaign/demo/journal/fix.md": "State: working\n"})
        self.worker_ticked()
        self.assert_queued(probe)

    def test_an_evidence_row_keeps_the_job_it_cites(self) -> None:
        cited = self.queued("--for", "A1", "--", "python3 app.py")
        other = self.queued("--for", "A1", "--", "python3 app.py --again")
        rel = ".campaign/demo/journal/fix.md"
        journal = re.sub(
            r"^## Evidence\n",
            f"## Evidence\n\n| A1 | {cited} |\n",
            self.record_path(self.fix, rel).read_text(),
            flags=re.M,
        )
        c2 = self.commit(self.fix, {"app.py": "print(22)\n", rel: journal})
        self.assert_cancelled(other, f"fix's head moved to {c2[:12]}")
        self.worker_ticked()
        self.assert_queued(cited)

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
        self.worker_ticked()
        self.assert_queued(reverted, reference)
        c3 = self.commit(self.fix, {"app.py": "print(3)\n"}, "the code the mutant reverts")
        self.assert_cancelled(reverted, f"the code its mutation reverts, or its test, changed by {c3[:12]} (app.py)")
        self.worker_ticked()
        self.assert_queued(reference)

    def test_a_job_queued_behind_the_head_on_purpose_is_kept(self) -> None:
        """Review C1: the head did not move after this job was queued at round 1's commit (an A/B side,
        a bisect step, a reviewer's run at the reviewed commit); the next move keeps it."""
        c2 = self.commit(self.fix, {"app.py": "print(22)\n"}, "round 2")
        side = self.queued("--commit", self.c1, "--what", "A/B: round 1 side", "--", "python3 app.py")
        scratch = self.queued("--commit", self.c1, "--", "true scratch")  # queued before the next move
        self.queued("--what", "A/B: round 2 side", "--", "python3 app.py --b")
        self.worker_ticked()
        self.assert_queued(side, scratch)
        c3 = self.commit(self.fix, {"app.py": "print(3)\n"}, "round 3")
        self.worker_ticked()
        self.assert_queued(side, scratch)  # still behind c2, where it was asked for
        self.assertNotEqual(c2, c3)

    def test_a_job_queued_at_the_head_goes_once_the_head_moves(self) -> None:
        """C1's other side: a job asked for at the head is judged from there."""
        self.commit(self.fix, {"app.py": "print(22)\n"}, "round 2")
        at_head = self.queued("--", "true at the head")
        c3 = self.commit(self.fix, {"app.py": "print(3)\n"}, "round 3")
        self.assert_cancelled(at_head, f"fix's head moved to {c3[:12]}")

    def behind(self, queue: Callable[[], str]) -> str:
        """The job QUEUE queues for fix at round 1's commit while that is the head; the head then moves
        to round 2 before a tick sees it."""
        x = queue()
        self.worker_ticked()
        self.stop_worker()
        self.commit(self.fix, {"app.py": "print(22)\n"}, "round 2")
        return x

    def side(self) -> str:
        return self.queued("--commit", self.c1, "--what", "A/B: round 1 side", "--", "python3 app.py")

    def test_a_reask_behind_the_head_after_it_moved_is_kept(self) -> None:
        """Review R7-1: the quest asks again, on purpose, at round 1's commit (an A/B side) for the job
        queued there while it was the head. The ask, handed the queued job, is judged from its own
        time, as a fresh job would be."""
        x = self.behind(self.side)
        self.assertEqual(self.side(), x)
        self.worker_ticked()
        self.assert_queued(x)

    def test_a_reask_kept_by_a_row_stays_once_the_row_goes(self) -> None:
        """Review R7-1, with no race: the job is cited while the quest asks for it again behind its
        head; the next round drops the row, and the ask still keeps it."""
        x = self.side()
        rel = ".campaign/demo/journal/fix.md"
        plain = self.record_path(self.fix, rel).read_text()
        cited = re.sub(r"^## Evidence\n", f"## Evidence\n\n| A1 | {x} |\n", plain, flags=re.M)
        self.commit(self.fix, {"app.py": "print(22)\n", rel: cited}, "round 2")
        self.worker_ticked()
        self.assert_queued(x)
        self.assertEqual(self.side(), x)
        self.commit(self.fix, {"app.py": "print(3)\n", rel: plain}, "round 3")
        self.worker_ticked()
        self.assert_queued(x)

    def test_a_rerun_behind_the_head_is_an_ask(self) -> None:
        x = self.behind(self.side)
        self.assertIn(f"{x} (reused)", self.ok(self.fix, "job", "rerun", "--commit", self.c1, x).out)
        self.worker_ticked()
        self.assert_queued(x)

    def test_a_verify_behind_the_head_is_an_ask(self) -> None:
        def verify(*args: str) -> str:
            out = self.ok(self.home, "verify", "fix", *args).out
            return next(x.split()[1] for x in out.splitlines() if x.startswith("unit"))

        self.stop_worker()
        self.env["CAMPAIGN_LIGHT_JOBS"] = "1"  # the gate holds the one slot: the check waits
        x = self.behind(verify)
        self.assertEqual(verify("--commit", self.c1), x)
        self.worker_ticked()
        self.assert_queued(x)

    def test_a_reviewers_run_at_the_reviewed_commit_is_an_ask(self) -> None:
        """A reviewer runs the quest's command at the commit it reviews, from the home."""
        x = self.behind(self.side)
        review = ("--quest", "fix", "--commit", self.c1, "--after", self.gate, "--what", "review: round 1")
        self.assertEqual(self.submit(self.home, *review, "--", "python3 app.py"), x)
        self.worker_ticked()
        self.assert_queued(x)

    def test_a_waiter_kept_as_it_is_cancelled_keeps_what_it_waits_on(self) -> None:
        """Review R7-3: the cancels take a waiter before the job it waits on by submission, as ids of
        one second sort by their random suffix. W, after X, is cited between the tick's verdicts and
        its cancels; W's id sorts below X's."""
        t = self.queued("--", "true template")
        self.stop_worker()
        spec = json.loads((self.root / "jobs" / t / "spec.json").read_text())
        x, w = f"{t[:14]}fffff0", f"{t[:14]}00000f"
        for jid, after, later in ((x, "", 0.1), (w, x, 0.2)):
            d = self.root / "jobs" / jid
            d.mkdir()
            own = {
                "cmd": f"true {jid}",
                "after": [*spec["after"], *after.split()],
                "submitted": spec["submitted"] + later,
            }
            (d / "spec.json").write_text(json.dumps({**spec, **own}))
            (d / "state.json").write_text(json.dumps({"state": "queued", "attempt": 1}))
        c2 = self.commit(self.fix, {"app.py": "print(22)\n"})
        journal = self.record_path(self.fix, ".campaign/demo/journal/fix.md")
        judged: list[str] = []
        with self.tool() as (tool, _c):
            real = tool.worker.superseded

            def cite(job: dict[str, Any], *a: Any, **k: Any) -> str:
                if job["id"] in judged and w not in journal.read_text():  # the cancels began
                    row = f"## Evidence\n\n| A1 | {w} |\n"
                    journal.write_text(re.sub(r"^## Evidence\n", row, journal.read_text(), flags=re.M))
                judged.append(job["id"])
                return str(real(job, *a, **k))

            with mock.patch.object(tool.worker, "superseded", cite):
                self.assertEqual(tool.worker.cancel_superseded(tool.jobs.all_jobs(), {}), 1)
        self.assert_cancelled(t, f"fix's head moved to {c2[:12]}")
        self.assert_queued(w, x)

    def test_a_kept_verdict_is_judged_again_only_once_what_it_watched_moves(self) -> None:
        """A tick with nothing moved judges nothing and reads no journal; a head move judges again."""
        probe = self.queued("--for", "A1", "--", "python3 app.py")
        self.stop_worker()
        verdicts: dict[str, tuple[str, str]] = {}
        with self.tool() as (tool, _c):
            w = tool.worker
            with (
                mock.patch.object(w, "journal_text", wraps=w.journal_text) as read,
                mock.patch.object(w, "superseded", wraps=w.superseded) as judged,
            ):
                self.assertEqual(w.cancel_superseded(tool.jobs.all_jobs(), verdicts), 0)
                self.assertEqual(judged.call_count, 1)
                self.assertGreater(read.call_count, 0)
                read.reset_mock()
                self.assertEqual(w.cancel_superseded(tool.jobs.all_jobs(), verdicts), 0)
                self.assertEqual((judged.call_count, read.call_count), (1, 0), "a tick with nothing moved judged")
                c2 = self.commit(self.fix, {"app.py": "print(22)\n"})
                self.assertEqual(w.cancel_superseded(tool.jobs.all_jobs(), verdicts), 1)
                self.assertEqual(w.cancel_superseded(tool.jobs.all_jobs(), verdicts), 0)
        self.assert_cancelled(probe, f"fix's head moved to {c2[:12]}")
        self.assertEqual(verdicts, {}, "a verdict outlived its queued job")

    def two_ticks(self) -> tuple[str, int, int]:
        """X at fix's head, queued after what the test queued: a pass, a head move, a pass. Returns X
        and the two passes' cancel counts."""
        x = self.queued("--", "true at the head")
        self.stop_worker()
        with self.tool() as (tool, _c):
            verdicts: dict[str, tuple[str, str]] = {}
            one = tool.worker.cancel_superseded(tool.jobs.all_jobs(), verdicts)
            self.commit(self.fix, {"app.py": "print(22)\n"}, "round 2")
            two = tool.worker.cancel_superseded(tool.jobs.all_jobs(), verdicts)
        return x, one, two

    def test_a_job_ahead_without_a_commit_leaves_the_lines_head_watched(self) -> None:
        """Review R9-1 (r9a): an unversioned job of fix, judged first in the pass, reads no head; the
        part it leaves is not the one X, at the head, watches."""
        self.queued("--unversioned", "--cwd", str(self.fix), "--what", "unversioned probe", "--", "true probe")
        time.sleep(1.1)  # X's id sorts after it
        x, one, two = self.two_ticks()
        self.assertEqual((one, two, self.job(x)["state"]), (0, 1, "cancelled"), "X kept across fix's head move")

    def test_a_job_ahead_in_another_repository_leaves_the_lines_head_watched(self) -> None:
        """Review R9-1: fix's job in its second repository, judged first, reads fix's head there."""
        tools = self.root / "tools"
        tools.mkdir()
        self.git(tools, "init", "-q")
        (tools / "run.sh").write_text("true\n")
        self.git(tools, "add", "run.sh")
        self.git(tools, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "tools")
        self.git(tools, "branch", "quest/demo/fix")
        self.queued("--repo", str(tools), "--what", "a tool run", "--", "sh run.sh")
        time.sleep(1.1)  # X's id sorts after it
        x, one, two = self.two_ticks()
        self.assertEqual((one, two, self.job(x)["state"]), (0, 1, "cancelled"), "X kept across fix's head move")

    def tools(self, branch: bool) -> tuple[Path, str]:
        """Fix's second repository, tools: main, then T1, fix's first change there (on fix's branch
        when BRANCH, else a detached commit). Returns tools and T1."""
        tools = self.root / "tools"
        tools.mkdir()
        self.git(tools, "init", "-q")
        (tools / "run.sh").write_text("true\n")
        self.git(tools, "add", "run.sh")
        self.git(tools, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "tools")
        main = self.git(tools, "rev-parse", "--abbrev-ref", "HEAD")
        self.git(tools, "checkout", "-q", *(["-b", "quest/demo/fix"] if branch else ["--detach"]))
        t1 = self.commit(tools, {"run.sh": "true 1\n", "lib/x.py": "X = 1\n"}, "tools round 1")
        self.git(tools, "checkout", "-q", main)
        return tools, t1

    def tools_round(self, tools: Path, n: int, start: str = "") -> str:
        """Fix's next round in tools, on its branch (made at START when given)."""
        self.git(tools, "checkout", "-q", *(["-b", "quest/demo/fix", start] if start else ["quest/demo/fix"]))
        sha = self.commit(tools, {"run.sh": f"true {n}\n", "lib/x.py": f"X = {n}\n"}, f"tools round {n}")
        self.git(tools, "checkout", "-q", "-")
        return sha

    def test_each_repository_is_judged_at_its_own_quest_head(self) -> None:
        """Review R10-1 (r10a): fix's job in tools goes when fix's head there moves; the home's stays
        until the home's head moves."""
        tools, _t1 = self.tools(branch=True)
        t = self.queued("--repo", str(tools), "--what", "a tool run", "--", "sh run.sh")
        time.sleep(1.1)
        h = self.queued("--", "true at the head")
        self.stop_worker()
        with self.tool() as (tool, _c):
            v: dict[str, tuple[str, str]] = {}
            self.assertEqual(tool.worker.cancel_superseded(tool.jobs.all_jobs(), v), 0)
            t2 = self.tools_round(tools, 2)
            self.assertEqual(tool.worker.cancel_superseded(tool.jobs.all_jobs(), v), 1)
            self.assert_cancelled(t, f"fix's head moved to {t2[:12]}")
            self.assert_queued(h)
            c2 = self.commit(self.fix, {"app.py": "print(22)\n"}, "round 2")
            self.assertEqual(tool.worker.cancel_superseded(tool.jobs.all_jobs(), v), 1)
        self.assert_cancelled(h, f"fix's head moved to {c2[:12]}")

    def test_a_repository_gaining_the_quests_branch_judges_its_job(self) -> None:
        """Review R10-1 (r10b): with no fix branch in tools its job is kept; once the branch appears
        there past the job's code, the job goes."""
        tools, t1 = self.tools(branch=False)
        t = self.queued("--repo", str(tools), "--commit", t1, "--what", "a tool run", "--", "sh run.sh")
        self.stop_worker()
        with self.tool() as (tool, _c):
            v: dict[str, tuple[str, str]] = {}
            self.assertEqual(tool.worker.cancel_superseded(tool.jobs.all_jobs(), v), 0)
            self.commit(self.fix, {"app.py": "print(22)\n"}, "round 2")
            tool.worker.cancel_superseded(tool.jobs.all_jobs(), v)
            self.assert_queued(t)
            t2 = self.tools_round(tools, 2, start=t1)
            self.assertEqual(tool.worker.cancel_superseded(tool.jobs.all_jobs(), v), 1)
        self.assert_cancelled(t, f"fix's head moved to {t2[:12]}")

    def test_a_job_behind_its_head_in_another_repository_is_kept(self) -> None:
        """C1 in tools: fix asks there for round 1's code while round 2 is its head; round 3 keeps it."""
        tools, t1 = self.tools(branch=True)
        self.tools_round(tools, 2)
        t = self.queued("--repo", str(tools), "--commit", t1, "--what", "A/B: round 1 side", "--", "sh run.sh")
        self.stop_worker()
        with self.tool() as (tool, _c):
            v: dict[str, tuple[str, str]] = {}
            self.tools_round(tools, 3)
            self.assertEqual(tool.worker.cancel_superseded(tool.jobs.all_jobs(), v), 0)
        self.assert_queued(t)

    def test_a_rerun_of_a_mutant_pinned_from_another_repository_queues_once_it_moved(self) -> None:
        """Review R11-1 (r11b): a tools job pinning fix's mutant by ref, whose reverted code fix's head
        then changed, is stale: its rerun is not refused as valid (`still_holds`)."""
        tools, t1 = self.tools(branch=True)
        m = self.staged({"app.py": "print(1)\n"})  # c1's change reverted, off fix's line
        t = self.queued("--repo", str(tools), "--commit", t1, "--ref", f"Q={self.fix}@{m}", "--", "sh run.sh")
        self.stop_worker()
        d = self.root / "jobs" / t
        (d / "spec.json").write_text(json.dumps({**json.loads((d / "spec.json").read_text()), "fails_without": 1}))
        (d / "state.json").write_text(
            json.dumps({**json.loads((d / "state.json").read_text()), "state": "done", "exit": 1})
        )
        c2 = self.commit(self.fix, {"app.py": "print(22)\n"}, "round 2: changes what the mutant reverts")
        with self.tool() as (tool, c):
            ev, job, p = tool.evidence, tool.jobs.load_job(d), c.quests["fix"]
            self.assertIn("changed", ev.job_problem(c.repo(p), [c2], p)(t))
            self.assertEqual(ev.still_holds(c, job), "")
            self.assertNotEqual(ev.evidence_hold(c, job["spec"], [], job)[0], "valid")

    def test_the_to_do_names_the_cancels_and_their_reasons(self) -> None:
        """The submitter's to-do: what its journal waits on did, with the count of cancels and why."""
        mine = self.queued("--", "true mine")
        c2 = self.commit(self.fix, {"app.py": "print(22)\n"})
        self.assert_cancelled(mine, f"fix's head moved to {c2[:12]}")
        with self.tool() as (tool, _c):
            note = tool.todo.jobs_note(f"waiting on jobs {mine}", tool.jobs.all_jobs(), time.time())
        self.assertIn("which ended (cancelled) ", note)
        self.assertTrue(note.endswith(f"; 1 job cancelled: {mine} (fix's head moved to {c2[:12]})"), note)

    # Off the head's line: a head move tells nothing about a job cut from another line, which the head
    # may yet merge, nor about a run at main's code

    def test_a_mutant_cut_from_a_side_branch_is_kept(self) -> None:
        """A revert whose parent is off the head's line (test_evidence's MutantLines, queued)."""
        self.git(self.fix, "checkout", "-q", "--detach")
        self.commit(self.fix, {"app.py": "print(2)\nprint('side')\n"}, "side")
        mutant = self.commit(self.fix, {"app.py": "print(1)\nprint('side')\n"}, "revert the fix, on the side")
        self.git(self.fix, "checkout", "-q", "quest/demo/fix")
        reverted = self.queued("--commit", mutant, "--for", "A1", "--fails-without", "--", "python3 app.py")
        self.commit(self.fix, {"app.py": "print(22)\n"}, "round 2")
        self.worker_ticked()
        self.assert_queued(reverted)

    def test_a_mutant_at_mains_code_with_side_code_by_ref_is_kept(self) -> None:
        """A run at main's code with the quest's code from a ref to a commit off the head's line."""
        side = self.staged({"app.py": "print(2)\nprint('side')\n"})
        args = ("--commit", self.base, "--ref", f"NEW={side}", "--for", "A1", "--fails-without")
        ref = self.queued(*args, "--", "python3 app.py --with-ref")
        self.commit(self.fix, {"app.py": "print(22)\n"}, "round 2")
        self.worker_ticked()
        self.assert_queued(ref)

    def test_a_job_at_a_sibling_or_a_revert_commit_is_kept(self) -> None:
        """Plain runs at a sibling of the next round and at a revert (a probe, not --fails-without)."""
        sibling = self.staged({"app.py": "print(3)\n"})
        revert = self.staged({"app.py": "print(1)\n"})
        jobs = [self.queued("--commit", x, "--", f"python3 app.py --at {x[:7]}") for x in (sibling, revert)]
        self.commit(self.fix, {"app.py": "print(22)\n"}, "round 2")
        self.worker_ticked()
        self.assert_queued(*jobs)

    def test_a_tasks_job_is_judged_at_its_tasks_head(self) -> None:
        """A task's job is judged on the task's own line: kept when the quest's head moves, cancelled
        when the task's head moves past its code."""
        self.ok(self.home, "start", "fix", "--task", "lib", "--files", "lib/**")
        task = self.queued("--task", "lib", "--", "true task job", cwd="fix--lib")
        self.commit(self.fix, {"app.py": "print(22)\n"}, "round 2")
        self.worker_ticked()
        self.assert_queued(task)
        t2 = self.commit(self.wt("fix--lib"), {"lib/util.py": "X = 3\n"}, "the task's round 2")
        self.assert_cancelled(task, f"fix--lib's head moved to {t2[:12]}")

    def shared_by(self, first: str, then: str) -> str:
        """The job FIRST ("": the quest) queues at its base; THEN's identical submit, at the same code,
        is handed it. Tasks lib and app start at the quest's head."""
        for t, files in (("lib", "lib/**"), ("app", "app.py")):
            self.ok(self.home, "start", "fix", "--task", t, "--files", files)

        def ask(task: str) -> str:
            line = ("--task", task) if task else ()
            return self.queued(*line, "--", "true shared", cwd=f"fix--{task}" if task else "")

        x = ask(first)
        self.assertEqual(ask(then), x, f"{then or 'the quest'}'s submit was not handed {first or 'the quest'}'s job")
        self.worker_ticked()
        self.assert_queued(x)
        return x

    def test_a_sibling_tasks_ask_keeps_the_job(self) -> None:
        """Review R8-1 (r8a): each asker is judged on its own line; lib's line moves, app's does not."""
        x = self.shared_by("lib", "app")
        self.commit(self.wt("fix--lib"), {"lib/util.py": "X = 3\n"}, "lib's round 2")
        self.worker_ticked()
        self.assert_queued(x)

    def test_the_quests_ask_for_a_tasks_job_keeps_it(self) -> None:
        """Review R8-1 (r8b): lib's line moves past the job, the quest's does not; the quest asked
        before lib's commit, so the job's own line would not keep it behind its head either."""
        x = self.shared_by("lib", "")
        self.commit(self.wt("fix--lib"), {"lib/util.py": "X = 3\n"}, "lib's round 2")
        self.worker_ticked()
        self.assert_queued(x)

    def test_a_tasks_ask_for_the_quests_job_keeps_it(self) -> None:
        """Review R8-1 (r8c): the quest's line moves past the job, lib's does not."""
        x = self.shared_by("", "lib")
        self.commit(self.fix, {"app.py": "print(22)\n"}, "the quest's round 2")
        self.worker_ticked()
        self.assert_queued(x)

    def test_a_tagged_run_at_mains_code_is_kept(self) -> None:
        """A reference at main's code, tagged for a criterion, with the quest's code by ref, asked for
        before the quest's first commit (so no C1 keep: only `main_code` decides)."""
        ref = self.queued("--commit", self.base, "--ref", f"NEW={self.c1}", "--for", "A1", "--", "python3 app.py --b")
        self.queued_at(ref, int(self.git(self.fix, "log", "-1", "--format=%ct", self.c1)) - 0.5)
        self.commit(self.fix, {"app.py": "print(22)\n"}, "round 2")
        self.worker_ticked()
        self.assert_queued(ref)

    # A2

    def test_an_asker_recorded_as_the_worker_cancels_returns_the_job_to_the_queue(self) -> None:
        """Review C2: quest other's submit is handed fix's job between the worker's verdict and its
        write; the worker reads the askers again after it and requeues the job, which the next tick
        keeps for other."""
        self.started("other", files="docs/**")
        mine = self.queued("--", "true mine")
        self.stop_worker()
        self.commit(self.fix, {"app.py": "print(22)\n"})
        with self.tool() as (tool, c):
            w, real = tool.worker, tool.worker.finish

            def handed(job: dict[str, Any], *a: Any, **k: Any) -> bool:
                done = bool(real(job, *a, **k))
                tool.jobs.ask(job["id"], c.ident, "other")
                return done

            with mock.patch.object(w, "finish", handed):
                self.assertEqual(w.cancel_superseded(tool.jobs.all_jobs(), {}), 0)
            self.assert_queued(mine)
            self.assertTrue(self.note(mine).startswith("kept at "), self.note(mine))
            self.assertFalse((self.root / "jobs" / mine / "claim").exists(), "the requeued job stays claimed")
            self.assertEqual(w.cancel_superseded(tool.jobs.all_jobs(), {}), 0)
        self.assert_queued(mine)

    def test_a_submit_handed_a_job_the_worker_cancelled_queues_its_own(self) -> None:
        """C2's other side: a submit records its asker, then reads the state; one that reads the
        worker's cancel gets no job, and quest other's submit queues its own."""
        self.started("other", files="docs/**")
        mine = self.queued("--commit", self.c1, "--", "python3 app.py")
        c2 = self.commit(self.fix, {"app.py": "print(22)\n"})
        self.assert_cancelled(mine, f"fix's head moved to {c2[:12]}")
        with self.tool() as (tool, c):
            old = tool.jobs.load_job(self.root / "jobs" / mine)
            seen = {**old, "state": {**old["state"], "state": "queued"}}  # as its submit found it
            self.assertEqual(tool.reuse.handed(seen, {**old["spec"], "campaign": c.ident, "quest": "other"}), "")
        self.assertTrue(any((self.root / "jobs" / mine / "askers").iterdir()), "the asker was not recorded first")
        theirs = self.queued("--quest", "other", "--commit", self.c1, "--", "python3 app.py", cwd="other")
        self.assertNotEqual(theirs, mine)
        self.worker_ticked()
        self.assert_queued(theirs)

    def test_an_evidence_row_written_before_the_cancel_keeps_the_job(self) -> None:
        """Review R2-5: a cancel judges the job afresh, its Evidence read again."""
        mine = self.queued("--commit", self.c1, "--", "true cited")
        self.stop_worker()
        c2 = self.commit(self.fix, {"app.py": "print(22)\n"})
        journal = self.record_path(self.fix, ".campaign/demo/journal/fix.md")
        verdicts: list[str] = []
        with self.tool() as (tool, _c):
            w, real = tool.worker, tool.worker.superseded

            def cite(job: dict[str, Any], *a: Any, **k: Any) -> str:
                why = str(real(job, *a, **k))
                if job["id"] != mine:
                    return why
                if not verdicts:
                    row = f"## Evidence\n\n| A1 | {mine} |\n"
                    journal.write_text(re.sub(r"^## Evidence\n", row, journal.read_text(), flags=re.M))
                verdicts.append(why)
                return why

            with mock.patch.object(w, "superseded", cite):
                self.assertEqual(w.cancel_superseded(tool.jobs.all_jobs(), {}), 0)
        self.assertEqual(verdicts, [f"fix's head moved to {c2[:12]}", ""])
        self.assert_queued(mine)

    @unittest.skipIf(os.geteuid() == 0, "root reads a directory of mode 000")
    def test_an_unreadable_askers_record_keeps_the_job(self) -> None:
        """Review C3: when the tool cannot tell who asked, it keeps the job."""
        mine = self.shared()
        folder = self.root / "jobs" / mine / "askers"
        folder.chmod(0)
        try:
            self.commit(self.fix, {"app.py": "print(22)\n"})
            self.worker_ticked()
            self.assert_queued(mine)
        finally:
            folder.chmod(0o755)

    def test_a_corrupt_askers_file_keeps_the_job(self) -> None:
        mine = self.shared()
        files = list((self.root / "jobs" / mine / "askers").iterdir())
        self.commit(self.fix, {"app.py": "print(22)\n"})
        for text in [
            '["',
            '{"campaign": "demo"}',
            '["demo", "other"]',
            '["demo", "other", "extra"]',
            '["demo", "other", 1.5]',
            '["d", "o", "", "t"]',
        ]:
            for f in files:
                f.write_text(text)
            self.worker_ticked()  # the worker never raises on it
            self.assert_queued(mine)

    def test_a_long_job_is_never_cancelled(self) -> None:
        """The lead's ruling on review N2: a --long job is deferred, like a deferred landing check."""
        soak = self.queued("--long", "an overnight soak", "--minutes", "90", "--", "true soak")
        self.commit(self.fix, {"app.py": "print(22)\n"})
        self.worker_ticked()
        self.assert_queued(soak)

    def test_each_job_is_judged_by_its_own_campaigns_record(self) -> None:
        """Review N1, with one worker for the host: campaign two's job, tagged for fix, is kept while
        two's quest qb may use it; two's own job goes once qb's head moves."""
        self.ok(self.home, "init", "--name", "two")
        demo = self.env
        self.env = dict(demo, CAMPAIGN="two")
        self.ok(self.home, "new", "qb", "--title", "qb", "--risk", "low", "--check", "unit=python3 app.py")
        self.ok(self.home, "start", "qb")
        qb = self.root / "app-wt" / "two" / "qb"
        theirs = self.submit(qb, "--quest", "qb", "--commit", self.c1, "--after", self.gate, "--", "python3 app.py")
        self.commit(qb, {"app.py": "print(5)\n"})
        own = self.submit(qb, "--quest", "qb", "--after", self.gate, "--", "true qb's own")
        self.env = demo
        self.assertEqual(self.queued("--for", "A1", "--commit", self.c1, "--", "python3 app.py"), theirs)
        q2 = self.commit(qb, {"app.py": "print(6)\n"})
        self.commit(self.fix, {"app.py": "print(22)\n"})
        self.assert_cancelled(own, f"qb's head moved to {q2[:12]}")
        self.worker_ticked()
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
            at = float(job["spec"]["submitted"])
            self.assertEqual(tool.worker.done_with(job, (c.ident, "fix", ""), at, {(c.ident, "fix"): set()}), "")
        self.worker_ticked()
        self.assert_queued(mine)

    def test_a_running_job_is_never_cancelled(self) -> None:
        """A cancel never lands over a running attempt, and never stops or kills a process."""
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
        self.wait_until(lambda: self.job(busy)["state"] == "running" and bool(self.job(busy).get("runner")))
        runner = int(self.job(busy)["runner"])
        soak = self.queued("--for", "A1", "--what", "A1 soak", "--", "true soak")  # at c1, like busy
        c2 = self.commit(self.fix, {"app.py": "print(22)\n"})
        self.assert_cancelled(soak, f"fix's head moved to {c2[:12]}")
        self.assertEqual(self.job(busy)["state"], "running")
        self.assertFalse((self.root / "jobs" / busy / "cancel").exists(), "a running job was told to stop")
        os.kill(runner, 0)  # its runner lives

    def test_a_job_another_quest_asked_for_is_kept(self) -> None:
        """A reused job serves every submitter: quest other's submit was handed fix's queued job."""
        mine = self.shared()
        self.assertTrue(any((self.root / "jobs" / mine / "askers").iterdir()), "the reuse was not recorded")
        alone = self.queued("--commit", self.c1, "--", "python3 app.py --alone")
        c2 = self.commit(self.fix, {"app.py": "print(22)\n"})
        self.assert_cancelled(alone, f"fix's head moved to {c2[:12]}")
        self.worker_ticked()
        self.assert_queued(mine)

    def test_a_job_with_no_quest_is_never_cancelled(self) -> None:
        """The lead's 2026-12-07 ruling: a job no quest queued (a backlog submit, a sampler, an
        experiment) is never cancelled, nor a quest's job a submit with no quest was handed."""
        free = self.submit(self.fix, "--after", self.gate, "--", "true experiment")
        mine = self.queued("--commit", self.c1, "--", "python3 app.py")
        self.assertEqual(
            self.submit(self.home, "--commit", self.c1, "--after", self.gate, "--", "python3 app.py"), mine
        )
        self.commit(self.fix, {"app.py": "print(22)\n"})
        self.worker_ticked()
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

    def tearDown(self) -> None:
        self.go.touch()
        super().tearDown()

    def leftover(self) -> str:
        """Ship's job queued before the landing, dated in the second before it: a landing's stamp is
        the tool's own now, in whole seconds."""
        jid = self.submit(self.ship, "--quest", "ship", "--after", self.gate, "--", "true leftover")
        self.queued_at(jid, int(self.submitted(jid)) - 0.5)
        return jid

    def landed(self) -> bool:
        state = json.loads((self.records / ".campaign/demo/state.json").read_text())
        return bool(state["quests"]["ship"]["status"] == "landed")

    def assert_cancelled(self, jid: str, reason: str) -> None:
        self.wait_until(lambda: self.job(jid)["state"] not in ("queued", "running"))  # running: claimed to cancel
        state = self.job(jid)
        self.assertEqual((state["state"], state.get("note")), ("cancelled", reason))

    def test_landing_cancels_the_quests_queued_jobs_but_its_deferred_checks(self) -> None:
        """Land saves its landing and exits; the worker then cancels what the quest left queued."""
        leftover = self.leftover()
        out = self.ok(self.home, "verify", "ship", "--all").out
        soak = next(x.split()[1] for x in out.splitlines() if x.startswith("soak"))
        self.assertEqual(self.job(soak)["state"], "queued")
        free = self.submit(self.home, "--after", self.gate, "--", "true experiment")
        self.ok(self.home, "land", "ship")
        self.assertTrue(self.landed())
        self.assert_cancelled(leftover, "quest landed")
        landed = ("--quest", "ship", "--commit", "main", "--after", self.gate)  # its branch is gone
        after = self.submit(self.home, *landed, "--", "true after landing")
        self.worker_ticked()
        for jid in (soak, free, after):
            self.assertEqual(self.job(jid)["state"], "queued", f"{jid} was cancelled at landing")

    def test_an_ask_after_the_landing_keeps_the_job(self) -> None:
        """Review R7-1's class at a landing: a landed quest is done only with what it last asked for
        before its landing."""
        leftover = self.leftover()
        self.ok(self.home, "land", "ship")
        self.assert_cancelled(leftover, "quest landed")
        with in_process(self) as (tool, c):
            job = tool.jobs.load_job(self.root / "jobs" / leftover)
            queued = {**job, "state": {**job["state"], "state": "queued"}}  # as a submit after it found it
            self.assertEqual(tool.worker.superseded(queued, {}), "quest landed")
            tool.jobs.ask(leftover, c.ident, "ship")
            self.assertEqual(tool.worker.superseded(queued, {}), "")

    def test_a_recorded_landing_cancels_the_quests_queued_jobs(self) -> None:
        """The lead's ruling on review N3, read for the worker: `land --record` saves the landing, and
        the worker cancels on its next tick."""
        leftover = self.leftover()
        head = self.git(self.ship, "rev-parse", "HEAD")
        self.git(self.home, "merge", "-q", "--no-ff", "-m", "by hand", head)
        r = self.ok(self.home, "land", "ship", "--record", head, "--reason", "merged by hand")
        self.assertIn(f"ship: recorded {head[:12]}", r.out)
        self.assertTrue(self.landed())
        self.assert_cancelled(leftover, "quest landed")
