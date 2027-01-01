"""gate-callers-rest: every send names its campaign by home and name to `mail.sending`, which loads it under
the move gate, so no sender reads its target before the gate; and a lock take starts nothing beside a free
lock."""

from __future__ import annotations

import ast
import contextlib
import inspect
import io
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest import mock

from harness import CAMPAIGN, CAMPAIGN_CODE, CampaignCase, campaign_module

QUEST = ("--risk", "low", "--check", "unit=true")
HOLD = """
import fcntl, sys, time
with open(sys.argv[1], "a") as lock:  # another command holds this lock for a while
    fcntl.flock(lock, fcntl.LOCK_EX)
    print("held", flush=True)
    time.sleep(float(sys.argv[2]))
"""
SENDS = {"sending", "leave_message", "fetch_peers", "mail_todo", "put", "queue_message"}  # each takes or needs a gate
LOADS = {"Campaign", "find_campaign", "campaign_of", "reached"}  # each reads a campaign's state


class Moving(CampaignCase):
    """Campaign other, in its own repository, whose records a test moves and brings back around a send."""

    def setUp(self) -> None:
        super().setUp()
        self.other = self.repo("other", {"o.py": "1\n"})
        self.ok(self.other, "init", "--name", "other")

    def git_at(self) -> str:
        """A PATH whose `git` first runs $GIT_AT_DO when an argument is $GIT_AT."""
        folder = self.root / "git-at"
        folder.mkdir(exist_ok=True)
        real = shutil.which("git", path=self.env["PATH"])
        wrapper = f'#!/bin/sh\nfor a in "$@"; do [ "$a" = "$GIT_AT" ] && sh -c "$GIT_AT_DO"; done\nexec {real} "$@"\n'
        (folder / "git").write_text(wrapper)
        (folder / "git").chmod(0o755)
        return f"{folder}{os.pathsep}{self.env['PATH']}"

    @contextlib.contextmanager
    def moving(self, move: str, at: str) -> Iterator[None]:
        """Other's MOVE held at its git step AT, under its locks, for the block; then it runs to its end."""
        found, go = self.root / "found", self.root / "go"
        found.unlink(missing_ok=True)
        go.unlink(missing_ok=True)
        run = subprocess.Popen(
            [sys.executable, str(CAMPAIGN), *move.split()],
            cwd=self.other,
            env={
                **self.env,
                "PATH": self.git_at(),
                "GIT_AT": at,
                "GIT_AT_DO": f"touch {found}; while [ ! -f {go} ]; do sleep 0.05; done",
            },
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        self.addCleanup(run.kill)
        self.wait_until(found.exists)
        try:
            yield
        finally:
            go.touch()
            out = run.communicate(timeout=120)[0]
        self.assertEqual(run.returncode, 0, out)

    def undoing(self) -> contextlib.AbstractContextManager[None]:
        """Other's undo held past its marker: its records home is a copy from `undoing` on, the registry
        still names it, and no command opens it."""
        self.ok(self.other, "migrate")
        return self.moving("migrate --undo", "-A")  # `git add -A` of the records back on main, after the marker

    def across(self, cwd: Path, *args: str) -> subprocess.Popen[str]:
        """Runs `campaign ARGS` from CWD inside a move's block: it must wait for the move. Its exit, stdout
        and stderr once the move is done."""
        sent = subprocess.Popen(
            [sys.executable, str(CAMPAIGN), *args],
            cwd=cwd,
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.addCleanup(sent.kill)
        with self.assertRaises(subprocess.TimeoutExpired, msg=f"campaign {' '.join(args)} did not wait for the move"):
            sent.wait(timeout=3)
        return sent

    def ended(self, sent: subprocess.Popen[str]) -> tuple[int, str, str]:
        out, err = sent.communicate(timeout=120)
        return sent.returncode, out, err

    def lead_mail(self, where: Path) -> list[dict[str, Any]]:
        """Other's lead's messages in WHERE's `.git`."""
        folder = where / ".git" / "campaign-mail" / "other" / "@"
        return [json.loads(f.read_text()) for f in sorted(folder.glob("msg-*.json"))] if folder.is_dir() else []

    def texts(self, where: Path, start: str) -> list[str]:
        return [m["text"] for m in self.lead_mail(where) if m["text"].startswith(start)]

    @property
    def copy(self) -> Path:
        return self.root / "other-campaign"


class UndoPastItsMarker(Moving):
    """A1: each H3 site loaded its target with `Campaign(...)` before its gate, and died during an undo past
    its marker. Each waits for the move and acts where the records went back to."""

    def test_a_start_tells_an_overlapping_campaign_across_its_undo(self) -> None:
        self.ok(self.other, "new", "use", "--title", "use", *QUEST, "--files", "use.py", "--consumes", "proto")
        self.ok(self.other, "start", "use")
        self.ok(self.home, "new", "api", "--title", "api", *QUEST, "--files", "api.py", "--provides", "proto")
        with self.undoing():
            sent = self.across(self.home, "start", "api")
            self.assertEqual(self.quest("api")["status"], "planned")  # asked before it made anything
        code, out, err = self.ended(sent)
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.quest("api")["status"], "active")
        self.assertEqual(len(self.texts(self.other, "demo:api started")), 1, self.lead_mail(self.other))
        self.assertEqual(self.texts(self.copy, "demo:api started"), [])

    def test_a_drop_tells_a_waiting_campaign_across_its_undo(self) -> None:
        self.ok(self.home, "new", "hello", "--title", "hello", *QUEST, "--files", "hello.py")
        self.ok(self.other, "new", "transport", "--title", "t", *QUEST, "--files", "o.py", "--needs", "demo:hello")
        with self.undoing():
            sent = self.across(self.home, "set", "hello", "status=dropped", "reason=gone", "into=none")
        code, out, err = self.ended(sent)
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.quest("hello")["status"], "dropped")
        self.assertEqual(len(self.texts(self.other, "demo:hello was dropped (gone)")), 1, self.lead_mail(self.other))
        self.assertEqual(self.texts(self.copy, "demo:hello was dropped"), [])

    def test_a_message_from_another_campaign_reaches_the_lead_across_its_undo(self) -> None:
        with self.undoing():
            sent = self.across(self.home, "message", "other:", "across the undo", "--from", "demo lead")
        code, out, err = self.ended(sent)
        self.assertEqual(code, 0, out + err)
        self.assertEqual((self.texts(self.other, "across"), self.texts(self.copy, "across")), (["across the undo"], []))

    def test_a_message_from_the_campaigns_own_quest_reaches_its_lead_across_its_undo(self) -> None:
        """p14 B: the sender's own campaign, found from its quest's worktree, was loaded before the gate."""
        self.ok(self.other, "new", "use", "--title", "use", *QUEST, "--files", "use.py")
        self.ok(self.other, "start", "use")
        wt = self.root / "other-wt" / "other" / "use"
        with self.undoing():
            sent = self.across(wt, "message", "other:", "from the quest", "--from", "use")
        code, out, err = self.ended(sent)
        self.assertEqual(code, 0, out + err)
        self.assertEqual((self.texts(self.other, "from"), self.texts(self.copy, "from")), (["from the quest"], []))


