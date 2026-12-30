"""Belay dashboard: the local web UI the CSM operates from.

Serves pages on localhost that read live harness state: the approval
queue file, the registered agents, the connector configuration, and
the token budget, plus every v1.x surface finished in v1.11.0:
memory, schedules, escalations, write-back, and external MCP
servers. Every number on the page comes from that state; nothing is
invented. When a store is empty the page says so, and a missing or
corrupt store file degrades to an empty view, never a crash.

Run it with:

    python -m harness.dashboard [--port 8000]

Then open http://127.0.0.1:8000 in a browser. Local-only: it
binds to loopback and reads the same files the CLI uses
(HARNESS_APPROVALS_FILE, HARNESS_MEMORY_FILE, HARNESS_SCHEDULES_FILE,
HARNESS_ESCALATIONS_FILE, HARNESS_MCP_SERVERS_FILE, defaults in the
working dir). Binding to loopback alone is not protection: any
webpage open in the browser can send it requests. So every launch
generates a random request token, held in memory only and injected
into the served page, and the page's JS sends it back on every
POST/DELETE; a request with a foreign Host or Origin header is
rejected. The user never sees the token and never types it: the
app still opens with a double-click and no setup.

Approve, edit, and reject buttons call the same ApprovalQueue methods
the CLI uses. Nothing writes back to Salesforce until a human
approves it. Write-back shipped in v1.3.0: the updater agent drafts
changes, and only an approved write draft executes, through this
same queue.
"""

from __future__ import annotations

import html
import os
import re
import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response

from . import AGENTS, __version__
from .agents import _extract_account
from .approvals import ApprovalQueue
from .audit import AuditLog
from .book import (
    EARLY_STAGES,
    assess_opportunity_stall,
    assess_risk,
    filter_booked_calls,
)
from .config import (
    OLLAMA_BASE_URL,
    OLLAMA_DEFAULT_MODEL,
    OPENAI_DEFAULT_MODEL,
    Config,
)
from .escalations import EscalationStore
from .launcher import bundled_icon_path
from .llm import (
    STUB_CONTEXT_MARKER,
    StubLLM,
    _model_pulled,
    is_ollama_base_url,
    ollama_models,
    ollama_reachable,
)
from .mcp_client import MCPClient, MCPServerStore
from .memory import AccountMemory
from .notifications import (
    AlertFeedStore,
    NotificationStore,
    check_alert_feeds,
    notify_from_sweep,
)
from .qbr_pdf import QBRExportRefused, export_qbr_pdf, qbr_filename
from .renewals import build_calendar
from .search import search_stores
from .thresholds import assess_approval, preset_from_env
from .paths import cli_invocation
from .prompt import run_prompt
from .registry import ToolRegistry
from .scheduler import (
    ScheduleStore,
    _parse_iso,
    is_due,
    next_run_after,
    validate_schedule,
)
from .selfcheck import run_self_check
from .setup import detect_provider, is_first_run, provider_display_name, seed_demo
from .summarizer import estimate_tokens
from .sweep import SweepStore, run_sweep
from .wizard import OllamaSetup

_TEMPLATE_PATH = Path(__file__).with_name("dashboard.html")


def queue_stats(queue: ApprovalQueue) -> dict:
    """Top stat strip, all derived from the queue file.

    - accounts_watched: distinct accounts across every queued draft.
    - at_risk_flagged: pending renewal-desk drafts. A renewal plan is
      the at-risk work; the count is the drafts waiting, not a claim
      about the accounts themselves.
    - drafts_ready: pending drafts waiting for a human decision.
    - advocates_found: advocate-finder drafts in the queue. Each one
      names the advocates it found.
    """
    items = queue.list_all()
    accounts = {
        _extract_account(item.job)
        for item in items
        if _extract_account(item.job)
    }
    pending = [item for item in items if item.status == "pending"]
    return {
        "accounts_watched": len(accounts),
        "at_risk_flagged": sum(
            1 for item in pending if item.agent == "renewal-desk"
        ),
        "drafts_ready": len(pending),
        "advocates_found": sum(
            1 for item in items if item.agent == "advocate-finder"
        ),
    }


def source_statuses(config: Config) -> list[dict]:
    """Left rail: the sources, with live status from the config.

    A source is live only when its credentials are present and stub mode
    is off. Otherwise it is stub: realistic sample data, no API call.
    """
    return [
        {
            "name": "Salesforce",
            "status": "live" if config.salesforce_configured() else "stub",
            "detail": (
                "Connected."
                if config.salesforce_configured()
                else "No credentials: stub data."
            ),
        },
        {
            "name": "Slack",
            "status": "live" if config.slack_configured() else "stub",
            "detail": (
                "Connected."
                if config.slack_configured()
                else "No credentials: stub data."
            ),
        },
        {
            "name": "Gong",
            "status": "live" if config.gong_configured() else "stub",
            "detail": (
                "Connected."
                if config.gong_configured()
                else "No credentials: stub data."
            ),
        },
        {
            "name": "HubSpot",
            "status": "live" if config.hubspot_configured() else "stub",
            "detail": (
                "Connected."
                if config.hubspot_configured()
                else "No credentials: stub data."
            ),
        },
        {
            "name": "Gmail",
            "status": "live" if config.gmail_configured() else "stub",
            "detail": (
                "Connected."
                if config.gmail_configured()
                else "No credentials: stub data."
            ),
        },
        {
            "name": "Zoom",
            "status": "live" if config.zoom_configured() else "stub",
            "detail": (
                "Connected."
                if config.zoom_configured()
                else "No credentials: stub data."
            ),
        },
        {
            "name": "Zendesk",
            "status": "live" if config.zendesk_configured() else "stub",
            "detail": (
                "Connected."
                if config.zendesk_configured()
                else "No credentials: stub data."
            ),
        },
        {
            "name": "Linear",
            "status": "live" if config.linear_configured() else "stub",
            "detail": (
                "Connected."
                if config.linear_configured()
                else "No credentials: stub data."
            ),
        },
        {
            "name": "Google Calendar",
            "status": "live" if config.gcal_configured() else "stub",
            "detail": (
                "Connected."
                if config.gcal_configured()
                else "No credentials: stub data."
            ),
        },
    ]


def agent_states(queue: ApprovalQueue) -> list[dict]:
    """Right rail: the 32 agents.

    Last-run state comes from the queue: the newest draft each agent
    produced, and when. An agent with no drafts has never run.
    """
    items = queue.list_all()
    states = []
    for name in sorted(AGENTS):
        agent = AGENTS[name]
        mine = [item for item in items if item.agent == name]
        last = max(mine, key=lambda i: i.created_at) if mine else None
        states.append(
            {
                "name": name,
                "display_name": agent.display_name,
                "description": agent.description,
                "status": "implemented",
                "drafts": len(mine),
                "last_run": last.created_at if last else None,
                "last_status": last.status if last else None,
            }
        )
    return states


def event_log(queue: ApprovalQueue, limit: int = 50) -> list[dict]:
    """Bottom rail: what happened, newest first.

    One event per draft queued and one per decision taken, taken from
    the queue file itself. No separate log file exists yet.
    """
    events = []
    for item in queue.list_all():
        events.append(
            {
                "at": item.created_at,
                "kind": "queued",
                "text": "%s drafted for %s"
                % (
                    item.agent,
                    _extract_account(item.job) or "unknown account",
                ),
                "item_id": item.id,
            }
        )
        # v0.20.3: an empty draft is a warning event of its own, so
        # the log shows the failure, not just a quiet queue entry.
        if getattr(item, "empty", False):
            events.append(
                {
                    "at": item.created_at,
                    "kind": "warning",
                    "text": "%s drafted an empty draft (retries exhausted)"
                    % item.agent,
                    "item_id": item.id,
                }
            )
        if item.decided_at:
            events.append(
                {
                    "at": item.decided_at,
                    "kind": item.status,
                    "text": "%s %s" % (item.agent, item.status),
                    "item_id": item.id,
                }
            )
    events.sort(key=lambda e: e["at"], reverse=True)
    return events[:limit]


def token_budget_state(queue: ApprovalQueue, config: Config) -> dict:
    """Bottom rail: the token budget.

    The per-job budget comes from the config (default 8000). The token
    estimate is computed live from the pending drafts' text; the queue
    file does not store token counts, so nothing is claimed that was
    not measured here. For local Ollama the effective budget is the
    configured limit capped at the local context budget, so gathering
    stays inside the model's context window.
    """
    pending = queue.list_pending()
    return {
        "budget_per_job": config.token_budget_per_job,
        "effective_token_budget": config.effective_token_budget,
        "unlimited": config.effective_token_budget is None,
        "pending_drafts": len(pending),
        "estimated_tokens_pending": sum(
            estimate_tokens(item.draft) for item in pending
        ),
        "ledger": _token_ledger_summary(config),
    }


def _token_ledger_summary(config: Config) -> dict:
    """Token-ledger receipt totals for the dashboard. Measured and
    estimated counts only; no monetary or counterfactual figures.
    A missing or unreadable ledger reads as empty, never a crash."""
    try:
        from .usage_logger import token_ledger_summary

        return token_ledger_summary(getattr(config, "usage_file", None))
    except Exception:  # noqa: BLE001 - dashboard state must not crash
        return {"calls": 0, "tokens_in": 0, "tokens_out": 0,
                "tokens_total": 0, "local_calls": 0, "cloud_calls": 0,
                "stub_calls": 0, "measured_calls": 0,
                "estimated_calls": 0}


