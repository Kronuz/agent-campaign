"""The slot's one rule (`jobs.runs_on`, `jobs.held`): a stamp per build directory, measured at each
writer's end (the slot's source tree, and whether the build tool has work left); a job runs when each
directory it runs on is stamped complete at its code. One test per criterion of the slot-truth quest,
each from a lead's report, and one per blocking finding of its first review (the stamp model is in
the slot-truth journal)."""

from __future__ import annotations

import os
from typing import Any
from unittest import mock

import harness  # noqa: F401  # first: it puts the tools' directory on sys.path
from harness import CampaignCase, Result, campaign_module
from test_slot_stamp import CHECK, NINJA, build, read

# a build the grammar cannot read: it makes the directory it is given, as a CMake build would
SCRIPT = '#!/bin/sh\nninja -C "$@" && : > "$1/CMakeCache.txt"\n'
# reaches build/check through a variable: its text names no build directory
HIDDEN = 'd=bui; "${d}ld/check"'


class Truth(CampaignCase):
    """Real jobs in a real slot `s`, at three commits of different code: C (with the build script), C2
    and C3. The stub ninja writes the checkout's commit into D/out.txt and D/check, which passes only
    on its own commit's outputs."""

    def setUp(self) -> None:
        super().setUp()
        for name, text in {"ninja": NINJA, "check": CHECK}.items():
            (self.root / "bin" / name).write_text(text)
            (self.root / "bin" / name).chmod(0o755)
        (self.home / "tools").mkdir()
        (self.home / "tools" / "build.sh").write_text(SCRIPT)
        self.c = self.commit(self.home, {"tools/build.sh": SCRIPT}, "the build script")
        self.c2 = self.commit(self.home, {"app.py": "print(2)\n"}, "other code")
        self.c3 = self.commit(self.home, {"app.py": "print(3)\n"}, "a third code")
        self.slot = self.root / "jobs" / "slots" / "s"

    def try_in(self, commit: str, cmd: str, *args: str) -> Result:
        return self.run_cli(self.home, "job", "submit", "--slot", "s", "--commit", commit, *args, "--", cmd)

    def run_in(self, commit: str, cmd: str, *args: str) -> str:
        r = self.try_in(commit, cmd, *args, "--sync")
        jid = r.out.split()[0] if r.out.split() else ""
        self.assertTrue((self.root / "jobs" / jid / "spec.json").exists(), r.text)
        return jid

    def log(self, jid: str) -> str:
        return (self.root / "jobs" / jid / "a1" / "log").read_text()

    def passed(self, jid: str) -> str:
        self.assertEqual(self.job(jid)["state"], "done", f"{self.job(jid).get('note')}\n{self.log(jid)}")
        return jid

    def built(self, commit: str, d: str = "build") -> str:
        return self.passed(self.run_in(commit, f"true {d} at {commit[:7]}", *build(d), "--force"))

    def tool(self) -> Any:
        """The campaign tool in this process, reading this test's job store."""
        patch = mock.patch.dict(os.environ, self.env, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        return campaign_module()

    def raced(self, jid: str) -> str:
        tool = self.tool()
        return str(tool.raced(tool.load_job(self.root / "jobs" / jid)))

    def lines(self) -> list[Any]:
        return list(self.tool().stamp_lines("s"))

    def test_a1_a_directorys_stamp_survives_other_directories_commits_and_env(self) -> None:
        """B builds `build` at C. A second --build into build-tsan --after B (msg-701, 706), a job at
        C2 that writes no build directory (msg-700), and one at C with another --env (msg-705) each
        leave `build` stamped at C by B: B's dependent that names no directory, and a plain reader, run."""
        b = self.built(self.c)
        tsan = "mkdir -p run && cd run && ../build-tsan/check"  # run from another directory: an unknown program
        self.passed(self.run_in(self.c, tsan, "--build", "ninja -C build-tsan one_target", "--after", b))
        self.passed(self.run_in(self.c2, "true at other code"))
        self.passed(self.run_in(self.c, "true another env", "--env", "CH=1"))
        stamp = {d: (x.job, x.code) for x in self.lines() for d in x.builds}
        self.assertEqual(stamp["build"][0], b)
        self.passed(self.run_in(self.c, HIDDEN, "--after", b))  # msg-695: the stamp equals its chain's
        self.passed(self.run_in(self.c, read()))
        other = self.built(self.c2)  # the truth still refuses: `build` is rebuilt at other code
        r = self.try_in(self.c, f"{HIDDEN}; true again", "--after", b)
        self.assertIn(f"slot moved: built at {self.c[:12]} by {b}; {other} at {self.c2[:12]} ran since", r.text)

    def test_a2_a_jobs_own_build_is_its_own(self) -> None:
        """A --build given as a script stamps the directory it made, so its own command and a later
        reader run (msg-702); a command's own inline build is no read of its directory, in text the
        recogniser cannot split too, and a comment line names none (msg-677, 689); and a write found
        before a job's own build of the directory is no race of that job (msg-712)."""
        script = ("--build", "sh tools/build.sh build-probe")
        j = self.passed(self.run_in(self.c, read("build-probe"), *script))
        mine = next(x for x in self.lines() if x.job == j)
        self.assertIn("build-probe", mine.builds)
        self.assertTrue((self.slot / "build-probe" / "CMakeCache.txt").exists())
        self.passed(self.run_in(self.c, f"{read('build-probe')}; true later"))
        dirs = self.tool().job_dirs
        loop = 'cmake -S . -B build && cmake --build build -j4 && for t in a b; do ctest --test-dir build -R "^$t\\$"; echo $((1+1)); done'
        for cmd in (
            loop,
            f"# a Release build runs the tests of build-old\nninja -C build-asan && {read('build-asan')}",
        ):
            found = dirs({"cmd": cmd, "build": "", "cwd": ""})
            self.assertFalse(found.reads, cmd)
            self.assertTrue(found.writes & {"build", "build-asan"}, cmd)
        self.passed(
            self.run_in(self.c, f"# a Release build runs build-old\nninja -C build-asan && {read('build-asan')}")
        )
        b = self.built(self.c)
        (self.slot / "build-probe" / "w").write_text("written while no job held the slot\n")
        j2 = self.passed(self.run_in(self.c2, "true measure", *script, "--after", b))
        outside = [x for x in self.lines() if x.job == f"outside-{j2}"]
        self.assertEqual([set(x.writes) for x in outside], [{"build-probe"}], self.lines())
        self.assertEqual(self.raced(j2), "")

    def test_a3_a_build_at_older_code_is_no_race_anchor_for_jobs_at_new_code(self) -> None:
        """B built at C and stands for C2's jobs (msg-713: a reused slot build). A sibling at C2 between
        B and J, at J's own code, does not race J; a job at a third code between them still does."""
        b = self.passed(self.run_in(self.c, "true the build"))
        sibling = self.passed(self.run_in(self.c2, "true a sibling"))
        j = self.passed(self.run_in(self.c2, "true the check", "--after", b))
        self.assertEqual([x.job for x in self.lines()], [b, sibling, j])
        self.assertEqual(self.raced(j), "")
        other = self.passed(self.run_in(self.c3, "true at a third code"))
        j2 = self.passed(self.run_in(self.c2, "true the check again", "--after", b))
        self.assertIn(f"{other} at {self.c3[:12]} ran in slot s after {b}", self.raced(j2))

    def test_a4_a_run_on_declared_outside_inputs_is_not_raced_by_slot_writes(self) -> None:
        """J reads only a binary copied out of the slot, declared with --inputs (msg-674): a build at
        other code between its --after build and its start neither refuses nor races it. Undeclared,
        the same job runs on its chain's `build`, which no longer holds its code."""
        tool = self.root / "bins" / self.c[:12] / "measure"
        tool.parent.mkdir(parents=True)
        tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o755)
        b = self.built(self.c)
        other = self.built(self.c3)
        j = self.passed(self.run_in(self.c, f"{tool} 3 runs", "--inputs", str(tool), "--after", b))
        self.assertEqual(self.raced(j), "")
        r = self.try_in(self.c, f"{tool} 3 runs", "--after", b)
        self.assertIn(f"slot moved: built at {self.c[:12]} by {b}; {other} at {self.c3[:12]} ran since", r.text)
        r = self.try_in(self.c, f"{tool} 3 runs", "--inputs", str(self.slot / "build" / "check"))
        self.assertIn("outside every slot", r.text)

    def test_a5_submit_refuses_what_claim_would_refuse(self) -> None:
        """msg-689: a reader at C2 of `build`, stamped at C, is refused at submit with the reason claim
        gives, and nothing is queued, a pending job at its code that writes another directory or not;
        the same reader with its own inline build is queued, and so is the plain one --after a pending
        job at its code, or while one that may build `build` is pending in the slot."""
        b = self.built(self.c)
        before = sorted(x.name for x in (self.root / "jobs").iterdir() if not x.name.startswith("."))
        r = self.try_in(self.c2, read())
        self.assertNotEqual(r.code, 0, r.text)
        self.assertIn("not queued", r.text)
        self.assertEqual(sorted(x.name for x in (self.root / "jobs").iterdir() if not x.name.startswith(".")), before)
        claimed = self.job(self.run_in(self.c2, f"{read()}; true claimed"))  # --sync: claimed at once
        self.assertEqual((claimed["state"], claimed["exit"]), ("failed", 125))
        self.assertIn(f"build directory build in slot s is stamped at {self.c[:12]} by {b}", claimed["note"])
        self.assertIn(claimed["note"], r.text)
        elsewhere = self.try_in(self.c2, f"ninja -C build-y && {read('build-y')}")
        self.assertEqual(elsewhere.code, 0, elsewhere.text)
        still = self.try_in(self.c2, f"{read()}; true still")  # a pending job at its code that writes another directory
        self.assertIn("not queued", still.text)
        after = self.try_in(self.c2, f"{read()}; true after it", "--after", elsewhere.out.split()[0])
        self.assertEqual(after.code, 0, after.text)  # it waits for that job: claim decides once it ran
        inline = self.try_in(self.c2, f"ninja -C build && {read()}")
        self.assertEqual(inline.code, 0, inline.text)
        pending = self.try_in(self.c2, read())  # the inline build at its code is queued: it may build `build`
        self.assertEqual(pending.code, 0, pending.text)

    def test_f1_a_same_code_job_that_rewrote_the_directory_moves_it(self) -> None:
        """Record 261221-175400-371a8a: a probe at B's own commit patches a source, rebuilds `build` and
        restores the source. The directory's stamp is the probe's, incomplete, so B's dependent does not
        run on the probe's binaries; a probe that leaves the patch stamps a patched tree, no job's code."""
        b = self.built(self.c)
        patch = "echo '# probe' >> tools/build.sh && ninja -C build"
        probe = self.passed(self.run_in(self.c, f"{patch} && git checkout tools/build.sh"))
        r = self.try_in(self.c, f"{HIDDEN}; true after the probe", "--after", b)
        at = self.c[:12]
        self.assertIn(f"slot moved: built at {at} by {b}; {probe} at {at} ran since", r.text)
        self.assertIn(f"build directory build in slot s is stamped at {at} by {probe}, incomplete", r.text)
        b2 = self.built(self.c)
        self.passed(self.run_in(self.c, f"{HIDDEN}; true on the rebuild", "--after", b2))
        left = self.passed(self.run_in(self.c, patch))
        r = self.try_in(self.c, f"{HIDDEN}; true after the patch", "--after", b2)
        self.assertIn(f"is stamped at {at} (patched) by {left}, complete", r.text)

    def test_f2_a_one_target_build_of_a_chains_directory_still_runs_on_it(self) -> None:
        """B built `build` at C and a job at C2 rebuilt it. J at C --after B, which rebuilds one target
        and runs the rest, runs on `build`: refused. With no chain for the directory, a one-target
        build runs on what it built (record 261221-221502-f2c54c) and leaves the stamp incomplete."""
        b = self.built(self.c)
        other = self.built(self.c2)
        r = self.try_in(self.c, f"ninja -C build one_target && {read()}", "--after", b)
        self.assertIn(f"slot moved: built at {self.c[:12]} by {b}; {other} at {self.c2[:12]} ran since", r.text)
        own = self.passed(self.run_in(self.c, f"ninja -C build-asan one_target && {read('build-asan')}"))
        r = self.try_in(self.c, f"{read('build-asan')}; true a later reader")
        self.assertIn(f"build directory build-asan in slot s is stamped at {self.c[:12]} by {own}, incomplete", r.text)

    def test_f3_a_script_build_that_left_work_is_a_write(self) -> None:
        """`build` is whole at C2. A script --build at C that builds one target leaves work: the
        directory is not the job's own build, so its reader is refused, and so is a later one."""
        self.built(self.c2)
        jid = self.run_in(self.c, read(), "--build", "sh tools/build.sh build one_target")
        j = self.job(jid)
        self.assertEqual((j["state"], j["exit"]), ("failed", 125), self.log(jid))
        stamp = f"build directory build in slot s is stamped at {self.c[:12]} by {jid}, incomplete"
        self.assertIn(stamp, j["note"])
        r = self.try_in(self.c, f"{read()}; true a later reader")
        self.assertIn(stamp, r.text)

    def test_f4_declared_outside_inputs_remove_no_named_directory(self) -> None:
        """The A/B shape of 261224-065711-10eeff: --inputs names the base binary outside the slot, and
        the command also names `build`, rebuilt at other code since its chain's build: refused."""
        tool = self.root / "bins" / self.c[:12] / "measure"
        tool.parent.mkdir(parents=True)
        tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o755)
        b = self.built(self.c)
        other = self.built(self.c3)
        r = self.try_in(self.c, f"{tool} 3 runs {read()}", "--inputs", str(tool), "--after", b)
        self.assertIn(f"slot moved: built at {self.c[:12]} by {b}; {other} at {self.c3[:12]} ran since", r.text)

    def test_d1_claim_and_the_race_reading_agree_on_a_docs_apart_writer(self) -> None:
        """A job at code a doc apart rebuilds `build` whole between B and its dependent J: claim runs J
        (the same code), and the race reading, the same predicate in hindsight, does not void it."""
        docs = self.commit(self.home, {"README.md": "app, documented\n"}, "docs only")
        b = self.built(self.c3)
        self.built(docs)
        j = self.passed(self.run_in(self.c3, "true the reader", "--after", b))
        self.assertEqual(self.raced(j), "")

    def test_d2_one_refusal_gives_each_directorys_verdict_and_remedy(self) -> None:
        """J reads `build`, moved since its chain built it, and build-x, never built: one refusal names
        both, each with the remedy of its kind."""
        b = self.built(self.c)
        other = self.built(self.c2)
        r = self.try_in(self.c, f"{read()} && {read('build-x')}", "--after", b)
        self.assertIn(f"slot moved: built at {self.c[:12]} by {b}; {other} at {self.c2[:12]} ran since", r.text)
        self.assertIn("build directory build-x in slot s was never built there", r.text)
        self.assertIn("run that build again and submit this job --after the new one", r.text)
        self.assertIn("submit it again with a --build", r.text)

    def test_d3_submit_checks_exactly_the_jobs_it_would_queue(self) -> None:
        """A done twin ran after B1. The same command after B2, `build` moved since, is another job
        (`reuse.other_build`): submit asks its own reuse decision, finds none, and refuses it."""
        b1 = self.built(self.c)
        self.passed(self.run_in(self.c, f"{HIDDEN}; true the twin", "--after", b1))
        b2 = self.built(self.c)
        other = self.built(self.c2)
        r = self.try_in(self.c, f"{HIDDEN}; true the twin", "--after", b2)
        self.assertIn(f"slot moved: built at {self.c[:12]} by {b2}; {other} at {self.c2[:12]} ran since", r.text)
        self.assertIn("not queued", r.text)
