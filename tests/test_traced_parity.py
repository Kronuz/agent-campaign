"""Step 0 probe of traced-parity (temporary): real `strace -DD -f -q` on Linux, beside the command.

  python3 tests/test_traced_parity.py probe

Prints attach permission, attach time over 200 starts (idle and under a full load), trace
completeness at `record_reads` in a runner-like session, and the parity rows, D against U."""

from __future__ import annotations

import importlib
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
CRASH = "python3 -c 'import os,signal;os.kill(os.getpid(),signal.SIGSEGV)'"
ROWS = {
    "clean": "true",
    "exit 3": "exit 3",
    "exit 255": "exit 255",
    "stderr then exit 1": "echo said >&2; exit 1",
    "shell crash": "kill -SEGV $$",
    "child crash": CRASH,
    "child crash, then exit 1": f"{CRASH}; echo after; exit 1",
    "compound child crash": f"cd . && {CRASH}",
    "abort": "python3 -c 'import os;os.abort()'",
    "FAIL line, then child crash": f"echo 'FAIL: test_x'; {CRASH}",
    "self-kill, then more": "kill -TERM $$; sleep 1; echo survived",
    "syntax error": "echo a; fi",
    "subshell depth": "echo depth=$BASH_SUBSHELL",
    "command's parent": '[ "$PPID" = "$RUNNER" ] && echo parent=runner || echo parent=other',
}


def probe_tool() -> Any:
    sys.path.insert(0, str(SCRIPTS))
    return tuple(importlib.import_module(f"campaign_tool.{name}") for name in ("jobs", "reuse", "runner"))


def probe_attach(strace: str, args: tuple[str, ...], tmp: Path) -> None:
    for name, extra in (("-DD", ("-DD",)), ("-D", ("-D",)), ("plain", ())):
        trace = tmp / f"attach-{name}"
        t0 = time.time()
        p = subprocess.run([strace, *extra, *args, "-o", str(trace), "--", "true"], capture_output=True, text=True)
        size = trace.stat().st_size if trace.exists() else -1
        print(f"attach {name}: exit={p.returncode} trace_bytes={size} s={time.time() - t0:.3f} err={p.stderr[-200:]!r}")
    p = subprocess.run([strace, *args, "-o", os.devnull, "--", "true"], capture_output=True, text=True)
    print(f"attach today's probe (exit 0 passes): exit={p.returncode}")


