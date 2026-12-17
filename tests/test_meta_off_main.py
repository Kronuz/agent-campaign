"""meta-off-main: `campaign migrate` moves a campaign's records off the code's main into a sibling records
repository with their history, and every command works with the records there."""

from __future__ import annotations

import json
from pathlib import Path

from harness import CampaignCase

META = ".campaign/demo"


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
        moved = f"Test {self.git(self.records, 'log', '-1', '--format=%at')} campaign: demo's records move here from app at {old_main[:12]}"
        self.assertEqual(self.log(self.records), sorted([*before, moved]))
        for f in files:
            self.assertEqual(len(self.log(self.records, f)), counts[f] + (f == f"{META}/state.json"), f)
        self.assertEqual(self.git(self.records, "rev-parse", f"main~1:{META}"), records_tree)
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
        self.assertEqual(state["suites"], {"app": "python3 app.py"})
        self.assertNotIn("suite", state)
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
        self.assertEqual(self.registered(), str(self.home))  # M1: copied, not switched
        self.assertIn("would point demo at", self.ok(self.home, "migrate", "--dry-run").out)
        self.ok(self.home, "config", "ci_later=weekly")  # a record written between the copy and the rerun
        self.env["CAMPAIGN_MIGRATE_STOP"] = "switch"
        self.ok(self.home, "migrate")
        self.assertEqual(self.registered(), str(self.records))  # M2: switched, main still tracks the records
        self.assertTrue((self.home / META / "state.json").exists())
        self.assertEqual(json.loads((self.records / META / "state.json").read_text())["ci_later"], ["weekly"])
        del self.env["CAMPAIGN_MIGRATE_STOP"]
        self.ok(self.home, "migrate")
        self.assertEqual(
            self.git(self.records, "rev-parse", f"main~1:{META}"), self.git(self.home, "rev-parse", f"main~1:{META}")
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
        self.ok(self.home, "start", "done")
        self.fails(self.home, "migrate", match="quests in flight: done")
        self.assertFalse(self.records.exists())
        self.assertEqual(self.registered(), str(self.home))


class RecordsApart(CampaignCase):
    """A1: after the move, the commands find the records from the code's checkouts and run from the
    records home; a quest of the code lands with no `.campaign` path on the code's main."""

    def test_commands_work_with_the_records_apart(self) -> None:
        jid = self.submit(self.home, "--level", "light", "--minutes", "1", "--", "true")
        self.ok(self.home, "wait", jid, "--timeout", "60", timeout=90)
        self.ok(self.home, "migrate")
        records = self.root / "app-campaign"
        slot = self.root / "slot"
        self.git(self.home, "worktree", "add", "-q", "--detach", str(slot))
        for where in (self.home, slot, records):
            self.assertIn("demo", self.ok(where, "status").out, where)
        self.assertIn(jid, self.ok(records, "job", "list").out)  # the job keeps its campaign
        self.fails(self.home, "new", "fix", "--title", "fix", match="written from the campaign's main checkout")
        self.ok(records, "new", "fix", "--title", "fix", "--risk", "low", "--files", "app.py", "--check", "unit=true")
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
