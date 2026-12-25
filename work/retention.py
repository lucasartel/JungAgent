"""Retencao e expurgo verificavel do dominio Work (C12c4).

Expurgo por Relation explicita: todos os campos de conteudo de registros
carimbados com ``origin_relation_id`` sao redigidos e o resultado e
verificado campo a campo (``verify_work_purge``). O expurgo endereca o
que esta atribuido — registros com origem NULL (nao classificada) nao sao
alcançaveis sem inferencia, exatamente como no escopo fail-closed.

Auditoria: cada expurgo grava um evento em ``work_experience_events``
sem vinculo com a Relation (origin NULL => master-only), entao auditoria
propria nunca e removida por um expurgo posterior.
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import stat
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

PURGE_RELATION_COLUMN = "origin_relation_id"

# Campos de conteudo por tabela. O substituto e calculado por PRAGMA
# ``notnull``: coluna NOT NULL recebe ``''`` (o schema real exige em
# work_briefs.objective e work_experience_events.summary — NULL dava
# IntegrityError, P1 da revisao do PR #48); as demais recebem NULL.
_PURGE_FIELDS: Dict[str, list] = {
    "work_briefs": [
        "objective",
        "raw_input",
        "extracted_json",
        "source_seed",
        "title_hint",
        "notes",
        "admin_telegram_id",
    ],
    "work_runs": [
        "input_summary",
        "output_summary",
        "metrics_json",
        "errors_json",
        "autonomy_decision_json",
    ],
    "work_artifacts": [
        "title",
        "excerpt",
        "body",
        "slug",
        "tags_json",
        "categories_json",
        "cta",
        "editorial_note",
        "provider_payload_json",
    ],
    "work_delivery_events": ["response_json", "error_message"],
    "work_experience_events": ["summary", "metadata_json"],
    "work_projects": ["description", "directive", "editorial_policy", "seo_policy"],
    "work_project_attachments": ["filename", "stored_path", "extracted_text"],
}


def _table_columns(cursor: sqlite3.Cursor, table: str) -> set:
    cursor.execute(f"PRAGMA table_info({table})")
    return {row[1] for row in cursor.fetchall()}


def _notnull_columns(cursor: sqlite3.Cursor, table: str) -> set:
    """Colunas NOT NULL do schema real (row[3] do PRAGMA table_info)."""
    cursor.execute(f"PRAGMA table_info({table})")
    return {row[1] for row in cursor.fetchall() if row[3]}


def _replacement_for(field: str, notnull: set) -> str:
    # NOT NULL nao aceita NULL: redige para string vazia.
    return "''" if field in notnull else "NULL"


def _table_exists(cursor: sqlite3.Cursor, table: str) -> bool:
    cursor.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table,),
    )
    return cursor.fetchone() is not None


def _data_root() -> Path:
    return Path(__file__).resolve().parents[1] / "data"


def _allowed_file_roots() -> list:
    """Raizes de anexo conhecidas onde o expurgo pode apagar (C12c4).

    O Work grava em ``$RAILWAY_VOLUME_MOUNT_PATH/work_attachments`` (ou
    ``/data/work_attachments``) em producao — aceitar apenas ``data/`` do
    repo deixava o arquivo fisico de pe apos o expurgo (P1 do PR #48).
    Qualquer outro caminho continua bloqueado.
    """
    roots = [_data_root()]
    volume = os.getenv("RAILWAY_VOLUME_MOUNT_PATH")
    if volume:
        roots.append(Path(volume) / "work_attachments")
    if Path("/data").exists():
        roots.append(Path("/data/work_attachments"))
    resolved = []
    for root in roots:
        try:
            resolved.append(root.resolve())
        except OSError:
            continue
    return resolved


def _is_comparable_stored_path(raw_str: str) -> Tuple[Optional[Path], Optional[str]]:
    """Valida se ``stored_path`` pode ser comparado com seguranca sem cwd.

    Retorna ``(resolved_path, None)`` somente quando o caminho e nao vazio,
    sem bytes nulos, absoluto, sem segmentos ``..`` e resolvivel para um
    caminho absoluto canonico. Caso contrario retorna ``(None, reason)``.
    """
    if not raw_str or not raw_str.strip() or "\x00" in raw_str:
        return None, "invalid_live_reference"
    try:
        raw_path = Path(raw_str)
        if not raw_path.is_absolute() or ".." in raw_path.parts:
            return None, "relative_or_traversal_live_reference"
        resolved = raw_path.resolve()
        if not resolved.is_absolute():
            return None, "non_absolute_resolved_reference"
    except (OSError, RuntimeError, ValueError):
        return None, "unresolvable_live_reference"
    return resolved, None


def _inspect_live_references(
    conn, *, exclude_row_ids: Optional[Iterable[int]] = None
) -> Tuple[set, List[str]]:
    """Classifica referencias vivas de ``work_project_attachments``.

    Consulta fresca, executada dentro da trava de upload e sob lock de escrita
    SQLite. Retorna ``(comparable_resolved_paths, uncomparable_raw_refs)``.
    Referencias relativas, com ``..``, vazias/nulas ou que falham ao resolver
    NUNCA sao resolvidas contra o ``cwd`` atual: entram em
    ``uncomparable_raw_refs`` para bloquear a remocao fisica (falha fechada).
    """
    live = set()
    uncomparable: List[str] = []
    cursor = conn.cursor()
    if not _table_exists(cursor, "work_project_attachments"):
        return live, uncomparable
    excluded = [int(rid) for rid in (exclude_row_ids or ()) if rid is not None]
    if excluded:
        placeholders = ", ".join("?" for _ in excluded)
        query = (
            "SELECT DISTINCT stored_path FROM work_project_attachments"
            " WHERE stored_path IS NOT NULL AND stored_path <> ''"
            f" AND rowid NOT IN ({placeholders})"
        )
        rows = cursor.execute(query, tuple(excluded)).fetchall()
    else:
        rows = cursor.execute(
            "SELECT DISTINCT stored_path FROM work_project_attachments"
            " WHERE stored_path IS NOT NULL AND stored_path <> ''"
        ).fetchall()
    for (raw,) in rows:
        if raw is None:
            continue
        raw_str = str(raw)
        resolved, reason = _is_comparable_stored_path(raw_str)
        if reason is not None or resolved is None:
            uncomparable.append(raw_str)
            continue
        live.add(resolved)
    return live, uncomparable


def _live_referenced_paths(conn, *, exclude_row_ids: Optional[Iterable[int]] = None) -> set:
    """Wrapper compativel que retorna apenas caminhos comparaveis (absolutos)."""
    live, _ = _inspect_live_references(conn, exclude_row_ids=exclude_row_ids)
    return live


# Unicos status que comprovam que o anexo da Relation foi tratado com seguranca:
# - removed: arquivo regular sob raiz permitida, sem symlinks, removido e
#   confirmado ausente apos unlink;
# - retained_live_ref: outra linha viva comparavel (fora das linhas em expurgo)
#   ainda referencia exatamente o mesmo arquivo, mantendo o arquivo intacto.
# Qualquer outro status (outside_root, relative_path, symlink_refused, missing,
# ambiguous_live_ref, failed) e pendencia NAO verificavel => clean=False e
# stored_path / linha / conta preservados.
_CLEAN_FILE_STATUSES = frozenset({"removed", "retained_live_ref"})


def _allowed_root_candidates() -> List[Path]:
    """Raizes permitidas (forma absoluta lexical e resolvida, sem duplicatas)."""
    raw_roots = [_data_root()]
    volume = os.getenv("RAILWAY_VOLUME_MOUNT_PATH")
    if volume:
        raw_roots.append(Path(volume) / "work_attachments")
    if Path("/data").exists():
        raw_roots.append(Path("/data/work_attachments"))
    candidates: List[Path] = []
    seen = set()
    for root in raw_roots:
        for variant in (Path(os.path.abspath(str(root))),):
            key = str(variant)
            if key not in seen:
                seen.add(key)
                candidates.append(variant)
        try:
            resolved = root.resolve()
        except (OSError, RuntimeError):
            continue
        key = str(resolved)
        if key not in seen:
            seen.add(key)
            candidates.append(resolved)
    return candidates


def _match_allowed_root(raw_path: Path, roots: List[Path]) -> Optional[Path]:
    """Retorna a raiz permitida que contem ``raw_path`` estritamente abaixo."""
    for root in roots:
        try:
            rel = raw_path.relative_to(root)
        except ValueError:
            continue
        if rel.parts:
            return root
    return None


def _inspect_path_under_root(
    root: Path, rel_parts: Tuple[str, ...]
) -> Optional[Tuple[str, str]]:
    """Valida todos os componentes sob ``root`` sem seguir symlinks.

    Retorna ``None`` somente quando todos os ancestrais sao diretorios reais e
    o destino final e um arquivo regular existente. Caso contrario, retorna
    ``(status, error)`` para falha fechada.
    """
    current = root
    last_idx = len(rel_parts) - 1
    for idx, part in enumerate(rel_parts):
        current = current / part
        try:
            st = os.lstat(current)
        except FileNotFoundError:
            return (
                "missing",
                "file_not_found" if idx == last_idx else "parent_not_found",
            )
        except OSError as exc:
            return ("failed", type(exc).__name__)
        if stat.S_ISLNK(st.st_mode):
            return ("symlink_refused", "symlink_component")
        if idx < last_idx and not stat.S_ISDIR(st.st_mode):
            return ("failed", "parent_not_directory")
        if idx == last_idx and not stat.S_ISREG(st.st_mode):
            return ("failed", "not_a_file")
    return None


def _remove_attached_files_with_report(
    paths,
    *,
    conn=None,
    exclude_row_ids: Optional[Iterable[int]] = None,
) -> Dict[str, Any]:
    """Remove arquivos fisicos sob raizes conhecidas do Work com resultado
    verificavel por arquivo (falha fechada).

    Somente ``removed`` (arquivo regular sem symlinks removido e confirmado
    ausente) e ``retained_live_ref`` (preservado por outra referencia viva
    conferida sob trava compartilhada) resultam em ``clean=True``. Qualquer
    pendencia — ``outside_root``, ``relative_path``, ``symlink_refused``,
    ``missing`` ou ``failed`` (ex.: ``PermissionError``/diretorio ilegivel) —
    resulta em ``clean=False`` para que o chamador preserve ``stored_path`` e
    a conta ate tratamento seguro ou nova tentativa.
    """
    from work.attachments import ATTACHMENT_FILE_LOCK, immediate_sqlite_write_lock

    removed = 0
    failed = 0
    retained = 0
    missing = 0
    outside_root = 0
    symlink_refused = 0
    relative_path = 0
    ambiguous_live_ref = 0
    files = []
    status_by_raw: Dict[str, Dict[str, Any]] = {}
    outcome_by_resolved: Dict[Path, Dict[str, Any]] = {}
    resolved_roots = _allowed_file_roots()
    root_candidates = _allowed_root_candidates()

    # Identifica caminhos nao comparaveis no proprio lote (ex.: mesma Relation
    # ou mesma limpeza contendo um absoluto e um relativo) para evitar apagar
    # o arquivo absoluto quando o relativo pendente poderia apontar para ele.
    batch_uncomparable_count = 0
    seen_batch_raw = set()
    for raw in paths:
        if not raw:
            continue
        raw_str = str(raw)
        if raw_str in seen_batch_raw:
            continue
        seen_batch_raw.add(raw_str)
        _, batch_reason = _is_comparable_stored_path(raw_str)
        if batch_reason is not None:
            batch_uncomparable_count += 1

    with immediate_sqlite_write_lock(conn):
        with ATTACHMENT_FILE_LOCK:
            if conn is not None:
                live, uncomparable_live = _inspect_live_references(
                    conn, exclude_row_ids=exclude_row_ids
                )
            else:
                live, uncomparable_live = set(), []
            live_uncomparable_count = len(uncomparable_live)
            for raw in paths:
                if not raw:
                    continue
                raw_str = str(raw)
                if raw_str in status_by_raw:
                    continue

                try:
                    raw_path = Path(raw_str)
                    is_abs = raw_path.is_absolute()
                    has_dotdot = ".." in raw_path.parts
                    if "\x00" in raw_str:
                        raise ValueError("null_byte_in_path")
                except (OSError, RuntimeError, ValueError) as exc:
                    logger.warning(
                        "work_retention: caminho de anexo invalido (%s)",
                        type(exc).__name__,
                    )
                    entry = {
                        "path": raw_str,
                        "status": "failed",
                        "error": type(exc).__name__,
                    }
                    status_by_raw[raw_str] = entry
                    files.append(entry)
                    failed += 1
                    continue

                if not is_abs or has_dotdot:
                    entry = {
                        "path": raw_str,
                        "status": "relative_path",
                        "error": "relative_or_traversal_path",
                    }
                    status_by_raw[raw_str] = entry
                    files.append(entry)
                    relative_path += 1
                    continue

                matched_root = _match_allowed_root(raw_path, root_candidates)
                if matched_root is None:
                    entry = {
                        "path": raw_str,
                        "status": "outside_root",
                        "error": "outside_allowed_roots",
                    }
                    status_by_raw[raw_str] = entry
                    files.append(entry)
                    outside_root += 1
                    continue

                inspect_parts = raw_path.relative_to(matched_root).parts
                inspection_issue = _inspect_path_under_root(matched_root, inspect_parts)
                if inspection_issue is not None:
                    issue_status, issue_error = inspection_issue
                    if issue_status == "failed":
                        logger.warning(
                            "work_retention: falha ao inspecionar anexo (%s)",
                            issue_error,
                        )
                        failed += 1
                    elif issue_status == "symlink_refused":
                        symlink_refused += 1
                    elif issue_status == "missing":
                        missing += 1
                    entry = {
                        "path": raw_str,
                        "status": issue_status,
                        "error": issue_error,
                    }
                    status_by_raw[raw_str] = entry
                    files.append(entry)
                    continue

                try:
                    candidate = raw_path.resolve()
                except (OSError, RuntimeError, ValueError) as exc:
                    logger.warning(
                        "work_retention: falha ao resolver caminho de anexo (%s)",
                        type(exc).__name__,
                    )
                    entry = {
                        "path": raw_str,
                        "status": "failed",
                        "error": type(exc).__name__,
                    }
                    status_by_raw[raw_str] = entry
                    files.append(entry)
                    failed += 1
                    continue

                if not any(
                    candidate == root or root in candidate.parents
                    for root in resolved_roots
                ):
                    entry = {
                        "path": raw_str,
                        "status": "outside_root",
                        "error": "outside_allowed_roots",
                    }
                    status_by_raw[raw_str] = entry
                    files.append(entry)
                    outside_root += 1
                    continue

                if candidate in outcome_by_resolved:
                    prior = outcome_by_resolved[candidate]
                    entry = dict(prior, path=raw_str)
                    status_by_raw[raw_str] = entry
                    continue

                if candidate in live or os.path.abspath(raw_str) in live:
                    entry = {"path": raw_str, "status": "retained_live_ref"}
                    retained += 1
                elif live_uncomparable_count > 0 or batch_uncomparable_count > 0:
                    entry = {
                        "path": raw_str,
                        "status": "ambiguous_live_ref",
                        "error": (
                            "uncomparable_live_reference"
                            if live_uncomparable_count > 0
                            else "uncomparable_batch_reference"
                        ),
                        "ambiguous_live_ref_count": (
                            live_uncomparable_count + batch_uncomparable_count
                        ),
                    }
                    ambiguous_live_ref += 1
                else:
                    try:
                        raw_path.unlink()
                        try:
                            os.lstat(raw_path)
                        except FileNotFoundError:
                            entry = {"path": raw_str, "status": "removed"}
                            removed += 1
                        except OSError as post_exc:
                            entry = {
                                "path": raw_str,
                                "status": "failed",
                                "error": type(post_exc).__name__,
                            }
                            failed += 1
                        else:
                            entry = {
                                "path": raw_str,
                                "status": "failed",
                                "error": "still_exists",
                            }
                            failed += 1
                    except OSError as exc:
                        logger.warning(
                            "work_retention: falha ao remover anexo (%s)",
                            type(exc).__name__,
                        )
                        entry = {
                            "path": raw_str,
                            "status": "failed",
                            "error": type(exc).__name__,
                        }
                        failed += 1

                outcome_by_resolved[candidate] = entry
                status_by_raw[raw_str] = entry
                files.append(entry)

    unverified = sum(
        1 for item in files if item.get("status") not in _CLEAN_FILE_STATUSES
    )
    return {
        "removed": removed,
        "failed": failed,
        "retained": retained,
        "missing": missing,
        "outside_root": outside_root,
        "symlink_refused": symlink_refused,
        "relative_path": relative_path,
        "ambiguous_live_ref": ambiguous_live_ref,
        "unverified": unverified,
        "files": files,
        "status_by_raw": status_by_raw,
        "clean": unverified == 0,
    }


def _remove_attached_files(paths, *, conn=None) -> int:
    """Wrapper compativel que retorna apenas a contagem de arquivos removidos."""
    return int(
        _remove_attached_files_with_report(paths, conn=conn)["removed"]
    )


def purge_work_for_relation_with_report(
    conn: sqlite3.Connection,
    relation_id: str,
    *,
    remove_files: bool = True,
) -> Dict[str, Any]:
    """Expurga conteudo Work de uma Relation com relatorio verificavel de
    arquivos fisicos.

    Quando ``remove_files=True``, ``stored_path`` so e redigido para linhas
    cujo arquivo foi comprovadamente removido (``removed``) ou preservado por
    referencia viva de outra linha (``retained_live_ref``). Qualquer outro
    status (``outside_root``, ``relative_path``, ``symlink_refused``,
    ``missing``, ``failed``) mantem ``stored_path`` gravado para que
    ``verify_work_purge`` acuse pendencia e permita tratamento seguro ou retry.
    """
    from work.attachments import immediate_sqlite_write_lock

    relation_id = str(relation_id).strip()
    if not relation_id:
        raise ValueError("relation_id obrigatorio para expurgo")

    with immediate_sqlite_write_lock(conn):
        cursor = conn.cursor()
        counts: Dict[str, int] = {}

        # Arquivos fisicos: capturar (rowid, stored_path) ANTES de redigir stored_path.
        attachment_rows = []
        if remove_files and _table_exists(cursor, "work_project_attachments"):
            columns = _table_columns(cursor, "work_project_attachments")
            if PURGE_RELATION_COLUMN in columns and "stored_path" in columns:
                attachment_rows = [
                    (int(row[0]), row[1])
                    for row in cursor.execute(
                        f"SELECT rowid, stored_path FROM work_project_attachments "
                        f"WHERE {PURGE_RELATION_COLUMN} = ? "
                        f"AND stored_path IS NOT NULL AND stored_path <> ''",
                        (relation_id,),
                    ).fetchall()
                ]
        defer_stored_path = bool(remove_files and attachment_rows)

        for table, fields in _PURGE_FIELDS.items():
            if not _table_exists(cursor, table):
                continue
            columns = _table_columns(cursor, table)
            if PURGE_RELATION_COLUMN not in columns:
                continue
            notnull = _notnull_columns(cursor, table)
            table_changes = 0
            for field in fields:
                if field not in columns:
                    continue
                if (
                    defer_stored_path
                    and table == "work_project_attachments"
                    and field == "stored_path"
                ):
                    continue
                replacement = _replacement_for(field, notnull)
                if replacement == "NULL":
                    predicate = f"{field} IS NOT NULL"
                else:
                    predicate = f"{field} IS NOT NULL AND {field} <> {replacement}"
                cursor.execute(
                    f"UPDATE {table} SET {field} = {replacement} "
                    f"WHERE {PURGE_RELATION_COLUMN} = ? AND {predicate}",
                    (relation_id,),
                )
                table_changes += cursor.rowcount if cursor.rowcount > 0 else 0
            if table_changes:
                counts[table] = counts.get(table, 0) + table_changes

        # Fragmentos ruminares derivados das experiences expurgadas: o
        # record_work_experience copia o summary para rumination_fragments —
        # redigir so a experience deixaria o conteudo vivo em outra tabela.
        fragment_changes = _purge_linked_fragments(cursor, relation_id)
        if fragment_changes:
            counts["rumination_fragments"] = fragment_changes

        if remove_files and attachment_rows:
            target_row_ids = [row_id for row_id, _ in attachment_rows]
            file_paths = [raw_path for _, raw_path in attachment_rows]
            file_report = _remove_attached_files_with_report(
                file_paths,
                conn=conn,
                exclude_row_ids=target_row_ids,
            )
            status_by_raw = file_report["status_by_raw"]
            notnull = _notnull_columns(cursor, "work_project_attachments")
            replacement = _replacement_for("stored_path", notnull)
            stored_path_changes = 0
            for row_id, raw_path in attachment_rows:
                entry = status_by_raw.get(str(raw_path))
                if entry is None or entry.get("status") not in _CLEAN_FILE_STATUSES:
                    continue
                cursor.execute(
                    f"UPDATE work_project_attachments SET stored_path = {replacement} "
                    f"WHERE rowid = ? AND {PURGE_RELATION_COLUMN} = ? "
                    f"AND stored_path IS NOT NULL"
                    + ("" if replacement == "NULL" else f" AND stored_path <> {replacement}"),
                    (row_id, relation_id),
                )
                stored_path_changes += cursor.rowcount if cursor.rowcount > 0 else 0
            if stored_path_changes:
                counts["work_project_attachments"] = (
                    counts.get("work_project_attachments", 0) + stored_path_changes
                )
        else:
            file_report = {
                "removed": 0,
                "failed": 0,
                "retained": 0,
                "missing": 0,
                "outside_root": 0,
                "symlink_refused": 0,
                "relative_path": 0,
                "ambiguous_live_ref": 0,
                "unverified": 0,
                "files": [],
                "clean": True,
            }

        if file_report["removed"]:
            counts["files_removed"] = file_report["removed"]
        if file_report["failed"]:
            counts["files_failed"] = file_report["failed"]
        if file_report["retained"]:
            counts["files_retained"] = file_report["retained"]
        if file_report["unverified"]:
            counts["files_unverified"] = file_report["unverified"]

        _audit_purge(conn, relation_id, counts)
        conn.commit()
    return {
        "counts": counts,
        "files": file_report["files"],
        "files_removed": file_report["removed"],
        "files_failed": file_report["failed"],
        "files_retained": file_report["retained"],
        "files_missing": file_report["missing"],
        "files_outside_root": file_report["outside_root"],
        "files_symlink_refused": file_report["symlink_refused"],
        "files_relative_path": file_report["relative_path"],
        "files_ambiguous_live_ref": file_report["ambiguous_live_ref"],
        "files_unverified": file_report["unverified"],
        "files_clean": bool(file_report["clean"]),
    }


def purge_work_for_relation(
    conn: sqlite3.Connection,
    relation_id: str,
    *,
    remove_files: bool = True,
) -> Dict[str, int]:
    """Expurga conteudo Work de uma Relation e audita a operacao.

    Retorna contagem de células redigidas por tabela (mais
    ``files_removed``/``files_failed``/``files_retained`` quando aplicavel).
    """
    return purge_work_for_relation_with_report(
        conn, relation_id, remove_files=remove_files
    )["counts"]


# Campos de conteudo do fragmento ruminal ligado a experiences expurgadas.
# O engine grava o summary em `content` E em `source_quote` ([:500]) —
# limpar so `content` deixava texto relacional vivo com verify reportando
# sucesso (P1 da revisao do PR #48). `source_metadata_json` pode carregar
# titulo/payload derivados.
_FRAGMENT_CONTENT_FIELDS = ("content", "source_quote", "source_metadata_json")


def _fragment_content_fields(cursor: sqlite3.Cursor) -> list:
    """Campos de conteudo do fragmento presentes (com ligacao valida)."""
    if not _table_exists(cursor, "work_experience_events"):
        return []
    exp_cols = _table_columns(cursor, "work_experience_events")
    if PURGE_RELATION_COLUMN not in exp_cols or "rumination_fragment_id" not in exp_cols:
        return []
    if not _table_exists(cursor, "rumination_fragments"):
        return []
    frag_cols = _table_columns(cursor, "rumination_fragments")
    return [field for field in _FRAGMENT_CONTENT_FIELDS if field in frag_cols]


def _purge_linked_fragments(cursor: sqlite3.Cursor, relation_id: str) -> int:
    fields = _fragment_content_fields(cursor)
    if not fields:
        return 0
    notnull = _notnull_columns(cursor, "rumination_fragments")
    changes = 0
    for field in fields:
        replacement = _replacement_for(field, notnull)
        if replacement == "NULL":
            predicate = f"{field} IS NOT NULL"
        else:
            predicate = f"{field} IS NOT NULL AND {field} <> {replacement}"
        cursor.execute(
            f"UPDATE rumination_fragments SET {field} = {replacement} "
            f"WHERE id IN ("
            f"SELECT rumination_fragment_id FROM work_experience_events "
            f"WHERE origin_relation_id = ? AND rumination_fragment_id IS NOT NULL) "
            f"AND {predicate}",
            (relation_id,),
        )
        changes += cursor.rowcount if cursor.rowcount and cursor.rowcount > 0 else 0
    return changes


def _count_linked_fragments(cursor: sqlite3.Cursor, relation_id: str) -> Dict[str, int]:
    fields = _fragment_content_fields(cursor)
    if not fields:
        return {}
    notnull = _notnull_columns(cursor, "rumination_fragments")
    remaining: Dict[str, int] = {}
    for field in fields:
        replacement = _replacement_for(field, notnull)
        if replacement == "NULL":
            predicate = f"{field} IS NOT NULL"
        else:
            predicate = f"{field} IS NOT NULL AND {field} <> {replacement}"
        cursor.execute(
            f"SELECT COUNT(*) FROM rumination_fragments WHERE id IN ("
            f"SELECT rumination_fragment_id FROM work_experience_events "
            f"WHERE origin_relation_id = ? AND rumination_fragment_id IS NOT NULL) "
            f"AND {predicate}",
            (relation_id,),
        )
        remaining[field] = int(cursor.fetchone()[0])
    return remaining


def _audit_purge(conn: sqlite3.Connection, relation_id: str, counts: Dict[str, int]) -> None:
    cursor = conn.cursor()
    columns = _table_columns(cursor, "work_experience_events")
    if not columns:
        return
    event_key = f"retention_purge:{relation_id}:{datetime.now(timezone.utc).isoformat()}"
    summary = f"Expurgo verificável de work para relation {relation_id}"
    metadata = json.dumps(
        {"relation_id": relation_id, "redacted_cells": counts},
        ensure_ascii=False,
    )
    created_at = datetime.now(timezone.utc).isoformat()

    base = ["event_key", "event_type", "summary", "source_kind", "metadata_json"]
    values = [event_key, "retention_purge", summary, "retention_purge", metadata]
    if "source_table" in columns:
        base.insert(3, "source_table")
        values.insert(3, None)
    if "source_id" in columns:
        base.insert(4, "source_id")
        values.insert(4, None)
    if "created_at" in columns:
        base.append("created_at")
        values.append(created_at)
    # Tenancy do evento de auditoria: sem Relation (fica master-only);
    # instancia canonica e registrada quando a coluna existe.
    if "agent_instance" in columns:
        from work.tenancy import current_agent_instance

        base.append("agent_instance")
        values.append(current_agent_instance(conn))

    placeholders = ", ".join("?" for _ in values)
    cursor.execute(
        f"INSERT OR IGNORE INTO work_experience_events ({', '.join(base)}) "
        f"VALUES ({placeholders})",
        tuple(values),
    )


def verify_work_purge(conn: sqlite3.Connection, relation_id: str) -> Dict[str, Dict[str, int]]:
    """Conta células de conteudo restantes por tabela/campo para a Relation.

    Um expurgo limpo retorna apenas zeros; qualquer valor maior que zero
    indica conteudo que sobreviveu (e precisa de tratamento).
    """
    relation_id = str(relation_id).strip()
    cursor = conn.cursor()
    remaining: Dict[str, Dict[str, int]] = {}

    for table, fields in _PURGE_FIELDS.items():
        if not _table_exists(cursor, table):
            continue
        columns = _table_columns(cursor, table)
        if PURGE_RELATION_COLUMN not in columns:
            continue
        notnull = _notnull_columns(cursor, table)
        table_remaining: Dict[str, int] = {}
        for field in fields:
            if field not in columns:
                continue
            replacement = _replacement_for(field, notnull)
            if replacement == "NULL":
                predicate = f"{field} IS NOT NULL"
            else:
                predicate = f"{field} IS NOT NULL AND {field} <> {replacement}"
            cursor.execute(
                f"SELECT COUNT(*) FROM {table} "
                f"WHERE {PURGE_RELATION_COLUMN} = ? AND {predicate}",
                (relation_id,),
            )
            table_remaining[field] = int(cursor.fetchone()[0])
        # So tabelas com alguma conteudo remanescente entram no resultado
        # ({campo: 0} nao conta — schema completo teria todas as tabelas).
        if any(table_remaining.values()):
            remaining[table] = table_remaining
    fragment_remaining = _count_linked_fragments(cursor, relation_id)
    if any(fragment_remaining.values()):
        remaining["rumination_fragments"] = fragment_remaining
    return remaining


def purge_is_clean(remaining: Dict[str, Dict[str, int]]) -> bool:
    """True quando nenhum campo de conteudo sobreviveu ao expurgo."""
    return all(
        count == 0 for fields in remaining.values() for count in fields.values()
    )


def cleanup_expired_attachments(db, *, apply: bool = False) -> Dict:
    """Job de limpeza de anexos vencidos (T3-2). Dry-run por padrão.

    Remove as linhas com ``expires_at`` no passado e os arquivos fisicos
    (mesmas raizes guardadas do expurgo). Banco sem a coluna de TTL ou sem
    vencidos: reporta e nao faz nada. Anexos sem ``expires_at`` (anteriores
    ao TTL) nunca sao tocados — retencao aberta, nao expirada.
    """
    conn = getattr(db, "conn", db)
    cursor = conn.cursor()
    result: Dict = {"expired": [], "removed_files": 0, "applied": apply}
    if not _table_exists(cursor, "work_project_attachments"):
        return result
    if "expires_at" not in _table_columns(cursor, "work_project_attachments"):
        return result
    now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
    if not apply:
        rows = list(
            cursor.execute(
                "SELECT id, stored_path FROM work_project_attachments"
                " WHERE expires_at IS NOT NULL AND expires_at <> ''"
                "   AND expires_at <= ?",
                (now,),
            ).fetchall()
        )
        result["expired"] = [
            {"id": row[0], "stored_path": row[1]} for row in rows
        ]
        return result

    from work.attachments import immediate_sqlite_write_lock

    with immediate_sqlite_write_lock(conn):
        rows = list(
            cursor.execute(
                "SELECT id, stored_path FROM work_project_attachments"
                " WHERE expires_at IS NOT NULL AND expires_at <> ''"
                "   AND expires_at <= ?",
                (now,),
            ).fetchall()
        )
        result["expired"] = [
            {"id": row[0], "stored_path": row[1]} for row in rows
        ]
        if not rows:
            return result
        expired_ids = [row[0] for row in rows]
        # P1 (r1): reenviar o mesmo nome no mesmo projeto REUSA o stored_path —
        # P2 (revisão PR #113): o recheque das referencias vivas acontece dentro
        # da trava compartilhada com o upload, imediatamente antes do unlink.
        # Falha fechada (PR #207): a linha expirada SO e apagada depois de o
        # removedor confirmar removed ou retained_live_ref; em qualquer falha ou
        # pendencia nao verificavel (inclusive referencia viva relativa/nao
        # comparavel) a referencia permanece gravada para retry.
        paths_to_remove = []
        for row in rows:
            path = row[1]
            if path and path not in paths_to_remove:
                paths_to_remove.append(path)
        file_report = _remove_attached_files_with_report(
            paths_to_remove,
            conn=conn,
            exclude_row_ids=expired_ids,
        )
        status_by_raw = file_report["status_by_raw"]
        deletable_ids = []
        for row_id, raw_path in rows:
            if not raw_path:
                deletable_ids.append(row_id)
                continue
            entry = status_by_raw.get(str(raw_path))
            if entry is not None and entry.get("status") in _CLEAN_FILE_STATUSES:
                deletable_ids.append(row_id)
        if deletable_ids:
            cursor.executemany(
                "DELETE FROM work_project_attachments WHERE id = ?",
                [(expired_id,) for expired_id in deletable_ids],
            )
            conn.commit()
    result["removed_files"] = int(file_report["removed"])
    result["deleted_rows"] = len(deletable_ids)
    result["preserved_rows"] = len(expired_ids) - len(deletable_ids)
    result["files_failed"] = int(file_report["failed"])
    result["files_ambiguous_live_ref"] = int(file_report["ambiguous_live_ref"])
    result["files_unverified"] = int(file_report["unverified"])
    result["files"] = file_report["files"]
    result["files_clean"] = bool(file_report["clean"])
    return result


def reconcile_attachment_files(db, *, apply: bool = False) -> Dict:
    """Reconciliacao arquivo<->linha dos anexos (T3-2). Dry-run por padrao.

    - ``missing_files``: linhas cujo ``stored_path`` nao existe mais — apenas
      reporta (a linha e dado; nada e ressuscitado nem deletado aqui);
    - ``orphan_files``: arquivos do diretorio de anexos sem linha
      correspondente — em ``apply`` sao removidos.
    """
    from work.attachments import _resolve_attachment_dir

    conn = getattr(db, "conn", db)
    cursor = conn.cursor()
    result: Dict = {
        "missing_files": [],
        "orphan_files": [],
        "removed_orphans": 0,
        "applied": apply,
    }
    if not _table_exists(cursor, "work_project_attachments"):
        return result
    referenced = set()
    uncomparable_count = 0
    for row in cursor.execute(
        "SELECT id, stored_path FROM work_project_attachments"
        " WHERE stored_path IS NOT NULL AND stored_path <> ''"
    ).fetchall():
        raw_str = str(row[1])
        resolved, reason = _is_comparable_stored_path(raw_str)
        if reason is not None or resolved is None:
            uncomparable_count += 1
            result["missing_files"].append(
                {"id": row[0], "stored_path": row[1]}
            )
            continue
        referenced.add(resolved)
        if not resolved.is_file():
            result["missing_files"].append(
                {"id": row[0], "stored_path": row[1]}
            )

    if uncomparable_count:
        result["ambiguous_live_refs"] = uncomparable_count

    att_dir = _resolve_attachment_dir()
    for entry in sorted(att_dir.iterdir()):
        if not entry.is_file():
            continue
        try:
            if entry.resolve() in referenced:
                continue
        except OSError:
            continue
        result["orphan_files"].append(str(entry))

    if apply and result["orphan_files"] and not uncomparable_count:
        removed = 0
        for raw in result["orphan_files"]:
            try:
                Path(raw).unlink()
                removed += 1
            except OSError:
                continue
        result["removed_orphans"] = removed
    return result


def run_attachment_lifecycle(db) -> Dict:
    """Um ciclo do vida dos anexos (C12g): expiracao aplicada + auditoria.

    - **expiracao aplicada**: ``cleanup_expired_attachments(apply=True)``. O
      gatilho ja foi decidido no upload, quando ``expires_at`` recebeu o TTL
      de ``WORK_ATTACHMENT_TTL_DAYS`` — vencer a prazo e politica existente,
      nao uma decisao nova de apagamento;
    - **auditoria sem apagar**: ``reconcile_attachment_files(apply=False)``
      reporta linhas sem arquivo e arquivos sem linha. Apagar arquivo nao
      referenciado continua sendo acionamento manual
      (``scripts/cleanup_work_attachments.py --apply``), porque um arquivo
      orfao nao prova que ninguem o use fora desta tabela.

    Banco sem ``work_project_attachments`` ou sem a coluna de TTL: os dois
    helpers reportam e nada acontece (mesmo contrato de antes).
    """
    expired = cleanup_expired_attachments(db, apply=True)
    audit = reconcile_attachment_files(db, apply=False)
    return {
        "expired_rows": len(expired.get("expired") or []),
        "removed_files": int(expired.get("removed_files") or 0),
        "missing_files": len(audit.get("missing_files") or []),
        "orphan_files": len(audit.get("orphan_files") or []),
        "audited_at": datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S"),
    }


async def attachment_retention_scheduler(
    db,
    *,
    warmup_seconds: float = 300,
    interval_seconds: float = 21600,
    sleep=None,
    to_thread=None,
) -> None:
    """Roda o ciclo de vida dos anexos em loop (C12g).

    Mesmo desenho dos demais jobs do ``lifespan`` do ``main.py``: espera o
    aquecimento, executa cada rodada em thread (I/O de arquivo) e nunca derruba
    o loop por erro de uma rodada. ``sleep`` e ``to_thread`` sao injetaveis
    para o teste nao precisar de relogio real.
    """
    import asyncio

    _sleep = asyncio.sleep if sleep is None else sleep
    _to_thread = asyncio.to_thread if to_thread is None else to_thread

    logger.info(
        "⏳ [ANEXOS] Aguardando %ss antes da primeira rodada do ciclo de vida...",
        warmup_seconds,
    )
    await _sleep(warmup_seconds)

    while True:
        try:
            result = await _to_thread(run_attachment_lifecycle, db)
            if any(
                result.get(key)
                for key in ("expired_rows", "removed_files", "missing_files", "orphan_files")
            ):
                logger.info("🗂️ [ANEXOS] Ciclo de vida: %s", result)
        except Exception as exc:  # noqa: BLE001 — o loop sobrevive a uma rodada
            logger.error("❌ Erro no ciclo de vida dos anexos: %s", exc)

        await _sleep(interval_seconds)