def llm_readiness(
    config: Config,
    reachable_fn=None,
    models_fn=None,
) -> dict:
    """The header LLM ready indicator (v0.20.10): is the model
    Belay would draft with actually ready, checked lightly.

    Mirrors the get_llm resolution chain (harness/llm.py) without
    ever making a generation call:
    - stub mode: amber, labeled stub. Drafts will be sample text.
    - an explicitly configured hosted provider (non-Ollama base
      URL plus an API key): green "configured". Honest limit:
      configured is not live-verified; probing a hosted provider
      on a poll would spend requests to prove what the next draft
      will prove anyway, so the indicator says configured, not
      verified.
    - otherwise Ollama: a models-list probe (the same
      ollama_reachable / ollama_models the wizard status uses).
      Reachable with the configured model pulled is green;
      reachable with the model missing, or unreachable with no
      fallback key, is red (drafts fall back to the stub);
      reachable but the model list did not answer is amber
      unknown, never a green check the probe cannot support.
    - a configured API key with Ollama down or its model missing
      is the legacy hosted fallback get_llm would use, so it
      reads green with that provider/model named, and the detail
      says Ollama is not the one answering.

    `reachable_fn` / `models_fn` are injectable for tests; the
    live defaults are the llm.py probes with their short
    reachability timeout. Returns {status: ready|down|unknown|
    stub, dot: green|red|amber, provider, provider_label, model,
    detail}. No secret ever leaves here: only whether a key is
    configured, never its value."""
    reachable_fn = reachable_fn or ollama_reachable
    models_fn = models_fn or ollama_models
    provider = detect_provider(config)
    label = provider_display_name(provider)
    model = config.llm_model

    def result(status, dot, provider_key, provider_label, model_name, detail):
        return {
            "status": status,
            "dot": dot,
            "provider": provider_key,
            "provider_label": provider_label,
            "model": model_name,
            "detail": detail,
        }

    if config.stub_mode:
        return result(
            "stub",
            "amber",
            "stub",
            "Stub",
            "stub",
            "Stub LLM: sample drafts, no real model. Turn stub "
            "mode off and configure a model in Settings.",
        )
    base = (config.llm_base_url or "").rstrip("/")
    if base and not is_ollama_base_url(base) and config.llm_api_key:
        return result(
            "ready",
            "green",
            provider,
            label,
            model,
            "%s is configured with an API key. Configured, not "
            "live-verified: no generation call is made to check."
            % label,
        )
    probe_url = base if is_ollama_base_url(base) else OLLAMA_BASE_URL
    api_base = (
        probe_url[: -len("/v1")] if probe_url.endswith("/v1") else probe_url
    )
    fallback_model = (
        model if model != OLLAMA_DEFAULT_MODEL else OPENAI_DEFAULT_MODEL
    )

    def hosted_fallback(ollama_detail: str) -> dict:
        return result(
            "ready",
            "green",
            "openai",
            provider_display_name("openai"),
            fallback_model,
            "%s A hosted provider is configured, so drafts use "
            "it instead." % ollama_detail,
        )

    if not reachable_fn(probe_url):
        if config.llm_api_key:
            return hosted_fallback("Ollama is not reachable.")
        return result(
            "down",
            "red",
            "ollama",
            "Ollama",
            model,
            "Ollama is not reachable, so drafts fall back to the "
            "stub. Start Ollama or configure a hosted provider "
            "in Settings.",
        )
    models = models_fn(api_base)
    if models is None:
        return result(
            "unknown",
            "amber",
            "ollama",
            "Ollama",
            model,
            "Ollama answered, but its model list did not, so "
            "whether %s is pulled is unknown." % model,
        )
    if _model_pulled(models, model):
        return result(
            "ready",
            "green",
            "ollama",
            "Ollama",
            model,
            "Ollama is reachable and %s is pulled." % model,
        )
    if config.llm_api_key:
        return hosted_fallback(
            "Ollama is reachable but %s is not pulled." % model
        )
    return result(
        "down",
        "red",
        "ollama",
        "Ollama",
        model,
        "Ollama is reachable but %s is not pulled, so drafts "
        "fall back to the stub. Pull it with `ollama pull %s` "
        "or pick a pulled model in Settings." % (model, model),
    )


def _split_stub_draft(draft: str) -> tuple[str, str | None]:
    """Split a stub draft into its summary body and the full gathered
    context behind the debug marker. Non-stub drafts pass through
    untouched: the marker is stub-only, so a real LLM draft that
    happens to mention it is never split."""
    if not draft.startswith(StubLLM.STUB_HEADER):
        return draft, None
    marker = "\n" + STUB_CONTEXT_MARKER + "\n"
    idx = draft.find(marker)
    if idx == -1:
        return draft, None
    return draft[:idx].rstrip(), draft[idx + len(marker):].strip()


def _queue_item_dict(item) -> dict:
    """One queue item, as the page renders it.

    A stub draft is marked by the server, not by the frontend
    string-matching the draft text: `stub` is true when the draft
    carries the stub header, and `stub_context` is the full gathered
    context behind the debug marker, shown as an expandable view
    while the card itself carries the short summary."""
    summary, stub_context = _split_stub_draft(item.draft)
    return {
        "id": item.id,
        "agent": item.agent,
        "account": _extract_account(item.job),
        "job": item.job,
        "draft": summary,
        # v0.20.3: an empty draft is flagged, never a silent row.
        "empty": bool(getattr(item, "empty", False)),
        "stub": item.draft.startswith(StubLLM.STUB_HEADER),
        "stub_context": stub_context,
        "sources": item.sources,
        "links": item.links or [],
        "citations": getattr(item, "citations", None) or [],
        "proof": item.proof or [],
        # Missing required inputs as unknown questions (v0.20.10),
        # structured so the queue can flag them next to the draft.
        "unknowns": getattr(item, "unknowns", None) or [],
        # Dynamic approval threshold (Phase C): review strictness
        # from amount/risk/proof; never auto-approves.
        "approval": assess_approval(item, preset_from_env()),
        "status": item.status,
        "created_at": item.created_at,
        "decided_at": item.decided_at,
        "note": item.note,
        "writes": item.writes or [],
        "execution": item.execution or [],
        "executed_at": item.executed_at,
    }


def queue_view(queue: ApprovalQueue) -> list[dict]:
    """The approval queue, hero of the page: pending drafts first."""
    items = queue.list_all()
    pending = [i for i in items if i.status == "pending"]
    decided = [i for i in items if i.status != "pending"]
    ordered = sorted(pending, key=lambda i: i.created_at) + sorted(
        decided, key=lambda i: i.created_at, reverse=True
    )
    return [_queue_item_dict(item) for item in ordered]


def sweep_view(store: SweepStore) -> dict:
    """The stored risk sweep: the last ranked book-wide result, or
    the empty state when no sweep has run yet. A missing or corrupt
    sweep file reads as empty, never a crash."""
    return store.load()


def _notifications_view(config: Config) -> dict:
    store = NotificationStore(config.notifications_file)
    return {"digest": store.digest(), "open": store.list_open()[:50]}


def renewals_view(
    registry: ToolRegistry, config: Config, today: date | None = None,
    months: int = 6,
) -> dict:
    """Renewal calendar (Phase B): month buckets from the book.

    Rows come from the book query (renewal-type opportunities);
    when that yields nothing (CSV book, no Salesforce), the CSV
    accounts' renewal dates fill in, so the demo book calendars
    too. Gaps are named, dates are calendar dates (no timezone
    shift, harness/renewals.py).
    """
    today = today or date.today()
    renewal_types = _renewal_types(config)
    gaps: list[str] = []
    opps, load_gaps = _load_book_opps(registry)
    rows = [
        {
            "account": opp["account_name"],
            "date": opp["close_date"].isoformat() if opp["close_date"] else None,
            "amount": opp["amount"],
            "stage": opp["stage"],
            "type": opp["type"],
            "name": opp["name"],
        }
        for opp in opps
        if opp["type"] in renewal_types
    ]
    if not rows:
        from connectors.csv.tools import load_accounts

        loaded = load_accounts(config)
        for record in loaded["accounts"]:
            rows.append({
                "account": record.get("name"),
                "date": record.get("renewal_date"),
                "amount": _to_amount(record.get("arr")),
                "stage": None,
                "type": "Renewal",
                "name": None,
            })
        if rows:
            gaps.append(
                "Calendar built from the CSV accounts file; the "
                "Salesforce book query returned no renewals."
            )
        else:
            gaps.extend(load_gaps)
            gaps.extend(loaded["gaps"])
    calendar = build_calendar(rows, today=today, months=months)
    calendar["gaps"] = _dedup_gaps(gaps)
    calendar["generated_at"] = datetime.now(timezone.utc).isoformat(
        timespec="seconds"
    )
    return calendar


def build_state(
    queue: ApprovalQueue,
    config: Config,
    memory: AccountMemory | None = None,
    schedules: ScheduleStore | None = None,
    escalations: EscalationStore | None = None,
    mcp_servers: MCPServerStore | None = None,
    sweep: SweepStore | None = None,
) -> dict:
    """Everything the page renders, in one dict.

    Stores not passed in are built from the config paths, so a plain
    build_state(queue, config) still covers every view. A missing or
    corrupt store file reads as empty in that store, never a crash:
    each store's loader already degrades that way.
    """
    memory = memory or AccountMemory(config.memory_file)
    schedules = schedules or ScheduleStore(config.schedules_file)
    escalations = escalations or EscalationStore(config.escalations_file)
    mcp_servers = mcp_servers or MCPServerStore(config.mcp_servers_file)
    sweep = sweep or SweepStore(config.sweep_file)
    return {
        "version": __version__,
        "stats": queue_stats(queue),
        "overview": overview_stats(queue, memory, schedules, escalations),
        "sweep": sweep_view(sweep),
        "sources": source_statuses(config),
        "agents": agent_states(queue),
        "queue": queue_view(queue),
        "events": event_log(queue),
        "tokens": token_budget_state(queue, config),
        "memory": memory_view(memory),
        "schedules": schedules_view(schedules),
        "escalations": escalations_view(escalations),
        "writeback": writeback_view(queue),
        "mcp_servers": mcp_servers_view(mcp_servers),
        # Phase B: risk notifications (batched digest + open rows)
        # and engagement-alert feed config. Read live from their
        # stores on every state call, same as every other view.
        "notifications": _notifications_view(config),
        "alert_feeds": AlertFeedStore(config.alerts_file).list(),
        "stub_mode": config.stub_mode,
        # The LLM the header names: provider key, short display
        # label, and model. The header shows "· stub mode" when
        # stub_mode is on, else "· {provider_label} {model}".
        "llm": {
            "provider": detect_provider(config),
            "provider_label": provider_display_name(detect_provider(config)),
            "model": config.llm_model,
        },
        "first_run": is_first_run(
            config, queue, memory, schedules, escalations
        ),
        # v0.20.3: the first-launch self-check. Computed once per
        # process (the update check hits the network); the page
        # shows a banner only when a check failed.
        "self_check": run_self_check(config),
        # The setup command the user actually has: `belay setup`
        # in the packaged app, `python -m harness.run setup` from
        # source. The first-run banner and the wizard show this,
        # never a hardcoded command for the wrong mode.
        "setup_command": cli_invocation() + " setup",
    }


