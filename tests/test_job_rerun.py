"""`job rerun` of a skipped job reruns the predecessors that did not pass and keeps the passed ones; a job
quiet voids runs again, bounded, while the jobs after it wait."""

from __future__ import annotations

import json
import re
import sys
import unittest

import harness  # noqa: F401  # first: it puts the tools' directory on sys.path
from harness import QUIET, CampaignCase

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


class QuietVoids(CampaignCase):
    """quiet voids a run (its hold's deadline, the CPU speed limit) with exit 124 and its own record in the
    job's log: the job runs again up to CAMPAIGN_VOID_RETRIES times, and a job after it waits."""

    def voiding(self, times: int) -> None:
        """quiet, but it voids the hold of a job whose command names VOIDME, TIMES times, as quiet does."""
        count, stub = self.root / "voids", self.root / "bin" / "quiet"
        stub.unlink()
        stub.write_text(
            "#!/bin/sh\n"
            'case "$*" in *VOIDME*)\n'
            f'  n=$(cat "{count}" 2>/dev/null || echo 0)\n'
            f'  if [ "$n" -lt {times} ]; then\n'
            f'    echo $((n + 1)) > "{count}"\n'
            '    echo "quiet: $2 met CPU speed limit 82% at 00:00:00; its result is invalid '
            "(exit 124; the command's was 0)\" >&2\n"
            "    exit 124\n"
            "  fi;;\n"
            "esac\n"
            f'exec "{sys.executable}" "{QUIET}" "$@"\n'
        )
        stub.chmod(0o755)

    def chain(self, cmd: str) -> tuple[str, str]:
        first = self.submit(self.home, "--", cmd)
        after = self.submit(self.home, "--after", first, "--", "true after")
        self.run_cli(self.home, "wait", first, after, "--timeout", "60")
        return first, after

    def test_a_void_requeues_the_job_and_the_job_after_it_waits(self) -> None:
        self.voiding(2)
        voided, after = self.chain("true VOIDME")
        self.assertEqual(self.job(voided)["state"], "done")
        self.assertEqual((self.job(voided)["attempt"], self.job(voided)["voids"]), (3, 2))
        self.assertEqual(self.job(after)["state"], "done", "it waited for the requeued run")

    def test_past_the_bound_a_void_ends_the_job_and_skips_the_job_after_it(self) -> None:
        self.env["CAMPAIGN_VOID_RETRIES"] = "1"
        self.voiding(5)
        voided, after = self.chain("true VOIDME")
        self.assertEqual((self.job(voided)["state"], self.job(voided)["attempt"]), ("timeout", 2))
        self.assertEqual(self.job(after)["state"], "skipped")

    def test_the_commands_own_exit_124_is_no_void(self) -> None:
        own, after = self.chain("exit 124")
        self.assertEqual((self.job(own)["state"], self.job(own)["attempt"]), ("timeout", 1))
        self.assertEqual(self.job(after)["state"], "skipped")


if __name__ == "__main__":
    unittest.main()
