"""The job store: a job's identity, its records, the index of terminal jobs and the tags that make
it evidence."""

from __future__ import annotations

import contextlib
import fnmatch
import functools
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import time
from collections.abc import Callable, Collection, Sequence
from pathlib import Path
from typing import Any, NamedTuple

from .core import (
    HEAVY,
    HOST,
    TERMINAL,
    CampaignError,
    Json,
    atomic_write,
    campaign_dir,
    die,
    fingerprint,
    git,
    git_env,
    jobs_dir,
    read_json,
    stamp,
    write_json,
)
from .repo import SHA, _heads, _listed, code_tree, is_meta, on_commits, tree_map

_derived: dict[tuple[str, int], tuple[list[Json], Any]] = {}


def derived(jobs: list[Json], name: str, make: Callable[[list[Json]], Any]) -> Any:
    """make(JOBS), once per list of jobs, for a command that asks the same of it for every quest."""
    held = _derived.get((name, id(jobs)))
    if held is None or held[0] is not jobs:
        if len(_derived) >= 16:
            del _derived[next(iter(_derived))]
        held = _derived[(name, id(jobs))] = (jobs, make(jobs))
    return held[1]


def quest_jobs(jobs: list[Json], campaign: str, pid: str) -> list[Json]:
    """A quest's jobs among JOBS, in order."""

    def group(jobs: list[Json]) -> dict[tuple[Any, Any], list[Json]]:
        groups: dict[tuple[Any, Any], list[Json]] = {}
        for j in jobs:
            groups.setdefault((j["spec"].get("campaign"), j["spec"].get("quest")), []).append(j)
        return groups

    found: list[Json] = derived(jobs, "quest", group).get((campaign, pid), [])
    return found


BUILD_FILES = ("CMakeLists*", "*.cmake", "CMakePresets*.json", "*toolchain*", "Makefile", "GNUmakefile", "*.mk")
BUILD_FILES += ("meson.build", "meson_options.txt", "pyproject.toml", "setup.py", "setup.cfg", ".gitmodules")
INPUTS_HELP = (
    "the files a check's jobs depend on (GLOBS comma-separated; empty clears): its evidence then survives "
    "commits that change nothing under them, the build files (CMakeLists*, *.cmake, toolchain files) and "
    "the paths its command names; a file it reads outside them is not checked"
)


def named_paths(cmd: str, cwd: str) -> list[str]:
    """The repository paths a command run in CWD names (its scripts, and what it reads by name),
    relative to the root: each word against every folder the command may be in (`walk`)."""
    return sorted(walk(cmd, cwd)[0])


@functools.lru_cache(maxsize=1 << 12)
def script_folders(cmd: str, cwd: str) -> tuple[str, ...]:
    """The folders below the root that hold a path a command run in CWD names (named_paths) or a
    folder it may be in (entered_folders): a script there reads its siblings."""
    held = (*named_paths(cmd, cwd), *entered_folders(cmd, cwd))
    return tuple(dict.fromkeys(x.rsplit("/", 1)[0] for x in held if "/" in x))


def entered_folders(cmd: str, cwd: str) -> tuple[str, ...]:
    """The folders below the root a command run in CWD may be in: CWD (`--cwd`) and each `cd`, `pushd`
    or `-C` target, however it is spelled and whatever it leaves after; it reads them whole (`walk`)."""
    return walk(cmd, cwd)[1]


PATH_WORD = re.compile(r"[;|&()<>=\"'`]+")  # the shell punctuation between the paths a word holds: --script=x
GLUE = re.compile(r"[,:@#]+")  # what joins paths in one piece: `a,b`, `a:b`, `@file`, `x.py::Case`, `.#x`
FLAG = re.compile(r"-\w(?=.*[/.])")  # a short flag with its value glued on: -Tscripts/link.ld
OUTSIDE = re.compile(r"(?:~[^/]*|\$\w+|\$\{[^}]*\})?/+")  # how a path from outside the folders starts: /x, ~/x, $V/x
UNTOLD = re.compile(r"[$*?\[{]")  # where a path stops being told: a variable, a glob, a brace
SYNTAX = re.compile(r"[;|&()<>=\"'`$*?\[{]")  # what a quoted word that is a script holds, and a name does not
ENTERS = ("cd", "pushd", "-C")  # what enters a folder: the shell's commands, a tool's flag (`make -C`)
STARTS = re.compile(r"[;&|()`]+|-\w*c")  # the word before a command: punctuation (`words`), a shell's `-c`; or RESERVED
FOLDERS = 64  # how many folders a command may be in before `walk` names the root
ROOT = ""  # the root as a named path: everything is read


def inside(word: str) -> str:
    """WORD after how a path from outside the folders starts (OUTSIDE): `$VAR/x/y` is x/y."""
    outside = OUTSIDE.match(word)
    return word[outside.end() :] if outside else word


def told(token: str) -> list[str]:
    """The relative paths TOKEN tells, before any folder: itself; the value glued to a short flag
    (`-Tscripts/link.ld`), none for another flag; with a variable, a glob or a brace in it, the folder
    before that part, since what lies there is not told; and for a path that starts outside the
    folders (`/abs/x/y`, `~/x/y`, `$VAR/x/y`) each of its tails (x/y, y), since where the checkout
    starts in it is not told either."""
    flag = FLAG.match(token)
    whole = token[flag.end() :] if flag else token
    word = inside(whole)
    outside = word != whole
    if untold := UNTOLD.search(word):
        word = os.path.dirname(word[: untold.start()])
    parts = [x for x in word.split("/") if x]
    if not parts or word.startswith("-"):
        return []
    return ["/".join(parts[i:]) for i in range(len(parts))] if outside else [word]


def paths(word: str, folders: Collection[str]) -> list[str]:
    """The root-relative paths WORD may name from FOLDERS: each piece of it between shell punctuation
    (PATH_WORD), whole and split at what joins paths (GLUE), as `told`, resolved in each folder;
    the root itself and what lies above it are none."""
    pieces = [x for piece in PATH_WORD.split(word) for part in (piece, *GLUE.split(piece)) for x in told(part)]
    found = (os.path.normpath(os.path.join(here, x)) for x in dict.fromkeys(pieces) for here in folders)
    return [x for x in found if x not in (".", "..") and not x.startswith("../")]


@functools.lru_cache(maxsize=1 << 12)
def walk(cmd: str, cwd: str) -> tuple[frozenset[str], tuple[str, ...]]:
    """The one resolver of a command's folders and its words' paths: (named, entered). It simulates no
    shell. The folders a command may be in are the root, CWD (`--cwd`) and every `cd`, `pushd` or `-C`
    target, resolved against each folder before it; nothing leaves one (`popd`, a subshell's end, `cd
    ..`). Each word (`words`) resolves against all of them (`paths`), wherever it stands: a union, which
    over-reads and never under-reads. ENTERED are those folders, the root aside. A `cd` that starts its
    command only enters its target (`cd $SRC/x` each tail of it, as `told`); any other (`echo cd x`,
    `make -C x`), and one whose target holds a part that is not told (`cd x/$Y`), names it too. A
    command that may be in more than FOLDERS folders names the root."""
    found = words(cmd)
    folders = dict.fromkeys([ROOT, os.path.normpath(cwd) if cwd and cwd != "." else ROOT])
    args: list[str] = []
    entering = starts = False  # a `cd` waits for its target; that `cd` starts its command
    for prev, w in zip([";", *found], found):
        if entering and not w.startswith("-"):
            entering, starts = False, starts and not UNTOLD.search(inside(w))
            folders.update(dict.fromkeys(paths(w, list(folders))))
            if len(folders) > FOLDERS:
                return frozenset([ROOT]), ()
        elif w in ENTERS:
            entering, starts = True, bool(STARTS.fullmatch(prev)) or prev in RESERVED
        elif not entering:
            starts = False
        if not starts:
            args.append(w)
    return frozenset(x for w in args for x in paths(w, folders)), tuple(x for x in folders if x)


DOTTED = re.compile(r"(?<![\w./-])[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+(?![\w/-])")  # a dotted id: test_x.Case.test_y
RUNNERS = ("unittest", "pytest")  # `-m RUNNER ID...`: its arguments are module ids


def words(cmd: str) -> list[str]:
    """CMD's words as the shell splits them, with `;`, `&`, `|`, parentheses and backticks words of
    their own, and `#` a character like any other (inside a word it starts no comment). A quoted
    word that holds spaces (`bash -c '...'`, `'test_x test_y'`) is split again; one that holds no
    shell syntax stays a word too, after its own (`"docs/my page.md"`, a name). Plain spaces when it
    does not parse."""
    lex = shlex.shlex(cmd, posix=True, punctuation_chars="();<>|&`")
    lex.whitespace_split, lex.commenters = True, ""
    try:
        found = list(lex)
    except ValueError:
        return cmd.split()
    out: list[str] = []
    for x in found:
        if x == cmd or not any(c.isspace() for c in x):
            out.append(x)
        else:
            out += [*words(x), *([] if SYNTAX.search(inside(x)) else [x])]
    return out


@functools.lru_cache(maxsize=1 << 12)
def module_ids(cmd: str) -> tuple[str, ...]:
    """The module ids a command holds, file names aside: dotted ones (`tests.test_x`,
    `test_x.Case.test_y`), and the bare arguments of a Python script or of `-m unittest` and `-m
    pytest` (`run.py test_x`, `run.py -j 4 'test_x test_y'`), up to the end of its command."""
    bare: list[str] = []
    args, prev = False, ""
    for w in words(cmd):
        if set(w) <= set(";&|()"):
            args = False
        elif w.endswith(".py") or (prev == "-m" and w in RUNNERS):
            args = True
        elif args and w.isidentifier():
            bare.append(w)
        prev = w
    return tuple(dict.fromkeys([*(x for x in DOTTED.findall(cmd) if not x.endswith(".py")), *bare]))


def seen_from(folder: str, path: str) -> str:
    """PATH as a command in FOLDER writes it, both root-relative: `os.path.relpath` without its
    system calls."""
    here, there = folder.split("/"), path.split("/")
    same = next((i for i, (x, y) in enumerate(zip(here, there)) if x != y), min(len(here), len(there)))
    return "/".join([".."] * (len(here) - same) + there[same:]) or "."


