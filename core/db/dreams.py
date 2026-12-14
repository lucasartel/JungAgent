from __future__ import annotations

import json
import importlib.util
import logging
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

try:
    from core.db import cognitive_provenance as _provenance
except ImportError:  # Direct-file tests deliberately avoid importing core.__init__.
    _path = Path(__file__).with_name("cognitive_provenance.py")
    _spec = importlib.util.spec_from_file_location("cognitive_provenance_for_dreams", _path)
    _provenance = importlib.util.module_from_spec(_spec)
    assert _spec.loader is not None
    _spec.loader.exec_module(_provenance)

try:
    from core.db.relations import require_eligible_relation
except ImportError:  # Direct-file guard (F-5c, gate canonico C12g).
    _rel_path = Path(__file__).with_name("relations.py")
    _rel_spec = importlib.util.spec_from_file_location("relations_for_dreams", _rel_path)
    _rel_mod = importlib.util.module_from_spec(_rel_spec)
    assert _rel_spec.loader is not None
    _rel_spec.loader.exec_module(_rel_mod)
    require_eligible_relation = _rel_mod.require_eligible_relation

try:
    from core.db.cognitive_ownership import (
        ROUTE_PUBLIC_SOURCE,
        assess_global_admission,
        globally_readable_sql,
    )
except ImportError:  # Direct-file guard (F-5, admissao e leitura global).
    _own_path = Path(__file__).with_name("cognitive_ownership.py")
    _own_spec = importlib.util.spec_from_file_location(
        "cognitive_ownership_for_dreams", _own_path
    )
    _own_mod = importlib.util.module_from_spec(_own_spec)
    assert _own_spec.loader is not None
    _own_spec.loader.exec_module(_own_mod)
    ROUTE_PUBLIC_SOURCE = _own_mod.ROUTE_PUBLIC_SOURCE
    assess_global_admission = _own_mod.assess_global_admission
    globally_readable_sql = _own_mod.globally_readable_sql

AUTHORIZED_AGGREGATE = _provenance.AUTHORIZED_AGGREGATE
INSTANCE_GLOBAL = _provenance.INSTANCE_GLOBAL
cognitive_agent_instance = _provenance.cognitive_agent_instance
cognitive_provenance = _provenance.cognitive_provenance
json_payload = _provenance.json_payload
normalize_source_refs = _provenance.normalize_source_refs
resolve_cognitive_origin = _provenance.resolve_cognitive_origin
from payload_storage import persistable_image_url, sanitize_json_text

logger = logging.getLogger(__name__)


