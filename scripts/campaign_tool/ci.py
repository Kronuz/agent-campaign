"""GitHub CI: the runs and jobs at a commit, asked in the background and read once per command."""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from .core import CI_CHECK, Json, git, jobs_dir, pool
from .jobs import job_summary
from .journals import checkouts
from .repo import (
    SHA,
    _heads,
    ancestor,
    changed,
    has_ref,
    is_meta,
    main_branch,
    off_branch,
    on_commits,
    on_commits_all,
    parent_of,
    repo_refs,
    rev,
    warm_status,
)
from .reuse import CARRY_DEPTH, doc_path, from_main, job_for_check
from .state import branches, gates

if TYPE_CHECKING:  # imported when used: concurrent.futures imports logging, a sixth of a command's start
    from concurrent.futures import Future

if TYPE_CHECKING:  # annotations only: they import this module, so importing them here is a cycle
    from .campaign import Campaign


_gh: dict[str, Future[tuple[int, Any]]] = {}
_until: dict[str, float] = {}  # when each answer in _gh stops counting
_gh_lock = threading.Lock()
_pruned = [False]
_fresh = [False]  # set by ci_fresh: this process asks GitHub past the host's cached answers
GH_TIMEOUT = 30  # seconds a gh call may take: past it, a failed answer
LOCK_WAIT = 10  # seconds a process waits for another asking the same: then it asks too


def ci_seconds() -> float:
    """How long an answer GitHub may still change (a run queued or running, or none yet) is kept for
    every process on the host; a failed call half as long, a completed red run list five times, a
    green one fifteen (a newer run may still come)."""
    return float(os.environ.get("CAMPAIGN_CI_SECONDS", "120"))


FOREVER = 1e18
NO_RUNS = "no CI runs for this commit (push the branch)"


def runs_kept(runs: Any) -> float:
    """Seconds a commit's run list is kept: a newer run can follow even a completed set."""
    done = bool(runs) and all(isinstance(x, dict) and x.get("status") == "completed" for x in runs)
    return (15 if all_passed(runs) else 5) * ci_seconds() if done else ci_seconds()


def ancestor_kept(runs: Any) -> float:
    """Seconds an ancestor candidate's run list is kept: one with none had its runs long ago or
    never will (CI skipped it), as final as a completed set."""
    return runs_kept(runs) if runs else 5 * ci_seconds()


def view_kept(view: Any) -> float:
    """Seconds a run's jobs are kept: for good once they all passed; a red run can be re-run."""
    jobs = (view or {}).get("jobs") if isinstance(view, dict) else None
    if all_passed(jobs):
        return FOREVER
    return 5 * ci_seconds() if jobs and all(x.get("status") == "completed" for x in jobs) else ci_seconds()


def gh_cached(path: Path) -> Json:
    """The answer on disk at PATH while it counts ({"until", "code", "data"}), else {}."""
    hit: Any = None
    with contextlib.suppress(OSError, ValueError):
        hit = json.loads(path.read_text())
    if not isinstance(hit, dict) or "data" not in hit:
        return {}
    with contextlib.suppress(TypeError, ValueError):
        if time.time() < float(hit.get("until", 0)):
            return hit
    return {}


def gh_start(repo: Path, args: list[str], kept: Callable[[Any], float]) -> Future[tuple[int, Any]]:
    """`gh ARGS` (JSON out) in REPO, started in the background, or found started or answered:
    (returncode, data or stderr). An answer is kept on disk for every process on the host for the
    seconds KEPT gives it, a failed one for half of ci_seconds()."""
    key = hashlib.sha256(json.dumps([str(repo), args]).encode()).hexdigest()[:32]
    with _gh_lock:
        if key not in _gh:
            path = jobs_dir() / ".gh" / f"{key}.json"
            if not _fresh[0] and (hit := gh_cached(path)):
                from concurrent.futures import Future  # noqa: PLC0415

                _gh[key] = Future()
                _gh[key].set_result((int(hit.get("code", 0)), hit["data"]))
                _until[key] = float(hit["until"])
            else:
                _gh[key] = pool().submit(gh_ask, repo, args, kept, path, key)
        return _gh[key]


def gh_ask(repo: Path, args: list[str], kept: Callable[[Any], float], path: Path, key: str) -> tuple[int, Any]:
    """Asks GitHub unless another process answered while this one waited for the key's lock, at
    most LOCK_WAIT seconds: a hung call elsewhere holds no one past that."""
    path.parent.mkdir(exist_ok=True)
    prune_answers(path.parent)
    with open(path.with_suffix(".lock"), "w") as lock:
        for _ in range(LOCK_WAIT * 10):
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                time.sleep(0.1)
        if not _fresh[0] and (hit := gh_cached(path)):
            _until[key] = float(hit["until"])
            return int(hit.get("code", 0)), hit["data"]
        try:
            p = subprocess.run(["gh", *args], cwd=repo, capture_output=True, text=True, timeout=GH_TIMEOUT)
            code, data = p.returncode, (json.loads(p.stdout or "null") if p.returncode == 0 else p.stderr.strip())
        except subprocess.TimeoutExpired:
            code, data = 124, f"gh took over {GH_TIMEOUT} s"
        except ValueError as e:
            code, data = 1, f"gh answered no JSON: {e}"
        _until[key] = time.time() + (kept(data) if code == 0 else ci_seconds() / 2)
        tmp = path.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps({"until": _until[key], "code": code, "data": data}))
        tmp.replace(path)
        return code, data


