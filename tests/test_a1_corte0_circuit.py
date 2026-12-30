"""A1: the real Corte 0 circuit, proven at the inference boundary (offline, $0).

Synthetic scenarios mirror cases 116 (full chain), 114 (meta linked, will
missing) and 123 (meta unusable answer, will linked). The REAL engines run with
a spy on the real inference callable; no network, no paid call.
"""
import json
import sqlite3

import pytest

import agent_meta_consciousness as meta_module
import will_engine as will_module
from engines import interiority_assimilation as asm
from engines.circadian_interiority_bridge import ensure_schema
from tests.m2_transport_identity_support import _register
from tests.test_circadian_interiority_bridge import _experience
from tests.test_interiority_assimilation import (  # noqa: F401  (fixtures/helpers)
    INSTANCE, META_OK, SECRET, WILL_OK, Rig, _no_network, rig,
)


def _counts(rig_, **kwargs):
    return asm.reconciled_counts(
        rig_.db, agent_instance=kwargs.get("instance", INSTANCE),
        relation_id=kwargs.get("relation", rig_.relation),
        participant_user_id=kwargs.get("user", "admin"))


def _bucket(counts, name):
    return {k: v for k, v in counts.items() if v}.get(name, 0)


def test_full_progression_is_observed_at_the_inference_boundary(rig, monkeypatch):
    eid = rig.experience()
    seen = {}

    def spy(name, original):
        def call(prompt, **kwargs):
            # At the exact moment the real inference callable runs, the prompt
            # already carries the experience but nothing is recorded beyond
            # ``eligible``: inclusion is only written after the call returns.
            seen[f"{name}_at_call"] = rig.states([eid])[eid]["consumers"].get(
                "meta_consciousness" if name == "meta" else "will")
            seen[f"{name}_in_prompt"] = f"experience#{eid}" in prompt and SECRET in prompt
            return original(prompt, **kwargs)
        return call

    monkeypatch.setattr(meta_module, "get_llm_response", spy("meta", meta_module.get_llm_response))
    monkeypatch.setattr(will_module, "get_llm_response", spy("will", will_module.get_llm_response))
    assert _bucket(_counts(rig), "admitted") == 1  # starting point: admitted only

    reading, will = rig.run([eid])

    assert seen == {"meta_at_call": "eligible", "meta_in_prompt": True,
                    "will_at_call": "eligible", "will_in_prompt": True}
    entry = rig.states([eid])[eid]
    assert entry["consumers"] == {"meta_consciousness": "derived_linked", "will": "derived_linked"}
    assert entry["derived_refs"] == {"meta_consciousness": f"meta_consciousness#{reading['id']}",
                                     "will": f"will_state#{will['id']}"}
    counts = _counts(rig)
    assert counts["derived_linked"] == 1 and counts["total"] == 1


def test_case_116_full_chain_reconciles_as_derived_linked(rig):
    eid = rig.experience(key="c116")
    rig.run([eid])
    counts = _counts(rig)
    assert (counts["admitted"], counts["eligible"], counts["included_in_input"],
            counts["processed"], counts["derived_linked"], counts["legacy_unverified"]) == (0, 0, 0, 0, 1, 0)


def test_case_114_meta_linked_will_missing_is_explicit_not_presumed(rig):
    eid = rig.experience(key="c114")
    rig.raise_in = {"will"}
    rig.run([eid])
    entry = rig.states([eid])[eid]
    assert entry["consumers"] == {"meta_consciousness": "derived_linked", "will": "eligible"}
    assert "will" not in entry["derived_refs"]  # the missing link is visible, never filled in
    assert entry["state"] == "eligible"  # the slowest consumer decides
    counts = _counts(rig)
    assert counts["eligible"] == 1 and counts["derived_linked"] == 0
    assert rig.db.conn.execute("SELECT COUNT(*) FROM interiority_loop_feed_state").fetchone()[0] == 0


def test_case_123_unusable_meta_answer_stays_included_while_will_links(rig):
    eid = rig.experience(key="c123")
    rig.replies["meta"] = "not json"
    rig.run([eid])
    entry = rig.states([eid])[eid]
    assert entry["consumers"] == {"meta_consciousness": "included_in_input", "will": "derived_linked"}
    assert "meta_consciousness" not in entry["derived_refs"]
    assert _counts(rig)["included_in_input"] == 1
    assert rig.db.conn.execute("SELECT COUNT(*) FROM interiority_loop_feed_state").fetchone()[0] == 0


