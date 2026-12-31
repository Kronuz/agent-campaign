"""A job waiting on its build slot's lock ends at its cancel or its limit, holding nothing; no job starts,
from the worker or `--sync`, in a slot a running job holds (`slot_claim`, the one rule both use); and
status and brief flag a running job past its --minutes whose runner has no child process. The
2026-12-13 shape (detent msg-530): a built exclusive drain kept slot S while it waited for its hold, and
a light job for S, started by `--sync`, waited in `slot_lock` forever and kept the drain out."""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any
from unittest import mock

import harness  # first: it puts the tools' directory on sys.path
from harness import CampaignCase, campaign_module

GO_WAIT = "while [ ! -e {go} ]; do sleep 0.1; done"


class SlotDeadlock(CampaignCase):
    def setUp(self) -> None:
        super().setUp()
        self.c = self.git(self.home, "rev-parse", "HEAD")
        self.jobs = self.root / "jobs"
        self.slot = self.jobs / "slots" / "s"
        self.module = campaign_module()

    def jobs_env(self) -> Any:
        return mock.patch.dict(os.environ, {"CAMPAIGN_JOBS": str(self.jobs)})

    def in_slot(self, *args: str) -> list[str]:
        return ["job", "submit", "--slot", "s", "--commit", self.c, "--force", *args]

    def cli(self, *args: str) -> subprocess.Popen[str]:
        """The command running in the background, its output kept; killed at cleanup if still running."""
        p = subprocess.Popen(
            [sys.executable, str(harness.CAMPAIGN), *args],
            cwd=self.home,
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        self.addCleanup(self.stop, p)
        return p

    def stop(self, p: subprocess.Popen[Any]) -> None:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(p.pid, signal.SIGKILL)
        p.communicate() if p.stdout else p.wait()

    def ids(self) -> set[str]:
        return {p.parent.name for p in self.jobs.glob("*/spec.json")}

    def new_job(self, before: set[str]) -> str:
        self.wait_until(lambda: len(self.ids() - before) == 1, timeout=60)
        return (self.ids() - before).pop()

    def seen(self, jid: str) -> dict[str, Any]:
        try:
            return self.job(jid)
        except (FileNotFoundError, ValueError):
            return {}

    def holder(self) -> Any:
        """Holds the slot's lock from this process, as a job's runner would."""
        with self.jobs_env():
            fh = self.module.slot_lock_try(self.slot)
        self.assertIsNotNone(fh)
        self.addCleanup(fh.close)
        return fh

    def held(self) -> bool:
        """Whether some process holds the slot's lock (this one's own open handle counts)."""
        with self.jobs_env():
            fh = self.module.slot_lock_try(self.slot)
        if fh is None:
            return True
        fh.close()
        return False

    def built_slot(self) -> None:
        """Slot S checked out by one passed job, so a waiter's end can be checked against it."""
        jid = self.ok(self.home, *self.in_slot("--sync", "--", "echo first > first.txt")).out.split()[0]
        self.assertEqual(self.job(jid)["state"], "done")

    def waiting(self, jid: str) -> None:
        """JID's runner is past its claim, beating, and its command has not begun: it waits on the lock."""
        self.wait_until(lambda: self.seen(jid).get("state") == "running" and self.seen(jid).get("runner"), 60)
        time.sleep(1.5)
        self.assertEqual(self.seen(jid).get("state"), "running")
        self.assertFalse((self.jobs / jid / "a1" / "began").exists())

    def assert_held_nothing(self, jid: str, stamp: str) -> None:
        """JID ended without its command, the holder's lock, slot and stamp untouched."""
        self.assertFalse((self.jobs / jid / "a1" / "began").exists())
        self.assertTrue(self.held(), "the waiter released a lock it did not hold")
        self.assertEqual(self.git(self.slot, "rev-parse", "HEAD"), self.c)
        self.assertEqual((self.slot / "first.txt").read_text(), "first\n")
        self.assertEqual(self.jobs.joinpath("slots", "s.commit").read_text(), stamp)

    # -- A1: a wait on the slot's lock ends at its cancel or its limit

    def test_a1_a_job_waiting_on_its_slots_lock_ends_cancelled_once_cancelled(self) -> None:
        self.built_slot()
        stamp = self.jobs.joinpath("slots", "s.commit").read_text()
        self.holder()
        before = self.ids()
        sync = self.cli(*self.in_slot("--sync", "--", "echo waiter >> ran.txt"))
        jid = self.new_job(before)
        self.waiting(jid)
        self.ok(self.home, "job", "cancel", jid)
        self.wait_until(lambda: self.seen(jid).get("state") == "cancelled", timeout=20)
        st = self.job(jid)
        self.assertEqual((st["state"], st["exit"], st.get("attempt", 1)), ("cancelled", -1, 1), st)
        self.assert_held_nothing(jid, stamp)
        self.assertFalse((self.slot / "ran.txt").exists())
        self.assertEqual(sync.wait(timeout=60), 1)  # --sync reports the job it ran: not done

    def test_a1_a_job_waiting_on_its_slots_lock_ends_timeout_past_its_limit(self) -> None:
        self.built_slot()
        stamp = self.jobs.joinpath("slots", "s.commit").read_text()
        self.holder()
        self.env["CAMPAIGN_WAIT_MAX"] = "4"
        before = self.ids()
        began = time.time()
        sync = self.cli(*self.in_slot("--sync", "--", "echo waiter >> ran.txt"))
        jid = self.new_job(before)
        self.wait_until(lambda: self.seen(jid).get("state") == "timeout", timeout=30)
        st = self.job(jid)
        self.assertEqual((st["state"], st["exit"], st.get("attempt", 1)), ("timeout", -1, 1), st)
        self.assertGreaterEqual(float(st["ended"]) - float(st["claimed"]), 4.0)
        self.assertLess(time.time() - began, 30)
        self.assert_held_nothing(jid, stamp)
        self.assertEqual(sync.wait(timeout=60), 1)

    # -- A2: the msg-530 shape replayed

    def built_drain(self) -> tuple[str, Path, str]:
        """A light job running outside the slot until GO, and an exclusive drain with a build in slot S,
        built and waiting for its hold (the worker admits a drain only when no light job runs): the
        drain's runner holds S's lock. Returns (the light job, GO, the drain)."""
        self.env.update(CAMPAIGN_DRAIN_WAIT="0", CAMPAIGN_DRAIN_SLACK="0")
        go = self.root / "go"
        busy = self.submit(self.home, "--force", "--minutes", "5", "--", GO_WAIT.format(go=go))
        self.wait_until((self.jobs / busy / "a1" / "began").exists, timeout=60)
        drain = self.ok(
            self.home,
            *self.in_slot("--level", "exclusive", "--minutes", "2", "--build", 'echo "$JOB_ID" > built.txt'),
            "--",
            'echo "$JOB_ID" >> ran.txt',
        ).out.split()[0]
        self.wait_until(lambda: self.seen(drain).get("phase") == "built", timeout=60)
        self.assertEqual(self.job(drain)["build"]["exit"], 0)
        self.assertTrue(self.held(), "the built drain keeps its slot's lock")
        return busy, go, drain

    def ends_after(self, drain: str, light: str) -> None:
        """DRAIN ran its command and passed; LIGHT passed after it, in the slot it left."""
        self.ok(self.home, "wait", drain, light, "--timeout", "90", timeout=120)
        d, s = self.job(drain), self.job(light)
        self.assertEqual((d["state"], d.get("attempt", 1)), ("done", 1), d)
        self.assertEqual((s["state"], s.get("attempt", 1)), ("done", 1), s)
        self.assertGreaterEqual(float(s["started"]), float(d["ended"]), "the light job started in a held slot")
        self.assertEqual((self.slot / "ran.txt").read_text().split(), [drain, light])

    def held_back(self, jid: str, drain: str) -> None:
        """Over two whole worker ticks, JID stays queued while the drain keeps waiting, built."""
        for _ in range(2):
            self.worker_ticked()
            self.assertEqual(self.seen(jid).get("state"), "queued", self.seen(jid))
            self.assertEqual(self.seen(drain).get("phase"), "built")

    def test_a2_a3_a_light_job_for_a_built_drains_slot_waits_queued_for_the_worker(self) -> None:
        _, go, drain = self.built_drain()
        light = self.submit(self.home, *self.in_slot("--", 'echo "$JOB_ID" >> ran.txt')[2:])
        self.held_back(light, drain)
        go.touch()
        self.ends_after(drain, light)

    def test_a2_a3_a_sync_light_job_for_a_built_drains_slot_is_left_to_the_worker(self) -> None:
        _, go, drain = self.built_drain()
        before = self.ids()
        sync = self.cli(*self.in_slot("--sync", "--", 'echo "$JOB_ID" >> ran.txt'))
        light = self.new_job(before)
        self.held_back(light, drain)
        go.touch()
        self.ends_after(drain, light)
        out, err = sync.communicate(timeout=60)
        self.assertEqual(sync.returncode, 0, out + err)
        self.assertIn(f"{light}: another job holds its build slot s; the worker starts it after", err)

    def test_a2_a_light_job_already_waiting_on_a_built_drains_slot_ends_at_its_cancel(self) -> None:
        """The record msg-530 left: a light job started before the rule (here claimed and run by hand, as
        main's --sync did) waits on the lock, counted as running light work, so the drain is not admitted
        after the other light job ends. Its cancel ends it, holding nothing; the drain then runs."""
        _, go, drain = self.built_drain()
        light = self.submit(self.home, *self.in_slot("--", 'echo "$JOB_ID" >> ran.txt')[2:])
        with self.jobs_env():
            self.assertTrue(self.module.claim(self.module.load_job(self.jobs / light)))
        with open(self.jobs / light / "runner.log", "ab") as log:
            runner = subprocess.Popen(
                [sys.executable, str(harness.CAMPAIGN), "_run", str(self.jobs / light)],
                cwd=self.jobs,
                env=self.env,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
                start_new_session=True,
            )
        self.addCleanup(self.stop, runner)
        self.waiting(light)
        go.touch()
        for _ in range(2):  # the deadlock's shape: the drain waits for the waiter
            self.worker_ticked()
            self.assertEqual(self.seen(drain).get("phase"), "built")
        self.ok(self.home, "job", "cancel", light)
        self.wait_until(lambda: self.seen(light).get("state") == "cancelled", timeout=20)
        self.assertEqual(runner.wait(timeout=30), 0)
        st = self.job(light)
        self.assertEqual((st["state"], st["exit"]), ("cancelled", -1), st)
        self.assertFalse((self.jobs / light / "a1" / "began").exists())
        self.ok(self.home, "wait", drain, "--timeout", "90", timeout=120)
        d = self.job(drain)
        self.assertEqual((d["state"], d.get("attempt", 1)), ("done", 1), d)
        self.assertEqual((self.slot / "ran.txt").read_text().split(), [drain])

    # -- A3: the start rule, one predicate for the plan and the claim

    def record(self, jid: str, state: str, slot: str = "s", **st: Any) -> dict[str, Any]:
        d = self.jobs / jid
        d.mkdir(parents=True)
        spec: dict[str, Any] = {"cmd": "true", "level": "light", "minutes": 1, "slot": slot, "commit": self.c}
        spec.update(repo=str(self.home), cwd="", campaign="", quest="", submitted=time.time(), after=[], priority=1)
        (d / "spec.json").write_text(json.dumps(spec))
        (d / "state.json").write_text(json.dumps({"state": state, **st}))
        with self.jobs_env():
            job: dict[str, Any] = self.module.load_job(d)
        return job

    def test_a3_slot_claim_refuses_a_slot_a_running_job_holds(self) -> None:
        drain = self.record("261214-000000-aaaaaa", "running", phase="built")
        drain["spec"]["level"] = "exclusive"
        light = self.record("261214-000001-bbbbbb", "queued")
        other = self.record("261214-000002-cccccc", "queued", slot="t")
        with self.jobs_env():
            self.assertEqual(self.module.held_slots(self.module.all_jobs()), {"s"})
            self.assertFalse(self.module.slot_claim(light))
            self.assertEqual(self.job(light["id"])["state"], "queued")
            self.assertFalse((light["dir"] / "claim").exists())
            self.assertTrue(self.module.slot_claim(other))  # another slot's job starts
            (drain["dir"] / "state.json").write_text(json.dumps({"state": "done", "exit": 0}))
            self.assertTrue(self.module.slot_claim(light))
        self.assertEqual(self.job(light["id"])["state"], "running")

    def test_a3_the_plan_starts_no_job_in_a_slot_a_running_job_holds(self) -> None:
        now = time.time()
        drain = self.record("261214-000000-aaaaaa", "running", phase="built", claimed=now - 60)
        drain["spec"].update(level="exclusive", build="make", submitted=now - 600)
        drain["state"]["build"] = {"started": now - 60, "ended": now - 30, "exit": 0}
        busy = self.record("261214-000001-bbbbbb", "running", slot="", claimed=now - 60, started=now - 60)
        light = self.record("261214-000002-cccccc", "queued")
        other = self.record("261214-000003-dddddd", "queued", slot="t")
        with self.jobs_env(), mock.patch.dict(os.environ, {"CAMPAIGN_LIGHT_JOBS": "4"}):  # any host's CPUs
            started = {j["id"] for j in self.module.plan([drain, busy, light, other], now, {})[0]}
            self.assertNotIn(light["id"], started)
            self.assertIn(other["id"], started)
            drain["state"] = {"state": "done", "exit": 0, "ended": now}
            started = {j["id"] for j in self.module.plan([drain, busy, light, other], now, {})[0]}
            self.assertIn(light["id"], started)

    def test_a3_two_starters_never_claim_two_jobs_into_one_slot(self) -> None:
        """The worker and a --sync claim at once: the check and the claim are one step, so one wins, however
        slow a claim is (each widened here to 50 ms past its check)."""
        real = self.module.runner.claim

        def slow(job: dict[str, Any]) -> bool:
            time.sleep(0.05)
            return bool(real(job))

        def start(job: dict[str, Any], gate: threading.Barrier, won: list[bool]) -> None:
            gate.wait()
            won.append(bool(self.module.slot_claim(job)))

        for n in range(5):
            pair = [self.record(f"261214-00{n}00{k}-{k}{n}{k}{n}{k}{n}", "queued", slot=f"s{n}") for k in range(2)]
            won: list[bool] = []
            gate = threading.Barrier(2)
            with self.jobs_env(), mock.patch.object(self.module.runner, "claim", slow):
                threads = [threading.Thread(target=start, args=(j, gate, won)) for j in pair]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(timeout=30)
            self.assertEqual(sorted(won), [False, True], f"round {n}")

    def test_a3_a_worker_tick_starts_no_job_in_a_slot_held_since_its_plan(self) -> None:
        """Review F1: the worker's start loop claims through `slot_claim`. A tick whose plan read the
        store before a job in slot S began running (here plan returns L for S while a record in S runs)
        leaves L queued: no claim, no runner."""
        holder = self.record("261214-000000-aaaaaa", "running", claimed=time.time())
        (holder["dir"] / "heartbeat").touch()
        light = self.record("261214-000001-bbbbbb", "queued")
        tick = self.root / "tick.py"
        tick.write_text(
            "import argparse, os, signal, sys\n"
            f"sys.path.insert(0, {str(harness.CAMPAIGN.parent)!r})\n"
            "from campaign_tool import jobs, todo, worker\n"
            "def plan(js, now, turn, charges=None, quiet_holds=None, **_):\n"
            "    os.kill(os.getpid(), signal.SIGTERM)  # the worker stops after this tick's starts\n"
            "    return [jobs.load_job(jobs.jobs_dir() / sys.argv[1])], [], {}\n"
            "worker.plan, worker.watch_calls, todo.lead_todo = plan, lambda: None, lambda *a: False\n"
            "sys.exit(worker.cmd_worker(argparse.Namespace(restart=False)))\n"
        )
        p = subprocess.run(
            [sys.executable, str(tick), light["id"]], env=self.env, capture_output=True, text=True, timeout=60
        )
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.job(light["id"])["state"], "queued", "the tick started a job in a held slot")
        self.assertFalse((light["dir"] / "claim").exists())
        self.assertFalse((light["dir"] / "runner.log").exists())

    def test_a3_sync_says_why_it_left_a_job_to_the_worker(self) -> None:
        """Review F3: still queued, its slot is held; claimed since, the worker took it first."""
        self.record("261214-000000-aaaaaa", "running")
        light = self.record("261214-000001-bbbbbb", "queued")
        with self.jobs_env():
            self.assertFalse(self.module.slot_claim(light))
            said = self.module.unclaimed(light)
            self.assertEqual(said, "another job holds its build slot s; the worker starts it after")
            self.assertTrue(self.module.claim(light))  # the worker's
            self.assertEqual(self.module.unclaimed(light), "the worker started it first")

    # -- A4: a running job whose runner waits on nothing it started

    def runner_like(self, shell: str) -> subprocess.Popen[bytes]:
        p = subprocess.Popen(["sh", "-c", shell], start_new_session=True)
        self.addCleanup(self.stop, p)
        return p

    def running(self, jid: str, runner: int, minutes: int, ran: float) -> None:
        with self.jobs_env():
            boot = self.module.boot_id()
        self.record(jid, "running", slot="", runner=runner, sid=runner, started=time.time() - ran, attempt=1)
        spec = json.loads((self.jobs / jid / "spec.json").read_text())
        spec.update(minutes=minutes, what=f"stuck {jid}")
        (self.jobs / jid / "spec.json").write_text(json.dumps(spec))
        st = json.loads((self.jobs / jid / "state.json").read_text())
        st.update(host=self.module.HOST, boot=boot)
        (self.jobs / jid / "state.json").write_text(json.dumps(st))
        (self.jobs / jid / "heartbeat").touch()

    def test_a4_status_and_brief_flag_a_runner_with_no_child_past_its_minutes(self) -> None:
        lone = self.runner_like("exec sleep 120")  # no child: the shell became the sleep
        parent = self.runner_like("sleep 120 & wait")  # its child runs
        young = self.runner_like("exec sleep 120")
        self.wait_until(lambda: any(p == parent.pid for p, _ in self.module.proc_table().values()))
        self.running("261214-000010-aaaaaa", lone.pid, 1, 180)
        self.running("261214-000011-bbbbbb", parent.pid, 1, 180)
        self.running("261214-000012-cccccc", young.pid, 5, 180)
        with self.jobs_env():
            lines = self.module.childless(self.module.all_jobs(), time.time())
        self.assertEqual(len(lines), 1, lines)
        self.assertTrue(lines[0].startswith("261214-000010-aaaaaa (stuck 261214-000010-aaaaaa) has run 3 min"), lines)
        self.assertIn(f"past its --minutes 1, and its runner {lone.pid} has no child process", lines[0])
        for command in (("status",), ("brief",)):
            out = self.ok(self.home, *command).out
            self.assertIn(lines[0].split(" has run")[0], out, command)
            self.assertIn(f"its runner {lone.pid} has no child process", out, command)
            self.assertNotIn(f"its runner {parent.pid}", out, command)
            self.assertNotIn(f"its runner {young.pid}", out, command)
