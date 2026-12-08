"""tests/run.py keeps every test it starts inside its job: a timeout, a cancel and a stop leave none behind."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from harness import CampaignCase, alive, scratch, script_module

RUN_PY = Path(__file__).with_name("run.py")
PROBE = """\
import json, os, subprocess, time, unittest

class Probe(unittest.TestCase):
    def test_it(self):
        helper = subprocess.Popen(["sleep", "300"])  # a process of the test's own group
        info = {{"pid": os.getpid(), "sid": os.getsid(0), "pgid": os.getpgid(0), "helper": helper.pid}}
        with open({where!r} + ".tmp", "w") as fh:
            json.dump(info, fh)
        os.replace({where!r} + ".tmp", {where!r})  # the file exists only when whole
        time.sleep(300)
"""
LOOP = """\
import os, time, unittest

class Loop(unittest.TestCase):
    def test_spins(self):
        with open({where!r} + ".tmp", "w") as fh:
            fh.write(str(os.getpid()))
        os.replace({where!r} + ".tmp", {where!r})
        while True:
            time.sleep(1)
"""


def command_lines() -> list[tuple[int, str]]:
    """Every live process as (pid, command line), this one left out."""
    rows = subprocess.run(["ps", "-A", "-o", "pid=,command="], capture_output=True, text=True).stdout.splitlines()
    return [(int(r.split(None, 1)[0]), r) for r in rows if r.strip() and int(r.split(None, 1)[0]) != os.getpid()]


class EachTestHasItsOwnGroup(unittest.TestCase):
    def test_a_child_stays_in_the_session_in_a_group_of_its_own_and_a_timeout_kills_the_group(self) -> None:
        """A1: the test's session is run.py's, its group is its own; the timeout kills it and its helper."""
        tmp = tempfile.TemporaryDirectory(dir=scratch())
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        shutil.copy(RUN_PY, root / "run.py")
        where = root / "info.json"
        (root / "test_probe.py").write_text(PROBE.format(where=str(where)))
        runner = script_module(root / "run.py")
        for seconds in (10, 40, 160):  # a starved interpreter start may outlast the short bound
            where.unlink(missing_ok=True)
            with mock.patch.object(runner, "TEST_TIMEOUT", seconds):
                test_id, code, _, out = runner.run("test_probe.Probe.test_it")
            if where.exists():
                break
        self.assertEqual((test_id, code), ("test_probe.Probe.test_it", -1), out)
        self.assertIn(f"timed out after {seconds} s", out)
        info = json.loads(where.read_text())
        self.assertEqual(info["sid"], os.getsid(0), "the test left run.py's session")
        self.assertEqual(info["pgid"], info["pid"], "the test is not the leader of a group of its own")
        self.assertNotEqual(info["pgid"], os.getpgid(0))
        end = time.time() + 10
        while time.time() < end and (alive(info["pid"]) or alive(info["helper"])):
            time.sleep(0.1)
        self.assertFalse(alive(info["pid"]), "the timed-out test still runs")
        self.assertFalse(alive(info["helper"]), "the timed-out test's helper still runs")


class NothingOutlivesTheJob(CampaignCase):
    """A real job runs run.py on a test that loops forever; once it ends no process of it remains."""

    def setUp(self) -> None:
        super().setUp()
        self.env.pop("CAMPAIGN_RUN_PY", None)  # the job's run.py is not nested in the one running this test
        self.suite = self.root / "suite"
        self.suite.mkdir()
        shutil.copy(RUN_PY, self.suite / "run.py")
        self.module = f"test_forever_{self.root.name}"
        self.where = self.suite / "pid"
        (self.suite / f"{self.module}.py").write_text(LOOP.format(where=str(self.where)))

    def spinning(self, *args: str) -> tuple[str, int]:
        """Submits run.py over the looping test and returns the job and the test's pid once it runs."""
        jid = self.submit(self.home, "--level", "none", *args, "--", "python3", str(self.suite / "run.py"), "-j", "1")
        self.wait_until(lambda: self.where.exists() and self.where.read_text().strip(), timeout=120)
        pid = int(self.where.read_text())
        self.assertTrue(alive(pid))
        return jid, pid

    def assert_none_left(self, pid: int, what: str) -> None:
        mine = (str(self.suite), self.module)
        end = time.time() + 30
        while time.time() < end:
            left = [row for _, row in command_lines() if any(m in row for m in mine)]
            if not left and not alive(pid):
                return
            time.sleep(0.2)
        self.fail(f"after {what}, still running: {alive(pid)} {left}")

    def test_a_cancelled_job_leaves_no_process(self) -> None:
        jid, pid = self.spinning()
        self.ok(self.home, "job", "cancel", jid)
        self.run_cli(self.home, "wait", jid, "--timeout", "60")
        self.assertEqual(self.job(jid)["state"], "cancelled")
        self.assert_none_left(pid, "the cancel")

    def test_a_timed_out_job_leaves_no_process(self) -> None:
        jid, pid = self.spinning("--minutes", "1")
        began = self.root / "jobs" / jid / "a1" / "began"
        os.utime(began, (time.time() - 120, time.time() - 120))  # its one minute has passed
        self.run_cli(self.home, "wait", jid, "--timeout", "60")
        self.assertEqual(self.job(jid)["state"], "timeout")
        self.assert_none_left(pid, "the timeout")


if __name__ == "__main__":
    unittest.main()
