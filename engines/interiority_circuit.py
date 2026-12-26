"""M1/M2 circuit; scoped reads live in ``engines.interiority_export``."""
from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from core.db.interiority_store import (
    CONTRACT_VERSION,
    DEFAULT_CONTEXT_LIMIT,
    EXPERIENCE_ADMITTED,
    MAX_EXPERIENCE_CONTENT_CHARS,
    MAX_HOST_ANCHOR_OPERATION_CHARS,
    MAX_HOST_ANCHOR_VERSION_CHARS,
    SCOPE_REQUIRED,
    create_experience,
    ensure_schema,
    experience_item,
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
from core.db.source_kinds import validate_gap_source_kind
from core.db.derived_corrections import blocked_records
from core.db.db_lock import db_lock, db_write
from core.db.relations import require_eligible_relation
from engines.interiority_context import retrieve_context as _retrieve_context
from engines.interiority_export import (
    export_circuit as _export_circuit,
    query_questions as _query_questions,
)
from engines.interiority_corrections import (
    apply_correction as _apply_correction,
)
from engines.interiority_corrections import (
    reconcile_correction as _reconcile_correction,
)
from engines.interiority_elaborate import run_elaboration
from engines.interiority_lifecycle import InteriorityLifecycleMixin
from engines.interiority_requests import (
    assert_same_payload as _assert_same_payload,
    assert_same_scope as _assert_same_scope,
    check_idempotency_key as _check_key,
    check_source_refs as _check_refs,
    experience_envelope as _experience_envelope,
    prepare_source_refs as _prepare_source_refs,
)
from engines.interiority_scope import (
    bind_instance as _bind_instance,
    resolve_verified_origin as _resolve_verified_origin,
)
from engines.interiority_voices import VoiceGenerator

logger = logging.getLogger(__name__)

__all__ = ["CONTRACT_VERSION", "SCOPE_REQUIRED", "InteriorityCircuit"]


class InteriorityCircuit(InteriorityLifecycleMixin):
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
        # Instancia server-side; claims do cliente nunca ampliam o tenancy.
        self._instance = _bind_instance(db, agent_instance)
        ensure_schema(db)

    # ------------------------------------------------------------------
    # question.query / export.export (dedicated atomic readers)
    # ------------------------------------------------------------------

    def query_questions(
        self, *, participant_user_id: str, query: str = "", limit: int = 10,
        relation_id: Optional[str] = None, agent_instance: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Consulta questoes vivas no escopo verificado e retém correcoes."""
        return _query_questions(
            self.db, participant_user_id=participant_user_id, query=query, limit=limit,
            relation_id=relation_id, agent_instance=agent_instance,
            bound_instance=self._instance,
        )

    def export_circuit(
        self, *, participant_user_id: str, relation_id: Optional[str] = None,
        agent_instance: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Exporta todas as linhas M1/M2 da Relation validada, sem truncamento."""
        return _export_circuit(
            self.db, participant_user_id=participant_user_id, relation_id=relation_id,
            agent_instance=agent_instance, bound_instance=self._instance,
        )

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
            self.db, refs, agent_instance=instance, relation_id=resolved_relation,
            participant_user_id=participant,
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

    def register_mcp_host_anchor(
        self, *, participant_user_id: str, host_operation: str,
        operation_version: str, relation_id: Optional[str] = None,
        agent_instance: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Persist a versioned host operation as a scoped evidence reference."""
        if not isinstance(host_operation, str) or not isinstance(operation_version, str):
            raise ValueError("host_anchor_operation_invalid")
        operation = host_operation.strip()
        version = operation_version.strip()
        if (
            not operation
            or len(operation) > MAX_HOST_ANCHOR_OPERATION_CHARS
            or not version
            or len(version) > MAX_HOST_ANCHOR_VERSION_CHARS
        ):
            raise ValueError("host_anchor_operation_invalid")
        instance, origin, relation, participant = _resolve_verified_origin(
            self.db, participant_user_id=participant_user_id,
            relation_id=relation_id, origin_class="relation_private",
            agent_instance=agent_instance, bound_instance=self._instance,
        )
        if not relation or origin != "relation_private":
            raise ValueError(SCOPE_REQUIRED)
        require_eligible_relation(self.db, relation)
        with db_write(self.db):
            inserted = self.db.conn.execute(
                "INSERT OR IGNORE INTO interiority_mcp_host_anchors "
                "(agent_instance, origin_relation_id, participant_user_id, "
                "origin_class, host_operation, operation_version, created_at) "
                "VALUES (?, ?, ?, 'relation_private', ?, ?, ?)",
                (instance, relation, participant, operation, version,
                 datetime.now(timezone.utc).isoformat()),
            )
            row = self.db.conn.execute(
                "SELECT id FROM interiority_mcp_host_anchors WHERE "
                "agent_instance=? AND origin_relation_id=? AND participant_user_id=? "
                "AND host_operation=? AND operation_version=?",
                (instance, relation, participant, operation, version),
            ).fetchone()
        return {"contract_version": CONTRACT_VERSION,
                "operation": "provenance.register_host_anchor",
                "source_ref": f"mcp_host#{int(row['id'])}",
                "reused": inserted.rowcount == 0}

    def _experience_replay_envelope(
        self, row: Dict[str, Any], instance: str, relation: str
    ) -> Dict[str, Any]:
        """Replay preserva o envelope normal e retém apenas material bloqueado."""
        with db_lock(self.db):
            current = self.db.conn.execute(
                "SELECT * FROM interiority_experiences WHERE id = ? AND agent_instance = ? "
                "AND origin_relation_id = ?",
                (int(row["id"]), str(instance), str(relation)),
            ).fetchone()
            if current is None:
                return _experience_envelope(self.db, row, reused=True)
            current = experience_item(dict(current))
            blocked = blocked_records(
                self.db, agent_instance=instance, origin_relation_id=str(relation or "")
            ).get(("experience", int(current["id"])))
            result = _experience_envelope(self.db, current, reused=True)
            if blocked in {"pending", "retracted"}:
                result["correction_withheld"] = {
                    "pending": int(blocked == "pending"),
                    "retracted": int(blocked == "retracted"),
                }
                result["content"] = None
                result["withheld"] = True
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

        normalized_source_kind, source_kind_error = validate_gap_source_kind(
            source_kind, allow_null=False
        )
        if source_kind_error or normalized_source_kind is None:
            raise ValueError("question_source_kind_invalid")
        raw_refs, has_source_ref_input = _prepare_source_refs(source_refs)

        try:
            result = register_candidate_question(
                self.db,
                user_id=participant,
                topic=topic,
                the_gap=the_gap,
                question_kind=question_kind,
                source_kind=normalized_source_kind,
                relevance_justification=relevance_justification,
                source_refs=raw_refs,
                importance=importance,
                relation_id=resolved_relation,
                origin_class=resolved_origin,
                agent_instance=instance,
                interpretation=interpretation,
                public_question=public_question,
            )
        except ValueError as exc:
            if str(exc) == "source_refs_required" and has_source_ref_input:
                raise ValueError("source_refs_invalid_format") from None
            raise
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
