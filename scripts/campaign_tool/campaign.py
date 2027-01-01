"""The Campaign: its state loaded and saved by the one writer, the overview and the sidebar it draws."""

from __future__ import annotations

import contextlib
import functools
import json
import os
import re
import sys
import time
from collections.abc import Callable, Collection, Generator
from pathlib import Path

import report

from .ci import ci_stuck, ci_waiting, head_ci, run_status, waiter_ended
from .core import (
    FAILED,
    FLIGHT,
    STATUSES,
    TERMINAL,
    UNDOING,
    CampaignError,
    Json,
    atomic_write,
    die,
    git,
    git_ok,
    plural,
    read_json,
    registered,
    section,
    stamp,
    stamp_time,
    table_cells,
    write_json,
)
from .evidence import JOB_ID
from .jobs import all_jobs, quest_jobs
from .journals import decisions, journal_place, journal_text, milestone_groups, state_of
from .mail import inbox, recorded_lead, settle_mail
from .repo import (
    ancestor,
    code_tree,
    common_dir,
    frozen,
    has_ref,
    locked,
    main_branch,
    on_commits,
    rev,
    same_repo,
    toplevel,
)
from .state import (
    branches,
    clashes,
    cycles,
    follow,
    foreign,
    locate,
    offered,
    records_home,
    register,
    select,
    unstarted_waits,
    validate,
    write_pointer,
)


def find_campaign(cwd: Path) -> Campaign:
    home, pinned, _ = locate(cwd)
    return Campaign(home, os.environ.get("CAMPAIGN") or pinned)


class Campaign:
    def __init__(self, home: Path, name: str = "") -> None:
        self.home = home
        self.name, self.meta = select(home, name)
        self.path = home / self.meta / "state.json"
        data = read_json(self.path)
        if data is None:
            die(f"{self.path} does not exist")
        gone = data.get("migrated") if isinstance(data.get("migrated"), dict) else {}
        if False and gone.get("step") in UNDOING:  # `campaign migrate --undo` gave the records back: no command works on its copy
            how = "are back in" if gone["step"] == "undone" else "are on their way back to"
            die(
                f"{self.name}'s records {how} {gone.get('from')} (`campaign migrate --undo` there); {home} keeps a copy"
            )
        self.migrated = migrate_parks(data)
        self.closing: list[Path] = []  # message files the next save removes, once the state records them
        errors = validate(data)
        if errors:
            die("state.json is invalid:\n  " + "\n  ".join(errors))
        self.state: Json = data

    @functools.cached_property
    def ident(self) -> str:
        """How jobs and wait records name this campaign: its directory, or where it was before it moved."""
        return self.state.get("ident") or str(self.home / self.meta)

    @property
    def quests(self) -> dict[str, Json]:
        return self.state["quests"]

    def quest(self, pid: str) -> Json:
        if pid not in self.quests:
            die(f"no quest {pid}")
        return self.quests[pid]

    def quest_file(self, pid: str) -> str:
        path = self.home / self.meta / "quests" / f"{pid}.md"
        return path.read_text() if path.exists() else ""

    def repo(self, p: Json) -> Path:
        return resolved(self.home / p["repo"])

    def code(self) -> Path:
        """The default repository: `new`'s --repo, and the one the unsuffixed suite and pin_check name."""
        return resolved(self.home / (self.state.get("code") or "."))

    def in_home(self, repo: Path) -> bool:
        """Whether REPO is the records' repository: a quest's code there carries its journal on its branch."""
        return same_repo(repo, self.home)

    @property
    def apart(self) -> bool:
        """Whether the records live apart from the code: `code` names another repository than the home's."""
        return not self.in_home(self.code())

    def point(self, there: bool = True) -> None:
        """Names this home (or, not THERE, drops it) in the code repository's common git directory, where
        `locate` reads it from the code's checkouts."""
        shared = common_dir(self.code())
        if shared and self.apart:
            write_pointer(Path(shared), self.name, self.home if there else None)

    def lead_places(self) -> list[Path]:
        """Where the lead works, resolved: the home, and the code's main checkout when the records are
        apart from it (both write)."""
        return list(dict.fromkeys(p.resolve() for p in (self.home, self.code())))

    def lead_place(self, path: Path) -> bool:
        """Whether PATH is in one of the lead's places."""
        return any(path.resolve().is_relative_to(p) for p in self.lead_places())

    def met(self, dep: str) -> bool:
        """The dependency holds nothing back: its quest (through drops) landed, or was dropped with
        no successor."""
        _, q = follow(self, dep)
        return q is not None and q.get("status") in ("landed", "dropped")

    def save(self, message: str, extra: tuple[str, ...] = ()) -> None:
        errors = validate(self.state)
        if errors:
            die("refusing to write invalid state:\n  " + "\n  ".join(errors))
        closed = settle_mail(self)
        write_json(self.path, self.state)
        for f in closed:
            f.unlink(missing_ok=True)
        register(self.state["campaign"], self.home)
        self.point()
        sidebar(self)
        if os.environ.get("CAMPAIGN_NO_COMMIT") == "1":
            return
        paths = [f"{self.meta}/state.json", *extra]
        git(self.home, "add", "--", *paths)
        if git_ok(self.home, "diff", "--cached", "--quiet", "--", *paths):
            return
        git(self.home, "commit", "-q", "-m", message, "--", *paths)


