"""A campaign's release scope: after-release quests need a recorded reason to start."""

from __future__ import annotations

import json
import unittest
from typing import Any

from harness import CampaignCase

A_CRITERIA = "- A1 the first thing works\n- A2 the second thing works\n"


class ReleaseScope(CampaignCase):
    def setUp(self) -> None:
        super().setUp()
        plan = self.records / ".campaign/demo/PLAN.md"
        plan.write_text(plan.read_text().replace("| <M1> | <ids> | <command> |", "| R | a, a2 | |\n| Later | b | |"))
        self.git(self.records, "commit", "-q", "-am", "milestones")

    def plan(self, pid: str, files: str, milestone: str = "") -> None:
        extra = ["--milestone", milestone] if milestone else []
        self.ok(
            self.home, "new", pid, "--title", pid, "--risk", "low", "--files", files, "--check", "unit=true", *extra
        )

    def criteria(self, pid: str, text: str) -> None:
        brief = self.records / f".campaign/demo/quests/{pid}.md"
        brief.write_text(brief.read_text().replace("None in this test.\n", text))
        self.git(self.records, "commit", "-q", "-am", f"{pid}: criteria")

    def scopes(self) -> dict[str, str]:
        views = json.loads(self.ok(self.home, "status", "--json").out)["quests"]
        return {v["id"]: v.get("scope", "") for v in views}

    def flight(self) -> None:
        """a and a2 in the release; b, e and d after it; c in flight with a commit, d without."""
        self.plan("a", "app.py", "R")
        self.plan("a2", "lib/**", "R")
        self.plan("b", "docs/**", "Later")
        self.plan("e", "notes/**")
        c = self.started("c", files="README.md")
        self.commit(c, {"README.md": "changed\n"})
        self.started("d", files="extra/**")

    def launchable(self, text: str) -> set[str]:
        (line,) = [x for x in text.splitlines() if x.strip().startswith("launchable now:")]
        return {x.strip() for x in line.split(":", 1)[1].split(",")} - {"none"}

    def land(self, pid: str) -> None:
        """Records a quest as landed (the landing gate has its own tests)."""
        path = self.records / ".campaign/demo/state.json"
        data = json.loads(path.read_text())
        data["quests"][pid]["status"] = "landed"
        data["quests"][pid]["landed"] = [{"commit": "0" * 40, "final": True, "at": "2026-12-01T00:00:00Z"}]
        path.write_text(json.dumps(data, indent=2))
        self.git(self.records, "commit", "-q", "-am", f"{pid} landed")

    def test_the_release_names_known_milestones_and_clears(self) -> None:
        self.plan("a", "app.py", "R")
        self.fails(self.home, "config", "release=Nope", match="no such milestone")
        self.ok(self.home, "config", "release=R,Later")
        self.assertEqual(self.state()["release"], ["R", "Later"])
        self.assertEqual(self.ok(self.home, "config", "release").out.strip(), "R,Later")
        self.assertIn("release=R,Later", self.ok(self.home, "config").out)
        self.ok(self.home, "config", "release=")
        self.assertNotIn("release", self.state())
        self.assertNotIn("release", self.ok(self.home, "config").out)

    def test_start_refuses_an_after_release_quest_unless_given_a_reason(self) -> None:
        self.flight()
        self.ok(self.home, "config", "release=R")
        r = self.fails(self.home, "start", "b")
        self.assertIn("after the release (R)", r.text)
        self.assertIn("--off-release REASON", r.text)
        self.assertEqual(self.quest("b")["status"], "planned")
        self.fails(self.home, "start", "e", match="--off-release")
        self.ok(self.home, "start", "a")  # a release quest is unaffected
        self.assertEqual(self.quest("a")["status"], "active")
        self.assertNotIn("off_release", self.quest("a"))
        self.ok(self.home, "start", "b", "--off-release", "the owner asked for it")
        self.assertEqual(self.quest("b")["status"], "active")
        self.assertEqual(self.quest("b")["off_release"], "the owner asked for it")
        out = self.ok(self.home, "status", "b").out
        self.assertIn("scope: after release: started anyway, the owner asked for it", out)

    def test_set_active_refuses_a_parked_after_release_quest_unless_given_a_reason(self) -> None:
        self.flight()
        self.ok(self.home, "config", "release=R")
        self.ok(self.home, "set", "d", "status=blocked", "reason=waits", "until=owner", "question=the owner decides")
        r = self.fails(self.home, "set", "d", "status=active")
        self.assertIn("after the release (R)", r.text)
        self.assertIn("--off-release", r.text)
        self.assertEqual(self.quest("d")["status"], "blocked")
        self.fails(self.home, "set", "d", "status=review", match="--off-release")
        self.ok(self.home, "set", "d", "status=active", "--off-release", "unblocks the pin")
        self.assertEqual(self.quest("d")["status"], "active")
        self.assertEqual(self.quest("d")["off_release"], "unblocks the pin")
        # a reason that nothing uses is refused, as --weaken is
        self.fails(self.home, "set", "d", "title=other", "--off-release", "why", match="nothing here resumes")
        # a reason recorded once lets the quest resume again
        self.ok(self.home, "set", "d", "status=blocked", "reason=waits", "until=owner", "question=the owner decides")
        self.ok(self.home, "set", "d", "status=active")
        # a release quest resumes freely
        self.ok(self.home, "start", "a")
        self.ok(self.home, "set", "a", "status=blocked", "reason=waits", "until=owner", "question=the owner decides")
        self.ok(self.home, "set", "a", "status=active")
        self.assertNotIn("off_release", self.quest("a"))

    def test_setting_the_release_records_each_quest_in_flight_with_commits_as_finishing(self) -> None:
        self.flight()
        self.ok(self.home, "config", "release=R")
        state = self.state()["quests"]
        self.assertEqual({k: q.get("scope", "") for k, q in state.items()}, {
            "a": "", "a2": "", "b": "", "e": "", "c": "finishing", "d": "",
        })  # fmt: skip
        self.assertEqual(
            self.scopes(),
            {
                "a": "release",
                "a2": "release",
                "b": "after release",
                "e": "after release",
                "c": "finishing",
                "d": "after release",
            },
        )
        # finishing quests resume freely, with no reason
        self.ok(self.home, "set", "c", "status=blocked", "reason=waits", "until=owner", "question=the owner decides")
        self.ok(self.home, "set", "c", "status=active")
        self.assertNotIn("off_release", self.quest("c"))
        # d had no commits at that moment: its later commits do not make it finishing
        self.commit(self.wt("d"), {"extra/x.py": "X = 1\n"})
        self.assertEqual(self.scopes()["d"], "after release")
        self.ok(self.home, "set", "d", "status=blocked", "reason=waits", "until=owner", "question=the owner decides")
        self.fails(self.home, "set", "d", "status=active", match="--off-release")

    def test_a_quest_planned_when_the_release_is_set_stays_after_release_once_it_starts_off_release(self) -> None:
        self.flight()
        self.ok(self.home, "config", "release=R")
        self.ok(self.home, "start", "e", "--off-release", "a pin broke")
        self.commit(self.wt("e"), {"notes/x.md": "x\n"})
        self.assertEqual(self.scopes()["e"], "after release")
        # setting the release again keeps the marks: e never becomes finishing
        self.ok(self.home, "config", "release=R")
        self.assertEqual(self.scopes()["e"], "after release")

    def test_status_leads_with_the_release_and_never_offers_an_after_release_quest(self) -> None:
        self.plan("a", "app.py", "R")
        self.plan("a2", "lib/**", "R")
        self.plan("b", "docs/**", "Later")
        self.plan("e", "notes/**")
        self.criteria("a", A_CRITERIA)
        self.criteria("a2", "- A1 one thing\n")
        self.land("a")
        before = self.ok(self.home, "status").out
        self.assertEqual(self.launchable(before), {"a2", "b", "e"})
        self.ok(self.home, "config", "release=R")
        out = self.ok(self.home, "status").out
        lines = out.splitlines()
        self.assertIn("campaign demo", lines[0])
        self.assertIn("release R: 1 of 2 quests landed; 2 of 3 criteria with evidence", lines[1])
        self.assertIn("launchable now: a2\n", out)
        self.assertNotIn("launchable now: a2, b", out)
        brief = self.ok(self.home, "brief").out
        self.assertIn("b planned low [after release]", brief)
        self.assertIn("a2 planned low [release]", brief)
        nexts = {q["id"]: q["next"] for q in json.loads(self.ok(self.home, "brief", "--json").out)["quests"]}
        self.assertEqual(nexts["a2"], "campaign start a2")
        self.assertEqual(nexts["b"], "")
        data: dict[str, Any] = json.loads(self.ok(self.home, "status", "--json").out)
        self.assertEqual(data["overview"]["launchable"], ["a2"])
        # with only after-release quests planned, nothing is launchable
        self.ok(self.home, "start", "a2")
        self.assertIn("launchable now: none", self.ok(self.home, "status").out)
        self.ok(self.home, "config", "release=")
        self.assertEqual(self.launchable(self.ok(self.home, "status").out), {"b", "e"})

    def test_a_lead_narrows_finishing_and_the_release_never_widens_it(self) -> None:
        self.flight()
        self.ok(self.home, "config", "release=R")
        self.assertEqual(self.scopes()["c"], "finishing")
        self.fails(self.home, "set", "c", "scope=finishing", match="only setting the release records finishing")
        self.fails(self.home, "set", "c", "scope=release", match="scope=after-release")
        self.fails(self.home, "set", "a", "scope=after-release", match="is in the release")
        self.ok(self.home, "set", "c", "scope=after-release")
        self.assertEqual(self.scopes()["c"], "after release")
        self.assertNotIn("scope", self.quest("c"))
        self.ok(self.home, "set", "c", "status=blocked", "reason=waits", "until=owner", "question=the owner decides")
        self.fails(self.home, "set", "c", "status=active", match="--off-release")
        self.assertEqual(self.quest("c")["status"], "blocked")
        self.ok(self.home, "set", "c", "status=active", "--off-release", "the lead decided")
        self.assertEqual(self.quest("c")["off_release"], "the lead decided")
        # a re-set keeps the demotion and promotes nothing: d gains commits after the first set
        self.commit(self.wt("d"), {"extra/x.py": "X = 1\n"})
        self.ok(self.home, "config", "release=R,Later", "--owner", "Later ships too")  # widening is a join
        self.assertEqual(self.scopes()["c"], "after release")
        self.assertEqual(self.scopes()["d"], "after release")
        self.assertEqual(self.scopes()["b"], "release")  # Later is in the release now
        # clearing forgets everything: the next release records what is then in flight
        self.ok(self.home, "config", "release=")
        self.ok(self.home, "config", "release=R")
        self.assertEqual({k: v for k, v in self.scopes().items() if k in "cd"}, {"c": "finishing", "d": "finishing"})
        self.ok(self.home, "config", "release=")
        self.fails(self.home, "set", "c", "scope=after-release", match="no release is set")

    def test_the_to_do_list_and_the_overview_offer_only_what_may_start(self) -> None:
        self.plan("a", "app.py", "R")
        self.plan("b", "docs/**", "Later")
        self.plan("e", "notes/**")
        self.plan("f", "extra/**")
        path = self.records / ".campaign/demo/state.json"
        data = json.loads(path.read_text())
        data["quests"]["f"]["off_release"] = "the owner asked"  # started off-release before, planned again
        path.write_text(json.dumps(data, indent=2))
        self.git(self.records, "commit", "-q", "-am", "f had a reason")
        self.ok(self.home, "config", "release=R")
        data = json.loads(self.ok(self.home, "status", "--json").out)
        self.assertEqual(set(data["overview"]["launchable"]), {"a", "f"})
        self.assertEqual(data["overview"]["milestone"]["name"], "R")
        self.assertEqual(data["overview"]["milestone"]["launchable"], ["a"])
        starts = {i["quest"] for i in data["todo"]["items"] if i["kind"] == "start"}
        self.assertEqual(starts, {"a", "f"})
        self.assertNotIn("b: launchable", self.ok(self.home, "status").out)
        self.ok(self.home, "config", "release=")
        data = json.loads(self.ok(self.home, "status", "--json").out)
        self.assertEqual({i["quest"] for i in data["todo"]["items"] if i["kind"] == "start"}, {"a", "b", "e", "f"})

    def test_a_quest_after_the_release_is_not_announced_as_unlocked(self) -> None:
        self.plan("x", "app.py", "R")
        self.ok(
            self.home,
            "new",
            "g",
            "--title",
            "g",
            "--risk",
            "low",
            "--files",
            "lib/**",
            "--check",
            "unit=true",
            "--milestone",
            "R",
            "--needs",
            "x",
        )
        self.ok(
            self.home,
            "new",
            "b",
            "--title",
            "b",
            "--risk",
            "low",
            "--files",
            "docs/**",
            "--check",
            "unit=true",
            "--milestone",
            "Later",
            "--needs",
            "x",
        )
        self.ok(self.home, "config", "release=R")
        out = self.ok(self.home, "set", "x", "status=dropped", "reason=gone", "into=none").out
        unlocked = [line for line in out.splitlines() if line.startswith("unlocks:")]
        self.assertEqual(unlocked, ["unlocks: g"])
        self.assertEqual(self.scopes()["b"], "after release")

    def test_the_release_line_shows_growth(self) -> None:
        self.plan("a", "app.py", "R")
        self.plan("a2", "lib/**", "R")
        self.plan("e", "notes/**")
        self.plan("g", "docs/**", "Later")
        self.ok(self.home, "config", "release=R")
        self.assertEqual(self.state()["release_size"], 2)
        line = self.ok(self.home, "status").out.splitlines()[1]
        self.assertIn("release R: 0 of 2 quests landed; 0 of 0 criteria with evidence", line)
        self.ok(self.home, "set", "e", "milestone=R", "--owner", "e ships with R")  # a join needs a cause
        line = self.ok(self.home, "status").out.splitlines()[1]
        self.assertIn(
            "release R: 0 of 3 quests landed, 2 when set, 24 h: 1 joined, 0 landed; 0 of 0 criteria with evidence", line
        )
        self.assertEqual(self.scopes()["e"], "release")
        self.ok(self.home, "config", "release=R,Later", "--owner", "g too")  # a widening keeps the size
        self.assertEqual(self.state()["release_size"], 2)
        self.assertIn(
            "0 of 4 quests landed, 2 when set, 24 h: 2 joined", self.ok(self.home, "status").out.splitlines()[1]
        )
        self.ok(self.home, "config", "release=")
        self.assertNotIn("release_size", self.state())
        self.ok(self.home, "config", "release=R")  # a new release records its own size
        self.assertEqual(self.state()["release_size"], 3)
        self.assertIn("0 of 3 quests landed;", self.ok(self.home, "status").out.splitlines()[1])

    def test_the_map_shows_each_scope(self) -> None:
        self.flight()
        self.ok(self.home, "config", "release=R")
        scopes = {
            q["id"]: q.get("scope")
            for g in json.loads(self.ok(self.home, "map", "--json").out)["milestones"]
            for q in g["quests"]
        }
        self.assertEqual(scopes["a"], "release")
        self.assertEqual(scopes["b"], "after release")
        out = self.ok(self.home, "map", "c").out
        self.assertIn("Scope: finishing", out)

    def test_with_no_release_nothing_changes(self) -> None:
        self.flight()
        out = self.ok(self.home, "status").out
        self.assertNotIn("release", out)
        self.assertNotIn("scope", out)
        self.assertEqual(self.launchable(out), {"a", "a2", "b", "e"})
        self.assertNotIn("[", self.ok(self.home, "brief").out)
        self.ok(self.home, "start", "a")  # no reason asked for
        self.ok(self.home, "start", "b")
        before = json.loads(self.ok(self.home, "status", "--json").out)
        self.assertTrue(all("scope" not in v and "off_release" not in v for v in before["quests"]))
        # setting a release, using --off-release and clearing it leaves the state as it was
        self.ok(self.home, "config", "release=R")
        self.ok(self.home, "config", "release=")
        state = self.state()
        self.assertNotIn("release", state)
        self.assertTrue(all("scope" not in q and "off_release" not in q for q in state["quests"].values()))
        self.assertEqual(json.loads(self.ok(self.home, "status", "--json").out)["overview"], before["overview"])


if __name__ == "__main__":
    unittest.main()
