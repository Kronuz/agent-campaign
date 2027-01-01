"""A decision in the item a repeat ruling opened for its own design wait cites that ruling's architecture
review, and a split or extension recorded there keeps the ruling's design wait."""

from __future__ import annotations

import contextlib
import os
import time
from collections.abc import Iterator
from unittest import mock

from harness import CampaignCase, campaign_module

WAITS = "waits for a design-lens APPROVE reviewed after it"


class ConvergeFollowUp(CampaignCase):
    keep_criteria = True

    def repeat_ruled(self) -> str:
        """A quest whose second ruling cites architecture review R, committed before that ruling's second
        (so no architecture commit is newer than the item the ruling opened); returns R."""
        self.ok(self.home, "new", "feat", "--title", "feat", "--risk", "normal", "--check", "unit=python3 app.py")
        self.ok(self.home, "set", "feat", "files=app.py", "lenses=correctness")
        brief = self.records / ".campaign/demo/quests/feat.md"
        text = brief.read_text()
        start = text.index("## Acceptance criteria")
        end = text.index("\n## ", start + 1)
        criteria = "- A1 first: a test\n- A2 second: a test\n- A3 third: a test\n- A4 fourth: a test\n"
        brief.write_text(f"{text[:start]}## Acceptance criteria\n\n{criteria}{text[end:]}")
        self.git(self.records, "add", ".")
        self.git(self.records, "commit", "-q", "-m", "criteria")
        self.ok(self.home, "start", "feat")
        with self.backdated(int(time.time()) - 100):  # a design APPROVE from before every ruling
            self.review("feat", "design", "APPROVE", commit=f"{99:040x}")
        for i in range(3):
            self.review("feat", "correctness", "CHANGES", commit=f"{i + 1:040x}", findings=(("F1", "yes", "defect"),))
        self.ok(self.home, "converge", "feat", "--ruling", "one root accessor")
        first = float(self.state()["converge"]["feat"]["at"])
        path = self.records / ".campaign/demo/reviews/feat-architecture.md"
        path.write_text("# Architecture\n\nVerdict: revert round 95, then split A4\n")
        self.git(self.records, "add", str(path))
        with self.backdated(int(first)):
            self.git(self.records, "commit", "-qm", "architecture review")
        cited = self.git(self.records, "rev-parse", "HEAD")
        while int(time.time()) <= int(first):  # the repeat ruling opens its item a second after R
            time.sleep(0.05)
        self.ok(self.home, "converge", "feat", "--ruling", "revert round 95")
        self.assertEqual(self.state()["converge"]["feat"]["decisions"][-1]["architecture"], cited)
        return cited

    @contextlib.contextmanager
    def backdated(self, when: int) -> Iterator[None]:
        """Git commits made inside are dated at WHEN (epoch seconds)."""
        env = self.env
        self.env = {**env, "GIT_COMMITTER_DATE": f"@{when} +0000", "GIT_AUTHOR_DATE": f"@{when} +0000"}
        try:
            yield
        finally:
            self.env = env

    def only_the_ruling_waits(self) -> None:
        """The item is open, for the ruling's design wait alone."""
        out = self.ok(self.home, "status", "feat").out
        self.assertIn(f"converge feat: its ruling {WAITS} (jobs run;", out)
        tool = campaign_module()
        with mock.patch.dict(os.environ, self.env, clear=True):
            c = tool.Campaign(self.records, "demo")
            self.assertTrue(tool.reviews.ruling_waits(c, "feat"))
            self.assertEqual(tool.reviews.converge_item(c, "feat", [], ruling=False), ("", 0.0))

    def design_wait_holds(self) -> None:
        """`accept feat design` refuses until a design APPROVE reviewed after the ruling, then the item shuts."""
        self.only_the_ruling_waits()
        self.fails(self.home, "accept", "feat", "design", match=WAITS)
        self.review("feat", "design", "APPROVE", commit=f"{98:040x}")
        out = self.ok(self.home, "status", "feat").out
        self.assertNotIn("converge feat:", out)
        self.ok(self.home, "accept", "feat", "design")

    def test_a1_a_split_after_a_repeat_ruling_cites_the_ruling_s_architecture_review(self) -> None:
        cited = self.repeat_ruled()
        item = self.ok(self.home, "status", "feat").out
        self.assertIn(cited[:12], item)
        self.assertNotIn("A repeat", item)
        self.ok(self.home, "converge", "feat", "--split", "feat-rest", "--criteria", "A4")
        row = self.state()["converge"]["feat"]["decisions"][-1]
        self.assertEqual((row["what"], row["architecture"]), ("split A4 into feat-rest", cited))
        log = self.git(self.records, "log", "-1", "--format=%H", "--", ".campaign/demo/reviews/feat-architecture.md")
        self.assertEqual(log, cited, "no newer architecture commit")

    def test_a2_after_that_split_the_ruling_s_design_wait_holds(self) -> None:
        self.repeat_ruled()
        self.ok(self.home, "converge", "feat", "--split", "feat-rest", "--criteria", "A4")
        self.assertEqual(self.state()["converge"]["feat"]["ruling"], {"text": "revert round 95"})
        self.design_wait_holds()

    def test_a2_an_extend_there_keeps_the_ruling_s_design_wait_too(self) -> None:
        cited = self.repeat_ruled()
        plan = self.records / ".campaign/demo/PLAN.md"
        table = "| ID | Date | Decision | By | Why |\n|---|---|---|---|---|\n"
        plan.write_text(plan.read_text().replace(table, f"{table}| D9 | 2026-12-30 | more rounds | owner | close |\n"))
        self.git(self.records, "add", ".")
        self.git(self.records, "commit", "-qm", "plan")
        self.ok(self.home, "converge", "feat", "--extend", "1", "--reason", "D9")
        self.assertEqual(self.state()["converge"]["feat"]["decisions"][-1]["architecture"], cited)
        self.design_wait_holds()

    def test_a3_another_cause_beside_the_ruling_s_wait_needs_a_fresh_architect(self) -> None:
        self.repeat_ruled()
        for i in range(3):
            self.review("feat", "correctness", "CHANGES", commit=f"{i + 20:040x}", findings=(("F1", "yes", "defect"),))
        item = self.ok(self.home, "status", "feat").out
        self.assertIn("3 correctness review rounds", item)
        self.assertIn("A repeat", item)
        self.fails(self.home, "converge", "feat", "--split", "feat-rest", "--criteria", "A4", match="architecture.md")
        self.fails(self.home, "converge", "feat", "--ruling", "x", match="architecture.md")
