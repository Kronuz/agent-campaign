"""The lead's to-do list: what nothing moves without, critical path first, each item with its exact
next command. `status`, `brief` and every return of `wait --commits` end with it, and the worker
mails it to the lead until each item is done (`lead_todo`)."""

from __future__ import annotations

import fcntl
import json
import os
import re
import secrets
import sys
import time
from pathlib import Path

import report

from .campaign import (
    JOB_WAIT,
    READY,
    Campaign,
    activity,
    critical_path,
    decision_rows,
    duration,
    hunt_open,
    is_question_id,
    overview,
    park_met,
    question_answers,
    waiter_outcomes,
)
from .ci import forget_ci
from .core import FLIGHT, Busy, CampaignError, Json, atomic_write, git, plural, registered, section, stamp_time
from .evidence import JOB_ID, committed_state, iterating, journal_states, ready, set_at_head
from .evidence import READY as ROUND  # the State that opens a round; READY is the to-do's own
from .jobs import quest_jobs
from .journals import journal_text, state_of
from .mail import announce, put, recorded_lead, sending, surface_spaces, todo_mail, todo_mail_file
from .map import first_paragraph
from .repo import ancestor, code_tree, frozen, has_ref, rev
from .reviews import (
    RULING_WAITS,
    converge_item,
    converge_open,
    landing_gaps,
    newest_read,
    required_probes,
    ruling_waits,
    task_gaps,
)
from .state import branches, joined_text, release_of
from .worker import drains, light_slots, light_weight

KINDS = (
    "converge",
    "merge",
    "land",
    "review",
    "finish",
    "answer",
    "park",
    "resume",
    "joined",
    "start",
    "unpark",
    "slots",
)  # within a quest


def repeat_seconds() -> float:
    """How long an item the lead leaves undone waits before a wait fires it again."""
    return float(os.environ.get("CAMPAIGN_TODO_REPEAT", "1800"))


def item(kind: str, quest: str, text: str, cmd: str, key: str = "", *, mail: bool = True) -> Json:
    """MAIL false: status or advice the list shows, which mails no one (each mail wakes the lead)."""
    return {"key": key or f"{kind} {quest}", "kind": kind, "quest": quest, "text": text, "cmd": cmd, "mail": mail}


def first_command(gaps: list[str], fallback: str) -> str:
    """The command the first gap names (`campaign ...`), else FALLBACK."""
    for gap in gaps:
        if m := re.search(r"`(campaign [^`]+)`", gap):
            return m.group(1)
    return fallback


def round_at_head(c: Campaign, k: str, p: Json, jobs: list[Json]) -> bool:
    """Whether quest K's round exists at its head: a State that queues it (`ready`: evidence round,
    waiting on jobs or ready for review) set at the head, and a job tagged for it, or a gate check of
    it, submitted since that State; a reused job was submitted before, so it does not count. In one
    repository "since" is by ancestry (the job ran at code that holds the State's commit), across two
    by time. Only then is it worth a review."""
    repo = c.repo(p)
    _, states, found = journal_states(c, p, k, p["branch"])
    if not set_at_head(states, found) or not ready(states[0][1]):
        return False
    since, setter = states[0][0], states[0][2]
    for at, state, commit in states[1:]:  # the oldest State of the run that ended the round
        if not ready(state):
            break
        since, setter = at, commit
    mine = c.in_home(repo)

    def after(j: Json) -> bool:
        commit = j["spec"].get("commit") or ""
        if mine:
            return bool(commit) and ancestor(repo, setter, commit)
        return float(j["spec"].get("submitted") or 0) >= since

    check = re.compile(rf"{re.escape(k)} (?:deferred )?check ")
    jobs = [j for j in quest_jobs(jobs, c.ident, k) if j.get("tags") or check.match(j["spec"].get("what", ""))]
    return any(after(j) for j in jobs)


def under_review(c: Campaign, k: str, p: Json) -> bool:
    """Whether a review of quest K is under way: K is in review and a lens it owes has no verdict at its
    code yet (the newest round's Commit has another code tree than the branch head's, or no verdict)."""
    if p["status"] != "review":
        return False
    repo = c.repo(p)
    tree = code_tree(repo, rev(repo, p["branch"]))

    def verdict_at(lens: str) -> bool:
        r = newest_read(c, k, lens)
        if not r or r["verdict"] not in ("APPROVE", "CHANGES", "REJECT") or not r["commit"]:
            return False
        sha = git(repo, "rev-parse", "--verify", "-q", f"{r['commit']}^{{commit}}", check=False).strip()
        return bool(sha) and code_tree(repo, sha) == tree

    return not all(verdict_at(lens) for lens in p["lenses"])


