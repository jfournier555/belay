"""Tests for the token ledger (harness/usage_logger.py + GuardedLLM).

Measured counts come from the provider's usage block when present;
otherwise the chars/4 estimate is recorded and marked estimated.
Local means an Ollama endpoint, any other endpoint is cloud, the
stub is its own class. The summary and the `belay tokens` receipt
carry call counts and token counts only.
"""

import contextlib
import io
import json
import os
import tempfile
import unittest
from unittest import mock

import httpx

from harness.config import Config
from harness.llm import GuardedLLM, OpenAICompatibleLLM, StubLLM, wrap_llm
from harness.run import execute_job, main as run_main
from harness.usage_logger import (
    UsageLogger,
    UsageRecord,
    classify_base_url,
    format_token_receipt,
    token_ledger_summary,
)


class FakeLLM:
    model = "fake-1"
    base_url = "https://api.example.com/v1"

    def __init__(self, reply="hello back", usage=None, base_url=None, model=None):
        self.reply = reply
        self.last_usage = usage
        if base_url is not None:
            self.base_url = base_url
        if model is not None:
            self.model = model

    def complete(self, prompt, system=None, model=None, temperature=None):
        return self.reply


class _LedgerCase(unittest.TestCase):
    def setUp(self):
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith("BELAY_PRIVACY_MODE")
            and k not in ("BELAY_USAGE_FILE", "HARNESS_USAGE_FILE")
        }
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "usage.json")


class TestLedgerAccounting(_LedgerCase):
    def test_measured_vs_estimated(self):
        measured = GuardedLLM(
            FakeLLM(usage={"tokens_in": 111, "tokens_out": 22}),
            usage_file=self.path,
            agent="renewal-desk",
        )
        measured.complete("Account: Acme Corp, draft the renewal please.")
        estimated = GuardedLLM(
            FakeLLM(usage=None), usage_file=self.path, agent="briefer"
        )
        estimated.complete("Draft a brief for the account team today please.")

        summary = token_ledger_summary(self.path)
        self.assertEqual(summary["calls"], 2)
        self.assertEqual(summary["measured_calls"], 1)
        self.assertEqual(summary["estimated_calls"], 1)
        self.assertEqual(summary["measured"]["tokens_in"], 111)
        self.assertEqual(summary["measured"]["tokens_out"], 22)
        self.assertGreater(summary["estimated"]["tokens_in"], 0)
        self.assertEqual(
            summary["tokens_total"],
            summary["measured"]["tokens_total"]
            + summary["estimated"]["tokens_total"],
        )
        records = UsageLogger(self.path).read_all()
        self.assertFalse(records[0]["estimated"])
        self.assertTrue(records[1]["estimated"])
        self.assertEqual(records[0]["privacy_mode"], "strict")

    def test_cloud_local_and_stub_call_counting(self):
        cloud = GuardedLLM(
            FakeLLM(usage={"tokens_in": 10, "tokens_out": 5}),
            usage_file=self.path,
            agent="renewal-desk",
        )
        cloud.complete("hi there, draft this")
        local = GuardedLLM(
            FakeLLM(
                usage={"tokens_in": 20, "tokens_out": 7},
                base_url="http://localhost:11434/v1",
                model="llama3.1:8b",
            ),
            usage_file=self.path,
            agent="briefer",
        )
        local.complete("hi there, brief this")
        stub = GuardedLLM(StubLLM(), usage_file=self.path, agent="briefer")
        stub.complete("Task: brief\n\nContext:\n- account: Acme Corp\n")

        summary = token_ledger_summary(self.path)
        self.assertEqual(summary["cloud_calls"], 1)
        self.assertEqual(summary["local_calls"], 1)
        self.assertEqual(summary["stub_calls"], 1)
        self.assertEqual(summary["by_route_class"]["cloud"]["tokens_in"], 10)
        self.assertEqual(summary["by_route_class"]["local"]["tokens_in"], 20)
        self.assertEqual(summary["by_agent"]["briefer"]["calls"], 2)
        self.assertEqual(summary["by_model"]["llama3.1:8b"]["calls"], 1)
        self.assertEqual(summary["by_route"]["CLOUD"]["calls"], 1)
        self.assertEqual(summary["by_route"]["LOCAL"]["calls"], 1)

    def test_classify_base_url(self):
        self.assertEqual(classify_base_url("http://localhost:11434/v1"), "local")
        self.assertEqual(classify_base_url("http://192.168.1.5:11434/v1"), "local")
        self.assertEqual(classify_base_url("https://api.openai.com/v1"), "cloud")
        self.assertEqual(classify_base_url("http://localhost:8000/v1"), "cloud")
        self.assertEqual(classify_base_url(None), "unknown")
        self.assertEqual(classify_base_url(""), "unknown")

    def test_model_override_is_recorded(self):
        guarded = GuardedLLM(
            FakeLLM(usage={"tokens_in": 3, "tokens_out": 2}),
            usage_file=self.path,
            agent="ask",
        )
        guarded.complete("question text here", model="squad-model:7b")
        summary = token_ledger_summary(self.path)
        self.assertIn("squad-model:7b", summary["by_model"])
        self.assertIn("ask", summary["by_agent"])

    def test_ledger_write_failure_never_breaks_a_draft(self):
        # A directory where the file should be: the append fails,
        # the completion still returns.
        logger = UsageLogger(self.tmp.name)
        guarded = GuardedLLM(FakeLLM(reply="draft text"), usage_logger=logger)
        self.assertEqual(guarded.complete("prompt text"), "draft text")

    def test_wrap_llm_idempotent_and_config_wired(self):
        config = Config(
            privacy_mode="secrets_only",
            usage_file=self.path,
        )
        fake = FakeLLM(usage={"tokens_in": 5, "tokens_out": 5})
        guarded = wrap_llm(fake, config, agent="briefer")
        self.assertIs(wrap_llm(guarded, config, agent="ask"), guarded)
        self.assertEqual(guarded.agent, "ask")
        guarded.complete("Champion: Jane Smith, key sk-1234567890abcdefghij")
        records = UsageLogger(self.path).read_all()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["privacy_mode"], "secrets_only")
        self.assertEqual(records[0]["agent"], "ask")


