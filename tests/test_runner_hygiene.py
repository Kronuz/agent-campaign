"""A job's processes die with it, and half-made state recovers itself: a process that left the job's
session (setsid, a daemon) carries the job's mark and is stopped at its end, cancel, deadline or
reap; a live runner with nothing running past its minutes and hold wait is reaped; a slot without
.git is removed whole (ACLs and modes cleared) before it is made again; `start` clears the clean,
commitless worktree and branch an interrupted start left; a requeue keeps the job's voids; and a
--build runs at the checkout's root, its command in --cwd."""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from harness import CAMPAIGN, CampaignCase, alive, campaign_module, write_job_state
from test_traced_parity import STANDIN

# forks twice and leaves the session, so neither its group nor its session is the job's; then it
# names itself in $JOB_OUT/daemon and sleeps
DAEMON = "python3 -c " + shlex.quote(
    "import os, sys, time\n"
    "if os.fork(): sys.exit(0)\n"
    "os.setsid()\n"
    "if os.fork(): sys.exit(0)\n"
    "out = os.environ['JOB_OUT']\n"
    "open(out + '/daemon.tmp', 'w').write(str(os.getpid()))\n"
    "os.rename(out + '/daemon.tmp', out + '/daemon')\n"
    "devnull = os.open(os.devnull, os.O_RDWR)\n"
    "[os.dup2(devnull, fd) for fd in (0, 1, 2)]\n"
    "time.sleep(600)\n"
)


def kill(pid: int) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):  # gone, or its pid reused
        os.kill(pid, signal.SIGKILL)


def command(pid: int) -> str:
    """PID's command line as `ps` shows it, as `stalled` reads it; "" once it is gone."""
    return subprocess.run(
        ["ps", "-ww", "-o", "command=", "-p", str(pid)], capture_output=True, text=True
    ).stdout.strip()


