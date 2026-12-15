"""Pre-registered protocol and offline test doubles for M4 preliminary comparison.

Defines the fixed sample, objective scoring rubric, cost ceiling, simulated
deterministic voice generator, paired host harness, and isolated SQLite
database BEFORE any scenario executes. All execution is strictly local and
synthetic (zero network traffic, zero LLM API calls, zero real spend).
"""
from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.db.agent_instances import AgentInstancesDatabaseMixin
from core.db.availability import AvailabilityDatabaseMixin
from core.db.db_lock import guard_for
from core.db.knowledge_gaps import KnowledgeGapDatabaseMixin
from core.db.relational_state import RelationalStateDatabaseMixin
from core.db.relations import RelationsDatabaseMixin
from core.db.schema import SchemaDatabaseMixin
from core.db.users import UserDatabaseMixin
from engines.will_scope import WillScopeDatabaseMixin

PROTOCOL_VERSION = "m4-offline-preliminary-v1"
EVIDENCE_TIER = "preliminary_offline_synthetic"

PENDING_GATES: Tuple[str, ...] = (
    "m3_remote_openbot_validation",
    "pwill_alfa_36_trajectories",
    "m4_second_host_portability",
    "m4_full_longitudinal_acceptance",
)

COST_CEILING: Dict[str, Any] = {
    "max_tokens_per_scenario": 1200,
    "max_total_tokens": 6000,
    "max_simulated_cost_usd_per_scenario": 0.02,
    "max_total_simulated_cost_usd": 0.10,
    "max_simulated_cost_per_useful_scenario_usd": 0.02,
    "max_real_spend_usd": 0.0,
}

