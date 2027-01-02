"""Quest commands: init, config, new, get, set, start and accept."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

from .campaign import Campaign, blockers, find_campaign, hunt_row, is_question_id, park_met, park_target, writing
from .ci import unknown_ci_names
from .core import (
    CI_CHECK,
    DEFAULT_LENSES,
    LENSES,
    META,
    NAME_RE,
    RISKS,
    SET_STATUS,
    Json,
    atomic_write,
    csv,
    die,
    git,
    git_ok,
    jobs_dir,
    stamp,
    stamp_time,
    template,
    write_json,
)
from .disk import DISK_WARN_GB
from .evidence import unparsed_criteria
from .jobs import all_jobs, load_job, resolve_job
from .journals import journal_worktree, plan_milestones
from .leads import tell_dependents, tell_peers, unlocks
from .mail import notify
from .repo import has_ref, main_branch, main_checkout, merge_base, rev, same_repo, toplevel
from .reuse import own_blobs
from .reviews import (
    RESTORABLE,
    architecture_review,
    blob_id,
    confirmations,
    converge_open,
    deferrals,
    drift,
    evidence_rounds,
    forget_restorable,
    live_task,
    own_diffs,
    plan_decision_rows,
    read_review,
    restorable,
    review_history,
    review_path,
    ruling_waits,
    settled_at,
)
from .state import (
    campaigns,
    campaigns_in,
    check_head,
    ci_owned,
    clashes,
    clear_scopes,
    criteria_hash,
    cross_overlaps,
    declare_builds,
    declare_inputs,
    deferred,
    dependents,
    edit_checks,
    follow,
    gates,
    lens_floor,
    off_release,
    overlap,
    parse_check,
    pin,
    placed,
    record_scopes,
    refuse_dead,
    register,
    release_of,
    release_quests,
    scope_of,
    starved,
    weakening,
    worktree_path,
    writes,
)


def cmd_init(a: argparse.Namespace) -> int:
    top = toplevel(Path.cwd())
    if top != main_checkout(top):
        die("run init in the repository's main checkout, not in a worktree")
    name = a.name or top.name
    if not NAME_RE.fullmatch(name):
        die(f"campaign name {name!r}: use letters, digits, '.', '_' and '-' (--name)")
    if name in campaigns_in(top):
        die(f"{top} already holds campaign {name}")
    taken = campaigns().get(name)
    if taken and taken["home"] != top:
        die(f"campaign {name} already runs from {taken['home']} on this machine: pick another --name")
    folder = f"{META}/{name}"
    write_json(top / folder / "state.json", {"version": 2, "campaign": name, "ci": a.ci, "quests": {}})
    register(name, top)
    for doc in ("PLAN.md", "hunt.md"):
        if not (top / folder / doc).exists():
            atomic_write(top / folder / doc, template(doc, campaign=name))
    if os.environ.get("CAMPAIGN_NO_COMMIT") != "1":
        git(top, "add", "--", folder)
        git(top, "commit", "-q", "-m", f"campaign: init {name}", "--", folder)
    print(f"campaign {name} in {top}; write the goals in {folder}/PLAN.md")
    return 0


CONFIG = ("ci", "ci_later", "suite", "peers", "outbox", "disk_warn", "tested_docs", "pin_check", "env")
BUDGETS = ("round_budget", "evidence_budget")
READABLE = (*CONFIG, *BUDGETS, "prs", "release", "code")  # these three show in the listing only while set


def cmd_config(a: argparse.Namespace) -> int:
    """Prints the campaign-wide settings as key=value lines, KEYs' values, or sets KEY=VALUEs."""
    keys = [x for x in a.assignments if "=" not in x]
    if keys and len(keys) < len(a.assignments):
        die("give either KEYs to read or KEY=VALUE assignments")
    unknown = [k for k in keys if k not in READABLE and not k.startswith(("suite.", "pin_check."))]
    if unknown:
        die(f"no setting {', '.join(unknown)}; the settings are {', '.join(READABLE)}")
    if a.owner and not any(x.startswith("release=") for x in a.assignments):
        die("--owner says why a widened release takes its new quests: give release=MILESTONE,...")
    if not a.assignments or keys:
        c = find_campaign(Path.cwd())
    else:
        with writing() as c:
            for item in a.assignments:
                key, sep, value = item.partition("=")
                if key in ("ci", "prs") and sep and value in ("github", ""):
                    c.state[key] = value
                elif key == "ci_later" and sep:
                    c.state["ci_later"] = csv(value)
                elif key == "peers" and sep and all(re.fullmatch(r"[\w.-]+=\S+", x) for x in csv(value)):
                    c.state["peers"] = csv(value)
                elif key in ("outbox", "suite", "pin_check", "code") and sep:
                    if key == "code":
                        c.point(False)  # the repository it named no longer finds this home; `save` names the new one
                    c.state[key] = value
                elif key.startswith("suite.") and NAME_RE.fullmatch(key[6:]) and sep:
                    c.state.setdefault("suites", {})[key[6:]] = value
                    c.state["suites"] = {k: v for k, v in c.state["suites"].items() if v}
                elif key.startswith("pin_check.") and NAME_RE.fullmatch(key[10:]) and sep:
                    c.state.setdefault("pin_checks", {})[key[10:]] = value
                    c.state["pin_checks"] = {k: v for k, v in c.state["pin_checks"].items() if v}
                elif key == "release" and sep:
                    release = csv(value)
                    known = {m["name"] for m in plan_milestones(c)} | {
                        q.get("milestone", "") for q in c.quests.values()
                    }
                    if missing := [m for m in release if m not in known]:
                        die(f"release={','.join(missing)}: no such milestone in PLAN.md or any quest's milestone")
                    was, members = release_of(c), set(release_quests(c))
                    c.state.pop("release", None)
                    if release:
                        c.state["release"] = release
                    for p in c.quests.values():  # the lead saw the release as it stands
                        if p.get("joined"):
                            p["joined"]["seen"] = stamp()
                    if not release:
                        clear_scopes(c)
                    elif not was:
                        record_scopes(c)  # the quests in flight now finish; only a lead narrows that
                        c.state["release_size"] = len(release_quests(c))  # status shows its growth
                        c.state["release_at"] = stamp()  # a --blocks-release job ends after it
                    else:
                        join_release(c, members, None, a.owner, '--owner "QUOTE"')  # widening is a join
                elif key in BUDGETS and re.fullmatch(r"[1-9]\d*", value):
                    c.state[key] = int(value)
                elif key == "tested_docs" and sep:
                    c.state["tested_docs"] = csv(value)
                elif key == "env" and sep and all(re.fullmatch(r"[A-Za-z_]\w*=\S*", x) for x in csv(value)):
                    if quiet := [n for n, _, _ in (x.partition("=") for x in csv(value)) if n.startswith("QUIET_")]:
                        die(
                            f"env= can't set {', '.join(quiet)}: quiet's settings belong to the host or a job's "
                            "--env, since the worker plans a job's drain without the campaign's env"
                        )
                    c.state["env"] = csv(value)  # every job's environment, read when it runs
                elif key == "disk_warn" and sep and re.fullmatch(r"\d+(\.\d+)?|", value):
                    c.state.pop("disk_warn", None)
                    if value:
                        c.state["disk_warn"] = float(value)
                else:
                    die(
                        "campaign config takes ci=github|'', prs=github|'', ci_later=WORKFLOW,..., suite[.REPO]=CMD, pin_check[.REPO]=CMD, peers=NAME=URL,..., "
                        f"outbox=REMOTE, disk_warn=GIB|'', tested_docs=GLOB,..., env=NAME=VALUE,... and "
                        f"release=MILESTONE,..., round_budget=N and evidence_budget=N, not {item!r}"
                    )
            c.save("campaign: config " + " ".join(a.assignments))
    suites = {f"suite.{k}": v for k, v in c.state.get("suites", {}).items()}
    suites |= {f"pin_check.{k}": v for k, v in c.state.get("pin_checks", {}).items()}
    shown = [k for k in ("prs", "release", "code") if c.state.get(k)]
    for key in keys or [*CONFIG, *suites, *shown]:
        value = suites.get(key) or c.state.get(key, DISK_WARN_GB if key == "disk_warn" else "") or ""
        text = ",".join(value) if isinstance(value, list) else f"{value:g}" if isinstance(value, float) else str(value)
        print(text if keys else f"{key}={text}")
    return 0


