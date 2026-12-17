"""Read-only CLI probe for text-free scope and MCP window counts.

``scripts/remote_db_probe.py mcp_scope ...`` runs ``core.db.mcp_scope_probe.probe_mcp_scope``
for one explicitly stated Relation scope, using a ``mode=ro`` snapshot hardened with
``PRAGMA query_only = ON`` and a single ``BEGIN``/``ROLLBACK`` transaction.

Deliberate guarantees:
- No environment defaults for ``--agent-instance``, ``--relation-id``,
  ``--participant-user-id``, or ``--db-path``; all four are required.
- Arguments are validated BEFORE opening the database file.
- Output is strictly text-free (counts, flags, and scope metadata only).
"""
from __future__ import annotations

import argparse
import getpass
import json
import logging
import os
import sqlite3
import sys
import warnings
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from core.db.interiority_store import DEFAULT_CONTEXT_LIMIT, MAX_CONTEXT_ITEMS
from core.db.knowledge_questions import MAX_QUESTION_SEARCH_LIMIT
from core.db.mcp_scope_probe import (
    DEFAULT_QUESTION_QUERY_LIMIT,
    probe_mcp_scope_authenticated,
    probe_mcp_scope_declared,
)

logger = logging.getLogger(__name__)

PROBE_NAME = "mcp_scope"


class _ExplicitArgumentParser(argparse.ArgumentParser):
    """Argument parser whose errors never echo raw CLI arguments."""

    def error(self, message: str) -> None:
        self.exit(
            2,
            f"{self.format_usage()}{self.prog}: error: invalid arguments (see --help)\n",
        )


def _error(code: str, field: Optional[str] = None) -> Dict[str, Any]:
    payload: Dict[str, Any] = {"probe": PROBE_NAME, "error": code}
    if field is not None:
        payload["field"] = field
    return payload


def build_parser() -> argparse.ArgumentParser:
    parser = _ExplicitArgumentParser(
        prog="remote_db_probe.py mcp_scope",
        description=(
            "Read-only, text-free scope and MCP window count probe for "
            "beliefs (agent_identity_core) and historical questions (knowledge_gaps)."
        ),
    )
    parser.add_argument(
        "--scope-mode",
        choices=("authenticated", "declared"),
        default="authenticated",
        help="Use 'authenticated' (bound transport credential) or 'declared' (offline identifier check).",
    )
    parser.add_argument("--credential-env", default=None)
    parser.add_argument(
        "--credential-stdin",
        action="store_true",
        help="Read bound transport credential from protected stdin or TTY prompt.",
    )
    parser.add_argument("--agent-instance", default=None)
    parser.add_argument("--relation-id", default=None)
    parser.add_argument("--participant-user-id", default=None)
    parser.add_argument("--db-path", required=True)
    parser.add_argument("--context-limit", default=str(DEFAULT_CONTEXT_LIMIT))
    parser.add_argument("--question-query-limit", default=str(DEFAULT_QUESTION_QUERY_LIMIT))
    parser.add_argument("--focus", default="")
    parser.add_argument("--pretty", action="store_true")
    return parser


def _parse_bounded_int(value: Any, *, minimum: int, maximum: int) -> Optional[int]:
    if isinstance(value, bool):
        return None
    raw = str(value).strip() if value is not None else ""
    if not raw or not raw.isascii() or not raw.isdigit():
        return None
    digits = raw.lstrip("0")
    if not digits or len(digits) > len(str(maximum)):
        return None
    parsed = int(digits)
    return parsed if minimum <= parsed <= maximum else None


def _read_protected_credential(
    args: argparse.Namespace,
) -> Tuple[Optional[str], Optional[Dict[str, Any]]]:
    cached = getattr(args, "_cached_stdin_credential", None)
    if cached is not None:
        return str(cached), None
    if sys.stdin is not None and sys.stdin.isatty():
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                secret = str(getpass.getpass("Transport credential: ") or "").strip()
        except getpass.GetPassWarning:
            return None, _error("unprotected_tty_input", "credential_stdin")
        except EOFError:
            secret = ""
    elif sys.stdin is not None:
        secret = str(sys.stdin.read() or "").strip()
    else:
        secret = ""
    setattr(args, "_cached_stdin_credential", secret)
    return secret, None


def _resolve_credential(args: argparse.Namespace) -> Tuple[Optional[str], Optional[Dict[str, Any]]]:
    has_env = args.credential_env is not None
    has_stdin = bool(getattr(args, "credential_stdin", False))
    if args.scope_mode == "declared":
        if has_env or has_stdin:
            return None, _error("credential_not_allowed_in_declared_mode", "scope_mode")
        return None, None
    if has_env and has_stdin:
        return None, _error("ambiguous_credential_source", "credential")
    if has_env:
        env_name = str(args.credential_env or "").strip()
        if not env_name:
            return None, _error("transport_identity_required", "credential_env")
        secret = str(os.environ.get(env_name, "")).strip()
        if not secret:
            return None, _error("transport_identity_required", "credential_env")
        return secret, None
    if has_stdin:
        secret, read_err = _read_protected_credential(args)
        if read_err is not None:
            return None, read_err
        if not secret:
            return None, _error("transport_identity_required", "credential_stdin")
        return secret, None
    return None, _error("transport_identity_required", "credential")


