"""The stakeholder-mapper agent."""

from __future__ import annotations

from ..summarizer import TokenBudget, estimate_tokens

from .core import (
    Agent,
    Draft,
    ProofItem,
    RequiredSource,
    _SENIOR_TITLE_WORDS,
    _build_prompt,
    _compose_sources,
    _extract_account,
    _gather_with_results,
    _is_budget_holder,
    _memory_context,
    _person_key,
    _stakeholder_people,
    _stakeholder_relationships,
    _stakeholder_role,
)


# The three agents whose drafts stakeholder-mapper composes from
# (v1.9.0): advocate-finder first (its champions carry roles and
# influence), plus risk-watcher and voice-of-customer.
_STAKEHOLDER_SOURCE_AGENTS = (
    "advocate-finder",
    "risk-watcher",
    "voice-of-customer",
)


# Words in a display name that mark it as a function label, not a
# person's name: "Acme Admin" is a role, not a name.
_GENERIC_NAME_WORDS = ("admin", "support", "team", "ops", "owner", "user", "lead")


def _is_generic_label(name: str) -> bool:
    """True when the display name is a function label, not a person's
    name: any word in it is a generic role word."""
    words = _person_key(name).split()
    return any(word in _GENERIC_NAME_WORDS for word in words)


def _stakeholder_influence(person: dict) -> str:
    """Influence scored on observable signals, never assumed: an
    active champion (+2), a senior title (+1), presence across three
    or more sources (+1). High at 3, medium at 1. A person known only
    by a handle, or who left the account, scores unknown: there is
    nothing to score. Influence is a customer-side measure; our own
    team is listed without one."""
    if person["side"] == "internal":
        return "n/a"
    if person["champion_status"] == "moved":
        return "unknown"
    if person["handle_only"]:
        return "unknown"
    score = 0
    if person["champion_status"] == "active":
        score += 2
    title_words = (person.get("title") or "").lower().split()
    title = " ".join(title_words)
    if any(word in title_words for word in _SENIOR_TITLE_WORDS) or (
        "vice president" in title
    ):
        score += 1
    if len(person["sources"]) >= 3:
        score += 1
    if score >= 3:
        return "high"
    if score >= 1:
        return "medium"
    return "low"


def _stakeholder_gaps(
    people: list[dict], relationships: list[dict]
) -> list[str]:
    """Coverage gaps from the map's own evidence: no economic buyer,
    a departed champion with no successor named, a stakeholder known
    only by a display name or handle, and no visible relationship
    between two customer stakeholders. A gap the evidence does not
    support is not listed."""
    gaps: list[str] = []
    customers = [p for p in people if p["side"] == "customer"]
    if not any(_is_budget_holder(p) for p in customers):
        gaps.append(
            "No economic buyer identified in the gathered records; "
            "nobody in the map controls budget."
        )
    for person in customers:
        if person["champion_status"] != "moved":
            continue
        moved = person.get("moved_to") or {}
        gaps.append(
            "%s (%s, former champion) left the account%s; no successor "
            "is named in any record."
            % (
                person["name"],
                person["title"] or "unknown title",
                " on %s" % moved["changed_at"]
                if moved.get("changed_at")
                else "",
            )
        )
    label_only = [
        p
        for p in customers
        if p["handle_only"] or _is_generic_label(p["name"])
    ]
    if label_only:
        gaps.append(
            "%s known only by a display name or handle; real names and "
            "roles are unknown."
            % (
                " and ".join(sorted(p["name"] for p in label_only))
                if len(label_only) > 1
                else label_only[0]["name"] + " is"
            )
        )
    by_key = {p["key"]: p for p in people}
    customer_pairs = [
        r
        for r in relationships
        if by_key.get(r["a"], {}).get("side") == "customer"
        and by_key.get(r["b"], {}).get("side") == "customer"
    ]
    if customers and not customer_pairs:
        gaps.append(
            "No two customer stakeholders appear together in any call "
            "or thread in the gathered records; how they connect to "
            "each other is unknown."
        )
    if not customers:
        gaps.append(
            "No customer stakeholders found in the gathered records; "
            "the whole map is a gap."
        )
    return gaps