def ci_fresh() -> None:
    """Has this process ask GitHub anew, once per question, past the answers the host keeps: what
    `land` judges must not be a green run list that a newer red rerun has replaced. Its answers
    refresh the host's."""
    with _gh_lock:
        _fresh[0] = True
        _gh.clear()
        _until.clear()


def prune_answers(folder: Path) -> None:
    """Once a process: removes the answers and locks untouched for a day."""
    if _pruned[0]:
        return
    _pruned[0] = True
    for x in folder.iterdir() if folder.is_dir() else []:
        with contextlib.suppress(OSError):
            if time.time() - x.stat().st_mtime > 86400:
                x.unlink()


def gh_json(repo: Path, args: list[str], kept: Callable[[Any], float]) -> tuple[int, Any]:
    return gh_start(repo, args, kept).result()


def ci_runs(commit: str) -> list[str]:
    """The `gh` arguments listing the CI runs at COMMIT: one query serves every question about them."""
    return [
        "run",
        "list",
        "--commit",
        commit,
        "--json",
        "databaseId,status,conclusion,name,updatedAt,attempt",
        "--limit",
        "50",
    ]


def newest(runs: Any) -> list[Json]:
    """Each workflow's newest run at a commit (the highest id: a rerun or a dispatch after a red run
    speaks), in listed order."""
    out: dict[str, Json] = {}
    for run in runs if isinstance(runs, list) else []:
        name = str(run.get("name"))
        if name not in out or run.get("databaseId", 0) > out[name].get("databaseId", 0):
            out[name] = run
    return list(out.values())


def all_passed(items: Any) -> bool:
    """Finished and green."""
    ok = ("success", "skipped", "neutral")
    return bool(items) and all(x.get("status") == "completed" and x.get("conclusion") in ok for x in items)


class CiRuns(NamedTuple):
    commit: str  # the nearest candidate listing a run (COMMIT when none does): the commit named for it
    code: int  # 0, else a failed ask's return code
    runs: Any  # each workflow's newest run at the nearest candidate that ran it; a failed ask's error


def ci_at(repo: Path, commit: str) -> CiRuns:
    """The CI that speaks for COMMIT: per workflow, its newest run (`newest`) at the nearest of
    `ci_candidates` that ran it, so a workflow run at a journal commit hides none of its code
    commit's. COMMIT and its pushed ancestors are asked, all at once; one failed ask fails it."""
    asked = [
        (k, gh_start(repo, ci_runs(k), runs_kept if k == commit else ancestor_kept))
        for k in ci_candidates(repo, commit)
    ]
    named = ""
    runs: dict[str, Json] = {}
    for k, ask in asked:
        code, listed = ask.result()
        if code != 0:
            return CiRuns(commit, code, listed)
        found = newest(listed)
        for run in found:
            runs.setdefault(str(run.get("name")), run)
        named = named or (k if found else "")
    return CiRuns(named or commit, 0, list(runs.values()))


def ci_candidates(repo: Path, commit: str) -> list[str]:
    """COMMIT and its nearest first-parent ancestors whose code is COMMIT's, those a remote-tracking
    ref holds: whose CI may speak for it."""
    log = on_commits(
        ("ci-line", str(repo), commit),
        lambda: git(repo, "rev-list", "--first-parent", "--max-count=20", commit, check=False).split(),
    )
    out: list[str] = []
    for k in log:
        if not all(is_meta(x) or doc_path(x) for x in changed(repo, k, commit)):
            break
        out.append(k)
    gone = unpushed(repo, out[1:])  # COMMIT itself is always asked: it may be pushed from elsewhere
    return [k for k in out if k not in gone]


