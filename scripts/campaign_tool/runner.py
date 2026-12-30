"""Running jobs: the worker's and jobs' processes, checkouts and build-slot locks, one job's run under
quiet, its result, and runners that died."""

from __future__ import annotations

import argparse
import contextlib
import ctypes
import fcntl
import hashlib
import json
import math
import os
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from pathlib import Path
from typing import TextIO

from .core import (
    BEAT,
    ENTRY,
    HEAVY,
    HOST,
    KILL_GRACE,
    LIGHT_RUN,
    SKILL,
    STALE,
    TERMINAL,
    UNSTARTED_ATTEMPTS,
    CampaignError,
    Json,
    alive,
    atomic_write,
    boot_id,
    die,
    git,
    git_env,
    git_ok,
    jobs_dir,
    mtime,
    read_json_shared,
    same_boot,
    sh,
    stamp,
    write_json,
)
from .jobs import (
    AGAIN,
    ALL,
    CLAIM,
    DIRTY,
    FAILS_WITHOUT,
    GONE,
    MAKE,
    NINJA,
    SUBMIT,
    Dirs,
    Line,
    Verdict,
    all_jobs,
    at_code,
    attempt_dir,
    awaited,
    build_dir,
    build_tool,
    campaign_env,
    causes,
    claim,
    fails_without_miss,
    fails_without_shown,
    finish,
    guards,
    holds,
    job_of,
    load_job,
    refused,
    runs_on,
    shell_dirs,
    shown,
    slot_code,
    slot_dirs,
    slot_of,
    stamp_file,
    stamp_lines,
    touches,
    write_stamp,
)
from .mirrors import mirror_env, mirror_pins
from .repo import _listed, rev
from .reuse import STRACE_ARGS, record_reads, save_reads, tracer

# the FetchContent cache entries that detach a dependency from its pin when set: its source taken from a
# path, an installed package instead (TRY_FIND_), no update (FULLY_), or before CMake 3.27 none on a pin
# change (UPDATES_)
DETACHED = re.compile(
    rb"FETCHCONTENT_(SOURCE_DIR_[^\s:=]+|TRY_FIND_PACKAGE_MODE|FULLY_DISCONNECTED|UPDATES_DISCONNECTED(_[^\s:=]+)?)"
)
FALSE = {"", "0", "OFF", "NO", "FALSE", "N", "IGNORE", "NOTFOUND"}  # CMake's false constants
TREE_DEPTH = 3  # slot/ref-x/.deps/y-subbuild: how far down a slot's build trees are looked for
# seconds a runner beats through its prepare from the slot's lock on; past it reap reads it as hung
SETUP_LIMIT = float(os.environ.get("CAMPAIGN_SETUP_SECONDS", str(30 * 60)))


def drop_slot(slot: Path) -> bool:
    """Removes a build slot, a worktree of the repository it checks out, unless a runner holds it."""
    if not slot.is_dir():
        return True
    fh = slot_lock_try(slot)
    if fh is None:
        return False
    with fh:
        common = git(slot, "rev-parse", "--path-format=absolute", "--git-common-dir", check=False)
        worktree_remove(str(Path(common).parent) if common else str(slot), slot)
        stamp_file(slot.name).unlink(missing_ok=True)
        digests_file(slot.name).unlink(missing_ok=True)
        slot.with_name(slot.name + ".lock").unlink(missing_ok=True)  # a waiter that opened it retries
    return True


def drop_quest_slot(spec: Json) -> None:
    """After a job in its quest's build slot ends: removes the slot once that quest has landed or was
    dropped and no pending job names it (landing kept it for them)."""
    name, campaign, quest = slot_of(spec), str(spec.get("campaign") or ""), str(spec.get("quest") or "")
    state = read_json_shared(Path(campaign) / "state.json") if campaign and quest and name else None
    if state is None:
        return
    q = state.get("quests", {}).get(quest, {})
    if q.get("status") not in ("landed", "dropped") or name.partition("@")[0] != f"{state['campaign']}-{quest}":
        return
    if any(slot_of(j["spec"]) == name and j["state"].get("state") not in TERMINAL for j in all_jobs()):
        return
    drop_slot(jobs_dir() / "slots" / name)


LIGHT_BUILD_JOBS = int(os.environ.get("CAMPAIGN_LIGHT_BUILD_JOBS") or 4)  # per light job; several run at once


WORKER_COMMAND = re.compile(r"\bcampaign(?:\.py)? worker$")  # `ps -o command=` of a worker, any install


def worker_state() -> Json:
    """The worker's home as starters read it: its pid, its heartbeat's age (None when gone), and why it
    is not alive ("" when it is): its pid must run a worker (not dead, not reused) and its heartbeat
    be fresher than STALE."""
    home = jobs_dir() / ".worker"
    beat = mtime(home / "heartbeat")
    try:
        pid = int((home / "pid").read_text())
    except (OSError, ValueError):
        pid = 0
    age = None if beat is None else max(0.0, time.time() - beat)
    if not pid:
        why = "no worker home" if beat is None else "its home names no pid"
    elif not signalable(pid):
        why = f"pid {pid} is dead"
    elif age is None:
        why = "no heartbeat"
    elif age >= STALE:
        why = f"heartbeat {age:.0f}s old"
    else:
        why = not_worker(pid)
    return {"pid": pid, "age": age, "why": why}