def _stakeholder_map_block(
    people: list[dict], relationships: list[dict], gaps: list[str]
) -> str:
    """The harness-computed stakeholder map appended to the draft:
    each person with role and influence and the evidence behind both,
    the relationships the records show, and the coverage gaps. No
    people means the map is empty and the gaps say so, never an
    invented stakeholder."""
    if not people:
        return (
            "Stakeholder map (harness-computed): No stakeholders found "
            "in the gathered records for this account. No people, no "
            "roles, no influence to score. Coverage gaps: the whole map "
            "is a gap: no champion, no economic buyer, no end user "
            "identified."
        )
    lines = ["Stakeholder map (harness-computed):", ""]
    customers = [p for p in people if p["side"] == "customer"]
    internal = [p for p in people if p["side"] == "internal"]
    by_key = {p["key"]: p for p in people}
    lines.append("Customer stakeholders:")
    for person in customers:
        role = _stakeholder_role(person)
        influence = _stakeholder_influence(person)
        detail = "- %s: %s" % (person["name"], role)
        if person["title"] and role in (
            "champion",
            "former champion",
            "economic buyer",
        ):
            detail += " (%s)" % person["title"]
        detail += ", influence %s." % influence
        moved = person.get("moved_to") or {}
        if moved.get("company"):
            detail += " Left the account %s, now %s at %s." % (
                moved.get("changed_at") or "date unknown",
                moved.get("role") or "unknown role",
                moved["company"],
            )
        promoted = person.get("promoted") or {}
        if promoted.get("to"):
            detail += " Promoted %s -> %s." % (
                promoted.get("from") or "unknown role",
                promoted["to"],
            )
        detail += " Evidence: %s." % "; ".join(person["evidence"])
        lines.append(detail)
    if internal:
        lines.append("")
        lines.append("Our side:")
        for person in internal:
            role = _stakeholder_role(person)
            detail = "- %s: %s (internal)." % (person["name"], role)
            detail += " Evidence: %s." % "; ".join(person["evidence"])
            lines.append(detail)
    lines.append("")
    lines.append("Relationships:")
    shown = [
        r
        for r in relationships
        if not (
            by_key.get(r["a"], {}).get("side") == "internal"
            and by_key.get(r["b"], {}).get("side") == "internal"
        )
    ]
    if not shown:
        lines.append(
            "- No two people appear together in any call or thread in "
            "the gathered records."
        )
    for rel in shown:
        a = by_key.get(rel["a"], {}).get("name", rel["a"])
        b = by_key.get(rel["b"], {}).get("name", rel["b"])
        parts = []
        if rel["calls"]:
            parts.append(
                "%d call%s" % (rel["calls"], "s" if rel["calls"] != 1 else "")
            )
        if rel["threads"]:
            parts.append(
                "%d email thread%s"
                % (rel["threads"], "s" if rel["threads"] != 1 else "")
            )
        lines.append("- %s and %s: together on %s." % (a, b, " and in ".join(parts)))
    lines.append("")
    lines.append("Coverage gaps:")
    for gap in gaps:
        lines.append("- %s" % gap)
    return "\n".join(lines)


