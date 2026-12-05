"""Tests for the Ollama first-run flow (v0.20.0).

No Ollama is required: the server probes and the CLI check are
patched out, and the pull path is exercised through an injected
http_post that yields the same JSON events Ollama's /api/pull
streams. The one real assertion is the contract: a missing Ollama
never blocks a run.
"""

import unittest
from unittest import mock

import harness.ollama as ollama


class TestProgressBar(unittest.TestCase):
    def test_half(self):
        bar = ollama._progress_bar(50, 100)
        self.assertIn("50%", bar)
        self.assertIn("#" * 15, bar)

    def test_zero_total(self):
        self.assertIn("...", ollama._progress_bar(0, 0))

    def test_full(self):
        self.assertIn("100%", ollama._progress_bar(100, 100))


class TestEnsureOllama(unittest.TestCase):
    def test_non_interactive_never_pulls(self):
        with mock.patch.object(ollama, "ollama_reachable", return_value=False), \
                mock.patch.object(ollama, "ollama_installed", return_value=True), \
                mock.patch.object(ollama, "start_ollama") as start:
            self.assertFalse(ollama.ensure_ollama(interactive=False))
            start.assert_not_called()

    def test_missing_ollama_prints_instructions(self):
        lines = []
        with mock.patch.object(ollama, "ollama_reachable", return_value=False), \
                mock.patch.object(ollama, "ollama_installed", return_value=False):
            self.assertFalse(ollama.ensure_ollama(out=lines.append))
        self.assertTrue(any("ollama.com" in line for line in lines))

    def test_already_ready_returns_true(self):
        with mock.patch.object(ollama, "ollama_reachable", return_value=True), \
                mock.patch.object(ollama, "ollama_models", return_value=["llama3.1:8b"]):
            self.assertTrue(ollama.ensure_ollama(interactive=False))

    def test_start_failure_continues_with_stub(self):
        lines = []
        with mock.patch.object(ollama, "ollama_reachable", return_value=False), \
                mock.patch.object(ollama, "ollama_installed", return_value=True), \
                mock.patch.object(ollama, "start_ollama", return_value=False):
            self.assertFalse(ollama.ensure_ollama(out=lines.append))
        self.assertTrue(any("stub LLM" in line for line in lines))


class TestPullModel(unittest.TestCase):
    def test_already_pulled_skips_download(self):
        with mock.patch.object(ollama, "ollama_models", return_value=["llama3.1:8b"]):
            self.assertTrue(ollama.pull_model())

    def test_http_pull_streams_progress(self):
        events = [
            {"status": "pulling manifest"},
            {"status": "downloading", "total": 100, "completed": 50},
            {"status": "downloading", "total": 100, "completed": 100},
            {"status": "success"},
        ]

        def fake_post(url, payload):
            self.assertIn("/api/pull", url)
            self.assertEqual(payload["name"], "llama3.1:8b")
            yield from events

        lines = []
        with mock.patch.object(ollama, "ollama_models", return_value=[]), \
                mock.patch.object(ollama, "ollama_cli_available", return_value=False):
            self.assertTrue(
                ollama.pull_model(out=lambda *a, **k: lines.append(" ".join(map(str, a))), http_post=fake_post)
            )
        self.assertTrue(any("pulled" in line for line in lines))

    def test_http_pull_failure_returns_false(self):
        def failing_post(url, payload):
            raise ConnectionError("refused")

        with mock.patch.object(ollama, "ollama_models", return_value=[]), \
                mock.patch.object(ollama, "ollama_cli_available", return_value=False):
            self.assertFalse(ollama.pull_model(http_post=failing_post))


if __name__ == "__main__":
    unittest.main()
