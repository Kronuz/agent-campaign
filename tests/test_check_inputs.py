"""A check's inputs are the files its command reads (`job_reads`): a failed run is superseded by a pass
after a fix to one; a write-up beside a script it names is none unless named or tested, while a folder
it enters (`cd X`, `--cwd X`) is read whole; declared --inputs replace the entered folders and the
script's siblings, so they narrow what it reads as well as widen it. FOLDER_READS states, row by row,
what a command reads from the folders it may be in."""

from __future__ import annotations

import re
import unittest
from pathlib import Path
from typing import Any

from harness import CampaignCase, campaign_module

E2E = "import sys\nfrom pathlib import Path\nroot = Path(sys.argv[1] if len(sys.argv) > 1 else 'site/docs')\n"
E2E += "sys.exit('bug' in (root / 'quickstart.md').read_text())\n"
RERUN = re.compile(r"^(\S+)( \(reused\))?: (\S+) at ", re.M)  # "NEW (reused): OLD at <commit>"


def job_reads(spec: dict[str, Any]) -> Any:
    """What job SPEC reads: `job_reads` of its read scope (`read_scope`)."""
    tool = campaign_module()
    return tool.job_reads(tool.read_scope(spec))


class Reads(CampaignCase):
    def setUp(self) -> None:
        super().setUp()
        self.env["CAMPAIGN_STRACE"] = ""  # whole-tree identity on every platform: no read sets
        self.env["COLUMNS"] = "400"

    def criterion(self, pid: str, text: str) -> None:
        brief = self.records / ".campaign/demo/quests" / f"{pid}.md"
        brief.write_text(brief.read_text().replace("None in this test.", text))
        self.git(self.records, "commit", "-qam", f"{pid} criteria")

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

    def test_a1_a_failed_check_is_superseded_after_a_fix_under_a_folder_its_command_enters(self) -> None:
        """`cd X &&` reads X whole, as a named folder."""
        self.assertIn("A1  met", self.fixed("cd site/docs && python3 ../../tests/docs/run_e2e.py ."))


class WriteUp(Reads):
    """A3, Detent msg-755: a write-up beside the script its jobs ran, citing them, is no input of
    theirs unless their command names it or a tested_docs glob matches it. A folder the command
    enters, `cd X &&` or `--cwd X`, is read whole: there --inputs are the remedy."""

    def ran(self, *cmd: str) -> tuple[str, Path]:
        """A passed job of quest b submitted with CMD (its options, `--`, its command), tagged for
        A1; and b's worktree."""
        self.commit(self.home, {"docs/perf/repeat.py": "import sys\nsys.exit(0)\n"})
        wt = self.started("b", files="docs/perf/**")
        self.criterion("b", "- A1 the repeat holds: a measurement")
        self.commit(wt, {"docs/perf/probe.txt": "1\n"})
        jid = self.submit(wt, "--quest", "b", "--for", "A1", *(cmd if "--" in cmd else ("--", *cmd)))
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

    def written(self, *cmd: str) -> bool:
        """Whether quest b's job submitted with CMD keeps A1 met after a write-up beside its script."""
        jid, wt = self.ran(*cmd)
        self.commit(wt, {"docs/perf/repeat.md": f"Measured by {jid}.\n"})
        met = self.met("b")
        self.assertEqual(self.reused(jid), met)
        return met

    def test_entered_a_write_up_in_a_folder_the_command_cds_into_is_its_input(self) -> None:
        self.assertFalse(self.written("cd docs/perf && python3 repeat.py"))

    def test_entered_a_write_up_in_the_job_s_cwd_is_its_input(self) -> None:
        self.assertFalse(self.written("--cwd", "docs/perf", "--", "python3 repeat.py"))

    def test_entered_inputs_narrow_a_folder_the_command_cds_into(self) -> None:
        self.assertTrue(self.written("--inputs", "docs/perf/*.py", "--", "cd docs/perf && python3 repeat.py"))

    def test_entered_inputs_narrow_the_job_s_cwd(self) -> None:
        self.assertTrue(self.written("--cwd", "docs/perf", "--inputs", "docs/perf/*.py", "--", "python3 repeat.py"))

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

    CMD = "python3 tests/run.py test_x"

    def setUp(self) -> None:
        super().setUp()
        files = {"tests/run.py": "import sys\nsys.exit(0)\n", "tests/test_x.py": "X = 1\n"}
        self.commit(self.home, {**files, "tests/test_y.py": "Y = 1\n", "scripts/lib.py": "L = 1\n"})
        self.b = self.started("b", files="lib/**")
        self.criterion("b", "- A1 test_x passes: a regression test")
        self.commit(self.b, {"lib/util.py": "U = 2\n"})
        cmd = ("--inputs", "scripts/**", "--", self.CMD)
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

    def test_a4_a_merge_that_changes_the_script_it_runs_reruns_it(self) -> None:
        self.main_moves({"tests/run.py": "import sys\n\nsys.exit(0)\n"})
        self.assertFalse(self.met("b"))
        self.assertFalse(self.reused(self.probe))


