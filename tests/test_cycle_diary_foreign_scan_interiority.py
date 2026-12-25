"""Regression tests for production-shaped interiority tables in foreign scan (PR #211)."""
from __future__ import annotations

import json
import sqlite3
import sys
import types
from pathlib import Path
from typing import Optional

import pytest

if not hasattr(sys.modules.get("openai"), "OpenAI"):
    _openai = types.ModuleType("openai")
    _openai.OpenAI = object
    sys.modules["openai"] = _openai
if not hasattr(sys.modules.get("anthropic"), "Anthropic"):
    _anthropic = types.ModuleType("anthropic")
    _anthropic.Anthropic = object
    sys.modules["anthropic"] = _anthropic

import scripts.legacy_diary_foreign_scan as foreign_scan
from scripts.legacy_diary_attest import parse_utc_timestamp
from scripts.legacy_diary_foreign_scan import (
    EXEMPT_NO_ACTIVITY_TIMESTAMP,
    PARENT_TIMESTAMP_JOINS,
    scan_pre_cutoff_foreign_activity,
)

CUTOFF = "2026-12-15T14:58:21+00:00"
CUTOFF_DT = parse_utc_timestamp(CUTOFF)


def _build_prod_shaped_db(*, parent_created_at: str = "2026-12-16T10:00:00+00:00",
                          parent_updated_at: str = "2026-12-16T10:00:00+00:00",
                          include_parent_row: bool = True,
                          anchor_instance: str = "jung_openbot",
                          anchor_relation: Optional[str] = "rel-v2",
                          token_instance: str = "jung_openbot",
                          token_relation: Optional[str] = "rel-v2",
                          include_unknown_timeless: bool = False) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.executescript(
        """
        CREATE TABLE agent_relations (
            relation_id TEXT PRIMARY KEY,
            agent_instance TEXT NOT NULL,
            participant_user_id TEXT NOT NULL,
            created_at DATETIME NOT NULL
        );
        INSERT INTO agent_relations VALUES
            ('rel-owner', 'jung_v1', 'admin-main', '2026-11-01T10:00:00+00:00'),
            ('rel-v2', 'jung_openbot', 'admin-main', '2026-12-15T14:59:04+00:00');

        CREATE TABLE interiority_experiences (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            agent_instance TEXT NOT NULL,
            user_id TEXT NOT NULL,
            origin_relation_id TEXT,
            origin_class TEXT NOT NULL,
            content TEXT NOT NULL,
            created_at DATETIME NOT NULL,
            updated_at DATETIME NOT NULL
        );
        CREATE TABLE interiority_experience_anchor_refs (
            experience_id INTEGER NOT NULL REFERENCES interiority_experiences(id),
            agent_instance TEXT,
            origin_relation_id TEXT,
            origin_class TEXT,
            anchor_table TEXT NOT NULL,
            anchor_row_id INTEGER NOT NULL,
            PRIMARY KEY (anchor_table, anchor_row_id, experience_id)
        );
        CREATE TABLE interiority_experience_tokens (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            experience_id INTEGER NOT NULL REFERENCES interiority_experiences(id),
            agent_instance TEXT NOT NULL,
            user_id TEXT NOT NULL,
            origin_class TEXT NOT NULL,
            origin_relation_id TEXT,
            token TEXT NOT NULL
        );
        CREATE TABLE interiority_mcp_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            agent_instance TEXT NOT NULL,
            relation_id TEXT NOT NULL,
            operation TEXT NOT NULL,
            contract_version TEXT NOT NULL,
            duration_ms REAL NOT NULL,
            status TEXT NOT NULL,
            error_code TEXT,
            tokens INTEGER,
            cost REAL
        );
        """
    )
    if include_parent_row:
        conn.execute(
            "INSERT INTO interiority_experiences VALUES (1, 'jung_openbot', 'admin-main', 'rel-v2', 'relation_private', 'SECRET_EXP_TEXT', ?, ?)",
            (parent_created_at, parent_updated_at),
        )
    conn.execute(
        "INSERT INTO interiority_experience_anchor_refs VALUES (1, ?, ?, 'relation_private', 'conversations', 10)",
        (anchor_instance, anchor_relation),
    )
    conn.execute(
        "INSERT INTO interiority_experience_tokens VALUES (1, 1, ?, 'admin-main', 'relation_private', ?, 'SECRET_TOKEN_TEXT')",
        (token_instance, token_relation),
    )
    conn.execute(
        "INSERT INTO interiority_mcp_events VALUES (1, 'jung_openbot', 'rel-v2', 'SECRET_OP', 'v1', 12.5, 'ok', NULL, 42, 0.01)"
    )
    if include_unknown_timeless:
        conn.execute(
            "CREATE TABLE rogue_timeless_table (id INTEGER PRIMARY KEY, agent_instance TEXT NOT NULL, relation_id TEXT NOT NULL, payload TEXT)"
        )
        conn.execute(
            "INSERT INTO rogue_timeless_table VALUES (1, 'jung_openbot', 'rel-v2', 'SECRET_ROGUE')"
        )
    conn.commit()
    return conn


