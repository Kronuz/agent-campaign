"""`campaign status` spawns a bounded number of processes: answers about fixed commits are kept on
disk (`on_commits`), git objects come through one reader per repository, and what a status run asks
per quest of git costs nothing on the next run. Only `git status`, one per live worktree, remains."""

from __future__ import annotations

import collections
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from unittest import mock

from harness import APART, CampaignCase, campaign_module, scratch


class StatusSpawns(CampaignCase):
    def setUp(self) -> None:
        super().setUp()
        self.ok(self.home, "config", "ci=github")
        self.env["CAMPAIGN_CI_SECONDS"] = "3600"  # GitHub's answers stay kept: this counts git
        real = shutil.which("git", path=self.env["PATH"].split(":", 1)[1])
        self.spawns = self.root / "spawns.log"
        for tool, body in (
            ("git", f'exec {real} "$@"'),
            ("gh", f"exec {sys.executable} -c 'print(\"[]\")'"),
        ):
            shim = self.root / "bin" / tool
            shim.write_text(f'#!/bin/sh\n[ -n "$SPAWNS_SEEN" ] && echo "{tool} $*" >> "$SPAWNS_SEEN"\n{body}\n')
            shim.chmod(0o755)
        self.git(self.home, "remote", "add", "origin", str(self.root / "nowhere.git"))
        self.git(self.home, "update-ref", "refs/remotes/origin/main", self.code_head(self.home))
        self.quests = 0

    def add_quests(self, n: int) -> None:
        """N more quests, each started with two code commits and a journal State on its branch, its
        first commit pushed (a remote-tracking ref holds it) and its head not."""
        for _ in range(n):
            self.quests += 1
            pid = f"q{self.quests}"
            self.ok(self.home, "new", pid, "--title", pid, "--risk", "low", "--files", f"{pid}/**")
            self.ok(self.home, "start", pid)
            wt = self.wt(pid)
            pushed = self.commit(wt, {f"{pid}/a.py": "A = 1\n"})
            self.git(self.home, "update-ref", f"refs/remotes/origin/quest/demo/{pid}", pushed)
            text = self.journal_of(pid).read_text().replace("State:", "State: round 1 (was)", 1)
            self.commit(wt, {f".campaign/demo/journal/{pid}.md": text})
            self.commit(wt, {f"{pid}/a.py": "A = 2\n"})

    def warm_spawns(self) -> collections.Counter[str]:
        """The processes a warm `campaign status` spawns, by command (git by subcommand)."""
        self.ok(self.home, "status")  # the first run asks git; its answers about commits are kept
        self.spawns.unlink(missing_ok=True)
        self.env["SPAWNS_SEEN"] = str(self.spawns)
        try:
            self.ok(self.home, "status")
        finally:
            del self.env["SPAWNS_SEEN"]
        lines = self.spawns.read_text().splitlines() if self.spawns.exists() else []
        out: collections.Counter[str] = collections.Counter()
        for line in lines:
            words = line.split()
            sub = next((w for i, w in enumerate(words[1:], 1) if not w.startswith("-") and words[i - 1] != "-C"), "")
            out[f"{words[0]} {sub}" if words[0] == "git" else words[0]] += 1
        return out

    def test_a1_status_spawns_do_not_grow_with_quests(self) -> None:
        """A home of 2 quests and the same home with 8: a warm status spawns the same processes but
        `git status` in each live worktree: `changed_files` once, `newest_change` twice (campaign.py's,
        not yet shared)."""
        self.add_quests(2)
        two = self.warm_spawns()
        self.add_quests(6)
        eight = self.warm_spawns()
        grown = {k: (two[k], eight[k]) for k in two.keys() | eight.keys() if k != "git status" and eight[k] > two[k]}
        self.assertEqual(grown, {}, f"spawns that grew with the quests (at 2, at 8): {grown}\n2: {two}\n8: {eight}")
        worktrees = 6 * (2 if APART else 1)  # apart, each quest's records have a worktree of their own
        self.assertLessEqual(eight["git status"] - two["git status"], 3 * worktrees, eight)
        self.assertLessEqual(sum(v for k, v in eight.items() if k != "git status"), 12, eight)

    def test_a1_fixed_revisions_resolve_through_the_reader(self) -> None:
        """`rev`, `has_ref` and `parent_of` on a commit id's expressions answer through the repository's
        `cat-file` reader, as `git rev-parse --verify` would, a root commit's parent as nothing."""
        tool = self.loaded_tool()
        root = self.git(self.home, "rev-list", "--max-parents=0", "HEAD")
        head = self.commit(self.home, {"other.txt": "1\n"})  # a commit with a parent
        self.assertEqual(tool.repo.rev(self.home, head), head)
        self.assertEqual(tool.repo.parent_of(self.home, head), self.git(self.home, "rev-parse", f"{head}^"))
        self.assertEqual(tool.repo.parent_of(self.home, root), "")
        self.assertTrue(tool.repo.has_ref(self.home, f"{head}^"))
        self.assertFalse(tool.repo.has_ref(self.home, f"{root}^"))
        tree = self.git(self.home, "rev-parse", f"{head}^{{tree}}")
        self.assertEqual(tool.core.resolve(self.home, f"{head}^{{tree}}"), tree)

    def loaded_tool(self) -> ModuleType:
        """The tool's package, reading this test's job store."""
        patcher = mock.patch.dict(os.environ, {"CAMPAIGN_JOBS": str(self.root / "jobs")})
        patcher.start()
        self.addCleanup(patcher.stop)
        return campaign_module()


