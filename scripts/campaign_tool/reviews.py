"""Reviews and landing gaps: verdicts, acceptances, drift, and what keeps a quest or task from landing."""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import subprocess
import time
from collections.abc import Callable, Collection, Generator, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from .ci import check_evidence, ci_carried, ci_covers, ci_gate
from .core import (
    CI_CHECK,
    FAILED,
    LENSES,
    CampaignError,
    Json,
    csv,
    die,
    git,
    jobs_dir,
    plural,
    section,
    shared,
    stamp,
    table_cells,
    warm_fingerprint,
)
from .evidence import (
    JOB_ID,
    aimed_for,
    citations,
    cited_job,
    criteria_evidence,
    evidence_shape,
    fails_without_met,
    job_problem,
    journal_of,
    own_quest,
    ran_at_code,
    rerun_hold,
    reruns_of,
    unmet_why,
    verify_hold,
)
from .jobs import all_jobs, job_summary, load_job, quest_jobs
from .journals import id_ranges, journal_gaps, journal_state, journals_at, landing_journals
from .mail import answered, inbox
from .repo import (
    ancestor,
    blobs,
    changed,
    file_at,
    has_ref,
    is_meta,
    lead_file,
    locked,
    main_branch,
    merge_base,
    on_commits,
    rev,
)
from .reuse import doc_path, job_at, job_with_key, raced
from .state import criteria_hash, dead_end, lens_floor, outside

if TYPE_CHECKING:  # annotations only: they import this module, so importing them here is a cycle
    from .campaign import Campaign

    Code = Callable[[], tuple[Path, str] | None]  # the quest's code (repository, commit), read when asked


def own_diffs(repo: Path, main_head: str, commit: str) -> dict[str, str]:
    """The quest's own changes at COMMIT (path -> hash of its changed lines against the merge base
    with main): unlike its blob, a path's hash survives main's lines merged into the same file."""
    base = merge_base(repo, main_head, commit)
    paths = [x for x in changed(repo, base, commit) if not is_meta(x)]
    text = git(repo, "diff", "--no-color", "--no-ext-diff", "-U0", base, commit, "--", *paths) if paths else ""
    out: dict[str, str] = {}
    for part in text.split("diff --git ")[1:]:
        lines = part.splitlines()
        path = next((x[6:] for x in lines if x.startswith("+++ b/")), "")
        path = path or next((x[6:] for x in lines if x.startswith("--- a/")), "")
        body = [x for x in lines[1:] if not x.startswith(("index ", "@@"))]  # no positions, no blob ids
        out[path] = hashlib.sha256("\n".join(body).encode()).hexdigest()[:16]
    return out


def plan_decision_rows(plan: Path) -> dict[str, str]:
    """PLAN.md's Decisions table: id -> the text of its Decision column."""
    out: dict[str, str] = {}
    for row in section(plan.read_text(), "Decisions").splitlines():
        cells = table_cells(row) if row.startswith("|") else []
        if cells and cells[0] and cells[0].lower() != "id" and not set(cells[0]) <= set("-: "):
            out[cells[0]] = cells[2] if len(cells) > 2 else " ".join(cells[1:])  # the Decision column
    return out


def deferrals(c: Campaign, pid: str, table: list[Json], given: list[str]) -> dict[str, Json]:
    """`--deferred FINDING=DECISION`: each names a blocking finding the owner moved to the quest or gate
    its PLAN.md decision names (`quest X`, `gate X`, or an existing quest's id). Refuses a decision not in
    the Decisions table, one naming no carrier, and a finding that does not block."""
    rows = shared(c.home / c.meta / "PLAN.md", plan_decision_rows) or {}
    blocking = [f["id"] for f in table if f["blocking"]]
    out: dict[str, Json] = {}
    for item in given:
        fid, sep, did = item.partition("=")
        if not sep or not fid or not did:
            die(f"--deferred FINDING=DECISION, not {item!r}")
        if fid not in blocking:
            die(f"{fid} is not a blocking finding in the review (blocking: {', '.join(blocking) or 'none'})")
        if did not in rows:
            die(f"{did} is not in PLAN.md's Decisions table: the owner's decision is recorded there first")
        text = rows[did]
        named = [(k.lower(), n.rstrip(".,;:-")) for k, n in CARRIER.findall(text)]
        carriers = [f"gate {n}" for k, n in named if k == "gate"]
        carriers += [f"quest {n}" for k, n in named if k == "quest" and n in c.quests and n != pid]
        carriers += [
            f"quest {q}" for q in c.quests if q != pid and re.search(rf"(?<![\w-]){re.escape(q)}(?![\w-])", text)
        ]
        carriers = list(dict.fromkeys(carriers))
        if not carriers:
            missing = [n for k, n in named if k == "quest" and n not in c.quests]
            die(
                f"{did} names quest {missing[0]}, which does not exist"
                if missing
                else f"{did} names no quest or gate that carries {fid}: PLAN.md's decision says where it goes"
            )
        out[fid] = {"decision": did, "carrier": carriers}
    return out


def confirmations(
    repo: Path,
    commit: str,
    reviewed: str,
    *,
    table: list[Json],
    given: list[str],
    deferred: dict[str, Json] | None = None,
) -> dict[str, Json]:
    """Each blocking finding of a CHANGES review with the jobs that confirm its fix: jobs of the quest's
    repository that passed at the accepted commit's code, named for that finding (`--confirm C1=J1,J2`).
    Records whether a run of the same command failed at the reviewed code (the failure reproduced). A
    DEFERRED finding needs no job: the carrying quest or gate proves it, and the record keeps the deferral."""
    deferred = deferred or {}
    unsaid = [  # a table without the column (None) predates it
        f["id"]
        for f in table
        if f["blocking"] and f["introduced"] is not None and not re.match(r"this branch\b", f["introduced"].lower())
    ]
    if unsaid:
        die(
            f"{', '.join(unsaid)}: a blocking finding's Introduced is `this branch` or `main` (a defect already "
            "on main blocks nothing: a hunt row); the reviewer fills it in"
        )
    kinds = {f["id"]: f["kind"] for f in table}
    named: dict[str, list[str]] = {}
    for item in given:
        fid, sep, jobs = item.partition("=")
        if not sep or not csv(jobs):
            die(f"--confirm FINDING=JOB[,JOB], not {item!r}")
        if fid not in kinds:
            die(f"no finding {fid} in the review (its findings: {', '.join(kinds) or 'none'})")
        named.setdefault(fid, []).extend(csv(jobs))
    both = [fid for fid in named if fid in deferred]
    if both:
        die(f"{', '.join(both)}: confirmed and deferred; one or the other")
    missing = [f["id"] for f in table if f["blocking"] and f["id"] not in named and f["id"] not in deferred]
    if missing:
        die(
            "; ".join(f"{fid} has no confirming job" for fid in missing)
            + ": the suite job passing its fix's test at the fixed commit, as --confirm FINDING=JOB"
        )
    problem = job_problem(repo, [commit])
    out: dict[str, Json] = {
        fid: {"kind": kinds[fid], "jobs": [], "reproduced": False, "deferred": d} for fid, d in deferred.items()
    }
    for fid, jids in named.items():
        why = [w for w in map(problem, dict.fromkeys(jids)) if w]
        if why:
            die(f"{fid}: " + "; ".join(why) + f" (a confirming job passed at {commit[:12]}'s code in {repo})")
        jobs = [passed_at(load_job(jobs_dir() / jid), commit) for jid in dict.fromkeys(jids)]
        out[fid] = {
            "kind": kinds[fid],
            "jobs": [job_summary(j) for j in jobs],
            "reproduced": bool(reviewed) and any(failed_at(j, reviewed) for j in jobs),
        }
    return out


