"""Criteria, the evidence jobs give them, and the gates that read it."""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from unittest import mock

from harness import FAILS, CampaignCase, campaign_module, failed_job, failing
from test_evidence_once import CHECK


class Evidence(CampaignCase):
    def test_status_starts_no_git_process_per_job(self) -> None:
        wt = self.started("fix", files="app.py")

        def git_processes() -> int:
            trace = self.root / "git-trace.log"
            self.ok(self.home, "status")  # warms anything status computes once
            self.env["GIT_TRACE"] = str(trace)
            self.ok(self.home, "status")
            del self.env["GIT_TRACE"]
            count = trace.read_text().count("trace: built-in: git")
            trace.unlink()
            return count

        before = git_processes()
        for n in range(4):  # each job at its own commit, so each has its own code tree
            self.commit(wt, {"app.py": f"print({n})\n"})
            self.submit(wt, "--quest", "fix", "--sync", "--", "true", str(n))
        self.assertEqual(git_processes(), before)

    def test_code_trees_leave_out_only_the_campaigns_files(self) -> None:
        campaign = campaign_module()
        repo = self.repo("shapes", {"a.py": "1\n", ".campaignx/f": "y\n"})
        commits = [self.git(repo, "rev-parse", "HEAD")]
        for files in ({".campaign/demo/state.json": "{}\n"}, {"docs/guide.md": "g\n"}, {".campaign/x/PLAN.md": "p\n"}):
            commits.append(self.commit(repo, files))
        self.git(repo, "rm", "-q", "-r", "docs")
        commits.append(self.commit(repo, {"a.py": "1\n"}))
        trees = [campaign.code_tree(repo, c) for c in commits]
        self.assertEqual(trees[0], self.git(repo, "rev-parse", f"{commits[0]}^{{tree}}"))  # nothing to leave out
        self.assertEqual((trees[1], trees[3], trees[4]), (trees[0], trees[2], trees[0]))  # campaign files never count
        self.assertNotEqual(trees[0], trees[2])  # docs/guide.md does, and .campaignx is code

    def test_evidence_outlives_documentation_only_commits_its_command_does_not_name(self) -> None:
        wt = self.started("fix", files="app.py,README.md,docs/**")
        tested = self.commit(wt, {"app.py": "print(2)\n"})
        self.verified("fix")
        self.commit(wt, {"README.md": "app, documented\n"})
        self.commit(wt, {"docs/perf.md": "the numbers\n"})
        jobs = len(list((self.root / "jobs").glob("2*")))
        out = self.ok(self.home, "verify", "fix").out
        self.assertIn(f"(reused: passed at {tested[:12]}; ignores docs-only README.md, docs/perf.md)", out)
        self.assertEqual(len(list((self.root / "jobs").glob("2*"))), jobs, "verify reran a check for docs")
        brief = self.ok(self.home, "brief", "fix").out
        self.assertIn(f"passed at {tested[:12]}; ignores docs-only README.md, docs/perf.md", brief)
        self.assertNotIn("check unit is not green", brief)
        self.ok(self.home, "land", "fix")
        (landing,) = self.quest("fix")["landed"]
        self.assertEqual(landing["evidence"][0]["docs"], ["README.md", "docs/perf.md"])
        named = self.started("named", files="app.py,README.md", check="unit=python3 app.py && cat README.md")
        self.commit(named, {"app.py": "print(3)\n"})
        self.verified("named")
        self.commit(named, {"README.md": "what the check reads\n"})
        self.assertIn("check unit is not green", self.ok(self.home, "brief", "named").out)  # its command names it
        self.commit(named, {"app.py": "print(4)\n", "docs/later.md": "x\n"})
        self.assertIn("check unit is not green", self.ok(self.home, "brief", "named").out)

    def test_docs_that_tests_execute_void_the_evidence(self) -> None:
        self.ok(self.home, "config", "tested_docs=docs/site/**")
        wt = self.started("fix", files="app.py,docs/**")
        self.commit(wt, {"app.py": "print(2)\n"})
        self.verified("fix")
        self.commit(wt, {"docs/notes.md": "prose\n"})
        self.assertNotIn("check unit is not green", self.ok(self.home, "brief", "fix").out)  # plain docs keep it
        self.commit(wt, {"docs/site/api.md": "a request the e2e runs\n"})
        self.assertIn("check unit is not green", self.ok(self.home, "brief", "fix").out)
        self.assertIn("tested_docs=docs/site/**", self.ok(self.home, "config").out)

    def test_brief_warns_of_a_criterion_row_outside_the_evidence_section(self) -> None:
        wt = self.started("fix", files="app.py")
        brief = self.records / ".campaign/demo/quests/fix.md"
        brief.write_text(brief.read_text().replace("None in this test.", "- A1 [manual] reads well\n- A5 [manual] ok"))
        self.git(self.records, "commit", "-qam", "criteria")
        journal = "## Evidence\n\n| A1 | the lead read it |\n\n## Result\n\n| Row | Value |\n|---|---|\n| A5 | ok |\n"
        self.commit(wt, {".campaign/demo/journal/fix.md": journal})
        out = self.ok(wt, "brief").out
        self.assertIn("  - fix's journal has a row for A5 under `## Result`: landing reads only `## Evidence`\n", out)
        self.assertNotIn("row for A1", out)

    def test_each_criterion_needs_the_kind_of_evidence_it_names(self) -> None:
        wt = self.started("fix", files="app.py,docs/**")
        brief = self.records / ".campaign/demo/quests/fix.md"
        criteria = (
            "- A1 prints two: the unit check\n- A2 [artifact] the results note: docs/perf/fix.md\n"
            "- A3 [decision] the owner approves the name\n- A4 [manual] the output reads well: the lead reads it"
        )
        brief.write_text(brief.read_text().replace("None in this test.", criteria))
        self.git(self.records, "commit", "-qam", "criteria")
        self.commit(wt, {"app.py": "print(2)\n", "docs/perf/fix.md": "2x\n"})
        jid = self.ok(self.home, "verify", "fix").out.split()[1]
        self.ok(self.home, "wait", jid)
        journal = ".campaign/demo/journal/fix.md"
        rows = "| A1 | tested it, all green |\n| A2 | `docs/perf/gone.md` |\n| A3 | D1 |\n| A4 | |\n"
        self.commit(wt, {journal: f"## Evidence\n\n{rows}"})
        self.fails(self.home, "land", "fix", match="criteria without evidence at")
        out = self.ok(self.home, "status", "fix").out
        self.assertIn("names no job", out)
        self.assertIn("docs/perf/gone.md is not in", out)
        self.assertIn("names no decision in PLAN.md", out)
        rows = f"| A1 | {jid} |\n| A2 | `docs/perf/fix.md` |\n| A3 | D1 |\n| A4 | the lead read the output |\n"
        self.commit(wt, {journal: f"## Evidence\n\n{rows}"})
        self.fails(self.home, "land", "fix", match=": A3 (")
        plan = self.records / ".campaign/demo/PLAN.md"
        plan.write_text(plan.read_text() + "| D1 | 2026-11-08 | name it fix | owner | short |\n")
        self.git(self.records, "commit", "-qam", "decision D1")
        out = self.ok(self.home, "status", "fix").out
        self.assertIn("A4  met      [manual] the output reads well", out)
        self.ok(self.home, "land", "fix")

    def test_a_criterion_naming_one_gate_check_or_a_bare_path_needs_no_journal_row(self) -> None:
        checks = ("--check", "unit=python3 app.py", "--check", "lint=true")
        self.ok(self.home, "new", "fix", "--title", "fix", "--risk", "low", "--files", "app.py,docs/**", *checks)
        self.ok(self.home, "start", "fix")
        wt = self.wt("fix")
        brief = self.records / ".campaign/demo/quests/fix.md"
        criteria = (
            "- A1 prints two: the `unit`\n  check\n- A2 [artifact] the results note\n"
            "- A3 both pass: the `unit` check and the `lint` check\n- A4 holds: a regression test"
        )
        brief.write_text(brief.read_text().replace("None in this test.", criteria))
        self.git(self.records, "commit", "-qam", "criteria")
        self.commit(wt, {"app.py": "print(2)\n", "docs/perf/fix.md": "2x\n"})
        self.verified("fix")
        self.commit(wt, {".campaign/demo/journal/fix.md": "## Evidence\n\n| A2 | docs/perf/fix.md. |\n"})
        out = self.ok(self.home, "status", "fix").out
        self.assertIn("A1  met", out)  # the check its text names passed at the head
        self.assertIn("A2  met", out)  # a bare path that exists
        self.assertIn("a criterion names one gate check of its quest", out)
        refused = self.fails(self.home, "land", "fix", match="criteria without evidence at")
        self.assertIn(": A3-A4 (", refused.text)  # two checks named, and no evidence at all
        brief.write_text(brief.read_text().replace("the `unit` check and the `lint` check", "the `lint` check"))
        self.git(self.records, "commit", "-qam", "one check")
        self.submit(wt, "--quest", "fix", "--for", "A4", "--fails-without", "--", "true")  # passes: no failing test
        brief.write_text(brief.read_text().replace("a regression test", "the `unit` check"))
        self.git(self.records, "commit", "-qam", "named")
        self.run_cli(self.home, "wait", "--quest", "fix", "--timeout", "60")
        self.fails(self.home, "land", "fix", match=": A4 (")  # a passing check, but no failing job without the fix
        mutant = self.submit(wt, "--quest", "fix", "--for", "A4", "--fails-without", "--", FAILS)
        self.ok(self.home, "wait", mutant, "--timeout", "60")
        self.ok(self.home, "land", "fix")

    def test_cited_jobs_count_only_when_they_passed_at_the_code_being_landed(self) -> None:
        wt = self.started("fix", files="app.py")
        brief = self.records / ".campaign/demo/quests/fix.md"
        brief.write_text(brief.read_text().replace("None in this test.", "- A1 prints two: a probe"))
        self.git(self.records, "commit", "-qam", "criteria")
        self.commit(wt, {"app.py": "print(2)\n"})
        probe = self.submit(wt, "--quest", "fix", "--", "python3 app.py | grep -q 2")
        broken = self.submit(wt, "--quest", "fix", "--", "exit 3")
        self.ok(self.home, "wait", probe)
        self.run_cli(self.home, "wait", broken, "--timeout", "60")
        journal = ".campaign/demo/journal/fix.md"
        self.commit(wt, {journal: f"## Evidence\n\n| A1 | {broken} |\n"})
        self.verified("fix")
        out = self.ok(self.home, "status", "fix").out
        self.assertIn("    A1  pending  prints two: a probe\n", out)
        self.assertIn(f"journal: {broken} ({broken} failed)\n", out)
        self.fails(self.home, "land", "fix", match="criteria without evidence")
        self.commit(wt, {journal: f"State: ready for review\n\n## Evidence\n\n| A1 | {probe} |\n"})
        self.assertIn("    A1  met      prints two: a probe\n", self.ok(self.home, "status", "fix").out)
        self.commit(wt, {"app.py": "print(2)  # the code moves on after the probe\n"})
        self.verified("fix")
        r = self.fails(self.home, "land", "fix")
        self.assertIn(f"evidence jobs ran other code than {self.git(wt, 'rev-parse', 'HEAD')[:12]}", r.text)
        self.assertIn(f"`campaign job rerun {probe}`", r.text)
        rerun = self.ok(self.home, "job", "rerun", probe).out.split(":")[0]
        self.ok(self.home, "wait", rerun)
        self.ok(self.home, "land", "fix")  # the row still names the probe; its rerun at this code counts

    def test_brief_names_the_newer_job_that_replaces_a_cited_one(self) -> None:
        wt = self.started("fix", files="app.py")
        brief = self.records / ".campaign/demo/quests/fix.md"
        brief.write_text(brief.read_text().replace("None in this test.", "- A1 prints two: a probe"))
        self.git(self.records, "commit", "-qam", "criteria")
        self.commit(wt, {"app.py": "print(2)\n"})
        probe = self.submit(wt, "--quest", "fix", "--sync", "--", "python3 app.py | grep -q 2")
        journal = ".campaign/demo/journal/fix.md"
        self.commit(wt, {journal: f"## Evidence\n\n| A1 | {probe} |\n"})
        self.assertNotIn("replaces it", self.ok(wt, "brief").out)
        self.commit(wt, {"app.py": "print(2)  # the code moves on\n"})
        rerun = self.ok(self.home, "job", "rerun", probe).out.split(":")[0]
        self.ok(self.home, "wait", rerun)
        out = self.ok(wt, "brief").out
        self.assertIn(f"  - A1 in fix cites {probe}; {rerun} replaces it (done at ", out)
        [quest] = json.loads(self.ok(wt, "brief", "--json").out)["quests"]
        self.assertEqual([(r["job"], r["by"]) for r in quest["replaced"]], [(probe, rerun)])
        self.commit(wt, {journal: f"## Evidence\n\n| A1 | {rerun} |\n"})
        self.assertNotIn("replaces it", self.ok(wt, "brief").out)

    def test_a_cited_job_that_ran_after_another_counts(self) -> None:
        wt = self.started("fix", files="app.py")
        brief = self.records / ".campaign/demo/quests/fix.md"
        brief.write_text(brief.read_text().replace("None in this test.", "- A1 prints two: a probe"))
        self.git(self.records, "commit", "-qam", "criteria")
        self.commit(wt, {"app.py": "print(2)\n"})
        build = self.submit(wt, "--quest", "fix", "--", "true")
        probe = self.submit(wt, "--quest", "fix", "--after", build, "--", "python3 app.py | grep -q 2")
        self.ok(self.home, "wait", probe)
        self.commit(wt, {".campaign/demo/journal/fix.md": f"## Evidence\n\n| A1 | {probe} |\n"})
        self.assertIn("    A1  met      prints two: a probe\n", self.ok(self.home, "status", "fix").out)

    def scoped(self) -> Path:
        """A quest with a whole-tree build-test (unit) and a bench check whose inputs are lib/**."""
        self.ok(self.home, "config", "tested_docs=docs/**")  # docs the tests run: whole-tree evidence ignores none
        wt = self.started("fast", files="app.py,lib/**,docs/**,CMakeLists.txt", check="unit:light:5=python3 app.py")
        self.fails(self.home, "set", "fast", "--inputs", "bench=lib/**", match="has no check bench")
        self.ok(
            self.home, "set", "fast", "--check", "unit:light:5=python3 app.py", "--check", "bench=test -f lib/util.py"
        )
        self.fails(self.home, "set", "fast", "--inputs", "bench=lib/**", match="inputs narrowed to lib/**")
        self.ok(self.home, "set", "fast", "--inputs", "bench=lib/**", "--weaken", "bench reads only lib/")
        self.assertEqual(self.ok(self.home, "get", "fast", "inputs").out, "bench=lib/**\n")
        brief = self.records / ".campaign/demo/quests/fast.md"
        brief.write_text(brief.read_text().replace("None in this test.", "- A1 the bench holds: the bench check"))
        self.git(self.records, "commit", "-qam", "criteria")
        return wt

    def test_input_scoped_evidence_outlives_commits_outside_its_inputs(self) -> None:
        wt = self.scoped()
        self.commit(wt, {"app.py": "print(2)\n"})
        self.verified("fast")
        bench = self.ok(self.home, "get", "fast", "check").out  # the checks still read as before
        self.assertIn("bench:light:30=test -f lib/util.py", bench)
        (jid,) = [
            j.name for j in (self.root / "jobs").glob("2*") if "check bench" in j.joinpath("spec.json").read_text()
        ]
        self.commit(wt, {".campaign/demo/journal/fast.md": f"## Evidence\n\n| A1 | {jid} |\n"})
        tested = self.commit(wt, {"docs/guide.md": "a page the e2e runs\n"})
        jobs = len(list((self.root / "jobs").glob("2*")))
        out = self.ok(self.home, "verify", "fast").out
        self.assertIn(f"bench: {jid} (reused: its inputs are unchanged since", out)
        self.assertEqual(len(list((self.root / "jobs").glob("2*"))), jobs + 1, "only the build-test reruns")
        self.ok(self.home, "wait", "--quest", "fast", "--timeout", "90", timeout=120)
        self.assertIn("    A1  met      the bench holds", self.ok(self.home, "status", "fast").out)
        self.commit(wt, {"app.py": "print(3)\n"})  # code outside the inputs: the bench holds, the build-test not
        brief = self.ok(self.home, "brief", "fast").out
        self.assertNotIn("check bench is not green", brief)
        self.assertIn("check unit is not green", brief)
        self.fails(self.home, "land", "fast", match="check unit is not green")
        self.verified("fast")
        self.ok(self.home, "land", "fast")
        (landing,) = self.quest("fast")["landed"]
        scoped = [e for e in landing["evidence"] if e.get("inputs")]
        self.assertEqual(
            [(e["job"], e["inputs"], e["commit"]) for e in scoped], [(jid, ["lib/**"], scoped[0]["commit"])]
        )
        self.assertNotEqual(scoped[0]["commit"], tested)

    def test_input_scoped_evidence_is_void_when_an_input_or_build_file_changes(self) -> None:
        wt = self.scoped()
        self.commit(wt, {"app.py": "print(2)\n"})
        self.verified("fast")
        for files in ({"lib/util.py": "X = 2\n"}, {"lib/new.py": "Y = 1\n"}, {"CMakeLists.txt": "project(x)\n"}):
            self.commit(wt, files)
            self.assertIn("check bench is not green", self.ok(self.home, "brief", "fast").out, files)
            self.verified("fast")
        named = self.started("named", files="tools/**", check="unit=python3 app.py")
        self.ok(self.home, "set", "named", "--check", "unit=python3 app.py", "--check", "probe=sh tools/probe.sh")
        self.ok(self.home, "set", "named", "--inputs", "probe=lib/**", "--weaken", "the probe reads lib/")
        self.commit(named, {"tools/probe.sh": "true\n"})
        self.verified("named")
        self.commit(named, {"tools/probe.sh": "true  # the script the command runs\n"})
        self.assertIn("check probe is not green", self.ok(self.home, "brief", "named").out)

    def test_input_scoped_evidence_reads_a_sibling_of_its_script_only_when_declared(self) -> None:
        """Declared --inputs replace the siblings of the script a command names (check-inputs A4): a
        helper beside it is an input once the globs name it."""
        wt = self.started("sib", files="tools/**", check="unit=python3 app.py")
        self.ok(self.home, "set", "sib", "--check", "unit=python3 app.py", "--check", "probe=sh tools/probe.sh")
        self.ok(self.home, "set", "sib", "--inputs", "probe=lib/**,tools/helper.sh", "--weaken", "what the probe reads")
        files = {"tools/probe.sh": 'sh "$(dirname "$0")/helper.sh"\n', "tools/helper.sh": "true\n"}
        self.commit(wt, {**files, "tools/other.sh": "true\n"})
        self.verified("sib")
        self.assertNotIn("check probe is not green", self.ok(self.home, "brief", "sib").out)
        self.commit(wt, {"tools/other.sh": "exit 1\n"})  # a sibling no glob names
        self.assertNotIn("check probe is not green", self.ok(self.home, "brief", "sib").out)
        self.commit(wt, {"tools/helper.sh": "exit 1\n"})  # the sibling the script calls, declared
        self.assertIn("check probe is not green", self.ok(self.home, "brief", "sib").out)

    def test_inputs_never_replace_the_whole_tree_build_test(self) -> None:
        self.ok(self.home, "new", "solo", "--title", "solo", "--check", "unit=true")
        self.fails(self.home, "set", "solo", "--inputs", "unit=lib/**", "--weaken", "x", match="keep one without them")
        self.assertIn(
            "a file it reads outside them is not checked", " ".join(self.ok(self.home, "set", "--help").out.split())
        )
        self.fails(
            self.home,
            "new",
            "ci",
            "--title",
            "ci",
            "--check",
            "unit=ci:build",
            "--check",
            "b=true",
            "--inputs",
            "unit=x",
        )
        self.ok(self.home, "set", "solo", "--later", "slow=true", "--inputs", "slow=lib/**")
        self.ok(self.home, "set", "solo", "--inputs", "slow=")  # cleared: whole-tree again, a stronger check
        self.assertNotIn("inputs", self.quest("solo")["checks"][1])

    def test_land_needs_green_checks_at_the_exact_head(self) -> None:
        wt = self.started("fix", files="app.py")
        self.commit(wt, {"app.py": "print(2)\n"})
        self.fails(self.home, "land", "fix", match="not green")
        self.verified("fix")
        self.commit(wt, {"app.py": "print(3)\n"})  # the evidence is now for an older commit
        self.fails(self.home, "land", "fix", match="not green")
        self.ready_for_review(wt, "fix")
        self.verified("fix")
        head = self.git(wt, "rev-parse", "HEAD")
        self.ok(self.home, "land", "fix")
        self.assertEqual(self.quest("fix")["status"], "landed")
        record = self.quest("fix")["landed"][0]
        self.assertEqual(record["tested"], head)
        self.assertEqual(record["evidence"][0]["state"], "done")

    def test_status_counts_failures_only_at_the_code_the_quest_has_now(self) -> None:
        wt = self.started("fix", files="app.py")
        self.commit(wt, {"app.py": "print(2)\n"})
        self.verified("fix")
        failed = self.submit(self.home, "--quest", "fix", "--", "exit 1")
        self.run_cli(self.home, "wait", failed, "--timeout", "60")
        out = self.ok(self.home, "status").out
        # the check passed, the probe did not, and no journal mentions it yet
        self.assertIn("jobs at this code: 1 passed, 1 failed; not in a journal yet (`campaign job log ID`):", out)
        self.assertIn(f"    {failed}  exit 1 at ", out)  # which job and what it ran
        self.assertNotIn("criterion with evidence", out)  # a quest with no criteria shows none
        self.commit(wt, {".campaign/demo/journal/fix.md": "a journal commit keeps the code\n"})
        self.assertIn(f"    {failed}  exit 1 at ", self.ok(self.home, "status").out)
        self.commit(wt, {".campaign/demo/journal/fix.md": f"{failed} ran the wrong command\n"})
        out = self.ok(self.home, "status").out
        self.assertIn("jobs at this code: 1 passed, 1 failed (noted in the journals)\n", out)
        self.assertNotIn(f"    {failed}", out)
        other = self.submit(self.home, "--quest", "fix", "--", "exit 2")
        self.run_cli(self.home, "wait", other, "--timeout", "60")
        out = self.ok(self.home, "status").out  # one noted, one not: only the unread one is listed
        self.assertIn("jobs at this code: 1 passed, 2 failed; 1 not in a journal yet (`campaign job log ID`):", out)
        self.assertIn(f"    {other}  exit 2 at ", out)
        self.assertNotIn(f"    {failed}", out)
        self.commit(wt, {"app.py": "print(3)\n"})
        self.assertNotIn("jobs at this code", self.ok(self.home, "status").out)  # history: `campaign job list`

    def test_status_shows_progress_from_the_criteria_and_the_journal(self) -> None:
        wt = self.started("fix", files="app.py")
        brief = self.records / ".campaign/demo/quests/fix.md"
        brief.write_text(
            "# fix\n\n## Acceptance criteria\n\n- A1 [manual] one: a test\n- A2 [manual] two: a test\n- A3 three: a test\n"
        )
        self.git(self.records, "commit", "-qam", "criteria")
        out = self.ok(self.home, "status").out  # the template's placeholder row lists nothing
        self.assertIn("0% 0 of 3 criteria with evidence\n", out)
        self.assertIn("no evidence yet: A1-A3", out)
        journal = "\n".join(
            [
                "# fix: journal",
                "",
                "State: working",
                "",
                "## Next",
                "",
                "1. wire the reader",
                "",
                "## Evidence",
                "",
                "| Criterion | Evidence |",
                "|---|---|",
                "| A1 | job 261106-1 |",
                "| A2 | <pending> |",
                "| A3 | job 261106-2 | Pending |",
                "",
            ]
        )
        self.commit(wt, {".campaign/demo/journal/fix.md": journal})
        out = self.ok(self.home, "status").out
        self.assertIn("33% 1 of 3 criteria with evidence (A1)", out)
        self.assertNotIn("no evidence yet", out)
        self.ok(self.home, "start", "fix", "--task", "two", "--files", "app.py")
        task = self.root / "app-wt/demo/fix--two"
        self.commit(task, {".campaign/demo/journal/fix--two.md": "## Evidence\n\n| A2 | test_two |\n"})
        out = self.ok(self.home, "status").out
        self.assertIn("67% 2 of 3 criteria with evidence (A1-A2)", out)  # a task's evidence counts for its quest
        self.assertNotIn("criteria:", out)  # the list is for one quest's view
        one = self.ok(self.home, "status", "fix").out
        for line in (
            "A1  met      [manual] one: a test",
            "             journal: job 261106-1",
            "A2  met      [manual] two: a test",
            "             journal: <pending>",
            "             two: test_two",
            "A3  pending  three: a test",
            "             journal: job 261106-2 | Pending",
        ):
            self.assertIn(f"    {line}\n", one)
        self.assertIn("two: (no State line)", one)
        self.assertIn("67% of the campaign", out)
        self.assertIn("next: wire the reader", out)
        self.env["CAMPAIGN_BAR"] = "#."
        self.assertIn("#############....... 67% 2 of 3", self.ok(self.home, "status").out)

    def test_campaign_metadata_commits_keep_the_evidence(self) -> None:
        wt = self.started("fix", files="app.py")
        self.commit(wt, {"app.py": "print(2)\n"})
        self.verified("fix")
        work = ".campaign/demo/journal/fix.md"
        self.commit(wt, {work: self.record_path(wt, work).read_text() + "\nEvidence: the unit check.\n"})
        self.assertIn("reused", self.ok(self.home, "verify", "fix").out)
        landed = self.ok(self.home, "land", "fix").out  # main moved only in campaign files: a merge
        self.assertIn(f"(merge {self.quest('fix')['landed'][0]['commit'][:12]})", landed)
        self.commit(self.home, {"docs/notes.md": "not campaign metadata\n"})
        b = self.started("other", files="README.md")
        self.commit(b, {"README.md": "x\n"})
        self.verified("other")
        self.commit(b, {"other.txt": "outside the campaign's files and the docs counts as code\n"})
        self.assertNotIn("reused", self.ok(self.home, "verify", "other").out)

    def test_failing_check_blocks_landing(self) -> None:
        wt = self.started("fix", files="app.py", check="unit=python3 app.py")
        self.commit(wt, {"app.py": "raise SystemExit(3)\n"})
        self.ok(self.home, "verify", "fix")
        self.assertEqual(self.run_cli(self.home, "wait", "--quest", "fix", "--timeout", "60").code, 1)
        self.fails(self.home, "land", "fix", match="failed")

    def test_landed_code_equals_the_tested_code(self) -> None:
        wt = self.started("fix", files="app.py")
        self.commit(wt, {"app.py": "print(2)\n"})
        self.verified("fix")
        self.ok(self.home, "new", "other", "--title", "other", "--risk", "low")  # a state-only commit on main
        self.ok(self.home, "land", "fix")
        tested = self.quest("fix")["landed"][0]["tested"]
        diff = self.git(self.home, "diff", tested, "main", "--", ".", ":(exclude).campaign")
        self.assertEqual(diff, "")

    def test_main_moving_in_code_requires_a_rebase_and_new_evidence(self) -> None:
        a = self.started("a", files="app.py", check="unit=true")
        self.commit(a, {"app.py": "print('a')\n"})
        self.verified("a")
        b = self.started("b", files="lib/**", check="unit=true")
        self.commit(b, {"lib/util.py": "X = 2\n"})
        self.verified("b")
        self.ok(self.home, "land", "a")
        self.fails(self.home, "land", "b", match="merge main into it")
        self.git(b, "rebase", "-q", "main")
        self.fails(self.home, "land", "b", match="not green")
        self.verified("b")
        self.ok(self.home, "land", "b")

    def test_evidence_survives_merges_from_main_that_ci_tests(self) -> None:
        state = self.state()
        state["ci"] = "github"
        (self.records / ".campaign/demo/state.json").write_text(json.dumps(state))
        self.git(self.records, "commit", "-q", "-am", "require CI")
        gh = self.root / "bin" / "gh"
        gh.write_text('#!/bin/sh\necho \'[{"name": "build", "status": "completed", "conclusion": "success"}]\'\n')
        gh.chmod(0o755)
        self.commit(self.home, {"notes/n.txt": "1\n2\n3\n4\n5\n6\n"})
        a = self.started("a", files="tool.py")  # a file b's check does not read (test_job_code_identity: one it does)
        self.commit(a, {"tool.py": "print('a')\n"})
        self.verified("a")
        b = self.started("b", files="lib/**,notes/**")
        brief = self.records / ".campaign/demo/quests/b.md"
        brief.write_text(brief.read_text().replace("None in this test.", "- A1 the probe passes: a probe"))
        self.git(self.records, "commit", "-qam", "criteria")
        self.commit(b, {"lib/util.py": "X = 2\n", "notes/n.txt": "1\n2\n3\n4\n5\n6 b\n"})
        check = "grep -q 2 lib/util.py && grep -q 6 notes/n.txt"  # also reads the file main changes below
        probe = self.submit(b, "--quest", "b", "--", check)
        self.verified("b")
        self.commit(b, {".campaign/demo/journal/b.md": f"State: ready for review\n\n## Evidence\n\n| A1 | {probe} |\n"})
        self.ok(self.home, "land", "a")
        self.fails(self.home, "land", "b", match="merge main into it")
        self.git(b, "merge", "-q", "--no-edit", "main")
        jobs = len(list((self.root / "jobs").glob("2*")))
        out = self.ok(self.home, "verify", "b").out
        self.assertIn("(reused: passed at ", out)
        self.assertIn("only 1 merge from main since, none touching its files", out)
        self.assertEqual(self.submit(b, "--quest", "b", "--", check), probe)
        self.assertEqual(len(list((self.root / "jobs").glob("2*"))), jobs, "a merge from main reran evidence")
        brief_out = self.ok(self.home, "brief", "b").out
        self.assertNotIn("not green", brief_out)
        self.assertNotIn("criteria without evidence", brief_out)
        self.commit(self.home, {"notes/n.txt": "1 main\n2\n3\n4\n5\n6\n"})  # main changes a file b changes
        self.git(b, "merge", "-q", "--no-edit", "main")
        brief_out = self.ok(self.home, "brief", "b").out
        self.assertIn("check unit is not green", brief_out)
        self.assertIn("criteria without evidence", brief_out)
        self.verified("b")
        self.fails(self.home, "land", "b", match="criteria without evidence")
        rerun = self.ok(self.home, "job", "rerun", probe).out.split(":")[0]
        self.ok(self.home, "wait", rerun)
        self.ok(self.home, "land", "b")

    def test_without_ci_the_build_test_runs_at_the_merged_code(self) -> None:
        a = self.started("a", files="app.py")
        self.commit(a, {"app.py": "print('a')\n"})
        self.verified("a")
        b = self.started("b", files="lib/**")
        brief = self.records / ".campaign/demo/quests/b.md"
        brief.write_text(brief.read_text().replace("None in this test.", "- A1 the probe passes: a probe"))
        self.git(self.records, "commit", "-qam", "criteria")
        self.commit(b, {"lib/util.py": "X = 2\n"})
        probe = self.submit(b, "--quest", "b", "--", "grep -q 2 lib/util.py")
        self.verified("b")
        self.commit(b, {".campaign/demo/journal/b.md": f"State: ready for review\n\n## Evidence\n\n| A1 | {probe} |\n"})
        self.ok(self.home, "land", "a")
        self.git(b, "merge", "-q", "--no-edit", "main")
        brief_out = self.ok(self.home, "brief", "b").out
        self.assertIn("check unit is not green", brief_out)  # nothing else tests the merge
        self.assertNotIn("criteria without evidence", brief_out)  # the probe tested b's own code
        self.verified("b")
        self.ok(self.home, "land", "b")

    def test_a_tagged_job_at_new_code_cancels_its_queued_older_role(self) -> None:
        """A resubmit with the same label and criterion replaces the older queued job even when its
        command or environment changed; another label for the criterion is not replaced, but the head
        moved past its code; a running job finishes."""
        wt = self.started("fix", files="app.py")
        self.commit(wt, {"app.py": "print(0)\n"})  # the quest's own code: its jobs are not at main's
        brief = self.records / ".campaign/demo/quests/fix.md"
        brief.write_text(brief.read_text().replace("None in this test.", "- A1 prints two: a probe"))
        self.git(self.records, "commit", "-qam", "criteria")
        go = self.root / "go"
        hold = f"while [ ! -e {go} ]; do sleep 0.1; done"
        gate = self.submit(wt, "--", hold)
        busy = self.submit(wt, "--quest", "fix", "--for", "A1", "--what", "A1 soak", "--", hold)
        self.wait_until(lambda: self.job(busy)["state"] == "running")
        tagged = ("--quest", "fix", "--for", "A1", "--after", gate)
        old = self.submit(wt, *tagged, "--what", "A1 probe", "--env", "X=1", "--", "python3 app.py")
        other = self.submit(wt, *tagged, "--what", "A1 oracle", "--", "true oracle")
        self.git(wt, "checkout", "-q", "--detach")  # the new probe is queued before the head moves
        head = self.commit(wt, {"app.py": "print(2)\n"}, after=self.submitted(other))
        self.git(wt, "checkout", "-q", "quest/demo/fix")
        new = self.submit(wt, *tagged, "--commit", head, "--what", "A1 probe", "--", "python3 app.py | cat")
        self.git(wt, "merge", "-q", "--ff-only", head)
        self.wait_until(lambda: self.job(old)["state"] == self.job(other)["state"] == "cancelled")
        self.assertEqual(self.job(old).get("note"), f"superseded by {new}")
        self.assertEqual(self.job(other).get("note"), f"fix's head moved to {head[:12]}")
        self.submit(wt, "--quest", "fix", "--for", "A1", "--what", "A1 soak", "--", hold + " ")
        self.worker_ticked()
        self.assertEqual(self.job(busy)["state"], "running")
        go.touch()
        self.ok(self.home, "wait", "--quest", "fix", "--timeout", "60")

    def test_tagged_jobs_prove_their_criteria_without_a_table(self) -> None:
        wt = self.started("fix", files="app.py")
        brief = self.records / ".campaign/demo/quests/fix.md"
        criteria = "- A1 prints two: a probe\n- A2 the suite passes\n- A3 [manual] reads well: the lead"
        brief.write_text(brief.read_text().replace("None in this test.", criteria))
        self.git(self.records, "commit", "-qam", "criteria")
        self.commit(wt, {"app.py": "print(2)\n"})
        self.fails(wt, "job", "submit", "--quest", "fix", "--for", "A3", "--", "true", match="[manual] criterion")
        self.fails(wt, "job", "submit", "--quest", "fix", "--for", "A9", "--", "true", match="no criterion A9")
        self.fails(wt, "job", "submit", "--for", "A1", "--", "true", match="add --quest")
        probe = self.submit(wt, "--quest", "fix", "--for", "A1", "--", "python3 app.py | grep -q 2")
        failing = self.submit(wt, "--quest", "fix", "--for", "A2", "--", "exit 4")
        self.ok(self.home, "verify", "fix", "--for", "A2")
        self.run_cli(self.home, "wait", "--quest", "fix", "--timeout", "90", timeout=120)
        journal = ".campaign/demo/journal/fix.md"
        self.commit(wt, {journal: f"## Evidence\n\n| A1 | {failing} |\n| A3 | the lead read the output |\n"})
        out = self.ok(self.home, "status", "fix").out
        failed_here = f"{failing} failed (exit 4) at the code of"
        self.assertNotIn("A1  met", out)  # its tagged probe passed, but the table cites a failed run here
        self.assertNotIn("A2  met", out)  # the suite tagged by verify passed, but another tagged job failed here
        self.assertIn(failed_here, out)
        table = self.ok(wt, "brief").out
        self.assertIn("evidence, for the journal's Evidence table:\n  | Criterion | Evidence |", table)
        self.assertIn(f"  | A1 | <{failed_here}", table)
        self.assertIn("  | A3 | the lead read the output |", table)
        self.commit(wt, {"app.py": "print(2)  # the code moves on\n"})
        self.ready_for_review(wt, "fix")
        self.verified("fix")
        refused = self.fails(self.home, "land", "fix", match="criteria without evidence at")
        self.assertIn(f"`campaign job rerun {probe}`", refused.text)
        self.assertIn(f"{probe} ran other code", self.ok(self.home, "status", "fix").out)
        rerun = self.ok(self.home, "job", "rerun", probe).out.split(":")[0]
        self.ok(self.home, "wait", rerun)
        self.ok(self.home, "land", "fix")  # the rerun carries the tag: same command, the head's code
        self.assertTrue(self.quest("fix")["landed"][0]["criteria"]["A1"].startswith(rerun))  # kept by prune

    def test_a_job_meant_to_fail_never_sends_a_failure_notice(self) -> None:
        calls = self.root / "cmux-calls"
        fake = self.root / "bin" / "cmux"
        fake.write_text(f'#!/bin/sh\nprintf "%s|" "$@" >> {calls}; echo >> {calls}\n')
        fake.chmod(0o755)
        self.env.update(CMUX_WORKSPACE_ID="ws-test", QUIET_NOTIFY_AFTER="0")
        wt = self.started("fix", files="app.py")
        brief = self.records / ".campaign/demo/quests/fix.md"
        brief.write_text(brief.read_text().replace("None in this test.", "- A1 prints two: a regression test"))
        self.git(self.records, "commit", "-qam", "criteria")
        mutant = self.submit(wt, "--quest", "fix", "--for", "A1", "--fails-without", "--", FAILS)
        self.run_cli(wt, "wait", mutant, "--timeout", "60")  # one at a time: the fake cmux's writes interleave
        plain = self.submit(wt, "--quest", "fix", "--", "exit 2")
        self.run_cli(wt, "wait", plain, "--timeout", "60")
        notices = [x for x in calls.read_text().splitlines() if x.startswith("notify|")]
        self.assertTrue(any(f"job-{mutant}: done|" in x for x in notices), notices)
        self.assertTrue(any(f"job-{plain}: failed (exit 2)|" in x for x in notices), notices)
        self.assertFalse(any(f"job-{mutant}: failed" in x for x in notices), "a mutant failing as meant warned")

    def test_a_fails_without_job_must_fail_where_the_fix_is_missing(self) -> None:
        wt = self.started("fix", files="app.py")
        brief = self.records / ".campaign/demo/quests/fix.md"
        brief.write_text(brief.read_text().replace("None in this test.", "- A1 prints two: a regression test"))
        self.git(self.records, "commit", "-qam", "criteria")
        self.commit(wt, {"app.py": "print(2)\n"})
        self.fails(wt, "job", "submit", "--quest", "fix", "--fails-without", "--", "true", match="needs --for")
        test = failing("python3 app.py | grep -q 2")
        self.submit(wt, "--quest", "fix", "--for", "A1", "--", test)
        self.submit(wt, "--quest", "fix", "--for", "A1", "--fails-without", "--commit", "main", "--", test)
        self.submit(wt, "--quest", "fix", "--for", "A1", "--fails-without", "--", test)  # passes: the fix is in
        self.ok(self.home, "verify", "fix")
        self.run_cli(self.home, "wait", "--quest", "fix", "--timeout", "60")
        self.assertIn("A1  met", self.ok(self.home, "status", "fix").out)  # one fails-without job failed
        self.ok(self.home, "land", "fix")
        bad_only = self.started("other", files="lib/**")
        brief = self.records / ".campaign/demo/quests/other.md"
        brief.write_text(brief.read_text().replace("None in this test.", "- A1 holds: a regression test"))
        self.git(self.records, "commit", "-qam", "criteria")
        self.commit(bad_only, {"lib/util.py": "X = 2\n"})
        test = failing("grep -q 2 lib/util.py")
        plain = self.submit(bad_only, "--quest", "other", "--for", "A1", "--", test)
        args = ("--quest", "other", "--for", "A1", "--fails-without")
        inverted = self.submit(bad_only, *args, "--", test)
        self.assertNotEqual(plain, inverted, "the flag is part of a job's identity")
        mutant = self.submit(bad_only, *args, "--commit", "main", "--", failing("grep -q 1 lib/util.py"))
        self.ok(self.home, "verify", "other")
        self.run_cli(self.home, "wait", "--quest", "other", "--timeout", "60")
        self.assertIn(f"{mutant} failed: the test passed without the fix", self.ok(bad_only, "brief").out)
        self.assertEqual(self.job(mutant)["exit"], 0)  # the recorded exit is the command's own
        self.fails(self.home, "land", "other", match="criteria without evidence")
        good = self.submit(
            bad_only,
            "--quest",
            "other",
            "--for",
            "A1",
            "--fails-without",
            "--commit",
            "main",
            "--",
            test,
        )
        self.ok(self.home, "wait", good)
        self.assertEqual(self.job(good)["state"], "done")
        self.assertIn(
            "failed without the fix, as it must (FAIL: grep -q 2 lib/util.py; exit 1)", self.job(good)["note"]
        )
        self.ok(self.home, "land", "other")

    def test_a_fails_without_job_never_counts_a_command_that_did_not_run(self) -> None:
        wt = self.started("fix", files="app.py")
        brief = self.records / ".campaign/demo/quests/fix.md"
        brief.write_text(brief.read_text().replace("None in this test.", "- A1 holds: a regression test"))
        self.git(self.records, "commit", "-qam", "criteria")
        self.commit(wt, {"app.py": "print(2)\n"})
        args = ("--quest", "fix", "--for", "A1", "--fails-without", "--commit", "main")
        missing = self.submit(wt, *args, "--", "no-such-command-here")  # exit 127
        unrunnable = self.submit(wt, *args, "--", "/etc/hosts")  # exit 126
        broken = self.submit(wt, *args, "--build", "exit 3", "--", "exit 1")
        self.run_cli(self.home, "wait", missing, unrunnable, broken, "--timeout", "60")
        for jid, why in ((missing, "exit 127"), (unrunnable, "exit 126"), (broken, "the mutant did not build")):
            self.assertEqual(self.job(jid)["state"], "failed", jid)
            self.assertIn(why, self.job(jid)["note"])
        self.fails(self.home, "land", "fix", match="criteria without evidence")
        self.assertIn(f"{missing} failed: its log shows no failed test", self.ok(wt, "brief").out)

    def test_a_fails_without_record_is_read_by_the_rule_it_was_submitted_under(self) -> None:
        campaign = campaign_module()

        def job(version: int, state: str, exit_code: int, log: str = "FAIL: the test\n") -> dict[str, object]:
            spec: dict[str, object] = {"fails_without": version} if version else {}
            return failed_job(self.root, spec, {"state": state, "exit": exit_code}, log)

        met, why = campaign.fails_without_met, campaign.fails_without_why
        self.assertTrue(met(job(0, "done", 0)))  # an older, self-inverted command that exited 0
        self.assertFalse(met(job(0, "failed", 1)))
        self.assertIn("had to exit 0", why(job(0, "failed", 1)))
        self.assertTrue(met(job(campaign.FAILS_WITHOUT, "done", 1)))  # the flag's own inversion
        for code in (0, 124):  # passed, or past its deadline: whatever its log shows
            self.assertFalse(met(job(campaign.FAILS_WITHOUT, "done", code)), code)
        for code in (126, 127):  # not runnable, not found: no test ran
            self.assertFalse(met(job(campaign.FAILS_WITHOUT, "done", code, "sh: t: not found\n")), code)
        self.assertFalse(met(job(campaign.FAILS_WITHOUT, "timeout", 124)))
        spec = {"fails_without": campaign.FAILS_WITHOUT}
        self.assertEqual(campaign.outcome(spec, 124)[0], "timeout")
        self.assertEqual(campaign.outcome(spec, 5, cancelled=True)[0], "cancelled")
        self.assertEqual(campaign.outcome({}, 1), ("failed", ""))  # no flag, no inversion
        self.assertEqual(campaign.outcome({}, 0), ("done", ""))

    def test_a_ci_check_is_met_by_its_ci_job_and_queues_nothing(self) -> None:
        conclusion = self.root / "ci-conclusion"
        conclusion.write_text("failure")
        jobs = '{"jobs": [{"name": "AddressSanitizer + UBSan", "status": "completed", "conclusion": "%s"}]}'
        fake = self.root / "bin" / "gh"
        fake.write_text(
            "#!/bin/sh\n"
            'if [ "$2" = list ]; then echo \'[{"databaseId": 7}]\'; '
            f"else printf '{jobs}' \"$(cat {conclusion})\"; fi\n"
        )
        fake.chmod(0o755)
        self.started("san", check="asan=ci:AddressSanitizer")
        self.ok(self.home, "verify", "san")
        self.assertNotIn("san", self.ok(self.home, "job", "list", "--all").out, "a CI check queued a local job")
        refused = self.run_cli(self.home, "land", "san")
        self.assertIn("check asan is not green", refused.out + refused.err)
        self.assertIn("AddressSanitizer + UBSan failed", refused.out + refused.err)
        conclusion.write_text("cancelled")  # superseded by a newer push: not a failure
        superseded = self.run_cli(self.home, "land", "san")
        self.assertIn("AddressSanitizer + UBSan was cancelled, not failed", superseded.out + superseded.err)
        self.assertNotIn("UBSan failed", superseded.out + superseded.err)
        conclusion.write_text("success")
        later = self.run_cli(self.home, "land", "san")
        self.assertNotIn("check asan", later.out + later.err)

    def test_ci_at_the_same_code_speaks_for_a_journal_or_docs_commit(self) -> None:
        tested = self.root / "ci-commit"
        jobs = '{"jobs": [{"name": "AddressSanitizer + UBSan", "status": "completed", "conclusion": "success"}]}'
        fake = self.root / "bin" / "gh"
        listed = f'case "$*" in *"$(cat {tested})"*) echo \'[{{"databaseId": 7}}]\';; *) echo \'[]\';; esac'
        fake.write_text(f"#!/bin/sh\nif [ \"$2\" = list ]; then {listed}; else printf '%s' '{jobs}'; fi\n")
        fake.chmod(0o755)
        wt = self.started("san", check="asan=ci:AddressSanitizer")
        tested.write_text(self.git(wt, "rev-parse", "HEAD"))
        journal = next((self.record_path(wt, ".campaign")).rglob("san.md"))
        journal.write_text(journal.read_text() + "\nA note.\n")
        self.git(self.records_of(wt, ".campaign"), "commit", "-qam", "journal")
        self.assertNotIn("check asan", self.run_cli(self.home, "brief", "san").out)
        self.commit(wt, {"docs/note.md": "CI skips documentation-only pushes\n"})
        self.assertNotIn("check asan", self.run_cli(self.home, "brief", "san").out)
        (wt / "more.py").write_text("print(2)\n")
        self.git(wt, "add", "more.py")
        self.git(wt, "commit", "-qm", "code")
        self.assertIn("no CI job named", self.run_cli(self.home, "brief", "san").out)

    def test_a_passed_ci_run_is_fetched_once_for_every_command(self) -> None:
        calls = self.root / "gh-calls"
        jobs = '{"jobs": [{"name": "AddressSanitizer + UBSan", "status": "completed", "conclusion": "success"}]}'
        fake = self.root / "bin" / "gh"
        fake.write_text(
            f'#!/bin/sh\necho "$2" >> {calls}\n'
            'if [ "$2" = list ]; then echo \'[{"databaseId": 7}]\'; '
            f"else printf '%s' '{jobs}'; fi\n"
        )
        fake.chmod(0o755)
        self.started("san", check="asan=ci:AddressSanitizer")
        self.assertNotIn("check asan", self.run_cli(self.home, "brief", "san").out)
        self.assertIn("view", calls.read_text().split())
        calls.write_text("")
        self.assertNotIn("check asan", self.run_cli(self.home, "brief", "san").out)
        self.assertNotIn("view", calls.read_text().split(), "a passed run's jobs were fetched again")