def names_path(cmd: str, cwd: str, path: str) -> bool:
    """Whether command CMD, run in CWD, names the root-relative PATH: one of its words resolves to
    PATH from a folder it may be in (`walk`); its text holds PATH, whole or as written from a folder
    it may be in, the floor under `walk`'s splitting (`${RUN:-harness/run.sh}`, a path in a quoted
    list, a URL), which names PATH alone, never a folder or what lies beside it; or it holds the
    module id of the Python file PATH (`module_ids`: `-m tools.check`, `run.py test_x`,
    `run.py test_x.Case.test_y`: an id that starts with its dotted path or a tail of it).
    The one name test: `job_reads` and `evidence.mutant_moved` ask it."""
    named, entered = walk(cmd, cwd)
    if ROOT in named or path in named:
        return True
    if path.rsplit("/", 1)[-1] in cmd and (path in cmd or any(seen_from(x, path) in cmd for x in entered)):
        return True
    if not path.endswith(".py"):
        return False
    parts = path[:-3].split("/")
    tails = {".".join(parts[i:]) for i in range(len(parts))}
    return any(x == t or x.startswith(f"{t}.") for x in module_ids(cmd) for t in tails)


class ReadScope(NamedTuple):
    """The only fields of a job that `job_reads` reads (`read_scope`): every cache of what a job reads
    keys on it, so no field the rule reads is missing from its key."""

    inputs: tuple[str, ...]
    cmd: str
    cwd: str
    build: str
    heavy: bool  # strict or exclusive


def read_scope(spec: Json) -> ReadScope:
    """Job SPEC's read scope: its --inputs, command, directory, --build, and whether it is heavy."""
    inputs = spec.get("inputs") or ()
    return ReadScope(
        tuple(inputs), spec["cmd"], spec.get("cwd") or "", spec.get("build") or "", spec.get("level") in HEAVY
    )


def job_reads(scope: ReadScope) -> Callable[[str], bool]:
    """The files a job of read SCOPE (`read_scope`) reads, as a test of a root-relative path: what its
    command or its --build names (`names_path`); without --inputs, what lies under a path either
    names or a folder either enters (`entered_folders`) and beside a path it names or a folder it
    enters (`script_folders`), a write-up there (`reuse.write_up`) only by name; what its --inputs
    globs match; and the build files. Declared --inputs replace what lies under the named and entered
    folders and the siblings: they say what the job reads (`cp x harness/` reads no harness file). A strict or exclusive job with --build and no --inputs
    reads every path but documentation (`reuse.doc_path`), as any compiled change can move a
    measurement. The one definition: `input_files` lists them, `reuse.job_code` calls none of them
    documentation, and `docs_apart` and `reuse.carried_ancestors` stop at a change to one."""
    globs, cwd = scope.inputs, scope.cwd
    texts = [scope.cmd, *([scope.build] if scope.build else [])]
    named = {x for t in texts for x in (*named_paths(t, cwd), *(() if globs else entered_folders(t, cwd)))}
    beside = {x for t in texts for x in (() if globs else script_folders(t, cwd))}
    whole = scope.heavy and bool(scope.build) and not globs

    def reads(path: str) -> bool:
        name = path.rsplit("/", 1)[-1]
        above = [path[:i] for i, c in enumerate(path) if c == "/"]  # its folders, below the root
        return (
            any(names_path(t, cwd, path) for t in texts)
            or not named.isdisjoint([path] if globs else [*above, path])
            or (not beside.isdisjoint(above) and not _reuse.write_up(path))
            or any(fnmatch.fnmatchcase(path, g) for g in globs)
            or any(fnmatch.fnmatchcase(name, g) for g in BUILD_FILES)
            or (whole and not _reuse.doc_path(path))
        )

    return reads


def input_files(repo: Path, commit: str, spec: Json) -> list[str]:
    """The `mode sha path` entries of COMMIT that a job with declared inputs depends on: the files it
    reads (`job_reads`), campaign files aside."""
    reads = job_reads(read_scope(spec))
    return [f"{entry} {path}" for path, entry in code_entries(repo, commit).items() if reads(path)]


def matches_inputs(repo: Path, commit: str, globs: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(x, g) for x in code_entries(repo, commit) for g in globs)


def code_entries(repo: Path, commit: str) -> dict[str, str]:
    """Each path of COMMIT's code (without .campaign/) to its `mode object`: listed once per commit
    (`tree_map`), a branch's each time."""
    if SHA.fullmatch(commit):
        return {path: entry for path, entry in tree_map(repo, commit).items() if path != "**"}
    listing = git(repo, "ls-tree", "-r", "-z", "--full-tree", commit).split("\0")
    found = {path: " ".join(meta.split()[::2]) for meta, _, path in (x.partition("\t") for x in listing if x)}
    return {path: entry for path, entry in found.items() if not is_meta(path)}


READS_RULE = 2  # `job_reads`' version: digests on disk (`on_commits`) under another are not asked


def input_digest(repo: Path, commit: str, spec: Json) -> str:
    """What identifies the code of a job with declared inputs: the blobs input_files lists."""
    scope = json.dumps([READS_RULE, *read_scope(spec)])
    tag = "reads:" + hashlib.sha256(scope.encode()).hexdigest()[:16]  # the cache's name: the rule, the read scope
    digest: str = on_commits(
        (tag, str(repo), commit),
        lambda: hashlib.sha256("\n".join(input_files(repo, commit, spec)).encode()).hexdigest(),
    )
    return digest


def job_key(spec: Json, reads: bool = False) -> str:
    """The identity of a result: same key, same evidence. Host and toolchain are part of it, and
    the code is identified by its tree, not its commit; a job of a check with declared inputs, by
    the blobs under them. READS leaves the code out: the key read sets are filed under."""
    refs = sorted((name, code_tree(Path(r["repo"]), r["commit"])) for name, r in spec["refs"].items())
    repo = Path(spec["repo"])
    code = (
        "reads"
        if reads
        else ["inputs", input_digest(repo, spec["commit"], spec)]
        if spec.get("inputs")
        else code_tree(repo, spec["commit"])
    )
    identity = [
        HOST,
        fingerprint(),
        spec["repo"],
        code,
        refs,
        spec["cmd"],
        spec["cwd"],
        spec["level"],
        sorted(spec["env"].items()),
        *([sorted(spec["scripts"].items())] if spec.get("scripts") else []),  # an evidence job's outside files
        *([["build", spec["build"]]] if spec.get("build") else []),
        *([["fails_without", spec["fails_without"]]] if spec.get("fails_without") else []),
    ]
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:24]


_jobs: dict[str, tuple[int, Json]] = {}  # this process's terminal jobs: id -> (its directory's inode, job)


def load_job(d: Path) -> Json:
    """A job's spec, state and tags; a terminal one read once per process."""
    try:
        inode = os.stat(d).st_ino
    except OSError:
        return read_job(d)
    hit = _jobs.get(d.name)
    if hit is not None and hit[0] == inode and hit[1]["dir"] == d:
        return hit[1]
    job = read_job(d)
    if job["state"].get("state") in TERMINAL:
        _jobs[d.name] = (inode, job)
    return job


def read_job(d: Path) -> Json:
    def tolerant(path: Path) -> Json:
        try:
            return read_json(path) or {}
        except CampaignError:
            return {"state": "corrupt"}

    job: Json = {"id": d.name, "dir": d, "spec": tolerant(d / "spec.json"), "state": tolerant(d / "state.json")}
    with contextlib.suppress(OSError, ValueError):
        job["charge"] = float((d / "charge").read_text())  # slot-seconds charged over one slot (add_charge)
    if (d / "for.json").exists():
        job["tags"] = (read_json(d / "for.json") or {}).get("tags", [])
    return job


def campaign_env(spec: Json) -> dict[str, str]:
    """The submitting campaign's `config env=` settings, read when the job runs, so queued jobs follow them."""
    state = read_json(campaign_dir(spec["campaign"]) / "state.json") if spec.get("campaign") else None
    return {k: v for k, _, v in (x.partition("=") for x in (state or {}).get("env", []))}


def tag(jid: str, campaign: str, quest: str, ids: list[str], fails_without: bool) -> None:
    """Records that job JID is evidence for criteria IDS of a quest: passing at its code, or, with
    FAILS_WITHOUT, exiting 0 because the test fails without the fix (a mutant or a revert)."""
    path = jobs_dir() / jid / "for.json"
    tags = (read_json(path) or {}).get("tags", []) if path.exists() else []
    for t in tags:
        both = set(ids) & set(t["for"]) if (t["campaign"], t["quest"]) == (campaign, quest) else set()
        if both and t["fails_without"] != fails_without:
            way = "passes" if fails_without else "fails without the fix"
            die(f"{jid} also {way} for {', '.join(sorted(both))}: one job cannot prove both")
    entry = {"campaign": campaign, "quest": quest, "fails_without": fails_without}
    old = next((t for t in tags if {k: t.get(k) for k in entry} == entry), None)
    if old is None:
        tags.append({**entry, "for": ids})
    else:
        old["for"] = list(dict.fromkeys([*old["for"], *ids]))
    write_json(path, {"tags": tags})
    _jobs.pop(jid, None)


def ask(jid: str, campaign: str, quest: str, task: str = "") -> None:
    """Records that a submit by TASK of QUEST of CAMPAIGN ("" for none) was handed pending job JID, and
    when: a reused job serves every submitter (`askers`). One file per asker, holding its latest ask."""
    asker = json.dumps([campaign, quest, task])
    path = jobs_dir() / jid / "askers" / hashlib.sha256(asker.encode()).hexdigest()[:16]
    atomic_write(path, json.dumps([campaign, quest, task, time.time()]))


def askers(job: Json) -> dict[tuple[str, str, str], float] | None:
    """The latest ask (`ask`) of each (campaign, quest, task) handed JOB, its own submitter's included
    once it asked again; None when a record cannot be read (no askers/ is none)."""
    out: dict[tuple[str, str, str], float] = {}
    try:
        names = sorted(x for x in (job["dir"] / "askers").iterdir() if not x.name.startswith("."))  # .tmp: in flight
    except FileNotFoundError:
        return out
    except OSError:
        return None
    for f in names:
        try:
            rec = json.loads(f.read_text())
        except (OSError, ValueError):
            return None
        if not (
            isinstance(rec, list)
            and len(rec) == 4
            and all(isinstance(x, str) for x in rec[:3])
            and isinstance(rec[3], (int, float))
            and not isinstance(rec[3], bool)
        ):
            return None
        out[(rec[0], rec[1], rec[2])] = float(rec[3])
    return out


