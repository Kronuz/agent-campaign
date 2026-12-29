"""The slot's one rule (`jobs.runs_on`, `runner.refusal`, `jobs.bearing`): a stamp per build directory,
written from what a job's own steps changed; a dependent runs when each directory it runs on holds its
code. One test per criterion of the slot-truth quest, each from a lead's report (the stamp model is in
the slot-truth journal)."""

from __future__ import annotations

import os
from typing import Any
from unittest import mock

import harness  # noqa: F401  # first: it puts the tools' directory on sys.path
from harness import CampaignCase, Result, campaign_module
from test_slot_stamp import CHECK, NINJA, build, read

# a build the grammar cannot read: it makes the directory it is given, as a CMake build would
SCRIPT = '#!/bin/sh\nninja -C "$1" && : > "$1/CMakeCache.txt"\n'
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
        gives, and nothing is queued; the same reader with its own inline build is queued, and so is
        the plain one while a job at its code is pending in the slot."""
        b = self.built(self.c)
        before = sorted(x.name for x in (self.root / "jobs").iterdir())
        r = self.try_in(self.c2, read())
        self.assertNotEqual(r.code, 0, r.text)
        self.assertIn("not queued", r.text)
        self.assertEqual(sorted(x.name for x in (self.root / "jobs").iterdir()), before)
        claimed = self.job(self.run_in(self.c2, f"{read()}; true claimed"))  # --sync: claimed at once
        self.assertEqual((claimed["state"], claimed["exit"]), ("failed", 125))
        self.assertIn(f"build directory build in slot s is stamped at {self.c[:12]} by {b}", claimed["note"])
        self.assertIn(claimed["note"], r.text)
        inline = self.try_in(self.c2, f"ninja -C build && {read()}")
        self.assertEqual(inline.code, 0, inline.text)
        pending = self.try_in(self.c2, read())  # the inline build at its code is queued: it may build `build`
        self.assertEqual(pending.code, 0, pending.text)
