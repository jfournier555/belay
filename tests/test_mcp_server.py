"""Tests for Belay as an MCP server (v0.19.0): tool listing, agent runs
queue drafts, approval decisions go through the same choke point, and
the server speaks MCP over stdio.

These run the full loop with stub tools and the stub LLM, so no network
and no credentials are needed. The stdio smoke test spawns the real
server as a subprocess and talks JSON-RPC to it.
"""

import asyncio
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from harness import __version__
from harness.config import Config
from harness.mcp_server import (
    approve_draft,
    list_agents,
    list_approvals,
    mcp,
    reject_draft,
    run_agent,
)
from harness.run import main

REPO_ROOT = Path(__file__).resolve().parent.parent

TOOL_NAMES = [
    "belay_list_agents",
    "belay_run_agent",
    "belay_list_approvals",
    "belay_approve_draft",
    "belay_reject_draft",
]


class _McpServerCase(unittest.TestCase):
    """Temp store files + stub mode for every test, restored after."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._saved = {}
        for key, name in (
            ("HARNESS_APPROVALS_FILE", "approvals.json"),
            ("HARNESS_MEMORY_FILE", "memory.json"),
            ("HARNESS_ESCALATIONS_FILE", "escalations.json"),
            ("HARNESS_MCP_SERVERS_FILE", "mcp-servers.json"),
        ):
            self._saved[key] = os.environ.get(key)
            os.environ[key] = os.path.join(self.tmp.name, name)
        self._saved["HARNESS_STUB"] = os.environ.get("HARNESS_STUB")
        os.environ["HARNESS_STUB"] = "1"
        self.config = Config.from_env()

    def tearDown(self):
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.tmp.cleanup()


class TestListAgents(_McpServerCase):
    def test_lists_twenty_two_agents(self):
        result = list_agents()
        self.assertEqual(len(result["agents"]), 28)
        names = [a["name"] for a in result["agents"]]
        self.assertIn("briefer", names)
        self.assertIn("renewal-desk", names)
        self.assertIn("salesforce-updater", names)
        for agent in result["agents"]:
            self.assertTrue(agent["display_name"])
            self.assertTrue(agent["description"])
            self.assertTrue(agent["implemented"])

    def test_server_exposes_five_tools(self):
        tools = asyncio.run(mcp.list_tools())
        self.assertEqual(sorted(t.name for t in tools), sorted(TOOL_NAMES))
        by_name = {t.name: t for t in tools}
        self.assertIn("agent", by_name["belay_run_agent"].description)
        self.assertIn("approval", by_name["belay_list_approvals"].description)


class TestRunAgent(_McpServerCase):
    def test_run_queues_a_draft(self):
        result = run_agent(self.config, agent="briefer", account="Acme Corp")
        self.assertEqual(result["agent"], "briefer")
        self.assertEqual(result["status"], "pending")
        self.assertTrue(result["draft_id"].startswith("appr-"))
        self.assertIn("salesforce_get_account", result["sources"])
        pending = list_approvals(self.config)["pending"]
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["id"], result["draft_id"])
        self.assertEqual(pending[0]["agent"], "briefer")
        self.assertFalse(pending[0]["has_writes"])

    def test_run_with_text_and_stub_flag(self):
        result = run_agent(
            self.config,
            agent="briefer",
            account="Acme Corp",
            text="prep for the Acme QBR",
            stub=True,
        )
        self.assertEqual(result["agent"], "briefer")
        self.assertTrue(result["draft_id"])

    def test_run_unknown_agent_fails(self):
        with self.assertRaises(ValueError) as caught:
            run_agent(self.config, agent="nope", account="Acme Corp")
        self.assertIn("nope", str(caught.exception))

    def test_run_without_account_fails(self):
        with self.assertRaises(ValueError):
            run_agent(self.config, agent="briefer", account="")

    def test_run_updater_with_change_queues_write_draft(self):
        result = run_agent(
            self.config,
            agent="salesforce-updater",
            account="Acme Corp",
            changes=["stage 006STUB000000001 Closed Won"],
        )
        self.assertEqual(result["agent"], "salesforce-updater")
        self.assertTrue(result["draft_id"])
        pending = list_approvals(self.config)["pending"]
        self.assertEqual(len(pending), 1)
        self.assertTrue(pending[0]["has_writes"])

    def test_run_bad_change_spec_fails_before_running(self):
        with self.assertRaises(ValueError) as caught:
            run_agent(
                self.config,
                agent="salesforce-updater",
                account="Acme Corp",
                changes=["not a change spec"],
            )
        self.assertIn("Bad change spec", str(caught.exception))
        self.assertEqual(list_approvals(self.config)["pending"], [])


class TestApprovals(_McpServerCase):
    def _queue_briefer(self):
        return run_agent(self.config, agent="briefer", account="Acme Corp")

    def test_approve_read_only_draft(self):
        draft = self._queue_briefer()
        result = approve_draft(self.config, item_id=draft["draft_id"])
        self.assertEqual(result["status"], "approved")
        self.assertEqual(result["writes"], 0)
        self.assertEqual(result["execution"], [])
        self.assertEqual(list_approvals(self.config)["pending"], [])

    def test_approve_write_draft_executes_through_stub(self):
        draft = run_agent(
            self.config,
            agent="salesforce-updater",
            account="Acme Corp",
            changes=["stage 006STUB000000001 Closed Won"],
        )
        result = approve_draft(self.config, item_id=draft["draft_id"])
        self.assertEqual(result["status"], "approved")
        self.assertEqual(result["writes"], 1)
        self.assertEqual(len(result["execution"]), 1)
        self.assertTrue(result["execution"][0]["success"])

    def test_reject_draft(self):
        draft = self._queue_briefer()
        result = reject_draft(self.config, item_id=draft["draft_id"], note="no")
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(list_approvals(self.config)["pending"], [])

    def test_approve_unknown_id_fails(self):
        with self.assertRaises(ValueError) as caught:
            approve_draft(self.config, item_id="appr-nope")
        self.assertIn("appr-nope", str(caught.exception))

    def test_reject_unknown_id_fails(self):
        with self.assertRaises(ValueError):
            reject_draft(self.config, item_id="appr-nope")


class TestCli(_McpServerCase):
    def test_mcp_in_help(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            with self.assertRaises(SystemExit) as caught:
                main(["--help"])
        self.assertEqual(caught.exception.code, 0)
        self.assertIn("mcp", buf.getvalue())

    def test_mcp_dispatches_to_server_main(self):
        with mock.patch(
            "harness.mcp_server.main", return_value=0
        ) as server_main:
            code = main(["mcp"])
        self.assertEqual(code, 0)
        server_main.assert_called_once_with()


class TestStdioServer(_McpServerCase):
    """The real server over stdio: initialize, list tools, call one."""

    def _send(self, proc, msg_id, method, params):
        proc.stdin.write(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "method": method,
                    "params": params,
                }
            )
            + "\n"
        )
        proc.stdin.flush()

    def _read_until(self, proc, msg_id, timeout=20):
        deadline = time.time() + timeout
        while time.time() < deadline:
            line = proc.stdout.readline()
            if not line:
                break
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if msg.get("id") == msg_id:
                return msg
        raise AssertionError("no response for id %s" % msg_id)

    def test_stdio_initialize_list_and_call(self):
        env = dict(os.environ)
        proc = subprocess.Popen(
            [sys.executable, "-m", "harness.mcp_server"],
            cwd=str(REPO_ROOT),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        try:
            self._send(
                proc,
                1,
                "initialize",
                {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "test", "version": "0"},
                },
            )
            init = self._read_until(proc, 1)
            self.assertIn("result", init)
            proc.stdin.write(
                json.dumps(
                    {"jsonrpc": "2.0", "method": "notifications/initialized"}
                )
                + "\n"
            )
            proc.stdin.flush()
            self._send(proc, 2, "tools/list", {})
            listed = self._read_until(proc, 2)
            names = sorted(
                t["name"] for t in listed["result"]["tools"]
            )
            self.assertEqual(names, sorted(TOOL_NAMES))
            self._send(
                proc,
                3,
                "tools/call",
                {"name": "belay_list_agents", "arguments": {}},
            )
            called = self._read_until(proc, 3)
            result = called["result"]
            if "structuredContent" in result:
                payload = result["structuredContent"]
            else:
                payload = json.loads(result["content"][0]["text"])
            agents = payload["agents"] if isinstance(payload, dict) else payload
            self.assertEqual(len(agents), 28)
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                try:
                    stream.close()
                except Exception:
                    pass


if __name__ == "__main__":
    unittest.main()