def overview_stats(
    queue: ApprovalQueue,
    memory: AccountMemory,
    schedules: ScheduleStore,
    escalations: EscalationStore,
) -> dict:
    """Second stat strip: the harness beyond the queue.

    - open_escalations: escalation records awaiting a human decision
      (open) or in flight (escalated); resolved records are done.
    - due_schedules: enabled schedules whose next run time has
      arrived.
    - memory_accounts: accounts with at least one memory record.
    - write_drafts_pending: pending drafts that carry a write plan.
    """
    records = escalations.list_all()
    due = sum(1 for s in schedules.list() if is_due(s))
    return {
        "open_escalations": sum(
            1 for r in records if r.status in ("open", "escalated")
        ),
        "due_schedules": due,
        "memory_accounts": len(memory.accounts()),
        "write_drafts_pending": sum(
            1
            for item in queue.list_pending()
            if item.writes
        ),
    }


def memory_view(memory: AccountMemory) -> list[dict]:
    """Memory, per account: records newest first, with the correction
    on edited drafts. One account's records are never mixed with
    another's; the store enforces that, this view just renders it."""
    view = []
    for account, count in memory.accounts():
        view.append(
            {
                "account": account,
                "count": count,
                "records": [
                    {
                        "id": record.id,
                        "agent": record.agent,
                        "outcome": record.outcome,
                        "timestamp": record.timestamp,
                        "excerpt": record.excerpt,
                        "correction": record.correction,
                        "note": record.note,
                    }
                    for record in memory.records_for(account)
                ],
            }
        )
    return view


def schedules_view(store: ScheduleStore) -> list[dict]:
    """Schedules, oldest first, with the next run time computed live.
    A schedule whose stored fields are broken is skipped by the
    store on load, so nothing here can raise on bad data."""
    now = datetime.now(timezone.utc)
    view = []
    for schedule in store.list():
        try:
            reference = (
                _parse_iso(schedule.last_run)
                or _parse_iso(schedule.created_at)
                or now
            )
            next_run = next_run_after(schedule, reference).isoformat(
                timespec="seconds"
            )
        except (ValueError, TypeError):
            next_run = None
        view.append(
            {
                "id": schedule.id,
                "agent": schedule.agent,
                "account": schedule.account,
                "cadence": schedule.cadence,
                "time": schedule.time,
                "timezone": schedule.timezone,
                "weekday": schedule.weekday,
                "text": schedule.text,
                "enabled": schedule.enabled,
                "stub": schedule.stub,
                "created_at": schedule.created_at,
                "last_run": schedule.last_run,
                "last_status": schedule.last_status,
                "last_error": schedule.last_error,
                "next_run": next_run,
                "due": is_due(schedule, now),
            }
        )
    return view


def escalations_view(store: EscalationStore) -> list[dict]:
    """Escalation records, oldest first, exactly as stored."""
    return [record.to_dict() for record in store.list_all()]


def writeback_view(queue: ApprovalQueue) -> list[dict]:
    """Write drafts: queue items that carry a write plan, with their
    execution status. A write draft that was never approved has no
    execution; an approved one shows what applied, op by op."""
    view = []
    for item in queue.list_all():
        if not item.writes:
            continue
        view.append(
            {
                "id": item.id,
                "agent": item.agent,
                "account": _extract_account(item.job),
                "job": item.job,
                "draft": item.draft,
                "status": item.status,
                "created_at": item.created_at,
                "decided_at": item.decided_at,
                "writes": item.writes or [],
                "execution": item.execution or [],
                "executed_at": item.executed_at,
            }
        )
    return view


def mcp_servers_view(store: MCPServerStore) -> list[dict]:
    """Configured external MCP servers. Reachability is not probed
    here: connecting to a server can take seconds, and the state
    endpoint must stay fast. The probe endpoint below connects on
    demand, per server."""
    view = []
    for server in store.list():
        if server.transport == "sse":
            target = server.url
        else:
            target = (server.command + " " + " ".join(server.args)).strip()
        view.append(
            {
                "name": server.name,
                "transport": server.transport,
                "target": target,
                "read_only": server.read_only,
                "created_at": server.created_at,
            }
        )
    return view


# ---------------------------------------------------------------------------
# Help tab + first-run tour (v0.20.5)
#
# One markdown source (harness/assets/help.md) feeds both the Help tab
# and the tour, so the two cannot drift apart. The Agents and
# Connectors reference lists are rendered from the registries at
# request time, never hardcoded, so they cannot go stale either.
# ---------------------------------------------------------------------------

_HELP_PATH = Path(__file__).with_name("assets").joinpath("help.md")

# Tool-name prefix -> connector display name. Only the display names
# are mapped here; the tool lists themselves come from the registry.
_CONNECTOR_DISPLAY = {
    "salesforce": "Salesforce",
    "slack": "Slack",
    "gong": "Gong",
    "hubspot": "HubSpot",
    "gmail": "Gmail",
    "zoom": "Zoom",
    "zendesk": "Zendesk",
    "linear": "Linear",
    "gcal": "Google Calendar",
    "csv": "CSV",
}


def _help_slug(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")


def _load_help_sections() -> list[dict]:
    """help.md split on ## headings into [{id, title, body}]. A
    missing or unreadable file is an empty list, never a crash:
    the Help tab then says there is no help to show."""
    try:
        text = _HELP_PATH.read_text(encoding="utf-8")
    except OSError:
        return []
    sections: list[dict] = []
    current: dict | None = None
    for line in text.splitlines():
        if line.startswith("## "):
            if current is not None:
                sections.append(current)
            title = line[3:].strip()
            current = {"id": _help_slug(title), "title": title, "body": ""}
        elif current is not None:
            current["body"] += line + "\n"
    if current is not None:
        sections.append(current)
    return sections


def _md_inline(text: str) -> str:
    """Inline markdown: `code`, **bold**, [text](url). The input is
    escaped first, so raw HTML in the source can never execute."""
    escaped = html.escape(text)
    escaped = re.sub(r"`([^`]+)`", r"<code>\1</code>", escaped)
    escaped = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", escaped)
    def _link(match: re.Match) -> str:
        url = match.group(2)
        cleaned = re.sub(r"[\x00-\x20]", "", url)
        if cleaned.startswith("//") or cleaned.startswith("/\\"):
            return match.group(1)
        scheme = re.match(r"^([A-Za-z][A-Za-z0-9+.-]*):", cleaned)
        if scheme and scheme.group(1).lower() not in ("http", "https", "mailto"):
            return match.group(1)
        return '<a href="%s">%s</a>' % (url, match.group(1))

    escaped = re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)", _link, escaped)
    return escaped


def _md_blocks(body: str) -> str:
    """Block markdown for one help section: paragraphs, - lists,
    1. lists, ### subheads. No new dependency: the standard library
    is enough for the short, task-oriented source this file is."""
    lines = (body or "").strip().splitlines()
    out: list[str] = []
    buf: list[str] = []
    list_tag: str | None = None

    def flush_para() -> None:
        nonlocal buf
        if buf:
            out.append(
                "<p>"
                + _md_inline(" ".join(b.strip() for b in buf))
                + "</p>"
            )
            buf = []

    def close_list() -> None:
        nonlocal list_tag
        if list_tag is not None:
            out.append("</%s>" % list_tag)
            list_tag = None

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("### "):
            flush_para()
            close_list()
            out.append("<h3>" + _md_inline(stripped[4:].strip()) + "</h3>")
        elif stripped.startswith("- "):
            flush_para()
            if list_tag != "ul":
                close_list()
                out.append("<ul>")
                list_tag = "ul"
            out.append("<li>" + _md_inline(stripped[2:].strip()) + "</li>")
        elif re.match(r"^\d+\.\s", stripped):
            flush_para()
            if list_tag != "ol":
                close_list()
                out.append("<ol>")
                list_tag = "ol"
            item = re.sub(r"^\d+\.\s", "", stripped)
            out.append("<li>" + _md_inline(item) + "</li>")
        elif not stripped:
            flush_para()
            close_list()
        else:
            close_list()
            buf.append(stripped)
    flush_para()
    close_list()
    return "\n".join(out)


def _tour_steps(sections: list[dict]) -> list[dict]:
    """The ordered-list items of the Tutorial section, as
    [{title, html}]: the same source the Help tab renders, so the
    tour text cannot drift from the docs. The title is the first
    **bold** span, else the text before the first colon."""
    tutorial = next(
        (s for s in sections if s["id"] == "tutorial"), None
    )
    if tutorial is None:
        return []
    steps: list[dict] = []
    for line in (tutorial["body"] or "").splitlines():
        match = re.match(r"^\d+\.\s+(.*)$", line.strip())
        if not match:
            continue
        item = match.group(1).strip()
        bold = re.match(r"^\*\*([^*]+)\*\*\s*(.*)$", item)
        if bold:
            title, rest = bold.group(1).strip(), bold.group(2).strip()
        elif ": " in item:
            title, rest = item.split(": ", 1)
        else:
            title, rest = item, ""
        steps.append(
            {
                "title": title.rstrip("."),
                "html": _md_inline(rest) if rest else "",
            }
        )
    return steps


def help_reference(registry: ToolRegistry) -> dict:
    """Agents from the agent registry (AGENTS) and connectors from
    the tool registry, grouped by tool-name prefix. Only real names
    appear: nothing here is a hardcoded list of agents or tools."""
    agents = [
        {
            "name": name,
            "display_name": AGENTS[name].display_name,
            "description": AGENTS[name].description,
        }
        for name in sorted(AGENTS)
    ]
    by_prefix: dict[str, list[dict]] = {}
    for tool in registry.list_tools():
        prefix = tool.name.split("_", 1)[0]
        by_prefix.setdefault(prefix, []).append(
            {"name": tool.name, "description": tool.description}
        )
    connectors = [
        {
            "name": _CONNECTOR_DISPLAY.get(
                prefix, prefix.replace("-", " ").title()
            ),
            "tools": sorted(tools, key=lambda t: t["name"]),
        }
        for prefix, tools in sorted(by_prefix.items())
    ]
    return {"agents": agents, "connectors": connectors}


