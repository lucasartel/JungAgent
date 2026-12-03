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
* **Idempotencia**: toda escrita exige `idempotency_key`; a chave pertence ao
  pedido original — mudanca de dados (conteudo, `subject`, `source_refs`,
  vinculos) com a mesma chave e recusada (`idempotency_key_payload_mismatch`)
  e chamadas concorrentes nunca duplicam. Replay devolve o resultado original
  sem regravar; retentativa executa so as vozes nao gravadas, sem duplicar
  linhas.
* **Politica de replay** (ancoras): a decisao registrada no primeiro pedido e
  a decisao do replay — a recusa registrada e final (nunca gera vozes depois
  dela, mesmo com a referencia depois valida) e nenhuma recusa e devolvida
  sem estar registrada (referencia que deixa de ser valida nao transforma o
  replay em recusa). Nova geracao exige veredito atual nao bloqueante; o
  estado devolvido e sempre o registrado.
* **Referencias verificadas antes do texto**: a elaboracao confere as ancoras
  antes de qualquer geracao e preserva os vereditos (`anchor_support`);
  ancora bloqueante recusa sem gerar nenhuma voz (`refused` com motivo
  auditavel), `unverifiable` segue com `pending_review`.
* **Falha nao fabrica progresso**: voz que falha fica ``failed``, voz sem
  conteudo fica ``absent`` e a ausencia de sintese e declarada
  (``synthesis_absent``); geracao nao persistida nunca alimenta a proxima voz.
* **Fail-closed**: sem Relation elegivel resolvida nao ha leitura nem escrita
  (`relation_scope_required_for_production`); IDs do cliente nunca provam
  escopo.

