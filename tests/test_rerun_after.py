"""`job rerun` at a new commit re-resolves each --after build at the job's code: a build whose inputs
differ there reruns first and the job runs after that rerun; one whose inputs are unchanged is kept."""

from __future__ import annotations

import json
import re
import unittest

import harness  # noqa: F401  # first: it puts the tools' directory on sys.path
from harness import CampaignCase

RERUN = re.compile(r"^(\S+)(?: \(reused\))?: (\S+) at ", re.M)  # "NEW: OLD at <commit>"


class RerunAfter(CampaignCase):
    """Xapiand msg-801's shape: a build writes its binary at a path keyed by its inputs (lib/*), and
    a process job runs it from there, --after the build."""

    def setUp(self) -> None:
        super().setUp()
        out = self.root / "out"
        key = "$(cksum < lib/util.py | cut -d' ' -f1)"
        self.build = f'sh -c "mkdir -p {out}/{key} && cp lib/util.py {out}/{key}/bin"'
        self.process = f'sh -c "cat {out}/{key}/bin"'

    def spec(self, jid: str) -> dict[str, object]:
        data: dict[str, object] = json.loads((self.root / "jobs" / jid / "spec.json").read_text())
        return data

    def runs_of(self, cmd: str) -> int:
        """How many jobs on record run CMD."""
        return sum(json.loads(p.read_text())["cmd"] == cmd for p in (self.root / "jobs").glob("*/spec.json"))

    def rerun(self, jid: str) -> tuple[dict[str, str], str]:
        """`job rerun JID`: each job it queued again (old id -> new id), and its output."""
        out = self.ok(self.home, "job", "rerun", jid).out
        return {old: new for new, old in RERUN.findall(out)}, out

    def chain(self) -> tuple[str, str]:
        built = self.submit(self.home, "--inputs", "lib/*", "--", self.build)
        process = self.submit(self.home, "--after", built, "--", self.process)
        self.ok(self.home, "wait", built, process, "--timeout", "60")
        self.assertEqual([self.job(x)["state"] for x in (built, process)], ["done", "done"])
        return built, process

    def test_a_rerun_where_the_builds_inputs_differ_reruns_the_build_first(self) -> None:
        built, process = self.chain()
        self.commit(self.home, {"app.py": "print(2)\n"})  # outside the build's inputs: it is kept
        new, _ = self.rerun(process)
        self.assertEqual(set(new), {process})
        self.assertEqual(self.spec(new[process])["after"], [built])
        self.ok(self.home, "wait", new[process], "--timeout", "60")
        self.assertEqual(self.job(new[process])["state"], "done")
        head = self.commit(self.home, {"lib/util.py": "X = 2\n"})  # the build's inputs: it reruns
        again, out = self.rerun(new[process])
        self.assertIn(f"rerunning {built} too, which {new[process]} runs after: its inputs differ at {head[:12]}", out)
        self.assertEqual(set(again), {built, new[process]})
        self.assertEqual(self.spec(again[new[process]])["after"], [again[built]], "after the build's rerun")
        self.assertEqual(self.spec(again[built])["commit"], head)
        self.ok(self.home, "wait", again[new[process]], "--timeout", "60")
        self.assertEqual([self.job(again[x])["state"] for x in (built, new[process])], ["done", "done"])
        self.assertEqual(self.runs_of(self.build), 2)

    def test_a_rerun_where_the_builds_inputs_are_unchanged_keeps_the_build(self) -> None:
        built, process = self.chain()
        self.commit(self.home, {"app.py": "print(2)\n"})
        new, out = self.rerun(process)
        self.assertNotIn("rerunning", out)
        self.assertEqual(set(new), {process})
        self.assertEqual(self.spec(new[process])["after"], [built], "after the build as it is")
        self.ok(self.home, "wait", new[process], "--timeout", "60")
        self.assertEqual(self.job(new[process])["state"], "done")
        self.assertEqual(self.runs_of(self.build), 1, "the build runs nothing again")

    def test_a_build_at_other_code_only_orders_the_rerun(self) -> None:
        """A job ordered after a build of other inputs (a mutant after a gate) never ran on its
        outputs: its rerun stays after that build, which is not rerun."""
        built = self.submit(self.home, "--inputs", "lib/*", "--", self.build)
        self.ok(self.home, "wait", built, "--timeout", "60")
        self.commit(self.home, {"lib/util.py": "X = 2\n"})
        other = self.submit(self.home, "--after", built, "--", "true ordered")
        self.ok(self.home, "wait", other, "--timeout", "60")
        self.commit(self.home, {"lib/util.py": "X = 3\n"})
        new, out = self.rerun(other)
        self.assertNotIn("rerunning", out)
        self.assertEqual(set(new), {other})
        self.assertEqual(self.spec(new[other])["after"], [built])
        self.assertEqual(self.runs_of(self.build), 1)


if __name__ == "__main__":
    unittest.main()
