"""The runner observes which build directories a slot job wrote (`runner.watch`, `runner.observe`): its
stamp line is ALL while it runs and, at its end, names the directories whose fingerprint changed; a
change between jobs gets a line at no code. Forms the recogniser reads as silent are caught by what
they did, not by their text."""

from __future__ import annotations

import os
import shutil
import socket
import unittest
from pathlib import Path
from unittest import mock

import harness  # noqa: F401  # first: it puts the tools' directory on sys.path
from harness import CampaignCase, campaign_module
from test_slot_stamp import CHECK, NINJA, build, read

# each writes the slot's build-x, from wherever it runs: F16-F19 run it, and the dying one kills its runner
WRITE = '#!/bin/sh\necho "$0" >> "$JOB_SRC/build-x/w"\n'
RUNNER = '"$JOB_DIR/../state.json"'
DIE = WRITE + f"kill -9 $(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))[\"runner\"])' {RUNNER})\n"
# each rewrites build-x/out.txt with its commit keeping the file's size and mtime: only its ctime moves
OUT = 'f="$JOB_SRC/build-x/out.txt" r="$JOB_SRC/ref"\n'
CP_P = OUT + 'printf "%s\\n" "$JOB_COMMIT" > "$r" && touch -r "$f" "$r" && cp -p "$r" "$f"\n'
TOUCH_R = OUT + 'cp -p "$f" "$r" && printf "%s\\n" "$JOB_COMMIT" > "$f" && touch -r "$r" "$f"\n'
ROOT = os.geteuid() == 0, "root lists a directory of mode 0100"
# writes a ctest-like log under build-x's DIR
LOG = '#!/bin/sh\nmkdir -p "$JOB_SRC/build-x/{0}" && echo "$0" >> "$JOB_SRC/build-x/{0}/LastTest.log"\n'
SCRIPTS = {
    "tools/echo": WRITE,
    "tools/ctest": WRITE,
    "tools/w19": WRITE,
    "tools/build-y/run": WRITE,
    "tools/sleep": DIE,
    "tools/cp-p": "#!/bin/sh\n" + CP_P,
    "tools/touch-r": "#!/bin/sh\n" + TOUCH_R,
    "tools/ctest-log": LOG.format("Testing/Temporary"),
    "tools/deep-log": LOG.format("deep/Testing"),
    "tools/via-link": '#!/bin/sh\necho "$0" >> "$JOB_SRC/build/w"\n',
    "tools/via-sub": '#!/bin/sh\necho "$0" >> "$JOB_SRC/build/sub/w"\n',
    "tools/via-file": '#!/bin/sh\necho "$0" >> "$JOB_SRC/build/f.txt"\n',
}
# the round-6 forms (reviews/slot-stamp-correctness.md), each naming build-y and silent about build-x
FORMS = {
    "F16 known basename by path": "tools/echo hi && ctest --test-dir build-y",
    "F17 PATH assignment": "PATH=tools ctest --test-dir build-y",
    "F18 build binary after cd": "cd tools && build-y/run",
    "F19 heredoc": "cat <<true >/dev/null\ntrue '\ntrue\ntools/w19\ncat <<true >/dev/null\n'\ntrue\nctest --test-dir build-y",
}


