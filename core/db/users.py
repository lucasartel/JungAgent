from __future__ import annotations

import hashlib
import logging
import os
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


class UserDatabaseMixin:
    def create_user(self, user_id: str, user_name: str,
                   platform: str = 'telegram', platform_id: str = None):
        """Cria ou atualiza usuÃ¡rio"""
        with self._lock:
            cursor = self.conn.cursor()

            name_parts = user_name.split()
            first_name = name_parts[0].title() if name_parts else ""
            last_name = name_parts[-1].title() if len(name_parts) > 1 else ""

            cursor.execute("""
                INSERT OR REPLACE INTO users
                (user_id, user_name, first_name, last_name, platform, platform_id)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (user_id, user_name, first_name, last_name, platform, platform_id))

            self.conn.commit()
            logger.info(f"âœ… UsuÃ¡rio criado/atualizado: {user_name}")
    
    def register_user(self, full_name: str, platform: str = "telegram") -> str:
        """Registra usuÃ¡rio (mÃ©todo legado compatÃ­vel)"""
        name_normalized = full_name.lower().strip()
        user_id = hashlib.md5(name_normalized.encode()).hexdigest()[:12]

        with self._lock:
            cursor = self.conn.cursor()

            cursor.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
            existing = cursor.fetchone()

            if existing:
                cursor.execute("""
                    UPDATE users
                    SET total_sessions = total_sessions + 1,
                        last_seen = CURRENT_TIMESTAMP
                    WHERE user_id = ?
                """, (user_id,))
                logger.info(f"âœ… UsuÃ¡rio existente: {full_name} (sessÃ£o #{existing['total_sessions'] + 1})")
            else:
                name_parts = full_name.split()
                first_name = name_parts[0].title()
                last_name = name_parts[-1].title() if len(name_parts) > 1 else ""

                cursor.execute("""
                    INSERT INTO users (user_id, user_name, first_name, last_name, platform)
                    VALUES (?, ?, ?, ?, ?)
                """, (user_id, full_name.title(), first_name, last_name, platform))
                logger.info(f"âœ… Novo usuÃ¡rio: {full_name}")

            self.conn.commit()
            return user_id
    
    def get_user(self, user_id: str) -> Optional[Dict]:
        """Busca dados do usuÃ¡rio"""
        cursor = self.conn.cursor()
        cursor.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
        row = cursor.fetchone()
        return dict(row) if row else None
        
    def _relation_registry_present(self, cursor) -> bool:
        cursor.execute(
            "SELECT count(*) FROM sqlite_master WHERE type='table' AND name='agent_relations'"
        )
        return bool(cursor.fetchone()[0] > 0)

    def _user_relation_scope_for_erase(self, user_id: str):
        """Return (instance, relation_ids, other_instance_relation_count)."""
        instance = str(getattr(self, "agent_instance", None) or "").strip()
        if not instance:
            try:
                from instance_config import AGENT_INSTANCE

                instance = str(AGENT_INSTANCE or "").strip()
            except ImportError:
                instance = ""
        cursor = self.conn.cursor()
        has_table = self._relation_registry_present(cursor)
        if not has_table or not instance:
            return instance, [], 0
        rows = cursor.execute(
            """
            SELECT relation_id FROM agent_relations
            WHERE participant_user_id = ? AND agent_instance = ?
            ORDER BY relation_id
            """,
            (str(user_id), instance),
        ).fetchall()
        relation_ids = [str(row[0]) for row in rows if row and row[0]]
        other_count = cursor.execute(
            """
            SELECT COUNT(*) FROM agent_relations
            WHERE participant_user_id = ? AND agent_instance != ?
            """,
            (str(user_id), instance),
        ).fetchone()[0]
        return instance, relation_ids, int(other_count or 0)

    @staticmethod
    def _erase_inventory_tables() -> List[str]:
        """Collect canonical SQLite tables that may hold user/Relation data."""
        from core.db import erase as _erase
        from work import retention as _work_retention

        ordered: List[str] = []
        seen = set()
        for source in (
            _erase._ERASE_FIELDS.keys(),
            _erase._ERASE_DELETE_TABLES,
            _work_retention._PURGE_FIELDS.keys(),
        ):
            for name in source:
                if name not in seen:
                    seen.add(name)
                    ordered.append(name)
        return ordered

    @staticmethod
    def _table_exists_and_columns(cursor, table: str):
        cursor.execute(
            "SELECT count(*) FROM sqlite_master WHERE type='table' AND name=?",
            (table,),
        )
        if cursor.fetchone()[0] <= 0:
            return False, set()
        cols = {row[1] for row in cursor.execute(f"PRAGMA table_info({table})").fetchall()}
        return True, cols

    @staticmethod
    def _table_relation_column(columns: set) -> Optional[str]:
        for candidate in ("relation_id", "origin_relation_id"):
            if candidate in columns:
                return candidate
        return None

    def _scan_other_instance_rows(
        self,
        cursor,
        uid: str,
        instance: str,
        rel_set: set,
        inventory_tables: List[str],
        account_tables: tuple,
    ) -> bool:
        """Return True if any scoped table holds rows from another instance or Relation."""
        other_found = False
        for table in (*inventory_tables, *account_tables):
            exists, cols = self._table_exists_and_columns(cursor, table)
            if not exists or "user_id" not in cols:
                continue
            if "agent_instance" in cols:
                cnt = int(
                    cursor.execute(
                        f"SELECT COUNT(*) FROM {table} "
                        "WHERE user_id = ? AND agent_instance IS NOT NULL "
                        "AND agent_instance != '' AND agent_instance != ?",
                        (uid, instance),
                    ).fetchone()[0]
                    or 0
                )
                if cnt > 0:
                    other_found = True
            rel_col = self._table_relation_column(cols)
            if rel_col:
                if rel_set:
                    placeholders = ", ".join("?" for _ in rel_set)
                    cnt = int(
                        cursor.execute(
                            f"SELECT COUNT(*) FROM {table} "
                            f"WHERE user_id = ? AND {rel_col} IS NOT NULL "
                            f"AND {rel_col} != '' AND {rel_col} NOT IN ({placeholders})",
                            (uid, *sorted(rel_set)),
                        ).fetchone()[0]
                        or 0
                    )
                else:
                    cnt = int(
                        cursor.execute(
                            f"SELECT COUNT(*) FROM {table} "
                            f"WHERE user_id = ? AND {rel_col} IS NOT NULL "
                            f"AND {rel_col} != ''",
                            (uid,),
                        ).fetchone()[0]
                        or 0
                    )
                if cnt > 0:
                    other_found = True
        return other_found

    def _scan_inventory_survivors(
        self,
        cursor,
        uid: str,
        instance: str,
        rel_set: set,
        inventory_tables: List[str],
        *,
        delete_same_instance: bool = False,
        include_same_instance: bool = False,
    ):
        """Scan inventory tables for legacy, other-instance, and optional same-instance rows."""
        legacy_remaining: Dict[str, int] = {}
        other_remaining: Dict[str, int] = {}
        same_remaining: Dict[str, int] = {}
        for table in inventory_tables:
            exists, cols = self._table_exists_and_columns(cursor, table)
            if not exists or "user_id" not in cols:
                continue
            rel_col = self._table_relation_column(cols)
            if rel_col:
                legacy_cnt = int(
                    cursor.execute(
                        f"SELECT COUNT(*) FROM {table} "
                        f"WHERE user_id = ? AND ({rel_col} IS NULL OR {rel_col} = '')",
                        (uid,),
                    ).fetchone()[0]
                    or 0
                )
                if legacy_cnt > 0:
                    legacy_remaining[table] = legacy_cnt
                if rel_set:
                    placeholders = ", ".join("?" for _ in rel_set)
                    other_cnt = int(
                        cursor.execute(
                            f"SELECT COUNT(*) FROM {table} "
                            f"WHERE user_id = ? AND {rel_col} IS NOT NULL "
                            f"AND {rel_col} != '' AND {rel_col} NOT IN ({placeholders})",
                            (uid, *sorted(rel_set)),
                        ).fetchone()[0]
                        or 0
                    )
                else:
                    other_cnt = int(
                        cursor.execute(
                            f"SELECT COUNT(*) FROM {table} "
                            f"WHERE user_id = ? AND {rel_col} IS NOT NULL "
                            f"AND {rel_col} != ''",
                            (uid,),
                        ).fetchone()[0]
                        or 0
                    )
                if other_cnt > 0:
                    other_remaining[table] = other_cnt
                continue

            if "agent_instance" in cols:
                if delete_same_instance:
                    cursor.execute(
                        f"DELETE FROM {table} WHERE user_id = ? AND agent_instance = ?",
                        (uid, instance),
                    )
                leg_cnt = int(
                    cursor.execute(
                        f"SELECT COUNT(*) FROM {table} "
                        "WHERE user_id = ? AND (agent_instance IS NULL OR agent_instance = '')",
                        (uid,),
                    ).fetchone()[0]
                    or 0
                )
                if leg_cnt > 0:
                    legacy_remaining[table] = leg_cnt
                oth_cnt = int(
                    cursor.execute(
                        f"SELECT COUNT(*) FROM {table} "
                        "WHERE user_id = ? AND agent_instance IS NOT NULL "
                        "AND agent_instance != '' AND agent_instance != ?",
                        (uid, instance),
                    ).fetchone()[0]
                    or 0
                )
                if oth_cnt > 0:
                    other_remaining[table] = oth_cnt
                if include_same_instance:
                    same_cnt = int(
                        cursor.execute(
                            f"SELECT COUNT(*) FROM {table} "
                            "WHERE user_id = ? AND agent_instance = ?",
                            (uid, instance),
                        ).fetchone()[0]
                        or 0
                    )
                    if same_cnt > 0:
                        same_remaining[table] = same_cnt
                continue

            # Tabela sem relation_id e sem agent_instance: propriedade
            # nao pode ser comprovada; preservar linhas legadas.
            cnt = int(
                cursor.execute(
                    f"SELECT COUNT(*) FROM {table} WHERE user_id = ?",
                    (uid,),
                ).fetchone()[0]
                or 0
            )
            if cnt > 0:
                legacy_remaining[table] = cnt
        return legacy_remaining, other_remaining, same_remaining

    def _erase_user_vectors(
        self,
        user_id: str,
        instance: str,
        relation_ids: List[str],
        other_instance_relation_count: int,
    ) -> Dict[str, Any]:
        """Run verifiable, relation-scoped vector erasure regardless of runtime flag.

        Does NOT populate ``self.mem0`` when ``SEMANTIC_MEMORY_ENABLED=false``.
        Pre-Relation legacy keys are inventoried only and never deleted by inference.
        """
        from core.db.erase_vectors import (
            REASON_CAPABILITY_UNPROVEN,
            REASON_QDRANT_URL_ABSENT,
            STATE_UNAVAILABLE,
            STATE_UNKNOWN,
            STATE_VERIFIED,
            _legacy_report,
            erase_relation_vectors,
            vectors_are_clean,
        )

        adapter = getattr(self, "mem0", None)
        configured = bool(adapter is not None or os.getenv("QDRANT_URL"))
        if adapter is None and configured:
            try:
                from mem0_memory_adapter import create_mem0_adapter

                adapter = create_mem0_adapter()
            except Exception as exc:
                logger.warning(
                    "delete_user_vectors: falha ao criar adaptador (%s)",
                    type(exc).__name__,
                )
                adapter = None

        rel_reports: List[Dict[str, Any]] = []
        legacy: Dict[str, Any] = {
            "namespace": str(user_id),
            "erased": False,
            "reason": "not_erased_by_inference",
            "count": None,
        }

        if not instance:
            return {
                "clean": False,
                "state": STATE_UNKNOWN,
                "reason": "instance_scope_missing",
                "relations": rel_reports,
                "legacy": legacy,
            }

        if not configured:
            return {
                "clean": False,
                "state": STATE_UNKNOWN,
                "reason": REASON_QDRANT_URL_ABSENT,
                "relations": rel_reports,
                "legacy": legacy,
            }

        if adapter is None:
            return {
                "clean": False,
                "state": STATE_UNAVAILABLE,
                "reason": "vector_adapter_unavailable",
                "relations": rel_reports,
                "legacy": legacy,
            }

        has_scoped_api = callable(getattr(adapter, "relation_state", None)) and callable(
            getattr(adapter, "delete_relation", None)
        )
        for rel_id in relation_ids:
            if not has_scoped_api:
                rel_reports.append(
                    {
                        "state": STATE_UNKNOWN,
                        "reason": REASON_CAPABILITY_UNPROVEN,
                        "count": None,
                        "deleted": False,
                    }
                )
            else:
                rel_reports.append(
                    erase_relation_vectors(
                        rel_id,
                        adapter,
                        conn=self.conn,
                        configured=True,
                    )
                )

        if callable(getattr(adapter, "namespace_state", None)):
            legacy = _legacy_report(adapter, configured=True, legacy_user_id=str(user_id))

        all_relations_clean = all(vectors_are_clean(rep) for rep in rel_reports)
        legacy_count = legacy.get("count")
        legacy_verified_zero = (
            "error" not in legacy
            and isinstance(legacy_count, int)
            and not isinstance(legacy_count, bool)
            and legacy_count == 0
        )
        legacy_has_vectors = (
            "error" not in legacy
            and isinstance(legacy_count, int)
            and not isinstance(legacy_count, bool)
            and legacy_count > 0
        )

        if other_instance_relation_count > 0:
            return {
                "clean": False,
                "state": STATE_UNKNOWN,
                "reason": "other_instance_relations_present",
                "relations": rel_reports,
                "legacy": legacy,
            }

        if not all_relations_clean:
            non_clean = next(rep for rep in rel_reports if not vectors_are_clean(rep))
            state = str(non_clean.get("state") or STATE_UNKNOWN)
            reason = str(
                non_clean.get("reason")
                or non_clean.get("detail")
                or (
                    "relation_vectors_remaining"
                    if state == STATE_VERIFIED
                    else "relation_vectors_unverifiable"
                )
            )
            return {
                "clean": False,
                "state": state,
                "reason": reason,
                "relations": rel_reports,
                "legacy": legacy,
            }

        if legacy_has_vectors:
            return {
                "clean": False,
                "state": STATE_VERIFIED,
                "reason": "legacy_vectors_remaining",
                "relations": rel_reports,
                "legacy": legacy,
            }

        if not legacy_verified_zero:
            return {
                "clean": False,
                "state": STATE_UNKNOWN,
                "reason": "legacy_vectors_unverifiable",
                "relations": rel_reports,
                "legacy": legacy,
            }

        return {
            "clean": True,
            "state": STATE_VERIFIED,
            "reason": None,
            "relations": rel_reports,
            "legacy": legacy,
        }

    @staticmethod
    def _legacy_file_candidates_blocking(candidates: List[Dict[str, Any]]) -> bool:
        for cand in candidates or []:
            if not isinstance(cand, dict):
                return True
            if int(cand.get("files", 0) or 0) > 0:
                return True
            if int(cand.get("scan_failures", 0) or 0) > 0:
                return True
            if cand.get("action") in ("refused_symlink", "refused_scan"):
                return True
        return False

    @staticmethod
    def _scan_legacy_files_without_relation(
        user_id: str, instance: str, users_root=None
    ) -> List[Dict[str, Any]]:
        """Read-only legacy file check when no Relation exists for this instance."""
        from pathlib import Path
        from core.db.erase_files import _has_symlink_component, _users_root
        from core.db.erase_fs import close_chain, open_namespace_chain, scan_open_dir

        root_users = Path(users_root) if users_root is not None else _users_root()
        candidates: List[Dict[str, Any]] = []
        paths = [("pre_namespace", root_users / str(user_id), (str(user_id),))]
        if instance:
            paths.append(
                (
                    "legacy_unscoped",
                    root_users
                    / "instances"
                    / instance
                    / "legacy_unscoped"
                    / "users"
                    / str(user_id),
                    ("instances", instance, "legacy_unscoped", "users", str(user_id)),
                )
            )
        for kind, path, segments in paths:
            if _has_symlink_component(root_users, path):
                if path.exists():
                    candidates.append(
                        {
                            "kind": kind,
                            "path": str(path),
                            "files": 0,
                            "action": "refused_symlink",
                            "scan_failures": 0,
                        }
                    )
                continue
            fds, reason = open_namespace_chain(root_users, segments)
            if fds is None:
                if reason == "namespace_absent":
                    continue
                candidates.append(
                    {
                        "kind": kind,
                        "path": str(path),
                        "files": 0,
                        "action": "refused_scan",
                        "scan_failures": 1,
                    }
                )
                continue
            try:
                entries, failures = scan_open_dir(fds[-1])
            finally:
                close_chain(fds)
            files = [rel for rel, is_dir in entries if not is_dir]
            if files or failures:
                candidates.append(
                    {
                        "kind": kind,
                        "path": str(path),
                        "files": len(files),
                        "scan_failures": sum(failures.values()),
                    }
                )
        return candidates

    def delete_user_with_report(
        self,
        user_id: str,
        *,
        users_root: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Deleta dados no escopo autorizado e retorna veredito verificavel.

        Reaproveita o inventario canonico de expurgo (``core.db.erase``,
        ``work.retention``, ``core.db.erase_files`` e ``core.db.erase_vectors``):
        - nunca apaga por ``user_id`` linhas pertencentes a outra instancia ou
          sem escopo (legado);
        - nunca apaga ``users``/assinaturas/organizacao quando ha vinculos ou
          linhas em outra instancia, dados legados pendentes, arquivos pendentes
          ou vetores nao verificados/limpos;
        - so marca ``clean=True`` quando SQLite, arquivos e vetores forem
          verificados limpos no escopo completo.
        """
        try:
            from core.db.erase import (
                erase_is_clean,
                erase_relation,
                verify_relation_erase,
            )
            from core.db.erase_files import (
                erase_relation_files,
                files_are_clean,
                legacy_file_inventory,
                verify_relation_files_erased,
            )
            from work.retention import (
                purge_is_clean,
                purge_work_for_relation_with_report,
                verify_work_purge,
            )

            account_tables = (
                "user_subscriptions",
                "user_daily_usage",
                "user_organization_mapping",
                "users",
            )
            inventory_tables = self._erase_inventory_tables()
            uid = str(user_id)

            sqlite_remaining: Dict[str, Any] = {}
            legacy_sqlite_remaining: Dict[str, int] = {}
            other_instance_sqlite_remaining: Dict[str, int] = {}
            account_rows_remaining: Dict[str, int] = {}
            files_remaining: List[Dict[str, Any]] = []
            legacy_files: List[Dict[str, Any]] = []
            sqlite_relations_clean = True
            all_relation_files_clean = True

            with self._lock:
                instance, relation_ids, other_count = self._user_relation_scope_for_erase(user_id)
                if not instance:
                    return {
                        "sqlite_deleted": False,
                        "sqlite_clean": False,
                        "files_clean": False,
                        "vectors_clean": False,
                        "vectors_state": "skipped",
                        "vectors_reason": "instance_scope_missing",
                        "reason": "instance_scope_missing",
                        "sqlite_remaining": {},
                        "legacy_sqlite_remaining": {},
                        "other_instance_sqlite_remaining": {},
                        "files_remaining": [],
                        "legacy_files": [],
                        "relations": [],
                        "legacy": None,
                        "clean": False,
                    }
                rel_set = set(relation_ids)
                cursor = self.conn.cursor()
                has_relations_table = self._relation_registry_present(cursor)

                # Detectar linhas em outras instancias antes de qualquer DELETE
                # em tabelas globais ou sem coluna de escopo.
                other_instance_rows_exist = bool(
                    other_count > 0
                    or self._scan_other_instance_rows(
                        cursor, uid, instance, rel_set, inventory_tables, account_tables
                    )
                )

                # 1) Expurgo verificavel apenas das Relations autorizadas desta instancia.
                for rel_id in relation_ids:
                    erase_relation(self.conn, rel_id)
                    rem = verify_relation_erase(self.conn, rel_id)
                    if not erase_is_clean(rem):
                        sqlite_relations_clean = False
                        sqlite_remaining[rel_id] = rem

                    work_report = purge_work_for_relation_with_report(self.conn, rel_id)
                    work_rem = verify_work_purge(self.conn, rel_id)
                    if not purge_is_clean(work_rem):
                        sqlite_relations_clean = False
                        sqlite_remaining[f"{rel_id}:work"] = work_rem
                    if not work_report.get("files_clean", False):
                        all_relation_files_clean = False
                        files_remaining.append(
                            {
                                "scope": "work_attachments",
                                "relation_id": rel_id,
                                "files_removed": int(work_report.get("files_removed") or 0),
                                "files_failed": int(work_report.get("files_failed") or 0),
                                "files_retained": int(work_report.get("files_retained") or 0),
                                "files_missing": int(work_report.get("files_missing") or 0),
                                "files_outside_root": int(work_report.get("files_outside_root") or 0),
                                "files_symlink_refused": int(work_report.get("files_symlink_refused") or 0),
                                "files_relative_path": int(work_report.get("files_relative_path") or 0),
                                "files_ambiguous_live_ref": int(work_report.get("files_ambiguous_live_ref") or 0),
                                "files_unverified": int(work_report.get("files_unverified") or 0),
                                "files": [
                                    item
                                    for item in (work_report.get("files") or [])
                                    if item.get("status") not in ("removed", "retained_live_ref")
                                ],
                            }
                        )

                    try:
                        erase_relation_files(self.conn, rel_id, users_root=users_root)
                        frem = verify_relation_files_erased(
                            self.conn, rel_id, users_root=users_root
                        )
                        files_remaining.append(frem)
                        if not files_are_clean(frem):
                            all_relation_files_clean = False

                        linv = legacy_file_inventory(
                            self.conn, rel_id, users_root=users_root
                        )
                        for cand in linv.get("candidates") or []:
                            legacy_files.append(cand)
                    except Exception as file_exc:
                        logger.warning(
                            "delete_user_files: falha ao verificar/apagar arquivos (%s)",
                            type(file_exc).__name__,
                        )
                        all_relation_files_clean = False
                        files_remaining.append(
                            {
                                "scope": "users_root_unavailable",
                                "files": 0,
                                "scan_failures": 1,
                                "error": type(file_exc).__name__,
                            }
                        )

                if not relation_ids:
                    try:
                        legacy_files.extend(
                            self._scan_legacy_files_without_relation(
                                uid, instance, users_root=users_root
                            )
                        )
                    except Exception as file_exc:
                        logger.warning(
                            "delete_user_files: falha no inventario legado (%s)",
                            type(file_exc).__name__,
                        )
                        all_relation_files_clean = False
                        files_remaining.append(
                            {
                                "scope": "users_root_unavailable",
                                "files": 0,
                                "scan_failures": 1,
                                "error": type(file_exc).__name__,
                            }
                        )

                # 2) Tabelas do inventario sem coluna relation_id (apenas escopo autorizado)
                # e verificacao de sobreviventes legados / outras instancias.
                cursor = self.conn.cursor()
                legacy_sqlite_remaining, other_instance_sqlite_remaining, _ = (
                    self._scan_inventory_survivors(
                        cursor,
                        uid,
                        instance,
                        rel_set,
                        inventory_tables,
                        delete_same_instance=True,
                    )
                )

                self.conn.commit()

            effective_other_count = int(other_count)
            if effective_other_count == 0 and (
                other_instance_rows_exist or other_instance_sqlite_remaining
            ):
                effective_other_count = 1

            vector_report = self._erase_user_vectors(
                user_id,
                instance,
                relation_ids,
                effective_other_count,
            )

            legacy_files_blocking = self._legacy_file_candidates_blocking(legacy_files)
            files_clean = bool(
                has_relations_table
                and all_relation_files_clean
                and not legacy_files_blocking
            )
            vectors_clean = bool(vector_report["clean"])

            # 3) Revalidar vinculos e dados SQLite sob BEGIN IMMEDIATE antes de
            # apagar tabelas de conta globais, fechando a janela em que o lock
            # foi liberado para remover vetores remotos.
            with self._lock:
                has_isolation_attr = hasattr(self.conn, "isolation_level") and hasattr(
                    self.conn, "in_transaction"
                )
                original_isolation = (
                    self.conn.isolation_level if has_isolation_attr else None
                )
                began_immediate = False
                tx_finished = False
                try:
                    if has_isolation_attr and not self.conn.in_transaction:
                        self.conn.isolation_level = None
                        self.conn.execute("BEGIN IMMEDIATE")
                        began_immediate = True

                    cursor = self.conn.cursor()
                    has_relations_table = self._relation_registry_present(cursor)
                    if has_relations_table:
                        _, latest_relation_ids, latest_other_count = (
                            self._user_relation_scope_for_erase(user_id)
                        )
                        if latest_other_count > 0:
                            other_instance_rows_exist = True
                        new_same_instance_relations = [
                            rid for rid in latest_relation_ids if rid not in rel_set
                        ]
                        if new_same_instance_relations:
                            sqlite_relations_clean = False
                            sqlite_remaining["agent_relations"] = (
                                new_same_instance_relations
                            )

                    if self._scan_other_instance_rows(
                        cursor,
                        uid,
                        instance,
                        rel_set,
                        inventory_tables,
                        account_tables,
                    ):
                        other_instance_rows_exist = True

                    for rel_id in relation_ids:
                        rem = verify_relation_erase(self.conn, rel_id)
                        if not erase_is_clean(rem):
                            sqlite_relations_clean = False
                            sqlite_remaining[rel_id] = rem

                        work_rem = verify_work_purge(self.conn, rel_id)
                        if not purge_is_clean(work_rem):
                            sqlite_relations_clean = False
                            sqlite_remaining[f"{rel_id}:work"] = work_rem

                    re_legacy, re_other, re_same = self._scan_inventory_survivors(
                        cursor,
                        uid,
                        instance,
                        rel_set,
                        inventory_tables,
                        delete_same_instance=False,
                        include_same_instance=True,
                    )
                    legacy_sqlite_remaining.update(re_legacy)
                    other_instance_sqlite_remaining.update(re_other)
                    for table, cnt in re_same.items():
                        sqlite_relations_clean = False
                        sqlite_remaining[f"inventory:{table}"] = cnt

                    can_delete_account = bool(
                        has_relations_table
                        and sqlite_relations_clean
                        and not other_instance_rows_exist
                        and not other_instance_sqlite_remaining
                        and not legacy_sqlite_remaining
                        and files_clean
                        and vectors_clean
                    )
                    for table in account_tables:
                        exists, cols = self._table_exists_and_columns(cursor, table)
                        if not exists or "user_id" not in cols:
                            continue
                        if can_delete_account:
                            cursor.execute(f"DELETE FROM {table} WHERE user_id = ?", (uid,))
                        rem_cnt = int(
                            cursor.execute(
                                f"SELECT COUNT(*) FROM {table} WHERE user_id = ?",
                                (uid,),
                            ).fetchone()[0]
                            or 0
                        )
                        if rem_cnt > 0:
                            account_rows_remaining[table] = rem_cnt
                    if began_immediate:
                        self.conn.execute("COMMIT" if can_delete_account else "ROLLBACK")
                        tx_finished = True
                    elif can_delete_account:
                        self.conn.commit()
                finally:
                    if began_immediate and not tx_finished:
                        try:
                            if self.conn.in_transaction:
                                self.conn.execute("ROLLBACK")
                        except Exception:
                            pass
                    if has_isolation_attr:
                        self.conn.isolation_level = original_isolation

            sqlite_clean = bool(
                has_relations_table
                and sqlite_relations_clean
                and not other_instance_rows_exist
                and not other_instance_sqlite_remaining
                and not legacy_sqlite_remaining
                and not account_rows_remaining
            )
            clean = bool(sqlite_clean and files_clean and vectors_clean)

            reason: Optional[str] = None
            if not has_relations_table:
                reason = "relation_registry_unavailable"
            elif other_instance_rows_exist or other_instance_sqlite_remaining:
                reason = "other_instance_relations_present"
            elif not sqlite_relations_clean:
                reason = "sqlite_relation_erase_incomplete"
            elif legacy_sqlite_remaining:
                reason = "legacy_sqlite_remaining"
            elif not all_relation_files_clean:
                reason = "files_erase_incomplete"
            elif legacy_files_blocking:
                reason = "legacy_files_present"
            elif not vectors_clean:
                reason = vector_report["reason"]
            elif account_rows_remaining:
                reason = "account_rows_remaining"

            if clean:
                logger.info(
                    "Usuário %s apagado fisicamente (SQLite + arquivos + vetores verificados).",
                    user_id,
                )
            else:
                logger.warning(
                    "Usuário %s teve exclusão parcial ou não verificada (reason=%s, vectors_state=%s).",
                    user_id,
                    reason,
                    vector_report["state"],
                )
            return {
                "sqlite_deleted": True,
                "sqlite_clean": sqlite_clean,
                "sqlite_remaining": sqlite_remaining,
                "legacy_sqlite_remaining": legacy_sqlite_remaining,
                "other_instance_sqlite_remaining": other_instance_sqlite_remaining,
                "files_clean": files_clean,
                "files_remaining": files_remaining,
                "legacy_files": legacy_files,
                "vectors_clean": vectors_clean,
                "vectors_state": vector_report["state"],
                "vectors_reason": vector_report["reason"],
                "relations": vector_report["relations"],
                "legacy": vector_report["legacy"],
                "reason": reason,
                "clean": clean,
            }

        except Exception as e:
            logger.error("Erro ao deletar usuário %s: %s", user_id, type(e).__name__)
            return {
                "sqlite_deleted": False,
                "sqlite_clean": False,
                "files_clean": False,
                "vectors_clean": False,
                "vectors_state": "skipped",
                "vectors_reason": "sqlite_delete_failed",
                "reason": "sqlite_delete_failed",
                "sqlite_remaining": {},
                "legacy_sqlite_remaining": {},
                "other_instance_sqlite_remaining": {},
                "files_remaining": [],
                "legacy_files": [],
                "relations": [],
                "legacy": None,
                "clean": False,
            }

    def delete_user_completely(self, user_id: str) -> bool:
        """Deleta fisicamente um usuário; só retorna True com SQLite e vetores verificados."""
        return bool(self.delete_user_with_report(user_id)["clean"])

    def get_user_stats(self, user_id: str) -> Optional[Dict]:
        """Retorna estatÃ­sticas do usuÃ¡rio"""
        cursor = self.conn.cursor()
        
        cursor.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
        user_row = cursor.fetchone()
        
        if not user_row:
            return None
        
        user = dict(user_row)

        from core.db.relation_scope import personal_read_clause
        from instance_config import AGENT_INSTANCE

        scope_sql, scope_params = personal_read_clause(
            cursor,
            self,
            user_id,
            table="conversations",
            agent_instance=getattr(self, "agent_instance", None) or AGENT_INSTANCE,
        )
        cursor.execute(
            f"SELECT COUNT(*) as count FROM conversations WHERE user_id = ?{scope_sql}",
            (user_id, *scope_params),
        )
        total_messages = cursor.fetchone()['count']
        
        return {
            'total_messages': total_messages,
            'first_interaction': user['registration_date'],
            'total_sessions': user['total_sessions']
        }
    
    # ========================================
    # FUNÃ‡Ã•ES AUXILIARES - METADATA ENRIQUECIDO
