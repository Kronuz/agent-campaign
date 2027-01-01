"""A --fails-without job that ended without a failed test in its log (Detent msg-883) keeps its criterion
unmet as an invalid fails-without: the gap names it with its remedy and `land --waive` accepts it, both by
one reading (`invalid_fails_without`)."""

from __future__ import annotations

import os
from pathlib import Path
from unittest import mock

from harness import CampaignCase, campaign_module

PASSES = "python3 app.py | grep -q 2"
KILLS = "python3 app.py | grep -q 2 || { echo 'FAIL: app prints two'; exit 1; }"  # main prints 1


class FailsWithoutGap(CampaignCase):
    def opened(self) -> tuple[Path, str]:
        """Quest `fix` with A1, its fix committed and its plain test passed at the head."""
        wt = self.started("fix", files="app.py")
        brief = self.records / ".campaign/demo/quests/fix.md"
        brief.write_text(brief.read_text().replace("None in this test.", "- A1 prints two: a regression test"))
        self.git(self.records, "commit", "-qam", "criteria")
        self.commit(wt, {"app.py": "print(2)\n"})
        passed = self.submit(wt, "--quest", "fix", "--for", "A1", "--", PASSES)
        self.ok(self.home, "verify", "fix")
        return wt, passed

    def mutants(self, wt: Path, *commands: str) -> list[str]:
        args = ("--quest", "fix", "--for", "A1", "--fails-without", "--commit", "main", "--")
        jids = [self.submit(wt, *args, cmd) for cmd in commands]
        self.run_cli(self.home, "wait", "--quest", "fix", "--timeout", "90", timeout=120)
        return jids

    def named(self, jid: str) -> str:
        return (
            f"{jid} failed: its log shows no failed test (exit 1), so it shows nothing about the fix: a test that "
            "fails prints a FAIL line (`FAIL <what>`): an invalid fails-without, it proves nothing: submit one whose "
            f"log fails a test, or the lead's `land --waive {jid} --reason R`"
        )

    # -- A1: the msg-883 shape

    def test_a1_the_gap_names_an_invalid_fails_without_and_the_waive_accepts_it(self) -> None:
        wt, passed = self.opened()
        (invalid,) = self.mutants(wt, "exit 1")
        job = self.job(invalid)
        self.assertEqual((job["state"], job["exit"]), ("failed", 1))
        self.assertIn("its log shows no failed test (exit 1)", job["note"])
        gap = self.fails(self.home, "land", "fix", match="criteria without evidence at").text
        self.assertIn(self.named(invalid), " ".join(gap.split()))
        self.assertIn(self.named(invalid), " ".join(self.ok(wt, "brief").out.split()))
        self.assertNotIn("A1  met", self.ok(self.home, "status", "fix").out)
        self.fails(self.home, "land", "fix", "--waive", invalid, match="--waive needs --reason")
        self.fails(self.home, "land", "fix", "--waive", passed, "--reason", "r", match=f"--waive {passed}: not a")
        self.ok(self.home, "land", "fix", "--waive", invalid, "--reason", "the soak exited before its test ran")
        landed = self.quest("fix")["landed"][0]
        self.assertEqual(landed["waived"], {invalid: "the soak exited before its test ran"})
        self.assertTrue(landed["criteria"]["A1"].startswith(passed))

    def test_a1_an_invalid_fails_without_beside_a_kill_keeps_nothing_unmet(self) -> None:
        wt, _ = self.opened()
        invalid, kill = self.mutants(wt, "exit 1", KILLS)
        self.assertEqual((self.job(invalid)["state"], self.job(kill)["state"]), ("failed", "done"))
        self.assertIn("A1  met", self.ok(self.home, "status", "fix").out)
        self.assertNotIn("invalid fails-without", self.ok(wt, "brief").out)
        self.fails(self.home, "land", "fix", "--waive", invalid, "--reason", "r", match=f"--waive {invalid}: not a")

    # -- A2: one reading answers the gap and the waive

    def test_a2_the_gap_and_the_waive_read_one_classification(self) -> None:
        wt, _ = self.opened()
        (invalid,) = self.mutants(wt, "exit 1")
        head = self.git(wt, "rev-parse", "HEAD")
        mine = {k: v for k, v in self.env.items() if k.startswith(("CAMPAIGN_", "QUIET_"))}
        with mock.patch.dict(os.environ, mine):
            tool = campaign_module()
            c = tool.Campaign(self.records)
            journals = tool.journals_at(c, self.home, head, "fix")

            def read() -> tuple[str, list[str], str]:
                rows = tool.criteria_evidence(c, "fix", [head], journals)
                gap = tool.unmet_why(rows, ["A1"])
                failed = [jid for r in rows["A1"] for jid in r.get("failed", [])]
                try:
                    waived = tool.waivers(c, "fix", head, journals, waive=[invalid], reason="r")[invalid]
                except tool.CampaignError as e:
                    waived = str(e)
                return gap, failed, waived

            gap, failed, waived = read()
            self.assertIn("an invalid fails-without", gap)
            self.assertEqual((failed, waived), ([invalid], "r"))
            with mock.patch.object(tool.evidence, "invalid_fails_without", return_value=""):
                gap, failed, waived = read()
        self.assertNotIn("an invalid fails-without", gap)
        self.assertIn(f"{invalid} failed: its log shows no failed test", gap)  # still unmet: the reading went
        self.assertEqual(failed, [])
        self.assertIn(f"--waive {invalid}: not a failed run", waived)

    def test_a2_a_waived_invalid_fails_without_keeps_no_criterion_unmet(self) -> None:
        wt, passed = self.opened()
        (invalid,) = self.mutants(wt, "exit 1")
        head = self.git(wt, "rev-parse", "HEAD")
        mine = {k: v for k, v in self.env.items() if k.startswith(("CAMPAIGN_", "QUIET_"))}
        with mock.patch.dict(os.environ, mine):
            tool = campaign_module()
            c = tool.Campaign(self.records)
            journals = tool.journals_at(c, self.home, head, "fix")
            unmet = tool.criteria_evidence(c, "fix", [head], journals)["A1"]
            met = tool.criteria_evidence(c, "fix", [head], journals, waived=[invalid])["A1"]
        self.assertFalse(any(r["met"] for r in unmet))
        self.assertTrue(any(r["met"] and r["evidence"].startswith(passed) for r in met), met)
        self.assertFalse(any(r.get("failed") for r in met))
