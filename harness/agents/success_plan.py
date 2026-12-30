"""The success-plan-tracker agent (v0.20.11 Phase C, roster 30).

Tracks the joint success plan: agreed outcomes, milestones, and
drift between what was promised and what the record shows.
Milestones are harness-extracted from gathered records (dated
commitment lines); a milestone with no date or no evidence is
named as a gap, never invented. Approval-first: the tracker
draft queues for review like every agent.
"""

from __future__ import annotations

import re

from ..summarizer import estimate_tokens

from .core import (
    Agent,
    Draft,
    ProofItem,
    RequiredSource,
    _build_prompt,
    _extract_account,
    _gather_with_results,
    _memory_context,
)

_DATE_RE = re.compile(r"\b(20\d{2}-\d{2}-\d{2})\b")
_MILESTONE_WORDS = (
    "milestone", "go-live", "go live", "rollout", "outcome",
    "success plan", "target date", "by q1", "by q2", "by q3", "by q4",
)


def _success_plan_block(results) -> str:
    """Harness-computed plan skeleton: dated milestones found in
    the records, open opportunities, drift signals."""
    account = results.get("salesforce_get_account") or {}
    opps = (results.get("salesforce_list_opportunities") or {}).get(
        "opportunities", []
    ) or []
    cases = (results.get("salesforce_list_cases") or {}).get("cases", []) or []
    text = " ".join(
        str(v) for v in account.values() if isinstance(v, (str, int, float))
    )
    dates = sorted(set(_DATE_RE.findall(text)))
    lines = ["Success plan skeleton (harness-computed):"]
    if dates:
        lines.append(
            "- Dated milestones on record: %s." % ", ".join(dates)
        )
    else:
        lines.append(
            "- Dated milestones on record: none gathered. Agree "
            "dated outcomes with the customer; do not backfill "
            "dates from memory."
        )
    lines.append(
        "- Open opportunities tied to the plan: %d." % len(opps)
    )
    high = [c for c in cases
            if str(c.get("priority", "")).lower() == "high"]
    lines.append(
        "- Drift signals: %d open case(s), %d high priority. "
        "A milestone slipping while cases stack is drift; name "
        "it, do not average it away." % (len(cases), len(high))
    )
    lines.append(
        "- Review cadence: check outcomes against this plan at "
        "every QBR; a milestone met, missed, or moved is "
        "recorded with its evidence."
    )
    return "\n".join(lines)


class SuccessPlanTrackerAgent(Agent):
    """Tracks joint outcomes and milestones for an account."""

    name = "success-plan-tracker"
    display_name = "Success Plan Tracker"
    description = (
        "Tracks the joint success plan: agreed outcomes, dated "
        "milestones, and drift from what was promised."
    )
    keywords = [
        "success plan", "joint success", "milestones",
        "outcome tracking", "success outcomes",
    ]
    proof_checklist = [
        ProofItem("Names the account", sources=["salesforce_get_account"]),
        ProofItem("States milestones", keywords=["milestone"]),
        ProofItem("Names drift or its absence", keywords=["drift"]),
        ProofItem("Draft carries source links", requires_links=True),
    ]
    required_sources = [
        RequiredSource(
            "Account record",
            ("salesforce_get_account", "hubspot_get_company"),
            "Which account record holds the agreed outcomes?",
        ),
        RequiredSource(
            "Opportunities",
            ("salesforce_list_opportunities",),
            "What opportunities does the success plan support?",
        ),
        RequiredSource(
            "Open support cases",
            ("salesforce_list_cases",),
            "What open cases are drifting the plan?",
        ),
        RequiredSource(
            "Customer email",
            ("gmail_search_messages",),
            "Where were the outcomes agreed with the customer?",
        ),
    ]

    def run(self, job, registry, llm, budget):
        account = _extract_account(job)
        calls = [
            ("salesforce_get_account", {"account": account}),
            ("salesforce_list_opportunities", {"account": account}),
            ("salesforce_list_cases", {"account": account}),
            ("gmail_search_messages", {"query": account, "limit": 5}),
        ]
        context, sources, links, results = _gather_with_results(
            registry, calls, budget, job=job
        )
        memory_text = _memory_context(job, account, budget)
        if memory_text:
            context["memory"] = memory_text
        prompt = _build_prompt(
            self.name, context,
            "Draft a success-plan tracker for account %r: agreed "
            "outcomes, dated milestones, progress evidence, and "
            "drift. A milestone or date not in the context is an "
            "unknown to ask about, never a guess." % account,
        )
        system = (
            "You track joint success plans for a customer success "
            "team. Ground every outcome and date in the gathered "
            "record; name drift plainly."
        )
        text = llm.complete(prompt, system=system)
        text = text + "\n\n" + _success_plan_block(results)
        return self._finish(Draft(
            text=text, agent=self.name, job=job, sources=sources,
            links=links,
            tokens_estimate=estimate_tokens(prompt) + estimate_tokens(text),
        ))