FINDING = ("failed", "timeout")  # a job that ran and did not pass: a finding, not a choice or a host fault


CAUSES = '--blocks-release JOB (a failed job of a release quest or a campaign-wide run) or --owner "QUOTE"'


def join_release(c: Campaign, before: set[str], job: str | None, owner: str | None, causes: str = CAUSES) -> None:
    """Refuses the quests a write put into the release (in `release_quests` now, not in BEFORE)
    without a cause: JOB, a failed job of a quest in BEFORE or a campaign-wide run, ended after the
    release was set, or OWNER, the owner's words. Records it on each (`joined`); a quest out of the
    release forgets its cause."""
    now = set(release_quests(c))
    for k, p in c.quests.items():
        if k not in now:
            p.pop("joined", None)
    joining = [k for k in c.quests if k in now and k not in before]
    if not joining:
        if job or owner:
            die("--blocks-release and --owner say why a quest joins the release: nothing here joins it")
        return
    if not job and not owner:
        die(
            f"{', '.join(joining)} would join the release ({', '.join(release_of(c))}), which holds its "
            "scope: a finding of a feature's gate is a task of that feature's quest (`campaign start QUEST "
            f"--task T`), new work goes after the release (another milestone); to join anyway, {causes} "
            "(the owner's words)"
        )
    cause: Json = {"at": stamp()}
    if job:
        spec, state = (j := resolve_job(job))["spec"], j["state"]
        of = spec.get("quest") or ""
        if spec.get("campaign") != c.ident or (of and of not in before):
            die(f"--blocks-release {job}: not a job of a quest in the release or a campaign-wide run of {c.name}")
        if state.get("state") not in FINDING:
            die(f"--blocks-release {job}: the job {state.get('state') or 'has no state'}, it did not fail")
        since = c.state.setdefault("release_at", stamp())  # a release set before the field: from now
        if float(state.get("ended") or 0) < stamp_time(since):
            die(f"--blocks-release {job}: it ended before the release was set ({since}): rerun it")
        cause.update(job=j["id"], what=f"{of + ': ' if of else ''}{spec.get('what') or spec.get('cmd', '')}")
    if owner:
        cause["owner"] = owner
    for k in joining:
        c.quests[k]["joined"] = {**cause, "milestone": c.quests[k]["milestone"]}


