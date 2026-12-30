from __future__ import annotations

import json
import re
from datetime import date
from typing import Any, Dict, List, Optional

from engines.interiority_derived_guard import DERIVED_WILL, exclusion_clause
from instance_config import ADMIN_USER_ID

READ_ONLY_INFLUENCE_MODE = "read_only"
CONTEXT_PREVIEW_MODE = "preview_only"
SOURCE_REF_RE = re.compile(
    r"\b(?:loop|conversation|dream|will|meta|rumination_insight|work_run|"
    r"work_ticket|work_delivery|hobby_artifact|agent_development|knowledge_gap)#\d+\b"
)


class IntegrativeSelfModel:
    """Builds a passive Integrative Self Model snapshot.

    Phase IV cut 0 is intentionally observational: it reads existing
    subsystems, writes an auditable snapshot, and does not influence prompts,
    loop decisions, working memory, goals, or external actions.
    """

    def __init__(self, db_manager: Any, *, agent_instance: str):
        self.db = db_manager
        self.agent_instance = agent_instance

    def _clip(self, value: Any, limit: int = 220) -> str:
        text = " ".join(str(value or "").strip().split())
        if len(text) <= limit:
            return text
        return text[: limit - 3].rstrip(" ,.;:") + "..."

    def _bool_flag(self, value: Any) -> str:
        return "true" if bool(value) else "false"

    def _table_exists(self, table_name: str) -> bool:
        if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", table_name or ""):
            return False
        cursor = self.db.conn.cursor()
        row = cursor.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ? LIMIT 1",
            (table_name,),
        ).fetchone()
        return row is not None

    def _table_columns(self, table_name: str) -> set[str]:
        if not self._table_exists(table_name):
            return set()
        return {
            str(row[1])
            for row in self.db.conn.execute(f"PRAGMA table_info({table_name})").fetchall()
        }

    def _relation_id(self, user_id: str) -> Optional[str]:
        resolver = getattr(self.db, "resolve_relation_id", None)
        if not callable(resolver):
            return None
        relation_id = resolver(
            agent_instance=self.agent_instance,
            participant_user_id=user_id,
        )
        if not relation_id and str(user_id) != str(ADMIN_USER_ID):
            raise ValueError("relation_required_for_integrative_self")
        return relation_id

    def _json_loads(self, raw: Any, fallback: Any) -> Any:
        try:
            return json.loads(raw or "")
        except Exception:
            return fallback

    def _component(
        self,
        *,
        key: str,
        source_ref: Optional[str],
        title: str,
        summary: str,
        payload: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        clean_summary = self._clip(summary, 360)
        if not clean_summary:
            return None
        clean_ref = (source_ref or "").strip()
        if clean_ref and SOURCE_REF_RE.fullmatch(clean_ref) is None:
            clean_ref = ""
        return {
            "key": key,
            "source_ref": clean_ref,
            "title": self._clip(title, 120),
            "summary": clean_summary,
            "payload": payload or {},
        }

    def _latest_loop_state(self) -> Optional[Dict[str, Any]]:
        if not self._table_exists("consciousness_loop_state"):
            return None
        cursor = self.db.conn.cursor()
        row = cursor.execute(
            """
            SELECT status, cycle_id, current_phase, next_phase,
                   last_completed_phase, updated_at
            FROM consciousness_loop_state
            WHERE agent_instance = ?
            ORDER BY updated_at DESC, id DESC
            LIMIT 1
            """,
            (self.agent_instance,),
        ).fetchone()
        return dict(row) if row else None

    def _recent_phase_pulse_component(self, *, cycle_id: Optional[str]) -> Optional[Dict[str, Any]]:
        if not self._table_exists("consciousness_phase_pulses"):
            return None

        cursor = self.db.conn.cursor()
        where = "agent_instance = ?"
        params: List[Any] = [self.agent_instance]
        if cycle_id:
            where += " AND cycle_id = ?"
            params.append(cycle_id)

        rows = cursor.execute(
            f"""
            SELECT id, cycle_id, phase, pulse_index, pulse_count, scheduled_at,
                   executed_at, status, attempts, phase_result_id, last_error
            FROM consciousness_phase_pulses
            WHERE {where}
            ORDER BY COALESCE(executed_at, scheduled_at) DESC, id DESC
            LIMIT 12
            """,
            tuple(params),
        ).fetchall()
        pulses = [dict(row) for row in rows]
        if not pulses:
            return None

        source_refs = []
        for pulse in pulses:
            phase_result_id = pulse.get("phase_result_id")
            if phase_result_id:
                ref = f"loop#{phase_result_id}"
                if ref not in source_refs:
                    source_refs.append(ref)

        latest_ref = source_refs[0] if source_refs else ""
        phase_trace = []
        for pulse in reversed(pulses[-6:]):
            phase_trace.append(
                f"{pulse.get('phase')} {pulse.get('pulse_index')}/{pulse.get('pulse_count')} {pulse.get('status')}"
            )
        summary = "Trajetoria curta de pulsos: " + "; ".join(phase_trace)
        return self._component(
            key="phase_pulses",
            source_ref=latest_ref,
            title="Pulsos recentes do loop",
            summary=summary,
            payload={
                "cycle_id": cycle_id,
                "recent_pulses": pulses,
                "source_refs": source_refs,
            },
        )

    def _latest_components(
        self,
        *,
        user_id: str,
        relation_id: Optional[str],
        cycle_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        components: List[Dict[str, Any]] = []
        cursor = self.db.conn.cursor()
        # F-5e: afirmacao global sem prova de proveniencia nao e servida.
        from core.db.cognitive_ownership import globally_readable_sql

        if self._table_exists("consciousness_loop_phase_results"):
            row = cursor.execute(
                """
                SELECT id, cycle_id, phase, status, output_summary, created_at
                FROM consciousness_loop_phase_results
                WHERE agent_instance = ?
                ORDER BY COALESCE(completed_at, created_at) DESC, id DESC
                LIMIT 1
                """,
                (self.agent_instance,),
            ).fetchone()
            if row:
                components.append(
                    self._component(
                        key="loop",
                        source_ref=f"loop#{row['id']}",
                        title=f"Loop {row['phase']}",
                        summary=f"Fase {row['phase']} em status {row['status']}: {row['output_summary'] or ''}",
                        payload=dict(row),
                    )
                )

        pulse_component = self._recent_phase_pulse_component(cycle_id=cycle_id)
        if pulse_component:
            components.append(pulse_component)

        if self._table_exists("agent_dreams"):
            dream_columns = self._table_columns("agent_dreams")
            if {"agent_instance", "origin_relation_id", "origin_class"}.issubset(dream_columns):
                dream_readable = globally_readable_sql(dream_columns)
                row = cursor.execute(
                f"""
                SELECT id, symbolic_theme, extracted_insight, dream_mood, created_at
                FROM agent_dreams
                WHERE agent_instance = ? AND user_id = ?
                  AND (
                    origin_relation_id = ?
                    OR (origin_relation_id IS NULL AND origin_class IN
                        ('instance_global', 'authorized_aggregate')
                        AND {dream_readable})
                    OR (? IS NULL AND origin_relation_id IS NULL AND origin_class = 'legacy_unscoped')
                  )
                ORDER BY created_at DESC, id DESC
                LIMIT 1
                """,
                (self.agent_instance, user_id, relation_id, relation_id),
                ).fetchone()
            else:
                # T2-26 (corte E): sem colunas de escopo nao ha como autorizar
                # o material — fail-closed, mesma regra do caminho principal
                # (core/db/integrative_self.py): nao anexa componente.
                row = None
            if row:
                components.append(
                    self._component(
                        key="dream",
                        source_ref=f"dream#{row['id']}",
                        title=f"Sonho: {row['symbolic_theme'] or 'sem tema'}",
                        summary=row["extracted_insight"] or row["dream_mood"] or row["symbolic_theme"],
                        payload=dict(row),
                    )
                )

        if self._table_exists("agent_will_states"):
            will_columns = self._table_columns("agent_will_states")
            if {"agent_instance", "relation_id", "scope_kind"}.issubset(will_columns):
                held_sql, held_params = exclusion_clause(
                    self.db, agent_instance=self.agent_instance, kind=DERIVED_WILL
                )
                row = cursor.execute(
                f"""
                SELECT id, cycle_id, dominant_will, secondary_will,
                       constrained_will, will_conflict, attention_bias_note,
                       created_at
                FROM agent_will_states
                WHERE agent_instance = ? AND user_id = ?
                  AND (
                    (scope_kind = 'relation' AND relation_id = ?)
                    OR (scope_kind = 'global' AND relation_id IS NULL)
                  ){held_sql}
                ORDER BY created_at DESC, id DESC
                LIMIT 1
                """,
                (self.agent_instance, user_id, relation_id, *held_params),
                ).fetchone()
            else:
                # T2-26 (corte E): sem colunas de escopo nao ha como autorizar
                # o material — fail-closed: nao anexa componente.
                row = None
            if row:
                summary = (
                    f"dominante={row['dominant_will'] or 'indefinida'}; "
                    f"apoio={row['secondary_will'] or 'indefinido'}; "
                    f"constrita={row['constrained_will'] or 'indefinida'}; "
                    f"{row['will_conflict'] or row['attention_bias_note'] or ''}"
                )
                components.append(
                    self._component(
                        key="will",
                        source_ref=f"will#{row['id']}",
                        title="Vontade recente",
                        summary=summary,
                        payload=dict(row),
                    )
                )

        if self._table_exists("rumination_insights"):
            rumination_columns = self._table_columns("rumination_insights")
            if {"agent_instance", "relation_id"}.issubset(rumination_columns):
                row = cursor.execute(
                """
                SELECT id, insight_type, symbol_content, question_content,
                       full_message, crystallized_at
                FROM rumination_insights
                WHERE agent_instance = ? AND user_id = ?
                  AND COALESCE(relation_id, '') = COALESCE(?, '')
                ORDER BY crystallized_at DESC, id DESC
                LIMIT 1
                """,
                (self.agent_instance, user_id, relation_id),
                ).fetchone()
            else:
                row = cursor.execute(
                    """SELECT id, insight_type, symbol_content, question_content,
                              full_message, crystallized_at
                       FROM rumination_insights WHERE user_id = ?
                       ORDER BY crystallized_at DESC, id DESC LIMIT 1""",
                    (user_id,),
                ).fetchone()
            if row:
                components.append(
                    self._component(
                        key="rumination",
                        source_ref=f"rumination_insight#{row['id']}",
                        title=f"Ruminacao: {row['insight_type'] or 'insight'}",
                        summary=row["symbol_content"] or row["question_content"] or row["full_message"],
                        payload=dict(row),
                    )
                )

        if self._table_exists("working_memory_items"):
            memory_columns = self._table_columns("working_memory_items")
            if {"ownership_class", "relation_id"}.issubset(memory_columns):
                memory_readable = globally_readable_sql(
                    memory_columns, origin_column="ownership_class"
                )
                row = cursor.execute(
                f"""
                SELECT id, title, summary, source_refs_json, priority, created_at
                FROM working_memory_items
                WHERE agent_instance = ? AND status = 'active'
                  AND (
                    (ownership_class IN ('instance_global', 'authorized_aggregate')
                     AND relation_id IS NULL AND {memory_readable})
                    OR (ownership_class = 'relation_private' AND relation_id = ?)
                  )
                ORDER BY item_type = 'focus' DESC, priority DESC, updated_at DESC, id DESC
                LIMIT 1
                """,
                (self.agent_instance, relation_id),
                ).fetchone()
            else:
                row = cursor.execute(
                    """SELECT id, title, summary, source_refs_json, priority, created_at
                       FROM working_memory_items
                       WHERE agent_instance = ? AND status = 'active'
                       ORDER BY item_type = 'focus' DESC, priority DESC, updated_at DESC, id DESC
                       LIMIT 1""",
                    (self.agent_instance,),
                ).fetchone()
            if row:
                source_ref = ""
                for ref in self._json_loads(row["source_refs_json"], []):
                    if SOURCE_REF_RE.fullmatch(str(ref)):
                        source_ref = str(ref)
                        break
                components.append(
                    self._component(
                        key="working_memory",
                        source_ref=source_ref,
                        title=row["title"],
                        summary=row["summary"],
                        payload=dict(row),
                    )
                )

        if self._table_exists("knowledge_gaps"):
            gap_columns = self._table_columns("knowledge_gaps")
            # F-5b: FECHAMENTO EPISTEMICO NAO E AUTORIZACAO. Uma lacuna em
            # quarentena nao entra aqui nem com status='resolved' — e o flag
            # vale em TODOS os caminhos de leitura, inclusive o fallback
            # legado, que so e alcancado quando faltam colunas de escopo.
            # Sem a coluna nao ha o que filtrar (schema pre-R1a-4).
            quarantine_sql = (
                " AND origin_quarantined = 0" if "origin_quarantined" in gap_columns else ""
            )
            if {"agent_instance", "origin_relation_id", "origin_class"}.issubset(gap_columns):
                # Colunas de proveniencia exigidas pelo predicado REAL —
                # knowledge_gaps e a unica tabela com `source_kind`.
                extra_cols = "".join(
                    f", {column}"
                    for column in (
                        "origin_class",
                        "origin_relation_id",
                        "source_kind",
                        "source_refs_json",
                        "provenance_json",
                        "origin_quarantined",
                    )
                    if column in gap_columns
                )
                # P2 (09/11/2026): LIMIT 1 ANTES da verificacao escondia um
                # registro valido atras de um recusado. Varre o lote e pega
                # o primeiro AUTORIZADO — recusa nao toca a linha.
                # P2 (rodada 3): filtrar DEPOIS do limite continuava
                # escondendo o valido — 20 recusados a frente devolviam
                # vazio. Busca em LOTES ate achar o primeiro autorizado.
                from core.db.cognitive_ownership import is_globally_readable

                base_params = (self.agent_instance, user_id, relation_id, relation_id)
                row = None
                offset = 0
                batch = 20
                while row is None:
                    candidates = cursor.execute(
                        f"""
                        SELECT id, topic, the_gap, status, closure_summary,
                               closure_source_type, resolved_at{extra_cols}
                        FROM knowledge_gaps
                        WHERE agent_instance = ? AND user_id = ? AND status = 'resolved'
                          AND (
                            origin_relation_id = ?
                            OR (origin_relation_id IS NULL AND origin_class IN ('instance_global', 'authorized_aggregate'))
                            OR (? IS NULL AND origin_relation_id IS NULL AND origin_class = 'legacy_unscoped')
                          ){quarantine_sql}
                        ORDER BY resolved_at DESC, id DESC
                        LIMIT ? OFFSET ?
                        """,
                        (*base_params, batch, offset),
                    ).fetchall()
                    for candidate in candidates:
                        if is_globally_readable(
                            dict(candidate), agent_instance=self.agent_instance
                        ):
                            row = candidate
                            break
                    if row is not None or len(candidates) < batch:
                        break
                    offset += batch
            else:
                row = cursor.execute(
                    f"""SELECT id, topic, the_gap, status, closure_summary,
                              closure_source_type, resolved_at
                       FROM knowledge_gaps WHERE user_id = ? AND status = 'resolved'{quarantine_sql}
                       ORDER BY resolved_at DESC, id DESC LIMIT 1""",
                    (user_id,),
                ).fetchone()
            if row:
                components.append(
                    self._component(
                        key="knowledge_gap",
                        source_ref=f"knowledge_gap#{row['id']}",
                        title=row["topic"],
                        summary=row["closure_summary"] or row["the_gap"],
                        payload=dict(row),
                    )
                )

        return [component for component in components if component]

    def build_snapshot(
        self,
        *,
        user_id: str,
        cycle_id: Optional[str] = None,
        snapshot_date: Optional[str] = None,
    ) -> Dict[str, Any]:
        if not user_id:
            raise ValueError("user_id_required")

        relation_id = self._relation_id(user_id)

        loop_state = self._latest_loop_state() or {}
        effective_cycle = cycle_id or loop_state.get("cycle_id")
        day = snapshot_date or (
            effective_cycle if re.match(r"^\d{4}-\d{2}-\d{2}$", str(effective_cycle or "")) else date.today().isoformat()
        )
        components = self._latest_components(
            user_id=user_id,
            relation_id=relation_id,
            cycle_id=effective_cycle,
        )
        source_refs = []
        for component in components:
            ref = component.get("source_ref")
            if ref and ref not in source_refs:
                source_refs.append(ref)
            for payload_ref in component.get("payload", {}).get("source_refs", []):
                if SOURCE_REF_RE.fullmatch(str(payload_ref)) and payload_ref not in source_refs:
                    source_refs.append(str(payload_ref))

        component_titles = ", ".join(component["key"] for component in components) or "nenhum subsistema com evidencia"
        summary = (
            f"Snapshot ISM passivo de {day}: integra {len(components)} subsistemas "
            f"({component_titles}) sem influenciar decisao, prompt ou acao."
        )
        first_person = (
            "Eu registro este estado como integracao arquitetural, nao como prova de "
            "consciencia humana continua. Neste corte passivo, reconheco os sinais "
            f"de {component_titles}; eles ficam disponiveis para auditoria e pesquisa, "
            "mas nao orientam minhas respostas nem minhas acoes enquanto a Fase III "
            "ainda fecha sua evidencia longitudinal."
        )
        limits = {
            "human_consciousness_claim": False,
            "prompt_influence": False,
            "loop_decision_influence": False,
            "working_memory_mutation": False,
            "external_side_effects": False,
            "phase": "iv_cut_0_read_only",
        }

        return {
            "agent_instance": self.agent_instance,
            "user_id": user_id,
            "relation_id": relation_id,
            "cycle_id": effective_cycle,
            "snapshot_date": day,
            "status": "generated" if source_refs else "partial",
            "influence_mode": READ_ONLY_INFLUENCE_MODE,
            "summary": summary,
            "first_person_snapshot": first_person,
            "components": {
                "loop_state": loop_state,
                "items": components,
            },
            "source_refs": source_refs,
            "limits": limits,
            "metadata": {
                "component_count": len(components),
                "source_ref_count": len(source_refs),
                "implementation": "deterministic_read_only",
            },
        }

    def generate_snapshot(
        self,
        *,
        user_id: str,
        cycle_id: Optional[str] = None,
        snapshot_date: Optional[str] = None,
        persist: bool = True,
    ) -> Dict[str, Any]:
        snapshot = self.build_snapshot(
            user_id=user_id,
            cycle_id=cycle_id,
            snapshot_date=snapshot_date,
        )
        if not persist:
            snapshot["persisted"] = False
            return snapshot
        if not snapshot["source_refs"]:
            snapshot["persisted"] = False
            snapshot["reason"] = "source_refs_required"
            return snapshot

        snapshot_id = self.db.upsert_integrative_self_snapshot(
            agent_instance=snapshot["agent_instance"],
            user_id=snapshot["user_id"],
            cycle_id=snapshot.get("cycle_id"),
            snapshot_date=snapshot["snapshot_date"],
            status=snapshot["status"],
            influence_mode=snapshot["influence_mode"],
            summary=snapshot["summary"],
            first_person_snapshot=snapshot["first_person_snapshot"],
            components=snapshot["components"],
            source_refs=snapshot["source_refs"],
            limits=snapshot["limits"],
            metadata=snapshot["metadata"],
            relation_id=snapshot.get("relation_id"),
        )
        snapshot["id"] = snapshot_id
        snapshot["persisted"] = True
        return snapshot

    def build_context_preview(
        self,
        *,
        user_id: str,
        max_components: int = 6,
        max_source_refs: int = 8,
    ) -> Dict[str, Any]:
        if not user_id:
            raise ValueError("user_id_required")
        if not hasattr(self.db, "get_latest_integrative_self_snapshot"):
            raise RuntimeError("integrative_self_snapshot_reader_unavailable")

        snapshot = self.db.get_latest_integrative_self_snapshot(
            agent_instance=self.agent_instance,
            user_id=user_id,
            relation_id=self._relation_id(user_id),
        )
        if not snapshot:
            return {
                "agent_instance": self.agent_instance,
                "user_id": user_id,
                "status": "missing",
                "influence_mode": READ_ONLY_INFLUENCE_MODE,
                "preview_mode": CONTEXT_PREVIEW_MODE,
                "injectable": False,
                "component_keys": [],
                "source_refs": [],
                "limits": {
                    "prompt_influence": False,
                    "loop_decision_influence": False,
                    "working_memory_mutation": False,
                    "external_side_effects": False,
                },
                "context_block": (
                    "ISM CONTEXT PREVIEW (NAO INJETADO)\n"
                    "Status: sem snapshot ISM persistido para este usuario.\n"
                    "Influencia: prompt=false; loop=false; memoria=false; acoes_externas=false."
                ),
            }

        components = (snapshot.get("components") or {}).get("items") or []
        clean_components = [item for item in components if isinstance(item, dict)]
        component_keys = [str(item.get("key") or "") for item in clean_components if item.get("key")]
        source_refs = [
            str(ref)
            for ref in snapshot.get("source_refs") or []
            if SOURCE_REF_RE.fullmatch(str(ref))
        ][: max(1, max_source_refs)]
        limits = snapshot.get("limits") or {}
        phase_pulse_summary = ""
        component_lines = []
        for item in clean_components[: max(1, max_components)]:
            key = self._clip(item.get("key"), 60)
            source_ref = str(item.get("source_ref") or "").strip()
            ref_text = f" [{source_ref}]" if SOURCE_REF_RE.fullmatch(source_ref) else ""
            summary = self._clip(item.get("summary"), 240)
            if key == "phase_pulses":
                phase_pulse_summary = summary
            component_lines.append(f"- {key}{ref_text}: {summary}")

        if not component_lines:
            component_lines.append("- nenhum componente auditavel disponivel")

        limit_line = (
            "Limites: "
            f"human_consciousness_claim={self._bool_flag(limits.get('human_consciousness_claim'))}; "
            f"prompt_influence={self._bool_flag(limits.get('prompt_influence'))}; "
            f"loop_decision_influence={self._bool_flag(limits.get('loop_decision_influence'))}; "
            f"working_memory_mutation={self._bool_flag(limits.get('working_memory_mutation'))}; "
            f"external_side_effects={self._bool_flag(limits.get('external_side_effects'))}."
        )
        source_line = "Fontes: " + (", ".join(source_refs) if source_refs else "nenhuma fonte valida")
        context_lines = [
            "ISM CONTEXT PREVIEW (NAO INJETADO)",
            f"Snapshot: id={snapshot.get('id')} date={snapshot.get('snapshot_date')} status={snapshot.get('status')}",
            "Modo: preview_only; influencia_prompt=false; influencia_loop=false; mutacao_memoria=false.",
            self._clip(snapshot.get("summary"), 420),
            "Componentes: " + (", ".join(component_keys) if component_keys else "nenhum"),
            source_line,
            limit_line,
        ]
        if phase_pulse_summary:
            context_lines.append("Pulso de fase: " + self._clip(phase_pulse_summary, 260))
        context_lines.append("Leitura auditavel:")
        context_lines.extend(component_lines)

        return {
            "agent_instance": self.agent_instance,
            "user_id": user_id,
            "snapshot_id": snapshot.get("id"),
            "snapshot_date": snapshot.get("snapshot_date"),
            "status": "available",
            "influence_mode": snapshot.get("influence_mode") or READ_ONLY_INFLUENCE_MODE,
            "preview_mode": CONTEXT_PREVIEW_MODE,
            "injectable": False,
            "component_keys": component_keys,
            "source_refs": source_refs,
            "limits": limits,
            "phase_pulse_summary": phase_pulse_summary,
            "context_block": "\n".join(line for line in context_lines if line),
        }
