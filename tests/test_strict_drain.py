"""A strict job drains where quiet can't give it cores of its own: the worker's plan reads quiet's own
definition (`quiet.splits_cores`), so on such a host a strict job is claimed, held for its turn and
admitted as an exclusive one is, and no light job starts beside its hold; where cores split it keeps
its own heavy slot beside light work."""

from __future__ import annotations

import contextlib
import os
import statistics
import sys
import unittest
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest import mock

import queue_sim
import quiet
from harness import campaign_module

NOW = 1_800_000_000.0
HOSTS = ("split", "unsplit")

# 2026-11-30 20:33-20:56 from the host's job records (261130-*): each job that held the machine, as
# (record id, campaign d(etent), x(apiand) or c(ampaign-v3), level, priority, minutes, submitted in
# seconds from 20:33:00, seconds its command ran, seconds its build ran, build slot). A job running
# at 20:33 is submitted by then and runs what it had left (d6f503 was building). Left out: jobs that
# never ran, and detent's 8b2a7a and e8fcb3, drains built in other slots and admitted after 21:20.
EVENING = (
    ("185451-d6f503", "d", "e", 1, 10, -5888, 60, 60, "d-fr"),
    ("200841-487cec", "x", "l", 1, 30, -1459, 99, None, "x-cl"),
    ("200843-53afac", "x", "l", 1, 30, -1457, 132, None, "x-cl"),
    ("200903-155aa2", "x", "l", 1, 20, -1436, 123, None, "x-cl"),
    ("200905-434895", "x", "l", 1, 20, -1434, 188, None, "x-cl"),
    ("200908-c56dd9", "x", "l", 1, 20, -1432, 71, None, "x-cl"),
    ("201819-ac03b3", "d", "l", 1, 10, -880, 11, None, "d-cb"),
    ("201822-937e11", "d", "l", 1, 30, -877, 662, None, "d-cb"),
    ("203315-e50d53", "d", "s", 1, 10, 16, 164, 49, "d-rm"),
    ("203316-2fb427", "d", "s", 1, 10, 16, 719, 55, "d-rm"),
    ("203409-99b497", "c", "l", 1, 30, 69, 1, None, "c-df"),
    ("203409-c2565d", "c", "l", 1, 30, 69, 3, None, "c-df"),
    ("203409-15751b", "c", "l", 1, 30, 70, 4, None, "c-df"),
    ("203409-68953a", "c", "l", 1, 30, 70, 2, None, "c-df"),
    ("203409-b10e29", "c", "l", 1, 30, 70, 1, None, "c-df"),
    ("203410-447eda", "c", "l", 1, 30, 70, 1, None, "c-df"),
    ("203410-b3f0a1", "c", "l", 1, 30, 70, 3, None, "c-df"),
    ("203410-3d1635", "c", "l", 1, 30, 71, 1, None, "c-df"),
    ("203410-84b46e", "c", "l", 1, 30, 71, 2, None, "c-df"),
    ("203411-1ec640", "c", "l", 1, 30, 71, 1, None, "c-df"),
    ("203411-90bfdf", "c", "l", 1, 30, 71, 1, None, "c-df"),
    ("203411-d6f78d", "c", "l", 1, 30, 71, 1, None, "c-df"),
    ("203411-3694c8", "c", "l", 1, 30, 72, 2, None, "c-df"),
    ("203411-5a777c", "c", "l", 1, 30, 72, 6, None, "c-df"),
    ("203412-3d6a29", "c", "l", 1, 30, 72, 1, None, "c-df"),
    ("203412-43070e", "c", "l", 1, 30, 72, 2, None, "c-df"),
    ("203412-6b893b", "c", "l", 1, 30, 73, 2, None, "c-df"),
    ("203412-8ec164", "c", "l", 1, 30, 73, 1, None, "c-df"),
    ("203413-57b606", "c", "l", 1, 30, 73, 1, None, "c-df"),
    ("203413-bf5b04", "c", "l", 1, 30, 73, 9, None, "c-df"),
    ("203413-29ee3d", "c", "l", 1, 30, 74, 76, None, "c-df"),
    ("203413-53ad23", "c", "l", 1, 30, 74, 53, None, "c-df"),
    ("203413-73f11c", "c", "l", 1, 30, 74, 8, None, "c-df"),
    ("203415-3e020a", "c", "l", 1, 30, 76, 1, None, "c-df"),
    ("203417-b6127b", "c", "l", 1, 30, 78, 1, None, "c-df"),
    ("203419-8cfd45", "c", "l", 1, 30, 80, 1, None, "c-df"),
    ("203421-6eeddb", "c", "l", 1, 30, 82, 2, None, ""),
    ("203423-86fd0d", "c", "l", 1, 30, 83, 3, None, ""),
    ("203425-6e18ad", "c", "l", 1, 30, 85, 2, None, ""),
    ("203426-e9fc34", "c", "l", 1, 30, 87, 8, None, ""),
    ("203428-3034e2", "c", "l", 1, 30, 89, 3, None, ""),
    ("203430-a561ac", "c", "l", 1, 30, 90, 135, None, ""),
    ("203432-67e33e", "c", "l", 1, 30, 92, 1, None, ""),
    ("203433-b9d8ba", "c", "l", 1, 30, 94, 2, None, ""),
    ("203435-d2a217", "c", "l", 1, 30, 96, 2, None, ""),
    ("203437-71119f", "c", "l", 1, 30, 97, 2, None, ""),
    ("204035-9d0729", "c", "l", 2, 40, 456, 853, None, "c-df"),
    ("205003-d51562", "c", "l", 1, 30, 1024, 3, None, ""),
    ("205005-a04bdb", "c", "l", 1, 30, 1026, 4, None, ""),
    ("205007-daffbb", "c", "l", 1, 30, 1028, 4, None, ""),
    ("205009-fa9b93", "c", "l", 1, 30, 1030, 4, None, ""),
    ("205011-26f7bd", "c", "l", 1, 30, 1032, 29, None, ""),
    ("205013-40c936", "c", "l", 1, 30, 1034, 469, None, ""),
    ("205015-6ab450", "c", "l", 1, 30, 1036, 15, None, ""),
    ("205017-7b29f3", "c", "l", 1, 30, 1038, 20, None, ""),
    ("205019-048599", "c", "l", 1, 30, 1039, 8, None, ""),
    ("205021-c643fe", "c", "l", 1, 30, 1041, 289, None, ""),
    ("205023-88f728", "c", "l", 1, 30, 1043, 225, None, ""),
    ("205025-73c58f", "c", "l", 1, 30, 1045, 26, None, ""),
    ("205026-ab7e2e", "c", "l", 1, 30, 1047, 12, None, ""),
    ("205250-34da58", "d", "e", 1, 10, 1190, 293, None, "d-rm"),
    ("205253-a3f184", "d", "e", 1, 10, 1194, 208, None, "d-rm"),
    ("205532-e46cc3", "c", "l", 1, 30, 1353, 37, None, ""),
)
RELAY_MIRROR = ("203315-e50d53", "203316-2fb427")  # ran beside 13 and 9 light holds; both ended 124


