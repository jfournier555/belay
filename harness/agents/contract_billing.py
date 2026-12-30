"""The contract-billing-checker agent (v0.20.11 Phase C, roster 31).

Checks the money paperwork against the record before renewal:
contracted seats vs active use, true-up exposure, notice
windows, escalators, amendments. Every figure is harness-read
from gathered records; a term the records do not state is an
unknown question, never an invented clause. This agent reads
and drafts; it never bills, credits, or amends anything.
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

_SEATS_RE = re.compile(r"(\d[\d,]*)\s*(?:contracted\s*)?seats?", re.I)
_ACTIVE_RE = re.compile(r"(\d[\d,]*)\s*(?:active|used)\s*(?:seats?|users?)?", re.I)
_NOTICE_RE = re.compile(r"(\d+)[-\s]?day\s*(?:notice|opt[- ]?out)", re.I)
_ESCALATOR_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%\s*(?:escalator|uplift|increase)", re.I)


def _num(match) -> int | None:
    if not match:
        return None
    try:
        return int(match.group(1).replace(",", ""))
    except ValueError:
        return None


def _contract_block(results) -> str:
    """Harness-computed billing check: seats, true-up direction,
    notice window, escalator, each only when the record states it."""
    account = results.get("salesforce_get_account") or {}
    opps = (results.get("salesforce_list_opportunities") or {}).get(
        "opportunities", []
    ) or []
    text = " ".join(
        str(v) for v in account.values() if isinstance(v, (str, int, float))
    )
    seats = _num(_SEATS_RE.search(text))
    active = _num(_ACTIVE_RE.search(text))
    notice = _num(_NOTICE_RE.search(text))
    esc = _ESCALATOR_RE.search(text)
    lines = ["Contract and billing check (harness-computed):"]
    if seats is not None and active is not None:
        delta = active - seats
        if delta > 0:
            lines.append(
                "- Seats: %d contracted, %d active. True-up "
                "exposure: %d seat(s) over contract."
                % (seats, active, delta)
            )
        elif delta < 0:
            lines.append(
                "- Seats: %d contracted, %d active. Shelfware: "
                "%d seat(s) paid and unused; expect a cut ask."
                % (seats, active, -delta)
            )
        else:
            lines.append(
                "- Seats: %d contracted, %d active. Matched."
                % (seats, active)
            )
    else:
        lines.append(
            "- Seats: contracted/active counts not both on "
            "record. Pull the contract before quoting either."
        )
    if notice is not None:
        lines.append(
            "- Notice window on record: %d days. Count the "
            "opt-out deadline from the renewal date by hand and "
            "confirm it against the signed term." % notice
        )
    else:
        lines.append(
            "- Notice window: not on record. Do not assume "
            "auto-renew terms; read the signed contract."
        )
    if esc:
        lines.append(
            "- Escalator on record: %s%%. Check billing applied "
            "the contracted uplift, no more." % esc.group(1)
        )
    else:
        lines.append(
            "- Escalator: not on record. Any uplift in the "
            "renewal quote needs its contract basis named."
        )
    lines.append(
        "- Open opportunities checked against terms: %d. "
        "Amendments change the answer; the latest signed "
        "amendment wins over the original order form." % len(opps)
    )
    return "\n".join(lines)


class ContractBillingCheckerAgent(Agent):
    """Checks contract terms and billing against the record."""

    name = "contract-billing-checker"
    display_name = "Contract & Billing Checker"
    description = (
        "Checks seats vs use, true-up, notice windows, and "
        "escalators against the record before renewal."
    )
    keywords = [
        "contract check", "billing check", "true-up", "true up",
        "notice window", "escalator", "seat count vs contract",
    ]
    proof_checklist = [
        ProofItem("Names the account", sources=["salesforce_get_account"]),
        ProofItem("Checks seats", keywords=["seats"]),
        ProofItem("Checks notice window", keywords=["notice"]),
        ProofItem("Draft carries source links", requires_links=True),
    ]
    required_sources = [
        RequiredSource(
            "Account record",
            ("salesforce_get_account", "hubspot_get_company"),
            "Which account record holds the contract terms?",
        ),
        RequiredSource(
            "Opportunities",
            ("salesforce_list_opportunities",),
            "What renewal or expansion do the terms govern?",
        ),
        RequiredSource(
            "Customer email",
            ("gmail_search_messages",),
            "Where were amendments or billing disputes discussed?",
        ),
    ]

    def run(self, job, registry, llm, budget):
        account = _extract_account(job)
        calls = [
            ("salesforce_get_account", {"account": account}),
            ("salesforce_list_opportunities", {"account": account}),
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
            "Draft a contract and billing check for account %r: "
            "seats contracted vs active, true-up or shelfware, "
            "notice window and opt-out deadline, escalator vs "
            "what billing applied, amendments. A term not in the "
            "context is an unknown; never invent a clause."
            % account,
        )
        system = (
            "You check contract and billing paperwork for a "
            "customer success team. Read-only: you draft the "
            "check, a human acts on it."
        )
        text = llm.complete(prompt, system=system)
        text = text + "\n\n" + _contract_block(results)
        return self._finish(Draft(
            text=text, agent=self.name, job=job, sources=sources,
            links=links,
            tokens_estimate=estimate_tokens(prompt) + estimate_tokens(text),
        ))
