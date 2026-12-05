"""Tests for the LLM router and usage logger (v0.20.0).

The router is local-first with five escalation rules: user override,
token length, task type, JSON malformation, proof-checklist failure.
The usage logger is append-only JSON lines with totals by model and
route. No network is needed: the router is pure logic, the logger
writes to a temp file.
"""

import json
import os
import tempfile
import unittest

from harness.llm import StubLLM
from harness.llm_router import (
    COMPLEX_TASKS,
    SIMPLE_TASKS,
    RouteDecision,
    RouterConfig,
    classify_task_type,
    complete_with_fallback,
    count_tokens,
    route_request,
    validate_json,
)
from harness.usage_logger import UsageLogger, UsageRecord


class TestRouteRequest(unittest.TestCase):
    def test_simple_task_stays_local(self):
        result = route_request("summarize this email thread")
        self.assertEqual(result.decision, RouteDecision.LOCAL)
        self.assertEqual(result.model, "llama3.1:8b")

    def test_complex_task_goes_cloud(self):
        result = route_request("draft an EBR deck with slides")
        self.assertEqual(result.decision, RouteDecision.CLOUD)
        self.assertIn("complex task type", result.reason)

    def test_token_length_triggers_cloud(self):
        long_prompt = "word " * 10000  # ~12500 tokens at 1 per 4 chars
        result = route_request(long_prompt)
        self.assertEqual(result.decision, RouteDecision.CLOUD)
        self.assertIn("token length", result.reason)

    def test_token_length_stays_local_under_threshold(self):
        result = route_request("short prompt")
        self.assertEqual(result.decision, RouteDecision.LOCAL)

    def test_user_override_forces_cloud(self):
        config = RouterConfig(force_cloud=True)
        result = route_request("short prompt", config=config)
        self.assertEqual(result.decision, RouteDecision.CLOUD)
        self.assertIn("user override", result.reason)

    def test_allow_cloud_false_keeps_local(self):
        config = RouterConfig(allow_cloud=False)
        result = route_request("draft an EBR deck with slides", config=config)
        self.assertEqual(result.decision, RouteDecision.LOCAL)

    def test_explicit_task_type_wins(self):
        result = route_request("anything", task_type="champion-finder")
        self.assertEqual(result.decision, RouteDecision.CLOUD)
        result = route_request("anything", task_type="crm-lookup")
        self.assertEqual(result.decision, RouteDecision.LOCAL)


class TestClassifyTaskType(unittest.TestCase):
    def test_ebr_deck(self):
        self.assertEqual(
            classify_task_type("Build the EBR deck slides"), "ebr-deck"
        )

    def test_multi_account_risk(self):
        self.assertEqual(
            classify_task_type("Risk across the portfolio accounts"),
            "multi-account-risk",
        )

    def test_champion_finder(self):
        self.assertEqual(
            classify_task_type("Find the champion at Acme"), "champion-finder"
        )

    def test_summarize_email(self):
        self.assertEqual(
            classify_task_type("Summarize this email"), "summarize-email"
        )

    def test_crm_lookup(self):
        self.assertEqual(
            classify_task_type("What is the renewal date?"), "crm-lookup"
        )

    def test_general_fallback(self):
        self.assertEqual(classify_task_type("do something"), "general")


class TestValidateJson(unittest.TestCase):
    def test_valid_json(self):
        self.assertTrue(validate_json('{"a": 1}'))
        self.assertTrue(validate_json('{"a": 1}', {"required": ["a"]}))

    def test_invalid_json(self):
        self.assertFalse(validate_json("not json"))
        self.assertFalse(validate_json('{"a": 1}', {"required": ["b"]}))


class TestCountTokens(unittest.TestCase):
    def test_longer_text_counts_more(self):
        self.assertGreater(count_tokens("word " * 100), count_tokens("word"))


