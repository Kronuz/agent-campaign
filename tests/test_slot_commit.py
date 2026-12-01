"""A slot job runs only its own commit's build: the slot's stamp (`NAME.commit`, written by the runner
before a job builds or runs), the worker's binding of a slot to a build's chain, and the runner's
backstop for a bound job whose slot moved. The lifecycle table is in the slot-commit journal."""

from __future__ import annotations

import os
import shutil
import signal
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import harness  # noqa: F401  # first: it puts the tools' directory on sys.path
import quiet
from harness import CampaignCase, campaign_module

C, C2 = "c" * 40, "d" * 40  # the build's commit and another (a mutant's, another head's)


class Binding(unittest.TestCase):
    """The worker's plan, driven with job records: a slot is bound to a passed build's code while a job
    in that slot queued --after it has not ended."""

    def setUp(self) -> None:
        env = {k: v for k, v in os.environ.items() if not k.startswith("CAMPAIGN_")}
        for patch in (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(os, "cpu_count", lambda: 16),
            mock.patch.object(quiet, "splits_cores", lambda environ=None: True),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self.module = campaign_module()
        self.now = 1_800_000_000.0

    def job(
        self, n: int, state: str, commit: str = C, minutes: int = 10, after: tuple[str, ...] = (), **st: Any
    ) -> Any:
        spec: dict[str, Any] = {"level": "light", "minutes": minutes, "submitted": self.now - 600 + n}
        spec.update(after=list(after), cmd=f"job {n}", cwd="", campaign="c", repo="r", commit=commit, slot="s", refs={})
        if state in ("done", "failed", "cancelled", "skipped"):
            st = {"claimed": self.now - 300, "started": self.now - 300, "ended": self.now - 200, **st}
        return {"id": f"{n:06d}", "spec": spec, "state": {"state": state, **st}}

    def started(self, *jobs: Any) -> list[str]:
        return [j["id"] for j in self.module.plan(list(jobs), self.now, {})[0]]

    def test_a1_the_suite_after_its_build_goes_before_a_shorter_job_at_other_code(self) -> None:
        """The 2026-12-01 shape: build B passed at C, suite S queued --after it at C, fails-without M at C'
        in the same slot, M shorter (first in the queue's order). S starts; M starts only once S ended."""
        build = self.job(1, "done")
        suite = self.job(2, "queued", minutes=15, after=("000001",))
        mutant = self.job(3, "queued", C2, minutes=1)
        self.assertEqual(self.started(build, suite, mutant), [suite["id"]])
        running = {**suite, "state": {"state": "running", "claimed": self.now - 10, "started": self.now - 10}}
        self.assertEqual(self.started(build, running, mutant), [])
        for end in ("done", "failed"):
            ended = {**suite, "state": {"state": end, "started": self.now - 10, "ended": self.now - 1}}
            self.assertEqual(self.started(build, ended, mutant), [mutant["id"]])

    def test_a1_a_job_at_the_builds_code_goes_and_a_reffed_one_waits(self) -> None:
        """The binding is to the build's code, its commit and each --ref: a job at the same code outside the
        chain may run (it puts the same outputs), one at the same commit with another --ref waits."""
        build = self.job(1, "done")
        suite = self.job(2, "queued", minutes=15, after=("000001",))
        same = self.job(3, "queued", minutes=1)
        self.assertEqual(self.started(build, suite, same), [same["id"]])
        reffed = self.job(4, "queued", minutes=1)
        reffed["spec"]["refs"] = {"x": {"repo": "x", "commit": C2}}
        self.assertEqual(self.started(build, suite, reffed), [suite["id"]])
        build["spec"]["refs"] = reffed["spec"]["refs"]
        self.assertEqual(self.started(build, suite, reffed), [reffed["id"]])

    def test_a3_the_binding_ends_with_the_chain_and_never_starts_on_a_failed_build(self) -> None:
        """Each way out: every job queued after the build ended (done, failed, cancelled, the 125 of a moved
        slot); the build failed, was cancelled or timed out (its suite is skipped). A job in another slot,
        or in no slot, never waits for the binding."""
        build = self.job(1, "done")
        mutant = self.job(3, "queued", C2, minutes=1)
        for end, code in (("done", 0), ("failed", 1), ("cancelled", -1), ("failed", 125)):
            suite = self.job(2, end, after=("000001",), exit=code)
            self.assertEqual(self.started(build, suite, mutant), [mutant["id"]], end)
        suite = self.job(2, "queued", minutes=15, after=("000001",))
        for end in ("failed", "cancelled", "timeout"):
            failed = self.job(1, end)
            start, skip, _ = self.module.plan([failed, suite, mutant], self.now, {})
            self.assertEqual(([j["id"] for j in start], [j["id"] for j in skip]), ([mutant["id"]], [suite["id"]]))
        elsewhere = self.job(4, "queued", C2, minutes=1)
        elsewhere["spec"]["slot"] = "other"
        bare = self.job(5, "queued", C2, minutes=1)
        bare["spec"]["slot"] = ""
        suite["spec"]["after"] = ["000001", "000099"]  # waiting for another job too: the slot stays bound
        gate = self.job(99, "running", "", minutes=1, claimed=self.now - 10, started=self.now - 10)
        gate["spec"]["slot"] = ""
        got = self.started(build, suite, mutant, elsewhere, bare, gate)
        self.assertEqual(sorted(got), [elsewhere["id"], bare["id"]])

    def test_a3_a_chain_holds_the_slot_through_each_link_and_two_chains_never_wait_on_each_other(self) -> None:
        """T after S after B: once S passed, T binds the slot to S. Two chains at different code (records
        from before the binding) each start their own job, one at a time; the job of neither waits."""
        build = self.job(1, "done")
        suite = self.job(2, "done", after=("000001",))
        tail = self.job(3, "queued", minutes=15, after=("000002",))
        mutant = self.job(4, "queued", C2, minutes=1)
        self.assertEqual(self.started(build, suite, tail, mutant), [tail["id"]])
        other = self.job(5, "done", C2)
        theirs = self.job(6, "queued", C2, minutes=15, after=("000005",))
        mine = self.job(7, "queued", minutes=20, after=("000001",))
        self.assertEqual(self.started(build, other, theirs, mine, mutant), [theirs["id"]])
        ended = {**theirs, "state": {"state": "done", "ended": self.now - 1}}
        self.assertEqual(self.started(build, other, ended, mine, mutant), [mine["id"]])
        done = {**mine, "state": {"state": "done", "ended": self.now - 1}}
        self.assertEqual(self.started(build, other, ended, done, mutant), [mutant["id"]])

    def test_a3_a_job_after_a_build_at_other_code_is_an_order_not_a_chain(self) -> None:
        """--after a job in the slot at other code only orders: it binds nothing, and while the build's own
        chain holds the slot it waits as any job at other code does (the gates and mutants of a quest)."""
        build = self.job(1, "done")
        later = self.job(2, "queued", C2, minutes=1, after=("000001",))
        self.assertEqual(self.module.bindings([build, later]), {})
        self.assertEqual(self.started(build, later), [later["id"]])
        suite = self.job(3, "queued", minutes=15, after=("000001",))
        self.assertEqual(self.started(build, later, suite), [suite["id"]])
        ended = {**suite, "state": {"state": "done", "ended": self.now - 1}}
        self.assertEqual(self.started(build, later, ended), [later["id"]])

    def test_a3_a_drain_a_chain_holds_back_holds_no_one_up(self) -> None:
        """An overdue exclusive job at other code in a bound slot is not ready: it opens no drain turn and
        keeps no light work out, as a drain waiting for its held slot."""
        build = self.job(1, "done")
        suite = self.job(2, "queued", minutes=15, after=("000001",))
        suite["spec"]["after"] = ["000001", "000099"]  # it waits for the gate: the slot stays bound
        gate = self.job(99, "running", "", claimed=self.now - 10, started=self.now - 10)
        gate["spec"]["slot"] = ""
        drain = self.job(3, "queued", C2)
        drain["spec"].update(level="exclusive", submitted=self.now - 7200)
        light = self.job(4, "queued", C2)
        light["spec"]["slot"] = ""
        start, _, turn = self.module.plan([build, suite, gate, drain, light], self.now, {})
        self.assertEqual(([j["id"] for j in start], turn), ([light["id"]], {}))


class Stamp(CampaignCase):
    """Real jobs in a real slot: each builds `out.txt` holding its commit, untracked as build outputs are,
    and a suite checks it holds its own."""

    BUILD = 'git rev-parse HEAD > out.txt && echo "$JOB_ID" >> built.txt'
    SUITE = 'echo "$JOB_ID" >> ran.txt && test "$(head -1 out.txt)" = "$JOB_COMMIT"'

    def setUp(self) -> None:
        super().setUp()
        self.c = self.git(self.home, "rev-parse", "HEAD")
        self.c2 = self.commit(self.home, {"app.py": "print(2)\n"}, "the mutant")
        self.slot = self.root / "jobs" / "slots" / "s"
        self.stamp = self.slot.with_name("s.commit")

    def gate(self, name: str) -> tuple[Path, str]:
        """A job outside every slot that runs until its file appears: what a suite also waits for."""
        go = self.root / name
        return go, self.submit(self.home, "--", f"while [ ! -e {go} ]; do sleep 0.1; done; true {name}")

    def run_in(self, commit: str, cmd: str, *args: str) -> str:
        """Submits CMD in slot s at COMMIT; with --sync, runs it here, past the worker, whatever its result."""
        r = self.run_cli(self.home, "job", "submit", "--slot", "s", "--commit", commit, *args, "--", cmd)
        jid = r.out.split()[0] if r.out.split() else ""
        self.assertTrue((self.root / "jobs" / jid / "spec.json").exists(), r.text)
        return jid

    def record(self, jid: str) -> dict[str, Any]:
        return self.job(jid)

    def log(self, jid: str) -> str:
        return (self.root / "jobs" / jid / "a1" / "log").read_text()

    def ran(self) -> list[str]:
        path = self.slot / "ran.txt"
        return path.read_text().split() if path.exists() else []

    def wait(self, *ids: str) -> None:
        self.run_cli(self.home, "wait", *ids, "--timeout", "90", timeout=120)

    def test_a1_the_2026_12_01_shape_runs_the_suite_on_its_builds_outputs(self) -> None:
        """B at C, S --after B at C, M at C' shorter and runnable before S, all in one slot: S passes on
        C's outputs, and M starts only after S ended. Every job's log names the stamp it found."""
        go = self.root / "go"
        build = self.run_in(self.c, f"while [ ! -e {go} ]; do sleep 0.1; done; {self.BUILD}")
        self.wait_until(lambda: self.record(build).get("state") == "running")
        suite = self.run_in(self.c, self.SUITE, "--after", build, "--minutes", "20")
        mutant = self.run_in(self.c2, f"{self.BUILD}; true mutant", "--minutes", "1")
        go.touch()
        self.wait(build, suite, mutant)
        b, s, m = self.record(build), self.record(suite), self.record(mutant)
        self.assertEqual((b["state"], s["state"], m["state"]), ("done", "done", "done"), self.log(suite))
        self.assertGreaterEqual(m["started"], s["ended"])
        self.assertIn(f"campaign: slot s stamped at {self.c[:12]} by {build} (1 at it)", self.log(suite))
        self.assertIn(f"campaign: slot s stamped at {self.c[:12]} by {suite} (2 at it)", self.log(mutant))
        self.assertEqual(self.stamp.read_text(), f"{self.c2}\n{mutant}\n")

    def test_a2_a_bound_job_whose_slot_moved_ends_125_and_never_runs_its_command(self) -> None:
        """A job run with --sync skips the worker's binding: M at C' takes the slot between B and S.
        S ends 125, its log names the cause and the way to rerun, and its command never ran; the slot
        keeps M's stamp and the next job at other code runs."""
        go, blocker = self.gate("go")
        build = self.run_in(self.c, self.BUILD, "--sync")
        suite = self.run_in(self.c, self.SUITE, "--after", f"{build},{blocker}")
        mutant = self.run_in(self.c2, f"{self.BUILD}; true mutant", "--sync")
        self.assertEqual(self.record(mutant)["state"], "done")
        go.touch()
        self.wait(blocker, suite)
        s = self.record(suite)
        cause = f"slot moved: built at {self.c[:12]} by {build}; {mutant} at {self.c2[:12]} ran since"
        self.assertEqual((s["state"], s["exit"], s.get("note")), ("failed", 125, cause), self.log(suite))
        self.assertIn(f"campaign: {cause}. The command did not run: rerun its build", self.log(suite))
        self.assertNotIn(suite, self.ran())
        self.assertFalse((self.root / "jobs" / suite / "a1" / "began").exists())
        self.assertEqual(self.stamp.read_text(), f"{self.c2}\n{mutant}\n")

    def test_a2_a_slot_back_at_the_builds_commit_after_other_code_is_still_moved(self) -> None:
        """C, then C', then C again: the stamp holds C, but not B's run of it, so S does not run."""
        go, blocker = self.gate("go")
        build = self.run_in(self.c, self.BUILD, "--sync")
        suite = self.run_in(self.c, self.SUITE, "--after", f"{build},{blocker}")
        mutant = self.run_in(self.c2, f"{self.BUILD}; true mutant", "--sync")
        again = self.run_in(self.c, f"{self.BUILD}; true again", "--sync")
        go.touch()
        self.wait(blocker, suite)
        s = self.record(suite)
        cause = f"slot moved: built at {self.c[:12]} by {build}; a job at other code ran since, then {again}"
        self.assertEqual((s["exit"], s.get("note")), (125, f"{cause} at {self.c[:12]}"), self.log(suite))
        self.assertNotIn(suite, self.ran())
        self.assertNotEqual(mutant, again)

    def test_a2_a_job_at_the_builds_code_between_keeps_the_chain(self) -> None:
        """A job at C outside the chain between B and S adds to the stamp's run: S runs on C's outputs."""
        go, blocker = self.gate("go")
        build = self.run_in(self.c, self.BUILD, "--sync")
        suite = self.run_in(self.c, self.SUITE, "--after", f"{build},{blocker}")
        same = self.run_in(self.c, f"{self.BUILD}; true same", "--sync")
        go.touch()
        self.wait(blocker, suite)
        self.assertEqual(self.record(suite)["state"], "done", self.log(suite))
        self.assertEqual(self.stamp.read_text(), f"{self.c}\n{build}\n{same}\n{suite}\n")

    def test_a3_a_slot_removed_or_made_again_holds_no_build(self) -> None:
        """drop_slot (landing, prune, the quest's last job) removes the stamp with the slot, and a slot made
        again (its checkout gone) drops a stamp left behind: a job bound to an old build ends 125, a job at
        other code runs in the new slot."""
        build = self.run_in(self.c, self.BUILD, "--sync")
        self.assertEqual(self.stamp.read_text(), f"{self.c}\n{build}\n")
        module = campaign_module()
        with mock.patch.dict(os.environ, {"CAMPAIGN_JOBS": str(self.root / "jobs")}):
            self.assertTrue(module.drop_slot(self.slot))
        self.assertFalse(self.stamp.exists() or self.slot.exists())
        late = self.run_in(self.c, self.SUITE, "--after", build, "--sync")
        cause = f"slot moved: built at {self.c[:12]} by {build}; the slot has no stamp since (removed, or made again)"
        self.assertEqual((self.record(late)["exit"], self.record(late).get("note")), (125, cause))
        self.assertIn("campaign: slot s not stamped", self.log(late))
        other = self.run_in(self.c2, f"{self.BUILD}; true other", "--sync")
        self.assertEqual(self.record(other)["state"], "done")
        rebuilt = self.run_in(self.c, f"{self.BUILD}; true rebuilt", "--sync")
        shutil.rmtree(self.slot)  # removed by hand, its stamp left: the runner makes the slot again
        self.git(self.home, "worktree", "prune")
        again = self.run_in(self.c, self.SUITE, "--after", rebuilt, "--sync")
        self.assertEqual((self.record(again)["exit"], self.record(again)["state"]), (125, "failed"))
        self.assertIn("the slot has no stamp since", self.record(again)["note"])

    def test_a3_a_job_after_a_build_at_other_code_runs_on_its_own(self) -> None:
        """A job --after a build at other code is not bound: a moved slot never ends it 125."""
        build = self.run_in(self.c, self.BUILD, "--sync")
        mutant = self.run_in(self.c2, f"{self.BUILD}; true mutant", "--sync")
        later = self.run_in(self.c2, self.SUITE, "--after", build, "--sync")
        self.assertEqual(self.record(later)["state"], "done", self.log(later))
        self.assertIn(f"campaign: slot s stamped at {self.c2[:12]} by {mutant} (1 at it)", self.log(later))

    def test_a3_a_runner_that_dies_in_the_slot_leaves_its_stamp(self) -> None:
        """A lock holder killed mid-command (the kernel drops its lock) keeps its stamp: its command may
        have changed the outputs. A job bound to the build before it does not run."""
        build = self.run_in(self.c, self.BUILD, "--sync")
        kill = (
            f"{self.BUILD}; "
            'kill -9 $(python3 -c \'import json,sys; print(json.load(open(sys.argv[1]))["runner"])\' "$JOB_DIR/../state.json")'
            "; sleep 30"
        )
        dying = self.run_in(self.c2, kill, "--minutes", "1")
        self.wait_until(lambda: self.stamp.read_text() == f"{self.c2}\n{dying}\n", timeout=60)
        self.wait(dying)
        self.assertEqual(self.record(dying)["state"], "interrupted")
        late = self.run_in(self.c, self.SUITE, "--after", build)
        self.wait(late)
        self.assertEqual(
            self.record(late).get("note"),
            f"slot moved: built at {self.c[:12]} by {build}; {dying} at {self.c2[:12]} ran since",
        )

    def test_a3_a_worker_restart_keeps_the_binding(self) -> None:
        """The binding is read from the job records every tick: a worker restarted (SIGHUP, as `campaign
        worker --restart` sends) while the suite waits still holds the slot from the job at other code."""
        go, blocker = self.gate("go")
        build = self.run_in(self.c, self.BUILD)
        suite = self.run_in(self.c, self.SUITE, "--after", f"{build},{blocker}", "--minutes", "20")
        self.wait_until(lambda: self.record(build).get("state") == "done")
        mutant = self.run_in(self.c2, f"{self.BUILD}; true mutant", "--minutes", "1")
        home = self.root / "jobs" / ".worker"
        pid = int((home / "pid").read_text())

        def began() -> float:
            """When the worker's code began scheduling; 0 while a restart rewrites it."""
            try:
                return float((home / "started").read_text())
            except (OSError, ValueError):
                return 0.0

        started = began()
        os.kill(pid, signal.SIGHUP)
        self.wait_until(lambda: began() > started)
        time.sleep(2)  # ten ticks of the restarted worker
        self.assertEqual(self.record(mutant)["state"], "queued")
        go.touch()
        self.wait(blocker, suite, mutant)
        s, m = self.record(suite), self.record(mutant)
        self.assertEqual((s["state"], m["state"]), ("done", "done"), self.log(suite))
        self.assertGreaterEqual(m["started"], s["ended"])


if __name__ == "__main__":
    unittest.main()
