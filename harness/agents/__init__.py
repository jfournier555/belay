"""The specialist agents: the thirty-two post-sales jobs the harness covers.

The thirty-two jobs are the post-sales jobs that matter: scout, briefer,
onboarding guide, expansion spotter, QBR builder, advocate finder,
renewal desk, voice-of-customer, value-finder, salesforce-updater,
risk-watcher, escalation-manager, competitive-defense,
stakeholder-mapper, case-triage, champion-change, handoff,
adoption-gaps, call-recap-and-commitments, trust-repair, ebr-prep, and
churn-post-mortem, inbox-triage, outbound-sequence (v0.20.11 Phase B), and
success-plan-tracker, contract-billing-checker, and
procurement-navigator (v0.20.11 Phase C).

V1 implements thirty-two end to end:
- renewal-desk: the highest-stakes job. Gathers account health, open
  renewal opportunity, open cases, and recent Slack signals, then drafts a
  renewal plan. Ties directly to the Renewal Scorecard on jfournier.net.
- briefer: the most common daily job. Gathers an account snapshot and recent
  activity, then drafts a pre-meeting brief.
- expansion-spotter: finds expansion openings from usage gaps, new teams,
  and opportunities already in flight.
- onboarding-guide: drafts an onboarding plan and a first-value checklist.
  The renewal gets decided in the first 60 days; first value is one
  workflow working. Ties to the Onboarding Playbook on jfournier.net.
- scout: finds new information about an account: new stakeholders, org
  changes, hiring signals, news, and new opportunities or risks.
- qbr-builder: drafts a quarterly business review: outcomes delivered,
  adoption and value realized, open risks, and the plan for next quarter.
  Turns the account picture into the QBR deck narrative.
- advocate-finder: finds champions and advocates: who uses the product
  most, who praises it in Slack, and who would make a good reference.
- voice-of-customer: collects and synthesizes customer feedback: feature
  requests, pain points, sentiment from cases, Slack, Zendesk tickets,
  and Gong call transcripts, and the top themes to take back to the
  product team.
- value-finder: finds realized and unrealized outcomes in an account,
  quantified in money or time (=money): time saved, revenue protected
  or expanded, gaps not yet captured. Every dollar figure is labeled
  measured or modeled with its basis, and the figures are computed by
  the harness, never by the model.
- salesforce-updater: drafts Salesforce changes for an account (field
  changes, activity logs, stage moves) from the account context other
  agents gathered. The draft carries a dry-run preview (old -> new for
  every change) and the write plan; nothing executes until a human
  approves the draft in the queue.
- risk-watcher: watches for churn signals on an account (ticket spikes,
  stalled renewals, sponsor disengagement) and drafts a risk brief:
  signals ranked by severity, evidence with deep links, overall
  severity, next step. Severity is harness-computed, never model prose.
  With no signals the draft is a clean bill, stated as such.
- escalation-manager: owns escalations end to end. When a high-severity
  signal fires (from a risk-watcher brief or from its own gather), it
  drafts the escalation plan: the situation with evidence and deep
  links, who to loop in and why, the ask, the exec update and the
  customer comms as drafts, and what happens if it does not land. The
  plan and the ask are harness-written, never model prose. One record
  per signal per account in the escalation store (open, escalated,
  resolved): a second run for the same signal drafts a status note,
  not a second plan; approving a plan moves its record to escalated;
  a resolved record stays resolved. Resolving is a human decision:
  the `escalations resolve` command, or approving a closure draft the
  agent wrote when the signal was no longer detected.
- competitive-defense: watches for displacement risk on an account
  (competitor mentions, evaluation signals, champion doubt) and drafts
  the defense brief: threats ranked by severity, evidence with its
  source, where the account is vulnerable, the wedge to hold the
  account, and the proof points to use. Threat severity is
  harness-computed, never model prose. A rival is named only when the
  gathered records name one, and every rival named carries its quoted
  evidence. With no signals the draft is a clean bill, stated as such.
- stakeholder-mapper: builds the relationship map for an account
  (users, champions, economic buyers, blockers, and how they connect).
  The map records influence, not just titles: who listens to whom, who
  has defended spend, who controls budget. Influence is scored on
  observable signals, never assumed: an active champion and a senior
  title score high, presence across several sources scores, a handle
  with no name or title scores unknown. Every person, role, and
  relationship comes from a gathered record and carries its source; a
  role the records do not support stays unknown, and the coverage gaps
  (no economic buyer, an empty champion seat, a successor never named)
  are named, never papered over.

- case-triage: triages the incoming cases, tickets, and issues on an
  account (Salesforce cases, Zendesk tickets, Linear issues, and Gmail
  threads that read like support requests) and drafts a triage brief:
  items grouped by subject across systems, ranked by priority,
  each with a suggested owner and a draft first response or internal
  summary. Priority is harness-computed from the record's own
  severity, age, and blocking impact, never model prose. Items that
  are stale, duplicated across systems, or already covered by another
  agent's draft are flagged as such rather than re-triaged. With no
  open items the draft is a clean bill, stated as such.

- champion-change: catches a champion departure and rebuilds the
  relationship map. Detection is harness-computed: a departure is
  claimed only when an excerpt names the champion and says they left,
  were promoted, or their mail bounces; silence is a medium signal,
  never a departure. The draft names the departed champion with the
  evidence, the relationship-map impact, ranked successor candidates
  (a title is claimed only with a source link), and the rebuild plan
  from the Champion Departure playbook's 7/14/30 spine. With no
  champion on record the draft names the gap, never a departure.
- handoff: handles a sales-to-CS transition or an inherited account.
  Gathers the account record, health signals, open cases and
  escalations, pending drafts, renewal date and stage, open
  opportunities, recent memory, and the champion and stakeholder
  picture, then drafts the handoff brief: the account's current
  state, open items ranked by urgency, risks flagged with evidence,
  what is already in flight, and the first-week actions for the new
  CSM. A missing previous owner or missing history is a named gap,
  never an error. With no prior history the draft is an empty-state
  brief, stated as such.
- adoption-gaps: finds features and teams bought but never used:
  unused seats, unused features, unonboarded teams, ranked by value
  at stake (harness-computed: unused seats x ARR per seat when the
  inputs support it, otherwise unknown and stated as such). A gap
  without evidence is dropped, never drafted; where usage data is
  missing the draft names what to collect instead of guessing. With
  no gaps the draft says so, stated as such.

- trust-repair: recovers trust after an outage, a bad escalation, or a
  missed promise. The hit is harness-computed: claimed only when the job
  names an incident, an escalation record is open, a high-severity
  support failure is detected, a prior commitment is past due, or
  escalation language appears in the records. The draft names the
  trust-hit summary with evidence, the impact on relationships and
  renewals, and the recovery plan: acknowledge and own it, fix it, the
  follow-up cadence, and the proof the customer will see. Each step
  names an owner and a date where the evidence supports one; where it
  does not, the step says so instead of inventing one. With no incident
  named anywhere the draft names the gap, never a recovery for a failure
  that did not happen.
- ebr-prep: prepares an executive business review for a specific
  executive meeting, distinct from qbr-builder's quarterly cadence
  deck: it leads with outcomes and value delivered, not activity, and
  ends with an ask (a renewal, an expansion, or a decision the
  executives must make). The executive summary, the value figures,
  the risks and their mitigations, the ask, the executive audience,
  and the last review's goals are harness-computed; every number
  carries a source, and a missing number is named as a gap. Where the
  last review's goals are not on record the draft says so instead of
  inventing them.
- churn-post-mortem: documents why a churned account left and hands
  the record to sales for a future re-approach, not a CS win-back.
  The churn reason, the re-approach timing, and the re-approach
  contact are harness-computed: a reason is claimed only when
  evidence names it, the window comes from a named date, the
  replacement contract's renewal, or a cooling-off window counted
  from the closed-lost date (labeled proposed), and the contact is a
  successor, the departed champion at a named new company, or the
  account owner. With no evidence the draft names the gap instead of
  inventing a reason, a window, or a contact.
- churn-save-plan: builds the save plan for an account at churn risk:
  the outreach sequence (day 1, day 3, day 7), the escalation path,
  and the win-back offer. Composes from risk-watcher and at-risk-report
  drafts when they exist. With no signals the draft is a clean bill,
  stated as such.
- customer-health-review: a periodic health check on one account as it
  stands now (distinct from health-drop-diagnosis, which traces a drop):
  a harness-computed score and band, what changed since the last review,
  the strongest and weakest areas, and the next actions. With no data
  the draft names the gaps, never a guessed score.
- health-drop-diagnosis: traces a health score drop back to its cause
  (harness-computed: new high-priority case or ticket, escalation
  language in recent messages) and names the fix per cause. With no
  cause found the draft names what to investigate next, never a
  guessed cause.
- inbox-triage: sorts the inbox for an account by urgency (harness-computed:
  escalation language or a churn threat is high, a renewal question is
  medium, a routine check-in is low), drafts a triage brief with a
  suggested action per message and draft first replies for the urgent
  ones. A message matching an already-open case or ticket is flagged as
  already handled, not re-triaged. With no new messages the draft says
  so, stated as such.
- at-risk-report: the deep dive on one at-risk account, distinct from
  risk-watcher's brief: executive summary, every signal with evidence,
  severity timeline, the save plan (immediate, this week, this month),
  and the escalation trigger. Severity is harness-computed. With no
  signals the draft is a clean bill, stated as such.
- portfolio-digest: drafts a weekly digest across the whole book (not one
  account): health distribution, movers whose health changed, at-risk
  accounts, renewals due in the next 30 days, and the top 3 actions for
  the week. Health figures are harness-computed. With no accounts the
  draft says so, stated as such.

- success-plan-tracker: joint outcomes, dated milestones, drift.
- contract-billing-checker: seats vs use, true-up, notice, escalator.
- procurement-navigator: budget, security, legal, signature path.

All thirty-two are implemented. Every job in the harness has a working agent.

Every agent follows the same contract:
1. gather() calls tools through the registry (summary-first results only).
2. The prompt is built from the gathered context, never from raw records.
3. The LLM drafts; the draft goes to the approval queue, never out directly.
4. The Draft records which tools were called and the deep links to the
   records they returned, so a human can click through to the source
   instead of taking the draft's word for it.
5. Before the draft reaches the queue, the agent self-checks it against
   its proof checklist (what "done" looks like). The checklist is a
   completeness gate, not a score: each item is a fact the draft must
   contain or a source it must have gathered, and one item checks the
   draft carries source links at all. A failed item is flagged in the
   draft metadata for the human reviewer, never a block: the draft
   still goes to the queue either way. Human approval remains the final
   gate. No aggregate score is ever shown: a score would let the
   reviewer trust the number instead of checking the sources.
"""

