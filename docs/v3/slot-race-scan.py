#!/usr/bin/env python3
"""slot-commit A4, raced-twins A4: a read-only scan of job stores for passed jobs that may have run
on another commit's build. A job S that passed in a build slot, queued --after a job B in the same
slot, is listed when a job X at other code ran in that slot after B and before S started, S's own
prerequisites aside: X's build outputs were in the slot when S ran (detent msg-164). The predicate
is reuse.py's `slot_races`, the one every reader of a passed slot job applies (`raced`): the slot's
stamp while it holds S's line and B's, else start and end times; code is the slot code (the tree
without .campaign/). "Ran on" names the code of the last job that built in the slot before S (B,
or a job between that rebuilds).

The counts are an upper bound: "rebuilds" reads only a job's --build and its command line, so a
job that builds inside a script it calls, or a job between that built another build directory than
the one S runs, still counts as raced.

  slot-race-scan.py [STORE ...]   (default: ~/.scratch/campaign/jobs)

It reads each job's spec.json, state.json and for.json, and each slot's stamp, and writes nothing.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from campaign_tool.jobs import read_stamp, slot_of
from campaign_tool.reuse import slot_races

Json = dict[str, Any]


def read(path: Path) -> Json:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def code(spec: Json) -> str:
    refs = sorted(f"{n}={r.get('commit', '')}" for n, r in (spec.get("refs") or {}).items())
    return " ".join([str(spec.get("commit") or ""), *refs])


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
    os.environ["CAMPAIGN_JOBS"] = str(store)  # read_stamp reads this store's slots
    rows: list[Json] = []
    for s in jobs.values():
        slot = slot_of(s["spec"])
        if not slot or s["state"].get("state") != "done":
            continue
        for bid, runs in slot_races(s, jobs, read_stamp(slot)):
            if runs is None:
                rows.append({"store": str(store), "job": s, "build": None, "build_id": bid, "between": []})
                continue
            # a job the store lost shows its stamp line's code
            between = [jobs.get(x) or {"id": x, "spec": {"commit": c}, "state": {}} for x, c in runs]
            builders = [x for x in between if rebuilds(x["spec"])]
            b = jobs.get(bid) or {"id": bid, "spec": {}, "state": {}}
            rows.append(
                {
                    "store": str(store),
                    "job": s,
                    "build": b,
                    "build_id": bid,
                    "between": between,
                    "ran_on": builders[-1] if builders else b,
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
    print("other code ran in that slot after the build and before the passed job started, its own")
    print("prerequisites aside (reuse.py's slot_races: the slot's stamp, else start and end times).")
    print("Rebuilds: the raced job builds before it tests (its --build, or a build tool in its command), so")
    print("it most likely ran its own code; the rest ran on whatever the slot held. Other commit: a job between")
    print("was at another commit, not only at other --ref commits. Ran on: the code of the last job that")
    print("built in the slot before the passed job (its build, or a job between that rebuilds); own when the")
    print("passed job rebuilds. Off-build: a raced job without a rebuild that ran on other code than its build's.")
    print("Every count is an upper bound: a build inside a script, or a job between that built another build")
    print("directory, is not seen, so a listed job may have run on its own outputs. Rerun the off-build rows.\n")
    head = "| Campaign | Passed after a same-slot job | Raced | Raced, evidence | Raced, no rebuild"
    print(head + " | Raced, no rebuild, evidence | Of those, other commit | Of those, off-build | Build pruned |")
    print("|---|---|---|---|---|---|---|---|---|")
    for name in sorted(per):
        p = per[name]
        jobs = {r["job"]["id"]: r for r in p["raced"]}
        tagged = [r for r in jobs.values() if r["job"]["tags"]]
        bare = [r for r in jobs.values() if not rebuilds(r["job"]["spec"])]
        both = [r for r in bare if r["job"]["tags"]]
        pruned = len(p["unknown"] - p["bound"])
        moved = [r for r in both if other_commit(r)]
        off = [r for r in both if off_build(r)]
        counts = [len(p["bound"]), len(jobs), len(tagged), len(bare), len(both), len(moved), len(off), pruned]
        print(f"| {name} | " + " | ".join(map(str, counts)) + " |")
    for name in sorted(per):
        if not per[name]["raced"]:
            continue
        print(f"\n## {name}\n")
        print(
            "| Passed job | Rebuilds | Other commit | Ran on | Fails-without | Evidence for | Slot | Build (code) | Ran between (code) | What |"
        )
        print("|---|---|---|---|---|---|---|---|---|---|")
        for r in sorted(per[name]["raced"], key=lambda r: r["job"]["id"]):
            s, b = r["job"], r["build"]
            tags = "; ".join(f"{t.get('quest')} {','.join(t.get('for', []))}" for t in s["tags"]) or "-"
            xs = r["between"]
            between = f"{len(xs)}: first {xs[0]['id']} ({short(code(xs[0]['spec']))})"
            between += f", last {xs[-1]['id']} ({short(code(xs[-1]['spec']))})" if len(xs) > 1 else ""
            what = str(s["spec"].get("what") or s["spec"].get("cmd", ""))[:80].replace("|", "/")
            fw = "yes" if s["spec"].get("fails_without") else "no"
            rb = "yes" if rebuilds(s["spec"]) else "no"
            built = f"{b['id']} ({short(code(b['spec']))})"
            other = "yes" if other_commit(r) else "no"
            on = r["ran_on"]
            ran_on = (
                "own"
                if rebuilds(s["spec"])
                else "its build's"
                if code(on["spec"]) == code(b["spec"])
                else f"{short(code(on['spec']))} ({on['id']})"
            )
            cells = [s["id"], rb, other, ran_on, fw, tags, slot_of(s["spec"]), built, between, what]
            print("| " + " | ".join(cells) + " |")
    return 0


def other_commit(r: Json) -> bool:
    """Whether a job between was at another commit than the build, not only at other --ref commits."""
    return any(x["spec"].get("commit") != r["build"]["spec"].get("commit") for x in r["between"])


def off_build(r: Json) -> bool:
    """Whether a raced job that does not rebuild ran on other code than its build's (Ran on)."""
    return not rebuilds(r["job"]["spec"]) and code(r["ran_on"]["spec"]) != code(r["build"]["spec"])


BUILDS = re.compile(r"cmake --build|\bninja\b|\bmake\b|cargo (build|test)|meson compile")


def rebuilds(spec: Json) -> bool:
    """Whether a job builds before it tests (its --build, or a build tool in its command): a slot moved
    under it is rebuilt at its own code, unless that build skips what it tests."""
    return bool(spec.get("build")) or bool(BUILDS.search(str(spec.get("cmd") or "")))


if __name__ == "__main__":
    sys.exit(main())
