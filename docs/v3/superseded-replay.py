#!/usr/bin/env python3
"""superseded-cancel A4: replays the job store's submits, quest head moves and landings of a time
window through the tool's own predicate (worker.py's `superseded`), as if the worker had run then,
and compares what it would have cancelled with what the leads cancelled by hand and with what served
evidence. Read-only.

At each event, in time order, the queued jobs of the quest it names are judged as the worker's tick
judges them: a submit (`job submit`, `job rerun`), a commit on the quest's first-parent line (its
head moved), and a final landing; the quest's jobs submitted by then are the ones that may replace a
job ("superseded by"). The worker judges every tick, but nothing it reads moves between these events.
A job is queued at time T when it was submitted before T and claimed after it (its record's
`claimed`, else `ended`), and the replay has not cancelled it. What the quest looked like at T comes
from git and its campaign's state.json, the inputs `done_with` reads, swapped in:
- its head: the newest first-parent commit at or before T on its line's tip (the branch, or the
  commit it landed from once the branch is gone);
- its journals: the quest's journal at that head (its Evidence section);
- its status: landed from its final landing's time on, else active;
- the askers a reuse recorded: none (the store kept no such record then; tags still count).

  superseded-replay.py [--from YYMMDD] [--to YYMMDD] [STORE]   (default: 261124 to 261125,
                                                                ~/.scratch/campaign/jobs)

"Hand" is a cancel with no note (`job cancel`) on the window's last day or the day after. "Cited
later" is a job id that a landing record or a journal's Evidence section on its campaign's main
names; "counts at its landing" is a passed one of those that today's rules count at the commit its
quest landed (`mutant_holds`, `placed_at`): what a landing today would take as evidence.
"""

from __future__ import annotations

import argparse
import copy
import json
import re
import subprocess
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from campaign_tool import worker
from campaign_tool.core import CampaignError, stamp_time
from campaign_tool.evidence import mutant_holds
from campaign_tool.jobs import read_job
from campaign_tool.reuse import placed_at

Json = dict[str, Any]
JOB_ID = re.compile(r"\b\d{6}-\d{6}-[0-9a-f]{6}\b")


def git(repo: str, *args: str) -> str:
    p = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, check=False)
    return p.stdout.strip() if p.returncode == 0 else ""


class Quests:
    """Each campaign's quests as state.json has them now, and what one looked like at a time."""

    def __init__(self) -> None:
        self.states: dict[str, Json] = {}
        self.heads: dict[tuple[str, str, int], str] = {}

    def state(self, ident: str) -> Json:
        if ident not in self.states:
            try:
                self.states[ident] = json.loads((Path(ident) / "state.json").read_text())
            except (OSError, ValueError):
                self.states[ident] = {}
        return self.states[ident]

    def quest(self, ident: str, pid: str) -> Json | None:
        found: Json | None = self.state(ident).get("quests", {}).get(pid)
        return found

    def repo(self, ident: str, pid: str) -> str:
        p = self.quest(ident, pid) or {}
        home = str(Path(ident).parents[1])
        return str((Path(home) / p["repo"]).resolve()) if p.get("repo") not in (None, "", ".") else home

    def landed_at(self, p: Json) -> float:
        final = [x.get("recorded") or x["at"] for x in p.get("landed", []) if x.get("final")]
        return stamp_time(final[-1]) if final else float("inf")

    def tip(self, ident: str, pid: str) -> str:
        p = self.quest(ident, pid) or {}
        repo = self.repo(ident, pid)
        found = git(repo, "rev-parse", "--verify", "--quiet", p.get("branch") or "-")
        landed = [x for x in p.get("landed", []) if x.get("final")]
        return found or (landed[-1].get("tested") or landed[-1]["commit"] if landed else "")

    def moves(self, ident: str, pid: str, begin: float, end: float) -> list[float]:
        """When the quest's head moved within [BEGIN, END): its line's commit times."""
        tip = self.tip(ident, pid)
        if not tip:
            return []
        out = git(self.repo(ident, pid), "log", "--first-parent", "--format=%ct", f"--since={int(begin)}", tip)
        return [float(x) for x in out.split() if begin <= float(x) < end]

    def head(self, ident: str, pid: str, at: float) -> str:
        key = (ident, pid, int(at))
        if key not in self.heads:
            tip = self.tip(ident, pid)
            repo = self.repo(ident, pid)
            self.heads[key] = git(repo, "rev-list", "-1", "--first-parent", f"--before={int(at)}", tip) if tip else ""
        return self.heads[key]

    def at(self, ident: str, at: float) -> SimpleNamespace:
        """Campaign IDENT as `done_with` reads it, at time AT."""
        quests: dict[str, Json] = {}
        for pid, p in self.state(ident).get("quests", {}).items():
            q = copy.copy(p)
            q["landed"] = [x for x in p.get("landed", []) if stamp_time(x.get("recorded") or x["at"]) <= at]
            q["status"] = "landed" if self.landed_at(p) <= at else "active"
            quests[pid] = q
        home = Path(ident).parents[1]
        return SimpleNamespace(ident=ident, quests=quests, repo=lambda p: (home / (p.get("repo") or ".")).resolve())


