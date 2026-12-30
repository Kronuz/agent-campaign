"""The slot's one rule (`jobs.runs_on`, `jobs.holds`, `jobs.mover`): a stamp per build directory, measured at each
writer's end (the slot's source tree, and whether the build tool has work left); a job runs when each
directory it runs on is stamped complete at its code. One test per criterion of the slot-truth quest,
each from a lead's report, and one per blocking finding of its first review (the stamp model is in
the slot-truth journal)."""

from __future__ import annotations

import importlib
import json
import os
import subprocess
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

    def test_a5_a_pending_build_answers_for_a_directory_it_has_yet_to_make(self) -> None:
        """CI run 52664674839: in a slot without `build`, a reader submitted while a job at its code
        that will build `build` holds the slot, the directory not yet made, is queued: claim reads the
        stamp when the reader runs, and it runs on that build. A reader at other code is refused, as
        with no job ahead."""
        go = self.root / "go"
        ahead = self.try_in(self.c2, f"while [ ! -e {go} ]; do sleep 0.1; done; ninja -C build")
        self.assertEqual(ahead.code, 0, ahead.text)
        r = self.try_in(self.c2, read())
        self.assertEqual(r.code, 0, r.text)
        other = self.try_in(self.c3, read())
        self.assertNotEqual(other.code, 0, other.text)
        self.assertIn("build directory build in slot s was never built there", other.text)
        self.assertFalse((self.slot / "build").exists(), "the build ran before its readers were submitted")
        go.touch()
        built, reader = (x.out.split()[0] for x in (ahead, r))
        self.run_cli(self.home, "wait", built, reader, "--timeout", "60")
        self.passed(built)
        self.assertIn(f"campaign: slot s stamped at {self.c2[:12]} by {built}", self.log(self.passed(reader)))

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
        """A job at code a doc apart, outside the chain, rebuilds `build` whole after B: B's dependent J
        that ran before it is no race, and the one after it is refused, by the one rule (`jobs.mover`):
        the same code is not the chain's build."""
        docs = self.commit(self.home, {"README.md": "app, documented\n"}, "docs only")
        b = self.built(self.c3)
        j = self.passed(self.run_in(self.c3, "true the reader", "--after", b))
        w = self.built(docs)
        self.assertEqual(self.raced(j), "")
        r = self.try_in(self.c3, "true the next reader", "--after", b)
        self.assertIn(f"slot moved: built at {self.c3[:12]} by {b}; {w} at {docs[:12]} ran since", r.text)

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

    def test_f6_a_same_code_job_outside_the_chain_moves_the_directory(self) -> None:
        """Round-2 F6 (record 261221-180638-ce5d28): a job at B's code, outside the reader's chain, sets
        other flags in `build` and builds it whole. `build` is complete at the reader's code, on another
        configuration: B's dependent is refused at submit and at claim. A reader that runs after no build
        of `build` names no configuration, and runs on the directory as stamped."""
        flags = "mkdir -p build && echo Release > build/flags && ninja -C build"
        b = self.passed(self.run_in(self.c, "true release", "--build", flags, "--force"))
        other = self.passed(self.run_in(self.c, "echo Asserts > build/flags && ninja -C build"))
        check = 'test "$(cat build/flags)" = Release'
        moved = f"slot moved: built at {self.c[:12]} by {b}; {other} at {self.c[:12]} ran since"
        r = self.try_in(self.c, check, "--after", b)
        self.assertIn(moved, r.text)
        self.assertIn("not queued", r.text)
        claimed = self.job(self.run_in(self.c, f"{check}; true claimed", "--after", b))
        self.assertEqual((claimed["state"], claimed["exit"]), ("failed", 125), claimed)
        self.assertIn(moved, claimed["note"])
        self.passed(self.run_in(self.c, read()))

    def test_f7_a_jobs_chain_is_the_closure_of_its_after_builds(self) -> None:
        """Round-3 F7 (record 261229-221128-b2193f): T runs after B, the build of `build`, on a command
        naming no directory, so it may write any and writes none. A reader after T runs on B's `build`:
        B is of its chain through T. A reader after a job that ran after no build is told no build of
        its chain left `build` complete, and to run after the one that did. The closure keeps F6: a
        same-code job outside it that rebuilds `build` moves it, at submit and at claim, and the
        refused reader's rerun at its code builds B and T again and passes; the stamp keeps B's line
        while the reader waits."""
        b = self.built(self.c)
        t = self.passed(self.run_in(self.c, HIDDEN, "--after", b))
        x = self.passed(self.run_in(self.c, f"{read()}; true x", "--after", t))
        jobs = importlib.import_module(self.tool().stamp_lines.__module__)
        stored = [jobs.load_job(self.root / "jobs" / j) for j in (b, t, x)]
        self.assertEqual(jobs.chained(stored[2]["spec"], "build"), {t, b})
        self.assertEqual(jobs.awaited("s", [*stored[:2], {**stored[2], "state": {"state": "queued"}}]), {t, b})
        lone = self.passed(self.run_in(self.c, f"{HIDDEN}; true lone"))
        r = self.try_in(self.c, read(), "--after", lone)
        self.assertIn(f"by {b}, complete, {jobs.UNCHAINED_WHY}", r.text)
        self.assertIn(f"not queued: submit it --after {b}, whose build of build it then runs on", r.text)
        other = self.passed(self.run_in(self.c, "echo Asserts > build/flags && ninja -C build"))
        moved = f"slot moved: built at {self.c[:12]} by {b}; {other} at {self.c[:12]} ran since"
        r = self.try_in(self.c, read(), "--after", t)
        self.assertIn(moved, r.text)
        self.assertIn("not queued", r.text)
        claimed = self.run_in(self.c, f"{read()}; true claimed", "--after", t)
        self.assertEqual((self.job(claimed)["state"], self.job(claimed)["exit"]), ("failed", 125), self.job(claimed))
        self.assertIn(moved, self.job(claimed)["note"])
        r = self.run_cli(self.home, "job", "rerun", claimed, "--commit", self.c)
        self.assertEqual(r.code, 0, r.text)
        self.assertIn(f"rerunning {t} too", r.out)
        self.assertIn(f"rerunning {b} too", r.out)
        again = r.out.strip().splitlines()[-1].split()[0].rstrip(":")
        self.run_cli(self.home, "wait", again, "--timeout", "60")
        self.passed(again)

    def test_r1_the_time_fallback_asks_the_same_mover(self) -> None:
        """Design R2-1: with the build's line gone from the stamp, the race reading asks `jobs.mover` of
        the runs between, by what they may write: a writer of `build` at code a doc apart is the same
        code, as at claim, and no race; one at other code is; one writing another directory is none."""
        docs = self.commit(self.home, {"README.md": "app, documented\n"}, "docs only")
        b = self.built(self.c3)
        j = self.passed(self.run_in(self.c3, read(), "--after", b))
        same, other, y = self.built(docs), self.built(self.c2), self.built(self.c2, "build-y")
        tool = self.tool()
        jobs = {x: tool.load_job(self.root / "jobs" / x) for x in (b, j, same, other, y)}
        ended, began = float(jobs[b]["state"]["ended"]), tool.slot_start(jobs[j]["state"])
        for x in (same, other, y):
            at = {"started": (ended + began) / 2}
            jobs[x]["state"] = {**jobs[x]["state"], **at, "build": {**jobs[x]["state"]["build"], **at}}
        self.assertEqual(tool.slot_races(jobs[j], jobs, []), [(b, [(other, tool.slot_code(jobs[other]["spec"]))])])

    def test_r2_every_verdicts_listed_remedy_makes_the_job_run(self) -> None:
        """The one remedy table (`jobs.REMEDIES`; design R2-2, R2-3): each kind of verdict, made on this
        slot's stamp, lists only remedies after which the predicate accepts the job, each applied here
        as the tool would record it. A Makefiles tree, which no build leaves complete, lists the job's
        own build alone, and its refusal names the directory and says so."""
        b = self.built(self.c)
        reader = self.passed(self.run_in(self.c, read(), "--after", b))
        failed, new, b2 = self.built(self.c), self.built(self.c), self.built(self.c2)
        state = self.root / "jobs" / failed / "state.json"
        data = json.loads(state.read_text())
        state.write_text(json.dumps({**data, "build": {**(data.get("build") or {}), "exit": 1}}))
        (self.slot / "build-make").mkdir()
        (self.slot / "build-make" / "Makefile").write_text("all: FORCE\n\t@true\nFORCE:\n")
        whole = self.tool()  # by module: the package has more than one Line
        tool = importlib.import_module(whole.stamp_lines.__module__)
        runner = importlib.import_module(whole.refused_again.__module__)
        base = tool.load_job(self.root / "jobs" / reader)["spec"]
        code, code2 = tool.slot_code(base), tool.slot_code(tool.load_job(self.root / "jobs" / b2)["spec"])
        none: frozenset[str] = frozenset()

        def line(job: str, d: str, done: bool = True, at: str = code) -> Any:
            return tool.Line(job, at, frozenset({d}), none, frozenset({d}) if done else none)

        def spec(d: str, *after: str) -> dict[str, Any]:
            return {**base, "cmd": "./unknown" if d == tool.ALL else f"{d}/check", "after": list(after)}

        def build(d: str) -> frozenset[str]:
            """A new build of D: what it leaves complete, as the stamp would record it."""
            if d == tool.ALL:
                return none
            if tool.build_tool("s", d) != tool.MAKE:
                subprocess.run(["ninja", "-C", d], cwd=self.slot, env=self.env, check=True)
            return frozenset({d}) if runner.complete(base, d) else none

        def apply(r: str, v: Any, s: dict[str, Any], lines: list[Any]) -> tuple[dict[str, Any], list[Any]]:
            """Job S and its slot's stamp after remedy R of verdict V."""
            if r == tool.BUILD:
                return {**s, "build": f"ninja -C {v.d}"}, lines
            if r == tool.ADOPT:
                return {**s, "after": [*s["after"], v.line.job]}, lines
            after = [new] if r == tool.RERUN else [*s["after"], new]  # the build again, or a new one
            writes = frozenset({"." if v.d == tool.ALL else v.d})
            return {**s, "after": after}, [*lines, tool.Line(new, code, writes, none, build(v.d))]

        rest = frozenset({"."})
        cases: list[
            tuple[str, str, dict[str, Any], list[Any]]
        ] = [  # the verdict's kind, its directory, the reader, its slot's stamp
            (tool.NEVER, "build-never", spec("build-never", b), [line(b, "build")]),
            (tool.INCOMPLETE, "build", spec("build", b), [line(b, "build", False)]),
            (tool.INCOMPLETE, "build-make", spec("build-make", b), [line(b, "build-make", False)]),
            (tool.OTHER, "build", spec("build", b2), [line(b2, "build", at=code2)]),
            (tool.UNCHAINED, "build", spec("build", new), [line(b, "build")]),
            (tool.LOST, "build", spec("build", "gone"), [line("gone", "build")]),
            (tool.FAILED, "build", spec("build", failed), [line(failed, "build")]),
            (tool.GONE, "build-gone", spec("build-gone", b), [line(b, "build-gone")]),
            (tool.MOVED, "build", spec("build", b), [line(b, "build"), line(reader, "build")]),
            (
                tool.MOVED,
                tool.ALL,
                spec(tool.ALL, b),
                [tool.Line(b, code, rest, none, none), tool.Line(b2, code2, rest, none, none)],
            ),
            (tool.UNSTAMPED, tool.ALL, spec(tool.ALL, b), []),
        ]
        for kind, d, s, lines in cases:
            with self.subTest(kind=kind, d=d):
                found = runner.refusal(s, lines)
                self.assertEqual([(v.kind, v.d) for v in found], [(kind, d)])
                listed = tool.remedies(found[0], tool.SUBMIT)
                self.assertTrue(listed)
                text = tool.refused(s, found, tool.SUBMIT)
                self.assertIn(
                    "the slot holds no stamp" if kind == tool.UNSTAMPED else "ran since" if d == tool.ALL else d, text
                )
                for r in listed:
                    self.assertEqual(runner.refusal(*apply(r, found[0], s, lines)), [], r)
                if d == "build-make":
                    self.assertEqual(listed, (tool.BUILD,))
                    self.assertIn("build directory build-make in slot s is stamped", text)
                    self.assertIn("a Makefiles tree", text)
                    self.assertIn("a --build that builds build-make whole", text)
                    self.assertNotIn("--after a new build", text)
                    still = runner.refusal(*apply(tool.AFTER, found[0], s, lines))  # why it is not listed
                    self.assertEqual([v.kind for v in still], [tool.INCOMPLETE])
        self.assertEqual({kind for kind, *_ in cases}, set(tool.REMEDIES))
        r = self.try_in(self.c, "build-make/check")  # the same at submit: no stamp line writes it
        self.assertIn("not queued", r.text)
        self.assertIn("a --build that builds build-make whole", r.text)
        self.assertNotIn("--after a new build", r.text)

    def test_r3_a_build_a_doc_apart_is_of_the_chain(self) -> None:
        """Design R3-1: a job naming no directory runs --after a build B at code a doc apart from its own,
        as reuse gives it after a docs commit. B is of its chain (`jobs.guards`, by `at_code`) as a build
        at its exact code is: it runs on B's outputs, and after a write at other code submit and claim
        refuse it. B building no directory (the whole slot), then B building `build`."""
        docs = self.commit(self.home, {"README.md": "app, documented\n"}, "docs only")
        at, other = self.c3[:12], self.c2[:12]
        b = self.passed(self.run_in(self.c3, "true the build"))
        self.passed(self.run_in(docs, "true the reader", "--after", b))
        k = self.passed(self.run_in(self.c2, "true at other code"))
        moved = f"slot moved: built at {at} by {b}; {k} at {other} ran since"
        r = self.try_in(docs, "true the next reader", "--after", b)
        self.assertIn(moved, r.text)
        self.assertIn("not queued", r.text)
        claimed = self.job(self.run_in(docs, "true the next reader, claimed", "--after", b))
        self.assertEqual((claimed["state"], claimed["exit"]), ("failed", 125), claimed)
        self.assertIn(moved, claimed["note"])
        b = self.built(self.c3)
        self.passed(self.run_in(docs, "true the reader of build", "--after", b))
        k = self.built(self.c2)
        moved = f"slot moved: built at {at} by {b}; {k} at {other} ran since"
        r = self.try_in(docs, "true the next reader of build", "--after", b)
        self.assertIn(moved, r.text)
        self.assertIn("not queued", r.text)
        claimed = self.job(self.run_in(docs, "true the next reader of build, claimed", "--after", b))
        self.assertEqual((claimed["state"], claimed["exit"]), ("failed", 125), claimed)
        self.assertIn(moved, claimed["note"])

    def test_a4_a_read_twin_that_declared_outside_inputs_stands_for_no_job_on_the_slot(self) -> None:
        """CI at 9597ed9 (Linux, where strace records a run's reads): J, which declared its inputs
        outside the slot, has a complete read set, so it is the read twin of the same command without
        --inputs. That job runs on its chain's `build`, which J never did: J does not stand for it,
        and it is refused as claim would refuse it."""
        binary = self.root / "bins" / self.c[:12] / "measure"
        binary.parent.mkdir(parents=True)
        binary.write_text("#!/bin/sh\nexit 0\n")
        binary.chmod(0o755)
        b = self.built(self.c)
        other = self.built(self.c3)
        j = self.passed(self.run_in(self.c, f"{binary} 3 runs", "--inputs", str(binary), "--after", b))
        tool = self.tool()
        tool.save_reads(tool.load_job(self.root / "jobs" / j), {"complete": True, "why": [], "reads": {}})
        r = self.try_in(self.c, f"{binary} 3 runs", "--after", b)
        self.assertNotIn(f"reused {j}", r.text)
        self.assertIn(f"slot moved: built at {self.c[:12]} by {b}; {other} at {self.c3[:12]} ran since", r.text)
