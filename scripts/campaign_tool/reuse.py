"""Evidence reuse: which job speaks for a commit (its own run, an ancestor's, a twin whose read set is
unchanged), and queueing jobs."""

from __future__ import annotations

import codecs
import contextlib
import fnmatch
import functools
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from .core import (
    HEAVY,
    CampaignError,
    Json,
    campaign_dir,
    die,
    fingerprint,
    git,
    jobs_dir,
    plural,
    read_json,
    read_json_shared,
    write_json,
)
from .jobs import (
    ALL,
    BUILD_FILES,
    Line,
    _jobs,
    all_jobs,
    ask,
    guards,
    job_dirs,
    job_key,
    job_of,
    job_reads,
    key_links,
    load_job,
    moved_since,
    mover,
    outside_only,
    read_scope,
    read_stamp,
    runs_on,
    shown,
    slot_code,
    slot_of,
    touches,
)
from .repo import ancestor, blobs, changed, is_meta, main_branch, merge_base, on_commits, rev, tree_map


def own_blobs(repo: Path, main_head: str, commit: str) -> dict[str, str]:
    """The quest's own code changes at COMMIT (path -> blob), against its merge base with main."""
    base = merge_base(repo, main_head, commit)
    return blobs(repo, commit, [x for x in changed(repo, base, commit) if not is_meta(x)])


def job_for_check(
    repo: Path, commit: str, check: Json, tested: Sequence[str] = (), *, ci: bool = False, files: Sequence[str] = ()
) -> Json | None:
    """The job of a quest check at COMMIT's code. The build-test needs the exact code, documentation
    aside, unless CI at the exact commit (CI) tests the merge with main; every other check counts
    across merges from main that touch none of the quest's FILES nor a file it reads (`job_reads`)."""
    spec = check_spec(repo, commit, check)
    exact = build_test(check)
    return job_at(spec, commit, tested, exact=exact, merged=ci or not exact, files=files)


def check_spec(repo: Path, commit: str, check: Json) -> Json:
    """A quest check's job identity at COMMIT: the spec `verify` queues and `brief` and `land` look up,
    with the bytes of the scripts it names outside the checkout, its build and a behavioral check's
    QUIET_BEHAVIORAL=1 (as job submit --build and --behavioral); a check without them is as before."""
    from .jobcmds import PATH_TOKEN, script_digests  # noqa: PLC0415  # jobcmds imports this module

    cmd = check["cmd"]
    named = any(Path(x).expanduser().is_file() for x in PATH_TOKEN.findall(cmd))  # spares the git call
    return {
        "repo": str(repo),
        "commit": commit,
        "refs": {},
        "cmd": cmd,
        "cwd": "",
        "level": check["level"],
        "env": {"QUIET_BEHAVIORAL": "1"} if check.get("behavioral") else {},
        "scripts": script_digests(cmd, str(repo)) if named else {},
        **({"build": check["build"]} if check.get("build") else {}),
        **({"inputs": check["inputs"]} if check.get("inputs") else {}),
    }


def build_test(check: Json) -> bool:
    """Whether a check is the build-test, a gate check without inputs: `land` needs it at the exact code."""
    return not check.get("later") and not check.get("inputs")


# documentation, prose only: evidence outlives commits that change only these (.txt is often data)
DOC_PATHS = ("*.md", "*.mdx", "*.rst", "docs/*.txt", "site/*.txt", "website/*.txt")
DEPENDENCY_LISTS = ("requirements*.txt", "constraints*.txt")  # prose by extension, code by use
CODE_DIRS = ("tests", "test", "bench", "benches")  # what lies under these runs, whatever its extension
CARRY_DEPTH = 40  # how many first-parent commits back evidence is looked for (docs-only commits, merges from main)


def doc_path(path: str, tested: Sequence[str] = ()) -> bool:
    """Whether PATH is documentation (DOC_PATHS, outside CODE_DIRS; never a dependency list or a build
    file) that no TESTED glob (config `tested_docs`: docs that tests execute) matches. Job-free: what a
    job reads besides is `job_code`'s."""
    return docs_only(path, tuple(tested))


@functools.lru_cache(maxsize=1 << 16)
def docs_only(path: str, tested: tuple[str, ...]) -> bool:
    name = path.rsplit("/", 1)[-1]
    if any(fnmatch.fnmatchcase(path, g) for g in tested) or any(fnmatch.fnmatchcase(name, g) for g in BUILD_FILES):
        return False
    return prose(path)


