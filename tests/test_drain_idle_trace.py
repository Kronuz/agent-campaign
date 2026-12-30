"""What keeps light slots idle beside a drain is on record, and an overrun opens no more backfill than it
has lasted. The 2026-12-30 shape (Xapiand msg-775): Detent's strict drain, due at 11:35:17, waited on a
suite expected to end at 11:39:18; at 11:39:19, one second into its overrun, the flat DRAIN_SLACK let a
gate run expected to take 587 s start beside it. The suite ended 27 s later, the gate ran to its 15-minute
deadline, and the drain took its hold at 11:54:27 with six of eight light slots empty for 13 minutes.

`plan` fills a tick's record (WHY) with the light work it left queued and what the drain waits on;
`idle_cause` names the cause; the worker appends each change to idle.log (`note_idle`), and `campaign
status` reads the last hour from it (`idle_kept`, `health_lines`)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import harness  # first: it puts the tools' directory on sys.path
import quiet
from harness import CampaignCase, campaign_module

NOW = 1_800_000_000.0
DAY = 86_400.0


def stamp(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(t))


class DrainIdleTrace(unittest.TestCase):
    """The worker's tick (plan) over job records on a 16-CPU host (8 light slots) where cores can't split."""

    def setUp(self) -> None:
        self.store = Path(tempfile.mkdtemp(dir=harness.scratch()))
        env = {k: v for k, v in os.environ.items() if not k.startswith("CAMPAIGN_")}
        for patch in (
            mock.patch.dict(os.environ, {**env, "CAMPAIGN_JOBS": str(self.store)}, clear=True),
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
        return self.job("light", cmd, started - 60, minutes, state="running", claimed=started, started=started)

    def drain(self, submitted: float = NOW - 1500, **state: Any) -> Any:
        """A drain with nothing to build, due at its submit plus DRAIN_WAIT (1200 s): by default at NOW - 300."""
        return self.job("exclusive", "bench", submitted, camp="d", **state)

    def tick(self, jobs: list[Any], holds: list[Any] | None = None, now: float = NOW) -> tuple[dict[str, Any], Any]:
        """What the tick starts, by id, and its record."""
        why: dict[str, Any] = {}
        reader = None if holds is None else lambda: holds
        start = self.module.plan(jobs, now, {}, None, reader, why=why)[0]
        return {j["id"]: j["state"] for j in start}, why

    # -- A3: backfill beside overrunning work

    def test_an_overrun_opens_as_much_backfill_as_it_has_lasted(self) -> None:
        """A3: the suite the drain waits on (expected 1600 s) is 2, 300 and 900 s past its expectation. Work
        expected to end within the overrun starts; work expected to run longer waits, and past DRAIN_SLACK
        (600 s) of overrun the bound is DRAIN_SLACK."""
        for over, fits, late in ((2.0, 2, 3), (300.0, 300, 301), (900.0, 600, 601)):
            with self.subTest(over=over):
                self.n = 0
                suite = self.running("suite", NOW - 1600 - over)
                drain = self.drain()  # due at NOW - 300, after the suite started
                short, long = (self.job("light", f"q {s}", NOW - 300) for s in (fits, late))
                history = [self.ran("suite", 1600), self.ran(f"q {fits}", fits), self.ran(f"q {late}", late)]
                got, _ = self.tick([*history, suite, drain, short, long])
                self.assertIn(short["id"], got)
                self.assertNotIn(long["id"], got)

    def test_the_incident_replays(self) -> None:
        """A3: 2026-12-30 11:39:19 (T0), tick by tick (2 s), each job running as long as the store says it
        did: the suite b5c85d (2 slots, one run of 714 s, started T0 - 715, ended T0 + 27), Detent's drain
        54dbd6 (built, due since T0 - 242, 34 s), the gate 383563 (2 slots, one run of 587 s; quiet stopped
        it at 902 s), the merge suite f4e8f5 (one run of 127 s; 66 s) and a 15-minute job no run measured.
        The drain takes its hold at the first tick after the suite ends, T0 + 28; no light slot waits on
        backfill. With the flat slack the gate started at T0 and the drain waited to T0 + 902."""
        took = {"suite": 742.0, "gate": 902.0, "merge": 66.0, "new": 181.0, "bench": 34.0}
        suite = self.running("suite", NOW - 715, minutes=30)
        suite["spec"]["cpus"] = 4
        drain = self.job("strict", "bench", NOW - 1442, minutes=10, camp="d")
        drain["spec"]["build"] = "prepare"
        drain["state"] = {"state": "running", "phase": "built", "claimed": NOW - 1290}
        drain["state"]["build"] = {"started": NOW - 1289, "ended": NOW - 940, "exit": 0}
        gate = self.job("light", "gate", NOW - 1863, minutes=15, camp="x")
        gate["spec"].update(cpus=3, priority=-1)
        merge = self.job("light", "merge", NOW - 79)
        new = self.job("light", "new", NOW - 59, minutes=15)
        history = [self.ran("suite", 714), self.ran("gate", 587), self.ran("merge", 127)]
        jobs = [suite, drain, gate, merge, new]
        admitted = 0.0
        behind_backfill = 0.0  # free light slot-seconds a due drain kept idle behind backfill
        turn: dict[str, Any] = {}
        for step in range(600):
            now = NOW + 2 * step
            for j in jobs:
                st = j["state"]
                if st["state"] == "running" and st.get("started") and st["started"] + took[j["spec"]["cmd"]] <= now:
                    j["state"] = {**st, "state": "done", "ended": st["started"] + took[j["spec"]["cmd"]], "exit": 0}
            why: dict[str, Any] = {}
            start, _, turn = self.module.plan([*history, *jobs], now, turn, why=why)
            cause = self.module.idle_cause(why)
            behind_backfill += 2 * cause["free"] if cause.get("cause") == "backfill" else 0
            for j in start:
                record = next(x for x in jobs if x["id"] == j["id"])
                if j["id"] == drain["id"]:
                    admitted = admitted or now
                    record["state"] = {**j["state"], "admitted": now, "started": now}
                else:
                    record["state"] = {**j["state"], "state": "running", "claimed": now, "started": now}
            if all(j["state"]["state"] == "done" for j in jobs):
                break
        self.assertEqual(admitted - NOW, 28.0)
        self.assertEqual(behind_backfill, 0.0)
        self.assertEqual({j["state"]["state"] for j in jobs}, {"done"})  # the light work runs after the drain

    # -- A2: what keeps the slots idle

    def cause(self, jobs: list[Any], holds: list[Any] | None = None, **kw: Any) -> Any:
        return self.module.idle_cause(self.tick(jobs, holds)[1], **kw)

    def test_a_due_drain_waits_on_light_work_running_as_it_fell_due(self) -> None:
        """A2: the suite runs since before the drain fell due (NOW - 300) and is expected to end at NOW +
        1000; a 30-minute job no run measured stays queued. Seven of eight slots are idle behind the suite."""
        suite = self.running("suite", NOW - 600)
        drain, late = self.drain(), self.job("light", "late", NOW - 200)
        got, why = self.tick([self.ran("suite", 1600), suite, drain, late])
        self.assertNotIn(late["id"], got)
        self.assertEqual(why["kept"], {"drain": 1})
        want = {"cause": "light", "drain": drain["id"], "on": suite["id"], "until": NOW + 1000}
        self.assertEqual(self.module.idle_cause(why), {**want, "free": 7, "slots": 8, "waiting": 1, "since": NOW - 300})

    def test_a_due_drain_waits_on_backfill(self) -> None:
        """A2: the work the drain fell due behind has ended; a backfill job started since (NOW - 50, expected
        to end at NOW + 50) is what it waits on."""
        fill = self.running("fill", NOW - 50)
        drain, late = self.drain(), self.job("light", "late", NOW - 200)
        cause = self.cause([self.ran("fill", 100), fill, drain, late])
        self.assertEqual((cause["cause"], cause["on"], cause["until"]), ("backfill", fill["id"], NOW + 50))

    def test_a_due_drain_waits_on_its_own_build(self) -> None:
        """A2: the due drain builds (light work, 100 s measured, 10 s in): the slots wait for its build."""
        drain = self.drain(state="running", phase="build", claimed=NOW - 10, build={"started": NOW - 10})
        drain["spec"]["build"] = "make"
        built = self.drain(NOW - DAY, state="done", phase="run", started=NOW - DAY + 100, ended=NOW - DAY + 110)
        built["spec"]["build"] = "make"
        built["state"]["build"] = {"started": NOW - DAY, "ended": NOW - DAY + 100, "exit": 0}
        cause = self.cause([built, drain, self.job("light", "late", NOW - 200)])
        self.assertEqual((cause["cause"], cause["on"], cause["until"]), ("build", drain["id"], NOW + 90))

    def test_a_due_drain_waits_on_an_outside_hold(self) -> None:
        """A2: nothing of the worker's runs; another session's light hold, granted before the drain fell
        due, ends by NOW + 1000, and the queued 30-minute job would run past it."""
        drain, late = self.drain(), self.job("light", "late", NOW - 200)
        hold = {"name": "xapiand-repro", "start": NOW - 900, "until": NOW + 1000}
        cause = self.cause([drain, late], [hold])
        self.assertEqual((cause["cause"], cause["on"], cause["until"]), ("outside", "xapiand-repro", NOW + 1000))
        self.assertEqual((cause["free"], cause["waiting"], cause["drain"]), (8, 1, drain["id"]))

    def test_a_drain_that_holds_the_machine_and_quiets_reason(self) -> None:
        """A2: an admitted drain keeps every light job out (4 slots beside a heavy job); while quiet keeps
        its request waiting, the cause is quiet's own reason."""
        drain = self.drain(state="running", phase="run", claimed=NOW - 5, admitted=NOW - 5, started=NOW - 5)
        jobs = [drain, self.job("light", "late", NOW - 200)]
        want = {"free": 4, "slots": 4, "waiting": 1, "drain": drain["id"], "until": 0.0}
        self.assertEqual(self.cause(jobs), {**want, "cause": "drain", "on": drain["id"]})
        asked: list[str] = []

        def quiet_why(jid: str) -> str:
            asked.append(jid)
            return "behind 1 light hold"

        said = self.cause(jobs, quiet_why=quiet_why)
        self.assertEqual(said, {**want, "cause": "quiet", "on": "behind 1 light hold"})
        self.assertEqual(asked, [drain["id"]])

    def test_a_drain_not_yet_due_bounds_new_work(self) -> None:
        """A2: the drain falls due at NOW + 600; a job submitted after it, expected to run 30 minutes, would
        run past its due and the running work's end (NOW + 100)."""
        drain = self.drain(NOW - 600)
        late = self.job("light", "late", NOW - 200)
        cause = self.cause([self.ran("suite", 700), self.running("suite", NOW - 600), drain, late])
        self.assertEqual((cause["cause"], cause["drain"], cause["until"]), ("due", drain["id"], NOW + 600))

    def test_no_cause_when_no_drain_keeps_a_slot(self) -> None:
        """A2: light work that starts, a queue with no drain, and slots all in use name no cause."""
        fits = self.job("light", "fits", NOW - 200)
        jobs = [self.ran("suite", 1600), self.ran("fits", 100), self.running("suite", NOW - 600), self.drain(), fits]
        got, why = self.tick(jobs)
        self.assertIn(fits["id"], got)
        self.assertEqual(self.module.idle_cause(why), {})
        self.assertEqual(self.cause([self.job("light", "alone", NOW - 200)]), {})
        wide = self.running("wide", NOW - 600)
        wide["spec"]["cpus"] = 16
        got, why = self.tick([self.ran("wide", 1600), wide, self.drain(), self.job("light", "late", NOW - 200)])
        self.assertEqual((why["free"], why["kept"]), (0, {"slots": 1}))
        self.assertEqual(self.module.idle_cause(why), {})

    def test_the_log_gets_a_line_per_change(self) -> None:
        """A2: `note_idle` appends a stamped JSON line when the cause, the drain or what it waits on changes,
        again once IDLE_BEAT (60 s) old, and one line naming no cause when the slots are no longer kept."""
        m = self.module
        behind = {
            "cause": "backfill",
            "drain": "d1",
            "on": "j1",
            "until": NOW + 500,
            "free": 6,
            "slots": 8,
            "waiting": 9,
        }
        last = m.note_idle(behind, {}, NOW)
        self.assertEqual(last, {"at": NOW, "stamp": stamp(NOW), **behind})
        self.assertIs(m.note_idle({**behind, "free": 5}, last, NOW + 30), last)  # the same cause: no line
        beat = m.note_idle({**behind, "free": 5}, last, NOW + 60)
        self.assertEqual((beat["at"], beat["free"]), (NOW + 60, 5))
        other = m.note_idle({**behind, "on": "j2"}, beat, NOW + 70)
        clear = m.note_idle({}, other, NOW + 80)
        self.assertEqual(clear, {"at": NOW + 80, "stamp": stamp(NOW + 80)})
        self.assertIs(m.note_idle({}, clear, NOW + 500), clear)  # nothing follows a line with no cause
        lines = [json.loads(x) for x in (self.store / "idle.log").read_text().splitlines()]
        self.assertEqual(lines, [last, beat, other, clear])

    def test_status_reads_the_last_hour(self) -> None:
        """A2: a line stands until the next one, two IDLE_BEAT (120 s) at most, from SINCE on. `campaign
        status` (`health_lines` over `queue_health`) says the minutes and slot-minutes by cause."""
        m = self.module
        since = NOW - 3600
        lines = [
            {"at": since - 100, "cause": "light", "free": 2},  # stands to since + 20: 20 s of the hour
            {"at": since + 600, "cause": "backfill", "free": 6},
            {"at": since + 660, "cause": "backfill", "free": 6},
            {"at": since + 720, "cause": "backfill", "free": 5},  # its worker died: 120 s count
            {"at": since + 1800, "cause": "quiet", "on": "behind 1 light hold", "free": 4},
            {"at": since + 1830},
            {"at": NOW - 30, "cause": "drain", "free": 4},  # to now
        ]
        (self.store / "idle.log").write_text("".join(json.dumps(x) + "\n" for x in lines) + "not json\n")
        kept = m.idle_kept(since, NOW)
        want = {"light": [20 / 60, 40 / 60], "backfill": [4.0, 22.0], "quiet": [0.5, 2.0], "drain": [0.5, 2.0]}
        self.assertEqual(set(kept), set(want))
        for cause, (minutes, slots) in want.items():
            self.assertAlmostEqual(kept[cause][0], minutes)
            self.assertAlmostEqual(kept[cause][1], slots)
        said = m.health_lines(m.queue_health([], NOW))
        self.assertEqual(
            said[2],
            "a drain kept light slots idle, last hour: 4 min behind backfill (22 slot-minutes), "
            "0 min while quiet kept an admitted drain waiting (2 slot-minutes), "
            "0 min while a drain held the machine (2 slot-minutes), "
            f"0 min behind light work running as a drain fell due (1 slot-minutes): {self.store / 'idle.log'}",
        )
        (self.store / "idle.log").unlink()
        self.assertEqual(m.queue_health([], NOW)["kept"], {})
        self.assertFalse(any("kept light slots idle" in x for x in m.health_lines(m.queue_health([], NOW))))

    def test_a_corrupt_log_stops_neither_status_nor_the_worker(self) -> None:
        """F1: a line that is not a record is skipped, whoever reads it. Of three lines in the hour (bytes
        that are not UTF-8, a record whose free slots are "abc", a valid one) `campaign status` counts the
        valid one; a JSON line that is no object, a cause that is no string and a time that is none read
        the same. Past IDLE_SIZE `note_idle` cuts the file to its newest lines, half of IDLE_SIZE at most,
        from a whole line, corrupt lines and all, and appends."""
        m = self.module
        log = self.store / "idle.log"
        valid = {"at": NOW - 600, "cause": "backfill", "free": 6}
        bad = [
            b'{"at": 1799999000.0, "cause": "light", "free": 2, "on": "\xff\xfe"}',
            json.dumps({"at": NOW - 900, "cause": "build", "free": "abc"}).encode(),
            json.dumps(valid).encode(),
        ]
        log.write_bytes(b"\n".join(bad) + b"\n")
        self.assertEqual(m.idle_kept(NOW - 3600, NOW), {"backfill": [2.0, 12.0]})
        said = m.health_lines(m.queue_health([], NOW))
        want = f"a drain kept light slots idle, last hour: 2 min behind backfill (12 slot-minutes): {log}"
        self.assertEqual(said[2], want)
        more = [b"[1, 2]", b'"at"', b"7", b'{"at": "soon", "cause": "light"}', b'{"at": 1e999, "free": 1e999}']
        more += [json.dumps({"at": NOW - 800, "cause": ["light"], "free": 1}).encode(), b"[" * 100_000]
        log.write_bytes(b"\n".join([*more, *bad]) + b"\n")
        self.assertEqual(m.idle_kept(NOW - 3600, NOW), {"backfill": [2.0, 12.0]})
        # past IDLE_SIZE: the newest half, by bytes, from a whole line
        old = json.dumps({"at": NOW - 7200, "cause": "drain", "free": 4, "pad": "x" * 200}).encode()
        count = m.IDLE_SIZE // len(old) + 2
        log.write_bytes(b"\n".join([*[old] * count, *bad]) + b"\n")
        self.assertGreater(log.stat().st_size, m.IDLE_SIZE)
        line = m.note_idle({"cause": "drain", "drain": "d1", "on": "d1", "free": 4}, {}, NOW)
        kept = log.read_bytes().split(b"\n")
        self.assertLessEqual(log.stat().st_size, m.IDLE_SIZE // 2 + len(json.dumps(line)) + 1)
        self.assertGreater(log.stat().st_size, m.IDLE_SIZE // 2 - len(old))
        self.assertEqual(kept[0], old)  # no line cut in two
        self.assertEqual(kept[-5:], [*bad, json.dumps(line).encode(), b""])
        self.assertEqual(m.note_idle({"cause": "drain", "drain": "d1", "on": "d2"}, line, NOW + 1)["at"], NOW + 1)
        self.assertLess(log.stat().st_size, m.IDLE_SIZE // 2 + 1000)  # under IDLE_SIZE: appended, not cut again
        self.assertEqual(set(m.idle_kept(NOW - 3600, NOW + 60)), {"backfill", "drain"})


class WorkerWritesIdleLog(CampaignCase):
    """One real worker tick over a store: an admitted drain, quiet keeping its request waiting, and a
    queued light job."""

    def record(self, jid: str, level: str, **st: Any) -> Path:
        d = self.root / "jobs" / jid
        d.mkdir(parents=True)
        spec: dict[str, Any] = {"cmd": "true", "level": level, "minutes": 10, "repo": str(self.home), "cwd": ""}
        spec.update(campaign="", quest="", submitted=time.time() - 60, after=[], priority=1)
        (d / "spec.json").write_text(json.dumps(spec))
        (d / "state.json").write_text(json.dumps(st))
        (d / "heartbeat").touch()
        return d

    def test_a_tick_records_what_keeps_the_light_slots(self) -> None:
        """A2: the worker's tick appends the cause to idle.log in its store: the drain, quiet's reason from
        the request's marker, the free slots and the light jobs waiting."""
        now = time.time()
        drain = self.record(
            "261230-000000-aaaaaa", "exclusive", state="running", phase="run", claimed=now, admitted=now
        )
        self.record("261230-000001-bbbbbb", "light", state="queued")
        marker = self.root / "quiet" / f"job-{drain.name}.pending"
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(f"pid={os.getpid()}\nuntil={int(now) + 3600}\nlevel=strict\nwhy=behind 1 light hold\n")
        tick = self.root / "tick.py"
        tick.write_text(
            "import argparse, os, signal, sys\n"
            f"sys.path.insert(0, {str(harness.CAMPAIGN.parent)!r})\n"
            "from campaign_tool import todo, worker\n"
            "real = worker.plan\n"
            "def plan(*a, **kw):\n"
            "    os.kill(os.getpid(), signal.SIGTERM)  # the worker stops after this tick\n"
            "    return real(*a, **kw)\n"
            "worker.plan, worker.watch_calls, todo.lead_todo = plan, lambda: None, lambda *a: False\n"
            "sys.exit(worker.cmd_worker(argparse.Namespace(restart=False)))\n"
        )
        p = subprocess.run([sys.executable, str(tick)], env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        log = self.root / "jobs" / "idle.log"
        self.assertTrue(log.exists(), "the tick wrote no idle.log")
        lines = [json.loads(x) for x in log.read_text().splitlines()]
        self.assertEqual(len(lines), 1, lines)
        self.assertEqual(
            {k: lines[0][k] for k in ("cause", "drain", "on", "waiting")},
            {"cause": "quiet", "drain": drain.name, "on": "behind 1 light hold", "waiting": 1},
        )
        self.assertEqual(lines[0]["free"], lines[0]["slots"])
        self.assertAlmostEqual(lines[0]["at"], now, delta=30)


if __name__ == "__main__":
    unittest.main()