def passed_at(job: Json, commit: str) -> Json:
    """The run of this job's command that passed at COMMIT's code: the job itself, or its rerun."""
    twin = job_at(job["spec"], commit, merged=True)
    return twin if twin is not None else job


def failed_at(job: Json, commit: str) -> bool:
    """Whether the same job (command, directory, level, environment) failed at COMMIT's code."""
    with contextlib.suppress(CampaignError, KeyError):
        twin = job_with_key({**job["spec"], "commit": commit})
        return twin is not None and twin["state"].get("state") in ("failed", "timeout")
    return False


def drift(
    repo: Path,
    main_head: str,
    target: str,
    accepted: dict[str, str],
    *,
    since: str,
    diffs: dict[str, str] | None = None,
    tested: Sequence[str] = (),
) -> list[str]:
    """Quest paths whose own changes at target differ from what was accepted at SINCE: a path's blob,
    or with DIFFS its changed lines, so main's lines merged into a quest file keep it. Only the quest's
    own diff against its merge base with main counts: an accepted path it no longer changes counts
    unless merges of main took it off (`merged_off`), and documentation no TESTED glob matches never does."""
    base = merge_base(repo, main_head, target)
    now_paths = [x for x in changed(repo, base, target) if not is_meta(x) and not doc_path(x, tested)]
    at_target = blobs(repo, target, now_paths)
    out = [x for x in now_paths if accepted.get(x) != at_target[x]]
    if diffs is not None and out:
        own = own_diffs(repo, main_head, target)
        out = [x for x in out if diffs.get(x) is None or diffs[x] != own.get(x)]
    rest = [x for x in accepted if x not in at_target and not doc_path(x, tested)]
    return out + [x for x in rest if not merged_off(repo, main_head, since, target, x)]


def merged_off(repo: Path, main_head: str, since: str, target: str, path: str) -> bool:
    """Whether only merges of main changed PATH on TARGET's first-parent line after SINCE: each commit
    there that changes it is a merge that takes it from a parent main holds (MAIN_HEAD's ancestor)
    that changed it since their merge base (what the merge brings). A commit that is no merge, a
    merge of another branch (a task's), or one that edits PATH or takes an untouched side's copy (a
    resolution reverting the quest's change), changes what was reviewed."""
    line = git(repo, "log", "--first-parent", "--format=%H %P", f"{since}..{target}", "--", path).splitlines()
    for commit, first, *others in (x.split() for x in line):
        if not others:
            return False
        blob = blobs(repo, commit, [path])[path]
        brought = [p for p in others if blobs(repo, p, [path])[path] == blob and ancestor(repo, p, main_head)]
        if not any(blob != blobs(repo, merge_base(repo, first, p), [path])[path] for p in brought):
            return False
    return True


# the whole verdict is one word: "APPROVE WITH CONDITIONS" is no APPROVE
VERDICT = re.compile(r"^Verdict:\s*\**\s*(\S[^\n]*?)[\s*.]*$", re.M)
VERDICT_WORD = re.compile(
    r"\**(APPROVE|CHANGES|REJECT)\**(?:\s*[.:;,\u2014\u2013-](?:\s|$)|\s+[\u2014\u2013-]\s|$)", re.I
)
REVIEWED = re.compile(r"^Commit:\s*\**\s*`?(?:[\w.-]+:)?([0-9a-f]{7,64})\b", re.M)  # sha or repo:sha


# a round heading: `## Round N` (or h1), no possessive, its next non-blank line a Commit or Verdict line
ROUND = re.compile(r"^#{1,2}[ \t]+Round[ \t]+(\d+)\b(?!['\u2019])[^\n]*\n(?:[ \t]*\n)*(?:Commit|Verdict):", re.M | re.I)
HEADING = re.compile(r"^#+\s", re.M)
HEADED = re.compile(r"^##\s[^\n]*\(Commit:\s*`?(?:[\w.-]+:)?([0-9a-f]{7,64})\b[^\n]*$", re.M)  # `## X (Commit: sha)`
CARRIER = re.compile(r"\b(quest|gate)\s+`?([\w][\w.-]*)", re.I)


def review_path(c: Campaign, pid: str, lens: str) -> Path:
    return c.home / c.meta / "reviews" / f"{pid}-{lens}.md"


def review_rounds(text: str) -> list[str]:
    """A review's rounds in file order. A round starts at a `Commit:` line or at a `## ` heading that
    carries `(Commit: X)` or is a `Round N` heading (ROUND: a `### Round 2's findings` is none); a `Commit:` line right
    under such a heading is that round's own. `Round N` headings must not descend (a repeat is allowed), else the
    file is refused: the form is never guessed."""
    heads = [int(n) for n in ROUND.findall(text)]
    if heads != sorted(heads):
        die(
            "review rounds are out of order: `## Round N` headings must ascend, each round after the older "
            f"one (found {', '.join(map(str, heads))}); move the rounds into file order, newest last"
        )
    starts: list[tuple[int, bool]] = []  # (offset, a round heading)
    marks = [*REVIEWED.finditer(text), *HEADED.finditer(text), *ROUND.finditer(text)]
    for m in sorted(marks, key=lambda x: (x.start(), x.re is REVIEWED)):
        heading = m.re is not REVIEWED
        if starts and starts[-1][0] == m.start():
            continue
        if not heading and starts and starts[-1][1] and not HEADING.search(text, starts[-1][0] + 1, m.start()):
            continue
        starts.append((m.start(), heading))
    return [text[o : starts[i + 1][0] if i + 1 < len(starts) else len(text)] for i, (o, _) in enumerate(starts)]


def newest_round(text: str) -> str:
    """The text of the review's newest round: the last in file order (see review_rounds)."""
    found = review_rounds(text)
    return found[-1] if found else text