WRITE_UPS = ("*.md", "*.mdx", "*.rst")  # prose no script reads as data (.txt often is)


def write_up(path: str) -> bool:
    """Whether PATH is a write-up: prose (`prose`) in markup, which a script beside it never reads."""
    return prose(path) and any(fnmatch.fnmatchcase(path.rsplit("/", 1)[-1], g) for g in WRITE_UPS)


def prose(path: str) -> bool:
    """Whether PATH is documentation by its name and place: DOC_PATHS outside CODE_DIRS, and no
    dependency list."""
    parts = path.split("/")
    if set(parts[:-1]) & set(CODE_DIRS) or any(fnmatch.fnmatchcase(parts[-1], g) for g in DEPENDENCY_LISTS):
        return False
    return any(fnmatch.fnmatchcase(path, g) for g in DOC_PATHS)


def job_code(spec: Json, tested: Sequence[str]) -> Callable[[str], bool]:
    """The paths that are code to job SPEC, as a test of a root-relative path: what it reads
    (`job_reads`), and every other path but the documentation `doc_path` finds. The one test:
    evidence carries across, and a script-made mutant holds across, changes to none."""
    reads = job_reads(read_scope(spec))
    return lambda path: reads(path) or not doc_path(path, tested)


def tested_docs(spec: Json) -> list[str]:
    """The `tested_docs` globs of the campaign that submitted SPEC (its "campaign" folder): the
    documentation its tests execute."""
    folder = spec.get("campaign")
    state = read_json_shared(campaign_dir(folder) / "state.json") if folder else None
    return list(state.get("tested_docs", [])) if isinstance(state, dict) else []


def quest_globs(spec: Json) -> list[str]:
    """The file set of the quest that submitted SPEC, from its campaign's state; none for another job."""
    folder, quest = spec.get("campaign"), spec.get("quest")
    state = read_json_shared(campaign_dir(folder) / "state.json") if folder and quest else None
    q = state.get("quests", {}).get(quest, {}) if isinstance(state, dict) else {}
    return list(q.get("files", []))


def from_main(repo: Path, commit: str, main_head: str) -> bool:
    """Whether COMMIT brings main's changes: a merge whose other parents main holds, or main's own."""
    parents: list[str] = on_commits(
        ("parents", str(repo), commit), lambda: git(repo, "rev-parse", f"{commit}^@").split()
    )
    if len(parents) > 1:
        return all(ancestor(repo, x, main_head) for x in parents[1:])
    return ancestor(repo, commit, main_head)


def carried_ancestors(
    repo: Path, commit: str, spec: Json, tested: Sequence[str], *, merged: bool, files: Sequence[str]
) -> list[tuple[str, list[str], int]]:
    """COMMIT's nearest first-parent ancestors whose evidence counts at COMMIT, each with the docs it
    ignores and the merges from main it crosses: every commit between changes only documentation the
    job does not read (`job_code`: no code to it), or, with MERGED, brings main's changes that touch
    none of the quest's FILES (its file set and own changes) nor a file the job reads (`job_reads`),
    whatever its level: a check's job and an evidence job carry by this one rule."""
    reads, code_to = job_reads(read_scope(spec)), job_code(spec, tested)
    line = on_commits(
        ("first-parents", str(repo), commit),
        lambda: git(repo, "rev-list", "--first-parent", f"--max-count={CARRY_DEPTH + 1}", commit).split(),
    )
    main_head = rev(repo, main_branch(repo)) if merged else ""
    own = set(own_code(repo, main_head, commit)) if merged else set()

    def touches(path: str) -> bool:
        return path in own or any(fnmatch.fnmatch(path, g) for g in files) or reads(path)

    out: list[tuple[str, list[str], int]] = []
    ignored: set[str] = set()
    merges, newer = 0, commit
    for older in line[1:]:
        paths = [x for x in changed(repo, older, newer) if not is_meta(x)]
        code = [x for x in paths if code_to(x)]
        if merged and from_main(repo, newer, main_head):
            if any(touches(x) for x in code):
                break
            merges += 1
        elif code:
            break
        else:
            ignored.update(paths)
        out.append((older, sorted(ignored), merges))
        newer = older
    return out


