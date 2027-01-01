"""The campaign tool's vocabulary and small utilities: constants, errors, processes, files and text."""

from __future__ import annotations

import atexit
import contextlib
import hashlib
import json
import os
import re
import shlex
import socket
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

if TYPE_CHECKING:  # imported when used: concurrent.futures imports logging, a sixth of a command's start
    from concurrent.futures import Future, ThreadPoolExecutor


SKILL = Path(__file__).resolve().parent.parent.parent
ENTRY = SKILL / "scripts" / "campaign.py"  # the command, which imports this package
TEMPLATES = SKILL / "templates"
META = ".campaign"  # .campaign/NAME/ holds a campaign's files in its home repository
EXCLUDE_META = (f":(exclude){META}",)
UNDOING = (
    "undoing",
    "returned",
    "undone",
)  # `campaign migrate --undo`'s steps: the records home is a copy from the first
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
LEAD_FILES = ("state.json", "PLAN.md", "hunt.md", "quests/", "reviews/")  # the lead writes these, never a quest branch
STATUSES = ("planned", "active", "review", "landed", "blocked", "dropped")
FLIGHT = ("active", "review", "blocked")  # in flight: started, neither landed nor dropped
RISKS = ("low", "normal", "high", "critical")
LENSES = ("correctness", "security", "durability", "design", "system")
CODE_LENSES = ("correctness", "security", "durability")  # lenses that review code, not a design
ASSIGNMENTS = ("implementation", "design", "research", "performance", "exploration", "documentation", "maintenance")
ROLES = ("contributor", "reviewer")
LEVELS = ("none", "light", "strict", "exclusive")
DEFAULT_LENSES: dict[str, list[str]] = {
    "low": [],
    "normal": [],
    "high": ["correctness"],
    "critical": ["correctness", "design"],
}
SET_STATUS: dict[str, tuple[str, ...]] = {  # what `campaign set status=` may move a quest to
    "planned": ("blocked", "dropped"),
    "active": ("review", "blocked", "dropped"),
    "review": ("active", "blocked", "dropped"),
    "blocked": ("planned", "active", "review", "dropped"),
    "dropped": ("planned",),
    "landed": (),
}
TERMINAL = ("done", "failed", "timeout", "interrupted", "cancelled", "skipped", "corrupt")
FAILED = ("failed", "timeout", "interrupted")
HEAVY = ("strict", "exclusive")
SHORT_RUN = 10  # minutes: a measurement (strict, exclusive) that does not say --long
LIGHT_RUN = 30  # minutes: a light fuzz or soak, its build included, that does not say --long
LONG_RUN = re.compile(r"fuzz|soak", re.I)  # runs that grow to fill any time they are given
STALE = float(os.environ.get("CAMPAIGN_STALE_SECONDS", "60"))
UNSTARTED_ATTEMPTS = 3  # a runner that dies before the command starts is requeued, up to this many tries
BEAT = float(os.environ.get("CAMPAIGN_HEARTBEAT_SECONDS", "15"))
KILL_GRACE = 20  # seconds a stopped job's processes get between TERM and KILL
HOST = socket.gethostname().split(".")[0]

Json = dict[str, Any]


class CampaignError(Exception):
    pass


class Busy(CampaignError):
    """A lock another command holds past the wait it was asked with (`repo.locked`): retry."""


def die(message: str) -> NoReturn:
    raise CampaignError(message)


def sh(
    args: list[str], cwd: Path | None = None, check: bool = True, env: dict[str, str] | None = None, stdin: str = ""
) -> str:
    p = subprocess.run(args, cwd=cwd, capture_output=True, text=True, errors="replace", env=env, input=stdin or None)
    if check and p.returncode != 0:
        die(f"{shlex.join(args)}: {(p.stderr or p.stdout).strip()}")
    return p.stdout.strip()