def attempt_dir(job: Json) -> Path:
    return job["dir"] / f"a{int(job['state'].get('attempt', 1))}"


JOB_DAY = re.compile(r"\d{6}-")  # a job id starts with the day it was submitted


def job_shard(jid: str) -> str:
    """The job index file that holds a terminal job's record: one per day of ids."""
    return f"{jid[:6] if JOB_DAY.match(jid) else '_'}.json"


def all_jobs(cache: dict[str, tuple[int, Json]] | None = None) -> list[Json]:
    """Every job, by id. A terminal job is read once (its record never changes again) and served from
    CACHE (this process's, unless a caller keeps its own) while its directory is the same. Across
    processes, the job index serves it while its directory and state.json have the stat they had.
    While a command only reads (frozen), the store is listed once."""
    if cache is None and _listed:
        return list(_listed[0])
    if cache is None and _heads:
        _listed.append(all_jobs(_jobs))
        return list(_listed[0])
    cache = _jobs if cache is None else cache
    jobs: list[Json] = []
    root = jobs_dir()
    with os.scandir(root) as it:
        entries = sorted((e for e in it if e.is_dir() and not e.name.startswith(".")), key=lambda e: e.name)
    shards: dict[str, dict[str, list[Any]]] = {}
    dirty: set[str] = set()
    for e in entries:
        hit = cache.pop(e.name, None)
        if hit is not None and hit[0] == e.inode():
            cache[e.name] = hit
            jobs.append(hit[1])
            continue
        shard = job_shard(e.name)
        if shard not in shards:
            shards[shard] = {}
            with contextlib.suppress(OSError, ValueError):
                shards[shard] = json.loads((root / ".index" / shard).read_text())
        try:
            st = os.stat(f"{e.path}/state.json")
        except OSError:
            st = None
        ident: list[int] = [e.inode(), e.stat().st_mtime_ns, st.st_mtime_ns, st.st_size] if st else []
        record = shards[shard].get(e.name)
        d = Path(e.path)
        job: Json
        if ident and record is not None and record[0] == ident:
            job = {"id": e.name, "dir": d, "spec": record[1], "state": record[2]}
            if record[3] is not None:
                job["tags"] = record[3]
        elif os.path.exists(f"{e.path}/spec.json"):
            job = read_job(d)
            if ident and job["state"].get("state") in TERMINAL:
                shards[shard][e.name] = [ident, job["spec"], job["state"], job.get("tags")]
                dirty.add(shard)
        else:
            continue
        if job["state"].get("state") in TERMINAL:
            cache[e.name] = (e.inode(), job)
        jobs.append(job)
    names = {e.name for e in entries}
    for k in cache.keys() - names:
        del cache[k]  # pruned
    for shard, records in shards.items():
        gone = records.keys() - names
        for k in gone:
            del records[k]
        if shard in dirty or gone:
            atomic_write(root / ".index" / shard, json.dumps(records, separators=(",", ":")))
    return jobs


_keys: list[Any] = []  # [the keys folder's mtime, {key: the job ids its links name}, the frozen read it served]


def key_links(key: str) -> list[str]:
    """The jobs filed under KEY in the keys folder (KEY, then KEY-ORDER in folder order), from one
    listing per process, listed again whenever the folder changes, but once per frozen read (`frozen`,
    as the job store): a long-lived process (the worker, a wait) sees each read's new jobs. A link's
    target never changes, so the listing reads only links it has not seen (by inode and mtime) since
    the last listing on the host."""
    keys = jobs_dir() / "keys"
    if not (_keys and _heads and _keys[2] is _heads[0]):
        try:
            changed_at = keys.stat().st_mtime_ns
        except FileNotFoundError:
            return []
        if not _keys or _keys[0] != changed_at:
            _keys[:] = [changed_at, list_keys(keys), None]
        _keys[2] = _heads[0] if _heads else None
    found: list[str] = _keys[1].get(key, [])
    return found


def list_keys(keys: Path) -> dict[str, list[str]]:
    seen_path = jobs_dir() / ".index" / "keys.json"
    seen: dict[str, list[Any]] = {}
    with contextlib.suppress(OSError, ValueError):
        seen = json.loads(seen_path.read_text())
    links: dict[str, list[Any]] = {}
    with os.scandir(keys) as it:
        for e in it:
            if e.name.startswith(".") or not e.is_symlink():
                continue
            ident = [e.inode(), e.stat(follow_symlinks=False).st_mtime_ns]
            old = seen.get(e.name)
            links[e.name] = old if old is not None and old[:2] == ident else [*ident, os.readlink(e.path)]
    if links != seen:
        atomic_write(seen_path, json.dumps(links, separators=(",", ":")))
    index: dict[str, list[str]] = {}
    exact: dict[str, str] = {}
    for name, (_, _, jid) in links.items():
        key, dash, _ = name.partition("-")
        if dash:
            index.setdefault(key, []).append(jid)
        else:
            exact[key] = jid
    for key, jid in exact.items():
        index[key] = [jid, *index.get(key, [])]
    return index


def job_summary(job: Json) -> Json:
    s, st = job["spec"], job["state"]
    return {
        "job": job["id"],
        "what": s.get("what", ""),
        "commit": s.get("commit"),
        "cmd": s.get("cmd"),
        "level": s.get("level"),
        "host": st.get("host", HOST),
        "state": st.get("state"),
        "exit": st.get("exit"),
        "seconds": round(st["ended"] - st["began"], 1) if st.get("ended") and st.get("began") else None,
        **({"docs": job["docs"]} if job.get("docs") else {}),
        **({"reads": job["reads"], "at": job["at"]} if job.get("reads") else {}),
        **({"inputs": s["inputs"]} if s.get("inputs") else {}),
    }


RETRIED = ("failed", "timeout")  # a --retries job runs again after these; a cancel is never retried
VOID_RETRIES = "CAMPAIGN_VOID_RETRIES"  # how many times a job quiet voids runs again (default 2)


def voided(job: Json) -> bool:
    """Whether quiet voided JOB's attempt (a hold's deadline, a CPU speed limit): its log holds quiet's
    own record for the job's hold, not merely the command's exit 124."""
    mark = re.compile(rf"^quiet: job-{re.escape(job['id'])} .*its result is invalid", re.M)
    with contextlib.suppress(OSError):
        return bool(mark.search((attempt_dir(job) / "log").read_text(errors="replace")))
    return False


def finish(job: Json, code: int, state: str, note: str = "", fence: int = 0) -> bool:
    """Records an attempt's result; with fence (the runner's pid), only if it still owns the attempt."""
    d, st = job["dir"], dict(job["state"])
    if fence:
        current = load_job(d)["state"]
        if current.get("attempt") != st.get("attempt") or current.get("runner") != fence:
            return False
    spec, attempt, voids = job["spec"], int(st.get("attempt", 1)), int(st.get("voids", 0))
    if state == "timeout" and voids < int(os.environ.get(VOID_RETRIES, "2")) and voided(job):
        shutil.rmtree(d / "claim", ignore_errors=True)  # a void is no result: it runs again, its dependents wait
        shutil.rmtree(d / "admitted", ignore_errors=True)
        note = f"requeued at {stamp()}: quiet voided attempt {attempt}"
        write_json(d / "state.json", {"state": "queued", "attempt": attempt + 1, "voids": voids + 1, "note": note})
        return True
    if state in RETRIED and spec.get("retry_failed") and attempt <= int(spec.get("retries", 0)):
        shutil.rmtree(d / "claim", ignore_errors=True)  # the worker claims the next attempt anew
        shutil.rmtree(d / "admitted", ignore_errors=True)
        note = f"requeued at {stamp()}: attempt {attempt} {state}" + (f" (exit {code})" if state == "failed" else "")
        kept = {"voids": voids} if voids else {}  # CAMPAIGN_VOID_RETRIES bounds the job's voids, not each attempt's
        write_json(d / "state.json", {"state": "queued", "attempt": attempt + 1, **kept, "note": note})
        return True
    began = attempt_dir(job) / "began"
    st.update(state=state, exit=code, ended=time.time())
    if began.exists():
        with contextlib.suppress(ValueError):
            st["began"] = float(began.read_text().strip())
    if note:
        st["note"] = note
    with contextlib.suppress(OSError):  # the light holds a strict run shared the machine with
        st["beside"] = (attempt_dir(job) / "beside").read_text().splitlines()
    write_json(d / "state.json", st)
    return True


