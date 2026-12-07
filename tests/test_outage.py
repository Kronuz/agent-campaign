"""A wind-down: `job submit --retries N` runs a failed job again, and `job list --failed` names the givers-up."""

from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from harness import CampaignCase, campaign_module

FAIL_UNTIL_A3 = 'case "$(basename "$JOB_DIR")" in a3) exit 0;; esac; echo "boom in $(basename "$JOB_DIR")"; exit 1'


class Retries(CampaignCase):
    def settled(self, jid: str) -> dict[str, object]:
        self.ok(self.home, "wait", jid, "--timeout", "90")
        return self.job(jid)

    def test_a_failed_job_runs_again_up_to_its_retries_then_stays_failed(self) -> None:
        jid = self.submit(self.home, "--retries", "2", "--", "echo tried; exit 1")
        self.run_cli(self.home, "wait", jid, "--timeout", "90")
        state = self.job(jid)
        self.assertEqual((state["state"], state["attempt"]), ("failed", 3))
        self.assertEqual(state["exit"], 1)

    def test_a_job_that_passes_on_a_retry_stops_there(self) -> None:
        jid = self.submit(self.home, "--retries", "5", "--", FAIL_UNTIL_A3)
        self.ok(self.home, "wait", jid, "--timeout", "90")
        state = self.job(jid)
        self.assertEqual((state["state"], state["attempt"]), ("done", 3))

    def test_a_passing_job_runs_once_and_a_failing_one_without_retries_runs_once(self) -> None:
        ok = self.submit(self.home, "--retries", "2", "--", "true")
        bad = self.submit(self.home, "--", "false")
        self.run_cli(self.home, "wait", ok, bad, "--timeout", "60")
        self.assertEqual((self.job(ok)["state"], self.job(ok)["attempt"]), ("done", 1))
        self.assertEqual((self.job(bad)["state"], self.job(bad).get("attempt", 1)), ("failed", 1))

    def test_a_cancelled_job_is_never_retried(self) -> None:
        jid = self.submit(self.home, "--retries", "2", "--", "sleep 120")
        self.wait_until(lambda: self.job(jid)["state"] == "running" and "pgid" in self.job(jid))
        self.ok(self.home, "job", "cancel", jid)
        self.run_cli(self.home, "wait", jid, "--timeout", "60")
        time.sleep(2)  # a retry would have queued by now
        state = self.job(jid)
        self.assertEqual((state["state"], state.get("attempt", 1)), ("cancelled", 1))

    def test_a_timeout_counts_as_a_failure(self) -> None:
        hangs_once = 'if [ "$(basename "$JOB_DIR")" = a1 ]; then sleep 300; fi'
        jid = self.submit(self.home, "--retries", "1", "--level", "none", "--minutes", "1", "--", hangs_once)
        began = self.root / "jobs" / jid / "a1" / "began"
        self.wait_until(lambda: began.exists() and began.read_text().strip())
        os.utime(began, (time.time() - 120, time.time() - 120))  # its one minute has passed
        self.run_cli(self.home, "wait", jid, "--timeout", "90")
        state = self.job(jid)
        self.assertEqual((state["state"], state["attempt"]), ("done", 2))

    def test_an_interrupted_job_counts_as_a_failure(self) -> None:
        hangs_once = 'if [ "$(basename "$JOB_DIR")" = a1 ]; then sleep 60; fi'
        jid = self.submit(self.home, "--retries", "1", "--", hangs_once)
        self.wait_until(lambda: self.job(jid)["state"] == "running" and "pgid" in self.job(jid))
        os.kill(self.job(jid)["runner"], 9)
        self.ok(self.home, "wait", jid, "--timeout", "90", timeout=120)
        self.assertEqual((self.job(jid)["state"], self.job(jid)["attempt"]), ("done", 2))


class Record(unittest.TestCase):
    def test_a_retry_lives_in_the_job_record_a_restart_reads(self) -> None:
        module = campaign_module()
        with tempfile.TemporaryDirectory() as directory, mock.patch.dict(os.environ, {"CAMPAIGN_JOBS": directory}):
            d = Path(directory) / "job1"
            (d / "a1").mkdir(parents=True)
            (d / "spec.json").write_text(
                json.dumps({"cmd": "false", "level": "none", "retries": 2, "retry_failed": True})
            )
            (d / "state.json").write_text(json.dumps({"state": "running", "attempt": 1}))
            self.assertTrue(module.finish(module.read_job(d), 1, "failed"))
            fresh = module.read_job(d)  # what a restarted worker or a rebooted host reads
            self.assertEqual((fresh["state"]["state"], fresh["state"]["attempt"]), ("queued", 2))
            self.assertEqual(fresh["spec"]["retries"], 2)
            (d / "state.json").write_text(json.dumps({"state": "running", "attempt": 3}))
            module.finish(module.read_job(d), 1, "failed")
            self.assertEqual(module.read_job(d)["state"]["state"], "failed")


class Listing(CampaignCase):
    def test_list_failed_names_each_given_up_job_its_tries_and_its_log_command(self) -> None:
        gave_up = self.submit(self.home, "--retries", "1", "--what", "the bench", "--", "exit 1")
        passed = self.submit(self.home, "--retries", "1", "--", "true")
        plain = self.submit(self.home, "--", "exit 3")
        self.run_cli(self.home, "wait", gave_up, passed, plain, "--timeout", "90")
        out = self.ok(self.home, "job", "list", "--failed").out
        self.assertIn(gave_up, out)
        self.assertIn("the bench", out)
        self.assertIn("2 tries", out)
        self.assertIn(f"campaign job log {gave_up}", out)
        self.assertNotIn(passed, out)
        self.assertNotIn(plain, out)


if __name__ == "__main__":
    unittest.main()
