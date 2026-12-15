"""A series of built drains yields to light work after each full batch: a drain's own build is that drain's
phase, never light work readmitted, so it does not reset the batch (BATCH_JOBS drains or BATCH_MINUTES
back to back); a light job started between drains still does. The ceilings are `plan`'s docstring's."""

from __future__ import annotations

import os
import unittest
from typing import Any
from unittest import mock

import harness  # noqa: F401  # first: it puts the tools' directory on sys.path
import quiet
from harness import campaign_module

NOW = 1_800_000_000.0
TICK = 30.0
DRAIN_TURN = 3600.0  # plan's default turn: the light ceiling once a drain is due
# Detent's exclusives of 2026-12-14 (~/.scratch/campaign/jobs/261214-08* to 261214-10*), in claim order:
# (build, run) seconds; each declared 10 minutes and carried batch jobs=1
DETENT = [
    (60, 368),
    (133, 216),
    (60, 288),
    (59, 151),
    (57, 216),
    (58, 223),
    (58, 334),
    (64, 338),
    (97, 221),
    (58, 153),
    (57, 285),
    (59, 239),
    (60, 259),
    (59, 333),
    (64, 451),
]


def simulate(module: Any, jobs: list[dict[str, Any]], until: float) -> dict[str, dict[str, Any]]:
    """JOBS through MODULE's plan from NOW until UNTIL (or all ended), each arriving at its submit and a
    claim taking its hold at once (a built drain when admitted). A job runs its "took" seconds, a build its
    "build_took". Returns, per job, when its build started ("build"), it took its hold ("hold"), it ended
    ("ended"), and the batch its hold carried ("batch")."""
    records = {j["id"]: {k: v for k, v in j.items() if k not in ("took", "build_took")} for j in jobs}
    took = {j["id"]: float(j["took"]) for j in jobs}
    builds = {j["id"]: float(j.get("build_took", 0.0)) for j in jobs}
    seen: dict[str, dict[str, Any]] = {jid: {} for jid in records}
    turn: dict[str, Any] = {}
    now = NOW
    while now < until:
        for jid, j in records.items():
            st = j["state"]
            if st.get("phase") == "build" and float(st["build"]["started"]) + builds[jid] <= now:
                st.update(phase="built", build={**st["build"], "ended": float(st["build"]["started"]) + builds[jid]})
            elif st["state"] == "running" and st.get("started") and float(st["started"]) + took[jid] <= now:
                seen[jid]["ended"] = end = float(st["started"]) + took[jid]
                j["state"] = {**st, "state": "done", "ended": end}
        if all(j["state"]["state"] == "done" for j in records.values()):
            break
        arrived = [j for j in records.values() if float(j["spec"]["submitted"]) <= now]
        begun, _, turn = module.plan(arrived, now, turn)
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
                seen[j["id"]].update(hold=now, batch=st.get("batch"))
            records[j["id"]] = {**j, "state": st}
        now += TICK
    return seen