FAILS_WITHOUT = 2  # spec["fails_without"]: the command must fail; no field is a self-inverted command that exits 0
NO_RUN = (126, 127)  # not executable, not found: the command never ran, so it proves nothing
NO_VERDICT = (125, *NO_RUN)  # refused by the tool, or never ran: an exit no test failure gives
FAILED_TEST = re.compile(  # a line showing a test that ran and failed: the one thing a fails-without counts
    rb"|".join(
        (
            # FAIL or FAILED where a harness writes it, first on its line: run.py's and unittest's `FAIL: <test>`,
            # `  FAIL file:line: CHECK(...)`, pytest's and detent's `FAILED <what>`; never mid-line (a patch's
            # "Hunk #1 FAILED", an xtrace's `+ grep FAIL`, an echoed script), nor a `FAIL(` macro's source line
            rb"^\s*FAIL(?:ED)?\b(?!\().*",
            rb"^\s*\[\s*FAILED\s*\].*",  # gtest
            rb"^--- FAIL: .*",  # go test
            rb"^\S.* \.\.\. (?:FAIL|FAILED|ERROR)$",  # unittest -v, cargo test
            rb"^not ok \d+.*",  # TAP
            rb"^\s*failed: .*",  # a test main's own `failed: <check>`
            rb"^ERROR: test\w* \((?!unittest\.loader\._FailedTest).*",  # unittest: a test method raised
            rb"^ *\d+/\d+ Test +#\d+: .*\*\*\*(?:Failed|Exception).*",  # ctest: a test failed or crashed
            rb"^\s+\d+ - \S.* \((?:Failed|SEGFAULT|Subprocess aborted|Child aborted|ILLEGAL|BUS_ERROR|NUMERICAL"
            rb"|OTHER_FAULT|Exception)\)",  # ctest's summary of one
            rb"\S+\.(?:c|cc|cpp|cxx|h|hh|hpp|m|mm|rs|py):\d+: (?:CHECK|REQUIRE|ASSERT|EXPECT)\w*\(.*",  # a failed check
            rb"^\S+:\d+: (?:FATAL )?ERROR: (?:CHECK|REQUIRE|WARN)\w*\(.*|^\[doctest\] Status: FAILURE!",  # doctest
            rb"Assertion failed: .*|^.*: Assertion [`'].*' failed\..*",  # assert(): macOS's, then glibc's
            rb"^AssertionError\b.*",  # Python's assert, in a harness's traceback
            rb".*\bterminating due to uncaught exception\b.*|^terminate called after throwing\b.*",  # C++
            rb"\b[1-9]\d* (?:\w+ )?failures?\b.*|\b[1-9]\d* failure\(s\).*",  # `3 failures`, `2 checks, 2 failures`
            rb"^.*\b(?:[1-9]\d* of \d+ (?:\w+ )?(?:failed|FAILED)|failed [1-9]\d* of \d+)\b.*",  # `3 of 3 runs failed`
            rb"^(?:\[doctest\] )?test cases:.*\| [1-9]\d* failed\b.*",  # Catch2's and doctest's summary
            rb"^=+ .*\b[1-9]\d* failed\b.*",  # pytest's summary
            rb"^==\d+==ERROR: \w+Sanitizer.*|^SUMMARY: \w+Sanitizer.*|^WARNING: ThreadSanitizer.*",  # sanitizers
            rb"^.*\bruntime error: .*",  # UBSan
            rb"^.*: line \d+: +\d+ (?:Abort trap|Segmentation fault|Bus error|Illegal instruction|Trace/BPT trap"
            rb"|Floating point exception|Aborted).*",  # a shell's word for a test that crashed under it
        )
    ),
    re.M,
)
NOT_A_TEST = re.compile(  # a line that reads like a failed test and never is one
    rb"|".join(
        (
            # a build tool's failure: ninja's output that did not build (1.12+ adds `[code=N]`), go test's
            # package, Ant's and Bazel's build
            rb"^\s*FAILED: (?:\[code=\d+\] \S|\S*(?:/|\.(?:o|obj|a|so|dylib|dll|lib|exe|pch|gch)\b))",
            rb"\[(?:build|setup) failed\]\s*$|^\s*BUILD FAILED\b|^\s*FAILED: Build did NOT complete",
            rb"^\s*(?:FAIL|FAILED|failed): +(?:0|none)\s*$",  # a summary of no failure: nothing follows it
        )
    )
)
SGR = re.compile(rb"\x1b\[[\d;]*m")  # a terminal color code: a line is matched without them
NO_RESULT_LINES = (  # a runner's line saying a test it was asked to run gave no result: it voids the log
    rb"^No tests were found",  # ctest: nothing matched
    rb"^ *\d+/\d+ Test +#\d+: .*\*\*\*Not Run",  # ctest: a selected test's executable was never built
    rb"^Ran 0 tests in ",  # unittest: no test method ran (none matched, or a setUpClass/setUpModule error)
    rb"^ImportError: Failed to import test module:",  # unittest: a test module that did not import
    rb"^ERROR: could not load ",  # run.py: a test module that did not import
)
TIMED_OUT_LINES = (  # a runner's line saying its test ran past its bound: no more than exit 124, unless
    # the log also shows a check of the test that failed before it
    rb"^ *\d+/\d+ Test +#\d+: .*\*\*\*Timeout",  # ctest: a test past its TIMEOUT
    rb"^\s+\d+ - \S.* \(Timeout\)",  # ctest's summary of one
    rb"^timed out after \d+ s$",  # run.py: a test past its TEST_TIMEOUT
)
NO_RESULT = re.compile(b"|".join(NO_RESULT_LINES), re.M)
TIMED_OUT = re.compile(b"|".join(TIMED_OUT_LINES), re.M)
CUE = re.compile(  # a word every `FAILED_TEST` line holds: only lines holding one are matched in full
    rb"FAIL|[Ff]ailed|failure|ERROR|Test +#|SEGFAULT|aborted|ILLEGAL|BUS_ERROR|NUMERICAL|OTHER_FAULT|Exception"
    rb"|Assertion|CHECK|REQUIRE|ASSERT|EXPECT|Sanitizer|runtime error|: line \d|not ok|terminat"
)
CRASHES = {4: "SIGILL", 5: "SIGTRAP", 6: "SIGABRT", 7: "SIGBUS", 8: "SIGFPE", 10: "SIGBUS", 11: "SIGSEGV"}


@functools.lru_cache(maxsize=256)
def _log_lines(log: str, stat: tuple[int, int]) -> tuple[str, str, str]:
    """LOG's first no-result, timed-out and failed-test lines ("" for none), each with its spaces folded;
    STAT keys the cache to its content."""
    try:
        data = Path(log).read_bytes()
    except OSError:
        return "", "", ""
    return _folded(NO_RESULT.search(data)), _folded(TIMED_OUT.search(data)), _folded(_failed_test(data))


def _failed_test(data: bytes) -> re.Match[bytes] | None:
    """DATA's first `FAILED_TEST` line that is not `NOT_A_TEST`, matched one cued line at a time without
    its color codes: linear in the log's size."""
    pos = 0
    while cue := CUE.search(data, pos):
        start, end = data.rfind(b"\n", 0, cue.start()) + 1, data.find(b"\n", cue.end())
        end = len(data) if end < 0 else end
        line = SGR.sub(b"", data[start:end])
        if not NOT_A_TEST.search(line) and (found := FAILED_TEST.search(line)):
            return found
        pos = end + 1
    return None


def _folded(found: re.Match[bytes] | None) -> str:
    return " ".join(found.group().decode(errors="replace").split())[:120] if found else ""


def log_lines(log: Path | None) -> tuple[str, str, str]:
    """A job LOG's (no-result, timed-out, failed-test) lines, as `_log_lines`; all "" when it is gone."""
    try:
        s = log.stat() if log is not None else None
    except OSError:
        s = None
    return _log_lines(str(log), (s.st_size, s.st_mtime_ns)) if s else ("", "", "")


def fails_without_miss(st: Json, log: Path | None) -> str:
    """Why a finished --fails-without attempt (ST, its output LOG) shows nothing about the fix, or ""
    when it does: its build built and its log shows a test that ran and failed (`FAILED_TEST`, with no
    `NO_RESULT` line), or the test crashed (`CRASHES`). A failed build is its own miss; exits 125-127
    (`NO_VERDICT`) and a test that only timed out (`TIMED_OUT`) show nothing; any other log shows no
    failed test."""
    built, code = (st.get("build") or {}).get("exit"), st.get("exit")
    if built not in (None, 0):
        return f"the mutant did not build: build failed: not a kill (exit {built}), so it shows nothing about the fix"
    if code in NO_VERDICT:
        return f"its log shows no failed test (exit {code}) that counts: the command was refused or never ran, a miss, never a kill"
    if code == 0:
        return "the test passed without the fix: it must fail there"
    if code == 124:
        return "it timed out, so it shows nothing about the fix"
    void, timed, failed = log_lines(log)
    if void:
        return f"ran no test: its log says {void!r} (exit {code}), so it shows nothing about the fix"
    if failed or crash(code):
        return ""
    if timed:
        return f"it timed out: its log says {timed!r} (exit {code}), so it shows nothing about the fix"
    return (
        f"its log shows no failed test (exit {code}), so it shows nothing about the fix: a test that fails "
        "prints a FAIL line (`FAIL <what>`)"
    )


def crash(code: object) -> str:
    """The crash signal a command's exit CODE reports (SIGSEGV, SIGABRT, ...), or ""."""
    signum = -code if isinstance(code, int) and code < 0 else code - 128 if isinstance(code, int) else 0
    return CRASHES.get(signum, "")


def fails_without_shown(code: int, log: Path | None) -> str:
    """What a counted --fails-without attempt shows: its failed-test line, or its crash."""
    return log_lines(log)[2] or f"the test crashed: {crash(code)}"


def claim(job: Json) -> bool:
    try:
        (job["dir"] / "claim").mkdir()
    except FileExistsError:
        return False
    (job["dir"] / "heartbeat").touch()
    write_json(job["dir"] / "state.json", {**job["state"], "state": "running", "claimed": time.time(), "host": HOST})
    return True


def slot_of(spec: Json) -> str:
    """The build slot a job checks its commit out in, or "" when it has its own checkout."""
    return str(spec.get("slot") or "") if spec.get("commit") else ""


def slot_code(spec: Json) -> str:
    """The code a job puts in its build slot, as reuse keys it (`job_key`): the code tree of its commit
    (without .campaign/), then each --ref's as NAME=TREE. A commit git cannot read stands for itself."""

    def tree(repo: str, commit: str) -> str:
        try:
            return code_tree(Path(repo), commit)
        except (CampaignError, OSError):
            return commit

    refs = sorted(f"{name}={tree(r['repo'], r['commit'])}" for name, r in spec.get("refs", {}).items())
    commit = str(spec.get("commit") or "")
    return " ".join([tree(str(spec.get("repo") or ""), commit) if commit else "", *refs])


def slot_builds(spec: Json, jobs: dict[str, Json]) -> list[Json]:
    """The jobs SPEC runs --after that are in its build slot (JOBS by id), at any code: its builds."""
    slot = slot_of(spec)
    found = [jobs.get(x) for x in spec.get("after", [])] if slot else []
    return [b for b in found if b is not None and slot_of(b["spec"]) == slot]


def guards(spec: Json, jobs: dict[str, Json]) -> list[Json]:
    """The builds whose outputs SPEC runs on, its chain: those that write a build directory it names
    (`shares`) at its code (`at_code`), which it runs --after or a build of its chain does, to any
    depth JOBS holds (the closure: a build's configuration is that of the builds it ran on). A build at
    other code (a gate a mutant is ordered after), or of directories it does not name, only orders it."""
    found: dict[str, Json] = {}
    todo = [spec]
    while todo:
        for b in slot_builds(todo.pop(), jobs):
            if b["id"] not in found and shares(b["spec"], spec) and at_code(spec, b["spec"]):
                found[b["id"]] = b
                todo.append(b["spec"])
    return list(found.values())