class MutantLines(CampaignCase):
    """Correctness C21 in the shape a task no longer gives (its job reads the task's own line):
    a mutant cut from a side branch, off the quest's line when it ran."""

    def met_at_head(self, wt: Path) -> bool:
        """Proves the head's own test at the head; says whether A1 is still met."""
        plain = self.submit(wt, "--quest", "fix", "--for", "A1", "--", "python3 check.py")
        self.ok(self.home, "wait", plain, "--timeout", "90", timeout=120)
        return bool(re.search(r"(?m)^ +A1  met ", self.ok(self.home, "status", "fix").out))

    def test_a_side_branch_s_mutant_holds_across_its_merge(self) -> None:
        """A faithful revert whose parent is off the quest's line, at a head that still has the lines it
        reverts to; the branch merges, which leaves those lines as at its parent, so it still holds."""
        wt = self.started("fix", files="app.py,check.py,lib/**")
        brief = self.records / ".campaign/demo/quests/fix.md"
        brief.write_text(brief.read_text().replace("None in this test.", "- A1 prints two: a regression test"))
        self.git(self.records, "commit", "-qam", "criteria")
        self.git(wt, "checkout", "-q", "-b", "side")
        self.commit(wt, {"app.py": "print(2)\n", "check.py": CHECK})
        cut = self.commit(wt, {"app.py": "print(1)\n"}, "mutant: revert the fix")
        self.git(wt, "reset", "-q", "--hard", "HEAD~1")
        self.git(wt, "checkout", "-q", "quest/demo/fix")
        self.git(self.home, "update-ref", "refs/campaign/demo/fix-a1", cut)
        args = ("--quest", "fix", "--for", "A1", "--fails-without", "--commit", "refs/campaign/demo/fix-a1")
        mutant = self.submit(wt, *args, "--", "python3 check.py")
        self.ok(self.home, "wait", mutant, "--timeout", "90", timeout=120)
        time.sleep(1.1)  # the head a mutant ran at is read by commit time, to the second
        self.git(wt, "merge", "-q", "--no-ff", "-m", "merge side", "side")
        self.assertTrue(self.met_at_head(wt))


