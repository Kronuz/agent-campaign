"""A written review binds whatever the quest's lenses: its newest round's CHANGES or REJECT blocks `land`
and the to-do list until it is accepted or a later round approves (Detent msg-746)."""

from __future__ import annotations

import unittest

from harness import CampaignCase

REVIEW = ".campaign/demo/reviews/feat-correctness.md"
NOTHING = "todo: land feat: nothing keeps it from landing"


class WrittenReviewBinds(CampaignCase):
    def ready(self, files: str = "app.py") -> None:
        """A normal-risk quest with no lenses, verified at its head."""
        self.env["COLUMNS"] = "400"
        wt = self.started("feat", files=files, risk="normal")
        self.commit(wt, {"app.py": "print('feature')\n"})
        self.verified("feat")

    def todo(self) -> list[str]:
        out = self.ok(self.home, "status").out
        return [x.strip() for x in out.splitlines() if x.strip().startswith("todo:")]

    def round_two(self, verdict: str) -> None:
        path = self.records / REVIEW
        commit = self.git(self.home, "rev-parse", "quest/demo/feat")
        path.write_text(path.read_text() + f"\n## Round 2\n\nCommit: {commit}\nVerdict: {verdict}\n")
        self.git(self.records, "commit", "-qam", "round 2")


class Blocks(WrittenReviewBinds):
    """A1: CHANGES or REJECT in an unowed lens's review refuses `land`, naming the file and the accept command."""

    def test_a_written_changes_blocks_land_and_the_todo(self) -> None:
        self.ready()
        self.assertTrue(any(x.startswith(NOTHING) for x in self.todo()))
        self.review("feat", "correctness", "CHANGES", findings=(("C1", "yes", "defect"),))
        r = self.fails(self.home, "land", "feat", match=REVIEW)
        self.assertIn("`campaign accept feat correctness --confirm", r.text)
        self.assertFalse(any(x.startswith(NOTHING) for x in self.todo()))

    def test_a_written_reject_blocks_land(self) -> None:
        self.ready()
        self.review("feat", "security", "REJECT")
        self.fails(self.home, "land", "feat", match=".campaign/demo/reviews/feat-security.md")
        self.assertFalse(any(x.startswith(NOTHING) for x in self.todo()))


class Releases(WrittenReviewBinds):
    """A2: an APPROVE, a later round's APPROVE, or an accepted CHANGES lets it land; a review of an older
    commit binds by its newest round, as an owed lens's does."""

    def test_a_written_approve_lands(self) -> None:
        self.ready()
        self.review("feat", "correctness", "APPROVE")
        self.assertTrue(any(x.startswith(NOTHING) for x in self.todo()))
        self.ok(self.home, "land", "feat")

    def test_a_later_round_that_approves_lands(self) -> None:
        self.ready()
        self.review("feat", "correctness", "CHANGES", findings=(("C1", "yes", "gap"),))
        self.fails(self.home, "land", "feat", match=REVIEW)
        self.round_two("APPROVE")
        self.ok(self.home, "land", "feat")

    def test_a_changes_of_an_older_commit_binds_until_accepted(self) -> None:
        self.env["COLUMNS"] = "400"
        wt = self.started("feat", files="app.py,tests/**", risk="normal")
        old = self.commit(wt, {"app.py": "print('feature')\n"})
        self.review("feat", "correctness", "CHANGES", commit=old, findings=(("C1", "yes", "defect"),))
        self.commit(wt, {"app.py": "print('fixed')\n", "tests/test_app.py": "assert True\n"})
        self.verified("feat")
        self.fails(self.home, "land", "feat", match=REVIEW)
        good = self.submit(wt, "--quest", "feat", "--", "python3 app.py")
        self.run_cli(self.home, "wait", good, "--timeout", "60")
        why = ("--fix-scope", "tests/test_app.py is C1's regression test", "--confirm", f"C1={good}")
        self.ok(self.home, "accept", "feat", "correctness", *why)
        self.ok(self.home, "land", "feat")


if __name__ == "__main__":
    unittest.main()
