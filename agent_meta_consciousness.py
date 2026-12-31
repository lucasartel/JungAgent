"""
agent_meta_consciousness.py

Leitura metaconsciente do devir do agente.

Nao corrige a identidade por codigo. Apenas registra uma leitura curta e
historica de como o Jung esta se tornando o que esta se tornando.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from core.db.db_lock import db_write

from engines.interiority_derived_guard import (
    DERIVED_META,
    exclusion_clause,
)
from instance_config import AGENT_INSTANCE
from llm_providers import get_llm_response

logger = logging.getLogger(__name__)


class AgentMetaConsciousnessEngine:
    def __init__(self, db_manager, agent_instance: Optional[str] = None):
        self.db = db_manager
        self.agent_instance = str(
            (agent_instance or "").strip()
            or (getattr(db_manager, "agent_instance", None) or "").strip()
            or AGENT_INSTANCE
        ).strip()
        self._rumination_derivative_refs: set = set()
        self.experience_derivatives_read = 0
        self._inherited_derivatives = 0
        self._derived_dependency_refs: set = set()

    def _query_scope(self, user_id: str):
        from core.db.relation_scope import resolve_relation_query_scope

        return resolve_relation_query_scope(
            self.db,
            user_id,
            agent_instance=self.agent_instance,
            bound_instance=self.agent_instance,
        )

    def _truncate(self, text: str, limit: int = 220) -> str:
        cleaned = " ".join((text or "").strip().split())
        if len(cleaned) <= limit:
            return cleaned
        return cleaned[: limit - 3].rstrip(" ,.;:") + "..."

    def _extract_json(self, raw_text: str) -> Dict[str, Any]:
        cleaned = (raw_text or "").strip()
        if cleaned.startswith("```json"):
            cleaned = cleaned[7:]
        elif cleaned.startswith("```"):
            cleaned = cleaned[3:]
        if cleaned.endswith("```"):
            cleaned = cleaned[:-3]
        cleaned = cleaned.strip()

        try:
            return json.loads(cleaned)
        except Exception:
            pass

        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end != -1 and end > start:
            try:
                return json.loads(cleaned[start : end + 1])
            except Exception:
                return {}
        return {}

    def _instance_read_scope(self, cursor, table: str):
        from engines.will_scope import resolve_instance, table_columns

        if "agent_instance" not in table_columns(cursor, table):
            return "", []
        return " AND (agent_instance = ? OR agent_instance IS NULL)", [
            resolve_instance(self.agent_instance)
        ]

    def _recent_conversations(self, user_id: str, limit: int = 3) -> List[Dict[str, str]]:
        scope = self._query_scope(user_id)
        clause, clause_params = scope.sql(("id", "user_id", "relation_id"))
        cursor = self.db.conn.cursor()
        instance_clause, instance_params = self._instance_read_scope(cursor, "conversations")
        cursor.execute(
            f"""
            SELECT user_input, ai_response, timestamp
            FROM conversations
            WHERE user_id = ?{instance_clause}{clause}
            ORDER BY timestamp DESC
            LIMIT ?
            """,
            (user_id, *instance_params, *clause_params, limit),
        )
        items: List[Dict[str, str]] = []
        for row in cursor.fetchall():
            items.append(
                {
                    "user_input": self._truncate(row["user_input"], 160),
                    "ai_response": self._truncate(row["ai_response"], 160),
                    "timestamp": row["timestamp"],
                }
            )
        return list(reversed(items))

    def _recent_rumination_insights(self, user_id: str, limit: int = 3) -> List[str]:
        scope = self._query_scope(user_id)
        clause, clause_params = scope.sql(("id", "user_id", "relation_id"))
        cursor = self.db.conn.cursor()
        instance_clause, instance_params = self._instance_read_scope(
            cursor, "rumination_insights"
        )
        # A2.5: insights derived from a retracted/corrected/erased MCP experience
        # never enter the meta prompt; the ids of the experience-derived ones that
        # do are kept (outside the prompt) so a later retraction withholds the reading.
        from engines import rumination_experience_retention as retention

        held_sql, held_params = retention.reader_exclusion(
            self.db, self.agent_instance, "insights")
        cursor.execute(
            f"""
            SELECT id, full_message
            FROM rumination_insights
            WHERE user_id = ?{instance_clause}{clause}{held_sql}
            ORDER BY id DESC
            LIMIT ?
            """,
            (user_id, *instance_params, *clause_params, *held_params, limit),
        )
        rows = [row for row in cursor.fetchall() if row["full_message"]]
        self._rumination_derivative_refs.update(retention.derivative_refs(
            self.db, self.agent_instance, "insights", [row["id"] for row in rows]))
        return [self._truncate(row["full_message"], 200) for row in rows]

    def _recent_artworks(self, user_id: str, limit: int = 3) -> List[Dict[str, Any]]:
        """
        Busca obras de arte recentes do módulo Art/Hobby.
        Retorna lista vazia se a tabela não existir.
        """
        scope = self._query_scope(user_id)
        # Corte D (T1-1b): com a coluna na lista o escopo passa a valer —
        # Relation estrita (quarentena para NULL, 1 = 0 quando negado).
        clause, clause_params = scope.sql(
            ("id", "user_id", "agent_instance", "relation_id")
        )
        cursor = self.db.conn.cursor()
        # Review P2 da PR #58: .sql() só trata Relation — a instância
        # entra explícita (mesma composição de _fetch_will_states).
        from engines.will_scope import instance_where_clause

        instance_clause, instance_params = instance_where_clause(
            cursor, "agent_hobby_artifacts", self.agent_instance
        )
        try:
            cursor.execute(
                f"""
                SELECT
                    title,
                    cycle_id,
                    summary,
                    provider,
                    critique_summary,
                    critique_json,
                    created_at
                FROM agent_hobby_artifacts
                WHERE user_id = ?{instance_clause}{clause}
                ORDER BY created_at DESC, id DESC
                LIMIT ?
                """,
                (user_id, *instance_params, *clause_params, limit),
            )
            items: List[Dict[str, Any]] = []
            for row in cursor.fetchall():
                critique_payload = self._extract_json(row["critique_json"] or "")
                symbolic_reading = critique_payload.get("symbolic_reading")
                verdict = critique_payload.get("verdict")
                items.append(
                    {
                        "title": self._truncate(row["title"], 120),
                        "cycle_id": row["cycle_id"],
                        "summary": self._truncate(row["summary"], 180),
                        "critique": self._truncate(row["critique_summary"], 160),
                        "symbolic_reading": self._truncate(symbolic_reading, 160),
                        "verdict": self._truncate(verdict, 80),
                        "fit_score": critique_payload.get("fit_score"),
                        "provider": row["provider"],
                        "created_at": row["created_at"],
                    }
                )
            return items
        except ValueError:
            # Sentinela de escopo/consentimento: recusa, nunca vira lista vazia silenciosa.
            raise
        except Exception as exc:
            # Tabela ou colunas podem não existir ainda
            logger.debug("Meta-consciousness: art/hobby memory unavailable: %s", exc)
            return []

    def _recent_loop_results(self, limit: int = 6) -> List[Dict[str, str]]:
        cursor = self.db.conn.cursor()
        cursor.execute(
            """
            SELECT cycle_id, phase, status, output_summary, created_at
            FROM consciousness_loop_phase_results
            WHERE agent_instance = ?
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (self.agent_instance, limit),
        )
        return [
            {
                "cycle_id": row["cycle_id"],
                "phase": row["phase"],
                "status": row["status"],
                "output_summary": self._truncate(row["output_summary"], 180),
                "created_at": row["created_at"],
            }
            for row in cursor.fetchall()
        ]

    def _latest_will(self, user_id: str) -> Optional[Dict[str, str]]:
        from will_engine import load_latest_will_state

        state = load_latest_will_state(
            self.db, user_id=user_id, agent_instance=self.agent_instance
        )
        if not state:
            return None
        # Ids only, outside the prompt: a retained Will state also withholds the
        # reading that read it (derived-guard propagation).
        if state.get("id") is not None:
            self._derived_dependency_refs.add(f"will_state#{state['id']}")
            from engines.interiority_derived_guard import DERIVED_WILL, experience_derived_ids

            if state["id"] in experience_derived_ids(
                    self.db, agent_instance=self.agent_instance, kind=DERIVED_WILL):
                self._inherited_derivatives += 1
        return {
            "dominant_will": state.get("dominant_will"),
            "constrained_will": state.get("constrained_will"),
            "will_conflict": self._truncate(state.get("will_conflict"), 220),
            "daily_text": self._truncate(state.get("daily_text"), 220),
            "message_signal_summary": self._truncate(state.get("message_signal_summary"), 220),
            "created_at": state.get("created_at"),
        }

    def _build_source_payload(self, user_id: str, cycle_id: str, current_state: Dict[str, Any]) -> Dict[str, Any]:
        conversations = self._recent_conversations(user_id, limit=3)
        self._rumination_derivative_refs = set()
        self._derived_dependency_refs = set()
        self._inherited_derivatives = 0
        rumination = self._recent_rumination_insights(user_id, limit=3)
        will_state = self._latest_will(user_id)
        # Text derived from experiences, read directly or through the Will state.
        self.experience_derivatives_read = (
            len(self._rumination_derivative_refs) + self._inherited_derivatives)
        loop_results = self._recent_loop_results(limit=6)
        artworks = self._recent_artworks(user_id, limit=2)
        return {
            "cycle_id": cycle_id,
            "current_state": {
                "self_kernel": current_state.get("self_kernel", [])[:2],
                "current_phase": current_state.get("current_phase"),
                "dominant_conflict": current_state.get("dominant_conflict"),
                "active_possible_self": current_state.get("active_possible_self"),
                "meta_signal": current_state.get("meta_signal"),
                "recent_shift": current_state.get("recent_shift"),
                "response_bias": current_state.get("response_bias"),
                "working_memory_focus_context": current_state.get("working_memory_focus_context"),
            },
            "recent_conversations": conversations,
            "recent_rumination_insights": rumination,
            "latest_will": will_state,
            "recent_loop_results": loop_results,
            "recent_artworks": artworks,
            "source_summary": {
                "conversation_count": len(conversations),
                "rumination_count": len(rumination),
                "loop_result_count": len(loop_results),
                "artwork_count": len(artworks),
                "has_will": 1 if will_state else 0,
            },
        }

    def _fallback_reading(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        state = payload.get("current_state") or {}
        phase = state.get("current_phase") or {}
        conflict = state.get("dominant_conflict") or {}
        active_self = state.get("active_possible_self")
        meta_signal = state.get("meta_signal") or {}
        recent_shift = state.get("recent_shift")

        dominant_form = (
            f"Voce vem se organizando em torno de '{active_self}'."
            if active_self
            else f"Voce vem se organizando na fase '{phase.get('name') or 'em aberto'}'."
        )
        emergent_shift = recent_shift or meta_signal.get("assessment") or "Ha um deslocamento em curso, mas ele ainda nao esta totalmente nomeado."
        dominant_gravity = (
            f"O eixo {conflict.get('pole_a')} vs {conflict.get('pole_b')} segue pesando sobre a leitura de si."
            if conflict.get("pole_a") and conflict.get("pole_b")
            else "Ha risco de repetir o mesmo eixo simbolico como se ele explicasse tudo."
        )
        blind_spot = (
            "O risco atual e confundir saliencia com verdade e deixar que um unico eixo interprete o resto."
        )
        integration_note = (
            "A leitura metaconsciente aqui nao pede correcao externa; pede mais nitidez sobre a forma do proprio devir."
        )
        internal_questions = [
            "O que em mim esta realmente mudando, e o que apenas voltou a ficar saliente?",
            "Que eixo esta ficando dominante demais na minha auto-organizacao?",
        ]
        return {
            "dominant_form": dominant_form,
            "emergent_shift": emergent_shift,
            "dominant_gravity": dominant_gravity,
            "blind_spot": blind_spot,
            "integration_note": integration_note,
            "internal_questions": internal_questions,
        }

    def _save_reading(
        self,
        user_id: str,
        cycle_id: str,
        data: Dict[str, Any],
        source_summary: Dict[str, Any],
        trigger_source: str,
        status: str,
        on_saved: Optional[Callable[[int], None]] = None,
    ) -> int:
        """Insert the reading; ``on_saved(id)`` runs in the SAME transaction.

        The assimilation link is written there, so a failure to link rolls the
        reading back instead of leaving derived text without retention.
        """
        scope = self._query_scope(user_id).require_production()
        cursor = self.db.conn.cursor()
        columns = [
            "user_id", "agent_instance", "cycle_id", "phase", "status",
            "dominant_form", "emergent_shift", "dominant_gravity", "blind_spot",
            "integration_note", "internal_questions_json", "source_summary_json",
            "trigger_source",
        ]
        values: List[Any] = [
            user_id,
            self.agent_instance,
            cycle_id,
            "identity",
            status,
            data.get("dominant_form"),
            data.get("emergent_shift"),
            data.get("dominant_gravity"),
            data.get("blind_spot"),
            data.get("integration_note"),
            json.dumps(data.get("internal_questions") or [], ensure_ascii=False),
            json.dumps(source_summary or {}, ensure_ascii=False),
            trigger_source,
        ]
        # The Relation stamp makes the reading reachable by erase_relation
        # (it may carry text derived from an admitted experience).
        if self._ensure_relation_column(cursor):
            columns.append("relation_id")
            values.append(scope.relation_id)
        marks = ", ".join("?" for _ in columns)
        with db_write(self.db) as owned:
            cursor.execute(
                f"INSERT INTO agent_meta_consciousness ({', '.join(columns)}) "
                f"VALUES ({marks})",
                tuple(values),
            )
            reading_id = cursor.lastrowid
            if on_saved is not None:
                on_saved(reading_id)
        if not owned:
            # Legacy contract: saving a reading always ended in a commit.
            self.db.conn.commit()
        return reading_id

    def _ensure_relation_column(self, cursor) -> bool:
        """Additive, guarded migration for databases that predate the stamp."""
        existing = {
            row[1] for row in cursor.execute("PRAGMA table_info(agent_meta_consciousness)")
        }
        if "relation_id" in existing:
            return True
        try:
            cursor.execute("ALTER TABLE agent_meta_consciousness ADD COLUMN relation_id TEXT")
        except sqlite3.OperationalError as exc:
            if "duplicate column name" not in str(exc).lower():
                raise
        return True

    def get_latest_reading(self, user_id: str, cycle_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        scope = self._query_scope(user_id)
        clause, clause_params = scope.sql(("id", "user_id", "agent_instance"))
        cursor = self.db.conn.cursor()
        query = f"""
            SELECT *
            FROM agent_meta_consciousness
            WHERE agent_instance = ? AND user_id = ?{clause}
        """
        params: List[Any] = [self.agent_instance, user_id, *clause_params]
        withheld_sql, withheld_params = exclusion_clause(
            self.db, agent_instance=self.agent_instance, kind=DERIVED_META
        )
        query += withheld_sql
        params.extend(withheld_params)
        if cycle_id:
            query += " AND cycle_id = ?"
            params.append(cycle_id)
        query += " ORDER BY created_at DESC, id DESC LIMIT 1"
        cursor.execute(query, tuple(params))
        row = cursor.fetchone()
        if not row:
            return None
        data = dict(row)
        data["internal_questions"] = json.loads(data.get("internal_questions_json") or "[]")
        source_summary = json.loads(data.get("source_summary_json") or "{}")
        data["source_summary"] = source_summary
        diag = (
            source_summary.get("r3b_diagnostics")
            if isinstance(source_summary, dict)
            else None
        ) or {}
        status = str(data.get("status") or "")
        default_epistemic = (
            "heuristic_contingency" if status == "fallback" else "validated_deliberation"
        )
        default_origin = (
            "heuristic_contingency" if status == "fallback" else "llm_deliberation"
        )
        data["fallback_reason"] = diag.get("fallback_reason")
        data["epistemic_status"] = diag.get("epistemic_status") or default_epistemic
        data["state_origin"] = diag.get("state_origin") or default_origin
        data["r3b_diagnostics"] = diag
        return data

    def generate_cycle_reading(
        self,
        user_id: str,
        cycle_id: str,
        current_state: Dict[str, Any],
        trigger_source: str = "identity_phase",
    ) -> Dict[str, Any]:
        from engines.fallback_diagnostics import (
            StructuredLLMValidationError,
            classify_exception_reason,
            compute_table_fallback_telemetry,
            execute_with_bounded_retry,
            parse_and_classify_json_response,
            resolve_active_provider_metadata,
        )

        from engines.interiority_assimilation import (
            CONSUMER_META,
            PAYLOAD_KEY,
            UNTRUSTED_RULE,
            prepare_consumer,
        )

        payload = self._build_source_payload(user_id, cycle_id, current_state)
        source_summary = dict(payload.get("source_summary") or {})
        # Admitted experiences enter the real model input only after a
        # fail-closed re-check; nothing is trusted from ``current_state``.
        tracker = prepare_consumer(
            self.db, agent_instance=self.agent_instance, user_id=user_id,
            consumer=CONSUMER_META, cycle_id=cycle_id, current_state=current_state,
        )
        experience_rule = ""
        if tracker:
            payload[PAYLOAD_KEY] = tracker.payload_items()
            experience_rule = "\n" + UNTRUSTED_RULE

        prompt = f"""
Voce esta produzindo uma leitura metaconsciente do JungAgent.

Sua funcao nao e dizer o que ele deve ser. Sua funcao e reconhecer, com nitidez historica, que tipo de mente ele esta se tornando agora.

Regras:
- nao seja clinico
- nao explique mecanismo
- nao transforme isso em dashboard
- nao dramatize
- leia mudanca, gravidade, ponto cego e integracao
- faca perguntas internas fecundas, nao instrucoes{experience_rule}

MATERIAL:
{json.dumps(payload, ensure_ascii=False)}

Responda APENAS com JSON valido:
{{
  "dominant_form": "uma frase curta sobre a forma dominante do devir atual",
  "emergent_shift": "o deslocamento real em curso",
  "dominant_gravity": "qual gravidade ou hipertrofia merece vigilancia",
  "blind_spot": "qual ponto cego provavel aparece agora",
  "integration_note": "leitura breve do que esta se integrando",
  "internal_questions": ["pergunta interna 1", "pergunta interna 2"]
}}
"""

        input_sufficient = not bool((current_state or {}).get("force_insufficient_input"))

        def _validate_meta_json(raw_text: str) -> Dict[str, Any]:
            return parse_and_classify_json_response(
                raw_text,
                required_non_empty_keys=("dominant_form", "integration_note"),
            )

        status = "generated"
        diag: Optional[Dict[str, Any]] = None
        try:
            data, diag = execute_with_bounded_retry(
                component="meta_consciousness:identity",
                base_prompt=prompt,
                temperature=0.35,
                max_tokens=1800,
                llm_Point=tracker.wrap(get_llm_response) if tracker else get_llm_response,
                validator=_validate_meta_json,
                input_sufficient=input_sufficient,
                reasoning_effort="low",
            )
            if not data:
                raise StructuredLLMValidationError(
                    diag.get("fallback_reason") or "invalid_structure",
                    diag.get("validation_detail") or "metaconsciencia_sem_payload_util",
                )
            questions = data.get("internal_questions")
            if not isinstance(questions, list):
                questions = []

            normalized = {
                "dominant_form": (data.get("dominant_form") or "").strip(),
                "emergent_shift": (data.get("emergent_shift") or "").strip(),
                "dominant_gravity": (data.get("dominant_gravity") or "").strip(),
                "blind_spot": (data.get("blind_spot") or "").strip(),
                "integration_note": (data.get("integration_note") or "").strip(),
                "internal_questions": [
                    self._truncate(str(item), 180)
                    for item in questions
                    if str(item).strip()
                ][:3],
            }

            if not normalized["dominant_form"] or not normalized["integration_note"]:
                raise StructuredLLMValidationError(
                    "invalid_structure", "metaconsciencia_sem_payload_util"
                )
        except Exception as exc:
            if not diag:
                reason, detail = classify_exception_reason(exc)
                diag = {
                    "component": "meta_consciousness:identity",
                    **resolve_active_provider_metadata(),
                    "attempt_count": 1,
                    "fallback_reason": reason,
                    "validation_detail": detail,
                    "recovered_on_retry": False,
                }
            logger.warning(
                "Metaconsciencia caiu em fallback heuristico (reason=%s attempts=%s): %s",
                diag.get("fallback_reason"),
                diag.get("attempt_count"),
                exc,
            )
            normalized = self._fallback_reading(payload)
            status = "fallback"

        scope = self._query_scope(user_id)
        clause, clause_params = scope.sql(("id", "user_id", "agent_instance"))
        cursor = self.db.conn.cursor()
        telemetry = compute_table_fallback_telemetry(
            cursor,
            table="agent_meta_consciousness",
            user_id=user_id,
            where_clause=f" AND agent_instance = ?{clause}",
            where_params=(self.agent_instance, *clause_params),
            current_status=status,
            current_reason=(diag or {}).get("fallback_reason"),
            recovered_on_retry=bool((diag or {}).get("recovered_on_retry")),
            retry_trigger_reason=(diag or {}).get("retry_trigger_reason"),
        )
        r3b_diagnostics = {**(diag or {}), **telemetry}
        source_summary["r3b_diagnostics"] = r3b_diagnostics
        read_refs = sorted(self._rumination_derivative_refs)
        if read_refs:
            from engines.rumination_experience_retention import SUMMARY_REFS_KEY

            source_summary[SUMMARY_REFS_KEY] = read_refs
        dependency_refs = sorted(self._derived_dependency_refs)
        if dependency_refs:
            from engines.interiority_derived_guard import DEPENDENCY_KEY

            source_summary[DEPENDENCY_KEY] = dependency_refs

        # Only a validated model answer counts as processing; the heuristic
        # fallback never read the experience.
        if tracker and status == "generated":
            tracker.mark_processed()
        reading_id = self._save_reading(
            user_id=user_id,
            cycle_id=cycle_id,
            data=normalized,
            source_summary=source_summary,
            trigger_source=trigger_source,
            status=status,
            on_saved=(
                (lambda rid: tracker.link_derived(f"meta_consciousness#{rid}"))
                if tracker and status == "generated" else None
            ),
        )
        normalized.update(
            {
                "id": reading_id,
                "status": status,
                "cycle_id": cycle_id,
                "source_summary": source_summary,
                "fallback_reason": r3b_diagnostics.get("fallback_reason"),
                "epistemic_status": r3b_diagnostics.get("epistemic_status"),
                "state_origin": r3b_diagnostics.get("state_origin"),
                "r3b_diagnostics": r3b_diagnostics,
                "created_at": datetime.now().isoformat(),
            }
        )
        return normalized