class QuotedInputs(NarrowInputs):
    """The test a command runs is read however its id is quoted."""

    CMD = "python3 tests/run.py -j 4 'test_x test_z'"


class Entered(Reads):
    """A passed job of quest b whose command (CMD, with INPUTS) enters harness/, and merges from main
    that change one file there."""

    CMD = "cd harness && sh run.sh"
    INPUTS: tuple[str, ...] = ("--inputs", "src/**")

    def setUp(self) -> None:
        super().setUp()
        files = {"harness/run.sh": "exit 0\n", "harness/notes.txt": "1\n", "harness/notes.md": "notes\n"}
        files.update({"harness/lib.sh": "true\n", "harness/sub/run.sh": ". ../lib.sh\n", "src/a.c": "int a;\n"})
        self.commit(self.home, files)
        self.b = self.started("b", files="lib/**")
        self.criterion("b", "- A1 the harness passes: a regression test")
        self.commit(self.b, {"lib/util.py": "U = 2\n"})
        self.probe = self.submit(self.b, "--quest", "b", "--for", "A1", *self.INPUTS, "--", self.CMD)
        self.ok(self.home, "wait", self.probe, "--timeout", "60")
        self.assertEqual(self.job(self.probe)["state"], "done")

    def carried(self, path: str) -> bool:
        """Whether b's pass still counts after a merge from main that changes PATH alone."""
        self.commit(self.home, {path: "# changed\n"})
        self.git(self.b, "merge", "-q", "--no-edit", "main")
        met = self.met("b")
        self.assertEqual(self.reused(self.probe), met)
        return met


class EnteredInputs(Entered):
    """A job with --inputs that enters a folder reads the script it runs there, resolved against that
    folder as against its --cwd, and not the rest of the folder."""

    def test_a_merge_that_changes_the_script_it_runs_in_a_folder_it_enters_reruns_it(self) -> None:
        self.assertFalse(self.carried("harness/run.sh"))

    def test_a_merge_that_changes_only_a_sibling_carries_it(self) -> None:
        self.assertTrue(self.carried("harness/notes.txt"))


class LeftFolder(EnteredInputs):
    """The script is read after the command leaves a folder it entered deeper (a subshell's end): a
    word resolves against every folder entered, not the last."""

    CMD = "cd harness && (cd sub && true) && sh run.sh"


class HashWord(EnteredInputs):
    """A `#` inside a word starts no comment: the `cd` after it is still entered."""

    CMD = "echo a#b; cd harness && sh run.sh"


class VariableFolder(EnteredInputs):
    """A folder entered through a variable is entered: the path after the variable is its own."""

    CMD = 'cd "$JOB_SRC/harness" && sh run.sh'


class DefaultWord(Entered):
    """A path glued inside a word that `walk` does not split is named by the command's text, the
    floor: that file alone."""

    CMD = 'sh "${RUN:-harness/run.sh}"'

    def test_a_merge_that_changes_a_path_glued_inside_a_word_reruns_it(self) -> None:
        self.assertFalse(self.carried("harness/run.sh"))

    def test_a_merge_that_changes_only_a_file_beside_it_carries_it(self) -> None:
        self.assertTrue(self.carried("harness/notes.txt"))


class ParentFolder(Entered):
    """Without --inputs, a job that enters a nested folder reads the files beside that folder, as it
    does beside a script it names: a write-up there only by name."""

    CMD = "cd harness/sub && sh run.sh"
    INPUTS = ()

    def test_a_merge_that_changes_a_file_beside_the_folder_it_enters_reruns_it(self) -> None:
        self.assertFalse(self.carried("harness/lib.sh"))

    def test_a_merge_that_changes_only_a_write_up_beside_it_carries_it(self) -> None:
        self.assertTrue(self.carried("harness/notes.md"))