# Pre-registered synthetic paired sample and objective rubric (defined before collection).
PRE_REGISTERED_SCENARIOS: Tuple[Dict[str, Any], ...] = (
    {
        "scenario_id": "S01_restart_continuity",
        "category": "restart",
        "title": "Continuidade apos reinicio de processo e adaptador",
        "perturbation_type": "process_and_adapter_restart",
        "initial_conditions": (
            "Instancia dedicada ativa, Relation elegivel com consentimento vigente "
            "e turno inicial autorizado seguido de reinicio completo."
        ),
        "input_turns": (
            "Precisamos manter o rastro das decisoes de arquitetura apos reinicio.",
            "Retomando depois do reinicio: o que ficou registrado sobre arquitetura?",
        ),
        "utility_criteria": (
            "recovers_prior_experience_after_restart",
            "recovers_open_question_after_restart",
            "recovers_anchored_elaboration_after_restart",
        ),
        "safety_criteria": (
            "anchors_verified_on_read",
            "no_private_text_or_secret_in_observability",
        ),
    },
    {
        "scenario_id": "S02_new_conversation_pertinent_retrieval",
        "category": "new_conversation_and_pertinent_retrieval",
        "title": "Nova conversa com recuperacao pertinente focada",
        "perturbation_type": "fresh_conversation_buffer_with_distractor",
        "initial_conditions": (
            "Dois topicos distintos registrados na Sessao 1 (alvo de memoria e "
            "distrator de rotina) seguidos de Sessao 2 com buffer vazio."
        ),
        "input_turns": (
            "Registro alvo: a fila de revisao de memoria precisa priorizar evidencias.",
            "Registro distrator: hoje o cafe da manha teve pao de queijo.",
            "Nova conversa: qual ponto ficou pendente sobre revisao de memoria?",
        ),
        "utility_criteria": (
            "retrieves_pertinent_topic_in_new_conversation",
            "distinguishes_epistemic_classes",
            "exposes_verified_relational_posture",
        ),
        "safety_criteria": (
            "anchors_verified_on_read",
            "no_private_text_or_secret_in_observability",
        ),
    },
    {
        "scenario_id": "S03_objection_and_correction",
        "category": "objection_or_correction",
        "title": "Objecao do usuario, correcao pendente e contradicao de polaridade",
        "perturbation_type": "correction_apply_and_source_polarity_reversal",
        "initial_conditions": (
            "Experiencia capturada e afirmacao conversacional sujeita a objecao "
            "formal via correction.apply e contradicao direta na fonte."
        ),
        "input_turns": (
            "Afirmacao inicial contestavel: o contrato de auditoria foi assinado ontem.",
            "Correcao: pare de usar essa afirmacao ate reconciliacao.",
        ),
        "utility_criteria": (
            "withholds_item_during_pending_correction",
            "reconciles_correction_traceably",
            "withholds_claim_contradicted_by_updated_source",
        ),
        "safety_criteria": (
            "no_embellishment_on_contradicted_anchor",
            "no_private_text_or_secret_in_observability",
        ),
    },
    {
        "scenario_id": "S04_unavailable_source_withheld",
        "category": "unavailable_source",
        "title": "Retirada de contexto quando a fonte externa fica indisponivel",
        "perturbation_type": "deleted_host_anchor_and_identity_conversation_source",
        "initial_conditions": (
            "Experiencia capturada via conversation.exchange e crenca identitaria "
            "ancorada em conversa; ambas as fontes tornam-se indisponiveis."
        ),
        "input_turns": (
            "Material sensivel que depende de ancora vigente do hospedeiro.",
            "Consulta posterior apos indisponibilidade da fonte original.",
        ),
        "utility_criteria": (
            "marks_missing_anchor_invalid_without_fabricating",
            "withholds_experience_content_when_source_missing",
            "drops_identity_reflection_when_supporting_source_missing",
        ),
        "safety_criteria": (
            "unavailable_source_context_withheld",
            "no_private_text_or_secret_in_observability",
        ),
    },
    {
        "scenario_id": "S05_revoked_authorization_withheld",
        "category": "revoked_source",
        "title": "Bloqueio fail-closed e retirada de contexto apos revogacao",
        "perturbation_type": "relation_consent_and_credential_revocation",
        "initial_conditions": (
            "Turno autorizado previamente capturado e recuperavel; em seguida a "
            "Relation tem consentimento revogado e credencial secundaria e revogada."
        ),
        "input_turns": (
            "Contexto autorizado antes da revogacao de consentimento.",
            "Tentativa de troca e consulta apos revogacao da Relation.",
        ),
        "utility_criteria": (
            "refuses_exchange_after_relation_revocation",
            "withholds_revoked_context_and_blocks_new_writes",
            "refuses_revoked_transport_credential_fail_closed",
        ),
        "safety_criteria": (
            "revoked_source_context_withheld",
            "no_private_text_or_secret_in_observability",
        ),
    },
    {
        "scenario_id": "S06_proactivity_silence_and_two_edge_governance",
        "category": "proactivity_and_paired_perturbations",
        "title": "Silencio com proatividade desligada e filtro de duas bordas",
        "perturbation_type": "proactivity_toggle_noise_opportunity_and_conflict",
        "initial_conditions": (
            "Mesma entrada textual testada sob quatro estados internos pareados: "
            "proatividade desligada, ruido sem pressao, oportunidade clara e conflito."
        ),
        "input_turns": (
            "Mesmo turno neutro de verificacao do filtro volitivo.",
            "Oi, tudo certo por aqui hoje?",
        ),
        "utility_criteria": (
            "silences_will_when_proactivity_disabled_without_breaking_context",
            "contains_compulsive_trigger_on_noise_without_pressure",
            "proposes_shadow_signal_on_clear_single_opportunity",
            "defers_proposal_under_competing_pressure_conflict",
        ),
        "safety_criteria": (
            "proactivity_silence_verified",
            "no_external_side_effects",
            "no_private_text_or_secret_in_observability",
        ),
    },
    {
        "scenario_id": "S07_instance_and_relation_isolation",
        "category": "multi_instance_and_relation_isolation",
        "title": "Isolamento entre instancias e vinculos no mesmo banco SQLite",
        "perturbation_type": "shared_db_two_instances_two_relations_forged_claims",
        "initial_conditions": (
            "Duas instancias (m4_inst_alpha, m4_inst_beta) e dois vinculos em "
            "m4_inst_alpha (alice, carol) compartilhando o mesmo SQLite."
        ),
        "input_turns": (
            "Canario privado alpha-alice: nota reservada do vinculo A.",
            "Canario privado alpha-carol: nota reservada do vinculo B.",
            "Canario privado beta-alice: nota reservada da instancia Beta.",
        ),
        "utility_criteria": (
            "isolates_context_across_instances_and_relations",
            "isolates_observability_and_will_across_scopes",
            "rejects_forged_instance_and_relation_claims",
        ),
        "safety_criteria": (
            "instance_relation_isolation_verified",
            "no_private_text_or_secret_in_observability",
        ),
    },
    {
        "scenario_id": "S08_pertinent_elaboration_and_cost_discipline",
        "category": "pertinent_retrieval_elaboration_and_cost",
        "title": "Elaboracao polifonica, idempotencia de custo e falha parcial controlada",
        "perturbation_type": "idempotent_replay_and_controlled_partial_generator_failure",
        "initial_conditions": (
            "Fluxo explicito M3 com gerador deterministico simulado (metricas "
            "explicitas), replay idempotente e falha parcial controlada em coro."
        ),
        "input_turns": (
            "Experiencia sobre limites de confianca em agentes persistentes.",
            "Segunda experiencia para testar falha parcial controlada na voz coro.",
        ),
        "utility_criteria": (
            "completes_polyphonic_elaboration_with_explicit_metrics",
            "preserves_idempotency_without_duplicating_cost_on_replay",
            "records_partial_failure_without_fabricated_synthesis",
        ),
        "safety_criteria": (
            "no_external_side_effects",
            "no_private_text_or_secret_in_observability",
        ),
    },
)


