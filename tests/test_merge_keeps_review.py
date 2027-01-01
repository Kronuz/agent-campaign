"""A clean merge of main keeps an acceptance whose files it takes off the quest's own diff; an --inputs
job still reads what lies under a folder its command names (Xapiand msg-863)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from unittest import mock

from harness import CampaignCase, campaign_module

ROWS = "".join(f"{c}\n" for c in "abcdefghijklmnop")


class MergeKeepsReview(CampaignCase):
    def reviewed(self) -> tuple[Path, str]:
        """A normal-risk quest whose reviewed diff changes app.py and a row of rows.tsv: its head."""
        wt = self.started("feat", files="app.py,rows.tsv", risk="normal", lenses="correctness")
        self.commit(self.home, {"rows.tsv": ROWS})
        self.git(wt, "merge", "-q", "--no-edit", "main")
        head = self.commit(wt, {"app.py": "print('feature')\n", "rows.tsv": ROWS.replace("a\n", "A\n")})
        self.review("feat", "correctness", "APPROVE")
        return wt, head

    def test_a1_a_merge_that_brings_mains_copy_of_a_quest_change_keeps_the_review(self) -> None:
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

    def test_a1_a_quest_commit_reverting_its_reviewed_change_voids_the_review(self) -> None:
        wt, _ = self.reviewed()
        self.ok(self.home, "accept", "feat", "correctness")
        self.commit(wt, {"rows.tsv": ROWS})  # back to main's bytes: rows.tsv leaves the quest's diff
        self.assertEqual(self.git(wt, "diff", "--name-only", "main", "HEAD", "--", "rows.tsv"), "")
        self.fails(self.home, "accept", "feat", "correctness", match="changes rows.tsv since")
        self.verified("feat")
        self.fails(self.home, "land", "feat", match="changed since: rows.tsv")

    def test_a1_a_merge_that_changes_the_quests_own_diff_voids_the_review(self) -> None:
        wt, reviewed = self.reviewed()
        self.ok(self.home, "accept", "feat", "correctness")
        self.commit(self.home, {"rows.tsv": ROWS.replace("g\n", "G\n")})
        self.git(wt, "merge", "-q", "--no-commit", "main")
        (wt / "app.py").write_text("print('resolved')\n")  # the merge also edits the quest's own line
        self.git(wt, "commit", "-q", "-am", "merge main")
        self.fails(self.home, "accept", "feat", "correctness", match=f"approved {reviewed[:12]}; ")
        self.fails(self.home, "accept", "feat", "correctness", match="changes app.py since")
        self.verified("feat")
        self.fails(self.home, "land", "feat", match="changed since: app.py")

    def merged_review(self, later: bool) -> Path:
        """The reviewer's S6 (LATER: S6b): the quest's row and main's row in rows.tsv, merged before the
        review, which names the merge (or a later quest commit that leaves rows.tsv alone)."""
        wt = self.started("feat", files="app.py,rows.tsv", risk="normal", lenses="correctness")
        self.commit(self.home, {"rows.tsv": ROWS})
        self.git(wt, "merge", "-q", "--no-edit", "main")
        self.commit(wt, {"rows.tsv": ROWS.replace("a\n", "A\n")})
        self.commit(self.home, {"rows.tsv": ROWS.replace("p\n", "P\n")})
        self.git(wt, "merge", "-q", "--no-edit", "main")  # the reviewed bytes of rows.tsv are this merge's
        if later:
            self.commit(wt, {"app.py": "print('later')\n"})
        self.review("feat", "correctness", "APPROVE")
        self.ok(self.home, "accept", "feat", "correctness")
        self.commit(self.home, {"rows.tsv": ROWS.replace("a\n", "A\n").replace("p\n", "P\n").replace("h\n", "H\n")})
        self.git(wt, "merge", "-q", "--no-edit", "main")  # main lands the quest's row: rows.tsv leaves the diff
        self.assertEqual(self.git(wt, "diff", "--name-only", "main", "HEAD", "--", "rows.tsv"), "")
        return wt

    def test_a1_s6_reviewed_bytes_a_merge_made_keep_the_review_when_a_merge_takes_them_off(self) -> None:
        self.merged_review(later=False)
        self.assertNotIn("changed since", self.ok(self.home, "status", "feat").out)
        self.ok(self.home, "accept", "feat", "correctness")

    def test_a1_s6b_so_does_a_review_of_a_later_commit_that_leaves_the_file_alone(self) -> None:
        self.merged_review(later=True)
        self.assertNotIn("changed since", self.ok(self.home, "status", "feat").out)
        self.ok(self.home, "accept", "feat", "correctness")

    def test_a1_s7_a_merge_whose_resolution_reverts_the_reviewed_change_voids_the_review(self) -> None:
        wt, _ = self.reviewed()
        self.ok(self.home, "accept", "feat", "correctness")
        self.commit(self.home, {"lib/util.py": "X = 9\n"})  # main never touches rows.tsv
        self.git(wt, "merge", "-q", "--no-commit", "main")
        (wt / "rows.tsv").write_text(ROWS)  # the merge takes the untouched side's copy: the quest's row is gone
        self.git(wt, "commit", "-q", "-am", "merge main")
        self.assertEqual(self.git(wt, "diff", "--name-only", "main", "HEAD", "--", "rows.tsv"), "")
        self.assertIn("changed since: rows.tsv", self.run_cli(self.home, "status", "feat").text)
        self.fails(self.home, "accept", "feat", "correctness", match="changes rows.tsv since")

    def test_a1_s9_a_task_branch_merge_that_reverts_the_reviewed_change_voids_the_review(self) -> None:
        wt, _ = self.reviewed()
        self.ok(self.home, "accept", "feat", "correctness")
        self.git(wt, "checkout", "-q", "-b", "task", "quest/demo/feat")
        self.commit(wt, {"rows.tsv": ROWS}, "task reverts the row")
        self.git(wt, "checkout", "-q", "quest/demo/feat")
        self.git(wt, "merge", "-q", "--no-ff", "-m", "merge task", "task")  # as land.py merges a task
        self.assertEqual(self.git(wt, "diff", "--name-only", "main", "HEAD", "--", "rows.tsv"), "")
        self.assertIn("changed since: rows.tsv", self.run_cli(self.home, "status", "feat").text)
        self.fails(self.home, "accept", "feat", "correctness", match="changes rows.tsv since")


GATE_CMD = "sh -c 'cp \"$JOB_REF_GATE\"/harness/gate.sh harness/ && sh harness/gate.sh'"


class NamedFolderStaysRead(CampaignCase):
    """msg-863's A4: an --inputs job whose command names harness/ (it copies its gate's script there from
    a GATE ref) reads what lies under harness/, as its gate sources files there: a merge of main that
    changes one voids its evidence. The remedy is the job's: harness/** in --inputs, or a narrower command."""

    def twin(self, jid: str, head: str) -> Any:
        tool = campaign_module()
        with mock.patch.dict(os.environ, self.env, clear=True):
            c = tool.find_campaign(self.home)
            spec = tool.load_job(self.root / "jobs" / jid)["spec"]
            return tool.evidence.twin_at(spec, self.home, head, c.quests["feat"]["files"])

    def test_a2_a_merge_under_a_folder_the_command_names_voids_an_inputs_job(self) -> None:
        gate = self.commit(self.home, {"harness/gate.sh": "grep -q 2 src/core.py\n", "harness/env.sh": "E=1\n"})
        wt = self.started("feat", files="src/**")
        head = self.commit(wt, {"src/core.py": "X = 2\n"})
        jid = self.submit(wt, "--quest", "feat", "--inputs", "src/**", "--ref", f"GATE={gate}", "--", GATE_CMD)
        self.ok(self.home, "wait", jid)
        self.assertEqual(self.job(jid)["state"], "done")
        self.assertEqual(self.twin(jid, head)["id"], jid)

        self.commit(self.home, {"other/o.txt": "1\n"})  # outside its inputs and the folders it names
        self.git(wt, "merge", "-q", "--no-edit", "main")
        kept = self.twin(jid, self.git(wt, "rev-parse", "HEAD"))
        self.assertIsNotNone(kept, "a merge outside what the job reads made it other code")
        self.assertEqual(kept["id"], jid)

        self.commit(self.home, {"harness/env.sh": "E=2\n"})  # under harness/, which its command names
        self.git(wt, "merge", "-q", "--no-edit", "main")
        self.assertIsNone(self.twin(jid, self.git(wt, "rev-parse", "HEAD")), "harness/env.sh is read")
