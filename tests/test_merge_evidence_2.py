"""A clean merge from main keeps evidence by the rule checks use, a landing reruns only the jobs a
criterion's journal row cites, and a script-made mutant lapses only when code changes."""

from __future__ import annotations

import inspect
import json
import os
import re
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from harness import CampaignCase, campaign_module
from test_check_inputs import FOLDER_READS

QUEST_FILES = ["b/**", "tests/**", ".scratch/b/**"]
PROSE = {"b/NOTES.md": "how b works\n", ".scratch/b/probe.txt": "a probe's capture\n"}


class MergeKeeps(CampaignCase):
    def criteria(self, pid: str, text: str) -> None:
        brief = self.records / f".campaign/demo/quests/{pid}.md"
        brief.write_text(brief.read_text().replace("None in this test.", text))
        self.git(self.records, "commit", "-qam", f"{pid} criteria")

    def spec(self, jid: str) -> dict[str, Any]:
        result: dict[str, Any] = json.loads((self.root / "jobs" / jid / "spec.json").read_text())
        return result

    def ready(self, *jobs: tuple[str, ...], criteria: str = "- A1 the probe passes: a probe") -> tuple[Path, list[str]]:
        """Quest b with CRITERIA (A1) proven by JOBS (each its submit arguments before `--`, `--for A1`
        unless they say, and its command) and its check green at its head."""
        checks = ["--check", "unit=true", "--check", "inp=true", "--inputs", "inp=b/**"]  # inp carries; unit is exact
        self.ok(self.home, "new", "b", "--title", "b", "--risk", "low", "--files", "b/**", *checks)
        self.ok(self.home, "start", "b")
        wt = self.wt("b")
        self.criteria("b", criteria)
        self.commit(wt, {"b/util.py": "X = 2\n"})
        tagged = [args if "--for" in args else ("--for", "A1", *args) for args in jobs]
        ids = [self.submit(wt, "--quest", "b", *args[:-1], "--", args[-1]) for args in tagged]
        self.ok(self.home, "wait", *ids)
        self.verified("b")
        return wt, ids

    def queued(self, out: str, what: str = "reruns") -> list[str]:
        """The reruns (or landing checks) a refused `land --merge-main` queued at landing priority."""
        found = re.search(rf"queued at landing priority \d+: (?:[^\n]*; )?{what} ([^;\n]+)", out)
        return found.group(1).split() if found else []

    def test_a1_a_measurement_keeps_its_result_across_a_merge_outside_what_it_reads(self) -> None:
        """A strict job without --inputs reads its command's paths and the quest's files, as a check
        does: main's change elsewhere keeps its result at the merged head, by `reuse.job_at`, the
        function a check's job is found by (`job_for_check`), and the landing reruns nothing."""
        strict = ("--level", "strict", "--minutes", "1", "grep -q 2 b/util.py")
        _, (probe,) = self.ready(strict)
        self.commit(self.home, {"other/o.txt": "1\n"})
        refused = self.fails(self.home, "land", "b", "--merge-main", match="merged main into quest/demo/b at ")
        self.assertEqual(self.queued(refused.text), [])  # only the build-test, at the exact code
        self.ok(self.home, "wait", *self.queued(refused.text, "landing checks"), "--timeout", "60")
        tool = campaign_module()
        with mock.patch.dict(os.environ, self.env, clear=True):
            c = tool.find_campaign(self.home)
            p = c.quests["b"]
            head = self.git(self.home, "rev-parse", "quest/demo/b")
            check = {x["name"]: x for x in p["checks"]}["inp"]
            found = tool.job_for_check(self.home, head, check, files=p["files"])
            twin = tool.evidence.twin_at(self.spec(probe), self.home, head, p["files"])
        assert found is not None and twin is not None
        self.assertEqual((twin["id"], twin.get("merged")), (probe, 1))
        self.assertNotEqual(found["spec"]["commit"], head)  # the check's run before the merge holds too
        self.ok(self.home, "land", "b")

    def test_a1_a_merge_changing_a_path_its_command_names_voids_it(self) -> None:
        strict = ("--level", "strict", "--minutes", "1", "grep -q 1 lib/util.py && grep -q 2 b/util.py")
        _, (probe,) = self.ready(strict)
        self.commit(self.home, {"lib/util.py": "X = 1\nY = 1\n"})  # outside the file set, named
        refused = self.fails(self.home, "land", "b", "--merge-main", match="merged main into quest/demo/b at ")
        (rerun,) = self.queued(refused.text)
        self.assertNotEqual(rerun, probe)
        self.assertEqual(self.spec(rerun)["cmd"], strict[-1])
        self.ok(self.home, "wait", rerun, "--timeout", "60")

    def test_f1_a_bench_built_from_a_source_main_changes_is_rerun(self) -> None:
        """Review F1: what a job's --build names is a file it reads, as its command's paths are."""
        self.commit(self.home, {"src/alloc.c": "fast\n"})
        build = ("--level", "strict", "--minutes", "1", "--inputs", "b/**", "--build", "cat src/alloc.c > /dev/null")
        _, (bench,) = self.ready((*build, "cat b/util.py"))
        tool = campaign_module()
        reads = tool.job_reads(tool.read_scope(self.spec(bench)))
        self.assertEqual([reads(x) for x in ("src/alloc.c", "src/other.c", "lib/util.py")], [True, False, False])
        light = {**self.spec(bench), "inputs": None, "level": "light"}  # declared --inputs replace its siblings
        beside = tool.job_reads(tool.read_scope(light))
        self.assertEqual([beside(x) for x in ("src/alloc.c", "src/other.c", "lib/util.py")], [True, True, False])
        self.commit(self.home, {"src/alloc.c": "slow\n"})  # outside the file set and the command, built from
        refused = self.fails(self.home, "land", "b", "--merge-main", match="merged main into quest/demo/b at ")
        (rerun,) = self.queued(refused.text)
        self.assertEqual((self.spec(rerun)["cmd"], self.spec(rerun)["build"]), ("cat b/util.py", build[-1]))
        self.ok(self.home, "wait", rerun, *self.queued(refused.text, "landing checks"), "--timeout", "60")

    def test_f2_a_compiled_measurement_reads_every_code_path_a_test_does_not(self) -> None:
        """Review F2: a strict job with --build and no --inputs reads the whole tree but its docs; a
        light job with the same build reads what it names, so main's source elsewhere keeps it."""
        build = ("--build", "true", "cat b/util.py")
        _, (bench, test) = self.ready(
            ("--for", "A1", "--level", "strict", "--minutes", "1", *build),
            ("--for", "A2", *build),
            criteria="- A1 the bench holds: a timing\n- A2 the test passes: a probe",
        )
        tool = campaign_module()
        reads = tool.job_reads(tool.read_scope(self.spec(bench)))
        self.assertEqual([reads(x) for x in ("src/core.c", "README.md", "docs/a.md")], [True, False, False])
        self.commit(self.home, {"src/core.c": "1\n", "README.md": "app, said otherwise\n"})
        refused = self.fails(self.home, "land", "b", "--merge-main", match="merged main into quest/demo/b at ")
        (rerun,) = self.queued(refused.text)
        self.assertEqual(self.spec(rerun)["level"], "strict")
        self.assertNotIn(test, refused.text)  # the light run carries
        self.ok(self.home, "wait", rerun, *self.queued(refused.text, "landing checks"), "--timeout", "60")

    def test_a2_a_landing_reruns_only_the_jobs_the_row_cites(self) -> None:
        """Two designs were tagged for A1; the journal's row cites the newer. A merge voiding both
        reruns only the cited one, and the landing then stands on its rerun."""
        old, new = "grep -q 2 b/util.py", "grep -q X b/util.py"
        wt, (first, second) = self.ready((old,), (new,))
        self.commit(wt, {".campaign/demo/journal/b.md": f"## Evidence\n\n| A1 | {second} |\n"})
        self.commit(self.home, {"b/main.py": "Y = 1\n"})  # in the file set: voids both
        refused = self.fails(self.home, "land", "b", "--merge-main", match="merged main into quest/demo/b at ")
        reruns = self.queued(refused.text)
        self.assertEqual([self.spec(j)["cmd"] for j in reruns], [new])
        self.ok(self.home, "wait", *reruns, *self.queued(refused.text, "landing checks"), "--timeout", "60")
        self.commit(wt, {".campaign/demo/journal/b.md": f"## Evidence\n\n| A1 | {reruns[0]} |\n"})
        self.ok(self.home, "land", "b")
        self.assertNotIn(first, reruns)

    def test_a2_a_row_citing_no_tagged_run_reruns_each_tagged_job(self) -> None:
        old, new = "grep -q 2 b/util.py", "grep -q X b/util.py"
        self.ready((old,), (new,))
        self.commit(self.home, {"b/main.py": "Y = 1\n"})
        refused = self.fails(self.home, "land", "b", "--merge-main", match="merged main into quest/demo/b at ")
        reruns = self.queued(refused.text)
        self.assertEqual(sorted(self.spec(j)["cmd"] for j in reruns), sorted([old, new]))
        self.ok(self.home, "wait", *reruns, "--timeout", "60")


