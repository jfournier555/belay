"""Tests for the at-risk-report agent (v0.20.0).

Drafts a deep-dive report on one at-risk account: executive summary,
every signal with evidence, the save plan, and the escalation
trigger. Severity is harness-computed, never model prose.

These run the full loop with stub tools and the stub LLM, so no
network and no credentials are needed.
"""

import unittest

from connectors.gmail.tools import gmail_tools
from connectors.gong.tools import gong_tools
from connectors.linear.tools import linear_tools
from connectors.salesforce.tools import salesforce_tools
from connectors.slack.tools import slack_tools
from connectors.zendesk.tools import zendesk_tools
from connectors.zoom.tools import zoom_tools
from harness import AGENTS, TokenBudget, ToolRegistry
from harness.agents import _at_risk_report_block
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
    for tool in zoom_tools(config):
        registry.register(tool)
    for tool in zendesk_tools(config):
        registry.register(tool)
    for tool in linear_tools(config):
        registry.register(tool)
    return registry


def _empty_registry() -> ToolRegistry:
    """Registry whose tools return empty results: no account signals at
    all. The agent must draft a clean bill, not invent a risk."""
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
        "zoom_search_transcripts": lambda **kw: {"matches": []},
        "zendesk_list_tickets": lambda **kw: {"tickets": []},
        "linear_list_issues": lambda **kw: {"issues": []},
        "slack_search_messages": lambda **kw: {"matches": []},
    }
    for name, handler in handlers.items():
        registry.register(
            Tool(name=name, description="Empty stub for %s." % name, handler=handler)
        )
    return registry


class TestAtRiskReportRegistered(unittest.TestCase):
    def test_agent_registered(self):
        agent = AGENTS["at-risk-report"]
        self.assertTrue(agent.implemented)
        self.assertEqual(agent.display_name, "At-Risk Report")


class TestAtRiskReportRuns(unittest.TestCase):
    def setUp(self):
        self.registry = _stub_registry()
        self.llm = StubLLM()
        self.budget = TokenBudget(8000)

    def test_run_gathers_sources(self):
        agent = AGENTS["at-risk-report"]
        draft = agent.run(
            {"account": "Acme Corp"},
            self.registry,
            self.llm,
            self.budget,
        )
        self.assertEqual(draft.agent, "at-risk-report")
        for tool in (
            "salesforce_get_account",
            "salesforce_list_opportunities",
            "salesforce_list_cases",
            "gmail_search_messages",
            "gong_search_transcripts",
            "zoom_search_transcripts",
            "zendesk_list_tickets",
            "linear_list_issues",
            "slack_search_messages",
        ):
            self.assertIn(tool, draft.sources)
        self.assertIn("Overall severity: high", draft.text)
        self.assertIn("save plan", draft.text.lower())
        self.assertIn("Escalate if", draft.text)
        self.assertTrue(draft.links)
        self.assertTrue(draft.proof_passed)

    def test_no_signal_case_is_a_clean_bill(self):
        agent = AGENTS["at-risk-report"]
        draft = agent.run(
            {"account": "Empty Corp"},
            _empty_registry(),
            self.llm,
            self.budget,
        )
        self.assertEqual(draft.agent, "at-risk-report")
        self.assertIn("Overall severity: none", draft.text)
        self.assertIn("No churn signals found", draft.text)
        self.assertTrue(draft.proof_passed)


class TestAtRiskReportBlock(unittest.TestCase):
    def test_signals_rank_high_first(self):
        signals = [
            {"kind": "support-delivery", "severity": "medium", "text": "Old ticket"},
            {"kind": "renewal-stalled", "severity": "high", "text": "Renewal past date"},
        ]
        block = _at_risk_report_block(signals)
        self.assertIn("Overall severity: high", block)
        self.assertIn("save plan", block.lower())
        self.assertIn("Escalate if", block)
        # High ranks before medium.
        self.assertLess(
            block.index("Renewal past date"), block.index("Old ticket")
        )

    def test_clean_bill_block(self):
        block = _at_risk_report_block([])
        self.assertIn("Overall severity: none", block)
        self.assertIn("No churn signals found", block)


class TestAtRiskReportRouting(unittest.TestCase):
    def test_keyword_at_risk_routes(self):
        router = Router()
        result = router.route(
            {"text": "write the at-risk report for this account", "account": "Acme Corp"}
        )
        self.assertEqual(result.agent, "at-risk-report")

    def test_explicit_agent_routes(self):
        router = Router()
        result = router.route({"text": "anything", "agent": "at-risk-report"})
        self.assertEqual(result.agent, "at-risk-report")
        self.assertIsNone(result.error)


if __name__ == "__main__":
    unittest.main()
