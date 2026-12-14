"""One GitHub PR per quest: opened as a draft at review, its body written from the records, merged by `land`."""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
from contextlib import redirect_stderr
from pathlib import Path
from typing import Any
from unittest import mock

from harness import CampaignCase, campaign_module

URL = "https://github.com/Kronuz/demo.git"
JOB_ID = re.compile(r"\b\d{6}-\d{6}-[0-9a-f]{6}\b")

# A stand-in for gh: PRs live in gh.json beside it, every call is logged to gh.log, and `pr merge`
# merges the head into the bare origin with a merge commit, as GitHub does. Marker files beside
# gh.json change it: gh-merge-fails refuses the merge, gh-unauth refuses every `pr` call,
# gh-list-garbage answers `pr list` with `[{}]`, gh-ready-moves and gh-ready-main-moves push to the
# PR's branch or origin's main during `pr ready`, and after a merge gh-break-fetch takes origin away
# and gh-kill-land kills the landing.
FAKE_GH = r"""
import json, os, subprocess, sys, tempfile
from pathlib import Path

root = Path(__file__).resolve().parent.parent
store = root / "gh.json"
data = json.loads(store.read_text()) if store.exists() else {"prs": []}
args = sys.argv[1:]
with open(root / "gh.log", "a") as log:
    log.write(json.dumps(args) + "\n")

def flag(name, default=""):
    return args[args.index(name) + 1] if name in args else default

def save():
    store.write_text(json.dumps(data))

def find(n):
    return next(p for p in data["prs"] if p["number"] == int(n))

def git(*a):
    return subprocess.run(["git", *a], capture_output=True, text=True, check=True).stdout.strip()

origin = str(root / "origin.git")

def late_commit(ref, name):
    work = tempfile.mkdtemp(dir=root)
    git("clone", "-q", "-b", ref, origin, work)
    Path(work, name).write_text("unreviewed\n")
    git("-C", work, "add", name)
    git("-C", work, "-c", "user.name=x", "-c", "user.email=x@x", "commit", "-qm", "late push " + name)
    git("-C", work, "push", "-q", "origin", "HEAD:" + ref)

if args[:2] == ["auth", "token"]:
    sys.exit(1)
if (root / "gh-unauth").exists() and args[:1] == ["pr"]:
    sys.exit("To get started with GitHub CLI, please run:  gh auth login")
if (root / "gh-list-garbage").exists() and args[:2] == ["pr", "list"]:
    print(json.dumps([{}]))
elif args[:2] == ["pr", "list"]:
    print(json.dumps([{"number": p["number"], "url": p["url"], "state": p["state"]} for p in data["prs"]
                      if p["head"] == flag("--head") and flag("--state", "open") in ("all", p["state"].lower())]))
elif args[:2] == ["pr", "create"]:
    assert "--draft" in args, "a PR opens as a draft"
    n = len(data["prs"]) + 1
    url = f"https://github.com/Kronuz/demo/pull/{n}"
    data["prs"].append({"number": n, "url": url, "head": flag("--head"), "base": flag("--base"),
                        "title": flag("--title"), "body": sys.stdin.read(), "state": "OPEN", "isDraft": True})
    save()
    print(url)
elif args[:2] == ["pr", "edit"]:
    p = find(args[2])
    p["title"] = flag("--title", p["title"])
    if "--body-file" in args:
        p["body"] = sys.stdin.read()
    save()
elif args[:2] == ["pr", "view"]:
    p = find(args[2])
    print(json.dumps({"state": p["state"], "isDraft": p["isDraft"]}))
elif args[:2] == ["pr", "ready"]:
    find(args[2])["isDraft"] = False
    save()
    if (root / "gh-ready-moves").exists():
        late_commit(find(args[2])["head"], "late.txt")
    if (root / "gh-ready-main-moves").exists():
        late_commit("main", "other.py")
elif args[:2] == ["pr", "reopen"]:
    find(args[2])["state"] = "OPEN"
    save()
elif args[:2] == ["pr", "merge"]:
    p = find(args[2])
    if (root / "gh-merge-fails").exists():
        sys.exit("GraphQL: Pull request is not mergeable (mergePullRequest)")
    assert "--merge" in args and "--squash" not in args and "--rebase" not in args
    if p["isDraft"]:
        sys.exit("GraphQL: Pull request is still a draft (mergePullRequest)")
    head = git("--git-dir", origin, "rev-parse", "refs/heads/" + p["head"])
    if head != flag("--match-head-commit"):
        sys.exit("GraphQL: Head branch was modified (mergePullRequest)")
    work = tempfile.mkdtemp(dir=root)
    git("clone", "-q", origin, work)
    git("-C", work, "merge", "-q", "--no-ff", "-m", flag("--subject"), "origin/" + p["head"])
    git("-C", work, "push", "-q", "origin", "HEAD:" + p["base"])
    p["state"] = "MERGED"
    save()
    if (root / "gh-break-fetch").exists():
        os.rename(origin, origin + ".gone")  # GitHub merged; then the network goes
    if (root / "gh-kill-land").exists():
        import signal
        os.kill(os.getppid(), signal.SIGKILL)  # the landing dies right after GitHub merged
else:
    print("[]")
"""


