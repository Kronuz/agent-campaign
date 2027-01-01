"""Behavioral strict holds: a correctness run that brings its own load holds cores as strict does,
records the CPU speed limit it met and keeps its command's exit, and is never a measurement."""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import harness  # noqa: F401  # first: it puts the tools' directory on sys.path
from harness import CampaignCase, scratch

QUIET = Path(__file__).resolve().parent.parent / "scripts" / "quiet.py"
HOST_MD = QUIET.parent.parent / "references" / "host.md"
HANG = 120
# the two ways to ask: the flag, or the environment a behavioral job sets
WAYS: dict[str, tuple[list[str], dict[str, str]]] = {
    "flag": (["--behavioral"], {}),
    "environment": ([], {"QUIET_BEHAVIORAL": "1"}),
}

# A stub `pmset -g therm` answering the CPU speed limit in the file next to it, with shell builtins
# only. With STUB_PMSET_SLOW set, its first read after each stub_pmset outlasts quiet's 2 s bound.
PMSET = """#!/bin/sh
d="${0%/pmset}"
if [ -n "$STUB_PMSET_SLOW" ] && mkdir "$d/slowed" 2>/dev/null; then sleep 3; fi
read -r limit < "$d/limit"
printf "CPU Power notify\\n\\tCPU_Speed_Limit \\t= %s\\n" "$limit"
"""
# The note of reads that outlasted quiet's bound, as a loaded host's can: beside the limit met, or
# in its place when no read came back.
UNREAD = r"could not read the CPU speed limit \d+ times? from \d\d:\d\d:\d\d \(pmset took over 2 s\)"


def met(limit: int) -> str:
    """What a run that met LIMIT records, with or without the unread note."""
    return rf"(?:met CPU speed limit {limit}% at \d\d:\d\d:\d\d(?: and {UNREAD})?|{UNREAD}); "


def write_limit(path: Path, limit: str) -> str:
    """A shell command writing LIMIT to PATH atomically, so a read never sees it empty."""
    return f"echo {limit} > {path}.tmp && mv {path}.tmp {path}"


def stub_pmset(bin_dir: Path, limit: str) -> None:
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "limit.tmp").write_text(f"{limit}\n")
    (bin_dir / "limit.tmp").replace(bin_dir / "limit")
    (bin_dir / "pmset").write_text(PMSET)
    (bin_dir / "pmset").chmod(0o755)
    with contextlib.suppress(FileNotFoundError):
        (bin_dir / "slowed").rmdir()


