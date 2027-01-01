"""Git repositories: refs, history, objects and trees, read once per command where they cannot change."""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import sys
import time
from collections.abc import Callable, Collection, Generator
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .core import (
    FIXED_REV,
    LEAD_FILES,
    META,
    Busy,
    CampaignError,
    Json,
    die,
    git,
    git_ok,
    jobs_dir,
    pool,
    read_object,
    resolve,
    warm_fingerprint,
)

if TYPE_CHECKING:  # imported when used: concurrent.futures imports logging, a sixth of a command's start
    from concurrent.futures import Future


def toplevel(path: Path) -> Path:
    return Path(git(path, "rev-parse", "--show-toplevel"))


def main_checkout(repo: Path) -> Path:
    return Path(git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")).parent


def main_branch(repo: Path) -> str:
    for name in (os.environ.get("CAMPAIGN_MAIN", ""), "main", "master"):
        if name and has_branch(repo, name):
            return name
    die(f"{repo}: no main or master branch (set CAMPAIGN_MAIN)")


def has_branch(repo: Path, name: str) -> bool:
    if _heads:
        return branch_head(repo, name) is not None
    return git_ok(repo, "show-ref", "--verify", "--quiet", f"refs/heads/{name}")


SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_fixed: dict[tuple[str, ...], Any] = {}  # answers about commits, which never change
_heads: list[dict[str, dict[str, str]]] = []  # branch heads, while a command only reads
_listed: list[list[Json]] = []  # the job store's jobs, while a command only reads


@contextlib.contextmanager
def frozen() -> Generator[None, None, None]:
    """Reads each repository's branch heads and the job store once, for a command that only reads
    (status asks about each branch and job many times); commands that move branches or change jobs
    always read them again."""
    _heads.append({})
    try:
        yield
    finally:
        _heads.pop()
        if not _heads:
            _listed.clear()
            _status.clear()
            _worktrees.clear()


def branch_head(repo: Path, ref: str) -> str | None:
    if not _heads or SHA.fullmatch(ref):
        return None
    return repo_refs(repo).get(f"refs/heads/{ref}")


def repo_refs(repo: Path) -> dict[str, str]:
    """While frozen, a repository's refs and the commits they name (tags peeled), listed once."""
    snapshot = _heads[0]
    if str(repo) not in snapshot:
        listing = git(repo, "for-each-ref", "--format=%(objectname) %(*objectname) %(refname)", check=False)
        rows = (x.split(" ") for x in listing.splitlines())
        snapshot[str(repo)] = {r[2]: r[1] or r[0] for r in rows if len(r) == 3}
    return snapshot[str(repo)]


REF_NAME = re.compile(r"(?![0-9a-f]+$)(?![A-Z_]+$)[\w.-]+(/[\w.-]+)*")  # a ref's name: no id, HEAD or rev expression


def frozen_ref(repo: Path, ref: str) -> str | None:
    """While frozen, the commit a ref's name names (a branch first, then git's order), or "" when no
    ref has that name; None when only git can say (not frozen, a commit id, HEAD, an expression)."""
    if not _heads or not REF_NAME.fullmatch(ref):
        return None
    refs = repo_refs(repo)
    for name in (f"refs/heads/{ref}", ref, f"refs/{ref}", f"refs/tags/{ref}", f"refs/remotes/{ref}"):
        if name.startswith("refs/") and name in refs:
            return refs[name]
    return refs.get(f"refs/remotes/{ref}/HEAD", "")


def on_commits(key: tuple[str, ...], ask: Callable[[], Any]) -> Any:
    """ask(), remembered when every argument after the first two is a commit id: in the process,
    and on disk for every later command, since what git says of fixed commits never changes."""
    return on_commits_all([key], lambda _: [ask()])[0]


def on_commits_all(keys: list[tuple[str, ...]], ask: Callable[[list[tuple[str, ...]]], list[Any]]) -> list[Any]:
    """on_commits for many keys: ask(the keys not yet known) answers them, in their order, at once."""
    fixed = [all(SHA.fullmatch(x) for x in key[2:]) for key in keys]
    for key in (k for k, f in zip(keys, fixed) if f and k not in _fixed):
        with contextlib.suppress(OSError, ValueError):
            _fixed[key] = json.loads(fact_path(key).read_text())
    missing = list(dict.fromkeys(k for k, f in zip(keys, fixed) if not f or k not in _fixed))
    answers = dict(zip(missing, ask(missing))) if missing else {}
    for key, f in zip(keys, fixed):
        if f and key in answers and key not in _fixed:
            _fixed[key] = answers[key]
            path = fact_path(key)
            path.parent.mkdir(exist_ok=True)
            tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
            tmp.write_text(json.dumps(answers[key]))
            tmp.replace(path)
    return [_fixed[k] if f else answers[k] for k, f in zip(keys, fixed)]


def fact_path(key: tuple[str, ...]) -> Path:
    return jobs_dir() / ".facts" / hashlib.sha256(json.dumps(key).encode()).hexdigest()[:32]


def rev(repo: Path, ref: str) -> str:
    if FIXED_REV.fullmatch(ref):  # a commit's ancestors never move: the reader answers
        return resolve(repo, f"{ref}^{{commit}}") or die(f"{repo}: no commit {ref}")
    return frozen_ref(repo, ref) or git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")


def has_ref(repo: Path, ref: str) -> bool:
    if FIXED_REV.fullmatch(ref):
        return bool(resolve(repo, f"{ref}^{{commit}}"))
    known = frozen_ref(repo, ref)
    return bool(known) if known is not None else git_ok(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")


def parent_of(repo: Path, commit: str) -> str:
    """A commit's first parent, or "" for a root commit (or no commit)."""
    if not SHA.fullmatch(commit):
        return git(repo, "rev-parse", "-q", "--verify", f"{commit}^", check=False)
    return str(on_commits(("parent", str(repo), commit), lambda: resolve(repo, f"{commit}^")))


def worktree_paths(repo: Path) -> list[str]:
    """Every checkout of REPO (`git worktree list`), listed once while frozen."""
    if not _heads or str(repo) not in _worktrees:
        listing = git(repo, "worktree", "list", "--porcelain", check=False)
        paths = [x[len("worktree ") :] for x in listing.splitlines() if x.startswith("worktree ")]
        if not _heads:
            return paths
        _worktrees[str(repo)] = paths
    return _worktrees[str(repo)]


_worktrees: dict[str, list[str]] = {}


def ancestor(repo: Path, a: str, b: str) -> bool:
    a, b = branch_head(repo, a) or a, branch_head(repo, b) or b  # while frozen, a branch is its commit
    return bool(on_commits(("ancestor", str(repo), a, b), lambda: git_ok(repo, "merge-base", "--is-ancestor", a, b)))


_reachable: dict[tuple[str, str], set[str]] = {}


def off_branch(repo: Path, commits: list[str], ref: str) -> set[str]:
    """Which of COMMITS are not in REF's history: one listing of that history (Xapiand's 15k
    commits list in about 0.3 s), and none while REF stays at the commit it was asked at."""
    head = rev(repo, ref)
    shas = sorted({x for x in commits if SHA.fullmatch(x)})
    off: list[str] = on_commits(("off-branch", str(repo), head, *shas), lambda: sorted(set(shas) - history(repo, head)))
    return {*off, *(x for x in commits if not SHA.fullmatch(x) and not ancestor(repo, x, ref))}


def history(repo: Path, ref: str) -> set[str]:
    key = (str(repo), ref)
    if key not in _reachable:
        _reachable[key] = set(git(repo, "rev-list", ref, check=False).split())
    return _reachable[key]


_status: dict[Path, Future[list[str]]] = {}


def changed_files(place: Path) -> list[str]:
    """A checkout's uncommitted changes (`git status --porcelain`), read once while frozen."""
    if not _heads:
        return git(place, "status", "--porcelain").splitlines()
    return warm_status(place).result()


def warm_status(place: Path) -> Future[list[str]]:
    if place not in _status:
        _status[place] = pool().submit(lambda: git(place, "status", "--porcelain").splitlines())
    return _status[place]


def warm_repos(repos: Collection[Path]) -> None:
    """Reads, side by side, what a command asks of each repository one at a time: the repository
    it belongs to and, while frozen, its branch heads; and the host's toolchain meanwhile."""
    warm_fingerprint()

    def read(repo: Path) -> None:
        with contextlib.suppress(CampaignError):  # asked again in order, and reported there
            if common_dir(repo) and _heads:
                main_branch(repo)

    list(pool().map(read, dict.fromkeys(repos)))


def ever_on(repo: Path, commit: str, names: list[str]) -> bool:
    """Whether COMMIT is or was on one of these branches: in the history of a tip, or of an earlier
    head their reflogs record (a branch rebased since). One reflog read and one rev-list in all."""
    names = [b for b in names if has_ref(repo, b)]
    if not names:
        return False
    heads = git(repo, "log", "-g", "--format=%H", *(f"refs/heads/{b}" for b in names), check=False).split()
    outside = git(repo, "rev-list", "--count", commit, "--not", *names, *dict.fromkeys(heads), check=False)
    return outside == "0"


def merge_base(repo: Path, a: str, b: str) -> str:
    return str(on_commits(("merge-base", str(repo), a, b), lambda: git(repo, "merge-base", a, b)))


_common: dict[str, str] = {}


def common_dir(p: Path) -> str:
    """The repository a checkout belongs to (its common git dir), or "" outside one."""
    if str(p) not in _common:
        _common[str(p)] = git(p, "rev-parse", "--path-format=absolute", "--git-common-dir", check=False)
    return _common[str(p)]


LOCK = "campaign.lock"  # in a repository's common git directory: one writer of its records and of its main
GATE = "campaign-move.lock"  # beside it: `campaign migrate` alone, or the sends to the campaigns there together
HOLDER = {LOCK: "another campaign is writing to it", GATE: "`campaign migrate` is moving its records"}
NOTICE = 5.0  # seconds a command shares a lock's wait before it says what it waits for


@contextlib.contextmanager
def locked(
    repo: Path, *, shared: bool = False, wait: float | None = None, name: str = LOCK
) -> Generator[None, None, None]:
    """Holds the lock NAME of REPO's repository (SHARED: with the others that share it), raising `Busy`
    after WAIT seconds (None: it waits). LOCK is its one writer's; GATE is the move's (`state.housed`). A
    command takes its records home's LOCK, then the code repository's, then a GATE. The lock held is the
    file at its path: when the repository was made again while this waited, it takes the new one's. The
    file names the process that holds it alone, which a SHARED wait says once, after NOTICE seconds."""
    path = Path(common_dir(repo)) / name
    mode = (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | (fcntl.LOCK_NB if shared or wait is not None else 0)
    began = time.time()
    while True:
        try:
            fh = open(path, "a")  # noqa: SIM115  # closed below, by the `with` that holds its lock
        except FileNotFoundError:
            die(f"{repo} was removed while a command waited for its lock")
        with fh:
            while True:
                try:
                    fcntl.flock(fh, mode)
                    break
                except BlockingIOError:
                    why, waited = HOLDER.get(name, HOLDER[LOCK]), time.time() - began
                    if wait is not None and waited >= wait:  # bounded: two landings into each other never deadlock
                        raise Busy(f"{repo} is busy: {why}; retry") from None
                    if wait is None and waited >= NOTICE:  # said once: from here it waits without asking again
                        print(f"campaign: waiting for {repo}: {why}{holder(path)}", file=sys.stderr)
                        mode &= ~fcntl.LOCK_NB
                    time.sleep(0.2)
            try:
                mine = os.path.samestat(os.fstat(fh.fileno()), os.stat(path))
            except OSError:
                mine = False
            if mine:
                if not shared:  # who holds it alone, for a waiter to say
                    with contextlib.suppress(OSError):
                        os.ftruncate(fh.fileno(), 0)
                        fh.write(str(os.getpid()))
                        fh.flush()
                yield
                return


def holder(lock: Path) -> str:
    """The process the lock file LOCK names as holding it alone, as " (pid N)"; "" when it names none."""
    try:
        return f" (pid {int(lock.read_text())})"
    except (OSError, ValueError):
        return ""


def same_repo(a: Path, b: Path) -> bool:
    """Whether two checkouts (a main checkout, its worktrees) share one repository."""
    return bool(common_dir(a)) and common_dir(a) == common_dir(b)


def changed(repo: Path, a: str, b: str) -> list[str]:
    """Paths that differ between the trees of a and b."""
    return list(
        on_commits(
            ("changed", str(repo), a, b), lambda: [x for x in git(repo, "diff", "--name-only", a, b).splitlines() if x]
        )
    )


def meta_rel(path: str) -> str | None:
    """A campaign file's path inside its campaign's directory; None for code."""
    return "/".join(path.split("/")[2:]) if path.startswith(META + "/") else None


def is_meta(path: str) -> bool:
    return meta_rel(path) is not None


def lead_file(path: str) -> bool:
    rel = meta_rel(path)
    return rel is not None and any(rel == o or (o.endswith("/") and rel.startswith(o)) for o in LEAD_FILES)


_trees: dict[tuple[str, str], str] = {}


def cat_object(repo: Path, name: str) -> tuple[str, bytes]:
    found = read_object(repo, name)
    if found is None:
        die(f"{repo}: no object {name}")
    return found[0], found[2]


def file_at(repo: Path, ref: str, path: str) -> str:
    """A file's text at a commit or branch; "" when it has none."""
    found = read_object(repo, f"{ref}:{path}")
    return found[2].decode(errors="replace") if found and found[1] == "blob" else ""


def names_at(repo: Path, ref: str, folder: str) -> list[str]:
    """The names in a folder at a commit or branch; none when it has no such folder."""
    found = read_object(repo, f"{ref}:{folder}")
    if not found or found[1] != "tree":
        return []
    return [name.decode() for name, _ in tree_entries(found[2], len(found[0]) // 2)]


def tree_entries(data: bytes, width: int) -> list[tuple[bytes, bytes]]:
    """A raw tree's (name, entry bytes) pairs, in git's order."""
    out: list[tuple[bytes, bytes]] = []
    i = 0
    while i < len(data):
        nul = data.index(b"\0", i)
        out.append((data[data.index(b" ", i) + 1 : nul], data[i : nul + 1 + width]))
        i = nul + 1 + width
    return out


def tree_id(entries: list[bytes], width: int) -> bytes:
    """The id git gives a tree of these entries (what `git mktree` writes), without writing it."""
    body = b"".join(entries)
    return hashlib.new("sha1" if width == 20 else "sha256", b"tree %d\0" % len(body) + body).digest()


def code_tree(repo: Path, commit: str) -> str:
    """The commit's tree without .campaign/: what builds and tests see, so evidence survives commits
    that touch only campaign files (a journal, a review). Computed from the raw tree, since status
    asks for every job's."""
    key = (str(repo), commit)
    if key in _trees:
        return _trees[key]
    oid, root = cat_object(repo, f"{commit}^{{tree}}")
    width = len(oid) // 2
    entries = tree_entries(root, width)
    kept = [entry for name, entry in entries if name != META.encode()]
    tree = tree_id(kept, width).hex() if len(kept) != len(entries) else oid
    if SHA.fullmatch(commit):  # a ref may move; a commit's tree never does
        _trees[key] = tree
    return tree


def blobs(repo: Path, commit: str, paths: list[str]) -> dict[str, str]:
    found: dict[str, str] = {}
    if paths:
        for line in git(repo, "ls-tree", "-r", commit, "--", *paths).splitlines():
            meta, path = line.split("\t", 1)
            mode, _, sha = meta.split()
            found[path] = f"{mode}:{sha}"
    return {p: found.get(p, "deleted") for p in paths}


_maps: dict[tuple[str, str], dict[str, str]] = {}


def tree_map(repo: Path, commit: str) -> dict[str, str]:
    """Each file and submodule of COMMIT's code (without .campaign/) to its mode and object, and "**"
    to a digest of every path name."""
    key = (str(repo), commit)
    if key not in _maps:
        lines = git(repo, "ls-tree", "-r", "-z", "--full-tree", commit).split("\0")
        found = {path: " ".join(meta.split()[::2]) for meta, _, path in (x.partition("\t") for x in lines if x)}
        found = {path: v for path, v in found.items() if not is_meta(path)}
        found["**"] = hashlib.sha256("\0".join(sorted(found)).encode()).hexdigest()[:24]
        _maps[key] = found
    return _maps[key]
