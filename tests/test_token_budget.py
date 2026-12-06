"""Tests for the user-configurable per-job token limit.

The limit is HARNESS_TOKEN_BUDGET (default 8000), editable in
dashboard Settings next to the LLM choice. The limit is about
fitting the model's context window, not about cost: for local
Ollama the effective budget is the configured limit capped at the
local context budget (2000 tokens, inside Ollama's 4096-token
default window), so a job with heavy memory can no longer build a
prompt the model rejects (v0.20.1). A hosted provider gets the
configured limit per job. No telemetry, no cross-job cap: this is
only the existing per-job gathered-context budget, made
configurable.
"""

import json
import os
import tempfile
import unittest
from datetime import date
from unittest import mock

from fastapi.testclient import TestClient

from harness import ApprovalQueue, Config, ToolRegistry
from harness.agents import _gather
from harness.agents.core import _memory_context
from harness.config import LOCAL_CONTEXT_BUDGET_TOKENS, OLLAMA_BASE_URL
from harness.dashboard import create_app, token_budget_state
from harness.registry import Tool
from harness.setup import (
    apply_token_budget,
    parse_token_budget,
    read_env_file,
    setup_state,
)
from harness.summarizer import TokenBudget, estimate_tokens
from harness.sweep import run_sweep

TODAY = date(2026, 11, 28)
OPENAI_BASE_URL = "https://api.openai.com/v1"

_CSV_HEADER = (
    "name,domain,arr,currency,renewal_date,health,owner,industry,"
    "employees,contacts,open_cases,last_touch,notes,opp_name,opp_stage,"
    "opp_amount,opp_close_date,opp_type,cases\n"
)


def _temp_config(tmp, **overrides):
    """A Config whose file-backed stores live in a temp dir."""
    kwargs = dict(
        approvals_file=os.path.join(tmp, "approvals.json"),
        memory_file=os.path.join(tmp, "memory.json"),
        schedules_file=os.path.join(tmp, "schedules.json"),
        escalations_file=os.path.join(tmp, "escalations.json"),
        mcp_servers_file=os.path.join(tmp, "mcp-servers.json"),
        env_path=os.path.join(tmp, ".env"),
        stub_mode=True,
    )
    kwargs.update(overrides)
    return Config(**kwargs)


class _EnvCleanCase(unittest.TestCase):
    """Snapshot and restore the process environment: the apply
    helpers load .env into os.environ, so a saved value would leak
    into the next test without a full restore."""

    _KEYS = (
        "HARNESS_TOKEN_BUDGET",
        "HARNESS_LLM_BASE_URL",
        "HARNESS_LLM_API_KEY",
        "HARNESS_LLM_MODEL",
    )

    def setUp(self):
        self._saved_env = dict(os.environ)
        for key in self._KEYS:
            os.environ.pop(key, None)

        def _restore_env():
            os.environ.clear()
            os.environ.update(self._saved_env)

        self.addCleanup(_restore_env)


class TestEffectiveTokenBudget(_EnvCleanCase):
    def test_default_limit_is_8000(self):
        self.assertEqual(Config().token_budget_per_job, 8000)

    def test_default_llm_is_ollama_so_effective_is_the_local_cap(self):
        self.assertEqual(
            Config().effective_token_budget, LOCAL_CONTEXT_BUDGET_TOKENS
        )

    def test_hosted_llm_gets_the_configured_limit(self):
        config = Config(
            llm_base_url=OPENAI_BASE_URL, token_budget_per_job=4000
        )
        self.assertEqual(config.effective_token_budget, 4000)

    def test_custom_ollama_host_is_capped_too(self):
        config = Config(
            llm_base_url="http://192.168.1.5:11434/v1",
            token_budget_per_job=4000,
        )
        self.assertEqual(
            config.effective_token_budget, LOCAL_CONTEXT_BUDGET_TOKENS
        )

    def test_env_var_sets_the_limit(self):
        with mock.patch.dict(
            os.environ,
            {
                "HARNESS_TOKEN_BUDGET": "4000",
                "HARNESS_LLM_BASE_URL": OPENAI_BASE_URL,
            },
        ):
            with mock.patch("harness.config.load_dotenv"):
                config = Config.from_env()
        self.assertEqual(config.token_budget_per_job, 4000)
        self.assertEqual(config.effective_token_budget, 4000)

    def test_env_var_with_ollama_is_capped_not_unlimited(self):
        with mock.patch.dict(os.environ, {"HARNESS_TOKEN_BUDGET": "4000"}):
            with mock.patch("harness.config.load_dotenv"):
                config = Config.from_env()
        self.assertEqual(config.token_budget_per_job, 4000)
        self.assertEqual(
            config.effective_token_budget, LOCAL_CONTEXT_BUDGET_TOKENS
        )

    def test_smaller_configured_limit_wins_over_the_local_cap(self):
        config = Config(token_budget_per_job=100)
        self.assertEqual(config.effective_token_budget, 100)


