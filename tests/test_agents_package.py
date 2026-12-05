"""The harness.agents package re-exports everything the old
harness/agents.py module defined.

Safety net for the 0.18.6 split: if a future move drops a re-export,
this fails loudly instead of breaking an importer at runtime.
"""
import unittest

import harness.agents as agents

AGENT_CLASSES = [
    "RenewalDeskAgent",
    "BrieferAgent",
    "ExpansionSpotterAgent",
    "OnboardingGuideAgent",
    "ScoutAgent",
    "QBRBuilderAgent",
    "AdvocateFinderAgent",
    "VoiceOfCustomerAgent",
    "ValueFinderAgent",
    "SalesforceUpdaterAgent",
    "RiskWatcherAgent",
    "EscalationManagerAgent",
    "CompetitiveDefenseAgent",
    "StakeholderMapperAgent",
    "CaseTriageAgent",
    "ChampionChangeAgent",
    "HandoffAgent",
    "AdoptionGapsAgent",
    "CallRecapAndCommitmentsAgent",
    "TrustRepairAgent",
    "EBRPrepAgent",
    "ChurnPostMortemAgent",
]

# Every name the rest of the codebase imports from harness.agents
# (harness modules + tests), so a dropped re-export breaks here first.
USED_NAMES = [
    "AGENTS",
    "Agent",
    "Draft",
    "ProofItem",
    "_COMPETITIVE_SOURCE_AGENTS",
    "_ESCALATION_SOURCE_AGENTS",
    "_QBR_SOURCE_AGENTS",
    "_RISK_SOURCE_AGENTS",
    "_SEVERITY_RANK",
    "_STAKEHOLDER_SOURCE_AGENTS",
    "_TRIAGE_SOURCE_AGENTS",
    "_adoption_gaps",
    "_adoption_gaps_block",
    "_adoption_usage",
    "_champion_change_block",
    "_champion_departure_signals",
    "_champion_people",
    "_churn_post_mortem_block",
    "_churn_reasons",
    "_classify_incident_text",
    "_closed_lost_renewal_opp",
    "_commitment_from_action_item",
    "_commitment_kept",
    "_competitive_signals",
    "_compose_sources",
    "_ebr_ask",
    "_ebr_audience",
    "_ebr_last_review_goals",
    "_ebr_mitigation",
    "_ebr_prep_block",
    "_escalation_ask",
    "_escalation_fallback",
    "_extract_account",
    "_extract_champion",
    "_extract_commitments",
    "_extract_commitments_from_text",
    "_extract_new_company",
    "_extract_owner",
    "_extract_previous_owner",
    "_extract_successor",
    "_format_commitment_line",
    "_gather",
    "_gather_with_results",
    "_handoff_block",
    "_handoff_first_week",
    "_handoff_open_items",
    "_is_budget_holder",
    "_latest_call",
    "_load_prior_items",
    "_missed_prior_commitments",
    "_parse_commitment_line",
    "_parse_due_date",
    "_parse_usage_number",
    "_people_to_loop_in",
    "_prior_commitments",
    "_prior_drafts",
    "_rank_adoption_gaps",
    "_reapproach_contact",
    "_reapproach_timing",
    "_reapproach_triggers",
    "_recovery_steps",
    "_risk_signals",
    "_risk_signals_block",
    "_rival_name",
    "_stakeholder_gaps",
    "_stakeholder_influence",
    "_stakeholder_people",
    "_stakeholder_relationships",
    "_stakeholder_role",
    "_status_commitments",
    "_successor_candidates",
    "_title_with_link",
    "_triage_entries",
    "_triage_priority",
    "_trust_hit",
    "_trust_impact",
    "_trust_repair_block",
    "_value_figures",
    "_what_was_lost",
    "check_proof",
    "external_calls_for_job",
    "extract_links",
    "format_money",
    "quantify_time_savings",
]


class TestAgentsPackage(unittest.TestCase):
    def test_agent_classes_present(self):
        self.assertEqual(len(AGENT_CLASSES), 22)
        for name in AGENT_CLASSES:
            self.assertTrue(hasattr(agents, name), name)
            self.assertTrue(issubclass(getattr(agents, name), agents.Agent), name)

    def test_used_names_present(self):
        for name in USED_NAMES:
            self.assertTrue(hasattr(agents, name), name)

    def test_registry_has_all_agents(self):
        self.assertEqual(len(agents.AGENTS), 28)
        self.assertEqual(set(agents.AGENTS), set(agents.build_agents()))


if __name__ == "__main__":
    unittest.main()
