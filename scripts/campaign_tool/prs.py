"""One GitHub pull request per quest, a view of the campaign's records: `sync_prs` opens a draft when a
quest in a repository with a GitHub remote reaches review and rewrites its title and body whenever
they change; `land` merges it with a merge commit (`merge_pr`). state.json's `prs` maps each quest to
its PR (`{"number", "url", "repo"}`); the records stay the source of truth, and nobody edits the PR."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from .campaign import Campaign, find_campaign, writing
from .ci import check_evidence
from .core import CampaignError, Json, atomic_write, die, git, git_ok, jobs_dir, section
from .evidence import JOB_ID, criteria, criteria_evidence
from .jobs import attempt_dir, load_job
from .journals import journal_text
from .repo import ancestor, changed, frozen, has_ref, is_meta, main_branch, main_checkout, merge_base, rev, toplevel
from .reviews import landing_gap_kinds, review_path
from .state import branches

GITHUB_URL = re.compile(r"github\.com[:/]+([\w.-]+)/([\w.-]+?)(?:\.git)?/*$")
GH_TIMEOUT = 120  # seconds: a gh call that hangs (GitHub down) fails instead of stalling the command
BODY_LIMIT = 65000  # characters: GitHub refuses a longer PR body (65536)
RISK = {"low": "🟢 low", "normal": "🟡 normal", "high": "🟠 high", "critical": "🔴 critical"}
VERDICT = {"APPROVE": "✅", "CHANGES": "🔁", "REJECT": "❌"}
RESULT_DOC = re.compile(r"(perf|bench|measure|result|finding|experiment|replay|analysis)", re.I)
RESULT_HEAD = re.compile(r"^#{2,3} .*(result|magnitude|finding|conclusion|numbers|verdict)", re.I)
TALLY = re.compile(r"(Ran \d+ tests?.*|\d+ (tests? )?passed.*|\d+ failed.*|^OK\b.*|^FAILED.*|\d+% tests passed.*)")
BLOCK = re.compile(r"^(#|\||```|>|<|[-*+] |\d+[.)] |    )")
_tokens: dict[str, dict[str, str]] = {}


def github_slug(repo: Path) -> str:
    """OWNER/NAME of the repository's GitHub origin (its configured URL, before any rewrite), else ""."""
    url = git(repo, "config", "--get", "remote.origin.url", check=False)
    m = GITHUB_URL.search(url.strip())
    return f"{m[1]}/{m[2]}" if m else ""


def gh_env(slug: str) -> dict[str, str]:
    """The environment of a gh or git call for SLUG: as the repository's owner when gh holds that
    account and no GH_TOKEN is set, so a public repository is written as its own identity."""
    owner = slug.partition("/")[0]
    if owner not in _tokens:
        env = dict(os.environ)
        if not env.get("GH_TOKEN"):
            p = subprocess.run(
                ["gh", "auth", "token", "--user", owner], capture_output=True, text=True, timeout=GH_TIMEOUT
            )
            if p.returncode == 0 and p.stdout.strip():
                env["GH_TOKEN"] = p.stdout.strip()
        _tokens[owner] = env
    return _tokens[owner]


def gh(slug: str, *args: str, body: str | None = None) -> subprocess.CompletedProcess[str]:
    """`gh ARGS --repo SLUG`, BODY on its standard input."""
    try:
        return subprocess.run(
            ["gh", *args, "--repo", slug],
            input=body,
            capture_output=True,
            text=True,
            timeout=GH_TIMEOUT,
            env=gh_env(slug),
        )
    except (OSError, subprocess.SubprocessError) as e:
        return subprocess.CompletedProcess(["gh", *args], 1, "", str(e))


def said(p: subprocess.CompletedProcess[str]) -> str:
    return (p.stderr or p.stdout).strip() or f"exit {p.returncode}"


def answer(text: str, default: Any) -> Any:
    """gh's JSON answer, DEFAULT when it is not JSON."""
    try:
        return json.loads(text)
    except ValueError:
        return default


def pr_view(slug: str, number: int, fields: str) -> tuple[Json | None, str]:
    """`gh pr view NUMBER --json FIELDS` and what gh said; None when gh fails or answers anything but
    an object, as when gh is unavailable."""
    seen = gh(slug, "pr", "view", str(number), "--json", fields)
    found = answer(seen.stdout, None) if seen.returncode == 0 else None
    return (found if isinstance(found, dict) else None), said(seen)


