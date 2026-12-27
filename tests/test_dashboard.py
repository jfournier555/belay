"""Tests for the Belay dashboard (v0.8.0).

The dashboard reads live harness state and serves it on localhost. These
tests pin the parts with logic worth pinning: queue-derived stats, agent
last-run state, the event log, and the approve/reject endpoints. They run
against a temp queue file so the real approvals.json is never touched.
"""

import json
import os
import tempfile
import unittest
from unittest import mock

from fastapi.testclient import TestClient

from harness import ApprovalQueue, Config
from harness.dashboard import (
    agent_states,
    build_state,
    create_app,
    event_log,
    queue_stats,
    queue_view,
    source_statuses,
    token_budget_state,
)
from harness.llm import STUB_CONTEXT_MARKER, StubLLM


def _sample_queue(path):
    queue = ApprovalQueue(path)
    queue.submit(
        agent="renewal-desk",
        job={"account": "Acme Corp"},
        draft="Renewal plan for Acme Corp. Health is good. Next step: call.",
        sources=["salesforce_get_account"],
        links=[
            {
                "label": "Account: Acme Corp",
                "url": "https://stub.salesforce.invalid/lightning/r/Account/001STUB000000001/view",
            }
        ],
        proof=[
            {"label": "Names the open renewal opportunity", "passed": True, "detail": "ok"},
            {"label": "Covers account health", "passed": False, "detail": "draft does not mention 'health'"},
        ],
    )
    queue.submit(
        agent="advocate-finder",
        job={"account": "Globex Inc"},
        draft="Champion: Jane at Globex. Influence: controls budget.",
        sources=["slack_search_messages"],
        proof=[
            {"label": "Names a champion", "passed": True, "detail": "ok"},
        ],
    )
    queue.submit(
        agent="advocate-finder",
        job={"account": "Acme Corp"},
        draft="Champion: Bob at Acme. Influence: defends spend.",
        sources=["slack_search_messages"],
        proof=[],
    )
    return queue


