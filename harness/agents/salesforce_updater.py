"""The salesforce-updater agent."""

from __future__ import annotations

from ..summarizer import TokenBudget, estimate_tokens
from ..writeback import build_write_plan, format_preview, parse_change_spec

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
)


class SalesforceUpdaterAgent(Agent):
    """Drafts Salesforce changes for an account, approval-gated.

    Gathers: account summary, open opportunities, open support cases.
    Reads prior drafts from renewal-desk, expansion-spotter, and
    voice-of-customer out of the approval queue for context on what
    needs updating. Drafts: field changes, activity logs, and stage
    moves, from the explicit change specs in the job (--change on the
    CLI). The draft carries a harness-computed dry-run preview (old ->
    new for every change) and the machine-readable write plan.

    The agent never calls a write tool: it only reads. The write plan
    executes only when a human approves the draft in the queue, through
    the executor in harness/writeback.py. A spec the harness cannot
    parse, or no specs at all, drafts an explanation with no write
    plan; the proof checklist flags the missing preview for the human
    reviewer.
    """

    name = "salesforce-updater"
    display_name = "Salesforce Updater"
    description = (
        "Drafts Salesforce changes for approval: field changes, activity "
        "logs, stage moves. Nothing applies until a human approves."
    )
    keywords = [
        "salesforce-updater",
        "salesforce update",
        "update salesforce",
        "update opportunity",
        "update the account",
        "field change",
        "log activity",
        "activity log",
        "move stage",
        "stage move",
        "updater",
    ]
    proof_checklist = [
        ProofItem(
            "Draft carries the dry-run preview",
            keywords=["dry-run preview"],
        ),
        ProofItem(
            "Preview shows old and new values",
            keywords=["->"],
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
            "Draft carries source links",
            requires_links=True,
        ),
    ]
    required_sources = [
        RequiredSource('Account record', ('salesforce_get_account', 'hubspot_get_company'), 'Which account record should this be based on?'),
        RequiredSource('Opportunities', ('salesforce_list_opportunities',), 'Which opportunity would this change touch?'),
        RequiredSource('Open support cases', ('salesforce_list_cases',), 'What open cases bear on this change?'),
    ]

    def run(self, job, registry, llm, budget):
        account = _extract_account(job)
        calls = [
            ("salesforce_get_account", {"account": account}),
            ("salesforce_list_opportunities", {"account": account}),
            ("salesforce_list_cases", {"account": account}),
        ]
        context, sources, links, results = _gather_with_results(
            registry, calls, budget, job=job
        )
        context["prior_agent_drafts"] = _prior_drafts(
            job,
            account,
            ("renewal-desk", "expansion-spotter", "voice-of-customer"),
        )
        memory_text = _memory_context(job, account, budget)
        if memory_text:
            context["memory"] = memory_text
        raw_changes = job.get("changes") or []
        specs: list[dict] = []
        bad_spec: str | None = None
        for raw in raw_changes:
            if isinstance(raw, dict):
                specs.append(raw)
                continue
            try:
                specs.append(parse_change_spec(str(raw)))
            except ValueError as exc:
                bad_spec = str(exc)
                break
        if bad_spec is not None:
            text = (
                "Could not draft the Salesforce updates for account %r: "
                "the change spec was not understood (%s). No write plan "
                "is attached to this draft; re-run with a valid --change "
                "spec." % (account, bad_spec)
            )
            return self._finish(
                Draft(
                    text=text,
                    agent=self.name,
                    job=job,
                    sources=sources,
                    links=links,
                    tokens_estimate=estimate_tokens(text),
                )
            )
        ops, preview = build_write_plan(specs, results)
        if preview:
            requested = "; ".join(preview)
        else:
            requested = "none: no changes were requested"
        prompt = _build_prompt(
            self.name,
            context,
            "Draft the Salesforce updates for account %r. Requested "
            "changes: %s. For each change, say what record it touches, "
            "what changes, and why, using only the context and the prior "
            "agent drafts. Do not invent a change that was not requested "
            "and do not invent a current value that is not in the "
            "context." % (account, requested),
        )
        system = (
            "You are the Salesforce updater for a customer success team. "
            "You draft record changes for a human to approve; you never "
            "apply anything yourself. Describe each requested change and "
            "its reason, using only the context. Do not invent changes "
            "or current values that are not in the context."
        )
        text = llm.complete(prompt, system=system)
        if preview:
            text = text + "\n\n" + format_preview(preview)
        else:
            text = text + (
                "\n\nNo changes were requested, so there is no write plan "
                "in this draft."
            )
        return self._finish(
            Draft(
                text=text,
                agent=self.name,
                job=job,
                sources=sources,
                links=links,
                tokens_estimate=estimate_tokens(prompt) + estimate_tokens(text),
                writes=ops,
            )
        )
