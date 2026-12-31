"""A due drain whose hold would also wait behind light holds the worker did not start (another session's
quiet light) backfills by them: the queued work expected to end by the earliest of their deadlines starts
beside it, by drain-backfill's order and bounds, while the drain stays out of quiet's queue (quiet keeps
every new light hold out behind a waiting drain). A hold counts as quiet counts it (`quiet.live`), never
past its deadline, and only one granted before the drain could first take its hold (when the work running
as it fell due ends, backfill since aside); with none, it plans as drain-backfill does."""

from __future__ import annotations

import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import harness  # noqa: F401  # first: it puts the tools' directory on sys.path
import quiet
from harness import campaign_module

NOW = 1_800_000_000.0
DAY = 86_400.0


# 2026-12-30 05:00 from the host's job records: the jobs running and the queued jobs ready to run then, the
# last three done runs of each one's command, and the work that ran since the drain was built (04:32:39), as
# (record id, campaign d(etent), x(apiand) or c(ampaign-v3), level, priority, minutes, submitted, command,
# build command, slot, state, claimed, started, ended, phase, (build started, build ended)), times in seconds
# from 05:00:00 (LIVE_T0), commands as labels. Detent's strict drain cbc57a stands as it did at 04:57:12,
# built: the worker admitted it at 04:57:13, the tick after the last of its own light work ended, and it
# waited in quiet behind Xapiand's hold linearizable-get-rejected (LIVE_HOLD, granted 04:45, deadline 05:45)
# until 05:05:56. Left out: queued jobs whose --after jobs had not run, and fields plan does not read.
LIVE_T0 = 1_798_628_400.0
LIVE_DRAIN = "261230-025612-cbc57a"
LIVE_HOLD = (  # the hold's record as quiet writes it; its file's write time is its grant, 04:45:00
    "what=linearizable-get-rejected repro\nsince=04:45:00\nuntil=1798631100\npid={pid}\nhost=kronuz\n"
    "level=light\nwho=kronuz in xapiand-linearizable-get-rejected (ppid 1)\ncpus=\npause=\npausable=1\n"
)
LIVE_GRANT = LIVE_T0 - 900.0
# fmt: off
LIVE = (
    ('261229-213659-ac254b', 'd', 'strict', 0, 10, -26580.6, 'k0', 'k1', 'detent-rc2-first-read-repeat', 'done', -23225.1, -23224.7, -23128.2, 'run', (-26552.9, -26256.6)),
    ('261229-224437-1b5237', 'd', 'strict', 0, 5, -22522.7, 'k2', 'k3', 'detent-rc2-first-read-repeat', 'done', -19803.3, -19803.1, -19800.0, 'run', (-19838.3, -19806.1)),
    ('261229-224441-7a32cf', 'd', 'strict', 0, 5, -22518.5, 'k2', 'k3', 'detent-rc2-first-read-repeat', 'done', -19762.3, -19761.9, -19758.5, 'run', (-19797.3, -19765.5)),
    ('261229-224445-3c71ed', 'd', 'strict', 0, 5, -22514.6, 'k2', 'k3', 'detent-rc2-first-read-repeat', 'done', -19721.0, -19720.9, -19717.9, 'run', (-19756.2, -19724.4)),
    ('261229-224455-42a770', 'd', 'strict', 0, 5, -22504.1, 'k4', 'k3', 'detent-rc2-first-read-repeat', 'done', -18739.6, -18739.4, -18736.0, 'run', (-19575.9, -19526.3)),
    ('261229-224458-a94e16', 'd', 'strict', 0, 5, -22501.0, 'k4', 'k3', 'detent-rc2-first-read-repeat', 'done', -18613.1, -18612.7, -18413.8, 'run', (-18734.1, -18699.5)),
    ('261229-224503-0dcd72', 'd', 'strict', 0, 5, -22496.9, 'k4', 'k3', 'detent-rc2-first-read-repeat', 'done', -18377.5, -18377.1, -18097.6, 'run', (-18413.0, -18378.1)),
    ('261229-224516-d80de2', 'd', 'strict', 0, 5, -22484.0, 'k5', 'k3', 'detent-rc2-first-read-repeat', 'done', -12719.8, -12719.6, -12701.3, 'run', (-13001.5, -12968.8)),
    ('261229-224518-970d1e', 'd', 'strict', 0, 5, -22481.4, 'k5', 'k3', 'detent-rc2-first-read-repeat', 'done', -12662.4, -12662.0, -12655.0, 'run', (-12697.5, -12665.0)),
    ('261229-224521-5f954a', 'd', 'strict', 0, 5, -22478.9, 'k5', 'k3', 'detent-rc2-first-read-repeat', 'done', -12595.0, -12594.6, -12587.1, 'run', (-12653.4, -12621.4)),
    ('261229-224528-6fded5', 'd', 'strict', 0, 5, -22471.4, 'k6', 'k3', 'detent-rc2-first-read-repeat', 'done', -12090.3, -12089.9, -12083.0, 'run', (-12297.9, -12264.6)),
    ('261229-224531-018edd', 'd', 'strict', 0, 5, -22468.9, 'k6', 'k3', 'detent-rc2-first-read-repeat', 'done', -12046.5, -12046.3, -12039.4, 'run', (-12080.8, -12049.3)),
    ('261229-235502-31113a', 'x', 'light', 1, 30, -18297.4, 'k7', 'k8', 'xapiand-routing-504-window', 'queued', None, None, None, None, None),
    ('261230-004319-9546ae', 'd', 'strict', -1, 10, -15400.4, 'k9', None, 'detent-reader-switch-thread-identity', 'queued', None, None, None, None, None),
    ('261230-005624-c651c4', 'x', 'light', -1, 30, -14615.7, 'k10', None, '', 'cancelled', -1061.1, None, -1061.1, None, None),
    ('261230-005625-754f14', 'x', 'light', -1, 30, -14614.8, 'k11', None, '', 'cancelled', -1060.3, None, -1060.3, None, None),
    ('261230-005907-d748ce', 'x', 'light', -1, 13, -14452.1, 'k12', None, '', 'cancelled', -1059.7, None, -1059.7, None, None),
    ('261230-005959-fc4bd7', 'x', 'light', -1, 13, -14400.8, 'k12', None, '', 'cancelled', -1059.1, None, -1059.1, None, None),
    ('261230-010001-765643', 'x', 'light', -1, 13, -14398.8, 'k12', None, '', 'cancelled', -1058.4, None, -1058.4, None, None),
    ('261230-010311-07a688', 'x', 'light', 1, 30, -14208.1, 'k13', 'k14', 'xapiand-root-close-answers-pending', 'done', -1698.4, -1698.3, -1217.0, None, (-1694.4, -1467.0)),
    ('261230-010415-c4925d', 'x', 'light', 1, 30, -14144.4, 'k15', None, '', 'done', -1698.4, -1698.3, -1659.4, None, None),
    ('261230-010625-b4daf7', 'x', 'light', -1, 720, -14014.3, 'k16', None, 'xapiand-root-close-answers-pending', 'queued', None, None, None, None, None),
    ('261230-014826-21b4ed', 'd', 'strict', 0, 10, -11493.3, 'k0', 'k1', 'detent-rc2-first-read-repeat', 'done', -8677.7, -8677.2, -8620.6, 'run', (-11489.2, -11055.1)),
    ('261230-015546-1208bc', 'x', 'light', -1, 720, -11053.2, 'k17', None, 'xapiand-root-close-answers-pending', 'queued', None, None, None, None, None),
    ('261230-021447-ed7c43', 'x', 'light', 1, 30, -9912.1, 'k18', None, 'footprint-residue-exp', 'queued', None, None, None, None, None),
    ('261230-025610-b0ac82', 'd', 'strict', 0, 10, -7429.8, 'k0', 'k1', 'detent-rc2-first-read-repeat', 'done', -4308.0, -4307.7, -3397.8, 'run', (-7244.8, -7128.5)),
    ('261230-025611-1b1162', 'd', 'strict', 0, 5, -7428.9, 'k6', 'k3', 'detent-rc2-first-read-repeat', 'done', -2663.3, -2663.0, -1702.2, 'run', (-3394.4, -2666.6)),
    ('261230-025612-cbc57a', 'd', 'strict', 0, 5, -7427.8, 'k2', 'k3', 'detent-rc2-first-read-repeat', 'running', -1694.6, None, None, 'built', (-1694.4, -1640.3)),
    ('261230-025613-6e42d0', 'd', 'strict', 0, 5, -7426.9, 'k2', 'k3', 'detent-rc2-first-read-repeat', 'queued', None, None, None, None, None),
    ('261230-025614-0fe4de', 'd', 'strict', 0, 5, -7425.6, 'k2', 'k3', 'detent-rc2-first-read-repeat', 'queued', None, None, None, None, None),
    ('261230-025615-009758', 'd', 'strict', 0, 5, -7424.6, 'k2', 'k3', 'detent-rc2-first-read-repeat', 'queued', None, None, None, None, None),
    ('261230-025616-2d730b', 'd', 'strict', 0, 5, -7423.8, 'k2', 'k3', 'detent-rc2-first-read-repeat', 'queued', None, None, None, None, None),
    ('261230-025617-215f15', 'd', 'strict', 0, 5, -7422.7, 'k4', 'k3', 'detent-rc2-first-read-repeat', 'queued', None, None, None, None, None),
    ('261230-025618-b491fd', 'd', 'strict', 0, 5, -7421.4, 'k4', 'k3', 'detent-rc2-first-read-repeat', 'queued', None, None, None, None, None),
    ('261230-025619-5a0f43', 'd', 'strict', 0, 5, -7420.5, 'k4', 'k3', 'detent-rc2-first-read-repeat', 'queued', None, None, None, None, None),
    ('261230-025620-f6c4f4', 'd', 'strict', 0, 5, -7419.4, 'k4', 'k3', 'detent-rc2-first-read-repeat', 'queued', None, None, None, None, None),
    ('261230-025621-3df1df', 'd', 'strict', 0, 5, -7418.5, 'k4', 'k3', 'detent-rc2-first-read-repeat', 'queued', None, None, None, None, None),
    ('261230-025622-5c8551', 'd', 'strict', 0, 5, -7417.8, 'k5', 'k3', 'detent-rc2-first-read-repeat', 'queued', None, None, None, None, None),
    ('261230-025622-eb3025', 'd', 'strict', 0, 5, -7417.1, 'k5', 'k3', 'detent-rc2-first-read-repeat', 'queued', None, None, None, None, None),
    ('261230-025623-b5d93f', 'd', 'strict', 0, 5, -7416.2, 'k5', 'k3', 'detent-rc2-first-read-repeat', 'queued', None, None, None, None, None),
    ('261230-025624-601e8d', 'd', 'strict', 0, 5, -7415.2, 'k5', 'k3', 'detent-rc2-first-read-repeat', 'queued', None, None, None, None, None),
    ('261230-025625-88e127', 'd', 'strict', 0, 5, -7414.2, 'k5', 'k3', 'detent-rc2-first-read-repeat', 'queued', None, None, None, None, None),
    ('261230-025626-1e2470', 'd', 'strict', 0, 5, -7413.1, 'k6', 'k3', 'detent-rc2-first-read-repeat', 'queued', None, None, None, None, None),
    ('261230-025627-32f905', 'd', 'strict', 0, 5, -7412.1, 'k6', 'k3', 'detent-rc2-first-read-repeat', 'queued', None, None, None, None, None),
    ('261230-025628-88270d', 'd', 'strict', 0, 5, -7411.3, 'k6', 'k3', 'detent-rc2-first-read-repeat', 'queued', None, None, None, None, None),
    ('261230-025629-f2febb', 'd', 'strict', 0, 5, -7410.7, 'k6', 'k3', 'detent-rc2-first-read-repeat', 'queued', None, None, None, None, None),
    ('261230-025630-15c55f', 'd', 'strict', 0, 10, -7409.7, 'k0', 'k1', 'detent-rc2-first-read-repeat', 'queued', None, None, None, None, None),
    ('261230-030100-773ccb', 'c', 'light', 1, 30, -7139.4, 'k19', None, 'campaign-v3-job-code-identity', 'done', -6920.1, -6919.9, -6758.0, None, None),
    ('261230-030105-fd2e13', 'c', 'light', 1, 30, -7135.0, 'k19', None, 'campaign-v3-job-code-identity', 'done', -6754.8, -6754.5, -6619.3, None, None),
    ('261230-030109-ad1513', 'c', 'light', 1, 30, -7130.8, 'k19', None, 'campaign-v3-job-code-identity', 'done', -6173.8, -6173.7, -6073.1, None, None),
    ('261230-035900-51613d', 'd', 'light', 1, 20, -3659.5, 'k20', 'k21', 'detent-hunt-faultlab-barrier-mark', 'done', -1488.2, -1487.8, -1277.6, None, (-1485.6, -1469.6)),
    ('261230-035908-17bc24', 'd', 'light', 1, 20, -3651.2, 'k22', 'k23', 'detent-hunt-faultlab-barrier-mark', 'done', -1273.0, -1272.7, -992.6, None, (-1271.1, -1232.9)),
    ('261230-035911-cdf808', 'd', 'light', 1, 20, -3648.0, 'k24', 'k25', 'detent-hunt-faultlab-barrier-mark', 'queued', None, None, None, None, None),
    ('261230-035915-e3563e', 'd', 'light', 1, 20, -3644.9, 'k26', 'k27', 'detent-hunt-faultlab-barrier-mark', 'queued', None, None, None, None, None),
    ('261230-035918-3e3dd5', 'd', 'light', 1, 20, -3641.8, 'k28', 'k29', 'detent-hunt-faultlab-barrier-mark', 'queued', None, None, None, None, None),
    ('261230-035921-983abc', 'd', 'light', 1, 20, -3638.5, 'k30', 'k31', 'detent-hunt-faultlab-barrier-mark', 'queued', None, None, None, None, None),
    ('261230-035924-e57d82', 'd', 'light', 1, 20, -3635.3, 'k32', 'k33', 'detent-hunt-faultlab-barrier-mark', 'queued', None, None, None, None, None),
    ('261230-035927-b9b08f', 'd', 'light', 1, 20, -3632.1, 'k34', 'k35', 'detent-hunt-faultlab-barrier-mark', 'queued', None, None, None, None, None),
    ('261230-035930-03c862', 'd', 'light', 1, 20, -3629.0, 'k36', 'k37', 'detent-hunt-faultlab-barrier-mark', 'queued', None, None, None, None, None),
    ('261230-035934-11d488', 'd', 'light', 1, 20, -3625.8, 'k38', 'k39', 'detent-hunt-faultlab-barrier-mark', 'queued', None, None, None, None, None),
    ('261230-035937-630c78', 'd', 'light', 1, 20, -3622.7, 'k40', 'k41', 'detent-hunt-faultlab-barrier-mark', 'queued', None, None, None, None, None),
    ('261230-035940-70dee4', 'd', 'light', 1, 20, -3619.4, 'k42', 'k43', 'detent-hunt-faultlab-barrier-mark', 'queued', None, None, None, None, None),
    ('261230-035943-ce8c4a', 'd', 'light', 1, 20, -3616.3, 'k44', 'k45', 'detent-hunt-faultlab-barrier-mark', 'queued', None, None, None, None, None),
    ('261230-035946-df9f1f', 'd', 'light', 1, 20, -3613.1, 'k46', 'k47', 'detent-hunt-faultlab-barrier-mark', 'queued', None, None, None, None, None),
    ('261230-035950-c1358c', 'd', 'light', 1, 20, -3609.9, 'k48', 'k49', 'detent-hunt-faultlab-barrier-mark', 'queued', None, None, None, None, None),
    ('261230-035956-d0e6b9', 'd', 'light', 2, 30, -3603.0, 'k50', None, 'detent-hunt-faultlab-barrier-mark', 'done', -1698.8, -1698.6, -1493.1, None, None),
    ('261230-035959-3847db', 'd', 'light', 1, 30, -3600.2, 'k51', None, 'detent-hunt-faultlab-barrier-mark', 'done', -947.1, -946.8, -936.0, None, None),
    ('261230-040214-24ddac', 'x', 'light', 2, 120, -3465.3, 'k52', None, 'xapiand-routing-504-window', 'done', -1698.6, -1698.4, -175.4, None, None),
    ('261230-040424-4c0104', 'x', 'light', 1, 60, -3335.9, 'k53', 'k54', 'xapiand-footprint-residue', 'queued', None, None, None, None, None),
    ('261230-040759-1a617e', 'x', 'light', 1, 30, -3120.1, 'k55', 'k56', 'xapiand-root-close-answers-pending', 'queued', None, None, None, None, None),
    ('261230-040802-5dc350', 'x', 'light', 1, 30, -3117.8, 'k55', 'k56', 'xapiand-root-close-answers-pending', 'queued', None, None, None, None, None),
    ('261230-040805-306f9c', 'x', 'light', 1, 30, -3114.5, 'k55', 'k56', 'xapiand-root-close-answers-pending', 'queued', None, None, None, None, None),
    ('261230-042833-8f1a7b', 'x', 'light', 1, 30, -1887.0, 'k57', None, '', 'queued', None, None, None, None, None),
    ('261230-042834-405cb1', 'x', 'light', 1, 30, -1885.6, 'k58', None, '', 'queued', None, None, None, None, None),
    ('261230-043426-564cd0', 'x', 'light', 1, 30, -1533.2, 'k59', None, 'footprint-residue-vm', 'queued', None, None, None, None, None),
    ('261230-043656-9f1879', 'x', 'light', 1, 30, -1383.9, 'k60', None, '', 'queued', None, None, None, None, None),
    ('261230-043721-0af286', 'x', 'light', 1, 30, -1358.8, 'k61', None, '', 'queued', None, None, None, None, None),
    ('261230-043740-3ab75d', 'x', 'light', 1, 30, -1339.9, 'k62', None, '', 'queued', None, None, None, None, None),
    ('261230-043748-d78774', 'x', 'light', 2, 90, -1331.2, 'k63', None, '', 'queued', None, None, None, None, None),
    ('261230-044202-d38543', 'x', 'light', 1, 15, -1077.9, 'k64', 'k65', 'xapiand-linearizable-get-rejected', 'failed', -984.2, -984.0, -168.4, None, (-976.9, -223.4)),
    ('261230-044301-cd98d7', 'x', 'light', 0, 30, -1018.5, 'k66', None, '', 'queued', None, None, None, None, None),
    ('261230-045804-7ad41d', 'c', 'light', 1, 45, -115.3, 'k67', None, 'campaign-v3-job-code-identity', 'queued', None, None, None, None, None),
    ('261230-045824-23f80f', 'c', 'light', 1, 30, -96.0, 'k19', None, 'campaign-v3-job-code-identity', 'queued', None, None, None, None, None),
    ('261230-045826-ec71a7', 'c', 'light', 1, 30, -93.2, 'k19', None, 'campaign-v3-job-code-identity', 'queued', None, None, None, None, None),
    ('261230-045829-4104d9', 'c', 'light', 1, 30, -90.5, 'k19', None, 'campaign-v3-job-code-identity', 'queued', None, None, None, None, None),
    ('261230-045832-dda7e8', 'c', 'light', 1, 30, -87.6, 'k19', None, 'campaign-v3-job-code-identity', 'queued', None, None, None, None, None),
    ('261230-045835-883b72', 'c', 'light', 1, 30, -84.8, 'k19', None, 'campaign-v3-job-code-identity', 'queued', None, None, None, None, None),
    ('261230-045837-7844e7', 'c', 'light', 1, 30, -82.1, 'k19', None, 'campaign-v3-job-code-identity', 'queued', None, None, None, None, None),
    ('261230-045840-0fc917', 'c', 'light', 1, 30, -79.2, 'k19', None, 'campaign-v3-job-code-identity', 'queued', None, None, None, None, None),
)
# fmt: on


