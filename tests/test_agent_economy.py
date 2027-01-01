"""Agent economy: per-round usage, spend in brief, the 60-line screen and the journal cap."""

from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from harness import CampaignCase


def at(seconds: float) -> str:
    """An ISO timestamp `seconds` after now, as Claude Code writes them."""
    return datetime.fromtimestamp(time.time() + 600 + seconds, timezone.utc).isoformat().replace("+00:00", "Z")


# (fresh input, cache read, cache write, output) per response
CALLS_1 = [(2, 40_000, 6_000, 100), (2, 46_000, 80_000, 200), (2, 120_000, 1_000, 50)]
CALLS_2 = [(2, 10_000, 90_000, 10)]  # the first call's write is the base, not a rewrite


def weighted(calls: list[tuple[int, int, int, int]]) -> float:
    return sum(i + w * 1.25 + r * 0.1 + o * 5 for i, r, w, o in calls)


class AgentEconomy(CampaignCase):
    def agent(self, project: Path, aid: str, prompt: str, start: float, calls: list[tuple[int, int, int, int]]) -> None:
        """A Claude Code subagent transcript: each response logged twice, as its content blocks are."""
        lines: list[Any] = [{"type": "user", "timestamp": at(start), "message": {"role": "user", "content": prompt}}]
        for n, (fresh, read, write, out) in enumerate(calls):
            usage = {
                "input_tokens": fresh,
                "cache_read_input_tokens": read,
                "cache_creation_input_tokens": write,
                "output_tokens": out,
            }
            message = {"id": f"{aid}-{n}", "model": "claude-opus-5-5", "usage": usage, "content": ["x"]}
            lines += [{"type": "assistant", "timestamp": at(start + 60 * (n + 1)), "message": message}] * 2
        log = project / "s1" / "subagents" / f"agent-{aid}.jsonl"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text("".join(json.dumps(x) + "\n" for x in lines))
        log.with_suffix(".meta.json").write_text(json.dumps({"agentType": "campaign-contributor"}))

    def transcripts(self) -> None:
        project = self.root / "claude" / "-app"
        project.mkdir(parents=True)
        (project / "s1.jsonl").write_text(
            json.dumps({"type": "user", "cwd": str(self.home), "timestamp": at(0)}) + "\n"
        )
        who = f"campaign demo ({self.home})."
        self.agent(project, "c1", f"You are the contributor for quest fix of {who}", 10, CALLS_1)
        self.agent(project, "r1", f"You are the correctness reviewer for quest fix of {who}", 1000, CALLS_2)
        self.agent(project, "c2", f"You resume quest fix of {who}", 2000, CALLS_2)

    def test_usage_reports_rounds_with_context_rewrites_and_weighted_cost(self) -> None:
        self.started("fix", files="app.py")
        self.transcripts()
        u = json.loads(self.ok(self.home, "usage", "--json").out)
        r1, r2 = u["rounds"]
        self.assertEqual((r1["quest"], r1["round"], r1["agents"], r1["calls"]), ("fix", 1, 2, 4))
        self.assertEqual((r1["peak_context"], r1["rewrites"]), (126_002, 1))
        self.assertEqual(r1["median_context"], int((121_002 + 100_002) / 2))
        self.assertEqual(r1["weighted"], weighted(CALLS_1) + weighted(CALLS_2))
        self.assertEqual((r2["round"], r2["agents"], r2["calls"], r2["rewrites"]), (2, 1, 1, 0))
        self.assertEqual(r2["weighted"], weighted(CALLS_2))
        (c1,) = [r for r in u["runs"] if r["agent"] == "c1"]
        self.assertEqual((c1["median_context"], c1["peak_context"], c1["requests"]), (121_002, 126_002, 3))
        self.assertIn("round 2: 1 agent, 1 call, peak context 100k, 0 rewrites", self.ok(self.home, "usage").out)

    def test_brief_shows_each_active_quests_rounds_and_spend(self) -> None:
        self.started("fix", files="app.py")
        self.transcripts()
        out = self.ok(self.home, "brief").out
        self.assertIn("spend: round 1: 2 agents, 4 calls, peak context 126k, 1 rewrite,", out)
        self.assertIn("spend: round 2: 1 agent, 1 call,", out)

    def test_brief_and_status_stop_at_60_lines_and_count_the_rest(self) -> None:
        self.started("fix", files="app.py")
        self.ok(self.home, "message", "demo:", "\n".join(f"note {n}" for n in range(80)), "--from", "x")
        for cmd in ("brief", "status"):
            out = self.ok(self.home, cmd).out.splitlines()
            self.assertEqual(len(out), 61, cmd)
            self.assertTrue(
                any(re.search(rf"^\.\.\. \d+ more lines \(`campaign {cmd} --full`\)$", x) for x in out), cmd
            )
            self.assertGreater(len(self.ok(self.home, cmd, "--full").out.splitlines()), 80)

    def test_the_cap_never_cuts_the_to_do_list(self) -> None:
        for k in range(3):
            self.ok(self.home, "new", f"leaf{k}", "--title", "t", "--risk", "low", "--files", f"leaf{k}.py")
        self.ok(self.home, "message", "demo:", "\n".join(f"note {n}" for n in range(80)), "--from", "x")
        for cmd in ("brief", "status"):
            for flags in ((), ("--full",)):
                out = self.ok(self.home, cmd, *flags).out.splitlines()
                self.assertEqual(out[-1], "todo: start leaf2: launchable: `campaign start leaf2`", (cmd, flags))
                self.assertEqual(len([x for x in out if x.startswith("todo: start")]), 3, (cmd, flags))
            self.assertEqual(len(self.ok(self.home, cmd).out.splitlines()), 61, cmd)

    def long_journal(self) -> Path:
        wt = self.started("fix", files="app.py")
        path = self.record_path(wt, ".campaign") / "demo" / "journal" / "fix.md"
        doing = "".join(f"- step {n}: did a thing\n  and noted it\n" for n in range(1, 101))
        text = path.read_text().replace("## Doing\n", "## Doing\n\n" + doing, 1)
        path.write_text(text)
        return path

    def test_brief_flags_a_journal_over_the_cap(self) -> None:
        path = self.long_journal()
        n = len(path.read_text().splitlines())
        self.assertIn(
            f"journal fix is {n} lines (cap 150): `campaign journal fix --trim`", self.ok(self.home, "brief").out
        )

    def test_journal_trim_moves_old_doing_entries_to_the_history_file(self) -> None:
        path = self.long_journal()
        self.ok(self.home, "journal", "fix", "--trim")
        kept, history = path.read_text(), path.with_name("fix-history.md").read_text()
        self.assertLessEqual(len(kept.splitlines()), 150)
        self.assertIn("- step 100:", kept)  # the newest stays
        self.assertNotIn("- step 1:", kept)
        self.assertIn("- step 1:", history)
        self.assertLess(history.index("- step 1:"), history.index("- step 2:"))
        for section in ("## Next", "## Evidence", "State:"):
            self.assertIn(section, kept)
        self.assertNotIn("journal fix is", self.ok(self.home, "brief").out)
        self.assertIn("no older Doing entries", self.ok(self.home, "journal", "fix", "--trim").out)