_TABLES = [
    "interiority_experience_anchor_refs",
    "interiority_experience_tokens",
    "interiority_mcp_events",
]


def test_without_parent_join_and_exemption_aborts_on_all_three_tables(monkeypatch):
    conn = _build_prod_shaped_db()
    monkeypatch.setattr(foreign_scan, "PARENT_TIMESTAMP_JOINS", {})
    monkeypatch.setattr(foreign_scan, "EXEMPT_NO_ACTIVITY_TIMESTAMP", frozenset())

    findings = scan_pre_cutoff_foreign_activity(
        conn, canonical_instance="jung_v1", cutoff_dt=CUTOFF_DT,
        parse_ts=parse_utc_timestamp, tables=_TABLES,
    )
    assert findings == [
        "interiority_experience_anchor_refs:timestamp_column_missing=1",
        "interiority_experience_tokens:timestamp_column_missing=1",
        "interiority_mcp_events:timestamp_column_missing=1",
    ]


def test_production_shape_post_cutoff_passes_with_zero_findings():
    assert "interiority_mcp_events" in EXEMPT_NO_ACTIVITY_TIMESTAMP
    assert set(PARENT_TIMESTAMP_JOINS) >= {
        "interiority_experience_anchor_refs",
        "interiority_experience_tokens",
    }
    conn = _build_prod_shaped_db()
    findings = scan_pre_cutoff_foreign_activity(
        conn, canonical_instance="jung_v1", cutoff_dt=CUTOFF_DT,
        parse_ts=parse_utc_timestamp, tables=_TABLES + ["interiority_experiences"],
    )
    assert findings == []


def test_pre_cutoff_parent_still_aborts_anchor_refs_and_tokens_without_content():
    conn = _build_prod_shaped_db(
        parent_created_at="2026-12-10T08:00:00+00:00",
        parent_updated_at="2026-12-16T10:00:00+00:00",
    )
    findings = scan_pre_cutoff_foreign_activity(
        conn, canonical_instance="jung_v1", cutoff_dt=CUTOFF_DT,
        parse_ts=parse_utc_timestamp, tables=_TABLES,
    )
    assert findings == [
        "interiority_experience_anchor_refs:pre_cutoff=1",
        "interiority_experience_tokens:pre_cutoff=1",
    ]
    joined = " ".join(findings)
    assert "SECRET_" not in joined


def test_pre_cutoff_parent_detected_via_foreign_relation_even_with_canonical_instance():
    conn = _build_prod_shaped_db(
        parent_created_at="2026-12-10T08:00:00+00:00",
        anchor_instance="jung_v1",
        anchor_relation="rel-v2",
        token_instance="jung_v1",
        token_relation="rel-v2",
    )
    findings = scan_pre_cutoff_foreign_activity(
        conn, canonical_instance="jung_v1", cutoff_dt=CUTOFF_DT,
        parse_ts=parse_utc_timestamp, tables=_TABLES,
    )
    assert findings == [
        "interiority_experience_anchor_refs:pre_cutoff=1",
        "interiority_experience_tokens:pre_cutoff=1",
    ]


