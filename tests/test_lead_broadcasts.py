"""Broadcasts to other campaigns' leads: the skill's own changes, exactly once each, and `message --all`."""

from __future__ import annotations

import fcntl
import json
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

from harness import CAMPAIGN, SKILL, CampaignCase

DIE_AT_RECORD = """
import os, signal, sys
sys.path.insert(0, sys.argv[1])
from campaign_tool import broadcast
real, writes = broadcast.write_json, [0]
def dying(path, data):
    if path.name != "seen.json":  # a receiver's record: what it was last told
        writes[0] += 1
        if writes[0] == int(sys.argv[2]):
            os.kill(os.getpid(), signal.SIGKILL)  # sent, not recorded
    real(path, data)
broadcast.write_json = dying
broadcast.announce_skill()
"""


class LeadBroadcasts(CampaignCase):
    def setUp(self) -> None:
        super().setUp()
        # the skill's repository, the sender's clone it lands through, and the install
        self.origin = self.root / "agent-campaign.git"
        self.git(self.root, "init", "-q", "--bare", "-b", "main", str(self.origin))
        seed = self.repo("seed", {"SKILL.md": "skill\n"})
        self.git(seed, "push", "-q", str(self.origin), "main")
        self.clone = self.root / "agent-campaign"
        self.skill = self.root / "skill"
        for where in (self.clone, self.skill):
            self.git(self.root, "clone", "-q", str(self.origin), str(where))
        self.env["CAMPAIGN_SKILL"] = str(self.skill)
        # demo lands the skill's changes (a quest of it works in the clone); one and two only read them
        quest = ("--title", "t", "--risk", "low", "--files", "SKILL.md", "--check", "unit=true")
        self.ok(self.home, "new", "tool", *quest, "--repo", "../agent-campaign")
        self.others = {name: self.repo(name, {"x.py": "1\n"}) for name in ("one", "two")}
        for name, home in self.others.items():
            self.ok(home, "init", "--name", name)

    def lead_mail(self, home: Path, name: str) -> list[dict[str, Any]]:
        folder = self.records_git(home) / "campaign-mail" / name / "@"
        return [json.loads(f.read_text()) for f in sorted(folder.glob("msg-*.json"))]

    def all_mail(self) -> dict[str, list[str]]:
        homes = {"demo": self.home, **self.others}
        return {name: [m["text"] for m in self.lead_mail(home, name)] for name, home in homes.items()}

    def land(self, subject: str, body: str = "", by: tuple[Path, str, str] | None = None) -> str:
        """A commit on the skill's main, recorded as landed by quest BY (home, campaign, quest): demo's tool."""
        self.commit(self.clone, {"SKILL.md": subject + "\n"}, subject + (f"\n\n{body}" if body else ""))
        self.git(self.clone, "push", "-q", "origin", "main")  # moves the clone's origin/main: landed
        home, name, quest = by or (self.home, "demo", "tool")
        path = (self.records if home == self.home else home) / ".campaign" / name / "state.json"
        state = json.loads(path.read_text())
        state["quests"][quest]["landed"].append({"commit": self.git(self.clone, "rev-parse", "HEAD"), "final": False})
        path.write_text(json.dumps(state))
        return self.git(self.clone, "rev-parse", "--short", "HEAD")

    def install(self) -> None:
        self.git(self.skill, "pull", "-q", "--ff-only")

    def test_a_lead_whose_records_are_moving_is_told_by_the_next_command(self) -> None:
        """Re-review R4: the announcement before every command waits on no `campaign migrate`: the other
        leads are told now, that one by the next command."""
        self.ok(self.home, "status")
        self.land("Teach leads the gate", "Leads: a send waits only on a move")
        with open(self.records_git(self.others["one"]) / "campaign-move.lock", "a") as gate:
            fcntl.flock(gate, fcntl.LOCK_EX)  # one's records are moving
            said = self.ok(self.others["two"], "status", timeout=60)
            self.assertNotIn("not announced", said.text)
            self.assertEqual({n: len(m) for n, m in self.all_mail().items()}, {"demo": 0, "one": 0, "two": 1})
        self.ok(self.others["two"], "status")
        self.assertEqual({n: len(m) for n, m in self.all_mail().items()}, {"demo": 0, "one": 1, "two": 1})

    def test_a_lead_whose_undo_is_under_way_holds_up_no_other_lead_s_news(self) -> None:
        """The move gate's rule at the announcement's load: a campaign is read under its gate, so one whose
        `migrate --undo` passed its marker is passed over as moving, and told once its records are back."""
        one = self.others["one"]
        self.ok(one, "new", "q", "--title", "q", "--risk", "low", "--files", "x.py", "--check", "unit=true")
        self.ok(one, "migrate")
        self.ok(self.home, "status")
        self.land("Teach leads the gate", "Leads: a send waits only on a move")
        records = self.root / "one-campaign"
        marker = records / ".campaign" / "one" / "state.json"
        state = json.loads(marker.read_text())
        state["migrated"].update(step="undoing", back=[])  # as the undo's first commit leaves it
        marker.write_text(json.dumps(state))
        with open(records / ".git" / "campaign-move.lock", "a") as gate:
            fcntl.flock(gate, fcntl.LOCK_EX)  # and the undo holds its gate: it runs
            said = self.ok(self.others["two"], "status", timeout=60)
            self.assertNotIn("not announced", said.text)
            self.assertEqual(len(self.lead_mail(self.others["two"], "two")), 1)
        self.git(marker.parent, "checkout", "--", marker.name)
        self.ok(one, "migrate", "--undo")
        self.ok(self.others["two"], "status")
        self.assertEqual({n: len(m) for n, m in self.all_mail().items()}, {"demo": 0, "one": 1, "two": 1})

    def test_a_sender_whose_records_are_moving_holds_up_no_other_sender_s_peers(self) -> None:
        """The converge rule's loop over senders: one whose outbox a `campaign migrate` holds is passed over
        for the next in the same announcement, and its peers are told by the next command."""
        quest = ("--title", "t", "--risk", "low", "--files", "SKILL.md", "--check", "unit=true")
        self.ok(self.others["one"], "new", "tool", *quest, "--repo", "../agent-campaign")
        self.ok(self.home, "config", "peers=far=/nowhere")
        self.ok(self.others["one"], "config", "peers=farther=/nowhere")
        self.ok(self.home, "status")
        self.land("A change")

        def queued() -> dict[str, list[str]]:
            """The peers each sender's outbox holds a message for."""
            found = {}
            for name, home in (("demo", self.records), ("one", self.others["one"])):
                ref = self.git(home, "for-each-ref", "--format=%(refname)", f"refs/campaign/outbox/{name}")
                files = self.git(home, "ls-tree", "-r", "--name-only", ref).split() if ref else []
                found[name] = [f.partition("/")[0] for f in files]
            return found

        with open(self.records_git(self.home) / "campaign-move.lock", "a") as gate:
            fcntl.flock(gate, fcntl.LOCK_EX)  # demo, the first sender, is moving
            said = self.ok(self.others["two"], "status", timeout=60)
            self.assertNotIn("not announced", said.text)
            self.assertEqual(queued(), {"demo": [], "one": ["farther"]})
        self.ok(self.others["two"], "status")
        self.assertEqual(queued(), {"demo": ["far"], "one": ["farther"]})

    def test_a_landed_commit_then_its_install_reach_each_other_lead_once(self) -> None:
        self.ok(self.home, "status")  # the first look records a baseline and tells nobody
        self.assertEqual(self.all_mail(), {"demo": [], "one": [], "two": []})
        short = self.land("Teach leads the broadcast", "Leads: a skill change reaches you by message")
        self.ok(self.others["one"], "status")  # any command, in any campaign, announces it
        mail = self.all_mail()
        self.assertEqual(mail["demo"], [])  # the sender lands it, so it is never told
        for name in self.others:
            self.assertEqual(len(mail[name]), 1, mail)
            text = mail[name][0]
            self.assertIn(
                f"1 commit landed on agent-campaign's main, not installed here yet: agent-campaign:{short}", text
            )
            self.assertIn("Teach leads the broadcast (for leads: a skill change reaches you by message)", text)
        self.ok(self.home, "status")
        self.ok(self.others["two"], "brief")
        self.assertEqual(self.all_mail(), mail)  # a second and third run send nothing
        self.install()
        self.ok(self.home, "status")
        mail = self.all_mail()
        self.assertEqual(len(mail["demo"]), 1, mail)  # it landed the commit; the install is news to it
        for name in self.others:
            self.assertEqual(len(mail[name]), 1, mail)  # the install rides the landing's open notice
            self.assertIn("not installed here yet", mail[name][0])
            self.assertEqual([m["id"] for m in self.lead_mail(self.others[name], name)], ["msg-1"])
        for name, text in {"demo": mail["demo"][0], **{n: mail[n][0] for n in self.others}}.items():
            self.assertIn(
                f"campaign skill: agent-campaign:{short} installed here, 1 commit: agent-campaign:{short}", text, name
            )
        self.ok(self.others["one"], "status")
        self.assertEqual(self.all_mail(), mail)

    def test_a_kill_between_sending_and_recording_neither_drops_nor_repeats(self) -> None:
        self.ok(self.home, "status")

        def killed_then_rerun(kill_at: int, sent: list[int], told: int, demo: tuple[int, int] = (0, 0)) -> None:
            # demo's record is the first write; for a landing of its own it is sent nothing
            died = subprocess.run(
                [sys.executable, "-c", DIE_AT_RECORD, str(SKILL / "scripts"), str(kill_at)], cwd=self.home, env=self.env
            )
            self.assertEqual(died.returncode, -signal.SIGKILL)
            mail = self.all_mail()
            self.assertEqual(
                [len(mail[n]) for n in ("demo", "one", "two")], [demo[0], *sent], mail
            )  # sent, then killed
            self.ok(self.home, "status")  # the rerun
            mail = self.all_mail()
            self.assertEqual([len(mail[n]) for n in ("demo", "one", "two")], [demo[1], told, told], mail)
            self.assertEqual([len(set(mail[n])) for n in ("one", "two")], [told, told], mail)

        self.land("First change")
        killed_then_rerun(2, [1, 0], 1)  # one told, not recorded: the rerun records it and tells two
        self.land("Second change")
        killed_then_rerun(3, [2, 2], 2)  # both told, two not recorded
        self.install()
        killed_then_rerun(2, [2, 2], 2, demo=(1, 1))  # the install: demo is told too, first; it rides the others' msg-1
        installs = {n: [t for t in self.all_mail()[n] if "installed here, 2 commits" in t] for n in ("one", "two")}
        self.assertEqual([len(t) for t in installs.values()], [1, 1], installs)  # once each, never twice

    def test_a_closed_notice_is_not_sent_again(self) -> None:
        self.ok(self.home, "status")
        self.land("A change")
        died = subprocess.run(
            [sys.executable, "-c", DIE_AT_RECORD, str(SKILL / "scripts"), "2"], cwd=self.home, env=self.env
        )
        self.assertEqual(died.returncode, -signal.SIGKILL)
        skill, self.env["CAMPAIGN_SKILL"] = self.env["CAMPAIGN_SKILL"], ""  # closed before any rerun
        self.ok(self.others["one"], "message", ":", "--close", "msg-1", "--reason", "read")
        self.env["CAMPAIGN_SKILL"] = skill
        self.ok(self.home, "status")
        self.assertEqual(self.all_mail()["one"], [])  # its record in the state still names it
        self.assertEqual(len(self.all_mail()["two"]), 1)

    def test_every_lead_but_the_one_that_landed_is_told_even_with_quests_in_the_skill_repo(self) -> None:
        quest = ("--title", "t", "--risk", "low", "--files", "SKILL.md", "--check", "unit=true")
        self.ok(self.others["one"], "new", "tool", *quest, "--repo", "../agent-campaign")  # a second sender
        self.ok(self.home, "status")
        short = self.land("Landed by one", by=(self.others["one"], "one", "tool"))
        self.ok(self.others["two"], "status")
        mail = self.all_mail()
        self.assertEqual(mail["one"], [])  # it landed the commit
        for name in ("demo", "two"):
            self.assertEqual(len(mail[name]), 1, mail)
            self.assertIn(
                f"1 commit landed on agent-campaign's main, not installed here yet: agent-campaign:{short}",
                mail[name][0],
            )
        self.ok(self.home, "status")
        self.ok(self.others["one"], "brief")
        self.assertEqual(self.all_mail(), mail)  # once each

    def test_a_lander_is_told_of_its_own_commit_when_it_is_installed(self) -> None:
        self.ok(self.home, "status")
        short = self.land("Mine")
        self.ok(self.home, "status")
        self.assertEqual(self.all_mail()["demo"], [])  # landed: it knows
        self.install()
        self.ok(self.home, "status")
        (text,) = self.all_mail()["demo"]  # installed: its lead changes behaviour now
        self.assertIn(f"agent-campaign:{short} installed here, 1 commit: agent-campaign:{short} Mine", text)

    def test_a_campaign_is_told_only_of_the_commits_in_the_range_it_did_not_land(self) -> None:
        self.ok(self.home, "status")
        first = self.land("Mine one")
        self.commit(self.clone, {"SKILL.md": "theirs\n"}, "Theirs")
        theirs = self.git(self.clone, "rev-parse", "--short", "HEAD")
        self.git(self.clone, "push", "-q", "origin", "main")
        self.land("Mine two")  # demo's records hold both of its commits, and not "Theirs"
        self.ok(self.others["one"], "status")
        mail = self.all_mail()
        self.assertEqual(len(mail["demo"]), 1, mail)
        self.assertIn(
            f"1 commit landed on agent-campaign's main, not installed here yet: agent-campaign:{theirs} Theirs",
            mail["demo"][0],
        )
        self.assertNotIn("Mine", mail["demo"][0])
        self.assertEqual(len(mail["one"]), 1, mail)
        self.assertIn("3 commits landed", mail["one"][0])
        self.assertIn(f"agent-campaign:{first} Mine one", mail["one"][0])

    def test_only_the_installed_checkout_announces(self) -> None:
        self.ok(self.home, "status")
        self.land("A change")
        del self.env["CAMPAIGN_SKILL"]  # this checkout, a quest's, is not the `campaign` on PATH
        self.env["PATH"] = f"{self.root / 'bin'}:/usr/bin:/bin"
        self.ok(self.home, "status")
        self.assertEqual(self.all_mail(), {"demo": [], "one": [], "two": []})

    def test_landed_commits_reach_the_senders_peers_through_its_outbox_once(self) -> None:
        bare = self.root / "demo-outbox.git"
        self.git(self.root, "init", "-q", "--bare", str(bare))
        self.records_origin(bare)
        self.ok(self.home, "config", "peers=far=/nowhere,one=/nowhere")  # one is on this machine: told here
        self.ok(self.home, "status")
        self.land("A change")
        self.ok(self.home, "status")
        self.install()
        self.ok(self.home, "status")
        files = self.git(self.root, "--git-dir", str(bare), "ls-tree", "-r", "--name-only", "refs/campaign/outbox/demo")
        self.assertEqual(len(files.split()), 1, files)  # far: the landing; its own machine announces its install
        self.assertTrue(files.startswith("far/demo-skill-landed-"), files)
        self.assertEqual(len(self.all_mail()["one"]), 1)  # its landing's notice carries its install


