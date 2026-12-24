"""Tests for squad mode (Ask Belay, v0.20.5, scope section 6).

Runs against fake LLMs and a patched ollama_models: no network, no
Ollama. The vote, the retry-then-drop, the self-consistency
fallback, the single-answer fallback, and the log line are what is
under test.
"""

import json
import os
import tempfile
import time
import unittest
from unittest import mock

import httpx

from harness.ask import ask, answer_question
from harness.llm import OpenAICompatibleLLM, StubLLM
from harness.registry import Tool, ToolRegistry
from harness.run import build_parser
from harness.squad import (
    SELF_CONSISTENCY_TEMPERATURE,
    majority_vote,
    run_squad,
    select_squad_models,
)
from harness.summarizer import TokenBudget


def _registry() -> ToolRegistry:
    """A registry with the stub tools the ask path gathers from."""
    registry = ToolRegistry(crm="salesforce")
    registry.register(
        Tool(
            name="salesforce_get_account",
            description="Get an account record.",
            handler=lambda **kw: {"name": kw.get("account"), "health": 85},
        )
    )
    return registry


class FakeSquadLLM:
    """Scripted per-model answers. Each model has a queue of
    responses; calls pop from the front, and the last response
    repeats, so a retry sees the next scripted answer."""

    def __init__(self, by_model: dict):
        self.by_model = {name: list(answers) for name, answers in by_model.items()}
        self.calls: list[dict] = []

    def complete(self, prompt, system=None, model=None, temperature=None):
        self.calls.append(
            {
                "prompt": prompt,
                "system": system,
                "model": model,
                "temperature": temperature,
            }
        )
        answers = self.by_model.get(model or "", [""])
        if len(answers) > 1:
            return answers.pop(0)
        return answers[0] if answers else ""


class SleepingLLM(FakeSquadLLM):
    """One model sleeps before answering, to prove the global
    timeout votes on what finished."""

    def __init__(self, by_model, sleep_models):
        super().__init__(by_model)
        self.sleep_models = sleep_models

    def complete(self, prompt, system=None, model=None, temperature=None):
        if model in self.sleep_models:
            time.sleep(5)
        return super().complete(prompt, system, model, temperature)


class TestMajorityVote(unittest.TestCase):
    def test_keeps_two_of_three_and_drops_singletons(self):
        answers = [
            "Acme renews in June. The health score is 85. The sky is blue.",
            "Acme renews in June. The health score is 85. The moon is cheese.",
            "Acme renews in June. The contract is annual. The sky is blue.",
        ]
        text, kept, total = majority_vote(answers)
        self.assertEqual(
            text,
            "Acme renews in June. The health score is 85. The sky is blue.",
        )
        self.assertEqual(kept, 3)
        self.assertEqual(total, 5)

    def test_normalization_matches_case_and_punctuation(self):
        answers = [
            "Acme renews in June.",
            "acme renews in june!",
            "Something else entirely.",
        ]
        text, kept, total = majority_vote(answers)
        self.assertEqual(text, "Acme renews in June.")
        self.assertEqual(kept, 1)

    def test_no_overlap_is_empty_consensus(self):
        text, kept, total = majority_vote(["One thing.", "Another thing.", "Third thing."])
        self.assertEqual(text, "")
        self.assertEqual(kept, 0)

    def test_paraphrased_facts_reach_consensus(self):
        # v0.20.7: the live failure mode. Three models, same facts,
        # different words. Exact-sentence matching scored zero here.
        answers = [
            "Acme renews in June 2027. The health score is 85 and falling.",
            "The Acme renewal lands in June 2027. Health sits at 85, down lately.",
            "Acme's contract renews June 2027. Their champion left in March.",
        ]
        text, kept, total = majority_vote(answers)
        self.assertGreaterEqual(kept, 1)
        self.assertIn("June 2027", text)

    def test_disagreeing_numbers_never_merge(self):
        answers = [
            "The health score is 85.",
            "The health score is 40.",
            "The health score is 85.",
        ]
        text, kept, total = majority_vote(answers)
        self.assertEqual(text, "The health score is 85.")
        self.assertEqual(kept, 1)
        self.assertEqual(total, 2)

    def test_single_shared_word_never_merges(self):
        answers = [
            "Acme expanded seats.",
            "Acme cut budget.",
            "Globex expanded seats.",
        ]
        text, kept, total = majority_vote(answers)
        self.assertEqual(kept, 0)


