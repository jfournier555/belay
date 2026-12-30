"""The scout agent."""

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


def _scout_block(results) -> str:
    """Harness-computed scout tally: signals, meetings, opportunities,
    and open cases counted from the records, so the draft's ranking
    rests on counted evidence, not model impression."""
    matches = (results.get("slack_search_messages") or {}).get("matches", []) or []
    events = (results.get("gcal_list_events") or {}).get("events", []) or []
    opps = (results.get("salesforce_list_opportunities") or {}).get(
        "opportunities", []
    ) or []
    cases = (results.get("salesforce_list_cases") or {}).get("cases", []) or []
    lines = ["Scout tally (harness-computed):"]
    lines.append("- Recent signals gathered: %d Slack match(es)." % len(matches))
    authors = sorted({str(m.get("author")) for m in matches if m.get("author")})
    lines.append(
        "- Signal authors: %s." % (", ".join(authors) if authors else "none")
    )
    lines.append("- Upcoming meetings gathered: %d." % len(events))
    for event in events:
        lines.append(
            "  * %s at %s"
            % (event.get("summary", "untitled"), event.get("start", "unknown"))
        )
    lines.append("- Opportunities on record: %d." % len(opps))
    lines.append("- Open cases: %d." % len(cases))
    lines.append(
        "- Stakeholder and hiring findings above must name their "
        "signal; a tally with no named signal is not a finding."
    )
    return "\n".join(lines)


class ScoutAgent(Agent):
    """Finds new information about an account.

    Gathers: account summary, open opportunities, open support cases, and
    recent Slack signals. Drafts: new stakeholders and org changes, hiring
    signals, news, and any new opportunities or risks in the account data
    and Slack signals.
    """

    name = "scout"
    display_name = "Scout"
    description = (
        "Finds new information: stakeholders, org changes, hiring signals."
    )
    keywords = [
        "scout",
        "signal",
        "signals",
        "watch",
        "monitor",
        "flag",
        "hiring",
        "news",
    ]
    proof_checklist = [
        ProofItem(
            "Names the account",
            sources=["salesforce_get_account"],
        ),
        ProofItem(
            "Covers new stakeholders",
            keywords=["stakeholder"],
        ),
        ProofItem(
            "Covers hiring signals",
            keywords=["hiring"],
        ),
        ProofItem(
            "Names new opportunities",
            sources=["salesforce_list_opportunities"],
        ),
        ProofItem(
            "Draft carries source links",
            requires_links=True,
        ),
    ]
    required_sources = [
        RequiredSource('Account record', ('salesforce_get_account', 'hubspot_get_company'), 'Which account record should this be based on?'),
        RequiredSource('Opportunities', ('salesforce_list_opportunities',), 'What opportunities frame the signals worth flagging?'),
        RequiredSource('Recent signals', ('slack_search_messages',), 'What new signals have surfaced recently?'),
    ]

    def run(self, job, registry, llm, budget):
        account = _extract_account(job)
        calls = [
            ("salesforce_get_account", {"account": account}),
            ("salesforce_list_opportunities", {"account": account}),
            ("salesforce_list_cases", {"account": account}),
            ("slack_search_messages", {"query": account, "limit": 5}),
            ("gcal_list_events", {"days": 7, "limit": 5, "account": account}),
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
            "Scout account %r for new information. Cover: new "
            "stakeholders and org changes, hiring signals, news, upcoming "
            "meetings from the calendar, and any "
            "new opportunities or risks in the account data and Slack "
            "signals." % account,
        )
        system = (
            "You are the scout for a customer success team. "
            "You find new information about accounts. Name what changed, "
            "cite the signal, and do not invent facts that are not in "
            "the context."
        )
        text = llm.complete(prompt, system=system)
        text = text + "\n\n" + _scout_block(results)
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
