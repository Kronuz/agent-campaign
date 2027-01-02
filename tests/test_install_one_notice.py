"""install-one-notice: an install reaches each other campaign's lead as one open message. A landing and its
install seen in one look make one notice; a lead's `message --all` naming the commit rides the worker's open
notice, and the worker's notice rides an open broadcast naming its commit."""

from __future__ import annotations

import json
from typing import Any

from harness import CampaignCase


class OneNotice(CampaignCase):
    def setUp(self) -> None:
        super().setUp()
        # the skill's repository, the clone demo lands through, and the install
        self.origin = self.root / "agent-campaign.git"
        self.git(self.root, "init", "-q", "--bare", "-b", "main", str(self.origin))
        seed = self.repo("seed", {"SKILL.md": "skill\n"})
        self.git(seed, "push", "-q", str(self.origin), "main")
        self.clone = self.root / "agent-campaign"
        self.skill = self.root / "skill"
        for where in (self.clone, self.skill):
            self.git(self.root, "clone", "-q", str(self.origin), str(where))
        self.env["CAMPAIGN_SKILL"] = str(self.skill)
        quest = ("--title", "t", "--risk", "low", "--files", "SKILL.md", "--check", "unit=true")
        self.ok(self.home, "new", "tool", *quest, "--repo", "../agent-campaign")
        self.others = {name: self.repo(name, {"x.py": "1\n"}) for name in ("one", "two")}
        for name, home in self.others.items():
            self.ok(home, "init", "--name", name)
        self.ok(self.home, "status")  # the first look: a baseline, sent to nobody

    def lead_mail(self, name: str) -> list[dict[str, Any]]:
        home = self.home if name == "demo" else self.others[name]
        folder = self.records_git(home) / "campaign-mail" / name / "@"
        return [json.loads(f.read_text()) for f in sorted(folder.glob("msg-*.json"))]

    def land_and_install(self, subject: str) -> str:
        """A commit on the skill's main, recorded as landed by demo's tool, then installed: its short hash."""
        self.commit(self.clone, {"SKILL.md": subject + "\n"}, subject)
        self.git(self.clone, "push", "-q", "origin", "main")
        path = self.records / ".campaign" / "demo" / "state.json"
        state = json.loads(path.read_text())
        state["quests"]["tool"]["landed"].append({"commit": self.git(self.clone, "rev-parse", "HEAD"), "final": False})
        path.write_text(json.dumps(state))
        self.git(self.skill, "pull", "-q", "--ff-only")
        return self.git(self.clone, "rev-parse", "--short", "HEAD")

    def test_a_broadcast_naming_the_installed_commit_rides_the_notice(self) -> None:
        """A1: the lead's `message --all` after the install (its command announces the install first)."""
        short = self.land_and_install("Fold notices")
        note = f"agent-campaign:{short} landed and installed: read the new notice rule"
        sent = self.ok(self.home, "message", "--all", note, "--from", "lead").out
        self.assertIn("with the skill's notice of its commit", sent)
        for name in self.others:
            (message,) = self.lead_mail(name)
            self.assertIn(
                f"1 commit landed on agent-campaign's main, installed here: agent-campaign:{short}", message["text"]
            )
            self.assertIn(f"demo: lead: {note}", message["text"])
        again = self.ok(self.home, "message", "--all", note, "--from", "lead").out
        self.assertIn("one's lead holds this message open already", again)
        self.ok(self.others["one"], "status")
        self.assertEqual([len(self.lead_mail(n)) for n in self.others], [1, 1])

    def test_the_notice_rides_a_broadcast_sent_before_it(self) -> None:
        """A1, the other order: the broadcast names the commit before any command announced the install."""
        short = self.land_and_install("Fold notices")
        skill, self.env["CAMPAIGN_SKILL"] = self.env["CAMPAIGN_SKILL"], ""  # this send announces nothing
        note = f"agent-campaign:{short} lands the notice rule"
        self.ok(self.home, "message", "--all", note, "--from", "lead")
        self.env["CAMPAIGN_SKILL"] = skill
        self.ok(self.home, "status")
        for name in self.others:
            (message,) = self.lead_mail(name)
            self.assertTrue(message["text"].startswith(note), message["text"])
            self.assertIn("| campaign demo: campaign skill: 1 commit landed on agent-campaign's main", message["text"])
        self.ok(self.others["two"], "status")
        self.assertEqual([len(self.lead_mail(n)) for n in self.others], [1, 1])

    def test_an_install_alone_sends_one_notice(self) -> None:
        """A2: a landing and its install, seen in one look, make one notice for each lead: the landing's, which
        says it is installed here; the lander, told nothing of its landing, gets the install's."""
        short = self.land_and_install("Fold notices")
        self.ok(self.others["one"], "status")
        for name in self.others:
            (message,) = self.lead_mail(name)
            self.assertIn(f"landed on agent-campaign's main, installed here: agent-campaign:{short}", message["text"])
            self.assertNotIn(" | ", message["text"])
        (mine,) = self.lead_mail("demo")
        self.assertIn(f"agent-campaign:{short} installed here, 1 commit", mine["text"])
        self.ok(self.home, "status")
        self.assertEqual([len(self.lead_mail(n)) for n in ("demo", *self.others)], [1, 1, 1])

    def test_an_install_seen_after_its_landing_rides_the_landing_s_notice(self) -> None:
        """A2, the common case (Xapiand msg-903 then msg-907): the landing is seen in one look, its install in a
        later one; the install folds into the landing's open notice, under its id."""
        self.commit(self.clone, {"SKILL.md": "later\n"}, "Install later")
        self.git(self.clone, "push", "-q", "origin", "main")
        short = self.git(self.clone, "rev-parse", "--short", "HEAD")
        self.ok(self.others["one"], "status")
        self.assertEqual([[m["id"] for m in self.lead_mail(n)] for n in self.others], [["msg-1"], ["msg-1"]])
        self.git(self.skill, "pull", "-q", "--ff-only")
        self.ok(self.others["two"], "status")
        for name in self.others:
            (message,) = self.lead_mail(name)
            self.assertEqual(message["id"], "msg-1")
            self.assertIn(f"not installed here yet: agent-campaign:{short}", message["text"])
            self.assertIn(f" | campaign demo: campaign skill: agent-campaign:{short} installed here", message["text"])
        self.ok(self.home, "status")
        self.assertEqual([len(self.lead_mail(n)) for n in self.others], [1, 1])

    def test_a_closed_carrier_gets_a_notice_of_its_own(self) -> None:
        """A closed broadcast carries nothing: the notice after it is a message of its own."""
        short = self.land_and_install("Fold notices")
        skill, self.env["CAMPAIGN_SKILL"] = self.env["CAMPAIGN_SKILL"], ""
        self.ok(self.home, "message", "--all", f"agent-campaign:{short} lands", "--from", "lead")
        self.ok(self.others["one"], "message", ":", "--close", "msg-1", "--reason", "read")
        self.env["CAMPAIGN_SKILL"] = skill
        self.ok(self.home, "status")
        (message,) = self.lead_mail("one")
        self.assertTrue(message["text"].startswith("campaign skill: 1 commit landed"), message["text"])
        (rode,) = self.lead_mail("two")
        self.assertIn(" | campaign demo: ", rode["text"])