class StakeholderMapperAgent(Agent):
    """Builds the relationship map for an account.

    Gathers: account summary, champion list and job changes, recent
    email threads, Gong calls and transcripts, Zoom recordings and
    transcripts, and recent Slack signals. Drafts: a stakeholder map
    with each person, their role and influence, how they connect, and
    the coverage gaps.

    Composition (v1.1.0): when prior drafts from advocate-finder,
    risk-watcher, and voice-of-customer exist for the account, the map
    is built from those drafts instead of re-gathering the same
    context; only the fresh person signals (account record, champion
    list and job changes, Gmail, Gong calls, Zoom recordings, Slack)
    are gathered directly, and the transcripts are left to the source
    drafts. When no prior drafts exist, the agent gathers directly,
    its previous behavior.

    Roles and influence are harness-computed, never model prose: a
    champion record makes a champion, a budget title makes an
    economic buyer, anything else is unknown; influence is scored on
    observable signals (active champion, senior title, presence
    across sources) and unknown where there is nothing to score. A
    person, role, or relationship the records do not support never
    appears. With no people at all the map is empty, stated as such.
    """

    name = "stakeholder-mapper"
    display_name = "Stakeholder Mapper"
    description = (
        "Builds the relationship map: users, champions, economic "
        "buyers, blockers, and how they connect. Records influence, "
        "not just titles."
    )
    keywords = [
        "stakeholder",
        "stakeholders",
        "stakeholder-mapper",
        "stakeholder mapper",
        "relationship map",
        "org chart",
    ]
    proof_checklist = [
        ProofItem(
            "Names the account",
            sources=["salesforce_get_account"],
        ),
        ProofItem(
            "Lists each stakeholder with role and influence",
            keywords=["stakeholder map"],
        ),
        ProofItem(
            "Names the coverage gaps",
            keywords=["coverage gaps"],
        ),
        ProofItem(
            "Draft carries source links",
            requires_links=True,
        ),
    ]
    required_sources = [
        RequiredSource('Account record', ('salesforce_get_account', 'hubspot_get_company'), 'Which account record should this be based on?'),
        RequiredSource('Customer email', ('gmail_search_messages',), 'Who emails, and about what?'),
        RequiredSource('Call records', ('gong_list_calls', 'gong_search_transcripts', 'zoom_list_recordings', 'zoom_search_transcripts'), 'Who shows up on calls, and in what role?'),
        RequiredSource('Customer chat signals', ('slack_search_messages',), 'Who is active in customer chat?'),
    ]

    def run(self, job, registry, llm, budget):
        account = _extract_account(job)
        composed_text, composed_links, composed_agents = _compose_sources(
            job, account, _STAKEHOLDER_SOURCE_AGENTS
        )
        if composed_text:
            # Composed: build from the prior drafts. Only the fresh
            # person signals are gathered directly; the source drafts
            # carry the transcripts and the broader account context,
            # and their deep links carry through to the composed draft.
            # The draft carries a harness-written provenance line
            # naming the agents it was composed from.
            calls = [
                ("salesforce_get_account", {"account": account}),
                ("gmail_search_messages", {"query": account, "limit": 5}),
                ("gong_list_calls", {"account": account, "days": 30}),
                ("zoom_list_recordings", {"account": account, "days": 30}),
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
                ("gmail_search_messages", {"query": account, "limit": 5}),
                ("gong_list_calls", {"account": account, "days": 30}),
                ("gong_search_transcripts", {"query": account, "limit": 5}),
                ("zoom_list_recordings", {"account": account, "days": 30}),
                ("zoom_search_transcripts", {"query": account, "limit": 5}),
                ("slack_search_messages", {"query": account, "limit": 5}),
            ]
            context, sources, links, results = _gather_with_results(
                registry, calls, budget, job=job
            )
            composed = False
        memory_text = _memory_context(job, account, budget)
        if memory_text:
            context["memory"] = memory_text
        people = _stakeholder_people(results)
        relationships = _stakeholder_relationships(results)
        gaps = _stakeholder_gaps(people, relationships)
        prompt = _build_prompt(
            self.name,
            context,
            "Draft a stakeholder map for account %r. Cover: each "
            "person with their role and influence, how they connect to "
            "each other, and the coverage gaps. Use only the context "
            "below. Never invent a person, a role, or a relationship "
            "the context does not support; say unknown where the "
            "records do not say." % account,
        )
        system = (
            "You are the stakeholder-mapper agent for a customer "
            "success team. You map the people on an account before "
            "anyone acts on it: who the champions are, who controls "
            "budget, who is missing. A role the records do not support "
            "is unknown, never guessed; a relationship nobody recorded "
            "does not exist in the map."
        )
        text = llm.complete(prompt, system=system)
        text = text + "\n\n" + _stakeholder_map_block(people, relationships, gaps)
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
