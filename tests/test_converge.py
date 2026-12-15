"""Review rounds converge: the round budget, the evidence budget and the treadmill open a converge item
that stops the quest's new rounds until `campaign converge` records a ruling, a split or an extension."""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest import mock

from harness import CampaignCase, campaign_module

# evidence-once's correctness review, one entry per revision of its file in campaign-v3's git history:
# the commit time and the file's Commit, Verdict and Date lines (each rewrote the file; 7 distinct commits).
HISTORY = [
    (
        1795545316,
        [
            "Commit: agent-campaign:7e83a5650b89890c7f9aa1ec322b41155c351f7d (quest/campaign-v3/evidenc",
            "Verdict: CHANGES",
            "Date: 2026-11-24",
        ],
    ),
    (
        1795582572,
        [
            "Commit: agent-campaign:6bf23e942ae413ccaf3fe0410c4868927fdb249b (quest/campaign-v3/evidenc",
            "Verdict: CHANGES",
            "Date: 2026-11-24",
        ],
    ),
    (
        1795598698,
        [
            "Commit: agent-campaign:5ab4c213d6c4b56c02a7abe39599572ee1363afb (quest/campaign-v3/evidenc",
            "Verdict: CHANGES",
            "Date: 2026-11-25",
        ],
    ),
    (
        1795604318,
        [
            "Commit: agent-campaign:ac6658f60f360c947c7adb72e6c3e29c943a28a1 (quest/campaign-v3/evidenc",
            "Verdict: CHANGES",
            "Date: 2026-11-25",
        ],
    ),
    (
        1795614615,
        [
            "Commit: agent-campaign:dd740ed0a6b1cba87cedee379519a8bed6f2b7cb (quest/campaign-v3/evidenc",
            "Verdict: CHANGES",
            "Date: 2026-11-25",
        ],
    ),
    (
        1795617357,
        [
            "Commit: agent-campaign:dd740ed0a6b1cba87cedee379519a8bed6f2b7cb (quest/campaign-v3/evidenc",
            "Verdict: CHANGES",
            "Date: 2026-11-25",
        ],
    ),
    (
        1796093961,
        [
            "Commit: agent-campaign:693c33981c6bff2e913aab9259ce3ec41a3a1e7b (quest/campaign-v3/evidenc",
            "Verdict: CHANGES",
            "Date: 2026-11-30",
        ],
    ),
    (
        1796094228,
        [
            "Commit: agent-campaign:693c33981c6bff2e913aab9259ce3ec41a3a1e7b (quest/campaign-v3/evidenc",
            "Verdict: CHANGES",
            "Date: 2026-11-30",
        ],
    ),
    (
        1796160748,
        [
            "Commit: agent-campaign:4504cdefa22fcb78ac4a8b1a18fbd7c1b13173ac (quest/campaign-v3/evidenc",
            "Verdict: APPROVE",
            "Date: 2026-12-01",
        ],
    ),
]
CRITERIA = "- A1 first: a test\n- A2 second: a test\n- A3 third: a test\n"


