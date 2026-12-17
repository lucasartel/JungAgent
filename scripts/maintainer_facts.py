#!/usr/bin/env python3
"""Local maintainer CLI for scoped V2 fact preview and transactional replacement.

Read-only preview and separate transactional apply for ``user_facts_v2``:
- No environment defaults for database path or scope identifiers.
- Exact selection by ``--table``, ``--fact-id``, ``--expected-version``,
  ``--agent-instance``, ``--relation-id``, and ``--participant-user-id``.
- Explicit handling for V1 (``user_facts``) and ``legacy_unscoped`` rows
  (kept in review without inferring Relation).
- Confirmed source conversation check before writing a replacement version.

Usage:
    python scripts/maintainer_facts.py preview --db-path ... --table user_facts_v2 ...
    python scripts/maintainer_facts.py apply   --db-path ... --table user_facts_v2 ... --new-value ...
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from core.db.fact_remediation import (
    SUPPORTED_FACT_TABLES,
    FactRemediationError,
    apply_fact_replacement,
    parse_positive_int,
    preview_fact_remediation,
)

logger = logging.getLogger(__name__)


class _ExplicitArgumentParser(argparse.ArgumentParser):
    """Argument parser whose error output never echoes private CLI values."""

    def error(self, message: str) -> None:
        self.exit(
            2,
            f"{self.format_usage()}{self.prog}: error: invalid arguments (see --help)\n",
        )


def _add_common_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--db-path", required=True)
    parser.add_argument("--table", required=True, choices=SUPPORTED_FACT_TABLES)
    parser.add_argument("--fact-id", required=True)
    parser.add_argument("--expected-version", required=True)
    parser.add_argument("--agent-instance", required=True)
    parser.add_argument("--relation-id", required=True)
    parser.add_argument("--participant-user-id", required=True)
    parser.add_argument("--source-conversation-id", default=None)
    parser.add_argument("--confidence", default=None)
    parser.add_argument("--context", default=None)
    parser.add_argument("--paraphrase-attestation", default=None)
    parser.add_argument("--pretty", action="store_true")


def build_parser() -> argparse.ArgumentParser:
    parser = _ExplicitArgumentParser(
        prog="maintainer_facts.py",
        description="Read-only preview and separate transactional apply for V2 facts.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    preview_parser = subparsers.add_parser(
        "preview",
        help="Read-only preview of target fact, scope, source confirmation, and V1/legacy status.",
    )
    _add_common_flags(preview_parser)
    preview_parser.add_argument("--new-value", default=None)

    apply_parser = subparsers.add_parser(
        "apply",
        help="Transactionally create a replacement version for an eligible V2 fact.",
    )
    _add_common_flags(apply_parser)
    apply_parser.add_argument("--new-value", required=True)
    return parser


def _error_payload(mode: str, code: str, field: Optional[str] = None) -> Dict[str, Any]:
    payload: Dict[str, Any] = {"mode": mode, "error": code}
    if field is not None:
        payload["field"] = field
    return payload


def _validate_args(args: argparse.Namespace) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    mode = str(args.command)
    fact_id = parse_positive_int(args.fact_id)
    if fact_id is None:
        return None, _error_payload(mode, "invalid_fact_id", "fact_id")

    expected_version = parse_positive_int(args.expected_version)
    if expected_version is None:
        return None, _error_payload(mode, "invalid_expected_version", "expected_version")

    for field in ("agent_instance", "relation_id", "participant_user_id"):
        val = getattr(args, field, None)
        if not isinstance(val, str) or not val.strip():
            return None, _error_payload(mode, "missing_scope_field", field)

    source_conv_id: Optional[int] = None
    if args.source_conversation_id is not None:
        source_conv_id = parse_positive_int(args.source_conversation_id)
        if source_conv_id is None:
            return None, _error_payload(mode, "invalid_source_conversation_id", "source_conversation_id")

    confidence: Optional[float] = None
    if args.confidence is not None:
        try:
            confidence = float(args.confidence)
        except (TypeError, ValueError):
            return None, _error_payload(mode, "invalid_confidence", "confidence")
        if not math.isfinite(confidence) or not (0.0 <= confidence <= 1.0):
            return None, _error_payload(mode, "invalid_confidence", "confidence")

    if mode == "apply":
        if not isinstance(args.new_value, str) or not args.new_value.strip():
            return None, _error_payload(mode, "new_value_required", "new_value")

    paraphrase_attestation: Optional[str] = None
    if args.paraphrase_attestation is not None:
        if not isinstance(args.paraphrase_attestation, str) or len(args.paraphrase_attestation.strip()) < 5:
            return None, _error_payload(mode, "invalid_paraphrase_attestation", "paraphrase_attestation")
        paraphrase_attestation = args.paraphrase_attestation.strip()

    db_path = args.db_path if isinstance(args.db_path, str) else ""
    if not db_path:
        return None, _error_payload(mode, "database_not_found", "db_path")
    try:
        resolved_db = Path(db_path).resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        return None, _error_payload(mode, "database_not_found", "db_path")
    if not resolved_db.is_file():
        return None, _error_payload(mode, "database_not_found", "db_path")

    return {
        "mode": mode,
        "db_path": db_path,
        "table": str(args.table),
        "fact_id": fact_id,
        "expected_version": expected_version,
        "agent_instance": args.agent_instance.strip(),
        "relation_id": args.relation_id.strip(),
        "participant_user_id": args.participant_user_id.strip(),
        "new_value": args.new_value.strip() if isinstance(args.new_value, str) and args.new_value.strip() else args.new_value,
        "source_conversation_id": source_conv_id,
        "confidence": confidence,
        "context": args.context,
        "paraphrase_attestation": paraphrase_attestation,
    }, None


def run(args: argparse.Namespace) -> Tuple[Dict[str, Any], int]:
    validated, error = _validate_args(args)
    if error is not None:
        return error, 1
    assert validated is not None
    mode = validated.pop("mode")
    try:
        if mode == "preview":
            return preview_fact_remediation(**validated), 0
        return apply_fact_replacement(**validated), 0
    except FactRemediationError as exc:
        logger.warning("maintainer_facts refused mode=%s code=%s", mode, exc.code)
        return _error_payload(mode, exc.code), 1
    except sqlite3.Error as exc:
        logger.warning(
            "maintainer_facts sqlite_error mode=%s type=%s",
            mode,
            type(exc).__name__,
        )
        return _error_payload(mode, "database_operation_failed"), 1


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    payload, exit_code = run(args)
    if args.pretty:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(payload, ensure_ascii=False))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