def signalable(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass  # another user's: alive, and no worker (not_worker says so)
    return True


def not_worker(pid: int) -> str:
    """Why live PID is no worker: a zombie, or a reused pid; "" when it is one or ps cannot tell, where
    the heartbeat alone decides: no process slot for ps on a full host, or arguments it cannot read
    (a process mid-exec, or any under memory pressure on macOS, shown as "(Python)")."""
    p = subprocess.run(["ps", "-ww", "-o", "stat=,command=", "-p", str(pid)], capture_output=True, text=True)
    stat, _, command = p.stdout.strip().partition(" ")
    command = command.strip()
    if p.returncode != 0 or not stat:
        return ""
    if stat.startswith("Z"):
        return f"pid {pid} is dead"
    if command.startswith("(") and command.endswith(")"):
        return ""
    return "" if WORKER_COMMAND.search(command) else f"pid {pid} is not a worker (reused)"


def worker_alive() -> bool:
    return not worker_state()["why"]


def worker_log(line: str) -> None:
    """Appends LINE, stamped, to worker.log: why a worker started, declined or stopped."""
    with contextlib.suppress(OSError), open(jobs_dir() / "worker.log", "a") as fh:
        fh.write(f"{stamp()} {line}\n")


def unmarked_env() -> dict[str, str]:
    """This environment without the marks (`job_mark`) of jobs in the store it serves: a worker or
    runner a job starts for its own store serves every job there, never that job alone. A mark of
    another store's job stays: a suite's private store dies with the job that runs the suite."""
    store = store_key()
    return {k: v for k, v in os.environ.items() if not (k.startswith(MARK_PREFIX) and os.path.realpath(v) == store)}


def store_key() -> str:
    """The job store a mark names: its real path, so a symlinked spelling of it (/tmp, /private/tmp) is one store."""
    return os.path.realpath(jobs_dir())


def spawn(args: list[str], log: Path) -> subprocess.Popen[bytes]:
    with open(log, "ab") as fh:
        return subprocess.Popen(
            [sys.executable, str(ENTRY), *args],
            stdin=subprocess.DEVNULL,
            stdout=fh,
            stderr=fh,
            start_new_session=True,
            close_fds=True,
            cwd=jobs_dir(),  # never the caller's directory: a removed worktree would break every runner
            env=unmarked_env(),
        )


def detach(args: list[str], log: Path) -> None:
    """Starts the campaign command ARGS orphaned at once: an agent harness that kills a stopped call's
    process tree by parent pid (past any session) never reaches it."""
    with open(log, "ab") as fh:
        subprocess.run(
            ["/bin/sh", "-c", '"$@" &', "sh", sys.executable, str(ENTRY), *args],
            stdin=subprocess.DEVNULL,
            stdout=fh,
            stderr=fh,
            start_new_session=True,
            close_fds=True,
            cwd=jobs_dir(),
            env=unmarked_env(),
            check=False,
        )


def ensure_worker() -> None:
    state = worker_state()
    if state["why"] and any(j["state"].get("state") == "queued" for j in all_jobs()):
        worker_log(f"pid {os.getpid()} starts a worker: jobs are queued and {state['why']}")
        detach(["worker"], jobs_dir() / "worker.log")


def session_pids(sid: int) -> list[int]:
    pids: list[int] = []
    for token in sh(["ps", "-A", "-o", "pid="], check=False).split():
        pid = int(token)
        if pid == os.getpid():
            continue
        with contextlib.suppress(ProcessLookupError, PermissionError):
            if os.getsid(pid) == sid:
                pids.append(pid)
    return pids


def runs(pid: int, what: str) -> bool:
    """Whether process PID is alive and its command line names WHAT (a job runner names its directory):
    a pid alone may have been reused by an unrelated process."""
    if not alive(pid):
        return False
    return what in sh(["ps", "-o", "command=", "-p", str(pid)], check=False)


MARK_PREFIX = "CAMPAIGN_JOB_"


def job_mark(jid: str) -> str:
    """The environment variable every process of job JID inherits, set to its store (`jobs_dir`): one
    that left the job's session (setsid, a daemon reparented to init) still carries it, so the job's
    end finds it (`marked`)."""
    return MARK_PREFIX + re.sub(r"\W", "_", jid)


def marked(mark: str) -> list[int]:
    """This user's live processes whose environment sets MARK (`job_mark`), this one aside: Linux's
    /proc/PID/environ, macOS's KERN_PROCARGS2 (`darwin_environ`), else `ps`'s environment column."""
    me, uid, key = os.getpid(), os.getuid(), mark.encode() + b"="
    found: list[int] = []
    if Path("/proc/self/environ").exists():
        for path in Path("/proc").glob("[0-9]*/environ"):
            with contextlib.suppress(OSError, ValueError):
                if path.parent.stat().st_uid == uid and int(path.parent.name) != me:
                    data = path.read_bytes()
                    if data.startswith(key) or b"\0" + key in data:
                        found.append(int(path.parent.name))
        return found
    if sys.platform == "darwin":
        for pid, data in darwin_environ(uid):
            if pid != me and (data.startswith(key) or b"\0" + key in data):
                found.append(pid)
        return found
    word = re.compile(rf"(?:^|\s){re.escape(mark)}=")
    for line in sh(["ps", "-U", str(uid), "-ww", "-e", "-o", "pid=,command="], check=False).splitlines():
        pid, _, rest = line.strip().partition(" ")
        if pid.isdigit() and int(pid) != me and word.search(rest):
            found.append(int(pid))
    return found


def darwin_environ(uid: int) -> Iterator[tuple[int, bytes]]:
    """Each process of UID with its environment block (NUL-separated), read in-process: libproc lists
    the pids, sysctl KERN_PROCARGS2 copies each one's arguments and environment. About 40 ms for 550
    processes, where `ps -E` takes a second and prints 5 MB."""
    libc = ctypes.CDLL(None)  # libSystem: sysctl and libproc's proc_listpids
    count = libc.proc_listpids(4, uid, None, 0)  # PROC_UID_ONLY: its byte count
    pids = (ctypes.c_int * (count // 4 + 64))()
    listed = libc.proc_listpids(4, uid, pids, ctypes.sizeof(pids)) // 4
    argmax, size = ctypes.c_int(), ctypes.c_size_t(ctypes.sizeof(ctypes.c_int))
    libc.sysctl((ctypes.c_int * 2)(1, 8), 2, ctypes.byref(argmax), ctypes.byref(size), None, 0)  # KERN_ARGMAX
    buf = ctypes.create_string_buffer(argmax.value)
    for pid in pids[:listed]:
        size.value = argmax.value
        if not pid or libc.sysctl((ctypes.c_int * 3)(1, 49, pid), 3, buf, ctypes.byref(size), None, 0):
            continue  # gone, or not readable
        raw = ctypes.string_at(buf, size.value)  # argc, the exec path, NUL padding, argv, then the environment
        with contextlib.suppress(ValueError, IndexError):
            at = raw.index(b"\0", 4)
            while raw[at] == 0:
                at += 1
            for _ in range(int.from_bytes(raw[:4], sys.byteorder)):
                at = raw.index(b"\0", at) + 1
            yield pid, raw[at:]


def sweep(sid: int, beat: Path | None = None, mark: str = "") -> None:
    """Kills every process left in a job's session, and with MARK every process that carries it:
    helpers never outlive their job, those that left its session included. It scans again only after
    a signal, once what it signalled is gone or its grace has passed."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        if beat:
            beat.touch()
        pids = (session_pids(sid) if sid else []) + (marked(mark) if mark else [])
        if not pids:
            return
        for pid in pids:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(pid, sig)
        end = time.time() + (2 if sig == signal.SIGTERM else 0.2)
        while time.time() < end and any(signalable(pid) for pid in pids):
            time.sleep(0.1)


def idle_tracer(ended: Path) -> int:
    """The tracer of a traced command that ended (ENDED names its shell, its tracer and its exit) when
    it still runs, following what the command left; 0 while the command runs or once the tracer ends."""
    with contextlib.suppress(OSError, ValueError):
        shell, pid, _ = (int(x) for x in ended.read_text().split())
        if sh(["ps", "-o", "ppid=", "-p", str(shell)], check=False) != str(pid) and os.getsid(pid) == os.getsid(0):
            return pid
    return 0


def kill_group(child: subprocess.Popen[bytes], beat: Path) -> None:
    """TERMs a job's process group, then KILLs it if it outlives KILL_GRACE. The leader is reaped as
    it goes: on Linux a zombie leader keeps its group signalable."""
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(child.pid, signal.SIGTERM)
    for _ in range(KILL_GRACE * 5):
        child.poll()
        beat.touch()
        try:
            os.killpg(child.pid, 0)
        except (ProcessLookupError, PermissionError):
            return
        time.sleep(0.2)
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(child.pid, signal.SIGKILL)


def worktree_add(repo: Path, path: Path, commit: str, beat: Path | None = None) -> None:
    """Checks out COMMIT at PATH, the runner's own: `-f -f` replaces a registration a killed add left
    there, locked or not."""
    for attempt in range(10):
        if beat:
            beat.touch()
        p = subprocess.run(
            ["git", "-C", str(repo), "worktree", "add", "-q", "-f", "-f", "--detach", str(path), commit],
            capture_output=True,
            text=True,
        )
        if p.returncode == 0:
            return
        if "lock" not in p.stderr or attempt == 9:
            die(f"git worktree add {path}: {p.stderr.strip()}")
        time.sleep(0.2 + secrets.randbelow(800) / 1000)


def worktree_remove(repo: str, path: Path) -> None:
    """Removes the runner's own checkout at PATH and its registration, locked by a killed add or not."""
    if path.exists():
        subprocess.run(["git", "-C", repo, "worktree", "remove", "-f", "-f", str(path)], capture_output=True)
        clear_tree(path)
        subprocess.run(["git", "-C", repo, "worktree", "prune"], capture_output=True)


def clear_tree(path: Path) -> str:
    """Removes directory PATH whole, "" once it is gone, else why not. What a test fixture locks is
    cleared first: an ACL denying deletion (macOS `chmod -N`, Linux `setfacl -b`), a user-immutable
    flag, a directory without the owner's write or search permission."""
    with contextlib.suppress(OSError):
        shutil.rmtree(path)
    if not os.path.lexists(path):
        return ""
    if sys.platform == "darwin" or "bsd" in sys.platform:
        subprocess.run(["chmod", "-R", "-N", str(path)], capture_output=True, check=False)
        subprocess.run(["chflags", "-R", "nouchg", str(path)], capture_output=True, check=False)
    elif shutil.which("setfacl"):
        subprocess.run(["setfacl", "-R", "-b", str(path)], capture_output=True, check=False)
    todo = [str(path)]
    while todo:  # each directory opened before it is listed
        top = todo.pop()
        with contextlib.suppress(OSError):
            os.chmod(top, stat.S_IMODE(os.lstat(top).st_mode) | stat.S_IRWXU)
        with contextlib.suppress(OSError), os.scandir(top) as it:
            todo += [e.path for e in it if e.is_dir(follow_symlinks=False)]
    try:
        shutil.rmtree(path)
    except OSError as e:
        return str(e)
    return ""


_slot_locks: dict[str, TextIO] = {}  # this runner's slot lock: the kernel drops it when the runner dies


def slot_lock_try(slot: Path) -> TextIO | None:
    """SLOT's lock file, open and locked, or None while another process holds it. A lock file that was
    unlinked after this opened it is retried: the lock is the file at the path now."""
    lock = slot.with_name(slot.name + ".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    while True:
        if lock.is_dir():  # an older runner's lock: wait while the runner its pid names lives
            with contextlib.suppress(FileNotFoundError, NotADirectoryError, ValueError):
                if not runs(int((lock / "pid").read_text()), " _run "):
                    shutil.rmtree(lock, ignore_errors=True)
            if lock.is_dir():
                return None
        try:
            fh = open(lock, "a")  # noqa: SIM115 - held past this function: it is the lock
        except IsADirectoryError:
            continue
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            fh.close()
            return None
        with contextlib.suppress(FileNotFoundError):
            if os.stat(lock).st_ino == os.fstat(fh.fileno()).st_ino:
                return fh
        fh.close()


def slot_idle(slot: Path) -> bool:
    """Whether no job holds SLOT's lock; it breaks no older runner's lock, so a dry run changes nothing."""
    lock = slot.with_name(slot.name + ".lock")
    if not lock.exists():
        return True
    if lock.is_dir():
        with contextlib.suppress(FileNotFoundError, NotADirectoryError, ValueError):
            return not runs(int((lock / "pid").read_text()), " _run ")
        if lock.is_dir():
            return False  # a runner is writing its pid
    fh = slot_lock_try(slot)
    if fh is not None:
        fh.close()
    return fh is not None


def slot_lock(slot: Path, beat: Path, cancel: Path | None = None, limit: float = math.inf) -> str:
    """Holds SLOT's lock until this runner releases it or dies: one job builds in a slot at a time. Waits
    touching BEAT, until CANCEL exists or LIMIT: "" once held, else "cancelled" or "timeout", holding
    nothing."""
    while (fh := slot_lock_try(slot)) is None:
        if cancel is not None and cancel.exists():
            return "cancelled"
        if time.time() > limit:
            return "timeout"
        beat.touch()
        time.sleep(0.5)
    _slot_locks[slot.name] = fh
    return ""


def held_slots(jobs: Iterable[Json]) -> set[str]:
    """The build slots JOBS hold: a running job holds its slot from its claim to its end, a built drain
    while it waits for its hold."""
    return {slot_of(j["spec"]) for j in jobs if j["state"].get("state") == "running"} - {""}


def slot_claim(job: Json) -> bool:
    """Claims queued JOB unless a running job holds its build slot (`held_slots`): the one way the worker
    and `--sync` start a job. The check and the claim are one step under the store's claims lock."""
    slot = slot_of(job["spec"])
    if not slot:
        return claim(job)
    with open(jobs_dir() / ".slot-claims.lock", "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        if slot in held_slots(j for j in all_jobs() if j["id"] != job["id"]):
            return False
        return claim(job)


@contextlib.contextmanager
def beating(beat: Path, limit: float | None = None) -> Iterator[None]:
    """Touches BEAT every BEAT seconds while the block runs, for at most LIMIT: a slow step (a fresh
    `git worktree add` on a loaded host) is the runner at work, never a dead runner for reap to kill
    mid-add, which leaves the checkout naming a registration git's cleanup already deleted."""
    done = threading.Event()

    def run() -> None:
        end = time.time() + (SETUP_LIMIT if limit is None else limit)
        while not done.wait(BEAT) and time.time() < end:
            with contextlib.suppress(OSError):
                beat.touch()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        yield
    finally:
        done.set()
        thread.join()


def unregistered(tree: Path) -> str:
    """Why checkout TREE is not a work tree git knows, or "" when it is: its `.git` names an admin dir
    whose `gitdir` names that `.git` back. A killed `git worktree add` deletes the admin dir before
    the tree, and the admin dir's name may since belong to another tree."""
    dotgit = tree / ".git"
    if dotgit.is_dir():
        return ""
    try:
        admin = Path(dotgit.read_text().strip().removeprefix("gitdir:").strip())
    except OSError:
        return "it has no .git"
    admin = admin if admin.is_absolute() else tree / admin
    try:
        back = Path((admin / "gitdir").read_text().strip())
    except OSError:
        return f"its .git names {admin}, which {'has no gitdir' if admin.is_dir() else 'is gone'}"
    back = back if back.is_absolute() else admin / back
    if back.resolve() != dotgit.resolve():
        return f"its .git names {admin}, the work tree at {back.parent}"
    return ""


def reset(tree: Path, commit: str) -> str:
    """Checks out COMMIT in TREE: "" once TREE is clean there, else why not."""
    p = subprocess.run(
        ["git", "-C", str(tree), "checkout", "-q", "--detach", "--force", commit], capture_output=True, text=True
    )
    if p.returncode:
        return f"its reset to {commit[:12]} failed: {p.stderr.strip()}"
    if rev(tree, "HEAD") != commit or git(tree, "status", "--porcelain", "--untracked-files=no"):
        return f"it is not clean at {commit[:12]}"
    return ""


def prepare(spec: Json, d: Path, say: Callable[[str], None]) -> Path:
    """The job's checkout root at its exact commits (without a commit, its --cwd); the agent's own
    worktree is never used. A slot that is not a work tree git knows, or whose reset fails, is made
    again (SAY names why), its stamp with it. The runner holds the slot's lock (`slot_lock`) and beats
    through it."""
    beat = d / "heartbeat"
    slot = jobs_dir() / "slots" / spec["slot"] if spec.get("commit") and spec.get("slot") else None
    with beating(beat):
        if not spec.get("commit"):
            checkout_refs(spec, d)
            return Path(spec["cwd"])
        repo = Path(spec["repo"])
        if slot:
            why = unregistered(slot) or reset(slot, spec["commit"])
            if why:
                if slot.exists():
                    say(f"campaign: slot {slot.name} made again: {why}")
                stamp_file(slot.name).unlink(missing_ok=True)  # a slot made again holds no job's outputs
                digests_file(slot.name).unlink(missing_ok=True)
                if gone := clear_tree(slot):
                    die(f"slot {slot} made again: removing it failed: {gone}")
                worktree_add(repo, slot, spec["commit"], beat)
                if why := reset(slot, spec["commit"]):
                    die(f"slot {slot} made again: {why}")
            root = slot
        else:
            root = d / "src"
            worktree_remove(str(repo), root)
            worktree_add(repo, root, spec["commit"], beat)
        checkout_refs(spec, d)
        return root


def restamp(spec: Json, jid: str, log: Path) -> str:
    """Logs the stamp a slot job finds at its start and adds its own line, ALL until its end (`observe`),
    under the slot's lock; a job that must not run on the slot as stamped (`refusal`; its own earlier
    lines aside) leaves the stamp and gets the cause. One whose own build is a script is checked after
    it (`produced`)."""
    slot = spec["slot"]
    lines = stamp_lines(slot)
    dirs = slot_dirs(spec)
    found = [] if deferred(spec) else refusal(spec, [x for x in lines if x.job != jid])
    why = causes(spec, found)
    with open(log, "a") as note:
        last = (
            f"stamped at {shown(lines[-1].job, lines[-1].code)} by {lines[-1].job} ({len(lines)} kept)"
            if lines
            else "not stamped"
        )
        print(f"campaign: slot {slot} {last}", file=note)
        if why:
            print(f"campaign: {refused(spec, found, CLAIM, jid)}", file=note)
    if not why:  # a runner that dies leaves it ALL
        write_stamp(slot, jid, slot_code(spec), awaited(slot, all_jobs()))
        _watched[slot] = (_watched[slot][0], dirs)
    return why


def seen(spec: Json) -> dict[str, str] | None:
    """The fingerprints of the build directories in job SPEC's slot now; None when they cannot be read."""
    try:
        return fingerprints(jobs_dir() / "slots" / spec["slot"])[0]
    except OSError:
        return None


DRY_RUN = 60  # seconds a build tool's dry run may take


def complete(spec: Json, d: str) -> bool:
    """Whether build directory D of job SPEC's slot is complete now: its build tool reports nothing left
    to do, `ninja -C D -n` printing "no work to do" or `make -q -C D` exiting 0, on the slot's sources
    as they are. A directory with neither a build.ninja nor a Makefile is never complete."""
    root, tool = jobs_dir() / "slots" / spec["slot"], build_tool(spec["slot"], d)
    if not tool:
        return False
    argv = ["ninja", "-C", str(root / d), "-n"] if tool == NINJA else ["make", "-q", "-C", str(root / d)]
    env = {**os.environ, "PATH": str(spec.get("path") or os.environ.get("PATH", ""))}
    try:
        p = subprocess.run(argv, cwd=root, env=env, capture_output=True, text=True, timeout=DRY_RUN, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return p.returncode == 0 and (argv[0] == "make" or "ninja: no work to do." in p.stdout)


def tree_code(spec: Json, jid: str) -> str:
    """The code job JID's slot holds now: SPEC's (`slot_code`) while its checkouts are as committed, else
    that and a digest of their uncommitted changes to tracked files (DIRTY): a patched tree, which is no
    job's code."""
    slot = jobs_dir() / "slots" / spec["slot"]
    h, dirty = hashlib.sha256(), False
    for tree in (slot, *(ref_path(spec, jobs_dir() / jid, name) for name in sorted(spec.get("refs", {})))):
        p = subprocess.run(
            ["git", "-C", str(tree), "diff", "--no-ext-diff", "HEAD"], capture_output=True, env=git_env(), check=False
        )
        dirty = dirty or bool(p.stdout)
        h.update(p.stdout)
    return slot_code(spec) + (f"{DIRTY}{h.hexdigest()[:12]}" if dirty else "")


def produced(spec: Json, jid: str, before: Mapping[str, str] | None, log: Path) -> str:
    """After the --build of job JID passed, one whose check waited for it (`deferred`), under its slot's
    lock: each build directory the step changed since BEFORE (None: not seen) and left complete
    (`complete`) is the job's own build; then the job's check (`refusal`), on the stamp with what the
    step wrote as its line: the cause when it must not run."""
    slot = spec["slot"]
    now = seen(spec)
    wrote = changed(before, now) if before is not None and now is not None else frozenset()
    made = frozenset(d for d in wrote if complete(spec, d))
    start, dirs = _watched.get(slot, ({}, None))
    if dirs is not None:
        _watched[slot] = (start, Dirs(dirs.writes | made, dirs.reads - made, dirs.builds | made, dirs.creates))
    mine = Line(jid, slot_code(spec), wrote, frozenset(), made)
    lines = [*(x for x in stamp_lines(slot) if x.job != jid), mine]
    found = refusal(spec, lines, made | (dirs.builds if dirs else frozenset()))  # those it created too
    why = causes(spec, found)
    if why:
        with open(log, "a") as note:
            print(f"campaign: {refused(spec, found, CLAIM, jid)}", file=note)
    return why


OUTSIDE = "none"  # the code of a stamp line for writes no job's line holds: every reader's other code
# the slot outside its build directories, which the walk does not see: a job predicted to write ALL may have
# written there, so its line moves the chains naming no directory (they read ALL), and no other
REST = "."
# the kinds whose stat shows every write: a file's moves with it; a FIFO or socket stores no bytes
READ = frozenset({stat.S_IFREG, stat.S_IFIFO, stat.S_IFSOCK})
CTEST_LOGS = "Testing"  # ctest's own logs at a build directory's top: no output a reader runs, so no write
# a slot's (fingerprints at its last job's end, the running job's predicted directories) while its runner holds it
_watched: dict[str, tuple[dict[str, str], Dirs | None]] = {}


def digests_file(slot: str) -> Path:
    """Build slot SLOT's fingerprints at its last job's end (`observe`), beside its stamp."""
    return jobs_dir() / "slots" / f"{slot}.digests"


def fingerprints(root: Path) -> tuple[dict[str, str], frozenset[str]]:
    """Each build directory at ROOT's top (`jobs.build_dir`) and a digest of every entry under it but its
    top's CTEST_LOGS: its path, size, mtime, ctime and inode (ctime catches `cp -p` and `touch -r`, which
    keep mtime). Also those the walk did not read whole, blind: a symlink at the top, and a directory
    where an entry stayed owed (not listed, not statted, a link resolving outside it, a kind not in READ)."""
    try:
        tops = [x for x in os.scandir(root) if build_dir(x.name) and (x.is_symlink() or x.is_dir())]
    except FileNotFoundError:  # no slot yet: no build directory
        return {}, frozenset()
    found: dict[str, str] = {}
    seen: set[str] = set()
    for name in sorted(x.name for x in tops if not x.is_symlink()):
        top_dir = str(root / name)
        inside = os.path.join(os.path.realpath(top_dir), "")
        logs = os.path.join(inside, CTEST_LOGS, "")  # out of the digest: a link into it is not read
        h, todo, owed = hashlib.blake2b(digest_size=16), [top_dir], 1  # owed: entries met, not yet proven read
        while todo:
            top = todo.pop()
            try:
                entries = sorted(os.scandir(top), key=lambda x: x.name)
            except OSError as e:  # not listed: a change when the error is new, and still owed
                h.update(f"{top}\0{e.errno}\n".encode(errors="surrogateescape"))
                continue
            owed += len(entries) - 1  # the directory is read; its entries are met
            for x in entries:
                if top == top_dir and x.name == CTEST_LOGS:
                    owed -= 1
                    continue
                try:
                    s = x.stat(follow_symlinks=False)
                except OSError:
                    continue  # not read: still owed
                line = f"{x.path}\0{s.st_size}\0{s.st_mtime_ns}\0{s.st_ctime_ns}\0{s.st_ino}\n"
                h.update(line.encode(errors="surrogateescape"))
                kind = stat.S_IFMT(s.st_mode)
                if kind == stat.S_IFDIR:
                    todo.append(x.path)  # owed until it lists
                elif kind in READ or (
                    kind == stat.S_IFLNK
                    and (to := os.path.join(os.path.realpath(x.path), "")).startswith(inside)
                    and not to.startswith(logs)
                ):
                    owed -= 1
        found[name] = h.hexdigest()
        if not owed:
            seen.add(name)
    return found, frozenset(x.name for x in tops) - seen


def changed(before: Mapping[str, str], after: Mapping[str, str]) -> frozenset[str]:
    """The build directories whose fingerprint differs, made or removed included."""
    return frozenset(d for d in {*before, *after} if before.get(d) != after.get(d))


def watch(spec: Json, jid: str) -> None:
    """At job JID's start, under its slot's lock: fingerprints the slot's build directories, and gives
    the directories changed since the last job's end, written outside any job, a line at no code."""
    slot = spec["slot"]
    now, _ = fingerprints(jobs_dir() / "slots" / slot)
    try:
        last = json.loads(digests_file(slot).read_text())
    except (OSError, ValueError):
        last = None  # a slot no job observed: nothing to compare with
    if last is not None:
        outside(slot, jid, changed(last, now))
    _watched[slot] = (now, None)


def outside(slot: str, jid: str, dirs: frozenset[str]) -> None:
    """Adds to SLOT's stamp a line `outside-JID` at no code (OUTSIDE) writing DIRS, made or removed, when
    there are any: writes job JID's runner saw that no job's line holds, so every reader of them at any
    code refuses (a removed one's named reader as gone, `unbuilt`)."""
    if dirs:
        write_stamp(
            slot,
            f"outside-{jid}",
            OUTSIDE,
            awaited(slot, all_jobs()),
            Dirs(dirs, frozenset(), frozenset(), frozenset()),
        )


def observe(spec: Json, jid: str) -> None:
    """At job JID's end (any exit), under its slot's lock: walks the slot's build directories again and
    rewrites JID's ALL line (`restamp`) at the code the slot holds (`tree_code`) with those it changed, complete or
    not (`complete`); a
    directory the walk cannot see into (`fingerprints`) keeps the prediction, and one predicted ALL keeps
    REST.
    A job without a line that changed one (its prepare remade the slot) gets a line at no code. Stores
    the fingerprints for the next job's start (`watch`)."""
    slot = spec["slot"]
    if slot not in _watched:
        return
    start, dirs = _watched.pop(slot)
    now, blind = fingerprints(jobs_dir() / "slots" / slot)
    wrote = changed(start, now)
    if dirs is not None:  # the observed line first, then the ALL one goes: never a moment without either
        hidden = blind if ALL in dirs.writes else dirs.writes & blind
        writes = wrote | dirs.builds | hidden | ({REST} if ALL in dirs.writes else set())
        built = frozenset(d for d in writes - {REST} if complete(spec, d))
        write_stamp(
            slot,
            jid,
            tree_code(spec, jid),
            awaited(slot, all_jobs()),
            Dirs(writes, dirs.reads - writes, built, dirs.creates),
        )
        lines = stamp_file(slot).read_text().splitlines(keepends=True)
        mine = [i for i, x in enumerate(lines) if x.split(" ", 1)[0] == jid]
        if len(mine) > 1:
            atomic_write(stamp_file(slot), "".join(x for i, x in enumerate(lines) if i != mine[0]))
    else:
        outside(slot, jid, wrote)
    atomic_write(digests_file(slot), json.dumps(now, sort_keys=True))


def deferred(spec: Json) -> bool:
    """Whether job SPEC's --build runs a program the grammar does not know (a script): what it builds is
    read from the slot once it ran (`produced`), so the job's check waits for it."""
    return bool(spec.get("build")) and shell_dirs(str(spec["build"])).unknown


def refusal(spec: Json, lines: list[Line], built: Collection[str] = ()) -> list[Verdict]:
    """Why job SPEC must not run on its slot as LINES stamp it: the verdict (`holds`) of each directory
    it runs on (`runs_on`, BUILT aside) that is not its to run on; none when it may run. Claim
    (`restamp`, `produced`), submit (`unqueued`) and rerun (`refused_again`) ask it, and say it with
    `jobs.refused`."""
    return [v for d in sorted(runs_on(spec, lines, built)) if (v := holds(spec, lines, d)).kind]


def unqueued(spec: Json) -> str:
    """Why `job submit` must not queue job SPEC: claim would refuse it on its slot's stamp as it stands
    (`refusal`), with what runs it (`jobs.refused`). "" when it would run, when its check waits for
    its own build (`deferred`), or while a job at its code is queued or running in the slot that it runs
    --after, or whose build of what it may write would make this one run (`refusal`, on the stamp with
    that line): that one may yet build it, a directory it has yet to make included, a Makefiles tree
    aside, which no build leaves complete. A pending job's own line, a prediction, is not read."""
    slot = slot_of(spec)
    if not slot or deferred(spec):
        return ""
    pending = [j for j in all_jobs() if j["state"].get("state") in ("queued", "running") and slot_of(j["spec"]) == slot]
    ids = {j["id"] for j in pending}
    lines = [x for x in stamp_lines(slot) if x.job not in ids]
    found = refusal(spec, lines)
    code, dirs, after = slot_code(spec), runs_on(spec, lines), spec.get("after") or []

    def builds(j: Json) -> bool:
        may = frozenset(d for d in dirs if touches(slot_dirs(j["spec"]).writes, {d}))
        ahead = Line(j["id"], code, may, frozenset(), may)  # GONE by it: a directory it has yet to make
        return bool(may) and not [v for v in refusal(spec, [*lines, ahead]) if (v.kind, v.line) != (GONE, ahead)]

    mine = [j for j in pending if at_code(spec, j["spec"])]
    if not any(v.tool == MAKE for v in found) and any(j["id"] in after or builds(j) for j in mine):
        return ""
    return refused(spec, found, SUBMIT)


def refused_again(job: Json, spec: Json, rerun: Mapping[str, Json]) -> str:
    """Why `job rerun` of JOB, a slot job that ended 125 without running, at SPEC (`rerun_aim`) would
    end 125 again: SPEC reads a build directory whose stamp does not hold its code (`refusal`) that no
    build of its chain (`guards`: those it runs after, and theirs in turn) builds by name at its code,
    rerun with it (RERUN, by id: its aim) or queued or running."""
    st, slot = job["state"], slot_of(spec)
    if not slot or (st.get("state"), st.get("exit")) != ("failed", 125) or deferred(spec):
        return ""
    ahead: dict[str, Json] = {}
    todo = list(spec.get("after", []))
    while todo:
        x = todo.pop()
        b = rerun.get(x)
        if b is None and (j := job_of(x)) is not None and j["state"].get("state") in ("queued", "running"):
            b = j["spec"]
        if b is not None and x not in ahead:
            ahead[x] = {"id": x, "spec": b}
            todo += b.get("after", [])
    rebuilt = {d for b in guards(spec, ahead) for d in slot_dirs(b["spec"]).builds}
    return refused(spec, [v for v in refusal(spec, stamp_lines(slot), rebuilt) if v.d != ALL], AGAIN, job["id"])


def checkout_refs(spec: Json, d: Path) -> None:
    """Each --ref at its commit, from its own repository: an unversioned job's too."""
    for name, ref in spec.get("refs", {}).items():
        path = ref_path(spec, d, name)
        reset = ["checkout", "-q", "--detach", "--force", ref["commit"]]
        if slot_of(spec) and not unregistered(path) and git_ok(path, *reset):
            continue  # a slot's ref keeps its path and its untracked files, reset to the ref
        worktree_remove(ref["repo"], path)
        git_ok(Path(ref["repo"]), "worktree", "prune")  # a slot removed whole leaves its refs registered
        worktree_add(Path(ref["repo"]), path, ref["commit"], d / "heartbeat")


def ref_path(spec: Json, d: Path, name: str) -> Path:
    """Where a job's --ref NAME is checked out: in its slot, at one path for every job there (a build
    directory kept in the slot configured from it stays valid), else under the job's own directory."""
    slot = slot_of(spec)
    return (jobs_dir() / "slots" / slot if slot else d) / f"ref-{name}"


def cache_entries(tree: Path) -> dict[str, str]:
    """The generator, source and location CMake recorded in TREE's CMakeCache.txt (what it has of them)."""
    found: dict[str, str] = {}
    with open(tree / "CMakeCache.txt", errors="replace") as fh:
        for line in fh:
            key, _, value = line.rstrip("\n").partition("=")
            name = key.partition(":")[0]
            if name in ("CMAKE_GENERATOR", "CMAKE_HOME_DIRECTORY", "CMAKE_CACHEFILE_DIR"):
                found[name] = value
    return found


def cmake_trees(slot: Path) -> Iterator[Path]:
    """The CMake build trees in SLOT, at most TREE_DEPTH levels down (a build directory, `.deps`
    sub-builds, a ref's own): one directory listing each, no file read. A tree is not entered, its
    `-src` and `.git` directories are skipped, and a symlink is not followed."""
    todo = [(slot, 0)]
    while todo:
        here, depth = todo.pop()
        try:
            with os.scandir(here) as it:
                entries = list(it)
        except OSError:
            continue
        if depth and any(e.name == "CMakeCache.txt" and e.is_file(follow_symlinks=False) for e in entries):
            yield here
            continue
        if depth < TREE_DEPTH:
            todo += [
                (Path(e.path), depth + 1)
                for e in entries
                if e.is_dir(follow_symlinks=False) and e.name != ".git" and not e.name.endswith("-src")
            ]


def stale_tree(tree: Path, generator: str, sources: Iterable[Path]) -> str:
    """Why a job that configures with GENERATOR (empty when its environment names none) from SOURCES (the
    slot's source roots) cannot reuse TREE, or "": another generator configured it, its source is gone or
    lies outside every root (a directory inside one is a source: `-S sub -B build`), or it was configured
    at another path."""
    try:
        have = cache_entries(tree)
    except OSError:
        return ""
    here = tree.resolve()
    if generator and have.get("CMAKE_GENERATOR", generator) != generator:
        return f"configured by {have['CMAKE_GENERATOR']}, this job uses {generator}"
    home = have.get("CMAKE_HOME_DIRECTORY")
    if home:
        roots = [s.resolve() for s in sources]
        if not Path(home).is_dir() or not any(Path(home).resolve().is_relative_to(r) for r in roots):
            return f"configured from {home}, outside this job's sources"
    where = have.get("CMAKE_CACHEFILE_DIR")
    if where and Path(where).resolve() != here:
        return f"configured at {where}"
    return ""


def remove_tree(slot: Path, tree: Path) -> bool:
    """Removes TREE only when it is a real directory strictly inside SLOT and SLOT is one of the
    runner's own slots; False (nothing removed) for anything else."""
    owned = (jobs_dir() / "slots").resolve()
    inside = tree.resolve().is_relative_to(slot.resolve()) and tree.resolve() != slot.resolve()
    if tree.is_symlink() or not tree.is_dir() or slot.resolve().parent != owned or not inside or tree.name == ".git":
        return False
    shutil.rmtree(tree)
    return True


def clear_stale_trees(slot: Path, generator: str, sources: Iterable[Path], say: Callable[[str], None]) -> None:
    """Before a job runs in SLOT: removes each build tree there that another generator or source
    configured (CMake fails on it) and says why, one line a tree."""
    sources = list(sources)
    for tree in cmake_trees(slot):
        why = stale_tree(tree, generator, sources)
        if why and remove_tree(slot, tree):
            say(f"campaign: removed {tree.relative_to(slot)}: {why}")


def cmake_true(value: str) -> bool:
    """Whether CMake reads VALUE as true: not empty, nor a false constant, nor a -NOTFOUND."""
    value = value.strip().upper()
    return value not in FALSE and not value.endswith("-NOTFOUND")


def detaching(name: bytes, value: bytes) -> bool:
    """Whether DETACHED entry NAME at VALUE is not FetchContent's own default: OPT_IN for the find-package
    mode, compared as FetchContent does (case-sensitive), empty or false for the others."""
    if name == b"FETCHCONTENT_TRY_FIND_PACKAGE_MODE":
        return value != b"OPT_IN"
    return cmake_true(value.decode(errors="replace"))


def with_help(lines: list[bytes], i: int) -> range:
    """Cache line I with the `//` lines directly above it (its help, or a property's comment)."""
    top = i
    while top > 0 and lines[top - 1].startswith(b"//"):
        top -= 1
    return range(top, i + 1)


def attach_pins(slot: Path, say: Callable[[str], None]) -> None:
    """Before a job runs in SLOT: removes from each of its build trees' caches the DETACHED entries an
    earlier job's configure left set (its -DFETCHCONTENT_SOURCE_DIR_<NAME>), each with its `//` help and
    its property lines (`NAME-ADVANCED:INTERNAL` and their `//` comments), so the configure sees what a
    fresh tree does: FetchContent checks out the pins the job's commit names, unless the job (-D, -C) or
    the project sets one again. Every other byte stays. SAY names each tree's. A cache without one is not
    rewritten: a job whose pins match keeps its build."""
    for tree in cmake_trees(slot):
        cache = tree / "CMakeCache.txt"
        lines = [x for x in re.split(rb"(?<=\n)", cache.read_bytes()) if x]  # lines end at LF only, as CMake reads them
        removed: dict[bytes, bytes] = {}
        drop: set[int] = set()

        for i, line in enumerate(lines):
            key, eq, value = line.rstrip(b"\r\n").partition(b"=")
            name, _, kind = key.partition(b":")
            if eq and kind != b"INTERNAL" and DETACHED.fullmatch(name) and detaching(name, value):
                removed[name] = value
                drop.update(with_help(lines, i))
        if not removed:
            continue
        for i, line in enumerate(lines):  # a removed entry's properties: NAME-ADVANCED:INTERNAL=1
            key, eq, _ = line.partition(b"=")
            name, _, kind = key.partition(b":")
            if eq and kind == b"INTERNAL" and name.rpartition(b"-")[0] in removed:
                drop.update(with_help(lines, i))
        atomic_write(cache, b"".join(x for i, x in enumerate(lines) if i not in drop))
        shown = ", ".join(f"{k.decode(errors='replace')}={v.decode(errors='replace')}" for k, v in removed.items())
        say(f"campaign: removed from {tree.relative_to(slot)}'s cache, for this job's own pins: {shown}")


def release(spec: Json, d: Path) -> None:
    """Drops this runner's slot lock, if it holds one, and the job's own checkouts unless it keeps them
    (a slot's checkouts stay for the next job there)."""
    fh = _slot_locks.pop(spec.get("slot") or "", None)
    if fh is not None:
        try:
            observe(spec, d.name)
        except OSError as e:  # its ALL line stays, and the next job's start sees what it wrote
            print(f"campaign: observing the slot's writes failed: {e}", file=sys.stderr)
        finally:
            fh.close()
    if spec.get("keep"):
        return
    if spec.get("commit"):
        worktree_remove(spec["repo"], d / "src")
    for name, ref in spec.get("refs", {}).items():
        if not slot_of(spec):
            worktree_remove(ref["repo"], ref_path(spec, d, name))


def quiet_argv() -> list[str]:
    found = shutil.which("quiet")
    return [found] if found else [sys.executable, str(SKILL / "scripts" / "quiet.py")]


def attend(
    argv: list[str],
    cwd: Path,
    env: dict[str, str],
    d: Path,
    *,
    began: Path | None = None,
    ended: Path | None = None,
    minutes: int = 0,
    limit: float,
) -> tuple[int, bool, bool]:
    """Runs one command of a job in its own process group, appending to its log, beating its heart,
    and killing it on cancel, past LIMIT, or MINUTES after BEGAN appears: (exit, cancelled, timed out).
    Once ENDED says the traced command ended, a tracer that still follows what the command left is
    killed: its tracees run on, and the job's own are `sweep`'s to stop, by session and mark."""
    beat = d / "heartbeat"
    job = load_job(d)
    with open(attempt_dir(job) / "log", "ab") as out:
        child = subprocess.Popen(
            argv,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
            preexec_fn=os.setpgrp,
        )
    st = job["state"]
    st["pgid"] = child.pid
    write_json(d / "state.json", st)
    cancelled = timed_out = False
    idle = 0
    while True:
        try:
            return child.wait(timeout=BEAT if ended is None else min(BEAT, 1.0)), cancelled, timed_out
        except subprocess.TimeoutExpired:
            pass
        beat.touch()
        seen, idle = idle, idle_tracer(ended) if ended is not None else 0
        if idle and idle == seen:  # twice: a tracer with nothing left to follow ends on its own
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(idle, signal.SIGKILL)  # the one signal strace takes; TRACED answers with the command's exit
        if (d / "cancel").exists() and not cancelled:
            cancelled = True
            kill_group(child, beat)
        elif not timed_out and (
            (began is not None and began.exists() and time.time() > began.stat().st_mtime + 60 * minutes)
            or time.time() > limit
        ):
            timed_out = True
            kill_group(child, beat)


def no_cwd(spec: Json, cwd: Path, ad: Path) -> str:
    """Why job SPEC's command cannot start in CWD, its --cwd: "" when it is a directory. Never a result:
    the command did not run (exit 125 in AD)."""
    if cwd.is_dir():
        return ""
    (ad / "exit").write_text("125")
    after = " after its build" if spec.get("build") else ""
    return f"its --cwd {spec['cwd'] or cwd} is missing{after}: no directory {cwd}"


def behavioral(spec: Json) -> bool:
    """A strict job for correctness (`job submit --behavioral`): its QUIET_BEHAVIORAL=1, part of its
    identity, keeps it apart from a measurement of the same command (a gate check's, a reuse)."""
    return (spec.get("env") or {}).get("QUIET_BEHAVIORAL") == "1"


BEHAVIORAL = "a behavioral run, never a measurement: its log names the CPU speed limit it met"


def outcome(
    spec: Json,
    code: int,
    cancelled: bool = False,
    timed_out: bool = False,
    *,
    built: int | None = None,
    log: Path | None = None,
) -> tuple[str, str]:
    """A command's result as the job's (state, note); BUILT is its staged build's exit, LOG its output.
    A --fails-without job passes when its log shows a test that ran and failed (`fails_without_miss`);
    a timeout and a cancel never count as failing."""
    if cancelled:
        return "cancelled", ""
    if timed_out or code == 124:
        return "timeout", ""
    if spec.get("fails_without", 0) < FAILS_WITHOUT:
        if built not in (None, 0):
            return "failed", f"its build failed (exit {built})"
        return ("done" if code == 0 else "failed"), ""
    if miss := fails_without_miss({"exit": code, "build": {"exit": built}}, log):
        return "failed", miss
    return "done", f"the test failed without the fix, as it must ({fails_without_shown(code, log)}; exit {code})"


def admission(d: Path, limit: float) -> str:
    """Waits for the worker to admit a built job to its hold (""), or for its cancel or LIMIT first
    ("cancelled", "timeout"). The `admitted` directory decides a race between them: who makes it wins."""
    gate, beat = d / "admitted", d / "heartbeat"
    while load_job(d)["state"].get("phase") != "run":
        made = mtime(gate)
        if made is not None and time.time() - made > 10:
            return ""  # the worker died between its two writes: it admitted the job
        why = "cancelled" if (d / "cancel").exists() else "timeout" if time.time() > limit else ""
        if why and made is None:
            with contextlib.suppress(FileExistsError):
                gate.mkdir()
                return why
        if time.time() - (mtime(beat) or 0) > BEAT:
            beat.touch()
        time.sleep(0.5)
    return ""


def admitted(job: Json, wait_max: float) -> str:
    """Waits for the worker to admit JOB (phase "built") to its hold, then records its start in its
    state: "" once admitted, else "cancelled" or "timeout"."""
    d = job["dir"]
    why = admission(d, time.time() + wait_max) or ("cancelled" if (d / "cancel").exists() else "")
    job["state"] = {**load_job(d)["state"], **({} if why else {"phase": "run", "started": time.time()})}
    write_json(d / "state.json", job["state"])
    return why


def admit(job: Json) -> bool:
    """Admits a built job (its runner waits in `admission`) to its hold, with the state plan gave it."""
    try:
        (job["dir"] / "admitted").mkdir()
    except FileExistsError:
        return False
    write_json(job["dir"] / "state.json", {**job["state"], "admitted": time.time()})
    return True


def unnoticed(cmd: str) -> str:
    """Shell that runs CMD with its stderr but sends the running shell's own notice of CMD's death by a
    signal ("Segmentation fault") to /dev/null: a wrapper's notice is no line of the job's (`crash` reads the exit)."""
    return f"{{ {cmd} 2>&3 3>&-; }} 3>&2 2>/dev/null"


# runs a job's tracer ("$@"): its exit is the command's own (`ended`), also when `attend` killed the tracer
TRACED = unnoticed('"$@"') + '; s=$?; read -r _ _ e 2>/dev/null < "$JOB_DIR/ended" && s=${e:-$s}; exit $s'


def traced_script(cmd: str) -> str:
    """The script a traced job's tracer runs: CMD on the line an untraced job's runs it on, then `ended`
    (its shell, its tracer, CMD's exit), written however CMD ends: strace waits for every process CMD
    leaves, so the shell says when CMD ended, and how."""
    said = 'echo "$$ $PPID $s" > "$JOB_DIR/ended"'
    body = unnoticed(f"( {cmd}\n)")
    return f'date +%s > "$JOB_DIR/began"; {body}\ns=$?\n{said}\nexit $s'  # a subshell counts lines from 2


def cmd_run(a: argparse.Namespace) -> int:
    """One attempt of one job, supervised by this process, the leader of its own session."""
    d = Path(a.jobdir)
    job = load_job(d)
    spec, st = job["spec"], job["state"]
    me = os.getpid()
    # a staged job's build is light work: its hold, and so its start, comes once the worker admits it;
    # a drain claimed before its turn (phase "built", no build) waits for that admission too
    staged = st.get("phase") == "build"
    gated = st.get("phase") == "built" and not spec.get("build")
    began = {"build": {"started": time.time()}} if staged else {} if gated else {"started": time.time()}
    st.update(state="running", runner=me, sid=os.getsid(0), boot=boot_id(), host=HOST, **began)
    write_json(d / "state.json", st)
    job["state"] = st
    beat = d / "heartbeat"
    beat.touch()
    ad = attempt_dir(job)
    shutil.rmtree(ad, ignore_errors=True)
    (ad / "out").mkdir(parents=True)
    if (d / "cancel").exists():
        finish(job, -1, "cancelled", fence=me)
        return 0
    wait_max = float(os.environ.get("CAMPAIGN_WAIT_MAX", str(24 * 3600)))
    slot = jobs_dir() / "slots" / spec["slot"] if slot_of(spec) else None
    if slot and (why := slot_lock(slot, beat, d / "cancel", time.time() + wait_max)):
        finish(job, -1, why, fence=me)  # it holds nothing: the slot and its lock stay the holder's
        return 0
    if slot:
        try:
            watch(spec, d.name)
        except OSError as e:  # its end then finds every build directory changed
            print(f"campaign: fingerprinting the slot failed: {e}", file=sys.stderr)
            _watched[slot.name] = ({}, None)
    try:
        with open(ad / "log", "a") as note:
            root = prepare(spec, d, lambda x: print(x, file=note, flush=True))
    except CampaignError as e:
        release(spec, d)
        (ad / "exit").write_text("125")
        finish(job, 125, "failed", f"could not prepare sources: {e}", fence=me)
        with contextlib.suppress(CampaignError, OSError):
            drop_quest_slot(spec)
        return 0
    cwd = root / spec["cwd"] if spec.get("commit") else root  # the command's; its --build runs at ROOT
    moved = restamp(spec, d.name, ad / "log") if slot_of(spec) else ""
    if moved:  # never a result, a --fails-without job's included: its command did not run
        release(spec, d)
        finish(job, 125, "failed", moved, fence=me)
        with contextlib.suppress(CampaignError, OSError):
            drop_quest_slot(spec)
        return 0
    env = dict(os.environ)
    env.pop("CMUX_WORKSPACE_ID", None)  # the worker may have started in another workspace
    env.pop("CMUX_SURFACE_ID", None)  # nor is a job the lead whose surface `note_lead` records
    if spec.get("level") not in HEAVY:  # a light hold's build and test parallelism, where a command names none
        env.setdefault("CMAKE_BUILD_PARALLEL_LEVEL", str(LIGHT_BUILD_JOBS))
        env.setdefault("CTEST_PARALLEL_LEVEL", str(LIGHT_BUILD_JOBS))
    env.setdefault("CTEST_OUTPUT_ON_FAILURE", "1")
    if spec.get("cmux"):
        env["CMUX_WORKSPACE_ID"] = spec["cmux"]  # quiet's pill and notice go to the submitter's
    if spec.get("path"):
        env["PATH"] = spec["path"]  # the toolchain its fingerprint was taken with, whoever started the worker
    env.update(campaign_env(spec))  # over whatever the worker inherited; the job's own --env wins
    env.update(spec["env"])
    env.update(
        JOB_ID=d.name,
        JOB_DIR=str(ad),
        JOB_OUT=str(ad / "out"),
        JOB_SRC=str(cwd),
        JOB_COMMIT=spec.get("commit") or "",
        QUIET_KILL="1",
        QUIET_WHO=f"campaign job {d.name}",
        QUIET_BESIDE=str(ad / "beside"),
    )
    mark = job_mark(d.name)
    env[mark] = store_key()  # what its processes carry wherever they go: its end stops them all (`sweep`)
    if spec.get("fails_without", 0) >= FAILS_WITHOUT:
        env["QUIET_EXPECT"] = "fail"  # its failing is its passing: no failure notice
    for name in spec.get("refs", {}):
        env[f"JOB_REF_{name.upper()}"] = str(ref_path(spec, d, name))
    env.update(mirror_env(env))
    if spec.get("commit") and env.get("CAMPAIGN_GIT"):
        try:
            mirror_pins(env["CAMPAIGN_GIT"], jobs_dir() / "slots" / spec["slot"] if spec.get("slot") else d / "src")
        except (OSError, CampaignError) as e:  # the job still runs: its own git reaches GitHub
            print(f"campaign: filling git mirrors failed: {e}", file=sys.stderr)
    if slot_of(spec):  # a shared slot's build tree another generator configured fails the configure
        slot = jobs_dir() / "slots" / spec["slot"]
        sources = [slot, *(ref_path(spec, d, name) for name in spec["refs"])]
        try:
            with open(ad / "log", "a") as note:
                clear_stale_trees(slot, env.get("CMAKE_GENERATOR", ""), sources, lambda x: print(x, file=note))
        except OSError as e:  # the job still runs, and fails on its own if the tree was the cause
            print(f"campaign: clearing stale build trees failed: {e}", file=sys.stderr)
        try:  # its dependencies at its own pins, not an earlier job's: never a half-cleared slot
            with open(ad / "log", "a") as note:
                attach_pins(slot, lambda x: print(x, file=note))
        except OSError as e:
            release(spec, d)
            (ad / "exit").write_text("125")
            finish(
                job,
                125,
                "failed",
                f"could not remove the slot's FetchContent overrides: {e}; or submit with --fresh",
                fence=me,
            )
            with contextlib.suppress(CampaignError, OSError):
                drop_quest_slot(spec)
            return 0
    if not spec.get("build") and (missing := no_cwd(spec, cwd, ad)):
        release(spec, d)
        finish(job, 125, "failed", missing, fence=me)
        return 0
    if gated:
        why = admitted(job, wait_max)
        if why:
            release(spec, d)
            finish(job, -1, why, fence=me)
            return 0
    if spec.get("build"):  # built under light in this checkout, then run at the job's level
        what = f"build for {spec.get('what') or spec['cmd'][:60]}"
        built = [*quiet_argv(), "light", f"job-{d.name}-build", str(LIGHT_RUN), what, "--", "bash", "-c", spec["build"]]
        light_env = {"CMAKE_BUILD_PARALLEL_LEVEL": str(LIGHT_BUILD_JOBS), **env}
        since = float(st.get("build", {}).get("started") or time.time())
        waited = bool(slot_of(spec)) and deferred(spec)  # a script: what it builds is read after it
        before = seen(spec) if waited else None
        code, cancelled, timed_out = attend(built, root, light_env, d, limit=time.time() + 60 * LIGHT_RUN + wait_max)
        sweep(os.getsid(0), beat, mark)
        st["build"] = {"started": since, "ended": time.time(), "exit": code}
        if code == 0 and not cancelled and not timed_out and waited:
            try:  # what the build made is its own; a check that waited for it runs now
                refused = produced(spec, d.name, before, ad / "log")
            except OSError as e:  # its line keeps the prediction
                refused = ""
                print(f"campaign: reading what the build produced failed: {e}", file=sys.stderr)
            if refused:  # never a result: its command did not run
                write_json(d / "state.json", st)
                (ad / "exit").write_text("125")
                release(spec, d)
                finish(job, 125, "failed", refused, fence=me)
                with contextlib.suppress(CampaignError, OSError):
                    drop_quest_slot(spec)
                return 0
        if code == 0 and not cancelled and not timed_out and staged:
            st["phase"] = "built"
            write_json(d / "state.json", st)
            why = admitted(job, wait_max)
            cancelled, timed_out = why == "cancelled", why == "timeout"
        if code != 0 or cancelled or timed_out:
            write_json(d / "state.json", st)  # its build's exit, for a reaper that finds only the exit file
            (ad / "exit").write_text(str(code))
            release(spec, d)
            state, note = outcome(spec, code, cancelled, timed_out, built=code or None)
            finish(job, code, state, note, fence=me)
            return 0
        if missing := no_cwd(spec, cwd, ad):
            release(spec, d)
            finish(job, 125, "failed", missing, fence=me)
            return 0
    argv = ["bash", "-c", 'date +%s > "$JOB_DIR/began"\n' + spec["cmd"]]
    traced = tracer() if spec.get("commit") and spec["level"] in ("none", "light") and not spec.get("build") else ""
    if traced:  # what it reads decides where its result counts (record_reads)
        script = traced_script(spec["cmd"])
        argv = ["bash", "-c", TRACED, "_", traced, *STRACE_ARGS, "-o", str(ad / "strace"), "--", "bash", "-c", script]
    if spec["level"] != "none":
        argv = [
            *quiet_argv(),
            spec["level"],
            f"job-{d.name}",
            str(spec["minutes"]),
            spec.get("what") or spec["cmd"][:60],
            "--",
            *argv,
        ]
    limit = time.time() + 60 * spec["minutes"] + wait_max
    began = ad / "began" if spec["level"] == "none" else None
    ended = ad / "ended" if traced else None
    code, cancelled, timed_out = attend(
        argv, cwd, env, d, began=began, ended=ended, minutes=spec["minutes"], limit=limit
    )
    sweep(os.getsid(0), beat, mark)
    (ad / "exit").write_text(str(code))
    state, note = outcome(spec, code, cancelled, timed_out, log=ad / "log")
    if behavioral(spec) and state in ("done", "failed"):
        note = "; ".join(x for x in (note, BEHAVIORAL) if x)
    reads: Json | None = None
    if traced and state == "done":
        try:
            reads = record_reads(spec, root, cwd, ad / "strace")
        except Exception as e:  # recorded: the job keeps whole-tree identity
            reads = {"complete": False, "why": [f"recording its reads failed: {e}"], "reads": {}}
    (ad / "strace").unlink(missing_ok=True)
    release(spec, d)
    if finish(job, code, state, note, fence=me) and reads is not None:
        save_reads(job, reads)
    with contextlib.suppress(CampaignError, OSError):
        drop_quest_slot(spec)
    return 0


GIT_HELPER = re.compile(r"^\S*\bgit\b.* cat-file --batch")  # the tool's own (`repo.read_object`)
# seconds past its minutes a started job may run nothing (a quiet hold's wait); past it reap reads it as stalled
HOLD_WAIT = float(os.environ.get("CAMPAIGN_HOLD_WAIT_SECONDS", str(2 * 3600)))


def stalled(job: Json) -> str:
    """Why running JOB's live runner is stalled, "" when it is not: past its start by its minutes plus
    HOLD_WAIT, its session runs nothing but the runner and the tool's own `git cat-file` helpers: no
    quiet hold, held or waiting (quiet runs in it), no build, no command. Its heartbeat proves only
    that the runner waits. A job waiting for the worker to admit it to its hold (phase build or built,
    no start yet) is never stalled: that wait's one bound is CAMPAIGN_WAIT_MAX."""
    st, spec = job["state"], job["spec"]
    since = float(st.get("started") or 0)
    if st.get("phase") in ("build", "built") or not since:
        return ""
    if time.time() < since + 60 * float(spec.get("minutes") or 0) + HOLD_WAIT:
        return ""
    runner, sid = int(st.get("runner") or 0), int(st.get("sid") or 0)
    if st.get("host", HOST) != HOST or not same_boot(st.get("boot")) or not runner or sid != runner:
        return ""
    if not runs(runner, f"_run {job['dir']}"):
        return ""  # gone: its heartbeat goes stale, and reap finds it lost
    for pid in session_pids(sid):
        command = sh(["ps", "-ww", "-o", "command=", "-p", str(pid)], check=False)
        if pid != runner and command and not GIT_HELPER.search(command):
            return ""
    return f"stalled {(time.time() - since) / 60:.0f} minutes past its start with no quiet hold and no command"


def reap() -> None:
    """Finds jobs whose runner died (crash, kill, reboot) or stalled (`stalled`): records, requeues or
    interrupts them, every process the attempt started stopped (`sweep`)."""
    for job in all_jobs():
        d, st, spec = job["dir"], job["state"], job["spec"]
        if st.get("state") != "running":
            continue
        beat = d / "heartbeat"
        last = mtime(beat) or 0.0
        stall = stalled(job) if time.time() - last < STALE else ""
        if time.time() - last < STALE and not stall:
            continue
        lock = d / "reaping"
        try:
            lock.mkdir()
        except FileExistsError:
            held = mtime(lock)
            if held is None or time.time() - held < 60:
                continue  # another reaper holds it, or just finished
        _listed.clear()  # the job may change
        try:
            if load_job(d)["state"] != st:
                continue
            booted_here = same_boot(st.get("boot"))
            sid = int(st.get("sid") or 0)
            # the runner leads its session; a live leader that is not this job's runner reused its id
            if booted_here:
                sweep(sid if sid and (not alive(sid) or runs(sid, f"_run {d}")) else 0, mark=job_mark(d.name))
            exit_file = attempt_dir(job) / "exit"
            if exit_file.exists() and booted_here:
                code = int(exit_file.read_text().strip() or "1")
                built = (st.get("build") or {}).get("exit") or None
                state, note = outcome(spec, code, built=built, log=attempt_dir(job) / "log")
                finish(job, code, state, "; ".join(filter(None, [note, "recorded after its runner died"])))
                continue
            release(spec, d)
            attempt = int(st.get("attempt", 1))
            unstarted = not (attempt_dir(job) / "began").exists()  # its command never ran: safe to repeat
            lost = stall or "lost its runner"
            if attempt <= int(spec.get("retries", 0)) or (unstarted and attempt < UNSTARTED_ATTEMPTS):
                shutil.rmtree(d / "claim", ignore_errors=True)
                shutil.rmtree(d / "admitted", ignore_errors=True)
                why = f"{lost} before its command started" if unstarted else lost
                write_json(
                    d / "state.json",
                    {
                        "state": "queued",
                        "attempt": attempt + 1,
                        **({"voids": st["voids"]} if st.get("voids") else {}),  # its voids count across requeues
                        "note": f"requeued at {stamp()}: attempt {attempt} {why}",
                    },
                )
            else:
                finish(
                    job,
                    -1,
                    "interrupted",
                    f"attempt {attempt} {lost}"
                    + (" before its command started" if unstarted else "" if booted_here else " (the host rebooted)")
                    + "; not retried",
                )
        finally:
            shutil.rmtree(lock, ignore_errors=True)