def pr_state(pr: Json) -> str:
    """The PR's state on GitHub (OPEN, CLOSED, MERGED), "" when gh cannot say."""
    return str((pr_view(pr["repo"], pr["number"], "state")[0] or {}).get("state", ""))


def pr_of(c: Campaign, pid: str) -> Json:
    """The quest's PR as state.json records it, {} when it has none."""
    found: Json = c.state.get("pull_requests", {}).get(pid, {})
    return found


def prs_on(c: Campaign) -> bool:
    """Whether the campaign keeps a PR per quest (`config prs=github`); off, no command asks gh."""
    return c.state.get("prs") == "github"


def cache_path(slug: str, number: int) -> Path:
    """Where the host keeps the body last written to a PR, so an unchanged body is never sent again."""
    return jobs_dir() / "prs" / f"{slug.replace('/', '_')}-{number}.md"


# -- the body


def unwrap(text: str) -> str:
    """Joins hard-wrapped lines, as GitHub shows each newline of a PR body as a line break; headings,
    tables, lists, code blocks, quotes and HTML lines stay as they are."""
    out: list[str] = []
    fence = False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fence = not fence
            out.append(line)
            continue
        prev = out[-1] if out else ""
        joinable = (
            not fence
            and line.strip()
            and prev.strip()
            and not BLOCK.match(line.lstrip())
            and not BLOCK.match(line)
            and not re.match(r"^(#|\||```|<)", prev.lstrip())
            and not (prev.lstrip().startswith(">") and not line.startswith(">"))
        )
        if joinable:
            out[-1] = prev.rstrip() + " " + line.strip()
        else:
            out.append(line)
    return "\n".join(out)


def tally(log: Path | None) -> str:
    """The last line of a job's log that counts tests (`Ran 284 tests ... OK`), else ""."""
    if log is None or not log.exists():
        return ""
    lines = [x.strip() for x in log.read_text(errors="replace").splitlines()]
    found = [x for x in lines if TALLY.search(x)]
    if len(found) > 1 and found[-2].startswith("Ran ") and re.match(r"(OK|FAILED)\b", found[-1]):
        return f"{found[-2]} {found[-1]}"[:120]  # unittest's count, then its verdict
    return found[-1][:120] if found else ""


def job_line(jid: str) -> str:
    """What a job ran and how it ended, in words: `unit check at abc (light, 42 s): passed: Ran 9 tests OK`."""
    d = jobs_dir() / jid
    if not (d / "spec.json").exists():
        return "a job no longer on this host"
    j = load_job(d)
    spec, st = j["spec"], j["state"]
    what = " ".join(str(spec.get("what") or spec.get("cmd", "")).split())[:110]
    took = f", {round(float(st['ended']) - float(st['began']))} s" if st.get("ended") and st.get("began") else ""
    state = st.get("state", "queued")
    if spec.get("fails_without"):
        mark = {"done": "🧬 caught (fails without the fix)", "failed": "⚠️ not caught"}.get(state, state)
    else:
        mark = {"done": "✅ passed", "failed": "❌ failed", "timeout": "⏱️ timed out"}.get(state, f"⏳ {state}")
    count = tally(attempt_dir(j) / "log") if state in ("done", "failed") else ""
    return f"{what} ({spec.get('level', 'light')}{took}): {mark}" + (f": {count}" if count else "")


def results(repo: Path, base: str, head: str, slug: str, journal: str) -> list[str]:
    """📊 Results: the result, magnitude and findings sections of each result document the change adds
    or changes (its tables when it has no such heading), then the journal's Result."""
    out: list[str] = []
    names = git(repo, "diff", "--name-only", "--diff-filter=AM", f"{base}...{head}", "--", "*.md").splitlines()
    for name in [x for x in names if RESULT_DOC.search(x) and not x.startswith(".campaign/")][:6]:
        text = git(repo, "show", f"{head}:{name}", check=False)
        parts: list[str] = []
        keep = False
        for line in text.splitlines():
            if line.startswith(("## ", "### ")):
                keep = bool(RESULT_HEAD.match(line))
            if keep:
                parts.append(line)
        body = "\n".join(parts).strip() or "\n".join(x for x in text.splitlines() if x.startswith("|"))
        if not body:
            continue
        body = re.sub(r"^#{1,3} ", "#### ", body, flags=re.M)  # nested under the body's own headings
        out += [f"**[{name}](https://github.com/{slug}/blob/{head}/{name})**", "", body[:6000], ""]
    result = section(journal, "Result").strip()
    result = "\n".join(x for x in result.splitlines() if not re.fullmatch(r"\s*<[^>]*>\s*", x)).strip()
    if result:
        out += ["**From the quest's journal**", "", result[:4000], ""]
    return out


