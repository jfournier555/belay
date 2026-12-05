"""Tests for the churn-save-plan agent (v0.20.0).

Builds the save plan for an account at churn risk: the outreach
sequence, the escalation path, and the win-back offer. Severity is
harness-computed, never model prose.

These run the full loop with stub tools and the stub LLM, so no
network and no credentials are needed.
"""

import unittest

from connectors.gmail.tools import gmail_tools
from connectors.gong.tools import gong_tools
from connectors.salesforce.tools import salesforce_tools
from connectors.slack.tools import slack_tools
from connectors.zendesk.tools import zendesk_tools
from harness import AGENTS, TokenBudget, ToolRegistry
from harness.agents import _churn_save_plan_block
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
    for tool in slack_tools(config):
        registry.register(tool)
    for tool in gong_tools(config):
        registry.register(tool)
    for tool in gmail_tools(config):
        registry.register(tool)
    for tool in zendesk_tools(config):
        registry.register(tool)
    return registry


def _empty_registry() -> ToolRegistry:
    """Registry whose tools return empty results: no churn signals at
    all. The agent must say no save plan is needed, not invent one."""
    registry = ToolRegistry()

    def account(**kwargs):
        return {
            "_stub": True,
            "id": "001EMPTY",
            "name": "Empty Corp",
            "account": "Empty Corp",
        }

    handlers = {
        "salesforce_get_account": account,
        "salesforce_list_opportunities": lambda **kw: {"opportunities": []},
        "salesforce_list_cases": lambda **kw: {"cases": []},
        "gmail_search_messages": lambda **kw: {"matches": []},
        "gong_search_transcripts": lambda **kw: {"matches": []},
        "zendesk_list_tickets": lambda **kw: {"tickets": []},
        "slack_search_messages": lambda **kw: {"matches": []},
    }
    for name, handler in handlers.items():
        registry.register(
            Tool(name=name, description="Empty stub for %s." % name, handler=handler)
        )
    return registry


class TestChurnSavePlanRegistered(unittest.TestCase):
    def test_agent_registered(self):
        agent = AGENTS["churn-save-plan"]
        self.assertTrue(agent.implemented)
        self.assertEqual(agent.display_name, "Churn Save Plan")


class TestChurnSavePlanRuns(unittest.TestCase):
    def setUp(self):
        self.registry = _stub_registry()
        self.llm = StubLLM()
        self.budget = TokenBudget(8000)

    def test_run_gathers_sources(self):
        agent = AGENTS["churn-save-plan"]
        draft = agent.run(
            {"account": "Acme Corp"},
            self.registry,
            self.llm,
            self.budget,
        )
        self.assertEqual(draft.agent, "churn-save-plan")
        for tool in (
            "salesforce_get_account",
            "salesforce_list_opportunities",
            "salesforce_list_cases",
            "gmail_search_messages",
            "gong_search_transcripts",
            "zendesk_list_tickets",
            "slack_search_messages",
        ):
            self.assertIn(tool, draft.sources)
        self.assertIn("Overall severity: high", draft.text)
        self.assertIn("Outreach sequence", draft.text)
        self.assertIn("Escalation path", draft.text)
        self.assertIn("Win-back offer", draft.text)
        self.assertTrue(draft.links)
        self.assertTrue(draft.proof_passed)

    def test_no_signal_case_is_a_clean_bill(self):
        agent = AGENTS["churn-save-plan"]
        draft = agent.run(
            {"account": "Empty Corp"},
            _empty_registry(),
            self.llm,
            self.budget,
        )
        self.assertEqual(draft.agent, "churn-save-plan")
        self.assertIn("Overall severity: none", draft.text)
        self.assertIn("No churn signals found", draft.text)
        self.assertIn("Outreach: none required", draft.text)
        self.assertTrue(draft.proof_passed)


class TestChurnSavePlanBlock(unittest.TestCase):
    def test_signals_rank_high_first(self):
        signals = [
            {"kind": "support-delivery", "severity": "medium", "text": "Old ticket"},
            {"kind": "renewal-stalled", "severity": "high", "text": "Renewal past date"},
        ]
        block = _churn_save_plan_block(signals)
        self.assertIn("Overall severity: high", block)
        self.assertIn("Outreach sequence", block)
        self.assertIn("Day 1", block)
        self.assertIn("Day 7", block)
        self.assertIn("Escalation path", block)
        self.assertIn("Win-back offer", block)
        self.assertLess(
            block.index("Renewal past date"), block.index("Old ticket")
        )

    def test_clean_bill_block(self):
        block = _churn_save_plan_block([])
        self.assertIn("Overall severity: none", block)
        self.assertIn("No churn signals found", block)
        self.assertIn("Outreach: none required", block)


class TestChurnSavePlanRouting(unittest.TestCase):
    def test_keyword_churn_save_routes(self):
        router = Router()
        result = router.route(
            {"text": "build a churn save plan for this account", "account": "Acme Corp"}
        )
        self.assertEqual(result.agent, "churn-save-plan")

    def test_explicit_agent_routes(self):
        router = Router()
        result = router.route({"text": "anything", "agent": "churn-save-plan"})
        self.assertEqual(result.agent, "churn-save-plan")
        self.assertIsNone(result.error)


if __name__ == "__main__":
    unittest.main()
