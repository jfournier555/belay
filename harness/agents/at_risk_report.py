"""The at-risk-report agent."""

from __future__ import annotations

from ..summarizer import estimate_tokens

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


_SEVERITY_RANK = {"high": 3, "medium": 2, "low": 1}


def _at_risk_report_block(signals) -> str:
    """The harness-computed at-risk report section appended to the draft: the
    overall severity, every churn signal ranked by severity with its evidence,
    the save plan (immediate, this week, this month), and the escalation trigger.
    With no signals the draft is a clean bill of health."""
    if not signals:
        return (
            "At-risk report (harness-computed): No churn signals found. "
            "Overall severity: none. No save plan needed; the account is healthy."
        )

    ranked = sorted(
        signals,
        key=lambda s: _SEVERITY_RANK.get((s.get("severity") or "low").lower(), 1),
        reverse=True,
    )
    overall = (ranked[0].get("severity") or "low").lower() if ranked else "low"

    lines = ["At-risk report (harness-computed):"]
    lines.append("Overall severity: %s." % overall)
    lines.append("Signals (ranked by severity):")
    for sig in ranked:
        severity = (sig.get("severity") or "low").lower()
        lines.append("- [%s severity] %s" % (severity, sig.get("text", "")))
    lines.append("Save plan:")
    lines.append("  * Immediate: contact the champion today.")
    lines.append("  * This week: executive outreach.")
    lines.append("  * This month: renewal rescue plan.")
    lines.append(
        "Escalate if: a second high-severity signal appears, or the champion "
        "goes silent for 14 days, or the renewal slips past its close date."
    )
    return "\n".join(lines)


class AtRiskReportAgent(Agent):
    """Drafts a deep-dive report on one at-risk account: the signals, the
    evidence, the severity, and the save plan.
    """

    name = "at-risk-report"
    display_name = "At-Risk Report"
    description = (
        "Drafts a deep-dive report on one at-risk account: the signals, the evidence, "
        "the severity, and the save plan."
    )
    keywords = [
        "at-risk",
        "at-risk-report",
        "at risk report",
        "at risk",
        "risk report",
        "churn report",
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
            "Gives a save plan",
            keywords=["save plan"],
        ),
        ProofItem(
            "Draft carries source links",
            requires_links=True,
        ),
    ]
    required_sources = [
        RequiredSource('Account record', ('salesforce_get_account', 'hubspot_get_company'), 'Which account record should this be based on?'),
        RequiredSource('Open support records', ('salesforce_list_cases', 'zendesk_list_tickets'), 'What support records are open on this account?'),
        RequiredSource('Renewal opportunity', ('salesforce_list_opportunities',), 'What renewal is at stake: amount, stage, close date?'),
        RequiredSource('Recent customer signals', ('gmail_search_messages', 'gong_search_transcripts', 'zoom_search_transcripts', 'slack_search_messages'), 'What has the customer said recently that signals risk?'),
    ]

    def run(self, job, registry, llm, budget):
        account = _extract_account(job)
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

        composed_text, composed_links, composed_agents = _compose_sources(
            job, account, ("risk-watcher",)
        )
        if composed_text:
            context["prior_agent_drafts"] = composed_text
            seen_urls = {link.get("url") for link in links}
            for link in composed_links:
                if link.get("url") not in seen_urls:
                    seen_urls.add(link.get("url"))
                    links.append(link)
            composed = True
        else:
            composed = False

        memory_text = _memory_context(job, account, budget)
        if memory_text:
            context["memory"] = memory_text

        signals = _risk_signals(results, account)

        prompt = _build_prompt(
            self.name,
            context,
            "Draft the full at-risk report for account %r. Cover: an executive "
            "summary; every churn signal with its evidence and deep links; a "
            "severity timeline (when each signal first appeared, using record "
            "dates where available); the save plan (immediate, this week, this "
            "month); and the escalation trigger. Do not invent a signal that is "
            "not in the context." % account,
        )
        system = (
            "You are the at-risk report agent for a customer success team. "
            "Write the full report: executive summary, every signal with evidence, "
            "the save plan, and the escalation trigger. Do not invent a signal that "
            "is not in the context."
        )
        text = llm.complete(prompt, system=system)
        text = text + "\n\n" + _at_risk_report_block(signals)
        if composed:
            text = text + "\n\n" + "Composed from prior drafts: risk-watcher."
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