ALL = "*"  # the build directories of a job that may write any
DIR = re.compile(r"build(?:[-_][\w.+-]*)?")  # a build directory's name, as disk.BUILD_DIRS names them
FILE = re.compile(r"\.[A-Za-z]+$")  # a name with a file's extension (build-asan.log) is no directory
MENTION = re.compile(
    rf"(?:^|(?<=[\s=:'\"(]))(?P<at>\$\{{?PWD\}}?/|\.\.?/)*(?P<dir>{DIR.pattern})(?=$|(?P<sub>/)|[\s:'\";&|)])"
)
REDIRECT = r"<<-?|>>|[<>]&|>\||<>|<|>|&>>?"  # a redirection operator, without its file descriptor
COMMENT = re.compile(r"(?m)^[ \t]*#.*$")  # a comment line: prose, never a build directory's name
INLINE = re.compile(  # a build of D in text `lex` cannot split: cmake -B D, cmake --build D, ninja -C D, make -C D
    r"\b(?:cmake\s+--build|(?:ninja|make)\s+-C|cmake\b[^\n;&|]*?\s-B)\s*[\"']?(?:\./|\$PWD/)?"
    r"(build(?:[-_][\w.+-]*)?)(?![\w./+-])"
)
TRAILING = re.compile(r"(?m)(?:^|\s)#.*$")  # a comment to its line's end: no build verb in it runs
OPS = "();<>|&\n"  # the characters operators are made of
DOLLAR = r"\$\([^()'\"`]*\)|\$(?!\()"  # an expansion; a substitution only without parentheses or quotes in it
QUOTED = rf"'[^']*'|\"(?:[^\"\\$`]|\\.|{DOLLAR})*\""  # a quoted part of a word
TOKEN = re.compile(
    rf"[ \t]*(?:(?P<op>\d*(?:{REDIRECT})|&&|\|\||;;|[{OPS}])|(?P<word>(?:[^\s'\"\\{OPS}$`]|\\.|{DOLLAR}|{QUOTED})+))"
)
OPAQUE = re.compile(r"[#\\]|\$(?!PWD\b|\{PWD\})")  # a `#`, an escape or an expansion but $PWD, quoted or not
BARE = re.compile(r"[$*?[{}]")  # unquoted: an expansion, a pattern or a brace expansion
SHELLS = frozenset({"sh", "bash", "dash", "zsh"})
WRAPPERS = {"command": 0, "env": 0, "exec": 0, "nice": 0, "nohup": 0, "time": 0, "timeout": 1}  # words after options
VOUCHERS = {"cmake": "--build", "ninja": "-C", "make": "-C"}  # the build verbs a --build vouches by
FLAGS = {**VOUCHERS, "meson": "-C"}  # a build verb's directory flag
CMAKE_TOOLS = frozenset({"-E", "-P", "--install", "--help", "--version", "--find-package"})  # no configure
# the programs and shell words a line may run and stay silent about the directories it does not name
KNOWN_WORDS = (
    "cd ctest mkdir [ test true false : echo printf cat ls head tail wc sort uniq cut tr sleep date pwd basename "
    "dirname readlink realpath stat du df nproc seq md5sum sha256sum cmp exit return break continue set shift export "
    "unset local read wait for case fi done esac"
)
RESERVED = frozenset({"if", "then", "else", "elif", "do", "while", "until", "!", "{", "}"})  # words before a command
KNOWN = frozenset(KNOWN_WORDS.split())
# a vouching verb's words after D, each after a NUL: -jN, -kN, --parallel N, --config C and the target all
VOUCH_ARGS = re.compile(r"(?:\0(?:-[jk]\0?\d*|--parallel[\0=]?\d*|--config[\0=]\w+|(?:--target[\0=])?all))*")
CTEST_WORD = re.compile(  # ctest's words that run tests and build nothing (no -S, -D, -T, --build-and-test)
    r"[^-].*|--test-dir(?:=.*)?|--output-on-failure|-[RELCNVQ]|-LE|-VV|-j\d*|--parallel(?:=\d+)?|--timeout(?:=\d+)?|"
    r"--repeat(?:=.*)?|--stop-on-failure|--no-tests=\w+|--show-only(?:=.*)?|--schedule-random|--rerun-failed"
)


def build_dir(path: str) -> str:
    """PATH as a build directory of the checkout's root (`build`, `./build/`), or "" (a `..` in it too)."""
    if not path or path.startswith(("/", "~", "$")) or ".." in path.split("/"):
        return ""
    name = os.path.normpath(path)
    return name if DIR.fullmatch(name) and not FILE.search(name) else ""


def mentions(word: str, bare: bool = True) -> set[str]:
    """The build directories WORD names: a path (`build/x`, `./build`, `$PWD/build`, `../build`), a
    name after `=` or `:`, and, when BARE, the name alone (`cd D`, an option's argument)."""
    found = set()
    for m in MENTION.finditer(word):
        pathy = m["at"] or m["sub"] or (m.start() and word[m.start() - 1] in "=:")
        if (bare or pathy) and not FILE.search(m["dir"]):
            found.add(m["dir"])
    return found


class Dirs(NamedTuple):
    """The build directories a job may write (ALL: any), those it only reads, which the runner checks
    before it runs, those its --build vouches for as built at its code (`vouches`: among WRITES), and
    those it creates (mkdir, or a configure of D), which it builds when the slot does not hold them."""

    writes: frozenset[str]
    reads: frozenset[str]
    builds: frozenset[str]
    creates: frozenset[str]


def verb_dir(words: list[str]) -> str | None:
    """The directory build command WORDS writes, as its own flag names it ("" when it names none); None
    when WORDS is no build verb (ninja, make, cmake --build, meson compile)."""
    verb, args = os.path.basename(words[0]), words[1:]
    if verb == "meson":
        verb, args = ("meson", args[1:]) if args[:1] == ["compile"] else ("", args)
    flag = FLAGS.get(verb)
    if flag is None or (verb == "cmake" and flag not in args):
        return None
    for i, x in enumerate(args):
        if x == flag:
            return args[i + 1] if i + 1 < len(args) else ""
        if flag == "-C" and x.startswith(flag):
            return x[len(flag) :]
    return ""


def configure_target(words: list[str]) -> tuple[str, int] | None:
    """The directory cmake command WORDS configures without building and the index of the word naming
    it: its -B argument, "" (and 0) for its working directory; None when WORDS is no configure."""
    if os.path.basename(words[0]) != "cmake" or any(x in CMAKE_TOOLS or x == "--build" for x in words):
        return None
    for i, x in enumerate(words[1:], 1):
        if x == "-B":
            return (words[i + 1], i + 1) if i + 1 < len(words) else ("?", 0)
        if x.startswith("-B") and len(x) > 2:
            return x[2:], i
    return "", 0


def lex(text: str) -> tuple[list[str], bool | None]:
    """Shell TEXT's words, dequoted, and operators, taken only from unquoted text (a redirection without
    its descriptor), and whether every word is fully understood: none holds `#`, a backslash, an
    expansion but a double-quoted `$PWD`, or an unquoted glob or brace; None (no tokens) when TEXT does
    not split as the shell does: an unterminated quote, a comment, a backtick, a nested substitution."""
    tokens: list[str] = []
    understood, text, at = True, text.strip(), 0
    while at < len(text):
        m = TOKEN.match(text, at)
        if not m or (m["word"] or "").startswith("#"):
            return [], None
        at, word = m.end(), m["word"]
        token = re.sub(QUOTED, lambda q: q[0][1:-1], word) if word else m["op"].lstrip("0123456789")
        tokens.append(word if word and all(c in OPS for c in token) else token)  # a quoted operator stays quoted
        if word and (OPAQUE.search(word) or (word != "[" and BARE.search(re.sub(QUOTED, "", word)))):
            understood = False
    return tokens, understood


def vouches(text: str, unwrap: bool = True) -> frozenset[str]:
    """The build directories --build TEXT vouches for, by a closed grammar: simple commands joined by
    `&&` alone (one outer `sh -c TEXT` unwrapped; a redirection to a file allowed), D for each conjunct
    `cmake --build D`, `ninja -C D` or `make -C D` followed only by VOUCH_ARGS and preceded only by
    configures, mkdirs and build verbs: another program stops the grammar there. A text `lex` does not
    fully understand, or holding another operator, vouches for none."""
    tokens, understood = lex(text)
    if not understood:
        return frozenset()
    if unwrap and len(tokens) == 3 and tokens[0] in SHELLS and tokens[1] == "-c":
        return vouches(tokens[2], False)
    found: set[str] = set()
    words: list[str] = []
    it = iter([*tokens, "&&"])
    for token in it:
        if re.fullmatch(REDIRECT, token):
            next(it, "")  # its file (a heredoc's body brings a newline)
        elif token != "&&":
            if all(c in OPS for c in token):
                return frozenset()  # ;, ||, |, &, a parenthesis, a heredoc, a newline
            words.append(token)
        elif not words or (words[0] != "mkdir" and configure_target(words) is None and verb_dir(words) is None):
            break  # a program that may change what the conjuncts after it build
        else:
            d = build_dir(words[2]) if words[1:2] == [VOUCHERS.get(words[0])] and len(words) > 2 else ""
            if d and VOUCH_ARGS.fullmatch("".join("\0" + w for w in words[3:])):
                found.add(d)
            words = []
    return frozenset(found)


class Shell(NamedTuple):
    """What shell text does to build directories (`shell_dirs`)."""

    verbs: set[str]  # written by a build verb naming them
    names: set[str]
    creates: set[str]  # mkdir D
    configures: set[str]  # cmake -B D, without a build
    unknown: bool  # a program the tool does not know, or a build verb naming no directory: writes ALL


