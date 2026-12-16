"""job submit refuses a command whose first word holds whitespace: it would run as one program name."""

from __future__ import annotations

import unittest

from harness import CampaignCase


class SubmitArgv(CampaignCase):
    def queued(self) -> list[str]:
        jobs = self.root / "jobs"
        return sorted(p.name for p in jobs.iterdir() if (p / "state.json").exists()) if jobs.exists() else []

    def test_a_quoted_first_word_is_refused_with_its_split_form(self) -> None:
        for words, split in (
            (["python3 tests/run.py", "x"], "-- python3 tests/run.py x"),
            (["--minutes 30 -- python3 t.py", "x"], "-- --minutes 30 -- python3 t.py x"),
        ):
            r = self.run_cli(self.home, "job", "submit", "--level", "none", "--", *words)
            self.assertEqual(r.code, 2, r.text)
            self.assertIn("holds whitespace", r.text)
            self.assertIn(split, r.text)
        self.assertEqual(self.queued(), [], "a refused command queues nothing")

    def test_a_first_word_without_whitespace_is_accepted(self) -> None:
        for words in (["true", "x"], [str(self.root / "bin" / "quiet"), "--help"], ["sleep 0 && true"]):
            self.submit(self.home, "--level", "none", "--", *words)
        self.assertEqual(len(self.queued()), 3)


if __name__ == "__main__":
    unittest.main()