class Broadcast(CampaignCase):
    def test_a_message_that_waits_on_a_move_says_once_what_it_waits_for(self) -> None:
        """Re-review N1: a send waits for a move as long as it lasts, and after a few seconds says so, once."""
        with open(self.records_git(self.home) / "campaign-move.lock", "a") as gate:
            fcntl.flock(gate, fcntl.LOCK_EX)  # demo's records are moving
            sending = subprocess.Popen(
                [sys.executable, str(CAMPAIGN), "message", "demo:", "during the move", "--from", "owner"],
                cwd=self.root,
                env=self.env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            self.addCleanup(sending.kill)
            with self.assertRaises(subprocess.TimeoutExpired, msg="the send did not wait for the move"):
                sending.wait(timeout=7)
        _, said = sending.communicate(timeout=60)
        self.assertEqual(sending.returncode, 0, said)
        waits = f"campaign: waiting for {self.records}: `campaign migrate` is moving its records"
        self.assertEqual([line for line in said.splitlines() if "waiting for" in line], [waits])
        mail = (self.records_git(self.home) / "campaign-mail" / "demo" / "@").glob("msg-*.json")
        self.assertEqual([json.loads(f.read_text())["text"] for f in mail], ["during the move"])

    def test_message_all_reaches_every_other_lead_once(self) -> None:
        others = {name: self.repo(name, {"x.py": "1\n"}) for name in ("one", "two")}
        for name, home in others.items():
            self.ok(home, "init", "--name", name)
        bare = self.root / "demo-outbox.git"
        self.git(self.root, "init", "-q", "--bare", str(bare))
        self.records_origin(bare)
        self.ok(self.home, "config", "peers=far=/nowhere,one=/nowhere")  # one twice: here and as a peer
        sent = self.ok(self.home, "message", "--all", "rule: never hand-list receivers", "--from", "lead").out
        self.assertIn("msg-1 for one's lead", sent)
        self.assertIn("msg-1 for two's lead", sent)
        self.assertIn("for far's lead, in demo's outbox", sent)
        again = self.ok(self.home, "message", "--all", "rule: never hand-list receivers").out
        self.assertIn("one's lead holds this message open already", again)
        for name, home in others.items():
            mail = [
                json.loads(f.read_text())
                for f in (self.records_git(home) / "campaign-mail" / name / "@").glob("*.json")
            ]
            self.assertEqual(
                [(m["text"], m["by"], m["origin"]) for m in mail],
                [("rule: never hand-list receivers", "demo: lead", "demo")],
            )
        self.assertFalse((self.records_git(self.home) / "campaign-mail/demo/@").exists())  # never the sender
        files = self.git(self.root, "--git-dir", str(bare), "ls-tree", "-r", "--name-only", "refs/campaign/outbox/demo")
        self.assertEqual([f.partition("/")[0] for f in files.split()], ["far"])  # nor to a peer
        self.fails(self.home, "message", "--all", "one:", "text", match="--all takes only the message's TEXT")