@functools.lru_cache(maxsize=1 << 10)
def resolved(path: Path) -> Path:
    """PATH resolved once per command: a quest's repository, asked for many times."""
    return path.resolve()


def in_flight(counts: dict[str, int]) -> str:
    """ "2 in flight (1 active, 1 blocked)": the quests started and not landed, by stage."""
    stages = [f"{counts[s]} {'in review' if s == 'review' else s}" for s in FLIGHT if counts[s]]
    return f"{sum(counts[s] for s in FLIGHT)} in flight" + (f" ({', '.join(stages)})" if stages else "")


def unattended(c: Campaign, jobs: list[Json]) -> list[str]:
    """The quests and tasks nothing moves unless the lead does (`activity`), by name."""
    return sorted(k for k, (kind, _) in activity(c, jobs).items() if kind == "lead")


def activity(c: Campaign, jobs: list[Json]) -> dict[str, tuple[str, str]]:
    """What moves each active or in-review quest, and each of its tasks (QUEST--TASK): "held" (its
    State waits on jobs or CI, and a waiter it has is live (`waiters`, `waiting`): no item until each
    ends), "working" (its journal or a task's changed within CAMPAIGN_IDLE
    seconds, an hour, or a file left changed in its worktrees within it, or a commit since its
    last job ended: a contributor at work), "waiting" (only a live waiter moves it: a job of its, or
    one its State names, queued or running, or CI running at its head; or it says ready and only a
    dependency not yet landed holds it, since `after` orders the landing, never the work) or "lead"
    (nothing moves it unless the lead does: a journal that says it waits on the lead, whatever runs,
    unless the lead answered it (`lead_answer`): then "waiting" on its contributor, the lead's again
    once that answer stays unread past CAMPAIGN_IDLE; else, with no waiter, one that waits on the
    owner (the lead parks it), one that says it waits on jobs or CI (they ended, or one is queued or
    unanswered past QUEUE_LIMIT, and nothing changed since) or one untouched), each with why."""
    live = [
        j for j in jobs if j["spec"].get("campaign") == c.ident and j["state"].get("state") in ("queued", "running")
    ]
    busy = {str(j["spec"].get("quest")) + (f"--{j['spec']['task']}" if j["spec"].get("task") else "") for j in live}
    quiet_for = float(os.environ.get("CAMPAIGN_IDLE", "3600"))
    out: dict[str, tuple[str, str]] = {}
    for k, p in c.quests.items():
        if p["status"] not in ("active", "review"):
            continue
        names = [x for x, _, _, _ in branches(c, k)] or [k]
        for name, branch, _, _ in branches(c, k) or [(k, p.get("branch", ""), "", "")]:
            state = state_of(journal_text(c, name, branch))
            if LEAD_WAIT.match(state):
                told = lead_answer(c, k, branch) if name == k else None
                if told is None:
                    out[name] = ("lead", f"its journal waits on the lead: {state}")
                elif time.time() - stamp_time(str(told["at"])) < quiet_for:
                    out[name] = ("waiting", f"{told['id']} answers it: {state}")
                else:
                    out[name] = ("lead", f"{told['id']} answers it, unread since {told['at']}: {state}")
                continue
            age = min(journal_age(c, x) for x in (names if name == k else [name]))  # a task at work moves its quest
            own = name in busy or (name == k and any(b.startswith(f"{k}--") for b in busy))
            ci = name == k and ci_waiting(c, p)
            waits, stuck = waiting(waiters(c, p, name, state, jobs))
            if JOB_WAIT.match(state) and waits:
                out[name] = ("held", f"its State waits on {', '.join(waits)}")
            elif own or waits or ci:
                out[name] = ("working" if age < quiet_for else "waiting", state)
            elif OWNER_WAIT.search(state):
                out[name] = ("lead", f"its journal waits on the owner: {state}")
            elif touched(c, name, branch, jobs, quiet_for):
                out[name] = ("working", state)
            elif JOB_WAIT.match(state) and stuck:
                out[name] = ("lead", ", ".join(stuck))
            elif name == k and (since := ci_stuck(c, p)):
                out[name] = ("lead", f"CI queued since {since} (stuck?)")
            elif JOB_WAIT.match(state):
                out[name] = ("lead", f"its jobs ended: {state}")
            elif age < quiet_for:
                out[name] = ("working", state)
            elif name == k and READY.match(state) and not all(c.met(d) for d in [*p["needs"], *p["after"]]):
                out[name] = ("waiting", state)
            else:
                out[name] = ("lead", f"nothing moved it for {duration(age)}: {state}")
    return out


