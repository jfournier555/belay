"""Tests for belay doctor: read-only diagnostics, honest
not-verified states, exit code reflects failures."""

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

from harness import __version__
from harness.config import Config
from harness.registry import Tool, ToolRegistry
from harness.run import main
from harness.selfcheck import run_doctor
from harness.throttle import RateLimiter, TTLCache


def _config(tmp, **overrides):
    config = Config(
        approvals_file=os.path.join(tmp, "approvals.json"),
        memory_file=os.path.join(tmp, "memory.json"),
        schedules_file=os.path.join(tmp, "schedules.json"),
        mcp_servers_file=os.path.join(tmp, "mcp-servers.json"),
        escalations_file=os.path.join(tmp, "escalations.json"),
        sweep_file=os.path.join(tmp, "sweep.json"),
        audit_file=os.path.join(tmp, "audit.jsonl"),
        usage_file=os.path.join(tmp, "usage.json"),
        stub_mode=True,
    )
    for key, value in overrides.items():
        setattr(config, key, value)
    return config


def _by_name(report):
    return {c["name"]: c for c in report["checks"]}


class TestDoctor(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_stub_mode_report_shape_and_no_failures(self):
        report = run_doctor(_config(self.tmp.name))
        self.assertEqual(report["version"], __version__)
        self.assertEqual(report["failures"], 0)
        by_name = _by_name(report)
        self.assertEqual(by_name["Version"]["status"], "pass")
        self.assertIn(__version__, by_name["Version"]["detail"])
        # Missing stores and stub connectors are honest neutrals.
        self.assertEqual(
            by_name["Store: Approval queue"]["status"], "not-verified"
        )
        self.assertEqual(
            by_name["Connector: salesforce"]["status"], "not-verified"
        )
        self.assertEqual(
            by_name["Ollama / model"]["status"], "not-verified"
        )

    def test_corrupt_store_fails_and_is_not_repaired(self):
        config = _config(self.tmp.name)
        with open(config.approvals_file, "w", encoding="utf-8") as f:
            f.write("{not json")
        report = run_doctor(config)
        self.assertGreaterEqual(report["failures"], 1)
        by_name = _by_name(report)
        self.assertEqual(
            by_name["Store: Approval queue"]["status"], "fail"
        )
        # Read-only: the corrupt file is byte-identical after.
        with open(config.approvals_file, encoding="utf-8") as f:
            self.assertEqual(f.read(), "{not json")

    def test_healthy_stores_pass(self):
        config = _config(self.tmp.name)
        with open(config.approvals_file, "w", encoding="utf-8") as f:
            json.dump([], f)
        with open(config.audit_file, "w", encoding="utf-8") as f:
            f.write(json.dumps({"decision": "approved"}) + "\n")
        by_name = _by_name(run_doctor(config))
        self.assertEqual(by_name["Store: Approval queue"]["status"], "pass")
        self.assertEqual(by_name["Store: Audit log"]["status"], "pass")

    def test_stale_token_connector_fails(self):
        config = _config(
            self.tmp.name,
            stub_mode=False,
            salesforce_instance_url="https://example.salesforce.com",
            salesforce_access_token="stale",
        )
        registry = ToolRegistry(limiter=RateLimiter(0), cache=TTLCache(0))

        def handler(**kw):
            error = Exception("Session expired")
            error.status_code = 401
            raise error

        registry.register(
            Tool(
                name="salesforce_get_account",
                description="Get an account.",
                handler=handler,
            )
        )
        with self.assertRaises(Exception):
            registry.call("salesforce_get_account", account="Acme")
        by_name = _by_name(run_doctor(config, registry=registry))
        check = by_name["Connector: salesforce"]
        self.assertEqual(check["status"], "fail")
        self.assertIn("Stale", check["detail"])

    def test_ollama_unreachable_fails(self):
        config = _config(
            self.tmp.name,
            stub_mode=False,
            llm_base_url="http://localhost:11434/v1",
            llm_model="qwen3.5:9b",
        )
        report = run_doctor(config, models_probe=lambda base: None)
        check = _by_name(report)["Ollama / model"]
        self.assertEqual(check["status"], "fail")
        self.assertIn("unreachable", check["detail"])

    def test_ollama_model_not_pulled_fails(self):
        config = _config(
            self.tmp.name,
            stub_mode=False,
            llm_base_url="http://localhost:11434/v1",
            llm_model="qwen3.5:9b",
        )
        report = run_doctor(
            config, models_probe=lambda base: ["llama3.1:8b"]
        )
        check = _by_name(report)["Ollama / model"]
        self.assertEqual(check["status"], "fail")
        self.assertIn("not pulled", check["detail"])

    def test_ollama_up_and_model_pulled_passes(self):
        config = _config(
            self.tmp.name,
            stub_mode=False,
            llm_base_url="http://localhost:11434/v1",
            llm_model="qwen3.5:9b",
        )
        report = run_doctor(
            config, models_probe=lambda base: ["qwen3.5:9b"]
        )
        self.assertEqual(
            _by_name(report)["Ollama / model"]["status"], "pass"
        )

    def test_cli_exit_codes(self):
        env = {
            "HARNESS_APPROVALS_FILE": os.path.join(
                self.tmp.name, "approvals.json"
            ),
            "HARNESS_MEMORY_FILE": os.path.join(self.tmp.name, "memory.json"),
            "HARNESS_AUDIT_FILE": os.path.join(self.tmp.name, "audit.jsonl"),
            "HARNESS_SCHEDULES_FILE": os.path.join(
                self.tmp.name, "schedules.json"
            ),
            "HARNESS_MCP_SERVERS_FILE": os.path.join(
                self.tmp.name, "mcp-servers.json"
            ),
            "HARNESS_ESCALATIONS_FILE": os.path.join(
                self.tmp.name, "escalations.json"
            ),
            "HARNESS_SWEEP_FILE": os.path.join(self.tmp.name, "sweep.json"),
            "HARNESS_USAGE_FILE": os.path.join(self.tmp.name, "usage.json"),
        }
        with mock.patch.dict(os.environ, env):
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = main(["doctor", "--stub"])
            self.assertEqual(code, 0)
            self.assertIn("Belay %s" % __version__, buf.getvalue())
            with open(env["HARNESS_APPROVALS_FILE"], "w") as f:
                f.write("{corrupt")
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = main(["doctor", "--stub"])
            self.assertEqual(code, 1)
            self.assertIn("FAIL", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
