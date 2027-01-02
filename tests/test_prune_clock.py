"""The worker's prune runs on its own daily clock, whatever its queue holds (prune-clock), warns
once per prune while free disk stays under disk_warn, and never touches a pending job, its slot, its
build directory or the jobs it runs --after."""

from __future__ import annotations

import ast
import os
import subprocess
import sys
import time
from pathlib import Path
from unittest import mock

from harness import CampaignCase, campaign_module, write_job_state  # first: it puts the tools' directory on sys.path

READER = """
import json, sys
from pathlib import Path
state, stop = Path(sys.argv[1]), Path(sys.argv[2])
(state.parent / "ready").touch()
reads = torn = 0
while not stop.exists():
    reads += 1
    try:
        json.loads(state.read_text())
    except ValueError:
        torn += 1
print(reads, torn)
"""


WRITERS = ("write_text", "write_bytes", "atomic_write", "write_json", "open")
CAMPAIGN_STATE = (".campaign", "META", "records")  # a campaign's state.json, not a job's


def resolve(bound: dict[str, ast.expr], e: ast.expr) -> ast.expr:
    """E, or the expression its name is bound to in the scope BOUND maps."""
    return bound.get(e.id, e) if isinstance(e, ast.Name) else e


def hand_written_job_states(source: str) -> list[int]:
    """The lines of SOURCE that write a job's state.json other than through harness.write_job_state:
    a write whose path is DIR / "state.json" for a DIR that is a job's, judged by its place: not a
    campaign's records, and, when a name in the same function binds it, under the job store ("jobs")."""
    found: list[int] = []
    for scope in ast.walk(ast.parse(source)):
        if not isinstance(scope, (ast.Module, ast.FunctionDef, ast.Lambda)):
            continue
        bound = {
            t.id: n.value
            for n in ast.walk(scope)
            if isinstance(n, ast.Assign)
            for t in n.targets
            if isinstance(t, ast.Name)
        }

        for call in (n for n in ast.walk(scope) if isinstance(n, ast.Call)):
            f = call.func
            name = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""
            if name not in WRITERS:
                continue
            on_path = isinstance(f, ast.Attribute) and name in ("write_text", "write_bytes", "open")  # Path's own
            target = f.value if on_path else call.args[0] if call.args else None
            mode = call.args[0:1] if on_path else call.args[1:2]
            if name == "open" and not any(isinstance(a, ast.Constant) and "w" in str(a.value) for a in mode):
                continue
            path = resolve(bound, target) if target is not None else None
            if not (isinstance(path, ast.BinOp) and isinstance(path.right, ast.Constant)):
                continue
            if path.right.value != "state.json":
                continue
            where = ast.unparse(resolve(bound, path.left))
            if any(c in where for c in CAMPAIGN_STATE) or (
                isinstance(path.left, ast.Name) and path.left.id in bound and "jobs" not in where
            ):
                continue
            found.append(call.lineno)
    return sorted(set(found))


