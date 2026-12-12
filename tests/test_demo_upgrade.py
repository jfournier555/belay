"""Tests for the demo data upgrade: a ten-account book, the
Monday brief centerpiece, the champion-departure scenario, and the
feedback loop in the seeded data.

Everything runs against temp store files with Ollama mocked
unreachable, so the drafts are stub-labeled and no network or real
store is ever touched. The seed runs through the real execution
path (execute_job) against the installed sample CSV.
"""

import csv
import json
import os
import re
import tempfile
import unittest
from datetime import date
from unittest import mock

from harness import AGENTS, ApprovalQueue, Config
from harness.escalations import EscalationStore
from harness.memory import AccountMemory
from harness.scheduler import ScheduleStore
from harness.setup import (
    DEMO_BOOK,
    DEMO_PORTFOLIO_ACCOUNT,
    clear_demo,
    seed_demo,
)


def _temp_config(tmpdir):
    return Config(
        approvals_file=os.path.join(tmpdir, "approvals.json"),
        memory_file=os.path.join(tmpdir, "memory.json"),
        schedules_file=os.path.join(tmpdir, "schedules.json"),
        escalations_file=os.path.join(tmpdir, "escalations.json"),
        mcp_servers_file=os.path.join(tmpdir, "mcp-servers.json"),
    )