def git_env() -> dict[str, str]:
    """The environment of every git call: no optional locks, so a `git status` refreshing the index of
    a contributor's worktree never takes the index.lock its own commit needs."""
    return {**os.environ, "GIT_OPTIONAL_LOCKS": "0"}


def git(repo: Path, *args: str, check: bool = True, stdin: str = "") -> str:
    return sh(["git", "-C", str(repo), *args], check=check, env=git_env(), stdin=stdin)


def git_ok(repo: Path, *args: str) -> bool:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, env=git_env()).returncode == 0


_cat: dict[str, tuple[int, subprocess.Popen[bytes]]] = {}
_cat_lock = threading.Lock()  # pool threads share each reader's pipe


READER = ("cat-file", "--batch")


class ReaderGone(Exception):
    """A `cat-file` reader that exited or answered out of protocol: no answer, never "missing"."""


def read_object(repo: Path, name: str) -> tuple[str, str, bytes] | None:
    """An object's id, type and raw content (`REF:path`, `COMMIT^{tree}`, `COMMIT^`), or None when it
    does not exist, through one `git cat-file --batch` per repository: the one reader of git objects.
    A reader that fails is reaped and started again once; a second failure dies, so no failure is
    ever an answer (nor a fact `on_commits` keeps). Outside a repository nothing exists: None."""
    with _cat_lock:
        for attempt in (1, 2):
            proc = object_reader(repo)
            try:
                return ask_reader(proc, name)
            except ReaderGone:
                reap_reader(repo, proc)
                if proc.returncode == 128 and not git_ok(repo, "rev-parse", "--git-dir"):
                    return None  # not a repository: git's own answer, as rev-parse gives there
                if attempt == 2:
                    die(f"{repo}: git cat-file failed twice (exit {proc.returncode}) reading {name}")
    return None  # unreachable: the loop returns or dies


def object_reader(repo: Path) -> subprocess.Popen[bytes]:
    held = _cat.get(str(repo))
    if not held or held[0] != os.getpid():
        proc = subprocess.Popen(
            ["git", "-C", str(repo), *READER],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=git_env(),
        )
        held = _cat[str(repo)] = (os.getpid(), proc)
    return held[1]


def ask_reader(proc: subprocess.Popen[bytes], name: str) -> tuple[str, str, bytes] | None:
    """One request and its answer; ReaderGone when the reader cannot give one."""
    assert proc.stdin is not None and proc.stdout is not None
    try:
        proc.stdin.write(name.encode() + b"\n")
        proc.stdin.flush()
    except OSError as e:
        raise ReaderGone from e
    line = proc.stdout.readline()
    if line.endswith((b" missing\n", b" ambiguous\n")):
        return None
    header = line.split()
    if len(header) != 3 or not header[2].isdigit():
        raise ReaderGone(line)
    size = int(header[2])
    data = proc.stdout.read(size)
    if len(data) != size or proc.stdout.read(1) != b"\n":
        raise ReaderGone(line)
    return header[0].decode(), header[1].decode(), data


def reap_reader(repo: Path, proc: subprocess.Popen[bytes]) -> None:
    """Ends and waits a failed reader and forgets it, so the next request starts a new one."""
    _cat.pop(str(repo), None)
    with contextlib.suppress(OSError):
        proc.kill()
    close_pipes(proc)


def close_pipes(proc: subprocess.Popen[bytes]) -> None:
    for pipe in (proc.stdin, proc.stdout):
        if pipe:
            with contextlib.suppress(OSError):  # a dead reader's unflushed request
                pipe.close()
    proc.wait()


@atexit.register
def close_readers() -> None:
    """Ends the `git cat-file` processes this process started."""
    for pid, proc in _cat.values():
        if pid == os.getpid():
            close_pipes(proc)
    _cat.clear()


FIXED_REV = re.compile(r"([0-9a-f]{40}|[0-9a-f]{64})(\^\{commit\}|\^\{tree\}|\^[0-9]*|~[0-9]*)*")


