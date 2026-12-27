"""The risk-watcher agent."""

from __future__ import annotations

from ..summarizer import TokenBudget, estimate_tokens

from .core import (
    Agent,
    Draft,
    ProofItem,
    RequiredSource,
    _build_prompt,
    _compose_sources,
    _extract_account,
    _gather_with_results,
    _memory_context,
    _risk_signals,
)


# The three agents whose drafts risk-watcher composes (v1.6.0):
# renewal-desk health and risks, advocate-finder champions,
# voice-of-customer themes. Same store, same rule: the
# queue is the only channel between agents.
_RISK_SOURCE_AGENTS = ("renewal-desk", "advocate-finder", "voice-of-customer")


def _risk_signals_block(signals: list[dict]) -> str:
    """The harness-computed risk block appended to the draft: overall
    severity and the severity-ranked signals. No signals means a clean
    bill, stated as such, never an invented risk."""
    if not signals:
        return (
            "Risk signals (harness-computed): No churn signals found "
            "in the gathered records. Overall severity: none. No churn "
            "signal in the account record, opportunities, cases, "
            "tickets, issues, messages, or transcripts."
        )
    lines = [
        "Risk signals (harness-computed, severity-ranked):",
        "Overall severity: %s." % signals[0]["severity"],
    ]
    for signal in signals:
        lines.append("- [%s] %s" % (signal["severity"], signal["text"]))
    return "\n".join(lines)


class RiskWatcherAgent(Agent):
    """Watches for churn signals on an account and drafts a risk brief.

    Gathers: account summary, open opportunities, open support cases,
    recent email threads,
    Gong and Zoom transcripts, Zendesk tickets, Linear issues, and
    recent Slack signals. Drafts: a risk brief with the signals ranked
    by severity, the evidence for each with deep links, an overall
    severity, and a recommended next step.

    Composition (v1.1.0): when prior drafts from renewal-desk,
    advocate-finder, and voice-of-customer exist for the account, the
    brief is built from those drafts instead of re-gathering the same
    context; only the fresh risk signals (account record, Zendesk
    tickets, Salesforce cases) are gathered directly. When no prior
    drafts exist, the agent gathers
    directly, its previous behavior.

    Severity is harness-computed, never model prose: an open
    high-priority record is high, a renewal past its close date is
    high. With no signals at all the draft is a clean bill, stated
    as such.
    """

    name = "risk-watcher"
    display_name = "Risk Watcher"
    description = (
        "Watches for churn signals: champion departure, ticket spikes, "
        "stalled renewals, sponsor disengagement. Drafts a risk brief."
    )
    keywords = [
        "risk",
        "risk-watcher",
        "early warning",
        "departure",
        "champion departure",
    ]
    proof_checklist = [
        ProofItem(
            "Names the account",
            sources=["salesforce_get_account"],
        ),
        ProofItem(
            "States the overall severity",
            keywords=["overall severity"],
        ),
        ProofItem(
            "Gives a recommended next step",
            keywords=["next step"],
        ),
        ProofItem(
            "Draft carries source links",
            requires_links=True,
        ),
    ]
    # Required-inputs contract (v0.20.10). Composition carries
    # the opportunity picture and customer signals in the prior
    # drafts, so "prior_agent_drafts" satisfies those two inputs
    # on the composed path; the account record and fresh support
    # records are always gathered directly.
    required_sources = [
        RequiredSource(
            "Account record",
            ("salesforce_get_account", "hubspot_get_company"),
            "Which account record should this risk brief be based on?",
        ),
        RequiredSource(
            "Open support records",
            ("salesforce_list_cases", "zendesk_list_tickets"),
            "What support records are open on this account?",
        ),
        RequiredSource(
            "Renewal opportunity picture",
            ("salesforce_list_opportunities", "prior_agent_drafts"),
            "What is the renewal opportunity: amount, stage, and "
            "close date?",
        ),
        RequiredSource(
            "Recent customer signals",
            (
                "gmail_search_messages",
                "gong_search_transcripts",
                "zoom_search_transcripts",
                "slack_search_messages",
                "prior_agent_drafts",
            ),
            "What have the customer said recently that signals risk?",
        ),
    ]

    def run(self, job, registry, llm, budget):
        account = _extract_account(job)
        composed_text, composed_links, composed_agents = _compose_sources(
            job, account, _RISK_SOURCE_AGENTS
        )
        if composed_text:
            # Composed: build from the prior drafts. Only the fresh risk
            # signals are gathered directly; the source drafts carry the
            # opportunities, Slack, transcripts, Gmail, and Linear
            # context, and their deep links carry through to the
            # composed draft. The draft carries a harness-written
            # provenance line naming the agents it was composed from.
            calls = [
                ("salesforce_get_account", {"account": account}),
                ("zendesk_list_tickets", {"organization": account}),
                ("salesforce_list_cases", {"account": account}),
            ]
            context, sources, links, results = _gather_with_results(
                registry, calls, budget, job=job
            )
            context["prior_agent_drafts"] = composed_text
            seen_urls = {link.get("url") for link in links}
            for link in composed_links:
                if link.get("url") not in seen_urls:
                    seen_urls.add(link.get("url"))
                    links.append(link)
            composed = True
        else:
            # Fallback: no prior drafts for this account, gather directly.
            calls = [
                ("salesforce_get_account", {"account": account}),
                ("salesforce_list_opportunities", {"account": account}),
                ("salesforce_list_cases", {"account": account}),
                ("gmail_search_messages", {"query": account, "limit": 5}),
                ("gong_search_transcripts", {"query": account, "limit": 5}),
                ("zoom_search_transcripts", {"query": account, "limit": 5}),
                ("zendesk_list_tickets", {"organization": account}),
                ("linear_list_issues", {}),
                ("slack_search_messages", {"query": account, "limit": 5}),
            ]
            context, sources, links, results = _gather_with_results(
                registry, calls, budget, job=job
            )
            composed = False
        memory_text = _memory_context(job, account, budget)
        if memory_text:
            context["memory"] = memory_text
        signals = _risk_signals(results, account)
        prompt = _build_prompt(
            self.name,
            context,
            "Draft a risk brief for account %r. Cover: the churn "
            "signals in the context ranked by severity (open support "
            "and delivery records, stalled or closing renewals, "
            "escalation language in messages or transcripts), the "
            "evidence for each signal, the overall severity, and a "
            "recommended next step. Do not invent a signal that is "
            "not in the context." % account,
        )
        system = (
            "You are the risk watcher for a customer success team. "
            "You watch for churn before it becomes a renewal problem. "
            "Rank signals by severity, cite the evidence, and do not "
            "invent facts that are not in the context."
        )
        text = llm.complete(prompt, system=system)
        text = text + "\n\n" + _risk_signals_block(signals)
        checklist = list(self.proof_checklist)
        if composed:
            text += (
                "\n\nComposed from prior drafts: %s."
                % ", ".join(composed_agents)
            )
            checklist += [
                ProofItem(
                    "Composed from prior agent drafts",
                    keywords=["composed from prior"],
                )
            ]
        return self._finish(
            Draft(
                text=text,
                agent=self.name,
                job=job,
                sources=sources,
                links=links,
                tokens_estimate=estimate_tokens(prompt) + estimate_tokens(text),
                gathered_inputs=[
                    key
                    for key in ("prior_agent_drafts", "memory")
                    if key in context
                ],
            ),
            checklist=checklist,
        )
