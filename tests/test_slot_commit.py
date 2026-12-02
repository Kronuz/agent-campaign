"""A slot job runs on its own code's build: the slot's stamp (`NAME.commit`, a line per job the runner
starts there), the worker's order (a slot's build's dependents first), the runner's backstop for a job
whose build the slot no longer holds, and its remedy (reuse, the worker's one rerun, `job rerun`).
The lifecycle table is in the slot-commit journal."""

from __future__ import annotations

import json
import os
import re
import shutil
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import harness  # noqa: F401  # first: it puts the tools' directory on sys.path
import quiet
from harness import CampaignCase, campaign_module

C, C2, C3 = "c" * 40, "d" * 40, "e" * 40  # the build's commit and others (a mutant's, another head's)
NOW = 1_800_000_000.0


def job(n: int, state: str, commit: str = C, minutes: int = 10, after: tuple[str, ...] = (), **spec: Any) -> Any:
    """Job N's record in slot s; a terminal one ran 300 seconds ago."""
    sp: dict[str, Any] = {"level": "light", "minutes": minutes, "submitted": NOW - 600 + n, "env": {}}
    sp.update(after=list(after), cmd=f"job {n}", cwd="", campaign="c", repo="r", commit=commit, slot="s", refs={})
    sp.update(spec)
    st: dict[str, Any] = {"state": state}
    if state in ("done", "failed", "cancelled", "skipped"):
        st.update(claimed=NOW - 300 + n, started=NOW - 300 + n, ended=NOW - 200 + n)
    return {"id": f"{n:06d}", "spec": sp, "state": st}


