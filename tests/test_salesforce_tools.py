"""Tests for the Salesforce connector tools (v0.20.5 additions).

Covers the stub shapes for the two new book-wide tools, the
BillingCity/BillingState extension to get_account, the book-schema
config mapping, and the live-path SOQL (mocked _soql_query, no
network, no live org). Stub mode only for the data paths.
"""

import os
import unittest
from datetime import date
from unittest import mock

from harness.config import Config
from connectors.salesforce.tools import (
    get_account,
    list_account_activity,
    list_cases,
    list_my_opportunities,
    list_opportunities,
    salesforce_tools,
)

_STUB_CONFIG = Config(stub_mode=True)


def _live_config(**overrides):
    kwargs = {
        "salesforce_instance_url": "https://stub.salesforce.invalid",
        "salesforce_access_token": "token",
    }
    kwargs.update(overrides)
    return Config(**kwargs)


class TestStubShapes(unittest.TestCase):
    def test_get_account_returns_billing_fields(self):
        result = get_account(_STUB_CONFIG, "Acme Corp")
        self.assertTrue(result["_stub"])
        self.assertEqual(result["billing_city"], "San Francisco")
        self.assertEqual(result["billing_state"], "CA")

    def test_list_opportunities_shape_unchanged(self):
        result = list_opportunities(_STUB_CONFIG, "Acme Corp")
        self.assertTrue(result["_stub"])
        opp = result["opportunities"][0]
        for key in ("name", "id", "stage", "amount", "close_date", "type"):
            self.assertIn(key, opp)

    def test_list_cases_shape_unchanged(self):
        result = list_cases(_STUB_CONFIG, "Acme Corp")
        self.assertTrue(result["_stub"])
        self.assertEqual(len(result["cases"]), 2)

    def test_list_my_opportunities_stub(self):
        result = list_my_opportunities(_STUB_CONFIG)
        self.assertTrue(result["_stub"])
        opps = result["opportunities"]
        self.assertEqual(len(opps), 3)
        for opp in opps:
            for key in ("name", "id", "stage", "amount", "close_date",
                        "type", "account_id", "account_name"):
                self.assertIn(key, opp, opp)
        accounts = {opp["account_name"] for opp in opps}
        self.assertEqual(accounts, {"Acme Corp", "Beta Industries"})
        types = {opp["type"] for opp in opps}
        self.assertIn("Renewal", types)
        self.assertIn("Expansion", types)
        # One at-risk renewal: close date already past.
        at_risk = [o for o in opps
                   if o["type"] == "Renewal"
                   and o["close_date"] < date.today().isoformat()]
        self.assertEqual(len(at_risk), 1)
        self.assertEqual(at_risk[0]["account_name"], "Beta Industries")

    def test_list_account_activity_stub(self):
        result = list_account_activity(_STUB_CONFIG, "Acme Corp")
        self.assertTrue(result["_stub"])
        activities = result["activities"]
        self.assertEqual(len(activities), 3)
        for activity in activities:
            for key in ("id", "subject", "type", "date", "status"):
                self.assertIn(key, activity, activity)
        types = {a["type"] for a in activities}
        self.assertEqual(types, {"Task", "Event"})
        dates = [a["date"] for a in activities]
        self.assertEqual(dates, sorted(dates, reverse=True))


class TestBookConfig(unittest.TestCase):
    def test_defaults(self):
        config = Config()
        self.assertEqual(config.book_owner_field, "Opportunity.OwnerId")
        self.assertIsNone(config.book_owner_id)
        self.assertIsNone(config.health_field)
        self.assertIsNone(config.risk_field)
        self.assertEqual(config.renewal_type_values, ["Renewal"])

    def test_from_env_parses_renewal_types(self):
        env = {
            "HARNESS_BOOK_OWNER_FIELD": "Some_Lookup__c",
            "HARNESS_BOOK_OWNER_ID": "005XXX",
            "HARNESS_BOOK_HEALTH_FIELD": "Health__c",
            "HARNESS_BOOK_RISK_FIELD": "Risk__c",
            "HARNESS_BOOK_RENEWAL_TYPES": "Renewal, Expansion ,",
        }
        with mock.patch.dict(os.environ, env, clear=False):
            config = Config.from_env()
        self.assertEqual(config.book_owner_field, "Some_Lookup__c")
        self.assertEqual(config.book_owner_id, "005XXX")
        self.assertEqual(config.health_field, "Health__c")
        self.assertEqual(config.risk_field, "Risk__c")
        self.assertEqual(config.renewal_type_values,
                         ["Renewal", "Expansion"])

    def test_from_env_empty_renewal_types_means_default(self):
        with mock.patch.dict(
            os.environ, {"HARNESS_BOOK_RENEWAL_TYPES": " , "}, clear=False
        ):
            config = Config.from_env()
        self.assertEqual(config.renewal_type_values, ["Renewal"])