class TestUnlimitedTokenBudget(unittest.TestCase):
    def test_unlimited_spend_never_refuses(self):
        budget = TokenBudget(None)
        self.assertTrue(budget.spend("x" * 40000))  # 10,000 tokens
        self.assertTrue(budget.spend("x" * 40000))
        self.assertEqual(budget.spent, 20000)
        self.assertIsNone(budget.remaining())

    def test_unlimited_charge_still_accounts(self):
        budget = TokenBudget(None)
        budget.charge("a" * 40)  # 10 tokens
        self.assertEqual(budget.spent, 10)
        self.assertIsNone(budget.remaining())


class TestGatherEnforcement(unittest.TestCase):
    def setUp(self):
        registry = ToolRegistry()
        registry.register(
            Tool(
                name="big_tool",
                description="Big.",
                handler=lambda **kw: {"notes": "x" * 4000},
            )
        )
        registry.register(
            Tool(
                name="small_tool",
                description="Small.",
                handler=lambda **kw: {"notes": "ok"},
            )
        )
        self.registry = registry

    def test_hosted_limit_skips_the_over_budget_tool(self):
        config = Config(
            llm_base_url=OPENAI_BASE_URL, token_budget_per_job=100
        )
        context, sources, _links = _gather(
            self.registry,
            [("big_tool", {}), ("small_tool", {})],
            TokenBudget(config.effective_token_budget),
        )
        self.assertNotIn("big_tool", sources)
        self.assertIn(
            "Skipped: would exceed the token budget.", context["big_tool"]
        )
        self.assertIn("small_tool", sources)

    def test_ollama_enforces_the_configured_limit(self):
        config = Config(
            llm_base_url=OLLAMA_BASE_URL, token_budget_per_job=100
        )
        context, sources, _links = _gather(
            self.registry,
            [("big_tool", {}), ("small_tool", {})],
            TokenBudget(config.effective_token_budget),
        )
        self.assertNotIn("big_tool", sources)
        self.assertIn(
            "Skipped: would exceed the token budget.", context["big_tool"]
        )
        self.assertIn("small_tool", sources)


