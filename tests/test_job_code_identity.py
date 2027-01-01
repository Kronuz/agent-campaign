"""What code a job ran decides reuse and kills: a rerun never reuses across a change to a file the job
reads, every id a rerun is given gets its line, and a fails-without kill is a test that ran and failed."""

from __future__ import annotations

import json
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any

import harness  # first: it puts the tools' directory on sys.path
import test_superseded_cancel as sc
from harness import CampaignCase, campaign_module, scratch
from test_job_rerun import stub_ninja

RERUN = re.compile(r"^(\S+)( \(reused\))?: (\S+) at ")  # "NEW (reused): OLD at <commit>"


class Kills(unittest.TestCase):
    """A4: a fails-without counts only a built command whose test failed."""

    def miss(self, st: dict[str, object], text: str) -> str:
        with tempfile.TemporaryDirectory(dir=scratch()) as tmp:
            (log := Path(tmp) / "log").write_text(text)
            return str(campaign_module().fails_without_miss(st, log))

    def test_a4_a_failed_build_is_its_own_miss(self) -> None:
        why = self.miss({"exit": 1, "build": {"exit": 2}}, "FAIL: t\n")
        self.assertIn("build failed: not a kill", why)

    def test_a4_exits_125_to_127_are_misses_whatever_the_log(self) -> None:
        for code in (125, 126, 127):  # Detent msg-730: mutant.sh prints a FAIL line, then exits 126
            why = self.miss({"exit": code, "build": {"exit": 0}}, "FAIL: t outside EXPECT\nno verdict\n")
            self.assertIn("a miss, never a kill", why, code)
        self.assertEqual(self.miss({"exit": 1, "build": {"exit": 0}}, "FAIL: t\n"), "")  # a test that failed


class Reruns(CampaignCase):
    def rerun(self, *jids: str) -> tuple[str, dict[str, str]]:
        """`job rerun JIDS`: its output and each old id's line."""
        out = self.ok(self.home, "job", "rerun", *jids).out
        lines = {}
        for line in out.splitlines():
            m = RERUN.match(line)
            if m:
                lines[m.group(3)] = line
        return out, lines

    def new_id(self, line: str) -> str:
        """The job a rerun line answers with."""
        m = RERUN.match(line)
        assert m is not None, line
        return m.group(1)

    def job_spec(self, jid: str) -> dict[str, object]:
        return dict(json.loads((self.root / "jobs" / jid / "spec.json").read_text()))


class RerunCode(Reruns):
    def test_a1_a_rerun_runs_after_a_change_to_a_file_its_inputs_match(self) -> None:
        """msg-693: a page the job reads changed, and its rerun said (reused)."""
        self.env["CAMPAIGN_STRACE"] = ""  # whole-tree identity on every platform: no read sets
        self.commit(self.home, {"run_e2e.sh": "cat site/docs/quickstart.md\n", "site/docs/quickstart.md": "1\n"})
        jid = self.submit(self.home, "--inputs", "site/**", "--", "bash run_e2e.sh")
        self.ok(self.home, "wait", jid)
        self.commit(self.home, {"README.md": "prose\n"})
        self.assertIn("(reused)", self.rerun(jid)[1][jid])  # prose it does not read keeps its run
        self.commit(self.home, {"site/docs/quickstart.md": "2\n"})
        line = self.rerun(jid)[1][jid]
        self.assertNotIn("(reused)", line)
        self.assertNotEqual(self.new_id(line), jid)

    def test_a7_a_rerun_of_many_ids_gives_each_its_line(self) -> None:
        """Detent msg-748: 21 ids printed two old ids and queued none."""
        self.env["CAMPAIGN_STRACE"] = ""
        a, b, c = (self.submit(self.home, "--", cmd) for cmd in ("true a", "false b", "true c"))
        self.run_cli(self.home, "wait", a, b, c, "--timeout", "60")
        self.commit(self.home, {"README.md": "prose\n"})
        out, lines = self.rerun(a, b, c)
        self.assertEqual(set(lines), {a, b, c}, out)
        for kept in (a, c):
            self.assertIn("(reused)", lines[kept])
            self.assertIn(": kept, done at ", lines[kept], "the old one, with why it is kept")
        self.assertNotIn("(reused)", lines[b])
        self.assertIn("1 queued, 2 reused", out, "what it queued is said")

    def test_a6_a_docs_only_rerun_keeps_its_slot_build(self) -> None:
        """Slot-truth R4-1: a README-only move is the build's code by `at_code`, so the build is kept."""
        stub_ninja(self.root / "bin")
        build = "mkdir -p build && echo x > build/out && ninja -C build"
        built = self.submit(self.home, "--slot", "s", "--", build)
        test = self.submit(self.home, "--slot", "s", "--after", built, "--", "cat build/out && false")
        self.run_cli(self.home, "wait", built, test, "--timeout", "60")
        self.assertEqual([self.job(x)["state"] for x in (built, test)], ["done", "failed"])
        self.commit(self.home, {"README.md": "prose\n"})
        out, lines = self.rerun(test)
        self.assertNotIn(f"rerunning {built} too", out)
        self.assertEqual(self.job_spec(self.new_id(lines[test]))["after"], [built], out)


