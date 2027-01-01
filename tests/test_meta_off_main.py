"""meta-off-main: `campaign migrate` moves a campaign's records off the code's main into a sibling records
repository with their history, and every command works with the records there."""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest import mock

from harness import CAMPAIGN, CampaignCase, campaign_module

META = ".campaign/demo"
MAIL = "campaign-mail/demo"  # in a home's `.git`: its messages and peer-import ledger
OUTBOX = "refs/campaign/outbox/demo"  # the messages it sent to campaigns on other machines
LEDGERS = ("campaign-todo-mail.json", "campaign-seen.json")  # and each campaign's entry, by ident
WRITER, GATE = "campaign.lock", "campaign-move.lock"  # in a repository's `.git`: its one writer's lock, its move gate
TAKEN = """
import fcntl, sys
for path in sys.argv[1:]:  # "held" or "free" per lock file, as another command finds it now
    with open(path, "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            print("free")
        except BlockingIOError:
            print("held")
"""
WAITER = """
import fcntl, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from campaign_tool import repo
real = fcntl.flock
def asked(fh, mode):  # says so once its lock file is open, before it waits on it
    print("asked", flush=True)
    real(fh, mode)
fcntl.flock = asked
with repo.locked(Path(sys.argv[2])):
    print("held", flush=True)
    sys.stdin.readline()
"""
ASKING = """
import fcntl, os, runpy, sys
real = fcntl.flock
def asked(fh, mode):  # names each lock file the command asks for, before it waits on it
    print("asked", fh.name, flush=True)
    real(fh, mode)
fcntl.flock = asked
sys.argv = sys.argv[1:]
sys.path.insert(0, os.path.dirname(sys.argv[0]))
runpy.run_path(sys.argv[0], run_name="__main__")
"""
HOLD = """
import fcntl, sys, time
with open(sys.argv[1], "a") as lock:  # another command holds this lock for a while
    fcntl.flock(lock, fcntl.LOCK_EX)
    print("held", flush=True)
    time.sleep(float(sys.argv[2]))
"""


