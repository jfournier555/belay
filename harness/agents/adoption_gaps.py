"""The adoption-gaps agent."""

from __future__ import annotations

from ..summarizer import TokenBudget, estimate_tokens

from .core import (
    Agent,
    Draft,
    ProofItem,
    RequiredSource,
    _adoption_gaps,
    _adoption_usage,
    _build_prompt,
    _compose_sources,
    _extract_account,
    _gather_with_results,
    _memory_context,
    _parse_usage_number,
)


# The two agents whose drafts adoption-gaps composes from:
# expansion-spotter (it already names usage gaps as expansion
# openings) and value-finder (it quantifies unrealized gaps).
_ADOPTION_GAPS_SOURCE_AGENTS = ("expansion-spotter", "value-finder")


_ADOPTION_GAP_KIND_ORDER = {"seats": 0, "features": 1, "teams": 2}


def _rank_adoption_gaps(gaps: list[dict]) -> list[dict]:
    """Rank gaps by value at stake (known dollars first, highest
    first), then kind order (seats, features, teams), then item name.
    Harness-computed, never model prose. Unknown value sorts after
    known value within its kind."""
    return sorted(
        gaps,
        key=lambda gap: (
            0 if gap.get("value_at_stake") is not None else 1,
            -(gap.get("value_at_stake") or 0),
            _ADOPTION_GAP_KIND_ORDER.get(gap.get("kind", ""), 99),
            str(gap.get("item", "")).lower(),
        ),
    )


def _adoption_usage_summary(
    job: dict, usage: dict, account_record: dict
) -> str:
    """One line stating what usage data was available for this run."""
    parts: list[str] = []
    if job.get("usage"):
        bits = []
        if usage.get("seats_purchased") is not None:
            if usage.get("seats_active") is not None:
                bits.append(
                    "%d of %d seats active"
                    % (usage["seats_active"], usage["seats_purchased"])
                )
            else:
                bits.append(
                    "%d seats purchased, active count unknown"
                    % usage["seats_purchased"]
                )
        if usage.get("features"):
            bits.append("%d features" % len(usage["features"]))
        if usage.get("teams"):
            bits.append("%d teams" % len(usage["teams"]))
        parts.append(
            "Job usage: " + ("; ".join(bits) if bits else "supplied but empty")
        )
    else:
        parts.append("No job usage supplied.")
    record_bits = []
    employees = _parse_usage_number(account_record.get("employees"))
    if employees is not None:
        record_bits.append("%d employees" % employees)
    contacts = account_record.get("contacts") or []
    contact_count = len(
        [
            contact
            for contact in contacts
            if isinstance(contact, dict)
            and str(contact.get("name", "") or "").strip()
        ]
    )
    if contact_count:
        record_bits.append("%d named contacts" % contact_count)
    last_touch = str(account_record.get("last_touch", "") or "").strip()
    if last_touch:
        record_bits.append("last touch %s" % last_touch)
    if record_bits:
        parts.append("Account record: " + ", ".join(record_bits) + ".")
    return " ".join(parts)


def _adoption_gaps_block(
    gaps: list[dict], missing: list[str], usage_summary: str
) -> str:
    """The harness-written adoption block appended to the draft: the
    ranked gaps with evidence, value at stake, and next step; what
    usage data was available and what is missing; and the next steps.
    A gap without evidence never appears here."""
    lines = ["adoption gaps (ranked by value at stake):"]
    if gaps:
        for index, gap in enumerate(gaps, 1):
            value = gap.get("value_at_stake")
            if value is not None:
                value_text = "$%s at stake" % format(value, ",")
            else:
                value_text = "value at stake unknown"
            lines.append(
                "%d. [%s] %s — %s. Evidence: %s (source: %s). "
                "Next step: %s"
                % (
                    index,
                    gap["kind"],
                    gap["item"],
                    value_text,
                    gap["evidence"],
                    gap["source"],
                    gap["next_step"],
                )
            )
    else:
        lines.append("No adoption gaps found in the gathered data.")
    lines.append("")
    lines.append("usage data:")
    lines.append(usage_summary)
    if missing:
        lines.append("Missing usage data — collect before the next run:")
        for item in missing:
            lines.append("- " + item)
    lines.append("")
    lines.append("next steps:")
    if gaps:
        for gap in gaps:
            lines.append("- " + gap["next_step"])
    else:
        lines.append(
            "- Collect the missing usage data first: seat counts, "
            "last-login data, feature usage, and the team list."
        )
    return "\n".join(lines)


