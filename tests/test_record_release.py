"""`land --record COMMIT --on REF`: a landing on a release line never merged to main."""

from __future__ import annotations

from harness import CampaignCase


class RecordOnRef(CampaignCase):
    def release(self, pid: str) -> str:
        wt = self.started(pid, files="lib/**")
        return self.commit(wt, {"lib/util.py": f"X = '{pid}'\n"})

    def test_a_commit_on_a_branch_is_recorded_with_it_and_off_main_is_refused_without(self) -> None:
        head = self.release("rel")
        self.git(self.home, "branch", "release-1", head)
        r = self.fails(self.home, "land", "rel", "--record", head, "--reason", "shipped", match="is not on")
        self.assertIn("--on", r.err + r.out)
        self.ok(self.home, "land", "rel", "--record", head, "--on", "release-1", "--reason", "shipped")
        self.assertEqual(self.quest("rel")["status"], "landed")
        self.assertEqual(self.quest("rel")["landed"][0]["on"], "release-1")
        self.assertNotIn("is not on", self.run_cli(self.home, "check").out)

    def test_a_tag_works_and_a_commit_off_the_ref_is_refused_naming_it(self) -> None:
        head = self.release("tagged")
        self.git(self.home, "tag", "v1.0.0", head)
        other = self.release("other")
        r = self.fails(self.home, "land", "other", "--record", other, "--on", "v1.0.0", "--reason", "x", match="v1.0.0")
        self.assertIn(f"{other[:12]} is not on v1.0.0", r.err + r.out)
        self.fails(self.home, "land", "other", "--record", other, "--on", "nope", "--reason", "x", match="nope")
        self.ok(self.home, "land", "tagged", "--record", head, "--on", "v1.0.0", "--reason", "shipped")
        self.assertEqual(self.quest("tagged")["landed"][0]["on"], "v1.0.0")

    def test_check_flags_a_landing_whose_commit_left_its_ref(self) -> None:
        head = self.release("moved")
        self.git(self.home, "branch", "release-2", head)
        self.ok(self.home, "land", "moved", "--record", head, "--on", "release-2", "--reason", "shipped")
        self.assertNotIn("is not on", self.run_cli(self.home, "check").out)
        self.git(self.home, "branch", "-f", "release-2", "main")
        r = self.run_cli(self.home, "check")
        self.assertIn(f"landed commit {head[:12]} is not on release-2", r.out)
        self.git(self.home, "branch", "-D", "release-2")
        self.assertIn("release-2, which is gone", self.run_cli(self.home, "check").out)
