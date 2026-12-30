"""What code a job ran decides reuse and kills: a rerun never reuses across a change to a file the job
reads, every id a rerun is given gets its line, and a fails-without kill is a test that ran and failed."""

from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path

import harness  # noqa: F401  # first: it puts the tools' directory on sys.path
from harness import CampaignCase, campaign_module, scratch

RERUN = re.compile(r"^(\S+)( \(reused\))?: (\S+) at ")  # "NEW (reused): OLD at <commit>"


class Kills(unittest.TestCase):
    """A4: a fails-without counts only a built command whose test failed."""

    def miss(self, st: dict[str, object], text: str) -> str:
        with tempfile.TemporaryDirectory(dir=scratch()) as tmp:
            (log := Path(tmp) / "log").write_text(text)
            return str(campaign_module().fails_without_miss(st, log))

    def test_a4_a_failed_build_is_its_own_miss(self) -> None:
        why = self.miss({"exit": 1, "build": {"exit": 2}}, "FAIL: t\n")
        self.assertIn("build failed: not a kill", why)

    def test_a4_exits_125_to_127_are_misses_whatever_the_log(self) -> None:
        for code in (125, 126, 127):  # Detent msg-730: mutant.sh prints a FAIL line, then exits 126
            why = self.miss({"exit": code, "build": {"exit": 0}}, "FAIL: t outside EXPECT\nno verdict\n")
            self.assertIn("a miss, never a kill", why, code)
        self.assertEqual(self.miss({"exit": 1, "build": {"exit": 0}}, "FAIL: t\n"), "")  # a test that failed


class RerunCode(CampaignCase):
    def rerun(self, *jids: str) -> tuple[str, dict[str, str]]:
        """`job rerun JIDS`: its output and each old id's line."""
        out = self.ok(self.home, "job", "rerun", *jids).out
        lines = {}
        for line in out.splitlines():
            m = RERUN.match(line)
            if m:
                lines[m.group(3)] = line
        return out, lines

    def test_a1_a_rerun_runs_after_a_change_to_a_file_its_inputs_match(self) -> None:
        """msg-693: a page the job reads changed, and its rerun said (reused)."""
        self.env["CAMPAIGN_STRACE"] = ""  # whole-tree identity on every platform: no read sets
        self.commit(self.home, {"run_e2e.sh": "cat site/docs/quickstart.md\n", "site/docs/quickstart.md": "1\n"})
        jid = self.submit(self.home, "--inputs", "site/**", "--", "bash run_e2e.sh")
        self.ok(self.home, "wait", jid)
        self.commit(self.home, {"README.md": "prose\n"})
        self.assertIn("(reused)", self.rerun(jid)[1][jid])  # prose it does not read keeps its run
        self.commit(self.home, {"site/docs/quickstart.md": "2\n"})
        line = self.rerun(jid)[1][jid]
        self.assertNotIn("(reused)", line)
        self.assertNotEqual(RERUN.match(line).group(1), jid)  # type: ignore[union-attr]

    def test_a7_a_rerun_of_many_ids_gives_each_its_line(self) -> None:
        """Detent msg-748: 21 ids printed two old ids and queued none."""
        self.env["CAMPAIGN_STRACE"] = ""
        a, b, c = (self.submit(self.home, "--", cmd) for cmd in ("true a", "false b", "true c"))
        self.run_cli(self.home, "wait", a, b, c, "--timeout", "60")
        self.commit(self.home, {"README.md": "prose\n"})
        out, lines = self.rerun(a, b, c)
        self.assertEqual(set(lines), {a, b, c}, out)
        for kept in (a, c):
            self.assertIn("(reused)", lines[kept])
            self.assertIn(": kept, done at ", lines[kept], "the old one, with why it is kept")
        self.assertNotIn("(reused)", lines[b])
        self.assertIn("1 queued, 2 reused", out, "what it queued is said")


if __name__ == "__main__":
    unittest.main()