class TestLiveSoql(unittest.TestCase):
    def test_my_opportunities_uses_owner_id(self):
        config = _live_config(book_owner_id="0052K00000B8WrJ")
        records = [{
            "Id": "006LIVE1", "Name": "Live Renewal",
            "StageName": "Negotiation", "Amount": 50000,
            "CloseDate": "2027-03-01", "Type": "Renewal",
            "AccountId": "001LIVE1",
            "Account": {"Name": "Live Corp"},
        }]
        with mock.patch(
            "connectors.salesforce.tools._soql_query",
            return_value={"records": records},
        ) as query:
            result = list_my_opportunities(config)
        soql = query.call_args[0][1]
        self.assertIn("OwnerId = '0052K00000B8WrJ'", soql)
        self.assertIn("IsClosed = false", soql)
        self.assertIn("Account.Name", soql)
        opp = result["opportunities"][0]
        self.assertEqual(opp["account_id"], "001LIVE1")
        self.assertEqual(opp["account_name"], "Live Corp")
        self.assertEqual(opp["close_date"], "2027-03-01")

    def test_my_opportunities_custom_owner_field(self):
        config = _live_config(
            book_owner_id="005YYY",
            book_owner_field="Some_Lookup__c",
        )
        with mock.patch(
            "connectors.salesforce.tools._soql_query",
            return_value={"records": []},
        ) as query:
            list_my_opportunities(config)
        soql = query.call_args[0][1]
        self.assertIn("Some_Lookup__c = '005YYY'", soql)
        self.assertNotIn("OwnerId", soql)

    def test_my_opportunities_prefix_stripped(self):
        config = _live_config(
            book_owner_id="005YYY",
            book_owner_field="Opportunity.Some_Lookup__c",
        )
        with mock.patch(
            "connectors.salesforce.tools._soql_query",
            return_value={"records": []},
        ) as query:
            list_my_opportunities(config)
        self.assertIn("Some_Lookup__c = '005YYY'",
                      query.call_args[0][1])

    def test_my_opportunities_missing_owner_id_is_named_error(self):
        config = _live_config()
        with mock.patch(
            "connectors.salesforce.tools._soql_query"
        ) as query:
            result = list_my_opportunities(config)
        query.assert_not_called()
        self.assertIn("HARNESS_BOOK_OWNER_ID", result["error"])

    def test_account_activity_runs_two_queries_and_merges(self):
        config = _live_config()
        task_records = [
            {"Id": "00T1", "Subject": "Call", "ActivityDate": "2026-11-13",
             "Status": "Completed"},
        ]
        event_records = [
            {"Id": "00U1", "Subject": "QBR", "ActivityDate": None,
             "StartDateTime": "2026-11-26T10:00:00Z"},
            {"Id": "00U2", "Subject": "Kickoff",
             "ActivityDate": "2026-10-05", "StartDateTime": None},
        ]
        with mock.patch(
            "connectors.salesforce.tools._soql_query",
            side_effect=[{"records": task_records},
                         {"records": event_records}],
        ) as query:
            result = list_account_activity(config, "Acme Corp")
        self.assertEqual(query.call_count, 2)
        soqls = [c[0][1] for c in query.call_args_list]
        self.assertTrue(any("FROM Task" in s for s in soqls))
        self.assertTrue(any("FROM Event" in s for s in soqls))
        self.assertTrue(all("Account.Name LIKE '%Acme Corp%'" in s
                            for s in soqls))
        activities = result["activities"]
        self.assertEqual(len(activities), 3)
        # Newest first; the Event with no ActivityDate falls back
        # to the StartDateTime date part.
        self.assertEqual(activities[0]["id"], "00U1")
        self.assertEqual(activities[0]["date"], "2026-11-26")
        self.assertEqual(activities[0]["type"], "Event")
        self.assertIsNone(activities[0]["status"])
        self.assertEqual(activities[1]["id"], "00T1")
        self.assertEqual(activities[1]["type"], "Task")
        self.assertEqual(activities[1]["status"], "Completed")

    def test_account_activity_id_arg_uses_what_id(self):
        config = _live_config()
        with mock.patch(
            "connectors.salesforce.tools._soql_query",
            return_value={"records": []},
        ) as query:
            list_account_activity(config, "001000000000001")
        soqls = [c[0][1] for c in query.call_args_list]
        self.assertTrue(all("WhatId = '001000000000001'" in s
                            for s in soqls))

    def test_get_account_live_returns_billing_fields(self):
        config = _live_config()
        record = {
            "Id": "001LIVE1", "Name": "Live Corp",
            "AnnualRevenue": 90000, "Industry": "Software",
            "NumberOfEmployees": 100,
            "BillingCity": "Austin", "BillingState": "TX",
        }
        with mock.patch(
            "connectors.salesforce.tools._soql_query",
            return_value={"records": [record]},
        ) as query:
            result = get_account(config, "Live Corp")
        self.assertIn("BillingCity", query.call_args[0][1])
        self.assertIn("BillingState", query.call_args[0][1])
        self.assertEqual(result["billing_city"], "Austin")
        self.assertEqual(result["billing_state"], "TX")

    def test_get_account_live_missing_billing_is_none(self):
        config = _live_config()
        record = {"Id": "001LIVE1", "Name": "Live Corp"}
        with mock.patch(
            "connectors.salesforce.tools._soql_query",
            return_value={"records": [record]},
        ):
            result = get_account(config, "Live Corp")
        self.assertIsNone(result["billing_city"])
        self.assertIsNone(result["billing_state"])


class TestRegistry(unittest.TestCase):
    def test_new_tools_registered(self):
        tools = {t.name: t for t in salesforce_tools(_STUB_CONFIG)}
        self.assertIn("salesforce_list_my_opportunities", tools)
        self.assertIn("salesforce_list_account_activity", tools)
        my_opps = tools["salesforce_list_my_opportunities"]
        self.assertEqual(my_opps.parameters.get("properties"), {})
        self.assertFalse(my_opps.write)
        activity = tools["salesforce_list_account_activity"]
        self.assertEqual(
            activity.parameters["required"], ["account"])
        self.assertFalse(activity.write)
        # Handlers run in stub mode with no parameters / one param.
        self.assertEqual(
            len(my_opps.run()["opportunities"]), 3)
        self.assertEqual(
            len(activity.run(account="Acme Corp")["activities"]), 3)


if __name__ == "__main__":
    unittest.main()