SHORT_ID = re.compile(r"(?<![\w-])\d{6}-[0-9a-f]{6}(?![\w-])")  # a job id without its day: 023744-aa9d79
CI_RUNS = re.compile(r"\b(?:CI(?: runs?)?|runs?)((?:[\s,]+(?:and\s+)?#?\d{8,}(?:\s*\([^)]*\))?)+)", re.I)
HEAD_CI = re.compile(r"\bCI\b")


def named_waiters(state: str) -> tuple[list[str], list[str], list[str]]:
    """The whole job ids, the job ids without their day and the CI run ids a journal STATE names."""
    runs = (r for m in CI_RUNS.finditer(state) for r in re.findall(r"\d{8,}", m.group(1)))
    return (
        list(dict.fromkeys(JOB_ID.findall(state))),
        list(dict.fromkeys(SHORT_ID.findall(state))),
        list(dict.fromkeys(runs)),
    )


def waiters(c: Campaign, p: Json, name: str, state: str, jobs: list[Json]) -> dict[str, str]:
    """The waiters of NAME's (a quest's, or QUEST--TASK's) journal STATE, each with what the job store
    or GitHub says of it: each job it names, of any quest, task or campaign, whole or without its day
    (a job whose id ends so), and each rerun of one (a job with its `key`), "gone" once the store has
    none; each CI run it names (`CI run N`, `run N`, `CI N, M`, `run_status`); CI at the quest's head
    (`head_ci`) when it names CI with no run id; and, for a State that waits on jobs or CI and names
    none, the jobs tagged for NAME and CI at the head. The hold (`waiting`) and a close's stamp
    (`waiter_outcomes`) read this one list."""
    pid, _, task = name.partition("--")
    found = {j["id"]: j for j in jobs}
    whole, short, runs = named_waiters(state)
    ids = whole + [j for x in short for j in found if j.endswith(f"-{x}")]
    keys = {found[x]["spec"].get("key") for x in ids if x in found} - {None, ""}
    ids += [j["id"] for j in jobs if j["spec"].get("key") in keys]
    fallback = JOB_WAIT.match(state) and not (whole or short or runs or HEAD_CI.search(state))
    if fallback:
        ids += [
            j["id"]
            for j in jobs
            if j["spec"].get("campaign") == c.ident
            and j["spec"].get("quest") == pid
            and (not task or (j["spec"].get("task") or "") == task)
        ]
    out = {f"job {x}": str(found[x]["state"].get("state")) if x in found else "gone" for x in dict.fromkeys(ids)}
    out.update({f"CI run {run}": run_status(c.repo(p), run) for run in runs})
    if not task and (fallback or (HEAD_CI.search(state) and not runs)):
        out["CI at its head"] = head_ci(c, p)
    return out


def waiting(found: dict[str, str]) -> tuple[list[str], list[str]]:
    """The live waiters among FOUND (`waiters`) and those no clock moves, the lead's (a run queued past
    QUEUE_LIMIT, one gh cannot answer past it), each described."""
    live: list[str] = []
    lead: list[str] = []
    for what, said in found.items():
        if said.startswith("stuck since "):
            lead.append(f"{what} queued since {said[len('stuck since ') :]} (stuck?)")
        elif said.startswith("unanswered since "):
            since, _, why = said[len("unanswered since ") :].partition(": ")
            lead.append(f"{what}: gh cannot say ({why}) since {since}")
        elif said.startswith("unknown: "):
            live.append(f"{what} (gh cannot say yet: {said[len('unknown: ') :]})")
        elif not waiter_ended(what, said):
            live.append(f"{what} ({said})")
    return live, lead


def waiter_outcomes(c: Campaign, pid: str, jobs: list[Json]) -> list[str]:
    """What became of each waiter quest PID's and its tasks' States have (`waiters`), as a close's
    stamp keeps it: "live", or how it ended (a run's and the head CI's with their attempts)."""
    p = c.quests[pid]
    out: list[str] = []
    for name, branch, _, _ in branches(c, pid):
        found = waiters(c, p, name, state_of(journal_text(c, name, branch)), jobs)
        out += [f"{what} {said if waiter_ended(what, said) else 'live'}" for what, said in found.items()]
    return sorted(set(out))


