#!/usr/bin/env python3
"""A simulated host for the worker's plan: a queue run tick by tick through a campaign_tool module's
plan, each claimed job taking its hold as quiet grants it (light holds up to the slots, none beside a
running or waiting exclusive hold unless the light request waited QUIET_STARVE_MIN; an exclusive hold
once no light hold runs and no starving light request waits; one heavy hold at a time).

  python3 queue_sim.py BEFORE AFTER              # today's queue shape through two revisions, as a table
  python3 queue_sim.py --incident BEFORE AFTER   # 2026-11-30's queue: when xapiand's drain was admitted
  python3 queue_sim.py --drains BEFORE AFTER     # 2026-12-07's shape: eight built drains, one turn

BEFORE and AFTER are scripts/campaign_tool (the package) or an older revision's campaign_tool.py.

A job's "started" is its claim, as the runner records it; the hold may come later.
"""

from __future__ import annotations

import json
import os
import random
import statistics
import sys
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest import mock

from harness import tool_module

STARVE = 600.0  # quiet's QUIET_STARVE_MIN, in seconds
HEAVY = ("strict", "exclusive")
BASE = 1_800_000_000.0


def load(path: Path) -> ModuleType:
    """The campaign tool at PATH (its package, or an older revision's campaign_tool.py), on a 16-CPU host
    (8 light slots, 4 beside a heavy job)."""
    sys.path.insert(0, str(path.parent))  # it imports report and style from its own scripts folder
    return tool_module(path)


def todays_queue(seed: int = 1119, gap: float = 10.0) -> list[dict[str, Any]]:
    """The queue of 2026-11-19 17h: 34 exclusive jobs (10 minutes declared, two in three with a build)
    and 43 light ones (10-45 minutes declared, priority 1) of three campaigns, submitted GAP seconds
    apart; each runs 40-100% of what it declares."""
    rng = random.Random(seed)
    queue: list[dict[str, Any]] = []
    for n in range(34 + 43):
        exclusive = n % 9 < 4 and sum(q["level"] == "exclusive" for q in queue) < 34
        level = "exclusive" if exclusive else "light"
        minutes = 10 if exclusive else rng.choice((10, 12, 20, 25, 30, 30, 30, 30, 40, 45))
        q: dict[str, Any] = {
            "id": n,
            "level": level,
            "minutes": minutes,
            "priority": 0 if exclusive else 1,
            "campaign": n % 3,
            "submitted": gap * n,
            "after": [],
            "took": 60 * minutes * rng.uniform(0.4, 1.0),
        }
        if exclusive and rng.random() < 2 / 3:
            q["build"] = 60 * rng.uniform(2, 10)
        queue.append(q)
    return queue


def job(q: dict[str, Any]) -> dict[str, Any]:
    spec = {
        "level": q["level"],
        "minutes": q["minutes"],
        "priority": q["priority"],
        "submitted": BASE + q["submitted"],
        "after": [f"{x:06d}" for x in q["after"]],
        "cmd": f"job {q['id']}",
        "cwd": "",
        "campaign": str(q["campaign"]),
        "repo": "",
    }
    if "build" in q:
        spec["build"] = f"build {q['id']}"
    if q.get("slot"):  # a build slot: one job at a time in it
        spec.update(commit="c0ffee", slot=q["slot"])
    if q.get("cpus"):
        spec["cpus"] = q["cpus"]
    return {"id": f"{q['id']:06d}", "spec": spec, "state": {"state": "queued"}}