class Migrate(CampaignCase):
    def setUp(self) -> None:
        super().setUp()
        self.records = self.root / "app-campaign"

    def history(self) -> None:
        """Records written the usual ways on the code's main, and code beside them."""
        self.ok(self.home, "new", "done", "--title", "done", "--risk", "low", "--check", "unit=true")
        self.ok(self.home, "config", "ci_later=nightly")
        self.commit(self.home, {f"{META}/PLAN.md": "# plan\n\nGoals.\n"}, "campaign: plan")
        self.commit(self.home, {"app.py": "print(2)\n"}, "code: two")

    def log(self, repo: Path, path: str = META) -> list[str]:
        return sorted(self.git(repo, "log", "--format=%an %at %s", "main", "--", path).splitlines())

    def code_entries(self, rev: str = "main") -> list[str]:
        return [x for x in self.git(self.home, "ls-tree", rev).splitlines() if not x.endswith("\t.campaign")]

    def registered(self) -> str:
        return (self.root / "campaigns" / "demo").read_text().strip()

    def test_moves_records_with_history_and_main_gains_one_commit(self) -> None:
        self.history()
        before, files = self.log(self.home), self.git(self.home, "ls-files", META).splitlines()
        counts = {f: len(self.git(self.home, "log", "--format=%H", "main", "--", f).splitlines()) for f in files}
        records_tree, entries = self.git(self.home, "rev-parse", f"main:{META}"), self.code_entries()
        old_main, commits = self.git(self.home, "rev-parse", "main"), self.git(self.home, "rev-list", "--count", "main")
        out = self.ok(self.home, "migrate").out
        self.assertIn("demo: migrated at", out)
        moved = self.git(self.records, "log", "-2", "--format=%an %at %s", "main").splitlines()
        self.assertEqual(
            [x.split(" ", 2)[2] for x in moved],  # the switch, over the copy's marker
            [
                "campaign: demo's records are written here from now on",
                f"campaign: demo's records move here from app at {old_main[:12]}",
            ],
        )
        self.assertEqual(self.log(self.records), sorted([*before, *moved]))
        for f in files:
            self.assertEqual(len(self.log(self.records, f)), counts[f] + 2 * (f == f"{META}/state.json"), f)
        self.assertEqual(self.git(self.records, "rev-parse", f"main~2:{META}"), records_tree)
        self.assertEqual(self.git(self.home, "rev-list", "--count", "main"), str(int(commits) + 1))
        self.assertEqual(self.git(self.home, "rev-parse", "main~1"), old_main)
        touched = self.git(self.home, "diff", "--name-only", "main~1", "main").splitlines()
        self.assertTrue(touched and all(x.startswith(f"{META}/") for x in touched), touched)
        self.assertEqual(self.code_entries(), entries)  # the code's tree is the same
        self.assertFalse((self.home / META).exists())
        self.assertEqual(self.registered(), str(self.records))
        state = json.loads((self.records / META / "state.json").read_text())
        self.assertEqual(state["ident"], str(self.home / META))
        self.assertEqual(state["code"], "../app")
        self.assertEqual(state["quests"]["done"]["repo"], "../app")
        self.assertEqual(state["suite"], "python3 app.py")  # the unsuffixed keys name `code`'s repository
        self.assertNotIn("suites", state)
        mapped = (self.records / META / "migrated-commits.txt").read_text().split()
        self.assertEqual(len(mapped), 2 * len(before))
        self.assertEqual(self.git(self.records, "status", "--porcelain"), "")
        self.assertFalse((self.records / ".git" / "objects" / "info" / "alternates").exists())

    def test_rerun_does_nothing(self) -> None:
        self.history()
        self.ok(self.home, "migrate")
        heads = (self.git(self.home, "rev-parse", "main"), self.git(self.records, "rev-parse", "main"))
        state = (self.records / META / "state.json").read_bytes()
        out = self.ok(self.home, "migrate").out
        self.assertIn("demo: migrated at", out)
        self.assertEqual((self.git(self.home, "rev-parse", "main"), self.git(self.records, "rev-parse", "main")), heads)
        self.assertEqual((self.records / META / "state.json").read_bytes(), state)
        self.assertEqual(self.registered(), str(self.records))
        self.assertIn("already apart", self.ok(self.records, "migrate").out)  # the records home itself

    def test_resumes_after_the_copy_and_after_the_switch(self) -> None:
        self.history()
        self.env["CAMPAIGN_MIGRATE_STOP"] = "copy"
        self.ok(self.home, "migrate")
        self.assertEqual((self.marker()["step"], self.registered()), ("copied", str(self.home)))  # M1
        self.assertIn("would point demo at", self.ok(self.home, "migrate", "--dry-run").out)
        self.ok(self.home, "config", "ci_later=weekly")  # a record written between the copy and the rerun
        self.env["CAMPAIGN_MIGRATE_STOP"] = "switch"
        self.ok(self.home, "migrate")
        self.assertEqual((self.marker()["step"], self.registered()), ("switched", str(self.records)))  # M2
        self.assertTrue((self.home / META / "state.json").exists())  # main still tracks the records
        self.assertEqual(json.loads((self.records / META / "state.json").read_text())["ci_later"], ["weekly"])
        del self.env["CAMPAIGN_MIGRATE_STOP"]
        self.ok(self.home, "migrate")
        self.assertEqual(
            self.git(self.records, "rev-parse", f"main~2:{META}"), self.git(self.home, "rev-parse", f"main~1:{META}")
        )
        self.assertFalse((self.home / META).exists())

    def test_refusals_change_nothing(self) -> None:
        self.history()
        (self.home / "app.py").write_text("print(3)\n")
        self.fails(self.home, "migrate", match="uncommitted changes: app.py")
        self.git(self.home, "checkout", "--", "app.py")
        self.fails(self.home, "migrate", "--to", str(self.root / "elsewhere" / "records"), match="is not a sibling")
        self.records.mkdir()
        self.fails(self.home, "migrate", match="holds no copy of")
        self.records.rmdir()
        loose = self.home / META / "reviews" / "fix-design.md"  # a record main does not track would stay behind
        loose.parent.mkdir(exist_ok=True)
        loose.write_text("review\n")
        self.fails(self.home, "migrate", match="untracked records: .campaign/demo/reviews/fix-design.md")
        loose.unlink()
        wt = self.started("fix")
        (wt / META / "journal" / "fix.md").write_text("State: working\n")
        self.fails(self.home, "migrate", match="fix's journal has uncommitted changes")
        self.assertFalse(self.records.exists())
        self.assertEqual(self.registered(), str(self.home))

    def in_flight(self) -> tuple[Path, Path]:
        """A quest of the code (fix) and one of a third repository (lib), started, each journal committed."""
        flag = self.root / "go"
        wt = self.started("fix", files="app.py", check=f"unit=while [ ! -f {flag} ]; do sleep 0.2; done")
        self.commit(wt, {f"{META}/journal/fix.md": "State: fixing it\n\n## Next\n\n1. Fix it.\n"}, "fix journal")
        self.commit(wt, {"app.py": "print('fixed')\n"}, "fix it")
        self.repo("strata", {"lib.py": "X = 1\n"})
        self.ok(
            self.home, "new", "lib", "--title", "lib", "--risk", "low", "--repo", "../strata", "--check", "unit=true"
        )
        self.ok(self.home, "start", "lib")
        old = self.root / "app-wt" / "demo" / "lib"
        self.commit(old, {f"{META}/journal/lib.md": "State: working on lib\n"}, "lib journal")
        return wt, old

    def test_in_flight_quests_move_and_land(self) -> None:
        wt, old = self.in_flight()
        self.ok(self.home, "verify", "fix")  # its check runs (or waits) across the move
        self.ok(self.home, "migrate")
        jwt = self.root / "app-campaign-wt" / "demo"
        self.assertEqual(
            (jwt / "fix" / META / "journal" / "fix.md").read_text(), "State: fixing it\n\n## Next\n\n1. Fix it.\n"
        )
        self.assertEqual((jwt / "lib" / META / "journal" / "lib.md").read_text(), "State: working on lib\n")
        forked = self.git(self.home, "merge-base", "main", "quest/demo/fix")  # the branch brings no record to main
        self.assertEqual(self.git(self.home, "diff", "--name-only", forked, "quest/demo/fix", "--", ".campaign"), "")
        self.assertFalse(old.exists())
        self.assertFalse(self.git(self.home, "branch", "--list", "quest/demo/lib"))
        self.git(self.home, "rev-parse", "--verify", "refs/campaign/migrated/heads/quest/demo/lib")
        state = json.loads((self.records / META / "state.json").read_text())
        self.assertEqual(state["quests"]["fix"]["journal"], "../app-campaign-wt/demo/fix")
        self.assertEqual(state["quests"]["lib"]["journal"], "../app-campaign-wt/demo/lib")
        self.assertIn("app-campaign-wt/demo/fix", self.ok(wt, "get", "fix", "journal").out)  # read from its worktree
        self.assertIn("journal: fixing it", self.ok(wt, "status").out)  # the journal, from the records home
        self.assertIn("lib", self.ok(self.root / "strata-wt" / "demo" / "lib", "brief").out)
        (self.root / "go").touch()
        self.ok(self.records, "wait", "--quest", "fix", "--timeout", "90", timeout=120)
        self.ok(self.records, "land", "fix")  # the job queued before the move counts
        self.assertEqual(self.git(self.home, "show", "main:app.py"), "print('fixed')")
        self.assertEqual(self.git(self.home, "ls-tree", "-r", "--name-only", "main", ".campaign"), "")
        self.assertIn("Fix it.", self.git(self.records, "show", f"main:{META}/journal/fix.md"))
        self.assertEqual(
            json.loads((self.records / META / "state.json").read_text())["quests"]["fix"]["status"], "landed"
        )

    def marker(self) -> dict[str, Any]:
        return json.loads((self.records / META / "state.json").read_text())["migrated"]

    def shape(self) -> list[str]:
        """Each repository's main, worktrees and branches."""
        asks = (("rev-parse", "main"), ("worktree", "list"), ("branch", "--list"))
        return [self.git(repo, *ask) for repo in (self.home, self.records) for ask in asks]

    def mail(self, repo: Path) -> list[str]:
        """The texts of the messages waiting in REPO's `.git`, the lead's and every quest's."""
        found = [json.loads(f.read_text()) for f in (repo / ".git" / MAIL).rglob("msg-*.json")]
        return sorted(m["text"] for m in found if "settles" not in m)  # but those the tool left by itself

    def peer_message(self, text: str, imported: bool = True) -> None:
        """A message for the lead from a campaign on another machine, IMPORTED from its outbox by a wait."""
        bare = self.root / "far.git"
        self.git(self.root, "init", "-q", "--bare", str(bare))
        far = self.repo("far", {"f.py": "1\n"})
        self.git(far, "remote", "add", "origin", str(bare))
        here = self.env["CAMPAIGN_JOBS"]
        self.env["CAMPAIGN_JOBS"] = str(self.root / "far-machine" / "jobs")  # its registry is beside it
        self.ok(far, "init", "--name", "far")
        self.ok(far, "config", f"peers=demo={self.root / 'demo.git'}")
        self.ok(far, "message", "demo:", text, "--from", "explorer")
        self.env["CAMPAIGN_JOBS"] = here
        self.ok(self.home, "config", f"peers=far={bare}")
        self.env["CAMPAIGN_PEER_SECONDS"] = "0"
        if imported:
            self.assertIn(text, self.ok(self.home, "wait", "--commits", "--timeout", "30").out)

    def test_messages_and_machine_files_move_with_the_records(self) -> None:
        wt = self.started("fix")
        self.ok(self.root, "message", "demo:", "the runner moved", "--from", "owner")
        self.ok(self.home, "message", "fix", "cache the parse", "--from", "owner")
        self.peer_message("the encoder drops the last byte")
        texts = ["cache the parse", "the encoder drops the last byte", "the runner moved"]
        self.assertEqual(self.mail(self.home), texts)
        ident, old, new = str(self.home / META), self.home / ".git", self.records / ".git"
        imported = (old / MAIL / "imported.json").read_bytes()
        self.assertEqual(len(json.loads(imported)["uids"]), 1)
        entries: dict[str, Any] = {}
        for ledger in LEDGERS:  # this campaign's entry, and another's that stays
            held = json.loads((old / ledger).read_text()) if (old / ledger).exists() else {}
            entries[ledger] = held.setdefault(ident, {"todo": {}})
            (old / ledger).write_text(json.dumps({**held, "/elsewhere/.campaign/x": {}}))
        self.ok(self.home, "migrate")
        for ledger in LEDGERS:
            self.assertEqual(json.loads((new / ledger).read_text()), {ident: entries[ledger]}, ledger)
            self.assertEqual(json.loads((old / ledger).read_text()), {"/elsewhere/.campaign/x": {}}, ledger)
        self.assertFalse((old / MAIL).exists())
        self.assertEqual((new / MAIL / "imported.json").read_bytes(), imported)
        self.assertEqual(self.mail(self.records), texts)
        self.assertIn("the runner moved", self.ok(self.records, "brief").out)
        self.assertIn("unanswered messages: msg-1", self.ok(wt, "brief").out)  # it still gates fix's landing
        self.run_cli(self.records, "wait", "--commits", "--timeout", "5")  # an exchange with the peer
        self.assertEqual(self.mail(self.records), texts)  # no peer's message is imported again
        self.ok(self.home, "migrate", "--undo")
        self.assertFalse((new / MAIL).exists())
        self.assertEqual(self.mail(self.home), texts)
        self.assertEqual(json.loads((old / MAIL / "imported.json").read_text()), json.loads(imported))
        for ledger in LEDGERS:
            self.assertIn(ident, json.loads((old / ledger).read_text()), ledger)
            self.assertNotIn(ident, json.loads((new / ledger).read_text()), ledger)
        self.assertIn("the runner moved", self.ok(self.home, "brief").out)

    def test_a_message_the_move_left_behind_keeps_a_free_id(self) -> None:
        self.ok(self.root, "message", "demo:", "before the move", "--from", "owner")
        self.env["CAMPAIGN_MIGRATE_STOP"] = "switch"
        self.ok(self.home, "migrate")
        del self.env["CAMPAIGN_MIGRATE_STOP"]
        old, new = self.home / ".git" / MAIL / "@", self.records / ".git" / MAIL / "@"
        moved = json.loads((new / "msg-1.json").read_text())
        old.mkdir(parents=True)  # as a crash in the move leaves it: a message behind, and one left since under its id
        (old / "msg-1.json").write_text(json.dumps({**moved, "text": "left behind"}))
        (old.parent / "imported.json").write_text(json.dumps({"uids": ["far-1"]}))
        (new.parent / "imported.json").write_text(json.dumps({"uids": ["far-2"]}))
        self.ok(self.home, "migrate")
        self.assertEqual(self.mail(self.records), ["before the move", "left behind"])
        self.assertEqual(json.loads((new / "msg-1.json").read_text()), moved)
        self.assertEqual(json.loads((new / "msg-2.json").read_text()), {**moved, "id": "msg-2", "text": "left behind"})
        self.assertEqual(json.loads((new.parent / "imported.json").read_text()), {"uids": ["far-1", "far-2"]})
        self.assertFalse(old.parent.exists())
        self.assertIn("left behind", self.ok(self.records, "brief").out)

    def test_the_outbox_follows_the_records_and_comes_back(self) -> None:
        self.ok(self.home, "config", "peers=far=/nowhere")
        self.ok(self.home, "message", "far:", "one", "--from", "lead")
        self.env["CAMPAIGN_MIGRATE_STOP"] = "copy"
        self.ok(self.home, "migrate")
        del self.env["CAMPAIGN_MIGRATE_STOP"]
        copied = self.git(self.records, "rev-parse", OUTBOX)
        self.ok(self.home, "message", "far:", "two", "--from", "lead")  # M1: sent from the code after the copy
        sent = self.git(self.home, "rev-parse", OUTBOX)
        self.assertNotEqual(sent, copied)
        self.ok(self.home, "migrate")
        self.assertEqual(self.git(self.records, "rev-parse", OUTBOX), sent)
        self.ok(self.records, "message", "far:", "three", "--from", "lead")
        later = self.git(self.records, "rev-parse", OUTBOX)
        self.assertEqual(self.git(self.records, "rev-parse", f"{later}~1"), sent)
        self.assertIn("demo: migrated at", self.ok(self.home, "migrate").out)  # a rerun never takes the home's back
        self.assertEqual(self.git(self.records, "rev-parse", OUTBOX), later)
        self.ok(self.home, "migrate", "--undo")
        self.assertEqual(self.git(self.home, "rev-parse", OUTBOX), later)

    def test_a_rerun_recreates_no_cleaned_up_journal(self) -> None:
        wt = self.started("fix")
        self.commit(wt, {f"{META}/journal/fix.md": "State: working\n"}, "fix journal")
        self.ok(self.home, "migrate")
        self.assertEqual(self.marker()["moving"], [])  # each in-flight mark went as its quest moved
        self.assertEqual([*self.marker()["flying"]], ["fix"])  # what --undo puts back
        jwt = self.root / "app-campaign-wt" / "demo" / "fix"
        self.git(self.records, "worktree", "remove", "--force", str(jwt))  # as its landing cleans up
        self.git(self.records, "branch", "-q", "-D", "quest/demo/fix")
        before = self.shape()
        self.assertIn("demo: migrated at", self.ok(self.home, "migrate").out)
        self.assertEqual(self.shape(), before)
        self.assertFalse(jwt.exists())

    def test_a_quest_gone_since_the_switch_is_not_recreated(self) -> None:
        wt = self.started("fix")
        self.commit(wt, {f"{META}/journal/fix.md": "State: working\n"}, "fix journal")
        self.env["CAMPAIGN_MIGRATE_STOP"] = "switch"
        self.ok(self.home, "migrate")
        del self.env["CAMPAIGN_MIGRATE_STOP"]
        self.assertEqual(self.marker()["moving"], ["fix"])
        jwt = self.root / "app-campaign-wt" / "demo" / "fix"
        self.git(self.records, "worktree", "remove", "--force", str(jwt))
        self.git(self.records, "branch", "-q", "-D", "quest/demo/fix")
        self.git(self.home, "worktree", "remove", "--force", str(wt))  # the quest ended before the rerun
        self.assertIn("demo: migrated at", self.ok(self.home, "migrate").out)
        self.assertFalse(jwt.exists())
        self.assertEqual(self.git(self.records, "branch", "--list", "quest/demo/fix"), "")
        self.assertEqual(self.marker()["moving"], [])
        self.assertFalse((self.home / META).exists())

    def test_a_resume_refuses_a_checkout_that_changed(self) -> None:
        self.history()
        wt = self.started("fix")
        self.env["CAMPAIGN_MIGRATE_STOP"] = "copy"
        self.ok(self.home, "migrate")
        (wt / META / "journal" / "fix.md").write_text("State: working\n")  # M1: a journal written since the copy
        self.fails(self.home, "migrate", match="fix's journal has uncommitted changes")
        self.git(wt, "checkout", "--", META)
        self.git(self.home, "checkout", "-q", "-b", "side")
        self.fails(self.home, "migrate", match="is on side, not main")
        self.assertEqual(self.registered(), str(self.home))  # still M1
        self.git(self.home, "checkout", "-q", "main")
        self.env["CAMPAIGN_MIGRATE_STOP"] = "switch"
        self.ok(self.home, "migrate")
        del self.env["CAMPAIGN_MIGRATE_STOP"]
        self.assertEqual(self.registered(), str(self.records))  # M2
        self.git(self.home, "checkout", "-q", "side")
        heads = [self.git(self.home, "rev-parse", ref) for ref in ("main", "side", "quest/demo/fix")]
        self.fails(self.home, "migrate", match="is on side, not main")
        self.assertEqual([self.git(self.home, "rev-parse", ref) for ref in ("main", "side", "quest/demo/fix")], heads)
        self.git(self.home, "checkout", "-q", "main")
        loose = self.home / META / "reviews" / "done-design.md"
        loose.parent.mkdir(exist_ok=True)
        loose.write_text("review\n")
        self.fails(self.home, "migrate", match="untracked records: .campaign/demo/reviews/done-design.md")
        self.assertEqual([self.git(self.home, "rev-parse", ref) for ref in ("main", "side", "quest/demo/fix")], heads)
        loose.unlink()
        self.assertIn("demo: migrated at", self.ok(self.home, "migrate").out)
        self.assertEqual(self.git(self.home, "ls-tree", "-r", "--name-only", "main", ".campaign"), "")
        self.assertEqual(self.git(self.home, "rev-parse", "side"), heads[1])

    def test_a_quest_landed_since_the_move_stays_as_it_landed(self) -> None:
        """A rerun and an undo after a real landing: neither brings its journal's worktree or branch back."""
        wt = self.started("fix", files="app.py", check="unit=true")
        self.commit(wt, {f"{META}/journal/fix.md": "State: fixing it\n\n## Next\n\n1. Fix it.\n"}, "fix journal")
        self.commit(wt, {"app.py": "print('fixed')\n"}, "fix it")
        self.ok(self.home, "migrate")
        self.ok(self.records, "verify", "fix")
        self.ok(self.records, "wait", "--quest", "fix", "--timeout", "90", timeout=120)
        self.ok(self.records, "land", "fix")
        jwt = self.root / "app-campaign-wt" / "demo" / "fix"
        self.assertFalse(jwt.exists())
        before = self.shape()
        self.assertIn("demo: migrated at", self.ok(self.home, "migrate").out)
        self.assertEqual(self.shape(), before)
        landed = self.git(self.records, "show", f"main:{META}/journal/fix.md")
        self.assertIn("Fix it.", landed)
        self.assertIn("records back on main", self.ok(self.home, "migrate", "--undo").out)
        self.assertEqual(self.git(self.home, "show", f"main:{META}/journal/fix.md"), landed)
        self.assertEqual(
            json.loads(self.git(self.home, "show", f"main:{META}/state.json"))["quests"]["fix"]["status"], "landed"
        )
        self.assertEqual(self.git(self.home, "branch", "--list", "quest/demo/fix"), "")
        self.assertEqual(self.git(self.home, "status", "--porcelain"), "")
        self.assertIn("demo", self.ok(self.home, "status").out)

    def test_undo_holds_the_records_homes_lock_and_refuses_a_quest_started_since(self) -> None:
        self.history()
        self.ok(self.home, "migrate")
        heads = (self.git(self.home, "rev-parse", "main"), self.git(self.records, "rev-parse", "main"))
        with open(self.records / ".git" / "campaign.lock", "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)  # a command writing the records, for as long as it takes
            with self.assertRaises(subprocess.TimeoutExpired):
                self.run_cli(self.home, "migrate", "--undo", timeout=10)
        self.assertEqual((self.git(self.home, "rev-parse", "main"), self.git(self.records, "rev-parse", "main")), heads)
        self.assertEqual(self.registered(), str(self.records))
        self.ok(self.records, "new", "late", "--title", "late", "--risk", "low", "--check", "unit=true")
        self.ok(self.records, "start", "late")
        heads = (self.git(self.home, "rev-parse", "main"), self.git(self.records, "rev-parse", "main"))
        self.fails(self.home, "migrate", "--undo", match="late started since the move: land or drop it first")
        self.assertEqual((self.git(self.home, "rev-parse", "main"), self.git(self.records, "rev-parse", "main")), heads)
        self.assertEqual(self.registered(), str(self.records))

    def test_undo_after_the_move(self) -> None:
        for stop in ("switch", ""):
            with self.subTest(stop=stop):
                if stop:
                    wt = self.started("fix")
                    self.commit(wt, {f"{META}/journal/fix.md": "State: working\n"}, "fix journal")
                    self.env["CAMPAIGN_MIGRATE_STOP"] = stop
                self.ok(self.home, "migrate")
                self.env.pop("CAMPAIGN_MIGRATE_STOP", None)
                self.ok(self.records, "config", "ci_later=weekly")  # written in the records home after the move
                jwt = self.root / "app-campaign-wt" / "demo" / "fix"
                self.commit(jwt, {f"{META}/journal/fix.md": f"State: moved {stop}\n"}, "journal in HOME")
                self.assertIn("records back on main", self.ok(self.home, "migrate", "--undo").out)
                self.assertEqual(self.registered(), str(self.home))
                state = json.loads(self.git(self.home, "show", f"main:{META}/state.json"))
                self.assertEqual(state["ci_later"], ["weekly"])
                self.assertEqual(state["quests"]["fix"]["repo"], ".")
                self.assertNotIn("journal", state["quests"]["fix"])
                self.assertEqual(state["suite"], "python3 app.py")
                for key in ("code", "migrated", "ident"):
                    self.assertNotIn(key, state)
                self.assertEqual(
                    self.git(self.home, "show", f"quest/demo/fix:{META}/journal/fix.md"), f"State: moved {stop}".strip()
                )
                self.assertIn("demo", self.ok(self.wt("fix"), "status").out)
                self.assertFalse(jwt.exists())
                self.fails(self.home, "migrate", match="holds no copy of")  # HOME keeps its history: never discarded
                shutil.rmtree(self.records)
                self.git(self.home, "worktree", "prune")

    # -- round 3: the marker is the progress record; writers and the switch; undo's resume; crash windows

    def pointer(self, wt: Path) -> list[str]:
        """The records home and campaign a worktree's own git directory names."""
        return (Path(self.git(wt, "rev-parse", "--absolute-git-dir")) / "campaign-home").read_text().split()

    def git_at(self) -> str:
        """A PATH whose `git` first runs $GIT_AT_DO when an argument is $GIT_AT: one command placed at a step
        of another, as a slow disk or a second agent places it."""
        folder = self.root / "git-at"
        folder.mkdir()
        real = shutil.which("git", path=self.env["PATH"])
        wrapper = f'#!/bin/sh\nfor a in "$@"; do [ "$a" = "$GIT_AT" ] && sh -c "$GIT_AT_DO"; done\nexec {real} "$@"\n'
        (folder / "git").write_text(wrapper)
        (folder / "git").chmod(0o755)
        return f"{folder}{os.pathsep}{self.env['PATH']}"

    def test_an_undo_that_died_continues_and_keeps_the_records_home(self) -> None:
        """Finding 1: undo's progress is the marker's, so its rerun goes on; it never takes the home for a copy."""
        for pid in ("fix", "more"):
            wt = self.started(pid, files=f"{pid}.py")
            self.commit(wt, {f"{META}/journal/{pid}.md": "State: working\n"}, f"{pid} journal")
        self.ok(self.home, "migrate")
        jwt = self.root / "app-campaign-wt" / "demo"
        for pid in ("fix", "more"):
            self.commit(jwt / pid, {f"{META}/journal/{pid}.md": f"State: {pid} in HOME\n"}, "journal in HOME")
        self.ok(self.records, "message", "demo:", "after the move", "--from", "owner")
        lock = Path(self.git(self.wt("fix"), "rev-parse", "--absolute-git-dir")) / "index.lock"
        lock.touch()  # its contributor's git holds the first quest's index
        self.fails(self.home, "migrate", "--undo", match="index.lock")
        self.assertEqual((self.marker()["step"], self.marker()["back"]), ("returned", ["fix", "more"]))
        self.assertEqual(self.registered(), str(self.home))  # the registry names the code: no progress is read from it
        lock.unlink()
        self.assertIn("records back on main", self.ok(self.home, "migrate", "--undo").out)
        self.assertTrue(self.records.is_dir())
        self.assertEqual((self.marker()["step"], self.marker()["back"]), ("undone", []))
        for pid in ("fix", "more"):
            journal = self.git(self.home, "show", f"quest/demo/{pid}:{META}/journal/{pid}.md")
            self.assertEqual(journal, f"State: {pid} in HOME")
            self.assertEqual(self.pointer(self.wt(pid)), [str(self.home), "demo"])
            self.assertFalse((jwt / pid).exists())
        self.assertEqual(self.mail(self.home), ["after the move"])
        self.assertIn("nothing to undo", self.ok(self.home, "migrate", "--undo").out)

    def test_the_home_refuses_commands_once_its_records_went_back(self) -> None:
        """Finding 1's class: after an undo no command reads or writes the copy, so none registers it again."""
        self.history()
        self.ok(self.home, "migrate")
        self.ok(self.home, "migrate", "--undo")
        head = self.git(self.records, "rev-parse", "main")
        self.fails(self.records, "status", match=f"demo's records are back in {self.home}")
        self.fails(self.records, "config", "ci_later=weekly", match=f"demo's records are back in {self.home}")
        self.assertEqual((self.git(self.records, "rev-parse", "main"), self.registered()), (head, str(self.home)))
        self.ok(self.home, "config", "ci_later=weekly")
        self.assertEqual(self.registered(), str(self.home))

    def test_undo_never_removes_a_copy_that_holds_records(self) -> None:
        """Finding 1's class: a home is removed only while it is the copy and nothing more."""
        self.history()
        self.env["CAMPAIGN_MIGRATE_STOP"] = "copy"
        self.ok(self.home, "migrate")
        del self.env["CAMPAIGN_MIGRATE_STOP"]
        self.ok(self.records, "config", "ci_later=weekly")  # written in the copy before the switch
        self.assertEqual(self.marker()["step"], "copied")
        self.assertIn("records back on main", self.ok(self.home, "migrate", "--undo").out)
        self.assertTrue(self.records.is_dir())
        self.assertEqual(json.loads(self.git(self.home, "show", f"main:{META}/state.json"))["ci_later"], ["weekly"])
        shutil.rmtree(self.records)
        self.env["CAMPAIGN_MIGRATE_STOP"] = "copy"
        self.ok(self.home, "migrate")
        self.assertIn("removed the copy", self.ok(self.home, "migrate", "--undo").out)  # the copy and nothing more
        self.assertFalse(self.records.exists())

    def test_a_copy_that_holds_records_is_never_copied_over(self) -> None:
        """Finding 1's class, at the copy made again: main changed the records, and the home holds some too."""
        self.history()
        self.env["CAMPAIGN_MIGRATE_STOP"] = "copy"
        self.ok(self.home, "migrate")
        del self.env["CAMPAIGN_MIGRATE_STOP"]
        self.commit(self.records, {f"{META}/PLAN.md": "# plan\n\nWritten in the copy.\n"}, "campaign: plan in HOME")
        self.ok(self.home, "config", "ci_later=weekly")  # and a record on the code's main since the copy
        heads = (self.git(self.home, "rev-parse", "main"), self.git(self.records, "rev-parse", "main"))
        self.fails(self.home, "migrate", match="both hold records written since the copy")
        self.assertEqual((self.git(self.home, "rev-parse", "main"), self.git(self.records, "rev-parse", "main")), heads)
        self.assertIn("Written in the copy.", (self.records / META / "PLAN.md").read_text())
        self.fails(self.home, "migrate", "--undo", match="both hold records written since the copy")
        self.assertEqual((self.git(self.home, "rev-parse", "main"), self.git(self.records, "rev-parse", "main")), heads)

    def test_a_write_that_waited_on_the_move_runs_in_the_records_home(self) -> None:
        """Finding 2: a write finds the code checkout during the copy and waits on its lock; once the switch
        is done it writes where the records are, and a rerun still finds the home with all it holds."""
        wt = self.started("fix")
        self.commit(wt, {f"{META}/journal/fix.md": "State: working\n"}, "fix journal")
        self.ok(self.root, "message", "demo:", "before the move", "--from", "owner")
        path, found = self.git_at(), self.root / "found"
        hold = f"while [ ! -f {found} ]; do sleep 0.05; done"  # the copy waits until the write found its place
        moving = subprocess.Popen(
            [sys.executable, str(CAMPAIGN), "migrate"],
            cwd=self.home,
            env={
                **self.env,
                "PATH": path,
                "CAMPAIGN_MIGRATE_STOP": "switch",
                "GIT_AT": "fast-import",
                "GIT_AT_DO": hold,
            },
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        self.addCleanup(moving.kill)
        self.wait_until((self.root / "app-campaign.migrating").exists)  # it holds the code's lock
        code_main = self.git(self.home, "rev-parse", "main")
        write = subprocess.run(
            [sys.executable, str(CAMPAIGN), "config", "ci_later=weekly"],
            cwd=self.home,  # `writing` asks for the toplevel last, before it takes the lock
            env={**self.env, "PATH": path, "GIT_AT": "--show-toplevel", "GIT_AT_DO": f"touch {found}"},
            capture_output=True,
            text=True,
            timeout=120,
        )
        out = moving.communicate(timeout=120)[0]
        self.assertEqual((moving.returncode, write.returncode), (0, 0), out + write.stdout + write.stderr)
        self.assertEqual(json.loads((self.records / META / "state.json").read_text()).get("ci_later"), ["weekly"])
        self.assertEqual(self.git(self.home, "rev-parse", "main"), code_main)  # nothing written in the code
        self.assertEqual((self.marker()["step"], self.registered()), ("switched", str(self.records)))
        jwt = self.root / "app-campaign-wt" / "demo" / "fix"
        self.commit(jwt, {f"{META}/journal/fix.md": "State: written in HOME at M2\n"}, "journal in HOME")
        self.assertIn("demo: migrated at", self.ok(self.home, "migrate").out)
        self.assertEqual(self.mail(self.records), ["before the move"])
        self.assertEqual(
            self.git(self.records, "show", f"quest/demo/fix:{META}/journal/fix.md"), "State: written in HOME at M2"
        )
        self.assertIn(str(jwt), self.git(self.records, "worktree", "list"))
        self.assertEqual(json.loads((self.records / META / "state.json").read_text())["ci_later"], ["weekly"])

    def test_undo_refuses_an_uncommitted_journal(self) -> None:
        """Finding 3: undo refuses what it would discard, as migrate does, and changes nothing."""
        wt = self.started("fix")
        self.commit(wt, {f"{META}/journal/fix.md": "State: working\n"}, "fix journal")
        self.ok(self.home, "migrate")
        jwt = self.root / "app-campaign-wt" / "demo" / "fix"
        (jwt / META / "journal" / "fix.md").write_text("State: not committed yet\n")
        before = (self.shape(), self.registered(), self.marker(), self.pointer(wt))
        self.fails(self.home, "migrate", "--undo", match=f"fix's journal has uncommitted changes in {jwt}")
        self.assertEqual((self.shape(), self.registered(), self.marker(), self.pointer(wt)), before)
        self.assertEqual((jwt / META / "journal" / "fix.md").read_text(), "State: not committed yet\n")

    def test_undo_refuses_an_uncommitted_record_in_a_quests_worktree(self) -> None:
        """Finding 3's other site: undo checks main's records out in each quest's worktree, over nothing."""
        wt = self.started("fix")
        self.commit(wt, {f"{META}/journal/fix.md": "State: working\n"}, "fix journal")
        self.ok(self.home, "migrate")
        (wt / META / "PLAN.md").write_text("# plan\n\nEdited in the quest's worktree.\n")
        before = (self.shape(), self.registered(), self.marker(), self.pointer(wt))
        self.fails(self.home, "migrate", "--undo", match=f"fix's records have uncommitted changes in {wt}")
        self.assertEqual((self.shape(), self.registered(), self.marker(), self.pointer(wt)), before)
        self.assertEqual((wt / META / "PLAN.md").read_text(), "# plan\n\nEdited in the quest's worktree.\n")

    def test_a_journal_committed_in_the_code_during_the_move_reaches_the_home(self) -> None:
        """Finding 4: what a quest's branch holds since the copy is carried before `keep_base` resets it."""
        wt = self.started("fix")
        self.commit(wt, {f"{META}/journal/fix.md": "State: working\n"}, "fix journal")
        self.env["CAMPAIGN_MIGRATE_STOP"] = "switch"
        self.ok(self.home, "migrate")
        del self.env["CAMPAIGN_MIGRATE_STOP"]
        self.commit(wt, {f"{META}/journal/fix.md": "State: committed at M2, at the path it was given\n"}, "journal")
        jwt = self.root / "app-campaign-wt" / "demo" / "fix"
        (jwt / META / "journal" / "fix.md").write_text("State: and one not committed, in HOME\n")
        self.fails(self.home, "migrate", match=f"fix's journal has uncommitted changes in {jwt}, and one committed in")
        self.assertEqual((jwt / META / "journal" / "fix.md").read_text(), "State: and one not committed, in HOME\n")
        self.git(jwt, "checkout", "--", META)
        out = self.ok(self.home, "migrate").out
        self.assertIn(f"fix: the journal committed in {wt} since the copy is now in {jwt}", out)
        text = "State: committed at M2, at the path it was given"
        self.assertEqual(self.git(self.records, "show", f"quest/demo/fix:{META}/journal/fix.md"), text)
        self.assertEqual((jwt / META / "journal" / "fix.md").read_text(), text + "\n")
        forked = self.git(self.home, "merge-base", "main~1", "quest/demo/fix")  # the branch keeps its base's records
        self.assertEqual(self.git(self.home, "diff", "--name-only", forked, "quest/demo/fix", "--", ".campaign"), "")

    def test_undo_of_a_stopped_move_keeps_a_journal_committed_in_the_code(self) -> None:
        """Finding 4's site in undo: a journal still moving goes back as the newest of the two places holds it."""
        wt = self.started("fix")
        self.commit(wt, {f"{META}/journal/fix.md": "State: working\n"}, "fix journal")
        self.env["CAMPAIGN_MIGRATE_STOP"] = "switch"
        self.ok(self.home, "migrate")
        del self.env["CAMPAIGN_MIGRATE_STOP"]
        self.commit(wt, {f"{META}/journal/fix.md": "State: committed at M2, at the path it was given\n"}, "journal")
        self.assertIn("records back on main", self.ok(self.home, "migrate", "--undo").out)
        text = "State: committed at M2, at the path it was given"
        self.assertEqual(self.git(self.home, "show", f"quest/demo/fix:{META}/journal/fix.md"), text)
        self.assertEqual(self.git(self.records, "show", f"quest/demo/fix:{META}/journal/fix.md"), text)
        self.assertEqual(self.git(wt, "status", "--porcelain"), "")

    def test_a_library_quests_journal_committed_during_the_move_reaches_the_home(self) -> None:
        """Finding 4's other site: a journal's worktree in the code repository goes only once it is carried."""
        _, old = self.in_flight()
        self.env["CAMPAIGN_MIGRATE_STOP"] = "sweep"
        self.ok(self.home, "migrate")
        del self.env["CAMPAIGN_MIGRATE_STOP"]
        self.commit(old, {f"{META}/journal/lib.md": "State: committed after the switch\n"}, "lib journal")
        (old / META / "journal" / "lib.md").write_text("State: and not committed\n")
        self.fails(self.home, "migrate", match=f"lib's journal has uncommitted changes in {old}")
        self.assertTrue(old.exists())
        self.git(old, "checkout", "--", META)
        self.ok(self.home, "migrate")
        self.assertFalse(old.exists())
        self.assertEqual(
            self.git(self.records, "show", f"quest/demo/lib:{META}/journal/lib.md"), "State: committed after the switch"
        )

    def test_a_message_sent_while_the_journals_move_reaches_the_home(self) -> None:
        """Finding 5: every quest worktree names the home before the mail moves, so none writes where it was."""
        wt = self.started("fix")
        self.ok(self.root, "message", "demo:", "before the move", "--from", "owner")
        self.env["CAMPAIGN_MIGRATE_STOP"] = "sweep"
        self.ok(self.home, "migrate")
        del self.env["CAMPAIGN_MIGRATE_STOP"]
        self.assertEqual(self.pointer(wt), [str(self.records), "demo"])
        self.ok(wt, "message", "demo:", "from the quest, mid-move", "--from", "fix")
        self.assertEqual(self.mail(self.records), ["before the move", "from the quest, mid-move"])
        self.assertFalse((self.home / ".git" / MAIL).exists())
        self.ok(self.home, "migrate")
        self.assertEqual(self.mail(self.records), ["before the move", "from the quest, mid-move"])

    def sent_across(self, *message: str, move: str = "migrate", at: str = "fast-import") -> tuple[int, str]:
        """Sends MESSAGE from the place the records leave while MOVE is held at its git step AT, before its
        flip and under its locks: the send found that place and waits for the move. Its exit and output,
        once the move is done."""
        found, go = self.root / "found", self.root / "go"
        moving = subprocess.Popen(
            [sys.executable, str(CAMPAIGN), *move.split()],
            cwd=self.home,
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
        self.addCleanup(moving.kill)
        self.wait_until(found.exists)
        send = subprocess.Popen(
            [sys.executable, str(CAMPAIGN), "message", *message],
            cwd=self.home if move == "migrate" else self.records,
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        self.addCleanup(send.kill)
        with self.assertRaises(subprocess.TimeoutExpired, msg="the send did not wait for the move"):
            send.wait(timeout=3)
        go.touch()
        out = moving.communicate(timeout=120)[0]
        said = send.communicate(timeout=120)[0]
        self.assertEqual(moving.returncode, 0, out)
        return send.returncode, said

    def test_a_message_sent_across_the_move_waits_for_it_and_reaches_the_home(self) -> None:
        """Finding 5's cause: a send that found the code's `.git` before the flip wrote there after the run's
        last sweep. It takes its place's lock, shared, and locates again, as a write does."""
        self.started("fix")
        self.assertEqual(self.sent_across("demo:", "across the move", "--from", "owner")[0], 0)
        self.assertEqual((self.mail(self.records), self.mail(self.home)), (["across the move"], []))
        self.assertFalse((self.home / ".git" / MAIL).exists())
        self.assertIn("across the move", self.ok(self.records, "brief").out)

    def test_a_message_sent_across_the_undo_follows_the_records_back(self) -> None:
        """Finding 5's class, at undo: a send that found the records home before they went back waits for
        the undo and writes where they are; the copy's `.git` takes no message no command reads."""
        self.started("fix")
        self.ok(self.home, "migrate")
        self.ok(self.records, "message", "demo:", "before the undo", "--from", "owner")
        code, said = self.sent_across("demo:", "across the undo", "--from", "owner", move="migrate --undo", at="status")
        self.assertEqual(code, 0, said)
        self.assertEqual((self.mail(self.home), self.mail(self.records)), (["across the undo", "before the undo"], []))
        self.assertIn("across the undo", self.ok(self.home, "brief").out)

    def test_a_send_into_a_home_whose_undo_died_is_refused(self) -> None:
        """Finding 5's class, at an undo that died before its flip: the home is a copy from `undoing` on, and
        a send from a command that found it earlier is refused as every command there, naming the undo."""
        self.history()
        self.ok(self.home, "migrate")
        tool = campaign_module()
        with mock.patch.dict(os.environ, self.env, clear=True):
            c = tool.find_campaign(self.records)
        path = self.records / META / "state.json"
        state = json.loads(path.read_text())
        state["migrated"].update(step="undoing", back=[])  # as the undo's first commit leaves it
        path.write_text(json.dumps(state))
        with mock.patch.dict(os.environ, self.env, clear=True), self.assertRaises(tool.mail.CampaignError) as refused:
            tool.mail.leave_message(c, "", "into the copy", "owner")
        self.assertIn(f"demo's records are on their way back to {self.home}", str(refused.exception))
        self.assertEqual(self.mail(self.records), [])

    def test_a_message_for_a_peer_sent_across_the_move_is_queued_in_the_home(self) -> None:
        """Finding 5's class, at the outbox: the ref a send adds to is the records home's once they moved."""
        self.ok(self.home, "config", "peers=far=/nowhere")
        self.ok(self.home, "message", "far:", "one", "--from", "lead")
        first = self.git(self.home, "rev-parse", OUTBOX)
        self.assertEqual(self.sent_across("far:", "two, across the move", "--from", "lead")[0], 0)
        self.assertEqual(self.git(self.home, "rev-parse", OUTBOX), first)  # nothing added in the code since
        self.assertEqual(self.git(self.records, "rev-parse", f"{OUTBOX}~1"), first)
        queued = self.git(self.records, "ls-tree", "-r", "--name-only", OUTBOX).splitlines()
        texts = sorted(json.loads(self.git(self.records, "show", f"{OUTBOX}:{f}"))["text"] for f in queued)
        self.assertEqual(texts, ["one", "two, across the move"])

    def test_a_peers_message_imported_across_the_move_is_imported_once(self) -> None:
        """Finding 5's class, at the import: a wait that found the code before the move leaves a peer's
        message, and the ledger that says so, where the records are; the next wait imports nothing again."""
        self.peer_message("the encoder drops the last byte", imported=False)
        found, go = self.root / "found", self.root / "go"
        hold = f"touch {found}; while [ ! -f {go} ]; do sleep 0.05; done"  # at the fetch of the peer's outbox
        waiting = subprocess.Popen(
            [sys.executable, str(CAMPAIGN), "wait", "--commits", "--timeout", "20"],
            cwd=self.home,
            env={**self.env, "PATH": self.git_at(), "GIT_AT": "fetch", "GIT_AT_DO": hold},
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        self.addCleanup(waiting.kill)
        self.wait_until(found.exists)
        self.ok(self.home, "migrate")
        go.touch()
        waiting.communicate(timeout=120)  # it read the place the records left: only what it wrote counts
        text = ["the encoder drops the last byte"]
        self.assertEqual((self.mail(self.records), self.mail(self.home)), (text, []))
        ledger = self.records / ".git" / MAIL / "imported.json"
        self.assertEqual(len(json.loads(ledger.read_text())["uids"]) if ledger.exists() else 0, 1)
        self.assertFalse((self.home / ".git" / MAIL).exists())
        self.run_cli(self.records, "wait", "--commits", "--timeout", "5")
        self.assertEqual(self.mail(self.records), text)

    def locks_during(self, step: str) -> Path:
        """Arms `campaign migrate` to ask, at its git step STEP, whether another command could take the records
        home's lock and gate: the file that takes its answers, "held" or "free" each."""
        seen, probe = self.root / "seen", self.root / "taken.py"
        probe.write_text(TAKEN)
        locks = " ".join(str(self.records / ".git" / x) for x in (WRITER, GATE))
        self.env.update(PATH=self.git_at(), GIT_AT=step, GIT_AT_DO=f"{sys.executable} {probe} {locks} >> {seen}")
        return seen

    SWITCHED = "campaign: demo's records are written here from now on"  # the switch's commit in the records home

    def test_a_copy_is_held_from_before_it_is_at_its_path(self) -> None:
        """Re-review N7, D1's class at the first copy: the run takes the copy's lock and gate while it is
        still `DIR.migrating`, so no command finds a home this run does not hold."""
        self.history()
        seen = self.locks_during(self.SWITCHED)
        self.assertIn("demo: migrated at", self.ok(self.home, "migrate").out)
        self.assertEqual(seen.read_text().split(), ["held", "held"])

    def test_a_copy_made_again_is_held_while_the_run_switches_to_it(self) -> None:
        """Re-review D1: at M1 main changed the records, so the run removes the copy and makes it again. The
        lock it held is the removed copy's: it takes the new copy's, and no writer or send joins its switch."""
        self.history()
        self.env["CAMPAIGN_MIGRATE_STOP"] = "copy"
        self.ok(self.home, "migrate")
        del self.env["CAMPAIGN_MIGRATE_STOP"]
        first = (self.records / ".git").stat().st_ino
        self.ok(self.home, "config", "ci_later=weekly")  # a record on the code's main since the copy
        seen = self.locks_during(self.SWITCHED)
        self.assertIn("demo: migrated at", self.ok(self.home, "migrate").out)
        self.assertEqual(json.loads((self.records / META / "state.json").read_text())["ci_later"], ["weekly"])
        self.assertNotEqual((self.records / ".git").stat().st_ino, first)  # the copy was made again
        self.assertEqual(seen.read_text().split(), ["held", "held"])

    def test_a_run_that_waited_while_another_made_the_home_holds_it_too(self) -> None:
        """D1's class, at a second run: it found no records home, waited on the code's lock while the first
        run made one, and takes that home's lock and gate before it goes on."""
        self.history()
        path, found, go = self.git_at(), self.root / "found", self.root / "go"
        first = subprocess.Popen(
            [sys.executable, str(CAMPAIGN), "migrate"],
            cwd=self.home,
            env={
                **self.env,
                "PATH": path,
                "GIT_AT": "fast-import",
                "GIT_AT_DO": f"touch {found}; while [ ! -f {go} ]; do sleep 0.05; done",
            },
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        self.addCleanup(first.kill)
        self.wait_until(found.exists)  # it holds the code's lock, and the home is not there yet
        seen, probe = self.root / "seen", self.root / "taken.py"
        probe.write_text(TAKEN)
        locks = " ".join(str(self.records / ".git" / x) for x in (WRITER, GATE))
        second = subprocess.Popen(
            [sys.executable, "-c", ASKING, str(CAMPAIGN), "migrate"],
            cwd=self.home,
            env={
                **self.env,
                "PATH": path,
                "GIT_AT": OUTBOX,  # the sweep asks for the outbox: the second run is at work in the home
                "GIT_AT_DO": f"{sys.executable} {probe} {locks} >> {seen}",
            },
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        self.addCleanup(second.kill)
        assert second.stdout is not None
        said = ""
        for line in second.stdout:  # it found no home, and waits on the code's lock
            said += line
            if line.startswith("asked") and line.strip().endswith(f"/{self.home.name}/.git/{WRITER}"):
                break
        else:
            self.fail(f"the second run asked for no lock of the code:\n{said}")
        self.assertFalse(self.records.exists())
        go.touch()
        out = first.communicate(timeout=120)[0] + second.communicate(timeout=120)[0]
        self.assertEqual((first.returncode, second.returncode), (0, 0), out)
        answers = seen.read_text().split()
        self.assertEqual((bool(answers), set(answers)), (True, {"held"}), answers)

    def test_the_runs_last_step_takes_a_message_left_during_it(self) -> None:
        """Finding 5: a message a command in flight leaves in the code's `.git` after the switch moves too."""
        self.started("fix")
        late = self.root / "late.json"
        late.write_text(json.dumps({"id": "msg-1", "at": "2026-12-31T00:00:00", "by": "fix", "text": "in flight"}))
        box = self.home / ".git" / MAIL / "@"
        self.env.update(  # as the journal's worktree is made, after the mail moved
            PATH=self.git_at(), GIT_AT="--no-checkout", GIT_AT_DO=f"mkdir -p {box} && cp {late} {box}/msg-1.json"
        )
        self.assertIn("demo: migrated at", self.ok(self.home, "migrate").out)
        self.assertEqual(self.mail(self.records), ["in flight"])
        self.assertFalse((self.home / ".git" / MAIL).exists())

    def test_a_rerun_names_the_home_again_wherever_a_crash_left_it(self) -> None:
        """Finding 6: the pointer and the registry are written on every pass, and never read for progress."""
        self.history()
        self.env["CAMPAIGN_MIGRATE_STOP"] = "switch"
        self.ok(self.home, "migrate")
        del self.env["CAMPAIGN_MIGRATE_STOP"]
        self.ok(self.records, "config", "ci_later=weekly")  # a record only the home holds
        (self.home / ".git" / "campaign-home").unlink()  # as a crash between the two leaves them,
        (self.root / "campaigns" / "demo").write_text(f"{self.home}\n")  # or a write that still named the code
        self.assertIn("demo: migrated at", self.ok(self.home, "migrate").out)
        self.assertTrue((self.home / ".git" / "campaign-home").exists())
        self.assertEqual((self.home / ".git" / "campaign-home").read_text().split(), [str(self.records), "demo"])
        self.assertEqual(self.registered(), str(self.records))
        self.assertEqual(json.loads((self.records / META / "state.json").read_text())["ci_later"], ["weekly"])
        self.assertIn("demo", self.ok(self.home, "status").out)

    def test_a_removal_a_crash_left_staged_is_committed(self) -> None:
        """Finding 7: a run that died inside a removal, on main or on a quest's branch, is resumed."""
        wt = self.started("fix")
        self.commit(wt, {f"{META}/journal/fix.md": "State: working\n"}, "fix journal")
        self.env["CAMPAIGN_MIGRATE_STOP"] = "switch"
        self.ok(self.home, "migrate")
        del self.env["CAMPAIGN_MIGRATE_STOP"]
        self.commit(wt, {f"{META}/journal/fix.md": "State: committed at M2\n"}, "journal")
        self.git(wt, "rm", "-r", "-q", "--", META)  # `keep_base` died after its `git rm`,
        self.assertIn("would commit the removal", self.ok(self.home, "migrate", "--dry-run").out)
        self.git(self.home, "rm", "-r", "-q", "--", META)  # and so, another time, did `remove`
        (self.home / "app.py").write_text("print(3)\n")
        self.fails(self.home, "migrate", match="uncommitted changes: app.py")  # only the removal is the run's own
        self.git(self.home, "checkout", "--", "app.py")
        self.assertIn("demo: migrated at", self.ok(self.home, "migrate").out)
        for repo in (self.home, wt):
            self.assertEqual(self.git(repo, "status", "--porcelain"), "")
        self.assertEqual(self.git(self.home, "ls-tree", "-r", "--name-only", "main", ".campaign"), "")
        forked = self.git(self.home, "merge-base", "main~1", "quest/demo/fix")
        self.assertEqual(self.git(self.home, "diff", "--name-only", forked, "quest/demo/fix", "--", ".campaign"), "")
        journal = self.git(self.records, "show", f"quest/demo/fix:{META}/journal/fix.md")
        self.assertEqual(journal, "State: committed at M2")

    def test_a_code_that_names_the_home_itself_is_on_main(self) -> None:
        """N2: apart is one question, `code` naming another repository: `code=.` moves as any campaign on main."""
        self.history()
        self.ok(self.home, "config", "code=.")
        self.assertFalse((self.home / ".git" / "campaign-home").exists())
        self.assertIn("demo: migrated at", self.ok(self.home, "migrate").out)
        self.assertEqual(json.loads((self.records / META / "state.json").read_text())["code"], "../app")

    def test_two_campaigns_in_one_code_repository(self) -> None:
        self.ok(self.home, "init", "--name", "other")
        self.env["CAMPAIGN"] = "demo"
        self.ok(self.home, "migrate")
        self.assertEqual(self.git(self.home, "ls-tree", "--name-only", "main", ".campaign/"), ".campaign/other")
        self.assertEqual((self.root / "campaigns" / "other").read_text().strip(), str(self.home))
        self.env["CAMPAIGN"] = "other"
        self.ok(self.home, "migrate", "--to", str(self.root / "app-other"))
        self.assertEqual(self.git(self.home, "ls-tree", "--name-only", "main", ".campaign/"), "")
        pointer = (self.home / ".git" / "campaign-home").read_text().split()
        self.assertEqual(pointer, [str(self.records), "demo", str(self.root / "app-other"), "other"])
        for name, home in (("demo", self.records), ("other", self.root / "app-other")):
            self.env["CAMPAIGN"] = name
            self.assertEqual((self.root / "campaigns" / name).read_text().strip(), str(home))
            self.assertIn(name, self.ok(self.home, "status").out)
            self.assertIn("migrated at", self.ok(self.home, "migrate").out)  # each rerun finds its own home


class RecordsApart(CampaignCase):
    """A1: after the move, the commands find the records from the code's checkouts and run from the
    records home; a quest of the code lands with no `.campaign` path on the code's main."""

    def test_commands_work_with_the_records_apart(self) -> None:
        jid = self.submit(self.home, "--level", "light", "--minutes", "1", "--", "true")
        self.ok(self.home, "wait", jid, "--timeout", "60", timeout=90)
        self.ok(self.home, "migrate")
        records = self.records = self.root / "app-campaign"
        slot = self.root / "slot"
        self.git(self.home, "worktree", "add", "-q", "--detach", str(slot))
        for where in (self.home, slot, records):
            self.assertIn("demo", self.ok(where, "status").out, where)
        self.assertIn(jid, self.ok(records, "job", "list").out)  # the job keeps its campaign
        self.fails(slot, "new", "fix", "--title", "fix", match="written from the campaign's main checkout")
        self.ok(self.home, "new", "fix", "--title", "fix", "--risk", "low", "--files", "app.py", "--check", "unit=true")
        self.assertEqual(json.loads((records / META / "state.json").read_text())["quests"]["fix"]["repo"], "../app")
        self.ok(records, "start", "fix")
        wt = self.wt("fix")
        self.assertIn("fix", self.ok(wt, "brief").out)
        self.commit(wt, {"app.py": "print('fixed')\n"}, "fix it")
        self.ok(records, "verify", "fix")
        self.ok(records, "wait", "--quest", "fix", "--timeout", "90", timeout=120)
        self.ok(records, "land", "fix")
        self.assertEqual(self.git(self.home, "show", "main:app.py"), "print('fixed')")
        self.assertEqual(
            self.git(self.home, "log", "-1", "--format=%H", "main", "--", ".campaign"),
            self.git(self.home, "log", "-1", "--format=%H", "--grep", "records move to", "main"),
        )
        self.assertEqual(json.loads((records / META / "state.json").read_text())["quests"]["fix"]["status"], "landed")
        self.assertEqual(self.git(self.home, "ls-tree", "-r", "--name-only", "main", ".campaign"), "")

    def test_a_job_finds_the_moved_campaign_by_its_old_directory(self) -> None:
        self.ok(self.home, "migrate")
        self.records = self.root / "app-campaign"
        self.assertFalse((self.home / ".campaign").exists())  # no link: the registry names the records' home
        self.ok(self.home, "config", "env=DEMO=1")
        jid = self.submit(
            self.home, "--level", "light", "--minutes", "1", "--", 'echo "${DEMO:-unset}" > "$JOB_OUT/env"'
        )
        self.ok(self.home, "wait", jid, "--timeout", "60", timeout=90)
        self.assertEqual((self.root / "jobs" / jid / "a1" / "out" / "env").read_text().strip(), "1")

    def moved_job(self) -> dict[str, Any]:
        """Moves the records, then the spec of a job of quest fix: it names the campaign by the directory
        the records left."""
        self.ok(self.home, "config", "tested_docs=docs/site/**")
        self.ok(self.home, "migrate")
        self.records = self.root / "app-campaign"
        wt = self.started("fix", files="app.py")
        jid = self.submit(wt, "--quest", "fix", "--", "true")
        self.ok(self.home, "wait", jid, "--timeout", "60", timeout=90)
        spec: dict[str, Any] = json.loads((self.root / "jobs" / jid / "spec.json").read_text())
        self.assertEqual(Path(spec["campaign"]), (self.home / META).resolve())
        self.assertFalse(Path(spec["campaign"]).exists())
        return spec

    def test_a_moved_campaigns_job_reads_its_tested_docs(self) -> None:
        spec = self.moved_job()
        with mock.patch.dict(os.environ, self.env, clear=True):
            self.assertEqual(campaign_module().reuse.tested_docs(spec), ["docs/site/**"])

    def test_a_moved_campaigns_job_reads_its_quests_file_set(self) -> None:
        spec = self.moved_job()
        with mock.patch.dict(os.environ, self.env, clear=True):
            self.assertEqual(campaign_module().reuse.quest_globs(spec), ["app.py"])

    def test_a_moved_campaigns_landed_quest_gives_up_its_build_slot(self) -> None:
        self.ok(self.home, "migrate")
        self.records = self.root / "app-campaign"
        wt = self.started("fix", files="app.py")
        self.commit(wt, {"app.py": "print(2)\n"})
        self.verified("fix")
        go = self.root / "go"
        probe = self.submit(wt, "--quest", "fix", "--", f"while [ ! -e {go} ]; do sleep 0.1; done")
        self.wait_until(lambda: self.job(probe)["state"] == "running")
        slot = self.root / "jobs" / "slots" / "demo-fix"
        self.assertIn(f"kept its build slot demo-fix: job {probe} uses it", self.ok(self.home, "land", "fix").out)
        self.assertTrue(slot.exists())
        go.touch()
        self.ok(self.home, "wait", probe)
        self.wait_until(lambda: not slot.exists() and "slots" not in self.git(self.home, "worktree", "list"))


class MoveGate(CampaignCase):
    """The re-review's R1 and D2: a send shares its home's move gate, which only `campaign migrate` and its
    undo hold alone. It waits for no writer of that home; it waits a move out, so it never fails after its
    caller recorded it; a loop asks without waiting and does its work at its next tick."""

    @contextlib.contextmanager
    def held(self, home: Path, lock: str) -> Iterator[None]:
        """Another command holds LOCK of HOME's campaign: its one writer (a landing that pushes), or a move."""
        with open(self.records_git(home) / lock, "a") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            yield

    def lead_mail(self, home: Path, name: str) -> list[dict[str, Any]]:
        folder = self.records_git(home) / "campaign-mail" / name / "@"
        return [json.loads(f.read_text()) for f in sorted(folder.glob("msg-*.json"))] if folder.is_dir() else []

    def overlap(self) -> Path:
        """Campaign other, whose started quest consumes the contract demo's planned quest api changes: its home."""
        other = self.repo("other", {"o.py": "1\n"})
        self.ok(other, "init", "--name", "other")
        quest = ("--risk", "low", "--check", "unit=true")
        self.ok(other, "new", "use", "--title", "use", *quest, "--files", "use.py", "--consumes", "proto")
        self.ok(other, "start", "use")
        self.ok(self.home, "new", "api", "--title", "api", *quest, "--files", "api.py", "--provides", "proto")
        self.env["CAMPAIGN_LOCK_WAIT"] = "1"
        return other

    def told(self, other: Path) -> list[str]:
        return [m["text"] for m in self.lead_mail(other, "other") if m["text"].startswith("demo:api started")]

    def test_a_message_waits_for_no_writer_of_its_home(self) -> None:
        """R1's cause: a send took the home's writer lock, shared, and gave up when a writer outlasted it."""
        self.ok(self.home, "config", "peers=far=/nowhere")
        self.env["CAMPAIGN_LOCK_WAIT"] = "1"
        with self.held(self.home, WRITER):
            sent = self.run_cli(self.root, "message", "demo:", "while the lead lands", "--from", "owner", timeout=60)
            far = self.run_cli(self.home, "message", "far:", "for a peer, meanwhile", "--from", "lead", timeout=60)
        self.assertEqual((sent.code, far.code), (0, 0), sent.text + far.text)
        self.assertEqual([m["text"] for m in self.lead_mail(self.home, "demo")], ["while the lead lands"])
        queued = self.git(self.records, "ls-tree", "-r", "--name-only", OUTBOX).splitlines()
        texts = [json.loads(self.git(self.records, "show", f"{OUTBOX}:{f}"))["text"] for f in queued]
        self.assertEqual(texts, ["for a peer, meanwhile"])

    def test_a_start_tells_an_overlapping_campaign_whose_home_a_writer_holds(self) -> None:
        """R1 (a): `start` saves, then tells the other campaign's lead; that send waits for no writer there."""
        other = self.overlap()
        with self.held(other, WRITER):
            started = self.run_cli(self.home, "start", "api", timeout=60)
        self.assertEqual(started.code, 0, started.text)
        self.assertIn("told campaign other's lead that api overlaps its work", started.out)
        self.assertEqual(len(self.told(other)), 1, self.lead_mail(other, "other"))

    def test_a_drop_tells_a_waiting_campaign_whose_home_a_writer_holds(self) -> None:
        """R1 (c): a drop tells the leads whose quests wait on it from inside its own write; that send takes
        no writer's lock, its own home's or theirs."""
        other = self.repo("other", {"o.py": "1\n"})
        self.ok(other, "init", "--name", "other")
        quest = ("--risk", "low", "--check", "unit=true")
        self.ok(self.home, "new", "hello", "--title", "hello", *quest, "--files", "hello.py")
        self.ok(other, "new", "transport", "--title", "t", *quest, "--files", "o.py", "--needs", "demo:hello")
        self.env["CAMPAIGN_LOCK_WAIT"] = "1"
        with self.held(other, WRITER):
            dropped = self.run_cli(self.home, "set", "hello", "status=dropped", "reason=gone", "into=none", timeout=60)
        self.assertEqual(dropped.code, 0, dropped.text)
        self.assertEqual(self.quest("hello")["status"], "dropped")
        (told,) = [m["text"] for m in self.lead_mail(other, "other")]
        self.assertIn("demo:hello was dropped (gone): your transport wait on it", told)

    def test_a_start_waits_out_a_move_of_the_campaign_it_tells(self) -> None:
        """R1's class: a send waits for a move as long as it lasts, past the wait a lock is given up after,
        and a `start` asks before it makes anything: it tells the other lead, then it is recorded."""
        other = self.overlap()
        with self.held(other, GATE):
            starting = subprocess.Popen(
                [sys.executable, str(CAMPAIGN), "start", "api"],
                cwd=self.home,
                env=self.env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            self.addCleanup(starting.kill)
            time.sleep(5)  # the move lasts past $CAMPAIGN_LOCK_WAIT
            self.assertEqual((starting.poll(), self.quest("api")["status"], self.told(other)), (None, "planned", []))
        said = starting.communicate(timeout=120)[0]
        self.assertEqual(starting.returncode, 0, said)
        self.assertEqual((self.quest("api")["status"], len(self.told(other))), ("active", 1), said)

    def test_a_to_do_look_mails_under_a_writer_and_records_nothing_during_a_move(self) -> None:
        """R1 (b), D2: the worker's look took no gate before its record, and its message waited on every
        writer. During a move it ends at once with nothing recorded; under a writer it mails."""
        self.ok(self.home, "new", "top", "--title", "top", "--risk", "low", "--files", "top.py")
        tool = campaign_module()
        ledger = self.records_git(self.home) / "campaign-todo-mail.json"

        def look(now: float) -> bool:
            with mock.patch.dict(os.environ, self.env, clear=True):
                return bool(tool.todo.mail_todo(tool.find_campaign(self.home), tool.all_jobs(), now, "w"))

        def mailed() -> list[dict[str, Any]]:
            return [m for m in self.lead_mail(self.home, "demo") if "todo" in (m.get("settles") or {})]

        with self.held(self.home, GATE):
            began = time.time()
            with self.assertRaises(tool.todo.Busy):
                look(0.0)
            self.assertLess(time.time() - began, 10, "the look waited on the move")
        self.assertEqual((ledger.exists(), mailed()), (False, []))
        with self.held(self.home, WRITER):
            self.assertTrue(look(1.0))
        (message,) = mailed()
        (record,) = json.loads(ledger.read_text()).values()
        self.assertEqual(
            (record["token"], "`campaign start top`" in message["text"]), (message["settles"]["todo"], True)
        )

    def test_a_wait_with_a_peer_outlives_a_writer_and_a_move(self) -> None:
        """D2, R3: a wait's exchange with its peers went through the send gate and died of a busy one."""
        self.started("fix", files="app.py")
        bare = self.root / "far.git"
        self.git(self.root, "init", "-q", "--bare", str(bare))
        self.ok(self.home, "config", f"peers=far={bare}")
        self.env.update(CAMPAIGN_PEER_SECONDS="0", CAMPAIGN_LOCK_WAIT="1")
        with self.held(self.home, GATE):  # a move, for as long as the wait lasts: it exchanges at no tick
            waited = self.run_cli(self.home, "wait", "--commits", "--timeout", "3", timeout=60)
        self.assertEqual((waited.code, "busy" in waited.text), (3, False), waited.text)
        writer = subprocess.Popen(  # a writer, past the lock wait: the look a wait ends with reads after it
            [sys.executable, "-c", HOLD, str(self.records_git(self.home) / WRITER), "6"],
            stdout=subprocess.PIPE,
            text=True,
        )
        self.addCleanup(writer.kill)
        assert writer.stdout is not None
        self.assertEqual(writer.stdout.readline().strip(), "held")
        waited = self.run_cli(self.home, "wait", "--commits", "--timeout", "3", timeout=60)
        self.assertEqual((waited.code, "busy" in waited.text), (3, False), waited.text)

    def test_a_lock_waited_for_is_the_file_at_its_path(self) -> None:
        """D1's class, at the lock: a command waits on a home's lock while a move removes that home and makes
        it again. The lock it is given is the removed file's: it takes the one at the path instead."""
        repo = self.repo("made-again", {"a.py": "1\n"})
        lock = repo / ".git" / WRITER
        with open(lock, "a") as first:
            fcntl.flock(first, fcntl.LOCK_EX)
            waiter = subprocess.Popen(
                [sys.executable, "-c", WAITER, str(CAMPAIGN.parent), str(repo)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                text=True,
            )
            self.addCleanup(waiter.kill)
            assert waiter.stdout is not None
            self.assertEqual(waiter.stdout.readline().strip(), "asked")  # it has the file open, and waits
            lock.unlink()
            lock.touch()  # the repository made again at its path
        for line in waiter.stdout:
            if line.strip() == "held":
                break
        with open(lock, "a") as again, self.assertRaises(BlockingIOError, msg="it holds a file no longer there"):
            fcntl.flock(again, fcntl.LOCK_EX | fcntl.LOCK_NB)
        waiter.communicate("\n", timeout=30)
        self.assertEqual(waiter.returncode, 0)


class BornApart(CampaignCase):
    """D1: a campaign begun in its own records repository is apart as a moved one is: its `code` names the
    repository whose checkouts find it."""

    def test_the_code_checkouts_find_the_home_that_names_them(self) -> None:
        tool, home = self.repo("tool", {"tool.py": "1\n"}), self.repo("tool-campaign", {"README.md": "records\n"})
        self.ok(home, "init", "--name", "born")
        self.ok(home, "config", "code=../tool")
        self.assertEqual((tool / ".git" / "campaign-home").read_text().split(), [str(home), "born"])
        slot = self.root / "tool-slot"
        self.git(tool, "worktree", "add", "-q", "--detach", str(slot))
        for where in (tool, slot, home):
            self.assertIn("born", self.ok(where, "status").out, where)
        self.ok(tool, "config", "ci_later=weekly")  # the code's main checkout writes, as the home does
        self.assertEqual(json.loads((home / ".campaign/born/state.json").read_text())["ci_later"], ["weekly"])
        self.fails(slot, "config", "ci_later=nightly", match="written from the campaign's main checkout")
        module = campaign_module()
        with mock.patch.dict(os.environ, self.env, clear=True):  # the lead works in the home and in the code
            self.assertEqual(module.find_campaign(slot).lead_places(), [home.resolve(), tool.resolve()])
        self.assertIn("already apart", self.ok(tool, "migrate").out)
        other = self.repo("other", {"other.py": "1\n"})
        self.ok(home, "config", "code=../other")  # the pointer follows `code`
        self.assertFalse((tool / ".git" / "campaign-home").exists())
        self.assertEqual((other / ".git" / "campaign-home").read_text().split(), [str(home), "born"])

    def test_two_campaigns_of_one_code_repository_write_its_pointer_in_turn(self) -> None:
        """Finding 8: the pointer's entries are read, changed and written under a lock of their own."""
        tool, home = self.repo("tool", {"tool.py": "1\n"}), self.repo("tool-campaign", {"README.md": "records\n"})
        self.ok(home, "init", "--name", "born")
        with open(tool / ".git" / "campaign-home.lock", "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)  # another campaign of the same code repository writes its entry
            with self.assertRaises(subprocess.TimeoutExpired):
                self.run_cli(home, "config", "code=../tool", timeout=10)
        self.assertFalse((tool / ".git" / "campaign-home").exists())
        self.ok(home, "config", "code=../tool")
        self.assertEqual((tool / ".git" / "campaign-home").read_text().split(), [str(home), "born"])


class Layout(CampaignCase):
    """D2: apart, the suite's layout is a moved campaign's: no code checkout holds a `.campaign`."""

    def test_a_code_checkout_holds_records_only_on_main(self) -> None:
        wt = self.started("fix")
        on_main = self.records == self.home
        self.assertEqual(((self.home / ".campaign").exists(), (wt / ".campaign").exists()), (on_main, on_main))
        self.assertTrue(self.journal_of("fix").exists())
        self.assertIn("fix", self.ok(wt, "brief").out)