class PruneClock(CampaignCase):
    def ended_days_ago(self, jid: str, days: float) -> None:
        data = self.job(jid)
        data["ended"] = time.time() - days * 86400
        write_job_state(self.root / "jobs" / jid, data)  # a worker may be reading it

    def pruned_hours_ago(self, hours: float) -> Path:
        mark = self.root / "jobs" / ".pruned"
        mark.parent.mkdir(exist_ok=True)
        mark.touch()
        then = time.time() - hours * 3600
        os.utime(mark, (then, then))
        return mark

    def test_a1_the_worker_prunes_on_its_clock_while_jobs_wait(self) -> None:
        old = self.submit(self.home, "--sync", "--", "true old")  # --sync runs it here, without the worker
        self.ended_days_ago(old, 30)
        self.pruned_hours_ago(48)
        self.env["CAMPAIGN_AUTO_PRUNE"] = "1"
        go = self.root / "go"
        running = self.submit(self.home, "--", f"while [ ! -e {go} ]; do sleep 0.1; done")
        deferred = self.submit(self.home, "--priority", "-1", "--after", running, "--", "true deferred")
        self.wait_until(lambda: not (self.root / "jobs" / old).exists(), timeout=60)
        self.assertIn(self.job(running)["state"], ("queued", "running"))
        self.assertEqual(self.job(deferred)["state"], "queued")
        self.assertIn(f"deleted {old}", (self.root / "jobs" / "prune.log").read_text())
        go.touch()
        self.ok(self.home, "wait", running, deferred, "--timeout", "60")
        self.assertEqual(self.job(deferred)["state"], "done")

    def test_a1_a_prunes_progress_keeps_the_worker_pulse_past_its_tick_cap(self) -> None:
        module = campaign_module()
        home = self.root / "jobs" / ".worker"
        home.mkdir(parents=True)
        (home / "pid").write_text("me")
        beat = home / "heartbeat"
        beat.touch()
        with mock.patch.dict(os.environ, self.env), mock.patch.multiple(module.worker, STALE=1.0, TICK_CAP=2.0):
            pulse = module.worker.WorkerPulse(home, "me")
            pulse.began -= 10  # the tick has run past its cap
            pulse.thread.start()
            try:
                then = time.time() - 100
                os.utime(beat, (then, then))
                time.sleep(0.6)
                self.assertLess(beat.stat().st_mtime, time.time() - 50, "a tick past its cap still beat")
                pulse.progress()  # what the prune calls after each deletion
                self.wait_until(lambda: beat.stat().st_mtime > time.time() - 5, timeout=5)
            finally:
                pulse.done.set()
                pulse.thread.join()

    def test_a2_a_prune_under_disk_warn_warns_once_and_keeps_its_daily_clock(self) -> None:
        log = self.root / "jobs" / "prune.log"

        def ran(floor: float, hours: float) -> tuple[bool, list[str], int]:
            module = campaign_module()
            mark = self.pruned_hours_ago(hours)
            log.unlink(missing_ok=True)
            env = {**self.env, "CAMPAIGN_AUTO_PRUNE": "1", "CAMPAIGN_DISK_WARN_GB": str(floor)}
            with mock.patch.dict(os.environ, env), mock.patch.object(module.disk, "notify") as told:
                done = module.disk.daily_prune(lambda: None)
            if done:
                self.assertGreater(mark.stat().st_mtime, time.time() - 60, "a prune that ran left its mark old")
            warned = (log.read_text() if log.exists() else "").count(" warning: ")
            return done, [str(c.args[0]) for c in told.call_args_list], warned

        self.assertEqual(ran(10**9, 25), (True, ["campaign: disk low"], 1))  # under disk_warn: one warning
        self.assertEqual(ran(10**9, 2), (False, [], 0))  # still daily, however low the disk
        self.assertEqual(ran(0, 2), (False, [], 0))
        self.assertEqual(ran(0, 25), (True, [], 0))  # disk to spare: no warning

    def test_a3_b_a_job_state_rewrite_is_never_read_half_written(self) -> None:
        """What test_a3_a's rewrite of a live job needs: a worker's read mid-write would record the job
        "corrupt", a terminal state it keeps, and skip the jobs that run --after it."""
        job = self.root / "jobs" / "270102-000000-000000"
        job.mkdir(parents=True)
        write_job_state(job, {"state": "running"})
        stop = job / "stop"
        reader = subprocess.Popen(
            [sys.executable, "-c", READER, str(job / "state.json"), str(stop)], stdout=subprocess.PIPE
        )
        try:
            self.wait_until((job / "ready").exists, timeout=30)
            end, i = time.time() + 1.0, 0
            while time.time() < end:
                i += 1
                write_job_state(job, {"state": "done", "ended": i, "note": "x" * 512})
        finally:
            stop.touch()
            out = reader.communicate(timeout=30)[0].decode()
        reads, torn = map(int, out.split())
        self.assertGreater(reads, 100, "the reader never overlapped the writes")
        self.assertEqual(torn, 0, f"{torn} of {reads} reads saw a half-written state.json")

    def test_a3_c_no_test_writes_a_jobs_state_by_hand(self) -> None:
        """Every test writes a job's state.json through harness.write_job_state, atomic unless asked."""
        by_hand = """
def age(self, jid):
    state = self.root / "jobs" / jid / "state.json"
    state.write_text(json.dumps(data))
def make(self, d):
    (d / "state.json").write_text("{}")
    with open(d / "state.json", "w") as f:
        f.write("{}")
    with (d / "state.json").open("w") as f:
        f.write("{}")
    (d / "state.json").open().read()
def campaigns(self, state):
    landed = self.root / "landed"
    (landed / "state.json").write_text("{}")
    (self.records / ".campaign/demo/state.json").write_text("{}")
    write_job_state(self.root / "jobs" / "x", {})
"""
        self.assertEqual(hand_written_job_states(by_hand), [4, 6, 7, 9], "the guard misjudges a write")
        tests = Path(__file__).parent
        found = {
            f"{p.name}:{line}"
            for p in sorted(tests.glob("*.py"))
            if p.name != "harness.py"
            for line in hand_written_job_states(p.read_text())
        }
        self.assertEqual(found, set(), "a test writes a job's state.json by hand: use harness.write_job_state")

    def test_a3_a_prune_mid_queue_keeps_pending_jobs_their_slots_and_afters(self) -> None:
        jobs = self.root / "jobs"
        old = self.submit(self.home, "--sync", "--", "true old")
        dep = self.submit(self.home, "--sync", "--", "true dep")  # a queued job runs --after it
        for jid in (old, dep):
            self.ended_days_ago(jid, 30)
        go = self.root / "go"
        building = f"mkdir -p build && echo x > build/obj.o && while [ ! -e {go} ]; do sleep 0.1; done"
        blocker = self.submit(self.home, "--slot", "s", "--", building)
        self.wait_until((jobs / "slots" / "s" / "build" / "obj.o").exists, timeout=60)
        waiting = self.submit(self.home, "--slot", "s", "--after", dep, "--", "true waiting")  # behind the slot
        deferred = self.submit(self.home, "--priority", "-1", "--after", blocker, "--", "true deferred")
        then = time.time() - 30 * 86400
        os.utime(jobs / "slots" / "s", (then, then))  # its age alone would not keep it
        ended: list[str] = []

        def end_the_running_job() -> None:
            """The first beat, after the prune planned: the running job ends, as if long ago."""
            if ended:
                return
            go.touch()
            self.wait_until(lambda: self.job(blocker)["state"] == "done", timeout=60)
            self.ended_days_ago(blocker, 30)
            ended.append(blocker)

        module = campaign_module()
        with mock.patch.dict(os.environ, self.env):
            module.disk.prune(14, beat=end_the_running_job)
        self.assertEqual(ended, [blocker])
        self.assertFalse((jobs / old).exists(), "the prune deleted nothing")
        self.assertTrue((jobs / dep / "spec.json").exists(), "the prune deleted a job a queued job runs after")
        self.assertEqual(self.job(blocker)["state"], "done", "a job that ended during the prune was lost")
        self.assertTrue((jobs / "slots" / "s" / "build" / "obj.o").exists(), "the slot or its build dir went")
        self.assertIn(self.job(waiting)["state"], ("queued", "running", "done"))
        self.assertIn(self.job(deferred)["state"], ("queued", "running", "done"))
        self.ok(self.home, "wait", waiting, deferred, "--timeout", "60")
        self.assertEqual((self.job(waiting)["state"], self.job(deferred)["state"]), ("done", "done"))
