#!/usr/bin/env python3
"""List, issue, or revoke MCP transport credentials for an explicit SQLite DB.

Usage examples:
  python scripts/operations/transport_credentials.py --db-path /data/jung_hybrid.db list --relation-id rel-1
  python scripts/operations/transport_credentials.py --db-path /data/jung_hybrid.db issue --relation-id rel-1
  python scripts/operations/transport_credentials.py --db-path /data/jung_hybrid.db revoke --credential-id tc_...

The issue command prints the secret once to stdout. Do not redirect it to logs.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys
import threading

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class _CredentialDB:
    """Small SQLite facade; avoid booting unrelated providers or migrations."""

    def __init__(self, path: Path):
        self.conn = sqlite3.connect(str(path), timeout=30)
        self.conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()

    def get_agent_relation(self, relation_id: str):
        row = self.conn.execute(
            "SELECT relation_id, agent_instance, participant_user_id, org_id, "
            "relation_type, role, status, consent_status FROM agent_relations "
            "WHERE relation_id = ? LIMIT 1", (relation_id,),
        ).fetchone()
        return dict(row) if row else None

    def resolve_relation_id(self, *, agent_instance=None, participant_user_id=None, relation_id=None):
        row = self.get_agent_relation(str(relation_id or "")) if relation_id else None
        if row and agent_instance and row["agent_instance"] != agent_instance:
            raise ValueError("relation_agent_instance_mismatch")
        if row and participant_user_id and row["participant_user_id"] != participant_user_id:
            raise ValueError("relation_participant_mismatch")
        return str(relation_id) if row else None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db-path", required=True, help="Explicit SQLite database path")
    commands = parser.add_subparsers(dest="command", required=True)
    listing = commands.add_parser("list", help="List safe credential metadata")
    listing.add_argument("--relation-id", required=True)
    issue = commands.add_parser("issue", help="Issue a credential, showing secret once")
    issue.add_argument("--relation-id", required=True)
    issue.add_argument("--ttl-seconds", type=int)
    revoke = commands.add_parser("revoke", help="Revoke a credential by id")
    revoke.add_argument("--credential-id", required=True)
    return parser


def run(args) -> int:
    path = Path(args.db_path).expanduser().resolve()
    if not path.is_file():
        raise SystemExit("Database file does not exist")
    os.environ["SQLITE_DB_PATH"] = str(path)
    from core.db.transport_credentials import credentials_for_binding, credential_by_id
    from engines.transport_identity import issue_transport_credential, revoke_transport_credential
    from instance_config import AGENT_INSTANCE

    db = _CredentialDB(path)
    try:
        if args.command == "list":
            relation = db.get_agent_relation(args.relation_id)
            if not relation or relation.get("agent_instance") != AGENT_INSTANCE:
                raise SystemExit("Relation not found for this instance")
            print(json.dumps(credentials_for_binding(db, AGENT_INSTANCE, args.relation_id), indent=2))
        elif args.command == "issue":
            relation = db.get_agent_relation(args.relation_id)
            if not relation or relation.get("agent_instance") != AGENT_INSTANCE:
                raise SystemExit("Relation not found for this instance")
            result = issue_transport_credential(
                db, agent_instance=AGENT_INSTANCE,
                participant_user_id=relation["participant_user_id"],
                relation_id=relation["relation_id"], issued_by="operations-cli",
                ttl_seconds=args.ttl_seconds,
            )
            # One-time secret display is the command's deliberate output, not a log.
            safe = {key: result[key] for key in (
                "credential_id", "issued_by", "issued_at", "expires_at", "revoked_at"
            )}
            print(json.dumps(safe, indent=2))
            print("secret (shown once): " + result["secret"])
        else:
            credential = credential_by_id(db, args.credential_id)
            if not credential or credential.get("agent_instance") != AGENT_INSTANCE:
                raise SystemExit("Credential not found for this instance")
            print(json.dumps({"credential_id": args.credential_id,
                              "revoked": revoke_transport_credential(db, args.credential_id)}))
    finally:
        db.conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(run(build_parser().parse_args()))