def test_orphan_fk_and_invalid_parent_timestamp_abort_fail_closed():
    orphan = _build_prod_shaped_db(include_parent_row=False)
    assert scan_pre_cutoff_foreign_activity(
        orphan, canonical_instance="jung_v1", cutoff_dt=CUTOFF_DT,
        parse_ts=parse_utc_timestamp, tables=_TABLES,
    ) == [
        "interiority_experience_anchor_refs:invalid_timestamp=1",
        "interiority_experience_tokens:invalid_timestamp=1",
    ]

    bad_ts = _build_prod_shaped_db(parent_created_at="2026-12-16")  # date-only
    assert scan_pre_cutoff_foreign_activity(
        bad_ts, canonical_instance="jung_v1", cutoff_dt=CUTOFF_DT,
        parse_ts=parse_utc_timestamp, tables=_TABLES,
    ) == [
        "interiority_experience_anchor_refs:invalid_timestamp=1",
        "interiority_experience_tokens:invalid_timestamp=1",
    ]


def test_missing_parent_table_or_fk_column_aborts_fail_closed():
    conn = _build_prod_shaped_db()
    conn.execute("DROP TABLE interiority_experiences")
    conn.commit()
    assert scan_pre_cutoff_foreign_activity(
        conn, canonical_instance="jung_v1", cutoff_dt=CUTOFF_DT,
        parse_ts=parse_utc_timestamp, tables=["interiority_experience_anchor_refs", "interiority_experience_tokens"],
    ) == [
        "interiority_experience_anchor_refs:parent_table_missing",
        "interiority_experience_tokens:parent_table_missing",
    ]

    conn2 = sqlite3.connect(":memory:")
    conn2.executescript(
        """
        CREATE TABLE agent_relations (relation_id TEXT PRIMARY KEY, agent_instance TEXT NOT NULL);
        INSERT INTO agent_relations VALUES ('rel-v2', 'jung_openbot');
        CREATE TABLE interiority_experiences (id INTEGER PRIMARY KEY, created_at DATETIME NOT NULL);
        CREATE TABLE interiority_experience_tokens (id INTEGER PRIMARY KEY, agent_instance TEXT NOT NULL);
        """
    )
    assert scan_pre_cutoff_foreign_activity(
        conn2, canonical_instance="jung_v1", cutoff_dt=CUTOFF_DT,
        parse_ts=parse_utc_timestamp, tables=["interiority_experience_tokens"],
    ) == ["interiority_experience_tokens:parent_fk_column_missing"]


def test_unlisted_timeless_table_outside_exemption_still_aborts():
    conn = _build_prod_shaped_db(include_unknown_timeless=True)
    findings = scan_pre_cutoff_foreign_activity(
        conn, canonical_instance="jung_v1", cutoff_dt=CUTOFF_DT,
        parse_ts=parse_utc_timestamp, tables=_TABLES + ["rogue_timeless_table"],
    )
    assert findings == ["rogue_timeless_table:timestamp_column_missing=1"]
    assert "SECRET_ROGUE" not in " ".join(findings)


def test_full_discovery_mode_passes_prod_shape_and_blocks_unknown_timeless(monkeypatch):
    conn = _build_prod_shaped_db()
    # Stub full required/optional table sets so discovery focuses on interiority tables.
    monkeypatch.setattr(foreign_scan, "REQUIRED_HISTORY_SPECS", {})
    monkeypatch.setattr(foreign_scan, "OPTIONAL_HISTORY_SPECS", {})
    monkeypatch.setattr(foreign_scan, "RUMINATION_HISTORY_TABLES", frozenset())
    monkeypatch.setattr(foreign_scan, "IDENTITY_NUCLEAR_HISTORY_TABLES", frozenset())

    assert scan_pre_cutoff_foreign_activity(
        conn, canonical_instance="jung_v1", cutoff_dt=CUTOFF_DT,
        parse_ts=parse_utc_timestamp, tables=None,
    ) == []

    conn.execute(
        "CREATE TABLE rogue_new_table (id INTEGER PRIMARY KEY, agent_instance TEXT NOT NULL, relation_id TEXT NOT NULL)"
    )
    conn.execute("INSERT INTO rogue_new_table VALUES (1, 'jung_openbot', 'rel-v2')")
    conn.commit()
    assert scan_pre_cutoff_foreign_activity(
        conn, canonical_instance="jung_v1", cutoff_dt=CUTOFF_DT,
        parse_ts=parse_utc_timestamp, tables=None,
    ) == ["rogue_new_table:timestamp_column_missing=1"]