def reviews(c: Campaign, pid: str) -> list[str]:
    """🔍 Reviews: each lens's accepted verdict, a review file awaiting acceptance, or none yet."""
    p = c.quests[pid]
    out: list[str] = []
    accepted = p.get("accepted", {})
    for lens in dict.fromkeys([*p.get("lenses", []), *accepted]):
        a = accepted.get(lens)
        if a:
            v = str(a.get("verdict", ""))
            fixed = f", {len(a['findings'])} findings confirmed fixed" if a.get("findings") else ""
            out.append(f"- {VERDICT.get(v, '📝')} **{lens}**: {v} accepted at `{str(a.get('commit', ''))[:12]}`{fixed}")
            continue
        path = review_path(c, pid, lens)
        text = path.read_text(errors="replace") if path.exists() else ""
        m = re.search(r"^Verdict:\s*(\w+)", text, re.M)
        if m:
            out.append(f"- {VERDICT.get(m[1].upper(), '📝')} **{lens}**: {m[1].upper()}, not accepted yet")
        else:
            out.append(f"- ⏳ **{lens}**: not reviewed yet")
    return out or ["- 📭 no review lens"]


def evidence(c: Campaign, pid: str, head: str, journals: dict[str, str]) -> list[str]:
    """🧪 Evidence: each criterion in words, met or not, with each job that proves it as what it ran
    and how it ended; then the gate checks, then what still keeps the quest from landing."""
    p = c.quests[pid]
    wanted = criteria(c, pid)
    rows = criteria_evidence(c, pid, [head], journals)
    out: list[str] = []
    for cid, found in rows.items():
        met = any(r["met"] for r in found)
        out.append(f"- {'✅' if met else '⏳'} **{cid}** {' '.join(wanted[cid]['whole'].split())[:300]}")
        ids: list[str] = []
        words: list[str] = []
        for r in found:
            text = r["evidence"] if r["met"] else "; ".join(r["why"])
            ids += JOB_ID.findall(text) + list(r.get("failed", []))
            words.append(text)
        out += [f"  - {job_line(jid)} ({jid})" for jid in dict.fromkeys(ids)]  # `numbered` lists the ids
        plain = [w for w in (bare(x) for x in words) if len(re.findall(r"[A-Za-z]{3,}", w)) >= 3]
        out += [f"  - {w[:400]}" for w in dict.fromkeys(plain)]
    if not rows:
        out.append("- 📭 the quest file lists no criteria")
    missing, ran = check_evidence(c, p, head)
    checks = [f"- {job_line(x['job'])} ({x['job']})" if x.get("job") else f"- ✅ {x['check']}: CI green" for x in ran]
    checks += [f"- ⏳ {x}" for x in missing]
    with frozen():
        gaps = [g.text for g in landing_gap_kinds(c, pid, head, final=True, ci=True)]
    return [
        *out,
        "",
        "### Checks",
        "",
        *(checks or ["- 📭 the quest has no gate checks"]),
        "",
        "### 🚦 Landing",
        "",
        *([f"- ⏳ {x}" for x in gaps] or ["- ✅ nothing left: `campaign land` lands it"]),
    ]


def bare(text: str) -> str:
    """TEXT without its job ids and the labels they leave empty: the words a row adds to its jobs' lines."""
    text = JOB_ID.sub("", text)
    text = re.sub(r"\((the |a )?[\w -]{0,30}(check|job|run)\)", "", text)
    text = re.sub(r"\(\s*[,;\s]*\)", "", text)
    text = re.sub(r"(\s*[,;]\s*){2,}", "; ", text)
    return re.sub(r"\s{2,}", " ", text).strip(" ,;:")


