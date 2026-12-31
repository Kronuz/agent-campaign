#!/usr/bin/env python3
"""Replays a host's job store through a campaign_tool's `plan`, to see when each drain falls due and starts.

  python3 store_replay.py SOURCE SCRIPTS FROM TO [--open] [--tick N] [--events] [--measure HH:MM-HH:MM]
      [--holds NAME=START=UNTIL,...] [--day YYYY-MM-DD]
  python3 store_replay.py --capture STORE OUT

SOURCE is a job store (~/.scratch/campaign/jobs: a directory per job with spec.json and state.json) or a
capture of one (--capture writes it: spec minus path and scripts, state, charge, earlier attempts), read
once, never written. SCRIPTS is a scripts/ directory holding the campaign_tool to replay.

Closed (the default): the records as they stood at FROM, then every tick's plan decides what starts; a
job runs as long as the store says it did (a build, a command, a voided attempt), is cancelled when the
store says it was, and arrives at its submit. --open: each tick's records are the store's own, and the
plan's decision is only compared with what the store did. Either way each tick's free light slots are
charged to what `idle_cause` names, or to what else kept the queued work. It ends with each drain's
first due tick (when it fell due, the work it waits on and that work's expected end) and admission, and
the light work started while a drain was due: beside waited-on work, or on a backfill's bound alone."""

from __future__ import annotations

import argparse
import importlib
import json
import math
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any


def capture(store: Path) -> list[dict[str, Any]]:
    """The job records of STORE as the replay reads them; an earlier attempt (a retry's, a void's)
    leaves only its directory: began, exit."""
    out: list[dict[str, Any]] = []
    for d in sorted(store.iterdir()):
        if not d.is_dir() or d.name.startswith("."):
            continue
        try:
            spec = json.loads((d / "spec.json").read_text())
            st = json.loads((d / "state.json").read_text())
        except (OSError, ValueError):
            continue
        for k in ("path", "scripts"):
            spec.pop(k, None)
        job: dict[str, Any] = {"id": d.name, "spec": spec, "state": st}
        try:
            job["charge"] = float((d / "charge").read_text())
        except (OSError, ValueError):
            pass
        past = []
        for k in range(1, int(st.get("attempt", 1) or 1)):
            ad = d / f"a{k}"
            try:
                log = (ad / "log").read_text(errors="replace")[-400:]
                past.append(
                    {
                        "attempt": k,
                        "began": float((ad / "began").read_text()),
                        "ended": (ad / "exit").stat().st_mtime,
                        "exit": (ad / "exit").read_text().strip(),
                        "void": "its result is invalid" in log,
                    }
                )
            except (OSError, ValueError):
                pass
        if past:
            job["past"] = past
        out.append(job)
    return out


def store_records(source: Path) -> list[dict[str, Any]]:
    """SOURCE's job records: a store directory's, or a capture's."""
    return capture(source) if source.is_dir() else json.loads(source.read_text())["jobs"]