class PushedHead(sc.Superseded):
    """A3: a line's head, for other agents' jobs, is what it pushed and what its code tree is."""

    def test_a3_a_local_unpushed_commit_cancels_nothing_until_pushed(self) -> None:
        """msg-690: a contributor's local commit cancelled another agent's queued probe."""
        origin = self.root / "origin.git"
        self.git(self.root, "init", "-q", "--bare", str(origin))
        self.git(self.home, "remote", "add", "origin", str(origin))
        self.git(self.fix, "push", "-q", "origin", "quest/demo/fix")
        probe = self.queued("--", "python3 app.py")
        c2 = self.commit(self.fix, {"app.py": "print(3)\n"}, "local")
        self.worker_ticked()
        self.assert_queued(probe)
        self.git(self.fix, "push", "-q", "origin", "quest/demo/fix")
        self.assert_cancelled(probe, f"fix's head moved to {c2[:12]}")

    def test_a3_a_journal_only_move_cancels_nothing(self) -> None:
        """msg-676: a commit of only the journal moved the head; the probe's code tree is the head's."""
        if harness.APART:
            self.skipTest(harness.ONLY)
        probe = self.queued("--", "python3 app.py")
        self.commit(self.fix, {".campaign/demo/journal/fix.md": "State: working\n"})
        self.worker_ticked()
        self.assert_queued(probe)


for _name in dir(sc.Superseded):  # run only PushedHead's own tests here
    if _name.startswith("test_") and _name not in vars(PushedHead):
        setattr(PushedHead, _name, None)


class BuildReads(Reruns):
    """Review F1: a docs-only move keeps a slot build only when the build itself reads no changed doc;
    a test job whose own reads are unchanged still reruns the build that reads the doc."""

    def rebuilt(self, build: tuple[str, ...]) -> None:
        stub_ninja(self.root / "bin")
        self.commit(self.home, {"docs/page.md": "one\n", "mk.sh": "mkdir -p build && cp docs/page.md build/out\n"})
        built = self.submit(self.home, "--slot", "s", *build)
        test = self.submit(self.home, "--slot", "s", "--after", built, "--", "cat build/out && false")
        self.run_cli(self.home, "wait", built, test, "--timeout", "60")
        self.commit(self.home, {"docs/page.md": "two\n"})  # the file the build copies, not one the test names
        out, lines = self.rerun(test)
        self.assertIn(f"rerunning {built} too", out, out)
        self.assertNotIn("(reused)", lines[built], "the build is queued afresh")
        after = self.job_spec(self.new_id(lines[test]))["after"]
        self.assertEqual(after, [self.new_id(lines[built])], "the test's new run is after the new build")

    def test_f1_a_build_that_reads_a_changed_doc_is_rebuilt(self) -> None:
        self.rebuilt(("--", "mkdir -p build && cp docs/page.md build/out && ninja -C build"))

    def test_f1_a_build_whose_inputs_match_a_changed_doc_is_rebuilt(self) -> None:
        """The build's command does not name the doc: its --inputs declare it (`job_reads`)."""
        self.rebuilt(("--inputs", "docs/*", "--", "sh mk.sh && ninja -C build"))


