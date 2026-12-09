"""A job in a shared build slot builds against the FetchContent pins its own commit names. FetchContent
follows a pin change in a kept build tree by itself; what detaches a dependency from its pin is a cache
entry an earlier job's configure left (-DFETCHCONTENT_SOURCE_DIR_<NAME>, FULLY_DISCONNECTED,
UPDATES_DISCONNECTED). Before a slot job runs, the runner empties those (`attach_pins`); a job whose
pins match keeps the dependency's build."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from harness import CampaignCase, campaign_module

HAS_CMAKE = bool(shutil.which("cmake"))
DEP = (
    "cmake_minimum_required(VERSION 3.16)\nproject(dep NONE)\n"
    "add_custom_target(dep_print ALL COMMAND ${CMAKE_COMMAND} -P ${CMAKE_CURRENT_SOURCE_DIR}/print.cmake)\n"
)
CONFIGURE = "cmake -S . -B build >/dev/null"
BUILD = f"{CONFIGURE} && cmake --build build"


def project(dep: Path, pin: str, policy: str) -> str:
    """A project whose build prints the value of dependency DEP at PIN; POLICY its CMake minimum (3.30:
    FetchContent populates directly, 3.16: through a sub-build)."""
    return (
        f"cmake_minimum_required(VERSION {policy})\nproject(main NONE)\ninclude(FetchContent)\n"
        f"FetchContent_Declare(dep GIT_REPOSITORY {dep} GIT_TAG {pin})\nFetchContent_MakeAvailable(dep)\n"
    )


@unittest.skipUnless(HAS_CMAKE, "needs cmake")
class Pins(CampaignCase):
    """Real CMake: jobs at commits pinning a local dependency at P1 (it prints "DEP VALUE one") or P2
    ("two"), one after another in slot s."""

    POLICY = "3.16"

    def setUp(self) -> None:
        super().setUp()
        self.dep = self.repo("dep", {"CMakeLists.txt": DEP, "print.cmake": 'message("DEP VALUE one")\n'})
        self.p1 = self.git(self.dep, "rev-parse", "HEAD")
        self.p2 = self.commit(self.dep, {"print.cmake": 'message("DEP VALUE two")\n'}, "two")
        pinned = {pin: project(self.dep, pin, self.POLICY) for pin in (self.p1, self.p2)}
        self.x = self.commit(self.home, {"CMakeLists.txt": pinned[self.p1]}, "pin P1")
        self.y = self.commit(self.home, {"CMakeLists.txt": pinned[self.p2]}, "pin P2")
        self.x2 = self.commit(self.home, {"CMakeLists.txt": pinned[self.p1], "README.md": "x2\n"}, "pin P1 again")
        self.y2 = self.commit(self.home, {"CMakeLists.txt": pinned[self.p2], "README.md": "y2\n"}, "pin P2 again")
        self.tree = self.root / "jobs" / "slots" / "s" / "build"

    def run_at(self, commit: str, cmd: str = BUILD, *args: str) -> str:
        """A job at COMMIT in slot s, run now even if an identical one passed: its log, once it passed."""
        submit = ("job", "submit", "--slot", "s", "--commit", commit, "--sync", "--force")
        r = self.run_cli(self.home, *submit, *args, "--", cmd)
        jid = r.out.split()[0] if r.out.split() else ""
        log = self.root / "jobs" / jid / "a1" / "log"
        text = log.read_text() if log.exists() else r.text
        self.assertEqual(json.loads((self.root / "jobs" / jid / "state.json").read_text())["state"], "done", text)
        return text

    def values(self, log: str) -> list[str]:
        """The values the dependency printed in LOG."""
        return [x.split("DEP VALUE ", 1)[1].strip() for x in log.splitlines() if "DEP VALUE " in x]

    def orders(self) -> tuple[tuple[str, str, str, str, str], ...]:
        """Both orders: (first commit, its pin, the next commit, its value, the first's value)."""
        return ((self.x, self.p1, self.y, "two", "one"), (self.y, self.p2, self.x2, "one", "two"))

    def test_a1_each_job_builds_its_own_pin_in_both_orders(self) -> None:
        """X (P1), Y (P2), X again: each job's build prints its own pin's value."""
        self.assertEqual(self.values(self.run_at(self.x)), ["one"])
        self.assertEqual(self.values(self.run_at(self.y)), ["two"])
        self.assertEqual(self.values(self.run_at(self.x2)), ["one"])

    def test_a1_an_earlier_jobs_source_override_does_not_outlive_it(self) -> None:
        """Detent's msg-316 shape: a job took the dependency from its --ref through
        -DFETCHCONTENT_SOURCE_DIR_DEP, which the tree's cache keeps; the next job, at the other pin,
        passes nothing and prints its own pin's value, in both orders."""
        for first, pin, nxt, value, _ in self.orders():
            shutil.rmtree(self.tree, ignore_errors=True)
            cmd = f'{CONFIGURE} -DFETCHCONTENT_SOURCE_DIR_DEP="$JOB_REF_DEP" && cmake --build build'
            self.run_at(first, cmd, "--ref", f"dep={self.dep}@{pin}")
            log = self.run_at(nxt)
            self.assertEqual(self.values(log), [value], log)
            self.assertIn("campaign: emptied in build, for this job's own pins: FETCHCONTENT_SOURCE_DIR_DEP=", log)

    def test_a1_an_earlier_jobs_disconnected_mode_does_not_outlive_it(self) -> None:
        """A job configured with -DFETCHCONTENT_FULLY_DISCONNECTED=ON (no update), then one at the other
        pin passing nothing prints its own pin's value, in both orders."""
        for first, _, nxt, value, theirs in self.orders():
            shutil.rmtree(self.tree, ignore_errors=True)
            self.run_at(first)
            log = self.run_at(first, f"{CONFIGURE} -DFETCHCONTENT_FULLY_DISCONNECTED=ON && cmake --build build")
            self.assertEqual(self.values(log), [theirs], log)
            log = self.run_at(nxt)
            self.assertEqual(self.values(log), [value], log)
            self.assertIn("FETCHCONTENT_FULLY_DISCONNECTED=ON", log)

    def test_a2_a_job_whose_pins_match_keeps_the_dependencys_build(self) -> None:
        """X (P1), then X2 (another commit, the same pin): no line from the runner, the dependency's
        checkout is the same clone (its .git and an untracked file in it stay) and its build state (a
        file put in its build directory) stays."""
        self.run_at(self.x)
        deps = self.tree / "_deps"
        for path in (deps / "dep-src" / "marker", deps / "dep-build" / "marker"):
            path.write_text("kept\n")
        clone = (deps / "dep-src" / ".git").stat().st_ino
        log = self.run_at(self.x2)
        self.assertEqual(self.values(log), ["one"])
        self.assertNotIn("campaign: emptied", log)
        self.assertEqual((deps / "dep-src" / ".git").stat().st_ino, clone)
        self.assertTrue((deps / "dep-src" / "marker").exists() and (deps / "dep-build" / "marker").exists())

    def test_a2_a_job_that_passes_the_same_override_again_keeps_its_build(self) -> None:
        """Two jobs that each take the dependency from the same --ref: the second's configure sets the
        emptied entry again, and the dependency's build state stays."""
        cmd = f'{CONFIGURE} -DFETCHCONTENT_SOURCE_DIR_DEP="$JOB_REF_DEP" && cmake --build build'
        self.assertEqual(self.values(self.run_at(self.x, cmd, "--ref", f"dep={self.dep}@{self.p2}")), ["two"])
        marker = self.tree / "_deps" / "dep-build" / "marker"
        marker.write_text("kept\n")
        log = self.run_at(self.y2, cmd, "--ref", f"dep={self.dep}@{self.p2}")
        self.assertEqual(self.values(log), ["two"])
        self.assertTrue(marker.exists())


class DirectPins(Pins):
    """The same with FetchContent's direct population (policy CMP0168, CMake 3.30 and later)."""

    POLICY = "3.30"

    def setUp(self) -> None:
        words = subprocess.run(["cmake", "--version"], capture_output=True, text=True).stdout.split()
        if len(words) < 3 or tuple(int(x) for x in words[2].split(".")[:2]) < (3, 30):
            self.skipTest("needs CMake 3.30")
        super().setUp()


class Attach(unittest.TestCase):
    """attach_pins on written caches: no CMake needed."""

    def setUp(self) -> None:
        self.module = campaign_module()
        self.dir = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.dir, True)
        patch = mock.patch.dict(os.environ, {"CAMPAIGN_JOBS": str(self.dir / "jobs")})
        patch.start()
        self.addCleanup(patch.stop)
        self.slot = self.dir / "jobs" / "slots" / "s"
        self.slot.mkdir(parents=True)
        self.said: list[str] = []

    def cache(self, rel: str, *entries: str) -> Path:
        tree = self.slot / rel
        tree.mkdir(parents=True)
        (tree / "CMakeCache.txt").write_text("\n".join([f"CMAKE_CACHEFILE_DIR:INTERNAL={tree}", *entries]) + "\n")
        return tree / "CMakeCache.txt"

    def test_each_detaching_entry_is_emptied_to_its_default_and_named(self) -> None:
        cache = self.cache(
            "build",
            "//Where dep comes from",
            "FETCHCONTENT_SOURCE_DIR_JOURNAL:PATH=/slot/ref-journal",
            "FETCHCONTENT_SOURCE_DIR_TASK:PATH=",
            "FETCHCONTENT_FULLY_DISCONNECTED:BOOL=ON",
            "FETCHCONTENT_UPDATES_DISCONNECTED:BOOL=OFF",
            "FETCHCONTENT_UPDATES_DISCONNECTED_TASK:BOOL=1",
            "FETCHCONTENT_BASE_DIR:PATH=/elsewhere",
            "FETCHCONTENT_QUIET:BOOL=ON",
        )
        self.module.attach_pins(self.slot, self.said.append)
        self.assertEqual(
            cache.read_text().splitlines()[1:],
            [
                "//Where dep comes from",
                "FETCHCONTENT_SOURCE_DIR_JOURNAL:PATH=",
                "FETCHCONTENT_SOURCE_DIR_TASK:PATH=",
                "FETCHCONTENT_FULLY_DISCONNECTED:BOOL=OFF",
                "FETCHCONTENT_UPDATES_DISCONNECTED:BOOL=OFF",
                "FETCHCONTENT_UPDATES_DISCONNECTED_TASK:BOOL=OFF",
                "FETCHCONTENT_BASE_DIR:PATH=/elsewhere",
                "FETCHCONTENT_QUIET:BOOL=ON",
            ],
        )
        self.assertEqual(
            self.said,
            [
                "campaign: emptied in build, for this job's own pins: FETCHCONTENT_SOURCE_DIR_JOURNAL=/slot/ref-journal, "
                "FETCHCONTENT_FULLY_DISCONNECTED=ON, FETCHCONTENT_UPDATES_DISCONNECTED_TASK=1"
            ],
        )

    def test_a_cache_without_one_is_not_rewritten(self) -> None:
        cache = self.cache(
            "out/release", "FETCHCONTENT_SOURCE_DIR_JOURNAL:PATH=", "FETCHCONTENT_FULLY_DISCONNECTED:BOOL=OFF"
        )
        os.utime(cache, ns=(1, 1))
        self.module.attach_pins(self.slot, self.said.append)
        self.assertEqual((self.said, cache.stat().st_mtime_ns), ([], 1))

    def test_every_tree_in_the_slot_is_attached(self) -> None:
        first = self.cache("build", "FETCHCONTENT_SOURCE_DIR_X:PATH=/a")
        second = self.cache("ref-lib/build", "FETCHCONTENT_SOURCE_DIR_Y:PATH=/b")
        self.module.attach_pins(self.slot, self.said.append)
        self.assertIn("FETCHCONTENT_SOURCE_DIR_X:PATH=\n", first.read_text())
        self.assertIn("FETCHCONTENT_SOURCE_DIR_Y:PATH=\n", second.read_text())
        self.assertEqual(len(self.said), 2)


if __name__ == "__main__":
    unittest.main()
