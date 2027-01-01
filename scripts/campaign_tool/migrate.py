"""`campaign migrate`: moves a campaign's records from its code repository's main into a sibling records
repository, `<Repo>-campaign`, with their history. States and steps: references/host.md, "Where the records live".

The copy gets its marker in one commit: state.json gains `ident` (the old directory: jobs, tags and waits keep
naming it), `code`, `migrated` (`marker`), each quest of the code repository names it as `../<Repo>`, each
in-flight journal's `journal` names its worktree in `DIR-wt`; `migrated-commits.txt` maps old commits to copies.
The copy is built at `DIR.migrating` and renamed with the marker: a DIR without it is never this command's.

The marker's `step` is the one record of how far a move or its undo went; the registry, the code's pointer and
the worktrees' pins are written again on every pass, never read for it."""

from __future__ import annotations

import argparse
import contextlib
import os
import shutil
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

from .core import META, Json, die, git, git_ok, read_json, read_object, registered, write_json
from .journals import journal_worktree
from .mail import outbox_ref, put
from .repo import GATE, LOCK, common_dir, file_at, has_ref, locked, main_branch, main_checkout, toplevel
from .state import campaigns_in, pin, read_pointer, register, worktree_path, write_pointer, writes

if TYPE_CHECKING:
    from .campaign import Campaign

STOP = "CAMPAIGN_MIGRATE_STOP"  # copy, sweep or switch: ends the run after that step, as a crash there would
SAVED = "refs/campaign/migrated/heads/"  # an in-flight quest's journal branch the code repository no longer serves
MAIL = "campaign-mail"  # a home's machine files, in its common git directory: its messages and peer-import ledger,
LEDGERS = ("campaign-todo-mail.json", "campaign-seen.json")  # and each campaign's to-do mail and seen events, by ident


def campaign_of(home: Path, name: str) -> Campaign:
    from .campaign import Campaign  # noqa: PLC0415  # campaign.py imports the modules this one does

    return Campaign(home, name)


def marker(home: Path, meta: str, code: Path) -> Json | None:
    """The migration's record in HOME's state.json when it moved CODE's records and was not undone: `from`,
    `main` and `tree` (the copy's source), `step` (copied, switched; undoing, returned), `flying` (the journals
    in flight at the copy, as `flying` gives them), `moving` (those of them not moved yet) and, in an undo,
    `back` (those not put back yet): each name leaves its list as its step completes."""
    state = read_json(home / meta / "state.json") if (home / ".git").exists() else None
    moved = (state or {}).get("migrated")
    ours = isinstance(moved, dict) and moved.get("from") == str(code) and moved.get("step") != "undone"
    return moved if ours else None


def tree(repo: Path, rev: str, path: str) -> str:
    return git(repo, "rev-parse", "--verify", "--quiet", f"{rev}:{path}", check=False)


def cmd_migrate(a: argparse.Namespace) -> int:
    code = main_checkout(toplevel(Path.cwd()))
    pointed, found = read_pointer(Path(common_dir(code))), campaigns_in(code)
    one = [*found][:1] if len(found) == 1 else [*pointed][:1] if len(pointed) == 1 and not found else []
    name = os.environ.get("CAMPAIGN") or (one[0] if one else "")
    if not name:
        die(f"{code} holds campaigns {', '.join([*found, *pointed]) or 'none'}: pass --campaign NAME")
    home = Path(os.path.abspath(a.to)) if a.to else pointed.get(name) or code.parent / f"{code.name}-campaign"
    if home.parent != code.parent or home == code:
        die(f"{home} is not a sibling of {code}: the records' relative paths hold only beside the code")
    with contextlib.ExitStack() as held:
        while True:  # each place's writer lock, the records home's first; then each one's move gate
            places = [home, code] if (home / ".git").is_dir() else [code]
            for repo in places:
                held.enter_context(locked(repo))
            if (home in places) == (home / ".git").is_dir():
                break
            held.close()  # another run made or removed the home while this one waited: in order again
        for repo in places:
            held.enter_context(locked(repo, name=GATE))
        return undo(code, home, name) if a.undo else migrate(code, home, name, a.dry_run, held)


