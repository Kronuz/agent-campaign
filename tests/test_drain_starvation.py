"""A due drain's backfill is bounded by the work it waits on (the light work running since before it fell
due, and the due drains' builds), never by work that started as backfill: once that work ends, nothing new
starts beside the drain, and it is admitted when the backfill already running ends."""

from __future__ import annotations

import os
import unittest
from typing import Any
from unittest import mock

import harness  # noqa: F401  # first: it puts the tools' directory on sys.path
import quiet
from harness import campaign_module

NOW = 1_800_000_000.0
DAY = 86_400.0


class DrainStarvation(unittest.TestCase):
    """The worker's tick (plan) on a 16-CPU host (8 light slots) where cores can't split, beside an
    exclusive drain due at NOW - 300."""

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
        self.n = 0

    def job(self, level: str, cmd: str, submitted: float, minutes: int = 30, camp: str = "c", **state: Any) -> Any:
        self.n += 1
        after: list[str] = []
        spec = {"level": level, "minutes": minutes, "priority": 1, "submitted": submitted, "after": after, "cmd": cmd}
        spec.update(cwd="", campaign=camp, repo="")
        return {"id": f"{self.n:06d}", "spec": spec, "state": {"state": "queued", **state}}

    def ran(self, cmd: str, seconds: float) -> Any:
        """A done run of CMD that took SECONDS: the history its expectation reads."""
        return self.job("light", cmd, NOW - DAY, state="done", started=NOW - DAY, ended=NOW - DAY + seconds)

    def running(self, cmd: str, started: float, minutes: int = 120, level: str = "light") -> Any:
        return self.job(level, cmd, started - 60, minutes, state="running", claimed=started, started=started)

    def drain(self, submitted: float = NOW - 1500, **state: Any) -> Any:
        """An exclusive drain due at its submit plus DRAIN_WAIT (1200 s): by default at NOW - 300."""
        return self.job("exclusive", "bench", submitted, camp="d", **state)

    def starts(self, jobs: list[Any], now: float = NOW) -> set[str]:
        return {j["id"] for j in self.module.plan(jobs, now, {})[0]}

    def test_backfill_ends_by_the_waited_on_work_never_by_backfill(self) -> None:
        """A2: the suite the drain waits on is expected to end at NOW + 1000 (E); fill, started as backfill
        at NOW - 200, at NOW + 800. While the suite runs, a 900-second job starts and an 1100-second one
        waits. Once the suite has ended, a 300-second job, which would end by fill's end, waits too."""
        fill = self.running("fill", NOW - 200)
        short, long = (self.job("light", cmd, NOW - 250) for cmd in ("short", "long"))
        history = [self.ran(cmd, s) for cmd, s in (("suite", 1600), ("fill", 1000), ("short", 900), ("long", 1100))]
        suite = self.running("suite", NOW - 600)
        got = self.starts([*history, suite, fill, self.drain(), short, long])
        self.assertIn(short["id"], got)
        self.assertNotIn(long["id"], got)
        done = {**suite, "state": {**suite["state"], "state": "done", "ended": NOW - 10}}
        quick = self.job("light", "quick", NOW - 250)
        got = self.starts([*history, self.ran("quick", 300), done, fill, self.drain(), quick])
        self.assertNotIn(quick["id"], got)

    def test_three_backfills_never_chain_past_the_waited_on_work(self) -> None:
        """A2, tick by tick (30 s), the chained shape of 2026-12-30: the drain waits on W, no run measured
        (E is its 60 minutes, NOW + 3000), which fails at NOW + 300. b1 (measured 2000 s) starts beside it
        and ends at NOW + 400; b2 (measured 1500 s) arrives at NOW + 330 and b3 (1000 s) at NOW + 450, each
        running longer than the last (500 s, 600 s) and each expected to end by the backfill before it. Only
        b1 starts; the drain is admitted at the first tick with nothing running, NOW + 420."""
        measured = {"b1": 2000.0, "b2": 1500.0, "b3": 1000.0}
        runs = {"W": 900.0, "b1": 400.0, "b2": 500.0, "b3": 600.0}
        arrive = {"b1": NOW - 300, "b2": NOW + 330, "b3": NOW + 450}
        w = self.running("W", NOW - 600, minutes=60)
        drain = self.drain()
        jobs = {j["id"]: j for j in (*(self.ran(c, s) for c, s in measured.items()), w, drain)}
        starts: dict[str, float] = {}
        admitted = 0.0
        t = NOW
        while not admitted:
            for cmd, when in arrive.items():
                if when <= t:
                    jobs.setdefault(cmd, {**self.job("light", cmd, when, minutes=60), "id": cmd})
            for j in jobs.values():
                st = j["state"]
                if j is not drain and st["state"] == "running" and st["started"] + runs[j["spec"]["cmd"]] <= t:
                    j["state"] = {**st, "state": "done", "ended": st["started"] + runs[j["spec"]["cmd"]]}
            for j in self.module.plan(list(jobs.values()), t, {})[0]:
                if j["id"] == drain["id"] and j["state"]["state"] == "running":
                    admitted = t
                elif j["id"] == drain["id"]:
                    jobs[drain["id"]] = drain = {**j, "state": {**j["state"], "state": "running", "claimed": t}}
                else:
                    starts[j["id"]] = t
                    jobs[j["id"]] = {**j, "state": {**j["state"], "state": "running", "started": t}}
            t += 30.0
            self.assertLess(t, NOW + 3 * 3600)
        self.assertEqual({"b1": NOW}, starts)
        self.assertEqual(NOW + 420, admitted)

    def test_a_strict_job_started_as_backfill_bounds_nothing(self) -> None:
        """A2, the strict site: where cores split, a strict job shares the machine with light work and an
        exclusive drain waits for it. Started at NOW - 100 (after the drain fell due) and expected to end at
        NOW + 1600, it bounds no backfill: beside the suite (E = NOW + 1000) a 1200-second job waits. One
        started at NOW - 400, before the drain fell due, is work it waits on: the job starts."""
        for started, starts in ((NOW - 100, False), (NOW - 400, True)):
            with self.subTest(started=started), mock.patch.object(quiet, "splits_cores", lambda environ=None: True):
                self.n = 0
                history = [self.ran("suite", 1600), self.ran("strict", 1700), self.ran("mid", 1200)]
                strict = self.running("strict", started, level="strict")
                strict["state"].update(phase="run", admitted=started)
                mid = self.job("light", "mid", NOW - 250)
                got = self.starts([*history, self.running("suite", NOW - 600), strict, self.drain(), mid])
                self.assertEqual(starts, mid["id"] in got, got)

    def test_backfill_ends_by_a_due_drains_own_build(self) -> None:
        """A2, the build site: nothing ran before the drain fell due; it builds since NOW - 10 (its
        repository's builds took 100 s). A job expected to end by the build's end (60 s) starts beside it;
        one that would run past it (120 s) waits."""
        drain = self.drain(state="running", phase="build", claimed=NOW - 10, build={"started": NOW - 10})
        drain["spec"]["build"] = "make"
        built = self.drain(NOW - DAY, state="done", phase="run", started=NOW - DAY + 100, ended=NOW - DAY + 110)
        built["spec"]["build"] = "make"
        built["state"]["build"] = {"started": NOW - DAY, "ended": NOW - DAY + 100, "exit": 0}
        fits, late = (self.job("light", cmd, NOW - 250) for cmd in ("fits", "late"))
        got = self.starts([self.ran("fits", 60), self.ran("late", 120), built, drain, fits, late])
        self.assertIn(fits["id"], got)
        self.assertNotIn(late["id"], got)

    def test_a_later_drains_build_fits_beside_the_backfill_a_built_drain_waits_for(self) -> None:
        """A2, the build-beside-a-built-drain site: d1 is built and waits for fill (backfill, expected to end
        at NOW + 500). d2's build (its repository's took 100 s) ends before fill and starts; with builds of
        600 s it would hold d1 back, and waits."""
        for took, starts in ((100.0, True), (600.0, False)):
            with self.subTest(build=took):
                self.n = 0
                fill = self.running("fill", NOW - 100)
                d1 = self.drain(state="running", phase="built", claimed=NOW - 300)
                d2 = self.drain(NOW - 1400)
                d2["spec"]["build"] = "make"
                past = self.drain(
                    NOW - DAY, state="done", phase="run", started=NOW - DAY + took, ended=NOW - DAY + took
                )
                past["spec"]["build"] = "make"
                past["state"]["build"] = {"started": NOW - DAY, "ended": NOW - DAY + took, "exit": 0}
                got = self.starts([self.ran("fill", 600), past, fill, d1, d2])
                self.assertEqual(starts, d2["id"] in got, got)

    def test_work_started_while_its_slot_held_the_drain_is_waited_on(self) -> None:
        """A2, the slot site (review F1): S holds the drain's build slot to NOW - 10, past its due (NOW -
        300), so the drain is not planned and L (measured 9000 s) starts at NOW - 200 unbounded. The drain
        falls due when its slot is free: L is work it waits on, and a 300-second job starts beside it while
        the drain is claimed; one measured past L's end (9000 s) waits."""
        history = [self.ran("L", 9000), self.ran("short", 300), self.ran("long", 9000)]
        s = self.job("light", "S", NOW - 2100, 60, state="done", claimed=NOW - 2000, started=NOW - 2000)
        s["state"]["ended"] = NOW - 10
        drain = self.drain()
        for j in (s, drain):
            j["spec"].update(commit="c0ffee", slot="s1")
        light = self.running("L", NOW - 200, minutes=150)
        short, long = (self.job("light", cmd, NOW - 30, minutes=150) for cmd in ("short", "long"))
        start = {j["id"]: j for j in self.module.plan([*history, s, light, drain, short, long], NOW, {})[0]}
        self.assertEqual(start.get(drain["id"], {}).get("state", {}).get("phase"), "built", start)
        self.assertIn(short["id"], start)
        self.assertNotIn(long["id"], start)

    def test_a_deferred_drain_waits_on_the_work_started_before_it_fell_due(self) -> None:
        """A2, the deferral site: a deferred drain (priority -1) falls due DRAIN_WAIT after work of higher
        priority last waited (H, cancelled at NOW - 1500: due at NOW - 300). L (priority -1, measured 3000
        s) started at NOW - 1400 is work it waits on: a deferred 300-second job starts beside it, and one
        measured at 2000 s, past L's end, waits."""
        drain = self.drain(NOW - DAY)
        drain["spec"]["priority"] = -1
        h = self.job("light", "H", NOW - 5000, state="cancelled", ended=NOW - 1500)
        light = self.running("L", NOW - 1400)
        short, long = (self.job("light", cmd, NOW - 30) for cmd in ("short", "long"))
        for j in (light, short, long):
            j["spec"]["priority"] = -1
        history = [self.ran("L", 3000), self.ran("short", 300), self.ran("long", 2000)]
        got = self.starts([*history, h, light, drain, short, long])
        self.assertIn(drain["id"], got)
        self.assertIn(short["id"], got)
        self.assertNotIn(long["id"], got)


if __name__ == "__main__":
    unittest.main()
