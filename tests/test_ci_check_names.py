"""A gate check `ci:NAME` means the jobs whose names contain NAME and every job of a workflow named
NAME; a name matching nothing says what exists, and `new`/`set` warn of it (Xapiand msg-895)."""

from __future__ import annotations

import json
import os
import sys
import unittest
from typing import Any
from unittest import mock

from harness import CampaignCase, campaign_module

BUILD = "Build + unit + smoke"
TSAN = "Unit tests under TSan"


class CiCheckNames(CampaignCase):
    def setUp(self) -> None:
        super().setUp()
        gh = self.root / "bin" / "gh"
        gh.write_text(
            f"#!{sys.executable}\n"
            "import json, sys\n"
            f"ci = json.load(open({str(self.root / 'gh.json')!r}))\n"
            "a = sys.argv[1:]\n"
            "if ci['fail']:\n"
            "    sys.exit(ci['fail'])\n"
            "if a[:2] == ['run', 'list']:\n"
            "    key = a[a.index('--commit') + 1] if '--commit' in a else 'branch:' + a[a.index('--branch') + 1]\n"
            "    print(json.dumps(ci['runs'].get(key, [])))\n"
            "elif a[:2] == ['run', 'view']:\n"
            "    print(json.dumps({'jobs': ci['jobs'].get(a[2], [])}))\n"
            "else:\n"
            "    print(json.dumps({}))\n"
        )
        gh.chmod(0o755)
        self.runs = 0  # run ids so far: a new set of runs gets new ids (a green run's jobs are kept for good)
        self.ci({})

    def ci(self, runs: dict[str, dict[str, dict[str, str]]], fail: str = "") -> None:
        """CI's runs: commit (or branch:NAME) -> {workflow: {job: its conclusion}}; every gh call
        fails with FAIL."""
        listed: dict[str, list[dict[str, Any]]] = {}
        jobs: dict[str, list[dict[str, str]]] = {}
        for at, flows in runs.items():
            for flow, named in flows.items():
                self.runs += 1
                run = self.runs
                listed.setdefault(at, []).append(
                    {"databaseId": run, "name": flow, "status": "completed", "conclusion": "success"}
                )
                jobs[str(run)] = [{"name": n, "status": "completed", "conclusion": c} for n, c in named.items()]
        (self.root / "gh.json").write_text(json.dumps({"runs": listed, "jobs": jobs, "fail": fail}))

    def ci_job(self, commit: str, name: str) -> str:
        tool = campaign_module()
        with mock.patch.dict(os.environ, self.env, clear=True):
            tool.ci.ci_fresh()
            answer: str = tool.ci.ci_job(self.home, commit, name)
            return answer

    def checks(self, pid: str) -> dict[str, str]:
        return {x["name"]: x["cmd"] for x in self.quest(pid)["checks"]}

    def test_a1_a_workflow_name_means_every_job_of_its_run(self) -> None:
        """msg-895: workflow 'CI', whose jobs' names do not contain 'CI'."""
        head = self.git(self.home, "rev-parse", "HEAD")
        self.ci({head: {"CI": {BUILD: "success", TSAN: "success"}, "Lint": {"ruff": "failure"}}})
        self.assertEqual(self.ci_job(head, "CI"), "success")
        self.assertEqual(self.ci_job(head, "ci"), "success")  # case ignored, as for jobs
        self.ci({head: {"CI": {BUILD: "success", TSAN: "failure"}, "Lint": {"ruff": "success"}}})
        self.assertEqual(self.ci_job(head, "CI"), f"CI job {TSAN} failed")

    def test_a1_a_gate_check_named_by_its_workflow_passes_through_brief(self) -> None:
        wt = self.started("q", check="ci=ci:CI")
        head = self.git(wt, "rev-parse", "HEAD")
        self.ci({head: {"CI": {BUILD: "success", TSAN: "success"}}})
        out = self.ok(self.home, "brief", "q").out
        self.assertNotIn("no CI job", out)
        self.assertNotIn("check ci is not green", out)
        self.ci({head: {"CI": {BUILD: "success", TSAN: "failure"}}})
        self.assertIn(f"CI job {TSAN} failed", self.ok(self.home, "brief", "q").out)

    def test_a_job_substring_keeps_meaning_its_jobs_only(self) -> None:
        """The contract: the job-substring match stays; a workflow match is added to it."""
        head = self.git(self.home, "rev-parse", "HEAD")
        self.ci({head: {"CI": {BUILD: "failure", TSAN: "success"}}})
        self.assertEqual(self.ci_job(head, "TSan"), "success")
        self.assertEqual(self.ci_job(head, "Build"), f"CI job {BUILD} failed")

    def test_a2_a_name_matching_nothing_lists_what_runs_there(self) -> None:
        head = self.git(self.home, "rev-parse", "HEAD")
        self.ci({head: {"CI": {BUILD: "success", TSAN: "success"}, "Docs": {}}})
        said = self.ci_job(head, "Nope")
        self.assertNotIn("push the branch", said)
        self.assertEqual(
            said,
            f"no CI job or workflow named 'Nope' at {head[:12]}; its CI has workflow 'CI': "
            f"'{BUILD}', '{TSAN}'; workflow 'Docs': no jobs",
        )

    def test_a2_a_commit_without_runs_still_asks_for_a_push(self) -> None:
        head = self.git(self.home, "rev-parse", "HEAD")
        self.assertIn("(push the branch)", self.ci_job(head, "CI"))

    def test_a3_new_and_set_warn_of_a_name_matching_nothing_and_record_it(self) -> None:
        self.ci({"branch:main": {"CI": {BUILD: "success", TSAN: "success"}}})
        out = self.ok(self.home, "new", "q", "--title", "q", "--risk", "low", "--check", "gate=ci:Nope").out
        self.assertIn(
            f"warning: ci:Nope matches no CI job or workflow in main's latest runs; they have workflow 'CI': "
            f"'{BUILD}', '{TSAN}'",
            out,
        )
        self.assertEqual(self.checks("q"), {"gate": "ci:Nope"})
        out = self.ok(self.home, "set", "q", "--check", "tsan=ci:Nothing", "--check", "ci=ci:CI").out
        self.assertIn("warning: ci:Nothing matches no CI job or workflow in main's latest runs", out)
        self.assertNotIn("ci:CI", out)
        self.assertEqual(self.checks("q"), {"gate": "ci:Nope", "tsan": "ci:Nothing", "ci": "ci:CI"})

    def test_a3_a_matching_name_is_quiet_and_an_offline_gh_only_warns(self) -> None:
        self.ci({"branch:main": {"CI": {BUILD: "success", TSAN: "success"}}})
        out = self.ok(self.home, "new", "q", "--title", "q", "--risk", "low", "--check", "gate=ci:TSan").out
        self.assertNotIn("warning", out)
        self.ci({}, fail="error connecting to api.github.com")
        out = self.ok(self.home, "set", "q", "--check", "ci=ci:CI").out
        self.assertIn(
            "warning: could not check ci:CI against main's CI: gh failed: error connecting to api.github.com", out
        )
        self.assertEqual(self.checks("q"), {"gate": "ci:TSan", "ci": "ci:CI"})


if __name__ == "__main__":
    unittest.main()
