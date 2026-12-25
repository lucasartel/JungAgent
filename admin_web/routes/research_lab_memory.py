"""Memory metric helpers for legacy research lab routes."""
from datetime import datetime
from typing import Dict, Optional

from fastapi import HTTPException

def _sqlite_table_exists(cursor, table_name: str) -> bool:
    cursor.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name,),
    )
    return cursor.fetchone() is not None


def _safe_iso_label(value: Optional[str]) -> str:
    if not value:
        return "N/A"
    return str(value).replace("T", " ")[:19]


def _group_counts(cursor, query: str, params: tuple = ()) -> Dict[str, int]:
    cursor.execute(query, params)
    return {
        str(row[0]): int(row[1] or 0)
        for row in cursor.fetchall()
        if row[0]
    }


def _fetch_current_sqlite_facts(db, user_id: str, *, agent_instance: Optional[str] = None) -> Dict[str, object]:
    cursor = db.conn.cursor()
    has_v2 = _sqlite_table_exists(cursor, "user_facts_v2")
    has_v1 = _sqlite_table_exists(cursor, "user_facts")

    def _strict_clause(table: str):
        if not agent_instance:
            return "", []
        from admin_web.instance_selector import strict_instance_clause

        return strict_instance_clause(cursor, table, agent_instance)

    def _fact_scope(table: str):
        # C12c6: contrato structured_facts — Relation resolvida/verificada;
        # usuário sem Relation (não-admin) vira 1 = 0; revogada ⇒ 403.
        fact_scope = getattr(db, "_fact_relation_scope", None)
        if not callable(fact_scope):
            return "", []
        try:
            return fact_scope(table, user_id)
        except ValueError as exc:
            raise HTTPException(status_code=403, detail=str(exc))

    facts_v2 = []
    if has_v2:
        scope_sql, scope_params = _fact_scope("user_facts_v2")
        strict_sql, strict_params = _strict_clause("user_facts_v2")
        cursor.execute(f"""
            SELECT fact_category, fact_type, fact_attribute, fact_value,
                   confidence, extraction_method, context, source_conversation_id, version
            FROM user_facts_v2
            WHERE user_id = ? AND is_current = 1{scope_sql}{strict_sql}
            ORDER BY fact_category, fact_type, fact_attribute, confidence DESC, version DESC
        """, (user_id, *scope_params, *strict_params))
        facts_v2 = [
            {
                "category": row["fact_category"],
                "type": row["fact_type"],
                "attribute": row["fact_attribute"],
                "value": row["fact_value"],
                "confidence": row["confidence"],
                "extraction_method": row["extraction_method"],
                "context": row["context"],
                "source_conversation_id": row["source_conversation_id"],
                "version": row["version"],
            }
            for row in cursor.fetchall()
        ]

    facts_v1 = []
    if has_v1:
        scope_sql, scope_params = _fact_scope("user_facts")
        strict_sql, strict_params = _strict_clause("user_facts")
        cursor.execute(f"""
            SELECT fact_category, fact_key, fact_value, confidence,
                   source_conversation_id, version
            FROM user_facts
            WHERE user_id = ? AND is_current = 1{scope_sql}{strict_sql}
            ORDER BY fact_category, fact_key, version DESC
        """, (user_id, *scope_params, *strict_params))
        facts_v1 = [
            {
                "category": row["fact_category"],
                "attribute": row["fact_key"],
                "value": row["fact_value"],
                "confidence": row["confidence"],
                "source_conversation_id": row["source_conversation_id"],
                "version": row["version"],
            }
            for row in cursor.fetchall()
        ]

    canonical_facts = facts_v2 if facts_v2 else facts_v1

    return {
        "has_v2": has_v2,
        "has_v1": has_v1,
        "canonical_source": "user_facts_v2" if facts_v2 else ("user_facts" if facts_v1 else None),
        "canonical_facts": canonical_facts,
        "facts_v2": facts_v2,
        "facts_v1": facts_v1,
    }


