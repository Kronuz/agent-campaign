"""An owner park names its question; a PLAN decision citing it clears the park; brief ages parks."""

from __future__ import annotations

import json
import time

from harness import CampaignCase

PLAN = ".campaign/demo/PLAN.md"
TEXT = """# plan

## Open questions

- Q3: release 0.4.0 with the cluster?

## Decisions

| ID | Date | Decision | By | Why |
|---|---|---|---|---|
"""


class OwnerPark(CampaignCase):
    def plan(self, *rows: str) -> None:
        (self.records / PLAN).write_text(TEXT + "".join(f"{r}\n" for r in rows))

    def parked(self, pid: str, question: str) -> None:
        self.ok(self.home, "new", pid, "--title", "t", "--risk", "low", "--files", f"{pid}.py")
        self.ok(self.home, "set", pid, "status=blocked", "until=owner", f"question={question}", "reason=owner")

    def age(self, pid: str, days: float) -> None:
        state = self.records / ".campaign/demo/state.json"
        data = json.loads(state.read_text())
        data["quests"][pid]["parked"] = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() - days * 86400))
        state.write_text(json.dumps(data))

    def test_a1_an_owner_park_without_a_question_is_refused_naming_the_form(self) -> None:
        self.plan()
        self.ok(self.home, "new", "fix", "--title", "t", "--risk", "low", "--files", "fix.py")
        out = self.fails(self.home, "set", "fix", "status=blocked", "until=owner", "reason=owner")
        self.assertIn("names its question: question=ID", out.text)
        self.assertIn("question=TEXT", out.text)
        self.fails(
            self.home, "set", "fix", "status=blocked", "until=owner", "question=Q9", "reason=r", match="Q9 is in no row"
        )
        self.ok(self.home, "set", "fix", "status=blocked", "until=owner", "question=Q3", "reason=owner")
        self.assertEqual(self.quest("fix")["question"], "Q3")
        self.ok(self.home, "set", "fix", "status=planned")
        self.assertNotIn("question", self.quest("fix"))

    def test_a2_a_decision_citing_the_question_id_clears_the_park(self) -> None:
        self.plan()
        self.parked("fix", "Q3")
        self.assertNotIn("unpark fix", self.ok(self.home, "status").out)
        self.plan("| D7 | 2026-12-09 | Q3: yes, with the cluster | owner | parity |")
        out = self.ok(self.home, "status").out
        self.assertIn("unpark fix: Q3 answered by D7", out)
        self.assertIn("`campaign set fix status=planned`", out)
        self.assertEqual(self.ok(self.home, "set", "fix", "status=planned").out.strip(), "fix: planned")

    def test_a2_a_quoted_question_is_flagged_answered_when_a_decision_names_the_quest(self) -> None:
        self.plan()
        self.parked("fix", "ship fix in the release")
        self.plan(
            "| D8 | 2099-01-01 | fix ships in the release | owner | scope |", "| D9 | 2099-01-01 | other | owner | x |"
        )
        out = self.ok(self.home, "status").out
        self.assertIn("fix, 0 days: ship fix in the release (answered? D8)", out)
        self.assertNotIn("unpark fix", out)

    def test_a2_a_legacy_park_is_never_cleared_and_lists_as_no_question(self) -> None:
        self.plan("| D7 | 2026-12-09 | Q3 and fix | owner | x |")
        self.parked("fix", "a quote")
        data = json.loads((self.records / ".campaign/demo/state.json").read_text())
        data["quests"]["fix"].pop("question")
        (self.records / ".campaign/demo/state.json").write_text(json.dumps(data))
        out = self.ok(self.home, "brief").out
        self.assertNotIn("unpark fix", out)
        self.assertIn("parked on the owner, oldest first:\n  fix, 0 days: no question", out)

    def test_a3_brief_lists_parks_by_age_with_those_over_7_days_first(self) -> None:
        self.plan()
        for pid, days in (("young", 2), ("old", 9), ("older", 20)):
            self.parked(pid, f"question of {pid}")
            self.age(pid, days)
        lines = self.ok(self.home, "brief").out.splitlines()
        i = lines.index("waiting on the owner, oldest first:")
        self.assertTrue(lines[i + 1].startswith("  older, 20 days"))
        self.assertTrue(lines[i + 2].startswith("  old, 9 days"))
        self.assertEqual(lines[i + 3], "parked on the owner, oldest first:")
        self.assertTrue(lines[i + 4].startswith("  young, 2 days"))
