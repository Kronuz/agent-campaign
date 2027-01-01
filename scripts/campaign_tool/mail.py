"""Messages: mailboxes for quests and leads, waking a lead in cmux, and outboxes between machines."""

from __future__ import annotations

import collections
import contextlib
import fcntl
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
from collections.abc import Collection, Generator
from pathlib import Path
from typing import TYPE_CHECKING, Any

import report

from .core import CampaignError, Json, atomic_write, die, git, git_ok, jobs_dir, read_json, stamp, write_json
from .repo import common_dir
from .state import foreign, housed

if TYPE_CHECKING:  # annotations only: they import this module, so importing them here is a cycle
    from .campaign import Campaign


def leads() -> Path:
    """Where each campaign's lead was last seen in cmux: one JSON file per campaign name."""
    return jobs_dir().parent / "leads"


def recorded_lead(name: str) -> str:
    """The cmux surface recorded as campaign NAME's lead, or ""."""
    try:
        return str(json.loads((leads() / name).read_text()).get("surface", ""))
    except (OSError, ValueError, AttributeError):
        return ""


def campaigns_led_by(surface: str, but: str = "") -> list[str]:
    """The campaigns (but BUT) whose recorded lead is SURFACE."""
    folder = leads()
    names = sorted(x.name for x in folder.iterdir()) if folder.is_dir() else []
    return [n for n in names if n != but and recorded_lead(n) == surface]


def live_surfaces() -> set[str] | None:
    """The surfaces cmux lists in every window, or None when cmux is absent or does not answer."""
    spaces = surface_spaces()
    return None if spaces is None else set(spaces)


def surface_spaces() -> dict[str, str] | None:
    """Each surface cmux lists in every window -> its workspace, or None when cmux is absent or
    does not answer."""
    exe = shutil.which("cmux")
    if not exe:
        return None
    try:
        args = [exe, "--json", "--id-format", "uuids", "tree", "--all"]
        done = subprocess.run(args, capture_output=True, text=True, timeout=10)
        tree: Any = json.loads(done.stdout) if done.returncode == 0 else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    if not isinstance(tree, dict) or not isinstance(tree.get("windows"), list):
        return None
    found: dict[str, str] = {}
    for window in tree["windows"]:
        for space in window.get("workspaces", []) if isinstance(window, dict) else []:
            for pane in space.get("panes", []) if isinstance(space, dict) else []:
                if isinstance(pane, dict):
                    for s in pane.get("surfaces", []):
                        if isinstance(s, dict):
                            found[str(s.get("id"))] = str(space.get("id", ""))
    return found


def lead_gone(surface: str) -> bool:
    """Whether cmux answers and no longer lists SURFACE; a cmux that does not answer keeps the lead."""
    live = live_surfaces()
    return live is not None and surface not in live