class TestMeasuredUsageCapture(_LedgerCase):
    def _client_with_response(self, payload):
        def handler(request):
            return httpx.Response(200, json=payload)

        transport = httpx.MockTransport(handler)
        fake_http_client = lambda timeout, url: httpx.Client(  # noqa: E731
            timeout=timeout, transport=transport
        )
        return fake_http_client

    def test_usage_block_captured(self):
        payload = {
            "choices": [{"message": {"content": "hello back"}}],
            "usage": {"prompt_tokens": 123, "completion_tokens": 45},
        }
        with mock.patch(
            "harness.llm.http_client", self._client_with_response(payload)
        ):
            client = OpenAICompatibleLLM(
                api_key="test-key",
                base_url="https://example.invalid/v1",
                model="test-model",
            )
            guarded = GuardedLLM(client, usage_file=self.path, agent="briefer")
            self.assertEqual(guarded.complete("hi there"), "hello back")
        self.assertEqual(client.last_usage, {"tokens_in": 123, "tokens_out": 45})
        summary = token_ledger_summary(self.path)
        self.assertEqual(summary["measured_calls"], 1)
        self.assertEqual(summary["tokens_in"], 123)
        self.assertEqual(summary["tokens_out"], 45)
        self.assertEqual(summary["cloud_calls"], 1)

    def test_missing_usage_block_estimates_and_clears_stale(self):
        payload = {"choices": [{"message": {"content": "hello back"}}]}
        with mock.patch(
            "harness.llm.http_client", self._client_with_response(payload)
        ):
            client = OpenAICompatibleLLM(
                api_key="test-key",
                base_url="https://example.invalid/v1",
                model="test-model",
            )
            client.last_usage = {"tokens_in": 999, "tokens_out": 999}
            guarded = GuardedLLM(client, usage_file=self.path, agent="briefer")
            guarded.complete("hi there, a somewhat longer prompt for estimating")
        # The stale counts from a prior call are not reused.
        self.assertIsNone(client.last_usage)
        summary = token_ledger_summary(self.path)
        self.assertEqual(summary["estimated_calls"], 1)
        self.assertEqual(summary["measured_calls"], 0)
        self.assertNotEqual(summary["tokens_in"], 999)


