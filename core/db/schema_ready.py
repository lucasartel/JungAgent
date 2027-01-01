"""Marker that a database object already had its additive schema prepared.

The HTTP ``/mcp`` host prepares schema, indexes and backfills ONCE at startup
(``engines/interiority_storage.py``). Every ``ensure_schema`` that a request
path can reach then returns at once, so a read never runs DDL, never advances a
backfill and never writes (it works under ``PRAGMA query_only=ON``). Without
the marker (stdio host, loop, tests) nothing changes: each ``ensure_schema``
keeps preparing what is missing, exactly as before.
"""
from __future__ import annotations

from typing import Any

_ATTR = "_inwart_storage_prepared"


def storage_prepared(db: Any) -> bool:
    return bool(getattr(db, _ATTR, False))


def set_storage_prepared(db: Any, value: bool) -> None:
    setattr(db, _ATTR, bool(value))
