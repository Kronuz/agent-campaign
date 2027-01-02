"""Criteria and their evidence: the quest file's criteria, journal rows, tagged jobs and checks; and
when evidence runs: the one State decision (`iterating`), who holds a job asked by which quest
(`held_by`), and what `job rerun` and `verify` do with one (`rerun_hold`, `verify_hold`)."""

from __future__ import annotations

import contextlib
import fnmatch
import functools
import hashlib
import json
import os
import re
import sys
from collections.abc import Callable, Collection, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .ci import ci_covers, ci_gate, ci_job
from .core import (
    CI_CHECK,
    CI_CITE,
    FAILED,
    TERMINAL,
    CampaignError,
    Json,
    campaign_dir,
    csv,
    die,
    git,
    jobs_dir,
    read_object,
    section,
    table_cells,
)
from .jobs import (
    FAILS_WITHOUT,
    NO_RUN,
    all_jobs,
    at_code,
    attempt_dir,
    derived,
    fails_without_miss,
    job_of,
    job_reads,
    load_job,
    names_path,
    read_scope,
    resolve_job,
)
from .journals import decisions, state_of
from .repo import (
    SHA,
    ancestor,
    file_at,
    has_ref,
    main_branch,
    merge_base,
    on_commits,
    parent_of,
    rev,
    same_repo,
    worktree_paths,
)
from .reuse import (
    build_test,
    carried_ancestors,
    check_spec,
    descends,
    docs_note,
    job_at,
    job_code,
    job_for_check,
    job_with_key,
    placed_at,
    quest_globs,
    raced,
    shape,
    standing,
    tested_docs,
)
from .state import branches, gates

if TYPE_CHECKING:  # annotations only: they import this module, so importing them here is a cycle
    from .campaign import Campaign


ROUND_END = re.compile(r"(?:evidence round|waiting on jobs|ready for review)\b", re.I)


def ready(state: str) -> bool:
    """A journal State that queues a round, the table's three: "evidence round" opens it, "waiting on
    jobs" follows its submit, "ready for review" is a journal's older round; each with any detail after
    it."""
    return bool(ROUND_END.match(state))


State = tuple[int, str, str]  # a journal commit's time, its State, and the commit
_states: dict[tuple[str, ...], tuple[str, list[State], str]] = {}


def journal_states(c: Campaign, p: Json, name: str, branch: str) -> tuple[str, list[State], str]:
    """The head's code commit; the State (the journal's first State line) at each journal commit at or
    after it, newest first, with its commit time; and the State the code found. In one repository
    "after" is by ancestry, across two (a quest in another repository) by commit time. Read once per
    command and head."""
    repo, path = c.repo(p), f"{c.meta}/journal/{name}.md"
    if not (branch and has_ref(repo, branch) and has_ref(c.home, branch)):
        return "", [], ""  # a quest not started, or its branch gone: no State
    key = (str(repo), str(c.home), path, rev(repo, branch), rev(c.home, branch))
    if key not in _states:
        _states[key] = read_states(c.home, repo, path, key[3], key[4], mine=c.in_home(repo))
    return _states[key]


def read_states(
    home: Path, repo: Path, path: str, head: str, journal: str, *, mine: bool
) -> tuple[str, list[State], str]:
    """`journal_states` at the code's HEAD and the journal's JOURNAL commit. In one repository (MINE: the
    code is in the home) it walks only the commits since the code; across two, the journal's history back
    to the code's time."""
    code = str(
        on_commits(
            ("code-commit", str(repo), head),
            lambda: git(repo, "log", "-1", "--first-parent", "--format=%H %ct", head, "--", ".", ":(exclude).campaign"),
        )
    )
    k, k_at = code.split() if code else ("", "0")
    base = parent_of(home, k) if mine and k else ""  # the code's parent bounds the walk
    after: list[State] = []
    walk = (f"{base}..{journal}" if base else journal, "--", path)
    log = on_commits(
        (f"log {path}", str(home), *([base] if base else []), journal),
        lambda: git(home, "log", "--format=%H %ct", *walk),
    )
    for line in str(log).splitlines():
        commit, at = line.split()
        shown = file_at(home, commit, path).strip()
        if k and (ancestor(repo, commit, k) and commit != k if mine else int(at) < int(k_at)):
            return k, after, state_of(shown)
        after.append((int(at), state_of(shown), commit))
    return k, after, state_of(file_at(home, base, path).strip() if base else "")


def set_at_head(states: list[State], found: str) -> bool:
    """Whether the State was set at the head: a commit at or after the head's code changed its value
    (`journal_states`' STATES and FOUND)."""
    return bool(states) and any(s != states[0][1] for s in [found, *(x[1] for x in states)])


READY = "evidence round"  # the journal State that opens a round: its evidence runs then


def journal_of(p: Json, pid: str, task: str = "") -> tuple[str, str]:
    """The journal and branch a quest's (or task's) evidence answers to: a live task's own, else the
    quest's (a merged or dropped task's jobs answer to the quest)."""
    t = p.get("tasks", {}).get(task) if task else None
    if t and not t.get("merged") and t.get("status") != "dropped":
        return f"{pid}--{task}", t["branch"]
    return pid, p.get("branch", "")


def committed_state(c: Campaign, pid: str, task: str = "") -> str:
    """The journal State at the head, as committed (what `iterating` reads)."""
    p = c.quests[pid]
    _, states, found = journal_states(c, p, *journal_of(p, pid, task))
    return states[0][1] if states else found


def iterating(c: Campaign, pid: str, task: str = "", *, verify: bool = False) -> str:
    """The one State decision (references/host.md, "When evidence runs"): why a quest's (or task's)
    round is open, so its evidence and gate checks hold; "" when they queue: a landed quest, a tasked
    quest's `verify` once every task merged or was dropped, or a committed State that ends a round
    (`ready`) set at the head (a commit at or after the head's code changed it). The hold, the to-do,
    and the hints of `status` and `land` all ask it."""
    if os.environ.get("CAMPAIGN_EVIDENCE_HOLD") == "0":
        return ""
    p = c.quests[pid]
    tasks = p.get("tasks", {})
    if p.get("status") == "landed":
        return ""
    if verify and tasks and all(t.get("merged") or t.get("status") == "dropped" for t in tasks.values()):
        return ""
    code, states, found = journal_states(c, p, *journal_of(p, pid, task))
    state = states[0][1] if states else found
    if not ready(state):
        return f"the journal State is {state!r}" + (f": set State {READY} at {code[:12]}" if code else "")
    return (
        ""
        if set_at_head(states, found)
        else f"State {state!r} was set before the head {code[:12]}: set State at {code[:12]}"
    )


Holder = tuple["Campaign", str, bool]  # a lifecycle table that governs a job: campaign, quest, a gate check
Asker = tuple[str, str]  # the quest that asks (its campaign's ident, its id): whose gaps list the job
Stamp = tuple[int, int, int]
_campaigns: dict[str, tuple[Stamp, Campaign | None]] = {}  # each other campaign, as its state.json was


def campaign_at(ident: str, c: Campaign | None) -> Campaign | None:
    """The campaign whose directory is IDENT (how jobs and tags name it): C when it is that one, else
    as its state.json is now (a long-lived reader sees another campaign's landing, D14)."""
    if c is not None and c.ident == ident:
        return c
    if not ident:
        return None
    where = campaign_dir(ident)
    now = (0, 0, 0)
    with contextlib.suppress(OSError):
        st = (where / "state.json").stat()
        now = (st.st_mtime_ns, st.st_size, st.st_ino)
    if ident not in _campaigns or _campaigns[ident][0] != now:
        from .campaign import Campaign  # noqa: PLC0415  # campaign.py is below this module (docs/source-layout.md)

        found = None
        with contextlib.suppress(CampaignError, OSError, IndexError):
            found = Campaign(where.parents[1], where.name)
        _campaigns[ident] = (now, found)
    return _campaigns[ident][1]