def unpushed(repo: Path, commits: list[str]) -> set[str]:
    """COMMITS no remote-tracking ref contains: GitHub never saw them, so they have no CI. None when
    REPO has no remote-tracking ref at all (nothing tells)."""
    if not commits:
        return set()
    if not _heads:
        if not git(repo, "for-each-ref", "--count=1", "--format=%(refname)", "refs/remotes", check=False):
            return set()
        return set(commits) & set(git(repo, "rev-list", *commits, "--not", "--remotes", check=False).split())
    # while frozen: against the snapshot's remote tips, each commit's answer kept under their digest
    tips = sorted({v for k, v in repo_refs(repo).items() if k.startswith("refs/remotes/")})
    if not tips:
        return set()
    seen = hashlib.sha256(" ".join(tips).encode()).hexdigest()

    def ask(keys: list[tuple[str, ...]]) -> list[bool]:
        asked = [k[3] for k in keys]
        listed = git(
            repo, "rev-list", "--stdin", check=False, stdin="\n".join([*asked, *(f"^{t}" for t in tips)]) + "\n"
        )
        out = set(listed.split())
        return [k in out for k in asked]

    shas = [k for k in dict.fromkeys(commits) if SHA.fullmatch(k)]
    gone = on_commits_all([("unpushed", str(repo), seen, k) for k in shas], ask)
    rest = [k for k in commits if not SHA.fullmatch(k)]  # a name: what it names now, asked each time
    named = set(git(repo, "rev-list", *rest, "--not", *tips, check=False).split()) & set(rest) if rest else set()
    return {k for k, g in zip(shas, gone) if g} | named


def ci_warm(repo: Path, commit: str, jobs: bool) -> None:
    """Starts asking GitHub what ci_state (and with JOBS, ci_jobs) will ask about COMMIT, so the
    answers for many quests arrive together."""
    if not shutil.which("gh"):
        return

    def views(asked: Future[tuple[int, Any]]) -> None:
        with contextlib.suppress(Exception):  # ci_jobs asks again, and reports what fails
            code, runs = asked.result()
            for run in newest(runs) if code == 0 else []:
                if isinstance(run, dict) and "databaseId" in run:
                    gh_start(repo, run_view(run), view_kept)

    def suites(asked: Future[tuple[int, Any]], k: str) -> None:
        with contextlib.suppress(Exception):  # unlisted_ci asks again, and reports what fails
            if asked.result() == (0, []):
                gh_start(repo, suites_args(k), lambda _: ci_seconds())

    found = ci_candidates(repo, commit)
    gone = unpushed(repo, found[:1])
    for k in found:
        asked = gh_start(repo, ci_runs(k), runs_kept if k == commit else ancestor_kept)
        if k not in gone:
            asked.add_done_callback(lambda f, k=k: suites(f, k))
        if jobs:
            asked.add_done_callback(views)


def warm_views(c: Campaign, pids: list[str], brief: bool) -> None:
    """Starts what quest_view will ask other processes about these quests: GitHub about their
    heads and, unless BRIEF, git about their worktrees."""
    for pid in pids:
        p = c.quests[pid]
        repo = c.repo(p)
        if p["status"] not in ("active", "review") or not p.get("branch") or not has_ref(repo, p["branch"]):
            continue
        for name, _, rel, _ in [] if brief else branches(c, pid):
            for place in checkouts(c, name, rel):
                if place is not None and place.exists() and _heads:
                    warm_status(place)
        jobs = any(x["cmd"].startswith(CI_CHECK) for x in gates(p))
        if jobs or c.state.get("ci") == "github":
            ci_warm(repo, rev(repo, p["branch"]), jobs)


def run_view(run: Json) -> list[str]:
    return ["run", "view", str(run["databaseId"]), "--json", "jobs"]


def status_kept(view: Any) -> float:
    """Seconds a run's status is kept: a completed run can be re-run in place, under its id."""
    return (5 if isinstance(view, dict) and view.get("status") == "completed" else 1) * ci_seconds()


def run_status(repo: Path, run: str) -> str:
    """A CI run's status by its id, as GitHub says it in REPO ("queued", "in_progress", "completed:
    CONCLUSION (attempt N)": a rerun in place keeps the id and gains an attempt), "stuck since T" for
    one queued past QUEUE_LIMIT, "gone" when GitHub has no such run, "no gh" without gh; when gh
    cannot say (any other failure), what `kept_answer` keeps."""
    if not shutil.which("gh"):
        return "no gh"
    question = f"run {run}"
    code, view = gh_json(repo, ["run", "view", run, "--json", "status,conclusion,createdAt,attempt"], status_kept)
    if code != 0:
        why = str(view)
        if "could not find" in why.lower() or "404" in why:
            return kept_answer(repo, question, "gone", True)
        return kept_answer(repo, question, "", False, first_line(why))
    if not isinstance(view, dict) or not view.get("status"):
        return kept_answer(repo, question, "", False, "gh gave no status")
    status, born = str(view["status"]), str(view.get("createdAt") or "")
    if status == "completed":
        said = f"completed: {view.get('conclusion') or 'none'} (attempt {view.get('attempt') or 1})"
        return kept_answer(repo, question, said, True)
    stuck = status == "queued" and born and age_of(born) >= QUEUE_LIMIT
    return kept_answer(repo, question, f"stuck since {born}" if stuck else status, False)


