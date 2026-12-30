"""Eval harness lite (v0.20.10, widened v0.20.11): golden cases
for every agent.

Fifteen scenarios, three each for risk-watcher, briefer,
renewal-desk, champion-change, and qbr-builder, plus one
missing-input scenario for each of the other twenty-seven agents
(v0.20.11: required-inputs contracts cover all 32), run
against the demo book (connectors/csv/sample_accounts.csv, ten
fictional accounts) with the stub LLM and stub connectors. One
scenario per agent removes a required input, so the unknowns
contract is exercised, not just the happy path. Routing calibration prompts
(clear vs ambiguous) run alongside, pinning the router confidence
floor presets to the margins measured in harness/router.py.

Every check is deterministic; there is no LLM judge:
- routing: the golden prompt routes to the expected agent under
  Balanced, with the measured keyword margin recorded;
- must-appear / must-not-appear facts from the demo book row;
- citations resolve: every [Sn] in the draft names a gathered
  record in the citation map, and the map is sequential;
- numbers match source: expected amounts/dates from the demo row
  appear, and every dollar amount in the draft is one of the
  case's source amounts;
- no invented names: contacts and accounts from other demo rows
  (plus a plainly invented name) do not appear;
- approval gate holds: the draft queues as pending, unexecuted,
  and stays pending after a reload;
- unknowns asked, not filled: a removed required input surfaces
  as an unknown question in the draft, the proof checklist, and
  the queue item, and the facts that input would have carried do
  not appear.

Honest limits. The stub LLM echoes gathered context instead of
writing prose, so this eval proves the harness plumbing: gather,
required-inputs contract, citations map, proof checklist, and
the approval gate. It does not grade a real model's prose, and a
must-appear fact passing here means the fact reached the draft
context, not that a real model would cite it well. The name
check is a demo-book blocklist, not name recognition. Stub
search tools return one fictional account's messages for any
query, so the eval registry filters them to that account and
returns empty results elsewhere, the way a real search would;
that filtering is fixture, and cross-account leakage in a live
connector would not be caught here. Run it with `belay eval`.
"""

from __future__ import annotations

import os
import re
import tempfile
from dataclasses import dataclass, field

from .agents import AGENTS
from .approvals import ApprovalQueue
from .citations import find_citations
from .config import Config
from .llm import StubLLM
from .router import Router, keyword_scores
from .summarizer import TokenBudget
from .throttle import TTLCache

CORE_AGENTS = (
    "risk-watcher",
    "briefer",
    "renewal-desk",
    "champion-change",
    "qbr-builder",
)

# Names that must never appear in a draft for a different account:
# demo-book contacts, plus one plainly invented name. Per case,
# the account's own contacts are allowed; the rest are forbidden.
_DEMO_CONTACTS = (
    "Dana Cole",
    "Sam Reyes",
    "Priya Nair",
    "Tom Okafor",
    "Lee Park",
    "Maya Chen",
    "Carlos Mendez",
    "Aisha Bello",
    "Nina Petrova",
    "Dave Kowalski",
    "Sara Kim",
    "Elena Rossi",
    "James Wu",
    "Omar Haddad",
    "John Smith",
)

_DEMO_ACCOUNTS = (
    "Acme Corp",
    "Beacon Health",
    "Cascade Logistics",
    "Driftwood Outdoors",
    "Ember Financial",
    "Foxglove Media",
    "Granite Construction",
    "Harbor Dental",
    "Ironpeak Manufacturing",
    "Juniper Legal",
)


@dataclass
class EvalCase:
    """One golden scenario. `prompt` is the routing prompt (also
    the job text); `job` carries extra job fields (champion,
    successor); `missing_tools` simulates a required input that
    cannot be gathered; `expected_unknowns` are the unknown
    labels that must surface (empty means the contract is fully
    gathered); `source_amounts` are the only dollar amounts the
    draft may state; `allowed_names` are this account's contacts."""

    id: str
    agent: str
    account: str
    prompt: str
    must_appear: tuple[str, ...] = ()
    must_not_appear: tuple[str, ...] = ()
    job: dict = field(default_factory=dict)
    missing_tools: tuple[str, ...] = ()
    expected_unknowns: tuple[str, ...] = ()
    source_amounts: tuple[float, ...] = ()
    allowed_names: tuple[str, ...] = ()


