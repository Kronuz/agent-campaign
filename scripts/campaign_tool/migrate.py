"""`campaign migrate`: moves a campaign's records from its code repository's main into a sibling records
repository, `<Repo>-campaign`, with their history. States and steps: references/host.md, "Where the records live".

The copy gets its marker in one commit: state.json gains `ident` (the old directory: jobs, tags and waits keep
naming it), `code`, `migrated` (`marker`), each quest of the code repository names it as `../<Repo>`, each
in-flight journal's `journal` names its worktree in `DIR-wt`; `migrated-commits.txt` maps old commits to copies.
The copy is built at `DIR.migrating` and renamed with the marker: a DIR without it is never this command's."""

from __future__ import annotations

import argparse
import contextlib
import os
import shutil
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

from .core import META, Json, die, git, git_ok, read_json, write_json
from .journals import journal_worktree
from .mail import leave_message, outbox_ref
from .repo import common_dir, file_at, has_ref, locked, main_branch, main_checkout, toplevel
from .state import campaigns, campaigns_in, read_pointer, register, worktree_path, write_pointer, writes

if TYPE_CHECKING:
    from .campaign import Campaign

STOP = "CAMPAIGN_MIGRATE_STOP"  # copy or switch: ends the run after that step, as a crash there would
SAVED = "refs/campaign/migrated/heads/"  # an in-flight quest's journal branch the code repository no longer serves
MAIL = "campaign-mail"  # a home's machine files, in its common git directory: its messages and peer-import ledger,
LEDGERS = ("campaign-todo-mail.json", "campaign-seen.json")  # and each campaign's to-do mail and seen events, by ident


def campaign_of(home: Path, name: str) -> Campaign:
    from .campaign import Campaign  # noqa: PLC0415  # campaign.py imports the modules this one does

    return Campaign(home, name)


def pin(wt: Path, home: Path, name: str) -> None:
    """Points a quest's worktree at the campaign's records home."""
    if wt.exists():
        write_pointer(Path(git(wt, "rev-parse", "--path-format=absolute", "--git-dir")), name, home)


def marker(home: Path, meta: str, code: Path) -> Json | None:
    """The migration's record in HOME's state.json when it moved CODE's records and was not undone: `from`,
    `main` and `tree` (the copy's source), `flying` (the journals in flight at the copy, as `flying` gives them,
    for `--undo`) and `moving` (those of them not moved yet: each leaves as its move completes)."""
    state = read_json(home / meta / "state.json") if (home / ".git").exists() else None
    moved = (state or {}).get("migrated")
    ours = isinstance(moved, dict) and moved.get("from") == str(code) and not moved.get("undone")
    return moved if ours else None


def tree(repo: Path, rev: str, path: str) -> str:
    return git(repo, "rev-parse", "--verify", "--quiet", f"{rev}:{path}", check=False)


def registered(name: str) -> Path | None:
    return (campaigns().get(name) or {}).get("home")


def cmd_migrate(a: argparse.Namespace) -> int:
    code = main_checkout(toplevel(Path.cwd()))
    apart_, found = read_pointer(Path(common_dir(code))), campaigns_in(code)
    one = [*found][:1] if len(found) == 1 else [*apart_][:1] if len(apart_) == 1 and not found else []
    name = os.environ.get("CAMPAIGN") or (one[0] if one else "")
    if not name:
        die(f"{code} holds campaigns {', '.join([*found, *apart_]) or 'none'}: pass --campaign NAME")
    home = Path(os.path.abspath(a.to)) if a.to else apart_.get(name) or code.parent / f"{code.name}-campaign"
    if home.parent != code.parent or home == code:
        die(f"{home} is not a sibling of {code}: the records' relative paths hold only beside the code")
    with contextlib.ExitStack() as held:  # the code's lock, then the records home's: both are written
        held.enter_context(locked(code))
        if not a.undo:
            return migrate(code, home, name, a.dry_run)
        if (home / ".git").is_dir():
            held.enter_context(locked(home))
        return undo(code, home, name)