class GuardRounds(CampaignCase):
    """Design D5(a) where the count decides: mutants cut from one head with no plain job are one round."""

    def test_mutants_of_one_head_cancelled_before_they_started_are_one_round(self) -> None:
        """Five mutants of one head, each cancelled before it started: one round, below the three that flag."""
        self.started("fix", files="app.py")
        head = self.git(self.home, "rev-parse", "main")
        campaign, submitted = str(self.home / ".campaign/demo"), time.time() - 3 * 3600
        tree = self.git(self.home, "rev-parse", "main^{tree}")
        for n in range(5):  # a mutant commit of HEAD each, cancelled an hour after it was queued
            commit = self.git(self.home, "commit-tree", tree, "-p", head, "-m", f"mutant {n}")
            d = self.root / "jobs" / f"261124-000000-{n:06x}"
            d.mkdir(parents=True)
            spec = {"cmd": "true", "quest": "fix", "campaign": campaign, "submitted": submitted, "level": "light"}
            spec |= {"commit": commit, "repo": str(self.home), "fails_without": 2}
            (d / "spec.json").write_text(json.dumps(spec))
            (d / "state.json").write_text(json.dumps({"state": "cancelled", "ended": submitted + 3600}))
            tags = [{"campaign": campaign, "quest": "fix", "fails_without": True, "for": ["A1"]}]
            (d / "for.json").write_text(json.dumps({"tags": tags}))
        self.assertNotIn("fix queued evidence", self.run_cli(self.home, "status").out)