def live_records() -> list[Any]:
    """LIVE as job records."""
    camps = {"d": "detent", "x": "xapiand", "c": "campaign-v3"}
    out: list[Any] = []
    for rid, c, level, priority, minutes, submitted, cmd, build, slot, state, claimed, started, ended, phase, b in LIVE:
        spec: dict[str, Any] = {"level": level, "minutes": minutes, "priority": priority}
        spec.update(submitted=LIVE_T0 + submitted, after=[], cmd=cmd, cwd="", repo="", campaign=camps[c], slot=slot)
        spec["commit"] = "c0ffee" if slot else ""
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


class DrainOutsideHolds(unittest.TestCase):
    """The worker's tick (plan) over job records on a 16-CPU host (8 light slots) where cores can't split,
    beside a drain due since NOW - 300 and light holds of quiet's that the worker did not start."""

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

    def drain(self, submitted: float = NOW - 1500) -> Any:
        """A drain with nothing to build, due at its submit plus DRAIN_WAIT (1200 s): by default at NOW - 300."""
        return self.job("exclusive", "bench", submitted, camp="d")

    @staticmethod
    def hold(start: float, until: float, name: str = "outside") -> Any:
        """A light hold of quiet's, as `light_holds` reads it: granted at START, its deadline UNTIL."""
        return {"name": name, "start": start, "until": until}

    @staticmethod
    def quiet_at(d: Path, now: float) -> Any:
        """quiet reading its records from D with the clock at NOW: a hold's deadline is against NOW."""
        clock = types.SimpleNamespace(time=lambda: now, strftime=quiet.time.strftime)
        return mock.patch.multiple(quiet, DIR=d, time=clock)

    def plan(self, jobs: list[Any], holds: list[Any] | None, now: float = NOW) -> dict[str, Any]:
        """What the tick starts, by id: each job's state."""
        reader = None if holds is None else lambda: holds
        return {j["id"]: j["state"] for j in self.module.plan(jobs, now, {}, None, reader)[0]}

    def test_a_drain_behind_outside_holds_backfills_by_the_earliest_deadline(self) -> None:
        """A1: no light work of the worker's runs; two outside holds granted before the drain fell due end by
        NOW + 1000 and NOW + 2000. The queued work expected to end by NOW + 1000 starts, measured (100 s, 900
        s) or by its --minutes (16, 960 s); the drain is claimed and waits unadmitted. Work ending past the
        earlier deadline waits: measured at 1100 s, or declared 17 minutes."""
        drain = self.drain()
        fits = [self.job("light", f"fits {s}", NOW - 200) for s in (100, 900)]
        fits.append(self.job("light", "new", NOW - 200, minutes=16))
        late = [self.job("light", "late", NOW - 200), self.job("light", "newer", NOW - 200, minutes=17)]
        history = [self.ran("fits 100", 100), self.ran("fits 900", 900), self.ran("late", 1100)]
        holds = [self.hold(NOW - 900, NOW + 1000), self.hold(NOW - 600, NOW + 2000, "other")]
        got = self.plan([*history, drain, *fits, *late], holds)
        self.assertEqual(got.get(drain["id"], {}).get("phase"), "built", got)  # claimed, not admitted
        self.assertEqual({j["id"] for j in fits} | {drain["id"]}, set(got))
        # drain-backfill alone, with no hold read: the drain takes its hold and nothing starts beside it
        alone = self.plan([*history, drain, *fits, *late], None)
        self.assertEqual({drain["id"]}, set(alone))
        self.assertNotEqual(alone[drain["id"]].get("phase"), "built")

    def test_outside_backfill_keeps_the_queues_order(self) -> None:
        """A1: eight light slots, nine jobs that end by the hold's deadline: a priority-2 landing check
        (950 s) goes first, then the shortest; the longest of the priority-1 jobs (800 s) waits."""
        land = self.job("light", "land", NOW - 200)
        land["spec"]["priority"] = 2
        queued = [
            self.job("light", f"q {s}", NOW - 200 + k) for k, s in enumerate((800, 400, 100, 700, 200, 600, 300, 500))
        ]
        history = [self.ran("land", 950), *(self.ran(f"q {s}", s) for s in range(100, 900, 100))]
        got = self.plan([*history, self.drain(), land, *queued], [self.hold(NOW - 900, NOW + 1000)])
        self.assertIn(land["id"], got)
        self.assertEqual({j["id"] for j in queued[1:]}, set(got) & {j["id"] for j in queued}, got)

    def test_the_drain_takes_its_hold_when_nothing_backfills(self) -> None:
        """A1: behind an outside hold, with no queued work that ends by its deadline, the drain is admitted at
        once: quiet keeps new light holds out behind it, as it would without the hold."""
        drain = self.drain()
        late = self.job("light", "late", NOW - 200)
        got = self.plan([self.ran("late", 1100), drain, late], [self.hold(NOW - 900, NOW + 1000)])
        self.assertEqual({drain["id"]}, set(got))
        self.assertNotEqual(got[drain["id"]].get("phase"), "built")

    def test_a_hold_past_its_deadline_is_not_waited_on(self) -> None:
        """A2: quiet counts a light hold past its deadline as gone, its holder running or not, and lets a
        waiting drain take its hold. Read from quiet's record, such a hold keeps no drain out: the plan is
        drain-backfill's, the drain admitted and nothing started beside it. Before its deadline, the same
        record backfills a 590 s job."""
        drain = self.drain()
        mid = self.job("light", "mid", NOW - 200)
        jobs = [self.ran("mid", 590), drain, mid]
        for until, backfills in ((NOW - 100, False), (NOW + 1000, True)):
            with self.subTest(until=until):
                with tempfile.TemporaryDirectory() as d, self.quiet_at(Path(d), NOW):
                    (Path(d) / "outside").write_text(f"until={int(until)}\npid={os.getpid()}\nlevel=light\n")
                    os.utime(Path(d) / "outside", (NOW - 3700, NOW - 3700))
                    start, _, _ = self.module.plan(jobs, NOW, {}, None, self.module.light_holds)
                got = {j["id"]: j["state"] for j in start}
                self.assertEqual(backfills, mid["id"] in got, got)
                if not backfills:
                    self.assertEqual(self.plan(jobs, None), got)

    def test_no_outside_hold_plans_as_drain_backfill(self) -> None:
        """A2: with no light hold outside the worker (none on record, or only its own jobs' job-ID and
        job-ID-build), each tick plans as drain-backfill lands it: with the worker's suite running (backfill
        by its E), past its E (the slack), and with no light work at all (the drain admitted)."""
        for name, suite_started, drain_submitted in (
            ("before E", NOW - 600, NOW - 1500),
            ("past E", NOW - 2000, NOW - 3000),
            ("no light work", None, NOW - 1500),
        ):
            with self.subTest(name):
                self.n = 0
                suite = (
                    []
                    if suite_started is None
                    else [self.job("light", "suite", suite_started - 60, 120, state="running", started=suite_started)]
                )
                queued = [self.job("light", cmd, NOW - 200) for cmd in ("quick", "mid", "long")]
                queued.append(self.job("light", "new", NOW - 200, minutes=16))
                history = [self.ran(cmd, s) for cmd, s in (("suite", 1600), ("quick", 15), ("mid", 590), ("long", 610))]
                jobs = [*history, *suite, self.drain(drain_submitted), *queued]
                own = [
                    self.hold(NOW - 900, NOW + 1000, f"job-{j['id']}{part}") for j in suite for part in ("", "-build")
                ]
                want = self.plan(jobs, None)
                self.assertEqual(want, self.plan(jobs, []))
                self.assertEqual(want, self.plan(jobs, own))

    def test_a_hold_granted_after_the_drain_could_take_its_hold_is_not_waited_on(self) -> None:
        """A2: the worker's own light work ran to NOW - 200, past the drain's due (NOW - 300), so the drain
        could first take its hold at NOW - 200. A hold granted at NOW - 250 is waited on: a 100 s job
        backfills. One granted at NOW - 100 got in only while the drain stayed out of quiet's queue, as
        backfill does: the drain takes its hold, and nothing starts beside it."""
        for granted, backfills in ((NOW - 250, True), (NOW - 100, False)):
            with self.subTest(granted=granted):
                self.n = 0
                ran = self.job("light", "earlier", NOW - 1100, state="done", started=NOW - 1000, ended=NOW - 200)
                drain = self.drain()
                quick = self.job("light", "quick", NOW - 200)
                got = self.plan([self.ran("quick", 100), ran, drain, quick], [self.hold(granted, NOW + 1000)])
                self.assertEqual(backfills, quick["id"] in got, got)
                self.assertEqual(backfills, got[drain["id"]].get("phase") == "built", got)

    def test_the_drain_takes_its_hold_within_the_deadline(self) -> None:
        """A2, tick by tick (30 s), each job running its measured length except where it overruns, the drain
        due at NOW - 300 behind an outside hold (deadline NOW + 1000) whose holder runs to NOW + HELD, which
        quiet counts until the earlier of the two: the jobs queued at NOW that end by the deadline start at
        NOW; past the deadline the hold is gone, so a job queued at NOW + 1050 waits for the drain, which
        waits only for its backfill's overrun; the drain is admitted at the first tick with no light job of
        the worker's running that starts none."""
        lengths = {"a": 100.0, "b": 900.0, "c": 1500.0, "quick": 15.0, "big": 700.0}
        cases = (  # the hold's holder ends, b's run this time, what starts when, the drain's admission
            (600.0, 900.0, {"a": NOW, "b": NOW}, 900.0),
            (1300.0, 900.0, {"a": NOW, "b": NOW}, 900.0),
            (1300.0, 1100.0, {"a": NOW, "b": NOW}, 1110.0),
        )
        for held, b_run, want, admit in cases:
            with self.subTest(held=held, b=b_run):
                self.n = 0
                drain = self.drain()
                history = [self.ran(cmd, s) for cmd, s in lengths.items()]
                queued = [self.job("light", cmd, NOW - 200) for cmd in ("a", "b", "c")]
                jobs = {j["id"]: j for j in (*history, drain, *queued)}
                runs = {**lengths, "b": b_run}
                starts: dict[str, float] = {}
                admitted = 0.0
                t = NOW
                while not admitted:
                    if t >= NOW + 1050:
                        for cmd in ("quick", "big"):
                            jobs.setdefault(cmd, {**self.job("light", cmd, t), "id": cmd})
                    for j in jobs.values():
                        st = j["state"]
                        if j is not drain and st["state"] == "running" and st["started"] + runs[j["spec"]["cmd"]] <= t:
                            j["state"] = {**st, "state": "done", "ended": st["started"] + runs[j["spec"]["cmd"]]}
                    holds = [self.hold(NOW - 900, NOW + 1000)] if t < NOW + min(held, 1000.0) else []
                    for jid, state in self.plan(list(jobs.values()), holds, t).items():
                        j = {**jobs[jid], "state": state}
                        if j["id"] == drain["id"] and j["state"].get("phase") != "built":
                            admitted = t
                            live = [x for x in jobs.values() if x["state"]["state"] == "running" and x is not drain]
                            self.assertEqual([], live)
                        elif j["id"] == drain["id"]:
                            jobs[drain["id"]] = drain = {**j, "state": {**j["state"], "state": "running", "claimed": t}}
                        else:
                            starts[j["id"]] = t
                            jobs[j["id"]] = {**j, "state": {**j["state"], "state": "running", "started": t}}
                    t += 30.0
                    self.assertLess(t, NOW + 3 * 3600)
                self.assertEqual(want, {jobs[k]["spec"]["cmd"]: v for k, v in starts.items()})
                self.assertEqual(NOW + admit, admitted)
                self.assertLessEqual(admitted, NOW + 1000 + 600 + 30)

    def test_backfill_since_the_due_never_extends_the_holds_waited_on(self) -> None:
        """A2 (F1), tick by tick (30 s): the drain falls due at NOW - 300 while the worker's suite runs (it ends
        at NOW + 1000, W), with 1000 queued jobs of 300 s for 8 slots, so backfill overlaps without a gap,
        and outside light holds keep coming, each with a 1200 s deadline: a stream granted every 600 s
        whose holders run 1100 s, or one session's back-to-back holds of 1000 s each. Only the holds
        granted before W are waited on: the drain is admitted by max(W, the earliest deadline among the
        holds granted before W and live then) + DRAIN_SLACK + one tick, never chained on by the holds
        that the backfill's own wait let in."""
        for name, every, held in (("overlapping stream", 600.0, 1100.0), ("back to back", 1000.0, 1000.0)):
            with self.subTest(name):
                self.n = 0
                drain = self.drain()
                suite = self.job("light", "suite", NOW - 700, 120, state="running", started=NOW - 600)
                history = [self.ran("suite", 1600), self.ran("q", 300)]
                queued = [self.job("light", "q", NOW - 200) for _ in range(1000)]
                jobs = {j["id"]: j for j in (*history, drain, suite, *queued)}
                runs = {"suite": 1600.0, "q": 300.0}
                grants = [NOW - 900 + k * every for k in range(40)]

                def holds(t: float, grants: list[float] = grants, held: float = held) -> list[Any]:
                    """The holds quiet counts at T: granted, holder running, deadline ahead."""
                    return [self.hold(g, g + 1200, f"outside-{g}") for g in grants if g <= t < g + min(held, 1200)]

                w = NOW + 1000
                bound = max(w, min(h["until"] for h in holds(w) if h["start"] < w)) + 600 + 30
                admitted = 0.0
                t = NOW
                while not admitted and t < NOW + 6 * 3600:
                    for j in jobs.values():
                        st = j["state"]
                        if j is not drain and st["state"] == "running" and st["started"] + runs[j["spec"]["cmd"]] <= t:
                            j["state"] = {**st, "state": "done", "ended": st["started"] + runs[j["spec"]["cmd"]]}
                    for jid, state in self.plan(list(jobs.values()), holds(t), t).items():
                        if jid == drain["id"] and state.get("phase") != "built":
                            admitted = t
                        elif jid == drain["id"]:
                            jobs[jid] = drain = {**drain, "state": {**state, "state": "running", "claimed": t}}
                        else:
                            jobs[jid] = {**jobs[jid], "state": {**state, "state": "running", "started": t}}
                    t += 30.0
                self.assertTrue(admitted, "the drain was never admitted")
                self.assertLessEqual(admitted, bound)

    def test_light_holds_reads_quiets_records(self) -> None:
        """The contract: `light_holds` reads quiet's records with quiet's own reader, and a hold counts as
        `quiet.live` counts it. A light hold whose holder runs, its deadline ahead, counts; one past its
        deadline, a strict hold, a waiting strict request, a record whose holder is gone and a record
        without a deadline do not. Its grant is its file's write time."""
        me, gone = os.getpid(), 2**22 + 12345
        with tempfile.TemporaryDirectory() as d, self.quiet_at(Path(d), NOW):
            records = {
                "build": f"until={int(NOW) + 600}\npid={me}\nlevel=light\n",
                "late": f"until={int(NOW) - 600}\npid={me}\nlevel=light\n",
                "measure": f"until={int(NOW) + 600}\npid={me}\nlevel=strict\n",
                "measure2.pending": f"until={int(NOW) + 600}\npid={me}\nlevel=strict\n",
                "dead": f"until={int(NOW) + 600}\npid={gone}\nlevel=light\n",
                "odd": f"pid={me}\nlevel=light\n",
            }
            for name, text in records.items():
                (Path(d) / name).write_text(text)
                os.utime(Path(d) / name, (NOW - 300, NOW - 300))
            got = {h["name"]: (h["start"], h["until"]) for h in self.module.light_holds()}
        self.assertEqual({"build": (NOW - 300, NOW + 600)}, got)

    def test_the_live_stall_backfills(self) -> None:
        """A4: replayed on the live records at 05:00, the strict drain cbc57a (built 04:32:39, due since long
        before) waits on no light work of the worker's (24ddac, running when it was built, ran to 04:57:04) and
        on Xapiand's hold
        linearizable-get-rejected, granted 04:45 with its deadline at 05:45, read from its quiet record.
        The plan starts light work that ends by 05:45 (31113a, cdf808, 23f80f) and keeps the drain
        unadmitted; drain-backfill alone, without the record, admits the drain and starts no light job.
        DEFER_MAX is past the deferred 9546ae's wait at 05:00 (4.3 h), so it stays deferred, as it was then."""
        pinned = mock.patch.object(sys.modules[self.module.plan.__module__], "DEFER_MAX", 5 * 3600)
        pinned.start()
        self.addCleanup(pinned.stop)
        records = live_records()
        deferred = next(j for j in records if j["id"] == "261230-004319-9546ae")
        self.assertLess(deferred["spec"]["priority"], 0)
        self.assertGreater(LIVE_T0 - deferred["spec"]["submitted"], 7200, "9546ae: past a 2 h cap at 05:00")
        light = {j["id"] for j in records if j["spec"]["level"] == "light"}
        with tempfile.TemporaryDirectory() as d, self.quiet_at(Path(d), LIVE_T0):
            path = Path(d) / "linearizable-get-rejected"
            path.write_text(LIVE_HOLD.format(pid=os.getpid()))
            os.utime(path, (LIVE_GRANT, LIVE_GRANT))
            start, _, _ = self.module.plan(records, LIVE_T0, {}, None, self.module.light_holds)
        got = {j["id"]: j["state"] for j in start}
        self.assertLessEqual({"261229-235502-31113a", "261230-035911-cdf808", "261230-045824-23f80f"}, set(got))
        self.assertNotIn(LIVE_DRAIN, got)  # it stays claimed, as it was: nothing to start
        self.assertNotIn(deferred["id"], got)
        alone, _, _ = self.module.plan(live_records(), LIVE_T0, {})
        self.assertEqual([LIVE_DRAIN], [j["id"] for j in alone])
        self.assertEqual("run", alone[0]["state"].get("phase"))
        self.assertFalse(light & {j["id"] for j in alone})


if __name__ == "__main__":
    unittest.main()