def probe_starts(strace: str, args: tuple[str, ...], tmp: Path, label: str, n: int) -> None:
    began = tmp / "began"
    for traced in (True, False):
        delays: list[float] = []
        exits: dict[int, int] = {}
        for _ in range(n if traced else n // 4):
            began.unlink(missing_ok=True)
            cmd = ["bash", "-c", f'echo $EPOCHREALTIME > "{began}"']
            argv = [strace, "-DD", *args, "-o", str(tmp / "starts"), "--", *cmd] if traced else cmd
            t0 = time.time()
            code = subprocess.run(argv, capture_output=True, check=False).returncode
            exits[code] = exits.get(code, 0) + 1
            if began.exists() and began.read_text().strip():
                delays.append(float(began.read_text()) - t0)
        q = statistics.quantiles(delays, n=100) if len(delays) > 1 else [0.0] * 99
        print(
            f"starts {label} {'traced' if traced else 'untraced'}: n={sum(exits.values())} exits={exits} "
            f"began={len(delays)} p50={q[49]:.4f} p90={q[89]:.4f} p99={q[98]:.4f} max={max(delays or [0]):.4f} "
            f"over1s={sum(d > 1 for d in delays)}"
        )


def probe_case(cmd: str, trace: str, mark: str) -> None:
    """Runs CMD as the runner does (its own process group in this session, the mark set), then sweeps."""
    _, reuse, runner = probe_tool()
    strace = shutil.which("strace") or "strace"
    jd = Path(trace).parent
    argv = [strace, "-DD", *reuse.STRACE_ARGS, "-o", trace, "--", "bash", "-c", 'date +%s > "$JOB_DIR/began"\n' + cmd]
    env = {**os.environ, mark: "x", "JOB_DIR": str(jd)}
    t0 = time.time()
    child = subprocess.Popen(argv, env=env, stdin=subprocess.DEVNULL, preexec_fn=os.setpgrp)
    code = child.wait()
    waited = time.time() - t0
    before = reuse.strace_paths(Path(trace), str(jd))[1]
    others = runner.session_pids(os.getsid(0))
    tracers = [p for p in others if "strace" in runner.sh(["ps", "-o", "comm=", "-p", str(p)], check=False)]
    termed = ""
    if "TERMTEST" in os.environ and tracers:
        os.kill(tracers[0], 15)
        time.sleep(0.5)
        termed = f" tracer_alive_after_SIGTERM={runner.alive(tracers[0])}"
    t1 = time.time()
    runner.sweep(os.getsid(0), None, mark)
    swept = time.time() - t1
    after = reuse.strace_paths(Path(trace), str(jd))
    last = Path(trace).read_text().splitlines()[-1:] if Path(trace).exists() else []
    gone = [p for p in tracers if runner.alive(p)]
    print(
        json.dumps(
            {
                "exit": code,
                "wait_s": round(waited, 2),
                "why_before_sweep": before,
                "session_after_wait": len(others),
                "tracers": len(tracers),
                "sweep_s": round(swept, 2),
                "why_after_sweep": after[1],
                "reads": len(after[0]),
                "last": last,
                "tracer_alive_after_sweep": bool(gone),
            }
        )
        + termed
    )


def probe_complete(tmp: Path) -> None:
    mark = f"CAMPAIGN_JOB_probe_{os.getpid()}"
    (tmp / "file").write_text("x\n")
    foreign = (
        f"env -u {mark} setsid python3 -c 'import os,time; "
        f'open(os.environ["JOB_DIR"]+"/foreign","w").write(str(os.getpid())); time.sleep(30)\' & '
        'while [ ! -s "$JOB_DIR/foreign" ]; do sleep 0.1; done; exit 7'
    )
    cases: dict[str, tuple[str, dict[str, str]]] = {
        "true": ("true", {}),
        "cat": (f"cat {tmp / 'file'} > /dev/null", {}),
        "python": ("python3 -c 'import json'", {}),
        "in-session leftover (N9)": ("sleep 1 & exit 0", {}),
        "in-session leftover 30s": ("sleep 30 & exit 0", {}),
        "detached foreign (F2)": (foreign, {}),
        "detached foreign, SIGTERM the tracer": (foreign, {"TERMTEST": "1"}),
    }
    for name, (cmd, extra) in cases.items():
        jd = tmp / re.sub(r"\W+", "-", name)
        jd.mkdir()
        p = subprocess.run(
            [sys.executable, __file__, "case", cmd, str(jd / "strace"), mark],
            env={**os.environ, **extra},
            capture_output=True,
            text=True,
            start_new_session=True,
            timeout=120,
        )
        print(f"complete {name}: {p.stdout.strip()} {p.stderr.strip()[-300:]!r}")
        if (jd / "foreign").exists():
            pid = int((jd / "foreign").read_text())
            print(f"  foreign alive after sweep: {os.path.exists(f'/proc/{pid}')}")
            subprocess.run(["kill", "-9", str(pid)], check=False)


def probe_rows(strace: str, jobs: Any, tmp: Path) -> None:
    differ = 0
    for name, cmd in ROWS.items():
        seen = []
        for shape in ("U", "D"):
            jd = tmp / f"row-{re.sub(r'[^a-z0-9]+', '-', name)}-{shape}"
            jd.mkdir()
            plain = ["bash", "-c", 'date +%s > "$JOB_DIR/began"\n' + cmd]
            argv = plain if shape == "U" else [strace, "-DD", "-f", "-q", "-o", str(jd / "strace"), "--", *plain]
            env = {**os.environ, "JOB_DIR": str(jd), "RUNNER": str(os.getpid())}
            with open(jd / "log", "wb") as log:
                p = subprocess.Popen(argv, stdout=log, stderr=log, stdin=subprocess.DEVNULL, env=env)
                code = p.wait(timeout=120)
            time.sleep(1.5 if "survived" in cmd else 0)
            text = re.sub(r"(line \d+): +\d+ +", r"\1: PID ", (jd / "log").read_text())
            note = re.sub(r"(line \d+): +\d+ +", r"\1: PID ", jobs.fails_without_shown(code, jd / "log"))
            size = (jd / "strace").stat().st_size if (jd / "strace").exists() else 0
            seen.append((code, note, text, size))
        same = seen[0][:3] == seen[1][:3]
        differ += not same
        print(f"row {name}: {'SAME' if same else 'DIFF'} U={seen[0][:3]!r} D={seen[1][:3]!r} trace_bytes={seen[1][3]}")
    print(f"rows that differ: {differ} of {len(ROWS)}")


def probe() -> None:
    tmp = Path(tempfile.mkdtemp())
    os.environ["CAMPAIGN_JOBS"] = str(tmp / "store")
    jobs, reuse, _ = probe_tool()
    strace = shutil.which("strace")
    if not strace:
        print("no strace")
        return
    for what in (
        [strace, "-V"],
        ["uname", "-a"],
        ["bash", "-c", "echo bash $BASH_VERSION nproc $(nproc)"],
        ["cat", "/proc/sys/kernel/yama/ptrace_scope"],
    ):
        print(" ".join(what[-1:]), "=>", subprocess.run(what, capture_output=True, text=True).stdout.strip()[:200])
    print("tracer() =>", reuse.tracer())
    probe_attach(strace, reuse.STRACE_ARGS, tmp)
    probe_complete(tmp)
    probe_rows(strace, jobs, tmp)
    probe_starts(strace, reuse.STRACE_ARGS, tmp, "idle", 200)
    load = [subprocess.Popen([sys.executable, "-c", "while True: pass"]) for _ in range(os.cpu_count() or 2)]
    try:
        probe_starts(strace, reuse.STRACE_ARGS, tmp, f"loaded({len(load)} spinners)", 200)
        load += [subprocess.Popen([sys.executable, "-c", "while True: pass"]) for _ in range(3 * len(load))]
        probe_starts(strace, reuse.STRACE_ARGS, tmp, f"loaded({len(load)} spinners)", 200)
    finally:
        for p in load:
            p.kill()


if __name__ == "__main__":
    if sys.argv[1:2] == ["case"]:
        probe_case(*sys.argv[2:5])
    elif sys.argv[1:2] == ["probe"]:
        probe()