def kept_answer(repo: Path, question: str, said: str, final: bool, error: str = "") -> str:
    """What the to-do reads of QUESTION about REPO (a named run, CI at a head): SAID, gh's answer (FINAL
    once it can no longer change but by a rerun), kept on the host as its last; when gh cannot say
    (ERROR), its last answer if final, so a gh error neither ends nor revives a waiter, else its last
    one, or "unknown: E" with none, until QUEUE_LIMIT has passed since gh first could not say: then
    "unanswered since T: E", the lead's. Any answer clears that clock. Every read refreshes the
    record, so the day's prune of answers removes it only a day past its last use."""
    key = hashlib.sha256(json.dumps([str(repo), question]).encode()).hexdigest()[:32]
    path = jobs_dir() / ".gh" / f"waiter-{key}"
    kept: Json = {}
    with contextlib.suppress(OSError, ValueError):
        kept = json.loads(path.read_text())
        os.utime(path)
    if not error:
        if kept != {"last": said, "final": final}:
            keep(path, {"last": said, "final": final})
        return said
    last = str(kept.get("last") or "")
    if last and kept.get("final"):
        return last
    if not kept.get("since"):
        kept["since"] = time.time()
        keep(path, kept)
    since = float(kept["since"])
    if time.time() - since >= QUEUE_LIMIT:
        return f"unanswered since {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(since))}: {error}"
    return last or f"unknown: {error}"


def keep(path: Path, record: Json) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(record))
    tmp.replace(path)


def waiter_ended(what: str, said: str) -> bool:
    """Whether a waiter WHAT ("job ID", "CI run N", "CI at its head") ended, by SAID (`waiters`): a
    job's terminal state, a run completed or gone, the head's CI decided or absent; one gh cannot
    answer never ended."""
    if said.startswith(("unknown: ", "unanswered since ", "stuck since ")):
        return False
    if what.startswith("CI run "):
        return said.startswith("completed") or said in ("gone", "no gh")
    return said not in ("queued", "running")


def first_line(text: str) -> str:
    """The first line of gh's error, at most 120 characters: what a to-do item quotes."""
    return (text.strip().splitlines() or ["no answer"])[0][:120]


def age_of(stamp: str) -> float:
    """Seconds since GitHub's timestamp STAMP (0 when it is not one: on its way)."""
    try:
        return time.time() - datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def ci_state(repo: Path, commit: str, later: list[str]) -> str:
    if not shutil.which("gh"):
        return "gh is not installed"
    ci = ci_at(repo, commit)
    if ci.code != 0:
        return f"gh failed: {ci.runs}"
    runs = [r for r in ci.runs if r.get("name") not in later]
    if not runs:
        unlisted = "" if ci.runs else unlisted_ci(repo, commit)
        if unlisted.startswith("gh failed: "):
            return unlisted
        if unlisted.startswith("stuck since "):
            return f"CI queued since {unlisted[len('stuck since ') :]} (stuck?)"
        return "running: a queued run GitHub does not list yet" if unlisted == "running" else NO_RUNS
    pending = [r["name"] for r in runs if r.get("status") != "completed"]
    if pending:
        return "running: " + ", ".join(pending)
    bad = [
        f"{r['name']} ({r.get('conclusion')})"
        for r in runs
        if r.get("conclusion") not in ("success", "skipped", "neutral", "cancelled")
    ]
    if bad:
        return "failed: " + ", ".join(bad)
    if gone := [r["name"] for r in runs if r.get("conclusion") == "cancelled"]:
        return f"cancelled, not failed: {', '.join(gone)} (a newer push supersedes it; rerun it if none will)"
    return "success"


QUEUE_LIMIT = 7200  # seconds a github-actions suite with no listed run counts as CI on its way


def suites_args(commit: str) -> list[str]:
    return ["api", f"repos/{{owner}}/{{repo}}/commits/{commit}/check-suites"]


def unlisted_ci(repo: Path, commit: str) -> str:
    """When no candidate of COMMIT (`ci_at`'s walk) lists a run: GitHub's run list can omit a
    queued run for 20 minutes and more (detent msg-24), its check suite never. "running" while a
    github-actions suite at a candidate is queued or in progress and younger than QUEUE_LIMIT,
    "stuck since T" past it, "gh failed: E" when none is live and an ask failed (it cannot say), ""
    with none (or runs listed: the run list answers)."""
    ci = ci_at(repo, commit)
    if ci.code == 0 and ci.runs:
        return ""
    found = ci_candidates(repo, commit)
    gone = unpushed(repo, found[:1])  # an unpushed head has no CI: its ancestors' suites still count
    born: list[str] = []
    failed: list[str] = []
    asked = [gh_start(repo, suites_args(k), lambda _: ci_seconds()) for k in found if k not in gone]
    for code, data in [x.result() for x in asked]:
        if code != 0:
            failed.append(str(data))
        for x in (data.get("check_suites") if code == 0 and isinstance(data, dict) else None) or []:
            live = isinstance(x, dict) and x.get("status") in ("queued", "in_progress")
            if live and (x.get("app") or {}).get("slug") == "github-actions":
                born.append(str(x.get("created_at") or ""))
    if not born:
        return f"gh failed: {failed[0]}" if failed else ""
    since = min(born)
    return "running" if age_of(since) < QUEUE_LIMIT else f"stuck since {since}"


