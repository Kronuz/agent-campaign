"""A set release holds its scope: a quest joins it only with a recorded cause."""

from __future__ import annotations

import json
import time
import unittest

from harness import CampaignCase


class ReleaseHolds(CampaignCase):
    def setUp(self) -> None:
        super().setUp()
        plan = self.records / ".campaign/demo/PLAN.md"
        plan.write_text(plan.read_text().replace("| <M1> | <ids> | <command> |", "| R | a | |\n| Later | b | |"))
        self.git(self.records, "commit", "-q", "-am", "milestones")

    def new(self, pid: str, files: str, *extra: str) -> tuple[str, ...]:
        return ("new", pid, "--title", pid, "--risk", "low", "--files", files, "--check", "unit=true", *extra)

    def plan(self, pid: str, files: str, *extra: str) -> None:
        self.ok(self.home, *self.new(pid, files, *extra))

    def ran(self, cmd: str, *quest: str) -> str:
        """A job of CMD (for QUEST, if given), once it ended."""
        jid = self.submit(self.home, *quest, "--", cmd)
        self.run_cli(self.home, "wait", jid, "--timeout", "90")
        return jid

    def released(self) -> None:
        """a in release R, b after it (Later), the release set."""
        self.plan("a", "app.py", "--milestone", "R")
        self.plan("b", "docs/**", "--milestone", "Later")
        self.ok(self.home, "config", "release=R")

    def test_a_quest_joins_a_set_release_only_with_a_cause(self) -> None:
        self.released()
        r = self.fails(self.home, *self.new("x", "lib/**", "--milestone", "R"))
        self.assertIn("would join the release (R)", r.text)
        self.assertIn("--task T", r.text)
        self.assertIn("--blocks-release JOB", r.text)
        self.assertNotIn("x", self.state()["quests"])
        self.fails(self.home, "set", "b", "milestone=R", match="would join the release")
        self.assertEqual(self.quest("b")["milestone"], "Later")
        # a failed job of a quest in the release is a cause; recorded and shown
        bad = self.ran("false", "--quest", "a")
        self.plan("x", "lib/**", "--milestone", "R", "--blocks-release", bad)
        joined = self.quest("x")["joined"]
        self.assertEqual((joined["milestone"], joined["job"]), ("R", bad))
        self.assertIn(f"blocks the release: job {bad} failed (a: ", self.ok(self.home, "status", "x").out)
        # the owner's words are a cause
        self.ok(self.home, "set", "b", "milestone=R", "--owner", "ship b with it")
        self.assertEqual(self.quest("b")["joined"]["owner"], "ship b with it")
        self.assertIn("the owner: ship b with it", self.ok(self.home, "status", "b").out)

    def test_a_cause_must_be_a_failed_job_of_the_release(self) -> None:
        self.released()
        passed = self.ran("true", "--quest", "a")
        self.fails(self.home, "set", "b", "milestone=R", "--blocks-release", passed, match="it did not fail")
        own = self.ran("false", "--quest", "b")  # the joining quest's own job
        self.fails(self.home, "set", "b", "milestone=R", "--blocks-release", own, match="not a job of a quest")
        self.plan("c", "lib/**", "--milestone", "Later")
        other = self.ran("exit 2", "--quest", "c")  # another quest after the release
        self.fails(self.home, "set", "b", "milestone=R", "--blocks-release", other, match="not a job of a quest")
        self.fails(self.home, "set", "b", "milestone=R", "--blocks-release", "270101-000000-abcdef", match="no job")
        self.assertEqual(self.quest("b")["milestone"], "Later")
        self.assertNotIn("joined", self.quest("b"))
        wide = self.ran("exit 3")  # a campaign-wide run, as a release gate is
        self.ok(self.home, "set", "b", "milestone=R", "--blocks-release", wide)
        self.assertEqual(self.quest("b")["joined"]["job"], wide)

    def test_a_cause_ended_after_the_release_was_set(self) -> None:
        self.plan("a", "app.py", "--milestone", "R")
        self.plan("b", "docs/**", "--milestone", "Later")
        old = self.ran("false", "--quest", "a")
        time.sleep(1.1)  # stamps are whole seconds
        self.ok(self.home, "config", "release=R")
        self.assertTrue(self.state()["release_at"])
        self.fails(self.home, "set", "b", "milestone=R", "--blocks-release", old, match="ended before the release")
        self.assertNotIn("joined", self.quest("b"))
        fresh = self.ran("exit 4", "--quest", "a")
        self.ok(self.home, "set", "b", "milestone=R", "--blocks-release", fresh)
        self.assertEqual(self.quest("b")["joined"]["job"], fresh)
        self.ok(self.home, "config", "release=")
        self.assertNotIn("release_at", self.state())

    def test_a_revived_quest_rejoins_only_with_a_cause(self) -> None:
        self.plan("a", "app.py", "--milestone", "R")
        self.plan("d", "lib/**", "--milestone", "R")
        self.ok(self.home, "set", "d", "status=dropped", "reason=not now")
        self.ok(self.home, "config", "release=R")
        self.fails(self.home, "set", "d", "status=planned", match="d would join the release (R)")
        self.assertEqual(self.quest("d")["status"], "dropped")
        self.ok(self.home, "set", "d", "status=planned", "--owner", "d is back")
        self.assertEqual(self.quest("d")["joined"]["owner"], "d is back")
        self.assertIn("24 h: 1 joined", self.ok(self.home, "status").out.splitlines()[1])
        # a quest that ends dropped joins nothing, and forgets its cause
        self.plan("e", "docs/**", "--milestone", "Later")
        self.ok(self.home, "set", "e", "milestone=R", "status=dropped", "reason=gone")
        self.ok(self.home, "set", "d", "status=dropped", "reason=gone again")
        self.assertNotIn("joined", self.quest("d"))

    def test_widening_a_set_release_needs_the_owner(self) -> None:
        self.released()
        self.plan("c", "lib/**", "--milestone", "Later")
        self.ok(self.home, "config", "release=R")  # a re-set of the same set is free
        r = self.fails(self.home, "config", "release=R,Later")
        self.assertIn("b, c would join the release (R, Later)", r.text)
        self.assertIn('--owner "QUOTE"', r.text)
        self.assertNotIn("--blocks-release", r.text)
        self.assertEqual(self.state()["release"], ["R"])
        self.fails(self.home, "config", "ci=", "--owner", "x", match="give release=")
        self.ok(self.home, "config", "release=R,Later", "--owner", "Later ships with R")
        self.assertEqual(
            {k: self.quest(k)["joined"].get("owner") for k in "bc"},
            {"b": "Later ships with R", "c": "Later ships with R"},
        )
        self.assertEqual([x["quest"] for x in self.todo()], ["b", "c"])
        self.assertIn("24 h: 2 joined", self.ok(self.home, "status").out.splitlines()[1])
        self.assertIn("the owner: Later ships with R", self.ok(self.home, "status", "b").out)
        # narrowing is free and forgets the causes of what left
        self.ok(self.home, "config", "release=R")
        self.assertNotIn("joined", self.quest("b"))
        self.fails(self.home, "config", "release=R", "--owner", "x", match="nothing here joins it")

    def test_outside_a_set_release_nothing_changes(self) -> None:
        self.plan("a", "app.py", "--milestone", "R")
        self.plan("b", "docs/**", "--milestone", "Later")
        self.ok(self.home, "set", "b", "milestone=R")  # no release set: free
        self.plan("c", "lib/**", "--milestone", "R")
        self.fails(self.home, "set", "c", "milestone=Later", "--owner", "why", match="nothing here joins it")
        self.ok(self.home, "config", "release=R")
        self.ok(self.home, "set", "c", "milestone=Later")  # leaving, or staying outside, is free
        self.ok(self.home, "set", "c", "milestone=")
        self.plan("d", "extra/**", "--milestone", "Later")
        self.fails(self.home, *self.new("e", "e/**", "--owner", "w"), match="nothing here joins it")
        self.assertFalse(any("joined" in q for q in self.state()["quests"].values()))
        # a cause leaves with the quest, and with the release
        self.ok(self.home, "set", "c", "milestone=R", "--owner", "needed")
        self.ok(self.home, "set", "c", "milestone=Later")
        self.assertNotIn("joined", self.quest("c"))
        self.ok(self.home, "set", "c", "milestone=R", "--owner", "needed")
        self.ok(self.home, "config", "release=")
        self.assertNotIn("joined", self.quest("c"))
        views = json.loads(self.ok(self.home, "status", "--json").out)["quests"]
        self.assertFalse(any("joined" in v for v in views))

    def todo(self) -> list[dict[str, str]]:
        items: list[dict[str, str]] = json.loads(self.ok(self.home, "status", "--json").out)["todo"]["items"]
        return [x for x in items if x["kind"] == "joined"]

    def test_growth_is_a_lead_to_do_once_and_the_release_line_counts_the_day(self) -> None:
        self.released()
        self.plan("c", "lib/**", "--milestone", "Later")
        self.assertEqual(self.todo(), [])
        line = self.ok(self.home, "status").out.splitlines()[1]
        self.assertIn("release R: 0 of 1 quest landed; ", line)
        self.assertNotIn("24 h", line)
        self.ok(self.home, "set", "b", "milestone=R", "--owner", "ship b with it")
        (joined,) = self.todo()
        self.assertEqual(joined["quest"], "b")
        self.assertIn("release grew by b: joined R ", joined["text"])
        self.assertIn("the owner: ship b with it", joined["text"])
        self.assertEqual(joined["cmd"], "campaign config release=R")
        line = self.ok(self.home, "status").out.splitlines()[1]
        self.assertIn("release R: 0 of 2 quests landed, 1 when set, 24 h: 1 joined, 0 landed; ", line)
        # the lead re-sets the release it saw: the to-do names b no more, the day still counts it
        self.ok(self.home, "config", "release=R")
        self.assertEqual(self.todo(), [])
        self.assertTrue(self.quest("b")["joined"]["seen"])
        self.ok(self.home, "set", "c", "milestone=R", "--owner", "and c")
        self.assertEqual([x["quest"] for x in self.todo()], ["c"])
        # a landing today counts; one older than a day does not
        path = self.records / ".campaign/demo/state.json"
        data = json.loads(path.read_text())
        now = time.strftime("%Y-%m-%dT%H:%M:%S")
        for pid, at in (("a", now), ("b", "2026-12-01T00:00:00")):
            data["quests"][pid].update(status="landed", landed=[{"commit": "0" * 40, "final": True, "at": at}])
        data["quests"]["b"]["joined"]["at"] = "2026-12-01T00:00:00"
        path.write_text(json.dumps(data, indent=2))
        self.git(self.records, "commit", "-q", "-am", "landed")
        line = self.ok(self.home, "status").out.splitlines()[1]
        self.assertIn("release R: 2 of 3 quests landed, 1 when set, 24 h: 1 joined, 1 landed; ", line)


if __name__ == "__main__":
    unittest.main()