def gate_check(spec: Json, quest: Json) -> str:
    """The name of QUEST's check that SPEC's job is (`verify` and `land` queue them), else ""."""
    m = re.match(rf"{re.escape(spec.get('quest') or '')} (?:deferred )?check (\S+) at ", spec.get("what", ""))
    return m[1] if m and any(x["name"] == m[1] for x in quest.get("checks", [])) else ""


def holders_of(job: Json, c: Campaign | None) -> list[Holder]:
    """The lifecycle tables a rerun of JOB answers to, one per quest: the quest whose gate check it is,
    as a gate check (tagged or not, as `verify` decides it), and each quest it is tagged as evidence
    for, in the campaign its tag names."""
    out: dict[tuple[str, str], Holder] = {}
    spec = job["spec"]
    h = campaign_at(spec.get("campaign") or "", c)
    if h is not None and spec.get("quest") in h.quests and gate_check(spec, h.quests[spec["quest"]]):
        out[h.ident, spec["quest"]] = (h, spec["quest"], True)
    for t in job.get("tags", []):
        if (h := campaign_at(t["campaign"], c)) is not None and t["quest"] in h.quests:
            out.setdefault((h.ident, t["quest"]), (h, t["quest"], False))
    return list(out.values())


def own_quest(spec: Json, c: Campaign | None) -> Asker:
    """The quest a job ran for, as (campaign, quest): `job rerun` asks as it, and aims at it."""
    return spec.get("campaign") or (c.ident if c is not None else ""), spec.get("quest") or ""


def held_by(holders: list[Holder], spec: Json, asker: Asker) -> str:
    """The hold's question for one job SPEC, asked by ASKER, the quest SPEC runs for (references/host.md,
    "When evidence runs"): why the first of HOLDERS whose round is open (`iterating`), the asker's own
    first, holds it, else "". SPEC's task is asked of the asker only; a holder other than the asker is
    named, with its campaign when that is another. Every reader that queues a job, or names or holds
    its rerun or verify, asks this."""
    for h, pid, gate in sorted(holders, key=lambda x: (x[0].ident, x[1]) != asker):
        if why := iterating(h, pid, spec.get("task", "") if (h.ident, pid) == asker else "", verify=gate):
            if (h.ident, pid) == asker:
                return why
            return f"{pid if h.ident == asker[0] else f'{Path(h.ident).name}/{pid}'}'s round: {why}"
    return ""


PATH_TOKEN = re.compile(r"(?<![\w.~/-])~?/[^\s'\"`;|&()<>,=]+")  # an absolute or ~ path in a command


def outside_roots(repo: str) -> list[Path]:
    """The job store and every checkout of REPO: where a command's paths are another job's files."""
    roots = [jobs_dir().resolve()]
    if repo:
        roots += [Path(x).resolve() for x in worktree_paths(Path(repo))]
    return roots


def script_digests(command: str, repo: str) -> dict[str, str]:
    """The files a command names outside its checkout (in the job store, a checkout of REPO or the
    user's home), each with a digest of its bytes: what an evidence job's identity adds."""
    roots = [*outside_roots(repo), Path.home().resolve()]
    out: dict[str, str] = {}
    for token in dict.fromkeys(PATH_TOKEN.findall(command)):
        path = Path(token).expanduser().resolve()
        if path.is_file() and any(path.is_relative_to(r) for r in roots):
            with contextlib.suppress(OSError), path.open("rb") as f:
                digest = hashlib.file_digest(f, "sha256") if sys.version_info >= (3, 11) else hashlib.sha256(f.read())
                out[token] = digest.hexdigest()[:24]
    return out


def reused_by(spec: Json, exact: bool = False) -> str:
    """The earlier job `submit` hands back for SPEC instead of queuing one (its test, the order of
    its `after` included), else "": the same code tree, or unless EXACT a passed twin."""
    spec = {"refs": {}, "env": {}, "after": [], "quest": "", **spec}
    found = standing(spec)
    if found:
        return str(found[0]["id"])
    twin = None if exact else job_at(spec, spec["commit"], merged=bool(spec["quest"]))
    ok = twin is not None and twin["state"].get("state") == "done" and not twin["state"].get("slimmed")
    return str(twin["id"]) if ok and twin is not None else ""


def evidence_hold(
    c: Campaign | None,
    spec: Json,
    holders: list[Holder],
    job: Json | None = None,
    *,
    exact: bool = False,
) -> tuple[str, str]:
    """The one hold decision, for every entry point that queues evidence SPEC (a rerun of JOB, when
    given) and every hint that names one, asked as the quest SPEC runs for (`own_quest`). What queues
    nothing passes at any State: ("valid", head) for a passed fails-without job that still holds at
    its quest's head, ("reused", id) for an earlier job that answers SPEC. Then HOLDERS' lifecycle
    tables: ("held", why), else ("", "") and it queues."""
    if job is not None and (head := still_holds(c, job)):
        return "valid", head
    why = held_by(holders, spec, own_quest(spec, c))
    if not why:
        return "", ""
    if spec.get("commit") and (old := reused_by(spec, exact)):
        return "reused", old  # submit hands it back, so nothing queues
    return "held", why


def mutant_head(c: Campaign, spec: Json) -> str:
    """The head of the quest (or live task) a fails-without job ran for, where its result may still
    hold; a merged or dropped task's answers at the quest's head. "" when it has none."""
    with contextlib.suppress(CampaignError, KeyError):
        if spec.get("quest") in c.quests and spec.get("commit"):
            repo, p = Path(spec["repo"]), c.quests[spec["quest"]]
            branch = journal_of(p, spec["quest"], spec.get("task", ""))[1]
            return rev(repo, branch if has_ref(repo, branch) else p["branch"])
    return ""


def still_holds(c: Campaign | None, job: Json) -> str:
    """The quest head where a passed fails-without job still holds, else "": its rerun asks nothing.
    The quest is read in the job's own campaign (its spec's), wherever the rerun runs."""
    if not job["spec"].get("fails_without") or not fails_without_met(job):
        return ""
    h = campaign_at(job["spec"].get("campaign") or "", c)
    if h is None:
        return ""
    head, quest = mutant_head(h, job["spec"]), h.quests.get(job["spec"].get("quest", ""))
    repo = h.repo(quest) if quest else None
    return head if head and not mutant_reading(job, repo, [head], quest) else ""


def job_ok_or_pending(jid: str) -> bool:
    """Whether job JID passed or has not ended yet: a job ordered after it can still run."""
    with contextlib.suppress(CampaignError):
        return resolve_job(jid)["state"].get("state") not in set(TERMINAL) - {"done"}
    return False


def rerun_line(c: Campaign | None, spec: Json, at: str | None) -> tuple[str, Path | None, list[str]]:
    """Where `job rerun` aims SPEC with no --commit (AT): the branch of its own quest (or live task), in
    its own campaign, with that quest's repository and every branch its code is on (its tasks', main)."""
    h = campaign_at(own_quest(spec, c)[0], c)
    if at or not spec.get("quest") or h is None:
        return "", None, []
    with contextlib.suppress(CampaignError):
        quest = h.quest(spec["quest"])
        home = h.repo(quest)
        branch = journal_of(quest, spec["quest"], spec.get("task", ""))[1]
        branch = branch if has_ref(home, branch) else quest.get("branch", "")
        return branch, home, [b for _, b, _, _ in branches(h, spec["quest"])] + [main_branch(home)]
    return "", None, []


def quest_refs(spec: Json, home: Path) -> list[str]:
    """The names of SPEC's refs that pin the quest's repository HOME: its code, for a job that ran in
    another repository."""
    return [k for k, r in spec.get("refs", {}).items() if same_repo(Path(r["repo"]), home)]


