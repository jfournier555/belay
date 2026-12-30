"""Tests for v0.20.11 Phase C.

Hybrid search (BM25 baseline, embedding fusion, degrade),
LLM judge (locked rubric, stub-safe, report only), health
timeline, dynamic approval thresholds (hard floor), the three
new agents (roster 32), and the toolbar More dropdown.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest

from harness.agents import AGENTS
from harness.approvals import ApprovalQueue
from harness.health_timeline import build_timeline
from harness.hybrid import (
    BM25_WEIGHT,
    EMBED_WEIGHT,
    compare_baseline,
    hybrid_search,
)
from harness.judge import RUBRIC, format_judge_report, judge_draft
from harness.llm import StubLLM
from harness.memory import AccountMemory
from harness.search import search_stores
from harness.thresholds import assess_approval, normalize_preset

DOCS = [
    {"title": "champion departed", "body": "champion left the account"},
    {"title": "renewal plan", "body": "renewal signature next week"},
    {"title": "support case", "body": "upload fails for video team"},
    {"title": "expansion", "body": "two more clinics scoped"},
]


class FakeEmbedder:
    """Semantic-ish fake: 'sponsor quit' maps near champion doc."""

    def embed(self, texts):
        vecs = []
        for t in texts:
            low = t.lower()
            vecs.append([
                1.0 if any(w in low for w in
                           ("champion", "sponsor", "quit", "left")) else 0.0,
                1.0 if "renewal" in low else 0.0,
                0.1,
            ])
        return vecs


class BrokenEmbedder:
    def embed(self, texts):
        raise RuntimeError("model down")


class TestHybridSearch(unittest.TestCase):
    def test_bm25_baseline_ranks_lexical_first(self):
        out = hybrid_search("champion departed", DOCS)
        self.assertEqual(out["mode_used"], "bm25")
        self.assertEqual(out["results"][0]["index"], 0)

    def test_hybrid_adds_semantic_recall(self):
        # No lexical overlap with doc 0; embeddings surface it.
        base = hybrid_search("sponsor quit", DOCS)
        self.assertNotIn(0, [r["index"] for r in base["results"]])
        hybrid = hybrid_search("sponsor quit", DOCS,
                               embedder=FakeEmbedder())
        self.assertEqual(hybrid["mode_used"], "hybrid")
        self.assertIn(0, [r["index"] for r in hybrid["results"]])

    def test_degrade_when_model_errors(self):
        out = hybrid_search("champion", DOCS, embedder=BrokenEmbedder())
        self.assertEqual(out["mode_used"], "bm25-degraded")
        self.assertEqual(out["results"][0]["index"], 0)

    def test_bm25_weighted_above_embeddings(self):
        self.assertGreater(BM25_WEIGHT, EMBED_WEIGHT)

    def test_compare_baseline_measures_delta(self):
        cmp = compare_baseline("sponsor quit", DOCS,
                               embedder=FakeEmbedder())
        self.assertIn(0, cmp["added_by_hybrid"])
        self.assertEqual(cmp["mode_used"], "hybrid")

    def test_search_stores_modes_and_documents(self):
        with tempfile.TemporaryDirectory() as tmp:
            queue = ApprovalQueue(os.path.join(tmp, "a.json"))
            memory = AccountMemory(os.path.join(tmp, "m.json"))
            queue.submit("briefer", {"account": "Acme Corp"},
                         "Champion departed note.")
            docs = [{"id": "d1", "title": "gathered record",
                     "body": "sponsor quit last week",
                     "account": "Acme Corp"}]
            out = search_stores(queue, memory, "sponsor quit",
                                mode="hybrid", embedder=FakeEmbedder(),
                                documents=docs)
            self.assertEqual(out["mode_used"], "hybrid")
            kinds = {r["kind"] for r in out["results"]}
            self.assertIn("document", kinds)
            bm25 = search_stores(queue, memory, "champion",
                                 mode="bm25")
            self.assertEqual(bm25["mode_used"], "bm25")
            self.assertEqual(bm25["counts"]["drafts"], 1)


class FakeJudgeLLM:
    def complete(self, prompt, system=None):
        return json.dumps({
            "scores": {name: 4 for name, _w, _g in RUBRIC},
            "notes": {"grounded": "citations resolve"},
        })


class TestJudge(unittest.TestCase):
    def test_rubric_locked_weights_sum_to_one(self):
        self.assertAlmostEqual(sum(w for _n, w, _g in RUBRIC), 1.0)
        self.assertEqual(
            [n for n, _w, _g in RUBRIC],
            ["grounded", "unknowns_honest", "actionable",
             "seller_voice", "concise"],
        )

    def test_stub_safe_unavailable(self):
        report = judge_draft(StubLLM(), "draft text")
        self.assertEqual(report["status"], "unavailable")
        self.assertIsNone(report["weighted"])
        self.assertIn("unavailable", format_judge_report(report))

    def test_scored_report_only(self):
        report = judge_draft(FakeJudgeLLM(), "draft", agent="briefer")
        self.assertEqual(report["status"], "scored")
        self.assertEqual(report["weighted"], 4.0)
        self.assertIn("approves nothing", format_judge_report(report))

    def test_garbage_reply_invents_no_scores(self):
        class Garbage:
            def complete(self, prompt, system=None):
                return "looks great, 10/10"
        report = judge_draft(Garbage(), "draft")
        self.assertEqual(report["status"], "unavailable")
        self.assertEqual(report["scores"], {})


class TestHealthTimeline(unittest.TestCase):
    def test_movement_from_drafts(self):
        with tempfile.TemporaryDirectory() as tmp:
            queue = ApprovalQueue(os.path.join(tmp, "a.json"))
            memory = AccountMemory(os.path.join(tmp, "m.json"))
            queue.submit("customer-health-review",
                         {"account": "Acme Corp"},
                         "Health band: green. Steady.")
            queue.submit("risk-watcher", {"account": "Acme Corp"},
                         "Overall severity: high. Churn risk.")
            queue.submit("briefer", {"account": "Acme Corp"},
                         "Health band: red but briefer is not a "
                         "health source.")
            queue.submit("risk-watcher", {"account": "Other Co"},
                         "Overall severity: high.")
            tl = build_timeline(queue, memory, account="Acme Corp")
            self.assertEqual(len(tl["points"]), 2)
            self.assertEqual(tl["current"], "red")
            self.assertIn("declining", tl["movement"])
            self.assertEqual(tl["band_changes"], 1)

    def test_no_history_no_interpolation(self):
        tl = build_timeline(None, None, account="Acme Corp")
        self.assertEqual(tl["points"], [])
        self.assertEqual(tl["movement"], "insufficient history")
        self.assertIsNone(tl["current"])


class _Item:
    def __init__(self, draft="plain draft", proof=None, unknowns=None,
                 writes=None, job=None):
        self.draft = draft
        self.proof = proof if proof is not None else [{"passed": True}]
        self.unknowns = unknowns or []
        self.writes = writes or []
        self.job = job or {}


class TestThresholds(unittest.TestCase):
    def test_hard_floor_failed_proof_never_standard(self):
        for preset in ("light", "balanced", "strict"):
            out = assess_approval(
                _Item(proof=[{"passed": False}]), preset)
            self.assertNotEqual(out["level"], "standard", preset)
            self.assertFalse(out["auto_approve"])

    def test_unknowns_floor_and_both_strict(self):
        out = assess_approval(_Item(unknowns=[{"label": "x"}]), "light")
        self.assertEqual(out["level"], "elevated")
        both = assess_approval(
            _Item(proof=[{"passed": False}],
                  unknowns=[{"label": "x"}]), "light")
        self.assertEqual(both["level"], "strict")

    def test_amount_scales_with_preset(self):
        item = _Item(draft="Renewal $150,000 signature.")
        self.assertEqual(assess_approval(item, "light")["level"],
                         "standard")
        self.assertEqual(assess_approval(item, "balanced")["level"],
                         "elevated")
        self.assertEqual(assess_approval(item, "strict")["level"],
                         "strict")

    def test_write_plan_elevates_and_preset_normalizes(self):
        out = assess_approval(_Item(writes=[{"tool": "x"}]), "balanced")
        self.assertEqual(out["level"], "elevated")
        self.assertEqual(normalize_preset("bogus"), "balanced")
        self.assertEqual(normalize_preset("STRICT"), "strict")


class TestNewAgents(unittest.TestCase):
    def test_roster_32_with_contracts(self):
        self.assertEqual(len(AGENTS), 32)
        for name in ("success-plan-tracker",
                     "contract-billing-checker",
                     "procurement-navigator"):
            agent = AGENTS[name]
            self.assertTrue(agent.required_sources, name)
            self.assertTrue(agent.proof_checklist, name)
            self.assertTrue(agent.keywords, name)

    def test_keyword_ownership_no_collisions_with_core(self):
        from harness.router import keyword_scores

        cases = {
            "success plan milestones for Acme Corp":
                "success-plan-tracker",
            "contract check true-up notice window for Acme Corp":
                "contract-billing-checker",
            "procurement buying process for Acme Corp":
                "procurement-navigator",
        }
        for prompt, expected in cases.items():
            ranked = keyword_scores(prompt)
            self.assertTrue(ranked, prompt)
            self.assertEqual(ranked[0][0], expected, prompt)


class TestToolbarDropdown(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = os.path.join(
            os.path.dirname(__file__), "..", "harness",
            "dashboard.html")
        with open(path, encoding="utf-8") as f:
            cls.html = f.read()

    def test_top_level_always_visible(self):
        nav = self.html.split('<nav id="nav"')[1].split("</nav>")[0]
        menu_at = nav.index('id="nav-menu"')
        for label in ("Today", "Needs You", "Book", "Ask Belay"):
            self.assertLess(nav.index(">" + label), menu_at, label)

    def test_more_menu_contents_and_badge(self):
        nav = self.html.split('<nav id="nav"')[1].split("</nav>")[0]
        menu = nav.split('id="nav-menu"')[1]
        for label in ("Renewals", "Alerts", "Search", "CRM updates",
                      "Activity", "Settings"):
            self.assertIn(">" + label, menu, label)
        # Badge on the More button itself, synced with Alerts.
        self.assertIn('id="more-badge"', nav.split('id="nav-menu"')[0])
        self.assertIn('"more-badge"', self.html)

    def test_keyboard_and_esc(self):
        self.assertIn('aria-haspopup="menu"', self.html)
        self.assertIn('aria-expanded', self.html)
        self.assertIn('ev.key === "Escape"', self.html)
        self.assertIn('ev.key === "ArrowDown"', self.html)
        self.assertIn('role="menu"', self.html)


if __name__ == "__main__":
    unittest.main()
