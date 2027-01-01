"""A drain not yet due takes its hold in a lull, and a light job held back only for that drain (it would
run past the drain's due) is no reason to wait: the drain starts at once and the held job runs after it.
Light work waiting for any other reason (no free slot, a job it runs after) still defers the drain. A lull
takes drains in the fair order a due turn does, and the turn counts the lull's drains its own waited behind."""

from __future__ import annotations

import argparse
import os
import unittest
from typing import Any
from unittest import mock

import harness
import quiet
from harness import campaign_module

NOW = 1_800_000_000.0


class DrainLull(unittest.TestCase):
    """The worker's tick (plan) on a 16-CPU host (8 light slots) where a strict job drains."""

    def setUp(self) -> None:
        env = {k: v for k, v in os.environ.items() if not k.startswith("CAMPAIGN_")}
        for patch in (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(os, "cpu_count", lambda: 16),
            mock.patch.object(quiet, "splits_cores", lambda environ=None: False),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self.module = campaign_module()

    def job(self, n: int, level: str, minutes: int, submitted: float, **state: Any) -> dict[str, Any]:
        after: list[str] = []
        spec = {"level": level, "minutes": minutes, "priority": 1, "submitted": submitted, "after": after}
        spec.update(cmd=f"job {n}", cwd="", campaign="c", repo="")
        return {"id": f"{n:06d}", "spec": spec, "state": {"state": "queued", **state}}

    def queue(self, build: bool = False) -> list[dict[str, Any]]:
        """The three-job queue of 2026-12-31's a5-diag.log: a strict drain submitted 5 s ago (due in about
        20 minutes), a 30-minute light job submitted after it, which would end past that due, and a finished
        job; nothing runs."""
        drain = self.job(1, "strict", 5, NOW - 5)
        if build:
            drain["spec"]["build"] = "make"
        done = self.job(2, "light", 5, NOW - 60, state="failed", started=NOW - 50, ended=NOW - 45, exit=3)
        return [drain, done, self.job(3, "light", 30, NOW - 4)]

    def tick(self, jobs: list[dict[str, Any]], **kw: Any) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
        why: dict[str, Any] = {}
        start, _, _ = self.module.plan(jobs, NOW, {}, why=why, **kw)
        return {j["id"]: j["state"] for j in start}, why

    def test_a1_a_drain_starts_at_once_beside_a_job_held_only_for_it(self) -> None:
        for build in (False, True):
            with self.subTest(build=build):
                jobs = self.queue(build)
                started, why = self.tick(jobs)
                self.assertIn("000001", started, f"the drain waits for a lull its held job prevents: {why}")
                if build:  # its build starts in the lull
                    self.assertEqual(started["000001"].get("phase"), "build", started)
                else:  # admitted to its hold: it starts a batch
                    self.assertIn("batch", started["000001"], started)
                self.assertNotIn("000003", started, "the held light job cut ahead of the drain")

    def test_a1_the_held_job_runs_once_the_drain_ends(self) -> None:
        jobs = self.queue()
        jobs[0]["state"] = {"state": "running", "phase": "run", "claimed": NOW, "started": NOW}
        started, _ = self.tick(jobs)
        self.assertNotIn("000003", started, "light work started beside a drain's hold")
        jobs[0]["state"] = {"state": "done", "exit": 0, "claimed": NOW - 300, "started": NOW - 300, "ended": NOW - 1}
        started, _ = self.tick(jobs)
        self.assertIn("000003", started, "the held job does not run after the drain")

    def test_a1_a_job_after_the_drain_does_not_defer_it(self) -> None:
        """A 5-minute job that runs after the drain, directly or through another job, cannot start before the
        drain ends: it is no reason to wait for a lull."""
        for chain in (1, 2):
            with self.subTest(chain=chain):
                jobs = self.queue()
                for n in range(chain):
                    after = self.job(4 + n, "light", 5, NOW - 3)
                    after["spec"]["after"] = [f"{3 + n:06d}" if n else "000001"]
                    jobs.append(after)
                started, why = self.tick(jobs)
                self.assertIn("000001", started, f"a job after the drain keeps it from a lull: {why}")
                self.assertEqual(set(started), {"000001"}, started)

    def test_a1_a_lull_drains_build_is_the_idle_cause_not_its_due(self) -> None:
        """A drain the lull claimed waits on its build, then on the light work running: idle.log names
        that, not the due 20 minutes away."""
        jobs = self.queue(build=True)
        started, _ = self.tick(jobs)
        jobs[0]["state"] = {**started["000001"], "state": "running", "claimed": NOW - 2, "build": {"started": NOW - 2}}
        _, why = self.tick(jobs)
        cause = self.module.idle_cause(why)
        self.assertEqual((cause.get("cause"), cause.get("drain"), cause.get("on")), ("build", "000001", "000001"), why)
        run = self.job(4, "light", 10, NOW - 3000, state="running", claimed=NOW - 60, started=NOW - 60)
        built: dict[str, Any] = {"state": "running", "phase": "built", "claimed": NOW - 120}
        jobs[0]["state"] = {**built, "build": {"started": NOW - 120, "ended": NOW - 10}}
        started, why = self.tick([*jobs, run])
        self.assertNotIn("000001", started, "the built drain took its hold beside light work")
        cause = self.module.idle_cause(why)
        self.assertEqual((cause.get("cause"), cause.get("drain"), cause.get("on")), ("light", "000001", "000004"), why)

    def test_a2_a_job_without_a_free_slot_still_defers_the_drain(self) -> None:
        """Every light slot taken by work ending in 5 minutes: a 5-minute job that waits only for a slot
        wants the machine before the drain's due, so the drain waits, as before."""
        jobs = self.queue()
        jobs.append(self.job(4, "light", 10, NOW - 3000, state="running", claimed=NOW - 300, started=NOW - 300))
        jobs.append(self.job(5, "light", 5, NOW - 3))
        started, why = self.tick(jobs, charges={"000004": 8})
        self.assertEqual(started, {}, why)
        self.assertEqual(why["kept"], {"slots": 2}, why)
        self.assertEqual(self.module.idle_cause(why), {})  # no free slot: nothing idles

    def test_a2_a_job_waiting_on_another_still_defers_the_drain(self) -> None:
        """A 5-minute job that runs after a job still running (one that takes no light slot) wants the
        machine before the drain's due once that ends, so the drain waits, as before."""
        jobs = self.queue()
        jobs.append(self.job(4, "none", 10, NOW - 3000, state="running", claimed=NOW - 60, started=NOW - 60))
        after = self.job(5, "light", 5, NOW - 3)
        after["spec"]["after"] = ["000004"]
        jobs.append(after)
        started, why = self.tick(jobs)
        self.assertEqual(started, {}, why)
        self.assertEqual(why["kept"], {"drain": 1}, why)
        self.assertEqual(self.module.idle_cause(why).get("cause"), "due", why)

    def drain(self, n: int, campaign: str, submitted: float, **state: Any) -> dict[str, Any]:
        """An exclusive drain of CAMPAIGN, priority 0, with nothing to build."""
        j = self.job(n, "exclusive", 5, submitted, **state)
        j["spec"].update(priority=0, campaign=campaign)
        return j

    def fair_queue(self, ago: float) -> list[dict[str, Any]]:
        """Detent's drain admitted AGO seconds back and done, after its second drain (submitted before
        xapiand's) became ready: detent has had one drain while both waited."""
        done = self.drain(1, "detent", NOW - ago - 300, state="done", exit=0)
        done["state"].update(claimed=NOW - ago, admitted=NOW - ago, started=NOW - ago, ended=NOW - 60)
        return [done, self.drain(2, "detent", NOW - ago - 200), self.drain(3, "xapiand", NOW - ago - 100)]

    def test_a_lull_takes_drains_in_the_fair_order(self) -> None:
        """No drain is due and no light work waits: the lull claims xapiand's drain, not detent's second,
        though that was submitted first: detent's first drain ran while both waited."""
        start, _, turn = self.module.plan(self.fair_queue(600), NOW, {})
        self.assertEqual([j["id"] for j in start], ["000003"], "the lull's drain is out of the fair order")
        self.assertEqual(turn, {})  # a lull, not a turn

    def test_a_turn_counts_the_lull_drain_its_drains_waited_behind(self) -> None:
        """Both drains are due: the turn they open counts detent's drain, admitted in a lull while they
        waited, so xapiand's drain goes first."""
        start, _, turn = self.module.plan(self.fair_queue(1500), NOW, {})
        self.assertEqual([j["id"] for j in start], ["000003"], "the turn's first drain is out of the fair order")
        self.assertEqual(turn["since"], NOW - 1700, turn)  # detent's second drain became ready

    def test_a3_job_prune_help_names_the_daily_clock(self) -> None:
        parser: argparse.ArgumentParser = harness.campaign_module().parser()
        for words in (("job",), ("prune",)):
            sub = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
            parser = sub.choices[words[0]]
        text = " ".join(parser.format_help().split())
        self.assertIn("on a daily clock, whatever its queue holds", text)
        self.assertNotIn("when its queue empties", text)


if __name__ == "__main__":
    unittest.main()