def job_at(
    spec: Json,
    commit: str,
    tested: Sequence[str] | None = None,
    *,
    exact: bool = False,
    merged: bool = False,
    files: Sequence[str] | None = None,
) -> Json | None:
    """The job with SPEC's identity at COMMIT's code; when none passed there, the one that passed at
    the nearest ancestor carried_ancestors finds (with MERGED, across merges from main), with "at"
    (that commit), "docs" (the paths it ignores) and "merged" (the merges it crosses); unless EXACT,
    then its read_twin. FILES is the quest's file set (default: the submitting quest's)."""
    found = job_with_key({**spec, "commit": commit})
    if found is not None and found["state"].get("state") == "done":
        return found
    globs = tested_docs(spec) if tested is None else tested
    scope = quest_globs(spec) if files is None else files
    for older, paths, merges in carried_ancestors(Path(spec["repo"]), commit, spec, globs, merged=merged, files=scope):
        twin = job_with_key({**spec, "commit": older})
        if twin is not None and twin["state"].get("state") == "done":
            return {**twin, "at": older, **({"docs": paths} if paths else {}), **({"merged": merges} if merges else {})}
    return (None if exact else read_twin(spec, commit)) or found


def placed_at(spec: Json, commit: str, *, merged: bool, files: Sequence[str], key: str = "") -> bool:
    """Whether SPEC's result counts at COMMIT's code by its code alone, read sets aside: its identity
    (KEY, else SPEC's own now) at COMMIT or at an ancestor `carried_ancestors` carries there. Where a
    failed run blocks (`failed_at`), and whether a queued job's result could still count (`superseded`)."""
    key = key or job_key(spec)
    if job_key({**spec, "commit": commit}) == key:
        return True
    carried = carried_ancestors(Path(spec["repo"]), commit, spec, tested_docs(spec), merged=merged, files=files)
    return any(job_key({**spec, "commit": x}) == key for x, _, _ in carried)


def own_code(repo: Path, main_head: str, commit: str) -> dict[str, str]:
    """The quest's own changes at COMMIT: the paths it changes against its merge base with main, with
    their blobs. Job-free: a reader keeps those that are code to its job (`job_code`)."""
    own: dict[str, str] = on_commits(("own", str(repo), main_head, commit), lambda: own_blobs(repo, main_head, commit))
    return own


def docs_note(job: Json) -> str:
    """How a job found at other code counts: "" for one at the exact code."""
    verb = "measured" if job["spec"].get("level") in HEAVY else "passed"
    if job.get("reads"):
        return f"{verb} at {job['at'][:12]}; the {job['reads']} files it read are unchanged"
    docs = f"ignores docs-only {', '.join(job['docs'])}" if job.get("docs") else ""
    if job.get("merged"):
        merges = f"{plural(job['merged'], 'merge')} from main since, none touching its files"
        return f"{verb} at {job['at'][:12]}; " + (f"{merges}; {docs}" if docs else f"only {merges}")
    return f"{verb} at {job['at'][:12]}; {docs}" if docs else ""


def keyed(spec: Json) -> list[Json]:
    """The one reader of key links: the jobs filed under SPEC's identity (KEY, KEY-ORDER, KEY-<id>;
    `key_links`), one of SPEC's kind (its slot, or its own checkout) before the others; no raced pass."""
    found = [load_job(d) for jid in key_links(job_key(spec)) if ((d := jobs_dir() / jid) / "spec.json").exists()]
    return sorted((j for j in found if not raced(j)), key=lambda j: slot_of(j["spec"]) != slot_of(spec))


def job_with_key(spec: Json) -> Json | None:
    """The job with this spec's identity (code, command, toolchain), if one was submitted: alone,
    or queued after others, the one that passed first, else the first `keyed` lists."""
    clean = keyed(spec)
    return next((j for j in clean if j["state"].get("state") == "done"), clean[0] if clean else None)


def standing(spec: Json, build: bool = False) -> list[Json]:
    """The jobs `keyed` lists that SPEC's submit hands back as they are: queued after the same jobs,
    pending or passed with their outputs (a slimmed job is a record, not a result), and `reusable`."""
    after = sorted(spec.get("after", []))
    return [
        j
        for j in keyed(spec)
        if sorted(j["spec"].get("after", [])) == after
        and j["state"].get("state") in ("queued", "running", "done")
        and not j["state"].get("slimmed")
        and reusable(spec, j, build)
    ]


