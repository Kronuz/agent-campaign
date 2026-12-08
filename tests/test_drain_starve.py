"""A built drain runs within a bound, whatever light work is queued, and light work within one, whatever
drains are queued: one order by readiness. A drain is due DRAIN_WAIT after it became ready, whatever drain
ran since; light work ready before it goes ahead of it, and light work ready after it starts only if it
ends by its due (or the running work's end, when later). The bounds are `plan`'s docstring's."""

from __future__ import annotations

import json
import os
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import harness  # noqa: F401  # first: it puts the tools' directory on sys.path
import quiet
from harness import campaign_module

NOW = 1_800_000_000.0
TICK = 30.0
HEAVY = ("strict", "exclusive")
STORE = os.environ.get("DRAIN_STARVE_STORE", "")  # the job store the 2026-12-07 replay reads, read-only
CPUS = os.cpu_count() or 16  # the host's, which the worker's light slots followed that night


def simulate(
    module: Any,
    jobs: list[dict[str, Any]],
    turn: dict[str, Any],
    span: tuple[float, float],
    *,
    tick: float = TICK,
    gone: dict[str, float] | None = None,
) -> tuple[dict[str, dict[str, float]], list[dict[str, Any]]]:
    """JOBS through MODULE's plan over SPAN (from, until), each arriving at its submit and claimed jobs taking
    their holds at once (a built drain when admitted). A job runs its "took" seconds, a build its
    "build_took"; a job in GONE leaves the queue at its time if still queued there. Returns, per job,
    when its build started ("build"), it took its hold ("hold"), what it was expected to run then
    ("expect"), and when it ended ("ended"); and the turn records, one per tick."""
    gone = gone or {}
    records = {j["id"]: {k: v for k, v in j.items() if k not in ("took", "build_took")} for j in jobs}
    took = {j["id"]: float(j["took"]) for j in jobs}
    builds = {j["id"]: float(j.get("build_took", 0.0)) for j in jobs}
    seen: dict[str, dict[str, float]] = {jid: {} for jid in records}
    turns: list[dict[str, Any]] = []
    now, until = span
    while now < until:
        for jid, j in records.items():
            st = j["state"]
            if st.get("phase") == "build" and float(st["build"]["started"]) + builds[jid] <= now:
                st.update(phase="built", build={**st["build"], "ended": float(st["build"]["started"]) + builds[jid]})
            elif st["state"] == "running" and st.get("started") and float(st["started"]) + took[jid] <= now:
                seen[jid]["ended"] = end = float(st["started"]) + took[jid]
                j["state"] = {**st, "state": "done", "ended": end}
            elif st["state"] == "queued" and gone.get(jid, float("inf")) <= now:
                j["state"] = {**st, "state": "cancelled", "ended": gone[jid]}
        arrived = [j for j in records.values() if float(j["spec"]["submitted"]) <= now]
        history: dict[tuple[str, str, str], list[float]] = {}
        for j in sorted(arrived, key=lambda j: j["id"]):
            st = j["state"]
            if st.get("state") == "done" and st.get("started") and st.get("ended"):
                history.setdefault(module.run_kind(j["spec"]), []).append(float(st["ended"]) - float(st["started"]))
        begun, skip, turn = module.plan(arrived, now, turn)
        turns.append(turn)
        for j in skip:
            records[j["id"]] = {**j, "state": {**j["state"], "state": "skipped", "ended": now}}
        for j in begun:
            st = {**j["state"], "state": "running"}
            if j["state"]["state"] == "running":  # built: admitted to its hold
                st.update(admitted=now, started=now)
            elif st.get("phase") == "build":
                st.update(claimed=now, build={"started": now})
                seen[j["id"]]["build"] = now
            elif st.get("phase") == "built":  # claimed: it waits for its admission
                st.update(claimed=now)
            else:
                st.update(claimed=now, started=now)
            if st.get("started") == now:
                seen[j["id"]].update(hold=now, expect=module.expected_seconds(j["spec"], history))
            records[j["id"]] = {**j, "state": st}
        now += tick
    return seen, turns


