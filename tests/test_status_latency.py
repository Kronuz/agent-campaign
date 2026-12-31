"""`campaign status` spawns a bounded number of processes: answers about fixed commits are kept on
disk (`on_commits`), git objects come through one reader per repository, and what a status run asks
per quest of git costs nothing on the next run. Only `git status`, one per live worktree, remains."""

from __future__ import annotations

import collections
import os
import shutil
import sys
from types import ModuleType
from unittest import mock

from harness import APART, CampaignCase, campaign_module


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