def shell_dirs(text: str, moved: bool = False) -> Shell:
    """What shell TEXT does to build directories. A build verb (ninja, make, `cmake --build`, `meson
    compile`) writes the D its own flag names, or every one when it names none or runs after a `cd`
    (MOVED); `cmake -B D` alone configures D; `mkdir D` creates it. It names D by `cd D`, an option's
    argument (`--test-dir D`, `tar -C D`), a redirection, mkdir, a path (`D/...`, `$PWD/D`) or `=D`; a
    bare positional argument is opaque. It writes every directory unless it runs, in words `lex`
    understands, known programs alone (KNOWN, the build verbs, a configure, ctest of CTEST_WORD, a
    binary under D by a path without `..`, `sh -c` of such TEXT); a TEXT `lex` cannot split names every
    directory it mentions, builds those an INLINE build verb names, and writes all. A comment line
    (COMMENT) is no part of TEXT."""
    words: list[str] = []
    text = COMMENT.sub("", text)
    tokens, understood = lex(text)
    if understood is None:
        return Shell(set(INLINE.findall(TRAILING.sub("", text))), mentions(text), set(), set(), True)
    out, unknown = Shell(set(), set(), set(), set(), False), not understood

    def simple() -> None:
        nonlocal moved, unknown
        while words and words[0] in RESERVED:
            words.pop(0)
        while words and (re.fullmatch(r"\w+=.*", words[0]) or os.path.basename(words[0]) in WRAPPERS):
            skip = WRAPPERS.get(os.path.basename(words[0]), 0)
            out.names.update(mentions(words.pop(0), bare=False))
            while words and words[0].startswith("-"):
                skip += words.pop(0) == "-n"  # nice -n N
            del words[:skip]
        if not words:
            return
        verb, configure, to = os.path.basename(words[0]), configure_target(words), verb_dir(words)
        inline = verb in SHELLS and len(words) > 2 and re.fullmatch(r"-\w*c\w*", words[1])
        skip = 2 if inline else configure[1] if configure else 0  # read below, or the configure's own -B D
        args = enumerate(zip(words, words[1:]), 1)
        out.names.update(x for i, (a, w) in args if i != skip for x in mentions(w, bare=a.startswith("-")))
        ran = set() if ".." in words[0].split("/") else mentions(words[0], bare=False)  # a program run from D
        out.names.update(ran | (mentions(words[1]) if verb == "cd" and len(words) > 1 else set()))
        if inline:
            inner = shell_dirs(words[2], moved)
            for mine, theirs in zip(out[:4], inner[:4]):
                mine.update(theirs)
            unknown |= inner.unknown
        elif to is not None:
            d = "" if moved else build_dir(to)
            out.verbs.update({d} if d else set())
            unknown |= not d
        elif configure is not None:
            d = "" if moved else build_dir(configure[0] or ".")
            out.configures.update({d} if d else set())
            unknown |= not d
        elif verb == "mkdir" and not moved:
            out.creates.update(x for x in (build_dir(w.split("/")[0]) for w in words[1:] if w[:1] != "-") if x)
            out.names.update(out.creates)
        elif (not ran and verb not in KNOWN) or (verb == "ctest" and not all(map(CTEST_WORD.fullmatch, words))):
            unknown = True
        moved |= verb == "cd"
        words.clear()

    it = iter(tokens)
    for token in it:
        if any(c not in OPS for c in token):
            words.append(token)
        elif re.fullmatch(REDIRECT, token):
            out.names.update(mentions(next(it, "")))
        else:
            simple()
    simple()
    return out._replace(unknown=unknown)


@functools.lru_cache(maxsize=1 << 10)
def _job_dirs(cmd: str, build: str, cwd: str) -> Dirs:
    def at(names: Collection[str], where: str = cwd) -> frozenset[str]:
        return frozenset(os.path.normpath(os.path.join(where, x)) for x in names)

    c, b = shell_dirs(cmd), shell_dirs(build)  # the command runs in --cwd, its --build at the root
    builds, verbs, names = at(vouches(build), ""), at(c.verbs) | at(b.verbs, ""), at(c.names) | at(b.names, "")
    configures = (at(c.configures) | at(b.configures, "")) - builds
    creates = (at(c.creates) | at(b.creates, "")) - builds
    every = c.unknown or b.unknown or not (verbs | names | configures)  # an unknown program, or naming none
    writes = builds | verbs | configures | ({ALL} if every else set())
    return Dirs(writes, names - builds - verbs, builds, creates | configures)


def job_dirs(spec: Json) -> Dirs:
    """The build directories a job may write, only reads, builds and creates, relative to its checkout's
    root, from its --build and command, each through `shell_dirs`: every directory either names and no
    build verb writes is read. Only its --build vouches, by `vouches`: a build verb in the command
    writes D and vouches for none. A configure writes D, vouching for none, and is no read of D. Whether
    a directory it creates (mkdir, a configure) is built is the slot's call (`runner.slot_dirs`)."""
    return _job_dirs(str(spec.get("cmd") or ""), str(spec.get("build") or ""), str(spec.get("cwd") or ""))


def touches(writes: Collection[str], dirs: Collection[str]) -> bool:
    """Whether a job writing WRITES may change one of DIRS: ALL on either side matches every directory."""
    return bool(writes) and (ALL in writes or ALL in dirs or bool(set(writes) & set(dirs)))


def shares(build: Json, spec: Json) -> bool:
    """Whether BUILD writes a build directory SPEC names, so SPEC runs on its outputs."""
    mine = job_dirs(spec)
    return touches(job_dirs(build).writes, mine.writes | mine.reads)


STAMP_KEEP = 8  # a stamp's last lines, and each directory's last writers, kept beyond the awaited builds


class Line(NamedTuple):
    """A line of a slot's stamp: the job, the code of the slot's sources at its end (`runner.tree_code`:
    its own, or a patched tree's), and the build directories it may write, only reads and left complete
    (BUILDS, among WRITES: the build tool had nothing left to do, `runner.complete`). A directory's
    stamp is its last writer's line. ALL in WRITES, a job still running or one whose runner died, may
    have written every directory and left none complete."""

    job: str
    code: str
    writes: frozenset[str]
    reads: frozenset[str]
    builds: frozenset[str]


def stamp_file(slot: str) -> Path:
    """Build slot SLOT's stamp, beside its lock: one line per job that ran there, oldest first, `JOB
    CODE` for a job writing ALL (every line of a slot stamped before directories) and `JOB
    CODE<TAB>writes=D,... reads=D,...[ builds=D,...]` for one naming its build directories; without
    `builds=`, it builds those it writes."""
    return jobs_dir() / "slots" / f"{slot}.commit"


def stamp_lines(slot: str) -> list[Line]:
    """SLOT's stamp, oldest first; none when no job stamped it."""
    try:
        text = stamp_file(slot).read_text()
    except (FileNotFoundError, NotADirectoryError):
        return []
    out: list[Line] = []
    for x in text.splitlines():
        head, tab, dirs = x.partition("\t")
        jid, _, code = head.partition(" ")
        fields = {k: v for k, _, v in (f.partition("=") for f in dirs.split())} if tab else {"writes": ALL}
        if jid:
            writes, reads = (frozenset(filter(None, fields.get(k, "").split(","))) for k in ("writes", "reads"))
            builds = frozenset(filter(None, fields["builds"].split(","))) if "builds" in fields else writes - {ALL}
            out.append(Line(jid, code, writes, reads, builds))
    return out


def slot_dirs(spec: Json) -> Dirs:
    """The build directories job SPEC writes, reads and builds in its slot now (`job_dirs`): one it
    creates (mkdir, a configure) it builds at its code when the slot does not hold it."""
    dirs, root = job_dirs(spec), jobs_dir() / "slots" / spec["slot"]
    made = frozenset(d for d in dirs.creates if not (root / d).is_dir())
    return Dirs(dirs.writes | made, dirs.reads - made, dirs.builds | made, dirs.creates)


def outside_only(spec: Json) -> bool:
    """Whether job SPEC declares what it reads and none of it is in its slot: --inputs of absolute
    paths alone (binaries copied out by commit hash)."""
    inputs = spec.get("inputs") or []
    return bool(inputs) and all(os.path.isabs(x) for x in inputs)


def chain(spec: Json) -> list[Json]:
    """Job SPEC's chain, the builds it runs on: those it runs --after in its slot at its code, and
    those they ran --after in turn (`guards`, over the store's jobs of its slot). The one chain: claim,
    submit and rerun (`runs_on`, `holds`, `chained`) and the worker's order read it."""
    jobs: dict[str, Json] = {}
    slot, todo = slot_of(spec), list(spec.get("after", []))
    while todo:
        x = todo.pop()
        if x not in jobs and (j := job_of(x)) is not None:
            jobs[x] = j
            todo += j["spec"].get("after", []) if slot_of(j["spec"]) == slot else []
    return guards(spec, jobs)


def own_builds(spec: Json) -> frozenset[str]:
    """The build directories job SPEC's own steps build whole before it reads them, by the closed
    grammar (`vouches`): its --build's, those it creates in the slot (`slot_dirs`) and those of its
    command's leading conjuncts. It builds these first, whatever the stamp says of them."""
    cwd = str(spec.get("cwd") or "")
    first = vouches(str(spec.get("cmd") or ""))
    return slot_dirs(spec).builds | frozenset(os.path.normpath(os.path.join(cwd, x)) for x in first)


def runs_on(spec: Json, lines: list[Line], built: Collection[str] = ()) -> frozenset[str]:
    """The build directories job SPEC runs on in its slot: those its command or --build names that its
    own steps do not build whole (`own_builds`, and BUILT, those its build step left complete), one it
    builds in part (one target, a configure) included when its chain built it; naming none, those its
    chain built in the stamp LINES, or ALL, the whole slot, when they built none. --inputs outside the
    slot (`outside_only`) stand for the chain's directories of a job naming none; they remove no named
    one. Every reader of the stamp asks this."""
    dirs = slot_dirs(spec)
    own = own_builds(spec) | frozenset(built)
    ids = {b["id"] for b in chain(spec)}
    theirs = frozenset(d for x in lines if x.job in ids for d in x.builds)
    if (dirs.writes | dirs.reads) - {ALL}:
        return (dirs.reads | (dirs.writes & theirs)) - own - {ALL}
    if outside_only(spec):
        return frozenset()
    return theirs - own if own or theirs else frozenset({ALL})


