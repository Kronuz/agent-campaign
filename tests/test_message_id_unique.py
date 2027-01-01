"""message-id-unique: one allocator gives every message id (`mail.fresh_id`), so an id names one message;
an id that repeats moves its later message once (`mail.renumber`), and a close of an id held twice refuses."""

from __future__ import annotations

import ast
import contextlib
import json
import os
from pathlib import Path
from typing import Any
from unittest import mock

from harness import CAMPAIGN_CODE, CampaignCase, campaign_module

T = "2027-01-01T04:38:"  # the msg-1724 pair's minute


def closed(mid: str, second: str, by: str, text: str = "") -> dict[str, Any]:
    return {"id": mid, "at": T + second, "by": by, "text": text or f"{by} at {second}", "closed": "noted"}


class MessageIds(CampaignCase):
    def box(self, pid: str = "") -> Path:
        return self.records_git(self.home) / "campaign-mail" / "demo" / (pid or "@")

    def mail(self, pid: str = "") -> dict[str, dict[str, Any]]:
        return {f.stem: json.loads(f.read_text()) for f in sorted(self.box(pid).glob("msg-*.json"))}

    def write_state(self, data: dict[str, Any]) -> None:
        (self.records / ".campaign/demo/state.json").write_text(json.dumps(data, indent=2) + "\n")

    def leave(self, mid: str, second: str, by: str, pid: str = "") -> None:
        """An open message MID in a mailbox, as a tool without the allocator could leave it."""
        self.box(pid).mkdir(parents=True, exist_ok=True)
        message = {"id": mid, "at": T + second, "by": by, "text": f"{by} at {second}"}
        (self.box(pid) / f"{mid}.json").write_text(json.dumps(message))

    def test_a_notice_after_an_imported_message_is_closed_gets_its_own_id(self) -> None:
        """A1, msg-1724: a peer's message is imported; the worker's notice reads the campaign, the lead closes
        the import while the notice is written, and the notice still takes a fresh id."""
        bare = self.root / "far.git"
        self.git(self.root, "init", "-q", "--bare", str(bare))
        far = self.repo("far", {"f.py": "1\n"})
        self.git(far, "remote", "add", "origin", str(bare))
        here = self.env["CAMPAIGN_JOBS"]
        self.env["CAMPAIGN_JOBS"] = str(self.root / "far-machine" / "jobs")
        self.ok(far, "init", "--name", "far")
        self.ok(far, "config", f"peers=demo={self.root / 'demo.git'}")
        self.assertIn("queued in far's outbox", self.ok(far, "message", "demo:", "installed", "--from", "far lead").out)
        self.env["CAMPAIGN_JOBS"] = here
        self.ok(self.home, "config", f"peers=far={bare}")
        self.env["CAMPAIGN_PEER_SECONDS"] = "0"
        self.run_cli(self.home, "wait", "--commits", "--timeout", "30")
        self.assertEqual([(k, m["by"]) for k, m in self.mail().items()], [("msg-1", "far: far lead")])
        (self.box().parent / "ids.json").unlink()  # as a tool before the allocator left it: no id recorded as given

        tool = campaign_module()

        def describe(*_: Any, **__: Any) -> str:  # built after the notice read its campaign: the lead closes msg-1
            self.ok(self.home, "message", ":", "--close", "msg-1", "--reason", "noted")
            return "campaign skill: 1 commit landed"

        with contextlib.ExitStack() as patched:
            patched.enter_context(mock.patch.dict(os.environ, self.env, clear=True))
            patched.enter_context(mock.patch.object(tool.broadcast, "describe", describe))
            patched.enter_context(mock.patch.object(tool.broadcast, "deliver"))
            info = tool.state.campaigns()["demo"]
            now = {"landed": "b" * 40, "installed": ""}
            seen = {"landed": "a" * 40}
            self.assertTrue(
                tool.broadcast.tell_local("demo", info, skill=self.root, source=None, seen=seen, now=now, by="x")
            )
        self.assertEqual(list(self.mail()), ["msg-2"])
        self.assertEqual([m["id"] for m in self.state()["messages"]], ["msg-1"])

    def test_every_id_comes_from_the_one_allocator(self) -> None:
        """A2: the tool's code spells a message id ("msg-") only in `fresh_id`, and only `put` and `renumber`
        call it."""
        spelled: list[str] = []
        calls: list[str] = []
        for path in sorted(CAMPAIGN_CODE.glob("*.py")):
            tree = ast.parse(path.read_text())
            docs = {
                id(n.body[0].value)
                for n in ast.walk(tree)
                if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                and n.body
                and isinstance(n.body[0], ast.Expr)
                and isinstance(n.body[0].value, ast.Constant)
            }
            for fn in [tree, *(n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)))]:
                where = f"{path.stem}.{getattr(fn, 'name', '<module>')}"
                inner = {
                    id(x) for n in ast.walk(fn) if n is not fn and isinstance(n, ast.FunctionDef) for x in ast.walk(n)
                }
                for n in ast.walk(fn):
                    if id(n) in inner or id(n) in docs:
                        continue
                    if isinstance(n, ast.Constant) and isinstance(n.value, str) and "msg-" in n.value:
                        spelled.append(where)
                    if isinstance(n, ast.Call) and getattr(n.func, "id", getattr(n.func, "attr", "")) == "fresh_id":
                        calls.append(where)
        self.assertEqual(spelled, ["mail.fresh_id"])
        self.assertEqual(sorted(set(calls)), ["mail.put", "mail.renumber"])

    def test_a_repeated_id_moves_its_later_message_once(self) -> None:
        """A3's repair: the first write moves the later of each repeated id, closed or open, to a fresh id and
        says so; the earlier keeps its id; a second write moves nothing; the next message is above them all."""
        self.ok(self.home, "new", "fix", "--title", "fix", "--risk", "low", "--check", "unit=true")
        state = self.state()
        state["messages"] = [
            closed("msg-1", "08", "campaign-v3: lead", "imported"),
            closed("msg-1", "34", "campaign", "notice"),
            closed("msg-2", "40", "campaign"),
        ]
        state["quests"]["fix"]["messages"] = [closed("msg-3", "20", "owner"), closed("msg-3", "10", "explorer")]
        self.write_state(state)
        self.leave("msg-2", "50", "owner")  # open under an id a closed one holds
        said = self.ok(self.home, "new", "other", "--title", "other", "--risk", "low", "--check", "unit=true").err
        for line in (
            f"campaign: the lead: msg-1 ({T}34, campaign) is now msg-3",
            f"campaign: the lead: msg-2 ({T}50, owner) is now msg-4",
            f"campaign: fix: msg-3 ({T}20, owner) is now msg-4",
        ):
            self.assertIn(line, said)
        state = self.state()
        self.assertEqual(
            [(m["id"], m["at"], m.get("was")) for m in state["messages"]],
            [("msg-1", T + "08", None), ("msg-3", T + "34", "msg-1"), ("msg-2", T + "40", None)],
        )
        self.assertEqual(
            [(m["id"], m["by"], m.get("was")) for m in state["quests"]["fix"]["messages"]],
            [("msg-4", "owner", "msg-3"), ("msg-3", "explorer", None)],
        )
        self.assertEqual([(k, m["by"], m.get("was")) for k, m in self.mail().items()], [("msg-4", "owner", "msg-2")])
        again = self.ok(self.home, "new", "third", "--title", "third", "--risk", "low", "--check", "unit=true").err
        self.assertNotIn("is now", again)
        self.assertEqual(self.state()["messages"], state["messages"])
        self.assertIn("msg-5 for the lead", self.ok(self.home, "message", ":", "next", "--from", "owner").out)

    def test_a_close_of_an_id_held_twice_refuses_and_names_both(self) -> None:
        """A3's refusal, in `open_message`, the close's lookup: an open message whose id a closed one holds is
        not closed; both are named, the open one is moved to a fresh id and the refusal names it."""
        state = self.state()
        state["messages"] = [closed("msg-1", "08", "campaign-v3: lead", "imported")]
        self.write_state(state)
        self.leave("msg-1", "34", "campaign")
        tool = campaign_module()
        with mock.patch.dict(os.environ, self.env, clear=True):
            c = tool.campaign.Campaign(self.records, "demo")
            with self.assertRaises(tool.core.CampaignError) as refused:
                tool.mail.open_message(c, "", "msg-1")
            said = str(refused.exception)
            for part in (
                "msg-1 names 2 messages for the lead",
                f"{T}08 by campaign-v3: lead: imported",
                f"{T}34 by campaign",
            ):
                self.assertIn(part, said)
            self.assertIn("nothing closed: msg-1 keeps the closed one; the open one is now msg-2", said)
            self.assertEqual(
                tool.mail.open_message(tool.campaign.Campaign(self.records, "demo"), "", "msg-2")["was"], "msg-1"
            )
        self.assertEqual([m["id"] for m in self.state()["messages"]], ["msg-1"])
        self.assertEqual(list(self.mail()), ["msg-2"])

    def test_an_id_given_and_not_yet_written_is_not_given_again(self) -> None:
        """The allocator records what it gave: a repair's new id, in the writer's state until it saves, is not
        given to a send that reads the state meanwhile."""
        tool = campaign_module()
        with mock.patch.dict(os.environ, self.env, clear=True):
            given = [tool.mail.fresh_id(tool.campaign.Campaign(self.records, "demo"), pid) for pid in ("", "", "x", "")]
        self.assertEqual(given, ["msg-1", "msg-2", "msg-1", "msg-3"])
        self.assertEqual(self.mail(), {})

    def test_the_close_command_refuses_an_id_held_twice(self) -> None:
        """A3 at the command: `campaign message --close` of an id a closed message holds too closes nothing,
        names both, and names the open one's new id, which then closes."""
        state = self.state()
        state["messages"] = [closed("msg-1", "08", "campaign-v3: lead", "imported")]
        self.write_state(state)
        self.leave("msg-1", "34", "campaign")
        r = self.fails(self.home, "message", ":", "--close", "msg-1", "--reason", "noted")
        for part in (
            "msg-1 names 2 messages for the lead",
            f"{T}08 by campaign-v3: lead: imported",
            f"{T}34 by campaign",
            "nothing closed: msg-1 keeps the closed one; the open one is now msg-2",
        ):
            self.assertIn(part, r.text)
        self.assertEqual([m["id"] for m in self.state()["messages"]], ["msg-1"])
        self.assertEqual(list(self.mail()), ["msg-2"])
        self.ok(self.home, "message", ":", "--close", "msg-2", "--reason", "noted")
        self.assertEqual(
            [(m["id"], m.get("was")) for m in self.state()["messages"]], [("msg-1", None), ("msg-2", "msg-1")]
        )
        self.assertEqual(self.mail(), {})
        self.fails(
            self.home,
            "message",
            ":",
            "--close",
            "msg-3",
            "--reason",
            "noted",
            match="the lead has no open message msg-3",
        )

    def test_a_close_left_behind_is_finished_by_its_close(self) -> None:
        """F1 (P1): a close that wrote its record and died before it removed the file leaves the same message
        open (id, at and by); closing it again removes the file and records nothing twice."""
        state = self.state()
        state["messages"] = [closed("msg-1", "08", "owner")]
        self.write_state(state)
        self.leave("msg-1", "08", "owner")
        r = self.ok(self.home, "message", ":", "--close", "msg-1", "--reason", "again")
        self.assertIn("the lead: msg-1 was closed already; its file, left behind, is removed", r.out)
        self.assertEqual(self.mail(), {})
        self.assertEqual([(m["id"], m["closed"]) for m in self.state()["messages"]], [("msg-1", "noted")])

    def test_one_message_recorded_twice_keeps_its_id(self) -> None:
        """F2 (P2): a settled to-do whose file a crash left after its record is not recorded again, and a record
        held twice is kept once; neither gets a second id."""
        state = self.state()
        state["messages"] = [{"id": "msg-1", "at": T + "08", "by": "campaign", "closed": "its to-do is done"}]
        self.write_state(state)
        self.leave("msg-1", "08", "campaign")
        (self.box() / "msg-1.json").write_text(
            json.dumps({**json.loads((self.box() / "msg-1.json").read_text()), "settles": {"todo": "tok"}})
        )
        r = self.ok(self.home, "new", "other", "--title", "other", "--risk", "low", "--check", "unit=true")
        self.assertNotIn("is now", r.err)
        self.assertEqual([(m["id"], m.get("was")) for m in self.state()["messages"]], [("msg-1", None)])
        self.assertEqual(self.mail(), {})
        state = self.state()
        state["messages"] = [closed("msg-1", "08", "owner"), closed("msg-1", "08", "owner")]
        self.write_state(state)
        r = self.ok(self.home, "new", "third", "--title", "third", "--risk", "low", "--check", "unit=true")
        self.assertIn(f"campaign: the lead: msg-1 ({T}08, owner) was recorded twice: one record kept", r.err)
        self.assertNotIn("is now", r.err)
        self.assertEqual([(m["id"], m.get("was")) for m in self.state()["messages"]], [("msg-1", None)])

    def test_an_earlier_open_message_moves_not_the_closed_one(self) -> None:
        """F3 (P3): the open one is the earlier of the pair; the closed record keeps its id, since a reader acted
        on it by that id, and the refusal names the open one's new id, never calling it a leftover."""
        state = self.state()
        state["messages"] = [closed("msg-1", "34", "campaign")]
        self.write_state(state)
        self.leave("msg-1", "08", "owner")
        r = self.fails(self.home, "message", ":", "--close", "msg-1", "--reason", "x")
        self.assertIn("nothing closed: msg-1 keeps the closed one; the open one is now msg-2", r.text)
        self.assertNotIn("left behind", r.text)
        self.assertEqual([(m["id"], m.get("was")) for m in self.state()["messages"]], [("msg-1", None)])
        self.assertEqual([(k, m["at"], m["was"]) for k, m in self.mail().items()], [("msg-2", T + "08", "msg-1")])
        self.ok(self.home, "message", ":", "--close", "msg-2", "--reason", "x")
        self.assertEqual([m["id"] for m in self.state()["messages"]], ["msg-1", "msg-2"])

    def test_a_last_id_that_is_not_a_number_is_refused_by_name(self) -> None:
        """N3: an ids.json value a hand edit broke stops the send with the file's name, not a traceback."""
        ids = self.box().parent / "ids.json"
        ids.parent.mkdir(parents=True, exist_ok=True)
        ids.write_text(json.dumps({"@": "seven"}))
        r = self.fails(self.home, "message", ":", "hello", "--from", "owner")
        self.assertIn(f"{ids}: @'s last id is not a number: 'seven'", r.text)
        self.assertNotIn("Traceback", r.text)