def migrate(code: Path, home: Path, name: str, dry: bool, held: contextlib.ExitStack) -> int:
    meta, main = f"{META}/{name}", main_branch(code)
    tracked = bool(tree(code, main, meta))
    mark = marker(home, meta, code)
    if mark is None:
        if not tracked:
            there = registered().get(name)
            if there and there.parents[1] != code:
                print(f"{name}: records already apart in {there.parents[1]}: nothing to move")
                return 0
            die(f"{code}'s {main} holds no campaign {name}")
        c = campaign_of(code, name)
        if c.apart or (c.quests and not any(c.in_home(c.repo(p)) for p in c.quests.values())):
            print(f"{name}: records already apart: {code} holds no quest's code")
            return 0
        refused = [*unready(code, main, meta), *journal_dirt(code, c.state, meta, flying(c))]
        if home.exists():
            refused.append(f"{home} exists and holds no copy of {code}'s records: move it away")
        if refused:
            die(f"{name} cannot move:\n  " + "\n  ".join(refused))
        if dry:
            count = git(code, "rev-list", "--count", main, "--", meta)
            print(
                f"would copy {count} commits of {meta} into {home}, point {name} there, move {len(flying(c))} "
                f"in-flight journals to {home.name}-wt, and commit the removal of {meta} on {main}"
            )
            return 0
        mark = copy(c, home, main, held)
        if os.environ.get(STOP) == "copy":
            return 0
    elif mark["step"] not in ("copied", "switched"):
        die(f"{name}'s records are on their way back to {code}: `campaign migrate --undo` finishes it")
    left: dict[str, Json] = {j: mark["flying"][j] for j in mark.get("moving", [])}
    if mark["step"] == "copied":  # M1: the records are still written in the code repository
        refused = [*unready(code, main, meta), *journal_dirt(code, campaign_of(code, name).state, meta, left)]
        again = changed_since(code, main, meta, mark)
        if again and not only_copy(home, meta):  # HOME holds records too: a journal is carried, main's are not
            again = False
            if tree(code, main, meta) != mark["tree"]:
                refused.append(f"{home} and {code}'s {main} both hold records written since the copy: move one away")
        if refused:
            die(f"{name} cannot move:\n  " + "\n  ".join(refused))
        if again and dry:
            print(f"would copy {meta} again into {home}: {main} changed it since the copy")
            return 0
        if again:
            shutil.rmtree(home)
            return migrate(code, home, name, dry, held)
        if dry:
            print(f"would point {name} at {home} and commit the removal of {meta} on {main}")
            return 0
    elif tracked or left:  # M2: work is left, and the checkouts may have changed since
        state = read_json(home / meta / "state.json") or {}
        refused = [*unready(code, main, meta, removing=True), *journal_dirt(code, state, meta, left, main)]
        if refused:
            die(f"{name} cannot move:\n  " + "\n  ".join(refused))
        if dry:
            sides = [j for j, f in left.items() if f["same"]]
            print(f"would commit the removal of {meta} in {len(sides)} quest worktrees and on {main}")
            return 0
    if not dry:
        c = campaign_of(home, name)
        if not switch(code, c, main):
            return 0
        if tracked:
            remove(code, meta, name, home)
        sweep(code, c)  # what a message in flight across the switch left since
    removed = git(code, "log", "-1", "--format=%H", main, "--", meta)
    print(f"{name}: migrated at {removed[:12]}; its records are in {home}")
    if not git_ok(home, "remote", "get-url", "origin"):
        print(f"  {home.name} has no origin: its landings push no record until `git -C {home} remote add origin URL`")
    return 0


