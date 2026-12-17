"""`campaign migrate`: moves a campaign's records from its code repository's main into a sibling records
repository, `<Repo>-campaign`, with their history. States and steps: references/host.md, "Where the records live"."""

from __future__ import annotations

import argparse
import fcntl
import os
import shutil
import subprocess
from pathlib import Path

from .core import META, Json, die, git, read_json, write_json
from .journals import journal_worktree
from .repo import file_at, has_ref, main_branch, main_checkout, toplevel
from .state import campaigns, campaigns_in, moved_homes, register, worktree_path, writes

STOP = "CAMPAIGN_MIGRATE_STOP"  # copy or switch: ends the run after that step, as a crash there would
SAVED = "refs/campaign/migrated/heads/"  # an in-flight quest's journal branch the code repository no longer serves


def common(repo: Path) -> Path:
    return Path(git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir"))


def point(code: Path, name: str, home: Path | None) -> None:
    """Sets (or with None drops) NAME's records home in the code repository's common git directory."""
    homes = {**moved_homes(common(code)), name: home}
    text = "".join(f"{there}\n{n}\n" for n, there in sorted(homes.items()) if there)
    f = common(code) / "campaign-home"
    if text and (not f.exists() or f.read_text() != text):
        f.write_text(text)
    elif not text and f.exists():
        f.unlink()


def pin(wt: Path, home: Path, name: str) -> None:
    """Points a quest's worktree at the campaign's records home."""
    if wt.exists():
        f = Path(git(wt, "rev-parse", "--path-format=absolute", "--git-dir")) / "campaign-home"
        if not f.exists() or f.read_text() != f"{home}\n{name}\n":
            f.write_text(f"{home}\n{name}\n")


def marker(home: Path, meta: str, code: Path) -> Json | None:
    """The migration's record in HOME's state.json when it moved CODE's records and was not undone."""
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
    moved, found = moved_homes(common(code)), campaigns_in(code)
    one = [*found][:1] if len(found) == 1 else [*moved][:1] if len(moved) == 1 and not found else []
    name = os.environ.get("CAMPAIGN") or (one[0] if one else "")
    if not name:
        die(f"{code} holds campaigns {', '.join([*found, *moved]) or 'none'}: pass --campaign NAME")
    home = Path(os.path.abspath(a.to)) if a.to else moved.get(name) or code.parent / f"{code.name}-campaign"
    if home.parent != code.parent or home == code:
        die(f"{home} is not a sibling of {code}: the records' relative paths hold only beside the code")
    with open(common(code) / "campaign.lock", "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        return undo(code, home, name) if a.undo else migrate(code, home, name, a.dry_run)


def migrate(code: Path, home: Path, name: str, dry: bool) -> int:
    meta, main = f"{META}/{name}", main_branch(code)
    tracked = bool(tree(code, main, meta))
    mark = marker(home, meta, code)
    if mark is None:
        if not tracked:
            there = registered(name)
            if there and there != code:
                print(f"{name}: records already apart in {there}: nothing to move")
                return 0
            die(f"{code}'s {main} holds no campaign {name}")
        state = read_json(code / meta / "state.json") or {}
        if apart(state):
            print(f"{name}: records already apart: {code} holds no quest's code")
            return 0
        refused = preflight(code, home, main, meta, state)
        if refused:
            die(f"{name} cannot move:\n  " + "\n  ".join(refused))
        if dry:
            count = git(code, "rev-list", "--count", main, "--", meta)
            print(
                f"would copy {count} commits of {meta} into {home}, point {name} there, move {len(flying(code, state))} "
                f"in-flight journals to {home.name}-wt, and commit the removal of {meta} on {main}"
            )
            return 0
        mark = copy(code, home, name, main, state)
        if os.environ.get(STOP) == "copy":
            return 0
    flown: dict[str, Json] = mark.get("flying", {})
    if registered(name) != home:  # M1: copied, not switched
        if tracked and changed_since(code, main, meta, mark):  # a record was written since the copy
            if dry:
                print(f"would copy {meta} again into {home}: {main} changed it since the copy")
                return 0
            shutil.rmtree(home)
            return migrate(code, home, name, dry)
        if dry:
            print(f"would point {name} at {home} and commit the removal of {meta} on {main}")
            return 0
        register(name, home)
        point(code, name, home)
        move_journals(code, home, name, flown)
        if os.environ.get(STOP) == "switch":
            return 0
    move_journals(code, home, name, flown)  # M2: each step skipped once done, so a rerun after a crash finishes it
    sides = [w for w in same_worktrees(home, name, flown) if tree(w, "HEAD", meta) != tree(w, forked(w, main), meta)]
    if dry and (tracked or sides):
        print(f"would commit the removal of {meta} in {len(sides)} quest worktrees and on {main}")
        return 0
    for wt in sides:  # first the quests' branches, so none brings a record into the code when it lands
        base = forked(wt, main)
        git(wt, "rm", "-r", "-q", "--ignore-unmatch", "--", meta)
        if tree(wt, base, meta):
            git(wt, "checkout", base, "--", meta)
        git(wt, "commit", "-q", "-m", f"campaign: {name}'s records move to ../{home.name}; keep the base's", "--", meta)
    if tracked:
        remove(code, meta, name, home)
    removed = git(code, "log", "-1", "--format=%H", main, "--", meta)
    print(f"{name}: migrated at {removed[:12]}; its records are in {home}")
    return 0


def remove(repo: Path, meta: str, name: str, home: Path) -> None:
    git(repo, "rm", "-r", "-q", "--", meta)
    git(repo, "commit", "-q", "-m", f"campaign: {name}'s records move to ../{home.name}", "--", meta)


def forked(wt: Path, main: str) -> str:
    """Where a quest's branch left main. Its records as they were there merge with main's removal as no change."""
    return git(wt, "merge-base", "HEAD", main)


def apart(state: Json) -> bool:
    """Whether the checkout is already only the records' home: it names its code repository, or every
    quest's code is elsewhere."""
    quests = state.get("quests", {})
    return bool(state.get("code")) or (
        bool(quests) and all(p.get("repo", ".") not in (".", "./") for p in quests.values())
    )


def flying(code: Path, state: Json) -> dict[str, Json]:
    """Each quest and task with a worktree: journal name -> {branch, same (its code is in CODE), journal}."""
    out: dict[str, Json] = {}
    for pid, p in sorted(state.get("quests", {}).items()):
        if not writes(p):
            continue
        same = p.get("repo", ".") in (".", "./")
        records = [
            (pid, p),
            *((f"{pid}--{t}", r) for t, r in sorted(p.get("tasks", {}).items()) if not r.get("merged")),
        ]
        for jname, r in records:
            if r.get("branch") and r.get("worktree") and (code / r["worktree"]).exists():
                out[jname] = {"branch": r["branch"], "same": same, "journal": r.get("journal", "")}
    return out


def record(state: Json, jname: str) -> Json:
    pid, _, task = jname.partition("--")
    p = state["quests"][pid]
    return p["tasks"][task] if task else p


def same_worktrees(home: Path, name: str, flown: dict[str, Json]) -> list[Path]:
    """The worktrees of the in-flight quests whose code is in the code repository."""
    state = read_json(home / META / name / "state.json") or {}
    wts = [(home / record(state, j)["worktree"]).resolve() for j, f in flown.items() if f["same"]]
    return [w for w in wts if w.exists()]


def journal_dirt(code: Path, meta: str, state: Json) -> list[str]:
    out: list[str] = []
    for jname, f in flying(code, state).items():
        where = code / (record(state, jname)["worktree"] if f["same"] else f["journal"])
        if where.exists() and git(where, "status", "--porcelain", "--", meta):
            out.append(f"{jname}'s journal has uncommitted changes in {where.resolve()}")
    return out


def preflight(code: Path, home: Path, main: str, meta: str, state: Json) -> list[str]:
    out: list[str] = []
    branch = git(code, "symbolic-ref", "--quiet", "--short", "HEAD", check=False)
    if branch != main:
        out.append(f"{code} is on {branch or 'a detached HEAD'}, not {main}")
    dirty = git(code, "diff", "--name-only", "HEAD").splitlines()
    if dirty:
        out.append(f"{code} has uncommitted changes: {', '.join(dirty[:8])}")
    out += journal_dirt(code, meta, state)
    if home.exists():
        out.append(f"{home} exists and holds no copy of {code}'s records: move it away")
    return out


def changed_since(code: Path, main: str, meta: str, mark: Json) -> bool:
    """Whether main or an in-flight branch changed the records since the copy."""
    heads = {main: mark["tree"], **{f["branch"]: f["tree"] for f in mark.get("flying", {}).values()}}
    return any(tree(code, ref, meta) != want for ref, want in heads.items() if has_ref(code, ref))


def copy(code: Path, home: Path, name: str, main: str, state: Json) -> Json:
    """Copies the history of META on MAIN and on each in-flight branch into a new repository, verifies it,
    commits the marker, and only then puts it at HOME: a HOME without the marker is never this command's."""
    meta = f"{META}/{name}"
    work = home.with_name(f"{home.name}.migrating")
    if work.exists():
        shutil.rmtree(work)
    git(code, "init", "-q", "-b", "main", str(work))
    alternates = work / ".git" / "objects" / "info" / "alternates"
    alternates.write_text(f"{common(code) / 'objects'}\n")  # borrowed for the copy only
    head = git(code, "rev-parse", main)
    flown = flying(code, state)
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
    outbox = f"refs/campaign/outbox/{name}"
    if has_ref(code, outbox):
        git(work, "fetch", "-q", str(code), f"{outbox}:{outbox}")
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
    for p in state.get("quests", {}).values():
        if p.get("repo", ".") in (".", "./"):
            p["repo"] = state["code"]
    for jname in flown:  # every in-flight journal now lives in a worktree of the records home
        record(state, jname)["journal"] = os.path.relpath(worktree_path(home, name, jname), home)
    for key, per in (("suite", "suites"), ("pin_check", "pin_checks")):
        if state.get(key):
            state.setdefault(per, {}).setdefault(code.name, state.pop(key))
    mark = {"from": str(code), "main": head, "tree": want, **({"flying": flown} if flown else {})}
    state["migrated"] = mark
    write_json(work / meta / "state.json", state)
    (work / meta / "migrated-commits.txt").write_text("".join(f"{x} {y}\n" for x, y in sorted(mapped.items())))
    git(work, "add", "--", meta)
    git(work, "commit", "-q", "-m", f"campaign: {name}'s records move here from {code.name} at {head[:12]}")
    os.rename(work, home)
    return mark


def move_journals(code: Path, home: Path, name: str, flown: dict[str, Json]) -> None:
    """Each in-flight journal gets its worktree in the records home; the quest's worktree points there; a
    journal worktree of the code repository goes, its branch kept under refs/campaign/migrated/."""
    from .campaign import Campaign  # noqa: PLC0415  # campaign.py imports the modules this one does

    if not flown:
        return
    c = Campaign(home, name)
    for jname, f in flown.items():
        pin((home / record(c.state, jname)["worktree"]).resolve(), home, name)
        if not worktree_path(home, name, jname).exists():
            journal_worktree(c, jname, f["branch"])
        if f["same"]:
            continue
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
    if refused:
        die(f"{name} cannot move back:\n  " + "\n  ".join(refused))
    flown: dict[str, Json] = mark.get("flying", {})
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
    register(name, code)
    point(code, name, None)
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
                from .campaign import Campaign  # noqa: PLC0415  # campaign.py imports the modules this one does

                jwt = journal_worktree(Campaign(code, name), jname, f["branch"])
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
    for key, per in (("suite", "suites"), ("pin_check", "pin_checks")):
        if code.name in out.get(per, {}) and not out.get(key):
            out[key] = out[per].pop(code.name)
            if not out[per]:
                del out[per]
    return out


def marks(path: Path) -> dict[str, str]:
    """A fast-export or fast-import marks file: mark number -> object id."""
    out: dict[str, str] = {}
    for line in path.read_text().splitlines() if path.exists() else []:
        mark, _, sha = line.partition(" ")
        out[mark.lstrip(":")] = sha
    return out
