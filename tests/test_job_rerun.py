"""`job rerun` of a skipped job: it reruns the predecessors that did not pass and keeps the passed ones."""

from __future__ import annotations

import json
import re
import unittest

import harness  # noqa: F401  # first: it puts the tools' directory on sys.path
from harness import CampaignCase

RERUN = re.compile(r"^(\S+)(?: \(reused\))?: (\S+) at ", re.M)  # "NEW: OLD at <commit>"


class RerunChain(CampaignCase):
    """A skipped job's chain holds passed and unpassed jobs: its rerun queues the unpassed ones again,
    after them and the passed originals, and nothing passed runs twice."""

    def runs_of(self, cmd: str) -> int:
        """How many jobs on record run CMD."""
        return sum(json.loads(p.read_text())["cmd"] == cmd for p in (self.root / "jobs").glob("*/spec.json"))

    def rerun(self, jid: str) -> dict[str, str]:
        """`job rerun JID`: each job it queued again, old id -> new id."""
        return {old: new for new, old in RERUN.findall(self.ok(self.home, "job", "rerun", jid).out)}

    def test_a_skipped_jobs_rerun_requeues_only_what_did_not_pass(self) -> None:
        flaky = self.root / "flaky"
        passed = self.submit(self.home, "--", "true passed round")
        voided = self.submit(self.home, "--", f"test -e {flaky} || {{ touch {flaky}; exit 1; }}")
        final = self.submit(self.home, "--after", f"{passed},{voided}", "--", "true final")
        self.run_cli(self.home, "wait", passed, voided, final, "--timeout", "60")
        self.assertEqual([self.job(x)["state"] for x in (passed, voided, final)], ["done", "failed", "skipped"])
        new = self.rerun(final)
        self.assertEqual(set(new), {voided, final}, "the passed round is kept as it is")
        spec = json.loads((self.root / "jobs" / new[final] / "spec.json").read_text())
        self.assertEqual(spec["after"], [passed, new[voided]], "after the passed original and the new run")
        self.ok(self.home, "wait", new[final], "--timeout", "60")
        self.assertEqual(self.job(new[final])["state"], "done")
        self.assertEqual(self.runs_of("true passed round"), 1, "nothing passed runs twice")

    def test_an_unpassed_predecessors_own_unpassed_predecessors_rerun_too(self) -> None:
        flaky = self.root / "flaky"
        first = self.submit(self.home, "--", f"test -e {flaky} || {{ touch {flaky}; exit 1; }}")
        mid = self.submit(self.home, "--after", first, "--", "true mid")
        final = self.submit(self.home, "--after", mid, "--", "true final")
        self.run_cli(self.home, "wait", first, mid, final, "--timeout", "60")
        self.assertEqual([self.job(x)["state"] for x in (first, mid, final)], ["failed", "skipped", "skipped"])
        new = self.rerun(final)
        self.assertEqual(set(new), {first, mid, final})
        spec = json.loads((self.root / "jobs" / new[mid] / "spec.json").read_text())
        self.assertEqual(spec["after"], [new[first]])
        self.ok(self.home, "wait", new[final], "--timeout", "60")
        self.assertEqual([self.job(new[x])["state"] for x in (first, mid, final)], ["done", "done", "done"])


if __name__ == "__main__":
    unittest.main()