def switch(code: Path, c: Campaign, main: str) -> bool:
    """The switch (M1 to M2), then each in-flight quest's move. The place flips before anything moves: the
    code's pointer and the registry, `switched` in the marker, each quest worktree's pin; then the machine
    files, then the journals. Every step is skipped or writes nothing once done, so a rerun after a crash
    completes it. False when $STOP ends the run."""
    mark = c.state["migrated"]
    fresh, stop = mark["step"] == "copied", os.environ.get(STOP)
    c.point()
    register(c.name, c.home)
    if fresh:
        mark["step"] = "switched"
        c.save(f"campaign: {c.name}'s records are written here from now on")
    flown, live = mark.get("flying", {}), flying(c)
    left: list[str] = [*mark.get("moving", [])]
    for jname in left:  # before the mail moves: a message from a quest's worktree finds the home
        if jname in live:
            pin((c.home / record(c.state, jname)["worktree"]).resolve(), c.name, c.home)
    sweep(code, c)
    if fresh and stop == "sweep":
        return False
    for jname in left:  # a quest cleaned up since the copy is never recreated
        move_journal(code, c, jname, flown[jname], jname in live)
    if fresh and stop == "switch":
        return False
    for jname in left:  # the quests' branches before main's removal, so none brings a record into the code
        if flown[jname]["same"] and jname in live:
            keep_base((c.home / record(c.state, jname)["worktree"]).resolve(), main, c, jname)
        mark["moving"].remove(jname)
        c.save(f"campaign: {jname} moved with {c.name}'s records")
    return True


def sweep(src: Path, c: Campaign) -> None:
    """Moves what campaign C keeps in SRC's common git directory to its home's: machine files and outbox."""
    move_machine(src, c)
    move_outbox(src, c.home, c.name)


def move_machine(src: Path, c: Campaign) -> None:
    """Moves campaign C's machine files from SRC's common git directory to its home's, where the tool reads
    them: its mail (the peer-import ledger with it) and its entries in LEDGERS. Nothing the home already holds
    is replaced and only what moved leaves SRC, so a rerun moves what is left."""
    old, new = Path(common_dir(src)), Path(common_dir(c.home))
    mail = old / MAIL / c.name
    for f in sorted(x for x in mail.rglob("*") if x.is_file()):
        to = new / MAIL / c.name / f.relative_to(mail)
        to.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.link(f, to)  # never over a message left in the home meanwhile
        except FileExistsError:
            ours, theirs = read_json(f) or {}, read_json(to) or {}
            if f.name == "imported.json":  # both imported: neither's messages come again
                write_json(to, {"uids": sorted({*ours.get("uids", []), *theirs.get("uids", [])})})
            elif ours != theirs:  # a message left since the switch took its id: this one gets the next
                pid = "" if to.parent.name == "@" else to.parent.name
                if f.parent.parent != mail or "text" not in ours or (pid and pid not in c.quests):
                    continue  # no message of a mailbox the home has: it stays
                rest = {k: v for k, v in ours.items() if k not in ("id", "by", "text", "origin")}
                put(c, pid, str(ours["text"]), str(ours["by"]), ours.get("origin", ""), **rest)  # under its gate
        f.unlink()
    for d in sorted((x for x in [*mail.rglob("*"), mail] if x.is_dir()), reverse=True):
        with contextlib.suppress(OSError):  # one that still holds a file stays
            d.rmdir()
    for ledger in LEDGERS:
        there = (read_json(old / ledger) if (old / ledger).exists() else None) or {}
        if c.ident in there:
            here = (read_json(new / ledger) if (new / ledger).exists() else None) or {}
            write_json(new / ledger, {c.ident: there.pop(c.ident), **here})
            write_json(old / ledger, there)