def rerun_aim(c: Campaign | None, spec: Json, at: str | None, batch: Collection[str] = ()) -> tuple[Json, list[str]]:
    """SPEC as `job rerun` (--commit AT) submits it: at the commit it reruns at, and without the
    predecessors outside BATCH (the jobs rerun with it) that ended unpassed, which it returns."""
    spec = dict(spec)
    branch, home, _ = rerun_line(c, spec, at)
    commit = ""
    if branch and home is not None and not same_repo(Path(spec["repo"]), home):
        refs = {k: dict(r) for k, r in spec.get("refs", {}).items()}
        for k in quest_refs(spec, home):  # the quest's code is a ref: move it, keep the job's commit
            refs[k]["commit"], commit = rev(Path(refs[k]["repo"]), branch), spec["commit"]
        spec["refs"] = refs
        branch = ""  # the job's own repository does not hold the quest's branch
    commit = commit or rev(Path(spec["repo"]), at or branch or "HEAD")
    if (mine := rerun_asker(c, spec, at)) != own_quest(spec, c):  # --commit names a quest's line: it runs for it
        spec.update(campaign=mine[0], quest=mine[1], task="")
    if spec.get("quest"):  # an evidence job's outside scripts as they are now
        spec["scripts"] = script_digests(spec["cmd"], spec["repo"])
    what, old = spec.get("what", ""), f" at {spec['commit'][:12]}"
    ended = [x for x in spec.get("after", []) if x not in batch and not job_ok_or_pending(x)]
    spec.update(
        commit=commit,
        after=[x for x in spec.get("after", []) if x not in ended],
        cmux=os.environ.get("CMUX_WORKSPACE_ID", ""),
        what=(what[: -len(old)] if what.endswith(old) else what) + f" at {commit[:12]}",
    )
    return spec, ended


def aimed_for(c: Campaign, pid: str, spec: Json) -> str | None:
    """The --commit a rerun of SPEC takes to run at quest PID's head: None for PID's own job (its rerun
    aims there), else PID's branch (another quest's or campaign's job aims at its own quest)."""
    return None if own_quest(spec, c) == (c.ident, pid) else c.quests[pid]["branch"]


def rerun_asker(c: Campaign | None, spec: Json, at: str | None) -> Asker:
    """The quest a rerun of SPEC (--commit AT) asks as, the one whose line it runs on: the quest of C
    whose branch AT names, else SPEC's own (`aimed_for` gives a quest's gaps that --commit)."""
    mine = [pid for pid, p in (c.quests.items() if c is not None and at else ()) if p.get("branch") == at]
    return (c.ident, mine[0]) if c is not None and mine else own_quest(spec, c)


def rerun_hold(c: Campaign, job: Json, at: str | None) -> tuple[str, str]:
    """What `campaign job rerun JOB` (--commit AT) does: `evidence_hold` on the spec it submits, which
    runs for `rerun_asker`. The hints of `status`, `land` and a task's line ask it."""
    spec = rerun_aim(c, job["spec"], at, {job["id"]})[0]
    return evidence_hold(c, spec, holders_of(job, c), job)


RERUNS = "reruns"  # in a job's directory: "ID TIME" per job `job rerun` of it handed back


def record_rerun(jid: str, new: str, at: float) -> None:
    """Records that `job rerun` of job JID handed back job NEW at time AT (`reruns_of` reads it)."""
    if new != jid:
        with open(jobs_dir() / jid / RERUNS, "a") as f:
            f.write(f"{new} {at}\n")


def reruns_of(jid: str) -> list[tuple[float, Json]]:
    """The recorded reruns of job JID, and theirs in turn, that the store still holds, each with when
    it was handed back (its latest record)."""
    when: dict[str, float] = {}
    queue = [jid]
    while queue:
        with contextlib.suppress(OSError, ValueError):
            for line in (jobs_dir() / queue.pop(0) / RERUNS).read_text().splitlines():
                new, _, at = line.partition(" ")
                if new and new != jid:
                    queue += [] if new in when else [new]
                    when[new] = max(when.get(new, 0.0), float(at or 0))
    return [(t, j) for x, t in when.items() if (j := job_of(x)) is not None]


def ran_at_code(job: Json, repo: Path, commit: str) -> bool:
    """Whether JOB ran at COMMIT's code in REPO (`at_code`, through `code_views`)."""
    return any(at_code(v["spec"], {**v["spec"], "commit": commit}) for v in code_views(job, repo))


def verify_spec(c: Campaign, qid: str, check: Json, commit: str) -> Json:
    """The job `verify` queues for QID's CHECK at COMMIT (its scheduling fields aside)."""
    return {
        **check_spec(c.repo(c.quests[qid]), commit, check),
        "minutes": check["minutes"],
        "quest": qid,
        "campaign": c.ident,
        "what": f"{qid} {'deferred ' if check.get('later') else ''}check {check['name']} at {commit[:12]}",
    }


def verify_hold(
    c: Campaign, qid: str, check: Json, commit: str, *, hold: bool = True, force: bool = False
) -> tuple[str, str]:
    """What `verify` (--force: FORCE) does with QID's CHECK at COMMIT before it queues: ("docs", "id
    (reused: how)") for a run at code that differs only in docs, then `evidence_hold` with QID's table
    as verify while HOLD. The verify hint of `status` and `land` asks it."""
    spec, exact = verify_spec(c, qid, check, commit), build_test(check)
    earlier = None if force else job_at(spec, commit, exact=exact, merged=ci_covers(c) or not exact)
    if earlier is not None and docs_note(earlier) and not earlier["state"].get("slimmed"):
        return "docs", f"{earlier['id']} (reused: {docs_note(earlier)})"
    return evidence_hold(c, spec, [(c, qid, True)] if hold else [], exact=exact)


PROOF = ("job", "artifact", "decision", "manual", "ci")  # what a criterion's evidence must be; job by default


def criteria(c: Campaign, pid: str) -> dict[str, Json]:
    """A quest's acceptance criteria (A1, A2, ...) from its quest file: the first line of each and the
    kind of evidence it needs, `- A2 [artifact] ...` (job when untagged)."""
    brief = c.home / c.meta / "quests" / f"{pid}.md"
    text = section(brief.read_text() if brief.exists() else "", CRITERIA_HEADING)
    found: dict[str, Json] = {}
    tags = "|".join(PROOF)
    shape = rf"^\s*[-*]\s*\**(A\d+)\b\**[:.]?\**\s*(?:\[({tags})\]\s*)?(.*)$((?:\n[ \t]+\S.*)*)"
    for cid, kind, line, wrapped in re.findall(shape, text, re.M):
        if not line.startswith("<"):  # the template's unfilled placeholder
            whole = " ".join(f"{line}{wrapped}".split())
            tag = kind or next(iter(KIND_TAG.findall(CODE.sub("", whole))), "job")
            found.setdefault(cid, {"text": line.strip(), "kind": tag, "whole": whole})
    return found


KIND_TAG = re.compile(rf"\[({'|'.join(PROOF)})\]")  # a criterion's kind, read anywhere outside backticks


CRITERIA_HEADING = "Acceptance criteria"


def unparsed_criteria(c: Campaign, pid: str, *, filled: bool = True) -> str:
    """Why a quest file's criteria cannot be read, or "": its `## Acceptance criteria` heading is missing
    (the commonest slip is another title, which parses as no criteria and lands unchecked), or, when
    FILLED, the section still holds only the template's placeholder. `None ...` is a deliberate answer."""
    brief = c.home / c.meta / "quests" / f"{pid}.md"
    text = brief.read_text() if brief.exists() else ""
    if not re.search(rf"^## {CRITERIA_HEADING}\s*$", text, re.M):
        other = re.findall(r"^## (.*[Cc]riteri.*?)\s*$", text, re.M)
        seen = f" (it has `## {other[0]}`)" if other else ""
        return f"{pid}'s quest file has no `## {CRITERIA_HEADING}` heading{seen}: its criteria parse as none"
    if (
        filled
        and not criteria(c, pid)
        and re.search(r"^\s*[-*]\s*\**A\d+\b[^\n]*<", section(text, CRITERIA_HEADING), re.M)
    ):
        return f"{pid}'s `## {CRITERIA_HEADING}` still holds the template's placeholder: write its criteria (or `None`)"
    return ""