def replay_main() -> int:
    if len(sys.argv) == 4 and sys.argv[1] == "--capture":
        records = capture(Path(sys.argv[2]))
        Path(sys.argv[3]).write_text(json.dumps({"taken": time.time(), "jobs": records}))
        print(len(records), "jobs")
        return 0
    ap = argparse.ArgumentParser()
    ap.add_argument("source")
    ap.add_argument("scripts")
    ap.add_argument("lo")
    ap.add_argument("hi")
    ap.add_argument("--open", action="store_true")
    ap.add_argument("--tick", type=float, default=5.0)
    ap.add_argument("--events", action="store_true")
    ap.add_argument("--holds", default="")
    ap.add_argument("--dump", default="")
    ap.add_argument("--day", default="2026-12-30")
    ap.add_argument("--measure", default="")
    a = ap.parse_args()
    sys.path.insert(0, a.scripts)
    worker: Any = importlib.import_module("campaign_tool.worker")
    heavy_levels = tuple(worker.HEAVY)

    def ts(hm: str) -> float:
        return time.mktime(
            time.strptime(f"{a.day}T{hm}", "%Y-%m-%dT%H:%M:%S" if hm.count(":") == 2 else "%Y-%m-%dT%H:%M")
        )

    def hm(t: float) -> str:
        return time.strftime("%H:%M:%S", time.localtime(t)) if t else "-"

    raw = store_records(Path(a.source))
    lo, hi = ts(a.lo), ts(a.hi)
    mlo, mhi = (ts(x) for x in a.measure.split("-")) if a.measure else (lo, hi)
    holds = [
        {"name": n, "start": ts(s), "until": ts(u)}
        for n, s, u in (h.split("=") for h in filter(None, a.holds.split(",")))
    ]

    def kind(spec: dict[str, Any]) -> tuple[str, str, str]:
        return (str(spec.get("cmd", "")), str(spec.get("cwd", "")), str(spec.get("repo", "")))

    # the records plan reads: the last day's, each command's and repository's last runs, and what they run after
    keep: set[str] = set()
    runs: dict[tuple[Any, ...], list[str]] = {}
    slot_last: dict[str, tuple[float, str]] = {}
    prio_last: dict[int, tuple[float, str]] = {}
    for j in raw:
        spec, st = j["spec"], j["state"]
        ended = float(st.get("ended") or 0)
        if float(spec.get("submitted") or 0) > lo - 86400 or not ended or ended > lo - 3600:
            keep.add(j["id"])
        if st.get("state") == "done" and st.get("started") and ended and ended <= lo:
            runs.setdefault(kind(spec), []).append(j["id"])
            if spec.get("build") and spec.get("level") in heavy_levels:
                runs.setdefault(("build", str(spec.get("repo", ""))), []).append(j["id"])
                runs.setdefault((str(spec["build"]), str(spec.get("cwd", "")), str(spec.get("repo", ""))), []).append(
                    j["id"]
                )
        if ended and ended <= lo:
            if spec.get("slot") and spec.get("commit"):
                slot_last[spec["slot"]] = max(slot_last.get(spec["slot"], (0.0, "")), (ended, j["id"]))
            p = int(spec.get("priority", 0))
            prio_last[p] = max(prio_last.get(p, (0.0, "")), (ended, j["id"]))
    recent = {kind(by["spec"]) for by in raw if by["id"] in keep}
    recent |= {
        (str(by["spec"].get("build")), str(by["spec"].get("cwd", "")), str(by["spec"].get("repo", "")))
        for by in raw
        if by["id"] in keep
    }
    recent |= {("build", str(by["spec"].get("repo", ""))) for by in raw if by["id"] in keep}
    for k, ids in runs.items():
        if k in recent:
            keep.update(ids[-3:])
    keep.update(i for _, i in slot_last.values())
    keep.update(i for _, i in prio_last.values())
    by_id = {j["id"]: j for j in raw}
    grow = list(keep)
    while grow:
        for x in by_id[grow.pop()]["spec"].get("after", []):
            if x in by_id and x not in keep:
                keep.add(x)
                grow.append(x)
    raw = [j for j in raw if j["id"] in keep]
    print(len(raw), "records kept", file=sys.stderr)

    def at(job: dict[str, Any], t: float) -> dict[str, Any] | None:
        """JOB's record as it stood at T, a voided attempt running from its start to its stop."""
        spec, st = job["spec"], job["state"]
        if float(spec.get("submitted") or 0) > t:
            return None
        base = {"id": job["id"], "dir": Path("/nonexistent") / job["id"], "spec": spec}
        if "charge" in job:
            base["charge"] = job["charge"]
        for p in job.get("past", []):
            if p["began"] - 4 <= t < p["ended"]:
                return {**base, "state": {"state": "running", "claimed": p["began"] - 4, "started": p["began"] - 4}}
        ended, claimed = float(st.get("ended") or 0), float(st.get("claimed") or 0)
        if ended and ended <= t:
            return {**base, "state": st}
        if not claimed or claimed > t:
            return {**base, "state": {"state": "queued"}}
        s: dict[str, Any] = {"state": "running", "claimed": claimed}
        b = st.get("build") or {}
        admitted, started = float(st.get("admitted") or 0), float(st.get("started") or 0)
        if spec.get("level") in heavy_levels:
            if spec.get("build"):
                if b.get("started") and float(b["started"]) <= t:
                    s["build"] = dict(b) if b.get("ended") and float(b["ended"]) <= t else {"started": b["started"]}
                s["phase"] = "built" if b.get("ended") and float(b["ended"]) <= t else "build"
            elif admitted or st.get("phase") == "built":
                s["phase"] = "built"
            # a drain with nothing to build runs from its claim unless the store says it waited, built
            if (admitted and admitted <= t) or (not admitted and not spec.get("build") and st.get("phase") != "built"):
                s["phase"] = "run"
                s.update({k: st[k] for k in ("admitted", "batch") if st.get(k)})
                if started and started <= t:
                    s["started"] = started
        else:
            if started and started <= t:
                s["started"] = started
            if b and float(b.get("started") or 1e12) <= t:
                s["build"] = dict(b) if float(b.get("ended") or 1e12) <= t else {"started": b["started"]}
        return {**base, "state": s}

    # what the store says each job took: its build, its command, a voided attempt before them
    truth: dict[str, dict[str, Any]] = {}
    guessed: set[str] = set()
    for j in raw:
        spec, st = j["spec"], j["state"]
        b = st.get("build") or {}
        tr: dict[str, Any] = {"final": st.get("state"), "exit": st.get("exit")}
        if st.get("started") and st.get("ended"):
            tr["run"] = float(st["ended"]) - float(st["started"])
        if spec.get("level") in heavy_levels and b.get("started") and b.get("ended"):
            tr["build"] = float(b["ended"]) - float(b["started"])
        if st.get("state") in ("cancelled", "skipped") and not st.get("started"):
            tr["gone"] = float(st.get("ended") or 0)
        tr["voids"] = [p["ended"] - p["began"] + 4 for p in j.get("past", []) if p.get("void")]
        truth[j["id"]] = tr

    def open_tick(t: float) -> list[dict[str, Any]]:
        return [j for j in (at(x, t) for x in raw) if j is not None]

    jobs: dict[str, dict[str, Any]] = {}
    arrivals = sorted(
        (x for x in raw if float(x["spec"].get("submitted") or 0) > lo), key=lambda x: x["spec"]["submitted"]
    )
    if not a.open:
        for j in open_tick(lo):
            jobs[j["id"]] = j
    ran_void: Counter[str] = Counter()
    for j in jobs.values():  # an attempt running at FROM that the store later voided
        for p in by_id[j["id"]].get("past", []):
            if p["began"] - 4 <= lo < p["ended"]:
                ran_void[j["id"]] = 0

    def duration(j: dict[str, Any], part: str) -> float:
        tr = truth[j["id"]]
        voids = tr["voids"]
        if part == "run" and ran_void[j["id"]] < len(voids):
            return voids[ran_void[j["id"]]]
        if part in tr:
            return tr[part]
        guessed.add(j["id"])
        return 60.0 * int(j["spec"].get("minutes") or 30)

    if a.dump:
        for when in a.dump.split(","):
            t = ts(when)
            cur = open_tick(t)
            why = {}
            start, _, _ = worker.plan(
                cur,
                t,
                {"until": t + 3600, "for": "drain turn", "opened": ts("11:35:20"), "since": ts("11:35:20")}
                if t > ts("11:35:20")
                else {},
                {},
                None,
                why=why,
            )
            print(when, json.dumps(why, default=str))
            print("  cause", worker.idle_cause(why))
            print("  starts", [j["id"][-6:] for j in start])
            for j in cur:
                if (
                    j["state"]["state"] == "queued"
                    and j["spec"].get("level") == "light"
                    and t - j["spec"]["submitted"] > 3600
                    and worker.light_weight(j, {}) > 1
                ):
                    sp = j["spec"]
                    print(
                        "  aged wide",
                        j["id"],
                        "cpus",
                        sp.get("cpus"),
                        "w",
                        worker.light_weight(j, {}),
                        "m",
                        sp.get("minutes"),
                        "p",
                        sp.get("priority"),
                        sp.get("quest"),
                        "after",
                        [(x[-6:], (by_id.get(x) or {}).get("state", {}).get("state")) for x in sp.get("after", [])],
                        "slot",
                        sp.get("slot"),
                    )
            for j in cur:
                if j["state"]["state"] == "running":
                    print(
                        "  running",
                        j["id"],
                        j["spec"]["level"],
                        "cpus",
                        j["spec"].get("cpus"),
                        "w",
                        worker.light_weight(j, {}),
                        j["state"].get("phase"),
                        hm(j["state"].get("started") or 0),
                    )
        return 0
    turn: dict[str, Any] = {}
    ready_seen: dict[str, tuple[Any, ...]] = {}  # each drain ready but not due: (earliest due, latest due, ticks)
    # each drain's first due tick: (tick, fell due, [(waited-on job, its expected end)])
    due_first: dict[str, tuple[Any, ...]] = {}
    # light work started while a drain was due: (tick, id, waited-on work running, bound by all, by waited-on)
    chained: list[tuple[Any, ...]] = []

    def mine_id(j: dict[str, Any]) -> bool:
        return bool(worker.drains(j.get("job", j)))

    events: list[tuple[float, str, str]] = []
    idle: Counter[str] = Counter()  # free light slot-seconds, by what kept the queued work
    used = 0.0
    drain_runs = 0.0
    t = lo
    cur: list[dict[str, Any]] = []
    seen: Any = {}
    while t <= hi:
        if a.open:
            cur = open_tick(t)
        else:
            while arrivals and arrivals[0]["spec"]["submitted"] <= t:
                x = arrivals.pop(0)
                jobs[x["id"]] = {
                    "id": x["id"],
                    "dir": Path("/nonexistent") / x["id"],
                    "spec": x["spec"],
                    "state": {"state": "queued"},
                    **({"charge": x["charge"]} if "charge" in x else {}),
                }
            for j in list(jobs.values()):
                st, tr = j["state"], truth[j["id"]]
                # cancelled or skipped before its command started: queued, or claimed and waiting
                if (
                    not st.get("started")
                    and st["state"] in ("queued", "running")
                    and tr.get("gone")
                    and tr["gone"] <= t
                ):
                    j["state"] = {"state": tr["final"], "claimed": tr["gone"], "ended": tr["gone"], "exit": -1}
                if st["state"] != "running":
                    continue
                heavy = j["spec"].get("level") in heavy_levels
                if heavy and st.get("phase") == "build" and st.get("build", {}).get("started"):
                    end = st["build"]["started"] + duration(j, "build")
                    if end <= t:
                        j["state"] = {**st, "phase": "built", "build": {**st["build"], "ended": end, "exit": 0}}
                        events.append((end, "built", j["id"]))
                elif st.get("started") and (not heavy or st.get("phase") in ("run", None)):
                    voiding = ran_void[j["id"]] < len(tr["voids"])
                    end = st["started"] + duration(j, "run")
                    if end <= t:
                        if voiding:
                            ran_void[j["id"]] += 1
                            j["state"] = {"state": "queued", "attempt": 2, "voids": 1}
                            events.append((end, "voided", j["id"]))
                        else:
                            final = tr["final"] if tr["final"] in ("done", "failed", "timeout") else "done"
                            j["state"] = {
                                **st,
                                "state": final,
                                "ended": end,
                                "exit": tr.get("exit") if tr.get("exit") is not None else 0,
                            }
                            events.append((end, "end", j["id"]))
            cur = list(jobs.values())
        live = [h for h in holds if h["start"] <= t < h["until"]]
        why: dict[str, Any] = {}
        start, skip, turn = worker.plan(cur, t, turn, {}, (lambda live=live: live), why=why)
        for d, when in why["ready"].items():  # ready, eligible and not due yet: when it would fall due
            early = ready_seen.get(d, (math.inf, 0.0, 0))
            ready_seen[d] = (min(early[0], when), max(early[1], when), early[2] + 1)
        for d in why["due"]:
            if d not in due_first:
                due_first[d] = (t, why["since"], [(b["job"], b["until"]) for b in why["behind"] if not b["backfill"]])
        waited = [b for b in why["behind"] if not b["backfill"]]
        for j in start:
            if why["due"] and j["spec"].get("level") not in heavy_levels and not mine_id(j):
                chained.append(
                    (
                        t,
                        j["id"],
                        bool(waited),
                        max((b["until"] for b in why["behind"]), default=0),
                        max((b["until"] for b in waited), default=0),
                    )
                )
        if not a.open:
            for j in skip:
                jobs[j["id"]]["state"] = {"state": "skipped", "ended": t, "exit": -1}
            for n, j in enumerate(start):
                st = {**j["state"], "state": "running"}
                now = t + n / 1000
                if j["state"]["state"] == "running":
                    st.update(admitted=now, started=now)
                    what = "admit"
                elif st.get("phase") == "build":
                    st.update(claimed=now, build={"started": now})
                    what = "build"
                elif st.get("phase") == "built":
                    st.update(claimed=now)
                    what = "claim"
                else:
                    st.update(claimed=now, started=now)
                    what = "start"
                    if j["spec"].get("level") in heavy_levels:
                        st.update(admitted=now)
                        what = "admit"
                jobs[j["id"]]["state"] = st
                events.append((now, what, j["id"]))
        elif start:
            for j in start:
                events.append((t, "plan", j["id"]))
        # the tick's light slots: used, or free and charged to what kept the queued work
        cause = worker.idle_cause(why)
        free = why["free"]
        if mlo <= t < mhi:
            used += a.tick * (why["slots"] - free)
            drain_runs += a.tick * bool(why["holds"])
            if free:
                kept = why["kept"]
                if cause:
                    label = cause["cause"]
                else:
                    label = next(
                        (k for k in ("reserved", "share", "slot", "deferred", "slots") if kept.get(k)), "nothing queued"
                    )
                idle[label] += a.tick * free
        other = (
            ""
            if cause or not free
            else next((k for k in ("reserved", "share", "slot", "deferred", "slots") if why["kept"].get(k)), "")
        )
        key = (
            cause.get("cause"),
            cause.get("drain"),
            cause.get("on"),
            other,
            free if other else 0,
            bool(why["due"]) if other else 0,
        )
        if a.events and key != seen:
            seen = key
            if other:
                wide = [
                    j
                    for j in cur
                    if j["state"]["state"] == "queued"
                    and j["spec"].get("level") == "light"
                    and t - j["spec"]["submitted"] > 3600
                    and worker.light_weight(j, {}) > free
                    and all(
                        (by_id.get(x) or {}).get("state", {}).get("state") == "done" for x in j["spec"].get("after", [])
                    )
                ]
                print(
                    f"{hm(t)} free {free}: {other} {why['kept']} due={[d[-6:] for d in why['due']]} behind until {hm(max((b['until'] for b in why['behind']), default=0))} wide aged: {[(j['id'][-6:], worker.light_weight(j, {}), j['spec'].get('minutes'), j['spec'].get('priority')) for j in wide][:4]}"
                )
            elif cause:
                print(
                    f"{hm(t)} idle {cause['free']}/{cause['slots']} waiting {cause['waiting']}: {cause['cause']} drain {cause['drain'][-6:]} on {str(cause['on'])[-6:]} until {hm(cause['until'])}"
                )
            else:
                print(f"{hm(t)} no drain keeps a slot idle (free {free}, kept {why['kept']})")
        t += a.tick
    if a.events:
        for when, what, jid in sorted(events):
            sp = by_id[jid]["spec"]
            if what in ("admit", "claim", "build", "built", "voided") or sp.get("level") in heavy_levels or a.events:
                print(
                    f"  {hm(when)} {what:6} {jid} {sp.get('level')[:6]:6} m={sp.get('minutes')} cpus={sp.get('cpus') or ''} p={sp.get('priority', 0)} {Path(sp.get('campaign', '')).name} {sp.get('quest', '')}"
                )
    span = (mhi - mlo) / 60
    print(
        f"{hm(mlo)}-{hm(mhi)} ({span:.0f} min, {8 * span:.0f} slot-min): used {used / 60:.0f} slot-min; a drain held the machine {drain_runs / 60:.1f} min"
    )
    print(
        "free slot-min by what kept the queued work:",
        {k: round(v / 60, 1) for k, v in idle.most_common()},
        "total",
        round(sum(idle.values()) / 60, 1),
    )
    adm = [(w, i) for w, k, i in sorted(events) if k == "admit" and by_id[i]["spec"].get("level") in heavy_levels]
    print("drains admitted:", ", ".join(f"{i[-6:]} {hm(w)}" for w, i in adm))
    for d, (t0, since, on) in sorted(due_first.items(), key=lambda x: x[1][0]):
        # since: the tick's earliest fall-due over every due drain; t0: this drain's first due tick
        adm_at = next((w for w, i in adm if i == d), None)
        waited = (
            f"{(adm_at - t0) / 60:.0f} min after" if adm_at else f"never by {hm(hi)}, {(hi - t0) / 60:.0f} min after"
        )
        behind = [(i[-6:], hm(u)) for i, u in on]
        print(
            f"drain {d}: first due {hm(t0)} (fell due {hm(since)}), behind {behind}; admitted {hm(adm_at) if adm_at else '-'}, {waited}"
        )
    for d, (early, late, n) in sorted(ready_seen.items()):
        if d not in due_first:
            print(f"drain {d}: ready on {n} ticks, never due: it would fall due {hm(early)} to {hm(late)}")
    for j in cur:
        if (
            worker.drains(j)
            and j["id"] not in due_first
            and j["id"] not in ready_seen
            and j["state"].get("state") in ("queued", "running")
            and not j["state"].get("admitted")
        ):
            print(f"drain {j['id']}: never ready and eligible by {hm(hi)}, priority {j['spec'].get('priority', 0)}")
    print(
        "light work started while a drain was due:",
        len(chained),
        "; of it with no waited-on work running (on a backfill's bound):",
        sum(1 for c in chained if not c[2]),
    )
    for t0, i, w, b_all, b_w in chained:
        sp = by_id[i]["spec"]
        print(
            f"  {hm(t0)} {i} m={sp.get('minutes')} {'beside waited-on work, bound ' + hm(b_w) if w else 'on backfill alone, bound ' + hm(b_all)}"
        )
    if guessed:
        print("ran at their --minutes (the store has no run of them):", sorted(x[-6:] for x in guessed))
    return 0


if __name__ == "__main__":
    sys.exit(replay_main())
