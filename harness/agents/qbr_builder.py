"""The qbr-builder agent."""

from __future__ import annotations

from ..summarizer import TokenBudget, estimate_tokens

from .core import (
    Agent,
    Draft,
    ProofItem,
    _build_prompt,
    _compose_sources,
    _extract_account,
    _gather,
    _memory_context,
)


class QBRBuilderAgent(Agent):
    """Drafts a quarterly business review for an account.

    Composition (v1.1.0): when prior drafts from renewal-desk,
    expansion-spotter, and voice-of-customer exist for the account in
    the approval queue, the QBR is built from those drafts instead of
    re-gathering the same context. Only the account record is gathered
    directly; the source drafts carry the opportunities, cases, and
    Slack signals, and their deep links carry through to the composed
    draft. When no prior drafts exist, the agent gathers directly, its
    previous behavior. Composition is an optimization, never a hard
    dependency. Drafts: outcomes delivered this quarter, adoption and
    value realized, open risks and support cases, and the plan for next
    quarter. This is the agent that turns the account picture into the
    QBR deck narrative: what was delivered, what it is worth, what is
    at risk, and what happens next.
    """

    name = "qbr-builder"
    display_name = "QBR Builder"
    description = (
        "Drafts a quarterly business review: outcomes, adoption, risks, "
        "next quarter plan."
    )
    keywords = [
        "qbr",
        "business review",
        "quarterly",
    ]
    proof_checklist = [
        ProofItem(
            "Names the account",
            sources=["salesforce_get_account"],
        ),
        ProofItem(
            "Covers outcomes delivered",
            keywords=["outcome"],
        ),
        ProofItem(
            "Covers adoption and value realized",
            keywords=["adoption"],
        ),
        ProofItem(
            "Covers the plan for next quarter",
            keywords=["next quarter"],
        ),
        ProofItem(
            "Draft carries source links",
            requires_links=True,
        ),
    ]

    def run(self, job, registry, llm, budget):
        account = _extract_account(job)
        composed_text, composed_links, composed_agents = _compose_sources(
            job, account, _QBR_SOURCE_AGENTS
        )
        if composed_text:
            # Composed: build from the prior drafts. Only the account
            # record is gathered directly; the source drafts carry the
            # rest. The draft carries a harness-written provenance
            # line naming the agents it was composed from, so the
            # composition proof item checks a fact, not model prose.
            context, sources, links = _gather(
                registry,
                [("salesforce_get_account", {"account": account})],
                budget,
                job=job,
            )
            context["prior_agent_drafts"] = composed_text
            seen_urls = {link.get("url") for link in links}
            for link in composed_links:
                if link.get("url") not in seen_urls:
                    seen_urls.add(link.get("url"))
                    links.append(link)
            memory_text = _memory_context(job, account, budget)
            if memory_text:
                context["memory"] = memory_text
            prompt = _build_prompt(
                self.name,
                context,
                "Draft a quarterly business review for account %r. "
                "Build it from the prior agent drafts in the context: "
                "renewal-desk health and risks, expansion-spotter "
                "gaps, voice-of-customer themes. Cover: outcomes "
                "delivered this quarter, adoption and value realized, "
                "open risks and support cases, and the plan for next "
                "quarter." % account,
            )
            system = (
                "You are the QBR builder for a customer success team. "
                "You draft quarterly business reviews. Lead with outcomes, "
                "name the risks, and do not invent numbers that are not in "
                "the context."
            )
            text = llm.complete(prompt, system=system)
            text += (
                "\n\nComposed from prior drafts: %s."
                % ", ".join(composed_agents)
            )
            checklist = self.proof_checklist + [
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
                    tokens_estimate=estimate_tokens(prompt)
                    + estimate_tokens(text),
                ),
                checklist=checklist,
            )
        # Fallback: no prior drafts for this account, gather directly
        # as before.
        calls = [
            ("salesforce_get_account", {"account": account}),
            ("salesforce_list_opportunities", {"account": account}),
            ("salesforce_list_cases", {"account": account}),
            ("slack_search_messages", {"query": account, "limit": 5}),
        ]
        context, sources, links = _gather(registry, calls, budget, job=job)
        memory_text = _memory_context(job, account, budget)
        if memory_text:
            context["memory"] = memory_text
        prompt = _build_prompt(
            self.name,
            context,
            "Draft a quarterly business review for account %r. Cover: "
            "outcomes delivered this quarter, adoption and value realized, "
            "open risks and support cases, and the plan for next quarter." % account,
        )
        system = (
            "You are the QBR builder for a customer success team. "
            "You draft quarterly business reviews. Lead with outcomes, "
            "name the risks, and do not invent numbers that are not in "
            "the context."
        )
        text = llm.complete(prompt, system=system)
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


# The three agents whose drafts qbr-builder composes (SPEC.md v1.1.0):
# renewal-desk health and risks, expansion-spotter gaps,
# voice-of-customer themes. Same store, same rule: the queue is the
# only channel between agents.
_QBR_SOURCE_AGENTS = ("renewal-desk", "expansion-spotter", "voice-of-customer")
