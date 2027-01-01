"""The CI that speaks for a commit: per workflow, its newest run at the nearest commit whose code is
the commit's own that ran it (Xapiand msg-844)."""

from __future__ import annotations

import json
import os
import sys
import unittest
from typing import Any
from unittest import mock

from harness import CampaignCase, campaign_module


class CiUnion(CampaignCase):
    def setUp(self) -> None:
        super().setUp()
        self.ok(self.home, "config", "ci=github")
        self.ids: dict[tuple[str, str], int] = {}  # (commit, workflow) -> its run's id, kept across changes
        gh = self.root / "bin" / "gh"
        gh.write_text(
            f"#!{sys.executable}\n"
            "import json, sys\n"
            f"ci = json.load(open({str(self.root / 'gh.json')!r}))\n"
            "a = sys.argv[1:]\n"
            "if a[:2] == ['run', 'list']:\n"
            "    commit = a[a.index('--commit') + 1]\n"
            "    if commit in ci['fail']:\n"
            "        sys.exit('HTTP 502')\n"
            "    print(json.dumps(ci['runs'].get(commit, [])))\n"
            "else:\n"
            "    print(json.dumps({'jobs': ci['jobs'].get(a[2], [])}))\n"
        )
        gh.chmod(0o755)
        self.ci({})
        self.b = self.started("b", files="lib/**,NOTES.md", check="unit:light:5=python3 app.py")
        self.code = self.commit(self.b, {"lib/util.py": "X = 2\n"})
        self.ready_for_review(self.b, "b")
        self.verified("b")  # its round's end: journal commits on top of the code commit, unless apart
        self.tip = self.commit(self.b, {"NOTES.md": "notes\n"})  # a head whose code is the code commit's either way
        self.assertNotEqual(self.tip, self.code)

    def ci(self, runs: dict[str, dict[str, str]], fail: tuple[str, ...] = ()) -> None:
        """CI's runs: commit -> {workflow: its conclusion ("" while it runs)}, each with one job; the
        run lists at FAIL fail."""
        listed: dict[str, list[dict[str, Any]]] = {}
        jobs: dict[str, list[dict[str, str]]] = {}
        for commit, flows in runs.items():
            for name, conclusion in flows.items():
                run = self.ids.setdefault((commit, name), len(self.ids) + 1)
                status = "completed" if conclusion else "in_progress"
                listed.setdefault(commit, []).append(
                    {"databaseId": run, "name": name, "status": status, "conclusion": conclusion}
                )
                jobs[str(run)] = [{"name": f"{name} job", "status": status, "conclusion": conclusion}]
        (self.root / "gh.json").write_text(json.dumps({"runs": listed, "jobs": jobs, "fail": list(fail)}))

    def reads(self, commit: str) -> tuple[str, list[int], list[str], Any]:
        """What ci_state, ci_run_ids, ci_jobs and ci_at say about COMMIT, asked afresh."""
        tool = campaign_module()
        with mock.patch.dict(os.environ, self.env, clear=True):
            tool.ci.ci_fresh()
            jobs = tool.ci.ci_jobs(self.home, commit)
            names = [str(j["name"]) for j in jobs] if isinstance(jobs, list) else [jobs]
            at = tool.ci.ci_at(self.home, commit)
            return tool.ci.ci_state(self.home, commit, []), tool.ci.ci_run_ids(self.home, commit, []), names, at

    def job_reads(self, commit: str, name: str) -> str:
        tool = campaign_module()
        with mock.patch.dict(os.environ, self.env, clear=True):
            tool.ci.ci_fresh()
            answer: str = tool.ci.ci_job(self.home, commit, name)
            return answer

    def test_a1_a_workflow_queued_at_the_code_commit_holds_a_journal_heads_land(self) -> None:
        """msg-844: the journal head ran one workflow (W1); the code commit's W2 is queued, then red."""
        self.ci({self.code: {"W1": "success", "W2": ""}, self.tip: {"W1": "success"}})
        self.fails(self.home, "land", "b", match="running: W2")
        state, runs, jobs, at = self.reads(self.tip)
        self.assertEqual(state, "running: W2")
        self.assertEqual(runs, [self.ids[self.tip, "W1"], self.ids[self.code, "W2"]])
        self.assertEqual(jobs, ["W1 job", "W2 job"])
        self.assertEqual(at.commit, self.tip)  # the nearest commit that ran any names it
        self.assertEqual(self.job_reads(self.tip, "W2"), "CI job 'W2' is running")

        self.ci({self.code: {"W1": "success", "W2": "failure"}, self.tip: {"W1": "success"}})
        self.fails(self.home, "land", "b", match="failed: W2 (failure)")
        self.assertEqual(self.reads(self.tip)[0], "failed: W2 (failure)")
        self.assertEqual(self.job_reads(self.tip, "W2"), "CI job W2 job failed")

        self.ci({self.code: {"W1": "success", "W2": "success"}, self.tip: {"W1": "success"}})
        self.ok(self.home, "land", "b")
        landed = self.quest("b")["landed"][0]["ci"]
        self.assertEqual(landed, {"commit": self.tip, "runs": [self.ids[self.tip, "W1"], self.ids[self.code, "W2"]]})

    def test_a2_the_nearer_run_of_a_workflow_speaks(self) -> None:
        self.ci({self.code: {"W1": "failure", "W2": "success"}, self.tip: {"W1": "success"}})
        state, runs, jobs, _ = self.reads(self.tip)
        self.assertEqual(state, "success")  # the code commit's red W1 is the head's green W1's past
        self.assertEqual(runs, [self.ids[self.tip, "W1"], self.ids[self.code, "W2"]])
        self.assertEqual(jobs, ["W1 job", "W2 job"])
        self.assertEqual(self.job_reads(self.tip, "W1"), "success")

        self.ci({self.code: {"W1": "success", "W2": "success"}, self.tip: {"W1": "failure"}})
        self.assertEqual(self.reads(self.tip)[0], "failed: W1 (failure)")
        self.assertEqual(self.job_reads(self.tip, "W1"), "CI job W1 job failed")
        self.fails(self.home, "land", "b", match="failed: W1 (failure)")

    def test_a2_a_head_with_no_runs_reads_its_code_commits(self) -> None:
        self.ci({self.code: {"W1": "", "W2": "success"}})
        state, runs, jobs, at = self.reads(self.tip)
        self.assertEqual(state, "running: W1")
        self.assertEqual(runs, [self.ids[self.code, "W1"], self.ids[self.code, "W2"]])
        self.assertEqual(jobs, ["W1 job", "W2 job"])
        self.assertEqual(at.commit, self.code)
        self.fails(self.home, "land", "b", match="running: W1")

        self.ci({self.code: {"W1": "success", "W2": "success"}})
        self.ok(self.home, "land", "b")
        landed = self.quest("b")["landed"][0]["ci"]
        self.assertEqual(landed, {"commit": self.code, "runs": [self.ids[self.code, "W1"], self.ids[self.code, "W2"]]})

    def test_a_failed_ask_at_the_code_commit_fails_the_read(self) -> None:
        """The head's own runs cannot say whether the code commit ran a workflow they lack."""
        self.ci({self.code: {"W2": "failure"}, self.tip: {"W1": "success"}}, fail=(self.code,))
        state, runs, jobs, at = self.reads(self.tip)
        self.assertEqual((state, runs, jobs), ("gh failed: HTTP 502", [], ["gh failed: HTTP 502"]))
        self.assertNotEqual(at.code, 0)
        self.fails(self.home, "land", "b", match="gh failed")


if __name__ == "__main__":
    unittest.main()
