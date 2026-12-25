"""Work project attachments mixin.

Handles file upload, PDF text extraction, and attachment listing for
work_projects. Replaces the parallel work_task_attachments system.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import sqlite3
import tempfile
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from work.common import _now_iso
from work.tenancy import tenancy_insert_columns, tenancy_insert_placeholders, tenancy_insert_values

logger = logging.getLogger(__name__)

# Trava unica entre a escrita do upload e a exclusao fisica da limpeza
# automatica (revisao da PR #113): o unlink do job so acontece sem nenhuma
# linha viva apontando para o caminho, e o upload grava arquivo + linha como
# uma unidade. Fecha a fresta em que um reenvio do mesmo nome reutilizava o
# stored_path do anexo expirado entre a consulta de sobreviventes e o apagao.
ATTACHMENT_FILE_LOCK = threading.Lock()


def _promote_open_transaction_to_write_lock(conn) -> None:
    """Promove uma transacao SQLite aberta (ex.: diferida) para escrita.

    Quando ``conn.in_transaction`` ja e ``True``, ``BEGIN IMMEDIATE`` nao e
    permitido — e uma transacao diferida pode ainda nao deter o lock de
    escrita (RESERVED). Regravar ``PRAGMA main.user_version`` com o mesmo
    valor inteiro dentro de um ``SAVEPOINT`` adquire o lock de escrita sem
    alterar dados/esquema nem encerrar a transacao externa; em caso de
    conflito (ex.: ``database is locked`` ou snapshot obsoleto em WAL),
    o savepoint e desfeito e o erro e propagado ANTES da trava de arquivo.
    """
    sp_name = f"_jung_wl_{threading.get_ident()}"
    row = conn.execute("PRAGMA main.user_version").fetchone()
    if row is None:
        raise sqlite3.OperationalError("unable to acquire sqlite write lock")
    version = int(row[0])
    conn.execute(f"SAVEPOINT {sp_name}")
    try:
        conn.execute(f"PRAGMA main.user_version = {version}")
        conn.execute(f"RELEASE SAVEPOINT {sp_name}")
    except BaseException:
        try:
            conn.execute(f"ROLLBACK TO SAVEPOINT {sp_name}")
            conn.execute(f"RELEASE SAVEPOINT {sp_name}")
        except sqlite3.Error:
            pass
        raise


@contextmanager
def immediate_sqlite_write_lock(conn):
    """Serializa escrita de anexo entre processos garantindo lock de escrita.

    Ordem unica de travas em todos os caminhos: SQLite (escrita) primeiro,
    ``ATTACHMENT_FILE_LOCK`` depois, I/O de arquivo por ultimo.

    - Sem transacao aberta: adquire ``BEGIN IMMEDIATE``, faz ROLLBACK em saida
      sem commit/com excecao e restaura ``isolation_level``.
    - Com transacao ja aberta (possivelmente diferida): promove a transacao
      existente para escrita via ``_promote_open_transaction_to_write_lock``.
      Se nao for possivel obter o lock de escrita, levanta ``OperationalError``
      antes de o chamador tocar em trava de arquivo ou disco.
    """
    has_isolation_attr = (
        conn is not None
        and hasattr(conn, "isolation_level")
        and hasattr(conn, "in_transaction")
    )
    if not has_isolation_attr:
        yield False
        return
    if conn.in_transaction:
        _promote_open_transaction_to_write_lock(conn)
        yield False
        return
    original_isolation = conn.isolation_level
    began = False
    try:
        conn.isolation_level = None
        conn.execute("BEGIN IMMEDIATE")
        began = True
        yield True
    finally:
        if began:
            try:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
            except Exception:
                pass
        conn.isolation_level = original_isolation


def _attachment_ttl_days() -> int:
    """TTL do anexo em dias (T3-2). Default 90; env inválida cai no default."""
    raw = os.getenv("WORK_ATTACHMENT_TTL_DAYS", "90") or "90"
    try:
        return max(1, int(raw))
    except ValueError:
        return 90


def attachment_expiry_iso() -> str:
    """``expires_at`` no formato de ``_now_iso`` (UTC `%Y-%m-%d %H:%M:%S` —
    ordena lexicograficamente, mesmo contrato da comparação do job)."""
    moment = datetime.utcnow() + timedelta(days=_attachment_ttl_days())
    return moment.strftime("%Y-%m-%d %H:%M:%S")


def _guess_mime_type(filename: str) -> str:
    ext = Path(filename).suffix.lower()
    return {
        ".pdf": "application/pdf",
        ".doc": "application/msword",
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".xls": "application/vnd.ms-excel",
        ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ".csv": "text/csv",
        ".txt": "text/plain",
        ".md": "text/markdown",
        ".epub": "application/epub+zip",
    }.get(ext, "application/octet-stream")


def _resolve_attachment_dir() -> Path:
    volume = os.getenv("RAILWAY_VOLUME_MOUNT_PATH")
    if volume:
        path = Path(volume) / "work_attachments"
    elif os.path.exists("/data"):
        path = Path("/data/work_attachments")
    else:
        path = Path(__file__).resolve().parents[1] / "data" / "work_attachments"
    path = path.resolve()
    path.mkdir(parents=True, exist_ok=True)
    return path


def _allocate_backup_path(stored_path: Path) -> Path:
    """Retorna um caminho de backup previsivel ao lado de ``stored_path``."""
    base = stored_path.with_name(f"{stored_path.name}.bak")
    candidate = base
    idx = 1
    while os.path.lexists(candidate):
        candidate = stored_path.with_name(f"{stored_path.name}.bak.{idx}")
        idx += 1
    return candidate


class WorkAttachmentMixin:
    """Mixin for work_projects file attachments."""

    def save_project_attachment(
        self,
        *,
        project_id: int,
        filename: str,
        content: bytes,
        uploaded_by: str = "admin",
        extract_text: bool = True,
    ) -> Dict[str, Any]:
        project = self.get_project(project_id)
        if not project:
            raise ValueError("Projeto nao encontrado")

        att_dir = _resolve_attachment_dir()
        safe_name = Path(filename).name or f"attachment_project{project_id}"
        stored_path = (att_dir / f"project{project_id}_{safe_name}").resolve()
        size_bytes = len(content)
        mime_type = _guess_mime_type(filename)

        cursor = self.db.conn.cursor()
        # Revisao da PR #113 / #207: garante lock de escrita do SQLite ANTES
        # da trava de arquivo e de qualquer escrita em disco (inclusive quando
        # ja ha transacao diferida aberta). Os bytes vao para arquivo temporario
        # no mesmo diretorio e so substituem ``stored_path`` apos o INSERT ter
        # sucesso; qualquer erro preserva/restaura o arquivo existente.
        sp_insert = f"_jung_att_ins_{threading.get_ident()}"
        with immediate_sqlite_write_lock(self.db.conn):
            with ATTACHMENT_FILE_LOCK:
                fd, tmp_name = tempfile.mkstemp(
                    prefix=f".tmp_project{project_id}_",
                    dir=str(att_dir),
                )
                tmp_path = Path(tmp_name)
                backup_path: Optional[Path] = None
                backup_allocated = False
                replaced = False
                committed = False
                restore_succeeded = False
                savepoint_open = False
                try:
                    with os.fdopen(fd, "wb") as tmp_file:
                        tmp_file.write(content)
                        tmp_file.flush()
                        os.fsync(tmp_file.fileno())
                    cursor.execute(f"SAVEPOINT {sp_insert}")
                    savepoint_open = True
                    cursor.execute(
                        f"""
                        INSERT INTO work_project_attachments (
                            project_id, filename, stored_path, size_bytes, mime_type,
                            uploaded_by, extraction_status, {tenancy_insert_columns()},
                            uploaded_at, expires_at
                        ) VALUES (?, ?, ?, ?, ?, ?, 'pending', {tenancy_insert_placeholders()}, ?, ?)
                        """,
                        (project_id, safe_name, str(stored_path), size_bytes, mime_type,
                         uploaded_by, *tenancy_insert_values(
                             self.db,
                             # C12f (T3-2): o anexo herda a Relation da LINHA DE ORIGEM
                             # (o projeto) — Seção 4 da auditoria: nunca org inferida do
                             # admin; sem Relation no projeto a origem fica NULL.
                             origin_relation_id=(project or {}).get("origin_relation_id"),
                         ), _now_iso(), attachment_expiry_iso()),
                    )
                    attachment_id = cursor.lastrowid
                    if os.path.lexists(stored_path):
                        backup_path = _allocate_backup_path(stored_path)
                        backup_allocated = True
                        shutil.copy2(stored_path, backup_path, follow_symlinks=False)
                    os.replace(tmp_path, stored_path)
                    replaced = True
                    cursor.execute(f"RELEASE SAVEPOINT {sp_insert}")
                    savepoint_open = False
                    self.db.conn.commit()
                    committed = True
                except BaseException as exc:
                    if savepoint_open:
                        try:
                            cursor.execute(f"ROLLBACK TO SAVEPOINT {sp_insert}")
                            cursor.execute(f"RELEASE SAVEPOINT {sp_insert}")
                        except sqlite3.Error:
                            pass
                    if replaced and not committed:
                        if backup_path is not None and os.path.lexists(backup_path):
                            try:
                                os.replace(backup_path, stored_path)
                                restore_succeeded = True
                            except OSError as restore_exc:
                                logger.error(
                                    "save_project_attachment: falha ao restaurar backup %s apos erro (%s: %s)",
                                    backup_path,
                                    type(restore_exc).__name__,
                                    restore_exc,
                                )
                                raise RuntimeError(
                                    f"Falha ao salvar anexo ({exc}) e ao restaurar backup; "
                                    f"backup preservado em {backup_path}: {restore_exc}"
                                ) from exc
                        elif os.path.lexists(stored_path):
                            try:
                                stored_path.unlink()
                                restore_succeeded = True
                            except OSError as cleanup_exc:
                                logger.error(
                                    "save_project_attachment: falha ao remover arquivo novo %s apos erro (%s: %s)",
                                    stored_path,
                                    type(cleanup_exc).__name__,
                                    cleanup_exc,
                                )
                                raise RuntimeError(
                                    f"Falha ao salvar anexo ({exc}) e ao remover arquivo novo "
                                    f"{stored_path}: {cleanup_exc}"
                                ) from exc
                        else:
                            restore_succeeded = True
                    raise
                finally:
                    if os.path.lexists(tmp_path):
                        try:
                            tmp_path.unlink()
                        except OSError:
                            pass
                    can_delete_backup = (
                        backup_path is not None
                        and backup_allocated
                        and (committed or not replaced or restore_succeeded)
                    )
                    if can_delete_backup and os.path.lexists(backup_path):
                        try:
                            backup_path.unlink()
                        except OSError:
                            pass

        if extract_text and mime_type == "application/pdf":
            self._extract_and_store_project_pdf(attachment_id, str(stored_path))

        return self.get_project_attachment(attachment_id) or {"id": attachment_id}

    def extract_project_pdf(self, attachment_id: int, file_path: str) -> Dict[str, Any]:
        """Extrai o texto do PDF **sem escrever no banco**.

        Separar extração de gravação é o que permite ao retry validar a posse
        da tentativa ANTES de alterar o anexo: um executor antigo não pode
        sobrescrever o resultado de um mais novo no próprio anexo.
        """
        from engines.work_task_manager import extract_pdf_text

        result = extract_pdf_text(file_path) or {}
        status = result.get("status", "failed")
        extracted_text = result.get("text", "") if status == "extracted" else None
        if extracted_text and len(extracted_text) > 200_000:
            extracted_text = extracted_text[:200_000] + "\n\n[texto truncado]"
        return {
            "status": status,
            "text": extracted_text,
            "page_count": result.get("page_count"),
            "word_count": result.get("word_count"),
            "error": result.get("error"),
        }

    def store_project_extraction(
        self,
        attachment_id: int,
        result: Dict[str, Any],
        *,
        cursor: Any = None,
        commit: bool = True,
    ) -> int:
        """Persiste o resultado da extração no anexo.

        ``cursor``/``commit`` permitem que o chamador controle a transação
        (o retry grava anexo e fila juntos). Retorna o número de linhas
        afetadas — 0 significa que o anexo não existe mais.
        """
        status = str(result.get("status") or "failed")
        extracted_text = result.get("text") if status == "extracted" else None
        own_cursor = cursor is None
        cur = cursor or self.db.conn.cursor()
        cur.execute(
            """
            UPDATE work_project_attachments
            SET extracted_text = ?, extraction_status = ?,
                page_count = COALESCE(?, page_count),
                word_count = COALESCE(?, word_count),
                extracted_at = ?
            WHERE id = ?
            """,
            (extracted_text, status, result.get("page_count"),
             result.get("word_count"), _now_iso(), int(attachment_id)),
        )
        affected = cur.rowcount
        if own_cursor and commit:
            self.db.conn.commit()
        return int(affected)

    def _extract_and_store_project_pdf(
        self, attachment_id: int, file_path: str
    ) -> Dict[str, Any]:
        try:
            result = self.extract_project_pdf(attachment_id, file_path)
            self.store_project_extraction(attachment_id, result)
            if result.get("status") != "extracted":
                # Falha sem exceção (extrator devolveu 'failed'): também
                # entra na fila de retry (F-4).
                try:
                    from work.extraction_retry import enqueue_extraction_failure

                    enqueue_extraction_failure(
                        self.db,
                        table="work_project_attachments",
                        attachment_id=attachment_id,
                        stored_path=file_path,
                    )
                except Exception as queue_exc:
                    logger.warning(
                        "extract_and_store_project_pdf: enqueue retry failed id=%s error=%s",
                        attachment_id,
                        queue_exc,
                    )
            return result
        except Exception as exc:
            cursor = self.db.conn.cursor()
            cursor.execute(
                "UPDATE work_project_attachments SET extraction_status = 'failed' WHERE id = ?",
                (attachment_id,),
            )
            self.db.conn.commit()
            # R1a-2 (F-4): falha de extração não é final — entra na fila de
            # retry com o dono herdado do anexo.
            try:
                from work.extraction_retry import enqueue_extraction_failure

                enqueue_extraction_failure(
                    self.db,
                    table="work_project_attachments",
                    attachment_id=attachment_id,
                    stored_path=file_path,
                )
            except Exception as queue_exc:
                logger.warning(
                    "extract_and_store_project_pdf: enqueue retry failed id=%s error=%s",
                    attachment_id,
                    queue_exc,
                )
            return {"status": "failed", "error": str(exc)}

    def list_project_attachments(self, project_id: int) -> List[Dict[str, Any]]:
        cursor = self.db.conn.cursor()
        cursor.execute(
            """
            SELECT id, project_id, filename, stored_path, size_bytes, mime_type,
                   uploaded_at, uploaded_by, extraction_status,
                   extracted_at, page_count, word_count
            FROM work_project_attachments
            WHERE project_id = ?
            ORDER BY uploaded_at ASC
            """,
            (int(project_id),),
        )
        cols = [d[0] for d in cursor.description]
        return [dict(zip(cols, row)) for row in cursor.fetchall()]

    def get_project_attachment(self, attachment_id: int) -> Optional[Dict[str, Any]]:
        cursor = self.db.conn.cursor()
        cursor.execute(
            "SELECT * FROM work_project_attachments WHERE id = ?",
            (int(attachment_id),),
        )
        row = cursor.fetchone()
        if not row:
            return None
        cols = [d[0] for d in cursor.description]
        return dict(zip(cols, row))

    def get_project_attachment_text(self, project_id: int, limit_chars: int = 5000) -> str:
        """Return extracted text from the first PDF attachment of a project."""
        attachments = self.list_project_attachments(int(project_id))
        for att in attachments:
            if att.get("extraction_status") == "extracted":
                raw = self.get_project_attachment(att["id"])
                if raw and raw.get("extracted_text"):
                    text = raw["extracted_text"]
                    if limit_chars and len(text) > limit_chars:
                        return text[:limit_chars] + "..."
                    return text
        return ""

    def read_project_pages(
        self,
        project_id: int,
        *,
        start_page: int,
        end_page: int,
        max_chars: int = 60_000,
    ) -> Dict[str, Any]:
        """Read an exact, bounded page range from a project's PDF.

        The stored PDF is authoritative. Page-delimited extracted text is only
        a fallback for newer attachments; legacy concatenated text is rejected
        because proportional slicing cannot support page-level provenance.
        """
        requested_start = max(1, int(start_page))
        requested_end = max(requested_start, int(end_page))
        char_budget = max(4_000, int(max_chars))

        attachments = self.list_project_attachments(int(project_id))
        candidates = [
            item for item in attachments
            if item.get("mime_type") == "application/pdf"
            and item.get("extraction_status") == "extracted"
        ]
        if not candidates:
            return {
                "verified": False,
                "reason": "reading_pdf_not_extracted",
                "requested_start_page": requested_start,
                "requested_end_page": requested_end,
            }

        attachment = candidates[0]
        raw = self.get_project_attachment(int(attachment["id"])) or attachment
        pages: List[str] = []
        source_mode = "stored_pdf"
        total_pages = int(raw.get("page_count") or 0)
        stored_path = Path(str(raw.get("stored_path") or ""))
        # F-5/L2: motivo de falha de ACESSO, distinto de faixa impossivel.
        pdf_open_error: Optional[str] = None

        def _range_beyond(total: int) -> Dict[str, Any]:
            """Inicio alem da ultima pagina do PDF.

            Motivo proprio, para o agendador nao recriar o mesmo pedido
            impossivel. Nao avanca progresso nem conclui o livro.
            """
            return {
                "verified": False,
                "reason": "reading_range_beyond_pagination",
                "attachment_id": attachment.get("id"),
                "requested_start_page": requested_start,
                "requested_end_page": requested_end,
                "total_pages": total,
            }

        if stored_path.is_file():
            try:
                from PyPDF2 import PdfReader

                reader = PdfReader(str(stored_path))
                total_pages = len(reader.pages)
                # O fim e normalizado para >= inicio, entao limitar so o
                # fim nao resolve: 171 > 170 continuaria vazio. O inicio
                # precisa ser testado contra a paginacao FISICA.
                if requested_start > total_pages:
                    return _range_beyond(total_pages)
                upper = min(requested_end, total_pages)
                for page_number in range(requested_start, upper + 1):
                    pages.append(reader.pages[page_number - 1].extract_text() or "")
            except Exception as exc:
                pdf_open_error = type(exc).__name__
                logger.warning("reading_pages: stored PDF could not be read: %s", exc)
                pages = []
        else:
            pdf_open_error = "file_not_found"

        if not pages:
            extracted_text = str(raw.get("extracted_text") or "")
            delimited_pages = extracted_text.split("\f") if "\f" in extracted_text else []
            if not delimited_pages:
                # Sem fallback: distingue ACESSO ao arquivo (falha de
                # leitura) de faixa impossivel (tratada acima).
                return {
                    "verified": False,
                    "reason": (
                        "reading_pdf_unavailable"
                        if pdf_open_error
                        else "reading_exact_pages_unavailable"
                    ),
                    "attachment_id": attachment.get("id"),
                    "filename": attachment.get("filename"),
                    "requested_start_page": requested_start,
                    "requested_end_page": requested_end,
                    "total_pages": total_pages,
                    "error_type": pdf_open_error,
                }
            source_mode = "page_delimited_extraction"
            total_pages = len(delimited_pages)
            if requested_start > total_pages:
                return _range_beyond(total_pages)
            pages = delimited_pages[requested_start - 1:min(requested_end, total_pages)]

        accepted: List[Dict[str, Any]] = []
        used_chars = 0
        for offset, page_text in enumerate(pages):
            page_number = requested_start + offset
            clean_text = str(page_text or "").strip()
            rendered = f"[PAGE {page_number}]\n{clean_text}\n"
            if accepted and used_chars + len(rendered) > char_budget:
                break
            accepted.append({"page": page_number, "text": clean_text})
            used_chars += len(rendered)

        meaningful_chars = sum(len(item["text"]) for item in accepted)
        if not accepted or meaningful_chars < 120:
            return {
                "verified": False,
                "reason": "reading_pages_have_insufficient_text",
                "attachment_id": attachment.get("id"),
                "filename": attachment.get("filename"),
                "requested_start_page": requested_start,
                "requested_end_page": requested_end,
            }

        source_text = "\n".join(
            f"[PAGE {item['page']}]\n{item['text']}" for item in accepted
        )
        actual_end = int(accepted[-1]["page"])
        return {
            "verified": True,
            "attachment_id": int(attachment["id"]),
            "filename": attachment.get("filename"),
            "source_mode": source_mode,
            "source_hash": hashlib.sha256(source_text.encode("utf-8")).hexdigest(),
            "requested_start_page": requested_start,
            "requested_end_page": requested_end,
            "start_page": requested_start,
            "end_page": actual_end,
            "pages_read": actual_end - requested_start + 1,
            "total_pages": total_pages,
            "char_count": len(source_text),
            "truncated_by_budget": actual_end < min(requested_end, total_pages),
            "text": source_text,
        }