def gating_runs(repo: Path, commit: str, later: list[str]) -> list[Json]:
    """The gating CI runs (`ci_state`'s) at COMMIT."""
    ci = ci_at(repo, commit)
    runs = ci.runs if ci.code == 0 else []
    return [r for r in runs if r.get("name") not in later and "databaseId" in r]


def ci_run_ids(repo: Path, commit: str, later: list[str]) -> list[int]:
    """The ids of the gating CI runs (`ci_state`'s) at COMMIT."""
    return [r["databaseId"] for r in gating_runs(repo, commit, later)]


def finished(run: Json) -> tuple[str, int, int]:
    """When a run last finished, to rank runs by: its latest completion (an in-place rerun keeps its
    id and gains an attempt and a later `updatedAt`), then its attempt and id."""
    return str(run.get("updatedAt") or ""), int(run.get("attempt") or 1), int(run.get("databaseId") or 0)


class CiGate(NamedTuple):
    state: str  # ci_state's answer
    commit: str  # the commit whose runs gave it
    carried: bool  # an ancestor's, across clean merges from main (`ci_carried`)


def clean_merge(repo: Path, commit: str) -> bool:
    """Whether COMMIT is a two-parent merge git completed alone: no conflict, even a resolved one, and
    no edit beside it (its tree is the one `git merge-tree` writes for its parents)."""

    def ask() -> bool:
        parents = git(repo, "rev-parse", f"{commit}^@").split()
        if len(parents) != 2:
            return False
        merged = subprocess.run(
            ["git", "-C", str(repo), "merge-tree", "--write-tree", *parents], capture_output=True, text=True
        )
        return merged.returncode == 0 and merged.stdout.split()[:1] == [git(repo, "rev-parse", f"{commit}^{{tree}}")]

    clean: bool = on_commits(("clean-merge", str(repo), commit), ask)
    return clean


def ci_carried(c: Campaign, p: Json, commit: str) -> list[str]:
    """The quest's own commits before merges from main whose CI speaks for COMMIT, nearest first: its
    first-parent ancestors across clean merges from main (`clean_merge`) and documentation-only
    commits, once at least one such merge is crossed."""
    repo = c.repo(p)
    main_head = rev(repo, main_branch(repo))
    line = on_commits(
        ("first-parents", str(repo), commit),
        lambda: git(repo, "rev-list", "--first-parent", f"--max-count={CARRY_DEPTH + 1}", commit).split(),
    )
    tested = c.state.get("tested_docs", [])
    out: list[str] = []
    merged = False
    for newer, older in zip(line, line[1:]):
        if clean_merge(repo, newer) and from_main(repo, newer, main_head):
            merged = True
        elif not all(is_meta(x) or doc_path(x, tested) for x in changed(repo, older, newer)):
            break
        if merged:
            out.append(older)
    return out


def decided(state: str) -> bool:
    """Whether a `ci_state` or `ci_job` answer is final: green, or failed."""
    return state == "success" or state.startswith("failed:") or state.endswith(" failed")


def pending(state: str) -> bool:
    """Whether a `ci_state` or `ci_job` answer is a run still queued or running."""
    return state.startswith("running: ") or state.endswith(" is running")


QUEUED = "; CI queued at {}, carried when done"  # what a red carried gate adds for a nearer run in flight


def ci_gate(c: Campaign, p: Json, target: str, ask: Callable[[str], str] | None = None) -> CiGate:
    """CI's verdict on landing TARGET (ASK's, default `ci_state`): its own runs once finished, else the
    newest finished runs (the latest completion, `finished`) at a commit `ci_carried` finds; the landed main runs CI
    after (`main_ci_problems`). A red carried verdict names a nearer run still in flight (QUEUED), whose
    result replaces it. Undecided, the nearest runs say why."""
    repo = c.repo(p)
    later = c.state.get("ci_later", [])
    question = ask or (lambda k: ci_state(repo, k, later))
    own = CiGate(question(target), ci_at(repo, target).commit, False)
    if decided(own.state):
        return own
    found = [own, *(CiGate(question(k), ci_at(repo, k).commit, True) for k in ci_carried(c, p, target))]
    done = [g for g in found if decided(g.state)]
    if not done:
        return next((g for g in found if not g.state.startswith("no CI")), own)
    gate = max(done, key=lambda g: max(map(finished, gating_runs(repo, g.commit, later)), default=("", 0, 0)))
    flying = next((g for g in found[: found.index(gate)] if pending(g.state)), None)
    if flying is None or gate.state == "success":
        return gate
    return gate._replace(state=gate.state + QUEUED.format(flying.commit[:12]))


