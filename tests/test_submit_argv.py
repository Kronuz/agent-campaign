"""job submit refuses a command whose first word names no program: it would exit 127. The hint runs as shown."""

from __future__ import annotations

import re
import shlex
import unittest

from harness import CampaignCase

ESCAPE = """-- '"/path with space/x" args'"""


class SubmitArgv(CampaignCase):
    def queued(self) -> list[str]:
        jobs = self.root / "jobs"
        return sorted(p.name for p in jobs.iterdir() if (p / "state.json").exists()) if jobs.exists() else []

    def refused(self, *words: str) -> str:
        before = self.queued()
        r = self.run_cli(self.home, "job", "submit", "--level", "none", "--", *words)
        self.assertEqual(r.code, 2, r.text)
        self.assertEqual(self.queued(), before, "a refused command queues nothing")
        return r.text

    def test_a_quoted_first_word_is_refused_with_its_split_form(self) -> None:
        for words in (["python3 tests/run.py", "x"], ["/opt/My Tools/run", "x"]):
            text = self.refused(*words)
            self.assertIn("holds whitespace", text)
            self.assertIn(f"-- {shlex.join(words[0].split() + words[1:])};", text)
            self.assertIn(ESCAPE, text)

    def test_a_command_starting_with_a_flag_is_refused_whatever_follows(self) -> None:
        for words, hint in (
            (["--minutes 30 -- python3 t.py", "x"], "campaign job submit --minutes 30 -- python3 t.py x"),
            (
                ["--minutes 30 --level light -- python3 t.py"],
                "campaign job submit --minutes 30 --level light -- python3 t.py",
            ),
            (["--minutes", "30"], "campaign job submit --minutes 30 -- COMMAND"),
        ):
            text = self.refused(*words)
            self.assertIn("options go before --", text)
            self.assertIn(hint, text)
            self.assertNotIn("-- --", text)

    def test_each_hint_runs_as_shown(self) -> None:
        for words, command in (
            (["--minutes 5 --level none -- true", "x"], "true x"),
            (["true y", "x"], "true y x"),
        ):
            text = self.refused(*words)
            m = re.search(r"campaign job submit (.*)$", text, re.M) or re.search(r"give it as words, (-- .*?);", text)
            assert m, text
            hint = shlex.split(m.group(1))
            r = self.ok(self.home, "job", "submit", *(["--level", "none"] if hint[0] == "--" else []), *hint)
            self.assertIn(f"command: {command}\n", r.text)

    def test_a_first_word_naming_a_program_is_accepted(self) -> None:
        for words in (["true", "x"], [str(self.root / "bin" / "quiet"), "--help"], ["sleep 0 && true"]):
            self.submit(self.home, "--level", "none", "--", *words)
        self.assertEqual(len(self.queued()), 3)


if __name__ == "__main__":
    unittest.main()
