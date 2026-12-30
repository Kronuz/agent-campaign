"""The State that opens a round: `evidence round at <sha>` queues its evidence, every hold message and
hint names it, and a journal mid-round at `ready for review` or `waiting on jobs` still releases."""

from __future__ import annotations

import itertools
import json
import os
import re
import time
from pathlib import Path
from unittest import mock

from harness import CampaignCase, campaign_module, failing

TEST = failing("python3 app.py | grep -q 2")
ID = r"\d{6}-\d{6}-[0-9a-f]{6}"


def set_state(case: CampaignCase, wt: Path, pid: str, state: str) -> None:
    """Commits State STATE in the quest's journal, unless it already says so."""
    path = wt / f".campaign/demo/journal/{pid}.md"
    text = re.sub(r"^State:.*$", lambda _: f"State: {state}", path.read_text(), count=1, flags=re.M)
    if text != path.read_text():
        case.commit(wt, {f".campaign/demo/journal/{pid}.md": text})


class RoundState(CampaignCase):
    """Quest fix, with the hold on, asked at every entry point that queues evidence."""

    n = itertools.count()
    opened = ""  # the State that opened `round`'s round

    def setUp(self) -> None:
        super().setUp()
        self.env.pop("CAMPAIGN_EVIDENCE_HOLD")
        self.env.pop("CAMPAIGN", None)
        self.env["CAMPAIGN_STRACE"] = ""

    def criteria(self, pid: str, text: str) -> None:
        brief = self.home / f".campaign/demo/quests/{pid}.md"
        brief.write_text(brief.read_text().replace("None in this test.", text))
        self.git(self.home, "commit", "-qam", "criteria")

    def code(self, wt: Path) -> str:
        return self.git(wt, "log", "-1", "--format=%H", "--", ".", ":(exclude).campaign")[:12]

    def jobs(self) -> int:
        return len(list((self.root / "jobs").glob("*/spec.json")))

    def round(self) -> tuple[Path, str, str, str]:
        """Quest fix after a round opened by State `evidence round` (its tagged job and gate check
        passed), then new code: the worktree, the tagged job, the gate check's job, and the new head."""
        wt = self.started("fix", files="app.py,lib/**")
        self.criteria("fix", "- A1 prints two: a regression test")
        self.commit(wt, {"app.py": "print(2)\n"})
        self.opened = f"evidence round at {self.code(wt)}"
        set_state(self, wt, "fix", self.opened)
        tagged = self.submit(wt, "--quest", "fix", "--for", "A1", "--", TEST)
        gate = re.search(rf"(?m)^unit: ({ID})", self.ok(self.home, "verify", "fix").out)
        assert gate, "verify queued no unit check"
        self.ok(self.home, "wait", tagged, gate[1], "--timeout", "60")
        return wt, tagged, gate[1], self.commit(wt, {"app.py": "print(2)  # round 2\n"})[:12]

    def entries(self, wt: Path, tagged: str, unit: str) -> dict[str, tuple[int, str]]:
        """`job submit --for`, `job rerun` (plain, with --commit, of a gate check) and `verify`, asked once."""
        asked = {
            "submit --for": self.run_cli(
                wt, "job", "submit", "--quest", "fix", "--for", "A1", "--", f"{TEST} # {next(self.n)}"
            ),
            "rerun": self.run_cli(self.home, "job", "rerun", tagged),
            "rerun --commit": self.run_cli(self.home, "job", "rerun", tagged, "--commit", "quest/demo/fix"),
            "rerun of a gate check": self.run_cli(self.home, "job", "rerun", unit),
            "verify": self.run_cli(self.home, "verify", "fix"),
        }
        return {k: (r.code, r.text) for k, r in asked.items()}

    def all_queued(self, said: dict[str, tuple[int, str]]) -> None:
        for entry, (code, text) in said.items():
            self.assertEqual(code, 0, f"{entry}: {text}")
            self.assertNotIn("held:", text, entry)
            self.assertRegex(text, rf"(?m)^(?:unit: )?{ID}", entry)

    def all_held(self, said: dict[str, tuple[int, str]], why: str) -> None:
        before = self.jobs()
        for entry, (code, text) in said.items():
            if entry != "verify":
                self.assertNotEqual(code, 0, f"{entry} queued: {text}")
            self.assertIn(f"held: {why}. Evidence runs once per round", text, entry)
            self.assertIn("commits State evidence round at the head", text, entry)
            self.assertNotIn("ready for review", text, entry)
        self.assertEqual(self.jobs(), before, "a held entry point queued a job")

    # A1: `evidence round at <head>` releases; one set before the head holds.

    def test_a1_evidence_round_at_the_head_releases_every_entry_point(self) -> None:
        wt, tagged, unit, head = self.round()
        set_state(self, wt, "fix", f"evidence round at {head}")
        self.all_queued(self.entries(wt, tagged, unit))

    def test_a1_evidence_round_set_before_the_head_holds_until_set_again(self) -> None:
        wt, tagged, unit, head = self.round()
        why = f"State {self.opened!r} was set before the head {head}: set State at {head}"
        self.all_held(self.entries(wt, tagged, unit), why)
        set_state(self, wt, "fix", f"evidence round at {head}")
        self.all_queued(self.entries(wt, tagged, unit))

    # A2: every hold message and hint names `evidence round at <head>`.

    def test_a2_the_hold_names_evidence_round_at_the_head(self) -> None:
        wt, tagged, unit, head = self.round()
        set_state(self, wt, "fix", "fixing D4")
        self.all_held(
            self.entries(wt, tagged, unit), f"the journal State is 'fixing D4': set State evidence round at {head}"
        )

    def todo(self) -> list[str]:
        return [x.strip() for x in self.ok(self.home, "status").out.splitlines() if x.strip().startswith("todo:")]

    def test_a2_the_to_do_status_and_land_name_evidence_round(self) -> None:
        """An `evidence round` set before the head: the to-do resumes with the hold's reason, as for any
        State that says ready; then a State that opens no round: land names `evidence round at <head>`."""
        wt, tagged, _, head = self.round()
        self.env["CAMPAIGN_IDLE"] = "0"  # nothing moves the quest but the lead
        before = f"State {self.opened!r} was set before the head {head}: set State at {head}"
        self.assertIn(f"todo: resume fix: {before}: `campaign status fix`", self.todo())
        set_state(self, wt, "fix", "fixing D4")
        why = f"the journal State is 'fixing D4': set State evidence round at {head}"
        todo = self.todo()
        land = self.run_cli(self.home, "land", "fix").text
        self.assertIn(f"reruns of {tagged} held: {why}", land)
        self.assertIn(f"(verify held: {why})", land)
        shown = "\n".join([*todo, self.ok(self.home, "status", "fix").out, self.ok(wt, "brief").out, land])
        self.assertIn("set State evidence round at", shown)
        self.assertNotIn("ready for review", shown)

    def test_a2_the_guard_s_hint_names_evidence_round(self) -> None:
        self.started("spin", files="spin/**")
        campaign = str(self.home / ".campaign/demo")
        for i in range(3):  # three rounds cancelled before any job started: the guard speaks
            submitted = time.time() - 3 * 3600
            d = self.root / "jobs" / f"261124-000000-{i:06x}"
            d.mkdir(parents=True)
            spec = {"cmd": "true", "quest": "spin", "campaign": campaign, "submitted": submitted}
            spec |= {"level": "light", "commit": f"{i + 1:040x}", "repo": str(self.home)}
            (d / "spec.json").write_text(json.dumps(spec))
            (d / "state.json").write_text(json.dumps({"state": "cancelled", "ended": submitted + 7200}))
            (d / "for.json").write_text(
                json.dumps({"tags": [{"campaign": campaign, "quest": "spin", "fails_without": False, "for": ["A1"]}]})
            )
        out = self.run_cli(self.home, "status").out
        self.assertIn("spin queued evidence at 3 heads", out)
        self.assertIn("submit one round per State evidence round at the head", out)
        self.assertNotIn("ready for review", out)

    # A3: the States of rounds in flight still release, and the to-do's round test reads all three.

    def test_a3_ready_for_review_and_waiting_on_jobs_still_release(self) -> None:
        wt, tagged, unit, head = self.round()
        set_state(self, wt, "fix", f"ready for review at {head}")
        said = self.entries(wt, tagged, unit)
        self.all_queued(said)
        set_state(self, wt, "fix", f"waiting on jobs {said['submit --for'][1].split()[0]}")
        self.all_queued(self.entries(wt, tagged, unit))

    def test_a3_the_to_do_s_round_test_reads_all_three(self) -> None:
        """A review is proposed once a job is submitted since the round's State, whichever of the three
        opened it, and a run of them counts from its oldest."""
        wt = self.started("deep", files="deep.py", risk="high")
        self.criteria("deep", "- A1 deep: a test")
        review = "todo: review deep: its journal says"
        for i, state in enumerate(
            ("evidence round at {}", "ready for review at {}", "waiting on jobs (evidence round at {})")
        ):
            self.commit(wt, {"deep.py": f"x = {i}\nassert x == {i}\n"})
            set_state(self, wt, "deep", state.format(self.code(wt)))
            self.assertNotIn(review, self.ok(self.home, "status").out, state)
            jid = self.submit(wt, "--quest", "deep", "--for", "A1", "--", f"python3 deep.py # {i}")
            self.ok(self.home, "wait", jid, "--timeout", "60")
            self.assertIn(review, self.ok(self.home, "status").out, state)
        set_state(self, wt, "deep", f"waiting on jobs {jid}")  # a run from `waiting on jobs (evidence round...)`
        self.assertIn(f"{review} waiting on jobs {jid}; then launch its", self.ok(self.home, "status").out)


class Waiting(CampaignCase):
    """`activity` classes a quest by its State: one that opened a round waits like a ready one."""

    def test_a_quest_at_evidence_round_held_by_a_dependency_is_waiting(self) -> None:
        """A quest whose State opened a round, held only by a dependency not yet landed, is "waiting":
        a lead item for it would ask the lead to move what only the landing moves."""
        self.started("dep", files="dep.py")
        wt = self.started("feat", files="app.py", after="dep")
        set_state(self, wt, "feat", f"evidence round at {self.git(wt, 'rev-parse', 'HEAD').strip()}")
        stamp = time.time() - 7200
        for path in (wt / ".campaign/demo/journal/feat.md", self.wt("dep") / ".campaign/demo/journal/dep.md"):
            os.utime(path, (stamp, stamp))
        tool = campaign_module()
        with mock.patch.dict(os.environ, self.env, clear=True):
            doing = tool.campaign.activity(tool.find_campaign(self.home), tool.all_jobs())
        self.assertEqual(doing["feat"][0], "waiting", doing)