def numbered(body: str) -> str:
    """BODY with each job id it still shows replaced by its number in the collapsed list at the end,
    the only place a reader sees ids."""
    ids = list(dict.fromkeys(JOB_ID.findall(body)))
    if not ids:
        return body
    body = JOB_ID.sub(lambda m: f"job {ids.index(m[0]) + 1}", body)
    listed = "\n".join(f"{n}. `{jid}` {job_line(jid)}" for n, jid in enumerate(ids, 1))
    return f"{body}\n\n<details><summary>Job ids</summary>\n\n{listed}\n</details>"


def pr_body(c: Campaign, pid: str, head: str, base: str, header: str = "") -> str:
    """The PR's description, from the records alone, in the reader's order: summary, 📊 Results, what
    changed, 🔍 Reviews, then 🧪 Evidence; job ids only in the collapsed list at the end."""
    p = c.quests[pid]
    repo = c.repo(p)
    slug = github_slug(repo)
    brief = c.quest_file(pid)
    journals = {name: journal_text(c, name, branch, committed=True) for name, branch, _, _ in branches(c, pid)}
    stat = git(repo, "diff", "--shortstat", f"{base}...{head}").strip()
    top = git(repo, "diff", "--stat=100", f"{base}...{head}", "--", ".", ":(exclude).campaign").splitlines()[:-1][:12]
    found = results(repo, base, head, slug, journals.get(pid, ""))
    risk = RISK.get(p["risk"], p["risk"])
    header = header or f"🔍 {p['status']} · risk {risk} · `{p.get('branch', '')}` at `{head[:12]}`"
    out = [
        header,
        "",
        "## Summary",
        "",
        section(brief, "Outcome").strip()[:6000] or p["title"],
        "",
        *(["## 📊 Results", "", *found] if found else []),
        "## 🧩 What changed",
        "",
        stat or "no change yet",
        "",
        *(["```", *top, "```", ""] if top else []),
        "## 🔍 Reviews",
        "",
        *reviews(c, pid),
        "",
        "## 🧪 Evidence",
        "",
        *evidence(c, pid, head, journals),
    ]
    body = numbered(unwrap("\n".join(out)))
    body += "\n\n<sub>Written by `campaign` from the quest's records on every change; edits here are overwritten.</sub>"
    return body if len(body) <= BODY_LIMIT else body[: BODY_LIMIT - 60] + "\n\n… (cut at GitHub's body limit)"


def quest_body(c: Campaign, pid: str) -> str:
    """The body of a quest in flight, at its branch's head against main."""
    p = c.quests[pid]
    repo = c.repo(p)
    head = rev(repo, p["branch"])
    return pr_body(c, pid, head, merge_base(repo, rev(repo, main_branch(repo)), head))


# -- opening and updating


def title_of(c: Campaign, pid: str) -> str:
    return f"{pid}: {c.quests[pid]['title']}"


def write_body(c: Campaign, pid: str, slug: str, number: int, body: str) -> bool:
    """Sends the title and BODY to PR NUMBER unless they are what it last received; whether it sent them."""
    cached = cache_path(slug, number)
    text = f"{title_of(c, pid)}\n{body}"
    if cached.exists() and cached.read_text() == text:
        return False
    done = gh(slug, "pr", "edit", str(number), "--title", title_of(c, pid), "--body-file", "-", body=body)
    if done.returncode != 0:
        die(f"gh pr edit {number} for {pid}: {said(done)}")
    atomic_write(cached, text)
    return True


def push_branch(repo: Path, slug: str, branch: str, commit: str) -> None:
    """Puts COMMIT on origin's BRANCH (never forced): the head a PR shows and a merge takes."""
    pushed = subprocess.run(
        ["git", "-C", str(repo), "push", "-q", "origin", f"{commit}:refs/heads/{branch}"],
        capture_output=True,
        text=True,
        env=gh_env(slug),
    )
    if pushed.returncode != 0:
        die(f"the push of {branch} at {commit[:12]} to origin failed: {said(pushed)}")