class TestApplyTokenBudget(_EnvCleanCase):
    def test_save_persists_to_env_and_takes_effect(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = _temp_config(tmp)
            result = apply_token_budget(config, 4000)
            self.assertEqual(result["token_budget_per_job"], 4000)
            # The default LLM is Ollama, so the saved limit is capped
            # at the local context budget.
            self.assertEqual(
                result["effective_token_budget"], LOCAL_CONTEXT_BUDGET_TOKENS
            )
            self.assertFalse(result["unlimited"])
            _lines, values = read_env_file(config.env_path)
            self.assertEqual(values["HARNESS_TOKEN_BUDGET"], "4000")

    def test_save_with_hosted_llm_is_enforced(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = _temp_config(tmp)
            # The hosted choice has to be saved first: the reload
            # inside apply_token_budget reads the LLM from .env, so
            # a constructor-only base URL would revert to Ollama.
            from harness.setup import apply_llm_choice

            apply_llm_choice(config, "openai", api_key="sk-test")
            result = apply_token_budget(config, 4000)
        self.assertEqual(result["effective_token_budget"], 4000)
        self.assertFalse(result["unlimited"])

    def test_string_value_is_accepted(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = _temp_config(tmp)
            result = apply_token_budget(config, "4000")
        self.assertEqual(result["token_budget_per_job"], 4000)

    def test_invalid_values_raise_and_write_nothing(self):
        for bad in ("abc", "0", "-5", "", "4.5", None):
            with self.subTest(bad=bad):
                with tempfile.TemporaryDirectory() as tmp:
                    config = _temp_config(tmp)
                    with self.assertRaises(ValueError):
                        apply_token_budget(config, bad)
                    self.assertFalse(os.path.exists(config.env_path))

    def test_parse_accepts_plain_integers_only(self):
        self.assertEqual(parse_token_budget("8000"), 8000)
        self.assertEqual(parse_token_budget(8000), 8000)
        with self.assertRaises(ValueError):
            parse_token_budget("eight thousand")


class TestTokenBudgetState(unittest.TestCase):
    def test_ollama_state_shows_the_local_cap(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = _temp_config(tmp)
            queue = ApprovalQueue(config.approvals_file)
            state = token_budget_state(queue, config)
        self.assertEqual(state["budget_per_job"], 8000)
        self.assertEqual(
            state["effective_token_budget"], LOCAL_CONTEXT_BUDGET_TOKENS
        )
        self.assertFalse(state["unlimited"])

    def test_hosted_state_shows_the_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = _temp_config(
                tmp, llm_base_url=OPENAI_BASE_URL, token_budget_per_job=4000
            )
            queue = ApprovalQueue(config.approvals_file)
            state = token_budget_state(queue, config)
        self.assertEqual(state["budget_per_job"], 4000)
        self.assertEqual(state["effective_token_budget"], 4000)
        self.assertFalse(state["unlimited"])


class TestTokenBudgetEndpoints(_EnvCleanCase):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config = _temp_config(self.tmp.name)
        self.app = create_app(self.config)
        self.client = TestClient(
            self.app, headers={"X-Belay-Token": self.app.state.csrf_token}
        )

    def test_post_llm_with_token_budget_saves_both(self):
        res = self.client.post(
            "/api/setup/llm",
            json={
                "provider": "ollama",
                "model": "llama3.1:8b",
                "token_budget": 4000,
            },
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["token_budget_per_job"], 4000)
        self.assertEqual(
            res.json()["effective_token_budget"], LOCAL_CONTEXT_BUDGET_TOKENS
        )
        self.assertFalse(res.json()["unlimited"])
        state = self.client.get("/api/setup").json()
        self.assertEqual(state["llm"]["token_budget_per_job"], 4000)
        self.assertFalse(state["llm"]["token_budget_unlimited"])

    def test_post_llm_with_hosted_provider_applies_the_limit(self):
        res = self.client.post(
            "/api/setup/llm",
            json={
                "provider": "openai",
                "api_key": "sk-test",
                "model": "gpt-4o-mini",
                "token_budget": 4000,
            },
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["effective_token_budget"], 4000)
        self.assertFalse(res.json()["unlimited"])
        state = self.client.get("/api/setup").json()
        self.assertFalse(state["llm"]["token_budget_unlimited"])

    def test_bad_token_budget_is_400_and_saves_nothing(self):
        res = self.client.post(
            "/api/setup/llm",
            json={
                "provider": "openai",
                "api_key": "sk-test",
                "token_budget": "abc",
            },
        )
        self.assertEqual(res.status_code, 400)
        # Validation runs before anything is written: the LLM choice
        # is unchanged too, not just the limit.
        state = self.client.get("/api/setup").json()
        self.assertEqual(state["llm"]["provider"], "ollama")
        self.assertFalse(os.path.exists(self.config.env_path))

    def test_llm_save_without_token_budget_leaves_limit_unchanged(self):
        res = self.client.post(
            "/api/setup/llm",
            json={"provider": "ollama", "model": "llama3.1:8b"},
        )
        self.assertEqual(res.status_code, 200)
        state = self.client.get("/api/setup").json()
        self.assertEqual(state["llm"]["token_budget_per_job"], 8000)

    def test_settings_page_has_the_token_limit_input(self):
        res = self.client.get("/")
        self.assertEqual(res.status_code, 200)
        self.assertIn('id="llm-token-budget"', res.text)


class TestSweepRespectsTheEffectiveBudget(_EnvCleanCase):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.csv_path = os.path.join(self.tmp.name, "accounts.csv")
        row = [
            "Beta Corp",
            "beta.example",
            "80000",
            "USD",
            "2027-03-01",
            "yellow",
            "Bob",
            "Software",
            "50",
            "",
            "1",
            "2026-11-20",
            "",
            "",
            "",
            "",
            "",
            "",
            "SSO login fails|Open|High|6",
        ]
        with open(self.csv_path, "w", encoding="utf-8", newline="") as f:
            f.write(_CSV_HEADER)
            f.write(",".join(row) + "\n")

    def _config(self, llm_base_url, budget):
        return _temp_config(
            self.tmp.name,
            csv_accounts_file=self.csv_path,
            llm_base_url=llm_base_url,
            token_budget_per_job=budget,
        )

    def _registry(self, config):
        from connectors.csv.tools import csv_crm_tools

        registry = ToolRegistry()
        for tool in csv_crm_tools(config):
            registry.register(tool)
        for name in (
            "gmail_search_messages",
            "gong_search_transcripts",
            "zoom_search_transcripts",
            "zendesk_list_tickets",
            "linear_list_issues",
            "slack_search_messages",
        ):
            registry.register(
                Tool(
                    name=name,
                    description="Empty stub for %s." % name,
                    handler=lambda **kw: {
                        "matches": [],
                        "tickets": [],
                        "issues": [],
                    },
                )
            )
        return registry

    def test_hosted_tiny_budget_finds_no_signals(self):
        config = self._config(OPENAI_BASE_URL, 1)
        result = run_sweep(self._registry(config), config, today=TODAY)
        self.assertEqual(result["accounts"], 1)
        self.assertEqual(result["results"][0]["signal_count"], 0)
        self.assertEqual(result["results"][0]["severity"], "none")

    def test_ollama_tiny_budget_finds_no_signals(self):
        """Deliberate, not a regression: Ollama used to ignore the
        configured budget (unlimited), so a tiny limit still gathered
        signals. The v0.20.1 cap enforces the limit for local runs
        too, so a 1-token budget leaves no room for any signal and
        none are found. This codifies the enforcement."""
        config = self._config(OLLAMA_BASE_URL, 1)
        result = run_sweep(self._registry(config), config, today=TODAY)
        self.assertEqual(result["accounts"], 1)
        self.assertEqual(result["results"][0]["signal_count"], 0)
        self.assertEqual(result["results"][0]["severity"], "none")


class TestSetupStateIncludesTokenBudget(unittest.TestCase):
    def test_state_carries_the_limit_and_the_local_cap(self):
        state = setup_state(Config())
        self.assertEqual(state["llm"]["token_budget_per_job"], 8000)
        self.assertFalse(state["llm"]["token_budget_unlimited"])
        hosted = Config(
            llm_base_url=OPENAI_BASE_URL, token_budget_per_job=4000
        )
        state = setup_state(hosted)
        self.assertEqual(state["llm"]["token_budget_per_job"], 4000)
        self.assertFalse(state["llm"]["token_budget_unlimited"])


class TestLocalCapGuardsTheContextWindow(unittest.TestCase):
    """v0.20.1: a briefer run built a 5,466-token prompt from bloated
    memory and Ollama rejected it with HTTP 400 (default context
    4096). The local cap trims memory to fit before the prompt is
    built."""

    def _bloated_memory_file(self, tmp, records=30):
        path = os.path.join(tmp, "memory.json")
        entries = [
            {
                "id": "mem-%02d" % i,
                "account": "Acme Corp",
                "agent": "briefer",
                "draft_id": "appr-%02d" % i,
                "outcome": "approved",
                "timestamp": "2026-12-05T00:00:%02d+00:00" % i,
                "excerpt": "x" * 600,
            }
            for i in range(records)
        ]
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"Acme Corp": entries}, f)
        return path

    def test_bloated_memory_is_trimmed_to_the_local_cap(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._bloated_memory_file(tmp)
            budget = TokenBudget(Config().effective_token_budget)
            text = _memory_context(
                {"memory_file": path}, "Acme Corp", budget
            )
        self.assertTrue(text)
        self.assertLessEqual(budget.spent, LOCAL_CONTEXT_BUDGET_TOKENS)
        # The rendered memory plus headroom for the task text, the
        # system prompt, and the response still fits the default
        # 4096-token context window.
        self.assertLessEqual(estimate_tokens(text), 4096 - 800)
        # Newest first: the latest record survives, the oldest is cut.
        self.assertIn("00:00:29", text)
        self.assertNotIn("00:00:00", text)

    def test_local_cap_leaves_room_in_the_default_context(self):
        self.assertLessEqual(LOCAL_CONTEXT_BUDGET_TOKENS + 1000, 4096)


class TestEmptyDraftRetry(unittest.TestCase):
    """v0.20.1: a reasoning model can spend the whole context thinking
    and return an empty draft. execute_job retries with half the
    budget instead of queueing the empty draft."""

    def _fake_agent(self, empty_first=True):
        from harness.agents.core import Agent, Draft

        calls = []

        class _ProbeAgent(Agent):
            name = "retry-probe"
            display_name = "Retry Probe"
            description = "Test-only agent."
            keywords = []

            def run(self, job, registry, llm, budget):
                calls.append(budget.max_tokens)
                if empty_first and len(calls) == 1:
                    return Draft(text="   ", agent=self.name, job=job)
                if empty_first:
                    return Draft(
                        text="real draft", agent=self.name, job=job
                    )
                return Draft(text="", agent=self.name, job=job)

        return _ProbeAgent(), calls

    def test_empty_first_draft_retries_with_half_the_budget(self):
        from harness.run import AGENTS, execute_job

        agent, calls = self._fake_agent(empty_first=True)
        with tempfile.TemporaryDirectory() as tmp:
            config = _temp_config(tmp, token_budget_per_job=100)
            with mock.patch.dict(AGENTS, {"retry-probe": agent}):
                item, draft, _agent, _route = execute_job(
                    config,
                    {
                        "text": "probe",
                        "agent": "retry-probe",
                        "account": "Acme Corp",
                    },
                )
        self.assertEqual(draft.text, "real draft")
        self.assertEqual(item.draft, "real draft")
        # v0.20.3: a recovered draft is not flagged empty.
        self.assertFalse(item.empty)
        self.assertEqual(calls, [100, 50])

    def test_persistent_empty_draft_gives_up_after_two_retries(self):
        from harness.run import AGENTS, execute_job

        agent, calls = self._fake_agent(empty_first=False)
        with tempfile.TemporaryDirectory() as tmp:
            config = _temp_config(tmp, token_budget_per_job=100)
            with mock.patch.dict(AGENTS, {"retry-probe": agent}):
                item, draft, _agent, _route = execute_job(
                    config,
                    {
                        "text": "probe",
                        "agent": "retry-probe",
                        "account": "Acme Corp",
                    },
                )
        self.assertEqual(draft.text, "")
        # v0.20.3: the given-up draft is flagged empty on the item.
        self.assertTrue(item.empty)
        self.assertEqual(calls, [100, 50, 25])


if __name__ == "__main__":
    unittest.main()
