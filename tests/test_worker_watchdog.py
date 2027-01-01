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
import json
import os
import re
import shutil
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

    # -- A2's other side: liveness never misjudges a healthy worker

    def unreadable_ps(self) -> None:
        """ps as macOS answers under memory pressure: a live process's arguments unread, its name in
        parentheses (seen 2026-12-14 on a 12-minute-old `quiet light`)."""
        real = shutil.which("ps")
        ps = self.root / "bin" / "ps"
        ps.parent.mkdir(exist_ok=True)
        ps.write_text(
            f'#!/bin/sh\ncase "$*" in *stat=,command=*) {real} "$@" | sed -E "s/^( *[^ ]+) +.*$/\\1 (Python)/";;\n'
            f'*) exec {real} "$@";;\nesac\n'
        )
        ps.chmod(0o755)

    def test_a_worker_whose_arguments_ps_cannot_read_stays_the_one_worker(self) -> None:
        self.unreadable_ps()
        jid = self.submit(self.home, "--level", "none", "--", "sleep 30")
        self.wait_until(lambda: self.job(jid)["state"] == "running")
        worker = self.worker_pid()
        self.run_cli(self.home, "wait", jid, "--timeout", "2")  # ten ticks, each asking whether the worker lives
        self.assertEqual(self.worker_pid(), worker, self.logged())
        self.assertEqual(self.logged().count("starts a worker"), 1, self.logged())
        self.assertIn("restarts on the current code", self.ok(self.home, "worker", "--restart").out)

    def test_a_worker_under_a_long_path_is_a_worker(self) -> None:
        module = campaign_module()
        script = self.root / ("d" * 200) / ("e" * 200) / "campaign"
        script.parent.mkdir(parents=True)
        script.write_text("while :; do sleep 0.2; done\n")
        fake = subprocess.Popen(["/bin/sh", str(script), "worker"])
        self.fakes.append(fake)
        self.home_of(fake.pid)
        with self.jobs_env():
            self.assertEqual(module.worker_state()["why"], "")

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

    def test_racing_starters_on_a_dead_home_leave_one_worker_that_cleared_it_once(self) -> None:
        """Eight starters at once on a dead worker's home with a fresh heartbeat (several waits' ticks),
        six rounds, odd ones on a reused pid (ps widens the window between the check and the clear): the
        start lock lets one clear and take it; the rest decline, each logged once. A sitecustomize holds
        each starter, its code imported, until all are ready: they race in step."""
        procs: list[subprocess.Popen[bytes]] = []
        gate = self.root / "gate"
        gate.mkdir()
        (gate / "sitecustomize.py").write_text(
            "import os, sys, time\n"
            f"sys.path.insert(0, {str(harness.CAMPAIGN.parent)!r})\n"
            "import campaign_tool.worker\n"
            f"open(os.path.join({str(gate)!r}, f'ready.{{os.getpid()}}'), 'w').close()\n"
            f"while not os.path.exists({str(gate / 'go')!r}):\n"
            "    time.sleep(0.0005)\n"
        )
        env = self.env | {"PYTHONPATH": os.pathsep.join(filter(None, [str(gate), self.env.get("PYTHONPATH")]))}

        def end_all() -> None:
            for p in procs:
                with contextlib.suppress(ProcessLookupError):
                    os.kill(p.pid, signal.SIGTERM)
                p.wait()

        self.addCleanup(end_all)
        for rnd in range(6):
            if rnd:
                end_all()
                self.wait_until(lambda: not self.home_dir.exists())
                self.log.unlink()
            jid, fake = self.queued(f"sleep {20 + rnd}")  # distinct: submit returns an identical live job
            why = f"pid {fake.pid} is dead"
            if rnd % 2:
                other = subprocess.Popen(["sleep", "60"])
                self.fakes.append(other)
                (self.home_dir / "pid").write_text(str(other.pid))
                why = f"pid {other.pid} is not a worker (reused)"
            for f in gate.glob("[rg]*"):
                f.unlink()
            procs[:] = [
                subprocess.Popen(
                    [sys.executable, str(harness.CAMPAIGN), "worker"],
                    cwd=self.home,
                    env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                for _ in range(8)
            ]
            self.wait_until(lambda: len(list(gate.glob("ready.*"))) == 8)
            (gate / "go").touch()
            self.wait_until(lambda: sum(p.poll() is None for p in procs) <= 1)
            log = self.logged()
            survivors = [p.pid for p in procs if p.poll() is None]
            self.assertEqual(len(survivors), 1, log)
            self.assertEqual(self.worker_pid(), survivors[0], log)
            started = {int(x) for x in re.findall(r"worker (\d+) starts", log)}
            stopped = {int(x) for x in re.findall(r"worker (\d+) stops", log)}
            self.assertLessEqual(started - stopped, set(survivors), log)  # no worker left without a word
            self.assertNotIn("clears a stale home: no worker home", log)
            for p in procs:  # one start or decline each
                self.assertEqual(len(re.findall(rf"worker {p.pid} (?:starts|declines)", log)), 1, log)
            self.assertEqual(started, set(survivors), log)  # the lock's guarantee: one clear, one start
            self.assertEqual(re.findall(r"clears a stale home: (.*)", log), [why], log)
            self.wait_until(lambda jid=jid: self.job(jid)["state"] in ("running", "done"))  # the survivor schedules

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
        self.env["CAMPAIGN_WAIT_GRACE"] = "1"  # a tick's work counts as blocked past 1 s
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
        self.assertLess(took, 2 + 1 + 3)  # N, one tick, and the command's start
        self.assertIn("still waiting after 2s: a tick blocked in", r.out)
        self.assertIn("past its --timeout 2, blocked in", self.logged())

    def test_a_commits_wait_returns_by_its_timeout_while_a_writer_holds_the_state_lock(self) -> None:
        self.env["CAMPAIGN_WAIT_GRACE"] = "1"
        self.started("one")
        lock = self.records_git(self.home) / "campaign.lock"
        with open(lock, "a") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)  # a command writing the state, for as long as it takes
            began = time.time()
            try:
                r = self.run_cli(self.home, "wait", "--commits", "--timeout", "2", timeout=30)
            except subprocess.TimeoutExpired:
                self.fail("wait --commits overran its --timeout 2 by 28 s")
            took = time.time() - began
        self.assertEqual(r.code, 3, r.text)
        self.assertLess(took, 2 + 1 + 3)
        self.assertIn("woken by: timeout after 2s (no new to-do)", r.out)
        self.assertIn("a tick blocked in", r.out)

    # -- A5's other side: the deadline never cuts a healthy wait

    def github_ci(self, gh_seconds: float) -> None:
        """A quest waiting on CI on GitHub, where gh answers "queued" after GH_SECONDS."""
        self.env.update(CAMPAIGN_IDLE="0", CAMPAIGN_TODO_TICK="0")
        state = self.state()
        state["ci"] = "github"
        (self.records / ".campaign/demo/state.json").write_text(json.dumps(state))
        self.git(self.records, "commit", "-q", "-am", "require CI")
        gh = self.root / "bin" / "gh"
        gh.parent.mkdir(exist_ok=True)
        queued = '[{"name": "build", "status": "queued", "conclusion": ""}]'
        gh.write_text(f"#!/bin/sh\nsleep {gh_seconds}\necho '{queued}'\n")
        gh.chmod(0o755)
        wt = self.started("oncl", files="oncl.py")
        self.commit(wt, {"oncl.py": "done\n"})
        journal = self.record_path(wt, ".campaign/demo/journal/oncl.md")
        journal.write_text(re.sub(r"^State:.*$", "State: waiting on CI", journal.read_text(), count=1, flags=re.M))

    def test_a_tick_whose_work_outlasts_the_wait_tick_is_not_cut(self) -> None:
        self.github_ci(1.5)  # GitHub answers slower than the 0.2 s tick: work, not a block
        r = self.run_cli(self.home, "wait", "--commits", "--timeout", "1", timeout=60)
        self.assertNotIn("blocked in", r.out, r.text)
        self.assertIn("woken by:", r.out)
        self.assertNotIn("blocked in", self.logged())

    def test_a_wait_cut_by_its_deadline_leaves_without_awaiting_github(self) -> None:
        self.github_ci(40)  # GitHub hangs; each gh call gives up after 30 s, in threads the exit awaits
        self.env["CAMPAIGN_WAIT_GRACE"] = "1"
        began = time.time()
        r = self.run_cli(self.home, "wait", "--commits", "--timeout", "1", timeout=60)
        self.assertLess(time.time() - began, 1 + 1 + 3)
        self.assertEqual(r.code, 3, r.text)
        self.assertIn("a tick blocked in", r.out)

    def test_a_job_waits_last_sleep_ends_at_its_timeout(self) -> None:
        module = campaign_module()
        now = time.time()
        self.assertEqual(module.wait.nap(5.0, now, 0), 5.0)  # no timeout: the whole tick
        self.assertLessEqual(module.wait.nap(5.0, now - 1.5, 2), 0.5)  # never past start + timeout
        self.assertEqual(module.wait.nap(5.0, now - 3, 2), 0.0)
        self.assertEqual(module.wait.nap(0.2, now, 2), 0.2)

    def test_the_deadline_passes_a_tick_that_suppresses_errors(self) -> None:
        module = campaign_module()
        began = time.time()
        with self.assertRaises(module.wait.Overran), module.wait.deadline(0.2), contextlib.suppress(Exception):
            time.sleep(5)  # as a tick's `except Exception` around a call that hangs
        self.assertLess(time.time() - began, 2)

    def test_a_job_wait_ends_by_its_own_clock_not_the_deadline(self) -> None:
        self.env["CAMPAIGN_WAIT_GRACE"] = "1"
        jid = self.submit(self.home, "--level", "none", "--", "sleep 30")
        r = self.run_cli(self.home, "wait", jid, "--timeout", "2", timeout=30)
        self.assertEqual(r.code, 3, r.text)
        self.assertIn(f"still pending after 2s: {jid}", r.out)
        self.assertNotIn("blocked in", r.out)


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
