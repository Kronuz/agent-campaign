"""A dead, reused or stale worker is told from a live one by its pid and its heartbeat, and the next wait
tick starts one, orphaned so that a stopped caller's process tree never takes it along; a worker that
declines to start, or stops, says why in worker.log; status shows the worker's pid and heartbeat and
flags it down with jobs queued; and `campaign wait --timeout N` returns by N plus one tick whatever its
tick blocks on. The 2026-12-14 shape (xapiand msg-534): an agent harness stopped a call whose wait had
started the worker, its tree kill SIGTERMed the worker, which left without a word, and the waits that
should have restarted it were blocked past their --timeout."""

from __future__ import annotations

import contextlib
import fcntl
import os
import signal
import subprocess
import sys
import time
from typing import Any
from unittest import mock

import harness  # first: it puts the tools' directory on sys.path
from harness import CampaignCase, alive, campaign_module


class WorkerWatchdog(CampaignCase):
    def setUp(self) -> None:
        super().setUp()
        self.jobs = self.root / "jobs"
        self.home_dir = self.jobs / ".worker"
        self.log = self.jobs / "worker.log"
        self.fakes: list[subprocess.Popen[bytes]] = []
        self.addCleanup(self.stop_fakes)

    def stop_fakes(self) -> None:
        for p in self.fakes:
            with contextlib.suppress(ProcessLookupError):
                p.kill()
            p.wait()

    def jobs_env(self) -> Any:
        return mock.patch.dict(os.environ, {"CAMPAIGN_JOBS": str(self.jobs)})

    def fake_worker(self) -> subprocess.Popen[bytes]:
        """A live process whose command line reads as a worker's (`... campaign worker`)."""
        script = self.root / "fake" / "campaign"
        script.parent.mkdir(exist_ok=True)
        script.write_text("while :; do sleep 0.2; done\n")
        p = subprocess.Popen(["/bin/sh", str(script), "worker"])
        self.fakes.append(p)
        return p

    def home_of(self, pid: int, beat_age: float = 0.0) -> None:
        """The worker home naming PID, its heartbeat BEAT_AGE seconds old."""
        self.jobs.mkdir(exist_ok=True)
        self.home_dir.mkdir(exist_ok=True)
        (self.home_dir / "pid").write_text(str(pid))
        beat = self.home_dir / "heartbeat"
        beat.touch()
        os.utime(beat, (time.time() - beat_age, time.time() - beat_age))

    def dead_pid(self) -> int:
        p = subprocess.Popen(["true"])
        p.wait()
        return p.pid

    def queued(self, cmd: str = "true") -> tuple[str, subprocess.Popen[bytes]]:
        """A job queued while no worker runs: a fake worker holds the home through the submit, then dies
        (its heartbeat stays fresh)."""
        fake = self.fake_worker()
        self.home_of(fake.pid)
        jid = self.submit(self.home, "--level", "none", "--", cmd)
        self.assertEqual(self.job(jid)["state"], "queued")
        fake.kill()
        fake.wait()
        return jid, fake

    def worker_pid(self) -> int:
        return int((self.home_dir / "pid").read_text())

    def logged(self) -> str:
        return self.log.read_text() if self.log.exists() else ""

    # -- A2: liveness by pid and heartbeat

    def test_a_dead_worker_with_a_fresh_heartbeat_is_not_alive(self) -> None:
        module = campaign_module()
        pid = self.dead_pid()
        self.home_of(pid)
        with self.jobs_env():
            self.assertFalse(module.worker_alive())
            self.assertEqual(module.worker_state()["why"], f"pid {pid} is dead")

    def test_a_reused_pid_with_a_fresh_heartbeat_is_not_a_worker(self) -> None:
        module = campaign_module()
        other = subprocess.Popen(["sleep", "30"])
        self.fakes.append(other)
        self.home_of(other.pid)
        with self.jobs_env():
            self.assertFalse(module.worker_alive())
            self.assertEqual(module.worker_state()["why"], f"pid {other.pid} is not a worker (reused)")

    def test_a_live_worker_is_alive_until_its_heartbeat_is_stale(self) -> None:
        module = campaign_module()
        fake = self.fake_worker()
        self.home_of(fake.pid)
        with self.jobs_env():
            for _ in range(20):  # every look, not one
                state = module.worker_state()
                self.assertEqual((state["pid"], state["why"]), (fake.pid, ""))
            self.assertTrue(module.worker_alive())
            self.home_of(fake.pid, beat_age=90)  # past STALE, which the module read at its load (60)
            self.assertFalse(module.worker_alive())
            self.assertEqual(module.worker_state()["why"], "heartbeat 90s old")

    def test_the_next_wait_tick_starts_a_worker_whose_pid_died_with_a_fresh_heartbeat(self) -> None:
        jid, fake = self.queued()
        r = self.run_cli(self.home, "wait", jid, "--timeout", "8")
        self.assertEqual(r.code, 0, r.text)
        self.assertEqual(self.job(jid)["state"], "done")
        self.assertIn(f"starts a worker: jobs are queued and pid {fake.pid} is dead", self.logged())

    def test_a_worker_a_wait_started_survives_the_tree_kill_of_that_wait(self) -> None:
        """The 03:25 death: a harness that stops a call SIGTERMs every process descended from it."""
        fake = self.fake_worker()
        self.home_of(fake.pid)
        jid = self.submit(self.home, "--level", "none", "--", "sleep 30")
        fake.kill()
        fake.wait()
        self.home_of(fake.pid, beat_age=30)  # dead and stale: any version of wait starts a worker at once
        waiter = subprocess.Popen(
            [sys.executable, str(harness.CAMPAIGN), "wait", jid, "--timeout", "60"],
            cwd=self.home,
            env=self.env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(waiter.wait)
        self.addCleanup(lambda: waiter.poll() is None and waiter.kill())
        self.wait_until(
            lambda: self.home_dir.exists() and self.worker_pid() != fake.pid and self.job(jid)["state"] == "running"
        )
        worker = self.worker_pid()
        for pid in [waiter.pid, *descendants(waiter.pid)]:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGTERM)
        waiter.wait(10)
        time.sleep(2)  # past the worker's tick: a SIGTERMed worker has left by now
        self.assertTrue(alive(worker), "the worker died with the wait that started it")
        self.assertEqual(self.worker_pid(), worker)
        self.assertNotIn(f"worker {worker} stops", self.logged())

    # -- A3: a worker that declines, or stops, says why; a stale home is cleared

    def test_a_worker_declining_a_held_home_logs_why(self) -> None:
        fake = self.fake_worker()
        self.home_of(fake.pid)
        r = self.run_cli(self.home, "worker", timeout=30)
        self.assertEqual(r.code, 0, r.text)
        self.assertRegex(self.logged(), rf"worker \d+ declines: worker {fake.pid} holds the home \(heartbeat \d+s\)")
        self.assertEqual(self.worker_pid(), fake.pid)

    def test_a_stale_home_is_cleared_and_taken(self) -> None:
        pid = self.dead_pid()
        self.home_of(pid, beat_age=30)
        r = self.run_cli(self.home, "worker", timeout=30)  # nothing queued: it starts, then stops
        self.assertEqual(r.code, 0, r.text)
        log = self.logged()
        self.assertRegex(log, rf"worker (\d+) clears a stale home: pid {pid} is dead\n.*worker \1 starts\n")
        self.assertRegex(log, r"worker \d+ stops: no job queued or running")
        self.assertFalse(self.home_dir.exists())

    def test_a_stale_home_that_cannot_be_cleared_is_logged(self) -> None:
        pid = self.dead_pid()
        self.home_of(pid, beat_age=30)
        self.log.touch()
        self.jobs.chmod(0o555)  # no rename, no new home
        try:
            r = self.run_cli(self.home, "worker", timeout=30)
        finally:
            self.jobs.chmod(0o755)
        self.assertEqual(r.code, 1, r.text)
        self.assertRegex(
            self.logged(), r"worker \d+ declines: no home of its own can be put in place: .*[Pp]ermission denied"
        )
        self.assertEqual(self.worker_pid(), pid)

    def test_a_worker_stopped_by_a_signal_logs_it(self) -> None:
        jid, _ = self.queued("sleep 30")
        self.run_cli(self.home, "wait", jid, "--timeout", "1")  # starts the worker
        self.wait_until(lambda: self.home_dir.exists() and alive(self.worker_pid()))
        worker = self.worker_pid()
        os.kill(worker, signal.SIGTERM)
        self.wait_until(lambda: not alive(worker))
        self.assertIn(f"worker {worker} stops after its tick: SIGTERM", self.logged())
        self.assertIn(f"worker {worker} stops: asked to", self.logged())

    # -- A4: status shows the worker

    def test_status_shows_a_live_workers_pid_and_heartbeat(self) -> None:
        fake = self.fake_worker()
        self.home_of(fake.pid, beat_age=3)
        out = self.ok(self.home, "status").out
        self.assertRegex(out, rf"worker: pid {fake.pid}, heartbeat [34]s")

    def test_status_flags_a_dead_worker_with_jobs_queued(self) -> None:
        _, fake = self.queued()
        out = self.ok(self.home, "status").out
        self.assertIn(f"worker: down (pid {fake.pid} is dead) with jobs queued", out)
        self.assertIn(f"1 job queued and no worker runs: pid {fake.pid} is dead", self.ok(self.home, "check").text)

    # -- A5: the timeout holds whatever the tick blocks on

    def test_a_job_wait_returns_by_its_timeout_when_a_store_read_hangs(self) -> None:
        jid, _ = self.queued()
        state = self.jobs / jid / "state.json"
        state.unlink()
        os.mkfifo(state)  # a read that never returns, as a hung disk's
        began = time.time()
        try:
            r = self.run_cli(self.home, "wait", jid, "--timeout", "2", timeout=30)
        except subprocess.TimeoutExpired:
            self.fail("wait overran its --timeout 2 by 28 s")
        finally:
            state.unlink()  # tearDown reads every state.json
        took = time.time() - began
        self.assertEqual(r.code, 3, r.text)
        self.assertLess(took, 2 + 0.2 + 3)  # N, one tick, and the command's start
        self.assertIn("still waiting after 2s: a tick blocked in", r.out)
        self.assertIn("past its --timeout 2, blocked in", self.logged())

    def test_a_commits_wait_returns_by_its_timeout_while_a_writer_holds_the_state_lock(self) -> None:
        self.started("one")
        lock = self.home / ".git" / "campaign.lock"
        with open(lock, "a") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)  # a command writing the state, for as long as it takes
            began = time.time()
            try:
                r = self.run_cli(self.home, "wait", "--commits", "--timeout", "2", timeout=30)
            except subprocess.TimeoutExpired:
                self.fail("wait --commits overran its --timeout 2 by 28 s")
            took = time.time() - began
        self.assertEqual(r.code, 3, r.text)
        self.assertLess(took, 2 + 0.2 + 3)
        self.assertIn("woken by: timeout after 2s (no new to-do)", r.out)
        self.assertIn("a tick blocked in", r.out)


def descendants(pid: int) -> list[int]:
    """Every process below PID, by parent pid: what an agent harness's tree kill reaches."""
    out = subprocess.run(["ps", "-A", "-o", "pid=,ppid="], capture_output=True, text=True).stdout
    children: dict[int, list[int]] = {}
    for line in out.splitlines():
        child, parent = map(int, line.split())
        children.setdefault(parent, []).append(child)
    found: list[int] = []
    todo = [pid]
    while todo:
        for child in children.get(todo.pop(), []):
            found.append(child)
            todo.append(child)
    return found