def read_review(text: str) -> Json:
    """A review file's verdict, the commit it reviewed, and its findings table: ID, blocking, kind, and
    by its header Introduced and Class. An appended re-check counts: the newest round is read (see
    newest_round). A nit or a row Introduced on main never blocks, and a CHANGES whose findings all do
    not block is an APPROVE. `APPROVE pending J1 J2` is settled by its jobs (`settle`; at the quest's
    code, `settled_at`), which "pending" lists."""
    text = newest_round(text)
    verdict, reviewed = VERDICT.search(text), REVIEWED.search(text) or HEADED.search(text)
    findings: list[Json] = []
    head: list[str] = []
    for row in (section(text, "Findings") or text).splitlines():
        cells = [x.strip("*` ") for x in table_cells(row)] if row.startswith("|") else []
        if cells and cells[0].lower() == "id":
            head = [x.lower() for x in cells]
        if len(cells) < 3 or cells[0].lower() in ("id", "") or set(cells[0]) <= set("-: "):
            continue
        kind, field = cells[2].lower(), dict(zip(head, cells))
        introduced = field.get("introduced")  # None: a table without the column
        main = bool(introduced and re.match(r"main\b", introduced.lower()))
        findings.append(
            {
                "id": cells[0],
                "blocking": cells[1].lower() == "yes" and kind != "nit" and not main,
                "kind": kind,
                "introduced": introduced,
                "main": main,
                "class": " ".join(field.get("class", "").lower().split()),
            }
        )
    said = verdict.group(1) if verdict else ""
    pending = PENDING.match(said)
    word = VERDICT_WORD.match(said)  # "APPROVE. All closed." is APPROVE; "APPROVE WITH CONDITIONS" is not
    said = word.group(1).upper() if word else said
    out: Json = {
        "verdict": "APPROVE" if said == "CHANGES" and findings and not any(f["blocking"] for f in findings) else said,
        "commit": reviewed.group(1) if reviewed else "",
        "findings": findings,
        "not_run": section(text, "Not run"),
    }
    jids = JOB_ID.findall(pending.group(1)) if pending else []
    return {**out, "pending": jids, **settle(jids)} if jids else out


def settled_at(r: Json, code: Code) -> Json:
    """Review reading R with its pending jobs (`read_review`) settled at the quest's CODE, read only then."""
    return {**r, **settle(r["pending"], code())} if r.get("pending") else r


PENDING = re.compile(r"\**APPROVE\**\s+pending\b(.*)", re.I)  # `APPROVE pending J1 J2`


def settle(jids: list[str], code: tuple[Path, str] | None = None) -> Json:
    """An `APPROVE pending JIDS` verdict as its jobs settle it, each by its run that settles it
    (`settled_by`, at CODE): CHANGES naming the first that ended without passing (a fails-without job
    without its failure, or a raced pass), "pending" while any is queued or running, else APPROVE; `why`
    says which jobs."""
    runs = [(jid, settled_by(load_job(jobs_dir() / jid), code)) for jid in jids]

    def name(jid: str, j: Json) -> str:
        return jid if j["id"] == jid else f"{jid}'s rerun {j['id']}"

    for jid, j in runs:
        state = j["state"].get("state")
        missed = j["spec"].get("fails_without") and not fails_without_met(j)
        if state not in ("queued", "running") and (state != "done" or missed):
            return {"verdict": "CHANGES", "why": f"pending job {name(jid, j)} {state or 'not found'}"}
        if raced(j):  # a slot pass another job's code raced is no result
            return {"verdict": "CHANGES", "why": f"pending job {name(jid, j)} raced: {raced(j)}"}
    live = [j["id"] for _, j in runs if j["state"].get("state") in ("queued", "running")]
    return {"verdict": "pending", "why": f"on {' '.join(live)}"} if live else {"verdict": "APPROVE"}


def settled_by(job: Json, code: tuple[Path, str] | None) -> Json:
    """The run that settles pending JOB: the latest handed back of JOB and its recorded reruns
    (`reruns_of`) that ran at CODE's code (repository, commit), else JOB itself. No other run of its
    command counts, and none without CODE."""
    if code is None or not job["spec"]:
        return job
    runs = [(float(job["spec"].get("submitted", 0)), job), *reruns_of(job["id"])]
    here = [(t, j) for t, j in runs if ran_at_code(j, *code)]
    return max(here, key=lambda x: x[0])[1] if here else job


def quest_code(c: Campaign, pid: str) -> Code:
    """The quest's code `settle` reads a pending review at: its repository and branch head."""

    def code() -> tuple[Path, str] | None:
        p = c.quests[pid]
        with contextlib.suppress(CampaignError):
            return (c.repo(p), rev(c.repo(p), p["branch"])) if p.get("branch") else None
        return None

    return code


ROUND_BUDGET = 3  # review rounds on one lens that end CHANGES or REJECT before the converge item opens
EVIDENCE_BUDGET = (
    6  # evidence rounds (changes of the quest's own code with `--for` jobs) since the quest's last converge decision
)


def review_revisions(c: Campaign, pid: str, lens: str) -> list[tuple[float, str]]:
    """A lens's review file as (commit time, text) per git revision, oldest first, then its present text
    (dated by its mtime) when it differs from the last revision."""
    path = review_path(c, pid, lens)
    rel = str(path.relative_to(c.home))
    out: list[tuple[float, str]] = []
    for line in git(c.home, "log", "--reverse", "--format=%H %ct", "--", rel, check=False).splitlines():
        h, when = line.split()
        out.append((float(when), git(c.home, "show", f"{h}:{rel}", check=False)))
    if path.exists() and (not out or path.read_text().strip() != out[-1][1].strip()):
        out.append((path.stat().st_mtime, path.read_text()))
    return out


def commit_key(repo: Path, sha: str) -> str:
    """A review's `Commit:` value as one key: the full sha it resolves to in REPO, else its lowercased prefix."""
    sha = sha.lower()
    full = git(repo, "rev-parse", "--verify", "-q", f"{sha}^{{commit}}", check=False).strip()
    return full if re.fullmatch(r"[0-9a-f]{40,64}", full) else sha


def review_history(c: Campaign, pid: str, lens: str) -> list[str]:
    """The verdict of each review round of a lens, oldest first (`review_reads`)."""
    return [r["verdict"] for r in review_reads(c, pid, lens)]


def review_reads(c: Campaign, pid: str, lens: str) -> list[Json]:
    """Each review round of a lens as `read_review` reads it, oldest first. A round is a reviewed commit
    (normalized by `commit_key`; an unresolvable prefix joins the full sha it prefixes) across every
    revision of the review file in git and its present text; a round without a commit is its position in
    the file. A later revision gives a round's reading."""
    repo = c.repo(c.quests[pid])
    rounds: list[tuple[str, Json]] = []  # (key, reading) per revision's round, oldest first
    for _, text in review_revisions(c, pid, lens):
        with contextlib.suppress(CampaignError):
            parts = review_rounds(text)
            head = text[: text.index(parts[0])] if parts else ""
            if re.search(r"(?m)^\W*Verdict:", head):  # a template round 1 above the first `## Round` heading
                parts = [head, *parts]
            for j, part in enumerate(parts or [text]):
                info = settled_at(read_review(part), quest_code(c, pid))
                key = commit_key(repo, info["commit"]) if info["commit"] else f"position {j}"
                rounds.append((key, info))
    keys = [k for k, _ in rounds]
    full = {k: max((f for f in keys if f.startswith(k)), key=len) for k in keys if re.fullmatch(r"[0-9a-f]+", k)}
    seen: dict[str, Json] = {}
    for k, said in rounds:
        seen[full.get(k, k)] = said
    return list(seen.values())