def cmd_new(a: argparse.Namespace) -> int:
    with writing() as c:
        if a.id in c.quests:
            die(f"{a.id} exists")
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", a.id) or "--" in a.id:
            die(f"quest id {a.id!r}: use lowercase letters, digits and single dashes")
        a.repo = a.repo or c.state.get("code") or "."
        repo = (c.home / a.repo).resolve()
        if not git_ok(repo, "rev-parse", "--git-dir"):
            die(f"{repo} is not a git repository")
        lenses = csv(a.lenses) if a.lenses is not None else list(DEFAULT_LENSES[a.risk])
        need = lens_floor(a.risk, lenses)
        if need:
            die(f"{a.risk} risk needs {' and '.join(need)}: --lenses {','.join(lenses + DEFAULT_LENSES[a.risk])}")
        checks = [placed(x, a.risk) for x in a.check]
        moved = [x["name"] for x in checks if x.get("later")]
        checks += [parse_check(x, later=True) for x in a.later]
        if not gates({"checks": checks}):
            own = same_repo(repo, c.code())
            suite = c.state.get("suite") if own else c.state.get("suites", {}).get(repo.name)
            if not suite:
                key = "suite" if own else f"suite.{repo.name}"
                die(f"no gate: --check NAME=CMD, or `campaign config {key}=CMD` (the native build plus tests)")
            checks.insert(0, parse_check(f"suite={suite}"))
        if local := ci_owned(checks, repo):
            die(f"{a.id}: {'; '.join(local)}; to keep it local, add it by `campaign set --check` with --weaken REASON")
        refuse_dead(c, csv(a.needs) + csv(a.after))
        before = set(release_quests(c))
        c.quests[a.id] = {
            "title": a.title,
            "status": "planned",
            "risk": a.risk,
            "repo": a.repo,
            "needs": csv(a.needs),
            "after": csv(a.after),
            "provides": csv(a.provides),
            "consumes": csv(a.consumes),
            "files": csv(a.files),
            "checks": checks,
            "lenses": list(dict.fromkeys(lenses)),
            "milestone": a.milestone or "",
            **({"hunt": hunt_row(c, a.hunt)} if a.hunt else {}),
            "accepted": {},
            "landed": [],
            "updated": stamp(),
        }
        join_release(c, before, a.blocks_release, a.owner)
        declare_inputs(c.quests[a.id], a.id, a.inputs)
        declare_builds(c.quests[a.id], a.id, a.build)
        brief = f"{c.meta}/quests/{a.id}.md"
        if not (c.home / brief).exists():
            atomic_write(c.home / brief, template("quest.md", id=a.id, title=a.title, risk=a.risk))
        c.save(f"campaign: new {a.id} ({a.risk}): {a.title}", (brief,))
    print(f"{a.id}: planned; write its outcome and criteria in {brief}")
    for name in moved:
        print(f"{name}: a milestone check (a sanitizer, crash, fuzz or mutant run)")
    warn_ci_names(repo, checks)
    return 0


def warn_ci_names(repo: Path, checks: list[Json]) -> None:
    """Warns, never refuses (gh may be offline), of each `ci:NAME` of CHECKS that names nothing in
    the default branch's latest CI runs."""
    if warning := unknown_ci_names(
        repo, [x["cmd"][len(CI_CHECK) :].strip() for x in checks if x["cmd"].startswith(CI_CHECK)]
    ):
        print(warning)


QUEST_KEYS = (
    "title",
    "status",
    "risk",
    "reason",
    "into",
    "repo",
    "milestone",
    "hunt",
    "needs",
    "after",
    "provides",
    "consumes",
)
QUEST_KEYS += ("files", "lenses", "check", "later", "inputs", "build", "branch", "worktree", "journal", "base", "tasks")
QUEST_KEYS += ("landed",)
TASK_KEYS = ("files", "status", "reason", "branch", "worktree", "journal", "base")


def fields(record: Json, keys: tuple[str, ...]) -> list[tuple[str, str]]:
    """A quest's or task's fields as (key, value) pairs, values in the form `set` takes."""
    out: list[tuple[str, str]] = []
    for key in keys:
        if key in ("check", "later"):
            out += [
                (key, f"{check_head(c)}={c['cmd']}")
                for c in record.get("checks", [])
                if c.get("later", False) == (key == "later")
            ]
        elif key == "inputs":
            out += [(key, f"{c['name']}={','.join(c['inputs'])}") for c in record.get("checks", []) if c.get("inputs")]
        elif key == "build":
            out += [(key, f"{c['name']}={c['build']}") for c in record.get("checks", []) if c.get("build")]
        elif key == "tasks":
            out.append((key, ",".join(record.get("tasks", {}))))
        elif key == "landed":
            out.append((key, ",".join(x["commit"][:12] for x in record.get("landed", []))))
        else:
            value = record.get(key, "active" if key == "status" else "")
            out.append((key, ",".join(value) if isinstance(value, list) else str(value)))
    return out


def cmd_get(a: argparse.Namespace) -> int:
    c = find_campaign(Path.cwd())
    p = c.quest(a.id)
    record, known = p, QUEST_KEYS
    if a.task:
        record = p.get("tasks", {}).get(a.task)
        if record is None:
            die(f"{a.id} has no task {a.task}")
        known = TASK_KEYS
    unknown = [k for k in a.keys if k not in known]
    if unknown:
        die(f"no field {', '.join(unknown)}; the fields are {', '.join(known)}")
    for key, value in fields(record, tuple(a.keys) or known):
        print(value if a.keys else f"{key}={value}")
    return 0


QUESTION_FORM = (
    "question=ID (an id from PLAN.md's open questions, like Q3) or question=TEXT (a quote of what the owner decides)"
)


def check_question(c: Campaign, question: str) -> None:
    """An owner park names what it waits on; an id must be in PLAN.md."""
    if not question.strip():
        die(f"a park until owner names its question: {QUESTION_FORM}")
    if is_question_id(question):
        plan = c.home / c.meta / "PLAN.md"
        if not plan.exists() or not re.search(rf"(?<![\w-]){question}(?![\w-])", plan.read_text()):
            die(
                f"question={question} is in no row of {c.meta}/PLAN.md: add it to its open questions, or quote the question"
            )