class Reply(Moving):
    def test_the_reply_comes_from_where_the_message_was_written(self) -> None:
        """A2 (R2): `campaign message` read its message back from the place found before the gate, and said
        "the message is gone" of a send the move relocated."""
        with self.moving("migrate", "fast-import"):
            sent = self.across(self.root, "message", "other:", "across the move", "--from", "owner")
        code, out, err = self.ended(sent)
        self.assertEqual(code, 0, out + err)
        self.assertNotIn("the message is gone", err)
        self.assertIn("msg-1 waits in other's mailbox unannounced (no lead of other recorded in cmux)", err)
        (message,) = self.lead_mail(self.copy)
        self.assertEqual(
            (message["text"], message["unannounced"]["why"]), ("across the move", "no lead of other recorded in cmux")
        )
        self.assertEqual(self.lead_mail(self.other), [])


class DropNotice(Moving):
    def test_a_rerun_of_a_refused_drop_tells_no_lead_again(self) -> None:
        """A5: `set` tells the waiting leads before its save; a drop refused after that and run again told
        them twice. A lead holding the notice open is not told again."""
        self.ok(self.home, "new", "hello", "--title", "hello", *QUEST, "--files", "hello.py")
        self.ok(self.other, "new", "transport", "--title", "t", *QUEST, "--files", "o.py", "--needs", "demo:hello")
        drop = ("set", "hello", "status=dropped", "reason=gone", "into=none")
        self.fails(self.home, *drop, "question=why", match="question= belongs to a park until owner")
        self.assertEqual(self.quest("hello")["status"], "planned")
        self.assertEqual(len(self.texts(self.other, "demo:hello was dropped")), 1)
        again = self.ok(self.home, *drop)
        self.assertIn("other's lead holds this drop's notice open already", again.out)
        self.assertEqual(self.quest("hello")["status"], "dropped")
        self.assertEqual(len(self.texts(self.other, "demo:hello was dropped")), 1)