def migrate(code: Path, home: Path, name: str, dry: bool) -> int:
    meta, main = f"{META}/{name}", main_branch(code)
    tracked = bool(tree(code, main, meta))
    mark = marker(home, meta, code)
    resumed = mark is not None
    if mark is None:
        if not tracked:
            there = registered(name)
            if there and there != code:
                print(f"{name}: records already apart in {there}: nothing to move")
                return 0
            die(f"{code}'s {main} holds no campaign {name}")
        c = campaign_of(code, name)
        if apart(c):
            print(f"{name}: records already apart: {code} holds no quest's code")
            return 0
        refused = [*unready(code, main, meta), *journal_dirt(c)]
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
        mark = copy(c, home, main)
        if os.environ.get(STOP) == "copy":
            return 0
    switched = registered(name) == home
    left: list[str] = [*mark.get("moving", [])]
    if False and resumed and (tracked or left or not switched):  # work is left, and the checkout may have changed since
        refused = unready(code, main, meta)
        if not switched:  # M1: the quests still write their journals in the code repository
            refused += journal_dirt(campaign_of(code, name))
        if refused:
            die(f"{name} cannot move:\n  " + "\n  ".join(refused))
    if not switched and tracked and changed_since(code, main, meta, mark):  # M1: a record was written since the copy
        if dry:
            print(f"would copy {meta} again into {home}: {main} changed it since the copy")
            return 0
        shutil.rmtree(home)
        return migrate(code, home, name, dry)
    if dry and not switched:
        print(f"would point {name} at {home} and commit the removal of {meta} on {main}")
        return 0
    if dry and (tracked or left):
        sides = [j for j in left if mark["flying"][j]["same"]]
        print(f"would commit the removal of {meta} in {len(sides)} quest worktrees and on {main}")
        return 0
    if not dry:
        with locked(home):
            if not switch(code, campaign_of(home, name), main, mark, switched):
                return 0
            if tracked:
                remove(code, meta, name, home)
    removed = git(code, "log", "-1", "--format=%H", main, "--", meta)
    print(f"{name}: migrated at {removed[:12]}; its records are in {home}")
    if not git_ok(home, "remote", "get-url", "origin"):
        print(f"  {home.name} has no origin: its landings push no record until `git -C {home} remote add origin URL`")
    return 0


def switch(code: Path, c: Campaign, main: str, mark: Json, switched: bool) -> bool:
    """The switch (M1 to M2), then each in-flight quest's move: every step is skipped once done, so a rerun
    after a crash completes it and a rerun of a finished move writes nothing. False when $STOP ends the run."""
    if not switched:
        register(c.name, c.home)
        c.point()
    move_machine(code, c)
    move_outbox(code, c.home, c.name)
    flown, live = mark.get("flying", {}), flying(c)
    left: list[str] = [*mark.get("moving", [])]
    for jname in left:  # a quest cleaned up since the copy is never recreated
        move_journal(code, c, jname, flown[jname], jname in live)
    if not switched and os.environ.get(STOP) == "switch":
        return False
    for jname in left:  # the quests' branches before main's removal, so none brings a record into the code
        if flown[jname]["same"] and jname in live:
            keep_base((c.home / record(c.state, jname)["worktree"]).resolve(), main, c)
        c.state["migrated"]["moving"].remove(jname)
        c.save(f"campaign: {jname} moved with {c.name}'s records")
    return True


def move_machine(src: Path, c: Campaign) -> None:
    """Moves campaign C's machine files from SRC's common git directory to its home's, where the tool reads
    them: its mail (the peer-import ledger with it) and its entries in LEDGERS. Nothing the home already holds
    is replaced and only what moved leaves SRC, so a rerun moves what is left."""
    old, new = Path(common_dir(src)), Path(common_dir(c.home))
    mail = old / MAIL / c.name
    for f in sorted(x for x in mail.rglob("*") if x.is_file()):
        to = new / MAIL / c.name / f.relative_to(mail)
        to.parent.mkdir(parents=True, exist_ok=True)
        if not to.exists():
            os.replace(f, to)
            continue
        ours, theirs = read_json(f) or {}, read_json(to) or {}
        if f.name == "imported.json":  # both imported: neither's messages come again
            write_json(to, {"uids": sorted({*ours.get("uids", []), *theirs.get("uids", [])})})
        elif ours != theirs:  # a message left since the switch took its id: this one gets the next
            pid = "" if to.parent.name == "@" else to.parent.name
            if f.parent.parent != mail or "text" not in ours or (pid and pid not in c.quests):
                continue  # no message of a mailbox the home has: it stays
            rest = {k: v for k, v in ours.items() if k not in ("id", "by", "text", "origin")}
            leave_message(
                c, pid, str(ours["text"]), str(ours["by"]), ours.get("origin", ""), wake=False, quietly=True, **rest
            )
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


