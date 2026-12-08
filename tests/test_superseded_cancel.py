"""A quest's queued job nobody can use any more is cancelled, with its reason, when its quest queues
jobs or lands (`retire`, `superseded`; docs/v3/superseded-cancel.md). Detent msg-110: "superseded
jobs should automatically be canceled; we never want to waste resources". Running jobs, jobs with
no quest, deferred landing checks and jobs another quest asked for are never cancelled."""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import signal
import subprocess
import threading
import time
import unittest
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from unittest import mock

import harness  # noqa: F401  # first: it puts the tools' directory on sys.path
from harness import CampaignCase, Result, campaign_module

STALE = 10.0  # the harness's CAMPAIGN_STALE_SECONDS


def unknown(_pid: int) -> str:
    """`core.started` of a process whose start time no reaper can know."""
    return ""


@contextlib.contextmanager
def silent(_beat: Path, limit: float | None = None) -> Iterator[None]:
    """`runner.beating` of a process that beats no more."""
    yield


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

    dated = 0  # the newest commit's date: a job queued after it is dated from that second on

    def commit(self, repo: Path, files: dict[str, str], message: str = "change", after: float = 0.0) -> str:
        """Dated a second after every job queued before it, so `ran_at` tells them apart."""
        jobs = self.root / "jobs"
        newest = max((self.submitted(d.name) for d in jobs.glob("*") if (d / "spec.json").exists()), default=after)
        sha = super().commit(repo, files, message, after=max(after, newest))
        self.dated = int(self.git(repo, "log", "-1", "--format=%ct", sha))
        return sha

    def run_cli(self, cwd: Path, *args: str, timeout: float = 120) -> Result:
        """The tool; a job it queued in a second before the newest commit's date is dated in that
        second, as it was queued after that commit."""
        jobs = self.root / "jobs"
        before = {d.name for d in jobs.glob("*")}
        r = super().run_cli(cwd, *args, timeout=timeout)
        for d in sorted(jobs.glob("*")):
            if d.name not in before and (d / "spec.json").exists() and self.submitted(d.name) < self.dated:
                self.queued_at(d.name, self.dated + 0.5)
        return r

    @contextlib.contextmanager
    def tool(self, *, known: bool = False) -> Iterator[tuple[Any, Any]]:
        """The campaign tool, in this process, run from the home: (its module, the campaign). Its claims
        to cancel record no start time unless KNOWN, so no reaper takes this process for a stale retire
        to kill: such a holder reads as gone."""
        with mock.patch.dict(os.environ, dict(self.env, CAMPAIGN="demo"), clear=True):
            cwd = os.getcwd()
            os.chdir(self.home)
            try:
                tool = campaign_module()
                with contextlib.ExitStack() as stack:
                    if not known:
                        stack.enter_context(mock.patch.object(tool.jobs, "started", unknown))
                    yield tool, tool.campaign.find_campaign(self.home)
            finally:
                os.chdir(cwd)

    def retire(
        self,
        hook: Callable[[Any, Any, dict[str, Any], str], None],
        stopped: bool = False,
        patch: Callable[[Any, contextlib.ExitStack], None] | None = None,
    ) -> list[tuple[str, str]]:
        """Fix's `retire`, run here, HOOK called after each `superseded` verdict. STOPPED: it beats no
        heartbeat while it judges, as a stopped (Ctrl-Z) or hung process beats none. PATCH(tool, stack)
        patches more of the tool."""
        with self.tool() as (tool, c):
            real = tool.jobcmds.superseded

            def judged(job: dict[str, Any], *a: Any, **k: Any) -> str:
                why = str(real(job, *a, **k))
                hook(tool, c, job, why)
                return why

            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch.object(tool.jobcmds, "superseded", judged))
                if stopped:
                    stack.enter_context(mock.patch.object(tool.jobcmds, "beating", silent))
                if patch is not None:
                    patch(tool, stack)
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

        def keep(tool: Any, job: dict[str, Any], token: dict[str, Any]) -> None:
            with tool.jobs.fenced(job, token) as barred:
                self.assertEqual(barred, "")
                tool.jobs.unclaim(job)

        mine, theirs = self.handed_while_retiring(keep)
        self.assertEqual(theirs, mine)
        self.assert_queued(mine)
        askers = [json.loads(f.read_text())[1] for f in (self.root / "jobs" / mine / "askers").iterdir()]
        self.assertEqual(askers, ["other"], "the submit's ask was not recorded")

    def test_a_submit_handed_a_job_retire_cancels_queues_its_own(self) -> None:
        def cancel(tool: Any, job: dict[str, Any], token: dict[str, Any]) -> None:
            with tool.jobs.fenced(job, token) as barred:
                self.assertEqual(barred, "")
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

    def slow_retire(self, mine: str, *, ask: bool, stopped: bool) -> tuple[list[tuple[str, str]], dict[str, Any]]:
        """Fix's retire, whose second verdict on MINE comes after the gate ended (a worker could run
        MINE): STOPPED, once the reaper took its stale claim and a worker started MINE (review R2a,
        R2b); else after 1.5 stale limits of judging, beating. With ASK, an asker appeared meanwhile.
        Returns retire's cancels and MINE's state when the verdict came."""
        calls: list[str] = []
        seen: dict[str, Any] = {}

        def slow(tool: Any, c: Any, job: dict[str, Any], why: str) -> None:
            calls.append(job["id"])
            if job["id"] != mine or calls.count(mine) != 2:
                return
            self.go.touch()
            if stopped:
                self.wait_until(lambda: bool(self.job(mine).get("runner")), timeout=90)
            else:
                end = time.time() + 1.5 * STALE
                while time.time() < end and not self.job(mine).get("runner"):
                    time.sleep(0.2)
            seen.update(self.job(mine))
            if ask:
                tool.jobs.ask(mine, c.ident, "other")

        return self.retire(slow, stopped=stopped), seen

    def assert_ran_once(self, mine: str, attempt: int) -> None:
        self.wait_until(lambda: self.job(mine)["state"] not in ("queued", "running"), timeout=90)
        attempts = sorted(x.name for x in (self.root / "jobs" / mine).iterdir() if re.fullmatch(r"a\d+", x.name))
        state = self.job(mine)
        self.assertEqual((state["state"], state["attempt"]), ("done", attempt), state)
        self.assertEqual(len([x for x in attempts if (self.root / "jobs" / mine / x / "began").exists()]), 1, attempts)

    def test_a_slow_verdict_never_cancels_a_job_a_worker_started(self) -> None:
        """Review R2a: a stopped retire's claim goes stale and is reaped; its late cancel is fenced."""
        mine = self.queued("--commit", self.c1, "--", "sleep 5; python3 app.py")
        self.commit(self.fix, {"app.py": "print(22)\n"})
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            done, seen = self.slow_retire(mine, ask=False, stopped=True)
        self.assertEqual(done, [])
        self.assertEqual((seen["state"], seen["attempt"]), ("running", 2), seen)
        self.assertIn(f"left {mine}: a reaper took its claim", err.getvalue())
        self.assert_ran_once(mine, 2)

    def test_a_slow_keep_never_requeues_a_job_a_worker_started(self) -> None:
        """Review R2b: a stopped retire's late unclaim is fenced."""
        self.started("other", files="docs/**")
        mine = self.queued("--commit", self.c1, "--", "sleep 5; python3 app.py")
        self.commit(self.fix, {"app.py": "print(22)\n"})
        done, _ = self.slow_retire(mine, ask=True, stopped=True)
        self.assertEqual(done, [])
        self.assertTrue((self.root / "jobs" / mine / "claim").exists(), "the running attempt lost its claim")
        self.assert_ran_once(mine, 2)

    def test_a_live_retire_keeps_its_claim_while_it_judges(self) -> None:
        """Review R3-1: a retire judging past the stale limit beats its claim's heartbeat, as a runner
        does; no worker starts the job meanwhile, and its cancel lands on a job that never began."""
        mine = self.queued("--commit", self.c1, "--", "sleep 5; python3 app.py")
        self.commit(self.fix, {"app.py": "print(22)\n"})
        done, seen = self.slow_retire(mine, ask=False, stopped=False)
        self.assertFalse(seen.get("runner"), f"a worker started the job a live retire held: {seen}")
        self.assertEqual([jid for jid, _ in done], [mine])
        self.assertFalse((self.root / "jobs" / mine / "a1" / "began").exists())

    def raced(self, mine: str, *, keep: bool) -> tuple[list[tuple[str, str]], dict[str, Any]]:
        """Review R4a/R4b: fix's retire, with a reaper that finds MINE's claim stale right inside retire's
        fence (between its check and its write), the gate ended so a worker could run MINE. KEEP: an
        asker appeared first, so retire unclaims. Returns retire's cancels and MINE's state then."""
        seen: dict[str, Any] = {}
        calls: list[str] = []

        def judged(tool: Any, c: Any, job: dict[str, Any], why: str) -> None:
            calls.append(job["id"])
            if keep and job["id"] == mine and calls.count(mine) == 1:
                tool.jobs.ask(mine, c.ident, "other")

        def reaper_inside(tool: Any, stack: contextlib.ExitStack) -> None:
            real = tool.jobs.claim_holds

            def holds(job: dict[str, Any], token: dict[str, Any]) -> bool:
                ok = bool(real(job, token))
                if job["id"] == mine and not seen:
                    beat = self.root / "jobs" / mine / "heartbeat"
                    os.utime(beat, (time.time() - 100, time.time() - 100))
                    tool.runner.reap()
                    self.go.touch()
                    time.sleep(2)  # a worker's tick, to start MINE if the reaper had freed it
                    seen.update(self.job(mine))
                return ok

            stack.enter_context(mock.patch.object(tool.jobs, "claim_holds", holds))

        return self.retire(judged, patch=reaper_inside), seen

    def test_a_reaper_inside_retires_fence_never_frees_the_job_it_cancels(self) -> None:
        """Review R4a: the check and the cancel are one step under the reaper's lock."""
        mine = self.queued("--commit", self.c1, "--", "sleep 4; python3 app.py")
        self.commit(self.fix, {"app.py": "print(22)\n"})
        done, seen = self.raced(mine, keep=False)
        self.assertEqual((seen["state"], seen.get("runner")), ("running", None), seen)
        self.assertEqual([jid for jid, _ in done], [mine])
        self.assertEqual(self.job(mine)["state"], "cancelled")
        self.assertFalse(any((self.root / "jobs" / mine).glob("a*/began")), "a cancelled job ran")

    def test_a_reaper_inside_retires_fence_never_starts_a_second_runner(self) -> None:
        """Review R4b: the check and the unclaim are one step; the kept job runs once."""
        self.started("other", files="docs/**")
        mine = self.queued("--commit", self.c1, "--", "sleep 4; python3 app.py")
        self.commit(self.fix, {"app.py": "print(22)\n"})
        done, seen = self.raced(mine, keep=True)
        self.assertEqual((seen["state"], seen.get("runner")), ("running", None), seen)
        self.assertEqual(done, [])
        self.assert_ran_once(mine, 1)

    def test_a_reaper_holding_the_lock_has_retire_leave_the_job(self) -> None:
        """Review R4-1's other order: a reaper holds the job's lock at retire's verdict, so retire
        writes nothing; the stale claim is reaped and the job runs once."""
        mine = self.queued("--commit", self.c1, "--", "true mine")
        self.commit(self.fix, {"app.py": "print(22)\n"})
        lock = self.root / "jobs" / mine / "reaping"
        calls: list[str] = []

        def reaping(tool: Any, c: Any, job: dict[str, Any], why: str) -> None:
            calls.append(job["id"])
            if job["id"] == mine and calls.count(mine) == 2:
                lock.mkdir()

        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(self.retire(reaping), [])
        self.assertTrue(self.job(mine).get("retiring"), "retire wrote past a reaper's lock")
        self.assertIn(f"left {mine}: its lock is held", err.getvalue())  # review R5-2: no reaper took it
        lock.rmdir()
        self.go.touch()
        self.assert_ran_once(mine, 2)

    def held_by(self, jid: str, p: subprocess.Popen[bytes], reused: bool = False) -> None:
        """JID claimed to cancel, as `retire` claims it, by a retire that then beat no more: P, or, when
        REUSED, a retire long gone whose pid P now has."""
        with self.tool() as (tool, _):
            self.assertTrue(tool.jobs.claim(tool.jobs.load_job(self.root / "jobs" / jid), retiring=True))
            pstart = "Thu Jan  1 00:00:00 1970" if reused else tool.core.started(p.pid)
        path = self.root / "jobs" / jid / "state.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), "retiring": p.pid, "pstart": pstart}))

    def other_process(self, stop: bool) -> subprocess.Popen[bytes]:
        p = subprocess.Popen(["sleep", "300"])
        if stop:
            os.kill(p.pid, signal.SIGSTOP)
        self.addCleanup(lambda: (p.kill(), p.wait()))
        return p

    def test_a_dead_retire_whose_pid_was_reused_strands_nothing(self) -> None:
        """Review R3a: the claim's pid now runs another program; the stale claim is reaped and the job
        runs (R3-2: as its second attempt). The program is not the holder, so it is never killed."""
        mine = self.queued("--commit", self.c1, "--", "true mine")
        other = self.other_process(stop=False)
        self.held_by(mine, other, reused=True)
        self.go.touch()
        self.assert_ran_once(mine, 2)
        self.assertIsNone(other.poll(), "the reaper killed a process that only reused the holder's pid")

    def test_a_stopped_retire_strands_nothing(self) -> None:
        """Review R3b: a stopped retire's claim is reaped and the job runs; a submit handed it waits at
        most until its heartbeat is stale."""
        self.started("other", files="docs/**")
        mine = self.queued("--commit", self.c1, "--", "python3 app.py")
        holder = self.other_process(stop=True)
        self.held_by(mine, holder)
        t0 = time.time()
        self.queued("--quest", "other", "--commit", self.c1, "--", "python3 app.py", cwd="other")
        self.assertLess(time.time() - t0, STALE + 10, "the handed submit waited past the stale heartbeat")
        self.go.touch()
        self.assert_ran_once(mine, 2)
        self.assertEqual(holder.wait(5), -signal.SIGKILL, "the reaper took the claim of a stopped retire it left alive")

    def stale(self, mine: str, *names: str) -> None:
        """Ages MINE's NAMES (its heartbeat, its `reaping` lock) past the stale limit."""
        for name in names:
            old = time.time() - 1.5 * STALE
            os.utime(self.root / "jobs" / mine / name, (old, old))

    def test_a_lock_left_by_a_dead_retire_is_taken_after_the_stale_limit(self) -> None:
        """Review R5-3: a retire that died holding the lock leaves it; the reaper takes it once it is a
        stale limit old, the claim's, and the job runs."""
        mine = self.queued("--commit", self.c1, "--", "true mine")
        self.held_by(mine, self.other_process(stop=False), reused=True)
        (self.root / "jobs" / mine / "reaping").mkdir()
        self.stale(mine, "heartbeat", "reaping")
        self.go.touch()
        self.wait_until(lambda: self.job(mine)["state"] != "running" or self.job(mine).get("runner"), timeout=2 * STALE)
        self.assert_ran_once(mine, 2)

    def stopped_in_fence(self, mine: str, *, keep: bool) -> tuple[int, dict[str, Any], dict[str, Any]]:
        """Review R5-1: fix's retire, in a child that stops itself (SIGSTOP) inside `fenced`, after its
        check on MINE and before its write (KEEP: an asker appeared, so the write is the unclaim). With
        its lock and beat aged past the stale limit, a reaper takes the job and a worker starts it; then
        the child is continued. Returns the child's wait status, MINE's state once a worker started it,
        and its state once the child ended."""
        pid = os.fork()
        if pid == 0:
            try:
                with self.tool(known=True) as (tool, c):
                    real_holds, real = tool.jobs.claim_holds, tool.jobcmds.superseded
                    calls: list[str] = []

                    def judged(job: dict[str, Any], *a: Any, **k: Any) -> str:
                        calls.append(job["id"])
                        if keep and job["id"] == mine and calls.count(mine) == 2:
                            tool.jobs.ask(mine, c.ident, "other")
                        return str(real(job, *a, **k))

                    def holds(job: dict[str, Any], token: dict[str, Any]) -> bool:
                        ok = bool(real_holds(job, token))
                        if job["id"] == mine:
                            os.kill(os.getpid(), signal.SIGSTOP)
                        return ok

                    with (
                        mock.patch.object(tool.jobcmds, "superseded", judged),
                        mock.patch.object(tool.jobs, "claim_holds", holds),
                    ):
                        tool.jobcmds.retire(c, [(c.ident, "fix")])
            finally:
                os._exit(0)

        def end() -> None:
            with contextlib.suppress(ProcessLookupError, ChildProcessError):
                os.kill(pid, signal.SIGKILL)
                os.waitpid(pid, 0)

        self.addCleanup(end)
        os.waitpid(pid, os.WUNTRACED)
        self.stale(mine, "heartbeat", "reaping")
        self.go.touch()
        self.wait_until(lambda: bool(self.job(mine).get("runner")), timeout=6 * STALE)
        seen = self.job(mine)
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGCONT)
        _, status = os.waitpid(pid, 0)
        return status, seen, self.job(mine)

    def test_a_retire_stopped_inside_its_fence_never_cancels_a_started_job(self) -> None:
        """Review R5-1 (K2a): the reaper kills a stale retire it finds holding the lock before it takes
        the lock, so the retire never cancels the attempt a worker started."""
        mine = self.queued("--commit", self.c1, "--", "sleep 4; python3 app.py")
        self.commit(self.fix, {"app.py": "print(22)\n"})
        status, seen, after = self.stopped_in_fence(mine, keep=False)
        self.assertEqual((seen["state"], seen["attempt"]), ("running", 2), seen)
        self.assertNotEqual(after["state"], "cancelled", "the stopped retire cancelled a started job")
        self.assertEqual(os.WTERMSIG(status) if os.WIFSIGNALED(status) else None, signal.SIGKILL)
        self.assert_ran_once(mine, 2)

    def test_a_retire_stopped_inside_its_fence_never_rewinds_a_started_job(self) -> None:
        """Review R5-1 (K2b): the same on the keep path: the retire never unclaims the started attempt,
        so no second runner starts it."""
        self.started("other", files="docs/**")
        mine = self.queued("--commit", self.c1, "--", "sleep 4; python3 app.py")
        self.commit(self.fix, {"app.py": "print(22)\n"})
        status, seen, after = self.stopped_in_fence(mine, keep=True)
        self.assertEqual((seen["state"], seen["attempt"]), ("running", 2), seen)
        self.assertEqual(after.get("runner"), seen["runner"], f"the stopped retire rewound a started job: {after}")
        self.assertEqual(os.WTERMSIG(status) if os.WIFSIGNALED(status) else None, signal.SIGKILL)
        self.assert_ran_once(mine, 2)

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

    def leftover(self) -> str:
        """Ship's job queued before the landing, dated in the second before it: a landing's stamp is
        the tool's own now, in whole seconds."""
        jid = self.submit(self.ship, "--quest", "ship", "--after", self.gate, "--", "true leftover")
        self.queued_at(jid, int(self.submitted(jid)) - 0.5)
        return jid

    def test_landing_cancels_the_quests_queued_jobs_but_its_deferred_checks(self) -> None:
        leftover = self.leftover()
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
        leftover = self.leftover()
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