def served(quests: Quests, idents: set[str]) -> set[str]:
    """The job ids landing records and journals' Evidence sections on main name."""
    out: set[str] = set()
    for ident in idents:
        state = quests.state(ident)
        out |= set(JOB_ID.findall(json.dumps([p.get("landed", []) for p in state.get("quests", {}).values()])))
        home, name = str(Path(ident).parents[1]), Path(ident).name
        for path in git(home, "ls-tree", "--name-only", "main", f".campaign/{name}/journal/").splitlines():
            text = git(home, "show", f"main:{path}")
            evidence = re.search(r"^## Evidence\n(.*?)(?=^## |\Z)", text, re.S | re.M)
            out |= set(JOB_ID.findall(evidence[1])) if evidence else set()
    return out


def counts_at_landing(quests: Quests, job: Json) -> bool:
    """Whether a passed JOB counts, by today's rules, at the commit its quest landed: a fails-without
    job whose mutation holds there (`mutant_holds`), else one whose code is carried there (`placed_at`)."""
    spec = job["spec"]
    q = quests.quest(spec.get("campaign") or "", spec["quest"]) or {}
    final = [x for x in q.get("landed", []) if x.get("final")]
    if job["state"].get("state") != "done" or not final or not spec.get("commit"):
        return False
    at = final[-1].get("tested") or final[-1]["commit"]
    try:
        if spec.get("fails_without"):
            return mutant_holds(job, [at], q)
        return spec["commit"] == at or placed_at(spec, at, merged=True, files=q.get("files", []))
    except (CampaignError, KeyError, OSError):  # an unreadable commit: not counted
        return False


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--from", dest="start", default="261124")
    ap.add_argument("--to", dest="end", default="261125")
    ap.add_argument("store", nargs="?", default=str(Path.home() / ".scratch" / "campaign" / "jobs"))
    a = ap.parse_args()
    store = Path(a.store)
    begin = time.mktime(time.strptime(a.start, "%y%m%d"))
    end = time.mktime(time.strptime(a.end, "%y%m%d")) + 86400
    jobs: dict[str, Json] = {}
    for d in sorted(store.iterdir()):
        if d.name[:6] < "2611" or not (d / "spec.json").exists():
            continue
        j = read_job(d)
        if j["spec"].get("quest") and float(j["spec"].get("submitted") or 0) < end:
            jobs[d.name] = j
    quests = Quests()
    idents = {str(j["spec"].get("campaign") or "") for j in jobs.values()} - {""}
    events: list[tuple[float, str, str, str, str]] = []  # (time, kind, campaign, quest, job)
    for j in jobs.values():
        t = float(j["spec"].get("submitted") or 0)
        if begin <= t < end:
            events.append((t, "submit", j["spec"].get("campaign") or "", j["spec"]["quest"], j["id"]))
    for ident in idents:
        for pid, p in quests.state(ident).get("quests", {}).items():
            t = quests.landed_at(p)
            if begin <= t < end:
                events.append((t, "land", ident, pid, ""))
    asked = {(str(j["spec"].get("campaign") or ""), str(j["spec"]["quest"])) for j in jobs.values()}
    for ident, pid in sorted(asked):
        if ident in idents and quests.quest(ident, pid):
            events += [(t, "commit", ident, pid, "") for t in quests.moves(ident, pid, begin, end)]
    events.sort()
    by_quest: dict[tuple[str, str], list[Json]] = defaultdict(list)
    for j in sorted(jobs.values(), key=lambda j: float(j["spec"].get("submitted") or 0)):
        by_quest[(str(j["spec"].get("campaign") or ""), str(j["spec"]["quest"]))].append(j)

    def started(j: Json) -> float:
        st = j["state"]
        return float(st.get("claimed") or st.get("ended") or float("inf"))

    cancelled: dict[str, tuple[float, str]] = {}
    now = [0.0]
    sliced: dict[tuple[str, float], Any] = {}

    def head(h: Any, spec: Json) -> str:
        return quests.head(h.ident, spec["quest"], now[0])

    def journal(h: Any, name: str, branch: str) -> str:
        pid = name.partition("--")[0]
        commit = quests.head(h.ident, pid, now[0])
        return git(quests.repo(h.ident, pid), "show", f"{commit}:.campaign/{Path(h.ident).name}/journal/{name}.md")

    judge = worker.done_with
    verdicts: dict[tuple[Any, ...], str] = {}

    def done_with(job: Json, who: tuple[str, str, str], at: float, cited: dict[Any, set[str]]) -> str:
        """`done_with`, once per job, asker, head and landed state: nothing else it reads moves."""
        q = quests.quest(*who[:2]) if who[1] else None
        key = (job["id"], who, at, quests.head(*who[:2], now[0]) if q else "", q and quests.landed_at(q) <= now[0])
        if key not in verdicts:
            verdicts[key] = judge(job, who, at, cited)
        return verdicts[key]

    def campaign(ident: str, c: Any) -> Any:
        if ident not in idents:
            return None
        if (ident, now[0]) not in sliced:
            sliced[(ident, now[0])] = quests.at(ident, now[0])
        return sliced[(ident, now[0])]

    with (
        mock.patch.object(worker, "mutant_head", head),
        mock.patch.object(worker, "journal_text", journal),
        mock.patch.object(worker, "campaign_at", campaign),
        mock.patch.object(worker, "branches", lambda h, pid: [(pid, "", "", "")]),
        mock.patch.object(worker, "askers", lambda job: {}),
        mock.patch.object(worker, "done_with", done_with),
    ):
        for n, (t, _kind, ident, pid, jid) in enumerate(events):
            if n % 100 == 0:
                print(
                    f"event {n} of {len(events)}: {len(verdicts)} verdicts, {len(cancelled)} cancels",
                    file=sys.stderr,
                    flush=True,
                )
            now[0] = t
            sliced.clear()
            cited: dict[Any, set[str]] = {}
            for j in jobs.values():
                spec = j["spec"]
                mine = {
                    (spec.get("campaign") or "", spec["quest"]),
                    *((x["campaign"], x["quest"]) for x in j.get("tags", [])),
                }
                queued = float(spec.get("submitted") or 0) < t < started(j) and j["id"] not in cancelled
                if j["id"] == jid or not queued or (ident, pid) not in mine:
                    continue
                why = worker.superseded({**j, "state": {"state": "queued"}}, cited)
                if why and why != "quest landed":  # then the job that replaces it, if one does
                    own = (str(spec.get("campaign") or ""), str(spec["quest"]))
                    newer = [
                        {**x, "state": {"state": "queued"}}
                        for x in by_quest[own]
                        if float(x["spec"].get("submitted") or 0) <= t and x["id"] not in cancelled
                    ]
                    why = worker.superseded({**j, "state": {"state": "queued"}}, cited, newer)
                if why:
                    cancelled[j["id"]] = (t, why)
    hand = {
        jid
        for jid, j in jobs.items()
        if j["state"].get("state") == "cancelled"
        and not j["state"].get("note")
        and end - 86400 <= float(j["state"].get("ended") or 0) < end + 86400
    }
    evidence = served(quests, idents)
    counted = {jid for jid in cancelled if jid in evidence and counts_at_landing(quests, jobs[jid])}
    print(
        f"store: {store}; window {a.start} to {a.end}; {dict(Counter(e[1] for e in events))} events, {len(cancelled)} replayed cancels\n"
    )
    print(
        "| Campaign | Quest | Replay cancels | By hand | Both | Hand only | Replay only | Replay only, ran | Replay, cited later | Replay, counts at its landing |"
    )
    print("|---|---|---|---|---|---|---|---|---|---|")
    per: dict[tuple[str, str], Json] = defaultdict(lambda: {"replay": set(), "hand": set()})
    for jid in cancelled:
        s = jobs[jid]["spec"]
        per[(Path(s.get("campaign") or "-").name, s["quest"])]["replay"].add(jid)
    for jid in hand:
        s = jobs[jid]["spec"]
        per[(Path(s.get("campaign") or "-").name, s["quest"])]["hand"].add(jid)
    for (name, pid), x in sorted(per.items()):
        r, h = x["replay"], x["hand"]
        ran = {y for y in r - h if jobs[y]["state"].get("state") != "cancelled"}
        row = [len(r), len(h), len(r & h), len(h - r), len(r - h), len(ran), len(r & evidence), len(r & counted)]
        print(f"| {name} | {pid} | " + " | ".join(map(str, row)) + " |")
    print(
        "\nWhy, replayed cancels:",
        dict(
            Counter(re.sub(r"\b[0-9a-f]{12}\b|\d{6}-\d{6}-[0-9a-f]{6}|\(.*\)", "X", w) for _, w in cancelled.values())
        ),
    )
    print("\n| Job | Quest | State | Hand | Cited later | Counts at its landing | Replayed at | Reason | What |")
    print("|---|---|---|---|---|---|---|---|---|")
    for jid in sorted(set(cancelled) | hand):
        j = jobs[jid]
        t, why = cancelled.get(jid, (0.0, "-"))
        at = time.strftime("%m-%d %H:%M", time.localtime(t)) if t else "-"
        row = [
            jid,
            j["spec"]["quest"],
            j["state"].get("state"),
            "yes" if jid in hand else "",
            "yes" if jid in evidence else "",
            "yes" if jid in counted else "",
            at,
            why,
            j["spec"].get("what", "")[:60],
        ]
        print("| " + " | ".join(str(x) for x in row) + " |")
    return 0


if __name__ == "__main__":
    sys.exit(main())
