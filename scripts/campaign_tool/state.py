"""Campaign state: finding a campaign, validating its state, and the relations between quests."""

from __future__ import annotations

import contextlib
import fnmatch
import hashlib
import os
import re
from collections.abc import Generator
from pathlib import Path
from typing import TYPE_CHECKING

from .core import (
    CI_CHECK,
    CODE_LENSES,
    HEAVY,
    LENSES,
    LEVELS,
    META,
    RISKS,
    SHORT_RUN,
    STATUSES,
    UNDOING,
    CampaignError,
    Json,
    atomic_write,
    csv,
    die,
    git,
    git_ok,
    read_json,
    read_json_shared,
    registered,
    registry,
)
from .repo import GATE, LOCK, common_dir, has_ref, is_meta, locked, main_branch, main_checkout, rev

if TYPE_CHECKING:  # annotations only: they import this module, so importing them here is a cycle
    from .campaign import Campaign


def locate(cwd: Path) -> tuple[Path, str, bool]:
    """The home repository, the campaign a quest's worktree belongs to, and whether the home was named
    explicitly ($CAMPAIGN_HOME, or a $CAMPAIGN/--campaign this repository does not hold, found in the
    machine's registry) rather than found from the current directory."""
    env = os.environ.get("CAMPAIGN_HOME")
    name = os.environ.get("CAMPAIGN", "")
    if env:  # a code checkout whose campaign moved names its records home
        home = Path(env).resolve()
        shared = (
            git(home, "rev-parse", "--path-format=absolute", "--git-common-dir")
            if git_ok(home, "rev-parse", "--git-dir")
            else ""
        )
        found = records_home(home, Path(shared), name) if shared else None
        return (found[0] if found else home), (found[1] if found else ""), True
    if git_ok(cwd, "rev-parse", "--git-dir"):
        gitdir, shared = (
            Path(git(cwd, "rev-parse", "--path-format=absolute", x)) for x in ("--git-dir", "--git-common-dir")
        )
        pinned = read_pointer(gitdir) if gitdir != shared else {}
        if pinned:  # a quest's or a journal's worktree
            campaign, home = next(iter(pinned.items()))
            return home, campaign, False
        home = main_checkout(cwd)
        found = records_home(home, shared, name)
        if found:  # the code's main checkout writes as `-C HOME` would; its other checkouts read
            return found[0], found[1], gitdir == shared
        if not name or name in campaigns_in(home):
            return home, "", False
    other = campaigns().get(name) if name else None
    if other:
        return Path(other["home"]), name, True
    if name:
        die(f"no campaign {name} here or on this machine (`campaign status --all` lists them)")
    die("not in a git repository: pass -C DIR, --campaign NAME, or set CAMPAIGN_HOME")


def records_home(home: Path, shared: Path, name: str) -> tuple[Path, str] | None:
    """The records home and name of campaign NAME (or of the only campaign, with none named) whose `code`
    is the checkout HOME's repository, by the pointer in its common git directory SHARED."""
    apart = read_pointer(shared)
    if not name and len(apart) == 1 and set(campaigns_in(home)) <= set(apart):
        name = next(iter(apart))
    return (apart[name], name) if name in apart else None


def refuse_returned(data: Json, name: str, home: Path) -> None:
    """Dies when DATA, campaign NAME's state in HOME, says `campaign migrate --undo` gave its records back:
    HOME is a copy from then on, and no command reads or writes it."""
    gone = data.get("migrated") if isinstance(data.get("migrated"), dict) else {}
    if gone.get("step") in UNDOING:
        how = "are back in" if gone["step"] == "undone" else "are on their way back to"
        die(f"{name}'s records {how} {gone.get('from')} (`campaign migrate --undo` there); {home} keeps a copy")


def went_back(home: Path, name: str) -> tuple[Path, str] | None:
    """Where `campaign migrate --undo` put campaign NAME's records back from HOME, once its flip is done."""
    gone = (read_json(home / META / name / "state.json") or {}).get("migrated") if name else None
    if isinstance(gone, dict) and gone.get("step") in UNDOING[1:] and gone.get("from"):
        return Path(gone["from"]), name
    return None


@contextlib.contextmanager
def housed(
    home: Path, name: str, *, send: bool = False, wait: float | None = None
) -> Generator[tuple[Path, str], None, None]:
    """Campaign NAME's records home and name as they are now, found from HOME, under that place's lock: its
    one writer's, or for a SEND its move gate, shared with every other send and given up as `Busy` after WAIT
    seconds. `campaign migrate` and its undo hold both locks of both places while the records move: a command
    that found the place they leave waits there, reads the pointer once it is let in, and goes where they
    went. A send follows an undo back too; a write there is refused (`refuse_returned`)."""
    been: set[Path] = set()
    with contextlib.ExitStack() as held:
        while True:
            if not common_dir(home):
                die(f"{home} is not a git checkout")
            held.enter_context(locked(home, shared=send, wait=wait, name=GATE if send else LOCK))
            moved = records_home(home, Path(common_dir(home)), name) or (went_back(home, name) if send else None)
            if not moved or moved[0] == home:
                break
            if moved[0] in been:  # an undo that died between its marker and its flip
                die(f"{name}'s records are between {home} and {moved[0]}: `campaign migrate --undo` finishes it")
            been.add(home)
            held.close()
            home, name = moved
        yield home, name