class Order(unittest.TestCase):
    """The worker's plan, driven with job records over ticks: each tick ends the running jobs, then starts
    what plan starts."""

    def setUp(self) -> None:
        env = {k: v for k, v in os.environ.items() if not k.startswith("CAMPAIGN_")}
        for patch in (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(os, "cpu_count", lambda: 16),
            mock.patch.object(quiet, "splits_cores", lambda environ=None: True),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self.module = campaign_module()

    def started(self, *jobs: Any) -> list[str]:
        return [j["id"] for j in self.module.plan(list(jobs), NOW, {})[0]]

    def simulate(self, *jobs: Any, ticks: int = 12, step: float = 10) -> tuple[list[list[str]], dict[str, str]]:
        """The starts per tick and the end states."""
        by_id = {j["id"]: {**j, "state": dict(j["state"])} for j in jobs}
        starts: list[list[str]] = []
        for t in range(ticks):
            now = NOW + step * t
            for j in by_id.values():
                if j["state"]["state"] == "running":
                    j["state"] = {**j["state"], "state": "done", "ended": now - 1}
            start, skip, _ = self.module.plan(list(by_id.values()), now, {})
            for s in skip:
                by_id[s["id"]]["state"] = {"state": "skipped", "ended": now}
            for s in start:
                by_id[s["id"]]["state"] = {"state": "running", "claimed": now, "started": now}
            starts.append([s["id"] for s in start])
        return starts, {k: v["state"]["state"] for k, v in by_id.items()}

    def test_a1_the_suite_after_its_build_goes_before_a_shorter_job_at_other_code(self) -> None:
        """The 2026-12-01 shape: build B passed at C, suite S queued --after it at C, fails-without M at C'
        in the same slot, M shorter (first in the queue's order). S starts; M once S ended."""
        build = job(1, "done")
        suite = job(2, "queued", minutes=15, after=("000001",))
        mutant = job(3, "queued", C2, minutes=1)
        self.assertEqual(self.started(build, suite, mutant), [suite["id"]])
        running = {**suite, "state": {"state": "running", "claimed": NOW - 10, "started": NOW - 10}}
        self.assertEqual(self.started(build, running, mutant), [])
        self.assertEqual(self.simulate(build, suite, mutant)[0][:2], [[suite["id"]], [mutant["id"]]])

    def test_a1_same_code_other_env_and_a_consumer_at_other_code_go_after_the_chain(self) -> None:
        """C4: J at B's code with other settings, outside the chain and shorter, starts after S. C3: S at C
        runs after B built at C3 (ordered, not guarded); M at C2 shorter starts after S."""
        build = job(1, "done", env={"MODE": "a"})
        suite = job(2, "queued", minutes=15, after=("000001",), env={"MODE": "a"})
        other = job(3, "queued", minutes=1, env={"MODE": "b"})
        self.assertEqual(self.started(build, suite, other), [suite["id"]])
        build = job(1, "done", C3)
        suite = job(2, "queued", C, minutes=15, after=("000001",))
        mutant = job(3, "queued", C2, minutes=1)
        self.assertEqual(self.started(build, suite, mutant), [suite["id"]])

    def test_a1_the_latest_builds_dependents_go_first_and_its_code_first(self) -> None:
        """Two passed builds in a slot: the later one's dependents first, at its code before other code; a
        job after no build keeps its place behind them."""
        old = job(1, "done")
        new = job(2, "done", C2)
        on_old = job(3, "queued", minutes=1, after=("000001",))
        other_code = job(4, "queued", C3, minutes=2, after=("000002",))
        on_new = job(5, "queued", C2, minutes=3, after=("000002",))
        free = job(6, "queued", C3, minutes=1)
        starts, _ = self.simulate(old, new, on_old, other_code, on_new, free)
        self.assertEqual(
            [s for s in starts if s][:4], [[on_new["id"]], [other_code["id"]], [on_old["id"]], [free["id"]]]
        )

    def test_a3_nothing_hangs(self) -> None:
        """The order never holds a job back: C1's four shapes (S waits on X, a job at other code in its slot,
        directly, ordered after B, through a job in another slot, as a chain's tail), the A/B shape (S after
        builds at two codes in its slot) and a later head's job each start within a few ticks, over two days
        of hourly ticks as within a minute."""
        b = job(1, "done")
        shapes = {
            "direct": [b, job(2, "queued", C2, 1), job(3, "queued", C, 15, ("000001", "000002"))],
            "order": [b, job(2, "queued", C2, 1, ("000001",)), job(3, "queued", C, 15, ("000001", "000002"))],
            "transitive": [
                b,
                job(2, "queued", C2, 1),
                job(3, "queued", C, 1, ("000002",), slot="t"),
                job(4, "queued", C, 15, ("000001", "000003")),
            ],
            "chain_tail": [
                b,
                job(2, "done", C, 10, ("000001",)),
                job(3, "queued", C2, 1),
                job(4, "queued", C, 15, ("000002", "000003")),
            ],
            "ab": [b, job(2, "done", C2), job(3, "queued", C, 15, ("000001", "000002"))],
            "later_head": [
                b,
                job(2, "queued", C2, 1),
                job(3, "queued", C, 15, ("000001", "000002")),
                job(4, "queued", C3, 1),
            ],
        }
        for name, jobs in shapes.items():
            for ticks, step in ((12, 10), (48, 3600)):
                starts, end = self.simulate(*jobs, ticks=ticks, step=step)
                stuck = sorted(k for k, v in end.items() if v == "queued")
                self.assertEqual(stuck, [], f"{name}: {starts[:6]}")
                self.assertLessEqual(max(i for i, s in enumerate(starts) if s), 4, f"{name}: {starts[:6]}")


class Slot(CampaignCase):
    """Real jobs in a real slot: each build writes `out.txt` holding its commit (untracked, as build
    outputs are), and a suite checks it holds its own."""

    BUILD = 'git rev-parse HEAD > out.txt && echo "$JOB_ID" >> built.txt'
    SUITE = 'echo "$JOB_ID" >> ran.txt && test "$(head -1 out.txt)" = "$JOB_COMMIT"'

    def setUp(self) -> None:
        super().setUp()
        self.c = self.git(self.home, "rev-parse", "HEAD")
        self.c2 = self.commit(self.home, {"app.py": "print(2)\n"}, "the mutant")
        self.slot = self.root / "jobs" / "slots" / "s"
        self.stamp = self.slot.with_name("s.commit")

    def gate(self, name: str) -> tuple[Path, str]:
        """A job outside every slot that runs until its file appears: what a suite also waits for."""
        go = self.root / name
        return go, self.submit(self.home, "--", f"while [ ! -e {go} ]; do sleep 0.1; done; true {name}")

    def run_in(self, commit: str, cmd: str, *args: str, cwd: Path | None = None) -> str:
        """Submits CMD in slot s at COMMIT; with --sync, runs it here, past the worker, whatever its result."""
        r = self.run_cli(cwd or self.home, "job", "submit", "--slot", "s", "--commit", commit, *args, "--", cmd)
        jid = r.out.split()[0] if r.out.split() else ""
        self.assertTrue((self.root / "jobs" / jid / "spec.json").exists(), r.text)
        return jid

    def edit(self, jid: str, **fields: Any) -> None:
        """Sets FIELDS in queued job JID's spec; the worker reads it each tick, never half written."""
        path = self.root / "jobs" / jid / "spec.json"
        tmp = path.with_name(".spec.json.edit")
        tmp.write_text(json.dumps({**json.loads(path.read_text()), **fields}))
        os.replace(tmp, path)

    def log(self, jid: str) -> str:
        return (self.root / "jobs" / jid / "a1" / "log").read_text()

    def spec(self, jid: str) -> dict[str, Any]:
        return json.loads((self.root / "jobs" / jid / "spec.json").read_text())

    def ran(self) -> list[str]:
        path = self.slot / "ran.txt"
        return path.read_text().split() if path.exists() else []

    def lines(self) -> list[str]:
        return [x.split()[0] for x in self.stamp.read_text().splitlines()]

    def wait(self, *ids: str) -> None:
        self.run_cli(self.home, "wait", *ids, "--timeout", "90", timeout=120)

    def rerun_of(self, jid: str) -> str:
        """The worker's rerun of JID, named in its note, once it ended."""
        self.wait_until(lambda: "rerun as" in str(self.job(jid).get("note")), timeout=60)
        again = re.findall(r"rerun as (\S+)", self.job(jid)["note"])[-1]
        self.wait(again)
        return again

    def moved(self, jid: str, cause: str) -> None:
        """JID ended 125 for CAUSE, its command never ran, its log names the remedy."""
        s = self.job(jid)
        self.assertEqual((s["state"], s["exit"]), ("failed", 125), self.log(jid))
        self.assertTrue(s["note"].startswith(cause), s["note"])
        self.assertIn(f"campaign: {cause}", self.log(jid))
        self.assertIn("The command did not run: `campaign job rerun", self.log(jid))
        self.assertNotIn(jid, self.ran())
        self.assertFalse((self.root / "jobs" / jid / "a1" / "began").exists())
        self.assertFalse((self.root / "jobs" / jid / "a1" / "exit").exists())


class Stamp(Slot):
    def test_a1_the_2026_12_01_shape_runs_the_suite_on_its_builds_outputs(self) -> None:
        """B at C, S --after B at C, M at C' shorter and runnable before S, all in one slot: S passes on
        C's outputs, and M starts only after S ended. Every job's log names the stamp it found."""
        go = self.root / "go"
        build = self.run_in(self.c, f"while [ ! -e {go} ]; do sleep 0.1; done; {self.BUILD}")
        self.wait_until(lambda: self.job(build).get("state") == "running")
        suite = self.run_in(self.c, self.SUITE, "--after", build, "--minutes", "20")
        mutant = self.run_in(self.c2, f"{self.BUILD}; true mutant", "--minutes", "1")
        go.touch()
        self.wait(build, suite, mutant)
        b, s, m = self.job(build), self.job(suite), self.job(mutant)
        self.assertEqual((b["state"], s["state"], m["state"]), ("done", "done", "done"), self.log(suite))
        self.assertGreaterEqual(m["started"], s["ended"])
        self.assertIn(f"campaign: slot s stamped at {self.c[:12]} by {build} (1 kept)", self.log(suite))
        self.assertIn(f"campaign: slot s stamped at {self.c[:12]} by {suite} (2 kept)", self.log(mutant))
        self.assertEqual(self.stamp.read_text(), f"{build} {self.c}\n{suite} {self.c}\n{mutant} {self.c2}\n")

    def test_a2_a_job_at_other_code_between_ends_it_125_and_the_workers_rerun_passes(self) -> None:
        """M at C' (--sync, past the worker's order) takes the slot between B and S: S ends 125 and never
        runs its command; the worker queues B again and S after it once, and that rerun passes."""
        go, blocker = self.gate("go")
        build = self.run_in(self.c, self.BUILD, "--sync")
        suite = self.run_in(self.c, self.SUITE, "--after", f"{build},{blocker}")
        mutant = self.run_in(self.c2, f"{self.BUILD}; true mutant", "--sync")
        go.touch()
        self.wait(blocker, suite)
        self.moved(suite, f"slot moved: built at {self.c[:12]} by {build}; {mutant} at {self.c2[:12]} ran since")
        again = self.rerun_of(suite)
        self.assertEqual(self.job(again)["state"], "done", self.log(again))
        rebuilt = [x for x in self.spec(again)["after"] if x != blocker]
        self.assertEqual(len(rebuilt), 1)
        self.assertNotEqual(rebuilt[0], build)
        self.assertEqual(self.lines()[-2:], [rebuilt[0], again])

    def test_a2_the_slot_back_at_the_builds_code_after_other_code_still_ends_it_125(self) -> None:
        """C, then C', then C again: the slot holds C, but not B's outputs."""
        go, blocker = self.gate("go")
        build = self.run_in(self.c, self.BUILD, "--sync")
        suite = self.run_in(self.c, self.SUITE, "--after", f"{build},{blocker}")
        mutant = self.run_in(self.c2, f"{self.BUILD}; true mutant", "--sync")
        self.run_in(self.c, f"{self.BUILD}; true again", "--sync", "--after", build)
        go.touch()
        self.wait(blocker, suite)
        self.moved(suite, f"slot moved: built at {self.c[:12]} by {build}; {mutant} at {self.c2[:12]} ran since")

    def test_a2_a_same_code_job_outside_the_chain_ends_it_125_and_one_inside_keeps_it(self) -> None:
        """C4: a job at B's code with other settings, not --after B, ends S 125; a job at B's code --after B
        (S's sibling in the chain) between B and S keeps it."""
        go, blocker = self.gate("go")
        build = self.run_in(self.c, self.BUILD, "--sync")
        suite = self.run_in(self.c, self.SUITE, "--after", f"{build},{blocker}")
        sibling = self.run_in(self.c, f"{self.BUILD}; true sibling", "--sync", "--after", build)
        outsider = self.run_in(self.c, f"{self.BUILD}; true outsider", "--sync", "--env", "MODE=b")
        go.touch()
        self.wait(blocker, suite)
        cause = (
            f"slot moved: built at {self.c[:12]} by {build}; {outsider} at {self.c[:12]} ran since, outside its chain"
        )
        self.moved(suite, cause)
        self.assertEqual(self.job(sibling)["state"], "done")
        self.rerun_of(suite)  # the worker's rerun, out of the slot before the next chain
        go2, blocker2 = self.gate("go2")
        build2 = self.run_in(self.c, self.BUILD, "--sync", "--force")
        suite2 = self.run_in(self.c, self.SUITE, "--after", f"{build2},{blocker2}")
        self.run_in(self.c, f"{self.BUILD}; true sibling2", "--sync", "--after", build2)
        go2.touch()
        self.wait(blocker2, suite2)
        self.assertEqual(self.job(suite2)["state"], "done", self.log(suite2))

    def test_a2_another_campaigns_job_on_a_named_slot_ends_it_125(self) -> None:
        """A job from outside this campaign (a clone of its repository) on the same named --slot, at other
        code, between B and S."""
        clone = self.root / "elsewhere"
        self.git(self.root, "clone", "-q", str(self.home), str(clone))
        go, blocker = self.gate("go")
        build = self.run_in(self.c, self.BUILD, "--sync")
        suite = self.run_in(self.c, self.SUITE, "--after", f"{build},{blocker}")
        theirs = self.run_in(self.c2, f"{self.BUILD}; true theirs", "--sync", cwd=clone)
        self.assertNotEqual(self.spec(theirs)["campaign"], self.spec(suite)["campaign"])
        go.touch()
        self.wait(blocker, suite)
        self.moved(suite, f"slot moved: built at {self.c[:12]} by {build}; {theirs} at {self.c2[:12]} ran since")

    def test_a2_a_fails_without_job_whose_slot_moved_is_never_a_kill(self) -> None:
        """C5: a --fails-without job (command `false`, a kill had it run) guarded by B, the slot moved under
        it: failed, 125, no exit file, never done."""
        go, blocker = self.gate("go")
        build = self.run_in(self.c, self.BUILD, "--sync")
        suite = self.run_in(self.c, "echo $JOB_ID >> ran.txt; false", "--after", f"{build},{blocker}")
        self.edit(suite, fails_without=2)
        mutant = self.run_in(self.c2, f"{self.BUILD}; true mutant", "--sync")
        go.touch()
        self.wait(blocker, suite)
        self.moved(suite, f"slot moved: built at {self.c[:12]} by {build}; {mutant} at {self.c2[:12]} ran since")

    def test_a2_reap_never_reads_a_backstop_125_as_a_kill(self) -> None:
        """A --fails-without job whose runner died between the backstop and `finish`: no exit file, no
        `began`. reap requeues it, never done."""
        module = campaign_module()
        d = self.root / "jobs" / "261201-000000-bbbbbb"
        (d / "a1").mkdir(parents=True)
        spec: dict[str, Any] = {"commit": self.c, "repo": str(self.home), "cwd": "", "cmd": "false", "level": "light"}
        spec.update(minutes=1, env={}, refs={}, after=[], slot="s", fails_without=2)
        (d / "spec.json").write_text(json.dumps(spec))
        state: dict[str, Any] = {"state": "running", "attempt": 1, "boot": module.boot_id(), "sid": 0, "runner": 999999}
        state.update(claimed=time.time() - 3600, started=time.time() - 3600)
        (d / "state.json").write_text(json.dumps(state))
        (d / "a1" / "log").write_text("campaign: slot s stamped at x by y (1 kept)\ncampaign: slot moved: ...\n")
        (d / "heartbeat").touch()
        os.utime(d / "heartbeat", (time.time() - 3600, time.time() - 3600))
        with mock.patch.dict(os.environ, {"CAMPAIGN_JOBS": str(self.root / "jobs")}):
            module.reap()
        st = json.loads((d / "state.json").read_text())
        self.assertNotEqual(st["state"], "done", st)
        self.assertNotEqual(st.get("exit"), 125, st)

    def test_a3_a_job_at_other_code_after_a_build_is_ordered_not_guarded(self) -> None:
        """A mutant after its gate: a moved slot never ends it 125; its log names the stamp it ran on."""
        build = self.run_in(self.c, self.BUILD, "--sync")
        other = self.run_in(self.c, f"{self.BUILD}; true other", "--sync", "--env", "MODE=b")
        later = self.run_in(self.c2, f"{self.BUILD}; true mutant", "--sync", "--after", build)
        self.assertEqual(self.job(later)["state"], "done", self.log(later))
        self.assertIn(f"campaign: slot s stamped at {self.c[:12]} by {other} (2 kept)", self.log(later))

    def test_a3_a_slot_removed_or_made_again_holds_no_build(self) -> None:
        """drop_slot (landing, prune, the quest's last job) removes the stamp with the slot, and a slot made
        again (its checkout gone) drops a stamp left behind: a job guarded by an old build ends 125, and
        its rerun passes on a fresh build."""
        build = self.run_in(self.c, self.BUILD, "--sync")
        self.assertEqual(self.stamp.read_text(), f"{build} {self.c}\n")
        module = campaign_module()
        with mock.patch.dict(os.environ, {"CAMPAIGN_JOBS": str(self.root / "jobs")}):
            self.assertTrue(module.drop_slot(self.slot))
        self.assertFalse(self.stamp.exists() or self.slot.exists())
        late = self.run_in(self.c, self.SUITE, "--after", build, "--sync")
        self.moved(late, f"slot moved: built at {self.c[:12]} by {build}; the slot holds no stamp of it")
        self.assertIn("campaign: slot s not stamped", self.log(late))
        self.assertEqual(self.job(self.rerun_of(late))["state"], "done")
        rebuilt = self.run_in(self.c, f"{self.BUILD}; true rebuilt", "--sync")
        shutil.rmtree(self.slot)  # removed by hand, its stamp left: the runner makes the slot again
        self.git(self.home, "worktree", "prune")
        again = self.run_in(self.c, f"{self.SUITE}; true again", "--after", rebuilt, "--sync")  # no twin to reuse
        self.moved(again, f"slot moved: built at {self.c[:12]} by {rebuilt}; the slot holds no stamp of it")

    def test_a3_the_stamp_keeps_awaited_builds_and_the_last_runs(self) -> None:
        """N6: a stamp keeps the lines from the oldest build a pending job runs after, and the last 8."""
        module = campaign_module()
        with mock.patch.dict(os.environ, {"CAMPAIGN_JOBS": str(self.root / "jobs")}):
            (self.root / "jobs" / "slots").mkdir(parents=True, exist_ok=True)
            for i in range(20):
                module.write_stamp("t", f"j{i:02d}", C, {"j03", "j09"})
            self.assertEqual([x for x, _ in module.read_stamp("t")], [f"j{i:02d}" for i in range(3, 20)])
            for i in range(20, 30):
                module.write_stamp("t", f"j{i:02d}", C2, set())
            self.assertEqual(module.read_stamp("t"), [(f"j{i:02d}", C2) for i in range(22, 30)])

    def test_a3_a_runner_that_dies_in_the_slot_leaves_its_stamp(self) -> None:
        """A lock holder killed mid-command (the kernel drops its lock) keeps its line: its command may
        have changed the outputs. A job guarded by the build before it does not run."""
        build = self.run_in(self.c, self.BUILD, "--sync")
        kill = (
            f"{self.BUILD}; "
            'kill -9 $(python3 -c \'import json,sys; print(json.load(open(sys.argv[1]))["runner"])\' "$JOB_DIR/../state.json")'
            "; sleep 30"
        )
        dying = self.run_in(self.c2, kill, "--minutes", "1")
        self.wait_until(lambda: self.stamp.exists() and self.lines()[-1] == dying, timeout=60)
        self.wait(dying)
        self.assertEqual(self.job(dying)["state"], "interrupted")
        late = self.run_in(self.c, self.SUITE, "--after", build, "--sync")
        self.moved(late, f"slot moved: built at {self.c[:12]} by {build}; {dying} at {self.c2[:12]} ran since")

    def test_a3_a_prepare_failure_leaves_the_stamp_and_drops_a_landed_quests_slot(self) -> None:
        """N3: a job whose prepare fails after the slot's checkout moved (its --ref cannot be checked out)
        adds no line: the slot's outputs are still B's, and S runs on them. N5: that early return, and the
        backstop's, drop a landed quest's slot once no job names it."""
        go, blocker = self.gate("go")
        build = self.run_in(self.c, self.BUILD, "--sync")
        suite = self.run_in(self.c, self.SUITE, "--after", f"{build},{blocker}")
        broken = self.run_in(self.c2, "true broken", "--after", blocker)
        self.edit(broken, refs={"x": {"repo": str(self.root / "missing"), "commit": self.c}})
        go.touch()
        self.wait(blocker, suite, broken)
        b = self.job(broken)
        self.assertEqual((b["state"], b["exit"]), ("failed", 125), b)
        self.assertIn("could not prepare sources", b["note"])
        self.assertEqual(self.job(suite)["state"], "done", self.log(suite))
        self.assertNotIn(broken, self.lines())
        state = self.root / "landed"
        state.mkdir()
        (state / "state.json").write_text(json.dumps({"campaign": "demo", "quests": {"q": {"status": "landed"}}}))
        slot = self.root / "jobs" / "slots" / "demo-q"
        go2, blocker2 = self.gate("go2")
        r = self.run_cli(
            self.home, "job", "submit", "--slot", "demo-q", "--commit", self.c, "--after", blocker2, "--", "true"
        )
        late = r.out.split()[0]
        self.edit(
            late, campaign=str(state), quest="q", refs={"x": {"repo": str(self.root / "missing"), "commit": self.c}}
        )
        go2.touch()
        self.wait(blocker2, late)
        self.assertEqual(self.job(late)["exit"], 125)
        self.wait_until(lambda: not slot.exists())  # the runner drops it after recording the result


class Remedy(Slot):
    def test_a3_reuse_skips_a_build_the_slot_no_longer_holds(self) -> None:
        """A passed slot build a job in its slot runs --after is reused while the slot holds it, queued again
        once a job at other code ran since; a slot job no job runs after is reused whatever ran since."""
        build = self.run_in(self.c, self.BUILD, "--sync")
        self.run_in(self.c, self.SUITE, "--after", build, "--sync")
        self.assertEqual(self.run_in(self.c, self.BUILD), build)
        lone = self.run_in(self.c, "true lone", "--sync")
        self.run_in(self.c2, f"{self.BUILD}; true mutant", "--sync")
        fresh = self.run_in(self.c, self.BUILD)
        self.assertNotEqual(fresh, build)
        self.assertEqual(self.run_in(self.c, "true lone"), lone)
        self.wait(fresh)

    def test_a3_the_logs_remedy_passes_at_the_head(self) -> None:
        """B and S at the head, a mutant on no branch between them: S ends 125, and `job rerun B S`, the
        log's remedy, passes on a fresh build (with the worker's own rerun done first, or not)."""
        self.git(self.home, "checkout", "-q", "--detach")
        mutant = self.commit(self.home, {"app.py": "print(3)\n"}, "the mutant, on no branch")
        self.git(self.home, "checkout", "-q", "main")
        build = self.run_in(self.c2, self.BUILD, "--sync")
        self.run_in(mutant, f"{self.BUILD}; true mutant", "--sync")
        suite = self.run_in(self.c2, self.SUITE, "--after", build, "--sync")
        self.assertEqual(self.job(suite)["exit"], 125)
        self.rerun_of(suite)
        self.run_in(mutant, f"{self.BUILD}; true mutant again", "--sync", "--force")
        r = self.run_cli(self.home, "job", "rerun", build, suite)
        ids = re.findall(r"^(\d{6}-\d{6}-[0-9a-f]{6})", r.out, re.M)
        self.assertEqual(len(ids), 2, r.text)
        self.assertNotEqual(ids[0], build, r.text)
        self.wait(*ids)
        self.assertEqual(self.job(ids[1])["state"], "done", self.log(ids[1]))

    def test_a3_the_workers_rerun_runs_once(self) -> None:
        """A backstop 125 of the worker's own rerun stays: its note says so and nothing is queued again."""
        go, blocker = self.gate("go")
        build = self.run_in(self.c, self.BUILD, "--sync")
        suite = self.run_in(self.c, self.SUITE, "--after", f"{build},{blocker}")
        self.run_in(self.c2, f"{self.BUILD}; true mutant", "--sync")
        module = campaign_module()
        jobs = self.root / "jobs"
        first = jobs / "261201-000000-cccccc"  # the job SUITE is the worker's rerun of
        first.mkdir()
        (first / "spec.json").write_text((jobs / suite / "spec.json").read_text())
        (first / "state.json").write_text(
            json.dumps({"state": "failed", "exit": 125, "note": f"slot moved: x; rerun as {suite}"})
        )
        go.touch()
        self.wait(blocker, suite)
        self.wait_until(lambda: "one rerun" in str(self.job(suite).get("note")))
        self.assertEqual(self.job(suite)["exit"], 125)
        self.assertNotIn("rerun as", self.job(suite)["note"])
        with mock.patch.dict(os.environ, {"CAMPAIGN_JOBS": str(jobs)}):
            after = [j["id"] for j in module.all_jobs() if blocker in j["spec"].get("after", [])]
        self.assertEqual(sorted(after), sorted([first.name, suite]))

    def test_a3_rerun_to_new_code_rebuilds_its_slot_build(self) -> None:
        """B and S at C, then main moves to C': `job rerun S` moves S to C' and its slot build B with it, so S
        runs on C''s outputs (detent 261119-153350-59d8dd ran on the old build's)."""
        build = self.run_in(self.c, self.BUILD, "--sync")
        suite = self.run_in(self.c, self.SUITE, "--after", build, "--sync")
        self.assertEqual(self.job(suite)["state"], "done")
        r = self.run_cli(self.home, "job", "rerun", suite)
        self.assertIn(f"rerunning {build} too: {suite} moves to new code and runs on that slot build", r.out, r.text)
        new = dict((old, jid) for jid, old in re.findall(r"^(\S+?)(?: \(reused\))?: (\S+) at ", r.out, re.M))
        self.assertEqual(sorted(new), sorted([build, suite]), r.text)
        self.assertNotIn("(reused)", r.out)  # with reads recorded (strace), the old suite is a read twin
        ids = [new[build], new[suite]]
        self.wait(*ids)
        b, s = self.spec(ids[0]), self.spec(ids[1])
        self.assertEqual((b["commit"], s["commit"], s["after"]), (self.c2, self.c2, [ids[0]]))
        self.assertEqual(self.job(ids[1])["state"], "done", self.log(ids[1]))


if __name__ == "__main__":
    unittest.main()
