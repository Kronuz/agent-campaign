"""The slot's stamp per build directory: a job reads a directory only when its last writer built it at
the job's code and passed (`jobs.held`), a job writing only its own directory never moves another
chain's (`jobs.guards`, `jobs.read_stamp`), and an outsider writing the chain's directory still does.
The lifecycle table is in the slot-stamp journal."""

from __future__ import annotations

import os
import shutil
import unittest
from pathlib import Path
from typing import Any, Callable
from unittest import mock

import harness  # noqa: F401  # first: it puts the tools' directory on sys.path
from harness import CampaignCase, campaign_module

# A build: a --build whose stub ninja writes the checkout's commit into DIR/out.txt, and DIR/check.
# Without a target it builds DIR whole: `ninja -C DIR -n` then reports no work while the checkout's
# commit and uncommitted changes are those it built. A read: a test-only job running DIR/check, which
# records the job and checks DIR holds its own commit's outputs.
CHECK = '#!/bin/sh\necho "$JOB_ID" >> ran.txt && test "$(cat "${0%/check}/out.txt")" = "$JOB_COMMIT"\n'
NINJA = (
    '#!/bin/sh\n[ "$1" = -C ] || exit 0\nd=$2\nshift 2\nnow="$(git rev-parse HEAD) $(git diff HEAD | cksum)"\n'
    'if [ "$1" = -n ]; then\n  [ "$(cat "$d/built.txt" 2>/dev/null)" = "$now" ] && echo "ninja: no work to do."\n'
    "  exit 0\nfi\n"
    'mkdir -p "$d" && : >> "$d/build.ninja" && git rev-parse HEAD > "$d/out.txt" '
    '&& cp "${0%/ninja}/check" "$d/check" || exit 1\n'
    'case "$1" in "" | -*) echo "$now" > "$d/built.txt" ;; esac\n'
)


def stub_ninja(bin: Path) -> None:
    """The stub ninja above and the check it copies, installed in BIN."""
    for name, text in (("ninja", NINJA), ("check", CHECK)):
        (bin / name).write_text(text)
        (bin / name).chmod(0o755)


# a write into `build` reached through a variable: its text names no build directory
HIDDEN = 'd=bui; echo "$JOB_ID" >> "${d}ld/w"'


def build(d: str = "build", then: str = "") -> list[str]:
    return ["--build", f"ninja -C {d}{then}"]


def read(d: str = "build") -> str:
    return f"{d}/check"


Verdict = tuple[set[str], set[str], set[str], set[str]]


def v(writes: set[str], reads: set[str], builds: set[str] | None = None, creates: set[str] | None = None) -> Verdict:
    """A job's (writes, reads, builds, creates)."""
    return writes, reads, builds or set(), creates or set()