def bearing(lines: list[Line], job: Json) -> list[tuple[str, str]]:
    """The (job, code) of the stamp LINES that bear on JOB: its own, those of the jobs it runs --after,
    and the `mover` of each directory it runs on (`runs_on`) as JOB found it: the directory's stamp,
    its last writer's line, or for the whole slot the first mover since each build it runs --after.
    `holds` in hindsight: every reader of a slot job's stamp reads these."""
    spec = job["spec"]
    mine = max((i for i, x in enumerate(lines) if x.job == job["id"]), default=len(lines))
    script = bool(spec.get("build")) and shell_dirs(str(spec["build"])).unknown  # its builds are on its line
    reads = runs_on(spec, lines, lines[mine].builds if script and mine < len(lines) else ())
    before, after = lines[:mine], spec.get("after", [])
    found: list[Line] = []
    for d in reads:
        if d == ALL:  # since each job it runs --after, at any code: the anchors `reuse.slot_races` reads
            since = [
                max(i for i, x in enumerate(before) if x.job == b) for b in after if any(x.job == b for x in before)
            ]
        else:  # the directory's stamp: its last writer's line
            since = [max((i for i, x in enumerate(before) if touches(x.writes, {d})), default=0) - 1]
        found += [m for s in since if (m := mover(spec, before, d, s)) is not None]
    kept = {job["id"], *after}
    return [(x.job, x.code) for x in lines if x.job in kept or any(x is m for m in found)]


def read_stamp(slot: str, job: Json | None = None) -> list[tuple[str, str]]:
    """The (job, code) lines of SLOT's stamp, oldest first: all of them, or those bearing on JOB's."""
    lines = stamp_lines(slot)
    return bearing(lines, job) if job is not None else [(x.job, x.code) for x in lines]


def write_stamp(slot: str, jid: str, code: str, awaited: Collection[str], dirs: Dirs | None = None) -> None:
    """Appends job JID at CODE, with the build directories it may write, reads and builds in the slot
    (DIRS; none given: it may write every one), to SLOT's stamp, under the slot's lock, before the job
    builds or runs. It keeps the lines from the oldest of AWAITED (the builds pending jobs run after),
    the last ones, each directory's last writers while it exists, and after each held directory's last
    build that build and the first line at each other code that may write it (`held` reads them)."""
    writes, reads, builds = (
        (dirs.writes, dirs.reads, dirs.builds) if dirs else (frozenset({ALL}), frozenset(), frozenset())
    )
    lines = [*stamp_lines(slot), Line(jid, code, writes, reads - builds, builds)]
    first = min((i for i, x in enumerate(lines) if x.job in awaited), default=len(lines))
    kept = set(range(min(first, max(0, len(lines) - STAMP_KEEP)), len(lines)))
    root = jobs_dir() / "slots" / slot
    by_dir: dict[str, list[int]] = {}
    for i, x in enumerate(lines):
        for d in x.writes:
            if d == ALL or (root / d).is_dir():
                by_dir.setdefault(d, []).append(i)
    kept.update(i for found in by_dir.values() for i in found[-STAMP_KEEP:])
    for d in {d for x in lines for d in x.builds if (root / d).is_dir()}:
        last = max(i for i, x in enumerate(lines) if d in x.builds)
        codes = {lines[last].code}
        kept.add(last)
        for i in range(last + 1, len(lines)):
            if touches(lines[i].writes, {d}) and lines[i].code not in codes:
                codes.add(lines[i].code)
                kept.add(i)

    def shown(x: Line) -> str:
        if x.writes == {ALL} and not x.reads:
            return f"{x.job} {x.code}\n"
        extra = f" builds={','.join(sorted(x.builds))}" if x.builds != x.writes - {ALL} else ""
        return f"{x.job} {x.code}\twrites={','.join(sorted(x.writes))} reads={','.join(sorted(x.reads))}{extra}\n"

    atomic_write(stamp_file(slot), "".join(shown(x) for i, x in enumerate(lines) if i in kept))


def awaited(slot: str, jobs: list[Json]) -> set[str]:
    """The jobs a queued or running job in SLOT runs --after, and the builds of its chain beyond them
    (`guards`): the stamp keeps their lines."""
    by_id = {j["id"]: j for j in jobs}
    pending = [j for j in jobs if slot_of(j["spec"]) == slot and j["state"].get("state") in ("queued", "running")]
    return {b["id"] for j in pending for b in [*slot_builds(j["spec"], by_id), *guards(j["spec"], by_id)]}


def job_of(jid: str) -> Json | None:
    """Job JID's record, or None when the store no longer has it."""
    d = jobs_dir() / jid
    return load_job(d) if (d / "spec.json").exists() else None


DIRTY = " +"  # in a stamp line's code, before the digest of the slot's uncommitted changes: no job's code
HELD, NEVER, INCOMPLETE, OTHER = "", "never", "incomplete", "other"  # a verdict's kind, by the stamp alone
UNCHAINED = "unchained"  # complete at the job's code, by a job outside its chain, which left it complete nowhere
UNCHAINED_WHY = (
    "which is none of the builds this job runs --after, directly or through them, and none of those left it complete"
)
LOST, FAILED, GONE = "lost", "failed", "gone"  # the stamp holds; its writer or the directory is not there
MOVED, UNSTAMPED = "moved", "unstamped"  # a build it runs --after built it and it holds no more; that build has no line
NINJA, MAKE = "ninja", "make"  # a build directory's tool (`build_tool`)
UNSTAMPED_WHY = "the slot holds no stamp of it (it never stamped there, or the slot was removed, made again or trimmed)"


class Verdict(NamedTuple):
    """Whether build directory D is a job's to run on (`holds`): KIND, HELD or why not; LINE, D's stamp
    (its last writer's line); BUILD, the last line that held D for the job, and MOVER, the first line
    since that moved it (`mover`): MOVED when BUILD is of the job's chain for D (`chained`), which `job
    rerun` builds again; TOOL, D's build tool (`build_tool`).
    A kind's remedies are REMEDIES' (`remedies`)."""

    kind: str
    d: str
    line: Line | None = None
    build: Line | None = None
    mover: Line | None = None
    tool: str = ""


def built_ok(job: Json) -> bool:
    """Whether JOB's --build, when it has one, passed: its exit 0."""
    return not job["spec"].get("build") or (job["state"].get("build") or {}).get("exit") == 0


def docs_apart(spec: Json, other: Json) -> bool:
    """Whether job OTHER's commits differ from SPEC's only in campaign files and the docs SPEC neither
    reads nor tests (`reuse.job_code`, with its campaign's tested_docs): the same code."""
    if set(spec.get("refs", {})) != set(other.get("refs", {})) or not other.get("commit"):
        return False
    pairs = [(str(spec["repo"]), str(spec["commit"]), str(other["commit"]))]
    pairs += [(r["repo"], r["commit"], other["refs"][k]["commit"]) for k, r in spec.get("refs", {}).items()]
    code_to = _reuse.job_code(spec, _reuse.tested_docs(spec))
    for repo, mine, theirs in pairs:
        if mine == theirs:
            continue
        p = subprocess.run(
            ["git", "-C", repo, "diff", "--name-only", "--no-renames", mine, theirs, "--"],
            capture_output=True,
            text=True,
            env=git_env(),
        )
        if p.returncode:
            return False
        paths = p.stdout.splitlines()
        if any(not is_meta(x) and code_to(x) for x in paths):
            return False
    return True


def at_code(spec: Json, other: Json) -> bool:
    """Whether job OTHER is at job SPEC's code: its `slot_code`, or one differing only in docs
    (`docs_apart`). The one code compare: a job's chain (`guards`) and its stamp (`same_code`) ask it."""
    return slot_code(other) == slot_code(spec) or docs_apart(spec, other)


def same_code(spec: Json, job: str, code: str) -> bool:
    """Whether a stamp line of JOB at CODE is at SPEC's code: CODE is its `slot_code`, or JOB is at its
    code (`at_code`). A patched tree (DIRTY) is no job's code."""
    if code == slot_code(spec):
        return True
    other = None if DIRTY in code else job_of(job)
    return other is not None and at_code(spec, other["spec"])


def chained(spec: Json, d: str) -> frozenset[str] | None:
    """Job SPEC's chain for build directory D: the builds of its chain (`chain`) that may write D. None
    when it has none: it names no build of D, so any job's complete build of D at its code is its to
    run on."""
    return frozenset(b["id"] for b in chain(spec) if touches(job_dirs(b["spec"]).writes, {d})) or None


def moves(spec: Json, x: Line, d: str, mine: Collection[str] | None) -> bool:
    """Whether stamp line X leaves build directory D not SPEC's to run on: it may have written D and
    did not leave it complete at SPEC's code (`same_code`), or SPEC has a chain for D (MINE, `chained`)
    and X is not of it. Equal code is not enough for a job that runs --after a build of D: a
    configuration (flags, environment, untracked inputs) is not code. For ALL, the whole slot of a job
    naming no directory, where no directory's stamp says what is complete: any write at other code."""
    if not touches(x.writes, {d}):
        return False
    ours = d == ALL or ((mine is None or x.job in mine) and d in x.builds)
    return not (ours and same_code(spec, x.job, x.code))


def mover(spec: Json, lines: Sequence[Line], d: str, since: int) -> Line | None:
    """The first of the stamp LINES after index SINCE that moves build directory D from job SPEC
    (`moves`); None while D stays SPEC's to run on. The one rule of who may move a directory: claim,
    submit and rerun (`holds`), the race reading (`bearing`, `reuse.slot_races`) and reuse
    (`moved_since`) ask it."""
    mine = chained(spec, d)
    return next((x for x in lines[since + 1 :] if moves(spec, x, d, mine)), None)


def build_tool(slot: str, d: str) -> str:
    """The tool that says whether build directory D of SLOT is complete (`runner.complete`): NINJA with
    a build.ninja, MAKE with a Makefile alone, "" with neither, which is never complete."""
    root = jobs_dir() / "slots" / slot / d
    return NINJA if (root / "build.ninja").is_file() else MAKE if (root / "Makefile").is_file() else ""


def lacks(x: Line, there: bool) -> str:
    """What stamp line X, which holds its directory, lacks to be run on: LOST, its job is gone from the
    store; FAILED, its --build did not pass; GONE, the directory is not THERE. HELD when nothing."""
    writer = job_of(x.job)
    if writer is None:
        return LOST
    if not built_ok(writer):
        return FAILED
    return HELD if there else GONE


