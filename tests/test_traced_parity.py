"""A traced job ends exactly as an untraced one: the runner spawns `strace -DD ... -o FILE -- <the
untraced argv>`, so the command is the runner's own child and its tracer a process beside it. Each
row runs untraced, under a stand-in `-DD` tracer (any platform), and under the real strace where
Linux has one; the traced rows equal the untraced one in state, exit, note and log, and a trace was
written."""

from __future__ import annotations

import contextlib
import inspect
import json
import os
import re
import shutil
import signal
import sys
import time
from pathlib import Path
from typing import Any

from harness import CAMPAIGN_CODE, CampaignCase, alive, campaign_module

# Stand-in `strace`: with -D or -DD this process becomes the command and a grandchild, in its own
# process group (-DD), deaf to SIGTERM (-D implies -I4), is the tracer: it writes the -o file line by
# line and lingers while the command or a pid named in $STANDIN_FOLLOW lives. Without -D it is the
# command's parent and dies as the command did, as strace does.
STANDIN = f"""#!{sys.executable}
import json, os, signal, subprocess, sys, time
args = sys.argv[1:]
argv, out = args[args.index("--") + 1 :], args[args.index("-o") + 1]
if os.environ.get("STANDIN_ARGV"):
    with open(os.environ["STANDIN_ARGV"], "a") as fh:
        fh.write(json.dumps(args) + "\\n")
reads = [x for x in os.environ.get("STANDIN_READS", "").split(":") if x]


def alive(pid):
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def begin(fh, pid):
    fh.write(f'{{pid}} execve("{{argv[0]}}", [...], 0x0 /* env */) = 0\\n')
    for name in reads:
        fh.write(f'{{pid}} openat(AT_FDCWD, "{{name}}", O_RDONLY) = 3\\n')


def follow(fh, followed):
    named = os.environ.get("STANDIN_FOLLOW", "")
    while True:
        if named and os.path.exists(named):
            for pid in {{int(x) for x in open(named).read().split()}} - followed:
                followed.add(pid)
                fh.write(f"{{pid}} nanosleep(...) = 0\\n")
        for pid in [p for p in followed if not alive(p)]:
            followed.discard(pid)
            fh.write(f"{{pid}} +++ exited with 0 +++\\n")
        if not followed:
            return
        time.sleep(0.05)


if "-D" not in args and "-DD" not in args:
    with open(out, "w", buffering=1) as fh:
        begin(fh, os.getpid())
        code = subprocess.run(argv, check=False).returncode
        fh.write(f"{{os.getpid()}} +++ exited with {{code}} +++\\n")
        follow(fh, set())
    if code < 0:
        signal.signal(-code, signal.SIG_DFL)
        os.kill(os.getpid(), -code)
    sys.exit(code)
me = os.getpid()
r, w = os.pipe()
if os.fork() == 0:
    os.close(r)
    if os.fork() == 0:
        os.setpgid(0, 0)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        if os.environ.get("STANDIN_PID"):
            with open(os.environ["STANDIN_PID"], "w") as fh:
                fh.write(str(os.getpid()))
        fh = open(out, "w", buffering=1)
        begin(fh, me)
        os.close(w)
        follow(fh, {{me}})
        os._exit(0)
    os._exit(0)
os.close(w)
os.wait()
os.read(r, 1)
os.close(r)
os.execvp(argv[0], argv)
"""

# Runs $KEPT_TRACER in its own process (exec): the -o file gets a second name, FILE.kept, which the
# runner's unlink of FILE leaves, so a row sees the trace was written.
KEEPER = """#!/bin/sh
out= prev=
for a in "$@"; do [ "$prev" = -o ] && out=$a; prev=$a; done
if [ -n "$out" ] && [ "$out" != /dev/null ]; then : > "$out" && ln -f "$out" "$out.kept"; fi
exec "$KEPT_TRACER" "$@"
"""

