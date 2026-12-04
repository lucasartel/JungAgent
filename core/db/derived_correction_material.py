"""Material decidido que a gravacao substitui: versao avanca, decisao reabre.

Escrita pura compartilhada por todo caminho que troca o MATERIAL de um
registro ja na trilha de revisao: a retentativa que grava conteudo novo na
linha de uma voz (`core/db/derived_correction_records`) e a `question.revise`
(`core/db/knowledge_questions.transition_question_state`), que troca o estado,
a interpretacao e a justificativa da questao. A decisao sobre o material
ANTIGO nao cobra o novo — nem a repeticao atrasada dela: a `material_version`
do impacto AVANCA em todo impacto vivo (`pending`/`retained`), o `retained`
volta a `pending` e o pedido reabre (`pending_reconciliation`) ate uma decisao
amarrada a versao nova. `retracted` nao muda — ja bloqueia e e decisao sobre a
linhagem, nao sobre o texto.

Falha nunca fabrica progresso: escrita PURA — sem guarda, sem commit e sem
`ensure_schema` (quem transaciona garante o schema ANTES de abrir a transacao
e manda no commit/rollback; mesmo criterio de
`core/db/derived_correction_records._capture_write`). Gravacao que nao altera
o material nao passa daqui (idempotencia): nada reabre. A identidade do
registro (`record_kind`, `record_id`) basta para achar os impactos: o material
que mudou e o DO REGISTRO, e todo impacto vivo sobre ele revisa o mesmo
material — a versao avanca junto, em qualquer carimbo de escopo.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, List, Optional

from core.db.derived_corrections import (
    STATE_PENDING,
    STATE_RETAINED,
    STATUS_PENDING_RECONCILIATION,
    STATUS_RECONCILED,
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def material_change_write(
    db: Any,
    *,
    record_kind: str,
    record_id: int,
    now: Optional[str] = None,
) -> List[int]:
    """Substituiu material decidido: versao +1, impacto `pending`, pedido reaberto.

    Escrita pura (sem lock nem commit) — o dono da transacao manda. Devolve os
    `correction_id` que voltaram a `pending_reconciliation` (pedidos
    `reconciled` que tinham impacto `retained` sobre o material substituido).
    """
    stamp = now or _now_iso()
    cursor = db.conn.cursor()
    reopened: List[int] = []
    touched = cursor.execute(
        "SELECT id, correction_id, state FROM derived_correction_impacts"
        " WHERE record_kind = ? AND record_id = ?"
        "  AND state IN (?, ?)",
        (str(record_kind), int(record_id), STATE_PENDING, STATE_RETAINED),
    ).fetchall()
    for impact in touched:
        cursor.execute(
            "UPDATE derived_correction_impacts"
            " SET state = ?, material_version = material_version + 1,"
            " updated_at = ? WHERE id = ?",
            (STATE_PENDING, stamp, int(impact["id"])),
        )
        if str(impact["state"]) == STATE_RETAINED:
            reopened.append(int(impact["correction_id"]))
    for correction_id in reopened:
        # Material decidido que mudou = reconciliacao pendente de novo: o
        # pedido ja `reconciled` reabre ate a decisao da versao nova.
        cursor.execute(
            "UPDATE derived_corrections SET status = ?, version = version + 1,"
            " updated_at = ? WHERE id = ? AND status = ?",
            (
                STATUS_PENDING_RECONCILIATION,
                stamp,
                int(correction_id),
                STATUS_RECONCILED,
            ),
        )
    return reopened