class ScriptMutants(CampaignCase):
    """A3: a fails-without whose mutation a script makes, unseen in its command, lapses when code of
    the quest's file set changes, never on documentation or `.scratch/` edits it does not read. Each
    of `mutant_moved`'s three file-set readers (a run at the quest's commit, a test cut on its base,
    a run at main's code with the quest's from a ref)."""

    def setUp(self) -> None:
        super().setUp()
        self.base = self.git(self.home, "rev-parse", "HEAD")
        self.git(self.home, "checkout", "-q", "-b", "quest")
        self.fixed = self.commit(self.home, {"b/util.py": "X = 2\n", "tests/t.sh": "grep -q 2 b/util.py\n"}, "fix")
        self.files = {"files": QUEST_FILES}

    def moved(self, spec: dict[str, Any], head: str) -> list[str]:
        tool = campaign_module()
        with mock.patch.dict(os.environ, self.env, clear=True):
            found: list[str] = tool.evidence.mutant_moved(spec, head, self.files)
        return found

    def prose(self, after: float = 0.0) -> str:
        """Commits PROSE, the probe under an ignored `.scratch/` too (`git add -f`), dated past AFTER."""
        for rel, text in PROSE.items():
            (self.home / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.home / rel).write_text(text)
        self.git(self.home, "add", "-f", *PROSE)
        return self.commit(self.home, {}, "docs and a probe", after=after)

    def lapses_only_on_code(self, spec: dict[str, Any], after: float = 0.0) -> None:
        prose = self.prose(after)
        self.assertEqual(self.moved(spec, prose), [])
        code = self.commit(self.home, {"b/util.py": "X = 3\n"}, "code")
        self.assertEqual(self.moved(spec, code), ["b/util.py"])

    def test_a3_a_script_run_at_the_quest_s_commit(self) -> None:
        spec = {"repo": str(self.home), "commit": self.fixed, "cmd": "sh tools/mutant.sh A3", "cwd": ""}
        self.lapses_only_on_code(spec)

    def test_a3_a_test_cut_on_the_quest_s_base(self) -> None:
        self.git(self.home, "checkout", "-q", "--detach", self.base)
        cut = self.commit(self.home, {"tests/t.sh": "grep -q 2 b/util.py\n"}, "the test alone")
        self.git(self.home, "checkout", "-q", "quest")
        submitted = float(self.git(self.home, "log", "-1", "--format=%ct", self.fixed)) + 1
        while time.time() < submitted + 1:  # the prose commit is dated after the run
            time.sleep(0.2)
        spec = {"repo": str(self.home), "commit": cut, "cmd": "sh tests/t.sh", "cwd": "", "submitted": submitted}
        self.lapses_only_on_code(spec, after=submitted)

    def test_a3_a_run_at_main_s_code_with_the_quest_s_from_a_ref(self) -> None:
        ref = {"q": {"repo": str(self.home), "commit": self.fixed}}
        spec = {"repo": str(self.home), "commit": self.base, "cmd": "sh tools/mutant.sh", "cwd": "", "refs": ref}
        self.lapses_only_on_code(spec)

    def test_a3_a_script_the_command_names_in_scratch_reads_its_folder(self) -> None:
        spec = {"repo": str(self.home), "commit": self.fixed, "cmd": "sh .scratch/b/mutant.sh", "cwd": ""}
        prose = self.prose()
        self.assertEqual(self.moved(spec, prose), [".scratch/b/probe.txt"])


