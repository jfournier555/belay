"""Tests for the generic risk model and book helpers (v0.20.5).

harness/book.py is pure functions, no network: risk status from
standard signals only, opportunity stall flags, and the declined
recurring-calendar-instance filter. No live Salesforce, no live
calendar, no LLM.
"""

import unittest
from datetime import date, timedelta

from harness.book import (
    EARLY_STAGES,
    assess_opportunity_stall,
    assess_risk,
    filter_booked_calls,
)

_TODAY = date(2026, 12, 8)


class TestAssessRisk(unittest.TestCase):
    def test_none_when_no_signal_data(self):
        for signals in ({}, {"last_activity_days": None,
                            "close_date_slipped": None,
                            "stage_stalled": None,
                            "open_high_priority_cases": None,
                            "next_call_booked": None}):
            result = assess_risk(signals)
            self.assertEqual(result["status"], "none")
            self.assertEqual(result["reasons"], ["no signal data"])

    def test_bad_when_close_date_slipped(self):
        result = assess_risk(
            {
                "last_activity_days": 2,
                "close_date_slipped": True,
                "stage_stalled": False,
                "open_high_priority_cases": 0,
                "next_call_booked": True,
            }
        )
        self.assertEqual(result["status"], "bad")
        self.assertTrue(result["reasons"])
        self.assertIn("Close date", result["reasons"][0])

    def test_bad_when_cases_and_no_activity(self):
        result = assess_risk(
            {
                "last_activity_days": 45,
                "close_date_slipped": False,
                "stage_stalled": False,
                "open_high_priority_cases": 2,
                "next_call_booked": True,
            }
        )
        self.assertEqual(result["status"], "bad")
        self.assertIn("2", " ".join(result["reasons"]))

    def test_bad_when_cases_and_no_activity_on_record(self):
        result = assess_risk({"open_high_priority_cases": 1})
        self.assertEqual(result["status"], "bad")

    def test_warn_when_cases_but_activity_recent(self):
        result = assess_risk(
            {"last_activity_days": 5, "open_high_priority_cases": 1,
             "next_call_booked": True}
        )
        self.assertEqual(result["status"], "warn")

    def test_warn_when_no_activity_in_30_days(self):
        result = assess_risk({"last_activity_days": 31})
        self.assertEqual(result["status"], "warn")
        self.assertIn("30 days", result["reasons"][0])

    def test_activity_exactly_30_days_is_not_inactive(self):
        result = assess_risk(
            {"last_activity_days": 30, "next_call_booked": True}
        )
        self.assertEqual(result["status"], "good")

    def test_warn_when_stage_stalled(self):
        result = assess_risk(
            {"last_activity_days": 3, "stage_stalled": True,
             "next_call_booked": True}
        )
        self.assertEqual(result["status"], "warn")
        self.assertIn("Stage stalled", " ".join(result["reasons"]))

    def test_warn_when_no_next_call_booked(self):
        result = assess_risk(
            {"last_activity_days": 3, "next_call_booked": False}
        )
        self.assertEqual(result["status"], "warn")
        self.assertIn("No next call booked", " ".join(result["reasons"]))

    def test_good_when_recent_activity_and_no_warnings(self):
        result = assess_risk(
            {
                "last_activity_days": 5,
                "close_date_slipped": False,
                "stage_stalled": False,
                "open_high_priority_cases": 0,
                "next_call_booked": True,
            }
        )
        self.assertEqual(result["status"], "good")
        self.assertIn("5 days ago", result["reasons"][0])

    def test_every_status_carries_a_reason(self):
        cases = [
            {"close_date_slipped": True},
            {"last_activity_days": 60},
            {"last_activity_days": 2, "next_call_booked": True},
            {},
        ]
        for signals in cases:
            result = assess_risk(signals)
            self.assertTrue(result["reasons"], signals)