def touched(c: Campaign, name: str, branch: str, jobs: list[Json], idle: float) -> bool:
    """Whether a contributor works on NAME (a quest, or QUEST--TASK) without a job: a file of its
    worktree or journal worktree changed and not committed (`newest_change`), or a commit on its
    branch, after its last job ended and within IDLE seconds."""
    pid, _, task = name.partition("--")
    p = c.quests[pid]
    record = p.get("tasks", {}).get(task, {}) if task else p
    now = time.time()
    ended = [
        float(j["state"]["ended"])
        for j in jobs
        if j["spec"].get("campaign") == c.ident
        and j["spec"].get("quest") == pid
        and (j["spec"].get("task") or "") == task
        and j["state"].get("ended")
    ]
    since = max(ended, default=float("-inf"))  # what a contributor left before its jobs ended is no work
    places = {c.home / x for x in (record.get("worktree"), record.get("journal")) if x}
    for place in places:
        if place.is_dir() and since < (change := newest_change(place)) and now - change < idle:
            return True
    if not ended or not branch or idle <= 0:
        return False
    heads = {(r, rev(r, branch)) for r in {c.repo(p), resolved(c.home)} if has_ref(r, branch)}
    last = max((commit_time(r, sha) for r, sha in heads), default=float("-inf"))
    return last > since and now - last < idle


def lead_answer(c: Campaign, pid: str, branch: str) -> Json | None:
    """The newest open message to quest PID left after its journal's last commit on BRANCH: the lead's
    answer to a journal that waits on it, its contributor's to read; None when there is none."""
    mail = inbox(c, pid)
    if not mail or not branch:
        return None
    path = f"{c.meta}/journal/{pid}.md"
    last = git(c.home, "log", "-1", "--format=%ct", branch, "--", path, check=False).strip()
    since = float(last) if last.isdigit() else float("-inf")
    return next((m for m in reversed(mail) if stamp_time(str(m["at"])) > since), None)


def commit_time(repo: Path, sha: str) -> float:
    """When commit SHA was made: asked of git once, then remembered (`on_commits`)."""
    stamp = on_commits(("ctime", str(repo), sha), lambda: git(repo, "log", "-1", "--format=%ct", sha, check=False))
    return float(stamp) if str(stamp).isdigit() else float("-inf")


def newest_change(worktree: Path) -> float:
    """When a file left changed or untracked in WORKTREE was last modified, .scratch/ aside (a job's
    or agent's scratch is no work): -inf when it is clean."""
    out = git(worktree, "status", "--porcelain=v2", "-z", "--untracked-files=all", "--ignore-submodules", check=False)
    entries, paths = iter(out.split("\0")), list[str]()
    for e in entries:
        kind, cut = e[:1], {"1": 8, "2": 9, "u": 10, "?": 1}.get(e[:1])
        if cut is not None and len(parts := e.split(" ", cut)) > cut and not parts[cut].startswith(".scratch/"):
            paths.append(parts[cut])
        if kind == "2":
            next(entries, None)  # a rename's original path
    newest = float("-inf")
    for rel in paths:
        with contextlib.suppress(OSError):
            newest = max(newest, (worktree / rel).stat().st_mtime)
    return newest


def duration(seconds: float) -> str:
    """ "45 min", "3 h": how long, for a person."""
    if seconds == float("inf"):
        return "ever"
    return f"{round(seconds / 60)} min" if seconds < 5400 else f"{round(seconds / 3600)} h"


def journal_age(c: Campaign, name: str) -> float:
    """Seconds since NAME's journal (a quest's, or QUEST--TASK's) last changed in its worktree, or was
    last committed on its branch."""
    wt = journal_place(c, name)
    path = wt / f"{c.meta}/journal/{name}.md" if wt else None
    if path is not None and path.exists():
        return time.time() - path.stat().st_mtime
    pid, _, task = name.partition("--")
    p = c.quests[pid]
    branch = str((p.get("tasks", {}).get(task, {}) if task else p).get("branch", ""))
    stamp = git(c.home, "log", "-1", "--format=%ct", branch, check=False).strip() if branch else ""
    return time.time() - float(stamp) if stamp.isdigit() else float("inf")


READY = re.compile(r"(?:ready|done|evidence round)\b", re.I)  # a State past its work: only landings move it
OWNER_WAIT = re.compile(r"\b(?:blocked on|waiting on|waits on|waiting for|waits for) (?:the )?owner\b", re.I)
LEAD_WAIT = re.compile(r"(?:blocked on|waiting on|waits on) (?:the )?(?:owner (?:and|or) (?:the )?)?lead\b", re.I)
JOB_WAIT = re.compile(r"(?:waiting on|waits on) (?:the )?(?:jobs?|ci|queue)\b", re.I)