class DreamDatabaseMixin:
    def save_dream(
        self,
        user_id: str,
        dream_content: str,
        symbolic_theme: str,
        regulatory_function: str = "",
        compensated_attitude: str = "",
        dream_mood: str = "",
        *,
        relation_id: Optional[str] = None,
        origin_class: Optional[str] = None,
        agent_instance: Optional[str] = None,
        source_refs: Optional[Iterable[str]] = None,
        provenance: Optional[Dict[str, Any]] = None,
    ) -> Optional[int]:
        """Salva um sonho global preservando a origem privada ou agregada."""
        from core.db.db_lock import db_lock
        with db_lock(self):
            instance, resolved_origin, resolved_relation, participant = resolve_cognitive_origin(
                self,
                participant_user_id=user_id,
                relation_id=relation_id,
                origin_class=origin_class,
                agent_instance=agent_instance,
            )
            if resolved_relation and callable(getattr(self, "get_agent_relation", None)):
                try:
                    require_eligible_relation(self, resolved_relation)
                except ValueError as exc:
                    logger.warning(
                        "save_dream escrita recusada user_id=%s instance=%s "
                        "relation=%s motivo=%s",
                        user_id, instance, resolved_relation, exc,
                    )
                    return None

            refs = normalize_source_refs(source_refs)
            if resolved_origin in {AUTHORIZED_AGGREGATE, INSTANCE_GLOBAL}:
                try:
                    decision = assess_global_admission(
                        agent_instance=instance,
                        route=ROUTE_PUBLIC_SOURCE,
                        source_kind=(provenance or {}).get("source_kind"),
                        source_refs=refs,
                        private_derived=(provenance or {}).get("private_derived", False),
                    )
                except ValueError as exc:
                    logger.warning(
                        "save_dream admissao global recusada por entrada invalida "
                        "user_id=%s instance=%s motivo=%s",
                        user_id, instance, exc,
                    )
                    return None
                if not decision.admits_global:
                    logger.warning(
                        "save_dream admissao global recusada user_id=%s "
                        "instance=%s motivo=%s",
                        user_id, instance, decision.reason,
                    )
                    return None

            try:
                provenance_payload = cognitive_provenance(
                    origin_class=resolved_origin,
                    relation_id=resolved_relation,
                    participant_user_id=participant,
                    extra=provenance,
                )
                cursor = self.conn.cursor()
                cursor.execute("""
                    INSERT INTO agent_dreams (
                        user_id,
                        agent_instance,
                        ownership_class,
                        origin_class,
                        origin_relation_id,
                        origin_participant_user_id,
                        source_refs_json,
                        provenance_json,
                        dream_content,
                        symbolic_theme,
                        regulatory_function,
                        compensated_attitude,
                        dream_mood,
                        status
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending')
                """, (
                    user_id,
                    instance,
                    INSTANCE_GLOBAL,
                    resolved_origin,
                    resolved_relation,
                    participant,
                    json_payload(refs, []),
                    json_payload(provenance_payload, {}),
                    dream_content,
                    symbolic_theme,
                    regulatory_function,
                    compensated_attitude,
                    dream_mood,
                ))
                self.conn.commit()
                return cursor.lastrowid
            except Exception as e:
                logger.error(f"â Œ Erro ao salvar sonho: {e}")
                return None

    def update_dream_with_insight(self, dream_id: int, extracted_insight: str) -> bool:
        """Atualiza o sonho com o insight extraÃ­do pela ruminaÃ§Ã£o"""
        with self._lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute("""
                    UPDATE agent_dreams 
                    SET extracted_insight = ?
                    WHERE id = ?
                """, (extracted_insight, dream_id))
                self.conn.commit()
                return cursor.rowcount > 0
            except Exception as e:
                logger.error(f"âŒ Erro ao atualizar sonho com insight: {e}")
                return False

    def update_dream_image(
        self,
        dream_id: int,
        image_url: str,
        image_prompt: str,
        image_provider: str = "",
        image_model: str = "",
        image_status: str = "generated",
        image_raw_response_json: str = "",
    ) -> bool:
        """Salva a imagem gerada e seus metadados."""
        with self._lock:
            stored_image_url = persistable_image_url(image_url)
            stored_raw_response_json = sanitize_json_text(image_raw_response_json, max_string_chars=4000)
            for attempt in range(3):
                try:
                    cursor = self.conn.cursor()
                    cursor.execute("""
                        UPDATE agent_dreams 
                        SET image_url = ?,
                            image_prompt = ?,
                            image_provider = ?,
                            image_model = ?,
                            image_status = ?,
                            image_raw_response_json = ?
                        WHERE id = ?
                    """, (
                        stored_image_url,
                        image_prompt,
                        image_provider,
                        image_model,
                        image_status,
                        stored_raw_response_json,
                        dream_id,
                    ))
                    self.conn.commit()
                    return cursor.rowcount > 0
                except sqlite3.OperationalError as e:
                    if "locked" in str(e).lower() and attempt < 2:
                        wait_seconds = 0.4 * (attempt + 1)
                        logger.warning(
                            "âš ï¸ Banco ocupado ao atualizar imagem do sonho %s; retry em %.1fs",
                            dream_id,
                            wait_seconds,
                        )
                        time.sleep(wait_seconds)
                        continue
                    logger.error(f"âŒ Erro ao atualizar imagem do sonho: {e}")
                    return False
                except Exception as e:
                    logger.error(f"âŒ Erro ao atualizar imagem do sonho: {e}")
                    return False

    def _dream_read_scope(
        self,
        *,
        user_id: str,
        relation_id: Optional[str],
        agent_instance: Optional[str],
        allow_relation_resolution: bool = True,
    ) -> tuple[str, list[Any]]:
        """Escopo de leitura de sonho.

        ``allow_relation_resolution=False`` forca o fluxo GLOBAL estrito:
        nunca resolve a Relation cadastrada do usuario — so residuos sem
        Relation de origem. O Will global normaliza o escopo em
        ``scope_context`` (relation_id=None = global por escolha) e precisa
        dessa distincao para nao recair na Relation privada.
        """
        instance = cognitive_agent_instance(self, agent_instance)
        resolved_relation = None
        resolver = getattr(self, "resolve_relation_id", None)
        if callable(resolver) and (relation_id or allow_relation_resolution):
            resolved_relation = resolver(
                agent_instance=instance,
                participant_user_id=user_id,
                relation_id=relation_id,
            )
        elif relation_id:
            resolved_relation = relation_id
        if resolved_relation:
            # Revogacao C12g: residuos de sonho nao vazam de Relations
            # sem consentimento concedido.
            require_eligible_relation(self, resolved_relation)
            columns = {
                row[1]
                for row in self.conn.execute("PRAGMA table_info(agent_dreams)")
            }
            readable = globally_readable_sql(columns)
            return (
                "agent_instance = ? AND (origin_relation_id = ? OR "
                f"(origin_class IN (?, ?) AND {readable}))",
                [instance, resolved_relation, INSTANCE_GLOBAL, AUTHORIZED_AGGREGATE],
            )
        if callable(resolver):
            from instance_config import ADMIN_USER_ID

            if str(user_id) != str(ADMIN_USER_ID):
                return "1 = 0", []
        return (
            "(agent_instance = ? OR agent_instance IS NULL) AND user_id = ? "
            "AND origin_relation_id IS NULL",
            [instance, user_id],
        )

    def get_latest_dream_insight(
        self,
        user_id: str,
        *,
        relation_id: Optional[str] = None,
        agent_instance: Optional[str] = None,
    ) -> Optional[Dict]:
        """Busca residuo visivel no escopo sem atravessar outra Relation."""
        from core.db.db_lock import db_lock
        with db_lock(self):
            cursor = self.conn.cursor()
            scope_sql, scope_params = self._dream_read_scope(
                user_id=user_id,
                relation_id=relation_id,
                agent_instance=agent_instance,
            )
            cursor.execute(f"""
                UPDATE agent_dreams
                SET status = 'faded'
                WHERE {scope_sql}
                  AND COALESCE(status, 'pending') = 'pending'
                  AND extracted_insight IS NOT NULL
                  AND created_at < datetime('now', '-24 hours')
            """, scope_params)
            cursor.execute(f"""
                SELECT id, dream_content, extracted_insight, symbolic_theme,
                       ownership_class, origin_class, origin_relation_id,
                       source_refs_json, provenance_json
                FROM agent_dreams
                WHERE {scope_sql}
                  AND extracted_insight IS NOT NULL
                  AND COALESCE(status, 'pending') = 'pending'
                  AND created_at >= datetime('now', '-24 hours')
                ORDER BY created_at DESC
                LIMIT 1
            """, scope_params)
            
            row = cursor.fetchone()
            if row:
                item = dict(row)
                item["source_refs"] = json.loads(item.pop("source_refs_json") or "[]")
                item["provenance"] = json.loads(item.pop("provenance_json") or "{}")
                return item
            return None

    def get_pending_unprocessed_dreams(
        self,
        user_id: Optional[str] = None,
        *,
        relation_id: Optional[str] = None,
        agent_instance: Optional[str] = None,
    ) -> List[Dict]:
        """Busca sonhos que ainda nÃ£o passaram pela ruminaÃ§Ã£o"""
        from core.db.db_lock import db_lock
        with db_lock(self):
            cursor = self.conn.cursor()
            query = """
                SELECT id, user_id, dream_content, symbolic_theme,
                       ownership_class, origin_class, origin_relation_id,
                       source_refs_json, provenance_json
                FROM agent_dreams
                WHERE status = 'pending' AND extracted_insight IS NULL
            """
            params: list[Any] = []
            if user_id:
                scope_sql, scope_params = self._dream_read_scope(
                    user_id=user_id,
                    relation_id=relation_id,
                    agent_instance=agent_instance,
                )
                query += f" AND {scope_sql}"
                params.extend(scope_params)
            else:
                query += " AND agent_instance = ? AND origin_relation_id IS NULL"
                params.append(cognitive_agent_instance(self, agent_instance))
                
            cursor.execute(query, params)
            dreams = []
            for row in cursor.fetchall():
                item = dict(row)
                item["source_refs"] = json.loads(item.pop("source_refs_json") or "[]")
                item["provenance"] = json.loads(item.pop("provenance_json") or "{}")
                dreams.append(item)
            return dreams

    def mark_dream_delivered(self, dream_id: int) -> bool:
        """Sinaliza que o insight onÃ­rico foi usado na conversa"""
        with self._lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute("""
                    UPDATE agent_dreams 
                    SET status = 'delivered', delivered_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                """, (dream_id,))
                self.conn.commit()
                return cursor.rowcount > 0
            except Exception as e:
                logger.error(f"âŒ Erro marcar sonho como delivered: {e}")
                return False