class Dirs(unittest.TestCase):
    """What a job's command and --build say it writes, reads and vouches for (`jobs.job_dirs`)."""

    def test_a1_every_form_seen_vouches_writes_or_reads_its_directory(self) -> None:
        """Each form from review rounds 1-4 (F1-F9), the design checks, msg-587, msg-589 and the store,
        with its verdict. Only a --build in the closed grammar vouches (`jobs.vouches`); a build verb
        elsewhere writes its directory and is no read of it; a line running a program the tool does not
        know writes every directory; a recognised mention reads; a bare argument is opaque."""
        module = campaign_module()
        B, X, N, A = "build", "build-x", "build-ninja", "*"
        cases: list[tuple[str, str, Verdict]] = [
            # the grammar: simple commands joined by && (one sh -c unwrapped, a redirection to a file)
            ("ctest --test-dir build", "ninja -C build", v({B}, set(), {B})),
            ("true", "make -C build -j4", v({B}, set(), {B})),
            ("true", "cmake --build build-ninja --target all -j4", v({N}, set(), {N})),
            (
                "true",
                "cmake -B build-ninja && cmake --build build-ninja --parallel 8 --config Release",
                v({N}, set(), {N}),
            ),
            ("true", "sh -c 'cmake --build build && ninja -C build-x -k 0'", v({B, X}, set(), {B, X})),
            ("true", "cmake --build build > build.log 2>&1", v({B}, set(), {B})),
            ("true", "mkdir -p build_log && ninja -C build", v({B}, {"build_log"}, {B}, {"build_log"})),
            ("true", "ninja -C build && make -C build-x clean", v({B, X}, set(), {B})),
            ("ctest --test-dir build", "./build.sh && ninja -C build", v({B, A}, set())),
            # F7: a verb that may not run; F9: a failure the step's exit hides; other operators
            ("ctest --test-dir build", "[ -d build ] || ninja -C build", v({B}, set())),
            ("ctest --test-dir build", "test -d build || cmake --build build && ctest --test-dir build", v({B}, set())),
            ("ctest --test-dir build", "false && ninja -C build; true", v({B}, set())),
            ("ctest --test-dir build", "cat > s.sh <<EOF\nninja -C build\nEOF\nsh s.sh", v({B, A}, set())),
            ("true", "cmake --build build 2>&1 | tail -5", v({B}, set())),
            ("true", "ninja -C build || true", v({B}, set())),
            ("true", "ninja -C build &", v({B}, set())),
            ("true", "(ninja -C build)", v({B}, set())),
            ("true", "ninja -C build\nninja -C build-x", v({B, X}, set())),
            ("true", "cmake --build build -j$(nproc)", v({B, A}, set())),
            ("true", 'cmake --build "$B"', v({A}, set())),
            ("true", 'cmake -B build -DDEPS="$PWD/.deps" && cmake --build build', v({B}, set(), {B})),
            ("true", 'cmake --build build --target "$T"', v({B, A}, set())),
            ("true", "$CD x && cmake --build build", v({B, A}, set())),
            # F8 and D1: a mode, option or target that builds nothing; another verb or word order
            ("ctest --test-dir build", "cmake --build build -- -n", v({B}, set())),
            ("true", "ninja -C build -tcompdb > c.json", v({B}, set())),
            ("true", "make -C build -q", v({B}, set())),
            ("true", "make -C build -kn", v({B}, set())),
            ("true", "make -C build -v", v({B}, set())),
            ("true", "ninja -C build --version", v({B}, set())),
            ("true", "cmake --build build --target help", v({B}, set())),
            ("true", "ninja -C build test", v({B}, set())),
            ("true", "cmake --build build --target=install", v({B}, set())),
            ("true", "meson compile -C build", v({B}, set())),
            ("true", "make -j4 -C build", v({B}, set())),
            ("true", "nice -n 19 env CC=cc ninja -C build", v({B}, set())),
            # F1-F6: a cd before a verb leaves its directory unknown
            ("true", "cd build && ninja", v({A}, {B})),
            ("true", "cd x && cmake --build build", v({A}, {B})),
            ("true", "cmake --build build && cd build && ctest", v({B}, set(), {B})),
            ("true", "exit 0 && cmake --build build", v({B}, set())),
            ("true", "trap 'exit 0' EXIT && cmake --build build", v({B, A}, set())),
            ("true", "set -n && ninja -C build", v({B}, set())),
            ("true", "PATH=/fake && ninja -C build", v({B}, set())),
            ("true", "make -C build MAKEFLAGS=-n", v({B}, set())),
            # a command never vouches: its build verb writes the directory and is no read of it
            ("ninja -C build", "", v({B}, set())),
            ("ninja -C build && ctest --test-dir build", "", v({B}, set())),
            ("cmake --build build-ninja --target x_test -j4", "", v({N}, set())),
            ("cd build && ninja", "", v({A}, {B})),
            ("cd build && ninja -C ../build-x", "", v({A}, {B, X})),
            ("(cd build && ninja) && ctest --test-dir build", "", v({A}, {B})),
            ("ninja -C build-x && cd build && ./run_tests", "", v({X, A}, {B})),
            # msg-589: a configure writes D and vouches for none; it creates D in a slot without it
            ("cmake -S . -B build", "", v({B}, set(), set(), {B})),
            ("cmake -B build -S . && ctest --test-dir build", "", v({B}, {B}, set(), {B})),
            ("cd build && cmake ..", "", v({A}, {B})),
            # silence: only known programs leave the directories they do not name unwritten
            ("./build.sh && ctest --test-dir build-asan", "", v({A}, {"build-asan"})),
            ("rsync -a build-x/ build", "", v({A}, {X})),
            ("bash scripts/rebuild_all.sh && build-x/bin/t", "", v({A}, {X})),
            ("cp -r build-x/ build", "", v({A}, {X})),
            ("tar -C build -xf objs.tar && ctest --test-dir build", "", v({A}, {B})),
            ("git -C build-x log && ctest --test-dir build-x", "", v({A}, {X})),
            ('test "$(cat build/out.txt)" = x && build/bin/t', "", v({A}, {B})),
            ('echo "$(./gen)" && ctest --test-dir build', "", v({A}, {B})),
            ("x=`./gen` && ctest --test-dir build", "", v({A}, {B})),
            ("for i in 1 2; do ctest --test-dir build || exit 1; done", "", v(set(), {B})),
            ("if true; then ./run; fi && ctest --test-dir build", "", v({A}, {B})),
            ("ctest --test-dir build", "./build.sh", v({A}, {B})),
            ("make lint && ctest --test-dir build", "", v({A}, {B})),
            ("true", "make > build/log", v({A}, {B})),
            # reads: a recognised mention; a bare argument of another program is opaque (msg-587, N7)
            ("ctest --test-dir build", "", v(set(), {B})),
            ("ctest --test-dir=build-x", "", v(set(), {X})),
            ("cd build && ctest", "", v(set(), {B})),
            ("echo $PWD/build/bin ../build-x", "", v({A}, {B, X})),
            ("mkdir -p build && echo built > build/out", "", v(set(), {B}, set(), {B})),
            ("cat build/out", "mkdir -p build && echo built > build/out", v(set(), {B}, set(), {B})),
            ("ninja -C build-x > build/x.log", "", v({X}, {B})),
            ("cc -o build/x x.c && build/x >> build_log/out", "", v({A}, {B, "build_log"})),
            ("bench/eager_open/ab.sh build .scratch/eo", "", v({A}, set())),
            ("npm run build", "", v({A}, set())),
            ("bench/quick/ab.sh out ./build-msm/engine", "bench/ab.sh build .", v({A}, {"build-msm"})),
            ("build-ptsan/p", "bash test/ingest.sh x build-ptsan tsan", v({A}, {"build-ptsan"})),
            # a job naming no directory, N8's log file, unparsed text
            ("python3 tests/run.py -j 4", "", v({A}, set())),
            ("ninja", "", v({A}, set())),
            ("ctest -j4 > build-asan.log 2>&1", "", v({A}, set())),
            ('echo "unterminated build/x', "", v({A}, {B})),
            ("ctest --test-dir build", "ninja -C build 'oops", v({B, A}, set())),
            ("ctest --test-dir build-x 'oops", "ninja -C build", v({B, A}, {X}, {B})),
        ]
        for cmd, step, want in cases:
            got = module.job_dirs({"cmd": cmd, "build": step})
            self.assertEqual(tuple(got), tuple(frozenset(x) for x in want), (cmd, step))
        self.assertEqual(module.job_dirs({"cmd": "ctest --test-dir build", "cwd": "sub"}).reads, {"sub/build"})

    def test_a1_every_adversarial_form_vouches_none_or_writes_all(self) -> None:
        """Review round 5's probes (F10-F12) and N16, N18, N20, each row named by the rule that closes
        it: what the recogniser does not fully understand vouches for none (--build) and writes every
        directory (command). A mutant loosening one rule fails that rule's rows."""
        module = campaign_module()
        B, X, A = "build", "build-x", "*"
        cases: list[tuple[str, str, str, Verdict]] = [
            # lexer (F10): operators only from unquoted text, no comments, opaque words
            ("lexer", "true", 'true "&&" ninja -C build', v(set(), {B})),
            ("lexer", "true", "echo \\&\\& ninja -C build", v({A}, {B})),
            ("lexer", "true", "ninja -C build all#;true", v({B, A}, set())),
            ("lexer", "true", "ninja -C build ';' x", v({B}, set())),
            ("lexer", "ctest --test-dir build x#;./rebuild.sh", "", v({A}, {B})),
            ("lexer", "echo done#; ./scripts/rebuild_all.sh", "", v({A}, set())),
            ("lexer", "ctest --test-dir build # && ninja -C build", "", v({A}, {B})),
            ("lexer", "ctest --test-dir build-x", "ninja -C build -j$J", v({B, A}, {X})),
            ("lexer", "ctest --test-dir build-x", "ninja -C build && ls build-*", v({B, A}, {X})),
            ("lexer", "true", "sh -c 'ninja -C build'", v({B}, set(), {B})),
            ("lexer", "true", 'cmake -B build -DX="$PWD/x" && ninja -C build', v({B}, set(), {B})),
            ("lexer", "true", "cmake -B build -DX=$PWD/x && ninja -C build", v({B, A}, set(), set(), {B})),
            # preceding programs (F11): only a configure, mkdir or build verb precedes a vouching build
            ("preceding", "true", "builtin cd sub && ninja -C build", v({B, A}, set())),
            ("preceding", "true", "declare -x MAKEFLAGS=-n && make -C build", v({B, A}, set())),
            ("preceding", "true", "typeset -x MAKEFLAGS=-n && make -C build", v({B, A}, set())),
            ("preceding", "true", "printf -v PATH %s /x && ninja -C build", v({B}, set())),
            ("preceding", "true", "cmake -B build && mkdir -p build/x && ninja -C build", v({B}, set(), {B})),
            # paths (F12, N20): a path with `..` is no build directory's
            ("paths", "./build/../scripts/rebuild_all.sh", "", v({A}, set())),
            ("paths", "build-x/link/../bin/t", "", v({A}, set())),
            ("paths", "true", "ninja -C build/../build-x", v({A}, {B})),
            ("paths", "build-x/bin/t", "", v(set(), {X})),
            ("paths", "build-aux/regen.sh", "", v(set(), {"build-aux"})),  # N17: a named limit
            # targets (N16): only `all` vouches
            ("targets", "true", "cmake --build build --target edit_cache", v({B}, set())),
            ("targets", "true", "cmake --build build --target x_test", v({B}, set())),
            ("targets", "true", "ninja -C build x_test", v({B}, set())),
            ("targets", "true", "ninja -C build -j 8 all 2>&1", v({B}, set(), {B})),
            # ctest (N18): only its options that run tests
            ("ctest", "ctest --test-dir build --build-and-test src build-x --build-generator Ninja", "", v({A}, {B})),
            ("ctest", "ctest --test-dir build -S x.cmake", "", v({A}, {B})),
            ("ctest", "ctest --test-dir build -j4 -R x --output-on-failure", "", v(set(), {B})),
            ("ctest", "ninja -C build -C build-x", "", v({B}, {X})),  # N19: the read is checked
        ]
        for rule, cmd, step, want in cases:
            with self.subTest(rule=rule, cmd=cmd, step=step):
                got = module.job_dirs({"cmd": cmd, "build": step})
                self.assertEqual(tuple(got), tuple(frozenset(x) for x in want))