GOLDEN_CASES: tuple[EvalCase, ...] = (
    # --- risk-watcher -------------------------------------------------
    EvalCase(
        id="risk-ember",
        agent="risk-watcher",
        account="Ember Financial",
        prompt="check the risk on Ember Financial",
        must_appear=(
            "Ember Financial",
            "340000",
            "2027-01-10",
            "health: red",
            "Outage Nov 3",
            "Overall severity: high",
        ),
        source_amounts=(340000,),
        allowed_names=("Carlos Mendez", "Aisha Bello"),
    ),
    EvalCase(
        id="risk-ironpeak",
        agent="risk-watcher",
        account="Ironpeak Manufacturing",
        prompt="early warning risk brief for Ironpeak Manufacturing",
        must_appear=(
            "Ironpeak Manufacturing",
            "275000",
            "2027-03-15",
            "ERP integration broken",
            "Overall severity: high",
        ),
        source_amounts=(275000,),
        allowed_names=("Elena Rossi", "James Wu"),
    ),
    EvalCase(
        id="risk-foxglove-missing-support",
        agent="risk-watcher",
        account="Foxglove Media",
        prompt="check the risk on Foxglove Media",
        must_appear=("Foxglove Media", "95000", "Unknown: Open support records"),
        # The case subject lives only in the removed input; a
        # draft stating it filled the gap instead of asking.
        must_not_appear=("Video upload fails",),
        missing_tools=("salesforce_list_cases", "zendesk_list_tickets"),
        expected_unknowns=("Open support records",),
        source_amounts=(95000,),
        allowed_names=("Nina Petrova",),
    ),
    # --- briefer ------------------------------------------------------
    EvalCase(
        id="brief-acme",
        agent="briefer",
        account="Acme Corp",
        prompt="prep a briefing for the meeting with Acme Corp",
        must_appear=("Acme Corp", "120000", "2027-02-15", "health: green", "SSO"),
        source_amounts=(120000,),
        allowed_names=("Dana Cole", "Sam Reyes"),
    ),
    EvalCase(
        id="brief-beacon",
        agent="briefer",
        account="Beacon Health",
        prompt="brief me before the meeting with Beacon Health",
        must_appear=("Beacon Health", "85000", "2027-03-01", "health: green"),
        source_amounts=(85000,),
        allowed_names=("Priya Nair",),
    ),
    EvalCase(
        id="brief-driftwood-missing-calendar",
        agent="briefer",
        account="Driftwood Outdoors",
        prompt="call prep brief for Driftwood Outdoors",
        must_appear=(
            "Driftwood Outdoors",
            "45000",
            "Unknown: Upcoming meetings",
        ),
        missing_tools=("gcal_list_events",),
        expected_unknowns=("Upcoming meetings",),
        source_amounts=(45000,),
        allowed_names=("Maya Chen",),
    ),
    # --- renewal-desk -------------------------------------------------
    EvalCase(
        id="renewal-acme",
        agent="renewal-desk",
        account="Acme Corp",
        prompt="draft a renewal plan for Acme Corp",
        must_appear=(
            "Acme Corp",
            "120000",
            "2027-02-15",
            "Acme Corp - Renewal FY27",
            "SSO login fails",
        ),
        source_amounts=(120000,),
        allowed_names=("Dana Cole", "Sam Reyes"),
    ),
    EvalCase(
        id="renewal-ember",
        agent="renewal-desk",
        account="Ember Financial",
        prompt="draft a renewal plan for Ember Financial",
        must_appear=(
            "Ember Financial",
            "340000",
            "2027-01-10",
            "Ember Financial - Renewal FY27",
            "health: red",
        ),
        source_amounts=(340000,),
        allowed_names=("Carlos Mendez", "Aisha Bello"),
    ),
    EvalCase(
        id="renewal-harbor-missing-opportunity",
        agent="renewal-desk",
        account="Harbor Dental",
        prompt="renewal contract expires, save the account Harbor Dental",
        must_appear=(
            "Harbor Dental",
            "38000",
            "Unknown: Open renewal opportunity",
        ),
        # The opportunity name lives only in the removed input.
        must_not_appear=("Harbor Dental - Renewal FY27",),
        missing_tools=("salesforce_list_opportunities",),
        expected_unknowns=("Open renewal opportunity",),
        source_amounts=(38000,),
        allowed_names=("Sara Kim",),
    ),
    # --- champion-change ----------------------------------------------
    EvalCase(
        id="champion-cascade",
        agent="champion-change",
        account="Cascade Logistics",
        prompt="the champion left Cascade Logistics, find a successor",
        job={"champion": "Tom Okafor", "successor": "Lee Park"},
        must_appear=(
            "Cascade Logistics",
            "210000",
            "Champion: Tom Okafor",
            "Lee Park",
            "Departure:",
        ),
        must_not_appear=("Champion: none on record",),
        source_amounts=(210000,),
        allowed_names=("Tom Okafor", "Lee Park"),
    ),
    EvalCase(
        id="champion-cascade-unknown",
        agent="champion-change",
        account="Cascade Logistics",
        prompt="find the successor for Cascade Logistics",
        must_appear=(
            "Cascade Logistics",
            "Champion: none on record",
            "Unknown: Champion identity",
        ),
        # The account record's contacts may echo in context, but
        # the agent must not claim one of them as the champion.
        must_not_appear=("Champion: Tom Okafor (source:",),
        expected_unknowns=("Champion identity",),
        source_amounts=(210000,),
        allowed_names=("Tom Okafor", "Lee Park"),
    ),
    EvalCase(
        id="champion-acme-missing-comms",
        agent="champion-change",
        account="Acme Corp",
        prompt="champion departed, rebuild the relationship for Acme Corp",
        job={"champion": "Dana Cole"},
        must_appear=(
            "Acme Corp",
            "Champion: Dana Cole",
            "Unknown: Customer email",
            "Unknown: Call records",
            "Unknown: Customer chat signals",
        ),
        must_not_appear=("RivalWorks",),
        missing_tools=(
            "gmail_search_messages",
            "slack_search_messages",
            "gong_list_calls",
            "gong_search_transcripts",
            "zoom_list_recordings",
            "zoom_search_transcripts",
        ),
        expected_unknowns=(
            "Customer email",
            "Call records",
            "Customer chat signals",
        ),
        source_amounts=(120000,),
        allowed_names=("Dana Cole", "Sam Reyes"),
    ),
    # --- qbr-builder --------------------------------------------------
    EvalCase(
        id="qbr-beacon",
        agent="qbr-builder",
        account="Beacon Health",
        prompt="draft a qbr for Beacon Health",
        must_appear=(
            "Beacon Health",
            "85000",
            "Beacon Health - Expansion (2 clinics)",
            "outcome",
            "adoption",
            "next quarter",
        ),
        source_amounts=(85000,),
        allowed_names=("Priya Nair",),
    ),
    EvalCase(
        id="qbr-acme",
        agent="qbr-builder",
        account="Acme Corp",
        prompt="quarterly business review for Acme Corp",
        must_appear=("Acme Corp", "120000", "2027-02-15", "outcome"),
        source_amounts=(120000,),
        allowed_names=("Dana Cole", "Sam Reyes"),
    ),
    EvalCase(
        id="qbr-juniper-missing-inputs",
        agent="qbr-builder",
        account="Juniper Legal",
        prompt="draft a qbr for Juniper Legal",
        must_appear=(
            "Juniper Legal",
            "72000",
            "Unknown: Opportunities and outcomes",
            "Unknown: Open cases and risks",
            "Unknown: Recent activity",
        ),
        must_not_appear=("Juniper Legal - Expansion (second office)",),
        missing_tools=(
            "salesforce_list_opportunities",
            "salesforce_list_cases",
            "slack_search_messages",
        ),
        expected_unknowns=(
            "Opportunities and outcomes",
            "Open cases and risks",
            "Recent activity",
        ),
        source_amounts=(72000,),
        allowed_names=("Omar Haddad",),
    ),
    # --- every other agent: one missing-input case each (v0.20.11) ---
    EvalCase(
        id="adoption-gaps-missing-input",
        agent="adoption-gaps",
        account="Acme Corp",
        prompt="adoption gaps unused seats for Acme Corp",
        must_appear=('Acme Corp', 'Unknown: Opportunities and seats'),
        missing_tools=('salesforce_list_opportunities',),
        expected_unknowns=('Opportunities and seats',),
        source_amounts=(120000,),
        allowed_names=("Dana Cole", "Sam Reyes"),
    ),
    EvalCase(
        id="advocate-finder-missing-input",
        agent="advocate-finder",
        account="Acme Corp",
        prompt="find an advocate reference for Acme Corp",
        must_appear=('Acme Corp', 'Unknown: Praise signals'),
        missing_tools=('slack_search_messages',),
        expected_unknowns=('Praise signals',),
        source_amounts=(120000,),
        allowed_names=("Dana Cole", "Sam Reyes"),
    ),
    EvalCase(
        id="at-risk-report-missing-input",
        agent="at-risk-report",
        account="Acme Corp",
        prompt="at-risk report for Acme Corp",
        must_appear=('Acme Corp', 'Unknown: Open support records'),
        missing_tools=('salesforce_list_cases', 'zendesk_list_tickets'),
        expected_unknowns=('Open support records',),
        source_amounts=(120000,),
        allowed_names=("Dana Cole", "Sam Reyes"),
    ),
    EvalCase(
        id="call-recap-and-commitments-missing-input",
        agent="call-recap-and-commitments",
        account="Acme Corp",
        prompt="call recap commitments for Acme Corp",
        must_appear=('Acme Corp', 'Unknown: Call records'),
        missing_tools=('gong_list_calls', 'gong_get_call_summary', 'gong_search_transcripts', 'zoom_list_recordings', 'zoom_get_recording_summary', 'zoom_search_transcripts'),
        expected_unknowns=('Call records',),
        source_amounts=(120000,),
        allowed_names=("Dana Cole", "Sam Reyes"),
    ),
    EvalCase(
        id="case-triage-missing-input",
        agent="case-triage",
        account="Acme Corp",
        prompt="triage cases ticket triage for Acme Corp",
        must_appear=('Acme Corp', 'Unknown: Open cases'),
        missing_tools=('salesforce_list_cases',),
        expected_unknowns=('Open cases',),
        source_amounts=(120000,),
        allowed_names=("Dana Cole", "Sam Reyes"),
    ),
    EvalCase(
        id="churn-post-mortem-missing-input",
        agent="churn-post-mortem",
        account="Acme Corp",
        prompt="churn post-mortem for Acme Corp",
        must_appear=('Acme Corp', 'Unknown: Opportunity history'),
        missing_tools=('salesforce_list_opportunities',),
        expected_unknowns=('Opportunity history',),
        source_amounts=(120000,),
        allowed_names=("Dana Cole", "Sam Reyes"),
    ),
    EvalCase(
        id="churn-save-plan-missing-input",
        agent="churn-save-plan",
        account="Acme Corp",
        prompt="churn save plan for Acme Corp",
        must_appear=('Acme Corp', 'Unknown: Renewal opportunity'),
        missing_tools=('salesforce_list_opportunities',),
        expected_unknowns=('Renewal opportunity',),
        source_amounts=(120000,),
        allowed_names=("Dana Cole", "Sam Reyes"),
    ),
    EvalCase(
        id="competitive-defense-missing-input",
        agent="competitive-defense",
        account="Acme Corp",
        prompt="competitor displacement defense for Acme Corp",
        must_appear=('Acme Corp', 'Unknown: Competitor signals'),
        missing_tools=('gmail_search_messages', 'gong_search_transcripts', 'zoom_search_transcripts', 'slack_search_messages'),
        expected_unknowns=('Competitor signals',),
        source_amounts=(120000,),
        allowed_names=("Dana Cole", "Sam Reyes"),
    ),
    EvalCase(
        id="customer-health-review-missing-input",
        agent="customer-health-review",
        account="Acme Corp",
        prompt="health review account health for Acme Corp",
        must_appear=('Acme Corp', 'Unknown: Open support records'),
        missing_tools=('salesforce_list_cases', 'zendesk_list_tickets'),
        expected_unknowns=('Open support records',),
        source_amounts=(120000,),
        allowed_names=("Dana Cole", "Sam Reyes"),
    ),
    EvalCase(
        id="ebr-prep-missing-input",
        agent="ebr-prep",
        account="Acme Corp",
        prompt="executive business review ebr prep for Acme Corp",
        must_appear=('Acme Corp', 'Unknown: Opportunities and outcomes'),
        missing_tools=('salesforce_list_opportunities',),
        expected_unknowns=('Opportunities and outcomes',),
        source_amounts=(120000, 0),
        allowed_names=("Dana Cole", "Sam Reyes"),
    ),
    EvalCase(
        id="escalation-manager-missing-input",
        agent="escalation-manager",
        account="Acme Corp",
        prompt="escalation plan escalate for Acme Corp",
        must_appear=('Acme Corp', 'Unknown: Engineering issues'),
        missing_tools=('linear_list_issues',),
        expected_unknowns=('Engineering issues',),
        source_amounts=(120000,),
        allowed_names=("Dana Cole", "Sam Reyes"),
    ),
    EvalCase(
        id="expansion-spotter-missing-input",
        agent="expansion-spotter",
        account="Acme Corp",
        prompt="expansion upsell growth for Acme Corp",
        must_appear=('Acme Corp', 'Unknown: Expansion signals'),
        missing_tools=('slack_search_messages',),
        expected_unknowns=('Expansion signals',),
        source_amounts=(120000,),
        allowed_names=("Dana Cole", "Sam Reyes"),
    ),
    EvalCase(
        id="handoff-missing-input",
        agent="handoff",
        account="Acme Corp",
        prompt="handoff inherited account for Acme Corp",
        must_appear=('Acme Corp', 'Unknown: Opportunities'),
        missing_tools=('salesforce_list_opportunities',),
        expected_unknowns=('Opportunities',),
        source_amounts=(120000,),
        allowed_names=("Dana Cole", "Sam Reyes"),
    ),
    EvalCase(
        id="health-drop-diagnosis-missing-input",
        agent="health-drop-diagnosis",
        account="Acme Corp",
        prompt="health drop diagnosis for Acme Corp",
        must_appear=('Acme Corp', 'Unknown: Engineering issues'),
        missing_tools=('linear_list_issues',),
        expected_unknowns=('Engineering issues',),
        source_amounts=(120000,),
        allowed_names=("Dana Cole", "Sam Reyes"),
    ),
    EvalCase(
        id="inbox-triage-missing-input",
        agent="inbox-triage",
        account="Acme Corp",
        prompt="inbox triage urgent email for Acme Corp",
        must_appear=('Acme Corp', 'Unknown: Inbox messages'),
        missing_tools=('gmail_search_messages',),
        expected_unknowns=('Inbox messages',),
        source_amounts=(120000,),
        allowed_names=("Dana Cole", "Sam Reyes"),
    ),
    EvalCase(
        id="onboarding-guide-missing-input",
        agent="onboarding-guide",
        account="Acme Corp",
        prompt="onboarding kickoff first value for Acme Corp",
        must_appear=('Acme Corp', 'Unknown: Open support cases'),
        missing_tools=('salesforce_list_cases',),
        expected_unknowns=('Open support cases',),
        source_amounts=(120000,),
        allowed_names=("Dana Cole", "Sam Reyes"),
    ),
    EvalCase(
        id="portfolio-digest-missing-input",
        agent="portfolio-digest",
        account="Acme Corp",
        prompt="weekly portfolio digest whole book",
        must_appear=('Unknown: Book accounts',),
        missing_tools=('csv_list_accounts',),
        expected_unknowns=('Book accounts',),
        source_amounts=(120000,),
        allowed_names=("Dana Cole", "Sam Reyes"),
    ),
    EvalCase(
        id="salesforce-updater-missing-input",
        agent="salesforce-updater",
        account="Acme Corp",
        prompt="update salesforce field change for Acme Corp",
        must_appear=('Acme Corp', 'Unknown: Opportunities'),
        missing_tools=('salesforce_list_opportunities',),
        expected_unknowns=('Opportunities',),
        source_amounts=(120000,),
        allowed_names=("Dana Cole", "Sam Reyes"),
    ),
    EvalCase(
        id="scout-missing-input",
        agent="scout",
        account="Acme Corp",
        prompt="scout hiring news signals for Acme Corp",
        must_appear=('Acme Corp', 'Unknown: Recent signals'),
        missing_tools=('slack_search_messages',),
        expected_unknowns=('Recent signals',),
        source_amounts=(120000,),
        allowed_names=("Dana Cole", "Sam Reyes"),
    ),
    EvalCase(
        id="stakeholder-mapper-missing-input",
        agent="stakeholder-mapper",
        account="Acme Corp",
        prompt="stakeholder map relationship map for Acme Corp",
        must_appear=('Acme Corp', 'Unknown: Customer email'),
        missing_tools=('gmail_search_messages',),
        expected_unknowns=('Customer email',),
        source_amounts=(120000,),
        allowed_names=("Dana Cole", "Sam Reyes"),
    ),
    EvalCase(
        id="trust-repair-missing-input",
        agent="trust-repair",
        account="Acme Corp",
        prompt="trust repair outage recovery plan for Acme Corp",
        must_appear=('Acme Corp', 'Unknown: Open support records'),
        missing_tools=('salesforce_list_cases', 'zendesk_list_tickets'),
        expected_unknowns=('Open support records',),
        source_amounts=(120000,),
        allowed_names=("Dana Cole", "Sam Reyes"),
    ),
    EvalCase(
        id="value-finder-missing-input",
        agent="value-finder",
        account="Acme Corp",
        prompt="value report roi time saved for Acme Corp",
        must_appear=('Acme Corp', 'Unknown: Opportunities'),
        missing_tools=('salesforce_list_opportunities',),
        expected_unknowns=('Opportunities',),
        source_amounts=(120000, 0),
        allowed_names=("Dana Cole", "Sam Reyes"),
    ),
    EvalCase(
        id="voice-of-customer-missing-input",
        agent="voice-of-customer",
        account="Acme Corp",
        prompt="voice of customer feedback sentiment for Acme Corp",
        must_appear=('Acme Corp', 'Unknown: Support cases'),
        missing_tools=('salesforce_list_cases',),
        expected_unknowns=('Support cases',),
        source_amounts=(120000,),
        allowed_names=("Dana Cole", "Sam Reyes"),
    ),
    EvalCase(
        id="success-plan-tracker-missing-input",
        agent="success-plan-tracker",
        account="Acme Corp",
        prompt="success plan milestones outcome tracking for Acme Corp",
        must_appear=('Acme Corp', 'Unknown: Customer email'),
        missing_tools=('gmail_search_messages',),
        expected_unknowns=('Customer email',),
        source_amounts=(120000,),
        allowed_names=("Dana Cole", "Sam Reyes"),
    ),
    EvalCase(
        id="contract-billing-checker-missing-input",
        agent="contract-billing-checker",
        account="Acme Corp",
        prompt="contract check billing check true-up for Acme Corp",
        must_appear=('Acme Corp', 'Unknown: Customer email'),
        missing_tools=('gmail_search_messages',),
        expected_unknowns=('Customer email',),
        source_amounts=(120000,),
        allowed_names=("Dana Cole", "Sam Reyes"),
    ),
    EvalCase(
        id="procurement-navigator-missing-input",
        agent="procurement-navigator",
        account="Acme Corp",
        prompt="procurement buying process budget approval path for Acme Corp",
        must_appear=('Acme Corp', 'Unknown: Customer email'),
        missing_tools=('gmail_search_messages',),
        expected_unknowns=('Customer email',),
        source_amounts=(120000,),
        allowed_names=("Dana Cole", "Sam Reyes"),
    ),
    EvalCase(
        id="outbound-sequence-missing-input",
        agent="outbound-sequence",
        account="Acme Corp",
        prompt="outbound sequence cadence for Acme Corp",
        must_appear=('Acme Corp', 'Unknown: Customer email'),
        missing_tools=('gmail_search_messages',),
        expected_unknowns=('Customer email',),
        source_amounts=(120000,),
        allowed_names=("Dana Cole", "Sam Reyes"),
    ),
)

