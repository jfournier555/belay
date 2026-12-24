"""Tests for cited RAG: [Sn] numbering, prompt instruction,
verifier flags, proof-checklist integration, queue persistence,
and dashboard rendering data."""

import os
import tempfile
import unittest

from harness.agents.briefer import BrieferAgent
from harness.agents.core import _build_prompt, _gather
from harness.approvals import ApprovalQueue
from harness.ask import answer_question
from harness.citations import (
    build_citations,
    find_citations,
    verify_citations,
)
from harness.dashboard import queue_view
from harness.registry import Tool, ToolRegistry
from harness.summarizer import TokenBudget


def _registry():
    registry = ToolRegistry(crm="salesforce")
    registry.register(
        Tool(
            name="salesforce_get_account",
            description="Get an account record.",
            handler=lambda **kw: {
                "id": "001",
                "name": kw.get("account"),
                "health": 85,
                "_stub": True,
            },
        )
    )
    registry.register(
        Tool(
            name="slack_search_messages",
            description="Search Slack.",
            handler=lambda **kw: {"matches": []},
        )
    )
    return registry


class FakeLLM:
    def __init__(self, text):
        self.text = text
        self.prompts = []

    def complete(self, prompt, system=None, model=None, temperature=None):
        self.prompts.append(prompt)
        return self.text


class TestPromptNumbering(unittest.TestCase):
    def test_context_entries_numbered_and_citation_instructed(self):
        prompt = _build_prompt(
            "briefer",
            {"salesforce_get_account": "health: 85", "memory": "past"},
            "Draft a brief.",
        )
        self.assertIn("- [S1] salesforce_get_account: health: 85", prompt)
        self.assertIn("- [S2] memory: past", prompt)
        self.assertIn("Cite every factual claim", prompt)
        self.assertIn("[S1]", prompt)

    def test_gather_stamps_link_source(self):
        context, sources, links = _gather(
            _registry(),
            [("salesforce_get_account", {"account": "Acme Corp"})],
            TokenBudget(None),
        )
        self.assertEqual(sources, ["salesforce_get_account"])
        self.assertEqual(links[0]["source"], "salesforce_get_account")


class TestVerifyCitations(unittest.TestCase):
    def setUp(self):
        self.citations = build_citations(
            ["salesforce_get_account", "slack_search_messages"]
        )

    def test_cited_quantified_claim_passes(self):
        result = verify_citations(
            "Health is 85 [S1]. Renewal is soon [S2].", self.citations
        )
        self.assertTrue(result["passed"], result)

    def test_uncited_quantified_claim_flagged(self):
        result = verify_citations("Health is 85.", self.citations)
        self.assertFalse(result["passed"])
        self.assertIn("without a citation", result["detail"])

    def test_unresolvable_citation_flagged(self):
        result = verify_citations("Health is 85 [S9].", self.citations)
        self.assertFalse(result["passed"])
        self.assertIn("[S9]", result["detail"])

    def test_no_citations_at_all_flagged(self):
        result = verify_citations(
            "The account looks healthy.", self.citations
        )
        self.assertFalse(result["passed"])
        self.assertIn("no [Sn] citations", result["detail"])

    def test_no_gathered_records_passes_saying_so(self):
        result = verify_citations("Anything 42.", [])
        self.assertTrue(result["passed"])
        self.assertIn("no gathered records", result["detail"])

    def test_find_citations_dedupes(self):
        self.assertEqual(find_citations("[S2] x [S1] y [S2]"), [1, 2])


class TestAgentIntegration(unittest.TestCase):
    def _run_briefer(self, text):
        llm = FakeLLM(text)
        draft = BrieferAgent().run(
            {"account": "Acme Corp", "text": "brief for Acme Corp"},
            _registry(),
            llm,
            TokenBudget(None),
        )
        return draft, llm

    def test_draft_carries_citation_map_with_deep_link(self):
        draft, _llm = self._run_briefer(
            "What changed: health is 85 [S1]. Question: next step?"
        )
        self.assertTrue(draft.citations)
        first = draft.citations[0]
        self.assertEqual(first["id"], "S1")
        self.assertEqual(first["source"], "salesforce_get_account")
        self.assertIn("001", first["url"])
        citation_items = [
            p for p in draft.proof if "[Sn]" in p["label"]
        ]
        self.assertEqual(len(citation_items), 1)
        self.assertTrue(citation_items[0]["passed"], citation_items)

    def test_uncited_draft_flagged_in_proof(self):
        draft, _llm = self._run_briefer(
            "What changed: health is 85. Question: next step?"
        )
        citation_items = [
            p for p in draft.proof if "[Sn]" in p["label"]
        ]
        self.assertEqual(len(citation_items), 1)
        self.assertFalse(citation_items[0]["passed"])


class TestQueueAndDashboard(unittest.TestCase):
    def test_citations_persist_and_reach_dashboard_view(self):
        citations = [
            {
                "id": "S1",
                "source": "salesforce_get_account",
                "label": "Account: Acme Corp",
                "url": "https://stub.salesforce.invalid/lightning/r/Account/001/view",
            }
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "approvals.json")
            queue = ApprovalQueue(path)
            item = queue.submit(
                agent="briefer",
                job={"account": "Acme Corp"},
                draft="Health is 85 [S1].",
                sources=["salesforce_get_account"],
                citations=citations,
            )
            reloaded = ApprovalQueue(path).get(item.id)
            self.assertEqual(reloaded.citations, citations)
            view = queue_view(ApprovalQueue(path))
            self.assertEqual(view[0]["citations"], citations)


class TestAskCitations(unittest.TestCase):
    def test_answer_carries_map_and_check(self):
        llm = FakeLLM("Health is 85 [S1].")
        answer = answer_question(
            "What is the health of Acme Corp?",
            _registry(),
            llm,
            TokenBudget(None),
            job={"account": "Acme Corp"},
        )
        self.assertTrue(answer.citations)
        self.assertEqual(answer.citations[0]["id"], "S1")
        self.assertTrue(answer.citation_check["passed"], answer.citation_check)

    def test_uncited_answer_flagged(self):
        llm = FakeLLM("Health is 85.")
        answer = answer_question(
            "What is the health of Acme Corp?",
            _registry(),
            llm,
            TokenBudget(None),
            job={"account": "Acme Corp"},
        )
        self.assertFalse(answer.citation_check["passed"])


if __name__ == "__main__":
    unittest.main()
