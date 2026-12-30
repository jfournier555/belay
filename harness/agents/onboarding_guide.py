"""The onboarding-guide agent."""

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


def _onboarding_block(results) -> str:
    """Harness-computed onboarding state: what was bought, open-case
    blockers, and the first-value checklist skeleton. Owners and
    dates the records do not name stay unnamed here; the unknowns
    contract asks for missing inputs instead of filling them."""
    account = results.get("salesforce_get_account") or {}
    opps = (results.get("salesforce_list_opportunities") or {}).get(
        "opportunities", []
    ) or []
    cases = (results.get("salesforce_list_cases") or {}).get("cases", []) or []
    lines = ["Onboarding state (harness-computed):"]
    lines.append(
        "- Account health: %s; renewal date: %s."
        % (account.get("health", "unknown"), account.get("renewal_date", "unknown"))
    )
    if opps:
        for opp in opps:
            lines.append(
                "- Bought / in flight: %s, stage %s, type %s."
                % (
                    opp.get("name", "unnamed"),
                    opp.get("stage", "unknown"),
                    opp.get("type", "unknown"),
                )
            )
    else:
        lines.append("- Bought / in flight: no opportunity on record.")
    lines.append("- Open cases blocking go-live: %d." % len(cases))
    for case in cases:
        lines.append(
            "  * %s (priority %s, status %s)"
            % (
                case.get("subject", "untitled"),
                case.get("priority", "unknown"),
                case.get("status", "unknown"),
            )
        )
    lines.append(
        "- First value checklist: (1) name the one first-value "
        "workflow, (2) clear go-live blockers above, (3) confirm "
        "owners and dates with the customer, (4) 30-day milestone "
        "check, (5) 60-day first-value review."
    )
    return "\n".join(lines)


class OnboardingGuideAgent(Agent):
    """Drafts an onboarding plan and a first-value checklist.

    Gathers: account summary, open opportunities, open support cases, and
    recent Slack signals. Drafts: the first value workflow (one workflow
    working in the first 60 days), a first value checklist, open items and
    risk signals, and 30-day and 60-day milestones with owners. The renewal
    gets decided in the first 60 days, so the plan is built around getting
    to first value fast. Ties to the Onboarding Playbook on jfournier.net.
    """

    name = "onboarding-guide"
    display_name = "Onboarding Guide"
    description = (
        "Drafts onboarding plans and first-value checklists."
    )
    keywords = [
        "onboard",
        "onboarding",
        "first value",
        "kickoff",
        "go-live",
        "go live",
    ]
    proof_checklist = [
        ProofItem(
            "Names the account",
            sources=["salesforce_get_account"],
        ),
        ProofItem(
            "Names the first value workflow",
            keywords=["first value"],
        ),
        ProofItem(
            "Includes a first value checklist",
            keywords=["checklist"],
        ),
        ProofItem(
            "Names open support cases",
            sources=["salesforce_list_cases"],
        ),
        ProofItem(
            "Draft carries source links",
            requires_links=True,
        ),
    ]
    required_sources = [
        RequiredSource('Account record', ('salesforce_get_account', 'hubspot_get_company'), 'Which account record should this be based on?'),
        RequiredSource('Opportunities', ('salesforce_list_opportunities',), 'What was bought, and what does first value look like?'),
        RequiredSource('Open support cases', ('salesforce_list_cases',), 'What open cases block go-live?'),
        RequiredSource('Kickoff signals', ('slack_search_messages',), 'What kickoff signals name owners and dates?'),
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
            "Draft an onboarding plan for account %r. Cover: the first "
            "value workflow (one workflow working in the first 60 days), "
            "a first value checklist, open support cases and any risk "
            "signals from Slack, and 30-day and 60-day milestones with "
            "owners." % account,
        )
        system = (
            "You are the onboarding guide for a customer success team. "
            "You draft onboarding plans. Name the first value workflow, "
            "keep it to one workflow working, and do not invent facts "
            "that are not in the context."
        )
        text = llm.complete(prompt, system=system)
        text = text + "\n\n" + _onboarding_block(results)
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