class ReaderFailure(unittest.TestCase):
    """A `cat-file` reader that dies is no "missing" answer (correctness F1, F2): each site that reads
    through it, asked after the reader is killed, gives git's answer, and `.facts` keeps that one."""

    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(dir=scratch())).resolve()
        self.addCleanup(shutil.rmtree, self.root, True)
        # a job's git shim runs git as its child: the reader killed must be git itself, as the harness's
        path = ":".join(d for d in os.environ["PATH"].split(":") if not d.endswith("/git-mirrors/bin"))
        patcher = mock.patch.dict(os.environ, {"CAMPAIGN_JOBS": str(self.root / "jobs"), "PATH": path})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.tool = campaign_module()
        self.addCleanup(self.tool.core.close_readers)
        self.repo = self.root / "r"
        self.repo.mkdir()
        self.run_git("init", "-q", "-b", "main")
        self.commits = [self.commit_file(f"c{i}") for i in range(4)]

    def run_git(self, *args: str) -> str:
        env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t"}
        env["GIT_COMMITTER_EMAIL"] = "t@t"
        out = subprocess.run(["git", "-C", str(self.repo), *args], capture_output=True, text=True, env=env, check=True)
        return out.stdout.strip()

    def commit_file(self, text: str) -> str:
        (self.repo / "d").mkdir(exist_ok=True)
        (self.repo / "d" / "f.txt").write_text(text + "\n")
        self.run_git("add", ".")
        self.run_git("commit", "-qm", text)
        return self.run_git("rev-parse", "HEAD")

    def kill_reader(self) -> subprocess.Popen[bytes]:
        """SIGKILLs this repository's live reader, the one that just answered, and reaps it."""
        self.assertTrue(self.tool.core.resolve(self.repo, f"{self.commits[0]}^{{commit}}"))
        proc = self.tool.core._cat[str(self.repo)][1]
        self.assertIsNone(proc.poll(), "the reader that answered is alive")
        os.kill(proc.pid, signal.SIGKILL)
        self.assertEqual(proc.wait(), -signal.SIGKILL)
        return proc

    def test_f1_each_site_answers_after_its_reader_is_killed(self) -> None:
        core, repo = self.tool.core, self.tool.repo
        c0, c1, c2, c3 = self.commits
        tree = self.run_git("rev-parse", f"{c1}^{{tree}}")
        sites = {
            "has_ref": (lambda: repo.has_ref(self.repo, f"{c2}^"), True),
            "rev": (lambda: repo.rev(self.repo, c2), c2),
            "resolve": (lambda: core.resolve(self.repo, f"{c1}^{{tree}}"), tree),
            "file_at": (lambda: repo.file_at(self.repo, c2, "d/f.txt"), "c2\n"),
            "names_at": (lambda: repo.names_at(self.repo, c2, "d"), ["f.txt"]),
            "code_tree": (lambda: repo.code_tree(self.repo, c1), tree),
            "parent_of": (lambda: repo.parent_of(self.repo, c3), c2),
        }
        for site, (ask, want) in sites.items():
            with self.subTest(site=site):
                killed = self.kill_reader()
                self.assertEqual(ask(), want)
                self.assertIsNot(core._cat[str(self.repo)][1], killed)  # a new reader gave it
        kept = json.loads(repo.fact_path(("parent", str(self.repo), c3)).read_text())
        self.assertEqual(kept, c2)  # the fact on disk is git's answer, not the dead reader's ""
        self.assertEqual(repo.parent_of(self.repo, c0), "")  # a root commit's, from a live reader

    def test_f2_closing_after_a_kill_raises_nothing_and_leaves_no_reader(self) -> None:
        self.kill_reader()
        proc = self.tool.core._cat[str(self.repo)][1]
        self.tool.core.close_readers()  # the dead reader's pipes, then every other's
        self.assertEqual(self.tool.core._cat, {})
        self.assertIsNotNone(proc.returncode)

    def test_f1_a_reader_failing_twice_dies_naming_the_repository_and_keeps_no_fact(self) -> None:
        child = self.commits[2]
        bad = mock.patch.object(self.tool.core, "READER", ("cat-file", "--no-such-option"))
        with bad, self.assertRaises(self.tool.core.CampaignError) as raised:
            self.tool.repo.parent_of(self.repo, child)
        self.assertIn(str(self.repo), str(raised.exception))
        self.assertFalse(self.tool.repo.fact_path(("parent", str(self.repo), child)).exists())
        self.assertEqual(self.tool.repo.parent_of(self.repo, child), self.commits[1])  # a good reader again

    def test_f1_outside_a_repository_nothing_exists(self) -> None:
        self.assertIsNone(self.tool.core.read_object(self.root / "none", "HEAD"))