STALE_DAYS = 7  # an owner park older than this is listed first, as waiting on the owner


def ruled(c: Campaign, k: str, p: Json, jobs: list[Json]) -> Json:
    """Quest K's converge item once the lead ruled: what is left is a design review of the ruling's
    round. A status (it mails no one) while that review is under way (status review), while K's jobs
    run or before a round is at K's head; a review to-do once K is active with a round at its head."""
    wait = f"campaign status {k}"
    live = [j["id"] for j in quest_jobs(jobs, c.ident, k) if j["state"].get("state") in ("queued", "running")]
    if p["status"] != "active":
        return item("converge", k, f"converge {k}: {RULING_WAITS}; its design review is under way", wait, mail=False)
    if live:
        text = f"converge {k}: {RULING_WAITS}; its design review waits on {plural(len(live), 'job')}: {' '.join(live)}"
        return item("converge", k, text, f"campaign wait {' '.join(live)}", mail=False)
    if not round_at_head(c, k, p, jobs):
        text = f"converge {k}: {RULING_WAITS}; its design review waits on a round at its head"
        return item("converge", k, text, wait, mail=False)
    text = f"review {k}: {RULING_WAITS}; its jobs ended: launch its design review"
    return item("review", k, text, f"campaign set {k} status=review")


def owner_parks(c: Campaign, now: float | None = None) -> list[Json]:
    """The quests parked until owner, oldest first: quest, question, age in days, `answered` (the
    decisions citing its question id: the park is over) and `maybe` (for a quoted question, the
    decisions since it was parked that name the quest: answered?)."""
    now = time.time() if now is None else now
    rows = decision_rows(c)
    out: list[Json] = []
    for k, p in c.quests.items():
        if p["status"] != "blocked" or "owner" not in p.get("until", []):
            continue
        since = str(p.get("parked") or p.get("updated") or "")
        age = (now - stamp_time(since)) / 86400 if since else 0.0
        question = str(p.get("question", ""))
        answered = question_answers(c, p)
        maybe: list[str] = []
        if question and not is_question_id(question):
            names = re.compile(rf"(?<![\w-]){re.escape(k)}(?![\w-])")
            maybe = [d for d, day, text in rows if day >= since[:10] and names.search(text)]
        out.append({"quest": k, "question": question, "days": round(age, 1), "answered": answered, "maybe": maybe})
    return sorted(out, key=lambda x: -x["days"])