def overview(c: Campaign) -> Json:
    """Counts by status, the launchable quests, the ready ones a file set holds, the hunt list's open
    rows, and the current milestone, among the map's in its order: the first with a quest in review
    or active, else with one ready to start, else not landed."""
    live = {k: p for k, p in c.quests.items() if p["status"] != "dropped"}
    counts = {s: sum(1 for p in live.values() if p["status"] == s) for s in STATUSES}
    ready = [k for k, p in live.items() if p["status"] == "planned" and not unstarted_waits(c, p)]
    held = {k: x for k in ready if (x := clashes(c, k))}
    groups = milestones(c, live)
    open_ = [(name, ids) for name, ids in groups if any(live[k]["status"] != "landed" for k in ids)]
    launchable = sorted((k for k in ready if k not in held and offered(c, live[k])), key=critical_path(c, live, groups))

    def first(test: Callable[[str], bool]) -> tuple[str, list[str]] | None:
        return next(((name, ids) for name, ids in open_ if any(test(k) for k in ids)), None)

    current = first(lambda k: live[k]["status"] in ("review", "active")) or first(lambda k: k in ready)
    current = current or next(iter(open_), None)
    view: Json = {"counts": counts, "launchable": launchable, "held": held, "hunt": hunt_open(c), "milestone": None}
    if current is not None:
        name, members = current
        view["milestone"] = {
            "name": name,
            "landed": sum(1 for k in members if live[k]["status"] == "landed"),
            "quests": len(members),
            "launchable": [k for k in launchable if k in members],
        }
    return view


def milestones(c: Campaign, live: dict[str, Json]) -> list[tuple[str, list[str]]]:
    """The map's milestones in order, each with its quests, and last ("") the quests none names."""
    groups = [(name, ids) for name, _, ids in milestone_groups(c, {k: p["status"] for k, p in live.items()})]
    placed = {k for _, ids in groups for k in ids}
    return [*groups, ("", [k for k in live if k not in placed])]


def critical_path(
    c: Campaign, live: dict[str, Json] | None = None, groups: list[tuple[str, list[str]]] | None = None
) -> Callable[[str], tuple[int, int, int]]:
    """The sort key putting quests critical path first: the earliest milestone, then the most quests
    waiting on it, then the map's order."""
    live = {k: p for k, p in c.quests.items() if p["status"] != "dropped"} if live is None else live
    place = {k: (n, i) for n, (_, ids) in enumerate(groups or milestones(c, live)) for i, k in enumerate(ids)}
    weight = {k: len(waiting_on(live, k)) for k in place}
    return lambda k: (place[k][0], -weight[k], place[k][1]) if k in place else (len(place), 0, 0)


def waiting_on(live: dict[str, Json], pid: str) -> set[str]:
    """The quests not landed that need PID, or land after it, directly or through others: its
    critical-path weight."""
    found: set[str] = set()
    todo = [pid]
    while todo:
        k = todo.pop()
        for x, q in live.items():
            if x not in found and q["status"] != "landed" and k in (*q["needs"], *q.get("after", [])):
                found.add(x)
                todo.append(x)
    return found


def migrate_parks(data: Json) -> list[str]:
    """Turns stored `blocked` statuses without until= into derived blocks or parks: a planned quest whose
    reason names only quests (and not the owner) needs them instead; any other keeps its text, until owner."""
    quests = data.get("quests")
    notes: list[str] = []
    if not isinstance(quests, dict):
        return notes
    for pid, p in quests.items():
        if not isinstance(p, dict) or p.get("status") != "blocked" or p.get("until"):
            continue
        reason = str(p.get("reason", ""))
        named = [q for q in quests if q != pid and re.search(rf"(?<![\w-]){re.escape(q)}(?![\w-])", reason)]
        if named and not p.get("branch") and not re.search(r"\bowner\b", reason, re.I):
            needs = list(dict.fromkeys([*p.get("needs", []), *named]))
            if not cycles({**quests, pid: {**p, "needs": needs}}):
                p.update(status="planned", needs=needs)
                p.pop("reason", None)
                notes.append(f"{pid} was blocked on {', '.join(named)}: now it needs them, a derived block")
                continue
        p["until"] = ["owner"]
        notes.append(f"{pid} was blocked: parked until owner ({reason})")
    return notes


def park_target(c: Campaign, token: str) -> str:
    """What a park's until= item names: "owner", "quest" (this campaign's or NAME:ID) or "decision"."""
    if token == "owner":
        return "owner"
    if token in c.quests or re.fullmatch(r"[\w.-]+:[a-z0-9]+(-[a-z0-9]+)*", token):
        return "quest"
    if re.fullmatch(r"[A-Za-z][\w.-]*", token) and not re.fullmatch(r"[a-z0-9-]+", token):
        return "decision"
    die(f"until={token}: name quest ids, PLAN decision ids (D12) or owner")


def is_question_id(question: str) -> bool:
    return bool(re.fullmatch(r"[A-Z]\d+", question))


def decision_rows(c: Campaign) -> list[tuple[str, str, str]]:
    """PLAN.md's Decisions table: (id, date, the whole row's text)."""
    plan = c.home / c.meta / "PLAN.md"
    rows = section(plan.read_text(), "Decisions").splitlines() if plan.exists() else []
    out = []
    for row in rows:
        cells = table_cells(row) if row.startswith("|") else []
        if len(cells) > 2 and cells[0] and cells[0].lower() != "id" and not set(cells[0]) <= set("-: "):
            out.append((cells[0], cells[1], " ".join(cells)))
    return out