def filed(spec: Json) -> tuple[str, Path]:
    """Fills job SPEC's defaults; its key ("" for an unversioned job) and the link `enqueue` files it
    under: one per set of jobs it runs after."""
    defaults: list[tuple[str, object]] = [("refs", {}), ("env", {}), ("after", [])]
    for key, default in (
        *defaults,
        ("retries", 0),
        ("priority", 0),
        ("slot", ""),
        ("keep", False),
        ("quest", ""),
        ("campaign", ""),
    ):
        spec.setdefault(key, default)
    if spec["level"] in HEAVY and spec["minutes"] > int(os.environ.get("QUIET_MAX_MIN", "30")):
        die("a strict or exclusive job lasts at most 30 minutes; split it")
    key = job_key(spec) if spec.get("commit") else ""
    # a job that runs after others is a different request: reusing one queued after other jobs
    # would inherit their ordering (and their failure)
    order = hashlib.sha256(json.dumps(sorted(spec["after"])).encode()).hexdigest()[:8] if spec["after"] else ""
    return key, jobs_dir() / "keys" / (f"{key}-{order}" if order else key)


def reuse(spec: Json, force: bool = False, exact: bool = False, build: bool = False) -> str:
    """The job that stands for SPEC's run, so none is queued: an identical one, after the same jobs,
    that is pending or succeeded (`standing`); unless EXACT, also its read_twin. "" when SPEC needs a
    job of its own (`enqueue`). BUILD: a job in SPEC's slot runs after it (`reusable`)."""
    key, _ = filed(spec)
    for old in standing(spec, build) if key and not force else []:
        if jid := handed(old, spec):
            return jid
    twin = None
    if key and not (force or exact):  # a passed twin's order is moot: it ran after what it needed
        twin = job_at(spec, spec["commit"], merged=bool(spec["quest"]))
        twin = twin if twin is not None and twin["state"].get("state") == "done" else None
    if twin is not None and not twin["state"].get("slimmed") and reusable(spec, twin, build):
        return handed(twin, spec)
    return ""


def enqueue(spec: Json, build: bool = False) -> str:
    """Queues job SPEC as a new job, filed under its key (`kept_link`: BUILD as in `reuse`): its id."""
    key, link = filed(spec)
    jid = time.strftime("%y%m%d-%H%M%S-") + secrets.token_hex(3)
    d = jobs_dir() / jid
    d.mkdir()
    spec.update(key=key, submitted=time.time(), fingerprint=fingerprint(), path=os.environ.get("PATH", ""))
    if key:
        spec["rkey"] = job_key(spec, reads=True)
    write_json(d / "spec.json", spec)
    write_json(d / "state.json", {"state": "queued", "attempt": 1})
    if key:
        link.parent.mkdir(exist_ok=True)
        link = link.with_name(f"{link.name}-{jid}") if kept_link(link, spec, build) else link
        tmp = link.with_name(f".{key}.{os.getpid()}")
        with contextlib.suppress(FileNotFoundError):
            tmp.unlink()
        tmp.symlink_to(jid)
        os.replace(tmp, link)
    return jid


def submit(spec: Json, force: bool = False, exact: bool = False, build: bool = False) -> tuple[str, bool]:
    """The job that stands for SPEC's run (`reuse`), else a new one (`enqueue`): its id, and whether it
    was reused."""
    jid = reuse(spec, force, exact, build)
    return (jid, True) if jid else (enqueue(spec, build), False)


def kept_link(link: Path, spec: Json, build: bool) -> bool:
    """Whether LINK names a passed job that SPEC's new twin does not replace: one of another kind (slot
    or own checkout), or one that may stand for SPEC (`reusable`), so a forced or cancelled twin files
    under KEY-<its id>, which `key_links` lists after KEY, and `job_with_key` still finds the pass."""
    if not link.is_symlink():
        return False
    with contextlib.suppress(CampaignError, OSError, ValueError):
        old = load_job(link.parent.parent / os.readlink(link))
        if old["state"].get("state") == "done":
            return slot_of(old["spec"]) != slot_of(spec) or reusable(spec, old, build)
    return False


def handed(old: Json, spec: Json) -> str:
    """OLD's id, handed to SPEC's submit, or "" when it is cancelled. A pending OLD first records
    SPEC's asker (its campaign, quest and task; its own's too) and when it asked (`ask`), then is
    read again: the worker cancels a superseded job, then reads its askers
    (`worker.cancel_superseded`), so one of the two sees the other."""
    if old["state"].get("state") in ("queued", "running"):
        ask(old["id"], spec.get("campaign") or "", spec.get("quest") or "", spec.get("task") or "")
        if (read_json(old["dir"] / "state.json") or {}).get("state") not in ("queued", "running", "done"):
            return ""
    return str(old["id"])


