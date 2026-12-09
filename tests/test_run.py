"""Tests for the CLI entry point (v1.0.0): version, help, and commands."""

import io
import os
import tempfile
import unittest
from contextlib import redirect_stdout

from harness import __version__
from harness.run import main


class TestCli(unittest.TestCase):
    def _run(self, argv):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(argv)
        return code, buf.getvalue()

    def test_version_flag_prints_package_version(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            with self.assertRaises(SystemExit) as caught:
                main(["--version"])
        self.assertEqual(caught.exception.code, 0)
        self.assertIn(__version__, buf.getvalue())

    def test_help_lists_all_commands(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            with self.assertRaises(SystemExit) as caught:
                main(["--help"])
        self.assertEqual(caught.exception.code, 0)
        for command in ("run", "agents", "tools", "approvals", "dashboard", "memory", "launch"):
            self.assertIn(command, buf.getvalue())

    def test_bare_run_launches_the_dashboard(self):
        # v1.16.0, decided: a bare `belay` with no subcommand launches
        # the dashboard instead of printing a usage error. The GUI is
        # the default; the CLI is the power-user path.
        from unittest import mock

        with mock.patch("harness.run.cmd_launch", return_value=0) as launch:
            code = main([])
        self.assertEqual(code, 0)
        launch.assert_called_once()
        self.assertEqual(launch.call_args[0][0].port, 8000)

    def test_launch_starts_server_and_blocks_on_it(self):
        from unittest import mock

        thread = mock.Mock()
        with mock.patch(
            "harness.launcher.launch_dashboard",
            return_value={
                "url": "http://127.0.0.1:8000",
                "up": True,
                "thread": thread,
            },
        ) as launch:
            code, out = self._run(["launch"])
        self.assertEqual(code, 0)
        launch.assert_called_once()
        self.assertEqual(launch.call_args.kwargs["port"], 8000)
        thread.join.assert_called_once()
        self.assertIn("Belay dashboard", out)

    def test_agents_lists_twenty_implemented(self):
        code, out = self._run(["agents"])
        self.assertEqual(code, 0)
        lines = [line for line in out.splitlines() if line.strip()]
        self.assertEqual(len(lines), 28)
        self.assertTrue(all("implemented" in line for line in lines))

    def test_tools_lists_all_connector_tools_in_stub(self):
        code, out = self._run(["tools", "--stub"])
        self.assertEqual(code, 0)
        lines = [line for line in out.splitlines() if line.strip()]
        self.assertEqual(len(lines), 34)
        for prefix in (
            "salesforce_",
            "slack_",
            "gong_",
            "hubspot_",
            "gmail_",
            "zoom_",
            "zendesk_",
            "linear_",
            "gcal_",
            "csv_",
        ):
            self.assertTrue(
                any(line.startswith(prefix) for line in lines),
                "no tool from %s" % prefix,
            )

    def test_unknown_agent_exits_nonzero(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["HARNESS_APPROVALS_FILE"] = os.path.join(
                tmp, "approvals.json"
            )
            try:
                code, _ = self._run(
                    [
                        "run",
                        "--agent",
                        "nope",
                        "--account",
                        "Acme Corp",
                        "--stub",
                    ]
                )
            finally:
                del os.environ["HARNESS_APPROVALS_FILE"]
        self.assertEqual(code, 1)

    def test_run_help_lists_value_finder_flags(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            with self.assertRaises(SystemExit) as caught:
                main(["run", "--help"])
        self.assertEqual(caught.exception.code, 0)
        self.assertIn("--hourly-rate", buf.getvalue())
        self.assertIn("--hours-saved", buf.getvalue())


class TestApplyPendingUpdate(unittest.TestCase):
    """The launch-time swap runs only for packaged installs and
    never breaks a launch."""

    def test_source_checkout_never_swaps(self):
        import harness.run as run_mod

        with unittest.mock.patch(
            "harness.paths.is_frozen", return_value=False
        ), unittest.mock.patch(
            "harness.updater.apply_staged_update"
        ) as apply:
            self.assertIsNone(run_mod._apply_pending_update())
            apply.assert_not_called()

    def test_frozen_install_applies_pending_update(self):
        import harness.run as run_mod

        with unittest.mock.patch(
            "harness.paths.is_frozen", return_value=True
        ), unittest.mock.patch(
            "harness.updater.apply_staged_update", return_value="updated"
        ):
            self.assertEqual(run_mod._apply_pending_update(), "updated")

    def test_nothing_staged_is_none(self):
        import harness.run as run_mod

        with unittest.mock.patch(
            "harness.paths.is_frozen", return_value=True
        ), unittest.mock.patch(
            "harness.updater.apply_staged_update", return_value="none"
        ):
            self.assertIsNone(run_mod._apply_pending_update())

    def test_swap_failure_never_breaks_launch(self):
        import harness.run as run_mod

        with unittest.mock.patch(
            "harness.paths.is_frozen", return_value=True
        ), unittest.mock.patch(
            "harness.updater.apply_staged_update",
            side_effect=OSError("boom"),
        ):
            self.assertIsNone(run_mod._apply_pending_update())


if __name__ == "__main__":
    unittest.main()
