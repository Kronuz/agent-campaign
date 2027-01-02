"""The worker: its plan of which jobs run each tick, CPU metering, queue health, and its loop, which
also mails each lead its to-do (`lead_todo`)."""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import math
import os
import re
import shutil
import signal
import statistics
import sys
import threading
import time
from collections import ChainMap, Counter
from collections.abc import Callable, Collection, Iterator
from pathlib import Path
from typing import Any

import quiet

from .alarm import watch_calls
from .campaign import Campaign
from .core import (
    ENTRY,
    HEAVY,
    HOST,
    LIGHT_RUN,
    SHORT_RUN,
    STALE,
    TERMINAL,
    CampaignError,
    Json,
    atomic_write,
    jobs_dir,
    mtime,
    plural,
    same_boot,
    section,
    sh,
    stamp,
    stamp_time,
    write_json,
)
from .disk import daily_prune
from .evidence import (
    JOB_ID,
    Asker,
    campaign_at,
    in_repo,
    journal_of,
    main_code,
    mutant_head,
    mutant_moved,
    own_line,
    own_quest,
    ran_at,
)
from .jobs import ALL, _jobs, all_jobs, askers, claim, finish, guards, job_dirs, load_job, slot_of, touches
from .journals import journal_text
from .repo import ancestor, code_tree, has_ref, rev, same_repo
from .reuse import placed_at, replaces, what_stem
from .runner import admit, held_slots, reap, slot_claim, spawn, worker_alive, worker_log, worker_state
from .state import branches


def declared_seconds(spec: Json) -> float:
    """A job's --minutes in seconds: the bound its hold ends at, where it is killed."""
    return 60.0 * int(spec.get("minutes") or 30)


def expected_seconds(spec: Json, took: dict[tuple[str, str, str], list[float]]) -> float:
    """How long a job should run: the longest of its command's last three runs, at most its --minutes."""
    declared = declared_seconds(spec)
    last = took.get(run_kind(spec), [])[-3:]
    return min(declared, max(last)) if last else declared


def run_kind(spec: Json) -> tuple[str, str, str]:
    """What a job runs, whatever the commit: its command, directory and repository."""
    return (str(spec.get("cmd", "")), str(spec.get("cwd", "")), str(spec.get("repo", "")))


def drains(job: Json) -> bool:
    """A job whose hold waits for every light hold and blocks new ones while it waits: an exclusive
    one, and a strict one where its quiet, under its own --env over the worker's, can't give it cores
    of its own (`quiet.splits_cores`)."""
    spec = job["spec"]
    level = spec.get("level")
    return level == "exclusive" or (
        level == "strict" and not quiet.splits_cores(ChainMap(spec.get("env") or {}, os.environ))
    )


def window_info() -> Json:
    """The drain window's record: until, for and opened ({} when none was opened)."""
    with contextlib.suppress(OSError, ValueError):
        info = json.loads((jobs_dir() / ".window").read_text())
        return info if isinstance(info, dict) else {}
    return {}


def window_until(info: Json | None = None, now: float = 0.0) -> float:
    """When the open drain window (INFO, else the recorded one) closes: 0 when none is open at NOW."""
    with contextlib.suppress(ValueError, KeyError, TypeError):
        until = float((window_info() if info is None else info)["until"])
        return until if until > (now or time.time()) else 0.0
    return 0.0


WORKER_TURNS = ("drain turn",)  # the turn records the worker writes, by their `for`


def cmd_window(a: argparse.Namespace) -> int:
    path = jobs_dir() / ".window"
    if a.close:
        path.unlink(missing_ok=True)
        print("window closed: drains and light jobs take turns again")
        return 0
    if a.minutes:
        if a.purpose in WORKER_TURNS:  # plan reads these as its own records, not as a window
            print(f"campaign: --for {a.purpose!r} names a record the worker writes; choose another", file=sys.stderr)
            return 2
        until = time.time() + 60 * a.minutes
        atomic_write(path, json.dumps({"until": until, "for": a.purpose, "opened": time.time()}) + "\n")
        print(f"window open until {stamp(until)}: queued drains run in batches, light work between them")
        return 0
    until = window_until(window_info())
    print(f"window open until {stamp(until)}" if until else "no window open")
    return 0


def camp(job: Json) -> str:
    """The campaign a job serves, for the worker's fair share."""
    return str(job["spec"].get("campaign") or "")


# a job queued past AGE rises above evidence (1), below gate checks (checks.GATE_PRIORITY, 2) and landings
AGED_PRIORITY = 1.5


def queue_order(
    queued: list[Json],
    aged: set[str],
    holds: Counter[str] | None = None,
    first: Collection[str] = (),
    length: Callable[[Json], float] | None = None,
) -> list[Json]:
    """The order the worker tries queued jobs in: priority, the AGED at 0 or above raised to AGED_PRIORITY;
    the campaign holding fewer light slots; the aged in submit order before the rest; then FIRST (a slot's
    guarded dependents, `slot_dependents`); then shortest first, by LENGTH when given, else by --minutes;
    ties in submit order, since a job's id holds only its second and a random suffix."""
    held: Counter[str] = holds if holds is not None else Counter()

    def key(j: Json) -> tuple[Any, ...]:
        spec = j["spec"]
        priority: float = int(spec.get("priority", 0))
        aging = j["id"] in aged
        if aging and priority >= 0:
            priority = max(priority, AGED_PRIORITY)
        size = 0.0 if aging else length(j) if length else float(int(spec.get("minutes", 0) or 0))
        mine = j.get("job", j)["id"] in first
        return (-priority, held[camp(j)], not aging, not mine, size, float(spec.get("submitted") or 0))

    return sorted(queued, key=lambda j: (*key(j), j["id"]))


