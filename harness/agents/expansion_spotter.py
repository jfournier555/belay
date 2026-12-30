"""The expansion-spotter agent."""

from __future__ import annotations

from ..summarizer import TokenBudget, estimate_tokens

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


def _expansion_block(results) -> str:
    """Harness-computed expansion evidence: opportunities in flight,
    open-case blockers, and signal count, counted from the records.
    The model names the opening; these counts are not model prose."""
    opps = (results.get("salesforce_list_opportunities") or {}).get(
        "opportunities", []
    ) or []
    cases = (results.get("salesforce_list_cases") or {}).get("cases", []) or []
    matches = (results.get("slack_search_messages") or {}).get("matches", []) or []
    lines = ["Expansion evidence (harness-computed):"]
    if opps:
        for opp in opps:
            lines.append(
                "- Opportunity in flight: %s, stage %s, amount %s, "
                "close %s, type %s."
                % (
                    opp.get("name", "unnamed"),
                    opp.get("stage", "unknown"),
                    opp.get("amount", "unknown"),
                    opp.get("close_date", "unknown"),
                    opp.get("type", "unknown"),
                )
            )
    else:
        lines.append("- Opportunity in flight: none on record.")
    high = [c for c in cases if str(c.get("priority", "")).lower() == "high"]
    lines.append(
        "- Open cases: %d (%d high priority) that could block an "
        "expansion ask." % (len(cases), len(high))
    )
    lines.append("- Expansion signals gathered: %d Slack match(es)." % len(matches))
    lines.append(
        "- Next steps: (1) clear high-priority blockers, (2) confirm "
        "the opening with the champion, (3) draft the expansion ask "
        "for approval."
    )
    return "\n".join(lines)


class ExpansionSpotterAgent(Agent):
    """Drafts an expansion plan for an account.

    Gathers: account summary, open opportunities (including any
    expansion opportunity already in flight), open support cases, and
    recent Slack signals. Drafts: where the expansion opening is (usage
    gaps, new teams, new use cases), the evidence for it, and the next
    three steps with owners.
    """

    name = "expansion-spotter"
    display_name = "Expansion Spotter"
    description = (
        "Drafts an expansion plan: openings, evidence, next steps."
    )
    keywords = [
        "expansion",
        "expand",
        "upsell",
        "growth",
        "land and expand",
    ]
    proof_checklist = [
        ProofItem(
            "Names the expansion opening",
            keywords=["expansion"],
        ),
        ProofItem(
            "Cites evidence from account data",
            sources=[
                "salesforce_get_account",
                "salesforce_list_opportunities",
            ],
        ),
        ProofItem("Lists next steps", keywords=["step"]),
        ProofItem(
            "Draft carries source links",
            requires_links=True,
        ),
    ]
    required_sources = [
        RequiredSource('Account record', ('salesforce_get_account', 'hubspot_get_company'), 'Which account record should this be based on?'),
        RequiredSource('Opportunities', ('salesforce_list_opportunities',), 'What expansion is already in flight?'),
        RequiredSource('Open support cases', ('salesforce_list_cases',), 'What open cases could block an expansion ask?'),
        RequiredSource('Expansion signals', ('slack_search_messages',), 'What signals show new teams or use cases?'),
    ]

    def run(self, job, registry, llm, budget):
        account = _extract_account(job)
        calls = [
            ("salesforce_get_account", {"account": account}),
            ("salesforce_list_opportunities", {"account": account}),
            ("salesforce_list_cases", {"account": account}),
            ("slack_search_messages", {"query": account, "limit": 5}),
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
            "Draft an expansion plan for account %r. Cover: where the "
            "expansion opening is (usage gaps, new teams, new use cases), "
            "the evidence for it from the account data and Slack signals, "
            "any open expansion opportunity already in flight, and the "
            "next three steps with owners." % account,
        )
        system = (
            "You are the expansion spotter for a customer success team. "
            "You draft expansion plans. Name the opening, cite the "
            "evidence, and do not invent numbers that are not in the "
            "context."
        )
        text = llm.complete(prompt, system=system)
        text = text + "\n\n" + _expansion_block(results)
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