def keep_base(wt: Path, main: str, c: Campaign) -> None:
    """Resets a quest branch's records to where it left main: they merge with main's removal as no change."""
    base = git(wt, "merge-base", "HEAD", main)
    if tree(wt, "HEAD", c.meta) == tree(wt, base, c.meta):
        return
    git(wt, "rm", "-r", "-q", "--ignore-unmatch", "--", c.meta)
    if tree(wt, base, c.meta):
        git(wt, "checkout", base, "--", c.meta)
    message = f"campaign: {c.name}'s records move to ../{c.home.name}; keep the base's"
    git(wt, "commit", "-q", "-m", message, "--", c.meta)


def remove(repo: Path, meta: str, name: str, home: Path) -> None:
    git(repo, "rm", "-r", "-q", "--", meta)
    git(repo, "commit", "-q", "-m", f"campaign: {name}'s records move to ../{home.name}", "--", meta)


def apart(c: Campaign) -> bool:
    """Whether the checkout is already only the records' home: it names its code repository, or every
    quest's code is elsewhere."""
    return bool(c.state.get("code")) or (bool(c.quests) and not any(c.in_home(c.repo(p)) for p in c.quests.values()))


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


def journal_dirt(c: Campaign) -> list[str]:
    out: list[str] = []
    for jname, f in flying(c).items():
        where = c.home / (record(c.state, jname)["worktree"] if f["same"] else f["journal"])
        if where.exists() and git(where, "status", "--porcelain", "--", c.meta):
            out.append(f"{jname}'s journal has uncommitted changes in {where.resolve()}")
    return out


def unready(code: Path, main: str, meta: str) -> list[str]:
    """Why the code's main checkout cannot give up its records now: every run with work left asks."""
    out: list[str] = []
    branch = git(code, "symbolic-ref", "--quiet", "--short", "HEAD", check=False)
    if branch != main:
        out.append(f"{code} is on {branch or 'a detached HEAD'}, not {main}")
    dirty = git(code, "diff", "--name-only", "HEAD").splitlines()
    if dirty:
        out.append(f"{code} has uncommitted changes: {', '.join(dirty[:8])}")
    status = git(code, "status", "--porcelain", "--untracked-files=all", "--", meta).splitlines()
    loose = [x[3:] for x in status if x.startswith("??")]
    if loose:  # the copy takes what main tracks
        out.append(f"{code} has untracked records: {', '.join(loose[:8])}: commit or remove them")
    return out


def changed_since(code: Path, main: str, meta: str, mark: Json) -> bool:
    """Whether main or an in-flight branch changed the records since the copy."""
    heads = {main: mark["tree"], **{f["branch"]: f["tree"] for f in mark.get("flying", {}).values()}}
    return any(tree(code, ref, meta) != want for ref, want in heads.items() if has_ref(code, ref))


def copy(c: Campaign, home: Path, main: str) -> Json:
    """Copies the history of C's records on MAIN and on each in-flight branch into a new repository, verifies
    it, commits the marker, and only then puts it at HOME: a HOME without the marker is never this command's."""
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
    mark: Json = {"from": str(code), "main": head, "tree": want}
    if flown:
        mark.update(flying=flown, moving=sorted(flown))
    state["migrated"] = mark
    write_json(work / meta / "state.json", state)
    (work / meta / "migrated-commits.txt").write_text("".join(f"{x} {y}\n" for x, y in sorted(mapped.items())))
    git(work, "add", "--", meta)
    git(work, "commit", "-q", "-m", f"campaign: {name}'s records move here from {code.name} at {head[:12]}")
    os.rename(work, home)
    return mark