def _agents_reference_html(agents: list[dict]) -> str:
    rows = "".join(
        "<li><b>%s</b> (%s): %s</li>"
        % (
            html.escape(a["display_name"]),
            html.escape(a["name"]),
            html.escape(a["description"]),
        )
        for a in agents
    )
    return "<ul>%s</ul>" % rows


def _connectors_reference_html(connectors: list[dict]) -> str:
    blocks = []
    for conn in connectors:
        tools = "".join(
            "<li><code>%s</code>: %s</li>"
            % (
                html.escape(t["name"]),
                html.escape(t["description"]),
            )
            for t in conn["tools"]
        )
        blocks.append(
            "<h3>%s</h3><ul>%s</ul>"
            % (html.escape(conn["name"]), tools)
        )
    return "\n".join(blocks)


def help_sections(registry: ToolRegistry) -> list[dict]:
    """Parsed help.md sections as [{id, title, html}]. The Agents
    and Connectors sections get their live reference lists appended,
    rendered from the registries at request time."""
    ref = help_reference(registry)
    sections = []
    for section in _load_help_sections():
        body_html = _md_blocks(section["body"])
        if section["id"] == "agents":
            body_html += _agents_reference_html(ref["agents"])
        elif section["id"] == "connectors":
            body_html += _connectors_reference_html(ref["connectors"])
        sections.append(
            {
                "id": section["id"],
                "title": section["title"],
                "html": body_html,
            }
        )
    return sections


def _render_help_page(sections: list[dict]) -> str:
    """The standalone Help page (GET /help): server-rendered nav +
    sections + a client-side search box that filters both. No CDN,
    no fetch: the page reads with JS off except for search."""
    nav = "\n".join(
        '<li><a href="#%s">%s</a></li>'
        % (s["id"], html.escape(s["title"]))
        for s in sections
    )
    body = "\n".join(
        '<section id="%s"><h2>%s</h2>%s</section>'
        % (s["id"], html.escape(s["title"]), s["html"])
        for s in sections
    )
    if not sections:
        body = "<p>No help is available: harness/assets/help.md is missing.</p>"
    # Tokens, not %-formatting: the CSS and JS below are full of %
    # characters (width: 100%), which %-formatting would misread.
    page = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Belay help</title>
