"""Tests for the customer-health-review agent (v0.20.0).

Runs a periodic health review on an account: scores it from
observable signals (harness-computed), flags what changed, and names
the next actions. The score is computed by the harness, never model
prose.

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
from harness.agents import _health_review_block, _health_score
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
    """Registry whose tools return empty results: a healthy account
    with no deductions. The agent must score 100, not invent a
    problem."""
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


class TestCustomerHealthReviewRegistered(unittest.TestCase):
    def test_agent_registered(self):
        agent = AGENTS["customer-health-review"]
        self.assertTrue(agent.implemented)
        self.assertEqual(agent.display_name, "Customer Health Review")


class TestCustomerHealthReviewRuns(unittest.TestCase):
    def setUp(self):
        self.registry = _stub_registry()
        self.llm = StubLLM()
        self.budget = TokenBudget(8000)

    def test_run_gathers_sources(self):
        agent = AGENTS["customer-health-review"]
        draft = agent.run(
            {"account": "Acme Corp"},
            self.registry,
            self.llm,
            self.budget,
        )
        self.assertEqual(draft.agent, "customer-health-review")
        for tool in (
            "salesforce_get_account",
            "salesforce_list_opportunities",
            "salesforce_list_cases",
            "zendesk_list_tickets",
            "linear_list_issues",
            "gmail_search_messages",
            "gong_search_transcripts",
            "slack_search_messages",
        ):
            self.assertIn(tool, draft.sources)
        self.assertIn("Health review", draft.text)
        self.assertIn("band", draft.text)
        # Stub Acme has a high-priority SSO case, so the score is not 100.
        self.assertIn("score", draft.text.lower())
        self.assertTrue(draft.links)
        self.assertTrue(draft.proof_passed)

    def test_healthy_account_scores_100(self):
        agent = AGENTS["customer-health-review"]
        draft = agent.run(
            {"account": "Empty Corp"},
            _empty_registry(),
            self.llm,
            self.budget,
        )
        self.assertEqual(draft.agent, "customer-health-review")
        self.assertIn("score 100/100", draft.text)
        self.assertIn("band green", draft.text)
        self.assertIn("No actions needed", draft.text)
        self.assertTrue(draft.proof_passed)


class TestHealthScore(unittest.TestCase):
    def test_high_priority_case_deducts_25(self):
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
        score, band, deductions = _health_score(results, "Acme Corp")
        self.assertEqual(score, 75)
        self.assertEqual(band, "yellow")
        self.assertEqual(len(deductions), 1)
        self.assertIn("-25", deductions[0])

    def test_empty_results_score_100(self):
        score, band, deductions = _health_score({}, "Empty Corp")
        self.assertEqual((score, band, deductions), (100, "green", []))

    def test_score_floors_at_zero(self):
        results = {
            "salesforce_list_cases": {
                "cases": [
                    {
                        "number": "0000%d" % i,
                        "subject": "Bad %d" % i,
                        "status": "Working",
                        "priority": "High",
                    }
                    for i in range(5)
                ]
            }
        }
        score, band, _ = _health_score(results, "Acme Corp")
        self.assertEqual(score, 0)
        self.assertEqual(band, "red")

    def test_block_with_deductions(self):
        block = _health_review_block(
            75, "yellow", ["-25: open high-priority case 'SSO login fails'"]
        )
        self.assertIn("score 75/100", block)
        self.assertIn("band yellow", block)
        self.assertIn("Next actions", block)
        self.assertIn("resolve it", block)


class TestCustomerHealthReviewRouting(unittest.TestCase):
    def test_keyword_health_review_routes(self):
        router = Router()
        result = router.route(
            {"text": "run a health review for this account", "account": "Acme Corp"}
        )
        self.assertEqual(result.agent, "customer-health-review")

    def test_explicit_agent_routes(self):
        router = Router()
        result = router.route({"text": "anything", "agent": "customer-health-review"})
        self.assertEqual(result.agent, "customer-health-review")
        self.assertIsNone(result.error)


if __name__ == "__main__":
    unittest.main()