def journal_state(case: CampaignCase, wt: Path, pid: str, state: str, campaign: str = "demo") -> None:
    """Commits State STATE in quest PID's journal (in CAMPAIGN), unless it already says so."""
    rel = f".campaign/{campaign}/journal/{pid}.md"
    text = re.sub(r"^State:.*$", f"State: {state}", case.record_path(wt, rel).read_text(), count=1, flags=re.M)
    if text != case.record_path(wt, rel).read_text():
        case.commit(wt, {rel: text})


ID = r"\d{6}-\d{6}-[0-9a-f]{6}"
TEST = "python3 app.py | grep -q 2"
BASE = "python3 app.py"  # passes at main's code too: a baseline two quests share


class Askers(CampaignCase):
    """Who holds a job, asked by which quest (correctness r6 C36, C37, N39, N40, N42; design r6 D14):
    the lifecycle table's rows that a job's own quest does not decide, each read as `status` and `land`
    say it and then run as they say."""

    def setUp(self) -> None:
        super().setUp()
        self.env.pop("CAMPAIGN_EVIDENCE_HOLD")
        self.env.pop("CAMPAIGN", None)
        self.env["CAMPAIGN_STRACE"] = ""  # whole-tree identity, as the Hold class

    def jobs(self) -> int:
        return len(list((self.root / "jobs").glob("*/spec.json")))

    def code(self, wt: Path) -> str:
        return self.git(wt, "log", "-1", "--format=%H", "--", ".", ":(exclude).campaign")[:12]

    def refused(self, wt: Path, state: str = "working") -> str:
        return f"the journal State is {state!r}: set State evidence round at {self.code(wt)}"

    def criterion(self, pid: str, campaign: str = "demo") -> None:
        brief = self.records / f".campaign/{campaign}/quests/{pid}.md"
        brief.write_text(brief.read_text().replace("None in this test.", "- A1 prints two: a regression test"))
        self.git(self.records, "commit", "-qam", f"{pid}'s criteria")

    def shown(self, pid: str = "fix") -> str:
        """What `status PID` and `land PID` say."""
        return self.ok(self.home, "status", pid).out + "\n" + self.run_cli(self.home, "land", pid).text

    def stale(self, shown: str) -> str:
        return next((x.strip(" -") for x in shown.splitlines() if "evidence jobs ran other code" in x), "")

    def hinted(self, shown: str, jid: str) -> str:
        """What the stale gap says of JID: its command (with any --commit), "held: <why>", else ""."""
        if m := re.search(rf"`(campaign job rerun [^`]*{jid}[^`]*)`", self.stale(shown)):
            return m[1]
        held = re.search(rf"reruns of [^:]*{jid}[^:]* held: (.*?)(?:; reruns of |$)", self.stale(shown))
        return f"held: {held[1]}" if held else ""

    def follow(self, command: str) -> tuple[str, str]:
        """Runs a hint's `campaign ...` COMMAND from the home: ("held", why), ("reused", the id), or
        ("queued", "<id> at <commit>")."""
        before = self.jobs()
        r = self.run_cli(self.home, *command.split()[1:])
        if m := re.search(r"held: (.*?)\. Evidence runs once per round", r.text):
            self.assertEqual(self.jobs(), before, r.text)
            return "held", m[1]
        if m := re.search(rf"(?m)^({ID}) \(reused\): ", r.out):
            return "reused", m[1]
        m = re.search(rf"(?m)^({ID}): {ID} at (\w+)", r.out)
        self.assertTrue(m and self.jobs() == before + 1, r.text)
        assert m
        return "queued", f"{m[1]} at {m[2]}"

    def met(self, pid: str = "fix") -> bool:
        return bool(re.search(r"(?m)^ +A1  met ", self.ok(self.home, "status", pid).out))

    def shared(self, first: str) -> tuple[Path, Path, str]:
        """Quests fix and other run one baseline at main's code: FIRST submits it, the other is handed it
        and tags it. Fix then commits new code and State ready for review at its head."""
        wt, other = self.started("fix", files="app.py"), self.started("other", files="other.py")
        for pid in ("fix", "other"):
            self.criterion(pid)
        journal_state(self, wt, "fix", "ready for review")
        journal_state(self, other, "other", "ready for review")
        where = {"fix": wt, "other": other}
        second = "other" if first == "fix" else "fix"
        shared = self.submit(where[first], "--quest", first, "--for", "A1", "--", BASE)
        again = self.ok(where[second], "job", "submit", "--quest", second, "--for", "A1", "--", BASE)
        self.assertEqual(again.out.split()[0], shared, f"{second}'s submit is handed {first}'s job")
        self.ok(self.home, "wait", shared, "--timeout", "60")
        head = self.commit(wt, {"app.py": "print(2)\n"})[:12]
        journal_state(self, wt, "fix", f"ready for review at {head}")
        return wt, other, shared

    def test_a_shared_job_s_hold_names_its_spec_quest_in_the_other_s_gaps(self) -> None:
        """C37 (probe_r6 Reverse): other submitted the baseline, fix was handed it. Other at State working:
        fix's gaps name other's round, as `job rerun` (asked as other, the job's own) holds it; with fix
        at working too, fix's gaps give fix's own reason first, and the rerun names fix's round."""
        wt, other, shared = self.shared("other")
        aimed = f"campaign job rerun {shared} --commit quest/demo/fix"  # the rerun fix's gaps name, released
        journal_state(self, other, "other", "working")
        held = f"other's round: {self.refused(other)}"
        self.assertEqual(self.hinted(self.shown(), shared), f"held: {held}")
        self.assertEqual(self.follow(aimed), ("held", held))
        journal_state(self, wt, "fix", "working")
        self.assertEqual(self.hinted(self.shown(), shared), f"held: {self.refused(wt)}")
        self.assertEqual(self.follow(aimed), ("held", self.refused(wt)))
        self.assertEqual(self.follow(f"campaign job rerun {shared}"), ("reused", shared))  # current at other's head

    def test_the_rerun_a_quest_s_gaps_name_for_another_quest_s_job_closes_its_gap(self) -> None:
        """N40 (probe_r6 Reverse): both rounds released, fix's gaps name the shared job's rerun at fix's
        head (--commit its branch); it runs there, and fix's A1 is met."""
        _, other, shared = self.shared("other")
        journal_state(self, other, "other", f"ready for review at {self.code(other)}")
        hint = self.hinted(self.shown(), shared)
        self.assertEqual(hint, f"campaign job rerun {shared} --commit quest/demo/fix")
        kind, said = self.follow(hint)
        self.assertEqual((kind, said.split()[-1]), ("queued", self.git(self.home, "rev-parse", "quest/demo/fix")[:12]))
        self.ok(self.home, "wait", said.split()[0], "--timeout", "90", timeout=120)
        self.assertTrue(self.met())

    def test_the_spec_quest_s_own_rerun_closes_its_gap(self) -> None:
        """The control (probe_r6 Reverse): fix submitted the baseline; its gaps name the plain rerun."""
        _, other, shared = self.shared("fix")
        journal_state(self, other, "other", f"ready for review at {self.code(other)}")
        hint = self.hinted(self.shown(), shared)
        self.assertEqual(hint, f"campaign job rerun {shared}")
        kind, said = self.follow(hint)
        self.assertEqual(kind, "queued")
        self.ok(self.home, "wait", said.split()[0], "--timeout", "90", timeout=120)
        self.assertTrue(self.met())

    def test_another_campaign_s_job_is_held_by_its_named_round_and_reruns_at_the_asker_s_head(self) -> None:
        """C37 and N40 (probe_r6 CrossCampaign): demo's fix runs a baseline; two's qb is handed it and tags
        it, then commits new code. With fix at working, two's gaps for qb name demo/fix's round, as the
        rerun holds it; with fix released they name the rerun at qb's head, which meets qb's A1."""
        self.ok(self.home, "init", "--name", "two")
        demo, two = dict(self.env, CAMPAIGN="demo"), dict(self.env, CAMPAIGN="two")
        self.env = demo
        wt = self.started("fix", files="app.py")
        self.criterion("fix")
        journal_state(self, wt, "fix", "ready for review")
        shared = self.submit(wt, "--quest", "fix", "--for", "A1", "--", BASE)
        self.ok(self.home, "wait", shared, "--timeout", "60")
        self.env = two
        self.ok(self.home, "new", "qb", "--title", "qb", "--risk", "low", "--check", "unit=true", "--files", "app.py")
        self.ok(self.home, "start", "qb")
        qb = self.root / "app-wt" / "two" / "qb"
        self.criterion("qb", "two")
        journal_state(self, qb, "qb", "ready for review", "two")
        again = self.ok(qb, "job", "submit", "--quest", "qb", "--for", "A1", "--", BASE)
        self.assertEqual(again.out.split()[0], shared, "qb's submit is handed fix's job")
        head = self.commit(qb, {"app.py": "print(2)  # qb\n"})[:12]
        journal_state(self, qb, "qb", f"ready for review at {head}", "two")
        self.env = demo
        journal_state(self, wt, "fix", "working")
        self.env = two
        held = f"demo/fix's round: {self.refused(wt)}"
        self.assertEqual(self.hinted(self.shown("qb"), shared), f"held: {held}")
        self.assertEqual(self.follow(f"campaign job rerun {shared} --commit quest/two/qb"), ("held", held))
        self.env = demo
        journal_state(self, wt, "fix", f"ready for review at {self.code(wt)}")
        self.env = two
        hint = self.hinted(self.shown("qb"), shared)
        self.assertEqual(hint, f"campaign job rerun {shared} --commit quest/two/qb")
        kind, said = self.follow(hint)
        self.assertEqual((kind, said.split()[-1]), ("queued", self.git(self.home, "rev-parse", "quest/two/qb")[:12]))
        self.ok(self.home, "wait", said.split()[0], "--timeout", "90", timeout=120)
        self.assertTrue(self.met("qb"))

    def test_a_live_task_s_job_is_named_on_its_task_s_line_only(self) -> None:
        """N40 (probe_r6 LiveTask): a live task's job tagged for the quest, stale at the quest's head, both
        States ready for review at their heads. The quest's stale gap leaves it out (its task is not
        merged); the task's line names its rerun, which runs at the task's head and closes that line."""
        wt = self.started("fix", files="app.py,lib/**")
        self.criterion("fix")
        journal_state(self, wt, "fix", "working")
        self.ok(self.home, "start", "fix", "--task", "t1", "--files", "app.py")
        task = self.wt("fix--t1")
        self.commit(task, {"app.py": "print(2)  # t1\n"})
        journal_state(self, task, "fix--t1", "ready for review")
        tagged = self.submit(task, "--quest", "fix", "--task", "t1", "--for", "A1", "--", TEST)
        self.ok(self.home, "wait", tagged, "--timeout", "90", timeout=120)
        self.commit(task, {"app.py": "print(2)  # t1, round 2\n"})
        journal_state(self, task, "fix--t1", f"ready for review at {self.code(task)}")
        head = self.commit(wt, {"lib/util.py": "X = 2\n"})[:12]
        journal_state(self, wt, "fix", f"ready for review at {head}")
        shown = self.shown()
        self.assertNotIn(tagged, self.stale(shown))
        self.assertIn("task t1 is not merged", shown)
        line = next(x for x in shown.splitlines() if f"{tagged} ran other code than" in x)
        command = re.search(r"`(campaign job rerun [^`]*)`", line)
        assert command, line
        kind, said = self.follow(command[1])
        self.assertEqual(
            (kind, said.split()[-1]), ("queued", self.git(self.home, "rev-parse", "quest/demo/fix--t1")[:12])
        )
        self.ok(self.home, "wait", said.split()[0], "--timeout", "90", timeout=120)
        self.assertNotIn("ran other code", "\n".join(x for x in self.shown().splitlines() if "t1" in x))

    def test_a_stale_job_whose_rerun_an_in_flight_run_answers_is_named(self) -> None:
        """N39 (probe_r6 Reused): fix's tagged job passed; new code at State working (held). A run of its
        command without --for (row 7) is still running at the new head. The stale gap names the rerun,
        as `job rerun` hands that run back (reused), never "held"."""
        gate = self.root / "go"
        cmd = f"while [ ! -e {gate} ]; do sleep 0.1; done; {TEST}"
        wt = self.started("fix", files="app.py,lib/**")
        self.criterion("fix")
        self.commit(wt, {"app.py": "print(2)\n"})
        journal_state(self, wt, "fix", "ready for review")
        gate.write_text("")
        tagged = self.submit(wt, "--quest", "fix", "--for", "A1", "--", cmd)
        self.ok(self.home, "wait", tagged, "--timeout", "90", timeout=120)
        gate.unlink()
        self.commit(wt, {"app.py": "print(2)  # round 2\n"})
        journal_state(self, wt, "fix", "working")
        plain = self.submit(wt, "--quest", "fix", "--", cmd)  # row 7: no --for, no hold
        try:
            hint = self.hinted(self.shown(), tagged)
            self.assertEqual(hint, f"campaign job rerun {tagged}")
            self.assertEqual(self.follow(hint), ("reused", plain))
        finally:
            gate.write_text("")
            self.ok(self.home, "wait", plain, "--timeout", "90", timeout=120)

    def test_a_gate_check_whose_verify_an_in_flight_run_answers_is_named(self) -> None:
        """N39's verify half: fix's gate check is running at the head (verify queued it at State ready
        for review); State working after it. The check gap names `campaign verify fix`, as verify hands
        the running job back, never "verify held"."""
        gate = self.root / "go"
        wt = self.started(
            "fix", files="app.py", check=f"unit=while [ ! -e {gate} ]; do sleep 0.1; done; python3 app.py"
        )
        journal_state(self, wt, "fix", "ready for review")
        unit = re.search(rf"(?m)^unit: ({ID})", self.ok(self.home, "verify", "fix").out)
        assert unit, "verify queued no unit check"
        journal_state(self, wt, "fix", "working")
        try:
            line = next(x for x in self.shown().splitlines() if "check unit is not green" in x)
            self.assertTrue(line.endswith("(`campaign verify fix`)"), line)
            self.assertIn(f"unit: {unit[1]} (reused)", self.ok(self.home, "verify", "fix").out)
        finally:
            gate.write_text("")
            self.ok(self.home, "wait", unit[1], "--timeout", "90", timeout=120)

    def test_a_ci_check_s_gap_names_no_verify(self) -> None:
        """C36 (probe_r6 CiVerify): a CI gate check (`unit=ci:build`) is never queued nor held by verify,
        so its gap names no verify hint at State working, nor at ready for review at the head."""
        gh = self.root / "bin" / "gh"  # CI has no run at any commit
        gh.write_text("#!/bin/sh\necho '[]'\n")
        gh.chmod(0o755)
        wt = self.started("fix", files="app.py", check="unit=ci:build")
        self.commit(wt, {"app.py": "print(2)\n"})
        for state in ("working", f"ready for review at {self.code(wt)}"):
            journal_state(self, wt, "fix", state)
            lines = [x for x in self.shown().splitlines() if "check unit is not green" in x]
            self.assertTrue(lines, state)
            self.assertFalse([x for x in lines if "verify" in x], lines)
            self.assertFalse(re.search(rf"(?m)^unit: {ID}", self.ok(self.home, "verify", "fix").out))

    def test_a_held_rerun_a_read_twin_answers_is_handed_back(self) -> None:
        """N42: with reads traced (a fake strace reporting app.py), a tagged job passed; new code that it
        does not read, at State working. Its rerun is handed back the job itself by its read set (the
        hold's reused step through `read_twin`), and A1 stays met with no stale gap."""
        fake = self.root / "bin" / "fake-strace"
        fake.write_text(
            '#!/bin/sh\nwhile [ "$1" != -- ]; do [ "$1" = -o ] && { shift; out=$1; }; shift; done\nshift\n'
            "\"$@\"\ncode=$?\nprintf '%s\\n' '1 openat(AT_FDCWD, \"app.py\", O_RDONLY) = 3' "
            '"1 +++ exited with $code +++" > "$out"\nexit $code\n'
        )
        fake.chmod(0o755)
        self.env["CAMPAIGN_STRACE"] = str(fake)
        wt = self.started("fix", files="app.py,lib/**")
        self.criterion("fix")
        self.commit(wt, {"app.py": "print(2)\n"})
        journal_state(self, wt, "fix", "ready for review")
        tagged = self.submit(wt, "--quest", "fix", "--for", "A1", "--", TEST)
        self.ok(self.home, "wait", tagged, "--timeout", "90", timeout=120)
        self.commit(wt, {"lib/util.py": "X = 2\n"})
        journal_state(self, wt, "fix", "working")
        self.assertEqual(self.follow(f"campaign job rerun {tagged}"), ("reused", tagged))
        self.assertTrue(self.met())
        self.assertEqual(self.stale(self.shown()), "")

    def test_land_reruns_another_quest_s_job_at_the_landing_quest_s_head(self) -> None:
        """N40's class in land's own reruns: quest o ran b's probe at b's head, and b was handed it. A
        merge from main voids it; `land b --merge-main` reruns it at b's head, as b's gaps aim it (not at
        o's), and b lands on that rerun."""
        wt, other = self.started("b", files="b/**", check="unit=true"), self.started("o", files="o/**")
        self.criterion("b")
        self.commit(wt, {"b/util.py": "X = 2\n"})
        journal_state(self, wt, "b", "ready for review")
        journal_state(self, other, "o", "ready for review")
        probe = "grep -q 2 b/util.py"
        shared = self.submit(other, "--quest", "o", "--commit", "quest/demo/b", "--", probe)
        again = self.ok(wt, "job", "submit", "--quest", "b", "--for", "A1", "--", probe)
        self.assertEqual(again.out.split()[0], shared, "b's submit is handed o's job")
        self.ok(self.home, "wait", shared, "--timeout", "60")
        self.verified("b")
        self.commit(self.home, {"b/main.py": "Y = 1\n"})
        refused = self.fails(self.home, "land", "b", "--merge-main", match="merged main into quest/demo/b at ")
        queued = re.search(rf"queued at landing priority 3: reruns ({ID})", refused.text)
        assert queued is not None, refused.text
        spec = json.loads((self.root / "jobs" / queued[1] / "spec.json").read_text())
        self.assertEqual(spec["commit"], self.git(self.home, "rev-parse", "quest/demo/b"))
        self.ok(self.home, "wait", queued[1], "--timeout", "60")
        self.ok(self.home, "land", "b")

    def test_a_long_lived_reader_sees_another_campaign_s_quest_land(self) -> None:
        """D14 (design R25): demo's fix and perf's q2 share a job, q2's round open. One process asks fix's
        stale gap with a fresh demo Campaign per look, as the worker's to-do does; q2 lands between the
        looks. Its second look names the rerun, as a fresh `campaign status fix` does."""
        wt = self.started("fix", files="app.py")
        self.criterion("fix")
        self.ok(self.home, "init", "--name", "perf")
        args = ("--title", "q2", "--risk", "low", "--files", "other.py", "--check", "unit=true", "--campaign", "perf")
        self.ok(self.home, "new", "q2", *args)
        self.ok(self.home, "start", "q2", "--campaign", "perf")
        q2 = self.root / "app-wt" / "perf" / "q2"
        self.criterion("q2", "perf")
        journal_state(self, wt, "fix", "ready for review")
        journal_state(self, q2, "q2", "ready for review", "perf")
        shared = self.submit(wt, "--quest", "fix", "--for", "A1", "--", BASE)
        again = self.ok(q2, "job", "submit", "--quest", "q2", "--for", "A1", "--", BASE)
        self.assertEqual(again.out.split()[0], shared, "q2's submit is handed fix's job")
        self.ok(self.home, "wait", shared, "--timeout", "60")
        journal_state(self, q2, "q2", "working", "perf")
        head = self.commit(wt, {"app.py": "print(2)\n"})[:12]
        journal_state(self, wt, "fix", f"ready for review at {head}")
        tool = campaign_module()
        rev = self.git(self.home, "rev-parse", "quest/demo/fix")

        def look() -> str:
            c = tool.campaign.Campaign(self.records, "demo")
            gaps = tool.reviews.landing_gap_kinds(c, "fix", rev, final=True, ci=False)
            return next((g.text for g in gaps if g.kind == "stale"), "")

        with mock.patch.dict(os.environ, {**self.env, "CAMPAIGN": "demo"}, clear=True):
            self.assertIn(f"reruns of {shared} held: perf/q2's round: ", look())
            state = self.records / ".campaign/perf/state.json"  # q2 lands, as `land` records it
            data = json.loads(state.read_text())
            main = self.git(self.home, "rev-parse", "main")
            data["quests"]["q2"].update(
                status="landed", landed=[{"final": True, "commit": main, "at": "2026-12-01T00:00:00"}]
            )
            state.write_text(json.dumps(data, indent=2) + "\n")
            self.git(self.records, "commit", "-qam", "perf: q2 landed")
            after = look()
        self.assertIn(f"`campaign job rerun {shared}`", after)
        self.env["CAMPAIGN"] = "demo"
        self.assertEqual(after, self.stale(self.ok(self.home, "status", "fix").out))