def q(row: tuple[Any, ...], n: int) -> dict[str, Any]:
    """EVENING's ROW as a tests/queue_sim.py entry, numbered N."""
    rid, c, lv, priority, minutes, submitted, took, build, slot = row
    entry: dict[str, Any] = {"id": n, "record": rid, "level": {"l": "light", "s": "strict", "e": "exclusive"}[lv]}
    entry.update(priority=priority, minutes=minutes, campaign={"d": "detent", "x": "xapiand", "c": "campaign-v3"}[c])
    entry.update(submitted=float(submitted), after=[], took=float(took), slot=slot, cpus=0)
    if build is not None:
        entry["build"] = float(build)
    return entry


class StrictDrain(unittest.TestCase):
    """The worker's tick (plan) over job records and a clock on a 16-CPU host (8 light slots, 4 beside a
    heavy job), with quiet's host kind faked each way."""

    def setUp(self) -> None:
        env = {k: v for k, v in os.environ.items() if not k.startswith("CAMPAIGN_")}
        for patch in (mock.patch.dict(os.environ, env, clear=True), mock.patch.object(os, "cpu_count", lambda: 16)):
            patch.start()
            self.addCleanup(patch.stop)
        self.module = campaign_module()

    @contextlib.contextmanager
    def host(self, kind: str) -> Iterator[None]:
        with self.subTest(host=kind), mock.patch.object(quiet, "splits_cores", lambda environ=None: kind == "split"):
            yield

    def job(self, n: int, level: str, submitted: float, **state: Any) -> dict[str, Any]:
        after: list[str] = []
        spec = {"level": level, "minutes": 10, "priority": 1, "submitted": submitted, "after": after, "cmd": f"job {n}"}
        spec.update(cwd="", campaign="c", repo="")
        return {"id": f"{n:06d}", "spec": spec, "state": {"state": "queued", **state}}

    def running(self, n: int, level: str = "light", started: float = NOW - 60) -> dict[str, Any]:
        return self.job(n, level, NOW - 600, state="running", claimed=started, started=started)

    def built(self, n: int, submitted: float) -> dict[str, Any]:
        """A strict job whose build ended, waiting for its hold."""
        build = {"started": NOW - 300, "ended": NOW - 200, "exit": 0}
        j = self.job(n, "strict", submitted, state="running", phase="built", claimed=NOW - 300, build=build)
        j["spec"]["build"] = "make"
        return j

    def started(self, *jobs: dict[str, Any]) -> dict[str, dict[str, Any]]:
        return {j["id"]: j["state"] for j in self.module.plan(list(jobs), NOW, {})[0]}

    def test_drains_reads_quiets_definition(self) -> None:
        for kind in HOSTS:
            with self.host(kind):
                self.assertEqual(self.module.drains(self.job(1, "strict", NOW)), kind == "unsplit")
                self.assertTrue(self.module.drains(self.job(2, "exclusive", NOW)))
                self.assertFalse(self.module.drains(self.job(3, "light", NOW)))
        self.assertIs(self.module.worker.quiet, quiet)  # the module quiet runs as, not a copy

    def test_a_strict_jobs_own_env_decides_as_its_quiet_will(self) -> None:
        """C2: on a host that splits cores (a faked 4-CPU Linux, strict set 2,3), a strict job submitted with
        --env QUIET_STRICT_CPUS naming every CPU drains in its own quiet, so plan counts it a drain and does
        not admit it beside running light work; one whose env names a split set where the worker's names
        every CPU does not drain. Worker and job agree in each case."""
        none: dict[str, str] = {}
        cases = (
            (none, {"QUIET_STRICT_CPUS": "0-3"}, True),
            ({"QUIET_STRICT_CPUS": "0-3"}, {"QUIET_STRICT_CPUS": "2,3"}, False),
        )
        with contextlib.ExitStack() as host:  # a faked 4-CPU Linux, strict set 2,3
            for name, value in (("PIN", "affinity"), ("NCPU", 4), ("core_set", lambda: "2,3")):
                host.enter_context(mock.patch.object(quiet, name, value))
            for worker_env, job_env, drained in cases:
                with self.subTest(worker=worker_env, job=job_env), mock.patch.dict(os.environ, worker_env):
                    if not worker_env:
                        os.environ.pop("QUIET_STRICT_CPUS", None)
                    built = self.built(1, NOW - 7200)
                    built["spec"]["env"] = job_env
                    self.assertEqual(not quiet.strict_set(False, {**os.environ, **job_env}), drained)  # its quiet
                    self.assertEqual(self.module.drains(built), drained)
                    got = self.started(self.running(10), built)
                    self.assertEqual(got.get(built["id"], {}).get("phase"), None if drained else "run")

    def test_a_strict_job_is_claimed_as_a_drain(self) -> None:
        """A3, claimed: beside running light work and more queued, a strict job not yet due is claimed only
        in a lull where cores can't split (its build waits); where they split its build starts at once.
        Overdue, it is claimed into phase "built" to wait for the light work, or started beside it."""
        lights = [self.running(10 + k) for k in range(2)]
        queued = self.job(20, "light", NOW - 60)
        fresh = self.job(1, "strict", NOW - 60)
        fresh["spec"]["build"] = "make"
        overdue = self.job(2, "strict", NOW - 7200)
        for kind in HOSTS:
            with self.host(kind):
                got = self.started(*lights, queued, fresh)
                self.assertEqual(fresh["id"] in got, kind == "split", got)
                got = self.started(*lights, overdue)
                self.assertEqual(got[overdue["id"]].get("phase"), "built" if kind == "unsplit" else None)
                self.assertEqual(got[overdue["id"]].get("started"), None)  # the runner records the start

    def test_a_built_strict_job_is_held_for_its_turn(self) -> None:
        """A3, held: a built strict job not yet due, with light work queued, waits for its turn where cores
        can't split while the light job starts; where they split it is admitted beside the light work."""
        lights = [self.running(10 + k) for k in range(2)]
        queued = self.job(20, "light", NOW - 60)
        waiting = self.built(1, NOW - 300)
        for kind in HOSTS:
            with self.host(kind):
                got = self.started(*lights, queued, waiting)
                self.assertIn(queued["id"], got)
                self.assertEqual(got.get(waiting["id"], {}).get("phase"), "run" if kind == "split" else None)

    def test_a_due_strict_job_is_admitted_once_no_light_job_runs(self) -> None:
        """A3, admitted: a built, overdue strict job waits for the running light job where cores can't split
        and is admitted once it ends; where they split it is admitted beside it."""
        light = self.running(10)
        due = self.built(1, NOW - 7200)
        for kind in HOSTS:
            with self.host(kind):
                beside = self.started(light, due)
                self.assertEqual(beside.get(due["id"], {}).get("phase"), "run" if kind == "split" else None)
                ended = {**light, "state": {**light["state"], "state": "done", "ended": NOW - 1}}
                self.assertEqual(self.started(ended, due)[due["id"]]["phase"], "run")

    def test_no_light_job_starts_beside_an_admitted_strict_hold(self) -> None:
        """A3, no light start: while a strict job's hold runs, a queued light job waits where cores can't
        split (quiet would refuse its hold), and starts beside it where they split."""
        hold = self.running(1, "strict")
        hold["state"]["phase"] = "run"
        queued = self.job(20, "light", NOW - 60)
        for kind in HOSTS:
            with self.host(kind):
                self.assertEqual(queued["id"] in self.started(hold, queued), kind == "split")

    def test_the_relay_mirror_evening_starts_its_strict_jobs_with_no_light_hold(self) -> None:
        """A4: 2026-11-30 20:33, detent's relay-mirror strict jobs e50d53 and 2fb427 (the host ran them
        beside 13 and 9 light holds, and both ended 124). Today's rule, where a strict job does not drain,
        starts them beside light holds here too; where cores can't split, each starts with no light hold
        running and none starts beside it."""
        with self.host("split"):
            before = evening(self.module)
        with self.host("unsplit"):
            after = evening(self.module)
        for record in RELAY_MIRROR:
            self.assertGreater(before[record][2], 0, before)
            self.assertEqual(after[record][1:], (0, 0), after)


