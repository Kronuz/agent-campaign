"""An acceptance survives what does not change what was reviewed: a pending APPROVE is settled by a
recorded rerun of its job at the quest's code (A1), and an acceptance a change to checks alone voided
comes back on `accept` while its review file and accepted blobs are unchanged (A2)."""

from __future__ import annotations

import os
import unittest
from typing import Any
from unittest import mock

from harness import CampaignCase, campaign_module


class PendingReruns(CampaignCase):
    """A1: `APPROVE pending P` reads P through its recorded reruns: the latest that ran at the quest's
    code settles it. A rerun at other code, or a run of the same command no rerun handed back, never does."""

    def setUp(self) -> None:
        super().setUp()
        self.work = self.started("feat", files="app.py", risk="normal", lenses="correctness")
        self.commit(self.work, {"app.py": "print('feature')\n"})
        self.verified("feat")
        self.flag = self.root / "pass"  # the flake: the command passes once this exists
        self.cmd = f"test -e {self.flag}"
        self.pending = self.submit(self.work, "--quest", "feat", "--", self.cmd)
        self.run_cli(self.home, "wait", self.pending, "--timeout", "60")
        self.assertEqual(self.job(self.pending)["state"], "failed")
        self.review("feat", "correctness", f"APPROVE pending {self.pending}")

    def rerun(self, jid: str, *args: str) -> str:
        out = self.ok(self.home, "job", "rerun", jid, *args).out
        new = next(x.split(":")[0].split()[0] for x in out.splitlines() if f": {jid} at " in x)
        self.run_cli(self.home, "wait", new, "--timeout", "60")
        return new

    def refused(self, why: str) -> None:
        self.fails(self.home, "accept", "feat", "correctness", match=f"the verdict is 'CHANGES' (pending job {why})")
        self.assertNotIn("correctness", self.quest("feat").get("accepted", {}))

    def test_a_rerun_that_passed_at_the_quests_code_settles_it(self) -> None:
        self.refused(f"{self.pending} failed")
        self.flag.touch()
        rerun = self.rerun(self.pending)
        self.assertEqual(self.job(rerun)["state"], "done")
        self.ok(self.home, "accept", "feat", "correctness")
        self.assertEqual(self.quest("feat")["accepted"]["correctness"]["verdict"], "APPROVE")

    def test_a_rerun_of_a_rerun_settles_it(self) -> None:
        first = self.rerun(self.pending)
        self.refused(f"{self.pending}'s rerun {first} failed")
        self.flag.touch()
        self.rerun(first)
        self.ok(self.home, "accept", "feat", "correctness")

    def test_a_rerun_that_failed_does_not(self) -> None:
        rerun = self.rerun(self.pending)
        self.assertEqual(self.job(rerun)["state"], "failed")
        self.refused(f"{self.pending}'s rerun {rerun} failed")

    def test_the_latest_rerun_at_the_quests_code_wins(self) -> None:
        first = self.rerun(self.pending)
        self.refused(f"{self.pending}'s rerun {first} failed")
        self.flag.touch()
        self.rerun(self.pending)
        self.ok(self.home, "accept", "feat", "correctness")

    def test_a_rerun_at_code_the_quest_moved_past_does_not(self) -> None:
        self.flag.touch()
        self.rerun(self.pending)
        self.commit(self.work, {"app.py": "print('feature, moved')\n"})
        self.refused(f"{self.pending} failed")

    def test_a_rerun_at_other_code_does_not(self) -> None:
        self.flag.touch()
        other = self.rerun(self.pending, "--commit", "main")
        self.assertEqual(self.job(other)["state"], "done")
        self.refused(f"{self.pending} failed")

    def test_a_raced_pass_settles_nothing(self) -> None:
        self.flag.touch()
        rerun = self.rerun(self.pending)
        code = (self.home, self.git(self.work, "rev-parse", "HEAD"))

        def raced(j: dict[str, Any]) -> str:
            return "X ran in its slot" if j["id"] == rerun else ""

        with mock.patch.dict(os.environ, self.env, clear=True):
            tool = campaign_module()
            self.assertEqual(tool.settle([self.pending], code), {"verdict": "APPROVE"})
            with mock.patch.object(tool.reviews, "raced", raced):
                said = tool.settle([self.pending], code)
        why = f"pending job {self.pending}'s rerun {rerun} raced: X ran in its slot"
        self.assertEqual(said, {"verdict": "CHANGES", "why": why})

    def test_a_run_no_rerun_handed_back_does_not(self) -> None:
        self.flag.touch()
        twin = self.submit(self.work, "--quest", "feat", "--", self.cmd)  # the same command at the same code
        self.run_cli(self.home, "wait", twin, "--timeout", "60")
        self.assertEqual(self.job(twin)["state"], "done")
        self.refused(f"{self.pending} failed")


