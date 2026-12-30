"""A due drain backfills: while it waits on running light work, the queued work whose length runs have
measured and that is expected to end by E (the running work's expected end) starts beside it, shortest
first; work no run has measured, and anything once E passes, waits for the drain."""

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


class DrainBackfill(unittest.TestCase):
    """The worker's tick (plan) over job records on a 16-CPU host (8 light slots) where cores can't split,
    beside a drain due since long before NOW and light work running that it waits on."""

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

    def running(self, cmd: str, started: float) -> Any:
        return self.job("light", cmd, started - 60, state="running", claimed=started, started=started)

    def drain(self) -> Any:
        return self.job("exclusive", "bench", NOW - 7200, camp="d")

    def started(self, jobs: list[Any], now: float = NOW) -> dict[str, Any]:
        return {j["id"]: j["state"] for j in self.module.plan(jobs, now, {})[0]}

    def test_a_due_drain_starts_the_work_that_ends_by_E(self) -> None:
        """A1: the drain waits on a suite expected to end at NOW + 1000 (E); of the queued work, the jobs
        expected to end by E start beside it, and the one expected to end after E waits."""
        suite = self.running("suite", NOW - 600)
        drain = self.drain()
        fits = [self.job("light", f"fits {s}", NOW - 300) for s in (100, 900)]
        late = self.job("light", "late", NOW - 300)
        history = [
            self.ran("suite", 1600),
            self.ran("fits 100", 100),
            self.ran("fits 900", 900),
            self.ran("late", 1500),
        ]
        got = self.started([*history, suite, drain, *fits, late])
        self.assertEqual(got.get(drain["id"], {}).get("phase"), "built", got)  # claimed: it waits for the suite
        self.assertEqual({j["id"] for j in fits} | {drain["id"]}, set(got))

    def test_backfill_goes_shortest_first(self) -> None:
        """A1: with two light slots free, the two shortest of three jobs that end by E start, whatever their
        submit order; their --minutes, which the queue's own order reads, are the same."""
        lights = [self.running("suite", NOW - 600), *(self.running(f"other {k}", NOW - 60) for k in range(5))]
        history = [self.ran("suite", 1600), *(self.ran(f"other {k}", 1200) for k in range(5))]
        queued = [self.job("light", f"q {s}", NOW - 300 + k) for k, s in enumerate((300, 200, 100))]
        history += [self.ran(f"q {s}", s) for s in (300, 200, 100)]
        got = self.started([*history, *lights, self.drain(), *queued])
        self.assertEqual({queued[1]["id"], queued[2]["id"]}, set(got) & {j["id"] for j in queued}, got)

    def test_work_no_run_has_measured_never_backfills(self) -> None:
        """A2: a queued job whose --minutes (5) would end by E, but whose command never ran, waits for the
        drain; the same job once a run measured it starts."""
        suite = self.running("suite", NOW - 600)
        new = self.job("light", "new", NOW - 300, minutes=5)
        jobs = [self.ran("suite", 1600), suite, self.drain(), new]
        self.assertNotIn(new["id"], self.started(jobs))
        self.assertIn(new["id"], self.started([*jobs, self.ran("new", 240)]))

    def test_no_backfill_starts_once_E_passes(self) -> None:
        """A2: the suite overruns its expectation (E was NOW - 400): a 15-second job waits for the drain, and
        the drain waits for the suite."""
        suite = self.running("suite", NOW - 2000)
        drain = self.drain()
        quick = self.job("light", "quick", NOW - 300)
        got = self.started([self.ran("suite", 1600), self.ran("quick", 15), suite, drain, quick])
        self.assertEqual({drain["id"]: "built"}, {k: v.get("phase") for k, v in got.items()})

    def test_the_drain_takes_its_hold_at_the_next_tick(self) -> None:
        """A2, tick by tick (30 s), each job running its measured length except where it overruns: the
        backfill started beside the drain ends by E, nothing starts after E, and the drain is admitted at
        the first tick with no light job running, which is E's own tick, or a backfill's overrun later."""
        for overrun in (0.0, 200.0):
            with self.subTest(overrun=overrun):
                self.n = 0
                suite = self.running("suite", NOW - 600)  # E = NOW + 1000
                drain = self.drain()
                lengths = {"suite": 1600.0, "a": 100.0, "b": 900.0, "c": 1500.0, "quick": 15.0}
                history = [self.ran(cmd, s) for cmd, s in lengths.items()]
                queued = [self.job("light", cmd, NOW - 300) for cmd in ("a", "b", "c")]
                jobs = {j["id"]: j for j in (*history, suite, drain, *queued)}
                runs = {**lengths, "b": lengths["b"] + overrun}  # what each command takes this time
                starts: dict[str, float] = {}
                admitted = 0.0
                t = NOW
                while not admitted:
                    if t >= NOW + 1050:  # a job queued once E passed, short as it is, waits for the drain
                        jobs.setdefault("quick", {**self.job("light", "quick", t), "id": "quick"})
                    for j in jobs.values():
                        st = j["state"]
                        if j is not drain and st["state"] == "running" and st["started"] + runs[j["spec"]["cmd"]] <= t:
                            j["state"] = {**st, "state": "done", "ended": st["started"] + runs[j["spec"]["cmd"]]}
                    for j in self.module.plan(list(jobs.values()), t, {})[0]:
                        if j["id"] == drain["id"] and j["state"]["state"] == "running":
                            admitted = t
                            live = [
                                x["id"] for x in jobs.values() if x["state"]["state"] == "running" and x is not drain
                            ]
                            self.assertEqual([], live)  # quiet keeps the drain out until the light work ends
                        elif j["id"] == drain["id"]:
                            jobs[drain["id"]] = drain = {**j, "state": {**j["state"], "state": "running", "claimed": t}}
                        else:
                            starts[j["id"]] = t
                            jobs[j["id"]] = {**j, "state": {**j["state"], "state": "running", "started": t}}
                    t += 30.0
                    self.assertLess(t, NOW + 3 * 3600)
                cmds = {jobs[k]["spec"]["cmd"]: v for k, v in starts.items()}
                self.assertEqual({"a": NOW, "b": NOW}, cmds)  # c and quick wait for the drain
                self.assertTrue(all(v + lengths[c] <= NOW + 1000 for c, v in cmds.items()))  # each expected by E
                # the first tick past the suite's end (NOW + 1000), or past b's overrun end (NOW + 1100)
                self.assertEqual(NOW + (1110.0 if overrun else 1020.0), admitted)


if __name__ == "__main__":
    unittest.main()
