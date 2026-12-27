"""Tests for implicit intent in Ask Belay (v0.20.7).

A statement of account trouble with no draft/write verb is work:
it routes to an agent, resolves its account against known accounts
(memory, queue), and lands a pending draft in the approval queue.
It never sends. A question about the same signal stays a question.
"""

import json
import os
import tempfile
import unittest

from harness.approvals import ApprovalQueue
from harness.ask import (
    ask,
    classify_intent,
    classify_intent_detail,
    implicit_signals,
    resolve_ask_account,
)
from harness.llm import StubLLM
from harness.registry import Tool, ToolRegistry
from harness.summarizer import TokenBudget


def _registry() -> ToolRegistry:
    registry = ToolRegistry(crm="salesforce")
    registry.register(
        Tool(
            name="salesforce_get_account",
            description="Get an account record.",
            handler=lambda **kw: {"name": kw.get("account"), "health": 40},
        )
    )
    return registry


class TestImplicitClassification(unittest.TestCase):
    def test_renewal_and_champion_is_work(self):
        text = "Cascade renews in 30 days and their champion just left"
        self.assertEqual(classify_intent(text), "work")
        intent, confidence, signals = classify_intent_detail(text)
        self.assertEqual(intent, "work")
        self.assertEqual(confidence, "medium")
        self.assertIn("renewal", signals)
        self.assertIn("champion", signals)

    def test_single_signal_is_low_confidence_work(self):
        intent, confidence, signals = classify_intent_detail(
            "Acme has gone dark"
        )
        self.assertEqual((intent, confidence), ("work", "low"))
        self.assertEqual(signals, ["silence"])

    def test_risk_signal(self):
        self.assertIn("risk", implicit_signals("Globex usage dropped hard"))
        self.assertEqual(
            classify_intent("Globex is at risk"), "work"
        )

    def test_question_about_a_signal_stays_a_question(self):
        self.assertEqual(
            classify_intent("When does Cascade renew?"), "question"
        )
        self.assertEqual(
            classify_intent("Did their champion leave?"), "question"
        )
        self.assertEqual(
            classify_intent("What happened with the champion departure?"),
            "question",
        )

    def test_plain_statement_still_question(self):
        self.assertEqual(classify_intent("Acme Corp health"), "question")


class TestAccountResolution(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.memory_file = os.path.join(self.tmp.name, "memory.json")
        with open(self.memory_file, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "Cascade Health": [
                        {
                            "id": "m1",
                            "account": "Cascade Health",
                            "agent": "briefer",
                            "draft_id": "a1",
                            "outcome": "approved",
                            "timestamp": "2026-12-01T00:00:00+00:00",
                            "excerpt": "brief",
                            "correction": "",
                            "note": None,
                        }
                    ]
                },
                f,
            )

    def test_known_account_from_memory(self):
        account, ambiguous = resolve_ask_account(
            "Cascade Health renews in 30 days",
            {"memory_file": self.memory_file},
        )
        self.assertEqual(account, "Cascade Health")
        self.assertFalse(ambiguous)

    def test_pronoun_only_resolves_to_nothing(self):
        account, ambiguous = resolve_ask_account(
            "their champion just left", {"memory_file": self.memory_file}
        )
        self.assertEqual(account, "")
        self.assertFalse(ambiguous)

    def test_explicit_account_wins(self):
        account, _ = resolve_ask_account(
            "their champion just left", {"account": "Cascade Health"}
        )
        self.assertEqual(account, "Cascade Health")


class TestImplicitAskQueues(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.approvals = os.path.join(self.tmp.name, "approvals.json")
        self.budget = TokenBudget(None)

    def test_implicit_work_lands_in_queue_pending(self):
        kind, result = ask(
            "Cascade renews in 30 days and their champion just left",
            _registry(),
            StubLLM(),
            self.budget,
            {
                "text": "Cascade renews in 30 days and their champion just left",
                "account": "Cascade",
                "approvals_file": self.approvals,
            },
        )
        self.assertEqual(kind, "work")
        self.assertIsNotNone(result.queued_item_id)
        pending = ApprovalQueue(self.approvals).list_pending()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0].id, result.queued_item_id)
        self.assertEqual(pending[0].status, "pending")
        self.assertIn("renewal", pending[0].job["implicit_signals"])
        # Champion departure outranks the renewal window, and the
        # signal beats a stray keyword match elsewhere.
        self.assertEqual(pending[0].agent, "champion-change")

    def test_implicit_without_account_queues_nothing(self):
        kind, result = ask(
            "their champion just left",
            _registry(),
            StubLLM(),
            self.budget,
            {"approvals_file": self.approvals},
        )
        self.assertEqual(kind, "work")
        self.assertIsNone(result.queued_item_id)
        self.assertTrue(result.job.get("needs_account"))
        self.assertEqual(ApprovalQueue(self.approvals).list_pending(), [])

    def test_explicit_work_is_not_auto_queued(self):
        kind, result = ask(
            "Draft a renewal plan for Acme Corp",
            _registry(),
            StubLLM(),
            self.budget,
            {"account": "Acme Corp", "approvals_file": self.approvals},
        )
        self.assertEqual(kind, "work")
        self.assertIsNone(result.queued_item_id)
        self.assertEqual(ApprovalQueue(self.approvals).list_pending(), [])

    def test_signal_hint_routes_when_keywords_miss(self):
        # "gone dark" matches no agent keyword; the silence signal
        # hints risk-watcher instead of the briefer default.
        kind, result = ask(
            "Acme has gone dark",
            _registry(),
            StubLLM(),
            self.budget,
            {"account": "Acme"},
        )
        self.assertEqual(kind, "work")
        self.assertEqual(result.job["agent"], "risk-watcher")
        self.assertEqual(result.confidence, "low")


class _TieBreakLLM:
    """A real-client-shaped fake that picks an agent by name."""

    base_url = "https://example.invalid/v1"
    model = "fake"
    last_usage = None

    def __init__(self):
        self.calls = 0

    def complete(self, prompt, system=None, model=None, temperature=None):
        self.calls += 1
        return "champion-change"


class TestRouterTieBreakerWired(unittest.TestCase):
    def test_tie_breaker_model_is_consulted(self):
        # "renewal" scores for renewal-desk, "risk" for
        # risk-watcher: a keyword tie. Under Ask less (the legacy
        # preset, floor off) the router model breaks it; under the
        # Balanced default the same tie is a clarifying question
        # and the model is not consulted (v0.20.10, covered in
        # tests/test_router_confidence.py).
        from harness.ask import AskAnswer, handoff_to_draft

        llm = _TieBreakLLM()
        handoff = handoff_to_draft(
            "renewal risk for Acme",
            AskAnswer(text="", sources=[], links=[]),
            {"account": "Acme", "router_ask_preset": "ask_less"},
            llm=llm,
        )
        self.assertGreaterEqual(llm.calls, 1)
        self.assertEqual(handoff.job["agent"], "champion-change")

    def test_stub_never_breaks_ties(self):
        kind, result = ask(
            "Acme has gone dark",
            _registry(),
            StubLLM(),
            TokenBudget(None),
            {"account": "Acme"},
        )
        self.assertEqual(kind, "work")
        self.assertEqual(result.job["agent"], "risk-watcher")


if __name__ == "__main__":
    unittest.main()
