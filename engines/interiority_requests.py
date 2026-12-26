"""Validacao de pedido e envelopes do circuito de interioridade (M1).

Regras de entrada e envelopes de contrato usados por
`engines/interiority_circuit.py` (mantido enxuto pela regra 3 do AGENTS.md):

* **Chave de idempotencia**: obrigatoria, limitada e **vinculada ao pedido
  original** — mudanca de dados (conteudo, ``subject``, ``source_refs``,
  vinculos de experiencia/questao) com a mesma chave e recusada
  (``idempotency_key_payload_mismatch``); escopo proprio tambem e conferido
  (``idempotency_key_scope_mismatch``).
* **Referencias**: normalizadas pelos prefixos canonicos; sem ancora valida
  nao ha registro (``source_refs_required``).
* **Envelopes**: trazem apenas o que foi gravado (vereditos preservados,
  recusa com motivo auditavel, ausencia de sintese declarada) — nunca
  progresso fabricado.

Fora do escopo: geracao de vozes (`engines/interiority_voices.py`), leitura
contextual (`engines/interiority_context.py`) e persistencia
(`core/db/interiority_store.py`).
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from core.db.cognitive_provenance import normalize_source_refs
from core.db.interiority_elaborations import voices_for
from core.db.interiority_store import (
    CONTRACT_VERSION,
    MAX_IDEMPOTENCY_KEY_CHARS,
    MAX_SOURCE_REFS,
    VOICE_ABSENT,
    VOICE_CORO,
    VOICE_RECORDED,
    experience_by_id,
    experience_events,
)

__all__ = [
    "assert_same_payload",
    "assert_same_scope",
    "check_idempotency_key",
    "check_source_refs",
    "experience_envelope",
    "load_experience",
    "load_question",
    "prepare_source_refs",
    "recorded_outcome",
]


def check_idempotency_key(idempotency_key: Any) -> str:
    key = str(idempotency_key or "").strip()
    if not key:
        raise ValueError("idempotency_key_required")
    if len(key) > MAX_IDEMPOTENCY_KEY_CHARS:
        raise ValueError("idempotency_key_too_long")
    return key


def prepare_source_refs(source_refs: Any) -> tuple[list[Any], bool]:
    if source_refs is None:
        return [], False
    if isinstance(source_refs, (str, bytes)):
        return [], bool(source_refs.strip())
    try:
        items = list(source_refs)
    except TypeError:
        return [], bool(str(source_refs).strip())
    return items, any(str(item or "").strip() for item in items)


def check_source_refs(source_refs: Any) -> List[str]:
    raw_refs, has_input = prepare_source_refs(source_refs)
    refs = normalize_source_refs(raw_refs)
    if not refs:
        if has_input:
            raise ValueError("source_refs_invalid_format")
        # A ancora sustenta o material: sem ela nao ha registro.
        raise ValueError("source_refs_required")
    if len(refs) > MAX_SOURCE_REFS:
        raise ValueError("source_refs_too_many")
    return refs


def assert_same_scope(
    row: Dict[str, Any], relation_id: Optional[str], participant: str
) -> None:
    if str(row.get("origin_relation_id") or "") != str(relation_id or ""):
        raise ValueError("idempotency_key_scope_mismatch")
    if str(row.get("user_id") or "") != str(participant or ""):
        raise ValueError("idempotency_key_scope_mismatch")


def assert_same_payload(row: Dict[str, Any], refs: List[str], **fields: Any) -> None:
    """A chave de idempotencia pertence ao pedido original.

    O replay so aceita o mesmo pedido: qualquer mudanca de dados
    (conteudo, ``subject``, ``source_refs``, vinculos de experiencia/questao)
    com a mesma chave e recusada — o registro original nunca e sobrescrito
    nem duplicado.
    """
    if sorted(row.get("source_refs") or []) != sorted(refs):
        raise ValueError("idempotency_key_payload_mismatch")
    for name, value in fields.items():
        if row.get(name) != value:
            raise ValueError("idempotency_key_payload_mismatch")


def load_experience(
    db: Any, experience_id: int, instance: str, relation_id: str
) -> Dict[str, Any]:
    data = experience_by_id(db, int(experience_id))
    if data is None:
        raise ValueError("experience_not_found")
    if str(data.get("agent_instance") or "") != str(instance):
        raise ValueError("experience_out_of_scope")
    if str(data.get("origin_relation_id") or "") != str(relation_id or ""):
        raise ValueError("experience_out_of_scope")
    return data


def load_question(
    db: Any, gap_id: int, instance: str, relation_id: str
) -> Dict[str, Any]:
    row = db.conn.execute(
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


def experience_envelope(db: Any, row: Dict[str, Any], *, reused: bool) -> Dict[str, Any]:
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
        "lifecycle_events": experience_events(db, int(row["id"])),
        "version": row.get("version"),
    }


def recorded_outcome(
    db: Any, row: Dict[str, Any], refusal_reason: Optional[str], *, reused: bool
) -> Dict[str, Any]:
    """Envelope do resultado ja gravado, sem geracao: nada alem do gravado.

    Usado pela recusa registrada (ancora bloqueante) e pelo replay que decide
    pelo registrado — inclusive quando o replay recusa gerar (recusa gravada e
    final) ou quando as referencias mudaram de veredito: o estado devolvido e
    sempre o registrado, nunca uma recusa sem registro.
    """
    voices = voices_for(db, int(row["id"]))
    coro = next((item for item in voices if item["voice"] == VOICE_CORO), {})
    return {
        "reused": reused,
        "retried": False,
        "elaboration_id": int(row["id"]),
        "status": row.get("status"),
        "warnings": row.get("warnings"),
        "voices": [
            {
                "voice": item["voice"],
                "status": item["status"],
                "content": item.get("content"),
                "error_detail": item.get("error_detail"),
                "duration_ms": item.get("duration_ms"),
            }
            for item in voices
        ],
        "synthesis": {
            "status": coro.get("status", VOICE_ABSENT),
            "present": coro.get("status") == VOICE_RECORDED,
            "reason": coro.get("error_detail") or refusal_reason,
        },
        "version": row.get("version"),
    }
