#!/usr/bin/env python3
"""slot-commit A4: a read-only scan of job stores for passed jobs that may have run on another
commit's build. A job S that passed in a build slot, queued --after a job B in the same slot, is
listed when a job X at other code (commit or --ref commits) started in that slot after B ended and
before S started: X's build outputs were in the slot when S ran (detent msg-164).

  slot-race-scan.py [STORE ...]   (default: ~/.scratch/campaign/jobs)

It reads each job's spec.json, state.json and for.json and writes nothing.
"""

from __future__ import annotations

import json
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

Json = dict[str, Any]


def read(path: Path) -> Json:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def slot_of(spec: Json) -> str:
    return str(spec.get("slot") or "") if spec.get("commit") else ""


def code(spec: Json) -> str:
    refs = sorted(f"{n}={r.get('commit', '')}" for n, r in (spec.get("refs") or {}).items())
    return " ".join([str(spec.get("commit") or ""), *refs])


def ran(st: Json) -> bool:
    """Whether a job ran something in its slot: its command began, or its --build started."""
    return bool(st.get("began") or (st.get("build") or {}).get("started"))


def campaign_name(spec: Json) -> str:
    path = str(spec.get("campaign") or "")
    return Path(path).name if path else "(no campaign)"


def scan(store: Path) -> list[Json]:
    jobs: dict[str, Json] = {}
    for d in sorted(store.iterdir()):
        if d.name.startswith(".") or not d.is_dir() or not (d / "spec.json").exists():
            continue
        jobs[d.name] = {
            "id": d.name,
            "spec": read(d / "spec.json"),
            "state": read(d / "state.json"),
        }
        jobs[d.name]["tags"] = read(d / "for.json").get("tags", [])
    by_slot: dict[str, list[Json]] = defaultdict(list)
    for j in jobs.values():
        if slot_of(j["spec"]) and j["state"].get("started") and ran(j["state"]):
            by_slot[slot_of(j["spec"])].append(j)
    rows: list[Json] = []
    for s in jobs.values():
        spec, st = s["spec"], s["state"]
        slot = slot_of(spec)
        if not slot or st.get("state") != "done" or not st.get("started"):
            continue
        for bid in spec.get("after") or []:
            b = jobs.get(bid)
            if b is None:
                if bid:
                    rows.append(
                        {
                            "store": str(store),
                            "job": s,
                            "build": None,
                            "build_id": bid,
                            "between": [],
                        }
                    )
                continue
            if slot_of(b["spec"]) != slot or not b["state"].get("ended"):
                continue
            lo, hi = float(b["state"]["ended"]), float(st["started"])
            between = [
                x
                for x in by_slot[slot]
                if x["id"] not in (s["id"], b["id"])
                and lo <= float(x["state"]["started"]) < hi
                and code(x["spec"]) != code(b["spec"])
            ]
            rows.append(
                {
                    "store": str(store),
                    "job": s,
                    "build": b,
                    "build_id": bid,
                    "between": between,
                }
            )
    return rows


def short(c: str) -> str:
    return " ".join(x[:12] if "=" not in x else f"{x.partition('=')[0]}={x.partition('=')[2][:12]}" for x in c.split())


def main() -> int:
    stores = [Path(x) for x in sys.argv[1:]] or [Path.home() / ".scratch" / "campaign" / "jobs"]
    rows = [r for store in stores for r in scan(store)]
    per: dict[str, Json] = defaultdict(lambda: {"bound": set(), "raced": [], "unknown": set()})
    for r in rows:
        name = campaign_name(r["job"]["spec"])
        if r["build"] is None:
            per[name]["unknown"].add(r["job"]["id"])
            continue
        per[name]["bound"].add(r["job"]["id"])
        if r["between"]:
            per[name]["raced"].append(r)
    print(f"stores: {', '.join(map(str, stores))}")
    print("A passed job (state done) in a build slot that ran --after a job in the same slot; raced: a job at")
    print("other code started in that slot after the build ended and before the passed job started.")
    print("Rebuilds: the raced job builds before it tests (its --build, or a build tool in its command), so")
    print("it most likely ran its own code; the rest ran on whatever the slot held. Other commit: a job between")
    print("was at another commit, not only at other --ref commits.\n")
    head = "| Campaign | Passed after a same-slot job | Raced | Raced, evidence | Raced, no rebuild"
    print(head + " | Raced, no rebuild, evidence | Of those, other commit | Build pruned |")
    print("|---|---|---|---|---|---|---|---|")
    for name in sorted(per):
        p = per[name]
        jobs = {r["job"]["id"]: r for r in p["raced"]}
        tagged = [r for r in jobs.values() if r["job"]["tags"]]
        bare = [r for r in jobs.values() if not rebuilds(r["job"]["spec"])]
        both = [r for r in bare if r["job"]["tags"]]
        pruned = len(p["unknown"] - p["bound"])
        moved = [r for r in both if other_commit(r)]
        print(
            f"| {name} | {len(p['bound'])} | {len(jobs)} | {len(tagged)} | {len(bare)} | {len(both)} | {len(moved)} | {pruned} |"
        )
    for name in sorted(per):
        if not per[name]["raced"]:
            continue
        print(f"\n## {name}\n")
        print(
            "| Passed job | Rebuilds | Other commit | Fails-without | Evidence for | Slot | Build (code) | Ran between (code) | What |"
        )
        print("|---|---|---|---|---|---|---|---|---|")
        for r in sorted(per[name]["raced"], key=lambda r: r["job"]["id"]):
            s, b = r["job"], r["build"]
            tags = "; ".join(f"{t.get('quest')} {','.join(t.get('for', []))}" for t in s["tags"]) or "-"
            xs = sorted(r["between"], key=lambda x: float(x["state"]["started"]))
            between = f"{len(xs)}: first {xs[0]['id']} ({short(code(xs[0]['spec']))})"
            between += f", last {xs[-1]['id']} ({short(code(xs[-1]['spec']))})" if len(xs) > 1 else ""
            what = str(s["spec"].get("what") or s["spec"].get("cmd", ""))[:80].replace("|", "/")
            fw = "yes" if s["spec"].get("fails_without") else "no"
            rb = "yes" if rebuilds(s["spec"]) else "no"
            built = f"{b['id']} ({short(code(b['spec']))})"
            other = "yes" if other_commit(r) else "no"
            print(
                f"| {s['id']} | {rb} | {other} | {fw} | {tags} | {slot_of(s['spec'])} | {built} | {between} | {what} |"
            )
    return 0


def other_commit(r: Json) -> bool:
    """Whether a job between was at another commit than the build, not only at other --ref commits."""
    return any(x["spec"].get("commit") != r["build"]["spec"].get("commit") for x in r["between"])


BUILDS = re.compile(r"cmake --build|\bninja\b|\bmake\b|cargo (build|test)|meson compile")


def rebuilds(spec: Json) -> bool:
    """Whether a job builds before it tests (its --build, or a build tool in its command): a slot moved
    under it is rebuilt at its own code, unless that build skips what it tests."""
    return bool(spec.get("build")) or bool(BUILDS.search(str(spec.get("cmd") or "")))


if __name__ == "__main__":
    sys.exit(main())
