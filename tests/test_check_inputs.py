"""A check's inputs are the files its command reads (`job_reads`): a failed run is superseded by a pass
after a fix to one; a doc beside its script is none unless named or tested; declared --inputs replace
the script's siblings, so they narrow what it reads as well as widen it."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

from harness import CampaignCase, campaign_module

E2E = "import sys\nfrom pathlib import Path\nroot = Path(sys.argv[1] if len(sys.argv) > 1 else 'site/docs')\n"
E2E += "sys.exit('bug' in (root / 'quickstart.md').read_text())\n"
RERUN = re.compile(r"^(\S+)( \(reused\))?: (\S+) at ", re.M)  # "NEW (reused): OLD at <commit>"


class Reads(CampaignCase):
    def setUp(self) -> None:
        super().setUp()
        self.env["CAMPAIGN_STRACE"] = ""  # whole-tree identity on every platform: no read sets
        self.env["COLUMNS"] = "400"

    def criterion(self, pid: str, text: str) -> None:
        brief = self.home / ".campaign/demo/quests" / f"{pid}.md"
        brief.write_text(brief.read_text().replace("None in this test.", text))
        self.git(self.home, "commit", "-qam", f"{pid} criteria")

    def reused(self, jid: str) -> bool:
        """Whether `job rerun JID` answers with JID itself."""
        out = self.ok(self.home, "job", "rerun", jid).out
        found = {m.group(3): (m.group(1), bool(m.group(2))) for m in RERUN.finditer(out)}
        new, said = found[jid]
        self.assertEqual(said, new == jid, out)
        return new == jid

    def met(self, pid: str) -> bool:
        return "A1  met" in self.ok(self.home, "status", pid).out


class FixedInput(Reads):
    """A1, Detent msg-675: the e2e check failed on a bug in a page it reads, and the fix changed only
    that page. When the check says it reads the page, its pass after the fix supersedes the failure."""

    def fixed(self, cmd: str, *declared: str) -> str:
        """The e2e check (CMD, its --inputs DECLARED) fails at the bug and passes at the fix; the
        quest's status after both."""
        self.commit(self.home, {"tests/docs/run_e2e.py": E2E, "site/docs/quickstart.md": "bug\n"})
        wt = self.started("fix", files="site/**", check="unit=true")
        self.ok(self.home, "set", "fix", "--check", f"e2e={cmd}", *declared)
        self.criterion("fix", "- A1 the quickstart works: the `e2e` check")
        self.commit(wt, {"site/docs/other.md": "more\n"})
        self.ok(self.home, "verify", "fix")
        self.run_cli(self.home, "wait", "--quest", "fix", "--timeout", "90", timeout=120)
        failed = [j for j in self.store() if self.job(j)["state"] == "failed"]
        self.assertEqual(len(failed), 1, "the e2e check fails at the bug")
        self.commit(wt, {"site/docs/quickstart.md": "fixed\n"})  # the fix: the page alone
        self.ok(self.home, "verify", "fix")
        self.run_cli(self.home, "wait", "--quest", "fix", "--timeout", "90", timeout=120)
        out = self.ok(self.home, "status", "fix").out
        self.assertNotIn(f"{failed[0]} failed (exit 1) at the code of", out)
        self.assertNotIn("criteria without evidence", self.ok(wt, "brief").out)
        return out

    def store(self) -> list[str]:
        return sorted(d.name for d in (self.root / "jobs").iterdir() if (d / "spec.json").exists())

    def test_a1_a_failed_check_is_superseded_after_a_fix_to_a_file_its_inputs_match(self) -> None:
        self.assertIn("A1  met", self.fixed("python3 tests/docs/run_e2e.py", "--inputs", "e2e=site/**"))

    def test_a1_a_failed_check_is_superseded_after_a_fix_to_a_tested_doc(self) -> None:
        self.ok(self.home, "config", "tested_docs=site/docs/**")
        self.assertIn("A1  met", self.fixed("python3 tests/docs/run_e2e.py"))

    def test_a1_a_failed_check_is_superseded_after_a_fix_under_a_folder_its_command_names(self) -> None:
        self.assertIn("A1  met", self.fixed("python3 tests/docs/run_e2e.py site/docs"))


