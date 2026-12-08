"""The job commands (submit, list, show, log, rerun, cancel, prune), messages, and the cancel of a
quest's superseded queued jobs."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shlex
import sys
from collections.abc import Collection, Sequence
from pathlib import Path

from style import mark, paint, styled

from .campaign import Campaign, find_campaign, writing
from .core import (
    HEAVY,
    LIGHT_RUN,
    LONG_RUN,
    SHORT_RUN,
    STALE,
    TERMINAL,
    CampaignError,
    Json,
    csv,
    die,
    git,
    git_ok,
    jobs_dir,
    plural,
    read_json,
    section,
    stamp,
    stamp_time,
    write_json,
)
from .evidence import (
    JOB_ID,
    PATH_TOKEN,
    READY,
    Asker,
    campaign_at,
    criteria_for,
    evidence_hold,
    holders_of,
    main_code,
    mutant_head,
    mutant_moved,
    outside_roots,
    own_line,
    own_quest,
    ran_at,
    rerun_aim,
    rerun_asker,
    rerun_line,
    script_digests,
)
from .jobs import (
    FAILS_WITHOUT,
    all_jobs,
    ancestry,
    askers,
    attempt_dir,
    claim,
    fenced,
    finish,
    guards,
    load_job,
    matches_inputs,
    outsider,
    read_stamp,
    resolve_job,
    slot_code,
    slot_of,
    tag,
    unclaim,
)
from .journals import journal_text
from .mail import announce, inbox, leave_message, mailbox, peers, send_message
from .repo import ancestor, changed, code_tree, ever_on, frozen, is_meta, main_branch, rev, same_repo, toplevel
from .reuse import placed_at, raced, replaces, submit
from .reviews import EVIDENCE_GAPS, Gap, landing_gap_kinds
from .runner import beating, ensure_worker, reap, spawn
from .state import branches, campaigns
from .status import JOB_MARKS
from .wait import wait_for
from .worker import slot_cores

PARALLEL = re.compile(r"(?:\s-j\s*|--jobs[=\s]+|--parallel[=\s]+|\s-P\s*)(\d+)")
BACKGROUND = re.compile(r"(?<![&>|])&(?![&>])")  # a lone &: not &&, >&, &> or |&
LOOP_BODY = re.compile(r"\b(?:for|while|until)\b.*?\bdo\b(.*)\bdone\b", re.S)  # to the last done: loops nest
GNU_PARALLEL = re.compile(r"(?:^|[\s;&|(])parallel(?=\s)")


def copies(cmd: str) -> tuple[int, str]:
    """How many copies of its work a command visibly runs at once, and what shows it: its largest -j,
    --jobs, --parallel or -P N, its commands sent to the background, GNU parallel's one per CPU, or a
    loop that backgrounds each pass (counted as every CPU)."""
    ncpu = os.cpu_count() or 4
    if any(BACKGROUND.search(body) for body in LOOP_BODY.findall(cmd)):
        return ncpu, "a loop that sends each pass to the background"
    found = [(int(m.group(1)), m.group(0).strip()) for m in PARALLEL.finditer(cmd)]
    if GNU_PARALLEL.search(cmd) and not found:
        found.append((ncpu, "parallel, one copy per CPU"))
    if n := len(BACKGROUND.findall(cmd)):
        found.append((n, f"{plural(n, 'command')} in the background"))
    return max(found, default=(1, ""))


CTEST = re.compile(r"(?:^|[\s;&|(/])ctest(?=[\s;&|)]|$)")


def ctest_warning(cmd: str) -> str:
    """Why a command running ctest should say --stop-on-failure: ctest has no environment variable
    for it, and a suite that runs on past its first failure can run to its time cap."""
    if CTEST.search(cmd) and "--stop-on-failure" not in cmd:
        return "runs ctest without --stop-on-failure: it runs on past the first failure, up to its time cap"
    return ""


def quest_slot(c: Campaign, pid: str, repo: Path) -> str:
    """The build slot of a quest's jobs in REPO; the one in the quest's own repository is verify's."""
    name = f"{c.state['campaign']}-{pid}"
    return name if same_repo(repo, c.repo(c.quests[pid])) else f"{name}@{repo.name}"


def parse_ref(top: Path, item: str) -> tuple[str, Json]:
    name, sep, value = item.partition("=")
    if not sep or not re.fullmatch(r"[A-Za-z0-9_]+", name):
        die(f"--ref NAME=REF or NAME=PATH@REF, not {item!r}")
    where, at, ref = value.rpartition("@")
    repo = toplevel(Path(where).resolve()) if at and Path(where).is_dir() else top
    return name, {"repo": str(repo), "commit": rev(repo, ref if at and Path(where).is_dir() else value)}


