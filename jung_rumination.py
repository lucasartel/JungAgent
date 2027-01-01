"""
Sistema de Ruminação Cognitiva - Jung Agent
Baseado em SISTEMA_RUMINACAO_v1.md

Implementa processamento profundo de tensões psíquicas através de 5 fases:
1. INGESTÃO: Extrai fragmentos significativos das conversas
2. DETECÇÃO: Identifica tensões entre fragmentos opostos
3. DIGESTÃO: Revisita tensões, atualiza maturidade
4. SÍNTESE: Gera símbolos quando tensão está madura
5. ENTREGA: Envia insights ao usuário via Telegram

Autor: Sistema Jung
Data: 2025-12-04
"""

import logging
import json
import re
import os
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple
import sqlite3
from contextlib import nullcontext

from core.db.db_lock import db_write
from engines.interiority_assimilation import AssimilationLinkError
from engines import rumination_epistemics as epistemics
from engines import rumination_novelty_inputs as novelty_inputs
from engines import rumination_tension_consolidation as consolidation
from rumination_config import *
from rumination_prompts import *
from engines.text_quality import has_overlaid_words
from instance_config import AGENT_INSTANCE

logger = logging.getLogger(__name__)

# ============================================================
# CLASSE PRINCIPAL: RUMINATION ENGINE
# ============================================================

def _call_rumination_llm(
    provider,
    prompt: str,
    *,
    temperature: float,
    max_tokens: int,
    reasoning_effort: Optional[str] = "low",
) -> str:
    """Chama LLM de ruminacao com reasoning baixo e 1 retry se vier payload vazio."""
    from llm_providers import callable_accepts_reasoning_effort, expanded_retry_max_tokens

    def _invoke(budget: int) -> str:
        kwargs = {"temperature": temperature, "max_tokens": budget}
        if reasoning_effort is not None and callable_accepts_reasoning_effort(provider.get_response):
            kwargs["reasoning_effort"] = reasoning_effort
        return provider.get_response(prompt, **kwargs)

    response = _invoke(max_tokens)
    if isinstance(response, str) and response.strip():
        return response
    retry_budget = expanded_retry_max_tokens(max_tokens, ceiling=6000)
    logger.warning(
        "Rumination recebeu resposta vazia (max_tokens=%s); tentando novamente com max_tokens=%s",
        max_tokens,
        retry_budget,
    )
    return _invoke(retry_budget)