def resolve(repo: Path, expr: str) -> str:
    """The id a revision expression rooted at a full commit id names (`C^`, `C~2`, `C^{tree}`), or ""
    when it names nothing: what `git rev-parse --verify` says of those forms (a bare missing id it
    echoes; this gives ""), read through the repository's reader."""
    if not FIXED_REV.fullmatch(expr):
        die(f"{expr}: not an expression on a commit id")
    found = read_object(repo, expr)
    return found[0] if found else ""


def stamp(t: float | None = None) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() if t is None else t))


def atomic_write(path: Path, data: str | bytes) -> None:
    """Replaces PATH with DATA by rename: bytes as they are, a str encoded as write_text does. A failed
    write leaves no temporary file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        if isinstance(data, bytes):
            tmp.write_bytes(data)
        else:
            tmp.write_text(data)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def write_json(path: Path, data: Json) -> None:
    atomic_write(path, json.dumps(data, indent=2, sort_keys=True) + "\n")


def read_json(path: Path) -> Json | None:
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        return None
    except json.JSONDecodeError as e:
        die(f"{path}: corrupt JSON ({e})")
    if not isinstance(data, dict):
        die(f"{path}: expected a JSON object")
    return data


_parsed: dict[tuple[Path, Callable[..., Any]], tuple[tuple[int, int, int], Any]] = {}


def shared(path: Path, parse: Callable[[Path], Any]) -> Any:
    """parse(PATH), once per process while the file keeps its inode, mtime and size; None when it
    does not exist. Every caller gets the same object, so none may change it."""
    try:
        st = path.stat()
    except FileNotFoundError:
        return None
    ident = (st.st_ino, st.st_mtime_ns, st.st_size)
    hit = _parsed.get((path, parse))
    if hit is None or hit[0] != ident:
        hit = _parsed[(path, parse)] = (ident, parse(path))
    return hit[1]


def read_json_shared(path: Path) -> Json | None:
    """read_json, parsed once per process while the file is the same (shared)."""
    data: Json | None = shared(path, read_json)
    return data


def registry() -> Path:
    """The machine's campaigns: one file per name holding its home, beside the job queue."""
    return jobs_dir().parent / "campaigns"


def registered() -> dict[str, Path]:
    """Each campaign the registry names -> its directory in the home its last write named: the one reader."""
    out: dict[str, Path] = {}
    for entry in sorted(registry().glob("*")) if registry().is_dir() else []:
        with contextlib.suppress(OSError):
            out[entry.name] = Path(entry.read_text().strip()) / META / entry.name
    return out


def campaign_dir(ident: str) -> Path:
    """The directory of the campaign that jobs, tags and waits name IDENT: IDENT itself, or for a
    campaign whose records moved (its state.json keeps IDENT as `ident`), where the registry has it."""
    where = Path(ident)
    if (where / "state.json").exists():
        return where
    for there in registered().values():
        with contextlib.suppress(OSError, CampaignError):
            if (read_json_shared(there / "state.json") or {}).get("ident") == ident:
                return there
    return where


def csv(value: str | None) -> list[str]:
    return [x.strip() for x in (value or "").split(",") if x.strip()]


def alive(pid: int) -> bool:
    """Whether PID runs; a zombie (dead, not yet reaped by its parent) does not."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    stat = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(stat) and not stat.startswith("Z")  # "": reaped since the kill


def template(name: str, **fields: str) -> str:
    text = (TEMPLATES / name).read_text()
    for k, v in fields.items():
        text = text.replace("{" + k + "}", v)
    return text


def boot_id() -> str:
    linux = Path("/proc/sys/kernel/random/boot_id")
    if linux.exists():
        return linux.read_text().strip()
    # macOS: kern.boottime drifts with clock adjustments (seconds and microseconds); the session UUID does not
    return sh(["sysctl", "-n", "kern.bootsessionuuid"], check=False) or sh(
        ["sysctl", "-n", "kern.boottime"], check=False
    )


BOOTTIME = re.compile(r"\{ sec = (\d+),")


def same_boot(recorded: str | None) -> bool:
    """Whether a job's recorded boot is this boot; a macOS kern.boottime record matches within a minute."""
    now = boot_id()
    if recorded == now:
        return True
    old = BOOTTIME.match(recorded or "")
    if not old or not now:
        return False
    current = BOOTTIME.match(sh(["sysctl", "-n", "kern.boottime"], check=False))
    return bool(current) and abs(int(old.group(1)) - int(current.group(1))) < 60


