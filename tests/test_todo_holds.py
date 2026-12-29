"""What holds a closed to-do closed: its quest's code and committed State, not its journal's other
edits or a branch move that keeps the code; and items whose work is under way (an architect or design
review, a quest in review) are a status that mails no one."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any
from unittest import mock

from harness import CampaignCase, campaign_module

CRITERIA = "- A1 first: a test\n- A2 second: a test\n"


class TodoHolds(CampaignCase):
    keep_criteria = True

    def launched(self, pid: str, lenses: str = "") -> Path:
        """Starts PID, with criteria (and LENSES), and returns its worktree."""
        self.ok(self.home, "new", pid, "--title", pid, "--risk", "normal", "--check", "unit=python3 app.py")
        self.ok(self.home, "set", pid, f"files={pid}.py,app.py", *([f"lenses={lenses}"] if lenses else []))
        brief = self.home / f".campaign/demo/quests/{pid}.md"
        text = brief.read_text()
        start = text.index("## Acceptance criteria")
        end = text.index("\n## ", start + 1)
        brief.write_text(f"{text[:start]}## Acceptance criteria\n\n{CRITERIA}{text[end:]}")
        self.git(self.home, "add", ".")
        self.git(self.home, "commit", "-q", "-m", "criteria")
        self.ok(self.home, "start", pid)
        return self.wt(pid)

    def converging(self, pid: str = "feat") -> Path:
        """A started quest whose third correctness round ended CHANGES: converge is open."""
        wt = self.launched(pid, "correctness")
        for i in range(3):
            self.review(pid, "correctness", "CHANGES", commit=f"{i + 1:040x}", findings=(("F1", "yes", "defect"),))
        return wt

    def resuming(self, pid: str = "slow") -> Path:
        """A started quest whose committed journal waits on a job that passed: a resume to-do."""
        self.env["CAMPAIGN_IDLE"] = "0"  # a commit after its job is no contributor at work
        wt = self.launched(pid)
        jid = self.submit(wt, "--quest", pid, "--", "true")
        self.ok(self.home, "wait", jid, "--timeout", "60")
        self.journal(wt, pid, state=f"waiting on jobs {jid}")
        return wt

    def journal(self, wt: Path, pid: str, state: str = "", note: str = "") -> None:
        """Commits PID's journal with State STATE (else as it is) and NOTE appended."""
        rel = f".campaign/demo/journal/{pid}.md"
        text = (wt / rel).read_text()
        if state:
            text = re.sub(r"^State:.*$", f"State: {state}", text, count=1, flags=re.M)
        self.commit(wt, {rel: text + (f"\n{note}\n" if note else "")})

    def mails(self) -> list[dict[str, Any]]:
        found = (self.records_git(self.home) / "campaign-mail").rglob("msg-*.json")
        return sorted((json.loads(f.read_text()) for f in found), key=lambda m: int(m["id"].partition("-")[2]))

    def mail_todo(self, now: float) -> bool:
        tool = campaign_module()
        with mock.patch.dict(os.environ, self.env, clear=True):
            return tool.todo.mail_todo(tool.find_campaign(self.home), tool.all_jobs(), now, "w")

    def closed_first(self, says: str) -> str:
        self.assertTrue(self.mail_todo(0.0))
        (first,) = self.mails()
        self.assertIn(says, first["text"])
        self.ok(self.home, "message", ":", "--close", first["id"], "--reason", "on it")
        return str(first["id"])

    def later(self, first: str) -> list[str]:
        return [m["text"] for m in self.mails() if m["id"] != first]

    # A1: a close holds across journal-only commits and branch moves that keep the code

    def test_a1_a_closed_converge_holds_across_journal_commits_and_branch_moves(self) -> None:
        wt = self.converging()
        first = self.closed_first("todo: converge feat")
        self.journal(wt, "feat", note="a journal line")  # a journal-only commit
        self.git(wt, "commit", "-q", "--allow-empty", "-m", "a branch move, the same code")
        self.mail_todo(3600.0)  # past the repeat interval
        self.assertEqual(self.later(first), [], "a journal or branch move reopened the close")
        self.commit(wt, {"app.py": "print('new code')\n"})  # the code moves: a new ask
        self.mail_todo(7200.0)
        again = self.later(first)
        self.assertEqual(len(again), 1, again)
        self.assertIn("todo: converge feat", again[0])

    def test_a1_a_closed_resume_holds_across_a_journal_only_commit(self) -> None:
        wt = self.resuming()
        first = self.closed_first("todo: resume slow")
        self.journal(wt, "slow", note="a journal line")
        self.mail_todo(3600.0)
        self.assertEqual(self.later(first), [], "a journal-only commit reopened the close")
        self.journal(wt, "slow", state="blocked on the lead: which wire format")  # a new State: a new ask
        self.mail_todo(7200.0)
        self.assertEqual(len(self.later(first)), 1, self.later(first))

    # A2: a converge whose review is under way says so and mails no one

    def test_a2_a_converge_under_review_is_a_status_that_mails_no_one(self) -> None:
        self.converging()
        self.ok(self.home, "set", "feat", "status=review")  # its architect or design review is launched
        self.assertFalse(self.mail_todo(0.0), "a review under way is not the lead's to-do")
        self.assertEqual(self.mails(), [])
        self.assertRegex(self.ok(self.home, "status").out, r"todo: converge feat: .*; review under way")

    # A3: a quest in review raises no resume

    def test_a3_a_quest_in_review_raises_no_resume(self) -> None:
        self.resuming()
        self.assertIn("todo: resume slow", self.ok(self.home, "status").out)
        self.ok(self.home, "set", "slow", "status=review")
        self.assertNotIn("todo: resume slow", self.ok(self.home, "status").out)
        self.mail_todo(0.0)
        self.assertFalse([m for m in self.mails() if "resume slow" in m["text"]])