def question_answers(c: Campaign, p: Json) -> list[str]:
    """The PLAN decisions citing an owner park's question id: they answer it. A quote, or no question,
    is answered by none."""
    question = str(p.get("question", ""))
    if p["status"] != "blocked" or "owner" not in p.get("until", []) or not is_question_id(question):
        return []
    cites = re.compile(rf"(?<![\w-]){question}(?![\w-])")
    return [d for d, _, text in decision_rows(c) if cites.search(text)]


def park_met(c: Campaign, p: Json) -> str:
    """The met condition of a parked quest ("until a landed"), or "" while one still holds."""
    if p["status"] != "blocked" or not p.get("until"):
        return ""
    if "owner" in p["until"]:
        if answers := question_answers(c, p):
            return f"{p['question']} answered by {', '.join(answers)}"
        return ""
    for token in p["until"]:
        if park_target(c, token) == "quest":
            q = foreign(token) if ":" in token else c.quests.get(token)
            if q is None or q.get("status") not in ("landed", "dropped"):
                return ""
        elif token not in decisions(c):
            return ""
    return f"until {', '.join(p['until'])} met"


def blockers(c: Campaign) -> dict[str, Json]:
    """Each quest not started: launchable ({}), or what it waits on: needs, file sets or a park."""
    out: dict[str, Json] = {}
    for k, p in c.quests.items():
        if p["status"] == "blocked":
            out[k] = {} if park_met(c, p) else {"park": p["until"]}
        elif p["status"] == "planned":
            unmet = unstarted_waits(c, p)
            held: list[str] = [] if unmet else clashes(c, k)
            out[k] = {"needs": unmet} if unmet else {"files": held} if held else {}
    return out


def hunt_open(c: Campaign) -> int | None:
    """The open rows of the hunt list (`hunt.md`, Status `open`), or None without one."""
    path = c.home / c.meta / "hunt.md"
    if not path.exists():
        return None
    return sum(1 for line in path.read_text().splitlines() if table_cells(line)[-1].lower() == "open")


def hunt_row(c: Campaign, prefix: str) -> str:
    """PREFIX, once it starts the first cell of exactly one open row of the hunt list."""
    path = c.home / c.meta / "hunt.md"
    rows = path.read_text().splitlines() if path.exists() else []
    hits = [r for r in rows if (cells := table_cells(r))[-1].lower() == "open" and cells[0].startswith(prefix)]
    if len(hits) != 1:
        die(f"hunt={prefix!r} starts {len(hits)} open rows of {c.meta}/hunt.md: give the first words of exactly one")
    return prefix


def close_hunt(c: Campaign, quest: str, repo: Path, commit: str) -> tuple[str, ...]:
    """Marks the hunt row QUEST names done at its landed COMMIT; the path to commit with the state."""
    prefix, path = c.quests[quest].get("hunt"), c.home / c.meta / "hunt.md"
    if not prefix or not path.exists():
        return ()
    rows = path.read_text().splitlines(keepends=True)
    for i, row in enumerate(rows):
        cells = table_cells(row)
        if cells[-1].lower() == "open" and cells[0].startswith(prefix):
            body = row.rstrip()[:-1].rstrip()  # the row without its closing pipe
            rows[i] = f"{body[: body.rindex('|')]}| done: {repo.name}:{commit[:9]} ({quest}) |\n"
            atomic_write(path, "".join(rows))
            return (f"{c.meta}/hunt.md",)
    print(f"campaign: no open hunt row starts {prefix!r}: none marked done", file=sys.stderr)
    return ()