class Observed(CampaignCase):
    """Real jobs in a real slot `s`: C builds build-x, C2 holds the scripts and builds build-y."""

    def setUp(self) -> None:
        super().setUp()
        for name, text in {"ninja": NINJA, "check": CHECK, "ctest": "#!/bin/sh\nexit 0\n"}.items():
            (self.root / "bin" / name).write_text(text)
            (self.root / "bin" / name).chmod(0o755)
        self.c = self.git(self.home, "rev-parse", "HEAD")
        for rel, text in SCRIPTS.items():
            (self.home / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.home / rel).write_text(text)
            (self.home / rel).chmod(0o755)
        self.c2 = self.commit(self.home, SCRIPTS, "the scripts")
        self.slot = self.root / "jobs" / "slots" / "s"

    def run_in(self, commit: str, cmd: str, *args: str) -> str:
        r = self.run_cli(self.home, "job", "submit", "--slot", "s", "--commit", commit, *args, "--", cmd)
        jid = r.out.split()[0] if r.out.split() else ""
        self.assertTrue((self.root / "jobs" / jid / "spec.json").exists(), r.text)
        return jid

    def log(self, jid: str) -> str:
        return (self.root / "jobs" / jid / "a1" / "log").read_text()

    def passed(self, jid: str) -> None:
        self.assertEqual(self.job(jid)["state"], "done", self.log(jid))

    def ran(self) -> list[str]:
        path = self.slot / "ran.txt"
        return path.read_text().split() if path.exists() else []

    def refused(self, jid: str, cause: str) -> None:
        """JID ended 125 for CAUSE without running its command."""
        s = self.job(jid)
        self.assertEqual((s["state"], s["exit"]), ("failed", 125), self.log(jid))
        self.assertIn(cause, s["note"])
        self.assertNotIn(jid, self.ran())

    def line(self, jid: str) -> tuple[set[str], set[str]]:
        """The build directories JID's line in the slot's stamp says it wrote and read."""
        module = campaign_module()
        with mock.patch.dict(os.environ, {"CAMPAIGN_JOBS": str(self.root / "jobs")}):
            x = next(x for x in module.stamp_lines("s") if x.job == jid)
        return set(x.writes), set(x.reads)

    def predicted(self, cmd: str) -> set[str]:
        """The build directories the recogniser says CMD may write."""
        return set(campaign_module().job_dirs({"cmd": cmd, "build": "", "cwd": "."}).writes)

    def built(self, commit: str, d: str) -> str:
        jid = self.run_in(commit, f"true {d} at {commit[:7]}", *build(d), "--sync", "--force")  # built afresh
        self.passed(jid)
        return jid

    def gate(self, name: str) -> tuple[Path, str]:
        go = self.root / name
        return go, self.submit(self.home, "--", f"while [ ! -e {go} ]; do sleep 0.1; done; true {name}")

    # A1: a form the recogniser reads as silent is caught by what it wrote

    def test_a1_each_silent_form_writing_build_x_refuses_its_next_reader(self) -> None:
        """F16-F19 at C2, each silent about build-x by its text, write it: the line names build-x, and
        the next reader of build-x at C, which C built, refuses 125 naming the form's job."""
        self.built(self.c2, "build-y")
        for name, cmd in FORMS.items():
            with self.subTest(name):
                self.assertFalse(self.predicted(cmd) & {"build-x", "*"}, cmd)
                x = self.built(self.c, "build-x")
                form = self.run_in(self.c2, cmd, "--sync")
                self.assertIn("build-x", self.line(form)[0], self.log(form))
                reader = self.run_in(self.c, f"{read('build-x')}; true {name}", "--sync")
                self.refused(reader, f"was built at {self.c[:12]} by {x}, then {form} at {self.c2[:12]} may have")

    # A2: a job predicted ALL that writes nothing moves no chain

    def test_a2_a_job_predicted_all_that_writes_nothing_leaves_the_chain_running(self) -> None:
        """U at C2 names no directory (ALL by its text) and writes none: its line keeps only the slot
        outside its build directories, and B's dependent at C, and a plain reader of build at C, run on
        B's outputs after it."""
        b = self.built(self.c, "build")
        go, blocker = self.gate("go")
        dependent = self.run_in(self.c, read(), "--after", f"{b},{blocker}")
        u = self.run_in(self.c2, "true opaque", "--sync")
        self.assertEqual(self.predicted("true opaque"), {"*"})
        self.passed(u)
        self.assertEqual(self.line(u), ({"."}, set()))  # the rest of the slot, which no walk sees
        go.touch()
        self.run_cli(self.home, "wait", blocker, dependent, "--timeout", "90", timeout=120)
        self.passed(dependent)
        plain = self.run_in(self.c, f"{read()}; true plain", "--sync")
        self.passed(plain)
        self.assertEqual(self.ran(), [dependent, plain])

    def test_a2_a_chain_naming_no_directory_is_still_moved_by_a_job_that_may_write_all(self) -> None:
        """The walk sees only build directories: B at C writes out.txt at the slot's root, naming none, and
        U at C2, which may write ALL, still ends B's dependent 125."""
        b = self.run_in(self.c, "git rev-parse HEAD > out.txt; true nameless", "--sync")
        self.passed(b)
        go, blocker = self.gate("go")
        dependent = self.run_in(self.c, 'test "$(cat out.txt)" = "$JOB_COMMIT"', "--after", f"{b},{blocker}")
        u = self.run_in(self.c2, "true opaque", "--sync")
        go.touch()
        self.run_cli(self.home, "wait", blocker, dependent, "--timeout", "90", timeout=120)
        self.refused(dependent, f"slot moved: built at {self.c[:12]} by {b}; {u} at {self.c2[:12]} ran since")

    def test_a2_a_build_directory_the_walk_does_not_see_keeps_the_prediction(self) -> None:
        """`build` is a symlink, which the walk skips: U at C2, which may write ALL, writes through it, and
        the reader of build at C, which C built, refuses 125 naming U."""
        self.built(self.c, "build")
        (self.slot / "build").rename(self.root / "elsewhere")
        (self.slot / "build").symlink_to(self.root / "elsewhere")
        b = self.built(self.c, "build")
        u = self.run_in(self.c2, "tools/via-link", "--sync")
        self.passed(u)
        self.assertTrue((self.root / "elsewhere" / "w").exists())
        self.assertEqual(self.line(u), ({".", "build"}, set()))
        reader = self.run_in(self.c, f"{read()}; true linked", "--sync")
        self.refused(reader, f"was built at {self.c[:12]} by {b}, then {u} at {self.c2[:12]} may have")

    def linked(self, link: str, target: Path) -> str:
        """C builds build, then build/LINK points at TARGET outside it and C builds build again (clearing
        the outside line the link made): the build job's id."""
        self.built(self.c, "build")
        (self.slot / "build" / link).symlink_to(target)
        return self.built(self.c, "build")

    def test_a2_a_write_behind_a_link_out_of_the_build_directory_keeps_the_prediction(self) -> None:
        """U at C2, which may write ALL, writes through build/sub (a directory link) or build/f.txt (a file
        link), both resolving outside build: the walk cannot see the write, so build stays in U's line and
        the reader of build at C refuses 125 naming U."""
        (self.root / "elsewhere").mkdir()
        (self.root / "elsewhere.txt").write_text("")
        for link, target, cmd in (
            ("sub", self.root / "elsewhere", "tools/via-sub"),
            ("f.txt", self.root / "elsewhere.txt", "tools/via-file"),
        ):
            with self.subTest(link):
                shutil.rmtree(self.slot / "build", ignore_errors=True)
                b = self.linked(link, target)
                u = self.run_in(self.c2, cmd, "--sync")
                self.passed(u)
                self.assertIn(cmd, (target / "w" if target.is_dir() else target).read_text())
                self.assertEqual(self.line(u), ({".", "build"}, set()))
                reader = self.run_in(self.c, f"{read()}; true {link}", "--sync")
                self.refused(reader, f"was built at {self.c[:12]} by {b}, then {u} at {self.c2[:12]} may have")

    def test_a2_a_named_write_behind_a_link_out_of_the_build_directory_keeps_the_prediction(self) -> None:
        """build/out.txt and build/check are links out of build: `ninja -C build` at C2, which names build
        and vouches for nothing, rewrites both through them and changes no digest, yet keeps build in its
        line, and the reader of build at C refuses 125 naming U."""
        (self.root / "elsewhere").mkdir()
        self.built(self.c, "build")
        for name in ("out.txt", "check"):
            shutil.copy2(self.slot / "build" / name, self.root / "elsewhere" / name)
            (self.slot / "build" / name).unlink()
            (self.slot / "build" / name).symlink_to(self.root / "elsewhere" / name)
        b = self.built(self.c, "build")
        self.assertEqual(self.predicted("ninja -C build"), {"build"})
        u = self.run_in(self.c2, "ninja -C build", "--sync")
        self.passed(u)
        self.assertEqual((self.root / "elsewhere" / "out.txt").read_text().strip(), self.c2)
        self.assertEqual(self.line(u)[0], {"build"})
        reader = self.run_in(self.c, f"{read()}; true named", "--sync")
        self.refused(reader, f"was built at {self.c[:12]} by {b}, then {u} at {self.c2[:12]} may have")

    def test_a2_the_walk_is_blind_only_where_a_link_leaves_its_directory(self) -> None:
        """A link resolving inside its build directory is seen; one at the top, or one under it resolving
        outside (a directory, a file, or dangling), makes that directory unseen."""
        fingerprints = campaign_module().fingerprints
        root = self.root / "walk"
        for d in ("build-in", "build-dir", "build-file", "build-dangling", "real"):
            (root / d / "lib").mkdir(parents=True)
        (root / "build-in" / "lib64").symlink_to("lib")
        (root / "build-in" / "lib" / "self").symlink_to("..")
        (root / "build-dir" / "lib" / "out").symlink_to(root / "real")
        (root / "build-file" / "f").symlink_to(root / "real" / "x")
        (root / "real" / "x").write_text("")
        (root / "build-dangling" / "f").symlink_to(root / "real" / "gone")
        (root / "build-top").symlink_to(root / "real")
        digests, blind = fingerprints(root)
        self.assertEqual(set(digests), {"build-in", "build-dir", "build-file", "build-dangling"})
        self.assertEqual(blind, {"build-dir", "build-file", "build-dangling", "build-top"})

    @unittest.skipIf(*ROOT)
    def test_a2_a_write_in_a_directory_the_walk_cannot_list_keeps_the_prediction(self) -> None:
        """The build at C leaves build/priv/f under a 0100 build/priv; U at C3, which may write ALL, rewrites
        f at the same size, which no digest shows: build stays in U's line and the reader at C refuses."""
        priv = self.slot / "build" / "priv"
        c3 = self.commit(self.home, {"tools/via-priv": '#!/bin/sh\nprintf b > "$JOB_SRC/build/priv/f"\n'}, "priv")
        try:
            cmd = "mkdir -p build/priv && printf a > build/priv/f && chmod 100 build/priv"
            b = self.run_in(self.c, cmd, *build("build"), "--sync", "--force")
            self.passed(b)
            self.assertEqual(priv.stat().st_mode & 0o777, 0o100)
            u = self.run_in(c3, "sh tools/via-priv", "--sync")
            self.passed(u)
            self.assertEqual((priv / "f").read_text(), "b")
            self.assertEqual(self.line(u), ({".", "build"}, set()))
            reader = self.run_in(self.c, f"{read()}; true priv", "--sync")
            self.refused(reader, f"was built at {self.c[:12]} by {b}, then {u} at {c3[:12]} may have")
        finally:
            if priv.exists():
                priv.chmod(0o755)

    @unittest.skipIf(*ROOT)
    def test_a2_the_walk_is_blind_wherever_it_did_not_read_every_entry(self) -> None:
        """Blind: a directory holding one it cannot list or an entry it cannot stat, and a link at the top
        to nothing or to a file, a link into the top Testing/ (file or directory). Read whole: a FIFO, a socket, a link out under Testing/. A file: neither."""
        fingerprints = campaign_module().fingerprints
        root = self.root / "walk"
        for d in ("build-priv/priv", "build-ro/ro", "build-fifo", "build-sock", "build-ctest/Testing", "build-plain"):
            (root / d).mkdir(parents=True)
        (root / "build-ro" / "ro" / "f").write_text("")
        os.mkfifo(root / "build-fifo" / "p")
        here, sock = os.getcwd(), socket.socket(socket.AF_UNIX)
        try:
            os.chdir(root / "build-sock")  # a relative name keeps a socket's path short
            sock.bind("s")
        finally:
            os.chdir(here)
            sock.close()
        (root / "build-ctest" / "Testing" / "out").symlink_to(self.root)
        for d, link in (("build-ctest-in", "tool"), ("build-ctest-in-dir", "bin")):
            (root / d / "Testing" / "bin").mkdir(parents=True)
            (root / d / "Testing" / "tool").write_text("")
            (root / d / link).symlink_to(f"Testing/{link}")
        (root / "build-plain" / "f").write_text("")
        (root / "build-notes").write_text("")
        (root / "build-dangle").symlink_to(root / "gone")
        (root / "build-tofile").symlink_to(root / "build-notes")
        (root / "build-priv" / "priv").chmod(0o100)
        (root / "build-ro" / "ro").chmod(0o400)
        try:
            digests, blind = fingerprints(root)
        finally:
            (root / "build-priv" / "priv").chmod(0o755)
            (root / "build-ro" / "ro").chmod(0o755)
        read_whole = {"build-fifo", "build-sock", "build-ctest", "build-plain"}
        ctest_in = {"build-ctest-in", "build-ctest-in-dir"}
        self.assertEqual(set(digests), {"build-priv", "build-ro", *ctest_in, *read_whole})
        self.assertEqual(blind, {"build-priv", "build-ro", *ctest_in, "build-dangle", "build-tofile"})

    # A3: what a fingerprint must see, and what it must leave when no end comes

    def test_a3_cp_p_and_touch_r_into_a_directory_count_as_writes(self) -> None:
        """Each rewrites build-x/out.txt keeping its size and mtime: only ctime moves, and the reader at C
        refuses."""
        for name, cmd in {"cp -p": "tools/cp-p", "touch -r": "tools/touch-r"}.items():
            with self.subTest(name):
                x = self.built(self.c, "build-x")
                before = os.stat(self.slot / "build-x" / "out.txt")
                w = self.run_in(self.c2, f"{cmd}; true {name}", "--sync")
                self.passed(w)
                after = os.stat(self.slot / "build-x" / "out.txt")
                self.assertEqual((after.st_size, after.st_mtime_ns), (before.st_size, before.st_mtime_ns))
                self.assertEqual((self.slot / "build-x" / "out.txt").read_text().strip(), self.c2)
                self.assertIn("build-x", self.line(w)[0])
                reader = self.run_in(self.c, f"{read('build-x')}; true {name}", "--sync")
                self.refused(reader, f"was built at {self.c[:12]} by {x}, then {w} at {self.c2[:12]} may have")

    def test_a3_a_write_between_jobs_refuses_that_directorys_reader(self) -> None:
        """A file dropped into build-x outside any job: the next job's start gives build-x a line at no
        code, and the reader of build-x at C refuses; build-y's reader at C2 still runs."""
        x = self.built(self.c, "build-x")
        self.built(self.c2, "build-y")
        (self.slot / "build-x" / "stray").write_text("outside\n")
        reader = self.run_in(self.c, f"{read('build-x')}; true x", "--sync")
        self.refused(reader, f"was built at {self.c[:12]} by {x}, then outside-{reader} at none may have")
        self.assertEqual(self.line(f"outside-{reader}"), ({"build-x"}, set()))
        other = self.run_in(self.c2, f"{read('build-y')}; true y", "--sync")
        self.passed(other)

    def test_a3_a_directory_removed_between_jobs_moves_a_chain_naming_none(self) -> None:
        """`rm -rf build-x` outside any job: the next job's start gives build-x a line at no code, so a
        dependent naming no directory refuses 125; a named reader of build-x refuses it as gone."""
        x = self.built(self.c, "build-x")
        b = self.run_in(self.c, "git rev-parse HEAD > out.txt; true nameless", "--sync")
        self.passed(b)
        shutil.rmtree(self.slot / "build-x")
        dependent = self.run_in(self.c, 'test "$(cat out.txt)" = "$JOB_COMMIT"', "--after", b, "--sync")
        self.refused(dependent, f"slot moved: built at {self.c[:12]} by {b}; outside-{dependent} at none ran since")
        self.assertEqual(self.line(f"outside-{dependent}"), ({"build-x"}, set()))
        reader = self.run_in(self.c, f"{read('build-x')}; true x", "--sync")
        self.refused(reader, f"is gone (last built at {self.c[:12]} by {x})")

    def test_a3_a_killed_runner_leaves_its_all_line(self) -> None:
        """A job silent about build-x by its text writes it and kills its runner: no end walk comes, its
        line stays ALL, and the reader of build-x at C refuses naming it."""
        x = self.built(self.c, "build-x")
        self.built(self.c2, "build-y")
        cmd = "tools/sleep 0 && ctest --test-dir build-y"
        self.assertFalse(self.predicted(cmd))
        dying = self.run_in(self.c2, cmd, "--minutes", "1")
        self.run_cli(self.home, "wait", dying, "--timeout", "90", timeout=120)
        self.assertEqual(self.job(dying)["state"], "interrupted", self.log(dying))
        self.assertEqual(self.line(dying), ({"*"}, set()))
        reader = self.run_in(self.c, f"{read('build-x')}; true x", "--sync")
        self.refused(reader, f"was built at {self.c[:12]} by {x}, then {dying} at {self.c2[:12]} may have")

    # the one named exclusion: ctest's logs at a build directory's top

    def test_a3_ctest_logs_at_a_build_directorys_top_are_no_write_and_nothing_else_is_excluded(self) -> None:
        """A log under build-x/Testing leaves the job's line without build-x; one under build-x/deep/Testing
        writes it, and the reader at C refuses."""
        x = self.built(self.c, "build-x")
        logs = self.run_in(self.c2, "tools/ctest-log", "--sync")
        self.passed(logs)
        self.assertTrue((self.slot / "build-x" / "Testing" / "Temporary" / "LastTest.log").exists())
        self.assertEqual(self.line(logs), ({"."}, set()))
        deep = self.run_in(self.c2, "tools/deep-log", "--sync")
        self.passed(deep)
        self.assertEqual(self.line(deep), ({".", "build-x"}, set()))
        reader = self.run_in(self.c, f"{read('build-x')}; true deep", "--sync")
        self.refused(reader, f"was built at {self.c[:12]} by {x}, then {deep} at {self.c2[:12]} may have")

    @unittest.skipIf(*ROOT)
    def test_a3_a_slot_that_cannot_be_listed_is_no_observation(self) -> None:
        """A slot of mode 0100 raises, a missing one has no build directory; a job predicted ALL that ends
        `chmod 100 .` keeps its ALL line, and the reader at C refuses naming it."""
        fingerprints = campaign_module().fingerprints
        (self.root / "shut").mkdir(mode=0o100)
        try:
            self.assertRaises(PermissionError, fingerprints, self.root / "shut")
        finally:
            (self.root / "shut").chmod(0o755)
        self.assertEqual(fingerprints(self.root / "gone"), ({}, frozenset()))
        b = self.built(self.c, "build")
        mode = self.slot.stat().st_mode & 0o7777
        cmd = "true opaque; chmod 100 ."
        self.assertEqual(self.predicted(cmd), {"*"})
        try:
            u = self.run_in(self.c2, cmd, "--sync")
        finally:
            self.slot.chmod(mode)
        self.assertEqual(self.line(u), ({"*"}, set()), self.log(u))
        reader = self.run_in(self.c, f"{read()}; true shut", "--sync")
        self.refused(reader, f"was built at {self.c[:12]} by {b}, then {u} at {self.c2[:12]} may have")

    def test_a3_a_name_that_is_not_utf8_is_fingerprinted(self) -> None:
        """A file named b'\\xff' under a build directory: the walk returns and reads the directory whole."""
        d = self.root / "walk" / "build-raw"
        d.mkdir(parents=True)
        try:
            with open(os.path.join(os.fsencode(d), b"\xff"), "w"):
                pass
        except OSError as e:
            raise unittest.SkipTest(f"this volume refuses a name that is not UTF-8: {e}") from e
        digests, blind = campaign_module().fingerprints(self.root / "walk")
        self.assertEqual((set(digests), blind), ({"build-raw"}, frozenset()))