POINTER = "campaign-home"  # in a git directory: a home line, then its campaign's name, per campaign


def read_pointer(gitdir: Path) -> dict[str, Path]:
    """The records homes GITDIR names, campaign -> home: a worktree's git directory names its own
    campaign's, a code repository's common one each campaign whose `code` it is."""
    f = gitdir / POINTER
    lines = [x.strip() for x in f.read_text().splitlines() if x.strip()] if f.exists() else []
    return {"".join(lines[i + 1 : i + 2]): Path(lines[i]) for i in range(0, len(lines), 2)}


def write_pointer(gitdir: Path, name: str, home: Path | None) -> None:
    """Sets (None: drops) campaign NAME's records home in GITDIR, keeping the other campaigns'."""
    if read_pointer(gitdir).get(name) == home:
        return
    with locked(gitdir, name=f"{POINTER}.lock"):  # two campaigns of one code repository each keep the other's entry
        homes = {**read_pointer(gitdir), name: home}
        text = "".join(f"{there}\n{n}\n" for n, there in sorted(homes.items()) if there)
        if text:
            atomic_write(gitdir / POINTER, text)  # a lookup from the code's checkouts reads it at any time
        else:
            (gitdir / POINTER).unlink(missing_ok=True)


def pin(wt: Path, name: str, home: Path) -> None:
    """Points a quest's or a journal's worktree WT at campaign NAME's records home."""
    write_pointer(Path(git(wt, "rev-parse", "--path-format=absolute", "--git-dir")), name, home)


def campaigns_in(home: Path) -> dict[str, str]:
    """The campaigns a home holds: name -> their directory, relative to the home."""
    return {f.parent.name: f"{META}/{f.parent.name}" for f in sorted((home / META).glob("*/state.json"))}


def select(home: Path, name: str) -> tuple[str, str]:
    """(name, directory) of the campaign NAME, or of the only one the home holds."""
    found = campaigns_in(home)
    if not name and len(found) == 1:
        name = next(iter(found))
    if not name:
        if found:
            die(f"{home} holds campaigns {', '.join(found)}: pass --campaign NAME or set CAMPAIGN")
        die("no campaign here: run `campaign init` in the home repository's main checkout")
    if name not in found:
        die(f"no campaign {name} in {home}" + (f" (it holds {', '.join(found)})" if found else ""))
    return name, found[name]


QUEST_FIELDS: dict[str, type] = {
    "title": str,
    "status": str,
    "risk": str,
    "repo": str,
    "needs": list,
    "after": list,
    "provides": list,
    "consumes": list,
    "files": list,
    "checks": list,
    "lenses": list,
    "branch": str,
    "worktree": str,
    "journal": str,  # a quest in another repository: its journal's worktree in the home
    "base": str,
    "tasks": dict,
    "accepted": dict,
    "landed": list,
    "messages": list,
    "history": list,  # changes to risk, lenses and checks
    "reason": str,
    "into": str,  # a dropped quest's successor (ID or NAME:ID), whose dependents wait on it; "none": they stop waiting
    "until": list,  # a park's conditions: quest ids, PLAN decision ids, or owner
    "question": str,  # what an owner park waits on: an id from PLAN's open questions (Q3) or a quote
    "parked": str,  # when it was parked, a stamp
    "milestone": str,
    "hunt": str,  # the first words of the hunt row it closes when it lands
    "scope": str,  # finishing: in flight with commits ahead of main when the release was set
    "off_release": str,  # why an after-release quest was started anyway
    "joined": dict,  # why it joined a set release: at, milestone, job and what or owner; seen, once the lead re-set the release
    "updated": str,
}


