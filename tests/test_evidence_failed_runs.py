"""A run that failed at the code keeps its criterion unmet: tagged for it or cited in its rows, until a
commit changes that code. Runs with no result (124-127, cancelled), at other code, or meant to fail
(--fails-without) do not count."""

from __future__ import annotations

from pathlib import Path

from harness import CampaignCase, campaign_module

PASSES = "python3 app.py | grep -q 2"
FLAKES = "python3 app.py | grep -q 3"  # the same test failing at the same code: exit 1
JOURNAL = ".campaign/demo/journal/fix.md"
FLAKY = (  # fails on its first run and passes on every later one, at the same code
    "import os, sys\n"
    "from pathlib import Path\n"
    "jobs = next(d for d in Path(os.environ['JOB_DIR']).resolve().parents if d.name == 'jobs')\n"
    "mark = jobs / 'flaky-ran'\n"
    "if mark.exists():\n"
    "    sys.exit(0)\n"
    "mark.touch()\n"
    "sys.exit(1)\n"
)


class FailedRuns(CampaignCase):
    def opened(self, criteria: str = "- A1 prints two: a regression test", **started: str) -> Path:
        wt = self.started("fix", files="app.py,flaky.py,README.md", **started)
        brief = self.home / ".campaign/demo/quests/fix.md"
        brief.write_text(brief.read_text().replace("None in this test.", criteria))
        self.git(self.home, "commit", "-qam", "criteria")
        self.commit(wt, {"app.py": "print(2)\n", "flaky.py": FLAKY})
        return wt

    def tag(self, wt: Path, *args: str) -> str:
        return self.submit(wt, "--quest", "fix", "--for", "A1", *args)

    def settled(self, *jobs: str) -> None:
        """The gate checks at the head and JOBS have ended, some of them failed."""
        self.ok(self.home, "verify", "fix")
        self.run_cli(self.home, "wait", "--quest", "fix", "--timeout", "90", timeout=120)
        for jid in jobs:
            self.run_cli(self.home, "wait", jid, "--timeout", "90", timeout=120)
            self.assertNotIn(self.job(jid)["state"], ("queued", "running"), jid)

    def lands(self, wt: Path, *other: str) -> None:
        """A1 is met in status, brief and land, whatever OTHER jobs ended as."""
        out = self.ok(self.home, "status", "fix").out
        self.assertIn("A1  met", out)
        brief = self.ok(wt, "brief").out
        self.assertNotIn("criteria without evidence", brief)
        self.ok(self.home, "land", "fix")
        recorded = self.quest("fix")["landed"][0]["criteria"]["A1"]
        for jid in other:
            self.assertNotIn(jid, recorded)

    def refused(self, wt: Path, failed: str) -> None:
        """A1 is unmet in status, brief and land, each naming FAILED and its exit."""
        named = f"{failed} failed (exit 1) at the code of"
        self.assertIn(named, self.fails(self.home, "land", "fix", match="criteria without evidence at").text)
        out = self.ok(self.home, "status", "fix").out
        self.assertNotIn("A1  met", out)
        self.assertIn(named, out)
        self.assertIn(named, self.ok(wt, "brief").out)

    # -- A1: the 2026-12-02 shape

    def test_a1_a_failed_run_beside_a_passed_one_blocks_until_the_code_changes(self) -> None:
        wt = self.opened()
        passed = self.tag(wt, "--", PASSES)
        failed = self.tag(wt, "--", FLAKES)
        self.settled(passed, failed)
        self.assertEqual((self.job(passed)["state"], self.job(failed)["state"]), ("done", "failed"))
        self.assertEqual(self.job(failed)["exit"], 1)
        self.refused(wt, failed)
        self.commit(wt, {"README.md": "app, documented\n"})  # docs only: the failure is still at this code
        self.settled()
        self.refused(wt, failed)
        self.commit(wt, {"app.py": "print(2)  # the fix\n"})
        rerun = self.ok(self.home, "job", "rerun", passed).out.split(":")[0]
        self.settled(rerun)
        self.lands(wt, failed)

    # -- A2: what does not block

    def test_a2_a_failed_run_at_older_code_does_not_block(self) -> None:
        wt = self.opened()
        failed = self.tag(wt, "--", FLAKES)
        self.settled(failed)
        self.assertEqual(self.job(failed)["state"], "failed")
        self.commit(wt, {"app.py": "print(2)  # the fix\n"})
        passed = self.tag(wt, "--", PASSES)
        self.settled(passed)
        self.lands(wt, failed)

    def test_a2_a_cancelled_run_does_not_block(self) -> None:
        wt = self.opened()
        gone = self.tag(wt, "--", "sleep 60; exit 1")
        self.ok(self.home, "job", "cancel", gone)
        passed = self.tag(wt, "--", PASSES)
        self.settled(passed, gone)
        self.assertEqual(self.job(gone)["state"], "cancelled")
        self.lands(wt, gone)

    def no_result(self, code: int, state: str) -> None:
        wt = self.opened()
        ended = self.tag(wt, "--", f"exit {code}")
        passed = self.tag(wt, "--", PASSES)
        self.settled(passed, ended)
        self.assertEqual((self.job(ended)["state"], self.job(ended)["exit"]), (state, code))
        self.lands(wt, ended)

    def test_a2_a_run_ended_124_does_not_block(self) -> None:
        self.no_result(124, "timeout")

    def test_a2_a_run_ended_125_does_not_block(self) -> None:
        self.no_result(125, "failed")

    def test_a2_a_run_ended_126_does_not_block(self) -> None:
        self.no_result(126, "failed")

    def test_a2_a_run_ended_127_does_not_block(self) -> None:
        self.no_result(127, "failed")

    def test_a2_a_fails_without_job_s_failure_does_not_block(self) -> None:
        wt = self.opened()
        args = ("--fails-without", "--commit", "main")
        broken = self.tag(wt, *args, "--build", "exit 3", "--", PASSES)  # failed, exit 3: its build
        mutant = self.tag(wt, *args, "--", PASSES)
        passed = self.tag(wt, "--", PASSES)
        self.settled(passed, broken, mutant)
        self.assertEqual((self.job(broken)["state"], self.job(broken)["exit"]), ("failed", 3))
        self.assertEqual(self.job(mutant)["state"], "done")
        self.lands(wt, broken)

    def test_a2_the_outcomes_that_count_as_failed_runs(self) -> None:
        failed_run = campaign_module().failed_run

        def job(state: str, code: int | None, fails_without: int = 0) -> dict[str, object]:
            spec = {"fails_without": fails_without} if fails_without else {}
            return {"id": "j", "spec": spec, "state": {"state": state, "exit": code}}

        counted = {
            ("done", 0, 0): False,
            ("failed", 1, 0): True,
            ("failed", 2, 0): True,
            ("failed", 137, 0): True,  # killed: still a run that did not pass
            ("timeout", 124, 0): False,
            ("failed", 124, 0): False,
            ("failed", 125, 0): False,
            ("failed", 126, 0): False,
            ("failed", 127, 0): False,
            ("cancelled", -1, 0): False,
            ("interrupted", -1, 0): False,
            ("failed", None, 0): False,
            ("failed", 3, 2): False,  # a fails-without job's own failure is read by the mutant rule
            ("failed", 0, 2): False,
        }
        got = {k: failed_run(job(*k)) for k in counted}
        self.assertEqual(got, counted)

    # -- A3: rows and tags agree

    def test_a3_an_untagged_criterion_s_rows_citing_a_failed_run_keep_it_unmet(self) -> None:
        wt = self.opened()
        passed = self.submit(wt, "--quest", "fix", "--", PASSES)
        failed = self.submit(wt, "--quest", "fix", "--", FLAKES)
        self.settled(passed, failed)
        self.commit(wt, {JOURNAL: f"## Evidence\n\n| A1 | {passed}, {failed} |\n"})
        self.refused(wt, failed)
        self.commit(wt, {JOURNAL: f"## Evidence\n\n| A1 | {passed} |\n| A1 | {failed} examined |\n"})
        self.refused(wt, failed)  # another row that passed does not hide it
        self.commit(wt, {JOURNAL: f"## Evidence\n\n| A1 | {passed} |\n"})
        self.settled()
        self.lands(wt, failed)

    def test_a3_a_tagged_criterion_s_row_citing_a_failed_run_keeps_it_unmet(self) -> None:
        wt = self.opened()
        passed = self.tag(wt, "--", PASSES)
        failed = self.submit(wt, "--quest", "fix", "--", FLAKES)  # untagged, cited in the row
        self.settled(passed, failed)
        self.commit(wt, {JOURNAL: f"## Evidence\n\n| A1 | {passed}; {failed} |\n"})
        self.refused(wt, failed)
        self.commit(wt, {JOURNAL: f"## Evidence\n\n| A1 | {passed} |\n"})
        self.settled()
        self.lands(wt, failed)

    # -- A5: the two edges, and the waiver

    def test_a5_a_rerun_that_passes_at_the_same_code_does_not_clear_a_failed_run(self) -> None:
        wt = self.opened()
        failed = self.tag(wt, "--", "python3 flaky.py")
        self.settled(failed)
        rerun = self.ok(self.home, "job", "rerun", failed).out.split(":")[0]
        self.settled(rerun)
        self.assertNotEqual(rerun, failed)
        self.assertEqual((self.job(failed)["state"], self.job(rerun)["state"]), ("failed", "done"))
        self.assertEqual(self.job(failed)["exit"], 1)
        self.refused(wt, failed)

    def test_a5_a_failed_run_of_the_check_a_criterion_names_keeps_it_unmet(self) -> None:
        wt = self.opened("- A1 the flake is gone: the `unit` check", check="unit=python3 flaky.py")
        self.settled()
        (failed,) = [j for j in self.quest_jobs() if self.job(j)["state"] == "failed"]
        self.ok(self.home, "verify", "fix", "--force")
        self.run_cli(self.home, "wait", "--quest", "fix", "--timeout", "90", timeout=120)
        self.assertEqual(sorted(self.job(j)["state"] for j in self.quest_jobs()), ["done", "failed"])
        self.refused(wt, failed)
        self.commit(wt, {"flaky.py": FLAKY + "# fixed\n"})
        self.settled()
        self.lands(wt, failed)

    def test_a5_land_waive_passes_one_failed_run_and_records_it(self) -> None:
        wt = self.opened()
        passed = self.tag(wt, "--", PASSES)
        failed = self.tag(wt, "--", FLAKES)
        other = self.tag(wt, "--", "python3 app.py | grep -q 4")  # a second failure, not waived
        self.settled(passed, failed, other)
        self.fails(self.home, "land", "fix", "--waive", failed, match="--waive needs --reason")
        self.fails(
            self.home, "land", "fix", "--waive", passed, "--reason", "r", match=f"--waive {passed}: not a failed"
        )
        refused = self.fails(self.home, "land", "fix", "--waive", failed, "--reason", "the host ran out of memory")
        self.assertIn(f"{other} failed (exit 1)", refused.text)  # only the run it names passes
        self.assertNotIn(f"{failed} failed (exit 1)", refused.text)
        self.assertIn(f"{failed} failed (exit 1)", self.ok(self.home, "status", "fix").out)  # status still names it
        self.ok(self.home, "land", "fix", "--waive", failed, "--waive", other, "--reason", "the host ran out of memory")
        landed = self.quest("fix")["landed"][0]
        self.assertEqual(landed["waived"], {failed: "the host ran out of memory", other: "the host ran out of memory"})
        self.assertTrue(landed["criteria"]["A1"].startswith(passed))

    def quest_jobs(self) -> list[str]:
        return sorted(d.name for d in (self.root / "jobs").iterdir() if (d / "spec.json").exists())
