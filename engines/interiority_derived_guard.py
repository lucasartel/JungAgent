"""Retencao de derivados de experiencias MCP bloqueadas (Corte 0).

Uma leitura metaconsciente (``meta_consciousness#id``) ou um estado de
vontade (``will_state#id``) vinculado por ``interiority_assimilation_events``
carrega texto derivado de uma experiencia admitida. Quando essa experiencia
tem correcao ``pending`` ou ``retracted`` no ledger, o derivado NAO pode ser
servido nem reenviado a prompts (meta le a vontade; vontade le a meta).

Somente leitura e fail-closed por escopo de instancia: nada aqui reconcilia,
apaga ou decide correcao; so informa quais derivados ficam retidos. Sem as
tabelas do circuito (bancos pre-migracao) nao ha derivado a reter.

Will e meta registram (ids, fora do prompt) o que leram; a retencao se propaga
por essas arestas nos dois sentidos, e uma ref invalida, inexistente ou fora da
instancia retem so o registro afetado (fail-closed por registro).
"""
from __future__ import annotations

import json
import sqlite3
from typing import Any, List, Optional, Set, Tuple

DERIVED_META = "meta_consciousness"
DERIVED_WILL = "will_state"

_BLOCKING = ("pending", "retracted")
DEPENDENCY_KEY = "derived_dependency_refs"
_READER_TABLES = {
    DERIVED_META: "agent_meta_consciousness",
    DERIVED_WILL: "agent_will_states",
}
_CHUNK = 400


def _safe_id(value: Any) -> Optional[int]:
    from engines.rumination_experience_retention import safe_record_id

    return safe_record_id(value)


def _conn(db_or_conn: Any) -> sqlite3.Connection:
    return getattr(db_or_conn, "conn", db_or_conn)


def _tables_present(conn: sqlite3.Connection) -> bool:
    found = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name IN (?, ?)",
            ("interiority_assimilation_events", "derived_correction_impacts"),
        )
    }
    return len(found) == 2


def _direct_withheld(db_or_conn: Any, *, agent_instance: str, kind: str) -> Set[int]:
    """Ids de ``kind`` retidos pelo vinculo direto ou pelos refs de ruminacao lidos."""
    conn = _conn(db_or_conn)
    instance = str(agent_instance or "").strip()
    if not instance:
        return set()
    # A2.5: a Will state / meta reading that read a retracted rumination
    # derivative (recorded as ids in its summary) is withheld as well.
    table = _READER_TABLES.get(kind)
    held: Set[int] = set()
    if table:
        from engines.rumination_experience_retention import withheld_readers

        held = withheld_readers(conn, instance, table)
    if not _tables_present(conn):
        return held
    placeholders = ",".join("?" for _ in _BLOCKING)
    blocked = sorted({
        record
        for record in (
            _safe_id(row[0])
            for row in conn.execute(
                "SELECT DISTINCT record_id FROM derived_correction_impacts "
                "WHERE agent_instance = ? AND record_kind = 'experience' "
                f"AND state IN ({placeholders})",
                (instance, *_BLOCKING),
            )
        )
        if record is not None
    })
    withheld: Set[int] = set(held)
    prefix = f"{kind}#"
    for start in range(0, len(blocked), _CHUNK):
        chunk = blocked[start:start + _CHUNK]
        marks = ",".join("?" for _ in chunk)
        rows = conn.execute(
            "SELECT derived_ref FROM interiority_assimilation_events "
            "WHERE agent_instance = ? AND derived_ref LIKE ? "
            f"AND experience_id IN ({marks})",
            (instance, prefix + "%", *chunk),
        ).fetchall()
        for row in rows:
            ref = str(row[0] or "")
            if not ref.startswith(prefix):
                continue
            record = _safe_id(ref[len(prefix):])
            if record is not None:
                withheld.add(record)
    return withheld


def _has_columns(conn: sqlite3.Connection, table: str, *columns: str) -> bool:
    found = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    return bool(found) and set(columns) <= found