def light_slots(heavy: bool = False) -> int:
    """Light jobs at once, as quiet admits them: half the CPUs (a quarter beside a heavy job)."""
    if os.environ.get("CAMPAIGN_LIGHT_JOBS"):
        return int(os.environ["CAMPAIGN_LIGHT_JOBS"])
    ncpu = os.cpu_count() or 4
    return max(1, ncpu // 4) if heavy else max(1, ncpu // 2)


CPU_WINDOW = float(os.environ.get("CAMPAIGN_CPU_WINDOW", "120"))  # seconds of use a light job's charge averages
CPU_SAMPLE = float(os.environ.get("CAMPAIGN_CPU_SAMPLE", "10"))  # seconds between the worker's CPU samples


def slot_cores() -> float:
    """The cores one light slot stands for: the CPUs over the light slots."""
    return (os.cpu_count() or 4) / light_slots()


def slots_for(cores: float) -> int:
    """The light slots CORES of use take: the nearest whole number, one at least, every slot at most."""
    return max(1, min(light_slots(), math.floor(cores / slot_cores() + 0.5)))


def light_weight(j: Json, charges: dict[str, int]) -> int:
    """The light slots a job takes: those its --cpus declares, or those its measured use was charged."""
    cpus = float(j["spec"].get("cpus") or 0)
    return max(slots_for(cpus) if cpus else 1, charges.get(j.get("job", j)["id"], 1))


def add_charge(d: Path, slot_seconds: float) -> None:
    """Adds SLOT_SECONDS, charged beyond a light job's one slot, to the record in its directory D."""
    with contextlib.suppress(OSError, ValueError):
        slot_seconds += float((d / "charge").read_text())
    atomic_write(d / "charge", f"{slot_seconds:.1f}\n")


def charged(j: Json, start: float, end: float) -> float:
    """The light slots a job held from START to END on average: its --cpus, or one plus the slot-seconds
    it was charged beyond it over its run, whichever is more."""
    cpus = float(j["spec"].get("cpus") or 0)
    declared = float(slots_for(cpus) if cpus else 1)
    return max(declared, 1 + float(j.get("charge") or 0) / (end - start)) if end > start else declared


def ps_seconds(text: str) -> float:
    """CPU seconds from ps's [[DD-]HH:]MM:SS[.CC]."""
    days, _, clock = text.rpartition("-")
    seconds = 0.0
    for part in clock.split(":"):
        seconds = 60 * seconds + float(part)
    return seconds + 86400 * int(days or 0)


def proc_table() -> dict[int, tuple[int, float]]:
    """Each process's parent and CPU seconds, its reaped children's included: /proc on Linux, else
    `ps -S` (FreeBSD's sums reaped children; macOS's does not, so tree_cpu asks libproc there)."""
    table: dict[int, tuple[int, float]] = {}
    if not Path("/proc/self/stat").exists():
        for line in sh(["ps", "-A", "-S", "-o", "pid=,ppid=,time="], check=False).splitlines():
            with contextlib.suppress(ValueError):
                pid, ppid, used = line.split()
                table[int(pid)] = (int(ppid), ps_seconds(used))
        return table
    tick = os.sysconf("SC_CLK_TCK")
    for name in os.listdir("/proc"):
        if name.isdigit():
            try:
                with open(f"/proc/{name}/stat") as fh:
                    text = fh.read()
            except OSError:
                continue
            f = text[text.rindex(")") + 2 :].split()  # state ppid ... utime stime cutime cstime
            table[int(name)] = (int(f[1]), sum(int(x) for x in f[11:15]) / tick)
    return table


_libproc: list[Any] = []  # macOS: libproc, a rusage_info buffer, a pid buffer and the timebase in seconds


def darwin_tree_cpu(root: int) -> float:
    """The CPU seconds of ROOT's process tree on macOS, from each member's rusage_info (its own time
    and its reaped children's), walked with proc_listchildpids: no process is started."""
    import ctypes  # noqa: PLC0415

    if not _libproc:
        lib = ctypes.CDLL("/usr/lib/libproc.dylib")

        class Timebase(ctypes.Structure):
            _fields_ = [("numer", ctypes.c_uint32), ("denom", ctypes.c_uint32)]

        tb = Timebase()
        ctypes.CDLL(None).mach_timebase_info(ctypes.byref(tb))  # rusage_info counts mach time units
        _libproc.extend([lib, (ctypes.c_uint64 * 40)(), (ctypes.c_int * 4096)(), tb.numer / tb.denom / 1e9])
    lib, info, pids, unit = _libproc
    total, todo = 0.0, [root]
    while todo:
        pid = todo.pop()
        if lib.proc_pid_rusage(pid, 2, info) == 0:  # RUSAGE_INFO_V2: user, system, then children's at 12, 13
            total += (info[2] + info[3] + info[12] + info[13]) * unit
        n = lib.proc_listchildpids(pid, pids, ctypes.sizeof(pids))
        todo += pids[: max(0, min(n, len(pids)))]
    return total


def tree_cpu(roots: Collection[int]) -> dict[int, float]:
    """The CPU seconds each root's process tree has used, its reaped descendants' included."""
    if sys.platform == "darwin":
        return {r: darwin_tree_cpu(r) for r in roots}
    table = proc_table()
    kids: dict[int, list[int]] = {}
    for pid, (ppid, _) in table.items():
        kids.setdefault(ppid, []).append(pid)
    out: dict[int, float] = {}
    for root in roots:
        total, todo = 0.0, [root]
        while todo:
            pid = todo.pop()
            total += table.get(pid, (0, 0.0))[1]
            todo += kids.get(pid, [])
        out[root] = total
    return out


def meter(jobs: list[Json], seen: dict[str, list[tuple[float, float]]], now: float) -> dict[str, Json]:
    """Samples the CPU of each running light job (its runner's process tree) into SEEN and returns,
    for each whose samples span CPU_WINDOW, the cores it used over that window and the slots they take."""
    runners = {
        j["id"]: int(j["state"]["runner"])
        for j in jobs
        if j["state"].get("state") == "running"
        and j["state"].get("runner")
        and (j["spec"].get("level") == "light" or j["state"].get("phase") == "build")
    }
    for gone in seen.keys() - runners.keys():
        del seen[gone]
    used = tree_cpu(set(runners.values())) if runners else {}
    out: dict[str, Json] = {}
    for jid, pid in runners.items():
        s = seen.setdefault(jid, [])
        cpu = max(used.get(pid, 0.0), s[-1][1] if s else 0.0)  # a zombie's or an orphan's seconds never count back
        s.append((now, cpu))
        while len(s) > 2 and now - s[1][0] >= CPU_WINDOW:
            del s[0]
        t0, c0 = s[0]
        if now - t0 >= CPU_WINDOW:
            cores = (cpu - c0) / (now - t0)
            out[jid] = {"cores": round(cores, 2), "slots": slots_for(cores)}
    return out


def cpu_lines(jobs: list[Json]) -> list[str]:
    """The running light jobs the worker's last sample found over a slot's share, and by how much."""
    try:
        use = json.loads((jobs_dir() / ".worker" / "cpu.json").read_text())
    except (OSError, ValueError):
        return []
    running = {j["id"]: j for j in jobs if j["state"].get("state") == "running"}
    share = float(use.get("share") or slot_cores())
    over = [
        f"{jid} ({Path(camp(running[jid])).name or 'no campaign'}: {str(running[jid]['spec'].get('what', ''))[:40]}) "
        f"{u['cores']:.1f} cores, {u['cores'] / share:.1f} times a slot's {share:g}, charged {plural(u['slots'], 'slot')}"
        for jid, u in sorted(use.get("jobs", {}).items())
        if jid in running and u.get("slots", 1) > 1
    ]
    return [f"light jobs over their share: {'; '.join(over)}"] if over else []


def childless(jobs: list[Json], now: float) -> list[str]:
    """A line per job running on this host past its --minutes whose runner beats but has no child
    process: it waits on nothing it started (a slot's lock it never got), so nothing ends it but the lead."""
    late = [
        j
        for j in jobs
        if j["state"].get("state") == "running"
        and j["state"].get("runner")
        and j["state"].get("started")
        and j["state"].get("host") == HOST
        and same_boot(j["state"].get("boot"))
        and now > float(j["state"]["started"]) + 60 * int(j["spec"].get("minutes") or 0)
        and now - (mtime(j["dir"] / "heartbeat") or 0.0) < STALE
    ]
    if not late:
        return []
    parents = {ppid for ppid, _ in proc_table().values()}
    out: list[str] = []
    for j in late:
        pid, minutes = int(j["state"]["runner"]), int(j["spec"].get("minutes") or 0)
        if pid in parents:
            continue
        ran = (now - float(j["state"]["started"])) / 60
        out.append(
            f"{j['id']} ({str(j['spec'].get('what', ''))[:40]}) has run {ran:.0f} min, past its --minutes {minutes}, "
            f"and its runner {pid} has no child process: `campaign job cancel {j['id']}`"
        )
    return out


def children() -> set[int]:
    """This process's children, exited ones included."""
    me = os.getpid()
    return {pid for pid, (ppid, _) in proc_table().items() if ppid == me}


def reap_runners(pids: set[int]) -> None:
    """Waits for the runners in PIDS that exited, so none stays a zombie: the worker spawns them and
    never waits otherwise, and a worker re-executed in place is still their parent."""
    for pid in list(pids):
        try:
            done = os.waitpid(pid, os.WNOHANG)[0]
        except ChildProcessError:  # reaped already, or not this process's child
            done = pid
        if done:
            pids.discard(pid)


STALL = 30  # minutes runnable work may wait beside idle slots before `check` warns
WASTED = ("cancelled", "skipped", "interrupted", "timeout")  # ended without a result


def spans(jobs: list[Json], now: float) -> list[tuple[Json, float, float]]:
    """Each job phase that held a slot, from its start to its end (now while it runs)."""
    out: list[tuple[Json, float, float]] = []
    for j in phases(jobs):
        st = j["state"]
        end = st.get("ended") or (now if st.get("state") == "running" else None)
        if st.get("started") and end and j["spec"].get("level") != "none":
            out.append((j, float(st["started"]), float(end)))
    return out


def waits(jobs: list[Json], now: float) -> list[tuple[Json, float, float]]:
    """Each job's runnable wait: from its submission or its last dependency's end to its start (its
    cancellation, or now while queued), per phase. A job behind a dependency that did not pass has none."""
    jobs = phases(jobs)
    by_id = {j["id"]: j for j in jobs}
    out: list[tuple[Json, float, float]] = []
    for j in jobs:
        deps = [by_id.get(x) for x in j["spec"].get("after", [])]
        if any(d is None or d["state"].get("state") != "done" for d in deps):
            continue
        ready = max([float(j["spec"].get("submitted") or 0), *(float(d["state"].get("ended") or 0) for d in deps if d)])
        st = j["state"]
        until = float(st.get("started") or st.get("ended") or (now if st.get("state") == "queued" else 0))
        if until > ready:
            out.append((j, ready, until))
    return out


def idle_for(job: Json, live: dict[str, tuple[Json, float]], slots: int) -> bool:
    """Whether the slots JOB could take were free beside the LIVE jobs (each with the light slots it was
    charged): its light slots with no drain, a heavy job's own cores, or, for a drain, the whole machine;
    never while its build slot is in use."""
    level, slot = job["spec"].get("level"), slot_of(job["spec"])
    if level == "none" or (slot and any(slot_of(x["spec"]) == slot for x, _ in live.values())):
        return False
    if drains(job):
        return not live
    if level in HEAVY:
        return not any(x["spec"].get("level") in HEAVY for x, _ in live.values())
    if any(drains(x) for x, _ in live.values()):
        return False
    taken = sum(w for x, w in live.values() if x["spec"].get("level") not in HEAVY)
    return taken + min(charged(job, 0, 0), slots) <= slots


def idle_minutes(
    jobs: list[Json], now: float, since: float, only: Collection[str] | None = None
) -> tuple[dict[str, int], int, int]:
    """Minute by minute since SINCE: per job (of ONLY), the minutes it waited runnable beside a free slot
    it could take; the minutes any job did; and the minutes a drain held the machine."""
    held = [x for x in spans(jobs, now) if x[2] > since]
    waiting = [x for x in waits(jobs, now) if x[2] > since and (only is None or x[0].get("job", x[0])["id"] in only)]
    if only is not None:  # sample only from the first wait
        since = max(since, min((a for _, a, _ in waiting), default=now))
    slots = light_slots()
    weights = {j["id"]: charged(j, a, b) for j, a, b in held}
    per_job: Counter[str] = Counter()
    idle = drained = 0
    for t in range(int(since) + 30, int(now), 60):
        live = {j["id"]: (j, weights[j["id"]]) for j, a, b in held if a <= t < b}
        drained += any(drains(j) for j, _ in live.values())
        stuck = [j.get("job", j)["id"] for j, a, b in waiting if a <= t < b and idle_for(j, live, slots)]
        per_job.update(stuck)
        idle += bool(stuck)
    return dict(per_job), idle, drained


def queue_health(jobs: list[Json], now: float) -> Json:
    """The host's last hour from the job records: light slot-minutes used (the slots each job was
    charged) against the slots, minutes a drain held it, minutes runnable work waited beside idle
    slots, and the jobs that ended, by result."""
    since = now - 3600
    held = [x for x in spans(jobs, now) if x[2] > since]
    used = (
        sum((min(b, now) - max(a, since)) * charged(j, a, b) for j, a, b in held if j["spec"].get("level") not in HEAVY)
        / 60
    )
    _, idle, drained = idle_minutes(jobs, now, since)
    ended = [j for j in jobs if float(j["state"].get("ended") or 0) > since]
    return {
        "used": round(used),
        "capacity": 60 * light_slots(),
        "drained": drained,
        "idle": idle,
        "ended": len(ended),
        "failed": sum(j["state"].get("state") == "failed" for j in ended),
        "wasted": dict(Counter(j["state"]["state"] for j in ended if j["state"].get("state") in WASTED)),
        "filler": sum(j["state"].get("state") == "queued" and int(j["spec"].get("priority", 0)) < 0 for j in jobs),
        "kept": idle_kept(since, now),
    }


def health_lines(h: Json) -> list[str]:
    """The lines a lead's report quotes, over the last hour: host use, wasted jobs and, from idle.log,
    what a drain kept light slots idle for."""
    share = round(100 * h["used"] / h["capacity"]) if h["capacity"] else 0
    kinds = ", ".join(f"{n} {k}" for k, n in sorted(h["wasted"].items()))
    kept = sorted(h.get("kept", {}).items(), key=lambda kv: -kv[1][1])
    causes = ", ".join(f"{m:.0f} min {IDLE_WHAT.get(c, c)} ({s:.0f} slot-minutes)" for c, (m, s) in kept)
    return (
        [
            f"host, last hour: light slots {share}% used ({h['used']} of {h['capacity']} slot-minutes), "
            f"drains {h['drained']} min, runnable work beside idle slots {h['idle']} min",
            f"jobs ended, last hour: {h['ended']}, {h['failed']} failed, {sum(h['wasted'].values())} produced nothing"
            + (f" ({kinds})" if kinds else ""),
        ]
        + ([f"a drain kept light slots idle, last hour: {causes}: {jobs_dir() / 'idle.log'}"] if kept else [])
    ) + (
        [f"light slots {100 - share}% idle and no --priority -1 work queued: queue fuzz, soaks or benchmarks"]
        if share < 75 and not h.get("filler")
        else []
    )


def long_timeouts(jobs: list[Json], ident: str, now: float) -> list[tuple[str, str]]:
    """A note per kind of run (its `what` stem) of this campaign in the last day whose --minutes is over
    twice three times the median of its passed runs (three at least): a hang runs that long for nothing."""
    runs: dict[tuple[str, str], list[float]] = {}
    last: dict[tuple[str, str], Json] = {}
    for j in sorted(jobs, key=lambda j: float(j["spec"].get("submitted") or 0)):
        if j["spec"].get("campaign") != ident or not what_stem(j):
            continue
        kind, st = (str(j["spec"].get("repo", "")), what_stem(j)), j["state"]
        if st.get("state") == "done" and st.get("started") and st.get("ended"):
            runs.setdefault(kind, []).append(float(st["ended"]) - float(st["started"]))
        if now - float(j["spec"].get("submitted") or 0) < 86400:
            last[kind] = j
    out: list[tuple[str, str]] = []
    for kind, j in last.items():
        took = runs.get(kind, [])
        enough = math.ceil(3 * statistics.median(took) / 60) if len(took) >= 3 else 0
        if enough and 2 * enough < int(j["spec"].get("minutes") or 0):
            out.append(
                (
                    "note",
                    f"{kind[1]}: --minutes {j['spec']['minutes']}, but its last {len(took)} passed runs took "
                    f"{statistics.median(took) / 60:.1f} min at the median: --minutes {enough} stops a hang sooner",
                )
            )
    return out


def stalls(jobs: list[Json], now: float) -> list[tuple[str, str]]:
    """A warning when a queued job waited over STALL minutes beside idle slots: the lead's to fix."""
    queued = {j["id"] for j in jobs if j["state"].get("state") == "queued" or j["state"].get("phase") == "built"}
    per_job: dict[str, int] = idle_minutes(jobs, now, now - 86400, queued)[0] if queued else {}
    stuck = {k: m for k, m in per_job.items() if m > STALL}
    if not stuck:
        return []
    worst = max(stuck, key=lambda k: stuck[k])
    down = "" if worker_alive() else "; the worker is down (a submit or wait starts it)"
    text = f"{plural(len(stuck), 'queued job')} waited over {STALL} minutes beside idle slots (longest {worst}, "
    return [("warning", text + f"{stuck[worst]} min){down}: `campaign job show {worst}`")]


# a batch of heavy jobs run back to back behind one drain of light work, bounded so light work still
# gets the machine: the queue history's batches (12 h, 2026-11-18) ran a median of 2.7 minutes per job
BATCH_JOBS = int(os.environ.get("CAMPAIGN_BATCH_JOBS") or 6)
BATCH_MINUTES = float(os.environ.get("CAMPAIGN_BATCH_MINUTES") or 30)
YIELD_SECONDS = 2 * 3600.0  # a full batch's yield starts light work expected to end within this of the running work
DEFER_MAX = 2 * 3600.0  # seconds a deferred drain may wait from its readiness; 2 h: replayed at 2, 3 and 4 h


def batch_of(jobs: list[Json]) -> Json:
    """The newest heavy job's batch ({"since", "jobs"}) while one drain still serves it: the job runs,
    or no light job started after it ended. {} once light work was readmitted, or with no heavy job.
    A heavy job's build (`phases`' view with "job") is that job's own phase, never light work readmitted."""
    heavy = [j for j in jobs if j["spec"].get("level") in HEAVY and j["state"].get("batch")]
    if not heavy:
        return {}
    last = max(heavy, key=lambda j: float(j["state"].get("claimed") or 0))
    ended = float(last["state"].get("ended") or 0)
    if last["state"].get("state") == "running" or not ended:
        return dict(last["state"]["batch"])
    readmitted = any(
        j["spec"].get("level") == "light" and "job" not in j and float(j["state"].get("claimed") or 0) > ended
        for j in jobs
    )
    return {} if readmitted else dict(last["state"]["batch"])


def phases(jobs: list[Json]) -> list[Json]:
    """The jobs as the holds they take. A heavy job the worker builds in two phases (queued, or its
    state names a phase) is two: its build under light, then its command at its level after it. Each
    phase keeps the job it is of under "job"; a built job waiting for its hold keeps its checkout, as
    does a drain claimed without a build (phase "built" from its claim)."""
    out: list[Json] = []
    for j in jobs:
        spec, st = j["spec"], j["state"]
        if st.get("phase") == "built" and st.get("state") == "running" and not spec.get("build"):
            out.append({**j, "job": j, "state": {**st, "state": "queued", "claimed": st.get("admitted")}})
            continue
        if not (spec.get("build") and spec.get("level") in HEAVY and (st.get("phase") or st.get("state") == "queued")):
            out.append(j)
            continue
        b = st.get("build") or {}
        build = {
            **j,
            "id": f"{j['id']}:build",
            "job": j,
            "spec": {**spec, "level": "light", "cmd": spec["build"], "minutes": LIGHT_RUN},
            "state": {
                "state": "done" if st.get("phase") in ("built", "run") else st["state"],
                "claimed": st.get("claimed"),
                "started": b.get("started"),
                "ended": b.get("ended"),
            },
        }
        waiting = st["state"] == "running" and st.get("phase") != "run"
        run = {**st, "state": "queued" if waiting else st["state"], "claimed": st.get("admitted")}
        out += [build, {**j, "job": j, "spec": {**spec, "after": [build["id"]]}, "state": run}]
    return out


def slot_dependents(jobs: list[Json]) -> set[str]:
    """The queued jobs at the code of a build they run `--after` that is the latest build of a directory
    both name in their slot (ALL: of every directory): the jobs the backstop guards (`guards`), which a
    job at other code writing that directory between would end 125. `queue_order` ties them first."""
    by_id = {j["id"]: j for j in jobs}
    queued = [j for j in jobs if j["state"].get("state") == "queued" and slot_of(j["spec"])]
    builds = {b["id"]: b for j in queued for b in guards(j["spec"], by_id) if b["state"].get("state") == "done"}

    def started(b: Json) -> float:
        return float(b["state"].get("started") or 0)

    def latest(b: Json, dirs: Collection[str]) -> bool:
        """Whether no build of B's slot writing one of DIRS started after B."""
        slot = slot_of(b["spec"])
        return not any(
            slot_of(x["spec"]) == slot and started(x) > started(b) and touches(job_dirs(x["spec"]).writes, dirs)
            for x in builds.values()
        )

    def first(j: Json) -> bool:
        mine = job_dirs(j["spec"])
        for g in guards(j["spec"], by_id):
            if g["id"] in builds:
                writes = job_dirs(g["spec"]).writes
                names = mine.writes | mine.reads
                if any(
                    latest(g, {d}) for d in (names if ALL in writes else writes if ALL in names else writes & names)
                ):
                    return True
        return False

    return {j["id"] for j in queued if first(j)}


def light_holds() -> list[Json]:
    """quiet's live light holds (`quiet.live`: holder running, deadline ahead), read with quiet's own
    reader: each one's name, start (when its file was written) and deadline."""
    out: list[Json] = []
    for path in quiet.entries():
        info = quiet.read(path)
        start = quiet.mtime(path)
        if quiet.get(info, "level") == "light" and start is not None and quiet.live(info):
            out.append({"name": path.name, "start": start, "until": float(quiet.get(info, "until"))})
    return out


def plan(
    jobs: list[Json],
    now: float,
    turn: Json,
    charges: dict[str, int] | None = None,
    quiet_holds: Callable[[], Collection[Json]] | None = None,
    *,
    why: Json | None = None,
) -> tuple[list[Json], list[Json], Json]:
    """One worker tick, decided from the job records, CHARGES (the light slots measured use takes, by
    job) and QUIET_HOLDS (quiet's light holds, `light_holds`, read once a due drain could take its hold):
    the queued jobs to start, in order (a heavy one's state carries its batch), the jobs to skip (one
    they run after did not succeed), and the drain turn's record ({} for none). WHY, when given, is
    filled with what the tick left idle and what kept it (`idle_cause` reads it). A heavy job with a
    build starts it as light work (state phase "build"); once built, it waits in the heavy queue's order
    for its hold (phase "run": the worker admits it). One drain is claimed at a time until drains are due, then
    every due one, in one fair order (`fair`: priority, then the campaign with fewer drains admitted since the
    first waiting drain became ready, then submit order); a drain takes its hold once it is due (or in a lull:
    no light work waits for the machine but work that would run past a drain's due, or that runs after a drain,
    which goes after it either way) and no light job runs (a drain claimed earlier waits in phase "built"), after which no light job
    starts until it ends. A deferred drain (priority below 0) is due a DRAIN_WAIT after work of higher
    priority last waited, or once it has been ready longer than DEFER_MAX (2 h) whatever work waits
    (`capped`): then it is claimed and served as any due drain of its priority, after the due drains of
    higher priority.

    One order by readiness until a drain is due: a drain ready at R (its submit, or its `--after` jobs'
    end) is due at D = R + DRAIN_WAIT, whatever drain ran since. Before D, light work ready before R
    (`free_since`) goes ahead of it whatever its length; work ready after R starts only if expected to end
    by max(D, E), E the expected end of the work running. From D no light job that has not started goes
    ahead of a due drain; while it waits on running light work, queued work expected to end by E starts
    beside it as backfill, in the queue's order with its expectation for its --minutes (shortest first),
    within the free light slots and the fair share. While the light work running since before the drain
    fell due (at D, or when a window made it due) overruns E, short of its --minutes, backfill is work
    expected to take no longer than the overrun has lasted, DRAIN_SLACK at most: a second past E admits a
    second of backfill, never ten minutes. A job's expectation is what its command's runs measured,
    at most its --minutes; with no run, its --minutes, where it is killed: no job backfills on a guess,
    and work at its --minutes is ending, not overrunning. A live light hold the worker did not start
    (another session's quiet) that a due drain's hold would also wait behind is work it waits on when it
    started before the drain could first take its hold: when the work running as it fell due and was
    built ends, backfill since aside. E is then also the earliest deadline among those holds; quiet counts
    none past its deadline. While one holds, the drain stays unadmitted, since quiet keeps every new light
    hold out behind a waiting drain, backfill too; it is admitted at a tick that starts no light work. The
    two ceilings:
    - a due drain waits at most until the work running at D, and the outside holds granted before it
      ends, have ended (an outside hold by its deadline), and so has the backfill started meanwhile: by E
      even when that work ends sooner, or by as long past E as that work had overrun it when backfill last
      started (DRAIN_SLACK at most), plus what a backfill overruns its own expectation by; after the due
      drains ahead of it in drain order, plus one batch cap's yield per full batch ahead of it: after a
      batch of BATCH_JOBS drains or BATCH_MINUTES back to back, the light work one tick starts goes
      first, ahead of the drains' builds, each job expected to end by max(now, E) + YIELD_SECONDS (2 h);
    - light work waits at most one drain turn (DRAIN_TURN) once a drain is due: the batch cap ends each
      run of back-to-back drains, and the light work queued before them starts then."""
    claimed = [j for j in jobs if drains(j) and j["state"].get("state") == "running"]
    pending = [  # the drains not yet admitted to their hold
        j
        for j in jobs
        if drains(j)
        and (
            j["state"].get("state") == "queued"
            or (j["state"].get("state") == "running" and j["state"].get("phase") in ("build", "built"))
        )
    ]
    # the work behind a drain not ended, directly or through its afters: none of it starts before that drain ends
    after_drain = {j["id"] for j in (*pending, *claimed)}
    while more := {j["id"] for j in jobs if after_drain & set(j["spec"].get("after", []))} - after_drain:
        after_drain |= more
    first = slot_dependents(jobs)
    # a slot is one build directory: one job at a time, a built one keeping it while it waits for its hold
    busy = held_slots(jobs)
    jobs = phases(jobs)
    charges = charges or {}
    # a drain waits two of its capped lengths for a lull: light work keeps most of the machine
    drain_wait = float(os.environ.get("CAMPAIGN_DRAIN_WAIT", str(2 * SHORT_RUN * 60)))
    drain_slack = float(os.environ.get("CAMPAIGN_DRAIN_SLACK", "600"))
    drain_turn = float(os.environ.get("CAMPAIGN_DRAIN_TURN", "3600"))
    defer_max = float(os.environ.get("CAMPAIGN_DEFER_MAX", str(DEFER_MAX)))
    age = float(os.environ.get("CAMPAIGN_AGE", "3600"))  # seconds before a queued job outranks shorter ones
    states = {j["id"]: j["state"].get("state") for j in jobs}
    queued = [j for j in jobs if states[j["id"]] == "queued"]
    running = [j for j in jobs if states[j["id"]] == "running"]
    heavy = any(j["spec"].get("level") in HEAVY for j in running)
    # a "none" job takes no hold: it never waits for a light slot, and has its own as many
    # a light job takes the slots it declares or is measured using
    lights = [j for j in running if j["spec"].get("level") not in (*HEAVY, "none")]
    light = sum(light_weight(j, charges) for j in lights)
    bare = sum(1 for j in running if j["spec"].get("level") == "none")
    late = sum(
        light_weight(j, charges) if j in lights else 1
        for j in running
        if j["spec"].get("level") not in HEAVY and int(j["spec"].get("priority", 0)) < 0
    )
    # fair share: campaigns with light work split the slots; within one, the shortest job first
    holds: Counter[str] = Counter()
    for j in lights:
        holds[camp(j)] += light_weight(j, charges)

    def held(j: Json) -> bool:
        """Whether J's build slot is another job's: a built job keeps its own while it waits for its hold."""
        return slot_of(j["spec"]) in busy and j["state"].get("phase") != "built"

    # how long each command took, oldest run first
    took: dict[tuple[str, str, str], list[float]] = {}
    builds: dict[str, list[float]] = {}  # a heavy job's builds, by repository
    for j in sorted(jobs, key=lambda j: j["id"]):
        st = j["state"]
        if st.get("state") == "done" and st.get("started") and st.get("ended"):
            took.setdefault(run_kind(j["spec"]), []).append(float(st["ended"]) - float(st["started"]))
            if j["id"].endswith(":build"):
                builds.setdefault(str(j["spec"].get("repo", "")), []).append(float(st["ended"]) - float(st["started"]))

    def expect(j: Json) -> float:
        """How long view J should run: a build that never ran, as long as its repository's last builds."""
        spec = j["spec"]
        last = builds.get(str(spec.get("repo", "")), [])[-3:]
        if j["id"].endswith(":build") and run_kind(spec) not in took and last:
            return min(60.0 * LIGHT_RUN, max(last))
        return expected_seconds(spec, took)

    # when each slot's last job, and each job, ended: the work behind them waited for them
    freed: dict[str, float] = {}
    finished: dict[str, float] = {}
    for v in jobs:
        finished[v["id"]] = stop = float(v["state"].get("ended") or 0)
        if slot := slot_of(v["spec"]):
            freed[slot] = max(freed.get(slot, 0.0), stop)

    # deferred drains wait for work of higher priority: the priorities waiting now, and when each last did
    def prio(j: Json) -> int:
        return int(j["spec"].get("priority", 0))

    def ready(j: Json) -> bool:
        return all(states.get(x) == "done" for x in j["spec"].get("after", []))

    top = max((prio(j) for j in queued if j["spec"].get("level") != "none" and ready(j)), default=None)
    waited: dict[int, float] = {}
    for j in jobs:
        if j["spec"].get("level") != "none":
            stop = float(j["state"].get("claimed") or j["state"].get("ended") or 0)
            waited[prio(j)] = max(waited.get(prio(j), 0.0), stop)

    def eligible(j: Json) -> bool:
        """Whether drain J may be claimed: a deferred one only while no work of higher priority waits, or
        once `capped`."""
        return prio(j) >= 0 or top is None or top <= prio(j) or capped(j)

    def became_ready(j: Json) -> float:
        """When drain J became ready: its submit, or its `--after` jobs' end (its own build does not count)."""
        afters = (finished.get(x, 0.0) for x in j["spec"].get("after", []))
        return max([float(j["spec"].get("submitted") or 0), *afters])

    def free_since(j: Json) -> float:
        """When light view J could first take the machine: its submit, its slot's and its afters' last end."""
        afters = (finished.get(x, 0.0) for x in j["spec"].get("after", []))
        return max(float(j["spec"].get("submitted") or now), freed.get(slot_of(j["spec"]), 0.0), *afters)

    def due_at(j: Json) -> float:
        """When drain J falls due: DRAIN_WAIT after it became ready, whatever drain ran since; a deferred
        one DRAIN_WAIT after work of higher priority last waited, unless `capped` first."""
        since = became_ready(j)
        if prio(j) < 0:  # a stretch with no work of higher priority waiting
            since = max([since, *(t for p, t in waited.items() if p > prio(j))])
        return since + drain_wait

    def cap_at(j: Json) -> float:
        """When deferred drain J's wait reaches DEFER_MAX from its readiness (inf for any other drain)."""
        return became_ready(j) + defer_max if prio(j) < 0 else math.inf

    def capped(j: Json) -> bool:
        """Whether deferred drain J has been ready longer than DEFER_MAX: due and claimable whatever waits."""
        return now > cap_at(j)

    def due_by(j: Json) -> float:
        """When drain J is due at the latest: its due, or its cap's."""
        return min(due_at(j), cap_at(j))

    # one drain at a time in a lull, from its claim (its build, or its wait for admission) to its end; a deferred
    # one claimed before work of higher priority came waits aside, so it holds no other drain back
    drain_busy = any(eligible(j) or j not in pending for j in claimed)
    # the drains that may take the machine: not waiting for their slot (a claimed one holds its own)
    ready_drains = [
        j
        for j in pending
        if eligible(j) and ready(j) and (j["state"].get("state") == "running" or slot_of(j["spec"]) not in busy)
    ]
    # an admitted drain holds the machine: quiet keeps new light holds out until it ends, and one
    # started before its hold is granted would cut ahead of it
    holding = any(j not in pending for j in claimed)

    def mine(j: Json) -> bool:
        """Whether view J is a drain's: its build, or its hold."""
        return drains(j.get("job", j))

    def waits_for_host(j: Json) -> bool:
        """Whether light view J waits for the machine: not a drain's build, not held by its slot (a built
        drain's, a running job's)."""
        return j["spec"].get("level") not in (*HEAVY, "none") and not mine(j) and not held(j)

    wanting = {camp(j) for j in queued if waits_for_host(j)}
    # one order by readiness: the work ready before the first ready drain goes ahead of it
    first_ready = min((became_ready(j) for j in ready_drains), default=math.inf)
    sharing = max(1, len(wanting | {c for c, n in holds.items() if n}))
    slots = light_slots(heavy)
    share = math.ceil(slots / sharing)  # no slot idles while every campaign has its share
    # shortest first, except that a job queued past `age` goes ahead of newer work of its priority in
    # submit order, and one at 0 or above rises to AGED_PRIORITY, so a stream of shorter or plain
    # evidence never starves it; gate checks and landings stay above, deferred work within its own
    aged = {j["id"] for j in queued if now - float(j["spec"].get("submitted") or now) > age}

    # a draining hold blocks new light holds until the running ones end: start one only when
    # they all end soon; past its wait, only light work that ends before them fills the lull
    def ends(r: Json) -> float:
        return float(r["state"].get("started") or now) + expect(r)

    def killed(r: Json) -> float:
        """When running work R reaches its --minutes."""
        return float(r["state"].get("started") or now) + declared_seconds(r["spec"])

    lights_end = max((ends(r) for r in lights), default=now)
    # an overdue drain also waits for a running strict job, which light work may share
    free_at = max([lights_end, *(ends(r) for r in running if r["spec"].get("level") == "strict")])
    drain_ok = lights_end - now <= drain_slack
    if turn and window_until(turn, now) <= 0:
        turn = {}  # the turn or window is over: no count to carry
    # an open window: every ready drain is due, back to back
    window = window_until(turn, now) > 0
    # a drain waiting for its build slot, or a deferred one behind work of higher priority, holds no one up
    overdue = {j["id"] for j in ready_drains if window or now >= due_at(j) or capped(j)}
    if overdue and not window:
        # an overdue drain opens a turn: the queued drains run back to back for DRAIN_TURN
        # its count starts when its first drain became ready: a lull's drain admitted since got in ahead of it
        turn = {"until": now + drain_turn, "for": "drain turn", "opened": now, "since": min(now, first_ready)}
        window = True

    # the work a due drain waits on is the light work running since before it fell due: at its due, or when
    # the window made it due (its turn's opening, or its readiness after that); what started since is backfill.
    # While that work overruns its expectation, short of its --minutes, backfill may end `slack` past now
    # instead of by its end: never on a backfill's own overrun, so backfill can't chain past it
    opened = float(turn.get("opened") or now)

    def fall_due(j: Json) -> float:
        return min(due_by(j), max(opened, became_ready(j)))

    fell_due = min([now, *(fall_due(j) for j in ready_drains if j["id"] in overdue)])
    waited_on = [r for r in lights if overdue and float(r["state"].get("started") or now) < fell_due]
    # the light holds a due drain ready for its hold also waits on: quiet's, not the worker's (job-ID, and
    # job-ID-build), granted before the drain could first take its hold. One granted since got in only while
    # the drain stayed out of quiet's queue for backfill: it keeps no drain out
    ready_for_hold = [
        d
        for d in ready_drains
        if d["id"] in overdue and (d["state"].get("phase") == "built" or not d["spec"].get("build"))
    ]
    outside: list[Json] = []
    if quiet_holds is not None and ready_for_hold:
        # when it could first take its hold: once the work running when it was due and built ends; never
        # through backfill started since, whose overlap would carry it on for as long as the queue lasts
        could = math.inf
        for d in ready_for_hold:
            ready_at = max(fall_due(d), float((d["state"].get("build") or {}).get("ended") or 0))
            ran = [
                float(v["state"].get("ended") or (math.inf if states[v["id"]] == "running" else 0))
                for v in jobs
                if v["spec"].get("level") != "none" and float(v["state"].get("started") or math.inf) < ready_at
            ]
            could = min(could, max([ready_at, *ran]))
        runs = {v.get("job", v)["id"] for v in jobs if v.get("job", v)["state"].get("state") == "running"}
        ours = {f"job-{x}{part}" for x in runs for part in ("", "-build")}
        outside = [h for h in quiet_holds() if h["name"] not in ours and float(h["start"]) < could]
    out_by = min((float(h["until"]) for h in outside), default=math.inf)  # the earliest deadline
    # backfill beside overrunning work may take as long as the overrun has lasted, DRAIN_SLACK at most
    over = now - max(map(ends, waited_on)) if waited_on else -1.0
    overruns = over >= 0 and now < max(map(killed, waited_on))
    slack = min(drain_slack, over) if overruns else 0.0
    if outside:
        free_at = max(free_at, out_by)
    # a due drain waits on running light work: what starts beside it is backfill, shortest first by its
    # expectation within the queue's order
    backfill = bool(overdue) and (bool(lights) or bool(outside))
    queued = queue_order(queued, aged, holds, first, expect if backfill else None)
    # before E the drain waits at most until the work it waits on reaches its deadline (T, where it is killed;
    # never backfill's, so the bound can't chain). Where a strict drain gets no cores of its own, backfill whose
    # deadline is past T plus DRAIN_SLACK is held; where cores split it is not, so an exclusive drain there
    # can still be lengthened
    holding_on = [*waited_on, *(r for r in running if r["spec"].get("level") == "strict")]
    deadlines = [*map(killed, holding_on), *(float(h["until"]) for h in outside)]
    unsplit = any(
        not quiet.splits_cores(ChainMap(d["spec"].get("env") or {}, os.environ))
        for d in ready_drains
        if d["id"] in overdue
    )
    killed_by = max(deadlines) + drain_slack if waited_on and over < 0 and unsplit else math.inf

    def ends_by(j: Json) -> float:
        """When work J started now must end: by the due of a ready drain that became ready before it, or now
        (plus `slack`) once any drain is due, or the running work's end, whichever is later; inf when no drain
        bounds it."""
        if overdue:
            return max(now + slack, free_at)
        dues = [due_by(d) for d in ready_drains if became_ready(d) <= free_since(j)]
        return max(min(dues), free_at) if dues else math.inf

    # while the last heavy job's drain holds and its batch has room, the next heavy job goes first, so
    # light work is not readmitted between them; a full batch lets the light work the readiness order
    # admits go first once, and the drains behind it wait for their turn
    batch = batch_of(jobs)
    room = bool(batch) and batch["jobs"] < BATCH_JOBS and now - batch["since"] < 60 * BATCH_MINUTES
    if batch:
        queued.sort(key=lambda j: (j["spec"].get("level") in HEAVY) != room)
    full = bool(batch) and not room and not heavy and not lights  # its drain holds: nothing of ours runs
    # drains admitted by campaign in the turn; outside one, since the first ready drain became ready
    since = float(turn.get("since") or turn.get("opened") or (now if turn else first_ready))
    taken = Counter(
        camp(j)
        for j in jobs
        if drains(j) and float(j["state"].get("admitted") or j["state"].get("started") or 0) >= since
    )

    def past_due(j: Json) -> bool:
        """Whether view J, started now, would end past what `ends_by` allows (a full batch's yield: past
        YIELD_SECONDS more), or reach its deadline past `killed_by`: a drain goes ahead of it."""
        by = max(ends_by(j), max(now, free_at) + YIELD_SECONDS) if full else ends_by(j)
        return now + expect(j) > by or now + declared_seconds(j["spec"]) > killed_by

    # light work that could start before a drain's due: none, and it is a lull (the docstring's rule)
    before_due = any(waits_for_host(j) and not past_due(j) and j.get("job", j)["id"] not in after_drain for j in queued)

    def fair(j: Json) -> tuple[Any, ...]:
        """Drain view J's place among drains: by priority, then the campaign with fewer drains admitted (`taken`),
        then submit order."""
        of = j.get("job", j)
        return (-prio(of), taken[camp(of)], float(of["spec"].get("submitted") or 0), of["id"])

    def drain_order(j: Json) -> tuple[Any, ...]:
        """Work ready before every ready drain first, then overdue drains in `fair` order; the rest keep their
        order."""
        of = j.get("job", j)
        if not mine(j) and not overdue and free_since(j) < first_ready:
            return (-1,)
        if not (mine(j) and of["id"] in overdue):
            return (1,)
        return (0, *fair(j))

    # the overdue drains ready for their hold (built, or with nothing to build) and not admitted, ahead of
    # the job at hand: a later drain's build starts beside them only if it ends before the work they wait for
    ahead: set[str] = set()
    if not full:  # a due drain's turn: its build takes the first free light slot
        queued.sort(key=drain_order)
        # the drains a lull may claim keep their places, taken in `fair` order as the due ones are
        places = [i for i, j in enumerate(queued) if mine(j) and j.get("job", j)["id"] not in overdue]
        for i, j in zip(places, sorted((queued[i] for i in places), key=fair)):
            queued[i] = j
    else:  # the yield: light work takes the free slots before any drain's build
        queued.sort(key=lambda j: (j["spec"].get("level") in HEAVY, mine(j)))
    yielded = False  # a full batch's light work started this tick
    start: list[Json] = []
    skip: list[Json] = []
    reserved = False  # an aged light job too wide for the free slots: the light work behind it waits
    parked: list[Json] = []  # a due drain only outside holds keep from its hold
    kept: Counter[str] = Counter()  # the runnable light work the tick leaves queued, by what keeps it

    def keep(j: Json, weight: int, by: str) -> None:
        if weight and not mine(j):
            kept[by] += 1

    for j in queued:
        deps = [states.get(x, "missing") for x in j["spec"].get("after", [])]
        if any(s not in ("queued", "running", "done") for s in deps):
            skip.append(j.get("job", j))
            continue
        is_heavy = j["spec"].get("level") in HEAVY
        of = j.get("job", j)  # a phase starts the job it is of: its build, or its command's hold
        if (
            is_heavy
            and mine(j)
            and of["id"] in overdue
            and (of["state"].get("phase") == "built" or not of["spec"].get("build"))
        ):
            ahead.add(of["id"])
        is_bare = j["spec"].get("level") == "none"
        is_late = int(j["spec"].get("priority", 0)) < 0
        weight = 0 if is_heavy or is_bare else min(light_weight(j, charges), slots)
        waiting = any(s != "done" for s in deps)
        if weight and light + weight > slots and not waiting:
            reserved = reserved or j["id"] in aged
            keep(j, weight, "slots")
            continue
        if waiting or (is_heavy and heavy) or (is_bare and bare >= slots) or (weight and reserved):
            keep(j, 0 if waiting else weight, "reserved")
            continue
        if mine(j):
            if yielded or (drain_busy and of["state"].get("state") == "queued" and of["id"] not in overdue):
                continue  # light work goes first after a full batch; one drain is claimed at a time until due
            # it is due, or a lull in light work (a deferred drain has its stretch instead)
            lull = prio(of) >= 0 and not before_due and (drain_ok or of["state"].get("state") == "running")
            if of["id"] not in overdue and not lull:
                continue
            if not is_heavy and ahead and now + expect(j) > free_at:
                continue  # a built drain ahead waits for its hold: this build would hold it back longer
        if (weight or is_heavy) and not mine(j) and past_due(j):
            keep(j, weight, "drain")
            continue  # a drain would wait past its due (a full batch's yield: past YIELD_SECONDS more)
        if weight and holding:
            keep(j, weight, "drain")
            continue  # a drain holds the machine: light work starts once it ends
        if is_late and not is_heavy and late >= max(1, slots // 2):
            keep(j, weight, "deferred")
            continue  # deferred work never takes every slot from the direct path
        if not is_heavy and not is_bare and not mine(j) and len(wanting) > 1 and holds[camp(j)] >= share:
            keep(j, weight, "share")
            continue  # its campaign has its share while another campaign waits
        if held(j):
            keep(j, weight, "slot")
            continue  # its slot's job runs: it waits its turn, and the jobs behind it go on
        if is_heavy and drains(j) and (light or (outside and of["id"] in overdue)):
            if not light and not parked:  # outside holds alone: admitted after the loop unless backfill starts
                parked.append(j)
                busy |= {slot_of(j["spec"])} - {""}
                drain_busy = True
            elif of["state"].get("state") == "queued":  # claimed now, it holds nothing until it is admitted
                start.append({**of, "state": {**of["state"], "phase": "built"}})
                busy |= {slot_of(j["spec"])} - {""}
                drain_busy = True
            continue  # its hold waits for the running work: quiet would keep new light work out meanwhile
        yielded = yielded or (full and bool(weight) and not mine(j))
        drain_busy = drain_busy or mine(j)
        if is_heavy:
            batch = {"since": batch["since"], "jobs": batch["jobs"] + 1} if room else {"since": now, "jobs": 1}
            slots = light_slots(True)  # light work beside it keeps to a heavy job's share from now on
            share = math.ceil(slots / sharing)
        ahead.discard(of["id"])
        state = {**of["state"], **({"batch": batch} if is_heavy else {})}
        start.append({**of, "state": {**state, "phase": "run" if is_heavy else "build"} if of is not j else state})
        busy |= {slot_of(j["spec"])} - {""}
        heavy = heavy or is_heavy
        light += weight
        bare += 1 if is_bare else 0
        holds[camp(j)] += weight
        late += (weight or 1) if is_late and not is_heavy else 0
    for j in parked:  # it takes its hold once no light work starts beside it: a tick with none admits it
        of = j.get("job", j)
        if light or heavy:
            if of["state"].get("state") == "queued":
                start.append({**of, "state": {**of["state"], "phase": "built"}})
            continue
        batch = {"since": batch["since"], "jobs": batch["jobs"] + 1} if room else {"since": now, "jobs": 1}
        state = {**of["state"], "batch": batch}
        start.append({**of, "state": {**state, "phase": "run"} if of is not j else state})
    if why is not None:
        due = [d for d in ready_drains if d["id"] in overdue]
        why.update(
            at=now,
            slots=slots,
            free=max(0, slots - light),
            kept=dict(kept),
            holds=[d["id"] for d in claimed if d not in pending],
            due=[d["id"] for d in due],
            since=min(map(fall_due, due), default=0.0),
            ready={d["id"]: due_by(d) for d in ready_drains if d["id"] not in overdue},
            lull=[d["id"] for d in ready_drains if d in claimed and d["id"] not in overdue],
            behind=[
                {
                    "job": r.get("job", r)["id"],
                    "build": mine(r),
                    "backfill": float(r["state"].get("started") or now) >= fell_due,
                    "until": ends(r),
                }
                for r in lights
            ]
            + [{"hold": h["name"], "until": float(h["until"])} for h in outside],
        )
    return start, skip, turn


IDLE_BEAT = 60.0  # seconds an unchanged cause goes unwritten in idle.log; a reader counts a line for two at most
IDLE_SIZE = 1 << 20  # bytes idle.log may reach before it is cut to its newest half
IDLE_WHAT = {  # each cause in idle.log, as `campaign status` words it
    "drain": "while a drain held the machine",
    "quiet": "while quiet kept an admitted drain waiting",
    "build": "for a due drain's build",
    "light": "behind light work running as a drain fell due",
    "backfill": "behind backfill",
    "outside": "behind a quiet hold the worker did not start",
    "due": "before a drain fell due",
}


def quiet_wait(job_id: str) -> str:
    """Why quiet keeps job JOB_ID's request for its hold waiting, as its marker says: "" once it holds."""
    return quiet.get(quiet.read(quiet.DIR / f"job-{job_id}.pending"), "why")


def idle_cause(why: Json, quiet_why: Callable[[str], str] | None = None) -> Json:
    """What keeps light slots idle beside queued light work in WHY, a tick's record from `plan`; {} when
    no drain does. Its cause is what the drain waits on last: "drain" (one holds the machine), "quiet"
    (quiet keeps that one's request waiting: QUIET_WHY, `quiet_wait`, says why), "build" (a due drain's
    own build), "light" (light work running since before it fell due), "backfill" (light work started
    beside it since), "outside" (a quiet hold the worker did not start), "due" (a drain not yet due,
    which work started now would run past). A drain a lull claimed before its due waits as a due one does,
    on its build or the light work running. ON names the job, the hold or quiet's reason, UNTIL when it
    is expected to end (a hold: its deadline; "due": the drain's due)."""
    waiting = int(why.get("kept", {}).get("drain", 0))
    if not waiting or not why.get("free"):
        return {}
    out: Json = {"free": why["free"], "slots": why["slots"], "waiting": waiting}
    if why["holds"]:
        drain = why["holds"][0]
        held = quiet_why(drain) if quiet_why else ""
        return {**out, "cause": "quiet" if held else "drain", "drain": drain, "on": held or drain, "until": 0.0}
    lull = why.get("lull", [])  # claimed before its due: it takes its hold once built and the light work ends
    if not why["due"] and not lull:
        drain = min(why["ready"], key=lambda d: why["ready"][d], default="")
        return {**out, "cause": "due", "drain": drain, "on": drain, "until": why["ready"].get(drain, 0.0)}
    drain = (why["due"] or lull)[0]
    last = max(why["behind"], key=lambda b: float(b["until"]), default=None)
    out.update(drain=drain, **({"since": why["since"]} if why["due"] else {}))
    if last is None:  # nothing runs: the tick admits it, or starts its build
        return {**out, "cause": "drain", "on": drain, "until": 0.0}
    if "hold" in last:
        return {**out, "cause": "outside", "on": last["hold"], "until": last["until"]}
    cause = "build" if last["build"] else "backfill" if last["backfill"] else "light"
    return {**out, "cause": cause, "on": last["job"], "until": last["until"]}


def note_idle(cause: Json, last: Json, now: float) -> Json:
    """Appends CAUSE (`idle_cause`'s; {} when no drain keeps a light slot idle) to idle.log as one JSON
    line, stamped, when what holds the slots (cause, drain, on) differs from LAST, the line before it, or
    LAST is IDLE_BEAT old: a line stands until the next, two IDLE_BEAT at most, so a dead worker's last
    one ends. Nothing follows a line that names no cause. Past IDLE_SIZE the file keeps its newest lines,
    half of IDLE_SIZE in bytes. Returns the last line written."""
    key = ("cause", "drain", "on")
    same = [cause.get(k) for k in key] == [last.get(k) for k in key]
    if same and (not cause or now - float(last.get("at") or 0) < IDLE_BEAT):
        return last
    line = {"at": now, "stamp": stamp(now), **cause}
    path = jobs_dir() / "idle.log"
    with contextlib.suppress(OSError):
        if path.stat().st_size > IDLE_SIZE:
            newest = path.read_bytes()[-(IDLE_SIZE // 2) :]
            atomic_write(path, newest[newest.find(b"\n") + 1 :])  # from its first whole line
    with contextlib.suppress(OSError), open(path, "a") as fh:
        fh.write(json.dumps(line) + "\n")
    return line


def idle_lines(since: float) -> list[Json]:
    """idle.log's lines from SINCE on, with the last one before it: the cause standing at SINCE. Each has
    its time (at, a float), cause (a str, "" for none) and free slots (an int); a line that is not such a
    record (not UTF-8, not JSON, a field of another type) is skipped."""
    out: list[Json] = []
    data = b""
    with contextlib.suppress(OSError):
        data = (jobs_dir() / "idle.log").read_bytes()
    for raw in data.splitlines():
        with contextlib.suppress(ValueError, KeyError, TypeError, ArithmeticError, RecursionError):
            line = json.loads(raw.decode())
            at, free, cause = float(line["at"]), int(line.get("free") or 0), line.get("cause") or ""
            if not isinstance(cause, str):
                continue
            if at < since:
                out = []
            out.append({**line, "at": at, "free": free, "cause": cause})
    return out


def idle_kept(since: float, now: float) -> dict[str, list[float]]:
    """From idle.log, by cause: the minutes and the light slot-minutes a drain kept idle beside queued
    light work between SINCE and NOW. A line stands until the next one, two IDLE_BEAT at most."""
    lines = idle_lines(since)
    out: dict[str, list[float]] = {}
    for line, after in zip(lines, [*lines[1:], {"at": now}]):
        if not line["cause"]:
            continue
        start = max(since, line["at"])
        minutes = (min(after["at"], line["at"] + 2 * IDLE_BEAT, now) - start) / 60
        if minutes > 0:
            kept = out.setdefault(line["cause"], [0.0, 0.0])
            kept[0] += minutes
            kept[1] += minutes * line["free"]
    return out


# Superseded jobs (docs/v3/superseded-cancel.md): the worker, the one process that starts queued jobs,
# cancels in its tick, before it starts any, a quest's queued job that nobody can use any more.

DEFERRED_CHECK = re.compile(r"\S+ deferred check \S+ at ")  # `land` and `verify --deferred` queue them


Line = tuple[str, str, str]  # an asker: its campaign's ident, its quest, its task ("" for the quest's own line)


def done_with(job: Json, asker: Line, at: float, cited: dict[Asker, set[str]]) -> str:
    """Why ASKER (a quest, or a task of it), whose latest ask for queued JOB was at AT, can no longer
    use it, or "" while it may, or when nothing tells: no quest, a quest no campaign here holds, or
    one not started. A landed quest is done with what it asked for before its landing; a live one
    with a job its current Evidence rows do not cite whose result cannot count at the head of the
    asker's own line (the task's while it lives, else the quest's): for a fails-without job cut from
    that line (`cut_from`), by evidence's rule (`mutant_moved`); else its code, on that line, short
    of main's code (`main_code`, a reference), not behind the head the line had at AT, and not
    carried to the head (`placed_at`). CITED caches each quest's cited jobs."""
    ident, pid, task = asker
    h = campaign_at(ident, None) if pid else None
    if h is None or pid not in h.quests:
        return ""
    p, spec = h.quests[pid], job["spec"]
    with contextlib.suppress(CampaignError, OSError, KeyError, ValueError):
        if p["status"] == "landed":
            final = [x.get("recorded") or x["at"] for x in p.get("landed", []) if x.get("final")]
            return "quest landed" if final and at < stamp_time(final[-1]) else ""
        if p["status"] not in ("active", "review", "blocked") or not spec.get("commit"):
            return ""
        if (ident, pid) not in cited:
            journals = (journal_text(h, name, branch) for name, branch, _, _ in branches(h, pid))
            cited[(ident, pid)] = {x for text in journals for x in JOB_ID.findall(section(text, "Evidence"))}
        if job["id"] in cited[(ident, pid)]:
            return ""
        line = {**spec, "quest": pid, "task": task}  # the job, as the asker's line judges it
        head = line_head(h, line)
        repo, commit = Path(spec["repo"]), spec["commit"]
        if not head or code_tree(repo, commit) == code_tree(repo, head):
            return ""  # a move of campaign files alone leaves its code where it was
        p = in_repo(h, p, repo)
        if spec.get("fails_without"):
            if not all(ancestor(repo, x, head) for x in cut_from(spec, head, p)):
                return ""  # cut from another line, which the head may yet merge
            moved = mutant_moved(line, head, p)
            return (
                f"the code its mutation reverts, or its test, changed by {head[:12]} ({', '.join(moved[:4])})"
                if moved
                else ""
            )
        if commit == head or not ancestor(repo, commit, head) or main_code(repo, commit, head, p):
            return ""
        then = ran_at(repo, own_line(repo, line, p, head), int(at))
        if then and then != commit and ancestor(repo, commit, then) and not placed(spec, then, p):
            return ""  # asked for behind the head on purpose: an A/B side, a bisect step, a reviewed commit
        return "" if placed(spec, head, p) else f"{journal_of(p, pid, task)[0]}'s head moved to {head[:12]}"
    return ""


def line_head(h: Campaign, line: Json) -> str:
    """The head of LINE (`mutant_head`) as other agents see it: its pushed head (origin's ref of the
    branch) when it has one, so a local, unpushed commit cancels no one's job; else its local head."""
    head = mutant_head(h, line)
    with contextlib.suppress(CampaignError, KeyError):
        repo = Path(line["repo"])
        pushed = f"refs/remotes/origin/{journal_of(h.quests[line['quest']], line['quest'], line.get('task', ''))[1]}"
        if head and has_ref(repo, pushed):
            return rev(repo, pushed)
    return head


def cut_from(spec: Json, head: str, quest: Json) -> list[str]:
    """The quest's code a fails-without job was cut from, as evidence judges it (`mutant_moved`): for a
    run at main's code, its refs' commits in its repository; for a run on HEAD's line, its commit; for
    a revert, its parent."""
    repo, commit = Path(spec["repo"]), spec["commit"]
    if main_code(repo, commit, head, quest):
        return [r["commit"] for r in spec.get("refs", {}).values() if same_repo(Path(r["repo"]), repo)]
    return [commit if ancestor(repo, commit, head) else f"{commit}^"]


def placed(spec: Json, commit: str, quest: Json) -> bool:
    """`placed_at` for a queued job; a code tree git cannot read raises, so the job is kept."""
    code_tree(Path(spec["repo"]), commit)
    return placed_at(spec, commit, merged=True, files=quest["files"])


def asked_by(job: Json) -> dict[Line, float] | None:
    """Every quest or task that asked for JOB, its own submitter first, with the time of its latest
    ask: its submission, else the latest a reuse handed it (`askers`); a quest it is tagged for at
    least its submission. None when that record cannot be read."""
    asks = askers(job)
    if asks is None:
        return None
    spec = job["spec"]
    first = float(spec.get("submitted") or 0)
    who = {(*own_quest(spec, None), spec.get("task") or ""): first}
    for t in job.get("tags", []):
        who.setdefault((t["campaign"], t["quest"], ""), first)
    return {**who, **asks}


def superseded(job: Json, cited: dict[Asker, set[str]], jobs: Collection[Json] = ()) -> str:
    """Why queued quest JOB is of no use to anyone, or "": every quest that asked for it (`asked_by`)
    is done with it (`done_with`). A job with no quest, a --long job, a deferred landing check and a
    job whose askers cannot be read never are. The reason names the newest of its quest's JOBS that
    replaces it (`replaces`), when one does and the quest has not landed."""
    spec = job["spec"]
    if job["state"].get("state") != "queued" or not spec.get("quest"):
        return ""
    if spec.get("long") or DEFERRED_CHECK.match(spec.get("what", "")):
        return ""
    who = asked_by(job)
    reasons = [done_with(job, a, at, cited) for a, at in (who or {}).items()]
    if not reasons or not all(reasons):
        return ""
    if reasons[0] == "quest landed":
        return reasons[0]
    mine = own_quest(spec, None)
    later = [
        n
        for n in jobs
        if own_quest(n["spec"], None) == mine
        and n["id"] != job["id"]
        and n["state"].get("state") in ("queued", "running", "done")
    ]
    with contextlib.suppress(CampaignError):
        by = [n for n in later if replaces(job, n)]
        if by:
            return f"superseded by {max(by, key=lambda n: float(n['spec'].get('submitted') or 0))['id']}"
    return reasons[0]


Seen = tuple[str, str, str, str]  # a part of `watched`: the line and the job's repository ("": no commit)


def watched(job: Json, quests: dict[Seen, str]) -> str:
    """What can turn a verdict on queued JOB, as one string: its askers with their latest asks and, for
    each, its quest's record (status, landings, files) and the head of the asker's line; "" when its
    askers cannot be read. QUESTS caches each part for the tick, keyed by all it reads (`mutant_head`
    reads the job's repository, "" for a job with no commit). An Evidence row is not watched: a kept
    job stays kept until one of these moves."""
    who = asked_by(job)
    if who is None:
        return ""
    parts = [json.dumps([[*a, at] for a, at in who.items()])]
    for ident, pid, task in who:
        k = (ident, pid, task, str(job["spec"].get("repo") or ""))
        if k not in quests:
            h = campaign_at(ident, None) if pid else None
            p = h.quests.get(pid) if h is not None else None
            line = {**job["spec"], "quest": pid, "task": task}
            seen = [ident, pid] if h is None or p is None else [ident, pid, line_head(h, line), p]
            quests[k] = json.dumps(seen, sort_keys=True, default=str)
        parts.append(quests[k])
    return "\n".join(parts)


def requeue(job: Json, note: str) -> None:
    """Returns JOB, claimed from the queue and just cancelled, to the queued state it had."""
    write_json(job["dir"] / "state.json", {**job["state"], "note": note})
    _jobs.pop(job["id"], None)
    with contextlib.suppress(FileNotFoundError):
        (job["dir"] / "heartbeat").unlink()
    shutil.rmtree(job["dir"] / "claim", ignore_errors=True)


def waiters(jid: str) -> list[str]:
    """The pending jobs that run after JID, as the store lists them now."""
    return [
        w["id"] for w in all_jobs() if jid in w["spec"].get("after", []) and w["state"].get("state") not in TERMINAL
    ]


def cancel_superseded(jobs: list[Json], verdicts: dict[str, tuple[str, str]]) -> int:
    """Cancels each of JOBS that is `superseded`, its reason its note, and returns how many. VERDICTS
    keeps each queued job's verdict with what it watched (`watched`), so a job is judged again only
    once that moved. A job a kept pending job runs after is kept. A cancel reads the job's askers,
    judges it afresh (Evidence read now), claims it as a skip does and finishes it at once; then reads
    its askers again, and one recorded since returns it to the queue: a submit handed it records its
    asker, then reads the state (`reuse.handed`), so one of the two sees the other. So does a pending
    job queued after it since JOBS was listed (`waiters`): the next tick judges that job first."""
    quests: dict[Seen, str] = {}
    cited: dict[Asker, set[str]] = {}
    queued = {j["id"]: j for j in jobs if j["state"].get("state") == "queued" and j["spec"].get("quest")}
    for jid in verdicts.keys() - queued.keys():
        del verdicts[jid]
    found: set[str] = set()
    for jid, j in queued.items():
        key = watched(j, quests)
        if not (key and jid in verdicts and verdicts[jid][0] == key):
            verdicts[jid] = (key, superseded(j, cited, jobs))
        if verdicts[jid][1]:
            found.add(jid)
    kept = bool(found)
    while kept:  # a job a kept pending job waits on is kept, and so on
        kept = False
        for w in jobs:
            if w["state"].get("state") not in TERMINAL and w["id"] not in found:
                for x in found & set(w["spec"].get("after", [])):
                    found.discard(x)
                    kept = True
    cancelled = 0
    fresh: dict[Asker, set[str]] = {}
    waited: set[str] = set()  # what a job kept below waits on
    # a waiter, submitted after what it waits on, comes first: a keep below keeps that too
    for jid in sorted(found, key=lambda x: float(queued[x]["spec"].get("submitted") or 0), reverse=True):
        j = load_job(queued[jid]["dir"])  # as it is now: a requeue restores this state
        who = askers(j)
        why = "" if jid in waited else superseded(j, fresh, jobs)
        if not why and jid not in waited:
            verdicts[jid] = (verdicts[jid][0], "")  # an Evidence row or an asker since keeps it
        if not why or who is None or not claim(j):
            waited.update(j["spec"].get("after", []))
            continue
        finish(load_job(j["dir"]), -1, "cancelled", note=why)
        late = waiters(jid)
        if askers(j) != who or late:  # a submit was handed it, or queued a job after it, since JOBS
            since = f"{late[0]}, queued since, runs after it" if late else "asked for as it was cancelled"
            requeue(j, f"kept at {stamp()}: {since} ({why})")
            waited.update(j["spec"].get("after", []))
            continue
        cancelled += 1
        print(f"{stamp()} superseded {jid} ({j['spec'].get('what', '')[:60]}): cancelled, {why}", flush=True)
    return cancelled


TICK_CAP = float(os.environ.get("CAMPAIGN_TICK_CAP_SECONDS", "900"))  # a tick this long is wedged: no beat


class WorkerPulse:
    """The worker's heartbeat, apart from its tick: a thread touches HOME's heartbeat once it is half
    STALE old while HOME names ME and the current tick began, or last made `progress`, under TICK_CAP
    ago. A starter then finds a live worker stale only once its process stops (killed, stopped) or its
    tick wedges."""

    def __init__(self, home: Path, me: str) -> None:
        self.home, self.me = home, me
        self.began = time.monotonic()
        self.done = threading.Event()
        self.thread = threading.Thread(target=self.beat, daemon=True)

    def progress(self) -> None:
        """A long step of the tick (a prune's deletion) moved on: the tick is at work, not wedged."""
        self.began = time.monotonic()

    def beat(self) -> None:
        capped = 0.0
        while not self.done.wait(STALE / 10):
            ran = time.monotonic() - self.began
            if ran >= TICK_CAP:
                if capped != self.began:
                    capped = self.began
                    worker_log(f"worker {self.me} stops beating: its tick has run {ran:.0f}s, past {TICK_CAP:.0f}s")
                continue
            with contextlib.suppress(OSError):
                if (self.home / "pid").read_text() != self.me:
                    return  # another worker took the home: its own beat keeps it
                if time.time() - (mtime(self.home / "heartbeat") or 0.0) >= STALE / 2:
                    (self.home / "heartbeat").touch()


class TickLaps:
    """How long each step of one tick took, to name the slowest of a tick past STALE."""

    def __init__(self) -> None:
        self.start = self.last = time.monotonic()
        self.took: dict[str, float] = {}

    def lap(self, step: str) -> None:
        now = time.monotonic()
        self.took[step] = self.took.get(step, 0.0) + now - self.last
        self.last = now

    def long_tick(self) -> str:
        """The worker.log line for a tick that ran STALE or longer; "" for a shorter one."""
        total = time.monotonic() - self.start
        if total < STALE or not self.took:
            return ""
        step = max(self.took, key=lambda k: self.took[k])
        return f"tick took {total:.0f}s, past the {STALE:.0f}s bound: slowest step {step} {self.took[step]:.0f}s"


@contextlib.contextmanager
def start_lock() -> Iterator[None]:
    """Starters check, clear and take the home one at a time, and a worker removes its own under the
    same lock: a clear moves only the stale home it read. Never held while a worker runs."""
    with open(jobs_dir() / ".worker.lock", "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        yield


def cmd_worker(a: argparse.Namespace) -> int:
    jd = jobs_dir()
    home = jd / ".worker"
    me = str(os.getpid())
    if a.restart:
        held = worker_state()
        pid = held["pid"]
        if held["why"]:
            print(f"no worker is running ({held['why']}); the next submit or wait starts one on the current code")
            return 0
        os.kill(pid, signal.SIGHUP)
        print(f"worker {pid}: restarts on the current code after its tick; running jobs keep running")
        return 0
    asked: list[str] = []  # "restart" or "stop", acted on between ticks, never mid-claim
    signal.signal(signal.SIGHUP, lambda *_: asked.append("restart"))

    def stop(signum: int, _: object) -> None:
        asked.append("stop")
        worker_log(f"worker {me} stops after its tick: {signal.Signals(signum).name}")

    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, stop)

    def take() -> bool:
        """Puts a home holding our pid and a fresh heartbeat in place at once: no starter sees it half
        made. False while another worker's home (never empty) is there; OSError when none can be made."""
        new = jd / f".worker.new.{me}"
        shutil.rmtree(new, ignore_errors=True)  # a dead worker's of the same pid
        new.mkdir()
        (new / "pid").write_text(me)
        (new / "heartbeat").touch()
        try:
            new.rename(home)
            return True
        except OSError:
            shutil.rmtree(new, ignore_errors=True)
            return False

    try:
        with start_lock():
            try:
                ours = (home / "pid").read_text() == me  # re-executed by a restart: the home is already ours
            except FileNotFoundError:
                ours = False
            if not ours and not take():
                held = worker_state()
                if not held["why"]:
                    worker_log(
                        f"worker {me} declines: worker {held['pid']} holds the home (heartbeat {held['age']:.0f}s)"
                    )
                    return 0
                stale = jd / f".worker.stale.{me}"
                home.rename(stale)
                worker_log(f"worker {me} clears a stale home: {held['why']}")
                shutil.rmtree(stale, ignore_errors=True)
                if not take():
                    worker_log(f"worker {me} declines: another worker took the home first")
                    return 0
    except OSError as e:
        worker_log(f"worker {me} declines: no home of its own can be put in place: {e}")
        return 1
    worker_log(f"worker {me} {'restarts on the current code' if ours else 'starts'}")
    tick = float(os.environ.get("CAMPAIGN_WORKER_TICK", "2"))
    # its runners: a restart's execv keeps the old image's children, recorded or not; each job's CPU
    # samples and its charge
    runners: set[int] = children() if ours else set()
    seen: dict[str, list[tuple[float, float]]] = {}
    use: dict[str, Json] = {}
    with contextlib.suppress(OSError, ValueError, AttributeError):
        use = dict(json.loads((home / "cpu.json").read_text()).get("jobs", {}))
    sampled = 0.0
    verdicts: dict[str, tuple[str, str]] = {}  # each queued job's superseded verdict (`cancel_superseded`)
    idle: Json = {}  # idle.log's last line (`note_idle`)
    pulse = WorkerPulse(home, me)
    try:
        (home / "started").write_text(f"{time.time()}\n")  # when this code began scheduling
        pulse.thread.start()

        def tick_ended(laps: TickLaps) -> None:
            if line := laps.long_tick():
                worker_log(f"worker {me} {line}")

        while True:
            pulse.began = time.monotonic()
            laps = TickLaps()
            try:
                if (owner := (home / "pid").read_text()) != me:
                    worker_log(f"worker {me} stops: worker {owner} took the home")  # one worker at a time
                    return 0
            except FileNotFoundError:
                worker_log(f"worker {me} stops: its home is gone")
                return 0
            (home / "heartbeat").touch()  # as each tick begins: tests' `worker_ticked` reads it
            reap_runners(runners)
            reap()
            laps.lap("reap")
            watch_calls()
            laps.lap("watch_calls")
            jobs = all_jobs()
            laps.lap("all_jobs")
            if cancel_superseded(jobs, verdicts):
                jobs = all_jobs()
            laps.lap("cancel_superseded")
            from .todo import lead_todo  # noqa: PLC0415  # todo reads this module's slots: a cycle at import

            mailing = lead_todo(jobs, time.time())  # the leads' to-do, as mail, while one lives
            laps.lap("lead_todo")
            if daily_prune(pulse.progress):  # on its own clock, whatever the queue holds
                laps.lap("daily_prune")
                tick_ended(laps)
                continue  # whatever arrived or ended while it pruned
            if not mailing and not any(j["state"].get("state") in ("queued", "running") for j in jobs):
                worker_log(f"worker {me} stops: no job queued or running")
                return 0
            if time.time() - sampled >= CPU_SAMPLE:
                since, sampled = sampled, time.time()
                running = {j["id"] for j in jobs if j["state"].get("state") == "running"}
                measured = meter(jobs, seen, sampled)
                use = {k: v for k, v in use.items() if k in running} | measured
                atomic_write(home / "cpu.json", json.dumps({"share": slot_cores(), "jobs": use}) + "\n")
                for jid, u in measured.items():  # what queue health counts after the job ends
                    if u["slots"] > 1 and since:
                        add_charge(jd / jid, (u["slots"] - 1) * (sampled - since))
                laps.lap("meter")
            turn = window_info()
            charges = {k: int(v["slots"]) for k, v in use.items()}
            why: Json = {}
            start, skip, window = plan(jobs, time.time(), turn, charges, light_holds, why=why)
            idle = note_idle(idle_cause(why, quiet_wait), idle, time.time())
            if window != turn:
                if window:
                    atomic_write(jobs_dir() / ".window", json.dumps(window) + "\n")
                else:
                    (jobs_dir() / ".window").unlink(missing_ok=True)
            laps.lap("plan")
            for j in skip:
                if claim(j):
                    finish(load_job(j["dir"]), -1, "skipped", "a job it runs after did not succeed")
            for j in start:
                if j["state"].get("state") == "running":
                    admit(j)  # built: its runner takes its hold
                elif slot_claim(j):
                    runners.add(spawn(["_run", str(j["dir"])], j["dir"] / "runner.log").pid)
            laps.lap("start")
            tick_ended(laps)
            if "stop" in asked:
                worker_log(f"worker {me} stops: asked to")
                return 0
            if asked:  # a restart keeps the pid and the home: no starter sees the worker gone
                sys.stdout.flush()
                os.execv(sys.executable, [sys.executable, str(ENTRY), "worker"])
            time.sleep(tick)
    except BaseException as e:
        if not isinstance(e, SystemExit):  # a crash, a die() or a KeyboardInterrupt: worker.log names it
            worker_log(f"worker {me} stops: {type(e).__name__}: {e}")
        raise
    finally:
        pulse.done.set()
        if pulse.thread.is_alive():
            pulse.thread.join()  # no beat lands in the home it removes
        with contextlib.suppress(OSError, ValueError), start_lock():
            if int((home / "pid").read_text()) == os.getpid():
                shutil.rmtree(home, ignore_errors=True)
