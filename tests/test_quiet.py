"""quiet: measurements end at their deadline, holds outlive the stop, builds are not starved, and
strict holds get their cores (Linux), drain light work where cores can't split, or pause it (QUIET_PAUSE)."""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from unittest import mock

import harness  # noqa: F401  # first: it puts the tools' directory on sys.path
import quiet
from harness import alone, scratch

QUIET = Path(__file__).resolve().parent.parent / "scripts" / "quiet.py"
LINUX = sys.platform == "linux"
NCPU = quiet.NCPU  # the host's, as quiet reads it
HANG = 120  # seconds that end a hung test only: under load, starved quiet processes take tens


# A stub `pmset -g therm`: the Nth call answers the Nth line of its script, the last line after that.
# A number prints that CPU_Speed_Limit; the words are the ways a read goes wrong, and "none" is a
# host that records no limit (Apple Silicon, an Intel Mac before its first thermal event). It runs
# shell builtins only, so a read starts no process beyond the stub's own.
PMSET = """#!/bin/sh
echo "$*" >> {calls}
n=0
while read -r _; do n=$((n+1)); done < {calls}
i=0; line=
while read -r l; do
  i=$((i+1)); last=$l
  if [ "$i" -eq "$n" ]; then line=$last; break; fi
done < {script}
[ -n "$line" ] || line=$last
case "$line" in
  fail) exit 1 ;;
  hang) exec sleep 3600 ;;
  bad) printf '\\377\\n' ;;
  garbled) printf 'CPU Power notify\\n\\tCPU_Speed_Limit \\t= ?\\n' ;;
  empty) ;;
  slow) sleep 1.5; printf 'CPU Power notify\\n\\tCPU_Speed_Limit \\t= 100\\n' ;;
  none) echo 'Note: No CPU power status has been recorded' ;;
  *) printf 'CPU Power notify\\n\\tCPU_Scheduler_Limit \\t= 100\\n\\tCPU_Speed_Limit \\t= %s\\n' "$line" ;;
esac
"""
# QUIET_PMSET_TIMEOUT, the bound on one read in seconds: far above what a stub takes on a starved
# host (the product's own is 2 s). Only the "hang" read, which meets it on purpose, runs at the smaller.
HANG_BOUND, READ_BOUND = "10", "30"
FAILED_READS = {  # each way a read fails, and the cause quiet names
    "fail": "pmset exited 1",
    "hang": f"pmset took over {HANG_BOUND} s",
    "bad": "pmset printed undecodable output",
    "garbled": "pmset printed a CPU_Speed_Limit that does not parse",
    "empty": "pmset printed nothing",
}


def bound(kind: str) -> str:
    """The QUIET_PMSET_TIMEOUT for a failed-read case: the small bound for "hang" only."""
    return HANG_BOUND if kind == "hang" else READ_BOUND


def affinity(pid: int) -> list[int]:
    if sys.platform == "linux":
        return sorted(os.sched_getaffinity(pid))
    return []


def vcpus(pid: int) -> int:
    return sum(1 for t in Path(f"/proc/{pid}/task").glob("*/comm") if t.read_text().startswith("CPU "))