def later_run(x: Json) -> tuple[str, str, bool]:
    """A deferred check's, or its job spec's, command, build and behavioral flag: what keeps its runs."""
    behavioral = bool(x.get("behavioral")) or (x.get("env") or {}).get("QUIET_BEHAVIORAL") == "1"
    return x.get("cmd", ""), x.get("build", ""), behavioral


def cmd_set(a: argparse.Namespace) -> int:
    with writing() as c:
        p = c.quest(a.id)
        if a.task:
            task = p.get("tasks", {}).get(a.task)
            if task is None:
                die(f"{a.id} has no task {a.task}")
            given = dict(x.partition("=")[::2] for x in a.assignments)
            if not given or set(given) - {"files", "status", "reason"} or a.check or a.later or a.inputs or a.build:
                die("set --task takes files=GLOBS, or status=dropped reason=R (status=active undoes it)")
            if "files" in given:
                files = csv(given["files"])
                if not files:
                    die("a task's file set cannot be empty")
                clash = [
                    t
                    for t, x in p["tasks"].items()
                    if t != a.task and live_task(x) and overlap(files, x.get("files", []))
                ]
                if clash:
                    die(f"task {a.task}'s files overlap tasks {', '.join(clash)}")
                task["files"] = files
            if given.get("status") == "dropped":
                if not given.get("reason"):
                    die("dropping a task needs reason=R: its unmerged work will not land")
                task.update(status="dropped", reason=given["reason"])
            elif given.get("status") == "active":
                task.pop("status", None)
                task.pop("reason", None)
            elif "status" in given:
                die("a task's status is dropped or active")
            p["updated"] = stamp()
            c.save(f"campaign: set {a.id} task {a.task} " + " ".join(a.assignments))
            print(f"{a.id} task {a.task}: " + ("dropped" if task.get("status") == "dropped" else "updated"))
            return 0
        if "status=dropped" not in a.assignments and (why := unparsed_criteria(c, a.id, filled=False)):
            die(why)
        waited, was, waiting = blockers(c), p["status"], dependents(c, a.id)
        resumed = False
        held, crossed = clashes(c, a.id), cross_overlaps(c, a.id)  # overlaps it had: narrowing never refuses
        before = {k: json.loads(json.dumps(p[k])) for k in ("risk", "lenses", "checks")}
        members = {k for k, q in c.quests.items() if q.get("milestone", "") in release_of(c)}
        for item in a.assignments:
            key, sep, value = item.partition("=")
            if not sep:
                die(f"expected key=value, not {item!r}")
            if key == "status":
                if value not in SET_STATUS.get(p["status"], ()):
                    die(f"{a.id}: {p['status']} cannot become {value} by set (start and land do that)")
                if was == "blocked" and value in ("active", "review"):
                    if not p.get("branch"):
                        die(f"{a.id} never started: `campaign start {a.id}` resumes it")
                    off_release(c, a.id, a.off_release)
                    resumed = True
                p["status"] = value
            elif key in ("needs", "after", "provides", "consumes", "files", "lenses", "until"):
                p[key] = csv(value)
            elif key == "risk" and value not in RISKS:
                die(f"risk is one of {', '.join(RISKS)}, not {value!r}")
            elif key in ("title", "risk", "reason", "repo", "milestone", "into", "question"):
                p[key] = value
            elif key == "scope":
                if value != "after-release":
                    die("scope=after-release demotes a finishing quest; only setting the release records finishing")
                if not release_of(c):
                    die("no release is set (`campaign config release=`): nothing has a scope")
                if scope_of(c, p) == "release":
                    die(f"{a.id} is in the release ({p.get('milestone')}): move its milestone instead")
                p.pop("scope", None)
            elif key == "hunt":
                p.pop("hunt", None)
                if value:
                    p["hunt"] = hunt_row(c, value)
            else:
                die(
                    f"no field {key} to set; the fields are title, status, risk, reason, into, until, question, repo, milestone, hunt, "
                    f"needs, after, provides, consumes, files and lenses (`campaign get {a.id}`), and --check, "
                    "--later, --inputs and --build"
                )
        if writes(p) and (fresh := [x for x in clashes(c, a.id) if x not in held]):
            shared = "; ".join(
                f"{x} ({', '.join(g for g in c.quests[x]['files'] if overlap(p['files'], [g])) or 'every file'})"
                for x in fresh
            )
            die(
                f"{a.id}'s files would overlap {shared} (one writer per file set): narrow files, "
                f"or wait for {'them' if len(fresh) > 1 else 'it'} with needs="
            )
        for other in cross_overlaps(c, a.id) if writes(p) else []:
            if other not in crossed:
                print(
                    f"warning: {a.id}'s files may overlap {other}: order them (after={other}) or narrow files",
                    file=sys.stderr,
                )
        dropped = edit_checks(p, a.check, a.later)
        if a.check or a.later:
            kept = {later_run(x) for x in deferred(p)}  # a removed or changed deferred check's runs stop counting
            for record in p["landed"]:
                runs = [load_job(jobs_dir() / j) for j in record.get("later", [])]
                record["later"] = [j["id"] for j in runs if later_run(j["spec"]) in kept or not j["spec"]]
        if a.check or a.later or a.inputs or a.build:
            declare_inputs(p, a.id, a.inputs)
            declare_builds(p, a.id, a.build)
        if RISKS.index(p["risk"]) > RISKS.index(before["risk"]):  # a raised risk brings its reviews
            p["lenses"] = list(dict.fromkeys(p["lenses"] + DEFAULT_LENSES[p["risk"]]))
        need = lens_floor(p["risk"], p["lenses"])
        if need:
            die(f"{a.id} is {p['risk']} risk and needs {' and '.join(need)}; lower the risk instead (--weaken REASON)")
        weakened = weakening(before, p)
        if weakened and not a.weaken:
            die(
                f"{a.id}: this weakens what it must pass ({'; '.join(weakened)}): --weaken REASON records why "
                "and voids its review acceptances"
            )
        added = [x for x in p["checks"] if x not in before["checks"]]
        local = ci_owned([x for x in gates(p) if x not in before["checks"]], c.repo(p))
        if local and not a.weaken:
            die(f"{a.id}: {'; '.join(local)}; --weaken REASON keeps it local")
        after = {k: p[k] for k in before}
        if after != before:
            voided: list[str] = sorted(p.get("accepted", {})) if weakened or p["risk"] != before["risk"] else []
            only_checks = all(before[k] == after[k] for k in ("risk", "lenses"))
            if not only_checks and (weakened or p["risk"] != before["risk"]):
                forget_restorable(p)  # a change of risk, or a weakening of lenses, voids for good the earlier too
            kept = {x: p["accepted"][x] for x in voided} if only_checks else {}
            if voided:
                p["accepted"].clear()
            p.setdefault("history", []).append(
                {
                    "at": stamp(),
                    **{k: [before[k], after[k]] for k in before if before[k] != after[k]},
                    "weakened": weakened,
                    "reason": a.weaken or "",
                    "voided": voided,
                    **({RESTORABLE: kept} if kept else {}),
                }
            )
        elif a.weaken:
            die("--weaken: nothing here weakens the quest")
        join_release(c, members, a.blocks_release, a.owner)
        if a.off_release and not resumed:
            die("--off-release: nothing here resumes a quest (status=active or status=review on a parked one)")
        if p.get("into") and p["status"] != "dropped":
            die("into= names the quest a drop folds into: set it with status=dropped")
        if p.get("into", "none") != "none" and follow(c, p["into"])[1] is None:
            die(f"into={p['into']} names no quest")
        if any(x.startswith(("needs=", "after=")) for x in a.assignments):
            refuse_dead(c, [*p["needs"], *p["after"]])
        if p["status"] == "dropped" and was != "dropped" and waiting:
            if not p.get("into"):
                who = ", ".join(k if n == c.name else f"{n}:{k}" for n, ids in waiting.items() for k in ids)
                die(
                    f"{who} wait on {a.id}: drop it with into=SUCCESSOR (they wait on that quest) or "
                    f"into=none (nobody lands its work; they stop waiting on it)"
                )
            tell_dependents(c, a.id, p, waiting)
        if p["status"] not in ("blocked", "dropped") and not any(x.startswith("reason=") for x in a.assignments):
            p.pop("reason", None)
        if p["status"] != "blocked":
            for gone in ("until", "parked"):
                p.pop(gone, None)
            if p.pop("question", None) and any(x.startswith("question=") for x in a.assignments):
                die("question= belongs to a park until owner")
        elif not p.get("until"):
            die("a park names until=IDS: quests to land, PLAN decision ids, or owner")
        else:
            if was != "blocked":
                p["parked"] = stamp()
            kinds = {x: park_target(c, x) for x in p["until"]}
            needed = [x for x, kind in kinds.items() if kind == "quest" and x in p["needs"] and not p.get("branch")]
            if needed:
                die(f"{a.id} needs {', '.join(needed)} already: that block is derived; leave it planned")
            if met := park_met(c, p):
                die(f"{a.id}: its park is {met} already")
            if "owner" in p["until"]:
                check_question(c, p.get("question", ""))
            elif p.pop("question", None):
                die("question= belongs to a park until owner")
        p["updated"] = stamp()
        opened = unlocks(c, waited, f"{a.id} dropped" if p["status"] == "dropped" else f"set {a.id}")
        c.save(
            f"campaign: set {a.id} "
            + " ".join(
                a.assignments
                + [f"check={x}" for x in a.check]
                + [f"later={x}" for x in a.later]
                + [f"inputs={x}" for x in a.inputs]
                + [f"build={x}" for x in a.build]
            )
            + (f" (weakened: {'; '.join(weakened)}; why: {a.weaken})" if weakened else "")
        )
        if any(x == "status=blocked" for x in a.assignments):
            notify(f"Blocked: {a.id}", p.get("reason", ""))
    if dropped:
        print(f"dropped: {', '.join(dropped)}")
    print(f"{a.id}: {p['status']}")
    if opened:
        print(opened)
    warn_ci_names(c.repo(p), added)
    return 0