class TestAssessOpportunityStall(unittest.TestCase):
    def _opp(self, close_date="2027-02-15", stage="Negotiation",
             opp_type="Renewal"):
        return {"close_date": close_date, "stage": stage, "type": opp_type}

    def _recent(self):
        return {"last_activity": _TODAY, "days_in_stage": None}

    def test_past_close_date_is_stalled(self):
        result = assess_opportunity_stall(
            self._opp(close_date="2026-11-15"), _TODAY, **self._recent()
        )
        self.assertTrue(result["stalled"])
        self.assertIn("2026-11-15", result["reasons"][0])
        self.assertIn("past", result["reasons"][0])

    def test_close_in_14_days_early_stage_is_stalled(self):
        close = (_TODAY + timedelta(days=14)).isoformat()
        result = assess_opportunity_stall(
            self._opp(close_date=close, stage="Qualification"),
            _TODAY,
            **self._recent(),
        )
        self.assertTrue(result["stalled"])
        self.assertIn("Qualification", " ".join(result["reasons"]))

    def test_close_in_15_days_early_stage_is_not_stalled(self):
        close = (_TODAY + timedelta(days=15)).isoformat()
        result = assess_opportunity_stall(
            self._opp(close_date=close, stage="Qualification"),
            _TODAY,
            **self._recent(),
        )
        self.assertFalse(result["stalled"])
        self.assertEqual(result["reasons"], [])

    def test_close_today_early_stage_is_stalled(self):
        result = assess_opportunity_stall(
            self._opp(close_date=_TODAY.isoformat(), stage="Educate"),
            _TODAY,
            **self._recent(),
        )
        self.assertTrue(result["stalled"])

    def test_close_soon_late_stage_is_not_stalled(self):
        close = (_TODAY + timedelta(days=10)).isoformat()
        result = assess_opportunity_stall(
            self._opp(close_date=close, stage="Negotiation"),
            _TODAY,
            **self._recent(),
        )
        self.assertFalse(result["stalled"])

    def test_no_activity_on_record_is_stalled(self):
        result = assess_opportunity_stall(
            self._opp(), _TODAY, last_activity=None, days_in_stage=None
        )
        self.assertTrue(result["stalled"])
        self.assertIn("No activity", " ".join(result["reasons"]))

    def test_activity_31_days_ago_is_stalled(self):
        result = assess_opportunity_stall(
            self._opp(),
            _TODAY,
            last_activity=_TODAY - timedelta(days=31),
            days_in_stage=None,
        )
        self.assertTrue(result["stalled"])

    def test_activity_30_days_ago_is_not_stalled(self):
        result = assess_opportunity_stall(
            self._opp(),
            _TODAY,
            last_activity=_TODAY - timedelta(days=30),
            days_in_stage=None,
        )
        self.assertFalse(result["stalled"])

    def test_days_in_stage_over_45_is_stalled(self):
        result = assess_opportunity_stall(
            self._opp(), _TODAY, last_activity=_TODAY, days_in_stage=46
        )
        self.assertTrue(result["stalled"])
        self.assertIn("46 days", " ".join(result["reasons"]))

    def test_days_in_stage_45_is_not_stalled(self):
        result = assess_opportunity_stall(
            self._opp(), _TODAY, last_activity=_TODAY, days_in_stage=45
        )
        self.assertFalse(result["stalled"])

    def test_unparseable_close_date_never_crashes(self):
        result = assess_opportunity_stall(
            self._opp(close_date="not-a-date"),
            _TODAY,
            last_activity=_TODAY,
            days_in_stage=None,
        )
        self.assertFalse(result["stalled"])

    def test_today_accepts_iso_string(self):
        result = assess_opportunity_stall(
            self._opp(close_date="2026-11-15"),
            "2026-12-08",
            last_activity="2026-12-08",
            days_in_stage=None,
        )
        self.assertTrue(result["stalled"])

    def test_early_stages_constant(self):
        self.assertEqual(EARLY_STAGES, {"Qualification", "Educate"})


