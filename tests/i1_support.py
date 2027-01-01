"""Harness for the I1 tests (identity.read, rumination.query, reflective influence).

No tests here. It builds on the real A2.5 world (real admission, real extro
runner, real rumination schema; only the LLM is stubbed) and adds rows the
way the real writers record them, plus a second Relation and a second instance
in the same database. Synthetic text, offline, $0.
"""
import json
from pathlib import Path

from engines.insight_sources import build_record
from engines.interiority_circuit import InteriorityCircuit
from engines.interiority_mcp_adapter import InteriorityMCPAdapter
from tests.m2_transport_identity_support import (
    _INSTANCE_A, _INSTANCE_B, _conversation, _generator, _issued, _register)
from tests.test_a25_extro_experience_lineage import World

IDENTITY_MIGRATION = Path(__file__).resolve().parents[1] / "migrations" / "006_agent_identity_nuclear.sql"
_ADDITIVE = (("ownership_class", "TEXT NOT NULL DEFAULT 'legacy_unscoped'"),
             ("origin_class", "TEXT NOT NULL DEFAULT 'legacy_unscoped'"),
             ("origin_relation_id", "TEXT"), ("origin_participant_user_id", "TEXT"),
             ("source_refs_json", "TEXT NOT NULL DEFAULT '[]'"),
             ("provenance_json", "TEXT NOT NULL DEFAULT '{}'"))
IDENTITY_TABLES = ("agent_identity_core", "agent_identity_contradictions", "agent_possible_selves",
                   "agent_relational_identity")
TOOLS_READ = ("identity.read", "rumination.query")


