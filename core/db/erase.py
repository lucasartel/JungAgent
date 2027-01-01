"""Expurgo verificavel por Relation fora do Work (T3-3, C12).

Espelho de ``work/retention.py`` para as familias de tabela fora do
dominio Work: redige campo a campo o conteudo carimbado com a Relation
explicita e verifica sobreviventes campo a campo. Endereca o que esta
atribuido — linhas com Relation NULL (quarentena legada) nao sao
alcançaveis sem inferencia, exatamente como no expurgo do Work.

Garantias espelhadas:
- substituto NOT NULL-aware (``''``/``NULL``) — schema real exige
  string vazia em colunas NOT NULL (P1 do PR #48);
- nenhuma apagação por ``user_id``: so ``relation_id``/``origin_relation_id``
  explicitos, tabela a tabela (pragma-aware: ausente => pulada);
- auditoria em ``relation_erase_events``, tabela FORA do mapa — expurgos
  futuros nunca a tocam (mesma imunidade do evento do Work).

Escopo consciente: o Work continua sendo do ``work/retention.py``
proprio; ``agent_relations`` (âncora de consentimento) nunca entra no
mapa — o minimo auditavel de consent e preservado por desenho.
"""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone
from typing import Dict, Optional

# Coluna de Relation por familia (fora do Work; o Work usa origin_).
RELATION_COLUMNS = ("relation_id", "origin_relation_id")

# Auditoria sem conteudo privado (Revisao P1 da PR #59): TUDO que nao
# casa com este padrao e conteudo e DEVE estar em _ERASE_FIELDS — o
# teste de cobertura falha listando colunas sem decisao. Preserva-se
# somente chaves/escopo, timestamps, estado de fluxo, classificadores
# de enum, contadores operacionais, provedores e configs de janela.
_PRESERVED_FIELD = re.compile(
    r"(^|_)(id|ids|ids_json|user_id|agent_instance|ownership_class|origin_class"
    r"|scope_kind|scope_key|org_id|relation_type|role|consent_status|phase"
    r"|status|processed|participant_user_id|source_kind|source_table|source_id"
    r"|idempotency_key|relation_id|origin_relation_id|is_current|operation"
    r"|will_name|capability_key|gate_level|cost_class)$"
    r"|_at$|_date$|_ts$|_until$|timestamp$|^created_|^updated_|^last_updated$"
    r"|_count$|_attempts$|_days$|_budget$|_used$|_version$|version$|_enabled$"
    r"|_type$|_kind$|_scope$|_origin$|_ref$|_refs_json$|_refs$|_source$|^source$"
    r"|^effect$"
    r"|_method$|_by$"
    r"|_platform$|^platform$|provider$|_model$|_key$|_level$|_class$"
    r"|threshold|_until|_code$|_order$"
    r"|_quarantined$"  # R1a-4: flag operacional de quarentena, nao conteudo
    r"|^consent_|provenance_json$|_per_hour$"
    # I1: identidade emulada — pesos numericos, enums fechados e listas de ids
    # (nao ha texto livre nestas colunas; o texto esta mapeado em _ERASE_FIELDS).
    r"|^(certainty|stability_score|vividness|likelihood|discrepancy|salience"
    r"|self_confidence|fed_to_rumination|emotional_valence|motivational_impact"
    r"|conflicts_with|aligns_with)$"
)


def preserved_field(name: str) -> bool:
    """True quando a coluna e audit-safe (fora do escopo de conteudo)."""
    return bool(_PRESERVED_FIELD.search(name))


# Revisao r2 da PR #59: vinculos INDIRETOS — tabelas filhas sem coluna de
# Relation cujo conteudo privado sobrevive quando o pai e expurgado
# (ex.: goal_steps de um goal_threads privado). Alcancadas pelo id do pai.
_ERASE_VIA_PARENT: Dict[str, Dict[str, str]] = {
    "goal_steps": {"parent": "goal_threads", "via": "goal_id"},
    "will_expression_receipts": {
        "parent": "will_expressions",
        "via": "expression_id",
    },
    "will_proactive_effects": {
        "parent": "will_expressions",
        "via": "expression_id",
    },
}
# Filhas sem coluna de Relation cujas linhas inteiras devem ser apagadas
# quando o pai carimbado e expurgado (ex.: outbox de entrega com payload,
# receipt_json e failure_reason). Vinculo pragma-aware por id do pai e
# agent_instance quando presente em ambas as tabelas (sem exigir FK).
_ERASE_DELETE_VIA_PARENT: Dict[str, Dict[str, str]] = {
    "will_delivery_outbox": {
        "parent": "will_expressions",
        "via": "will_expression_id",
    },
}
_ERASE_CHILD_FIELDS: Dict[str, list] = {
    "goal_steps": ["title", "expected_evidence", "result_summary"],
    "will_expression_receipts": ["summary", "evidence_json"],
    # Revisao r3 da PR #59: `effect` integra a PK (expression_id, effect)
    # e os valores sao classificadores operacionais fixos (development,
    # facts, session_log, semantic_memory) — audit-safe, nao conteudo.
    "will_proactive_effects": [],
}