def outside_inputs(command: str, repo: str) -> list[str]:
    """Paths in a command into another job's files or a checkout of its repository: inputs that are
    not part of the job's identity, so a rerun at the same code may see different files."""
    roots = outside_roots(repo)
    found: list[str] = []
    for token in PATH_TOKEN.findall(command):
        path = Path(token).expanduser().resolve()
        if any(path == r or path.is_relative_to(r) for r in roots):
            found.append(token)
    return list(dict.fromkeys(found))


def held(why: str, force: str = "pass --force") -> str:
    """What a hold says: why nothing was queued, and the two ways to release it, for the contributor
    and the lead alike."""
    return (
        f"held: {why}. Evidence runs once per round: the contributor iterates in its worktree under `quiet "
        f"light`, then commits State {READY} at the head; or {force}"
    )


SUBMIT_FLAGS = (
    "--ref",
    "--for",
    "--fails-without",
    "--quest",
    "--task",
    "--inputs",
    "--build",
    "--slot",
    "--commit",
    "--level",
    "--after",
)


def parsed_submit(spec: Json, a: argparse.Namespace, ids: list[str]) -> str:
    """What job submit understood, one line per part: its command and the options that shape the job."""
    refs = ", ".join(f"{k}={Path(r['repo']).name}@{r['commit'][:12]}" for k, r in spec.get("refs", {}).items())
    options = {
        "level": f"{spec['level']} ({spec['minutes']} min)",
        "commit": (spec.get("commit") or "")[:12],
        "quest": spec.get("quest"),
        "task": spec.get("task"),
        "inputs": ",".join(spec.get("inputs", [])),
        "for": ",".join(ids),
        "fails-without": "its log must show a test that ran and failed" if a.fails_without else "",
        "ref": refs,
        "cwd": spec.get("cwd"),
        "slot": spec.get("slot"),
        "build": spec.get("build"),
        "cpus": spec.get("cpus"),
        "after": ",".join(spec.get("after", [])),
        "env": " ".join(f"{k}={v}" for k, v in spec["env"].items()),
    }
    shown = "  ".join(f"{k}: {v}" for k, v in options.items() if v)
    return f"command: {spec['cmd']}\noptions: {shown}"