def open_pr(c: Campaign, pid: str) -> str:
    """Opens the quest's PR as a draft, or adopts the one its branch already has (the newest open one,
    else the newest closed one, reopened; never a fork's), and records it in C's state, which the
    caller saves: never a second PR for one quest. What it did, as a line."""
    p = c.quests[pid]
    repo = c.repo(p)
    slug = github_slug(repo)
    head = rev(repo, p["branch"])
    push_branch(repo, slug, p["branch"], head)
    listed = gh(
        slug, "pr", "list", "--head", p["branch"], "--state", "all", "--json", "number,url,state,isCrossRepository"
    )
    found = answer(listed.stdout, None)
    if listed.returncode != 0 or not isinstance(found, list):
        die(f"gh pr list for {pid}: {said(listed)}")
    ours = [
        x
        for x in found
        if isinstance(x, dict)
        and isinstance(x.get("number"), int)
        and x.get("url")
        and x.get("isCrossRepository") is False
        and x.get("state") in ("OPEN", "CLOSED")
    ]
    body = quest_body(c, pid)
    if ours:
        pick = max(ours, key=lambda x: (x["state"] == "OPEN", x["number"]))
        number, url = pick["number"], str(pick["url"])
        did = f"PR #{number} adopted"
        if pick["state"] == "CLOSED":
            if (opened := gh(slug, "pr", "reopen", str(number))).returncode:
                die(f"PR #{number} of {pid} is closed and did not reopen: {said(opened)}")
            did = f"closed PR #{number} reopened and adopted"
    else:
        made = gh(
            slug,
            "pr",
            "create",
            "--draft",
            "--base",
            main_branch(repo),
            "--head",
            p["branch"],
            "--title",
            title_of(c, pid),
            "--body-file",
            "-",
            body=body,
        )
        m = re.search(r"https://\S+/pull/(\d+)", made.stdout)
        if made.returncode != 0 or not m:
            die(f"gh pr create for {pid}: {said(made)}")
        number, url = int(m[1]), m[0]
        did = f"draft PR #{number} opened"
        atomic_write(cache_path(slug, number), f"{title_of(c, pid)}\n{body}")
    c.state.setdefault("pull_requests", {})[pid] = {"number": number, "url": url, "repo": slug}
    write_body(c, pid, slug, number, body)  # an adopted PR gets this body; a new one has it
    return did


def wants_pr(c: Campaign, pid: str) -> str:
    """The GitHub repository whose PR the quest has or opens now, else "": a quest in flight on a branch,
    in a repository with a GitHub origin, that reached review or has its PR already."""
    p = c.quests[pid]
    if not prs_on(c) or p["status"] not in ("active", "review") or not p.get("branch"):
        return ""
    if p["status"] != "review" and not pr_of(c, pid):
        return ""
    repo = c.repo(p)
    if not has_ref(repo, p["branch"]):
        return ""
    return github_slug(repo)


def sync_prs(cwd: Path, only: list[str] | None = None) -> list[str]:
    """Opens the PR of each quest (of ONLY) that reached review without one and rewrites each PR whose
    body changed; what it did, one line each. Opening records the PR, so it runs only where state is
    written (the home's main checkout)."""
    c = find_campaign(cwd)
    if not prs_on(c) or not shutil.which("gh"):
        return []
    done: list[str] = []
    opening: list[str] = []
    for pid in [x for x in c.quests if only is None or x in only]:
        slug = wants_pr(c, pid)
        if not slug:
            continue
        pr = pr_of(c, pid)
        if not pr:
            opening.append(pid)
        elif write_body(c, pid, slug, pr["number"], quest_body(c, pid)):
            done.append(f"{pid}: PR #{pr['number']} updated")
    home = git_ok(cwd, "rev-parse", "--git-dir") and toplevel(cwd).resolve() in c.lead_places()
    if opening and home:  # opening records the PR: the writer's checkout does it
        with writing() as w:
            for pid in opening:
                if wants_pr(w, pid) and not pr_of(w, pid):
                    done.append(f"{pid}: {open_pr(w, pid)}")
            w.save("campaign: open PRs for " + ", ".join(opening))
    return done


def sync_after(cwd: Path, only: list[str] | None = None) -> None:
    """`sync_prs` after a command that changed the records: a PR is a view, so any failure only warns
    and the command keeps its own exit code."""
    try:
        for line in sync_prs(cwd, only):
            print(line)
    except Exception as e:  # the command already succeeded; its PR is only a view
        print(f"campaign: warning: the quests' PRs were not updated: {e!r}", file=sys.stderr)