class TestSelectSquadModels(unittest.TestCase):
    def test_prefers_family_diversity(self):
        pulled = ["llama3.1:8b", "llama3.1:70b", "qwen3.5:4b", "gemma3:12b"]
        self.assertEqual(
            select_squad_models(pulled),
            ["llama3.1:8b", "qwen3.5:4b", "gemma3:12b"],
        )

    def test_fewer_than_three_passes_through(self):
        self.assertEqual(select_squad_models(["qwen3.5:4b"]), ["qwen3.5:4b"])
        self.assertEqual(select_squad_models([]), [])

    def test_persona_and_custom_models_never_auto_selected(self):
        # Regression: a pulled persona model (joi, built on an
        # abliterated qwen) joined the squad on the live host
        # because auto-selection took every pulled model. Persona
        # and custom names are excluded; base families fill in.
        pulled = [
            "joi:latest",
            "huihui_ai/qwen3.5-abliterated:9b",
            "my-persona:latest",
            "some-custom-model:latest",
            "qwen3.5:9b",
            "llama3.1:8b",
            "gemma3:12b",
        ]
        self.assertEqual(
            select_squad_models(pulled),
            ["qwen3.5:9b", "llama3.1:8b", "gemma3:12b"],
        )

    def test_only_persona_models_pulled_selects_nothing(self):
        # No eligible spoke: the caller falls back to the
        # single-model answer instead of voting with a persona.
        self.assertEqual(
            select_squad_models(["joi:latest", "qwen3.5-abliterated:9b"]),
            [],
        )

    def test_embedding_models_excluded(self):
        self.assertEqual(
            select_squad_models(["nomic-embed-text:latest", "phi4:14b"]),
            ["phi4:14b"],
        )

    def test_explicit_models_honored_as_given(self):
        llm = FakeSquadLLM(
            {
                "joi:latest": ["Health is 85. Renewal is soon."],
                "qwen3.5:9b": ["Health is 85. Renewal is soon."],
                "llama3.1:8b": ["Health is 85. Renewal is soon."],
            }
        )
        with tempfile.TemporaryDirectory() as tmp:
            result = run_squad(
                "prompt",
                "system",
                llm,
                explicit_models=["joi:latest", "qwen3.5:9b", "llama3.1:8b"],
                log_path=os.path.join(tmp, "squad_runs.jsonl"),
            )
        self.assertIsNotNone(result)
        self.assertIn("joi:latest", result.models_used)