def approved_since(c: Campaign, pid: str, lens: str, at: float) -> bool:
    """Whether a revision of the lens's review committed at or after AT (second resolution) has an APPROVE
    as its newest round."""
    for when, text in review_revisions(c, pid, lens):
        if when >= int(at):
            with contextlib.suppress(CampaignError):
                if settled_at(read_review(text), quest_code(c, pid))["verdict"] == "APPROVE":
                    return True
    return False


def proving(c: Campaign, pid: str, jobs: list[Json]) -> list[Json]:
    """The quest's jobs tagged `--for` some criterion: its evidence rounds' jobs."""
    return [
        j
        for j in quest_jobs(jobs, c.ident, pid)
        if any((t.get("campaign"), t.get("quest")) == (c.ident, pid) and t.get("for") for t in j.get("tags", []))
    ]


def round_start(group: list[Json]) -> float:
    return min(float(j["spec"].get("submitted") or 0) for j in group)


def round_base(repo: Path, main: str, commit: str) -> str:
    """Where COMMIT's own changes start: its merge base with main, or, once main holds it, its merge base
    with main just before the first-parent commit that brought it in, so landing keeps a round's key; ""
    for a commit of main's own first-parent line (a merge-base build)."""
    if not ancestor(repo, commit, main):
        return merge_base(repo, main, commit)
    later = set(git(repo, "rev-list", "--ancestry-path", f"{commit}..{main}").split())
    line = git(repo, "rev-list", "--first-parent", f"{commit}..{main}").split()
    landing = next((x for x in reversed(line) if x in later), "")
    up = rev(repo, f"{landing}^1") if landing else commit
    return "" if up == commit else merge_base(repo, up, commit)


def own_text(repo: Path, main: str, commit: str) -> str:
    """A hash of the full text of the quest's own diff at COMMIT, line positions included (from
    `round_base`, .campaign/ excluded; an empty diff is main's code); "" for main's own commit."""
    base = round_base(repo, main, commit)
    if not base:
        return ""
    paths = [x for x in changed(repo, base, commit) if not is_meta(x)]
    text = git(repo, "diff", "--no-color", "--no-ext-diff", "-U0", base, commit, "--", *paths) if paths else ""
    body = [x for x in text.splitlines() if not x.startswith("index ")]  # blob ids name main's lines too
    return hashlib.sha256("\n".join(body).encode()).hexdigest()


def own_round(repo: Path | None, commit: str, mains: dict[str, str]) -> str:
    """What makes COMMIT's jobs a round of their own: the text of the quest's own diff there (`own_text`);
    "" for main's own commit, which is no round and, landed or not, no quest head becomes."""
    if commit == "unversioned" or repo is None:
        return commit
    try:
        main = mains.get(str(repo)) or mains.setdefault(str(repo), rev(repo, main_branch(repo)))
        return on_commits(("own_text", str(repo), main, commit), lambda: own_text(repo, main, commit))
    except CampaignError:  # the commit or main is gone: the head alone names the round
        return commit


def evidence_groups(c: Campaign, pid: str, jobs: list[Json]) -> dict[str, list[Json]]:
    """The quest's evidence rounds, each keyed by its first head: its `--for` jobs grouped by the quest's
    own code at their head (`own_round`), so journal-only commits, merges from main, merge-base builds and
    reruns at a later head of the same code join the round they repeat or count none."""
    from .status import rounds  # noqa: PLC0415  (status imports this module)

    firsts: dict[str, str] = {}
    out: dict[str, list[Json]] = {}
    mains: dict[str, str] = {}
    for commit, group in sorted(rounds(proving(c, pid, jobs)).items(), key=lambda kv: round_start(kv[1])):
        repo = group[0]["spec"].get("repo")
        if key := own_round(Path(repo) if repo else None, commit, mains):
            out.setdefault(firsts.setdefault(key, commit), []).extend(group)
    return out


def evidence_rounds(c: Campaign, pid: str, jobs: list[Json]) -> int:
    return len(evidence_groups(c, pid, jobs))


def task_start(c: Campaign, p: Json, t: Json) -> float:
    """When task T began: its branch's first commit past its base (in the code repository, and its
    journal's branch in the home), else now (a step not begun yet)."""
    times = [time.time()]
    for repo, base in [(c.repo(p), t.get("base", "")), *([(c.home, main_branch(c.home))] if t.get("journal") else [])]:
        if base and t.get("branch"):
            out = git(repo, "log", "--format=%ct", f"{base}..{t['branch']}", "--", check=False)
            times += [float(x) for x in out.split()]
    return min(times)


def planned_steps(c: Campaign, p: Json, since: float) -> int:
    """A step quest's planned steps begun after SINCE (its tasks not dropped): each one's round spends no
    evidence budget of that period, and of no later one."""
    return sum(t.get("status") != "dropped" and task_start(c, p, t) > since for t in p.get("tasks", {}).values())


def ruling_waits(c: Campaign, pid: str) -> bool:
    """Whether the quest's recorded converge ruling still lacks a design APPROVE reviewed after it: until
    one, `accept design` and `land` refuse, while jobs, verify and rerun run."""
    conv = c.state.get("converge", {}).get(pid, {})
    return bool(conv.get("ruling")) and not approved_since(c, pid, "design", float(conv.get("at", 0)))


RULING_WAITS = "its ruling waits for a design-lens APPROVE reviewed after it"