def holds(spec: Json, lines: list[Line], d: str) -> Verdict:
    """The one predicate: whether build directory D of job SPEC's slot is SPEC's to run on by the stamp
    LINES. D's stamp is its last writer's line; D holds when that line does not move it (`mover`: it
    left D complete at SPEC's code, and is of SPEC's chain for D when it has one, `chained`), its job is
    in the store with no failed --build, and D is there (`lacks`). ALL, the whole slot: each build of SPEC's chain has a line
    and no line since moved it. Claim, submit and rerun ask it (`runner.refusal`)."""
    if d == ALL:
        for b in chain(spec):
            at = max((i for i, x in enumerate(lines) if x.job == b["id"]), default=-1)
            if at < 0:
                none: frozenset[str] = frozenset()
                return Verdict(UNSTAMPED, d, None, Line(b["id"], slot_code(b["spec"]), none, none, none))
            m = mover(spec, lines, d, at)
            if m is not None:
                return Verdict(MOVED, d, m, lines[at], m)
        return Verdict(HELD, d)
    tool = build_tool(spec["slot"], d)
    last = max((i for i, x in enumerate(lines) if touches(x.writes, {d})), default=-1)
    if last < 0:
        return Verdict(NEVER, d, tool=tool)
    x, there = lines[last], (jobs_dir() / "slots" / spec["slot"] / d).is_dir()
    if mover(spec, lines, d, last - 1) is None:
        return Verdict(lacks(x, there), d, x, tool=tool)
    kept = (i for i in range(last) if touches(lines[i].writes, {d}) and mover(spec, lines[: i + 1], d, i - 1) is None)
    at = max(kept, default=-1)
    if at >= 0 and lines[at].job in (chained(spec, d) or ()):
        return Verdict(MOVED, d, x, lines[at], mover(spec, lines, d, at), tool)
    if at >= 0 and not there:
        return Verdict(GONE, d, lines[at], tool=tool)
    if at >= 0:  # a job outside any chain of SPEC's held it
        return Verdict(OTHER if d in x.builds else INCOMPLETE, d, x, lines[at], mover(spec, lines, d, at), tool)
    if d not in x.builds:
        return Verdict(INCOMPLETE, d, x, tool=tool)
    adopted = {**spec, "after": [*spec.get("after", []), x.job]}  # SPEC, were it to run --after the writer
    if mover(adopted, lines, d, last - 1) is not None:
        return Verdict(OTHER, d, x, tool=tool)
    return Verdict(lacks(x, there) or UNCHAINED, d, x, tool=tool)


def shown(jid: str, code: str) -> str:
    """Job JID's commit and --ref commits, cut to 12 characters; its CODE when the store lost it."""
    job = job_of(jid)
    if job is None:
        return " ".join(f"{k}={v[:12]}" if v else k[:12] for k, _, v in (x.partition("=") for x in code.split()))
    refs = sorted(f"{k}={r['commit'][:12]}" for k, r in job["spec"].get("refs", {}).items())
    return " ".join([str(job["spec"].get("commit") or "")[:12], *refs])


def moved_since(build: Json) -> str:
    """Why the slot no longer holds BUILD's outputs, by its stamp: no line of BUILD, or a later line
    moved, from a job running --after BUILD alone (`mover`), a directory BUILD left complete or, when
    it left none, one its chain did (`chain`) or the whole slot. "" when the slot holds them."""
    reader, lines = {**build["spec"], "after": [build["id"]]}, stamp_lines(slot_of(build["spec"]))
    at = max((i for i, x in enumerate(lines) if x.job == build["id"]), default=-1)
    if at < 0:
        return UNSTAMPED_WHY
    ids = {b["id"] for b in chain(reader)}
    theirs = {d for x in lines[:at] if x.job in ids for d in x.builds}
    for d in sorted(lines[at].builds) or [*sorted(theirs), ALL]:
        m = mover(reader, lines, d, at)
        if m is not None:
            return f"{m.job} at {shown(m.job, m.code)} ran since"
    return ""


SLOT_MOVED = "slot moved: "  # how the cause of a job whose --after build no longer holds begins
RULE = "a job runs on a build directory only when its stamp is complete at the job's own code"
WORK = {  # why a directory is incomplete, by its build tool
    NINJA: "`ninja -C {d} -n` reports work left",
    MAKE: "a Makefiles tree, which `make -q -C {d}` never reports complete",
    "": "it has no build.ninja or Makefile to ask",
}
RERUN, ADOPT, BUILD, AFTER = "rerun", "adopt", "build", "after"  # a remedy: after it `holds` accepts the job
# The one remedy table, by a verdict's kind: RERUN builds the --after build again, ADOPT runs --after the
# directory's last writer, BUILD builds the directory in the job itself, AFTER runs --after a new build of it.
REMEDIES: dict[str, tuple[str, ...]] = {
    NEVER: (BUILD, AFTER),
    INCOMPLETE: (BUILD, AFTER),
    OTHER: (BUILD, AFTER),
    UNCHAINED: (ADOPT, BUILD, AFTER),
    LOST: (BUILD, AFTER),
    FAILED: (BUILD, AFTER),
    GONE: (BUILD, AFTER),
    MOVED: (RERUN, BUILD, AFTER),
    UNSTAMPED: (RERUN,),
}
CLAIM, SUBMIT, AGAIN = (
    "claim",
    "submit",
    "again",
)  # where a refusal is said: claim's exit 125, `job submit`, `job rerun`
SAID = {
    CLAIM: "{causes}. The command did not run: {fix}",
    SUBMIT: "{causes}. Claim would refuse it, so it is not queued: {fix}",
    AGAIN: "{jid} would end 125 again, its command not run: {causes}. To run it, {fix}",
}
RERUNS = {  # RERUN as each place says it; `job rerun` (AGAIN) is what was refused
    CLAIM: "`campaign job rerun {jid}`",
    SUBMIT: "run that build again and submit this job --after the new one",
}
FIXES = {
    ADOPT: "submit it --after {job}, whose build of {d} it then runs on",
    BUILD: (
        "submit it again with a --build that builds {d} whole, ending `&& cmake --build {d}` (or `ninja -C {d}`, "
        "`make -C {d}`; simple commands joined by && alone vouch), or begin its command with that build"
    ),
    AFTER: (
        "submit it --after a new build of {d} at its code that leaves it complete (`ninja -C {d} -n` reports no "
        "work, `make -q -C {d}` exits 0)"
    ),
}


def remedies(v: Verdict, where: str = CLAIM) -> tuple[str, ...]:
    """The remedies of verdict V's kind (REMEDIES) after which `holds` accepts the job, as said at
    WHERE: for the whole slot (ALL), which names no directory to build, the rerun alone; for a
    Makefiles tree, which no build leaves complete, the job's own build alone; no rerun where `job
    rerun` is what was refused."""
    found = REMEDIES.get(v.kind, ())
    if v.d == ALL:
        found = tuple(r for r in found if r == RERUN)
    elif v.tool == MAKE:
        found = tuple(r for r in found if r == BUILD)
    return tuple(r for r in found if r != RERUN or where in RERUNS)


def coded(x: Line) -> str:
    """Stamp line X's commits as a refusal shows them, a patched tree named as one."""
    return shown(x.job, x.code) + (" (patched)" if DIRTY in x.code else "")


def causes(spec: Json, found: list[Verdict]) -> str:
    """Why job SPEC must not run, by the verdicts FOUND: each directory, its stamp (the code, by which
    job, complete or why not) and what it lacks, those of a moved --after build first. "" for none."""
    moved: list[str] = []
    other: list[str] = []
    for v in found:
        x, b, m = v.line, v.build, v.mover
        named = f"build directory {v.d} in slot {spec['slot']}"
        done = "complete" if x and v.d in x.builds else f"incomplete ({WORK[v.tool].format(d=v.d)})"
        stamp = f"stamped at {coded(x)} by {x.job}, {done}" if x else ""
        if v.kind == UNSTAMPED and b is not None:
            moved.append(f"{SLOT_MOVED}built at {coded(b)} by {b.job}; {UNSTAMPED_WHY}")
        elif v.kind == MOVED and b is not None and m is not None:
            now = f" ({named} is {stamp})" if v.d != ALL else ""
            moved.append(f"{SLOT_MOVED}built at {coded(b)} by {b.job}; {m.job} at {coded(m)} ran since{now}")
        elif v.kind == NEVER or x is None:
            other.append(f"{named} was never built there (no stamp line writes it)")
        elif v.kind == LOST:
            other.append(f"{named} was last built at {coded(x)} by {x.job}, which is gone from the store")
        elif v.kind == FAILED:
            other.append(f"{named} was last built at {coded(x)} by {x.job}, which did not pass")
        elif v.kind == GONE:
            other.append(f"{named} is gone (last built at {coded(x)} by {x.job})")
        elif v.kind == UNCHAINED:
            other.append(f"{named} is {stamp}, {UNCHAINED_WHY}")
        elif b is not None and m is not None:
            was = f"was built at {coded(b)} by {b.job}, then {m.job} at {coded(m)} may have written it"
            other.append(f"{named} {was} (it is {stamp})")
        else:
            other.append(f"{named} is {stamp}")
    text = "; ".join(moved + other)
    return f"{text}: {RULE}" if other else text


def refused(spec: Json, found: list[Verdict], where: str, jid: str = "") -> str:
    """The one text of a refusal of job SPEC (JID) at WHERE (CLAIM, SUBMIT or AGAIN): the `causes` of
    the verdicts FOUND and, per directory, its `remedies`. "" for none. Every refusal says this."""
    if not found:
        return ""
    fixes = []
    for v in found:
        job = v.line.job if v.line is not None else ""
        said = [(RERUNS[where] if r == RERUN else FIXES[r]).format(jid=jid, job=job, d=v.d) for r in remedies(v, where)]
        fixes.append(", or ".join(said))
    if len(found) > 1:
        fixes = [f"for {'the slot' if v.d == ALL else v.d}, {x}" for v, x in zip(found, fixes)]
    return SAID[where].format(jid=jid, causes=causes(spec, found), fix="; ".join(fixes))


def resolve_job(jid: str) -> Json:
    d = jobs_dir() / jid
    if not (d / "spec.json").exists():
        die(f"no job {jid}")
    return load_job(d)


from . import reuse as _reuse  # noqa: E402  # last: reuse imports this module, and `docs_apart` reads its doc rules