def wake_lead(c: Campaign, whom: str, nid: str, text: str, by: str, *, shown: bool = False) -> str:
    """Wakes the campaign's lead in cmux with the message (an idle session reads it at once; a busy
    one at its next step); "" once woken, else why it was not. SHOWN: the running command printed
    the message or was given it, so it needs no cmux message when its session is the lead."""
    surface = recorded_lead(c.name)
    if not shutil.which("cmux"):
        return "no cmux here"
    if not surface:
        return f"no lead of {c.name} recorded in cmux"
    if shown and surface == os.environ.get("CMUX_SURFACE_ID"):
        return ""
    body = f"campaign {c.name}: {nid} for {whom}, from {by}: {text} (close or answer it with `campaign message`, never a cmux reply: that reaches whichever session ran the command)"
    try:
        done = subprocess.run(
            ["cmux", "agent", "message", surface, "--from", by or "campaign", "--", body],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"cmux failed: {e}"
    return "" if done.returncode == 0 else f"cmux failed: {(done.stderr or done.stdout).strip()[:120]}"


def notify(title: str, body: str) -> None:
    """A notice in the owner's cmux feed; silent outside cmux."""
    if os.environ.get("CMUX_WORKSPACE_ID"):
        report.notify(title, body)


INBOX_STALE = 15 * 60  # seconds a message to a lead waits undelivered before the owner is told
REANNOUNCE = float(os.environ.get("CAMPAIGN_REANNOUNCE", "300"))  # seconds between tries to wake a lead


def announce(c: Campaign, path: Path, message: Json, whom: str, *, shown: bool = False) -> str:
    """Wakes the lead with the message at PATH and records the try in it; "" once woken, else why not.
    SHOWN as in `wake_lead`."""
    why = wake_lead(c, whom, str(message["id"]), str(message["text"]), str(message["by"]), shown=shown)
    if why == "no cmux here":
        return why  # nothing to retry outside cmux
    record = {k: v for k, v in message.items() if k not in ("announced", "unannounced")}
    record["unannounced" if why else "announced"] = {"surface": recorded_lead(c.name), "at": stamp(), "why": why}
    with contextlib.suppress(OSError):
        if path.exists():
            atomic_write(path, json.dumps(record, indent=2) + "\n")
    return why


def settled(c: Campaign, m: Json) -> str:
    """Why a message the tool left has closed itself, or "": the quests it announced started; or the
    other campaign's quest whose start it reported landed or dropped, or ours named all order after it."""
    s = m.get("settles") or {}
    if s.get("todo"):
        current = str((todo_mail(c).get(c.ident) or {}).get("token", ""))
        if current != s["todo"]:
            return "a newer to-do replaced it" if current else "its to-do is done"
    if s.get("start") and all(c.quests.get(k, {}).get("status") not in ("planned", "blocked") for k in s["start"]):
        return "its quests started"
    if s.get("quest"):
        q = foreign(s["quest"])
        if q is not None and q.get("status") in ("landed", "dropped"):
            return f"{s['quest']} {q['status']}"
        mine = [c.quests[k] for k in s.get("ours", []) if k in c.quests]
        if mine and all(s["quest"] in x["after"] or x["status"] in ("landed", "dropped") for x in mine):
            return f"ordered --after {s['quest']}"
    return ""


def todo_mail_file(c: Campaign) -> Path:
    """What the worker mailed of each campaign's to-do, and when, in the home's .git (`mail_todo`)."""
    return Path(common_dir(c.home)) / "campaign-todo-mail.json"


def todo_mail(c: Campaign) -> Json:
    """The to-do mail record of the home: campaign ident -> its last look, message and items."""
    with contextlib.suppress(OSError, CampaignError):
        return read_json(todo_mail_file(c)) or {}
    return {}


@contextlib.contextmanager
def sending(home: Path, name: str, wait: float | None = None) -> Generator[Campaign, None, None]:
    """Campaign NAME, found from HOME, loaded where its records are now under that place's move gate, shared
    with every other send (`state.housed`): the one way to a send, so no sender loads its target before the
    gate. Only `campaign migrate` and its undo hold the gate alone, while the records and the mail move: a
    send waits for no writer, and for a move as long as it lasts, since a move waits on nothing. A loop asks
    with WAIT 0 instead: `Busy` during a move, before it recorded anything, and its next tick sends."""
    from .campaign import Campaign  # noqa: PLC0415  # campaign.py is below this module (docs/source-layout.md)

    with housed(home, name, send=True, wait=wait) as place:
        yield Campaign(*place)


def mailbox(c: Campaign, pid: str) -> Path:
    """Where messages for a quest ("" for the campaign's lead) wait, in the home's .git: any
    agent on the machine can leave one there (`sending`) without being the campaign's one writer."""
    common = common_dir(c.home)
    if not common:
        die(f"{c.home} is not a git checkout")
    return Path(common) / "campaign-mail" / c.state["campaign"] / (pid or "@")


IDS = "ids.json"  # beside a campaign's mailboxes: the highest id `fresh_id` gave in each, by its folder name


def number(mid: object) -> int:
    """N of a message id msg-N; 0 for anything else."""
    n = str(mid).partition("-")[2]
    return int(n) if n.isdigit() else 0


def fresh_id(c: Campaign, pid: str) -> str:
    """The one allocator of message ids, for a quest's ("" the lead's) mailbox: above every id it gave there,
    every message open in it, and every one closed in C's record as C holds it and as written now, taken under
    the lock of the campaign's mail. The files are listed before the state is read, since a close writes the
    state before it removes the file: no id names two messages, even when the caller loaded C before a close."""
    folder = mailbox(c, pid)
    folder.mkdir(parents=True, exist_ok=True)
    lock = os.open(folder.parent, os.O_RDONLY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        held = [number(f.stem) for f in folder.glob("*-*.json")]
        written = read_json(c.path) or {}
        records = [c.state, written] if not pid else [c.quests.get(pid) or {}, written.get("quests", {}).get(pid) or {}]
        closed = [number(m.get("id")) for r in records for m in r.get("messages", [])]
        given = read_json(folder.parent / IDS) or {}
        last = given.get(folder.name, 0)
        if not isinstance(last, int):
            die(f"{folder.parent / IDS}: {folder.name}'s last id is not a number: {last!r}")
        n = 1 + max([last, *held, *closed])
        write_json(folder.parent / IDS, {**given, folder.name: n})
        return f"msg-{n}"
    finally:
        os.close(lock)


def put(c: Campaign, pid: str, text: str, by: str, origin: str = "", **extra: Any) -> tuple[Path, Json]:
    """Writes a message for a quest ("" for the lead) under a fresh id (`fresh_id`): its file and the message.
    The caller holds C's gate (`sending`, or the move itself), and `deliver`s it once it let go. EXTRA holds
    what closes a message the tool leaves by itself (`settled`)."""
    folder = mailbox(c, pid)
    tmp = folder / f".message.{os.getpid()}.tmp"
    while True:  # a file no allocation gave, an older tool's, sends this one to the next id
        mid = fresh_id(c, pid)
        message = {"id": mid, "at": stamp(), "by": by, "text": text, **({"origin": origin} if origin else {})}
        message.update(extra)
        tmp.write_text(json.dumps(message, indent=2) + "\n")
        try:
            os.link(tmp, folder / f"{mid}.json")
            return folder / f"{mid}.json", message
        except FileExistsError:
            continue
        finally:
            tmp.unlink(missing_ok=True)


def deliver(c: Campaign, path: Path, message: Json, pid: str, *, shown: bool = False) -> str:
    """Tells the owner of the message for PID ("" for the lead) that `put` left at PATH, and wakes its reader
    (`announce`, SHOWN as there), once the send let go of its gate: "" once woken, else why not."""
    notify(f"Message for {pid or c.name}", f"{message['by']}: {message['text']}"[:200])
    return announce(c, path, message, pid or "the lead", shown=shown)


def leave_message(
    c: Campaign,
    pid: str,
    text: str,
    by: str,
    origin: str = "",
    *,
    shown: bool = False,
    wait: float | None = None,
    **extra: Any,
) -> str:
    """Leaves a message for a quest ("" for the lead) of C, a campaign the caller holds, under a fresh id
    (`put` under `sending`, WAIT as there), and `deliver`s it; its id."""
    with sending(c.home, c.name, wait) as here:
        path, message = put(here, pid, text, by, origin, **extra)
    deliver(here, path, message, pid, shown=shown)
    return str(message["id"])


def inbox(c: Campaign, pid: str, settled_too: bool = False) -> list[Json]:
    """The open messages for a quest ("" for the lead), oldest first; a lead's message the tool left
    is closed once `settled`."""
    found: list[Json] = []
    folder = mailbox(c, pid)
    for f in folder.glob("*-*.json") if folder.is_dir() else []:
        with contextlib.suppress(CampaignError):
            message = read_json(f)
            if message and (settled_too or pid or not settled(c, message)):
                found.append(message)
    return sorted(found, key=lambda n: number(n["id"]))


def same(a: Json, b: Json) -> bool:
    """Whether two records are one message: a message is its id, time and sender."""
    return all(a.get(k) == b.get(k) for k in ("id", "at", "by"))


def recorded(record: Json, m: Json) -> bool:
    """Whether RECORD's closed messages hold message M already: its file is a close's leftover."""
    return any(same(e, m) for e in record.get("messages") or [])


def settle_mail(c: Campaign) -> list[Path]:
    """Records the lead's messages that closed themselves (`settled`) in the state, and moves each id that
    names two messages (`renumber`), saying what moved; returns the files to remove once the state is
    written. A file the state records already (a save that died before its removal) is only removed."""
    gone = c.closing
    c.closing = []
    for m in inbox(c, "", settled_too=True):
        if (f := mailbox(c, "") / f"{m['id']}.json") not in gone and (why := settled(c, m)):
            kept = {k: m[k] for k in ("id", "at", "by")} if "todo" in (m.get("settles") or {}) else m
            if not recorded(c.state, m):
                c.state.setdefault("messages", []).append({**kept, "closed": why})  # a to-do's id, not its text
            gone.append(f)
    for line in renumber(c):
        print(f"campaign: {line}", file=sys.stderr)
    return gone


def renumber(c: Campaign) -> list[str]:
    """Gives each message of a record an id of its own. One message recorded twice (`same`) keeps one record.
    Of distinct messages one id names, a closed one keeps it, since a reader acted on it by that id: an open
    one moves to a fresh id (`fresh_id`), and of closed ones the later by `at`; the moved one keeps its old
    id as `was`. An open file its record holds (`recorded`) is a close's leftover, never moved. What changed,
    as "WHOM: msg-N (AT, BY) is now msg-M"; nothing once no id repeats."""
    moved: list[str] = []
    root = mailbox(c, "").parent
    boxes = {d.name for d in root.iterdir() if d.is_dir()} if root.is_dir() else set()
    for pid, record in [("", c.state), *c.quests.items()]:
        entries: list[Json] = record.get("messages") or []
        if not entries:  # open files alone never repeat an id: one file per id
            continue
        whom = pid or "the lead"
        kept: list[Json] = []
        for m in entries:
            if any(same(m, k) for k in kept):
                moved.append(
                    f"{whom}: {m.get('id')} ({m.get('at', '')}, {m.get('by', '')}) was recorded twice: one record kept"
                )
            else:
                kept.append(m)
        entries[:] = kept
        closed = collections.Counter(str(m.get("id")) for m in entries)
        folder = root / (pid or "@")
        opened = [f for f in folder.glob("*-*.json") if f.stem in closed] if (pid or "@") in boxes else []
        moving: list[tuple[str, Json, Path | None]] = []
        for old in (k for k, n in closed.items() if n > 1):
            twins = sorted((str(m.get("at", "")), i) for i, m in enumerate(entries) if str(m.get("id")) == old)
            moving += [(old, entries[i], None) for _, i in twins[1:]]
        for f in sorted(opened):
            m = read_json(f)
            if m and not recorded(record, m):
                moving.append((f.stem, m, f))
        for old, m, f in moving:
            new = fresh_id(c, pid)
            m.update(id=new, was=old)
            if f is not None:  # an open message: its file goes under the new id
                atomic_write(f.with_name(f"{new}.json"), json.dumps(m, indent=2) + "\n")
                f.unlink()
            moved.append(f"{whom}: {old} ({m.get('at', '')}, {m.get('by', '')}) is now {new}")
    return moved


def open_message(c: Campaign, pid: str, mid: str) -> Json:
    """The open message MID of a quest ("" the lead), for the lead to close. An id a closed message that is
    not this one holds too is refused, naming both, since a close would have to guess which the lead meant:
    the state is saved first, which moves the open one to a fresh id (`renumber`), and the refusal names it.
    A file its record holds already is returned: closing it only removes the leftover."""
    whom = pid or "the lead"
    record = c.quest(pid) if pid else c.state
    message = next((m for m in inbox(c, pid) if m["id"] == mid), None)
    if message is None:
        die(f"{whom} has no open message {mid}")
    if recorded(record, message):
        return message
    twins = [m for m in record.get("messages", []) if m.get("id") == mid]
    if twins:
        c.save(f"campaign: renumber the messages whose ids repeat for {whom}")
        now = next((m["id"] for m in inbox(c, pid) if m.get("was") == mid and same({**m, "id": mid}, message)), "")
        both = "; ".join(
            f"{m.get('at', '')} by {m.get('by', '')}: {str(m.get('text', ''))[:60]}" for m in [*twins, message]
        )
        then = f"{mid} keeps the closed one; the open one is now {now}" if now else "the open one did not move"
        die(f"{mid} names {len(twins) + 1} messages for {whom} ({both}); nothing closed: {then}")
    return message


def answered(message: Json, journals: Collection[str]) -> bool:
    """Whether a journal names the message by its id."""
    return any(re.search(rf"\b{re.escape(str(message['id']))}\b", j) for j in journals)


def outbox_ref(name: str) -> str:
    """A campaign's outbox: a ref of its own in its home, published under the same name."""
    return f"refs/campaign/outbox/{name}"


def peers(c: Campaign) -> dict[str, str]:
    """The campaigns on other machines this one exchanges messages with: name -> where its outbox is."""
    return dict(x.split("=", 1) for x in c.state.get("peers", []) if "=" in x)


def queue_message(c: Campaign, peer: str, pid: str, text: str, by: str, *, uid: str = "") -> str:
    """Adds a message for a quest ("" for the lead) of PEER, a campaign on another machine, to C's outbox (a
    ref of its own, never main) under UID, unless the outbox holds that UID; the UID. The caller holds C's
    gate (`sending`) and pushes the outbox once it let go (`push_outbox`): one that can't be pushed now goes
    with the next push."""
    uid = uid or f"{c.name}-{secrets.token_hex(4)}"
    message = {"uid": uid, "from": c.name, "quest": pid, "at": stamp(), "by": by, "text": text}
    blob = subprocess.run(
        ["git", "-C", str(c.home), "hash-object", "-w", "--stdin"],
        input=json.dumps(message, indent=2) + "\n",
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    index = Path(git(c.home, "rev-parse", "--path-format=absolute", "--git-dir")) / f"outbox.{os.getpid()}.index"
    env = {**os.environ, "GIT_INDEX_FILE": str(index)}

    def plumb(*args: str) -> str:
        cmd = ["git", "-C", str(c.home), *args]
        return subprocess.run(cmd, env=env, capture_output=True, text=True, check=True).stdout.strip()

    for _ in range(5):  # another agent may add a message at the same moment
        parent = git(c.home, "rev-parse", "--verify", "--quiet", outbox_ref(c.name), check=False)
        if parent and git_ok(c.home, "cat-file", "-e", f"{parent}:{peer}/{uid}.json"):
            return uid
        try:
            plumb("read-tree", *([parent] if parent else ["--empty"]))
            plumb("update-index", "--add", "--cacheinfo", f"100644,{blob},{peer}/{uid}.json")
            parents = ["-p", parent] if parent else []
            commit = plumb("commit-tree", plumb("write-tree"), *parents, "-m", f"campaign: message for {peer}")
        finally:
            index.unlink(missing_ok=True)
        if git_ok(c.home, "update-ref", outbox_ref(c.name), commit, parent or "0" * 40):
            return uid
    die("the outbox kept changing under this message; try again")


def push_outbox(c: Campaign) -> bool:
    """Publishes this campaign's outbox where its peers fetch it ($outbox remote, default origin)."""
    if not git_ok(c.home, "rev-parse", "--verify", "--quiet", outbox_ref(c.name)):
        return True
    remote = c.state.get("outbox") or "origin"
    ok = git_ok(c.home, "push", "--quiet", remote, f"{outbox_ref(c.name)}:{outbox_ref(c.name)}")
    if not ok:
        print(
            f"campaign: the outbox could not be pushed to {remote}; the next message or wait retries", file=sys.stderr
        )
    return ok


def fetch_peers(c: Campaign, wait: float | None = None) -> list[str]:
    """Fetches each peer's outbox and leaves the messages it holds for this campaign; their ids. The
    ledger of what was imported is read and written with the messages, in one send (`sending`, WAIT as
    there); the owner and the lead hear of them once it is done."""
    cache = c.home  # where the fetch keeps the peers' refs: any repository does
    fetched = [
        name
        for name, where in peers(c).items()
        if git_ok(cache, "fetch", "--quiet", "--no-tags", where, f"+{outbox_ref(name)}:refs/campaign/peer/{name}")
    ]
    left: list[tuple[str, Path, Json]] = []
    with sending(c.home, c.name, wait) as here:
        c = here
        imported = mailbox(c, "").parent / "imported.json"
        seen: set[str] = set(((read_json(imported) if imported.exists() else None) or {}).get("uids", []))
        for name in fetched:
            local = f"refs/campaign/peer/{name}"
            for path in git(cache, "ls-tree", "-r", "--name-only", local, "--", f"{c.name}/", check=False).splitlines():
                with contextlib.suppress(ValueError, CampaignError):
                    message = json.loads(git(cache, "show", f"{local}:{path}"))
                    if message["uid"] in seen:
                        continue
                    pid = message.get("quest", "")
                    open_quest = pid in c.quests and c.quests[pid]["status"] not in ("landed", "dropped")
                    text = message["text"] if open_quest or not pid else f"for {pid}: {message['text']}"
                    to = pid if open_quest else ""
                    left.append((to, *put(c, to, text, f"{message['from']}: {message['by']}", message["uid"])))
                    seen.add(message["uid"])
        if left:
            write_json(imported, {"uids": sorted(seen)})
    for to, path, message in left:
        deliver(c, path, message, to)
    return [str(message["id"]) for _, _, message in left]
