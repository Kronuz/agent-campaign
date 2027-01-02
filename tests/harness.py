"""Shared fixtures for the campaign tests: throwaway repositories, a private job queue and quiet."""

from __future__ import annotations

import contextlib
import importlib.util
import itertools
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

SKILL = Path(__file__).resolve().parent.parent
CAMPAIGN = SKILL / "scripts" / "campaign.py"
CAMPAIGN_CODE = SKILL / "scripts" / "campaign_tool"  # the package the command imports
QUIET = SKILL / "scripts" / "quiet.py"
sys.path.insert(0, str(SKILL / "scripts"))  # the tools import report, so loading one in a test needs it
FAILS = "echo 'FAIL: the test'; exit 1"  # a --fails-without command whose test ran and failed


APART = os.environ.get("CAMPAIGN_TEST_RECORDS") == "apart"  # A1: every test with the records off the code's main
TWO = "a second campaign `init` in the code's main checkout: two campaigns in its `.campaign`"
ONLY = "a `.campaign/`-only commit on the code branch: apart it is in the records'"
ON_MAIN = {  # tests of the records-on-main shape itself, skipped apart: test id prefix -> why
    "test_meta_off_main.Migrate": "moves records from main: its own setup",
    "test_meta_off_main.RecordsApart": "moves records from main: its own setup",
    "test_landing.Integration.test_push_records_only_a_landing_origin_took": "merges campaign-only commits on main",
    "test_messages.SharedHome.": TWO,
    "test_messages.SharedHomeMessages.": TWO,
    "test_evidence.Askers.test_another_campaign_s_job_is_held_by_its_named_round": TWO,
    "test_evidence.Askers.test_a_long_lived_reader_sees_another_campaign_s_quest_land": TWO,
    "test_superseded_cancel.Superseded.test_each_job_is_judged_by_its_own_campaigns_record": TWO,
    "test_raced_twins.Reuse.test_a1_job_rerun_moved_to_campaign_only_commit_reruns": ONLY,
    "test_raced_twins.Reuse.test_a1_the_same_shape_at_its_builds_code_reruns_too": ONLY,
    "test_slot_commit.Stamp.test_a2_a_campaign_only_commit_is_the_same_code": ONLY,
    "test_evidence.Evidence.test_campaign_metadata_commits_keep_the_evidence": ONLY,
    "test_quest_prs.QuestPRs.test_land_refuses_without_landed_when_the_push_fails": "main carries records ahead of"
    " origin: apart the code's main has nothing to push, so its refused push never happens",
}


def failing(test: str) -> str:
    """TEST, a shell check, printing the FAIL line a --fails-without job counts when it fails."""
    return f"{test} || {{ echo {shlex.quote('FAIL: ' + test)}; exit 1; }}"


def failed_job(
    root: Path, spec: dict[str, Any], state: dict[str, Any], log: str = "FAIL: the test\n"
) -> dict[str, Any]:
    """A job record whose last attempt's log under ROOT holds LOG, as the evidence readers take it."""
    jdir = root / "j"
    (jdir / f"a{state.get('attempt', 1)}").mkdir(parents=True, exist_ok=True)
    (jdir / f"a{state.get('attempt', 1)}" / "log").write_text(log)
    return {"id": "j", "dir": jdir, "spec": spec, "state": state}


def scratch() -> str | None:
    """Where tests make their temporary directories: $CAMPAIGN_TEST_TMP, created on first use."""
    base = os.environ.get("CAMPAIGN_TEST_TMP")
    if base:
        Path(base).mkdir(parents=True, exist_ok=True)
    return base


