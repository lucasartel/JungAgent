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
        cursor.execute(
            "SELECT count(*) FROM sqlite_master WHERE type='table' AND name='agent_relations'"
        )
        has_table = cursor.fetchone()[0] > 0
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

    def delete_user_with_report(self, user_id: str) -> Dict[str, Any]:
        """Deleta fisicamente um usuario e retorna veredito verificavel de SQLite + vetores."""
        try:
            instance, relation_ids, other_count = self._user_relation_scope_for_erase(user_id)
            with self.transaction() as conn:
                # `self.transaction()` yields the connection — we need to create a cursor from it
                cursor = conn.cursor()
                tables = [
                    "unesco_pilot_data", "user_facts", "user_patterns", "user_milestones",
                    "archetype_conflicts", "agent_development", "full_analyses",
                    "agent_dreams", "external_research", "user_psychometrics",
                    "knowledge_gaps", "user_subscriptions", "user_daily_usage",
                    "user_organization_mapping", "conversations", "users"
                ]
                for table in tables:
                    # Verifica se a tabela existe
                    cursor.execute("SELECT count(*) FROM sqlite_master WHERE type='table' AND name=?", (table,))
                    if cursor.fetchone()[0] > 0:
                        cursor.execute(f"DELETE FROM {table} WHERE user_id = ?", (user_id,))

            vector_report = self._erase_user_vectors(
                user_id,
                instance,
                relation_ids,
                other_count,
            )
            if vector_report["clean"]:
                logger.info(
                    "Usuário %s apagado fisicamente (SQLite + vetores verificados).",
                    user_id,
                )
            else:
                logger.warning(
                    "Usuário %s removido do SQLite, mas vetores remotos não foram confirmados limpos (state=%s, reason=%s).",
                    user_id,
                    vector_report["state"],
                    vector_report["reason"],
                )
            return {
                "sqlite_deleted": True,
                "vectors_clean": vector_report["clean"],
                "vectors_state": vector_report["state"],
                "vectors_reason": vector_report["reason"],
                "relations": vector_report["relations"],
                "legacy": vector_report["legacy"],
                "clean": vector_report["clean"],
            }

        except Exception as e:
            logger.error("Erro ao deletar usuário %s: %s", user_id, type(e).__name__, exc_info=True)
            return {
                "sqlite_deleted": False,
                "vectors_clean": False,
                "vectors_state": "skipped",
                "vectors_reason": "sqlite_delete_failed",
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
