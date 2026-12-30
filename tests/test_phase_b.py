"""Tests for v0.20.11 Phase B capability.

Search (live stores), renewal calendar (date edges), QBR PDF
(approval gate + audit), risk notifications and engagement alerts
(dedupe, threshold, batch, cooldown), outbound-sequence agent,
PyPI packaging metadata, and the seller-language dashboard.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone

from harness.approvals import ApprovalQueue
from harness.audit import AuditLog
from harness.config import Config
from harness.memory import AccountMemory
from harness.notifications import (
    AlertFeedStore,
    NotificationStore,
    check_alert_feeds,
    notify_from_sweep,
    parse_feed,
)
from harness.qbr_pdf import (
    QBRExportRefused,
    build_qbr_pdf,
    export_qbr_pdf,
    pull_kpis,
    qbr_filename,
)
from harness.renewals import build_calendar, parse_calendar_date
from harness.search import search_stores


class PhaseBTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.queue = ApprovalQueue(os.path.join(self.tmp.name, "approvals.json"))
        self.memory = AccountMemory(os.path.join(self.tmp.name, "memory.json"))


class TestSearch(PhaseBTestCase):
    def test_search_drafts_and_memory_live(self):
        item = self.queue.submit(
            "champion-change", {"account": "Cascade Logistics"},
            "Champion departed. Tom Okafor left; Lee Park succeeds.",
        )
        self.queue.approve(item.id)
        # Decision recorded only with memory attached; record directly.
        self.memory.record(item, "approved")
        result = search_stores(self.queue, self.memory, "champion departed")
        self.assertEqual(result["counts"]["drafts"], 1)
        self.assertEqual(result["counts"]["memory"], 1)
        # Live stores: a draft queued after the first search is found
        # by the next one; no index to sync.
        self.queue.submit(
            "briefer", {"account": "Acme Corp"}, "Champion departed note."
        )
        again = search_stores(self.queue, self.memory, "champion departed")
        self.assertEqual(again["counts"]["drafts"], 2)

    def test_search_filters_and_empty_query(self):
        self.queue.submit("briefer", {"account": "Acme Corp"}, "SSO fix ships.")
        self.queue.submit("risk-watcher", {"account": "Ember Financial"}, "SSO risk.")
        by_agent = search_stores(self.queue, self.memory, "SSO", agent="briefer")
        self.assertEqual(by_agent["counts"]["drafts"], 1)
        by_account = search_stores(
            self.queue, self.memory, "SSO", account="ember financial"
        )
        self.assertEqual(by_account["counts"]["drafts"], 1)
        self.assertEqual(
            search_stores(self.queue, self.memory, "")["results"], []
        )
        self.assertEqual(
            search_stores(self.queue, self.memory, "nonexistentterm")["results"],
            [],
        )


class TestRenewalCalendar(unittest.TestCase):
    def test_month_buckets_windows_and_overdue(self):
        rows = [
            {"account": "Acme", "date": "2027-02-15", "amount": 120000},
            {"account": "Beacon", "date": "2027-03-01", "amount": 85000},
            {"account": "Late", "date": "2026-12-01", "amount": 5000},
            {"account": "NoDate", "date": None, "amount": 1},
            {"account": "NoAmount", "date": "2027-02-20", "amount": None},
        ]
        view = build_calendar(rows, today=date(2026, 12, 30), months=4)
        self.assertEqual([m["month"] for m in view["months"]],
                         ["2026-12", "2027-01", "2027-02", "2027-03"])
        feb = view["months"][2]
        self.assertEqual(feb["count"], 2)
        self.assertEqual(feb["value"], 120000)
        self.assertEqual(len(view["overdue"]), 1)
        self.assertEqual(view["undated"], 1)
        self.assertEqual(view["windows"]["next_90d"]["count"], 3)

    def test_date_edges_no_timezone_shift(self):
        # A UTC-midnight timestamp keeps its written calendar date.
        self.assertEqual(
            parse_calendar_date("2027-02-15T00:00:00Z"), date(2027, 2, 15)
        )
        self.assertEqual(parse_calendar_date("2027-02-29"), None)  # not leap
        self.assertEqual(
            parse_calendar_date("2028-02-29"), date(2028, 2, 29)
        )
        # Month rollover across the year boundary.
        view = build_calendar([], today=date(2026, 12, 31), months=3)
        self.assertEqual([m["month"] for m in view["months"]],
                         ["2026-12", "2027-01", "2027-02"])
        # Renewal today is not overdue; yesterday is.
        view = build_calendar(
            [{"account": "A", "date": "2026-12-30"},
             {"account": "B", "date": "2026-12-29"}],
            today=date(2026, 12, 30), months=1,
        )
        self.assertEqual([i["account"] for i in view["overdue"]], ["B"])


class _FakeTool:
    def __init__(self, handler):
        self.handler = handler


class _FakeRegistry:
    def __init__(self, tools):
        self._tools = tools

    def get(self, name):
        if name not in self._tools:
            raise KeyError(name)
        return self._tools[name]


def _qbr_registry():
    return _FakeRegistry({
        "salesforce_get_account": _FakeTool(lambda account: {
            "name": account, "arr": 120000, "health": "green",
            "renewal_date": "2027-02-15",
        }),
        "salesforce_list_opportunities": _FakeTool(lambda account: {
            "opportunities": [
                {"stage": "Negotiation", "amount": 120000},
                {"stage": "Closed Won", "amount": 5000},
            ],
        }),
        "salesforce_list_cases": _FakeTool(lambda account: {
            "cases": [
                {"status": "Working", "priority": "High"},
                {"status": "Closed", "priority": "High"},
            ],
        }),
    })


class TestQBRPdf(PhaseBTestCase):
    def _qbr_draft(self, status="pending"):
        item = self.queue.submit(
            "qbr-builder", {"account": "Acme Corp"},
            "Outcomes delivered [S1]. Adoption steady [S2]. "
            "Next quarter: expansion.",
            citations=[
                {"id": "S1", "source": "salesforce_get_account",
                 "label": "Account: Acme Corp", "url": "https://example.com/a"},
                {"id": "S2", "source": "slack_search_messages"},
            ],
            unknowns=[{"label": "Recent activity",
                       "question": "What shows adoption?"}],
        )
        if status == "approved":
            self.queue.approve(item.id)
        elif status == "edited":
            self.queue.edit(item.id, item.draft + " Edited.")
        elif status == "rejected":
            self.queue.reject(item.id)
        return self.queue.get(item.id)

    def test_export_only_from_approved_and_audited(self):
        audit = AuditLog(os.path.join(self.tmp.name, "audit.jsonl"))
        for status in ("pending", "edited", "rejected"):
            item = self._qbr_draft(status)
            with self.assertRaises(QBRExportRefused):
                export_qbr_pdf(item, _qbr_registry(), audit)
        # Refusals audit nothing.
        self.assertEqual(audit.entries(), [])
        approved = self._qbr_draft("approved")
        pdf = export_qbr_pdf(approved, _qbr_registry(), audit, actor="test")
        self.assertTrue(pdf.startswith(b"%PDF-1.4"))
        self.assertIn(b"Acme Corp", pdf)
        self.assertIn(b"$120,000", pdf)
        self.assertIn(b"[S1]", pdf)
        self.assertIn(b"Open questions", pdf)
        entries = audit.search(decision="qbr_exported")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["draft_id"], approved.id)
        self.assertEqual(entries[0]["actor"], "test")

    def test_non_qbr_agent_refused(self):
        item = self.queue.submit(
            "briefer", {"account": "Acme Corp"}, "Brief."
        )
        self.queue.approve(item.id)
        with self.assertRaises(QBRExportRefused):
            export_qbr_pdf(self.queue.get(item.id), _qbr_registry(), None)

    def test_kpi_gaps_are_unknown_never_guessed(self):
        rows, gaps = pull_kpis(_FakeRegistry({}), "Acme Corp")
        values = dict(rows)
        self.assertEqual(values["ARR"], "unknown")
        self.assertEqual(values["Open cases"], "unknown")
        self.assertTrue(gaps)

    def test_filename(self):
        item = self._qbr_draft("approved")
        self.assertEqual(
            qbr_filename(item, today=date(2026, 12, 30)),
            "qbr-acme-corp-2026-12-30.pdf",
        )


class TestNotifications(PhaseBTestCase):
    def _store(self):
        return NotificationStore(os.path.join(self.tmp.name, "notifications.json"))

    def test_dedupe_refresh_and_cooldown_reopen(self):
        store = self._store()
        now = datetime(2026, 12, 30, tzinfo=timezone.utc)
        _item, created = store.notify(
            "risk", "Ember Financial", "high risk", now=now
        )
        self.assertTrue(created)
        item, created = store.notify(
            "risk", "Ember Financial", "high risk", now=now
        )
        self.assertFalse(created)
        self.assertEqual(item["seen_count"], 2)
        self.assertEqual(len(store.list_open()), 1)
        store.acknowledge(item["id"], now=now)
        # Same signal inside cooldown stays acknowledged.
        store.notify("risk", "Ember Financial", "high risk",
                     now=now + timedelta(days=1))
        self.assertEqual(store.list_open(), [])
        # Still firing after cooldown reopens.
        store.notify("risk", "Ember Financial", "high risk",
                     now=now + timedelta(days=8))
        self.assertEqual(len(store.list_open()), 1)

    def test_sweep_threshold_and_digest_batch(self):
        store = self._store()
        result = {"results": [
            {"account": "Ember Financial", "severity": "high",
             "top_signal": "Three sev-1s"},
            {"account": "Foxglove Media", "severity": "medium",
             "top_signal": "Adoption stalled"},
            {"account": "Acme Corp", "severity": "none",
             "top_signal": "No churn signals found."},
        ]}
        counts = notify_from_sweep(store, result)
        self.assertEqual(counts, {"created": 1, "refreshed": 0, "skipped": 2})
        again = notify_from_sweep(store, result)
        self.assertEqual(again["refreshed"], 1)
        digest = store.digest()
        self.assertEqual(digest["open_count"], 1)
        self.assertEqual(digest["accounts"][0]["worst_severity"], "high")
        # Medium is opt-in.
        notify_from_sweep(store, result, min_severity="medium")
        self.assertEqual(store.digest()["open_count"], 2)


RSS = """<?xml version="1.0"?>
<rss version="2.0"><channel><title>Alerts</title>
<item><title>Acme Corp opens new office</title>
<link>https://example.com/1</link><guid>guid-1</guid>
<pubDate>Wed, 30 Dec 2026 08:00:00 GMT</pubDate></item>
</channel></rss>"""

ATOM = """<?xml version="1.0"?>
<feed xmlns="http://www.w3.org/2005/Atom"><title>Google Alerts</title>
<entry><title>Acme hiring</title>
<link href="https://example.com/2"/><id>tag:2</id>
<published>2026-12-30T08:00:00Z</published></entry></feed>"""


class TestEngagementAlerts(PhaseBTestCase):
    def test_parse_rss_and_atom(self):
        self.assertEqual(parse_feed(RSS)[0]["guid"], "guid-1")
        atom = parse_feed(ATOM)[0]
        self.assertEqual(atom["link"], "https://example.com/2")
        with self.assertRaises(ValueError):
            parse_feed("not xml")

    def test_check_feeds_dedupes_and_names_gaps(self):
        feeds = AlertFeedStore(os.path.join(self.tmp.name, "alerts.json"))
        notifications = NotificationStore(
            os.path.join(self.tmp.name, "notifications.json")
        )
        feeds.add("Acme Corp", "https://example.com/feed", "google-alerts")
        feeds.add("Broken Co", "https://example.com/broken", "rss")

        def fetch(url):
            if "broken" in url:
                raise RuntimeError("HTTP 404")
            return RSS

        first = check_alert_feeds(feeds, notifications, fetch=fetch)
        self.assertEqual(first["created"], 1)
        self.assertEqual(len(first["gaps"]), 1)
        second = check_alert_feeds(feeds, notifications, fetch=fetch)
        self.assertEqual(second["created"], 0)
        self.assertEqual(second["refreshed"], 1)
        self.assertEqual(len(notifications.list_open()), 1)
        self.assertEqual(
            notifications.list_open()[0]["kind"], "engagement"
        )

    def test_feed_validation(self):
        feeds = AlertFeedStore(os.path.join(self.tmp.name, "alerts.json"))
        with self.assertRaises(ValueError):
            feeds.add("Acme Corp", "not-a-url")
        with self.assertRaises(ValueError):
            feeds.add("", "https://example.com/feed")


class TestOutboundAgent(unittest.TestCase):
    def test_roster_contract_and_keywords(self):
        from harness.agents import AGENTS

        self.assertEqual(len(AGENTS), 32)
        agent = AGENTS["outbound-sequence"]
        self.assertTrue(agent.required_sources)
        self.assertIn("outbound sequence", agent.keywords)

    def test_eval_case_exists(self):
        from harness.evals import GOLDEN_CASES

        agents = {case.agent for case in GOLDEN_CASES}
        self.assertIn("outbound-sequence", agents)


class TestPackaging(unittest.TestCase):
    def test_pyproject_metadata_complete(self):
        import tomllib

        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "pyproject.toml"), "rb") as f:
            data = tomllib.load(f)
        project = data["project"]
        self.assertEqual(project["name"], "belay")
        self.assertTrue(project["description"])
        self.assertTrue(project["keywords"])
        self.assertTrue(project["classifiers"])
        self.assertIn("Repository", project["urls"])
        self.assertEqual(
            project["scripts"]["belay"], "harness.run:main"
        )
        package_data = data["tool"]["setuptools"]["package-data"]
        self.assertIn("dashboard.html", package_data["harness"])


class TestDashboardPhaseB(PhaseBTestCase):
    def _client(self):
        from fastapi.testclient import TestClient

        from harness.dashboard import create_app

        config = Config(
            approvals_file=os.path.join(self.tmp.name, "approvals.json"),
            memory_file=os.path.join(self.tmp.name, "memory.json"),
            schedules_file=os.path.join(self.tmp.name, "schedules.json"),
            escalations_file=os.path.join(self.tmp.name, "escalations.json"),
            mcp_servers_file=os.path.join(self.tmp.name, "mcp.json"),
            sweep_file=os.path.join(self.tmp.name, "sweep.json"),
            audit_file=os.path.join(self.tmp.name, "audit.jsonl"),
            notifications_file=os.path.join(self.tmp.name, "notifications.json"),
            alerts_file=os.path.join(self.tmp.name, "alerts.json"),
            csv_accounts_file=os.path.join(
                os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                "connectors", "csv", "sample_accounts.csv",
            ),
            stub_mode=True,
        )
        return TestClient(create_app(config)), config

    def test_search_renewals_and_state_surfaces(self):
        self.queue.submit(
            "briefer", {"account": "Acme Corp"}, "SSO fix ships next week."
        )
        client, _config = self._client()
        found = client.get("/api/search", params={"q": "SSO"}).json()
        self.assertEqual(found["counts"]["drafts"], 1)
        renewals = client.get("/api/renewals").json()
        self.assertIn("months", renewals)
        self.assertIn("windows", renewals)
        state = client.get("/api/state").json()
        self.assertIn("notifications", state)
        self.assertIn("alert_feeds", state)

    def test_qbr_pdf_endpoint_gate(self):
        item = self.queue.submit(
            "qbr-builder", {"account": "Acme Corp"},
            "Outcomes [S1]. Adoption. Next quarter plan.",
            citations=[{"id": "S1", "source": "salesforce_get_account"}],
        )
        client, config = self._client()
        refused = client.get("/api/approvals/%s/qbr.pdf" % item.id)
        self.assertEqual(refused.status_code, 409)
        self.queue.approve(item.id)
        ok = client.get("/api/approvals/%s/qbr.pdf" % item.id)
        self.assertEqual(ok.status_code, 200)
        self.assertTrue(ok.content.startswith(b"%PDF"))
        entries = AuditLog(config.audit_file).search(decision="qbr_exported")
        self.assertEqual(len(entries), 1)

    def test_seller_language_and_mobile_css(self):
        client, _config = self._client()
        text = client.get("/").text
        for label in ("Today", "Needs You", "Book", "Renewals",
                      "Alerts", "Search", "Nothing sends without you"):
            self.assertIn(label, text)
        self.assertIn("@media (max-width: 640px)", text)
        self.assertIn("position: sticky", text)
        self.assertIn("proof-details", text)


if __name__ == "__main__":
    unittest.main()
