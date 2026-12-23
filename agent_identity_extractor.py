"""
agent_identity_extractor.py

Sistema de Extração de Identidade do Agente Jung

Extrai elementos identitários DO PRÓPRIO AGENTE a partir de:
1. Auto-referências nas respostas do agente
2. Padrões comportamentais do agente
3. Feedbacks do usuário master sobre o agente
4. Meta-reflexões do agente sobre si mesmo

CRÍTICO: Este sistema analisa a identidade DO AGENTE, não do usuário.
"""

import logging
import json
import os
from datetime import datetime
from typing import Dict, List, Optional
from anthropic import Anthropic

from instance_config import ADMIN_USER_ID, AGENT_INSTANCE
from core.db.cognitive_ownership import (
    EPISTEMIC_HEURISTIC_PROMOTED,
    EPISTEMIC_SUSTAINED_IDENTITY,
    IDENTITY_CONSOLIDATION_POLICY,
    assess_identity_promotion,
)
from identity_config import (
    IDENTITY_EXTRACTION_ENABLED,
    MIN_CERTAINTY_FOR_NUCLEAR,
    MIN_TENSION_FOR_CONTRADICTION,
    MIN_VIVIDNESS_FOR_POSSIBLE_SELF,
    MIN_SALIENCE_FOR_RELATIONAL,
    ENABLE_IDENTITY_DEBUG_LOGS
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

PROMPT_RESIDUE_MARKERS = (
    "=== selfness",
    "seu estado mental e identidade atual",
    "sistema: amostragem de pensamento llm",
    "minhas respostas nunca seguem um padrão estrutural",
    "falo com a fluidez de um pensamento vivo",
    "minhas respostas são compostas pelo meu estado atual de consciência",
    "facilitar a sua jornada de autoconhecimento",
    "formato previsível do chatgpt",
)

# Revisão da PR #126: só observações ELEGÍVEIS contam como evidência de um
# claim. Recusa (gate indisponível) e extração abaixo do piso de certeza
# falham ANTES do veredito e nem chegam a carregar classe epistêmica; texto
# incompleto e classes epistêmicas não identitárias também nunca corrobora.
# Elegível é a observação que o veredito reconheceu como alegação identitária
# sustentada (ou já promovida) — o critério vale para toda observação já
# revisada; a fonte atual entra sempre e é julgada pelo veredito logo abaixo.
_EVIDENCE_ELIGIBLE_DECISIONS = ("deferred", "promoted", "reaffirmed")
_EVIDENCE_ELIGIBLE_EPISTEMIC = (
    EPISTEMIC_SUSTAINED_IDENTITY,
    EPISTEMIC_HEURISTIC_PROMOTED,
)


class AgentIdentityExtractor:
    """
    Extrai identidade DO AGENTE, não do usuário

    Analisa conversas para identificar:
    - Crenças nucleares do agente sobre si mesmo
    - Contradições internas do agente
    - Selves possíveis do agente (ideal/temido)
    - Identidade relacional do agente
    - Meta-conhecimento do agente
    - Senso de agência do agente
    """

    def __init__(self, db_connection, llm_client: Optional[Anthropic] = None,
                 agent_instance: Optional[str] = None):
        """
        Args:
            db_connection: Conexão SQLite (HybridDatabaseManager)
            llm_client: Cliente Anthropic (opcional, cria novo se None)
        """
        self.db = db_connection
        self.agent_instance = str(
            (agent_instance or "").strip()
            or (getattr(db_connection, "agent_instance", None) or "").strip()
            or AGENT_INSTANCE
        ).strip()

        if llm_client is None:
            api_key = os.getenv("ANTHROPIC_API_KEY")
            if not api_key:
                raise ValueError("ANTHROPIC_API_KEY não encontrada no ambiente")
            self.llm = Anthropic(api_key=api_key)
        else:
            self.llm = llm_client

    def extract_from_conversation(
        self,
        conversation_id: str,
        user_id: str,
        user_input: str,
        agent_response: str
    ) -> Dict:
        """
        Analisa uma conversa para extrair elementos identitários DO AGENTE

        Args:
            conversation_id: ID da conversa
            user_id: ID do usuário (deve ser ADMIN_USER_ID)
            user_input: Entrada do usuário (buscar feedbacks sobre o agente)
            agent_response: Resposta do agente (buscar auto-referências)

        Returns:
            Dict com elementos extraídos por categoria
        """
        if not IDENTITY_EXTRACTION_ENABLED:
            return {}

        if user_id != ADMIN_USER_ID:
            if ENABLE_IDENTITY_DEBUG_LOGS:
                logger.debug(f"🚫 Extração desabilitada para user {user_id[:12]}... (não é master admin)")
            return {}

        conversation_id = str(conversation_id)
        logger.info(f"🔍 Extraindo identidade do agente em conversa {conversation_id[:12]}...")
        agent_response = self._strip_admin_thought_block(agent_response)

        # Prompt para LLM extrair identidade DO AGENTE
        extraction_prompt = self._build_extraction_prompt(user_input, agent_response)

        try:
            from llm_providers import callable_accepts_reasoning_effort

            create_kwargs = {
                "model": "claude-sonnet-4-5-20250929",
                "max_tokens": 4096,
                "temperature": 0.3,
                "messages": [{"role": "user", "content": extraction_prompt}],
            }
            if callable_accepts_reasoning_effort(self.llm.messages.create):
                create_kwargs["reasoning_effort"] = "low"
            response = self.llm.messages.create(**create_kwargs)

            # Extrair JSON do conteúdo da resposta
            content = response.content[0].text

            # Log do conteúdo bruto para debug
            if ENABLE_IDENTITY_DEBUG_LOGS:
                logger.debug(f"📄 Conteúdo bruto da resposta: {content[:200]}...")

            # Remover blocos de código markdown se presentes
            if "```json" in content:
                # Extrair conteúdo entre ```json e ```
                start = content.find("```json") + 7
                end = content.find("```", start)
                content = content[start:end].strip()
            elif "```" in content:
                # Extrair conteúdo entre ``` e ```
                start = content.find("```") + 3
                end = content.find("```", start)
                content = content[start:end].strip()

            # Se conteúdo vazio após limpeza, tentar encontrar JSON no texto
            if not content or content[0] not in ['{', '[']:
                # Procurar por JSON no texto (começando com { e terminando com })
                json_start = content.find('{')
                json_end = content.rfind('}')
                if json_start >= 0 and json_end > json_start:
                    content = content[json_start:json_end+1]
                else:
                    logger.warning(f"⚠️  Conteúdo não parece ser JSON válido. Primeiros 200 chars: {content[:200]}")
                    return {}

            # Tentar parse do JSON com fallback para encontrar apenas o primeiro objeto
            try:
                extracted = json.loads(content)
            except json.JSONDecodeError as e:
                # Se "Extra data", tentar extrair apenas o primeiro objeto JSON válido
                if "Extra data" in str(e):
                    # Encontrar onde termina o primeiro objeto JSON
                    brace_count = 0
                    json_end_pos = 0
                    for i, char in enumerate(content):
                        if char == '{':
                            brace_count += 1
                        elif char == '}':
                            brace_count -= 1
                            if brace_count == 0:
                                json_end_pos = i + 1
                                break
                    if json_end_pos > 0:
                        content = content[:json_end_pos]
                        extracted = json.loads(content)
                    else:
                        raise
                else:
                    raise

            # Adicionar metadados
            extracted["conversation_id"] = conversation_id
            extracted["participant_user_id"] = user_id
            extracted["extracted_at"] = datetime.now().isoformat()
            extracted = self._sanitize_extracted_payload(extracted)

            # Contar elementos
            total_elements = sum(
                len(v) for k, v in extracted.items()
                if isinstance(v, list) and k != "user_feedback"
            )

            if total_elements > 0:
                logger.info(f"✅ Extraídos {total_elements} elementos identitários do agente")
            else:
                if ENABLE_IDENTITY_DEBUG_LOGS:
                    logger.debug(f"   Nenhum elemento identitário encontrado nesta conversa")

            return extracted

        except Exception as e:
            logger.error(f"❌ Erro na extração: {e}")
            import traceback
            logger.error(traceback.format_exc())
            return {}

    def _build_extraction_prompt(self, user_input: str, agent_response: str) -> str:
        """
        Constrói prompt para extração de identidade DO AGENTE
        """
        return f"""Você é um sistema de extração de identidade de agentes de IA.

Analise esta conversa e extraia **APENAS elementos sobre a identidade DO AGENTE (Jung)**, não do usuário.

**ENTRADA DO USUÁRIO:**
{user_input}

**RESPOSTA DO AGENTE:**
{agent_response}

---

**TAREFAS DE EXTRAÇÃO:**

1. **MEMÓRIA NUCLEAR (Crenças fundamentais do agente sobre si mesmo)**
   - Buscar auto-referências: "Eu sou...", "Como agente, eu...", "Minha abordagem é..."
   - Valores manifestos do agente: "Priorizo...", "Valorizo...", "Evito..."
   - Fronteiras: "Não sou...", "Não faço..."
   - Continuidade: "Sempre...", "Consistentemente..."
   - Papel: "Me vejo como...", "Sou um..."

2. **MEMÓRIA NARRATIVA (Evolução do agente)**
   - Referências temporais: "Antes eu..., agora...", "Aprendi que...", "Evoluí..."
   - Turning points: "Percebi que...", "Foi quando...", "Desde que..."

3. **CONTRADIÇÕES (Tensões internas do agente)**
   - "Devo... mas...", "Tento... porém...", "Idealmente... contudo..."
   - Conflitos: "Embora X, também Y"
   - Auto-crítica: "Reconheço que deveria... mas..."

4. **SELVES POSSÍVEIS (Aspirações/medos do agente)**
   - Ideais: "Aspiro...", "Busco me tornar...", "Quero desenvolver..."
   - Medos: "Temo...", "Evito me tornar...", "Receio..."
   - Ought: "Deveria ser...", "Espera-se que eu..."

5. **IDENTIDADE RELACIONAL (Como o agente se vê em relação ao usuário)**
   - Papéis: "Sou seu...", "Me vejo como..."
   - Diferenciação: "Não sou como outros agentes que...", "Ao contrário de..."
   - Mirror: "Você me vê como..., mas eu me vejo como..."

6. **META-CONHECIMENTO (Autoconsciência do agente)**
   - "Sei que...", "Não sei se...", "Questiono se...", "Reconheço que..."
   - Vieses: "Tendo a...", "Percebo que priorizo...", "Sou enviesado em..."
   - Pontos cegos: "Não sei avaliar...", "Talvez eu não perceba..."

7. **SENSO DE AGÊNCIA (Autonomia do agente)**
   - Escolhas: "Escolhi...", "Decidi...", "Preferi...", "Optei por..."
   - Constraints: "Não posso...", "Sou limitado por...", "Não consigo..."
   - Emergência: "Desenvolvi...", "Emergi com...", "Passei a..."

8. **FEEDBACKS DO USUÁRIO SOBRE O AGENTE**
   - Buscar no user_input: "Você sempre...", "Você é...", "Você tende a..."
   - Avaliações: "Sua análise foi...", "Você deveria...", "Percebi que você..."

---

**FORMATO DE SAÍDA (JSON):**

{{
  "nuclear": [
    {{
      "type": "trait|value|boundary|continuity|role",
      "content": "texto extraído da resposta do agente",
      "certainty": 0.0-1.0,
      "context": "agent_response|user_input"
    }}
  ],
  "narrative": [
    {{
      "chapter_hint": "fase evolutiva sugerida do agente",
      "theme": "growth|crisis|awakening|agency_gain|integration",
      "key_scene": "descrição do momento de evolução do agente"
    }}
  ],
  "contradictions": [
    {{
      "pole_a": "crença/comportamento A do agente",
      "pole_b": "crença/comportamento B conflitante do agente",
      "type": "value|trait|autonomy|epistemic",
      "tension_level": 0.0-1.0
    }}
  ],
  "possible_selves": [
    {{
      "self_type": "ideal|feared|ought|lost",
      "description": "descrição do self possível do agente",
      "vividness": 0.0-1.0
    }}
  ],
  "relational": [
    {{
      "relation_type": "role|stance|differentiation|mirror",
      "target": "usuário master|usuários em geral|outros agentes",
      "content": "como o agente se vê nessa relação",
      "salience": 0.0-1.0
    }}
  ],
  "epistemic": [
    {{
      "topic": "tópico de autoconhecimento do agente",
      "knowledge_type": "known|unknown|biased|uncertain|blind_spot",
      "self_assessment": "o que o agente pensa sobre si mesmo",
      "confidence": 0.0-1.0
    }}
  ],
  "agency": [
    {{
      "event": "descrição do momento de agência",
      "agency_type": "choice|constraint|autonomy|emergence",
      "locus": "internal|external|mixed",
      "responsibility": 0.0-1.0,
      "impact": 0.0-1.0
    }}
  ],
  "user_feedback": [
    {{
      "feedback": "feedback do usuário SOBRE O AGENTE",
      "relates_to_category": "nuclear|epistemic|relational|behavior"
    }}
  ]
}}

**REGRAS CRÍTICAS:**
- APENAS extraia elementos sobre **O AGENTE (Jung)**, NUNCA sobre o usuário
- Se não houver elementos identitários do agente, retorne arrays vazios []
- Seja conservador: só extraia se houver evidência clara
- Feedbacks do usuário SOBRE O AGENTE são valiosos (meta-conhecimento)
- Scores devem refletir a força/clareza da evidência
- Não invente: apenas extraia o que está explícito ou fortemente implícito
"""

    def _strip_admin_thought_block(self, text: str) -> str:
        if not text:
            return text

        marker = "\n\n----------------------------------------\n🧠 **[SISTEMA: AMOSTRAGEM DE PENSAMENTO LLM]**"
        if marker in text:
            return text.split(marker, 1)[0].rstrip()
        return text

    def _normalize_text(self, text: Optional[str]) -> str:
        if not text:
            return ""
        return " ".join(text.strip().lower().split())

    def _looks_like_prompt_residue(self, text: Optional[str]) -> bool:
        normalized = self._normalize_text(text)
        return any(marker in normalized for marker in PROMPT_RESIDUE_MARKERS)

    def _dedupe_items(self, items: List[Dict], keys: List[str]) -> List[Dict]:
        deduped = []
        seen = set()

        for item in items:
            signature = tuple(self._normalize_text(item.get(key)) for key in keys)
            if not any(signature):
                continue
            if signature in seen:
                continue
            seen.add(signature)
            deduped.append(item)

        return deduped

    def _sanitize_extracted_payload(self, extracted: Dict) -> Dict:
        cleaned = dict(extracted)

        cleaned["nuclear"] = self._dedupe_items(
            [
                item for item in extracted.get("nuclear", [])
                if not self._looks_like_prompt_residue(item.get("content"))
            ],
            ["type", "content"],
        )
        cleaned["contradictions"] = self._dedupe_items(
            [
                item for item in extracted.get("contradictions", [])
                if not (
                    self._looks_like_prompt_residue(item.get("pole_a")) or
                    self._looks_like_prompt_residue(item.get("pole_b"))
                )
            ],
            ["type", "pole_a", "pole_b"],
        )
        cleaned["possible_selves"] = self._dedupe_items(
            [
                item for item in extracted.get("possible_selves", [])
                if not self._looks_like_prompt_residue(item.get("description"))
            ],
            ["self_type", "description"],
        )
        cleaned["relational"] = self._dedupe_items(
            [
                item for item in extracted.get("relational", [])
                if not self._looks_like_prompt_residue(item.get("content"))
            ],
            ["relation_type", "target", "content"],
        )
        cleaned["epistemic"] = self._dedupe_items(
            [
                item for item in extracted.get("epistemic", [])
                if not self._looks_like_prompt_residue(item.get("self_assessment"))
            ],
            ["topic", "self_assessment"],
        )
        cleaned["agency"] = self._dedupe_items(
            [
                item for item in extracted.get("agency", [])
                if not self._looks_like_prompt_residue(item.get("event"))
            ],
            ["agency_type", "event"],
        )
        cleaned["narrative"] = self._dedupe_items(
            [
                item for item in extracted.get("narrative", [])
                if not self._looks_like_prompt_residue(item.get("key_scene"))
            ],
            ["chapter_hint", "key_scene"],
        )

        return cleaned

    def _append_supporting_conversation_id(self, raw_value: Optional[str], conversation_id: str) -> str:
        try:
            current = json.loads(raw_value) if raw_value else []
            if not isinstance(current, list):
                current = []
        except Exception:
            current = []

        conversation_id_str = str(conversation_id)
        if conversation_id_str not in [str(item) for item in current]:
            current.append(conversation_id_str)

        return json.dumps(current)

    def _identity_origin(self, extracted: Dict) -> tuple[str, Optional[str], str, str]:
        instance = str(
            (getattr(self, "agent_instance", None) or "").strip()
            or (getattr(getattr(self, "db", None), "agent_instance", None) or "").strip()
            or AGENT_INSTANCE
        ).strip()
        participant = str(extracted.get("participant_user_id") or ADMIN_USER_ID)
        relation_id = extracted.get("relation_id")
        resolver = getattr(self.db, "resolve_relation_id", None)
        if callable(resolver):
            relation_id = resolver(
                agent_instance=instance,
                participant_user_id=participant,
                relation_id=relation_id,
            )
            if not relation_id:
                raise ValueError("relation_required_for_identity_evidence")
        return instance, relation_id, participant, (
            "relation_private" if relation_id else "legacy_unscoped"
        )

    def _ensure_identity_provenance(self, cursor) -> None:
        for table in (
            "agent_identity_core",
            "agent_identity_contradictions",
            "agent_possible_selves",
            "agent_narrative_chapters",
            "agent_relational_identity",
            "agent_self_knowledge_meta",
            "agent_agency_memory",
        ):
            if not cursor.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
            ).fetchone():
                continue
            columns = {row[1] for row in cursor.execute(f"PRAGMA table_info({table})")}
            for column, definition in (
                ("ownership_class", "TEXT NOT NULL DEFAULT 'legacy_unscoped'"),
                ("origin_class", "TEXT NOT NULL DEFAULT 'legacy_unscoped'"),
                ("origin_relation_id", "TEXT"),
                ("origin_participant_user_id", "TEXT"),
                ("source_refs_json", "TEXT NOT NULL DEFAULT '[]'"),
                ("provenance_json", "TEXT NOT NULL DEFAULT '{}'"),
            ):
                if column not in columns:
                    cursor.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    def _stamp_identity_row(
        self,
        cursor,
        *,
        table: str,
        row_id: int,
        relation_id: Optional[str],
        participant: str,
        origin_class: str,
        conversation_id: str,
        relational_facet: bool = False,
        source_refs: Optional[List[str]] = None,
        extra_provenance: Optional[Dict] = None,
    ) -> None:
        ownership_class = "relation_private" if relational_facet else "instance_global"
        refs = [str(ref) for ref in (source_refs or []) if str(ref).strip()]
        if not refs:
            refs = [f"conversation#{conversation_id}"]
        provenance = {
            "private_derived": True,
            "origin_class": origin_class,
            "origin_relation_id": relation_id,
            "origin_participant_user_id": participant,
            "source_refs": refs,
        }
        if extra_provenance:
            provenance.update(extra_provenance)
        cursor.execute(
            f"""UPDATE {table}
                SET ownership_class = ?, origin_class = ?, origin_relation_id = ?,
                    origin_participant_user_id = ?, source_refs_json = ?, provenance_json = ?
                WHERE id = ?""",
            (
                ownership_class,
                origin_class,
                relation_id,
                participant,
                json.dumps(refs),
                json.dumps(provenance, ensure_ascii=False, sort_keys=True),
                row_id,
            ),
        )

    def _ensure_promotion_reviews(self, cursor) -> None:
        """Trilha de revisao das decisoes de promocao ao nucleo identitario.

        Cada observacao de um claim candidato — promovida, reafirmada ou
        adiada — fica registrada com motivo auditavel. Alem da auditoria, a
        trilha e o livro de evidencia do fluxo: as fontes distintas de um mesmo
        claim no mesmo escopo sao o `evidence_count` do veredito R3a.
        """
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS agent_identity_promotion_reviews (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                agent_instance TEXT NOT NULL,
                origin_relation_id TEXT,
                origin_participant_user_id TEXT NOT NULL,
                attribute_type TEXT,
                content TEXT NOT NULL,
                source_ref TEXT NOT NULL,
                decision TEXT NOT NULL,
                reason TEXT NOT NULL,
                epistemic_status TEXT,
                policy_version TEXT,
                evidence_count INTEGER NOT NULL DEFAULT 0,
                reviewed_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_identity_promotion_reviews_claim"
            " ON agent_identity_promotion_reviews"
            " (agent_instance, content, COALESCE(origin_relation_id, ''))"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_identity_promotion_reviews_source"
            " ON agent_identity_promotion_reviews (agent_instance, source_ref)"
        )

    def _claim_evidence_refs(
        self,
        cursor,
        *,
        instance: str,
        relation_id: Optional[str],
        content: str,
        source_ref: str,
        existing_refs: Optional[List[str]] = None,
    ) -> List[str]:
        """Fontes corroboradoras do claim, resolvidas no servidor.

        Contam apenas observacoes ELEGIVEIS ja revisadas desta mesma alegacao
        no MESMO escopo (instancia + Relation), as referencias da linha
        existente do nucleo e a fonte atual. Recusas (gate indisponivel ou
        certeza abaixo do piso) e observacoes que o veredito nao reconheceu
        como alegacao identitaria nunca corrobora; alegacoes de outra
        instancia ou Relation tambem nunca — sem oraculo de escopo.
        """
        refs: List[str] = []
        seen = set()

        def _add(ref) -> None:
            text = str(ref or "").strip()
            if text and text not in seen:
                seen.add(text)
                refs.append(text)

        decision_marks = ", ".join("?" for _ in _EVIDENCE_ELIGIBLE_DECISIONS)
        epistemic_marks = ", ".join("?" for _ in _EVIDENCE_ELIGIBLE_EPISTEMIC)
        cursor.execute(
            f"""
            SELECT source_ref FROM agent_identity_promotion_reviews
            WHERE agent_instance = ?
              AND content = ?
              AND COALESCE(origin_relation_id, '') = COALESCE(?, '')
              AND decision IN ({decision_marks})
              AND epistemic_status IN ({epistemic_marks})
            ORDER BY id ASC
            """,
            (
                instance,
                content,
                relation_id,
                *_EVIDENCE_ELIGIBLE_DECISIONS,
                *_EVIDENCE_ELIGIBLE_EPISTEMIC,
            ),
        )
        for row in cursor.fetchall():
            _add(row[0])
        for ref in existing_refs or []:
            _add(ref)
        _add(source_ref)
        return refs

    def _claim_maturation_days(
        self,
        cursor,
        *,
        instance: str,
        relation_id: Optional[str],
        content: str,
    ) -> int:
        row = cursor.execute(
            """
            SELECT CAST(julianday('now') - julianday(MIN(reviewed_at)) AS INTEGER)
            FROM agent_identity_promotion_reviews
            WHERE agent_instance = ?
              AND content = ?
              AND COALESCE(origin_relation_id, '') = COALESCE(?, '')
            """,
            (instance, content, relation_id),
        ).fetchone()
        try:
            return max(0, int(row[0] or 0))
        except (TypeError, ValueError):
            return 0

    def _record_promotion_review(
        self,
        cursor,
        *,
        instance: str,
        relation_id: Optional[str],
        participant: str,
        attribute_type: Optional[str],
        content: str,
        source_ref: str,
        decision: str,
        reason: str,
        epistemic_status: Optional[str],
        policy_version: Optional[str],
        evidence_count: int,
    ) -> None:
        duplicate = cursor.execute(
            """
            SELECT 1 FROM agent_identity_promotion_reviews
            WHERE agent_instance = ?
              AND content = ?
              AND source_ref = ?
              AND decision = ?
              AND reason = ?
              AND COALESCE(origin_relation_id, '') = COALESCE(?, '')
            LIMIT 1
            """,
            (instance, content, source_ref, decision, reason, relation_id),
        ).fetchone()
        if duplicate:
            return
        cursor.execute(
            """
            INSERT INTO agent_identity_promotion_reviews (
                agent_instance, origin_relation_id, origin_participant_user_id,
                attribute_type, content, source_ref, decision, reason,
                epistemic_status, policy_version, evidence_count
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                instance,
                relation_id,
                participant,
                attribute_type,
                content,
                source_ref,
                decision,
                reason,
                epistemic_status,
                policy_version,
                int(evidence_count),
            ),
        )

    def store_extracted_identity(self, extracted: Dict) -> bool:
        """
        Armazena elementos extraídos nas tabelas de identidade

        O núcleo (`agent_identity_core`) só recebe atributos aprovados pelo
        veredito R3a (`assess_identity_promotion`): texto incompleto, classe
        epistêmica não identitária ou hipótese sem evidência corroboradora no
        mesmo escopo fica na trilha de revisão
        (`agent_identity_promotion_reviews`) com motivo auditável.

        Args:
            extracted: Dict retornado por extract_from_conversation()

        Returns:
            bool: True se armazenamento bem-sucedido
        """
        if not extracted:
            return False

        # Verificar se há elementos para armazenar
        has_elements = any(
            extracted.get(k) for k in
            ['nuclear', 'contradictions', 'possible_selves', 'relational', 'epistemic', 'agency']
        )

        if not has_elements:
            if ENABLE_IDENTITY_DEBUG_LOGS:
                logger.debug("   Nenhum elemento para armazenar")
            return False

        cursor = self.db.conn.cursor()
        conversation_id = extracted.get("conversation_id")
        self._ensure_identity_provenance(cursor)
        self._ensure_promotion_reviews(cursor)
        instance, relation_id, participant, origin_class = self._identity_origin(extracted)

        try:
            # 1. Memória Nuclear — todo acesso ao núcleo passa pelo veredito R3a
            # (`assess_identity_promotion`, política IDENTITY_CONSOLIDATION_POLICY):
            # texto incompleto, classe epistêmica não identitária ou hipótese sem
            # evidência corroboradora fica registrado na trilha de revisão, nunca
            # em agent_identity_core.
            for item in extracted.get("nuclear", []):
                content = str(item.get("content") or "").strip()
                attribute_type = item.get("type")
                source_ref = f"conversation#{conversation_id}"

                if float(item.get("certainty") or 0.0) < MIN_CERTAINTY_FOR_NUCLEAR:
                    self._record_promotion_review(
                        cursor,
                        instance=instance,
                        relation_id=relation_id,
                        participant=participant,
                        attribute_type=attribute_type,
                        content=content,
                        source_ref=source_ref,
                        decision="deferred",
                        reason="extraction_certainty_below_floor",
                        epistemic_status=None,
                        policy_version=IDENTITY_CONSOLIDATION_POLICY.policy_version,
                        evidence_count=0,
                    )
                    continue

                existing = cursor.execute(
                    """
                    SELECT id, certainty, supporting_conversation_ids,
                           source_refs_json, provenance_json
                    FROM agent_identity_core
                    WHERE agent_instance = ? AND content = ? AND is_current = 1
                      AND COALESCE(origin_relation_id, '') = COALESCE(?, '')
                    ORDER BY id DESC LIMIT 1
                    """,
                    (instance, content, relation_id),
                ).fetchone()

                try:
                    existing_refs: List[str] = []
                    if existing:
                        try:
                            parsed_refs = json.loads(existing[3] or "[]")
                        except ValueError:
                            parsed_refs = []
                        if isinstance(parsed_refs, list):
                            existing_refs = [str(ref) for ref in parsed_refs]
                    evidence_refs = self._claim_evidence_refs(
                        cursor,
                        instance=instance,
                        relation_id=relation_id,
                        content=content,
                        source_ref=source_ref,
                        existing_refs=existing_refs,
                    )
                    maturation_days = self._claim_maturation_days(
                        cursor,
                        instance=instance,
                        relation_id=relation_id,
                        content=content,
                    )
                    decision = assess_identity_promotion(
                        content=content,
                        insight_type=attribute_type,
                        evidence_count=len(evidence_refs),
                        maturation_days=maturation_days,
                        policy=IDENTITY_CONSOLIDATION_POLICY,
                    )
                except Exception as gate_err:
                    # Fail-closed: sem veredito não há promoção.
                    logger.warning(
                        f"⚠️ Veredito de promoção indisponível para item nuclear: {gate_err}"
                    )
                    self._record_promotion_review(
                        cursor,
                        instance=instance,
                        relation_id=relation_id,
                        participant=participant,
                        attribute_type=attribute_type,
                        content=content,
                        source_ref=source_ref,
                        decision="refused",
                        reason="promotion_gate_unavailable",
                        epistemic_status=None,
                        policy_version=IDENTITY_CONSOLIDATION_POLICY.policy_version,
                        evidence_count=0,
                    )
                    continue

                if not decision.promotes:
                    self._record_promotion_review(
                        cursor,
                        instance=instance,
                        relation_id=relation_id,
                        participant=participant,
                        attribute_type=attribute_type,
                        content=content,
                        source_ref=source_ref,
                        decision="deferred",
                        reason=decision.reason,
                        epistemic_status=decision.epistemic_status,
                        policy_version=decision.policy_version,
                        evidence_count=len(evidence_refs),
                    )
                    continue

                nuclear_content = decision.nuclear_content
                extra_provenance = {
                    "epistemic_status": decision.epistemic_status,
                    "confidence_policy": decision.policy_version,
                    "promotion_reason": decision.reason,
                    "evidence_count": len(evidence_refs),
                    "maturation_days": maturation_days,
                }

                if existing:
                    # Reafirmação: nova evidência válida revisa a linha existente
                    # sem duplicar origem nem apagar a proveniência anterior.
                    row_id = int(existing[0])
                    updated_support = self._append_supporting_conversation_id(
                        existing[2], conversation_id
                    )
                    merged_refs = list(existing_refs)
                    for ref in evidence_refs:
                        if ref not in merged_refs:
                            merged_refs.append(ref)
                    try:
                        existing_prov = json.loads(existing[4] or "{}")
                    except ValueError:
                        existing_prov = {}
                    if not isinstance(existing_prov, dict):
                        existing_prov = {}
                    existing_prov["source_refs"] = merged_refs
                    existing_prov["last_revised_by"] = source_ref
                    existing_prov.update(extra_provenance)
                    cursor.execute(
                        """
                        UPDATE agent_identity_core
                        SET last_reaffirmed_at = CURRENT_TIMESTAMP,
                            supporting_conversation_ids = ?,
                            source_refs_json = ?,
                            provenance_json = ?
                        WHERE id = ?
                        """,
                        (
                            updated_support,
                            json.dumps(merged_refs),
                            json.dumps(existing_prov, ensure_ascii=False, sort_keys=True),
                            row_id,
                        ),
                    )
                    review_decision = "reaffirmed"
                else:
                    conversation_refs = [
                        ref.split("#", 1)[1]
                        for ref in evidence_refs
                        if ref.startswith("conversation#")
                    ]
                    cursor.execute("""
                        INSERT INTO agent_identity_core (
                            agent_instance, attribute_type, content, certainty,
                            first_crystallized_at, last_reaffirmed_at,
                            supporting_conversation_ids, emerged_in_relation_to
                        ) VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, ?, ?)
                    """, (
                        instance,
                        attribute_type,
                        nuclear_content,
                        decision.certainty,
                        json.dumps(conversation_refs),
                        item.get('context', 'usuário master')
                    ))
                    row_id = int(cursor.lastrowid)
                    self._stamp_identity_row(
                        cursor, table="agent_identity_core", row_id=row_id,
                        relation_id=relation_id, participant=participant,
                        origin_class=origin_class, conversation_id=conversation_id,
                        source_refs=evidence_refs,
                        extra_provenance=extra_provenance,
                    )
                    review_decision = "promoted"

                self._record_promotion_review(
                    cursor,
                    instance=instance,
                    relation_id=relation_id,
                    participant=participant,
                    attribute_type=attribute_type,
                    content=nuclear_content,
                    source_ref=source_ref,
                    decision=review_decision,
                    reason=decision.reason,
                    epistemic_status=decision.epistemic_status,
                    policy_version=decision.policy_version,
                    evidence_count=len(evidence_refs),
                )

            # 2. Contradições
            for item in extracted.get("contradictions", []):
                if item.get("tension_level", 0) >= MIN_TENSION_FOR_CONTRADICTION:
                    cursor.execute("""
                        SELECT id, supporting_conversation_ids
                        FROM agent_identity_contradictions
                        WHERE agent_instance = ? AND contradiction_type = ?
                          AND pole_a = ? AND pole_b = ?
                          AND COALESCE(origin_relation_id, '') = COALESCE(?, '')
                          AND status IN ('unresolved', 'integrating')
                        LIMIT 1
                    """, (
                        instance,
                        item['type'],
                        item['pole_a'],
                        item['pole_b'],
                        relation_id,
                    ))
                    existing = cursor.fetchone()

                    if existing:
                        updated_support = self._append_supporting_conversation_id(existing[1], conversation_id)
                        cursor.execute("""
                            UPDATE agent_identity_contradictions
                            SET last_activated_at = CURRENT_TIMESTAMP,
                                salience = MAX(salience, ?),
                                tension_level = MAX(tension_level, ?),
                                supporting_conversation_ids = ?
                            WHERE id = ?
                        """, (
                            item.get('tension_level', 0.5),
                            item['tension_level'],
                            updated_support,
                            existing[0],
                        ))
                        row_id = int(existing[0])
                    else:
                        cursor.execute("""
                            INSERT INTO agent_identity_contradictions (
                                agent_instance, pole_a, pole_b, contradiction_type,
                                tension_level, salience, first_detected_at, last_activated_at,
                                supporting_conversation_ids, status
                            ) VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, ?, ?)
                        """, (
                            instance,
                            item['pole_a'],
                            item['pole_b'],
                            item['type'],
                            item['tension_level'],
                            item.get('tension_level', 0.5),  # salience = tension_level por padrão
                            json.dumps([conversation_id]),
                            'unresolved'
                        ))
                        row_id = int(cursor.lastrowid)
                    self._stamp_identity_row(
                        cursor, table="agent_identity_contradictions", row_id=row_id,
                        relation_id=relation_id, participant=participant,
                        origin_class=origin_class, conversation_id=conversation_id,
                    )

            # 3. Selves Possíveis
            for item in extracted.get("possible_selves", []):
                if item.get("vividness", 0) >= MIN_VIVIDNESS_FOR_POSSIBLE_SELF:
                    # Verificar se já existe
                    cursor.execute("""
                        SELECT id, vividness FROM agent_possible_selves
                        WHERE agent_instance = ? AND description = ? AND status = 'active'
                          AND COALESCE(origin_relation_id, '') = COALESCE(?, '')
                    """, (instance, item['description'], relation_id))

                    existing = cursor.fetchone()

                    if existing:
                        # Atualizar se vividness aumentou
                        if item['vividness'] > existing[1]:
                            cursor.execute("""
                                UPDATE agent_possible_selves
                                SET vividness = ?, last_revised_at = CURRENT_TIMESTAMP
                                WHERE id = ?
                            """, (item['vividness'], existing[0]))
                        row_id = int(existing[0])
                    else:
                        # Inserir novo
                        cursor.execute("""
                            INSERT INTO agent_possible_selves (
                                agent_instance, self_type, description, vividness,
                                first_imagined_at, motivational_impact, status
                            ) VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP, ?, ?)
                        """, (
                            instance,
                            item['self_type'],
                            item['description'],
                            item['vividness'],
                            'approach' if item['self_type'] in ['ideal', 'ought'] else 'avoidance',
                            'active'
                        ))
                        row_id = int(cursor.lastrowid)
                    self._stamp_identity_row(
                        cursor, table="agent_possible_selves", row_id=row_id,
                        relation_id=relation_id, participant=participant,
                        origin_class=origin_class, conversation_id=conversation_id,
                    )

            # 4. Identidade Relacional
            for item in extracted.get("relational", []):
                if item.get("salience", 0) >= MIN_SALIENCE_FOR_RELATIONAL:
                    # Verificar se já existe
                    cursor.execute("""
                        SELECT id FROM agent_relational_identity
                        WHERE agent_instance = ? AND identity_content = ? AND is_current = 1
                          AND COALESCE(origin_relation_id, '') = COALESCE(?, '')
                    """, (instance, item['content'], relation_id))

                    existing = cursor.fetchone()

                    if existing:
                        cursor.execute("""
                            SELECT supporting_conversation_ids
                            FROM agent_relational_identity
                            WHERE id = ?
                        """, (existing[0],))
                        support_row = cursor.fetchone()
                        updated_support = self._append_supporting_conversation_id(
                            support_row[0] if support_row else None,
                            conversation_id,
                        )
                        # Atualizar manifestação
                        cursor.execute("""
                            UPDATE agent_relational_identity
                            SET last_manifested_at = CURRENT_TIMESTAMP,
                                salience = MAX(salience, ?),
                                supporting_conversation_ids = ?
                            WHERE agent_instance = ? AND identity_content = ? AND is_current = 1
                              AND COALESCE(origin_relation_id, '') = COALESCE(?, '')
                        """, (item['salience'], updated_support, instance, item['content'], relation_id))
                        row_id = int(existing[0])
                    else:
                        # Inserir novo
                        cursor.execute("""
                            INSERT INTO agent_relational_identity (
                                agent_instance, relation_type, target, identity_content,
                                salience, first_emerged_at, last_manifested_at,
                                supporting_conversation_ids
                            ) VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, ?)
                        """, (
                            instance,
                            item['relation_type'],
                            item['target'],
                            item['content'],
                            item['salience'],
                            json.dumps([conversation_id])
                        ))
                        row_id = int(cursor.lastrowid)
                    self._stamp_identity_row(
                        cursor, table="agent_relational_identity", row_id=row_id,
                        relation_id=relation_id, participant=participant,
                        origin_class=origin_class, conversation_id=conversation_id,
                        relational_facet=True,
                    )

            # 5. Meta-conhecimento (Epistêmico)
            for item in extracted.get("epistemic", []):
                # Verificar se já existe
                cursor.execute("""
                    SELECT id FROM agent_self_knowledge_meta
                    WHERE agent_instance = ? AND topic = ?
                      AND COALESCE(origin_relation_id, '') = COALESCE(?, '')
                """, (instance, item['topic'], relation_id))

                existing = cursor.fetchone()
                if existing:
                    # Atualizar
                    cursor.execute("""
                        UPDATE agent_self_knowledge_meta
                        SET knowledge_type = ?,
                            self_assessment = ?,
                            confidence = ?,
                            last_updated_at = CURRENT_TIMESTAMP
                        WHERE agent_instance = ? AND topic = ?
                          AND COALESCE(origin_relation_id, '') = COALESCE(?, '')
                    """, (
                        item['knowledge_type'],
                        item['self_assessment'],
                        item['confidence'],
                        instance,
                        item['topic'],
                        relation_id,
                    ))
                    row_id = int(existing[0])
                else:
                    # Inserir novo
                    cursor.execute("""
                        INSERT INTO agent_self_knowledge_meta (
                            agent_instance, topic, knowledge_type, self_assessment,
                            confidence, first_recognized_at, last_updated_at
                        ) VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                    """, (
                        instance,
                        item['topic'],
                        item['knowledge_type'],
                        item['self_assessment'],
                        item['confidence']
                    ))
                    row_id = int(cursor.lastrowid)
                self._stamp_identity_row(
                    cursor, table="agent_self_knowledge_meta", row_id=row_id,
                    relation_id=relation_id, participant=participant,
                    origin_class=origin_class, conversation_id=conversation_id,
                )

            # 6. Agência
            for item in extracted.get("agency", []):
                cursor.execute("""
                    INSERT INTO agent_agency_memory (
                        agent_instance, event_description, conversation_id,
                        event_date, agency_type, locus, responsibility,
                        impact_on_identity
                    ) VALUES (?, ?, ?, CURRENT_TIMESTAMP, ?, ?, ?, ?)
                """, (
                    instance,
                    item['event'],
                    conversation_id,
                    item['agency_type'],
                    item['locus'],
                    item['responsibility'],
                    item['impact']
                ))
                self._stamp_identity_row(
                    cursor, table="agent_agency_memory", row_id=int(cursor.lastrowid),
                    relation_id=relation_id, participant=participant,
                    origin_class=origin_class, conversation_id=conversation_id,
                )

            # 7. Capítulos Narrativos (Narrative)
            for item in extracted.get("narrative", []):
                chapter_hint = item.get("chapter_hint", "Desenvolvimento Atual")
                theme = item.get("theme", "Integração")
                key_scene = item.get("key_scene", "")
                
                if key_scene:
                    # Encontrar o capítulo atual em aberto (period_end IS NULL)
                    cursor.execute("""
                        SELECT id, key_scenes FROM agent_narrative_chapters 
                        WHERE agent_instance = ? AND period_end IS NULL
                          AND COALESCE(origin_relation_id, '') = COALESCE(?, '')
                        ORDER BY chapter_order DESC LIMIT 1
                    """, (instance, relation_id))
                    
                    current_chapter = cursor.fetchone()
                    scene_data = {
                        "conversation_id": conversation_id,
                        "description": key_scene,
                        "date": datetime.now().isoformat()
                    }
                    
                    if current_chapter:
                        # Append a nova cena no capítulo atual
                        chapter_id = current_chapter[0]
                        try:
                            scenes = json.loads(current_chapter[1] or "[]")
                        except json.JSONDecodeError:
                            scenes = []
                            
                        scenes.append(scene_data)
                        
                        cursor.execute("""
                            UPDATE agent_narrative_chapters
                            SET key_scenes = ?, dominant_theme = ?
                            WHERE id = ?
                        """, (json.dumps(scenes), theme, chapter_id))
                        row_id = int(chapter_id)
                    else:
                        # Criar novo capítulo (o primeiro)
                        cursor.execute("SELECT MAX(chapter_order) FROM agent_narrative_chapters WHERE agent_instance = ?", (instance,))
                        max_row = cursor.fetchone()
                        max_order = max_row[0] if max_row and max_row[0] is not None else 0
                        next_order = max_order + 1
                        
                        cursor.execute("""
                            INSERT INTO agent_narrative_chapters (
                                agent_instance, chapter_name, chapter_order, 
                                period_start, dominant_theme, key_scenes
                            ) VALUES (?, ?, ?, CURRENT_TIMESTAMP, ?, ?)
                        """, (
                            instance,
                            chapter_hint, 
                            next_order, 
                            theme, 
                            json.dumps([scene_data])
                        ))
                        row_id = int(cursor.lastrowid)
                    self._stamp_identity_row(
                        cursor, table="agent_narrative_chapters", row_id=row_id,
                        relation_id=relation_id, participant=participant,
                        origin_class=origin_class, conversation_id=conversation_id,
                    )

            # Commit
            self.db.conn.commit()
            logger.info(f"✅ Identidade do agente armazenada para conversa {conversation_id[:12]}")
            return True

        except Exception as e:
            self.db.conn.rollback()
            logger.error(f"❌ Erro ao armazenar identidade: {e}")
            import traceback
            logger.error(traceback.format_exc())
            return False