class ReadScopes(CampaignCase):
    """Review F6: what a job reads, and every cache of it, keys on `read_scope`: two jobs of one scope
    read the same files, and a change to any one scope field is a new digest, asked after the other."""

    def setUp(self) -> None:
        super().setUp()
        files = {"b/util.py": "X = 2\n", "src/alloc.c": "fast\n", "docs/a.md": "how\n"}
        self.head = self.commit(self.home, files)

    def digest(self, spec: dict[str, Any]) -> str:
        tool = campaign_module()
        with mock.patch.dict(os.environ, self.env, clear=True):
            found: str = tool.input_digest(self.home, self.head, {"repo": str(self.home), "commit": self.head, **spec})
        return found

    def test_f6_jobs_of_one_read_scope_read_the_same_files(self) -> None:
        tool = campaign_module()
        one = {"cmd": "cat util.py", "cwd": "lib", "inputs": ["b/**"], "build": "cc src/alloc.c", "level": "strict"}
        other = {**one, "level": "exclusive", "env": {"SEED": "2"}, "minutes": 9, "what": "another run"}
        self.assertEqual(tool.read_scope(one), tool.read_scope(other))
        with mock.patch.dict(os.environ, self.env, clear=True):
            files = [tool.input_files(self.home, self.head, x) for x in (one, other)]
        self.assertEqual(files[0], files[1])
        self.assertEqual(sorted(x.split()[-1] for x in files[0]), ["b/util.py", "lib/util.py", "src/alloc.c"])
        self.assertEqual(self.digest(one), self.digest(other))

    def test_f6_a_change_to_any_scope_field_is_a_new_digest(self) -> None:
        base = {"cmd": "cat util.py", "cwd": "", "inputs": ["b/**"], "build": "", "level": "light"}
        heavy = {**base, "inputs": [], "build": "make"}  # with --inputs a level reads nothing more
        rows = {
            "inputs": (base, {**base, "inputs": ["b/**", "lib/**"]}),
            "cmd": (base, {**base, "cmd": "cat util.py src/alloc.c"}),
            "cwd": (base, {**base, "cwd": "lib"}),
            "build": (base, {**base, "build": "cc src/alloc.c"}),
            "level": (heavy, {**heavy, "level": "strict"}),
        }
        for field, (one, other) in rows.items():
            first = self.digest(one)  # asked first: a cache keyed on fewer fields hands it to the other
            self.assertNotEqual(first, self.digest(other), field)


