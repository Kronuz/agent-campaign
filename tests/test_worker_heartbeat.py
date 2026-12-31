"""A live worker's heartbeat stays fresh through a tick of any length, so a submit takes over only a
worker that is gone (killed, stopped, or wedged past the tick cap), within the bound; a tick past the
bound logs its length and its slowest step. The 2026-12-30 shape: 161 stale-home takeovers of live
workers whose ticks ran past 60 s on a loaded host, two workers planning at once after each.

A sitecustomize holds a worker's `watch_calls` step while the hold file exists: the real loop, one
step held. Workers here read CAMPAIGN_STALE_SECONDS=10 (the harness's)."""

from __future__ import annotations

import contextlib
import os
import re
import signal
import time

import harness  # first: it puts the tools' directory on sys.path
from harness import CampaignCase, alive

BOUND = 10.0  # the harness's CAMPAIGN_STALE_SECONDS


class WorkerHeartbeat(CampaignCase):
    def setUp(self) -> None:
        super().setUp()
        self.jobs = self.root / "jobs"
        self.home_dir = self.jobs / ".worker"
        self.log = self.jobs / "worker.log"
        self.hold = self.root / "hold"
        gate = self.root / "gate"
        gate.mkdir()
        (gate / "sitecustomize.py").write_text(
            "import os, sys, time\n"
            "if sys.argv[-1:] == ['worker']:\n"
            f"    sys.path.insert(0, {str(harness.CAMPAIGN.parent)!r})\n"
            "    import campaign_tool.worker as w\n"
            "    real = w.watch_calls\n"
            "    def held():\n"
            f"        if os.path.exists({str(self.hold)!r}):\n"
            f"            open(os.path.join({str(gate)!r}, f'held.{{os.getpid()}}'), 'w').close()\n"
            f"            while os.path.exists({str(self.hold)!r}):\n"
            "                time.sleep(0.05)\n"
            "        real()\n"
            "    w.watch_calls = held\n"
        )
        self.gate = gate
        self.env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(gate), self.env.get("PYTHONPATH")]))
        self.n = 0

    def logged(self) -> str:
        return self.log.read_text() if self.log.exists() else ""

    def worker_pid(self) -> int:
        try:
            return int((self.home_dir / "pid").read_text())
        except (OSError, ValueError):
            return 0

    def beat_age(self) -> float:
        try:
            return time.time() - (self.home_dir / "heartbeat").stat().st_mtime
        except FileNotFoundError:
            return 0.0  # mid-takeover: the next home's is fresh

    def queue_one(self) -> str:
        """A distinct job (submit returns an identical live one): its submit starts a worker unless one is alive."""
        self.n += 1
        return self.submit(self.home, "--level", "none", "--", f"sleep {100 + self.n}")

    def held_worker(self) -> int:
        """A worker running a job, then held in its next tick's `watch_calls`: its pid."""
        jid = self.queue_one()
        self.wait_until(lambda: self.job(jid)["state"] == "running")
        pid = self.worker_pid()
        self.hold.touch()
        self.wait_until((self.gate / f"held.{pid}").exists)
        return pid

    def unhold(self) -> None:
        self.hold.unlink(missing_ok=True)

    def test_a_worker_held_past_twice_the_bound_beats_and_is_not_taken_over(self) -> None:
        worker = self.held_worker()
        self.addCleanup(self.unhold)
        held = time.monotonic()
        ages = []
        for at in (BOUND + 1, 1.5 * BOUND, 2 * BOUND + 1):  # each submit asks whether the worker lives
            time.sleep(max(0.0, held + at - time.monotonic()))
            ages.append(self.beat_age())
            self.queue_one()
            self.assertEqual(self.worker_pid(), worker, self.logged())
        self.assertGreaterEqual(time.monotonic() - held, 2 * BOUND)
        self.assertLess(max(ages), BOUND, ages)  # kept under half the bound plus a beat's wait, not stale
        self.unhold()
        self.wait_until(lambda: f"worker {worker} tick took" in self.logged())
        log = self.logged()
        self.assertNotIn("clears a stale home", log)
        self.assertEqual(log.count("starts a worker"), 1, log)
        self.assertEqual(self.worker_pid(), worker, log)
        self.assertTrue(alive(worker))

    def test_a_killed_worker_is_taken_over_at_the_next_submit_within_the_bound(self) -> None:
        worker = self.held_worker()
        self.addCleanup(self.unhold)
        os.kill(worker, signal.SIGKILL)
        self.wait_until(lambda: not alive(worker))
        killed = time.monotonic()
        self.queue_one()
        self.wait_until(lambda: self.worker_pid() not in (0, worker), timeout=BOUND)
        self.assertLess(time.monotonic() - killed, BOUND)
        self.assertRegex(
            self.logged(), rf"worker (\d+) clears a stale home: pid {worker} is dead\n.*worker \1 starts\n"
        )

    def test_a_stopped_worker_stops_beating_and_is_taken_over_within_the_bound(self) -> None:
        worker = self.held_worker()
        self.addCleanup(self.unhold)
        os.kill(worker, signal.SIGSTOP)
        stopped = time.monotonic()

        def end() -> None:
            with contextlib.suppress(ProcessLookupError):
                os.kill(worker, signal.SIGKILL)
                os.kill(worker, signal.SIGCONT)

        self.addCleanup(end)
        while self.worker_pid() in (0, worker) and time.monotonic() - stopped < 2 * BOUND:
            self.queue_one()
            time.sleep(0.5)
        took = time.monotonic() - stopped
        log = self.logged()
        self.assertNotIn(self.worker_pid(), (0, worker), log)
        self.assertLessEqual(took, BOUND + 5, log)  # its beat stopped with it: stale at the bound, then one submit
        self.assertRegex(log, r"clears a stale home: heartbeat \d+s old")

    def test_a_tick_past_the_bound_logs_its_length_and_slowest_step(self) -> None:
        worker = self.held_worker()
        self.addCleanup(self.unhold)
        before = self.logged()
        time.sleep(BOUND + 2)
        self.unhold()
        self.wait_until(lambda: f"worker {worker} tick took" in self.logged())
        m = re.search(
            rf"worker {worker} tick took (\d+)s, past the 10s bound: slowest step (\w+) (\d+)s", self.logged()
        )
        assert m, self.logged()
        self.assertGreaterEqual(int(m[1]), BOUND + 1)
        self.assertEqual(m[2], "watch_calls")
        self.assertGreaterEqual(int(m[3]), BOUND + 1)
        self.assertNotIn("tick took", before)  # the short ticks before it log nothing

    def test_a_tick_wedged_past_the_cap_stops_beating_and_is_taken_over(self) -> None:
        self.env["CAMPAIGN_TICK_CAP_SECONDS"] = "3"
        worker = self.held_worker()
        self.addCleanup(self.unhold)
        self.wait_until(lambda: f"worker {worker} stops beating: its tick has run" in self.logged(), timeout=BOUND)
        while self.worker_pid() in (0, worker):
            self.queue_one()
            time.sleep(0.5)
            if self.beat_age() > 3 * BOUND:
                self.fail(self.logged())
        self.assertRegex(self.logged(), r"clears a stale home: heartbeat \d+s old")
        self.unhold()
        self.wait_until(lambda: re.search(rf"worker {worker} stops: worker \d+ took the home", self.logged()))