class QuietBehavioral(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(dir=scratch())
        self.dir = Path(self._tmp.name)
        stub_pmset(self.dir / "bin", "60")
        self.env = {
            **os.environ,
            "QUIET_DIR": str(self.dir / "q"),
            "QUIET_POLL": "0.2",
            "QUIET_LOAD_WAIT": "0",
            "QUIET_MAX_LOAD": "1000",
            "QUIET_DISK_MIN_GB": "0",
            "QUIET_MIN_MEM_GB": "0",
            "QUIET_THERMAL_SAMPLE": "0.2",
            "PATH": f"{self.dir / 'bin'}:{os.environ['PATH']}",
        }
        self.env.pop("QUIET_HELD", None)
        self.env.pop("QUIET_BEHAVIORAL", None)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def quiet(self, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(QUIET), *args],
            env={**self.env, **env},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=HANG,
        )

    def test_a1_a_behavioral_run_keeps_its_exit_and_records_the_limit_met(self) -> None:
        # the limit reads 60 throughout; a measurement would wait up to 15 minutes for 100 first
        for how, (args, env) in WAYS.items():
            with self.subTest(how):
                p = self.quiet("strict", *args, "B", "10", "stress", "--", "sh", "-c", "exit 3", **env)
                self.assertEqual(p.returncode, 3, p.stderr)
                self.assertRegex(
                    p.stderr, r"B met CPU speed limit 60% at \d\d:\d\d:\d\d; a behavioral run keeps its exit 3"
                )
                self.assertNotIn("invalid", p.stderr)
        stub_pmset(self.dir / "bin", "100")
        limit = self.dir / "bin" / "limit"
        dip = f"{write_limit(limit, '55')}; sleep 1; {write_limit(limit, '100')}"
        p = self.quiet("strict", "--behavioral", "D", "10", "stress", "--", "sh", "-c", dip)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertRegex(p.stderr, r"D met CPU speed limit 55% at \d\d:\d\d:\d\d; a behavioral run keeps its exit 0")
        p = self.quiet("strict", "--behavioral", "F", "10", "stress", "--", "true")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("F met no CPU speed limit below 100; a behavioral run keeps its exit 0", p.stderr)

    def test_a1_without_the_flag_the_same_run_still_ends_124(self) -> None:
        p = self.quiet("strict", "M", "10", "measure", "--", "sh", "-c", "exit 3", QUIET_THERMAL_WAIT="0")
        self.assertEqual(p.returncode, 124, p.stderr)
        self.assertRegex(p.stderr, r"M met CPU speed limit 60% at \d\d:\d\d:\d\d; its result is invalid")

    def test_a3_exclusive_refuses_behavioral(self) -> None:
        for how, (args, env) in WAYS.items():
            with self.subTest(how):
                p = self.quiet("exclusive", *args, "X", "10", "stress", "--", "true", **env)
                self.assertEqual(p.returncode, 2, p.stderr)
                self.assertIn("exclusive takes no --behavioral", p.stderr)
        p = self.quiet("run", "R", "10", "stress", "--", "true", QUIET_LEVEL="exclusive", QUIET_BEHAVIORAL="1")
        self.assertEqual(p.returncode, 2, p.stderr)
        self.assertIn("exclusive takes no --behavioral", p.stderr)

    def test_a3_host_md_documents_the_flag(self) -> None:
        text = HOST_MD.read_text()
        self.assertIn("--behavioral", text)


class BehavioralJobs(CampaignCase):
    def setUp(self) -> None:
        super().setUp()
        stub_pmset(self.root / "bin", "60")  # on PATH already: every job reads this limit
        self.env["QUIET_THERMAL_WAIT"] = "0"

    def test_a2_a_behavioral_job_is_marked_and_never_a_measurement(self) -> None:
        cmd = "python3 app.py"
        jid = self.submit(self.home, "--level", "strict", "--behavioral", "--sync", "--", cmd)
        spec = json.loads((self.root / "jobs" / jid / "spec.json").read_text())
        self.assertEqual(spec["env"], {"QUIET_BEHAVIORAL": "1"}, "--behavioral sets what quiet reads")
        state = self.job(jid)
        self.assertEqual((state["state"], state["exit"]), ("done", 0), state)
        self.assertIn("a behavioral run, never a measurement", state["note"])
        log = next((self.root / "jobs" / jid).glob("a*/log")).read_text()
        self.assertRegex(log, r"met CPU speed limit 60% at \d\d:\d\d:\d\d; a behavioral run keeps its exit 0")
        listed = self.ok(self.home, "job", "list").out
        self.assertRegex(listed, rf"{jid}\s+\S*done\S*\s+behavioral ")
        # the same command as a measurement is another job: never the behavioral run's result
        r = self.ok(self.home, "job", "submit", "--level", "strict", "--", cmd)
        measured = r.out.split()[0]
        self.assertNotEqual(measured, jid)
        self.assertNotIn("reused", r.err)
        self.ok(self.home, "job", "cancel", measured)

    def test_a2_only_a_strict_job_is_behavioral(self) -> None:
        for level in ("exclusive", "light"):
            with self.subTest(level):
                r = self.fails(self.home, "job", "submit", "--level", level, "--behavioral", "--", "true")
                self.assertTrue(re.search(r"--behavioral takes --level strict", r.text), r.text)


if __name__ == "__main__":
    unittest.main()