class MergedReads(Reruns):
    """Review F5: a merge from main carries a quest job's evidence only when it changes no file the
    job reads (`job_reads`), whether or not the job declares --inputs."""

    def setUp(self) -> None:
        super().setUp()
        self.env["CAMPAIGN_STRACE"] = ""  # whole-tree identity on every platform: no read sets
        self.env["COLUMNS"] = "400"
        self.commit(self.home, {"tests/check.sh": "exit 0\n", "CMakeLists.txt": "# 1\n", "other/o.txt": "0\n"})
        self.b = self.started("b", files="lib/**")
        brief = self.records / ".campaign/demo/quests/b.md"
        brief.write_text(brief.read_text().replace("None in this test.", "- A1 the script passes: a probe"))
        self.git(self.records, "commit", "-qam", "b criteria")
        self.commit(self.b, {"lib/util.py": "X = 2\n"})
        self.probe = self.submit(self.b, "--quest", "b", "--for", "A1", "--", "sh tests/check.sh")
        self.ok(self.home, "wait", self.probe, "--timeout", "60")

    def main_moves(self, files: dict[str, str]) -> None:
        """Main changes FILES, outside the quest's file set, and the quest merges main."""
        self.commit(self.home, files)
        self.git(self.b, "merge", "-q", "--no-edit", "main")

    def assert_voided(self) -> None:
        """The old pass counts nowhere at the merged head: not in `status`, `brief` or a rerun."""
        out = self.ok(self.home, "status", "b").out
        self.assertNotIn("A1  met", out)
        self.assertIn(f"{self.probe} ran other code", out)
        self.assertIn(f"{self.probe} ran other code", self.ok(self.b, "brief").out)
        line = self.rerun(self.probe)[1][self.probe]
        self.assertNotIn("(reused)", line)
        self.assertNotEqual(self.new_id(line), self.probe)

    def test_f5_a_merge_that_changes_nothing_the_job_reads_carries_its_pass(self) -> None:
        self.main_moves({"other/o.txt": "1\n"})
        self.assertIn("A1  met", self.ok(self.home, "status", "b").out)
        line = self.rerun(self.probe)[1][self.probe]
        self.assertIn("(reused)", line)
        self.assertEqual(self.new_id(line), self.probe)

    def test_f5_a_merge_that_changes_the_script_the_command_names_reruns(self) -> None:
        self.main_moves({"tests/check.sh": "exit 1\n"})
        self.assert_voided()

    def test_f5_a_merge_that_changes_a_build_file_reruns(self) -> None:
        self.main_moves({"CMakeLists.txt": "# 2\n"})
        self.assert_voided()


class CoveredCheck(CampaignCase):
    """Review F5, for a gate check CI covers (`ci=github`): its pass crosses a merge from main that
    changes nothing it reads, and `verify` runs it again at one that changes the file its command names."""

    def test_f5_a_check_reruns_at_a_merge_that_changes_the_file_it_names(self) -> None:
        state = self.state()
        state["ci"] = "github"
        (self.records / ".campaign/demo/state.json").write_text(json.dumps(state))
        self.git(self.records, "commit", "-q", "-am", "require CI")
        gh = self.root / "bin" / "gh"
        gh.write_text('#!/bin/sh\necho \'[{"name": "build", "status": "completed", "conclusion": "success"}]\'\n')
        gh.chmod(0o755)
        self.commit(self.home, {"other/o.txt": "0\n"})
        b = self.started("b", files="lib/**")  # its check: `python3 app.py`
        self.commit(b, {"lib/util.py": "X = 2\n"})
        self.verified("b")
        self.commit(self.home, {"other/o.txt": "1\n"})
        self.git(b, "merge", "-q", "--no-edit", "main")
        out = self.ok(self.home, "verify", "b").out
        self.assertIn("(reused: passed at ", out)
        self.assertIn("only 1 merge from main since, none touching its files", out)
        self.commit(self.home, {"app.py": "print(3)\n"})  # outside b's files; its check runs it
        self.git(b, "merge", "-q", "--no-edit", "main")
        self.assertIn("check unit is not green", self.ok(self.home, "brief", "b").out)
        self.assertNotIn("(reused", self.ok(self.home, "verify", "b").out)


IN_A_TOKEN = "echo x,docs/page.md | cut -d, -f2 | xargs cat | grep -q ok"  # reads docs/page.md