def cmd_pr(a: argparse.Namespace) -> int:
    """`campaign pr [ID] [--show]`: opens and updates the quests' PRs now, or prints ID's body."""
    if a.show:
        if not a.id:
            die("--show prints one quest's body: name the quest")
        c = find_campaign(Path.cwd())
        p = c.quest(a.id)
        if not p.get("branch") or not has_ref(c.repo(p), p["branch"]):
            die(f"{a.id} has no branch: its PR shows its branch")
        print(quest_body(c, a.id))
        return 0
    if not prs_on(find_campaign(Path.cwd())):
        die("this campaign keeps no PRs: `campaign config prs=github` turns them on")
    lines = sync_prs(Path.cwd(), [a.id] if a.id else None)
    print("\n".join(lines) or "every PR is current")
    return 0


# -- landing


def pr_landing(c: Campaign, pid: str) -> bool:
    """Whether a whole landing of the quest goes through its PR: the campaign keeps PRs, its repository
    has a GitHub origin and gh is here (without gh it lands locally, with a warning)."""
    if not prs_on(c) or not github_slug(c.repo(c.quests[pid])):
        return False
    if not shutil.which("gh"):
        print(f"campaign: warning: no gh on this host: {pid} lands without its PR", file=sys.stderr)
        return False
    return True


def landing_pr(c: Campaign, pid: str) -> Json:
    """The PR a whole landing merges, opened and recorded now if the quest has none."""
    if not pr_of(c, pid):
        print(f"{pid}: {open_pr(c, pid)}")
        c.save(f"campaign: open PR #{pr_of(c, pid)['number']} for {pid}")  # kept even when the landing stops
    return pr_of(c, pid)


def fetch_main(checkout: Path, slug: str) -> str:
    """origin's main, fetched into the checkout's origin/main; "" when the fetch fails."""
    main = main_branch(checkout)
    fetched = subprocess.run(
        ["git", "-C", str(checkout), "fetch", "-q", "origin", f"+refs/heads/{main}:refs/remotes/origin/{main}"],
        capture_output=True,
        text=True,
        env=gh_env(slug),
    )
    return rev(checkout, f"refs/remotes/origin/{main}") if fetched.returncode == 0 else ""


def merge_of(checkout: Path, tip: str, target: str) -> str:
    """The merge on TIP's first-parent line whose second parent is TARGET, else ""."""
    if not ancestor(checkout, target, tip):
        return ""
    for line in git(checkout, "log", "--first-parent", "--merges", "--format=%H %P", f"{target}..{tip}").splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[2] == target:
            return parts[0]
    return ""


def merged_pr(c: Campaign, pid: str, target: str) -> str:
    """The merge of the quest's PR when GitHub says it is merged and origin's main holds TARGET through
    it (fetched into the main checkout's origin/main), else ""."""
    pr = pr_of(c, pid)
    if not pr or pr_state(pr) != "MERGED":
        return ""
    checkout = main_checkout(c.repo(c.quests[pid]))
    tip = fetch_main(checkout, pr["repo"])
    return merge_of(checkout, tip, target) if tip else ""


def merge_origin(where: Path) -> None:
    """Merges WHERE's fetched origin/main into its main, a fast-forward when it can; dies with the merge
    aborted when git cannot."""
    main = main_branch(where)
    merged = subprocess.run(
        [
            "git",
            "-C",
            str(where),
            "merge",
            "-q",
            "--no-edit",
            "-m",
            f"campaign: merge origin's {main}",
            f"refs/remotes/origin/{main}",
        ],
        capture_output=True,
        text=True,
    )
    if merged.returncode != 0:
        git(where, "merge", "--abort", check=False)
        die(f"merging origin's {main} into {where} failed: {merged.stderr.strip()}; nothing landed")