def test_content_omitted_from_the_prompt_never_advances_past_eligible(rig, monkeypatch):
    eid = rig.experience()
    monkeypatch.setattr(asm.AssimilationTracker, "payload_items", lambda self: [])
    reading, will = rig.run([eid])
    assert SECRET not in rig.all_prompts()  # the model never saw it
    assert reading["status"] == "generated" and will["status"] == "preliminary_generated"
    assert rig.states([eid])[eid]["consumers"] == {"meta_consciousness": "eligible", "will": "eligible"}
    assert rig.states([eid])[eid]["derived_refs"] == {}
    assert _counts(rig)["eligible"] == 1


def test_heuristic_fallback_without_processing_never_links(rig):
    eid = rig.experience()
    rig.raise_in = {"meta", "will"}
    reading, will = rig.run([eid])
    assert reading["status"] == "fallback" and will["status"].endswith("fallback")
    assert rig.states([eid])[eid]["derived_refs"] == {}
    counts = _counts(rig)
    assert counts["eligible"] == 1 and counts["derived_linked"] == 0
    # the heuristic artifact is stored, but with no link and no consumption claim
    assert rig.db.conn.execute("SELECT COUNT(*) FROM interiority_loop_feed_state").fetchone()[0] == 0


@pytest.mark.parametrize("table,engine", [("agent_meta_consciousness", "meta"),
                                          ("agent_will_states", "will")])
def test_persistence_failure_leaves_no_artifact_and_no_consumption(rig, table, engine):
    eid = rig.experience()
    rig.db.conn.execute(
        f"CREATE TRIGGER refuse_insert BEFORE INSERT ON {table} "
        "BEGIN SELECT RAISE(ABORT, 'synthetic persistence failure'); END")
    rig.db.conn.commit()
    try:
        rig.run([eid])
    except sqlite3.DatabaseError:
        pass  # the failure may surface or be absorbed; either way nothing is consumed
    key = "meta_consciousness" if engine == "meta" else "will"
    assert rig.states([eid])[eid]["consumers"].get(key) in {"processed", "included_in_input", "eligible"}
    assert rig.states([eid])[eid]["derived_refs"].get(key) is None
    assert rig.db.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
    assert rig.db.conn.execute("SELECT COUNT(*) FROM interiority_loop_feed_state").fetchone()[0] == 0


@pytest.mark.parametrize("table,key", [("agent_meta_consciousness", "meta_consciousness"),
                                       ("agent_will_states", "will")])
def test_link_failure_rolls_the_artifact_back_and_a_retry_links_once(rig, table, key):
    eid = rig.experience()
    ensure_schema(rig.db)  # the ledger table is created lazily; triggers need it
    rig.db.conn.execute(
        "CREATE TRIGGER refuse_link BEFORE UPDATE ON interiority_assimilation_events "
        f"WHEN NEW.state='derived_linked' AND NEW.consumer='{key}' "
        "BEGIN SELECT RAISE(ABORT, 'synthetic link failure'); END")
    rig.db.conn.execute(
        "CREATE TRIGGER refuse_link_insert BEFORE INSERT ON interiority_assimilation_events "
        f"WHEN NEW.state='derived_linked' AND NEW.consumer='{key}' "
        "BEGIN SELECT RAISE(ABORT, 'synthetic link failure'); END")
    rig.db.conn.commit()
    try:
        rig.run([eid])
    except sqlite3.DatabaseError:
        pass
    # No derived text exists without the link that lets a retraction withhold it.
    assert rig.db.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
    entry = rig.states([eid])[eid]
    assert entry["consumers"].get(key) != "derived_linked" and entry["derived_refs"].get(key) is None
    assert rig.db.conn.execute("SELECT COUNT(*) FROM interiority_loop_feed_state").fetchone()[0] == 0
    assert _counts(rig)["derived_linked"] == 0

    rig.db.conn.execute("DROP TRIGGER refuse_link")
    rig.db.conn.execute("DROP TRIGGER refuse_link_insert")
    rig.db.conn.commit()
    rig.run([eid], cycle="c2")
    assert rig.db.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 1
    assert rig.states([eid])[eid]["consumers"][key] == "derived_linked"
    assert _counts(rig)["derived_linked"] == 1


def test_link_is_atomic_with_the_artifact_insert(rig):
    """The artifact and its link exist together or not at all (no window)."""
    eid = rig.experience()
    reading, _ = rig.run([eid])
    row = rig.db.conn.execute(
        "SELECT derived_ref FROM interiority_assimilation_events "
        "WHERE experience_id=? AND consumer='meta_consciousness'", (eid,)).fetchone()
    assert row["derived_ref"] == f"meta_consciousness#{reading['id']}"