class TestSquadAsk(unittest.TestCase):
    def setUp(self):
        self.budget = TokenBudget(None)
        self.job = {"text": "What is the health of Acme Corp?", "account": "Acme Corp"}
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.log_path = os.path.join(self.tmp.name, "squad_runs.jsonl")
        # The log goes to the temp dir, never the real data dir.
        self._patcher = mock.patch(
            "harness.squad.default_store_path", return_value=self.log_path
        )
        self._patcher.start()
        self.addCleanup(self._patcher.stop)

    def _run(self, llm, models):
        with mock.patch("harness.squad.ollama_models", return_value=models):
            return answer_question(
                "What is the health of Acme Corp?",
                _registry(),
                llm,
                self.budget,
                dict(self.job),
                squad=True,
            )

    def test_squad_false_is_unchanged(self):
        answer = answer_question(
            "What is the health of Acme Corp?",
            _registry(),
            StubLLM(),
            self.budget,
            dict(self.job),
            squad=False,
        )
        self.assertIn("STUB DRAFT", answer.text)

    def test_ask_squad_false_is_unchanged(self):
        kind, result = ask(
            "What is the health of Acme Corp?",
            _registry(),
            StubLLM(),
            self.budget,
            dict(self.job),
            squad=False,
        )
        self.assertEqual(kind, "question")
        self.assertIn("STUB DRAFT", result.text)

    def test_vote_keeps_shared_sentences(self):
        llm = FakeSquadLLM(
            {
                "llama3.1:8b": ["Acme renews in June. The health score is 85. The sky is blue."],
                "qwen3.5:4b": ["Acme renews in June. The health score is 85. The moon is cheese."],
                "gemma3:12b": ["Acme renews in June. The contract is annual. The sky is blue."],
            }
        )
        answer = self._run(llm, ["llama3.1:8b", "qwen3.5:4b", "gemma3:12b"])
        self.assertEqual(
            answer.text,
            "Acme renews in June. The health score is 85. The sky is blue.",
        )
        self.assertNotIn("moon", answer.text)
        self.assertNotIn("annual", answer.text)
        self.assertIn("salesforce_get_account", answer.sources)

    def test_spokes_get_distinct_system_prompts(self):
        llm = FakeSquadLLM(
            {
                "llama3.1:8b": ["Acme renews in June."],
                "qwen3.5:4b": ["Acme renews in June."],
                "gemma3:12b": ["Acme renews in June."],
            }
        )
        self._run(llm, ["llama3.1:8b", "qwen3.5:4b", "gemma3:12b"])
        systems = [call["system"] for call in llm.calls]
        self.assertEqual(len(systems), 3)
        self.assertEqual(len(set(systems)), 3)

    def test_empty_model_retry_then_drop(self):
        llm = FakeSquadLLM(
            {
                "llama3.1:8b": ["", ""],
                "qwen3.5:4b": ["Acme renews in June. The health score is 85."],
                "gemma3:12b": ["Acme renews in June. The health score is 85."],
            }
        )
        answer = self._run(llm, ["llama3.1:8b", "qwen3.5:4b", "gemma3:12b"])
        self.assertEqual(answer.text, "Acme renews in June. The health score is 85.")
        llama_calls = [c for c in llm.calls if c["model"] == "llama3.1:8b"]
        # One retry, at half the prompt: the second prompt is half
        # the length of the first.
        self.assertEqual(len(llama_calls), 2)
        self.assertEqual(
            len(llama_calls[1]["prompt"]), len(llama_calls[0]["prompt"]) // 2
        )

    def test_empty_model_recovers_on_retry(self):
        llm = FakeSquadLLM(
            {
                "llama3.1:8b": ["", "Acme renews in June. The health score is 85."],
                "qwen3.5:4b": ["Acme renews in June. The health score is 85."],
                "gemma3:12b": ["Acme renews in June. The health score is 85."],
            }
        )
        answer = self._run(llm, ["llama3.1:8b", "qwen3.5:4b", "gemma3:12b"])
        self.assertEqual(answer.text, "Acme renews in June. The health score is 85.")

    def test_self_consistency_with_one_model(self):
        llm = FakeSquadLLM(
            {
                "qwen3.5:4b": [
                    "Acme renews in June. The health score is 85.",
                    "Acme renews in June. The contract is annual.",
                    "Acme renews in June. The health score is 85.",
                ]
            }
        )
        answer = self._run(llm, ["qwen3.5:4b"])
        self.assertEqual(answer.text, "Acme renews in June. The health score is 85.")
        self.assertEqual(len(llm.calls), 3)
        self.assertTrue(all(c["model"] == "qwen3.5:4b" for c in llm.calls))
        self.assertTrue(
            all(c["temperature"] == SELF_CONSISTENCY_TEMPERATURE for c in llm.calls)
        )

    def test_no_models_falls_back_to_single_answer(self):
        answer = self._run(StubLLM(), None)
        self.assertIn("STUB DRAFT", answer.text)

    def test_empty_model_list_falls_back_to_single_answer(self):
        answer = self._run(StubLLM(), [])
        self.assertIn("STUB DRAFT", answer.text)

    def test_squad_failure_falls_back_to_single_answer(self):
        # A squad that raises on every call degrades to the single
        # answer instead of crashing the ask path.
        class ExplodingLLM:
            def complete(self, prompt, system=None, model=None, temperature=None):
                if model is not None:
                    raise RuntimeError("boom")
                return StubLLM().complete(prompt, system=system)

        answer = self._run(ExplodingLLM(), ["llama3.1:8b", "qwen3.5:4b", "gemma3:12b"])
        self.assertIn("STUB DRAFT", answer.text)

    def test_logging_writes_one_line(self):
        llm = FakeSquadLLM(
            {
                "llama3.1:8b": ["Acme renews in June [S1]. The health score is 85 [S1]."],
                "qwen3.5:4b": ["Acme renews in June [S1]. The health score is 85 [S1]."],
                "gemma3:12b": ["Acme renews in June [S1]. The health score is 85 [S1]."],
            }
        )
        self._run(llm, ["llama3.1:8b", "qwen3.5:4b", "gemma3:12b"])
        with open(self.log_path, encoding="utf-8") as f:
            lines = [line for line in f if line.strip()]
        self.assertEqual(len(lines), 1)
        record = json.loads(lines[0])
        self.assertEqual(record["mode"], "squad")
        self.assertEqual(
            record["models_used"], ["llama3.1:8b", "qwen3.5:4b", "gemma3:12b"]
        )
        self.assertGreater(record["tokens_sent"], 0)
        self.assertGreater(record["tokens_received"], 0)
        self.assertEqual(record["consensus_sentences"], 2)
        self.assertEqual(record["total_sentences"], 2)
        self.assertIs(record["verification_passed"], True)
        self.assertEqual(record["billed_cost_usd"], 0)
        self.assertIsNone(record["cloud_billing_equivalence_usd"])
        self.assertIn("cloud_billing_equivalence_note", record)