# Revisao r2 da PR #59: conteudo em coluna parte de restricao UNIQUE
# (symbolic_triples: UNIQUE(agent_instance, subject_id, predicate,
# object_id, source_ref)) — redigir o predicado a '' colidiria entre
# linhas da MESMA Relation (IntegrityError). A linha inteira da Relation
# e apagada (contrato C12g: delete or anonymize), com contagem auditada;
# outras Relations nunca sao tocadas.
#
# R1a-2: processing_queue segue o mesmo contrato — item de fila carimbo com
# a Relation aponta material que o expurgo remove; manter a linha deixaria
# trabalho pendente sobre conteudo ja apagado. Linha apagada, nao redigida.
#
# R1c-1 + Complemento R1: projecoes/derivados apagados por inteiro com a
# Relation (knowledge_unit_index das unidades, knowledge_gap_revisions
# do historico de revisoes das questoes e knowledge_question_unit_links
# do vinculo versionado questao<->unidade). As linhas tombstone canonicas
# permanecem em ``knowledge_units`` e ``knowledge_gaps``.
#
# M2 (item 4): credencial de transporte — ela e a propria capacidade de
# acesso a Relation, entao a linha carimbada morre junto (expurgo fecha o
# acesso; a admissao apos ele recusa por segredo desconhecido).
_ERASE_DELETE_TABLES = (
    "symbolic_triples",
    "processing_queue",
    "knowledge_unit_index",
    "knowledge_gap_revisions",
    "knowledge_question_unit_links",
    "transport_credentials",
    # M3: cycle refs can be host-defined identifiers; remove them together
    # with their scoped observability rows when the Relation is erased.
    "interiority_mcp_cycles",
    "interiority_mcp_events",
    # MCP compose packages include private prompt text and hashes; erase the
    # complete idempotency record with its Relation rather than retain either.
    "interiority_mcp_compositions",
    "interiority_mcp_host_anchors",
    "interiority_experience_tokens",
    "interiority_experience_anchor_refs",
    # PR #162: aprovacoes e atestados carregam identificadores de participante/
    # conversa e digests da Relation; apagar as linhas inteiras no expurgo.
    "fact_paraphrase_approvals",
    "fact_remediation_attestations",
)

# Revisao da PR #59 (Rodada 5, conferencia de produtores): conteudo
# vinculado a Relation escondido em tabela SEM coluna relation_id —
# agent_will_decisions carrega o escopo em ``scope_key`` com o formato
# deterministico do proprio motor (``relation:<id>``; ``global`` nunca e
# tocado). Nao e inferencia de conteudo: e a coluna de escopo da tabela.
_ERASE_VIA_SCOPE_KEY: Dict[str, dict] = {
    "agent_will_decisions": {
        "scope_col": "scope_key",
        "prefix": "relation:",
        "fields": ["envelope_json"],
    },
}