def table_counts(db):
    """Row counts of every table: any write by a read-only tool changes this."""
    names = [r[0] for r in db.conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
    return {n: db.conn.execute(f"SELECT COUNT(*) FROM {n}").fetchone()[0] for n in names}


class I1World(World):
    """The A2.5 world plus identity tables, a second Relation and a second instance."""

    def __init__(self, tmp_path, monkeypatch):
        super().__init__(tmp_path, monkeypatch)
        conn = self.db.conn
        conn.executescript(IDENTITY_MIGRATION.read_text(encoding="utf-8"))
        for table in IDENTITY_TABLES:
            for column, definition in _ADDITIVE:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
        conn.commit()
        self.rel_carol = _register(self.db, "carol", instance=_INSTANCE_A)
        self.conv_carol = _conversation(self.db, self.rel_carol, instance=_INSTANCE_A, user="carol")
        self.rel_b = _register(self.db, "alice", instance=_INSTANCE_B)
        self.conv_b = _conversation(self.db, self.rel_b, instance=_INSTANCE_B, user="alice")

    # -- adapters / claims ----------------------------------------------------------

    def other_adapter(self, participant, relation, instance=_INSTANCE_A):
        issued = _issued(self.db, participant, relation, instance=instance)
        circuit = InteriorityCircuit(self.db, _generator, agent_instance=instance)
        adapter = InteriorityMCPAdapter(self.db, circuit, issued["secret"])
        claims = {"agent_instance": instance, "participant_user_id": participant,
                  "relation_id": relation}
        return adapter, claims

    # -- rumination rows (shaped like the real writers) -----------------------------

    def fragment(self, text, *, relation=None, conversation=None, instance=_INSTANCE_A,
                 user="alice", kind="conversation"):
        relation = relation or self.relation
        conversation = self.conversation if conversation is None else conversation
        cur = self.db.conn.execute(
            "INSERT INTO rumination_fragments (user_id,agent_instance,relation_id,fragment_type,"
            "content,source_kind,source_conversation_id,emotional_weight) "
            "VALUES (?,?,?,'thought',?,?,?,0.7)",
            (user, instance, relation, text, kind, conversation or None))
        self.db.conn.commit()
        return cur.lastrowid

    def tension(self, fragments, text, *, relation=None, instance=_INSTANCE_A, user="alice",
                status="open"):
        refs = json.dumps(fragments)
        cur = self.db.conn.execute(
            "INSERT INTO rumination_tensions (user_id,agent_instance,relation_id,tension_type,"
            "pole_a_content,pole_a_fragment_ids,pole_b_content,pole_b_fragment_ids,"
            "tension_description,intensity,maturity_score,status) "
            "VALUES (?,?,?,'value_behavior',?,?,?,?,'descricao',0.8,0.6,?)",
            (user, instance, relation or self.relation, f"{text} A", refs, f"{text} B", refs,
             status))
        self.db.conn.commit()
        return cur.lastrowid

    def insight(self, tension_id, text, *, conversation=None, relation=None,
                instance=_INSTANCE_A, user="alice"):
        conversation = self.conversation if conversation is None else conversation
        fragments = sorted({n for col in ("pole_a_fragment_ids", "pole_b_fragment_ids")
                            for n in json.loads(self.db.conn.execute(
                                f"SELECT {col} FROM rumination_tensions WHERE id=?",
                                (tension_id,)).fetchone()[0])})
        record = build_record(tension_id=tension_id, fragment_ids=fragments,
                              conversation_ids=[conversation], living_questions_used=False)
        cur = self.db.conn.execute(
            "INSERT INTO rumination_insights (user_id,agent_instance,relation_id,source_tension_id,"
            "symbol_content,question_content,full_message,status,synthesis_refs_json) "
            "VALUES (?,?,?,?,'simbolo','pergunta',?,'ready',?)",
            (user, instance, relation or self.relation, tension_id, text, record))
        self.db.conn.commit()
        return cur.lastrowid

    def chain(self, tag, **kwargs):
        """fragment -> tension -> insight, each with its own marker text."""
        fragment = self.fragment(f"{tag}_FRAGMENT", **{
            k: v for k, v in kwargs.items() if k in ("relation", "conversation", "instance", "user")})
        tension = self.tension([fragment], f"{tag}_TENSION", **{
            k: v for k, v in kwargs.items() if k in ("relation", "instance", "user")})
        insight = self.insight(tension, f"{tag}_INSIGHT", **{
            k: v for k, v in kwargs.items() if k in ("relation", "conversation", "instance", "user")})
        return fragment, tension, insight

    # -- identity rows ---------------------------------------------------------------

    def core(self, text, *, refs=None, relation=None, user="alice", instance=_INSTANCE_A,
             certainty=0.9):
        refs = [f"conversation#{self.conversation}"] if refs is None else refs
        cur = self.db.conn.execute(
            "INSERT INTO agent_identity_core (agent_instance,attribute_type,content,certainty,"
            "stability_score,is_current,ownership_class,origin_class,origin_relation_id,"
            "origin_participant_user_id,source_refs_json) "
            "VALUES (?,'trait',?,?,0.8,1,'relation_private','relation_private',?,?,?)",
            (instance, text, certainty, relation or self.relation, user, json.dumps(refs)))
        self.db.conn.commit()
        return cur.lastrowid

    def possible_self(self, text, *, refs=None, relation=None, user="alice",
                      instance=_INSTANCE_A):
        refs = [f"conversation#{self.conversation}"] if refs is None else refs
        cur = self.db.conn.execute(
            "INSERT INTO agent_possible_selves (agent_instance,self_type,description,vividness,"
            "ownership_class,origin_class,origin_relation_id,origin_participant_user_id,"
            "source_refs_json) VALUES (?,'ideal',?,0.7,'relation_private','relation_private',?,?,?)",
            (instance, text, relation or self.relation, user, json.dumps(refs)))
        self.db.conn.commit()
        return cur.lastrowid

    def contradiction(self, a, b, *, refs=None, relation=None, user="alice",
                      instance=_INSTANCE_A):
        refs = [f"conversation#{self.conversation}"] if refs is None else refs
        cur = self.db.conn.execute(
            "INSERT INTO agent_identity_contradictions (agent_instance,pole_a,pole_b,"
            "contradiction_type,tension_level,salience,status,ownership_class,origin_class,"
            "origin_relation_id,origin_participant_user_id,source_refs_json) "
            "VALUES (?,?,?,'value',0.6,0.6,'unresolved','relation_private','relation_private',"
            "?,?,?)", (instance, a, b, relation or self.relation, user, json.dumps(refs)))
        self.db.conn.commit()
        return cur.lastrowid

    def read(self, name="identity.read", args=None, adapter=None, claims=None):
        return (adapter or self.adapter).call(name, {**(claims or self.claims), **(args or {})})


def items(result, kind):
    return result["kinds"][kind]["items"]


def blob(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)