FINGERPRINT_CMD = (
    "uname -srm; for t in cc c++ python3 cmake rustc; do command -v $t >/dev/null && $t --version 2>&1 | head -1; done; "
    "command -v go >/dev/null && go version; "
)
_fingerprint: list[Future[str]] = []


def fingerprint() -> str:
    """The host's toolchain, so a cached result is reused only on the toolchain that produced it."""
    warm_fingerprint()
    return _fingerprint[0].result()


def warm_fingerprint() -> None:
    """Starts reading the host's toolchain (a quarter second of compilers' --version) once per process."""
    if not _fingerprint:
        _fingerprint.append(pool().submit(toolchain))


def toolchain() -> str:
    out = sh(["bash", "-c", FINGERPRINT_CMD + os.environ.get("CAMPAIGN_FINGERPRINT", "")], check=False)
    return hashlib.sha256(out.encode()).hexdigest()[:16]


_pool: list[ThreadPoolExecutor] = []


def pool() -> ThreadPoolExecutor:
    """This process's threads for waiting on other processes (git, gh) side by side: enough for a
    campaign's repositories and GitHub questions at once, since they mostly wait."""
    if not _pool:
        from concurrent.futures import ThreadPoolExecutor  # noqa: PLC0415

        _pool.append(ThreadPoolExecutor(max_workers=32))
    return _pool[0]


def stamp_time(at: str) -> float:
    """The epoch time of a stamp()."""
    return time.mktime(time.strptime(at, "%Y-%m-%dT%H:%M:%S"))


CI_CHECK = "ci:"  # a check whose command is ci:JOB is met by that GitHub CI job, not by a local one
CI_CITE = re.compile(r"`ci:([^`]+)`")  # an Evidence row citing a CI job: `ci:ThreadSanitizer`


def plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def table_cells(row: str) -> list[str]:
    """A Markdown table row's cells; `\\|` is a pipe inside a cell, as GitHub writes it."""
    text = row.strip()
    text = text[1:] if text.startswith("|") else text
    text = text[:-1] if text.endswith("|") and not text.endswith("\\|") else text
    return [x.strip().replace("\\|", "|") for x in re.split(r"(?<!\\)\|", text)]


def section(text: str, title: str) -> str:
    m = re.search(rf"^## {title}\s*$(.*?)(?=^## |\Z)", text, re.M | re.S)
    return m.group(1) if m else ""


def span(seconds: float) -> str:
    m = round(seconds / 60)
    return f"{m // 60}h{m % 60:02d}m" if m >= 60 else f"{m}m"


def jobs_dir() -> Path:
    d = Path(os.environ.get("CAMPAIGN_JOBS") or Path.home() / ".scratch" / "campaign" / "jobs")
    if d not in _made:
        d.mkdir(parents=True, exist_ok=True)
        _made.add(d)
    return d


_made: set[Path] = set()  # job stores this process made sure exist


def mtime(path: Path) -> float | None:
    """A file's modification time, or None when it is gone (its owner may remove it at any moment)."""
    try:
        return path.stat().st_mtime
    except FileNotFoundError:
        return None


def size_text(n: int) -> str:
    return f"{n / 2**30:.1f} GiB" if n >= 2**30 else f"{n / 2**20:.0f} MiB"
