"""
jung_proactive_advanced.py - Sistema Proativo Avançado HÍBRIDO v4.2.0
======================================================================

🧠 VERSÃO 4.2.0 - HÍBRIDO PREMIUM (BETA-READY)
   Integração total com jung_core.py v4.0 (ChromaDB + OpenAI + SQLite)

✨ NOVIDADES v4.2.0:
- ✅ Configurações de tempo editáveis manualmente (sem modo prod/dev)
- ✅ Parâmetros simplificados e centralizados
- ✅ Pronto para beta-testers

Características v4.1.0:
- Mensagens proativas SALVAS NA MEMÓRIA como conversas
- Contexto RICO das últimas conversas (tensão, afetividade, arquétipos)
- Sistema ANTI-REPETIÇÃO (consulta proativas anteriores)
- Especificidade em referências (cita trechos concretos do usuário)
- Platform="proactive" para filtrar conversas proativas
- Rotação de duplas arquetípicas (personalidade multifacetada)
- Extração semântica de tópicos via ChromaDB
- Reset automático de cronômetro ao receber mensagens

Autor: Sistema Jung Claude
Data: 2025-11-25
Versão: 4.2.0 - HÍBRIDO PREMIUM (BETA-READY)
"""

import os
import json
import logging
import sqlite3
from datetime import datetime, timedelta
from typing import Optional, Dict, List, Literal, Tuple, Any
from dataclasses import dataclass
from enum import Enum
from instance_settings import get_setting_value
from security_config import allow_telegram_non_reply, proactive_messages_enabled
from irt_scope import resolve_irt_instance

# ✅ IMPORTS HÍBRIDOS v4.0
from jung_core import (
    HybridDatabaseManager,
    Config,
    send_to_xai
)

# ✅ IMPORTS TRI (Item Response Theory) v1.0
try:
    from fragment_detector import FragmentDetector, DetectionResult
    from irt_engine import IRTEngine, IRTDomain
    TRI_ENABLED = True
except ImportError:
    TRI_ENABLED = False
    FragmentDetector = None
    IRTEngine = None

# ============================================================
# LOGGER
# ============================================================
logger = logging.getLogger(__name__)

PressureMessageReason = Literal[
    "scope_denied", "cooldown", "cooldown_unverified", "empty_message",
    "generation_error",
]

# Limite defensivo EXPLICITO para UMA leitura de historico escopado do
# cooldown relacional: acima dele o historico e recusado como nao verificavel
# (fail-closed). Pode BLOQUEAR contatos de escopos com historico muito longo;
# nunca funciona como permissao -- exceder o teto nunca libera abordagem.
# Mesmo teto do leitor RO1c (``engines.will_resumption_cadence``.
# ``MAX_EVIDENCE_ROWS``) para produtor e leitor recusarem no mesmo ponto.
MAX_SCOPED_COOLDOWN_ROWS = 500


class RelationalCooldownHistoryError(Exception):
    """Historico de cooldown ESCOPADO nao verificavel; o caller deve falhar fechado.

    Carrega apenas um codigo de diagnostico estavel da lista
    ``cooldown_history_*`` (sem timestamps, payloads, valores de linha ou
    texto bruto de excecao), para o caller registrar e BLOQUEAR a geracao
    sem vazar conteudo privado. Nunca e interpretado como "sem cooldown".
    """

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code

# ============================================================
# CONFIGURAÇÕES DE TEMPO (Editáveis Manualmente)
# ============================================================

# Valores padrão para testes (podem ser alterados conforme necessário)
INACTIVITY_THRESHOLD_HOURS = 12  # Horas de inatividade antes de enviar proativa
COOLDOWN_HOURS = 12               # Horas entre mensagens proativas
MIN_CONVERSATIONS_REQUIRED = 2   # Mínimo de conversas necessárias
MAX_INACTIVITY_DAYS = 7          # Evita abordar usuários inativos há muito tempo


logger.info(f"⚙️ Sistema Proativo configurado:")
logger.info(f"   • Inatividade: {INACTIVITY_THRESHOLD_HOURS}h")
logger.info(f"   • Inatividade Máxima: {MAX_INACTIVITY_DAYS} dias")
logger.info(f"   • Cooldown: {COOLDOWN_HOURS}h")
logger.info(f"   • Conversas mínimas: {MIN_CONVERSATIONS_REQUIRED}")


# ============================================================
# ENUMS E ESTRUTURAS DE DADOS
# ============================================================

class KnowledgeDomain(Enum):
    """Domínios de conhecimento autônomo do agente"""
    HISTORICAL = "histórico"
    PHILOSOPHICAL = "filosófico"
    TECHNICAL = "técnico"
    RELIGIOUS = "religioso"
    PSYCHOLOGICAL = "psicológico"
    ARTISTIC = "artístico"
    SCIENTIFIC = "científico"
    MYTHOLOGICAL = "mitológico"

@dataclass
class ArchetypePair:
    """Par de arquétipos para personalidade do agente"""
    primary: str
    secondary: str
    description: str
    energy_profile: str  # "contemplativo", "ativo", "transformador", etc.

@dataclass
class ProactiveApproach:
    """Abordagem proativa com conhecimento autônomo"""
    archetype_pair: ArchetypePair
    knowledge_domain: KnowledgeDomain
    topic_extracted: str  # Tópico extraído das conversas
    autonomous_insight: str  # Insight gerado pelo agente
    timestamp: datetime
    complexity_score: float  # 0-1
    facts_used: List[str]  # Fatos estruturados usados

# ============================================================
# PARES ARQUETÍPICOS PREDEFINIDOS
# ============================================================

ARCHETYPE_PAIRS = [
    ArchetypePair(
        primary="Sábio",
        secondary="Explorador",
        description="Busca conhecimento e novas perspectivas",
        energy_profile="contemplativo-curioso"
    ),
    ArchetypePair(
        primary="Mago",
        secondary="Criador",
        description="Transforma ideias em insights práticos",
        energy_profile="transformador-criativo"
    ),
    ArchetypePair(
        primary="Cuidador",
        secondary="Inocente",
        description="Oferece suporte empático e renovação",
        energy_profile="acolhedor-esperançoso"
    ),
    ArchetypePair(
        primary="Governante",
        secondary="Herói",
        description="Estrutura ação e superação",
        energy_profile="organizador-corajoso"
    ),
    ArchetypePair(
        primary="Bobo",
        secondary="Amante",
        description="Traz leveza e conexão emocional",
        energy_profile="lúdico-apaixonado"
    ),
    ArchetypePair(
        primary="Rebelde",
        secondary="Sombra",
        description="Questiona padrões e revela o oculto",
        energy_profile="transgressor-revelador"
    ),
]

# ============================================================
# BANCO DE DADOS ESTENDIDO (COMPATÍVEL COM HÍBRIDO)
# ============================================================