from __future__ import annotations

from .core import (
    Agent,
    Draft,
    RequiredSource,
    GMAIL_APP_HOST,
    GONG_APP_HOST,
    HUBSPOT_APP_HOST,
    LINEAR_APP_HOST,
    ProofItem,
    STUB_GMAIL_HOST,
    STUB_GONG_HOST,
    STUB_HUBSPOT_HOST,
    STUB_LINEAR_HOST,
    STUB_SALESFORCE_HOST,
    STUB_ZENDESK_HOST,
    _BUDGET_TITLE_WORDS,
    _CALL_RECAP_SOURCE_AGENTS,
    _CHAMPION_BOUNCE_PHRASES,
    _CHAMPION_DEPARTURE_PHRASES,
    _CHAMPION_PROMOTED_PHRASES,
    _COMMITMENT_LINE_RE,
    _ESCALATION_WORDS,
    _PRIOR_DRAFT_AGENTS,
    _SENIOR_TITLE_WORDS,
    _SEVERITY_RANK,
    _URL_KEYS,
    _adoption_gaps,
    _adoption_usage,
    _agent_list_text,
    _build_prompt,
    _champion_appearances,
    _champion_departure_signals,
    _champion_excerpts,
    _champion_people,
    _compose_sources,
    _escalation_store,
    _extract_account,
    _extract_champion,
    _extract_successor,
    _format_commitment_line,
    _format_prior_items,
    _gather,
    _gather_with_results,
    _gmail_base,
    _gong_base,
    _hubspot_base,
    _is_budget_holder,
    _is_handle,
    _linear_base,
    _load_prior_items,
    _memory_context,
    _missed_prior_commitments,
    _norm_commitment_text,
    _norm_subject,
    _parse_commitment_line,
    _parse_iso_date,
    _parse_usage_number,
    _person_key,
    _prior_commitments,
    _prior_drafts,
    _record_severity,
    _render_result,
    _risk_signals,
    _salesforce_base,
    _sanitize_for_prompt,
    _stakeholder_people,
    _stakeholder_relationships,
    _stakeholder_role,
    _value_figures,
    _zendesk_base,
    check_proof,
    external_calls_for_job,
    extract_links,
    format_money,
    quantify_time_savings,
    unknowns_block,
)

