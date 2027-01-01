"""What brief says about a journal's evidence rows agrees with what land accepts."""

from __future__ import annotations

import json
import sys
from typing import Any

from harness import CampaignCase, failing


class EvidenceHints(CampaignCase):
    def setUp(self) -> None:
        super().setUp()
        self.runs: dict[str, list[dict[str, Any]]] = {}
        gh = self.root / "bin" / "gh"
        gh.write_text(
            f"#!{sys.executable}\n"
            "import json, sys\n"
            f"runs = json.load(open({str(self.root / 'gh.json')!r}))\n"
            "a = sys.argv[1:]\n"
            "if a[:2] == ['run', 'list']:\n"
            "    print(json.dumps(runs.get(a[a.index('--commit') + 1], [])))\n"
            "else:\n"
            "    run = [r for rs in runs.values() for r in rs if str(r['databaseId']) == a[2]]\n"
            "    print(json.dumps({'jobs': run}))\n"
        )
        gh.chmod(0o755)
        self.ci({})

    def ci(self, runs: dict[str, str]) -> None:
        """CI's runs: commit -> the conclusion of its one "build" run, whose one job is "build"."""
        for i, (commit, conclusion) in enumerate(runs.items(), len(self.runs) + 1):
            self.runs[commit] = [{"databaseId": i, "name": "build", "status": "completed", "conclusion": conclusion}]
        (self.root / "gh.json").write_text(json.dumps(self.runs))

    def criterion(self, pid: str, text: str) -> None:
        brief = self.records / f".campaign/demo/quests/{pid}.md"
        brief.write_text(brief.read_text().replace("None in this test.", text))
        self.git(self.records, "commit", "-qam", f"{pid}: criteria")

    def test_a_ci_row_carries_across_a_clean_merge_from_main(self) -> None:
        self.ok(self.home, "config", "ci=github")
        self.commit(self.home, {"other/o.txt": "0\n"})
        b = self.started("b", files="lib/**")
        self.criterion("b", "- A1 CI builds it: the build job")
        head = self.commit(
            b, {"lib/util.py": "X = 2\n", ".campaign/demo/journal/b.md": "## Evidence\n\n| A1 | `ci:build` |\n"}
        )
        self.verified("b")
        self.ci({head: "success"})
        self.assertIn("A1  met", self.ok(self.home, "status", "b").out)
        self.commit(self.home, {"other/o.txt": "1\n"})  # code, not docs: the head's CI is not the merge's own
        self.git(b, "merge", "-q", "--no-edit", "main")  # clean, not pushed: CI never runs at the merge
        merge = self.git(b, "rev-parse", "HEAD")
        code = [x for x in self.git(b, "diff", "--name-only", head, merge).split() if not x.startswith(".campaign/")]
        self.assertEqual(code, ["other/o.txt"])
        self.assertNotIn(merge, self.runs)
        self.assertIn("A1  met", self.ok(self.home, "status", "b").out)
        self.ok(self.home, "land", "b")

    def test_a_fails_without_row_keeps_its_mutant_and_asks_for_no_rerun(self) -> None:
        wt = self.started("fix", files="app.py")
        self.criterion("fix", "- A1 prints two: a probe\n- A2 prints two: a regression test")
        mutant = self.git(self.home, "rev-parse", "main")  # the code without the fix
        self.git(self.home, "update-ref", "refs/campaign/demo/fix-a1", mutant)
        self.commit(wt, {"app.py": "print(2)\n"})
        test = failing("python3 app.py | grep -q 2")
        probe = self.submit(wt, "--quest", "fix", "--for", "A2", "--", test)
        tags = ("--quest", "fix", "--for", "A2", "--fails-without", "--commit", "refs/campaign/demo/fix-a1")
        pre = self.submit(wt, *tags, "--", test)
        self.ok(self.home, "wait", probe, pre)
        self.commit(wt, {".campaign/demo/journal/fix.md": f"## Evidence\n\n| A1 | {probe}, {pre} |\n"})
        self.verified("fix")
        self.assertNotIn("campaign job rerun", self.ok(self.home, "brief", "fix").out)
        self.ok(self.home, "land", "fix")  # the run at main still holds: the code it lacks is the fix

    def test_a_bare_ci_citation_counts_like_a_backticked_one(self) -> None:
        self.ok(self.home, "config", "ci=github")
        wt = self.started("fix", files="app.py")
        self.criterion("fix", "- A1 CI builds it: the build job")
        self.commit(wt, {"app.py": "print(2)\n", ".campaign/demo/journal/fix.md": "## Evidence\n\n| A1 | ci:build |\n"})
        self.ci({self.git(wt, "rev-parse", "HEAD"): "success"})
        out = self.ok(self.home, "brief", "fix").out
        self.assertNotIn("read only in backticks", out)
        self.assertIn("A1  met", self.ok(self.home, "status", "fix").out)