def validate(data: Json) -> list[str]:
    errors: list[str] = []
    if data.get("version") != 2:
        errors.append("version must be 2")
    if "landing" in data and not isinstance(data["landing"], dict):
        errors.append("landing must be an object")
    if not isinstance(data.get("ci_later", []), list):
        errors.append("ci_later must be a list of CI workflow names")
    if not isinstance(data.get("disk_warn", 0.0), (int, float)) or data.get("disk_warn", 0) < 0:
        errors.append("disk_warn must be GiB of free disk, a number")
    if not isinstance(data.get("suites", {}), dict):
        errors.append("suites must map a repository's name to its suite command")
    if not isinstance(data.get("tested_docs", []), list):
        errors.append("tested_docs must be a list of path globs")
    if not isinstance(data.get("release", []), list):
        errors.append("release must be a list of milestone names")
    for key in ("ident", "code"):
        if not isinstance(data.get(key, ""), str):
            errors.append(f"{key} must be a path")
    if not isinstance(data.get("migrated", {}), dict):
        errors.append("migrated must be the migration's record: from, main, tree")
    if not isinstance(data.get("release_at", ""), str):
        errors.append("release_at must be the stamp the release was first set at")
    if not isinstance(data.get("release_size", 0), int):
        errors.append("release_size must be the number of quests in the release when it was set")
    quests = data.get("quests")
    if not isinstance(quests, dict):
        return [*errors, "quests must be an object"]
    for pid, p in quests.items():
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", pid) or "--" in pid:
            errors.append(f"{pid}: ids are lowercase letters, digits and single dashes")
        if not isinstance(p, dict):
            errors.append(f"{pid}: must be an object")
            continue
        for key in ("title", "status", "risk", "repo"):
            if key not in p:
                errors.append(f"{pid}: missing {key}")
        for key, value in p.items():
            if key not in QUEST_FIELDS:
                errors.append(f"{pid}: unknown field {key}")
            elif not isinstance(value, QUEST_FIELDS[key]):
                errors.append(f"{pid}: {key} must be a {QUEST_FIELDS[key].__name__}")
        if p.get("status") not in STATUSES:
            errors.append(f"{pid}: status must be one of {', '.join(STATUSES)}")
        if p.get("risk") not in RISKS:
            errors.append(f"{pid}: risk must be one of {', '.join(RISKS)}")
        for dep in [*p.get("needs", []), *p.get("after", [])]:
            if dep not in quests and not re.fullmatch(r"[\w.-]+:[a-z0-9]+(-[a-z0-9]+)*", dep):
                errors.append(f"{pid}: depends on unknown quest {dep} (another campaign's is NAME:ID)")
        for lens in p.get("lenses", []):
            if lens not in LENSES:
                errors.append(f"{pid}: unknown lens {lens} (one of {', '.join(LENSES)})")
        for check in p.get("checks", []):
            ok = isinstance(check, dict) and isinstance(check.get("name"), str)
            ok = ok and isinstance(check.get("cmd"), str) and check.get("level") in LEVELS
            ok = ok and isinstance(check.get("minutes"), int) and check["minutes"] > 0
            ok = ok and isinstance(check.get("later", False), bool)
            if not ok:
                errors.append(f"{pid}: a check needs name, cmd, level and minutes: {check}")
        if p.get("status") in ("blocked", "dropped") and not p.get("reason"):
            errors.append(f"{pid}: {p.get('status')} needs a reason")
        into = p.get("into")
        if into and (p.get("status") != "dropped" or (into != "none" and ":" not in into and into not in quests)):
            errors.append(
                f"{pid}: into= names the quest a drop folds into (ID, NAME:ID or none), only on a dropped quest"
            )
        if (p.get("status") == "blocked") != bool(p.get("until")):
            errors.append(f"{pid}: a park, and only a park, names until= (quest ids, PLAN decision ids or owner)")
        if p.get("status") == "landed" and not any(x.get("final") for x in p.get("landed", [])):
            errors.append(f"{pid}: landed without a final landing record")
    errors.extend(cycles(quests))
    return errors


def campaigns() -> dict[str, Json]:
    """Every registered campaign whose home still holds it: name -> {home, state}."""
    out: dict[str, Json] = {}
    for name, there in registered().items():
        try:
            state = read_json_shared(there / "state.json")
        except CampaignError:
            continue
        if state and state.get("campaign") == name:
            out[name] = {"home": there.parents[1], "state": state}
    return out


def follow(c: Campaign, dep: str) -> tuple[str, Json | None]:
    """The quest a dependency waits on: itself, or for a dropped quest the one its `into` names, to the
    end of the chain; (its NAME:ID or ID, the quest or None when no campaign here has it)."""
    seen: set[str] = set()
    while True:
        name, _, qid = dep.rpartition(":")
        q = foreign(dep) if name and name != c.name else c.quests.get(qid)
        if q is None or q.get("status") != "dropped" or q.get("into", "none") == "none" or dep in seen:
            return dep, q
        seen.add(dep)
        dep = q["into"] if ":" in q["into"] or not name or name == c.name else f"{name}:{q['into']}"