class Batch(unittest.TestCase):
    """The worker's tick (plan) over job records and a clock: 8 light slots, exclusive drains with builds
    in their quest's build slot, as Detent's run."""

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
        self.jobs_cap = self.module.BATCH_JOBS
        self.minutes_cap = 60 * self.module.BATCH_MINUTES

    def drain(self, n: int, submitted: float, build: float, run: float) -> dict[str, Any]:
        """A queued exclusive drain of Detent's, built in its quest's slot: BUILD then RUN seconds."""
        spec: dict[str, Any] = {"level": "exclusive", "minutes": 10, "priority": 0, "submitted": submitted}
        spec["after"] = list[str]()
        spec.update(cmd=f"bench {n}", cwd="", campaign="detent", repo="", build="make", commit="c0ffee", slot="d")
        return {"id": f"{n:06d}", "spec": spec, "state": {"state": "queued"}, "took": run, "build_took": build}

    def light(self, n: int, submitted: float, minutes: int = 10, cpus: int = 0) -> dict[str, Any]:
        """A queued light job of Xapiand's that runs its declared MINUTES, keeping CPUS busy when given."""
        spec: dict[str, Any] = {"level": "light", "minutes": minutes, "priority": 0, "submitted": submitted}
        spec["after"] = list[str]()
        spec.update(cmd=f"suite {n}", cwd="", campaign="xapiand", repo="", **({"cpus": cpus} if cpus else {}))
        return {"id": f"{n:06d}", "spec": spec, "state": {"state": "queued"}, "took": 60.0 * minutes}

    def ran(self, n: int, ended: float, batch: dict[str, float]) -> dict[str, Any]:
        """A built drain that took its hold 120 s before ENDED, carrying BATCH."""
        j = self.drain(n, ended - 3000, 60, 120)
        st: dict[str, Any] = {"state": "done", "claimed": ended - 120, "admitted": ended - 120, "started": ended - 120}
        j["state"] = st
        j["state"].update(ended=ended, batch=batch, phase="run", build={"started": ended - 180, "ended": ended - 120})
        return j

    def admitted(self, jobs: list[dict[str, Any]], drain: dict[str, Any]) -> dict[str, Any]:
        """The state plan starts DRAIN with (its hold), at NOW in a drain turn; fails if it starts none."""
        turn = {"until": NOW + 3000, "for": "drain turn", "opened": NOW - 600, "since": NOW - 600}
        start, _, _ = self.module.plan(jobs, NOW, turn)
        return next(j["state"] for j in start if j["id"] == drain["id"])

    def test_a1_light_work_starts_after_the_batch_jobs_th_built_drain(self) -> None:
        """A1: BATCH_JOBS+1 built drains, overdue and back to back (61 s builds, 125 s runs, so the jobs cap
        fills first and each build is claimed after the drain before ended, as on a host), and a 10-minute
        light job queued while the first holds the machine, before the others took theirs (queued beside the
        first build, it would fill that lull: the build was expected to take a light run). It starts after
        the BATCH_JOBS-th drain ends and before the next one takes its hold; the drains before it are one
        batch."""
        drains = [self.drain(1 + k, NOW - 1500, 61, 125) for k in range(self.jobs_cap + 1)]
        light = self.light(100, NOW + 100)
        seen = simulate(self.module, [*drains, light], NOW + 4 * 3600)
        order = sorted(drains, key=lambda d: seen[d["id"]].get("hold", float("inf")))
        last, nxt = seen[order[self.jobs_cap - 1]["id"]], seen[order[self.jobs_cap]["id"]]
        hold = seen[light["id"]].get("hold", float("inf"))
        self.assertGreaterEqual(hold, last["ended"])
        self.assertLess(hold, nxt.get("hold", float("inf")), f"light held {hold - NOW:+.0f} s")
        batches = [seen[d["id"]]["batch"] for d in order]
        self.assertEqual([b["jobs"] for b in batches], [*range(1, self.jobs_cap + 1), 1])
        self.assertEqual({b["since"] for b in batches[: self.jobs_cap]}, {seen[order[0]["id"]]["hold"]})

    def test_a2_a_drains_own_build_never_resets_the_batch(self) -> None:
        """A2: the drain before ended at NOW-100 in a batch of one; the next drain was claimed and built after
        it ended. Building or built, its build is no light work readmitted: the batch holds, and the drain
        takes its hold in it (jobs 2). A drain claimed with nothing to build keeps it too."""
        batch = {"since": NOW - 400, "jobs": 1}
        before = self.ran(1, NOW - 100, batch)
        nxt = self.drain(2, NOW - 2000, 60, 120)
        for st, admitted in (
            ({"phase": "build", "build": {"started": NOW - 90}}, False),
            ({"phase": "built", "build": {"started": NOW - 90, "ended": NOW - 30}}, True),
        ):
            with self.subTest(phase=st["phase"]):
                nxt["state"] = {"state": "running", "claimed": NOW - 90, **st}
                jobs = [before, nxt]
                self.assertEqual(self.module.batch_of(self.module.phases(jobs)), batch)
                if admitted:
                    self.assertEqual(self.admitted(jobs, nxt)["batch"], {"since": NOW - 400, "jobs": 2})
        bare = self.drain(3, NOW - 2000, 0, 120)
        del bare["spec"]["build"]
        bare["state"] = {"state": "running", "phase": "built", "claimed": NOW - 90}
        self.assertEqual(self.admitted([before, bare], bare)["batch"], {"since": NOW - 400, "jobs": 2})

    def test_a2_a_full_batch_yields_to_light_work_beside_the_next_drains_build(self) -> None:
        """A2: a full batch (BATCH_JOBS drains) ended at NOW-100 and the next drain's build was claimed after
        it. While the build runs the batch stays full and nothing starts: the yield waits at most for the
        build. Built, a queued light job starts first, and the built drain waits for it."""
        batch = {"since": NOW - 900, "jobs": self.jobs_cap}
        before = self.ran(1, NOW - 100, batch)
        nxt = self.drain(2, NOW - 2000, 60, 120)
        nxt["state"] = {"state": "running", "phase": "build", "claimed": NOW - 90, "build": {"started": NOW - 90}}
        light = self.light(3, NOW - 600)
        turn = {"until": NOW + 3000, "for": "drain turn", "opened": NOW - 600, "since": NOW - 600}
        self.assertEqual(self.module.batch_of(self.module.phases([before, nxt, light])), batch)
        self.assertEqual(self.module.plan([before, nxt, light], NOW, turn)[0], [])
        nxt["state"].update(phase="built", build={"started": NOW - 90, "ended": NOW - 30})
        start, _, _ = self.module.plan([before, nxt, light], NOW, turn)
        self.assertEqual([j["id"] for j in start], [light["id"]])

    def test_a2_a_light_job_started_between_drains_resets_the_batch(self) -> None:
        """A2: a light job claimed after the drain before ended (and done since) readmitted light work: the
        batch is over, and the next drain takes its hold in a new one."""
        before = self.ran(1, NOW - 100, {"since": NOW - 400, "jobs": 1})
        between = self.light(2, NOW - 600, 1)
        between["state"] = {"state": "done", "claimed": NOW - 95, "started": NOW - 95, "ended": NOW - 85}
        nxt = self.drain(3, NOW - 2000, 60, 120)
        built = {"started": NOW - 80, "ended": NOW - 20}
        nxt["state"] = {"state": "running", "phase": "built", "claimed": NOW - 80, "build": built}
        jobs = [before, between, nxt]
        self.assertEqual(self.module.batch_of(self.module.phases(jobs)), {})
        self.assertEqual(self.admitted(jobs, nxt)["batch"], {"since": NOW, "jobs": 1})

    def test_a3_light_work_waits_at_most_one_batch_over_a_detent_series(self) -> None:
        """A3: 15 built drains like Detent's of 2026-12-14, all overdue, and Xapiand's 10-minute light jobs
        queued every 10 minutes from before the first takes its hold, so each yield's light work fits the
        light slots beside the next drain's build. Each light job waits through at most one batch: the
        drains that take their hold while it waits share one batch, at most BATCH_JOBS of them, admitted
        within BATCH_MINUTES of its start (the last one's run is the overrun), and it waits at most one
        drain turn. The series runs in several batches of more than one drain."""
        drains = [self.drain(1 + k, NOW - 1500, b, r) for k, (b, r) in enumerate(DETENT)]
        lights = [self.light(100 + k, NOW - 100 + 600 * k) for k in range(16)]
        seen = simulate(self.module, [*drains, *lights], NOW + 6 * 3600)
        self.assertTrue(all("ended" in seen[j["id"]] for j in [*drains, *lights]), "the queue did not drain")
        batches = [seen[d["id"]]["batch"] for d in drains]
        sizes: dict[float, int] = {}
        for b in batches:
            sizes[b["since"]] = max(sizes.get(b["since"], 0), b["jobs"])
        runs = [sizes[s] for s in sorted(sizes)]  # the drains of each batch, in order
        self.assertGreater(len(runs), 1, f"one batch of {runs}")
        self.assertTrue(all(n > 1 for n in runs[:-1]), f"batches of {runs}")
        for j in lights:
            queued, hold = float(j["spec"]["submitted"]), seen[j["id"]]["hold"]
            during = [seen[d["id"]] for d in drains if queued < seen[d["id"]]["hold"] < hold]
            admitted = [(s["hold"] - NOW, s["batch"]["since"] - NOW, s["batch"]["jobs"]) for s in during]
            with self.subTest(light=j["id"], queued=queued - NOW, waited=hold - queued, drains=admitted):
                self.assertLessEqual(hold - queued, DRAIN_TURN)
                self.assertLessEqual(len({s["batch"]["since"] for s in during}), 1)
                self.assertLessEqual(len(during), self.jobs_cap)
                for s in during:
                    self.assertLess(s["hold"] - s["batch"]["since"], self.minutes_cap)

    def test_a3_the_yield_tick_starts_light_work_before_an_aged_drains_build(self) -> None:
        """A3 (review F1): a full batch ended at NOW-100; the next drain, queued 83 minutes (aged, so it sorts
        ahead of newer work), is not built yet; four light jobs at --cpus 4 (2 slots each: the host's 8) are
        queued. The yield tick starts all four and not the build, which waits for a free slot; with no light
        work queued, the same tick starts the build, so the series goes on."""
        before = self.ran(1, NOW - 100, {"since": NOW - 900, "jobs": self.jobs_cap})
        nxt = self.drain(2, NOW - 5000, 60, 120)
        lights = [self.light(3 + k, NOW - 600, 30, cpus=4) for k in range(4)]
        turn = {"until": NOW + 3000, "for": "drain turn", "opened": NOW - 600, "since": NOW - 600}
        start, _, _ = self.module.plan([before, nxt, *lights], NOW, turn)
        self.assertEqual(sorted(j["id"] for j in start), sorted(j["id"] for j in lights))
        start, _, _ = self.module.plan([before, nxt], NOW, turn)
        self.assertEqual([(j["id"], j["state"].get("phase")) for j in start], [(nxt["id"], "build")])

    def test_a3_two_slot_light_jobs_wait_at_most_one_batch_over_an_aged_series(self) -> None:
        """A3 (review F1): Detent's 15 built drains queued 90 minutes before (aged), and four of Xapiand's
        light jobs at --cpus 4 queued just after the first takes its hold. Each starts at the first yield:
        at most BATCH_JOBS drains take their hold while it waits, all of one batch."""
        drains = [self.drain(1 + k, NOW - 5400, b, r) for k, (b, r) in enumerate(DETENT)]
        lights = [self.light(100 + k, NOW + 100, 30, cpus=4) for k in range(4)]
        seen = simulate(self.module, [*drains, *lights], NOW + 8 * 3600)
        for j in lights:
            hold = seen[j["id"]].get("hold", float("inf"))
            during = [seen[d["id"]] for d in drains if NOW + 100 < seen[d["id"]].get("hold", float("inf")) < hold]
            with self.subTest(light=j["id"], waited=hold - NOW - 100):
                self.assertLessEqual(len(during), self.jobs_cap)
                self.assertLessEqual(len({s["batch"]["since"] for s in during}), 1)


if __name__ == "__main__":
    unittest.main()