def cmd_job_submit(a: argparse.Namespace) -> int:
    cmd = a.cmd[1:] if a.cmd and a.cmd[0] == "--" else a.cmd
    if not cmd:
        die("give the command after --")
    command = cmd[0] if len(cmd) == 1 else shlex.join(cmd)
    cap = SHORT_RUN if a.level in HEAVY else LIGHT_RUN if LONG_RUN.search(command) else 0
    minutes = a.minutes or (SHORT_RUN if a.level in HEAVY else 30)
    if cap and minutes > cap and not a.long:
        what = f"a {a.level} job" if a.level in HEAVY else "a light fuzz or soak, its build included,"
        die(f"{what} lasts at most {cap} minutes: one job per row, or --long REASON to defer it")
    if a.long and a.criteria:
        die("a --long job is deferred: it proves no criterion before landing")
    spec: Json = {
        "cmd": command,
        "level": a.level,
        "minutes": minutes,
        "priority": -1 if a.long else a.priority or 0,
        **({"long": a.long} if a.long else {}),
        "after": csv(a.after),
        "retries": a.retries,
        **({"retry_failed": True} if a.retries else {}),
        "keep": a.keep,
        "slot": a.slot or "",
        **({"build": a.build} if a.build else {}),
        **({"inputs": csv(a.inputs)} if a.inputs and csv(a.inputs) else {}),
    }
    spec["env"] = dict(x.split("=", 1) for x in a.env)
    cwd = Path.cwd()
    default_ref = "HEAD"
    repo = Path(a.repo).resolve() if a.repo else cwd
    c: Campaign | None = None
    p: Json = {}
    if (a.criteria or a.fails_without or a.task) and not a.quest:
        die("--for, --fails-without and --task name a quest's: add --quest ID")
    if a.fails_without and not (a.criteria or a.task):
        die("--fails-without needs --for (the criteria whose test fails without the fix) or --task (a task's probe)")
    if a.fails_without:
        spec["fails_without"] = FAILS_WITHOUT
    ids: list[str] = []
    if a.quest:
        c = find_campaign(cwd)
        p = c.quest(a.quest)
        spec.update(quest=a.quest, campaign=c.ident)
        ids = criteria_for(c, a.quest, a.criteria or "")
        repo = Path(a.repo).resolve() if a.repo else c.repo(p)
        default_ref = p.get("branch") or "HEAD"
        if a.task:
            task = p.get("tasks", {}).get(a.task)
            if task is None:
                die(f"{a.quest} has no task {a.task}")
            spec["task"], default_ref = a.task, task["branch"]
        if a.priority is None and not a.long and a.level == "light" and p["status"] in ("active", "review"):
            spec["priority"] = 1  # direct-path evidence, as verify's gate checks; measurements keep 0
    if a.unversioned or not git_ok(repo, "rev-parse", "--git-dir"):
        here = toplevel(repo) if git_ok(repo, "rev-parse", "--git-dir") else repo  # a ref names its own commit
        spec.update(repo="", commit="", cwd=str(Path(a.cwd or cwd).resolve()))
        spec["refs"] = dict(parse_ref(here, x) for x in a.ref)
    else:
        top = toplevel(repo)
        invoking = top
        if git_ok(cwd, "rev-parse", "--git-dir") and git(
            cwd, "rev-parse", "--path-format=absolute", "--git-common-dir"
        ) == git(top, "rev-parse", "--path-format=absolute", "--git-common-dir"):
            invoking = toplevel(cwd)
        spec.update(repo=str(top), commit=rev(invoking if a.commit else top, a.commit or default_ref))
        spec["refs"] = dict(parse_ref(top, x) for x in a.ref)
        rel = a.cwd if a.cwd is not None else (os.path.relpath(cwd, invoking) if cwd.is_relative_to(invoking) else "")
        spec["cwd"] = "" if rel == "." else rel
        if c and not (a.slot or a.fresh or a.keep) and p["risk"] != "critical":
            spec["slot"] = quest_slot(c, a.quest, top)  # the quest's build: a busy slot is waited for
        if not a.commit and not a.quest and git(top, "status", "--porcelain", "--untracked-files=no"):
            print(
                f"note: uncommitted changes in {top} are not in the job; it runs {spec['commit'][:12]}", file=sys.stderr
            )
    if spec.get("inputs") and not (
        spec.get("commit") and matches_inputs(Path(spec["repo"]), spec["commit"], spec["inputs"])
    ):
        die(f"--inputs {','.join(spec['inputs'])} match no file at the job's commit")
    outside = outside_inputs(command, spec.get("repo", ""))
    if outside:
        print(
            f"warning: {', '.join(outside)} {'is' if len(outside) == 1 else 'are'} outside this job's own checkout, so "
            "not part of its identity: a rerun at the same code may see other files. Build it in this job, or pass "
            "another repository with --ref NAME=PATH@REF",
            file=sys.stderr,
        )
    if warning := ctest_warning(command):
        print(f"warning: this job {warning}", file=sys.stderr)
    light_work = [x for x, light in ((command, a.level == "light"), (a.build or "", bool(a.build))) if light]
    n, shown = max((copies(x) for x in light_work), default=(1, ""))
    if a.cpus:
        spec["cpus"] = a.cpus
    elif n > max(1.0, slot_cores()):  # one copy fits any slot: a host with under a core a slot warns of none
        print(
            f"warning: this light job runs {shown}, more than a light slot's {slot_cores():g} cores: --cpus N "
            "declares them, else the worker charges it the slots it is measured using",
            file=sys.stderr,
        )
    if a.quest and spec.get("commit"):
        spec["scripts"] = script_digests(command, spec["repo"])
        if spec["scripts"]:
            print(
                f"note: the bytes of {', '.join(spec['scripts'])} are part of this evidence job's identity: "
                "a changed script is another job",
                file=sys.stderr,
            )
    if ids and not spec.get("commit"):
        die("an unversioned job is never evidence: drop --for")
    holders = [(c, a.quest, False)] if c is not None and ids and not a.force else []
    kind, why = evidence_hold(c, spec, holders)
    if kind == "held":
        print(f"campaign: --for {','.join(ids)} {held(why)}", file=sys.stderr)
        return 1
    print(parsed_submit(spec, a, ids), file=sys.stderr)
    stray: list[str] = [x for x in cmd if x in SUBMIT_FLAGS] if len(cmd) > 1 else []
    if stray:
        print(
            f"warning: {', '.join(stray)} after -- belong{'s' if len(stray) == 1 else ''} to the command, not to "
            "job submit: put options before --",
            file=sys.stderr,
        )
    spec["cmux"] = os.environ.get("CMUX_WORKSPACE_ID", "")
    spec["what"] = a.what or command[:60] + (f" at {spec['commit'][:12]}" if spec.get("commit") else "")
    spec.setdefault("quest", "")
    if "campaign" not in spec:
        spec["campaign"] = ""
        with contextlib.suppress(CampaignError):
            spec["campaign"] = find_campaign(Path.cwd()).ident
    jid, reused = submit(spec, force=a.force)
    if c is not None and ids:
        tag(jid, c.ident, a.quest, ids, a.fails_without)
    print(jid)  # only the id: scripts capture it
    if reused:  # a queued job asked for at a higher priority moves up, never down
        old = lift_queued(jid, int(spec["priority"]))
        said = f"reused {jid}" if old is None else f"reused queued job {jid}, priority {old} -> {spec['priority']}"
        print(said, file=sys.stderr)
    if spec["quest"]:
        retire(c, [own_quest(spec, c)], newer=[jid])
    if a.sync:
        job = resolve_job(jid)
        if job["state"].get("state") == "queued" and claim(job):
            spawn(["_run", str(job["dir"])], job["dir"] / "runner.log").wait()
        return wait_for([jid], any_one=False, timeout=0)
    ensure_worker()
    return 0


