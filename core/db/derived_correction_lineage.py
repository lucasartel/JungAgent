"""Linhagem fonte -> derivacoes do ledger de correcoes (M2, item 3).

A caminhada deterministica do circuito M1 (experiencia/questao ->
elaboracoes (`experience_id`/`gap_id`) -> vozes) usada pelo pedido
(`_closure`, chamado por `core/db/derived_correction_records`) e pela
captura de derivacoes novas. Extraido de
`core/db/derived_correction_records.py` pelo limite de 500 linhas do
AGENTS.md, sem mudanca de comportamento — os chamadores importam estas
funcoes de la.

Linhagem por referencia explicita do circuito M1: historico proprio da
fonte (eventos de ciclo de vida, revisoes/ancoras da questao) nao e
material derivado e nao entra. So linhas do MESMO escopo (instancia +
Relation) sao alcancadas.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from core.db.derived_corrections import (
    KIND_VOICE,
    ROLE_DERIVATION,
    ROLE_SOURCE,
    TARGET_KIND_ELABORATION,
    TARGET_KIND_EXPERIENCE,
    TARGET_KIND_QUESTION,
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def upstream_of_elaboration(
    row: Dict[str, Any],
) -> Tuple[Optional[str], Optional[int]]:
    """Fonte imediata da elaboracao: experiencia antes da questao (M1)."""
    if row.get("experience_id") is not None:
        return TARGET_KIND_EXPERIENCE, int(row["experience_id"])
    if row.get("gap_id") is not None:
        return TARGET_KIND_QUESTION, int(row["gap_id"])
    return None, None


def closure(
    db: Any,
    *,
    agent_instance: str,
    origin_relation_id: str,
    target_kind: str,
    target_id: int,
    state: str,
) -> List[Dict[str, Any]]:
    """Registros afetados: o alvo pedido + derivacoes deterministicas.

    Linhagem por referencias explicitas do circuito M1 (experiencia ->
    elaboracoes (`experience_id`) -> vozes; questao -> elaboracoes
    (`gap_id`) -> vozes; elaboracao -> vozes). Historico proprio da fonte
    (eventos de ciclo de vida, revisoes/ancoras da questao) nao e material
    derivado e nao entra. So linhas do MESMO escopo (instancia + Relation)
    sao alcancadas.
    """
    now = _now_iso()
    cursor = db.conn.execute
    impacts: List[Dict[str, Any]] = []
    seen = set()

    def add(
        kind: str,
        record_id: int,
        role: str,
        upstream_kind: Optional[str],
        upstream_id: Optional[int],
    ) -> None:
        key = (kind, int(record_id))
        if key in seen:
            return
        seen.add(key)
        impacts.append(
            {
                "record_kind": kind,
                "record_id": int(record_id),
                "role": role,
                "upstream_kind": upstream_kind,
                "upstream_id": upstream_id,
                "state": state,
                "created_at": now,
                "updated_at": now,
            }
        )

    source_upstream: Tuple[Optional[str], Optional[int]] = (None, None)
    if target_kind == TARGET_KIND_ELABORATION:
        row = cursor(
            "SELECT experience_id, gap_id FROM interiority_elaborations"
            " WHERE id = ?",
            (int(target_id),),
        ).fetchone()
        if row is not None:
            source_upstream = upstream_of_elaboration(dict(row))
    add(target_kind, target_id, ROLE_SOURCE, *source_upstream)

    elaborations: List[Tuple[int, Optional[str], Optional[int]]] = []
    if target_kind in (TARGET_KIND_EXPERIENCE, TARGET_KIND_QUESTION):
        column = "experience_id" if target_kind == TARGET_KIND_EXPERIENCE else "gap_id"
        rows = cursor(
            "SELECT id, experience_id, gap_id FROM interiority_elaborations"
            f" WHERE {column} = ? AND agent_instance = ? AND origin_relation_id = ?",
            (int(target_id), str(agent_instance), str(origin_relation_id or "")),
        ).fetchall()
        for row in rows:
            up_kind, up_id = target_kind, int(target_id)
            elaborations.append((int(row["id"]), up_kind, up_id))
            add(TARGET_KIND_ELABORATION, int(row["id"]), ROLE_DERIVATION, up_kind, up_id)
    elif target_kind == TARGET_KIND_ELABORATION:
        elaborations.append(
            (int(target_id), source_upstream[0], source_upstream[1])
        )

    for elaboration_id, _up_kind, _up_id in elaborations:
        rows = cursor(
            "SELECT id FROM interiority_voices WHERE elaboration_id = ?",
            (elaboration_id,),
        ).fetchall()
        for row in rows:
            add(
                KIND_VOICE,
                int(row["id"]),
                ROLE_DERIVATION,
                TARGET_KIND_ELABORATION,
                elaboration_id,
            )
    return impacts
