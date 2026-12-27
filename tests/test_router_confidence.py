"""Tests for the router confidence floor (v0.20.10).

Calibration (measured on the eval golden prompts, see
harness/router.py): clear prompts are keyword margin 1 in 11 of
15 cases, so Balanced routes contested 2-1 and uncontested 1-0
and asks only on a contested tie; Ask more also asks on a
contested margin of 1 and on no match; Ask less is the legacy
behavior. Raw thresholds stay in code: the settings payload
carries preset names and descriptions only.
"""

import os
import tempfile
import unittest

from harness import Config
from harness.router import (
    ASK_PRESETS,
    Router,
    keyword_scores,
    normalize_ask_preset,
)
from harness.setup import apply_router_preset, setup_state


class TestPresets(unittest.TestCase):
    def test_thresholds_from_calibration(self):
        self.assertEqual(
            ASK_PRESETS, {"ask_less": 0, "balanced": 1, "ask_more": 2}
        )

    def test_invalid_preset_normalizes_to_balanced_never_ask_less(self):
        for value in (None, "", "bogus", 42):
            self.assertEqual(normalize_ask_preset(value), "balanced")
        self.assertEqual(normalize_ask_preset("Ask More"), "ask_more")
        self.assertEqual(normalize_ask_preset("ask-less"), "ask_less")

    def test_config_default_is_balanced(self):
        self.assertEqual(Config().router_ask_preset, "balanced")


class TestConfidenceFloor(unittest.TestCase):
    def route(self, text, preset="balanced", **job):
        return Router(ask_preset=preset).route({"text": text, **job})

    def test_clear_uncontested_routes_under_every_preset(self):
        for preset in ASK_PRESETS:
            result = self.route("check the risk on Ember Financial", preset)
            self.assertEqual(result.agent, "risk-watcher", preset)
            self.assertFalse(result.needs_clarification, preset)

    def test_clear_contested_2_1_routes_under_balanced(self):
        # The four contested clear golden prompts: runner-up is a
        # generic keyword overlap, margin 1. Balanced must not
        # interrogate clear work.
        cases = {
            "early warning risk brief for Ironpeak Manufacturing": "risk-watcher",
            "the champion left Cascade Logistics, find a successor": "champion-change",
            "champion departed, rebuild the relationship for Acme Corp": "champion-change",
            "quarterly business review for Acme Corp": "qbr-builder",
        }
        for text, agent in cases.items():
            ranked = keyword_scores(text)
            self.assertEqual(ranked[0][1] - ranked[1][1], 1, text)
            result = self.route(text)
            self.assertEqual(result.agent, agent, text)
            self.assertFalse(result.needs_clarification, text)

    def test_contested_tie_asks_under_balanced(self):
        result = self.route("renewal risk for Acme Corp")
        self.assertTrue(result.needs_clarification)
        self.assertIsNone(result.agent)
        self.assertEqual(
            set(result.candidates), {"renewal-desk", "risk-watcher"}
        )
        self.assertIn("Renewal", result.clarification)
        self.assertIn("Risk", result.clarification)
        self.assertEqual(result.margin, 0)

    def test_three_way_tie_names_all_candidates(self):
        result = self.route("renewal risk brief for Acme Corp")
        self.assertTrue(result.needs_clarification)
        self.assertEqual(len(result.candidates), 3)

    def test_ask_more_asks_on_contested_margin_1(self):
        result = self.route(
            "meeting prep for the renewal with Acme Corp", "ask_more"
        )
        self.assertTrue(result.needs_clarification)
        # The same prompt routes under Balanced: margin alone
        # cannot tell it from a clear 2-1, which is the honest
        # limit the preset exists to let the user choose on.
        balanced = self.route("meeting prep for the renewal with Acme Corp")
        self.assertEqual(balanced.agent, "briefer")

    def test_ask_more_asks_on_no_match_balanced_defaults(self):
        result = self.route("help with Acme Corp", "ask_more")
        self.assertTrue(result.needs_clarification)
        self.assertEqual(result.candidates, [])
        balanced = self.route("help with Acme Corp")
        self.assertFalse(balanced.needs_clarification)
        self.assertEqual(balanced.agent, "briefer")

    def test_ask_less_is_legacy_behavior(self):
        result = self.route("renewal risk for Acme Corp", "ask_less")
        self.assertFalse(result.needs_clarification)
        self.assertIsNotNone(result.agent)

    def test_explicit_agent_always_wins(self):
        result = self.route(
            "renewal risk for Acme Corp", "ask_more", agent="risk-watcher"
        )
        self.assertEqual(result.agent, "risk-watcher")
        self.assertFalse(result.needs_clarification)

    def test_job_preset_overrides_router_preset(self):
        result = Router(ask_preset="ask_less").route(
            {
                "text": "renewal risk for Acme Corp",
                "router_ask_preset": "balanced",
            }
        )
        self.assertTrue(result.needs_clarification)


class TestPresetPersistence(unittest.TestCase):
    def _config(self, tmp):
        return Config(env_path=os.path.join(tmp, ".env"))

    def test_apply_router_preset_persists_and_reloads(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(tmp)
            saved = apply_router_preset(config, "ask_more")
            self.assertEqual(saved["ask_preset"], "ask_more")
            self.assertEqual(saved["label"], "Ask more")
            with open(config.env_path) as handle:
                self.assertIn("BELAY_ROUTER_ASK_PRESET=ask_more", handle.read())
            # A second save in the same process takes effect too.
            saved = apply_router_preset(config, "ask less")
            self.assertEqual(saved["ask_preset"], "ask_less")

    def test_unknown_preset_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(tmp)
            with self.assertRaises(ValueError):
                apply_router_preset(config, "sometimes")
            self.assertFalse(os.path.exists(config.env_path))

    def test_setup_state_hides_raw_thresholds(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = setup_state(self._config(tmp))
            router = state["router"]
            self.assertEqual(router["ask_preset"], "balanced")
            self.assertEqual(
                [p["key"] for p in router["presets"]],
                ["ask_less", "balanced", "ask_more"],
            )
            for preset in router["presets"]:
                self.assertEqual(
                    set(preset), {"key", "label", "description"}
                )


if __name__ == "__main__":
    unittest.main()
