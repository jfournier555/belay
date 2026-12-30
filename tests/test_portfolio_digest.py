"""Tests for the portfolio-digest agent (v0.20.0).

Drafts a weekly portfolio digest across the whole book: health
distribution, movers, at-risk accounts, renewals due in 30 days, and
the top 3 actions for the week. Health figures are harness-computed,
never model prose.

These run the full loop with stub tools and the stub LLM, so no
network and no credentials are needed.
"""

import unittest

from connectors.salesforce.tools import salesforce_tools
from harness import AGENTS, TokenBudget, ToolRegistry
from harness.agents import _portfolio_digest_block
from harness.config import Config
from harness.llm import StubLLM
from harness.registry import Tool
from harness.router import Router


_ACCOUNTS = [
    {
        "name": "Acme Corp",
        "health": "red",
        "renewal_date": "2026-12-20",
        "previous_health": "yellow",
    },
    {"name": "Beta LLC", "health": "green", "renewal_date": "2027-06-01"},
    {
        "name": "Gamma Inc",
        "health": "yellow",
        "renewal_date": "2026-12-28",
        "previous_health": "green",
    },
]


def _stub_registry() -> ToolRegistry:
    """Registry wired to the stub Salesforce tools (no creds needed)."""
    config = Config.from_env()
    config.stub_mode = True
    registry = ToolRegistry()
    for tool in salesforce_tools(config):
        registry.register(tool)
    registry.register(
        Tool(
            name="csv_list_accounts",
            description="Stub book.",
            handler=lambda **kw: {"accounts": list(_ACCOUNTS)},
        )
    )
    return registry


def _empty_registry() -> ToolRegistry:
    """Registry with no CSV and no accounts: the agent must draft an
    empty-state digest, not invent accounts."""
    registry = ToolRegistry()
    registry.register(
        Tool(
            name="csv_list_accounts",
            description="Empty stub.",
            handler=lambda **kw: {"accounts": []},
        )
    )
    return registry


class TestPortfolioDigestRegistered(unittest.TestCase):
    def test_agent_registered(self):
        agent = AGENTS["portfolio-digest"]
        self.assertTrue(agent.implemented)
        self.assertEqual(agent.display_name, "Portfolio Digest")


class TestPortfolioDigestRuns(unittest.TestCase):
    def setUp(self):
        self.registry = _stub_registry()
        self.llm = StubLLM()
        self.budget = TokenBudget(8000)

    def test_run_with_job_accounts(self):
        agent = AGENTS["portfolio-digest"]
        draft = agent.run(
            {"text": "weekly digest", "accounts": _ACCOUNTS},
            self.registry,
            self.llm,
            self.budget,
        )
        self.assertEqual(draft.agent, "portfolio-digest")
        self.assertIn("3", draft.text)
        self.assertIn("health", draft.text.lower())
        self.assertIn("Acme Corp", draft.text)
        self.assertIn("top actions", draft.text.lower())
        self.assertTrue(draft.links)
        self.assertTrue(draft.proof_passed)

    def test_no_accounts_is_empty_state(self):
        agent = AGENTS["portfolio-digest"]
        draft = agent.run(
            {"text": "weekly digest", "accounts": []},
            _empty_registry(),
            self.llm,
            self.budget,
        )
        self.assertEqual(draft.agent, "portfolio-digest")
        self.assertIn("No accounts", draft.text)
        self.assertTrue(draft.proof_passed)


class TestPortfolioDigestBlock(unittest.TestCase):
    def test_counts_and_movers(self):
        block = _portfolio_digest_block(_ACCOUNTS)
        self.assertIn("Total accounts: 3", block)
        self.assertIn("red 1, yellow 1, green 1", block)
        self.assertIn("Acme Corp: yellow -> red", block)
        self.assertIn("Gamma Inc: green -> yellow", block)
        self.assertIn("Acme Corp: red health", block)
        self.assertIn("top actions", block.lower())

    def test_empty_accounts_says_so(self):
        block = _portfolio_digest_block([])
        self.assertIn("No accounts", block)


class TestPortfolioDigestRouting(unittest.TestCase):
    def test_keyword_digest_routes(self):
        router = Router()
        result = router.route(
            {"text": "draft the weekly portfolio digest", "account": "Acme Corp"}
        )
        self.assertEqual(result.agent, "portfolio-digest")

    def test_explicit_agent_routes(self):
        router = Router()
        result = router.route({"text": "anything", "agent": "portfolio-digest"})
        self.assertEqual(result.agent, "portfolio-digest")
        self.assertIsNone(result.error)


if __name__ == "__main__":
    unittest.main()


class TestPortfolioDigestComposition(unittest.TestCase):
    """v0.20.11 Phase A: the digest composes from prior
    risk-watcher and customer-health-review drafts."""

    def test_composes_from_prior_risk_and_health_drafts(self):
        import os
        import tempfile

        from harness import ApprovalQueue

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "approvals.json")
            queue = ApprovalQueue(path)
            queue.submit(
                agent="risk-watcher",
                job={"account": "Acme Corp"},
                draft="Risk brief. Overall severity: high.",
            )
            queue.submit(
                agent="customer-health-review",
                job={"account": "Acme Corp"},
                draft="Health review (harness-computed): score 40/100, band red.",
            )
            agent = AGENTS["portfolio-digest"]
            draft = agent.run(
                {
                    "text": "weekly digest",
                    "accounts": [dict(_ACCOUNTS[1])],  # Beta LLC green
                    "approvals_file": path,
                },
                _stub_registry(),
                StubLLM(),
                TokenBudget(8000),
            )
        self.assertIn("Composed from prior risk/health drafts", draft.text)
        self.assertIn("Acme Corp: risk severity high, health band red", draft.text)
        self.assertIn("prior_agent_drafts", draft.gathered_inputs)

    def test_no_prior_drafts_says_so(self):
        agent = AGENTS["portfolio-digest"]
        draft = agent.run(
            {"text": "weekly digest", "accounts": list(_ACCOUNTS)},
            _stub_registry(),
            StubLLM(),
            TokenBudget(8000),
        )
        self.assertIn("Composed from prior drafts: none on file.", draft.text)