class QuestPRs(CampaignCase):
    def setUp(self) -> None:
        super().setUp()
        self.origin = self.root / "origin.git"
        self.git(self.root, "clone", "-q", "--bare", str(self.home), str(self.origin))
        self.git(self.home, "remote", "add", "origin", URL)  # a GitHub origin, its pushes reaching the bare one
        self.git(self.home, "config", f"url.{self.origin}.insteadOf", URL)
        self.git(self.home, "fetch", "-q", "origin")
        gh = self.root / "bin" / "gh"
        gh.write_text(f"#!{sys.executable}\n{FAKE_GH}")
        gh.chmod(0o755)
        self.ok(self.home, "config", "prs=github")

    def prs(self) -> list[dict[str, Any]]:
        store = self.root / "gh.json"
        found: list[dict[str, Any]] = json.loads(store.read_text())["prs"] if store.exists() else []
        return found

    def calls(self, *prefix: str) -> list[list[str]]:
        log = self.root / "gh.log"
        lines = log.read_text().splitlines() if log.exists() else []
        return [x for x in map(json.loads, lines) if x[: len(prefix)] == list(prefix)]

    def criteria(self, pid: str, text: str, outcome: str = "") -> None:
        brief = self.home / f".campaign/demo/quests/{pid}.md"
        body = brief.read_text().replace("None in this test.", text)
        if outcome:
            body = re.sub(r"(## Outcome\s*\n).*?(?=\n## )", lambda m: f"{m[1]}\n{outcome}\n", body, flags=re.S)
        brief.write_text(body)
        self.git(self.home, "commit", "-qam", f"{pid} criteria")

    def landable(self, pid: str) -> tuple[Path, str]:
        """A started quest with a change, its checks passed, moved to review: its PR is open."""
        wt = self.started(pid, files="lib/**")
        head = self.commit(wt, {"lib/util.py": "X = 2\n"})
        self.verified(pid)
        self.ok(self.home, "set", pid, "status=review")
        return wt, head

    def origin_main(self) -> str:
        return self.git(self.origin, "rev-parse", "refs/heads/main")

    # A1

    def test_review_opens_one_draft_pr_and_later_moves_rewrite_it(self) -> None:
        wt = self.started("feat", files="lib/**")
        head = self.commit(wt, {"lib/util.py": "X = 2\n"})
        out = self.ok(self.home, "set", "feat", "status=review").out
        self.assertIn("feat: draft PR #1 opened", out)
        (pr,) = self.prs()
        self.assertEqual((pr["head"], pr["base"], pr["isDraft"]), ("quest/demo/feat", "main", True))
        self.assertEqual(pr["title"], "feat: feat")
        self.assertEqual(self.git(self.origin, "rev-parse", "refs/heads/quest/demo/feat"), head)
        self.assertEqual(self.state()["pull_requests"]["feat"], {"number": 1, "url": pr["url"], "repo": "Kronuz/demo"})
        self.assertIn("🔍 review", pr["body"].splitlines()[0])

        edits = len(self.calls("pr", "edit"))
        self.assertIn("every PR is current", self.ok(self.home, "pr").out)  # nothing changed: nothing sent
        self.assertEqual(len(self.calls("pr", "edit")), edits)

        self.ok(self.home, "set", "feat", "status=active")  # a fix round
        self.assertIn("🔍 active", self.prs()[0]["body"].splitlines()[0])
        self.assertEqual(len(self.calls("pr", "edit")), edits + 1)
        self.ok(self.home, "set", "feat", "status=review")
        self.assertIn("🔍 review", self.prs()[0]["body"].splitlines()[0])

        state = self.state()  # the record lost: the branch's open PR is taken, never a second one
        del state["pull_requests"]
        (self.home / ".campaign/demo/state.json").write_text(json.dumps(state))
        self.git(self.home, "commit", "-qam", "lose the PR record")
        self.assertIn("feat: draft PR #1 opened", self.ok(self.home, "pr", "feat").out)
        self.assertEqual(self.state()["pull_requests"]["feat"]["number"], 1)
        self.assertEqual(len(self.prs()), 1)
        self.assertEqual(len(self.calls("pr", "create")), 1)

    def test_an_active_quest_opens_no_pr_and_a_non_github_origin_none_at_all(self) -> None:
        wt = self.started("feat", files="lib/**")
        self.commit(wt, {"lib/util.py": "X = 2\n"})
        self.ok(self.home, "set", "feat", "title=renamed")
        self.ok(self.home, "pr")
        self.assertEqual(self.prs(), [])
        self.git(self.home, "config", "remote.origin.url", str(self.origin))  # not GitHub
        self.ok(self.home, "set", "feat", "status=review")
        self.assertEqual(self.prs(), [])
        self.assertNotIn("pull_requests", self.state())

    # A2

    def test_the_body_shows_results_before_evidence_and_job_ids_only_in_the_list(self) -> None:
        wt = self.started("bench", files="lib/**,docs/**")
        self.criteria("bench", "- A1 the lookup bench passes", outcome="Lookups take a third of the time.")
        self.commit(
            wt,
            {
                "lib/util.py": "X = 2\n",
                "docs/perf/lookup.md": (
                    "# Lookup\n\nWhy we measured.\n\n## Results\n\n| case | before | after |\n|---|---|---|\n"
                    "| get | 10 ms | 4 ms |\n\n## Method\n\nHidden method text.\n"
                ),
            },
        )
        journal = wt / ".campaign/demo/journal/bench.md"
        text = re.sub(
            r"(## Result\s*\n).*?(?=\n## )",
            lambda m: f"{m[1]}\nget is 2.5x faster (10 ms to 4 ms).\n",
            journal.read_text(),
            flags=re.S,
        )
        self.commit(wt, {".campaign/demo/journal/bench.md": text})
        jid = self.submit(wt, "--quest", "bench", "--for", "A1", "--", "echo 'Ran 3 tests in 0.1s'; echo; echo OK")
        self.ok(self.home, "wait", jid)
        self.verified("bench")
        self.ok(self.home, "set", "bench", "status=review")
        body = self.prs()[0]["body"]
        heads = ["## Summary", "## 📊 Results", "## 🧩 What changed", "## 🔍 Reviews", "## 🧪 Evidence"]
        at = [body.index(h) for h in heads]
        self.assertEqual(at, sorted(at), body)
        results = body[at[1] : at[2]]
        self.assertIn("| get | 10 ms | 4 ms |", results)
        self.assertIn("get is 2.5x faster (10 ms to 4 ms).", results)
        self.assertNotIn("Hidden method text.", body)
        self.assertIn("Lookups take a third of the time.", body[at[0] : at[1]])
        evidence = body[at[4] :]
        self.assertIn("✅ **A1** the lookup bench passes", evidence)
        self.assertIn("✅ passed: Ran 3 tests in 0.1s OK", evidence)
        shown, _, listed = body.partition("<details><summary>Job ids</summary>")
        self.assertEqual(JOB_ID.findall(shown), [], "a bare job id outside the collapsed list")
        self.assertIn(f"`{jid}`", listed)

    # A3

    def test_land_merges_the_pr_with_a_merge_commit_naming_it(self) -> None:
        _, head = self.landable("feat")
        before = self.git(self.home, "rev-parse", "main")  # land pushes it, then GitHub merges onto it
        out = self.ok(self.home, "land", "feat").out
        self.assertIn(f"feat: landed {head[:12]} on main", out)
        self.assertIn("PR #1", out)
        merge = self.origin_main()
        self.assertEqual(self.git(self.origin, "log", "-1", "--format=%P", merge).split(), [before, head])
        self.assertEqual(self.git(self.origin, "log", "-1", "--format=%s", merge), "campaign: land feat (#1)")
        self.assertEqual(self.git(self.home, "rev-parse", "main^"), merge)  # then the landing's record
        record = self.quest("feat")["landed"][-1]
        self.assertEqual((record["commit"], record["tested"], record["pr"]), (merge, head, 1))
        self.assertEqual(self.quest("feat")["status"], "landed")
        (pr,) = self.prs()
        self.assertEqual((pr["state"], pr["isDraft"]), ("MERGED", False))
        self.assertTrue(pr["body"].startswith(f"🎉 Landed as `{merge[:12]}`"), pr["body"][:200])
        (call,) = self.calls("pr", "merge")
        self.assertIn("--merge", call)

    def test_land_refuses_without_landed_when_the_merge_fails(self) -> None:
        _, head = self.landable("feat")
        (self.root / "gh-merge-fails").touch()
        before = self.git(self.home, "rev-parse", "main")
        r = self.fails(self.home, "land", "feat", match="GitHub did not merge PR #1")
        self.assertIn("nothing landed", r.text)
        self.assertNotIn("feat: landed", r.text)
        self.assertEqual(self.git(self.home, "rev-parse", "main"), before)
        self.assertNotEqual(self.quest("feat")["status"], "landed")
        self.assertNotIn("landing", self.state())
        self.assertEqual(self.origin_main(), before)  # main's campaign records went out, never the quest
        (self.root / "gh-merge-fails").unlink()  # once GitHub merges, the same command lands it
        self.assertIn(f"feat: landed {head[:12]}", self.ok(self.home, "land", "feat").out)

    def test_land_refuses_without_landed_when_the_push_fails(self) -> None:
        self.landable("feat")
        hook = self.origin / "hooks" / "pre-receive"
        hook.write_text('#!/bin/sh\nwhile read old new ref; do [ "$ref" = refs/heads/main ] && exit 1; done\nexit 0\n')
        hook.chmod(0o755)
        before, origin = self.git(self.home, "rev-parse", "main"), self.origin_main()
        r = self.fails(self.home, "land", "feat", match="the push of main to origin failed, so PR #1 was not merged")
        self.assertNotIn("feat: landed", r.text)
        self.assertEqual(self.calls("pr", "merge"), [])
        self.assertEqual((self.git(self.home, "rev-parse", "main"), self.origin_main()), (before, origin))
        self.assertNotEqual(self.quest("feat")["status"], "landed")

    def test_a_landing_without_review_opens_the_pr_first_and_keeps_it_when_the_merge_fails(self) -> None:
        wt = self.started("feat", files="lib/**")
        head = self.commit(wt, {"lib/util.py": "X = 2\n"})
        self.verified("feat")
        (self.root / "gh-merge-fails").touch()
        self.fails(self.home, "land", "feat", match="nothing landed")
        self.assertEqual(self.state()["pull_requests"]["feat"]["number"], 1)  # committed with the home clean
        self.assertEqual(self.git(self.home, "status", "--porcelain", "--untracked-files=no"), "")
        (self.root / "gh-merge-fails").unlink()
        self.assertIn(f"feat: landed {head[:12]}", self.ok(self.home, "land", "feat").out)
        self.assertEqual(len(self.prs()), 1)

    # Round 2: the review's probes (quest-prs-correctness), as tests

    def contains(self, repo: Path, commit: str, ref: str) -> bool:
        found = subprocess.run(
            ["git", "-C", str(repo), "merge-base", "--is-ancestor", commit, ref], capture_output=True
        )
        return found.returncode == 0

    def landed_as_pr(self, head: str) -> None:
        """The quest landed once, through PR #1: a final record of the reviewed head naming the PR."""
        q = self.quest("feat")
        record = q["landed"][-1]
        self.assertEqual((q["status"], record["final"], record["tested"], record["pr"]), ("landed", True, head, 1))
        self.assertEqual(record["commit"], self.origin_main())
        self.assertEqual(self.git(self.origin, "log", "-1", "--format=%P", record["commit"]).split()[1], head)
        self.assertEqual(len(self.calls("pr", "merge")), 1)
        self.assertNotIn("landing", self.state())

    def test_c1_a_rerun_records_a_merge_whose_fetch_failed(self) -> None:
        _, head = self.landable("feat")
        (self.root / "gh-break-fetch").touch()
        before = self.git(self.home, "rev-parse", "main")
        r = self.fails(self.home, "land", "feat", match="PR #1 merged on GitHub")
        self.assertNotIn("feat: landed", r.text)
        self.assertNotIn("--record", r.text)
        self.assertEqual(self.git(self.home, "rev-parse", "main"), before)
        self.assertNotIn("landing", self.state())
        (self.root / "gh-break-fetch").unlink()
        os.rename(f"{self.origin}.gone", self.origin)
        self.assertIn(f"feat: landed {head[:12]}", self.ok(self.home, "land", "feat").out)
        self.landed_as_pr(head)

    def test_c1_a_rerun_after_a_manual_fetch_records_it_too(self) -> None:
        _, head = self.landable("feat")
        (self.root / "gh-break-fetch").touch()
        self.fails(self.home, "land", "feat")
        (self.root / "gh-break-fetch").unlink()
        os.rename(f"{self.origin}.gone", self.origin)
        self.git(self.home, "fetch", "-q", "origin")
        self.git(self.home, "merge", "-q", "--ff-only", "origin/main")
        self.ok(self.home, "land", "feat")
        self.landed_as_pr(head)

    def test_c1_the_next_writer_completes_a_landing_killed_after_github_merged(self) -> None:
        _, head = self.landable("feat")
        (self.root / "gh-kill-land").touch()
        self.run_cli(self.home, "land", "feat")
        (self.root / "gh-kill-land").unlink()
        self.assertEqual(json.loads((self.home / ".campaign/demo/state.json").read_text())["landing"]["pr"], 1)
        r = self.run_cli(self.home, "land", "feat")  # the plain rerun: its writer recovers the landing first
        self.assertIn("completed the interrupted landing of feat", r.text)
        self.assertNotIn("main never moved", r.text)
        self.landed_as_pr(head)
        self.assertEqual(self.git(self.home, "rev-parse", "main^"), self.origin_main())  # then its record

    def test_c2_a_lost_record_reopens_the_closed_pr_never_a_second(self) -> None:
        self.landable("feat")
        data = json.loads((self.root / "gh.json").read_text())
        data["prs"][0]["state"] = "CLOSED"
        (self.root / "gh.json").write_text(json.dumps(data))
        self.ok(self.home, "pr", "feat")  # the record kept: edits the closed one
        state = self.state()
        del state["pull_requests"]
        (self.home / ".campaign/demo/state.json").write_text(json.dumps(state))
        self.git(self.home, "commit", "-qam", "lose the PR record")
        self.assertIn("feat: draft PR #1 opened", self.ok(self.home, "pr", "feat").out)
        self.assertEqual([(p["number"], p["state"]) for p in self.prs()], [(1, "OPEN")])
        self.assertEqual(self.state()["pull_requests"]["feat"]["number"], 1)

    def test_c3_a_pr_write_failure_never_fails_a_command_that_succeeded(self) -> None:
        (self.root / "gh-list-garbage").touch()
        wt = self.started("feat", files="lib/**")
        self.commit(wt, {"lib/util.py": "X = 2\n"})
        r = self.run_cli(self.home, "set", "feat", "status=review")
        self.assertEqual(r.code, 0, r.text)
        self.assertNotIn("Traceback", r.text)
        self.assertEqual(self.quest("feat")["status"], "review")
        tool = campaign_module()  # any exception the hook meets is a warning, never the command's failure
        err = io.StringIO()
        with mock.patch.object(tool.prs, "sync_prs", side_effect=KeyError("number")), redirect_stderr(err):
            tool.prs.sync_after(self.home, ["feat"])
        self.assertIn("the quests' PRs were not updated: KeyError('number')", err.getvalue())

    def test_c4_origin_main_moving_before_the_merge_lands_nothing(self) -> None:
        _, head = self.landable("feat")
        (self.root / "gh-ready-main-moves").touch()
        before = self.git(self.home, "rev-parse", "main")
        r = self.fails(self.home, "land", "feat", match="was not merged; nothing landed")
        self.assertNotIn("feat: landed", r.text)
        self.assertEqual(self.calls("pr", "merge"), [])
        self.assertFalse(self.contains(self.origin, head, "refs/heads/main"))
        self.assertEqual(self.git(self.home, "rev-parse", "main"), before)
        self.assertNotIn("landing", self.state())

    def test_the_branch_moving_after_review_or_before_the_merge_lands_nothing(self) -> None:
        self.landable("feat")
        work = self.root / "late"
        self.git(self.root, "clone", "-q", "-b", "quest/demo/feat", str(self.origin), str(work))
        late = self.commit(work, {"late.txt": "unreviewed\n"})
        self.git(work, "push", "-q", "origin", "HEAD:quest/demo/feat")
        self.fails(self.home, "land", "feat", match="nothing landed")  # origin's branch is ahead: no forced push
        self.assertFalse(self.contains(self.origin, late, "refs/heads/main"))
        self.git(work, "push", "-q", "--force", "origin", "HEAD^:quest/demo/feat")
        (self.root / "gh-ready-moves").touch()  # pushed between land's push and the merge
        self.fails(self.home, "land", "feat", match="GitHub did not merge PR #1")
        call = self.calls("pr", "merge")[-1]
        self.assertEqual(
            call[call.index("--match-head-commit") + 1], self.git(self.home, "rev-parse", "quest/demo/feat")
        )
        self.assertNotEqual(self.quest("feat")["status"], "landed")

    def test_gh_unauthenticated_warns_at_review_and_lands_nothing(self) -> None:
        (self.root / "gh-unauth").touch()
        wt = self.started("feat", files="lib/**")
        self.commit(wt, {"lib/util.py": "X = 2\n"})
        self.verified("feat")
        self.assertIn("warning", self.ok(self.home, "set", "feat", "status=review").err)
        before = self.git(self.home, "rev-parse", "main")
        r = self.fails(self.home, "land", "feat", match="gh auth login")
        self.assertNotIn("feat: landed", r.text)
        self.assertEqual(self.git(self.home, "rev-parse", "main"), before)
        self.assertEqual(self.git(self.home, "status", "--porcelain", "--untracked-files=no"), "")

    def no_gh(self) -> None:
        """Hides gh on any layout: each PATH directory holding one (often with git, as /usr/bin on Linux)
        becomes a shadow directory linking everything in it but gh."""
        (self.root / "bin" / "gh").unlink()
        dirs: list[str] = []
        for n, d in enumerate(self.env["PATH"].split(":")):
            if not (Path(d) / "gh").exists():
                dirs.append(d)
                continue
            shadow = self.root / f"shadow-{n}"
            shadow.mkdir()
            for entry in Path(d).iterdir():
                if entry.name != "gh":
                    (shadow / entry.name).symlink_to(entry)
            dirs.append(str(shadow))
        self.env["PATH"] = ":".join(dirs)

    def test_no_gh_lands_locally_with_a_warning_and_never_touches_origin(self) -> None:
        self.no_gh()
        wt = self.started("feat", files="lib/**")
        head = self.commit(wt, {"lib/util.py": "X = 2\n"})
        self.verified("feat")
        self.ok(self.home, "set", "feat", "status=review")
        os.rename(self.origin, f"{self.origin}.gone")  # offline: a landing without --push never needs origin
        r = self.ok(self.home, "land", "feat")
        self.assertIn(f"feat: landed {head[:12]}", r.out)
        self.assertIn("no gh on this host", r.err)

    # N1: off unless `config prs=github`

    def flow(self) -> None:
        """start, task merge, verify, set review, active and review again, then land."""
        wt = self.started("feat", files="lib/**,app.py")
        self.ok(self.home, "start", "feat", "--task", "t", "--files", "app.py")
        self.commit(self.wt("feat--t"), {"app.py": "print(2)\n"})
        own = self.submit(self.wt("feat--t"), "--quest", "feat", "--task", "t", "--", "true")
        self.ok(self.home, "wait", own, "--timeout", "60")
        self.ok(self.home, "task", "merge", "feat", "t")
        self.commit(wt, {"lib/util.py": "X = 2\n"})
        self.verified("feat")
        for status in ("review", "active", "review"):
            self.ok(self.home, "set", "feat", f"status={status}")

    def test_prs_off_is_mains_behaviour_with_no_gh_call(self) -> None:
        self.ok(self.home, "config", "prs=")
        self.assertEqual(self.ok(self.home, "config", "prs").out.strip(), "")
        origin = self.origin_main()
        self.flow()
        self.fails(self.home, "pr", match="campaign config prs=github")
        os.rename(self.origin, f"{self.origin}.gone")  # main's land never reads origin without --push
        r = self.ok(self.home, "land", "feat")
        self.assertIn("feat: landed", r.out)
        self.assertNotIn("PR #", r.out)
        self.assertEqual(r.err, "")
        os.rename(f"{self.origin}.gone", self.origin)
        self.assertEqual(self.origin_main(), origin)
        self.assertFalse((self.root / "gh.log").exists())
        self.assertNotIn("pull_requests", self.state())
        self.assertNotIn("pr", self.quest("feat")["landed"][-1])

    def test_a_repository_without_a_github_origin_never_calls_gh(self) -> None:
        self.git(self.home, "config", "remote.origin.url", str(self.origin))
        origin = self.origin_main()
        self.flow()
        self.ok(self.home, "pr")
        self.ok(self.home, "land", "feat")
        self.assertFalse((self.root / "gh.log").exists())
        self.assertEqual(self.origin_main(), origin)
