"""The value-finder agent."""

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
    _prior_drafts,
    _value_figures,
)


class ValueFinderAgent(Agent):
    """Finds realized and unrealized outcomes in an account, quantified
    in money or time (=money).

    Gathers: account summary, open opportunities, open support cases,
    and recent Slack signals. Reads prior drafts from renewal-desk,
    expansion-spotter, and onboarding-guide out of the approval queue
    and synthesizes them. Drafts: a report with realized outcomes with
    evidence, unrealized gaps with the fix, and a dollar total,
    structured for an executive business review.

    Quantification is harness-computed, not model prose: closed-won
    opportunity amounts are measured, hours saved x the loaded hourly
    rate is modeled, and every dollar figure is labeled with its basis.
    The loaded hourly rate comes from the job (--hourly-rate) or the
    HARNESS_LOADED_HOURLY_RATE environment variable; it is never
    assumed. A figure with no basis does not appear.
    """

    name = "value-finder"
    display_name = "Value Finder"
    description = (
        "Finds realized and unrealized outcomes in money or time: time "
        "saved, revenue protected, gaps not yet captured."
    )
    keywords = [
        "value",
        "value report",
        "value-finder",
        "value finder",
        "realized value",
        "unrealized value",
        "roi",
        "return on investment",
        "time saved",
        "money saved",
        "cost saved",
        "savings",
    ]
    proof_checklist = [
        ProofItem(
            "Covers realized outcomes",
            keywords=["realized"],
        ),
        ProofItem(
            "Covers unrealized gaps",
            keywords=["unrealized"],
        ),
        ProofItem(
            "Cites the account record",
            sources=["salesforce_get_account"],
        ),
        ProofItem(
            "Cites opportunities",
            sources=["salesforce_list_opportunities"],
        ),
        ProofItem(
            "Cites support cases",
            sources=["salesforce_list_cases"],
        ),
        ProofItem(
            "Cites Slack signals",
            sources=["slack_search_messages"],
        ),
        ProofItem(
            "Dollar figures are labeled measured or modeled",
            any_keywords=["measured", "modeled"],
        ),
        ProofItem(
            "Gives a dollar total",
            keywords=["total"],
        ),
        ProofItem(
            "Draft carries source links",
            requires_links=True,
        ),
    ]
    required_sources = [
        RequiredSource('Account record', ('salesforce_get_account', 'hubspot_get_company'), 'Which account record should this be based on?'),
        RequiredSource('Opportunities', ('salesforce_list_opportunities',), 'What realized and unrealized amounts are on record?'),
        RequiredSource('Open support cases', ('salesforce_list_cases',), 'What open cases offset the value story?'),
        RequiredSource('Value signals', ('slack_search_messages',), 'What signals show time or money saved?'),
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
        context["prior_agent_drafts"] = _prior_drafts(job, account)
        memory_text = _memory_context(job, account, budget)
        if memory_text:
            context["memory"] = memory_text
        hours_saved = job.get("hours_saved")
        if hours_saved is not None:
            try:
                hours_saved = float(hours_saved)
            except (TypeError, ValueError):
                hours_saved = None
        if hours_saved is not None and hours_saved <= 0:
            hours_saved = None
        hourly_rate = job.get("hourly_rate")
        if hourly_rate is not None:
            try:
                hourly_rate = float(hourly_rate)
            except (TypeError, ValueError):
                hourly_rate = None
        if hourly_rate is not None and hourly_rate <= 0:
            hourly_rate = None
        rate_source = job.get("hourly_rate_source") or "the job"
        figures = _value_figures(
            results.get("salesforce_list_opportunities"),
            hours_saved,
            hourly_rate,
            rate_source,
        )
        prompt = _build_prompt(
            self.name,
            context,
            "Draft a value report for account %r, structured for an "
            "executive business review. Cover: realized outcomes with "
            "the evidence for each (time saved, errors caught, revenue "
            "protected or expanded), unrealized gaps with the fix for "
            "each (usage gaps, workflows still manual, expansion not "
            "yet captured, value at risk), and a dollar total. Label "
            "every dollar figure measured or modeled and cite its "
            "basis; a figure with no basis does not appear. Do not "
            "invent numbers that are not in the context." % account,
        )
        system = (
            "You are the value finder for a customer success team. "
            "You measure outcomes, not usage: time saved, revenue "
            "protected, gaps not yet captured. Every dollar figure "
            "must be labeled measured or modeled with its basis, and "
            "a figure with no basis must not appear. Do not invent "
            "numbers that are not in the context."
        )
        text = llm.complete(prompt, system=system)
        text = text + "\n\n" + figures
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