def most_waited_on(c: Campaign, top: int = 3) -> list[tuple[str, int]]:
    """The heads of the waiting chains across every campaign here: quests not landed that wait on
    nothing unlanded themselves (or are dead ends), with how many quests wait on each, most first."""
    every = {f"{n}:{k}": q for n, o in campaigns().items() for k, q in o["state"].get("quests", {}).items()}
    every.update({f"{c.name}:{k}": q for k, q in c.quests.items()})
    live = {k for k, q in every.items() if q.get("status") not in ("landed", "dropped")}

    def ups(key: str) -> list[str]:
        name, q = key.partition(":")[0], every[key]
        found = (follow(c, d if ":" in d else f"{name}:{d}") for d in [*q.get("needs", []), *q.get("after", [])])
        return [end for end, dq in found if dq is None or dq.get("status") not in ("landed", "dropped")]

    heads: dict[str, set[str]] = {}
    for key in live:
        seen: set[str] = set()
        todo = ups(key)
        while todo:
            d = todo.pop()
            if d in seen:
                continue
            seen.add(d)
            more: list[str] = ups(d) if d in live else []
            if not more:
                heads.setdefault(d, set()).add(key)
            todo += more
    mine = f"{c.name}:"
    ranked = sorted(heads.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:top]
    return [(k.removeprefix(mine), len(v)) for k, v in ranked]


def release_of(c: Campaign) -> list[str]:
    """The milestones the campaign is releasing (`campaign config release=`), none without a release."""
    return list(c.state.get("release", []))


def release_quests(c: Campaign) -> list[str]:
    """The quests (not dropped) whose milestone is in the release, landed or not."""
    release = release_of(c)
    return [k for k, p in c.quests.items() if p["status"] != "dropped" and p.get("milestone", "") in release]


def scope_of(c: Campaign, p: Json) -> str:
    """A quest not landed, under a release: release (its milestone is in it), finishing (in flight
    with commits ahead of main when the release was set) or after release; "" without a release."""
    release = release_of(c)
    if not release or p["status"] in ("landed", "dropped"):
        return ""
    if p.get("milestone", "") in release:
        return "release"
    return "finishing" if p.get("scope") == "finishing" else "after release"


def record_scopes(c: Campaign) -> None:
    """Marks each quest in flight with commits ahead of main (its start commit aside) as finishing:
    done once, when a release is first set; only a lead narrows the marks after (`set scope=after-release`)."""
    for p in c.quests.values():
        if p["status"] in ("active", "review", "blocked") and p.get("branch"):
            repo = c.repo(p)
            span = f"{main_branch(repo)}..{rev(repo, p['branch'])}" if has_ref(repo, p["branch"]) else ""
            if span and int(git(repo, "rev-list", "--count", "--grep=^campaign: start ", "--invert-grep", span)):
                p["scope"] = "finishing"


def clear_scopes(c: Campaign) -> None:
    """Forgets every mark, off-release reason, join cause and the release's size and set time: the campaign has no release."""
    c.state.pop("release_size", None)
    c.state.pop("release_at", None)
    for p in c.quests.values():
        p.pop("scope", None)
        p.pop("off_release", None)
        p.pop("joined", None)


def offered(c: Campaign, p: Json) -> bool:
    """Whether a quest may be launched without a reason: not after the release, or already given one."""
    return scope_of(c, p) != "after release" or bool(p.get("off_release"))


def off_release(c: Campaign, pid: str, reason: str | None) -> None:
    """Refuses to put an after-release quest to work unless REASON, which is recorded with it."""
    p = c.quests[pid]
    if scope_of(c, p) != "after release":
        return
    if not reason and not p.get("off_release"):
        die(
            f"{pid} is after the release ({', '.join(release_of(c))}): finish the release first, or "
            f"--off-release REASON to work on it anyway"
        )
    if reason:
        p["off_release"] = reason


def joined_text(cause: Json) -> str:
    """A recorded join's cause, as status and the to-do say it."""
    said = [f"blocks the release: job {cause['job']} failed ({cause.get('what', '')})"] if cause.get("job") else []
    said += [f"the owner: {cause['owner']}"] if cause.get("owner") else []
    return f"joined {cause['milestone']} {cause['at'][:16]}, " + "; ".join(said)


def unstarted_waits(c: Campaign, p: Json) -> list[str]:
    """What keeps a quest from starting: needs not met, and any dependency on no quest."""
    return [d for d in p["needs"] if not c.met(d)] + [d for d in p["after"] if dead_end(c, d)]


def refuse_dead(c: Campaign, deps: list[str]) -> None:
    """Refuses a dependency on no quest, or on a drop with no successor, here or in another campaign."""
    for d in deps:
        here = (d.partition(":")[0] if ":" in d else c.name) in (c.name, *campaigns())
        if here and (why := dead_end(c, d) or abandoned(c, d)):
            die(f"{why}: depend on a quest that can land")


def dead_end(c: Campaign, dep: str) -> str:
    """Why a dependency blocks for good, or "": it names no quest any campaign here has."""
    return f"{dep} names no quest" if follow(c, dep)[1] is None else ""


