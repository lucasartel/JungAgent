"""Startup preparation of the storage behind the MCP tools (never per request)."""
from __future__ import annotations

import logging
from typing import Any

from core.db.schema_ready import set_storage_prepared

logger = logging.getLogger(__name__)


def prepare_interiority_storage(db: Any) -> bool:
    """Run every additive schema/index/backfill step once and mark the database.

    Returns False (leaving the database unmarked, so requests keep preparing
    what they need) when the database has no connection to prepare.
    """
    if not hasattr(db, "conn"):
        return False
    from core.db import derived_corrections, interiority_store, transport_credentials
    from engines.interiority_mcp_adapter import ensure_mcp_schema

    set_storage_prepared(db, False)
    transport_credentials.ensure_schema(db)
    derived_corrections.ensure_schema(db)
    interiority_store.ensure_schema(db)
    ensure_mcp_schema(db)
    set_storage_prepared(db, True)
    logger.info("interiority storage prepared at startup")
    return True
