"""A job that ran in another repository credits a quest when one of its refs pins the quest's repository
at the code of a commit land checks (the exact commit, or the same job rerun there); a fails-without
job through a ref has the ref's commit as its mutant. Detent msg-294: journal-record-order's A3 runs
strata's tests with `--ref journal=PATH@COMMIT`."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any
from unittest import mock

import harness  # noqa: F401  # first: it puts the tools' directory on sys.path
from harness import CampaignCase, campaign_module

PRINTS_TWO = 'python3 "$JOB_REF_APP/app.py" | grep -q 2'
FAILING = f"{PRINTS_TWO} || {{ echo 'FAIL: app prints two'; exit 1; }}"  # the mutant prints 1


class RefCredit(CampaignCase):
    def setUp(self) -> None:
        super().setUp()
        self.other = self.repo("other", {"t.py": "print('a test')\n"})
        self.third = self.repo("third", {"x.py": "print(3)\n"})
        self.git(self.home, "checkout", "-q", "-b", "feat")  # the quest's line, off main
        self.fix = self.commit(self.home, {"app.py": "print(2)\n"}, "the quest's code")
        self.docs = self.commit(self.home, {"README.md": "documented\n"}, "docs only")
        self.later = self.commit(self.home, {"app.py": "print(2)\nprint('later')\n"}, "another commit of its line")

    def tool(self) -> Any:
        """The campaign tool in this process, reading this test's job store."""
        patch = mock.patch.dict(os.environ, self.env, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        return campaign_module()

    def run_in(self, cwd: Path, *args: str, cmd: str = PRINTS_TWO) -> str:
        jid = self.submit(cwd, "--sync", *args, "--", cmd)
        self.assertEqual(self.job(jid)["state"], "done", jid)
        return jid

    def pin(self, commit: str, name: str = "app", repo: Path | None = None) -> tuple[str, str]:
        return "--ref", f"{name}={repo or self.home}@{commit}"

    def test_a_job_credits_the_quest_whose_code_its_ref_pins(self) -> None:
        tool = self.tool()
        jid = self.run_in(self.other, *self.pin(self.fix))
        self.assertEqual(tool.job_problem(self.home, [self.fix])(jid), "")
        self.assertEqual(tool.job_problem(self.home, [self.later])(jid), f"{jid} ran other code")
        self.assertEqual(tool.job_problem(self.home, [self.later, self.fix])(jid), "")

    def test_a_docs_only_commit_after_the_ref_keeps_the_credit(self) -> None:
        tool = self.tool()
        jid = self.run_in(self.other, *self.pin(self.fix))
        self.assertEqual(tool.job_problem(self.home, [self.docs])(jid), "")
        self.assertEqual(tool.job_problem(self.home, [self.later])(jid), f"{jid} ran other code")

    def test_the_same_job_rerun_at_the_commit_credits_it(self) -> None:
        tool = self.tool()
        jid = self.run_in(self.other, *self.pin(self.fix))
        again = self.run_in(self.other, *self.pin(self.later))
        self.assertEqual(tool.job_problem(self.home, [self.later])(again), "")
        self.assertEqual(tool.job_problem(self.home, [self.later])(jid), "")  # its twin passed there

    def test_a_job_that_failed_does_not_credit_through_its_ref(self) -> None:
        tool = self.tool()
        jid = self.run_cli(self.other, "job", "submit", "--sync", *self.pin(self.fix), "--", "exit 1").out.split()[0]
        self.assertEqual(tool.job_problem(self.home, [self.fix])(jid), f"{jid} failed")

    def test_a_job_with_no_ref_to_the_quest_s_repository_is_refused(self) -> None:
        tool = self.tool()
        plain = self.run_in(self.other, cmd="true")
        third = self.git(self.third, "rev-parse", "HEAD")
        elsewhere = self.run_in(self.other, *self.pin(third, name="x", repo=self.third), cmd="true")
        for jid in (plain, elsewhere):
            self.assertEqual(
                tool.job_problem(self.home, [self.fix])(jid),
                f"{jid} ran in {self.other}, not the quest's repository",
            )

    def test_a_job_of_the_quest_s_own_repository_is_unchanged(self) -> None:
        tool = self.tool()
        jid = self.run_in(self.home, "--commit", self.fix, cmd="python3 app.py")
        base = self.git(self.home, "rev-parse", f"{self.fix}~1")
        self.assertEqual(tool.job_problem(self.home, [self.fix])(jid), "")
        self.assertEqual(tool.job_problem(self.home, [base])(jid), f"{jid} ran other code")

    def test_a_job_pinning_the_quest_s_repository_is_not_credited_to_another_repository(self) -> None:
        tool = self.tool()
        jid = self.run_in(self.other, *self.pin(self.fix))
        self.assertEqual(
            tool.job_problem(self.third, [self.fix])(jid), f"{jid} ran in {self.other}, not the quest's repository"
        )


class RefMutants(CampaignCase):
    """Quest fix: app.py prints 2. A mutant commit reverts it; strata-like repository `other` runs the
    test with the quest's code from a ref, which must fail at the mutant."""

    def setUp(self) -> None:
        super().setUp()
        self.other = self.repo("other", {"t.py": "print('a test')\n"})
        self.work = self.started("fix", files="app.py,lib/**")
        brief = self.records / ".campaign/demo/quests/fix.md"
        brief.write_text(brief.read_text().replace("None in this test.", "- A1 prints two: a regression test"))
        self.git(self.records, "commit", "-qam", "criteria")
        self.commit(self.work, {"app.py": "print(2)\nprint('tail')\n"})
        self.commit(self.work, {"app.py": "print(1)\nprint('tail')\n"}, "mutant: revert the fix")
        self.mutant = self.git(self.work, "rev-parse", "HEAD")
        self.git(self.work, "reset", "-q", "--hard", "HEAD~1")
        self.git(self.home, "update-ref", "refs/campaign/demo/fix-a1", self.mutant)
        self.head = self.git(self.work, "rev-parse", "HEAD")

    def from_other(self, commit: str) -> tuple[str, ...]:
        """A fails-without job of quest fix that runs in `other`, the quest's code at COMMIT by a ref."""
        other = self.git(self.other, "rev-parse", "HEAD")
        ref = f"app={self.home}@{commit}"
        return (
            "--sync",
            "--quest",
            "fix",
            "--for",
            "A1",
            "--fails-without",
            "--repo",
            str(self.other),
            "--commit",
            other,
            "--ref",
            ref,
        )

    def mutated(self, mutant: str) -> str:
        jid = self.submit(self.home, *self.from_other(mutant), "--", FAILING)
        self.assertEqual(self.job(jid)["state"], "done", jid)
        return jid

    def problem(self, jid: str) -> str:
        patch = mock.patch.dict(os.environ, self.env, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        head = self.git(self.work, "rev-parse", "HEAD")
        return str(campaign_module().job_problem(self.home, [head], self.quest("fix"))(jid))

    def test_a_mutant_in_a_ref_credits_while_the_code_it_reverts_stands(self) -> None:
        jid = self.mutated(self.mutant)
        self.assertEqual(self.problem(jid), "")
        self.commit(self.work, {"lib/util.py": "X = 5\n"})  # another file of the quest
        self.assertEqual(self.problem(jid), "")

    def test_a_mutant_in_a_ref_is_stale_when_the_code_it_reverts_moved(self) -> None:
        jid = self.mutated(self.mutant)
        self.commit(self.work, {"app.py": "print(1 + 1)\nprint('tail')\n"})
        self.assertIn("the code its mutation reverts, or its test, changed", self.problem(jid))
        self.assertIn("app.py", self.problem(jid))

    def test_a_ref_at_the_fix_is_no_mutant(self) -> None:
        out = self.run_cli(self.home, "job", "submit", *self.from_other(self.head), "--", FAILING).out
        jid = out.split()[0]
        self.assertEqual(self.job(jid)["state"], "failed", "the test passes with the fix: it shows no failure")
        self.assertIn(f"{jid} failed", self.problem(jid))

    def met(self) -> bool:
        return bool(re.search(r"(?m)^ +A1  met ", self.ok(self.home, "status", "fix").out))

    def plain(self, commit: str) -> str:
        """A tagged job of quest fix that runs in `other`, the quest's code at COMMIT by a ref."""
        args = ("--sync", "--quest", "fix", "--for", "A1", "--repo", str(self.other))
        pin = f"app={self.home}@{commit}"
        other = self.git(self.other, "rev-parse", "HEAD")
        return self.submit(self.home, *args, "--commit", other, "--ref", pin, "--", PRINTS_TWO)

    def test_tagged_jobs_in_another_repository_meet_a_criterion_through_their_refs(self) -> None:
        self.assertFalse(self.met())
        self.plain(self.head)
        self.assertTrue(self.met())
        self.mutated(self.mutant)
        self.assertTrue(self.met())
        self.commit(self.work, {"app.py": "print(1 + 1)\nprint('tail')\n"})
        self.assertFalse(self.met(), "the quest's code moved under both jobs")
        self.plain(self.git(self.work, "rev-parse", "HEAD"))
        self.assertFalse(self.met(), "the mutant reverts the lines that moved")