def sidebar(c: Campaign) -> None:
    """A bar for the current milestone, a pill for the project and one per quest in flight, drawn
    by the recorded lead's commands run in the home. Only changes are sent; the last view per
    workspace is cached in the git directory, and the lead's draw clears the campaign from the rest."""
    workspace = os.environ.get("CMUX_WORKSPACE_ID", "")
    surface = os.environ.get("CMUX_SURFACE_ID", "")
    if not workspace or not surface or surface != recorded_lead(c.name):
        return  # only the recorded lead draws, as only it names its workspace (`set_workspace_title`)
    if not c.lead_place(Path.cwd()):
        return  # drawn only from its home: a message to another campaign leaves that sidebar alone
    o = overview(c)
    counts, m = o["counts"], o["milestone"]
    name = c.state["campaign"]
    want: dict[str, str] = {}
    project = f"status:campaign-{c.name}"
    want[project] = f"{name}: {counts['landed']} landed · {in_flight(counts)} · {counts['planned']} planned"
    jobs = all_jobs() if any(p["status"] in FLIGHT and p.get("branch") for p in c.quests.values()) else []
    with frozen():  # one branch listing per repository, not two git calls per branch
        failing_by = {pid: unexplained_failures(c, pid, jobs) for pid, p in c.quests.items() if p["status"] in FLIGHT}
    for pid, p in c.quests.items():
        if p["status"] in ("active", "review"):  # blocked quests count in the campaign's pill only
            failing = failing_by[pid]
            want[f"status:campaign-{c.name}-{pid}"] = f"{pid}: {p['status']}" + (
                f" · 🔥 {plural(len(failing), 'failed job')}" if failing else ""
            )
    if m is not None:
        label = f"{name}{' ' + m['name'] if m['name'] else ''}: {m['landed']} of {m['quests']} quests landed" + (
            f" · launchable: {', '.join(m['launchable'][:3])}" if m["launchable"] else ""
        )
        want["bar"] = f"{m['landed']}/{m['quests']}\t{label}"
    cache = Path(git(c.home, "rev-parse", "--path-format=absolute", "--git-common-dir")) / "campaign-sidebar.json"
    view = f"{workspace} {c.ident}"
    views: dict[str, dict[str, str]] = {}
    with contextlib.suppress(OSError, ValueError):
        views = json.loads(cache.read_text())
    views = views if isinstance(views, dict) else {}
    strays = [v for v in views if v != view and v.partition(" ")[2] == c.ident]
    for other in strays:
        unsidebar(views.pop(other), other.partition(" ")[0])  # drawn there by an earlier session
    if strays:
        forget_bars({v.partition(" ")[0] for v in strays}, views, cache)
    seen = views.get(view, {})
    unsidebar(seen.keys() - want.keys(), None)
    for key, value in want.items():
        if seen.get(key) == value:
            continue
        if key == "bar":
            done, label = value.split("\t", 1)
            report.progress(report.fraction(done), label)
        else:
            report.status(key.split(":", 1)[1], value, "map" if key == project else "hammer")
    with contextlib.suppress(OSError):
        views.pop(workspace, None)
        views[view] = want
        cache.write_text(json.dumps(views))


def forget_bars(workspaces: set[str], views: dict[str, dict[str, str]], cache: Path) -> None:
    """cmux keeps one bar per workspace, so clearing one there may clear another campaign's: every
    cached view in WORKSPACES, in this cache (VIEWS) and every registered home's, forgets its bar."""

    def drop(held: dict[str, dict[str, str]]) -> bool:
        hit = [shown for v, shown in held.items() if v.partition(" ")[0] in workspaces and "bar" in shown]
        for shown in hit:
            del shown["bar"]
        return bool(hit)

    drop(views)
    homes = {there.parents[1] for there in registered().values()}
    for path in {Path(common_dir(h)) / "campaign-sidebar.json" for h in homes if h.is_dir() and common_dir(h)} - {
        cache
    }:
        with contextlib.suppress(OSError, ValueError, AttributeError, TypeError):
            held = json.loads(path.read_text())
            if drop(held):
                atomic_write(path, json.dumps(held))


def unsidebar(keys: Collection[str], workspace: str | None) -> None:
    """Clears the bar and pills KEYS of a cached view from WORKSPACE (None: this one)."""
    for key in keys:
        if key == "bar":
            report.clear(workspace)
        else:
            report.unstatus(key.split(":", 1)[1], workspace)


@contextlib.contextmanager
def writing() -> Generator[Campaign, None, None]:
    """The one writer: the home repository's main checkout, on its main branch, under its lock. The home
    is found again once the lock is held: `campaign migrate` holds it while the records move, and a write
    that waited on it runs where they are now."""
    cwd = Path.cwd()
    home, pinned, named = locate(cwd)
    if not named and (not git_ok(cwd, "rev-parse", "--git-dir") or toplevel(cwd) != home):
        die(f"state is written from the campaign's main checkout ({home}); run this there, or with -C {home}")
    name = os.environ.get("CAMPAIGN") or pinned
    with contextlib.ExitStack() as held:
        held.enter_context(locked(home))
        while (moved := records_home(home, Path(common_dir(home)), name)) and moved[0] != home:
            held.close()
            home, name = moved
            held.enter_context(locked(home))
        branch = git(home, "symbolic-ref", "--quiet", "--short", "HEAD", check=False)
        if branch != main_branch(home):
            die(f"{home} is on {branch or 'a detached HEAD'}, not {main_branch(home)}")
        c = Campaign(home, name)
        recover_landing(c)
        if c.migrated:
            c.save("campaign: derive dependency blocks; park the rest until owner")
            for note in c.migrated:
                print(f"campaign: {note}", file=sys.stderr)
        yield c


