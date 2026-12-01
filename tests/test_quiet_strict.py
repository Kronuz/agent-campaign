"""A strict hold through its states on each kind of host: where cores split it takes its own and light
holds run beside it on the others; where they can't, it drains light work as an exclusive hold does.
One test per state, each on both hosts (the journal's lifecycle table)."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import time
import unittest
from collections.abc import Iterator
from pathlib import Path
from unittest import mock

import harness  # noqa: F401  # first: it puts the tools' directory on sys.path
import quiet
from harness import scratch

STRICT, LIGHT = "2,3", "0,1"  # a 4-CPU host's strict set and the light set beside it
HOSTS = ("split", "unsplit")


class StrictByHost(unittest.TestCase):
    """quiet's rules called directly, on a faked 4-CPU host: "split" pins cores (Linux's affinity, a
    strict set of 2,3); "unsplit" can't (macOS)."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(dir=scratch())
        self.addCleanup(tmp.cleanup)
        env = {"QUIET_DISK_MIN_GB": "0", "QUIET_MIN_MEM_GB": "0", "QUIET_MAX_LOAD": "1000", "QUIET_LOAD_WAIT": "10"}
        env.update(QUIET_STRICT_CPUS=STRICT, QUIET_LIGHT_SLOTS="8")
        for patch in (
            mock.patch.object(quiet, "DIR", Path(tmp.name)),
            mock.patch.object(quiet, "NCPU", 4),
            mock.patch.dict(os.environ, env),
            mock.patch.object(quiet, "load1", lambda: 0),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        os.environ.pop("QUIET_PAUSE", None)

    @contextlib.contextmanager
    def host(self, kind: str) -> Iterator[None]:
        """KIND's host, its quiet directory emptied first."""
        for path in quiet.DIR.iterdir():
            path.unlink()
        with self.subTest(host=kind), mock.patch.object(quiet, "PIN", "affinity" if kind == "split" else ""):
            yield

    def light(self, name: str = "N") -> tuple[tuple[str, str] | None, str]:
        """A light request's answer: its cores ("" for every core), or None and why it waits."""
        return quiet.try_hold(name, "light", False, time.time())

    def strict(
        self, start: float | None = None, thermal: quiet.Thermal | None = None
    ) -> tuple[tuple[str, str] | None, str]:
        return quiet.try_hold("S", "strict", False, time.time() if start is None else start, thermal)

    def marker(self, name: str, level: str = "light") -> None:
        quiet.put(quiet.DIR / name, [("pid", 0), ("until", int(time.time()) + 600), ("level", level)])

    def test_the_host_kind_is_one_definition(self) -> None:
        for kind in HOSTS:
            with self.host(kind):
                self.assertEqual(quiet.splits_cores(), kind == "split")
                self.assertEqual(quiet.strict_set(False), STRICT if kind == "split" else "")

    def test_requested(self) -> None:
        """Its request queues ahead of new light work: on the other cores where they split, else not at all
        (a light request that waited QUIET_STARVE_MIN still goes first while it only waits)."""
        for kind in HOSTS:
            with self.host(kind):
                self.assertEqual(quiet.claim_name("S", 10, "measure", "strict", False), "")
                self.assertEqual(
                    quiet.get(quiet.read(quiet.DIR / "S.pending"), "cpus"), STRICT if kind == "split" else ""
                )
                self.marker("M.starving")
                if kind == "split":
                    self.assertEqual(self.light(), ((LIGHT, ""), ""))
                else:
                    self.assertEqual(self.light(), (None, "a strict hold has the machine"))
                    self.assertEqual(self.light("M"), (("", ""), ""))

    def test_waiting_for_light_holds(self) -> None:
        """It waits for light holds on its cores where they split, else for every light hold."""
        for kind in HOSTS:
            with self.host(kind):
                quiet.write_hold("L", 10, "a build", 0, "light")  # on every core
                if kind == "split":
                    self.assertEqual(self.strict(), (None, "light holds on its cores"))
                    quiet.write_hold("L", 10, "a build", 0, "light", cpus=LIGHT)
                    self.assertEqual(self.strict(), ((STRICT, ""), ""))  # beside it, on its own cores
                else:
                    self.assertEqual(self.strict(), (None, "behind 1 light hold"))
                    quiet.write_hold("M", 10, "a test", 0, "light")
                    self.assertEqual(self.strict(), (None, "behind 2 light holds"))

    def test_load_settle(self) -> None:
        """Where cores split, the load is the light set's; else it waits for the load to settle, at most
        QUIET_LOAD_WAIT minutes."""
        for kind in HOSTS:
            with self.host(kind), mock.patch.object(quiet, "load1", lambda: quiet.QUARTER):
                if kind == "split":
                    self.assertEqual(self.strict(), ((STRICT, ""), ""))
                else:
                    self.assertEqual(self.strict(), (None, f"load {quiet.QUARTER} settling"))
                    self.assertEqual(self.strict(start=time.time() - 601), (("", ""), ""))

    def test_thermal_wait(self) -> None:
        """At its turn it waits for the CPU speed limit on both hosts; meanwhile light work goes to the other
        cores where they split, else waits."""
        hot = mock.Mock(spec=quiet.Thermal)
        hot.gate.return_value = "CPU speed limit 60%"
        for kind in HOSTS:
            with self.host(kind):
                self.assertEqual(quiet.claim_name("S", 10, "measure", "strict", False), "")
                self.assertEqual(self.strict(thermal=hot), (None, "CPU speed limit 60%"))
                self.assertEqual(
                    self.light(), ((LIGHT, ""), "") if kind == "split" else (None, "a strict hold has the machine")
                )

    def test_running(self) -> None:
        """Running, it leaves the other cores to light work where they split; else no light hold starts, a
        long-waiting one included, and `list` shows it as the exclusive hold it acts as."""
        for kind in HOSTS:
            with self.host(kind):
                quiet.write_hold("S", 10, "measure", 0, "strict", cpus=quiet.strict_set(False))
                self.marker("M.starving")
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    whole = quiet.show_holds(True) == 0
                if kind == "split":
                    self.assertEqual((self.light(), self.light("M")), (((LIGHT, ""), ""), ((LIGHT, ""), "")))
                    self.assertIn(f"S [strict cpus {STRICT}]", out.getvalue())
                else:
                    refused = (None, "a strict hold has the machine")
                    self.assertEqual((self.light(), self.light("M")), (refused, refused))
                    self.assertIn("S [exclusive]", out.getvalue())
                self.assertEqual(whole, kind == "unsplit")

    def test_ended(self) -> None:
        """Once it ends, a light request gets every core on both hosts."""
        for kind in HOSTS:
            with self.host(kind):
                quiet.write_hold("S", 10, "measure", 0, "strict", cpus=quiet.strict_set(False))
                quiet.drop(quiet.DIR / "S")
                self.assertEqual(self.light(), (("", ""), ""))

    def test_pausing_keeps_its_own_rule(self) -> None:
        """QUIET_PAUSE=1 where cores can't split pauses light holds instead of waiting for them, as before."""
        with self.host("unsplit"), mock.patch.dict(os.environ, {"QUIET_PAUSE": "1"}):
            quiet.write_hold("L", 10, "a build", 0, "light")
            quiet.append(quiet.DIR / "L", "pausable=1")
            self.assertEqual(self.strict(), (("", "1"), ""))


QUIET = Path(quiet.__file__).resolve()
CHILD = "import sys; sys.path.insert(0, sys.argv[1]); import quiet; quiet.PIN = 'affinity'; print(quiet.NCPU, quiet.strict_set(False, {}))"


class HostKindInputs(unittest.TestCase):
    """The host kind (NCPU, PIN, strict_set) reads the host only, and QUIET_STRICT_CPUS: no other
    environment, PATH or interpreter option a job carries changes what its quiet answers."""

    def test_a_cpu_count_setting_leaves_the_host_kind_alone(self) -> None:
        env = {k: v for k, v in os.environ.items() if k not in ("QUIET_STRICT_CPUS", "PYTHON_CPU_COUNT")}
        with mock.patch.object(quiet, "PIN", "affinity"):
            host = f"{quiet.NCPU} {quiet.strict_set(False, {})}".strip()
        cases: list[tuple[str, list[str], dict[str, str]]] = [
            ("PYTHON_CPU_COUNT=1", [], {"PYTHON_CPU_COUNT": "1"}),  # 3.13+ reads both into os.cpu_count
            ("-X cpu_count=1", ["-X", "cpu_count=1"], {}),
            ("PATH empty", [], {"PATH": ""}),
        ]
        for how, flags, extra in cases:
            with self.subTest(how):
                argv = [sys.executable, *flags, "-c", CHILD, str(QUIET.parent)]
                out = subprocess.run(argv, env={**env, **extra}, capture_output=True, text=True, check=True).stdout
                self.assertEqual(out.strip(), host)

    def test_freebsds_pin_is_its_cpuset_by_path(self) -> None:
        for there, which in ((True, None), (False, "/usr/local/bin/cpuset")):
            with self.subTest(usr_bin_cpuset=there, on_path=which):
                spec = importlib.util.spec_from_file_location("quiet_on_freebsd", QUIET)
                assert spec is not None and spec.loader is not None
                module = importlib.util.module_from_spec(spec)
                with contextlib.ExitStack() as stack:  # no parenthesized `with` on 3.9
                    stack.enter_context(mock.patch.object(sys, "platform", "freebsd14"))
                    cpuset = {"/usr/bin/cpuset"} if there else set()
                    stack.enter_context(mock.patch("os.path.exists", mock.Mock(side_effect=cpuset.__contains__)))
                    stack.enter_context(mock.patch("shutil.which", mock.Mock(return_value=which)))
                    spec.loader.exec_module(module)
                self.assertEqual(module.PIN, "cpuset" if there else "")

    def test_a_cpuset_command_runs_by_path(self) -> None:
        ran: list[list[str]] = []

        def spawn(cmd: list[str], group: bool) -> subprocess.Popen[bytes]:
            ran.append(cmd)
            raise FileNotFoundError(cmd[0])

        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(quiet, "PIN", "cpuset"))
            stack.enter_context(mock.patch.object(quiet, "spawn", spawn))
            stack.enter_context(mock.patch.dict(os.environ, {"PATH": ""}))
            stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
            quiet.execute(["true"], name="S", minutes=1, light=False, cpus="2,3", deadline=None)
        self.assertEqual(ran, [["/usr/bin/cpuset", "-l", "2,3", "true"]])


if __name__ == "__main__":
    unittest.main()
