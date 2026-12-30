"""The churn-save-plan agent."""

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


def _churn_save_plan_block(signals, results=None) -> str:
    if not signals:
        return "Churn save plan (harness-computed): No churn signals found. Overall severity: none. No save plan needed; the account is healthy. Outreach: none required."
    severity_rank = {"high": 0, "medium": 1, "low": 2}
    sorted_signals = sorted(signals, key=lambda s: severity_rank.get(s.get("severity", "low"), 2))
    first_sev = sorted_signals[0].get("severity", "none")
    signal_items = "\n".join(
        [f"- [{s.get('severity', 'low')}] {s.get('text', '')}" for s in sorted_signals]
    )
    results = results or {}
    opps = (results.get("salesforce_list_opportunities") or {}).get(
        "opportunities", []
    ) or []
    cases = (results.get("salesforce_list_cases") or {}).get("cases", []) or []
    tickets = (results.get("zendesk_list_tickets") or {}).get("tickets", []) or []
    stake = "; ".join(
        "%s amount %s close %s"
        % (o.get("name", "unnamed"), o.get("amount", "unknown"), o.get("close_date", "unknown"))
        for o in opps
    ) or "no opportunity on record"
    counts = {}
    for s in sorted_signals:
        counts[s.get("severity", "low")] = counts.get(s.get("severity", "low"), 0) + 1
    return (
        "Churn save plan (harness-computed):\n"
        f"Signal counts by severity: {counts}.\n"
        f"Renewal at stake: {stake}.\n"
        f"Open support records: {len(cases)} case(s), {len(tickets)} ticket(s).\n"
        f"Overall severity: {first_sev}.\n"
        "Outreach sequence:\n"
        "  * Day 1: call the champion, acknowledge the issue, confirm the next step.\n"
        "  * Day 3: email the champion with the fix status and a check-in.\n"
        "  * Day 7: executive outreach if no response.\n"
        "Escalation path: CSM -> manager at day 3 with no response -> executive sponsor at day 7.\n"
        "Win-back offer: confirm the fix, offer the next renewal at current terms, and name the value delivered since the last review.\n"
        "Signals:\n" + signal_items
    )


class ChurnSavePlanAgent(Agent):
    name = "churn-save-plan"
    display_name = "Churn Save Plan"
    description = "Builds the save plan for an account at churn risk: the outreach sequence, the escalation path, and the win-back offer."
    keywords = ["churn save", "churn-save-plan", "churn save plan", "save plan", "save the account", "win-back", "win back", "rescue plan"]
    proof_checklist = [
        ProofItem("Names the account", sources=["salesforce_get_account"]),
        ProofItem("States the overall severity", keywords=["overall severity"]),
        ProofItem("Gives an outreach sequence", keywords=["outreach"]),
        ProofItem("Draft carries source links", requires_links=True),
    ]
    required_sources = [
        RequiredSource('Account record', ('salesforce_get_account', 'hubspot_get_company'), 'Which account record should this be based on?'),
        RequiredSource('Renewal opportunity', ('salesforce_list_opportunities',), 'What renewal is at stake: amount, stage, close date?'),
        RequiredSource('Open support records', ('salesforce_list_cases', 'zendesk_list_tickets'), 'What support records are driving the churn risk?'),
        RequiredSource('Recent customer signals', ('gmail_search_messages', 'gong_search_transcripts', 'slack_search_messages'), 'What has the customer said recently about leaving?'),
    ]
    def run(self, job, registry, llm, budget):
        account = _extract_account(job)
        calls = [
            ("salesforce_get_account", {"account": account}),
            ("salesforce_list_opportunities", {"account": account}),
            ("salesforce_list_cases", {"account": account}),
            ("gmail_search_messages", {"query": account, "limit": 5}),
            ("gong_search_transcripts", {"query": account, "limit": 5}),
            ("zendesk_list_tickets", {"organization": account}),
            ("slack_search_messages", {"query": account, "limit": 5}),
        ]
        context, sources, links, results = _gather_with_results(registry, calls, budget, job=job)
        composed_text, composed_links, composed_agents = _compose_sources(job, account, ("risk-watcher", "at-risk-report"))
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
        prompt = _build_prompt(self.name, context, "Draft a churn save plan for account %r. Cover: the churn risk and its evidence, the outreach sequence (day 1, day 3, day 7 with a draft message for each), the escalation path (who to loop in and when), and the win-back offer. Do not invent a signal that is not in the context." % account)
        system = "You are the churn save plan agent for a customer success team. Build the plan to keep the account: outreach, escalation, and the offer. Do not invent a signal that is not in the context."
        text = llm.complete(prompt, system=system)
        text = text + "\n\n" + _churn_save_plan_block(signals, results)
        if composed:
            text = text + "\n\nComposed from prior drafts: " + ", ".join(composed_agents) + "."
        return self._finish(Draft(text=text, agent=self.name, job=job, sources=sources, links=links, tokens_estimate=estimate_tokens(prompt) + estimate_tokens(text)))