def given_up(job: Json) -> bool:
    """Whether a --retries job ended failed, timed out or interrupted: it used its tries and stays so."""
    return int(job["spec"].get("retries", 0)) > 0 and job["state"].get("state") in ("failed", "timeout", "interrupted")


def cmd_job_list(a: argparse.Namespace) -> int:
    reap()
    ident = ""
    if not a.all:  # this campaign's jobs, where one is found
        with contextlib.suppress(CampaignError):
            ident = find_campaign(Path.cwd()).ident
    shown = 0
    for j in all_jobs():
        s, st = j["spec"], j["state"]
        if (a.quest and s.get("quest") != a.quest) or (a.state and st.get("state") != a.state):
            continue
        if a.failed and not given_up(j):
            continue
        if ident and s.get("campaign") != ident:
            continue
        if not shown:
            print(
                paint(f"{'' if not styled() else '   '}{'JOB':20}  {'STATE':11} {'LEVEL':9} {'QUEST':14} WHAT", "dim")
            )
        shown += 1
        exit_code = "" if st.get("exit") is None else f" exit {st['exit']}"
        if a.failed:
            exit_code += f", {st.get('attempt', 1)} tries; campaign job log {j['id']}"
        state = st.get("state", "?")
        color, emoji = JOB_MARKS.get(state, ("dim", "❔"))
        print(
            f"{mark(emoji)}{j['id']}  {paint(f'{state:11}', color)} {s.get('level', '?'):9} {s.get('quest') or '-':14} {s.get('what', '')}{exit_code}"
        )
    if not shown:
        print("no jobs" + (" of this campaign (--all lists every campaign's)" if ident else ""))
    return 0


def cmd_job_show(a: argparse.Namespace) -> int:
    j = resolve_job(a.job)
    ad = attempt_dir(j)
    print(
        json.dumps(
            {
                "id": j["id"],
                "spec": j["spec"],
                "state": j["state"],
                **({"raced": why} if (why := raced(j)) else {}),
                "log": str(ad / "log"),
                "out": str(ad / "out"),
            },
            indent=2,
            default=str,
        )
    )
    return 0


def cmd_job_log(a: argparse.Namespace) -> int:
    log = attempt_dir(resolve_job(a.job)) / "log"
    lines = log.read_text(errors="replace").splitlines() if log.exists() else []
    print("\n".join(lines[-a.lines :]))
    return 0


def message_target(text: str) -> tuple[str, str]:
    """(campaign name, quest id) from ID, NAME:ID, NAME: (its lead) or : (this campaign's)."""
    name, sep, pid = text.rpartition(":")
    return (name, pid) if sep else ("", text)


def cmd_message(a: argparse.Namespace) -> int:
    """Sends a message to a quest or a lead, from anywhere; or (the lead) closes one."""
    name, pid = message_target(a.quest)
    whom = pid or "the lead"
    if a.close:
        if not a.reason:
            die("closing a message needs --reason R")
        with writing() as c:
            if name and name != c.name:
                die(f"close {name}'s messages from its home ({name}'s main checkout, or -C)")
            record = c.quest(pid) if pid else c.state
            message = next((m for m in inbox(c, pid) if m["id"] == a.close), None)
            if message is None:
                die(f"{whom} has no open message {a.close}")
            record.setdefault("messages", []).append({**message, "closed": a.reason})
            if pid:
                record["updated"] = stamp()
            c.save(f"campaign: close {a.close} for {whom}")
            (mailbox(c, pid) / f"{a.close}.json").unlink()
        print(f"{whom}: {a.close} closed")
        return 0
    if not a.text:
        die("give the message's text")
    here: Campaign | None = None
    lost = ""
    try:
        here = find_campaign(Path.cwd())
    except CampaignError as e:
        lost = str(e)
    if name and name not in campaigns() and here is not None and name in peers(here):
        uid = send_message(here, name, pid, a.text, a.by)
        print(f"{uid} for {name}:{pid or ''} queued in {here.name}'s outbox (`campaign wait` there fetches it)")
        return 0
    if name and here is not None and name == here.name:
        c = here
    elif name:
        other = campaigns().get(name)
        if other is None:
            die(
                f"no campaign {name} on this machine or among the peers (`campaign status --all`, `campaign config peers`)"
            )
        c = Campaign(Path(other["home"]), name)
    elif here is not None:
        c = here
    else:
        die(f"{lost}; or address the message as NAME:ID or NAME:")
    if pid:
        p = c.quest(pid)
        if p["status"] in ("landed", "dropped"):
            die(
                f"{pid} is {p['status']}: a finding about it is a new quest; tell the lead (`campaign message {c.name}: ...`)"
            )
    nid = leave_message(c, pid, a.text, a.by, wake=False)
    then = "its journal answers it by that id, or the lead closes it" if pid else "the lead closes it"
    print(f"{nid} for {whom}: {then}")
    message = read_json(mailbox(c, pid) / f"{nid}.json") or {}
    why = announce(c, mailbox(c, pid) / f"{nid}.json", message, whom, shown=True) if message else "the message is gone"
    if why and name and name != (here.name if here else ""):
        print(f"campaign: {nid} waits in {c.name}'s mailbox unannounced ({why}); it is retried", file=sys.stderr)
    return 0