# Campos de conteudo por tabela. O substituto e calculado por PRAGMA
# ``notnull``: coluna NOT NULL recebe ``''``; as demais recebem NULL.
_ERASE_FIELDS: Dict[str, list] = {
    "conversations": [
        "user_input",
        "ai_response",
        "archetype_analyses",
        "detected_conflicts",
        "complexity",
        "keywords",
        "user_name",
        "tension_level",
        "affective_charge",
        "existential_depth",
        "intensity_level",
    ],
    "user_facts": [
        "fact_category",
        "fact_subcategory",
        "fact_key",
        "fact_value",
        "confidence",
    ],
    "user_patterns": [
        "pattern_type",
        "pattern_name",
        "pattern_description",
        "supporting_conversation_ids",
        "confidence_score",
    ],
    "user_milestones": [
        "milestone_type",
        "milestone_title",
        "milestone_description",
        "before_state",
        "after_state",
        "provenance_json",
    ],
    "user_psychometrics": [
        "provenance_json",
        "openness_score", "openness_level", "openness_description",
        "conscientiousness_score", "conscientiousness_level",
        "conscientiousness_description", "extraversion_score",
        "extraversion_level", "extraversion_description",
        "agreeableness_score", "agreeableness_level",
        "agreeableness_description", "neuroticism_score",
        "neuroticism_level", "neuroticism_description",
        "big_five_confidence", "big_five_interpretation",
        "eq_self_awareness", "eq_self_management", "eq_social_awareness",
        "eq_relationship_management", "eq_overall",
        "eq_leadership_potential", "eq_details",
        "vark_visual", "vark_auditory", "vark_reading", "vark_kinesthetic",
        "vark_dominant", "vark_recommended_training",
        "schwartz_values", "schwartz_top_3", "schwartz_cultural_fit",
        "schwartz_retention_risk", "executive_summary",
        "conversations_analyzed",
    ],
    "agent_development": [
        "phase",
        "total_interactions",
        "self_awareness_score",
        "moral_complexity_score",
        "emotional_depth_score",
        "autonomy_score",
        "depth_level",
        "autonomy_level",
    ],
    "agent_dreams": [
        "dream_content",
        "symbolic_theme",
        "extracted_insight",
        "regulatory_function",
        "compensated_attitude",
        "dream_mood",
        "image_url",
        "image_prompt",
        "image_raw_response_json",
        "source_refs_json",
        "provenance_json",
        "origin_participant_user_id",
    ],
    "agent_hobby_artifacts": [
        "title",
        "summary",
        "image_prompt",
        "image_url",
        "critique_summary",
        "critique_json",
        "inspirations_json",
        "raw_response_json",
    ],
    "agent_will_states": [
        "dominant_will",
        "secondary_will",
        "constrained_will",
        "will_conflict",
        "attention_bias_note",
        "daily_text",
        "source_summary_json",
        "agent_stance",
        "saber_score",
        "relacionar_score",
        "expressar_score",
    ],
    # Corte 0: a leitura metaconsciente pode carregar texto derivado de
    # experiencia MCP; carimbada com relation_id (migracao aditiva), e
    # alcancada pelo expurgo e pela verificacao de sobreviventes.
    "agent_meta_consciousness": [
        "dominant_form",
        "emergent_shift",
        "dominant_gravity",
        "blind_spot",
        "integration_note",
        "internal_questions_json",
        "source_summary_json",
    ],
    "agent_will_pulse_events": [
        "winning_will",
        "decision_reason",
        "action_attempted",
        "action_summary",
        "saber_pressure",
        "relacionar_pressure",
        "expressar_pressure",
    ],
    "agent_will_pressure_state": [
        "dominant_pressure",
        "last_release_will",
        "last_action_summary",
        "source_markers_json",
        "saber_pressure",
        "relacionar_pressure",
        "expressar_pressure",
    ],
    "agent_will_message_signals": [
        "dominant_signal",
        "signal_summary",
        "saber_delta",
        "relacionar_delta",
        "expressar_delta",
    ],
    # C12e/M2: trilha de revisao da promocao identitaria — a alegacao (content),
    # o desfecho (decision) e o motivo auditavel (reason) sao conteudo da
    # Relation e sao redigidos; escopo, referencias, classificador epistemico,
    # versao da politica, contagem de evidencia e timestamp seguem audit-safe
    # pelo padrao preserved_field.
    "agent_identity_promotion_reviews": [
        "content",
        "decision",
        "reason",
    ],
    # I1: tabelas de identidade carimbadas por origin_relation_id. As colunas
    # REAL NOT NULL com CHECK (0.0..1.0) — certainty, tension_level e vividness
    # — nao aceitam '' nem NULL e ficam fora do mapa textual.
    "agent_identity_core": [
        "content",
        "stability_score",
        "supporting_conversation_ids",
        "emerged_in_relation_to",
        "source_refs_json",
        "provenance_json",
        "origin_participant_user_id",
    ],
    "agent_identity_contradictions": [
        "pole_a",
        "pole_b",
        "salience",
        "self_confidence",
        "external_feedback",
        "integration_attempts",
        "supporting_conversation_ids",
        "fed_to_rumination",
        "source_refs_json",
        "provenance_json",
        "origin_participant_user_id",
    ],
    # agent_relational_identity alimenta a composicao legada (identity_block);
    # salience (REAL NOT NULL CHECK) e relation_type ficam preservados.
    "agent_relational_identity": [
        "target",
        "identity_content",
        "discrepancy",
        "supporting_conversation_ids",
        "source_refs_json",
        "provenance_json",
        "origin_participant_user_id",
    ],
    "agent_possible_selves": [
        "description",
        "likelihood",
        "discrepancy",
        "motivational_impact",
        "emotional_valence",
        "conflicts_with",
        "aligns_with",
        "strategies",
        "source_refs_json",
        "provenance_json",
        "origin_participant_user_id",
    ],
    "archetype_conflicts": [
        "archetype1",
        "archetype2",
        "conflict_type",
        "description",
        "provenance_json",
        "tension_level",
    ],
    "full_analyses": [
        "user_name",
        "mbti",
        "dominant_archetypes",
        "full_analysis",
        "provenance_json",
    ],
    "external_research": [
        "topic",
        "source_url",
        "raw_excerpt",
        "synthesized_insight",
        "trigger_reason",
        "research_lens",
        "private_trigger_json",
        "public_finding",
        "source_refs_json",
        "provenance_json",
        "origin_participant_user_id",
    ],
    "knowledge_gaps": [
        "topic",
        "the_gap",
        "focus_terms_json",
        "source_reason",
        "public_question",
        "private_trigger_json",
        "closure_summary",
        "closure_journal_entry",
        "closure_evidence_json",
        "importance_score",
        "target_area",
        "target_scope",
        "source_refs_json",
        "provenance_json",
        "origin_participant_user_id",
        # Complemento R1: conteudo de questao candidata (interpretacao,
        # relevancia justificada, vinculos, veredito de sustentacao e
        # motivo de estado). ``question_kind``/``question_version`` sao
        # classificador e contador — audit-safe pelo padrao preserved_field.
        "question_state",
        "question_interpretation_json",
        "relevance_justification",
        "linked_unit_ids",
        "question_support_json",
        "question_state_reason",
    ],
    # Complemento R1: historico de revisoes das questoes — linha inteira
    # apagada com a Relation (``_ERASE_DELETE_TABLES``); o mapa cobre as
    # colunas de conteudo para o inventario de colunas sem decisao
    # continuar fechado (precedente das projecoes derivadas apagadas).
    "knowledge_gap_revisions": [
        "question_state",
        "reason",
        "snapshot_json",
    ],
    # R1b: unidades de conhecimento — conteudo consolidado e suas ancoras
    # sao conteudo privado da Relation; a linha tombstone (chave, kind,
    # estados, contadores) permanece para auditoria, como em knowledge_gaps.
    "knowledge_units": [
        "content",
        "source_refs_json",
        "provenance_json",
        "origin_participant_user_id",
    ],
    # R1c-1: projecao de recuperacao das unidades — linha inteira apagada
    # (``_ERASE_DELETE_TABLES``); o mapa cobre a coluna de conteudo para a
    # inventario de colunas sem decisao continuar fechado.
    "knowledge_unit_index": ["search_text"],
    # R1c (Complemento R1): projecao do vinculo versionado questao<->unidade
    # — linha inteira apagada com a Relation; o mapa cobre os
    # classificadores de estado do vinculo para o inventario continuar
    # fechado (mesmo precedente de ``question_state``).
    "knowledge_question_unit_links": ["link_state", "stale_reason"],
    # M2 (item 4): credencial de transporte — linha inteira apagada com a
    # Relation (``_ERASE_DELETE_TABLES``); o mapa cobre o hash do segredo
    # para o inventario de colunas sem decisao continuar fechado (mesmo
    # precedente das projecoes apagadas). O segredo bruto nunca e gravado.
    "transport_credentials": ["secret_hash"],
    "scholar_runs": [
        "topic",
        "history_excerpt",
        "result_summary",
        "error_message",
        "article_chars",
        "source_refs_json",
        "provenance_json",
        "origin_participant_user_id",
    ],
    "unesco_pilot_data": [
        "baseline_trait_challenge",
        "baseline_expectation",
        "extracted_archetype",
        "primary_cognitive_distortion",
        "qualitative_feedback",
        "baseline_stress_score",
        "post_test_stress_score",
        "dossier_accuracy_rating",
    ],
    # Criadas fora do init padrao do schema: pragma-aware, pulam quando
    # o banco nao as tem (mesma tolerancia do espelho do Work).
    "rumination_fragments": [
        "content",
        "context",
        "source_quote",
        "source_metadata_json",
        "emotional_weight",
        "tension_level",
        # Complemento R1: estado do registro de questoes candidatas e
        # derivado do material privado do fragmento (mesmo criterio de
        # ``question_state``/``link_state``) — redigido junto com ele.
        "question_promotion_state",
    ],
    "rumination_tensions": [
        "pole_a_content",
        "pole_b_content",
        "tension_description",
        "intensity",
        "maturity_score",
        "synthesis_symbol",
        "synthesis_question",
    ],
    "rumination_insights": [
        "full_message",
        "symbol_content",
        "question_content",
        "depth_score",
        "novelty_score",
        "user_engaged",
    ],
    "rumination_log": ["input_summary", "output_summary"],
    "relational_state": [
        "affective_tone_recent_json",
        "recurring_themes_json",
        "source_refs_json",
        "notes",
        "agent_stance",
        "cadence_baseline_hours",
        "silence_delta_hours",
    ],
    # Revisao P1 da PR #59: familias com conteudo explicitamente ligado
    # a Relation que estavam fora do inventario.
    "working_memory_items": ["title", "summary", "priority", "metadata_json"],
    "goal_threads": ["drive", "title", "objective"],
    "controlled_action_runs": ["summary", "evidence_json", "metadata_json"],
    "will_expressions": [
        "reason",
        "intent_json",
        "prepared_payload_json",
        "recovery_error",
    ],
    "will_phase_satisfactions": ["quality", "evidence_json", "integration_error"],
    "agent_availability_states": [
        "relational_reserve",
        "relational_reserve_max",
        "relational_reserve_threshold",
    ],
    "agent_meta_cognition_evaluations": [
        "resonance_score",
        "coherence_score",
        "biases_detected_json",
        "heuristic_adjustments_json",
        "recommendations_json",
        "summary",
    ],
    "agent_philosophical_essays": [
        "title",
        "thesis_statement",
        "epistemic_tension",
        "full_essay_markdown",
        "sources_cited_json",
        "philosophical_framework",
    ],
    "agent_theory_of_mind_snapshots": [
        "epistemic_state_json",
        "affective_trajectory_json",
        "relational_needs_json",
    ],
    "async_maturation_inbox": ["inbound_message_text", "notes"],
    "integrative_self_snapshots": [
        "influence_mode",
        "summary",
        "first_person_snapshot",
        "components_json",
        "limits_json",
        "metadata_json",
    ],
    "symbolic_triples": ["predicate", "confidence"],
    # R1a-2: fila de processamento. payload_json e last_error carregam
    # conteudo (identificadores/arquivos e texto de erro). queue_kind e
    # dedupe_key sao classificadores audit-safe (nao entram aqui).
    "processing_queue": ["payload_json", "last_error"],
    # Revisao r4 (Rodada 5): registros proativos carimbados com a Relation
    # (topic/insight/facts privados; INSERT de will_proactive_record).
    "proactive_approaches": [
        "topic_extracted",
        "autonomous_insight",
        "facts_used",
        "knowledge_domain",
        "archetype_primary",
        "archetype_secondary",
        "complexity_score",
    ],
    # Revisao r4 (Rodada 5): user_facts_v2 e a tabela ativa de fatos
    # (migracao v2); ganha relation_id pelo ALTER do schema central.
    "user_facts_v2": [
        "fact_category",
        "fact_type",
        "fact_attribute",
        "fact_value",
        "confidence",
        "context",
    ],
    # M1 (circuito minimo de interioridade): experiencias autorizadas e
    # elaboracoes carimbadas com a Relation. Ancoras/proveniencia tambem sao
    # conteudo privado da Relation (mesmo criterio de ``knowledge_gaps``) e o
    # estado de ciclo de vida segue o precedente de ``question_state``;
    # ``pending_review`` e marca de revisao derivada do material privado.
    "interiority_experiences": [
        "content",
        "source_refs_json",
        "anchor_support_json",
        "lifecycle_state",
        "refusal_reason",
        "pending_review",
    ],
    # M1: warnings registram ausencia/falha de voz derivada do material da
    # Relation; as ancoras (vereditos preservados) e o motivo de recusa seguem
    # o criterio acima. O ``subject`` e o assunto do pedido original, vinculado
    # a chave de idempotencia — tambem conteudo privado da Relation.
    "interiority_elaborations": [
        "subject",
        "source_refs_json",
        "anchor_support_json",
        "refusal_reason",
        "warnings_json",
    ],
    # M1: derivados do circuito com carimbo proprio de Relation (mesmo
    # padrao de ``rumination_fragments``). Estado de ciclo de vida, motivo e
    # texto/duracao das vozes sao conteudo; ``voice_kind`` (canto/
    # contracanto/coro) e classificador de enum audit-safe.
    "interiority_experience_events": ["from_state", "to_state", "reason"],
    "interiority_voices": [
        "content",
        "error_detail",
        "duration_ms",
        "source_refs_json",
        "provenance_json",
    ],
    # M3 host cycle refs and its per-Relation usage metrics are deleted with
    # the Relation; treat all non-classifier values as private in inventory.
    "interiority_mcp_cycles": [
        "cycle_ref", "intention", "result", "execution_confirmed", "need_met",
        "learning_incorporated",
    ],
    "interiority_mcp_events": ["duration_ms", "tokens", "cost"],
    "interiority_mcp_compositions": [
        "agent_instance", "relation_id", "participant_user_id", "idempotency_key",
        "request_hash", "status", "package_json",
    ],
    "interiority_mcp_host_anchors": ["host_operation", "operation_version"],
    "interiority_experience_tokens": ["token", "anchor_eligible", "anchor_stale"],
    "interiority_experience_anchor_refs": ["anchor_table", "anchor_row_id", "valid", "stale", "polarity_claims_json"],
    # PR #162: linhas inteiras apagadas com a Relation (``_ERASE_DELETE_TABLES``);
    # o mapa cobre os campos de conteudo para o inventario de colunas sem decisao.
    "fact_paraphrase_approvals": [
        "table_name",
        "fact_type",
        "fact_attribute",
        "new_value",
        "context",
        "confidence",
        "source_digest",
        "change_digest",
        "attestation_text",
    ],
    "fact_remediation_attestations": [
        "table_name",
        "match_mode",
        "paraphrase_attestation",
        "source_digest",
        "change_digest",
    ],
    # M2 (item 3): pedido de correcao/retratacao de material derivado e a
    # trilha de revisao dos impactos. O alegado (action/reason/referencias) e
    # a decisao final (state/motivo) sao conteudo da Relation (mesmo criterio
    # de `agent_identity_promotion_reviews`); escopo, papel, fonte imediata,
    # classificadores, revisor e timestamps seguem audit-safe pelo padrao
    # `preserved_field`.
    "derived_corrections": [
        "action",
        "reason",
        "source_refs_json",
    ],
    "derived_correction_impacts": [
        "state",
        "resolution_reason",
    ],
}