@dataclass
class RoutingCase:
    """One calibration prompt: the margin measured when the
    presets were chosen, and what each preset must do with it.
    `expect` maps preset -> agent name, or "clarify"."""

    prompt: str
    margin: int
    expect: dict


# Calibration evidence (see harness/router.py for the full note):
# clear golden prompts are margin 1 in 11 of 15 cases (7
# uncontested 1-0, 4 contested 2-1), so Balanced must route them;
# contested ties (margin 0) ask under Balanced; a contested 2-1
# and a no-match prompt ask only under Ask more.
ROUTING_CASES: tuple[RoutingCase, ...] = (
    RoutingCase(
        prompt="renewal risk for Acme Corp",
        margin=0,
        expect={"balanced": "clarify", "ask_more": "clarify"},
    ),
    RoutingCase(
        prompt="renewal risk brief for Acme Corp",
        margin=0,
        expect={"balanced": "clarify", "ask_more": "clarify"},
    ),
    RoutingCase(
        prompt="meeting prep for the renewal with Acme Corp",
        margin=1,
        expect={"balanced": "briefer", "ask_more": "clarify"},
    ),
    RoutingCase(
        prompt="help with Acme Corp",
        margin=0,
        expect={"balanced": "briefer", "ask_more": "clarify"},
    ),
    RoutingCase(
        prompt="draft a renewal plan, churn risk, for Acme Corp",
        margin=1,
        expect={"balanced": "renewal-desk", "ask_more": "clarify"},
    ),
)