def _parse_dependencies(raw: Any) -> Optional[Set[Tuple[str, int]]]:
    """``(kind, id)`` pairs of a row's recorded dependencies; None = unreadable."""
    try:
        summary = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(summary, dict):
        return None
    refs = summary.get(DEPENDENCY_KEY)
    if not isinstance(refs, list):
        return None
    out: Set[Tuple[str, int]] = set()
    for ref in refs:
        prefix, _, tail = ref.partition("#") if isinstance(ref, str) else ("", "", "")
        record = _safe_id(tail)
        if prefix not in _READER_TABLES or record is None:
            return None
        out.add((prefix, record))
    return out


def _dependencies(conn: sqlite3.Connection, instance: str, kind: str):
    """Row id -> dependencies (Will states read by meta, meta readings read by Will)."""
    table = _READER_TABLES[kind]
    if not _has_columns(conn, table, "id", "source_summary_json"):
        return {}
    scoped = _has_columns(conn, table, "agent_instance")
    where = "(agent_instance = ? OR agent_instance IS NULL) AND " if scoped else ""
    rows = conn.execute(
        f"SELECT id, source_summary_json FROM {table} "
        f"WHERE {where}source_summary_json LIKE ?",
        ((instance,) if scoped else ()) + (f"%{DEPENDENCY_KEY}%",),
    ).fetchall()
    return {int(row[0]): _parse_dependencies(row[1]) for row in rows}


def _present_ids(
    conn: sqlite3.Connection, instance: str, kind: str, ids: Set[int]
) -> Set[int]:
    """Ids that exist in the queried instance (a ref to another one is absent)."""
    table = _READER_TABLES[kind]
    wanted = sorted(ids)
    found: Set[int] = set()
    if not wanted or not _has_columns(conn, table, "id"):
        return found
    scoped = _has_columns(conn, table, "agent_instance")
    where = " AND (agent_instance = ? OR agent_instance IS NULL)" if scoped else ""
    for start in range(0, len(wanted), _CHUNK):
        chunk = wanted[start:start + _CHUNK]
        marks = ",".join("?" for _ in chunk)
        found.update(int(r[0]) for r in conn.execute(
            f"SELECT id FROM {table} WHERE id IN ({marks}){where}",
            (*chunk, *((instance,) if scoped else ()))))
    return found


def _propagate(conn: sqlite3.Connection, instance: str, seeds: dict) -> dict:
    """Fixed point of ``seeds`` over the recorded Will <-> meta read edges.

    A row joins the set when it read a member, an unreadable ref or a row that
    no longer exists in this instance. Both directions, chains and cycles.
    """
    held = {k: set(v) for k, v in seeds.items()}
    deps = {k: _dependencies(conn, instance, k) for k in _READER_TABLES}
    wanted = {k: set() for k in _READER_TABLES}
    for rows in deps.values():
        for refs in rows.values():
            for ref_kind, ref_id in refs or ():
                wanted[ref_kind].add(ref_id)
    present = {k: _present_ids(conn, instance, k, wanted[k]) for k in _READER_TABLES}
    changed = True
    while changed:
        changed = False
        for k, rows in deps.items():
            for row_id, refs in rows.items():
                if row_id in held[k]:
                    continue
                if refs is None or any(
                        ref_id not in present[ref_kind] or ref_id in held[ref_kind]
                        for ref_kind, ref_id in refs):
                    held[k].add(row_id)
                    changed = True
    return held


def withheld_derived_ids(db_or_conn: Any, *, agent_instance: str, kind: str) -> Set[int]:
    """Ids de derivados ``kind`` retidos, inclusive por dependencia transitiva.

    Alem do vinculo direto e dos refs de ruminacao lidos, uma leitura Will ou
    meta que leu (ids gravados fora do prompt) um estado/leitura retido, ou que
    leu um que nao existe mais (na instancia) ou cuja ref e invalida, tambem
    fica retida. O ponto fixo cobre os dois sentidos e ciclos.
    """
    conn = _conn(db_or_conn)
    instance = str(agent_instance or "").strip()
    if not instance or kind not in _READER_TABLES:
        return _direct_withheld(db_or_conn, agent_instance=agent_instance, kind=kind)
    seeds = {
        k: _direct_withheld(conn, agent_instance=instance, kind=k)
        for k in _READER_TABLES
    }
    return _propagate(conn, instance, seeds)[kind]


