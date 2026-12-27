"""The briefer agent."""

from __future__ import annotations

from ..summarizer import TokenBudget, estimate_tokens

from .core import (
    Agent,
    Draft,
    ProofItem,
    RequiredSource,
    _build_prompt,
    _extract_account,
    _gather,
    _memory_context,
)


class BrieferAgent(Agent):
    """Drafts a pre-meeting brief for an account.

    Gathers: account snapshot and recent Slack activity. Drafts: who the
    account is, what has changed since the last touch, open items, and
    suggested questions to ask in the meeting.
    """

    name = "briefer"
    display_name = "Briefer"
    description = (
        "Drafts a pre-meeting brief: account snapshot, recent activity, "
        "questions to ask."
    )
    keywords = [
        "brief",
        "briefing",
        "meeting",
        "prep",
        "prepare",
        "qbr prep",
        "call prep",
        "who is",
    ]
    proof_checklist = [
        ProofItem(
            "Names the account",
            sources=["salesforce_get_account"],
        ),
        ProofItem("Notes what changed", keywords=["changed"]),
        ProofItem("Suggests questions to ask", keywords=["question"]),
        ProofItem(
            "Draft carries source links",
            requires_links=True,
        ),
    ]
    # Required-inputs contract (v0.20.10): a brief without the
    # account record, recent activity, or the calendar is missing
    # its inputs, and the draft must ask instead of filling.
    required_sources = [
        RequiredSource(
            "Account record",
            ("salesforce_get_account", "hubspot_get_company"),
            "Which account record should this brief be based on?",
        ),
        RequiredSource(
            "Recent activity",
            ("slack_search_messages",),
            "What has changed recently on this account?",
        ),
        RequiredSource(
            "Upcoming meetings",
            ("gcal_list_events",),
            "When is the meeting this brief is for, and who is in it?",
        ),
    ]

    def run(self, job, registry, llm, budget):
        account = _extract_account(job)
        calls = [
            ("salesforce_get_account", {"account": account}),
            ("slack_search_messages", {"query": account, "limit": 5}),
            ("gcal_list_events", {"days": 7, "limit": 5, "account": account}),
        ]
        context, sources, links = _gather(registry, calls, budget, job=job)
        memory_text = _memory_context(job, account, budget)
        if memory_text:
            context["memory"] = memory_text
        prompt = _build_prompt(
            self.name,
            context,
            "Draft a pre-meeting brief for account %r. Cover: who the "
            "account is, what has changed recently, open items, upcoming "
            "meetings from the calendar, and three "
            "sharp questions to ask in the meeting." % account,
        )
        system = (
            "You are a briefing agent for a customer success team. "
            "You prepare pre-meeting briefs. Be concise, lead with what "
            "changed, and do not invent facts that are not in the context."
        )
        text = llm.complete(prompt, system=system)
        return self._finish(
            Draft(
                text=text,
                agent=self.name,
                job=job,
                sources=sources,
                links=links,
                tokens_estimate=estimate_tokens(prompt) + estimate_tokens(text),
                gathered_inputs=[
                    key for key in ("memory",) if key in context
                ],
            )
        )
