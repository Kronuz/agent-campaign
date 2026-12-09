"""A job in a shared build slot builds against the FetchContent pins its own commit names. FetchContent
follows a pin change in a kept build tree by itself; what detaches a dependency from its pin is a cache
entry an earlier job's configure left (-DFETCHCONTENT_SOURCE_DIR_<NAME>, TRY_FIND_PACKAGE_MODE,
FULLY_DISCONNECTED, UPDATES_DISCONNECTED). Before a slot job runs, the runner removes those from the
cache (`attach_pins`), so the configure sees a fresh tree's defaults: the job's own -C or the project's
own cache default holds, and a job whose pins match keeps the dependency's build."""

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
            self.assertIn(
                "campaign: removed from build's cache, for this job's own pins: FETCHCONTENT_SOURCE_DIR_DEP=", log
            )

    def test_a1_an_earlier_jobs_disconnected_mode_does_not_outlive_it(self) -> None:
        """A job configured with -DFETCHCONTENT_FULLY_DISCONNECTED=ON (no update), in both orders, or with
        UPDATES_DISCONNECTED_DEP (no update on a pin change before CMake 3.27), in one; the next job, at
        the other pin, passes nothing and prints its own pin's value."""
        runs = [("FULLY_DISCONNECTED", order) for order in self.orders()]
        for mode, (first, _, nxt, value, theirs) in [*runs, ("UPDATES_DISCONNECTED_DEP", self.orders()[0])]:
            shutil.rmtree(self.tree, ignore_errors=True)
            self.run_at(first)
            log = self.run_at(first, f"{CONFIGURE} -DFETCHCONTENT_{mode}=ON && cmake --build build")
            self.assertEqual(self.values(log), [theirs], log)
            log = self.run_at(nxt)
            self.assertEqual(self.values(log), [value], log)
            self.assertIn(f"FETCHCONTENT_{mode}=ON", log)

    def test_a1_an_earlier_jobs_find_package_mode_does_not_outlive_it(self) -> None:
        """A job configured with -DFETCHCONTENT_TRY_FIND_PACKAGE_MODE=ALWAYS and a prefix holding dep's
        package (it prints "one"); the next job, at Y (P2), passes nothing: a fresh checkout prints "two"."""
        pkg = self.root / "pkg"
        (pkg / "lib" / "cmake" / "dep").mkdir(parents=True)
        (pkg / "lib" / "cmake" / "dep" / "depConfig.cmake").write_text('message("DEP VALUE one")\n')
        first = (
            f"{CONFIGURE} -DFETCHCONTENT_TRY_FIND_PACKAGE_MODE=ALWAYS -DCMAKE_PREFIX_PATH={pkg} && cmake --build build"
        )
        self.assertEqual(self.values(self.run_at(self.x, first)), ["one"])
        log = self.run_at(self.y)
        self.assertEqual(self.values(log), ["two"], log)
        self.assertIn("FETCHCONTENT_TRY_FIND_PACKAGE_MODE=ALWAYS", log)

    def test_a1_a_jobs_initial_cache_override_holds_on_every_run(self) -> None:
        """A job at a commit pinning P1 takes dep from its --ref at P2 through an initial cache (-C, a
        set(... CACHE PATH "") without FORCE), twice: a fresh checkout prints "two" both times."""
        init = 'set(FETCHCONTENT_SOURCE_DIR_DEP "$ENV{JOB_REF_DEP}" CACHE PATH "")\n'
        c1 = self.commit(self.home, {"CMakeLists.txt": project(self.dep, self.p1, self.POLICY), "init.cmake": init})
        c2 = self.commit(self.home, {"README.md": "c2\n"}, "c2")
        cmd = "cmake -C init.cmake -S . -B build >/dev/null && cmake --build build"
        self.assertEqual(self.values(self.run_at(c1, cmd, "--ref", f"dep={self.dep}@{self.p2}")), ["two"])
        log = self.run_at(c2, cmd, "--ref", f"dep={self.dep}@{self.p2}")
        self.assertEqual(self.values(log), ["two"], log)

    def test_a1_a_projects_own_source_dir_default_holds_in_a_kept_tree(self) -> None:
        """A commit whose CMakeLists sets FETCHCONTENT_SOURCE_DIR_DEP's default to its vendored copy (a
        cache default, not FORCE): a fresh checkout prints "vendored"; so does the second job in the slot."""
        lists = (
            f"cmake_minimum_required(VERSION {self.POLICY})\nproject(main NONE)\n"
            'set(FETCHCONTENT_SOURCE_DIR_DEP "${CMAKE_CURRENT_SOURCE_DIR}/vendored" CACHE PATH "")\n'
            f"include(FetchContent)\nFetchContent_Declare(dep GIT_REPOSITORY {self.dep} GIT_TAG {self.p1})\n"
            "FetchContent_MakeAvailable(dep)\n"
        )
        vendored = {"vendored/CMakeLists.txt": DEP, "vendored/print.cmake": 'message("DEP VALUE vendored")\n'}
        v1 = self.commit(self.home, {"CMakeLists.txt": lists, **vendored}, "vendored")
        v2 = self.commit(self.home, {"README.md": "v2\n"}, "v2")
        self.assertEqual(self.values(self.run_at(v1)), ["vendored"])
        log = self.run_at(v2)
        self.assertEqual(self.values(log), ["vendored"], log)

    def test_a1_a_build_only_job_after_an_override_builds_its_own_pin(self) -> None:
        """A job at X configures with its --ref (P2) as the source; the next, at X2 (P1), only builds: the
        rewritten cache reconfigures it, so it prints "one"."""
        cmd = f'{CONFIGURE} -DFETCHCONTENT_SOURCE_DIR_DEP="$JOB_REF_DEP" && cmake --build build'
        self.assertEqual(self.values(self.run_at(self.x, cmd, "--ref", f"dep={self.dep}@{self.p2}")), ["two"])
        log = self.run_at(self.x2, "cmake --build build")
        self.assertEqual(self.values(log), ["one"], log)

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
        self.assertNotIn("campaign: removed", log)
        self.assertEqual((deps / "dep-src" / ".git").stat().st_ino, clone)
        self.assertTrue((deps / "dep-src" / "marker").exists() and (deps / "dep-build" / "marker").exists())

    def test_a2_a_job_that_passes_the_same_override_again_keeps_its_build(self) -> None:
        """Two jobs that each take the dependency from the same --ref: the second's configure sets the
        removed entry again, and the dependency's build state stays."""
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

    def test_each_detaching_entry_is_removed_with_its_help_and_properties_and_named(self) -> None:
        cache = self.cache(
            "build",
            "//Where journal comes from",
            "//  (a second help line)",
            "FETCHCONTENT_SOURCE_DIR_JOURNAL:PATH=/slot/ref-journal",
            "",
            "//Where task comes from",
            "FETCHCONTENT_SOURCE_DIR_TASK:PATH=",
            "FETCHCONTENT_TRY_FIND_PACKAGE_MODE:STRING=ALWAYS",
            "FETCHCONTENT_FULLY_DISCONNECTED:BOOL=ON",
            "FETCHCONTENT_UPDATES_DISCONNECTED:BOOL=OFF",
            "FETCHCONTENT_UPDATES_DISCONNECTED_TASK:BOOL=1",
            "FETCHCONTENT_BASE_DIR:PATH=/elsewhere",
            "FETCHCONTENT_QUIET:BOOL=ON",
            "FETCHCONTENT_SOURCE_DIR_JOURNAL-ADVANCED:INTERNAL=1",
            "FETCHCONTENT_TRY_FIND_PACKAGE_MODE-STRINGS:INTERNAL=ALWAYS;OPT_IN;NEVER",
            "FETCHCONTENT_SOURCE_DIR_TASK-ADVANCED:INTERNAL=1",
        )
        self.module.attach_pins(self.slot, self.said.append)
        self.assertEqual(
            cache.read_text().splitlines()[1:],
            [
                "",
                "//Where task comes from",
                "FETCHCONTENT_SOURCE_DIR_TASK:PATH=",
                "FETCHCONTENT_UPDATES_DISCONNECTED:BOOL=OFF",
                "FETCHCONTENT_BASE_DIR:PATH=/elsewhere",
                "FETCHCONTENT_QUIET:BOOL=ON",
                "FETCHCONTENT_SOURCE_DIR_TASK-ADVANCED:INTERNAL=1",
            ],
        )
        self.assertEqual(
            self.said,
            [
                "campaign: removed from build's cache, for this job's own pins: "
                "FETCHCONTENT_SOURCE_DIR_JOURNAL=/slot/ref-journal, FETCHCONTENT_TRY_FIND_PACKAGE_MODE=ALWAYS, "
                "FETCHCONTENT_FULLY_DISCONNECTED=ON, FETCHCONTENT_UPDATES_DISCONNECTED_TASK=1"
            ],
        )

    def test_a_cache_without_one_is_not_rewritten(self) -> None:
        cache = self.cache(
            "out/release",
            "FETCHCONTENT_SOURCE_DIR_JOURNAL:PATH=",
            "FETCHCONTENT_FULLY_DISCONNECTED:BOOL=OFF",
            "FETCHCONTENT_TRY_FIND_PACKAGE_MODE:STRING=OPT_IN",
            "FETCHCONTENT_SOURCE_DIR_JOURNAL-ADVANCED:INTERNAL=1",
            "FETCHCONTENT_UPDATES_DISCONNECTED_JOURNAL-ADVANCED:INTERNAL=1",
        )
        os.utime(cache, ns=(1, 1))
        self.module.attach_pins(self.slot, self.said.append)
        self.assertEqual((self.said, cache.stat().st_mtime_ns), ([], 1))

    def test_every_tree_in_the_slot_is_attached(self) -> None:
        first = self.cache("build", "FETCHCONTENT_SOURCE_DIR_X:PATH=/a")
        second = self.cache("ref-lib/build", "FETCHCONTENT_SOURCE_DIR_Y:PATH=/b")
        self.module.attach_pins(self.slot, self.said.append)
        self.assertNotIn("FETCHCONTENT_SOURCE_DIR_X:", first.read_text())
        self.assertNotIn("FETCHCONTENT_SOURCE_DIR_Y:", second.read_text())
        self.assertEqual(len(self.said), 2)


if __name__ == "__main__":
    unittest.main()
