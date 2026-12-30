"""The voice-of-customer agent."""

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


class VoiceOfCustomerAgent(Agent):
    """Collects and synthesizes customer feedback for an account.

    Gathers: open support cases, Zendesk tickets, recent Slack signals,
    Gong call transcripts, and Zoom recording transcripts. Drafts:
    feature requests, pain points, sentiment from cases, tickets, Slack,
    and calls, and the top themes to take back to the product team.
    """

    name = "voice-of-customer"
    display_name = "Voice of Customer"
    description = (
        "Summarizes customer feedback: requests, pain points, sentiment, "
        "themes."
    )
    keywords = [
        "voice of customer",
        "voc",
        "feedback",
        "sentiment",
        "complaints",
    ]
    proof_checklist = [
        ProofItem(
            "Names feature requests",
            keywords=["feature"],
        ),
        ProofItem(
            "Names pain points",
            keywords=["pain"],
        ),
        ProofItem(
            "Covers sentiment",
            keywords=["sentiment"],
        ),
        ProofItem(
            "Cites support cases",
            sources=["salesforce_list_cases"],
        ),
        ProofItem(
            "Cites Slack messages",
            sources=["slack_search_messages"],
        ),
        ProofItem(
            "Cites Zendesk tickets",
            sources=["zendesk_list_tickets"],
        ),
        ProofItem(
            "Cites Gong call transcripts",
            sources=["gong_search_transcripts"],
        ),
        ProofItem(
            "Cites Zoom recording transcripts",
            sources=["zoom_search_transcripts"],
        ),
        ProofItem(
            "Draft carries source links",
            requires_links=True,
        ),
    ]
    required_sources = [
        RequiredSource('Support cases', ('salesforce_list_cases',), 'What feature requests and pain points sit in support cases?'),
        RequiredSource('Support tickets', ('zendesk_list_tickets',), 'What feature requests and pain points sit in tickets?'),
        RequiredSource('Customer chat signals', ('slack_search_messages',), 'What feedback has the customer voiced in chat?'),
        RequiredSource('Call records', ('gong_search_transcripts', 'zoom_search_transcripts'), 'What feedback came up on calls?'),
    ]

    def run(self, job, registry, llm, budget):
        account = _extract_account(job)
        calls = [
            ("salesforce_list_cases", {"account": account}),
            ("zendesk_list_tickets", {"organization": account}),
            ("slack_search_messages", {"query": account, "limit": 5}),
            ("gong_search_transcripts", {"query": account, "limit": 5}),
            ("zoom_search_transcripts", {"query": account, "limit": 5}),
        ]
        context, sources, links = _gather(registry, calls, budget, job=job)
        memory_text = _memory_context(job, account, budget)
        if memory_text:
            context["memory"] = memory_text
        prompt = _build_prompt(
            self.name,
            context,
            "Summarize the voice of the customer for account %r. Cover: "
            "feature requests, pain points, sentiment from support cases, "
            "Zendesk tickets, Slack, Gong call transcripts, and Zoom "
            "recording transcripts, and the top themes to take back to "
            "the product team." % account,
        )
        system = (
            "You are the voice of the customer for a customer success "
            "team. You collect and synthesize customer feedback. Name the "
            "themes, cite the evidence, and do not invent facts that are "
            "not in the context."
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
            )
        )
