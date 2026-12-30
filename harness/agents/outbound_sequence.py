"""The outbound-sequence agent (v0.20.11 Phase B, roster 29).

Drafts a short outbound sequence for an existing account: a
re-engagement, expansion, or renewal nudge series the seller sends
by hand. Approval-first like every agent: the sequence is a draft
in the queue, nothing is sent, scheduled, or enrolled anywhere.
The harness-computed block carries the cadence table (touch,
channel, day offset, purpose) and the stop conditions, so the
structure is not model prose. Contacts are named only when the
gathered records name them; with no contact on record the draft
asks who the sequence is for instead of inventing a recipient.
"""

from __future__ import annotations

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

# The default cadence: four touches over two weeks, stop on reply.
# Harness-fixed so every sequence draft carries the same skeleton
# the seller can edit, instead of a model-invented cadence.
_CADENCE = (
    (1, "email", 0, "Reason for reaching out, one specific observation"),
    (2, "email", 3, "Short bump with one useful asset or fact"),
    (3, "call or LinkedIn", 7, "Different channel, same thread"),
    (4, "email", 12, "Breakup note: close the loop, leave the door open"),
)


def _outbound_block(results) -> str:
    """Harness-computed sequence skeleton: cadence, contacts on
    record, blockers, stop conditions."""
    account = results.get("salesforce_get_account") or {}
    contacts = account.get("contacts") or []
    cases = (results.get("salesforce_list_cases") or {}).get("cases", []) or []
    high = [c for c in cases if str(c.get("priority", "")).lower() == "high"]
    lines = ["Sequence skeleton (harness-computed):"]
    for touch, channel, offset, purpose in _CADENCE:
        lines.append(
            "- Touch %d: %s, day +%d. %s." % (touch, channel, offset, purpose)
        )
    if contacts:
        names = []
        for contact in contacts:
            if isinstance(contact, dict):
                names.append(str(contact.get("name") or "unnamed"))
            else:
                names.append(str(contact))
        lines.append("- Contacts on record: %s." % ", ".join(names))
    else:
        lines.append(
            "- Contacts on record: none gathered. Name the recipient "
            "before sending; do not address the sequence to a guess."
        )
    lines.append(
        "- Open cases that could poison outreach: %d (%d high priority)."
        % (len(cases), len(high))
    )
    lines.append(
        "- Stop conditions: stop on any reply, on an opt-out, or if "
        "a high-priority case opens. Nothing sends without approval; "
        "each touch is sent by hand."
    )
    return "\n".join(lines)


class OutboundSequenceAgent(Agent):
    """Drafts an outbound sequence for an existing account.

    Gathers: account record, open opportunities, open cases, recent
    customer email. Drafts: a four-touch sequence (reason, bump,
    channel switch, breakup) grounded in the account record, with
    the harness cadence table and stop conditions attached.
    """

    name = "outbound-sequence"
    display_name = "Outbound Sequence"
    description = (
        "Drafts a four-touch outbound sequence for an account: "
        "reason, bump, channel switch, breakup. Nothing sends "
        "without approval."
    )
    keywords = [
        "outbound sequence",
        "sequence",
        "cadence",
        "re-engage",
        "reengage",
        "follow-up sequence",
        "outreach sequence",
    ]
    proof_checklist = [
        ProofItem("Names the account", sources=["salesforce_get_account"]),
        ProofItem("Drafts the touches", keywords=["touch"]),
        ProofItem("States stop conditions", keywords=["stop"]),
        ProofItem("Draft carries source links", requires_links=True),
    ]
    required_sources = [
        RequiredSource(
            "Account record",
            ("salesforce_get_account", "hubspot_get_company"),
            "Which account record should this sequence be based on?",
        ),
        RequiredSource(
            "Opportunities",
            ("salesforce_list_opportunities",),
            "What opportunity or renewal is this sequence working toward?",
        ),
        RequiredSource(
            "Open support cases",
            ("salesforce_list_cases",),
            "What open cases could poison outreach right now?",
        ),
        RequiredSource(
            "Customer email",
            ("gmail_search_messages",),
            "What was the last exchange with this account?",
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
            self.name,
            context,
            "Draft an outbound sequence for account %r. Four touches: "
            "(1) reason for reaching out with one specific observation "
            "from the record, (2) short bump with one useful fact, "
            "(3) channel-switch note, (4) breakup note that closes "
            "the loop. Name a recipient only if the records name one. "
            "State the stop conditions. Do not invent numbers, "
            "contacts, or commitments that are not in the context."
            % account,
        )
        system = (
            "You are the outbound sequence drafter for a customer "
            "success team. You draft sequences a human reviews and "
            "sends by hand. Ground every touch in the gathered "
            "record; never invent a recipient or a fact."
        )
        text = llm.complete(prompt, system=system)
        text = text + "\n\n" + _outbound_block(results)
        return self._finish(
            Draft(
                text=text,
                agent=self.name,
                job=job,
                sources=sources,
                links=links,
                tokens_estimate=estimate_tokens(prompt) + estimate_tokens(text),
            )
        )