class Bound(unittest.TestCase):
    """The worker's tick (plan) over job records and a clock, 8 light slots, strict jobs draining (macOS)."""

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

    def job(self, n: int, level: str, campaign: str, submitted: float, minutes: int, **spec: Any) -> dict[str, Any]:
        """A queued job of CAMPAIGN declaring MINUTES, which it runs to the second: its expectation is exact."""
        fields: dict[str, Any] = {"level": level, "minutes": minutes, "priority": 0, "submitted": submitted}
        fields.update({"after": [], "cmd": f"job {n}", "cwd": "", "campaign": campaign, "repo": "", **spec})
        return {"id": f"{n:06d}", "spec": fields, "state": {"state": "queued"}, "took": 60.0 * minutes}

    def running(self, j: dict[str, Any], started: float) -> dict[str, Any]:
        j["state"] = {"state": "running", "claimed": started, "started": started}
        return j

    def ended(self, j: dict[str, Any], at: float) -> dict[str, Any]:
        """J as a drain that ran and ended at AT."""
        st: dict[str, Any] = {"state": "done", "claimed": at - 200, "admitted": at - 180, "started": at - 180}
        j["state"] = {**st, "ended": at}
        return j

    def built(self, j: dict[str, Any], claimed: float) -> dict[str, Any]:
        """J as a drain claimed at CLAIMED with nothing to build, waiting for its admission."""
        j["state"] = {"state": "running", "phase": "built", "claimed": claimed}
        return j

    def outlasting(
        self, seen: dict[str, dict[str, float]], after: list[dict[str, Any]], until: float, by: float
    ) -> list[str]:
        """The jobs of AFTER (ready after a drain) that took their hold before UNTIL expected to end past BY."""
        return [
            f"{j['id']} at {s['hold'] - NOW:+.0f} s, ends {s['hold'] + s['expect'] - NOW:+.0f} s"
            for j in after
            if "hold" in (s := seen[j["id"]]) and s["hold"] < until and s["hold"] + s["expect"] > by
        ]

    def test_light_work_longer_than_the_drains_wait_waits_for_it(self) -> None:
        """A1: a drain ready 5 minutes ago (due in 15) beside a light job ending in 9, with light jobs queued
        after it that run 20 and 30 minutes and a stream of 5-minute ones. The drain takes its hold at its
        due; no light job queued after it ends past max(its due, the running job's end); the long ones
        start after it."""
        ready = NOW - 300
        drain = self.job(1, "exclusive", "d", ready, 5)
        due = ready + self.drain_wait
        running = self.running(self.job(2, "light", "c", NOW - 600, 10), NOW - 60)
        end = NOW - 60 + 600
        long = [self.job(3, "light", "a", NOW - 120, 30), self.job(4, "light", "a", NOW - 110, 20)]
        stream = [self.job(10 + k, "light", "b", NOW - 100 + 120 * k, 5) for k in range(30)]
        seen, _ = simulate(self.module, [drain, running, *long, *stream], {}, (NOW, NOW + 7200))
        hold = seen[drain["id"]].get("hold", float("inf"))
        self.assertLessEqual(hold, max(due, end) + TICK, f"drain held {hold - NOW:+.0f} s, due {due - NOW:+.0f} s")
        self.assertEqual(self.outlasting(seen, [*long, *stream], hold, max(due, end)), [])
        for j in long:
            self.assertGreaterEqual(seen[j["id"]].get("hold", 0.0), seen[drain["id"]]["ended"], j["id"])

    def test_the_2026_12_07_shape_runs_the_due_drain_first(self) -> None:
        """A1, msg-295, round 5: a drain turn is open and its first drain just ended. The next drain
        (Detent's, queued since 17:49) is due, so no unstarted light job goes ahead of it: it takes its
        hold at once; a priority-1 job queued before it and a 56-minute suite queued after it (34dc63)
        start when it ends. No light stretch is cut."""
        ran = self.ended(self.job(1, "exclusive", "d", NOW - 15_000, 3), NOW - 4)
        nxt = self.built(self.job(2, "exclusive", "d", NOW - 14_995, 3), NOW - 200)
        before = self.job(3, "light", "d", NOW - 16_000, 5, priority=1)
        suite = self.job(4, "light", "c", NOW - 1700, 56)
        turn = {"until": NOW + 3400, "for": "drain turn", "opened": NOW - 200, "since": NOW - 200}
        seen, turns = simulate(self.module, [ran, nxt, before, suite], turn, (NOW, NOW + 7200))
        self.assertNotIn("light stretch", {t.get("for") for t in turns})
        self.assertEqual(seen[nxt["id"]].get("hold"), NOW, "the due drain waited")
        end = seen[nxt["id"]]["ended"]
        for j in (before, suite):
            self.assertGreaterEqual(seen[j["id"]].get("hold", 0.0), end, f"{j['id']} went ahead of the due drain")
            self.assertLessEqual(seen[j["id"]].get("hold", float("inf")), end + TICK, f"{j['id']} starved")

    def test_a_long_suite_waits_at_most_one_drain_turn(self) -> None:
        """The light ceiling: a 56-minute suite queued after one drain (due in 10 minutes) and with a stream
        of drains, one every 5 minutes. It cannot end by the first drain's due, so it waits; once that
        drain is due no unstarted light job goes ahead of the due drains, and the suite starts within one
        DRAIN_TURN of that due, after the first drain. Every drain queued after it took its hold waits
        for it."""
        first = self.job(1, "exclusive", "x", NOW - 600, 5)
        suite = self.job(2, "light", "c", NOW - 60, 56)
        stream = [self.job(10 + k, "exclusive", "y", NOW - 30 + 300 * k, 5) for k in range(12)]
        seen, _ = simulate(self.module, [first, suite, *stream], {}, (NOW, NOW + 10_800))
        hold = seen[suite["id"]].get("hold", float("inf"))
        due = float(first["spec"]["submitted"]) + self.drain_wait
        self.assertGreaterEqual(hold, seen[first["id"]]["ended"])
        self.assertLessEqual(hold, due + 3600 + TICK, f"the suite starved: {hold - NOW:+.0f} s")  # DRAIN_TURN
        for d in stream:
            if float(d["spec"]["submitted"]) > hold:
                self.assertGreaterEqual(seen[d["id"]].get("hold", float("inf")), seen[suite["id"]]["ended"], d["id"])

    def test_a_drain_ending_does_not_restart_another_campaigns_wait(self) -> None:
        """A2, one tick: X's drain ended ten seconds ago; Y's, ready 1300 s ago, is due: it is claimed now,
        and a light job that would end past its due waits for it."""
        x = self.ended(self.job(1, "exclusive", "x", NOW - 2000, 3), NOW - 10)
        y = self.job(2, "exclusive", "y", NOW - 1300, 3)
        light = self.job(3, "light", "w", NOW - 60, 10)
        start, _, _ = self.module.plan([x, y, light], NOW, {})
        self.assertEqual([j["id"] for j in start], [y["id"]])

    def test_drains_of_several_campaigns_run_in_drain_order_within_the_bound(self) -> None:
        """A2: X's, Y's and Z's drains, ready 20, 17 and 13 minutes ago, are due now, in 3 and in 7 minutes;
        each runs 10. With no turn to batch them (DRAIN_TURN 0) and a stream of another campaign's
        2-minute light work, each takes its hold by its due or the end of the drain before it, in drain
        order: no drain's end restarts the next one's wait."""
        os.environ["CAMPAIGN_DRAIN_TURN"] = "0"
        ready = {"x": NOW - 1200, "y": NOW - 1020, "z": NOW - 780}
        drains = [self.job(n, "exclusive", c, at, 10) for n, (c, at) in enumerate(ready.items(), 1)]
        stream = [self.job(100 + k, "light", "w", NOW - 600 + 60 * k, 2) for k in range(90)]
        seen, _ = simulate(self.module, [*drains, *stream], {}, (NOW, NOW + 5400))
        holds = [seen[d["id"]].get("hold", float("inf")) for d in drains]
        self.assertEqual(holds, sorted(holds), "drain order")
        before = NOW
        for d, hold in zip(drains, holds):
            due = float(d["spec"]["submitted"]) + self.drain_wait
            self.assertLessEqual(hold, max(due, before) + TICK, f"{d['id']} held {hold - NOW:+.0f} s")
            before = seen[d["id"]]["ended"]
            after = [j for j in stream if float(j["spec"]["submitted"]) >= float(d["spec"]["submitted"])]
            self.assertEqual(self.outlasting(seen, after, hold, max(due, NOW)), [], d["id"])

    def test_light_work_waits_at_most_one_drain_turn_under_a_drain_backlog(self) -> None:
        """Round 5, the light ceiling: a 60-minute light job queued before a stream of 10-minute drains (one
        every 5 minutes, more than the host runs) waits for its slot's running job until after the first
        drain is due, then for the due drains. It starts within one DRAIN_TURN of the first drain's due,
        after at least one of them."""
        slot = {"commit": "c0ffee", "slot": "s"}
        holder = self.running(self.job(1, "light", "c", NOW - 2400, 20, **slot), NOW - 600)
        long = self.job(2, "light", "c", NOW - 1800, 60, **slot)
        stream = [self.job(10 + k, "exclusive", "d", NOW - 1500 + 300 * k, 10) for k in range(24)]
        seen, _ = simulate(self.module, [holder, long, *stream], {}, (NOW, NOW + 7200))
        due = float(stream[0]["spec"]["submitted"]) + self.drain_wait
        turn = 3600.0  # DRAIN_TURN, CAMPAIGN_DRAIN_TURN's default
        hold = seen[long["id"]].get("hold", float("inf"))
        self.assertLessEqual(hold, due + turn + TICK, f"held {hold - NOW:+.0f} s, first due {due - NOW:+.0f} s")
        self.assertGreaterEqual(hold, seen[stream[0]["id"]].get("ended", float("inf")), "the due drain waited")

    def test_a_full_batchs_yield_starts_no_light_work_past_a_drain_turn(self) -> None:
        """Correctness R1: eight overdue 3-minute drains and a 600-minute soak queued after them. The full
        batch's yield after the sixth drain lets light work go first only if it ends within YIELD_SECONDS
        (2 h) of the running work's end: the soak waits, and every drain takes its hold within the first
        drain's hold plus the eight drains' runs, a turn (DRAIN_TURN) and a tick each."""
        drains = [self.job(n, "exclusive", "d", NOW - 3000 + n, 3) for n in range(1, 9)]
        soak = self.job(50, "light", "s", NOW - 60, 600)
        seen, _ = simulate(self.module, [*drains, soak], {}, (NOW, NOW + 3600 * 12))
        holds = [seen[d["id"]].get("hold", float("inf")) for d in drains]
        bound = holds[0] + 8 * 180 + 3600 + 9 * TICK  # DRAIN_TURN, CAMPAIGN_DRAIN_TURN's default
        self.assertLessEqual(max(holds), bound, f"drain holds {[round((h - NOW) / 60, 1) for h in holds]} min")
        self.assertGreaterEqual(seen[soak["id"]].get("hold", float("inf")), seen[drains[-1]["id"]]["ended"])