def _table_columns(cursor: sqlite3.Cursor, table: str) -> set:
    cursor.execute(f"PRAGMA table_info({table})")
    return {row[1] for row in cursor.fetchall()}


def _notnull_columns(cursor: sqlite3.Cursor, table: str) -> set:
    cursor.execute(f"PRAGMA table_info({table})")
    return {row[1] for row in cursor.fetchall() if row[3]}


def _table_exists(cursor: sqlite3.Cursor, table: str) -> bool:
    cursor.execute(
        "SELECT count(*) FROM sqlite_master WHERE type='table' AND name=?",
        (table,),
    )
    return bool(cursor.fetchone()[0])


def _child_link(
    cursor: sqlite3.Cursor, child: str, parent: str, via: str
):
    """Resolve o vinculo filha->pai pragma-aware (None quando ausente)."""
    if not _table_exists(cursor, child) or not _table_exists(cursor, parent):
        return None
    if via not in _table_columns(cursor, child):
        return None
    for fk in cursor.execute(f"PRAGMA foreign_key_list({child})").fetchall():
        # (id, seq, table, from, to, on_update, on_delete, match)
        if fk[2] == parent and fk[3] == via:
            parent_col = fk[4] or "id"
            if parent_col not in _table_columns(cursor, parent):
                return None
            parent_relation_col = _relation_column(cursor, parent)
            if parent_relation_col is None:
                return None
            return via, parent_col, parent_relation_col
    return None