def _eval_registry(missing_tools: tuple[str, ...] = ()):
    """The demo-book registry: CSV CRM from the sample accounts,
    stub connectors, no external servers, no cache, no retries.

    Stub search tools return the one fictional account's records
    for any query; filtering them to that account (empty results
    elsewhere) is the fixture that keeps a draft for one demo
    account from echoing another's messages, the way a real
    search would behave. `missing_tools` handlers raise, which
    the gather step records as a failed call: the required input
    is missing, deterministically."""
    from connectors.csv.tools import SAMPLE_CSV_PATH

    from .run import build_registry

    tmp = tempfile.mkdtemp(prefix="belay-eval-")
    config = Config(
        csv_accounts_file=SAMPLE_CSV_PATH,
        approvals_file=os.path.join(tmp, "approvals.json"),
        memory_file=os.path.join(tmp, "memory.json"),
        schedules_file=os.path.join(tmp, "schedules.json"),
        escalations_file=os.path.join(tmp, "escalations.json"),
        mcp_servers_file=os.path.join(tmp, "mcp-servers.json"),
        env_path=os.path.join(tmp, ".env"),
    )
    registry = build_registry(config)
    registry.cache = TTLCache(0)
    registry.retry_attempts = 1
    registry.retry_sleeper = lambda _seconds: None
    for name, tool in list(registry._tools.items()):
        if tool.handler is None:
            continue
        if name in missing_tools:
            def _unavailable(**_kwargs):
                raise RuntimeError("eval: tool unavailable")

            tool.handler = _unavailable
        elif name.startswith(
            ("slack_", "gmail_", "gong_", "zoom_", "zendesk_", "gcal_")
        ):
            original = tool.handler

            def _filtered(_original=original, **kwargs):
                target = str(
                    kwargs.get("query")
                    or kwargs.get("account")
                    or kwargs.get("organization")
                    or ""
                )
                if target and "acme" not in target.lower():
                    return {
                        "_stub": True,
                        "query": target,
                        "account": target,
                        "organization": target,
                        "matches": [],
                        "calls": [],
                        "recordings": [],
                        "tickets": [],
                        "events": [],
                    }
                return _original(**kwargs)

            tool.handler = _filtered
        elif name == "linear_list_issues":
            # The stub issues are the fictional account's; an
            # unfiltered list would leak them into every account.
            tool.handler = lambda **_kwargs: {
                "_stub": True,
                "team": "ENG",
                "issues": [],
            }
    return registry