def ci_landing(c: Campaign, p: Json, target: str) -> Json:
    """The CI runs a landing of TARGET relies on, for its record."""
    gate = ci_gate(c, p, target)
    runs = ci_run_ids(c.repo(p), gate.commit, c.state.get("ci_later", []))
    return {"commit": gate.commit, "runs": runs, **({"carried": True} if gate.carried else {})}


def commit_depth(repo: Path, commit: str) -> int:
    """How many commits COMMIT's history holds: a later commit on one line holds more."""
    count: str = on_commits(("count", str(repo), commit), lambda: git(repo, "rev-list", "--count", commit))
    return int(count)


MAIN_WALK = 20  # main's code commits whose CI main_ci_problems reads, at most, looking for a green one


def main_ci_problems(c: Campaign) -> list[tuple[str, str]]:
    """An error for each landing that relied on CI carried across a clean merge from main (`ci_gate`)
    whose landed commit's CI failed, naming both sides of the merge (it, and the quests that landed
    on main after its green head) and its fix-forward command, until a commit at or after it on
    main's first-parent line is green. It reads the carried landings' own CI, newest first down to a
    green one, and only past a red one main's CI, at most MAIN_WALK code commits. `check` and
    `status` list them with `problems`."""
    if c.state.get("ci") != "github" or not shutil.which("gh"):
        return []
    later = c.state.get("ci_later", [])
    tested = c.state.get("tested_docs", [])
    carried: dict[Path, list[tuple[str, Json]]] = {}
    for pid, p in c.quests.items():
        for record in p.get("landed", []):
            if record.get("ci", {}).get("carried"):
                carried.setdefault(c.repo(p), []).append((pid, record))
    out: list[tuple[str, str]] = []
    for repo, all_landed in carried.items():
        main = main_branch(repo)
        head = rev(repo, main)
        off = off_branch(repo, [r["commit"] for _, r in all_landed], main)
        landings = [(pid, r) for pid, r in all_landed if r["commit"] not in off]
        landings.sort(key=lambda x: commit_depth(repo, x[1]["commit"]), reverse=True)
        red: dict[str, tuple[str, Json, str]] = {}
        for pid, record in landings:
            state = ci_state(repo, record["commit"], later)
            if state == "success":
                break  # main was green there, after every older landing
            if state.startswith("failed"):
                red[record["commit"]] = (pid, record, state)
        if not red:
            continue
        oldest = list(red)[-1]
        asked, unread = 0, ""
        stop = parent_of(repo, oldest) or f"{oldest}^"
        walk = on_commits(
            ("first-parent-walk", str(repo), head, stop),
            lambda: git(repo, "rev-list", "--first-parent", head, "--not", stop).split(),  # noqa: B023  # called at once
        )
        for k in walk:
            if k in red:
                out.append(("error", red_main(c, repo, red.pop(k))))
            elif not all(is_meta(x) or doc_path(x, tested) for x in changed(repo, parent_of(repo, k) or f"{k}^", k)):
                if asked == MAIN_WALK:
                    unread = k
                    break
                asked += 1
                if ci_state(repo, k, later) == "success":
                    red.clear()  # fixed forward: the older red landings are cleared too
                    break
        for left in red.values():
            note = f"; main's CI not read past {unread[:12]} ({MAIN_WALK} commits), none green"
            out.append(("error", red_main(c, repo, left) + note))
    return out


def red_main(c: Campaign, repo: Path, found: tuple[str, Json, str]) -> str:
    """The error for a carried landing (quest, record, CI state) whose CI on main failed: both sides
    of its merge, and the fix."""
    pid, record, state = found
    main = main_branch(repo)
    landed, before = record["commit"], record["ci"]["commit"]
    theirs = sorted(
        {
            qid
            for qid, q in c.quests.items()
            if qid != pid and c.repo(q) == repo
            for r in q.get("landed", [])
            if ancestor(repo, r["commit"], landed) and not ancestor(repo, r["commit"], before)
        }
    )
    side = f"main's side brought {', '.join(theirs)}" if theirs else "main's side landed no quest"
    files = ",".join(c.quests[pid]["files"])
    return (
        f"{pid}: CI on {main} at {landed[:12]}, where it landed on CI carried from {before[:12]} across a "
        f"merge from {main} ({side}), {state}: fix {main} forward "
        f"(`campaign new {pid}-fix --title \"Fix {main}'s CI after {pid}\" --files '{files}'`)"
    )


