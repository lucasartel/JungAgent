"""Executable stdio host for the explicit, offline-capable M3 MCP adapter."""
from __future__ import annotations

import importlib
import logging
import os
import sqlite3
import sys
from typing import Any

logger = logging.getLogger("jungagent.m3_stdio")


class _SQLiteMCPDatabase:
    """Offline SQLite host exposing only the core schema and Relation APIs."""

    def __new__(cls, path: str):
        from core.db.db_lock import guard_for
        from core.db.knowledge_gaps import KnowledgeGapDatabaseMixin
        from core.db.relations import RelationsDatabaseMixin
        from core.db.schema import SchemaDatabaseMixin

        class Database(SchemaDatabaseMixin, RelationsDatabaseMixin, KnowledgeGapDatabaseMixin):
            def __init__(self, db_path):
                os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
                self.conn = sqlite3.connect(db_path, check_same_thread=False, timeout=30)
                self.conn.row_factory = sqlite3.Row
                self.conn.execute("PRAGMA busy_timeout = 30000")
                self._lock = guard_for(self)
                self._init_sqlite_schema()

        return Database(path)


def _configured_generator() -> Any:
    """Load only an explicitly configured module:callable; never guess a model."""
    target = os.environ.get("JUNGAGENT_VOICE_GENERATOR", "").strip()
    if not target:
        return None
    module_name, separator, attribute = target.partition(":")
    if not separator or not module_name or not attribute:
        raise ValueError("voice_generator_configuration_invalid")
    generator = getattr(importlib.import_module(module_name), attribute)
    if not callable(generator):
        raise ValueError("voice_generator_configuration_invalid")
    return generator


def main() -> int:
    """Initialize configured local storage and serve JSON-RPC on stdio."""
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING,
                        format="%(levelname)s %(name)s %(message)s")
    try:
        # Imports are delayed so the host's SQLite path is read from environment.
        from engines.interiority_circuit import InteriorityCircuit
        from engines.interiority_mcp_adapter import InteriorityMCPAdapter, serve_stdio

        from core.config import Config

        credential = os.environ.get("JUNGAGENT_TRANSPORT_CREDENTIAL", "")
        if not credential:
            raise ValueError("transport_credential_required")
        instance = os.environ.get("JUNGAGENT_AGENT_INSTANCE", "").strip()
        if not instance:
            raise ValueError("agent_instance_configuration_required")
        db = _SQLiteMCPDatabase(Config.SQLITE_PATH)
        generator = _configured_generator()
        circuit = InteriorityCircuit(db, generator, agent_instance=instance)
        logger.warning("M3 stdio server initialized; database=%s generator_configured=%s",
                       Config.SQLITE_PATH, bool(generator))
        serve_stdio(InteriorityMCPAdapter(db, circuit, credential))
        return 0
    except Exception as exc:  # noqa: BLE001 — stdio host reports safe failure and exits
        # Exception details are intentionally omitted: configuration values can be sensitive.
        logger.error("M3 stdio server stopped (%s)", type(exc).__name__)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