class OneEntry(CampaignCase):
    def test_no_sender_loads_a_campaign_before_its_gate(self) -> None:
        """A3: `reached` is gone, `sending` takes a home and a name, and in every function that sends, each
        load of a campaign sits inside a `with sending(...)`."""
        tool = campaign_module()
        self.assertFalse(hasattr(tool.campaign, "reached"))
        self.assertEqual([*inspect.signature(tool.mail.sending).parameters][:2], ["home", "name"])
        found: list[str] = []
        for path in sorted(CAMPAIGN_CODE.glob("*.py")):
            tree = ast.parse(path.read_text())
            for node in ast.walk(tree):
                if isinstance(node, ast.alias) and node.name == "reached":
                    found.append(f"{path.name}: imports reached")
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    found += [f"{path.name}:{line} {node.name}" for line in loads_outside_gate(node)]
        self.assertEqual(found, [])


def calls(node: ast.AST) -> str:
    """The name a call node calls, or ""."""
    if isinstance(node, ast.Call):
        f = node.func
        return f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""
    return ""


def loads_outside_gate(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> list[int]:
    """The lines of FN (not its nested functions) that load a campaign outside a `with sending(...)`, when FN
    sends."""
    sends = False
    loads: list[int] = []

    def visit(node: ast.AST, gated: bool) -> None:
        nonlocal sends
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                continue
            name = calls(child)
            sends = sends or name in SENDS
            if isinstance(child, ast.Call) and name in LOADS and not gated:
                loads.append(child.lineno)
            inner = gated or (
                isinstance(child, ast.With) and any(calls(x.context_expr) == "sending" for x in child.items)
            )
            visit(child, inner)

    visit(fn, False)
    return loads if sends else []


class LockTake(CampaignCase):
    """A6 (correctness N4, N5): a take started a notice thread even for a free lock, and a notice whose
    5 s mark fell between `flock` returning and the thread's cancel printed after the take."""

    def lock(self) -> Path:
        """The writer's lock of the repository `locked(self.home)` takes: the code's, in either layout."""
        return Path(self.git(self.home, "rev-parse", "--path-format=absolute", "--git-common-dir")) / "campaign.lock"

    def test_a_free_take_starts_no_thread(self) -> None:
        tool = campaign_module()
        started: list[threading.Thread] = []
        real = threading.Thread.start

        def counted(thread: threading.Thread) -> None:
            started.append(thread)
            real(thread)

        with mock.patch.object(threading.Thread, "start", counted):
            for name, shared in ((tool.repo.LOCK, False), (tool.repo.GATE, True)):
                with tool.repo.locked(self.home, shared=shared, name=name):
                    pass
        self.assertEqual(started, [])

    def test_no_notice_after_the_take(self) -> None:
        """N5 at its widest: a notice due at once, and the take slow to come back from a free `flock`."""
        tool = campaign_module()
        real = tool.repo.fcntl.flock

        def slow(fh: Any, mode: int) -> None:
            real(fh, mode)
            time.sleep(0.3)

        said = io.StringIO()
        with contextlib.ExitStack() as patched:
            patched.enter_context(mock.patch.object(tool.repo, "NOTICE", 0.0))
            patched.enter_context(mock.patch.object(tool.repo.fcntl, "flock", slow))
            patched.enter_context(contextlib.redirect_stderr(said))
            with tool.repo.locked(self.home):
                pass
            time.sleep(0.3)
        self.assertEqual(said.getvalue(), "")

    def held(self, seconds: float) -> None:
        holder = subprocess.Popen(
            [sys.executable, "-c", HOLD, str(self.lock()), str(seconds)], stdout=subprocess.PIPE, text=True
        )
        self.addCleanup(holder.kill)
        assert holder.stdout is not None
        self.assertEqual(holder.stdout.readline().strip(), "held")

    def test_a_held_lock_says_so_once_and_is_taken_once_free(self) -> None:
        tool = campaign_module()
        said = io.StringIO()
        self.held(1.5)
        began = time.monotonic()
        with mock.patch.object(tool.repo, "NOTICE", 0.5), contextlib.redirect_stderr(said):
            with tool.repo.locked(self.home):
                took = time.monotonic() - began
            time.sleep(0.7)
        self.assertTrue(1.0 < took < 3.0, took)
        self.assertEqual(said.getvalue().count("campaign: waiting for"), 1, said.getvalue())

    def test_a_bounded_take_of_a_held_lock_is_busy(self) -> None:
        tool = campaign_module()
        self.held(5)
        began = time.monotonic()
        with self.assertRaises(tool.core.Busy), tool.repo.locked(self.home, wait=0.3):
            pass
        self.assertTrue(0.3 <= time.monotonic() - began < 2.0)
