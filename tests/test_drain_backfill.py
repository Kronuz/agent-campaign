"""A due drain backfills: while it waits on running light work, the queued work expected to end by E (the
running work's expected end) starts beside it, shortest first; once the work it waits on overruns E,
backfill is work expected to take no longer than the overrun has lasted, DRAIN_SLACK at most. A job is as
long as its command's runs measured, or with no run as its --minutes, where it is killed."""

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


# 2026-12-30 02:24 from the host's job records (261230-014826-21b4ed's window): the jobs running and the
# queued jobs ready to run then, with the last three done runs of each one's command, as (record id,
# campaign d(etent), x(apiand) or c(ampaign-v3), level, priority, minutes, submitted, command, build
# command, slot, state, claimed, started, ended, phase, (build started, build ended)), times in seconds
# from 02:00:00 (LIVE_T0), commands as labels. Left out: 112 queued jobs whose --after jobs had not run
# (they wait, and plan's choice is the same without them), and fields plan does not read.
LIVE_T0 = 1_798_617_600.0
LIVE_TURN = {"until": LIVE_T0 + 4135.25, "for": "drain turn", "opened": LIVE_T0 + 535.25, "since": LIVE_T0 + 535.25}
# fmt: off
LIVE = (
    ('261226-174227-46963a', 'x', 'light', 2, 60, -289052.0, 'k0', None, 'xapiand-query-fixed-cost', 'done', -288492.5, -288492.4, -287551.9, None, None),
    ('261227-033449-9078d7', 'x', 'light', 2, 60, -253510.5, 'k0', None, 'xapiand-master-rows-red', 'done', -253147.5, -253147.4, -252139.9, None, None),
    ('261227-050406-0346a5', 'x', 'light', 2, 120, -248153.8, 'k1', None, 'xapiand-cert-ca-replace', 'done', -248063.8, -248063.6, -246702.2, None, None),
    ('261227-070704-36eef5', 'x', 'light', 2, 120, -240775.9, 'k1', None, 'xapiand-cert-ca-replace', 'done', -239512.7, -239512.5, -238142.0, None, None),
    ('261227-114044-7fa7df', 'x', 'light', 2, 120, -224355.2, 'k1', None, 'xapiand-cert-ca-replace', 'done', -222951.1, -222950.9, -221687.2, None, None),
    ('261229-212157-fe0030', 'x', 'light', 2, 30, -16682.7, 'k0', None, 'xapiand-footprint-regression', 'done', -14629.8, -14629.4, -13211.7, None, None),
    ('261229-213659-ac254b', 'd', 'strict', 0, 10, -15780.6, 'k2', 'k3', 'detent-rc2-first-read-repeat', 'done', -12425.1, -12424.7, -12328.2, 'run', (-15752.9, -15456.6)),
    ('261229-235500-f772ef', 'x', 'light', 1, 30, -7499.9, 'k4', 'k5', 'xapiand-routing-504-window', 'queued', None, None, None, None, None),
    ('261229-235502-31113a', 'x', 'light', 1, 30, -7497.4, 'k4', 'k5', 'xapiand-routing-504-window', 'queued', None, None, None, None, None),
    ('261229-235510-6a4fca', 'x', 'light', 2, 30, -7489.8, 'k0', None, 'xapiand-routing-504-window', 'queued', None, None, None, None, None),
    ('261230-003926-11b6ac', 'x', 'light', 1, 30, -4833.3, 'k6', None, '', 'queued', None, None, None, None, None),
    ('261230-004319-9546ae', 'd', 'strict', -1, 10, -4600.4, 'k7', None, 'detent-reader-switch-thread-identity', 'queued', None, None, None, None, None),
    ('261230-004422-5d40eb', 'x', 'light', -1, 30, -4537.9, 'k8', None, '', 'queued', None, None, None, None, None),
    ('261230-004423-b069ef', 'x', 'light', -1, 30, -4536.1, 'k9', None, '', 'queued', None, None, None, None, None),
    ('261230-004504-60cad8', 'x', 'light', 1, 30, -4496.0, 'k10', None, '', 'queued', None, None, None, None, None),
    ('261230-004929-38064d', 'c', 'light', 1, 30, -4231.0, 'k11', None, 'campaign-v3-live-work', 'done', -3993.0, -3992.8, -3977.3, None, None),
    ('261230-004931-979763', 'c', 'light', 1, 30, -4228.5, 'k11', None, 'campaign-v3-live-work', 'done', -3975.6, -3975.4, -3960.2, None, None),
    ('261230-005624-c651c4', 'x', 'light', -1, 30, -3815.7, 'k12', None, '', 'queued', None, None, None, None, None),
    ('261230-005625-754f14', 'x', 'light', -1, 30, -3814.8, 'k13', None, '', 'queued', None, None, None, None, None),
    ('261230-010311-07a688', 'x', 'light', 1, 30, -3408.1, 'k14', 'k15', 'xapiand-root-close-answers-pending', 'queued', None, None, None, None, None),
    ('261230-010625-b4daf7', 'x', 'light', -1, 720, -3214.3, 'k16', None, 'xapiand-root-close-answers-pending', 'queued', None, None, None, None, None),
    ('261230-010627-71257d', 'x', 'light', 2, 120, -3212.0, 'k1', None, 'xapiand-root-close-answers-pending', 'running', -1196.2, -1196.0, None, None, None),
    ('261230-011145-0e5d77', 'x', 'light', 1, 20, -2894.3, 'k17', 'k18', 'xapiand-msgpack-map-pool-footprint', 'done', -2059.8, -2059.6, -2047.3, None, (-2058.6, -2048.4)),
    ('261230-011150-2d5dbd', 'x', 'light', 1, 20, -2889.1, 'k17', 'k18', 'xapiand-msgpack-map-pool-footprint', 'done', -1894.4, -1894.3, -1881.3, None, (-1893.1, -1882.7)),
    ('261230-011834-76319b', 'c', 'light', 1, 45, -2485.3, 'k19', None, 'campaign-v3-job-code-identity', 'queued', None, None, None, None, None),
    ('261230-012512-5b63c0', 'd', 'light', 1, 30, -2087.1, 'k20', None, 'detent-hunt-faultlab-barrier-mark', 'queued', None, None, None, None, None),
    ('261230-012514-3e1cc1', 'd', 'light', 1, 30, -2085.3, 'k21', None, 'detent-hunt-faultlab-barrier-mark', 'queued', None, None, None, None, None),
    ('261230-012516-0eb54e', 'd', 'light', 1, 30, -2083.4, 'k22', None, 'detent-hunt-faultlab-barrier-mark', 'queued', None, None, None, None, None),
    ('261230-012518-9c1d25', 'd', 'light', 1, 30, -2081.6, 'k23', None, 'detent-hunt-faultlab-barrier-mark', 'queued', None, None, None, None, None),
    ('261230-012520-ed5014', 'd', 'light', 1, 30, -2079.7, 'k24', None, 'detent-hunt-faultlab-barrier-mark', 'queued', None, None, None, None, None),
    ('261230-012522-580941', 'd', 'light', 1, 30, -2077.7, 'k25', None, 'detent-hunt-faultlab-barrier-mark', 'queued', None, None, None, None, None),
    ('261230-012524-80342e', 'd', 'light', 1, 30, -2075.9, 'k26', None, 'detent-hunt-faultlab-barrier-mark', 'queued', None, None, None, None, None),
    ('261230-012815-22f44f', 'd', 'light', 1, 25, -1904.4, 'k27', 'k28', 'detent-namespace-s9-image-writer', 'queued', None, None, None, None, None),
    ('261230-012817-09f43d', 'd', 'light', 1, 25, -1902.2, 'k27', 'k28', 'detent-namespace-s9-image-writer', 'queued', None, None, None, None, None),
    ('261230-013416-75e22f', 'x', 'light', 1, 20, -1543.9, 'k17', 'k29', 'xapiand-msgpack-map-pool-footprint', 'done', -195.1, -194.9, -7.9, None, (-192.6, -11.0)),
    ('261230-013418-1af90e', 'x', 'light', 1, 20, -1541.1, 'k17', 'k29', 'xapiand-msgpack-map-pool-footprint', 'queued', None, None, None, None, None),
    ('261230-014826-21b4ed', 'd', 'strict', 0, 10, -693.3, 'k2', 'k3', 'detent-rc2-first-read-repeat', 'running', -689.5, None, None, 'built', (-689.2, -255.1)),
    ('261230-015426-b0842c', 'x', 'light', 2, 120, -334.0, 'k1', None, 'xapiand-root-close-answers-pending', 'queued', None, None, None, None, None),
    ('261230-015546-1208bc', 'x', 'light', -1, 720, -253.2, 'k30', None, 'xapiand-root-close-answers-pending', 'queued', None, None, None, None, None),
    ('261230-021444-d77b23', 'x', 'light', 1, 60, 884.0, 'k31', None, 'footprint-residue-exp', 'queued', None, None, None, None, None),
    ('261230-022330-c8f23c', 'c', 'light', 1, 30, 1410.9, 'k32', None, 'campaign-v3-live-work', 'queued', None, None, None, None, None),
    ('261230-022333-f9a86e', 'c', 'light', 1, 30, 1414.0, 'k11', None, 'campaign-v3-live-work', 'queued', None, None, None, None, None),
    ('261230-022337-4a9bf8', 'c', 'light', 1, 30, 1417.0, 'k11', None, 'campaign-v3-live-work', 'queued', None, None, None, None, None),
)
# fmt: on


