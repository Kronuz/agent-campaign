"""A deferred drain (priority below 0) falls due a DRAIN_WAIT after work of higher priority last waited,
and at the latest DEFER_MAX after it became ready, whatever work waits; then it is claimed and served as any
due drain of its priority."""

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
    """The worker's tick (plan) on a 16-CPU host (8 light slots) where cores can't split."""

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

    def deferred(self, ready: float) -> Any:
        """A deferred exclusive drain (priority -1) submitted, so ready, at READY."""
        drain = self.job("exclusive", "soak", ready, camp="d")
        drain["spec"]["priority"] = -1
        return drain

    def plan_states(self, jobs: list[Any]) -> dict[str, Any]:
        return {j["id"]: j["state"] for j in self.module.plan(jobs, NOW, {})[0]}

    def test_a_deferred_drain_falls_due_by_defer_max_whatever_waits(self) -> None:
        """A2: work of priority 1 waited until NOW - 60 (R, claimed then, measured 300 s: E = NOW + 240), and
        more waits (H, measured 1200 s; h, 100 s). Ready DEFER_MAX - 60 s ago, the deferred drain stays aside
        and both start; ready DEFER_MAX + 60 s ago, it is due: it is claimed, waits for R, and of the work of
        higher priority only h, which ends by E, starts beside it as backfill."""
        defer_max = self.module.worker.DEFER_MAX
        for ago, due in ((defer_max - 60, False), (defer_max + 60, True)):
            with self.subTest(ready=f"{ago:.0f} s ago"):
                self.n = 0
                history = [self.ran("R", 300), self.ran("H", 1200), self.ran("h", 100)]
                r = self.running("R", NOW - 60)
                big, small = (self.job("light", cmd, NOW - 30) for cmd in ("H", "h"))
                drain = self.deferred(NOW - ago)
                got = self.plan_states([*history, r, drain, big, small])
                self.assertEqual(due, drain["id"] in got, got)
                if due:
                    self.assertEqual(got[drain["id"]].get("phase"), "built")
                self.assertEqual(not due, big["id"] in got, got)
                self.assertIn(small["id"], got)

    def test_a_deferred_drain_is_due_and_claimable_from_the_same_second(self) -> None:
        """A2's boundary, as test_a_deferred_drain_falls_due_by_defer_max_whatever_waits: ready exactly DEFER_MAX
        ago, or a second less, the drain is neither due nor claimed and H starts; a second more, it is both."""
        defer_max = self.module.worker.DEFER_MAX
        for delta in (-1, 0, 1):
            with self.subTest(ready=f"DEFER_MAX{delta:+d} s ago"):
                self.n = 0
                history = [self.ran("R", 300), self.ran("H", 1200), self.ran("h", 100)]
                r = self.running("R", NOW - 60)
                big, small = (self.job("light", cmd, NOW - 30) for cmd in ("H", "h"))
                drain = self.deferred(NOW - defer_max - delta)
                got = self.plan_states([*history, r, drain, big, small])
                self.assertEqual(delta > 0, drain["id"] in got, got)
                self.assertEqual(delta <= 0, big["id"] in got, got)

    def test_a_deferred_drain_past_defer_max_is_admitted_as_any_due_drain(self) -> None:
        """A2: nothing runs and work of priority 1 waits (H, measured 1200 s): the deferred drain, ready
        DEFER_MAX + 60 s ago, starts at once, and H waits for it to end."""
        drain = self.deferred(NOW - self.module.worker.DEFER_MAX - 60)
        big = self.job("light", "H", NOW - 30)
        got = self.plan_states([self.ran("H", 1200), drain, big])
        self.assertIn(drain["id"], got)
        self.assertNotEqual(got[drain["id"]].get("phase"), "built")  # started, not claimed to wait
        self.assertNotIn(big["id"], got)

    def test_a_deferred_drain_still_falls_due_in_its_stretch(self) -> None:
        """A2: the stretch rule holds below the cap. Work of priority 1 last waited at NOW - 1300 (R,
        claimed then, still running) and none waits now: the deferred drain, ready an hour ago, is due at
        NOW - 100 and is claimed."""
        r = self.running("R", NOW - 1300)
        drain = self.deferred(NOW - 3600)
        got = self.plan_states([self.ran("R", 3000), r, drain])
        self.assertEqual(got.get(drain["id"], {}).get("phase"), "built", got)


if __name__ == "__main__":
    unittest.main()