SRC = ["src/**"]  # --inputs that match none of the paths asked below: what the command names is what is read
TESTS = ["scripts/**"]
PERF = ["docs/perf/*.py"]
NESTED = "cd a && cd b && cd c && cd d && cd e && cd f && cd g && sh run.sh"
FLAT = " && ".join(f"cd d{i} && make && cd .." for i in range(7)) + " && sh run.sh"
# (command, --cwd, --inputs, path, whether the job reads it): `walk` simulates no shell
FOLDER_READS: list[tuple[str, str, list[str], str, bool]] = [
    # cd: the folder is entered, and each word resolves against it and against the root
    ("cd harness && sh run.sh", "", SRC, "harness/run.sh", True),
    ("cd harness && ./run.sh", "", SRC, "harness/run.sh", True),
    ("cd harness && sh run.sh", "", SRC, "run.sh", True),  # the root is never left
    ("cd harness && sh run.sh", "", SRC, "harness/other.sh", False),  # --inputs replace the folder it enters
    ("cd harness && sh run.sh", "", [], "harness/notes.md", True),  # without them it is read whole
    ("cd tests && python3 run.py test_x", "", SRC, "tests/run.py", True),
    ("cd tests && python3 run.py test_x", "", SRC, "tests/test_x.py", True),  # by its module id
    ("cd tests && python3 run.py test_x", "", SRC, "tests/test_y.py", False),
    ("cd build && make", "", SRC, "build/Makefile", True),  # a build file
    ("cd harness && cd sub && sh run.sh", "", SRC, "harness/sub/run.sh", True),  # a target, against each before it
    ("cd harness && cd sub && sh run.sh", "", SRC, "sub/run.sh", True),  # the first cd may fail
    ("cd -P harness && sh run.sh", "", SRC, "harness/run.sh", True),  # a flag before the target
    ("cd harness && sh run.sh 'x", "", SRC, "harness/run.sh", True),  # a command that does not parse
    # `#` inside a word starts no comment
    ("echo a#b; cd harness && sh run.sh", "", SRC, "harness/run.sh", True),
    ("echo a#b; cd harness && sh run.sh", "", [], "harness/run.sh", True),
    ("[ $# -eq 0 ] && cd harness && sh run.sh", "", SRC, "harness/run.sh", True),
    ("nix build .#x && cd harness && sh run.sh", "", SRC, "harness/run.sh", True),
    ("bash -c 'echo ${#a}; cd harness && sh run.sh'", "", SRC, "harness/run.sh", True),
    ("echo a#b; cd sub && sh run.sh", "harness", SRC, "harness/sub/run.sh", True),
    # pushd and popd: popd removes no folder
    ("pushd harness; sh run.sh", "", SRC, "harness/run.sh", True),
    ("pushd harness; sh run.sh", "", SRC, "harness/other.sh", False),
    ("cd harness && pushd sub && make && popd && sh run.sh", "", SRC, "harness/run.sh", True),
    ("cd harness && pushd sub && make && popd && sh run.sh", "", SRC, "harness/sub/run.sh", True),
    # a subshell, a quoted script, backticks: their end removes no folder
    ("(cd build && make) && sh run.sh", "", SRC, "run.sh", True),
    ("(cd build && make) && sh run.sh", "", SRC, "build/run.sh", True),
    ("cd harness && (cd sub && make) && sh run.sh", "", SRC, "harness/run.sh", True),
    ("bash -c 'cd harness && sh run.sh'", "", SRC, "harness/run.sh", True),
    ("bash -c 'cd harness && sh run.sh'", "", SRC, "harness/other.sh", False),
    ("V=`cd harness/sub && cat ../v.txt`; sh run.sh", "", SRC, "harness/v.txt", True),
    ("V=`cd harness/sub && cat ../v.txt`; sh run.sh", "", SRC, "harness/sub/other.txt", False),
    ("sh -c 'harness/p.sh --bin $(harness/cluster/gate.sh bin)'", "", SRC, "harness/cluster/gate.sh", True),
    # `cd ..` resolves against each folder entered; above the root it resolves nowhere
    ("cd .. && sh run.sh", "harness/sub", SRC, "harness/run.sh", True),
    ("cd harness/sub && cd .. && sh run.sh", "", SRC, "harness/run.sh", True),
    ("cd harness && make && cd .. && sh run.sh", "", SRC, "run.sh", True),
    ("cd harness && make && cd .. && sh run.sh", "", SRC, "harness/other.sh", False),
    ("cd .. && sh run.sh", "", SRC, "run.sh", True),
    # `.` names the folder entered, whole without --inputs (with them, itself); at the root it names nothing
    ("cd tests && pytest .", "", [], "tests/test_a.py", True),
    ("pytest .", "tests", [], "tests/test_a.py", True),
    ("cd tests && pytest .", "", SRC, "tests/test_a.py", False),
    ("pytest .", "tests", SRC, "tests/test_a.py", False),
    ("ruff check .", "", SRC, "tests/test_a.py", False),
    ("ruff check .", "", [], "tests/test_a.py", False),
    # a variable or a glob inside a path: the folder before it is named, whole without --inputs
    ("cd harness/$SUB && sh run.sh", "", [], "harness/x/run.sh", True),
    ("cd harness/$SUB && sh run.sh", "", SRC, "harness/x/run.sh", False),
    ("cd harness/$SUB && sh run.sh", "", SRC, "other/run.sh", False),
    ("sh harness/*/run.sh", "", [], "harness/x/run.sh", True),
    ("sh harness/*/run.sh", "", SRC, "harness/x/run.sh", False),
    # a folder a command names counts as itself with --inputs: `cp` into it reads none of its files
    ("cp $JOB_REF_GATE/harness/gate.sh harness/ && sh harness/gate.sh", "", SRC, "harness/allow.tsv", False),
    ("cp $JOB_REF_GATE/harness/gate.sh harness/ && sh harness/gate.sh", "", SRC, "harness/gate.sh", True),
    ("cp $JOB_REF_GATE/harness/gate.sh harness/ && sh harness/gate.sh", "", [], "harness/allow.tsv", True),
    ("cd harness$S && sh run.sh", "", SRC, "harness/run.sh", False),  # in its first part: it names nothing
    ("sh run.sh *.log", "", SRC, "other/a.log", False),
    # a path from outside the folders (a variable, an absolute path, `~`) names each tail of it
    ("python3 $JOB_SRC/tests/x.py", "", SRC, "tests/x.py", True),
    ("python3 $JOB_SRC/tests/x.py", "", [], "tests/helper.py", True),  # so its sibling is read, as tests/x.py's
    ("python3 /abs/repo/tests/x.py", "", [], "tests/helper.py", True),
    ("python3 ~/repo/tests/x.py", "", SRC, "tests/x.py", True),
    ("python3 $JOB_SRC/tests/x.py", "", SRC, "tests/helper.py", False),  # --inputs replace the siblings
    ("cd $JOB_SRC/harness && sh run.sh", "", SRC, "harness/run.sh", True),
    ("cd $JOB_SRC/harness && sh run.sh", "", SRC, "harness/other.sh", False),  # entered, as `cd harness`
    ("cd $JOB_SRC/harness && sh run.sh", "", [], "harness/other.sh", True),
    ("sh run.sh $OUT/rows.txt", "", SRC, "other/rows.txt", False),
    # paths joined in one word: a list, a test id, an @file, a short flag's value, a name with a space
    ("cat x,page.md", "docs", SRC, "docs/page.md", True),
    ("cd docs && cat x,page.md", "", SRC, "docs/page.md", True),
    ("pytest tests/test_x.py::Case::test_y", "", SRC, "tests/test_x.py", True),
    ("java -cp lib/a.jar:lib/b.jar Main", "", SRC, "lib/b.jar", True),
    ("curl -d @tests/data.json host", "", SRC, "tests/data.json", True),
    ("gcc -Tscripts/link.ld x.c", "", SRC, "scripts/link.ld", True),
    ('cat "docs/my page.md"', "", SRC, "docs/my page.md", True),
    ('cat "$JOB_SRC/docs/my page.md"', "", SRC, "docs/my page.md", True),
    ('cd "my dir" && sh run.sh', "", [], "my dir/run.sh", True),  # named whole: --inputs say what is read
    ("sh -c 'harness/p.sh --bin $HOME/bin/x'", "", SRC, "harness/other.sh", False),  # a quoted script is no name
    ("node --script=website/lib/b.js", "", [], "website/lib/b.js", True),
    # the floor: a path the command's text holds, whole or as written from a folder it may be in, is
    # named wherever it stands in a word; that file alone, no folder and nothing beside it
    ('sh "${RUN:-harness/run.sh}"', "", SRC, "harness/run.sh", True),
    ("sh ${RUN:=harness/run.sh}", "", SRC, "harness/run.sh", True),
    ("sh ${RUN-harness/run.sh}", "", SRC, "harness/run.sh", True),
    ('sh "${T:-../tools/x.sh}"', "harness", SRC, "tools/x.sh", True),
    ('cd harness && sh "${RUN:-run.sh}"', "", SRC, "harness/run.sh", True),
    ("python3 -c \"x.run(['harness/a.py', 'harness/b.py'])\"", "", SRC, "harness/a.py", True),
    ("python3 -c \"x.run(['harness/a.py', 'harness/b.py'])\"", "", SRC, "harness/b.py", True),
    ("curl http://localhost:8000/harness/v.txt", "", SRC, "harness/v.txt", True),
    ('cat "docs/run (1).sh"', "", SRC, "docs/run (1).sh", True),
    ("cat 'docs/Q&A notes.md'", "", SRC, "docs/Q&A notes.md", True),
    ('sh "${RUN:-harness/run.sh}"', "", [], "harness/other.sh", False),
    ("sh ${RUN:-harness}", "", SRC, "harness/run.sh", False),
    ("python3 tests/x.py", "", SRC, "x.py", True),  # a part of a path's text is a path the text holds
    ("cat a/b.txt.gz", "", SRC, "a/b.txt", True),
    # a `cd` that does not start its command may be an argument: its target is named and entered
    ("echo cd x", "", [], "x/a.txt", True),
    ("echo cd x", "", SRC, "x/a.txt", False),
    ("echo cd x && sh run.sh", "", SRC, "x/run.sh", True),
    # after a reserved word or a brace a `cd` starts its command
    ("if true; then cd harness; fi; sh run.sh", "", SRC, "harness/run.sh", True),
    ("if true; then cd harness; fi; sh run.sh", "", SRC, "harness/other.sh", False),
    ("{ cd harness && sh run.sh; } | tee log", "", SRC, "harness/run.sh", True),
    ("{ cd harness && sh run.sh; } | tee log", "", SRC, "harness/other.sh", False),
    # `-C` is a tool's cd: named and entered
    ("make -C harness/sub -f ../rules.txt", "", SRC, "harness/rules.txt", True),
    ("git -C harness status", "", [], "harness/other.sh", True),
    ("git -C harness status", "", SRC, "harness/other.sh", False),
    # a word resolves against a folder entered after it too: a loop or a function runs it there
    ("for d in 1 2; do sh run.sh; cd harness; done", "", SRC, "harness/run.sh", True),
    # --cwd is a folder entered
    ("sh run.sh", "harness", SRC, "harness/run.sh", True),
    ("sh run.sh", "harness", SRC, "run.sh", True),
    ("sh run.sh", "harness", SRC, "harness/other.sh", False),
    ("cd sub && sh run.sh", "harness", SRC, "harness/sub/run.sh", True),
    ("npm run build", "site", [], "site/src/content/docs/quickstart.md", True),
    ("npm run build", "site", [], "site/index.md", True),
    ("python3 repeat.py", "docs/perf", [], "docs/perf/lib/notes.rst", True),
    ("python3 repeat.py", "docs/perf", PERF, "docs/perf/repeat.py", True),
    ("python3 repeat.py", "docs/perf", PERF, "docs/perf/repeat.md", False),
    # a folder entered is read whole without --inputs, however it is entered; a named script's is not
    ("cd site && npm run build", "", [], "site/src/content/docs/quickstart.md", True),
    ("bash -c 'cd site && npm run build'", "", [], "site/index.md", True),
    ("pushd site; npm run build", "", [], "site/index.md", True),
    ("cd docs/perf && python3 repeat.py", "", [], "docs/perf/repeat.md", True),
    ("cd docs/perf && python3 repeat.py", "", [], "docs/perf/lib/notes.rst", True),
    ("cd docs/perf && python3 repeat.py", "", PERF, "docs/perf/repeat.py", True),
    ("cd docs/perf && python3 repeat.py", "", PERF, "docs/perf/repeat.md", False),
    ("python3 docs/perf/repeat.py", "", [], "docs/perf/repeat.md", False),
    # beside a folder entered, files are read as beside a named script: without --inputs, write-ups aside
    ("cd tests/unit && python3 -m pytest", "", [], "tests/conftest.py", True),
    ("cd harness/sub && sh run.sh", "", [], "harness/lib.sh", True),
    ("sh run.sh", "harness/sub", [], "harness/lib.sh", True),
    ("pushd harness/sub; sh run.sh", "", [], "harness/lib.sh", True),
    ("bash -c 'cd harness/sub && sh run.sh'", "", [], "harness/lib.sh", True),
    ("make -C harness/sub", "", [], "harness/lib.sh", True),
    ("cd harness/sub && sh run.sh", "", [], "harness/notes.md", False),
    ("cd harness/sub && sh run.sh", "", SRC, "harness/lib.sh", False),
    # past FOLDERS folders a command may be in, the root is named: everything is read
    (NESTED, "", SRC, "a/b/c/d/e/f/g/run.sh", True),
    (NESTED, "", SRC, "other/notes.md", True),
    (FLAT, "", SRC, "other/notes.md", True),
    ("cd a && cd b && cd c && sh run.sh", "", SRC, "other/notes.md", False),
    # a test module is read by its id, however the id is spelled
    ('python3 tests/run.py "test_x"', "", TESTS, "tests/test_x.py", True),
    ("python3 tests/run.py -j 4 'test_x test_y'", "", TESTS, "tests/test_y.py", True),
    ("python3 tests/run.py -j 4 'test_x test_y'", "", TESTS, "tests/test_w.py", False),
    ('python3 tests/run.py -k "a b" test_x', "", TESTS, "tests/test_x.py", True),
    ("bash -c 'python3 tests/run.py test_x'", "", TESTS, "tests/test_x.py", True),
    ("python3 -m unittest test_x", "tests", TESTS, "tests/test_x.py", True),
    ("python3 -m pytest test_x", "", TESTS, "tests/test_x.py", True),
    ("python3 -m pytest -q test_x", "tests", TESTS, "tests/test_w.py", False),
]