LANDING_PRIORITY = 3  # a landing quest's reruns at a merge from main: above gate checks (2), so it never chases main


def own_head(repo: Path, head: str, main: str) -> str:
    """The quest's own last commit under HEAD's merges from MAIN and campaign-record commits; "" when
    HEAD holds no merge from main above it."""
    own, merged = head, False
    while not ancestor(repo, own, main):  # on main: the walk left the quest's own commits
        parents = git(repo, "rev-list", "--parents", "-n1", own).split()[1:]
        if len(parents) == 2 and ancestor(repo, parents[1], main):
            own, merged = parents[0], True
        elif len(parents) == 1 and all(is_meta(x) for x in changed(repo, parents[0], own)):
            own = parents[0]
        else:
            return own if merged else ""
    return ""


def at_landing(c: Campaign, pid: str) -> list[Gap] | None:
    """The gaps at the quest's branch head when they are only evidence a merge from main voided (its
    criteria and checks were met at its own commit below the merge); None when anything else is
    missing, or no merge from main is in the way. Its reruns run at LANDING_PRIORITY."""
    p = c.quests.get(pid)
    if p is None or p.get("status") not in ("active", "review") or not p.get("branch"):
        return None
    with contextlib.suppress(CampaignError):
        repo = c.repo(p)
        main = main_branch(repo)
        head = rev(repo, p["branch"])
        own = own_head(repo, head, main)
        if not own:
            return None
        with frozen():
            before = landing_gap_kinds(c, pid, own, final=True, ci=False)
            now = landing_gap_kinds(c, pid, head, final=True, ci=False)
        if not any(g.kind in EVIDENCE_GAPS for g in before) and all(g.kind in (*EVIDENCE_GAPS, "main") for g in now):
            return now
    return None


def cmd_job_rerun(a: argparse.Namespace) -> int:
    """The same jobs (command, level, directory, environment, other repositories) at another commit:
    by default the head of their quest's branch, in whichever of the job's repositories holds it
    (its own or a `--ref`'s), else of their repository."""
    c: Campaign | None = None
    with contextlib.suppress(CampaignError):
        c = find_campaign(Path.cwd())
    rerun_jobs(a.jobs, a.commit, a.minutes, c)
    return 0


def held_rerun(job: Json, why: str, gate: bool, asker: tuple[str, str]) -> str:
    """What a held rerun says: the job, what it proves (for ASKER, when tagged for it), the hold, and
    its own way past it (GATE: a gate check's)."""
    spec, tags = job["spec"], job.get("tags", [])
    if gate:
        what = f"is {spec.get('quest')}'s gate check"
    else:
        tag = next((x for x in tags if (x["campaign"], x["quest"]) == asker), tags[0])
        what = f"is evidence for {tag['quest']} {','.join(tag['for'])}"
    force = (
        "submit a new mutant at the round's end"
        if spec.get("fails_without")
        else f"`campaign verify {spec.get('quest')} --force`"
        if gate
        else "submit it again with `job submit --force`"
    )
    return f"{job['id']} {what}: {held(why, force)}"


def builds(jid: str, found: dict[str, Json], specs: dict[str, Json], c: Campaign | None, at: str | None) -> None:
    """Adds to FOUND and SPECS the passed slot builds JID runs on (`guards`) that its rerun must build
    again, and theirs in turn: all of them when the rerun moves it to new code, else those whose outputs
    the slot no longer holds for it (`outsider`, the backstop's rule). Reuse then builds each afresh."""
    spec = specs[jid]
    moving = slot_code(rerun_aim(c, spec, at, found)[0]) != slot_code(spec)
    lines = read_stamp(slot_of(spec)) if slot_of(spec) else []
    mine = ancestry(spec)
    after = {x: resolve_job(x) for x in spec.get("after", []) if x not in found}
    for b in (x for x in guards(spec, after) if x["state"].get("state") == "done"):
        why = "it moves to new code" if moving else outsider(b, lines, mine)
        if why:
            found[b["id"]], specs[b["id"]] = b, dict(b["spec"])
            print(f"rerunning {b['id']} too, the slot build {jid} runs on: {why}")
            builds(b["id"], found, specs, c, at)