Fora do escopo deste corte: vontade executora, efeitos externos, alteracao de
politica de seguranca, adaptador do hospedeiro e qualquer acao em producao.
"""
from __future__ import annotations

import logging
import sqlite3
from typing import Any, Dict, Optional

from core.db.cognitive_provenance import resolve_cognitive_origin
from core.db.interiority_elaborations import (
    elaboration_by_key,
    create_elaboration,
)
from core.db.interiority_store import (
    CONTRACT_VERSION,
    DEFAULT_CONTEXT_LIMIT,
    ELABORATION_REFUSED,
    ELABORATION_RUNNING,
    EXPERIENCE_ADMITTED,
    MAX_EXPERIENCE_CONTENT_CHARS,
    SCOPE_REQUIRED,
    create_experience,
    ensure_schema,
    experience_by_key,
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
from engines.interiority_requests import (
    assert_same_payload as _assert_same_payload,
    assert_same_scope as _assert_same_scope,
    check_idempotency_key as _check_key,
    check_source_refs as _check_refs,
    experience_envelope as _experience_envelope,
    load_experience as _load_experience,
    load_question as _load_question,
    recorded_outcome as _recorded_outcome,
)
from engines.interiority_voices import VoiceGenerator, run_voice_flow

logger = logging.getLogger(__name__)

__all__ = ["CONTRACT_VERSION", "SCOPE_REQUIRED", "InteriorityCircuit"]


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
            _assert_same_scope(existing, resolved_relation, participant)
            _assert_same_payload(existing, refs, content=text)
            return _experience_envelope(self.db, existing, reused=True)

        support = verify_anchor_support(
            self.db, refs, agent_instance=instance, relation_id=resolved_relation
        )
        blocking = [
            ref for ref, verdict in support["refs"].items() if verdict in BLOCKING_VERDICTS
        ]
        refused = bool(blocking)
        try:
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
        except sqlite3.IntegrityError:
            # Corrida de concorrencia com a mesma chave: o vencedor gravou
            # primeiro e o replay devolve o resultado original, sem duplicar.
            existing = experience_by_key(self.db, instance, key)
            if existing is None:
                raise
            _assert_same_scope(existing, resolved_relation, participant)
            _assert_same_payload(existing, refs, content=text)
            return _experience_envelope(self.db, existing, reused=True)
        return _experience_envelope(self.db, row, reused=False)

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

        Fail-closed M1 (mesmo gate da ``intake_experience``): Relation
        elegivel resolvida e obrigatoria — origem global explicita ou
        participante sem Relation nao registra nada
        (`relation_scope_required_for_production`); IDs do cliente nunca
        provam escopo.
        """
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
            # M1: questao viva do circuito exige Relation elegivel; origem
            # global explicita (ou participante sem Relation) e recusada.
            raise ValueError(SCOPE_REQUIRED)
        require_eligible_relation(self.db, str(resolved_relation))

        result = register_candidate_question(
            self.db,
            user_id=participant,
            topic=topic,
            the_gap=the_gap,
            question_kind=question_kind,
            source_kind=source_kind,
            relevance_justification=relevance_justification,
            source_refs=source_refs,
            importance=importance,
            relation_id=resolved_relation,
            origin_class=resolved_origin,
            agent_instance=instance,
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

        As referencias sao verificadas **antes de qualquer geracao de texto**
        e os vereditos ficam preservados na elaboracao (``anchor_support``):
        ancora bloqueante (``missing``/``unauthorized``) recusa com motivo
        auditavel (``refused``) sem gerar nenhuma voz; ``unverifiable`` segue
        com ``pending_review`` (amostra revisavel, nunca consentimento).

        O ``subject`` do pedido e normalizado, persistido na elaboracao e
        vinculado a chave: retomada e replay exigem o mesmo assunto
        (``idempotency_key_payload_mismatch``).

        Politica de replay (ancoras): a decisao registrada no primeiro pedido
        e a decisao do replay. Recusa registrada e final — o replay devolve a
        recusa original e nunca gera vozes, mesmo com a referencia depois
        valida; e nenhuma recusa e devolvida sem estar registrada — referencia
        que deixa de ser valida nao transforma o replay em recusa. Retomada de
        elaboracao nao finalizada so gera texto com veredito atual nao
        bloqueante; em qualquer caso o estado devolvido e o registrado.
        """
        generator = voice_generator or self.voice_generator
        if generator is None:
            raise ValueError("voice_generator_required")
        key = _check_key(idempotency_key)
        refs = _check_refs(source_refs)
        subject_text = str(subject or "").strip()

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

        linked_experience = int(experience_id) if experience_id is not None else None
        linked_gap = int(gap_id) if gap_id is not None else None

        experience = None
        if linked_experience is not None:
            experience = _load_experience(
                self.db, linked_experience, instance, resolved_relation
            )
            if experience["lifecycle_state"] != EXPERIENCE_ADMITTED:
                raise ValueError("experience_not_admitted")
            refs = list(
                dict.fromkeys(refs + list(experience.get("source_refs") or ()))
            )

        question = None
        if linked_gap is not None:
            question = _load_question(
                self.db, linked_gap, instance, resolved_relation
            )
            gap_ref = f"knowledge_gap#{linked_gap}"
            if gap_ref not in refs:
                refs = refs + [gap_ref]

        existing = elaboration_by_key(self.db, instance, key)
        reused = False
        if existing is not None:
            _assert_same_scope(existing, resolved_relation, participant)
            _assert_same_payload(
                existing,
                refs,
                experience_id=linked_experience,
                gap_id=linked_gap,
                subject=subject_text,
            )
            row = existing
            reused = True
        else:
            row = None

        # Verificacao das referencias antes de qualquer geracao de texto;
        # os vereditos (inclusive o motivo de recusa) ficam preservados.
        support = verify_anchor_support(
            self.db, refs, agent_instance=instance, relation_id=resolved_relation
        )
        blocking = [
            ref for ref, verdict in support["refs"].items() if verdict in BLOCKING_VERDICTS
        ]
        refusal_reason = support_reason(support["refs"]) if blocking else None

        if row is None:
            try:
                row = create_elaboration(
                    self.db,
                    agent_instance=instance,
                    user_id=participant,
                    origin_relation_id=resolved_relation,
                    origin_class=resolved_origin,
                    idempotency_key=key,
                    experience_id=linked_experience,
                    gap_id=linked_gap,
                    source_refs=refs,
                    anchor_support={**support, "reason": refusal_reason},
                    status=ELABORATION_REFUSED if blocking else ELABORATION_RUNNING,
                    refusal_reason=refusal_reason,
                    warnings=["source_refs_blocking"] if blocking else [],
                    subject=subject_text,
                )
            except sqlite3.IntegrityError:
                # Corrida de concorrencia com a mesma chave: o vencedor gravou
                # primeiro e o replay devolve o resultado original, sem duplicar.
                existing = elaboration_by_key(self.db, instance, key)
                if existing is None:
                    raise
                _assert_same_scope(existing, resolved_relation, participant)
                _assert_same_payload(
                    existing,
                    refs,
                    experience_id=linked_experience,
                    gap_id=linked_gap,
                    subject=subject_text,
                )
                row = existing
                reused = True

        if reused and (
            str(row.get("status")) == ELABORATION_REFUSED or blocking
        ):
            # Politica de replay: a decisao registrada decide. Recusa gravada e
            # final (nunca gera vozes depois dela) e nenhuma recusa e devolvida
            # sem estar registrada — com veredito atual bloqueante, nada e
            # gerado e o estado gravado e devolvido como esta.
            outcome = _recorded_outcome(
                self.db, row, row.get("refusal_reason"), reused=True
            )
        elif blocking:
            # Ancora bloqueante em pedido novo nunca gera texto: a recusa e
            # registrada e devolvida com os vereditos.
            outcome = _recorded_outcome(
                self.db, row, refusal_reason, reused=False
            )
        else:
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
                subject=subject_text,
                reused=reused,
            )
        anchor_support = row.get("anchor_support") or {}
        return {
            "contract_version": CONTRACT_VERSION,
            "operation": "elaboration.elaborate",
            **outcome,
            "anchor_support": anchor_support,
            "refusal_reason": row.get("refusal_reason"),
            "pending_review": bool(anchor_support.get("pending_review")),
        }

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