def converge_item(c: Campaign, pid: str, jobs: list[Json] | None = None, *, ruling: bool = True) -> tuple[str, float]:
    """Why the quest's rounds are stopped for a converge decision ("" when they are not) and when the item
    opened: the budget-th review round on a lens ended CHANGES or REJECT, or one did with a blocking
    finding whose Class an earlier round's blocking finding had (opened at that review's newest revision), `evidence_budget` evidence rounds ran since the last decision or status's treadmill fired
    (opened at the newest evidence round's start), or, with RULING, a recorded ruling still lacks a design
    APPROVE committed after it (opened at the ruling; `ruling_waits`), named beside any cause the gate
    refuses jobs for."""
    from .status import treadmill  # noqa: PLC0415  (status imports this module)

    p = c.quests[pid]
    if p["status"] not in ("active", "review"):
        return "", 0.0
    conv = c.state.get("converge", {}).get(pid, {})
    budget = conv.get("extend") or int(c.state.get("round_budget", ROUND_BUDGET))
    ebudget = int(c.state.get("evidence_budget", EVIDENCE_BUDGET))
    since = float(conv.get("at", 0))
    why, at = "", since
    for lens in p["lenses"]:
        reads = review_reads(c, pid, lens)[conv.get("base", {}).get(lens, 0) :]
        said = [r["verdict"] for r in reads]
        earlier = {x for r in reads[:-1] for x in classes(r)}
        again = sorted(x for x in classes(reads[-1]) if x in earlier) if reads else []
        if said and said[-1] in ("CHANGES", "REJECT") and (len(said) >= budget or again):
            why = (
                f"{len(said)} {lens} review rounds, the last {said[-1]}"
                if len(said) >= budget
                else f"a blocking {lens} finding of class {again[0]!r} again, after an earlier round's"
            )
            at = max(since, review_revisions(c, pid, lens)[-1][0])
            break
    if not why:
        jobs = all_jobs() if jobs is None else jobs
        groups = evidence_groups(c, pid, jobs).values()
        n = sum(round_start(g) > since for g in groups)  # rounds the quest made since its last decision
        recent = [j for j in jobs if float(j["spec"].get("submitted") or 0) > since]
        if n >= ebudget + planned_steps(c, p, since):
            why = f"{n} evidence rounds since its last decision"
        elif treadmill(c, pid, recent, time.time()):
            why = "its evidence rounds are barren (status shows the counts)"
        at = max([since, *map(round_start, groups)])
    alone = False  # open for the ruling's design wait only: a decision cites the last one's architecture review
    if ruling and ruling_waits(c, pid):
        alone = not why
        held = f"`accept {pid} design` and land wait for it"
        gate = f", and {why} (new rounds refused)" if why else ""
        why, at = f"{RULING_WAITS} ({'' if gate else 'jobs run; '}{held}){gate}", since
    if not why:
        return "", 0.0
    text = (
        f"converge {pid}: {why}. Stop fixing instances: name the class and its sites, or the design that ends it. "
        f"Lead: `campaign converge {pid} --ruling TEXT` (reviewed again by design), "
        f"`--split NEWID --criteria A3,A7` or `--extend N --reason PLAN-DECISION-ID`"
    )
    cited = conv["decisions"][-1].get("architecture", "") if alone and conv.get("decisions") else ""
    if cited:
        text += f". The decision cites the ruling's architecture review ({cited[:12]}): no new architect"
    elif conv.get("decisions"):
        text += (
            f". A repeat: first a fresh architect on the strongest model commits "
            f"{review_path(c, pid, 'architecture').relative_to(c.home)} (templates/architecture.md), which the decision cites"
        )
    return text, at


def classes(reading: Json) -> list[str]:
    """The Class values of a review round's blocking findings."""
    return [f["class"] for f in reading["findings"] if f["blocking"] and f["class"]]


def converge_open(c: Campaign, pid: str, jobs: list[Json] | None = None) -> str:
    """Why the quest's rounds are stopped for a converge decision, "" when they are not (`converge_item`)."""
    return converge_item(c, pid, jobs)[0]


def opened_head(c: Campaign, pid: str, at: float, jobs: list[Json]) -> str:
    """The quest branch's head when its converge item opened at AT: the commit of the newest evidence round
    since the last decision that started by AT, else (no such round) its newest first-parent commit dated
    before AT's second (one in that second is taken as after); "" without one."""
    since = float(c.state.get("converge", {}).get(pid, {}).get("at", 0))
    starts = {k: round_start(g) for k, g in evidence_groups(c, pid, jobs).items()}
    named = [(t, k) for k, t in starts.items() if k != "unversioned" and since < t <= at]
    if named:
        return max(named)[1]
    p = c.quests[pid]
    repo = c.repo(p)
    tip = rev(repo, p["branch"]) if p.get("branch") else ""
    return git(repo, "rev-list", "-1", "--first-parent", f"--until=@{int(at) - 1}", tip, check=False) if tip else ""


def architecture_review(c: Campaign, pid: str) -> str:
    """The commit of the architecture review a repeat converge decision cites: `reviews/ID-architecture.md`
    committed at or after the open item's opening with a Verdict line, or, in an item open only for the
    ruling's design wait, the one the last decision cited. "" on a quest without an earlier converge
    decision; dies when a repeat has none."""
    decisions = c.state.get("converge", {}).get(pid, {}).get("decisions")
    if not decisions:
        return ""
    if decisions[-1].get("architecture") and ruling_waits(c, pid) and not converge_item(c, pid, ruling=False)[0]:
        return decisions[-1]["architecture"]
    _, at = converge_item(c, pid)
    rel = str(review_path(c, pid, "architecture").relative_to(c.home))
    for line in git(c.home, "log", "--format=%H %ct", "--", rel, check=False).splitlines():
        h, when = line.split()
        if int(when) >= int(at) and re.search(
            r"(?m)^\W*Verdict:[ \t]*[^<\s]", git(c.home, "show", f"{h}:{rel}", check=False)
        ):
            return h
    die(
        f"converge {pid} opened again after a decision: a fresh architect on the strongest model commits {rel} "
        f"(templates/architecture.md) with a Verdict line after the item opened ({stamp(at)}), and the decision cites it"
    )


def converge_gate(
    c: Campaign, pid: str, commit: str, jobs: list[Json] | None = None, *, fails_without: bool = False
) -> None:
    """Refuses a new round of a quest with an open converge item: evidence, a verification or a rerun at
    COMMIT, unless COMMIT already has its round (a plain job's: a fails-without job gives it none), is the
    head the item opened at, or, for a FAILS_WITHOUT job only, is a mutant of that head (its first parent,
    on neither the quest branch nor a task's). A recorded ruling waiting for its design APPROVE refuses
    none (`ruling_waits`)."""
    jobs = all_jobs() if jobs is None else jobs
    if any(j["spec"].get("commit") == commit and not j["spec"].get("fails_without") for j in proving(c, pid, jobs)):
        return
    text, at = converge_item(c, pid, jobs, ruling=False)  # a ruling's wait holds accept and land only
    if not text:
        return
    p = c.quests[pid]
    repo = c.repo(p)
    head = opened_head(c, pid, at, jobs)
    lines = [p["branch"], *(t.get("branch", "") for t in p.get("tasks", {}).values())]
    mains: dict[str, str] = {}
    if commit and not fails_without and any(b and ancestor(repo, commit, b) for b in lines):
        key = own_round(repo, commit, mains)  # a head of its lines with a round's code, or main's: no new round
        if key in ("", *(own_round(repo, x, mains) for x in evidence_groups(c, pid, jobs))):
            return
    if head and commit == head:
        return
    up = git(repo, "rev-parse", "--verify", "-q", f"{commit}^1", check=False) if commit and fails_without else ""
    if head and up == head and not any(b and ancestor(repo, commit, b) for b in lines):
        return
    die(text)


def blob_id(repo: Path, data: bytes) -> str:
    p = subprocess.run(["git", "-C", str(repo), "hash-object", "--stdin"], input=data, capture_output=True)
    if p.returncode != 0:
        die(f"git hash-object: {p.stderr.decode(errors='replace').strip()}")
    return p.stdout.decode().strip()


def review_identity(c: Campaign, pid: str, lens: str) -> str:
    """The review file's git blob id: what an acceptance accepted, "" when there is none."""
    path = review_path(c, pid, lens)
    return blob_id(c.home, path.read_bytes()) if path.exists() else ""


RESTORABLE = "restorable"  # in a history entry: by lens, the acceptances its change to checks alone voided