class WriteUp(Reads):
    """A3, Detent msg-755: a write-up beside the script its jobs ran, citing them, is no input of
    theirs unless their command names it or a tested_docs glob matches it."""

    def ran(self, cmd: str) -> tuple[str, Path]:
        """A passed job of quest b running CMD, tagged for A1; and b's worktree."""
        self.commit(self.home, {"docs/perf/repeat.py": "import sys\nsys.exit(0)\n"})
        wt = self.started("b", files="docs/perf/**")
        self.criterion("b", "- A1 the repeat holds: a measurement")
        self.commit(wt, {"docs/perf/probe.txt": "1\n"})
        jid = self.submit(wt, "--quest", "b", "--for", "A1", "--", cmd)
        self.ok(self.home, "wait", jid, "--timeout", "60")
        self.assertEqual(self.job(jid)["state"], "done")
        return jid, wt

    def test_a3_a_write_up_beside_the_script_keeps_the_jobs_it_cites(self) -> None:
        jid, wt = self.ran("python3 docs/perf/repeat.py")
        self.commit(wt, {"docs/perf/repeat.md": f"# Repeat\n\nMeasured by {jid}.\n"})
        out = self.ok(self.home, "status", "b").out
        self.assertIn("A1  met", out)
        self.assertIn("ignores docs-only docs/perf/repeat.md", out)
        self.assertTrue(self.reused(jid))

    def test_a3_a_code_sibling_of_the_script_is_still_its_input(self) -> None:
        jid, wt = self.ran("python3 docs/perf/repeat.py")
        self.commit(wt, {"docs/perf/helper.py": "X = 1\n"})
        self.assertFalse(self.met("b"))
        self.assertFalse(self.reused(jid))

    def test_a3_a_write_up_the_command_names_is_its_input(self) -> None:
        jid, wt = self.ran("python3 docs/perf/repeat.py docs/perf/repeat.md")
        self.commit(wt, {"docs/perf/repeat.md": f"Measured by {jid}.\n"})
        self.assertFalse(self.met("b"))
        self.assertFalse(self.reused(jid))

    def test_a3_a_write_up_a_tested_docs_glob_matches_is_its_input(self) -> None:
        self.ok(self.home, "config", "tested_docs=docs/perf/*.md")
        jid, wt = self.ran("python3 docs/perf/repeat.py")
        self.commit(wt, {"docs/perf/repeat.md": f"Measured by {jid}.\n"})
        self.assertFalse(self.met("b"))
        self.assertFalse(self.reused(jid))


class NarrowInputs(Reads):
    """A4, job-code-identity design N4: a job declaring its --inputs reads them, the paths its command
    names and the build files, not its script's whole folder, so a merge from main that changes only
    other tests carries its pass."""

    def setUp(self) -> None:
        super().setUp()
        files = {"tests/run.py": "import sys\nsys.exit(0)\n", "tests/test_x.py": "X = 1\n"}
        self.commit(self.home, {**files, "tests/test_y.py": "Y = 1\n", "scripts/lib.py": "L = 1\n"})
        self.b = self.started("b", files="lib/**")
        self.criterion("b", "- A1 test_x passes: a regression test")
        self.commit(self.b, {"lib/util.py": "U = 2\n"})
        cmd = ("--inputs", "scripts/**", "--", "python3 tests/run.py test_x")
        self.probe = self.submit(self.b, "--quest", "b", "--for", "A1", *cmd)
        self.ok(self.home, "wait", self.probe, "--timeout", "60")
        self.assertEqual(self.job(self.probe)["state"], "done")

    def main_moves(self, files: dict[str, str]) -> None:
        self.commit(self.home, files)
        self.git(self.b, "merge", "-q", "--no-edit", "main")

    def test_a4_a_merge_that_changes_only_other_tests_carries_a_declared_job(self) -> None:
        self.main_moves({"tests/test_y.py": "Y = 2\n"})
        self.assertTrue(self.met("b"))
        self.assertTrue(self.reused(self.probe))

    def test_a4_a_merge_that_changes_the_test_it_names_reruns_it(self) -> None:
        self.main_moves({"tests/test_x.py": "X = 2\n"})
        self.assertFalse(self.met("b"))
        self.assertFalse(self.reused(self.probe))

    def test_a4_a_merge_that_changes_a_declared_input_reruns_it(self) -> None:
        self.main_moves({"scripts/lib.py": "L = 2\n"})
        self.assertFalse(self.met("b"))
        self.assertFalse(self.reused(self.probe))


class ReadSet(unittest.TestCase):
    """`job_reads`, path by path: what lies under and beside the paths a command names, and what
    declared --inputs replace."""

    def test_a3_prose_beside_a_script_is_read_only_by_name(self) -> None:
        job_reads = campaign_module().job_reads
        reads = job_reads({"cmd": "python3 docs/perf/repeat.py"})
        self.assertTrue(reads("docs/perf/repeat.py"))
        self.assertTrue(reads("docs/perf/helper.py"), "a code sibling")
        self.assertTrue(reads("docs/perf/data.json"), "data beside it")
        self.assertTrue(reads("docs/perf/rows.txt"), "prose by name, often its data")
        self.assertFalse(reads("docs/perf/repeat.md"), "a write-up beside it")
        self.assertFalse(reads("docs/perf/lib/notes.rst"), "under its folder")
        self.assertTrue(job_reads({"cmd": "sh tests/check.sh"})("tests/expected.md"), "under tests/, all is code")
        self.assertTrue(job_reads({"cmd": "python3 docs/perf/repeat.py docs/perf/repeat.md"})("docs/perf/repeat.md"))

    def test_a1_a_folder_the_command_names_is_read_whole(self) -> None:
        job_reads = campaign_module().job_reads
        self.assertTrue(job_reads({"cmd": "cd site && npm run build"})("site/src/content/docs/quickstart.md"))
        self.assertTrue(job_reads({"cmd": "true", "inputs": ["site/**"]})("site/a.md"))

    def test_a4_declared_inputs_replace_the_script_s_siblings(self) -> None:
        job_reads = campaign_module().job_reads
        whole = job_reads({"cmd": "python3 tests/run.py test_x"})
        declared = job_reads({"cmd": "python3 tests/run.py test_x", "inputs": ["scripts/**"]})
        for path in ("tests/run.py", "tests/test_x.py", "scripts/lib.py", "CMakeLists.txt"):
            self.assertTrue(declared(path), path)
        self.assertTrue(whole("tests/test_y.py"))
        self.assertFalse(declared("tests/test_y.py"))