def half_made(repo: Path, path: Path, branch: str) -> str:
    """Removes PATH, the worktree of REPO on BRANCH an interrupted `start` left, and BRANCH: "" once
    both are gone, else why they stay. Only what loses nothing goes: a worktree registered on BRANCH
    whose sole changes are files its killed checkout never wrote, on a BRANCH with no commit off main."""
    listing = git(repo, "worktree", "list", "--porcelain")
    entries = [
        {k: v for k, _, v in (line.partition(" ") for line in block.splitlines())} for block in listing.split("\n\n")
    ]
    entry = next((e for e in entries if e.get("worktree") and Path(e["worktree"]).resolve() == path.resolve()), None)
    if entry is None:
        return f"it is no worktree of {repo}"
    if entry.get("branch") != f"refs/heads/{branch}":
        return f"it is on {entry.get('branch', 'a detached HEAD').removeprefix('refs/heads/')}, not {branch}"
    changes = [
        x for x in git(path, "status", "--porcelain", "--untracked-files=all").splitlines() if set(x[:2]) - {" ", "D"}
    ]
    if changes:
        return f"it has changes ({changes[0].strip()}{', ...' if len(changes) > 1 else ''})"
    main = main_branch(repo)
    ahead = git(repo, "rev-list", "--count", f"{main}..{branch}")
    if ahead != "0":
        return f"{branch} has {ahead} commit{'s' if ahead != '1' else ''} off {main}"
    git(repo, "worktree", "remove", "--force", str(path))
    git(repo, "branch", "-D", branch)
    return ""