def ci_views(repo: Path, runs: list[Json]) -> list[tuple[str, list[Json]]] | str:
    """Each of RUNS' workflow name with its jobs (`gh run view`: name, status, conclusion), or why gh
    cannot say."""
    asked = [(str(run.get("name", "")), gh_start(repo, run_view(run), view_kept)) for run in runs]
    found: list[tuple[str, list[Json]]] = []
    for flow, ask in asked:
        code, view = ask.result()
        if code != 0:
            return f"gh failed: {view}"
        found.append((flow, list((view or {}).get("jobs", []))))
    return found


def ci_jobs(repo: Path, commit: str) -> list[Json] | str:
    """The GitHub CI jobs of the runs that speak for COMMIT (`ci_at`: name, status, conclusion, and
    workflow, its run's), or why there are none."""
    if not shutil.which("gh"):
        return "gh is not installed"
    ci = ci_at(repo, commit)
    if ci.code != 0:
        return f"gh failed: {ci.runs}"
    views = ci_views(repo, ci.runs)
    if isinstance(views, str):
        return views
    return [{**j, "workflow": flow} for flow, jobs in views for j in jobs]


def named_jobs(views: list[tuple[str, list[Json]]], name: str) -> list[Json]:
    """The jobs `ci:NAME` means: each whose name contains NAME, and every job of a workflow named NAME
    (case ignored)."""
    low = name.lower()
    return [j for flow, jobs in views for j in jobs if low in str(j.get("name", "")).lower() or flow.lower() == low]


def ci_names(views: list[tuple[str, list[Json]]]) -> str:
    """The workflow and job names of VIEWS, for a `ci:NAME` that matches none of them."""
    return "; ".join(
        f"workflow {flow!r}: " + (", ".join(repr(str(j.get("name", ""))) for j in jobs) or "no jobs")
        for flow, jobs in views
    )


def ci_job(repo: Path, commit: str, name: str) -> str:
    """ "success" when every CI job at COMMIT that `ci:NAME` means (`named_jobs`) passed; else why not."""
    if not shutil.which("gh"):
        return "gh is not installed"
    ci = ci_at(repo, commit)
    if ci.code != 0:
        return f"gh failed: {ci.runs}"
    views = ci_views(repo, ci.runs)
    if isinstance(views, str):
        return views
    if not views and unlisted_ci(repo, commit) == "running":  # "" while runs are listed
        return f"CI job {name!r} is running"
    if not views:
        return f"no CI job named {name!r} at {commit[:12]} (push the branch)"
    mine = named_jobs(views, name)
    if not mine:
        return f"no CI job or workflow named {name!r} at {commit[:12]}; its CI has {ci_names(views)}"
    if any(j.get("status") != "completed" for j in mine):
        return f"CI job {name!r} is running"
    failed = [
        str(j.get("name")) for j in mine if j.get("conclusion") not in ("success", "skipped", "neutral", "cancelled")
    ]
    gone = [str(j.get("name")) for j in mine if j.get("conclusion") == "cancelled"]
    if failed:
        return f"CI job {', '.join(failed)} failed"
    if gone:
        return f"CI job {', '.join(gone)} was cancelled, not failed (a newer push supersedes it; rerun it if none will)"
    return "success"


def branch_runs(branch: str) -> list[str]:
    """The `gh` arguments listing BRANCH's latest CI runs."""
    fields = "databaseId,status,conclusion,name,updatedAt,attempt"
    return ["run", "list", "--branch", branch, "--json", fields, "--limit", "50"]


def unknown_ci_names(repo: Path, names: list[str]) -> str:
    """A warning naming what exists when a `ci:NAME` of NAMES matches nothing in the latest run of each
    workflow on REPO's default branch, or why gh could not say; "" when each matches or gh is absent."""
    if not names or not shutil.which("gh"):
        return ""
    branch = main_branch(repo)
    code, runs = gh_json(repo, branch_runs(branch), runs_kept)
    views = ci_views(repo, newest(runs)) if code == 0 else f"gh failed: {runs}"
    said = ", ".join(f"ci:{n}" for n in names)
    if isinstance(views, str):
        return f"warning: could not check {said} against {branch}'s CI: {first_line(views)}"
    if not views:
        return f"warning: {branch} has no CI runs to check {said} against"
    miss = ", ".join(f"ci:{n}" for n in names if not named_jobs(views, n))
    return (
        f"warning: {miss} matches no CI job or workflow in {branch}'s latest runs; they have {ci_names(views)}"
        if miss
        else ""
    )


def ci_gates(c: Campaign, p: Json) -> list[CiGate]:
    """CI's answers at the quest's head (`ci_gate`'s): the landing's, with ci=github, and each `ci:`
    check's; none without gh or a branch."""
    repo = c.repo(p)
    if not shutil.which("gh") or not p.get("branch") or not has_ref(repo, p["branch"]):
        return []
    head = rev(repo, p["branch"])
    names = [x["cmd"][len(CI_CHECK) :].strip() for x in gates(p) if x["cmd"].startswith(CI_CHECK)]
    found = [ci_gate(c, p, head)] if c.state.get("ci") == "github" else []
    return found + [ci_gate(c, p, head, lambda k, n=name: ci_job(repo, k, n)) for name in names]