class BuildText(unittest.TestCase):
    """One resolver for both texts of a job: its --build reads what the same text reads as a command
    (`jobs.walk` and the text floor; test_check_inputs' FOLDER_READS is the table), and `job_code`,
    the one per-job test, asks the job's whole scope."""

    def test_a_build_reads_what_its_text_reads_as_a_command(self) -> None:
        tool = campaign_module()
        for text, cwd, inputs, path, read in FOLDER_READS:
            with self.subTest(build=text, cwd=cwd, inputs=inputs, path=path):
                spec = {"cmd": "true", "build": text, "cwd": cwd, "inputs": inputs}
                self.assertEqual(tool.job_reads(tool.read_scope(spec))(path), read)

    def test_declared_inputs_replace_an_entered_folder_s_prose_in_the_code_test_too(self) -> None:
        tool = campaign_module()
        entered = {"cmd": "sh run.sh", "cwd": "docs/perf"}
        for path in ("docs/perf/n.md", "docs/a.txt"):  # in the folder it enters, and beside that folder
            self.assertTrue(tool.reuse.doc_path(path), path)
            self.assertTrue(tool.reuse.job_code(entered, ())(path), path)  # read: code to the job
            self.assertFalse(tool.reuse.job_code({**entered, "inputs": ["src/**"]}, ())(path), path)
        self.assertTrue(tool.reuse.job_code({**entered, "inputs": ["src/**"]}, ())("docs/perf/run.sh"))  # named