def _fetch_user_memory_detail(db, user_id: str, *, agent_instance: Optional[str] = None) -> Dict[str, object]:
    requested_instance = str(agent_instance or "").strip() or None
    if requested_instance:
        from engines.instance_consciousness_scheduler import _InstanceDatabaseView

        scoped_db = _InstanceDatabaseView(db, requested_instance)
    else:
        scoped_db = db
    cursor = scoped_db.conn.cursor()

    cursor.execute("""
        SELECT user_id,
               COALESCE(NULLIF(user_name, ''), NULLIF(first_name, ''), 'Sem nome') AS user_name,
               platform,
               platform_id,
               last_seen
        FROM users
        WHERE user_id = ?
    """, (user_id,))
    user_row = cursor.fetchone()
    if not user_row:
        raise HTTPException(status_code=404, detail="Usuário não encontrado")

    # C12c6: estatísticas no mesmo escopo do leitor canônico
    # (get_user_conversations/count_conversations): Relation elegível →
    # instância → fail-closed 1 = 0 para participante sem Relation.
    conv_columns = {
        row[1] for row in cursor.execute("PRAGMA table_info(conversations)")
    }
    try:
        conv_relation = scoped_db._resolve_relation_id(
            user_id, None, agent_instance=requested_instance
        )
        if conv_relation:
            from core.db.relations import require_eligible_relation

            require_eligible_relation(scoped_db, conv_relation)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    conv_instance = requested_instance or scoped_db._conversation_agent_instance()
    stats_clauses = ["user_id = ?"]
    stats_params: list = [user_id]
    if conv_relation and "relation_id" in conv_columns:
        stats_clauses.append("relation_id = ?")
        stats_params.append(conv_relation)
        if conv_instance and "agent_instance" in conv_columns:
            stats_clauses.append("agent_instance = ?")
            stats_params.append(conv_instance)
    elif conv_relation or scoped_db._legacy_admin_conversation_allowed(user_id):
        if conv_instance and "agent_instance" in conv_columns:
            stats_clauses.append("agent_instance = ?")
            stats_params.append(conv_instance)
    else:
        stats_clauses.append("1 = 0")
    cursor.execute(f"""
        SELECT COUNT(*) AS conversation_count,
               MAX(timestamp) AS last_conversation_at,
               SUM(CASE WHEN chroma_id IS NOT NULL AND chroma_id != '' THEN 1 ELSE 0 END) AS chroma_linked_conversations
        FROM conversations
        WHERE {' AND '.join(stats_clauses)}
    """, tuple(stats_params))
    conversation_stats = cursor.fetchone()

    sqlite_facts = _fetch_current_sqlite_facts(
        scoped_db, user_id, agent_instance=conv_instance
    )

    knowledge_gaps = []
    if _sqlite_table_exists(cursor, "knowledge_gaps"):
        from core.db.relation_scope import (
            personal_scope_clause,
            resolve_personal_export_scope,
        )

        # C12c6: visibilidade pessoal fail-CLOSED do dono dos dados —
        # Relation revogada/não verificável ⇒ 403 com sentinel canônica.
        try:
            gap_scope = resolve_personal_export_scope(
                scoped_db, user_id, agent_instance=conv_instance
            )
        except ValueError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        gap_sql, gap_params = personal_scope_clause(
            cursor,
            table="knowledge_gaps",
            relation_column="origin_relation_id",
            relation_id=gap_scope.relation_id,
            agent_instance=conv_instance,
        )
        gap_strict_sql = ""
        gap_strict_params: list = []
        if requested_instance:
            from admin_web.instance_selector import strict_instance_clause

            gap_strict_sql, gap_strict_params = strict_instance_clause(
                cursor, "knowledge_gaps", requested_instance
            )
        # F-5/L1: o marcador de quarentena vale para TODOS os leitores,
        # inclusive a rota administrativa — a recusa de admissao (F-5a..c)
        # so protege se a leitura obedece. Coluna ausente em schema antigo:
        # nao se filtra o que nao existe.
        gap_columns = {
            row[1] for row in cursor.execute("PRAGMA table_info(knowledge_gaps)")
        }
        quarantine_sql = (
            " AND origin_quarantined = 0" if "origin_quarantined" in gap_columns else ""
        )
        cursor.execute(f"""
            SELECT topic, the_gap, importance_score, status, created_at
            FROM knowledge_gaps
            WHERE user_id = ? AND status = 'open'{gap_sql}{gap_strict_sql}{quarantine_sql}
            ORDER BY importance_score DESC, created_at DESC
            LIMIT 20
        """, (user_id, *gap_params, *gap_strict_params))
        knowledge_gaps = [
            {
                "topic": row["topic"],
                "gap": row["the_gap"],
                "importance_score": row["importance_score"],
                "status": row["status"],
                "created_at": _safe_iso_label(row["created_at"]),
            }
            for row in cursor.fetchall()
        ]

    from instance_config import semantic_memory_enabled

    mem0_runtime_enabled = semantic_memory_enabled()
    mem0_memories = []
    mem0_error = None
    # The unscoped admin/history namespace has no provable Relation owner.
    # Only an eligible, resolved Relation can be passed to the exact reader.
    if not mem0_runtime_enabled:
        mem0_error = "semantic_memory_disabled"
    elif getattr(scoped_db, "mem0", None) and conv_relation:
        try:
            mem0_memories = scoped_db.mem0.get_all_memories(user_id, relation_id=conv_relation)
        except Exception as exc:
            mem0_error = "relation_scoped_memory_unavailable"
    elif getattr(scoped_db, "mem0", None):
        mem0_error = "relation_scope_required_for_semantic_memory"

    return {
        "agent_instance": conv_instance,
        "user": {
            "user_id": user_row["user_id"],
            "user_name": user_row["user_name"],
            "platform": user_row["platform"],
            "platform_id": user_row["platform_id"],
            "last_seen": _safe_iso_label(user_row["last_seen"]),
        },
        "summary": {
            "conversation_count": int(conversation_stats["conversation_count"] or 0),
            "last_conversation_at": _safe_iso_label(conversation_stats["last_conversation_at"]),
            "chroma_linked_conversations": int(conversation_stats["chroma_linked_conversations"] or 0),
            "sqlite_current_facts": len(sqlite_facts["canonical_facts"]),
            "sqlite_v2_current_facts": len(sqlite_facts["facts_v2"]),
            "sqlite_v1_current_facts": len(sqlite_facts["facts_v1"]),
            "knowledge_gaps": len(knowledge_gaps),
            "mem0_memories": len(mem0_memories),
        },
        "sqlite": sqlite_facts,
        "knowledge_gaps": knowledge_gaps,
        "mem0": {
            "enabled": mem0_runtime_enabled and bool(getattr(db, "mem0", None)),
            "error": mem0_error,
            "memories": mem0_memories,
        },
        "chroma": {
            "enabled": bool(getattr(db, "chroma_enabled", False)),
            "legacy": True,
            "note": "ChromaDB é legado/local fallback. Em produção com Qdrant, deve permanecer desligado.",
        },
    }