def forget_restorable(p: Json, lenses: Collection[str] | None = None) -> None:
    """Drops the voided acceptances of LENSES (every lens with None) that quest P's history keeps to
    restore: a new acceptance replaces one, and a change of risk, or a weakening beyond checks, voids
    them for good."""
    for h in p.get("history", []):
        kept = h.get(RESTORABLE, {})
        for lens in list(kept) if lenses is None else lenses:
            kept.pop(lens, None)
        if RESTORABLE in h and not kept:
            del h[RESTORABLE]


def restorable(c: Campaign, pid: str, lens: str, *, review: str, said: str, commit: str, main_head: str) -> Json | None:
    """The acceptance of LENS a change to checks alone voided, as it was, when nothing it accepted has
    changed: the review file is the accepted blob (REVIEW) and reads the same verdict (SAID), the
    criteria are the same, no risk change came after, and at COMMIT every accepted path holds its
    accepted blob and the quest changes no other code (`drift` by blobs). Else None."""
    return None  # mutant: a voided acceptance never comes back
    p = c.quests[pid]
    history = p.get("history", [])
    at = next((i for i in reversed(range(len(history))) if lens in history[i].get(RESTORABLE, {})), None)
    if at is None or any("risk" in h for h in history[at + 1 :]):
        return None
    kept: Json = history[at][RESTORABLE][lens]
    if (kept.get("review"), kept.get("verdict"), kept.get("criteria")) != (review, said, criteria_hash(c, pid)):
        return None
    repo, accepted = c.repo(p), kept.get("blobs", {})
    with contextlib.suppress(CampaignError):
        if blobs(repo, commit, list(accepted)) != accepted:
            return None
        tested = c.state.get("tested_docs", [])
        return None if drift(repo, main_head, commit, accepted, since=kept["commit"], tested=tested) else dict(kept)
    return None


def verdict(c: Campaign, pid: str, lens: str) -> str:
    """A reviewer's verdict on the quest; "none yet" without a review file."""
    review = review_path(c, pid, lens)
    if not review.exists():
        return "none yet"
    try:
        r = settled_at(read_review(review.read_text()), quest_code(c, pid))
    except CampaignError:
        return "rounds out of order"
    return f"{r['verdict']} ({r['why']})" if r.get("why") else r["verdict"] or "no verdict"


def newest_read(c: Campaign, pid: str, lens: str) -> Json | None:
    """The lens's review as `read_review` reads its newest round; None without one, or out of order."""
    path = review_path(c, pid, lens)
    with contextlib.suppress(CampaignError, OSError):
        return settled_at(read_review(path.read_text()), quest_code(c, pid))
    return None


def bound_lenses(c: Campaign, pid: str) -> list[str]:
    """The quest's lenses, then each other lens whose written review binds: its newest round says CHANGES
    or REJECT, or its rounds are out of order. It binds as an owed lens does, until accepted or approved."""
    lenses: list[str] = c.quests[pid]["lenses"]
    written = [x for x in LENSES if x not in lenses and review_path(c, pid, x).exists()]
    return [
        *lenses,
        *(x for x in written if (r := newest_read(c, pid, x)) is None or r["verdict"] in ("CHANGES", "REJECT")),
    ]


def hunt_candidates(c: Campaign, pid: str, lens: str) -> list[str]:
    """The newest round's findings marked Introduced main: they block nothing, and each is a hunt row."""
    r = newest_read(c, pid, lens)
    return [f["id"] for f in r["findings"] if f["main"] and f["kind"] != "nit"] if r else []


def required_probes(c: Campaign, pid: str, lens: str) -> str:
    """The newest round's "Not run" on one line: what the next round must probe; "" without one."""
    r = newest_read(c, pid, lens)
    para = re.split(r"\n\s*\n", r["not_run"].strip())[0] if r else ""
    line = " ".join(para.split())
    return "" if line.startswith("<") else line


def review_step(said: str, pid: str, lens: str) -> str:
    """What a review's verdict asks for next."""
    word = said.partition(" (")[0]
    if said == "APPROVE":
        return f"approved; `campaign accept {pid} {lens}`"
    if word == "pending":
        return f"verdict APPROVE {said}: APPROVE once they pass, CHANGES if one does not"
    if said == "CHANGES":
        return f"verdict CHANGES; fix what blocks, a test each, then `campaign accept {pid} {lens} --confirm FINDING=JOB ...` (the suite job)"
    if word == "CHANGES":
        return f"verdict {said}; fix it, then the {lens} reviewer reviews the fix"
    if said == "REJECT":
        return "verdict REJECT; re-plan the quest"
    if said == "none yet":
        return f"not reviewed yet; launch a {lens} reviewer"
    return f"its review has {said}; the reviewer writes `Verdict: APPROVE|CHANGES|REJECT`"


def waits_line(c: Campaign, unmet: list[str]) -> str:
    dead = [why for d in unmet if (why := dead_end(c, d))]
    return f"land {', '.join(unmet)} first" + (f" ({'; '.join(dead)}: rewire it)" if dead else "")


def main_moved(repo: Path, main_head: str, base: str) -> list[str]:
    """The files main changed since a branch's merge base, its campaign records aside: what a landing
    needs merged into the branch. `landing_gaps` refuses with them and `--merge-main` merges for them."""
    return [x for x in changed(repo, base, main_head) if not is_meta(x)]


class Gap(NamedTuple):
    """What keeps a quest from landing: code decides by its KIND (needs, main, files, journal, tasks,
    criteria, messages, stale, check, review, ci), people read its TEXT, and a "stale" gap's JOBS are
    the evidence jobs to rerun."""

    kind: str
    text: str
    jobs: tuple[str, ...] = ()


EVIDENCE_GAPS = ("criteria", "stale", "check")  # what a merge from main can void


def landing_gaps(
    c: Campaign, pid: str, target: str, *, final: bool, ci: bool, jobs: list[Json] | None = None
) -> list[str]:
    """What keeps a quest from landing TARGET, each with what to do about it; empty when it can
    land. `land` refuses with these and `status` lists them."""
    return [g.text for g in landing_gap_kinds(c, pid, target, final=final, ci=ci, jobs=jobs)]


