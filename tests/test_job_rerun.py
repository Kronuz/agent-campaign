"""`job rerun` of a skipped job reruns the predecessors that did not pass and keeps the passed ones; a job
quiet voids runs again, bounded, while the jobs after it wait."""

from __future__ import annotations

import json
import re
import sys
import unittest

import harness  # noqa: F401  # first: it puts the tools' directory on sys.path
from harness import QUIET, CampaignCase
from test_slot_stamp import stub_ninja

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

    def test_a_rerun_after_a_chain_that_all_passed_runs_only_the_named_job(self) -> None:
        flaky = self.root / "flaky"
        rounds = [self.submit(self.home, "--", f"true round {i}") for i in range(3)]
        final = self.submit(
            self.home, "--after", ",".join(rounds), "--", f"test -e {flaky} || {{ touch {flaky}; exit 1; }}"
        )
        self.run_cli(self.home, "wait", *rounds, final, "--timeout", "60")
        self.assertEqual([self.job(x)["state"] for x in (*rounds, final)], ["done"] * 3 + ["failed"])
        new = self.rerun(final)
        self.assertEqual(set(new), {final}, "only the named job runs again")
        spec = json.loads((self.root / "jobs" / new[final] / "spec.json").read_text())
        self.assertEqual(spec["after"], rounds, "after the passed originals")
        self.ok(self.home, "wait", new[final], "--timeout", "60")
        self.assertEqual(self.job(new[final])["state"], "done")
        self.assertEqual([self.runs_of(f"true round {i}") for i in range(3)], [1, 1, 1], "nothing passed runs twice")

    def test_a_rerun_after_a_rerun_slot_build_chains_after_its_newest_run(self) -> None:
        """Detent msg-714: the build reran since its dependent failed; the dependent's rerun runs after
        that newest run, whose outputs the slot holds, not after the original."""
        self.rerun_after_newest_build()

    def test_a_rerun_finds_the_newest_build_by_its_identity_not_its_stored_key(self) -> None:
        """The build's stored key differs from the one its spec gives now (`reuse.keyed` recomputes
        it): the rerun still finds the newest run filed under the build's identity."""
        self.rerun_after_newest_build(stored_key="an-older-key")

    def rerun_after_newest_build(self, stored_key: str = "") -> None:
        hold, flaky = self.root / "hold", self.root / "flaky"
        stub_ninja(self.root / "bin")  # a build tool: its dry run says when `build` is complete
        build = f"while [ -e {hold} ]; do sleep 0.1; done; mkdir -p build && echo x > build/out && ninja -C build"
        built = self.submit(self.home, "--slot", "s", "--", build)
        test = self.submit(
            self.home,
            "--slot",
            "s",
            "--after",
            built,
            "--",
            f"cat build/out && {{ test -e {flaky} || {{ touch {flaky}; exit 1; }}; }}",
        )
        self.run_cli(self.home, "wait", built, test, "--timeout", "60")
        self.assertEqual([self.job(x)["state"] for x in (built, test)], ["done", "failed"])
        hold.touch()
        again = self.submit(self.home, "--slot", "s", "--force", "--", build)
        self.assertNotEqual(again, built)
        if stored_key:
            path = self.root / "jobs" / built / "spec.json"
            path.write_text(json.dumps({**json.loads(path.read_text()), "key": stored_key}))
        out = self.ok(self.home, "job", "rerun", test).out
        self.assertIn(f"{test}: after {again}, the newest run of the slot build {built}", out)
        new = {old: new for new, old in RERUN.findall(out)}
        spec = json.loads((self.root / "jobs" / new[test] / "spec.json").read_text())
        self.assertEqual(spec["after"], [again])
        hold.unlink()
        self.ok(self.home, "wait", again, new[test], "--timeout", "60")
        self.assertEqual([self.job(x)["state"] for x in (again, new[test])], ["done", "done"])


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