def rerun_jobs(
    jobs: list[str], at: str | None = None, minutes: int | None = None, c: Campaign | None = None, *, hold: bool = True
) -> list[str]:
    """`job rerun`: returns the new (or reused) job ids. Every job passes `evidence_hold` before any
    is queued (with HOLD off, `land`'s own reruns skip its tables): a fails-without job that still
    holds queues nothing. A quest's light evidence rerun at its head while it is `at_landing` runs at
    LANDING_PRIORITY; every other job keeps its priority."""
    found = {j["id"]: j for j in map(resolve_job, jobs)}
    specs = {jid: dict(j["spec"]) for jid, j in found.items()}
    if c is None:
        with contextlib.suppress(CampaignError):
            c = find_campaign(Path.cwd())
    if minutes is not None and minutes <= 0:
        die("--minutes is a positive number")
    minutes = minutes or 0  # 0: each job keeps its own
    for jid, spec in specs.items() if minutes else ():  # a job that timed out, given the time it needs
        heavy = spec["level"] in HEAVY
        cap = SHORT_RUN if heavy else LIGHT_RUN if LONG_RUN.search(spec["cmd"]) else 0
        if cap and minutes > cap and not spec.get("long"):
            die(f"{jid}: a {spec['level']} job lasts at most {cap} minutes: one job per row, or submit it --long")
        spec["minutes"] = minutes
    for jid in list(specs):  # a job reruns on fresh slot builds: moved to new code, or no longer held
        builds(jid, found, specs, c, at)
    order: list[str] = []

    def visit(jid: str) -> None:  # a job after its prerequisites, so a rerun chain keeps its order
        if jid not in order:
            for x in specs[jid].get("after", []):
                if x in specs:
                    visit(x)
            order.append(jid)

    for jid, spec in specs.items():
        visit(jid)
        if not spec.get("commit"):
            die(f"{jid} is unversioned: submit it again")

    aims = {jid: rerun_aim(c, specs[jid], at, found) for jid in order}
    known: dict[str, str] = {}  # what each rerun's id will be, where the hold already knows it
    refused: list[str] = []
    for jid in order:  # every job passes the hold before any is queued
        spec = aims[jid][0]
        after = [known.get(x, "(new)") if x in found else x for x in spec["after"]]
        holders = holders_of(found[jid], c) if hold else []
        asker = own_quest(spec, c)  # the quest whose line it runs on (`rerun_aim`)
        kind, said = evidence_hold(c, {**spec, "after": after}, holders, found[jid])
        if kind == "valid":
            print(f"{jid} still holds at {said[:12]}: the code its mutation reverts is unchanged, so it stays evidence")
            known[jid] = jid
            del specs[jid]
        elif kind == "held":
            refused.append(held_rerun(found[jid], said, any(gate for _, _, gate in holders), asker))
        else:
            known[jid] = said if kind == "reused" else "(new)"
    if refused:
        die("\n".join(refused))
    order = [x for x in order if x in specs]
    if not at and (old := [jid for jid in order if specs[jid].get("fails_without")]):
        die(
            f"{', '.join(old)} must fail at the code without the fix: at the quest's head they run the fix; "
            "name that code with --commit"
        )
    for jid in order:  # every job is checked before any is queued
        spec = specs[jid]
        branch, home, lines = rerun_line(c, spec, at)
        if not branch or home is None:
            continue
        mine = same_repo(Path(spec["repo"]), home)
        moving = (
            [spec["commit"]]
            if mine
            else [r["commit"] for r in spec["refs"].values() if same_repo(Path(r["repo"]), home)]
        )
        for x in moving:
            if not ever_on(home, x, lines):
                die(
                    f"{jid} ran at {x[:12]}, which was never on {', '.join(lines)} (a mutant or scratch commit?): "
                    f"moving it to {branch} would drop that change. Pass --commit {x[:12]} to keep it, or "
                    f"--commit {branch} to move it"
                )
    askers = {jid: rerun_asker(c, specs[jid], at) for jid in order}
    landing = {  # the quests at landing whose own line these reruns run on
        a
        for a in set(askers.values())
        if c is not None
        and a[0] == c.ident
        and a[1] in c.quests
        and (not at or at == c.quests[a[1]].get("branch"))
        and at_landing(c, a[1]) is not None
    }
    renamed: dict[str, str] = {}
    builds_of = {  # the slot builds of this rerun's jobs: each reruns for its own slot
        x
        for s in specs.values()
        for x in s.get("after", [])
        if x in specs and slot_of(s) and slot_of(specs[x]) == slot_of(s)
    }
    ids: list[str] = []
    for jid in order:
        spec, ended = aims[jid]
        home = rerun_line(c, spec, at)[1]
        for x in ended:  # a predecessor that ended unpassed would skip the rerun again
            print(f"{jid}: no longer after {x}, which ended {resolve_job(x)['state'].get('state')}")
        spec["after"] = [renamed.get(x, x) for x in spec["after"]]
        lifted = (
            c is not None
            and askers[jid] in landing
            and spec["level"] not in HEAVY
            and int(spec.get("priority", 0)) >= 1
        )  # the quest's own direct-path evidence and gate checks; measurements and deferred work keep theirs
        if lifted:
            spec["priority"] = max(int(spec["priority"]), LANDING_PRIORITY)
        new, reused = submit(spec, build=jid in builds_of)
        if lifted and reused:  # a rerun queued before the quest reached landing moves up with it
            lift_queued(new, int(spec["priority"]))
        for t in found[jid].get("tags", []):  # the rerun proves what the job proved
            tag(new, t["campaign"], t["quest"], t["for"], t["fails_without"])
        renamed[jid] = new
        moved = "".join(
            f", {k} at {r['commit'][:12]}"
            for k, r in spec.get("refs", {}).items()
            if home and same_repo(Path(r["repo"]), home)
        )
        print(f"{new}" + (" (reused)" if reused else "") + f": {jid} at {spec['commit'][:12]}{moved}")
        ids.append(new)
    retire(c, {own_quest(specs[x], c) for x in order if specs[x].get("quest")}, newer=ids)
    ensure_worker()
    return ids


