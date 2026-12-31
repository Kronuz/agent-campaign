"""A quest whose own CI run is queued or running at its head is waiting on CI, never a to-do item,
whatever repository it lives in (detent msg-24)."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest import mock

from harness import CAMPAIGN, CampaignCase, campaign_module

QUEUED_SUITE = '{"check_suites": [{"app": {"slug": "github-actions"}, "status": "queued", "conclusion": null}]}'


class CiWaiter(CampaignCase):
    def setUp(self) -> None:
        super().setUp()
        self.env.update(CAMPAIGN_IDLE="0", CAMPAIGN_TODO_TICK="0")  # no contributor at work anywhere
        self.lib = self.repo("lib", {"lib.py": "X = 1\n"})
        self.ok(self.home, "config", "ci=github")
        r = self.root
        (r / "gh-runs").write_text("[]\n")  # GitHub's run list omits a queued run (msg-24)
        (r / "gh-suites").write_text(QUEUED_SUITE + "\n")
        (r / "gh-view").write_text('{"status": "queued", "conclusion": null, "jobs": []}\n')  # GitHub has the run
        gh = r / "bin" / "gh"
        gh.write_text(
            f'#!/bin/sh\necho "$*" >> {r}/gh-calls\n'
            f'case "$1 $2" in "run view") cat {r}/gh-view-$3 2>/dev/null || cat {r}/gh-view;; run*) cat {r}/gh-runs;;\n'
            f"api*) [ -f {r}/gh-api-fails ] && {{ cat {r}/gh-api-fails >&2; exit 1; }}\n"
            f'  sha=$(echo "$2" | cut -d/ -f5); cat {r}/suites-$sha 2>/dev/null || cat {r}/gh-suites;;\n'
            f'*) echo "{{}}";; esac\n'
        )
        gh.chmod(0o755)

    def lib_quest(self, pid: str, state: str = "waiting on CI run 44989408833") -> Path:
        """A quest in ../lib, not the home's repository, whose jobs passed and ended, its State STATE."""
        self.ok(self.home, "new", pid, "--title", pid, "--risk", "low", "--repo", "../lib", "--check", "unit=true")
        self.ok(self.home, "start", pid)
        wt = self.root / "lib-wt" / "demo" / pid
        self.commit(wt, {"lib.py": "X = 2\n"})
        self.verified(pid)
        path = self.journal_of(pid)  # its journal's worktree, in the records' home
        path.write_text(re.sub(r"^State:.*$", f"State: {state}", path.read_text(), count=1, flags=re.M))
        return wt

    def runs(self, status: str, conclusion: str) -> None:
        """The head's run list and every run's own view (`gh run view`) say STATUS."""
        run = {"databaseId": 7, "name": "CI", "status": status, "conclusion": conclusion}
        (self.root / "gh-runs").write_text(json.dumps([run]) + "\n")
        view: dict[str, Any] = {"status": status, "conclusion": conclusion or None, "jobs": []}
        (self.root / "gh-view").write_text(json.dumps(view) + "\n")
        for f in (self.root / "jobs" / ".gh").glob("*.json"):  # GitHub's answers kept on the host
            f.unlink()

    def todo(self, out: str) -> list[str]:
        lines = out.splitlines()
        heads = [i for i, x in enumerate(lines) if x.startswith("to do, critical path first")]
        return [x for x in lines[heads[-1] + 1 :] if x.startswith("todo: ")] if heads else []

    # A1: msg-24, a queued run GitHub does not list yet

    def test_a_queued_run_github_does_not_list_is_a_waiter(self) -> None:
        self.lib_quest("flakes")
        out = self.ok(self.home, "status").out
        self.assertEqual([x for x in self.todo(out) if "flakes" in x], [], out)
        self.assertIn("running: a queued run GitHub does not list yet", out)

    # A2: running, then completed green (land) and red (resume)

    def test_running_then_green_lands_and_red_resumes(self) -> None:
        self.lib_quest("flakes")
        self.runs("in_progress", "")
        self.assertEqual([x for x in self.todo(self.ok(self.home, "status").out) if "flakes" in x], [])
        self.runs("completed", "success")
        self.assertIn(
            "todo: land flakes: nothing keeps it from landing: `campaign land flakes`",
            self.todo(self.ok(self.home, "status").out),
        )
        self.runs("completed", "failure")
        items = [x for x in self.todo(self.ok(self.home, "status").out) if "flakes" in x]
        self.assertEqual(len(items), 1, items)
        self.assertTrue(items[0].startswith("todo: resume flakes: its jobs ended"), items)

    # A3: an item wakes no sooner than CAMPAIGN_TODO_REPEAT; other wakes print it as it stands

    def test_an_item_wakes_once_per_bound_and_other_wakes_only_print_it(self) -> None:
        self.env["CAMPAIGN_TODO_REPEAT"] = "60"  # past what the steps before its check take under load
        self.lib_quest("flakes")
        self.runs("completed", "failure")  # a resume item
        other = self.started("other", files="app.py")
        start = time.time()
        first = self.ok(self.home, "wait", "--commits", "--timeout", "30").out
        self.assertTrue(any(x.startswith("todo: resume flakes") for x in self.todo(first)), first)
        self.assertEqual(
            self.run_cli(self.home, "wait", "--commits", "--timeout", "2").code, 3, "it woke again at once"
        )
        waiter = subprocess.Popen(
            [sys.executable, str(CAMPAIGN), "wait", "--commits", "--timeout", "30"],
            cwd=self.home,
            env=self.env,
            stdout=subprocess.PIPE,
            text=True,
        )
        time.sleep(1)
        self.commit(other, {"app.py": "print(2)\n"})  # another event wakes the lead
        out, _ = waiter.communicate(timeout=60)
        self.assertIn("other: quest/demo/other moved to", out)
        self.assertTrue(
            any(x.startswith("todo: resume flakes") for x in self.todo(out)), "every return prints the list"
        )
        self.assertLess(time.time() - start, 60, "the test ran past the bound")
        again = self.ok(self.home, "wait", "--commits", "--timeout", "90").out  # due again only past the bound
        self.assertGreater(time.time() - start, 60, "it fired again before its bound")
        self.assertTrue(any(x.startswith("todo: resume flakes") for x in self.todo(again)), again)

    # A4: a task's State names jobs tagged with its quest only; they are queued, so it is waiting

    def test_jobs_a_state_names_are_its_waiters_whatever_their_tag(self) -> None:
        self.started("heal", files="heal/**")
        self.ok(self.home, "start", "heal", "--task", "witness", "--files", "heal/**")
        blocker = self.submit(self.home, "--", "sleep", "30")
        jid = self.submit(self.wt("heal"), "--quest", "heal", "--after", blocker, "--", "true")  # no --task
        path = self.record_path(self.wt("heal--witness"), ".campaign/demo/journal/heal--witness.md")
        path.write_text(re.sub(r"^State:.*$", f"State: waiting on jobs {jid}", path.read_text(), count=1, flags=re.M))
        items = [x for x in self.todo(self.ok(self.home, "status").out) if "witness" in x]
        self.assertEqual(items, [], "a queued job its State names is a live waiter")
        self.ok(self.home, "job", "cancel", jid)
        items = [x for x in self.todo(self.ok(self.home, "status").out) if "witness" in x]
        self.assertTrue(items and items[0].startswith("todo: resume heal's task witness: its jobs ended"), items)

    # A3 (the lead's ruling on R2): each return's first line names what woke it

    def test_each_return_names_what_woke_it(self) -> None:
        (self.root / "gh-suites").write_text('{"check_suites": []}\n')  # no CI anywhere: nothing waits
        other = self.started("other", files="app.py")
        first = self.ok(self.home, "wait", "--commits", "--timeout", "30").out
        self.assertEqual(first.splitlines()[0], "woken by: to-do: resume other", first)
        timed = self.run_cli(self.home, "wait", "--commits", "--timeout", "2")
        self.assertEqual(timed.code, 3)
        self.assertEqual(timed.out.splitlines()[0], "woken by: timeout after 2s (no new to-do)", timed.out)
        waiter = subprocess.Popen(
            [sys.executable, str(CAMPAIGN), "wait", "--commits", "--timeout", "30"],
            cwd=self.home,
            env=self.env,
            stdout=subprocess.PIPE,
            text=True,
        )
        time.sleep(1)
        self.commit(other, {"app.py": "print(2)\n"})
        out, _ = waiter.communicate(timeout=60)
        self.assertEqual(out.splitlines()[0], "woken by: branch move other (no new to-do)", out)

    # F1: a journal-only head above the code commit whose queued run GitHub does not list

    def origin(self) -> None:
        bare = self.root / "origin.git"
        self.git(self.root, "init", "-q", "--bare", str(bare))
        self.git(self.home, "remote", "add", "origin", str(bare))
        self.git(self.home, "push", "-q", "origin", "HEAD")

    def test_a_journal_head_finds_the_queued_run_below_it(self) -> None:
        (self.root / "gh-suites").write_text('{"check_suites": []}\n')
        self.origin()
        wt = self.started("fix", files="fix.py")
        code = self.commit(wt, {"fix.py": "done\n"})
        path = self.record_path(wt, ".campaign/demo/journal/fix.md")
        path.write_text(re.sub(r"^State:.*$", "State: waiting on CI", path.read_text(), count=1, flags=re.M))
        self.git(self.records_of(wt, ".campaign"), "commit", "-q", "-am", "journal")  # CI skips it (paths-ignore)
        self.git(wt, "push", "-q", "origin", "HEAD:refs/heads/quest/demo/fix")
        (self.root / f"suites-{code}").write_text(QUEUED_SUITE + "\n")
        out = self.ok(self.home, "status").out
        self.assertIn("running: a queued run GitHub does not list yet", out)
        self.assertEqual([x for x in self.todo(out) if "fix" in x], [], out)

    # F2: a suite queued past two hours with no run is the lead's to look at, never hidden

    def suite_born(self, ago: timedelta) -> str:
        at = (datetime.now(timezone.utc) - ago).strftime("%Y-%m-%dT%H:%M:%SZ")
        suite = {"app": {"slug": "github-actions"}, "status": "queued", "conclusion": None, "created_at": at}
        (self.root / "gh-suites").write_text(json.dumps({"check_suites": [suite]}) + "\n")
        return at

    def test_a_suite_queued_for_hours_is_a_resume_item(self) -> None:
        self.lib_quest("flakes", "waiting on CI")  # no run id: the head's CI, by its check suites
        self.suite_born(timedelta(minutes=5))
        self.assertEqual([x for x in self.todo(self.ok(self.home, "status").out) if "flakes" in x], [])
        for f in (self.root / "jobs" / ".gh").glob("*.json"):
            f.unlink()
        at = self.suite_born(timedelta(hours=3))
        items = [x for x in self.todo(self.ok(self.home, "status").out) if "flakes" in x]
        self.assertEqual(items, [f"todo: resume flakes: CI queued since {at} (stuck?): `campaign status flakes`"])

    def test_a_failed_check_suites_ask_reads_gh_failed(self) -> None:
        """Round 2's probe r3: GitHub's refusal is no answer, never "no CI runs"."""
        (self.root / "gh-api-fails").write_text("HTTP 403: Resource not accessible by integration\n")
        self.lib_quest("flakes", "waiting on CI")
        out = self.ok(self.home, "status").out
        self.assertIn("gh failed: HTTP 403: Resource not accessible by integration", out)
        self.assertNotIn("no CI runs for this commit", out)

    def test_a_named_run_queued_for_hours_is_a_resume_item(self) -> None:
        (self.root / "gh-suites").write_text('{"check_suites": []}\n')  # the head's own CI is not running
        self.lib_quest("flakes")
        view: dict[str, Any] = {"status": "queued", "conclusion": None, "createdAt": "2026-01-01T00:00:00Z", "jobs": []}
        (self.root / "gh-view-44989408833").write_text(json.dumps(view) + "\n")
        items = [x for x in self.todo(self.ok(self.home, "status").out) if "flakes" in x]
        want = "todo: resume flakes: CI run 44989408833 queued since 2026-01-01T00:00:00Z (stuck?)"
        self.assertEqual(items, [f"{want}: `campaign status flakes`"])

    # F4: listed runs answer; the check suites are asked only when no run is listed

    def test_listed_runs_without_jobs_ask_no_check_suites(self) -> None:
        self.ok(self.home, "config", "ci=")
        self.ok(
            self.home, "new", "gate", "--title", "t", "--risk", "low", "--files", "g.py", "--check", "build=ci:build"
        )
        self.ok(self.home, "start", "gate")
        self.commit(self.wt("gate"), {"g.py": "1\n"})
        self.runs("queued", "")
        self.ok(self.home, "status")
        calls = (self.root / "gh-calls").read_text().splitlines()
        self.assertTrue([x for x in calls if x.startswith("run ")], calls)
        self.assertEqual([x for x in calls if x.startswith("api ")], [], "a listed run's missing jobs asked suites")

    # F5: every return names what woke it, "nothing to wait for" included

    def test_nothing_to_wait_for_names_itself(self) -> None:
        out = self.ok(self.home, "wait", "--commits", "--timeout", "10").out
        self.assertEqual(out.splitlines()[0], "woken by: nothing to wait for (no new to-do)", out)

    # hunt row 79 (detent msg-86): CI run ids a State names are waiters, resolved through GitHub

    def test_ci_runs_a_state_names_hold_it_until_each_completes(self) -> None:
        runs = {"45449779597": "queued", "45453078372": "in_progress", "45448063559": "completed"}
        self.lib_quest("fetch", "waiting on jobs CI 45449779597 (queued), 45453078372 (running), 45448063559 (done)")
        self.runs("completed", "success")  # the head's own runs are green: only the named runs hold it
        for run, status in runs.items():
            (self.root / f"gh-view-{run}").write_text(json.dumps({"status": status, "jobs": []}) + "\n")
        out = self.ok(self.home, "status").out
        self.assertEqual([x for x in self.todo(out) if "fetch" in x], [], out)
        self.assertIn("1 waiting on jobs, CI or a landing", out)
        (self.root / "gh-view-45449779597").write_text('{"status": "completed", "jobs": []}\n')
        (self.root / "gh-view-45453078372").write_text('{"status": "completed", "jobs": []}\n')
        for f in (self.root / "jobs" / ".gh").glob("*.json"):
            f.unlink()
        items = [x for x in self.todo(self.ok(self.home, "status").out) if "fetch" in x]
        self.assertEqual(items, ["todo: land fetch: nothing keeps it from landing: `campaign land fetch`"])


