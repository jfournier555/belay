"""Tests for the LLM ready indicator (v0.20.10).

The header dot mirrors the get_llm chain with light probes only:
stub is amber, a configured hosted provider is green but honestly
"configured, not live-verified", Ollama is green only when
reachable with the configured model pulled, red when down or the
model is missing, amber unknown when the model list does not
answer. No generation call is ever made to check.
"""

import os
import tempfile
import unittest

from fastapi.testclient import TestClient

from harness import ApprovalQueue, Config
from harness.dashboard import create_app, llm_readiness


def _config(**kwargs):
    kwargs.setdefault("stub_mode", False)
    return Config(**kwargs)


class TestLlmReadiness(unittest.TestCase):
    def test_stub_is_amber_and_labeled(self):
        result = llm_readiness(_config(stub_mode=True))
        self.assertEqual(result["status"], "stub")
        self.assertEqual(result["dot"], "amber")
        self.assertEqual(result["model"], "stub")
        self.assertIn("sample drafts", result["detail"])

    def test_hosted_provider_configured_is_green_not_verified(self):
        result = llm_readiness(
            _config(
                llm_base_url="https://api.example.invalid/v1",
                llm_api_key="test-key-not-a-secret",
                llm_model="some-model",
            )
        )
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["dot"], "green")
        self.assertEqual(result["model"], "some-model")
        self.assertIn("not live-verified", result["detail"])
        # The key value never leaves in the payload.
        self.assertNotIn("test-key-not-a-secret", str(result))

    def test_ollama_ready_when_model_pulled(self):
        result = llm_readiness(
            _config(llm_model="llama3.1:8b"),
            reachable_fn=lambda url: True,
            models_fn=lambda url: ["llama3.1:8b", "qwen2.5:7b"],
        )
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["dot"], "green")
        self.assertEqual(result["provider_label"], "Ollama")

    def test_ollama_down_is_red(self):
        result = llm_readiness(
            _config(llm_api_key=""),
            reachable_fn=lambda url: False,
            models_fn=lambda url: [],
        )
        self.assertEqual(result["status"], "down")
        self.assertEqual(result["dot"], "red")
        self.assertIn("not reachable", result["detail"])

    def test_ollama_model_missing_is_red_with_pull_hint(self):
        result = llm_readiness(
            _config(llm_api_key="", llm_model="llama3.1:8b"),
            reachable_fn=lambda url: True,
            models_fn=lambda url: ["qwen2.5:7b"],
        )
        self.assertEqual(result["status"], "down")
        self.assertEqual(result["dot"], "red")
        self.assertIn("ollama pull llama3.1:8b", result["detail"])

    def test_model_list_not_answering_is_amber_unknown(self):
        result = llm_readiness(
            _config(llm_api_key=""),
            reachable_fn=lambda url: True,
            models_fn=lambda url: None,
        )
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["dot"], "amber")

    def test_hosted_fallback_when_ollama_down(self):
        result = llm_readiness(
            _config(llm_api_key="test-key-not-a-secret"),
            reachable_fn=lambda url: False,
            models_fn=lambda url: [],
        )
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["dot"], "green")
        self.assertIn("Ollama is not reachable", result["detail"])
        self.assertNotIn("test-key-not-a-secret", str(result))


class TestLlmStatusEndpoint(unittest.TestCase):
    def test_endpoint_reports_stub_and_header_polls_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            queue = ApprovalQueue(os.path.join(tmp, "approvals.json"))
            app = create_app(_config(stub_mode=True), queue)
            client = TestClient(
                app, headers={"X-Belay-Token": app.state.csrf_token}
            )
            res = client.get("/api/llm-status")
            self.assertEqual(res.status_code, 200)
            body = res.json()
            self.assertEqual(body["status"], "stub")
            self.assertEqual(body["dot"], "amber")
            index = client.get("/")
            self.assertIn('id="llm-dot"', index.text)
            self.assertIn('fetch("/api/llm-status")', index.text)
            self.assertIn("15000", index.text)


if __name__ == "__main__":
    unittest.main()