def todo(c: Campaign, jobs: list[Json], gaps: dict[str, list[str]] | None = None) -> Json:
    """The list ("items", critical path first) and what the quests in flight are doing ("flight":
    worked on, waiting on a job, CI or a landing, needing the lead). GAPS are the landing gaps
    status already has, by quest; the others are asked here."""
    gaps = gaps or {}
    o = overview(c)
    doing = activity(c, jobs)
    items: list[Json] = [item("start", k, f"start {k}: launchable", f"campaign start {k}") for k in o["launchable"]]
    seen = f"campaign config release={','.join(release_of(c))}"  # the lead re-sets the release it saw
    for k, p in c.quests.items():
        if (cause := p.get("joined")) and not cause.get("seen") and p["status"] != "dropped":
            items.append(item("joined", k, f"release grew by {k}: {joined_text(cause)}", seen))
    owner = owner_parks(c)
    for k, p in c.quests.items():
        if met := park_met(c, p):
            back = "active" if p.get("branch") else "planned"
            items.append(item("unpark", k, f"unpark {k}: {met}", f"campaign set {k} status={back}"))
    for k, p in c.quests.items():
        repo = c.repo(p)
        if p["status"] not in ("active", "review") or not p.get("branch") or not has_ref(repo, p["branch"]):
            continue
        if text := converge_open(c, k, jobs):
            if ruling_waits(c, k) and not converge_item(c, k, jobs, ruling=False)[0]:  # the lead ruled
                items.append(ruled(c, k, p, jobs))
            elif under_review(c, k, p):  # a lens it owes has no verdict at its code yet
                why = text.partition(". Stop fixing")[0]
                items.append(item("converge", k, f"{why}; review under way", f"campaign status {k}", mail=False))
            else:
                items.append(item("converge", k, text, f"campaign converge {k} --ruling TEXT"))
            continue
        for task, t in sorted(p.get("tasks", {}).items()):
            name = f"{k}--{task}"
            if t.get("merged") or t.get("status") == "dropped" or doing.get(name, ("",))[0] == "held":
                continue
            if not task_gaps(c, k, task, jobs):
                merge = f"campaign task merge {k} {task}"
                items.append(item("merge", k, f"merge {k}'s task {task}: its jobs passed", merge, f"merge {name}"))
            elif doing.get(name, ("",))[0] == "lead":
                why = doing[name][1]
                items.append(
                    item("resume", k, f"resume {k}'s task {task}: {why}", f"campaign status {k}", f"resume {name}")
                )
        if doing.get(k, ("",))[0] == "held":  # its State waits on a live job or run: nothing to do yet
            continue
        missing = gaps[k] if k in gaps else landing_gaps(c, k, rev(repo, p["branch"]), final=True, ci=True, jobs=jobs)
        state, hold = committed_state(c, k), iterating(c, k)  # the one State decision, as the hold reads it
        if not missing:
            items.append(item("land", k, f"land {k}: nothing keeps it from landing", f"campaign land {k}"))
        elif p["status"] == "active" and not hold and p["lenses"] and round_at_head(c, k, p, jobs):
            live = [j["id"] for j in quest_jobs(jobs, c.ident, k) if j["state"].get("state") in ("queued", "running")]
            probes = [f"{lens}: {x}" for lens in p["lenses"] if (x := required_probes(c, k, lens))]
            text = f"review {k}: its journal says {state}; then launch its {' and '.join(p['lenses'])} review"
            text += f"; required probes, the last round's Not run: {'; '.join(probes)}" if probes else ""
            if live:  # a review reads finished evidence: status until the jobs end, then the to-do
                text = f"review {k}: review waits on {plural(len(live), 'job')}: {' '.join(live)}"
                items.append(item("review", k, text, f"campaign wait {' '.join(live)}", mail=False))
            else:
                items.append(item("review", k, text, f"campaign set {k} status=review"))
        elif doing.get(k, ("",))[0] == "lead":
            why = doing[k][1]
            asks = READY.match(state) or state.lower().startswith(ROUND)  # it says ready, or opened a round
            if asks and hold:  # and the hold keeps its round open
                items.append(item("resume", k, f"resume {k}: {hold}", f"campaign status {k}"))
            elif asks:
                items.append(
                    item(
                        "finish",
                        k,
                        f"finish {k}: {why}; to land: {missing[0]}",
                        first_command(missing, f"campaign status {k}"),
                    )
                )
            elif why.startswith("its journal waits on the lead"):
                items.append(item("answer", k, f"answer {k}: {why}", f"campaign status {k}"))
            elif why.startswith("its journal waits on the owner"):
                park = f"campaign set {k} status=blocked until=owner question=TEXT reason=owner"
                items.append(item("park", k, f"park {k}: {why}", park))
            else:
                items.append(item("resume", k, f"resume {k}: {why}", f"campaign status {k}"))
    if slots := idle_slots(jobs):
        free, total = slots
        if hunt := hunt_open(c):
            text = (
                f"fill {free} of {plural(total, 'light slot')} idle with {plural(hunt, 'hunt row')} open: an "
                "exploration batch (references/assignments/exploration.md), or --priority -1 work"
            )
            items.append(item("slots", "", text, "campaign new ID --title T --hunt WORDS", "slots", mail=False))
    # a quest whose review is under way is its reviewer's: no resume of its own (its tasks' still are)
    items = [
        x for x in items if x["key"] != f"resume {x['quest']}" or not under_review(c, x["quest"], c.quests[x["quest"]])
    ]
    shut = closed(c, jobs)
    closing = [x for x in items if x["key"] in shut]
    items = [x for x in items if x["key"] not in shut]
    order = critical_path(c)
    items.sort(key=lambda x: (*order(x["quest"]), KINDS.index(x["kind"])) if x["quest"] else (1 << 30, 0, 0, 0))
    kinds = {"working": ("working",), "waiting": ("waiting", "held"), "lead": ("lead",)}
    flight = {s: sorted(k for k, (x, _) in doing.items() if x in kinds[s] and "--" not in k) for s in kinds}
    return {"items": items, "flight": flight, "closed": closing, "owner": owner}