class RuminationEngine:
    """
    Motor de ruminação cognitiva.
    Processa conversas do admin user em busca de tensões profundas.
    """

    def __init__(self, db_manager, agent_instance: Optional[str] = None):
        """
        Args:
            db_manager: Instância de HybridDatabaseManager
        """
        self.db = db_manager
        self.agent_instance = str((agent_instance or "").strip() or (getattr(db_manager, "agent_instance", None) or "").strip() or AGENT_INSTANCE).strip()
        self.admin_user_id = ADMIN_USER_ID

        # Criar tabelas se não existirem
        self._create_tables()
        self._last_detection_outcome = "unset"

        logger.info(f"🧠 RuminationEngine inicializado para admin: {self.admin_user_id}")

    def _create_tables(self):
        """Cria tabelas de ruminação no banco"""
        cursor = self.db.conn.cursor()

        # Tabela de fragmentos
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS rumination_fragments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                agent_instance TEXT,
                relation_id TEXT,
                fragment_type TEXT NOT NULL,
                content TEXT NOT NULL,
                context TEXT,
                source_conversation_id INTEGER,
                source_quote TEXT,
                source_kind TEXT DEFAULT 'conversation',
                source_table TEXT,
                source_id TEXT,
                source_metadata_json TEXT,
                emotional_weight REAL DEFAULT 0.5,
                tension_level REAL DEFAULT 0.0,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                processed BOOLEAN DEFAULT 0,
                FOREIGN KEY (user_id) REFERENCES users(user_id)
            )
        """)

        # Tabela de tensões
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS rumination_tensions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                agent_instance TEXT,
                relation_id TEXT,
                tension_type TEXT NOT NULL,
                pole_a_content TEXT NOT NULL,
                pole_a_type TEXT,
                pole_a_fragment_ids TEXT,
                pole_b_content TEXT NOT NULL,
                pole_b_type TEXT,
                pole_b_fragment_ids TEXT,
                tension_description TEXT,
                intensity REAL DEFAULT 0.5,
                maturity_score REAL DEFAULT 0.0,
                revisit_count INTEGER DEFAULT 0,
                evidence_count INTEGER DEFAULT 2,
                connection_count INTEGER DEFAULT 0,
                connected_tension_ids TEXT,
                first_detected_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                last_revisited_at DATETIME,
                last_evidence_at DATETIME,
                status TEXT DEFAULT 'open',
                synthesis_symbol TEXT,
                synthesis_question TEXT,
                synthesis_generated_at DATETIME,
                FOREIGN KEY (user_id) REFERENCES users(user_id)
            )
        """)

        # Tabela de insights
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS rumination_insights (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                agent_instance TEXT,
                relation_id TEXT,
                source_tension_id INTEGER,
                connected_tension_ids TEXT,
                insight_type TEXT DEFAULT 'símbolo',
                symbol_content TEXT,
                question_content TEXT,
                full_message TEXT NOT NULL,
                depth_score REAL DEFAULT 0.5,
                novelty_score REAL DEFAULT 0.5,
                maturation_days INTEGER DEFAULT 0,
                status TEXT DEFAULT 'ready',
                crystallized_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                delivered_at DATETIME,
                user_response_at DATETIME,
                user_engaged BOOLEAN DEFAULT 0,
                FOREIGN KEY (user_id) REFERENCES users(user_id),
                FOREIGN KEY (source_tension_id) REFERENCES rumination_tensions(id)
            )
        """)

        # Tabela de log
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS rumination_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                agent_instance TEXT,
                relation_id TEXT,
                phase TEXT NOT NULL,
                operation TEXT,
                input_summary TEXT,
                output_summary TEXT,
                affected_fragment_ids TEXT,
                affected_tension_ids TEXT,
                affected_insight_ids TEXT,
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users(user_id)
            )
        """)

        # Ownership scope is additive so singleton-era rows remain recoverable.
        tables = (
            "rumination_fragments",
            "rumination_tensions",
            "rumination_insights",
            "rumination_log",
        )
        for table in tables:
            for column in ("agent_instance", "relation_id"):
                try:
                    cursor.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT")
                except sqlite3.OperationalError as exc:
                    if "duplicate column name" not in str(exc).lower():
                        logger.warning(
                            "Could not add rumination ownership column %s.%s: %s",
                            table,
                            column,
                            exc,
                        )

        # Every input the synthesis read (A2 provenance); old insights stay NULL.
        try:
            cursor.execute("ALTER TABLE rumination_insights ADD COLUMN synthesis_refs_json TEXT")
        except sqlite3.OperationalError as exc:
            if "duplicate column name" not in str(exc).lower():
                logger.warning("Could not add rumination_insights.synthesis_refs_json: %s", exc)

        # Índices para performance and ownership isolation.
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_fragments_user ON rumination_fragments(user_id, processed)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_tensions_user_status ON rumination_tensions(user_id, status)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_insights_user_status ON rumination_insights(user_id, status)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_rumination_fragments_scope ON rumination_fragments(agent_instance, relation_id, user_id, processed)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_rumination_tensions_scope ON rumination_tensions(agent_instance, relation_id, user_id, status)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_rumination_insights_scope ON rumination_insights(agent_instance, relation_id, user_id, status)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_rumination_log_scope ON rumination_log(agent_instance, relation_id, user_id, timestamp)")

        try:
            cursor.execute("ALTER TABLE rumination_fragments ADD COLUMN detection_attempts INTEGER DEFAULT 0")
        except sqlite3.OperationalError:
            pass

        try:
            cursor.execute("ALTER TABLE rumination_fragments ADD COLUMN last_detection_attempt_at DATETIME")
        except sqlite3.OperationalError:
            pass

        # Estado proprio do registro de questoes candidatas (Complemento R1):
        # separado de ``processed``/``detection_attempts`` (deteccao de
        # tensoes). Registrar nunca marca o fragmento antes da deteccao e a
        # deteccao — inclusive a exaustao de tentativas — nunca torna a
        # pergunta inelegivel para registro.
        try:
            cursor.execute("ALTER TABLE rumination_fragments ADD COLUMN question_promotion_state TEXT")
        except sqlite3.OperationalError:
            pass

        try:
            cursor.execute("ALTER TABLE rumination_fragments ADD COLUMN question_promotion_at DATETIME")
        except sqlite3.OperationalError:
            pass

        # Depois das colunas proprias da promocao existirem.
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_rumination_question_promotion"
            " ON rumination_fragments(user_id, fragment_type, question_promotion_state)"
        )

        for column_def in [
            "source_kind TEXT DEFAULT 'conversation'",
            "source_table TEXT",
            "source_id TEXT",
            "source_metadata_json TEXT",
        ]:
            try:
                cursor.execute(f"ALTER TABLE rumination_fragments ADD COLUMN {column_def}")
            except sqlite3.OperationalError:
                pass

        try:
            cursor.execute("ALTER TABLE rumination_tensions ADD COLUMN connection_count INTEGER DEFAULT 0")
        except sqlite3.OperationalError:
            pass

        # A2.5 (additive, guarded): experience fragments a detection call received.
        tension_columns = {row[1] for row in cursor.execute("PRAGMA table_info(rumination_tensions)")}
        if "experience_input_fragment_ids" not in tension_columns:
            cursor.execute(
                "ALTER TABLE rumination_tensions ADD COLUMN experience_input_fragment_ids TEXT")

        # A3 (additive): reopening and objections of a matured tension.
        consolidation.ensure_columns(cursor)

        self.db.conn.commit()
        logger.info("✅ Tabelas de ruminação criadas/verificadas")

    def _agent_instance(self) -> Optional[str]:
        if getattr(self, "agent_instance", None):
            return self.agent_instance
        instance = getattr(self.db, "agent_instance", None)
        if instance:
            return str(instance)
        try:
            from instance_config import AGENT_INSTANCE
            return str(AGENT_INSTANCE)
        except ImportError:
            return None

    def _resolve_relation_id(self, user_id: str, relation_id: Optional[str] = None) -> Optional[str]:
        resolver = getattr(self.db, "resolve_relation_id", None)
        if callable(resolver):
            return resolver(
                agent_instance=self._agent_instance(),
                participant_user_id=str(user_id),
                relation_id=str(relation_id) if relation_id else None,
            )
        return str(relation_id) if relation_id else None

    def _is_default_instance(self) -> bool:
        import instance_config

        instance = self._agent_instance()
        default_instance = str(getattr(instance_config, "AGENT_INSTANCE", "") or "").strip()
        return bool(instance and default_instance and instance == default_instance)

    def _relation_scope(self, table: str, user_id: str, relation_id: Optional[str] = None):
        resolved = self._resolve_relation_id(user_id, relation_id)
        try:
            columns = {row[1] for row in self.db.conn.execute(f"PRAGMA table_info({table})")}
        except Exception as exc:
            logger.warning("Could not inspect rumination table %s: %s", table, exc)
            columns = set()

        resolver_available = callable(getattr(self.db, "resolve_relation_id", None))
        clauses, params = [], []
        if resolved and "relation_id" in columns:
            clauses.append("relation_id = ?")
            params.append(str(resolved))
        elif resolver_available and str(user_id) == str(self.admin_user_id) and "relation_id" in columns:
            clauses.append("relation_id IS NULL")
        elif resolver_available:
            clauses.append("1 = 0")

        instance = self._agent_instance()
        is_default = self._is_default_instance()
        if "agent_instance" not in columns:
            if instance and not is_default:
                clauses.append("1 = 0")
        elif instance:
            if resolver_available:
                if resolved:
                    clauses.append("agent_instance = ?")
                    params.append(instance)
                elif str(user_id) == str(self.admin_user_id):
                    if is_default:
                        clauses.append("(agent_instance = ? OR agent_instance IS NULL)")
                    else:
                        clauses.append("agent_instance = ?")
                    params.append(instance)
            elif not is_default:
                clauses.append("agent_instance = ?")
                params.append(instance)

        suffix = "".join(f" AND {clause}" for clause in clauses)
        return resolved, suffix, params

    def _relation_allowed(self, user_id: str, relation_id: Optional[str]) -> bool:
        # Legacy admin rows remain readable only through the null-relation quarantine.
        if not relation_id:
            # Fail-closed C12g: sem Relation e sem API de Relations nada garante
            # escopo — so o admin legado continua na quarentena relation IS NULL.
            return str(user_id) == str(self.admin_user_id)

        relation_reader = getattr(self.db, "get_agent_relation", None)
        if not callable(relation_reader):
            # Fail-closed: sem leitor de Relations a elegibilidade nao pode ser
            # verificada — a ruminação nao lê nem produz nada.
            return False
        try:
            relation = relation_reader(str(relation_id))
        except Exception as exc:
            logger.warning("Could not validate rumination Relation %s: %s", relation_id, exc)
            return False
        if not relation:
            return False
        # Revogacao C12g: sem Relation ativa e consentimento concedido,
        # a ruminação nao lê nem produz nada da Relation.
        from core.db.relations import is_relation_eligible

        if not is_relation_eligible(relation):
            return False
        if str(relation.get("participant_user_id")) != str(user_id):
            return False
        instance = self._agent_instance()
        return not instance or str(relation.get("agent_instance")) == instance

    # ========================================
    # FASE 1: INGESTÃO
    # ========================================

    def ingest(self, conversation_data: Dict, assimilation=None) -> List[int]:
        """
        Extrai fragmentos significativos de uma conversa.

        ``assimilation`` (A2.5, opcional): ``AssimilationTracker`` do consumidor
        ``rumination_extro``. Registra a inclusao no prompt, o processamento e
        liga o derivado na MESMA transacao que grava os fragmentos. Sem ele o
        comportamento e o de sempre.

        Args:
            conversation_data: {
                'user_id': str,
                'user_input': str,
                'ai_response': str,
                'conversation_id': int,
                'tension_level': float,
                'affective_charge': float,
                'existential_depth': float
            }

        Returns:
            Lista de IDs de fragmentos criados
        """
        user_id = conversation_data['user_id']
        # A2.5 provenance: did this material reach a model prompt (even if it
        # kept no fragment)? Read by the loop to declare untracked inputs.
        self._last_ingest_reached_model = False
        # R1a-1: origem e taxonomia fechada, validada ANTES de qualquer
        # curto-circuito. O fallback para 'conversation' vale APENAS quando a
        # chave esta AUSENTE (dado conversacional sem origem declarada).
        # Um valor EXPLICITO — inclusive None, '', False ou 0 — e validado e
        # recusado se invalido: origem desconhecida nao vira origem de
        # conversa por operador `or`.
        from core.db.source_kinds import CONVERSATION, validate_source_kind

        source_kind = validate_source_kind(
            conversation_data.get("source_kind", CONVERSATION)
        )
        source_table = conversation_data.get("source_table")
        source_id = conversation_data.get("source_id")
        source_metadata = conversation_data.get("source_metadata") or {}
        source_metadata_json = json.dumps(source_metadata, ensure_ascii=False) if source_metadata else None

        relation_id = self._resolve_relation_id(user_id, conversation_data.get("relation_id"))

        if not self._relation_allowed(user_id, relation_id):
            return []

        # Verificar se conversa tem tensão mínima
        tension = float(conversation_data.get('tension_level', 0) or 0)
        activation_score = self._calculate_activation_score(conversation_data)

        if activation_score < MIN_RUMINATION_ACTIVATION_SCORE:
            return []

        user_input = conversation_data['user_input']

        # Montar prompt de extração
        prompt = EXTRACTION_PROMPT.format(
            source_frame=epistemics.source_frame(source_kind),
            user_input=user_input,
            tension_level=round(max(tension, activation_score) * 10, 1),
            affective_charge=self._format_affective_charge(conversation_data.get('affective_charge', 0)),
            response_length=len(conversation_data.get('ai_response', ''))
        )

        try:
            # Chamar LLM para extrair fragmentos
            from llm_providers import create_llm_provider

            claude = create_llm_provider("claude")
            self._last_ingest_reached_model = True
            if assimilation is None:
                response = _call_rumination_llm(claude, prompt, temperature=0.3, max_tokens=3000)
            else:
                # The tracker watches the prompt that really reaches the model.
                response = assimilation.wrap(
                    lambda text, **kw: _call_rumination_llm(claude, text, **kw), raw_text=True,
                )(prompt, temperature=0.3, max_tokens=3000)

            # Parse JSON
            result = self._parse_json_response(response)

            fragments = result.get('fragments', [])

            if not fragments:
                logger.info("   ℹ️  Nenhum fragmento significativo encontrado")
                if assimilation is not None and isinstance(result.get('fragments'), list):
                    # Validated answer with nothing to keep: processed, nothing derived.
                    assimilation.mark_processed()
                return []

            # Salvar fragmentos no banco (com ``assimilation``: gravacao e ligacao
            # do derivado numa transacao so; falha desfaz tudo, nada fica sem elo).
            fragment_ids = []
            cursor = self.db.conn.cursor()
            write_scope = db_write(self.db) if assimilation is not None else nullcontext()

            with write_scope:
                if assimilation is not None and not assimilation.revalidate():
                    # The source was erased, corrected or retracted while the model
                    # worked: nothing derived from it may be written back.
                    logger.warning("   Fonte de experiencia revogada durante a ingestao; "
                                   "nada gravado")
                    return []
                for frag in fragments[:MAX_FRAGMENTS_PER_CONVERSATION]:
                    # Verificar peso emocional mínimo
                    if frag.get('emotional_weight', 0) < MIN_EMOTIONAL_WEIGHT:
                        continue

                    cursor.execute("""
                        INSERT INTO rumination_fragments (
                            user_id, agent_instance, relation_id, fragment_type, content, context,
                            source_conversation_id, source_quote,
                            source_kind, source_table, source_id, source_metadata_json,
                            emotional_weight, tension_level
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
                        user_id,
                        self._agent_instance(),
                        relation_id,
                        frag['type'],
                        frag['content'],
                        frag.get('context', ''),
                        conversation_data['conversation_id'],
                        frag['quote'],
                        source_kind,
                        source_table,
                        str(source_id) if source_id is not None else None,
                        source_metadata_json,
                        frag['emotional_weight'],
                        max(tension, activation_score)
                    ))

                    fragment_ids.append(cursor.lastrowid)

                if assimilation is not None:
                    if fragment_ids and not assimilation.included:
                        # Derived text without a proven inclusion could never be
                        # withheld on a retraction: refuse it (rolls back).
                        raise AssimilationLinkError("fragments without a recorded inclusion")
                    assimilation.mark_processed()
                    if fragment_ids:
                        assimilation.link_derived(f"rumination_fragment#{fragment_ids[0]}")

            self.db.conn.commit()
            logger.info(f"   Activation score da ruminacao: {activation_score:.2f}")

            logger.info(f"   🧩 {len(fragment_ids)} fragmentos extraídos")

            # Log da operação
            self._log_operation(
                "ingestão",
                user_id,
                relation_id=relation_id,
                input_summary=f"{len(user_input)} chars",
                output_summary=f"{len(fragment_ids)} fragmentos",
                affected_fragment_ids=fragment_ids
            )

            # Disparar detecção de tensões se houver fragmentos novos
            if fragment_ids:
                self.detect_tensions(user_id, relation_id=relation_id)

            return fragment_ids

        except Exception as e:
            logger.error(f"❌ Erro na ingestão: {e}")
            return []

    # ========================================
    # FASE 2: DETECÇÃO DE TENSÕES
    # ========================================

    def detect_tensions(self, user_id: str, relation_id: Optional[str] = None) -> List[int]:
        """
        Analisa fragmentos buscando tensões entre eles.

        Args:
            user_id: ID do usuário

        Returns:
            Lista de IDs de tensões criadas
        """
        relation_id = self._resolve_relation_id(user_id, relation_id)
        if not self._relation_allowed(user_id, relation_id):
            return []

        logger.info(f"⚡ Detectando tensões para {user_id}")

        cursor = self.db.conn.cursor()
        _resolved_relation, relation_clause, relation_params = self._relation_scope(
            "rumination_fragments", user_id, relation_id
        )

        # A2.5: fragmento derivado de experiencia bloqueada nao entra em prompt.
        held_sql, held_params = self._withheld_exclusion("fragments")

        # Buscar fragmentos não processados
        cursor.execute(f"""
            SELECT id, fragment_type, content, source_quote, emotional_weight,
                   COALESCE(detection_attempts, 0) AS detection_attempts
            FROM rumination_fragments
            WHERE user_id = ?{relation_clause}{held_sql}
              AND processed = 0
              AND COALESCE(detection_attempts, 0) < ?
            ORDER BY
                CASE
                    WHEN fragment_type IN (
                        'knowledge_tension', 'knowledge_question',
                        'knowledge_assimilation', 'knowledge_fragment'
                    ) THEN 0
                    ELSE 1
                END,
                created_at DESC,
                id DESC,
                COALESCE(detection_attempts, 0) ASC
        """, (user_id, *relation_params, *held_params, MAX_DETECTION_ATTEMPTS_WITHOUT_TENSION))

        raw_seen = 0
        recent_fragments = []
        while len(recent_fragments) < 12:
            batch = cursor.fetchmany(64)
            if not batch:
                break
            for fragment in batch:
                raw_seen += 1
                if (
                    fragment[1] in {"knowledge_assimilation", "knowledge_fragment", "knowledge_question"}
                    and has_overlaid_words(fragment[2])
                ):
                    continue
                recent_fragments.append(fragment)
                if len(recent_fragments) >= 12:
                    break

        if len(recent_fragments) < 2:
            self._last_detection_outcome = (
                "overlaid_filtered"
                if raw_seen >= 2 and len(recent_fragments) < raw_seen
                else "insufficient_eligible"
            )
            logger.info("   ℹ️  Poucos fragmentos para detectar tensões")
            return []

        # Buscar fragmentos históricos relevantes
        cursor.execute(f"""
            SELECT id, fragment_type, content, source_quote, emotional_weight
            FROM rumination_fragments
            WHERE user_id = ?{relation_clause}{held_sql} AND processed = 1
            ORDER BY created_at DESC
            LIMIT 20
        """, (user_id, *relation_params, *held_params))

        historical_fragments = [
            fragment for fragment in cursor.fetchall()
            if fragment[1] not in {"knowledge_assimilation", "knowledge_fragment", "knowledge_question"}
            or not has_overlaid_words(fragment[2])
        ]

        # A2.5: inputs of this call, revalidated before anything is written.
        from engines.rumination_write_guard import RuminationWriteGuard

        provided_ids = [row[0] for row in (*recent_fragments, *historical_fragments)]
        guard = RuminationWriteGuard(self, user_id, relation_id, fragment_ids=provided_ids)
        experience_inputs = self._experience_fragment_ids(provided_ids)

        # Formatar para o prompt
        recent_text = self._format_fragments_for_prompt(recent_fragments)
        historical_text = self._format_fragments_for_prompt(historical_fragments)

        # Montar prompt
        prompt = DETECTION_PROMPT.format(
            recent_fragments=recent_text,
            historical_fragments=historical_text
        )

        try:
            # Chamar LLM
            from llm_providers import create_llm_provider

            claude = create_llm_provider("claude")
            response = _call_rumination_llm(claude, prompt, temperature=0.4, max_tokens=4500)
            phase_refs = getattr(self, "_phase_source_refs", None)
            if phase_refs is not None:
                phase_refs.extend(f"rumination_fragment#{row[0]}"
                                  for row in (*recent_fragments, *historical_fragments))

            # Parse JSON
            result = self._parse_json_response(response)

            tensions = result.get('tensions', [])

            # A2.5: revalidated in the write transaction itself; an erase, a
            # correction or a consent revocation that landed while the model
            # worked drops the answer before anything is written.
            with db_write(self.db):
                if not guard.still_valid():
                    self._last_detection_outcome = "inputs_revoked"
                    return []
                tension_ids, outcome = self._store_detections(
                    cursor, user_id, relation_id, tensions, recent_fragments,
                    experience_inputs)
            self.db.conn.commit()
            if outcome != "ok":
                self._last_detection_outcome = outcome
                return []

            logger.info(f"   ⚡ {len(tension_ids)} tensões detectadas")

            # Log
            self._log_operation(
                "detecção",
                user_id,
                relation_id=relation_id,
                input_summary=f"{len(recent_fragments)} fragmentos",
                output_summary=f"{len(tension_ids)} tensões",
                affected_tension_ids=tension_ids
            )

            self._last_detection_outcome = "ok"
            return tension_ids

        except Exception as e:
            self._last_detection_outcome = f"error:{type(e).__name__}"
            logger.error(f"❌ Erro na detecção: {e}")
            return []

    def _experience_fragment_ids(self, fragment_ids: List[int]) -> List[int]:
        """Ids among ``fragment_ids`` born from an MCP experience (A2.5)."""
        ids = sorted({int(i) for i in fragment_ids})
        if not ids:
            return []
        marks = ",".join("?" for _ in ids)
        rows = self.db.conn.execute(
            f"SELECT id FROM rumination_fragments WHERE source_kind = 'experience' "
            f"AND id IN ({marks})", ids).fetchall()
        return sorted(int(row[0]) for row in rows)

    def _store_detections(self, cursor, user_id, relation_id, tensions,
                          recent_fragments, experience_inputs):
        """Persist detected tensions and detection attempts; returns (ids, outcome).

        A3: a detection that repeats a tension of this scope is consolidated
        into it (or adds nothing); ids name the rows created or matured.

        A2.5: ``experience_inputs`` (every experience fragment the call received)
        is recorded in the tension's ancestry even when the model cited only
        ordinary fragment ids, so a retraction or erasure always reaches it.
        """
        if not tensions:
            logger.info("   ℹ️  Nenhuma tensão detectada")
            # Marcar fragmentos como processados mesmo assim
            self._register_detection_attempts(cursor, [f[0] for f in recent_fragments])
            return [], "no_tensions"

        from engines.rumination_experience_retention import INPUT_FRAGMENTS_COLUMN

        has_inputs = INPUT_FRAGMENTS_COLUMN in {
            row[1] for row in self.db.conn.execute("PRAGMA table_info(rumination_tensions)")}
        batch_ids = [f[0] for f in recent_fragments]
        tension_ids = []
        saved_tensions = []

        for tens in tensions:
            # Verificar intensidade mínima
            if tens.get('intensity', 0) < MIN_INTENSITY_FOR_TENSION:
                continue

            candidate = consolidation.Candidate(
                tens['type'], tens['pole_a']['content'], tens['pole_b']['content'],
                tens['pole_a']['fragment_ids'], tens['pole_b']['fragment_ids'],
                tens['intensity'], list(experience_inputs or ()))
            decision = consolidation.plan(self, user_id, relation_id, candidate, batch_ids)
            saved_tensions.append(tens)
            if decision.action == "merge":
                consolidation.merge(cursor, decision, candidate)
                tension_ids.append(decision.target_id)
            if decision.action != "insert":
                continue

            columns = ("user_id, agent_instance, relation_id, tension_type, "
                       "pole_a_content, pole_a_fragment_ids, pole_b_content, "
                       "pole_b_fragment_ids, tension_description, intensity, "
                       "evidence_count, last_evidence_at")
            values = [
                user_id,
                self._agent_instance(),
                relation_id,
                tens['type'],
                tens['pole_a']['content'],
                json.dumps(tens['pole_a']['fragment_ids']),
                tens['pole_b']['content'],
                json.dumps(tens['pole_b']['fragment_ids']),
                tens['description'],
                tens['intensity'],
                len(tens['pole_a']['fragment_ids']) + len(tens['pole_b']['fragment_ids']),
                datetime.now().isoformat(),
            ]
            if has_inputs and experience_inputs:
                columns += f", {INPUT_FRAGMENTS_COLUMN}"
                values.append(json.dumps(experience_inputs))
            cursor.execute(
                f"INSERT INTO rumination_tensions ({columns}) "
                f"VALUES ({', '.join('?' for _ in values)})", values)

            created_id = cursor.lastrowid
            consolidation.link(cursor, created_id, decision)
            tension_ids.append(created_id)

        if not saved_tensions:
            self._register_detection_attempts(cursor, [f[0] for f in recent_fragments])
            return [], "no_valid_tensions"

        used_fragment_ids = self._extract_used_fragment_ids(saved_tensions)
        recent_fragment_ids = {f[0] for f in recent_fragments}
        leftover_fragment_ids = sorted(recent_fragment_ids - used_fragment_ids)

        if used_fragment_ids:
            self._register_detection_attempts(
                cursor, sorted(used_fragment_ids), mark_processed=True)

        if leftover_fragment_ids:
            self._register_detection_attempts(cursor, leftover_fragment_ids)
        return list(dict.fromkeys(tension_ids)), "ok"

    def promote_pending_knowledge_tensions(
        self,
        user_id: str = None,
        relation_id: Optional[str] = None,
        limit: int = 4,
    ) -> int:
        """Promote explicit reading tensions without asking an LLM to rediscover them."""
        user_id = user_id or self.admin_user_id
        relation_id = self._resolve_relation_id(user_id, relation_id)
        if not self._relation_allowed(user_id, relation_id):
            return 0

        cursor = self.db.conn.cursor()
        resolved_relation, relation_clause, relation_params = self._relation_scope(
            "rumination_fragments", user_id, relation_id
        )
        held_sql, held_params = self._withheld_exclusion("fragments")
        cursor.execute(
            f"""
            SELECT id, content, tension_level, source_metadata_json
            FROM rumination_fragments
            WHERE user_id = ?{relation_clause}{held_sql}
              AND fragment_type = 'knowledge_tension'
              AND processed = 0
            ORDER BY created_at DESC, id DESC
            LIMIT ?
            """,
            (user_id, *relation_params, *held_params, max(0, int(limit))),
        )
        fragments = cursor.fetchall()
        promoted = 0
        now = datetime.now().isoformat()

        for fragment in fragments:
            content = str(fragment[1] or "").strip()
            if " / " not in content:
                continue
            pole_a, pole_b = (part.strip() for part in content.split(" / ", 1))
            if not pole_a or not pole_b:
                continue

            fragment_id = int(fragment[0])
            candidate = consolidation.Candidate(
                "epistemic_reading", pole_a, pole_b, [fragment_id], [fragment_id],
                max(0.55, float(fragment[2] or 0.0)))
            decision = consolidation.plan(
                self, user_id, relation_id, candidate, [fragment_id])
            if decision.action == "merge":
                consolidation.merge(cursor, decision, candidate)
            elif decision.action == "insert":
                metadata = {}
                try:
                    metadata = json.loads(fragment[3] or "{}")
                except Exception:
                    metadata = {}
                pages = metadata.get("pages") or []
                source_label = metadata.get("filename") or "fonte de leitura"
                description = f"Tensao extraida de {source_label}"
                if pages:
                    description += f" nas paginas {', '.join(str(page) for page in pages)}"
                cursor.execute(
                    """
                    INSERT INTO rumination_tensions (
                        user_id, agent_instance, relation_id, tension_type,
                        pole_a_content, pole_a_type, pole_a_fragment_ids,
                        pole_b_content, pole_b_type, pole_b_fragment_ids,
                        tension_description, intensity, maturity_score,
                        evidence_count, last_evidence_at
                    ) VALUES (?, ?, ?, 'epistemic_reading', ?, 'knowledge', ?,
                              ?, 'knowledge', ?, ?, ?, 0.0, 1, ?)
                    """,
                    (
                        user_id,
                        self._agent_instance(),
                        resolved_relation,
                        pole_a,
                        json.dumps([int(fragment[0])]),
                        pole_b,
                        json.dumps([int(fragment[0])]),
                        description,
                        max(0.55, float(fragment[2] or 0.0)),
                        now,
                    ),
                )
                consolidation.link(cursor, cursor.lastrowid, decision)
                promoted += 1

            self._register_detection_attempts(
                cursor,
                [int(fragment[0])],
                mark_processed=True,
            )

        self.db.conn.commit()
        if promoted:
            self._log_operation(
                "detecção",
                user_id,
                relation_id=resolved_relation,
                input_summary=f"{len(fragments)} tensoes estruturadas de leitura",
                output_summary=f"{promoted} tensoes epistemicas promovidas",
            )
        return promoted

    def promote_pending_knowledge_questions(
        self,
        user_id: str = None,
        relation_id: Optional[str] = None,
        limit: int = 4,
    ) -> int:
        """Registra questoes candidatas vindas dos produtores (Complemento R1).

        Ponto de contato entre os produtores de fragmentos
        ``knowledge_question`` (a leitura do Work hoje) e o registro canonico
        de questoes candidatas (``core/db/knowledge_questions``), preservando
        origem e escopo do proprio fragmento — mestre, distribuicao R1a do
        Complemento R1: "preservar origem e escopo de questoes candidatas nos
        produtores e filas; distinguir incompreensao de falha operacional".

        Regras:

        * So a pergunta CLASSIFICADA pelo produtor (``question_kind`` na
          metadado, conjunto fechado) vira registro. Ausente ou desconhecido
          nao e registrado e o fragmento segue sua vida ruminal normal —
          classificacao nunca e inventada em silencio. Falha operacional
          (leitura bloqueada) nunca emite ``knowledge_question``: bloqueio
          tecnico nao e incompreensao nem progresso de aprendizagem.
        * Sem janela de recencia: a selecao varre todos os fragmentos
          pendentes (os mais recentes primeiro) enquanto houver orcamento de
          registro — perguntas sem classificacao registravel ou recusadas
          nunca empurram perguntas validas mais antigas para fora do
          horizonte. O orcamento ``limit`` so e consumido por registros.
        * Estado proprio (``question_promotion_state``), separado do estado
          da deteccao de tensoes: registrar nunca marca ``processed`` nem
          consome ``detection_attempts`` (o fragmento continua elegivel para
          a deteccao), e a deteccao — inclusive a exaustao de tentativas —
          nunca torna a pergunta inelegivel para registro. Cada exame deixa
          um estado terminal explicito e auditavel (``registered``,
          ``unclassified``, ``refused``); falha operacional no registro
          permanece pendente (retry) e nunca vira incompreensao nem recusa.
        * Retry/reinicio nunca duplicam: o dedup R1a-4 reutiliza a linha e o
          fragmento tratado e marcado uma unica vez.
        * Origem/escopo vem do fragmento: com Relation, material
          ``relation_private`` sob a Relation do fragmento (gate C12g dentro
          do registro); sem Relation, so nasce global pela rota publica F-5
          (``source_kind`` publico + ancora), decidida pelo contrato de
          admissao — recusa vira quarentena explicita, nunca
          ``legacy_unscoped``.

        Fora do escopo: efeito volitivo, prompt, envio, custo e qualquer
        chamada de LLM/provedor.
        """
        user_id = user_id or self.admin_user_id
        relation_id = self._resolve_relation_id(user_id, relation_id)
        if not self._relation_allowed(user_id, relation_id):
            return 0

        from core.db.cognitive_ownership import PUBLIC_SOURCE_KINDS
        from core.db.knowledge_questions import QUESTION_KINDS, register_candidate_question

        cursor = self.db.conn.cursor()
        resolved_relation, relation_clause, relation_params = self._relation_scope(
            "rumination_fragments", user_id, relation_id
        )
        held_sql, held_params = self._withheld_exclusion("fragments")
        # Selecao sem janela de recencia e sem filtro do estado da deteccao:
        # o registro de questoes e uma dimensao propria
        # (``question_promotion_state``). Fragmentos sem classificacao
        # registravel ou recusados nao consomem orcamento e nunca empurram
        # perguntas validas mais antigas para fora do horizonte;
        # ``processed``/``detection_attempts`` (deteccao de tensoes) nunca
        # tornam a pergunta inelegivel para registro.
        cursor.execute(
            f"""
            SELECT id, user_id, agent_instance, relation_id, content,
                   source_kind, source_table, source_id, source_metadata_json
            FROM rumination_fragments
            WHERE user_id = ?{relation_clause}{held_sql}
              AND fragment_type = 'knowledge_question'
              AND question_promotion_state IS NULL
            ORDER BY created_at DESC, id DESC
            """,
            (user_id, *relation_params, *held_params),
        )
        rows = cursor.fetchall()

        registered = 0
        examined = 0
        for row in rows:
            if registered >= max(0, int(limit)):
                break
            examined += 1
            fragment_id = int(row["id"])
            metadata: Dict = {}
            try:
                metadata = json.loads(row["source_metadata_json"] or "{}") or {}
            except (TypeError, ValueError):
                metadata = {}
            kind = str(metadata.get("question_kind") or "").strip().lower()
            content = str(row["content"] or "").strip()
            if kind not in QUESTION_KINDS or not content:
                # Incompreensao (classificacao ausente/desconhecida ou sem
                # texto): sem registro e sem progresso ficticio. Estado
                # terminal explicito — nunca recusa e nunca descarte do
                # fragmento, que segue sua vida ruminal normal.
                logger.warning(
                    "questao candidata nao registrada: classificacao ausente "
                    "ou texto vazio fragment_id=%s — o fragmento segue na ruminação",
                    fragment_id,
                )
                self._mark_question_promotion(cursor, [fragment_id], "unclassified")
                continue

            fragment_relation = str(row["relation_id"]).strip() if row["relation_id"] else None
            fragment_instance = str(row["agent_instance"]).strip() if row["agent_instance"] else None
            source_kind = row["source_kind"]
            origin_class = None
            provenance: Dict[str, Any] = {
                "producer": "work_reading_question_promotion",
                "fragment_id": fragment_id,
                "source_table": row["source_table"],
                "source_id": row["source_id"],
            }
            if not fragment_relation:
                # Sem Relation a rota publica e a unica possivel (condicao 2
                # do F-5): ``source_kind`` publico comprovado + ancora. A
                # declaracao pede; o contrato de admissao decide. Nova
                # material nunca nasce ``legacy_unscoped`` (condicao 1).
                if str(source_kind or "") not in PUBLIC_SOURCE_KINDS:
                    logger.warning(
                        "questao candidata nao registrada: origem nao publica "
                        "sem Relation fragment_id=%s source_kind=%s",
                        fragment_id, source_kind,
                    )
                    self._mark_question_promotion(cursor, [fragment_id], "refused")
                    continue
                origin_class = "authorized_aggregate"
                provenance["private_derived"] = False
                provenance["extraction"] = "source_only_reading"

            filename = str(metadata.get("filename") or "").strip()
            topic = filename or "leitura"
            pages = metadata.get("pages") or []
            page_marks = ", ".join(str(page) for page in pages if str(page).strip())
            relevance = f"Permanece aberta apos a leitura '{topic}'"
            if page_marks:
                relevance += f" (paginas {page_marks})"
            relevance += "; nenhuma resposta no material lido."

            try:
                result = register_candidate_question(
                    self.db,
                    user_id=str(row["user_id"] or user_id),
                    topic=topic,
                    the_gap=content,
                    question_kind=kind,
                    source_kind=str(source_kind or ""),
                    relevance_justification=relevance,
                    source_refs=[f"rumination_fragment#{fragment_id}"],
                    relation_id=fragment_relation,
                    origin_class=origin_class,
                    agent_instance=fragment_instance,
                    provenance=provenance,
                )
            except Exception:
                # Falha operacional nunca vira incompreensao nem recusa: o
                # fragmento permanece pendente e e reexaminado no proximo
                # dreno (retry), sem falso sucesso e sem bloquear os demais.
                logger.warning(
                    "falha operacional ao registrar questao candidata "
                    "fragment_id=%s — fragmento permanece pendente",
                    fragment_id,
                    exc_info=True,
                )
                continue
            if result is None:
                logger.warning(
                    "questao candidata recusada pela politica fragment_id=%s "
                    "— sem falso sucesso e sem descarte do fragmento",
                    fragment_id,
                )
                self._mark_question_promotion(cursor, [fragment_id], "refused")
                continue
            # Registrada (nova ou reaproveitada): a pergunta vive no registro
            # canonico com a ancora no fragmento; o fragmento nao precisa mais
            # ser revisitado por este caminho. So o estado proprio da promocao
            # e marcado — ``processed``/``detection_attempts`` ficam intocados
            # e o fragmento continua elegivel para a deteccao de tensoes.
            self._mark_question_promotion(cursor, [fragment_id], "registered")
            if not result.get("reused"):
                registered += 1

        self.db.conn.commit()
        if registered:
            self._log_operation(
                "detecção",
                user_id,
                relation_id=resolved_relation,
                input_summary=f"{examined} fragmentos de pergunta examinados",
                output_summary=f"{registered} questoes candidatas registradas",
            )
        return registered

    def drain_detection_backlog(
        self,
        user_id: str = None,
        relation_id: Optional[str] = None,
        max_batches: int = MAX_TENSION_DETECTION_BATCHES_PER_PHASE,
    ) -> Dict[str, int]:
        """Revisita fragmentos pendentes em lotes limitados antes da digestao.

        A ingestao tenta detectar tensoes imediatamente, mas materiais inseridos por
        outros subsistemas ou deixados por uma tentativa anterior precisam de um
        caminho periodico de retomada. O limite preserva o tempo do loop.
        """
        user_id = user_id or self.admin_user_id
        relation_id = self._resolve_relation_id(user_id, relation_id)
        if not self._relation_allowed(user_id, relation_id):
            return {"batches_processed": 0, "tensions_created": 0, "pending_fragments": 0}

        cursor = self.db.conn.cursor()
        _resolved, relation_clause, relation_params = self._relation_scope(
            "rumination_fragments", user_id, relation_id
        )

        def pending_state() -> Tuple[int, int, int, int]:
            held_sql, held_params = self._withheld_exclusion("fragments")
            cursor.execute(
                f"""
                SELECT fragment_type, content, COALESCE(detection_attempts, 0)
                FROM rumination_fragments
                WHERE user_id = ?{relation_clause}{held_sql}
                  AND processed = 0
                  AND COALESCE(detection_attempts, 0) < ?
                """,
                (user_id, *relation_params, *held_params,
                 MAX_DETECTION_ATTEMPTS_WITHOUT_TENSION),
            )
            rows = cursor.fetchall()
            total_pending = len(rows)
            total_attempts = sum(int(row[2] or 0) for row in rows)
            skipped_overlaid = sum(
                1
                for row in rows
                if row[0] in {"knowledge_assimilation", "knowledge_fragment", "knowledge_question"}
                and has_overlaid_words(row[1])
            )
            eligible_pending = total_pending - skipped_overlaid
            return total_pending, total_attempts, eligible_pending, skipped_overlaid

        promoted_knowledge_tensions = self.promote_pending_knowledge_tensions(
            user_id,
            relation_id=relation_id,
        )
        # R1a/Complemento R1: retomada periodica do registro de questoes
        # candidatas — idempotente (dedup R1a-4), sem repetir cognicao.
        registered_questions = self.promote_pending_knowledge_questions(
            user_id,
            relation_id=relation_id,
        )
        batches_processed = 0
        tensions_created = promoted_knowledge_tensions
        previous_pending, previous_attempts, eligible_pending, skipped_overlaid = pending_state()
        if skipped_overlaid and eligible_pending < 2:
            logger.info(
                "Rumination backlog skipped %s overlaid knowledge fragment(s) for %s "
                "(pending=%s eligible=%s)",
                skipped_overlaid,
                user_id,
                previous_pending,
                eligible_pending,
            )
        while eligible_pending >= 2 and batches_processed < max(0, int(max_batches)):
            self._last_detection_outcome = "unset"
            created = self.detect_tensions(user_id, relation_id=relation_id)
            batches_processed += 1
            tensions_created += len(created)
            current_pending, current_attempts, eligible_pending, skipped_overlaid = pending_state()
            if (
                current_pending >= previous_pending
                and current_attempts <= previous_attempts
            ):
                logger.warning(
                    "Rumination backlog made no progress for %s after batch %s "
                    "(pending=%s eligible=%s overlaid_skipped=%s attempts=%s->%s last_outcome=%s)",
                    user_id,
                    batches_processed,
                    current_pending,
                    eligible_pending,
                    skipped_overlaid,
                    previous_attempts,
                    current_attempts,
                    self._last_detection_outcome,
                )
                previous_pending = current_pending
                break
            previous_pending = current_pending
            previous_attempts = current_attempts

        return {
            "batches_processed": batches_processed,
            "tensions_created": tensions_created,
            "knowledge_tensions_promoted": promoted_knowledge_tensions,
            "candidate_questions_registered": registered_questions,
            "pending_fragments": previous_pending,
        }

    # ========================================
    # HELPERS INTERNOS
    # ========================================

    def _format_affective_charge(self, affective_charge: float) -> float:
        """Normaliza carga afetiva para o formato esperado pelo prompt (0-100)."""
        if affective_charge is None:
            return 0.0
        if affective_charge <= 1.0:
            return round(affective_charge * 100, 1)
        return round(min(float(affective_charge), 100.0), 1)

    def _calculate_activation_score(self, conversation_data: Dict) -> float:
        """Combina sinais existenciais e afetivos para decidir se vale ruminar."""
        tension = float(conversation_data.get('tension_level', 0) or 0)
        existential_depth = float(conversation_data.get('existential_depth', 0) or 0)
        affective_charge = float(conversation_data.get('affective_charge', 0) or 0)
        affective_score = affective_charge if affective_charge <= 1.0 else affective_charge / 100.0

        return min(1.0, max(tension, existential_depth, affective_score))

    def _mark_question_promotion(
        self,
        cursor,
        fragment_ids: List[int],
        state: str,
    ) -> None:
        """Marca o estado proprio do registro de questoes candidatas.

        Nunca toca o estado da deteccao de tensoes
        (``processed``/``detection_attempts``): dimensoes separadas —
        registrar nao antecipa a deteccao e a deteccao (inclusive a exaustao
        de tentativas) nao torna a pergunta inelegivel para registro.
        """
        if not fragment_ids:
            return

        placeholders = ",".join(["?"] * len(fragment_ids))
        cursor.execute(
            f"""
            UPDATE rumination_fragments
            SET question_promotion_state = ?,
                question_promotion_at = ?
            WHERE id IN ({placeholders})
            """,
            (state, datetime.now().isoformat(), *fragment_ids),
        )

    def _register_detection_attempts(
        self,
        cursor,
        fragment_ids: List[int],
        mark_processed: bool = False,
    ) -> None:
        """Incrementa tentativas sem descartar cedo demais o material ainda fermentando."""
        if not fragment_ids:
            return

        placeholders = ",".join(["?"] * len(fragment_ids))
        cursor.execute(
            f"""
            UPDATE rumination_fragments
            SET detection_attempts = COALESCE(detection_attempts, 0) + 1,
                last_detection_attempt_at = ?,
                processed = CASE
                    WHEN ? = 1 THEN 1
                    WHEN COALESCE(detection_attempts, 0) + 1 >= ? THEN 1
                    ELSE processed
                END
            WHERE id IN ({placeholders})
            """,
            (
                datetime.now().isoformat(),
                1 if mark_processed else 0,
                MAX_DETECTION_ATTEMPTS_WITHOUT_TENSION,
                *fragment_ids,
            ),
        )

    def _extract_used_fragment_ids(self, tensions: List[Dict]) -> set:
        """Extrai IDs de fragmentos efetivamente usados na criacao das tensoes."""
        used_ids = set()

        for tension in tensions:
            for pole_key in ("pole_a", "pole_b"):
                pole = tension.get(pole_key, {}) or {}
                for fragment_id in pole.get("fragment_ids", []):
                    try:
                        used_ids.add(int(fragment_id))
                    except (TypeError, ValueError):
                        continue

        return used_ids

    def _recover_string_field(self, raw_text: str, field_name: str, next_fields: List[str]) -> str:
        field_pattern = rf'"{re.escape(field_name)}"\s*:\s*"'
        start_match = re.search(field_pattern, raw_text, re.DOTALL)
        if not start_match:
            return ""

        start = start_match.end()
        next_markers = [
            rf'"\s*,\s*"{re.escape(next_field)}"\s*:'
            for next_field in next_fields
        ] + [r'"\s*\}']
        next_pattern = "|".join(next_markers)

        end_match = re.search(next_pattern, raw_text[start:], re.DOTALL)
        if end_match:
            value = raw_text[start:start + end_match.start()]
        else:
            value = raw_text[start:]

        return value.replace('\\"', '"').replace("\\n", "\n").replace("\\t", "\t").strip(" \n\r\t,")

    def _recover_float_field(self, raw_text: str, field_name: str) -> Optional[float]:
        match = re.search(
            rf'"{re.escape(field_name)}"\s*:\s*([0-9]+(?:\.[0-9]+)?)',
            raw_text,
            re.DOTALL,
        )
        if not match:
            return None

        try:
            return float(match.group(1))
        except ValueError:
            return None

    def _recover_synthesis_payload(self, raw_text: str) -> Dict:
        if not raw_text:
            return {}

        cleaned = str(raw_text).strip()
        recovered = {
            "internal_thought": self._recover_string_field(
                cleaned,
                "internal_thought",
                ["core_image", "internal_question", "depth_score", "novelty_score"],
            ),
            "core_image": self._recover_string_field(
                cleaned,
                "core_image",
                ["internal_question", "depth_score", "novelty_score"],
            ),
            "internal_question": self._recover_string_field(
                cleaned,
                "internal_question",
                ["depth_score", "novelty_score"],
            ),
        }

        depth_score = self._recover_float_field(cleaned, "depth_score")
        if depth_score is not None:
            recovered["depth_score"] = depth_score

        novelty_score = self._recover_float_field(cleaned, "novelty_score")
        if novelty_score is not None:
            recovered["novelty_score"] = novelty_score

        if recovered.get("internal_thought"):
            logger.warning("Ruminacao recuperou sintese malformada heurísticamente")
            return recovered

        return {}

    def _parse_json_response(self, response: Optional[str]) -> Dict:
        """Parse robusto de resposta JSON do LLM."""
        if response is None:
            logger.warning("Resposta do LLM veio nula ao tentar parsear JSON")
            return {}

        cleaned = str(response).strip()
        if not cleaned:
            logger.warning("Resposta do LLM veio vazia ao tentar parsear JSON")
            return {}

        if cleaned.startswith("```"):
            cleaned = re.sub(r"```json\s*", "", cleaned)
            cleaned = re.sub(r"```\s*$", "", cleaned)
            cleaned = cleaned.strip()

        try:
            return json.loads(cleaned)
        except json.JSONDecodeError:
            match = re.search(r"\{[\s\S]*\}", cleaned)
            if match:
                candidate = match.group(0).strip()
                try:
                    return json.loads(candidate)
                except json.JSONDecodeError as e:
                    recovered = self._recover_synthesis_payload(cleaned)
                    if recovered:
                        return recovered
                    logger.error(f"Erro ao parsear JSON: {e}")
                    logger.error(f"Resposta bruta: {cleaned[:500]}")
                    return {}

            recovered = self._recover_synthesis_payload(cleaned)
            if recovered:
                return recovered
            logger.error("Erro ao parsear JSON: objeto JSON nao encontrado na resposta")
            logger.error(f"Resposta bruta: {cleaned[:500]}")
            return {}

    def _format_fragments_for_prompt(self, fragments: List[Tuple]) -> str:
        """Formata fragmentos para inclusão em prompt"""
        if not fragments:
            return "(nenhum)"

        lines = []
        # A3: o modelo precisa saber de onde vem cada fragmento.
        origins = epistemics.origin_labels(self.db, [frag[0] for frag in fragments])
        for frag in fragments:
            frag_id, frag_type, content, quote, weight = frag[:5]
            lines.append(f"[ID {frag_id}] {frag_type.upper()}: {content}")
            lines.append(f"  Origem: {origins.get(frag_id, 'nao verificada')}")
            lines.append(f"  Evidência: \"{quote}\"")
            lines.append(f"  Peso emocional: {weight:.2f}")
            lines.append("")

        return "\n".join(lines)

    def _log_operation(self, phase: str, user_id: str, relation_id: Optional[str] = None, **kwargs):
        """Persist operation metadata in the participant relation scope when available."""
        if not LOG_ALL_PHASES:
            return
        cursor = self.db.conn.cursor()
        resolved = self._resolve_relation_id(user_id, relation_id)
        columns = {row[1] for row in cursor.execute("PRAGMA table_info(rumination_log)")}
        names = [
            "user_id", "phase", "operation", "input_summary", "output_summary",
            "affected_fragment_ids", "affected_tension_ids", "affected_insight_ids",
        ]
        values = [
            user_id, phase, kwargs.get("operation", ""),
            kwargs.get("input_summary", ""), kwargs.get("output_summary", ""),
            json.dumps(kwargs.get("affected_fragment_ids", [])),
            json.dumps(kwargs.get("affected_tension_ids", [])),
            json.dumps(kwargs.get("affected_insight_ids", [])),
        ]
        if "agent_instance" in columns:
            names.insert(1, "agent_instance")
            values.insert(1, self._agent_instance())
        if "relation_id" in columns:
            relation_index = 2 if "agent_instance" in columns else 1
            names.insert(relation_index, "relation_id")
            values.insert(relation_index, resolved)
        cursor.execute(
            f"INSERT INTO rumination_log ({', '.join(names)}) "
            f"VALUES ({', '.join('?' for _ in names)})",
            tuple(values),
        )
        self.db.conn.commit()

    # ========================================
    # FASE 3: DIGESTÃO (Revisita)
    # ========================================

    def digest(self, user_id: str = None, relation_id: Optional[str] = None) -> Dict:
        """
        Job de digestão - revisita tensões abertas, atualiza maturidade.

        Args:
            user_id: ID do usuário (default: admin)

        Returns:
            Estatísticas da digestão
        """
        if user_id is None:
            user_id = self.admin_user_id

        relation_id = self._resolve_relation_id(user_id, relation_id)
        if not self._relation_allowed(user_id, relation_id):
            return {}

        logger.info(f"🔄 Iniciando digestão para {user_id}")

        cursor = self.db.conn.cursor()
        _resolved_relation, relation_clause, relation_params = self._relation_scope(
            "rumination_tensions", user_id, relation_id
        )

        # Buscar tensões abertas ou amadurecendo
        held_sql, held_params = self._withheld_exclusion("tensions")
        cursor.execute(f"""
            SELECT * FROM rumination_tensions
            WHERE user_id = ?{relation_clause}{held_sql} AND status IN ('open', 'maturing')
            ORDER BY first_detected_at ASC
        """, (user_id, *relation_params, *held_params))

        open_tensions = cursor.fetchall()

        stats = {
            "tensions_processed": 0,
            "matured": 0,
            "archived": 0,
            "ready_for_synthesis": 0,
            "connections_found": 0,
            "forced_ready": 0,
        }

        for tension_row in open_tensions:
            tension = dict(tension_row)
            tension_id = tension['id']
            self._note_phase_sources(refs=self._tension_fragment_refs(tension))

            # 1. Buscar novas evidências desde última revisita
            last_revisit = tension.get('last_revisited_at') or tension['first_detected_at']

            _resolved_relation, fragment_clause, fragment_params = self._relation_scope(
                "rumination_fragments", user_id, relation_id
            )
            frag_held_sql, frag_held_params = self._withheld_exclusion("fragments")
            cursor.execute(f"""
                SELECT id FROM rumination_fragments
                WHERE user_id = ?{fragment_clause}{frag_held_sql} AND created_at > ?
                ORDER BY created_at DESC
                LIMIT 20
            """, (user_id, *fragment_params, *frag_held_params, last_revisit))

            new_fragments = cursor.fetchall()

            # Verificar se algum fragmento reforça esta tensão
            new_evidence_count = self._count_related_fragments(
                new_fragments,
                tension
            )

            if new_evidence_count > 0:
                tension['evidence_count'] += new_evidence_count
                tension['last_evidence_at'] = datetime.now().isoformat()

            related_tension_ids = self._find_related_tensions(tension, relation_id=relation_id)
            if related_tension_ids:
                tension["connected_tension_ids"] = json.dumps(related_tension_ids)
                tension["connection_count"] = max(
                    int(tension.get("connection_count") or 0),
                    len(related_tension_ids),
                )
                stats["connections_found"] += len(related_tension_ids)

            # 2. Calcular maturidade
            old_maturity = tension.get('maturity_score', 0.0)
            maturity = self._calculate_maturity(tension)
            logger.debug(
                f"📈 [RUMINATION] Maturidade tensão {tension_id}: "
                f"{old_maturity:.3f} → {maturity:.3f} "
                f"(evidências={tension['evidence_count']}, revisitas={tension.get('revisit_count', 0)})"
            )

            # 3. Atualizar status baseado em maturidade
            days_since_detection = (datetime.now() - datetime.fromisoformat(tension['first_detected_at'])).days
            
            # SAFE FALLBACK: If last_evidence_at is None or empty string, fallback to first_detected_at
            _last_evidence = tension.get('last_evidence_at')
            if not _last_evidence:
                _last_evidence = tension.get('first_detected_at')
                
            days_since_evidence = (datetime.now() - datetime.fromisoformat(_last_evidence)).days

            new_status = tension['status']
            forced_temporal_synthesis = (
                days_since_detection >= MAX_DAYS_FOR_SYNTHESIS
            )

            if (
                maturity >= MIN_MATURITY_FOR_SYNTHESIS
                and days_since_detection >= MIN_DAYS_FOR_SYNTHESIS
            ) or forced_temporal_synthesis:
                if forced_temporal_synthesis and maturity < MIN_MATURITY_FOR_SYNTHESIS:
                    maturity = MIN_MATURITY_FOR_SYNTHESIS
                    stats["forced_ready"] += 1
                new_status = "ready_for_synthesis"
                stats["ready_for_synthesis"] += 1
                logger.info(
                    f"🎯 [RUMINATION] Síntese desbloqueada para tensão {tension_id}: "
                    f"maturity={maturity:.3f} >= {MIN_MATURITY_FOR_SYNTHESIS} | dias={days_since_detection}"
                )
            elif maturity < 0.2 and days_since_evidence > DAYS_TO_ARCHIVE:
                new_status = "archived"
                stats["archived"] += 1
                logger.info(f"🗃️ [RUMINATION] Tensão {tension_id} arquivada (maturity baixa, sem evidências recentes)")
            else:
                new_status = "maturing"
                stats["matured"] += 1
                logger.debug(
                    f"⏳ [RUMINATION] Tensão {tension_id} amadurecendo: "
                    f"maturity={maturity:.3f} (precisa {MIN_MATURITY_FOR_SYNTHESIS})"
                )

            # 4. Atualizar tensão no banco
            cursor.execute("""
                UPDATE rumination_tensions
                SET maturity_score = ?,
                    revisit_count = revisit_count + 1,
                    last_revisited_at = ?,
                    status = ?,
                    evidence_count = ?,
                    last_evidence_at = ?,
                    connection_count = ?,
                    connected_tension_ids = ?
                WHERE id = ?
            """, (
                maturity,
                datetime.now().isoformat(),
                new_status,
                tension['evidence_count'],
                tension.get('last_evidence_at'),
                tension.get('connection_count') or 0,
                tension.get('connected_tension_ids'),
                tension_id
            ))

            stats["tensions_processed"] += 1

        self.db.conn.commit()

        logger.info(f"   ✅ Digestão completa: {stats}")

        pruned_ready = self._prune_ready_queue(user_id, relation_id=relation_id)
        if pruned_ready:
            stats["pruned_ready"] = pruned_ready

        # Log
        self._log_operation(
            "digestão",
            user_id,
            output_summary=f"{stats['tensions_processed']} tensões processadas",
            relation_id=relation_id,
        )

        # Verificar sínteses prontas
        self.check_and_synthesize(user_id, relation_id=relation_id)

        return stats

    def _score_ready_tension(self, tension: Dict) -> float:
        """
        Score de prioridade da fila pronta para síntese.

        Queremos favorecer tensões:
        - intensas,
        - maduras,
        - com mais evidência,
        - revisitadas,
        - e não excessivamente antigas sem novidade.
        """
        try:
            days_old = max(
                0,
                (datetime.now() - datetime.fromisoformat(tension['first_detected_at'])).days
            )
        except Exception:
            days_old = 0

        freshness_bonus = max(0.0, 1.0 - min(days_old, 30) / 30.0)

        return (
            float(tension.get('maturity_score', 0.0)) * 4.0 +
            float(tension.get('intensity', 0.0)) * 3.0 +
            min(float(tension.get('evidence_count', 0.0)), 8.0) * 0.35 +
            min(float(tension.get('revisit_count', 0.0)), 8.0) * 0.25 +
            freshness_bonus
        )

    def _prune_ready_queue(self, user_id: str, relation_id: Optional[str] = None) -> int:
        """
        Reduz backlog de tensões prontas demais.

        Estratégia:
        - manter as mais prioritárias na fila;
        - arquivar tensões antigas, pouco intensas e com baixa prioridade relativa.
        """
        relation_id = self._resolve_relation_id(user_id, relation_id)
        _resolved_relation, relation_clause, relation_params = self._relation_scope(
            "rumination_tensions", user_id, relation_id
        )
        cursor = self.db.conn.cursor()
        cursor.execute(f"""
            SELECT *
            FROM rumination_tensions
            WHERE user_id = ?{relation_clause} AND status = 'ready_for_synthesis'
            ORDER BY first_detected_at ASC
        """, (user_id, *relation_params))

        ready_rows = [dict(row) for row in cursor.fetchall()]
        if len(ready_rows) <= MAX_READY_TENSIONS:
            return 0

        ranked = sorted(
            ready_rows,
            key=lambda tension: self._score_ready_tension(tension),
            reverse=True
        )

        keep_ids = {tension['id'] for tension in ranked[:MAX_READY_TENSIONS]}
        prunable = [tension for tension in ready_rows if tension['id'] not in keep_ids]

        archived_count = 0
        now = datetime.now()

        for tension in prunable:
            try:
                days_old = (now - datetime.fromisoformat(tension['first_detected_at'])).days
            except Exception:
                days_old = 0

            # Só arquivar excesso realmente estagnado
            if days_old < READY_STALE_ARCHIVE_DAYS and float(tension.get('intensity', 0.0)) >= 0.8:
                continue

            cursor.execute("""
                UPDATE rumination_tensions
                SET status = 'archived',
                    last_revisited_at = ?
                WHERE id = ?
            """, (now.isoformat(), tension['id']))
            archived_count += 1

        if archived_count:
            self.db.conn.commit()
            logger.info(
                f"🗃️ [RUMINATION] Fila pronta podada: {archived_count} tensões arquivadas "
                f"(prontas={len(ready_rows)}, limite={MAX_READY_TENSIONS})"
            )

        return archived_count

    def _calculate_maturity(self, tension: Dict) -> float:
        """
        Calcula score de maturidade de uma tensão.

        Componentes:
        - Tempo desde detecção (25%)
        - Quantidade de evidências (25%)
        - Número de revisitas (15%)
        - Conexões com outras tensões (15%)
        - Intensidade (20%)
        """
        # Tempo
        days_since_detection = (datetime.now() - datetime.fromisoformat(tension['first_detected_at'])).days
        time_factor = min(1.0, days_since_detection / MAX_DAYS_FOR_SYNTHESIS)

        # Evidências
        evidence_factor = min(1.0, tension['evidence_count'] / 5.0)  # Máximo em 5 evidências

        # Revisitas
        revisit_factor = min(1.0, tension['revisit_count'] / 4.0)  # Máximo em 4 revisitas

        # Conexões (por enquanto sempre 0, implementar depois)
        connection_count = int(tension.get('connection_count') or 0)
        if not connection_count:
            try:
                connection_count = len(json.loads(tension.get('connected_tension_ids') or '[]'))
            except Exception as _conn_exc:
                logger.debug(
                    "connection_count fallback failed for tension_id=%s: %s",
                    tension.get('id'),
                    _conn_exc,
                )
                connection_count = 0
        connection_factor = min(1.0, connection_count / 3.0)

        # Intensidade
        intensity_factor = tension['intensity']

        # Pesos
        maturity = (
            time_factor * MATURITY_WEIGHTS['time'] +
            evidence_factor * MATURITY_WEIGHTS['evidence'] +
            revisit_factor * MATURITY_WEIGHTS['revisit'] +
            connection_factor * MATURITY_WEIGHTS['connection'] +
            intensity_factor * MATURITY_WEIGHTS['intensity']
        )

        return min(1.0, maturity)

    def _tokenize_rumination_text(self, text: str) -> set:
        stopwords = {
            "a", "o", "as", "os", "um", "uma", "uns", "umas", "de", "da", "do",
            "das", "dos", "em", "no", "na", "nos", "nas", "para", "por", "com",
            "sem", "que", "e", "ou", "mas", "se", "ao", "aos", "como", "sobre",
            "entre", "mais", "menos", "muito", "pouco", "isso", "esse", "essa",
            "este", "esta", "ser", "estar", "ter", "ha", "há", "nao", "não",
        }
        normalized = (text or "").lower()
        tokens = set(re.findall(r"[a-zA-ZÀ-ÿ0-9_]{4,}", normalized))
        return {token for token in tokens if token not in stopwords}

    def _tension_anchor_terms(self, tension: Dict) -> set:
        return self._tokenize_rumination_text(
            " ".join(
                [
                    tension.get("tension_type") or "",
                    tension.get("pole_a_content") or "",
                    tension.get("pole_b_content") or "",
                    tension.get("tension_description") or "",
                ]
            )
        )

    def _safe_json_list(self, value) -> List:
        try:
            parsed = json.loads(value or "[]")
            return parsed if isinstance(parsed, list) else []
        except Exception:
            return []

    def _find_related_tensions(self, tension: Dict, limit: int = 5, relation_id: Optional[str] = None) -> List[int]:
        anchor_terms = self._tension_anchor_terms(tension)
        if not anchor_terms:
            return []

        relation_id = self._resolve_relation_id(tension["user_id"], relation_id or tension.get("relation_id"))
        _resolved_relation, relation_clause, relation_params = self._relation_scope(
            "rumination_tensions", tension["user_id"], relation_id
        )
        cursor = self.db.conn.cursor()
        held_sql, held_params = self._withheld_exclusion("tensions")
        cursor.execute(
            f"""
            SELECT id, tension_type, pole_a_content, pole_b_content, tension_description,
                   intensity, maturity_score
            FROM rumination_tensions
            WHERE user_id = ?{relation_clause}{held_sql}
              AND id != ?
              AND status IN ('open', 'maturing', 'ready_for_synthesis')
            ORDER BY first_detected_at DESC
            LIMIT 80
            """,
            (tension["user_id"], *relation_params, *held_params, tension["id"]),
        )

        scored = []
        for row in cursor.fetchall():
            other = dict(row)
            other_terms = self._tension_anchor_terms(other)
            overlap = anchor_terms.intersection(other_terms)
            if len(overlap) < 2:
                continue

            type_bonus = 1.0 if other.get("tension_type") == tension.get("tension_type") else 0.0
            score = (
                len(overlap)
                + type_bonus
                + float(other.get("intensity") or 0.0)
                + float(other.get("maturity_score") or 0.0)
            )
            scored.append((score, int(other["id"])))

        scored.sort(reverse=True)
        return [tension_id for _, tension_id in scored[:limit]]

    def _count_related_fragments(self, fragments: List, tension: Dict) -> int:
        """
        Conta quantos fragmentos recentes são relacionados a uma tensão.

        Infere tipos relevantes a partir dos IDs dos fragmentos que formam os polos
        da tensão (pole_a_fragment_ids / pole_b_fragment_ids), pois a tabela
        rumination_tensions não possui colunas pole_a_type / pole_b_type.
        """
        if not fragments:
            logger.debug(f"🧠 [RUMINATION] Nenhum fragmento recente para tensão {tension.get('id', '?')}")
            return 0

        # Extrair IDs dos fragmentos recentes (sqlite3.Row ou tuple)
        recent_ids = []
        for row in fragments:
            try:
                recent_ids.append(row['id'])
            except (TypeError, KeyError):
                recent_ids.append(row[0])

        if not recent_ids:
            return 0

        # Inferir tipos relevantes a partir dos fragmentos que compõem os polos da tensão
        relevant_types = set()
        cursor = self.db.conn.cursor()

        pole_a_ids = self._safe_json_list(tension.get('pole_a_fragment_ids'))
        pole_b_ids = self._safe_json_list(tension.get('pole_b_fragment_ids'))
        pole_fragment_ids = list(set(pole_a_ids + pole_b_ids))

        if pole_fragment_ids:
            id_ph = ','.join(['?' for _ in pole_fragment_ids])
            relation_id = self._resolve_relation_id(tension["user_id"], tension.get("relation_id"))
            _resolved_relation, relation_clause, relation_params = self._relation_scope(
                "rumination_fragments", tension["user_id"], relation_id
            )
            cursor.execute(
                f"SELECT DISTINCT fragment_type FROM rumination_fragments WHERE id IN ({id_ph}){relation_clause}",
                [*pole_fragment_ids, *relation_params],
            )
            relevant_types = {row[0] for row in cursor.fetchall() if row[0]}

        # Fallback: inferir pelo tension_type se os polos não tiverem fragmentos registrados
        if not relevant_types:
            t_type = tension.get('tension_type', '')
            if t_type == 'valor_comportamento':
                relevant_types = {'valor', 'comportamento', 'contradição', 'crença'}
            elif t_type == 'desejo_medo':
                relevant_types = {'desejo', 'medo', 'emoção', 'dúvida'}
            else:
                relevant_types = {'valor', 'desejo', 'medo', 'comportamento', 'contradição'}

        # Contar fragmentos recentes cujos tipos são relevantes para esta tensão
        id_placeholders = ','.join(['?' for _ in recent_ids])
        relation_id = self._resolve_relation_id(tension["user_id"], tension.get("relation_id"))
        _resolved_relation, relation_clause, relation_params = self._relation_scope(
            "rumination_fragments", tension["user_id"], relation_id
        )
        held_sql, held_params = self._withheld_exclusion("fragments")
        cursor.execute(
            f"""
            SELECT id, fragment_type, content, context, source_quote
            FROM rumination_fragments
            WHERE id IN ({id_placeholders}){relation_clause}{held_sql}
            """,
            [*recent_ids, *relation_params, *held_params],
        )
        rows = cursor.fetchall()
        anchor_terms = self._tension_anchor_terms(tension)
        related_ids = set()

        for row in rows:
            row_text = " ".join(
                [
                    row["content"] or "",
                    row["context"] or "",
                    row["source_quote"] or "",
                ]
            )
            lexical_overlap = anchor_terms.intersection(self._tokenize_rumination_text(row_text))
            type_related = row["fragment_type"] in relevant_types

            if type_related and len(lexical_overlap) >= 1:
                related_ids.add(int(row["id"]))
            elif len(lexical_overlap) >= 2:
                related_ids.add(int(row["id"]))

        phase_refs = getattr(self, "_phase_source_refs", None)
        if phase_refs is not None:
            phase_refs.extend(f"rumination_fragment#{row_id}" for row_id in sorted(related_ids))
        count = len(related_ids)

        logger.debug(
            f"🧠 [RUMINATION] Fragment count tensão {tension.get('id', '?')}: "
            f"{count} relevantes de {len(recent_ids)} recentes "
            f"(tipos: {relevant_types})"
        )
        return count

    # ========================================
    # FASE 4: SÍNTESE
    # ========================================

    def check_and_synthesize(self, user_id: str = None, relation_id: Optional[str] = None) -> List[int]:
        """
        Verifica tensões prontas e gera sínteses.

        Args:
            user_id: ID do usuário (default: admin)

        Returns:
            Lista de IDs de insights criados
        """
        if user_id is None:
            user_id = self.admin_user_id

        relation_id = self._resolve_relation_id(user_id, relation_id)
        if not self._relation_allowed(user_id, relation_id):
            return []

        logger.info(f"💎 Verificando sínteses para {user_id}")

        cursor = self.db.conn.cursor()
        _resolved_relation, relation_clause, relation_params = self._relation_scope(
            "rumination_tensions", user_id, relation_id
        )

        # Podar fila antes de sintetizar para priorizar tensões mais vivas
        self._prune_ready_queue(user_id, relation_id=relation_id)

        # Buscar tensões prontas para síntese
        held_sql, held_params = self._withheld_exclusion("tensions")
        cursor.execute(f"""
            SELECT * FROM rumination_tensions
            WHERE user_id = ?{relation_clause}{held_sql} AND status = 'ready_for_synthesis'
            ORDER BY maturity_score DESC, intensity DESC, evidence_count DESC, first_detected_at ASC
            LIMIT ?
        """, (user_id, *relation_params, *held_params, MAX_SYNTHESIS_PER_DIGEST))

        ready_tensions = cursor.fetchall()

        if not ready_tensions:
            logger.info("   ℹ️  Nenhuma tensão pronta para síntese")
            return []

        insight_ids = []

        for tension_row in ready_tensions:
            tension = dict(tension_row)

            # Gerar síntese
            insight_id = self._synthesize_tension(tension, relation_id=relation_id)

            if insight_id:
                insight_ids.append(insight_id)

                # Atualizar tensão
                cursor.execute("""
                    UPDATE rumination_tensions
                    SET status = 'synthesized',
                        synthesis_generated_at = ?
                    WHERE id = ?
                """, (datetime.now().isoformat(), tension['id']))

        self.db.conn.commit()

        logger.info(f"   💎 {len(insight_ids)} insights gerados")

        return insight_ids

    def _living_questions_for_synthesis(
        self, user_id: str, relation_id: Optional[str], tension: Dict
    ) -> str:
        """Selecao R1 de questoes vivas para a sintese (material de analise).

        Fronteira "selecao das questoes para Work/ruminacao": o bloco vai
        para o slot de conexoes do ``SYNTHESIS_PROMPT`` — a ruminacao pode
        aprofundar, conectar ou contestar questoes ao longo dos dias, sem
        que a selecao responda, adie, reabra ou encerra questao alguma
        (leitura pura; transicao so por ``transition_question_state``).
        Escopo fail-closed da propria sintese (Relation elegivel); falha
        nunca bloqueia a sintese — loga com contexto e segue sem o bloco.
        """
        try:
            from core.db.knowledge_question_selection import (
                format_questions_for_prompt,
                select_questions_for_material,
            )

            focus = " ".join(
                str(tension.get(field) or "")
                for field in ("tension_description", "pole_a_content", "pole_b_content")
            )
            items = select_questions_for_material(
                self.db,
                user_id,
                focus=focus,
                limit=3,
                relation_id=relation_id,
                agent_instance=self._agent_instance(),
            )
            return format_questions_for_prompt(items)
        except Exception as exc:
            logger.warning(
                "sintese: selecao de questoes vivas falhou user_id=%s tipo=%s",
                user_id, type(exc).__name__,
            )
            return ""

    def _note_phase_sources(self, refs=(), untracked=()) -> None:
        """Record what a loop phase actually consumed (provenance only).

        A no-op outside a phase run. ``untracked`` names inputs that reached a
        model call without a verifiable anchor: they keep the phase incomplete.
        """
        phase_refs = getattr(self, "_phase_source_refs", None)
        if phase_refs is not None:
            phase_refs.extend(refs)
        names = getattr(self, "_phase_untracked", None)
        if names is not None:
            names.update(untracked)

    def _withheld_ids(self, kind: str, deliverable: bool = False) -> set:
        """Experience-derived ids of ``kind`` this engine must not read (A2.5).

        One central filter: ``blocked`` (retracted/corrected/erased sources) for
        ``rumination_extro``; ``all`` experience derivatives for the intro phase
        (``_retention_scope``) and for anything outward-facing (``deliverable``).
        """
        from engines import rumination_experience_retention as retention

        scope = (retention.SCOPE_ALL
                 if deliverable or getattr(self, "_retention_scope", None) == retention.SCOPE_ALL
                 else retention.SCOPE_BLOCKED)
        return retention.withheld(self.db, self._agent_instance(), kind, scope)

    def _withheld_exclusion(self, kind: str, deliverable: bool = False):
        """SQL fragment hiding experience-derived rows (A2.5 retention)."""
        from engines import rumination_experience_retention as retention

        return retention.exclusion(self._withheld_ids(kind, deliverable))

    def _tension_fragment_refs(self, tension: Dict) -> List[str]:
        from core.db.phase_source_lineage import parse_fragment_ids

        ids = self._tension_input_ids(tension)
        if ids is None:
            self._note_phase_sources(untracked=("tension_fragments",))
            ids = set()
        return [f"rumination_fragment#{value}" for value in sorted(ids)]

    def _tension_input_ids(self, tension: Dict) -> Optional[set]:
        """Poles plus the experience fragments detection recorded (A2.5); ``None`` if unreadable."""
        from core.db.phase_source_lineage import INPUT_FRAGMENTS_COLUMN, parse_fragment_ids

        ids: set = set()
        for field in ("pole_a_fragment_ids", "pole_b_fragment_ids"):
            parsed = parse_fragment_ids(tension.get(field))
            if parsed is None:
                return None
            ids |= parsed
        raw = tension.get(INPUT_FRAGMENTS_COLUMN)
        if raw is None and tension.get("id") is not None:
            columns = {row[1] for row in self.db.conn.execute("PRAGMA table_info(rumination_tensions)")}
            if INPUT_FRAGMENTS_COLUMN in columns:
                row = self.db.conn.execute(
                    f"SELECT {INPUT_FRAGMENTS_COLUMN} FROM rumination_tensions WHERE id=?",
                    (tension["id"],)).fetchone()
                raw = row[0] if row else None
        if raw:
            recorded = parse_fragment_ids(raw)
            if recorded is None:
                return None
            ids |= recorded
        return ids

    def _synthesis_sources_record(self, tension: Dict, conversation_ids, living_questions_used: bool) -> str:
        """Persist every input the synthesis read, or why the record is incomplete."""
        from engines.insight_sources import build_record

        fragment_ids = self._tension_input_ids(tension)
        return build_record(
            tension_id=tension.get("id"), fragment_ids=fragment_ids,
            conversation_ids=conversation_ids, living_questions_used=living_questions_used)

    def _synthesize_tension(self, tension: Dict, relation_id: Optional[str] = None) -> Optional[int]:
        """
        Gera símbolo/insight a partir de tensão madura.

        Args:
            tension: Dict com dados da tensão

        Returns:
            ID do insight criado ou None
        """
        user_id = tension['user_id']
        relation_id = self._resolve_relation_id(user_id, relation_id or tension.get("relation_id"))

        # A2.5: defense in depth for any caller: a withheld tension is never sent.
        if tension.get("id") in self._withheld_ids("tensions"):
            logger.info("   Tensao retida por retencao de experiencia; sem sintese")
            return None

        # Buscar dados do usuário
        user = self.db.get_user(user_id)
        user_name = user.get('user_name', 'Admin')

        # Buscar conversas recentes para contexto
        recent_convs = self.db.get_user_conversations(user_id, limit=5, relation_id=relation_id)
        recent_text = "\n\n".join([
            f"Usuário: {c['user_input'][:200]}..."
            for c in recent_convs
        ])

        # Provenance of this synthesis: the tension's fragments and the recent
        # conversations shown to the model. Living questions carry no anchor.
        self._note_phase_sources(
            refs=[*self._tension_fragment_refs(tension),
                  *(f"conversation#{int(c['id'])}" for c in recent_convs
                    if str(dict(c).get('id') or '').isdigit())],
        )
        used_conversation_ids = [dict(c).get('id') for c in recent_convs]

        # Calcular dias de maturação
        days = (datetime.now() - datetime.fromisoformat(tension['first_detected_at'])).days

        connected_info = self._living_questions_for_synthesis(user_id, relation_id, tension)
        if connected_info:
            self._note_phase_sources(untracked=("knowledge_questions",))

        # A2.5: what the model reads here must still stand when its answer is saved.
        from core.db.phase_source_lineage import parse_fragment_ids
        from engines.rumination_write_guard import RuminationWriteGuard

        pole_ids: set = set()
        for field in ("pole_a_fragment_ids", "pole_b_fragment_ids"):
            pole_ids |= parse_fragment_ids(tension.get(field)) or set()
        guard = RuminationWriteGuard(
            self, user_id, relation_id, tension_id=tension["id"], fragment_ids=pole_ids)

        # Montar prompt
        prompt = SYNTHESIS_PROMPT.format(
            user_name=user_name,
            days=days,
            evidence_count=tension['evidence_count'],
            tension_type=tension['tension_type'],
            pole_a_content=tension['pole_a_content'],
            pole_b_content=tension['pole_b_content'],
            tension_description=tension['tension_description'],
            intensity=tension['intensity'],
            maturity=tension['maturity_score'],
            connected_info=connected_info,
            epistemic_basis=epistemics.synthesis_basis(self.db, tension),
            recent_conversations=recent_text
        )

        try:
            # Chamar LLM
            from llm_providers import create_llm_provider

            claude = create_llm_provider("claude")
            response = _call_rumination_llm(claude, prompt, temperature=0.7, max_tokens=2400)

            # Parse JSON
            result = self._parse_json_response(response)
            if not result:
                result = self._recover_synthesis_payload(response or "")

            internal_thought = result.get('internal_thought') if result else None
            if not isinstance(internal_thought, str) or not internal_thought.strip():
                logger.error("Síntese não retornou pensamento interno válido")
                return None

            # Validar novidade
            internal_thought = internal_thought.strip()

            if not self._validate_novelty(internal_thought, user_id, relation_id=relation_id):
                logger.info("   ⏭️  Insight rejeitado por falta de novidade")
                cursor = self.db.conn.cursor()
                cursor.execute("""
                    UPDATE rumination_tensions
                    SET status = 'archived',
                        synthesis_generated_at = ?
                    WHERE id = ?
                """, (datetime.now().isoformat(), tension['id']))
                self.db.conn.commit()
                return None

            # Salvar insight (A2.5: revalidado na propria transacao de gravacao;
            # erase/correcao/revogacao durante a chamada descartam a resposta)
            cursor = self.db.conn.cursor()
            with db_write(self.db):
                if not guard.still_valid():
                    return None
                cursor.execute("""
                    INSERT INTO rumination_insights (
                        user_id, agent_instance, relation_id, source_tension_id,
                        symbol_content, question_content, full_message,
                        depth_score, novelty_score, maturation_days,
                        synthesis_refs_json, status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ready')
                """, (
                    user_id,
                    self._agent_instance(),
                    relation_id,
                    tension['id'],
                    result.get('core_image', ''),
                    result.get('internal_question', ''),
                    internal_thought,
                    result.get('depth_score', 0.5),
                    result.get('novelty_score', 0.8),
                    days,
                    self._synthesis_sources_record(
                        tension, used_conversation_ids, bool(connected_info)),
                ))

                insight_id = cursor.lastrowid
            self.db.conn.commit()

            logger.info(f"   💎 Insight {insight_id} criado (depth: {result.get('depth_score', 0)})")

            # Log
            self._log_operation(
                "síntese",
                user_id,
                relation_id=relation_id,
                input_summary=f"tensão {tension['id']}",
                output_summary=f"insight {insight_id}",
                affected_insight_ids=[insight_id]
            )

            return insight_id

        except Exception as e:
            logger.error(f"❌ Erro na síntese: {e}")
            return None

    def _validate_novelty(self, new_message: str, user_id: str, relation_id: Optional[str] = None) -> bool:
        """
        Valida se insight é novo o suficiente.

        Args:
            new_message: Mensagem do novo insight
            user_id: ID do usuário

        Returns:
            True se é novel, False se é repetitivo
        """
        relation_id = self._resolve_relation_id(user_id, relation_id)

        # A3: so insights deste escopo com linhagem verificada, registrados
        # como fonte da fase antes de chegarem ao modelo.
        previous, refs, untracked = novelty_inputs.previous_insights(self, user_id, relation_id)

        if not previous:
            return True  # Primeiro insight é sempre novel

        self._note_phase_sources(refs=refs, untracked=untracked)
        previous_text = "\n\n".join([f"- {message}" for message in previous])

        # Prompt de validação
        prompt = NOVELTY_VALIDATION_PROMPT.format(
            new_insight=new_message,
            previous_insights=previous_text
        )

        try:
            from llm_providers import create_llm_provider

            claude = create_llm_provider("claude")
            response = _call_rumination_llm(claude, prompt, temperature=0.3, max_tokens=3600)

            result = self._parse_json_response(response)
            if not result:
                logger.warning("Validacao de novidade sem payload confiavel; liberando insight por fallback")
                return True

            novelty_score = result.get('novelty_score')
            if novelty_score is None:
                logger.warning("Validacao de novidade sem novelty_score; liberando insight por fallback")
                return True

            try:
                novelty_score = float(novelty_score)
            except (TypeError, ValueError):
                logger.warning("Validacao de novidade com novelty_score invalido; liberando insight por fallback")
                return True

            return novelty_score >= 0.6

        except Exception as e:
            logger.error(f"Erro na validação de novidade: {e}")
            return True  # Em caso de erro, permitir

    # ========================================
    # FASE 5: ENTREGA
    # ========================================

    def check_and_deliver(self, user_id: str = None, relation_id: Optional[str] = None) -> Optional[int]:
        """
        Verifica condições e entrega insight se apropriado.

        Args:
            user_id: ID do usuário (default: admin)

        Returns:
            ID do insight entregue ou None
        """
        if user_id is None:
            user_id = self.admin_user_id

        relation_id = self._resolve_relation_id(user_id, relation_id)
        if not self._relation_allowed(user_id, relation_id):
            return None

        # Verificar se deve entregar
        if not self._should_deliver(user_id, relation_id=relation_id):
            return None

        # Buscar insight pronto
        cursor = self.db.conn.cursor()
        _resolved_relation, relation_clause, relation_params = self._relation_scope(
            "rumination_insights", user_id, relation_id
        )
        # A2.5: insight born from an MCP experience is never pushed to the admin
        # chat (a new outward channel is the maintainer's call); blocked ones
        # are withheld everywhere.
        held_sql, held_params = self._withheld_exclusion("insights", deliverable=True)
        cursor.execute(f"""
            SELECT * FROM rumination_insights
            WHERE user_id = ?{relation_clause}{held_sql} AND status = 'ready'
            ORDER BY depth_score DESC, crystallized_at ASC
            LIMIT 1
        """, (user_id, *relation_params, *held_params))

        insight_row = cursor.fetchone()

        if not insight_row:
            return None

        insight = dict(insight_row)

        # Entregar
        return self._deliver_insight(insight, relation_id=relation_id)

    def _parse_delivery_datetime(self, value) -> Optional[datetime]:
        if not value:
            return None
        if isinstance(value, datetime):
            return value
        try:
            return datetime.fromisoformat(str(value).replace("Z", ""))
        except Exception:
            return None

    def _should_deliver(self, user_id: str, relation_id: Optional[str] = None) -> bool:
        """Verifica se deve entregar insight agora"""
        user = self.db.get_user(user_id)

        if not user:
            return False

        # 1. Usuário inativo há tempo suficiente?
        last_seen = self._parse_delivery_datetime(user.get('last_seen'))
        if last_seen:
            hours_inactive = (datetime.now() - last_seen).total_seconds() / 3600
            if hours_inactive < INACTIVITY_THRESHOLD_HOURS:
                return False

        # 2. Cooldown desde última entrega?
        relation_id = self._resolve_relation_id(user_id, relation_id)
        _resolved_relation, relation_clause, relation_params = self._relation_scope(
            "rumination_insights", user_id, relation_id
        )
        cursor = self.db.conn.cursor()
        cursor.execute(f"""
            SELECT delivered_at FROM rumination_insights
            WHERE user_id = ?{relation_clause} AND status = 'delivered' AND delivered_at IS NOT NULL
            ORDER BY delivered_at DESC
            LIMIT 1
        """, (user_id, *relation_params))

        last_delivery = cursor.fetchone()

        if last_delivery:
            delivered_at = self._parse_delivery_datetime(last_delivery[0])
            if not delivered_at:
                return False
            hours_since = (datetime.now() - delivered_at).total_seconds() / 3600
            if hours_since < COOLDOWN_HOURS:
                return False

        # 3. Há insight pronto?
        cursor.execute(f"""
            SELECT id FROM rumination_insights
            WHERE user_id = ?{relation_clause} AND status = 'ready'
            LIMIT 1
        """, (user_id, *relation_params))

        return cursor.fetchone() is not None

    def _deliver_insight(self, insight: Dict, relation_id: Optional[str] = None) -> Optional[int]:
        """
        Entrega insight ao usuário via Telegram.

        Args:
            insight: Dict com dados do insight

        Returns:
            ID do insight entregue
        """
        from security_config import allow_telegram_non_reply

        if not allow_telegram_non_reply("rumination_insight", logger):
            return None

        user_id = insight['user_id']
        user = self.db.get_user(user_id) or {}
        message = insight['full_message']

        logger.info(f"📤 Entregando insight {insight['id']} para {user_id}")

        try:
            # Enviar via Telegram
            cursor = self.db.conn.cursor()
            cursor.execute("SELECT platform_id FROM users WHERE user_id = ?", (user_id,))
            user_row = cursor.fetchone()
            telegram_sent = False
            
            if user_row and user_row['platform_id']:
                telegram_id = user_row['platform_id']
                from core.config import Config
                
                # Fetching token (working around different possible configs)
                token = getattr(Config, 'TELEGRAM_BOT_TOKEN', os.getenv('TELEGRAM_BOT_TOKEN'))
                if token:
                    telegram_sent = self._send_telegram_text_chunks(token, telegram_id, message)
                    if telegram_sent:
                        logger.info(f"   ✅ Mensagem de insight enviada via Telegram")
                    else:
                        logger.error("   ⚠️ Falha ao enviar insight via Telegram; mantendo como ready")
                else:
                    logger.warning("   ⚠️ TELEGRAM_BOT_TOKEN incerto, notificação não enviada no Telegram.")
            else:
                logger.warning(f"   ⚠️ platform_id não encontrado para {user_id}. Pulando notificação no Telegram.")

            if not telegram_sent:
                return None

            # Atualizar status
            cursor = self.db.conn.cursor()
            cursor.execute("""
                UPDATE rumination_insights
                SET status = 'delivered',
                    delivered_at = ?
                WHERE id = ?
            """, (datetime.now().isoformat(), insight['id']))

            # Salvar na memória como conversa proativa
            self.db.save_conversation(
                user_id=user_id,
                user_name=(user.get('user_name') or user.get('name') or 'Admin'),
                user_input="[INSIGHT RUMINADO - SISTEMA PROATIVO]",
                ai_response=message,
                platform="proactive_rumination",
                session_id=f"rumination_{insight['id']}",
                keywords=[
                    f"tensão:{insight.get('source_tension_id')}",
                    f"maturação:{insight.get('maturation_days')}dias"
                ],
                relation_id=relation_id or insight.get("relation_id"),
            )

            self.db.conn.commit()

            logger.info(f"   ✅ Insight {insight['id']} entregue com sucesso")

            # Log
            self._log_operation(
                "entrega",
                user_id,
                relation_id=relation_id or insight.get("relation_id"),
                output_summary=f"insight {insight['id']} entregue",
                affected_insight_ids=[insight['id']]
            )

            return insight['id']

        except Exception as e:
            logger.error(f"❌ Erro na entrega: {e}")
            return None

    def _chunk_delivery_text(self, text: str, limit: int = 3900) -> List[str]:
        """Divide textos longos para evitar o limite de 4096 caracteres do Telegram."""
        raw = (text or "").strip()
        if not raw:
            return []
        if len(raw) <= limit:
            return [raw]

        chunks: List[str] = []
        remaining = raw
        while len(remaining) > limit:
            split_at = remaining.rfind("\n", 0, limit)
            if split_at < int(limit * 0.5):
                split_at = remaining.rfind(" ", 0, limit)
            if split_at < int(limit * 0.5):
                split_at = limit
            chunks.append(remaining[:split_at].rstrip())
            remaining = remaining[split_at:].lstrip()
        if remaining:
            chunks.append(remaining)
        return chunks

    def _send_telegram_text_chunks(self, token: str, telegram_id: str, message: str) -> bool:
        from security_config import allow_telegram_non_reply

        if not allow_telegram_non_reply("rumination_telegram_chunks", logger):
            return False

        try:
            import requests

            url = f"https://api.telegram.org/bot{token}/sendMessage"
            parts = self._chunk_delivery_text(message)
            if not parts:
                return False

            for index, part in enumerate(parts):
                text = part
                if len(parts) > 1:
                    text = f"{part}\n\n[{index + 1}/{len(parts)}]"
                response = requests.post(
                    url,
                    json={
                        "chat_id": telegram_id,
                        "text": text,
                    },
                    timeout=15,
                )
                if response.status_code != 200:
                    logger.error(
                        "Falha Telegram ao entregar insight (%s): %s",
                        response.status_code,
                        response.text[:300],
                    )
                    return False
            return True
        except Exception as exc:
            logger.error(f"Falha requisicao Telegram ao entregar insight: {exc}")
            return False

    # ========================================
    # MÉTODOS PÚBLICOS AUXILIARES
    # ========================================

    def get_stats(self, user_id: str = None, relation_id: Optional[str] = None) -> Dict:
        """Return rumination statistics for one participant relation."""
        if user_id is None:
            user_id = self.admin_user_id
        relation_id = self._resolve_relation_id(user_id, relation_id)
        if not self._relation_allowed(user_id, relation_id):
            return {}
        stats = {}
        conn = self.db.conn
        for table, key in (("rumination_fragments", "fragments"), ("rumination_tensions", "tensions"), ("rumination_insights", "insights")):
            _resolved_relation, relation_clause, relation_params = self._relation_scope(table, user_id, relation_id)
            count = conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE user_id = ?{relation_clause}",
                (user_id, *relation_params),
            ).fetchone()[0]
            stats[f"{key}_total"] = count
            if table == "rumination_fragments":
                stats["fragments_unprocessed"] = conn.execute(
                    f"SELECT COUNT(*) FROM {table} WHERE user_id = ?{relation_clause} AND processed = 0",
                    (user_id, *relation_params),
                ).fetchone()[0]
            elif table == "rumination_tensions":
                for status, output in (("open", "tensions_open"), ("maturing", "tensions_maturing"), ("ready_for_synthesis", "tensions_ready")):
                    stats[output] = conn.execute(
                        f"SELECT COUNT(*) FROM {table} WHERE user_id = ?{relation_clause} AND status = ?",
                        (user_id, *relation_params, status),
                    ).fetchone()[0]
            else:
                for status, output in (("ready", "insights_ready"), ("delivered", "insights_delivered")):
                    stats[output] = conn.execute(
                        f"SELECT COUNT(*) FROM {table} WHERE user_id = ?{relation_clause} AND status = ?",
                        (user_id, *relation_params, status),
                    ).fetchone()[0]
        return stats