def move_outbox(src: Path, dst: Path, name: str) -> None:
    """Brings DST's outbox up to SRC's when it only adds to it: the messages campaign NAME sent from SRC since
    DST took it, never over what DST sent since."""
    ref = outbox_ref(name)
    theirs = git(src, "rev-parse", "--verify", "--quiet", ref, check=False)
    held = bool(theirs) and git_ok(dst, "cat-file", "-e", f"{theirs}^{{commit}}")
    if not theirs or not (held or git_ok(dst, "fetch", "-q", str(src), ref)):
        return
    ours = git(dst, "rev-parse", "--verify", "--quiet", ref, check=False)
    if not ours or git_ok(dst, "merge-base", "--is-ancestor", ours, theirs):
        git(dst, "update-ref", ref, theirs)


def carry(repo: Path, rev: str, home: Path, name: str, jname: str) -> None:
    """Commits the journal REV holds in the code repository REPO into its worktree in the records home HOME,
    when HOME's repository lacks that text: one committed in the code since the copy. Refuses, naming it,
    over an uncommitted journal there."""
    rel = f"{META}/{name}/journal/{jname}.md"
    found = read_object(repo, f"{rev}:{rel}")
    if not found or found[1] != "blob" or git_ok(home, "cat-file", "-e", found[0]):
        return
    jwt = worktree_path(home, name, jname)
    if git(jwt, "status", "--porcelain", "--", f"{META}/{name}"):
        die(f"{jname}'s journal has uncommitted changes in {jwt}, and one committed in {repo} since the copy")
    (jwt / rel).parent.mkdir(parents=True, exist_ok=True)
    (jwt / rel).write_bytes(found[2])
    git(jwt, "add", "--", rel)
    git(jwt, "commit", "-q", "-m", f"campaign: {jname}'s journal as ../{main_checkout(repo).name} held it", "--", rel)
    print(f"  {jname}: the journal committed in {repo} since the copy is now in {jwt}")


def keep_base(wt: Path, main: str, c: Campaign, jname: str) -> None:
    """Resets a quest branch's records to where it left main: they merge with main's removal as no change.
    The journal the branch held goes to the records home first (`carry`)."""
    base = git(wt, "merge-base", "HEAD", main)
    want = tree(wt, base, c.meta)
    if tree(wt, "HEAD", c.meta) == want:
        return
    tip = git(wt, "rev-parse", "HEAD")
    carry(wt, tip, c.home, c.name, jname)
    if git(wt, "write-tree", f"--prefix={c.meta}/", check=False) != want:  # not staged already, by a run that died
        git(wt, "rm", "-r", "-q", "--ignore-unmatch", "--", c.meta)
        if want:
            git(wt, "checkout", base, "--", c.meta)
    message = f"campaign: {c.name}'s records move to ../{c.home.name}; keep the base's"
    git(wt, "commit", "-q", "-m", message, "--", c.meta)
    below = git(wt, "rev-parse", "HEAD~1")
    if below != tip:  # its contributor committed while this ran
        carry(wt, below, c.home, c.name, jname)


def remove(repo: Path, meta: str, name: str, home: Path) -> None:
    git(repo, "rm", "-r", "-q", "--ignore-unmatch", "--", meta)
    git(repo, "commit", "-q", "-m", f"campaign: {name}'s records move to ../{home.name}", "--", meta)


def only_copy(home: Path, meta: str) -> bool:
    """Whether HOME is the copy as this command made it and nothing more: its main at the marker's commit,
    nothing uncommitted, no worktree of its own and no mail. Only then is it ever removed."""
    main = git(home, "rev-parse", "--abbrev-ref", "HEAD")
    made = git(home, "log", "-1", "--format=%H", main, "--", f"{meta}/migrated-commits.txt", check=False)
    return (
        bool(made)
        and made == git(home, "rev-parse", main)
        and not git(home, "status", "--porcelain")
        and len(git(home, "worktree", "list", "--porcelain").split("\n\n")) == 1
        and not (Path(common_dir(home)) / MAIL).exists()
    )