def reusable(spec: Json, old: Json, build: bool = False) -> bool:
    """Whether OLD may stand for SPEC's run: never a build its slot no longer holds (`stale_build`), a
    twin that ran on other builds than SPEC's (`other_build`), nor a raced pass (`raced`). A slot build (BUILD, or OLD with a
    dependent in its slot) stands only for its own slot: a copy built elsewhere never holds this
    slot's outputs."""
    if stale_build(old) or other_build(spec, old) or raced(old):
        return False
    elsewhere = slot_of(old["spec"]) != slot_of(spec)
    return not (slot_of(spec) and elsewhere and (build or bool(dependents(old))))


def dependents(job: Json) -> list[Json]:
    """The jobs in JOB's build slot that run --after it."""
    slot = slot_of(job["spec"])
    return [j for j in all_jobs() if slot and slot_of(j["spec"]) == slot and job["id"] in j["spec"].get("after", [])]


def stale_build(job: Json) -> bool:
    """Whether JOB is a passed slot build (a job in its slot runs --after it) whose outputs its slot no
    longer holds (`moved_since`): asking for it again builds it again. A slot job no job runs after is
    reused whatever ran since: its result is what it gives, not the slot's outputs."""
    if job["state"].get("state") != "done" or not dependents(job):
        return False
    return bool(moved_since(job))


def other_build(spec: Json, twin: Json) -> bool:
    """Whether SPEC runs on a slot build (`guards`) TWIN did not run after, or one of them declared its
    inputs outside the slot (`outside_only`) and so ran on none of its directories: the twin's result
    came from other outputs, whatever files it read (a suite `job rerun` moves to new code with its
    build; a read set lists the checkout's files, not a build directory's)."""
    found = {x: load_job(jobs_dir() / x) for x in spec.get("after", []) if (jobs_dir() / x / "spec.json").exists()}
    if outside_only(spec) != outside_only(twin["spec"]):
        return True
    return any(b["id"] not in twin["spec"].get("after", []) for b in guards(spec, found))


def raced(job: Json) -> str:
    """Why passed slot job JOB is no result: a job at other code ran in its slot between a job it ran
    --after there and its start, or the store lost that job (`slot_races`). "" for a clean pass, and
    for a job that did not pass."""
    spec = job["spec"]
    slot = slot_of(spec)
    if job["state"].get("state") != "done" or not slot or not spec.get("after"):
        return ""
    if job["id"] in _races:
        return _races[job["id"]]
    why = race_of(job, slot)
    if _slots[0][0] > float(job["state"].get("ended") or 0):  # judged after it ended: what ran before is past
        _races[job["id"]] = why
    return why


_races: dict[str, str] = {}  # a passed job's verdict, judged from a listing taken after it ended
_slots: list[tuple[float, dict[str, list[Json]]]] = []  # when the store was listed, its jobs by slot


def race_of(job: Json, slot: str) -> str:
    """`raced` for passed job JOB in SLOT, from the store listed once per process (again for a job that
    ended after that listing), its prerequisites in other slots added. The listing reads the store past
    a read-only command's snapshot (`frozen`), which may be older than JOB's end."""
    ended = float(job["state"].get("ended") or 0)
    if not _slots or _slots[0][0] <= ended:  # listed before JOB ended: it may miss a job that ran first
        by_slot: dict[str, list[Json]] = {}
        listed = time.time()
        for j in all_jobs(_jobs):
            by_slot.setdefault(slot_of(j["spec"]), []).append(j)
        _slots[:] = [(listed, by_slot)]
    known = {j["id"]: j for j in _slots[0][1].get(slot, [])}
    spec = job["spec"]
    todo = list(spec["after"])
    while todo:  # its prerequisites in any slot, so slot_races finds them and theirs
        jid = todo.pop()
        found = known.get(jid) or job_of(jid)
        if found is not None and jid not in known:
            known[jid] = found
            todo.extend(found["spec"].get("after", []))
    for bid, runs in slot_races(job, known, read_stamp(slot, job)):
        if runs is None:
            return f"{bid}, which it ran after, is gone from the store: what ran in slot {slot} before it is unknown"
        if runs:
            jid, code = runs[0]
            more = f" (and {plural(len(runs) - 1, 'more job')})" if len(runs) > 1 else ""
            return f"{jid} at {shown(jid, code)}{more} ran in slot {slot} after {bid} and before it started"
    return ""


