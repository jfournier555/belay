"""Tests for the eval harness lite (v0.20.10, widened v0.20.11).

Golden cases for every agent: three scenarios each for the five
core agents, one missing-input scenario for each of the other
twenty-three, from the demo book, deterministic checks only, no
LLM judge. The
suite pins that the cases pass, that a deliberately wrong case
fails (the checks have teeth), and that `belay eval` exits 0
with a readable report and a JSON form.
"""

import io
import json
import unittest
from contextlib import redirect_stdout
from dataclasses import replace

from harness.evals import (
    CORE_AGENTS,
    GOLDEN_CASES,
    format_eval_report,
    run_case,
    run_evals,
    run_routing_cases,
)
from harness.run import main


class TestGoldenCases(unittest.TestCase):
    def test_three_cases_per_core_agent(self):
        self.assertEqual(len(GOLDEN_CASES), 38)
        for agent in CORE_AGENTS:
            cases = [c for c in GOLDEN_CASES if c.agent == agent]
            self.assertEqual(len(cases), 3, agent)
            # One scenario per agent removes a required input (or
            # the champion identity), so unknowns are exercised.
            self.assertTrue(
                any(c.expected_unknowns for c in cases), agent
            )

    def test_every_agent_has_a_missing_input_case(self):
        from harness.agents import AGENTS

        for agent in AGENTS:
            cases = [c for c in GOLDEN_CASES if c.agent == agent]
            self.assertTrue(cases, agent)
            self.assertTrue(
                any(c.expected_unknowns for c in cases), agent
            )

    def test_all_golden_cases_pass(self):
        report = run_evals()
        failures = [
            (case["id"], check)
            for case in report["cases"]
            for check in case["checks"]
            if not check["passed"]
        ]
        self.assertEqual(failures, [])
        self.assertEqual(report["passed"], report["total"])
        self.assertEqual(report["total"], 43)  # 38 golden + 5 routing

    def test_agent_filter_runs_only_that_agent(self):
        report = run_evals(agent="briefer")
        self.assertEqual(report["total"], 3)
        self.assertTrue(
            all(c["agent"] == "briefer" for c in report["cases"])
        )

    def test_wrong_fact_fails_the_case(self):
        case = replace(
            GOLDEN_CASES[0],
            must_appear=("Ember Financial", "a fact that is not there"),
        )
        result = run_case(case)
        self.assertFalse(result["passed"])
        failed = [c["name"] for c in result["checks"] if not c["passed"]]
        self.assertIn("must-appear facts", failed)

    def test_wrong_unknown_expectation_fails_the_case(self):
        case = next(c for c in GOLDEN_CASES if c.expected_unknowns)
        result = run_case(replace(case, expected_unknowns=()))
        self.assertFalse(result["passed"])

    def test_routing_calibration_cases_pass(self):
        for result in run_routing_cases():
            self.assertTrue(result["passed"], result)


class TestEvalCli(unittest.TestCase):
    def test_eval_command_exits_zero_and_reports(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["eval"])
        self.assertEqual(code, 0)
        text = out.getvalue()
        self.assertIn("43/43 cases passed", text)
        self.assertIn("PASS risk-ember", text)
        self.assertIn("not a grade of real-model prose", text)

    def test_eval_json_and_agent_filter(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["eval", "--agent", "qbr-builder", "--json"])
        self.assertEqual(code, 0)
        report = json.loads(out.getvalue())
        self.assertEqual(report["total"], 3)
        self.assertEqual(report["passed"], 3)

    def test_report_names_failing_checks(self):
        report = {
            "passed": 0,
            "total": 1,
            "cases": [
                {
                    "id": "x",
                    "agent": "briefer",
                    "account": "Acme Corp",
                    "passed": False,
                    "checks": [
                        {
                            "name": "must-appear facts",
                            "passed": False,
                            "detail": "missing: SSO",
                        }
                    ],
                }
            ],
        }
        text = format_eval_report(report)
        self.assertIn("FAIL x", text)
        self.assertIn("missing: SSO", text)


if __name__ == "__main__":
    unittest.main()