def validate_args(args: argparse.Namespace) -> Optional[Dict[str, Any]]:
    has_env = args.credential_env is not None
    has_stdin = bool(getattr(args, "credential_stdin", False))
    if args.scope_mode == "declared" and (has_env or has_stdin):
        return _error("credential_not_allowed_in_declared_mode", "scope_mode")
    if has_env and has_stdin:
        return _error("ambiguous_credential_source", "credential")
    if args.scope_mode == "authenticated" and not has_env and not has_stdin:
        return _error("transport_identity_required", "credential")
    if args.scope_mode == "declared":
        for flag in ("agent_instance", "relation_id", "participant_user_id"):
            val = getattr(args, flag, None)
            if not isinstance(val, str) or not val.strip():
                return _error("missing_scope_field", flag)
    else:
        for flag in ("agent_instance", "relation_id", "participant_user_id"):
            val = getattr(args, flag, None)
            if val is not None and (not isinstance(val, str) or not val.strip()):
                return _error("missing_scope_field", flag)
    if _parse_bounded_int(args.context_limit, minimum=1, maximum=MAX_CONTEXT_ITEMS) is None:
        return _error("invalid_context_limit", "context_limit")
    if (
        _parse_bounded_int(
            args.question_query_limit, minimum=1, maximum=MAX_QUESTION_SEARCH_LIMIT
        )
        is None
    ):
        return _error("invalid_question_query_limit", "question_query_limit")
    db_path = args.db_path if isinstance(args.db_path, str) else ""
    if not db_path:
        return _error("database_not_found", "db_path")
    try:
        resolved_db = Path(db_path).resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        return _error("database_not_found", "db_path")
    if not resolved_db.is_file():
        return _error("database_not_found", "db_path")
    _, cred_err = _resolve_credential(args)
    if cred_err is not None:
        return cred_err
    return None


def _close_quietly(connection: Optional[sqlite3.Connection]) -> None:
    if connection is None:
        return
    try:
        if connection.in_transaction:
            connection.rollback()
    except sqlite3.Error as exc:
        logger.warning("[MCP SCOPE PROBE] rollback_failed type=%s", type(exc).__name__)
    try:
        connection.close()
    except sqlite3.Error as exc:
        logger.warning("[MCP SCOPE PROBE] close_failed type=%s", type(exc).__name__)


def run(
    args: argparse.Namespace,
    *,
    connect: Callable[[str], sqlite3.Connection],
) -> Tuple[Dict[str, Any], int]:
    error = validate_args(args)
    if error is not None:
        return error, 1

    context_limit = _parse_bounded_int(
        args.context_limit, minimum=1, maximum=MAX_CONTEXT_ITEMS
    )
    query_limit = _parse_bounded_int(
        args.question_query_limit, minimum=1, maximum=MAX_QUESTION_SEARCH_LIMIT
    )
    assert context_limit is not None and query_limit is not None

    try:
        connection = connect(str(args.db_path))
    except sqlite3.Error as exc:
        logger.warning("[MCP SCOPE PROBE] database_open_failed type=%s", type(exc).__name__)
        return _error("database_open_failed"), 1
    try:
        connection.execute("PRAGMA query_only = ON")
        connection.execute("BEGIN")
    except sqlite3.Error as exc:
        logger.warning("[MCP SCOPE PROBE] database_snapshot_failed type=%s", type(exc).__name__)
        _close_quietly(connection)
        return _error("database_snapshot_failed"), 1

    try:
        if args.scope_mode == "authenticated":
            secret, _ = _resolve_credential(args)
            payload = probe_mcp_scope_authenticated(
                connection,
                credential=secret,
                agent_instance=args.agent_instance.strip() if args.agent_instance else None,
                relation_id=args.relation_id.strip() if args.relation_id else None,
                participant_user_id=(
                    args.participant_user_id.strip() if args.participant_user_id else None
                ),
                context_limit=context_limit,
                question_query_limit=query_limit,
                focus=str(args.focus or ""),
            )
            return payload, (1 if payload.get("refused") else 0)
        payload = probe_mcp_scope_declared(
            connection,
            agent_instance=args.agent_instance.strip(),
            relation_id=args.relation_id.strip(),
            participant_user_id=args.participant_user_id.strip(),
            context_limit=context_limit,
            question_query_limit=query_limit,
            focus=str(args.focus or ""),
        )
        return payload, 0
    except sqlite3.Error as exc:
        logger.warning("[MCP SCOPE PROBE] database_read_failed type=%s", type(exc).__name__)
        return _error("database_read_failed"), 1
    finally:
        _close_quietly(connection)


def main(argv: List[str], *, connect: Callable[[str], sqlite3.Connection]) -> int:
    args = build_parser().parse_args(argv)
    payload, exit_code = run(args, connect=connect)
    if args.pretty:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(payload, ensure_ascii=False))
    return exit_code
