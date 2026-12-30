"""Tests for the Help tab + first-run tour (v0.20.5).

One markdown source (harness/assets/help.md) feeds both the Help tab
and the tour, and the Agents/Connectors reference lists are rendered
from the registries at request time. These tests pin that: the source
parses, the routes serve it, the reference lists contain only real
names, and the tour steps come from the same source as the tab.
They run against stub data only (no network).
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient

from harness import AGENTS, Config
from harness.dashboard import (
    _load_help_sections,
    _md_blocks,
    _tour_steps,
    create_app,
    help_sections,
)
from harness.run import build_registry

REPO_ROOT = Path(__file__).resolve().parent.parent

EXPECTED_SECTIONS = [
    "tutorial",
    "approval-queue",
    "ask-belay",
    "squad-mode",
    "portfolio-views",
    "agents",
    "connectors",
    "search-renewals-alerts-qbr-pdf",
]

EXPECTED_CONNECTORS = {
    "Salesforce",
    "Slack",
    "Gong",
    "HubSpot",
    "Gmail",
    "Zoom",
    "Zendesk",
    "Linear",
    "Google Calendar",
    "CSV",
}


class HelpSourceTestCase(unittest.TestCase):
    def test_help_markdown_parses_to_expected_sections(self):
        sections = _load_help_sections()
        self.assertEqual([s["id"] for s in sections], EXPECTED_SECTIONS)
        by_id = {s["id"]: s for s in sections}
        self.assertEqual(by_id["tutorial"]["title"], "Tutorial")
        self.assertIn("first run", by_id["tutorial"]["body"].lower())

    def test_tour_steps_come_from_the_tutorial_section(self):
        sections = _load_help_sections()
        steps = _tour_steps(sections)
        self.assertEqual(len(steps), 7)
        tutorial_html = _md_blocks(
            next(s for s in sections if s["id"] == "tutorial")["body"]
        )
        for step in steps:
            # Same source: every tour title is text from the Tutorial
            # section itself, not a second copy in JS or code.
            self.assertIn(step["title"], tutorial_html)
            self.assertTrue(step["title"])
            self.assertTrue(step["html"])
        self.assertEqual(steps[0]["title"], "Install and launch")
        self.assertEqual(steps[-1]["title"], "Check the portfolio")

    def test_markdown_renderer_escapes_raw_html(self):
        rendered = _md_blocks(
            "Hello **world** and `code`.\n\n<script>alert(1)</script>"
        )
        self.assertIn("<strong>world</strong>", rendered)
        self.assertIn("<code>code</code>", rendered)
        self.assertNotIn("<script>", rendered)
        self.assertIn("&lt;script&gt;", rendered)


class HelpRoutesTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.config = Config.from_env()
        for key, name in (
            ("approvals_file", "approvals.json"),
            ("memory_file", "memory.json"),
            ("schedules_file", "schedules.json"),
            ("escalations_file", "escalations.json"),
            ("mcp_servers_file", "mcp-servers.json"),
        ):
            setattr(self.config, key, os.path.join(self.tmp.name, name))
        self.registry = build_registry(self.config)
        self.app = create_app(config=self.config, registry=self.registry)
        self.client = TestClient(
            self.app, headers={"X-Belay-Token": self.app.state.csrf_token}
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_help_route_serves_nav_and_tutorial(self):
        res = self.client.get("/help")
        self.assertEqual(res.status_code, 200)
        for section_id in EXPECTED_SECTIONS:
            self.assertIn('href="#%s"' % section_id, res.text)
        self.assertIn("Tutorial", res.text)
        self.assertIn("Install and launch", res.text)
        # Registry-rendered reference: a real agent and a real tool.
        self.assertIn("Renewal Desk", res.text)
        self.assertIn("salesforce_list_my_opportunities", res.text)
        self.assertIn("Search help", res.text)

    def test_api_help_agents_are_only_real_agents(self):
        res = self.client.get("/api/help")
        self.assertEqual(res.status_code, 200)
        agents = res.json()["agents"]
        self.assertEqual(len(agents), 32)
        self.assertEqual(
            sorted(a["name"] for a in agents), sorted(AGENTS)
        )
        names = [a["name"] for a in agents]
        for invented in (
            "Enterprise Account Strategist",
            "Legal Risk Reviewer",
            "Pricing Copilot",
        ):
            self.assertNotIn(invented, names)
        by_name = {a["name"]: a for a in agents}
        self.assertEqual(
            by_name["renewal-desk"]["display_name"], "Renewal Desk"
        )

    def test_api_help_connectors_are_only_real_tools(self):
        res = self.client.get("/api/help")
        self.assertEqual(res.status_code, 200)
        connectors = res.json()["connectors"]
        self.assertEqual(
            {c["name"] for c in connectors}, EXPECTED_CONNECTORS
        )
        real_tools = {
            t.name for t in self.registry.list_tools()
        }
        for conn in connectors:
            for tool in conn["tools"]:
                self.assertIn(tool["name"], real_tools)
        by_name = {c["name"]: c for c in connectors}
        salesforce_tools = {
            t["name"] for t in by_name["Salesforce"]["tools"]
        }
        self.assertIn("salesforce_list_my_opportunities", salesforce_tools)
        self.assertIn("salesforce_list_account_activity", salesforce_tools)
        self.assertIn("gong_list_calls", {t["name"] for t in by_name["Gong"]["tools"]})
        self.assertIn("gcal_list_events", {t["name"] for t in by_name["Google Calendar"]["tools"]})

    def test_api_help_tour_matches_the_same_source(self):
        res = self.client.get("/api/help")
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(
            body["tour"], _tour_steps(_load_help_sections())
        )
        self.assertEqual(
            [s["id"] for s in body["sections"]], EXPECTED_SECTIONS
        )
        tutorial = next(
            s for s in body["sections"] if s["id"] == "tutorial"
        )
        self.assertIn("Install and launch", tutorial["html"])

    def test_help_sections_render_from_the_live_registry(self):
        sections = help_sections(self.registry)
        agents = next(s for s in sections if s["id"] == "agents")
        self.assertIn("portfolio-digest", agents["html"])
        self.assertIn("Portfolio Digest", agents["html"])
        connectors = next(
            s for s in sections if s["id"] == "connectors"
        )
        self.assertIn("gong_list_calls", connectors["html"])

    def test_dashboard_index_has_help_and_portfolio_views(self):
        res = self.client.get("/")
        self.assertEqual(res.status_code, 200)
        self.assertIn("Portfolio", res.text)
        self.assertIn("Help", res.text)
        self.assertIn("Take a Tour", res.text)
        self.assertIn("tour-modal", res.text)


if __name__ == "__main__":
    unittest.main()