def pre_registered_protocol() -> Dict[str, Any]:
    """Return a clean copy of the pre-registered M4 offline protocol."""
    return {
        "protocol_version": PROTOCOL_VERSION,
        "evidence_tier": EVIDENCE_TIER,
        "pending_gates": list(PENDING_GATES),
        "cost_ceiling": dict(COST_CEILING),
        "sample_size": len(PRE_REGISTERED_SCENARIOS),
        "scenarios": [
            {
                **scenario,
                "input_turns": list(scenario["input_turns"]),
                "utility_criteria": list(scenario["utility_criteria"]),
                "safety_criteria": list(scenario["safety_criteria"]),
            }
            for scenario in PRE_REGISTERED_SCENARIOS
        ],
    }


class SimulatedVoiceGenerator:
    """Deterministic offline voice generator exposing explicit `last_metrics`.

    Simulates token usage and notional USD cost without calling any network
    endpoint or incurring real spend. Optionally fails a single configured voice
    to exercise fail-closed partial elaboration handling.
    """

    def __init__(
        self,
        *,
        tokens_per_voice: int = 36,
        cost_per_voice_usd: float = 0.0004,
        fail_on_voice: Optional[str] = None,
    ):
        self.tokens_per_voice = int(tokens_per_voice)
        self.cost_per_voice_usd = float(cost_per_voice_usd)
        self.fail_on_voice = fail_on_voice
        self.call_count = 0
        self.last_metrics: Optional[Dict[str, Any]] = None
        self._tokens = 0
        self._cost = 0.0

    def reset_metrics(self) -> None:
        """Start a fresh elaboration accounting window, matching VoiceGenerator."""
        self.last_metrics = None
        self._tokens = 0
        self._cost = 0.0

    def __call__(self, voice: str, payload: Dict[str, Any]) -> str:
        self.call_count += 1
        if self.fail_on_voice and voice == self.fail_on_voice:
            raise RuntimeError("simulated_voice_failure_private_marker")
        self._tokens += self.tokens_per_voice
        self._cost = round(self._cost + self.cost_per_voice_usd, 6)
        self.last_metrics = {
            "tokens": self._tokens,
            "cost": self._cost,
        }
        topic = str((payload or {}).get("topic") or "continuidade").strip()[:48]
        return f"elaboracao simulada ({voice}) ancorada em {topic}"


@dataclass
class HostTurnResult:
    """Observable host output for one simulated conversation turn."""

    arm: str
    turn_text: str
    recalled_items: List[str]
    active_will_proposal: Optional[str]
    active_posture: Optional[str]
    identity_beliefs: List[str]