class TestQueueStats(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "approvals.json")
        self.queue = _sample_queue(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_stats_come_from_the_queue(self):
        stats = queue_stats(self.queue)
        self.assertEqual(stats["accounts_watched"], 2)
        self.assertEqual(stats["at_risk_flagged"], 1)
        self.assertEqual(stats["drafts_ready"], 3)
        self.assertEqual(stats["advocates_found"], 2)

    def test_decided_drafts_leave_drafts_ready(self):
        pending = self.queue.list_pending()
        self.queue.approve(pending[0].id)
        stats = queue_stats(self.queue)
        self.assertEqual(stats["drafts_ready"], 2)
        self.assertEqual(stats["at_risk_flagged"], 0)

    def test_empty_queue_is_an_honest_zero(self):
        empty = ApprovalQueue(os.path.join(self.tmp.name, "empty.json"))
        stats = queue_stats(empty)
        self.assertEqual(stats, {
            "accounts_watched": 0,
            "at_risk_flagged": 0,
            "drafts_ready": 0,
            "advocates_found": 0,
        })


class TestAgentStates(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "approvals.json")
        self.queue = _sample_queue(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_twenty_agents_including_value_finder(self):
        states = agent_states(self.queue)
        self.assertEqual(len(states), 28)
        names = [s["name"] for s in states]
        self.assertIn("value-finder", names)
        self.assertIn("salesforce-updater", names)
        self.assertIn("risk-watcher", names)
        self.assertIn("escalation-manager", names)
        self.assertIn("competitive-defense", names)
        self.assertIn("champion-change", names)
        self.assertIn("handoff", names)
        self.assertIn("trust-repair", names)
        self.assertIn("ebr-prep", names)
        self.assertIn("churn-post-mortem", names)
        finder = [s for s in states if s["name"] == "value-finder"][0]
        self.assertEqual(finder["status"], "implemented")
        self.assertEqual(finder["drafts"], 0)
        self.assertIsNone(finder["last_run"])

    def test_last_run_comes_from_the_queue(self):
        states = {s["name"]: s for s in agent_states(self.queue)}
        self.assertEqual(states["renewal-desk"]["drafts"], 1)
        self.assertIsNotNone(states["renewal-desk"]["last_run"])
        self.assertEqual(states["advocate-finder"]["drafts"], 2)
        self.assertEqual(states["briefer"]["drafts"], 0)
        self.assertIsNone(states["briefer"]["last_run"])


class TestSourceStatuses(unittest.TestCase):
    def test_no_credentials_means_stub(self):
        config = Config()
        statuses = {s["name"]: s["status"] for s in source_statuses(config)}
        self.assertEqual(statuses["Salesforce"], "stub")
        self.assertEqual(statuses["Slack"], "stub")
        self.assertEqual(statuses["Gong"], "stub")

    def test_credentials_mean_live(self):
        config = Config(
            salesforce_instance_url="https://x.my.salesforce.com",
            salesforce_access_token="token",
            slack_bot_token="xoxb-1",
            gong_access_token="gong-token",
        )
        statuses = {s["name"]: s["status"] for s in source_statuses(config)}
        self.assertEqual(statuses["Salesforce"], "live")
        self.assertEqual(statuses["Slack"], "live")
        self.assertEqual(statuses["Gong"], "live")

    def test_stub_mode_overrides_credentials(self):
        config = Config(
            salesforce_instance_url="https://x.my.salesforce.com",
            salesforce_access_token="token",
            slack_bot_token="xoxb-1",
            gong_access_token="gong-token",
            stub_mode=True,
        )
        statuses = {s["name"]: s["status"] for s in source_statuses(config)}
        self.assertEqual(statuses["Salesforce"], "stub")
        self.assertEqual(statuses["Slack"], "stub")
        self.assertEqual(statuses["Gong"], "stub")


class TestEventLogAndTokens(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "approvals.json")
        self.queue = _sample_queue(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_event_log_records_queue_and_decision(self):
        pending = self.queue.list_pending()
        self.queue.approve(pending[0].id)
        events = event_log(self.queue)
        kinds = [e["kind"] for e in events]
        self.assertIn("queued", kinds)
        self.assertIn("approved", kinds)
        self.assertEqual(events[0]["at"], max(e["at"] for e in events))

    def test_token_budget_comes_from_config(self):
        config = Config(token_budget_per_job=8000)
        state = token_budget_state(self.queue, config)
        self.assertEqual(state["budget_per_job"], 8000)
        self.assertEqual(state["pending_drafts"], 3)
        self.assertGreater(state["estimated_tokens_pending"], 0)


class TestDashboardApp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "approvals.json")
        self.queue = _sample_queue(self.path)
        self.app = create_app(Config(), self.queue)
        self.client = TestClient(
            self.app, headers={"X-Belay-Token": self.app.state.csrf_token}
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_index_renders(self):
        res = self.client.get("/")
        self.assertEqual(res.status_code, 200)
        self.assertIn("Belay", res.text)
        self.assertIn("Everything is a draft until I say send.", res.text)
        self.assertIn("Approval queue", res.text)

    def test_index_renders_llm_header_code(self):
        # The header carries the LLM ready indicator (v0.20.10):
        # a dot plus the model name, polled from /api/llm-status.
        # Stub mode keeps "· stub mode" on the version line. The
        # JS is not executed in tests, so pin the composition and
        # the wizard's use of the label instead of the raw key.
        res = self.client.get("/")
        self.assertEqual(res.status_code, 200)
        self.assertIn('" · stub mode"', res.text)
        self.assertIn('id="llm-dot"', res.text)
        self.assertIn('id="llm-model-label"', res.text)
        self.assertIn('fetch("/api/llm-status")', res.text)
        self.assertIn("setInterval(loadLlmStatus, 15000)", res.text)
        self.assertIn("setup.llm.provider_label", res.text)
        self.assertNotIn("setup.llm.provider)", res.text)

    def test_state_endpoint_returns_real_numbers(self):
        res = self.client.get("/api/state")
        self.assertEqual(res.status_code, 200)
        state = res.json()
        self.assertEqual(state["stats"]["drafts_ready"], 3)
        self.assertEqual(state["stats"]["accounts_watched"], 2)
        self.assertEqual(len(state["agents"]), 28)
        self.assertEqual(len(state["queue"]), 3)
        first = state["queue"][0]
        # Links ride along in the state; no aggregate proof score does.
        self.assertEqual(len(first["links"]), 1)
        self.assertEqual(
            first["links"][0]["url"],
            "https://stub.salesforce.invalid/lightning/r/Account/001STUB000000001/view",
        )
        self.assertNotIn("proof_passed", first)
        self.assertNotIn("proof_total", first)
        self.assertEqual(len(first["proof"]), 2)

    def test_approve_moves_the_draft(self):
        item_id = self.queue.list_pending()[0].id
        res = self.client.post("/api/approvals/%s/approve" % item_id)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["status"], "approved")
        state = self.client.get("/api/state").json()
        self.assertEqual(state["stats"]["drafts_ready"], 2)

    def test_reject_moves_the_draft(self):
        item_id = self.queue.list_pending()[0].id
        res = self.client.post("/api/approvals/%s/reject" % item_id)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["status"], "rejected")

    def test_unknown_item_is_404(self):
        res = self.client.post("/api/approvals/appr-nope/approve")
        self.assertEqual(res.status_code, 404)

    def test_ask_answers_a_question(self):
        # v0.20.5: Ask Belay in the dashboard. No Ollama here, so
        # the stub LLM answers; nothing is queued.
        pending_before = len(self.queue.list_pending())
        res = self.client.post(
            "/api/ask",
            json={"text": "What is the health of Acme Corp?",
                  "account": "Acme Corp"},
        )
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["kind"], "answer")
        self.assertIn("STUB DRAFT", body["text"])
        self.assertFalse(body["squad"])
        self.assertEqual(len(self.queue.list_pending()), pending_before)

    def test_ask_squad_falls_back_without_ollama(self):
        res = self.client.post(
            "/api/ask",
            json={"text": "What is the health of Acme Corp?",
                  "account": "Acme Corp", "squad": True},
        )
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["kind"], "answer")
        self.assertTrue(body["squad"])
        self.assertIn("STUB DRAFT", body["text"])

    def test_ask_work_request_is_not_queued(self):
        res = self.client.post(
            "/api/ask",
            json={"text": "Draft a renewal email for Acme Corp",
                  "account": "Acme Corp"},
        )
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["kind"], "work")
        self.assertIn("agent", body["job"])

    def test_ask_empty_text_is_400(self):
        res = self.client.post("/api/ask", json={"text": "  "})
        self.assertEqual(res.status_code, 400)

    def test_empty_queue_state(self):
        empty_path = os.path.join(self.tmp.name, "empty.json")
        client = TestClient(create_app(Config(), ApprovalQueue(empty_path)))
        state = client.get("/api/state").json()
        self.assertEqual(state["stats"]["drafts_ready"], 0)
        self.assertEqual(state["queue"], [])