def evening(module: ModuleType) -> dict[str, tuple[float, int, int]]:
    """EVENING through tests/queue_sim.py's host and MODULE's plan at the worker's 2 s tick, the plan
    knowing each command's length: per relay-mirror strict job, its hold's grant in minutes from 20:33,
    the light holds (builds too) live then, and those that overlapped its hold; under "light", the light
    jobs' wait p50 and max in minutes, and when the queue emptied."""
    queue = [q(row, n) for n, row in enumerate(EVENING)]
    run = queue_sim.simulate(module, queue, tick=queue_sim.WORKER_TICK, known=True)
    ids = {e["record"]: f"{e['id']:06d}" for e in queue}
    lights = [(a, b) for _, level, a, b in run["holds"] if level == "light"]
    out: dict[str, tuple[float, int, int]] = {}
    for record in RELAY_MIRROR:
        granted, ended = next((a, b) for key, _, a, b in run["holds"] if key == ids[record])
        at = sum(a <= granted < b for a, b in lights)
        out[record] = ((granted - queue_sim.BASE) / 60, at, sum(a < ended and granted < b for a, b in lights))
    submitted = {f"{e['id']:06d}": queue_sim.BASE + max(e["submitted"], 0.0) for e in queue}
    waits = [(a - submitted[k]) / 60 for k, lv, a, _ in run["holds"] if lv == "light" and ":" not in k]
    out["light"] = (statistics.median(waits), round(max(waits)), round((run["end"] - queue_sim.BASE) / 60))
    return out


def main(paths: list[str]) -> int:
    """The evening on each revision's campaign_tool at PATHS (a package, or an older single file) where
    cores split and where they can't, as a table for the journal."""
    print(
        "| code | host | e50d53 hold at (min) | lights then | lights beside | 2fb427 hold at | lights then |"
        " lights beside | light wait p50 / max (min) | empty at (min) |"
    )
    print("|---|---|---|---|---|---|---|---|---|---|")
    for path in paths:
        module = queue_sim.load(Path(path))
        for kind in HOSTS:
            with mock.patch.object(quiet, "splits_cores", mock.Mock(return_value=kind == "split")):
                got = evening(module)
            (ga, a1, a2), (gb, b1, b2), (p50, worst, end) = (got[r] for r in (*RELAY_MIRROR, "light"))
            print(
                f"| {path} | {kind} | {ga:.1f} | {a1} | {a2} | {gb:.1f} | {b1} | {b2} | {p50:.1f} / {worst} | {end} |"
            )
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["--evening"]:
        sys.exit(main(sys.argv[2:]))
    unittest.main()