def cmd_start(a: argparse.Namespace) -> int:
    with writing() as c:
        p = c.quest(a.id)
        repo = c.repo(p)
        main = main_branch(repo)
        if a.task:
            if p["status"] not in ("active", "review"):
                die(f"{a.id} is {p['status']}: start the quest before its tasks")
            if a.task in p.get("tasks", {}):
                die(f"{a.id} already has task {a.task}")
            files = csv(a.files) or p["files"]
            clash = [t for t, x in p.get("tasks", {}).items() if live_task(x) and overlap(files, x.get("files", []))]
            if clash and not a.force:
                die(f"task {a.task}'s files overlap tasks {', '.join(clash)}: give --files, or --force REASON")
            recorded = p.get("tasks", {}).get(a.task, {}).get("branch")
            name, base = f"{a.id}--{a.task}", rev(repo, p["branch"])
            branch = recorded or f"quest/{c.name}/{name}"
        else:
            if p["status"] not in ("planned", "blocked"):
                die(f"{a.id} is {p['status']}")
            off_release(c, a.id, a.off_release)
            if why := unparsed_criteria(c, a.id):
                die(why)
            unmet = [d for d in p["needs"] if not c.met(d)]
            if unmet and not a.force:
                die(f"{a.id} needs {', '.join(unmet)} landed first (--force REASON to start anyway)")
            if (first := starved(c, a.id)) and not a.force:
                die(
                    f"{a.id} lands after {', '.join(first)}, whose files it would hold, so they could never start: "
                    f"narrow {a.id}'s files to what it changes before them, or --force REASON"
                )
            clash = clashes(c, a.id)
            if clash and not a.force:
                die(
                    f"{a.id}'s files may overlap {', '.join(clash)} (one writer per file set): narrow files, order them with needs, or --force REASON"
                )
            name, branch, base = a.id, p.get("branch") or f"quest/{c.name}/{a.id}", rev(repo, main)
            for other in cross_overlaps(c, a.id):
                print(
                    f"warning: {a.id}'s files may overlap {other}: order them (--after {other}) or narrow files",
                    file=sys.stderr,
                )
        wt = worktree_path(repo, c.name, name)
        apart = not c.in_home(repo)  # a quest in another repository keeps its journal in the home
        for path, home in [(wt, repo), *([(worktree_path(c.home, c.name, name), c.home)] if apart else [])]:
            if path.exists():
                if why := half_made(home, path, branch):
                    die(f"{path} exists: {why}")
                print(f"cleared {path} and {branch}: an interrupted start left them clean and commitless")
        told = [] if a.task else tell_peers(c, a.id)  # first: a start that cannot tell them makes nothing
        if has_ref(repo, branch):
            git(repo, "worktree", "add", "-q", str(wt), branch)
            base = merge_base(repo, base, branch)
        else:
            git(repo, "worktree", "add", "-q", "-b", branch, str(wt), base)
        pin(wt, c.name, c.home)
        jwt = journal_worktree(c, name, branch) if apart else wt
        work = Path(c.meta) / "journal" / f"{name}.md"
        if not (jwt / work).exists():
            atomic_write(jwt / work, template("journal.md", id=name, brief=f"{c.meta}/quests/{a.id}.md"))
            git(jwt, "add", "--", str(work))
            git(jwt, "commit", "-q", "-m", f"campaign: start {name}", "--", str(work))
        rel = os.path.relpath(wt, c.home)
        journal = {"journal": os.path.relpath(jwt, c.home)} if apart else {}
        if a.task:
            p.setdefault("tasks", {})[a.task] = {
                "branch": branch,
                "worktree": rel,
                **journal,
                "base": base,
                "files": csv(a.files) or p["files"],
            }
        else:
            p.update(branch=branch, worktree=rel, base=base, status="active", **journal)
            for key in ("until", "parked", "question", "reason"):
                p.pop(key, None)
            if a.force:
                p["reason"] = f"started by force: {a.force}"
        p["updated"] = stamp()
        c.save(f"campaign: start {name} on {branch} at {base[:12]}")
    print(f"{name}: {branch} in {wt}" + (f"; its journal in {jwt}" if apart else ""))
    for peer in told:
        print(f"told campaign {peer}'s lead that {a.id} overlaps its work (a message)")
    return 0


def note_decision(text: str, line: str) -> str:
    """TEXT, a quest file, with LINE added at the end of its Decisions section."""
    m = re.search(r"^## Decisions\s*$(.*?)(?=^## |\Z)", text, re.M | re.S)
    if not m:
        return f"{text.rstrip()}\n\n## Decisions\n\n{line}\n"
    return f"{text[: m.start(1)].rstrip()}\n\n{m.group(1).strip()}\n\n{line}\n\n{text[m.end(1) :].lstrip()}".replace(
        "\n\n\n", "\n\n"
    )


