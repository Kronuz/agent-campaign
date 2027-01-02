"""A slot whose git worktree registration is gone heals itself: prepare makes again a slot that is not a
work tree git knows (its `.git` naming a deleted admin dir, or another tree's), its stamp with it; a
registration a killed add left locked is replaced; a slow `git worktree add` is the runner at work,
never a dead runner for reap to kill mid-add; and prune leaves a slot's add in flight registered. The
lifecycle table is in the slot-heal journal."""

from __future__ import annotations

import inspect
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any
from unittest import mock

import harness  # first: it puts the tools' directory on sys.path
from harness import CampaignCase, campaign_module, write_job_state


class Heal(CampaignCase):
    BUILD = 'git rev-parse HEAD > out.txt && echo "$JOB_ID" >> built.txt'
    SUITE = 'echo "$JOB_ID" >> ran.txt && test "$(head -1 out.txt)" = "$JOB_COMMIT"'

    def setUp(self) -> None:
        super().setUp()
        self.c = self.git(self.home, "rev-parse", "HEAD")
        self.c2 = self.commit(self.home, {"app.py": "print(2)\n"}, "another")
        self.slot = self.root / "jobs" / "slots" / "s"
        self.module = campaign_module()

    def jobs_env(self) -> Any:
        return mock.patch.dict(os.environ, {"CAMPAIGN_JOBS": str(self.root / "jobs")})

    def run_in(self, commit: str, cmd: str, *args: str, slot: str = "s") -> str:
        r = self.run_cli(self.home, "job", "submit", "--slot", slot, "--commit", commit, *args, "--", cmd)
        jid = r.out.split()[0] if r.out.split() else ""
        self.assertTrue((self.root / "jobs" / jid / "spec.json").exists(), r.text)
        return jid

    def log(self, jid: str) -> str:
        path = self.root / "jobs" / jid / "a1" / "log"
        return path.read_text() if path.exists() else ""

    def wait(self, *ids: str) -> None:
        self.run_cli(self.home, "wait", *ids, "--timeout", "90", timeout=120)

    def admin(self, tree: Path) -> Path:
        """The admin dir TREE's `.git` names."""
        return Path((tree / ".git").read_text().strip().removeprefix("gitdir:").strip())

    def registered(self, repo: Path) -> list[Path]:
        """The work trees REPO's git lists, resolved."""
        listing = self.git(repo, "worktree", "list", "--porcelain")
        return [Path(m).resolve() for m in re.findall(r"^worktree (.+)$", listing, re.M)]

    def valid(self, tree: Path, commit: str) -> None:
        """TREE is a work tree git knows, at COMMIT, clean."""
        with self.jobs_env():
            self.assertEqual(self.module.unregistered(tree), "")
        self.assertEqual(self.git(tree, "rev-parse", "HEAD"), commit)
        self.assertEqual(self.git(tree, "status", "--porcelain", "--untracked-files=no"), "")

    def gated(self) -> tuple[str, Path, Path]:
        """A commit whose checkout writes `gated.txt` through a filter that touches INSIDE, then waits for
        GO: a `git worktree add` of it is held mid-checkout, with git's `locked` marker on."""
        go, inside = self.root / "go", self.root / "inside"
        smudge = f"touch {shlex.quote(str(inside))}; while [ ! -e {shlex.quote(str(go))} ]; do sleep 0.1; done; cat"
        self.git(self.home, "config", "filter.gate.smudge", f"sh -c {shlex.quote(smudge)}")
        self.git(self.home, "config", "filter.gate.clean", "cat")
        commit = self.commit(self.home, {".gitattributes": "gated.txt filter=gate\n", "gated.txt": "x\n"}, "gated")
        return commit, go, inside

    def killed_add(self, path: Path, commit: str, inside: Path) -> None:
        """A `git worktree add` of PATH at gated COMMIT killed mid-checkout (KILL: no cleanup)."""
        p = subprocess.Popen(
            ["git", "-C", str(self.home), "worktree", "add", "-q", "--detach", str(path), commit],
            env=self.env,
            start_new_session=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.wait_until(inside.exists)
        os.killpg(p.pid, signal.SIGKILL)
        p.wait()

    def test_a1_a_slot_whose_registration_is_gone_runs_its_next_job(self) -> None:
        """The 2026-12-02 shape: the slot keeps `.git`, its admin dir is gone (git's cleanup of a killed
        add deletes it first). The next job runs: prepare makes the slot again, its log saying why."""
        build = self.run_in(self.c, self.BUILD, "--sync")
        self.assertEqual(self.job(build)["state"], "done", self.log(build))
        admin = self.admin(self.slot)
        shutil.rmtree(admin)
        nxt = self.run_in(self.c2, self.BUILD, "--sync")
        s = self.job(nxt)
        self.assertEqual((s["state"], s.get("exit")), ("done", 0), s)
        self.assertIn(f"campaign: slot s made again: its .git names {admin}, which is gone\n", self.log(nxt))
        self.valid(self.slot, self.c2)
        self.assertIn(self.slot.resolve(), self.registered(self.home))
        again = self.run_in(self.c, f"{self.BUILD}; true again", "--sync")
        self.assertEqual(self.job(again)["state"], "done")
        self.assertNotIn("made again", self.log(again))

    def test_a1_a_slot_whose_admin_dir_names_another_tree_is_made_again(self) -> None:
        """The admin dir's name freed and taken by another work tree: the slot is made again, and that
        tree's HEAD and files stay as they were (git would check out there through the slot)."""
        build = self.run_in(self.c, self.BUILD, "--sync")
        self.assertEqual(self.job(build)["state"], "done")
        admin = self.admin(self.slot)
        shutil.rmtree(admin)
        other = self.root / "elsewhere" / "s"
        other.parent.mkdir()
        self.git(self.home, "worktree", "add", "-q", "--detach", str(other), self.c)
        self.assertEqual(self.admin(other), admin)
        nxt = self.run_in(self.c2, self.BUILD, "--sync")
        self.assertEqual(self.job(nxt)["state"], "done", self.log(nxt))
        self.assertIn(f"campaign: slot s made again: its .git names {admin}, the work tree at {other}", self.log(nxt))
        self.valid(self.slot, self.c2)
        self.valid(other, self.c)
        self.assertEqual((other / "app.py").read_text(), "print(1)\n")

    def test_a1_a_registration_a_killed_add_left_locked_is_replaced(self) -> None:
        """An add killed mid-checkout leaves its entry locked; the slot removed since (by hand or
        drop_slot), the next job's add replaces the entry instead of failing "missing but locked"."""
        commit, go, inside = self.gated()
        self.slot.parent.mkdir(parents=True)
        self.killed_add(self.slot, commit, inside)
        self.assertIn("locked", self.git(self.home, "worktree", "list", "--porcelain"))
        shutil.rmtree(self.slot)
        go.touch()
        nxt = self.run_in(commit, self.BUILD, "--sync")
        s = self.job(nxt)
        self.assertEqual((s["state"], s.get("exit")), ("done", 0), s)
        self.valid(self.slot, commit)
        self.assertNotIn("locked", self.git(self.home, "worktree", "list", "--porcelain"))

    def test_a1_a_kept_slot_whose_reset_fails_is_made_again(self) -> None:
        """An add killed mid-checkout (KILL only: no cleanup), the slot kept in place: `.git` and the
        admin dir are valid, but the dead add's leftovers fail the next reset. The next job makes the
        slot again by the heal's one path, its log naming the failed reset, and passes."""
        commit, go, inside = self.gated()
        self.slot.parent.mkdir(parents=True)
        self.killed_add(self.slot, commit, inside)
        go.touch()
        with self.jobs_env():
            self.assertEqual(self.module.unregistered(self.slot), "")
        nxt = self.run_in(self.c, self.BUILD, "--sync")
        s = self.job(nxt)
        self.assertEqual((s["state"], s.get("exit")), ("done", 0), s)
        self.assertIn(f"campaign: slot s made again: its reset to {self.c[:12]} failed: ", self.log(nxt))
        self.valid(self.slot, self.c)
        self.assertNotIn("locked", self.git(self.home, "worktree", "list", "--porcelain"))

    def test_a1_drop_slot_removes_a_registration_a_killed_add_left_locked(self) -> None:
        """drop_slot (landing, `job prune`, a quest's last job) removes a locked entry with the slot."""
        commit, _, inside = self.gated()
        self.slot.parent.mkdir(parents=True)
        self.killed_add(self.slot, commit, inside)
        with self.jobs_env():
            self.assertTrue(self.module.drop_slot(self.slot))
        self.assertFalse(self.slot.exists())
        self.assertNotIn(self.slot.resolve(), self.registered(self.home))

    def test_a1_drop_slot_leaves_a_held_slot_registered(self) -> None:
        """A slot whose lock a runner holds is neither removed nor unregistered, its stamp kept."""
        build = self.run_in(self.c, self.BUILD, "--sync")
        self.assertEqual(self.job(build)["state"], "done")
        with self.jobs_env():
            held = self.module.slot_lock_try(self.slot)
            self.assertIsNotNone(held)
            try:
                self.assertFalse(self.module.drop_slot(self.slot))
            finally:
                held.close()
        self.valid(self.slot, self.c)
        self.assertTrue(self.slot.with_name("s.commit").exists())

    def test_a1_a_slot_ref_whose_registration_is_gone_is_made_again(self) -> None:
        """A slot's `ref-X` whose admin dir is gone, its name then taken by another tree: the next job's
        ref is checked out afresh, and the other tree stays at its commit."""
        lib = self.repo("lib", {"lib.txt": "1\n"})
        l1 = self.git(lib, "rev-parse", "HEAD")
        l2 = self.commit(lib, {"lib.txt": "2\n"})
        ref = self.slot / "ref-X"
        build = self.run_in(
            self.c, f"cat $JOB_REF_X/lib.txt > lib.out; {self.BUILD}", "--sync", "--ref", f"X={lib}@{l1}"
        )
        self.assertEqual(self.job(build)["state"], "done", self.log(build))
        admin = self.admin(ref)
        shutil.rmtree(admin)
        other = self.root / "elsewhere" / "ref-X"
        other.parent.mkdir()
        self.git(lib, "worktree", "add", "-q", "--detach", str(other), l1)
        self.assertEqual(self.admin(other), admin)
        nxt = self.run_in(self.c, 'test "$(cat $JOB_REF_X/lib.txt)" = 2', "--sync", "--ref", f"X={lib}@{l2}")
        self.assertEqual(self.job(nxt)["state"], "done", self.log(nxt))
        self.valid(ref, l2)
        self.valid(other, l1)

    def test_a3_a_build_in_a_recreated_slot_guards_as_in_a_fresh_one(self) -> None:
        """B built at C, the slot's registration then gone: S --after B at C finds the slot made again,
        its stamp reset, and ends 125 without running its command, `job rerun S` in its log; the rerun
        rebuilds B and passes."""
        build = self.run_in(self.c, self.BUILD, "--sync")
        self.assertEqual(self.job(build)["state"], "done")
        shutil.rmtree(self.admin(self.slot))
        suite = self.run_in(self.c, self.SUITE, "--after", build, "--sync")
        s = self.job(suite)
        cause = f"slot moved: built at {self.c[:12]} by {build}; the slot holds no stamp of it"
        self.assertEqual((s["state"], s.get("exit")), ("failed", 125), self.log(suite))
        self.assertTrue(s["note"].startswith(cause), s["note"])
        log = self.log(suite)
        self.assertIn("campaign: slot s made again: its .git names", log)
        self.assertIn("campaign: slot s not stamped", log)
        self.assertIn(f"The command did not run: `campaign job rerun {suite}`", log)
        self.assertFalse((self.slot / "ran.txt").exists())
        self.assertFalse((self.root / "jobs" / suite / "a1" / "began").exists())
        r = self.run_cli(self.home, "job", "rerun", "--commit", self.c, suite)
        new = {old: jid for jid, old in re.findall(r"^(\S+?)(?: \(reused\))?: (\S+) at ", r.out, re.M)}
        self.assertEqual(sorted(new), sorted([build, suite]), r.text)
        self.wait(*new.values())
        self.assertEqual(self.job(new[suite])["state"], "done", self.log(new[suite]))

    def test_a2_a_slow_worktree_add_is_never_reaped(self) -> None:
        """A fresh slot's `git worktree add` held mid-checkout past STALE (the loaded host's strata and
        Detent adds): the runner beats while git works, so no reader reaps it; the job passes on its
        first attempt, the slot registered."""
        self.env["CAMPAIGN_STALE_SECONDS"] = "6"
        commit, go, inside = self.gated()
        jid = self.run_in(commit, self.BUILD)
        self.wait_until(inside.exists, timeout=60)
        held = time.time()
        while time.time() < held + 15:  # 2.5 STALEs: the worker reaps every tick
            st = self.job(jid)
            self.assertEqual((st.get("state"), st.get("attempt", 1)), ("running", 1), st)
            time.sleep(0.2)
        with self.jobs_env(), mock.patch.object(self.module.runner, "STALE", 6.0):
            self.module.reap()
        go.touch()
        self.wait(jid)
        st = self.job(jid)
        self.assertEqual((st["state"], st.get("exit"), st.get("attempt", 1)), ("done", 0, 1), st)
        self.valid(self.slot, commit)

    def test_a2_a_long_wait_for_the_slots_lock_leaves_the_add_its_beat(self) -> None:
        """The setup cap counts from the slot's lock: a runner that waited past the cap for the lock (a
        `--sync` job beside a holder) still beats through its slow add, so no reader reaps it."""
        self.env.update(CAMPAIGN_STALE_SECONDS="5", CAMPAIGN_SETUP_SECONDS="12")
        commit, go, inside = self.gated()
        with self.jobs_env():
            held = self.module.slot_lock_try(self.slot)
        self.assertIsNotNone(held)
        argv = [sys.executable, str(harness.CAMPAIGN), "job", "submit", "--sync", "--slot", "s", "--commit", commit]
        cli = subprocess.Popen(
            [*argv, "--", self.BUILD],
            cwd=self.home,
            env=self.env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(cli.kill)
        mine = lambda: [p.parent.name for p in (self.root / "jobs").glob("*/spec.json") if commit in p.read_text()]  # noqa: E731
        self.wait_until(lambda: bool(mine()) and self.job(mine()[0]).get("state") == "running", timeout=60)
        jid = mine()[0]

        def steady(seconds: float) -> None:  # the job stays on attempt 1 while readers reap
            end = time.time() + seconds
            while time.time() < end:
                with self.jobs_env(), mock.patch.object(self.module.runner, "STALE", 5.0):
                    self.module.reap()
                st = self.job(jid)
                self.assertEqual((st.get("state"), st.get("attempt", 1)), ("running", 1), st)
                time.sleep(0.3)

        steady(14)  # past the cap, waiting for the lock
        assert held is not None
        held.close()
        self.wait_until(inside.exists, timeout=60)
        steady(9)  # the add held past STALE, inside the cap
        go.touch()
        cli.wait(timeout=120)
        st = self.job(jid)
        self.assertEqual((st["state"], st.get("exit"), st.get("attempt", 1)), ("done", 0, 1), st)
        self.valid(self.slot, commit)

    def test_a2_a_prune_during_a_slots_add_leaves_it_registered(self) -> None:
        """Both prune call sites (worktree_remove's, after removing a job's checkout; checkout_refs') run
        while another runner's add of a slot is held mid-checkout: git's `locked` marker keeps the entry,
        and the job passes in its slot."""
        commit, go, inside = self.gated()
        jid = self.run_in(commit, self.BUILD)
        self.wait_until(inside.exists, timeout=60)
        self.assertTrue(self.job(jid).get("state") == "running")
        admin = self.admin(self.slot)
        self.assertTrue((admin / "locked").exists())
        gone = self.root / "gone"
        self.git(self.home, "worktree", "add", "-q", "--detach", str(gone), self.c)
        with self.jobs_env():
            self.module.worktree_remove(str(self.home), gone)
        self.assertNotIn(gone.resolve(), self.registered(self.home))
        self.git(self.home, "worktree", "prune")
        self.assertTrue(admin.is_dir())
        go.touch()
        self.wait(jid)
        st = self.job(jid)
        self.assertEqual((st["state"], st.get("exit")), ("done", 0), st)
        self.valid(self.slot, commit)
        self.assertEqual(self.admin(self.slot), admin)
        self.assertFalse((admin / "locked").exists())
        self.assertEqual(json.loads((self.root / "jobs" / jid / "state.json").read_text()).get("attempt", 1), 1)


class Polls(CampaignCase):
    """A poll through the harness reads a job whose state.json submit has not yet written as "not yet"."""

    def test_a1_a_poll_waits_for_a_job_whose_state_is_not_yet_written(self) -> None:
        job = self.root / "jobs" / "270101-000000-000000"
        job.mkdir(parents=True)
        (job / "spec.json").write_text("{}")
        writes = threading.Timer(1.0, lambda: write_job_state(job, {"state": "running"}))
        writes.start()
        self.addCleanup(writes.cancel)
        self.wait_until(lambda: self.job(job.name)["state"] == "running", timeout=10)

    def test_a1_a_poll_whose_error_persists_fails_naming_it(self) -> None:
        state = self.root / "jobs" / "270101-000000-000001" / "state.json"
        with self.assertRaises(self.failureException) as caught:
            self.wait_until(lambda: self.job(state.parent.name)["state"] == "running", timeout=1)
        self.assertIn("condition not reached in time: last error FileNotFoundError", str(caught.exception))
        self.assertIn(str(state), str(caught.exception))

    def test_a2_slot_heals_polls_have_no_local_try(self) -> None:
        """Heal's A2 tests poll a job through wait_until alone: none catches the poll's errors itself."""
        tests = [getattr(Heal, n) for n in dir(Heal) if n.startswith("test_a2_")]
        sources = [inspect.getsource(t) for t in tests]
        self.assertTrue(any("self.wait_until(lambda: bool(mine()) and self.job(mine()[0])" in s for s in sources))
        for test, source in zip(tests, sources):
            self.assertNotRegex(source, r"\btry:|\bexcept\b|suppress\(", test.__name__)
