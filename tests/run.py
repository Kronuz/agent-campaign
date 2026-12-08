#!/usr/bin/env python3
"""Runs the test suite in parallel: each test in its own process, several at once, then the tests
marked `alone` (they load the whole machine or time it) one at a time with nothing beside them.

  python3 run.py [-j JOBS] [--durations N] [TEST ...]

TEST narrows the run to ids starting with it (`test_quiet`, `test_job_lifecycle.Crashes`); one argument
holding several, space-separated (a list quoted as one), is split into them. A run.py started under
another (by a test, or anything a test starts) refuses with exit 2, so no test runs the suite over
itself. SIGTERM kills every running test's process group and exits, so a cancelled job ends its tests
at once. Every test isolates its own repositories, job queue and quiet directory, so the order does not
matter. A failing test is named (`FAIL: ID`) the moment it ends; the end report repeats each with its output.
Every test reads a CPU speed limit of 100 from a stub `pmset` that run.py puts first on PATH (quiet
reads it before Linux's throttle counters), never the host's. `python3 -m unittest` runs the same
tests one by one without that stub, so on a throttled host their strict and exclusive jobs wait.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
NESTED = "CAMPAIGN_RUN_PY"  # set for run.py's children: a test that runs run.py again would recurse
TEST_TIMEOUT = 300  # seconds: a hung test fails with its output instead of stalling the suite
# Each test gets its own process group (killpg reaches its helpers) inside run.py's session, so the job
# that runs run.py sweeps it too. Python 3.9 has no process_group.
OWN_GROUP: dict[str, Any] = {"process_group": 0} if sys.version_info >= (3, 11) else {"preexec_fn": os.setpgrp}
LIVE: set[subprocess.Popen[str]] = set()  # the tests running now
STOPPING = threading.Event()  # set once SIGTERM arrives: no test starts after it


def cases(suite: unittest.TestSuite) -> Iterator[unittest.TestCase]:
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from cases(item)
        else:
            yield item


def alone(test: unittest.TestCase) -> bool:
    method = getattr(test, test._testMethodName, None)
    return bool(getattr(type(test), "alone", False) or getattr(method, "alone", False))


def selected(test: unittest.TestCase, prefix: str) -> bool:
    """Whether TEST's id starts with PREFIX; a module that failed to load stands for every id in it."""
    if test.id().startswith("unittest.loader."):
        module = test.id().rsplit(".", 1)[-1]
        return module.startswith(prefix) or prefix.startswith(module + ".")
    return test.id().startswith(prefix)


def stop(signum: int, _frame: object, cleanup: Path | None = None) -> None:
    """On SIGTERM kills every running test's group, then exits: a cancelled job ends its tests at once."""
    STOPPING.set()
    for p in list(LIVE):
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(p.pid, signal.SIGKILL)
    if cleanup:
        shutil.rmtree(cleanup, ignore_errors=True)
    os._exit(128 + signum)


def run(test_id: str) -> tuple[str, int, float, str]:
    start = time.time()
    if STOPPING.is_set():
        return test_id, -1, 0.0, "stopped"
    with subprocess.Popen(
        [sys.executable, "-m", "unittest", test_id],
        cwd=HERE,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        **OWN_GROUP,
    ) as p:
        LIVE.add(p)
        try:
            out, _ = p.communicate(timeout=TEST_TIMEOUT)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
            out, _ = p.communicate()
            return test_id, -1, time.time() - start, f"{out}\ntimed out after {TEST_TIMEOUT} s"
        finally:
            LIVE.discard(p)
    return test_id, p.returncode, time.time() - start, out


def named(result: tuple[str, int, float, str]) -> None:
    """Prints a passed test as a dot and a failed one by id the moment it ends, so a run stopped at its
    deadline still names what failed; the end report repeats each failure with its output."""
    ok = result[1] == 0
    print("." if ok else f"\nFAIL: {result[0]}\n", end="", flush=True)


