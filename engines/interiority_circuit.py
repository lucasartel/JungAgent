"""Circuito minimo local de interioridade (M1, Secao 5.1 do documento mestre).

Fluxo demonstrado: experiencia de teste autorizada -> questao viva ->
canto/contracanto/coro -> persistencia -> consulta contextual e revisao.

Reuso seletivo do inventario M0 (`docs/M0_INVENTARIO_NUCLEO_REUTILIZAVEL.md`):

* **R1 (questoes)**: registro, estados e transicoes motivadas e versionadas
  (CAS) vao direto para `core/db/knowledge_questions` — nenhum ciclo de vida
  novo e criado; motivo so nos destinos de `_REASON_ALWAYS` ou em reabertura
  (Secao 3.2 do contrato M0).
* **R1 (ancoras/proveniencia)**: `core/db/knowledge_question_anchors` e
  `core/db/cognitive_provenance` decidem sustentacao e proveniencia; experiencia
  sem ancora valida e recusada (``source_refs_required``).
* **R1 (leitura viva)**: `context.retrieve` reusa `search_knowledge_questions`
  (leitura pura) e o escopo fail-closed de `question_read_scope`
  (`engines/interiority_context.py`).
* **Ruminacao**: as vozes ancoram material de ruminacao pelos prefixos
  canonicos `rumination_fragment#id`/`rumination_insight#id` e a ausencia de
  sintese segue a regra da ruminacao — tensao aberta continua aberta.

Contrato local (versao `0.1`, rascunho; congelamento em `1.0` e proposto na
revisao deste corte, nunca declarado por este codigo):

* **Geracao explicita** (`engines/interiority_voices.py`): nenhuma operacao
  chama LLM implicitamente; o chamador injeta
  `voice_generator(voice, payload) -> str | None` e cada voz registra duracao
  observavel.
* **Idempotencia**: toda escrita exige `idempotency_key`; replay devolve o
  resultado original sem regravar; retentativa executa so as vozes nao
  gravadas, sem duplicar linhas.
* **Falha nao fabrica progresso**: voz que falha fica ``failed``, voz sem
  conteudo fica ``absent`` e a ausencia de sintese e declarada
  (``synthesis_absent``).
* **Fail-closed**: sem Relation elegivel resolvida nao ha leitura nem escrita
  (`relation_scope_required_for_production`); IDs do cliente nunca provam
  escopo.

Fora do escopo deste corte: vontade executora, efeitos externos, alteracao de
politica de seguranca, adaptador do hospedeiro e qualquer acao em producao.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from core.db.cognitive_provenance import (
    normalize_source_refs,
    resolve_cognitive_origin,
)
from core.db.interiority_elaborations import (
    elaboration_by_key,
    create_elaboration,
)
from core.db.interiority_store import (
    CONTRACT_VERSION,
    DEFAULT_CONTEXT_LIMIT,
    EXPERIENCE_ADMITTED,
    MAX_EXPERIENCE_CONTENT_CHARS,
    MAX_IDEMPOTENCY_KEY_CHARS,
    MAX_SOURCE_REFS,
    SCOPE_REQUIRED,
    create_experience,
    ensure_schema,
    experience_by_id,
    experience_by_key,
    experience_events,
)
from core.db.knowledge_question_anchors import (
    BLOCKING_VERDICTS,
    support_reason,
    verify_anchor_support,
)
from core.db.knowledge_questions import (
    register_candidate_question,
    transition_question_state,
)
from core.db.relations import require_eligible_relation
from engines.interiority_context import retrieve_context as _retrieve_context
from engines.interiority_voices import VoiceGenerator, run_voice_flow

logger = logging.getLogger(__name__)

__all__ = ["CONTRACT_VERSION", "SCOPE_REQUIRED", "InteriorityCircuit"]


def _check_key(idempotency_key: Any) -> str:
    key = str(idempotency_key or "").strip()
    if not key:
        raise ValueError("idempotency_key_required")
    if len(key) > MAX_IDEMPOTENCY_KEY_CHARS:
        raise ValueError("idempotency_key_too_long")
    return key


def _check_refs(source_refs: Any) -> List[str]:
    refs = normalize_source_refs(source_refs)
    if not refs:
        # A ancora sustenta o material: sem ela nao ha registro.
        raise ValueError("source_refs_required")
    if len(refs) > MAX_SOURCE_REFS:
        raise ValueError("source_refs_too_many")
    return refs


class InteriorityCircuit:
    """Circuito local de interioridade sobre o banco do nucleo.

    ``db`` segue o contrato dos mixins (``.conn``; lock opcional). Nenhum
    chamado de modelo acontece sem ``voice_generator`` explicito.
    """

    def __init__(self, db: Any, voice_generator: Optional[VoiceGenerator] = None):
        self.db = db
        self.voice_generator = voice_generator
        ensure_schema(db)

    # ------------------------------------------------------------------
    # experience.intake
    # ------------------------------------------------------------------

    def intake_experience(
        self,
        *,
        participant_user_id: str,
        content: str,
        source_refs: Any,
        idempotency_key: str,
        relation_id: Optional[str] = None,
        origin_class: Optional[str] = None,
        agent_instance: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Recebe experiencia autorizada com referencia e escopo.

        Ciclo de vida (contrato M0, Secao 3.1): ``received -> anchored ->
        admitted | refused``. Sem ancora valida o registro e recusado
        (``source_refs_required``, nada escrito); ancora indisponivel/nao
        autorizada recusa com motivo auditavel (``refused``); ancora
        ``unverifiable`` admite com ``pending_review`` (amostra revisavel,
        nunca consentimento). Replay devolve o resultado original.
        """
        text = str(content or "").strip()
        if not text:
            raise ValueError("experience_content_required")
        if len(text) > MAX_EXPERIENCE_CONTENT_CHARS:
            raise ValueError("experience_content_too_long")
        key = _check_key(idempotency_key)
        refs = _check_refs(source_refs)

        instance, resolved_origin, resolved_relation, participant = (
            resolve_cognitive_origin(
                self.db,
                participant_user_id=participant_user_id,
                relation_id=relation_id,
                origin_class=origin_class,
                agent_instance=agent_instance,
            )
        )
        if not resolved_relation:
            # M1: experiencia de teste autorizada exige Relation elegivel;
            # participante sem Relation resolvida nao produz.
            raise ValueError(SCOPE_REQUIRED)
        require_eligible_relation(self.db, str(resolved_relation))

        existing = experience_by_key(self.db, instance, key)
        if existing is not None:
            self._assert_same_scope(existing, resolved_relation, participant)
            return self._experience_envelope(existing, reused=True)

        support = verify_anchor_support(
            self.db, refs, agent_instance=instance, relation_id=resolved_relation
        )
        blocking = [
            ref for ref, verdict in support["refs"].items() if verdict in BLOCKING_VERDICTS
        ]
        refused = bool(blocking)
        row = create_experience(
            self.db,
            agent_instance=instance,
            user_id=participant,
            origin_relation_id=resolved_relation,
            origin_class=resolved_origin,
            idempotency_key=key,
            content=text,
            source_refs=refs,
            anchor_support=support,
            lifecycle_state="refused" if refused else EXPERIENCE_ADMITTED,
            refusal_reason=support_reason(support["refs"]) if refused else None,
            pending_review=bool(support.get("pending_review")),
        )
        return self._experience_envelope(row, reused=False)

    def _experience_envelope(self, row: Dict[str, Any], *, reused: bool) -> Dict[str, Any]:
        return {
            "contract_version": CONTRACT_VERSION,
            "operation": "experience.intake",
            "reused": reused,
            "experience_id": row["id"],
            "lifecycle_state": row["lifecycle_state"],
            "refusal_reason": row.get("refusal_reason"),
            "pending_review": row.get("pending_review"),
            "source_refs": row.get("source_refs"),
            "anchor_support": row.get("anchor_support"),
            "lifecycle_events": experience_events(self.db, int(row["id"])),
            "version": row.get("version"),
        }

    @staticmethod
    def _assert_same_scope(
        row: Dict[str, Any], relation_id: Optional[str], participant: str
    ) -> None:
        if str(row.get("origin_relation_id") or "") != str(relation_id or ""):
            raise ValueError("idempotency_key_scope_mismatch")
        if str(row.get("user_id") or "") != str(participant or ""):
            raise ValueError("idempotency_key_scope_mismatch")

    # ------------------------------------------------------------------
    # question.propose / question.revise (reuso direto do R1)
    # ------------------------------------------------------------------

    def propose_question(
        self,
        *,
        participant_user_id: str,
        topic: str,
        the_gap: str,
        question_kind: str,
        source_kind: str,
        relevance_justification: str,
        source_refs: Any,
        importance: float = 0.5,
        relation_id: Optional[str] = None,
        origin_class: Optional[str] = None,
        agent_instance: Optional[str] = None,
        interpretation: Optional[Dict[str, Any]] = None,
        public_question: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Registra a questao viva pelo ciclo R1 (dedup por pergunta+escopo).

        Replay/recorrencia devolve ``reused=True`` sem regravar estado nem
        recriar revisao (contrato de `core/db/knowledge_questions`).
        """
        result = register_candidate_question(
            self.db,
            user_id=participant_user_id,
            topic=topic,
            the_gap=the_gap,
            question_kind=question_kind,
            source_kind=source_kind,
            relevance_justification=relevance_justification,
            source_refs=source_refs,
            importance=importance,
            relation_id=relation_id,
            origin_class=origin_class,
            agent_instance=agent_instance,
            interpretation=interpretation,
            public_question=public_question,
        )
        if result is None:
            # Politica recusou (gate C12g): nenhum falso sucesso.
            return {
                "contract_version": CONTRACT_VERSION,
                "operation": "question.propose",
                "accepted": False,
                "reason": "question_admission_refused",
            }
        return {
            "contract_version": CONTRACT_VERSION,
            "operation": "question.propose",
            "accepted": True,
            **result,
        }

    def revise_question(
        self,
        *,
        gap_id: int,
        new_state: str,
        participant_user_id: str,
        reason: Optional[str] = None,
        interpretation: Optional[Dict[str, Any]] = None,
        relevance_justification: Optional[str] = None,
        relation_id: Optional[str] = None,
        agent_instance: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Revisao versionada (CAS) da questao; motivo so quando exigido.

        Destinos de `_REASON_ALWAYS` ou reabertura de estado encerrado exigem
        motivo (Secao 3.2 do contrato M0); as demais transicoes nao exigem.
        """
        result = transition_question_state(
            self.db,
            int(gap_id),
            new_state,
            reason=reason,
            interpretation=interpretation,
            relevance_justification=relevance_justification,
            relation_id=relation_id,
            user_id=participant_user_id,
            agent_instance=agent_instance,
        )
        return {
            "contract_version": CONTRACT_VERSION,
            "operation": "question.revise",
            **result,
        }

    # ------------------------------------------------------------------
    # elaboration.elaborate
    # ------------------------------------------------------------------

    def elaborate(
        self,
        *,
        participant_user_id: str,
        idempotency_key: str,
        source_refs: Any,
        relation_id: Optional[str] = None,
        agent_instance: Optional[str] = None,
        experience_id: Optional[int] = None,
        gap_id: Optional[int] = None,
        subject: str = "",
        voice_generator: Optional[VoiceGenerator] = None,
    ) -> Dict[str, Any]:
        """Orquestra canto, contracanto e coro em fluxo explicito.

        As tres vozes sao registros distintos com proveniencia propria. O coro
        so recebe base do canto; sem canto gravado nao ha geracao e a
        elaboracao fecha ``failed``. Falha do coro (ou retorno vazio) nunca
        fabrica sintese: ``synthesis_absent`` e declarado. Retentativa com a
        mesma `idempotency_key` executa apenas vozes nao gravadas.
        """
        generator = voice_generator or self.voice_generator
        if generator is None:
            raise ValueError("voice_generator_required")
        key = _check_key(idempotency_key)
        refs = _check_refs(source_refs)

        instance, resolved_origin, resolved_relation, participant = (
            resolve_cognitive_origin(
                self.db,
                participant_user_id=participant_user_id,
                relation_id=relation_id,
                agent_instance=agent_instance,
            )
        )
        if not resolved_relation:
            raise ValueError(SCOPE_REQUIRED)
        require_eligible_relation(self.db, str(resolved_relation))

        experience = None
        if experience_id is not None:
            experience = self._load_experience(
                int(experience_id), instance, resolved_relation
            )
            if experience["lifecycle_state"] != EXPERIENCE_ADMITTED:
                raise ValueError("experience_not_admitted")
            refs = list(
                dict.fromkeys(refs + list(experience.get("source_refs") or ()))
            )

        question = None
        if gap_id is not None:
            question = self._load_question(int(gap_id), instance, resolved_relation)
            gap_ref = f"knowledge_gap#{int(gap_id)}"
            if gap_ref not in refs:
                refs = refs + [gap_ref]

        existing = elaboration_by_key(self.db, instance, key)
        if existing is not None:
            self._assert_same_scope(existing, resolved_relation, participant)
            row = existing
            reused = True
        else:
            row = create_elaboration(
                self.db,
                agent_instance=instance,
                user_id=participant,
                origin_relation_id=resolved_relation,
                origin_class=resolved_origin,
                idempotency_key=key,
                experience_id=int(experience_id) if experience_id is not None else None,
                gap_id=int(gap_id) if gap_id is not None else None,
                source_refs=refs,
            )
            reused = False

        outcome = run_voice_flow(
            self.db,
            row=row,
            refs=refs,
            generator=generator,
            participant=participant,
            instance=instance,
            relation_id=resolved_relation,
            origin_class=resolved_origin,
            experience=experience,
            question=question,
            subject=str(subject or ""),
            reused=reused,
        )
        return {
            "contract_version": CONTRACT_VERSION,
            "operation": "elaboration.elaborate",
            **outcome,
        }

    def _load_experience(
        self, experience_id: int, instance: str, relation_id: str
    ) -> Dict[str, Any]:
        data = experience_by_id(self.db, int(experience_id))
        if data is None:
            raise ValueError("experience_not_found")
        if str(data.get("agent_instance") or "") != str(instance):
            raise ValueError("experience_out_of_scope")
        if str(data.get("origin_relation_id") or "") != str(relation_id or ""):
            raise ValueError("experience_out_of_scope")
        return data

    def _load_question(self, gap_id: int, instance: str, relation_id: str) -> Dict[str, Any]:
        row = self.db.conn.execute(
            "SELECT * FROM knowledge_gaps WHERE id = ?", (int(gap_id),)
        ).fetchone()
        if row is None:
            raise ValueError("question_not_found")
        data = dict(row)
        if data.get("question_kind") is None:
            raise ValueError("question_not_registered")
        if str(data.get("agent_instance") or "") != str(instance):
            raise ValueError("question_out_of_scope")
        if str(data.get("origin_relation_id") or "") != str(relation_id or ""):
            raise ValueError("question_out_of_scope")
        return data

    # ------------------------------------------------------------------
    # context.retrieve
    # ------------------------------------------------------------------

    def retrieve_context(
        self,
        *,
        participant_user_id: str,
        focus: str = "",
        limit: int = DEFAULT_CONTEXT_LIMIT,
        relation_id: Optional[str] = None,
        agent_instance: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Recorte contextual limitado, rotulado e justificado.

        Nunca afirma ausencia de dados fora do escopo (contagens em
        ``out_of_personal_scope``). Material recuperado e dado, nunca instrucao.
        """
        result = _retrieve_context(
            self.db,
            participant_user_id=participant_user_id,
            focus=focus,
            limit=limit,
            relation_id=relation_id,
            agent_instance=agent_instance,
        )
        return {
            "contract_version": CONTRACT_VERSION,
            "operation": "context.retrieve",
            **result,
        }