def follow_merged_pr(c: Campaign, pid: str, target: str) -> str:
    """The one path from a merged PR to main: when `merged_pr` finds the merge, brings it into the main
    checkout's main and returns it; "" otherwise. A main that holds it already is followed; one that
    lacks it takes origin's main (`merge_origin`) when its own commits change only campaign files.
    `land` (on a rerun, or right after GitHub merged) and the interrupted-landing recovery call it."""
    merge = merged_pr(c, pid, target)
    if not merge:
        return ""
    checkout = main_checkout(c.repo(c.quests[pid]))
    main = main_branch(checkout)
    head = rev(checkout, main)
    if ancestor(checkout, merge, head):
        return merge
    tip = rev(checkout, f"refs/remotes/origin/{main}")
    if git(checkout, "symbolic-ref", "--quiet", "--short", "HEAD", check=False) != main:
        return ""
    if not all(map(is_meta, changed(checkout, merge_base(checkout, head, tip), head))):
        return ""  # main has code origin lacks: a person merges it
    try:
        merge_origin(checkout)
    except CampaignError:
        return ""
    return merge


def merge_pr(c: Campaign, pid: str, pr: Json, target: str, message: str) -> str:
    """Lands TARGET by merging the quest's PR on GitHub with a merge commit that takes exactly TARGET onto
    the main it pushed and checked, then brings it into the main checkout (`follow_merged_pr`); the merge
    commit. A failed push or merge, or origin's main moving after the push, refuses with nothing landed
    and main where it was."""
    p = c.quests[pid]
    repo = c.repo(p)
    checkout = main_checkout(repo)
    slug, number = pr["repo"], pr["number"]
    main = main_branch(checkout)
    seen, why = pr_view(slug, number, "state,isDraft")
    if seen is None:
        die(f"gh pr view {number}: {why}; nothing landed")
    if seen.get("state") == "MERGED":
        die(
            f"PR #{number} of {pid} was merged on GitHub, but origin's {main} does not hold {target[:12]}; nothing landed"
        )
    if seen.get("state") == "CLOSED" and (opened := gh(slug, "pr", "reopen", str(number))).returncode != 0:
        die(f"PR #{number} is closed and did not reopen: {said(opened)}; nothing landed")
    try:
        push_branch(repo, slug, p["branch"], target)
    except CampaignError as e:
        die(f"{e}; nothing landed")
    base = rev(checkout, "HEAD")
    pushed = subprocess.run(
        ["git", "-C", str(checkout), "push", "-q", "origin", main], capture_output=True, text=True, env=gh_env(slug)
    )
    if pushed.returncode != 0:
        die(f"the push of {main} to origin failed, so PR #{number} was not merged: {said(pushed)}; nothing landed")
    if seen.get("isDraft") and (ready := gh(slug, "pr", "ready", str(number))).returncode:
        die(f"PR #{number} stays a draft: {said(ready)}; nothing landed")
    if (now := fetch_main(checkout, slug)) != base:  # GitHub would merge onto a main the gate never checked
        die(
            f"origin's {main} moved to {now[:12] or '(unreadable)'} after the push of {base[:12]}, so PR "
            f"#{number} was not merged; nothing landed: `campaign land {pid} --push` again"
        )
    merged = gh(
        slug, "pr", "merge", str(number), "--merge", "--match-head-commit", target, "--subject", message, "--body", ""
    )
    if merged.returncode != 0 and pr_state(pr) != "MERGED":
        die(f"GitHub did not merge PR #{number}: {said(merged)}; nothing landed")
    landed = follow_merged_pr(c, pid, target)
    if not landed:
        die(
            f"PR #{number} merged on GitHub, but {checkout}'s {main} could not follow origin's: `campaign land "
            f"{pid}` again records it once origin is reachable"
        )
    return landed


def landed_body(c: Campaign, pid: str, pr: Json, record: Json) -> None:
    """Rewrites a landed quest's PR header to name its landing; a PR is a view, so a failure only warns."""
    cached = cache_path(pr["repo"], pr["number"])
    with contextlib.suppress(OSError):
        title, _, body = cached.read_text().partition("\n")
        risk = RISK.get(c.quests[pid]["risk"], c.quests[pid]["risk"])
        header = f"🎉 Landed as `{record['commit'][:12]}` (tested `{record['tested'][:12]}`) · risk {risk}"
        body = header + "\n" + body.partition("\n")[2]
        done = gh(pr["repo"], "pr", "edit", str(pr["number"]), "--body-file", "-", body=body)
        if done.returncode != 0:
            print(f"campaign: warning: PR #{pr['number']}'s body still says in flight: {said(done)}", file=sys.stderr)
        else:
            atomic_write(cached, f"{title}\n{body}")
