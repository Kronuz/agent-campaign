"""What holds a closed to-do closed: its quest's code and committed State, not its journal's other
edits or a branch move that keeps the code; and while a review is under way (a lens the quest in review
owes has no verdict at its code yet) its converge and its own resume are a status that mails no one."""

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
        brief = self.records / f".campaign/demo/quests/{pid}.md"
        text = brief.read_text()
        start = text.index("## Acceptance criteria")
        end = text.index("\n## ", start + 1)
        brief.write_text(f"{text[:start]}## Acceptance criteria\n\n{CRITERIA}{text[end:]}")
        self.git(self.records, "add", ".")
        self.git(self.records, "commit", "-q", "-m", "criteria")
        self.ok(self.home, "start", pid)
        return self.wt(pid)

    def converging(self, pid: str = "feat", at_head: bool = False) -> Path:
        """A started quest whose third correctness round ended CHANGES (AT_HEAD: reviewed at its head, else
        at another commit): converge is open."""
        wt = self.launched(pid, "correctness")
        for i in range(3):
            commit = "" if at_head and i == 2 else f"{i + 1:040x}"
            self.review(pid, "correctness", "CHANGES", commit=commit, findings=(("F1", "yes", "defect"),))
        return wt

    def resuming(self, pid: str = "slow", lenses: str = "") -> Path:
        """A started quest whose committed journal waits on a job that passed: a resume to-do."""
        self.env["CAMPAIGN_IDLE"] = "0"  # a commit after its job is no contributor at work
        wt = self.launched(pid, lenses)
        jid = self.submit(wt, "--quest", pid, "--", "true")
        self.ok(self.home, "wait", jid, "--timeout", "60")
        self.journal(wt, pid, state=f"waiting on jobs {jid}")
        return wt

    def journal(self, wt: Path, pid: str, state: str = "", note: str = "") -> None:
        """Commits PID's journal with State STATE (else as it is) and NOTE appended."""
        rel = f".campaign/demo/journal/{pid}.md"
        text = self.record_path(wt, rel).read_text()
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

    # A2: a converge whose review is under way says so and mails no one; one whose verdict is in is mailed

    def test_a2_a_converge_with_no_verdict_at_its_code_is_a_status_that_mails_no_one(self) -> None:
        self.converging()  # its rounds reviewed other commits: the head's review is under way
        self.ok(self.home, "set", "feat", "status=review")
        self.assertFalse(self.mail_todo(0.0), "a review under way is not the lead's to-do")
        self.assertEqual(self.mails(), [])
        self.assertRegex(self.ok(self.home, "status").out, r"todo: converge feat: .*; review under way")

    def test_f1_a_changes_verdict_at_the_head_mails_the_converge_while_in_review(self) -> None:
        self.converging(at_head=True)  # its third CHANGES is at the head, the quest still in review
        self.ok(self.home, "set", "feat", "status=review")
        self.assertTrue(self.mail_todo(0.0), "a converge whose verdict is in is the lead's")
        (mail,) = self.mails()
        self.assertIn("todo: converge feat (3 correctness review rounds, the last CHANGES", mail["text"])
        self.assertNotIn("review under way", mail["text"])

    # A3: a quest whose review is under way raises no resume of its own; its fix tasks still do

    def test_a3_a_quest_in_review_raises_no_resume(self) -> None:
        self.resuming(lenses="correctness")
        self.assertIn("todo: resume slow", self.ok(self.home, "status").out)
        self.ok(self.home, "set", "slow", "status=review")
        self.assertNotIn("todo: resume slow", self.ok(self.home, "status").out)
        self.mail_todo(0.0)
        self.assertFalse([m for m in self.mails() if "resume slow" in m["text"]])

    def test_f2_a_fix_task_of_a_quest_in_review_raises_its_resume(self) -> None:
        self.env["CAMPAIGN_IDLE"] = "0"
        self.launched("slow", "correctness")
        self.ok(self.home, "set", "slow", "status=review")  # its review is under way: a fix round
        self.ok(self.home, "start", "slow", "--task", "fix", "--files", "slow.py")
        jid = self.submit(self.wt("slow"), "--quest", "slow", "--", "true")
        self.ok(self.home, "wait", jid, "--timeout", "60")
        self.journal(self.wt("slow--fix"), "slow--fix", state=f"waiting on jobs {jid}")
        self.assertIn("todo: resume slow's task fix", self.ok(self.home, "status").out)
        self.mail_todo(0.0)
        self.assertTrue([m for m in self.mails() if "resume slow's task fix" in m["text"]], self.mails())