def abandoned(c: Campaign, dep: str) -> str:
    """Why a dependency no longer blocks, or "": it ends in a drop with no successor (into=none),
    whose work nobody will land, so nothing waits on it."""
    end, q = follow(c, dep)
    return f"{end} was dropped ({q.get('reason', '')}) with no successor" if q and q["status"] == "dropped" else ""


def dependents(c: Campaign, pid: str) -> dict[str, list[str]]:
    """Every live quest, in each campaign here, whose dependency ends at quest PID (through drops)."""
    me, out = f"{c.name}:{pid}", dict[str, list[str]]()
    every = [(c.name, c.quests), *((n, o["state"].get("quests", {})) for n, o in campaigns().items() if n != c.name)]
    for name, quests in every:
        for qid, q in quests.items():
            deps = [
                d for d in [*q.get("needs", []), *q.get("after", [])] if name == c.name or d.startswith(f"{c.name}:")
            ]
            ends = [end if ":" in end else f"{c.name}:{end}" for end, _ in (follow(c, d) for d in deps)]
            if q.get("status") not in ("landed", "dropped") and me in ends:
                out.setdefault(name, []).append(qid)
    return out


def foreign(dep: str) -> Json | None:
    """The quest another campaign's `name:id` dependency names, or None."""
    name, _, qid = dep.partition(":")
    other = campaigns().get(name)
    quest = other["state"].get("quests", {}).get(qid) if other else None
    return quest if isinstance(quest, dict) else None


def writes(q: Json) -> bool:
    """Whether a quest holds its file set: started and not landed (active, in review, or parked with a
    branch); only a planned or dropped one frees it."""
    return q.get("status") in ("active", "review") or (q.get("status") == "blocked" and bool(q.get("branch")))


def waits_for(c: Campaign, x: str, pid: str) -> bool:
    """Whether quest X lands after PID by construction: PID is in X's needs or until, or in the needs
    of a quest those name, transitively (this campaign's ids, bare or NAME:ID)."""
    own = f"{c.name}:"
    todo = [*c.quests[x].get("needs", []), *c.quests[x].get("until", [])]
    seen: set[str] = set()
    while todo:
        dep = todo.pop().removeprefix(own)
        if dep == pid:
            return True
        if dep not in seen and dep in c.quests:
            seen.add(dep)
            todo += c.quests[dep].get("needs", [])
    return False


def clashes(c: Campaign, pid: str) -> list[str]:
    """The quests holding files (`writes`) that may overlap this one's in its repository: one writer
    per file set, so `start` refuses them. A holder that waits for PID (`waits_for`) never writes
    beside it."""
    p, repo = c.quests[pid], c.repo(c.quests[pid])
    return [
        x
        for x, q in c.quests.items()
        if x != pid and writes(q) and c.repo(q) == repo and overlap(p["files"], q["files"]) and not waits_for(c, x, pid)
    ]


def starved(c: Campaign, pid: str) -> list[str]:
    """The unlanded quests PID must land after (`after` or `needs`) whose files overlap PID's: while
    PID is active they cannot start, so neither can land."""
    p, repo = c.quests[pid], c.repo(c.quests[pid])
    return [
        d
        for d in dict.fromkeys(p["needs"] + p["after"])
        if (q := c.quests.get(d))
        and q["status"] in ("planned", "blocked")
        and c.repo(q) == repo
        and overlap(p["files"], q["files"])
    ]


def cross_overlaps(c: Campaign, pid: str) -> list[str]:
    """Quests of other campaigns whose files may overlap this one's in the same repository, unless
    either orders the other (--after or needs): landing then enforces the order."""
    p = c.quests[pid]
    mine = {*p["needs"], *p["after"]}
    found: list[str] = []
    for name, o in campaigns().items():
        if name == c.name:
            continue
        for qid, q in o["state"].get("quests", {}).items():
            ordered = f"{name}:{qid}" in mine or f"{c.name}:{pid}" in {*q.get("needs", []), *q.get("after", [])}
            if (
                not ordered
                and writes(q)
                and (o["home"] / q.get("repo", ".")).resolve() == c.repo(p)
                and overlap(p["files"], q.get("files", []))
            ):
                found.append(f"{name}:{qid}")
    return found


def changes(home: Path, q: Json) -> set[str]:
    """What a quest changes for other campaigns: its contracts, and for a quest in another repository
    that repository, by its directory's name."""
    repo = (home / q.get("repo", ".")).resolve()
    return set(q.get("provides", [])) | ({repo.name} if repo != home.resolve() else set())


def consumed(consumes: list[str], changing: set[str]) -> list[str]:
    """The contracts in CONSUMES that CHANGING touches: the same name, or a repository's name for one
    of its contracts named `repository:part`."""
    return sorted(x for x in consumes if x in changing or x.partition(":")[0] in changing)


