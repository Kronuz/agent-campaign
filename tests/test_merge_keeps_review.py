"""A clean merge of main keeps an acceptance whose files it takes off the quest's own diff, and an
--inputs job's evidence when it leaves the job's inputs (Xapiand msg-863)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from unittest import mock

from harness import CampaignCase, campaign_module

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


GATE_CMD = "sh -c 'cp \"$JOB_REF_GATE\"/harness/gate.sh harness/ && sh harness/gate.sh'"


class MergeKeepsInputsEvidence(CampaignCase):
    """msg-863's A4: an --inputs job that copies its gate's script from a GATE ref into a folder it names."""

    def twin(self, jid: str, head: str) -> Any:
        tool = campaign_module()
        with mock.patch.dict(os.environ, self.env, clear=True):
            c = tool.find_campaign(self.home)
            spec = tool.load_job(self.root / "jobs" / jid)["spec"]
            return tool.evidence.twin_at(spec, self.home, head, c.quests["feat"]["files"])

    def test_a2_a_merge_outside_its_inputs_keeps_it_and_one_inside_voids_it(self) -> None:
        gate = self.commit(self.home, {"harness/gate.sh": "grep -q 2 src/core.py\n", "harness/allow.tsv": "a\n"})
        wt = self.started("feat", files="src/**")
        head = self.commit(wt, {"src/core.py": "X = 2\n"})
        jid = self.submit(wt, "--quest", "feat", "--inputs", "src/**", "--ref", f"GATE={gate}", "--", GATE_CMD)
        self.ok(self.home, "wait", jid)
        self.assertEqual(self.job(jid)["state"], "done")
        self.assertEqual(self.twin(jid, head)["id"], jid)

        self.commit(self.home, {"harness/allow.tsv": "a\nb\n"})  # main's own row, under the folder cp names
        self.git(wt, "merge", "-q", "--no-edit", "main")
        kept = self.twin(jid, self.git(wt, "rev-parse", "HEAD"))
        self.assertIsNotNone(kept, "a merge outside the job's inputs made it other code")
        self.assertEqual(kept["id"], jid)  # its inputs' bytes, its key, are the same

        self.commit(self.home, {"src/other.py": "Y = 1\n"})  # an input
        self.git(wt, "merge", "-q", "--no-edit", "main")
        self.assertIsNone(self.twin(jid, self.git(wt, "rev-parse", "HEAD")))