class TestSummaryAndReceipt(_LedgerCase):
    def test_old_records_read_with_defaults(self):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(
                json.dumps(
                    {
                        "timestamp": "2026-12-01T10:00:00",
                        "draft_id": "d1",
                        "agent": "risk-watcher",
                        "model": "llama3.1:8b",
                        "route": "LOCAL",
                        "tokens_in": 100,
                        "tokens_out": 200,
                        "reason": "local-first default",
                        "proof_failures": 0,
                    }
                )
                + "\n"
            )
        summary = token_ledger_summary(self.path)
        self.assertEqual(summary["calls"], 1)
        self.assertEqual(summary["local_calls"], 1)
        self.assertEqual(summary["measured_calls"], 1)
        self.assertEqual(summary["tokens_total"], 300)
        record = UsageRecord(
            timestamp="t", draft_id="", agent="a", model="m",
            route="LOCAL", tokens_in=1, tokens_out=2, reason="r",
        )
        self.assertFalse(record.estimated)
        self.assertEqual(record.route_class, "unknown")

    def test_empty_ledger_summary_and_receipt(self):
        summary = token_ledger_summary(self.path)
        self.assertEqual(summary["calls"], 0)
        receipt = format_token_receipt(summary)
        self.assertIn("No completions recorded yet.", receipt)

    def test_no_monetary_or_counterfactual_claims(self):
        guarded = GuardedLLM(
            FakeLLM(usage={"tokens_in": 10, "tokens_out": 5}),
            usage_file=self.path,
            agent="briefer",
        )
        guarded.complete("draft the brief please, thanks")
        summary = token_ledger_summary(self.path)
        receipt = format_token_receipt(summary)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(run_main(["tokens", "--file", self.path]), 0)
        cli_output = out.getvalue()
        self.assertIn("Token ledger", cli_output)
        self.assertIn("briefer", cli_output)

        def all_keys(node):
            if isinstance(node, dict):
                for key, value in node.items():
                    yield str(key)
                    yield from all_keys(value)

        banned = ("dollar", "saved", "saving", "would_have", "would-have", "cost", "price", "usd")
        for key in all_keys(summary):
            for word in banned:
                self.assertNotIn(word, key.lower())
        for text in (receipt, cli_output):
            lowered = text.lower()
            for word in banned + ("would have", "$"):
                self.assertNotIn(word, lowered)


class TestExecuteJobWiring(_LedgerCase):
    def test_execute_job_records_the_agent_completion(self):
        config = Config(
            stub_mode=True,
            approvals_file=os.path.join(self.tmp.name, "approvals.json"),
            memory_file=os.path.join(self.tmp.name, "memory.json"),
            usage_file=self.path,
        )
        item, draft, agent, _route = execute_job(
            config, {"agent": "briefer", "account": "Acme Corp", "text": "Acme Corp"}
        )
        self.assertEqual(agent.name, "briefer")
        self.assertTrue(item.id)
        # The stub saw placeholders; the queued draft is rehydrated.
        self.assertIn("Acme Corp", draft.text)
        summary = token_ledger_summary(self.path)
        self.assertEqual(summary["calls"], 1)
        self.assertEqual(summary["stub_calls"], 1)
        self.assertEqual(summary["estimated_calls"], 1)
        self.assertEqual(summary["by_agent"]["briefer"]["calls"], 1)


if __name__ == "__main__":
    unittest.main()