def cycles(quests: dict[str, Json]) -> list[str]:
    seen: dict[str, int] = {}
    found: list[str] = []

    def visit(pid: str, path: list[str]) -> None:
        if seen.get(pid) == 2:
            return
        if seen.get(pid) == 1:
            found.append("dependency cycle: " + " -> ".join([*path[path.index(pid) :], pid]))
            return
        seen[pid] = 1
        p = quests.get(pid)
        if isinstance(p, dict):
            for dep in [*p.get("needs", []), *p.get("after", [])]:
                if dep in quests:
                    visit(dep, [*path, pid])
        seen[pid] = 2

    for pid in quests:
        visit(pid, [])
    return found


def register(name: str, home: Path) -> None:
    entry = registry() / name
    if not entry.exists() or entry.read_text().strip() != str(home):
        registry().mkdir(parents=True, exist_ok=True)
        entry.write_text(f"{home}\n")


BEHAVIORAL_LEVEL = "behavioral"  # NAME:behavioral=CMD: a strict check queued as `job submit --behavioral`


def check_head(check: Json) -> str:
    """CHECK's NAME:LEVEL:MINUTES, as `--check` takes it (a behavioral check's level is `behavioral`)."""
    level = BEHAVIORAL_LEVEL if check.get("behavioral") else check["level"]
    return f"{check['name']}:{level}:{check['minutes']}"


def parse_check(spec: str, later: bool = False) -> Json:
    head, sep, cmd = spec.partition("=")
    parts = head.split(":")
    if not sep or not cmd.strip() or not parts[0] or len(parts) > 3:
        die(f"--check NAME[:LEVEL[:MINUTES]]=CMD, not {spec!r}")
    behavioral = len(parts) > 1 and parts[1] == BEHAVIORAL_LEVEL  # strict, never a measurement
    level = "strict" if behavioral else parts[1] if len(parts) > 1 and parts[1] else "light"
    minutes = parts[2] if len(parts) > 2 else str(SHORT_RUN if level in HEAVY else 30)
    if level not in LEVELS or not minutes.isdigit() or int(minutes) < 1:
        die(f"--check {spec!r}: level is one of {', '.join((*LEVELS, BEHAVIORAL_LEVEL))}, minutes a positive integer")
    if level in HEAVY and int(minutes) > SHORT_RUN:
        die(f"--check {spec!r}: a {level} check lasts at most {SHORT_RUN} minutes; split it")
    check: Json = {"name": parts[0], "level": level, "minutes": int(minutes), "cmd": cmd.strip()}
    if behavioral:
        check["behavioral"] = True
    if later:
        check["later"] = True
    return check


MILESTONE_RUN = re.compile(r"asan|ubsan|tsan|crash|fuzz|mutant", re.I)


def placed(spec: str, risk: str) -> Json:
    """A --check: sanitizer, crash, fuzz and mutant runs are milestone checks, save on CI and, at high
    risk, crash and TSan runs, which gate a format, durability or concurrency claim."""
    runs = {x.lower() for x in MILESTONE_RUN.findall(spec)}
    gate = spec.partition("=")[2].strip().startswith(CI_CHECK) or (
        risk in ("high", "critical") and runs <= {"crash", "tsan"}
    )
    return parse_check(spec, later=bool(runs) and not gate)


def gates(p: Json) -> list[Json]:
    return [x for x in p["checks"] if not x.get("later")]


SANITIZERS = {"address": "asan", "thread": "tsan", "undefined": "ubsan", "memory": "msan"}
SANITIZER_FLAG = re.compile(r"-fsanitize=([\w,-]+)")
SANITIZER_WORD = re.compile(r"(?<![a-z])([atm]|ub)san(?![a-z])|\b(address|thread|undefined|memory) ?sanitizer", re.I)
SANITIZER_KEY = re.compile(r"sanitiz\w*\s*:(.+)", re.I)  # a matrix or input naming them: `sanitizer: [address]`
SWITCHED_OFF = re.compile(r"^\s*-?\s*[\w-]+\s*:\s*(false|off|no|0|''|\"\")\s*$", re.I)  # `tsan: false`
YAML_COMMENT = re.compile(r"(?:^|\s)#.*")


def sanitizers(text: str) -> set[str]:
    """The sanitizers TEXT builds: -fsanitize= flags, and asan, tsan, ubsan and msan words (build
    types, directories, options) or their long names (ThreadSanitizer)."""
    found = {SANITIZERS[x] for flags in SANITIZER_FLAG.findall(text) for x in flags.split(",") if x in SANITIZERS}
    for short, long in SANITIZER_WORD.findall(text):
        found.add(f"{short}san".lower() if short else SANITIZERS[long.lower()])
    return found


