"""A --fails-without job is evidence only when the code under test built and its log shows a test that
ran and failed."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from harness import CampaignCase, campaign_module

RUN_PY = Path(__file__).resolve().parent / "run.py"
FAILING = "python3 app.py | grep -q 2 || { echo 'FAIL: app prints two'; exit 1; }"  # main prints 1
UNITTEST = "printf 'import unittest\\nclass T(unittest.TestCase):\\n def test_a(self): {}\\n' > t_test.py"


class FailsWithout(CampaignCase):
    def quest_with_a_test(self) -> Path:
        """Quest `fix` with criterion A1, its fix committed, and its plain test passing at the head."""
        wt = self.started("fix", files="app.py")
        brief = self.home / ".campaign/demo/quests/fix.md"
        brief.write_text(brief.read_text().replace("None in this test.", "- A1 prints two: a regression test"))
        self.git(self.home, "commit", "-qam", "criteria")
        self.commit(wt, {"app.py": "print(2)\n"})
        self.submit(wt, "--quest", "fix", "--for", "A1", "--", "python3 app.py | grep -q 2")
        self.ok(self.home, "verify", "fix")
        return wt

    def mutants(self, wt: Path, *commands: list[str]) -> list[str]:
        args = ("--quest", "fix", "--for", "A1", "--fails-without", "--commit", "main")
        jids = [self.submit(wt, *args, *cmd) for cmd in commands]
        self.run_cli(self.home, "wait", "--quest", "fix", "--timeout", "60")
        return jids

    def refused(self, wt: Path, jids: list[str], *whys: str) -> None:
        """Each of JIDS failed, and brief, status and land's gate all read A1 as without evidence."""
        brief = self.ok(wt, "brief").out
        self.assertEqual(len(jids), len(whys))
        for jid, why in zip(jids, whys):
            self.assertEqual(self.job(jid)["state"], "failed", jid)
            self.assertIn(why, self.job(jid)["note"], jid)
            self.assertIn(f"{jid} failed: {why}", brief)
        self.assertNotIn("A1  met", self.ok(self.home, "status", "fix").out)
        self.fails(self.home, "land", "fix", match="criteria without evidence")

    def counted(self, jids: list[str], *shown: str) -> None:
        """Each of JIDS passed, its note naming the line (or crash) it shows; A1 reads as met."""
        self.assertEqual(len(jids), len(shown))
        for jid, line in zip(jids, shown):
            job = self.job(jid)
            self.assertEqual(job["state"], "done", job)
            self.assertIn(f"as it must ({line}", job["note"], jid)
        self.assertIn("A1  met", self.ok(self.home, "status", "fix").out)

    def test_a_mutant_that_did_not_build_is_not_evidence(self) -> None:
        wt = self.quest_with_a_test()
        (broken,) = self.mutants(wt, ["--build", "exit 3", "--", "echo 'FAIL: t'; exit 1"])
        self.assertEqual(self.job(broken)["build"]["exit"], 3)
        self.refused(wt, [broken], "the mutant did not build")
        campaign = campaign_module()
        record = {"state": "done", "exit": 1, "build": {"exit": 2}}  # one place reads the build's fact
        self.assertFalse(campaign.fails_without_met({"id": "j", "spec": {"fails_without": 2}, "state": record}))

    def test_a_command_that_did_not_run_is_not_evidence(self) -> None:
        wt = self.quest_with_a_test()
        jids = self.mutants(wt, ["--", "exit 125"], ["--", "no-such-command-here"], ["--", "/etc/hosts"])
        none = "ran no test: its log shows no test that ran and failed"
        self.refused(wt, jids, f"{none} (exit 125)", f"{none} (exit 127)", f"{none} (exit 126)")
        campaign = campaign_module()  # a record with no log, finished as "done" by an older rule
        old = {"id": "j", "spec": {"fails_without": campaign.FAILS_WITHOUT}, "state": {"state": "done", "exit": 1}}
        self.assertFalse(campaign.fails_without_met(old))
        self.assertIn("j done: ran no test", campaign.fails_without_why(old))

    def test_a_job_whose_log_shows_no_failed_test_ran_no_test(self) -> None:
        """A5: the job counts only when its log shows a test that ran and failed; a usage error, a step
        that failed before the test, a harness's own wording and a build's failure all ran no test."""
        wt = self.quest_with_a_test()
        none = "ran no test: its log shows no test that ran and failed"
        cases = [  # each command and its exit
            (f"env -u CAMPAIGN_RUN_PY python3 {RUN_PY} no_such_test_id", 2),  # run.py's usage error, not its guard
            (f"git show 0123456ripts/app.py && ({FAILING})", 128),  # a mangled step before the test
            ("echo 'a check of its own went wrong'; exit 1", 1),  # a harness with no word for a failed test
            ("echo 't.cc:3:5: error: use of undeclared identifier FAIL'; exit 1", 1),  # a compiler's diagnostic
            ("printf '    3 |   FAIL(x);\\n'; exit 1", 1),  # a compiler's source line
            ("echo '** BUILD FAILED **'; exit 65", 65),  # Xcode's failed build
            ("echo '0 of 3 runs failed, 0 failures'; exit 1", 1),  # counts of none
            ("echo 'FAILED: CMakeFiles/app.dir/app.cc.o'; exit 1", 1),  # ninja: a build in the command
            ("kill -KILL $$", 137),  # killed from outside before any test failed
        ]
        jids = self.mutants(wt, *(["--", cmd] for cmd, _ in cases))
        self.refused(wt, jids, *(f"{none} (exit {code})" for _, code in cases))
        old = jids[0]  # finished "done" by the rule before this one: status re-reads its log
        path = self.root / "jobs" / old / "state.json"
        path.write_text(json.dumps({**self.job(old), "state": "done", "note": "the test failed without the fix"}))
        self.assertIn(f"{old} done: {none} (exit 2)", self.ok(wt, "brief").out)
        self.assertNotIn("A1  met", self.ok(self.home, "status", "fix").out)

    def test_a_job_whose_log_shows_a_failed_test_is_evidence(self) -> None:
        """A5: run.py's FAIL line, unittest's FAIL and ERROR in a test, ctest's failed test, a crash."""
        wt = self.quest_with_a_test()
        cases = [  # each command and the line its note names
            (FAILING, "FAIL: app prints two"),
            (f"{UNITTEST.format('self.fail()')} && python3 -m unittest t_test", "FAIL: test_a (t_test.T"),
            (f"{UNITTEST.format('raise KeyError')} && python3 -m unittest t_test", "ERROR: test_a (t_test.T"),
            ("echo 'FAIL: a test'; kill -KILL $$", "FAIL: a test"),  # it failed before the kill
            ("kill -SEGV $$", "the test crashed: SIGSEGV"),
        ]
        if shutil.which("ctest"):  # the real one, a test that ran and failed
            failed = "mkdir -p f && cd f && echo 'add_test(t /usr/bin/false)' > CTestTestfile.cmake && ctest"
            cases.append((failed, "1/1 Test #1: t "))
        self.counted(self.mutants(wt, *(["--", cmd] for cmd, _ in cases)), *(line for _, line in cases))
        self.ok(self.home, "land", "fix")

    def test_every_runner_and_harness_wording_of_a_failed_test_is_evidence(self) -> None:
        """A5: the failed-test lines tests and harnesses print, each alone in its log after a build's noise."""
        wt = self.quest_with_a_test()
        lines = [  # each line as printed (printf escapes) and the start of what the note shows
            ("[  FAILED  ] Suite.test (0 ms)", "[ FAILED ] Suite.test"),  # gtest
            ("test cases: 2 | 1 passed | 1 failed", "test cases: 2 | 1 passed | 1 failed"),  # Catch2
            ("  FAIL ../tests/t.cc:12: CHECK(a == b)", "FAIL ../tests/t.cc:12"),  # a CHECK harness
            ("r1   FAIL ../tests/t.cc:12: CHECK(a == b)", "r1 FAIL ../tests/t.cc"),  # ... its line tagged
            ("../test/t.cc:12: CHECK(a == b)", "../test/t.cc:12: CHECK(a == b)"),  # ... its line bare
            ("limits: FAILED", "limits: FAILED"),
            ("3 of 9 checks FAILED", "3 of 9 checks FAILED"),
            ("FAILED:\\n  the node did not stop within 20 s", "FAILED:"),
            ("failed: the descriptor wakes within 2000 ms", "failed: the descriptor"),  # a test main's own
            ("run 1 rc=134 Assertion failed: (gap >= 90), function rate, file t.cc, line 5.", "Assertion failed: ("),
            ("t: t.cc:5: int main(): Assertion \\140x\\047 failed.", "t: t.cc:5: int main(): Assertion"),
            ("AssertionError: 2 != 1", "AssertionError: 2 != 1"),  # Python's
            ("2 checks, 2 failures", "2 failures"),
            ("rate: 3 of 3 runs failed", "rate: 3 of 3 runs failed"),
            ("t10: failed 2 of 2", "t10: failed 2 of 2"),
            ("==12==ERROR: AddressSanitizer: heap-use-after-free", "==12==ERROR: AddressSanitizer"),
            ("SUMMARY: UndefinedBehaviorSanitizer: undefined-behavior t.cc:3:5", "SUMMARY: UndefinedBehavior"),
            ("t.cc:3:5: runtime error: signed integer overflow", "t.cc:3:5: runtime error"),
            ("./r.sh: line 7: 95504 Abort trap: 6   ./t", "./r.sh: line 7: 95504 Abort trap"),  # a shell's
        ]
        noise = "[2/2] Linking CXX executable t\\n-- Performing Test HAVE_X - Failed\\n"
        jids = self.mutants(wt, *(["--", f"printf '{noise}{line}\\n'; exit 1"] for line, _ in lines))
        self.counted(jids, *(shown for _, shown in lines))

    def test_a_test_that_timed_out_or_was_interrupted_is_not_evidence(self) -> None:
        wt = self.quest_with_a_test()
        timeout = "1/1 Test #1: t ......***Timeout   1.09 sec"  # ctest: past the test's TIMEOUT
        # SIGINT at its default action, then sent to itself: a shell may ignore it (Linux bash -c does)
        sigint = "python3 -c 'import os, signal; signal.signal(2, signal.SIG_DFL); os.kill(os.getpid(), 2)'"
        summary = "The following tests FAILED:\\n\\t  1 - t (Timeout)\\n"  # its header names no failure
        commands = [["--", f"echo '{timeout}'; exit 8"], ["--", sigint], ["--", f"printf '{summary}'; exit 8"]]
        whys = ["it timed out: its log says '1/1 Test #1: t .", "ran no test: its log shows no test that ran"]
        whys.append("it timed out: its log says '1 - t (Timeout)'")
        if shutil.which("ctest"):  # the real one, a test past its TIMEOUT
            slow = "add_test(t /bin/sleep 30)\\nset_tests_properties(t PROPERTIES TIMEOUT 1)\\n"
            commands.append(["--", f"mkdir -p s && cd s && printf '{slow}' > CTestTestfile.cmake && ctest"])
            whys.append("it timed out: its log says '1/1 Test #1: t .")
        self.refused(wt, self.mutants(wt, *commands), *whys)

    def test_a_test_whose_checks_failed_before_it_timed_out_is_evidence(self) -> None:
        wt = self.quest_with_a_test()
        log = "  FAIL: node3 restarts from its state\\n1/1 Test #1: t ......***Timeout 180.37 sec\\n"
        self.counted(self.mutants(wt, ["--", f"printf '{log}'; exit 8"]), "FAIL: node3 restarts from its state")

    def test_a_unittest_fixture_error_is_not_evidence(self) -> None:
        wt = self.quest_with_a_test()  # setUpClass or setUpModule raises: "Ran 0 tests", errors=1, exit 1
        head = "import unittest\\n"
        test = "class T(unittest.TestCase):\\n def test_a(self): pass\\n"
        cls = "class T(unittest.TestCase):\\n @classmethod\\n def setUpClass(cls): raise RuntimeError\\n"
        cls += " def test_a(self): pass\\n"
        module = "def setUpModule(): raise RuntimeError\\n"
        jids = self.mutants(
            wt,
            ["--", f"printf '{head}{cls}' > c_test.py && python3 -m unittest c_test"],
            ["--", f"printf '{head}{module}{test}' > m_test.py && python3 -m unittest m_test"],
            ["--", "printf 'FAIL: c_test.T.test_a\\nRan 0 tests in 0.001s\\n'; exit 1"],  # run.py's FAIL for one
        )
        why = "ran no test: its log says 'Ran 0 tests in' (exit 1)"
        self.refused(wt, jids, why, why, why)

    def test_a_ctest_run_that_ran_no_test_is_not_evidence(self) -> None:
        wt = self.quest_with_a_test()
        not_run = "1/1 Test #1: t ......***Not Run   0.00 sec"  # ctest: the test's executable was never built
        unittest_ok = UNITTEST.format("pass")
        cases = [  # each command, and the exact line its note names
            ("echo 'No tests were found!!!'; exit 8", "'No tests were found' (exit 8)"),  # --no-tests=error's
            (f"echo '{not_run}'; exit 8", "***Not Run' (exit 8)"),
            (f"{unittest_ok} && python3 -m unittest -k nothing t_test; exit 5", "'Ran 0 tests in' (exit 5)"),
            ("echo 'import nosuch' > bad_test.py && python3 -m unittest bad_test", "test module:' (exit 1)"),
        ]
        if shutil.which("ctest"):  # the real one: its line, whatever its version exits, then forced nonzero
            cases.append(("mkdir -p e && cd e && ctest -R '^nothing$'; exit 8", "'No tests were found' (exit 8)"))
            missing = "mkdir -p m && cd m && echo 'add_test(t /nonexistent/t_bin)' > CTestTestfile.cmake"
            cases.append((f"{missing} && ctest -R '^t$'; exit 8", "***Not Run' (exit 8)"))
        own = [["--", "mkdir -p o && cd o && ctest -R '^nothing$' --no-tests=error"]] if shutil.which("ctest") else []
        jids = self.mutants(wt, *(["--", cmd] for cmd, _ in cases), *own)  # OWN: a ctest's own exit, 0 on some
        self.refused(wt, jids, *["ran no test: its log says '"] * len(cases), *[""] * len(own))
        for jid, (_, line) in zip(jids, cases):
            self.assertIn(line, self.job(jid)["note"], jid)
        for jid in jids[len(cases) :]:  # not evidence by either rule: it passed, or it ran no test
            note = self.job(jid)["note"]
            self.assertTrue(note.startswith(("the test passed without the fix", "ran no test: its log says 'No")), note)
        (real,) = self.mutants(wt, ["--", FAILING])
        self.counted([real], "FAIL: app prints two")
        self.ok(self.home, "land", "fix")
