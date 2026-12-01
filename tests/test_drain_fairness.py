"""Drains take turns by campaign and keep their due, and no queued job starves behind newer work: inside
a drain turn the campaign with fewer drains admitted goes next, by priority first; a drain queued when the
starved rule ends its turn is due when the light stretch ends; a built drain is not held back by a later
drain's build; a job queued past AGE goes before newer work of any priority."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import tempfile
import time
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
        fields.update({"cmd": f"job {n}", "cwd": "", "campaign": campaign, "repo": "", **spec})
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

    def gate_starts(
        self, turn: dict[str, Any], submitted: float, ends: list[float], now: float = NOW
    ) -> tuple[bool, dict[str, Any]]:
        """One plan call at NOW from the turn record TURN: built drain X, submitted at SUBMITTED, waits for a
        light job that ends in 9 minutes; drains of another campaign ended at ENDS. Whether a gate check
        expected to run 10 minutes starts beside X, and the turn record plan returns."""
        built = self.job(1, "exclusive", "x", submitted, 300, build="make")
        built["state"] = {"state": "running", "phase": "built", "claimed": now - 250}
        light = self.job(2, "light", "z", now - 600, 600)
        light["state"] = {"state": "running", "claimed": now - 60, "started": now - 60}
        gate = self.job(3, "light", "g", now - 60, 600, priority=self.module.GATE_PRIORITY)
        jobs = [built, light, gate]
        for n, end in enumerate(ends, 5):
            drain = self.job(n, "exclusive", "y", submitted - 100, 600)
            drain["state"] = {"state": "done", "claimed": end - 700, "started": end - 600, "ended": end}
            jobs.append(drain)
        start, _, turn = self.module.plan(jobs, now, dict(turn))
        return gate["id"] in [j["id"] for j in start], turn

    def turn(self, opened: float) -> dict[str, Any]:
        return {"until": opened + 3600, "for": "drain turn", "opened": opened, "since": opened}

    def ran(self, n: int, cmd: str, seconds: float, **spec: Any) -> dict[str, Any]:
        """A job of a day before whose command CMD took SECONDS: what the plan knows of CMD."""
        j = self.job(n, "none", "h", NOW - 86400, 0, **spec)
        j["spec"]["cmd"] = cmd
        j["state"] = {"state": "done", "claimed": NOW - 86400, "started": NOW - 86400, "ended": NOW - 86400 + seconds}
        return j

    def stream(
        self, first: int, campaign: str, *, start: float, end: float, every: float, took: float, **spec: Any
    ) -> list[dict[str, Any]]:
        """Light jobs of CAMPAIGN arriving every EVERY seconds from START to END, each taking TOOK."""
        n, at, out = first, start, list[dict[str, Any]]()
        while at < end:
            out.append(self.job(n, "light", campaign, at, took, **spec))
            n, at = n + 1, at + every
        return out

    def simulated(self, queue: list[dict[str, Any]]) -> list[str]:
        """QUEUE (queue_sim entries) through tests/queue_sim.py's host, each length known: its drains in
        the order they took their holds, as campaign and id."""
        run = queue_sim.simulate(self.module, queue, known=True)
        rows = {f"{q['id']:06d}": q for q in queue}
        held = sorted((a, k) for k, level, a, _ in run["holds"] if level == "exclusive")
        return [f"{rows[k]['campaign']}{rows[k]['id']}" for _, k in held]

    def held(
        self, queue: list[dict[str, Any]], *, known: bool = True, window: dict[str, Any] | None = None
    ) -> dict[int, tuple[float, float]]:
        """QUEUE through tests/queue_sim.py's host (from the turn record WINDOW): each job's first hold (not
        a build's), as seconds from the queue's start to its grant and to its end, by the job's number."""
        run = queue_sim.simulate(self.module, queue, known=known, window=window)
        out: dict[int, tuple[float, float]] = {}
        for k, _, a, b in sorted(run["holds"], key=lambda h: h[2]):
            if ":" not in k and int(k) not in out:
                out[int(k)] = (a - queue_sim.BASE, b - queue_sim.BASE)
        return out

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

    def test_a_drain_with_a_build_keeps_its_place_beside_drains_with_none(self) -> None:
        """C1: Y's drain, with a 4-minute build, is submitted before X's 12 drains with nothing to build;
        all fall due together after W's drain. Y's is held third at the latest (W's, X's first, Y's), not
        behind every drain already built."""
        queue = [q(0, "exclusive", "w", 0, 600), q(1, "exclusive", "y", 30, 300, build=240.0)]
        queue += [q(2 + i, "exclusive", "x", 60 + 5 * i, 300) for i in range(12)]
        queue += [q(100 + i, "light", "z", 30.0 * i, 240) for i in range(600)]
        self.assertLessEqual(self.simulated(queue).index("y1"), 2)

    def test_a_drain_of_higher_priority_goes_first_built_or_not(self) -> None:
        """C1: a priority-2 drain with a build falls due beside 6 priority-0 drains with nothing to build:
        it is held first after W's, as queue_order puts priority first."""
        queue = [q(0, "exclusive", "w", 0, 600), q(1, "exclusive", "g", 30, 300, build=240.0, priority=2)]
        queue += [q(2 + i, "exclusive", "x", 60 + 5 * i, 300) for i in range(6)]
        queue += [q(100 + i, "light", "z", 30.0 * i, 240) for i in range(480)]
        self.assertLessEqual(self.simulated(queue).index("g1"), 1)

    def test_a_drain_ready_late_is_not_counted_against_its_campaigns_earlier_turns(self) -> None:
        """C2: X's drain A (submitted at 0) waits until 170 minutes for a job it runs after, or for its build
        slot, while X's 9 other drains run in an earlier turn; Y submits 6 drains at 150. A, ready inside
        Y's turn, counts from that turn (0 and 0): it goes first, by submit order."""
        for how in ("after", "slot"):
            with self.subTest(how=how):
                if how == "after":
                    queue = [q(0, "none", "x", 0, 170 * 60, minutes=240), q(1, "exclusive", "x", 0, 300, after=[0])]
                else:
                    queue = [q(0, "none", "x", 0, 170 * 60, minutes=240, slot="sx")]
                    queue.append(q(1, "exclusive", "x", 1, 300, slot="sx"))
                queue += [q(2 + i, "exclusive", "x", 30 + 5 * i, 300) for i in range(9)]
                queue += [q(20 + i, "exclusive", "y", 150 * 60 + 5 * i, 300) for i in range(6)]
                queue += [q(100 + i, "light", "z", 60.0 * i, 120) for i in range(360)]
                order = self.simulated(queue)
                self.assertLess(order.index("x1"), order.index("y20"), order)

    def test_a_turn_the_starved_rule_cut_keeps_its_fair_share(self) -> None:
        """C2, ruling 1: X's drain ran in a turn the starved rule then cut. In the turn after the light
        stretch Y's drain goes before X's older one: the cut turn's count carries over."""
        x1 = self.job(1, "exclusive", "x", NOW - 7300, 300)
        x1["state"] = {"state": "done", "claimed": NOW - 300, "admitted": NOW - 300, "started": NOW - 300}
        x1["state"]["ended"] = NOW - 1
        x2 = self.job(2, "exclusive", "x", NOW - 7200, 300)
        y1 = self.job(3, "exclusive", "y", NOW - 7000, 300)
        starved = self.job(4, "light", "x", NOW - 4000, 300, priority=1)
        busy = self.stream(100, "w", start=NOW + 30, end=NOW + 1500, every=20, took=240)
        seen = self.run_plan([x1, x2, y1, starved, *busy], self.turn(NOW - 900))
        self.assertEqual(seen[starved["id"]]["hold"], NOW, "the starved rule cut the turn")
        self.assertLess(seen[y1["id"]]["hold"], seen[x2["id"]]["hold"])

    def test_a_drain_queued_when_the_starved_rule_ends_its_turn_is_due_when_the_stretch_ends(self) -> None:
        """A2, N4: the starved rule ends a turn at a drain's end E, and light work has its stretch, DRAIN_WAIT
        from E. Inside it another campaign's drain C runs in a lull and ends; B, queued before the stretch
        (its slot was busy), is due when the stretch ends, not a DRAIN_WAIT after C: it takes its hold once
        the light work running then ends, and never before the stretch is over."""
        ran = self.job(1, "exclusive", "x", NOW - 7300, 300)
        ran["state"] = {"state": "done", "claimed": NOW - 300, "admitted": NOW - 300, "started": NOW - 300}
        ran["state"]["ended"] = end = NOW - 1
        slot = {"commit": "c0ffee", "slot": "s"}
        b = self.job(2, "exclusive", "y", NOW - 7200, 300, **slot)
        m = self.job(3, "light", "x", NOW - 600, 560, **slot)
        m["state"] = {"state": "running", "claimed": NOW - 60, "started": NOW - 60}
        starved = self.job(4, "light", "x", NOW - 4000, 300, priority=1)
        c = self.job(5, "exclusive", "z", NOW + 310, 300)
        busy = self.stream(100, "w", start=NOW + 520, end=NOW + 2700, every=60, took=120, minutes=2)
        seen = self.run_plan([ran, b, m, starved, c, *busy], self.turn(NOW - 900))
        self.assertEqual(seen[starved["id"]]["hold"], NOW, "the starved rule cut the turn")
        self.assertLess(seen[c["id"]]["ended"], end + self.drain_wait, "C ran inside the stretch")
        self.assertGreaterEqual(seen[b["id"]]["hold"], end + self.drain_wait, "the stretch is light work's")
        self.assertLessEqual(seen[b["id"]]["hold"], end + self.drain_wait + 120 + TICK)

    def test_a_built_drain_is_admitted_before_a_build_that_would_hold_it_back(self) -> None:
        """A3: a built, due drain waits for a running light job; a later drain's build, expected to end
        after that job, starts only once the built drain is admitted, never ahead of it."""
        built = self.job(1, "exclusive", "x", NOW - 7200, 300, build="make")
        build = {"started": NOW - 700, "ended": NOW - 600, "exit": 0}
        built["state"] = {"state": "running", "phase": "built", "claimed": NOW - 700, "build": build}
        light = self.job(2, "light", "z", NOW - 600, 600)
        light["state"] = {"state": "running", "claimed": NOW - 60, "started": NOW - 60}
        later = self.job(3, "exclusive", "y", NOW - 7100, 300, build="make more")
        known = self.ran(4, "make more", 600)
        seen = self.run_plan([built, light, later, known], self.turn(NOW - 600), {later["id"]: 600.0})
        self.assertEqual(seen[built["id"]]["hold"], NOW + 540, "admitted once the light job ended")
        self.assertGreaterEqual(seen[later["id"]]["build"], seen[built["id"]]["hold"])

    def test_a_build_that_never_ran_is_expected_as_its_repositorys_builds(self) -> None:
        """N9: a built drain waits for a light job that ends in 9 minutes; a later drain's build has never
        run, and its repository's drain builds took 2 minutes: it starts beside the wait, as it fits."""
        built = self.job(1, "exclusive", "x", NOW - 7200, 300, build="make", repo="r")
        build = {"started": NOW - 700, "ended": NOW - 580, "exit": 0}
        built["state"] = {"state": "running", "phase": "built", "claimed": NOW - 700, "build": build}
        light = self.job(2, "light", "z", NOW - 600, 600)
        light["state"] = {"state": "running", "claimed": NOW - 60, "started": NOW - 60}
        first_run = self.job(3, "exclusive", "y", NOW - 7100, 300, build="make new", repo="r")
        seen = self.run_plan([built, light, first_run], self.turn(NOW - 600), {first_run["id"]: 120.0})
        self.assertEqual(seen[first_run["id"]]["build"], NOW)
        self.assertEqual(seen[built["id"]]["hold"], NOW + 540)

    def test_a_job_queued_past_age_goes_before_newer_work_of_higher_priority(self) -> None:
        """A6: detent's strict measurement at priority 0, with a build, queued over an hour while its
        campaign's priority-1 light evidence fills the slots and keeps arriving. Its build takes the
        first slot that frees, before any light job submitted after it, and its hold follows its build."""
        strict = self.job(1, "strict", "d", NOW - 4000, 300, build="make")
        running = [self.job(10 + k, "light", "d", NOW - 5000, 60.0 * k + 60, priority=1) for k in range(8)]
        for k, j in enumerate(running):
            j["state"] = {"state": "running", "claimed": NOW - 60, "started": NOW - 60}
            j["took"] = 60.0 * k + 120
        newer = self.stream(100, "d", start=NOW - 3900, end=NOW + 3600, every=30, took=600, priority=1)
        seen = self.run_plan([strict, *running, *newer], {}, {strict["id"]: 120.0})
        first = min(seen[j["id"]]["hold"] for j in newer if "hold" in seen[j["id"]])
        self.assertIn("build", seen[strict["id"]], "its build never started")
        self.assertLess(seen[strict["id"]]["build"], first)
        self.assertLessEqual(seen[strict["id"]]["hold"], seen[strict["id"]]["build"] + 120 + TICK)

    def test_a_landing_goes_before_work_queued_hours_past_age(self) -> None:
        """A6's bound: a priority-0 light job queued four hours (four AGEs) and a landing's light job,
        submitted a minute ago, wait for the one free slot: the landing's goes first, as aging stops
        below LANDING_PRIORITY."""
        self.assertLess(self.module.AGED_PRIORITY, self.module.LANDING_PRIORITY)
        running = [self.job(10 + k, "light", "z", NOW - 600, 600) for k in range(7)]
        for j in running:
            j["state"] = {"state": "running", "claimed": NOW - 60, "started": NOW - 60}
        old = self.job(1, "light", "x", NOW - 4 * 3600 - 60, 300)
        landing = self.job(2, "light", "y", NOW - 60, 300, priority=self.module.LANDING_PRIORITY)
        start, _, _ = self.module.plan([*running, old, landing], NOW, {})
        self.assertEqual([j["id"] for j in start], [landing["id"]])

    def test_a_light_stretch_ends_at_its_until_though_a_drain_it_kept_cannot_run(self) -> None:
        """C10 (stale_since): the starved rule cuts X's turn after X's four drains; W's deferred drain, queued
        before the cut, waits behind priority-1 light work for hours. The stretch's record still ends at
        its until, so the turn X9 and Y's three newer drains fall due in counts from its own opening, and
        X9, submitted first, is held first."""
        queue = light_stream(1000, "z", (0, 60), 1, took=240, minutes=5, priority=1)
        queue += light_stream(100, "z", (60, 6 * 3600), 60, took=240, minutes=5, priority=1)
        queue += [q(1 + i, "exclusive", "x", i, 600) for i in range(4)]
        queue += [q(20, "exclusive", "w", 300, 600, priority=-1), q(9, "exclusive", "x", 200 * 60, 600)]
        queue += [q(31 + i, "exclusive", "y", 200 * 60 + 10 * (i + 1), 600) for i in range(3)]
        held = self.held(queue)
        self.assertEqual(min((9, 31, 32, 33), key=lambda n: held[n][0]), 9, {n: held[n] for n in (9, 31, 32, 33)})

    def test_a_drain_kept_by_a_stretch_long_over_waits_a_drain_wait_after_the_last_drain(self) -> None:
        """C10 (stale_due): X7, queued before the starved rule cut X's turn, runs after a job that ends at
        152 minutes; Q's drain runs at 140 in a lull of light work. The stretch ended an hour before, so X7
        is due a DRAIN_WAIT after Q's end, not at once: light work arriving after Q has its stretch."""
        queue = light_stream(1000, "z", (0, 60), 1, took=240, minutes=5, priority=1)
        queue += light_stream(100, "z", (60, 130 * 60), 120, took=240, minutes=5, priority=1)
        queue += light_stream(400, "z", (151 * 60, 300 * 60), 60, took=240, minutes=5, priority=1)
        queue += [q(1 + i, "exclusive", "x", i, 600) for i in range(4)]
        queue += [q(50, "none", "x", 0, 152 * 60, minutes=240), q(7, "exclusive", "x", 6, 600, after=[50])]
        queue.append(q(40, "exclusive", "q", 140 * 60, 600))
        held = self.held(queue)
        self.assertGreaterEqual(held[7][0] - held[40][1], self.drain_wait, f"X7 {held[7]}, Q {held[40]}")

    def test_a_long_deferred_job_ages_within_its_priority(self) -> None:
        """C11 (deferred_aging): a deferred job (priority -1, 60 minutes declared) behind a stream of shorter
        deferred jobs of its campaign (10 minutes, one every 90 s for 6 h). Past AGE it goes first within
        its priority: held within AGE and one short job's run of its submit."""
        queue = [q(1, "light", "a", 1800, 1800, minutes=60, priority=-1)]
        queue += light_stream(100, "a", (0, 6 * 3600), 90, took=480, minutes=10, priority=-1)
        held = self.held(queue, known=False)
        self.assertLessEqual(held[1][0] - 1800, 3600 + 480 + TICK)

    def test_a_turn_cut_after_its_stretch_was_over_keeps_its_fair_share(self) -> None:
        """N13 (reopen_resets): X1 runs in a turn; Y1's 28-minute build then holds X2 and X3, built, back.
        Light work waits past DRAIN_TURN: the starved rule cuts the turn when its stretch (DRAIN_WAIT from
        X1's end) is already over, and the same tick opens the next turn. That turn keeps the cut turn's
        count (X 1, Y 0), so once Y1 is built it goes before X2."""
        queue = [q(100 + i, "light", "z", i, 1500, minutes=25, priority=1) for i in range(8)]
        queue += [q(108 + i, "light", "z", 8 + i, 2700, minutes=45, priority=1) for i in range(16)]
        queue += [q(1, "exclusive", "x", 300, 600), q(2, "exclusive", "x", 301, 600)]
        queue += [q(3, "exclusive", "y", 302, 600, build=28 * 60.0), q(4, "exclusive", "x", 303, 600)]
        held = self.held(queue)
        self.assertLess(held[3][0], held[2][0], {n: held[n] for n in (1, 2, 3, 4)})

    def test_gate_checks_go_before_aged_evidence(self) -> None:
        """N12: evidence (priority 1) queued two hours and a gate check (`verify`'s, GATE_PRIORITY) submitted
        a minute ago wait for the one free slot: the gate check goes first, as aged evidence rises only
        between evidence and gate checks."""
        self.assertLess(1, self.module.AGED_PRIORITY)
        self.assertLess(self.module.AGED_PRIORITY, self.module.GATE_PRIORITY)
        running = [self.job(10 + k, "light", "z", NOW - 600, 600) for k in range(7)]
        for j in running:
            j["state"] = {"state": "running", "claimed": NOW - 60, "started": NOW - 60}
        old = self.job(1, "light", "x", NOW - 2 * 3600, 300, priority=1)
        gate = self.job(2, "light", "y", NOW - 60, 300, priority=self.module.GATE_PRIORITY)
        start, _, _ = self.module.plan([*running, old, gate], NOW, {})
        self.assertEqual([j["id"] for j in start], [gate["id"]])

    def test_an_expired_drain_turn_is_not_cut_and_carries_no_count(self) -> None:
        """C16 (expired_since): X's turn opens at 20 minutes and ends at 80; X5-X7 run later in lulls. L, a
        starved priority-1 job held by its build slot, would have the starved rule cut that long-expired
        turn at X7's end and carry its count (X 7, Y 0) into the turn X8 and Y1 open. The expired turn is
        cleared instead, so the new turn counts from its own opening, and X8, submitted first, goes first."""
        queue = light_stream(1000, "z", (0, 40), 1, took=600, minutes=10, priority=0)
        queue += [q(1 + i, "exclusive", "x", i, 600) for i in range(4)]
        queue += [q(5, "exclusive", "x", 100 * 60, 600), q(6, "exclusive", "x", 120 * 60, 600)]
        queue.append(q(50, "none", "z", 90 * 60, 200 * 60, minutes=240, slot="s1"))
        queue.append(q(51, "light", "z", 100 * 60, 300, minutes=5, priority=1, slot="s1"))
        queue.append(q(7, "exclusive", "x", 158 * 60, 600))
        queue += light_stream(2000, "z", (160 * 60, 160 * 60 + 16), 1, took=1200, minutes=20, priority=0)
        queue += [q(8, "exclusive", "x", 162 * 60, 600), q(31, "exclusive", "y", 163 * 60, 600)]
        held = self.held(queue)
        self.assertLess(held[8][0], held[31][0], {n: held[n] for n in (7, 8, 31)})

    def test_a_gate_check_starts_beside_an_overdue_drain(self) -> None:
        """N18: a built drain, due 5 minutes ago, waits for a running light job that ends in 9 minutes. A
        gate check (GATE_PRIORITY) expected to run 10 starts at once; evidence of the same length waits for
        the drain."""
        built = self.job(1, "exclusive", "x", NOW - 1500, 300)
        built["state"] = {"state": "running", "phase": "built", "claimed": NOW - 700}
        built["spec"]["build"] = "make"
        light = self.job(2, "light", "z", NOW - 600, 600)
        light["state"] = {"state": "running", "claimed": NOW - 60, "started": NOW - 60}
        gate = self.job(3, "light", "y", NOW - 60, 600, priority=self.module.GATE_PRIORITY)
        evidence = self.job(4, "light", "w", NOW - 60, 600, priority=1)
        start, _, _ = self.module.plan([built, light, gate, evidence], NOW, self.turn(NOW - 300))
        self.assertEqual([j["id"] for j in start], [gate["id"]])

    def test_a_stream_of_gate_checks_holds_a_due_drain_a_drain_wait_at_most(self) -> None:
        """N22: X's drain is due at 21 minutes while a 30-minute light job runs; gate checks (10 minutes,
        GATE_PRIORITY) arrive every 4 minutes for 3 hours, so one always runs. They start beside the due
        drain for DRAIN_WAIT past its due; then the drain goes: held within that and the running work's
        end (30 minutes past its due), not after the stream."""
        queue = [q(1, "light", "z", 0, 1800, minutes=30), q(2, "exclusive", "x", 60, 600)]
        gate = self.module.GATE_PRIORITY
        queue += light_stream(100, "g", (600, 600 + 3 * 3600), 240, took=600, minutes=10, priority=gate)
        held = self.held(queue)
        self.assertLessEqual(held[2][0] - (60 + self.drain_wait), 30 * 60, held[2])

    def test_a_gate_check_waits_beside_a_drain_past_its_first_due_though_a_drain_of_the_turn_just_ended(
        self,
    ) -> None:
        """C23: a turn opened 50 minutes ago; built drain X, due when it opened, waits for a light job that
        ends in 9 minutes, and Y, a drain of the turn, ended 5 minutes ago. X is DRAIN_WAIT past its first
        due, so a gate check expected to run 10 minutes waits; Y's end moves no due."""
        turn = {"until": NOW + 600, "for": "drain turn", "opened": NOW - 3000, "since": NOW - 3000}
        self.assertFalse(self.gate_starts(turn, NOW - 4200, [NOW - 300])[0])

    def test_a_stream_of_gate_checks_holds_each_drain_of_a_turn_from_its_first_due(self) -> None:
        """C23: four of X's drains (10 minutes each) fall due at 21 minutes while a 30-minute light job
        runs, beside N22's stream of gate checks. The third, the last of the turn's batch, takes its hold
        within DRAIN_WAIT, a running gate check and the two drains before it past its due (49 minutes), not
        a DRAIN_WAIT past each drain's end (96). The fourth waits for the next turn, by the batch rule."""
        queue = [q(1, "light", "z", 0, 1800, minutes=30)]
        queue += [q(2 + k, "exclusive", "x", 60 + k, 600) for k in range(4)]
        gate = self.module.GATE_PRIORITY
        queue += light_stream(100, "g", (600, 600 + 3 * 3600), 240, took=600, minutes=10, priority=gate)
        held = self.held(queue)
        late = sorted((held[2 + k][0] - (60 + k) - self.drain_wait) / 60 for k in range(4))
        self.assertLessEqual(late[2], 20 + 10 + 2 * 10 + 2, late)

    def test_a_gate_check_starts_beside_a_drain_until_a_drain_wait_past_its_due_with_no_turn_open(self) -> None:
        """The bound with no turn record (none opened, `campaign window --close`, a stretch or turn over): X
        opens the turn on this tick, its due counted from the last drain, one run in a lull. The gate check
        starts 5 minutes past that due and waits 25 minutes past it."""
        self.assertTrue(self.gate_starts({}, NOW - 6000, [NOW - 1500])[0])
        self.assertFalse(self.gate_starts({}, NOW - 6000, [NOW - 2700])[0])

    def test_a_gate_check_waits_beside_a_drain_submitted_into_an_open_turn_past_its_bound(self) -> None:
        """The bound for a drain submitted into an open turn: its due is its submit plus DRAIN_WAIT. The gate
        check starts 5 minutes past it and waits 25 minutes past it."""
        turn = {"until": NOW + 600, "for": "drain turn", "opened": NOW - 3600, "since": NOW - 3600}
        self.assertTrue(self.gate_starts(turn, NOW - 1500, [NOW - 4000])[0])
        self.assertFalse(self.gate_starts(turn, NOW - 2700, [NOW - 4000])[0])

    def test_a_gate_check_waits_beside_a_drain_past_its_first_due_though_a_drain_of_a_window_just_ended(
        self,
    ) -> None:
        """C25: C23's case in a manual window (`campaign window` names its purpose): X was due when the window
        opened 50 minutes ago, and Y, a drain of the window, ended 5 minutes ago. The gate check waits."""
        window = {"until": NOW + 600, "for": "release", "opened": NOW - 3000}
        self.assertFalse(self.gate_starts(window, NOW - 4200, [NOW - 300])[0])

    def test_a_gate_check_waits_beside_a_drain_of_an_expired_window_past_its_due(self) -> None:
        """The bound once a manual window is over: X's due counts from the last drain, one of the window, 50
        minutes ago, and X opens a turn on this tick. The gate check waits."""
        window = {"until": NOW - 60, "for": "release", "opened": NOW - 3600}
        self.assertFalse(self.gate_starts(window, NOW - 6000, [NOW - 3000])[0])

    def test_a_gate_check_waits_beside_a_kept_drain_past_its_kept_due_though_a_drain_ran_inside_the_stretch(
        self,
    ) -> None:
        """C26: the starved rule cut the turn at Y1's end, 45 minutes ago; Y2 ran in a lull inside the light
        stretch and ended 28 minutes ago. Kept drain X opens the turn when the stretch ends, 25 minutes ago,
        and the turn carries the kept due: on a tick of the turn, the gate check waits beside X."""
        stretch = {"until": NOW - 1500, "for": "light stretch", "opened": NOW - 2700, "since": NOW - 5000}
        started, turn = self.gate_starts(stretch, NOW - 6000, [NOW - 2700, NOW - 1700], now=NOW - 1500)
        self.assertEqual((started, turn["for"]), (True, "drain turn"))
        self.assertFalse(self.gate_starts(turn, NOW - 6000, [NOW - 2700, NOW - 1700])[0])

    def test_a_gate_check_waits_beside_a_drain_whose_turn_expired_and_the_next_turn_counts_from_its_opening(
        self,
    ) -> None:
        """The bound when a drain's turn ends before its admission: on the tick the turn expires, X's first due
        is its due when that turn opened, and the gate check waits. The next turn counts from its own
        opening, from Y's end inside the expired turn (turn_stream's fourth drain, by the batch rule): there
        it starts, 5 minutes past that due."""
        turn = {"until": NOW - 1200, "for": "drain turn", "opened": NOW - 4800, "since": NOW - 4800}
        started, turn = self.gate_starts(turn, NOW - 6000, [NOW - 1500])
        self.assertEqual((started, turn["for"], turn["opened"]), (False, "drain turn", NOW))
        self.assertTrue(self.gate_starts(turn, NOW - 6000, [NOW - 1500], now=NOW + 30)[0])

    def test_a_stream_of_gate_checks_holds_each_drain_of_a_window_from_its_first_due(self) -> None:
        """C25: turn_stream's queue in a manual window opened at 0 for 3 hours: the drains are due at once.
        The third takes its hold within its submit, DRAIN_WAIT twice, a running gate check and the two
        drains before it (72 minutes; 69 here), not a DRAIN_WAIT past each drain's end (116)."""
        queue = [q(1, "light", "z", 0, 1800, minutes=30)]
        queue += [q(2 + k, "exclusive", "x", 60 + k, 600) for k in range(4)]
        gate = self.module.GATE_PRIORITY
        queue += light_stream(100, "g", (600, 600 + 3 * 3600), 240, took=600, minutes=10, priority=gate)
        window = {"until": queue_sim.BASE + 3 * 3600, "for": "release", "opened": queue_sim.BASE}
        held = self.held(queue, window=window)
        after = sorted((held[2 + k][0] - (60 + k)) / 60 for k in range(4))
        self.assertLessEqual(after[2], 20 + 20 + 10 + 2 * 10 + 2, after)

    def test_a_drain_kept_through_a_stretch_with_a_drain_inside_it_is_held_from_its_kept_due(self) -> None:
        """C26: eight 65-minute light jobs fill the slots; X1 is held at 65 and, with L (priority 1) waiting,
        its end at 76 cuts the turn: the stretch runs to the kept due, 96. X2 and X3 are kept; X2 (13
        minutes) runs in a lull inside the stretch, and from 84 gate checks arrive every 4 minutes. X3 takes
        its hold within DRAIN_WAIT, a running gate check and a tick of its kept due (31 minutes), not of X2's
        end (47)."""
        queue = [q(10 + i, "light", "w", 0, 3900, minutes=65) for i in range(8)]
        queue.append(q(2, "exclusive", "x", 0, 600))
        queue.append(q(1, "light", "l", 30, 300, minutes=5, priority=1))
        queue.append(q(3, "exclusive", "x", 1800, 13 * 60, minutes=13))
        queue.append(q(4, "exclusive", "x", 1801, 15 * 60, minutes=15))
        gate = self.module.GATE_PRIORITY
        queue += light_stream(100, "g", (84 * 60, 84 * 60 + 2 * 3600), 240, took=600, minutes=10, priority=gate)
        held = self.held(queue)
        kept = held[2][1] + self.drain_wait
        self.assertLessEqual(held[3][1], kept, (held[3], kept))  # X2 ran inside the stretch
        self.assertLessEqual((held[4][0] - kept) / 60, 20 + 10 + 1, (held[4], kept))

    def test_campaign_window_shows_a_light_stretch_until_the_worker_ends_it(self) -> None:
        """N15: `campaign window` names the light stretch while its record sets dues, past its until too."""
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"CAMPAIGN_JOBS": d}):
            ended = time.time() - 60
            stretch = {"until": ended, "for": "light stretch", "opened": ended - 1200, "since": ended - 4800}
            with open(os.path.join(d, ".window"), "w") as f:
                json.dump(stretch, f)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.module.cmd_window(argparse.Namespace(close=False, minutes=None, purpose=None))
            self.assertIn("light stretch until", out.getvalue())

    def test_the_2026_11_30_queue_admits_xapiands_drain_after_one_drain_and_the_stretch(self) -> None:
        """A4: the 2026-11-30 queue (tests/queue_sim.py INCIDENT) at the worker's 2 s tick, the plan knowing
        what it knew that morning: xapiand's drain 1ce080, due at 08:52:35 (its submit plus DRAIN_WAIT),
        takes its hold within 40 minutes of its due (36.4 in the replay), second in its turn: the turn's
        first drain, one of detent's, is held and ends inside that bound, and 1ce080 follows at its end.
        The code before this quest held six of detent's drains ahead of it, 132 minutes past its due."""
        queue = queue_sim.incident_queue()
        run = queue_sim.simulate(self.module, queue, tick=queue_sim.WORKER_TICK, known=True)
        rows = {q["record"]: q for q in queue}
        due = rows[queue_sim.XAPIAND_DRAIN]["submitted"] + self.drain_wait
        admitted = queue_sim.admitted(run, queue, queue_sim.XAPIAND_DRAIN)
        held = {k: (a - queue_sim.BASE, b - queue_sim.BASE) for k, level, a, b in run["holds"] if level == "exclusive"}
        ids = {q["record"]: f"{q['id']:06d}" for q in queue}
        detent = [r for r, q in rows.items() if q["level"] == "exclusive" and q["campaign"] == "detent"]
        ahead = [r for r in detent if held[ids[r]][0] < admitted and rows[r]["submitted"] < due]
        self.assertLessEqual(len(ahead), 1, f"detent's drains held ahead of it: {ahead}")
        self.assertLessEqual(admitted - due, 40 * 60, f"{(admitted - due) / 60:.1f} min past its due")
        first = [held[ids[r]] for r in ahead]  # the turn's first drain: held, and 1ce080 right after it
        self.assertEqual(len(first), 1, "the turn's first drain")
        self.assertLessEqual(admitted, first[0][1] + 60, f"the first drain ended at {first[0][1] / 60:.1f} min")


def light_stream(first: int, campaign: str, span: tuple[float, float], every: float, **kw: Any) -> list[dict[str, Any]]:
    """queue_sim entries: light jobs of CAMPAIGN from FIRST, one every EVERY seconds in SPAN (start, end),
    each running kw's TOOK."""
    took, out, at = kw.pop("took"), list[dict[str, Any]](), span[0]
    while at < span[1]:
        out.append(q(first + len(out), "light", campaign, at, took, **kw))
        at += every
    return out


def q(n: int, level: str, campaign: str, submitted: float, took: float, **kw: Any) -> dict[str, Any]:
    """A queue_sim entry: job N of CAMPAIGN at LEVEL, submitted SUBMITTED seconds in, running TOOK."""
    out: dict[str, Any] = {"id": n, "level": level, "minutes": kw.pop("minutes", 10), "priority": kw.pop("priority", 0)}
    out.update(campaign=campaign, submitted=float(submitted), after=kw.pop("after", []), took=float(took), **kw)
    return out


if __name__ == "__main__":
    unittest.main()
