"""Rumination rows shaped like the real schema, for lineage and provenance tests.

Fragments carry the scope columns and the real origin conversation, tensions
carry scope, and insights carry ``synthesis_refs_json`` like the real writer
(``jung_rumination.JungRumination._synthesize_tension``) records it.
"""
import json

from engines.insight_sources import build_record
from tests.m2_transport_identity_support import _INSTANCE_A, _conversation

TABLES = (
    "CREATE TABLE IF NOT EXISTS rumination_fragments (id INTEGER PRIMARY KEY, user_id TEXT, "
    "agent_instance TEXT, relation_id TEXT, source_conversation_id INTEGER, "
    "source_kind TEXT DEFAULT 'conversation')",
    "CREATE TABLE IF NOT EXISTS rumination_tensions (id INTEGER PRIMARY KEY, user_id TEXT, "
    "agent_instance TEXT, relation_id TEXT, tension_type TEXT, pole_a_content TEXT, "
    "pole_b_content TEXT, tension_description TEXT, intensity REAL, maturity_score REAL, "
    "status TEXT, pole_a_fragment_ids TEXT, pole_b_fragment_ids TEXT, connected_tension_ids TEXT)",
    "CREATE TABLE IF NOT EXISTS rumination_insights (id INTEGER PRIMARY KEY, user_id TEXT, "
    "agent_instance TEXT, relation_id TEXT, source_tension_id INTEGER, connected_tension_ids TEXT, "
    "symbol_content TEXT, question_content TEXT, full_message TEXT, crystallized_at TEXT, "
    "status TEXT DEFAULT 'ready', synthesis_refs_json TEXT)",
)


def create_tables(db):
    for ddl in TABLES:
        db.conn.execute(ddl)


def fragment(db, relation, kind="conversation", *, conversation=None, user="alice",
             instance=_INSTANCE_A, own_relation=None):
    """A fragment whose real origin conversation exists (unless ``conversation=0``)."""
    if conversation is None and kind == "conversation":
        conversation = _conversation(db, own_relation or relation, instance=instance, user=user)
    return db.conn.execute(
        "INSERT INTO rumination_fragments (user_id,agent_instance,relation_id,"
        "source_conversation_id,source_kind) VALUES (?,?,?,?,?)",
        (user, instance, relation, conversation or None, kind)).lastrowid


def tension(db, relation, fragments, status="open", *, connected=None, instance=_INSTANCE_A):
    ids = json.dumps(fragments)
    return db.conn.execute(
        "INSERT INTO rumination_tensions (user_id,agent_instance,relation_id,tension_type,"
        "pole_a_content,pole_b_content,tension_description,intensity,maturity_score,status,"
        "pole_a_fragment_ids,pole_b_fragment_ids,connected_tension_ids) "
        "VALUES ('alice',?,?,'t','a','b','d',0.5,0.5,?,?,?,?)",
        (instance, relation, status, ids, ids,
         json.dumps(connected) if connected else None)).lastrowid


def tension_fragments(db, tension_id):
    row = db.conn.execute(
        "SELECT pole_a_fragment_ids, pole_b_fragment_ids FROM rumination_tensions WHERE id=?",
        (tension_id,)).fetchone()
    return sorted(set(json.loads(row[0])) | set(json.loads(row[1])))


def insight(db, relation, tension_id, *, conversations=(), living_questions=False,
            record="auto", instance=_INSTANCE_A):
    """An insight with the sources record the real writer persists.

    ``record=None`` stands for an old insight (no record); a string is stored as is.
    """
    if record == "auto":
        record = None if tension_id is None else build_record(
            tension_id=tension_id, fragment_ids=tension_fragments(db, tension_id),
            conversation_ids=conversations, living_questions_used=living_questions)
    return db.conn.execute(
        "INSERT INTO rumination_insights (user_id,agent_instance,relation_id,source_tension_id,"
        "symbol_content,question_content,full_message,crystallized_at,synthesis_refs_json) "
        "VALUES ('alice',?,?,?,'sym','q','msg','2026-01-01',?)",
        (instance, relation, tension_id, record)).lastrowid