def move_journal(code: Path, c: Campaign, jname: str, f: Json, live: bool) -> None:
    """An in-flight journal gets its worktree in the records home (LIVE: its quest still has its own) and the
    quest's worktree points there; a journal worktree of the code repository goes, its branch kept under SAVED."""
    if live:
        pin((c.home / record(c.state, jname)["worktree"]).resolve(), c.home, c.name)
        if not worktree_path(c.home, c.name, jname).exists():
            journal_worktree(c, jname, f["branch"])
    if f["same"]:
        return
    old = (code / f["journal"]).resolve() if f["journal"] else None
    if old and old.exists():
        git(code, "worktree", "remove", "--force", str(old))
    if has_ref(code, f"refs/heads/{f['branch']}"):
        git(code, "update-ref", f"{SAVED}{f['branch']}", f"refs/heads/{f['branch']}")
        git(code, "branch", "-q", "-D", f["branch"])


def undo(code: Path, home: Path, name: str) -> int:
    """Puts the records back on main as they are now in HOME, and the campaign, its quests' worktrees and
    their journals back in the code repository. HOME keeps its history, marked undone."""
    meta, main = f"{META}/{name}", main_branch(code)
    mark = marker(home, meta, code)
    if mark is None:
        print(f"{name}: nothing to undo: {home} holds no migration of {code}'s records")
        return 0
    if registered(name) != home:  # M1: only the copy exists
        shutil.rmtree(home)
        print(f"{name}: removed the copy in {home}; the records stayed on {main}")
        return 0
    refused = [f"{r} has uncommitted changes" for r in (code, home) if git(r, "status", "--porcelain", "--", ".")]
    if git(code, "symbolic-ref", "--quiet", "--short", "HEAD", check=False) != main:
        refused.append(f"{code} is not on {main}")
    live = flying(campaign_of(home, name))  # a quest landed or dropped since the copy stays as HOME has it
    flown: dict[str, Json] = {j: f for j, f in mark.get("flying", {}).items() if j in live}
    refused += [f"{j} started since the move: land or drop it first" for j in live if j not in flown]
    if refused:
        die(f"{name} cannot move back:\n  " + "\n  ".join(refused))
    state = read_json(home / meta / "state.json") or {}
    texts = {j: file_at(home, f["branch"], f"{meta}/journal/{j}.md") for j, f in flown.items()}
    if (code / meta).is_dir():
        shutil.rmtree(code / meta)
    shutil.copytree(home / meta, code / meta)
    (code / meta / "migrated-commits.txt").unlink()
    write_json(code / meta / "state.json", restored(state, code, flown))
    git(code, "add", "-A", "--", meta)
    if git(code, "diff", "--cached", "--name-only", "--", meta):
        git(code, "commit", "-q", "-m", f"campaign: {name}'s records return from ../{home.name}", "--", meta)
    campaign_of(home, name).point(False)
    register(name, code)
    move_machine(home, campaign_of(code, name))
    move_outbox(home, code, name)
    back = read_json(code / meta / "state.json") or {}
    for jname, f in flown.items():
        wt = (code / record(back, jname)["worktree"]).resolve()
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
                jwt = journal_worktree(campaign_of(code, name), jname, f["branch"])
        if jwt.exists():
            rel = f"{meta}/journal/{jname}.md"
            (jwt / rel).parent.mkdir(parents=True, exist_ok=True)
            (jwt / rel).write_text(texts[jname])
            git(jwt, "add", "-A", "--", meta)
            if git(jwt, "diff", "--cached", "--name-only", "--", meta):
                git(jwt, "commit", "-q", "-m", f"campaign: {jname}'s journal returns from ../{home.name}")
        pin(wt, code, name)
        there = worktree_path(home, name, jname)
        if there.exists():
            git(home, "worktree", "remove", "--force", str(there))
    state["migrated"] = {**mark, "undone": git(code, "rev-parse", main)}  # a rerun now refuses HOME, never discards it
    write_json(home / meta / "state.json", state)
    git(home, "commit", "-q", "-m", f"campaign: {name}'s records return to ../{code.name}", "--", f"{meta}/state.json")
    print(f"{name}: records back on {main} of {code}; {home} keeps their history since the move")
    return 0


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