def ci_sanitizers(repo: Path) -> dict[str, tuple[str, str]]:
    """The sanitizers REPO's GitHub workflows build, each with where (`ci.yml job tsan`) and the name
    a `ci:` check matches: the job's literal name, else its id, or NAME when the job calls a reusable
    workflow. Read line by line, without a YAML parser: comments and switched-off keys say nothing."""
    found: dict[str, tuple[str, str]] = {}
    for workflow in sorted((repo / ".github" / "workflows").glob("*.y*ml")):
        jobs: dict[str, Json] = {}
        job, level, depth, in_jobs = "", 0, 0, False
        for raw in workflow.read_text(errors="replace").splitlines():
            line = YAML_COMMENT.sub("", raw).rstrip()
            if not line.strip():
                continue
            indent = len(line) - len(line.lstrip())
            key, _, value = line.strip().lstrip("- ").partition(":")
            if indent == 0:
                in_jobs, job, level = key == "jobs", "", 0
                continue
            if in_jobs and indent == (level := level or indent):
                job, depth = key.strip(), 0
                jobs[job] = {"name": job, "uses": False, "builds": set()}
            elif job and indent == (depth := depth or indent):
                if key == "name" and value.strip() and "${{" not in value:
                    jobs[job]["name"] = value.strip().strip("'\"")
                jobs[job]["uses"] = jobs[job]["uses"] or key == "uses"
            if not job or SWITCHED_OFF.match(line):
                continue
            jobs[job]["builds"] |= sanitizers(line)
            if keyed := SANITIZER_KEY.search(line):
                words = re.findall(r"[a-z]+", keyed.group(1).lower())
                jobs[job]["builds"] |= {SANITIZERS[w] for w in words if w in SANITIZERS}
        for ident, j in jobs.items():
            where = f"{workflow.name} job {ident}" + (", a reusable workflow: NAME is its job's" if j["uses"] else "")
            for built in sorted(j["builds"]):
                found.setdefault(built, (where, "NAME" if j["uses"] else j["name"]))
    return found


def ci_owned(checks: list[Json], repo: Path) -> list[str]:
    """CHECKS' local gate checks that build a sanitizer REPO's CI builds too, each with the `ci:`
    check to use instead: the sanitizers and the platform matrix are CI's."""
    local = [
        (x, sanitizers(f"{x['cmd']} {x.get('build', '')}"))
        for x in checks
        if not x.get("later") and not x["cmd"].startswith(CI_CHECK)
    ]
    built = ci_sanitizers(repo) if any(found for _, found in local) else {}
    out: list[str] = []
    for check, found in local:
        if mine := sorted(found & set(built)):
            where, name = built[mine[0]]
            out.append(
                f"gate check {check['name']} builds {'/'.join(mine)} locally, which CI builds ({where}): "
                f"`--check '{check['name']}=ci:{name}'`"
            )
    return out


def declare_inputs(p: Json, pid: str, items: list[str]) -> None:
    """Applies `--inputs NAME=GLOBS` to the quest's checks: a job of that check is identified by the
    files under GLOBS (and the build files and paths its command names), not by the whole tree. An
    empty GLOBS clears them. At least one gate check keeps whole-tree identity: the build-test."""
    for item in items:
        name, sep, globs = item.partition("=")
        check = next((x for x in p["checks"] if x["name"] == name), None)
        if not sep or not name:
            die(f"--inputs NAME=GLOBS, not {item!r}")
        if check is None:
            die(f"--inputs {name}: {pid} has no check {name}")
        if check["cmd"].startswith(CI_CHECK):
            die(f"--inputs {name}: a CI check runs on GitHub at the exact commit; inputs scope jobs")
        check.pop("inputs", None)
        if csv(globs):
            check["inputs"] = csv(globs)
    if any(x.get("inputs") for x in p["checks"]) and all(x.get("inputs") for x in gates(p)):
        die(
            f"{pid}: every gate check declares --inputs; keep one without them, the build-test `land` runs at the exact code"
        )


def declare_builds(p: Json, pid: str, items: list[str]) -> None:
    """Applies `--build NAME=BUILD` to the quest's checks: `verify` queues that check with BUILD run
    first under light in the same checkout (`job submit --build`), part of its identity. An empty
    BUILD clears it."""
    for item in items:
        name, sep, build = item.partition("=")
        check = next((x for x in p["checks"] if x["name"] == name), None)
        if not sep or not name:
            die(f"--build NAME=BUILD, not {item!r}")
        if check is None:
            die(f"--build {name}: {pid} has no check {name}")
        if check["cmd"].startswith(CI_CHECK):
            die(f"--build {name}: a CI check runs on GitHub, which builds it")
        check.pop("build", None)
        if build.strip():
            check["build"] = build.strip()


def deferred(p: Json) -> list[Json]:
    return [x for x in p["checks"] if x.get("later")]