def unthrottled(bin_dir: Path) -> None:
    """Puts a `pmset` reading CPU_Speed_Limit = 100 first on PATH, so no test's strict or exclusive
    hold waits for, or is invalidated by, the host's temperature."""
    stub = bin_dir / "pmset"
    stub.write_text("#!/bin/sh\nprintf 'CPU Power notify\\n\\tCPU_Speed_Limit \\t= 100\\n'\n")
    stub.chmod(0o755)
    os.environ["PATH"] = f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="run.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument(
        "-j",
        "--jobs",
        type=int,
        default=min(4, max((os.cpu_count() or 2) // 2, 1)),
        help="tests at once (default 4, the most a shared machine allows a test suite; half the CPUs if fewer)",
    )
    ap.add_argument("--durations", type=int, default=0, metavar="N", help="list the N slowest tests")
    ap.add_argument("only", nargs="*", metavar="TEST", help="run only tests whose id starts with one of these")
    a = ap.parse_args(argv)
    if os.environ.get(NESTED):
        print(f"run.py: refusing to run inside run.py ({NESTED} is set)", file=sys.stderr)
        return 2
    os.environ[NESTED] = "1"  # every test, and anything it starts, inherits it
    if empty := [arg for arg in a.only if not arg.split()]:
        print(f"run.py: {empty[0]!r} names no test id", file=sys.stderr)
        return 2
    a.only = [test for arg in a.only for test in arg.split()]  # a list quoted as one argument is still a list
    sys.path.insert(0, str(HERE))
    loaded = unittest.TestLoader().discover(str(HERE), pattern="test_*.py", top_level_dir=str(HERE))
    found = list(cases(loaded))
    unresolved = [o for o in a.only if not any(selected(t, o) for t in found)]
    if unresolved or not found:
        names = ", ".join(map(repr, unresolved))
        print(f"run.py: no test id starts with {names}" if unresolved else "run.py: no tests found", file=sys.stderr)
        return 2
    tests = [t for t in found if not a.only or any(selected(t, o) for o in a.only)]
    broken = [t.id() for t in tests if t.id().startswith("unittest.loader")]
    together = [t.id() for t in tests if not alone(t) and t.id() not in broken]
    apart = [t.id() for t in tests if alone(t)]
    start = time.time()
    results: list[tuple[str, int, float, str]] = []
    base = os.environ.get("CAMPAIGN_TEST_TMP")
    if base:
        Path(base).mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=base) as bin_dir:
        unthrottled(Path(bin_dir))
        signal.signal(signal.SIGTERM, lambda signum, frame: stop(signum, frame, Path(bin_dir)))
        with ThreadPoolExecutor(max_workers=max(a.jobs, 1)) as pool:
            for future in as_completed([pool.submit(run, t) for t in together]):
                results.append(future.result())
                named(results[-1])
        for test_id in apart:
            results.append(run(test_id))
            named(results[-1])
    print()
    failed = [r for r in results if r[1] != 0]
    for test_id, _, _, output in failed:
        print(f"\n{'=' * 70}\nFAIL: {test_id}\n{output.rstrip()}")
    for test_id in broken:
        print(f"\nERROR: could not load {test_id}")
    if a.durations:
        print("\nSlowest tests:")
        for test_id, _, seconds, _ in sorted(results, key=lambda r: -r[2])[: a.durations]:
            print(f"  {seconds:7.2f}s  {test_id}")
    skipped = sum(int(m) for _, _, _, out in results for m in re.findall(r"skipped=(\d+)", out))
    bad = len(failed) + len(broken)
    print(
        f"\nRan {len(results)} test{'' if len(results) == 1 else 's'} in {time.time() - start:.1f}s ({a.jobs} at once, {len(apart)} alone): "
        + (f"FAILED ({bad})" if bad else "OK")
        + (f", {skipped} skipped" if skipped else ""),
        flush=True,
    )
    subprocess.run([sys.executable, str(HERE.parent / "scripts" / "context-size.py"), "--check"], check=False)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