def flying(c: Campaign) -> dict[str, Json]:
    """Each quest and task with a worktree: journal name -> {branch, same (its code is in the home), journal}."""
    out: dict[str, Json] = {}
    for pid, p in sorted(c.quests.items()):
        if not writes(p):
            continue
        same = c.in_home(c.repo(p))
        records = [
            (pid, p),
            *((f"{pid}--{t}", r) for t, r in sorted(p.get("tasks", {}).items()) if not r.get("merged")),
        ]
        for jname, r in records:
            if r.get("branch") and r.get("worktree") and (c.home / r["worktree"]).exists():
                out[jname] = {"branch": r["branch"], "same": same, "journal": r.get("journal", "")}
    return out


def record(state: Json, jname: str) -> Json:
    pid, _, task = jname.partition("--")
    p = state["quests"][pid]
    return p["tasks"][task] if task else p


def journal_dirt(code: Path, state: Json, meta: str, flown: dict[str, Json], main: str = "") -> list[str]:
    """The journals of FLOWN with uncommitted changes where the code repository holds them (a quest's own
    worktree, or its journal's): the move would discard them. With MAIN, a quest worktree whose only change
    is `keep_base`'s own reset, staged by a run that died, has none."""
    out: list[str] = []
    for jname, f in flown.items():
        rel = record(state, jname).get("worktree") if f["same"] else f["journal"]
        where = (code / (rel or "")).resolve()
        if not rel or not where.exists() or not git(where, "status", "--porcelain", "--", meta):
            continue
        staged = git(where, "write-tree", f"--prefix={meta}/", check=False)
        ours = main and f["same"] and staged in ("", tree(where, git(where, "merge-base", "HEAD", main), meta))
        if not (ours and git_ok(where, "diff", "--quiet", "--", meta) and not loose(where, meta)):
            out.append(f"{jname}'s journal has uncommitted changes in {where}")
    return out


def loose(repo: Path, meta: str) -> list[str]:
    """The files under META the checkout holds and git does not track."""
    return git(repo, "ls-files", "--others", "--exclude-standard", "--", meta).splitlines()


def unready(code: Path, main: str, meta: str, removing: bool = False) -> list[str]:
    """Why the code's main checkout cannot give up its records now: every run with work left asks. REMOVING
    (M2): records already deleted there are the removal a run that died left, and `remove` commits them."""
    out: list[str] = []
    branch = git(code, "symbolic-ref", "--quiet", "--short", "HEAD", check=False)
    if branch != main:
        out.append(f"{code} is on {branch or 'a detached HEAD'}, not {main}")
    dirty = git(code, "diff", "--name-only", "HEAD").splitlines()
    if removing:
        gone = set(git(code, "diff", "--name-only", "--diff-filter=D", "HEAD", "--", meta).splitlines())
        dirty = [x for x in dirty if x not in gone]
    if dirty:
        out.append(f"{code} has uncommitted changes: {', '.join(dirty[:8])}")
    untracked = loose(code, meta)
    if untracked:  # the copy takes what main tracks
        out.append(f"{code} has untracked records: {', '.join(untracked[:8])}: commit or remove them")
    return out


def changed_since(code: Path, main: str, meta: str, mark: Json) -> bool:
    """Whether main or an in-flight branch changed the records since the copy."""
    heads = {main: mark["tree"], **{f["branch"]: f["tree"] for f in mark.get("flying", {}).values()}}
    return any(tree(code, ref, meta) != want for ref, want in heads.items() if has_ref(code, ref))


