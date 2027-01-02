"""Messages: mailboxes for quests and leads, waking a lead in cmux, and outboxes between machines."""

from __future__ import annotations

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
from typing import TYPE_CHECKING, Any, NamedTuple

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
    """Whether two entries, each a closed record or an open file, hold one message: a message is its time, its
    sender and its id, or the id a move took from it (`was`: the other entry may be from before the move)."""
    if (a.get("at"), a.get("by")) != (b.get("at"), b.get("by")):
        return False
    x, y = str(a.get("id")), str(b.get("id"))
    return x == y or x == b.get("was") or y == a.get("was")


class Message(NamedTuple):
    """One message of a mailbox, as `messages` groups it: its closed records in the state (the first stays;
    another is the same message recorded twice) and the open files that hold it."""

    records: list[Json]
    files: list[tuple[Path, Json]]

    @property
    def entries(self) -> list[Json]:
        return [*self.records, *(m for _, m in self.files)]

    @property
    def file(self) -> tuple[Path, Json]:
        """Its newest file: the one under the id no other of its files had before a move."""
        before = {m.get("was") for _, m in self.files}
        return next((f for f in self.files if f[1].get("id") not in before), self.files[0])

    @property
    def body(self) -> Json:
        """The message as it stands: its closed record, else its newest file."""
        return self.records[0] if self.records else self.file[1]


def messages(c: Campaign, pid: str, strays: list[str] | None = None) -> list[Message]:
    """Every message of a quest ("" the lead), closed or open: each closed record of the state, then each file
    of the mailbox, joins the message it holds (`same`) or starts one. The one reading of records against files:
    the save's pass (`settle_mail`) and the close's lookup (`open_message`) decide on this and nothing else.
    An entry with no message id (`number`) is no message: it is left out, and named in STRAYS."""
    whom = pid or "the lead"
    record = c.state if not pid else c.quests.get(pid) or {}
    folder = mailbox(c, pid)
    entries: list[tuple[Path | None, Json]] = [(None, e) for e in record.get("messages") or []]
    for f in sorted(folder.glob("*-*.json"), key=lambda f: number(f.stem)) if folder.is_dir() else []:
        with contextlib.suppress(CampaignError):
            if (m := read_json(f)) is not None:
                entries.append((f, m))
    found: list[Message] = []
    near: dict[tuple[str, str], list[Message]] = {}  # by time and sender: the few messages an entry may be
    for path, e in entries:
        if not (isinstance(e, dict) and number(e.get("id"))):
            if strays is not None:
                strays.append(f"{path or f'a closed record of {whom}'} holds no message id ({str(e)[:60]})")
            continue
        beside = near.setdefault((str(e.get("at")), str(e.get("by"))), [])
        m = next((m for m in beside if any(same(e, x) for x in m.entries)), None)
        if m is None:
            m = Message([], [])
            beside.append(m)
            found.append(m)
        if path is None:
            m.records.append(e)
        else:
            m.files.append((path, e))
    return found


def renumber(c: Campaign, pid: str, held: list[Message]) -> list[str]:
    """Gives each of HELD, the messages of a quest ("" the lead), an id of its own. Of the messages one id names,
    a closed one keeps it before an open one, since a reader acted on it by that id, and of those the earlier by
    `at`; each other takes a fresh id (`fresh_id`) and keeps the old one as `was`. Only the entries in memory
    change: the files follow in `settle_mail`. What moved, as "WHOM: msg-N (AT, BY) is now msg-M"."""
    moved: list[str] = []
    named: dict[str, list[Message]] = {}
    for m in held:
        named.setdefault(str(m.body.get("id")), []).append(m)
    for old, twins in named.items():
        if len(twins) == 1:
            continue
        for m in sorted(twins, key=lambda m: (not m.records, str(m.body.get("at", ""))))[1:]:
            new = fresh_id(c, pid)
            m.body.update(id=new, was=old)
            moved.append(f"{pid or 'the lead'}: {old} ({m.body.get('at', '')}, {m.body.get('by', '')}) is now {new}")
    return moved