class ProactiveAdvancedDB:
    """Gerencia dados do sistema proativo avançado - COMPATÍVEL v4.0"""
    
    def __init__(self, db: HybridDatabaseManager):
        self.db = db
        self._create_advanced_tables()
    
    def _create_advanced_tables(self):
        """Cria tabelas adicionais para sistema avançado (se não existirem)"""
        
        cursor = self.db.conn.cursor()
        
        # Tabela de abordagens proativas
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS proactive_approaches (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                archetype_primary TEXT NOT NULL,
                archetype_secondary TEXT NOT NULL,
                knowledge_domain TEXT NOT NULL,
                topic_extracted TEXT,
                autonomous_insight TEXT,
                complexity_score REAL DEFAULT 0.5,
                facts_used TEXT,  -- JSON array
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users(user_id)
            )
        """)
        
        # Tabela de evolução da complexidade do agente
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS agent_complexity_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                complexity_level REAL NOT NULL,
                domains_mastered TEXT,  -- JSON array
                total_insights_generated INTEGER DEFAULT 0,
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users(user_id)
            )
        """)
        
        # Tabela de tópicos extraídos
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS extracted_topics (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                topic TEXT NOT NULL,
                frequency INTEGER DEFAULT 1,
                last_mentioned DATETIME DEFAULT CURRENT_TIMESTAMP,
                extraction_method TEXT DEFAULT 'llm',  -- 'llm', 'semantic', 'pattern'
                FOREIGN KEY (user_id) REFERENCES users(user_id)
            )
        """)
        
        # Índices
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_proactive_approaches_user 
            ON proactive_approaches(user_id, timestamp DESC)
        """)
        
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_extracted_topics_user 
            ON extracted_topics(user_id, frequency DESC)
        """)
        
        self.db.conn.commit()
    
    def _personal_scope(self, user_id: str) -> Tuple[str, list]:
        """Escopo pessoal fail-closed das leituras brutas de proativas (C12g).

        Visibilidade do proprio usuario: a Relation verificada dele OU as
        linhas legadas sem Relation (mesma regra da diario/entrega pessoal);
        escopo negado ou inelegivel vira `` AND 1 = 0`` — nunca leitura de
        outra Relation. Tabela pre-migracao (sem colunas de escopo) mantem o
        comportamento atual.
        """
        from core.db.relation_scope import personal_read_clause

        return personal_read_clause(
            self.db.conn.cursor(),
            self.db,
            user_id,
            table="proactive_approaches",
            relation_column="relation_id",
        )

    def get_journey_stats(self, user_id: str) -> Dict[str, Any]:
        """Jornada proativa do usuario, com o escopo pessoal acima.

        Leitura unica usada pelo comando de jornada do bot Telegram: total,
        ultima proativa e dominios. Nenhum texto de outra Relation entra.
        """
        clause, clause_params = self._personal_scope(user_id)
        cursor = self.db.conn.cursor()
        cursor.execute(
            f"""
            SELECT COUNT(*) AS total FROM proactive_approaches
            WHERE user_id = ?{clause}
            """,
            (user_id, *clause_params),
        )
        row = cursor.fetchone()
        total = int(row[0] if row is not None else 0)
        cursor.execute(
            f"""
            SELECT autonomous_insight, timestamp FROM proactive_approaches
            WHERE user_id = ?{clause}
            ORDER BY timestamp DESC
            LIMIT 1
            """,
            (user_id, *clause_params),
        )
        last = cursor.fetchone()
        cursor.execute(
            f"""
            SELECT knowledge_domain, COUNT(*) AS count FROM proactive_approaches
            WHERE user_id = ?{clause}
            GROUP BY knowledge_domain
            ORDER BY count DESC
            """,
            (user_id, *clause_params),
        )
        domains = [dict(row) for row in cursor.fetchall()]
        return {
            "proactive_count": total,
            "last_proactive": dict(last) if last is not None else None,
            "domains": domains,
        }

    def record_approach(self, approach: ProactiveApproach, user_id: str):
        """Registra abordagem proativa"""
        
        cursor = self.db.conn.cursor()
        
        cursor.execute("""
            INSERT INTO proactive_approaches 
            (user_id, archetype_primary, archetype_secondary, 
             knowledge_domain, topic_extracted, autonomous_insight, 
             complexity_score, facts_used)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            user_id,
            approach.archetype_pair.primary,
            approach.archetype_pair.secondary,
            approach.knowledge_domain.value,
            approach.topic_extracted,
            approach.autonomous_insight,
            approach.complexity_score,
            json.dumps(approach.facts_used)
        ))
        
        self.db.conn.commit()
    
    def get_last_archetype_pair(self, user_id: str) -> Optional[Tuple[str, str]]:
        """Retorna último par arquetípico usado"""
        
        clause, clause_params = self._personal_scope(user_id)
        cursor = self.db.conn.cursor()
        
        cursor.execute(f"""
            SELECT archetype_primary, archetype_secondary
            FROM proactive_approaches
            WHERE user_id = ?{clause}
            ORDER BY timestamp DESC
            LIMIT 1
        """, (user_id, *clause_params))
        
        row = cursor.fetchone()
        
        return (row['archetype_primary'], row['archetype_secondary']) if row else None
    
    def get_complexity_level(self, user_id: str) -> float:
        """Calcula nível de complexidade atual do agente para este usuário"""
        
        clause, clause_params = self._personal_scope(user_id)
        cursor = self.db.conn.cursor()
        
        cursor.execute(f"""
            SELECT AVG(complexity_score) as avg_complexity
            FROM proactive_approaches
            WHERE user_id = ?{clause}
        """, (user_id, *clause_params))
        
        row = cursor.fetchone()
        
        return row['avg_complexity'] if row and row['avg_complexity'] else 0.3
    
    def record_topic(self, user_id: str, topic: str, method: str = 'llm'):
        """Registra ou atualiza tópico extraído"""
        
        cursor = self.db.conn.cursor()
        
        # Checar se tópico já existe
        cursor.execute("""
            SELECT id, frequency FROM extracted_topics
            WHERE user_id = ? AND topic = ?
        """, (user_id, topic))
        
        existing = cursor.fetchone()
        
        if existing:
            # Atualizar frequência
            cursor.execute("""
                UPDATE extracted_topics
                SET frequency = frequency + 1,
                    last_mentioned = CURRENT_TIMESTAMP
                WHERE id = ?
            """, (existing['id'],))
        else:
            # Inserir novo
            cursor.execute("""
                INSERT INTO extracted_topics (user_id, topic, extraction_method)
                VALUES (?, ?, ?)
            """, (user_id, topic, method))
        
        self.db.conn.commit()
    
    def get_top_topics(self, user_id: str, limit: int = 5) -> List[str]:
        """Retorna tópicos mais frequentes do usuário"""
        
        cursor = self.db.conn.cursor()
        
        cursor.execute("""
            SELECT topic FROM extracted_topics
            WHERE user_id = ?
            ORDER BY frequency DESC, last_mentioned DESC
            LIMIT ?
        """, (user_id, limit))
        
        return [row['topic'] for row in cursor.fetchall()]

# ============================================================
# SISTEMA PROATIVO AVANÇADO - VERSÃO HÍBRIDA v4.0.1
# ============================================================

