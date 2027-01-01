"""A repeated --files adds to the set; any other option that takes one value refuses a second."""

from __future__ import annotations

import argparse
import contextlib
import io

from harness import CampaignCase, campaign_module


def parsers(parser: argparse.ArgumentParser, path: tuple[str, ...] = ()) -> list[tuple[str, argparse.ArgumentParser]]:
    """Every parser under parser, the subcommands' included, with its words."""
    out = [(" ".join(path), parser)]
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name, sub in action.choices.items():
                out += parsers(sub, (*path, name))
    return out


class FilesAppend(CampaignCase):
    def test_new_unions_repeated_files_in_order(self) -> None:  # A1, detent msg-855
        self.ok(self.home, "new", "q", "--title", "q", "--files", "a.py", "--files", "b.py,c.py")
        self.assertEqual(self.quest("q")["files"], ["a.py", "b.py", "c.py"])
        self.ok(self.home, "new", "r", "--title", "r", "--files", "b.py, a.py", "--files", "a.py,c.py")
        self.assertEqual(self.quest("r")["files"], ["b.py", "a.py", "c.py"])  # a repeat counts once

    def test_a_task_unions_repeated_files_in_order(self) -> None:  # A1: the task form
        self.started("q", files="app.py,tests/**")
        self.ok(self.home, "start", "q", "--task", "t", "--files", "app.py", "--files", "tests/t.py,docs/t.md")
        self.assertEqual(self.quest("q")["tasks"]["t"]["files"], ["app.py", "tests/t.py", "docs/t.md"])

    def test_a_single_valued_option_given_twice_refuses_with_its_name(self) -> None:  # A2
        r = self.fails(self.home, "new", "q", "--title", "one", "--title", "two")
        self.assertEqual(r.code, 2)
        self.assertIn("argument --title: given twice", r.err)
        self.assertNotIn("q", self.state()["quests"])  # nothing recorded
        r = self.fails(self.home, "new", "q", "--title", "q", "--risk", "low", "--risk", "high")
        self.assertEqual(r.code, 2)
        self.assertIn("argument --risk: given twice", r.err)
        self.started("s", files="app.py")
        r = self.fails(self.home, "set", "s", "risk=high", "--weaken", "one", "--weaken", "two")
        self.assertEqual(r.code, 2)
        self.assertIn("argument --weaken: given twice", r.err)
        self.assertEqual(self.quest("s")["risk"], "low")

    def test_repeatable_options_still_repeat(self) -> None:  # A2: only single-valued options refuse
        self.ok(
            self.home,
            *("new", "q", "--title", "q", "--files", "app.py"),
            *("--check", "unit=python3 app.py", "--check", "lint=python3 -c pass"),
        )
        self.assertEqual([c["name"] for c in self.quest("q")["checks"]], ["unit", "lint"])

    def test_every_single_valued_option_of_every_command_refuses_a_second(self) -> None:  # A2: the class
        cli = campaign_module().cli
        plain = [
            f"{words or 'campaign'} {action.option_strings[-1]}"
            for words, parser in parsers(cli.parser())
            for action in parser._actions
            if action.option_strings and type(action) is argparse._StoreAction
        ]
        self.assertEqual(plain, [])  # each is a Once, which refuses a second value
        for words, parser in parsers(cli.parser()):
            for action in parser._actions:
                if isinstance(action, cli.Once) and action.option_strings:
                    value = action.choices[0] if action.choices else "1"
                    flag = action.option_strings[-1]
                    err = io.StringIO()
                    with self.assertRaises(SystemExit, msg=f"{words} {flag}") as e, contextlib.redirect_stderr(err):
                        parser.parse_known_args([flag, str(value), flag, str(value)])
                    self.assertEqual(e.exception.code, 2)
                    self.assertIn(f"{flag}: given twice", err.getvalue(), f"{words} {flag}")