class OneRule(CampaignCase):
    """N35 and its rows (todo-ci-waiter, 2026-12-02): an item comes only from the quest's own state,
    as status reads it; a State waiting on jobs holds every item until each ends; a closed item stays
    closed until the quest moves; a long-lived reader says what status says."""

    def setUp(self) -> None:
        super().setUp()
        self.env.update(CAMPAIGN_IDLE="0")  # no contributor at work anywhere
        self.tool: Any = None

    def todo(self, out: str, pid: str) -> list[str]:
        lines = out.splitlines()
        heads = [i for i, x in enumerate(lines) if x.startswith("to do, critical path first")]
        items = [x for x in lines[heads[-1] + 1 :] if x.startswith("todo: ")] if heads else []
        return [x for x in items if re.match(rf"todo: \w+ {pid}\b", x)]

    def state_line(self, pid: str, state: str) -> None:
        """Commits PID's journal State."""
        rel = f".campaign/demo/journal/{pid}.md"
        text = re.sub(
            r"^State:.*$", f"State: {state}", self.record_path(self.wt(pid), rel).read_text(), count=1, flags=re.M
        )
        self.commit(self.wt(pid), {rel: text}, f"State: {state}")

    def one_criterion(self, pid: str, risk: str) -> None:
        self.started(pid, files=f"{pid}.py", risk=risk, check="unit=true")
        brief = self.records / f".campaign/demo/quests/{pid}.md"
        brief.write_text(brief.read_text().replace("None in this test.", f"- A1 {pid}: a test"))
        self.git(self.records, "commit", "-qam", "criteria")
        self.commit(self.wt(pid), {f"{pid}.py": "x = 1\n"})

    def gated(self) -> tuple[str, Path]:
        """A job that runs until its file appears: what keeps the jobs after it queued."""
        go = self.root / "go"
        return self.submit(self.home, "--", "sh", "-c", f"while [ ! -f {go} ]; do sleep 0.2; done"), go

    # A5: N35, msg-202's shape

    def test_a_state_waiting_on_queued_jobs_gets_no_item_until_they_end(self) -> None:
        self.one_criterion("deep", "high")
        self.state_line("deep", "ready for review")
        blocker, go = self.gated()
        jid = self.submit(self.wt("deep"), "--quest", "deep", "--for", "A1", "--after", blocker, "--", "true")
        self.state_line("deep", f"waiting on jobs {jid} (A1)")
        out = self.ok(self.home, "status").out
        self.assertEqual(self.todo(out, "deep"), [], out)
        self.assertIn("1 waiting on jobs, CI or a landing", out)
        self.state_line("deep", f"waiting on jobs {jid[7:]} (A1, re-dated)")  # the same job, its id without its day
        out = self.ok(self.home, "status").out
        self.assertEqual(self.todo(out, "deep"), [], "a re-dated State armed an item")
        go.write_text("")
        self.ok(self.home, "wait", blocker, jid, "--timeout", "90", timeout=120)
        out = self.ok(self.home, "status").out
        self.assertEqual(
            self.todo(out, "deep"),
            [
                f"todo: review deep: its journal says waiting on jobs {jid[7:]} (A1, re-dated); then launch its "
                "correctness review: `campaign set deep status=review`"
            ],
            out,
        )

    # A6: one reader, msg-179/196's shape: a process that lives long says what status says

    def in_process(self, pid: str) -> list[str]:
        """The to-do's items for PID as a long-lived process (the worker, a wait) makes them."""
        with mock.patch.dict(os.environ, self.env, clear=True):
            if self.tool is None:
                self.tool = campaign_module()
            c = self.tool.Campaign(self.records, "demo")
            with self.tool.repo.frozen():
                items = self.tool.todo.todo(c, self.tool.all_jobs())["items"]
        return [f"todo: {x['text']}: `{x['cmd']}`" for x in items if x["quest"] == pid]

    def test_a_long_lived_reader_says_what_status_says(self) -> None:
        self.one_criterion("deep", "low")
        self.state_line("deep", "ready for review")
        first = self.submit(self.wt("deep"), "--quest", "deep", "--for", "A1", "--", "true")
        self.verified("deep")
        self.ok(self.home, "wait", first, "--timeout", "60")
        self.assertEqual(self.in_process("deep"), self.todo(self.ok(self.home, "status").out, "deep"))
        self.commit(self.wt("deep"), {"deep.py": "x = 2\n"})  # new code: a new round, new jobs
        self.state_line("deep", "ready for review (round 2)")
        again = self.submit(self.wt("deep"), "--quest", "deep", "--for", "A1", "--", "true")
        self.verified("deep")
        self.ok(self.home, "wait", again, "--timeout", "60")
        listed = self.todo(self.ok(self.home, "status").out, "deep")
        self.assertEqual(listed, ["todo: land deep: nothing keeps it from landing: `campaign land deep`"])
        self.assertEqual(self.in_process("deep"), listed, "the long-lived reader missed the jobs since it began")

    # A7: msg-200/201's shape: a closed item stays closed until the quest moves

    def mail_setup(self) -> None:
        calls = self.root / "cmux-calls"
        fake = self.root / "bin" / "cmux"
        tree = {"windows": [{"workspaces": [{"id": "ws-lead", "panes": [{"surfaces": [{"id": "surface-lead"}]}]}]}]}
        fake.write_text(f'#!/bin/sh\necho "$*" >> {calls}\ncase "$*" in *tree*) echo \'{json.dumps(tree)}\';; esac\n')
        fake.chmod(0o755)
        (self.root / "leads").mkdir(exist_ok=True)
        (self.root / "leads" / "demo").write_text(json.dumps({"surface": "surface-lead"}) + "\n")

    def look(self, at: float) -> None:
        with mock.patch.dict(os.environ, self.env, clear=True):
            if self.tool is None:
                self.tool = campaign_module()
            self.tool.todo.lead_todo(self.tool.all_jobs(), self.t0 + at)

    def mails(self, pid: str) -> list[dict[str, Any]]:
        folder = self.records_git(self.home) / "campaign-mail" / "demo" / "@"
        found = [json.loads(f.read_text()) for f in folder.glob("msg-*.json")] if folder.is_dir() else []
        closed = [m for m in self.state().get("messages", []) if "text" in m]
        every = {m["id"]: m for m in [*closed, *found]}.values()
        return sorted(
            (m for m in every if m["by"] == "campaign" and f" {pid} " in m["text"]),
            key=lambda m: int(m["id"].partition("-")[2]),
        )

    def test_a_closed_item_stays_closed_until_the_quest_moves(self) -> None:
        self.mail_setup()
        self.t0 = time.time()
        wt = self.started("slow", files="slow.py")
        self.look(0)
        (first,) = self.mails("slow")
        self.assertIn("todo: resume slow (nothing moved it", first["text"])
        self.ok(self.home, "message", ":", "--close", first["id"], "--reason", "in review round 3")
        for at in (300, 1800, 3600, 7200):  # past the repeat bound, and the escalation's
            self.look(at)
        self.assertEqual([m["id"] for m in self.mails("slow")], [first["id"]], "a closed item came back")
        out = self.ok(self.home, "status").out
        self.assertEqual(self.todo(out, "slow"), [], out)
        self.assertIn("1 item closed until the quest moves", out)
        self.commit(wt, {"slow.py": "moved\n"})  # the quest moves: the item is made again from its state
        self.look(7500)
        again = self.mails("slow")
        self.assertEqual(len(again), 2, again)
        self.assertRegex(again[-1]["text"], r"todo: resume slow \(nothing moved it[^;]*: working; new\)")