def landing_record(repo: Path, main: str, intent: Json) -> Json | None:
    """The landing an intent describes, when main contains its target."""
    target = intent["target"]
    if not ancestor(repo, target, main):
        return None
    commit, onto = target, intent.get("from", "")
    if intent.get("mode") == "merge":
        for line in git(repo, "log", "--merges", "--format=%H %P", f"{target}..{main}").splitlines():
            parts = line.split()
            if len(parts) >= 3 and parts[2] == target:
                commit, onto = parts[0], parts[1]
    # a PR GitHub merged onto another main than the one land pushed and checked
    differs = intent.get("pr") and not intent.get("already") and intent.get("from") and onto != intent["from"]
    return {
        "commit": commit,
        "tested": target,
        "at": stamp(),
        "final": intent["final"],
        "reason": intent.get("reason", ""),
        "evidence": intent.get("evidence", []),
        **({"criteria": intent["criteria"]} if intent.get("criteria") else {}),
        **({"from": intent["from"]} if intent.get("from") else {}),
        **({"ci_skipped": intent["ci_skipped"]} if intent.get("ci_skipped") else {}),
        **({"waived": intent["waived"]} if intent.get("waived") else {}),
        **({"ci": intent["ci"]} if intent.get("ci") else {}),
        **({"pr": intent["pr"]} if intent.get("pr") else {}),
        **({"merge_differs": onto} if differs else {}),
    }


def recover_landing(c: Campaign) -> None:
    """Completes or clears a landing whose command died between moving main and recording it. A PR's
    landing is completed only from origin, through `follow_merged_pr`: main never holds it before
    GitHub merged it."""
    intent = c.state.pop("landing", None)
    if not intent:
        return
    from .prs import follow_merged_pr, landed_body, pr_of, pr_state  # noqa: PLC0415 - prs imports this module

    pid = intent.get("id", "")
    p = c.quests.get(pid)
    record = None
    if p is not None and intent.get("pr"):
        with contextlib.suppress(CampaignError):  # a writer never wedges on origin or gh
            if follow_merged_pr(c, pid, intent["target"]):  # GitHub merged it before the command died
                record = landing_record(c.repo(p), main_branch(c.repo(p)), intent)
    elif p is not None:
        record = landing_record(c.repo(p), main_branch(c.repo(p)), intent)
    if p is not None and record is not None:
        p["landed"].append(record)
        if record["final"]:
            p["status"] = "landed"
        p["updated"] = stamp()
        c.save(f"campaign: complete the interrupted landing of {pid} at {record['commit'][:12]}")
        print(f"campaign: completed the interrupted landing of {pid}", file=sys.stderr)
        if intent.get("pr") and pr_of(c, pid):
            landed_body(c, pid, pr_of(c, pid), record)
    elif intent.get("pr"):
        n = intent["pr"]
        state = pr_state(pr_of(c, pid)) if p is not None and pr_of(c, pid) else ""
        why = f"it stopped before GitHub merged PR #{n}, and main is unchanged; `campaign land {pid}` lands it"
        if state == "MERGED":
            why = (
                f"PR #{n} is merged on GitHub, but main here could not take origin's; `campaign land {pid}` records it"
            )
        elif not state:
            why = f"gh cannot say whether PR #{n} merged; `campaign land {pid}` lands or records it"
        c.save(f"campaign: clear the interrupted landing of {pid} (PR #{n} not followed)")
        print(f"campaign: cleared an interrupted landing of {pid}: {why}", file=sys.stderr)
    else:
        c.save(f"campaign: clear the interrupted landing of {pid} (main never moved)")
        print(f"campaign: cleared an interrupted landing of {pid}; main never moved", file=sys.stderr)


def unexplained_failures(
    c: Campaign, pid: str, jobs: list[Json], journals: Collection[str] | None = None
) -> list[Json]:
    """The quest's jobs that failed at its current code and that no journal of it names: what the map
    marks 🔥 and the sidebar counts."""
    ended = [j for j in ended_at_head(c, pid, jobs) if j["state"]["state"] in FAILED]
    if not ended:
        return []
    if journals is None:
        journals = [journal_text(c, name, branch) for name, branch, _, _ in branches(c, pid)]
    noted = "\n".join(journals)
    return [j for j in ended if j["id"] not in noted]


def ended_at_head(c: Campaign, pid: str, jobs: list[Json]) -> list[Json]:
    """The quest's finished jobs at the code its branches have now; failures count only there, older
    ones are history (`campaign job list`)."""
    p = c.quests[pid]
    if p["status"] not in FLIGHT:
        return []
    repo = c.repo(p)
    heads = {code_tree(repo, rev(repo, b)) for _, b, _, _ in branches(c, pid) if has_ref(repo, b)}

    def at_head(j: Json) -> bool:  # read through the quest's repository: one reader for every worktree
        with contextlib.suppress(CampaignError, KeyError):
            return code_tree(repo, j["spec"]["commit"]) in heads
        return False

    mine = quest_jobs(jobs, c.ident, pid)
    return [j for j in mine if j["state"].get("state") in TERMINAL and at_head(j)]
