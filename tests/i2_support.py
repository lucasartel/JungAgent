"""Harness for the I2 tests (dream.query and the dream-aware readers).

No tests here. It extends the I1 world (real A2.5 producers, a second Relation,
a second instance, same database) with the per-instance switch and with
``agent_dreams`` rows shaped like the real writer (relation-private, with the
source refs the dream was born from). Synthetic text, offline, $0.
"""
import json

from tests.i1_support import I1World
from tests.m2_transport_identity_support import _INSTANCE_A


class I2World(I1World):
    """The I1 world plus dreams and the ``dream_reading_enabled`` switch."""

    def enable(self, on=True, instance=_INSTANCE_A):
        """Flip the switch the way the admin route does (row must already exist)."""
        self.db.conn.execute(
            "INSERT OR IGNORE INTO agent_instances (instance_id, display_name, status, "
            "created_at, updated_at) VALUES (?, ?, 'active', datetime('now'), datetime('now'))",
            (instance, instance))
        cur = self.db.conn.execute(
            "UPDATE agent_instances SET dream_reading_enabled=? WHERE instance_id=?",
            (1 if on else 0, instance))
        self.db.conn.commit()
        assert cur.rowcount == 1

    def dream(self, text, *, refs="own", relation=None, user="alice", instance=_INSTANCE_A,
              ownership="relation_private", origin="relation_private", status="pending",
              insight=None, null_scope=False):
        """One ``agent_dreams`` row; ``refs='own'`` = the Relation's conversation."""
        relation = relation or self.relation
        if refs == "own":
            refs = [f"conversation#{self.conversation}"]
        cur = self.db.conn.execute(
            "INSERT INTO agent_dreams (user_id,agent_instance,ownership_class,origin_class,"
            "origin_relation_id,origin_participant_user_id,source_refs_json,provenance_json,"
            "dream_content,symbolic_theme,extracted_insight,status) "
            "VALUES (?,?,?,?,?,?,?,'{}',?,?,?,?)",
            (user, instance, "legacy_unscoped" if null_scope else ownership,
             "legacy_unscoped" if null_scope else origin,
             None if null_scope else relation, None if null_scope else user,
             json.dumps(refs), f"{text}_CONTENT", f"{text}_THEME",
             insight if insight is not None else f"{text}_INSIGHT", status))
        self.db.conn.commit()
        return cur.lastrowid

    def dream_query(self, args=None, adapter=None, claims=None):
        return self.read("dream.query", args, adapter=adapter, claims=claims)

    def real_dream(self, text, *, refs="own", user="alice", relation=None,
                   instance=_INSTANCE_A, origin_class=None, with_relation=True):
        """A dream written by the real producer ``save_dream`` (no hand-made INSERT)."""
        relation = relation or self.relation
        if refs == "own":
            refs = [f"conversation#{self.conversation}"]
        kwargs = {"agent_instance": instance, "source_refs": refs,
                  "relation_id": relation if with_relation else None}
        if origin_class:
            kwargs["origin_class"] = origin_class
        number = self.db.save_dream(
            user, f"{text}_CONTENT", f"{text}_THEME", "funcao", "atitude", "humor", **kwargs)
        if number is not None:
            self.db.conn.execute("UPDATE agent_dreams SET extracted_insight=? WHERE id=?",
                                 (f"{text}_INSIGHT", number))
            self.db.conn.commit()
        return number
