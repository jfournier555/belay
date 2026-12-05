"""Tests for the inbox-triage agent (v0.20.0).

Triages the inbox for an account: messages grouped by urgency
(harness-computed), each with a suggested action, draft replies for
the high-urgency ones. Messages matching an already-open case or
ticket are flagged as already handled, not re-triaged.

These run the full loop with stub tools and the stub LLM, so no
network and no credentials are needed.
"""

import unittest

from connectors.gmail.tools import gmail_tools
from connectors.salesforce.tools import salesforce_tools
from connectors.zendesk.tools import zendesk_tools
from harness import AGENTS, TokenBudget, ToolRegistry
from harness.agents import _triage_block, _triage_urgency
from harness.config import Config
from harness.llm import StubLLM
from harness.registry import Tool
from harness.router import Router


def _stub_registry() -> ToolRegistry:
    """Registry wired to the stub connector tools (no creds needed)."""
    config = Config.from_env()
    config.stub_mode = True
    registry = ToolRegistry()
    for tool in salesforce_tools(config):
        registry.register(tool)
    for tool in gmail_tools(config):
        registry.register(tool)
    for tool in zendesk_tools(config):
        registry.register(tool)
    return registry


def _empty_registry() -> ToolRegistry:
    """Registry whose tools return empty results: no messages at all.
    The agent must say so, not invent a message."""
    registry = ToolRegistry()

    def account(**kwargs):
        return {
            "_stub": True,
            "id": "001EMPTY",
            "name": "Empty Corp",
            "account": "Empty Corp",
        }

    handlers = {
        "gmail_search_messages": lambda **kw: {"matches": []},
        "salesforce_get_account": account,
        "salesforce_list_cases": lambda **kw: {"cases": []},
        "zendesk_list_tickets": lambda **kw: {"tickets": []},
    }
    for name, handler in handlers.items():
        registry.register(
            Tool(name=name, description="Empty stub for %s." % name, handler=handler)
        )
    return registry


class TestInboxTriageRegistered(unittest.TestCase):
    def test_agent_registered(self):
        agent = AGENTS["inbox-triage"]
        self.assertTrue(agent.implemented)
        self.assertEqual(agent.display_name, "Inbox Triage")


class TestInboxTriageRuns(unittest.TestCase):
    def setUp(self):
        self.registry = _stub_registry()
        self.llm = StubLLM()
        self.budget = TokenBudget(8000)

    def test_run_gathers_sources(self):
        agent = AGENTS["inbox-triage"]
        draft = agent.run(
            {"account": "Acme Corp"},
            self.registry,
            self.llm,
            self.budget,
        )
        self.assertEqual(draft.agent, "inbox-triage")
        for tool in (
            "gmail_search_messages",
            "salesforce_get_account",
            "salesforce_list_cases",
            "zendesk_list_tickets",
        ):
            self.assertIn(tool, draft.sources)
        self.assertIn("urgency", draft.text)
        self.assertIn("draft reply", draft.text)
        self.assertTrue(draft.links)
        self.assertTrue(draft.proof_passed)

    def test_no_messages_is_a_clean_bill(self):
        agent = AGENTS["inbox-triage"]
        draft = agent.run(
            {"account": "Empty Corp"},
            _empty_registry(),
            self.llm,
            self.budget,
        )
        self.assertEqual(draft.agent, "inbox-triage")
        self.assertIn("No new inbox messages", draft.text)
        self.assertTrue(draft.proof_passed)


class TestTriageUrgency(unittest.TestCase):
    def test_escalation_language_is_high(self):
        self.assertEqual(
            _triage_urgency("We will cancel if this is not fixed", "Renewal"),
            "high",
        )
        self.assertEqual(
            _triage_urgency("Please help", "URGENT: system down"), "high"
        )

    def test_renewal_is_medium(self):
        self.assertEqual(
            _triage_urgency("Can we talk about the renewal?", "Renewal"),
            "medium",
        )

    def test_routine_is_low(self):
        self.assertEqual(
            _triage_urgency("Thanks for the update!", "Weekly check-in"),
            "low",
        )


class TestTriageBlock(unittest.TestCase):
    def test_message_matching_open_case_is_already_handled(self):
        messages = [
            {"subject": "SSO login fails for new hires", "excerpt": "Still broken."}
        ]
        cases = [{"subject": "SSO login fails for new hires"}]
        block = _triage_block(messages, cases, [])
        self.assertIn("Already handled", block)

    def test_empty_messages_says_so(self):
        block = _triage_block([], [], [])
        self.assertIn("No new inbox messages", block)

    def test_high_urgency_carries_draft_reply(self):
        messages = [
            {"subject": "We will cancel", "excerpt": "Fix this or we leave."}
        ]
        block = _triage_block(messages, [], [])
        self.assertIn("high urgency", block)
        self.assertIn("draft reply", block.lower())


class TestInboxTriageRouting(unittest.TestCase):
    def test_keyword_inbox_routes(self):
        router = Router()
        result = router.route(
            {"text": "triage the inbox, sort inbox emails", "account": "Acme Corp"}
        )
        self.assertEqual(result.agent, "inbox-triage")

    def test_explicit_agent_routes(self):
        router = Router()
        result = router.route({"text": "anything", "agent": "inbox-triage"})
        self.assertEqual(result.agent, "inbox-triage")
        self.assertIsNone(result.error)


if __name__ == "__main__":
    unittest.main()
