"""A passed slot job that ran --after a job in its slot is a result only if no job at other code ran in
the slot between that job and its start (`raced`, `slot_races`): never reused, never evidence. Detent
msg-215: `job rerun` returned 261121-050502-47940d, which ran on another commit's build. The
lifecycle table (rows R1-R11) is in the raced-twins journal."""

from __future__ import annotations

import json
import os
import re
import shutil
from typing import Any
from unittest import mock

import harness  # noqa: F401  # first: it puts the tools' directory on sys.path
from harness import CampaignCase, campaign_module


class Raced(CampaignCase):
    """Real jobs in slot s. B builds at C0; J at C runs --after B (other code: ordered, as detent's
    were); X at another commit builds in the slot between them, unless a test leaves it out. The
    stamp is removed, as for every job before slot-commit, unless a test keeps it."""

    BUILD = 'git rev-parse HEAD > out.txt && echo "$JOB_ID" >> built.txt'
    CHECK = 'echo "$JOB_ID" >> ran.txt'

    def setUp(self) -> None:
        super().setUp()
        self.c0 = self.git(self.home, "rev-parse", "HEAD")
        self.git(self.home, "checkout", "-q", "--detach")
        self.x = self.commit(self.home, {"app.py": "print(3)\n"}, "another commit, on no branch")
        self.git(self.home, "checkout", "-q", "main")
        self.c = self.commit(self.home, {"app.py": "print(2)\n"}, "the quest's code")
        self.stamp = self.root / "jobs" / "slots" / "s.commit"

    def run_in(self, commit: str, cmd: str, *args: str) -> str:
        r = self.run_cli(self.home, "job", "submit", "--slot", "s", "--commit", commit, *args, "--", cmd)
        jid = r.out.split()[0] if r.out.split() else ""
        self.assertTrue((self.root / "jobs" / jid / "spec.json").exists(), r.text)
        return jid

    def shape(self, between: bool = True, stamp: bool = False) -> tuple[str, str]:
        """B, then X (when BETWEEN), then J, each run here; the stamp kept only with STAMP."""
        build = self.run_in(self.c0, self.BUILD, "--sync")
        self.other = self.run_in(self.x, f"{self.BUILD}; true other", "--sync") if between else ""
        check = self.run_in(self.c, self.CHECK, "--after", build, "--sync")
        self.assertEqual(self.job(check)["state"], "done")
        if not stamp:
            self.stamp.unlink()
        return build, check

    def ran(self) -> list[str]:
        path = self.root / "jobs" / "slots" / "s" / "ran.txt"
        return path.read_text().split() if path.exists() else []

    def wait(self, *ids: str) -> None:
        self.run_cli(self.home, "wait", *ids, "--timeout", "90", timeout=120)

    def tool(self) -> Any:
        """The campaign tool in this process, reading this test's job store."""
        patch = mock.patch.dict(os.environ, self.env, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        return campaign_module()

    def record(
        self, jid: str, commit: str, started: float, ended: float, after: tuple[str, ...] = (), **spec: Any
    ) -> None:
        """A job's record written as the store keeps it: one that ran in slot s from STARTED to ENDED,
        --after AFTER, by default a build that passed."""
        d = self.root / "jobs" / jid
        d.mkdir()
        exit_code = spec.pop("exit", 0)
        spec = {"repo": str(self.home), "commit": commit, "slot": "s", "cmd": self.BUILD, "cwd": "", **spec}
        state = {"state": "done", "exit": exit_code, "started": started, "began": started, "ended": ended}
        (d / "spec.json").write_text(
            json.dumps({"refs": {}, "env": {}, "level": "light", **spec, "after": list(after)})
        )
        (d / "state.json").write_text(json.dumps(state))
        if exit_code:  # its log shows the test that failed, as a fails-without counts it
            (d / "a1").mkdir()
            (d / "a1" / "log").write_text("FAIL: the check\n")

    def edit_state(self, jid: str, **fields: Any) -> None:
        path = self.root / "jobs" / jid / "state.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), **fields}))


class Reuse(Raced):
    def test_a1_job_rerun_moved_to_campaign_only_commit_reruns(self) -> None:
        """Detent msg-215: J at C --after B at C0, X between, no stamp; `job rerun J` to a commit that
        changes only .campaign/ (J's key and order, as 66baa397 was 47940d's) reruns rather than return
        J, and the rerun runs its command."""
        check = self.shape()[1]
        record = self.commit(self.home, {".campaign/demo/notes.md": "a journal line\n"}, "campaign only")
        r = self.ok(self.home, "job", "rerun", "--commit", record, check)
        new = re.findall(rf"^(\S+?)(?: \(reused\))?: {check} at ", r.out, re.M)
        self.assertEqual(len(new), 1, r.text)
        self.assertNotIn("(reused)", r.out)
        self.assertNotEqual(new[0], check)
        self.wait(new[0])
        self.assertEqual(self.ran(), [check, new[0]])

    def test_a1_the_same_shape_at_its_builds_code_reruns_too(self) -> None:
        """B and J both at C, X's record between them, no stamp (the runner refuses that order under the
        stamp): `job rerun J` to a .campaign/-only commit builds B afresh and runs J anew."""
        build = self.run_in(self.c, self.BUILD, "--sync")
        check = self.run_in(self.c, self.CHECK, "--after", build, "--sync")
        b, j = self.job(build), self.job(check)
        self.record("261101-000000-bbbbbb", self.x, (b["ended"] + j["started"]) / 2, j["started"])
        self.stamp.unlink()
        record = self.commit(self.home, {".campaign/demo/notes.md": "a journal line\n"}, "campaign only")
        r = self.ok(self.home, "job", "rerun", "--commit", record, check)
        new = dict(re.findall(r"^(\S+?): (\S+) at ", r.out, re.M))
        self.assertNotIn("(reused)", r.out)
        self.assertEqual(sorted(new.values()), sorted([build, check]), r.text)
        self.assertNotIn(check, new)
        renamed = {old: jid for jid, old in new.items()}
        self.wait(renamed[check])
        self.assertEqual(self.ran(), [check, renamed[check]])

    def test_r1_submit_at_the_same_code_and_order_queues_anew(self) -> None:
        """R1: the same command at C --after B: `submit`'s link names J, `reusable` refuses it."""
        build, check = self.shape()
        again = self.run_in(self.c, self.CHECK, "--after", build)
        self.assertNotEqual(again, check)
        self.wait(again)
        self.assertIn(again, self.ran())

    def test_r2_a_carried_twin_is_not_returned(self) -> None:
        """R2: at a docs-only commit after C, `job_at` carries to C, where J is the only pass: none, and
        the same command queues anew."""
        build, check = self.shape()
        docs = self.commit(self.home, {"README.md": "app, documented\n"}, "docs only")
        again = self.run_in(docs, self.CHECK, "--after", build)
        self.assertNotEqual(again, check)
        self.wait(again)
        tool = self.tool()
        spec = json.loads((self.root / "jobs" / check / "spec.json").read_text())
        self.assertIsNone(tool.job_at({**spec, "commit": docs}, docs, merged=True))
        # the new run is ordered after B at C0 with X and J between: X raced it; J, at code a doc apart
        # from its own, is no writer at other code (`jobs.mover`), and is never returned
        why = tool.raced(tool.load_job(self.root / "jobs" / again))
        self.assertTrue(why.startswith(f"{self.other} at {self.x[:12]} ran in slot s after {build} "), why)

    def test_r3_a_read_twin_is_not_returned(self) -> None:
        """R3: J's complete read set (app.py) unchanged at a commit that changes lib/util.py: the read
        twin is J, raced, so none."""
        check = self.shape()[1]
        tool = self.tool()
        spec = json.loads((self.root / "jobs" / check / "spec.json").read_text())
        objects = tool.tree_map(self.home, self.c)
        reads: dict[str, Any] = {"complete": True, "why": [], "reads": {"app.py": objects["app.py"]}}
        tool.save_reads(tool.load_job(self.root / "jobs" / check), reads)
        lib = self.commit(self.home, {"lib/util.py": "X = 2\n"}, "other code")
        self.assertIsNone(tool.read_twin({**spec, "commit": lib}, lib))
        shutil.rmtree(self.root / "jobs" / self.other)  # nothing ran between: J is the read twin
        twin = self.tool().read_twin({**spec, "commit": lib}, lib)
        self.assertEqual((twin["id"], twin["at"]) if twin else None, (check, self.c))

    def test_r8_job_with_key_never_returns_a_raced_pass(self) -> None:
        """R8: the key's only pass is J, raced: none; a clean pass at the same key (another order) is
        the one returned."""
        build, check = self.shape()
        tool = self.tool()
        spec = json.loads((self.root / "jobs" / check / "spec.json").read_text())
        self.assertIsNone(tool.job_with_key(spec))
        self.assertIn(
            f"ran in slot s after {build} and before it started", tool.raced(tool.load_job(self.root / "jobs" / check))
        )
        alone = self.run_in(self.c, self.CHECK, "--sync")
        self.assertEqual(tool.job_with_key(spec)["id"], alone)


class Evidence(Raced):
    def test_a2_a_raced_job_proves_nothing_cited_or_as_a_twin(self) -> None:
        """A2: J cited at C, and J as the tagged twin at C, are no evidence, and each gap names J as
        raced, with what ran between."""
        build, check = self.shape()
        tool = self.tool()
        job = tool.load_job(self.root / "jobs" / check)
        why = f"{check} raced: {self.other} at {self.x[:12]} ran in slot s after {build} and before it started"
        self.assertEqual(tool.job_problem(self.home, [self.c])(check), why)
        row = tool.tagged_row(self.home, [self.c], {"runs": {check: job}, "fails": []})
        self.assertEqual((row["met"], row["evidence"], row["why"]), (False, "none passed", [why]))

    def test_r6_a_clean_job_at_other_code_still_ran_other_code(self) -> None:
        """R6's other half: a clean J cited at a commit of other code is "ran other code", not raced. J
        reads app.py, which that commit changes: so where the runner records reads (Linux), too."""
        build = self.run_in(self.c0, self.BUILD, "--sync")
        check = self.run_in(self.c, f"cat app.py > /dev/null && {self.CHECK}", "--after", build, "--sync")
        self.assertEqual(self.job(check)["state"], "done")
        self.stamp.unlink()
        self.git(self.home, "checkout", "-q", "--detach")  # off main: a commit on main is main's change
        app = self.commit(self.home, {"app.py": "print(4)\n"}, "other code")
        self.git(self.home, "checkout", "-q", "main")
        tool = self.tool()
        self.assertEqual(tool.raced(tool.load_job(self.root / "jobs" / check)), "")
        self.assertEqual(tool.job_problem(self.home, [app])(check), f"{check} ran other code")

    def test_r11_a_raced_fails_without_job_shows_nothing(self) -> None:
        """R11: a --fails-without job at C --after B that failed is no evidence once a job at other code
        ran between them, and its gap names it as raced; with nothing between it counts."""
        build = self.run_in(self.c0, self.BUILD, "--sync")
        ended = self.job(build)["ended"]
        fails = {"cmd": self.CHECK, "fails_without": 2, "exit": 1}
        self.record("261101-000001-cccccc", self.c, ended + 3, ended + 4, (build,), **fails)
        self.stamp.unlink()
        tool = self.tool()
        self.assertTrue(tool.fails_without_met(tool.load_job(self.root / "jobs" / "261101-000001-cccccc")))
        self.record("261101-000000-aaaaaa", self.x, ended + 1, ended + 2)
        self.record("261101-000002-dddddd", self.c, ended + 3, ended + 4, (build,), **fails)
        tool = self.tool()
        job = tool.load_job(self.root / "jobs" / "261101-000002-dddddd")
        self.assertFalse(tool.fails_without_met(job))
        why = f"261101-000002-dddddd raced: 261101-000000-aaaaaa at {self.x[:12]} ran in slot s after {build}"
        self.assertTrue(tool.job_problem(self.home, [self.c])(job["id"]).startswith(why))

    def test_f1_a_race_after_a_frozen_reads_snapshot_is_seen(self) -> None:
        """Review F1 (P7): a read-only command lists the store once (`frozen`); X at other code and J
        --after B both run after that listing. J is raced inside the block, after it in the same
        process, and in a fresh one."""
        build = self.run_in(self.c0, self.BUILD, "--sync")
        self.stamp.unlink()
        ended = self.job(build)["ended"]
        tool = self.tool()
        jid = "261101-000001-bbbbbb"
        with tool.frozen():
            tool.all_jobs()  # the read's one listing, as status takes it first
            self.record("261101-000000-aaaaaa", self.x, ended + 1, ended + 2)
            self.record(jid, self.c, ended + 3, ended + 4, (build,), cmd=self.CHECK)
            inside = tool.raced(tool.load_job(self.root / "jobs" / jid))
        after = tool.raced(tool.load_job(self.root / "jobs" / jid))
        fresh = json.loads(self.ok(self.home, "job", "show", jid).out).get("raced", "")
        why = f"261101-000000-aaaaaa at {self.x[:12]} ran in slot s after {build} and before it started"
        self.assertEqual((inside, after, fresh), (why, why, why))

    def test_r9_the_hold_hint_never_names_a_raced_job(self) -> None:
        """R9: `reused_by`, the evidence hold's hint of what `submit` hands back, names J while it is
        clean and nothing once it is raced."""
        check = self.shape(between=False)[1]
        spec = json.loads((self.root / "jobs" / check / "spec.json").read_text())
        self.assertEqual(self.tool().reused_by(spec), check)
        b, j = self.job(spec["after"][0]), self.job(check)
        self.record("261101-000000-cccccc", self.x, (b["ended"] + j["started"]) / 2, j["started"])
        self.assertEqual(self.tool().reused_by(spec), "")

    def test_r10_job_show_says_why(self) -> None:
        """R10: `job show` of a raced job carries its reason; a clean one has no such field."""
        build, check = self.shape()
        shown = json.loads(self.ok(self.home, "job", "show", check).out)
        self.assertEqual(
            shown["raced"], f"{self.other} at {self.x[:12]} ran in slot s after {build} and before it started"
        )
        self.assertNotIn("raced", json.loads(self.ok(self.home, "job", "show", build).out))

    def test_r7_a_gate_check_raced_is_no_check(self) -> None:
        """R7: a quest check whose command is J's: `job_for_check` at C finds none."""
        check = self.shape()[1]
        gate = {"cmd": self.CHECK, "level": "light", "name": "c"}
        self.assertIsNone(self.tool().job_for_check(self.home, self.c, gate))
        shutil.rmtree(self.root / "jobs" / self.other)  # nothing ran between: J is the check's run
        found = self.tool().job_for_check(self.home, self.c, gate)
        self.assertEqual(found["id"] if found else None, check)


class Source(Raced):
    def test_a3_clean_shape_keeps_reuse_and_evidence(self) -> None:
        """A3: B, then J --after B, nothing between, no stamp: J is reused and is evidence at C."""
        build, check = self.shape(between=False)
        self.assertEqual(self.run_in(self.c, self.CHECK, "--after", build), check)
        tool = self.tool()
        self.assertEqual(tool.job_problem(self.home, [self.c])(check), "")
        self.assertEqual(tool.raced(tool.load_job(self.root / "jobs" / check)), "")

    def test_a3_clean_shape_with_its_own_prerequisite_between(self) -> None:
        """J --after B and B2 (other code, after B): B2 running between them is J's own request."""
        build = self.run_in(self.c0, self.BUILD, "--sync")
        second = self.run_in(self.x, self.BUILD, "--sync", "--after", build)
        check = self.run_in(self.c, self.CHECK, "--after", f"{build},{second}", "--sync")
        self.stamp.unlink()
        tool = self.tool()
        self.assertEqual(tool.raced(tool.load_job(self.root / "jobs" / check)), "")

    def test_a3_stamp_clean_beats_times(self) -> None:
        """The stamp holds B then J with nothing between; a record at other code whose times fall
        between them (no stamp line) does not race J: J is reused."""
        build, check = self.shape(between=False, stamp=True)
        b, j = self.job(build), self.job(check)
        self.record("261101-000000-aaaaaa", self.x, (b["ended"] + j["started"]) / 2, j["started"])
        self.assertEqual(self.run_in(self.c, self.CHECK, "--after", build), check)
        tool = self.tool()
        self.assertEqual(tool.raced(tool.load_job(self.root / "jobs" / check)), "")
        self.stamp.unlink()  # without the stamp the times speak: raced
        self.assertIn("261101-000000-aaaaaa", self.tool().raced(tool.load_job(self.root / "jobs" / check)))

    def test_a3_stamp_raced_beats_times(self) -> None:
        """The stamp holds B, X, J; X's times say it ran before B: the stamp wins, J is raced."""
        build, check = self.shape(stamp=True)
        other = self.tool().stamp_lines("s")[1].job
        self.edit_state(other, started=self.job(build)["started"] - 100, ended=self.job(build)["started"] - 50)
        self.assertNotEqual(self.run_in(self.c, self.CHECK, "--after", build), check)
        tool = self.tool()
        self.assertIn(
            f"{other} at {self.x[:12]} ran in slot s after {build}",
            tool.raced(tool.load_job(self.root / "jobs" / check)),
        )

    def test_a3_a_lost_prerequisite_is_unknown(self) -> None:
        """B gone from the store, no stamp: J is no result, and the reason says so."""
        build, check = self.shape(between=False)
        shutil.rmtree(self.root / "jobs" / build)
        tool = self.tool()
        why = tool.raced(tool.load_job(self.root / "jobs" / check))
        self.assertEqual(
            why, f"{build}, which it ran after, is gone from the store: what ran in slot s before it is unknown"
        )
