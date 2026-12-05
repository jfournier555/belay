"""Tests for the health-drop-diagnosis agent (v0.20.0).

Diagnoses why an account's health score dropped: traces the drop back
to the signal that caused it and names the fix. Causes are
harness-computed, never model prose.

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
from harness import AGENTS, TokenBudget, ToolRegistry
from harness.agents import _health_drop_block, _health_drop_causes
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
    for tool in linear_tools(config):
        registry.register(tool)
    return registry


def _empty_registry() -> ToolRegistry:
    """Registry whose tools return empty results: no cause anywhere.
    The agent must name what to investigate, not guess a cause."""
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
        "salesforce_list_cases": lambda **kw: {"cases": []},
        "zendesk_list_tickets": lambda **kw: {"tickets": []},
        "linear_list_issues": lambda **kw: {"issues": []},
        "gmail_search_messages": lambda **kw: {"matches": []},
        "gong_search_transcripts": lambda **kw: {"matches": []},
        "slack_search_messages": lambda **kw: {"matches": []},
    }
    for name, handler in handlers.items():
        registry.register(
            Tool(name=name, description="Empty stub for %s." % name, handler=handler)
        )
    return registry


class TestHealthDropDiagnosisRegistered(unittest.TestCase):
    def test_agent_registered(self):
        agent = AGENTS["health-drop-diagnosis"]
        self.assertTrue(agent.implemented)
        self.assertEqual(agent.display_name, "Health Drop Diagnosis")


class TestHealthDropDiagnosisRuns(unittest.TestCase):
    def setUp(self):
        self.registry = _stub_registry()
        self.llm = StubLLM()
        self.budget = TokenBudget(8000)

    def test_run_gathers_sources(self):
        agent = AGENTS["health-drop-diagnosis"]
        draft = agent.run(
            {
                "account": "Acme Corp",
                "previous_health": "green",
                "current_health": "yellow",
            },
            self.registry,
            self.llm,
            self.budget,
        )
        self.assertEqual(draft.agent, "health-drop-diagnosis")
        for tool in (
            "salesforce_get_account",
            "salesforce_list_cases",
            "zendesk_list_tickets",
            "linear_list_issues",
            "gmail_search_messages",
            "gong_search_transcripts",
            "slack_search_messages",
        ):
            self.assertIn(tool, draft.sources)
        self.assertIn("Health drop", draft.text)
        self.assertIn("green -> yellow", draft.text)
        self.assertIn("cause", draft.text.lower())
        self.assertTrue(draft.links)
        self.assertTrue(draft.proof_passed)

    def test_no_cause_names_next_investigation(self):
        agent = AGENTS["health-drop-diagnosis"]
        draft = agent.run(
            {
                "account": "Empty Corp",
                "previous_health": "green",
                "current_health": "yellow",
            },
            _empty_registry(),
            self.llm,
            self.budget,
        )
        self.assertEqual(draft.agent, "health-drop-diagnosis")
        self.assertIn("No cause found", draft.text)
        self.assertIn("Investigate next", draft.text)
        self.assertTrue(draft.proof_passed)


class TestHealthDropCauses(unittest.TestCase):
    def test_high_priority_case_is_a_cause(self):
        results = {
            "salesforce_list_cases": {
                "cases": [
                    {
                        "number": "00001234",
                        "subject": "SSO login fails",
                        "status": "Working",
                        "priority": "High",
                    }
                ]
            }
        }
        causes = _health_drop_causes(results, "Acme Corp")
        self.assertEqual(len(causes), 1)
        self.assertIn("support case", causes[0]["cause"])
        self.assertIn("SSO login fails", causes[0]["evidence"])

    def test_closed_case_is_not_a_cause(self):
        results = {
            "salesforce_list_cases": {
                "cases": [
                    {
                        "number": "00001234",
                        "subject": "SSO login fails",
                        "status": "Closed",
                        "priority": "High",
                    }
                ]
            }
        }
        self.assertEqual(_health_drop_causes(results, "Acme Corp"), [])

    def test_escalation_language_is_a_cause(self):
        results = {
            "gmail_search_messages": {
                "matches": [
                    {
                        "subject": "Renewal",
                        "excerpt": "We will cancel if this is not fixed.",
                    }
                ]
            }
        }
        causes = _health_drop_causes(results, "Acme Corp")
        self.assertEqual(len(causes), 1)
        self.assertIn("Escalation", causes[0]["cause"])

    def test_block_with_no_causes(self):
        block = _health_drop_block([], "green", "yellow")
        self.assertIn("green -> yellow", block)
        self.assertIn("No cause found", block)
        self.assertIn("Investigate next", block)


class TestHealthDropDiagnosisRouting(unittest.TestCase):
    def test_keyword_health_drop_routes(self):
        router = Router()
        result = router.route(
            {"text": "diagnose why health dropped on this account", "account": "Acme Corp"}
        )
        self.assertEqual(result.agent, "health-drop-diagnosis")

    def test_explicit_agent_routes(self):
        router = Router()
        result = router.route({"text": "anything", "agent": "health-drop-diagnosis"})
        self.assertEqual(result.agent, "health-drop-diagnosis")
        self.assertIsNone(result.error)


if __name__ == "__main__":
    unittest.main()
