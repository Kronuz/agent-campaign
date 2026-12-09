"""start resumes a parked quest; set never makes a branchless quest active or in review."""

from __future__ import annotations

from harness import CampaignCase

PARK = ("until", "parked", "question", "reason")


class ParkResume(CampaignCase):
    def new(self, pid: str) -> None:
        self.ok(self.home, "new", pid, "--title", pid, "--risk", "low", "--files", f"{pid}.py", "--check", "unit=true")

    def test_a1_start_on_an_owner_park_clears_it(self) -> None:
        self.new("fix")
        self.ok(self.home, "set", "fix", "status=blocked", "until=owner", "question=the owner decides", "reason=owner")
        self.assertIn("question", self.quest("fix"))
        self.ok(self.home, "start", "fix")
        q = self.quest("fix")
        self.assertEqual(q["status"], "active")
        self.assertTrue(q["branch"])
        self.assertTrue(self.wt("fix").exists())
        for key in PARK:
            self.assertNotIn(key, q)

    def test_a1_start_on_a_quest_park_clears_it(self) -> None:
        self.new("fix")
        self.new("dep")
        self.ok(self.home, "set", "fix", "status=blocked", "until=dep", "reason=waits")
        self.assertEqual(self.quest("fix")["until"], ["dep"])
        self.ok(self.home, "start", "fix")
        q = self.quest("fix")
        self.assertEqual(q["status"], "active")
        self.assertTrue(q["branch"])
        for key in PARK:
            self.assertNotIn(key, q)

    def test_a2_set_refuses_a_branchless_blocked_quest_active_or_review(self) -> None:
        self.new("fix")
        self.ok(self.home, "set", "fix", "status=blocked", "until=owner", "question=the owner decides", "reason=owner")
        for status in ("active", "review"):
            self.fails(self.home, "set", "fix", f"status={status}", match="`campaign start fix`")
            self.assertEqual(self.quest("fix")["status"], "blocked")
        self.ok(self.home, "start", "fix")

    def test_a2_set_resumes_a_blocked_quest_that_has_a_branch(self) -> None:
        self.started("fix", files="fix.py")
        self.ok(self.home, "set", "fix", "status=blocked", "until=owner", "question=the owner decides", "reason=owner")
        self.ok(self.home, "set", "fix", "status=active")
        q = self.quest("fix")
        self.assertEqual(q["status"], "active")
        for key in PARK:
            self.assertNotIn(key, q)