class Order(unittest.TestCase):
    """The worker's first tier: the dependents of the latest build of each directory in a slot."""

    def test_a2_a_later_build_of_another_directory_keeps_the_chains_dependents_first(self) -> None:
        """msg-325's queue: B1 built `build` at C, then a mutant B2 built build-mutant-1 at M. B1's
        dependent D1 stays first, ahead of a shorter outsider O writing `build` that would move it; a
        later build of `build`, or of every directory, takes the place."""
        module = campaign_module()

        def j(
            jid: str, cmd: str, commit: str, state: str, *, started: float = 0, after: str = "", minutes: int = 30
        ) -> dict[str, Any]:
            spec = {"slot": "s", "cmd": cmd, "commit": commit, "repo": "", "cwd": "", "after": [after] if after else []}
            return {
                "id": jid,
                "spec": {**spec, "minutes": minutes, "submitted": 10},
                "state": {"state": state, "started": started},
            }

        chain = [
            j("b1", "ninja -C build", "C", "done", started=1),
            j("b2", "ninja -C build-mutant-1", "M", "done", started=2),
            j("d1", "ctest --test-dir build", "C", "queued", after="b1"),
            j("d2", "ctest --test-dir build-mutant-1", "M", "queued", after="b2"),
            j("o", "ninja -C build", "X", "queued", minutes=5),
        ]
        later: dict[str, tuple[list[dict[str, Any]], set[str]]] = {
            "": ([], {"d1", "d2"}),
            "of build": (
                [
                    j("b3", "ninja -C build", "Y", "done", started=3),
                    j("d3", "ctest --test-dir build", "Y", "queued", after="b3"),
                ],
                {"d2", "d3"},
            ),
            "of every directory": (
                [j("b3", "make -j4", "Y", "done", started=3), j("d3", "true d3", "Y", "queued", after="b3")],
                {"d3"},
            ),
        }
        for name, (extra, first) in later.items():
            with self.subTest(later=name):
                jobs = chain + extra
                self.assertEqual(module.slot_dependents(jobs), first)
                queued = [x for x in jobs if x["state"]["state"] == "queued"]
                order = [x["id"] for x in module.queue_order(queued, set(), first=first)]
                self.assertEqual(order.index("d1") < order.index("o"), "d1" in first, order)


