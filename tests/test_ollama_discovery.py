"""Tests for Ollama network discovery (v0.20.0).

No real network is touched: ollama_reachable and ollama_models are
patched at the harness.ollama_discovery module level, and the subnet
is faked. The contract: discovery finds a verified Ollama host fast,
never mistakes an open port for Ollama, and respects the opt-out.
"""

import os
import tempfile
import unittest
from unittest import mock

import harness.ollama_discovery as discovery


class TestDiscoverOllama(unittest.TestCase):
    def test_opt_out_returns_none_without_probing(self):
        with mock.patch.dict(os.environ, {"BELAY_NO_AUTO_DISCOVER": "1"}), \
                mock.patch.object(
                    discovery, "ollama_reachable"
                ) as reachable:
            self.assertIsNone(discovery.discover_ollama())
            reachable.assert_not_called()

    def test_localhost_hit_returns_immediately(self):
        def fake_reachable(url, timeout=None):
            return "127.0.0.1" in url

        with mock.patch.object(
            discovery, "ollama_reachable", side_effect=fake_reachable
        ), mock.patch.object(
            discovery, "ollama_models", return_value=["llama3.1:8b"]
        ), mock.patch.object(
            discovery, "_get_local_subnet", return_value=None
        ):
            self.assertEqual(
                discovery.discover_ollama(),
                "http://127.0.0.1:11434",
            )

    def test_open_port_without_api_tags_does_not_count(self):
        # Reachable /models but /api/tags returns None: not Ollama.
        with mock.patch.object(
            discovery, "ollama_reachable", return_value=True
        ), mock.patch.object(
            discovery, "ollama_models", return_value=None
        ), mock.patch.object(
            discovery, "_get_local_subnet", return_value=None
        ), mock.patch.object(
            discovery.socket, "gethostbyname",
            side_effect=discovery.socket.gaierror,
        ):
            self.assertIsNone(discovery.discover_ollama())

    def test_common_ips_tried_before_full_sweep(self):
        probed = []

        def fake_reachable(url, timeout=None):
            probed.append(url)
            return "192.168.1.100" in url

        with mock.patch.object(
            discovery, "ollama_reachable", side_effect=fake_reachable
        ), mock.patch.object(
            discovery, "ollama_models", return_value=["llama3.1:8b"]
        ), mock.patch.object(
            discovery, "_get_local_subnet", return_value="192.168.1"
        ), mock.patch.object(
            discovery.socket, "gethostbyname",
            side_effect=discovery.socket.gaierror,
        ):
            self.assertEqual(
                discovery.discover_ollama(),
                "http://192.168.1.100:11434",
            )
        # The .100 hit is in the common list, so the sweep never runs:
        # no octet outside the common list is probed.
        common = {"1", "100", "101", "2", "50", "10", "254"}
        for url in probed:
            octet = url.split(".")[3].split(":")[0]
            if "192.168.1" in url:
                self.assertIn(octet, common)

    def test_nothing_found_returns_none(self):
        with mock.patch.object(
            discovery, "ollama_reachable", return_value=False
        ), mock.patch.object(
            discovery, "_get_local_subnet", return_value="192.168.1"
        ), mock.patch.object(
            discovery.socket, "gethostbyname",
            side_effect=discovery.socket.gaierror,
        ):
            self.assertIsNone(discovery.discover_ollama(timeout=1.0))


class TestIntegrateDiscovery(unittest.TestCase):
    def _write_env(self, path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write("# Belay env\n")

    def test_found_host_saves_base_url_with_v1(self):
        with tempfile.TemporaryDirectory() as d:
            env_path = d + "/.env"
            self._write_env(env_path)
            lines = []
            with mock.patch.object(
                discovery, "discover_ollama",
                return_value="http://192.168.1.5:11434",
            ), mock.patch.object(
                discovery, "ollama_models",
                return_value=["llama3.1:8b"],
            ):
                self.assertTrue(
                    discovery.integrate_discovery(
                        env_path, "llama3.1:8b", out=lines.append
                    )
                )
            with open(env_path, encoding="utf-8") as f:
                content = f.read()
            self.assertIn(
                "HARNESS_LLM_BASE_URL=http://192.168.1.5:11434/v1", content
            )
            self.assertNotIn("HARNESS_LLM_MODEL", content)

    def test_missing_default_model_picks_first_available(self):
        with tempfile.TemporaryDirectory() as d:
            env_path = d + "/.env"
            self._write_env(env_path)
            lines = []
            with mock.patch.object(
                discovery, "discover_ollama",
                return_value="http://192.168.1.5:11434",
            ), mock.patch.object(
                discovery, "ollama_models", return_value=["qwen3.5:4b"]
            ):
                self.assertTrue(
                    discovery.integrate_discovery(
                        env_path, "llama3.1:8b", out=lines.append
                    )
                )
            with open(env_path, encoding="utf-8") as f:
                content = f.read()
            self.assertIn("HARNESS_LLM_MODEL=qwen3.5:4b", content)

    def test_nothing_found_returns_false_silently(self):
        with tempfile.TemporaryDirectory() as d:
            env_path = d + "/.env"
            self._write_env(env_path)
            lines = []
            with mock.patch.object(
                discovery, "discover_ollama", return_value=None
            ):
                self.assertFalse(
                    discovery.integrate_discovery(
                        env_path, "llama3.1:8b", out=lines.append
                    )
                )
            self.assertEqual(lines, [])
            with open(env_path, encoding="utf-8") as f:
                self.assertNotIn("HARNESS_LLM_BASE_URL", f.read())


if __name__ == "__main__":
    unittest.main()
