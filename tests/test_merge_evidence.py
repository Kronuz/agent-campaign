"""Evidence rounds count changes of the quest's own code: journal-only commits, merges from main,
merge-base builds and reruns of that code at a later head join the round they repeat or count none."""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest import mock

from harness import CampaignCase, campaign_module

CRITERIA = "- A1 the app prints: a test\n"


class EvidenceRounds(CampaignCase):
    def feat_quest(self) -> Path:
        self.ok(self.home, "new", "feat", "--title", "feat", "--risk", "normal", "--check", "unit=python3 app.py")
        self.ok(self.home, "set", "feat", "files=app.py", "lenses=correctness")
        brief = self.home / ".campaign/demo/quests/feat.md"
        text = brief.read_text()
        start = text.index("## Acceptance criteria")
        end = text.index("\n## ", start + 1)
        brief.write_text(f"{text[:start]}## Acceptance criteria\n\n{CRITERIA}{text[end:]}")
        self.git(self.home, "add", ".")
        self.git(self.home, "commit", "-q", "-m", "criteria")
        self.ok(self.home, "config", "evidence_budget=2")
        self.ok(self.home, "start", "feat")
        return self.wt("feat")

    def proof(self, wt: Path, word: str, *extra: str) -> list[str]:
        return ["job", "submit", "--quest", "feat", "--for", "A1", *extra, "--", "true", word]

    def rounds_now(self) -> int:
        tool = campaign_module()
        with mock.patch.dict(os.environ, self.env, clear=True):
            c = tool.Campaign(self.home, "demo")
            return tool.reviews.evidence_rounds(c, "feat", tool.jobs.all_jobs())

    def open_item(self) -> str:
        out = self.ok(self.home, "status", "feat").out
        return out if "converge feat:" in out else ""

    def test_a1_only_changes_of_its_own_code_are_rounds(self) -> None:
        wt = self.feat_quest()
        self.commit(wt, {"app.py": "print(11)\n"})
        self.ok(wt, *self.proof(wt, "a"))
        self.commit(wt, {".campaign/notes.md": "journal\n"})  # journal-only commit
        self.ok(wt, *self.proof(wt, "b"))
        self.commit(self.home, {"other.txt": "1\n"})  # a merge from main
        self.git(wt, "merge", "-q", "--no-edit", "main")
        self.ok(wt, *self.proof(wt, "c"))
        base = self.git(wt, "merge-base", "HEAD", "main").strip()  # a merge-base build
        self.ok(wt, *self.proof(wt, "d", "--commit", base))
        self.assertEqual(self.rounds_now(), 1, "one change of its own code is one round")
        self.assertEqual(self.open_item(), "")
        self.commit(wt, {"app.py": "print(12)\n"})
        self.ok(wt, *self.proof(wt, "e"))
        self.assertEqual(self.rounds_now(), 2)
        self.assertIn("2 evidence rounds", self.open_item())
        self.commit(self.home, {"other.txt": "2\n"})  # a rerun after a merge from main is no new round
        self.git(wt, "merge", "-q", "--no-edit", "main")
        self.ok(wt, *self.proof(wt, "f"))
        self.assertEqual(self.rounds_now(), 2)
        self.commit(wt, {"app.py": "print(13)\n"})  # new code of its own is, and is refused
        self.fails(wt, *self.proof(wt, "g"), match="2 evidence rounds")

    def test_a1_planned_steps_spend_no_budget(self) -> None:
        wt = self.feat_quest()
        state = self.state()
        state["quests"]["feat"]["tasks"] = {
            t: {"files": ["app.py"], "branch": f"quest/demo/feat--{t}"} for t in ("T1", "T2")
        }
        (self.home / ".campaign/demo/state.json").write_text(json.dumps(state))
        self.git(self.home, "commit", "-q", "-am", "two planned steps")
        for n in range(3):
            self.commit(wt, {"app.py": f"print({n + 20})\n"})
            self.ok(wt, *self.proof(wt, str(n)))
        self.assertEqual(self.rounds_now(), 3)
        self.assertEqual(self.open_item(), "", "two planned steps widen a budget of 2 to 4")
        self.commit(wt, {"app.py": "print(9)\n"})
        self.ok(wt, *self.proof(wt, "9"))
        self.assertIn("4 evidence rounds", self.open_item())