class AdoptionGapsAgent(Agent):
    """Finds features and teams that were bought but never used.

    Gathers: account record, open opportunities, open cases, recent
    email threads, and recent Slack signals. Reads prior drafts from
    expansion-spotter and value-finder out of the approval queue and
    builds on them. Drafts: the adoption gaps ranked by value at
    stake (unused seats, unused features, unonboarded teams), each
    with its evidence and a suggested next step, plus what usage data
    was available and what is missing.

    Ranking and value at stake are harness-computed, never model
    prose: unused seats x ARR per seat when the inputs support it,
    otherwise unknown and stated as such. A gap without evidence is
    dropped, never drafted. Where usage data is missing entirely the
    draft says so and names what to collect instead of guessing. The
    primary usage source is the job's `usage` block (the CSM pastes
    it from a last-login or usage export); the account record
    supplies the observables (employees, named contacts, last touch).
    """

    name = "adoption-gaps"
    display_name = "Adoption Gaps"
    description = (
        "Finds features and teams bought but never used: unused seats, "
        "unused features, unonboarded teams, ranked by value at stake."
    )
    keywords = [
        "adoption gaps",
        "adoption gap",
        "unused seats",
        "unused features",
        "never used",
        "not using",
        "low adoption",
        "seat usage",
        "feature usage",
        "adoption",
    ]
    proof_checklist = [
        ProofItem(
            "Names the account",
            sources=["salesforce_get_account"],
        ),
        ProofItem(
            "Lists adoption gaps ranked by value at stake",
            keywords=["adoption gaps (ranked by value at stake):"],
        ),
        ProofItem(
            "Names the usage data available and missing",
            keywords=["usage data:"],
        ),
        ProofItem(
            "Lists next steps",
            keywords=["next steps:"],
        ),
        ProofItem(
            "Draft carries source links",
            requires_links=True,
        ),
    ]
    required_sources = [
        RequiredSource('Account record', ('salesforce_get_account', 'hubspot_get_company'), 'Which account record should this be based on?'),
        RequiredSource('Opportunities and seats', ('salesforce_list_opportunities',), 'What was bought: seats, features, and teams?'),
        RequiredSource('Open support cases', ('salesforce_list_cases',), 'What support cases show where adoption is stuck?'),
        RequiredSource('Usage signals', ('slack_search_messages', 'gmail_search_messages'), 'What usage signals show who is and is not using it?'),
    ]

    def run(self, job, registry, llm, budget):
        account = _extract_account(job)
        composed_text, composed_links, composed_agents = _compose_sources(
            job, account, _ADOPTION_GAPS_SOURCE_AGENTS
        )
        if composed_text:
            # Composed: build from the prior drafts. Only the fresh
            # account record, opportunities, cases, and Slack signals
            # are gathered directly; the source drafts carry the usage
            # gaps they already named.
            calls = [
                ("salesforce_get_account", {"account": account}),
                ("salesforce_list_opportunities", {"account": account}),
                ("salesforce_list_cases", {"account": account}),
                ("slack_search_messages", {"query": account, "limit": 5}),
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
                ("slack_search_messages", {"query": account, "limit": 5}),
            ]
            context, sources, links, results = _gather_with_results(
                registry, calls, budget, job=job
            )
            composed = False
        memory_text = _memory_context(job, account, budget)
        if memory_text:
            context["memory"] = memory_text
        account_record = results.get("salesforce_get_account") or {}
        usage, missing = _adoption_usage(job, results)
        gaps = _adoption_gaps(usage, account_record)
        ranked = _rank_adoption_gaps(gaps)
        usage_summary = _adoption_usage_summary(job, usage, account_record)
        # The model is asked to cover what the usage data shows, so the
        # usage data goes in its context, not just in the block appended
        # after the call: the summary plus what is still missing.
        usage_text = usage_summary
        if missing:
            usage_text += " Missing usage data: " + "; ".join(missing) + "."
        context["usage"] = usage_text
        prompt = _build_prompt(
            self.name,
            context,
            "Draft an adoption gaps brief for account %r. Cover: the "
            "features and teams bought but never used, what the usage "
            "data shows, and the next steps to drive adoption before "
            "renewal. Use only the context below. Never invent a seat "
            "count, a feature, a team, or a dollar figure the context "
            "does not support; say unknown where the records do not say."
            % account,
        )
        system = (
            "You are the adoption gaps agent for a customer success "
            "team. You find what was bought but never used and say "
            "what to do about it before renewal. Name the gap, cite "
            "the evidence, and do not invent usage the context does "
            "not show. A gap the records do not fill is a gap, not a "
            "guess."
        )
        text = llm.complete(prompt, system=system)
        text = text + "\n\n" + _adoption_gaps_block(ranked, missing, usage_summary)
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
            ),
            checklist=checklist,
        )