def landing_gap_kinds(
    c: Campaign,
    pid: str,
    target: str,
    *,
    final: bool,
    ci: bool,
    jobs: list[Json] | None = None,
    waived: Collection[str] = (),
) -> list[Gap]:
    """`landing_gaps` with each gap's kind, for code that acts on them; the WAIVED failed runs
    (`land --waive`) keep no criterion unmet."""
    warm_fingerprint()
    p = c.quests[pid]
    repo = c.repo(p)
    main = main_branch(repo)
    gaps: list[Gap] = []
    unmet = [d for d in p["needs"] + (p["after"] if final else []) if not c.met(d)]
    if unmet:
        gaps.append(Gap("needs", waits_line(c, unmet)))
    main_head = rev(repo, main)
    base = merge_base(repo, main_head, target)
    moved = main_moved(repo, main_head, base)
    if moved:
        gaps.append(
            Gap(
                "main",
                f"{main} changed {plural(len(moved), 'file')} since {p['branch']} branched (e.g. {moved[0]}): merge {main} "
                f"into it (`campaign land {pid} --merge-main`)",
            )
        )
    paths = changed(repo, base, target)
    owned = [x for x in paths if lead_file(x)]
    if owned:
        gaps.append(Gap("files", f"{p['branch']} edits the lead's files: {', '.join(owned)}"))
    apart = not c.in_home(repo)
    if apart:
        meta = [x for x in paths if is_meta(x)]
        if meta:
            gaps.append(
                Gap(
                    "files",
                    f"{p['branch']} adds campaign files to {repo.name} ({', '.join(meta[:4])}): its journal lives in the home (`campaign get {pid} journal`)",
                )
            )
        gaps += [Gap("journal", x) for x in journal_gaps(c, pid)]
    stray = outside(paths, p["files"])
    if stray:
        gaps.append(
            Gap(
                "files",
                f"{p['branch']} changes files outside its file set ({', '.join(p['files'])}): {', '.join(stray[:8])}",
            )
        )
    for task, t in sorted(p.get("tasks", {}).items()) if final else []:
        if t.get("status") != "dropped" and has_ref(repo, t["branch"]) and not ancestor(repo, t["branch"], target):
            gaps.append(
                Gap(
                    "tasks",
                    f"task {task} is not merged into {target[:12]}: merge {t['branch']}, or drop it (`campaign set {pid} --task {task} status=dropped reason=R`)",
                )
            )
    carried = (landing_journals(c, pid) if apart else journals_at(c, repo, target, pid)) if final else {}
    rows = criteria_evidence(c, pid, [target], carried, jobs, ci=ci, waived=waived) if final else {}
    unproven = [x for x, r in rows.items() if not any(e["met"] for e in r)]
    if unproven:
        gaps.append(
            Gap(
                "criteria",
                f"criteria without evidence at {target[:12]}: {id_ranges(unproven)} ({unmet_why(rows, unproven)}; `campaign status {pid}` lists them)",
            )
        )
    unanswered = [m["id"] for m in inbox(c, pid) if not answered(m, carried.values())] if final else []
    if unanswered:
        gaps.append(
            Gap(
                "messages",
                f"unanswered messages: {', '.join(unanswered)}: answer each in a journal by its id, or close it (`campaign message {pid} --close MSG --reason R`)",
            )
        )
    cited = citations(carried, unproven)
    stale = sorted(
        {
            jid
            for x in unproven
            for jid in row_reruns(
                [w.split()[0] for e in rows[x] for w in e["why"] if w.endswith("ran other code")], cited.get(x, [])
            )
        }
    )
    stale = [x for x in stale if not live_task_job(c, pid, load_job(jobs_dir() / x)["spec"])]  # its task's line
    if stale:  # each job's hint is what its own rerun answers, asked by this quest (`rerun_hold`)
        gaps.append(
            Gap("stale", f"evidence jobs ran other code than {target[:12]}: {rerun_hints(c, pid, stale)}", tuple(stale))
        )
    for missing in check_evidence(c, p, target, ci=ci and ci_covers(c))[0]:
        name, _, why = missing.partition(": ")
        check = next((x for x in p["checks"] if x["name"] == name), None)
        hint = verify_hint(c, pid, check) if check and not check["cmd"].startswith(CI_CHECK) else ""
        gaps.append(Gap("check", f"check {name} is not green at {target[:12]}: {why}" + (f" ({hint})" if hint else "")))
    if ruling_waits(c, pid):
        gaps.append(Gap("review", f"converge {pid}: {RULING_WAITS}: a design reviewer reviews the ruling's code"))
    gaps += [Gap("review", x) for x in review_gaps(c, pid, target, main_head)] if final else []
    if ci and c.state.get("ci") == "github":
        gate = ci_gate(c, p, target)
        if gate.state != "success":
            at = f"{gate.commit[:12]} (carried to {target[:12]} across clean merges)" if gate.carried else target[:12]
            gaps.append(Gap("ci", f"CI at {at}: {gate.state} (--no-ci REASON to land without it)"))
    return gaps


def row_reruns(stale: list[str], cited: list[tuple[str, str]]) -> list[str]:
    """Of a criterion's STALE jobs (each ran other code), the ones its journal rows' CITED (journal, job)
    pairs name: a cited job, or a run of a cited job's command (`evidence_shape`, a later run or a
    mutant's plain test). Every stale one when the rows cite none of them, as for a criterion with no row."""
    shapes = {evidence_shape(j["spec"]) for j in filter(None, (cited_job({}, jid) for _, jid in cited))}
    ids = {jid for _, jid in cited}
    named = [
        x for x in stale if x in ids or ((j := cited_job({}, x)) is not None and evidence_shape(j["spec"]) in shapes)
    ]
    return named or stale


def live_task_job(c: Campaign, pid: str, spec: Json) -> bool:
    """Whether SPEC is a job of PID's live task: it answers to the task's line until the task merges."""
    return own_quest(spec, c) == (c.ident, pid) and journal_of(c.quests[pid], pid, spec.get("task", ""))[0] != pid


def rerun_hints(c: Campaign, pid: str, jids: list[str]) -> str:
    """What reruns JIDS at quest PID's head, each as `job rerun` answers it asked by PID (`rerun_hold`):
    PID's own jobs by their command, another quest's or campaign's with --commit PID's branch, then
    each reason's held jobs. A rerun an earlier job answers (reused) is named: it hands that job back."""
    aims: dict[str, list[str]] = {}
    held: dict[str, list[str]] = {}
    for jid in jids:
        job = load_job(jobs_dir() / jid)
        at = aimed_for(c, pid, job["spec"])
        kind, why = rerun_hold(c, job, at)
        if kind == "held":
            held.setdefault(why, []).append(jid)
        else:
            aims.setdefault(f" --commit {at}" if at else "", []).append(jid)
    return "; ".join(
        [f"`campaign job rerun {' '.join(j)}{a}`" for a, j in aims.items()]
        + [f"reruns of {' '.join(j)} held: {w}" for w, j in held.items()]
    )


def verify_hint(c: Campaign, pid: str, check: Json) -> str:
    """What `campaign verify PID` does with CHECK at PID's head (`verify_hold`): held, or its command."""
    p = c.quests[pid]
    kind, why = verify_hold(c, pid, check, rev(c.repo(p), p["branch"]))
    return f"verify held: {why}" if kind == "held" else f"`campaign verify {pid}`"


