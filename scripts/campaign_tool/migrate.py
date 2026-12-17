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
from .repo import has_ref, main_branch, main_checkout, toplevel
from .state import campaigns, campaigns_in, register, writes

STOP = "CAMPAIGN_MIGRATE_STOP"  # copy or switch: ends the run after that step, as a crash there would


def common(repo: Path) -> Path:
    return Path(git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir"))


def pointer(code: Path) -> tuple[Path, str] | None:
    """The records home a moved campaign left in its code repository's common git directory, and its name."""
    f = common(code) / "campaign-home"
    if not f.exists():
        return None
    home, _, name = f.read_text().strip().partition("\n")
    return Path(home), name.strip()


def marker(home: Path, meta: str, code: Path) -> Json | None:
    """The migration's record in HOME's state.json: {from, main, tree}, when it moved CODE's records."""
    state = read_json(home / meta / "state.json") if (home / ".git").exists() else None
    moved = (state or {}).get("migrated")
    return moved if isinstance(moved, dict) and moved.get("from") == str(code) else None


def tree(repo: Path, rev: str, path: str) -> str:
    return git(repo, "rev-parse", "--verify", "--quiet", f"{rev}:{path}", check=False)


def cmd_migrate(a: argparse.Namespace) -> int:
    code = main_checkout(toplevel(Path.cwd()))
    moved = pointer(code)
    found = campaigns_in(code)
    name = os.environ.get("CAMPAIGN") or (moved[1] if moved else "") or (next(iter(found)) if len(found) == 1 else "")
    if not name:
        die(f"{code} holds campaigns {', '.join(found) or 'none'}: pass --campaign NAME")
    home = Path(os.path.abspath(a.to)) if a.to else code.parent / f"{code.name}-campaign"
    if home.parent != code.parent or home == code:
        die(f"{home} is not a sibling of {code}: the records' relative paths hold only beside the code")
    with open(common(code) / "campaign.lock", "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        return migrate(code, home, name, a.dry_run)


def migrate(code: Path, home: Path, name: str, dry: bool) -> int:
    meta, main = f"{META}/{name}", main_branch(code)
    tracked = bool(tree(code, main, meta))
    mark = marker(home, meta, code)
    if mark is None:
        if not tracked:
            there = campaigns().get(name)
            if there and Path(there["home"]) != code:
                print(f"{name}: records already apart in {there['home']}: nothing to move")
                return 0
            die(f"{code}'s {main} holds no campaign {name}")
        state = read_json(code / meta / "state.json") or {}
        if apart(code, state):
            print(f"{name}: records already apart: {code} holds no quest's code")
            return 0
        refused = preflight(code, home, main, state)
        if refused:
            die(f"{name} cannot move:\n  " + "\n  ".join(refused))
        if dry:
            count = git(code, "rev-list", "--count", main, "--", meta)
            print(
                f"would copy {count} commits of {meta} into {home}, point {name} there, and commit its removal on {main}"
            )
            return 0
        mark = copy(code, home, name, meta, main)
        if os.environ.get(STOP) == "copy":
            return 0
    if (campaigns().get(name) or {}).get("home") != home:  # M1: copied, not switched
        if tracked and tree(code, main, meta) != mark["tree"]:  # a record was written since the copy
            if dry:
                print(f"would copy {meta} again into {home}: {main} changed it since the copy")
                return 0
            shutil.rmtree(home)
            return migrate(code, home, name, dry)
        if dry:
            print(f"would point {name} at {home} and commit the removal of {meta} on {main}")
            return 0
        register(name, home)
        (common(code) / "campaign-home").write_text(f"{home}\n{name}\n")
        if os.environ.get(STOP) == "switch":
            return 0
    if tracked:  # M2: switched; main still tracks the records, unread
        if dry:
            print(f"would commit the removal of {meta} on {main}")
            return 0
        git(code, "rm", "-r", "-q", "--", meta)
        git(code, "commit", "-q", "-m", f"campaign: {name}'s records move to ../{home.name}", "--", meta)
    removed = git(code, "log", "-1", "--format=%H", main, "--", meta)
    print(f"{name}: migrated at {removed[:12]}; its records are in {home}")
    return 0


def apart(code: Path, state: Json) -> bool:
    """Whether CODE is already only the records' home: it names its code repository, or every quest's
    code is elsewhere."""
    quests = state.get("quests", {})
    return bool(state.get("code")) or (
        bool(quests) and all(p.get("repo", ".") not in (".", "./") for p in quests.values())
    )


def preflight(code: Path, home: Path, main: str, state: Json) -> list[str]:
    out: list[str] = []
    branch = git(code, "symbolic-ref", "--quiet", "--short", "HEAD", check=False)
    if branch != main:
        out.append(f"{code} is on {branch or 'a detached HEAD'}, not {main}")
    dirty = git(code, "diff", "--name-only", "HEAD").splitlines()
    if dirty:
        out.append(f"{code} has uncommitted changes: {', '.join(dirty[:8])}")
    flying = sorted(pid for pid, p in state.get("quests", {}).items() if writes(p))
    if flying:
        out.append(
            f"quests in flight: {', '.join(flying)} (land or drop them first: in-flight journals do not move yet)"
        )
    if home.exists():
        out.append(f"{home} exists and holds no copy of {code}'s records: move it away")
    return out


def copy(code: Path, home: Path, name: str, meta: str, main: str) -> Json:
    """Copies MAIN's history of META into a new repository, verifies it, commits the marker, and only then
    puts it at HOME: a HOME without the marker is never this command's."""
    work = home.with_name(f"{home.name}.migrating")
    if work.exists():
        shutil.rmtree(work)
    git(code, "init", "-q", "-b", "main", str(work))
    alternates = work / ".git" / "objects" / "info" / "alternates"
    alternates.write_text(f"{common(code) / 'objects'}\n")  # borrowed for the copy only
    head = git(code, "rev-parse", main)
    old, new = work / ".git" / "migrate-old-marks", work / ".git" / "migrate-marks"
    exported = subprocess.Popen(
        ["git", "-C", str(code), "fast-export", "--no-data", f"--export-marks={old}", f"refs/heads/{main}", "--", meta],
        stdout=subprocess.PIPE,
    )
    imported = subprocess.run(
        ["git", "-C", str(work), "fast-import", "--quiet", f"--export-marks={new}"], stdin=exported.stdout
    )
    if exported.wait() or imported.returncode:
        die(f"copying {meta} from {code} failed; nothing moved")
    olds, news = marks(old), marks(new)
    pairs = [f"{olds[m]} {sha}" for m, sha in news.items() if m in olds]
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
    if want != got or count != copied:
        shutil.rmtree(work)
        die(
            f"the copy of {meta} differs (tree {got[:12]} for {want[:12]}, {copied} commits for {count}); nothing moved"
        )
    state = read_json(work / meta / "state.json") or {}
    state.setdefault("ident", str(code / meta))  # jobs, tags and waits keep naming it as before
    state["code"] = f"../{code.name}"
    for p in state.get("quests", {}).values():
        if p.get("repo", ".") in (".", "./"):
            p["repo"] = state["code"]
    for key, per in (("suite", "suites"), ("pin_check", "pin_checks")):
        if state.get(key):
            state.setdefault(per, {}).setdefault(code.name, state.pop(key))
    mark = {"from": str(code), "main": head, "tree": want}
    state["migrated"] = mark
    write_json(work / meta / "state.json", state)
    (work / meta / "migrated-commits.txt").write_text("".join(f"{x}\n" for x in sorted(pairs)))
    git(work, "add", "--", meta)
    git(work, "commit", "-q", "-m", f"campaign: {name}'s records move here from {code.name} at {head[:12]}")
    os.rename(work, home)
    return mark


def marks(path: Path) -> dict[str, str]:
    """A fast-export or fast-import marks file: mark number -> object id."""
    out: dict[str, str] = {}
    for line in path.read_text().splitlines() if path.exists() else []:
        mark, _, sha = line.partition(" ")
        out[mark.lstrip(":")] = sha
    return out