def history(queue: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A run a day before of each command (and build) in QUEUE, as long as it takes here, or as the entry's
    "knows" ("knows_build") says the host expected it (None: no run before). A "none" job takes no hold,
    so it is never a drain nor waited work."""
    seen: list[dict[str, Any]] = []
    for q in queue:
        runs = [(f"job {q['id']}", q.get("knows", q["took"]))]
        if "build" in q:
            runs.append((f"build {q['id']}", q.get("knows_build", q["build"])))
        for cmd, took in ((cmd, took) for cmd, took in runs if took is not None):
            spec: dict[str, Any] = {"level": "none", "minutes": q["minutes"], "priority": 0, "after": []}
            spec.update(submitted=BASE - 86400)
            spec.update(cmd=cmd, cwd="", campaign=str(q["campaign"]), repo="")
            st = {"state": "done", "claimed": BASE - 86400, "started": BASE - 86400, "ended": BASE - 86400 + took}
            seen.append({"id": f"h{len(seen):05d}", "spec": spec, "state": st})
    return seen


def simulate(
    module: ModuleType, queue: list[dict[str, Any]], tick: float = 30.0, known: bool = False
) -> dict[str, Any]:
    """QUEUE through MODULE's plan: the jobs at the end, the holds ((id, level, granted, ended)) and the
    claims ((id, level, at)), with the measures `metrics` reads. KNOWN: the plan knows how long each
    command takes (`history`)."""
    slots = 8
    env = {k: v for k, v in os.environ.items() if not k.startswith("CAMPAIGN_")}
    with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(os, "cpu_count", lambda: 16):
        pending = sorted(queue, key=lambda q: float(q["submitted"]))
        took = {f"{q['id']:06d}": float(q["took"]) for q in queue}
        built = {f"{q['id']:06d}": float(q["build"]) for q in queue if "build" in q}
        jobs: dict[str, dict[str, Any]] = {}
        seen = history(queue) if known else []
        asks: dict[str, tuple[str, float]] = {}  # hold requests waiting: (level, since)
        holds: dict[str, tuple[str, float]] = {}  # live holds: (level, granted)
        log: list[tuple[str, str, float, float]] = []
        claims: list[tuple[str, str, float]] = []
        idle = 0.0  # light slot-seconds free while no exclusive hold ran and runnable light work was queued
        turn: dict[str, Any] = {}
        t = 0.0
        while pending or asks or holds or any(j["state"]["state"] in ("queued", "running") for j in jobs.values()):
            now = BASE + t
            while pending and pending[0]["submitted"] <= t:
                q = pending.pop(0)
                jobs[f"{q['id']:06d}"] = job(q)
            for key, (level, granted) in list(holds.items()):  # holds end
                jid, _, phase = key.partition(":")
                length = built[jid] if phase else took[jid]
                if granted + length > now:
                    continue
                del holds[key]
                log.append((key, level, granted, granted + length))
                st = jobs[jid]["state"]
                if phase:
                    st.update(phase="built", build={**st["build"], "ended": granted + length})
                else:
                    jobs[jid]["state"] = {**st, "state": "done", "ended": granted + length}
            for key, (level, since) in sorted(asks.items(), key=lambda kv: kv[1][1]):  # quiet grants holds
                live = [lv for lv, _ in holds.values()]
                waiting_x = any(lv == "exclusive" for k, (lv, _) in asks.items() if k != key)
                starving = any(lv == "light" and now - s >= STARVE for k, (lv, s) in asks.items() if k != key)
                if level == "none":  # it takes no hold
                    ok = True
                elif level == "light":
                    ok = live.count("light") < slots and "exclusive" not in live
                    ok = ok and (not waiting_x or now - since >= STARVE)
                else:  # strict runs beside light holds (its own cores, or shared on macOS); exclusive alone
                    earlier = any(lv in HEAVY and s < since for k, (lv, s) in asks.items() if k != key)
                    ok = not earlier and not starving and not any(lv in HEAVY for lv in live)
                    ok = ok and (level != "exclusive" or "light" not in live)
                if ok:
                    del asks[key]
                    holds[key] = (level, now)
            live = [lv for lv, _ in holds.values()]
            if "exclusive" not in live:
                done = {k for k, j in jobs.items() if j["state"]["state"] == "done"}
                ready = sum(
                    j["spec"]["level"] == "light"
                    and j["state"]["state"] == "queued"
                    and set(j["spec"]["after"]) <= done
                    for j in jobs.values()
                )
                idle += tick * min(ready, slots - live.count("light"))
            start, skip, turn = module.plan([*seen, *jobs.values()], now, turn)
            for j in skip:
                jobs[j["id"]]["state"] = {"state": "skipped", "ended": now}
            for n, j in enumerate(start):  # claims within a tick keep their order
                st = {**j["state"], "state": "running"}
                at = now + n / 1000
                if j["state"]["state"] == "running":  # built: admitted to its hold
                    st.update(admitted=at, started=at)
                    asks[j["id"]] = (j["spec"]["level"], at)
                elif st.get("phase") == "build":
                    st.update(claimed=at, build={"started": at})
                    asks[f"{j['id']}:build"] = ("light", at)
                elif st.get("phase") == "built":  # claimed: it waits for its admission
                    st.update(claimed=at)
                else:
                    st.update(claimed=at, started=at)
                    asks[j["id"]] = (j["spec"]["level"], at)
                claims.append((j["id"], "light" if st.get("phase") == "build" else j["spec"]["level"], at))
                jobs[j["id"]] = {**j, "state": st}
            t += tick
        return {
            "jobs": list(jobs.values()),
            "holds": log,
            "claims": claims,
            "end": BASE + t,
            "slots": slots,
            "idle": idle,
        }


def metrics(run: dict[str, Any]) -> dict[str, float]:
    """Light slot use (light holds, builds' too, over the slots and the whole run), minutes a drain held
    the host (an exclusive job's claim to its end, as `campaign status` counts them), heavy hold
    minutes, drains (exclusive holds that light work came before), light slot-minutes left idle beside
    runnable light work while no exclusive hold ran, the hours to empty, and light jobs' wait p50
    (submit to hold, in minutes)."""
    holds, end = run["holds"], run["end"]
    first = min(float(j["spec"]["submitted"]) for j in run["jobs"])
    light = sum(b - a for _, lv, a, b in holds if lv == "light")
    spans = sorted(
        (float(j["state"]["started"]), float(j["state"]["ended"]))
        for j in run["jobs"]
        if j["spec"]["level"] == "exclusive" and j["state"].get("ended")
    )
    drained, reach = 0.0, first
    for a, b in spans:  # the union of the drains' spans
        drained += max(0.0, b - max(a, reach))
        reach = max(reach, b)
    exclusive = sorted((a, b) for _, lv, a, b in holds if lv == "exclusive")
    lights = sorted(a for _, lv, a, _ in holds if lv == "light")
    drains = sum(i == 0 or any(exclusive[i - 1][1] <= c < a for c in lights) for i, (a, _) in enumerate(exclusive))
    submitted = {j["id"]: float(j["spec"]["submitted"]) for j in run["jobs"]}
    waits = [a - submitted[key] for key, lv, a, _ in holds if lv == "light" and ":" not in key]
    return {
        "light_use": light / (run["slots"] * (end - first)),
        "drained": drained / 60,
        "heavy": sum(b - a for _, lv, a, b in holds if lv in HEAVY) / 60,
        "drains": float(drains),
        "idle": run["idle"] / 60,
        "hours": (end - first) / 3600,
        "light_wait": statistics.median(waits) / 60 if waits else 0.0,
    }


# 2026-11-30 08:15-10:45 from the host's job records (261130-*): each job that held the machine, as
# (record id, campaign d(etent) or x(apiand), level, priority, minutes, submitted in seconds from 08:15,
# seconds its command ran, seconds its build ran, build slot, cpus, and the seconds the plan expected
# its command and its build to take at 08:15 from the host's earlier runs, None for a first run).
# Left out: cancelled drains, jobs that never started, jobs that started after about 10:45 (a none job
# holding d2 from 10:40, 0fd979, 2ea935, and the strict 27fbc4 and 724179 queued since 09:20),
# dependencies (ed2478's) and end states. A light job's build is folded into its run; 562a80, 50a3ef
# and f7694b, still running when this was taken, have 300 s (they ran 718, 282 and 316). None of these
# touch the replay before 10:30.
INCIDENT = (
    ("082027-ed2478", "x", "e", 0, 10, 328, 456, None, "x0", 0, 131, None),
    ("082035-e00abc", "d", "e", 0, 10, 335, 705, 348, "", 0, None, 107),
    ("082037-55c841", "d", "e", 0, 10, 337, 228, 441, "", 0, None, 107),
    ("082430-3292ee", "d", "l", 1, 30, 570, 6, None, "d0", 0, 10, None),
    ("082431-54c3a6", "d", "l", 1, 30, 572, 7, None, "d0", 0, None, None),
    ("082713-da65e5", "d", "l", 1, 30, 733, 245, None, "d1", 0, None, None),
    ("082910-580d15", "d", "e", 0, 10, 851, 228, 164, "d2", 0, None, None),
    ("082925-9f712c", "d", "l", 1, 30, 865, 928, None, "d2", 4, None, None),
    ("082942-363c80", "d", "s", 0, 10, 882, 29, 67, "d0", 0, 23, 71),
    ("082945-07ccb5", "d", "s", 0, 10, 886, 240, 125, "d0", 0, 31, 58),
    ("082946-a2fae0", "d", "l", 1, 30, 886, 73, None, "d0", 0, 21, None),
    ("082946-0114ef", "d", "l", 1, 30, 887, 72, None, "d0", 0, 56, None),
    ("082947-a0614e", "d", "l", 1, 30, 887, 87, None, "d0", 0, 81, None),
    ("082948-03f224", "d", "s", 0, 10, 888, 600, 291, "d0", 0, 188, 189),
    ("082948-adffe9", "d", "l", 1, 5, 889, 54, None, "d0", 0, 2, None),
    ("083013-7f1891", "d", "e", 0, 10, 914, 143, 585, "d0", 0, 309, 332),
    ("083014-0689c5", "d", "e", 0, 10, 914, 169, 85, "d0", 0, 87, 332),
    ("083014-2adb70", "d", "e", 0, 10, 915, 374, 113, "d0", 0, 261, 332),
    ("083015-562a80", "d", "e", 0, 10, 916, 300, 353, "d0", 0, 154, 332),
    ("083016-e0ca08", "d", "s", 0, 10, 916, 265, 177, "d0", 0, 209, 201),
    ("083016-68752d", "d", "s", 0, 10, 917, 23, 47, "d0", 0, 23, 71),
    ("083017-851f2e", "d", "s", 0, 10, 917, 75, 140, "d0", 0, 52, 96),
    ("083136-aee306", "d", "l", 0, 30, 996, 1041, None, "", 0, None, None),
    ("083235-1ce080", "x", "e", 0, 10, 1056, 98, 327, "x0", 0, None, 288),
    ("083257-794f7f", "d", "l", 1, 30, 1077, 326, None, "d1", 0, None, None),
    ("083702-8b9256", "d", "l", 1, 30, 1322, 520, None, "d2", 0, None, None),
    ("083705-da65b6", "d", "l", 1, 30, 1326, 140, None, "d2", 0, None, None),
    ("084038-345aa0", "x", "l", 1, 30, 1539, 692, None, "x0", 0, None, None),
    ("084459-e36961", "d", "l", 1, 20, 1800, 441, None, "d3", 0, None, None),
    ("084503-27aef7", "d", "l", 1, 20, 1803, 253, None, "d3", 0, None, None),
    ("084506-8a67ef", "d", "l", 1, 20, 1807, 44, None, "d3", 0, None, None),
    ("084509-f17734", "d", "l", 1, 20, 1810, 43, None, "d3", 0, None, None),
    ("084512-0e7b3c", "d", "l", 1, 20, 1812, 76, None, "d3", 0, None, None),
    ("084516-4f825b", "d", "l", 2, 30, 1817, 1338, None, "d3", 0, 949, None),
    ("084547-cec1d2", "d", "l", 1, 30, 1848, 98, None, "d3", 0, None, None),
    ("084550-12512e", "d", "l", 1, 30, 1850, 962, None, "d3", 0, None, None),
    ("084553-f904df", "d", "l", 1, 30, 1853, 960, None, "d3", 0, None, None),
    ("084556-823e4c", "d", "l", 1, 30, 1856, 588, None, "d3", 0, None, None),
    ("090034-4531ef", "x", "l", 1, 40, 2735, 353, None, "x1", 0, 216, None),
    ("090035-cac12a", "x", "l", 1, 30, 2735, 654, None, "x1", 0, 277, None),
    ("090540-263d6e", "x", "l", 1, 60, 3040, 485, None, "x2", 0, None, None),
    ("092011-da5270", "d", "l", 1, 20, 3912, 30, None, "d4", 0, None, None),
    ("092013-7d8c6c", "d", "l", 1, 20, 3913, 232, None, "", 0, None, None),
    ("092014-b3059c", "d", "l", 1, 30, 3915, 401, None, "d4", 0, None, None),
    ("092016-fa0ad9", "d", "l", 1, 30, 3917, 279, None, "d4", 0, None, None),
    ("092018-55a72d", "d", "l", 1, 30, 3918, 228, None, "d4", 0, None, None),
    ("092020-e24c85", "d", "l", 1, 30, 3920, 201, None, "d4", 0, None, None),
    ("092021-b483b4", "d", "l", 1, 30, 3922, 117, None, "d4", 0, None, None),
    ("092023-65f15e", "d", "l", 1, 30, 3923, 9, None, "d4", 0, None, None),
    ("092025-323153", "d", "l", 1, 30, 3925, 97, None, "d4", 0, None, None),
    ("092026-c6d7dc", "d", "l", 1, 30, 3927, 57, None, "d4", 0, None, None),
    ("092028-ef8835", "d", "l", 1, 30, 3928, 163, None, "d4", 0, None, None),
    ("092030-496412", "d", "l", 1, 30, 3930, 237, None, "d4", 0, None, None),
    ("092031-fb6010", "d", "l", 1, 30, 3932, 171, None, "d4", 0, None, None),
    ("092033-2dd9a3", "d", "l", 1, 30, 3934, 164, None, "d4", 0, None, None),
    ("092035-f0a5cc", "d", "l", 1, 30, 3935, 318, None, "d4", 0, None, None),
    ("093515-8eeee4", "x", "l", 1, 60, 4815, 195, None, "x3", 0, None, None),
    ("093517-9b021e", "x", "l", 1, 60, 4817, 175, None, "x3", 0, None, None),
    ("093518-ec9c52", "x", "l", 1, 60, 4819, 159, None, "x3", 0, None, None),
    ("093535-a5899f", "x", "l", 1, 60, 4836, 137, None, "x3", 0, None, None),
    ("093538-068009", "x", "l", 1, 60, 4838, 158, None, "x3", 0, None, None),
    ("093637-35a056", "x", "l", 2, 40, 4897, 869, None, "x3", 0, None, None),
    ("094043-4fe64d", "x", "l", 1, 30, 5143, 48, None, "x4", 0, None, None),
    ("094104-6d4fd5", "x", "l", 1, 30, 5165, 123, None, "x5", 0, None, None),
    ("094109-029984", "x", "l", 1, 30, 5169, 74, None, "x5", 0, None, None),
    ("094112-157d2a", "x", "l", 1, 30, 5173, 67, None, "x5", 0, None, None),
    ("094121-f2fa49", "x", "l", 2, 90, 5181, 714, None, "x5", 0, None, None),
    ("094132-f096d5", "x", "l", 1, 30, 5193, 315, None, "x4", 0, None, None),
    ("094135-176732", "x", "l", 1, 30, 5196, 241, None, "x4", 0, None, None),
    ("094138-4d6a22", "x", "l", 1, 30, 5199, 99, None, "x4", 0, None, None),
    ("094142-adbb7d", "x", "l", 1, 30, 5202, 84, None, "x4", 0, None, None),
    ("094145-ec1b13", "x", "l", 1, 30, 5205, 86, None, "x4", 0, None, None),
    ("094148-2d731f", "x", "l", 1, 30, 5208, 73, None, "x4", 0, None, None),
    ("094151-0d89ed", "x", "l", 1, 30, 5211, 76, None, "x4", 0, None, None),
    ("094154-bd4be0", "x", "l", 1, 30, 5215, 153, None, "x4", 0, None, None),
    ("094158-e10d3c", "x", "l", 1, 30, 5218, 160, None, "x4", 0, None, None),
    ("094201-bdc519", "x", "l", 1, 30, 5221, 200, None, "x4", 0, None, None),
    ("101406-48c0d8", "x", "l", 1, 40, 7146, 136, None, "x3", 0, None, None),
    ("101947-66fca4", "x", "l", 1, 40, 7488, 166, None, "x3", 0, None, None),
    ("102425-4244bc", "x", "l", 1, 60, 7766, 80, None, "x3", 0, None, None),
    ("102909-209fe0", "x", "l", 1, 25, 8050, 641, None, "x6", 0, None, None),
    ("103242-50a3ef", "d", "e", 0, 10, 8263, 300, 9, "d2", 0, 142, 128),
    ("103503-4a2a16", "d", "l", 1, 20, 8403, 1201, None, "d5", 4, None, None),
    ("103510-32f73f", "d", "l", 2, 30, 8411, 1254, None, "d3", 0, 949, None),
    ("103622-f7694b", "d", "e", 0, 10, 8483, 300, 1307, "d6", 0, None, None),
)
WORKER_TICK = 2.0  # the worker's tick (CAMPAIGN_WORKER_TICK): the incident replays at it
XAPIAND_DRAIN = "083235-1ce080"  # due 08:52, built 08:57, admitted 10:40 behind detent's seven drains


def incident_queue() -> list[dict[str, Any]]:
    """The queue of 2026-11-30 08:15 (INCIDENT): ids in submit order, XAPIAND_DRAIN's under its record id."""
    queue: list[dict[str, Any]] = []
    levels = {"l": "light", "s": "strict", "e": "exclusive"}
    for n, row in enumerate(INCIDENT):
        rid, c, lv, priority, minutes, submitted, took, build, slot, cpus, knows, knows_build = row
        q: dict[str, Any] = {"id": n, "record": rid, "level": levels[lv], "priority": priority, "minutes": minutes}
        q.update(campaign={"d": "detent", "x": "xapiand"}[c], submitted=float(submitted), after=[], took=float(took))
        q.update(slot=slot, cpus=cpus, knows=knows, **({"build": float(build)} if build is not None else {}))
        if build is not None:
            q["knows_build"] = knows_build
        queue.append(q)
    return queue


def admitted(run: dict[str, Any], queue: list[dict[str, Any]], record: str) -> float:
    """When the job of RECORD took its hold in RUN, in seconds from the queue's start (BASE)."""
    jid = next(f"{q['id']:06d}" for q in queue if q.get("record") == record)
    return next(a for key, _, a, _ in run["holds"] if key == jid) - BASE


def recorded_queue(staged: bool = True) -> list[dict[str, Any]]:
    """The host's queue of 12 h to 2026-11-18 07:38 (tests/fixtures/queue-12h.json): 719 jobs, 67 strict
    and 14 exclusive, each with its recorded length. Unless STAGED, a heavy job builds inside its hold."""
    queue: list[dict[str, Any]] = json.loads((Path(__file__).parent / "fixtures" / "queue-12h.json").read_text())[
        "jobs"
    ]
    if staged:
        return queue
    return [{**q, "took": q["took"] + q["build"]} if "build" in q else q for q in queue]


def incident(paths: list[str]) -> int:
    """Each revision's drains on 2026-11-30's queue: when each took its hold, and xapiand's past its due."""
    queue = incident_queue()
    rows = {f"{q['id']:06d}": q for q in queue}
    clock = 8 * 3600 + 15 * 60  # BASE stands for 08:15
    for name, path in zip(("before", "after"), paths):
        run = simulate(load(Path(path)), queue, tick=WORKER_TICK, known=True)
        print(f"{name} ({path}):")
        for key, level, granted, ended in sorted(run["holds"], key=lambda h: h[2]):
            if level == "exclusive":
                q = rows[key]
                at, to = (int(clock + t - BASE) // 60 for t in (granted, ended))
                print(
                    f"  {q['record']} {q['campaign']:8} hold {at // 60:02d}:{at % 60:02d}-{to // 60:02d}:{to % 60:02d}"
                )
        due = next(q["submitted"] for q in queue if q["record"] == XAPIAND_DRAIN) + 1200
        past = admitted(run, queue, XAPIAND_DRAIN) - due
        print(f"  xapiand's {XAPIAND_DRAIN}: admitted {past / 60:.0f} minutes past its due (08:52:35)", flush=True)
    return 0


def built_drains() -> list[dict[str, Any]]:
    """2026-12-07's shape: eight drains (exclusive, 240 s, a 60 s build) of two campaigns queued 90 minutes
    before the start, each with two priority-1 light jobs (240 s) queued then in its build slot, beside a
    stream of a third campaign's priority-1 light work (240 s, one every 60 s for 3 h) from the start."""
    queue: list[dict[str, Any]] = []
    for n in range(8):
        slot: dict[str, Any] = {"slot": f"s{n}", "after": []}
        queue.append({"id": n, "level": "exclusive", "minutes": 10, "priority": 0, "campaign": n % 2})
        queue[-1].update(submitted=-5400.0 + n, took=240.0, build=60.0, **slot)
        for k in range(2):
            mate = {"id": 100 + 2 * n + k, "level": "light", "minutes": 10, "priority": 1, "campaign": n % 2}
            queue.append({**mate, "submitted": -5390.0 + n, "took": 240.0, **slot})
    for k in range(180):
        queue.append({"id": 200 + k, "level": "light", "minutes": 10, "priority": 1, "campaign": 2})
        queue[-1].update(submitted=60.0 * k, after=[], took=240.0)
    return queue


def drains(paths: list[str]) -> int:
    """Each revision's eight built drains (`built_drains`): when each took its hold and ended, in minutes
    from the start, and the span from the first hold to the last end."""
    for name, path in zip(("before", "after"), paths):
        run = simulate(load(Path(path)), built_drains(), known=True)
        holds = sorted((a - BASE, b - BASE) for _, level, a, b in run["holds"] if level == "exclusive")
        print(f"{name} ({path}):")
        print("  holds (min): " + ", ".join(f"{a / 60:.1f}-{b / 60:.1f}" for a, b in holds))
        span = (holds[-1][1] - holds[0][0]) / 60 if holds else float("nan")
        print(f"  {len(holds)} drains, first hold to last end {span:.1f} min", flush=True)
    return 0


def main() -> int:
    if len(sys.argv) == 4 and sys.argv[1] == "--incident":
        return incident(sys.argv[2:])
    if len(sys.argv) == 4 and sys.argv[1] == "--drains":
        return drains(sys.argv[2:])
    if len(sys.argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    modules = {name: load(Path(p)) for name, p in zip(("before", "after"), sys.argv[1:])}
    seeds = range(1, 6)
    shapes = {  # each a list of queues: today's shape over five seeds, queued at once or arriving
        "today, queued at once": [todays_queue(seed, 10.0) for seed in seeds],
        "today, arriving over 2 h": [todays_queue(seed, 94.0) for seed in seeds],
        "recorded 12 h of 11-18": [recorded_queue()],
    }
    print(f"before {sys.argv[1]}, after {sys.argv[2]}; today's shape is the mean of {len(seeds)} seeds\n")
    print(
        "| queue | code | light slot use | idle slot-min beside runnable light work | drain min | drains |"
        " hours to empty | light wait p50 |"
    )
    print("|---|---|---|---|---|---|---|---|")
    for shape, queues in shapes.items():
        for name, module in modules.items():
            runs = [metrics(simulate(module, q)) for q in queues]
            m = {k: statistics.mean(r[k] for r in runs) for k in runs[0]}
            print(
                f"| {shape} | {name} | {100 * m['light_use']:.1f}% | {m['idle']:.0f} | {m['drained']:.0f} | "
                f"{m['drains']:.1f} | {m['hours']:.2f} | {m['light_wait']:.0f} min |",
                flush=True,
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