class Converge(CampaignCase):
    keep_criteria = True

    def quest_with_criteria(self, pid: str = "feat") -> Path:
        self.ok(self.home, "new", pid, "--title", pid, "--risk", "normal", "--check", "unit=python3 app.py")
        self.ok(self.home, "set", pid, "files=app.py", "lenses=correctness")
        brief = self.home / f".campaign/demo/quests/{pid}.md"
        text = brief.read_text()
        start = text.index("## Acceptance criteria")
        end = text.index("\n## ", start + 1)
        brief.write_text(f"{text[:start]}## Acceptance criteria\n\n{CRITERIA}{text[end:]}")
        self.git(self.home, "add", ".")
        self.git(self.home, "commit", "-q", "-m", "criteria")
        self.ok(self.home, "start", pid)
        wt = self.wt(pid)
        return wt

    def rounds(self, verdicts: list[str], pid: str = "feat", lens: str = "correctness", start: int = 0) -> None:
        for i, said in enumerate(verdicts, start):
            findings = (("F1", "yes", "defect"),) if said != "APPROVE" else ()
            self.review(pid, lens, said, commit=f"{i + 1:040x}", findings=findings)

    def open_item(self, pid: str = "feat") -> str:
        out = self.ok(self.home, "status", pid).out
        return out if f"converge {pid}:" in out else ""

    def refused(self, wt: Path, pid: str = "feat") -> None:
        """Every new round of PID is refused, naming the item and its three choices."""
        self.commit(wt, {"app.py": f"print({len(self.git(wt, 'log', '--oneline'))})\n"})
        for args in (
            ("job", "submit", "--quest", pid, "--for", "A1", "--", "true"),
            ("verify", pid),
            ("accept", pid, "correctness"),
        ):
            r = self.fails(self.home if args[0] != "job" else wt, *args, match=f"converge {pid}:")
            for choice in ("--ruling", "--split", "--extend"):
                self.assertIn(choice, r.text)

    def test_a1_the_round_budget_opens_on_a_budget_th_changes_only(self) -> None:
        self.quest_with_criteria()
        self.rounds(["CHANGES", "CHANGES"])
        self.assertEqual(self.open_item(), "")
        self.rounds(["CHANGES"], start=2)
        self.assertIn("converge feat: 3 correctness review rounds, the last CHANGES", self.open_item())
        todo = self.ok(self.home, "status").out
        self.assertIn("campaign converge feat", todo)

    def test_a1_a_budget_th_approve_opens_none(self) -> None:
        self.quest_with_criteria()
        self.rounds(["CHANGES", "CHANGES", "APPROVE"])
        self.assertEqual(self.open_item(), "")

    def test_a1_the_budget_is_configurable(self) -> None:
        self.quest_with_criteria()
        self.ok(self.home, "config", "round_budget=2")
        self.rounds(["REJECT", "CHANGES"])
        self.assertIn("converge feat: 2 correctness review rounds", self.open_item())

    def test_a1_evidence_rounds_open_it(self) -> None:
        wt = self.quest_with_criteria()
        self.ok(self.home, "config", "evidence_budget=2")
        for n in range(2):
            self.assertEqual(self.open_item(), "")
            self.commit(wt, {"app.py": f"print({n})\n"})
            self.ok(wt, "job", "submit", "--quest", "feat", "--for", "A1", "--", "true")
        self.assertIn("converge feat: 2 evidence rounds since its last decision", self.open_item())

    def test_a1_the_treadmill_opens_it(self) -> None:
        self.quest_with_criteria()
        tool = campaign_module()
        with mock.patch.dict(os.environ, self.env, clear=True):
            c = tool.Campaign(self.home, "demo")
            self.assertEqual(tool.reviews.converge_open(c, "feat", []), "")
            with mock.patch.object(tool.status, "treadmill", return_value="barren"):
                self.assertIn(
                    "converge feat: its evidence rounds are barren", tool.reviews.converge_open(c, "feat", [])
                )

    def test_a2_an_open_item_refuses_new_rounds(self) -> None:
        wt = self.quest_with_criteria()
        first = self.submit(wt, "--quest", "feat", "--for", "A1", "--", "true")
        self.ok(self.home, "wait", first)
        self.rounds(["CHANGES", "CHANGES", "CHANGES"])
        self.refused(wt)
        # a rerun at the new head, and a --for job at the head that already has a round, are the two edges
        self.fails(wt, "job", "rerun", first, match="converge feat:")
        self.ok(
            wt,
            "job",
            "submit",
            "--quest",
            "feat",
            "--for",
            "A1",
            "--commit",
            self.git(wt, "rev-parse", "HEAD~1"),
            "--",
            "true",
        )

    def test_a3_a_ruling_resets_only_after_a_later_design_approve(self) -> None:
        wt = self.quest_with_criteria()
        self.rounds(["CHANGES"] * 3)
        self.ok(self.home, "converge", "feat", "--ruling", "one root accessor")
        self.assertIn("Decisions", (self.home / ".campaign/demo/quests/feat.md").read_text())
        self.assertIn("one root accessor", (self.home / ".campaign/demo/quests/feat.md").read_text())
        self.assertIn("one root accessor", json.dumps(self.state()["converge"]["feat"]))
        self.assertIn("waits for a design-lens APPROVE", self.open_item())
        self.rounds(["APPROVE"], lens="design")  # a design approval that is before the ruling does not count
        self.assertEqual(self.open_item(), "")  # the design review written now is after the ruling
        self.rounds(["CHANGES", "CHANGES"], start=10)
        self.assertEqual(self.open_item(), "", "the count restarted")
        self.rounds(["CHANGES"], start=12)
        self.assertIn("converge feat: 3 correctness review rounds", self.open_item())
        self.assertTrue(wt.exists())

    def test_a3_a_ruling_stays_shut_before_its_design_approve(self) -> None:
        self.quest_with_criteria()
        self.rounds(["CHANGES"] * 3)
        self.rounds(["CHANGES"], lens="design")
        self.ok(self.home, "converge", "feat", "--ruling", "root accessor")
        self.assertIn("waits for a design-lens APPROVE", self.open_item())
        self.rounds(["CHANGES"], lens="design", start=5)
        self.assertIn("waits for a design-lens APPROVE", self.open_item())

    def test_a3_extend_needs_an_owner_decision_row(self) -> None:
        self.quest_with_criteria()
        self.rounds(["CHANGES"] * 3)
        self.fails(self.home, "converge", "feat", "--extend", "2", "--reason", "more time", match="PLAN.md")
        plan = self.home / ".campaign/demo/PLAN.md"
        table = "| ID | Date | Decision | By | Why |\n|---|---|---|---|---|\n"
        plan.write_text(
            plan.read_text().replace(table, f"{table}| D9 | 2026-12-14 | two more rounds for feat | owner | close |\n")
        )
        self.fails(self.home, "converge", "feat", "--extend", "2", "--reason", "D8", match="PLAN.md")
        self.ok(self.home, "converge", "feat", "--extend", "2", "--reason", "D9: owner")
        self.assertEqual(self.open_item(), "")
        self.rounds(["CHANGES"], start=3)
        self.assertEqual(self.open_item(), "")
        self.rounds(["CHANGES"], start=4)
        self.assertIn("2 correctness review rounds", self.open_item())

    def test_a3_split_moves_the_named_criteria(self) -> None:
        self.quest_with_criteria()
        self.rounds(["CHANGES"] * 3)
        self.fails(self.home, "converge", "feat", "--split", "feat-rest", match="--criteria")
        self.fails(
            self.home, "converge", "feat", "--split", "feat-rest", "--criteria", "A1,A2,A3", match="every criterion"
        )
        self.ok(self.home, "converge", "feat", "--split", "feat-rest", "--criteria", "A2,A3")
        old = (self.home / ".campaign/demo/quests/feat.md").read_text()
        new = (self.home / ".campaign/demo/quests/feat-rest.md").read_text()
        self.assertIn("- A1 first", old)
        self.assertNotIn("- A2 second", old)
        self.assertIn("- A2 second", new)
        self.assertIn("- A3 third", new)
        self.assertNotIn("- A1 first", new)
        self.assertEqual(self.quest("feat-rest")["status"], "planned")
        self.assertIn("split A2, A3 into feat-rest", json.dumps(self.state()["converge"]["feat"]))
        self.assertEqual(self.open_item(), "")

    def test_a3_no_open_item_no_decision(self) -> None:
        self.quest_with_criteria()
        self.fails(self.home, "converge", "feat", "--ruling", "x", match="no open converge item")

    def test_a4_rewritten_review_files_still_count_every_round(self) -> None:
        self.quest_with_criteria()
        folder = self.home / ".campaign/demo/reviews"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "feat-correctness.md"
        for i, (at, head) in enumerate(HISTORY):
            path.write_text(
                "# feat review: correctness\n\n" + "\n".join(head) + "\n\n## Findings\n\n"
                "| ID | Blocking | Kind | Finding | Evidence | Fix |\n|---|---|---|---|---|---|\n"
                + ("| F1 | yes | defect | f | p | f |\n" if "CHANGES" in "".join(head) else "")
            )
            self.git(self.home, "add", ".")
            env = self.env
            self.env = {**env, "GIT_COMMITTER_DATE": f"@{at} +0000", "GIT_AUTHOR_DATE": f"@{at} +0000"}
            try:
                self.git(self.home, "commit", "-q", "--allow-empty", "-m", f"review round {i}")
            finally:
                self.env = env
        self.assertEqual(path.read_text().count("Commit:"), 1)  # the file holds the last round alone
        tool = campaign_module()
        with mock.patch.dict(os.environ, self.env, clear=True):
            c = tool.Campaign(self.home, "demo")
            said = tool.reviews.review_history(c, "feat", "correctness")
        self.assertEqual(said, ["CHANGES"] * 6 + ["APPROVE"])