def _relation_column(cursor: sqlite3.Cursor, table: str) -> Optional[str]:
    columns = _table_columns(cursor, table)
    for candidate in RELATION_COLUMNS:
        if candidate in columns:
            return candidate
    return None


def _parent_delete_link(
    cursor: sqlite3.Cursor, child: str, spec: Dict[str, str]
):
    """Resolve vinculo filha->pai para DELETE pragma-aware (sem exigir FK)."""
    parent = spec["parent"]
    via = spec["via"]
    if not _table_exists(cursor, child) or not _table_exists(cursor, parent):
        return None
    child_columns = _table_columns(cursor, child)
    if via not in child_columns:
        return None
    parent_columns = _table_columns(cursor, parent)
    parent_col = spec.get("parent_col", "id")
    if parent_col not in parent_columns:
        return None
    parent_relation_col = _relation_column(cursor, parent)
    if parent_relation_col is None:
        return None
    match_instance = (
        "agent_instance" in child_columns and "agent_instance" in parent_columns
    )
    return via, parent, parent_col, parent_relation_col, match_instance


def _replacement_for(field: str, notnull: set) -> str:
    return "''" if field in notnull else "NULL"


def _validate_relation_id(relation_id) -> str:
    relation_id = str(relation_id or "").strip()
    if not relation_id:
        raise ValueError("relation_id obrigatorio para expurgo")
    return relation_id