def proof(c: Campaign, p: Json, commits: list[str]) -> Callable[[str, str], list[str]]:
    """What keeps an Evidence row's text from proving a criterion of a kind, at one of these commits:
    a job criterion needs a job that passed at the code; an artifact one a `path` in the commit; a
    decision one an id from PLAN.md's Decisions table; a manual one only a non-empty row. Every job a row
    names must have passed, whatever its kind, and a `ci:JOB` by the land gate's rule (`ci_named`)."""
    repo = c.repo(p)
    job = job_problem(repo, commits, p)
    recorded = decisions(c)

    def check(kind: str, text: str) -> list[str]:
        # a manual criterion's jobs are shown, never gated (`evidence` says so)
        cited: list[str] = [] if kind == "manual" else list(dict.fromkeys(JOB_ID.findall(text)))
        why = [w for w in map(job, cited) if w]
        if cited and not why and all(mutant_only(x) for x in cited) and not ci_cited(text):
            why.append(f"{', '.join(cited)} fail without the fix: a job criterion also needs a run that passes")
        for name in ci_cited(text) if kind != "manual" else []:
            state = ci_named(c, p, commits, name)
            if state == "success":
                cited.append(f"ci:{name}")
            else:
                why.append(state)
        for path, quote in QUOTED.findall(text):
            if commits and not any(quoted(repo, k, path, quote) for k in commits):
                why.append(f'"{quote[:60]}" is not in {path} at {commits[0][:12]}')
        bare = QUOTE.sub("", text)  # what a quote says is never a path
        if kind == "job" and not cited:
            why.append(
                "names no job (a job criterion needs a job id or a `ci:JOB`; tag it [manual] or [artifact] otherwise)"
            )
        elif kind == "artifact":
            paths = re.findall(r"`([^`\s]+)`", bare)
            missing = [x for x in paths if not any(read_object(repo, f"{k}:{x}") for k in commits)]
            why += [f"{x} is not in {commits[0][:12]}" for x in missing] if commits else []
            words = [w.rstrip(".,;:") for w in re.findall(r"[\w./-]*[/.][\w./-]+", bare)]
            if not paths and not any(read_object(repo, f"{k}:{w}") for w in words for k in commits):
                why.append("names no file (an artifact criterion names a path in the repository)")
        elif kind == "decision" and not set(re.findall(r"[\w.-]+", text)) & recorded:
            why.append("names no decision in PLAN.md's Decisions table")
        return why

    return check


BARE_CI = re.compile(r"(?<![\w/])ci:([\w.+-]+)")  # a `ci:JOB` citation written without its backticks


def ci_cited(text: str) -> list[str]:
    """The CI jobs a row cites, `ci:JOB` or bare ci:JOB alike."""
    bare = (x.rstrip(".") for x in BARE_CI.findall(CODE.sub("", text)))
    return list(dict.fromkeys([*(x.strip() for x in CI_CITE.findall(text)), *bare]))


def mutant_only(jid: str) -> bool:
    """Whether job JID is a fails-without job: the half of a job criterion that shows the test fails."""
    d = jobs_dir() / jid
    return (d / "spec.json").exists() and bool(load_job(d)["spec"].get("fails_without"))


CODE = re.compile(r"`[^`]*`")
UNMET = re.compile(r"<|(pending|queued|running|failed|missing|open|todo|none)\b", re.I)
QUOTE = re.compile(r'"[^"]+"')
QUOTED = re.compile(r'`([^`\s]+)`:?\s*"([^"]+)"')  # `path`: "text the file holds"
_quotes: dict[tuple[str, str, str], str] = {}


def quoted(repo: Path, commit: str, path: str, quote: str) -> bool:
    """Whether PATH at COMMIT holds QUOTE, whitespace aside: evidence that cites what a record says,
    not only that the record exists."""
    key = (str(repo), commit, path)
    if key not in _quotes or not SHA.fullmatch(commit):
        _quotes[key] = " ".join(file_at(repo, commit, path).split())
    return " ".join(quote.split()) in _quotes[key]


JOB_ID = re.compile(r"\b\d{6}-\d{6}-[0-9a-f]{6}\b")


def job_problem(repo: Path | None, commits: list[str], quest: Json | None = None) -> Callable[[str], str]:
    """What is wrong with a job as evidence; "" when it, or the same job rerun, passed at the code of
    one of these commits in REPO (`campaign job rerun` makes that one command)."""

    def problem(jid: str) -> str:
        d = jobs_dir() / jid
        if not (d / "spec.json").exists():
            return f"{jid} is not a job on this machine"
        job = load_job(d)
        state = job["state"].get("state")
        if state != "done":
            return f"{jid} {state or 'has no result'}"
        if not job["spec"].get("commit"):
            return f"{jid} is unversioned"
        spec = job["spec"]
        views = [job] if repo is None else code_views(job, repo)
        if not views:
            return f"{jid} ran in {spec['repo']}, not the quest's repository"
        if spec.get("fails_without"):
            return mutant_reading(job, repo, commits, quest)
        for commit in commits:
            with contextlib.suppress(CampaignError, KeyError):
                twin = twin_at(spec, repo, commit, (quest or {}).get("files"))
                if twin and twin["state"].get("state") == "done":
                    return ""
        why = raced(job)
        return f"{jid} raced: {why}" if why else f"{jid} ran other code"

    return problem


def code_views(job: Json, repo: Path) -> list[Json]:
    """JOB as the quest's code in REPO sees it: itself when it ran there, else one job per ref that pins
    REPO, running at the ref's repository and commit (a fails-without job's mutant); none when it has
    no such ref."""
    spec = job["spec"]
    if same_repo(Path(spec.get("repo") or "/"), repo):
        return [job]
    return [{**job, "spec": {**spec, **spec["refs"][k], "refs": dict[str, Json]()}} for k in quest_refs(spec, repo)]


def twin_at(spec: Json, repo: Path | None, commit: str, files: Sequence[str] | None) -> Json | None:
    """The job with SPEC's identity at COMMIT's code, or at the nearest ancestor whose evidence carries
    there (`job_at`). For a job that ran outside REPO, its refs into REPO move to that commit (the job's
    own commit stays) and the ancestors are REPO's."""
    pins: list[str] = [] if repo is None or same_repo(Path(spec["repo"]), repo) else quest_refs(spec, repo)
    if not pins:
        return job_at(spec, commit, merged=True, files=files)
    scope = quest_globs(spec) if files is None else files
    carried = carried_ancestors(
        Path(spec["refs"][pins[0]]["repo"]), commit, spec, tested_docs(spec), merged=True, files=scope
    )
    for k in [commit, *(x for x, _, _ in carried)]:
        refs = {n: {**r, "commit": k} if n in pins else r for n, r in spec["refs"].items()}
        twin = job_with_key({**spec, "refs": refs})
        if twin is not None and twin["state"].get("state") == "done":
            return twin
    return None


def ci_named(c: Campaign, p: Json, commits: list[str], name: str) -> str:
    """ "success" when CI job NAME passed at one of COMMITS by the land gate's rule (`ci_gate`: its own
    runs, else those of a commit before clean merges from main); else why not, at the first."""
    repo = c.repo(p)
    first = "no commit"
    for i, k in enumerate(commits):
        state = ci_gate(c, p, k, lambda x: ci_job(repo, x, name)).state
        if state == "success":
            return state
        first = state if i == 0 else first
    return first


HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+")
WHOLE = [[0, 1 << 62]]  # a file changed with no line ranges (binary, a mode): all of it


def hunks(repo: Path, a: str, b: str) -> dict[str, list[list[int]]]:
    """Each file B changes from A, with the line ranges [first, end) of A that it changes (`diff -U0`)."""

    def ask() -> dict[str, list[list[int]]]:
        out: dict[str, list[list[int]]] = {}
        path = ""
        for line in git(repo, "diff", "-U0", "--no-color", "--no-renames", "--no-ext-diff", a, b).splitlines():
            if line.startswith("diff --git a/"):
                path = line[len("diff --git a/") :].rpartition(" b/")[0]
                out[path] = []
            elif path and (m := HUNK.match(line)):
                start = int(m[1])
                out[path].append([start, start + max(int(m[2] if m[2] is not None else 1), 1)])
        return out

    found: dict[str, list[list[int]]] = on_commits(("hunks", str(repo), a, b), ask)
    return found