def copy(c: Campaign, home: Path, main: str, held: contextlib.ExitStack) -> Json:
    """Copies the history of C's records on MAIN and on each in-flight branch into a new repository, verifies
    it, commits the marker, and only then puts it at HOME: a HOME without the marker is never this command's.
    HELD takes the copy's lock and gate before it is there: no command finds a HOME this run does not hold."""
    code, name, meta = c.home, c.name, c.meta
    work = home.with_name(f"{home.name}.migrating")
    if work.exists():
        shutil.rmtree(work)
    git(code, "init", "-q", "-b", "main", str(work))
    alternates = work / ".git" / "objects" / "info" / "alternates"
    alternates.write_text(f"{Path(common_dir(code)) / 'objects'}\n")  # borrowed for the copy only
    head = git(code, "rev-parse", main)
    flown = flying(c)
    refs = [f"refs/heads/{main}", *sorted({f"refs/heads/{f['branch']}" for f in flown.values()})]
    old, new = work / ".git" / "migrate-old-marks", work / ".git" / "migrate-marks"
    exported = subprocess.Popen(
        ["git", "-C", str(code), "fast-export", "--no-data", f"--export-marks={old}", *refs, "--", meta],
        stdout=subprocess.PIPE,
    )
    imported = subprocess.run(
        ["git", "-C", str(work), "fast-import", "--quiet", "--force", f"--export-marks={new}"], stdin=exported.stdout
    )
    if exported.wait() or imported.returncode:
        die(f"copying {meta} from {code} failed; nothing moved")
    olds, news = marks(old), marks(new)
    mapped = {olds[m]: sha for m, sha in news.items() if m in olds}
    for f in flown.values():  # each branch at the copy of its last commit touching the records
        last = git(code, "rev-list", "-1", f"refs/heads/{f['branch']}", "--", meta)
        if last in mapped:
            git(work, "update-ref", f"refs/heads/{f['branch']}", mapped[last])
        f["tree"] = tree(code, f["branch"], meta)
    if main != "main":
        git(work, "branch", "-q", "-M", main, "main")
    git(work, "reset", "-q", "--hard", "main")
    move_outbox(code, work, name)
    git(work, "repack", "-a", "-d", "-q")
    alternates.unlink()
    git(work, "fsck", "--connectivity-only", "--no-progress")
    want, got = tree(code, head, meta), tree(work, "main", meta)
    count, copied = git(code, "rev-list", "--count", head, "--", meta), git(work, "rev-list", "--count", "main")
    off = [f["branch"] for f in flown.values() if tree(work, f["branch"], meta) != f["tree"]]
    if want != got or count != copied or off:
        shutil.rmtree(work)
        die(
            f"the copy of {meta} differs (tree {got[:12]} for {want[:12]}, {copied} commits for {count}"
            f"{', branches ' + ', '.join(off) if off else ''}); nothing moved"
        )
    state = read_json(work / meta / "state.json") or {}
    state.setdefault("ident", str(code / meta))  # jobs, tags and waits keep naming it as before
    state["code"] = f"../{code.name}"
    for pid, p in state.get("quests", {}).items():
        if c.in_home(c.repo(c.quests[pid])):
            p["repo"] = state["code"]
    for jname in flown:  # every in-flight journal now lives in a worktree of the records home
        record(state, jname)["journal"] = os.path.relpath(worktree_path(home, name, jname), home)
    mark: Json = {"from": str(code), "main": head, "tree": want, "step": "copied"}
    if flown:
        mark.update(flying=flown, moving=sorted(flown))
    state["migrated"] = mark
    write_json(work / meta / "state.json", state)
    (work / meta / "migrated-commits.txt").write_text("".join(f"{x} {y}\n" for x, y in sorted(mapped.items())))
    git(work, "add", "--", meta)
    git(work, "commit", "-q", "-m", f"campaign: {name}'s records move here from {code.name} at {head[:12]}")
    for lock in (LOCK, GATE):
        held.enter_context(locked(work, name=lock))
    os.rename(work, home)
    return mark


def move_journal(code: Path, c: Campaign, jname: str, f: Json, live: bool) -> None:
    """An in-flight journal gets its worktree in the records home (LIVE: its quest still has its own). A
    journal worktree of the code repository goes, what its branch held since the copy carried first, and
    its branch is kept under SAVED."""
    if live and not worktree_path(c.home, c.name, jname).exists():
        journal_worktree(c, jname, f["branch"])
    if f["same"]:
        return
    old = (code / f["journal"]).resolve() if f["journal"] else None
    if old and old.exists():
        git(code, "worktree", "remove", str(old))  # git refuses one with uncommitted changes
    if has_ref(code, f"refs/heads/{f['branch']}"):
        if live:
            carry(code, f"refs/heads/{f['branch']}", c.home, c.name, jname)
        git(code, "update-ref", f"{SAVED}{f['branch']}", f"refs/heads/{f['branch']}")
        git(code, "branch", "-q", "-D", f["branch"])