class TestCompleteWithFallback(unittest.TestCase):
    def setUp(self):
        self.llm = StubLLM()

    def test_local_completion_returns_local_route(self):
        text, result = complete_with_fallback(
            self.llm, "summarize this email thread"
        )
        self.assertEqual(result.decision, RouteDecision.LOCAL)
        self.assertIn("STUB DRAFT", text)

    def test_cloud_without_cloud_llm_falls_back_to_local(self):
        # Cloud requested but no cloud LLM supplied: the local LLM
        # answers and the route is corrected to LOCAL.
        text, result = complete_with_fallback(
            self.llm, "draft an EBR deck with slides"
        )
        self.assertEqual(result.decision, RouteDecision.LOCAL)
        self.assertIn("STUB DRAFT", text)

    def test_json_fallback_to_cloud(self):
        class JsonStubLLM:
            def complete(self, prompt, system=None, model=None):
                return "not json at all"

        class CloudLLM:
            def complete(self, prompt, system=None, model=None):
                return '{"ok": true}'

        text, result = complete_with_fallback(
            JsonStubLLM(),
            "give me json",
            cloud_llm=CloudLLM(),
            json_schema={"required": ["ok"]},
        )
        self.assertEqual(result.decision, RouteDecision.FALLBACK)
        self.assertEqual(text, '{"ok": true}')
        self.assertIn("json malformation", result.reason)

    def test_proof_failure_falls_back_to_cloud(self):
        from harness.agents.core import ProofItem

        class CloudLLM:
            def complete(self, prompt, system=None, model=None):
                return "cloud answer with overall severity and next step"

        checklist = [
            ProofItem("Mentions severity", keywords=["overall severity"]),
            ProofItem("Mentions next step", keywords=["next step"]),
        ]
        text, result = complete_with_fallback(
            self.llm,
            "draft a risk brief",
            cloud_llm=CloudLLM(),
            proof_checklist=checklist,
        )
        # The stub draft has neither keyword, so 2 items fail (>1),
        # and the cloud fallback fires.
        self.assertEqual(result.decision, RouteDecision.FALLBACK)
        self.assertEqual(text, "cloud answer with overall severity and next step")

    def test_proof_pass_keeps_local(self):
        from harness.agents.core import ProofItem

        checklist = [ProofItem("Anything", keywords=["stub"])]
        text, result = complete_with_fallback(
            self.llm,
            "summarize this email",
            proof_checklist=checklist,
        )
        self.assertEqual(result.decision, RouteDecision.LOCAL)


class TestUsageLogger(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".json")
        tmp.close()
        os.unlink(tmp.name)
        self.path = tmp.name
        self.logger = UsageLogger(self.path)

    def tearDown(self):
        if os.path.exists(self.path):
            os.unlink(self.path)

    def test_log_and_read(self):
        record = self.logger.log_completion(
            draft_id="d1",
            agent="risk-watcher",
            model="llama3.1:8b",
            route="LOCAL",
            tokens_in=100,
            tokens_out=200,
            reason="local-first default",
        )
        self.assertEqual(record.draft_id, "d1")
        records = self.logger.read_all()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["model"], "llama3.1:8b")

    def test_totals(self):
        self.logger.log_completion("d1", "a", "llama3.1:8b", "LOCAL", 100, 200, "r")
        self.logger.log_completion("d2", "b", "gpt-4o", "CLOUD", 300, 400, "r")
        totals = self.logger.totals()
        self.assertEqual(totals["records"], 2)
        self.assertEqual(totals["tokens_in"], 400)
        self.assertEqual(totals["tokens_out"], 600)
        self.assertEqual(totals["by_model"]["llama3.1:8b"], 1)
        self.assertEqual(totals["by_model"]["gpt-4o"], 1)
        self.assertEqual(totals["by_route"]["LOCAL"], 1)
        self.assertEqual(totals["by_route"]["CLOUD"], 1)

    def test_missing_file_reads_empty(self):
        logger = UsageLogger("/tmp/definitely-not-here-belay-usage.json")
        self.assertEqual(logger.read_all(), [])
        self.assertEqual(logger.totals()["records"], 0)

    def test_bad_line_is_skipped(self):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write("not json\n")
            f.write(json.dumps({"draft_id": "d1", "model": "m"}) + "\n")
        self.assertEqual(len(self.logger.read_all()), 1)


if __name__ == "__main__":
    unittest.main()