def stamp(c: Campaign, pid: str, jobs: list[Json]) -> str:
    """Where quest PID stands: its status, then each of its branches' (its own and its tasks') committed
    journal State and code tree (`code_tree`: without .campaign/), then a tab before each of its
    waiters' failures (`failures`); "" before it starts. A closed item stays closed while these hold
    and no new failure shows (`closed`): a journal edit that keeps its State, or a branch move that
    keeps its code, moves nothing."""
    p = c.quests.get(pid)
    if p is None or not branches(c, pid):  # a quest not started has no branch to move: nothing stays closed
        return ""
    heads, repo = [p["status"]], c.repo(p)
    for name, branch, _, _ in branches(c, pid):
        heads.append(committed_state(c, pid, name.partition("--")[2]).replace("\t", " "))
        heads.append(code_tree(repo, rev(repo, branch)) if has_ref(repo, branch) else "-")
    return "\t".join([" ".join(heads), *(x for x in waiter_outcomes(c, pid, jobs) if failure(x))])


JOB_FAILED = ("failed", "timeout", "interrupted", "skipped", "corrupt")  # ended without passing, not by choice
RUN_PASSED = ("completed: success", "completed: skipped", "completed: neutral")


def failure(outcome: str) -> bool:
    """Whether a waiter's OUTCOME (`waiter_outcomes`: "WHAT SAID", SAID "live" while it runs) is a
    failure: a job ended failed or skipped (a job it runs after did not succeed), a run completed
    without passing, the head's CI with a gate not passed. A cancelled job is the lead's or its
    contributor's choice, not a failure."""
    if outcome.endswith(" live"):
        return False
    if outcome.startswith("job "):
        return outcome.split(" ", 2)[-1] in JOB_FAILED
    if outcome.startswith("CI run "):
        said = outcome.split(" ", 3)[-1]
        return said.startswith("completed: ") and not said.startswith(RUN_PASSED)
    said = outcome[len("CI at its head ") :] if outcome.startswith("CI at its head ") else ""
    return any(not x.startswith("success") for x in said.split("; ") if x)


def place(stamp: str) -> str:
    """A `stamp`'s status, States and code trees."""
    return stamp.partition("\t")[0]


def failures(stamp: str) -> set[str]:
    """A `stamp`'s waiter failures, each with its run's attempt or job's id: a rerun failing is new."""
    return set(stamp.split("\t")[1:])


def closed_mail(c: Campaign) -> set[str]:
    """The tokens of the to-do mails the lead closed (`message --close` keeps a message whole; one
    the tool settled keeps only its id)."""
    return {
        str(m["settles"]["todo"])
        for m in c.state.get("messages", [])
        if m.get("closed") and isinstance(m.get("settles"), dict) and m["settles"].get("todo")
    }


def closed(c: Campaign, jobs: list[Json]) -> set[str]:
    """The items the lead closed: the keys a to-do mail the lead closed carried when it went out,
    while their quest stands at the status, States and code trees it stood at then (`place`) and no waiter failed
    since (`failures`): an evidence job passing keeps a close, a rerun failing reopens it."""
    tokens = closed_mail(c)
    sent = dict((todo_mail(c).get(c.ident) or {}).get("items") or {})
    stamps: dict[str, str] = {}
    out: set[str] = set()
    for k, v in sent.items():
        if isinstance(v, dict) and v.get("token") in tokens and v.get("stamp"):
            pid = str(v.get("quest"))
            if pid not in stamps:
                stamps[pid] = stamp(c, pid, jobs)
            now = stamps[pid]
            if place(v["stamp"]) == place(now) and failures(now) <= failures(v["stamp"]):
                out.add(str(k))
    return out