def review_gaps(c: Campaign, pid: str, target: str, main_head: str) -> list[str]:
    """What the quest's reviews still lack for TARGET's code: a lens its risk requires, an acceptance,
    or one that no longer holds (a criterion, the review, or the code changed since)."""
    p = c.quests[pid]
    repo = c.repo(p)
    base = merge_base(repo, main_head, target)
    gaps: list[str] = []
    need = lens_floor(p["risk"], p["lenses"])
    if need:
        gaps.append(f"{p['risk']} risk needs {' and '.join(need)}: `campaign set {pid} lenses=...`")
    for lens in bound_lenses(c, pid):
        acc = p.get("accepted", {}).get(lens)
        if not acc:
            hunt = hunt_candidates(c, pid, lens)
            rel = review_path(c, pid, lens).relative_to(c.home)
            written = "" if lens in p["lenses"] else f" ({rel} binds, though {lens} is not among its lenses)"
            gaps.append(
                f"{lens} review not accepted{written}: {review_step(verdict(c, pid, lens), pid, lens)}"
                + (f"; hunt candidates (Introduced main): {', '.join(hunt)}: a hunt.md row each" if hunt else "")
            )
        elif acc.get("criteria") != criteria_hash(c, pid):
            gaps.append(f"a criterion changed after {lens} was accepted: re-accept against the current criteria")
        elif "review" not in acc:
            gaps.append(f"the {lens} acceptance names no review content: `campaign accept {pid} {lens}` again")
        elif acc["review"] != review_identity(c, pid, lens):
            gaps.append(
                f"the {lens} review changed after it was accepted (verdict now {verdict(c, pid, lens)}): "
                f"`campaign accept {pid} {lens}` again"
            )
        elif lens != "design":  # design approves the approach before the code exists
            moved_since = drift(
                repo,
                main_head,
                target,
                acc["blobs"],
                since=acc["commit"],
                diffs=acc.get("diffs"),
                tested=c.state.get("tested_docs", []),
            )
            upstream = [x for x in changed(repo, acc.get("base", base), base) if not is_meta(x)]
            if moved_since:
                gaps.append(f"{lens} was accepted at {acc['commit'][:12]}; changed since: {', '.join(moved_since[:8])}")
            elif upstream and p["risk"] in ("high", "critical") and acc["commit"] not in ci_carried(c, p, target):
                # a clean merge from main keeps the review, as it keeps CI: main's CI runs after landing
                gaps.append(
                    f"{lens}: main changed {plural(len(upstream), 'code file')} under this {p['risk']}-risk quest "
                    f"since its review (`git diff {acc.get('base', base)[:12]} {base[:12]}`); read them, then re-accept"
                )
    return gaps


@contextlib.contextmanager
def repo_lock(c: Campaign, repo: Path) -> Generator[None, None, None]:
    """The lock of a repository other than the home: one campaign writes to it at a time."""
    if c.in_home(repo):
        yield
        return
    with locked(repo, wait=float(os.environ.get("CAMPAIGN_LOCK_WAIT", "120"))):
        yield


def merged_journals(c: Campaign, pid: str) -> dict[str, str]:
    """The journals of the quest's merged tasks, on its branch (in the home, where its journal is)."""
    p = c.quests[pid]
    names = [f"{pid}--{t}" for t, x in sorted(p.get("tasks", {}).items()) if x.get("merged")]
    return {x: file_at(c.home, p["branch"], f"{c.meta}/journal/{x}.md") for x in names}


def live_task(t: Json) -> bool:
    """Whether a task still holds its files: started, and neither merged nor dropped."""
    return bool(t.get("worktree")) and not t.get("merged") and t.get("status") != "dropped"


def task_jobs(c: Campaign, pid: str, task: str, jobs: list[Json]) -> list[Json]:
    """A task's own jobs (`job submit --quest ID --task T`), oldest first: by submit time, since ids
    of one second sort by their random suffix."""
    own = [j for j in quest_jobs(jobs, c.ident, pid) if j["spec"].get("task") == task]
    return sorted(own, key=lambda j: float(j["spec"].get("submitted", 0)))


def task_gaps(c: Campaign, pid: str, task: str, jobs: list[Json]) -> list[str]:
    """What keeps a task from merging into its quest's branch: its own tests (none and light jobs),
    the newest run of each passed at the task's head (across docs-only commits and merges from main);
    no review, no gate. Its strict and exclusive runs are measurements the quest's landing checks."""
    p = c.quests[pid]
    t, repo = p["tasks"][task], c.repo(p)
    if not has_ref(repo, t["branch"]):
        return [f"its branch {t['branch']} is missing"]
    head = rev(repo, t["branch"])
    own = task_jobs(c, pid, task, jobs)
    if not own:
        return [f"no jobs of its own: run its tests as `campaign job submit --quest {pid} --task {task} -- CMD`"]

    def counts(j: Json) -> bool:
        """A test, not withdrawn, nor run at other code on purpose (a mutant or revert commit), nor one
        that must fail without the fix (`--fails-without`: the landing's evidence, never the head's)."""
        commit = str(j["spec"].get("commit", ""))
        test = j["spec"].get("level", "light") in ("none", "light") and not j["spec"].get("fails_without")
        return test and j["state"].get("state") != "cancelled" and (not commit or ancestor(repo, commit, head))

    def probe(j: Json) -> bool:
        """A probe that must fail (`--task T --fails-without`, no `--for`): its command tests no head."""
        return bool(j["spec"].get("fails_without")) and not j.get("tags") and j["state"].get("state") != "cancelled"

    newest: dict[str, Json] = {}
    for j in own:  # a later mutant run hides nothing; a later probe withdraws its command's runs
        if counts(j):
            newest[evidence_shape(j["spec"])] = j
        elif probe(j):
            newest.pop(evidence_shape(j["spec"]), None)
    if not newest:
        return [
            f"no jobs of its own at its head: run its tests as `campaign job submit --quest {pid} --task {task} -- CMD`"
        ]
    gaps: list[str] = []
    for j in newest.values():
        twin = None
        with contextlib.suppress(CampaignError, KeyError):
            twin = job_at(j["spec"], head, merged=True, files=p["files"])
        state = twin["state"].get("state") if twin else None
        rerun = twin or j  # the job the hint reruns, as its rerun answers (`rerun_hold`)
        kind, hold = rerun_hold(c, rerun, None)
        hold = hold if kind == "held" else ""
        if twin is None:
            gaps.append(
                f"{j['id']} ran other code than {head[:12]}: "
                + (f"rerun held: {hold}" if hold else f"`campaign job rerun {j['id']}`")
            )
        elif state != "done":
            out = (
                f"rerun held: {hold}"
                if hold
                else f"`campaign job rerun {twin['id']}`, or, if it must fail, submit it again with --fails-without"
            )
            gap = f"{twin['id']} {state} at {head[:12]}: {twin['spec'].get('what', '')}"
            gaps.append(gap + (f" ({out})" if state in FAILED else ""))
    return gaps


def task_states(c: Campaign, pid: str, jobs: list[Json]) -> dict[str, str]:
    """Each task's state as status and brief show it: merged, dropped, or its journal's State and
    what its merge waits for."""
    p = c.quests[pid]
    out: dict[str, str] = {}
    for task, t in sorted(p.get("tasks", {}).items()):
        if t.get("merged"):
            out[task] = f"merged at {t['merged'][:12]}"
        elif t.get("status") == "dropped":
            out[task] = f"dropped: {t.get('reason', '')}"
        else:
            gaps = task_gaps(c, pid, task, jobs)
            merge = "; ".join(gaps) if gaps else f"ready to merge: `campaign task merge {pid} {task}`"
            out[task] = f"{journal_state(c, f'{pid}--{task}', t['branch'])}; {merge}"
    return out
