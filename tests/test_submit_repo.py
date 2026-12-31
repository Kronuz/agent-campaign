"""job submit records the main worktree of the repository it runs, never the checkout it was run
from: a job's own checkout goes away when that job ends, and the job it submitted would lose its."""

from __future__ import annotations

import json
import shlex
import sys
import unittest
from pathlib import Path
from typing import Any

from harness import CAMPAIGN, CampaignCase


class SubmitRepo(CampaignCase):
    def spec(self, jid: str) -> dict[str, Any]:
        return dict(json.loads((self.root / "jobs" / jid / "spec.json").read_text()))

    def test_a_job_submitted_from_a_jobs_checkout_runs_after_that_job_ends(self) -> None:
        """A1: B, submitted from inside A's checkout, records the main worktree and runs once A's
        checkout is gone."""
        inner = shlex.join([sys.executable, str(CAMPAIGN), "job", "submit", "--minutes", "2", "--", "true"])
        a = self.submit(self.home, "--sync", "--minutes", "3", "--", f"{inner} > $JOB_OUT/b")
        b = (self.root / "jobs" / a / "a1" / "out" / "b").read_text().split()[0]
        self.ok(self.home, "wait", b, "--timeout", "90", timeout=120)
        self.assertFalse((self.root / "jobs" / a / "src").exists(), "A's checkout is removed at its end")
        self.assertEqual(self.spec(b)["repo"], str(self.home.resolve()))
        state = self.job(b)
        self.assertEqual((state["state"], state.get("exit")), ("done", 0), state)

    def test_a_quest_worktree_runs_its_own_head_and_records_the_main_worktree(self) -> None:
        """From a quest's worktree without --quest: the job records the main worktree, as a --quest
        job already did, and still runs the worktree's HEAD, in its subdirectory, with its HEAD as --ref."""
        wt = self.started("fix")
        head = self.commit(wt, {"lib/marker": "wt\n"}, "only in the worktree")
        self.assertNotEqual(self.code_head(self.home, "HEAD"), head)
        jid = self.submit(wt / "lib", "--ref", "R=HEAD", "--", "cat marker")
        spec = self.spec(jid)
        home = str(self.home.resolve())
        self.assertEqual((spec["repo"], spec["commit"], spec["cwd"]), (home, head, "lib"))
        self.assertEqual(spec["refs"]["R"], {"repo": home, "commit": head})
        named = self.spec(self.submit(self.home, "--level", "none", "--ref", f"L={wt}@HEAD", "--", "true"))
        self.assertEqual(named["refs"]["L"], {"repo": home, "commit": head}, "PATH@REF resolves at PATH")
        self.ok(self.home, "wait", jid, "--timeout", "90", timeout=120)
        self.assertEqual((self.job(jid)["state"], self.job(jid).get("exit")), ("done", 0), self.job(jid))
        quest = self.spec(self.submit(wt, "--quest", "fix", "--", "true"))
        self.assertEqual((quest["repo"], quest["commit"]), (home, head), "a --quest job is unchanged")
        (wt / "app.py").write_text("print(2)\n")
        r = self.ok(wt, "job", "submit", "--", "true")
        self.assertIn(f"note: uncommitted changes in {wt.resolve()} are not in the job", r.text)

    def test_a_checkout_whose_common_dir_has_no_worktree_beside_it_records_itself(self) -> None:
        """A separate git dir: the common dir's parent is no checkout of the repository, so the job
        records the checkout it was run from."""
        work = self.root / "sepwork"
        self.git(self.root, "init", "-q", "-b", "main", f"--separate-git-dir={self.root / 'sep.git'}", str(work))
        (work / "f").write_text("x\n")
        self.git(work, "add", "f")
        self.git(work, "commit", "-q", "-m", "initial")
        spec = self.spec(self.submit(work, "--level", "none", "--", "true"))
        self.assertEqual(Path(spec["repo"]).resolve(), work.resolve())


if __name__ == "__main__":
    unittest.main()