MUTATES = re.compile(r"\bsed\b[^|;&]*\s-i|\bperl\b[^|;&]*\s-\w*i|\bpatch\b|\bgit\s+apply\b")  # an edit in a command


def main_code(repo: Path, commit: str, head: str, quest: Json | None) -> bool:
    """Whether COMMIT is main's code, not the quest's: on main and off HEAD's history, at or before the
    quest's base, or off its own first-parent line since (merged from main). An increment leaves the
    quest's own commits its own. Without the quest, whatever main's history holds."""
    main = main_branch(repo)
    on_main = has_ref(repo, main) and ancestor(repo, commit, rev(repo, main))
    if not ancestor(repo, commit, head):
        return on_main
    base = (quest or {}).get("base", "")
    if not base:
        return on_main and ancestor(repo, commit, merge_base(repo, rev(repo, main), head))
    if ancestor(repo, commit, base):
        return True
    line = on_commits(
        ("first-parent", str(repo), base, head), lambda: git(repo, "rev-list", "--first-parent", f"{base}..{head}")
    )
    return commit not in line.split()


def in_repo(h: Campaign, quest: Json, repo: Path) -> Json:
    """QUEST as REPO's history reads it: its `base` is a commit of the quest's own repository, so in
    another it has none, and `main_code` takes that repository's merge base of main and the head."""
    return quest if same_repo(repo, h.repo(quest)) else {k: v for k, v in quest.items() if k != "base"}


def differ(repo: Path, a: str, b: str) -> list[str]:
    """Paths that differ between the trees of A and B, a rename as its two paths."""
    return list(
        on_commits(
            ("differ", str(repo), a, b),
            lambda: [x for x in git(repo, "diff", "--name-only", "--no-renames", a, b).splitlines() if x],
        )
    )


def set_moved(repo: Path, since: str, head: str, quest: Json | None) -> list[str]:
    """The quest's files (its file set, else any code) that changed from SINCE to HEAD."""
    files = (quest or {}).get("files") or []
    moved = [x for x in differ(repo, since, head) if not x.startswith(".campaign/")]
    return [x for x in moved if not files or any(fnmatch.fnmatch(x, g) for g in files)]


@functools.cache
def ran_at(repo: Path, head: str, at: int) -> str:
    """The commit on HEAD's first-parent line that was the head at time AT (its newest commit by then)."""
    if not at:
        return ""
    ask = lambda: git(repo, "rev-list", "-1", "--first-parent", f"--before={at}", head)  # noqa: E731
    return str(on_commits((f"ran-at {at}", str(repo), head), ask))


def own_line(repo: Path, spec: Json, quest: Json | None, head: str) -> str:
    """The head of the line a job ran on: its task's branch while it lives, the head the task merged
    at after; HEAD for a quest's job."""
    t = (quest or {}).get("tasks", {}).get(spec.get("task") or "")
    if not t:
        return head
    if t.get("branch") and has_ref(repo, t["branch"]):
        return rev(repo, t["branch"])
    return t.get("merged") or head


def scratch(path: str) -> bool:
    """Whether PATH is agents' scratch work (under `.scratch/`): a mutant's mutated code never, and
    code to `doc_path` (CI, reviews and carries) still, as a tree walker reads it."""
    return path.split("/", 1)[0] == ".scratch"


def mutant_moved(spec: Json, head: str, quest: Json | None = None) -> list[str]:
    """Where a fails-without job's evidence changed by HEAD: [] while its result holds.
    - A mutant or revert commit (off HEAD's history) reverts the lines its diff from its parent
      changes; the files its command names (`names_path`: the test it ran) count whole, a rename as
      a change.
    - One whose change was the head's when it ran (the new test on its base, cut from the line it ran
      on: the quest's, or its task's, `own_line`), or a run at main's code with the quest's code from a
      ref, moves with any change to the quest's code (`lapsed`) since it ran. One cut from another
      line is a revert.
    - A run at the quest's own commit mutates, in its command, the files it names; a mutation the
      command does not show (a script, a binary) moves with any change to the quest's code.
    - Any other run at main's code lacks the whole fix, which the head's own runs test."""
    repo, commit, cmd, cwd = Path(spec["repo"]), spec["commit"], spec["cmd"], spec.get("cwd") or ""
    code_to, reads = job_code(spec, tested_docs(spec)), job_reads(read_scope(spec))

    def named(paths: Collection[str]) -> list[str]:
        return [x for x in paths if names_path(cmd, cwd, x)]

    def lapsed(since: str) -> list[str]:  # the quest's code: its file set, docs and scratch it does not read aside
        return [x for x in set_moved(repo, since, head, quest) if reads(x) or (code_to(x) and not scratch(x))]

    if main_code(repo, commit, head, quest):
        cuts = [r["commit"] for r in spec.get("refs", {}).values() if same_repo(Path(r["repo"]), repo)]
        return [x for k in cuts for x in lapsed(k)]
    if ancestor(repo, commit, head):
        moved = set_moved(repo, commit, head, None)
        if named(moved) or MUTATES.search(cmd):
            return named(moved)
        return lapsed(commit)
    parent = parent_of(repo, commit) or die(f"{repo}: {commit} has no parent")
    mutation, moved = hunks(repo, parent, commit), hunks(repo, parent, head)
    then = ran_at(repo, own_line(repo, spec, quest, head), int(float(spec.get("submitted") or 0)))
    unchanged = [x for x in mutation if x not in differ(repo, commit, then or head)]
    if unchanged and (not then or ancestor(repo, parent, then)):  # the head's own change, on its base
        return lapsed(then) if then else unchanged
    lines = [
        x
        for x, ranges in mutation.items()
        if x in moved and any(a < d and c < b for a, b in ranges or WHOLE for c, d in moved[x] or WHOLE)
    ]
    return lines + [x for x in named(moved) if x not in mutation]


def mutant_reading(job: Json, repo: Path | None, commits: list[str], quest: Json | None = None) -> str:
    """The one reading of a fails-without job at COMMITS of the quest's REPO: "" when it counts (it
    failed without the fix and its mutation still holds), else why not. `evidence`'s rows, the land
    gate's tagged rows and `job rerun`'s 'still holds' all ask it."""
    views = [job] if repo is None else code_views(job, repo)  # through a ref, the ref's commit is the mutant
    if not views:
        return f"{job['id']} ran in {job['spec'].get('repo')}, not the quest's repository"
    if fails_without_met(job) and any(mutant_holds(v, commits, quest) for v in views):
        return ""
    return stale_mutant(views[0], commits, quest)


def mutant_holds(job: Json, commits: list[str], quest: Json | None = None) -> bool:
    """Whether a fails-without job's result holds at one of COMMITS (mutant_moved finds nothing)."""
    for k in commits:
        with contextlib.suppress(CampaignError, KeyError):
            if not mutant_moved(job["spec"], k, quest):
                return True
    return False


def stale_mutant(job: Json, commits: list[str], quest: Json | None = None) -> str:
    """Why a fails-without job is no evidence at COMMITS: it never failed without the fix, or the code
    its mutation reverts, or the test it ran, changed since."""
    if not fails_without_met(job):
        return fails_without_why(job)
    moved: list[str] = []
    with contextlib.suppress(CampaignError, KeyError):
        moved = mutant_moved(job["spec"], commits[0], quest) if commits else []
    where = f" ({', '.join(moved[:4])})" if moved else ""
    at = f" at {commits[0][:12]}" if commits else ""
    return f"{job['id']}: the code its mutation reverts, or its test, changed{where}: submit a mutant of the code{at}"


