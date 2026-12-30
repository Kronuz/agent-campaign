"""A contributor's uncommitted work reads as working: a file left changed in its worktree within
quiet_for (CAMPAIGN_IDLE), .scratch aside; and a closed 'nothing moved it' to-do stays closed across
Stops until its quest's stamp moves."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any
from unittest import mock

from harness import CampaignCase, campaign_module

CRITERIA = "- A1 first: a test\n- A2 second: a test\n"
LONG_AGO = 10 * 86400.0  # a journal untouched this long: nothing moved it


class LiveWork(CampaignCase):
    keep_criteria = True

    def launched(self, pid: str = "feat") -> Path:
        """Starts PID with criteria and returns its worktree, its journal untouched for LONG_AGO."""
        self.ok(self.home, "new", pid, "--title", pid, "--risk", "normal", "--check", "unit=python3 app.py")
        self.ok(self.home, "set", pid, f"files={pid}.py,app.py")
        brief = self.home / f".campaign/demo/quests/{pid}.md"
        text = brief.read_text()
        start = text.index("## Acceptance criteria")
        end = text.index("\n## ", start + 1)
        brief.write_text(f"{text[:start]}## Acceptance criteria\n\n{CRITERIA}{text[end:]}")
        self.git(self.home, "add", ".")
        self.git(self.home, "commit", "-q", "-m", "criteria")
        self.ok(self.home, "start", pid)
        wt = self.wt(pid)
        self.aged(wt / f".campaign/demo/journal/{pid}.md", LONG_AGO)
        return wt

    def aged(self, path: Path, seconds: float) -> None:
        stamp = time.time() - seconds
        os.utime(path, (stamp, stamp))

    def doing(self) -> dict[str, tuple[str, str]]:
        tool = campaign_module()
        with mock.patch.dict(os.environ, self.env, clear=True):
            return tool.campaign.activity(tool.find_campaign(self.home), tool.all_jobs())

    def mails(self) -> list[dict[str, Any]]:
        found = (self.records_git(self.home) / "campaign-mail").rglob("msg-*.json")
        return sorted((json.loads(f.read_text()) for f in found), key=lambda m: int(m["id"].partition("-")[2]))

    def campaign(self) -> Any:
        tool = campaign_module()
        with mock.patch.dict(os.environ, self.env, clear=True):
            return tool.find_campaign(self.home)

    def mail_todo(self, now: float, c: Any = None) -> bool:
        tool = campaign_module()
        with mock.patch.dict(os.environ, self.env, clear=True):
            return tool.todo.mail_todo(c or tool.find_campaign(self.home), tool.all_jobs(), now, "w")

    def resumes(self) -> list[str]:
        """The open mails that ask to resume feat (a closed mail leaves the list)."""
        return [m["id"] for m in self.mails() if "todo: resume feat" in m["text"]]

    def raised_and_closed(self) -> None:
        self.env["CAMPAIGN_IDLE"] = "3600"
        self.launched()
        self.assertTrue(self.mail_todo(0.0))
        (first,) = self.mails()
        self.assertIn("todo: resume feat (nothing moved it for", first["text"])
        self.ok(self.home, "message", ":", "--close", first["id"], "--reason", "contributor launched")
        self.assertEqual(self.resumes(), [])

    # A1: uncommitted edits inside quiet_for read as working; .scratch is not work

    def test_a1_an_edit_older_than_recent_but_inside_quiet_for_reads_as_working(self) -> None:
        self.env["CAMPAIGN_IDLE"] = "3600"
        wt = self.launched()
        self.assertEqual(self.doing()["feat"][0], "lead", self.doing())
        (wt / "feat.py").write_text("print('work in progress')\n")  # untracked
        self.aged(wt / "feat.py", 1800.0)  # 30 min: inside quiet_for
        self.assertEqual(self.doing()["feat"][0], "working", self.doing())
        self.assertNotIn("todo: resume feat", self.ok(self.home, "status").out)
        self.aged(wt / "feat.py", 7200.0)  # past quiet_for: nothing moved it
        self.assertEqual(self.doing()["feat"][0], "lead", self.doing())

    def test_a1_a_tracked_edit_inside_quiet_for_reads_as_working(self) -> None:
        self.env["CAMPAIGN_IDLE"] = "3600"
        wt = self.launched()
        self.commit(wt, {"app.py": "print('v1')\n"})
        self.aged(wt / ".campaign/demo/journal/feat.md", LONG_AGO)
        (wt / "app.py").write_text("print('v2')\n")
        self.aged(wt / "app.py", 1800.0)
        self.assertEqual(self.doing()["feat"][0], "working", self.doing())

    def test_a1_a_scratch_file_is_not_work(self) -> None:
        self.env["CAMPAIGN_IDLE"] = "3600"
        wt = self.launched()
        (wt / ".scratch/feat").mkdir(parents=True)
        (wt / ".scratch/feat/out.log").write_text("a job's output\n")  # fresh, untracked
        self.assertEqual(self.doing()["feat"][0], "lead", self.doing())

    # A2: a closed 'nothing moved it' stays closed across Stops until the stamp moves

    def test_a2_a_closed_nothing_moved_it_stays_closed_across_stops(self) -> None:
        self.raised_and_closed()
        for now in (60.0, 120.0, 3600.0):  # each Stop's pass, past the repeat interval too
            self.mail_todo(now)
        self.assertEqual(self.resumes(), [], "a Stop reopened the close")
        self.commit(self.wt("feat"), {"app.py": "print('new code')\n"})  # the code moves: the close ends
        self.aged(self.wt("feat") / ".campaign/demo/journal/feat.md", LONG_AGO)
        self.env["CAMPAIGN_IDLE"] = "0"  # the commit is no contributor at work
        self.mail_todo(3700.0)
        self.assertEqual(len(self.resumes()), 1, self.mails())

    def test_a2_a_look_that_read_the_state_before_the_close_keeps_it_closed(self) -> None:
        """Xapiand msg-1555: a slow look, its state read before the lead's close, mailed it again."""
        self.env["CAMPAIGN_IDLE"] = "3600"
        self.launched()
        stale = self.campaign()  # read before the mail and the close
        self.assertTrue(self.mail_todo(0.0))
        (first,) = self.mails()
        self.ok(self.home, "message", ":", "--close", first["id"], "--reason", "contributor launched")
        self.mail_todo(30.0)  # a look that sees the close
        self.mail_todo(60.0, stale)
        self.assertEqual(self.resumes(), [], "a look on a stale state reopened the close")