def store_job(path: Path) -> dict[str, Any] | None:
    try:
        spec, state = (json.loads((path / name).read_text()) for name in ("spec.json", "state.json"))
    except (OSError, ValueError):
        return None
    return {"id": path.name, "spec": spec, "state": state}


def at(record: dict[str, Any], t0: float) -> dict[str, Any] | None:
    """RECORD's state at T0, or None when it had not been submitted: its final state if it ended by then,
    else running (built, when its build had ended) or queued."""
    spec, st = record["spec"], record["state"]
    if float(spec.get("submitted") or 0) > t0:
        return None
    if st.get("ended") and float(st["ended"]) <= t0:
        return {**record, "state": dict(st)}
    claimed, started = float(st.get("claimed") or 0), float(st.get("started") or 0)
    build = st.get("build") or {}
    if claimed and claimed <= t0 and spec.get("level") in HEAVY and not (started and started <= t0):
        if spec.get("build") and not (build.get("ended") and float(build["ended"]) <= t0):
            return {**record, "state": {"state": "running", "phase": "build", "claimed": claimed, "build": build}}
        return {**record, "state": {"state": "running", "phase": "built", "claimed": claimed, "build": build}}
    if started and started <= t0:
        return {**record, "state": {"state": "running", "claimed": claimed, "started": started}}
    return {**record, "state": {"state": "queued"}}