class Daemons(CampaignCase):
    """A1: every process a job started dies with it, one that called setsid and daemonized included."""

    def daemon(self, jid: str) -> int:
        path = self.root / "jobs" / jid / "a1" / "out" / "daemon"
        self.wait_until(path.exists)
        pid = int(path.read_text())
        self.addCleanup(kill, pid)
        self.assertNotEqual(os.getsid(pid), int(self.job(jid)["sid"]), "the daemon must have left the job's session")
        return pid

    def gone(self, pid: int) -> None:
        end = time.time() + 15
        while alive(pid) and time.time() < end:
            time.sleep(0.2)
        self.assertFalse(alive(pid), f"daemon {pid} outlived its job")

    def test_a1_a_daemon_dies_at_its_jobs_deadline(self) -> None:
        jid = self.submit(self.home, "--level", "none", "--minutes", "1", "--", f"{DAEMON}; sleep 300")
        pid = self.daemon(jid)
        began = self.root / "jobs" / jid / "a1" / "began"
        self.wait_until(lambda: began.exists() and began.read_text().strip())
        os.utime(began, (time.time() - 120, time.time() - 120))  # its one minute has passed
        self.run_cli(self.home, "wait", jid, "--timeout", "60", timeout=90)
        self.assertEqual(self.job(jid)["state"], "timeout")
        self.gone(pid)

    def test_a1_a_daemon_dies_when_its_job_is_cancelled(self) -> None:
        jid = self.submit(self.home, "--", f"{DAEMON}; sleep 300")
        pid = self.daemon(jid)
        self.ok(self.home, "job", "cancel", jid)
        self.run_cli(self.home, "wait", jid, "--timeout", "60", timeout=90)
        self.assertEqual(self.job(jid)["state"], "cancelled")
        self.gone(pid)

    def test_a1_a_daemon_dies_when_its_job_ends(self) -> None:
        jid = self.submit(self.home, "--", f"{DAEMON}; test -s $JOB_OUT/daemon || sleep 5")
        self.run_cli(self.home, "wait", jid, "--timeout", "60", timeout=90)
        self.assertEqual(self.job(jid)["state"], "done", self.job(jid))
        pid = int((self.root / "jobs" / jid / "a1" / "out" / "daemon").read_text())
        self.addCleanup(kill, pid)
        self.gone(pid)

    def test_a1_a_worker_a_job_starts_for_its_own_store_outlives_it(self) -> None:
        """F2 (P2): job A, run with no worker up, submits job B to its own store and so starts the
        worker; A's mark stays off that worker, so B's runner and command outlive A. B is submitted from
        A's checkout, which records the main worktree as B's repo (submit-repo)."""
        tool = f"{shlex.quote(sys.executable)} {shlex.quote(str(CAMPAIGN))}"
        inner = (
            f'{tool} job submit --minutes 5 -- sleep 100 > "$JOB_OUT/b"'
            ' && b=$(cut -d" " -f1 "$JOB_OUT/b" | head -1)'
            '; for i in $(seq 150); do grep -q \'"runner"\' "$CAMPAIGN_JOBS/$b/state.json" && break; sleep 0.2; done'
        )
        r = self.run_cli(self.home, "job", "submit", "--sync", "--minutes", "5", "--", inner, timeout=180)
        a = r.out.split()[0]
        self.assertEqual(self.job(a).get("state"), "done", r.text)
        b = (self.root / "jobs" / a / "a1" / "out" / "b").read_text().split()[0]
        runner = int(self.job(b)["runner"])
        time.sleep(1)
        s = self.job(b)
        self.assertEqual((s.get("state"), int(s.get("attempt", 1))), ("running", 1), s)
        log = (self.root / "jobs" / "worker.log").read_text()
        self.assertTrue(alive(runner), f"B's runner died with A\n{log}")
        self.ok(self.home, "job", "cancel", b)

    def test_a1_a_tracer_following_what_its_command_left_is_stopped_and_the_job_keeps_its_exit(self) -> None:
        """Linux CI at 9d3ffea: strace follows every process a job's command starts and waits for them
        all. The tracer runs beside the command (`-DD`), so the job ends with its command's exit when
        the command ends, and `sweep` stops what is its own (here a sleep the tracer follows), and with
        it the tracer."""
        standin = self.root / "bin" / "standin-strace"
        standin.write_text(STANDIN)
        standin.chmod(0o755)
        left, tracer = self.root / "left", self.root / "tracer"
        self.env.update(CAMPAIGN_STRACE=str(standin), STANDIN_FOLLOW=str(left), STANDIN_PID=str(tracer))
        began = time.time()
        cmd = f"sleep 300 & echo $! > {shlex.quote(str(left))}; exit 7"
        r = self.run_cli(self.home, "job", "submit", "--sync", "--minutes", "1", "--", cmd, timeout=180)
        s = self.job(r.out.split()[0])
        self.assertEqual((s.get("state"), s.get("exit")), ("failed", 7), s)
        self.assertLess(time.time() - began, 60, "it waited for its tracer")
        self.gone(int(left.read_text()))
        self.gone(int(tracer.read_text()))

    def test_a1_a_traced_crash_gives_the_note_an_untraced_one_does(self) -> None:
        """Linux CI at 0a10c0c: strace dies by the signal that killed its tracee, and the shell that ran
        it wrote its own "Segmentation fault" line, so a fails-without's note named that line, not the
        crash; so did the traced script's shell for a child that crashed (a test binary). Under a stand-in
        tracer beside the command (`-DD`), each crash gives the untraced job's note and exit."""
        fake = self.root / "bin" / "standin-strace"
        fake.write_text(STANDIN)
        fake.chmod(0o755)
        tool = campaign_module()
        for cmd in ("kill -SEGV $$", "sh -c 'kill -SEGV $$'", "cd . && sh -c 'kill -SEGV $$'"):
            notes: dict[bool, str] = {}
            codes: dict[bool, Any] = {}
            for strace in (str(fake), ""):
                with self.subTest(cmd=cmd, traced=bool(strace)):
                    self.env["CAMPAIGN_STRACE"] = strace
                    r = self.run_cli(self.home, "job", "submit", "--sync", "--minutes", "1", "--", cmd, timeout=180)
                    jid = r.out.split()[0]
                    code = codes[bool(strace)] = self.job(jid).get("exit")
                    notes[bool(strace)] = tool.fails_without_shown(code, self.root / "jobs" / jid / "a1" / "log")
            # bash before 5.1 forks for a compound's last command and writes its own notice, traced or not;
            # the two notices differ only in the crashed process's pid
            said = {k: re.sub(r"(line \d+: +)\d+ ", r"\1PID ", v) for k, v in notes.items()}
            self.assertEqual((said[True], codes[True]), (said[False], codes[False]), cmd)
            shown = (
                r"^(the test crashed: SIGSEGV|bash: (line \d+: PID )?Segmentation fault\b.*)$"
                if "&&" in cmd
                else r"^the test crashed: SIGSEGV$"
            )
            self.assertRegex(said[False], shown, cmd)

    def test_a1_a_daemon_dies_when_reap_finds_its_runner_lost(self) -> None:
        jid = self.submit(self.home, "--", f"{DAEMON}; sleep 300")
        pid = self.daemon(jid)
        self.wait_until(lambda: "pgid" in self.job(jid))
        os.kill(int(self.job(jid)["runner"]), signal.SIGKILL)
        self.run_cli(self.home, "wait", jid, "--timeout", "60", timeout=90)
        self.assertEqual(self.job(jid)["state"], "interrupted")
        self.gone(pid)