from .adoption_gaps import (
    AdoptionGapsAgent,
    _ADOPTION_GAPS_SOURCE_AGENTS,
    _ADOPTION_GAP_KIND_ORDER,
    _adoption_gaps_block,
    _adoption_usage_summary,
    _rank_adoption_gaps,
)

from .at_risk_report import (
    AtRiskReportAgent,
    _at_risk_report_block,
)

from .advocate_finder import (
    AdvocateFinderAgent,
)

from .briefer import (
    BrieferAgent,
)

from .call_recap import (
    CallRecapAndCommitmentsAgent,
    _COMMITMENT_STOPWORDS,
    _COMPLETION_PHRASES,
    _FIRST_PERSON_PATTERN,
    _MONTHS,
    _WILL_PATTERN,
    _call_recap_block,
    _commitment_from_action_item,
    _commitment_kept,
    _distinctive_words,
    _extract_commitments,
    _extract_commitments_from_text,
    _extract_owner,
    _latest_call,
    _parse_due_date,
    _status_commitments,
)

from .case_triage import (
    CaseTriageAgent,
    _TRIAGE_BLOCKING_WORDS,
    _TRIAGE_PRIORITY_RANK,
    _TRIAGE_SOURCE_AGENTS,
    _TRIAGE_STALE_DAYS,
    _TRIAGE_STOPWORDS,
    _TRIAGE_SUPPORT_WORDS,
    _triage_block,
    _triage_distinctive_words,
    _triage_entries,
    _triage_first_response,
    _triage_internal_summary,
    _triage_priority,
)

