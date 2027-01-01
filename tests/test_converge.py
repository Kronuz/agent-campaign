"""Review rounds converge: the round budget, the evidence budget and the treadmill open a converge item
that stops the quest's new rounds until `campaign converge` records a ruling, a split or an extension."""

from __future__ import annotations

import contextlib
import json
import os
import time
from collections.abc import Iterator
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

    def quest_with_criteria(self, pid: str = "feat", files: str = "app.py") -> Path:
        self.ok(self.home, "new", pid, "--title", pid, "--risk", "normal", "--check", "unit=python3 app.py")
        self.ok(self.home, "set", pid, f"files={files}", "lenses=correctness")
        brief = self.records / f".campaign/demo/quests/{pid}.md"
        text = brief.read_text()
        start = text.index("## Acceptance criteria")
        end = text.index("\n## ", start + 1)
        brief.write_text(f"{text[:start]}## Acceptance criteria\n\n{CRITERIA}{text[end:]}")
        self.git(self.records, "add", ".")
        self.git(self.records, "commit", "-q", "-m", "criteria")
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
        ):
            r = self.fails(self.home if args[0] != "job" else wt, *args, match=f"converge {pid}:")
            for choice in ("--ruling", "--split", "--extend"):
                self.assertIn(choice, r.text)

    @contextlib.contextmanager
    def dated(self, when: int) -> Iterator[None]:
        """Git commits made inside are dated at WHEN (epoch seconds)."""
        env = self.env
        self.env = {**env, "GIT_COMMITTER_DATE": f"@{when} +0000", "GIT_AUTHOR_DATE": f"@{when} +0000"}
        try:
            yield
        finally:
            self.env = env

    def architecture(self, text: str, when: int = 0, commit: bool = True) -> str:
        """Writes reviews/feat-architecture.md and commits it (dated WHEN when given); returns HEAD."""
        path = self.records / ".campaign/demo/reviews/feat-architecture.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        if commit:
            self.git(self.records, "add", str(path))
            with self.dated(when) if when else contextlib.nullcontext():
                self.git(self.records, "commit", "-qm", "architecture review")
        return self.git(self.records, "rev-parse", "HEAD")

    def undecidable(self) -> None:
        """Each of the three converge choices is refused for the missing architecture review."""
        for args in (
            ("--ruling", "x"),
            ("--split", "feat-rest", "--criteria", "A2"),
            ("--extend", "1", "--reason", "D9"),
        ):
            self.fails(self.home, "converge", "feat", *args, match="feat-architecture.md")

    def mutant(self, wt: Path, of: str) -> str:
        """A commit off every branch whose first parent is OF (its tree is OF's parent's: the change reverted)."""
        return self.git(wt, "commit-tree", f"{of}~1^{{tree}}", "-p", of, "-m", "mutant")

    def submit_for(self, commit: str, *extra: str) -> list[str]:
        """A `--for A1` submission at COMMIT."""
        return ["job", "submit", "--quest", "feat", "--for", "A1", *extra, "--commit", commit, "--", "true"]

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
        self.assertIn("2 evidence rounds", self.open_item(), "open at the budget-th round, no +1")
        self.commit(wt, {"app.py": "print(9)\n"})  # the next round is refused
        self.fails(wt, "job", "submit", "--quest", "feat", "--for", "A1", "--", "true", match="2 evidence rounds")
        self.ok(self.home, "converge", "feat", "--ruling", "one root accessor")  # and decidable

    def test_a1_the_treadmill_opens_it(self) -> None:
        self.quest_with_criteria()
        tool = campaign_module()
        with mock.patch.dict(os.environ, self.env, clear=True):
            c = tool.Campaign(self.records, "demo")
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
        self.assertIn("Decisions", (self.records / ".campaign/demo/quests/feat.md").read_text())
        self.assertIn("one root accessor", (self.records / ".campaign/demo/quests/feat.md").read_text())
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
        plan = self.records / ".campaign/demo/PLAN.md"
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
        old = (self.records / ".campaign/demo/quests/feat.md").read_text()
        new = (self.records / ".campaign/demo/quests/feat-rest.md").read_text()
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
        folder = self.records / ".campaign/demo/reviews"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "feat-correctness.md"
        for i, (at, head) in enumerate(HISTORY):
            path.write_text(
                "# feat review: correctness\n\n" + "\n".join(head) + "\n\n## Findings\n\n"
                "| ID | Blocking | Kind | Finding | Evidence | Fix |\n|---|---|---|---|---|---|\n"
                + ("| F1 | yes | defect | f | p | f |\n" if "CHANGES" in "".join(head) else "")
            )
            self.git(self.records, "add", ".")
            env = self.env
            self.env = {**env, "GIT_COMMITTER_DATE": f"@{at} +0000", "GIT_AUTHOR_DATE": f"@{at} +0000"}
            try:
                self.git(self.records, "commit", "-q", "--allow-empty", "-m", f"review round {i}")
            finally:
                self.env = env
        self.assertEqual(path.read_text().count("Commit:"), 1)  # the file holds the last round alone
        tool = campaign_module()
        with mock.patch.dict(os.environ, self.env, clear=True):
            c = tool.Campaign(self.records, "demo")
            said = tool.reviews.review_history(c, "feat", "correctness")
        self.assertEqual(said, ["CHANGES"] * 6 + ["APPROVE"])

    # --- fix round 1: the gate's commit, a round counted once, a decision's budget, split's section

    def history(self, lens: str, pid: str = "feat") -> list[str]:
        tool = campaign_module()
        with mock.patch.dict(os.environ, self.env, clear=True):
            return tool.reviews.review_history(tool.Campaign(self.records, "demo"), pid, lens)

    def test_f1_a_task_head_is_gated_too(self) -> None:
        wt = self.quest_with_criteria()
        first = self.submit(wt, "--quest", "feat", "--for", "A1", "--", "true")
        self.ok(self.home, "wait", first)
        self.ok(self.home, "start", "feat", "--task", "lib", "--files", "app.py")
        task = self.wt("feat--lib")
        self.rounds(["CHANGES"] * 3)
        self.assertIn("converge feat:", self.open_item())
        self.commit(task, {"app.py": "print('task')\n"})
        self.fails(
            task,
            "job",
            "submit",
            "--quest",
            "feat",
            "--task",
            "lib",
            "--for",
            "A1",
            "--",
            "true",
            match="converge feat:",
        )

    def test_f1_a_relative_commit_is_judged_where_the_job_runs(self) -> None:
        wt = self.quest_with_criteria()
        first = self.submit(wt, "--quest", "feat", "--for", "A1", "--", "true")
        self.ok(self.home, "wait", first)
        self.rounds(["CHANGES"] * 3)
        self.commit(wt, {"app.py": "print('new')\n"})
        self.fails(
            wt,
            "job",
            "submit",
            "--quest",
            "feat",
            "--for",
            "A1",
            "--commit",
            "HEAD",
            "--",
            "true",
            match="converge feat:",
        )
        # HEAD~1 of the worktree is the head that has its round
        self.ok(wt, "job", "submit", "--quest", "feat", "--for", "A1", "--commit", "HEAD~1", "--", "true")

    def test_f2_a_ruling_s_design_approve_at_an_already_reviewed_head_counts(self) -> None:
        self.quest_with_criteria()
        self.ok(self.home, "set", "feat", "lenses=correctness,design")
        self.rounds(["CHANGES"] * 3)
        self.review("feat", "design", "CHANGES", commit=f"{3:040x}", findings=(("D1", "yes", "defect"),))
        self.ok(self.home, "converge", "feat", "--ruling", "one root accessor")
        self.assertIn("waits for a design-lens APPROVE", self.open_item())
        self.review("feat", "design", "APPROVE", commit=f"{3:040x}")  # the head has not moved: the gate froze it
        self.assertEqual(self.open_item(), "")

    def test_f2_a_short_and_a_full_sha_are_one_round_in_any_order(self) -> None:
        full = f"{7:040x}"
        for n, order in enumerate(((full[:12], full, full[:9]), (full, full[:12]), (full[:9], full[:12], full))):
            pid = f"feat{n}"
            self.quest_with_criteria(pid, files=f"f{n}.py")
            for sha in order:
                self.review(pid, "correctness", "CHANGES", commit=sha, findings=(("F1", "yes", "defect"),))
            self.assertEqual(self.history("correctness", pid), ["CHANGES"], order)

    def test_f2_a_resolvable_value_is_keyed_by_its_full_sha(self) -> None:
        wt = self.quest_with_criteria()
        head = self.git(wt, "rev-parse", "HEAD").strip()
        for sha in (head[:7], head):
            self.review("feat", "correctness", "CHANGES", commit=sha, findings=(("F1", "yes", "defect"),))
        self.assertEqual(self.history("correctness"), ["CHANGES"])

    def test_f2_commitless_rounds_appended_are_positions(self) -> None:
        self.quest_with_criteria()
        path = self.records / ".campaign/demo/reviews/feat-design.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        rnd = "## Round {n}\n\nVerdict: CHANGES\n\n## Findings\n\n| ID | Blocking | Kind |\n|---|---|---|\n| D{n} | yes | defect |\n\n"
        path.write_text("# feat review: design\n\n" + "".join(rnd.format(n=n) for n in (1, 2, 3)))
        self.git(self.records, "add", ".")
        self.git(self.records, "commit", "-qm", "three design rounds")
        self.assertEqual(self.history("design"), ["CHANGES"] * 3)

    def test_a2_accept_is_never_refused_by_an_open_item(self) -> None:
        self.quest_with_criteria()
        self.rounds(["CHANGES"] * 3)
        self.assertIn("converge feat:", self.open_item())
        self.assertNotIn("converge feat:", self.run_cli(self.home, "accept", "feat", "correctness").text)

    def test_f4_a_refused_evidence_round_can_be_decided(self) -> None:
        wt = self.quest_with_criteria()
        self.ok(self.home, "config", "evidence_budget=2")
        for n in range(2):
            self.commit(wt, {"app.py": f"print({n})\n"})
            self.ok(wt, "job", "submit", "--quest", "feat", "--for", "A1", "--", "true")
        self.assertIn("converge feat:", self.ok(self.home, "status", "feat").out)
        self.assertIn("converge feat:", self.ok(wt, "brief").out)
        self.commit(wt, {"app.py": "print(9)\n"})
        self.fails(wt, "job", "submit", "--quest", "feat", "--for", "A1", "--", "true", match="2 evidence rounds")
        self.ok(self.home, "converge", "feat", "--ruling", "one root accessor")

    def test_f2_a_commitless_round_rewritten_is_one_round(self) -> None:
        self.quest_with_criteria()
        path = self.records / ".campaign/demo/reviews/feat-design.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        for n in range(3):
            path.write_text(
                "# feat review: design\n\nVerdict: CHANGES\n\n## Findings\n\n| ID | Blocking | Kind |\n"
                f"|---|---|---|\n| D1 | yes | defect{' ' * n} |\n"
            )
            self.git(self.records, "add", ".")
            self.git(self.records, "commit", "-qm", f"rev {n}")
        self.assertEqual(self.history("design"), ["CHANGES"])

    def test_f2_a_ruling_adding_design_counts_from_its_own_history(self) -> None:
        self.quest_with_criteria()
        self.rounds(["CHANGES"] * 3)
        self.rounds(["CHANGES"] * 2, lens="design", start=20)
        self.ok(self.home, "converge", "feat", "--ruling", "root accessor")
        self.assertEqual(self.state()["converge"]["feat"]["base"]["design"], 2)

    def test_f3_an_extend_of_one_round_can_land_that_round(self) -> None:
        wt = self.quest_with_criteria()
        self.rounds(["CHANGES"] * 3)
        plan = self.records / ".campaign/demo/PLAN.md"
        table = "| ID | Date | Decision | By | Why |\n|---|---|---|---|---|\n"
        plan.write_text(plan.read_text().replace(table, f"{table}| D9 | 2026-12-14 | one more round | owner | x |\n"))
        self.git(self.records, "commit", "-qam", "plan")
        self.ok(self.home, "converge", "feat", "--extend", "1", "--reason", "D9")
        self.assertEqual(self.open_item(), "")
        head = self.commit(wt, {"app.py": "print('fixed')\n"})
        jid = self.submit(wt, "--quest", "feat", "--for", "A1", "--", "true")
        self.ok(self.home, "wait", jid)
        self.review("feat", "correctness", "APPROVE", commit=head)
        self.assertEqual(self.open_item(), "", "the extended round's own evidence reopened the item")

    def test_n7_split_moves_only_the_criteria_bullets(self) -> None:
        self.quest_with_criteria()
        brief = self.records / ".campaign/demo/quests/feat.md"
        brief.write_text(
            brief.read_text().replace("## Acceptance criteria\n\n", "## Acceptance criteria\n\n\n\n").rstrip()
            + "\n\n## Tasks\n\n- A2 a task bullet\n"
        )
        self.git(self.records, "commit", "-qam", "tasks")
        self.rounds(["CHANGES"] * 3)
        self.ok(self.home, "converge", "feat", "--split", "feat-rest", "--criteria", "A2")
        old = brief.read_text()
        new = (self.records / ".campaign/demo/quests/feat-rest.md").read_text()
        self.assertIn("- A2 a task bullet", old)
        self.assertNotIn("- A2 second", old)
        self.assertIn("- A2 second: a test\n", new)
        self.assertNotIn("a task bullet", new)

    def test_f6_a_template_round_one_counts_before_appended_rounds(self) -> None:
        """A round 1 written from the template (no heading, no commit) and rounds 2 and 3 appended under
        `## Round N` in later commits count three rounds; rewritten in place, one stays one."""
        round1 = (
            "# feat review: design\n\nVerdict: CHANGES\n\n## Findings\n\n| ID | Blocking |\n|---|---|\n| D1 | yes |\n\n"
        )
        later = "## Round {n}\n\nVerdict: CHANGES\n\n## Findings\n\n| ID | Blocking |\n|---|---|\n| D{n} | yes |\n\n"
        path = self.records / ".campaign/demo/reviews/feat-design.md"
        path.parent.mkdir(parents=True, exist_ok=True)

        def revise(texts: list[str]) -> None:
            for n, text in enumerate(texts):
                path.write_text(text)
                self.git(self.records, "add", ".")
                self.git(self.records, "commit", "-qm", f"design revision {n}")

        self.quest_with_criteria()
        revise([round1, round1.replace("Verdict: CHANGES", "Verdict: REJECT")])
        self.assertEqual(self.history("design"), ["REJECT"])
        revise([round1 + later.format(n=2), round1 + later.format(n=2) + later.format(n=3)])
        self.assertEqual(self.history("design"), ["CHANGES"] * 3)  # round 1 rewritten back to CHANGES

    def test_a1_a_repeat_converge_needs_an_architecture_review_committed_after_it_opened(self) -> None:
        self.quest_with_criteria()
        self.rounds(["CHANGES"] * 3)
        self.assertNotIn("A repeat", self.open_item())
        self.ok(self.home, "converge", "feat", "--ruling", "one root accessor")  # the first keeps today's options
        self.assertNotIn("architecture", self.state()["converge"]["feat"]["decisions"][0])
        self.rounds(["APPROVE"], lens="design")
        self.rounds(["CHANGES"] * 3, start=10)
        item = self.open_item()
        self.assertIn("A repeat", item)
        self.assertIn("feat-architecture.md", item)
        self.undecidable()
        review = ".campaign/demo/reviews/feat-correctness.md"
        opened = int(self.git(self.records, "log", "-1", "--format=%ct", "--", review))
        self.architecture("# Architecture\n\nVerdict: split the mode\n", when=opened - 100)
        self.undecidable()  # committed before the item opened
        self.architecture("# Architecture\n\nNo verdict yet.\n")
        self.undecidable()  # no Verdict line
        self.architecture("# Architecture\n\nVerdict: delete the closed mode\n", commit=False)
        self.undecidable()  # not committed
        cited = self.architecture("# Architecture\n\nVerdict: delete the closed mode\n")
        self.ok(self.home, "converge", "feat", "--ruling", "delete the closed mode")
        self.assertEqual(self.state()["converge"]["feat"]["decisions"][-1]["architecture"], cited)

    def test_a1_a_second_ruling_before_its_design_approve_is_a_repeat(self) -> None:
        self.quest_with_criteria()
        self.rounds(["CHANGES"] * 3)
        self.ok(self.home, "converge", "feat", "--ruling", "one root accessor")
        self.assertIn("waits for a design-lens APPROVE", self.open_item())
        self.undecidable()
        cited = self.architecture("# Architecture\n\nVerdict: revert round 95\n")
        self.ok(self.home, "converge", "feat", "--ruling", "revert round 95")
        self.assertEqual(self.state()["converge"]["feat"]["decisions"][-1]["architecture"], cited)

    def test_a2_the_opened_head_and_its_mutant_are_evidence_a_later_commit_is_not(self) -> None:
        wt = self.quest_with_criteria()
        with self.dated(int(time.time()) - 60):
            head = self.commit(wt, {"app.py": "print('written')\n"})
        self.rounds(["CHANGES"] * 3)
        self.assertIn("converge feat:", self.open_item())
        self.ok(wt, *self.submit_for(self.mutant(wt, head), "--fails-without"))
        self.ok(wt, *self.submit_for(head))
        later = self.commit(wt, {"app.py": "print('new')\n"})  # on the quest branch, after it opened
        self.fails(wt, *self.submit_for(later), match="converge feat:")
        self.fails(wt, *self.submit_for(self.mutant(wt, later), "--fails-without"), match="converge feat:")
        self.fails(self.home, "verify", "feat", match="converge feat:")

    def test_a2_a_task_commit_on_the_opened_head_is_a_new_round(self) -> None:
        wt = self.quest_with_criteria()
        with self.dated(int(time.time()) - 60):
            head = self.commit(wt, {"app.py": "print('written')\n"})
        self.ok(self.home, "start", "feat", "--task", "lib", "--files", "app.py")
        self.rounds(["CHANGES"] * 3)
        self.git(self.wt("feat--lib"), "reset", "-q", "--soft", head)  # the task's commit sits on the head
        task = self.commit(self.wt("feat--lib"), {"app.py": "print('task')\n"})
        self.assertEqual(self.git(wt, "rev-parse", f"{task}^1"), head)
        self.fails(wt, *self.submit_for(task, "--fails-without"), match="converge feat:")  # a mutant's shape

    def test_a2_an_evidence_opened_item_admits_its_round_s_mutant(self) -> None:
        wt = self.quest_with_criteria()
        self.ok(self.home, "config", "evidence_budget=2")
        for n in range(2):
            with self.dated(int(time.time()) - 60 + n):
                head = self.commit(wt, {"app.py": f"print({n})\n"})
            self.ok(wt, "job", "submit", "--quest", "feat", "--for", "A1", "--", "true")
        self.assertIn("2 evidence rounds", self.open_item())
        self.ok(wt, *self.submit_for(self.mutant(wt, head), "--fails-without"))

    def test_a2_a_ruling_s_open_item_admits_the_mutant_of_its_head(self) -> None:
        wt = self.quest_with_criteria()
        with self.dated(int(time.time()) - 60):
            head = self.commit(wt, {"app.py": "print('written')\n"})
        self.rounds(["CHANGES"] * 3)
        self.ok(self.home, "converge", "feat", "--ruling", "one root accessor")
        self.assertIn("waits for a design-lens APPROVE", self.open_item())
        self.ok(wt, *self.submit_for(self.mutant(wt, head), "--fails-without"))

    def test_a5_a_ruling_admits_evidence_and_holds_accept_design_and_land(self) -> None:
        wt = self.quest_with_criteria()
        first = self.submit(wt, "--quest", "feat", "--for", "A1", "--", "true")
        self.ok(self.home, "wait", first)
        self.rounds(["CHANGES"] * 3)
        self.ok(self.home, "converge", "feat", "--ruling", "one root accessor")
        self.rounds(["CHANGES"], lens="design", start=5)  # the ruling's design review asks for a fix
        self.assertIn("waits for a design-lens APPROVE", self.open_item())
        fixed = self.commit(wt, {"app.py": "print('fixed')\n"})  # the fix, a new commit after the ruling
        confirm = self.submit(wt, *self.submit_for(fixed)[2:])
        self.ok(wt, *self.submit_for(self.mutant(wt, fixed), "--fails-without"))
        self.ok(wt, "job", "rerun", first)
        self.ok(self.home, "verify", "feat")
        self.ok(self.home, "wait", confirm)
        waits = "waits for a design-lens APPROVE"
        self.fails(self.home, "accept", "feat", "design", "--confirm", f"F1={confirm}", match=waits)
        self.assertIn(waits, self.fails(self.home, "land", "feat").text)
        self.rounds(["APPROVE"], lens="design", start=6)
        self.assertEqual(self.open_item(), "")
        self.assertNotIn(waits, self.run_cli(self.home, "land", "feat").text)
        self.ok(self.home, "accept", "feat", "design")

    def new_code(self, wt: Path, on: str) -> str:
        """A commit off every branch whose first parent is ON, with new code (not a revert)."""
        (wt / "app.py").write_text("print('new fix, written after the item opened')\n")
        self.git(wt, "add", "app.py")
        tree = self.git(wt, "write-tree")
        self.git(wt, "checkout", "-q", "HEAD", "--", "app.py")
        return self.git(wt, "commit-tree", tree, "-p", on, "-m", "new code")

    def opened_on_head(self) -> tuple[Path, str]:
        """A quest whose correctness review item opened at a head committed before it."""
        wt = self.quest_with_criteria()
        with self.dated(int(time.time()) - 60):
            head = self.commit(wt, {"app.py": "print('written')\n"})
        self.rounds(["CHANGES"] * 3)
        self.assertIn("converge feat:", self.open_item())
        return wt, head

    def test_f1_a_plain_job_at_new_code_on_the_opened_head_is_refused(self) -> None:
        wt, head = self.opened_on_head()
        fix = self.new_code(wt, head)
        self.fails(wt, *self.submit_for(fix), match="converge feat:")
        self.ok(wt, *self.submit_for(fix, "--fails-without"))  # a mutant's shape: only a fails-without runs

    def test_f1_a_fails_without_job_gives_its_commit_no_round(self) -> None:
        wt, head = self.opened_on_head()
        fix = self.new_code(wt, head)
        self.ok(wt, *self.submit_for(fix, "--fails-without"))
        self.git(wt, "merge", "-q", "--ff-only", fix)  # the quest branch moves onto it
        self.fails(wt, *self.submit_for(fix), match="converge feat:")
        self.fails(self.home, "verify", "feat", match="converge feat:")

    def test_f1_a_rerun_keeps_its_job_s_kind_at_a_mutant(self) -> None:
        wt, head = self.opened_on_head()
        mutant = self.mutant(wt, head)
        proof = self.submit(wt, *self.submit_for(mutant, "--fails-without")[2:])
        plain = self.submit(wt, *self.submit_for(head)[2:])
        self.run_cli(self.home, "wait", proof, plain)  # `true` fails as a fails-without proof: ended is enough
        self.fails(wt, "job", "rerun", plain, "--commit", mutant, match="converge feat:")
        self.ok(wt, "job", "rerun", proof, "--commit", mutant)

    def test_f2_extend_records_the_architecture_commit_not_plan_ids(self) -> None:
        self.quest_with_criteria()
        plan = self.records / ".campaign/demo/PLAN.md"
        table = "| ID | Date | Decision | By | Why |\n|---|---|---|---|---|\n"
        plan.write_text(plan.read_text().replace(table, f"{table}| D9 | 2026-12-14 | more rounds | owner | close |\n"))
        self.git(self.records, "add", ".")
        self.git(self.records, "commit", "-qm", "plan")
        self.rounds(["CHANGES"] * 3)
        self.ok(self.home, "converge", "feat", "--extend", "1", "--reason", "D9")
        self.assertNotIn("architecture", self.state()["converge"]["feat"]["decisions"][0])
        self.rounds(["CHANGES"], start=3)
        self.assertIn("A repeat", self.open_item())
        cited = self.architecture("# Architecture\n\nVerdict: split\n")
        self.ok(self.home, "converge", "feat", "--extend", "1", "--reason", "D9")
        self.assertEqual(self.state()["converge"]["feat"]["decisions"][-1]["architecture"], cited)

    def evidence_opened(self, head_date: int) -> tuple[Path, str]:
        """A quest whose item opened at its second evidence round, that round's head dated HEAD_DATE."""
        wt = self.quest_with_criteria()
        self.ok(self.home, "config", "evidence_budget=2")
        with self.dated(int(time.time()) - 60):
            self.commit(wt, {"app.py": "print(0)\n"})
        self.ok(wt, "job", "submit", "--quest", "feat", "--for", "A1", "--", "true")
        with self.dated(head_date):
            head = self.commit(wt, {"app.py": "print(1)\n"})
        self.ok(wt, "job", "submit", "--quest", "feat", "--for", "A1", "--", "true")
        self.assertIn("2 evidence rounds", self.open_item())
        return wt, head

    def test_f3_a_round_s_head_dated_after_its_round_is_the_opened_head(self) -> None:
        # a head committed in its round's second, or on a clock ahead, is still the round's own commit
        wt, head = self.evidence_opened(int(time.time()) + 3600)
        self.ok(wt, *self.submit_for(self.mutant(wt, head), "--fails-without"))

    def test_n4_a_commit_dated_before_the_opening_is_still_after_it(self) -> None:
        wt, _ = self.evidence_opened(int(time.time()) - 30)
        with self.dated(int(time.time()) - 3600):  # a back-dated commit made after the item opened
            later = self.commit(wt, {"app.py": "print('later')\n"})
        self.fails(wt, *self.submit_for(later), match="converge feat:")

    def test_n1_a_placeholder_verdict_is_no_verdict(self) -> None:
        self.quest_with_criteria()
        self.rounds(["CHANGES"] * 3)
        self.ok(self.home, "converge", "feat", "--ruling", "one root accessor")
        template = (Path(__file__).resolve().parent.parent / "templates/architecture.md").read_text()
        self.assertIn("Verdict: <", template)
        self.architecture(template)
        self.undecidable()
        cited = self.architecture(template.replace("Verdict: <", "Verdict: revert round 95 <"))
        self.ok(self.home, "converge", "feat", "--ruling", "revert round 95")
        self.assertEqual(self.state()["converge"]["feat"]["decisions"][-1]["architecture"], cited)

    def test_n2_status_names_the_gate_s_cause_beside_a_waiting_ruling(self) -> None:
        wt = self.quest_with_criteria()
        self.rounds(["CHANGES"] * 3)
        self.ok(self.home, "converge", "feat", "--ruling", "one root accessor")
        self.ok(self.home, "config", "evidence_budget=2")
        for n in range(2):
            self.commit(wt, {"app.py": f"print({n})\n"})
            self.ok(wt, "job", "submit", "--quest", "feat", "--for", "A1", "--", "true")
        item = self.open_item()
        self.assertIn("waits for a design-lens APPROVE", item)
        self.assertIn("2 evidence rounds since its last decision (new rounds refused)", item)
        self.assertNotIn("jobs run", item)
        self.commit(wt, {"app.py": "print(9)\n"})
        self.fails(wt, "job", "submit", "--quest", "feat", "--for", "A1", "--", "true", match="2 evidence rounds")

    def ruled_with_a_held_job(self) -> tuple[Path, Path, str]:
        """A ruled quest whose round is at its head, with its job running until the file `go` exists:
        (worktree, go, job id). `gate.py PATH` waits on PATH instead."""
        wt = self.quest_with_criteria(files="app.py,gate.py")
        go = self.root / "go"
        gate = (
            "import os, sys, time\n"
            f"path = sys.argv[1] if len(sys.argv) > 1 else {str(go)!r}\n"
            "for _ in range(600):\n    if os.path.exists(path):\n        break\n    time.sleep(0.1)\n"
        )
        self.commit(wt, {"gate.py": gate})
        self.rounds(["CHANGES"] * 3)
        self.ok(self.home, "converge", "feat", "--ruling", "one root accessor")
        self.round_ended(wt, "feat")
        return wt, go, self.submit(wt, "--quest", "feat", "--for", "A1", "--", "python3 gate.py")

    def todo_mails(self) -> list[dict[str, str]]:
        found = (self.records_git(self.home) / "campaign-mail").rglob("msg-*.json")
        return sorted((json.loads(f.read_text()) for f in found), key=lambda m: int(m["id"].partition("-")[2]))

    def mail_todo(self, now: float) -> bool:
        tool = campaign_module()
        with mock.patch.dict(os.environ, self.env, clear=True):
            return tool.todo.mail_todo(tool.find_campaign(self.home), tool.all_jobs(), now, "w")

    def test_a1_a_ruling_s_wait_neither_mails_nor_wakes_until_its_jobs_end_then_asks_once(self) -> None:
        _, go, jid = self.ruled_with_a_held_job()
        self.assertIn("converge feat: its ruling waits for a design-lens APPROVE reviewed after it", self.open_item())
        self.assertFalse(self.mail_todo(0.0), "a status while its jobs run, not a to-do")
        self.assertEqual(self.todo_mails(), [])
        r = self.run_cli(self.home, "wait", "--commits", "--timeout", "2")  # the lead's wait
        self.assertIn("woken by: timeout after 2s (no new to-do)", r.out, f"nor wakes the lead:\n{r.text}")
        go.touch()
        self.ok(self.home, "wait", jid, "--timeout", "60")
        self.assertTrue(self.mail_todo(1.0))
        self.mail_todo(2.0)
        mails = self.todo_mails()
        self.assertEqual(len(mails), 1, mails)
        self.assertIn("todo: review feat (its ruling waits for a design-lens APPROVE", mails[0]["text"])
        self.assertIn("launch its design review", mails[0]["text"])

    def test_a2_a_closed_to_do_is_not_posted_again_when_only_a_waiter_ended(self) -> None:
        wt, go, jid = self.ruled_with_a_held_job()
        go2 = self.root / "go2"
        other = self.submit(wt, "--", f"python3 gate.py {go2}")  # a waiter of no quest: no round of feat
        journal = self.record_path(wt, ".campaign/demo/journal/feat.md")
        text = journal.read_text().replace(
            "State: ready for review at", f"State: waiting on jobs {jid} {other}; ready at"
        )
        self.commit(wt, {".campaign/demo/journal/feat.md": text})
        go.touch()
        self.ok(self.home, "wait", jid, "--timeout", "60")
        self.assertTrue(self.mail_todo(0.0))
        (first,) = self.todo_mails()
        self.ok(self.home, "message", ":", "--close", first["id"], "--reason", "the design review is launched")
        go2.touch()  # its waiter ends: the close's stamp no longer holds, its status and heads do
        self.ok(self.home, "wait", other, "--timeout", "60")
        self.mail_todo(3600.0)  # past the repeat interval
        self.assertEqual([m for m in self.todo_mails() if m["id"] != first["id"]], [], "the same ask, closed")

    def test_f1_a_launched_design_review_is_not_asked_for_again(self) -> None:
        _, go, jid = self.ruled_with_a_held_job()
        go.touch()
        self.ok(self.home, "wait", jid, "--timeout", "60")
        self.assertTrue(self.mail_todo(0.0))
        self.ok(self.home, "set", "feat", "status=review")  # the lead runs the to-do's own command
        self.mail_todo(3600.0)
        self.mail_todo(7200.0)
        self.assertEqual(len(self.todo_mails()), 1, "a launched design review is asked for again")

    def test_f1_a_ruling_without_a_round_at_its_head_is_a_status(self) -> None:
        wt = self.quest_with_criteria()
        self.rounds(["CHANGES"] * 3)
        self.ok(self.home, "converge", "feat", "--ruling", "one root accessor")
        self.assertFalse(self.mail_todo(0.0), "no round for the ruling yet: nothing to review")
        self.assertIn("its design review waits on a round at its head", self.ok(self.home, "status").out)
        self.round_ended(wt, "feat")
        jid = self.submit(wt, "--quest", "feat", "--for", "A1", "--", "true")
        self.ok(self.home, "wait", jid, "--timeout", "60")
        self.assertTrue(self.mail_todo(1.0), "its round ended: the design review to-do")

    def test_f2_a_closed_land_to_do_mails_again_once_its_head_moves(self) -> None:
        self.ok(self.home, "new", "ready", "--title", "ready", "--risk", "low", "--check", "unit=true")
        self.ok(self.home, "set", "ready", "files=ready.py")
        self.no_criteria(self.home, "ready")
        self.ok(self.home, "start", "ready")
        self.commit(self.wt("ready"), {"ready.py": "done\n"})
        self.verified("ready")
        self.assertTrue(self.mail_todo(0.0))
        (first,) = self.todo_mails()
        self.assertIn("todo: land ready (nothing keeps it from landing", first["text"])
        self.ok(self.home, "message", ":", "--close", first["id"], "--reason", "landing it")
        self.commit(self.wt("ready"), {"ready.py": "again\n"})  # the same ask at a new head: a new ask
        self.verified("ready")
        self.mail_todo(3600.0)
        again = [m["text"] for m in self.todo_mails() if m["id"] != first["id"]]
        self.assertEqual(len(again), 1, again)
        self.assertIn("todo: land ready (nothing keeps it from landing", again[0])

    def test_f3_the_round_after_a_design_changes_asks_for_its_review_once(self) -> None:
        wt, go, jid = self.ruled_with_a_held_job()
        go.touch()
        self.ok(self.home, "wait", jid, "--timeout", "60")
        self.mail_todo(0.0)
        (first,) = self.todo_mails()
        self.ok(self.home, "message", ":", "--close", first["id"], "--reason", "design review launched")
        self.review("feat", "design", "CHANGES", commit=f"{99:040x}", findings=(("F1", "yes", "defect"),))
        self.commit(wt, {"app.py": "print('round 5')\n"})  # the contributor's next round
        self.round_ended(wt, "feat")
        j2 = self.submit(wt, "--quest", "feat", "--for", "A1", "--", "true")
        self.ok(self.home, "wait", j2, "--timeout", "60")
        self.mail_todo(3600.0)
        self.mail_todo(3601.0)
        again = [m["text"] for m in self.todo_mails() if m["id"] != first["id"]]
        self.assertEqual(len(again), 1, again)
        self.assertIn("feat (its ruling waits for a design-lens APPROVE reviewed after it", again[0])

    def test_f2_a_close_reopens_on_a_new_failure_only(self) -> None:
        """A close survives a waiter's change unless it is a new failure: each waiter kind's outcome,
        and a stamp whose failures grew (a rerun's attempt failing) or shrank (an evidence job passing)."""
        todo = campaign_module().todo
        failed = [
            "job 261216-1 failed",
            "job 261216-1 timeout",
            "CI run 4 completed: failure (attempt 2)",
            "CI at its head failed: CI (failure) (4#2)",
            "CI at its head success (4#1); failed: unit (5#1)",
        ]
        kept = [
            "job 261216-1 done",
            "job 261216-1 cancelled",
            "job 261216-1 live",
            "CI run 4 completed: success (attempt 1)",
            "CI run 4 gone",
            "CI at its head success (4#1)",
            "CI at its head live",
            "CI at its head ",
        ]
        self.assertEqual([x for x in failed if not todo.failure(x)], [])
        self.assertEqual([x for x in kept if todo.failure(x)], [])
        at = "active abc def\tCI run 4 completed: failure (attempt 1)"
        self.assertEqual(todo.place(at), "active abc def")
        self.assertTrue(todo.failures("active abc def") <= todo.failures(at), "a pass keeps the close")
        again = "active abc def\tCI run 4 completed: failure (attempt 2)"
        self.assertFalse(todo.failures(again) <= todo.failures(at), "a rerun's failure keeps the close")