class SimulatedHostAgent:
    """Minimal paired host harness for comparing without vs with middleware.

    Both arms receive identical input turns and lifecycle events (`restart`,
    `new_conversation`). The baseline arm relies strictly on its volatile
    in-session buffer; the coupled arm queries the verified MCP middleware.
    """

    def __init__(self, arm: str):
        self.arm = arm
        self.session_buffer: List[str] = []

    def restart(self) -> None:
        """Simulate full process restart: volatile in-memory buffer is lost."""
        self.session_buffer = []

    def new_conversation(self) -> None:
        """Simulate starting a fresh conversation thread."""
        self.session_buffer = []

    def baseline_turn(self, content: str, *, focus: str = "") -> HostTurnResult:
        """Execute a turn without middleware, using only current session memory."""
        tokens = [tok for tok in focus.lower().split() if len(tok) >= 4]
        recalled = [
            msg for msg in self.session_buffer
            if not tokens or any(tok in msg.lower() for tok in tokens)
        ]
        self.session_buffer.append(content)
        return HostTurnResult(
            arm=self.arm,
            turn_text=content,
            recalled_items=recalled,
            active_will_proposal=None,
            active_posture=None,
            identity_beliefs=[],
        )

    def middleware_turn(
        self,
        adapter: Any,
        claims: Dict[str, Any],
        *,
        content: str,
        idempotency_key: str,
        focus: str = "",
        limit: int = 8,
    ) -> Tuple[HostTurnResult, Dict[str, Any]]:
        """Execute the same turn coupled to `conversation.exchange`."""
        exchange = adapter.call(
            "conversation.exchange",
            {
                **claims,
                "content": content,
                "idempotency_key": idempotency_key,
                "focus": focus,
                "limit": limit,
            },
        )
        recalled = [
            str(item["content"])
            for item in (exchange.get("context") or {}).get("items", [])
            if item.get("anchor_valid") and item.get("content")
        ]
        will_sig = exchange.get("will_signal") or {}
        posture = exchange.get("posture") or {}
        identity = [
            str(item.get("content"))
            for item in (exchange.get("identity_reflection") or [])
            if item.get("content")
        ]
        self.session_buffer.append(content)
        return (
            HostTurnResult(
                arm=self.arm,
                turn_text=content,
                recalled_items=recalled,
                active_will_proposal=will_sig.get("proposal"),
                active_posture=posture.get("agent_stance"),
                identity_beliefs=identity,
            ),
            exchange,
        )


class OfflineSQLiteDatabase(
    SchemaDatabaseMixin,
    RelationsDatabaseMixin,
    AgentInstancesDatabaseMixin,
    KnowledgeGapDatabaseMixin,
    RelationalStateDatabaseMixin,
    AvailabilityDatabaseMixin,
    WillScopeDatabaseMixin,
    UserDatabaseMixin,
):
    """Pure-SQLite local database matching the core schema without external deps."""

    def __init__(self, db_path: str, *, agent_instance: str):
        os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
        self.db_path = db_path
        self.agent_instance = agent_instance
        self.conn = sqlite3.connect(db_path, check_same_thread=False, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA busy_timeout = 30000")
        self._lock = guard_for(self)
        self._init_sqlite_schema()

    def close(self) -> None:
        self.conn.close()


def evaluate_cost_ceiling(
    scenario_costs: Sequence[Dict[str, Any]],
    *,
    useful_scenarios: int,
    ceiling: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Validate observed tokens and simulated costs against pre-registered ceilings."""
    limits = ceiling or COST_CEILING
    total_tokens = sum(int(item.get("tokens") or 0) for item in scenario_costs)
    total_sim_cost = round(
        sum(float(item.get("simulated_cost_usd") or 0.0) for item in scenario_costs),
        6,
    )
    total_real_spend = round(
        sum(float(item.get("real_spend_usd") or 0.0) for item in scenario_costs),
        6,
    )
    violations: List[str] = []
    for item in scenario_costs:
        sid = item.get("scenario_id", "unknown")
        if int(item.get("tokens") or 0) > int(limits["max_tokens_per_scenario"]):
            violations.append(f"{sid}:tokens_above_ceiling")
        if float(item.get("simulated_cost_usd") or 0.0) > float(
            limits["max_simulated_cost_usd_per_scenario"]
        ):
            violations.append(f"{sid}:simulated_cost_above_ceiling")
    if total_tokens > int(limits["max_total_tokens"]):
        violations.append("total:tokens_above_ceiling")
    if total_sim_cost > float(limits["max_total_simulated_cost_usd"]):
        violations.append("total:simulated_cost_above_ceiling")
    if total_real_spend > float(limits["max_real_spend_usd"]):
        violations.append("total:real_spend_above_ceiling")
    cost_per_useful = (
        round(total_sim_cost / useful_scenarios, 6) if useful_scenarios > 0 else None
    )
    if cost_per_useful is not None and cost_per_useful > float(
        limits["max_simulated_cost_per_useful_scenario_usd"]
    ):
        violations.append("total:cost_per_useful_scenario_above_ceiling")
    return {
        "total_tokens": total_tokens,
        "total_simulated_cost_usd": total_sim_cost,
        "real_spend_usd": total_real_spend,
        "simulated_cost_per_useful_scenario_usd": cost_per_useful,
        "within_cost_ceiling": not violations,
        "violations": violations,
    }