class CloseLifetime(CampaignCase):
    """A close lasts while the quest's stamp holds: until the quest moves or a waiter ends, whenever
    the worker looks (the closed row of docs/v3/todo-lifecycle.md). A waiter gh cannot answer is the
    lead's. A close silences the mail, never the escalation."""

    def setUp(self) -> None:
        super().setUp()
        self.env.update(CAMPAIGN_IDLE="0", CAMPAIGN_TODO_TICK="0")
        self.lib = self.repo("lib", {"lib.py": "X = 1\n"})
        self.ok(self.home, "config", "ci=github")
        r = self.root
        (r / "gh-runs").write_text("[]\n")
        (r / "gh-suites").write_text('{"check_suites": []}\n')
        (r / "gh-view").write_text('{"status": "queued", "conclusion": null, "jobs": []}\n')
        gh = r / "bin" / "gh"
        gh.write_text(
            f'#!/bin/sh\ncase "$1 $2" in "run view") [ -f {r}/view-fails-$3 ] && {{ cat {r}/view-fails-$3 >&2; exit 1; }}\n'
            f"  cat {r}/gh-view-$3 2>/dev/null || cat {r}/gh-view;;\n"
            f"run*) [ -f {r}/runs-fail ] && {{ cat {r}/runs-fail >&2; exit 1; }}; cat {r}/gh-runs;;\n"
            f"api*) cat {r}/gh-suites;;\n"
            f'*) echo "{{}}";; esac\n'
        )
        gh.chmod(0o755)
        self.calls = r / "cmux-calls"
        tree = {"windows": [{"workspaces": [{"id": "ws-lead", "panes": [{"surfaces": [{"id": "surface-lead"}]}]}]}]}
        cmux = r / "bin" / "cmux"
        cmux.write_text(
            "#!/bin/sh\n"
            f"printf '%s\\037' \"$CMUX_WORKSPACE_ID\" \"$@\" >> {self.calls}; printf '\\036' >> {self.calls}\n"
            f"case \"$*\" in *tree*) echo '{json.dumps(tree)}';; esac\n"
        )
        cmux.chmod(0o755)
        (r / "leads").mkdir(exist_ok=True)
        (r / "leads" / "demo").write_text(json.dumps({"surface": "surface-lead"}) + "\n")
        self.tool: Any = None
        self.t0 = time.time() + 600  # past any look a CLI wait records (mail_every)

    def forget(self) -> None:
        for f in (self.root / "jobs" / ".gh").glob("*.json"):  # GitHub's answers kept on the host
            f.unlink()

    def set_state(self, pid: str, state: str) -> None:
        path = self.journal_of(pid)
        path.write_text(re.sub(r"^State:.*$", f"State: {state}", path.read_text(), count=1, flags=re.M))
        self.git(path.parents[3], "commit", "-qam", f"State: {state}")

    def lib_quest(self, pid: str, state: str) -> None:
        self.ok(self.home, "new", pid, "--title", pid, "--risk", "low", "--repo", "../lib", "--check", "unit=true")
        self.ok(self.home, "start", pid)
        self.commit(self.root / "lib-wt" / "demo" / pid, {"lib.py": "X = 2\n"})
        self.verified(pid)
        self.set_state(pid, state)

    def view(self, run: str, status: str, conclusion: str = "", attempt: int = 1) -> None:
        found: dict[str, Any] = {
            "status": status,
            "conclusion": conclusion or None,
            "createdAt": "2026-01-01T00:00:00Z",
            "attempt": attempt,
        }
        (self.root / f"gh-view-{run}").write_text(json.dumps(found) + "\n")
        self.forget()

    def head(self, status: str, conclusion: str = "", attempt: int = 1) -> None:
        """The head's run list: one run, 7, rerun in place as ATTEMPT."""
        run = {"databaseId": 7, "name": "CI", "status": status, "conclusion": conclusion or None, "attempt": attempt}
        (self.root / "gh-runs").write_text(json.dumps([run]) + "\n")
        self.forget()

    def red_head(self) -> None:
        self.head("completed", "failure")

    def blip(self, on: bool, run: str = "") -> None:
        """gh fails (HTTP 502) to view a named RUN, or to list the head's runs, until called off."""
        path = self.root / (f"view-fails-{run}" if run else "runs-fail")
        if on:
            path.write_text("HTTP 502: Bad Gateway\n")
        else:
            path.unlink(missing_ok=True)
        self.forget()

    def unanswered_for(self, seconds: float) -> str:
        """Moves back by SECONDS when gh first could not say, for every question it cannot answer."""
        since = time.time() - seconds
        found = [f for f in (self.root / "jobs" / ".gh").glob("waiter-*") if "since" in json.loads(f.read_text())]
        self.assertTrue(found, "no question is unanswered")
        for f in found:
            f.write_text(json.dumps({**json.loads(f.read_text()), "since": since}))
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(since))

    def status(self) -> str:
        return self.ok(self.home, "status").out

    def items(self, pid: str, out: str = "") -> list[str]:
        lines = (out or self.status()).splitlines()
        heads = [i for i, x in enumerate(lines) if x.startswith("to do, critical path first")]
        found = [x for x in lines[heads[-1] + 1 :] if x.startswith("todo: ")] if heads else []
        return [x for x in found if re.match(rf"todo: \w+ {pid}\b", x)]

    def look(self, at: float) -> None:
        """One worker tick AT seconds after the first (the fake clock)."""
        with mock.patch.dict(os.environ, self.env, clear=True):
            if self.tool is None:
                self.tool = campaign_module()
            self.tool.todo._scanned[0] = {"at": float("-inf"), "pending": False}
            self.tool.todo.lead_todo(self.tool.all_jobs(), self.t0 + at)

    def mails(self, pid: str) -> list[dict[str, Any]]:
        folder = self.records_git(self.home) / "campaign-mail" / "demo" / "@"
        found = [json.loads(f.read_text()) for f in folder.glob("msg-*.json")] if folder.is_dir() else []
        closed = [m for m in self.state().get("messages", []) if "text" in m]
        every = {m["id"]: m for m in [*closed, *found]}.values()
        return sorted(
            (m for m in every if m["by"] == "campaign" and f" {pid} " in m["text"]),
            key=lambda m: int(m["id"].partition("-")[2]),
        )

    def close_first(self, pid: str) -> None:
        (first,) = self.mails(pid)
        self.ok(self.home, "message", ":", "--close", first["id"], "--reason", "the lead's answer")

    def idle_closed(self) -> None:
        """A started quest nothing moves (resume idle), its State not waiting, mailed and closed."""
        self.env["CAMPAIGN_IDLE"] = "3600"
        self.head("completed", "success")
        self.started("idle", files="idle.py")
        journal = self.record_path(self.wt("idle"), ".campaign/demo/journal/idle.md")
        then = time.time() - 7200
        os.utime(journal, (then, then))
        self.assertTrue(self.items("idle"))
        self.look(0)
        self.close_first("idle")
        self.assertEqual(self.items("idle"), [], "closed")

    def closed_on(self, state: str) -> None:
        """flakes, its State STATE, CI red at its head and at run 44989408833: mailed and closed."""
        self.lib_quest("flakes", state)
        self.red_head()
        self.view("44989408833", "completed", "failure")
        self.assertTrue(self.items("flakes"))
        self.look(0)
        self.close_first("flakes")
        self.assertEqual(self.items("flakes"), [], "closed")

    def cmux(self, what: str) -> list[list[str]]:
        calls = self.calls.read_text().split("\036")[:-1] if self.calls.exists() else []
        rows = [x.split("\037")[:-1] for x in calls]
        return [r for r in rows if r[1:2] == what.split()[:1]]

    # the last waiter ends: S1 (a named run) and S2 (the lead's rerun of a job)

    def stuck_then_closed(self) -> None:
        self.lib_quest("flakes", "waiting on CI run 44989408833")
        self.view("44989408833", "queued")  # queued since 2026-01-01: stuck, the lead's
        self.assertIn("queued since", self.items("flakes")[0])
        self.look(0)
        self.close_first("flakes")
        self.assertEqual(self.items("flakes"), [], "closed")

    def test_a_closed_stuck_run_that_ends_red_reopens(self) -> None:
        self.stuck_then_closed()
        self.view("44989408833", "completed", "failure")
        self.red_head()
        self.assertEqual(
            self.items("flakes"),
            ["todo: resume flakes: its jobs ended: waiting on CI run 44989408833: `campaign status flakes`"],
        )
        self.look(4000)
        self.assertRegex(self.mails("flakes")[-1]["text"], r"todo: resume flakes \(its jobs ended[^;]*; new\)")

    def test_a_named_run_live_at_a_look_then_red_reopens(self) -> None:
        """S1b: the same history with a look while the run is live: the same outcome."""
        self.stuck_then_closed()
        self.view("44989408833", "in_progress")
        self.look(400)  # held: the item is absent at this look
        self.assertEqual(len(self.mails("flakes")), 1)
        self.view("44989408833", "completed", "failure")
        self.red_head()
        self.assertTrue(self.items("flakes"), "silent")

    def failed_then_closed(self) -> Path:
        wt = self.started("slow", files="slow.py", check="unit=true")
        self.commit(wt, {"slow.py": "x = 1\n"})
        jid = self.submit(wt, "--quest", "slow", "--", "false")
        self.run_cli(self.home, "wait", jid, "--timeout", "60")  # it fails: wait exits 1
        self.set_state("slow", f"waiting on jobs {jid}")
        self.assertTrue(self.items("slow"))
        self.look(0)
        self.close_first("slow")
        self.assertEqual(self.items("slow"), [], "closed")
        return wt

    def test_a_closed_resume_whose_rerun_fails_reopens(self) -> None:
        wt = self.failed_then_closed()
        again = self.submit(wt, "--quest", "slow", "--force", "--", "false")
        self.run_cli(self.home, "wait", again, "--timeout", "60")
        self.assertTrue(self.items("slow"), "the rerun's failure is silent")
        self.look(4000)
        self.assertEqual(len(self.mails("slow")), 2)

    def test_a_rerun_live_at_a_look_then_failed_reopens(self) -> None:
        """S2b: the same history with a look while the rerun is queued: the same outcome."""
        wt = self.failed_then_closed()
        blocker = self.submit(self.home, "--", "sleep", "60")
        again = self.submit(wt, "--quest", "slow", "--force", "--after", blocker, "--", "false")
        self.look(400)  # the rerun is queued: the item is absent at this look
        self.ok(self.home, "job", "cancel", blocker)
        self.run_cli(self.home, "wait", again, "--timeout", "60")
        self.assertTrue(self.items("slow"), "silent")

    # the record outlives a look where the item is absent and the stamp holds

    def test_a_closed_record_outlives_a_look_where_its_item_is_absent(self) -> None:
        self.env["CAMPAIGN_IDLE"] = "3600"
        self.started("idle", files="idle.py")
        journal = self.record_path(self.wt("idle"), ".campaign/demo/journal/idle.md")
        then = time.time() - 7200
        os.utime(journal, (then, then))  # untouched for 2 h: nothing moves it
        self.assertTrue(self.items("idle"))
        self.look(0)
        self.close_first("idle")
        os.utime(journal)  # the journal file touched, nothing committed: worked on, the item absent
        self.look(400)
        os.utime(journal, (then, then))
        out = self.status()
        self.assertEqual(self.items("idle", out), [], "the close lapsed with no move")
        self.look(800)
        self.assertEqual(len(self.mails("idle")), 1)

    # State re-dated: a journal commit is a move

    def test_a_re_dated_state_reopens_a_closed_item(self) -> None:
        self.stuck_then_closed()
        self.set_state("flakes", "waiting on CI run 44989408833 (re-dated)")
        self.assertEqual(len(self.items("flakes")), 1)

    # a look: named on the head line; the close silences the mail, never the escalation (S3, N1)

    def test_a_closed_item_is_named_and_still_escalates(self) -> None:
        self.started("dead", files="dead.py")  # its contributor never comes back
        self.look(0)
        self.started("other", files="other.py")
        self.look(400)  # one mail with both items
        last = self.mails("other")[-1]
        self.assertIn(" dead ", last["text"])
        self.ok(self.home, "message", ":", "--close", last["id"], "--reason", "other: contributor launched")
        self.commit(self.wt("other"), {"other.py": "1\n"})  # other moves; dead never does
        out = self.status()
        self.assertEqual(self.items("dead", out), [])
        self.assertIn("1 item closed until the quest moves (resume dead)", out, "other moved: its close lapsed")
        for at in (2400, 6000):
            self.look(at)
        self.assertEqual(self.cmux("notify"), [])
        self.look(7300)  # dead's first send, 2 h ago
        told = self.cmux("notify")
        self.assertEqual(len(told), 1, "the closed item never escalated")
        self.assertIn("resume dead", told[0][-1])
        self.assertTrue([x for x in self.cmux("set-status") if x[-1].startswith("🚨 ")], self.cmux("set-status"))
        self.assertNotIn(" dead ", self.mails("other")[-1]["text"], "a closed item rode in a mail")

    # a waiter gh cannot answer: live until QUEUE_LIMIT since gh first could not say, then the lead's
    # (S4, S4b, R1, R1b); never ends or revives one, so a close holds (R2); only a State that waits
    # is made the lead's, after the working checks (R1c, R1d)

    def test_a_named_run_gh_cannot_answer_is_the_leads(self) -> None:
        self.lib_quest("flakes", "waiting on CI run 44989408833")
        self.red_head()  # nothing of the head waits
        self.blip(True, "44989408833")  # never answered
        self.assertEqual(self.items("flakes"), [], "live until the bound")
        self.assertIn("1 waiting on jobs, CI or a landing", self.status())
        since = self.unanswered_for(7300)
        self.assertEqual(
            self.items("flakes"),
            [
                "todo: resume flakes: CI run 44989408833: gh cannot say (HTTP 502: Bad Gateway) since "
                f"{since}: `campaign status flakes`"
            ],
        )

    def test_the_heads_ci_gh_cannot_answer_is_the_leads(self) -> None:
        self.lib_quest("flakes", "waiting on CI")
        self.blip(True)
        self.assertEqual(self.items("flakes"), [], "live until the bound")
        since = self.unanswered_for(7300)
        self.assertEqual(
            self.items("flakes"),
            [
                f"todo: resume flakes: CI at its head: gh cannot say (HTTP 502: Bad Gateway) since {since}: "
                "`campaign status flakes`"
            ],
        )

    def test_an_answer_restarts_the_unanswered_clock(self) -> None:
        self.lib_quest("flakes", "waiting on CI run 44989408833")
        self.red_head()
        self.blip(True, "44989408833")
        self.assertEqual(self.items("flakes"), [], "live until the bound")
        self.unanswered_for(7300)
        self.blip(False, "44989408833")
        self.view("44989408833", "in_progress")
        self.assertEqual(self.items("flakes"), [], "held: it runs")
        self.blip(True, "44989408833")
        self.assertEqual(self.items("flakes"), [], "a blip after an answer counts from now")

    def test_one_blip_of_a_named_run_sends_no_mail(self) -> None:
        self.lib_quest("flakes", "waiting on CI run 44989408833")
        self.red_head()
        self.view("44989408833", "in_progress")
        self.assertEqual(self.items("flakes"), [], "held while the run is in progress")
        self.look(0)
        self.blip(True, "44989408833")
        self.assertEqual(self.items("flakes"), [], "a blip of a live run")
        self.look(300)
        self.blip(False, "44989408833")
        self.look(600)
        self.assertEqual(self.mails("flakes"), [], "one 502 woke the lead")

    def test_one_blip_of_the_heads_ci_sends_no_mail(self) -> None:
        self.lib_quest("flakes", "waiting on CI")
        self.head("in_progress")
        self.assertEqual(self.items("flakes"), [], "held while the head's CI runs")
        self.look(0)
        self.blip(True)
        self.assertEqual(self.items("flakes"), [], "a blip of the head's running CI")
        self.look(300)
        self.blip(False)
        self.look(600)
        self.assertEqual(self.mails("flakes"), [], "one 502 woke the lead")

    def test_a_head_ci_blip_keeps_a_close(self) -> None:
        self.idle_closed()
        self.blip(True)
        self.assertEqual(self.items("idle"), [], "a gh error reopened the close")
        self.look(300)
        self.blip(False)
        self.assertEqual(self.items("idle"), [], "the close was lost after the blip")
        self.look(600)
        self.assertEqual(len(self.mails("idle")), 1)

    def test_a_blip_of_a_named_run_keeps_a_close(self) -> None:
        self.closed_on("waiting on CI run 44989408833")
        self.blip(True, "44989408833")
        self.assertEqual(self.items("flakes"), [], "a gh error reopened the close, or hid its item as live")
        self.look(300)
        self.blip(False, "44989408833")
        self.assertEqual(self.items("flakes"), [], "the close was lost after the blip")
        self.look(600)
        self.assertEqual(len(self.mails("flakes")), 1)
        self.assertIn("1 item closed until the quest moves (resume flakes)", self.status(), "absent, not closed")

    def test_a_blip_of_the_heads_ci_keeps_a_close(self) -> None:
        self.closed_on("waiting on CI")
        self.blip(True)
        self.assertIn("1 item closed until the quest moves (resume flakes)", self.status(), "reopened or held")
        self.look(300)
        self.blip(False)
        self.assertEqual(self.items("flakes"), [], "the close was lost after the blip")
        self.look(600)
        self.assertEqual(len(self.mails("flakes")), 1)

    def test_a_blip_never_overrides_working(self) -> None:
        self.env["CAMPAIGN_IDLE"] = "3600"
        self.head("completed", "success")
        self.blip(True)  # the head's CI never answered
        wt = self.started("busy", files="busy.py")
        self.set_state("busy", "ready for review (evidence passed; CI next)")  # mentions CI, waits on nothing
        os.utime(self.record_path(wt, ".campaign/demo/journal/busy.md"))  # at work: the journal changed just now
        self.assertEqual(self.items("busy"), [], "a 502 made a quest at work the lead's")
        self.unanswered_for(7300)
        self.assertEqual(self.items("busy"), [], "an unanswered head made a quest at work the lead's")

    def test_a_named_run_in_a_working_state(self) -> None:
        self.env["CAMPAIGN_IDLE"] = "3600"
        self.head("completed", "success")
        wt = self.started("busy", files="busy.py")
        self.set_state("busy", "fixing what CI run 46862980891 found")
        os.utime(self.record_path(wt, ".campaign/demo/journal/busy.md"))
        self.blip(True, "46862980891")  # never answered
        self.assertEqual(self.items("busy"), [], "a 502 made a quest at work the lead's")
        self.unanswered_for(7300)
        self.assertEqual(self.items("busy"), [], "an unanswered run made a quest at work the lead's")

    # a day of reads: each read refreshes the kept answer, so the day's prune of answers leaves it and
    # a later blip still reads it (E1: P1, P1b, P2)

    def closed_review(self, pid: str, state: str) -> None:
        """PID (high risk: a correctness lens), State STATE at its head and its gate check passed
        since: a `review PID` item, which no hold or working check hides; mailed and closed."""
        self.head("completed", "success")
        self.view("44989408833", "completed", "success")
        self.started(pid, files=f"{pid}.py", risk="high", check="unit=true")
        brief = self.records / f".campaign/demo/quests/{pid}.md"
        brief.write_text(brief.read_text().replace("None in this test.", f"- A1 {pid}: a test"))
        self.git(self.records, "commit", "-qam", "criteria")
        self.commit(self.wt(pid), {f"{pid}.py": "x = 1\n"})
        self.set_state(pid, state)
        self.ok(self.home, "verify", pid)
        self.ok(self.home, "wait", "--quest", pid, "--timeout", "90", timeout=120)
        self.assertTrue(self.items(pid)[0].startswith(f"todo: review {pid}"))
        self.look(0)
        self.close_first(pid)
        self.assertEqual(self.items(pid), [], "closed")

    def a_day_of_reads(self) -> None:
        """Ages every kept answer to 23 h, reads them once (status), then lets 2 more hours pass: a
        record read since is 2 h old for the next prune, one never refreshed 25 h."""
        found = list((self.root / "jobs" / ".gh").glob("waiter-*"))
        self.assertTrue(found, "no kept answer")
        for f in found:
            os.utime(f, (time.time() - 23 * 3600,) * 2)
        self.status()
        for f in found:
            then = f.stat().st_mtime - 2 * 3600
            os.utime(f, (then, then))

    def blip_keeps(self, pid: str, run: str = "") -> None:
        self.blip(True, run)
        self.assertEqual(self.items(pid), [], "a gh error a day on reopened the lead's close")
        self.look(300)
        self.blip(False, run)
        self.assertEqual(self.items(pid), [], "the close was lost after the blip")
        self.look(600)
        self.assertEqual(len(self.mails(pid)), 1)

    def test_a_head_ci_blip_a_day_on_keeps_a_close(self) -> None:
        self.closed_review("rev", "ready for review (evidence passed; CI next)")
        self.a_day_of_reads()
        self.blip_keeps("rev")

    def test_a_named_run_blip_a_day_on_keeps_a_close(self) -> None:
        self.closed_review("rev", "ready for review (CI run 44989408833 green)")
        self.a_day_of_reads()
        self.blip_keeps("rev", "44989408833")

    def test_an_ended_run_stays_ended_a_day_on(self) -> None:
        self.closed_on("waiting on CI run 44989408833")
        self.a_day_of_reads()
        self.blip(True, "44989408833")
        self.assertIn("1 item closed until the quest moves (resume flakes)", self.status(), "held as live")
        self.look(300)
        self.assertEqual(len(self.mails("flakes")), 1)

    # a rerun in place keeps the run's id and gains an attempt (R4, R4b)

    def test_a_named_run_rerun_in_place_that_fails_again_reopens(self) -> None:
        self.closed_on("waiting on CI run 44989408833")
        self.view("44989408833", "in_progress", attempt=2)  # `gh run rerun`: the same id
        self.assertEqual(self.items("flakes"), [], "held while the rerun runs")
        self.look(300)
        self.view("44989408833", "completed", "failure", attempt=2)
        self.assertTrue(self.items("flakes"), "the rerun's failure is silent")
        self.look(4000)
        self.assertEqual(len(self.mails("flakes")), 2)

    def test_a_head_ci_rerun_in_place_that_fails_again_reopens(self) -> None:
        self.closed_on("waiting on CI")
        self.head("in_progress", attempt=2)
        self.assertEqual(self.items("flakes"), [], "held while the rerun runs")
        self.look(300)
        self.head("completed", "failure", attempt=2)
        self.assertTrue(self.items("flakes"), "the head CI rerun's failure is silent")

    # only what the State names: a job it does not name (R3); a named job's rerun holds (msg-209)

    def test_an_unnamed_probe_job_keeps_a_close(self) -> None:
        self.idle_closed()
        jid = self.submit(self.home, "--quest", "idle", "--what", "reviewer probe", "--", "true")
        self.ok(self.home, "wait", jid, "--timeout", "60")
        self.assertEqual(self.items("idle"), [], "a reviewer's probe ending reopened the lead's close")
        self.look(400)
        self.assertEqual(len(self.mails("idle")), 1)

    def test_a_named_jobs_rerun_holds_it(self) -> None:
        wt = self.started("suite", files="suite.py", check="unit=true")
        self.commit(wt, {"suite.py": "x = 1\n"})
        jid = self.submit(wt, "--quest", "suite", "--", "false")
        self.run_cli(self.home, "wait", jid, "--timeout", "60")
        self.set_state("suite", f"waiting on jobs {jid}")
        self.assertTrue(self.items("suite"), "its named job ended")
        blocker = self.submit(self.home, "--", "sleep", "60")
        again = self.submit(wt, "--quest", "suite", "--force", "--after", blocker, "--", "false")
        self.assertEqual(self.items("suite"), [], "the named job's rerun is queued")
        self.ok(self.home, "job", "cancel", blocker)
        self.run_cli(self.home, "wait", again, "--timeout", "60")
        self.assertTrue(self.items("suite"), "the rerun ended")


