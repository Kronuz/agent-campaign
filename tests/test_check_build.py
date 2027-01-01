"""A quest check's build and behavioral flag: `check_spec` carries them into the job `verify` queues,
as `job submit --build` and `--behavioral` do; a check with neither queues as before."""

from __future__ import annotations

import json
import os
import re
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import harness  # noqa: F401  # first: it puts the tools' directory on sys.path
from harness import CampaignCase, campaign_module
from test_behavioral_holds import stub_pmset

COMMIT = "0" * 40
SOAK: dict[str, object] = {"name": "soak16", "level": "strict", "minutes": 10, "cmd": "./build/soak 16", "later": True}


class CheckBuildSpec(unittest.TestCase):
    def setUp(self) -> None:
        self.tool = campaign_module()
        self.repo = Path("/nonexistent/check-build-repo")

    def spec_of(self, **extra: object) -> dict[str, object]:
        return self.tool.reuse.check_spec(self.repo, COMMIT, {**SOAK, **extra})

    def test_a2_a_check_without_build_or_behavioral_keeps_its_spec_and_reuse_key(self) -> None:
        none: dict[str, str] = {}
        before: dict[str, object] = {
            "repo": str(self.repo),
            "commit": COMMIT,
            "refs": none,
            "cmd": "./build/soak 16",
            "cwd": "",
            "level": "strict",
            "env": none,
            "scripts": none,
        }
        spec = self.spec_of()
        self.assertEqual(spec, before)
        self.assertEqual(self.tool.reuse.shape(spec), self.tool.reuse.shape(before))
        self.assertEqual(self.spec_of(inputs=["src/**"]), {**before, "inputs": ["src/**"]})

    def test_a1_a_check_build_is_the_spec_build_and_its_level_stays_the_commands(self) -> None:
        spec = self.spec_of(build="cmake -S . -B build && cmake --build build")
        self.assertEqual(spec["build"], "cmake -S . -B build && cmake --build build")
        self.assertEqual((spec["cmd"], spec["level"]), ("./build/soak 16", "strict"))
        self.assertNotEqual(self.tool.reuse.shape(spec), self.tool.reuse.shape(self.spec_of()))

    def test_a3_a_changed_build_is_another_job_identity(self) -> None:
        one = self.tool.reuse.shape(self.spec_of(build="make -C build"))
        other = self.tool.reuse.shape(self.spec_of(build="make -C build soak"))
        self.assertNotEqual(one, other)

    def test_a4_a_behavioral_check_queues_as_strict_behavioral(self) -> None:
        spec = self.spec_of(behavioral=True)
        self.assertEqual(spec["level"], "strict")
        self.assertEqual(spec["env"], {"QUIET_BEHAVIORAL": "1"})
        self.assertTrue(self.tool.runner.behavioral(spec))
        self.assertFalse(self.tool.runner.behavioral(self.spec_of()))
        self.assertNotEqual(self.tool.reuse.shape(spec), self.tool.reuse.shape(self.spec_of()))


# the build writes what the command reads: the command passes only when the build ran first, here
BUILD = "python3 -c \"open('built.out', 'w').write('built')\""
READS_BUILD = "python3 -c \"import sys; sys.exit(open('built.out').read() != 'built')\""
PASSES = "python3 app.py"
EXITS_3 = 'python3 -c "import sys; sys.exit(3)"'