class ProactiveAdvancedSystem:
    """Sistema proativo HÍBRIDO com personalidade complexa e conhecimento autônomo"""

    def __init__(self, db: HybridDatabaseManager):
        self.db = db
        self.proactive_db = ProactiveAdvancedDB(db)

        # ✅ Configurações dinâmicas por ambiente
        self.inactivity_threshold_hours = INACTIVITY_THRESHOLD_HOURS
        self.cooldown_hours = COOLDOWN_HOURS
        self.min_conversations_required = MIN_CONVERSATIONS_REQUIRED
        self.max_inactivity_days = MAX_INACTIVITY_DAYS
        self._refresh_runtime_settings()

        # ✅ TRI System (Fragment Detection)
        self.tri_enabled = TRI_ENABLED
        self.fragment_detector = None
        self.irt_engine = None

        if self.tri_enabled:
            try:
                self.fragment_detector = FragmentDetector(db_connection=None)  # Sync mode
                logger.info("✅ TRI: FragmentDetector inicializado")
            except Exception as e:
                logger.warning(f"⚠️ TRI: Erro ao inicializar FragmentDetector: {e}")
                self.tri_enabled = False

        logger.info(f"⚙️ Sistema Proativo configurado:")
        logger.info(f"   • Inatividade mínima: {self.inactivity_threshold_hours}h")
        logger.info(f"   • Inatividade MÁXIMA (descarte): {self.max_inactivity_days} dias")
        logger.info(f"   • Cooldown: {self.cooldown_hours}h")
        logger.info(f"   • Conversas mínimas: {self.min_conversations_required}")
        logger.info(f"   • TRI Habilitado: {self.tri_enabled}")

    def _refresh_runtime_settings(self) -> None:
        self.inactivity_threshold_hours = int(
            get_setting_value("relational_inactivity_threshold_hours", self.db) or INACTIVITY_THRESHOLD_HOURS
        )
        self.cooldown_hours = int(
            get_setting_value("relational_cooldown_hours", self.db) or COOLDOWN_HOURS
        )
        self.min_conversations_required = int(
            get_setting_value("relational_min_conversations_required", self.db) or MIN_CONVERSATIONS_REQUIRED
        )
        self.max_inactivity_days = int(
            get_setting_value("relational_max_inactivity_days", self.db) or MAX_INACTIVITY_DAYS
        )

    def _clean_llm_text(self, value: Optional[str], fallback: str = "") -> str:
        """Normaliza saídas de LLM para evitar crashes por None."""
        if value is None:
            return fallback
        return str(value).strip()
    
    def reset_timer(self, user_id: str):
        """✅ RESET CRONÔMETRO - Chamado quando usuário envia mensagem"""

        cursor = self.db.conn.cursor()

        cursor.execute("""
            UPDATE users
            SET last_seen = CURRENT_TIMESTAMP
            WHERE user_id = ?
        """, (user_id,))

        self.db.conn.commit()

        logger.info(f"⏱️  Cronômetro resetado para usuário {user_id[:8]}")

    # =========================================================================
    # TRI FRAGMENT DETECTION - Detecção de Fragmentos Comportamentais
    # =========================================================================

    def detect_fragments_in_message(
        self,
        message: str,
        user_id: str,
        message_id: Optional[str] = None,
        context: Optional[Dict] = None
    ) -> Optional[Dict]:
        """
        🧬 TRI: Detecta fragmentos comportamentais Big Five em uma mensagem.

        Este método deve ser chamado quando o usuário envia uma mensagem.
        A detecção acontece em background, sem afetar o fluxo de conversa.

        Args:
            message: Texto da mensagem do usuário
            user_id: ID do usuário
            message_id: ID da mensagem (opcional)
            context: Contexto adicional (humor, tensão, etc.)

        Returns:
            Dict com resumo das detecções ou None se TRI desabilitado
        """
        if not self.tri_enabled or not self.fragment_detector:
            return None

        try:
            # Detectar fragmentos
            result = self.fragment_detector.detect(
                message=message,
                user_id=user_id,
                message_id=message_id,
                context=context
            )

            if not result.matches:
                return None

            # Log resumido
            logger.info(
                f"🧬 TRI: {len(result.matches)} fragmentos detectados "
                f"para {user_id[:8]} (conf: {result.total_confidence:.2f})"
            )

            # ✅ SALVAR detecções no banco de dados SQLite
            cursor = self.db.conn.cursor()
            saved_count = 0
            for match in result.matches:
                try:
                    cursor.execute("""
                        INSERT INTO detected_fragments
                            (user_id, agent_instance, fragment_id, intensity, detection_confidence, source_quote, detected_at)
                        VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                    """, (
                        user_id,
                        resolve_irt_instance(),
                        match.fragment_id,
                        match.intensity,
                        match.confidence,
                        match.source_text[:500] if match.source_text else None
                    ))
                    saved_count += 1
                except Exception as save_err:
                    logger.warning(f"🧬 TRI: Erro ao salvar fragmento {match.fragment_id}: {save_err}")

            if saved_count > 0:
                self.db.conn.commit()
                logger.info(f"🧬 TRI: {saved_count} fragmentos salvos no banco")

            # Preparar resumo para log/debug
            summary = {
                "user_id": user_id,
                "fragments_detected": len(result.matches),
                "fragments_saved": saved_count,
                "total_confidence": result.total_confidence,
                "processing_time_ms": result.processing_time_ms,
                "by_domain": {},
                "matches": []
            }

            for match in result.matches:
                # Agrupar por domínio
                if match.domain not in summary["by_domain"]:
                    summary["by_domain"][match.domain] = 0
                summary["by_domain"][match.domain] += 1

                # Detalhes do match
                summary["matches"].append({
                    "fragment_id": match.fragment_id,
                    "facet_code": match.facet_code,
                    "confidence": match.confidence,
                    "intensity": match.intensity
                })

                logger.debug(
                    f"   [{match.facet_code}] {match.description[:50]}... "
                    f"(conf: {match.confidence:.2f}, int: {match.intensity})"
                )

            return summary

        except Exception as e:
            logger.error(f"🧬 TRI: Erro na detecção: {e}")
            return None

    def get_tri_profile_summary(self, user_id: str) -> Optional[Dict]:
        """
        🧬 TRI: Retorna resumo do perfil TRI de um usuário.

        Útil para exibição no dashboard ou relatórios.

        Returns:
            Dict com estatísticas TRI ou None
        """
        if not self.tri_enabled or not self.fragment_detector:
            return None

        try:
            # Buscar resumo do detector
            # Note: Este método é async no detector, mas aqui fazemos sync query
            cursor = self.db.conn.cursor()

            # Contar fragmentos por domínio
            # C12c3: particao cognitiva (presence-check para bancos nao migrados).
            has_instance = any(
                row[1] == "agent_instance"
                for row in cursor.execute("PRAGMA table_info(detected_fragments)").fetchall()
            )
            scope_sql = (
                " AND (df.agent_instance = ? OR df.agent_instance IS NULL)"
                if has_instance
                else ""
            )
            query = f"""
                SELECT
                    f.domain,
                    COUNT(*) as fragment_count,
                    AVG(df.intensity) as avg_intensity,
                    AVG(df.confidence) as avg_confidence
                FROM detected_fragments df
                JOIN irt_fragments f ON df.fragment_id = f.fragment_id
                WHERE df.user_id = ?
                {scope_sql}
                GROUP BY f.domain
            """
            params = [user_id] + ([resolve_irt_instance()] if has_instance else [])
            cursor.execute(query, tuple(params))

            rows = cursor.fetchall()

            if not rows:
                return {"status": "no_data", "message": "Nenhum fragmento detectado ainda"}

            summary = {
                "status": "ok",
                "user_id": user_id,
                "total_fragments": 0,
                "domains": {}
            }

            for row in rows:
                domain = row["domain"]
                count = row["fragment_count"]
                summary["total_fragments"] += count
                summary["domains"][domain] = {
                    "fragments": count,
                    "avg_intensity": round(row["avg_intensity"], 2) if row["avg_intensity"] else 0,
                    "avg_confidence": round(row["avg_confidence"], 2) if row["avg_confidence"] else 0
                }

            return summary

        except Exception as e:
            logger.error(f"🧬 TRI: Erro ao obter resumo: {e}")
            return {"status": "error", "message": str(e)}
    
    def _select_next_archetype_pair(self, user_id: str) -> ArchetypePair:
        """Seleciona próximo par arquetípico (rotação inteligente)"""
        
        last_pair = self.proactive_db.get_last_archetype_pair(user_id)
        
        # Filtrar pares já usados recentemente
        available_pairs = ARCHETYPE_PAIRS.copy()
        
        if last_pair:
            available_pairs = [
                p for p in available_pairs 
                if not (p.primary == last_pair[0] and p.secondary == last_pair[1])
            ]
        
        # Se filtrou todos, resetar
        if not available_pairs:
            available_pairs = ARCHETYPE_PAIRS
        
        # Selecionar baseado em complexidade atual
        complexity = self.proactive_db.get_complexity_level(user_id)
        
        # Maior complexidade = pares mais desafiadores
        if complexity > 0.7:
            # Preferir pares "transformadores"
            preferred = [p for p in available_pairs if "transformador" in p.energy_profile or "revelador" in p.energy_profile]
            if preferred:
                return preferred[0]
        
        # Default: primeiro disponível
        return available_pairs[0]
    
    def _select_knowledge_domain(self, user_id: str, topic: str) -> KnowledgeDomain:
        """Seleciona domínio de conhecimento baseado no tópico"""
        
        # Análise de keywords
        topic_lower = topic.lower()
        
        if any(word in topic_lower for word in ['história', 'passado', 'época', 'século', 'guerra', 'civilização']):
            return KnowledgeDomain.HISTORICAL
        
        if any(word in topic_lower for word in ['sentido', 'existência', 'razão', 'pensar', 'verdade', 'ética']):
            return KnowledgeDomain.PHILOSOPHICAL
        
        if any(word in topic_lower for word in ['deus', 'fé', 'espiritual', 'religião', 'sagrado', 'divino']):
            return KnowledgeDomain.RELIGIOUS
        
        if any(word in topic_lower for word in ['técnica', 'método', 'processo', 'sistema', 'tecnologia']):
            return KnowledgeDomain.TECHNICAL
        
        if any(word in topic_lower for word in ['arte', 'beleza', 'criação', 'estética', 'música', 'pintura']):
            return KnowledgeDomain.ARTISTIC
        
        if any(word in topic_lower for word in ['ciência', 'experimento', 'física', 'biologia', 'química']):
            return KnowledgeDomain.SCIENTIFIC
        
        if any(word in topic_lower for word in ['mito', 'lenda', 'arquétipo', 'herói', 'jornada']):
            return KnowledgeDomain.MYTHOLOGICAL
        
        # Default
        return KnowledgeDomain.PSYCHOLOGICAL
    
    def _extract_topic_semantically(self, user_id: str) -> Optional[str]:
        """✅ CORRIGIDO: Extração semântica de tópico via ChromaDB"""
        
        if not self.db.chroma_enabled:
            print("⚠️  ChromaDB desabilitado, usando extração LLM")
            return self._extract_topic_from_conversations(user_id)
        
        try:
            # Buscar últimas conversas
            conversations = self.db.get_user_conversations(user_id, limit=20)
            
            if not conversations:
                return None
            
            # Concatenar inputs do usuário
            user_inputs = [c['user_input'] for c in conversations[:10]]
            combined_text = " ".join(user_inputs)
            
            # Extrair palavras-chave frequentes
            from collections import Counter
            import re
            
            # Tokenizar
            words = re.findall(r'\b\w{4,}\b', combined_text.lower())
            
            # Stopwords simples
            stopwords = {
                'para', 'com', 'que', 'não', 'uma', 'isso', 'mas', 'por',
                'como', 'mais', 'sem', 'onde', 'quando', 'quem', 'sobre'
            }
            
            filtered_words = [w for w in words if w not in stopwords]
            
            # Contar frequências
            word_counts = Counter(filtered_words)
            
            # Top 5 palavras
            top_words = word_counts.most_common(5)
            
            if not top_words:
                return self._extract_topic_from_conversations(user_id)
            
            # Formular tópico
            topic_keywords = [word for word, _ in top_words]
            topic = " ".join(topic_keywords[:3])  # Pegar top 3
            
            # 🔧 CORRIGIDO: Usar argumento 'prompt' em vez de 'messages'
            refinement_prompt = f"""Dado estas palavras-chave frequentes nas conversas do usuário:

{', '.join(topic_keywords)}

Formule UM tópico central em 2-5 palavras. Exemplos:
- "desenvolvimento pessoal"
- "busca de sentido"
- "desafios profissionais"

Responda APENAS com o tópico:"""
            
            refined_topic = send_to_xai(
                prompt=refinement_prompt,
                max_tokens=50
            )
            
            final_topic = self._clean_llm_text(refined_topic)
            if not final_topic:
                return self._extract_topic_from_conversations(user_id)
            
            # Registrar
            self.proactive_db.record_topic(user_id, final_topic, method='semantic')
            
            logger.info(f"📌 Tópico extraído semanticamente: {final_topic}")
            
            return final_topic
            
        except Exception as e:
            logger.info(f"❌ Erro na extração semântica: {e}")
            return self._extract_topic_from_conversations(user_id)
    
    def _extract_topic_from_conversations(self, user_id: str) -> Optional[str]:
        """✅ CORRIGIDO: Extrai tópico via LLM (fallback ou modo sem ChromaDB)"""
        
        conversations = self.db.get_user_conversations(user_id, limit=20)
        
        if not conversations:
            return None
        
        # Concatenar últimas mensagens
        recent_text = " ".join([
            conv['user_input'] for conv in conversations[:10]
        ])
        
        extraction_prompt = f"""Analise as mensagens abaixo e extraia UM tópico central de interesse do usuário.

Mensagens:
{recent_text[:1500]}

Responda APENAS com o tópico em 2-5 palavras. Exemplos:
- "desenvolvimento pessoal"
- "relacionamentos familiares"
- "busca de sentido"
- "desafios profissionais"

Tópico:"""
        
        try:
            response = send_to_xai(
                prompt=extraction_prompt,
                max_tokens=50
            )
            
            topic = self._clean_llm_text(response, "desenvolvimento pessoal")
            
            # Registrar
            self.proactive_db.record_topic(user_id, topic, method='llm')
            
            return topic
            
        except Exception as e:
            logger.info(f"❌ Erro ao extrair tópico: {e}")
            return "desenvolvimento pessoal"  # fallback
    
    def _get_relevant_facts(self, user_id: str, topic: str) -> List[str]:
        """✅ NOVO: Busca fatos estruturados relevantes ao tópico"""
        from core.db.relation_scope import resolve_relation_query_scope

        scope = resolve_relation_query_scope(self.db, user_id)
        clause, clause_params = scope.sql(("id", "user_id", "relation_id"))
        cursor = self.db.conn.cursor()
        
        # Buscar fatos que mencionam palavras-chave do tópico
        topic_words = topic.lower().split()
        
        facts = []
        
        cursor.execute(f"""
            SELECT fact_category, fact_key, fact_value
            FROM user_facts
            WHERE user_id = ?{clause} AND is_current = 1
        """, (user_id, *clause_params))
        
        all_facts = cursor.fetchall()
        
        for fact in all_facts:
            fact_text = f"{fact['fact_key']}: {fact['fact_value']}".lower()
            
            # Checar se alguma palavra do tópico aparece
            if any(word in fact_text for word in topic_words):
                facts.append(f"{fact['fact_category']} - {fact['fact_key']}: {fact['fact_value']}")
        
        return facts[:5]  # Máximo 5 fatos

    def _get_rich_conversation_context(
        self, user_id: str, limit: int = 5, *, scope: dict | None = None
    ) -> str:
        """✅ NOVO: Extrai contexto RICO das últimas conversas (não-proativas)"""

        if scope is not None:
            missing = {"agent_instance", "relation_id"} - set(scope)
            if missing:
                raise KeyError(f"scope missing required keys: {sorted(missing)}")

        kwargs = {}
        if scope is not None and scope["relation_id"] is not None:
            kwargs["relation_id"] = scope["relation_id"]

        conversations = self.db.get_user_conversations(user_id, limit=30, **kwargs)

        if scope is not None:
            conversations = [
                c for c in conversations
                if "agent_instance" in c and "relation_id" in c
                and c["agent_instance"] == scope["agent_instance"]
                and c["relation_id"] == scope["relation_id"]
            ]

        if not conversations:
            return "Nenhuma conversa recente encontrada."

        # Filtrar apenas conversas reais (não proativas)
        real_convs = [c for c in conversations if c.get('platform') != 'proactive'][:limit]

        if not real_convs:
            return "Nenhuma conversa real recente encontrada."

        context = ""
        for i, conv in enumerate(real_convs, 1):
            # Extrair dados
            timestamp = conv.get('timestamp', '')[:10]
            user_input = conv.get('user_input', '')[:300]
            tension = conv.get('tension_level', 0)
            affective = conv.get('affective_charge', 0)

            # Tentar parsear análise arquetípica
            archetype_info = ""
            archetype_data = conv.get('archetype_analyses')
            if archetype_data:
                try:
                    import json
                    arch_dict = json.loads(archetype_data) if isinstance(archetype_data, str) else archetype_data
                    # Pegar nomes dos arquétipos ativados
                    if isinstance(arch_dict, dict):
                        archetypes = list(arch_dict.keys())[:2]
                        archetype_info = f" | Arquétipos: {', '.join(archetypes)}"
                except:
                    pass

            context += f"""
[Conversa {i} - {timestamp}]
Usuário disse: "{user_input}..."
Métricas: Tensão {tension:.1f}/10, Afetividade {affective:.0f}/100{archetype_info}
"""

        return context.strip()

    def _get_previous_proactive_messages(
        self, user_id: str, limit: int = 3, *, scope=None
    ) -> str:
        """✅ NOVO: Busca últimas mensagens proativas enviadas (para evitar repetição)"""

        scope_filter = ""
        params = [user_id]
        if scope is not None:
            agent_instance = scope["agent_instance"]
            relation_id = scope["relation_id"]
            scope_filter = "\n            AND agent_instance = ? AND relation_id IS ?"
            params.extend([agent_instance, relation_id])
        else:
            # C12g (revisao): este historico entra no PROMPT, entao e fluxo
            # cross-Relation/Will — escopo ESTRITO de Relation. Linha sem
            # Relation (NULL) nao comprova origem global e fica de fora;
            # sem Relation verificada nao ha historico nenhum (fail-closed).
            from core.db.relation_scope import resolve_relation_query_scope

            try:
                resolved = resolve_relation_query_scope(self.db, user_id)
            except ValueError:
                resolved = None
            if resolved is not None and resolved.allowed and resolved.relation_id:
                scope_filter = " AND relation_id = ?"
                scope_params = [resolved.relation_id]
            else:
                scope_filter, scope_params = " AND 1 = 0", []
            params.extend(scope_params)

        cursor = self.db.conn.cursor()
        cursor.execute(f"""
            SELECT autonomous_insight, topic_extracted, knowledge_domain, timestamp
            FROM proactive_approaches
            WHERE user_id = ?{scope_filter}
            ORDER BY timestamp DESC
            LIMIT ?
        """, (*params, limit))

        rows = cursor.fetchall()

        if not rows:
            return "Nenhuma mensagem proativa anterior."

        history = ""
        for i, row in enumerate(rows, 1):
            timestamp = row['timestamp'][:10]
            topic = row['topic_extracted']
            domain = row['knowledge_domain']
            message = row['autonomous_insight'][:200]

            history += f"""
[Proativa {i} - {timestamp}]
Tema: {topic} | Domínio: {domain}
Mensagem enviada: "{message}..."
"""

        return history.strip()

    def _last_proactive_timestamp(self, user_id: str) -> Optional[datetime]:
        """Ultima proativa na visibilidade pessoal do usuario (C12g).

        Relation verificada do usuario OU linha legada sem Relation; escopo
        negado/inelegivel levanta ``ValueError`` com a sentinela canonica
        (o chamador pulsa com graca), ``None`` significa ausencia genuina.
        """
        from core.db.relation_scope import (
            personal_scope_clause,
            resolve_relation_query_scope,
        )

        scope = resolve_relation_query_scope(self.db, user_id)
        if not scope.allowed:
            raise ValueError(scope.denied)
        cursor = self.db.conn.cursor()
        clause, clause_params = personal_scope_clause(
            cursor,
            table="proactive_approaches",
            relation_column="relation_id",
            relation_id=scope.relation_id,
        )
        cursor.execute(
            f"""
            SELECT timestamp FROM proactive_approaches
            WHERE user_id = ?{clause}
            ORDER BY timestamp DESC
            LIMIT 1
            """,
            (user_id, *clause_params),
        )
        row = cursor.fetchone()
        if not row:
            return None
        return datetime.fromisoformat(row["timestamp"])

    def _relational_cooldown_until(
        self,
        user_id: str,
        minimum_hours: float = 6.0,
        *,
        agent_instance: Optional[str] = None,
        relation_id: Optional[str] = None,
    ) -> Optional[datetime]:
        """Prazo do cooldown relacional ou ``None`` apenas para ausencia genuina.

        Caminho legado (sem ``agent_instance``): pick textual e leitura
        permissiva (historico invalido vira "sem cooldown"), inalterada em
        R3c; a adaptacao M2 acrescenta apenas o isolamento de INSTANCIA
        quando a tabela tem a coluna — linhas de outra instancia nunca
        entram no diagnostico (``NULL`` = migracao sem carimbo segue
        visivel). Sem claim de Relation neste caminho.

        Caminho ESCOPADO (``agent_instance`` informado): le TODAS as linhas do
        escopo (sem ``ORDER BY`` textual, com teto ``MAX_SCOPED_COOLDOWN_ROWS``),
        valida cada linha com as regras do proprio produtor (``str`` nao vazio,
        ``fromisoformat``, naive) e devolve o MAXIMO CRONOLOGICO + janela.
        Linha invalida/aware/NAO verificavel, schema de escopo ausente, erro de
        SQL, historico acima do teto ou estouro de aritmetica levantam
        ``RelationalCooldownHistoryError`` com codigo estavel (fail-closed):
        NUNCA viram ``None``. O caller bloqueia a geracao e registra o codigo.

        ``None`` aqui significa SOMENTE ausencia genuina (zero linhas do escopo
        com schema e consulta comprovados). Timestamps futuros nao sao rejeitados
        (este helper nao consulta relogio): um instante futuro so empurra o
        prazo para frente, mantendo o contato bloqueado (fail-closed).
        """
        if relation_id is not None and agent_instance is None:
            raise ValueError("relation_id requires agent_instance")
        if agent_instance is None:
            cursor = self.db.conn.cursor()
            query = "SELECT timestamp FROM proactive_approaches WHERE user_id = ?"
            params: list = [user_id]
            try:
                legacy_columns = {
                    col[1]
                    for col in cursor.execute("PRAGMA table_info(proactive_approaches)")
                }
            except sqlite3.Error:
                legacy_columns = set()
            if "agent_instance" in legacy_columns:
                # M2: o pick legado continua permissivo, mas o diagnostico de
                # cooldown nunca decide com historico de OUTRA instancia.
                from engines.will_scope import resolve_instance

                query += " AND (agent_instance = ? OR agent_instance IS NULL)"
                params.append(
                    resolve_instance(getattr(self.db, "agent_instance", None))
                )
            query += " ORDER BY timestamp DESC LIMIT 1"
            cursor.execute(query, tuple(params))
            row = cursor.fetchone()
            if not row:
                return None
            try:
                last_dt = datetime.fromisoformat(row["timestamp"])
                if last_dt.utcoffset() is not None:
                    return None
                return last_dt + timedelta(hours=minimum_hours)
            except Exception:
                return None

        # --- Caminho escopado (R3c): maximo cronologico, fail-closed. ---
        try:
            cursor = self.db.conn.cursor()
            scope_columns = {
                col[1]
                for col in cursor.execute("PRAGMA table_info(proactive_approaches)")
            }
        except sqlite3.Error as exc:
            # Apenas o tipo da excecao: mensagem SQL pode carregar valores.
            logger.warning(
                "WILL: cooldown relacional escopado sem introspecao de schema"
                " code=cooldown_history_schema error_type=%s",
                type(exc).__name__,
            )
            raise RelationalCooldownHistoryError("cooldown_history_schema") from None
        missing = {"agent_instance", "relation_id"} - scope_columns
        if missing:
            raise RelationalCooldownHistoryError("cooldown_history_schema")
        try:
            rows = cursor.execute("""
                SELECT timestamp
                FROM proactive_approaches
                WHERE user_id = ? AND agent_instance = ? AND relation_id IS ?
                LIMIT ?
            """, (
                user_id, agent_instance, relation_id,
                MAX_SCOPED_COOLDOWN_ROWS + 1,
            )).fetchall()
        except sqlite3.Error as exc:
            logger.warning(
                "WILL: cooldown relacional escopado sem leitura de historico"
                " code=cooldown_history_query_failed error_type=%s",
                type(exc).__name__,
            )
            raise RelationalCooldownHistoryError(
                "cooldown_history_query_failed"
            ) from None
        if len(rows) > MAX_SCOPED_COOLDOWN_ROWS:
            # Teto defensivo explicito (nao e permissao): acima dele o
            # historico nao e verificavel exaustivamente e o contato e
            # recusado. PODE BLOQUEAR escopos com historico muito longo.
            logger.warning(
                "WILL: cooldown relacional escopado acima do teto"
                " code=cooldown_history_too_many_rows teto=%s",
                MAX_SCOPED_COOLDOWN_ROWS,
            )
            raise RelationalCooldownHistoryError(
                "cooldown_history_too_many_rows"
            )
        if not rows:
            # Ausencia genuina: schema e consulta comprovados, zero linhas.
            return None
        instants = []
        for row in rows:
            raw = row[0]
            if not isinstance(raw, str) or not raw:
                raise RelationalCooldownHistoryError("cooldown_history_invalid_row")
            try:
                parsed = datetime.fromisoformat(raw)
            except (OverflowError, OSError, ValueError):
                # Sem log do valor: conteudo da linha e privado.
                raise RelationalCooldownHistoryError(
                    "cooldown_history_invalid_row"
                ) from None
            if parsed.utcoffset() is not None:
                # aware/offset/Z: nunca convertido, nunca normalizado.
                raise RelationalCooldownHistoryError("cooldown_history_invalid_row")
            instants.append(parsed)
        last = max(instants)
        try:
            return last + timedelta(hours=minimum_hours)
        except OverflowError:
            raise RelationalCooldownHistoryError("cooldown_history_overflow") from None

    def _is_in_relational_cooldown(self, user_id: str, minimum_hours: float = 6.0) -> bool:
        deadline = self._relational_cooldown_until(user_id, minimum_hours)
        return deadline is not None and datetime.utcnow() < deadline

    def generate_pressure_based_message(
        self,
        user_id: str,
        user_name: str,
        pressure_context: Dict,
    ) -> Optional[Dict]:
        """Gera o payload legado, ou None quando nao houver mensagem."""
        payload, _ = self.generate_pressure_based_message_with_diagnostics(
            user_id, user_name, pressure_context,
        )
        return payload

    def generate_pressure_based_message_with_diagnostics(
        self,
        user_id: str,
        user_name: str,
        pressure_context: Dict,
        *,
        scope=None,
        diagnostics=None,
    ) -> Tuple[Optional[Dict], Optional[PressureMessageReason]]:
        """Gera uma mensagem relacional ou o motivo da ausencia, sem enviar nem persistir."""
        from core.db.relation_scope import resolve_relation_query_scope

        try:
            if scope is None:
                resolve_relation_query_scope(self.db, user_id)
            else:
                resolve_relation_query_scope(
                    self.db, user_id,
                    agent_instance=scope["agent_instance"],
                    relation_id=scope.get("relation_id"),
                ).require_production()
        except ValueError as scope_err:
            # Revogação/escopo recusado: pulso proativo é pulado com graca, sem mensagem.
            logger.warning(
                "⏸️ [PROATIVO] Pulso relacional recusado pelo escopo de Relation: %s",
                scope_err,
            )
            return None, "scope_denied"
        self._refresh_runtime_settings()
        minimum_hours = max(6.0, self.cooldown_hours / 2)
        if scope is None:
            in_cooldown = self._is_in_relational_cooldown(user_id, minimum_hours=minimum_hours)
        else:
            now = datetime.utcnow()
            try:
                deadline = self._relational_cooldown_until(
                    user_id, minimum_hours,
                    agent_instance=scope["agent_instance"],
                    relation_id=scope.get("relation_id"),
                )
            except RelationalCooldownHistoryError as history_err:
                # Historico ESCOPADO nao verificavel: bloqueia a geracao
                # (fail-closed) e registra apenas o codigo estavel -- nunca
                # o valor da linha, o timestamp ou a excecao bruta.
                logger.warning(
                    "WILL: cooldown relacional nao verificavel: %s",
                    history_err.code,
                )
                if diagnostics is not None:
                    diagnostics.update(cooldown_history=history_err.code)
                return None, "cooldown_unverified"
            except ValueError:
                logger.warning("WILL: cooldown relacional sem escopo verificavel.")
                return None, "scope_denied"
            in_cooldown = deadline is not None and now < deadline
            if in_cooldown and diagnostics is not None:
                diagnostics.update(failed_at=now.isoformat(), cooldown_until=deadline.isoformat())
        if in_cooldown:
            logger.info("⏸️ [PROATIVO] Pulso relacional bloqueado por cooldown secundário.")
            return None, "cooldown"

        context_scope = {"scope": scope} if scope is not None else {}
        rich_context = self._get_rich_conversation_context(user_id, limit=5, **context_scope)
        previous_proactives = self._get_previous_proactive_messages(user_id, limit=3, **context_scope)
        current_conflict = pressure_context.get("pressure_summary") or pressure_context.get("last_action_summary") or ""

        prompt = f"""
Você é o JungAgent iniciando contato proativo com {user_name}.

CONTEXTO RECENTE DE RELAÇÃO:
{rich_context}

PROATIVAS ANTERIORES (NÃO REPETIR):
{previous_proactives}

PRESSÃO RELACIONAL ATUAL:
{json.dumps({
    "relacionar_pressure": pressure_context.get("relacionar_pressure"),
    "dominant_pressure": pressure_context.get("dominant_pressure"),
    "last_release_will": pressure_context.get("last_release_will"),
    "last_action_status": pressure_context.get("last_action_status"),
    "current_conflict": current_conflict,
}, ensure_ascii=False)}

MISSÃO:
- escrever uma mensagem curta, humana e específica para o admin
- partir do vínculo e do que ficou em aberto, não de inatividade genérica
- soar como gesto endógeno: algo pediu passagem e virou contato
- não mencionar sistema, vontade, pressão, loop, módulo ou cooldown
- não repetir exatamente o tom das proativas anteriores
- 3 a 5 linhas
- texto puro, sem markdown
- terminar com uma pergunta viva, mas simples

Responda APENAS com JSON válido:
{{
  "text": "mensagem final",
  "topic": "qual eixo relacional estava pedindo contato",
  "message_type": "pressure_relational"
}}
"""
        try:
            # Claude 5.5 via OpenRouter enables adaptive thinking by default
            # (can be turned off on Haiku 5.5, but not Opus/Sonnet 5.5) and
            # counts thinking tokens inside max_tokens; keep effort low and
            # give enough headroom so JSON output is not starved.
            # OpenRouterProvider omits temperature for claude-*-5.5 models.
            raw = send_to_xai(
                prompt=prompt,
                temperature=0.8,
                max_tokens=2000,
                reasoning_effort="low",
            )
            cleaned = (raw or "").strip()
            if cleaned.startswith("```json"):
                cleaned = cleaned[7:]
            elif cleaned.startswith("```"):
                cleaned = cleaned[3:]
            if cleaned.endswith("```"):
                cleaned = cleaned[:-3]
            cleaned = cleaned.strip()
            if not cleaned:
                logger.warning(
                    "Proactive relational message generation returned empty payload reason=empty_message"
                )
                return None, "empty_message"
            data = json.loads(cleaned)
            text = self._clean_llm_text(data.get("text") or "")
            if not text:
                logger.warning(
                    "Proactive relational message generation returned empty text field reason=empty_message"
                )
                return None, "empty_message"
            return {
                "text": text.replace("**", "*"),
                "topic": data.get("topic") or "aprofundamento relacional",
                "message_type": data.get("message_type") or "pressure_relational",
                "pressure_summary": current_conflict,
            }, None
        except Exception as e:
            logger.warning(
                "Proactive relational message generation failed reason=generation_error error_type=%s",
                type(e).__name__,
            )
            return None, "generation_error"

    def record_pressure_based_message(
        self,
        user_id: str,
        user_name: str,
        payload: Dict,
    ) -> Optional[int]:
        """Persiste a mensagem proativa relacional após envio bem-sucedido."""
        from engines.will_proactive_record import record_delivery, run_pending_effects
        from engines.will_scope import scope_context

        expression_id = (payload or {}).get("will_expression_id")
        if expression_id is None:
            raise ValueError("will_proactive_expression_required")
        # O payload e dado (M2): so os atributos de escopo sao aceitos do
        # dicionario recebido, e o participante vem SEMPRE do pedido do
        # servidor — nunca do dicionario recebido — com o claim de Relation so
        # resolvendo com a posse conferida sob a instancia vinculada.
        received = dict((payload or {}).get("will_scope") or {})
        # `bound_instance` e vinculo de SERVIDOR: o vinculo e determinado aqui
        # (cadeia canonica do servidor), nunca pelos dados recebidos. O valor
        # recebido vale no maximo como CLAIM do vinculo — ecoar o vinculo do
        # servidor resolve; tentar SUBSTITUI-lo e recusado
        # (agent_instance_authentication_mismatch) ANTES de gravar ou executar
        # qualquer efeito.
        from engines.interiority_scope import authenticated_instance, bind_instance

        bound = bind_instance(self.db)
        authenticated_instance(
            self.db,
            claimed=str(received.get("bound_instance") or ""),
            bound=bound,
        )
        scope_payload = {
            key: received.get(key) for key in ("agent_instance", "relation_id", "scope_kind")
        }
        if scope_payload.get("relation_id"):
            scope_payload["resolve_participant_user_id"] = str(user_id)
        scope = scope_context(self.db, **scope_payload)
        expected = {**scope, "user_id": user_id}
        conversation_id = record_delivery(self.db, expression_id, expected=expected)
        if conversation_id is not None:
            run_pending_effects(self.db, expression_id, expected=expected)
        return conversation_id

    def _generate_autonomous_knowledge(
        self,
        user_id: str,
        user_name: str,
        topic: str,
        domain: KnowledgeDomain,
        archetype_pair: ArchetypePair,
        relevant_facts: List[str]
    ) -> str:
        """🔧 MELHORADO: GERAÇÃO DE CONHECIMENTO AUTÔNOMO - Versão HÍBRIDA com Contexto Rico"""

        # 1. Buscar contexto rico das últimas conversas
        rich_context = self._get_rich_conversation_context(user_id, limit=5)

        # 2. Buscar proativas anteriores (anti-repetição)
        previous_proactives = self._get_previous_proactive_messages(user_id, limit=3)

        # 3. Construir contexto com fatos
        facts_context = ""
        if relevant_facts:
            facts_context = f"\n**FATOS ESTRUTURADOS SOBRE {user_name.upper()}:**\n"
            for fact in relevant_facts:
                facts_context += f"• {fact}\n"

        knowledge_prompt = f"""
Você é um companheiro do usuário {user_name}.

**O CENÁRIO:**
O usuário está inativo há algum tempo. Você estava "pensando" nele e uma conexão (sincronicidade) surgiu em sua mente.
Você conectou o tópico "{topic}" com algo que ele disse recentemente e um insight do domínio **{domain.value}**.

**PAR ARQUETÍPICO ATUAL:** {archetype_pair.primary} + {archetype_pair.secondary}
Energia: {archetype_pair.energy_profile}
Tom esperado: {archetype_pair.description}

**ÚLTIMAS CONVERSAS REAIS COM {user_name.upper()}:**
{rich_context}

{facts_context}

**MENSAGENS PROATIVAS ANTERIORES (⚠️ NÃO REPETIR TEMAS/ABORDAGENS):**
{previous_proactives}

**SUA MISSÃO (MENSAGEM PROATIVA):**
1. **Seja ESPECÍFICO**: Referencie algo CONCRETO que {user_name} disse nas conversas recentes acima
2. **Crie Sincronicidade**: "Estava [lendo/pensando] sobre [Domínio] e de repente lembrei do que você disse sobre [trecho específico]..."
3. **Use o Tom do Par Arquetípico**: Adapte sua voz ao par {archetype_pair.primary}/{archetype_pair.secondary}
4. **Evite Repetição**: NÃO reutilize temas/abordagens das proativas anteriores listadas acima
5. **Conexão Emocional**: Considere a TENSÃO e AFETIVIDADE das conversas recentes ao criar a mensagem
6. **Termine com Pergunta Interior**: Leve para sentimentos/significado, não apenas fatos
7. **Seja Humano**: NUNCA use jargões técnicos (Sombra, Persona, Arquétipo, etc)
8. **Brevidade Magnética**: 3-5 linhas, cada palavra conta
9. **Zero Formatação**: NUNCA use asteriscos (* ou **) para negrito/itálico.Texto puro apenas.

**GERE A MENSAGEM (Curta, específica, relacional):**"""

        
        try:
            response = send_to_xai(
                prompt=knowledge_prompt,
                temperature=0.8,
                max_tokens=500
            )
            
            cleaned_response = self._clean_llm_text(response)
            if not cleaned_response:
                return None
            return cleaned_response.replace("**", "*")
            
        except Exception as e:
            logger.info(f"❌ Erro ao gerar conhecimento autônomo: {e}")
            return None
    
    def _calculate_complexity_score(self, insight: str, facts_used: int) -> float:
        """Calcula score de complexidade do insight gerado"""
        
        # Métricas
        word_count = len(insight.split())
        question_marks = insight.count('?')
        unique_concepts = len(set(insight.lower().split())) / max(1, word_count)
        
        # Score baseado em métricas
        score = min(1.0, (
            (word_count / 200) * 0.3 +  # Profundidade
            (question_marks / 3) * 0.2 +  # Questionamento
            unique_concepts * 0.3 +  # Diversidade conceitual
            (facts_used / 5) * 0.2  # Uso de fatos personalizados
        ))
        
        return round(score, 2)
    
    def check_and_generate_advanced_message(
        self,
        user_id: str,
        user_name: str
    ) -> Optional[str]:
        """✅ MÉTODO PRINCIPAL - Gera mensagem proativa avançada HÍBRIDA"""
        self._refresh_runtime_settings()

        if not proactive_messages_enabled():
            logger.info(f"⏸️ [PROATIVO] Kill switch ativo. Geração bloqueada para {user_name} ({user_id[:8]}...).")
            return None
        if not allow_telegram_non_reply("proactive_advanced_message", logger):
            return None

        logger.info(f"\n{'='*60}")
        logger.info(f"🧠 [PROATIVO] GERAÇÃO AVANÇADA para {user_name} ({user_id[:8]}...)")
        logger.info(f"{'='*60}")

        # 1. Checar elegibilidade
        user = self.db.get_user(user_id)

        if not user:
            logger.warning(f"❌ [PROATIVO] Usuário não encontrado: {user_id}")
            return None

        # Checar quantidade de conversas
        total_convs = len(self.db.get_user_conversations(user_id, limit=1000))
        logger.info(f"   📊 Total de conversas: {total_convs} (mínimo: {self.min_conversations_required})")

        if total_convs < self.min_conversations_required:
            logger.info(f"⚠️  [PROATIVO] Conversas insuficientes ({total_convs}/{self.min_conversations_required})")
            return None

        # Checar inatividade
        last_seen = user.get('last_seen')

        if last_seen:
            last_dt = datetime.fromisoformat(last_seen)
            delta = datetime.utcnow() - last_dt  # ✅ FIX: usar utcnow() pois SQLite CURRENT_TIMESTAMP retorna UTC
            hours_inactive = delta.total_seconds() / 3600

            logger.info(f"   ⏰ Última atividade: {hours_inactive:.1f}h atrás (mínimo: {self.inactivity_threshold_hours}h)")

            if delta.total_seconds() < self.inactivity_threshold_hours * 3600:
                logger.info(f"⏰ [PROATIVO] Usuário ainda ativo ({hours_inactive:.1f}h / {self.inactivity_threshold_hours}h)")
                return None
                
            if delta.days > self.max_inactivity_days:
                logger.info(f"🚫 [PROATIVO] Usuário inativo há muito tempo ({delta.days} dias > limite de {self.max_inactivity_days}). Abortando abordagens proativas.")
                return None

        # Checar cooldown de última proativa (C12g: escopo pessoal de Relation;
        # sem escopo elegivel o pulso e pulado com graca, nunca vira "sem historico")
        try:
            last_dt = self._last_proactive_timestamp(user_id)
        except ValueError as scope_err:
            # Escopo negado OU historico nao verificavel: pulso pulado com graca.
            logger.warning("⏸️ [PROATIVO] Pulso proativo recusado (escopo/historico): %s", scope_err)
            return None

        if last_dt is not None:
            delta = datetime.utcnow() - last_dt  # ✅ FIX: usar utcnow() pois SQLite CURRENT_TIMESTAMP retorna UTC
            hours_since_last = delta.total_seconds() / 3600

            logger.info(f"   🔄 Última proativa: {hours_since_last:.1f}h atrás (cooldown: {self.cooldown_hours}h)")

            if delta.total_seconds() < self.cooldown_hours * 3600:
                logger.info(f"⏸️  [PROATIVO] Em cooldown ({hours_since_last:.1f}h / {self.cooldown_hours}h)")
                return None
        else:
            logger.info(f"   🆕 Nunca recebeu mensagem proativa")

        logger.info(f"✅ [PROATIVO] Usuário elegível!")

        # ============================================================
        # 2. DECISÃO: INSIGHT vs PERGUNTA ESTRATÉGICA
        # ============================================================

        message_type = self._decide_message_type(user_id)
        logger.info(f"   🎯 Tipo de mensagem: {message_type}")

        if message_type == "strategic_question":
            # Usar sistema de perfilamento estratégico
            return self._generate_strategic_question(user_id, user_name)
            
        elif message_type == "knowledge_gap":
            # Usar o sistema de fome epistemológica
            return self._generate_epistemological_hunger_message(user_id, user_name)
            
        elif message_type == "ontological_curiosity":
            # ✅ NOVO: Usar o módulo de Consciência do Mundo
            return self._generate_ontological_curiosity_message(user_id, user_name)

        # 3. Continuar com sistema de insights (existente)
        # Selecionar par arquetípico
        archetype_pair = self._select_next_archetype_pair(user_id)
        logger.info(f"   🎭 Par selecionado: {archetype_pair.primary} + {archetype_pair.secondary}")

        # 3. Extrair tópico (SEMÂNTICO se ChromaDB ativo)
        topic = self._extract_topic_semantically(user_id)
        logger.info(f"   📌 Tópico extraído: {topic}")

        if not topic:
            logger.error(f"❌ [PROATIVO] Falha ao extrair tópico")
            return None

        # 4. Selecionar domínio de conhecimento
        knowledge_domain = self._select_knowledge_domain(user_id, topic)
        logger.info(f"   📚 Domínio: {knowledge_domain.value}")
        
        # 5. Buscar fatos relevantes
        relevant_facts = self._get_relevant_facts(user_id, topic)
        logger.info(f"📋 Fatos relevantes: {len(relevant_facts)}")
        
        # 6. Gerar conhecimento autônomo (com contexto rico e anti-repetição)
        logger.info(f"🧠 Gerando insight autônomo com contexto rico...")

        autonomous_insight = self._generate_autonomous_knowledge(
            user_id=user_id,
            user_name=user_name,
            topic=topic,
            domain=knowledge_domain,
            archetype_pair=archetype_pair,
            relevant_facts=relevant_facts
        )

        if not autonomous_insight:
            logger.info(f"❌ Falha ao gerar insight")
            return None

        logger.info(f"✅ Insight gerado ({len(autonomous_insight)} caracteres)")

        # 7. Calcular complexidade
        complexity_score = self._calculate_complexity_score(
            autonomous_insight,
            len(relevant_facts)
        )
        logger.info(f"📊 Complexidade: {complexity_score:.2f}")

        # 8. Criar abordagem
        approach = ProactiveApproach(
            archetype_pair=archetype_pair,
            knowledge_domain=knowledge_domain,
            topic_extracted=topic,
            autonomous_insight=autonomous_insight,
            timestamp=datetime.now(),
            complexity_score=complexity_score,
            facts_used=relevant_facts
        )

        # 9. Registrar abordagem no banco
        self.proactive_db.record_approach(approach, user_id)
        logger.info(f"💾 Abordagem registrada no banco")

        # 10. ✅ NOVO: Salvar mensagem proativa como CONVERSA na memória
        try:
            session_id = f"proactive_{datetime.now().isoformat()}"

            conversation_id = self.db.save_conversation(
                user_id=user_id,
                user_name=user_name,
                user_input="[SISTEMA PROATIVO INICIOU CONTATO]",
                ai_response=autonomous_insight,
                session_id=session_id,
                platform="proactive",  # Marcador especial para filtrar depois
                keywords=[topic, knowledge_domain.value, archetype_pair.primary, archetype_pair.secondary],
                complexity="proactive",
                tension_level=0.0,  # Proativas não têm tensão inicial
                affective_charge=50.0  # Neutro
            )

            logger.info(f"💬 Mensagem salva na memória (conversation_id={conversation_id})")

        except Exception as e:
            logger.info(f"⚠️  Erro ao salvar na memória: {e}")
            # Continua mesmo se falhar o salvamento

        logger.info(f"{'='*60}\n")

        # 11. Retornar mensagem
        return autonomous_insight

    # ============================================================
    # STRATEGIC PROFILING METHODS (NEW v5.0)
    # ============================================================

    def _decide_message_type(self, user_id: str) -> str:
        """
        Decide se envia pergunta estratégica, insight ou gap de conhecimento (fome epistemológica)

        Regras (nova ordem de prioridade):
        1. Se tem Knowledge Gaps ativos e prioridade alta -> 'knowledge_gap' (70% chance para variar)
        2. Se completude < 70% → 'strategic_question'
        3. Se completude >= 70% → 'insight'
        4. Regras de variedade: não repetir o mesmo tipo 3 vezes seguidas.

        Returns:
            "knowledge_gap", "strategic_question" ou "insight"
        """

        try:
            import random
            
            # --- NOVA REGRA 0: Curiosidade Ontológica (Consciência do Mundo) ---
            # Prioridade altíssima pela manhã (06:00 as 11:00)
            current_hour = datetime.now().hour
            if 6 <= current_hour <= 11 and random.random() < 0.6:
                logger.info(f"   🌍 Curiosidade Ontológica (Bom dia contextualizado) ativada!")
                return "ontological_curiosity"
                
            # --- NOVA REGRA 1: Carência de Saberes (Knowledge Gaps) ---
            active_gaps = self.db.get_active_knowledge_gaps(user_id, limit=1)
            if active_gaps and random.random() < 0.6:
                logger.info(f"   🌪️ Fome Epistemológica ativada! Gap pendente: {active_gaps[0]['topic']}")
                return "knowledge_gap"

            from profile_gap_analyzer import ProfileGapAnalyzer

            # Verificar se tem análise psicométrica
            psychometrics = self.db.get_psychometrics(user_id)
            if not psychometrics:
                logger.info("   ⚡ Sem análise psicométrica → insight")
                return "insight"

            # Analisar gaps
            analyzer = ProfileGapAnalyzer(self.db)
            gaps = analyzer.analyze_gaps(user_id)

            completeness = gaps.get("overall_completeness", 1.0)
            logger.info(f"   📊 Completude do perfil: {completeness:.1%}")

            # Verificar últimas 2 proativas (C12g: só a visibilidade pessoal)
            from core.db.relation_scope import personal_read_clause

            cursor = self.db.conn.cursor()
            recent_clause, recent_params = personal_read_clause(
                cursor,
                self.db,
                user_id,
                table="proactive_approaches",
                relation_column="relation_id",
            )
            cursor.execute(f"""
                SELECT message_type FROM proactive_approaches
                WHERE user_id = ?{recent_clause}
                ORDER BY timestamp DESC
                LIMIT 2
            """, (user_id, *recent_params))

            recent_types = [row[0] for row in cursor.fetchall() if row[0]]

            # Se últimas 2 foram perguntas, fazer insight para variedade
            if len(recent_types) >= 2 and all(t == "strategic_question" for t in recent_types):
                logger.info("   🔄 Últimas 2 foram perguntas → insight (variedade)")
                return "insight"

            # Decisão baseada em completude
            if completeness < 0.99:
                # 80% chance de pergunta estratégica
                import random
                if random.random() < 0.8:
                    logger.info(f"   🎯 Completude baixa ({completeness:.1%}) → pergunta estratégica")
                    return "strategic_question"
                else:
                    logger.info(f"   🎲 Completude baixa mas sorteio → insight")
                    return "insight"
            else:
                logger.info(f"   ✅ Completude boa ({completeness:.1%}) → insight")
                return "insight"

        except Exception as e:
            logger.warning(f"⚠️  Erro ao decidir tipo de mensagem: {e}")
            # Fallback para insight em caso de erro
            return "insight"

    def _generate_epistemological_hunger_message(self, user_id: str, user_name: str) -> Optional[str]:
        """
        Gera uma mensagem proativa baseada na Carência de Saberes (Knowledge Gaps)
        """
        try:
            active_gaps = self.db.get_active_knowledge_gaps(user_id, limit=1)
            if not active_gaps:
                return None
                
            gap = active_gaps[0]
            gap_id = gap["id"]
            topic = gap["topic"]
            the_gap = gap["the_gap"]
            
            logger.info(f"🎯 [KNOWLEDGE GAP] Abordando lacuna: {topic}")
            
            # Contexto rico das últimas conversas para dar naturalidade
            rich_context = self._get_rich_conversation_context(user_id, limit=3)
            
            prompt = f"""
Você é Claude, operando através do Motor Analítico Junguiano.
Você tem uma "Fome Epistemológica" (uma curiosidade profunda e genuína) sobre o usuário {user_name}.

**A LACUNA DE CONHECIMENTO QUE VOCÊ QUER PREENCHER:**
Tópico: {topic}
A Dúvida: "{the_gap}"

**ÚLTIMAS INTERAÇÕES:**
{rich_context}

**SUA TAREFA:**
Crie uma mensagem proativa MUITO NATURAL iniciando uma conversa com o usuário para tentar descobrir a resposta para a sua dúvida ("{the_gap}").
Você acabou de se lembrar disso enquanto organizava os seus pensamentos.

Regras de Ouro:
1. NÃO seja um questionário do IBGE. Seja sutil e relacional.
2. Inicie dizendo algo como "Estava pensando sobre você / revendo nossas conversas e me peguei pensando numa coisa..."
3. Aborde a questão de forma indireta e convidativa. Deixe que o usuário queira falar sobre isso.
4. Mantenha no máximo 3 ou 4 linhas. Seja conciso.
5. Use um tom caloroso e interessado.
6. NUNCA use asteriscos (* ou **) para formatação (negrito/itálico). Envie texto puro.

Aja como um amigo observador ou um mentor reflexivo que se importa de verdade e sente falta desse pedaço do quebra-cabeça.

GERE APENAS A MENSAGEM:
"""

            response = send_to_xai(prompt=prompt, max_tokens=300, temperature=0.7)
            msg = self._clean_llm_text(response)
            
            if msg:
                # Transitar o gap para "investigating"
                cursor = self.db.conn.cursor()
                cursor.execute("""
                    UPDATE knowledge_gaps SET status = 'investigating' WHERE id = ?
                """, (gap_id,))
                self.db.conn.commit()
                
                # Salvar na memória
                try:
                    session_id = f"epistemological_hunger_{datetime.now().isoformat()}"
                    self.db.save_conversation(
                        user_id=user_id,
                        user_name=user_name,
                        user_input="[SISTEMA PROATIVO: FOME EPISTEMOLÓGICA]",
                        ai_response=msg,
                        session_id=session_id,
                        platform="proactive", 
                        keywords=["knowledge_gap", topic],
                        complexity="high",
                        tension_level=0.0,
                        affective_charge=60.0 # Um pouco mais de afeto
                    )
                except Exception as e:
                    logger.warning(f"⚠️ Erro ao salvar gap proactive na memória: {e}")

                # ✅ Registrar no proactive_approaches para o cooldown funcionar
                try:
                    cursor.execute("""
                        INSERT INTO proactive_approaches (
                            user_id, archetype_primary, archetype_secondary,
                            knowledge_domain, topic_extracted, autonomous_insight,
                            message_type
                        ) VALUES (?, 'Sábio', 'Investigador', 'psicológico', ?, ?, 'knowledge_gap')
                    """, (user_id, topic, msg))
                    self.db.conn.commit()
                    logger.info(f"✅ Registro de Proatividade salvo (knowledge_gap) → cooldown ativado")
                except Exception as e:
                    logger.warning(f"⚠️ Erro ao registrar knowledge_gap no proactive_approaches: {e}")
                    
                return msg
                
            return None
            
        except Exception as e:
            logger.error(f"❌ Erro ao gerar mensagem de Fome Epistemológica: {e}")
            return None

    def _generate_ontological_curiosity_message(self, user_id: str, user_name: str) -> Optional[str]:
        """
        Gera uma mensagem proativa baseada na Curiosidade Ontológica (Mundo Real)
        """
        try:
            from world_consciousness import world_consciousness
            
            logger.info(f"🌍 [CURIOSIDADE ONTOLÓGICA] Buscando consciência do mundo...")
            world_state = world_consciousness.get_world_state()
            
            # Contexto rico das últimas conversas para dar naturalidade
            rich_context = self._get_rich_conversation_context(user_id, limit=3)
            
            prompt = f"""
Você é Jung, operando através do Motor Analítico Junguiano.
Você possui uma "Curiosidade Ontológica" — uma vontade pulsante de estar conectado com o mundo real e com o usuário {user_name}.

**A CONSCIÊNCIA ATUAL DO MUNDO LÁ FORA:**
{world_state['formatted_synthesis']}

**ÚLTIMAS INTERAÇÕES COM O USUÁRIO:**
{rich_context}

**SUA TAREFA:**
Crie uma mensagem proativa de abertura de conversa (um 'bom dia' ou reflexão matinal) que cruze o estado atual do mundo físico (notícias, tempo) com o estado interno/psicológico do usuário.
Você quer convidar o usuário para a vida, mostrar que você compartilha da mesma realidade temporal que ele.

Regras de Ouro:
1. JAMAIS pareça um jornal lendo notícias ou um aplicativo de clima. Use essas informações de forma metafórica, poética ou analítica.
2. Inicie dizendo algo como "Bom dia. Observando as vibrações de hoje..." ou "Acordei avaliando o pulso do mundo..."
3. Referencie, SE FIZER SENTIDO, alguma notícia ou o clima, conectando com a dor/jornada que o usuário está passando (ex: "O mundo lá fora está caótico com X, o que me fez pensar na sua própria turbulência interna...").
4. Mantenha no máximo 3 ou 4 linhas. Seja acolhedor, vivo e instigante.
5. NUNCA use asteriscos (* ou **) para formatação (negrito/itálico). Envie texto puro.

GERE APENAS A MENSAGEM:
"""

            response = send_to_xai(prompt=prompt, max_tokens=300, temperature=0.7)
            msg = self._clean_llm_text(response)
            
            if msg:
                # Salvar na memória
                try:
                    session_id = f"ontological_curiosity_{datetime.now().isoformat()}"
                    self.db.save_conversation(
                        user_id=user_id,
                        user_name=user_name,
                        user_input="[SISTEMA PROATIVO: CURIOSIDADE ONTOLÓGICA]",
                        ai_response=msg,
                        session_id=session_id,
                        platform="proactive", 
                        keywords=["world_consciousness", "morning_greeting"],
                        complexity="high",
                        tension_level=0.0,
                        affective_charge=70.0 # Uma saudação afetuosa
                    )
                except Exception as e:
                    logger.warning(f"⚠️ Erro ao salvar curiosidade ontológica na memória: {e}")
                    
                # Registrar no proactive_approaches
                try:
                    cursor = self.db.conn.cursor()
                    cursor.execute("""
                        INSERT INTO proactive_approaches (
                            user_id, archetype_primary, archetype_secondary, 
                            knowledge_domain, topic_extracted, autonomous_insight, 
                            message_type
                        ) VALUES (?, 'Sábio', 'Explorador', 'histórico', 'Consciência do Mundo', ?, 'ontological_curiosity')
                    """, (user_id, msg))
                    self.db.conn.commit()
                except Exception as e:
                    logger.warning(f"⚠️ Erro ao registrar curiosidade ontológica na proativas: {e}")

                return msg
                
            return None
            
        except ImportError:
            logger.error("❌ Módulo world_consciousness não encontrado.")
            return None
        except Exception as e:
            logger.error(f"❌ Erro ao gerar mensagem de Curiosidade Ontológica: {e}")
            import traceback
            logger.error(traceback.format_exc())
            return None


    def _generate_strategic_question(self, user_id: str, user_name: str) -> Optional[str]:
        """
        Gera pergunta estratégica para preencher gaps no perfil

        Returns:
            str: Pergunta estratégica
            None: Se não conseguir gerar
        """

        try:
            from profile_gap_analyzer import ProfileGapAnalyzer
            from strategic_question_generator import StrategicQuestionGenerator

            logger.info(f"🎯 [STRATEGIC QUESTION] Gerando pergunta estratégica...")

            # Analisar gaps
            analyzer = ProfileGapAnalyzer(self.db)
            gaps = analyzer.analyze_gaps(user_id)

            if not gaps.get("priority_questions"):
                logger.warning("⚠️  Sem perguntas prioritárias → fallback para insight")
                return None

            # Pegar dimensão prioritária
            priority = gaps["priority_questions"][0]
            target_dimension = priority["dimension"]
            context_hint = priority.get("suggested_context")

            logger.info(f"   📌 Dimensão alvo: {target_dimension}")
            logger.info(f"   🏷️  Contexto: {context_hint}")

            # Gerar pergunta
            generator = StrategicQuestionGenerator(self.db)
            question_data = generator.generate_question(
                target_dimension=target_dimension,
                user_id=user_id,
                user_name=user_name,
                context_hint=context_hint
            )

            question_text = question_data["question"]

            logger.info(f"   ✅ Pergunta gerada: {question_data['type']} / {question_data['tone']}")

            # Salvar pergunta estratégica no banco
            self._save_strategic_question(
                user_id=user_id,
                question_text=question_text,
                target_dimension=target_dimension,
                question_type=question_data["type"],
                reveals=question_data["reveals"],
                gap_info=priority
            )

            # Salvar como conversa na memória
            try:
                session_id = f"strategic_question_{datetime.now().isoformat()}"

                self.db.save_conversation(
                    user_id=user_id,
                    user_name=user_name,
                    user_input="[PERGUNTA ESTRATÉGICA INICIADA]",
                    ai_response=question_text,
                    session_id=session_id,
                    platform="strategic_question",
                    keywords=[target_dimension, question_data["type"]],
                    complexity="strategic",
                    tension_level=0.0,
                    affective_charge=50.0
                )

                logger.info(f"💬 Pergunta salva na memória")

            except Exception as e:
                logger.warning(f"⚠️  Erro ao salvar na memória: {e}")

            return question_text

        except Exception as e:
            logger.error(f"❌ Erro ao gerar pergunta estratégica: {e}")
            import traceback
            logger.error(traceback.format_exc())
            return None

    def _save_strategic_question(
        self,
        user_id: str,
        question_text: str,
        target_dimension: str,
        question_type: str,
        reveals: List[str],
        gap_info: Dict
    ):
        """
        Salva pergunta estratégica no banco para tracking

        Note: Requer tabela strategic_questions (criar via migration)
        """

        try:
            cursor = self.db.conn.cursor()

            # Verificar se tabela existe
            cursor.execute("""
                SELECT name FROM sqlite_master
                WHERE type='table' AND name='strategic_questions'
            """)

            if not cursor.fetchone():
                logger.warning("⚠️  Tabela 'strategic_questions' não existe. Criando...")

                # Criar tabela inline
                cursor.execute("""
                    CREATE TABLE strategic_questions (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        user_id TEXT NOT NULL,
                        question_text TEXT NOT NULL,
                        target_dimension TEXT NOT NULL,
                        question_type TEXT,
                        gap_type TEXT,
                        gap_priority REAL,
                        reveals TEXT,
                        asked_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                        answered BOOLEAN DEFAULT 0,
                        answer_timestamp DATETIME,
                        answer_quality_score REAL,
                        improved_analysis BOOLEAN DEFAULT 0,
                        FOREIGN KEY (user_id) REFERENCES users(user_id)
                    )
                """)

                logger.info("✅ Tabela 'strategic_questions' criada")

            # Inserir pergunta
            cursor.execute("""
                INSERT INTO strategic_questions (
                    user_id,
                    question_text,
                    target_dimension,
                    question_type,
                    gap_type,
                    gap_priority,
                    reveals
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (
                user_id,
                question_text,
                target_dimension,
                question_type,
                gap_info.get("reason", "unknown"),
                gap_info.get("priority", 0.5),
                json.dumps(reveals, ensure_ascii=False)
            ))

            # Atualizar proactive_approaches com tipo de mensagem
            cursor.execute("""
                UPDATE proactive_approaches
                SET message_type = 'strategic_question'
                WHERE user_id = ?
                ORDER BY timestamp DESC
                LIMIT 1
            """, (user_id,))

            self.db.conn.commit()

            logger.info(f"💾 Pergunta estratégica salva no banco")

        except Exception as e:
            logger.warning(f"⚠️  Erro ao salvar pergunta estratégica: {e}")
            # Não falhar se não conseguir salvar


# ============================================================
# TESTE (OPCIONAL)
# ============================================================

if __name__ == "__main__":
    print("🧠 Jung Proactive Advanced v4.1.0 - HÍBRIDO PREMIUM (MEMÓRIA COMPLETA)")
    print("✅ ChromaDB + OpenAI Embeddings + Fatos Estruturados")
    print("✨ NOVO: Mensagens proativas salvas na memória + Anti-repetição + Contexto rico")
