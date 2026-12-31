"""A quest check's build and behavioral flag: `check_spec` carries them into the job `verify` queues,
as `job submit --build` and `--behavioral` do; a check with neither queues as before."""

from __future__ import annotations

import unittest
from pathlib import Path

from harness import campaign_module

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


if __name__ == "__main__":
    unittest.main()
