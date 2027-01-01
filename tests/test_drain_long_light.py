"""A due drain waits at most until the light work it waits on reaches its deadline (T, where that work is
killed): before that work's expected end, backfill whose own deadline is past T plus DRAIN_SLACK (600 s) is
held, since an overrun of its own could lengthen the drain more than the slack allows; backfill whose
deadline is by then starts, as it did. T is never a backfill's deadline, so the bound can't chain. The bound
holds where a strict drain gets no cores of its own (macOS, where every drain, strict or exclusive, is in it);
where cores split it does not, so an exclusive drain there can still be lengthened."""

from __future__ import annotations

import os
import unittest
from typing import Any
from unittest import mock

import harness  # noqa: F401  # first: it puts the tools' directory on sys.path
import quiet
from harness import campaign_module

DAY = 86_400.0
# 2027-01-01 from the host's job records: Detent's strict drains 021951-1e0c2d and 021952-b623c4, due
# 02:39:51 and built by 02:41:01, wait on campaign-v3's r7 suites (150 minutes from 02:10, T = 04:40; their
# runs take 5412 s, E = 03:40). xapiand's 025727-1e6943 (120 minutes, --cpus 4, its command's last three
# runs 343, 494 and 267 s) is queued at 02:57:27; the tick at 02:57:29 admitted it, deadline 04:57.
AT = 1_798_793_849.0
SUITE = "python3 tests/run.py -j 4"
GATE = "harness/cluster/gate.sh linux"


def record(jid: str, camp: str, level: str, minutes: int, *, submitted: float, cmd: str, **state: Any) -> Any:
    spec: dict[str, Any] = {"level": level, "minutes": minutes, "priority": 0, "submitted": submitted}
    spec.update(after=[], cmd=cmd, cwd="", repo=camp, campaign=camp)
    return {"id": jid, "spec": spec, "state": {"state": "queued", **state}}


def ran(jid: str, camp: str, cmd: str, seconds: float) -> Any:
    """A done run of CMD that took SECONDS: the history its expectation reads."""
    return record(
        jid, camp, "light", 30, submitted=AT - DAY, cmd=cmd, state="done", started=AT - DAY, ended=AT - DAY + seconds
    )


def drain(jid: str, submitted: float) -> Any:
    j = record(jid, "detent", "strict", 10, submitted=submitted, cmd="soak", state="running", phase="built")
    j["spec"].update(priority=0, build="cmake --build", slot=f"detent-{jid}", commit="b7fedaa")
    j["state"].update(claimed=1_798_792_800.6, build={"started": 1_798_792_800.9, "ended": 1_798_792_861.7, "exit": 0})
    return j


def suite(jid: str, started: float) -> Any:
    return record(
        jid,
        "campaign-v3",
        "light",
        150,
        submitted=started - 3,
        cmd=SUITE,
        state="running",
        claimed=started,
        started=started,
    )


def gate() -> Any:
    j = record("270101-025727-1e6943", "xapiand", "light", 120, submitted=1_798_793_847.8, cmd=GATE)
    j["spec"].update(cpus=4, priority=1)
    return j


HISTORY = [
    *(ran(f"261231-00000{k}-suite", "campaign-v3", SUITE, 5412.0) for k in range(3)),
    *(ran(f"261231-00001{k}-gate", "xapiand", GATE, s) for k, s in enumerate((647.6, 343.8, 494.7, 267.9))),
]
DRAINS = [drain("270101-021951-1e0c2d", 1_798_791_591.8), drain("270101-021952-b623c4", 1_798_791_592.2)]
SUITES = [suite("270101-021000-e2a7eb", 1_798_791_003.5), suite("270101-021004-2708f9", 1_798_791_006.5)]
T = 1_798_791_006.5 + 150 * 60  # 04:40:06, the latest suite's deadline
SLACK = 600.0  # DRAIN_SLACK


