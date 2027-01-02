"""message-id-unique: one allocator gives every message id (`mail.fresh_id`), so an id names one message; one
grouping of closed records and open files (`mail.messages`) is what the save's pass (`mail.settle_mail`) and the
close (`mail.open_message`) decide on: an id that repeats moves all but one message, and a close of it refuses."""

from __future__ import annotations

import ast
import contextlib
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any
from unittest import mock

from harness import CAMPAIGN, CAMPAIGN_CODE, CampaignCase, campaign_module

T = "2027-01-01T04:38:"  # the msg-1724 pair's minute
NEW = "a fresh id"


class Died(BaseException):
    """The tool's process, killed where a test says."""


def closed(mid: str, second: str, by: str, text: str = "", **more: Any) -> dict[str, Any]:
    return {"id": mid, "at": T + second, "by": by, "text": text or f"{by} at {second}", "closed": "noted", **more}


class MessageIds(CampaignCase):
    def box(self, pid: str = "") -> Path:
        return self.records_git(self.home) / "campaign-mail" / "demo" / (pid or "@")

    def mail(self, pid: str = "") -> dict[str, dict[str, Any]]:
        return {f.stem: json.loads(f.read_text()) for f in sorted(self.box(pid).glob("msg-*.json"))}

    def write_state(self, data: dict[str, Any]) -> None:
        (self.records / ".campaign/demo/state.json").write_text(json.dumps(data, indent=2) + "\n")

    def leave(self, mid: str, second: str, by: str, pid: str = "", stem: str = "", **more: Any) -> None:
        """An open message MID in a mailbox, as a tool without the allocator could leave it; STEM names its file
        when that is not its id."""
        self.box(pid).mkdir(parents=True, exist_ok=True)
        message = {"id": mid, "at": T + second, "by": by, "text": f"{by} at {second}", **more}
        (self.box(pid) / f"{stem or mid}.json").write_text(json.dumps(message))

    def write(self) -> str:
        """Any command that saves the state: what it said."""
        self.saves = getattr(self, "saves", 0) + 1
        name = f"q{self.saves}"
        return self.ok(self.home, "new", name, "--title", name, "--risk", "low", "--check", "unit=true").err

    @contextlib.contextmanager
    def killed_after(self, module: str, write: str, at: Callable[[Path], bool]) -> Generator[Any, None, None]:
        """The tool, in this process at the home, killed (`Died`) once MODULE's WRITE wrote a path AT accepts."""
        tool = campaign_module()
        code = getattr(tool, module)
        real = getattr(code, write)

        def kill(path: Path, *args: Any) -> None:
            real(path, *args)
            if at(path):
                raise Died

        cwd = os.getcwd()
        os.chdir(self.home)
        try:
            with mock.patch.dict(os.environ, self.env, clear=True), mock.patch.object(code, write, kill):
                yield tool
        finally:
            os.chdir(cwd)

    def killed_after_the_state(self) -> contextlib.AbstractContextManager[Any]:
        """Killed between a save's write of the state and its removal of the closed messages' files."""
        return self.killed_after("campaign", "write_json", lambda path: path.name == "state.json")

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
                tool.mail.open_message(tool.campaign.Campaign(self.records, "demo"), "", "msg-2").body["was"], "msg-1"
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
        again = self.fails(self.home, "message", ":", "--close", "msg-1", "--reason", "noted")
        self.assertIn("the lead has no open message msg-1; the one that was msg-1 is now msg-2", again.text)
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

    def test_a_close_that_died_before_it_removed_its_file_is_finished(self) -> None:
        """P1 (F1): a close that wrote its record and died before it removed the file leaves the same message
        open (id, at and by); closing it again removes the file and records nothing twice."""
        self.ok(self.home, "message", ":", "hello", "--from", "owner")
        with self.assertRaises(Died), self.killed_after_the_state() as tool:
            tool.main(["message", ":", "--close", "msg-1", "--reason", "noted"])
        self.assertEqual([(m["id"], m["closed"]) for m in self.state()["messages"]], [("msg-1", "noted")])
        self.assertEqual(list(self.mail()), ["msg-1"])
        r = self.ok(self.home, "message", ":", "--close", "msg-1", "--reason", "again")
        self.assertIn("the lead: msg-1 was closed already; its file, left behind, is removed", r.out)
        self.assertEqual(self.mail(), {})
        self.assertEqual([(m["id"], m["closed"]) for m in self.state()["messages"]], [("msg-1", "noted")])

    def test_a_settled_message_whose_save_died_is_not_recorded_again(self) -> None:
        """P2 (F2): a to-do message that settled, whose save died before it removed the file, is the message its
        record holds: the next save removes the file, records nothing and gives no second id."""
        with self.killed_after_the_state() as tool:
            c = tool.campaign.Campaign(self.records, "demo")
            tool.mail.put(c, "", "3 items", "campaign", settles={"todo": "a token no to-do holds"})
            with self.assertRaises(Died):
                c.save("campaign: any write")
        record = [{k: v for k, v in m.items() if k != "at"} for m in self.state()["messages"]]
        self.assertEqual(record, [{"id": "msg-1", "by": "campaign", "closed": "its to-do is done"}])
        self.assertEqual(list(self.mail()), ["msg-1"])
        said = self.write()
        self.assertNotIn("is now", said)
        self.assertNotIn("recorded twice", said)
        self.assertEqual([(m["id"], m.get("was")) for m in self.state()["messages"]], [("msg-1", None)])
        self.assertEqual(self.mail(), {})

    def test_an_earlier_open_message_moves_not_the_closed_one(self) -> None:
        """P3 (F3): the open one is the earlier of the pair; the closed record keeps its id, since a reader acted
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
        self.assertEqual(self.mail(), {})

    def test_sends_beside_closes_get_distinct_ids(self) -> None:
        """P4: 4 senders of 6 messages each to the lead, while the lead closes the lowest open id in a loop:
        every id names one message, and all 24 are there, none moved."""
        send = (
            "import subprocess, sys\n"
            "for j in range(6):\n"
            "    args = [sys.executable, sys.argv[1], 'message', ':', f'{sys.argv[2]}-{j}', '--from', sys.argv[2]]\n"
            "    subprocess.run(args, check=True, capture_output=True)\n"
        )
        senders = [
            subprocess.Popen([sys.executable, "-c", send, str(CAMPAIGN), f"p{i}"], cwd=self.home, env=self.env)
            for i in range(4)
        ]
        while any(p.poll() is None for p in senders) or self.mail():
            waiting = sorted(self.mail(), key=lambda k: int(k.partition("-")[2]))
            if not waiting:
                time.sleep(0.05)
                continue
            r = self.run_cli(self.home, "message", ":", "--close", waiting[0], "--reason", "seen")
            self.assertEqual(r.code, 0, r.text)
        self.assertEqual([p.wait() for p in senders], [0] * 4)
        held = self.state()["messages"]
        self.assertEqual(len({m["id"] for m in held}), 24, "an id names two messages")
        self.assertEqual(len({m["text"] for m in held}), 24)
        self.assertEqual([m for m in held if "was" in m], [])

    def test_the_last_id_given_is_read_with_care(self) -> None:
        """P5 (N3): ids.json behind the state, or missing, still gives an id above every message; corrupt, or
        holding what is not a number, it stops the send with the file's name, not a traceback."""
        state = self.state()
        state["messages"] = [closed("msg-5", "08", "owner")]
        self.write_state(state)
        ids = self.box().parent / "ids.json"
        ids.parent.mkdir(parents=True, exist_ok=True)
        ids.write_text(json.dumps({"@": 1}))
        self.assertIn("msg-6 for the lead", self.ok(self.home, "message", ":", "behind", "--from", "owner").out)
        ids.unlink()
        self.assertIn("msg-7 for the lead", self.ok(self.home, "message", ":", "missing", "--from", "owner").out)
        ids.write_text("{")
        r = self.fails(self.home, "message", ":", "corrupt", "--from", "owner", match="corrupt JSON")
        self.assertIn(str(ids), r.text)
        ids.write_text(json.dumps({"@": "seven"}))
        r = self.fails(self.home, "message", ":", "hello", "--from", "owner")
        self.assertIn(f"{ids}: @'s last id is not a number: 'seven'", r.text)
        self.assertNotIn("Traceback", r.text)
        self.assertEqual(list(self.mail()), ["msg-6", "msg-7"])

    def test_a_closed_message_that_moves_takes_its_leftover_file(self) -> None:
        """P6 (F4): two closed messages share msg-1, and the later's close left its file: the later moves, its
        file is removed with it, and no save brings the closed message back open under a third id."""
        state = self.state()
        state["messages"] = [closed("msg-1", "08", "owner"), closed("msg-1", "34", "campaign")]
        self.write_state(state)
        self.leave("msg-1", "34", "campaign")
        self.assertIn(f"campaign: the lead: msg-1 ({T}34, campaign) is now msg-2", self.write())
        self.assertNotIn("is now", self.write())
        self.assertEqual(self.mail(), {}, "a closed message came back open")
        self.assertEqual(
            [(m["id"], m["at"], m.get("was")) for m in self.state()["messages"]],
            [("msg-1", T + "08", None), ("msg-2", T + "34", "msg-1")],
        )
        self.assertIn("msg-3 for the lead", self.ok(self.home, "message", ":", "next", "--from", "owner").out)

    def test_a_repair_that_died_before_it_removed_a_file_is_finished(self) -> None:
        """P6's save, killed once the state held the move and before the leftover file went: the file is the
        moved record's, under the id it had before (`was`), so the next save removes it and moves nothing."""
        state = self.state()
        state["messages"] = [closed("msg-1", "08", "owner"), closed("msg-1", "34", "campaign")]
        self.write_state(state)
        self.leave("msg-1", "34", "campaign")
        with self.assertRaises(Died), self.killed_after_the_state() as tool:
            tool.campaign.Campaign(self.records, "demo").save("campaign: any write")
        moved = [("msg-1", T + "08", None), ("msg-2", T + "34", "msg-1")]
        self.assertEqual([(m["id"], m["at"], m.get("was")) for m in self.state()["messages"]], moved)
        self.assertEqual([(k, m["at"]) for k, m in self.mail().items()], [("msg-1", T + "34")])
        r = self.fails(self.home, "message", ":", "--close", "msg-1", "--reason", "x")
        self.assertIn("msg-1 names 2 messages for the lead", r.text)
        self.assertIn(
            "nothing closed: msg-1 keeps the closed one; "
            "the closed one is now msg-2, and its file, left behind, is removed",
            r.text,
        )
        self.assertEqual(self.mail(), {})
        self.assertNotIn("is now", self.write())
        self.assertEqual([(m["id"], m["at"], m.get("was")) for m in self.state()["messages"]], moved)

    def test_a_move_that_died_between_its_two_files_is_finished(self) -> None:
        """An open message's move, killed once its file under the new id was written and before the old one
        went: the two files are one message (`was`), so the next save removes the old one and moves nothing."""
        state = self.state()
        state["messages"] = [closed("msg-1", "08", "owner")]
        self.write_state(state)
        self.leave("msg-1", "34", "campaign")
        with self.assertRaises(Died), self.killed_after("mail", "atomic_write", lambda path: True) as tool:
            tool.campaign.Campaign(self.records, "demo").save("campaign: any write")
        self.assertEqual([(k, m.get("was")) for k, m in self.mail().items()], [("msg-1", None), ("msg-2", "msg-1")])
        r = self.fails(self.home, "message", ":", "--close", "msg-1", "--reason", "x")
        self.assertIn("nothing closed: msg-1 keeps the closed one; the open one is now msg-2", r.text)
        self.assertEqual([(k, m.get("was")) for k, m in self.mail().items()], [("msg-2", "msg-1")])
        self.assertNotIn("is now", self.write())
        self.ok(self.home, "message", ":", "--close", "msg-2", "--reason", "x")
        self.assertEqual(
            [(m["id"], m.get("was")) for m in self.state()["messages"]], [("msg-1", None), ("msg-2", "msg-1")]
        )
        self.assertEqual(self.mail(), {})

    def test_every_pair_of_entries_is_one_message_or_two(self) -> None:
        """The table of the journal: each way closed records (C) and open files (O) can share an id, every row
        under an id and senders of its own in one mailbox. One save gives each message one id and one place,
        as the row says; a second changes nothing."""
        todo = {"settles": {"todo": "a token no to-do holds"}}
        rows: dict[str, tuple[list[dict[str, Any]], list[dict[str, Any]], list[tuple[Any, ...]]]] = {
            # name: closed records, open files (`stem` names a file that is not under its id), then what is left:
            # (closed or open, by, id, was), closed ones in the state's order, then open ones by sender
            "CC same": (
                [closed("msg-10", "08", "r1"), closed("msg-10", "08", "r1")],
                [],
                [("closed", "r1", "msg-10", None)],
            ),
            "CC distinct": (
                [closed("msg-20", "34", "r2b"), closed("msg-20", "08", "r2a")],
                [],
                [("closed", "r2b", NEW, "msg-20"), ("closed", "r2a", "msg-20", None)],
            ),
            "CC distinct, one time": (
                [closed("msg-30", "08", "r3a"), closed("msg-30", "08", "r3b")],
                [],
                [("closed", "r3a", "msg-30", None), ("closed", "r3b", NEW, "msg-30")],
            ),
            "CO same": (
                [closed("msg-40", "08", "r4")],
                [{"mid": "msg-40", "second": "08", "by": "r4"}],
                [("closed", "r4", "msg-40", None)],
            ),
            "CO distinct, C earlier": (
                [closed("msg-50", "08", "r5a")],
                [{"mid": "msg-50", "second": "34", "by": "r5b"}],
                [("closed", "r5a", "msg-50", None), ("open", "r5b", NEW, "msg-50")],
            ),
            "CO distinct, O earlier": (
                [closed("msg-60", "34", "r6b")],
                [{"mid": "msg-60", "second": "08", "by": "r6a"}],
                [("closed", "r6b", "msg-60", None), ("open", "r6a", NEW, "msg-60")],
            ),
            "OO same": (
                [],
                [
                    {"mid": "msg-70", "second": "08", "by": "r7"},
                    {"mid": "msg-70", "second": "08", "by": "r7", "stem": "msg-71"},
                ],
                [("open", "r7", "msg-70", None)],
            ),
            "OO distinct": (
                [],
                [
                    {"mid": "msg-80", "second": "34", "by": "r8b"},
                    {"mid": "msg-80", "second": "08", "by": "r8a", "stem": "msg-81"},
                ],
                [("open", "r8a", "msg-80", None), ("open", "r8b", NEW, "msg-80")],
            ),
            "CC distinct, O the later C": (
                [closed("msg-90", "08", "r9a"), closed("msg-90", "34", "r9b")],
                [{"mid": "msg-90", "second": "34", "by": "r9b"}],
                [("closed", "r9a", "msg-90", None), ("closed", "r9b", NEW, "msg-90")],
            ),
            "CC distinct, O the earlier C": (
                [closed("msg-100", "08", "r10a"), closed("msg-100", "34", "r10b")],
                [{"mid": "msg-100", "second": "08", "by": "r10a"}],
                [("closed", "r10a", "msg-100", None), ("closed", "r10b", NEW, "msg-100")],
            ),
            "CC distinct, O a third": (
                [closed("msg-110", "08", "r11a"), closed("msg-110", "34", "r11b")],
                [{"mid": "msg-110", "second": "02", "by": "r11c"}],
                [
                    ("closed", "r11a", "msg-110", None),
                    ("closed", "r11b", NEW, "msg-110"),
                    ("open", "r11c", NEW, "msg-110"),
                ],
            ),
            "C moved, O under its old id": (
                [closed("msg-120", "08", "r12a"), closed("msg-121", "34", "r12b", was="msg-120")],
                [{"mid": "msg-120", "second": "34", "by": "r12b"}],
                [("closed", "r12a", "msg-120", None), ("closed", "r12b", "msg-121", "msg-120")],
            ),
            "O moved, O under its old id": (
                [closed("msg-130", "08", "r13a")],
                [
                    {"mid": "msg-130", "second": "34", "by": "r13b"},
                    {"mid": "msg-131", "second": "34", "by": "r13b", "was": "msg-130"},
                ],
                [("closed", "r13a", "msg-130", None), ("open", "r13b", "msg-131", "msg-130")],
            ),
            "C, O moved from its id": (
                [closed("msg-140", "08", "r14")],
                [{"mid": "msg-141", "second": "08", "by": "r14", "was": "msg-140"}],
                [("closed", "r14", "msg-140", None)],
            ),
            "C, C moved from its id": (
                [closed("msg-150", "08", "r15"), closed("msg-151", "08", "r15", was="msg-150")],
                [],
                [("closed", "r15", "msg-150", None)],
            ),
            "C, O distinct that settles": (
                [closed("msg-160", "08", "r16a")],
                [{"mid": "msg-160", "second": "34", "by": "r16b", **todo}],
                [("closed", "r16a", "msg-160", None), ("closed", "r16b", NEW, "msg-160")],
            ),
            "O that settles": (
                [],
                [{"mid": "msg-170", "second": "08", "by": "r17", **todo}],
                [("closed", "r17", "msg-170", None)],
            ),
            "C alone, O alone": (
                [closed("msg-180", "08", "r18a")],
                [{"mid": "msg-181", "second": "34", "by": "r18b"}],
                [("closed", "r18a", "msg-180", None), ("open", "r18b", "msg-181", None)],
            ),
        }
        state = self.state()
        state["messages"] = [m for records, _, _ in rows.values() for m in records]
        self.write_state(state)
        for _, files, _ in rows.values():
            for f in files:
                self.leave(**f)
        said = self.write()

        def fresh(mid: str) -> str:
            return NEW if int(mid.partition("-")[2]) > 181 else mid

        def left() -> list[tuple[Any, ...]]:
            found = [("closed", m["by"], m["id"], m.get("was")) for m in self.state()["messages"]]
            found += sorted(("open", m["by"], m["id"], m.get("was")) for m in self.mail().values())
            self.assertEqual([k for k, m in self.mail().items() if k != m["id"]], [], "a file not under its id")
            return found

        after = left()
        ids = [mid for _, _, mid, _ in after]
        self.assertEqual(len(ids), len(set(ids)), "an id names two messages")
        for name, (_, _, expected) in rows.items():
            senders = {by for _, by, _, _ in expected}
            got = [(kind, by, fresh(mid), was) for kind, by, mid, was in after if by in senders]
            self.assertEqual(got, expected, name)
        self.assertEqual(said.count("is now"), 10, said)
        self.assertEqual(said.count("was recorded twice: one record kept"), 2, said)
        again = self.write()
        self.assertNotIn("is now", again)
        self.assertNotIn("recorded twice", again)
        self.assertEqual(left(), after)

    def test_an_entry_with_no_message_id_is_left_as_it_is(self) -> None:
        """F5 (D1): a mailbox file with no id, or one that is not msg-N, is no message: a save leaves it under
        its name, untouched, and names it; so with a closed record. The messages beside them are still told
        apart."""
        hand = {"at": T + "01", "by": "hand", "text": "no id"}
        odd = {"id": "x", "at": T + "02", "by": "hand", "text": "not a message id"}
        self.box().mkdir(parents=True, exist_ok=True)
        (self.box() / "msg-7.json").write_text(json.dumps(hand))
        (self.box() / "msg-8.json").write_text(json.dumps(odd))
        strays = [{**odd, "closed": "noted"}, {**odd, "at": T + "03", "closed": "noted"}]
        state = self.state()
        state["messages"] = [closed("msg-1", "08", "owner"), *strays]
        self.write_state(state)
        self.leave("msg-1", "34", "campaign")
        said = self.write()
        for name in ("msg-7.json", "msg-8.json"):
            self.assertIn(f"campaign: {self.box() / name} holds no message id (", said)
        self.assertEqual(said.count("a closed record of the lead holds no message id ("), 2, said)
        self.assertEqual(said.count(": not read as a message, left as it is"), 4, said)
        self.assertEqual(said.count("is now"), 1, said)
        files = {f.name: json.loads(f.read_text()) for f in self.box().iterdir()}
        moved = {"id": "msg-9", "was": "msg-1", "at": T + "34", "by": "campaign", "text": "campaign at 34"}
        self.assertEqual(files, {"msg-7.json": hand, "msg-8.json": odd, "msg-9.json": moved})
        self.assertEqual(self.state()["messages"], [closed("msg-1", "08", "owner"), *strays])

    def test_a_quest_mailbox_is_reconciled_as_the_lead_s(self) -> None:
        """The same pass on a quest's record and mailbox: the open twin of a closed message moves, a close's
        leftover is removed, and a close by hand of the moved one records it."""
        self.ok(self.home, "new", "fix", "--title", "fix", "--risk", "low", "--check", "unit=true")
        state = self.state()
        state["quests"]["fix"]["messages"] = [closed("msg-1", "08", "owner"), closed("msg-2", "10", "explorer")]
        self.write_state(state)
        self.leave("msg-1", "34", "campaign", pid="fix")
        self.leave("msg-2", "10", "explorer", pid="fix")
        r = self.fails(self.home, "message", "fix", "--close", "msg-1", "--reason", "x")
        self.assertIn("msg-1 names 2 messages for fix", r.text)
        self.assertIn("nothing closed: msg-1 keeps the closed one; the open one is now msg-3", r.text)
        self.assertEqual([(k, m.get("was")) for k, m in self.mail("fix").items()], [("msg-3", "msg-1")])
        self.ok(self.home, "message", "fix", "--close", "msg-3", "--reason", "x")
        self.assertEqual(
            [(m["id"], m.get("was")) for m in self.state()["quests"]["fix"]["messages"]],
            [("msg-1", None), ("msg-2", None), ("msg-3", "msg-1")],
        )
        self.assertEqual(self.mail("fix"), {})
