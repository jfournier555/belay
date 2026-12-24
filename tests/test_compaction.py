"""Tests for context compaction: bounded memory summaries,
context caps, protected queue state, stores untouched."""

import json
import os
import tempfile
import unittest

from harness.agents.core import _build_prompt
from harness.compaction import (
    compact_context,
    compact_memory_text,
    truncate_middle,
)
from harness.memory import AccountMemory, MemoryRecord
from harness.summarizer import TokenBudget


def _records(count, excerpt_chars=200):
    return [
        MemoryRecord(
            id="mem-%d" % i,
            account="Acme Corp",
            agent="briefer",
            draft_id="appr-%d" % i,
            outcome="approved",
            timestamp="2026-01-%02dT00:00:00+00:00" % (count - i),
            excerpt=("record %d " % i) + "x" * excerpt_chars,
        )
        for i in range(count)
    ]


class TestMemoryCompaction(unittest.TestCase):
    def test_bounded_with_many_records(self):
        text = compact_memory_text(_records(50), max_chars=6000)
        self.assertLessEqual(len(text), 6000)
        self.assertIn("record 0", text)

    def test_older_records_become_summary_lines(self):
        text = compact_memory_text(_records(10), max_chars=6000)
        # Newest five full (excerpt intact), older summarized:
        # the summary line carries the date and outcome.
        self.assertIn("- [2026-01-01", text)

    def test_dropped_records_counted(self):
        text = compact_memory_text(_records(50), max_chars=800)
        self.assertLessEqual(len(text), 800)
        self.assertIn("compacted away", text)

    def test_nothing_fits_is_empty(self):
        self.assertEqual(compact_memory_text(_records(3), max_chars=10), "")
        self.assertEqual(compact_memory_text([], max_chars=6000), "")

    def test_render_respects_budget_and_store_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "memory.json")
            memory = AccountMemory(path)
            memory._records["Acme Corp"] = list(reversed(_records(20)))
            memory._save()
            before = open(path, encoding="utf-8").read()
            text = AccountMemory(path).render(
                "Acme Corp", TokenBudget(None)
            )
            self.assertLessEqual(len(text), 6000)
            # Prompt context only: the store file is byte-identical.
            self.assertEqual(open(path, encoding="utf-8").read(), before)
            data = json.loads(before)
            self.assertEqual(len(data["Acme Corp"]), 20)


class TestContextCompaction(unittest.TestCase):
    def test_per_entry_and_total_caps(self):
        context = {
            "salesforce_get_account": "a" * 30000,
            "slack_search_messages": "b" * 30000,
            "gong_search_transcripts": "c" * 30000,
        }
        compacted = compact_context(context, total_max_chars=20000)
        total = sum(len(v) for v in compacted.values())
        self.assertLessEqual(total, 20000 + 200)
        self.assertEqual(list(compacted), list(context))
        # Input not mutated.
        self.assertEqual(len(context["salesforce_get_account"]), 30000)

    def test_overflow_entry_placeholder_not_vanished(self):
        context = {
            "salesforce_get_account": "a" * 5000,
            "slack_search_messages": "b" * 5000,
        }
        compacted = compact_context(context, total_max_chars=5100)
        self.assertIn("compacted", compacted["slack_search_messages"])

    def test_protected_queue_state_never_dropped(self):
        context = {
            "salesforce_get_account": "a" * 5000,
            "prior_agent_drafts": "p" * 5000,
            "escalations": "e" * 5000,
            "memory": "m" * 5000,
        }
        compacted = compact_context(context, total_max_chars=1000)
        self.assertEqual(compacted["prior_agent_drafts"], "p" * 5000)
        self.assertEqual(compacted["escalations"], "e" * 5000)
        self.assertEqual(compacted["memory"], "m" * 5000)

    def test_prompt_context_bounded(self):
        prompt = _build_prompt(
            "briefer",
            {"salesforce_get_account": "a" * 100000},
            "Draft a brief.",
        )
        self.assertLess(len(prompt), 20000)
        self.assertIn("compacted away", prompt)
        self.assertIn("[S1] salesforce_get_account", prompt)

    def test_truncate_middle_marks_cut(self):
        text = truncate_middle("a" * 100 + "b" * 100, 80)
        self.assertLessEqual(len(text), 80)
        self.assertIn("compacted away", text)
        self.assertTrue(text.startswith("a"))
        self.assertTrue(text.endswith("b"))


if __name__ == "__main__":
    unittest.main()
