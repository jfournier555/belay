"""Tests for Ask Belay: intent classification, RAG answers with source
links, and the one-click handoff to a draft job (v0.20.0).

Memory from memory.json is injected into the Q&A prompt, and the
gather covers Slack and Zoom (v0.20.4).

Runs against the stub registry and stub LLM: no credentials, no
network. The answer text comes from the stub, but the wiring (gather,
sources, links, handoff routing) is what is under test.
"""

import json
import os
import tempfile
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


class TestAnswerQuestionMemory(unittest.TestCase):
    """v0.20.4: the Q&A prompt carries the account's memory."""

    def setUp(self):
        self.llm = StubLLM()
        self.budget = TokenBudget(None)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def _memory_path(self, account="Acme Corp"):
        path = os.path.join(self.tmp.name, "memory.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    account: [
                        {
                            "id": "mem-1",
                            "account": account,
                            "agent": "renewal-desk",
                            "draft_id": "appr-1",
                            "outcome": "approved",
                            "timestamp": "2026-12-06T00:00:00+00:00",
                            "excerpt": "MEMORY-MARKER renewal approved with a discount",
                            "correction": "",
                            "note": None,
                        }
                    ]
                },
                f,
            )
        return path

    def test_memory_text_reaches_the_answer(self):
        registry = _registry()
        answer = answer_question(
            "What did we decide for Acme Corp?",
            registry,
            self.llm,
            self.budget,
            {
                "text": "What did we decide for Acme Corp?",
                "account": "Acme Corp",
                "memory_file": self._memory_path(),
            },
        )
        self.assertIn("MEMORY-MARKER", answer.text)

    def test_memory_for_another_account_is_not_leaked(self):
        registry = _registry()
        answer = answer_question(
            "What did we decide for Beta Inc?",
            registry,
            self.llm,
            self.budget,
            {
                "text": "What did we decide for Beta Inc?",
                "account": "Beta Inc",
                "memory_file": self._memory_path(),
            },
        )
        self.assertNotIn("MEMORY-MARKER", answer.text)

    def test_no_memory_file_still_answers(self):
        registry = _registry()
        answer = answer_question(
            "What is the health of Acme Corp?",
            registry,
            self.llm,
            self.budget,
            {"text": "What is the health of Acme Corp?", "account": "Acme Corp"},
        )
        self.assertIn("STUB DRAFT", answer.text)

    def test_slack_and_zoom_are_gathered(self):
        registry = _registry()
        registry.register(
            Tool(
                name="slack_search_messages",
                description="Search Slack.",
                handler=lambda **kw: {"matches": [{"text": "SLACK-MARKER"}]},
            )
        )
        registry.register(
            Tool(
                name="zoom_search_transcripts",
                description="Search Zoom.",
                handler=lambda **kw: {"matches": [{"text": "ZOOM-MARKER"}]},
            )
        )
        answer = answer_question(
            "What is the health of Acme Corp?",
            registry,
            self.llm,
            self.budget,
            {"text": "What is the health of Acme Corp?", "account": "Acme Corp"},
        )
        self.assertIn("slack_search_messages", answer.sources)
        self.assertIn("zoom_search_transcripts", answer.sources)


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

    def test_squad_false_is_the_unchanged_default_path(self):
        # v0.20.5: squad=False (the default) answers exactly as
        # before; the squad path only runs on an explicit opt-in.
        registry = _registry()
        kind, result = ask(
            "What is the health of Acme Corp?",
            registry,
            self.llm,
            self.budget,
            {"text": "What is the health of Acme Corp?", "account": "Acme Corp"},
            squad=False,
        )
        self.assertEqual(kind, "question")
        self.assertIn("STUB DRAFT", result.text)
        self.assertTrue(result.sources)


if __name__ == "__main__":
    unittest.main()