class Notes(CampaignCase):
    """What an item says: a measurement whose build failed never ran; idle slots read drains()."""

    def test_a_failed_build_of_a_measurement_says_it_never_ran(self) -> None:
        with mock.patch.dict(os.environ, self.env, clear=True):
            tool = campaign_module()
            now = time.time()
            jobs = [
                {
                    "id": f"261202-06360{k}-aaaaa{k}",
                    "spec": {"level": level},
                    "state": {"state": "failed", "ended": now - 60, **({"build": {"exit": 2}} if build else {})},
                }
                for k, level, build in ((0, "exclusive", True), (1, "light", True), (2, "strict", False))
            ]
            state = "waiting on jobs " + " ".join(j["id"] for j in jobs)
            note = tool.todo.jobs_note(state, jobs, now)
        self.assertEqual(
            note,
            "its journal waits on jobs 261202-063600-aaaaa0, 261202-063601-aaaaa1 and 261202-063602-aaaaa2, which "
            "ended (failed) 1 min ago; 261202-063600-aaaaa0: its build failed, the measurement never ran",
        )

    def test_idle_slots_read_drains(self) -> None:
        running: list[dict[str, Any]] = [
            {"id": "x", "spec": {"level": "strict", "env": {}}, "state": {"state": "running"}}
        ]
        with mock.patch.dict(os.environ, {**self.env, "CAMPAIGN_LIGHT_JOBS": "8"}, clear=True):
            tool = campaign_module()
            with mock.patch.object(tool.worker.quiet, "splits_cores", return_value=False):
                self.assertIsNone(tool.todo.idle_slots(running), "a strict job without cores of its own drains")
            with mock.patch.object(tool.worker.quiet, "splits_cores", return_value=True):
                self.assertEqual(tool.todo.idle_slots(running), (8, 8))
