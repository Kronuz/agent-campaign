"""Built drains are admitted back to back while their turn is open: light work its build slot, its
`--after` jobs or a queued drain hold back never holds the next drain back, and light work that waited a
turn for the machine goes in readiness order, after the drains queued before it and ahead of those
queued after it (docs/v3/drain-admission.md, tests/test_drain_starve.py)."""

from __future__ import annotations

import os
import unittest
from typing import Any
from unittest import mock

import queue_sim
import quiet
from harness import campaign_module

NOW = 1_800_000_000.0
TICK = 30.0
SINCE = NOW - 13_000.0  # the turn's count, since 22:28 on 2026-12-07


class Admission(unittest.TestCase):
    """The worker's tick (plan) over job records and a clock, 8 light slots, strict jobs draining (macOS):
    each claim takes its hold at once, and each job ends after its seconds."""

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
        self.drain_wait = 2 * self.module.SHORT_RUN * 60

    def job(self, n: int, level: str, campaign: str, submitted: float, took: float, **spec: Any) -> dict[str, Any]:
        fields: dict[str, Any] = {"level": level, "minutes": 10, "priority": 0, "submitted": submitted, "after": []}
        fields.update({"cmd": f"job {n}", "cwd": "", "campaign": campaign, "repo": "", **spec})
        return {"id": f"{n:06d}", "spec": fields, "state": {"state": "queued"}, "took": took}

    def built(self, n: int, campaign: str, submitted: float, slot: str) -> dict[str, Any]:
        """A strict drain of CAMPAIGN, built in SLOT an hour ago, waiting for its admission; it runs 180 s."""
        j = self.job(n, "strict", campaign, submitted, 180, build="make", commit="c0ffee", slot=slot)
        build = {"started": NOW - 3700, "ended": NOW - 3600, "exit": 0}
        j["state"] = {"state": "running", "phase": "built", "claimed": NOW - 3700, "build": build}
        return j

    def mates(self, first: int, campaign: str, slot: str, count: int, **spec: Any) -> list[dict[str, Any]]:
        """COUNT priority-1 light jobs of CAMPAIGN queued two hours ago in SLOT, 300 s each."""
        spec = {"priority": 1, "commit": "c0ffee", "slot": slot, **spec}
        return [self.job(first + k, "light", campaign, NOW - 7200 + k, 300, **spec) for k in range(count)]

    def ended(self, j: dict[str, Any], at: float) -> dict[str, Any]:
        """J as a drain that ran in the turn and ended at AT."""
        st: dict[str, Any] = {"state": "done", "claimed": at - 200, "admitted": at - 180, "started": at - 180}
        j["state"] = {**st, "ended": at, "batch": {"since": at - 180, "jobs": 1}}
        return j

    def turn(self, opened: float) -> dict[str, Any]:
        return {"until": opened + 3600, "for": "drain turn", "opened": opened, "since": SINCE}

    def run_plan(
        self, jobs: list[dict[str, Any]], turn: dict[str, Any], until: float = NOW + 3600
    ) -> tuple[dict[str, dict[str, float]], list[dict[str, Any]]]:
        """JOBS through plan from NOW to UNTIL: per job, when it took its hold ("hold") and ended ("ended"),
        and the turn record after each tick."""
        records = {j["id"]: {k: v for k, v in j.items() if k != "took"} for j in jobs}
        took = {j["id"]: float(j["took"]) for j in jobs}
        seen: dict[str, dict[str, float]] = {jid: {} for jid in records}
        turns: list[dict[str, Any]] = []
        now = NOW
        while now < until:
            for jid, j in records.items():
                st = j["state"]
                if st["state"] == "running" and st.get("started") and float(st["started"]) + took[jid] <= now:
                    seen[jid]["ended"] = end = float(st["started"]) + took[jid]
                    j["state"] = {**st, "state": "done", "ended": end}
            arrived = [j for j in records.values() if float(j["spec"]["submitted"]) <= now]
            start, _, turn = self.module.plan(arrived, now, turn)
            turns.append(turn)
            for j in start:
                st = {**j["state"], "state": "running"}
                if j["state"]["state"] == "running":  # built: admitted to its hold
                    st.update(admitted=now, started=now)
                elif st.get("phase") == "built":  # claimed: it waits for its admission
                    st.update(claimed=now)
                else:
                    st.update(claimed=now, started=now)
                if st.get("started") == now:
                    seen[j["id"]]["hold"] = now
                records[j["id"]] = {**j, "state": st}
            now += TICK
        return seen, turns

    def december_7(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
        """The store at 02:07:20 on 2026-12-07, four seconds after xapiand's drain e9b65b ended in the turn
        opened at 01:28: detent's four built strict drains (0f6e12, 470f32, 38662c, adaf81) hold 1, 4, 0
        and 17 queued priority-1 light jobs in their slots, queued over an hour; one light hold runs and
        ends in 5 minutes. Returns the drains, every job, and the turn."""
        drains = [
            self.built(1, "d", NOW - 7700, "found"),  # 0f6e12
            self.built(2, "d", NOW - 12_200, "aio"),  # 470f32
            self.built(3, "d", NOW - 12_600, "seeds"),  # 38662c
            self.built(4, "d", NOW - 3400, "voter"),  # adaf81
        ]
        waiting = [*self.mates(10, "d", "found", 1), *self.mates(20, "d", "aio", 4), *self.mates(40, "d", "voter", 17)]
        ran = self.ended(self.job(5, "strict", "x", NOW - 1300, 180, build="make", commit="c0ffee", slot="cl"), NOW - 4)
        light = self.job(6, "light", "c", NOW - 900, 900, priority=1)
        light["state"] = {"state": "running", "claimed": NOW - 600, "started": NOW - 600}
        return drains, [*drains, *waiting, ran, light], self.turn(NOW - 2350)

    def test_the_2026_12_07_shape_admits_its_drains_back_to_back(self) -> None:
        """A1: the turn stays open, the first built drain takes its hold the tick the light hold ends (the plan
        at agent-campaign:41a91d5 cut the turn and admitted none until a light stretch ended, 20 minutes
        after e9b65b), and the four run back to back, each admitted the tick after the one before it ends."""
        drains, jobs, turn = self.december_7()
        start, _, after = self.module.plan(jobs, NOW, turn)
        self.assertEqual((start, after), ([], turn), "the light hold runs: no admission, and the turn stays")
        seen, turns = self.run_plan(jobs, turn, until=turn["until"])
        self.assertEqual({t.get("for") for t in turns}, {"drain turn"}, "the turn ended early")
        holds = sorted((seen[d["id"]].get("hold", float("inf")), d["id"]) for d in drains)
        self.assertEqual(holds[0][0], NOW + 300, f"first drain held {holds[0][0] - NOW:+.0f} s from NOW")
        for (_, before), (b, jid) in zip(holds, holds[1:]):
            self.assertLess(b - seen[before]["ended"], TICK, f"{jid} held after {before} ended: {holds}")
            self.assertGreaterEqual(b, seen[before]["ended"])

    def test_light_work_its_built_drain_holds_never_holds_the_drain_back(self) -> None:
        """One tick: no light hold runs, so the next built drain is admitted at once and the turn stays; every
        light job queued over a turn waits for a built drain's slot."""
        _, jobs, turn = self.december_7()
        jobs = [j for j in jobs if j["id"] != "000006"]
        start, _, after = self.module.plan(jobs, NOW, turn)
        self.assertEqual(after, turn)
        self.assertEqual([(j["id"], j["state"].get("phase")) for j in start], [("000003", "run")])

    def test_light_work_its_slots_running_job_holds_never_holds_the_drain_back(self) -> None:
        """A light job queued two hours waits for a running none job in its slot (it takes no hold): it waits
        for that job, not for the machine, so the next drain is admitted and the turn stays."""
        drain = self.ended(self.job(1, "strict", "d", NOW - 9000, 180), NOW - 4)
        holder = self.job(9, "none", "d", NOW - 7300, 9000, commit="c0ffee", slot="s")
        holder["state"] = {"state": "running", "claimed": NOW - 7200, "started": NOW - 7200}
        mate = self.mates(10, "d", "s", 1)
        nxt = self.built(2, "d", NOW - 8000, "t")
        turn = self.turn(NOW - 600)
        start, _, after = self.module.plan([drain, holder, *mate, nxt], NOW, turn)
        self.assertEqual((after, [j["id"] for j in start]), (turn, ["000002"]))

    def test_light_work_its_drain_freed_less_than_a_turn_ago_never_holds_the_drain_back(self) -> None:
        """A drain ended four seconds ago and freed its slot's light job, queued two hours: that job waited
        for its drain, not for the machine, so the next drain is admitted and the turn stays."""
        drain = self.ended(self.job(1, "strict", "d", NOW - 9000, 180, commit="c0ffee", slot="s"), NOW - 4)
        mate = self.mates(10, "d", "s", 1)
        nxt = self.built(2, "d", NOW - 8000, "t")
        turn = self.turn(NOW - 600)
        start, _, after = self.module.plan([drain, *mate, nxt], NOW, turn)
        self.assertEqual((after, [j["id"] for j in start]), (turn, ["000002"]))

    def test_light_work_its_after_job_freed_less_than_a_turn_ago_never_holds_the_drain_back(self) -> None:
        """A light job queued two hours runs after a drain that ended four seconds ago: it waited for that
        drain, so the next drain is admitted and the turn stays."""
        drain = self.ended(self.job(1, "strict", "d", NOW - 9000, 180), NOW - 4)
        check = self.job(10, "light", "d", NOW - 7200, 300, priority=1, after=["000001"])
        nxt = self.built(2, "d", NOW - 8000, "t")
        turn = self.turn(NOW - 600)
        start, _, after = self.module.plan([drain, check, nxt], NOW, turn)
        self.assertEqual((after, [j["id"] for j in start]), (turn, ["000002"]))

    def test_a_soak_queued_after_the_drain_never_holds_it_back(self) -> None:
        """A ten-hour soak queued two hours ago, after the next drain: it waits for that drain (the readiness
        order), so the drain is admitted and the turn stays."""
        drain = self.ended(self.job(1, "strict", "d", NOW - 9000, 180), NOW - 4)
        soak = self.job(10, "light", "z", NOW - 7200, 36_000, priority=1, minutes=600)
        nxt = self.built(2, "d", NOW - 8000, "t")
        turn = self.turn(NOW - 600)
        start, _, after = self.module.plan([drain, soak, nxt], NOW, turn)
        self.assertEqual((after, [j["id"] for j in start]), (turn, ["000002"]))

    def test_light_work_that_waited_a_turn_for_the_machine_waits_at_most_the_turn(self) -> None:
        """A3, the bound the starved rule kept: light work queued two hours in no slot, and in a slot its drain
        freed over a turn ago, waits for the open turn's due drains (no unstarted light job goes ahead of a
        due drain), then starts within a tick of the last one's end and within DRAIN_TURN of the turn's
        opening; no light stretch is cut, and the turn stays."""
        specs: list[dict[str, Any]] = [{}, {"commit": "c0ffee", "slot": "s"}]
        for spec in specs:
            with self.subTest(spec=spec):
                drain = self.ended(self.job(1, "strict", "d", NOW - 9000, 180), NOW - 4)
                old = self.ended(self.job(3, "strict", "d", NOW - 9000, 180, commit="c0ffee", slot="s"), NOW - 3700)
                waited = self.job(10, "light", "d", NOW - 7200, 300, priority=1, **spec)
                before = self.built(2, "d", NOW - 8000, "t")
                after = self.built(4, "d", NOW - 3000, "u")  # of its campaign: the turn's count orders by submit
                turn = self.turn(NOW - 600)
                seen, turns = self.run_plan([drain, old, waited, before, after], turn, until=NOW + 1800)
                self.assertEqual({t.get("for") for t in turns}, {"drain turn"})
                self.assertEqual(seen[before["id"]]["hold"], NOW, "the drain queued before it waited")
                last = max(seen[before["id"]]["ended"], seen[after["id"]]["ended"])
                self.assertGreaterEqual(seen[waited["id"]]["hold"], last, "it went ahead of a due drain")
                self.assertLessEqual(seen[waited["id"]]["hold"], last + TICK, "it starved")
                self.assertLessEqual(seen[waited["id"]]["hold"], turn["until"], "it waited past the turn")

    def test_eight_built_drains_beside_light_work_drain_within_one_turn(self) -> None:
        """A2: tests/queue_sim.py's eight built drains (queue_sim.built_drains), each with two light jobs in
        its slot, beside a stream of another campaign's light work: all eight end within one turn of the
        first one's hold, and between holds no gap but quiet's grant and the batch's one light-first yield."""
        run = queue_sim.simulate(self.module, queue_sim.built_drains(), known=True)
        holds = sorted((a, b) for _, level, a, b in run["holds"] if level == "exclusive")
        self.assertEqual(len(holds), 8)
        self.assertLessEqual(holds[-1][1] - holds[0][0], 3600, holds)
        gaps = sorted(a - b for (_, b), (a, _) in zip(holds, holds[1:]))
        self.assertLessEqual(gaps[-2], TICK, f"gaps between drains: {gaps}")


if __name__ == "__main__":
    unittest.main()