class TestBuildState(unittest.TestCase):
    def test_build_state_covers_every_panel(self):
        with tempfile.TemporaryDirectory() as tmp:
            queue = _sample_queue(os.path.join(tmp, "approvals.json"))
            state = build_state(queue, Config())
            for key in ("version", "stats", "sources", "agents", "queue", "events", "tokens", "stub_mode"):
                self.assertIn(key, state)

    def test_state_includes_setup_command(self):
        # The first-run banner and the wizard show the command the
        # user actually has, never a hardcoded one for the wrong
        # mode: from source in tests, `belay setup` packaged.
        with tempfile.TemporaryDirectory() as tmp:
            queue = _sample_queue(os.path.join(tmp, "approvals.json"))
            state = build_state(queue, Config())
            self.assertEqual(
                state["setup_command"], "python -m harness.run setup"
            )

    def test_state_setup_command_is_packaged_when_frozen(self):
        with tempfile.TemporaryDirectory() as tmp:
            queue = _sample_queue(os.path.join(tmp, "approvals.json"))
            with mock.patch(
                "harness.dashboard.cli_invocation",
                return_value="belay.exe",
            ):
                state = build_state(queue, Config())
            self.assertEqual(state["setup_command"], "belay.exe setup")

    def test_state_carries_llm_header_label(self):
        # The header renders from this payload: stub mode shows
        # "stub mode"; a connected LLM shows "· {label} {model}".
        # Ollama, OpenAI, and Custom (e.g. Gemini on a custom
        # endpoint) each carry the label and model the header needs.
        with tempfile.TemporaryDirectory() as tmp:
            queue = _sample_queue(os.path.join(tmp, "approvals.json"))
            state = build_state(queue, Config())
            self.assertEqual(
                state["llm"],
                {
                    "provider": "ollama",
                    "provider_label": "Ollama",
                    "model": "llama3.1:8b",
                },
            )
            state = build_state(queue, Config(stub_mode=True))
            self.assertTrue(state["stub_mode"])
            self.assertEqual(state["llm"]["provider_label"], "Ollama")
            state = build_state(
                queue,
                Config(
                    llm_base_url="https://api.openai.com/v1",
                    llm_model="gpt-4o",
                ),
            )
            self.assertFalse(state["stub_mode"])
            self.assertEqual(
                state["llm"],
                {
                    "provider": "openai",
                    "provider_label": "OpenAI",
                    "model": "gpt-4o",
                },
            )
            state = build_state(
                queue,
                Config(
                    llm_base_url="https://generativelanguage.googleapis.com/v1beta/openai",
                    llm_model="gemini-2.0-flash",
                ),
            )
            self.assertEqual(
                state["llm"],
                {
                    "provider": "custom",
                    "provider_label": "Custom",
                    "model": "gemini-2.0-flash",
                },
            )