def experience_derived_ids(db_or_conn: Any, *, agent_instance: str, kind: str) -> Set[int]:
    """Ids de ``kind`` cujo texto pode derivar de experiencias (qualquer estado).

    Vinculo direto no ledger, ruminacao derivada lida ou dependencia (a qualquer
    distancia) de outra leitura nessa condicao. Serve para a fase manter apenas
    referencias quando um estado herdou texto derivado pela outra ponta.
    """
    from engines.rumination_experience_retention import derived_readers

    conn = _conn(db_or_conn)
    instance = str(agent_instance or "").strip()
    if not instance or kind not in _READER_TABLES:
        return set()
    seeds = {k: derived_readers(conn, instance, t) for k, t in _READER_TABLES.items()}
    if _tables_present(conn):
        for k in _READER_TABLES:
            seeds[k] |= _linked_ids(conn, instance, k)
    return _propagate(conn, instance, seeds)[kind]


def _linked_ids(conn: sqlite3.Connection, instance: str, kind: str) -> Set[int]:
    """Ids de ``kind`` ligados no ledger a qualquer experiencia."""
    prefix = f"{kind}#"
    out: Set[int] = set()
    for (ref,) in conn.execute(
            "SELECT derived_ref FROM interiority_assimilation_events "
            "WHERE agent_instance = ? AND derived_ref LIKE ?", (instance, prefix + "%")):
        record = _safe_id(str(ref or "")[len(prefix):])
        if record is not None:
            out.add(record)
    return out


def is_withheld(db_or_conn: Any, *, agent_instance: str, kind: str, record_id: Any) -> bool:
    """True quando o derivado ``kind#record_id`` esta retido."""
    rid = _safe_id(record_id)
    if rid is None:
        return False
    return rid in withheld_derived_ids(
        db_or_conn, agent_instance=agent_instance, kind=kind
    )


def exclusion_clause(
    db_or_conn: Any, *, agent_instance: str, kind: str, column: str = "id"
) -> Tuple[str, List[Any]]:
    """Fragmento `` AND <coluna> NOT IN (...)`` para leitores SQL de derivados."""
    ids = sorted(
        withheld_derived_ids(db_or_conn, agent_instance=agent_instance, kind=kind)
    )
    if not ids:
        return "", []
    return f" AND {column} NOT IN ({','.join('?' for _ in ids)})", list(ids)


# ---------------------------------------------------------------------------
# Persistencia do ciclo: referencias no lugar do texto derivado
# ---------------------------------------------------------------------------

REDACTED_MARK = "interiority_derived"

# Chaves do estado mental que NAO nascem de meta/will (nem de texto derivado
# de experiencia). Tudo o mais (leitura metaconsciente, vontade, vies de
# resposta, identidade temporal) pode carregar o derivado e fica de fora.
_SAFE_STATE_KEYS = (
    "generated_at", "agent_instance", "for_user", "self_kernel", "current_phase",
    "dominant_conflict", "relational_stance", "epistemic_hunger",
    "active_possible_self", "dream_residue", "world_knowledge_signal",
    "knowledge_gaps",
)


def reference_only(reading: Any) -> dict:
    """Referencia de um derivado: ids/estado, nunca o texto."""
    data = reading if isinstance(reading, dict) else {}
    return {
        "id": data.get("id"),
        "status": data.get("status"),
        "cycle_id": data.get("cycle_id"),
        "redacted": REDACTED_MARK,
    }


def safe_mind_state(state: Any) -> dict:
    """Estado mental sem os campos que podem carregar texto derivado."""
    data = state if isinstance(state, dict) else {}
    out = {key: data[key] for key in _SAFE_STATE_KEYS if key in data}
    out["redacted"] = REDACTED_MARK
    return out
