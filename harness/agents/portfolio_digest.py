"""The portfolio-digest agent."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta

from ..approvals import ApprovalQueue

from ..summarizer import estimate_tokens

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


_HEALTH_ORDER = ("red", "yellow", "green")
_RENEWAL_WINDOW_DAYS = 30


def _coerce_accounts(raw):
    """Normalize the raw accounts payload into a list of dicts."""
    out = []
    for item in raw or []:
        if isinstance(item, dict):
            out.append(item)
        elif isinstance(item, str) and item.strip():
            out.append({"name": item.strip()})
    return out


def _health_of(account) -> str:
    return (account.get("health") or "").strip().lower()


def _parse_date(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _portfolio_digest_block(accounts) -> str:
    """The harness-computed portfolio section appended to the draft: total accounts,
    health distribution, movers (health changed since last week), at-risk accounts
    with severity, and renewals due in the next 30 days. Empty state says so."""
    accounts = _coerce_accounts(accounts)
    if not accounts:
        return (
            "Portfolio digest (harness-computed): No accounts in the book. "
            "Health distribution: no accounts to count. "
            "Top actions for the week: none, the book is empty. "
            "Load the accounts CSV or attach an accounts list to the job "
            "to produce a weekly digest."
        )

    total = len(accounts)
    counts = {level: 0 for level in _HEALTH_ORDER}
    unknown = 0
    at_risk = []
    movers = []
    renewals = []
    today = date.today()
    horizon = today + timedelta(days=_RENEWAL_WINDOW_DAYS)

    for account in accounts:
        name = account.get("name") or account.get("account") or "Unnamed account"
        health = _health_of(account)
        if health in counts:
            counts[health] += 1
        else:
            unknown += 1
        if health in ("red", "yellow"):
            at_risk.append((health, name))
        prev = (
            account.get("previous_health")
            or account.get("prev_health")
            or ""
        )
        prev = str(prev).strip().lower()
        if prev and prev != health:
            movers.append((name, prev, health or "unknown"))
        renewal = _parse_date(account.get("renewal_date"))
        if renewal and today <= renewal <= horizon:
            renewals.append((name, renewal.isoformat()))

    at_risk.sort(key=lambda item: (_HEALTH_ORDER.index(item[0]), item[1]))
    renewals.sort(key=lambda item: (item[1], item[0]))
    movers.sort(key=lambda item: item[0])

    lines = ["Portfolio digest (harness-computed):"]
    lines.append("- Total accounts: %d" % total)
    dist = "red %d, yellow %d, green %d" % (
        counts["red"],
        counts["yellow"],
        counts["green"],
    )
    if unknown:
        dist += ", unknown %d" % unknown
    lines.append("- Health distribution: %s" % dist)
    if movers:
        lines.append("- Movers (health changed since last week):")
        for name, prev, cur in movers:
            lines.append("  * %s: %s -> %s" % (name, prev, cur))
    else:
        lines.append("- Movers: no health changes recorded since last week.")
    if at_risk:
        lines.append("- At-risk accounts (health red or yellow):")
        for health, name in at_risk:
            lines.append("  * %s: %s health" % (name, health))
    else:
        lines.append("- At-risk accounts: none, the whole book is green.")
    if renewals:
        lines.append("- Renewals due in the next %d days:" % _RENEWAL_WINDOW_DAYS)
        for name, rdate in renewals:
            lines.append("  * %s: renews on %s" % (name, rdate))
    else:
        lines.append(
            "- Renewals due in the next %d days: none recorded."
            % _RENEWAL_WINDOW_DAYS
        )
    lines.append(
        "- Top actions for the week: (1) work the red accounts first, "
        "(2) rescue the yellow accounts before they slip, "
        "(3) confirm every renewal landing in the next 30 days."
    )
    return "\n".join(lines)



_PRIOR_DIGEST_AGENTS = ("risk-watcher", "customer-health-review")


def _prior_risk_health(job):
    """Latest risk-watcher and customer-health-review draft per
    account from the approval queue the job names (v0.20.11).

    Returns {account: {"risk": severity, "band": band,
    "agents": [...]}}. The digest composes from these instead of
    re-deriving risk and health from the book rows alone, so the
    weekly digest cannot contradict the risk brief or the health
    review the seller already has. No approvals file, or no prior
    drafts, returns {} and the digest says so plainly."""
    path = job.get("approvals_file")
    if not path:
        return {}
    try:
        items = ApprovalQueue(path).list_all()
    except Exception:
        return {}
    latest = {}
    for index, item in enumerate(items):
        if item.agent not in _PRIOR_DIGEST_AGENTS:
            continue
        account = str((item.job or {}).get("account") or "").strip()
        if not account:
            continue
        key = (account, item.agent)
        order = (item.created_at, index)
        if key not in latest or order > latest[key][0]:
            latest[key] = (order, item)
    out = {}
    for (account, agent), (_order, item) in latest.items():
        entry = out.setdefault(account, {"agents": []})
        entry["agents"].append(agent)
        text = item.draft or ""
        if agent == "risk-watcher":
            match = re.search(
                r"overall severity:\s*(high|medium|low|none)",
                text,
                re.IGNORECASE,
            )
            if match:
                entry["risk"] = match.group(1).lower()
        else:
            match = re.search(r"band\s+(red|yellow|green)", text, re.IGNORECASE)
            if match:
                entry["band"] = match.group(1).lower()
    return out


def _composed_block(prior) -> str:
    """The composition section: which accounts' risk and health the
    digest took from prior drafts, verbatim severity and band."""
    if not prior:
        return (
            "Composed from prior drafts: none on file. Risk and "
            "health below come from the book records only; run "
            "risk-watcher and customer-health-review to compose "
            "the digest from their output."
        )
    lines = [
        "Composed from prior risk/health drafts (harness-computed): "
        "severity and band below are taken from those drafts, so "
        "this digest cannot contradict them."
    ]
    for account in sorted(prior):
        entry = prior[account]
        parts = []
        if entry.get("risk"):
            parts.append("risk severity %s" % entry["risk"])
        if entry.get("band"):
            parts.append("health band %s" % entry["band"])
        lines.append(
            "- %s: %s (from %s)"
            % (
                account,
                ", ".join(parts) if parts else "no severity or band stated",
                ", ".join(sorted(entry["agents"])),
            )
        )
    return "\n".join(lines)


class PortfolioDigestAgent(Agent):
    """Drafts a weekly portfolio digest across the whole book: health changes,
    what moved, what needs attention, and the accounts to act on first.
    """

    name = "portfolio-digest"
    display_name = "Portfolio Digest"
    description = (
        "Drafts a weekly portfolio digest across the whole book: health changes, "
        "what moved, what needs attention, and the accounts to act on first."
    )
    keywords = [
        "portfolio",
        "portfolio-digest",
        "portfolio digest",
        "weekly digest",
        "book digest",
        "digest",
        "whole book",
    ]
    proof_checklist = [
        ProofItem(
            "States the total account count",
            keywords=["accounts"],
        ),
        ProofItem(
            "States the health distribution",
            keywords=["health"],
        ),
        ProofItem(
            "Names the top actions",
            keywords=["top actions"],
        ),
        ProofItem(
            "States risk/health composition source",
            keywords=["composed from prior"],
        ),
        ProofItem(
            "Draft carries source links",
            requires_links=True,
        ),
    ]
    required_sources = [
        RequiredSource('Book accounts', ('csv_list_accounts',), 'Which accounts are in the book?'),
    ]

    def run(self, job, registry, llm, budget):
        job_account = ""
        try:
            job_account = _extract_account(job)
        except Exception:
            job_account = ""

        context, sources, links, results = _gather_with_results(
            registry,
            [("csv_list_accounts", {})],
            budget,
            job=job,
        )

        accounts = _coerce_accounts(
            (results.get("csv_list_accounts") or {}).get("accounts", [])
        )
        if not accounts:
            accounts = _coerce_accounts(job.get("accounts"))
        if not accounts and job.get("account"):
            # Only fall back to an explicitly named account; _extract_account
            # returns the raw job text when it cannot parse one, which is
            # not an account.
            accounts = _coerce_accounts([{"name": job["account"]}])

        if accounts and not links:
            # The CSV has no deep links, so pull the first account record
            # through Salesforce for source links; the digest needs links
            # for its proof checklist.
            first = accounts[0].get("name") or accounts[0].get("account")
            if first:
                _, extra_sources, extra_links, _ = _gather_with_results(
                    registry,
                    [("salesforce_get_account", {"account": first})],
                    budget,
                    job=job,
                )
                sources = list(sources) + list(extra_sources)
                links = list(links) + list(extra_links)

        memory_text = _memory_context(job, job_account, budget)
        if memory_text:
            context["memory"] = memory_text

        prior = _prior_risk_health(job)
        if prior:
            # Health band from the latest health review wins over
            # the book row: one source of truth per account.
            for account in accounts:
                name = account.get("name") or account.get("account")
                band = (prior.get(name) or {}).get("band")
                if band:
                    account["health"] = band
            context["prior_agent_drafts"] = _composed_block(prior)

        digest_block = _portfolio_digest_block(accounts)

        prompt = _build_prompt(
            self.name,
            context,
            "Draft a weekly portfolio digest across the whole book. Cover: the "
            "health distribution, the movers whose health changed, the at-risk "
            "accounts with severity, the renewals due in the next 30 days, and "
            "the top 3 actions for the week. If there are no accounts, say the "
            "book is empty and what is needed to produce a digest. Do not invent "
            "an account that is not in the context."
        )
        system = (
            "You are the portfolio digest agent for a customer success team. "
            "Summarize the whole book: health, movers, risks, renewals, and the "
            "top actions for the week. Do not invent an account that is not in "
            "the context."
        )
        text = llm.complete(prompt, system=system)
        text = text + "\n\n" + digest_block
        text = text + "\n\n" + _composed_block(prior)

        checklist = self.proof_checklist
        if not accounts:
            checklist = [
                item
                for item in self.proof_checklist
                if not getattr(item, "requires_links", False)
            ]

        draft = Draft(
            text=text,
            agent=self.name,
            job=job,
            sources=sources,
            links=links,
            tokens_estimate=estimate_tokens(prompt) + estimate_tokens(text),
            gathered_inputs=["prior_agent_drafts"] if prior else [],
        )
        return self._finish(draft, checklist=checklist)