def split_criteria(c: Campaign, pid: str, new: str, ids: list[str]) -> str:
    """Moves criteria IDS from quest PID's file into the new quest NEW's file; returns the moved lines."""
    brief = c.home / c.meta / "quests" / f"{pid}.md"
    text = brief.read_text()
    sec = re.search(r"^## Acceptance criteria[ \t]*\n.*?(?=^## |\Z)", text, re.M | re.S)
    start, body = (sec.start(), sec.group(0)) if sec else (0, "")
    blocks = {
        m.group(1): m.group(0) for m in re.finditer(r"^[ \t]*[-*][ \t]*\**(A\d+)\b.*(?:\n[ \t]+\S.*)*\n?", body, re.M)
    }
    if missing := [x for x in ids if x not in blocks]:
        die(f"{pid} has no criterion {', '.join(missing)}")
    if len(ids) == len(blocks):
        die("--criteria names every criterion: split moves some of them, the rest may land")
    moved = "".join(blocks[x] if blocks[x].endswith("\n") else blocks[x] + "\n" for x in ids)
    for x in ids:
        body = body.replace(blocks[x], "", 1)
    brief.write_text(text[:start] + body + text[start + len(sec.group(0)) :] if sec else text)
    p = c.quests[pid]
    out = template("quest.md", id=new, title=f"{p['title']} (split from {pid})", risk=p["risk"])
    head = out.split("- A1 <criterion>: <evidence>")[0]
    tail = out.split("- A1 <criterion>: <evidence>")[1]
    (c.home / c.meta / "quests" / f"{new}.md").write_text(f"{head}{moved}{tail}")
    return moved


def cmd_converge(a: argparse.Namespace) -> int:
    """Closes a quest's converge item with one recorded choice: a ruling (the count resets once a design
    review approves after it), a split (criteria move to a new quest), or an extension (an owner decision);
    a split or extension keeps a ruling still waiting for its design APPROVE."""
    chosen = [x for x in (a.ruling, a.split, a.extend) if x is not None]
    if len(chosen) != 1:
        die("give one of --ruling TEXT, --split NEWID --criteria A3,A7, --extend N --reason PLAN-DECISION-ID")
    with writing() as c:
        p = c.quest(a.id)
        if not (why := converge_open(c, a.id)):
            die(f"{a.id} has no open converge item")
        architecture = architecture_review(c, a.id)  # a repeat cites its architecture review
        files = [f"{c.meta}/quests/{a.id}.md"]
        if a.ruling is not None and "design" not in p["lenses"]:
            p["lenses"].append("design")
        conv: Json = {
            "at": time.time(),
            "base": {lens: len(review_history(c, a.id, lens)) for lens in p["lenses"]},
            "evidence": evidence_rounds(c, a.id, all_jobs()),
        }
        if ruling_waits(c, a.id):  # a split or extension keeps the waiting ruling; a new ruling replaces it
            conv["ruling"] = c.state["converge"][a.id]["ruling"]
        if a.ruling is not None:
            conv["ruling"] = {"text": a.ruling}
            what = f"ruling: {a.ruling}; the count resets after a design-lens APPROVE reviewed after it"
        elif a.extend is not None:
            if a.extend < 1:
                die("--extend N: N rounds, at least 1")
            rows = plan_decision_rows(c.home / c.meta / "PLAN.md") if (c.home / c.meta / "PLAN.md").exists() else {}
            owners = [d for d in rows if re.search(rf"(?<![\w-]){re.escape(d)}(?![\w-])", a.reason or "")]
            if not owners:
                die("--extend needs --reason citing the owner's decision id in PLAN.md's Decisions table")
            conv["extend"] = a.extend  # the review budget only; evidence keeps `evidence_budget`
            what = f"extended by {a.extend} rounds: {a.reason}"
        else:
            if not a.criteria or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", a.split) or a.split in c.quests:
                die("--split NEWID (a new quest id) needs --criteria A3,A7")
            split_criteria(c, a.id, a.split, csv(a.criteria))
            c.quests[a.split] = {
                **{k: p[k] for k in ("risk", "repo", "milestone", "files") if k in p},
                "title": f"{p['title']} (split from {a.id})",
                "status": "planned",
                "needs": [],
                "after": [],
                "provides": [],
                "consumes": [],
                "checks": [dict(x) for x in p["checks"]],
                "lenses": list(p["lenses"]),
                "accepted": {},
                "landed": [],
                "updated": stamp(),
            }
            files.append(f"{c.meta}/quests/{a.split}.md")
            what = f"split {', '.join(csv(a.criteria))} into {a.split}"
        held = c.state.setdefault("converge", {})
        row = {"at": stamp(), "what": what, "was": why} | ({"architecture": architecture} if architecture else {})
        decisions = [*held.get(a.id, {}).get("decisions", []), row]
        held[a.id] = conv | {"decisions": decisions}
        brief = c.home / files[0]
        brief.write_text(note_decision(brief.read_text(), f"Lead, {stamp()[:10]} (converge): {what}."))
        p["updated"] = stamp()
        c.save(f"campaign: converge {a.id}: {what}", tuple(files))
    print(f"{a.id}: {what}")
    return 0