class RestoreAfterCheckOnlyWeaken(CampaignCase):
    """A2: an acceptance a `--weaken` of checks alone voided comes back on `accept`, with no re-confirm,
    when the review file and the accepted paths' blobs are unchanged, also once its fixes are in the base
    (xapiand msg-900); a change of code, of the review file, of risk or of lenses voids it for good."""

    WHY = "lint moves to CI"

    def setUp(self) -> None:
        super().setUp()
        self.work = self.started("feat", files="app.py,lib/**", risk="normal", lenses="correctness,security")
        self.ok(self.home, "set", "feat", "--check", "lint=true")
        self.commit(self.work, {"app.py": "import lib.util\nprint('feature')\n", "lib/util.py": "X = 1.5\n"})
        self.verified("feat")
        self.review("feat", "correctness", "CHANGES", findings=(("C1", "yes", "defect"),))
        self.commit(self.work, {"lib/util.py": "X = 2\n"})  # C1's fix
        self.verified("feat")
        self.review("feat", "security", "APPROVE")  # of the fixed code
        good = self.submit(self.work, "--quest", "feat", "--", "python3 app.py")
        self.run_cli(self.home, "wait", good, "--timeout", "60")
        self.ok(self.home, "accept", "feat", "correctness", "--confirm", f"C1={good}")
        self.ok(self.home, "accept", "feat", "security")
        self.accepted = self.quest("feat")["accepted"]

    def fixes_in_base(self) -> None:
        """The msg-900 shape: C1's fix lands on main and the quest merges main, so the quest's own diff
        no longer shows it."""
        self.commit(self.home, {"lib/util.py": "X = 2\n"}, "C1's fix, landed by another quest")
        self.git(self.work, "merge", "-q", "--no-edit", "main")
        self.assertNotIn("lib/util.py", self.git(self.work, "diff", "--name-only", "main...HEAD").split())

    def weaken(self, *assignments: str) -> None:
        self.ok(self.home, "set", "feat", *assignments, "--check", "lint=", "--weaken", self.WHY)
        self.assertEqual(self.quest("feat")["accepted"], {})

    def test_a_check_only_weaken_restores_as_accepted_with_the_fixes_in_the_base(self) -> None:
        self.fixes_in_base()
        self.weaken()
        out = self.ok(self.home, "accept", "feat", "correctness").out
        self.assertIn("restored as accepted", out)
        self.ok(self.home, "accept", "feat", "security")
        q = self.quest("feat")
        self.assertEqual(q["accepted"], self.accepted)
        self.assertNotIn("restorable", q["history"][-1])  # restored once: a new voiding is needed again
        self.verified("feat")
        self.ok(self.home, "land", "feat")

    def test_a_check_only_weaken_restores_at_the_accepted_code(self) -> None:
        self.weaken()
        self.ok(self.home, "accept", "feat", "correctness")
        self.assertEqual(self.quest("feat")["accepted"]["correctness"], self.accepted["correctness"])

    def test_a_changed_reviewed_path_refuses(self) -> None:
        self.weaken()
        self.commit(self.work, {"app.py": "import lib.util\nprint('feature, changed')\n"})
        self.fails(self.home, "accept", "feat", "correctness", match="C1 has no confirming job")
        self.fails(self.home, "accept", "feat", "security", match="app.py")
        self.commit(self.work, {"app.py": "import lib.util\nprint('feature')\n"})  # reverted: the accepted bytes
        self.ok(self.home, "accept", "feat", "correctness")
        self.assertEqual(self.quest("feat")["accepted"]["correctness"], self.accepted["correctness"])

    def test_a_path_the_acceptance_never_saw_refuses(self) -> None:
        self.weaken()
        self.commit(self.work, {"lib/new.py": "Y = 1\n"})
        self.fails(self.home, "accept", "feat", "correctness", match="the fix changes lib/new.py")
        self.assertEqual(self.quest("feat")["accepted"], {})

    def test_a_changed_review_file_refuses(self) -> None:
        self.weaken()
        path = self.records / ".campaign/demo/reviews/feat-correctness.md"
        path.write_text(path.read_text() + "\nOne more note.\n")
        self.git(self.records, "commit", "-qam", "review edited")
        self.fails(self.home, "accept", "feat", "correctness", match="C1 has no confirming job")
        self.assertEqual(self.quest("feat")["accepted"], {})

    def test_a_changed_criterion_refuses(self) -> None:
        self.weaken()
        brief = self.records / ".campaign/demo/quests/feat.md"
        brief.write_text(brief.read_text().replace("None in this test.", "- A1 prints: a test"))
        self.git(self.records, "commit", "-qam", "criteria")
        self.fails(self.home, "accept", "feat", "correctness", match="C1 has no confirming job")

    def test_a_risk_change_voids_for_good(self) -> None:
        self.weaken()
        self.ok(self.home, "set", "feat", "risk=high")
        self.ok(self.home, "set", "feat", "risk=normal", "--weaken", "back")
        self.fails(self.home, "accept", "feat", "correctness", match="C1 has no confirming job")
        self.assertFalse(any("restorable" in h for h in self.quest("feat")["history"]))

    def test_a_weaken_of_risk_with_checks_voids_for_good(self) -> None:
        self.weaken("risk=low")
        self.fails(self.home, "accept", "feat", "correctness", match="C1 has no confirming job")

    def test_a_weaken_of_lenses_voids_for_good(self) -> None:
        self.weaken("lenses=correctness")
        self.fails(self.home, "accept", "feat", "correctness", match="C1 has no confirming job")
        self.assertFalse(any("restorable" in h for h in self.quest("feat")["history"]))

    def test_a_new_acceptance_replaces_the_voided_one(self) -> None:
        self.weaken()
        self.review("feat", "correctness", "APPROVE")
        self.ok(self.home, "accept", "feat", "correctness")
        record = self.quest("feat")["accepted"]["correctness"]
        self.assertEqual(record["verdict"], "APPROVE")
        self.assertNotIn("correctness", self.quest("feat")["history"][-1].get("restorable", {}))


if __name__ == "__main__":
    unittest.main()
