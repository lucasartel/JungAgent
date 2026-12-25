"""Minimal SQLite DDL helper matching ``REQUIRED_HISTORY_SPECS`` for PR #211 tests."""
from __future__ import annotations

import sqlite3

from scripts.legacy_diary_history_specs import REQUIRED_HISTORY_SPECS


def create_required_history_tables(conn: sqlite3.Connection) -> None:
    """Create any missing canonical required history table with compatible types."""
    for table, spec in sorted(REQUIRED_HISTORY_SPECS.items()):
        cols = ["id INTEGER PRIMARY KEY"]
        for scope_col in spec.scope_cols:
            cols.append(f'"{scope_col}" TEXT')
        cols.append(f'"{spec.primary_ts_col}" DATETIME')
        conn.execute(f'CREATE TABLE IF NOT EXISTS "{table}" ({", ".join(cols)})')