class Quiet(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(dir=scratch())
        self.dir = Path(self._tmp.name)
        self.log = self.dir / "log"
        self.env = dict(
            os.environ,
            QUIET_DIR=str(self.dir / "q"),
            QUIET_MINUTE="2",
            QUIET_POLL="0.2",
            QUIET_LOAD_WAIT="0",
            QUIET_MAX_LOAD="1000",
            QUIET_DISK_MIN_GB="0",
            QUIET_MIN_MEM_GB="0",  # a CI runner has less free memory than the default floor
            QUIET_STARVE_MIN="2",
            QUIET_PMSET_TIMEOUT=READ_BOUND,
        )
        # every test reads the CPU speed limit from this stub, never the host's own temperature
        self.therm, self.pmset_calls = self.dir / "therm", self.dir / "pmset-calls"
        self.limits("100")
        stub = self.dir / "pmset-bin"
        stub.mkdir()
        (stub / "pmset").write_text(PMSET.format(calls=self.pmset_calls, script=self.therm))
        (stub / "pmset").chmod(0o755)
        self.env["PATH"] = f"{stub}:{self.env['PATH']}"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def limits(self, *lines: str) -> None:
        """What the stub pmset answers from its next call on, one line per call."""
        self.pmset_calls.unlink(missing_ok=True)
        tmp = self.therm.with_name("therm.tmp")
        tmp.write_text("".join(f"{x}\n" for x in lines))
        tmp.replace(self.therm)  # a read running now sees the old lines or the new, never none

    def limit_cmd(self, limit: str) -> str:
        """A shell command that makes the stub answer LIMIT, as limits() does."""
        return f"echo {limit} > {self.therm}.tmp && mv {self.therm}.tmp {self.therm}"

    def calls(self) -> int:
        return len(self.pmset_calls.read_text().splitlines()) if self.pmset_calls.exists() else 0

    def quiet(self, *args: str, **env: str) -> subprocess.Popen[str]:
        return subprocess.Popen(
            [sys.executable, str(QUIET), *args],
            env={**self.env, **env},
            stdin=subprocess.DEVNULL,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

    def mark(self, name: str, seconds: float) -> str:
        return f"echo {name}-start >> {self.log}; sleep {seconds}; echo {name}-end >> {self.log}"

    def events(self) -> list[str]:
        return self.log.read_text().split() if self.log.exists() else []  # none written yet

    def listed(self) -> str:
        return subprocess.run([sys.executable, str(QUIET), "list"], env=self.env, text=True, capture_output=True).stdout

    def until(self, test: Callable[[], object], seconds: float = HANG) -> None:
        end = time.time() + seconds
        while not test():
            self.assertLess(time.time(), end, "timed out waiting")
            time.sleep(0.05)

    def test_check_and_list_say_when_the_machine_is_free(self) -> None:
        p = self.quiet("check", QUIET_DISK_WARN_GB="0")
        out, _ = p.communicate(timeout=HANG)
        self.assertEqual((p.returncode, out), (0, "cpu: speed limit 100%\nfree\n"))
        self.assertEqual(self.listed(), "no holds and no waiting requests\n")

    def test_a_name_is_one_hold(self) -> None:
        first = self.quiet("strict", "bench", "10", "first", "--", "sleep", "4")
        self.until(lambda: "bench [" in self.listed())
        second = self.quiet("strict", "bench", "1", "second", "--", "true")
        _, err = second.communicate(timeout=HANG)
        self.assertEqual(second.returncode, 2)  # refused at once, not run beside the first
        self.assertIn(f"bench is already held or awaited by pid {first.pid} (first)", err)
        first.communicate(timeout=HANG)
        self.assertEqual(first.returncode, 0)

    def test_quiet_inside_a_hold_runs_under_it_or_refuses(self) -> None:
        inner = f"{sys.executable} {QUIET} strict inner 30 inner -- echo inner-ran"
        p = self.quiet("strict", "outer", "30", "outer", "--", "bash", "-c", inner)
        out, err = p.communicate(timeout=HANG)  # would wait behind its own parent until the deadline
        self.assertEqual((p.returncode, out), (0, "inner-ran\n"), err)
        p = self.quiet("light", "build", "30", "build", "--", "bash", "-c", inner)
        out, err = p.communicate(timeout=HANG)
        self.assertEqual(p.returncode, 2)
        self.assertIn("runs inside build's light hold, so a strict request would wait for its own parent", err)

    def test_a_waiting_holds_pill_says_what_it_waits_for(self) -> None:
        stub = self.dir / "bin"
        stub.mkdir()
        (stub / "cmux").write_text(f'#!/bin/sh\necho "$*" >> {self.dir / "cmux.log"}\n')
        (stub / "cmux").chmod(0o755)
        env = {"PATH": f"{stub}:{self.env['PATH']}", "CMUX_WORKSPACE_ID": "ws"}
        first = self.quiet("strict", "a", "10", "first", "--", "sleep", "3", **env)
        self.until(lambda: "a [" in self.listed())
        second = self.quiet("strict", "b", "10", "second", "--", "true", **env)
        second.communicate(timeout=HANG)
        first.communicate(timeout=HANG)
        pills = (self.dir / "cmux.log").read_text()
        self.assertIn("set-status quiet-b queued (behind a strict hold): second --icon hourglass", pills)
        self.assertIn("set-status quiet-b strict: second --icon hammer", pills)

    def test_a_measurement_is_stopped_at_its_deadline(self) -> None:
        # a starved shell may outlive its TERM until the KILL 10 s later, so `&&`: a run that was never
        # stopped prints "late" at 30 s, and how soon a stopped one ends depends on the CPU it gets
        p = self.quiet("exclusive", "m", "1", "measure", "--", "bash", "-c", "sleep 30 && echo late")
        out, err = p.communicate(timeout=HANG)
        self.assertEqual(p.returncode, 124)
        self.assertNotIn("late", out)
        self.assertIn("invalid", err)

    @alone
    def test_bounded_commands_finish_normally_under_cpu_load(self) -> None:
        """Starved commands must not be reported as past their deadline (a timer race seen under load)."""
        env = dict(self.env, QUIET_KILL="1", QUIET_LIGHT_SLOTS="8", QUIET_MINUTE="60")
        burn = "import time\nend = time.time() + 60\nwhile time.time() < end: pass"
        burners = [subprocess.Popen([sys.executable, "-c", burn]) for _ in range(os.cpu_count() or 4)]
        runs: list[subprocess.Popen[bytes]] = []
        try:
            runs = [
                subprocess.Popen([sys.executable, str(QUIET), "light", f"b{i}", "30", "load", "--", "true"], env=env)
                for i in range(8)
            ]
            codes = [p.wait(timeout=120) for p in runs]  # the burners stop at 60 s; other sessions may not
        finally:
            for p in [*burners, *runs]:  # never leave a request polling a deleted hold directory
                if p.poll() is None:
                    p.kill()
            for p in [*burners, *runs]:
                p.wait()
        self.assertEqual(codes, [0] * 8)

    def test_exit_codes_pass_through(self) -> None:
        p = self.quiet("strict", "s", "30", "ok", "--", "bash", "-c", "exit 3")
        p.communicate(timeout=HANG)
        self.assertEqual(p.returncode, 3)

    def test_the_command_keeps_its_own_options(self) -> None:
        p = self.quiet("light", "o", "30", "options", "--", "sh", "-c", 'echo "[$*]"', "sh", "-h", "--light", "--", "x")
        out, err = p.communicate(timeout=HANG)
        self.assertEqual((p.returncode, out), (0, "[-h --light -- x]\n"), err)

    def test_long_strict_holds_are_refused(self) -> None:
        p = self.quiet("strict", "s", "31", "too long", "--", "true")
        _, err = p.communicate(timeout=HANG)
        self.assertEqual(p.returncode, 2)
        self.assertIn("at most 30", err)

    def test_the_hold_outlives_a_command_that_ignores_term(self) -> None:
        stubborn = f"trap 'echo T-term >> {self.log}; sleep 3; echo T-exit >> {self.log}; exit 1' TERM; while :; do sleep 0.1; done"
        first = self.quiet("exclusive", "t", "1", "stubborn", "--", "bash", "-c", stubborn)
        time.sleep(0.5)
        second = self.quiet("exclusive", "u", "1", "next", "--", "bash", "-c", f"echo U-start >> {self.log}")
        first.communicate(timeout=HANG)
        second.communicate(timeout=HANG)
        self.assertEqual(self.events(), ["T-term", "T-exit", "U-start"])

    def test_list_shows_requests_waiting_for_a_hold(self) -> None:
        go = self.dir / "go"
        a = self.quiet("exclusive", "A", "10", "A", "--", "bash", "-c", f"until [ -e {go} ]; do sleep 0.1; done")
        self.until(lambda: "A [" in self.listed())
        b = self.quiet("exclusive", "B", "10", "the benchmark", "--", "true")
        waiting = "B.pending [waiting, strict: behind a strict hold]: the benchmark"
        try:
            self.until(lambda: waiting in self.listed())  # B's first poll writes its reason
            self.assertIn(waiting, self.listed())
        finally:
            go.touch()
            for p in (a, b):
                p.communicate(timeout=HANG)

    def test_a_starving_build_goes_before_a_queued_measurement(self) -> None:
        go = self.dir / "go"
        hold_a = f"echo A-start >> {self.log}; until [ -e {go} ]; do sleep 0.1; done; echo A-end >> {self.log}"
        a = self.quiet("exclusive", "A", "30", "A", "--", "bash", "-c", hold_a)
        self.until(lambda: "A [" in self.listed())
        # the measurement polls faster, so only the fairness rule can let the build in first
        light = self.quiet("light", "L", "30", "L", "--", "bash", "-c", self.mark("L", 1), QUIET_POLL="1")
        self.until(lambda: "L.starving [" in self.listed())  # QUIET_STARVE_MIN 2 x QUIET_MINUTE 2
        b = self.quiet("exclusive", "B", "30", "B", "--", "bash", "-c", self.mark("B", 1), QUIET_POLL="0.05")
        self.until(lambda: "B.pending [" in self.listed())
        go.touch()  # A ends only now, with L starving and B queued behind it
        for p in (a, light, b):
            p.communicate(timeout=HANG)
        self.assertEqual(self.events(), ["A-start", "A-end", "L-start", "L-end", "B-start", "B-end"])

    def test_a_stopped_run_stops_its_command_and_frees_the_hold(self) -> None:
        p = self.quiet(
            "exclusive", "t", "10", "stopped", "--", "bash", "-c", f"echo $$ > {self.log}; sleep 30 && echo late"
        )
        self.until(lambda: self.log.exists() and self.log.read_text().strip())
        group = int(self.log.read_text())
        p.send_signal(signal.SIGTERM)
        out, _ = p.communicate(timeout=HANG)
        self.assertEqual(p.returncode, 128 + signal.SIGTERM)
        self.assertNotIn("late", out)
        with self.assertRaises(ProcessLookupError):
            os.killpg(group, 0)
        self.assertEqual(self.listed(), "no holds and no waiting requests\n")

    def test_a_pausing_strict_hold_stops_light_work_and_resumes_it(self) -> None:
        ticks = self.dir / "ticks"
        ticker = f"import time\nwhile True:\n    open({str(ticks)!r}, 'a').write('.')\n    time.sleep(0.05)"
        light = self.quiet("light", "L", "30", "ticker", "--", sys.executable, "-c", ticker)
        self.until(ticks.exists)
        sizes = f"import os, time\na = os.path.getsize({str(ticks)!r})\ntime.sleep(1.5)\nprint(a, os.path.getsize({str(ticks)!r}))"
        # all the CPUs as the strict set: no partition, so on Linux too strict pauses instead
        strict = self.quiet(
            "strict",
            "S",
            "10",
            "measure",
            "--",
            sys.executable,
            "-c",
            sizes,
            QUIET_PAUSE="1",
            QUIET_STRICT_CPUS=f"0-{NCPU - 1}",
        )
        out, err = strict.communicate(timeout=HANG)
        after = ticks.stat().st_size
        self.until(lambda: ticks.stat().st_size > after)  # resumed
        light.terminate()
        light.communicate(timeout=HANG)
        self.assertEqual(strict.returncode, 0, err)
        before, during = map(int, out.split())
        self.assertEqual(before, during)

    def test_where_cores_cannot_split_strict_drains_light_work_and_says_so(self) -> None:
        """A1: with no core split (a Mac; here a strict set of every CPU), a strict hold waits while a light
        hold is held, and light requests made while it waits or runs wait for it, as an exclusive's would."""
        whole = {"QUIET_STRICT_CPUS": f"0-{NCPU - 1}", "QUIET_LIGHT_SLOTS": "2", "QUIET_STARVE_MIN": "60"}
        go, done = self.dir / "go", self.dir / "done"
        build = f"echo L-start >> {self.log}; until [ -e {go} ]; do sleep 0.1; done; echo L-end >> {self.log}"
        light = self.quiet("light", "L", "30", "a build", "--", "bash", "-c", build, **whole)
        self.until(lambda: "L-start" in self.events())  # held, and its command running
        measure = f"echo S-start >> {self.log}; until [ -e {done} ]; do sleep 0.1; done; echo S-end >> {self.log}"
        strict = self.quiet("strict", "S", "30", "measure", "--", "bash", "-c", measure, **whole)
        self.until(lambda: "S.pending [waiting, strict: " in self.listed() or "S-start" in self.events())
        early = self.quiet("light", "M", "30", "a test", "--", "bash", "-c", self.mark("M", 0), **whole)
        time.sleep(1)  # five polls of each
        self.assertEqual(self.events(), ["L-start"])  # S waits for L; M waits for S
        self.assertIn("S.pending [waiting, strict: behind 1 light hold]: measure", self.listed())
        go.touch()
        self.until(lambda: "S-start" in self.events())
        late = self.quiet("light", "N", "30", "a test", "--", "bash", "-c", self.mark("N", 0), **whole)
        time.sleep(1)
        self.assertEqual(self.events(), ["L-start", "L-end", "S-start"])  # nothing started beside S
        done.touch()
        _, err = strict.communicate(timeout=HANG)
        for p in (light, early, late):
            p.communicate(timeout=HANG)
        self.assertEqual(strict.returncode, 0, err)
        events = self.events()
        self.assertEqual(events[:4], ["L-start", "L-end", "S-start", "S-end"])
        self.assertEqual(sorted(events[4:]), ["M-end", "M-start", "N-end", "N-start"])
        self.assertIn("quiet: S: strict drains: no core split here", err)
        self.assertNotIn("beside", err)

    @unittest.skipUnless(LINUX and NCPU >= 2, "cores are partitioned on Linux")
    def test_strict_and_light_holds_split_the_cores(self) -> None:
        upper = f"{NCPU // 2}-{NCPU - 1}"
        show = (
            "import os, sys, time\nprint(sorted(os.sched_getaffinity(0)), flush=True)\ntime.sleep(float(sys.argv[1]))"
        )
        strict = self.quiet(
            "strict", "S", "10", "measure", "--", sys.executable, "-c", show, "3", QUIET_STRICT_CPUS=upper
        )
        self.until(lambda: "[strict cpus" in self.listed())
        light = self.quiet("light", "L", "1", "build", "--", sys.executable, "-c", show, "0", QUIET_STRICT_CPUS=upper)
        light_out, _ = light.communicate(timeout=HANG)
        strict_out, _ = strict.communicate(timeout=HANG)
        self.assertEqual(json.loads(strict_out), list(range(NCPU // 2, NCPU)))
        self.assertEqual(json.loads(light_out), list(range(NCPU // 2)))

    @alone  # any strict hold beside it would move its fake VMs too
    @unittest.skipUnless(LINUX and NCPU >= 4, "VM threads are pinned on Linux")
    def test_strict_moves_vm_threads_and_restores_them(self) -> None:
        mine = [p for p in Path("/proc").iterdir() if p.name.isdigit() and p.stat().st_uid == os.getuid()]
        if any(b"qemu-system" in (p / "cmdline").read_bytes() for p in mine if (p / "cmdline").exists()):
            self.skipTest("a real qemu VM of this user would be moved")
        vm = (
            "import ctypes, threading, time\n"
            "def vcpu(i):\n"
            "    ctypes.CDLL(None).prctl(15, f'CPU {i}/KVM'.encode())\n"
            "    time.sleep(60)\n"
            "for i in range(3):\n"
            "    threading.Thread(target=vcpu, args=(i,), daemon=True).start()\n"
            "time.sleep(60)"
        )
        fakes = [
            subprocess.Popen([sys.executable, "-c", vm, "qemu-system-x86_64", "-name", f"fakevm-{n}"])
            for n in ("measured", "other")
        ]
        try:
            for f in fakes:
                self.until(lambda f=f: vcpus(f.pid) == 3)
            show = (
                "import json, os, sys\n"
                "print(json.dumps({p: sorted({tuple(sorted(os.sched_getaffinity(int(t)))) for t in os.listdir(f'/proc/{p}/task')}) for p in sys.argv[1:]}))"
            )
            pids = [str(f.pid) for f in fakes]
            strict_cpus = f"{NCPU - 2}-{NCPU - 1}"
            p = self.quiet(
                "strict",
                "S",
                "1",
                "vm",
                "--",
                sys.executable,
                "-c",
                show,
                *pids,
                QUIET_STRICT_CPUS=strict_cpus,
                QUIET_VM="fakevm-measured",
            )
            out, err = p.communicate(timeout=HANG)
            self.assertEqual(p.returncode, 0, err)
            during = json.loads(out)
            self.assertEqual(during[pids[0]], [[NCPU - 2, NCPU - 1]])
            self.assertEqual(during[pids[1]], [list(range(NCPU - 2))])
            self.assertIn("has 3 vCPUs on 2 strict CPUs", err)
            original = affinity(0)
            for f in fakes:
                for t in Path(f"/proc/{f.pid}/task").iterdir():
                    self.assertEqual(affinity(int(t.name)), original)
        finally:
            for f in fakes:
                f.kill()
                f.wait()

    def test_a_measurement_waits_for_the_cpu_speed_limit(self) -> None:
        self.limits("60")
        p = self.quiet("strict", "S", "10", "measure", "--", "bash", "-c", self.mark("S", 0), QUIET_THERMAL_WAIT="60")
        waiting = "S.pending [waiting, strict: CPU speed limit 60%]: measure"
        self.until(lambda: waiting in self.listed() or self.log.exists())  # the first poll writes its reason
        time.sleep(1)  # five polls at 60%
        self.assertFalse(self.log.exists(), "a measurement started at a CPU speed limit of 60%")
        self.assertIn(waiting, self.listed())
        self.limits("100")
        _, err = p.communicate(timeout=HANG)
        self.assertEqual(p.returncode, 0, err)
        self.assertEqual(self.events(), ["S-start", "S-end"])
        self.assertNotIn("invalid", err)

    def test_a_measurement_that_waited_out_its_wait_still_throttled_is_invalid(self) -> None:
        self.limits("70")
        p = self.quiet("exclusive", "X", "10", "measure", "--", "true", QUIET_THERMAL_WAIT="0")
        _, err = p.communicate(timeout=HANG)
        self.assertEqual(p.returncode, 124, err)
        self.assertIn("X starts at CPU speed limit 70% after waiting", err)
        self.assertRegex(
            err, r"X met CPU speed limit 70% at \d\d:\d\d:\d\d; its result is invalid \(exit 124; the command's was 0\)"
        )

    def test_a_run_that_meets_a_cpu_speed_limit_is_invalid(self) -> None:
        # the limit is back at 100 when the command ends: only a sample taken during the run sees 55
        dip = f"{self.limit_cmd('55')}; sleep 1.5; {self.limit_cmd('100')}"
        for level in ("strict", "exclusive"):
            with self.subTest(level):
                p = self.quiet(level, "M", "10", "measure", "--", "bash", "-c", dip, QUIET_THERMAL_SAMPLE="0.2")
                _, err = p.communicate(timeout=HANG)
                self.assertEqual(p.returncode, 124, err)
                self.assertRegex(err, r"M met CPU speed limit 55% at \d\d:\d\d:\d\d; its result is invalid")

    def test_a_run_at_full_speed_keeps_its_exit(self) -> None:
        for level in ("strict", "exclusive"):
            with self.subTest(level):
                self.limits("100")
                p = self.quiet(
                    level, "M", "10", "measure", "--", "bash", "-c", "sleep 1.5; exit 3", QUIET_THERMAL_SAMPLE="0.2"
                )
                _, err = p.communicate(timeout=HANG)
                self.assertEqual(p.returncode, 3, err)
                self.assertGreaterEqual(self.calls(), 3)  # sampled, not skipped
                self.assertNotIn("invalid", err)

    def test_a_light_hold_never_reads_or_waits_for_the_cpu_speed_limit(self) -> None:
        self.limits("50")
        p = self.quiet("light", "L", "10", "build", "--", "bash", "-c", "exit 5", QUIET_THERMAL_WAIT="60")
        _, err = p.communicate(timeout=HANG)
        self.assertEqual(p.returncode, 5, err)
        self.assertFalse(self.pmset_calls.exists(), "a light hold read the CPU speed limit")

    def test_a_host_without_a_speed_limit_says_so_once_and_runs(self) -> None:
        self.limits("none")
        p = self.quiet("strict", "S", "10", "measure", "--", "sleep", "1", QUIET_THERMAL_SAMPLE="0.2")
        _, err = p.communicate(timeout=HANG)
        self.assertEqual(p.returncode, 0, err)
        self.assertEqual(err.count("reports no CPU speed limit"), 1, err)

    def test_the_read_at_exit_counts(self) -> None:
        # the command ends long before the first sample: only the read after it sees 55
        p = self.quiet("strict", "E", "10", "measure", "--", "bash", "-c", self.limit_cmd("55"))
        _, err = p.communicate(timeout=HANG)
        self.assertEqual(p.returncode, 124, err)
        self.assertRegex(err, r"E met CPU speed limit 55% at \d\d:\d\d:\d\d; its result is invalid")

    def test_a_throttled_run_is_invalid_unless_its_command_never_ran(self) -> None:
        self.limits("60")
        for cmd, code, said in (
            (["bash", "-c", "exit 3"], 124, "N met CPU speed limit 60% at"),
            ([str(self.dir / "missing")], 127, "N met CPU speed limit 60% at"),  # quiet could not start it
            (["bash", "-c", "exit 127"], 127, "N met CPU speed limit 60% at"),  # 127 of its own: indistinguishable
        ):
            with self.subTest(code):
                p = self.quiet("strict", "N", "10", "measure", "--", *cmd, QUIET_THERMAL_WAIT="0")
                _, err = p.communicate(timeout=HANG)
                self.assertEqual(p.returncode, code, err)
                self.assertIn(said, err)
                self.assertEqual("(exit 124; the command's was 3)" in err, code == 124, err)
                self.assertEqual("(exit 127 kept: the command may not have started)" in err, code == 127, err)

    def test_a_signal_as_the_command_ends_by_itself_keeps_the_verdict(self) -> None:
        # the run meets 55; a TERM reaches quiet just as its command exits 0 by itself
        dip = f"{self.limit_cmd('55')}; sleep 0.6; kill -TERM $PPID; exit 0"
        for attempt in range(3):
            with self.subTest(attempt):
                self.limits("100")
                p = self.quiet("strict", "G", "10", "measure", "--", "bash", "-c", dip, QUIET_THERMAL_SAMPLE="0.2")
                _, err = p.communicate(timeout=HANG)
                self.assertIn(p.returncode, (124, 128 + signal.SIGTERM), err)  # never the command's 0
                if p.returncode == 124:
                    self.assertRegex(err, r"G met CPU speed limit 55% at \d\d:\d\d:\d\d; its result is invalid")

    def test_a_failed_read_is_never_a_host_without_a_limit(self) -> None:
        for kind, cause in FAILED_READS.items():
            with self.subTest(kind):
                self.env["QUIET_PMSET_TIMEOUT"] = bound(kind)
                self.limits(kind)
                p = self.quiet("strict", "F", "10", "measure", "--", "bash", "-c", "exit 0", QUIET_THERMAL_WAIT="0")
                _, err = p.communicate(timeout=HANG)
                self.assertEqual(p.returncode, 124, err)
                self.assertIn("CPU speed limit unread at ", err)
                self.assertIn(cause, err)
                self.assertNotIn("reports no CPU speed limit", err)
                self.assertNotIn("Traceback", err)
                self.assertRegex(
                    err,
                    rf"F could not read the CPU speed limit \d+ times? from \d\d:\d\d:\d\d \({cause}\); its result is invalid",
                )

    def test_a_failed_read_never_ends_a_wait(self) -> None:
        for kind, cause in FAILED_READS.items():
            with self.subTest(kind):
                self.env["QUIET_PMSET_TIMEOUT"] = bound(kind)
                self.limits("60", "60", kind, "100")
                started = self.dir / "started"
                started.unlink(missing_ok=True)
                cmd = f"wc -l < {self.pmset_calls} > {started}"
                p = self.quiet("strict", "W", "10", "measure", "--", "bash", "-c", cmd, QUIET_THERMAL_WAIT="60")
                _, err = p.communicate(timeout=HANG)
                self.assertEqual(p.returncode, 0, err)  # the failure came before the run, which read 100
                self.assertEqual(int(started.read_text()), 4, "the run started before the limit read 100")
                self.assertIn(cause, err)
                self.assertNotIn("Traceback", err)

    def test_a_failed_read_during_the_run_keeps_the_hold_and_invalidates_it(self) -> None:
        held = self.dir / "held"
        listing = f"sleep 1; {sys.executable} {QUIET} list > {held}"  # the hold is still there at the end
        for kind, cause in {**FAILED_READS, "none": "pmset stopped printing CPU_Speed_Limit"}.items():
            with self.subTest(kind):
                self.env["QUIET_PMSET_TIMEOUT"] = bound(kind)
                self.limits("100", kind, "100")
                held.unlink(missing_ok=True)
                p = self.quiet(
                    "exclusive", "R", "10", "measure", "--", "bash", "-c", listing, QUIET_THERMAL_SAMPLE="0.2"
                )
                _, err = p.communicate(timeout=HANG)
                self.assertEqual(p.returncode, 124, err)
                self.assertIn(cause, err)
                self.assertNotIn("Traceback", err)
                self.assertIn("R [exclusive]: measure", held.read_text())
                self.assertRegex(err, rf"R could not read the CPU speed limit 1 time from \d\d:\d\d:\d\d \({cause}\)")

    def test_check_names_a_failed_read_and_keeps_its_exit(self) -> None:
        for kind, cause in FAILED_READS.items():
            with self.subTest(kind):
                self.env["QUIET_PMSET_TIMEOUT"] = bound(kind)
                self.limits(kind)
                p = self.quiet("check", QUIET_DISK_WARN_GB="0")
                out, err = p.communicate(timeout=HANG)
                self.assertEqual((p.returncode, out, err), (0, f"cpu: speed limit unread: {cause}\nfree\n", ""))

    def test_quiet_pmset_timeout_sets_the_bound_on_a_read(self) -> None:
        for secs, said in (("1", "speed limit unread: pmset took over 1 s"), (READ_BOUND, "speed limit 100%")):
            with self.subTest(secs):
                self.limits("slow")  # a read takes 1.5 s
                p = self.quiet("check", QUIET_DISK_WARN_GB="0", QUIET_PMSET_TIMEOUT=secs)
                out, err = p.communicate(timeout=HANG)
                self.assertEqual((p.returncode, out.splitlines()[:1]), (0, [f"cpu: {said}"]), err)
        for bad in ("0", "-1", "nan", "inf", "soon"):
            with self.subTest(bad):
                p = self.quiet("check", QUIET_PMSET_TIMEOUT=bad)
                _, err = p.communicate(timeout=HANG)
                self.assertEqual(p.returncode, 2, err)
                self.assertIn(f"QUIET_PMSET_TIMEOUT must be a positive number of seconds, not '{bad}'", err)

    def test_a_light_hold_waits_for_memory(self) -> None:
        p = self.quiet("light", "mem", "1", "build", "--", "true", QUIET_MIN_MEM_GB="100000", QUIET_LIGHT_WAIT="0")
        time.sleep(3)
        self.assertIsNone(p.poll(), "a light hold started without the memory it needs")
        p.kill()
        p.communicate()
        done = self.quiet("light", "mem2", "30", "build", "--", "true", QUIET_MIN_MEM_GB="0")
        self.assertEqual(done.wait(timeout=HANG), 0)


class ExclusiveIsolation(unittest.TestCase):
    """An exclusive hold waits for every light hold and for the load to settle, and no light hold starts
    while it runs, a long-waiting one included; while it only waits, a light request that waited
    QUIET_STARVE_MIN goes first."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(dir=scratch())
        self.addCleanup(tmp.cleanup)
        env = {"QUIET_DISK_MIN_GB": "0", "QUIET_MIN_MEM_GB": "0", "QUIET_MAX_LOAD": "1000", "QUIET_LOAD_WAIT": "10"}
        for patch in (
            mock.patch.object(quiet, "DIR", Path(tmp.name)),
            mock.patch.dict(os.environ, env),
            mock.patch.object(quiet, "load1", lambda: 0),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        os.environ.pop("QUIET_PAUSE", None)

    def marker(self, name: str, level: str = "light") -> None:
        quiet.put(quiet.DIR / name, [("pid", 0), ("until", int(time.time()) + 600), ("level", level)])

    def test_an_exclusive_hold_waits_for_light_holds_and_the_load_and_keeps_them_out(self) -> None:
        now = time.time()
        quiet.write_hold("L", 10, "a build", 0, "light")
        self.assertEqual(quiet.try_hold("X", "strict", True, now), (None, "behind 1 light hold"))
        (quiet.DIR / "L").unlink()
        with mock.patch.object(quiet, "load1", lambda: quiet.QUARTER):
            self.assertEqual(quiet.try_hold("X", "strict", True, now), (None, f"load {quiet.QUARTER} settling"))
        self.assertEqual(quiet.try_hold("X", "strict", True, now), (("", ""), ""))
        quiet.write_hold("X", 10, "a measurement", 0, "strict")
        self.marker("M.starving")
        for name in ("N", "M"):  # a new light request, and one that waited QUIET_STARVE_MIN
            self.assertEqual(quiet.try_hold(name, "light", False, now), (None, "a strict hold has the machine"))
        (quiet.DIR / "X").unlink()
        self.marker("X.pending", "strict")  # waiting, not held: only the long-waiting light request goes first
        self.assertEqual(quiet.try_hold("N", "light", False, now), (None, "a strict hold has the machine"))
        self.assertEqual(quiet.try_hold("M", "light", False, now), (("", ""), ""))


class SpeedLimit(unittest.TestCase):
    """Linux's throttle counters read as a limit, and a waiting request's reason keeps its place."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(dir=scratch())
        self.addCleanup(tmp.cleanup)
        self.sys = Path(tmp.name)  # a fake /sys/devices/system/cpu: 4 CPUs, 2 counts each, and the files beside them
        for cpu in range(4):
            group = self.sys / f"cpu{cpu}" / "thermal_throttle"
            group.mkdir(parents=True)
            for kind in ("core", "package"):
                (group / f"{kind}_throttle_count").write_text(f"{cpu + 1}\n")
                (group / f"{kind}_throttle_total_time_ms").write_text("9999\n")
            (self.sys / f"cpu{cpu}" / "cpufreq").mkdir()
            (self.sys / f"cpu{cpu}" / "cpufreq" / "scaling_cur_freq").write_text("2400000\n")
        for patch in (
            mock.patch.object(quiet, "CPU_SYS", self.sys),
            mock.patch.object(quiet.shutil, "which", mock.Mock(return_value=None)),  # no pmset: Linux
            mock.patch.dict(os.environ, {"QUIET_THERMAL_WAIT": "15"}),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def count(self, cpu: int, value: str, kind: str = "core") -> None:
        (self.sys / f"cpu{cpu}" / "thermal_throttle" / f"{kind}_throttle_count").write_text(value)

    def offline(self, cpu: int) -> None:
        shutil.rmtree(self.sys / f"cpu{cpu}" / "thermal_throttle")

    def test_the_counters_are_read_file_by_file(self) -> None:
        counts, unread = quiet.throttle_counts()
        self.assertEqual(unread, {})
        self.assertEqual(counts["cpu2/thermal_throttle/package_throttle_count"], 3)
        self.assertEqual(sorted(counts.values()), [1, 1, 2, 2, 3, 3, 4, 4])  # no time_ms, no cpufreq

    def test_a_rise_reads_as_throttled_and_no_change_as_unthrottled(self) -> None:
        thermal = quiet.Thermal("t")
        self.assertEqual(thermal.source, "counters")
        self.assertEqual(thermal.read(), quiet.Read(100, "no throttling"))
        self.count(1, "5")
        self.count(2, "4", "package")
        self.assertEqual(thermal.read(), quiet.Read(0, "4 thermal throttle events", 4))
        self.assertEqual(thermal.read(), quiet.Read(100, "no throttling"))

    def test_a_cpu_going_offline_is_a_failed_read_never_a_difference(self) -> None:
        thermal = quiet.Thermal("t")
        self.count(1, "5")  # cpu1 rises by 3 while cpu3 (4 + 4 events) goes away
        self.offline(3)
        got = thermal.read()
        self.assertEqual((got.limit, got.events), (0, 3))
        self.assertEqual(got.error, "2 of 8 files vanished")
        self.assertEqual(thermal.read(), quiet.Read(100, "no throttling"))  # the next interval compares cpu0-2

    def test_a_cpu_coming_online_is_a_failed_read_never_a_burst(self) -> None:
        self.offline(3)
        thermal = quiet.Thermal("t")
        group = self.sys / "cpu3" / "thermal_throttle"
        group.mkdir()
        (group / "core_throttle_count").write_text("17\n")
        got = thermal.read()
        self.assertEqual((got.limit, got.events), (100, 0))
        self.assertEqual(got.error, "cpu3/thermal_throttle/core_throttle_count appeared")

    def test_an_unreadable_or_falling_count_is_a_failed_read(self) -> None:
        thermal = quiet.Thermal("t")
        self.count(1, "5")
        self.count(2, "garbage")
        self.count(0, "0", "package")
        got = thermal.read()
        self.assertEqual((got.limit, got.events), (0, 3))
        self.assertEqual(
            got.error,
            "cpu2/thermal_throttle/core_throttle_count did not read (not a number); "
            "cpu0/thermal_throttle/package_throttle_count went down",
        )

    def test_a_failed_counter_read_waits_and_invalidates_the_run(self) -> None:
        thermal = quiet.Thermal("t")
        self.offline(3)
        self.assertEqual(
            thermal.gate(),
            "CPU speed limit unread: 2 of 8 files vanished",
        )
        self.assertEqual(thermal.gate(), "")  # cpu0-2 again, unchanged: the run starts
        self.assertEqual(thermal.invalid(), "")
        self.count(0, "9")
        self.offline(2)
        thermal.sample(force=True)
        self.assertRegex(
            thermal.invalid(),
            r"^quiet: t met 8 thermal throttle events from \d\d:\d\d:\d\d and could not read the CPU speed limit 1 time "
            r"from \d\d:\d\d:\d\d \(2 of 6 files vanished\); its result is invalid$",
        )

    def test_any_exception_in_a_read_is_a_failed_read(self) -> None:
        thermal = quiet.Thermal("t")
        with mock.patch.object(quiet, "counters_read", mock.Mock(side_effect=RuntimeError("boom"))):
            self.assertEqual(
                thermal.read(), quiet.Read(error="reading the CPU speed limit raised RuntimeError('boom')")
            )

    def test_a_host_without_counters_or_pmset_reports_no_limit(self) -> None:
        for cpu in range(4):
            self.offline(cpu)
        thermal = quiet.Thermal("t")
        self.assertEqual((thermal.source, thermal.read()), ("", quiet.Read()))
        shutil.rmtree(self.sys)  # no cpu directory at all
        thermal = quiet.Thermal("t")
        self.assertEqual((thermal.source, thermal.read()), ("", quiet.Read()))

    def unlistable(self, path: Path) -> None:
        if os.geteuid() == 0:
            self.skipTest("root lists any directory")
        path.chmod(0)
        self.addCleanup(path.chmod, 0o755)

    def test_an_unlistable_cpu_directory_is_a_failed_read_from_the_start(self) -> None:
        self.unlistable(self.sys)
        thermal = quiet.Thermal("t")
        self.assertEqual(thermal.source, "counters")
        self.assertEqual(thermal.gate(), f"CPU speed limit unread: {self.sys} did not list (EACCES)")
        self.assertEqual(thermal.gate(), f"CPU speed limit unread: {self.sys} did not list (EACCES)")

    def test_finding_no_counter_after_some_is_a_failed_read(self) -> None:
        thermal = quiet.Thermal("t")
        for cpu in range(4):
            self.offline(cpu)
        self.assertEqual(thermal.gate(), "CPU speed limit unread: 8 of 8 files vanished")
        self.assertEqual(
            thermal.gate(), f"CPU speed limit unread: no thermal throttle counter under {self.sys} any more"
        )

    def test_a_cpu_directory_that_stops_listing_is_a_failed_read(self) -> None:
        thermal = quiet.Thermal("t")
        self.unlistable(self.sys)  # after the baseline
        self.assertEqual(thermal.gate(), f"CPU speed limit unread: {self.sys} did not list (EACCES)")
        self.assertEqual(thermal.gate(), f"CPU speed limit unread: {self.sys} did not list (EACCES)")

    def test_an_unlistable_thermal_throttle_directory_is_a_failed_read(self) -> None:
        thermal = quiet.Thermal("t")
        self.unlistable(self.sys / "cpu1" / "thermal_throttle")
        got = thermal.read()
        self.assertEqual((got.limit, got.error), (100, "cpu1/thermal_throttle did not list (EACCES)"))

    def checked(self) -> str:
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"NO_COLOR": "1"}), contextlib.redirect_stdout(out):
            quiet.show_speed_limit()
        return out.getvalue()

    def test_check_names_the_counters_that_do_not_read(self) -> None:
        self.assertEqual(self.checked(), "cpu: 20 thermal throttle events since boot\n")
        self.count(2, "garbage")
        self.assertEqual(
            self.checked(),
            "cpu: speed limit unread: cpu2/thermal_throttle/core_throttle_count did not read (not a number)\n",
        )
        for cpu in range(4):
            for kind in ("core", "package"):
                self.count(cpu, "")
                self.count(cpu, "", kind)
        self.assertEqual(self.checked(), "cpu: speed limit unread: 8 of 8 files did not read (not a number)\n")

    def test_many_failed_files_are_counted_by_cause(self) -> None:
        thermal = quiet.Thermal("t")
        if os.geteuid() == 0:
            self.skipTest("root reads any file")
        for cpu in range(3):
            (self.sys / f"cpu{cpu}" / "thermal_throttle" / "core_throttle_count").chmod(0)
        self.count(3, "x", "package")
        self.assertEqual(
            thermal.read().error,
            "3 of 8 files did not read (EACCES); cpu3/thermal_throttle/package_throttle_count did not read (not a number)",
        )

    def test_a_waiting_reason_keeps_the_request_in_its_place(self) -> None:
        with tempfile.TemporaryDirectory(dir=scratch()) as tmp, mock.patch.object(quiet, "DIR", Path(tmp)):
            path = quiet.DIR / "S.pending"
            quiet.put(path, [("pid", os.getpid()), ("until", int(time.time()) + 600), ("level", "strict")])
            os.utime(path, (1000, 1000))
            quiet.note_why("S", "CPU speed limit 60%")
            quiet.note_why("S", "CPU speed limit 62%")
            self.assertEqual(path.stat().st_mtime, 1000)
            self.assertEqual(quiet.read(path)["why"], ["CPU speed limit 62%"])
            self.assertEqual(quiet.get(quiet.read(path), "level"), "strict")


class LightSlots(unittest.TestCase):
    """Light holds are half the CPUs; free memory, not the load, stops new ones."""

    def test_half_the_cpus_or_a_set_count(self) -> None:
        saved = (quiet.NCPU, os.environ.pop("QUIET_LIGHT_SLOTS", None))
        try:
            quiet.NCPU = 16
            self.assertEqual(quiet.light_slots(), 8)
            os.environ["QUIET_LIGHT_SLOTS"] = "3"
            self.assertEqual(quiet.light_slots(), 3)
        finally:
            quiet.NCPU, fixed = saved
            os.environ.pop("QUIET_LIGHT_SLOTS", None)
            if fixed is not None:
                os.environ["QUIET_LIGHT_SLOTS"] = fixed

    def test_free_memory_is_measured(self) -> None:
        self.assertGreater(quiet.free_mem_gb(), 0)


if __name__ == "__main__":
    unittest.main()