class TestRunSquadTimeout(unittest.TestCase):
    def test_timeout_votes_on_finished_answers(self):
        llm = SleepingLLM(
            {
                "llama3.1:8b": ["Acme renews in June. The health score is 85."],
                "qwen3.5:4b": ["Acme renews in June. The health score is 85."],
                "gemma3:12b": ["Acme renews in June. The health score is 85."],
            },
            sleep_models={"llama3.1:8b"},
        )
        result = run_squad(
            "prompt",
            "system",
            llm,
            models=["llama3.1:8b", "qwen3.5:4b", "gemma3:12b"],
            timeout=0.5,
            log_path=os.path.join(tempfile.mkdtemp(), "squad_runs.jsonl"),
        )
        self.assertIsNotNone(result)
        self.assertEqual(result.text, "Acme renews in June. The health score is 85.")
        self.assertEqual(result.models_used, ["qwen3.5:4b", "gemma3:12b"])


class TestTemperaturePassthrough(unittest.TestCase):
    def _client_with_captured_body(self):
        captured: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured["body"] = json.loads(request.content.decode())
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": "hello back"}}]},
            )

        transport = httpx.MockTransport(handler)
        fake_http_client = lambda timeout, url: httpx.Client(  # noqa: E731
            timeout=timeout, transport=transport
        )
        return captured, fake_http_client

    def test_default_temperature_stays_0_3(self):
        captured, fake_http_client = self._client_with_captured_body()
        with mock.patch("harness.llm.http_client", fake_http_client):
            client = OpenAICompatibleLLM(api_key="sk-test", base_url="https://example.invalid/v1")
            client.complete("hi")
        self.assertEqual(captured["body"]["temperature"], 0.3)

    def test_given_temperature_is_passed_through(self):
        captured, fake_http_client = self._client_with_captured_body()
        with mock.patch("harness.llm.http_client", fake_http_client):
            client = OpenAICompatibleLLM(api_key="sk-test", base_url="https://example.invalid/v1")
            client.complete("hi", temperature=0.7)
        self.assertEqual(captured["body"]["temperature"], 0.7)

    def test_stub_accepts_temperature(self):
        out = StubLLM().complete("Task: x.\n\nContext:\n- a: 1\n", temperature=0.7)
        self.assertIn("STUB DRAFT", out)


class TestSquadCliFlag(unittest.TestCase):
    def test_ask_parser_has_squad_flag(self):
        parser = build_parser()
        args = parser.parse_args(["ask", "What is the health?", "--squad"])
        self.assertTrue(args.squad)
        self.assertEqual(args.question, "What is the health?")

    def test_ask_parser_squad_defaults_off(self):
        parser = build_parser()
        args = parser.parse_args(["ask", "What is the health?"])
        self.assertFalse(args.squad)


class TestSquadRemoteOllamaHost(unittest.TestCase):
    def test_model_lookup_uses_configured_remote_host(self):
        # A remote Ollama host (HARNESS_LLM_BASE_URL) must be the
        # server asked for pulled models; the localhost default
        # silently disabled squad mode for remote setups.
        llm = FakeSquadLLM({
            "llama3.1:8b": ["Acme renews in June 2027."],
            "qwen3.5:9b": ["Acme renews in June 2027."],
            "gemma3:12b": ["Acme renews in June 2027."],
        })
        llm.base_url = "http://192.168.1.5:11434/v1"
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch(
                "harness.squad.ollama_models",
                return_value=["llama3.1:8b", "qwen3.5:9b", "gemma3:12b"],
            ) as lookup:
                result = run_squad(
                    "prompt", "system", llm,
                    log_path=os.path.join(tmp, "squad_runs.jsonl"),
                )
        lookup.assert_called_once_with("http://192.168.1.5:11434")
        self.assertIsNotNone(result)
        self.assertGreaterEqual(result.consensus_sentences, 1)


if __name__ == "__main__":
    unittest.main()
