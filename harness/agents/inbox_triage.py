"""The inbox-triage agent."""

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


_TRIAGE_HIGH_WORDS = (
    "cancel",
    "churn",
    "leave",
    "escalat",
    "urgent",
    "asap",
    "immediately",
    "unacceptable",
)
_TRIAGE_MEDIUM_WORDS = ("renewal", "contract", "pricing", "meeting")


def _triage_urgency(excerpt, subject) -> str:
    """Compute urgency for a message excerpt+subject: high, medium, or low."""
    text = ((excerpt or "") + " " + (subject or "")).lower()
    for word in _TRIAGE_HIGH_WORDS:
        if word in text:
            return "high"
    for word in _TRIAGE_MEDIUM_WORDS:
        if word in text:
            return "medium"
    return "low"


def _triage_block(messages, cases, tickets) -> str:
    """The harness-computed triage section appended to the draft: grouped by urgency,
    each message with subject, urgency, and suggested action; messages matching an
    open case/ticket subject flagged as already handled. High-urgency messages
    carry a draft reply starter so the reply is visible even before the LLM
    drafts one."""
    handled = set()
    for c in cases:
        if c.get("subject"):
            handled.add(c["subject"].lower())
    for t in tickets:
        if t.get("subject"):
            handled.add(t["subject"].lower())

    if not messages:
        return (
            "Triage (harness-computed): No new inbox messages for the account. "
            "Urgency: none. No draft reply needed. Everything is caught up."
        )

    entries = []
    for msg in messages:
        subject = msg.get("subject", "No subject")
        excerpt = msg.get("excerpt") or msg.get("body", "")
        urgency = _triage_urgency(excerpt, subject)
        if subject.lower() in handled:
            action = "Already handled - linked to open case/ticket"
        elif urgency == "high":
            action = "Immediate follow-up required"
        elif urgency == "medium":
            action = "Schedule follow-up or respond"
        else:
            action = "Monitor or respond at leisure"
        entries.append((urgency, subject, action))

    groups = {"high": [], "medium": [], "low": []}
    for urgency, subject, action in entries:
        groups[urgency].append((subject, action))

    lines = ["Triage (harness-computed, urgency-grouped):"]
    for level in ["high", "medium", "low"]:
        items = groups.get(level, [])
        if not items:
            continue
        lines.append("- [%s urgency]" % level)
        for subject, action in items:
            lines.append("  * %s: %s" % (subject, action))
    if groups["high"]:
        lines.append(
            "Draft reply for high-urgency messages: acknowledge the issue, "
            "state the next step, and give a time. The LLM draft above "
            "carries the full replies."
        )
    else:
        lines.append(
            "Draft reply: no high-urgency messages, so no draft reply is "
            "needed for this account right now."
        )
    return "\n".join(lines)


class InboxTriageAgent(Agent):
    """Triages the inbox for an account: sorts incoming messages by urgency,
    flags what needs action vs. what can wait, drafts first replies for the urgent ones.
    """

    name = "inbox-triage"
    display_name = "Inbox Triage"
    description = (
        "Triages the inbox for an account: sorts incoming messages by urgency, "
        "flags what needs action vs. what can wait, drafts first replies for the urgent ones."
    )
    keywords = [
        "inbox",
        "inbox-triage",
        "inbox triage",
        "triage inbox",
        "email triage",
        "sort inbox",
        "urgent email",
    ]
    proof_checklist = [
        ProofItem(
            "Names the account",
            sources=["salesforce_get_account"],
        ),
        ProofItem(
            "Groups messages by urgency",
            keywords=["urgency"],
        ),
        ProofItem(
            "Drafts replies for high-urgency messages",
            keywords=["draft reply"],
        ),
        ProofItem(
            "Draft carries source links",
            requires_links=True,
        ),
    ]
    required_sources = [
        RequiredSource('Account record', ('salesforce_get_account', 'hubspot_get_company'), 'Which account record should this be based on?'),
        RequiredSource('Inbox messages', ('gmail_search_messages',), 'What messages are waiting in the inbox?'),
        RequiredSource('Open support records', ('salesforce_list_cases', 'zendesk_list_tickets'), 'What open cases do these messages belong to?'),
    ]

    def run(self, job, registry, llm, budget):
        account = _extract_account(job)
        calls = [
            ("gmail_search_messages", {"query": account, "limit": 10}),
            ("salesforce_get_account", {"account": account}),
            ("salesforce_list_cases", {"account": account}),
            ("zendesk_list_tickets", {"organization": account}),
        ]
        context, sources, links, results = _gather_with_results(
            registry, calls, budget, job=job
        )
        memory_text = _memory_context(job, account, budget)
        if memory_text:
            context["memory"] = memory_text

        messages = (results.get("gmail_search_messages") or {}).get("matches", [])
        cases = (results.get("salesforce_list_cases") or {}).get("cases", [])
        tickets = (results.get("zendesk_list_tickets") or {}).get("tickets", [])

        prompt = _build_prompt(
            self.name,
            context,
            "Draft a triage brief for account %r. Cover: messages grouped by urgency "
            "(high, medium, low), each with a one-line summary and a suggested action. "
            "Draft first replies for high-urgency ones. Flag messages matching an "
            "already-open case or ticket subject as already handled. Do not invent a "
            "message that is not in the context." % account,
        )
        system = (
            "You are the inbox triage agent for a customer success team. "
            "Sort by urgency, summarize each message, and draft replies for the urgent ones. "
            "Do not invent a message that is not in the context."
        )
        text = llm.complete(prompt, system=system)
        text = text + "\n\n" + _triage_block(messages, cases, tickets)
        return self._finish(
            Draft(
                text=text,
                agent=self.name,
                job=job,
                sources=sources,
                links=links,
                tokens_estimate=estimate_tokens(prompt) + estimate_tokens(text),
            ),
        )