<style>
  body { margin: 0; background: #0b0c0e; color: #e6e9ee;
    font-family: system-ui, -apple-system, "Segoe UI", sans-serif;
    font-size: 14px; line-height: 1.45; }
  header { padding: 18px 24px 12px; border-bottom: 1px solid #262a31; }
  header h1 { margin: 0; font-size: 22px; }
  header a { color: #5b9dff; }
  .wrap { display: flex; gap: 24px; max-width: 1100px; margin: 0 auto; padding: 16px 24px; }
  nav { flex: 0 0 200px; }
  nav input { width: 100%; font: inherit; font-size: 13px; color: #e6e9ee;
    background: #14161a; border: 1px solid #262a31; border-radius: 6px; padding: 7px 9px; }
  nav ul { list-style: none; margin: 12px 0 0; padding: 0; }
  nav li { padding: 4px 0; }
  nav a { color: #9aa3af; text-decoration: none; }
  nav a:hover { color: #e6e9ee; }
  main { flex: 1; min-width: 0; }
  main section { margin-bottom: 28px; }
  main h2 { font-size: 18px; border-bottom: 1px solid #262a31; padding-bottom: 6px; }
  main h3 { font-size: 15px; margin: 16px 0 6px; }
  main a { color: #5b9dff; }
  main code { background: #14161a; padding: 1px 5px; border-radius: 4px; }
  main li { margin: 4px 0; }
</style>
</head>
<body>
<header><h1>Belay help</h1><a href="/">Back to the dashboard</a></header>
<div class="wrap">
<nav><input id="help-search" placeholder="Search help" autocomplete="off">
<ul id="help-nav">__HELP_NAV__</ul></nav>
<main id="help-main">__HELP_BODY__</main>
</div>
<script>
var box = document.getElementById("help-search");
box.addEventListener("input", function () {
  var q = box.value.trim().toLowerCase();
  document.querySelectorAll("#help-nav li").forEach(function (li) {
    li.style.display = !q || li.textContent.toLowerCase().indexOf(q) !== -1 ? "" : "none";
  });
  document.querySelectorAll("#help-main section").forEach(function (sec) {
    sec.style.display = !q || sec.textContent.toLowerCase().indexOf(q) !== -1 ? "" : "none";
  });
});
</script>
</body>
</html>"""
    return page.replace("__HELP_NAV__", nav).replace("__HELP_BODY__", body)


# ---------------------------------------------------------------------------
# Portfolio views (v0.20.5): KPIs + Needs Attention, Effort & Time.
#
# Dashboard-only and read-only: the approval queue governs drafts
# and actions, not displaying data. Computed live from the
# book-wide opportunity query through the registry (the CRM seam),
# never a direct Salesforce call. Schema-agnostic: no custom fields
# anywhere; a missing value is None in the JSON (the page renders
# it as an em dash), never invented.
# ---------------------------------------------------------------------------

_GONG_WINDOW_DAYS = 90
_ACTIVITY_WINDOW_DAYS = 90
# gcal_list_events caps days at 30: the Effort table's calendar
# window is 30 days, not 90. The column label says so.
_CALENDAR_WINDOW_DAYS = 30
_RENEWAL_HORIZON_DAYS = 90


def _call_tool(registry: ToolRegistry, name: str, **kwargs) -> dict:
    """Call one registry tool and return its result dict.

    The handler runs directly instead of registry.call(): the
    summary-first path caps lists at 5 items, which would silently
    undercount a book-wide figure. The tool still comes from the
    registry (the same seam agents gather through); only the
    LLM-prompt summarizer is skipped, because this result feeds
    arithmetic, not a prompt. A missing tool or a failed call
    returns {"error": ...}, never raises."""
    try:
        tool = registry.get(name)
    except KeyError:
        return {"error": "Unknown tool: %r" % name}
    try:
        if tool.handler is not None:
            raw = tool.handler(**kwargs)
        else:
            raw = registry.call(name, **kwargs)
    except Exception as exc:  # noqa: BLE001 - reported as a gap
        return {"error": str(exc)}
    if isinstance(raw, dict):
        return raw
    return {"value": raw}


def _parse_date(value) -> date | None:
    """An ISO date/datetime (str, date, datetime) -> date or None.
    Unparseable or missing is None, never an exception."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        pass
    try:
        return datetime.fromisoformat(text).date()
    except ValueError:
        return None


def _to_amount(value) -> float | None:
    """A numeric amount as a float, or None when it is missing or
    not a number. Never 0 for unknown: 0 is a real amount."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _pick(raw: dict, *keys):
    """The first of `keys` present and not None in `raw`."""
    for key in keys:
        if raw.get(key) is not None:
            return raw.get(key)
    return None


def _normalize_opp(raw: dict) -> dict:
    """One opportunity in the canonical lowercase shape, from
    either the tool's lowercase records or SOQL-style capitalized
    records (Account.Name nested). Missing values stay None."""
    if not isinstance(raw, dict):
        return {
            "name": None,
            "id": None,
            "stage": None,
            "amount": None,
            "close_date": None,
            "type": None,
            "account_name": None,
        }
    account = raw.get("Account")
    account_name = _pick(raw, "account_name")
    if account_name is None and isinstance(account, dict):
        account_name = _pick(account, "Name", "name")
    if account_name is None and isinstance(raw.get("account"), str):
        account_name = raw.get("account")
    return {
        "name": _pick(raw, "name", "Name"),
        "id": _pick(raw, "id", "Id"),
        "stage": _pick(raw, "stage", "StageName"),
        "amount": _to_amount(_pick(raw, "amount", "Amount")),
        "close_date": _parse_date(_pick(raw, "close_date", "CloseDate")),
        "type": _pick(raw, "type", "Type"),
        "account_name": account_name,
    }


def _load_book_opps(registry: ToolRegistry) -> tuple[list[dict], list[str]]:
    """The whole book from salesforce_list_my_opportunities,
    normalized. Tolerates {"opportunities": [...]} and
    {"records": [...]}. A missing tool, an error result, or an
    empty book is a gap, never a crash."""
    gaps: list[str] = []
    result = _call_tool(registry, "salesforce_list_my_opportunities")
    if "error" in result:
        gaps.append("Book query unavailable: %s" % result["error"])
        return [], gaps
    rows = result.get("opportunities")
    if rows is None:
        rows = result.get("records")
    if rows is None:
        gaps.append(
            "Book query returned neither opportunities nor records."
        )
        return [], gaps
    opps = [_normalize_opp(row) for row in rows if isinstance(row, dict)]
    if len(opps) != len(rows):
        gaps.append(
            "%d book row(s) were not records and were skipped."
            % (len(rows) - len(opps))
        )
    if not opps:
        gaps.append("Book query returned no opportunities.")
    return opps, gaps


def _gather_account(
    registry: ToolRegistry, account: str, today: date
) -> tuple[dict, list[str]]:
    """Per-account effort signals, from the real tools. Every leg
    degrades to None with a gap; nothing is invented.

    Keys: gong_minutes (int|None), gong_calls (int|None),
    sf_events (int|None), open_high_priority_cases (int|None),
    booked_calls (future booked calendar events), next_call (the
    earliest booked call's start string, or None),
    last_activity (date|None, latest Gong call or Salesforce
    activity on or before today), calendar_ok (bool).

    Last activity comes from Gong calls and Salesforce activity
    only: the calendar tool lists upcoming events, so a calendar
    event is a booking (the next_call_booked signal), not past
    activity. Gong minutes are None when any call in the window
    carries no duration, and 0 when there are no calls at all.
    """
    gaps: list[str] = []
    signals: dict = {
        "gong_minutes": None,
        "gong_calls": None,
        "sf_events": None,
        "open_high_priority_cases": None,
        "booked_calls": [],
        "next_call": None,
        "last_activity": None,
        "calendar_ok": False,
    }
    activity_dates: list[date] = []

    gong = _call_tool(
        registry, "gong_list_calls", account=account, days=_GONG_WINDOW_DAYS
    )
    if "error" in gong:
        gaps.append(
            "Gong calls unavailable for %s: %s" % (account, gong["error"])
        )
    else:
        calls = [
            c for c in (gong.get("calls") or []) if isinstance(c, dict)
        ]
        window_start = today - timedelta(days=_GONG_WINDOW_DAYS)
        total_seconds = 0.0
        durations_missing = False
        kept = 0
        for call in calls:
            started = _parse_date(call.get("started"))
            if started is not None and not (
                window_start <= started <= today
            ):
                continue
            kept += 1
            duration = _to_amount(call.get("duration_seconds"))
            if duration is None:
                durations_missing = True
            else:
                total_seconds += duration
            if started is not None and started <= today:
                activity_dates.append(started)
        signals["gong_calls"] = kept
        if kept == 0:
            signals["gong_minutes"] = 0
        elif durations_missing:
            gaps.append(
                "Gong calls for %s carry no durations, so Gong time "
                "is unknown." % account
            )
        else:
            signals["gong_minutes"] = int(round(total_seconds / 60))

    activity = _call_tool(
        registry, "salesforce_list_account_activity", account=account
    )
    if "error" in activity:
        gaps.append(
            "Salesforce activity unavailable for %s: %s"
            % (account, activity["error"])
        )
    else:
        acts = [
            a
            for a in (activity.get("activities") or [])
            if isinstance(a, dict)
        ]
        window_start = today - timedelta(days=_ACTIVITY_WINDOW_DAYS)
        count = 0
        for act in acts:
            act_date = _parse_date(act.get("date"))
            if act_date is None or window_start <= act_date <= today:
                count += 1
            if act_date is not None and act_date <= today:
                activity_dates.append(act_date)
        signals["sf_events"] = count

    cases = _call_tool(registry, "salesforce_list_cases", account=account)
    if "error" in cases:
        gaps.append(
            "Salesforce cases unavailable for %s: %s"
            % (account, cases["error"])
        )
    else:
        high = 0
        for case in (cases.get("cases") or []):
            if not isinstance(case, dict):
                continue
            priority = str(
                _pick(case, "priority", "Priority") or ""
            ).strip().lower()
            status = str(
                _pick(case, "status", "Status") or ""
            ).strip().lower()
            if priority == "high" and status != "closed":
                high += 1
        signals["open_high_priority_cases"] = high

    cal = _call_tool(
        registry,
        "gcal_list_events",
        days=_CALENDAR_WINDOW_DAYS,
        limit=20,
        account=account,
    )
    if "error" in cal:
        gaps.append(
            "Calendar events unavailable for %s: %s"
            % (account, cal["error"])
        )
    else:
        signals["calendar_ok"] = True
        events = [
            e for e in (cal.get("events") or []) if isinstance(e, dict)
        ]
        booked = filter_booked_calls(events)
        future = []
        for event in booked:
            start = _parse_date(event.get("start"))
            if start is None or start >= today:
                future.append((start, event))
        dated = [(s, e) for s, e in future if s is not None]
        signals["booked_calls"] = [e for _s, e in future]
        if dated:
            _earliest, event = min(dated, key=lambda pair: pair[0])
            signals["next_call"] = event.get("start")

    if activity_dates:
        signals["last_activity"] = max(activity_dates)
    return signals, gaps


def _dedup_gaps(gaps: list[str]) -> list[str]:
    """Gaps in first-seen order, duplicates dropped: the same tool
    failing for five accounts is one gap line, not five."""
    seen: set[str] = set()
    out: list[str] = []
    for gap in gaps:
        if gap not in seen:
            seen.add(gap)
            out.append(gap)
    return out


def _renewal_types(config: Config) -> list[str]:
    """The configured renewal Type values, default ["Renewal"]."""
    values = getattr(config, "renewal_type_values", None)
    return list(values) if values else ["Renewal"]


def _account_book(
    opps: list[dict], renewal_types: list[str]
) -> dict:
    """Group normalized opps by account name (None when the opp
    carries no account name) with the renewal/expansion sums.
    Sums are None when no amount is known, never 0 for unknown."""
    book: dict = {}
    for opp in opps:
        row = book.setdefault(
            opp["account_name"],
            {
                "opportunities": [],
                "renewal_value": None,
                "expansion_value": None,
                "next_renewal": None,
            },
        )
        row["opportunities"].append(opp)
    for row in book.values():
        renewal_amounts = [
            o["amount"]
            for o in row["opportunities"]
            if o["type"] in renewal_types and o["amount"] is not None
        ]
        if renewal_amounts:
            row["renewal_value"] = sum(renewal_amounts)
        expansion_amounts = [
            o["amount"]
            for o in row["opportunities"]
            if o["type"] is not None
            and o["type"] not in renewal_types
            and o["amount"] is not None
        ]
        if expansion_amounts:
            row["expansion_value"] = sum(expansion_amounts)
        renewal_dates = [
            o["close_date"]
            for o in row["opportunities"]
            if o["type"] in renewal_types and o["close_date"] is not None
        ]
        if renewal_dates:
            row["next_renewal"] = min(renewal_dates)
    return book


def portfolio_view(
    registry: ToolRegistry, config: Config, today: date | None = None
) -> dict:
    """Portfolio KPIs + Needs Attention, computed live from the
    book query. Risk comes from harness.book.assess_risk over the
    standard signals gathered per account; the reasons it returns
    are the Needs Attention reasons, cited from their signals.
    A missing value is None in the JSON (the page renders it as
    an em dash), never invented."""
    today = today or date.today()
    renewal_types = _renewal_types(config)
    gaps: list[str] = []
    if getattr(registry, "crm", "salesforce") != "salesforce":
        gaps.append(
            "Registry CRM is %r, not Salesforce: the book query is "
            "Salesforce-only." % registry.crm
        )
    opps, load_gaps = _load_book_opps(registry)
    gaps.extend(load_gaps)
    unnamed = sum(1 for o in opps if not o["account_name"])
    if unnamed:
        gaps.append(
            "%d opportunit%s carr%s no account name; grouped under "
            "an unnamed account."
            % (
                unnamed,
                "y" if unnamed == 1 else "ies",
                "ies" if unnamed == 1 else "y",
            )
        )
    horizon = today + timedelta(days=_RENEWAL_HORIZON_DAYS)
    book = _account_book(opps, renewal_types)

    total_renewal: float | None = None
    expansion_pipeline: float | None = None
    renewals_90_count = 0
    renewals_90_value: float | None = None
    for opp in opps:
        if opp["type"] in renewal_types:
            if opp["amount"] is not None:
                total_renewal = (total_renewal or 0) + opp["amount"]
            if (
                opp["close_date"] is not None
                and today <= opp["close_date"] <= horizon
            ):
                renewals_90_count += 1
                if opp["amount"] is not None:
                    renewals_90_value = (renewals_90_value or 0) + opp[
                        "amount"
                    ]
        elif opp["type"] is not None and opp["amount"] is not None:
            expansion_pipeline = (expansion_pipeline or 0) + opp["amount"]

    accounts: list[dict] = []
    needs_attention: list[dict] = []
    high_risk_value: float | None = None
    high_risk_known = False
    for name in sorted(book, key=lambda n: (n is None, n or "")):
        row = book[name]
        signals, sig_gaps = _gather_account(
            registry, name or "", today
        )
        gaps.extend(sig_gaps)
        last_activity = signals["last_activity"]
        close_dates = [
            o["close_date"]
            for o in row["opportunities"]
            if o["close_date"] is not None
        ]
        if close_dates:
            slipped = any(d < today for d in close_dates)
        else:
            slipped = None
        risk = assess_risk(
            {
                "last_activity_days": (
                    (today - last_activity).days
                    if last_activity is not None
                    else None
                ),
                "close_date_slipped": slipped,
                # No stage-movement history exists in the standard
                # fields, so the stage-stalled signal is unknown.
                "stage_stalled": None,
                "open_high_priority_cases": signals[
                    "open_high_priority_cases"
                ],
                "next_call_booked": (
                    signals["next_call"] is not None
                    if signals["calendar_ok"]
                    else None
                ),
            }
        )
        stall_reasons: list[str] = []
        for opp in row["opportunities"]:
            stall = assess_opportunity_stall(
                {
                    "close_date": (
                        opp["close_date"].isoformat()
                        if opp["close_date"] is not None
                        else None
                    ),
                    "stage": opp["stage"],
                    "type": opp["type"],
                },
                today,
                last_activity=last_activity,
            )
            for reason in stall["reasons"]:
                if reason not in stall_reasons:
                    stall_reasons.append(reason)
        # Early-stage watch: a renewal still in an early stage with
        # a close date inside 90 days, beyond the 14-day stall
        # window assess_opportunity_stall already flags.
        watch_reasons: list[str] = []
        for opp in row["opportunities"]:
            if (
                opp["type"] in renewal_types
                and opp["stage"] in EARLY_STAGES
                and opp["close_date"] is not None
                and today + timedelta(days=14)
                < opp["close_date"]
                <= horizon
            ):
                watch_reasons.append(
                    "Renewal closes %s while still in %s."
                    % (opp["close_date"].isoformat(), opp["stage"])
                )
        status = risk["status"]
        if status == "bad":
            high_risk_known = True
            if row["renewal_value"] is not None:
                high_risk_value = (high_risk_value or 0) + row[
                    "renewal_value"
                ]
        accounts.append(
            {
                "account": name,
                "renewal_value": row["renewal_value"],
                "expansion_value": row["expansion_value"],
                "next_renewal": (
                    row["next_renewal"].isoformat()
                    if row["next_renewal"] is not None
                    else None
                ),
                "opportunity_count": len(row["opportunities"]),
                "risk_status": status,
                "reasons": risk["reasons"],
                "stall_reasons": stall_reasons,
                "watch_reasons": watch_reasons,
            }
        )
        if status in ("bad", "warn"):
            needs_attention.append(
                {
                    "account": name,
                    "status": status,
                    "reasons": risk["reasons"],
                    "renewal_value": row["renewal_value"],
                    "next_renewal": (
                        row["next_renewal"].isoformat()
                        if row["next_renewal"] is not None
                        else None
                    ),
                }
            )
    needs_attention.sort(
        key=lambda r: (
            0 if r["status"] == "bad" else 1,
            -(r["renewal_value"] or 0),
            r["account"] or "",
        )
    )
    accounts.sort(
        key=lambda r: (
            r["renewal_value"] is None,
            -(r["renewal_value"] or 0),
            r["account"] or "",
        )
    )
    if not high_risk_known:
        high_risk_value = 0
    return {
        "kpis": {
            "total_renewal_value": total_renewal,
            "high_risk_value": high_risk_value,
            "renewals_next_90d": {
                "count": renewals_90_count,
                "value": renewals_90_value,
            },
            "expansion_pipeline": expansion_pipeline,
        },
        "needs_attention": needs_attention,
        "accounts": accounts,
        "gaps": _dedup_gaps(gaps),
        "generated_at": datetime.now(timezone.utc).isoformat(
            timespec="seconds"
        ),
        "renewal_types": renewal_types,
    }


def effort_view(
    registry: ToolRegistry, config: Config, today: date | None = None
) -> dict:
    """Effort & Time: one sortable row per account. Renewal value
    and next renewal from the book query; Gong time in minutes over
    90 days; Salesforce events in 90 days; calls booked and next
    call from the calendar (30-day window, declined recurring
    instances excluded by filter_booked_calls). Missing values are
    None, never invented."""
    today = today or date.today()
    renewal_types = _renewal_types(config)
    gaps: list[str] = []
    if getattr(registry, "crm", "salesforce") != "salesforce":
        gaps.append(
            "Registry CRM is %r, not Salesforce: the book query is "
            "Salesforce-only." % registry.crm
        )
    opps, load_gaps = _load_book_opps(registry)
    gaps.extend(load_gaps)
    book = _account_book(opps, renewal_types)
    rows: list[dict] = []
    for name in sorted(book, key=lambda n: (n is None, n or "")):
        row = book[name]
        signals, sig_gaps = _gather_account(registry, name or "", today)
        gaps.extend(sig_gaps)
        rows.append(
            {
                "account": name,
                "renewal_value": row["renewal_value"],
                "next_renewal": (
                    row["next_renewal"].isoformat()
                    if row["next_renewal"] is not None
                    else None
                ),
                "gong_minutes": signals["gong_minutes"],
                "gong_calls": signals["gong_calls"],
                "sf_events_90d": signals["sf_events"],
                "calls_booked": len(signals["booked_calls"]),
                "next_call": signals["next_call"],
            }
        )
    rows.sort(
        key=lambda r: (
            r["renewal_value"] is None,
            -(r["renewal_value"] or 0),
            r["account"] or "",
        )
    )
    return {
        "rows": rows,
        "gaps": _dedup_gaps(gaps),
        "generated_at": datetime.now(timezone.utc).isoformat(
            timespec="seconds"
        ),
        "windows": {
            "gong_days": _GONG_WINDOW_DAYS,
            "activity_days": _ACTIVITY_WINDOW_DAYS,
            "calendar_days": _CALENDAR_WINDOW_DAYS,
        },
    }


def _load_template() -> str:
    with open(_TEMPLATE_PATH, "r", encoding="utf-8") as f:
        return f.read()


# Hosts the dashboard may be reached at: the loopback interface in
# all its spellings, plus "testserver", the FastAPI test client's
# default host. "testserver" is never a real browser host, so it
# cannot be used to reach a real server; it is here so the test
# suite can use the test client without forging headers. Anything
# else is a foreign host and is rejected by the middleware below.
_LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "testserver"})

# The header the page's JS sends the per-launch token in.
_TOKEN_HEADER = "x-belay-token"


def _hostname_of(host: str | None) -> str | None:
    """The hostname part of a Host header or an Origin's netloc,
    with the port stripped. IPv6 loopback arrives as [::1] or
    [::1]:8000; a plain hostname arrives with or without :port."""
    if not host:
        return None
    host = host.strip()
    if host.startswith("["):
        end = host.find("]")
        return host[1:end] if end != -1 else None
    return host.rsplit(":", 1)[0] if ":" in host else host


def create_app(
    config: Config | None = None,
    queue: ApprovalQueue | None = None,
    memory: AccountMemory | None = None,
    schedules: ScheduleStore | None = None,
    escalations: EscalationStore | None = None,
    mcp_servers: MCPServerStore | None = None,
    wizard: OllamaSetup | None = None,
    registry: ToolRegistry | None = None,
) -> FastAPI:
    """Build the dashboard app. Defaults read the live config and stores.

    Stores passed in are used as-is (tests inject temp-backed ones);
    the rest are built from the config paths and re-read from disk on
    every request, so changes made from the CLI show up without a
    restart. `wizard` is the Ollama setup for the first-run wizard;
    tests inject one with a fake installer, the live app uses the
    real commands. `registry` is the tool registry the Help tab and
    the portfolio views read from; tests inject one with stub tools,
    the live app builds it from the config (same builder the CLI
    uses)."""
    cfg = config or Config.from_env()
    wiz = wizard or OllamaSetup(cfg)
    app = FastAPI(title="Belay dashboard", version=__version__)

    # Per-launch request token (v0.18.7): a random secret, held in
    # memory only, never persisted and never shown to the user. The
    # index endpoint injects it into the served page, and the page's
    # JS sends it back on every state-changing request. A foreign
    # page cannot read the token (same-origin policy), so it cannot
    # forge a request even though it can reach the loopback server.
    token = secrets.token_urlsafe(32)
    app.state.csrf_token = token

    @app.middleware("http")
    async def _local_only(request: Request, call_next):
        # A single choke point: every request, every endpoint, goes
        # through this. A new endpoint is protected by default; no
        # per-endpoint check to forget. Order matters: the Host and
        # Origin checks run first, so a foreign request is rejected
        # before it ever reaches the token check.
        host = _hostname_of(request.headers.get("host"))
        if host is not None and host.lower() not in _LOCAL_HOSTS:
            return JSONResponse(
                {"detail": "Foreign host rejected"}, status_code=403
            )
        origin = request.headers.get("origin")
        if origin:
            origin_host = _hostname_of(urlparse(origin).netloc)
            if (
                origin_host is None
                or origin_host.lower() not in _LOCAL_HOSTS
            ):
                return JSONResponse(
                    {"detail": "Cross-origin request rejected"},
                    status_code=403,
                )
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            if request.headers.get(_TOKEN_HEADER) != token:
                return JSONResponse(
                    {"detail": "Missing or invalid request token"},
                    status_code=403,
                )
        return await call_next(request)

    def get_queue() -> ApprovalQueue:
        # Re-read the file on every request so drafts queued by the CLI
        # show up without restarting the server. The memory store is
        # attached so dashboard decisions are recorded as memory too,
        # and the escalation store so approving an escalation-manager
        # draft moves its records to escalated here as well.
        return queue or ApprovalQueue(
            cfg.approvals_file,
            memory=AccountMemory(cfg.memory_file),
            escalations=EscalationStore(cfg.escalations_file),
            audit=AuditLog(cfg.audit_file),
            audit_actor="dashboard",
        )

    def get_memory() -> AccountMemory:
        return memory or AccountMemory(cfg.memory_file)

    def get_schedules() -> ScheduleStore:
        return schedules or ScheduleStore(cfg.schedules_file)

    def get_escalations() -> EscalationStore:
        return escalations or EscalationStore(cfg.escalations_file)

    def get_mcp_servers() -> MCPServerStore:
        return mcp_servers or MCPServerStore(cfg.mcp_servers_file)

    def get_registry() -> ToolRegistry:
        # Built on demand, not at app creation: building the
        # registry loads the configured external MCP servers, and
        # the state endpoint must stay fast. Tests inject one.
        if registry is not None:
            return registry
        from harness.run import build_registry

        return build_registry(cfg)

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        # The per-launch token is injected here, replacing the
        # placeholder in the template, so the page's JS can send it
        # back. The placeholder is replaced, never shown to the user.
        return _load_template().replace("__BELAY_TOKEN__", token)

    @app.get("/help", response_class=HTMLResponse)
    def help_page() -> str:
        # Standalone Help page (v0.20.5): the markdown rendered to
        # HTML server-side, with the Agents and Connectors reference
        # lists rendered from the registries at request time.
        return _render_help_page(help_sections(get_registry()))

    @app.get("/api/help")
    def get_help() -> JSONResponse:
        # Structured help for the dashboard Help tab and the
        # first-run tour: sections, tour steps from the Tutorial
        # section of the same source, and the live agent/connector
        # reference. One source feeds tab and tour, so they cannot
        # drift apart.
        reg = get_registry()
        sections = _load_help_sections()
        ref = help_reference(reg)
        return JSONResponse(
            {
                "sections": help_sections(reg),
                "tour": _tour_steps(sections),
                "agents": ref["agents"],
                "connectors": ref["connectors"],
            }
        )

    @app.get("/api/portfolio")
    def get_portfolio() -> JSONResponse:
        # Portfolio KPIs + Needs Attention (v0.20.5), computed live
        # from the connectors on demand, not on the 30-second state
        # poll: the gather is a book-wide set of tool calls, and the
        # state endpoint must stay fast.
        try:
            return JSONResponse(portfolio_view(get_registry(), cfg))
        except Exception as exc:  # noqa: BLE001 - reported, never a stack trace
            raise HTTPException(status_code=500, detail=str(exc))

    @app.get("/api/effort")
    def get_effort() -> JSONResponse:
        # Effort & Time table (v0.20.5), computed live like the
        # portfolio view above.
        try:
            return JSONResponse(effort_view(get_registry(), cfg))
        except Exception as exc:  # noqa: BLE001 - reported, never a stack trace
            raise HTTPException(status_code=500, detail=str(exc))

    @app.get("/belay-icon.png")
    def icon() -> FileResponse:
        # The app icon: favicon and header image. Served from the
        # bundled asset, so it works from source and from the
        # packaged app.
        path = bundled_icon_path()
        if not path.exists():
            raise HTTPException(status_code=404, detail="Icon not found")
        return FileResponse(path, media_type="image/png")

    @app.get("/api/state")
    def state() -> JSONResponse:
        return JSONResponse(
            build_state(
                get_queue(),
                cfg,
                memory=get_memory(),
                schedules=get_schedules(),
                escalations=get_escalations(),
                mcp_servers=get_mcp_servers(),
            )
        )

    @app.get("/api/llm-status")
    def get_llm_status() -> JSONResponse:
        # Header LLM ready indicator (v0.20.10): a light probe of
        # the configured model, polled by the page. Ollama gets a
        # models-list check (the wizard status code path), a
        # hosted provider reads configured, stub mode reads stub.
        # No generation call is ever made here.
        return JSONResponse(llm_readiness(cfg))

    @app.get("/api/setup")
    def get_setup() -> JSONResponse:
        # Settings view (v1.16.0): the LLM choice and connector
        # credentials, with secrets masked. The config is re-read
        # from .env on every call, so a save shows up immediately.
        from harness.setup import _reload_config, setup_state

        return JSONResponse(setup_state(_reload_config(cfg)))

    @app.post("/api/setup/llm")
    def set_setup_llm(body: dict) -> JSONResponse:
        # Apply an LLM choice from Settings: validate, write .env,
        # verify where a check exists. A bad provider or a missing
        # key is a 400, never a silent no-op. A token_budget in the
        # body is the per-job token limit for hosted providers; it is
        # validated before anything is written, so a bad value is a
        # 400 with no partial save. Absent means leave the limit
        # unchanged.
        from harness.setup import (
            _reload_config,
            apply_llm_choice,
            apply_token_budget,
            parse_token_budget,
        )

        try:
            limit = None
            if body.get("token_budget") is not None:
                limit = parse_token_budget(body.get("token_budget"))
            result = apply_llm_choice(
                _reload_config(cfg),
                str(body.get("provider", "") or ""),
                api_key=body.get("api_key"),
                base_url=body.get("base_url"),
                model=body.get("model"),
            )
            if limit is not None:
                result.update(
                    apply_token_budget(_reload_config(cfg), limit)
                )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        # Keep the long-lived config in step with the save, so the
        # header indicator and the ask/prompt paths use the new
        # model without a dashboard restart.
        fresh = _reload_config(cfg)
        cfg.llm_base_url = fresh.llm_base_url
        cfg.llm_api_key = fresh.llm_api_key
        cfg.llm_model = fresh.llm_model
        cfg.token_budget_per_job = fresh.token_budget_per_job
        return JSONResponse(result)

    @app.post("/api/setup/router")
    def set_setup_router(body: dict) -> JSONResponse:
        # Apply the router confidence-floor preset from Settings
        # (Ask less / Balanced / Ask more): validate, write .env,
        # and update the live config so the next prompt/ask uses
        # it without a restart. The raw thresholds never reach
        # the page; only the preset name does.
        from harness.setup import _reload_config, apply_router_preset

        try:
            result = apply_router_preset(
                _reload_config(cfg), body.get("ask_preset")
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        cfg.router_ask_preset = result["ask_preset"]
        return JSONResponse(result)

    @app.post("/api/setup/connectors")
    def set_setup_connectors(body: dict) -> JSONResponse:
        # Apply connector credentials from Settings: only known
        # fields are accepted, blanks leave keys unchanged, and
        # secrets go to .env, never back in the response.
        from harness.setup import _reload_config, apply_connector_values

        values = body.get("values") or {}
        if not isinstance(values, dict):
            raise HTTPException(
                status_code=400, detail="values must be an object"
            )
        try:
            result = apply_connector_values(_reload_config(cfg), values)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return JSONResponse(result)

    @app.get("/api/setup/ollama")
    def ollama_status() -> JSONResponse:
        # First-run wizard, step 1: is Ollama up, is the CLI there,
        # is the model pulled, and what install can the wizard
        # offer. Read-only: nothing installs or starts here, so the
        # wizard can poll it freely.
        return JSONResponse(wiz.status())

    @app.post("/api/setup/ollama/install")
    def ollama_install() -> JSONResponse:
        # Start the Ollama install as a background job: a package
        # download plus setup takes minutes, too long for an HTTP
        # request. The job id comes back at once; the wizard polls
        # the job endpoint. A second start while one runs returns
        # the running job instead of a second install.
        try:
            job = wiz.start_install()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return JSONResponse(job.to_dict())

    @app.post("/api/setup/ollama/pull")
    def ollama_pull(body: dict | None = None) -> JSONResponse:
        # Pull the model as a background job: 4.9 GB for the
        # default, too long for an HTTP request. Needs Ollama up
        # first; the wizard offers it after a successful install.
        model = ((body or {}).get("model") or "").strip() or None
        try:
            job = wiz.start_pull(model)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return JSONResponse(job.to_dict())

    @app.post("/api/setup/ollama/serve")
    def ollama_serve() -> JSONResponse:
        # Start `ollama serve` detached and return at once: the
        # wizard polls the status endpoint until the server answers.
        # For Ollama installed but not running, the CLI wizard's
        # start-server branch, without the terminal.
        try:
            result = wiz.start_server()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return JSONResponse(result)

    @app.get("/api/setup/ollama/jobs/{job_id}")
    def ollama_job(job_id: str) -> JSONResponse:
        job = wiz.get_job(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Unknown job")
        return JSONResponse(job.to_dict())

    @app.post("/api/prompt")
    def run_prompt_endpoint(body: dict) -> JSONResponse:
        # Prompt window (v1.15.0, result in place since v1.16.0):
        # free text in, and the result back in the same card. A draft
        # runs through the same execution path as a CLI run, so the
        # draft carries its proof checklist and the approval gate is
        # unchanged. A cross-account question is answered from the
        # queue and memory data, with no new draft. A prompt that
        # names no account comes back as a needs-account reply that
        # asks which account, with a working example: asking is not
        # refusing, and no draft is ever queued for the wrong account.
        # The page never jumps tabs on its own: the result carries a
        # link to the Queue item, and the user follows it.
        text = str(body.get("text", "") or "").strip()
        if not text:
            raise HTTPException(status_code=400, detail="Prompt needs some text")
        try:
            result = run_prompt(
                cfg,
                text,
                queue=get_queue(),
                memory=get_memory(),
                schedules=get_schedules(),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except NotImplementedError as exc:
            raise HTTPException(status_code=500, detail=str(exc))
        if result["kind"] == "draft":
            return JSONResponse(
                {
                    "kind": "draft",
                    "item": _queue_item_dict(result["item"]),
                    "agent": result["agent"],
                    "display_name": result["display_name"],
                    "route": result["route"],
                    "account": result["account"],
                }
            )
        if result["kind"] == "answer":
            return JSONResponse(
                {
                    "kind": "answer",
                    "answer": result["answer"],
                    "accounts": result["accounts"],
                    "item_ids": result["item_ids"],
                }
            )
        if result["kind"] == "needs_clarification":
            return JSONResponse(
                {
                    "kind": "needs_clarification",
                    "message": result["message"],
                    "candidates": result.get("candidates", []),
                    "account": result.get("account", ""),
                }
            )
        return JSONResponse(
            {
                "kind": "needs_account",
                "message": result["message"],
                "known_accounts": result.get("known_accounts", []),
                "candidates": result.get("candidates", []),
                "example": result["example"],
            }
        )

    @app.post("/api/ask")
    def ask_endpoint(body: dict) -> JSONResponse:
        # Ask Belay (v0.20.5): Q&A over the gathered records, with
        # sources, instead of a draft. Nothing is queued and nothing
        # is sent. `squad` runs the same question through N=3 local
        # models with a deterministic majority vote (harness/squad.py);
        # without it, the single configured model answers. A work
        # request comes back as kind "work" with the draft job it
        # would become, never queued.
        from .ask import ask
        from .llm import get_llm, wrap_llm
        from .summarizer import TokenBudget

        text = str(body.get("text", "") or "").strip()
        if not text:
            raise HTTPException(status_code=400, detail="Ask needs a question")
        squad = bool(body.get("squad", False))
        account = str(body.get("account", "") or "").strip()
        job: dict = {
            "text": text,
            "memory_file": cfg.memory_file,
            # Implicit work signals queue a pending draft (v0.20.7).
            "approvals_file": cfg.approvals_file,
            # The saved routing preset: a tied work request asks a
            # clarifying question under Balanced (v0.20.10).
            "router_ask_preset": getattr(
                cfg, "router_ask_preset", None
            ),
        }
        if account:
            job["account"] = account
        kind, result = ask(
            text,
            get_registry(),
            wrap_llm(get_llm(cfg), config=cfg, agent="ask"),
            TokenBudget(cfg.effective_token_budget),
            job,
            squad=squad,
        )
        if kind == "question":
            return JSONResponse(
                {
                    "kind": "answer",
                    "text": result.text,
                    "sources": result.sources,
                    "links": result.links,
                    "citations": getattr(result, "citations", []) or [],
                    "citation_check": getattr(
                        result, "citation_check", None
                    ),
                    "agent": result.agent,
                    "confidence": result.confidence,
                    "squad": squad,
                }
            )
        if getattr(result, "needs_clarification", False):
            return JSONResponse(
                {
                    "kind": "needs_clarification",
                    "message": result.clarification or result.reason,
                    "candidates": getattr(result, "candidates", []),
                    "job": result.job,
                    "confidence": getattr(result, "confidence", "low"),
                    "signals": getattr(result, "signals", []),
                    "queued_item_id": None,
                }
            )
        return JSONResponse(
            {
                "kind": "work",
                "reason": result.reason,
                "job": result.job,
                "confidence": getattr(result, "confidence", "high"),
                "signals": getattr(result, "signals", []),
                "queued_item_id": getattr(result, "queued_item_id", None),
            }
        )

    @app.post("/api/sweep")
    def run_sweep_endpoint() -> JSONResponse:
        # Risk sweep (v0.18.2): run risk-watcher's signal logic
        # across the whole book, rank it, and store it for the
        # Overview page. Runs on demand, not on every state call:
        # the state endpoint only reads the stored result, so the
        # 30-second poll stays fast. The sweep itself takes as long
        # as the book takes to gather (nine calls per account); a
        # book of ten stub accounts is seconds, a live book longer.
        # The result is stored before it is returned, so a refresh
        # right after shows the same sweep.
        from harness.run import build_registry

        try:
            result = run_sweep(build_registry(cfg), cfg)
        except Exception as exc:  # noqa: BLE001 - reported, never a stack trace
            raise HTTPException(status_code=500, detail=str(exc))
        SweepStore(cfg.sweep_file).save(result)
        # Phase B: high-severity sweep rows become risk
        # notifications, deduped in the store so a daily sweep
        # refreshes instead of stacking.
        result["notifications"] = notify_from_sweep(
            NotificationStore(cfg.notifications_file), result
        )
        return JSONResponse(result)

    @app.post("/api/approvals/{item_id}/approve")
    def approve(item_id: str) -> JSONResponse:
        q = get_queue()
        try:
            item = q.approve(item_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="Unknown approval item")
        if item.writes:
            # Approval-gated execution (v1.3.0): the dashboard approves
            # through the same executor as the CLI, so a write draft
            # approved here applies exactly as one approved in the CLI
            # would. Lazy import: run.py imports the dashboard lazily,
            # so the dashboard must not import it at module load.
            from harness.run import build_registry
            from harness.writeback import execute_writes

            execute_writes(q, build_registry(cfg), item)
        return JSONResponse(item.to_dict())

    @app.post("/api/approvals/{item_id}/reject")
    def reject(item_id: str) -> JSONResponse:
        try:
            item = get_queue().reject(item_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="Unknown approval item")
        return JSONResponse(item.to_dict())

    @app.post("/api/approvals/{item_id}/edit")
    def edit(item_id: str, body: dict) -> JSONResponse:
        # The edit is recorded as memory with the correction itself,
        # through the same ApprovalQueue.edit the CLI uses, so the next
        # run for the account learns what the human changed. Status
        # becomes edited: it still needs a final approve before use.
        new_draft = str(body.get("draft", "") or "").strip()
        if not new_draft:
            raise HTTPException(
                status_code=400, detail="Edit needs a non-empty draft"
            )
        try:
            item = get_queue().edit(item_id, new_draft)
        except KeyError:
            raise HTTPException(status_code=404, detail="Unknown approval item")
        return JSONResponse(item.to_dict())

    @app.post("/api/memory/{account}/clear")
    def clear_memory(account: str) -> JSONResponse:
        removed = get_memory().clear(account)
        return JSONResponse({"account": account, "removed": removed})

    @app.post("/api/schedules")
    def add_schedule(body: dict) -> JSONResponse:
        try:
            schedule = get_schedules().add(
                body, valid_agents=set(AGENTS)
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return JSONResponse(schedule.to_dict())

    @app.delete("/api/schedules/{schedule_id}")
    def remove_schedule(schedule_id: str) -> JSONResponse:
        if not get_schedules().remove(schedule_id):
            raise HTTPException(status_code=404, detail="Unknown schedule")
        return JSONResponse({"removed": schedule_id})

    @app.post("/api/escalations/{record_id}/resolve")
    def resolve_escalation(
        record_id: str, body: dict | None = None
    ) -> JSONResponse:
        store = get_escalations()
        if store.get(record_id) is None:
            raise HTTPException(status_code=404, detail="Unknown escalation")
        note = (body or {}).get("note") or None
        if not store.resolve(record_id, note=note):
            raise HTTPException(
                status_code=400,
                detail="Escalation %s is already resolved" % record_id,
            )
        return JSONResponse(store.get(record_id).to_dict())


    @app.get("/api/search")
    def search_endpoint(
        q: str = "", kind: str = "all", agent: str | None = None,
        account: str | None = None, status: str | None = None,
        limit: int = 25, mode: str = "keyword",
    ) -> JSONResponse:
        # Live-store search (Phase B keyword; Phase C bm25/hybrid
        # ranked modes, embeddings only when BELAY_EMBED_MODEL is
        # set, BM25 degrade otherwise and mode_used says which).
        if mode not in ("keyword", "bm25", "hybrid"):
            mode = "keyword"
        return JSONResponse(search_stores(
            get_queue(), get_memory(), q, kind=kind, agent=agent,
            account=account, status=status, limit=limit, mode=mode,
        ))

    @app.get("/api/health-timeline")
    def health_timeline_endpoint(account: str = "") -> JSONResponse:
        from .health_timeline import build_timeline

        return JSONResponse(build_timeline(
            get_queue(), get_memory(), account=account,
        ))

    @app.get("/api/renewals")
    def renewals_endpoint(months: int = 6) -> JSONResponse:
        try:
            return JSONResponse(
                renewals_view(get_registry(), cfg, months=months)
            )
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=str(exc))

    @app.post("/api/notifications/{item_id}/ack")
    def ack_notification(item_id: str) -> JSONResponse:
        item = NotificationStore(cfg.notifications_file).acknowledge(item_id)
        if item is None:
            raise HTTPException(status_code=404, detail="Unknown notification")
        return JSONResponse(item)

    @app.post("/api/notifications/ack-all")
    def ack_all_notifications() -> JSONResponse:
        count = NotificationStore(cfg.notifications_file).acknowledge_all()
        return JSONResponse({"acknowledged": count})

    @app.post("/api/alerts")
    def add_alert_feed(body: dict) -> JSONResponse:
        try:
            feed = AlertFeedStore(cfg.alerts_file).add(
                str(body.get("account", "")), str(body.get("url", "")),
                str(body.get("kind", "rss")),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return JSONResponse(feed)

    @app.delete("/api/alerts/{feed_id}")
    def remove_alert_feed(feed_id: str) -> JSONResponse:
        if not AlertFeedStore(cfg.alerts_file).remove(feed_id):
            raise HTTPException(status_code=404, detail="Unknown alert feed")
        return JSONResponse({"removed": feed_id})

    @app.post("/api/alerts/check")
    def check_alerts_endpoint() -> JSONResponse:
        # Fetch each configured free feed once; new items become
        # deduped engagement notifications. On demand only.
        return JSONResponse(check_alert_feeds(
            AlertFeedStore(cfg.alerts_file),
            NotificationStore(cfg.notifications_file),
        ))

    @app.get("/api/approvals/{item_id}/qbr.pdf")
    def qbr_pdf_endpoint(item_id: str) -> Response:
        # One-click QBR PDF (Phase B). The gate lives in
        # export_qbr_pdf: approved qbr-builder drafts only, audit
        # entry appended before the bytes come back. A refusal is
        # a 409 with the reason, nothing written.
        item = get_queue().get(item_id)
        if item is None:
            raise HTTPException(status_code=404, detail="Unknown approval item")
        try:
            pdf = export_qbr_pdf(
                item, get_registry(), AuditLog(cfg.audit_file),
                actor="dashboard",
            )
        except QBRExportRefused as exc:
            raise HTTPException(status_code=409, detail=str(exc))
        return Response(
            content=pdf, media_type="application/pdf",
            headers={
                "Content-Disposition":
                    'attachment; filename="%s"' % qbr_filename(item)
            },
        )

    @app.post("/api/demo/seed")
    def seed_demo_endpoint() -> JSONResponse:
        # Fill the stores with demo data from the dashboard banner
        # (v1.12.0): same seed the CLI runs, never over real data.
        # A refusal is a 409: the stores already hold real records.
        # Non-interactive: no model pull offer, stub fallback when
        # Ollama is not reachable, said plainly in the report.
        report = seed_demo(cfg, confirm=False, interactive=False)
        if report["status"] == "refused":
            raise HTTPException(
                status_code=409,
                detail="Stores already hold real data: %s"
                % ", ".join(
                    "%s: %d" % kv
                    for kv in sorted(report.get("real", {}).items())
                ),
            )
        return JSONResponse(report)

    @app.post("/api/mcp-servers")
    def add_mcp_server(body: dict) -> JSONResponse:
        try:
            server = get_mcp_servers().add(body)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return JSONResponse(server.to_dict())

    @app.delete("/api/mcp-servers/{name}")
    def remove_mcp_server(name: str) -> JSONResponse:
        if not get_mcp_servers().remove(name):
            raise HTTPException(status_code=404, detail="Unknown MCP server")
        return JSONResponse({"removed": name})

    @app.get("/api/mcp-servers/{name}/tools")
    def probe_mcp_server(name: str) -> JSONResponse:
        # Connect on demand, in a worker thread with a bound, so a
        # dead server cannot hang the dashboard. A server that fails
        # to connect is reported, never fatal.
        server = get_mcp_servers().get(name)
        if server is None:
            raise HTTPException(status_code=404, detail="Unknown MCP server")
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(
                MCPClient(server).list_tools_sync
            )
            try:
                tools = future.result(timeout=15)
            except TimeoutError:
                return JSONResponse(
                    {
                        "name": name,
                        "status": "unreachable",
                        "error": "probe timed out after 15s",
                    }
                )
            except Exception as exc:  # noqa: BLE001 - reported, never fatal
                return JSONResponse(
                    {
                        "name": name,
                        "status": "unreachable",
                        "error": str(exc),
                    }
                )
        return JSONResponse(
            {"name": name, "status": "ok", "tools": tools}
        )

    return app


def main(argv: list[str] | None = None) -> int:
    """Serve the dashboard on localhost. `python -m harness.dashboard`."""
    import argparse

    import uvicorn

    parser = argparse.ArgumentParser(
        prog="belay-dashboard",
        description="Serve the Belay dashboard on localhost.",
    )
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args(argv)
    config = Config.from_env()
    print(
        "Belay dashboard v%s on http://%s:%d"
        % (__version__, args.host, args.port)
    )
    print("Reading queue: %s" % os.path.abspath(config.approvals_file))
    uvicorn.run(
        create_app(config),
        host=args.host,
        port=args.port,
        log_level="warning",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