@unittest.skipUnless(STORE and Path(STORE).is_dir(), "DRAIN_STARVE_STORE names no job store")
class Replay(unittest.TestCase):
    """A4: the store's queue from 22:23:32 on 2026-12-07, when Detent's drains were built, through the
    worker's plan for two hours, every job running as long as it ran (one that never ran, its expectation;
    one cancelled while queued leaves at its cancel), each claim taking its hold at once."""

    T0 = 1796711012.6  # e3f3d0's build ended 22:23:32.53
    END = T0 + 7200
    DETENT = ("261207-181332-0daa62", "261207-181337-e3f3d0", "261207-181342-d4e046", "261207-181347-1847a1")
    SUITE = "261207-220142-34dc63"

    def setUp(self) -> None:
        env = {k: v for k, v in os.environ.items() if not k.startswith("CAMPAIGN_")}
        for patch in (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(os, "cpu_count", lambda: CPUS),
            mock.patch.object(quiet, "splits_cores", lambda environ=None: False),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self.module = campaign_module()

    def queue(self) -> tuple[list[dict[str, Any]], dict[str, float], dict[str, dict[str, Any]]]:
        """The jobs as they stood at T0 (those ended over three days before left out), their cancels, and
        the records as they ended."""
        real: dict[str, dict[str, Any]] = {}
        for path in sorted(Path(STORE).iterdir()):
            if path.name[:6].isdigit() and (r := store_job(path)):
                ended = float(r["state"].get("ended") or 0)
                if not ended or ended > self.T0 - 3 * 86400:
                    real[r["id"]] = r
        history: dict[tuple[str, str, str], list[float]] = {}
        for r in sorted(real.values(), key=lambda r: r["id"]):
            st = r["state"]
            if st.get("state") == "done" and st.get("started") and float(st.get("ended") or 0) <= self.T0:
                history.setdefault(self.module.run_kind(r["spec"]), []).append(
                    float(st["ended"]) - float(st["started"])
                )
        jobs: list[dict[str, Any]] = []
        gone: dict[str, float] = {}
        for r in real.values():
            spec, st = r["spec"], r["state"]
            if float(spec.get("submitted") or 0) > self.END:
                continue
            now = at(r, self.T0)
            j = now if now is not None else {**r, "state": {"state": "queued"}}
            started, ended = float(st.get("started") or 0), float(st.get("ended") or 0)
            ran = ended - started if started and ended else self.module.expected_seconds(spec, history)
            build = st.get("build") or {}
            built = float(build.get("ended") or 0) - float(build.get("started") or 0) if build.get("ended") else 120.0
            jobs.append({**j, "took": ran, "build_took": built})
            if ended and not started and st.get("state") in ("cancelled", "skipped", "failed"):
                gone[r["id"]] = ended
        return jobs, gone, real

    def test_the_2026_12_07_queue_runs_in_readiness_order(self) -> None:
        """The light work queued after e3f3d0 that the replay starts while it waits ends by its due or the
        running work's end; the light work queued before it (the starved rule's) needs no stretch."""
        jobs, gone, real = self.queue()
        turn = {"until": 1796714587.0, "for": "drain turn", "opened": 1796710987.0, "since": 1796709660.868243}
        seen, turns = simulate(self.module, jobs, turn, (self.T0, self.END), tick=10.0, gone=gone)
        first = self.DETENT[1]  # e3f3d0: the drain that waited
        ready = float(real[first]["spec"]["submitted"])
        due = ready + 2 * self.module.SHORT_RUN * 60
        hold = seen[first].get("hold", float("inf"))
        light = {jid: s for jid, s in seen.items() if "hold" in s and real[jid]["spec"].get("level") == "light"}

        def running_end(t: float) -> float:  # the expected end of the light work running at T, as plan saw it
            return max(
                (s["hold"] + s["expect"] for s in light.values() if s["hold"] < t < s.get("ended", 1e12)), default=t
            )

        outlast = [
            f"{jid} {clock(s['hold'])} ends {clock(s['hold'] + s['expect'])}"
            for jid, s in light.items()
            if self.T0 <= s["hold"] < hold
            and float(real[jid]["spec"]["submitted"]) > ready
            and s["hold"] + s["expect"] > max(due, running_end(s["hold"])) + 1.0
        ]
        self.table(seen, real, due, hold, turns)
        self.assertLess(hold, self.END, "e3f3d0 never took its hold")
        # the ceiling: its due, or the end of the work running then (the replay starts at T0), plus the
        # holds of the drains held before it from then on, and a tick
        at = max(due, self.T0)

        def began(jid: str) -> float:
            st = real[jid]["state"]
            return seen[jid].get("hold", float(st.get("admitted") or st.get("started") or 1e12))

        running = [s["ended"] for jid, s in seen.items() if "ended" in s and began(jid) <= at < s["ended"]]
        ceiling = max([at, *running])
        ahead = sum(
            s["ended"] - max(s["hold"], ceiling)
            for jid, s in seen.items()
            if jid != first
            and "hold" in s
            and "ended" in s
            and real[jid]["spec"].get("level") in HEAVY
            and ceiling <= s["ended"]
            and s["hold"] < hold
        )
        self.assertLessEqual(hold, ceiling + ahead + 10.0, f"e3f3d0 held {clock(hold)}, ceiling {clock(ceiling)}")
        self.assertNotIn("light stretch", {t.get("for") for t in turns})
        self.assertEqual(outlast, [], f"light work queued after e3f3d0 outlasting its due {clock(due)}")

    def table(
        self,
        seen: dict[str, dict[str, float]],
        real: dict[str, dict[str, Any]],
        due: float,
        hold: float,
        turns: list[dict[str, Any]],
    ) -> None:
        print(
            f"\ne3f3d0 due {clock(due)}, held {clock(hold)}; turn records: {sorted({str(t.get('for')) for t in turns})}"
        )
        # the starved rule's candidates: priority-1 light work queued over DRAIN_TURN at T0
        starved = sorted(
            jid
            for jid, r in real.items()
            if r["spec"].get("level") == "light"
            and int(r["spec"].get("priority", 0)) >= 1
            and float(r["spec"].get("submitted") or 0) < self.T0 - 3600
            and float(r["state"].get("ended") or 1e12) > self.T0
        )
        print("| job | level | prio | submitted | real hold | replay hold | replay end | expected end |")
        print("|---|---|---|---|---|---|---|---|")
        for jid in (*self.DETENT, self.SUITE, *starved):
            s, st = seen.get(jid, {}), real[jid]["state"]
            real_hold = st.get("admitted") if real[jid]["spec"].get("level") in HEAVY else st.get("started")
            expected = clock(s["hold"] + s["expect"]) if "hold" in s else "-"
            row = (
                jid,
                real[jid]["spec"]["level"],
                real[jid]["spec"].get("priority", 0),
                clock(real[jid]["spec"].get("submitted")),
                clock(real_hold),
                clock(s.get("hold")),
                clock(s.get("ended")),
                expected,
            )
            print("| " + " | ".join(str(c) for c in row) + " |")


def clock(t: Any) -> str:
    return time.strftime("%H:%M:%S", time.localtime(float(t))) if t else "-"


if __name__ == "__main__":
    unittest.main()