def evidence(
    journals: dict[str, str], wanted: dict[str, Json], check: Callable[[str, str], list[str]] | None = None
) -> dict[str, list[Json]]:
    """Each criterion's rows in the journals' Evidence tables (the quest's and its tasks'): which
    journal, what it cites, and whether that is evidence: a row whose other cells are not empty, a
    <placeholder>, pending or failed, and that `check` finds proves its criterion's kind."""
    rows: dict[str, list[Json]] = {x: [] for x in wanted}
    for name, text in journals.items():
        for row in section(text, "Evidence").splitlines():
            cells = table_cells(row)
            if len(cells) < 2 or cells[0].startswith("<"):
                continue
            rest = [x for x in cells[1:] if x]
            met = bool(rest) and not any(UNMET.match(x) or set(x) <= set("-: ") for x in rest)
            for cid in re.findall(r"\bA\d+\b", cells[0]):
                if cid in rows:
                    why = check(wanted[cid]["kind"], " ".join(rest)) if met and check else []
                    shown = " | ".join(rest)
                    if wanted[cid]["kind"] == "manual" and (jobs := list(dict.fromkeys(JOB_ID.findall(shown)))):
                        shown += f" (jobs {', '.join(jobs)} shown, not gated: a [manual] criterion is read by hand)"
                    rows[cid].append({"journal": name, "evidence": shown, "met": met and not why, "why": why})
    return rows


def citations(journals: dict[str, str], wanted: Collection[str]) -> dict[str, list[tuple[str, str]]]:
    """Each criterion's cited jobs, (journal, job id), from the rows of the journals' Evidence tables
    that name it."""
    out: dict[str, list[tuple[str, str]]] = {}
    for name, text in journals.items():
        for row in section(text, "Evidence").splitlines():
            cells = table_cells(row)
            if len(cells) < 2:
                continue
            for jid in dict.fromkeys(JOB_ID.findall(" ".join(cells[1:]))):
                for cid in re.findall(r"\bA\d+\b", cells[0]):
                    if cid in wanted:
                        out.setdefault(cid, []).append((name, jid))
    return out


def cited_in_flight(journals: dict[str, str], wanted: Collection[str]) -> dict[str, Json]:
    """For each criterion whose Evidence rows cite a job still queued or running, a row that keeps it
    unmet: its proof is not in yet, whatever else proves it."""
    out: dict[str, Json] = {}
    for cid, cited in citations(journals, wanted).items():
        for name, jid in cited:
            d = jobs_dir() / jid
            state = load_job(d)["state"].get("state") if (d / "spec.json").exists() else None
            if state in ("queued", "running"):
                flight = out.setdefault(cid, {"journal": name, "evidence": "", "met": False, "why": []})
                flight["why"].append(f"{jid} {state}: land waits for its result")
    return out


NO_RESULT = (124, 125, *NO_RUN)  # invalid or past its deadline, could not run, could not start


def failed_run(job: Json) -> bool:
    """Whether a job is counter-evidence wherever its code is: its command failed (exit nonzero, not
    124-127, which mean no result) and it is not a fails-without job, whose failure is its pass."""
    st = job["state"]
    return (
        st.get("state") == "failed"
        and st.get("exit") not in (None, 0, *NO_RESULT)
        and not job["spec"].get("fails_without")
    )


def failed_at(
    repo: Path, commits: list[str], runs: list[tuple[Json, bool]], files: Sequence[str]
) -> dict[str, dict[str, str]]:
    """Each of COMMITS at whose code one of RUNS failed (`failed_run`), with each failed job's id and
    why: where the same job's pass would count by its code (`placed_at`), across merges from main when
    the run's MERGED says so. A later run that passed at that code changes nothing."""
    out: dict[str, dict[str, str]] = {}
    for j, merged in {j["id"]: (j, m) for j, m in runs}.values():
        spec = j["spec"]
        if not spec.get("commit") or not failed_run(j) or not same_repo(Path(spec.get("repo") or "/"), repo):
            continue
        key = spec.get("key") or ""
        for k in commits:
            with contextlib.suppress(CampaignError, KeyError):
                if placed_at(spec, k, merged=merged, files=files, key=key):
                    why = f"{j['id']} failed (exit {j['state'].get('exit')}) at the code of {k[:12]}"
                    clear = (
                        f"a commit that changes that code clears it, or the lead's `land --waive {j['id']} --reason R`"
                    )
                    out.setdefault(k, {})[j["id"]] = f"{why}: {clear}"
    return out


def check_runs(c: Campaign, p: Json, text: str, jobs: list[Json]) -> list[tuple[Json, bool]]:
    """The failed runs among JOBS of the one gate check a criterion's TEXT names (`named_check`):
    jobs of the identity `verify` queues it with (`check_spec`: its build and behavioral flag too), in
    any directory of the quest's repository, each with whether it carries across merges from main by
    `job_for_check`'s rule (`failed_at` places them)."""
    names = list(dict.fromkeys(NAMED_CHECK.findall(text)))
    check = {x["name"]: x for x in gates(p)}.get(names[0]) if len(names) == 1 else None
    if check is None or check["cmd"].startswith(CI_CHECK):
        return []
    want = run_identity(check_spec(c.repo(p), "", check))  # its commit aside, as run_identity is
    merged = ci_covers(c) or not build_test(check)
    return [(j, merged) for j in jobs if failed_run(j) and run_identity(j["spec"]) == want]


def run_identity(spec: Json) -> list[Any]:
    """What makes two jobs runs of one command, their code aside: a gate check's job is any job with
    its `check_spec` command, level, inputs, environment and build, and no directory or other repository."""
    fields = ("cmd", "cwd", "level", "inputs", "env", "refs", "build")
    return [spec.get(k) or None for k in fields]


def stray_rows(journals: dict[str, str], wanted: Collection[str]) -> list[str]:
    """Criterion rows (a table row whose first cell names a criterion) under another heading than
    Evidence, where landing never reads them."""
    found: list[str] = []
    for name, text in journals.items():
        heading = ""
        for line in text.splitlines():
            if line.startswith("## "):
                heading = line[3:].strip()
            elif heading != "Evidence" and line.lstrip().startswith("|"):
                ids = [x for x in re.findall(r"\bA\d+\b", table_cells(line)[0]) if x in wanted]
                if ids:
                    where = f"under `## {heading}`" if heading else "above every heading"
                    found.append(
                        f"{name}'s journal has a row for {', '.join(ids)} {where}: landing reads only `## Evidence`"
                    )
    return found


def evidence_shape(spec: Json) -> str:
    """A job up to its code: what a tag names, so each run of the same job at later code counts."""
    refs = sorted((name, r.get("repo")) for name, r in spec.get("refs", {}).items())
    fields = [spec.get(k) for k in ("repo", "cmd", "cwd", "level", "inputs")]
    build = [spec["build"]] if spec.get("build") else []
    return json.dumps([*fields, refs, sorted(spec.get("env", {}).items()), *build])


def tagged(c: Campaign, pid: str, jobs: list[Json]) -> dict[str, Json]:
    """Each criterion the quest's jobs are tagged for (`job submit --for`): the newest job of each
    tagged command ("runs"), every job tagged to pass ("ran"), and the jobs tagged as failing without
    the fix ("fails")."""

    def index(jobs: list[Json]) -> dict[tuple[Any, Any], list[tuple[Json, Json]]]:
        tags: dict[tuple[Any, Any], list[tuple[Json, Json]]] = {}
        for j in sorted(jobs, key=lambda j: j["spec"].get("submitted", 0)):
            for t in j.get("tags", []):
                tags.setdefault((t.get("campaign"), t.get("quest")), []).append((j, t))
        return tags

    out: dict[str, Json] = {}
    for j, t in derived(jobs, "tags", index).get((c.ident, pid), []):
        for cid in t.get("for", []):
            entry = out.setdefault(cid, {"runs": {}, "ran": [], "fails": []})
            if t.get("fails_without"):
                entry["fails"].append(j)
            else:
                entry["runs"][evidence_shape(j["spec"])] = j
                entry["ran"].append(j)
    return out


NAMED_CHECK = re.compile(r"`([\w.:-]+)`\s+check\b")  # "the `unit` check" in a criterion's text