def slot_races(
    job: Json, jobs: Mapping[str, Json], lines: Sequence[tuple[str, str]]
) -> list[tuple[str, list[tuple[str, str]] | None]]:
    """For slot job JOB, each job it runs --after in its slot with the runs (job, code) that moved a
    directory JOB runs on (`jobs.mover`) after it and before JOB started, JOB's prerequisites aside; None
    for one JOBS lost. The slot's stamp LINES bearing on JOB (`read_stamp`) answer while they hold both jobs'
    lines; else the start and end times in JOBS do, of the jobs that may write a build directory JOB
    runs on (`runs_on`; a job that began its command or build), a writer at JOB's code being none. The predicate of every reader that
    takes a passed slot job as a result (`raced`) and of docs/v3/slot-race-scan.py."""
    spec, slot = job["spec"], slot_of(job["spec"])
    ids = [x for x, _ in lines]
    mine = len(ids) - 1 - ids[::-1].index(job["id"]) if job["id"] in ids else -1
    prerequisites: set[str] = set()
    todo = list(spec.get("after", []))
    while todo:
        jid = todo.pop()
        if jid not in prerequisites:
            prerequisites.add(jid)
            todo.extend((jobs.get(jid) or {"spec": {}})["spec"].get("after", []))
    began = slot_start(job["state"]) or 0.0
    dirs = runs_on(spec, [])
    out: list[tuple[str, list[tuple[str, str]] | None]] = []
    for bid in spec.get("after", []):
        b = jobs.get(bid)
        stamped = [i for i in range(max(mine, 0)) if ids[i] == bid]
        if stamped:  # the lines bearing on JOB between them: its movers (`jobs.bearing`)
            between = lines[stamped[-1] + 1 : mine]
            out.append((bid, [(x, c) for x, c in between if x not in (job["id"], *prerequisites)]))
        elif b is None:
            out.append((bid, None))
        elif slot_of(b["spec"]) == slot and b["state"].get("ended"):
            ended = float(b["state"]["ended"])
            runs = sorted(
                (start, x["id"])
                for x in jobs.values()
                if slot_of(x["spec"]) == slot
                and (start := slot_start(x["state"]))
                and ran(x["state"])
                and touches(job_dirs(x["spec"]).writes, dirs)
            )
            # A line per run, of what it may write, as if left complete, asked as a job with no chain: claim
            # ruled on what each run did write, so a prediction voids a run only for a writer at other code.
            between = [
                Line(x, slot_code(jobs[x]["spec"]), may, frozenset(), may)
                for start, x in runs
                if ended <= start < began and x not in (job["id"], *prerequisites)
                for may in [may_write(jobs[x]["spec"], dirs)]
            ]
            plain: Json = {**spec, "after": list[str]()}
            moved = [x for i, x in enumerate(between) if any(mover(plain, between, d, i - 1) is x for d in dirs)]
            out.append((bid, [(x.job, x.code) for x in moved]))
    return out


def may_write(spec: Json, dirs: frozenset[str]) -> frozenset[str]:
    """The build directories job SPEC may write, by its text: those of DIRS when it may write any."""
    writes = frozenset(job_dirs(spec).writes)
    return dirs if ALL in writes else writes


def slot_start(state: Json) -> float | None:
    """When a job took its slot: its --build's start, else its command's; None before either."""
    start = (state.get("build") or {}).get("started") or state.get("started")
    return float(start) if start else None


def ran(state: Json) -> bool:
    """Whether a job ran something in its slot: its command or its --build began."""
    return bool(state.get("began") or (state.get("build") or {}).get("started"))


def shape(spec: Json) -> str:
    """A quest's job up to its commits: campaign, quest, repository, command, directory, level,
    environment and the other repositories it names. Jobs of one shape are one job at other code."""
    refs = sorted((name, r.get("repo")) for name, r in spec.get("refs", {}).items())
    env = sorted(spec.get("env", {}).items())
    fields = ("campaign", "quest", "repo", "cmd", "cwd", "level")
    build = [spec["build"]] if spec.get("build") else []
    inverted = [spec["fails_without"]] if spec.get("fails_without") else []
    return json.dumps([*(spec.get(k) for k in fields), refs, env, *build, *inverted])


def code_of(spec: Json) -> list[Any]:
    """The commits a job runs: its own and each other repository's."""
    return [spec.get("commit"), sorted((name, r.get("commit")) for name, r in spec.get("refs", {}).items())]


