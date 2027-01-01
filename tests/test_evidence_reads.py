"""Evidence reads what the flags and the journal say, and names the rule when it decides."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from harness import CampaignCase, failing


class EvidenceReads(CampaignCase):
    def setUp(self) -> None:
        super().setUp()
        self.runs: dict[str, list[dict[str, Any]]] = {}
        gh = self.root / "bin" / "gh"
        gh.write_text(
            f"#!{sys.executable}\n"
            "import json, sys\n"
            f"runs = json.load(open({str(self.root / 'gh.json')!r}))\n"
            "a = sys.argv[1:]\n"
            "if a[:2] == ['run', 'list']:\n"
            "    print(json.dumps(runs.get(a[a.index('--commit') + 1], [])))\n"
            "else:\n"
            "    run = [r for rs in runs.values() for r in rs if str(r['databaseId']) == a[2]]\n"
            "    print(json.dumps({'jobs': run}))\n"
        )
        gh.chmod(0o755)
        (self.root / "gh.json").write_text("{}")

    def ci(self, commit: str, conclusion: str) -> None:
        """CI's one "build" run at COMMIT, whose one job is "build"."""
        run = {"databaseId": len(self.runs) + 1, "name": "build", "status": "completed", "conclusion": conclusion}
        self.runs[commit] = [run]
        (self.root / "gh.json").write_text(json.dumps(self.runs))

    def criterion(self, pid: str, text: str) -> None:
        brief = self.records / f".campaign/demo/quests/{pid}.md"
        brief.write_text(brief.read_text().replace("None in this test.", text))
        self.git(self.records, "commit", "-qam", f"{pid}: criteria")

    def journal(self, wt: Path, pid: str, rows: str) -> None:
        self.commit(wt, {f".campaign/demo/journal/{pid}.md": f"## Evidence\n\n{rows}"})

    def test_a1_a_repeated_for_appends(self) -> None:
        wt = self.started("fix", files="app.py")
        self.criterion("fix", "- A1 prints two: a probe\n- A2 exits clean: a probe")
        self.commit(wt, {"app.py": "print(2)\n"})
        jid = self.submit(wt, "--quest", "fix", "--for", "A1", "--for", "A2", "--", "python3 app.py | grep -q 2")
        self.ok(self.home, "wait", jid)
        out = self.ok(self.home, "status", "fix").out
        self.assertIn("A1  met", out)
        self.assertIn("A2  met", out)
        for cmd in (("job", "submit"), ("verify",)):
            self.assertIn("a repeated --for appends", " ".join(self.ok(self.home, *cmd, "--help").out.split()))

    def test_a2_a_row_citing_an_untagged_passing_job_says_to_tag_it(self) -> None:
        wt = self.started("fix", files="app.py")
        self.criterion("fix", "- A1 prints two: a probe")
        stale = self.submit(wt, "--quest", "fix", "--for", "A1", "--", "python3 app.py")
        self.ok(self.home, "wait", stale)
        self.commit(wt, {"app.py": "print(2)\n"})
        loose = self.submit(wt, "--quest", "fix", "--", "python3 app.py | grep -q 2")
        self.ok(self.home, "wait", loose)
        self.journal(wt, "fix", f"| A1 | {loose} |\n")
        out = self.ok(self.home, "brief", "fix").out
        self.assertIn(f"{loose} passes here but is not tagged --for A1: tag it", out)
        self.assertIn(f"{stale} ran other code", out)  # the stale tagged job is still named after it
        self.submit(wt, "--quest", "fix", "--for", "A1", "--", "python3 app.py | grep -q 2")  # tags the same job
        self.assertIn("A1  met", self.ok(self.home, "status", "fix").out)

    def test_a3_a_manual_criterion_shows_its_jobs_and_never_gates_on_them(self) -> None:
        wt = self.started("fix", files="app.py")
        self.criterion("fix", "- A1 [manual] the lead reads the sanitizer log")
        self.commit(wt, {"app.py": "print(2)\n"})
        failed = self.submit(wt, "--quest", "fix", "--", "exit 3")
        self.run_cli(self.home, "wait", failed)
        running = self.submit(wt, "--quest", "fix", "--", "sleep 60")
        self.journal(wt, "fix", f"| A1 | the lead read {failed} and {running} |\n")
        out = self.ok(self.home, "brief", "fix").out
        self.assertIn(f"(jobs {failed}, {running} shown, not gated: a [manual] criterion is read by hand)", out)
        self.assertNotIn("land waits for its result", out)
        self.assertIn("A1  met", self.ok(self.home, "status", "fix").out)
        self.ok(self.home, "job", "cancel", running)

    def test_a4_a_fails_without_job_reads_the_same_in_rows_gate_and_rerun(self) -> None:
        wt = self.started("fix", files="app.py")
        self.criterion("fix", "- A1 prints two: a regression test\n- A2 prints two: the same test, by its row")
        self.commit(wt, {"app.py": "print(2)\n"})
        test = failing("python3 app.py | grep -q 2")
        mutant = self.submit(wt, "--quest", "fix", "--for", "A1", "--fails-without", "--commit", "main", "--", test)
        self.ok(self.home, "wait", mutant)
        self.journal(wt, "fix", f"| A1 | {mutant} |\n| A2 | {mutant} |\n")
        out = self.ok(self.home, "brief", "fix").out
        self.assertIn(f"{mutant} fail without the fix: no run tagged --for A1 passed here", out)  # the gate
        self.assertIn(f"{mutant} fail without the fix: a job criterion also needs a run that passes", out)  # a row
        self.assertNotIn("A1: nothing cited proves it", out)
        self.assertIn("still holds", self.ok(self.home, "job", "rerun", mutant, "--commit", "quest/demo/fix").text)
        passing = self.submit(wt, "--quest", "fix", "--for", "A1,A2", "--", test)
        self.ok(self.home, "wait", passing)
        self.journal(wt, "fix", f"| A1 | {mutant} |\n| A2 | {passing}, {mutant} |\n")
        out = self.ok(self.home, "status", "fix").out
        self.assertIn("A1  met", out)
        self.assertIn("A2  met", out)

    def test_a6_bare_ci_artifact_anywhere_and_a_ci_only_verify_say_what_they_read(self) -> None:
        self.ok(self.home, "config", "ci=github")
        wt = self.started("fix", files="app.py", check="suite=ci:build")
        self.criterion(
            "fix", "- A1 CI builds it: the build job\n- A2 N5, N6: the workflow [artifact] lines, `[ci]` aside"
        )
        head = self.commit(wt, {"app.py": "print(2)\n"})
        self.journal(wt, "fix", "| A1 | ci:build |\n| A2 | `app.py` |\n")
        self.ci(self.git(wt, "rev-parse", "HEAD"), "success")
        self.ci(head, "success")
        out = self.ok(self.home, "status", "fix").out
        self.assertIn("A1  met", out)
        self.assertIn("A2  met", out)
        self.fails(wt, "job", "submit", "--quest", "fix", "--for", "A2", "--", "true", match="[artifact] criterion")
        self.round_ended(wt, "fix")
        self.assertIn("suite is ci:build: CI on the pushed branch runs it", self.ok(self.home, "verify", "fix").out)

    def test_a5_a_passed_check_survives_a_forced_and_a_cancelled_twin(self) -> None:
        wt = self.started("fix", files="app.py", check="unit=sleep 3 && python3 app.py")
        self.commit(wt, {"app.py": "print(2)\n"})
        self.verified("fix")
        self.ok(self.home, "verify", "fix", "--force")
        self.ok(self.home, "wait", "--quest", "fix", "--timeout", "90", timeout=120)
        cancelled = self.ok(self.home, "verify", "fix", "--force").out.split("unit: ")[1].split()[0]
        self.ok(self.home, "job", "cancel", cancelled)
        self.assertNotIn("check unit is not green", self.ok(self.home, "brief", "fix").out)
        jobs = len(list((self.root / "jobs").glob("2*")))
        self.assertIn("(reused)", self.ok(self.home, "verify", "fix").out)
        self.assertEqual(len(list((self.root / "jobs").glob("2*"))), jobs, "verify queued a third suite")

    def test_a5_a_checkout_twin_never_answers_a_slot_submit(self) -> None:
        """A5 holds among twins that may stand for one another: a slot run and an own-checkout run of one
        command each answer their own kind's plain submit, whichever passed first (C6)."""
        commit = self.git(self.home, "rev-parse", "HEAD")

        def submit(*args: str) -> str:
            return self.ok(self.home, "job", "submit", "--commit", commit, *args, "--", "true built").out.split()[0]

        checkout = submit("--sync")
        slot = submit("--slot", "s", "--sync", "--force")
        self.assertNotEqual(slot, checkout)
        self.assertEqual(submit("--slot", "s"), slot, "a slot submit took the checkout's run")
        self.assertEqual(submit(), checkout, "a checkout submit took the slot's run")
