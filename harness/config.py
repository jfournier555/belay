"""Configuration for the CS agent harness.

All configuration comes from environment variables. No secrets are stored in
code. If a credential is missing, the affected connector falls back to stub
mode (realistic sample data, no API call) instead of failing, so the harness
can be demoed and tested without any accounts.

Environment variables:
    HARNESS_LLM_BASE_URL   Base URL for an OpenAI-compatible chat API.
                           Default: http://localhost:11434/v1 (Ollama,
                           local, no key). Point it at a hosted
                           provider to use that provider instead.
    HARNESS_LLM_API_KEY    API key for a hosted LLM provider. If unset
                           and Ollama is not reachable, the stub LLM
                           is used.
    HARNESS_LLM_MODEL      Model for agent drafts. Default: llama3.1:8b
                           (Ollama). Each hosted provider has its own
                           sensible default, set by the setup wizard.
    HARNESS_ROUTER_MODEL   Model for the router (small/cheap). Default: same
                           as HARNESS_LLM_MODEL.
    HARNESS_STUB           Set to "1" to force stub mode for all connectors,
                           even if credentials are present.
    SALESFORCE_INSTANCE_URL  e.g. https://mycompany.my.salesforce.com
    SALESFORCE_ACCESS_TOKEN  OAuth access token for the Salesforce REST API.
    SLACK_BOT_TOKEN          Slack bot token (xoxb-...).
    GONG_ACCESS_TOKEN        Gong API access token (Bearer auth).
    GONG_API_BASE_URL        Gong API base URL. Default: https://api.gong.io/v2
                             (regional instances take the form
                             https://{region}.api.gong.io/v2).
    HUBSPOT_ACCESS_TOKEN     HubSpot private app access token (Bearer auth).
    HUBSPOT_PORTAL_ID        HubSpot portal (hub) id, for deep links to
                             records. Optional: without it the harness still
                             gathers, but builds no HubSpot links. Falls
                             back to the account-info API when unset.
    GMAIL_CLIENT_ID          Gmail OAuth client id (Desktop app type).
    GMAIL_CLIENT_SECRET      Gmail OAuth client secret.
    GMAIL_REFRESH_TOKEN      Gmail OAuth refresh token, minted once with
                             the readonly scope
                             https://www.googleapis.com/auth/gmail.readonly.
                             The connector exchanges it for an access token
                             on every call. Read-only by scope: it can
                             never send or delete mail.
    ZOOM_ACCOUNT_ID          Zoom server-to-server OAuth account id.
    ZOOM_CLIENT_ID           Zoom server-to-server OAuth client id.
    ZOOM_CLIENT_SECRET       Zoom server-to-server OAuth client secret.
                             The connector exchanges the triple for an
                             access token (grant_type=account_credentials).
                             The Zoom app needs the recording:read:admin
                             scope.
    ZENDESK_SUBDOMAIN        Zendesk subdomain, e.g. acme for
                             acme.zendesk.com.
    ZENDESK_EMAIL            Email of the Zendesk API user.
    ZENDESK_API_TOKEN        Zendesk API token. Auth is HTTP Basic with
                             username "{email}/token" and password the
                             token.
    LINEAR_API_KEY           Linear API key (Settings > API > Personal
                             API keys). Auth is the raw key in the
                             Authorization header.
    GCAL_CLIENT_ID           Google Calendar OAuth client id (Desktop app type).
    GCAL_CLIENT_SECRET       Google Calendar OAuth client secret.
    GCAL_REFRESH_TOKEN       Google Calendar OAuth refresh token, minted once with
                             the readonly scope
                             https://www.googleapis.com/auth/calendar.readonly.
                             The connector exchanges it for an access token
                             on every call. Read-only by scope: it can
                             never create, update, or delete events.
    HARNESS_APPROVALS_FILE   Path to the approval-queue JSON file.
                             Default: approvals.json (in the working dir;
                             in the packaged app, the per-OS user data
                             directory instead, v1.14.0).
    HARNESS_MEMORY_FILE      Path to the per-account memory JSON file.
                             Default: memory.json (in the working dir;
                             in the packaged app, the user data
                             directory). Memory is local only; nothing
                             in it is ever sent anywhere.
    HARNESS_SCHEDULES_FILE   Path to the schedule JSON file (v1.4.0).
                             Default: schedules.json (in the working
                             dir; in the packaged app, the user data
                             directory). One object per schedule: agent,
                             account, cadence, time, timezone.
    HARNESS_MCP_SERVERS_FILE Path to the external MCP server JSON file
                             (v1.5.0). Default: mcp-servers.json (in
                             the working dir; in the packaged app, the
                             user data directory). One object per server:
                             name, transport (stdio or sse), command
                             and args, or url. A missing file means no
                             external servers.
    HARNESS_ESCALATIONS_FILE
                             Path to the escalation-state JSON file
                             (v1.7.0). Default: escalations.json (in
                             the working dir; in the packaged app, the
                             user data directory). One record per risk
                             signal per account: open, escalated,
                             resolved.
    HARNESS_TOKEN_BUDGET     Max estimated tokens per job. Default: 8000.
                             Only applies when the LLM is a hosted
                             provider: local Ollama inference is free,
                             so no budget is enforced for it (see
                             effective_token_budget).
    HARNESS_LOADED_HOURLY_RATE
                             Loaded hourly rate in dollars, used by
                             value-finder to turn hours saved into dollars
                             (hours saved x loaded rate). Never assumed:
                             without it (and without --hourly-rate on the
                             run) time saved is reported in hours only,
                             not dollars.
    HARNESS_CSV_ACCOUNTS_FILE
                             Path to a CSV file of account records (a
                             local connector, v0.18.1). When set, and
                             neither Salesforce nor HubSpot is
                             configured, the CSV file is the CRM: the
                             agents gather account records from the
                             file instead of a live system, so the
                             harness runs without live customer
                             accounts. A missing file is a named gap,
                             not an error. See connectors/csv/README.md.
    BELAY_DATA_DIR           Override for the packaged app's user data
                             directory (v1.14.0): the state files and
                             .env live there instead of the working
                             directory. Set automatically when running
                             as a packaged binary.
    BELAY_PRIVACY_MODE       What is scrubbed from a prompt before it
                             reaches the model: strict (default;
                             secrets, emails, phones, and detectable
                             person/company names become placeholders,
                             rehydrated in the response), secrets_only
                             (only secrets), or bypass (nothing
                             scrubbed; explicit only, and every
                             bypassed completion is logged). An
                             unrecognized value is strict with a
                             warning. See harness/privacy.py for the
                             honest limits of the scrubbing.
    BELAY_PRIVACY_MODE_<AGENT>
                             Per-agent privacy override, e.g.
                             BELAY_PRIVACY_MODE_RENEWAL_DESK=secrets_only
                             (agent name uppercased, dashes become
                             underscores). Wins over BELAY_PRIVACY_MODE
                             for that agent; an invalid value is
                             strict for that agent, never a fall-
                             through to a weaker global mode.
    BELAY_USAGE_FILE         Path to the token-ledger JSON-lines file
                             (one record per completion: agent, model,
                             route, tokens in/out, measured vs
                             estimated). Default: usage.json with the
                             other stores. HARNESS_USAGE_FILE is
                             accepted as an alias.
    BELAY_NOTIFICATIONS_FILE
                             Path to the risk-notification JSON file
                             (v0.20.11 Phase B). Default:
                             notifications.json with the other stores.
    BELAY_ALERTS_FILE        Path to the engagement-alert feed
                             config JSON file (per-account Google
                             Alerts / Talkwalker / RSS URLs, no
                             keys). Default: alerts.json.
    BELAY_EMBED_MODEL       Local embedding model for hybrid search
                             (v0.20.11 Phase C), served by the Ollama
                             endpoint. Unset means hybrid search
                             degrades to BM25 and says so. No paid
                             API is required or used by default.
    BELAY_APPROVAL_PRESET   Dynamic approval threshold preset:
                             light, balanced (default), or strict.
                             Scales review strictness with amount
                             and risk; never auto-approves, never
                             bypasses proof. An unrecognized value
                             is balanced.
    BELAY_ROUTER_ASK_PRESET  How readily the router asks a clarifying
                             question instead of guessing an agent
                             when keyword evidence is contested:
                             ask_less, balanced (default), or
                             ask_more. Set from Settings; the raw
                             thresholds behind the presets live in
                             harness/router.py and are not shown in
                             the UI. An unrecognized value is
                             balanced, never ask_less.

Book-schema mapping (v0.20.5, schema-agnostic portfolio views):
    Belay defines its own canonical Book model and each deployment
    maps its Salesforce fields into it. Standard fields are the
    default mapping; anything org-specific is an optional override
    declared here, never hardcoded. A missing value is None (shown
    as "—" by the view layer), never invented.
    HARNESS_BOOK_OWNER_FIELD
                             Salesforce field that identifies the book
                             owner on Opportunity. Default:
                             "Opportunity.OwnerId". Set it to a custom
                             lookup field name when the org tracks the
                             CSM some other way (example only, not a
                             default: "Example_Field__c").
    HARNESS_BOOK_OWNER_ID    The book owner's Salesforce user id
                             (example only, not a default:
                             "005000000000000AAA"). Required for the
                             book-wide opportunity query; without it
                             that query reports the missing config
                             instead of guessing an owner.
    HARNESS_BOOK_HEALTH_FIELD
                             Optional org health-score field (example
                             only: "Example_Score__c"). Unset means no
                             health field: the view shows "—" and
                             falls back to the generic risk model.
    HARNESS_BOOK_RISK_FIELD  Optional org risk-level field (example
                             only: "Risk_Level__c"). Unset means no
                             risk field: the generic risk model is
                             the only status.
    HARNESS_BOOK_RENEWAL_TYPES
                             Comma-separated Opportunity Type values
                             that count as renewals. Default:
                             "Renewal". An empty value means the
                             default.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from dotenv import load_dotenv

from harness.paths import (
    default_env_path,
    default_store_path,
    ensure_data_dir,
    uses_data_dir,
)
from harness.secrets import get_secret, warn_env_fallback

# The default LLM is Ollama, self-hosted and local: a new user gets
# real responses out of the box with no API key. The OpenAI defaults
# are kept for the legacy case (an API key with no explicit base URL
# is treated as an OpenAI key, the pre-1.12.0 default).
OLLAMA_BASE_URL = "http://localhost:11434/v1"
OLLAMA_API_BASE = "http://localhost:11434"
OLLAMA_DEFAULT_MODEL = "llama3.1:8b"
# Gathered-context cap for local Ollama runs, in estimated tokens
# (chars / 4, the harness heuristic). Ollama's default context window
# is 4096 tokens, and an uncapped gather can exceed it: measured Dec 5,
# 2026, a 21,865-char briefer prompt (~5,466 estimated tokens) failed
# with HTTP 400, and after the cap the same job succeeded with a
# 1,331-estimated-token prompt. The cap must also leave room for the
# response: qwen3.5 is a reasoning model, and on the failing case it
# spent the remaining context thinking and returned an empty draft
# (finish "length", no content), which is why execute_job retries an
# empty draft at half the budget. 2000 estimated tokens leaves ~2,100
# of the 4096-token window for thinking plus the draft, by the
# heuristic (v0.20.1, raised from 1500 in v0.20.4 for the memory
# reserve in Ask Belay).
LOCAL_CONTEXT_BUDGET_TOKENS = 2000
OPENAI_BASE_URL = "https://api.openai.com/v1"
OPENAI_DEFAULT_MODEL = "gpt-4o-mini"


def _parse_rate(raw: str | None) -> float | None:
    """Parse a loaded hourly rate from the environment. A missing,
    unparseable, zero, or negative rate is None: the rate is never
    assumed, and without one time saved is reported in hours only,
    not dollars."""
    if raw is None:
        return None
    try:
        rate = float(raw)
    except ValueError:
        return None
    return rate if rate > 0 else None


def _privacy_mode_from_env() -> str:
    """BELAY_PRIVACY_MODE normalized; missing or invalid is strict.
    The import is local only to keep config importable on its own;
    privacy.py imports nothing from here."""
    from harness.privacy import normalize_mode

    return normalize_mode(os.environ.get("BELAY_PRIVACY_MODE"))


def _privacy_overrides_from_env() -> dict[str, str]:
    """BELAY_PRIVACY_MODE_<AGENT> entries, keyed by agent slug and
    normalized (an invalid override is strict for that agent)."""
    from harness.privacy import env_agent_overrides, normalize_mode

    return {
        slug: normalize_mode(value)
        for slug, value in env_agent_overrides().items()
    }


def _router_ask_preset_from_env() -> str:
    """BELAY_ROUTER_ASK_PRESET normalized; missing or invalid is
    balanced. The import is local: router.py imports the agents,
    which import llm.py, which imports this module, so a top-level
    import would be circular (same pattern as the privacy mode)."""
    from harness.router import normalize_ask_preset

    return normalize_ask_preset(os.environ.get("BELAY_ROUTER_ASK_PRESET"))


def _parse_renewal_types(raw: str | None) -> list[str]:
    """Parse HARNESS_BOOK_RENEWAL_TYPES: comma-separated Opportunity
    Type values that count as renewals. Blanks are stripped; an
    empty or missing value means the default ["Renewal"]."""
    if raw is None:
        return ["Renewal"]
    values = [v.strip() for v in raw.split(",") if v.strip()]
    return values or ["Renewal"]


@dataclass
class Config:
    """Harness configuration, loaded from the environment."""

    llm_base_url: str = OLLAMA_BASE_URL
    llm_api_key: str | None = None
    llm_model: str = OLLAMA_DEFAULT_MODEL
    router_model: str | None = None
    stub_mode: bool = False
    salesforce_instance_url: str | None = None
    salesforce_access_token: str | None = None
    slack_bot_token: str | None = None
    gong_access_token: str | None = None
    gong_api_base_url: str = "https://api.gong.io/v2"
    hubspot_access_token: str | None = None
    hubspot_portal_id: str | None = None
    gmail_client_id: str | None = None
    gmail_client_secret: str | None = None
    gmail_refresh_token: str | None = None
    zoom_account_id: str | None = None
    zoom_client_id: str | None = None
    zoom_client_secret: str | None = None
    zendesk_subdomain: str | None = None
    zendesk_email: str | None = None
    zendesk_api_token: str | None = None
    linear_api_key: str | None = None
    gcal_client_id: str | None = None
    gcal_client_secret: str | None = None
    gcal_refresh_token: str | None = None
    approvals_file: str = "approvals.json"
    memory_file: str = "memory.json"
    schedules_file: str = "schedules.json"
    mcp_servers_file: str = "mcp-servers.json"
    escalations_file: str = "escalations.json"
    sweep_file: str = "sweep.json"
    audit_file: str = "audit.jsonl"
    # Risk notifications + engagement alerts (v0.20.11 Phase B).
    notifications_file: str = "notifications.json"
    alerts_file: str = "alerts.json"
    token_budget_per_job: int = 8000
    loaded_hourly_rate: float | None = None
    csv_accounts_file: str | None = None
    env_path: str = ".env"
    # Book-schema mapping (v0.20.5): which Salesforce fields feed the
    # canonical Book model. Standard fields are the defaults; custom
    # fields are optional overrides declared here, never hardcoded.
    # Custom values appear only in the module docstring as
    # examples, never as defaults.
    book_owner_field: str = "Opportunity.OwnerId"
    book_owner_id: str | None = None
    health_field: str | None = None
    risk_field: str | None = None
    renewal_type_values: list[str] = field(default_factory=lambda: ["Renewal"])
    # Privacy switch (harness/privacy.py): strict by default. The
    # per-agent dict is keyed by agent slug (RENEWAL_DESK) when it
    # comes from the environment; a programmatic dict may key by
    # agent name instead. Values are normalized at resolve time, so
    # an invalid entry is strict, never weaker.
    privacy_mode: str = "strict"
    privacy_mode_by_agent: dict[str, str] = field(default_factory=dict)
    # Token ledger file (harness/usage_logger.py).
    usage_file: str = "usage.json"
    # Router confidence-floor preset (harness/router.py):
    # ask_less | balanced | ask_more, normalized at load and at
    # route time, so an invalid value is balanced.
    router_ask_preset: str = "balanced"

    @classmethod
    def from_env(cls) -> "Config":
        """Build a Config from environment variables.

        A .env file in the working directory (or above it) is loaded
        first, so values written there take effect without exporting
        anything. Real environment variables always win: load_dotenv
        never overrides one that is already set.

        In the packaged app (v1.14.0), or when BELAY_DATA_DIR is set,
        the state files and .env live in the per-OS user data
        directory instead of the working directory, and the data
        directory is created here, so the stores never fail on a
        missing parent. The data-dir .env loads first, so it wins
        over a stray .env in the launch directory; the working-dir
        search still runs after it, for values the data-dir .env
        does not set."""
        if uses_data_dir():
            ensure_data_dir()
            load_dotenv(default_env_path())
        load_dotenv()
        config = cls(
            llm_base_url=os.environ.get(
                "HARNESS_LLM_BASE_URL", OLLAMA_BASE_URL
            ),
            llm_api_key=get_secret("HARNESS_LLM_API_KEY", warn=False) or None,
            llm_model=os.environ.get("HARNESS_LLM_MODEL", OLLAMA_DEFAULT_MODEL),
            router_model=os.environ.get("HARNESS_ROUTER_MODEL") or None,
            stub_mode=os.environ.get("HARNESS_STUB", "") == "1",
            salesforce_instance_url=os.environ.get("SALESFORCE_INSTANCE_URL")
            or None,
            salesforce_access_token=get_secret("SALESFORCE_ACCESS_TOKEN", warn=False)
            or None,
            slack_bot_token=get_secret("SLACK_BOT_TOKEN", warn=False) or None,
            gong_access_token=get_secret("GONG_ACCESS_TOKEN", warn=False) or None,
            gong_api_base_url=os.environ.get(
                "GONG_API_BASE_URL", "https://api.gong.io/v2"
            ),
            hubspot_access_token=get_secret("HUBSPOT_ACCESS_TOKEN", warn=False)
            or None,
            hubspot_portal_id=os.environ.get("HUBSPOT_PORTAL_ID") or None,
            gmail_client_id=get_secret("GMAIL_CLIENT_ID", warn=False) or None,
            gmail_client_secret=get_secret("GMAIL_CLIENT_SECRET", warn=False)
            or None,
            gmail_refresh_token=get_secret("GMAIL_REFRESH_TOKEN", warn=False)
            or None,
            zoom_account_id=get_secret("ZOOM_ACCOUNT_ID", warn=False) or None,
            zoom_client_id=get_secret("ZOOM_CLIENT_ID", warn=False) or None,
            zoom_client_secret=get_secret("ZOOM_CLIENT_SECRET", warn=False) or None,
            zendesk_subdomain=os.environ.get("ZENDESK_SUBDOMAIN") or None,
            zendesk_email=os.environ.get("ZENDESK_EMAIL") or None,
            zendesk_api_token=get_secret("ZENDESK_API_TOKEN", warn=False) or None,
            linear_api_key=get_secret("LINEAR_API_KEY", warn=False) or None,
            gcal_client_id=get_secret("GCAL_CLIENT_ID", warn=False) or None,
            gcal_client_secret=get_secret("GCAL_CLIENT_SECRET", warn=False)
            or None,
            gcal_refresh_token=get_secret("GCAL_REFRESH_TOKEN", warn=False)
            or None,
            approvals_file=os.environ.get(
                "HARNESS_APPROVALS_FILE", default_store_path("approvals.json")
            ),
            memory_file=os.environ.get(
                "HARNESS_MEMORY_FILE", default_store_path("memory.json")
            ),
            schedules_file=os.environ.get(
                "HARNESS_SCHEDULES_FILE", default_store_path("schedules.json")
            ),
            mcp_servers_file=os.environ.get(
                "HARNESS_MCP_SERVERS_FILE", default_store_path("mcp-servers.json")
            ),
            escalations_file=os.environ.get(
                "HARNESS_ESCALATIONS_FILE", default_store_path("escalations.json")
            ),
            sweep_file=os.environ.get(
                "HARNESS_SWEEP_FILE", default_store_path("sweep.json")
            ),
            audit_file=os.environ.get(
                "HARNESS_AUDIT_FILE", default_store_path("audit.jsonl")
            ),
            notifications_file=os.environ.get(
                "BELAY_NOTIFICATIONS_FILE",
                default_store_path("notifications.json"),
            ),
            alerts_file=os.environ.get(
                "BELAY_ALERTS_FILE", default_store_path("alerts.json")
            ),
            token_budget_per_job=int(
                os.environ.get("HARNESS_TOKEN_BUDGET", "8000")
            ),
            loaded_hourly_rate=_parse_rate(
                os.environ.get("HARNESS_LOADED_HOURLY_RATE")
            ),
            csv_accounts_file=os.environ.get("HARNESS_CSV_ACCOUNTS_FILE")
            or None,
            env_path=default_env_path(),
            book_owner_field=os.environ.get(
                "HARNESS_BOOK_OWNER_FIELD", "Opportunity.OwnerId"
            ),
            book_owner_id=os.environ.get("HARNESS_BOOK_OWNER_ID") or None,
            health_field=os.environ.get("HARNESS_BOOK_HEALTH_FIELD") or None,
            risk_field=os.environ.get("HARNESS_BOOK_RISK_FIELD") or None,
            renewal_type_values=_parse_renewal_types(
                os.environ.get("HARNESS_BOOK_RENEWAL_TYPES")
            ),
            privacy_mode=_privacy_mode_from_env(),
            privacy_mode_by_agent=_privacy_overrides_from_env(),
            usage_file=(
                os.environ.get("BELAY_USAGE_FILE")
                or os.environ.get("HARNESS_USAGE_FILE")
                or default_store_path("usage.json")
            ),
            router_ask_preset=_router_ask_preset_from_env(),
        )
        warn_env_fallback()
        return config

    def privacy_mode_for(self, agent: str | None = None) -> str:
        """The privacy mode in effect for an agent: its per-agent
        override when one is set, else the global mode. Both are
        normalized, so the result is always strict, secrets_only, or
        bypass, and an invalid value reads as strict."""
        from harness.privacy import resolve_mode

        return resolve_mode(
            self.privacy_mode, self.privacy_mode_by_agent, agent
        )

    @property
    def effective_router_model(self) -> str:
        """The model the router uses. Defaults to the agent model."""
        return self.router_model or self.llm_model

    @property
    def effective_token_budget(self) -> int:
        """The per-job token budget in effect: the configured
        HARNESS_TOKEN_BUDGET for a hosted provider, and the smaller of
        that and the local context cap for Ollama. The limit is about
        fitting the model's context window, not about cost: local
        inference is free, but Ollama's default context is 4096
        tokens, so an uncapped gather can build a prompt the model
        rejects (v0.20.1). The import is local: llm.py imports the
        URL constants from this module, so a top-level import would be
        circular."""
        from .llm import is_ollama_base_url

        if is_ollama_base_url(self.llm_base_url):
            return min(self.token_budget_per_job, LOCAL_CONTEXT_BUDGET_TOKENS)
        return self.token_budget_per_job

    def llm_configured(self) -> bool:
        """True when an API key for a hosted provider is present.
        Ollama needs no key, so this says nothing about Ollama: use
        get_llm in llm.py to resolve the default chain (Ollama if
        reachable, then a key provider, then the stub)."""
        return bool(self.llm_api_key)

    def salesforce_configured(self) -> bool:
        """True when Salesforce credentials are present and stub mode is off."""
        return bool(
            self.salesforce_instance_url
            and self.salesforce_access_token
            and not self.stub_mode
        )

    def slack_configured(self) -> bool:
        """True when a Slack token is present and stub mode is off."""
        return bool(self.slack_bot_token and not self.stub_mode)

    def gong_configured(self) -> bool:
        """True when a Gong token is present and stub mode is off."""
        return bool(self.gong_access_token and not self.stub_mode)

    def hubspot_configured(self) -> bool:
        """True when a HubSpot token is present and stub mode is off."""
        return bool(self.hubspot_access_token and not self.stub_mode)

    def gmail_configured(self) -> bool:
        """True when the Gmail OAuth triple is present and stub mode is off."""
        return bool(
            self.gmail_client_id
            and self.gmail_client_secret
            and self.gmail_refresh_token
            and not self.stub_mode
        )

    def zoom_configured(self) -> bool:
        """True when the Zoom server-to-server OAuth triple is present
        and stub mode is off."""
        return bool(
            self.zoom_account_id
            and self.zoom_client_id
            and self.zoom_client_secret
            and not self.stub_mode
        )

    def zendesk_configured(self) -> bool:
        """True when the Zendesk token triple is present and stub mode
        is off."""
        return bool(
            self.zendesk_subdomain
            and self.zendesk_email
            and self.zendesk_api_token
            and not self.stub_mode
        )

    def linear_configured(self) -> bool:
        """True when a Linear API key is present and stub mode is off."""
        return bool(self.linear_api_key and not self.stub_mode)

    def gcal_configured(self) -> bool:
        """True when the Google Calendar OAuth triple is present and
        stub mode is off."""
        return bool(
            self.gcal_client_id
            and self.gcal_client_secret
            and self.gcal_refresh_token
            and not self.stub_mode
        )

    def csv_configured(self) -> bool:
        """True when a CSV accounts file path is set and stub mode is
        off. The file itself need not exist yet: a missing file is a
        named gap at read time, not a configuration error, so the
        CRM can still be the CSV file and the gap surfaces to the
        agents instead of silently falling back to stub data."""
        return bool(self.csv_accounts_file and not self.stub_mode)