@pytest.mark.parametrize("scenario", ["other_relation", "other_participant", "other_instance"])
def test_another_relations_experience_never_advances_or_is_counted(rig, scenario):
    mine = rig.experience(key="mine", content="MINE_CONTENT")
    if scenario == "other_relation":
        other_rel = _register(rig.db, "other", instance=INSTANCE)
        foreign = _experience(rig.db, instance=INSTANCE, user="other", relation=other_rel,
                              key="foreign", content=SECRET)
    elif scenario == "other_participant":
        foreign = _experience(rig.db, instance=INSTANCE, user="other", relation=rig.relation,
                              key="foreign", content=SECRET)
    else:
        rel2 = _register(rig.db, "admin", instance="jung_other")
        foreign = _experience(rig.db, instance="jung_other", user="admin", relation=rel2,
                              key="foreign", content=SECRET)
    rig.run([mine, foreign])
    assert SECRET not in rig.all_prompts()
    assert rig.states([foreign])[foreign]["consumers"] == {}
    assert rig.states([foreign])[foreign]["state"] == "admitted"
    assert rig.db.conn.execute(
        "SELECT COUNT(*) FROM interiority_assimilation_events WHERE experience_id=?",
        (foreign,)).fetchone()[0] == 0
    assert rig.db.conn.execute(
        "SELECT COUNT(*) FROM interiority_loop_feed_state WHERE experience_id=?",
        (foreign,)).fetchone()[0] == 0
    counts = _counts(rig)
    assert counts["total"] == 1 and counts["derived_linked"] == 1  # only mine, nothing foreign


def test_reconciled_counts_refuse_an_unverified_or_foreign_scope(rig):
    rig.experience()
    other_rel = _register(rig.db, "other", instance=INSTANCE)
    assert _counts(rig, relation="") is None
    assert _counts(rig, relation="rel-does-not-exist") is None
    assert _counts(rig, relation=other_rel) is None  # a Relation that is not the participant's
    foreign = _counts(rig, user="other", relation=other_rel)
    assert foreign is not None and foreign["total"] == 0  # no leak across Relations
    assert asm.reconciliation_metrics(None) == {}


def test_legacy_marker_is_legacy_unverified_and_never_counted_as_processed(rig):
    legacy = rig.experience(key="legacy", content="LEGACY_CONTENT")
    fresh = rig.experience(key="fresh")
    rig.db.conn.execute("DROP TABLE IF EXISTS interiority_loop_feed_state")
    rig.db.conn.execute("""CREATE TABLE interiority_loop_feed_state (
        experience_id INTEGER PRIMARY KEY, agent_instance TEXT NOT NULL,
        consumed_at DATETIME NOT NULL)""")
    rig.db.conn.execute("INSERT INTO interiority_loop_feed_state VALUES (?,?,?)",
                        (legacy, INSTANCE, "2026-01-01T00:00:00+00:00"))
    rig.db.conn.commit()
    ensure_schema(rig.db)
    rig.run([legacy, fresh])
    counts = _counts(rig)
    assert counts["legacy_unverified"] == 1 and counts["derived_linked"] == 1 and counts["total"] == 2
    assert "LEGACY_CONTENT" not in rig.all_prompts()


def test_reconciliation_metrics_are_flat_integers_without_text(rig):
    eid = rig.experience()
    rig.run([eid])
    metrics = asm.reconciliation_metrics(_counts(rig))
    assert metrics["mcp_experiences_derived_linked"] == 1 and metrics["mcp_experiences_total"] == 1
    assert all(isinstance(v, int) for v in metrics.values())
    assert SECRET not in json.dumps(metrics)


def test_cycle_fed_experiences_counts_ids_only_for_the_given_cycle(rig):
    eid = rig.experience()
    rig.run([eid], cycle="cycle-a")
    assert asm.cycle_fed_experiences(rig.db, agent_instance=INSTANCE, cycle_id="cycle-a") == 1
    assert asm.cycle_fed_experiences(rig.db, agent_instance=INSTANCE, cycle_id="cycle-b") == 0
    assert asm.cycle_fed_experiences(rig.db, agent_instance="jung_other", cycle_id="cycle-a") == 0
    assert asm.cycle_fed_experiences(rig.db, agent_instance=INSTANCE, cycle_id=None) == 0