CRASH = "python3 -c 'import os,signal;os.kill(os.getpid(),signal.SIGSEGV)'"
SEGV = r"^(the test crashed: SIGSEGV|bash: .*Segmentation fault.*)$"  # bash before 5.1 writes its own notice
SID = "python3 -c 'import os; print(os.getsid(0))'"  # the runner leads the job's session
Row = tuple[str, str, tuple[str, Any, str, str]]
# name, command, and the untraced row's literal: state, exit (None: the bash version decides), note and log patterns
ENDS: list[Row] = [
    ("clean", "true", ("done", 0, "", r"\A\Z")),
    ("exit 3", "exit 3", ("failed", 3, "", r"\A\Z")),
    ("exit 255", "exit 255", ("failed", 255, "", r"\A\Z")),
    ("stderr, then exit 1", "echo said >&2; exit 1", ("failed", 1, "", r"\Asaid\n\Z")),
    ("shell crash", "kill -SEGV $$", ("failed", -11, r"\Athe test crashed: SIGSEGV\Z", r"\A\Z")),
    ("child crash", CRASH, ("failed", None, SEGV, "")),
    ("compound child crash", f"cd . && {CRASH}", ("failed", None, SEGV, "")),
    (
        "crash, then more",
        f"{CRASH}; echo after; exit 1",
        ("failed", 1, "Segmentation fault", r"Segmentation fault.*\nafter\n\Z"),
    ),
    (
        "FAIL line, then crash",
        f"echo 'FAIL: test_x'; {CRASH}",
        ("failed", None, r"\AFAIL: test_x\Z", r"\AFAIL: test_x\n"),
    ),
    ("abort", "python3 -c 'import os;os.abort()'", ("failed", None, r"SIGABRT|Abort", "")),
]
PLACES: list[Row] = [
    ("self-kill, then more", "kill -TERM $$; sleep 1; echo survived", ("failed", -15, "", r"\A\Z")),
    ("syntax error", "echo a; fi", ("failed", 2, "", r"\Abash: -c: line \d+: syntax error near unexpected token `fi'")),
    ("subshell depth", "echo depth=$BASH_SUBSHELL", ("done", 0, "", r"\Adepth=0\n\Z")),
    ("the command's parent", f'[ "$PPID" = "$({SID})" ] && echo runner', ("done", 0, "", r"\Arunner\n\Z")),
]
# leaves a process without the job's mark in a session of its own, names it in $FOLLOW_FILE, exits 7
DETACH = (
    "env $(compgen -e | grep '^CAMPAIGN_JOB_' | sed 's/^/-u /') python3 -c "
    '\'import os, sys, time; os.setsid(); open(sys.argv[1] + ".tmp", "w").write(str(os.getpid())); '
    'os.rename(sys.argv[1] + ".tmp", sys.argv[1]); [os.close(f) for f in (0, 1, 2)]; time.sleep(60)\' '
    '"$FOLLOW_FILE" & while [ ! -s "$FOLLOW_FILE" ]; do sleep 0.1; done; exit 7'
)


def masked(text: str) -> str:
    """TEXT with the pid a shell's notice names masked: two runs of one command differ only there."""
    return re.sub(r"(line \d+: ) *\d+ ", r"\1PID ", text)  # bash right-aligns the pid: its width varies


def real_strace() -> str:
    return (shutil.which("strace") or "") if sys.platform.startswith("linux") else ""


def kill_quietly(pid: int) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.kill(pid, signal.SIGKILL)


class Traced(CampaignCase):
    """Jobs run untraced, under the stand-in `-DD` tracer and under the real strace (Linux)."""

    def setUp(self) -> None:
        super().setUp()
        self.standin = self.root / "bin" / "standin-strace"
        self.standin.write_text(STANDIN)
        self.keeper = self.root / "bin" / "kept-strace"
        self.keeper.write_text(KEEPER)
        for path in (self.standin, self.keeper):
            path.chmod(0o755)
        self.tool = campaign_module()

    def tracers(self) -> dict[str, str]:
        found = {"untraced": "", "stand-in": str(self.standin)}
        if real_strace():
            found["strace"] = real_strace()
        return found

    def traced_job(self, cmd: str, strace: str, *flags: str) -> tuple[str, int, float]:
        """CMD run as a job under STRACE ("" untraced): its id, its trace's size (-1: none), seconds."""
        self.env.update(CAMPAIGN_STRACE=str(self.keeper) if strace else "", KEPT_TRACER=strace)
        began = time.time()
        r = self.run_cli(self.home, "job", "submit", "--sync", "--force", *flags, "--", cmd, timeout=180)
        took = time.time() - began
        jid = r.out.split()[0]
        kept = self.root / "jobs" / jid / "a1" / "strace.kept"
        return jid, kept.stat().st_size if kept.exists() else -1, took

    def ending(self, jid: str) -> tuple[Any, ...]:
        """How job JID ended: (state, exit, note, fails-without note, log), pids masked."""
        st, log = self.job(jid), self.root / "jobs" / jid / "a1" / "log"
        shown = self.tool.fails_without_shown(st.get("exit"), log)
        return st.get("state"), st.get("exit"), masked(st.get("note") or ""), masked(shown), masked(log.read_text())