# Superseded jobs (docs/v3/superseded-cancel.md): a quest's queued job that no quest asking for it can
# use any more is cancelled, with its reason, when its quest queues jobs or lands.

DEFERRED_CHECK = re.compile(r"\S+ deferred check \S+ at ")  # `land` and `verify --deferred` queue them


def done_with(job: Json, asker: Asker, c: Campaign | None, cited: dict[Asker, set[str]]) -> str:
    """Why quest ASKER can no longer use queued JOB, or "" while it may, or when nothing tells: no
    quest, a quest no campaign here holds, or one not started. A landed quest is done with what it
    queued before its landing; a live one with a job its current Evidence rows do not cite whose
    result cannot count at its head: by evidence's rule for a fails-without job (`mutant_moved`),
    else its code, on the head's own line, short of main's code (`main_code`, a reference), and not
    carried to the head (`placed_at`). CITED caches each quest's cited jobs."""
    ident, pid = asker
    h = campaign_at(ident, c) if pid else None
    if h is None or pid not in h.quests:
        return ""
    p, spec = h.quests[pid], job["spec"]
    with contextlib.suppress(CampaignError, OSError, KeyError, ValueError):
        if p["status"] == "landed":
            final = [x.get("recorded") or x["at"] for x in p.get("landed", []) if x.get("final")]
            return "quest landed" if final and float(spec.get("submitted") or 0) < stamp_time(final[-1]) else ""
        if p["status"] not in ("active", "review", "blocked") or not spec.get("commit"):
            return ""
        if asker not in cited:
            journals = (journal_text(h, name, branch) for name, branch, _, _ in branches(h, pid))
            cited[asker] = {x for text in journals for x in JOB_ID.findall(section(text, "Evidence"))}
        if job["id"] in cited[asker]:
            return ""
        own = asker == own_quest(spec, c)
        head = mutant_head(h, spec if own else {**spec, "quest": pid, "task": ""})
        repo, commit = Path(spec["repo"]), spec["commit"]
        if not head:
            return ""
        if spec.get("fails_without"):
            moved = mutant_moved(spec, head, p)
            return (
                f"the code its mutation reverts, or its test, changed by {head[:12]} ({', '.join(moved[:4])})"
                if moved
                else ""
            )
        if commit == head or not ancestor(repo, commit, head) or main_code(repo, commit, head, p):
            return ""
        then = ran_at(repo, own_line(repo, spec, p, head) if own else head, int(float(spec.get("submitted") or 0)))
        if then and then != commit and ancestor(repo, commit, then) and not placed(spec, then, p):
            return ""  # queued behind the head on purpose: an A/B side, a bisect step, a reviewed commit
        return "" if placed(spec, head, p) else f"{pid}'s head moved to {head[:12]}"
    return ""


def placed(spec: Json, commit: str, quest: Json) -> bool:
    """`placed_at` for a queued job; a code tree git cannot read raises, so the job is kept."""
    code_tree(Path(spec["repo"]), commit)
    return placed_at(spec, commit, merged=True, files=quest["files"])