from .churn_save_plan import (
    ChurnSavePlanAgent,
    _churn_save_plan_block,
)

from .champion_change import (
    ChampionChangeAgent,
    _CHAMPION_CHANGE_SOURCE_AGENTS,
    _champion_change_block,
    _champion_impact,
    _successor_candidates,
    _title_in_result,
    _title_with_link,
)

from .churn_post_mortem import (
    ChurnPostMortemAgent,
    _CHURN_DO_NOT,
    _CHURN_FIX_BY_KIND,
    _CHURN_POST_MORTEM_SOURCE_AGENTS,
    _account_churned,
    _churn_post_mortem_block,
    _churn_reasons,
    _churn_timeline,
    _closed_lost_renewal_opp,
    _extract_new_company,
    _reapproach_contact,
    _reapproach_timing,
    _reapproach_triggers,
    _what_was_lost,
)

from .competitive_defense import (
    CompetitiveDefenseAgent,
    _CHAMPION_DOUBT_PHRASES,
    _COMPETITIVE_DISPLACEMENT_PHRASES,
    _COMPETITIVE_EVALUATION_PHRASES,
    _COMPETITIVE_SOURCES,
    _COMPETITIVE_SOURCE_AGENTS,
    _COMPETITIVE_WEDGES,
    _RIVAL_NAME_RE,
    _competitive_defense_block,
    _competitive_phrase_hit,
    _competitive_proof_points,
    _competitive_signals,
    _competitive_vulnerability,
    _rival_name,
)

from .ebr_prep import (
    EBRPrepAgent,
    _EBR_PREP_SOURCE_AGENTS,
    _EXEC_TITLE_TOKENS,
    _ebr_adoption_expansion,
    _ebr_ask,
    _ebr_audience,
    _ebr_last_review_goals,
    _ebr_mitigation,
    _ebr_prep_block,
)

from .escalation_manager import (
    EscalationManagerAgent,
    _ESCALATION_SOURCE_AGENTS,
    _escalation_ask,
    _escalation_closure_block,
    _escalation_fallback,
    _escalation_plan_block,
    _escalation_status_block,
    _pending_escalation_record_ids,
    _people_to_loop_in,
)

from .expansion_spotter import (
    ExpansionSpotterAgent,
)

from .handoff import (
    HandoffAgent,
    _HANDOFF_SOURCE_AGENTS,
    _account_schedules,
    _extract_previous_owner,
    _handoff_block,
    _handoff_first_week,
    _handoff_open_items,
    _open_escalations,
    _pending_items,
)

from .customer_health_review import (
    CustomerHealthReviewAgent,
    _health_review_block,
    _health_score,
)