def named_check(c: Campaign, p: Json, text: str, commits: list[str]) -> Json | None:
    """The evidence of the one gate check a criterion's text names ("the `unit` check"): its job or CI
    job passed at one of COMMITS' code. None when the text names no check."""
    names = list(dict.fromkeys(NAMED_CHECK.findall(text)))
    if not names:
        return None
    checks = {x["name"]: x for x in gates(p)}
    if len(names) > 1 or names[0] not in checks:
        why = f"names {', '.join(names)}: a criterion names one gate check of its quest ({', '.join(checks)})"
        return {"journal": "checks", "evidence": "", "met": False, "why": [why]}
    check, repo = checks[names[0]], c.repo(p)
    for k in commits:
        if check["cmd"].startswith(CI_CHECK):
            if ci_named(c, p, [k], check["cmd"][len(CI_CHECK) :].strip()) == "success":
                return {"journal": "checks", "evidence": check["cmd"], "met": True, "why": []}
            continue
        job = job_for_check(repo, k, check, c.state.get("tested_docs", []), ci=ci_covers(c), files=p["files"])
        if job and job["state"].get("state") == "done":
            return {"journal": "checks", "evidence": f"{job['id']} (the {names[0]} check)", "met": True, "why": []}
    at = f" at {commits[0][:12]}" if commits else ""
    return {"journal": "checks", "evidence": "", "met": False, "why": [f"the {names[0]} check has not passed{at}"]}


def fails_without_met(j: Json) -> bool:
    """Whether a job tagged --fails-without shows the test failing where the fix is missing, by the
    rule of its own record: a current job's log shows a test that ran and failed (`fails_without_miss`,
    re-read here, so a record finished under an older rule is judged by this one); an older
    job's self-inverted command exited 0; never a raced slot job (`raced`: its failure may be
    another commit's build)."""
    st = j["state"]
    if st.get("state") != "done" or raced(j):
        return False
    return j["spec"].get("fails_without", 0) < FAILS_WITHOUT or not fails_without_miss(st, job_log(j))


def job_log(j: Json) -> Path | None:
    """The log of job J's last attempt, which a fails-without record is re-read by; None for no job dir."""
    return attempt_dir(j) / "log" if j.get("dir") else None


def fails_without_why(j: Json) -> str:
    st, v = j["state"], j["spec"].get("fails_without", 0)
    state = st.get("state")
    if raced(j):
        return f"{j['id']} raced: {raced(j)}"
    if state == "failed" and v < FAILS_WITHOUT:
        return f"{j['id']} exited {st.get('exit')}: its command had to exit 0 where the fix is missing"
    if state in ("done", "failed") and v >= FAILS_WITHOUT:
        why = (state == "failed" and st.get("note")) or fails_without_miss(st, job_log(j))
        return f"{j['id']} {state}: {why or 'it did not fail without the fix'}"
    return f"{j['id']} {state}: no result yet" if state in ("queued", "running") else f"{j['id']} {state}"


def invalid_fails_without(j: Json) -> str:
    """Why a --fails-without job that ended proves nothing by its own record (`fails_without_met`), with
    the remedy; "" when it counts or has no result yet. A criterion it keeps unmet names it in its gap
    and lists it among the runs `land --waive` accepts (`tagged_row`'s "failed"), both by this call."""
    if j["state"].get("state") not in ("done", "failed") or fails_without_met(j):
        return ""
    return (
        f"{fails_without_why(j)}: an invalid fails-without, it proves nothing: submit one whose log fails a test, "
        f"or the lead's `land --waive {j['id']} --reason R`"
    )


def tagged_row(
    repo: Path, commits: list[str], entry: Json, named: Json | None = None, quest: Json | None = None, *, cid: str = ""
) -> Json:
    """A tagged criterion's evidence: a run of one of its tagged jobs, or the check its text names,
    that passed at one of COMMITS' code (across merges from main), and, when any is tagged, a
    fails-without job that exited 0. Without one, its invalid fails-without jobs (`invalid_fails_without`)
    keep it unmet, listed in "failed"."""
    passed: list[str] = [named["evidence"]] if named and named["met"] else []
    why: list[str] = []
    for j in entry["runs"].values():
        mine = bool(code_views(j, repo))
        twin = None
        for k in commits if mine else []:
            with contextlib.suppress(CampaignError, KeyError):
                found = twin_at(j["spec"], repo, k, (quest or {}).get("files"))
                twin = twin or (found if found and found["state"].get("state") == "done" else None)
        state = j["state"].get("state")
        if twin is not None:
            passed.append(twin["id"] + (f" ({docs_note(twin)})" if docs_note(twin) else ""))
        elif not mine:
            why.append(f"{j['id']} ran in {j['spec'].get('repo')}, not the quest's repository")
        elif raced(j):
            why.append(f"{j['id']} raced: {raced(j)}")
        else:
            why.append(f"{j['id']} ran other code" if state == "done" else f"{j['id']} {state}")
    readings = {j["id"]: mutant_reading(j, repo, commits, quest) for j in entry["fails"]}
    fails = [i for i, w in readings.items() if not w]
    invalid = {j["id"]: w for j in entry["fails"] if readings[j["id"]] and (w := invalid_fails_without(j))}
    if entry["fails"] and not fails:
        why += [invalid.get(i) or w for i, w in readings.items()]
    if fails and not passed:
        why.append(f"{', '.join(fails)} fail without the fix: no run tagged --for {cid or 'it'} passed here")
    text = ", ".join(passed) + (f"; fails without: {', '.join(fails)}" if fails else "")
    met = bool(passed) and (bool(fails) or not entry["fails"])
    row: Json = {"journal": "jobs", "evidence": text or "none passed", "met": met, "why": [] if met else why}
    return {**row, "failed": list(invalid)} if invalid and not fails else row


def ci_row(c: Campaign, p: Json, commits: list[str], ci: bool) -> Json:
    """A [ci] criterion's evidence: the land gate's CI check (`ci_gate`), green at one of COMMITS, or
    waived by `land --no-ci` (CI false)."""
    if not ci:
        return {"journal": "ci", "evidence": "CI waived by --no-ci", "met": True, "why": []}
    if not ci_covers(c):
        return {"journal": "ci", "evidence": "", "met": False, "why": ["the campaign runs no CI (`config ci=github`)"]}
    why = ""
    for k in commits:
        why, at, carried = ci_gate(c, p, k)
        if why == "success":
            via = f" (carried to {k[:12]} across clean merges)" if carried else ""
            return {"journal": "ci", "evidence": f"CI green at {at[:12]}{via}", "met": True, "why": []}
    return {
        "journal": "ci",
        "evidence": "",
        "met": False,
        "why": [f"CI at {commits[0][:12]}: {why}" if commits else "no commit"],
    }


def criteria_evidence(
    c: Campaign,
    pid: str,
    commits: list[str],
    journals: dict[str, str],
    jobs: list[Json] | None = None,
    *,
    ci: bool = True,
    waived: Collection[str] = (),
) -> dict[str, list[Json]]:
    """Each criterion's evidence at one of COMMITS: the jobs tagged for it or the gate check its text
    names, CI for a [ci] one (waived when not CI), else its rows in the journals' Evidence tables
    (journals written before tags, and the other kinds). A job criterion is met only at a commit where
    no run tagged for it, cited in its rows or of the check its text names failed at the code
    (`failed_at`) and no invalid fails-without job keeps it unmet (`tagged_row`), but the WAIVED jobs
    (`land --waive`); its failure row lists them ("failed"). A row citing a job still queued or running
    keeps its criterion unmet (`cited_in_flight`)."""
    commits = list(dict.fromkeys(commits))  # a repeated tip is one commit
    wanted = criteria(c, pid)
    p = c.quests[pid]
    every = all_jobs() if jobs is None else jobs
    tags = {
        x: {**t, "fails": [j for j in t["fails"] if j["id"] not in waived]}
        for x, t in tagged(c, pid, every).items()
        if wanted.get(x, {}).get("kind") == "job"
    }
    by_id = {j["id"]: j for j in every}
    cited = citations(journals, wanted)
    against: dict[str, dict[str, dict[str, str]]] = {}
    for x in (x for x, w in wanted.items() if w["kind"] == "job"):
        runs = [
            *((j, True) for j in tags.get(x, {}).get("ran", [])),
            *((j, True) for j in filter(None, (cited_job(by_id, j) for _, j in cited.get(x, [])))),
            *check_runs(c, p, wanted[x]["whole"], every),
        ]
        runs = [(j, m) for j, m in runs if j["id"] not in waived]
        if blocked := failed_at(c.repo(p), commits, runs, p["files"]):
            against[x] = blocked
    groups: dict[tuple[str, ...], list[str]] = {}
    for x in wanted:  # each criterion at the commits nothing failed at, or at all when it failed at each
        groups.setdefault(tuple(k for k in commits if k not in against.get(x, {})) or tuple(commits), []).append(x)
    found: dict[str, list[Json]] = {}
    for at, xs in groups.items():
        found.update(evidence_at(c, p, list(at), journals, {x: wanted[x] for x in xs}, tags=tags, ci=ci))
    for x, blocked in against.items():
        rows = found[x] if len(blocked) < len(commits) else [{**r, "met": False} for r in found[x]]
        ids = list(dict.fromkeys(jid for k in commits for jid in blocked.get(k, {})))
        why = list(dict.fromkeys(w for k in commits for w in blocked.get(k, {}).values()))
        found[x] = [*rows, {"journal": "jobs", "evidence": "", "met": False, "why": why, "failed": ids}]
    for x, flight in cited_in_flight(journals, [x for x, w in wanted.items() if w["kind"] != "manual"]).items():
        found[x] = [flight, *({**r, "met": False} for r in found[x])]
    return {x: found[x] for x in wanted}


