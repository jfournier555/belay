"""Tests for the first-launch self-check (v0.20.3).

The probe must be honest about what it did not run: a check that
cannot run on this platform reports not-verified, never green, and
a check that raises reports fail, never propagates. The macOS
paths cannot be executed on Linux, so they are tested by faking
the platform, not by running them.
"""

import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from harness.dashboard import build_state
from harness.approvals import ApprovalQueue
from harness.config import Config
from harness.selfcheck import reset_self_check_cache, run_self_check


def _config(tmp):
    return SimpleNamespace(
        approvals_file=os.path.join(tmp, "approvals.json")
    )


class SelfCheckTestCase(unittest.TestCase):
    def setUp(self):
        reset_self_check_cache()
        self.addCleanup(reset_self_check_cache)
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self.config = _config(self._tmpdir.name)

    def test_all_pass_when_backend_and_network_are_up(self):
        with (
            mock.patch(
                "harness.secrets.keychain_available", return_value=True
            ),
            mock.patch(
                "harness.updater.fetch_latest_release",
                return_value={"tag_name": "v0.20.3"},
            ),
        ):
            report = run_self_check(self.config, force=True)
        self.assertEqual(report["failures"], 0)
        by_name = {c["name"]: c for c in report["checks"]}
        self.assertEqual(by_name["Secrets backend"]["status"], "pass")
        self.assertEqual(by_name["Update check"]["status"], "pass")
        self.assertEqual(by_name["Stores writable"]["status"], "pass")
        # The macOS-only check did not run on Linux: neutral, not green.
        self.assertEqual(
            by_name["macOS update tooling"]["status"], "not-verified"
        )

    def test_no_keychain_on_linux_is_not_verified_not_a_failure(self):
        with (
            mock.patch(
                "harness.secrets.keychain_available", return_value=False
            ),
            mock.patch(
                "harness.updater.fetch_latest_release",
                return_value={"tag_name": "v0.20.3"},
            ),
        ):
            report = run_self_check(self.config, force=True)
        by_name = {c["name"]: c for c in report["checks"]}
        self.assertEqual(
            by_name["Secrets backend"]["status"], "not-verified"
        )
        self.assertEqual(report["failures"], 0)

    def test_no_keychain_on_mac_is_a_failure(self):
        with (
            mock.patch(
                "harness.secrets.keychain_available", return_value=False
            ),
            mock.patch(
                "harness.updater.fetch_latest_release",
                return_value={"tag_name": "v0.20.3"},
            ),
            mock.patch.object(sys, "platform", "darwin"),
            mock.patch("shutil.which", return_value="/usr/bin/hdiutil"),
        ):
            report = run_self_check(self.config, force=True)
        by_name = {c["name"]: c for c in report["checks"]}
        self.assertEqual(by_name["Secrets backend"]["status"], "fail")
        self.assertIn("secrets status", by_name["Secrets backend"]["action"])
        self.assertEqual(report["failures"], 1)

    def test_unreachable_update_feed_is_a_failure(self):
        with (
            mock.patch(
                "harness.secrets.keychain_available", return_value=True
            ),
            mock.patch(
                "harness.updater.fetch_latest_release", return_value=None
            ),
        ):
            report = run_self_check(self.config, force=True)
        by_name = {c["name"]: c for c in report["checks"]}
        self.assertEqual(by_name["Update check"]["status"], "fail")
        self.assertIn("github.com", by_name["Update check"]["action"])
        self.assertEqual(report["failures"], 1)

    def test_unwritable_stores_dir_is_a_failure(self):
        blocker = os.path.join(self._tmpdir.name, "blocker")
        with open(blocker, "w", encoding="utf-8") as f:
            f.write("not a directory")
        bad_config = _config(
            os.path.join(self._tmpdir.name, "blocker")
        )
        with (
            mock.patch(
                "harness.secrets.keychain_available", return_value=True
            ),
            mock.patch(
                "harness.updater.fetch_latest_release",
                return_value={"tag_name": "v0.20.3"},
            ),
        ):
            report = run_self_check(bad_config, force=True)
        by_name = {c["name"]: c for c in report["checks"]}
        self.assertEqual(by_name["Stores writable"]["status"], "fail")
        self.assertEqual(report["failures"], 1)

    def test_missing_hdiutil_on_mac_is_a_failure(self):
        with (
            mock.patch(
                "harness.secrets.keychain_available", return_value=True
            ),
            mock.patch(
                "harness.updater.fetch_latest_release",
                return_value={"tag_name": "v0.20.3"},
            ),
            mock.patch.object(sys, "platform", "darwin"),
            mock.patch("shutil.which", return_value=None),
        ):
            report = run_self_check(self.config, force=True)
        by_name = {c["name"]: c for c in report["checks"]}
        self.assertEqual(by_name["macOS update tooling"]["status"], "fail")
        self.assertEqual(report["failures"], 1)

    def test_a_raising_check_reports_fail_and_never_propagates(self):
        with (
            mock.patch(
                "harness.secrets.keychain_available",
                side_effect=RuntimeError("boom"),
            ),
            mock.patch(
                "harness.updater.fetch_latest_release",
                return_value={"tag_name": "v0.20.3"},
            ),
        ):
            report = run_self_check(self.config, force=True)
        by_name = {c["name"]: c for c in report["checks"]}
        self.assertEqual(by_name["Secrets backend"]["status"], "fail")
        self.assertIn("boom", by_name["Secrets backend"]["detail"])

    def test_result_is_cached_per_process_until_forced(self):
        with (
            mock.patch(
                "harness.secrets.keychain_available", return_value=True
            ),
            mock.patch(
                "harness.updater.fetch_latest_release",
                return_value={"tag_name": "v0.20.3"},
            ) as fetch,
        ):
            first = run_self_check(self.config, force=True)
            second = run_self_check(self.config)
            third = run_self_check(self.config, force=True)
        self.assertIs(first, second)
        self.assertIsNot(first, third)
        self.assertEqual(fetch.call_count, 2)

    def test_build_state_carries_the_probe(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Config.from_env()
            config.approvals_file = os.path.join(tmp, "approvals.json")
            config.memory_file = os.path.join(tmp, "memory.json")
            config.schedules_file = os.path.join(tmp, "schedules.json")
            config.escalations_file = os.path.join(tmp, "escalations.json")
            config.mcp_servers_file = os.path.join(
                tmp, "mcp-servers.json"
            )
            queue = ApprovalQueue(config.approvals_file)
            with (
                mock.patch(
                    "harness.secrets.keychain_available",
                    return_value=True,
                ),
                mock.patch(
                    "harness.updater.fetch_latest_release",
                    return_value={"tag_name": "v0.20.3"},
                ),
            ):
                state = build_state(queue, config)
        self.assertIn("self_check", state)
        self.assertEqual(state["self_check"]["failures"], 0)
        self.assertEqual(len(state["self_check"]["checks"]), 4)


if __name__ == "__main__":
    unittest.main()