def script_module(path: Path) -> ModuleType:
    """A tool script loaded as a module, for tests of its functions."""
    spec = importlib.util.spec_from_file_location(path.stem.replace("-", "_") + "_module", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_loads = itertools.count()


class Tool(ModuleType):
    """The campaign tool as tests read it: any of its modules' names (`tool.all_jobs`), or a module
    (`tool.jobs`). Setting a name here reaches no code, so it raises: a patch names the module whose
    code reads it (`mock.patch.object(tool.jobs, "read_json", ...)`)."""

    def __init__(self, package: ModuleType) -> None:
        super().__init__(package.__name__, package.__doc__)
        prefix = package.__name__ + "."
        found = [m for n, m in sys.modules.items() if n.startswith(prefix)]
        object.__setattr__(self, "_package", package)
        object.__setattr__(self, "_modules", sorted(found, key=lambda m: m.__name__))

    def _binding(self, name: str) -> list[ModuleType]:
        modules: list[ModuleType] = object.__getattribute__(self, "_modules")
        return [m for m in modules if name in vars(m)]

    def __getattr__(self, name: str) -> Any:
        package: ModuleType = object.__getattribute__(self, "_package")
        if name in vars(package):
            return vars(package)[name]
        values = {id(vars(m)[name]): vars(m)[name] for m in self._binding(name)}
        if len(values) != 1:
            raise AttributeError(f"{package.__name__} has {'no' if not values else 'more than one'} {name}")
        return next(iter(values.values()))

    def __setattr__(self, name: str, value: Any) -> None:
        readers = ", ".join(m.__name__.rpartition(".")[2] for m in self._binding(name))
        raise AttributeError(f"set {name} in the module whose code reads it ({readers}), not in the package")

    def __delattr__(self, name: str) -> None:
        self.__setattr__(name, None)


def tool_module(path: Path) -> ModuleType:
    """The campaign tool at PATH loaded afresh, its modules under a name of their own: the package, or
    an older revision's single campaign_tool.py."""
    if path.is_file():
        return script_module(path)
    name = f"{path.name}_{next(_loads)}"
    spec = importlib.util.spec_from_file_location(name, path / "__init__.py", submodule_search_locations=[str(path)])
    assert spec is not None and spec.loader is not None
    package = importlib.util.module_from_spec(spec)
    sys.modules[name] = package
    spec.loader.exec_module(package)
    return Tool(package)


def campaign_module() -> ModuleType:
    """The campaign tool loaded afresh, for tests of its functions."""
    return tool_module(CAMPAIGN_CODE)


def write_job_state(job: Path, state: dict[str, Any] | str, in_place: bool = False) -> None:
    """Writes job directory JOB's state.json as the tool does, by rename, so a live worker never reads
    it half-written: STATE as JSON, or a str as it is (a corrupt record). IN_PLACE keeps its inode, for
    a reader that must notice an in-place edit. The one way a test writes a job's state."""
    from campaign_tool.core import atomic_write  # noqa: PLC0415  # the tool's own, once a test writes

    text = state if isinstance(state, str) else json.dumps(state)
    if in_place:
        (job / "state.json").write_text(text)
    else:
        atomic_write(job / "state.json", text)


def alone(test: Callable[..., None]) -> Callable[..., None]:
    """Marks a test that loads the whole machine or times it: run.py runs it with nothing beside it."""
    test.__dict__["alone"] = True
    return test


def session_members(sids: set[int]) -> list[int]:
    """Live processes in any of these sessions (portable: macOS ps has no session column)."""
    found: list[int] = []
    for token in subprocess.run(["ps", "-A", "-o", "pid="], capture_output=True, text=True).stdout.split():
        with contextlib.suppress(ProcessLookupError, PermissionError):
            if int(token) != os.getpid() and os.getsid(int(token)) in sids:
                found.append(int(token))
    return found


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class Result:
    def __init__(self, p: subprocess.CompletedProcess[str]) -> None:
        self.code = p.returncode
        self.out = p.stdout
        self.err = p.stderr

    @property
    def text(self) -> str:
        return self.out + self.err


class CampaignCase(unittest.TestCase):
    """Each test gets its own directory, repository, job queue and quiet state."""

    root: Path
    home: Path
    env: dict[str, str]
    keep_criteria = False  # a test of criteria keeps the quest template's
    records: Path  # the records' checkout: the code's (self.home) on main, ../app-campaign apart

    def setUp(self) -> None:
        why = next((w for t, w in ON_MAIN.items() if self.id().startswith(t)), "") if APART else ""
        if why:
            self.skipTest(f"records on main: {why}")
        self.root = Path(tempfile.mkdtemp(dir=scratch())).resolve()
        self.env = dict(os.environ)
        for key in (
            "CAMPAIGN_HOME",
            "CAMPAIGN_NO_COMMIT",
            "CAMPAIGN_MAIN",
            "CAMPAIGN_FINGERPRINT",
            "CMUX_WORKSPACE_ID",
            "CMUX_SURFACE_ID",
            "CAMPAIGN_GIT",
            "CMAKE_BUILD_PARALLEL_LEVEL",  # a job's own light-hold settings
            "CTEST_PARALLEL_LEVEL",
            "CTEST_OUTPUT_ON_FAILURE",
            "CMAKE_GENERATOR",
        ):
            self.env.pop(key, None)
        for key in [k for k in self.env if re.match(r"GIT_CONFIG_(COUNT|KEY_|VALUE_)", k)]:
            del self.env[key]  # the running job's mirror rewrites
        self.env["PATH"] = ":".join(d for d in self.env["PATH"].split(":") if not d.endswith("/git-mirrors/bin"))
        self.env.update(
            CAMPAIGN_JOBS=str(self.root / "jobs"),
            QUIET_DIR=str(self.root / "quiet"),
            CAMPAIGN_WORKER_TICK="0.2",
            CAMPAIGN_WAIT_TICK="0.2",
            CAMPAIGN_HEARTBEAT_SECONDS="0.5",
            CAMPAIGN_STALE_SECONDS="10",
            QUIET_POLL="0.2",
            QUIET_LOAD_WAIT="0",
            QUIET_MAX_LOAD="1000",
            QUIET_DISK_MIN_GB="0",
            QUIET_MIN_MEM_GB="0",  # a CI runner has less free memory than the default floor
            QUIET_LIGHT_SLOTS="4",
            CAMPAIGN_LIGHT_JOBS="4",
            CAMPAIGN_AUTO_PRUNE="0",  # a test that wants the worker's daily prune turns it on
            CAMPAIGN_EVIDENCE_HOLD="0",  # evidence queues at every State; test_evidence_once's Hold holds it
            CAMPAIGN_DISK_WARN_GB="0",
            CAMPAIGN_CI_SECONDS="0",  # a gh stub's new answer counts at once; the CI cache's test sets it
            GIT_AUTHOR_NAME="Test",
            GIT_AUTHOR_EMAIL="test@example.com",
            GIT_COMMITTER_NAME="Test",
            GIT_COMMITTER_EMAIL="test@example.com",
        )
        self.env["CAMPAIGN_CODEX_LOGS"] = str(self.root / "codex")
        self.env["CAMPAIGN_COPILOT_LOGS"] = str(self.root / "copilot")
        self.env["CAMPAIGN_CLAUDE_LOGS"] = str(self.root / "claude")
        self.env["PATH"] = f"{self.root / 'bin'}:{self.env['PATH']}"
        (self.root / "bin").mkdir()
        cmux = self.root / "bin" / "cmux"  # no test reaches the real cmux: this stub refuses unless asked
        cmux.write_text(
            "#!/bin/sh\n"
            '[ -n "$CAMPAIGN_TEST_CMUX" ] && exit 0\n'
            f'echo "$*" >> "{self.root / "cmux-refused"}"\n'
            'echo "real cmux reached from a test" >&2\n'
            "exit 97\n"
        )
        cmux.chmod(0o755)
        (self.root / "bin" / "quiet").symlink_to(QUIET)  # this checkout's quiet, not the installed one
        self.home = self.repo("app", {"app.py": "print(1)\n", "lib/util.py": "X = 1\n", "README.md": "app\n"})
        self.ok(self.home, "init", "--name", "demo")
        self.ok(self.home, "config", "suite=python3 app.py")
        self.records = self.home
        if APART:
            self.apart()

    def tearDown(self) -> None:
        refused = self.root / "cmux-refused"
        self.addCleanup(self.assertFalse, refused.exists(), "real cmux reached from a test")
        sids = set()
        for d in (self.root / "jobs").glob("*/state.json"):
            try:
                state = json.loads(d.read_text())
            except ValueError:
                continue
            if state.get("sid"):
                sids.add(int(state["sid"]))
        for pid in session_members(sids):
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(pid, signal.SIGKILL)
        subprocess.run(["pkill", "-f", str(self.root)], capture_output=True)
        with contextlib.suppress(FileNotFoundError, ValueError, ProcessLookupError):
            os.kill(int((self.root / "jobs" / ".worker" / "pid").read_text()), signal.SIGKILL)
        if os.environ.get("CAMPAIGN_TEST_KEEP"):
            return
        for _ in range(50):  # a dying worker or runner may still be writing
            try:
                shutil.rmtree(self.root)
                return
            except FileNotFoundError:
                return
            except OSError:
                time.sleep(0.2)
        shutil.rmtree(self.root)

    def apart(self) -> None:
        """Moves the records to ../app-campaign with `campaign migrate`, as a real campaign's are: no code
        checkout holds a `.campaign`, and a test names a record through `records`, `journal_of` or `records_of`."""
        self.ok(self.home, "migrate")
        self.records = self.root / "app-campaign"
        origin = self.root / "app-campaign.git"  # a moved campaign's records home has its own origin
        self.git(self.root, "init", "-q", "--bare", "-b", "main", str(origin))
        self.git(self.records, "remote", "add", "origin", str(origin))
        self.git(self.records, "push", "-q", "origin", "main")

    def records_git(self, home: Path) -> Path:
        """The git directory holding the machine files (mail, locks, caches) of HOME's campaign: its records'."""
        return (self.records if home == self.home else home) / ".git"

    def records_origin(self, url: Path) -> None:
        """Points the records' origin at URL: the home's, or apart the records home's (it has one already)."""
        self.git(self.records, "remote", "set-url" if self.records != self.home else "add", "origin", str(url))

    def code_head(self, repo: Path, ref: str = "main") -> str:
        """REF's newest commit changing code, past the records' commits on it (on main) or none (apart)."""
        return self.git(repo, "log", "-1", "--first-parent", "--format=%H", ref, "--", ".", ":(exclude).campaign")

    def journal_of(self, pid: str, campaign: str = "demo") -> Path:
        """Quest PID's journal in the worktree its state records for it (its own on main, its journal's apart
        and for a library quest); before its start, where that worktree will be."""
        record = json.loads((self.records / ".campaign" / campaign / "state.json").read_text())["quests"].get(pid, {})
        at = record.get("journal") or record.get("worktree") or f"../{self.records.name}-wt/{campaign}/{pid}"
        return Path(os.path.normpath(self.records / at)) / ".campaign" / campaign / "journal" / f"{pid}.md"

    def records_of(self, repo: Path, rel: str) -> Path:
        """The checkout that holds the record REL of REPO, the code's main checkout or a quest's worktree: apart,
        the records' main checkout or the quest's journal worktree; else REPO."""
        if not APART or rel.split("/", 1)[0] != ".campaign":
            return repo
        if repo == self.home:
            return self.records
        jwt = self.root / "app-campaign-wt" / repo.parent.name / repo.name
        # else REPO: test_campaigns writes a campaign file in a library's worktree, for its landing to refuse
        return jwt if repo.parent.parent == self.root / "app-wt" and jwt.is_dir() else repo

    def record_path(self, repo: Path, rel: str) -> Path:
        """The path of the record REL of REPO, in the checkout that holds it (`records_of`)."""
        return self.records_of(repo, rel) / rel

    # -- repositories

    def repo(self, name: str, files: dict[str, str]) -> Path:
        path = self.root / name
        path.mkdir()
        self.git(path, "init", "-q", "-b", "main")
        for rel, text in files.items():
            (path / rel).parent.mkdir(parents=True, exist_ok=True)
            (path / rel).write_text(text)
        self.git(path, "add", ".")
        self.git(path, "commit", "-q", "-m", "initial")
        return path

    def git(self, repo: Path, *args: str) -> str:
        p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, env=self.env)
        if p.returncode != 0:
            raise AssertionError(f"git {' '.join(args)}: {p.stderr}")
        return p.stdout.strip()

    def commit(self, repo: Path, files: dict[str, str], message: str = "change", after: float = 0.0) -> str:
        """Commits FILES. AFTER, a job's `submitted`: the commit is dated a whole second past it (at
        least now), as the tool compares commit times with submissions in whole seconds (`ran_at`)."""
        for rel, text in files.items():
            path = self.records_of(repo, rel) / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        held = [rel for rel in files if self.records_of(repo, rel) != repo]
        code = [rel for rel in files if rel not in held]
        env = self.env
        if after:  # both commits share the date, so the records never predate the code
            dated = f"@{max(int(time.time()), int(after) + 1)} +0000"
            self.env = {**env, "GIT_COMMITTER_DATE": dated, "GIT_AUTHOR_DATE": dated}
        try:
            head = ""
            if code or not held:  # the code first (an empty FILES commits what the test staged)
                self.git(repo, "add", *code)
                self.git(repo, "commit", "-q", "-m", message)
                head = self.git(repo, "rev-parse", "HEAD")
            if held:  # records apart: they commit in the records' checkout
                there = self.records_of(repo, held[0])
                self.git(there, "add", *held)
                self.git(there, "commit", "-q", "-m", message)
                head = head or self.git(there, "rev-parse", "HEAD")
        finally:
            self.env = env
        return head

    def submitted(self, jid: str) -> float:
        """When job JID was queued: its record's `submitted`."""
        return float(json.loads((self.root / "jobs" / jid / "spec.json").read_text())["submitted"])

    def queued_at(self, jid: str, t: float) -> None:
        """Dates job JID's submission at T: the test's clock for an event it cannot date itself (a
        landing's stamp is the tool's own now)."""
        spec = self.root / "jobs" / jid / "spec.json"
        tmp = spec.with_suffix(".tmp")
        tmp.write_text(json.dumps({**json.loads(spec.read_text()), "submitted": t}))
        os.replace(tmp, spec)

    def wt(self, name: str) -> Path:
        return self.root / "app-wt" / "demo" / name

    def code_wt(self, pid: str) -> Path:
        """Quest PID's code worktree as its state records it (a library quest's is its own repository's),
        else where the home's would be."""
        rel = self.quest(pid).get("worktree")
        return Path(os.path.normpath(self.records / rel)) if rel else self.wt(pid)

    # -- the tool

    def run_cli(self, cwd: Path, *args: str, timeout: float = 120) -> Result:
        p = subprocess.run(
            [sys.executable, str(CAMPAIGN), *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            env=self.env,
            timeout=timeout,
        )
        if args and args[0] == "new" and p.returncode == 0 and not self.keep_criteria:
            for where in {Path(cwd), self.records}:  # the records home, when a test moved them itself
                self.no_criteria(where, args[1])
        return Result(p)

    def ok(self, cwd: Path, *args: str, timeout: float = 120) -> Result:
        r = self.run_cli(cwd, *args, timeout=timeout)
        self.assertEqual(r.code, 0, f"campaign {' '.join(args)} failed:\n{r.text}")
        return r

    def fails(self, cwd: Path, *args: str, match: str = "") -> Result:
        r = self.run_cli(cwd, *args)
        self.assertNotEqual(r.code, 0, f"campaign {' '.join(args)} should fail:\n{r.text}")
        if match:
            self.assertIn(match, r.text)
        return r

    def state(self) -> dict[str, Any]:
        data: dict[str, Any] = json.loads((self.records / ".campaign/demo/state.json").read_text())
        return data

    def quest(self, pid: str) -> dict[str, Any]:
        result: dict[str, Any] = self.state()["quests"][pid]
        return result

    def job(self, jid: str) -> dict[str, Any]:
        jid = jid.split(maxsplit=1)[0]
        result: dict[str, Any] = json.loads((self.root / "jobs" / jid / "state.json").read_text())
        return result

    def submit(self, cwd: Path, *args: str) -> str:
        return self.ok(cwd, "job", "submit", *args).out.split()[0]

    def verified(self, pid: str) -> None:
        """Queues the quest's checks at its head and waits for them to pass. With the hold on, the
        contributor first ends its round: State ready for review set at the head."""
        if "CAMPAIGN_EVIDENCE_HOLD" not in self.env:
            self.round_ended(self.code_wt(pid), pid)
        self.ok(self.home, "verify", pid)
        self.ok(self.home, "wait", "--quest", pid, "--timeout", "90", timeout=120)

    def review(
        self, pid: str, lens: str, verdict: str, commit: str = "", findings: tuple[tuple[str, str, str], ...] = ()
    ) -> str:
        """Writes and commits a review file of the quest's head (or COMMIT); findings are (ID, yes|no, kind)
        rows of its table. Returns the commit reviewed."""
        if not commit:
            branch = subprocess.run(
                ["git", "-C", str(self.home), "rev-parse", "--verify", "--quiet", f"quest/demo/{pid}"],
                capture_output=True,
                text=True,
            )
            commit = branch.stdout.strip()
        folder = self.records / ".campaign/demo/reviews"
        folder.mkdir(parents=True, exist_ok=True)
        table = "| ID | Blocking | Kind | Finding | Evidence | Fix |\n|---|---|---|---|---|---|\n"
        table += "".join(f"| {f} | {b} | {k} | finding {f} | probe | fix it |\n" for f, b, k in findings)
        (folder / f"{pid}-{lens}.md").write_text(
            f"# {pid} review: {lens}\n\nCommit: {commit}\nVerdict: {verdict}\n\n## Findings\n\n{table}"
        )
        self.git(self.records, "add", ".campaign/demo/reviews")
        self.git(self.records, "commit", "-q", "-m", f"review {pid} {lens}")
        return commit

    def ready_for_review(self, wt: Path, pid: str) -> str:
        """Commits State `ready for review` in the quest's journal: the round's end, where verify runs slow checks.
        Returns the quest branch's head, where its CI runs (apart, the journal commits beside it)."""
        rel = f".campaign/demo/journal/{pid}.md"
        text = re.sub(r"^State:.*\n", "", self.record_path(wt, rel).read_text(), flags=re.M)
        self.commit(wt, {rel: f"State: ready for review\n{text}"})
        return self.git(wt, "rev-parse", "HEAD")

    def round_ended(self, wt: Path, pid: str) -> None:
        """Commits State `ready for review at <code head>` in the quest's journal unless it says so: the
        head of WT, its code worktree, written where the journal is (`journal_of`)."""
        rel = f".campaign/demo/journal/{pid}.md"
        journal = self.journal_of(pid)
        if not journal.exists():
            return
        code = self.git(wt, "log", "-1", "--first-parent", "--format=%h", "--", ".", ":(exclude).campaign")
        text = journal.read_text()
        if f"State: ready for review at {code}\n" not in text:
            text = re.sub(r"^State:.*\n", "", text, flags=re.M)
            self.commit(journal.parents[3], {rel: f"State: ready for review at {code}\n{text}"})

    def wait_until(self, predicate: Callable[[], object], timeout: float = 30) -> None:
        """Polls PREDICATE until it is true. A read that fails (OSError, ValueError: a job whose state.json
        submit has not yet written, or is writing) is "not yet"; the timeout's failure names the last one."""
        end = time.time() + timeout
        last: Exception | None = None
        while time.time() < end:
            try:
                if predicate():
                    return
            except (OSError, ValueError) as e:
                last = e
            time.sleep(0.2)
        raise self.failureException(
            "condition not reached in time" + (f": last error {type(last).__name__}: {last}" if last else "")
        ) from last

    def worker_ticked(self) -> None:
        """Waits until the worker ran a whole tick that began after now: its heartbeat, touched as each
        tick begins, moved twice."""
        beat = self.root / "jobs" / ".worker" / "heartbeat"

        def since(t: float) -> float:
            self.wait_until(lambda: beat.exists() and beat.stat().st_mtime > t)
            return beat.stat().st_mtime

        since(since(time.time()))

    def started(
        self, pid: str, files: str = "", risk: str = "low", check: str = "unit=python3 app.py", **extra: str
    ) -> Path:
        args = ["new", pid, "--title", pid, "--risk", risk, "--check", check]
        if files:
            args += ["--files", files]
        for key, value in extra.items():
            args += [f"--{key}", value]
        self.ok(self.home, *args)
        self.ok(self.home, "start", pid)
        return self.wt(pid)

    def no_criteria(self, home: Path, pid: str) -> None:
        """Clears the template's criteria from a new quest file, as a lead filling it in would:
        most tests prove only their checks, and the criteria a landing needs have their own tests."""
        homes = dict.fromkeys((home, self.records if home == self.home else home))  # the records' home too
        for found in [f for h in homes for f in h.glob(f".campaign/*/quests/{pid}.md")]:
            brief = found
            text = brief.read_text()
            start = text.index("## Acceptance criteria")
            end = text.index("\n## ", start + 1)
            cleared = text[:start] + "## Acceptance criteria\n\nNone in this test.\n" + text[end:]
            if cleared == text:
                continue
            committed = not self.git(brief.parent, "status", "--porcelain", "--", brief.name)
            brief.write_text(cleared)
            if committed:
                self.git(brief.parent, "commit", "-q", "-m", f"{pid}: no criteria", "--", brief.name)
