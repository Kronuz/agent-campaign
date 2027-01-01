"""A clean merge of main keeps an acceptance whose files it leaves out of the quest's own diff."""

from __future__ import annotations

from pathlib import Path

from harness import CampaignCase

ROWS = "a\nb\nc\nd\ne\nf\ng\n"


class MergeKeepsReview(CampaignCase):
    def reviewed(self) -> tuple[Path, str]:
        """A normal-risk quest whose reviewed diff changes app.py and a row of rows.tsv: its head."""
        wt = self.started("feat", files="app.py,rows.tsv", risk="normal", lenses="correctness")
        self.commit(self.home, {"rows.tsv": ROWS})
        self.git(wt, "merge", "-q", "--no-edit", "main")
        head = self.commit(wt, {"app.py": "print('feature')\n", "rows.tsv": ROWS.replace("a\n", "A\n")})
        self.review("feat", "correctness", "APPROVE")
        return wt, head

    def test_a_merge_that_brings_mains_copy_of_a_quest_change_keeps_the_review(self) -> None:
        wt, reviewed = self.reviewed()
        self.ok(self.home, "accept", "feat", "correctness")
        # main lands the quest's row and one of its own: rows.tsv leaves the quest's diff
        self.commit(self.home, {"rows.tsv": ROWS.replace("a\n", "A\n").replace("g\n", "G\n")})
        self.git(wt, "merge", "-q", "--no-edit", "main")
        self.assertEqual(self.git(wt, "diff", "--name-only", "main", "HEAD", "--", "rows.tsv"), "")
        self.assertNotIn("changed since", self.ok(self.home, "status", "feat").out)
        self.ok(self.home, "accept", "feat", "correctness")  # the review names the commit before the merge
        self.assertEqual(self.quest("feat")["accepted"]["correctness"]["reviewed"], reviewed)
        self.verified("feat")
        self.ok(self.home, "land", "feat")

    def test_a_merge_that_changes_the_quests_own_diff_voids_the_review(self) -> None:
        wt, reviewed = self.reviewed()
        self.ok(self.home, "accept", "feat", "correctness")
        self.commit(self.home, {"rows.tsv": ROWS.replace("g\n", "G\n")})
        self.git(wt, "merge", "-q", "--no-commit", "main")
        (wt / "app.py").write_text("print('resolved')\n")  # the merge also edits the quest's own line
        self.git(wt, "commit", "-q", "-am", "merge main")
        self.assertIn("app.py", self.git(wt, "diff", "--name-only", "main", "HEAD"))
        self.fails(self.home, "accept", "feat", "correctness", match=f"approved {reviewed[:12]}; ")
        self.fails(self.home, "accept", "feat", "correctness", match="changes app.py since")
        self.verified("feat")
        self.fails(self.home, "land", "feat", match="changed since: app.py")