def _build_memory_metrics_payload(db, admin=None, *, agent_instance: Optional[str] = None) -> Dict[str, object]:
    cursor = db.conn.cursor()
    from instance_config import AGENT_INSTANCE
    instance = str(agent_instance or "").strip() or str(AGENT_INSTANCE)

    def scoped(alias: str, table: str):
        columns = {row[1] for row in cursor.execute(f"PRAGMA table_info({table})")}
        if "agent_instance" not in columns:
            return "1 = 0", []
        clauses = [f"{alias}.agent_instance = ?"]
        if "origin_class" in columns:
            clauses.append(f"COALESCE({alias}.origin_class, '') != 'legacy_unscoped'")
        relation_column = "relation_id" if "relation_id" in columns else (
            "origin_relation_id" if "origin_relation_id" in columns else None
        )
        if relation_column:
            clauses.append(f"{alias}.{relation_column} IS NOT NULL")
        return " AND ".join(clauses), [instance]

    # Keep the existing organization gate and pin every cognitive row to this
    # process's trusted instance. Unscoped schemas fail closed.
    from admin_web.auth.org_scope import org_user_scope_clause
    org_sql, org_params = org_user_scope_clause(admin, table_alias="u")
    conv_sql, conv_params = scoped("c", "conversations")
    visible_sql = conv_sql.replace("c.", "visible.")
    cursor.execute(f"""
        SELECT u.user_id,
               COALESCE(NULLIF(u.user_name, ''), NULLIF(u.first_name, ''), 'Sem nome') AS user_name,
               u.platform, u.last_seen, COUNT(c.id) AS conversation_count,
               MAX(c.timestamp) AS last_conversation_at,
               SUM(CASE WHEN c.chroma_id IS NOT NULL AND c.chroma_id != '' THEN 1 ELSE 0 END) AS chroma_linked_conversations
        FROM users u
        LEFT JOIN conversations c ON c.user_id = u.user_id AND {conv_sql}
        WHERE EXISTS (SELECT 1 FROM conversations visible WHERE visible.user_id = u.user_id AND {visible_sql}){org_sql}
        GROUP BY u.user_id, u.user_name, u.first_name, u.platform, u.last_seen
        ORDER BY conversation_count DESC, COALESCE(MAX(c.timestamp), u.last_seen) DESC, user_name ASC
    """, (*conv_params, *conv_params, *org_params))
    users = [{
        "user_id": row["user_id"], "user_name": row["user_name"], "platform": row["platform"],
        "last_seen": _safe_iso_label(row["last_seen"]),
        "last_conversation_at": _safe_iso_label(row["last_conversation_at"]),
        "conversation_count": int(row["conversation_count"] or 0),
        "chroma_linked_conversations": int(row["chroma_linked_conversations"] or 0),
        "sqlite_current_facts": 0, "sqlite_v2_current_facts": 0,
        "sqlite_v1_current_facts": 0, "knowledge_gaps": 0,
    } for row in cursor.fetchall()]
    users_by_id = {user["user_id"]: user for user in users}
    has_v2 = _sqlite_table_exists(cursor, "user_facts_v2")
    has_v1 = _sqlite_table_exists(cursor, "user_facts")
    has_gaps = _sqlite_table_exists(cursor, "knowledge_gaps")

    for table, key, exists in (("user_facts_v2", "sqlite_v2_current_facts", has_v2),
                               ("user_facts", "sqlite_v1_current_facts", has_v1)):
        if exists:
            fact_sql, params = scoped("f", table)
            cursor.execute(f"SELECT f.user_id, COUNT(*) FROM {table} f WHERE f.is_current = 1 AND {fact_sql} GROUP BY f.user_id", params)
            for user_id, count in cursor.fetchall():
                if user_id in users_by_id:
                    users_by_id[user_id][key] = int(count)
    if has_gaps:
        gap_sql, params = scoped("g", "knowledge_gaps")
        gap_cols = {row[1] for row in cursor.execute("PRAGMA table_info(knowledge_gaps)")}
        quarantine = " AND g.origin_quarantined = 0" if "origin_quarantined" in gap_cols else ""
        cursor.execute(f"SELECT g.user_id, COUNT(*) FROM knowledge_gaps g WHERE g.status = 'open' AND {gap_sql}{quarantine} GROUP BY g.user_id", params)
        for user_id, count in cursor.fetchall():
            if user_id in users_by_id:
                users_by_id[user_id]["knowledge_gaps"] = int(count)

    for user in users:
        user["sqlite_current_facts"] = user["sqlite_v2_current_facts"] if has_v2 else user["sqlite_v1_current_facts"]
    recent = 0
    if _sqlite_table_exists(cursor, "conversations"):
        recent_sql, params = scoped("c", "conversations")
        recent_org_sql, recent_org_params = org_user_scope_clause(admin, table_alias="c")
        cursor.execute(f"SELECT COUNT(*) FROM conversations c WHERE c.timestamp >= datetime('now', '-30 day') AND {recent_sql}{recent_org_sql}", (*params, *recent_org_params))
        recent = int(cursor.fetchone()[0] or 0)
    overview = {
        "total_users": len(users), "total_conversations": sum(u["conversation_count"] for u in users),
        "recent_conversations_30d": recent,
        "total_sqlite_current_facts": sum(u["sqlite_current_facts"] for u in users),
        "total_chroma_links": sum(u["chroma_linked_conversations"] for u in users),
        "users_with_facts": sum(1 for u in users if u["sqlite_current_facts"] > 0),
    }
    from instance_config import semantic_memory_enabled

    mem0_runtime_enabled = semantic_memory_enabled()
    mem0_enabled = mem0_runtime_enabled and bool(getattr(db, "mem0", None))
    mem0_healthy = False
    mem0_error = None
    if not mem0_runtime_enabled:
        mem0_error = "semantic_memory_disabled"
    elif mem0_enabled:
        try:
            mem0_healthy = bool(db.mem0.health_check())
        except Exception:
            mem0_error = "mem0_health_check_failed"
    return {
        "generated_at": datetime.now().isoformat(), "overview": overview,
        "layers": {
            "sqlite": {"has_v2": has_v2, "has_v1": has_v1,
                       "canonical_source": "user_facts_v2" if has_v2 else ("user_facts" if has_v1 else None),
                       "note": "SQLite é a camada canônica de fatos estruturados usada pelo sistema legado de recall."},
            "mem0": {"enabled": mem0_enabled, "healthy": mem0_healthy,
                     "note": "Mem0/Qdrant é memória semântica remota; detalhes exigem Relation resolvida.", "error": mem0_error},
            "chroma": {"enabled": bool(getattr(db, "chroma_enabled", False)), "legacy": True,
                       "documents": None, "note": "ChromaDB é legado/local fallback.", "error": None},
        }, "users": users,
    }
