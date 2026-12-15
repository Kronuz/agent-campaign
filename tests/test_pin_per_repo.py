"""`campaign pin --repo R` runs R's own pin check (`pin_check.REPO`), never the home's `pin_check`."""

from __future__ import annotations

from pathlib import Path

from harness import CampaignCase

PINS = "dep GIT_TAG v1.2.3\nproject(x)\n"


class PinPerRepo(CampaignCase):
    def bump(self, repo: Path, tag: str) -> str:
        return self.commit(repo, {"CMakeLists.txt": PINS.replace("v1.2.3", tag)})

    def setUp(self) -> None:
        super().setUp()
        self.commit(self.home, {"CMakeLists.txt": PINS}, "build file")
        self.lib = self.repo("lib", {"CMakeLists.txt": PINS})

    def jobs(self) -> int:
        return len(list((self.root / "jobs").glob("2*")))

    def test_a_pin_in_another_repository_runs_that_repositorys_check_there(self) -> None:
        self.ok(self.home, "config", "pin_check=test -f only_in_the_home.txt")  # fails inside lib
        self.ok(self.home, "config", "pin_check.lib=grep -q 'GIT_TAG v1.3.0' CMakeLists.txt")
        good = self.bump(self.lib, "v1.3.0")
        out = self.ok(self.home, "pin", "--repo", "../lib").out
        self.assertIn(f"pin bump {good[:12]}: recorded, pin check", out)
        (record,) = self.state()["pins"]
        self.assertEqual((record["repo"], record["commit"]), ("../lib", good))
        bad = self.bump(self.lib, "v1.4.0")
        self.fails(self.home, "pin", bad, "--repo", "../lib", match="the pin check")
        self.assertEqual(len(self.state()["pins"]), 1)

    def test_a_repository_without_a_check_records_the_note_and_runs_no_job(self) -> None:
        self.ok(self.home, "config", "pin_check=false")  # the home's check never runs for lib
        bumped = self.bump(self.lib, "v1.3.0")
        jobs = self.jobs()
        out = self.ok(self.home, "pin", "--repo", "../lib").out
        self.assertIn(f"pin bump {bumped[:12]}: recorded, no pin check for lib", out)
        self.assertEqual(self.jobs(), jobs)
        (record,) = self.state()["pins"]
        self.assertEqual((record["check"], record["note"]), ("", "no pin check for lib"))

    def test_push_refuses_where_nothing_built_the_pin(self) -> None:
        remote = self.root / "lib.git"
        self.git(self.root, "init", "-q", "--bare", "-b", "main", str(remote))
        self.git(self.lib, "remote", "add", "origin", str(remote))
        self.bump(self.lib, "v1.3.0")
        r = self.fails(self.home, "pin", "--repo", "../lib", "--push", match="nothing built this pin")
        self.assertIn("set pin_check.lib", r.err + r.out)
        self.assertEqual(self.git(self.root, "--git-dir", str(remote), "branch", "--list"), "")  # not pushed
        self.assertEqual(len(self.state()["pins"]), 1)  # still recorded

    def test_the_homes_bare_check_still_runs_for_home_pins(self) -> None:
        self.ok(self.home, "config", "pin_check=grep -q 'GIT_TAG v1.3.0' CMakeLists.txt")
        good = self.bump(self.home, "v1.3.0")
        self.assertIn("pin check", self.ok(self.home, "pin", good).out)
        bad = self.bump(self.home, "v1.4.0")
        self.fails(self.home, "pin", bad, match="the pin check")

    def test_config_sets_lists_and_clears_per_repository_checks(self) -> None:
        self.ok(self.home, "config", "pin_check.lib=make check")
        self.assertEqual(self.ok(self.home, "config", "pin_check.lib").out, "make check\n")
        self.assertIn("pin_check.lib=make check\n", self.ok(self.home, "config").out)
        self.ok(self.home, "config", "pin_check.lib=")
        self.assertNotIn("pin_check.lib", self.ok(self.home, "config").out)
        self.fails(self.home, "config", "pin_check.bad/name=x")