def waivers(
    c: Campaign, pid: str, target: str, journals: dict[str, str], *, waive: list[str], reason: str
) -> dict[str, str]:
    """`land --waive JOB --reason R`: each job WAIVE names, with the reason, when it is a failed run or
    an invalid fails-without that keeps a criterion of the quest unmet at TARGET (a row's "failed", which
    the gap names by the same reading); else it refuses."""
    if not waive:
        return {}
    if not reason:
        die("--waive needs --reason: why the failed run says nothing about the code")
    rows = criteria_evidence(c, pid, [target], journals)
    failed = {jid for found in rows.values() for r in found for jid in r.get("failed", [])}
    for jid in waive:
        if jid not in failed:
            named = f" ({', '.join(sorted(failed))})" if failed else ""
            die(
                f"--waive {jid}: not a failed run or invalid fails-without keeping a criterion of {pid} unmet at {target[:12]}{named}"
            )
    return dict.fromkeys(waive, reason)


def cited_job(by_id: dict[str, Json], jid: str) -> Json | None:
    """A cited job's record: from the jobs read, else this machine's store; None when it has none."""
    d = jobs_dir() / jid
    return by_id.get(jid) or (load_job(d) if (d / "spec.json").exists() else None)


def evidence_at(
    c: Campaign,
    p: Json,
    commits: list[str],
    journals: dict[str, str],
    wanted: dict[str, Json],
    *,
    tags: dict[str, Json],
    ci: bool,
) -> dict[str, list[Json]]:
    """What proves each of WANTED at one of COMMITS, failures aside (`criteria_evidence`)."""
    repo = c.repo(p)
    rows = evidence(
        journals, {x: w for x, w in wanted.items() if x not in tags and w["kind"] != "ci"}, proof(c, p, commits)
    )
    named = {x: named_check(c, p, w["whole"], commits) for x, w in wanted.items() if w["kind"] == "job"}
    ran = ci_row(c, p, commits, ci) if any(w["kind"] == "ci" for w in wanted.values()) else {}
    cited, problem = citations(journals, [x for x in wanted if x in tags]), job_problem(repo, commits, p)
    for x in (x for x in wanted if x in tags):
        rows[x] = [
            untagged_hint(tagged_row(repo, commits, tags[x], named.get(x), p, cid=x), x, tags[x], cited, problem)
        ]
    return {
        x: rows[x] if x in tags else [ran] if w["kind"] == "ci" else [n for n in [named.get(x)] if n] + rows[x]
        for x, w in wanted.items()
    }


def untagged_hint(
    row: Json, cid: str, entry: Json, cited: dict[str, list[tuple[str, str]]], problem: Callable[[str], str]
) -> Json:
    """A tagged criterion's ROW, unmet, with a gap line first for each job its journal rows cite that
    passes here (PROBLEM finds nothing) but is not tagged for it: tagged jobs decide it."""
    if row["met"]:
        return row
    mine = {j["id"] for j in [*entry["ran"], *entry["fails"]]}
    loose = [jid for jid in dict.fromkeys(j for _, j in cited.get(cid, [])) if jid not in mine and not problem(jid)]
    hints = [f"{jid} passes here but is not tagged --for {cid}: tag it (resubmit it with --for {cid})" for jid in loose]
    return {**row, "why": [*hints, *row["why"]]} if hints else row


def unmet_why(rows: dict[str, list[Json]], unproven: Collection[str]) -> str:
    """What keeps each unproven criterion unmet, for the landing gap that lists them: the jobs and
    paths its rows name and why, or that nothing it cites proves it."""
    out = []
    for cid in unproven:
        why = list(dict.fromkeys(w for r in rows.get(cid, []) for w in r["why"])) or ["nothing cited proves it"]
        out.append(f"{cid}: {', '.join(why)}")
    return "; ".join(out)


def evidence_table(rows: dict[str, list[Json]]) -> list[str]:
    """The journal's Evidence table, generated: what proves each criterion, or what it lacks."""
    out = ["| Criterion | Evidence |", "|---|---|"]
    for cid, found in rows.items():
        met = [r["evidence"] for r in found if r["met"]]
        lacks = "; ".join(w for r in found for w in r["why"]) or "no evidence yet"
        out.append(f"| {cid} | {'; '.join(met) if met else f'<{lacks}>'} |")
    return out


def criteria_for(c: Campaign, pid: str, given: str | Sequence[str] | None) -> list[str]:
    """--for IDS, checked against the quest file: a job proves only job criteria. A repeated --for
    (a list) appends, each one comma-separated."""
    wanted = criteria(c, pid)
    given = ",".join([given] if isinstance(given, str) else given or [])
    ids = list(dict.fromkeys(csv(given)))
    if ids and not wanted and (why := unparsed_criteria(c, pid)):
        die(f"--for {given}: {why}")
    for cid in ids:
        if cid not in wanted:
            die(f"--for {cid}: {pid}'s quest file has no criterion {cid} (it has {', '.join(wanted) or 'none'})")
        if wanted[cid]["kind"] == "ci":
            die(f"--for {cid}: a [ci] criterion is met by CI at the landed commit, not by a job")
        if wanted[cid]["kind"] != "job":
            die(f"--for {cid}: an [{wanted[cid]['kind']}] criterion is proven in the journal, not by a job")
    return ids


def replaced_citations(journals: dict[str, str], jobs: list[Json]) -> list[Json]:
    """Evidence rows citing a job a newer one of its shape replaced: at its code or a descendant,
    submitted later, ended, and cited by no journal of the quest. The row should name that result."""
    by_id = {j["id"]: j for j in jobs}
    shapes = {j["id"]: shape(j["spec"]) for j in jobs}
    cited = {x for text in journals.values() for x in JOB_ID.findall(section(text, "Evidence"))}
    out: list[Json] = []
    for name, text in journals.items():
        for row in section(text, "Evidence").splitlines():
            cells = table_cells(row)
            if len(cells) < 2 or cells[0].startswith("<"):
                continue
            for jid in dict.fromkeys(JOB_ID.findall(" ".join(cells[1:]))):
                old = by_id.get(jid)
                if old is None:
                    continue
                newer = [
                    j
                    for j in jobs
                    if shapes[j["id"]] == shapes[jid]
                    and j["spec"].get("submitted", 0) > old["spec"].get("submitted", 0)
                    and j["state"].get("state") in ("done", *FAILED)
                    and descends(old["spec"], j["spec"])
                ]
                if newer and not cited & {j["id"] for j in newer}:
                    n = max(newer, key=lambda j: j["spec"].get("submitted", 0))
                    out.append(
                        {
                            "journal": name,
                            "criteria": cells[0],
                            "job": jid,
                            "by": n["id"],
                            "state": n["state"].get("state"),
                            "commit": str(n["spec"].get("commit", ""))[:12],
                        }
                    )
    return out