class NamedReads(Reruns):
    """Review F6: a job reads every path its command names (`names_path`): one its text holds inside
    a token, and a Python file it runs by its module id, as well as what lies under and beside the
    paths it names (`job_reads`)."""

    def setUp(self) -> None:
        super().setUp()
        self.env["CAMPAIGN_STRACE"] = ""  # whole-tree identity on every platform: no read sets
        files = {"docs/page.md": "ok\n", "tools/check.py": "raise SystemExit(0)\n", "lib/other.txt": "1\n"}
        self.commit(self.home, files)
        self.b = self.started("b", files="lib/**")
        self.commit(self.b, {"lib/util.py": "X = 2\n"})

    def passed(self, *args: str) -> str:
        probe = self.submit(self.b, "--quest", "b", *args)
        self.ok(self.home, "wait", probe, "--timeout", "60")
        self.assertEqual(self.job(probe)["state"], "done")
        return probe

    def main_moves(self, files: dict[str, str]) -> None:
        self.commit(self.home, files)
        self.git(self.b, "merge", "-q", "--no-edit", "main")

    def assert_reruns(self, probe: str) -> None:
        line = self.rerun(probe)[1][probe]
        self.assertNotIn("(reused)", line)
        self.assertNotEqual(self.new_id(line), probe)

    def test_f6_a_merge_that_changes_a_doc_named_inside_a_token_reruns(self) -> None:
        probe = self.passed("--", IN_A_TOKEN)
        self.main_moves({"docs/page.md": "bad\n"})
        self.assert_reruns(probe)

    def test_f6_a_quest_commit_that_changes_a_doc_named_inside_a_token_reruns(self) -> None:
        probe = self.passed("--", IN_A_TOKEN)
        self.commit(self.b, {"docs/page.md": "bad\n"})
        self.assert_reruns(probe)

    def test_f6_with_inputs_a_change_to_a_doc_named_inside_a_token_reruns(self) -> None:
        """The identity of a job with --inputs is `input_files`' digest: the doc is in it."""
        probe = self.passed("--inputs", "lib/other.txt", "--", IN_A_TOKEN)
        self.commit(self.b, {"docs/page.md": "bad\n"})
        self.assert_reruns(probe)

    def test_f6_a_merge_that_changes_the_module_the_command_runs_reruns(self) -> None:
        probe = self.passed("--", "python3 -m tools.check")
        self.main_moves({"tools/check.py": "raise SystemExit(1)\n"})
        self.assert_reruns(probe)

    def test_f6_a_merge_that_changes_a_module_the_command_does_not_run_carries_its_pass(self) -> None:
        probe = self.passed("--", "python3 -m tools.check")
        self.main_moves({"other/tool.py": "X = 1\n"})
        self.assertIn("(reused)", self.rerun(probe)[1][probe])


class Names(unittest.TestCase):
    """Review F6: the one name test, and what a job reads beyond the paths its command names."""

    def test_f6_a_command_names_a_path_by_its_text_or_its_module_id(self) -> None:
        names_path = campaign_module().names_path
        self.assertTrue(names_path("cat x,docs/page.md", "", "docs/page.md"), "inside a token")
        self.assertTrue(names_path("cat page.md", "docs", "docs/page.md"), "relative to its directory")
        self.assertTrue(names_path("python3 -m tools.check", "", "tools/check.py"), "its module id")
        self.assertTrue(names_path("python3 run.py test_x.Case.test_y", "", "tests/test_x.py"), "a tail of it")
        self.assertFalse(names_path("python3 -m tools.check", "", "tools/other.py"))
        self.assertFalse(names_path("python3 -m tools.check", "", "tools/check.md"))
        self.assertFalse(names_path("sh tests/check.sh", "", "tests/other.sh"), "a sibling is read, not named")

    def test_f6_a_job_reads_what_it_names_and_what_its_command_makes_code(self) -> None:
        tool = campaign_module()

        def job_reads(spec: dict[str, Any]) -> Any:
            return tool.job_reads(tool.read_scope(spec))

        reads = job_reads({"cmd": "sh tests/check.sh --files a.md,docs/b.md && python3 -m tools.check"})
        for path in ("tests/check.sh", "tests/other.sh", "docs/b.md", "tools/check.py", "sub/CMakeLists.txt"):
            self.assertTrue(reads(path), path)
        for path in ("docs/c.md", "tools/other.py", "lib/util.py"):
            self.assertFalse(reads(path), path)
        self.assertTrue(job_reads({"cmd": "true", "inputs": ["lib/**"]})("lib/util.py"))


class KillHolds(sc.Superseded):
    """Review F6, `mutant_moved`'s side of the name test: a fails-without result holds across a change
    to a sibling of the script its command names, and goes with a change to the script."""

    def test_f6_a_kill_moves_with_the_script_its_command_names_not_its_siblings(self) -> None:
        self.commit(self.fix, {"tests/check.sh": "python3 app.py | grep -q 2\n", "tests/other.sh": "true\n"})
        self.git(self.fix, "checkout", "-q", "--detach")
        mutant = self.commit(self.fix, {"app.py": "print(1)\n"}, "revert the fix")
        self.git(self.fix, "checkout", "-q", "quest/demo/fix")
        kill = self.queued("--commit", mutant, "--for", "A1", "--fails-without", "--", "sh tests/check.sh")
        self.commit(self.fix, {"tests/other.sh": "false\n"}, "a sibling of the script")
        self.worker_ticked()
        self.assert_queued(kill)
        c3 = self.commit(self.fix, {"tests/check.sh": "python3 app.py | grep -q 3\n"}, "the test it ran")
        self.assert_cancelled(
            kill, f"the code its mutation reverts, or its test, changed by {c3[:12]} (tests/check.sh)"
        )


for _name in dir(sc.Superseded):  # run only KillHolds' own test here
    if _name.startswith("test_") and _name not in vars(KillHolds):
        setattr(KillHolds, _name, None)


if __name__ == "__main__":
    unittest.main()
