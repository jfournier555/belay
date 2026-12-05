"""Tests for Ask Belay: intent classification, RAG answers with source
links, and the one-click handoff to a draft job (v0.20.0).

Runs against the stub registry and stub LLM: no credentials, no
network. The answer text comes from the stub, but the wiring (gather,
sources, links, handoff routing) is what is under test.
"""

import unittest

from harness.ask import AskAnswer, ask, answer_question, classify_intent, handoff_to_draft
from harness.llm import StubLLM
from harness.registry import Tool, ToolRegistry
from harness.summarizer import TokenBudget


def _registry() -> ToolRegistry:
    """A registry with the stub tools the ask path gathers from."""
    registry = ToolRegistry(crm="salesforce")
    registry.register(
        Tool(
            name="salesforce_get_account",
            description="Get an account record.",
            handler=lambda **kw: {"name": kw.get("account"), "health": 85},
        )
    )
    return registry


class TestClassifyIntent(unittest.TestCase):
    def test_question_words(self):
        self.assertEqual(classify_intent("What is the renewal date?"), "question")
        self.assertEqual(classify_intent("When does the contract end"), "question")
        self.assertEqual(classify_intent("Show me the health score"), "question")

    def test_work_words(self):
        self.assertEqual(classify_intent("Draft a renewal plan"), "work")
        self.assertEqual(classify_intent("Write a check-in email"), "work")
        self.assertEqual(classify_intent("Prepare an EBR deck"), "work")

    def test_empty_is_question(self):
        self.assertEqual(classify_intent(""), "question")

    def test_plain_statement_without_work_verb_is_question(self):
        self.assertEqual(classify_intent("Acme Corp health"), "question")


class TestAnswerQuestion(unittest.TestCase):
    def setUp(self):
        self.llm = StubLLM()
        self.budget = TokenBudget(None)

    def test_answer_returns_text_and_sources(self):
        registry = _registry()
        answer = answer_question(
            "What is the health of Acme Corp?",
            registry,
            self.llm,
            self.budget,
            {"text": "What is the health of Acme Corp?", "account": "Acme Corp"},
        )
        self.assertIn("STUB DRAFT", answer.text)
        self.assertTrue(answer.sources)

    def test_answer_without_account_gathers_nothing(self):
        registry = ToolRegistry(crm="salesforce")
        answer = answer_question(
            "What is a renewal?",
            registry,
            self.llm,
            self.budget,
            {"text": "What is a renewal?"},
        )
        self.assertIn("STUB DRAFT", answer.text)
        self.assertEqual(answer.sources, [])


class TestHandoff(unittest.TestCase):
    def test_handoff_routes_to_agent(self):
        answer = AskAnswer(text="some answer", sources=[], links=[])
        handoff = handoff_to_draft(
            "Draft a renewal plan for Acme Corp",
            answer,
            {"text": "Draft a renewal plan for Acme Corp", "account": "Acme Corp"},
        )
        self.assertEqual(handoff.job["agent"], "renewal-desk")
        self.assertIn("renewal-desk", handoff.reason)
        self.assertEqual(handoff.job["text"], "Draft a renewal plan for Acme Corp")
        self.assertIn("some answer", handoff.job["ask_context"])

    def test_handoff_without_match_falls_back_to_briefer(self):
        answer = AskAnswer(text="", sources=[], links=[])
        handoff = handoff_to_draft(
            "blorp fizzle wobble",
            answer,
            {"text": "blorp fizzle wobble"},
        )
        self.assertEqual(handoff.job["agent"], "briefer")


class TestAsk(unittest.TestCase):
    def setUp(self):
        self.llm = StubLLM()
        self.budget = TokenBudget(None)

    def test_question_kind(self):
        registry = _registry()
        kind, result = ask(
            "What is the health of Acme Corp?",
            registry,
            self.llm,
            self.budget,
            {"text": "What is the health of Acme Corp?", "account": "Acme Corp"},
        )
        self.assertEqual(kind, "question")
        self.assertIsInstance(result, AskAnswer)

    def test_work_kind(self):
        registry = _registry()
        kind, result = ask(
            "Draft a renewal plan for Acme Corp",
            registry,
            self.llm,
            self.budget,
            {"text": "Draft a renewal plan for Acme Corp", "account": "Acme Corp"},
        )
        self.assertEqual(kind, "work")
        self.assertEqual(result.job["agent"], "renewal-desk")


if __name__ == "__main__":
    unittest.main()
