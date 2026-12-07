"""The tools' command lines: every command explains itself, and `help` shows the same as --help."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import harness  # first: it puts the tools' directory on sys.path
import quiet
import report

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
PLAIN = {k: v for k, v in os.environ.items() if k != "FORCE_COLOR"} | {"NO_COLOR": "1"}


def walk(
    parser: argparse.ArgumentParser, path: tuple[str, ...] = ()
) -> list[tuple[tuple[str, ...], argparse.ArgumentParser]]:
    """Every listed command under parser, with its words."""
    out: list[tuple[tuple[str, ...], argparse.ArgumentParser]] = []
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            listed = {a.dest for a in action._choices_actions}
            for name, sub in action.choices.items():
                if name in listed:
                    out += [((*path, name), sub), *walk(sub, (*path, name))]
    return out


class CommandLine(unittest.TestCase):
    def tools(self) -> list[tuple[str, argparse.ArgumentParser]]:
        return [
            ("campaign.py", harness.campaign_module().parser()),
            ("quiet.py", quiet.parser()),
            ("report.py", report.parser()),
        ]

    def test_every_command_has_a_summary_and_a_description(self) -> None:
        for script, ap in self.tools():
            for words, p in walk(ap):
                self.assertTrue((p.description or "").strip(), f"{script} {' '.join(words)} has no description")

    def test_help_shows_what_help_flag_shows(self) -> None:
        for script, ap in self.tools():
            for words, _ in walk(ap):
                if words[-1] == "help":
                    continue
                run = [sys.executable, str(SCRIPTS / script)]
                flag = subprocess.run([*run, *words, "--help"], capture_output=True, text=True, env=PLAIN)
                command = subprocess.run([*run, "help", *words], capture_output=True, text=True, env=PLAIN)
                self.assertEqual(flag.returncode, 0, flag.stderr)
                self.assertEqual(command.stdout, flag.stdout, f"{script} help {' '.join(words)}")
            r = subprocess.run(
                [sys.executable, str(SCRIPTS / script), "help", "nope"], capture_output=True, text=True, env=PLAIN
            )
            self.assertEqual(r.returncode, 2)
            self.assertIn("no command 'nope'", r.stderr)
            self.assertIn(
                "commands:",
                subprocess.run([sys.executable, str(SCRIPTS / script), "help"], capture_output=True, text=True).stdout,
            )


class Shell(unittest.TestCase):
    def test_output_that_is_not_utf8_is_read(self) -> None:
        tool = harness.campaign_module()
        out = tool.sh([sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'a\\xd5b')"])
        self.assertEqual(out, "a\ufffdb")


class Pills(unittest.TestCase):
    def test_a_hand_set_pill_expires_at_the_next_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            calls = Path(tmp) / "calls"
            fake = Path(tmp) / "cmux"
            fake.write_text(f'#!/bin/sh\nprintf "%s|" "$@" >> {calls}; echo >> {calls}\n')
            fake.chmod(0o755)
            env = {**os.environ, "CMUX_WORKSPACE_ID": "ws", "REPORT_STATE": tmp, "PATH": f"{tmp}:{os.environ['PATH']}"}

            def run(*args: str) -> None:
                subprocess.run([sys.executable, str(SCRIPTS / "report.py"), *args], env=env, check=True)

            run("status", "short", "gone soon", "--ttl", "0")
            run("status", "long", "stays")
            run("set", "1/2", "anything")  # any report command expires what is due
            log = calls.read_text()
            self.assertIn("clear-status|short|", log)
            self.assertNotIn("clear-status|long|", log)
            run("unstatus", "long")
            self.assertEqual(json.loads((Path(tmp) / "ws.json").read_text()), {})


class Runner(unittest.TestCase):
    """tests/run.py, copied beside two modules of its own: it never runs over this module."""

    def suite(self) -> Path:
        tmp = tempfile.TemporaryDirectory(dir=harness.scratch())
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        shutil.copy(Path(__file__).with_name("run.py"), root / "run.py")
        for name in ("a", "b"):  # each passes only under run.py, whose guard its children inherit
            (root / f"test_{name}.py").write_text(
                "import os, unittest\n\nclass T(unittest.TestCase):\n    def test_it(self):\n"
                "        self.assertEqual(os.environ.get('CAMPAIGN_RUN_PY'), '1')\n"
            )
        return root

    def run_py(self, root: Path, *args: str, nested: bool) -> tuple[int, str]:
        env = {k: v for k, v in os.environ.items() if k != "CAMPAIGN_RUN_PY"}
        if nested:
            env["CAMPAIGN_RUN_PY"] = "1"
        with subprocess.Popen(
            [sys.executable, str(root / "run.py"), "-j", "1", *args],
            cwd=root,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=True,
        ) as p:
            try:
                out, _ = p.communicate(timeout=120)
            finally:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(p.pid, signal.SIGKILL)  # nothing it started outlives the test
        return p.returncode, out

    def test_a_test_list_quoted_as_one_argument_runs_and_a_name_matching_no_test_fails(self) -> None:
        """A6: `run.py 'test_a test_b'` runs both; a name in the list that matches no test exits 2."""
        root = self.suite()
        code, out = self.run_py(root, "test_a test_b", nested=False)
        self.assertEqual(code, 0, out)
        self.assertIn("Ran 2 tests", out)
        code, out = self.run_py(root, "test_a test_nope", nested=False)
        self.assertEqual(code, 2, out)
        self.assertIn("run.py: no test id starts with 'test_nope'", out)

    def test_an_argument_naming_no_test_id_fails_the_run(self) -> None:
        """F17: an empty or whitespace-only argument exits 2 instead of running every test."""
        root = self.suite()
        for arg in (" ", ""):
            code, out = self.run_py(root, "test_a", arg, nested=False)
            self.assertEqual(code, 2, out)
            self.assertIn(f"run.py: {arg!r} names no test id", out)

    def test_no_test_clears_the_guard_for_the_real_run_py(self) -> None:
        """F16: a command that clears CAMPAIGN_RUN_PY runs a copy of run.py beside no test, never the
        suite's own (the 2026-12-07 incident's shape)."""
        cleared = re.compile(r"CAMPAIGN_RUN_PY\S*\s+python3\s+(\S+)")
        real = re.compile(r"\{RUN_PY\}|tests/run\.py|with_name\(.run\.py.\)")
        found = [
            f"{path.name}:{n}"
            for path in sorted(Path(__file__).parent.glob("test_*.py"))
            for n, line in enumerate(path.read_text().splitlines(), 1)
            if (m := cleared.search(line)) and real.search(m.group(1))
        ]
        self.assertEqual(found, [])

    def test_a_run_py_started_under_another_refuses(self) -> None:
        """A test that runs run.py must not recurse: a nested run.py exits 2 and runs nothing."""
        code, out = self.run_py(self.suite(), "test_a", nested=True)
        self.assertEqual(code, 2, out)
        self.assertIn("run.py: refusing to run inside run.py (CAMPAIGN_RUN_PY is set)", out)
        self.assertNotIn("Ran ", out)


if __name__ == "__main__":
    unittest.main()
