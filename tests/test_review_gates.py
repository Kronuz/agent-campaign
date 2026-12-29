"""Review gates read what the review says: only a real round heading starts a round."""

from __future__ import annotations

import unittest
from typing import Any

from harness import campaign_module

# The shape of Detent's rc5-operator-values correctness review: one round, whose findings section
# carries a `### Round 2's findings` table of the earlier round's rows.
DETENT_SHAPED = """# rc5-operator-values review: correctness

Commit: f5285d1e3fc4a865f25ccffb70d488241ed43bf4
Verdict: CHANGES

## Findings

| ID | Blocking | Kind | Introduced | Finding | Evidence | Fix | Class | Regression |
|---|---|---|---|---|---|---|---|---|
| F1 | yes | defect | this branch | a path | H2 | fix it | placeholders | "" |
| F2 | no | gap | this branch | a claim | J1 | cite it | docs | "" |

### Round 2's findings

| Finding | Status | Evidence |
|---|---|---|
| r2 F1 host account | Closed by D4. | J2 |

## Not run

Nothing.
"""


class RoundHeadings(unittest.TestCase):
    """A1: only an h2 (or h1) `Round N` heading, no possessive, followed by a Commit or Verdict line
    starts a round."""

    def setUp(self) -> None:
        self.campaign = campaign_module()

    def read(self, text: str) -> dict[str, Any]:
        return self.campaign.read_review(text)

    def test_a_possessive_round_subheading_is_not_a_round(self) -> None:
        self.assertEqual(len(self.campaign.review_rounds(DETENT_SHAPED)), 1)
        got = self.read(DETENT_SHAPED)
        self.assertEqual((got["verdict"], got["commit"]), ("CHANGES", "f5285d1e3fc4a865f25ccffb70d488241ed43bf4"))
        self.assertEqual([f["id"] for f in got["findings"] if f["blocking"]], ["F1"])

    def test_a_round_heading_needs_a_commit_or_verdict_line_under_it(self) -> None:
        text = "Commit: aaaaaaa\nVerdict: CHANGES\n\n## Round 2\n\nNotes on round 2 only.\n"
        self.assertEqual(len(self.campaign.review_rounds(text)), 1)
        self.assertEqual(self.read(text)["verdict"], "CHANGES")

    def test_an_h2_round_heading_over_its_verdict_starts_the_newest_round(self) -> None:
        text = DETENT_SHAPED + "\n## Round 3\n\nVerdict: APPROVE\n"
        self.assertEqual(len(self.campaign.review_rounds(text)), 2)
        self.assertEqual(self.read(text)["verdict"], "APPROVE")

    def test_an_h3_round_heading_is_not_a_round_heading(self) -> None:
        text = "## Round 2\nCommit: aaaaaaa\nVerdict: CHANGES\n\n### Round 1\nVerdict: APPROVE\n"
        self.assertEqual(len(self.campaign.review_rounds(text)), 1)  # nor out of order
        self.assertEqual(self.read(text)["verdict"], "CHANGES")


if __name__ == "__main__":
    unittest.main()