def ci_head(c: Campaign, p: Json) -> list[str]:
    """What each of `ci_gates` says."""
    return [g.state for g in ci_gates(c, p)]


def ci_running(state: str) -> bool:
    """Whether a `ci_gate` answer is a run in flight: its own, or a nearer one beside a red carried
    verdict (QUEUED)."""
    return pending(state) or QUEUED.partition("{}")[0] in state


def ci_waiting(c: Campaign, p: Json) -> bool:
    """Whether CI at the quest's head is queued or running, the landing's or a `ci:` check's: a live
    waiter, which moves the quest without the lead."""
    return any(ci_running(x) for x in ci_head(c, p))


def head_ci(c: Campaign, p: Json) -> str:
    """CI at the quest's head as a State waiting on it reads it (`kept_answer`): "running" while a gate
    runs, else each gate's verdict with its runs' attempts (a rerun in place keeps its id), "" with
    no CI."""
    found = ci_gates(c, p)
    if not found:
        return ""
    repo = c.repo(p)
    question = f"CI at {rev(repo, p['branch'])}"
    if failed := [g.state for g in found if g.state.startswith("gh failed: ")]:
        return kept_answer(repo, question, "", False, first_line(failed[0][len("gh failed: ") :]))
    if any(ci_running(g.state) for g in found):
        return kept_answer(repo, question, "running", False)
    later = c.state.get("ci_later", [])
    runs = [[f"{r['databaseId']}#{r.get('attempt') or 1}" for r in gating_runs(repo, g.commit, later)] for g in found]
    return kept_answer(repo, question, "; ".join(f"{g.state} ({' '.join(x)})" for g, x in zip(found, runs)), True)


def ci_stuck(c: Campaign, p: Json) -> str:
    """Since when a github-actions suite has sat queued at the quest's head with no run listed, past
    QUEUE_LIMIT ("" otherwise): no waiter moves it, so it is the lead's to look at."""
    repo = c.repo(p)
    if not shutil.which("gh") or not p.get("branch") or not has_ref(repo, p["branch"]):
        return ""
    if c.state.get("ci") != "github" and not any(x["cmd"].startswith(CI_CHECK) for x in gates(p)):
        return ""
    unlisted = unlisted_ci(repo, rev(repo, p["branch"]))
    return unlisted[len("stuck since ") :] if unlisted.startswith("stuck since ") else ""


def forget_ci() -> None:
    """Drops this process's answers that stopped counting, so a long wait asks again."""
    with _gh_lock:
        now = time.time()
        for key in [k for k, f in _gh.items() if f.done() and _until.get(k, 0) <= now]:
            del _gh[key]
            _until.pop(key, None)


def ci_covers(c: Campaign) -> bool:
    """Whether a gate check's job at an ancestor counts across merges from main, the one rule every
    command shares (`verify`, `job rerun`, `brief`, `status`, `land`, `land --record`): landing needs
    CI green at the commit or across clean merges from main (`ci_gate`), and CI tests main's landed
    code after (`main_ci_problems`). The build-test (a gate check without inputs) otherwise needs the
    exact code. `land --no-ci` waives the CI gate, not this."""
    return c.state.get("ci") == "github"


def check_evidence(c: Campaign, p: Json, target: str, ci: bool | None = None) -> tuple[list[str], list[Json]]:
    """Each gate check's job at TARGET's code, or why there is none, by `ci_covers`' rule. CI is
    ignored: callers that still pass it get that rule."""
    repo = c.repo(p)
    missing: list[str] = []
    evidence: list[Json] = []
    if gates(p) and all(x.get("inputs") for x in gates(p)):
        missing.append("build-test: every gate check declares inputs; one without them must pass at the exact code")
    for check in gates(p):
        if check["cmd"].startswith(CI_CHECK):
            name = check["cmd"][len(CI_CHECK) :].strip()
            state, at, _ = ci_gate(c, p, target, lambda k, name=name: ci_job(repo, k, name))
            if state == "success":
                evidence.append({"check": check["name"], "ci": check["cmd"], "commit": at, "state": "done"})
            else:
                missing.append(f"{check['name']}: {state}")
            continue
        job = job_for_check(repo, target, check, c.state.get("tested_docs", []), ci=ci_covers(c), files=p["files"])
        if job is None:
            missing.append(f"{check['name']}: no job")
        elif job["state"].get("state") != "done":
            missing.append(f"{check['name']}: {job['state'].get('state')} ({job['id']})")
        else:
            evidence.append(job_summary(job))
    return missing, evidence