from .health_drop_diagnosis import (
    HealthDropDiagnosisAgent,
    _HEALTH_DROP_ESCALATION_WORDS,
    _health_drop_block,
    _health_drop_causes,
)

from .inbox_triage import (
    InboxTriageAgent,
    _TRIAGE_HIGH_WORDS,
    _TRIAGE_MEDIUM_WORDS,
    _triage_block,
    _triage_urgency,
)

from .onboarding_guide import (
    OnboardingGuideAgent,
)

from .outbound_sequence import (
    OutboundSequenceAgent,
    _outbound_block,
)

from .portfolio_digest import (
    PortfolioDigestAgent,
    _HEALTH_ORDER,
    _RENEWAL_WINDOW_DAYS,
    _coerce_accounts,
    _health_of,
    _parse_date,
    _portfolio_digest_block,
)

from .qbr_builder import (
    QBRBuilderAgent,
    _QBR_SOURCE_AGENTS,
)

from .renewal_desk import (
    RenewalDeskAgent,
)

from .risk_watcher import (
    RiskWatcherAgent,
    _RISK_SOURCE_AGENTS,
    _risk_signals_block,
)

from .salesforce_updater import (
    SalesforceUpdaterAgent,
)

from .scout import (
    ScoutAgent,
)

from .stakeholder_mapper import (
    StakeholderMapperAgent,
    _GENERIC_NAME_WORDS,
    _STAKEHOLDER_SOURCE_AGENTS,
    _is_generic_label,
    _stakeholder_gaps,
    _stakeholder_influence,
    _stakeholder_map_block,
)

from .trust_repair import (
    TrustRepairAgent,
    _TRUST_REPAIR_SOURCE_AGENTS,
    _classify_incident_text,
    _recovery_steps,
    _trust_hit,
    _trust_impact,
    _trust_repair_block,
)

from .value_finder import (
    ValueFinderAgent,
)

from .voice_of_customer import (
    VoiceOfCustomerAgent,
)

from .success_plan import (
    SuccessPlanTrackerAgent,
    _success_plan_block,
)

from .contract_billing import (
    ContractBillingCheckerAgent,
    _contract_block,
)

from .procurement import (
    ProcurementNavigatorAgent,
    _procurement_block,
)

def build_agents() -> dict[str, Agent]:
    """All thirty-two agents, keyed by name. All implemented."""
    agents: dict[str, Agent] = {
        "renewal-desk": RenewalDeskAgent(),
        "briefer": BrieferAgent(),
        "expansion-spotter": ExpansionSpotterAgent(),
        "onboarding-guide": OnboardingGuideAgent(),
        "scout": ScoutAgent(),
        "qbr-builder": QBRBuilderAgent(),
        "advocate-finder": AdvocateFinderAgent(),
        "voice-of-customer": VoiceOfCustomerAgent(),
        "value-finder": ValueFinderAgent(),
        "salesforce-updater": SalesforceUpdaterAgent(),
        "risk-watcher": RiskWatcherAgent(),
        "escalation-manager": EscalationManagerAgent(),
        "competitive-defense": CompetitiveDefenseAgent(),
        "stakeholder-mapper": StakeholderMapperAgent(),
        "case-triage": CaseTriageAgent(),
        "champion-change": ChampionChangeAgent(),
        "handoff": HandoffAgent(),
        "adoption-gaps": AdoptionGapsAgent(),
        "call-recap-and-commitments": CallRecapAndCommitmentsAgent(),
        "trust-repair": TrustRepairAgent(),
        "ebr-prep": EBRPrepAgent(),
        "churn-post-mortem": ChurnPostMortemAgent(),
        "inbox-triage": InboxTriageAgent(),
        "portfolio-digest": PortfolioDigestAgent(),
        "at-risk-report": AtRiskReportAgent(),
        "health-drop-diagnosis": HealthDropDiagnosisAgent(),
        "customer-health-review": CustomerHealthReviewAgent(),
        "churn-save-plan": ChurnSavePlanAgent(),
        "outbound-sequence": OutboundSequenceAgent(),
        "success-plan-tracker": SuccessPlanTrackerAgent(),
        "contract-billing-checker": ContractBillingCheckerAgent(),
        "procurement-navigator": ProcurementNavigatorAgent(),
    }
    return agents


AGENTS: dict[str, Agent] = build_agents()