def stamp(home: Path, meta: str, mark: Json, message: str) -> None:
    """Commits MARK as HOME's migration record, for an undo: from `undoing` on no `Campaign` opens HOME."""
    state = read_json(home / meta / "state.json") or {}
    state["migrated"] = mark
    write_json(home / meta / "state.json", state)
    git(home, "commit", "-q", "-m", message, "--", f"{meta}/state.json")


def undo(code: Path, home: Path, name: str) -> int:
    """Puts the records back on main as they are now in HOME, and the campaign, its quests' worktrees and
    their journals back in the code repository. HOME keeps its history, marked undone. The marker orders it:
    `undoing` (HOME is a copy from here, main takes the records), `returned` (the place flips back, the
    machine files and each journal of `back` return), `undone`; a rerun continues where the last run ended."""
    meta, main = f"{META}/{name}", main_branch(code)
    mark = marker(home, meta, code)
    if mark is None:
        print(f"{name}: nothing to undo: {home} holds no migration of {code}'s records")
        return 0
    if mark["step"] == "copied" and only_copy(home, meta):  # M1: only the copy exists
        shutil.rmtree(home)
        print(f"{name}: removed the copy in {home}; the records stayed on {main}")
        return 0
    fresh = mark["step"] in ("copied", "switched")
    refused = [f"{home} has uncommitted changes"] if git(home, "status", "--porcelain", "--", ".") else []
    if git(code, "symbolic-ref", "--quiet", "--short", "HEAD", check=False) != main:
        refused.append(f"{code} is not on {main}")
    mine = () if fresh else (f":(exclude){meta}",)  # an undo that died left its own copy of the records there
    if mark["step"] != "returned" and git(code, "status", "--porcelain", "--", ".", *mine):
        refused.append(f"{code} has uncommitted changes")
    if mark["step"] == "copied" and tree(code, main, meta) != mark["tree"]:
        refused.append(f"{home} and {code}'s {main} both hold records written since the copy: move one away")
    flown: dict[str, Json] = {j: mark["flying"][j] for j in mark.get("back", [])}
    if fresh:
        live = flying(campaign_of(home, name))  # a quest landed or dropped since the copy stays as HOME has it
        flown = {j: f for j, f in mark.get("flying", {}).items() if j in live}
        refused += [f"{j} started since the move: land or drop it first" for j in live if j not in flown]
    state = read_json(home / meta / "state.json") or {}
    for jname, f in flown.items():  # what putting a journal back would discard
        there, wt = worktree_path(home, name, jname), (code / record(state, jname)["worktree"]).resolve()
        if there.exists() and git(there, "status", "--porcelain", "--", meta):
            refused.append(f"{jname}'s journal has uncommitted changes in {there}")
        if f["same"] and wt.exists() and git(wt, "status", "--porcelain", "--", meta):
            refused.append(f"{jname}'s records have uncommitted changes in {wt}")
    if refused:
        die(f"{name} cannot move back:\n  " + "\n  ".join(refused))
    if fresh:
        mark = {**mark, "step": "undoing", "back": sorted(flown)}
        stamp(home, meta, mark, f"campaign: {name}'s records return to ../{code.name}")
    if mark["step"] == "undoing":  # HOME is frozen and nothing reads the code's yet: done again, it is the same
        if (code / meta).is_dir():
            shutil.rmtree(code / meta)
        shutil.copytree(home / meta, code / meta)
        (code / meta / "migrated-commits.txt").unlink()
        write_json(code / meta / "state.json", restored(read_json(home / meta / "state.json") or {}, code, flown))
        git(code, "add", "-A", "--", meta)
        if git(code, "diff", "--cached", "--name-only", "--", meta):
            git(code, "commit", "-q", "-m", f"campaign: {name}'s records return from ../{home.name}", "--", meta)
        mark = {**mark, "step": "returned"}
        stamp(home, meta, mark, f"campaign: {name}'s records are on ../{code.name}'s {main}")
    write_pointer(Path(common_dir(code)), name, None)
    register(name, code)
    c = campaign_of(code, name)
    sweep(home, c)
    for jname in sorted(flown):
        put_back(c, home, main, jname, flown[jname], moving=jname in mark.get("moving", []))
        mark = {**mark, "back": [j for j in mark["back"] if j != jname]}
        stamp(home, meta, mark, f"campaign: {jname} returned with {name}'s records")
    stamp(home, meta, {**mark, "step": "undone"}, f"campaign: {name}'s records returned to ../{code.name}")
    print(f"{name}: records back on {main} of {code}; {home} keeps their history since the move")
    return 0