class Parity(Traced):
    """A1: the parity table. Each traced row equals the untraced row, which equals its literal."""

    def table(self, rows: list[Row]) -> None:
        for name, cmd, (state, code, note, log) in rows:
            seen = {}
            for tracer, strace in self.tracers().items():
                jid, size, _ = self.traced_job(cmd, strace, "--level", "none", "--minutes", "1")
                seen[tracer] = (self.ending(jid), size)
            plain = seen["untraced"][0]
            with self.subTest(row=name, tracer="untraced"):
                self.assertEqual(plain[0], state, plain)
                if code is not None:
                    self.assertEqual(plain[1], code, plain)
                if note:
                    self.assertRegex(plain[3], note, plain)
                if log:
                    self.assertRegex(plain[4], log, plain)
            for tracer, (got, size) in seen.items():
                if tracer != "untraced":
                    with self.subTest(row=name, tracer=tracer):
                        self.assertEqual(got, plain, f"{name}: traced by {tracer}, it ends otherwise")
                        self.assertGreater(size, 0, f"{name}: {tracer} wrote no trace")

    def test_a1_a_traced_job_ends_as_an_untraced_one(self) -> None:
        self.table(ENDS)

    def test_a1_a_traced_command_has_the_untraced_one_s_place(self) -> None:
        self.table(PLACES)

    def test_a1_a_tracer_left_following_a_detached_process_ends_beside_its_job(self) -> None:
        """The command detaches a process without the job's mark; the tracer follows it. The job keeps its
        exit and ends within 10 s of the untraced one; the detached process lives on; the tracer is gone."""
        follow, tracer = self.root / "follow", self.root / "tracer"
        self.env.update(STANDIN_FOLLOW=str(follow), STANDIN_PID=str(tracer), FOLLOW_FILE=str(follow))
        took: dict[str, float] = {}
        for name, strace in self.tracers().items():
            follow.unlink(missing_ok=True)
            tracer.unlink(missing_ok=True)
            jid, _, took[name] = self.traced_job(DETACH, strace, "--level", "none", "--minutes", "1")
            pid = int(follow.read_text())
            self.addCleanup(kill_quietly, pid)
            with self.subTest(tracer=name):
                self.assertEqual(self.ending(jid)[:2], ("failed", 7), self.ending(jid))
                self.assertLess(took[name], took["untraced"] + 10, took)
                self.assertTrue(alive(pid), "the detached process died with the job")
                if tracer.exists():
                    self.assertFalse(alive(int(tracer.read_text())), "the tracer outlived its job")
            kill_quietly(pid)


class Deletions(Traced):
    """A2: no wrapper sits between the runner and the command, and a traced job's read set is whole."""

    def test_a2_no_reader_of_the_wrapper_mechanisms_is_left(self) -> None:
        for name in ("TRACED", "traced_script", "unnoticed", "idle_tracer"):
            with self.assertRaises(AttributeError, msg=name):
                getattr(self.tool, name)
        self.assertNotIn("ended", inspect.signature(self.tool.attend).parameters)
        code = "\n".join(p.read_text() for p in sorted(Path(CAMPAIGN_CODE).glob("*.py")))
        for pattern in (r"/ \"ended\"", r"JOB_DIR/ended", r"\bTRACED\b", r"\bunnoticed\b", r"\bidle_tracer\b"):
            self.assertIsNone(re.search(pattern, code), pattern)

    def test_a2_the_tracer_runs_beside_the_untraced_argv(self) -> None:
        argv = self.root / "argv"
        self.env["STANDIN_ARGV"] = str(argv)
        jid, size, _ = self.traced_job("true", str(self.standin), "--level", "none")
        self.assertEqual(self.job(jid).get("state"), "done", self.job(jid))
        self.assertGreater(size, 0)
        args = json.loads(argv.read_text().splitlines()[-1])
        self.assertEqual(args[0], "-DD", args)
        self.assertEqual(args[args.index("--") + 1 :], ["bash", "-c", 'date +%s > "$JOB_DIR/began"\ntrue'])

    def test_a2_a_traced_job_s_read_set_is_whole(self) -> None:
        """The trace is read after `sweep`, whose wait covers the tracer: the read set is complete and
        names what the command read, under the stand-in and under the real strace, quiet's hold too."""
        self.env["STANDIN_READS"] = "app.py:lib/util.py"
        for name, strace in self.tracers().items():
            if not strace:
                continue
            for level in ("none", "light"):
                with self.subTest(tracer=name, level=level):
                    jid, size, _ = self.traced_job("cat app.py lib/util.py > /dev/null", strace, "--level", level)
                    self.assertEqual(self.job(jid).get("state"), "done", self.job(jid))
                    self.assertGreater(size, 0)
                    reads = json.loads((self.root / "jobs" / jid / "reads.json").read_text())
                    self.assertEqual((reads["complete"], reads["why"]), (True, []), reads)
                    self.assertLessEqual({"**", "app.py", "lib/util.py"}, set(reads["reads"]), reads)