def _ensure_audit_table(cursor: sqlite3.Cursor) -> None:
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS relation_erase_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_key TEXT UNIQUE NOT NULL,
            relation_id TEXT,
            event_type TEXT NOT NULL,
            summary TEXT,
            counts_json TEXT,
            agent_instance TEXT,
            created_at DATETIME
        )
        """
    )


def erase_relation(conn: sqlite3.Connection, relation_id: str) -> Dict[str, int]:
    """Redige o conteudo fora do Work carimbado com a Relation.

    Retorna contagem de celulas redigidas por tabela; auditoria gravada
    em ``relation_erase_events`` antes do commit.
    """
    relation_id = _validate_relation_id(relation_id)
    cursor = conn.cursor()
    counts: Dict[str, int] = {}

    for table, fields in _ERASE_FIELDS.items():
        if not _table_exists(cursor, table):
            continue
        if table in _ERASE_DELETE_TABLES:
            # Conteudo em coluna parte de UNIQUE: redigir a '' colidiria
            # entre linhas vivas da mesma Relation — a linha inteira e
            # apagada abaixo, com contagem auditada.
            continue
        relation_col = _relation_column(cursor, table)
        if relation_col is None:
            continue
        columns = _table_columns(cursor, table)
        notnull = _notnull_columns(cursor, table)
        table_changes = 0
        for field in fields:
            if field not in columns:
                continue
            replacement = _replacement_for(field, notnull)
            if replacement == "NULL":
                predicate = f"{field} IS NOT NULL"
            else:
                predicate = f"{field} IS NOT NULL AND {field} <> {replacement}"
            cursor.execute(
                f"UPDATE {table} SET {field} = {replacement} "
                f"WHERE {relation_col} = ? AND {predicate}",
                (relation_id,),
            )
            table_changes += cursor.rowcount if cursor.rowcount > 0 else 0
        if table_changes:
            counts[table] = counts.get(table, 0) + table_changes

    # Vinculos indiretos: conteudo de filhas sem coluna de Relation,
    # alcancado pelo id do pai carimbado (pragma-aware).
    for child, spec in _ERASE_VIA_PARENT.items():
        link = _child_link(cursor, child, spec["parent"], spec["via"])
        if link is None:
            continue
        via_col, parent_col, parent_relation_col = link
        parent = spec["parent"]
        columns = _table_columns(cursor, child)
        notnull = _notnull_columns(cursor, child)
        child_changes = 0
        for field in _ERASE_CHILD_FIELDS.get(child, []):
            if field not in columns:
                continue
            replacement = _replacement_for(field, notnull)
            if replacement == "NULL":
                predicate = f"{field} IS NOT NULL"
            else:
                predicate = f"{field} IS NOT NULL AND {field} <> {replacement}"
            cursor.execute(
                f"UPDATE {child} SET {field} = {replacement} "
                f"WHERE {via_col} IN ("
                f"SELECT {parent_col} FROM {parent}"
                f" WHERE {parent_relation_col} = ?) AND {predicate}",
                (relation_id,),
            )
            child_changes += cursor.rowcount if cursor.rowcount > 0 else 0
        if child_changes:
            counts[child] = counts.get(child, 0) + child_changes

    # Escopo por carimbo de chave: a Relation e identificada pelo formato
    # deterministico da propria tabela (scope_key = "relation:<id>").
    # Linhas fora do escopo (ex.: "global") nunca sao tocadas.
    for table, spec in _ERASE_VIA_SCOPE_KEY.items():
        if not _table_exists(cursor, table):
            continue
        columns = _table_columns(cursor, table)
        notnull = _notnull_columns(cursor, table)
        table_changes = 0
        for field in spec["fields"]:
            if field not in columns:
                continue
            replacement = _replacement_for(field, notnull)
            if replacement == "NULL":
                predicate = f"{field} IS NOT NULL"
            else:
                predicate = f"{field} IS NOT NULL AND {field} <> {replacement}"
            cursor.execute(
                f"UPDATE {table} SET {field} = {replacement} "
                f"WHERE {spec['scope_col']} = ? AND {predicate}",
                (f"{spec['prefix']}{relation_id}",),
            )
            table_changes += cursor.rowcount if cursor.rowcount > 0 else 0
        if table_changes:
            counts[table] = counts.get(table, 0) + table_changes

    # Conteudo em coluna parte de restricao UNIQUE: redacao a '' colidiria
    # entre linhas da mesma Relation — apaga a linha da Relation inteira.
    for table in _ERASE_DELETE_TABLES:
        if not _table_exists(cursor, table):
            continue
        relation_col = _relation_column(cursor, table)
        if relation_col is None:
            continue
        cursor.execute(
            f"DELETE FROM {table} WHERE {relation_col} = ?", (relation_id,)
        )
        if cursor.rowcount > 0:
            counts[table] = counts.get(table, 0) + cursor.rowcount

    # Filhas sem coluna de Relation cujas linhas inteiras morrem com o pai
    # carimbado (ex.: will_delivery_outbox ligada a will_expressions).
    for child, spec in _ERASE_DELETE_VIA_PARENT.items():
        link = _parent_delete_link(cursor, child, spec)
        if link is None:
            continue
        via_col, parent, parent_col, parent_relation_col, match_instance = link
        instance_clause = (
            f" AND p.agent_instance = {child}.agent_instance"
            if match_instance
            else ""
        )
        cursor.execute(
            f"DELETE FROM {child} WHERE EXISTS ("
            f"SELECT 1 FROM {parent} p "
            f"WHERE p.{parent_col} = {child}.{via_col}"
            f"{instance_clause} "
            f"AND p.{parent_relation_col} = ?)",
            (relation_id,),
        )
        if cursor.rowcount > 0:
            counts[child] = counts.get(child, 0) + cursor.rowcount

    _ensure_audit_table(cursor)
    _audit_erase(conn, relation_id, counts)
    conn.commit()
    return counts


def verify_relation_erase(
    conn: sqlite3.Connection, relation_id: str
) -> Dict[str, Dict[str, int]]:
    """Conta celulas de conteudo restantes por tabela/campo da Relation.

    Expurgo limpo retorna apenas {}; qualquer valor acima de zero indica
    conteudo que sobreviveu.
    """
    relation_id = _validate_relation_id(relation_id)
    cursor = conn.cursor()
    remaining: Dict[str, Dict[str, int]] = {}

    for table, fields in _ERASE_FIELDS.items():
        if not _table_exists(cursor, table):
            continue
        relation_col = _relation_column(cursor, table)
        if relation_col is None:
            continue
        columns = _table_columns(cursor, table)
        notnull = _notnull_columns(cursor, table)
        table_remaining: Dict[str, int] = {}
        for field in fields:
            if field not in columns:
                continue
            replacement = _replacement_for(field, notnull)
            if replacement == "NULL":
                predicate = f"{field} IS NOT NULL"
            else:
                predicate = f"{field} IS NOT NULL AND {field} <> {replacement}"
            cursor.execute(
                f"SELECT COUNT(*) FROM {table} "
                f"WHERE {relation_col} = ? AND {predicate}",
                (relation_id,),
            )
            table_remaining[field] = int(cursor.fetchone()[0])
        if any(table_remaining.values()):
            remaining[table] = table_remaining

    # Vinculos indiretos: mesmo criterio do expurgo, via id do pai.
    for child, spec in _ERASE_VIA_PARENT.items():
        link = _child_link(cursor, child, spec["parent"], spec["via"])
        if link is None:
            continue
        via_col, parent_col, parent_relation_col = link
        parent = spec["parent"]
        columns = _table_columns(cursor, child)
        notnull = _notnull_columns(cursor, child)
        table_remaining: Dict[str, int] = {}
        for field in _ERASE_CHILD_FIELDS.get(child, []):
            if field not in columns:
                continue
            replacement = _replacement_for(field, notnull)
            if replacement == "NULL":
                predicate = f"{field} IS NOT NULL"
            else:
                predicate = f"{field} IS NOT NULL AND {field} <> {replacement}"
            cursor.execute(
                f"SELECT COUNT(*) FROM {child} WHERE {via_col} IN ("
                f"SELECT {parent_col} FROM {parent}"
                f" WHERE {parent_relation_col} = ?) AND {predicate}",
                (relation_id,),
            )
            table_remaining[field] = int(cursor.fetchone()[0])
        if any(table_remaining.values()):
            remaining[child] = table_remaining

    # Escopo por carimbo de chave (scope_key = "relation:<id>").
    for table, spec in _ERASE_VIA_SCOPE_KEY.items():
        if not _table_exists(cursor, table):
            continue
        columns = _table_columns(cursor, table)
        notnull = _notnull_columns(cursor, table)
        table_remaining: Dict[str, int] = {}
        for field in spec["fields"]:
            if field not in columns:
                continue
            replacement = _replacement_for(field, notnull)
            if replacement == "NULL":
                predicate = f"{field} IS NOT NULL"
            else:
                predicate = f"{field} IS NOT NULL AND {field} <> {replacement}"
            cursor.execute(
                f"SELECT COUNT(*) FROM {table} WHERE {spec['scope_col']} = ?"
                f" AND {predicate}",
                (f"{spec['prefix']}{relation_id}",),
            )
            count = int(cursor.fetchone()[0])
            if count:
                table_remaining[field] = count
        if any(table_remaining.values()):
            remaining[table] = table_remaining

    # Linhas apagadas por restricao UNIQUE: qualquer restante da Relation
    # e sobrevivencia.
    for table in _ERASE_DELETE_TABLES:
        if not _table_exists(cursor, table):
            continue
        relation_col = _relation_column(cursor, table)
        if relation_col is None:
            continue
        cursor.execute(
            f"SELECT COUNT(*) FROM {table} WHERE {relation_col} = ?",
            (relation_id,),
        )
        rows = int(cursor.fetchone()[0])
        if rows:
            remaining[table] = {"rows": rows}

    # Linhas filhas apagadas via pai: qualquer sobrevivente da Relation
    # falha a verificacao.
    for child, spec in _ERASE_DELETE_VIA_PARENT.items():
        link = _parent_delete_link(cursor, child, spec)
        if link is None:
            continue
        via_col, parent, parent_col, parent_relation_col, match_instance = link
        instance_clause = (
            f" AND p.agent_instance = {child}.agent_instance"
            if match_instance
            else ""
        )
        cursor.execute(
            f"SELECT COUNT(*) FROM {child} WHERE EXISTS ("
            f"SELECT 1 FROM {parent} p "
            f"WHERE p.{parent_col} = {child}.{via_col}"
            f"{instance_clause} "
            f"AND p.{parent_relation_col} = ?)",
            (relation_id,),
        )
        rows = int(cursor.fetchone()[0])
        if rows:
            remaining[child] = {"rows": rows}
    return remaining


def erase_is_clean(remaining: Dict[str, Dict[str, int]]) -> bool:
    """True quando nenhum campo de conteudo sobreviveu ao expurgo."""
    return all(
        count == 0 for fields in remaining.values() for count in fields.values()
    )


def _audit_erase(
    conn: sqlite3.Connection, relation_id: str, counts: Dict[str, int]
) -> None:
    cursor = conn.cursor()
    event_key = f"erase_relation:{relation_id}:{datetime.now(timezone.utc).isoformat()}"
    base = ["event_key", "relation_id", "event_type", "summary", "counts_json"]
    values = [
        event_key,
        relation_id,
        "erase_relation",
        f"Expurgo verificavel fora do Work para relation {relation_id}",
        json.dumps(counts, ensure_ascii=False, sort_keys=True),
    ]
    columns = _table_columns(cursor, "relation_erase_events")
    if "agent_instance" in columns:
        from work.tenancy import current_agent_instance

        base.append("agent_instance")
        values.append(current_agent_instance(conn))
    if "created_at" in columns:
        base.append("created_at")
        values.append(datetime.now(timezone.utc).isoformat())
    placeholders = ", ".join("?" for _ in values)
    cursor.execute(
        f"INSERT OR IGNORE INTO relation_erase_events ({', '.join(base)}) "
        f"VALUES ({placeholders})",
        tuple(values),
    )
