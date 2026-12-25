"""Canonical history-table contracts for pre-cutoff foreign-instance scans.

Lists every scoped table created unconditionally by ``HybridDatabaseManager``
(excluding ``agent_instances`` and ``agent_relations``, which
``derive_pre_multiinstance_cutoff`` validates in full), plus known optional /
migration-managed history tables whose structure must be validated whenever
they are present (or whenever a sibling / ``schema_migrations`` entry proves
the group was created on this database).

Residual limitation:
SQLite does not retain DDL history if an entire optional/lazy table group
(such as all four ``rumination_*`` tables or ``user_facts_v2`` without a
``schema_migrations`` record) is absent. When a legacy diary file references a
``rumination_insight#id`` handle, ``_verify_source_provenance`` already fails
closed with ``table_missing:rumination_insights``.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Tuple


@dataclass(frozen=True)
class HistoryTableSpec:
    """Required identification and primary activity-timestamp contract."""

    scope_cols: Tuple[str, ...]
    primary_ts_col: str
    require_non_blank_inst: bool = False


_SPEC = HistoryTableSpec

# All 60 scoped tables created unconditionally by HybridDatabaseManager().
# Verified by regression test against a fresh HybridDatabaseManager database.
REQUIRED_HISTORY_SPECS: Dict[str, HistoryTableSpec] = {
    "action_proposals": _SPEC(("agent_instance",), "created_at"),
    "agent_availability_consumptions": _SPEC(("agent_instance",), "consumed_at"),
    "agent_availability_decisions": _SPEC(("agent_instance",), "decided_at"),
    "agent_availability_states": _SPEC(("agent_instance", "relation_id"), "created_at"),
    "agent_development": _SPEC(("agent_instance", "relation_id"), "last_updated"),
    "agent_dreams": _SPEC(("agent_instance", "origin_relation_id"), "created_at"),
    "agent_hobby_artifacts": _SPEC(("agent_instance", "relation_id"), "created_at"),
    "agent_identity_promotion_reviews": _SPEC(("agent_instance", "origin_relation_id"), "reviewed_at"),
    "agent_meta_cognition_evaluations": _SPEC(("agent_instance", "origin_relation_id"), "created_at"),
    "agent_meta_consciousness": _SPEC(("agent_instance",), "created_at"),
    "agent_philosophical_essays": _SPEC(("agent_instance", "origin_relation_id"), "created_at"),
    "agent_theory_of_mind_snapshots": _SPEC(("agent_instance", "relation_id"), "created_at"),
    "agent_will_message_signals": _SPEC(("agent_instance", "relation_id"), "created_at"),
    "agent_will_pressure_state": _SPEC(("agent_instance", "relation_id"), "created_at"),
    "agent_will_pulse_events": _SPEC(("agent_instance", "relation_id"), "created_at"),
    "agent_will_states": _SPEC(("agent_instance", "relation_id"), "created_at"),
    "archetype_conflicts": _SPEC(("agent_instance", "relation_id"), "timestamp"),
    "async_maturation_inbox": _SPEC(("agent_instance", "relation_id"), "created_at"),
    "consciousness_loop_artifacts": _SPEC(("agent_instance",), "created_at", True),
    "consciousness_loop_events": _SPEC(("agent_instance",), "created_at", True),
    "consciousness_loop_phase_results": _SPEC(("agent_instance",), "created_at"),
    "consciousness_loop_state": _SPEC(("agent_instance",), "updated_at", True),
    "consciousness_phase_pulses": _SPEC(("agent_instance",), "created_at", True),
    "controlled_action_runs": _SPEC(("agent_instance", "relation_id"), "created_at"),
    "conversations": _SPEC(("agent_instance", "relation_id"), "timestamp"),
    "external_research": _SPEC(("agent_instance", "origin_relation_id"), "created_at"),
    "full_analyses": _SPEC(("agent_instance", "relation_id"), "timestamp"),
    "goal_threads": _SPEC(("agent_instance", "relation_id"), "created_at"),
    "integrative_self_snapshots": _SPEC(("agent_instance", "origin_relation_id"), "created_at"),
    "knowledge_gap_revisions": _SPEC(("agent_instance", "origin_relation_id"), "created_at"),
    "knowledge_gaps": _SPEC(("agent_instance", "origin_relation_id"), "created_at"),
    "knowledge_question_unit_links": _SPEC(("agent_instance", "origin_relation_id"), "linked_at"),
    "knowledge_unit_index": _SPEC(("agent_instance", "origin_relation_id"), "indexed_at"),
    "knowledge_units": _SPEC(("agent_instance", "origin_relation_id"), "created_at"),
    "processing_queue": _SPEC(("agent_instance", "origin_relation_id"), "created_at"),
    "relational_state": _SPEC(("agent_instance", "relation_id"), "created_at"),
    "scholar_runs": _SPEC(("agent_instance", "origin_relation_id"), "started_at"),
    "symbolic_nodes": _SPEC(("agent_instance",), "created_at"),
    "symbolic_triples": _SPEC(("agent_instance", "origin_relation_id"), "created_at"),
    "unesco_pilot_data": _SPEC(("origin_relation_id",), "created_at"),
    "user_facts": _SPEC(("agent_instance", "relation_id"), "first_mentioned_at"),
    "user_milestones": _SPEC(("agent_instance", "relation_id"), "achieved_at"),
    "user_patterns": _SPEC(("agent_instance", "relation_id"), "first_detected_at"),
    "user_psychometrics": _SPEC(("agent_instance", "relation_id"), "last_updated"),
    "will_expressions": _SPEC(("agent_instance", "relation_id"), "created_at"),
    "will_phase_satisfactions": _SPEC(("agent_instance", "relation_id"), "created_at"),
    "work_approval_tickets": _SPEC(("agent_instance", "origin_relation_id"), "created_at"),
    "work_artifacts": _SPEC(("agent_instance", "origin_relation_id"), "created_at"),
    "work_briefs": _SPEC(("agent_instance", "origin_relation_id"), "created_at"),
    "work_delivery_events": _SPEC(("agent_instance", "origin_relation_id"), "created_at"),
    "work_destinations": _SPEC(("agent_instance", "origin_relation_id"), "created_at"),
    "work_experience_events": _SPEC(("agent_instance", "origin_relation_id"), "created_at"),
    "work_project_attachments": _SPEC(("agent_instance", "origin_relation_id"), "uploaded_at"),
    "work_projects": _SPEC(("agent_instance", "origin_relation_id"), "created_at"),
    "work_runs": _SPEC(("agent_instance", "origin_relation_id"), "created_at"),
    "work_skill_providers": _SPEC(("agent_instance", "origin_relation_id"), "created_at"),
    "work_task_schedule": _SPEC(("agent_instance",), "created_at"),
    "work_tasks": _SPEC(("agent_instance",), "created_at"),
    "working_memory_broadcasts": _SPEC(("agent_instance",), "created_at"),
    "working_memory_items": _SPEC(("agent_instance", "relation_id"), "created_at"),
}

# Lazy / migration-created tables whose exact schema is enforced whenever
# present, and whose group must be complete once any sibling (or recorded
# migration) proves initialization occurred.
RUMINATION_HISTORY_TABLES: Tuple[str, ...] = (
    "rumination_fragments",
    "rumination_tensions",
    "rumination_insights",
    "rumination_log",
)

IDENTITY_NUCLEAR_MIGRATION_FILE = "006_agent_identity_nuclear.sql"
IDENTITY_NUCLEAR_HISTORY_TABLES: Tuple[str, ...] = (
    "agent_identity_core",
    "agent_identity_contradictions",
    "agent_possible_selves",
    "agent_narrative_chapters",
    "agent_relational_identity",
    "agent_self_knowledge_meta",
    "agent_agency_memory",
)

OPTIONAL_HISTORY_SPECS: Dict[str, HistoryTableSpec] = {
    "rumination_fragments": _SPEC(("agent_instance", "relation_id"), "created_at"),
    "rumination_tensions": _SPEC(("agent_instance", "relation_id"), "first_detected_at"),
    "rumination_insights": _SPEC(("agent_instance", "relation_id"), "crystallized_at"),
    "rumination_log": _SPEC(("agent_instance", "relation_id"), "timestamp"),
    "user_facts_v2": _SPEC(("agent_instance", "relation_id"), "created_at"),
    "agent_identity_core": _SPEC(("agent_instance", "origin_relation_id"), "created_at"),
    "agent_identity_contradictions": _SPEC(("agent_instance", "origin_relation_id"), "created_at"),
    "agent_possible_selves": _SPEC(("agent_instance", "origin_relation_id"), "created_at"),
    "agent_narrative_chapters": _SPEC(("agent_instance", "origin_relation_id"), "created_at"),
    "agent_relational_identity": _SPEC(("agent_instance", "origin_relation_id"), "created_at"),
    "agent_self_knowledge_meta": _SPEC(("agent_instance", "origin_relation_id"), "created_at"),
    "agent_agency_memory": _SPEC(("agent_instance", "origin_relation_id"), "created_at"),
}

REQUIRED_HISTORY_TABLES = frozenset(REQUIRED_HISTORY_SPECS)