class TestDemoUpgrade(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self.config = _temp_config(self._tmpdir.name)
        for target, kwargs in (
            ("harness.llm.ollama_reachable", {"return_value": False}),
            ("harness.setup.ollama_reachable", {"return_value": False}),
            (
                "harness.setup.ollama_models",
                {"return_value": ["llama3.1:8b"]},
            ),
            ("harness.setup.ollama_cli_present", {"return_value": False}),
        ):
            patcher = mock.patch(target, **kwargs)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.out_lines = []
        self.report = seed_demo(
            self.config,
            confirm=True,
            input_fn=lambda prompt="": "",
            out=self.out_lines.append,
        )
        self.assertEqual(self.report["status"], "seeded")
        self.items = ApprovalQueue(self.config.approvals_file).list_all()

    def _by_agent(self, agent, account=None):
        return [
            item
            for item in self.items
            if item.agent == agent
            and (account is None or item.job.get("account") == account)
        ]

    def _sample_rows(self):
        path = os.path.join(self._tmpdir.name, "sample_accounts.csv")
        with open(path, newline="", encoding="utf-8") as f:
            return {row["name"]: row for row in csv.DictReader(f)}

    def test_seeded_accounts_count_and_health_coverage(self):
        accounts = {
            item.job.get("account")
            for item in self.items
            if item.job.get("account") != DEMO_PORTFOLIO_ACCOUNT
        }
        self.assertEqual(accounts, set(DEMO_BOOK))
        self.assertEqual(len(accounts), 10)
        self.assertEqual(self.report["accounts"], list(DEMO_BOOK))

        rows = self._sample_rows()
        seeded_rows = [rows[name] for name in DEMO_BOOK]
        health = {row["health"] for row in seeded_rows}
        self.assertEqual(health, {"green", "yellow", "red"})
        notes = " ".join(row["notes"].lower() for row in seeded_rows)
        # The named states, in the data: healthy, expansion-ready,
        # champion departed, at-risk.
        self.assertIn("healthy", notes)
        self.assertIn("expansion-ready", notes)
        self.assertIn("champion tom okafor left", notes)
        self.assertIn("at risk", notes)
        # Renewals spread across roughly 30/60/90-day windows
        # (measured from the soonest seeded renewal, so the test
        # does not rot as the static sample dates age).
        renewals = sorted(
            date.fromisoformat(row["renewal_date"]) for row in seeded_rows
        )
        offsets = [(d - renewals[0]).days for d in renewals]
        self.assertTrue(any(o <= 30 for o in offsets), offsets)
        self.assertTrue(any(31 <= o <= 60 for o in offsets), offsets)
        self.assertTrue(any(o > 60 for o in offsets), offsets)

    def test_drafts_span_all_agents(self):
        agents = {item.agent for item in self.items}
        self.assertEqual(agents, set(AGENTS))
        self.assertEqual(len(agents), 28)
        # Varying degrees of usage: heavy agents repeat, light
        # agents appear once.
        from collections import Counter
        per_agent = Counter(item.agent for item in self.items)
        self.assertGreaterEqual(per_agent["renewal-desk"], 4)
        self.assertGreaterEqual(per_agent["risk-watcher"], 4)
        self.assertEqual(per_agent["portfolio-digest"], 1)
        self.assertEqual(per_agent["scout"], 1)
        self.assertEqual(self.report["counts"]["approvals"], 40)
        statuses = sorted(item.status for item in self.items)
        self.assertEqual(statuses.count("approved"), 6)
        self.assertEqual(statuses.count("edited"), 3)
        self.assertEqual(statuses.count("rejected"), 2)
        self.assertEqual(statuses.count("pending"), 29)
        for item in self.items:
            self.assertTrue(item.draft.strip())
            # Core drafts are stub-labeled with Ollama down;
            # showcase drafts carry their demo label instead.
            self.assertTrue(
                "STUB DRAFT" in item.draft
                or "Demo draft" in item.draft,
                item.agent,
            )

    def test_monday_brief_present_and_centerpiece(self):
        briefs = self._by_agent("portfolio-digest")
        self.assertEqual(len(briefs), 1)
        brief = briefs[0]
        self.assertEqual(brief.id, self.report["monday_brief_id"])
        self.assertEqual(brief.job.get("account"), DEMO_PORTFOLIO_ACCOUNT)
        self.assertEqual(brief.status, "approved")
        self.assertIn("Portfolio digest (harness-computed)", brief.draft)
        self.assertIn("Top actions for the week", brief.draft)
        self.assertIn("Ember Financial", brief.draft)
        self.assertIn("Total accounts: 10", brief.draft)
        # Discoverable: the seed output names it as the centerpiece,
        # and a weekly Monday schedule keeps it coming.
        self.assertIn("Monday brief", "\n".join(self.out_lines))
        self.assertIn("centerpiece", "\n".join(self.out_lines))
        monday = [
            s
            for s in ScheduleStore(self.config.schedules_file).list()
            if s.agent == "portfolio-digest"
        ]
        self.assertEqual(len(monday), 1)
        self.assertEqual(monday[0].cadence, "weekly")
        self.assertEqual(monday[0].weekday, 0)  # Monday

    def test_champion_departure_draft_surfaces_successor(self):
        drafts = self._by_agent("champion-change", "Cascade Logistics")
        self.assertEqual(len(drafts), 1)
        draft = drafts[0]
        self.assertEqual(draft.job.get("champion"), "Tom Okafor")
        self.assertEqual(draft.job.get("successor"), "Lee Park")
        self.assertIn("Tom Okafor", draft.draft)
        self.assertIn("Lee Park", draft.draft)
        self.assertIn("Successor known: Lee Park", draft.draft)
        # The next step is in the draft, not just the finding.
        self.assertIn("Days 1-7", draft.draft)
        self.assertIn("reach the successor", draft.draft)
        # The stakeholder map it composes from is seeded too.
        self.assertEqual(
            len(self._by_agent("stakeholder-mapper", "Cascade Logistics")),
            1,
        )

    def test_feedback_loop_memory_and_followup_draft(self):
        memory = AccountMemory(self.config.memory_file)
        acme_records = memory.records_for("Acme Corp")
        edited = [r for r in acme_records if r.outcome == "edited"]
        self.assertEqual(len(edited), 1)
        self.assertIn(
            "lead with the renewal date, not the health score",
            edited[0].correction,
        )
        followups = [
            item for item in self.items if item.id == self.report["followup_id"]
        ]
        self.assertEqual(len(followups), 1)
        followup = followups[0]
        self.assertEqual(followup.agent, "renewal-desk")
        self.assertEqual(followup.job.get("account"), "Acme Corp")
        self.assertEqual(followup.status, "pending")
        # The follow-up ran after the edit and carries the correction
        # in its gathered memory context: the loop is in the data.
        edited_item = self._by_agent("renewal-desk", "Acme Corp")
        edited_ids = [i.id for i in edited_item if i.status == "edited"]
        self.assertEqual(edited[0].draft_id, edited_ids[0])
        order = [item.id for item in self.items]
        self.assertGreater(
            order.index(followup.id), order.index(edited_ids[0])
        )
        self.assertIn(
            "lead with the renewal date, not the health score",
            followup.draft,
        )

    def test_marker_covers_all_seeded_ids(self):
        marker_path = os.path.join(self._tmpdir.name, "demo-seed.json")
        with open(marker_path, encoding="utf-8") as f:
            marker = json.load(f)
        self.assertEqual(
            set(marker["approvals"]), {item.id for item in self.items}
        )
        memory = AccountMemory(self.config.memory_file)
        memory_ids = {
            record.id
            for account, _count in memory.accounts()
            for record in memory.records_for(account)
        }
        marked_memory = {
            record_id
            for ids in marker["memory"].values()
            for record_id in ids
        }
        self.assertEqual(marked_memory, memory_ids)
        self.assertEqual(
            set(marker["schedules"]),
            {s.id for s in ScheduleStore(self.config.schedules_file).list()},
        )
        self.assertEqual(
            set(marker["escalations"]),
            {
                r.id
                for r in EscalationStore(
                    self.config.escalations_file
                ).list_all()
            },
        )

    def test_clear_demo_removes_only_demo(self):
        # Plant real records in every store after seeding.
        queue = ApprovalQueue(
            self.config.approvals_file,
            memory=AccountMemory(self.config.memory_file),
        )
        real_item = queue.submit(
            agent="briefer",
            job={"account": "Real Corp"},
            draft="real draft",
            sources=[],
        )
        queue.approve(real_item.id, note="Real approval.")
        real_schedule = ScheduleStore(self.config.schedules_file).add(
            {
                "agent": "briefer",
                "account": "Real Corp",
                "cadence": "daily",
                "time": "08:00",
                "timezone": "America/Los_Angeles",
                "stub": True,
            },
            valid_agents=set(AGENTS),
        )
        real_escalation = EscalationStore(
            self.config.escalations_file
        ).create(
            account="Real Corp",
            signal_key="real-signal",
            signal_kind="support",
            severity="high",
            summary="Real escalation.",
        )

        report = clear_demo(self.config, out=lambda text: None)
        self.assertEqual(report["status"], "cleared")
        self.assertEqual(report["counts"]["approvals"], 40)
        self.assertEqual(report["counts"]["memory"], 11)
        self.assertEqual(report["counts"]["schedules"], 2)

        remaining = ApprovalQueue(self.config.approvals_file).list_all()
        self.assertEqual([item.id for item in remaining], [real_item.id])
        memory = AccountMemory(self.config.memory_file)
        self.assertEqual(memory.accounts(), [("Real Corp", 1)])
        schedules = ScheduleStore(self.config.schedules_file).list()
        self.assertEqual([s.id for s in schedules], [real_schedule.id])
        escalations = EscalationStore(
            self.config.escalations_file
        ).list_all()
        self.assertEqual([r.id for r in escalations], [real_escalation.id])
        self.assertFalse(
            os.path.exists(os.path.join(self._tmpdir.name, "demo-seed.json"))
        )

    def test_fictional_domains_only(self):
        rows = self._sample_rows()
        for name in DEMO_BOOK:
            self.assertTrue(rows[name]["domain"].endswith(".example"), name)
            for contact in rows[name]["contacts"].split(";"):
                match = re.search(r"<([^<>]+)>", contact)
                if match:
                    self.assertTrue(
                        match.group(1).endswith(".example"), contact
                    )
        # No seeded draft carries a non-fictional email domain.
        for item in self.items:
            for email in re.findall(
                r"[\w.+-]+@([\w-]+(?:\.[\w-]+)+)", item.draft
            ):
                self.assertTrue(
                    email.endswith(".example")
                    or email.endswith(".invalid"),
                    (item.agent, email),
                )


if __name__ == "__main__":
    unittest.main()