class TestFilterBookedCalls(unittest.TestCase):
    def _recurring(self, response, summary="Weekly sync"):
        return {
            "id": "evt-1",
            "summary": summary,
            "recurringEventId": "series-1",
            "status": "confirmed",
            "start": "2026-12-25T10:00:00-08:00",
            "attendees": [
                {"email": "me@example.com", "self": True,
                 "responseStatus": response},
                {"email": "customer@example.com",
                 "responseStatus": "accepted"},
            ],
        }

    def test_declined_recurring_instance_dropped(self):
        events = [self._recurring("declined")]
        self.assertEqual(filter_booked_calls(events), [])

    def test_confirmed_recurring_instance_kept(self):
        events = [self._recurring("accepted")]
        self.assertEqual(len(filter_booked_calls(events)), 1)

    def test_declined_single_event_dropped(self):
        events = [{"id": "evt-2", "summary": "Call",
                    "status": "declined"}]
        self.assertEqual(filter_booked_calls(events), [])

    def test_cancelled_event_dropped(self):
        events = [{"id": "evt-3", "summary": "Call",
                    "status": "cancelled",
                    "recurringEventId": "series-9"}]
        self.assertEqual(filter_booked_calls(events), [])

    def test_top_level_response_status_declined_dropped(self):
        events = [{"id": "evt-4", "summary": "Call",
                    "status": "confirmed", "responseStatus": "declined"}]
        self.assertEqual(filter_booked_calls(events), [])

    def test_other_attendee_declined_does_not_drop(self):
        event = self._recurring("accepted")
        event["attendees"][1]["responseStatus"] = "declined"
        self.assertEqual(len(filter_booked_calls([event])), 1)

    def test_recurring_id_alone_does_not_drop(self):
        event = self._recurring("accepted")
        event["attendees"] = []
        self.assertEqual(len(filter_booked_calls([event])), 1)

    def test_gcal_connector_shape_passes_through(self):
        # The gcal connector's reduced shape carries no decline
        # signal (no status, no recurringEventId, attendees as
        # plain strings), so the filter cannot judge it and keeps it.
        events = [{
            "id": "evt-acme-renewal-prep",
            "summary": "Acme Corp renewal prep",
            "start": "2026-11-24T14:00:00-08:00",
            "end": "2026-11-24T14:30:00-08:00",
            "attendees": ["Acme Admin <admin@acme.example>"],
            "description": "",
            "location": "",
            "html_link": "https://calendar.google.invalid/x",
        }]
        self.assertEqual(filter_booked_calls(events), events)

    def _reduced(self, response, summary="Weekly sync"):
        # The gcal connector's reduced shape (v0.20.5): decline
        # signals preserved as status / recurring_event_id /
        # attendee_responses, attendees as plain strings.
        return {
            "id": "evt-1",
            "summary": summary,
            "status": "confirmed",
            "recurring_event_id": "series-1",
            "start": "2026-12-25T10:00:00-08:00",
            "attendees": ["me@example.com", "customer@example.com"],
            "attendee_responses": [
                {"email": "me@example.com", "response_status": response,
                 "self": True},
                {"email": "customer@example.com",
                 "response_status": "accepted", "self": False},
            ],
        }

    def test_reduced_shape_declined_recurring_instance_dropped(self):
        self.assertEqual(
            filter_booked_calls([self._reduced("declined")]), [])

    def test_reduced_shape_confirmed_recurring_instance_kept(self):
        self.assertEqual(
            len(filter_booked_calls([self._reduced("accepted")])), 1)

    def test_reduced_shape_cancelled_dropped(self):
        event = self._reduced("accepted")
        event["status"] = "cancelled"
        self.assertEqual(filter_booked_calls([event]), [])

    def test_reduced_shape_other_attendee_declined_does_not_drop(self):
        event = self._reduced("accepted")
        event["attendee_responses"][1]["response_status"] = "declined"
        self.assertEqual(len(filter_booked_calls([event])), 1)


if __name__ == "__main__":
    unittest.main()