def superseded(job: Json, c: Campaign | None, cited: dict[Asker, set[str]], newer: Sequence[Json] = ()) -> str:
    """Why queued quest JOB is of no use to anyone, or "": every quest that asked for it (its own,
    each it is tagged for, each a reuse handed it to) is done with it (`done_with`). A job with no
    quest, a --long job and a deferred landing check never are. The reason names the job of NEWER that replaces
    it (`replaces`), when one does. A --long job is deferred like a landing check; a job whose askers
    cannot be read is kept."""
    spec, others = job["spec"], askers(job)
    if job["state"].get("state") != "queued" or not spec.get("quest") or others is None:
        return ""
    if spec.get("long") or DEFERRED_CHECK.match(spec.get("what", "")):
        return ""
    tagged = [(t["campaign"], t["quest"]) for t in job.get("tags", [])]
    reasons = [done_with(job, a, c, cited) for a in dict.fromkeys([own_quest(spec, c), *tagged, *others])]
    if not all(reasons):
        return ""
    by = [n["id"] for n in newer if replaces(job, n)]
    return f"superseded by {by[-1]}" if by and reasons[0] != "quest landed" else reasons[0]


def retire(c: Campaign | None, quests: Collection[Asker], newer: Collection[str] = ()) -> list[tuple[str, str]]:
    """Cancels C's own queued jobs of QUESTS that are `superseded`, NEWER (the jobs just queued) aside,
    each with its reason on its record; one a kept pending job runs --after is kept. Each is judged
    again once claimed (askers and Evidence read afresh), so an asker recorded meanwhile
    (`reuse.handed`) keeps it; both writes need the claim still retire's, checked and written under
    the reaper's lock (`fenced`). Prints each and the count, and returns (job, reason) per cancel.
    Running jobs finish: their result may serve reuse."""
    jobs = all_jobs()
    fresh = [j for j in jobs if j["id"] in newer]
    cited: dict[Asker, set[str]] = {}
    found: dict[str, str] = {}
    ident = c.ident if c is not None else ""
    for j in jobs:
        mine = {own_quest(j["spec"], c), *((t["campaign"], t["quest"]) for t in j.get("tags", []))}
        swept = ident and j["spec"].get("campaign") == ident and j["id"] not in newer
        swept = swept and j["state"].get("state") == "queued" and mine & set(quests)
        if swept and (why := superseded(j, c, cited, fresh)):
            found[j["id"]] = why
    pending = [j for j in jobs if j["state"].get("state") not in TERMINAL]
    kept = True
    while kept:  # a job a kept job waits on is kept, and so on
        kept = False
        for w in pending:
            for x in w["spec"].get("after", []) if w["id"] not in found else []:
                if found.pop(x, ""):
                    print(f"kept {x}: {w['id']} waits on it", file=sys.stderr)
                    kept = True
    done: list[tuple[str, str]] = []
    waited: set[str] = set()  # what a job kept below waits on
    for jid in sorted(found, reverse=True):  # a waiter, queued later, before the jobs it waits on
        why, j = found[jid], load_job(jobs_dir() / jid)
        if jid in waited or j["state"].get("state") != "queued" or not claim(j, retiring=True):
            waited.update(j["spec"].get("after", []))
            if jid in waited:
                print(f"kept {jid}: a job kept meanwhile waits on it", file=sys.stderr)
            continue
        token = load_job(j["dir"])["state"]
        with beating(j["dir"] / "heartbeat", limit=4 * STALE):  # a claim like a runner's: stale, it is reaped
            again = superseded({**load_job(j["dir"]), "state": j["state"]}, c, {}, fresh)
        with fenced(j, token) as ours:  # the reaper's lock: its check and write are one step
            if ours and not again:  # an asker or a row since
                unclaim(j)
            elif ours:
                finish(load_job(j["dir"]), -1, "cancelled", note=why)
        if not ours or not again:  # a reaper took the claim, or holds it: it decides
            waited.update(j["spec"].get("after", []))
            kept = "kept" if ours else "left (a reaper took its claim)"
            print(
                f"{kept} {jid}: " + ("asked for while it was judged" if not again else "not cancelled"), file=sys.stderr
            )
            continue
        done.append((jid, why))
        print(f"superseded {jid} ({j['spec'].get('what', '')[:60]}): cancelled, {why}", file=sys.stderr)
    if done:
        print(f"campaign: cancelled {plural(len(done), 'queued job')} no quest can use any more", file=sys.stderr)
    return done


def lift_queued(jid: str, priority: int) -> int | None:
    """Raises a still-queued job's priority to PRIORITY, never lowering it; returns the priority it
    had when raised, else None."""
    d = jobs_dir() / jid
    spec, state = read_json(d / "spec.json"), read_json(d / "state.json")
    if not (spec and state and state.get("state") == "queued" and int(spec.get("priority", 0)) < priority):
        return None
    write_json(d / "spec.json", {**spec, "priority": priority})
    return int(spec.get("priority", 0))


def cmd_job_cancel(a: argparse.Namespace) -> int:
    j = resolve_job(a.job)
    state = j["state"].get("state")
    if state not in ("queued", "running"):
        die(f"{a.job} is {state}")
    if state == "queued" and claim(j):
        finish(load_job(j["dir"]), -1, "cancelled")
    else:
        (j["dir"] / "cancel").touch()
    print(f"{a.job}: cancelling")
    return 0