def live_records(at: float) -> list[Any]:
    """LIVE as job records, the jobs submitted by AT seconds after LIVE_T0."""
    camps = {"d": "detent", "x": "xapiand", "c": "campaign-v3"}
    out: list[Any] = []
    for rid, c, level, priority, minutes, submitted, cmd, build, slot, state, claimed, started, ended, phase, b in LIVE:
        if submitted > at:
            continue
        after: list[str] = []
        spec: dict[str, Any] = {"level": level, "minutes": minutes, "priority": priority}
        spec["submitted"] = LIVE_T0 + submitted
        spec.update(
            after=after, cmd=cmd, cwd="", repo="", campaign=camps[c], slot=slot, commit="c0ffee" if slot else ""
        )
        if build:
            spec["build"] = build
        st: dict[str, Any] = {"state": state}
        for key, value in (("claimed", claimed), ("started", started), ("ended", ended)):
            if value is not None:
                st[key] = LIVE_T0 + value
        if phase:
            st["phase"] = phase
        if b:
            st["build"] = {"started": LIVE_T0 + b[0], "ended": LIVE_T0 + b[1], "exit": 0}
        out.append({"id": rid, "spec": spec, "state": st})
    return out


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

    def running(self, cmd: str, started: float, minutes: int = 120) -> Any:
        """CMD running since STARTED, declared 2 h as the live stall's suite was: an overrun has room."""
        return self.job("light", cmd, started - 60, minutes, state="running", claimed=started, started=started)

    def drain(self, submitted: float = NOW - 1500) -> Any:
        """A drain due at its submit plus DRAIN_WAIT (1200 s): by default at NOW - 300."""
        return self.job("exclusive", "bench", submitted, camp="d")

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

    def test_unmeasured_work_backfills_when_its_minutes_fit(self) -> None:
        """A2: a job no run has measured is as long as its --minutes, where it is killed. Before E (NOW +
        1000) one declared 16 minutes (960 s) starts and one declared 17 (1020 s) waits; past E (the suite
        overruns since NOW - 600) one declared 10 minutes (DRAIN_SLACK) starts and one declared 11 waits.
        The job that waits starts once a run measured it at 240 s."""
        for name, suite_started, drain_submitted, fits, over in (
            ("before E", NOW - 600, NOW - 1500, 16, 17),
            ("past E", NOW - 2200, NOW - 3000, 10, 11),
        ):
            with self.subTest(name):
                self.n = 0
                suite = self.running("suite", suite_started)
                short, long = (self.job("light", f"new {m}", NOW - 300, minutes=m) for m in (fits, over))
                jobs = [self.ran("suite", 1600), suite, self.drain(drain_submitted), short, long]
                got = self.started(jobs)
                self.assertIn(short["id"], got)
                self.assertNotIn(long["id"], got)
                self.assertIn(long["id"], self.started([*jobs, self.ran(f"new {over}", 240)]))

    def test_past_E_backfill_ends_within_the_slack(self) -> None:
        """A2: the suite the drain waits on (running since before the drain fell due at NOW - 1800)
        overruns its expectation (E was NOW - 600): work expected to take no longer than the overrun has
        lasted (600 s, DRAIN_SLACK) starts, a job no run has measured by its --minutes (5); work expected to
        run longer waits for the drain, measured (610 s) or declared (30 minutes)."""
        suite = self.running("suite", NOW - 2200)
        drain = self.drain(NOW - 3000)
        fits = [self.job("light", cmd, NOW - 300) for cmd in ("quick", "mid")]
        fits.append(self.job("light", "new", NOW - 300, minutes=5))
        late = [self.job("light", cmd, NOW - 300) for cmd in ("long", "unknown")]
        history = [self.ran(cmd, s) for cmd, s in (("suite", 1600), ("quick", 15), ("mid", 590), ("long", 610))]
        got = self.started([*history, suite, drain, *fits, *late])
        self.assertEqual(got.get(drain["id"], {}).get("phase"), "built", got)
        self.assertEqual({j["id"] for j in fits} | {drain["id"]}, set(got))

    def test_work_at_its_minutes_opens_no_slack(self) -> None:
        """A2: the slack is for an overrun, past the expectation and short of the --minutes, where the work
        is killed. A suite at its --minutes is ending: a 15-second job waits for the drain, whether no run
        measured the suite (E is its --minutes, as in the replayed queue) or runs did; so does it once the
        last of two suites reaches its own. It starts while one suite past E is short of its --minutes."""
        for name, suites, measured, starts in (
            ("unmeasured, at its 30 minutes", [(1810, 30)], None, False),
            ("measured, past its 30 minutes", [(1810, 30)], 1600, False),
            ("measured, short of its 30 minutes", [(1790, 30)], 1600, True),
            ("two measured, one short of its 60", [(1810, 30), (1810, 60)], 1600, True),
            ("two measured, both past theirs", [(3610, 30), (3610, 60)], 1600, False),
        ):
            with self.subTest(name):
                self.n = 0
                running = [self.running("suite", NOW - ran, minutes) for ran, minutes in suites]
                quick = self.job("light", "quick", NOW - 300)
                history = [self.ran("quick", 15), *([self.ran("suite", measured)] if measured else [])]
                got = self.started([*history, *running, self.drain(NOW - 1300), quick])  # due since NOW - 100
                self.assertEqual(starts, quick["id"] in got, got)

    def test_a_backfills_overrun_opens_no_slack(self) -> None:
        """A2: only backfill runs (started after the drain fell due), past its own expectation: the drain
        waits for it, and nothing new starts beside it, so backfill never chains past the slack."""
        backfill = self.running("mid", NOW - 400)  # the drain fell due at NOW - 500
        quick = self.job("light", "quick", NOW - 300)
        got = self.started([self.ran("mid", 300), self.ran("quick", 15), backfill, self.drain(NOW - 1700), quick])
        self.assertNotIn(quick["id"], got)

    def test_work_started_in_an_open_turn_is_waited_on(self) -> None:
        """A2: a drain turn opened at NOW - 3000; L started at NOW - 2500 while no drain was ready, expected
        to take 1000 s (E = NOW - 1500), and still runs. A drain ready at NOW - 100 is due at once by the
        turn and waits on L, which overruns E: a 15-second job starts within the slack. L started before
        the turn opened is waited on as well."""
        turn = {"until": NOW + 600, "for": "drain turn", "opened": NOW - 3000, "since": NOW - 3000}
        for started in (NOW - 2500, NOW - 3500):
            with self.subTest(started=started):
                self.n = 0
                light = self.running("L", started)
                quick = self.job("light", "quick", NOW - 300)
                jobs = [self.ran("L", 1000), self.ran("quick", 15), light, self.drain(NOW - 100), quick]
                start, _, _ = self.module.plan(jobs, NOW, dict(turn))
                self.assertIn(quick["id"], [j["id"] for j in start])

    def test_backfill_keeps_the_queues_priority(self) -> None:
        """A3: one light slot free before E, a priority-2 landing check measured at 300 s and a deferred
        priority -1 job measured at 100 s, both ending by E: the landing check starts, as queue_order puts
        gate checks and landings above deferred work."""
        lights = [self.running("suite", NOW - 600), *(self.running(f"o{k}", NOW - 60) for k in range(6))]
        history = [self.ran("suite", 1600), *(self.ran(f"o{k}", 1200) for k in range(6))]
        land = self.job("light", "land", NOW - 300)
        land["spec"]["priority"] = 2
        late = self.job("light", "late", NOW - 300)
        late["spec"]["priority"] = -1
        history += [self.ran("land", 300), self.ran("late", 100)]
        got = self.started([*history, *lights, self.drain(), land, late])
        self.assertIn(land["id"], got)
        self.assertNotIn(late["id"], got)

    def test_backfill_keeps_a_slots_guarded_dependent_first(self) -> None:
        """A3: test_slot_stamp's msg-325 chain beside a due drain that waits on a running suite: b1 built
        `build` at C, d1 (ctest on it, measured 300 s) is its guarded dependent, and o (ninja -C build at
        X, measured 100 s) would rewrite it. d1 takes slot s first, as queue_order ties it; o waits."""

        def j(jid: str, cmd: str, commit: str, state: str, **st: Any) -> Any:
            spec: dict[str, Any] = {"slot": "s", "cmd": cmd, "commit": commit, "repo": "", "cwd": "", "level": "light"}
            spec.update(after=st.pop("after", []), minutes=30, submitted=NOW - 400, campaign="c", priority=1)
            return {"id": jid, "spec": spec, "state": {"state": state, **st}}

        chain = [
            j("b1", "ninja -C build", "C", "done", started=NOW - 900, ended=NOW - 800),
            j("d1", "ctest --test-dir build", "C", "queued", after=["b1"]),
            j("o", "ninja -C build", "X", "queued"),
            j("h1", "ctest --test-dir build", "Z", "done", started=NOW - DAY, ended=NOW - DAY + 300),
        ]
        chain[3]["spec"]["slot"] = "t"
        self.assertEqual(self.module.slot_dependents(chain), {"d1"})
        got = self.started([self.ran("suite", 1600), self.running("suite", NOW - 600), self.drain(), *chain])
        self.assertIn("d1", got)
        self.assertNotIn("o", got)

    def test_the_drain_takes_its_hold_within_the_slack(self) -> None:
        """A2, tick by tick (30 s), each job running its measured length except where it overruns, the drain
        due at NOW - 300 and the suite it waits on expected to end at NOW + 1000 (E): backfill before E ends
        by E; jobs queued at NOW + 1050 start only while the suite overruns, and only those expected to take
        no longer than it has overrun (quick at 50 s, mid at 500 s; big, past DRAIN_SLACK, never); a
        backfill's own overrun opens no slack; the drain is admitted at the first tick with no light job
        running, at most DRAIN_SLACK after the suite ends."""
        lengths = {"suite": 1600.0, "a": 100.0, "b": 900.0, "c": 1500.0, "quick": 15.0, "mid": 500.0, "big": 700.0}
        cases = (  # the suite's and b's runs this time, what starts when, the drain's admission
            (1600.0, 900.0, {"a": NOW, "b": NOW}, 1020.0),
            (1600.0, 1100.0, {"a": NOW, "b": NOW}, 1110.0),
            (2400.0, 900.0, {"a": NOW, "b": NOW, "quick": NOW + 1050, "mid": NOW + 1500}, 2010.0),
            (2400.0, 1100.0, {"a": NOW, "b": NOW, "quick": NOW + 1050, "mid": NOW + 1500}, 2010.0),
        )
        for suite_run, b_run, want, admit in cases:
            with self.subTest(suite=suite_run, b=b_run):
                self.n = 0
                suite = self.running("suite", NOW - 600)
                drain = self.drain()
                history = [self.ran(cmd, s) for cmd, s in lengths.items()]
                queued = [self.job("light", cmd, NOW - 300) for cmd in ("a", "b", "c")]
                jobs = {j["id"]: j for j in (*history, suite, drain, *queued)}
                runs = {**lengths, "suite": suite_run, "b": b_run}
                starts: dict[str, float] = {}
                admitted = 0.0
                t = NOW
                while not admitted:
                    if t >= NOW + 1050:
                        for cmd in ("quick", "mid", "big"):
                            jobs.setdefault(cmd, {**self.job("light", cmd, t), "id": cmd})
                    for j in jobs.values():
                        st = j["state"]
                        if j is drain or st["state"] != "running":
                            continue
                        if (end := st["started"] + runs[j["spec"]["cmd"]]) <= t:
                            j["state"] = {**st, "state": "done", "ended": end}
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
                self.assertEqual(want, cmds)
                # each expected by E, or past E within the slack
                self.assertTrue(all(v + lengths[c] <= max(NOW + 1000, v + 600) for c, v in cmds.items()))
                self.assertEqual(NOW + admit, admitted)
                self.assertLessEqual(admitted, NOW - 600 + suite_run + 600 + 30)

    def test_the_live_stall_backfills(self) -> None:
        """A4: replayed on the live records, the strict drain 21b4ed (due 02:08:26) waits on xapiand's
        build-test 71257d (started 01:40:04, expected 1370 s, so E was 02:02:54; it ran to 02:35:20). At
        02:22 the plan starts 1af90e (measured 187 s), and at 02:24 f9a86e (15 s); 4a9bf8 shares its slot."""
        for minute, want in ((22, "261230-013418-1af90e"), (24, "261230-022333-f9a86e")):
            with self.subTest(at=f"02:{minute}"):
                now = LIVE_T0 + 60 * minute
                start, _, _ = self.module.plan(live_records(60 * minute), now, dict(LIVE_TURN))
                self.assertIn(want, [j["id"] for j in start])
                self.assertNotIn("261230-014826-21b4ed", [j["id"] for j in start])  # it waits for 71257d


if __name__ == "__main__":
    unittest.main()
