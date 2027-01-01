"""Drains take turns by campaign and keep their due, and no queued job starves behind newer work: inside
a drain turn the campaign with fewer drains admitted goes next, by priority first; light work and drains
go in readiness order (light work waits only for the drains queued before it); a built drain is not held
back by a later drain's build; a job queued past AGE goes before newer work of any priority."""

from __future__ import annotations

import argparse
import contextlib
import io
import os
import sys
import tempfile
import unittest
from typing import Any
from unittest import mock

import queue_sim
import quiet
from harness import campaign_module

NOW = 1_800_000_000.0
TICK = 30.0


class Fairness(unittest.TestCase):
    """The worker's tick (plan) run over job records and a clock, 8 light slots: each claim takes its hold
    at once, a build ends after its seconds, and a job after its own."""

    def setUp(self) -> None:
        env = {k: v for k, v in os.environ.items() if not k.startswith("CAMPAIGN_")}
        for patch in (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(os, "cpu_count", lambda: 16),
            mock.patch.object(
                quiet, "splits_cores", lambda environ=None: True
            ),  # strict jobs keep a heavy slot beside light work
        ):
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

    def held(self, queue: list[dict[str, Any]], *, known: bool = True) -> dict[int, tuple[float, float]]:
        """QUEUE through tests/queue_sim.py's host: each job's first hold (not a build's), as seconds from
        the queue's start to its grant and to its end, by the job's number."""
        run = queue_sim.simulate(self.module, queue, known=known)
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

    def test_light_work_that_waited_a_turn_waits_only_for_the_drains_queued_before_it(self) -> None:
        """C2, the bound the starved rule kept, under the readiness order: X's drain ran in the turn, so Y's
        drain goes before X's older one; a priority-1 job queued over an hour, after both drains, starts the
        tick the second one ends, ahead of the stream of light work queued after it."""
        x1 = self.job(1, "exclusive", "x", NOW - 7300, 300)
        x1["state"] = {"state": "done", "claimed": NOW - 300, "admitted": NOW - 300, "started": NOW - 300}
        x1["state"]["ended"] = NOW - 1
        x2 = self.job(2, "exclusive", "x", NOW - 7200, 300)
        y1 = self.job(3, "exclusive", "y", NOW - 7000, 300)
        waited = self.job(4, "light", "x", NOW - 4000, 300, priority=1)
        busy = self.stream(100, "w", start=NOW + 30, end=NOW + 1500, every=20, took=240)
        seen = self.run_plan([x1, x2, y1, waited, *busy], self.turn(NOW - 900))
        self.assertLess(seen[y1["id"]]["hold"], seen[x2["id"]]["hold"], "the turn's count")
        last = max(seen[x2["id"]]["ended"], seen[y1["id"]]["ended"])
        self.assertGreaterEqual(seen[waited["id"]]["hold"], last, "it went ahead of a drain queued before it")
        self.assertLessEqual(seen[waited["id"]]["hold"], last + TICK, "it starved")
        self.assertLessEqual(seen[waited["id"]]["hold"], min(seen[j["id"]]["hold"] for j in busy))

    def test_a_drain_waiting_for_its_slot_holds_no_one_up_then_goes_in_readiness_order(self) -> None:
        """A2, N4, under the readiness order: B waits for its slot, held by a light job ending in 9 minutes.
        Meanwhile a priority-1 job queued after B starts at once (B holds no one up), and C, another
        campaign's drain, arrives in the turn. Once the slot frees, B goes first, C after it, and the stream
        of light work queued after both waits for them."""
        ran = self.job(1, "exclusive", "x", NOW - 7300, 300)
        ran["state"] = {"state": "done", "claimed": NOW - 300, "admitted": NOW - 300, "started": NOW - 300}
        ran["state"]["ended"] = NOW - 1
        slot = {"commit": "c0ffee", "slot": "s"}
        b = self.job(2, "exclusive", "y", NOW - 7200, 300, **slot)
        m = self.job(3, "light", "x", NOW - 600, 560, **slot)
        m["state"] = {"state": "running", "claimed": NOW - 60, "started": NOW - 60}
        waited = self.job(4, "light", "x", NOW - 4000, 300, priority=1)
        c = self.job(5, "exclusive", "z", NOW + 310, 300)
        busy = self.stream(100, "w", start=NOW + 520, end=NOW + 2700, every=60, took=120, minutes=2)
        seen = self.run_plan([ran, b, m, waited, c, *busy], self.turn(NOW - 900))
        self.assertEqual(seen[waited["id"]]["hold"], NOW, "a drain waiting for its slot held it up")
        self.assertLessEqual(seen[b["id"]]["hold"], seen[m["id"]]["ended"] + TICK)
        self.assertGreaterEqual(seen[c["id"]]["hold"], seen[b["id"]]["ended"])
        self.assertGreaterEqual(min(seen[j["id"]]["hold"] for j in busy), seen[c["id"]]["ended"])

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

    def test_a_deferred_drain_behind_light_work_holds_no_later_turn_back(self) -> None:
        """C10 (stale_since): W's deferred drain waits behind priority-1 light work for hours after X's four
        drains. The turn X9 and Y's three newer drains fall due in counts from its own opening, and X9,
        submitted first, is held first. DEFER_MAX is past the 6 h stream, so W stays deferred throughout."""
        pinned = mock.patch.object(sys.modules[self.module.plan.__module__], "DEFER_MAX", 7 * 3600)
        pinned.start()
        self.addCleanup(pinned.stop)
        queue = light_stream(1000, "z", (0, 60), 1, took=240, minutes=5, priority=1)
        queue += light_stream(100, "z", (60, 6 * 3600), 60, took=240, minutes=5, priority=1)
        queue += [q(1 + i, "exclusive", "x", i, 600) for i in range(4)]
        queue += [q(20, "exclusive", "w", 300, 600, priority=-1), q(9, "exclusive", "x", 200 * 60, 600)]
        queue += [q(31 + i, "exclusive", "y", 200 * 60 + 10 * (i + 1), 600) for i in range(3)]
        held = self.held(queue)
        self.assertGreater(held[20][0], 200 * 60, f"W {held[20]}: still deferred when X9 is submitted")
        self.assertEqual(min((9, 31, 32, 33), key=lambda n: held[n][0]), 9, {n: held[n] for n in (9, 31, 32, 33)})

    def test_a_drain_ready_late_is_due_a_drain_wait_after_it_became_ready(self) -> None:
        """C10 (stale_due), under readiness: X7, queued at the start, runs after a job that ends at 152
        minutes; Q's drain runs at 140 in a lull of light work. X7 is due a DRAIN_WAIT after it became ready
        (152), not after Q's end: the light work queued after it runs until then, and X7 takes its hold
        by its due plus one light job's run."""
        queue = light_stream(1000, "z", (0, 60), 1, took=240, minutes=5, priority=1)
        queue += light_stream(100, "z", (60, 130 * 60), 120, took=240, minutes=5, priority=1)
        queue += light_stream(400, "z", (151 * 60, 300 * 60), 60, took=240, minutes=5, priority=1)
        queue += [q(1 + i, "exclusive", "x", i, 600) for i in range(4)]
        queue += [q(50, "none", "x", 0, 152 * 60, minutes=240), q(7, "exclusive", "x", 6, 600, after=[50])]
        queue.append(q(40, "exclusive", "q", 140 * 60, 600))
        held = self.held(queue)
        self.assertGreaterEqual(held[7][0], 152 * 60, f"X7 {held[7]}")
        self.assertLessEqual(held[7][0], 152 * 60 + self.drain_wait + 240 + 2 * TICK, f"X7 {held[7]}")

    def test_a_long_deferred_job_ages_within_its_priority(self) -> None:
        """C11 (deferred_aging): a deferred job (priority -1, 60 minutes declared) behind a stream of shorter
        deferred jobs of its campaign (10 minutes, one every 90 s for 6 h). Past AGE it goes first within
        its priority: held within AGE and one short job's run of its submit."""
        queue = [q(1, "light", "a", 1800, 1800, minutes=60, priority=-1)]
        queue += light_stream(100, "a", (0, 6 * 3600), 90, took=480, minutes=10, priority=-1)
        held = self.held(queue, known=False)
        self.assertLessEqual(held[1][0] - 1800, 3600 + 480 + TICK)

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
        """C16 (expired_since): X's turn opens at 20 minutes and ends at 80; X5-X7 run later in lulls, beside
        L, a priority-1 job held by its build slot. The expired turn is cleared, so the turn X8 and Y1 open
        counts from its own opening (not X's 7), and X8, submitted first, goes first."""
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

    def test_a_gate_check_waits_beside_an_overdue_drain_as_other_light_work_does(self) -> None:
        """A built drain, due 5 minutes ago, waits for a running light job that ends in 9 minutes. Neither a
        gate check (GATE_PRIORITY) nor evidence expected to run 10 minutes starts beside it: both would hold
        it back."""
        built = self.job(1, "exclusive", "x", NOW - 1500, 300)
        built["state"] = {"state": "running", "phase": "built", "claimed": NOW - 700}
        built["spec"]["build"] = "make"
        light = self.job(2, "light", "z", NOW - 600, 600)
        light["state"] = {"state": "running", "claimed": NOW - 60, "started": NOW - 60}
        gate = self.job(3, "light", "y", NOW - 60, 600, priority=self.module.GATE_PRIORITY)
        evidence = self.job(4, "light", "w", NOW - 60, 600, priority=1)
        start, _, _ = self.module.plan([built, light, gate, evidence], NOW, self.turn(NOW - 300))
        self.assertEqual([j["id"] for j in start], [])

    def test_campaign_window_refuses_a_purpose_the_worker_writes(self) -> None:
        """N29: `campaign window --for` with a turn record's own purpose would open that record, not a window:
        it refuses, names the purpose, and writes nothing."""
        for purpose in self.module.WORKER_TURNS:
            with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"CAMPAIGN_JOBS": d}):
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    code = self.module.cmd_window(argparse.Namespace(close=False, minutes=60, purpose=purpose))
                self.assertEqual((code, os.path.exists(os.path.join(d, ".window"))), (2, False))
                self.assertIn(repr(purpose), err.getvalue())

    def test_the_2026_11_30_queue_admits_xapiands_drain_after_one_drain(self) -> None:
        """A4: the 2026-11-30 queue (tests/queue_sim.py INCIDENT) at the worker's 2 s tick, the plan knowing
        what it knew that morning: xapiand's drain 1ce080, due at 08:52:35 (its submit plus DRAIN_WAIT),
        takes its hold within 40 minutes of its due, second in its turn: the turn's first drain, one of
        detent's, is held and ends inside that bound, and no drain is held between its end and 1ce080
        (whose build, light work, waits for that hold to end); every other hold granted between is a
        drain's build or ends by 1ce080's build end.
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
        first = [held[ids[r]] for r in ahead]  # the turn's first drain: held, and 1ce080 next after it
        self.assertEqual(len(first), 1, "the turn's first drain")
        between = [k for k, (a, _) in held.items() if first[0][1] <= a < admitted]
        self.assertEqual(between, [], f"drains held between the first drain's end and {queue_sim.XAPIAND_DRAIN}")
        x, drained = ids[queue_sim.XAPIAND_DRAIN], {ids[r] for r, q in rows.items() if q["level"] == "exclusive"}
        built = next(b for k, _, _, b in run["holds"] if k == f"{x}:build") - queue_sim.BASE
        late = [
            k
            for k, _, a, b in run["holds"]
            if first[0][1] <= a - queue_sim.BASE < admitted
            and not (k.endswith(":build") and k.partition(":")[0] in drained)
            and b - queue_sim.BASE > built
        ]
        self.assertEqual(late, [], f"holds granted before {queue_sim.XAPIAND_DRAIN} that held it past its build")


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