class CheckBuildJobs(CampaignCase):
    def queued(self, pid: str) -> dict[str, str]:
        """Each check `verify --all` queued, by name, with its job id."""
        out = self.ok(self.home, "verify", pid, "--all").out
        return {m[1]: m[2] for m in re.finditer(r"^(\S+): (\S+)", out, re.M)}

    def spec(self, jid: str) -> dict[str, Any]:
        return json.loads((self.root / "jobs" / jid / "spec.json").read_text())

    def check(self, pid: str, name: str) -> dict[str, Any]:
        return next(x for x in self.quest(pid)["checks"] if x["name"] == name)

    def test_a1_set_build_is_recorded_and_verify_builds_first_then_runs_the_check_at_its_level(self) -> None:
        wt = self.started("fix", files="app.py")
        names = {"--check": "gate", "--later": "soak"}
        for flag, name in names.items():
            self.ok(self.home, "set", "fix", flag, f"{name}:strict:5={READS_BUILD}", "--build", f"{name}={BUILD}")
            self.assertEqual(self.check("fix", name)["build"], BUILD)
        self.assertEqual(self.ok(self.home, "get", "fix", "build").out.splitlines(), [f"gate={BUILD}", f"soak={BUILD}"])
        self.commit(wt, {"app.py": "print(2)\n"})
        queued = self.queued("fix")
        for name in names.values():
            with self.subTest(name):
                jid = queued[name]
                spec = self.spec(jid)
                self.assertEqual((spec.get("build"), spec["cmd"], spec["level"]), (BUILD, READS_BUILD, "strict"))
                self.ok(self.home, "wait", jid, "--timeout", "90", timeout=120)
                state = self.job(jid)
                self.assertEqual((state["state"], state["exit"]), ("done", 0), state)
                self.assertEqual(state["build"]["exit"], 0, state)
                self.assertLessEqual(state["build"]["ended"], state["started"], "the build runs before the command")

    def test_a2_a_check_without_build_is_stored_printed_and_queued_as_before(self) -> None:
        wt = self.started("fix", files="app.py", check=f"unit:strict:5={PASSES}")
        self.assertEqual(self.check("fix", "unit"), {"name": "unit", "level": "strict", "minutes": 5, "cmd": PASSES})
        self.assertEqual(self.ok(self.home, "get", "fix", "check").out.strip(), f"unit:strict:5={PASSES}")
        self.assertEqual(self.ok(self.home, "get", "fix", "build").out.strip(), "")
        head = self.commit(wt, {"app.py": "print(2)\n"})
        spec = self.spec(self.queued("fix")["unit"])
        none: dict[str, str] = {}
        for key, value in {"cmd": PASSES, "level": "strict", "env": none, "commit": head, "refs": none}.items():
            self.assertEqual(spec[key], value, key)
        self.assertNotIn("build", spec)

    def test_a3_changing_a_checks_build_or_behavioral_level_is_a_check_change(self) -> None:
        self.started("fix", files="app.py", check=f"unit:strict:5={PASSES}")
        changes = [
            ["--build", f"unit={BUILD}"],  # a build added
            ["--build", "unit=make -C build"],  # changed
            ["--build", "unit="],  # removed
            ["--check", f"unit:behavioral:5={PASSES}"],  # a measurement made behavioral
            ["--check", f"unit:strict:5={PASSES}"],  # and back
        ]
        for change in changes:
            with self.subTest(change):
                before = self.check("fix", "unit")
                self.fails(self.home, "set", "fix", *change, match="gate check unit changed")
                self.assertEqual(self.check("fix", "unit"), before, "a refused change records nothing")
                self.ok(self.home, "set", "fix", *change, "--weaken", "test")
                self.assertNotEqual(self.check("fix", "unit"), before)
        history = [x for x in self.quest("fix").get("history", []) if x.get("weakened")]
        self.assertEqual(len(history), len(changes), history)

    def test_a4_a_behavioral_check_queues_as_strict_behavioral_and_a_throttled_run_keeps_its_exit(self) -> None:
        stub_pmset(self.root / "bin", "60")  # on PATH already: every job reads this limit
        self.env["QUIET_THERMAL_WAIT"] = "0"
        wt = self.started("fix", files="app.py", check=f"soak:behavioral:5={PASSES}")
        self.assertEqual(
            self.check("fix", "soak"),
            {"name": "soak", "level": "strict", "minutes": 5, "cmd": PASSES, "behavioral": True},
        )
        self.assertEqual(self.ok(self.home, "get", "fix", "check").out.strip(), f"soak:behavioral:5={PASSES}")
        self.commit(wt, {"app.py": "print(2)\n"})
        jid = self.queued("fix")["soak"]
        spec = self.spec(jid)
        self.assertEqual((spec["level"], spec["env"]), ("strict", {"QUIET_BEHAVIORAL": "1"}))
        self.ok(self.home, "wait", jid, "--timeout", "90", timeout=120)
        state = self.job(jid)
        self.assertEqual((state["state"], state["exit"]), ("done", 0), state)
        self.assertIn("a behavioral run, never a measurement", state["note"])

    def test_a5_check_runs_finds_a_failed_run_of_a_check_with_a_build_or_behavioral_flag(self) -> None:
        stub_pmset(self.root / "bin", "100")  # unthrottled: a behavioral hold waits for a hot host to cool
        # no third check: light work queued behind the drain in its slot keeps it from a lull until it is due
        wt = self.started("fix", files="app.py", check=f"built:light:5={EXITS_3}", build=f"built={BUILD}")
        self.ok(self.home, "set", "fix", "--check", f"soak:behavioral:5={EXITS_3}")
        self.commit(wt, {"app.py": "print(2)\n"})
        queued = self.queued("fix")
        for name in ("built", "soak"):
            self.run_cli(self.home, "wait", queued[name], "--timeout", "90", timeout=120)  # nonzero: it fails
            state = self.job(queued[name])
            self.assertEqual((state["state"], state.get("exit")), ("failed", 3), (name, state, self.spec(queued[name])))
        mine = {k: v for k, v in self.env.items() if k.startswith(("CAMPAIGN_", "QUIET_"))}
        with mock.patch.dict(os.environ, mine):
            m = campaign_module()
            c = m.Campaign(self.records)
            every = m.jobs.all_jobs()
            for name in ("built", "soak"):
                with self.subTest(name):
                    runs = m.evidence.check_runs(c, c.quests["fix"], f"it holds: the `{name}` check", every)
                    self.assertEqual([j["id"] for j, _ in runs], [queued[name]])


if __name__ == "__main__":
    unittest.main()