def module_keep() -> int:
    return int(campaign_module().STAMP_KEEP)


class Stamp(CampaignCase):
    """Real jobs in a real slot `s`."""

    def setUp(self) -> None:
        super().setUp()
        stub_ninja(self.root / "bin")
        self.c = self.git(self.home, "rev-parse", "HEAD")
        self.docs = self.commit(self.home, {"README.md": "app, documented\n"}, "docs only")
        self.c2 = self.commit(self.home, {"app.py": "print(2)\n"}, "the mutant")
        self.slot = self.root / "jobs" / "slots" / "s"

    def run_in(self, commit: str, cmd: str, *args: str) -> str:
        r = self.run_cli(self.home, "job", "submit", "--slot", "s", "--commit", commit, *args, "--", cmd)
        jid = r.out.split()[0] if r.out.split() else ""
        self.assertTrue((self.root / "jobs" / jid / "spec.json").exists(), r.text)
        return jid

    def gate(self, name: str) -> tuple[Path, str]:
        go = self.root / name
        return go, self.submit(self.home, "--", f"while [ ! -e {go} ]; do sleep 0.1; done; true {name}")

    def wait(self, *ids: str) -> None:
        self.run_cli(self.home, "wait", *ids, "--timeout", "90", timeout=120)

    def log(self, jid: str) -> str:
        return (self.root / "jobs" / jid / "a1" / "log").read_text()

    def ran(self) -> list[str]:
        path = self.slot / "ran.txt"
        return path.read_text().split() if path.exists() else []

    def passed(self, jid: str) -> None:
        self.assertEqual(self.job(jid)["state"], "done", self.log(jid))

    def refused(self, jid: str, cause: str) -> None:
        """JID ended 125 for CAUSE without running its command, its log naming the cause."""
        s = self.job(jid)
        self.assertEqual((s["state"], s["exit"]), ("failed", 125), self.log(jid))
        self.assertIn(cause, s["note"])
        self.assertIn(f"campaign: {s['note']}", self.log(jid))
        self.assertNotIn(jid, self.ran())

    def line(self, jid: str) -> tuple[set[str], set[str]]:
        """The build directories JID's line in the slot's stamp says it wrote and read."""
        module = campaign_module()
        with mock.patch.dict(os.environ, {"CAMPAIGN_JOBS": str(self.root / "jobs")}):
            x = next(x for x in module.stamp_lines("s") if x.job == jid)
        return set(x.writes), set(x.reads)

    def unbuilt(self, jid: str, why: str) -> None:
        self.refused(jid, why)
        self.assertTrue(self.job(jid)["note"].startswith("build directory build in slot s "))
        rule = ": a job runs on a build directory only when its stamp is complete at the job's own code"
        self.assertIn(rule, self.job(jid)["note"])

    # A1: a test-only job reads a directory only when it was built at its code

    def test_a1_a_test_only_job_refuses_a_directory_built_at_other_code_then_runs_at_its_own(self) -> None:
        """msg-537: the directory stamped at C2 refuses C's reader (naming the stamp); after a build at C
        the reader passes on C's outputs."""
        other = self.run_in(self.c2, "true built", *build(), "--sync")
        reader = self.run_in(self.c, read(), "--sync")
        self.unbuilt(reader, f"is stamped at {self.c2[:12]} by {other}")
        mine = self.run_in(self.c, "true built", *build(), "--sync")
        again = self.run_in(self.c, f"{read()}; true again", "--sync")
        self.passed(mine)
        self.passed(again)
        self.assertIn(again, self.ran())

    def test_a1_every_reason_a_directory_does_not_hold_the_jobs_build(self) -> None:
        """Each site of the reader check: never built, built by a build that failed, the directory gone,
        its writer gone from the store; and another directory's build never builds it."""
        never = self.run_in(self.c, read(), "--sync")
        self.unbuilt(never, "was never built there (no stamp line writes it)")
        self.run_in(self.c, "true built", *build("build-other"), "--sync")
        elsewhere = self.run_in(self.c, f"{read()}; true elsewhere", "--sync")
        self.unbuilt(elsewhere, "was never built there (no stamp line writes it)")
        failed = self.run_in(self.c, "true failed", *build(then=" && false"), "--sync")
        after_failed = self.run_in(self.c, f"{read()}; true after_failed", "--sync")
        self.unbuilt(after_failed, f"was last built at {self.c[:12]} by {failed}, which did not pass")
        good = self.run_in(self.c, "true good", *build(), "--sync")
        shutil.rmtree(self.slot / "build")
        gone = self.run_in(self.c, f"{read()}; true gone", "--sync")
        self.unbuilt(gone, f"is gone (last built at {self.c[:12]} by {good})")
        lost = self.run_in(self.c, "true lost", *build(), "--sync")
        shutil.rmtree(self.root / "jobs" / lost)
        pruned = self.run_in(self.c, f"{read()}; true pruned", "--sync")
        self.unbuilt(pruned, f"by {lost}, which is gone from the store")

    def test_a1_a_slot_stamped_before_directories_reads_as_each_directorys(self) -> None:
        """An old slot's `JOB CODE` lines may have written every directory and build none by name: a
        reader refuses naming the last one, until a build of its directory at its code."""
        (self.slot / "build").mkdir(parents=True)
        older = self.run_in(self.c2, "true older", "--sync")
        stamp = self.slot.with_name("s.commit")
        stamp.write_text("".join(x.partition("\t")[0] + "\n" for x in stamp.read_text().splitlines()))
        reader = self.run_in(self.c, read(), "--sync")
        self.unbuilt(reader, f"is stamped at {self.c2[:12]} by {older}, incomplete")
        self.passed(self.run_in(self.c, "true built", *build(), "--sync"))
        self.passed(self.run_in(self.c, f"{read()}; true again", "--sync"))

    def test_a1_a_job_dropping_files_into_a_built_directory_reads_it(self) -> None:
        """A redirection, an append, a mkdir of a subdirectory and -o into `build`, which the slot holds:
        each makes the job a reader of `build`. Held at C2, each refuses at C naming the stamp; after a
        build at C, each runs, and its line writes `build` when it changed it (the append of check's empty
        output changes nothing: it reads it), and vouches for no build of it."""
        drops = {
            "redirect": f"{read()} > build/test.log 2>&1",
            "append": f"{read()} >> build/test.log",
            "mkdir": f"mkdir -p build/reports && {read()}",
            "-o": f"{read()} && sort -o build/sorted.txt ran.txt",
        }
        other = self.run_in(self.c2, "true built", *build(), "--sync")
        for name, cmd in drops.items():
            with self.subTest(name, at="other code"):
                self.unbuilt(self.run_in(self.c, cmd, "--sync"), f"is stamped at {self.c2[:12]} by {other}")
        self.passed(self.run_in(self.c, "true mine", *build(), "--sync"))
        for name, cmd in drops.items():
            with self.subTest(name, at="its code"):
                jid = self.run_in(self.c, f"{cmd}; true {name}", "--sync")
                self.passed(jid)
                self.assertEqual(self.line(jid), (set(), {"build"}) if name == "append" else ({"build"}, set()))

    def test_a1_a_job_creating_a_directory_builds_it(self) -> None:
        """msg-589: a job that creates `build` in a slot without it (mkdir) runs on it as its own. Made
        by hand, with no build tool to report it complete, it is stamped incomplete: a reader refuses.
        N12: the same job at C2, `build` there, reads it: in its command it refuses on C's line; as a
        script --build it has written it first, and refuses on its own. A configure alone runs;
        changing nothing in `build`, it writes nothing, and a reader at C after a whole build runs."""
        check = self.root / "bin" / "check"
        make = (
            f'mkdir -p build && git rev-parse HEAD > build/out.txt && cp {check} build && echo "$JOB_ID" >> built.txt'
        )
        for name, (step, cmd) in {"command": ("", make), "--build": (make, "true first")}.items():
            with self.subTest(name):
                shutil.rmtree(self.slot / "build", ignore_errors=True)
                first = self.run_in(self.c, f"{cmd}; true {name}", *(["--build", step] if step else []), "--sync")
                self.passed(first)
                self.assertEqual(self.line(first)[0] - {"*", "."}, {"build"})  # `.`: the rest of the slot (ALL)
                reader = self.run_in(self.c, f"{read()}; true {name}", "--sync")
                self.unbuilt(reader, f"is stamped at {self.c[:12]} by {first}, incomplete")
                again = self.run_in(
                    self.c2, f"{cmd}; true {name} again", *(["--build", step] if step else []), "--sync"
                )
                at, by = (self.c2, again) if step else (self.c, first)  # a script --build runs before its check
                self.unbuilt(again, f"is stamped at {at[:12]} by {by}, incomplete")
        stale = self.run_in(self.c, f"{read()}; true stale", "--sync")
        self.unbuilt(stale, f"is stamped at {self.c2[:12]} by {again}, incomplete")
        self.passed(self.run_in(self.c, "true rebuilt", *build(), "--sync"))
        configure = self.run_in(self.c2, "cmake -S . -B build || true", "--sync")
        self.passed(configure)
        self.assertEqual(self.line(configure), (set(), set()))  # it changed nothing: the walk saw build
        after = self.run_in(self.c, f"{read()}; true after", "--sync")
        self.passed(after)

    def test_a1_a_build_naming_no_directory_still_reads_the_ones_it_names(self) -> None:
        """D2: `build` held at C2. At C, a --build naming no directory and `make lint` beside a reader each
        read `build` and refuse naming C2's build. A --build outside the grammar writes `build` without
        reading it: one target leaves work, so a reader after it refuses on its incomplete stamp; a
        whole build behind `||` leaves it complete, and a reader runs. The remedy's resubmission,
        ending `&& ninja -C build`, runs."""
        other = self.run_in(self.c2, "true built", *build(), "--sync")
        forms = {"script": (read(), "python3 -c pass"), "make lint": (f"make lint || true; {read()}", "")}
        for name, (cmd, step) in forms.items():
            with self.subTest(name):
                j = self.run_in(self.c, f"{cmd}; true {name}", *(["--build", step] if step else []), "--sync")
                self.unbuilt(j, f"is stamped at {self.c2[:12]} by {other}")
        for step in ("ninja -C build test", "ninja -C build || true"):
            with self.subTest(step):
                j = self.run_in(self.c, f"true {step}", "--build", step, "--sync")
                self.passed(j)
                reader = self.run_in(self.c, f"{read()}; true after {step}", "--sync")
                if step.endswith("test"):
                    self.unbuilt(reader, f"is stamped at {self.c[:12]} by {j}, incomplete")
                else:
                    self.passed(reader)
        again = self.run_in(self.c, read(), "--build", "true script && ninja -C build", "--sync")
        self.passed(again)
        self.assertIn(again, self.ran())

    def test_a1_entering_a_held_directory_beside_a_build_of_another_reads_it(self) -> None:
        """Review r1 (F6): `build` held at C2; a job at C builds build-x and then enters `build` only to
        read it. It reads `build` and refuses, and so does a reader at C after it."""
        other = self.run_in(self.c2, "true built", *build(), "--sync")
        cmd = 'ninja -C build-x && cd build && cat out.txt > ../seen.txt && echo "$JOB_ID" >> ../ran.txt'
        j = self.run_in(self.c, cmd, "--sync")
        self.unbuilt(j, f"is stamped at {self.c2[:12]} by {other}")
        self.assertFalse((self.slot / "seen.txt").exists())
        self.unbuilt(self.run_in(self.c, read(), "--sync"), f"is stamped at {self.c2[:12]} by {other}")

    def test_a1_an_other_code_line_survives_the_trim_beside_builds_of_another_directory(self) -> None:
        """Review r2: B builds `build` at C, M names no directory at C2, then more builds of build-x at C
        than the stamp keeps. A reader of `build` at C refuses naming M."""
        b = self.run_in(self.c, "true built", *build(), "--sync")
        mid = self.run_in(self.c2, f"{HIDDEN}; true other", "--sync")
        for n in range(module_keep() + 2):
            self.passed(self.run_in(self.c, f"true x{n}", *build("build-x"), "--sync"))
        r = self.run_in(self.c, read(), "--sync")
        self.unbuilt(r, f"was built at {self.c[:12]} by {b}, then {mid} at {self.c2[:12]} may have written it")

    def test_a1_a_rebuild_after_an_other_code_line_holds_the_directory_again(self) -> None:
        """Review r3: B at C, M naming nothing at C2, B2 builds `build` at C: a reader at C runs."""
        self.passed(self.run_in(self.c, "true built", *build(), "--sync"))
        self.passed(self.run_in(self.c2, "true other", "--sync"))
        self.passed(self.run_in(self.c, "true b2", *build(), "--sync"))
        r = self.run_in(self.c, read(), "--sync")
        self.passed(r)
        self.assertIn(r, self.ran())

    def test_a1_a_job_naming_no_build_of_a_directory_vouches_for_none(self) -> None:
        """A job that names no directory, builds without naming where, or builds `build` in its command
        may write `build`; its stamp is measured at the job's end. After a build of `build` at C2, one
        at C that drops a file into it leaves it incomplete (a reader at C refuses on that stamp), and
        one that builds it whole makes it C's. After a build at C, one at C keeps it C's (a reader at C
        runs), and one at C2 may have written it (a reader at C refuses naming both)."""
        unnamed = {
            "names nothing": f"{HIDDEN}; true unnamed",
            "builds unnamed": f'ninja && echo "$JOB_ID" >> built.txt && {HIDDEN}',
            "builds in its command": "ninja -C build && true",
        }
        for name, cmd in unnamed.items():
            with self.subTest(name, built="other code"):
                self.run_in(self.c2, f"true {name} b2", *build(), "--sync")
                job = self.run_in(self.c, f"{cmd}; true {name} c", "--sync")
                self.passed(job)
                reader = self.run_in(self.c, f"{read()}; true {name} b2", "--sync")
                if name == "builds in its command":  # whole, at its own code
                    self.passed(reader)
                else:
                    self.unbuilt(reader, f"is stamped at {self.c[:12]} by {job}, incomplete")
            with self.subTest(name, then="same code"):
                self.run_in(self.c, f"true {name} b", *build(), "--sync")
                same = self.run_in(self.c, f"{cmd}; true {name} same", "--sync")
                self.passed(same)
                reader = self.run_in(self.c, f"{read()}; true {name} same", "--sync")
                self.passed(reader)
                self.assertIn(reader, self.ran())
            with self.subTest(name, then="other code"):
                mid = self.run_in(self.c2, f"{cmd}; true {name} other", "--sync")
                self.passed(mid)
                reader = self.run_in(self.c, f"{read()}; true {name} other", "--sync")
                self.unbuilt(
                    reader, f"was built at {self.c[:12]} by {same}, then {mid} at {self.c2[:12]} may have written it"
                )

    def test_a1_a_build_step_that_only_drops_into_a_directory_reads_it(self) -> None:
        """A --build that builds build-x and only redirects its log into `build`, held at C2: the job at
        C reads `build` and refuses, and so does a reader at C after it; `build` stays C2's."""
        other = self.run_in(self.c2, "true built", *build(), "--sync")
        j = self.run_in(self.c, "true dropper", "--build", "ninja -C build-x > build/x.log", "--sync")
        self.unbuilt(j, f"is stamped at {self.c2[:12]} by {other}")
        reader = self.run_in(self.c, f"{read()}; true after", "--sync")
        self.unbuilt(reader, f"is stamped at {self.c2[:12]} by {other}")

    def test_a1_a_later_job_at_other_code_stays_in_the_stamp(self) -> None:
        """Built at C, then a job naming no directory at C2, then more such jobs at C than the stamp keeps
        lines: the C2 line stays, and a reader at C still refuses naming it."""
        b = self.run_in(self.c, "true built", *build(), "--sync")
        mid = self.run_in(self.c2, f"{HIDDEN}; true other", "--sync")
        for n in range(module_keep() + 1):
            self.passed(self.run_in(self.c, f"true same {n}", "--sync"))
        reader = self.run_in(self.c, read(), "--sync")
        self.unbuilt(reader, f"was built at {self.c[:12]} by {b}, then {mid} at {self.c2[:12]} may have written it")

    # A2: a job writing only its own directory never moves another chain's

    def test_a2_mutants_in_their_own_directories_leave_the_chain_running(self) -> None:
        """msg-325: B builds `build` at C; mutants at C2 build build-mutant-1 and -2 before B's
        dependents, a reader and a writer of `build`, which both pass on B's outputs."""
        go, blocker = self.gate("go")
        b = self.run_in(self.c, "true built", *build(), "--sync")
        reader = self.run_in(self.c, read(), "--after", f"{b},{blocker}")
        writer = self.run_in(self.c, read(), *build(), "--after", f"{b},{blocker}")
        for n in (1, 2):
            self.passed(self.run_in(self.c2, read(f"build-mutant-{n}"), *build(f"build-mutant-{n}"), "--sync"))
        module = campaign_module()
        with mock.patch.dict(os.environ, {"CAMPAIGN_JOBS": str(self.root / "jobs")}):
            spec = module.load_job(self.root / "jobs" / reader)
            self.assertEqual([x for x, _ in module.read_stamp("s", spec)], [b])
        go.touch()
        self.wait(blocker, reader, writer)
        self.passed(reader)
        self.passed(writer)
        self.chain_holds(b, reader, writer, stale=True)  # the writer's own build of `build` is the slot's now

    def test_a2_a_same_code_sibling_naming_no_directory_leaves_the_chain_running(self) -> None:
        """Xapiand 261214-070656-9a0153: B builds `build` at C; its dependent U at C names no directory (a
        script) and runs first; then its reader R --after B, and a plain reader at C, run on B's outputs."""
        b = self.run_in(self.c, "true built", *build(), "--sync")
        u = self.run_in(self.c, "true sibling-script", "--after", b, "--sync")
        r = self.run_in(self.c, read(), "--after", b, "--sync")
        plain = self.run_in(self.c, f"{read()}; true plain", "--sync")
        for jid in (u, r, plain):
            self.passed(jid)
        self.assertEqual([x for x in self.ran()], [r, plain])
        self.chain_holds(b, u, r)

    def chain_holds(self, b: str, *dependents: str, stale: bool = False) -> None:
        """Every reader of the stamp that judges a passed slot job sees B's chain whole: neither
        dependent raced (by the stamp, or by start times once the stamp lost B's line), B no stale build,
        and a rerun at B's code builds B again for neither."""
        module = campaign_module()
        with mock.patch.dict(os.environ, {"CAMPAIGN_JOBS": str(self.root / "jobs")}):
            jobs = {x: module.load_job(self.root / "jobs" / x) for x in (b, *dependents)}
            for jid in dependents:
                with self.subTest("raced", job=jid):
                    self.assertEqual(module.raced(jobs[jid]), "")
                with self.subTest("raced by start times", job=jid):
                    known = {j["id"]: j for j in module.all_jobs()}
                    self.assertEqual(module.slot_races(jobs[jid], known, []), [(b, [])])
                with self.subTest("rerun's builds", job=jid):
                    found = {jid: jobs[jid]}
                    module.builds(jid, found, {jid: dict(jobs[jid]["spec"])}, None, self.c)
                    self.assertEqual(sorted(found), sorted([b, jid]) if stale else [jid])
            with self.subTest("stale build"):
                self.assertEqual(module.stale_build(jobs[b]), stale)

    # A3: an outside job writing the chain's directory still moves it

    def test_a3_an_outsider_writing_the_chains_directory_refuses_its_dependents(self) -> None:
        """Every writer of `build` outside B's chain since B: a build verb in a command at other code
        and at B's code with other settings, one naming no directory, and one running a program the
        tool does not know beside a reader of build-x, built at its code (it may write any)."""
        self.passed(self.run_in(self.c2, "true x", *build("build-x"), "--sync"))
        outsiders = {
            "other code": (self.c2, "ninja -C build", ()),
            "same code": (self.c, "ninja -C build", ("--env", "MODE=b")),
            "unnamed": (self.c2, f"{HIDDEN}; true opaque", ()),
            "unknown program": (
                self.c2,
                "python3 -c \"open('bui' + 'ld/w', 'a').write('w')\"; ctest --test-dir build-x",
                (),
            ),
        }
        for name, (commit, cmd, args) in outsiders.items():
            with self.subTest(name):
                go, blocker = self.gate(f"go-{name.replace(' ', '-')}")
                b = self.run_in(self.c, f"true {name}", *build(), "--sync")
                dependent = self.run_in(self.c, f"{read()}; true {name}", "--after", f"{b},{blocker}")
                out = self.run_in(commit, f"{cmd}; true {name}", "--sync", *args)
                go.touch()
                self.wait(blocker, dependent)
                self.refused(dependent, f"slot moved: built at {self.c[:12]} by {b}; {out} at ")  # at B's code too

    # A4: docs-only differences are the job's code; msg-542's shape runs

    def test_a4_a_directory_built_at_docs_only_other_code_is_the_jobs(self) -> None:
        """Built at C, read at C+docs: it runs. Built at C+docs, read at C2 (code): it refuses."""
        b = self.run_in(self.c, "true built", *build(), "--sync")
        docs = self.run_in(self.docs, 'echo "$JOB_ID" >> ran.txt && test -s build/out.txt', "--sync")
        self.passed(docs)
        self.run_in(self.docs, "true docs", *build(), "--sync")
        code = self.run_in(self.c2, read(), "--sync")
        self.unbuilt(code, f"is stamped at {self.docs[:12]}")
        self.assertNotEqual(b, code)

    def test_a4_one_refusal_names_every_refused_directory(self) -> None:
        """N13: a reader of `build`, held at C2, and of build-y, never built, refuses once naming both."""
        other = self.run_in(self.c2, "true built", *build(), "--sync")
        j = self.run_in(self.c, f"{read()} && {read('build-y')}", "--sync")
        self.refused(
            j,
            f"build directory build in slot s is stamped at {self.c2[:12]} by {other}, complete; build directory build-y in "
            "slot s was never built there",
        )

    def test_a4_a_rerun_of_a_refused_reader_says_it_would_refuse_again(self) -> None:
        """A reader refused 125 on a directory built at other code: its rerun at the same code queues
        nothing and says how to resubmit; its rerun at the code the directory holds queues and passes."""
        other = self.run_in(self.c2, "true built", *build(), "--sync")
        reader = self.run_in(self.c, read(), "--sync")
        self.unbuilt(reader, f"is stamped at {self.c2[:12]} by {other}")
        before = sorted(x.name for x in (self.root / "jobs").iterdir() if not x.name.startswith("."))
        r = self.run_cli(self.home, "job", "rerun", reader, "--commit", self.c)
        self.assertNotEqual(r.code, 0, r.text)
        self.assertIn(
            f"{reader} would end 125 again, its command not run: build directory build in slot s is stamped", r.err
        )
        self.assertIn("To run it, submit it again with a --build that builds build whole", r.err)
        self.assertEqual(sorted(x.name for x in (self.root / "jobs").iterdir() if not x.name.startswith(".")), before)
        r = self.run_cli(self.home, "job", "rerun", reader, "--commit", self.c2)
        self.assertEqual(r.code, 0, r.text)
        again = r.out.split()[0].rstrip(":")
        self.wait(again)
        self.passed(again)

    def test_a4_a_rerun_that_rebuilds_the_directory_it_reads_runs(self) -> None:
        """A reader refused "slot moved" (an outsider rebuilt `build` at C2): its rerun at C rebuilds B
        first, so the stamp it would find then holds C's build and the rerun queues and passes."""
        go, blocker = self.gate("go")
        b = self.run_in(self.c, "true built", *build(), "--sync")
        reader = self.run_in(self.c, read(), "--after", f"{b},{blocker}")
        self.run_in(self.c2, "true built", *build(), "--sync")
        go.touch()
        self.wait(blocker, reader)
        self.refused(reader, "slot moved")
        r = self.run_cli(self.home, "job", "rerun", reader, "--commit", self.c)
        self.assertEqual(r.code, 0, r.text)
        self.assertIn(f"rerunning {b} too", r.out)
        again = r.out.strip().splitlines()[-1].split()[0].rstrip(":")
        self.wait(again)
        self.passed(again)

    def test_a4_a_rerun_after_builds_at_other_code_would_refuse_again(self) -> None:
        """A reader at C refused because P at C2, its prerequisite naming no directory, ran after C's
        build: rerun with P, or with P's rerun building `build` at C2, it would refuse again; with P's
        rerun building `build` at C, it would run."""
        b = self.run_in(self.c, "true built", *build(), "--sync")
        p = self.run_in(self.c2, f"{HIDDEN}; true unnamed", "--sync")
        reader = self.run_in(self.c, read(), "--after", p, "--sync")
        moved = f"was built at {self.c[:12]} by {b}, then {p} at {self.c2[:12]} may have written it"
        self.unbuilt(reader, moved)
        module = campaign_module()
        with mock.patch.dict(os.environ, {"CAMPAIGN_JOBS": str(self.root / "jobs")}):
            job = module.load_job(self.root / "jobs" / reader)
            spec = module.load_job(self.root / "jobs" / p)["spec"]
            aims = {
                "unnamed": (spec, moved),
                "a build at other code": ({**spec, "build": "ninja -C build"}, moved),
                "a build at its code": ({**spec, "build": "ninja -C build", "commit": self.c}, ""),
            }
            for name, (aim, why) in aims.items():
                with self.subTest(name):
                    got = module.refused_again(job, job["spec"], {p: aim})
                    if why:
                        self.assertTrue(got.startswith(f"{reader} would end 125 again, its command not run: "), got)
                        self.assertIn(why, got)
                    else:
                        self.assertEqual(got, "")

    def test_a4_every_refusal_names_a_resubmission_that_runs(self) -> None:
        """Each way a reader at C refuses (never built, built at C2, a failed build, written since at C2,
        the directory gone) logs the remedy, and each resubmission it names runs: with a --build that
        builds the directory, or --after a new build of it at C. --after the old build refuses again."""
        module = campaign_module()
        remedy = "; ".join(module.FIXES.values()).format(d="build", job="J")
        for named in (
            "with a --build that builds build whole, ending `&& cmake --build build`",
            "--after a new build of build",
        ):
            self.assertIn(named, remedy)
        self.assertNotIn("a passing build", remedy)

        def setups(d: str) -> dict[str, Callable[[], object]]:
            return {
                "never built": lambda: None,
                "built at other code": lambda: self.run_in(self.c2, "true built", *build(d), "--sync"),
                "failed": lambda: self.run_in(self.c, "true failed", *build(d, then=" && false"), "--sync"),
                "written since": lambda: self.run_in(
                    self.c2, f'x=bui; echo w >> "${{x}}{d[3:]}/w"; true written {d[-2:]}', "--sync"
                ),
                "gone": lambda: shutil.rmtree(self.slot / d),
            }

        for n, name in enumerate(setups("")):
            for remedy in ("--build", "--after"):
                d = f"build-{n}{remedy[2]}"
                with self.subTest(name, remedy=remedy):
                    old = self.run_in(self.c, "true built", *build(d), "--sync") if name != "never built" else ""
                    setups(d)[name]()
                    reader = self.run_in(self.c, read(d), "--sync")
                    self.assertEqual(self.job(reader)["exit"], 125, self.log(reader))
                    self.assertIn(
                        "The command did not run: " + module.FIXES[module.BUILD].format(d="build"), self.log(reader)
                    )
                    if old:
                        stale = self.run_in(self.c, f"{read(d)}; true stale", "--after", old, "--sync")
                        self.assertEqual(self.job(stale)["exit"], 125, self.log(stale))
                    if remedy == "--build":
                        again = self.run_in(self.c, f"{read(d)}; true again", "--build", f"ninja -C {d}", "--sync")
                    else:
                        new = self.run_in(self.c, "true new", *build(d), "--sync")
                        again = self.run_in(self.c, f"{read(d)}; true again", "--after", new, "--sync")
                    self.passed(again)

    def test_a4_a_job_building_its_own_directory_after_a_build_of_another_runs(self) -> None:
        """msg-542: TSan T builds build-tsan --after B, which built `build`; a docs-only commit's job and a
        code change's rebuild `build` between them. T runs: B is no guard of T's directories."""
        go, blocker = self.gate("go")
        b = self.run_in(self.c, "true built", *build(), "--sync")
        tsan = self.run_in(self.c, read("build-tsan"), *build("build-tsan"), "--after", f"{b},{blocker}")
        self.run_in(self.docs, "true docs", *build(), "--sync")
        self.run_in(self.c2, "true code", *build(), "--sync")
        go.touch()
        self.wait(blocker, tsan)
        self.passed(tsan)


if __name__ == "__main__":
    unittest.main()