class TestStubDraftMarking(unittest.TestCase):
    """The server marks stub drafts in the queue view (v0.18.1):
    the card carries a STUB badge and the full context behind an
    expandable view, while the card body is the short summary. The
    frontend never string-matches the draft text."""

    def _stub_draft(self):
        context = (
            "- salesforce_list_opportunities: account: Acme Corp; "
            "opportunities: [{'name': 'Acme Corp - Renewal FY27', "
            "'stage': 'Negotiation', 'amount': 120000}]; gaps: []\n"
        )
        return StubLLM().complete(
            "Task: draft a renewal plan for Acme Corp\n\nContext:\n"
            + context
        )

    def test_queue_item_marks_stub_draft(self):
        with tempfile.TemporaryDirectory() as tmp:
            queue = ApprovalQueue(os.path.join(tmp, "approvals.json"))
            queue.submit(
                agent="renewal-desk",
                job={"account": "Acme Corp"},
                draft=self._stub_draft(),
                sources=["salesforce_list_opportunities"],
            )
            item = queue_view(queue)[0]
            self.assertTrue(item["stub"])
            # The card body is the summary: counts and headline
            # facts, no raw dicts.
            self.assertIn("1 record", item["draft"])
            self.assertIn("Acme Corp - Renewal FY27", item["draft"])
            self.assertNotIn("{'name'", item["draft"])
            self.assertNotIn("'stage':", item["draft"])
            # The full context is behind the debug marker, not in
            # the body.
            self.assertIsNotNone(item["stub_context"])
            self.assertIn(
                "{'name': 'Acme Corp - Renewal FY27'",
                item["stub_context"],
            )

    def test_queue_item_leaves_real_draft_unmarked(self):
        with tempfile.TemporaryDirectory() as tmp:
            queue = _sample_queue(os.path.join(tmp, "approvals.json"))
            for item in queue_view(queue):
                self.assertFalse(item["stub"])
                self.assertIsNone(item["stub_context"])

    def test_prompt_result_carries_stub_marking(self):
        # Ask Belay queues through the same queue view, so the
        # STUB badge follows the draft into the prompt card too.
        with tempfile.TemporaryDirectory() as tmp:
            queue = ApprovalQueue(os.path.join(tmp, "approvals.json"))
            queue.submit(
                agent="renewal-desk",
                job={"account": "Acme Corp"},
                draft=self._stub_draft(),
                sources=["salesforce_list_opportunities"],
            )
            state = build_state(queue, Config())
            self.assertTrue(state["queue"][0]["stub"])


if __name__ == "__main__":
    unittest.main()
