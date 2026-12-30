"""`claude_runs` parses each transcript once: an unchanged transcript is answered from its parse record,
an appended one parses only its new lines, a rewritten one parses whole, and the totals always equal a
parse from scratch; records of transcripts gone are pruned."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from harness import campaign_module, scratch

SINCE = 1_700_000_000.0
PROMPT = "You are the contributor for quest q1 of campaign demo (/tmp/home)."


def stamp(i: int) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(SINCE + 60 * i))


def reply(i: int, mid: str, fresh: int, out: int) -> str:
    usage = {
        "input_tokens": fresh,
        "cache_creation_input_tokens": 100 * i,
        "cache_read_input_tokens": 1000,
        "output_tokens": out,
    }
    message = {"id": mid, "model": "m1", "content": [{"type": "tool_use"}], "usage": usage}
    return json.dumps({"type": "assistant", "timestamp": stamp(i), "message": message}) + "\n"


def opening() -> str:
    return json.dumps({"type": "user", "timestamp": stamp(0), "cwd": "/w", "message": {"content": PROMPT}}) + "\n"


class BriefUsageCache(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(dir=scratch())).resolve()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.logs = self.root / "claude"
        env = {"CAMPAIGN_JOBS": str(self.root / "jobs"), "CAMPAIGN_CLAUDE_LOGS": str(self.logs)}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.tool = campaign_module()
        self.usage = self.tool.usage
        self.log = self.logs / "proj" / "s1" / "subagents" / "agent-a1.jsonl"
        self.log.parent.mkdir(parents=True)
        (self.logs / "proj" / "s1.jsonl").write_text(opening())
        self.log.write_text(opening() + reply(1, "r1", 10, 5) + reply(2, "r2", 20, 7))

    def totals(self) -> tuple[Any, int]:
        """`transcript_totals` of the agent's log, and how many lines it parsed."""
        with mock.patch.object(self.usage, "fold", wraps=self.usage.fold) as fold:
            got = self.usage.transcript_totals(self.log, SINCE)
        return got, fold.call_count

    def scratch_totals(self) -> Any:
        """The same totals parsed from nothing: no records."""
        shutil.rmtree(self.root / "jobs" / ".usage", ignore_errors=True)
        got, _ = self.totals()
        return got

    def test_an_unchanged_transcript_parses_no_line(self) -> None:
        first, parsed = self.totals()
        self.assertEqual(parsed, 3)
        self.assertEqual(
            (first["tokens"], first["requests"], first["calls"]), (10 + 100 + 1000 + 5 + 20 + 200 + 1000 + 7, 2, 2)
        )
        again, parsed = self.totals()
        self.assertEqual(parsed, 0)
        self.assertEqual(again, first)

    def test_claude_runs_parses_nothing_the_second_time(self) -> None:
        with mock.patch.object(self.usage, "fold", wraps=self.usage.fold) as fold:
            first = self.usage.claude_runs(SINCE)
            cold = fold.call_count
            second = self.usage.claude_runs(SINCE)
        self.assertEqual(cold, 4)  # the agent's 3 lines and the lead's 1
        self.assertEqual(fold.call_count, cold)
        self.assertEqual(second, first)
        self.assertEqual([r["quest"] for r in first[0]], ["q1"])

    def test_an_appended_transcript_parses_only_its_new_lines(self) -> None:
        self.totals()
        with self.log.open("a") as f:
            f.write(reply(3, "r3", 30, 9) + reply(3, "r3", 30, 11))  # one message's two blocks: the last counts
        got, parsed = self.totals()
        self.assertEqual(parsed, 2)
        self.assertEqual((got["requests"], got["output_tokens"], got["ended"]), (3, 5 + 7 + 11, stamp(3)))
        self.assertEqual(got, self.scratch_totals())

    def test_a_line_being_written_counts_once_it_ends(self) -> None:
        self.totals()
        line = reply(3, "r3", 30, 9)
        with self.log.open("a") as f:
            f.write(line[:-1])  # no newline yet: complete JSON, parsed now, kept unparsed
        got, parsed = self.totals()
        self.assertEqual((parsed, got["requests"]), (1, 3))
        with self.log.open("a") as f:
            f.write("\n" + reply(4, "r4", 40, 1))
        got, parsed = self.totals()
        self.assertEqual((parsed, got["requests"]), (2, 4))
        self.assertEqual(got, self.scratch_totals())

    def test_a_rewritten_transcript_parses_whole(self) -> None:
        self.totals()
        text = self.log.read_text().replace('"input_tokens": 10,', '"input_tokens": 90,')
        self.log.write_text(text + reply(3, "r3", 30, 9))  # longer, but its first bytes differ
        got, parsed = self.totals()
        self.assertEqual(parsed, 4)
        self.assertEqual(got["tokens"], 90 + 100 + 1000 + 5 + 20 + 200 + 1000 + 7 + 30 + 300 + 1000 + 9)
        self.assertEqual(got, self.scratch_totals())

    def test_a_shorter_transcript_parses_whole(self) -> None:
        self.totals()
        self.log.write_text(opening() + reply(1, "r1", 10, 5))
        got, parsed = self.totals()
        self.assertEqual((parsed, got["requests"]), (2, 1))

    def test_records_of_transcripts_gone_are_pruned(self) -> None:
        self.totals()
        records = self.root / "jobs" / ".usage"
        self.assertEqual(len([x for x in records.iterdir() if not x.name.startswith(".")]), 1)
        self.log.unlink()
        self.tool.usage._pruned[0] = False
        self.usage.parse_dir()
        self.assertEqual([x.name for x in records.iterdir()], [".pruned"])


if __name__ == "__main__":
    unittest.main()