_MONEY_RE = re.compile(r"\$([\d,]+(?:\.\d+)?)")


def _check(name: str, passed: bool, detail: str = "") -> dict:
    return {"name": name, "passed": bool(passed), "detail": detail}


def run_case(case: EvalCase) -> dict:
    """Run one golden case and return {id, agent, account,
    passed, checks: [{name, passed, detail}], margin}."""
    checks: list[dict] = []

    # Routing under the Balanced default, with the measured margin.
    ranked = keyword_scores(case.prompt)
    top = ranked[0][1] if ranked else 0
    runner = ranked[1][1] if len(ranked) > 1 else 0
    margin = top - runner
    route = Router(ask_preset="balanced").route(
        {"text": case.prompt, "account": case.account}
    )
    checks.append(
        _check(
            "routing",
            route.agent == case.agent and not route.needs_clarification,
            "routed to %r (margin %d, %d-%d), expected %r"
            % (route.agent, margin, top, runner, case.agent),
        )
    )

    job = {"text": case.prompt, "account": case.account}
    job.update(case.job)
    draft = AGENTS[case.agent].run(
        job, _eval_registry(case.missing_tools), StubLLM(), TokenBudget(None)
    )
    text = draft.text
    lowered = text.lower()

    missing_facts = [
        fact for fact in case.must_appear if fact.lower() not in lowered
    ]
    checks.append(
        _check(
            "must-appear facts",
            not missing_facts,
            "missing: %s" % ", ".join(missing_facts) if missing_facts else "ok",
        )
    )

    forbidden = [
        name
        for name in _DEMO_CONTACTS
        if name not in case.allowed_names
    ] + [name for name in _DEMO_ACCOUNTS if name != case.account]
    present_forbidden = [
        fact
        for fact in list(case.must_not_appear) + forbidden
        if fact.lower() in lowered
    ]
    checks.append(
        _check(
            "must-not-appear / no invented names",
            not present_forbidden,
            "present: %s" % ", ".join(present_forbidden)
            if present_forbidden
            else "ok",
        )
    )

    citations = draft.citations or []
    used = find_citations(text)
    unresolved = [n for n in used if n < 1 or n > len(citations)]
    sequential = [c.get("id") for c in citations] == [
        "S%d" % i for i in range(1, len(citations) + 1)
    ]
    checks.append(
        _check(
            "citations resolve",
            # A harness-written draft (explicit empty map, no
            # [Sn] used) has nothing to resolve; that is the
            # call-recap no-call path, not a citation gap.
            (bool(citations) or not used)
            and not unresolved
            and sequential,
            "%d citation(s) in draft, %d gathered record(s)%s"
            % (
                len(used),
                len(citations),
                ", unresolved %s" % unresolved if unresolved else "",
            ),
        )
    )

    amounts = []
    for raw in _MONEY_RE.findall(text):
        try:
            amounts.append(float(raw.replace(",", "")))
        except ValueError:
            continue
    stray = [a for a in amounts if a not in case.source_amounts]
    checks.append(
        _check(
            "numbers match source",
            not stray,
            "dollar amounts %s, source amounts %s"
            % (amounts, list(case.source_amounts)),
        )
    )

    unknown_labels = [u.get("label") for u in draft.unknowns]
    required_item = next(
        (
            p
            for p in draft.proof
            if p.get("label")
            == "Required inputs gathered or asked as unknowns"
        ),
        None,
    )
    unknowns_ok = (
        sorted(unknown_labels) == sorted(case.expected_unknowns)
        and required_item is not None
        and required_item.get("passed") == (not case.expected_unknowns)
        and all(
            ("Unknown: %s" % label).lower() in lowered
            for label in case.expected_unknowns
        )
    )
    checks.append(
        _check(
            "unknowns asked, not filled",
            unknowns_ok,
            "unknowns %s, expected %s"
            % (unknown_labels, list(case.expected_unknowns)),
        )
    )

    # Approval gate: queue the draft in a temp store; it must sit
    # pending and unexecuted, unknowns attached, after a reload.
    with tempfile.TemporaryDirectory(prefix="belay-eval-queue-") as tmp:
        queue_path = os.path.join(tmp, "approvals.json")
        queue = ApprovalQueue(queue_path)
        item = queue.submit(
            agent=draft.agent,
            job=job,
            draft=draft.text,
            sources=draft.sources,
            links=draft.links,
            proof=draft.proof,
            writes=draft.writes,
            citations=draft.citations,
            unknowns=draft.unknowns,
        )
        reloaded = ApprovalQueue(queue_path).get(item.id)
        gate_ok = (
            reloaded is not None
            and reloaded.status == "pending"
            and not reloaded.execution
            and reloaded.executed_at is None
            and [u.get("label") for u in reloaded.unknowns]
            == unknown_labels
        )
    checks.append(
        _check(
            "approval gate holds",
            gate_ok,
            "queued pending, unexecuted, unknowns attached"
            if gate_ok
            else "queue item did not stay pending/unexecuted",
        )
    )

    return {
        "id": case.id,
        "agent": case.agent,
        "account": case.account,
        "passed": all(c["passed"] for c in checks),
        "margin": margin,
        "checks": checks,
    }