class Folders(unittest.TestCase):
    """Each word of a command resolves against the root, its --cwd and every folder it enters: a
    union that over-reads and never under-reads. Under it, the floor: a path the text holds."""

    def test_a_word_resolves_against_every_folder_the_command_enters(self) -> None:
        for cmd, cwd, inputs, path, read in FOLDER_READS:
            with self.subTest(cmd=cmd, cwd=cwd, inputs=inputs, path=path):
                self.assertEqual(job_reads({"cmd": cmd, "cwd": cwd, "inputs": inputs})(path), read)

    def test_a_path_is_named_by_a_word_from_a_folder_the_command_enters(self) -> None:
        """`names_path`, which `evidence.mutant_moved` asks too: `walk`, the text and the module ids."""
        names_path = campaign_module().names_path
        self.assertTrue(names_path("cd harness && (cd sub && make) && sh run.sh", "", "harness/run.sh"))
        self.assertTrue(names_path("cd docs && cat x,page.md", "", "docs/page.md"))
        self.assertTrue(names_path("python3 $JOB_SRC/tests/x.py", "", "tests/x.py"))
        self.assertTrue(names_path(NESTED, "", "other/notes.md"), "past FOLDERS, everything")
        self.assertFalse(names_path("cd harness && sh run.sh", "", "harness/other.sh"))
        self.assertTrue(names_path('sh "${RUN:-harness/run.sh}"', "", "harness/run.sh"), "the floor: its text")
        self.assertTrue(names_path('sh "${T:-../tools/x.sh}"', "harness", "tools/x.sh"), "as written from --cwd")
        self.assertFalse(names_path('sh "${RUN:-harness/run.sh}"', "", "harness/other.sh"), "that file alone")


class ReadSet(unittest.TestCase):
    """`job_reads`, path by path: what lies under and beside the paths a command names, and what
    declared --inputs replace."""

    def test_a3_prose_beside_a_script_is_read_only_by_name(self) -> None:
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
        self.assertTrue(job_reads({"cmd": "python3 run_e2e.py site/docs"})("site/docs/quickstart.md"))
        self.assertTrue(job_reads({"cmd": "true", "inputs": ["site/**"]})("site/a.md"))

    def test_a4_declared_inputs_replace_the_script_s_siblings(self) -> None:
        whole = job_reads({"cmd": "python3 tests/run.py test_x"})
        declared = job_reads({"cmd": "python3 tests/run.py test_x", "inputs": ["scripts/**"]})
        for path in ("tests/run.py", "tests/test_x.py", "scripts/lib.py", "CMakeLists.txt"):
            self.assertTrue(declared(path), path)
        self.assertTrue(whole("tests/test_y.py"))
        self.assertFalse(declared("tests/test_y.py"))
