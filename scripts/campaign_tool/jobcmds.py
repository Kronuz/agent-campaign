"""The job commands (submit, list, show, log, rerun, cancel, prune) and messages."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shlex
import sys
from pathlib import Path

from style import mark, paint, styled

from .campaign import Campaign, find_campaign, placed, writing
from .core import (
    HEAVY,
    LIGHT_RUN,
    LONG_RUN,
    SHORT_RUN,
    CampaignError,
    Json,
    csv,
    die,
    git,
    git_ok,
    jobs_dir,
    plural,
    read_json,
    stamp,
    write_json,
)
from .evidence import (
    PATH_TOKEN,
    READY,
    criteria_for,
    evidence_hold,
    holders_of,
    job_ok_or_pending,
    outside_roots,
    own_quest,
    rerun_aim,
    rerun_asker,
    rerun_line,
    script_digests,
)
from .jobs import (
    FAILS_WITHOUT,
    all_jobs,
    at_code,
    attempt_dir,
    claim,
    finish,
    guards,
    job_dirs,
    job_key,
    job_of,
    load_job,
    matches_inputs,
    moved_since,
    resolve_job,
    slot_code,
    slot_of,
    tag,
)
from .mail import deliver, inbox, mailbox, peers, push_outbox, put, queue_message, sending
from .repo import ancestor, changed, ever_on, frozen, is_meta, main_branch, main_checkout, rev, same_repo, toplevel
from .reuse import enqueue, keyed, raced, reuse, submit
from .reviews import EVIDENCE_GAPS, Gap, converge_gate, landing_gap_kinds
from .runner import behavioral, ensure_worker, reap, refused_again, slot_claim, spawn, unqueued
from .state import campaigns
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


def lasting(checkout: Path) -> Path:
    """The checkout a job records for CHECKOUT's repository: its main worktree, which outlives every
    other checkout (a job's own is removed when that job ends); CHECKOUT itself when there is none."""
    main = main_checkout(checkout).resolve()
    return main if same_repo(main, checkout) else checkout


def parse_ref(top: Path, item: str) -> tuple[str, Json]:
    name, sep, value = item.partition("=")
    if not sep or not re.fullmatch(r"[A-Za-z0-9_]+", name):
        die(f"--ref NAME=REF or NAME=PATH@REF, not {item!r}")
    where, at, ref = value.rpartition("@")
    repo = toplevel(Path(where).resolve()) if at and Path(where).is_dir() else top
    return name, {"repo": str(lasting(repo)), "commit": rev(repo, ref if at and Path(where).is_dir() else value)}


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
    "--behavioral",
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


def unrunnable(cmd: list[str]) -> str:
    """Why job submit refuses CMD, whose first word names no program (it would exit 127), and the form that runs."""
    words = cmd[0].split() + cmd[1:]
    if words[0].startswith("-"):
        cut = words.index("--") if "--" in words else len(words)
        rest = shlex.join(words[cut + 1 :]) or "COMMAND"
        return (
            f"the command starts with {words[0]!r}: job submit's options go before --, "
            f"as campaign job submit {shlex.join(words[:cut])} -- {rest}"
        )
    return (
        f"the command's first word {cmd[0]!r} holds whitespace: give it as words, -- {shlex.join(words)}; "
        """a path with a space goes in one quoted shell string, -- '"/path with space/x" args'"""
    )


def cmd_job_submit(a: argparse.Namespace) -> int:
    cmd = a.cmd[1:] if a.cmd and a.cmd[0] == "--" else a.cmd
    if not cmd:
        die("give the command after --")
    if cmd[0].startswith("-") or (len(cmd) > 1 and any(ch.isspace() for ch in cmd[0])):
        die(unrunnable(cmd))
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
    spec["env"] = dict(x.split("=", 1) for x in a.env) | ({"QUIET_BEHAVIORAL": "1"} if a.behavioral else {})
    if behavioral(spec) and a.level != "strict":
        die("--behavioral takes --level strict: exclusive is for numbers, and light reads no CPU speed limit")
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
        here = toplevel(repo)  # resolves HEAD and --ref; the job records the main worktree, which outlives it
        top = lasting(here)
        invoking = here
        if git_ok(cwd, "rev-parse", "--git-dir") and git(
            cwd, "rev-parse", "--path-format=absolute", "--git-common-dir"
        ) == git(here, "rev-parse", "--path-format=absolute", "--git-common-dir"):
            invoking = toplevel(cwd)
        spec.update(repo=str(top), commit=rev(invoking if a.commit else here, a.commit or default_ref))
        spec["refs"] = dict(parse_ref(here, x) for x in a.ref)
        rel = a.cwd if a.cwd is not None else (os.path.relpath(cwd, invoking) if cwd.is_relative_to(invoking) else "")
        spec["cwd"] = "" if rel == "." else rel
        if c and not (a.slot or a.fresh or a.keep) and p["risk"] != "critical":
            spec["slot"] = quest_slot(c, a.quest, top)  # the quest's build: a busy slot is waited for
        if not a.commit and not a.quest and git(here, "status", "--porcelain", "--untracked-files=no"):
            print(
                f"note: uncommitted changes in {here} are not in the job; it runs {spec['commit'][:12]}",
                file=sys.stderr,
            )
    if c and ids:
        converge_gate(c, a.quest, spec["commit"], fails_without=bool(spec.get("fails_without")))  # where it runs
    globs = [x for x in spec.get("inputs", []) if not os.path.isabs(x)]
    if globs and not (spec.get("commit") and matches_inputs(Path(spec["repo"]), spec["commit"], globs)):
        die(f"--inputs {','.join(globs)} match no file at the job's commit")
    slots = (jobs_dir() / "slots").resolve()  # an absolute --inputs path: a file outside the slot the run reads
    lost = [x for x in spec.get("inputs", []) if os.path.isabs(x) and not Path(x).exists()]
    inside = [x for x in spec.get("inputs", []) if os.path.isabs(x) and Path(x).resolve().is_relative_to(slots)]
    if lost or inside:
        die(f"--inputs {','.join(lost or inside)}: an absolute path names a file that exists, outside every slot")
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
    if spec.get("slot") and a.build and not job_dirs(spec).builds:
        print(
            "note: this --build vouches for no build directory by its text, so the job runs on none as its own build "
            "unless its text is a script that leaves it complete (`ninja -C D -n` reports no work, `make -q -C D` "
            "exits 0): `cmake --build D`, `ninja -C D` or `make -C D` with listed options, in simple commands "
            "joined by && alone, vouch for D",
            file=sys.stderr,
        )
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
    jid = reuse(spec, force=a.force)
    reused = bool(jid)
    if not reused:  # only a job that would be queued is checked: an identical one is returned as it is
        if not a.sync and (why := unqueued(spec)):  # --sync is claimed here, at once: claim answers it
            die(why)
        jid = enqueue(spec)
    if c is not None and ids:
        tag(jid, c.ident, a.quest, ids, a.fails_without)
    print(jid)  # only the id: scripts capture it
    if reused:  # a queued job asked for at a higher priority moves up, never down
        old = lift_queued(jid, int(spec["priority"]))
        said = f"reused {jid}" if old is None else f"reused queued job {jid}, priority {old} -> {spec['priority']}"
        print(said, file=sys.stderr)
    if a.sync:
        job = resolve_job(jid)
        if job["state"].get("state") == "queued":
            if slot_claim(job):
                spawn(["_run", str(job["dir"])], job["dir"] / "runner.log").wait()
            else:
                print(f"{jid}: {unclaimed(job)}", file=sys.stderr)
        return wait_for([jid], any_one=False, timeout=0)
    ensure_worker()
    return 0


def unclaimed(job: Json) -> str:
    """Why `slot_claim` left JOB to the worker: still queued, its slot is held; else the worker took it."""
    if load_job(job["dir"])["state"].get("state") == "queued":
        return f"another job holds its build slot {slot_of(job['spec'])}; the worker starts it after"
    return "the worker started it first"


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
                paint(f"{'' if not styled() else '   '}{'JOB':20}  {'STATE':11} {'LEVEL':10} {'QUEST':14} WHAT", "dim")
            )
        shown += 1
        exit_code = "" if st.get("exit") is None else f" exit {st['exit']}"
        if a.failed:
            exit_code += f", {st.get('attempt', 1)} tries; campaign job log {j['id']}"
        state = st.get("state", "?")
        color, emoji = JOB_MARKS.get(state, ("dim", "❔"))
        print(
            f"{mark(emoji)}{j['id']}  {paint(f'{state:11}', color)} {'behavioral' if behavioral(s) else s.get('level', '?'):10} {s.get('quest') or '-':14} {s.get('what', '')}{exit_code}"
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
    here: tuple[Path, str] | None = None  # the sender's campaign, loaded only under a gate
    lost = ""
    try:
        here = placed(Path.cwd())
    except CampaignError as e:
        lost = str(e)
    if name and name not in campaigns() and here is not None:
        with sending(*here) as sender:
            uid = queue_message(sender, name, pid, a.text, a.by) if name in peers(sender) else ""
        if uid:
            push_outbox(sender)
            print(f"{uid} for {name}:{pid or ''} queued in {sender.name}'s outbox (`campaign wait` there fetches it)")
            return 0
    if name and here is not None and name == here[1]:
        target = here
    elif name:
        other = campaigns().get(name)
        if other is None:
            die(
                f"no campaign {name} on this machine or among the peers (`campaign status --all`, `campaign config peers`)"
            )
        target = (Path(other["home"]), name)
    elif here is not None:
        target = here
    else:
        die(f"{lost}; or address the message as NAME:ID or NAME:")
    found = Campaign(*target)  # mutant A2
    with sending(*target) as c:  # where the records are once no move runs: the reply names that place
        if pid:
            p = c.quest(pid)
            if p["status"] in ("landed", "dropped"):
                die(
                    f"{pid} is {p['status']}: a finding about it is a new quest; tell the lead (`campaign message {c.name}: ...`)"
                )
        path, message = put(c, pid, a.text, a.by)
    then = "its journal answers it by that id, or the lead closes it" if pid else "the lead closes it"
    print(f"{message['id']} for {whom}: {then}")
    from .mail import announce
    back = read_json(mailbox(found, pid) / f"{message['id']}.json") or {}
    why = announce(found, mailbox(found, pid) / f"{message['id']}.json", back, whom, shown=True) if back else "the message is gone"
    if why and name and name != (here[1] if here else ""):
        print(
            f"campaign: {message['id']} waits in {c.name}'s mailbox unannounced ({why}); it is retried", file=sys.stderr
        )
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
    the slot no longer holds (`moved_since`: the stamp's one rule, `mover`). Reuse then builds each afresh."""
    spec = specs[jid]
    aim = rerun_aim(c, spec, at, found)[0]
    after = {x: resolve_job(x) for x in spec.get("after", []) if x not in found}
    for b in (x for x in guards(spec, after) if x["state"].get("state") == "done"):
        # each build by its own reads: a docs-only move keeps a build only if that build reads no doc it changed
        why = "it moves to new code" if not at_code(b["spec"], aim) else moved_since(b)
        if why:
            found[b["id"]], specs[b["id"]] = b, dict(b["spec"])
            print(f"rerunning {b['id']} too, the slot build {jid} runs on: {why}")
            builds(b["id"], found, specs, c, at)


def same_inputs(spec: Json, other: Json) -> bool:
    """Whether job OTHER reads what job SPEC reads: the same identity (`job_key`: its --inputs' blobs,
    else its tree), or code that differs only in docs (`at_code`)."""
    return job_key(other) == job_key(spec) or at_code(spec, other)


def moved_inputs(jid: str, found: dict[str, Json], specs: dict[str, Json], c: Campaign | None, at: str | None) -> None:
    """Adds to FOUND and SPECS each job JID runs --after at its code (`same_inputs` at JID's commit)
    whose inputs differ where both reruns land: its rerun there comes first, and theirs in turn. One
    at other code only orders JID, and one whose inputs are unchanged runs nothing again."""
    spec = specs[jid]
    aim = rerun_aim(c, spec, at, found)[0]
    for x in spec.get("after", []):
        b = None if x in found else job_of(x)
        if b is None or not same_repo(Path(b["spec"]["repo"]), Path(spec["repo"])):
            continue
        with contextlib.suppress(CampaignError):
            theirs = rerun_aim(c, b["spec"], at, found)[0]
            if theirs["commit"] != aim["commit"] or not same_inputs(b["spec"], {**b["spec"], "commit": spec["commit"]}):
                continue  # other code: it only orders JID
            if not same_inputs(b["spec"], theirs):
                found[x], specs[x] = b, dict(b["spec"])
                print(f"rerunning {x} too, which {jid} runs after: its inputs differ at {aim['commit'][:12]}")
                moved_inputs(x, found, specs, c, at)


def newest_builds(jid: str, specs: dict[str, Json]) -> None:
    """Points JID's rerun after the newest run of each slot build it runs after: a later run of that
    build (its key, in its slot, pending or passed) is what the slot holds, not the original."""
    spec = specs[jid]
    after = list(spec.get("after", []))
    for i, x in enumerate(after):
        b = job_of(x)
        if x in specs or b is None or not slot_of(spec) or slot_of(b["spec"]) != slot_of(spec):
            continue
        runs = [  # `keyed` reads the key links: by the build's identity now, no raced pass
            j
            for j in keyed(b["spec"])
            if slot_of(j["spec"]) == slot_of(spec)
            and j["spec"].get("submitted", 0) > b["spec"].get("submitted", 0)
            and j["state"].get("state") in ("queued", "running", "done")
        ]
        if runs:
            after[i] = max(runs, key=lambda j: j["spec"]["submitted"])["id"]
            print(f"{jid}: after {after[i]}, the newest run of the slot build {x}")
    spec["after"] = after


def unpassed(jid: str, found: dict[str, Json], specs: dict[str, Json]) -> None:
    """Adds to FOUND and SPECS the predecessors of JID that ended unpassed (failed, voided, skipped,
    cancelled), and theirs in turn: its rerun runs them again and stays after the passed ones as they are."""
    newest_builds(jid, specs)
    for x in specs[jid].get("after", []):
        if x in found or job_ok_or_pending(x):
            continue
        try:
            found[x] = resolve_job(x)
        except CampaignError:
            continue  # pruned: `rerun_aim` drops it from the chain
        specs[x] = dict(found[x]["spec"])
        print(f"rerunning {x} too, which {jid} runs after: it ended {found[x]['state'].get('state')}")
        unpassed(x, found, specs)


def rerun_jobs(
    jobs: list[str], at: str | None = None, minutes: int | None = None, c: Campaign | None = None, *, hold: bool = True
) -> list[str]:
    """`job rerun`: returns the new (or reused) job ids. Every job passes `evidence_hold` before any
    is queued (with HOLD off, `land`'s own reruns skip its tables): a fails-without job that still
    holds queues nothing. A quest's light evidence rerun at its head while it is `at_landing` runs at
    LANDING_PRIORITY; every other job keeps its priority."""
    found = {j["id"]: j for j in map(resolve_job, jobs)}
    specs = {jid: dict(j["spec"]) for jid, j in found.items()}
    for jid in list(specs):  # a skipped job reruns what did not pass before it, never what passed
        unpassed(jid, found, specs)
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
    for jid in list(specs):  # a job reruns after its dependencies' reruns where their inputs moved
        moved_inputs(jid, found, specs, c, at)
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
    for jid in order if c else ():
        for t in found[jid].get("tags", []):
            if t.get("campaign") == c.ident and t.get("for") and t["quest"] in c.quests:
                converge_gate(
                    c, t["quest"], aims[jid][0].get("commit", ""), fails_without=bool(aims[jid][0].get("fails_without"))
                )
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
    for jid in order:  # a job the guard refused finds the same stamp unless a build of its code comes first
        if jid in specs and (why := refused_again(found[jid], aims[jid][0], {x: aims[x][0] for x in specs})):
            refused.append(why)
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
    queued = 0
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
        why = f": {kept_why(new, spec)}" if reused else ""
        print(f"{new}" + (" (reused)" if reused else "") + f": {jid} at {spec['commit'][:12]}{moved}{why}")
        ids.append(new)
        queued += not reused
    kept = len(found) - len(specs)
    if kept or queued < len(ids):  # nothing queued is said, never left to the reader
        print(
            f"rerun of {plural(len(found), 'job')}: {queued} queued, {len(ids) - queued} reused, {kept} kept as they are"
        )
    ensure_worker()
    return ids


def kept_why(jid: str, spec: Json) -> str:
    """Why `job rerun` hands back job JID for SPEC: its state and the code it is at, SPEC's (`at_code`)."""
    old = resolve_job(jid)
    at, state = old["spec"].get("commit", ""), old["state"].get("state")
    same = "the same code tree" if slot_code(old["spec"]) == slot_code(spec) else "whose result counts at this code"
    return f"kept, {state} at " + ("this commit" if at == spec["commit"] else f"{at[:12]}, {same}")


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