def descends(old: Json, new: Json) -> bool:
    """Whether job spec NEW runs OLD's code or newer: each of OLD's commits is an ancestor of NEW's
    in its repository. A sibling (a mutant, a run at the base) is not newer."""
    pairs = [(old.get("repo"), old.get("commit"), new.get("commit"))] + [
        (r.get("repo"), r.get("commit"), new.get("refs", {}).get(k, {}).get("commit"))
        for k, r in old.get("refs", {}).items()
    ]
    return all(repo and a and b and ancestor(Path(repo), a, b) for repo, a, b in pairs)


def what_stem(j: Json) -> str:
    """A job's label without the commit it ran at: the same stem is the same kind of run."""
    return re.sub(r" at [0-9a-f]{7,40}$", "", str(j["spec"].get("what", "")))


def same_role(old: Json, new: Json) -> bool:
    """Whether two jobs are one piece of evidence at other code though their commands differ: the
    same label, repository and level, tagged for a shared criterion of the same quest."""

    def role(j: Json) -> set[tuple[Any, ...]]:
        return {
            (t.get("campaign"), t.get("quest"), cid, t.get("fails_without"))
            for t in j.get("tags", [])
            for cid in t.get("for", [])
        }

    keys = ("repo", "level")
    return (
        bool(role(old) & role(new))
        and what_stem(old) == what_stem(new) != ""
        and all(old["spec"].get(k) == new["spec"].get(k) for k in keys)
    )


def replaces(old: Json, new: Json) -> bool:
    """Whether quest job NEW, queued later, replaces OLD: the same shape or tagged role (same_role) at
    newer code (descends). A sibling (a mutant, a run at the base) is not newer."""
    s, n = old["spec"], new["spec"]
    return (
        bool(n.get("quest"))
        and (shape(s) == shape(n) or same_role(old, new))
        and code_of(s) != code_of(n)
        and s.get("submitted", 0) <= n.get("submitted", 0)
        and descends(s, n)
    )


# -DD: the tracer runs beside the command, which stays the runner's child (docs/v3/runner-hygiene.md)
STRACE_ARGS = ("-DD", "-f", "-q", "-y", "-s", "65535", "-e", "trace=%file,%process,fchdir")
FORKS = ("clone(", "clone3(", "fork(", "vfork(")
_tracers: dict[str, bool] = {}


