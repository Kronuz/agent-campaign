"""Drains take turns by campaign and keep their due: inside a drain turn the campaign with fewer drains
admitted goes next, a drain overdue when the starved rule ends its turn is due again once the light work
that turn gave way to has started, and a built drain is not held back by another drain's build."""

from __future__ import annotations

import os
import unittest
from typing import Any
from unittest import mock

import queue_sim
from harness import campaign_module

NOW = 1_800_000_000.0
TICK = 30.0


class Fairness(unittest.TestCase):
    """The worker's tick (plan) run over job records and a clock, 8 light slots: each claim takes its hold
    at once, a build ends after its seconds, and a job after its own."""

    def setUp(self) -> None:
        env = {k: v for k, v in os.environ.items() if not k.startswith("CAMPAIGN_")}
        for patch in (mock.patch.dict(os.environ, env, clear=True), mock.patch.object(os, "cpu_count", lambda: 16)):
            patch.start()
            self.addCleanup(patch.stop)
        self.module = campaign_module()
        self.drain_wait = 2 * self.module.SHORT_RUN * 60

    def job(self, n: int, level: str, campaign: str, submitted: float, took: float, **spec: Any) -> dict[str, Any]:
        """A queued job that takes TOOK seconds once it holds the machine (its build "build", when given)."""
        fields: dict[str, Any] = {"level": level, "minutes": 10, "priority": 0, "submitted": submitted, "after": []}
        fields.update(cmd=f"job {n}", cwd="", campaign=campaign, repo="", **spec)
        return {"id": f"{n:06d}", "spec": fields, "state": {"state": "queued"}, "took": took}

    def run_plan(
        self, jobs: list[dict[str, Any]], turn: dict[str, Any], builds: dict[str, float] | None = None
    ) -> dict[str, dict[str, float]]:
        """JOBS through plan from NOW for two hours, each arriving at its submit: per job, when its build
        started ("build"), and when it took its hold ("hold") and ended ("ended"); the last turn as "turn"."""
        builds = builds or {}
        records: dict[str, dict[str, Any]] = {j["id"]: {k: v for k, v in j.items() if k != "took"} for j in jobs}
        took = {j["id"]: float(j["took"]) for j in jobs}
        seen: dict[str, dict[str, float]] = {jid: {} for jid in records}
        now = NOW
        while now < NOW + 7200:
            for jid, j in records.items():
                st = j["state"]
                if st.get("phase") == "build" and st["build"]["started"] + builds[jid] <= now:
                    st.update(phase="built", build={**st["build"], "ended": st["build"]["started"] + builds[jid]})
                elif st["state"] == "running" and st.get("started") and st["started"] + took[jid] <= now:
                    seen[jid]["ended"] = ended = float(st["started"]) + took[jid]
                    j["state"] = {**st, "state": "done", "ended": ended}
            arrived = [j for j in records.values() if float(j["spec"]["submitted"]) <= now]
            start, _, turn = self.module.plan(arrived, now, turn)
            for j in start:
                st = {**j["state"], "state": "running"}
                if j["state"]["state"] == "running":  # built, or claimed before its turn: admitted
                    st.update(admitted=now, started=now)
                elif st.get("phase") == "build":
                    st.update(claimed=now, build={"started": now})
                    seen[j["id"]]["build"] = now
                elif st.get("phase") == "built":  # claimed: it waits for its admission
                    st.update(claimed=now)
                else:
                    st.update(claimed=now, started=now)
                if st.get("started") == now:
                    seen[j["id"]]["hold"] = now
                records[j["id"]] = {**j, "state": st}
            now += TICK
        return seen

    def turn(self, opened: float) -> dict[str, Any]:
        return {"until": opened + 3600, "for": "drain turn", "opened": opened}

    def test_two_campaigns_drains_alternate_within_a_turn(self) -> None:
        """A1: campaign X submits five drains, then campaign Y one, all due in a drain turn: Y's drain is
        admitted second, not sixth, and X's keep their submit order; with builds or without."""
        for build in (None, 120.0):
            with self.subTest(build=build):
                spec = {"build": "make"} if build else {}
                xs = [self.job(n, "exclusive", "x", NOW - 7200 + n, 300, **spec) for n in range(1, 6)]
                y = self.job(6, "exclusive", "y", NOW - 7100, 300, **spec)
                seen = self.run_plan([*xs, y], self.turn(NOW), {j["id"]: build for j in (*xs, y)} if build else {})
                order = sorted(seen, key=lambda jid: seen[jid]["hold"])
                self.assertEqual(order, [xs[0]["id"], y["id"], *(x["id"] for x in xs[1:])])

    def test_a_drain_overdue_when_the_starved_rule_ends_its_turn_keeps_its_due(self) -> None:
        """A2: a turn's drain ends while a direct-path light job has waited a whole turn, so the starved rule
        ends the turn and the light job starts. The drain overdue before then is due again at once: it is
        admitted when that light job ends, and light work arriving after it waits for the drain, instead
        of a DRAIN_WAIT from the last drain's end and then the newer light work's length."""
        ran = self.job(1, "exclusive", "x", NOW - 7300, 300)
        ran["state"] = {"state": "done", "claimed": NOW - 300, "admitted": NOW - 300, "started": NOW - 300}
        ran["state"]["ended"] = NOW - 1
        overdue = self.job(2, "exclusive", "y", NOW - 7200, 300)
        starved = self.job(3, "light", "x", NOW - 4000, 300, priority=1)
        newer = self.job(4, "light", "z", NOW + 60, 1800, minutes=30)
        seen = self.run_plan([ran, overdue, starved, newer], self.turn(NOW - 900))
        self.assertEqual(seen[starved["id"]]["hold"], NOW, "the starved rule's light work started at the turn's end")
        self.assertLessEqual(seen[overdue["id"]]["hold"], seen[starved["id"]]["ended"] + TICK)
        self.assertLess(seen[overdue["id"]]["hold"], NOW - 1 + self.drain_wait)
        self.assertGreaterEqual(seen[newer["id"]]["hold"], seen[overdue["id"]]["ended"])

    def test_a_built_drain_is_admitted_before_a_build_that_would_hold_it_back(self) -> None:
        """A3: a built, due drain waits for a running light job; another due drain's build, which would end
        after that job, starts only once the built drain is admitted, never ahead of it."""
        built = self.job(1, "exclusive", "x", NOW - 7200, 300, build="make")
        build = {"started": NOW - 700, "ended": NOW - 600, "exit": 0}
        built["state"] = {"state": "running", "phase": "built", "claimed": NOW - 700, "build": build}
        light = self.job(2, "light", "z", NOW - 600, 600)
        light["state"] = {"state": "running", "claimed": NOW - 60, "started": NOW - 60}
        later = self.job(3, "exclusive", "y", NOW - 7100, 300, build="make more")
        seen = self.run_plan([built, light, later], self.turn(NOW - 600), {later["id"]: 600.0})
        self.assertEqual(seen[built["id"]]["hold"], NOW + 540, "admitted once the light job ended")
        self.assertGreaterEqual(seen[later["id"]]["build"], seen[built["id"]]["hold"])

    def test_the_2026_11_30_queue_admits_xapiands_drain_within_a_drain_and_a_stretch_of_its_due(self) -> None:
        """A4: the 2026-11-30 queue (tests/queue_sim.py INCIDENT), replayed with each command's length
        known: xapiand's drain 1ce080, due at 08:52:35 (its submit plus DRAIN_WAIT), takes its hold within
        one drain's length (10 minutes) and a light stretch (DRAIN_WAIT) of its due, second in its turn
        after one of detent's seven. The code before this quest admitted it after all seven."""
        queue = queue_sim.incident_queue()
        run = queue_sim.simulate(self.module, queue, known=True)
        rows = {q["record"]: q for q in queue}
        due = rows[queue_sim.XAPIAND_DRAIN]["submitted"] + self.drain_wait
        admitted = queue_sim.admitted(run, queue, queue_sim.XAPIAND_DRAIN)
        self.assertLessEqual(admitted - due, 600 + self.drain_wait, f"{(admitted - due) / 60:.0f} min past its due")
        detent = [r for r, q in rows.items() if q["level"] == "exclusive" and q["campaign"] == "detent"]
        ahead = [r for r in detent if queue_sim.admitted(run, queue, r) < admitted and rows[r]["submitted"] < due]
        self.assertLessEqual(len(ahead), 1, f"detent's drains admitted ahead of it: {ahead}")


if __name__ == "__main__":
    unittest.main()