class DrainLongLight(unittest.TestCase):
    """The worker's tick (plan) on a 16-CPU host (8 light slots) where strict jobs can't split cores."""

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

    def tick(self, queued: list[Any], now: float = AT, history: tuple[Any, ...] = ()) -> tuple[set[str], Any]:
        """What the tick at NOW starts beside the replayed records and QUEUED, by id, and its record."""
        why: dict[str, Any] = {}
        jobs = [*HISTORY, *history, *SUITES, *DRAINS, *queued]
        start = self.module.plan(jobs, now, {}, None, lambda: [], why=why)[0]
        return {j["id"] for j in start}, why

    def test_the_0257_replay_holds_the_gate_and_backfills_what_ends_by_T(self) -> None:
        """A1: at 02:57:29 the gate (expected 494 s, so by E; deadline 04:57, past T plus the slack, 04:50) is
        held; a job measured 300 s and declared 30 minutes (deadline 03:27, by T) starts beside the drains."""
        short = record("270101-025728-aaaaaa", "campaign-v3", "light", 30, submitted=AT - 1, cmd="short")
        got, _ = self.tick([gate(), short], history=(ran("261231-000020-short", "campaign-v3", "short", 300.0),))
        self.assertNotIn("270101-025727-1e6943", got)
        self.assertIn(short["id"], got)
        self.assertFalse({d["id"] for d in DRAINS} & got)  # they wait on the suites

    def test_a_deadline_by_the_slack_past_T_starts_and_later_waits(self) -> None:
        """A1: the gate started when its 120 minutes end at T plus the slack starts; a minute later, it waits."""
        start = T + SLACK - 120 * 60
        self.assertIn("270101-025727-1e6943", self.tick([gate()], start)[0])
        self.assertNotIn("270101-025727-1e6943", self.tick([gate()], start + 60)[0])

    def test_a_backfills_deadline_does_not_raise_T(self) -> None:
        """A1 (review F1): a backfill declared 112 minutes starts at 02:56:29 (deadline T + 502 s, by the
        slack); at 02:57:29 it runs, and the gate (deadline T + 1042 s) is still held: T is the suites'."""
        bf = record("270101-025600-bbbbbb", "campaign-v3", "light", 112, submitted=AT - 120, cmd="bf")
        history = (ran("261231-000030-bf", "campaign-v3", "bf", 300.0),)
        self.assertIn(bf["id"], self.tick([bf], AT - 60, history)[0])
        bf["state"].update(state="running", claimed=AT - 60, started=AT - 60)
        self.assertNotIn("270101-025727-1e6943", self.tick([gate()], AT, (*history, bf))[0])

    def test_a_core_splitting_host_admits_the_gate(self) -> None:
        """A1: the same 02:57 shape where strict holds get cores of their own: the bound is off, so the gate,
        expected to end by E, starts as backfill beside the exclusive drains, which it can still lengthen."""
        drains = [{**d, "spec": {**d["spec"], "level": "exclusive"}} for d in DRAINS]
        with mock.patch.object(quiet, "splits_cores", lambda environ=None: True):
            jobs = [*HISTORY, *SUITES, *drains, gate()]
            got = {j["id"] for j in self.module.plan(jobs, AT, {}, None, lambda: [])[0]}
        self.assertIn("270101-025727-1e6943", got)
        self.assertFalse({d["id"] for d in drains} & got)

    def test_the_held_gate_names_the_drain_it_waits_for(self) -> None:
        """A2: the tick's idle cause names the first due drain, the suite it waits on and its expected end."""
        _, why = self.tick([gate()])
        cause = self.module.idle_cause(why)
        self.assertEqual("270101-021951-1e0c2d", cause.get("drain"), cause)
        self.assertEqual("light", cause["cause"])
        self.assertIn(cause["on"], {s["id"] for s in SUITES})
        self.assertEqual(1, cause["waiting"])


if __name__ == "__main__":
    unittest.main()
