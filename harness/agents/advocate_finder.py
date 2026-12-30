"""The advocate-finder agent."""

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


def _advocate_block(results) -> str:
    """Harness-computed advocate evidence: contacts on record, who
    actually spoke in gathered signals, and open-case blockers.
    Influence is assessed from this evidence, never assumed; a
    contact with no signal behind them is a name, not a champion."""
    account = results.get("salesforce_get_account") or {}
    contacts = account.get("contacts") or []
    matches = (results.get("slack_search_messages") or {}).get("matches", []) or []
    cases = (results.get("salesforce_list_cases") or {}).get("cases", []) or []
    lines = ["Advocate evidence (harness-computed):"]
    names = [
        str(c.get("name")) for c in contacts if isinstance(c, dict) and c.get("name")
    ]
    lines.append(
        "- Contacts on record: %s." % (", ".join(names) if names else "none")
    )
    authors = sorted({str(m.get("author")) for m in matches if m.get("author")})
    lines.append(
        "- Voices in gathered signals: %s (%d match(es))."
        % (", ".join(authors) if authors else "none", len(matches))
    )
    lines.append(
        "- Open cases that could block a reference ask: %d." % len(cases)
    )
    lines.append(
        "- Champion and reference picks must cite a signal above; "
        "influence with no evidence behind it is unknown, not high."
    )
    return "\n".join(lines)


class AdvocateFinderAgent(Agent):
    """Finds champions and advocates in an account.

    Gathers: account summary, open support cases, and recent Slack
    signals. Drafts: who uses the product most, who praises it in
    Slack, who would make a good reference, and any champion already
    known from the account data. For each champion it assesses
    influence from observable signals (who listens to them, defended
    spend, budget control), never assumed.
    """

    name = "advocate-finder"
    display_name = "Advocate Finder"
    description = (
        "Finds champions and advocates: who uses it most, who praises it, "
        "who would reference, and how much influence each carries."
    )
    keywords = [
        "advocate",
        "reference",
        "testimonial",
        "case study",
        "champion",
    ]
    proof_checklist = [
        ProofItem(
            "Names the account",
            sources=["salesforce_get_account"],
        ),
        ProofItem(
            "Names who praises the product in Slack",
            sources=["slack_search_messages"],
        ),
        ProofItem(
            "Names a potential reference",
            keywords=["reference"],
        ),
        ProofItem(
            "Names a champion",
            keywords=["champion"],
        ),
        ProofItem(
            "Names each champion's influence",
            keywords=["influence"],
        ),
        ProofItem(
            "Draft carries source links",
            requires_links=True,
        ),
    ]
    required_sources = [
        RequiredSource('Account record', ('salesforce_get_account', 'hubspot_get_company'), 'Which account record should this be based on?'),
        RequiredSource('Praise signals', ('slack_search_messages',), 'Who has praised the product, and where?'),
        RequiredSource('Open support cases', ('salesforce_list_cases',), 'What open cases could block a reference ask?'),
    ]

    def run(self, job, registry, llm, budget):
        account = _extract_account(job)
        calls = [
            ("salesforce_get_account", {"account": account}),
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
            "Find advocates in account %r. Cover: who uses the product "
            "most, who praises it in Slack, who would make a good "
            "reference, any champion already known from the account "
            "data, and how much influence each champion carries (who "
            "listens to them, have they defended spend, do they "
            "control budget)."
            % account,
        )
        system = (
            "You are the advocate finder for a customer success team. "
            "You find champions and advocates. Name the people, cite the "
            "evidence, and do not invent facts that are not in the "
            "context. Assess influence from evidence, not assumption: "
            "name what shows each champion can move a decision."
        )
        text = llm.complete(prompt, system=system)
        text = text + "\n\n" + _advocate_block(results)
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