def put_back(c: Campaign, home: Path, main: str, jname: str, f: Json, *, moving: bool) -> None:
    """Gives an in-flight journal its place in the code repository C's home again, with HOME's latest text,
    points its quest's worktree back and removes HOME's journal worktree. MOVING: its move had not ended, so
    what its branch in the code holds since the copy goes to HOME's first, and HOME's text counts only when
    its worktree was made."""
    code, meta = c.home, c.meta
    wt, there = (code / record(c.state, jname)["worktree"]).resolve(), worktree_path(home, c.name, jname)
    if f["same"]:
        if wt.exists():
            git(wt, "checkout", main, "--", meta)  # the branch carries main's records and its own journal
        jwt = wt
    else:
        saved = f"{SAVED}{f['branch']}"
        if not has_ref(code, f["branch"]) and has_ref(code, saved):
            git(code, "branch", "-q", f["branch"], saved)
            git(code, "update-ref", "-d", saved)
        jwt = (code / f["journal"]).resolve()
        if not jwt.exists():
            jwt = journal_worktree(c, jname, f["branch"])
    if jwt.exists() and (there.exists() or not moving):
        if moving:
            carry(jwt, "HEAD", home, c.name, jname)
        rel = f"{meta}/journal/{jname}.md"
        (jwt / rel).parent.mkdir(parents=True, exist_ok=True)
        (jwt / rel).write_text(file_at(home, f["branch"], rel))
    if jwt.exists():
        git(jwt, "add", "-A", "--", meta)
        if git(jwt, "diff", "--cached", "--name-only", "--", meta):
            git(jwt, "commit", "-q", "-m", f"campaign: {jname}'s journal returns from ../{home.name}")
    if wt.exists():
        pin(wt, c.name, code)
    if there.exists():
        git(home, "worktree", "remove", str(there))  # git refuses one with uncommitted changes


def restored(state: Json, code: Path, flown: dict[str, Json]) -> Json:
    """HOME's state as the code repository's main holds it: its quests' code here, journals where they were."""
    out = {k: v for k, v in state.items() if k not in ("code", "migrated")}
    if out.get("ident") == str(code / META / state["campaign"]):
        del out["ident"]
    for p in out.get("quests", {}).values():
        if p.get("repo") == state.get("code"):
            p["repo"] = "."
    for jname, f in flown.items():
        r = record(out, jname)
        if f["journal"]:
            r["journal"] = f["journal"]
        else:
            r.pop("journal", None)
    return out


def marks(path: Path) -> dict[str, str]:
    """A fast-export or fast-import marks file: mark number -> object id."""
    out: dict[str, str] = {}
    for line in path.read_text().splitlines() if path.exists() else []:
        mark, _, sha = line.partition(" ")
        out[mark.lstrip(":")] = sha
    return out