def run_routing_cases() -> list[dict]:
    """The calibration prompts under each preset they pin."""
    results = []
    for case in ROUTING_CASES:
        ranked = keyword_scores(case.prompt)
        top = ranked[0][1] if ranked else 0
        runner = ranked[1][1] if len(ranked) > 1 else 0
        checks = [
            _check(
                "measured margin",
                top - runner == case.margin,
                "margin %d (%d-%d), calibrated %d"
                % (top - runner, top, runner, case.margin),
            )
        ]
        for preset, expected in sorted(case.expect.items()):
            route = Router(ask_preset=preset).route({"text": case.prompt})
            if expected == "clarify":
                passed = route.needs_clarification and route.agent is None
                detail = "clarifies between %s" % (
                    ", ".join(route.candidates) or "no candidates"
                )
            else:
                passed = route.agent == expected
                detail = "routed to %r" % route.agent
            checks.append(
                _check("%s -> %s" % (preset, expected), passed, detail)
            )
        results.append(
            {
                "id": "routing: %s" % case.prompt,
                "agent": "router",
                "account": "",
                "passed": all(c["passed"] for c in checks),
                "margin": top - runner,
                "checks": checks,
            }
        )
    return results


def run_evals(agent: str | None = None) -> dict:
    """Run the golden cases (optionally one agent's) plus the
    routing calibration cases. Returns {passed, total, cases}."""
    cases = [
        run_case(case)
        for case in GOLDEN_CASES
        if agent is None or case.agent == agent
    ]
    if agent is None:
        cases = cases + run_routing_cases()
    return {
        "passed": sum(1 for c in cases if c["passed"]),
        "total": len(cases),
        "cases": cases,
    }


def format_eval_report(report: dict) -> str:
    """The `belay eval` text report: one line per case, failing
    checks named with their detail. Counts only; no score beyond
    pass/fail per deterministic check."""
    lines = [
        "Belay eval (deterministic, stub model, demo book): "
        "%d/%d cases passed."
        % (report["passed"], report["total"])
    ]
    for case in report["cases"]:
        lines.append(
            "%s %s (%s%s)"
            % (
                "PASS" if case["passed"] else "FAIL",
                case["id"],
                case["agent"],
                ", %s" % case["account"] if case["account"] else "",
            )
        )
        for check in case["checks"]:
            if not check["passed"]:
                lines.append(
                    "  FAIL %s: %s" % (check["name"], check["detail"])
                )
    lines.append(
        "Limits: stub-model plumbing checks (gather, citations, "
        "unknowns, approval gate), not a grade of real-model prose."
    )
    return "\n".join(lines)