def edit_checks(p: Json, specs: list[str], later: list[str]) -> list[str]:
    """Applies `set --check SPECS --later LATER` by name: a named check is replaced in place or added,
    `NAME=` removes it, `--later ''` removes the deferred ones, and every other check stays. Returns
    the names it removed."""
    old = [x["name"] for x in p["checks"]]
    checks = [x for x in p["checks"] if not ("" in later and x.get("later"))]
    named: set[str] = set()
    for spec, is_later in [(x, False) for x in specs] + [(x, True) for x in later if x]:
        head, sep, cmd = spec.partition("=")
        name = head.split(":")[0]
        if name in named:
            die(f"--check {name}: named twice")
        named.add(name)
        at = next((i for i, x in enumerate(checks) if x["name"] == name), None)
        rest = [x for x in checks if x["name"] != name]
        if sep and not cmd.strip():
            if at is None:
                die(f"--check {name}=: the quest has no check {name} to remove")
            checks = rest
            continue
        new = parse_check(spec, later=True) if is_later else placed(spec, p["risk"])
        rest.insert(len(rest) if at is None else at, new)
        checks = rest
    p["checks"] = checks
    kept = {x["name"] for x in checks}
    return [x for x in old if x not in kept]


def lens_floor(risk: str, lenses: list[str]) -> list[str]:
    """The reviews RISK requires that LENSES lack: high and critical a code review, critical a design."""
    need = (
        []
        if risk in ("low", "normal") or set(lenses) & set(CODE_LENSES)
        else ["a code review (correctness, security or durability)"]
    )
    return need + (["a design review"] if risk == "critical" and "design" not in lenses else [])


CHECK_IDENTITY = ("cmd", "level", "behavioral", "build")  # a change to any is a changed check


def weakening(before: Json, after: Json) -> list[str]:
    """What a change to a quest's risk, lenses or checks removes from what it must pass."""
    out: list[str] = []
    if RISKS.index(after["risk"]) < RISKS.index(before["risk"]):
        out.append(f"risk {before['risk']} -> {after['risk']}")
    out += [f"lens {x} removed" for x in before["lenses"] if x not in after["lenses"]]
    new = {x["name"]: x for x in after["checks"]}
    for old in before["checks"]:
        kind = "deferred check" if old.get("later") else "gate check"
        now = new.get(old["name"])
        if now is None:
            out.append(f"{kind} {old['name']} removed")
        elif now.get("later") and not old.get("later"):
            out.append(f"gate check {old['name']} deferred")
        elif [now.get(k) for k in CHECK_IDENTITY] != [old.get(k) for k in CHECK_IDENTITY]:
            out.append(f"{kind} {old['name']} changed")
        elif now.get("inputs") and not set(old.get("inputs") or ["**"]) <= set(now["inputs"]):
            out.append(f"{kind} {old['name']} inputs narrowed to {','.join(now['inputs'])}")
    return out


def stem(glob: str) -> str:
    cuts = [i for i in (glob.find(ch) for ch in "*?[") if i >= 0]
    return glob[: min(cuts)] if cuts else glob


def overlap(a: list[str], b: list[str]) -> bool:
    """Whether two file sets may share a file (no globs means the whole repository): exact when one
    side names a file, by the globs' fixed prefixes when both are patterns."""

    def pair(x: str, y: str) -> bool:
        if stem(x) == x or stem(y) == y:  # a file: does the other side match it
            return fnmatch.fnmatch(x, y) or fnmatch.fnmatch(y, x)
        return stem(x).startswith(stem(y)) or stem(y).startswith(stem(x))

    if not a or not b:
        return True
    return any(pair(x, y) for x in a for y in b)


def outside(paths: list[str], globs: list[str]) -> list[str]:
    return [x for x in paths if not is_meta(x) and globs and not any(fnmatch.fnmatch(x, g) for g in globs)]


CRITERION = re.compile(r"^\s*[-*]\s*\**A\d+\b.*(?:\n[ \t]+\S.*)*", re.M)  # `- A1 ...` and its wrapped lines


def criteria_hash(c: Campaign, pid: str) -> str:
    """The quest file's criterion lines, hashed: editing them, not its prose, voids acceptances."""
    brief = c.home / c.meta / "quests" / f"{pid}.md"
    lines = CRITERION.findall(brief.read_text() if brief.exists() else "")
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()[:16]


def worktree_path(repo: Path, campaign: str, name: str) -> Path:
    return repo.parent / f"{repo.name}-wt" / campaign / name


def branches(c: Campaign, pid: str) -> list[tuple[str, str, str, str]]:
    """(name, branch, worktree, base) for the quest and its tasks."""
    p = c.quests[pid]
    out: list[tuple[str, str, str, str]] = []
    if p.get("branch"):
        out.append((pid, p["branch"], p.get("worktree", ""), p.get("base", "")))
    for task, t in sorted(p.get("tasks", {}).items()):
        if not t.get("merged"):  # a merged task's branch and worktree are gone; its journal is the quest's
            out.append((f"{pid}--{task}", t["branch"], t.get("worktree", ""), t.get("base", "")))
    return out
