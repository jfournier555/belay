"""Tests for the per-agent required-sources contract (v0.20.10,
all 28 agents since v0.20.11 Phase A).

Every agent declares the inputs it requires. Gap detection is
deterministic set membership over gathered sources: a missing
required input surfaces as an unknown question in the draft
text, a failed proof item, and the queue item's structured
unknowns, never filler.
"""

import os
import tempfile
import unittest

from harness import ApprovalQueue
from harness.agents import AGENTS, Draft
from harness.evals import CORE_AGENTS, _eval_registry
from harness.llm import StubLLM
from harness.summarizer import TokenBudget

EXPECTED_LABELS = {
    "risk-watcher": [
        "Account record",
        "Open support records",
        "Renewal opportunity picture",
        "Recent customer signals",
    ],
    "briefer": ["Account record", "Recent activity", "Upcoming meetings"],
    "renewal-desk": [
        "Account record",
        "Open renewal opportunity",
        "Open support cases",
        "Customer messages",
        "Open engineering issues",
    ],
    "champion-change": [
        "Account record",
        "Customer email",
        "Call records",
        "Customer chat signals",
    ],
    "qbr-builder": [
        "Account record",
        "Opportunities and outcomes",
        "Open cases and risks",
        "Recent activity",
    ],
}


def _run(agent, account, missing=(), **job):
    return AGENTS[agent].run(
        {"text": account, "account": account, **job},
        _eval_registry(missing),
        StubLLM(),
        TokenBudget(None),
    )


class TestContractsDeclared(unittest.TestCase):
    def test_core_agents_declare_contracts(self):
        for agent in CORE_AGENTS:
            labels = [r.label for r in AGENTS[agent].required_sources]
            self.assertEqual(labels, EXPECTED_LABELS[agent], agent)
            for required in AGENTS[agent].required_sources:
                self.assertTrue(required.any_of, agent)
                self.assertTrue(required.question.endswith("?"), agent)

    def test_every_agent_declares_a_contract(self):
        self.assertEqual(len(AGENTS), 32)
        for name, agent in AGENTS.items():
            self.assertTrue(agent.required_sources, name)
            for required in agent.required_sources:
                self.assertTrue(required.any_of, name)
                self.assertTrue(required.question.endswith("?"), name)

    def test_missing_detection_is_set_membership(self):
        agent = AGENTS["briefer"]
        draft = Draft(
            text="x",
            agent="briefer",
            job={},
            sources=["salesforce_get_account", "slack_search_messages"],
        )
        missing = agent.missing_required_sources(draft)
        self.assertEqual([m["label"] for m in missing], ["Upcoming meetings"])
        self.assertIn("gcal_list_events", missing[0]["looked_for"])
        # An alternative source satisfies the same input.
        draft.sources = [
            "hubspot_get_company",
            "slack_search_messages",
            "gcal_list_events",
        ]
        self.assertEqual(agent.missing_required_sources(draft), [])


class TestUnknownsSurface(unittest.TestCase):
    def test_missing_input_asks_in_draft_proof_and_queue(self):
        draft = _run(
            "renewal-desk",
            "Harbor Dental",
            missing=("salesforce_list_opportunities",),
        )
        self.assertEqual(
            [u["label"] for u in draft.unknowns],
            ["Open renewal opportunity"],
        )
        self.assertIn("Unknown: Open renewal opportunity", draft.text)
        self.assertIn("Unknowns (harness-computed)", draft.text)
        # The gap is asked, not filled with the opportunity name.
        self.assertNotIn("Harbor Dental - Renewal FY27", draft.text)
        item = next(
            p
            for p in draft.proof
            if p["label"]
            == "Required inputs gathered or asked as unknowns"
        )
        self.assertFalse(item["passed"])
        self.assertIn("Open renewal opportunity", item["detail"])
        with tempfile.TemporaryDirectory() as tmp:
            queue = ApprovalQueue(os.path.join(tmp, "approvals.json"))
            queued = queue.submit(
                agent=draft.agent,
                job=draft.job,
                draft=draft.text,
                sources=draft.sources,
                proof=draft.proof,
                unknowns=draft.unknowns,
            )
            reloaded = ApprovalQueue(queue.path).get(queued.id)
            self.assertEqual(reloaded.status, "pending")
            self.assertEqual(
                [u["label"] for u in reloaded.unknowns],
                ["Open renewal opportunity"],
            )
            self.assertTrue(reloaded.unknowns[0]["question"])

    def test_complete_gather_has_no_unknowns_and_passes_proof(self):
        draft = _run("briefer", "Acme Corp")
        self.assertEqual(draft.unknowns, [])
        self.assertNotIn("Unknowns (harness-computed)", draft.text)
        item = next(
            p
            for p in draft.proof
            if p["label"]
            == "Required inputs gathered or asked as unknowns"
        )
        self.assertTrue(item["passed"])

    def test_champion_identity_unknown_when_none_on_record(self):
        draft = _run("champion-change", "Cascade Logistics")
        self.assertEqual(
            [u["label"] for u in draft.unknowns], ["Champion identity"]
        )
        self.assertIn("Unknown: Champion identity", draft.text)

    def test_named_champion_has_no_identity_unknown(self):
        draft = _run(
            "champion-change",
            "Cascade Logistics",
            champion="Tom Okafor",
            successor="Lee Park",
        )
        self.assertEqual(draft.unknowns, [])

    def test_old_queue_items_without_unknowns_still_load(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "approvals.json")
            queue = ApprovalQueue(path)
            item = queue.submit(
                agent="briefer",
                job={"account": "Acme Corp"},
                draft="Brief.",
            )
            self.assertEqual(item.unknowns, [])
            self.assertEqual(ApprovalQueue(path).get(item.id).unknowns, [])


if __name__ == "__main__":
    unittest.main()
