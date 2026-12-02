"""`campaign config env=`: every job's environment, except quiet's settings, which stay the host's."""

from __future__ import annotations

import unittest

from harness import CampaignCase


class ConfigEnv(CampaignCase):
    """The worker plans a strict job's drain under the job's --env over its own environment, never
    the campaign's env, so a QUIET_* key there would let the job's quiet and the plan disagree."""

    def test_a_quiet_setting_is_refused_and_nothing_is_saved(self) -> None:
        self.ok(self.home, "config", "env=CMAKE_GENERATOR=Ninja")
        for value in ("QUIET_STRICT_CPUS=0-3", "DEMO=1,QUIET_LOAD_WAIT=0,QUIET_PAUSE=1"):
            with self.subTest(value=value):
                r = self.fails(self.home, "config", f"env={value}")
                self.assertEqual(r.code, 2, r.text)
                names = [x.partition("=")[0] for x in value.split(",") if x.startswith("QUIET_")]
                self.assertIn(f"env= can't set {', '.join(names)}", r.err)
                self.assertEqual(self.state().get("env"), ["CMAKE_GENERATOR=Ninja"], "the setting before stays")

    def test_other_names_are_still_set(self) -> None:
        self.ok(self.home, "config", "env=QUIETLY=1,MY_QUIET_X=2")
        self.assertEqual(self.state().get("env"), ["QUIETLY=1", "MY_QUIET_X=2"])


if __name__ == "__main__":
    unittest.main()