def idle_slots(jobs: list[Json]) -> tuple[int, int] | None:
    """(free, all) light slots when at least half idle and nothing is queued or draining the machine
    (`drains`: an exclusive job, or a strict one that can't have cores of its own)."""
    if any(j["state"].get("state") == "queued" for j in jobs):
        return None
    running = [j for j in jobs if j["state"].get("state") == "running"]
    if any(drains(j) for j in running):
        return None
    total = light_slots()
    used = sum(light_weight(j, {}) for j in running if j["spec"].get("level", "light") == "light")
    free = total - used
    return (free, total) if free >= max(1, total // 2) else None


SHOWN = 10  # items a wait or brief prints; status prints them all


def owner_lines(title: str, parks: list[Json]) -> list[str]:
    """Owner parks as brief lists them, oldest first ("answered? D12" names decisions that may answer it)."""
    if not parks:
        return []
    lines = [f"{title}, oldest first:"]
    for x in parks:
        maybe = f" (answered? {', '.join(x['maybe'])})" if x["maybe"] else ""
        lines.append(
            f"  {x['quest']}, {x['days']:g} days: {x['question'] or 'no question: set one with question='}{maybe}"
        )
    return lines


def todo_lines(t: Json, shown: int | None = SHOWN) -> list[str]:
    """The list as status, brief and wait print it, its first SHOWN items (all with None); "wait
    again after this" only when it is empty."""
    f = t["flight"]
    counts = [f"{len(f['working'])} worked on", f"{len(f['waiting'])} waiting on jobs, CI or a landing"]
    counts.append(f"{len(f['lead'])} needing the lead")
    head = f"in flight: {', '.join(counts)}"
    asked = [x for x in t.get("owner") or [] if not x["answered"]]
    waits = [x for x in asked if x["question"] and x["days"] > STALE_DAYS]
    quiet = [x for x in asked if x not in waits]
    owner = owner_lines("waiting on the owner", waits) + owner_lines("parked on the owner", quiet)
    if shut := [str(x["key"]) for x in t.get("closed") or []]:
        head += f"; {plural(len(shut), 'item')} closed until the quest moves ({', '.join(shut)})"
    if not t["items"]:
        return [*owner, f"{head}; the lead has nothing to do: wait again after this"]
    lines = [*owner, f"to do, critical path first ({head}):"]
    lines += [f"todo: {x['text']}: `{x['cmd']}`" for x in t["items"][:shown]]
    if shown is not None and len(t["items"]) > shown:
        lines.append(f"todo: and {len(t['items']) - shown} more: `campaign status`")
    return lines


def mail_every() -> float:
    """Seconds between two looks of the worker at one campaign's to-do."""
    return float(os.environ.get("CAMPAIGN_TODO_MAIL", "300"))


def escalate_after() -> float:
    """Seconds after its first send that an undone item is the owner's to see."""
    return float(os.environ.get("CAMPAIGN_TODO_ESCALATE", "7200"))


PARK = "or park it with a reason"
DEMANDS = {
    "joined": "or take it out of the release (`campaign set ID milestone=`)",
    "start": PARK,
    "unpark": "or park it again with a reason",
    "resume": PARK,
    "answer": PARK,
}


def jobs_note(state: str, jobs: list[Json], now: float) -> str:
    """What the jobs a journal waits on did ("its journal waits on jobs A and B, which passed 52 h
    ago"), or "" unless it names jobs that all ended."""
    ids = list(dict.fromkeys(JOB_ID.findall(state)))
    known = {j["id"].removeprefix("job-"): j for j in jobs}
    ended = [known[x]["state"] for x in ids if x in known and known[x]["state"].get("ended")]
    if not ids or not ended or len(ended) < len(ids):
        return ""
    states = {str(x.get("state")) for x in ended}
    how = "passed" if states == {"done"} else "ended (" + ", ".join(sorted(states)) + ")"
    names = " and ".join(ids) if len(ids) < 3 else f"{', '.join(ids[:-1])} and {ids[-1]}"
    note = f"its journal waits on jobs {names}, which {how} {duration(now - max(float(x['ended']) for x in ended))} ago"
    cancels = {x: known[x]["state"].get("note") for x in ids if known[x]["state"].get("state") == "cancelled"}
    if why := [f"{x} ({n})" for x, n in cancels.items() if n]:  # the worker's cancels give their reason
        note += f"; {plural(len(why), 'job')} cancelled: {', '.join(why)}"
    if unmeasured := [x for x in ids if never_measured(known[x])]:
        note += f"; {' and '.join(unmeasured)}: its build failed, the measurement never ran"
    return note


def never_measured(job: Json) -> str:
    """Why a strict or exclusive job's measurement never ran ("" when it did, or the job measures
    nothing): its `--build` step failed, so its command never started."""
    build = job["state"].get("build") or {}
    if job["spec"].get("level") not in ("strict", "exclusive") or build.get("exit") in (None, 0):
        return ""
    return f"its build failed (exit {build['exit']})"


def mail_line(c: Campaign, x: Json, jobs: list[Json], age: float, now: float) -> str:
    """An item as the lead's mail says it: what, its evidence and age, then its command and what else
    the lead may do instead."""
    head, _, why = str(x["text"]).partition(": ")
    then = DEMANDS.get(x["kind"], "")
    p = c.quests.get(x["quest"], {})
    if x["kind"] in ("resume", "answer") and "--" not in x["key"] and p.get("branch"):
        journal = journal_text(c, x["quest"], p["branch"])
        state = state_of(journal)
        if JOB_WAIT.match(state) and (note := jobs_note(state, jobs, now)):
            why, then = note, f"read them, {PARK}"
        elif x["kind"] == "answer" and (ask := first_paragraph(section(journal, "Blocked on"), 300)):
            why, then = f"{why}; it asks: {ask}", f"answer it (`campaign message {x['quest']} TEXT`), {PARK}"
    listed = "new" if age < 60 else f"listed {duration(age)}"
    return f"todo: {head} ({why}; {listed}): `{x['cmd']}`" + (f", {then}" if then else "")


def pill_key(c: Campaign) -> str:
    """The lead's sidebar pill for its undone to-do: quest ids hold no "--", so no quest's pill is it."""
    return f"campaign-{c.name}--todo"


AGE = re.compile(r"\b\d+(?:\.\d+)? (?=[a-z])")  # "45 min", "2 h", "3 jobs": an age or a count


def said(x: Json) -> str:
    """What an item asks of the lead, its gap and command, without the ages and counts that change
    while it stands."""
    return f"{AGE.sub('# ', str(x['text']))}: `{x['cmd']}`"


def lasts(c: Campaign, record: Json, tokens: set[str]) -> bool:
    """Whether a mailed item's RECORD is kept while its item is absent from the list: the lead closed
    its mail (TOKENS) and its quest is still in flight, so its stamp alone says when the close ends,
    whenever the worker looks."""
    p = c.quests.get(str(record.get("quest")))
    return bool(record.get("stamp")) and record.get("token") in tokens and p is not None and p["status"] in FLIGHT


def mail_todo(c: Campaign, jobs: list[Json], now: float, workspace: str) -> bool:
    """One look at C's to-do (`mail_pass`), one process at a time, on C's state as it stands once the
    lock is held: a look that read it before another's mail or the lead's close never acts on it. The
    look holds C's move gate (`sending`) from before its record to its message, asked without waiting:
    during `campaign migrate` it raises `Busy` with nothing recorded, and the next one looks again."""
    with sending(c.home, c.name, 0) as here, open(todo_mail_file(here).with_suffix(".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        pending, sent = mail_pass(Campaign(here.home, here.name), jobs, now, workspace)
    if sent:
        announce(here, *sent, "the lead")  # the wake is the notice
    return pending


def mail_pass(c: Campaign, jobs: list[Json], now: float, workspace: str) -> tuple[bool, tuple[Path, Json] | None]:
    """One look at C's to-do for its live lead, whose cmux workspace is WORKSPACE: when an item is new
    or was last sent `repeat_seconds` ago, or the list differs from the one last sent (an item came
    or left, or its gap or command changed: `said`), every item goes in one message, critical path
    first, that replaces the one before (`settled`); an item first sent `escalate_after` ago and
    undone is told to the owner once, and draws a pill in the lead's workspace while one is.
    Recorded, with when each item was first and last sent and what was sent, in `todo_mail_file`.
    True while the list holds items, and the message it left (`put`: the caller holds the gate)."""
    records = todo_mail(c)
    rec: Json = dict(records.get(c.ident) or {})
    forget_ci()  # CI that was running may have finished
    with frozen():
        listed = todo(c, jobs)
        items = [x for x in listed["items"] if x["mail"]]
        shut: list[Json] = listed["closed"]
        reopened = closed_mail(c)
        kept = {x["key"] for x in items}
        seen = {str(k): dict(v) for k, v in dict(rec.get("items") or {}).items() if k in kept or lasts(c, v, reopened)}
        for x in items:  # back after the lead closed it: its quest moved (`closed`), so it is new
            if seen.get(x["key"], {}).get("stamp") and seen[x["key"]].get("token") in reopened:
                seen[x["key"]] = {"first": now}
        repeat = repeat_seconds()
        text = ""
        asks = {x["key"]: said(x) for x in items}
        due = any(now - float(seen.get(x["key"], {}).get("sent", float("-inf"))) >= repeat for x in items)
        token = secrets.token_hex(4)
        if items and (due or asks != rec.get("sent")):
            for x in items:  # what the lead closes, with the message, is the quest as it stood when sent
                seen.setdefault(x["key"], {"first": now}).update(sent=now, token=token, quest=x["quest"])
                seen[x["key"]]["stamp"] = stamp(c, x["quest"], jobs)
            lines = [mail_line(c, x, jobs, now - float(seen[x["key"]]["first"]), now) for x in items]
            text = "to do, critical path first:\n" + "\n".join(lines)
    if text or not items:  # recorded before the message: its own token must not settle it
        rec["token"] = token if text else ""
        rec["sent"] = asks
    rec.update(looked=now, items=seen)
    late = [x for x in [*items, *shut] if now - float(seen[x["key"]]["first"]) >= escalate_after()]
    if fresh := [x for x in late if not seen[x["key"]].get("escalated")]:
        for x in fresh:
            seen[x["key"]]["escalated"] = True
        heads = ", ".join(str(x["text"]).partition(": ")[0] for x in late)
        body = f"{c.name}: {plural(len(late), 'item')} untouched {duration(escalate_after())}+: {heads}"
        report.notify(f"campaign: {c.name}'s lead leaves its to-do undone", body, workspace=workspace)
    oldest = max((now - float(seen[x["key"]]["first"]) for x in late), default=0.0)
    want = f"🚨 {len(items) + len(shut)} to do, oldest {duration(oldest)}" if late else ""
    drawn: Json = dict(rec.get("pill") or {})
    if drawn and (not want or drawn.get("workspace") != workspace):
        report.unstatus(pill_key(c), str(drawn["workspace"]))
        drawn = {}
    if want and drawn.get("value") != want:
        report.status(pill_key(c), want, workspace=workspace)
        drawn = {"workspace": workspace, "value": want}
    rec["pill"] = drawn
    records[c.ident] = rec
    atomic_write(todo_mail_file(c), json.dumps(records, indent=2) + "\n")
    return bool(items), put(c, "", text, "campaign", settles={"todo": rec["token"]}) if text else None


SCAN = 30.0  # seconds between the worker's looks at which campaign's to-do is due
_scanned: list[Json] = [{"at": float("-inf"), "pending": False}]
_failed: dict[str, float] = {}  # campaign ident -> when its look last failed, waited out like a look


def lead_todo(jobs: list[Json], now: float) -> bool:
    """The worker's tick: at most every SCAN seconds, looks at the registered campaign longest
    unlooked whose recorded lead cmux lists, once `mail_every` passed for it (`mail_todo`); a
    campaign with no recorded lead is skipped unread, and one whose records are moving is passed over
    for the next longest unlooked, in the same tick. True while cmux lists a recorded lead: the worker
    stays to mail it."""
    last = _scanned[0]
    if now - float(last["at"]) < SCAN:
        return bool(last["pending"])
    led: list[tuple[str, Path, str]] = []
    for name, there in registered().items():
        if lead := recorded_lead(name):
            led.append((name, there.parents[1], lead))
    spaces = surface_spaces() if led else None
    due: list[tuple[float, Campaign, str]] = []
    live = [(name, home, lead) for name, home, lead in led if spaces is not None and lead in spaces]
    for name, home, lead in live:  # without a live lead, the items wait for the next one
        try:
            with sending(home, name, 0) as c:  # read under its gate, as every look: a moving one is passed over
                rec = todo_mail(c).get(c.ident) or {}
        except (Busy, CampaignError, OSError):
            continue
        looked = max(float(rec.get("looked", float("-inf"))), _failed.get(c.ident, float("-inf")))
        if now - looked >= mail_every():
            due.append((looked, c, spaces[lead] if spaces else ""))
    due.sort(key=lambda d: d[0])
    while due:  # one look a tick
        _, c, workspace = due.pop(0)
        try:
            mail_todo(c, jobs, now, workspace)
        except Busy:  # its records are moving: the next campaign now, this one at a later scan
            continue
        except Exception as e:  # a campaign the worker cannot read never stops its queue
            _failed[c.ident] = now
            print(f"campaign: the to-do of {c.name} failed: {e}", file=sys.stderr)
        break
    _scanned[0] = {"at": now - SCAN if due else now, "pending": bool(live)}  # the rest, next tick
    return bool(live)