def tracer() -> str:
    """The strace that records a job's reads: $CAMPAIGN_STRACE ("" turns it off), else strace on
    Linux, if it runs here and writes a trace (a container may forbid ptrace). The non-empty trace is
    defence: a refused attach that still exits 0 was never observed."""
    found = os.environ.get("CAMPAIGN_STRACE")
    if found is None:
        found = (shutil.which("strace") or "") if sys.platform.startswith("linux") else ""
    if found and found not in _tracers:
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "probe"
            probe = [found, *STRACE_ARGS, "-o", str(log), "--", "true"]
            ran = subprocess.run(probe, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            _tracers[found] = ran.returncode == 0 and log.exists() and log.stat().st_size > 0
    return found if found and _tracers[found] else ""


def strace_paths(log: Path, cwd: str) -> tuple[list[str], str]:
    """The absolute paths a strace log shows the job's processes touching, or why it is not a whole trace."""
    if not log.exists() or not log.stat().st_size:
        return [], "the trace is missing"
    cwds: dict[str, str] = {}
    pending: dict[str, str] = {}
    out: list[str] = []
    running: set[str] = set()
    early: set[str] = set()  # children seen before their clone returns
    shared: set[str] = set()  # processes that share a directory (CLONE_FS: threads)
    top, unknown, moved = "", False, False
    for line in log.read_text(errors="replace").splitlines():
        pid, _, rest = line.partition(" ")
        rest = rest.strip()
        top = top or pid
        if pid not in cwds:  # a child seen before its parent's clone returns starts where the parent is
            parents = {cwds.get(p, cwd) for p, call in pending.items() if call.startswith(FORKS)}
            unknown = unknown or (pid != top and len(parents) != 1)
            cwds[pid] = cwd if pid == top or len(parents) != 1 else parents.pop()
            fs = [p for p, call in pending.items() if call.startswith(FORKS) and "CLONE_FS" in call]
            shared.update([pid, *fs] if fs else [])
            early.update([pid] if pid != top else [])
        running.add(pid)
        if rest.startswith("+++"):
            if rest.startswith("+++ exited with") or (rest.startswith("+++ killed by") and pid != top):
                running.discard(pid)  # a killed child has ended; a killed root is a killed job
            cwds.pop(pid, None)  # a reused pid is a new process
            pending.pop(pid, None)
            continue
        if rest.endswith("<unfinished ...>"):
            pending[pid] = rest[: -len("<unfinished ...>")]
            continue
        resumed = re.match(r"<\.\.\. \w+ resumed>(.*)", rest)
        if resumed:
            rest = pending.pop(pid, "") + resumed.group(1)
        m = re.match(r"(\w+)\((.*)\)\s+=\s+(-?\d+|\?)", rest)
        if not m:
            continue
        call, args, ret = m.groups()
        if call + "(" in FORKS and ret.isdigit():
            if ret not in early:  # a child seen early already has its directory, and may have exited
                cwds[ret] = cwds[pid]
                running.add(ret)
            early.discard(ret)
            shared.update([pid, ret] if "CLONE_FS" in args else [])
        moved = moved or (call in ("chdir", "fchdir") and ret == "0" and pid in shared)
        dirfd = re.match(r"(\d+)<([^>]*)>, ", args)
        if call == "fchdir" and ret == "0" and (fd := re.match(r"\d+<([^>]*)>", args)):
            cwds[pid] = fd.group(1)
        strings = re.findall(r'"((?:[^"\\]|\\.)*)"', args)
        if not strings:
            continue
        name = codecs.escape_decode(strings[0].encode())[0].decode(errors="surrogateescape")
        path = os.path.normpath(os.path.join(dirfd.group(2) if dirfd else cwds[pid], name))
        if call == "chdir" and ret == "0":
            cwds[pid] = path
        out.append(path)
    if any(part.endswith(".git") for x in out for part in Path(x).parts):
        return out, "a process read git's object store, which a read set does not key"
    if unknown or moved:
        return out, "a process's directory is one the trace cannot tell"
    return out, "the trace ends before every process exits" if running else ""


def record_reads(spec: Json, root: Path, cwd: Path, log: Path) -> Json:
    """A traced job's read set: each tracked file or submodule its processes touched (a symlink's
    target too) and "**"; complete only when the trace ended cleanly."""
    objects = tree_map(Path(spec["repo"]), spec["commit"])
    found, why = strace_paths(log, str(cwd))
    keys = {"**"}
    for full in {x for path in found for x in (path, os.path.realpath(path))}:
        for top in dict.fromkeys([str(root), os.path.realpath(root)]):
            rel = full[len(top) + 1 :] if full.startswith(top + "/") else ""
            while rel and rel not in objects:  # inside a submodule, its commit
                rel = rel.rpartition("/")[0]
            keys.add(rel or "**")
    return {"complete": not why, "why": [why] if why else [], "reads": {k: objects[k] for k in sorted(keys)}}


def save_reads(job: Json, reads: Json) -> None:
    """Keeps a passed job's read set and files it under its reuse key, so read_twin finds it."""
    d = job["dir"]
    write_json(d / "reads.json", reads)
    rkey = job["spec"].get("rkey")
    if reads["complete"] and rkey:
        folder = jobs_dir() / "reads" / rkey
        folder.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(FileExistsError):
            (folder / d.name).symlink_to(f"../../{d.name}")


def reads_hold(repo: Path, commit: str, d: Path) -> bool:
    """Whether every file in a job's complete read set holds the same mode and object at COMMIT."""
    reads = read_json(d / "reads.json") if (d / "reads.json").exists() else None
    if not isinstance(reads, dict) or not reads.get("complete"):
        return False
    objects = tree_map(repo, commit)
    return all(objects.get(k, "-") == v for k, v in reads["reads"].items())


def read_twin(spec: Json, commit: str) -> Json | None:
    """The newest passed job with SPEC's identity but other code, whose every read file is unchanged at
    COMMIT, with "at" (its commit) and "reads" (how many files it read)."""
    folder = jobs_dir() / "reads" / job_key(spec, reads=True)
    repo = Path(spec["repo"])
    for link in sorted(folder.iterdir(), reverse=True) if folder.is_dir() else []:
        d = jobs_dir() / link.name
        if not (d / "spec.json").exists():
            continue
        job = load_job(d)
        if job["state"].get("state") != "done" or not job["spec"].get("commit") or raced(job):
            continue
        if on_commits((f"reads:{link.name}", str(repo), commit), lambda d=d: reads_hold(repo, commit, d)):
            return {**job, "at": job["spec"]["commit"], "reads": len((read_json(d / "reads.json") or {})["reads"])}
    return None
