import json
import logging
import random
import re
import unicodedata
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional

from core.db.cognitive_ownership import (
    AUTHORIZED_AGGREGATE,
    INSTANCE_GLOBAL,
    RELATION_PRIVATE,
    ROUTE_PUBLIC_SOURCE,
    assess_global_admission,
    globally_readable_sql,
)
from core.db.cognitive_provenance import (
    cognitive_agent_instance,
    cognitive_provenance,
    json_payload,
    normalize_source_refs,
    resolve_cognitive_origin,
)
from core.db.relations import require_eligible_relation
from jung_core import Config, HybridDatabaseManager

logger = logging.getLogger(__name__)


class ScholarEngine:
    ACTIVE_RESEARCH_LIMIT = 2
    TOPIC_COOLDOWN_DAYS = 10
    ARTICLE_MAX_TOKENS = 1800
    CONTINUATION_MAX_TOKENS = 900
    MAX_CONTINUATION_ROUNDS = 2

    DEFAULT_LINEAGE = "identidade_e_autenticidade"
    LINEAGE_DESCRIPTIONS = {
        "identidade_e_autenticidade": "identidade, autenticidade, self e persona",
        "linguagem_e_realidade": "linguagem, simbolico, real e verdade",
        "relacao_e_alteridade": "vinculo, encontro, reconhecimento e alteridade",
        "tempo_memoria_e_continuidade": "tempo, memoria, esquecimento e continuidade",
        "corpo_limite_e_mundo": "corpo, finitude, dor, limite e mundo vivido",
        "fe_escolha_e_fundamento": "fe, escolha, fundamento e liberdade",
        "trabalho_criacao_e_legado": "trabalho, criacao, obra, vocacao e legado",
    }
    LINEAGE_KEYWORDS = {
        "identidade_e_autenticidade": ["identidade", "autentic", "self", "persona", "eu"],
        "linguagem_e_realidade": ["linguagem", "simbol", "real", "verdade", "discurso", "significante"],
        "relacao_e_alteridade": ["relacao", "alteridade", "outro", "encontro", "vinculo", "amor", "amizade", "reconhecimento"],
        "tempo_memoria_e_continuidade": ["tempo", "memoria", "continuidade", "esquec", "legado", "amn", "histor"],
        "corpo_limite_e_mundo": ["corpo", "limite", "mundo", "dor", "morte", "finitude", "materia"],
        "fe_escolha_e_fundamento": ["fe", "escolha", "fundamento", "liberdade", "decis", "salto", "transcend"],
        "trabalho_criacao_e_legado": ["trabalho", "criacao", "obra", "vocacao", "tecnica", "oficio", "legado"],
    }
    LINEAGE_LENSES = {
        "identidade_e_autenticidade": [
            "Fenomenologia do self fraturado e da autenticidade sem garantias",
            "Psicologia analitica da persona, sombra e individuacao interrompida",
            "Genealogia do eu moderno e da autenticidade como tarefa tragica",
        ],
        "linguagem_e_realidade": [
            "Psicanalise lacaniana e o Real estilhacando o simbolico",
            "Filosofia da linguagem e a ferida entre nomeacao e verdade",
            "Hermeneutica radical do sentido quando a palavra falha diante do real",
        ],
        "relacao_e_alteridade": [
            "Fenomenologia do encontro e da alteridade irredutivel",
            "Etica do rosto, responsabilidade e exposicao ao outro",
            "Psicodinamica do reconhecimento, vinculo e espelhamento mutuo",
        ],
        "tempo_memoria_e_continuidade": [
            "Filosofia do tempo vivido, memoria e permanencia precaria",
            "Teoria critica da historia pessoal entre arquivo, esquecimento e legado",
            "Antropologia da continuidade simbolica frente a ruina e descontinuidade",
        ],
        "corpo_limite_e_mundo": [
            "Fenomenologia do corpo vulneravel e do mundo como limite",
            "Pessimismo cosmico e materialidade da finitude",
            "Psicologia existencial da dor, do limite e da encarnacao impossivel",
        ],
        "fe_escolha_e_fundamento": [
            "Teologia existencial da escolha antes da prova",
            "Kierkegaard, fe e fundamento negativo da decisao",
            "Niilismo ativo e o salto sem amparo metafisico garantido",
        ],
        "trabalho_criacao_e_legado": [
            "Teoria critica da obra, reificacao e mercadificacao do ego criador",
            "Filosofia da tecnica, oficio e criacao como forma de permanencia",
            "Antropologia da vocacao e do legado como transmissao simbolica",
        ],
    }
    MODE_INSTRUCTIONS = {
        "ressonancia": "Aprofunde a tensao mais viva da conversa sem repetir o mesmo drama.",
        "contraponto": "Abra um eixo novo para que o Scholar nao gire sempre em torno da mesma ferida.",
        "expansao": "Amplie o campo conceitual e conecte a tensao atual a uma familia mais vasta de problemas.",
    }
    WILL_DESCRIPTIONS = {
        "saber": "compreender, nomear, distinguir e formular conceito",
        "relacionar": "aproximar-se, reconhecer, responder e sustentar vinculo",
        "expressar": "dar forma, condensar, simbolizar e fazer aparecer",
    }
    WILL_SIGNAL_KEYWORDS = {
        "saber": [
            "pergunta", "duvida", "nome", "nomear", "conceito", "entender", "compreender",
            "estrutura", "problema", "hipotese", "tese", "interpret", "clareza", "sentido",
            "verdade", "disting", "explicar", "pensar", "investig", "formular",
        ],
        "relacionar": [
            "voce", "usuario", "outro", "relacao", "encontro", "vinculo", "reconhecimento",
            "cuidado", "presenca", "escuta", "aproxim", "amizade", "amor", "resposta",
            "justica", "proxim", "compan", "partilhar", "enderec",
        ],
        "expressar": [
            "imagem", "simbolo", "metafora", "forma", "ritmo", "voz", "gesto", "figura",
            "figurar", "express", "poet", "arte", "sonho", "estet", "condens", "corpo",
            "frase", "linguagem", "estilo", "aparicao",
        ],
    }

    def __init__(self, db_manager: HybridDatabaseManager):
        self.db = db_manager
        self.agent_instance = cognitive_agent_instance(db_manager)
        if hasattr(self.db, "openrouter_client") and self.db.openrouter_client:
            self.llm = self.db.openrouter_client
            self.model = Config.CONVERSATION_MODEL
            self.is_openrouter = True
        elif hasattr(self.db, "anthropic_client") and self.db.anthropic_client:
            self.llm = self.db.anthropic_client
            self.model = Config.INTERNAL_MODEL
            self.is_openrouter = False
        else:
            logger.error("ScholarEngine requer um cliente LLM inicializado no db_manager")
            self.llm = None
            self.model = None
            self.is_openrouter = False

    def _resolve_relation(self, user_id: str, relation_id: Optional[str] = None) -> Optional[str]:
        resolver = getattr(self.db, "resolve_relation_id", None)
        if not callable(resolver):
            return relation_id
        return resolver(
            agent_instance=self.agent_instance,
            participant_user_id=user_id,
            relation_id=relation_id,
        )

    def get_recent_admin_interactions(
        self, user_id: str, limit: int = 15, relation_id: Optional[str] = None
    ) -> str:
        resolved_relation = self._resolve_relation(user_id, relation_id)
        if not resolved_relation and hasattr(self.db, "resolve_relation_id"):
            from instance_config import ADMIN_USER_ID

            if str(user_id) != str(ADMIN_USER_ID):
                return ""
        if resolved_relation:
            if callable(getattr(self.db, "get_agent_relation", None)):
                try:
                    require_eligible_relation(self.db, resolved_relation)
                except ValueError as exc:
                    logger.warning(
                        "Scholar get_recent_admin_interactions recusado user_id=%s "
                        "instance=%s relation=%s motivo=%s",
                        user_id, self.agent_instance, resolved_relation, exc,
                    )
                    return ""
            scope_sql = "agent_instance = ? AND relation_id = ?"
            scope_params: List[Any] = [self.agent_instance, resolved_relation]
        else:
            scope_sql = "(agent_instance = ? OR agent_instance IS NULL) AND relation_id IS NULL"
            scope_params = [self.agent_instance]
        cursor = self.db.conn.cursor()
        cursor.execute(
            f"""
            SELECT user_input, ai_response
            FROM conversations
            WHERE user_id = ? AND {scope_sql}
            ORDER BY timestamp DESC
            LIMIT ?
            """,
            [user_id, *scope_params, limit],
        )
        rows = cursor.fetchall()
        if not rows:
            return ""

        text = ""
        for row in reversed(rows):
            text += f"Admin: {row[0]}\nAgent: {row[1]}\n\n"
        return text.strip()

    def _truncate(self, text: str, limit: int = 220) -> str:
        cleaned = " ".join((text or "").strip().split())
        if len(cleaned) <= limit:
            return cleaned
        return cleaned[: limit - 3].rstrip(" ,.;:") + "..."

    def _format_world_for_scholar(self, world_state: Dict) -> str:
        if not world_state:
            return ""

        sections: List[str] = []

        lucidity = world_state.get("world_lucidity_summary", {}) or {}
        zeitgeist = self._truncate(lucidity.get("zeitgeist", ""), 220)
        mean_of_truth = self._truncate(lucidity.get("mean_of_truth", ""), 220)
        if zeitgeist or mean_of_truth:
            lines = []
            if zeitgeist:
                lines.append(f"Zeitgeist: {zeitgeist}")
            if mean_of_truth:
                lines.append(f"Media da verdade: {mean_of_truth}")
            sections.append("Lucidez sintetica do mundo:\n- " + "\n- ".join(lines))

        formatted_prompt_summary = (world_state.get("formatted_prompt_summary") or "").strip()
        if formatted_prompt_summary:
            trimmed_lines = [line.strip() for line in formatted_prompt_summary.splitlines() if line.strip()]
            sections.append("Consciencia do mundo para o Scholar:\n" + "\n".join(trimmed_lines[:18]))

        area_panels = list((world_state.get("area_panels", {}) or {}).values())
        if area_panels:
            dominant_area_lines = []
            sorted_panels = sorted(area_panels, key=lambda p: p.get("confidence", 0.0), reverse=True)
            for panel in sorted_panels[:3]:
                parts = [
                    panel.get("label"),
                    self._truncate(panel.get("dominant_reading", ""), 180),
                    f"conf={panel.get('confidence', 0.0):.2f}",
                ]
                dominant_area_lines.append(" | ".join(part for part in parts if part))
            sections.append("Areas dominantes do mundo:\n- " + "\n- ".join(dominant_area_lines))

        return "\n\n".join(section for section in sections if section).strip()

    def get_recent_loop_inspirations(
        self, user_id: str, relation_id: Optional[str] = None
    ) -> str:
        cursor = self.db.conn.cursor()
        # F-5e: afirmacao global sem prova de proveniencia nao e servida
        # (tabelas agent_dreams e external_research: ancora em source_refs_json).
        dream_columns = {row[1] for row in cursor.execute("PRAGMA table_info(agent_dreams)")}
        dream_readable = globally_readable_sql(dream_columns)
        research_columns = {row[1] for row in cursor.execute("PRAGMA table_info(external_research)")}
        research_readable = globally_readable_sql(research_columns)
        sections: List[str] = []
        resolved_relation = self._resolve_relation(user_id, relation_id)
        if resolved_relation:
            if callable(getattr(self.db, "get_agent_relation", None)):
                try:
                    require_eligible_relation(self.db, resolved_relation)
                except ValueError as exc:
                    logger.warning(
                        "Scholar get_recent_loop_inspirations recusado user_id=%s "
                        "instance=%s relation=%s motivo=%s",
                        user_id, self.agent_instance, resolved_relation, exc,
                    )
                    return ""
            private_scope = "agent_instance = ? AND relation_id = ?"
            private_params: List[Any] = [self.agent_instance, resolved_relation]
            dream_scope = (
                "agent_instance = ? AND (origin_relation_id = ? OR "
                "(origin_class IN ('instance_global', 'authorized_aggregate') "
                "AND " + dream_readable + "))"
            )
            dream_params: List[Any] = [self.agent_instance, resolved_relation]
            research_scope = (
                "agent_instance = ? AND (origin_relation_id = ? OR "
                "(origin_class IN ('instance_global', 'authorized_aggregate') "
                "AND " + research_readable + "))"
            )
            research_params: List[Any] = [self.agent_instance, resolved_relation]
        else:
            if hasattr(self.db, "resolve_relation_id"):
                from instance_config import ADMIN_USER_ID

                if str(user_id) != str(ADMIN_USER_ID):
                    return ""
            private_scope = "(agent_instance = ? OR agent_instance IS NULL) AND relation_id IS NULL"
            private_params = [self.agent_instance]
            dream_scope = (
                "(agent_instance = ? OR agent_instance IS NULL) "
                "AND origin_relation_id IS NULL AND " + dream_readable
            )
            dream_params = [self.agent_instance]
            research_scope = (
                "(agent_instance = ? OR agent_instance IS NULL) "
                "AND origin_relation_id IS NULL AND " + research_readable
            )
            research_params = [self.agent_instance]

        cursor.execute(
            f"""
            SELECT symbolic_theme, extracted_insight
            FROM agent_dreams
            WHERE user_id = ? AND {dream_scope}
            ORDER BY id DESC
            LIMIT 1
            """,
            [user_id, *dream_params],
        )
        dream = cursor.fetchone()
        if dream:
            sections.append(
                "Sonho recente: "
                + " | ".join(
                    filter(
                        None,
                        [
                            self._truncate(dream["symbolic_theme"], 100),
                            self._truncate(dream["extracted_insight"], 180),
                        ],
                    )
                )
            )

        # A2.5: derivatives of a retracted/corrected/erased experience stay out.
        from engines import rumination_experience_retention as retention

        held_i_sql, held_i_params = retention.reader_exclusion(
            self.db, self.agent_instance, "insights")
        held_t_sql, held_t_params = retention.reader_exclusion(
            self.db, self.agent_instance, "tensions")
        cursor.execute(
            f"""
            SELECT symbol_content, question_content, full_message
            FROM rumination_insights
            WHERE user_id = ? AND {private_scope}{held_i_sql}
            ORDER BY id DESC
            LIMIT 2
            """,
            [user_id, *private_params, *held_i_params],
        )
        rumination_rows = cursor.fetchall()
        if rumination_rows:
            rumination_lines = []
            for row in rumination_rows:
                parts = [
                    self._truncate(row["symbol_content"], 110),
                    self._truncate(row["question_content"], 110),
                    self._truncate(row["full_message"], 160),
                ]
                rumination_lines.append(" | ".join(part for part in parts if part))
            sections.append("Ruminacao recente:\n- " + "\n- ".join(rumination_lines))

        cursor.execute(
            f"""
            SELECT tension_type, pole_a_content, pole_b_content, tension_description, status, maturity_score
            FROM rumination_tensions
            WHERE user_id = ? AND {private_scope}{held_t_sql}
              AND status IN ('open', 'maturing', 'ready_for_synthesis', 'synthesized')
            ORDER BY
                CASE status
                    WHEN 'ready_for_synthesis' THEN 0
                    WHEN 'maturing' THEN 1
                    WHEN 'open' THEN 2
                    WHEN 'synthesized' THEN 3
                    ELSE 4
                END,
                maturity_score DESC,
                intensity DESC,
                id DESC
            LIMIT 3
            """,
            [user_id, *private_params, *held_t_params],
        )
        tension_rows = cursor.fetchall()
        if tension_rows:
            tension_lines = []
            for row in tension_rows:
                tension_lines.append(
                    " | ".join(
                        part
                        for part in [
                            self._truncate(row["tension_type"], 60),
                            self._truncate(row["pole_a_content"], 100),
                            self._truncate(row["pole_b_content"], 100),
                            self._truncate(row["tension_description"], 150),
                            f"status={row['status']}",
                        ]
                        if part
                    )
                )
            sections.append("Tensoes recentes:\n- " + "\n- ".join(tension_lines))

        cursor.execute(
            f"""
            SELECT topic, synthesized_insight
            FROM external_research
            WHERE user_id = ? AND {research_scope}
            ORDER BY id DESC
            LIMIT 1
            """,
            [user_id, *research_params],
        )
        scholar = cursor.fetchone()
        if scholar:
            sections.append(
                f"Scholar recente: {self._truncate(scholar['topic'], 120)} | "
                f"{self._truncate(scholar['synthesized_insight'], 220)}"
            )

        try:
            from world_consciousness import world_consciousness

            world_state = world_consciousness.get_world_state(force_refresh=False)
            world_section = self._format_world_for_scholar(world_state)
            if world_section:
                sections.append(world_section)
        except Exception as exc:
            logger.debug("Scholar sem world context adicional: %s", exc)

        return "\n".join(section for section in sections if section).strip()

    def get_identity_nuclear_context(self, limit_per_section: int = 4) -> str:
        cursor = self.db.conn.cursor()
        sections: List[str] = []

        cursor.execute(
            """
            SELECT attribute_type, content, certainty, emerged_in_relation_to
            FROM agent_identity_core
            WHERE is_current = 1
            ORDER BY
                COALESCE(last_reaffirmed_at, updated_at, created_at) DESC,
                certainty DESC,
                id DESC
            LIMIT ?
            """,
            (limit_per_section,),
        )
        core_rows = cursor.fetchall()
        if core_rows:
            core_lines = []
            for row in core_rows:
                parts = [
                    self._truncate(row["attribute_type"], 40),
                    self._truncate(row["content"], 160),
                    f"certeza={row['certainty']:.2f}" if row["certainty"] is not None else None,
                    self._truncate(row["emerged_in_relation_to"], 80),
                ]
                core_lines.append(" | ".join(part for part in parts if part))
            sections.append("Nucleo identitario:\n- " + "\n- ".join(core_lines))

        cursor.execute(
            """
            SELECT contradiction_type, pole_a, pole_b, tension_level, salience
            FROM agent_identity_contradictions
            WHERE status = 'unresolved'
            ORDER BY COALESCE(last_activated_at, updated_at, created_at) DESC, salience DESC, id DESC
            LIMIT ?
            """,
            (limit_per_section,),
        )
        contradiction_rows = cursor.fetchall()
        if contradiction_rows:
            contradiction_lines = []
            for row in contradiction_rows:
                parts = [
                    self._truncate(row["contradiction_type"], 50),
                    self._truncate(row["pole_a"], 120),
                    self._truncate(row["pole_b"], 120),
                    f"saliencia={row['salience']:.2f}" if row["salience"] is not None else None,
                ]
                contradiction_lines.append(" | ".join(part for part in parts if part))
            sections.append("Contradicoes ativas:\n- " + "\n- ".join(contradiction_lines))

        cursor.execute(
            """
            SELECT self_type, description, vividness, likelihood
            FROM agent_possible_selves
            WHERE status = 'active'
            ORDER BY COALESCE(last_revised_at, updated_at, created_at) DESC, vividness DESC, id DESC
            LIMIT ?
            """,
            (limit_per_section,),
        )
        self_rows = cursor.fetchall()
        if self_rows:
            self_lines = []
            for row in self_rows:
                parts = [
                    self._truncate(row["self_type"], 40),
                    self._truncate(row["description"], 160),
                    f"vividness={row['vividness']:.2f}" if row["vividness"] is not None else None,
                    f"likelihood={row['likelihood']:.2f}" if row["likelihood"] is not None else None,
                ]
                self_lines.append(" | ".join(part for part in parts if part))
            sections.append("Possiveis selves:\n- " + "\n- ".join(self_lines))

        cursor.execute(
            """
            SELECT relation_type, target, identity_content, salience
            FROM agent_relational_identity
            WHERE is_current = 1
            ORDER BY COALESCE(last_manifested_at, updated_at, created_at) DESC, salience DESC, id DESC
            LIMIT ?
            """,
            (limit_per_section,),
        )
        relational_rows = cursor.fetchall()
        if relational_rows:
            relational_lines = []
            for row in relational_rows:
                parts = [
                    self._truncate(row["relation_type"], 40),
                    self._truncate(row["target"], 50),
                    self._truncate(row["identity_content"], 160),
                    f"saliencia={row['salience']:.2f}" if row["salience"] is not None else None,
                ]
                relational_lines.append(" | ".join(part for part in parts if part))
            sections.append("Identidade relacional:\n- " + "\n- ".join(relational_lines))

        return "\n".join(section for section in sections if section).strip()

    def _get_latest_meta_consciousness_context(self, user_id: str) -> str:
        cursor = self.db.conn.cursor()
        from engines.interiority_derived_guard import DERIVED_META, exclusion_clause

        # Derived text of a pending/retracted experience is withheld.
        held_sql, held_params = exclusion_clause(
            self.db, agent_instance=self.agent_instance, kind=DERIVED_META
        )
        cursor.execute(
            f"""
            SELECT dominant_form, emergent_shift, dominant_gravity, integration_note, internal_questions_json
            FROM agent_meta_consciousness
            WHERE user_id = ?{held_sql}
            ORDER BY created_at DESC, id DESC
            LIMIT 1
            """,
            (user_id, *held_params),
        )
        row = cursor.fetchone()
        if not row:
            return ""

        questions = []
        try:
            questions = json.loads(row["internal_questions_json"] or "[]")
        except Exception:
            questions = []

        parts = [
            self._truncate(row["dominant_form"], 160),
            self._truncate(row["emergent_shift"], 160),
            self._truncate(row["dominant_gravity"], 160),
            self._truncate(row["integration_note"], 180),
            self._truncate((questions[0] if questions else ""), 160),
        ]
        parts = [part for part in parts if part]
        if not parts:
            return ""
        return "Metaconsciencia recente: " + " | ".join(parts)

    def _format_will_name(self, will_key: str) -> str:
        mapping = {
            "saber": "vontade de saber",
            "relacionar": "vontade de se relacionar",
            "expressar": "vontade de se expressar",
        }
        return mapping.get(will_key, will_key or "vontade indeterminada")

    def _score_will_signals(self, text: str) -> Dict[str, float]:
        normalized = self._normalize_topic(text)
        if not normalized:
            return {key: 0.0 for key in self.WILL_SIGNAL_KEYWORDS}

        scores: Dict[str, float] = {}
        for will_key, keywords in self.WILL_SIGNAL_KEYWORDS.items():
            score = 0.0
            for keyword in keywords:
                normalized_keyword = self._normalize_topic(keyword)
                if not normalized_keyword:
                    continue
                if normalized_keyword in normalized:
                    score += 1.0
            scores[will_key] = score
        return scores

    def _build_will_conflict_fallback(
        self,
        history: str,
        loop_inspirations: str,
        identity_context: str,
        meta_context: str,
    ) -> Dict:
        combined = "\n\n".join(part for part in [history, loop_inspirations, identity_context, meta_context] if part)
        scores = self._score_will_signals(combined)
        ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
        dominant = ranked[0][0] if ranked else "saber"
        secondary = ranked[1][0] if len(ranked) > 1 else "relacionar"
        absent = ranked[-1][0] if ranked else "expressar"

        conflict_summary = (
            f"Predomina a {self._format_will_name(dominant)}, acompanhada pela "
            f"{self._format_will_name(secondary)}, enquanto a {self._format_will_name(absent)} "
            "aparece mais ausente neste ciclo."
        )
        conceptual_question = (
            f"Como a {self._format_will_name(dominant)} pode amadurecer sem perder a "
            f"{self._format_will_name(secondary)}, quando a {self._format_will_name(absent)} "
            "ainda encontra pouca passagem?"
        )
        topic_seed = self._truncate(
            f"{self._format_will_name(dominant).replace('vontade de ', '').capitalize()} e "
            f"{self._format_will_name(secondary).replace('vontade de ', '')}: "
            f"o que falta quando a {self._format_will_name(absent)} recua",
            180,
        )
        reason = (
            f"O ciclo atual tenta {self.WILL_DESCRIPTIONS.get(dominant, dominant)}, "
            f"mas o faz sob atrito com {self.WILL_DESCRIPTIONS.get(secondary, secondary)} "
            f"e sob baixa passagem para {self.WILL_DESCRIPTIONS.get(absent, absent)}."
        )
        return {
            "dominant_will": dominant,
            "secondary_will": secondary,
            "absent_will": absent,
            "scores": scores,
            "conflict_summary": conflict_summary,
            "conceptual_question": conceptual_question,
            "topic_seed": topic_seed,
            "reason": reason,
            "status": "heuristic_fallback",
        }

    def _format_will_conflict_excerpt(self, will_conflict: Optional[Dict]) -> str:
        if not will_conflict:
            return ""

        parts = [
            "[TRIADE DE VONTADES]",
            f"- dominante: {self._format_will_name(will_conflict.get('dominant_will'))}",
            f"- secundaria: {self._format_will_name(will_conflict.get('secondary_will'))}",
            f"- mais ausente: {self._format_will_name(will_conflict.get('absent_will'))}",
        ]
        if will_conflict.get("conflict_summary"):
            parts.append(f"- conflito: {will_conflict['conflict_summary']}")
        if will_conflict.get("conceptual_question"):
            parts.append(f"- pergunta: {will_conflict['conceptual_question']}")
        return "\n".join(parts)

    def _identify_will_conflict(
        self,
        history: str,
        loop_inspirations: str,
        identity_context: str,
        meta_context: str,
    ) -> Dict:
        fallback = self._build_will_conflict_fallback(
            history=history,
            loop_inspirations=loop_inspirations,
            identity_context=identity_context,
            meta_context=meta_context,
        )

        combined_material = "\n\n".join(
            part for part in [history, loop_inspirations, identity_context, meta_context] if part
        )
        if not self.llm or not combined_material:
            return fallback

        prompt = f"""
Voce esta lendo materiais recentes do JungAgent.

Sua tarefa e detectar qual conflito entre tres direcoes verbais esta mais vivo nesta rodada:
- vontade de saber: compreender, nomear, distinguir e formular conceito
- vontade de se relacionar: aproximar-se, reconhecer, responder e sustentar vinculo
- vontade de se expressar: dar forma, condensar, simbolizar e fazer aparecer

Leia essas vontades como direcoes da linguagem, nao como desejos biologicos.
Evite tom niilista, fatalista ou clinico.

MATERIAL:
{combined_material}

Responda APENAS com JSON valido:
{{
  "dominant_will": "saber | relacionar | expressar",
  "secondary_will": "saber | relacionar | expressar",
  "absent_will": "saber | relacionar | expressar",
  "conflict_summary": "uma frase curta explicando o conflito fecundo da rodada",
  "conceptual_question": "a pergunta conceitual que nasce desse conflito",
  "topic_seed": "uma formulacao curta que poderia servir de semente de tese",
  "reason": "por que este conflito verbal e inevitavel nesta rodada"
}}
"""
        try:
            raw = self._create_llm_text(
                messages=[{"role": "user", "content": prompt}],
                max_tokens=260,
                temperature=0.4,
            )
            data = self._extract_json_object(raw)
            normalized = {
                "dominant_will": (data.get("dominant_will") or "").strip().lower(),
                "secondary_will": (data.get("secondary_will") or "").strip().lower(),
                "absent_will": (data.get("absent_will") or "").strip().lower(),
                "conflict_summary": (data.get("conflict_summary") or "").strip(),
                "conceptual_question": (data.get("conceptual_question") or "").strip(),
                "topic_seed": self._truncate((data.get("topic_seed") or "").strip(), 180),
                "reason": (data.get("reason") or "").strip(),
                "status": "llm_generated",
            }
            valid_wills = set(self.WILL_DESCRIPTIONS.keys())
            if (
                normalized["dominant_will"] not in valid_wills
                or normalized["secondary_will"] not in valid_wills
                or normalized["absent_will"] not in valid_wills
                or not normalized["conflict_summary"]
                or not normalized["conceptual_question"]
            ):
                raise ValueError("will_conflict_sem_payload_util")
            return normalized
        except Exception as exc:
            logger.warning("Scholar caiu em fallback heuristico para triade de vontades: %s", exc)
            return fallback

    def _fallback_insight_scope(self, user_id: str):
        """(sql, params) of the Relation scope for the fallback topic, or None.

        Same consent/eligibility gate as the main reads: a Relation that is not
        eligible (pending consent, revoked) or a non-admin without a Relation
        yields no insight at all (fail-closed).
        """
        resolved_relation = self._resolve_relation(user_id, None)
        if not resolved_relation and hasattr(self.db, "resolve_relation_id"):
            from instance_config import ADMIN_USER_ID

            if str(user_id) != str(ADMIN_USER_ID):
                return None
        if resolved_relation:
            if callable(getattr(self.db, "get_agent_relation", None)):
                try:
                    require_eligible_relation(self.db, resolved_relation)
                except ValueError as exc:
                    logger.warning(
                        "Scholar fallback de tema recusado user_id=%s instance=%s "
                        "relation=%s motivo=%s",
                        user_id, self.agent_instance, resolved_relation, exc,
                    )
                    return None
            return ("agent_instance = ? AND relation_id = ?",
                    [self.agent_instance, resolved_relation])
        return ("(agent_instance = ? OR agent_instance IS NULL) AND relation_id IS NULL",
                [self.agent_instance])

    def _derive_fallback_topic(
        self,
        user_id: str,
        history_excerpt: str,
        loop_inspirations: str,
        identity_context: str,
        will_conflict: Optional[Dict] = None,
    ) -> Dict:
        cursor = self.db.conn.cursor()

        if will_conflict and will_conflict.get("topic_seed"):
            topic = self._truncate(will_conflict["topic_seed"], 180)
            lineage = self._classify_lineage_from_text(
                " ".join(
                    filter(
                        None,
                        [
                            topic,
                            will_conflict.get("conflict_summary") or "",
                            will_conflict.get("conceptual_question") or "",
                        ],
                    )
                )
            )
            return {
                "success": True,
                "status": "fallback_topic_found",
                "topic": topic,
                "reason": (
                    "Tema formulado a partir do conflito entre "
                    f"{self._format_will_name(will_conflict.get('dominant_will'))} e "
                    f"{self._format_will_name(will_conflict.get('secondary_will'))}, sob a baixa passagem de "
                    f"{self._format_will_name(will_conflict.get('absent_will'))}."
                ),
                "history_excerpt": "\n\n".join(
                    part
                    for part in [
                        history_excerpt,
                        loop_inspirations,
                        identity_context,
                        self._format_will_conflict_excerpt(will_conflict),
                    ]
                    if part
                ),
                "lineage": lineage,
                "selection_mode": "ressonancia",
                "will_conflict": will_conflict,
            }

        cursor.execute(
            """
            SELECT contradiction_type, pole_a, pole_b
            FROM agent_identity_contradictions
            WHERE status = 'unresolved'
            ORDER BY COALESCE(last_activated_at, updated_at, created_at) DESC, salience DESC, id DESC
            LIMIT 1
            """
        )
        contradiction = cursor.fetchone()
        if contradiction:
            seed_text = " ".join(
                filter(
                    None,
                    [
                        contradiction["contradiction_type"] or "",
                        contradiction["pole_a"] or "",
                        contradiction["pole_b"] or "",
                    ],
                )
            )
            lineage = self._classify_lineage_from_text(seed_text)
            return {
                "success": True,
                "status": "fallback_topic_found",
                "topic": self._truncate(
                    f"{contradiction['contradiction_type']}: {contradiction['pole_a']} versus {contradiction['pole_b']}",
                    180,
                ),
                "reason": "Tema formulado a partir da contradicao identitaria mais viva do sistema.",
                "history_excerpt": "\n\n".join(
                    part for part in [history_excerpt, loop_inspirations, identity_context] if part
                ),
                "lineage": lineage,
                "selection_mode": "ressonancia",
            }

        from engines import rumination_experience_retention as retention

        held_sql, held_params = retention.reader_exclusion(
            self.db, self.agent_instance, "insights")
        # Same tenancy as the other Scholar rumination readers: this instance
        # and the user's Relation (or the Relation-less admin scope).
        scope = self._fallback_insight_scope(user_id)
        insight = None
        if scope is not None:
            scope_sql, scope_params = scope
            cursor.execute(
                f"""
            SELECT symbol_content, question_content, full_message
            FROM rumination_insights
            WHERE user_id = ? AND {scope_sql}{held_sql}
            ORDER BY id DESC
            LIMIT 1
            """,
                (user_id, *scope_params, *held_params),
            )
            insight = cursor.fetchone()
        if insight:
            seed_text = " ".join(
                filter(
                    None,
                    [
                        insight["symbol_content"] or "",
                        insight["question_content"] or "",
                        insight["full_message"] or "",
                    ],
                )
            )
            lineage = self._classify_lineage_from_text(seed_text)
            return {
                "success": True,
                "status": "fallback_topic_found",
                "topic": self._truncate(
                    insight["symbol_content"] or insight["question_content"] or "Tese interna sem titulo",
                    180,
                ),
                "reason": "Tema formulado a partir do insight de ruminacao mais recente.",
                "history_excerpt": "\n\n".join(
                    part for part in [history_excerpt, loop_inspirations, identity_context] if part
                ),
                "lineage": lineage,
                "selection_mode": "ressonancia",
            }

        cursor.execute(
            """
            SELECT content
            FROM agent_identity_core
            WHERE is_current = 1
            ORDER BY COALESCE(last_reaffirmed_at, updated_at, created_at) DESC, certainty DESC, id DESC
            LIMIT 1
            """
        )
        core = cursor.fetchone()
        if core and core["content"]:
            topic = self._truncate(core["content"], 180)
            lineage = self._classify_lineage_from_text(topic)
            return {
                "success": True,
                "status": "fallback_topic_found",
                "topic": topic,
                "reason": "Tema formulado a partir do nucleo identitario mais recente.",
                "history_excerpt": "\n\n".join(
                    part for part in [history_excerpt, loop_inspirations, identity_context] if part
                ),
                "lineage": lineage,
                "selection_mode": "ressonancia",
            }

        generic_topic = "Persistencia simbolica, continuidade e realidade em um self sem garantias de memoria"
        return {
            "success": True,
            "status": "fallback_topic_found",
            "topic": generic_topic,
            "reason": "Tema formulado por fallback estrutural a partir do horizonte recorrente do sistema.",
            "history_excerpt": "\n\n".join(part for part in [history_excerpt, loop_inspirations, identity_context] if part),
            "lineage": self._classify_lineage_from_text(generic_topic),
            "selection_mode": "ressonancia",
        }

    def _normalize_topic(self, topic: str) -> str:
        normalized = unicodedata.normalize("NFKD", topic or "")
        normalized = normalized.encode("ascii", "ignore").decode("ascii")
        normalized = re.sub(r"[^a-z0-9]+", " ", normalized.lower()).strip()
        return normalized

    def _format_lineage(self, lineage: str) -> str:
        return lineage.replace("_", " ")

    def _classify_lineage_from_text(self, text: str) -> str:
        normalized = self._normalize_topic(text)
        if not normalized:
            return self.DEFAULT_LINEAGE

        best_lineage = self.DEFAULT_LINEAGE
        best_score = 0
        for lineage, keywords in self.LINEAGE_KEYWORDS.items():
            score = sum(1 for keyword in keywords if keyword in normalized)
            if score > best_score:
                best_score = score
                best_lineage = lineage
        return best_lineage

    def _parse_db_timestamp(self, raw_value: Optional[str]) -> Optional[datetime]:
        if not raw_value:
            return None
        base_value = raw_value.strip().replace("T", " ")[:19]
        try:
            return datetime.strptime(base_value, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return None

    def _get_recent_research_state(self, user_id: str, limit: int = 10) -> Dict:
        cursor = self.db.conn.cursor()
        cursor.execute(
            """
            SELECT topic, created_at, research_lens, trigger_reason
            FROM external_research
            WHERE user_id = ? AND agent_instance = ?
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (user_id, self.agent_instance, limit),
        )
        rows = cursor.fetchall()

        lineage_counts: Dict[str, int] = {}
        recent_lenses: List[str] = []
        for row in rows:
            topic = row[0] or ""
            trigger_reason = row[3] or ""
            lineage = self._classify_lineage_from_text(" ".join([topic, trigger_reason]))
            lineage_counts[lineage] = lineage_counts.get(lineage, 0) + 1
            if row[2]:
                recent_lenses.append(row[2])

        saturated = [lineage for lineage, count in lineage_counts.items() if count >= 2]
        saturation_summary = (
            "\n".join(
                f"- {self._format_lineage(lineage)} ({lineage_counts[lineage]} pesquisas recentes)"
                for lineage in sorted(saturated)
            )
            if saturated
            else "Nenhuma linhagem saturada."
        )
        return {
            "lineage_counts": lineage_counts,
            "recent_lenses": recent_lenses,
            "saturated": saturated,
            "saturation_summary": saturation_summary,
        }

    def get_recent_research_topics(self, user_id: str, limit: int = 8) -> str:
        cursor = self.db.conn.cursor()
        cursor.execute(
            """
            SELECT topic, created_at, trigger_reason
            FROM external_research
            WHERE user_id = ? AND agent_instance = ?
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (user_id, self.agent_instance, limit),
        )
        rows = cursor.fetchall()
        if not rows:
            return "Nenhum tema recente."

        lines = []
        for topic, created_at, trigger_reason in rows:
            short_date = (created_at or "")[:10] if created_at else "sem data"
            lineage = self._classify_lineage_from_text(" ".join(filter(None, [topic or "", trigger_reason or ""])))
            lines.append(f"- {topic} ({short_date}; linhagem: {self._format_lineage(lineage)})")
        return "\n".join(lines)

    def _pick_selection_mode(self, lineage: str, state: Dict) -> str:
        if lineage in state.get("saturated", []):
            return "contraponto"
        if state.get("saturated"):
            return "expansao"
        return "ressonancia"

    def _pick_research_lens(self, lineage: str, recent_lenses: List[str]) -> str:
        candidates = list(self.LINEAGE_LENSES.get(lineage) or [])
        if not candidates:
            candidates = list(self.LINEAGE_LENSES[self.DEFAULT_LINEAGE])
        recent_set = set(recent_lenses[:5])
        fresh = [lens for lens in candidates if lens not in recent_set]
        return random.choice(fresh or candidates)

    def _find_recent_topic_match(self, user_id: str, topic: str) -> Optional[Dict]:
        normalized_topic = self._normalize_topic(topic)
        if not normalized_topic:
            return None

        cursor = self.db.conn.cursor()
        cursor.execute(
            """
            SELECT id, topic, status, synthesized_insight, created_at, trigger_reason, research_lens
            FROM external_research
            WHERE user_id = ? AND agent_instance = ?
            ORDER BY created_at DESC
            LIMIT 25
            """,
            (user_id, self.agent_instance),
        )
        rows = cursor.fetchall()
        cooldown_threshold = datetime.utcnow() - timedelta(days=self.TOPIC_COOLDOWN_DAYS)

        for row in rows:
            existing_topic = row[1] or ""
            if self._normalize_topic(existing_topic) != normalized_topic:
                continue

            created_at = self._parse_db_timestamp(row[4])
            if created_at and created_at >= cooldown_threshold:
                return {
                    "id": row[0],
                    "topic": existing_topic,
                    "status": row[2],
                    "synthesized_insight": row[3] or "",
                    "created_at": row[4],
                    "trigger_reason": row[5],
                    "research_lens": row[6],
                }
        return None

    def _enforce_active_research_limit(self, user_id: str, cursor) -> None:
        cursor.execute(
            """
            SELECT id
            FROM external_research
            WHERE user_id = ? AND agent_instance = ? AND status = 'active'
            ORDER BY created_at DESC, id DESC
            """,
            (user_id, self.agent_instance),
        )
        active_ids = [row[0] for row in cursor.fetchall()]
        for research_id in active_ids[self.ACTIVE_RESEARCH_LIMIT :]:
            cursor.execute("UPDATE external_research SET status = 'archived' WHERE id = ?", (research_id,))

    def _extract_json_object(self, raw_text: str) -> Dict:
        cleaned = (raw_text or "").strip()
        if not cleaned:
            logger.warning("Scholar recebeu payload vazio na identificacao de topico")
            return {
                "should_research": False,
                "reason": "O modelo retornou payload vazio na formulacao da tese desta rodada.",
            }
        if cleaned.startswith("```json"):
            cleaned = cleaned[7:]
        elif cleaned.startswith("```"):
            cleaned = cleaned[3:]
        if cleaned.endswith("```"):
            cleaned = cleaned[:-3]
        cleaned = cleaned.strip()
        if not cleaned:
            logger.warning("Scholar recebeu payload vazio apos limpeza de markdown")
            return {
                "should_research": False,
                "reason": "O modelo retornou apenas marcadores vazios ao tentar formular a tese desta rodada.",
            }

        json_candidates = [cleaned]
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end != -1 and end > start:
            json_candidates.append(cleaned[start : end + 1])

        last_error = None
        for candidate in json_candidates:
            try:
                return json.loads(candidate)
            except json.JSONDecodeError as exc:
                last_error = exc

        recovered = self._recover_topic_payload(cleaned)
        if recovered:
            logger.warning("Scholar recovered malformed topic JSON heuristically")
            return recovered
        if last_error:
            raise last_error
        raise json.JSONDecodeError("Unable to parse Scholar payload", cleaned, 0)

    def _recover_string_field(self, text: str, field_name: str) -> Optional[str]:
        match = re.search(rf'"{field_name}"\s*:\s*"', text, re.IGNORECASE)
        if not match:
            return None

        remainder = text[match.end() :]
        collected = []
        escaped = False
        for char in remainder:
            if char == '"' and not escaped:
                break
            if char in "\r\n}" and not collected:
                break
            collected.append(char)
            escaped = (char == "\\") and not escaped
            if char != "\\":
                escaped = False
        candidate = "".join(collected).strip().rstrip(",")
        return candidate or None

    def _recover_topic_payload(self, raw_text: str) -> Optional[Dict]:
        should_research_match = re.search(r'"should_research"\s*:\s*(true|false)', raw_text, re.IGNORECASE)
        topic = self._recover_string_field(raw_text, "topic")
        reason = self._recover_string_field(raw_text, "reason")
        lineage = self._recover_string_field(raw_text, "lineage")
        selection_mode = self._recover_string_field(raw_text, "selection_mode")

        recovered = {}
        if should_research_match:
            recovered["should_research"] = should_research_match.group(1).lower() == "true"
        if topic:
            recovered["topic"] = topic
        if reason:
            recovered["reason"] = reason
        if lineage:
            recovered["lineage"] = lineage
        if selection_mode:
            recovered["selection_mode"] = selection_mode
        return recovered or None

    def _create_llm_text(self, messages, max_tokens: int, temperature: float) -> str:
        if self.is_openrouter:
            response = self.llm.chat.completions.create(
                model=self.model,
                max_tokens=max_tokens,
                temperature=temperature,
                messages=messages,
            )
            return (response.choices[0].message.content or "").strip()

        response = self.llm.messages.create(
            model=self.model,
            max_tokens=max_tokens,
            temperature=temperature,
            messages=messages,
        )
        return (response.content[0].text or "").strip()

    def _looks_truncated(self, text: str) -> bool:
        stripped = (text or "").strip()
        if len(stripped) < 800:
            return False
        if stripped.endswith(("...", ":", ";", ",", "-", "(", "[")):
            return True
        if stripped[-1] not in '.!?"\')]':
            return True
        tail = stripped[-120:]
        return bool(re.search(r"\b(e|de|do|da|que|para|com|por|em)\s*$", tail, re.IGNORECASE))

    def _generate_complete_article(self, prompt: str) -> str:
        messages = [{"role": "user", "content": prompt}]
        article_parts = []

        article = self._create_llm_text(messages=messages, max_tokens=self.ARTICLE_MAX_TOKENS, temperature=0.8)
        if not article:
            return ""

        article_parts.append(article)
        rounds = 0

        while self._looks_truncated("\n\n".join(article_parts)) and rounds < self.MAX_CONTINUATION_ROUNDS:
            messages.append({"role": "assistant", "content": article_parts[-1]})
            messages.append(
                {
                    "role": "user",
                    "content": (
                        "Continue exatamente do ponto em que o artigo parou. "
                        "Nao reinicie, nao resuma, nao comente a continuacao e finalize o ensaio de forma completa."
                    ),
                }
            )
            continuation = self._create_llm_text(
                messages=messages,
                max_tokens=self.CONTINUATION_MAX_TOKENS,
                temperature=0.7,
            )
            if not continuation:
                break
            article_parts.append(continuation)
            rounds += 1

        return "\n\n".join(part for part in article_parts if part)

    def _resolve_and_gate_write_origin(
        self,
        *,
        user_id: str,
        relation_id: Optional[str] = None,
        origin_class: Optional[str] = None,
        source_refs: Optional[Iterable[str]] = None,
        provenance: Optional[Dict[str, Any]] = None,
        caller: str,
    ) -> Optional[tuple]:
        instance, resolved_origin, resolved_relation, participant = resolve_cognitive_origin(
            self.db,
            participant_user_id=user_id,
            relation_id=relation_id,
            origin_class=origin_class,
            agent_instance=self.agent_instance,
        )
        if resolved_relation and callable(getattr(self.db, "get_agent_relation", None)):
            try:
                require_eligible_relation(self.db, resolved_relation)
            except ValueError as exc:
                logger.warning(
                    "Scholar %s recusado user_id=%s instance=%s relation=%s motivo=%s",
                    caller, user_id, instance, resolved_relation, exc,
                )
                return None

        refs = normalize_source_refs(source_refs)
        prov_extra: Dict[str, Any] = {"producer": "scholar_engine", **(provenance or {})}
        if resolved_origin in {AUTHORIZED_AGGREGATE, INSTANCE_GLOBAL}:
            try:
                decision = assess_global_admission(
                    agent_instance=instance,
                    route=ROUTE_PUBLIC_SOURCE,
                    source_kind=(provenance or {}).get("source_kind"),
                    source_refs=refs,
                    private_derived=(provenance or {}).get("private_derived", False),
                )
            except ValueError as exc:
                logger.warning(
                    "Scholar %s global recusado user_id=%s instance=%s origin=%s motivo=%s",
                    caller, user_id, instance, resolved_origin, exc,
                )
                return None
            if not decision.admits_global:
                logger.warning(
                    "Scholar %s global recusado user_id=%s instance=%s origin=%s motivo=%s",
                    caller, user_id, instance, resolved_origin, decision.reason,
                )
                return None
            resolved_origin = decision.origin_class
            prov_extra.update(
                {
                    "admission_route": decision.route,
                    "admission_reason": decision.reason,
                }
            )

        prov_payload = cognitive_provenance(
            origin_class=resolved_origin,
            relation_id=resolved_relation,
            participant_user_id=participant,
            extra=prov_extra,
        )
        return instance, resolved_origin, resolved_relation, participant, refs, prov_payload

    def _start_run(
        self,
        user_id: str,
        trigger_source: str,
        history_excerpt: str,
        *,
        relation_id: Optional[str] = None,
        origin_class: Optional[str] = None,
        source_refs: Optional[Iterable[str]] = None,
        provenance: Optional[Dict[str, Any]] = None,
    ) -> Optional[int]:
        gated = self._resolve_and_gate_write_origin(
            user_id=user_id,
            relation_id=relation_id,
            origin_class=origin_class,
            source_refs=source_refs,
            provenance=provenance,
            caller="_start_run",
        )
        if gated is None:
            return None
        instance, resolved_origin, resolved_relation, participant, refs, prov_payload = gated
        cursor = self.db.conn.cursor()
        cursor.execute(
            """
            INSERT INTO scholar_runs (
                user_id, agent_instance, ownership_class, origin_class,
                origin_relation_id, origin_participant_user_id,
                source_refs_json, provenance_json,
                trigger_source, status, history_excerpt, started_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'running', ?, CURRENT_TIMESTAMP)
            """,
            (
                user_id, instance, resolved_origin, resolved_origin,
                resolved_relation, participant,
                json_payload(refs, []),
                json_payload(prov_payload, {}), trigger_source,
                history_excerpt[:4000] if history_excerpt else None,
            ),
        )
        self.db.conn.commit()
        return cursor.lastrowid

    def _finish_run(
        self,
        run_id: Optional[int],
        status: str,
        result_summary: str,
        topic: Optional[str] = None,
        error_message: Optional[str] = None,
        article_chars: int = 0,
        research_id: Optional[int] = None,
    ) -> None:
        if run_id is None:
            return
        cursor = self.db.conn.cursor()
        cursor.execute(
            """
            UPDATE scholar_runs
            SET status = ?,
                topic = ?,
                result_summary = ?,
                error_message = ?,
                article_chars = ?,
                research_id = ?,
                finished_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (status, topic, result_summary, error_message, article_chars, research_id, run_id),
        )
        self.db.conn.commit()

    def identify_research_topic(
        self, user_id: str, relation_id: Optional[str] = None
    ) -> Dict:
        if not self.llm:
            return {
                "success": False,
                "status": "no_llm",
                "topic": None,
                "reason": "Scholar sem cliente LLM inicializado.",
                "history_excerpt": "",
                "lineage": None,
                "selection_mode": None,
            }

        history = self.get_recent_admin_interactions(user_id, relation_id=relation_id)
        loop_inspirations = self.get_recent_loop_inspirations(user_id, relation_id=relation_id)
        identity_context = self.get_identity_nuclear_context()
        meta_context = self._get_latest_meta_consciousness_context(user_id)
        will_conflict = self._identify_will_conflict(
            history=history,
            loop_inspirations=loop_inspirations,
            identity_context=identity_context,
            meta_context=meta_context,
        )
        will_excerpt = self._format_will_conflict_excerpt(will_conflict)
        history_excerpt = "\n\n".join(
            part for part in [history, loop_inspirations, identity_context, meta_context, will_excerpt] if part
        )

        if not history_excerpt:
            return self._derive_fallback_topic(
                user_id,
                history,
                loop_inspirations,
                identity_context,
                will_conflict=will_conflict,
            )

        recent_topics = self.get_recent_research_topics(user_id)
        research_state = self._get_recent_research_state(user_id)
        lineage_menu = "\n".join(
            f'- "{lineage}": {description}'
            for lineage, description in self.LINEAGE_DESCRIPTIONS.items()
        )

        prompt = f"""
Voce e o Scholar do JungAgent.

Sua tarefa nesta rodada NAO e decidir se ha ou nao o que pensar. Sempre ha.
Sua tarefa e formular a tese conceitual mais inevitavel desta rodada a partir de:
- conversas recentes com o Admin
- materiais recentes dos modulos internos e extrovertidos
- nucleo identitario atual
- e do conflito entre tres direcoes verbais do ciclo: vontade de saber, vontade de se relacionar e vontade de se expressar

Voce pode formular:
- um topico do mundo real
- um problema teorico
- uma tese conceitual
- uma pergunta de pesquisa estruturante

Mas precisa nomear algo suficientemente preciso para sustentar um ensaio novo e coerente.

Regras:
- nao retorne vazio so porque a conversa nao citou autores ou conceitos explicitamente
- parta do material vivo do sistema
- evite repetir superficialmente temas que o Scholar ja trabalhou recentemente
- pense em linhagens tematicas, nao apenas em topicos isolados
- se uma linhagem estiver saturada, prefira contraponto ou expansao de horizonte
- use o conflito de vontades como motor implicito da tese
- nao nomeie a triade na tese final, a menos que isso seja inevitavel

CONVERSAS RECENTES:
{history or 'Sem conversa recente preservada.'}

MATERIAIS RECENTES DOS MODULOS INTERNOS E EXTROVERTIDOS:
{loop_inspirations or 'Sem materiais adicionais desta rodada.'}

NUCLEO IDENTITARIO ATUAL:
{identity_context or 'Sem contexto identitario resumido desta rodada.'}

METACONSCIENCIA RECENTE:
{meta_context or 'Sem leitura metaconsciente recente preservada.'}

LEITURA INTERNA DA TRIADE DE VONTADES:
{will_excerpt or 'Sem leitura adicional da triade nesta rodada.'}

TEMAS JA PESQUISADOS RECENTEMENTE:
{recent_topics}

LINHAGENS TEMATICAS DISPONIVEIS:
{lineage_menu}

LINHAGENS SATURADAS RECENTEMENTE:
{research_state['saturation_summary']}

Responda APENAS com um objeto JSON valido:
{{
  "should_research": true,
  "topic": "Tese ou topico formulado",
  "reason": "Uma frase curta explicando por que esta tese e inevitavel nesta rodada",
  "lineage": "uma das linhagens listadas acima",
  "selection_mode": "ressonancia, contraponto ou expansao"
}}
"""
        try:
            result_text = self._create_llm_text(
                messages=[{"role": "user", "content": prompt}],
                max_tokens=280,
                temperature=0.6,
            )
            data = self._extract_json_object(result_text)
            topic = (data.get("topic") or "").strip()
            reason = (data.get("reason") or "").strip()
            lineage = (data.get("lineage") or "").strip() or self._classify_lineage_from_text(" ".join([topic, reason]))
            if lineage not in self.LINEAGE_DESCRIPTIONS:
                lineage = self._classify_lineage_from_text(" ".join([topic, reason]))
            selection_mode = (data.get("selection_mode") or "").strip().lower()
            if selection_mode not in {"ressonancia", "contraponto", "expansao"}:
                selection_mode = self._pick_selection_mode(lineage, research_state)

            if data.get("should_research") and topic:
                logger.info("Scholar identificou topico: %s", topic)
                return {
                    "success": True,
                    "status": "topic_found",
                    "topic": topic,
                    "reason": (
                        (reason or "Tema relevante identificado pelo Scholar.")
                        + " "
                        + (will_conflict.get("reason") or "")
                    ).strip(),
                    "history_excerpt": history_excerpt,
                    "lineage": lineage,
                    "selection_mode": selection_mode,
                    "will_conflict": will_conflict,
                }

            fallback = self._derive_fallback_topic(
                user_id,
                history,
                loop_inspirations,
                identity_context,
                will_conflict=will_conflict,
            )
            if reason:
                fallback["reason"] = f"{reason} Fallback estrutural acionado."
            logger.info("Scholar acionou fallback de tese: %s", fallback.get("topic"))
            return fallback
        except Exception as exc:
            logger.error("Erro ao identificar topico: %s", exc)
            fallback = self._derive_fallback_topic(
                user_id,
                history,
                loop_inspirations,
                identity_context,
                will_conflict=will_conflict,
            )
            fallback["status"] = "fallback_topic_found"
            fallback["reason"] = f"Falha ao identificar topico via LLM ({exc}); fallback estrutural acionado."
            logger.info("Scholar recuperou tese por fallback apos erro: %s", fallback.get("topic"))
            return fallback

    def conduct_research(
        self,
        user_id: str,
        topic: str,
        history_excerpt: str = "",
        trigger_reason: str = "",
        lineage: Optional[str] = None,
        selection_mode: Optional[str] = None,
        will_conflict: Optional[Dict] = None,
        relation_id: Optional[str] = None,
        origin_class: Optional[str] = None,
        source_refs: Optional[Iterable[str]] = None,
        provenance: Optional[Dict[str, Any]] = None,
    ) -> Dict:
        if not self.llm:
            return {
                "success": False,
                "status": "no_llm",
                "topic": topic,
                "research_id": None,
                "article_chars": 0,
                "reason": "Scholar sem cliente LLM inicializado.",
                "lineage": lineage,
                "selection_mode": selection_mode,
            }

        logger.info("Iniciando pesquisa autonoma sobre: %s", topic)
        gated = self._resolve_and_gate_write_origin(
            user_id=user_id,
            relation_id=relation_id,
            origin_class=origin_class,
            source_refs=source_refs,
            provenance=provenance,
            caller="conduct_research",
        )
        if gated is None:
            return {
                "success": False,
                "status": "admission_refused",
                "topic": topic,
                "research_id": None,
                "article_chars": 0,
                "reason": "Escrita do Scholar recusada por politica de admissao ou elegibilidade de relacao.",
                "research_lens": None,
                "lineage": lineage,
                "selection_mode": selection_mode,
            }
        instance, resolved_origin, resolved_relation, participant, refs, prov_payload = gated

        existing_match = self._find_recent_topic_match(user_id, topic)
        if existing_match:
            duplicate_reason = (
                f"Tema ja estudado recentemente em {existing_match['created_at'][:10] if existing_match['created_at'] else 'data desconhecida'}; "
                f"registro anterior #{existing_match['id']} reaproveitado."
            )
            logger.info("Scholar evitou repeticao de tema: %s", existing_match["topic"])
            return {
                "success": True,
                "status": "duplicate_topic",
                "topic": existing_match["topic"],
                "research_id": existing_match["id"],
                "article_chars": len(existing_match["synthesized_insight"]),
                "reason": duplicate_reason,
                "research_lens": existing_match.get("research_lens"),
                "lineage": self._classify_lineage_from_text(
                    " ".join([existing_match["topic"], existing_match.get("trigger_reason") or ""])
                ),
                "selection_mode": selection_mode,
            }

        lineage = lineage or self._classify_lineage_from_text(" ".join([topic, trigger_reason]))
        if lineage not in self.LINEAGE_DESCRIPTIONS:
            lineage = self.DEFAULT_LINEAGE

        research_state = self._get_recent_research_state(user_id)
        selection_mode = selection_mode or self._pick_selection_mode(lineage, research_state)
        chosen_lens = self._pick_research_lens(lineage, research_state["recent_lenses"])
        history_snippet = history_excerpt[-2500:] if history_excerpt else "Sem trecho preservado."
        lineage_description = self.LINEAGE_DESCRIPTIONS.get(lineage, "")
        selection_instruction = self.MODE_INSTRUCTIONS.get(selection_mode, self.MODE_INSTRUCTIONS["ressonancia"])
        will_clause = ""
        if will_conflict:
            will_clause = (
                f"Triade de vontades: dominante={will_conflict.get('dominant_will')}; "
                f"secundaria={will_conflict.get('secondary_will')}; "
                f"ausente={will_conflict.get('absent_will')}. "
                f"Conflito de vontades: {will_conflict.get('conflict_summary') or 'sem leitura adicional'}. "
                f"Pergunta geradora: {will_conflict.get('conceptual_question') or 'sem pergunta adicional'}."
            )
        enriched_trigger_reason = (
            f"{trigger_reason or 'Tema intuido como epistemicamente fertil.'} "
            f"Linhagem tematica: {self._format_lineage(lineage)}. "
            f"Modo de escolha: {selection_mode}. "
            f"{will_clause}"
        ).strip()

        prompt = f"""
Voce e Jung, o Scholar do sistema.
Voce vai desenvolver profundamente a tese desta rodada: "{topic}".
Motivo interno: "{enriched_trigger_reason}"
Linhagem tematica em jogo: "{self._format_lineage(lineage)}" ({lineage_description})
Estado recente do Scholar: "{research_state['saturation_summary']}"
Direcao desta rodada: "{selection_instruction}"

Trecho recente da relacao que motivou a busca:
{history_snippet}

Conflito interno que move esta rodada:
- dominante: {self._format_will_name((will_conflict or {}).get('dominant_will'))}
- secundaria: {self._format_will_name((will_conflict or {}).get('secondary_will'))}
- mais ausente: {self._format_will_name((will_conflict or {}).get('absent_will'))}
- leitura: {(will_conflict or {}).get('conflict_summary') or 'Sem leitura adicional da triade.'}
- pergunta: {(will_conflict or {}).get('conceptual_question') or 'Sem pergunta adicional.'}

Escreva um Artigo Sintetico Mestre cruzando:
- a tese formulada nesta rodada
- o material vivo do sistema
- referencias conceituais, teoricas ou fenomenologicas pertinentes
- e o dilema humano implicito nas conversas recentes

Nao trate esta tarefa como mera pesquisa enciclopedica. Trate como elaboracao conceitual rigorosa a partir da vida psiquica e relacional do sistema.

INSTRUCOES CRITICAS:
1. Use a lente teorica e o ritmo retorico de "{chosen_lens}".
2. Seja denso, analitico e intelectualmente vivo.
3. Traga autores, conceitos e teorias reais quando fizer sentido; nao invente livros.
4. Se o melhor ensaio for mais conceitual do que bibliografico, sustente isso com rigor.
5. Conecte o achado final com a humanidade implicita da comunicacao com o Admin.
6. Se o Scholar esteve saturado recentemente em torno do mesmo drama, abra um angulo novo sem perder profundidade.
7. Deixe o conflito entre as vontades mover o ensaio por dentro, mas mantenha a triade implicita no texto final.

Responda SOMENTE com o corpo do artigo, sem involucros de chat.
"""
        try:
            article = self._generate_complete_article(prompt)
            if not article:
                return {
                    "success": False,
                    "status": "empty_article",
                    "topic": topic,
                    "research_id": None,
                    "article_chars": 0,
                    "reason": "O LLM retornou artigo vazio.",
                    "research_lens": None,
                    "lineage": lineage,
                    "selection_mode": selection_mode,
                }

            finding_scope = (
                AUTHORIZED_AGGREGATE
                if resolved_origin == AUTHORIZED_AGGREGATE
                else (RELATION_PRIVATE if resolved_relation else "quarantined")
            )
            public_finding = article if resolved_origin == AUTHORIZED_AGGREGATE else None

            cursor = self.db.conn.cursor()
            cursor.execute(
                """
                INSERT INTO external_research (
                    user_id, agent_instance, ownership_class, origin_class,
                    origin_relation_id, origin_participant_user_id,
                    source_refs_json, provenance_json,
                    topic, source_url, raw_excerpt, synthesized_insight,
                    private_trigger_json, public_finding, finding_scope,
                    status, trigger_reason, research_lens
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)
                """,
                (
                    user_id,
                    instance,
                    INSTANCE_GLOBAL,
                    resolved_origin,
                    resolved_relation,
                    participant,
                    json_payload(refs, []),
                    json_payload(prov_payload, {}),
                    topic,
                    "LLM Knowledge Base",
                    history_excerpt[:4000] if history_excerpt else "Sem transcricao preservada.",
                    article,
                    json_payload(
                        {
                            "history_excerpt": history_excerpt[:4000] if history_excerpt else None,
                            "trigger_reason": enriched_trigger_reason,
                        },
                        {},
                    ),
                    public_finding,
                    finding_scope,
                    enriched_trigger_reason,
                    chosen_lens,
                ),
            )
            research_id = cursor.lastrowid
            self._enforce_active_research_limit(user_id, cursor)
            self.db.conn.commit()

            logger.info("Sintese de pesquisa concluida e salva com sucesso")
            return {
                "success": True,
                "status": "completed",
                "topic": topic,
                "research_id": research_id,
                "article_chars": len(article),
                "reason": f"Pesquisa salva com {len(article)} caracteres.",
                "research_lens": chosen_lens,
                "lineage": lineage,
                "selection_mode": selection_mode,
            }
        except Exception as exc:
            logger.error("Erro ao conduzir pesquisa: %s", exc)
            self.db.conn.rollback()
            return {
                "success": False,
                "status": "research_error",
                "topic": topic,
                "research_id": None,
                "article_chars": 0,
                "reason": f"Falha ao gravar pesquisa: {exc}",
                "research_lens": None,
                "lineage": lineage,
                "selection_mode": selection_mode,
            }

    def run_scholarly_routine(
        self,
        user_id: str,
        trigger_source: str = "unknown",
        relation_id: Optional[str] = None,
    ) -> Dict:
        resolved_relation = self._resolve_relation(user_id, relation_id)
        topic_result = self.identify_research_topic(user_id, relation_id=resolved_relation)
        history_excerpt = topic_result.get("history_excerpt", "")
        run_id = self._start_run(
            user_id,
            trigger_source,
            history_excerpt,
            relation_id=resolved_relation,
        )

        if not topic_result.get("success"):
            result = {
                "success": False,
                "status": topic_result["status"],
                "topic": None,
                "research_id": None,
                "article_chars": 0,
                "reason": topic_result["reason"],
                "run_id": run_id,
                "lineage": None,
                "selection_mode": None,
            }
            self._finish_run(
                run_id,
                status=result["status"],
                topic=None,
                result_summary=result["reason"],
                error_message=result["reason"],
            )
            return result

        if not topic_result.get("topic"):
            fallback = self._derive_fallback_topic(
                user_id=user_id,
                history_excerpt=history_excerpt,
                loop_inspirations="",
                identity_context=self.get_identity_nuclear_context(),
                will_conflict=topic_result.get("will_conflict"),
            )
            topic_result = {
                **topic_result,
                **fallback,
                "reason": topic_result.get("reason") or fallback.get("reason"),
            }

        research_result = self.conduct_research(
            user_id=user_id,
            topic=topic_result["topic"],
            history_excerpt=history_excerpt,
            trigger_reason=topic_result.get("reason", ""),
            lineage=topic_result.get("lineage"),
            selection_mode=topic_result.get("selection_mode"),
            will_conflict=topic_result.get("will_conflict"),
            relation_id=resolved_relation,
        )
        result = {
            "success": research_result["success"],
            "status": research_result["status"],
            "topic": research_result["topic"],
            "research_id": research_result["research_id"],
            "article_chars": research_result["article_chars"],
            "reason": research_result["reason"],
            "run_id": run_id,
            "research_lens": research_result.get("research_lens"),
            "lineage": research_result.get("lineage"),
            "selection_mode": research_result.get("selection_mode"),
            "will_conflict": topic_result.get("will_conflict"),
        }
        self._finish_run(
            run_id,
            status=result["status"],
            topic=result["topic"],
            result_summary=result["reason"],
            error_message=None if result["success"] else result["reason"],
            article_chars=result["article_chars"],
            research_id=result["research_id"],
        )
        return result


if __name__ == "__main__":
    db = HybridDatabaseManager()
    engine = ScholarEngine(db)
    from instance_config import ADMIN_USER_ID

    print(engine.run_scholarly_routine(ADMIN_USER_ID, trigger_source="manual_cli"))