class JobFreeDocs(CampaignCase):
    """Design D1: documentation is job-free (`doc_path` takes no command), and `job_code` is the one
    per-job test: a doc a job reads through its --build or --inputs is code to it, and the quest's own
    changes (`own_code`) keep it for the carry to ask."""

    def test_d1_a_doc_read_through_build_or_inputs_is_code_to_its_job(self) -> None:
        tool = campaign_module()
        self.assertEqual(list(inspect.signature(tool.reuse.doc_path).parameters), ["path", "tested"])
        base = self.git(self.home, "rev-parse", "HEAD")
        self.git(self.home, "checkout", "-q", "-b", "quest")
        head = self.commit(self.home, {"docs/intro.md": "intro\n", "notes/a.md": "a\n", "app.py": "print(2)\n"})
        jobs = {
            "docs/intro.md": {"cmd": "test -s build/x", "build": "cat docs/intro.md > build/x", "level": "light"},
            "notes/a.md": {"cmd": "sh t.sh", "inputs": ["notes/**"], "level": "light"},
        }
        with mock.patch.dict(os.environ, self.env, clear=True):
            own = tool.reuse.own_code(self.home, base, head)
            for doc, spec in jobs.items():
                self.assertTrue(tool.reuse.doc_path(doc), doc)  # documentation, job-free
                self.assertTrue(tool.reuse.job_code(spec, ())(doc), doc)  # yet code to the job that reads it
                self.assertIn(doc, own)
                self.assertFalse(tool.reuse.job_code({"cmd": "sh t.sh"}, ())(doc), doc)  # not to another
            self.assertEqual(sorted(own), ["app.py", "docs/intro.md", "notes/a.md"])


class ScratchIsCode(CampaignCase):
    """Review F3: outside a mutant, `.scratch/` is code to `doc_path`: a tree walker (`ruff check .`)
    reads it, so CI's run before a commit adding `.scratch/p.py` never speaks for it."""

    def test_f3_ci_does_not_carry_across_committed_scratch_code(self) -> None:
        origin = self.root / "origin.git"
        self.git(self.root, "init", "-q", "--bare", "-b", "main", str(origin))
        self.git(self.home, "remote", "add", "origin", str(origin))
        base = self.git(self.home, "rev-parse", "HEAD")
        docs = self.commit(self.home, {"README.md": "app, documented\n"})
        (self.home / ".scratch/q").mkdir(parents=True)
        (self.home / ".scratch/q/p.py").write_text("import os\n")
        self.git(self.home, "add", "-f", ".scratch/q/p.py")
        probe = self.commit(self.home, {}, "a scratch probe")
        self.git(self.home, "push", "-q", "origin", "main")
        tool = campaign_module()
        with mock.patch.dict(os.environ, self.env, clear=True):
            self.assertFalse(tool.reuse.doc_path(".scratch/q/p.py"))
            self.assertEqual(tool.ci.ci_candidates(self.home, docs)[:2], [docs, base])  # docs carry
            self.assertEqual(tool.ci.ci_candidates(self.home, probe), [probe])


if __name__ == "__main__":
    unittest.main()
