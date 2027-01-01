"""A lead's answer to a quest whose journal waits on it moves the quest to its contributor: no `answer`
to-do while the answer is fresh, one `resume` once it stays unread past CAMPAIGN_IDLE, and `answer`
again once the journal is committed after it (the contributor asked again)."""

from __future__ import annotations

import json
import os
import re
import time
from unittest import mock

from harness import CampaignCase, campaign_module

ASK = "blocked on the lead: which wire format"


def stamp(t: float) -> str:
    """T as the tool stamps a message (`core.stamp`)."""
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(t))


class AnswerCounts(CampaignCase):
    def setUp(self) -> None:
        super().setUp()
        self.env["CAMPAIGN_TODO_TICK"] = "0"  # every look makes the list again

    def asked(self, pid: str, ago: float) -> None:
        """Commits PID's journal State ASK, dated AGO seconds before now."""
        path = self.record_path(self.wt(pid), f".campaign/demo/journal/{pid}.md")
        text = re.sub(r"^State:.*$", f"State: {ASK}", path.read_text(), count=1, flags=re.M)
        text += f"\n- asked the lead, {ago:.0f} s ago\n"  # each commit changes the journal
        env, dated = self.env, f"@{int(time.time() - ago)} +0000"
        self.env = {**env, "GIT_COMMITTER_DATE": dated, "GIT_AUTHOR_DATE": dated}
        try:
            self.commit(self.wt(pid), {f".campaign/demo/journal/{pid}.md": text}, "ask the lead")
        finally:
            self.env = env

    def answer(self, pid: str, ago: float) -> str:
        """The lead's `campaign message PID`, its record dated AGO seconds before now; its id."""
        nid = self.ok(self.home, "message", pid, "protobuf", "--from", "lead").out.split()[0]
        path = self.records_git(self.home) / "campaign-mail" / "demo" / pid / f"{nid}.json"
        message = json.loads(path.read_text())
        path.write_text(json.dumps({**message, "at": stamp(time.time() - ago)}))
        return nid

    def items(self) -> list[str]:
        out = self.ok(self.home, "status").out
        lines = out.splitlines()
        heads = [i for i, x in enumerate(lines) if x.startswith("to do, critical path first")]
        return [x for x in lines[heads[-1] + 1 :] if x.startswith("todo: ")] if heads else []

    def lead_mail(self) -> list[str]:
        """The texts the lead's mailbox holds: the to-do mail."""
        folder = self.records_git(self.home) / "campaign-mail" / "demo" / "@"
        return [json.loads(f.read_text())["text"] for f in sorted(folder.glob("msg-*.json"))] if folder.is_dir() else []

    def mail_todo(self, now: float) -> bool:
        tool = campaign_module()
        with mock.patch.dict(os.environ, self.env, clear=True):
            return tool.todo.mail_todo(tool.find_campaign(self.home), tool.all_jobs(), now, "w")

    # A1: a fresh answer is its contributor's to read: no `answer` item, no to-do mail

    def test_a1_a_fresh_answer_gives_no_answer_item_and_no_mail(self) -> None:
        self.started("asks", files="asks.py")
        self.asked("asks", ago=120)
        want = f"todo: answer asks: its journal waits on the lead: {ASK}: `campaign status asks`"
        self.assertEqual(self.items(), [want], "asked and not answered: the lead's")
        self.answer("asks", ago=60)
        self.assertEqual(self.items(), [], "answered: its contributor's to read")
        self.assertFalse(self.mail_todo(time.time()))
        self.assertFalse(self.mail_todo(time.time() + 3600), "nor past the repeat interval")
        self.assertEqual([x for x in self.lead_mail() if "answer asks" in x], [])

    # A2: an answer unread past CAMPAIGN_IDLE gives one `resume` naming it; a journal commit clears it

    def test_a2_an_answer_unread_past_idle_gives_one_resume_until_the_journal_moves(self) -> None:
        self.started("asks", files="asks.py")
        self.asked("asks", ago=3 * 3600)
        nid = self.answer("asks", ago=2 * 3600)
        items = self.items()
        self.assertEqual(len(items), 1, items)
        self.assertTrue(items[0].startswith(f"todo: resume asks: {nid} answers it, unread since "), items)
        self.assertIn(f": {ASK}: `campaign status asks`", items[0])
        self.assertTrue(self.mail_todo(time.time()))
        (mail,) = [x for x in self.lead_mail() if "asks" in x]
        self.assertIn(f"todo: resume asks ({nid} answers it", mail)
        self.assertNotIn("answer asks", mail)
        self.asked("asks", ago=0)  # its contributor read it and committed its journal
        self.assertEqual([x for x in self.items() if x.startswith("todo: resume asks")], [], "cleared")

    # A3: a journal committed after the answer asks again: `answer`

    def test_a3_an_answer_older_than_the_journal_commit_still_gives_answer(self) -> None:
        self.started("asks", files="asks.py")
        self.answer("asks", ago=60)
        self.asked("asks", ago=0)
        want = f"todo: answer asks: its journal waits on the lead: {ASK}: `campaign status asks`"
        self.assertEqual(self.items(), [want])