def cmd_accept(a: argparse.Namespace) -> int:
    with writing() as c:
        p = c.quest(a.id)
        if a.lens not in LENSES:
            die(f"unknown lens {a.lens}")
        if not p.get("branch"):
            die(f"{a.id} has no branch")
        if a.fix_scope and a.commit:
            die(
                "--fix-scope accepts the branch head, the commit land reads: drop --commit, or have the reviewer review the fix"
            )
        repo = c.repo(p)
        commit = rev(repo, a.commit or p["branch"])
        main_head = rev(repo, main_branch(repo))
        path = review_path(c, a.id, a.lens)
        rel = path.relative_to(c.home)
        reviewed = ""
        findings: dict[str, Json] = {}
        fix_scope: Json = {}
        if not path.exists():
            die(f"no review at {rel}")
        data = path.read_bytes()  # parsed and identified from one read
        r = settled_at(read_review(data.decode(errors="replace")), lambda: (repo, commit))
        blocking = [f["id"] for f in r["findings"] if f["blocking"]]
        if r.get("why") and r["verdict"] != "APPROVE":  # an `APPROVE pending J` whose jobs have not all passed
            die(
                f"{rel}: the verdict is {r['verdict']!r} ({r['why']}): an APPROVE pending is accepted once its jobs pass"
            )
        if r["verdict"] not in ("APPROVE", "CHANGES", "REJECT"):
            die(
                f"{rel}: the verdict is {r['verdict'] or 'missing'!r}, not one of APPROVE, CHANGES, REJECT; a "
                "conditional approval is CHANGES, its conditions blocking findings"
            )
        if r["verdict"] == "REJECT":
            die(f"{a.lens} review rejected {a.id}: re-plan the quest")
        if r["verdict"] == "APPROVE" and blocking:
            die(
                f"{rel}: APPROVE but lists blocking findings {', '.join(blocking)}: the reviewer corrects one or the other"
            )
        if r["verdict"] == "CHANGES" and not blocking:
            die(f"{rel}: CHANGES but lists no findings table")
        if r["verdict"] == "APPROVE" and a.confirm:
            die("an APPROVE needs no --confirm")
        if a.lens == "design" and ruling_waits(c, a.id):
            die(
                f"{a.id}'s converge ruling waits for a design-lens APPROVE reviewed after it: --confirm cannot stand in for it"
            )
        kept = (
            None
            if a.commit
            else restorable(
                c, a.id, a.lens, review=blob_id(c.home, data), said=r["verdict"], commit=commit, main_head=main_head
            )
        )
        if kept is not None:  # what a change to checks alone voided comes back as it was, nothing re-confirmed
            p.setdefault("accepted", {})[a.lens] = kept
            forget_restorable(p, [a.lens])
            p["updated"] = stamp()
            c.save(f"campaign: accept {a.id} {a.lens}: restored as accepted at {kept['commit'][:12]}", (str(rel),))
            unread = [
                x
                for x, v in (
                    ("--confirm", a.confirm),
                    ("--deferred", a.deferred),
                    ("--fix-scope", a.fix_scope),
                    ("--note", a.note),
                )
                if v
            ]
            print(
                f"{a.id}: {a.lens} restored as accepted at {kept['commit'][:12]}: its review and its "
                f"{len(kept['blobs'])} accepted paths are unchanged since a change to checks alone voided it"
                + (f" ({', '.join(unread)} not read)" if unread else "")
            )
            return 0
        deferred = deferrals(c, a.id, r["findings"], a.deferred) if a.deferred else {}
        seen: dict[str, str] = {}
        docs = c.state.get("tested_docs", [])
        if a.lens != "design":  # a design is reviewed before the code exists
            if not r["commit"] or not git_ok(repo, "cat-file", "-e", f"{r['commit']}^{{commit}}"):
                die(f"{rel}: no 'Commit:' line naming the reviewed commit in {repo}")
            reviewed = rev(repo, r["commit"])
            seen = own_blobs(repo, main_head, reviewed)
            since = drift(
                repo, main_head, commit, seen, since=reviewed, diffs=own_diffs(repo, main_head, reviewed), tested=docs
            )
            if r["verdict"] == "APPROVE" and since:
                die(
                    f"the review approved {reviewed[:12]}; {commit[:12]} changes {', '.join(since[:8])} since: "
                    f"have the reviewer review them, or accept --commit {reviewed[:12]}"
                )
            defects = [
                f["id"] for f in r["findings"] if f["blocking"] and f["kind"] == "defect" and f["id"] not in deferred
            ]
            if r["verdict"] == "CHANGES" and not since and defects:
                die(
                    f"{', '.join(defects)}: blocking defects, and {commit[:12]} has the code the review saw: fix "
                    "them, or the reviewer withdraws them"
                )
            unseen = [x for x in since if x not in seen]
            if unseen and r["verdict"] == "CHANGES":
                if not a.fix_scope:
                    die(
                        f"the fix changes {', '.join(unseen[:8])}, which the {a.lens} review never saw: have the reviewer "
                        "review the fix (the review names the fixed commit and approves), or --fix-scope REASON when "
                        "it adds no mechanism (a regression test for a finding)"
                    )
                fix_scope = {"paths": unseen, "reason": a.fix_scope}
        if r["verdict"] == "CHANGES":
            findings = confirmations(repo, commit, reviewed, table=r["findings"], given=a.confirm, deferred=deferred)
        p.setdefault("accepted", {})[a.lens] = {
            "commit": commit,
            "base": merge_base(repo, main_head, commit),
            "criteria": criteria_hash(c, a.id),
            "by": "review",
            "verdict": r["verdict"],
            "note": a.note or "",
            "review": blob_id(c.home, data),
            "reviewed": reviewed,
            "findings": findings,
            **({"fix_scope": fix_scope} if fix_scope else {}),
            "blobs": own_blobs(repo, main_head, commit),
            "diffs": own_diffs(repo, main_head, commit),
            "at": stamp(),
        }
        forget_restorable(p, [a.lens])
        if a.lens not in p["lenses"]:
            p["lenses"].append(a.lens)
        p["updated"] = stamp()
        # the review is committed with its acceptance, so git holds exactly what was accepted
        c.save(f"campaign: accept {a.id} {a.lens} at {commit[:12]}", (str(rel),))
    for fid, f in findings.items():
        if f["kind"] == "defect" and not f["reproduced"] and "deferred" not in f:
            print(f"note: {fid} is a defect and no job shows its probe failing at the reviewed {reviewed[:12]}")
    print(f"{a.id}: {a.lens} accepted at {commit[:12]} ({len(p['accepted'][a.lens]['blobs'])} paths)")
    return 0