class Stalls(CampaignCase):
    """A2: a live runner whose session runs nothing (no quiet hold, no command) past its minutes plus
    its hold wait is reaped and requeued, its own `git cat-file` helper no sign of life."""

    def test_a2_a_runner_waiting_with_nothing_running_past_its_bound_is_requeued(self) -> None:
        slots = self.root / "jobs" / "slots"
        slots.mkdir(parents=True)
        lock = open(slots / "s.lock", "a")  # noqa: SIM115 - held while the runner waits on it
        self.addCleanup(lock.close)
        fcntl.flock(lock, fcntl.LOCK_EX)  # the runner waits in slot_lock: beating, its session empty
        head = self.git(self.home, "rev-parse", "HEAD")
        jid = self.submit(self.home, "--slot", "s", "--commit", head, "--minutes", "1", "--", "true")
        self.wait_until(lambda: self.job(jid).get("state") == "running" and self.job(jid).get("sid"))
        first = self.job(jid)
        runner = int(first["runner"])
        path = self.root / "jobs" / jid / "state.json"
        started = time.time() - 3 * 3600  # past its minute plus the two-hour hold wait
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({**first, "started": started}))
        os.replace(tmp, path)
        self.wait_until(lambda: int(self.job(jid).get("attempt", 1)) == 2, timeout=60)
        self.wait_until(lambda: not alive(runner))
        fcntl.flock(lock, fcntl.LOCK_UN)
        self.run_cli(self.home, "wait", jid, "--timeout", "60", timeout=90)
        s = self.job(jid)
        self.assertEqual((s["state"], s["attempt"]), ("done", 2), s)
        self.assertRegex(s["note"], r"attempt 1 stalled \d+ minutes past its start with no quiet hold and no command")

    def session(self, script: str, d: Path) -> tuple[subprocess.Popen[bytes], int]:
        """A stand-in runner of job dir D leading its own session, running SCRIPT; and its child's pid."""
        p = subprocess.Popen(
            [
                "bash",
                "-c",
                f"exec 3<&0; {script} <&3 & echo $! > {shlex.quote(str(d / 'child'))}; wait",
                "_run",
                str(d),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            start_new_session=True,
            env=self.env,
        )
        self.addCleanup(p.wait)
        self.addCleanup(kill, -p.pid)
        self.wait_until(lambda: (d / "child").exists() and (d / "child").read_text().strip())
        return p, int((d / "child").read_text())

    def test_a2_a_git_cat_file_helper_is_no_sign_of_life_and_a_command_is(self) -> None:
        tool = campaign_module()
        for script, stalled in ((f"git -C {shlex.quote(str(self.home))} cat-file --batch", True), ("sleep 60", False)):
            with self.subTest(script=script):
                d = self.root / "jobs" / f"j-{stalled}"
                d.mkdir(parents=True)
                p, child = self.session(script, d)
                self.wait_until(lambda: os.getsid(child) == p.pid)  # noqa: B023 - waited for here
                # the child is its command: forked and not yet exec'd, it is a bash, a sign of life
                self.wait_until(lambda: command(child).split()[:1] == shlex.split(script)[:1])  # noqa: B023
                job: dict[str, Any] = {
                    "dir": d,
                    "spec": {"minutes": 10},
                    "state": {
                        "state": "running",
                        "started": time.time() - 3 * 3600,
                        "runner": p.pid,
                        "sid": p.pid,
                        "host": tool.HOST,
                        "boot": tool.boot_id(),
                    },
                }
                if stalled:  # asked again as reap does each tick: macOS `ps` now and then prints a live
                    # process's command unread, as "(git)", and stalled reads that as a sign of life
                    self.wait_until(lambda: tool.stalled(job))  # noqa: B023
                else:
                    self.assertEqual(tool.stalled(job), "")
                for waiting in ("build", "built"):  # waiting for admission to its hold: CAMPAIGN_WAIT_MAX's
                    self.assertEqual(tool.stalled({**job, "state": {**job["state"], "phase": waiting}}), "")
                job["state"]["started"] = time.time() - 60  # within its bound: never stalled
                self.assertEqual(tool.stalled(job), "")

    def test_a2_a_drain_waiting_for_admission_to_its_hold_is_never_stalled(self) -> None:
        """F1 (P1): a drain built and waiting for its hold behind light work runs nothing and beats;
        claimed three hours ago, it still waits, its wait bounded by CAMPAIGN_WAIT_MAX alone. Every level
        that drains here: exclusive, and strict where quiet can't give it cores of its own (macOS)."""
        tool = campaign_module()
        light = self.submit(self.home, "--minutes", "5", "--", "sleep 120")
        self.wait_until(lambda: self.job(light).get("state") == "running", timeout=60)
        levels = [x for x in ("strict", "exclusive") if tool.drains({"spec": {"level": x, "env": self.env}})]
        self.assertIn("exclusive", levels)
        for level in levels:
            with self.subTest(level=level):
                drain = self.submit(self.home, "--level", level, "--minutes", "1", "--build", "true", "--", "true")
                self.wait_until(
                    lambda: (self.job(drain).get("phase"), self.job(drain).get("state")) == ("built", "running"),  # noqa: B023
                    90,
                )
                path = self.root / "jobs" / drain / "state.json"
                tmp = path.with_suffix(".tmp")
                tmp.write_text(json.dumps({**self.job(drain), "claimed": time.time() - 3 * 3600}))
                os.replace(tmp, path)
                for _ in range(5):  # each tick reaps
                    self.worker_ticked()
                s = self.job(drain)
                self.assertEqual((s.get("state"), s.get("phase"), int(s.get("attempt", 1))), ("running", "built", 1), s)
                self.ok(self.home, "job", "cancel", drain)
                self.run_cli(self.home, "wait", drain, "--timeout", "60", timeout=90)
        self.ok(self.home, "job", "cancel", light)


class Slots(CampaignCase):
    """A3: a slot directory without .git is removed whole, ACLs and modes cleared, before it is made again."""

    def test_a3_a_slot_without_git_holding_locked_files_is_made_again(self) -> None:
        head = self.git(self.home, "rev-parse", "HEAD")
        slot = self.root / "jobs" / "slots" / "s"
        first = self.submit(self.home, "--slot", "s", "--commit", head, "--sync", "--", "true")
        self.assertEqual(self.job(first)["state"], "done")
        (slot / ".git").unlink()
        locked = slot / "fixture" / "mode"
        locked.mkdir(parents=True)
        (locked / "f").write_text("x\n")
        locked.chmod(0o500)  # its file cannot be unlinked
        acl = slot / "fixture" / "acl"
        acl.write_text("x\n")
        if sys.platform == "darwin":  # Detent's fixture: a deny ACL, as `chmod -N` clears
            subprocess.run(["chmod", "+a", "everyone deny delete", str(acl)], check=True)
        try:
            nxt = self.submit(self.home, "--slot", "s", "--commit", head, "--sync", "--", "test ! -e fixture")
            s = self.job(nxt)
            log = (self.root / "jobs" / nxt / "a1" / "log").read_text()
            self.assertEqual((s["state"], s.get("exit")), ("done", 0), f"{s}\n{log}")
            self.assertIn("campaign: slot s made again: it has no .git\n", log)
            self.assertEqual(self.git(slot, "rev-parse", "HEAD"), head)
            self.assertFalse((slot / "fixture").exists())
        finally:  # the test's root must stay removable whatever the runner did
            if (slot / "fixture").exists():
                subprocess.run(["chmod", "-R", "-N", str(slot / "fixture")], capture_output=True)
                subprocess.run(["chmod", "-R", "u+rwx", str(slot / "fixture")], capture_output=True)


class Starts(CampaignCase):
    """A4: `start` clears its own half-made worktree and branch when they are clean and commitless."""

    def half_start(self, pid: str) -> Path:
        """What an interrupted `start` leaves: the worktree on its new branch, the quest still planned."""
        self.ok(self.home, "new", pid, "--title", pid, "--check", "unit=python3 app.py")
        wt = self.wt(pid)
        self.git(self.home, "worktree", "add", "-q", "-b", f"quest/demo/{pid}", str(wt), "main")
        self.assertEqual(self.quest(pid)["status"], "planned")
        return wt

    def test_a4_start_clears_a_clean_commitless_half_made_worktree_and_starts(self) -> None:
        wt = self.half_start("q")
        old = self.git(self.home, "rev-parse", "main")
        moved = self.commit(self.home, {"app.py": "print(3)\n"}, "main moves on")  # the new branch starts there
        r = self.ok(self.home, "start", "q")
        self.assertIn(f"cleared {wt} and quest/demo/q: an interrupted start left them clean and commitless", r.out)
        self.assertEqual(self.quest("q")["status"], "active")
        self.assertEqual(self.git(wt, "rev-parse", "--abbrev-ref", "HEAD"), "quest/demo/q")
        self.assertNotEqual(self.quest("q")["base"], old)
        self.assertEqual(self.quest("q")["base"], moved)
        self.assertTrue(self.journal_of("q").exists())

    def test_a4_start_keeps_a_worktree_with_changes_or_commits(self) -> None:
        wt = self.half_start("dirty")
        (wt / "notes.txt").write_text("work\n")
        self.fails(self.home, "start", "dirty", match=f"{wt} exists: it has changes (?? notes.txt)")
        self.assertTrue((wt / "notes.txt").exists())
        wt = self.half_start("ahead")
        self.commit(wt, {"app.py": "print(4)\n"}, "work")
        self.fails(self.home, "start", "ahead", match=f"{wt} exists: quest/demo/ahead has 1 commit off main")
        self.assertEqual(self.git(wt, "log", "-1", "--format=%s"), "work")


class Voids(CampaignCase):
    """A5: a requeue by --retries or by reap keeps the job's voids, so it voids at most
    CAMPAIGN_VOID_RETRIES times in all."""

    def setUp(self) -> None:
        super().setUp()
        self.tool = campaign_module()

    def made(self, jid: str, spec: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
        d = self.root / "jobs" / jid
        d.mkdir(parents=True)
        (d / "spec.json").write_text(json.dumps(spec))
        write_job_state(d, state)
        return {"id": jid, "dir": d, "spec": spec, "state": state}

    def saved(self, jid: str) -> dict[str, Any]:
        result: dict[str, Any] = json.loads((self.root / "jobs" / jid / "state.json").read_text())
        return result

    def test_a5_a_retries_requeue_keeps_its_voids_and_the_bound_holds(self) -> None:
        job = self.made("j1", {"retries": 2, "retry_failed": True}, {"state": "running", "attempt": 2, "voids": 2})
        with mock.patch.dict(os.environ, {"CAMPAIGN_JOBS": str(self.root / "jobs")}):
            self.assertTrue(self.tool.finish(job, 1, "failed"))
            s = self.saved("j1")
            self.assertEqual((s["state"], s["attempt"], s.get("voids")), ("queued", 3, 2), s)
            log = self.root / "jobs" / "j1" / "a3" / "log"
            log.parent.mkdir()
            log.write_text("quiet: job-j1 stopped at its deadline: its result is invalid\n")
            self.assertTrue(self.tool.finish({**job, "state": {**s, "state": "running"}}, 124, "timeout"))
        s = self.saved("j1")
        self.assertEqual((s["state"], s["attempt"]), ("timeout", 3), "a third void is past the bound of 2")

    def test_a5_a_lost_runner_requeue_keeps_its_voids(self) -> None:
        state = {"state": "running", "attempt": 1, "voids": 1, "claimed": time.time(), "host": "elsewhere"}
        self.made("j2", {"retries": 1, "retry_failed": True, "minutes": 10}, state)
        with mock.patch.dict(os.environ, {"CAMPAIGN_JOBS": str(self.root / "jobs")}):
            self.tool.reap()
        s = self.saved("j2")
        self.assertEqual((s["state"], s["attempt"], s.get("voids")), ("queued", 2, 1), s)
        self.assertIn("attempt 1 lost its runner", s["note"])


class BuildRoot(CampaignCase):
    """A7: --build runs at the checkout's root and the command in --cwd; a --cwd still missing names itself."""

    def log(self, jid: str) -> str:
        return (self.root / "jobs" / jid / "a1" / "log").read_text()

    def failed_submit(self, *args: str) -> str:
        """Job ARGS run at once (--sync), which fails: its id."""
        r = self.run_cli(self.home, "job", "submit", "--sync", *args)
        self.assertEqual(r.code, 1, r.text)
        return r.out.split()[0]

    def test_a7_a_cwd_inside_what_the_build_makes_runs_there(self) -> None:
        build = "mkdir -p out/sub && echo built > out/sub/x"
        jid = self.submit(self.home, "--sync", "--build", build, "--cwd", "out/sub", "--", "cat x && pwd")
        s = self.job(jid)
        self.assertEqual((s["state"], s.get("exit")), ("done", 0), f"{s}\n{self.log(jid)}")
        root = (self.root / "jobs" / jid / "src").resolve()
        self.assertIn(f"built\n{root / 'out' / 'sub'}\n", self.log(jid))

    def test_a7_a_cwd_missing_after_the_build_fails_with_its_name(self) -> None:
        jid = self.failed_submit("--build", "true", "--cwd", "nowhere", "--", "true")
        s = self.job(jid)
        self.assertEqual((s["state"], s.get("exit")), ("failed", 125), s)
        self.assertIn("its --cwd nowhere is missing after its build: no directory ", s.get("note", ""))
        plain = self.failed_submit("--cwd", "nowhere", "--", "true")
        s = self.job(plain)
        self.assertEqual((s["state"], s.get("exit")), ("failed", 125), s)
        self.assertIn("its --cwd nowhere is missing: no directory ", s.get("note", ""))


class StoreKey(unittest.TestCase):
    """Review N5: a mark names its store by real path, so a symlinked spelling of the store is the same store."""

    def test_n5_a_symlinked_store_strips_its_own_marks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            real = Path(tmp).resolve() / "jobs"
            real.mkdir()
            link = Path(tmp).resolve() / "link"
            link.symlink_to(real)
            tool = campaign_module()
            env = {"CAMPAIGN_JOBS": str(link), "CAMPAIGN_JOB_X": str(real), "CAMPAIGN_JOB_Y": "/elsewhere/jobs"}
            with mock.patch.dict(os.environ, env, clear=True):
                kept = tool.runner.unmarked_env()
            self.assertNotIn("CAMPAIGN_JOB_X", kept)
            self.assertIn("CAMPAIGN_JOB_Y", kept)
