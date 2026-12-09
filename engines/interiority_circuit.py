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
* **Autenticacao efetiva (M2)**: a instancia e a do proprio agente em
  execucao (ou a da construcao do circuito) e a Relation so resolve com
  cadastro verificado — claims de `agent_instance`/`relation_id` falsificados
  sao recusados (`engines/interiority_scope.py`).

Fora do escopo deste corte: vontade executora, efeitos externos, alteracao de
politica de seguranca, adaptador do hospedeiro e qualquer acao em producao.
"""
from __future__ import annotations

import logging
import sqlite3
from typing import Any, Dict, Optional

from core.db.interiority_store import (
    CONTRACT_VERSION,
    DEFAULT_CONTEXT_LIMIT,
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
    search_knowledge_questions,
    question_read_scope,
    transition_question_state,
)
from core.db.derived_corrections import blocked_records
from core.db.relations import require_eligible_relation
from engines.interiority_context import retrieve_context as _retrieve_context
from engines.interiority_corrections import (
    apply_correction as _apply_correction,
)
from engines.interiority_corrections import (
    reconcile_correction as _reconcile_correction,
)
from engines.interiority_elaborate import run_elaboration
from engines.interiority_requests import (
    assert_same_payload as _assert_same_payload,
    assert_same_scope as _assert_same_scope,
    check_idempotency_key as _check_key,
    check_source_refs as _check_refs,
    experience_envelope as _experience_envelope,
)
from engines.interiority_scope import (
    bind_instance as _bind_instance,
    resolve_verified_origin as _resolve_verified_origin,
)
from engines.interiority_voices import VoiceGenerator

logger = logging.getLogger(__name__)

__all__ = ["CONTRACT_VERSION", "SCOPE_REQUIRED", "InteriorityCircuit"]


class InteriorityCircuit:
    """Circuito local de interioridade sobre o banco do nucleo.

    ``db`` segue o contrato dos mixins (``.conn``; lock opcional). Nenhum
    chamado de modelo acontece sem ``voice_generator`` explicito.
    """

    def __init__(
        self,
        db: Any,
        voice_generator: Optional[VoiceGenerator] = None,
        agent_instance: Optional[str] = None,
    ):
        self.db = db
        self.voice_generator = voice_generator
        # Instancia autenticada do circuito (M2): fixada na construcao, no
        # lado server-side (argumento de construcao e vinculo de servidor,
        # nao claim de cliente). Claims de cliente que a contradizem sao
        # recusados em toda operacao; nunca ampliam o tenancy.
        self._instance = _bind_instance(db, agent_instance)
        ensure_schema(db)

    # ------------------------------------------------------------------
    # question.query / export.export (M0 catalog, M2 scoped readers)
    # ------------------------------------------------------------------

    def query_questions(
        self, *, participant_user_id: str, query: str = "", limit: int = 10,
        relation_id: Optional[str] = None, agent_instance: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Consulta questoes vivas no escopo verificado e retém correcoes."""
        try:
            instance, _origin, relation, _participant = _resolve_verified_origin(
                self.db, participant_user_id=participant_user_id,
                relation_id=relation_id, agent_instance=agent_instance,
                bound_instance=self._instance,
            )
        except ValueError:
            return self._question_query_refused()
        scope = question_read_scope(
            self.db, participant_user_id, relation_id=relation,
            agent_instance=instance,
        )
        if not relation or scope is None or not scope.get("relation"):
            return self._question_query_refused()
        require_eligible_relation(self.db, str(relation))
        blocked = blocked_records(
            self.db, agent_instance=instance, origin_relation_id=str(relation)
        )
        withheld = {"pending": 0, "retracted": 0}
        for (kind, _record_id), state in blocked.items():
            if kind == "question":
                withheld[state] = withheld.get(state, 0) + 1
        rows = search_knowledge_questions(
            self.db, participant_user_id, query, limit=limit,
            relation_id=relation, agent_instance=instance,
            exclude_ids={record_id for (kind, record_id) in blocked if kind == "question"},
        )
        return {
            "contract_version": CONTRACT_VERSION, "operation": "question.query",
            "scope": {"agent_instance": instance, "relation_id": relation},
            "items": rows, "correction_withheld": withheld,
            "out_of_personal_scope": self._out_of_scope_counts(
                participant_user_id, instance, relation
            ),
        }

    def _out_of_scope_counts(self, participant: str, instance: str, relation: str) -> Dict[str, int]:
        from core.db.legacy_exports import count_out_of_personal_scope

        return {
            table: count_out_of_personal_scope(
                self.db.conn, participant, table=table, relation_id=relation,
                agent_instance=instance, relation_column="origin_relation_id",
            )
            for table in ("knowledge_gaps", "interiority_experiences", "interiority_elaborations")
        }

    @staticmethod
    def _question_query_refused() -> Dict[str, Any]:
        return {
            "contract_version": CONTRACT_VERSION, "operation": "question.query",
            "scope": None, "items": [], "correction_withheld":{"pending":0,"retracted":0},
            "out_of_personal_scope": {}, "reason": SCOPE_REQUIRED,
        }

    def export_circuit(
        self, *, participant_user_id: str, relation_id: Optional[str] = None,
        agent_instance: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Exporta somente linhas M1/M2 da Relation validada, com rótulos."""
        from engines.interiority_context import retrieve_context

        try:
            instance, _origin, relation, _participant = _resolve_verified_origin(
                self.db, participant_user_id=participant_user_id,
                relation_id=relation_id, agent_instance=agent_instance,
                bound_instance=self._instance,
            )
        except ValueError:
            return {"contract_version": CONTRACT_VERSION, "operation":"export.export",
                    "scope":None,"items":[],"counts_by_scope":{},
                    "correction_withheld":{"pending":0,"retracted":0},
                    "out_of_personal_scope":{},"reason":SCOPE_REQUIRED}
        if not relation:
            return {"contract_version": CONTRACT_VERSION, "operation":"export.export",
                    "scope":None,"items":[],"counts_by_scope":{},
                    "correction_withheld":{"pending":0,"retracted":0},
                    "out_of_personal_scope":{},"reason":SCOPE_REQUIRED}
        require_eligible_relation(self.db, str(relation))
        result = retrieve_context(
            self.db, participant_user_id=participant_user_id, focus="", limit=50,
            relation_id=relation, agent_instance=instance, bound_instance=instance,
        )
        if result.get("reason"):
            return {"contract_version": CONTRACT_VERSION, "operation":"export.export",
                    "scope":None,"items":[],"counts_by_scope":{},
                    "correction_withheld":{"pending":0,"retracted":0},
                    "out_of_personal_scope":{},"reason":SCOPE_REQUIRED}
        items = [
            {**item, "scope": "relation" if item.get("scope_label",{}).get("origin_relation_id") else "instance_global"}
            for item in result.get("items", [])
        ]
        counts = {"relation":0,"instance_global":0}
        for item in items:
            counts[item["scope"]] += 1
        return {
            "contract_version": CONTRACT_VERSION, "operation":"export.export",
            "scope":{"agent_instance":instance,"relation_id":relation},
            "items":items,"counts_by_scope":counts,
            "correction_withheld":result.get("correction_withheld",{}),
            "out_of_personal_scope":self._out_of_scope_counts(
                participant_user_id, instance, relation
            ),
            "truncated":result.get("truncated",False),
        }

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
            _resolve_verified_origin(
                self.db,
                participant_user_id=participant_user_id,
                relation_id=relation_id,
                origin_class=origin_class,
                agent_instance=agent_instance,
                bound_instance=self._instance,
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
            return self._experience_replay_envelope(existing, instance, resolved_relation)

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
            return self._experience_replay_envelope(existing, instance, resolved_relation)
        return _experience_envelope(self.db, row, reused=False)

    def _experience_replay_envelope(
        self, row: Dict[str, Any], instance: str, relation: str
    ) -> Dict[str, Any]:
        """Replay idempotente não contorna retenção de correção/retratação."""
        result = _experience_envelope(self.db, row, reused=True)
        blocked = blocked_records(
            self.db, agent_instance=instance, origin_relation_id=str(relation or "")
        ).get(("experience", int(row["id"])))
        result["correction_withheld"] = {
            "pending": int(blocked == "pending"),
            "retracted": int(blocked == "retracted"),
        }
        result["content"] = None
        result["withheld"] = bool(blocked)
        return result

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
            _resolve_verified_origin(
                self.db,
                participant_user_id=participant_user_id,
                relation_id=relation_id,
                origin_class=origin_class,
                agent_instance=agent_instance,
                bound_instance=self._instance,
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
        Autenticacao efetiva (M2): o escopo e verificado antes da transicao —
        claims falsificados de instancia/Relation sao recusados. Fail-closed
        M1 (mesmo gate da ``propose_question``): Relation elegivel resolvida e
        obrigatoria — participante sem Relation nao altera questao alguma
        (nem a global sem Relation), e a recusa nao escreve nada
        (`relation_scope_required_for_production`).
        """
        instance, _resolved_origin, resolved_relation, _participant = (
            _resolve_verified_origin(
                self.db,
                participant_user_id=participant_user_id,
                relation_id=relation_id,
                agent_instance=agent_instance,
                bound_instance=self._instance,
            )
        )
        if not resolved_relation:
            # M1: revisao de questao viva exige Relation elegivel; a questao
            # global sem Relation nunca e alterada por participante sem
            # Relation resolvida.
            raise ValueError(SCOPE_REQUIRED)
        require_eligible_relation(self.db, str(resolved_relation))
        result = transition_question_state(
            self.db,
            int(gap_id),
            new_state,
            reason=reason,
            interpretation=interpretation,
            relevance_justification=relevance_justification,
            relation_id=resolved_relation,
            user_id=participant_user_id,
            agent_instance=instance,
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

        Garantias do contrato — idempotencia vinculada ao pedido, politica de
        replay das ancoras, referencias verificadas antes de qualquer texto e
        ``subject`` vinculado a chave — estao documentadas e aplicadas em
        `engines.interiority_elaborate.run_elaboration`, que executa o fluxo.
        """
        generator = voice_generator or self.voice_generator
        if generator is None:
            raise ValueError("voice_generator_required")
        outcome = run_elaboration(
            self.db,
            generator=generator,
            participant_user_id=participant_user_id,
            idempotency_key=idempotency_key,
            source_refs=source_refs,
            relation_id=relation_id,
            agent_instance=agent_instance,
            bound_instance=self._instance,
            experience_id=experience_id,
            gap_id=gap_id,
            subject=subject,
        )
        return {
            "contract_version": CONTRACT_VERSION,
            "operation": "elaboration.elaborate",
            **outcome,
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
            bound_instance=self._instance,
        )
        return {
            "contract_version": CONTRACT_VERSION,
            "operation": "context.retrieve",
            **result,
        }

    # ------------------------------------------------------------------
    # correction.apply / correction.reconcile (M2, item 3)
    # ------------------------------------------------------------------

    def apply_correction(
        self,
        *,
        participant_user_id: str,
        idempotency_key: str,
        action: str,
        target_kind: str,
        target_id: int,
        reason: str,
        source_refs: Any,
        relation_id: Optional[str] = None,
        agent_instance: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Correcao ou retratacao de material derivado, com trilha propria.

        Propaga alvo -> derivacoes com proveniencia e papel por impacto;
        retratacao nasce resolvida (leitura exclui em definitivo) e correcao
        nasce ``pending``, com recuperacao bloqueada ate
        ``reconcile_correction`` (M2, item 3; `docs/M2_CORRECAO_DERIVACOES.md`).
        """
        return _apply_correction(
            self.db,
            participant_user_id=participant_user_id,
            idempotency_key=idempotency_key,
            action=action,
            target_kind=target_kind,
            target_id=target_id,
            reason=reason,
            source_refs=source_refs,
            relation_id=relation_id,
            agent_instance=agent_instance,
            bound_instance=self._instance,
        )

    def reconcile_correction(
        self,
        *,
        participant_user_id: str,
        correction_id: int,
        decisions: Any,
        reviewer_id: Optional[str] = None,
        relation_id: Optional[str] = None,
        agent_instance: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Reconcilia o pedido de correcao, decisao por registro afetado.

        ``retracted`` retira o material; ``retained`` o mantem apos revisao.
        Cada decisao carrega ``material_version`` — a versao do material que o
        revisor leu (vem em cada impacto do envelope); decisao sobre versao
        antiga e recusada (`correction_impact_material_changed`) e o material
        novo so aparece com decisao sobre a versao dele. Repeticao da decisao
        sobre a versao vigente e idempotente; decisao conflitante e recusada
        de forma observavel. Enquanto restar impacto ``pending``, a
        recuperacao segue bloqueada.
        """
        return _reconcile_correction(
            self.db,
            participant_user_id=participant_user_id,
            correction_id=correction_id,
            decisions=decisions,
            reviewer_id=reviewer_id,
            relation_id=relation_id,
            agent_instance=agent_instance,
            bound_instance=self._instance,
        )