def settle_mail(c: Campaign) -> list[Path]:
    """The one pass over a campaign's messages, at each save. It groups them (`messages`), gives each an id of
    its own (`renumber`), keeps one record of a message recorded twice, and records the lead's that closed
    themselves (`settled`). Then the files follow: an open message's file is the one its id names, and any other
    file of it is removed; a closed message's files are returned, for the save to remove once the state is
    written. It says what moved and what was recorded twice; nothing once each message has one id and one place."""
    gone = c.closing
    c.closing = []
    for pid, record in [("", c.state), *c.quests.items()]:
        if pid and not record.get("messages"):  # files alone never share an id: a mailbox names each by its id
            continue
        whom = pid or "the lead"
        strays: list[str] = []
        held = messages(c, pid, strays)
        said = renumber(c, pid, held) + [f"{stray}: not read as a message, left as it is" for stray in strays]
        twice = {id(e): e for m in held for e in m.records[1:]}
        if twice:
            record["messages"][:] = [e for e in record["messages"] if id(e) not in twice]
            said += [
                f"{whom}: {e.get('id')} ({e.get('at', '')}, {e.get('by', '')}) was recorded twice: one record kept"
                for e in twice.values()
            ]
        folder = mailbox(c, pid)
        homes: set[Path] = set()
        for m in held:
            if not pid and not m.records and (why := settled(c, m.body)):
                todo = "todo" in (m.body.get("settles") or {})  # a to-do's id, not its text
                kept = {k: v for k, v in m.body.items() if k in ("id", "at", "by", "was")} if todo else m.body
                m.records.append({**kept, "closed": why})
                record.setdefault("messages", []).append(m.records[0])
            if not m.records:
                path, body = m.file
                home = folder / f"{body.get('id')}.json"
                homes.add(home)
                if path != home:  # it moved: its file goes under its id
                    atomic_write(home, json.dumps(body, indent=2) + "\n")
        for m in held:
            for f, _ in m.files:
                if f in homes:
                    continue
                if m.records:
                    gone.append(f)
                else:
                    f.unlink(missing_ok=True)
        for line in said:
            print(f"campaign: {line}", file=sys.stderr)
    return list(dict.fromkeys(gone))


def open_message(c: Campaign, pid: str, mid: str) -> Message:
    """The open message MID of a quest ("" the lead), for the lead to close, as `messages` groups it. One with a
    record already is a close that died before it removed the file: closing it only removes that. An id that
    names another message too is refused, naming each, since a close would have to guess which the lead meant:
    the state is saved first, which gives each an id of its own (`settle_mail`), and the refusal says which."""
    whom = pid or "the lead"
    held = messages(c, pid)
    waiting = [m for m in held if m.files and (pid or not settled(c, m.file[1]))]
    named = [m for m in held if any(str(e.get("id")) == mid for e in m.entries)]
    found = next((m for m in waiting if any(e.get("id") == mid for _, e in m.files)), None)
    if found is None:
        now = [str(m.body.get("id")) for m in waiting if not m.records and m.body.get("was") == mid]
        die(f"{whom} has no open message {mid}" + (f"; the one that was {mid} is now {', '.join(now)}" if now else ""))
    if len(named) > 1:
        before = [(dict(m.body), "closed" if m.records else "open", bool(m.records and m.files)) for m in named]
        c.save(f"campaign: renumber the messages whose ids repeat for {whom}")
        after = messages(c, pid)
        both: list[str] = []
        then: list[str] = []
        for b, kind, left in before:
            now = next((str(m.body.get("id")) for m in after if any(same(b, e) for e in m.entries)), mid)
            both.append(f"{b.get('at', '')} by {b.get('by', '')}: {str(b.get('text', ''))[:60]}")
            fate = f"{mid} keeps the {kind} one" if now == mid else f"the {kind} one is now {now}"
            then.append(fate + (", and its file, left behind, is removed" if left else ""))
        die(f"{mid} names {len(named)} messages for {whom} ({'; '.join(both)}); nothing closed: {'; '.join(then)}")
    return found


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
