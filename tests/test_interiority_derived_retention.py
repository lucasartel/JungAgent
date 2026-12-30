"""Corte 0: derived text of an admitted experience obeys erase and retraction.

Offline, synthetic, $0. REAL meta and will engines run with a fake LLM that
ECHOES a marker into its answer (the derived text). The marker differs from
the experience content so a hit proves the DERIVED text, not the source.
"""
import json
import socket
import sys

import pytest

import will_engine as will_module
from core.db.derived_correction_records import create_correction
from core.db.erase import erase_relation, verify_relation_erase
from engines import interiority_assimilation as asm
from tests.test_interiority_assimilation import (
    INSTANCE, META_OK, WILL_OK, Rig,
)
from tests.test_circadian_interiority_bridge import _identity_manager, _phase_result

RAW = "RAW_EXPERIENCE_CONTENT_QQ"
ECHO = "DERIVED_ECHO_MARKER_ZZ"
META_ECHO = json.dumps({
    "dominant_form": f"forma {ECHO}", "emergent_shift": f"desloca {ECHO}",
    "integration_note": f"nota {ECHO}", "blind_spot": f"cego {ECHO}",
    "internal_questions": [f"pergunta {ECHO}"],
})
WILL_ECHO = json.dumps({
    "saber_score": 0.5, "relacionar_score": 0.3, "expressar_score": 0.2,
    "dominant_will": "saber", "secondary_will": "relacionar",
    "constrained_will": "expressar", "will_conflict": f"conflito {ECHO}",
    "daily_text": f"texto {ECHO}", "attention_bias_note": f"vies {ECHO}",
})


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def _blocked(*_a, **_k):
        raise AssertionError("network is forbidden in offline tests")
    monkeypatch.setattr(socket.socket, "connect", _blocked)


@pytest.fixture
def rig(tmp_path, monkeypatch):
    return Rig(tmp_path, monkeypatch)


def _echo_cycle(rig):
    """Cycle c1: the engines echo the marker and the experience is derived_linked."""
    rig.replies = {"meta": META_ECHO, "will": WILL_ECHO}
    eid = rig.experience(content=RAW)
    reading, will = rig.run([eid], cycle="c1")
    entry = rig.states([eid])[eid]
    assert entry["state"] == "derived_linked"
    # Later cycles answer cleanly: any marker in their prompts comes from the
    # stored derived rows, never from a fresh echo.
    rig.replies = {"meta": META_OK, "will": WILL_OK}
    return eid, reading, will


def _marker_cells(db, marker):
    hits = {}
    for table in ("agent_meta_consciousness", "agent_will_states"):
        for row in db.conn.execute(f"SELECT * FROM {table}"):
            for key in row.keys():
                if marker in str(row[key] or ""):
                    hits.setdefault(table, set()).add(key)
    return hits


def test_meta_reading_is_stamped_with_the_relation_and_covered_by_inventory(rig):
    _, reading, will = _echo_cycle(rig)
    stamped = rig.db.conn.execute(
        "SELECT relation_id FROM agent_meta_consciousness WHERE id=?", (reading["id"],)
    ).fetchone()
    assert stamped["relation_id"] == rig.relation
    assert rig.db.conn.execute(
        "SELECT relation_id FROM agent_will_states WHERE id=?", (will["id"],)
    ).fetchone()["relation_id"] == rig.relation
    remaining = verify_relation_erase(rig.db.conn, rig.relation)
    assert "agent_meta_consciousness" in remaining and "agent_will_states" in remaining


def test_erase_relation_removes_derived_text_and_verify_reports_clean(rig):
    _echo_cycle(rig)
    before = _marker_cells(rig.db, ECHO)
    assert before["agent_meta_consciousness"] and before["agent_will_states"]

    erase_relation(rig.db.conn, rig.relation)

    assert _marker_cells(rig.db, ECHO) == {}
    assert verify_relation_erase(rig.db.conn, rig.relation) == {}


def test_erase_does_not_touch_another_relation_reading(rig):
    from tests.m2_transport_identity_support import _register

    other = _register(rig.db, "other", instance=INSTANCE)
    rig.db.conn.execute(
        "INSERT INTO agent_meta_consciousness (user_id, agent_instance, cycle_id, "
        "integration_note, relation_id) VALUES ('other', ?, 'cx', 'OTHER_REL_NOTE', ?)",
        (INSTANCE, other),
    )
    rig.db.conn.commit()
    _echo_cycle(rig)
    erase_relation(rig.db.conn, rig.relation)
    kept = rig.db.conn.execute(
        "SELECT integration_note FROM agent_meta_consciousness WHERE relation_id=?", (other,)
    ).fetchone()
    assert kept["integration_note"] == "OTHER_REL_NOTE"


@pytest.mark.parametrize("action", ["none", "correction", "retraction"])
def test_blocked_experience_derived_text_is_not_resent_to_prompts(rig, action):
    eid, _, _ = _echo_cycle(rig)
    if action != "none":
        create_correction(
            rig.db, agent_instance=INSTANCE, origin_relation_id=rig.relation,
            user_id="admin", idempotency_key=f"k-{action}", action=action,
            target_kind="experience", target_id=eid, reason="synthetic",
            source_refs=["conversation#1"])

    # Will alone: a fresh meta reading would replace the stored one before the
    # will engine reads it, hiding the path under test.
    rig.will.refresh_cycle_state("admin", "c2", source_phase="identity", current_state={})
    will_prompt = rig.prompts["will"][-1]
    if action == "none":
        # Control: the stored derived meta text really does re-enter the prompt.
        assert ECHO in will_prompt
    else:
        assert ECHO not in will_prompt and RAW not in will_prompt
    rig.meta.generate_cycle_reading("admin", "c2", {})
    meta_prompt = rig.prompts["meta"][-1]
    if action != "none":
        assert ECHO not in meta_prompt and RAW not in meta_prompt


@pytest.mark.parametrize("action", ["correction", "retraction"])
def test_blocked_derived_rows_are_not_served_by_the_readers(rig, action):
    from agent_identity_context_builder import AgentIdentityContextBuilder

    eid, _, _ = _echo_cycle(rig)
    builder = AgentIdentityContextBuilder(rig.db, agent_instance=INSTANCE)
    cursor = rig.db.conn.cursor()
    assert builder._get_latest_meta_consciousness(cursor, "admin")["integration_note"].endswith(ECHO)
    assert rig.meta.get_latest_reading("admin") is not None

    create_correction(
        rig.db, agent_instance=INSTANCE, origin_relation_id=rig.relation,
        user_id="admin", idempotency_key="k", action=action,
        target_kind="experience", target_id=eid, reason="synthetic",
        source_refs=["conversation#1"])

    assert builder._get_latest_meta_consciousness(cursor, "admin") is None
    assert rig.meta.get_latest_reading("admin") is None
    assert rig.will._latest_meta_consciousness("admin", agent_instance=INSTANCE) is None
    served = will_module.load_latest_will_state(
        rig.db, "admin", relation_id=rig.relation, agent_instance=INSTANCE)
    assert ECHO not in json.dumps(served or {}, default=str)
    assert builder._get_latest_will_signal(cursor, "admin") is None


def _correct(rig, eid, action):
    create_correction(
        rig.db, agent_instance=INSTANCE, origin_relation_id=rig.relation,
        user_id="admin", idempotency_key=f"k-{action}", action=action,
        target_kind="experience", target_id=eid, reason="synthetic",
        source_refs=["conversation#1"])


def _engine_will_texts(rig, monkeypatch):
    from core.engine import JungianEngine

    engine = object.__new__(JungianEngine)
    engine.db = rig.db
    monkeypatch.setattr(JungianEngine, "_get_admin_user_id", lambda self: "admin")
    return json.dumps(engine._fetch_recent_will_states("admin", relation_id=rig.relation))


def _diary_texts(rig, tmp_path):
    from agent_diary import AgentDiaryWriter

    diary = AgentDiaryWriter(rig.db, tmp_path, user_id="admin", agent_instance=INSTANCE)
    return (
        json.dumps(diary._fetch_will_states("c1"), default=str),
        json.dumps(diary._fetch_meta_states("c1"), default=str),
    )


def _integrative_will_text(rig):
    from engines.integrative_self import IntegrativeSelfModel

    # The rig keeps a stub rumination table the model does not need here.
    rig.db.conn.execute("DROP TABLE IF EXISTS rumination_insights")
    model = IntegrativeSelfModel(rig.db, agent_instance=INSTANCE)
    parts = model._latest_components(user_id="admin", relation_id=rig.relation)
    return json.dumps([c for c in parts if c and c.get("key") == "will"], default=str)


@pytest.mark.parametrize("action", ["none", "correction", "retraction"])
def test_conversation_diary_and_integrative_readers_withhold_blocked_derived_text(
    rig, tmp_path, monkeypatch, action
):
    eid, _, _ = _echo_cycle(rig)
    if action != "none":
        _correct(rig, eid, action)

    engine_text = _engine_will_texts(rig, monkeypatch)
    diary_will, diary_meta = _diary_texts(rig, tmp_path)
    integrative = _integrative_will_text(rig)

    if action == "none":
        # Control: an unblocked derived row is served by every reader.
        assert ECHO in engine_text
        assert ECHO in diary_will and ECHO in diary_meta
        assert ECHO in integrative
    else:
        for served in (engine_text, diary_will, diary_meta, integrative):
            assert ECHO not in served and RAW not in served
        assert diary_will == "[]" and diary_meta == "[]"
        assert integrative == "[]" and engine_text == "[]"


def test_withholding_ignores_other_instances_and_unrelated_experiences(rig):
    from engines.interiority_derived_guard import DERIVED_META, withheld_derived_ids

    eid, _, _ = _echo_cycle(rig)
    other = rig.experience(key="other", content="UNRELATED")
    create_correction(
        rig.db, agent_instance=INSTANCE, origin_relation_id=rig.relation,
        user_id="admin", idempotency_key="k", action="retraction",
        target_kind="experience", target_id=other, reason="synthetic",
        source_refs=["conversation#1"])
    # The retracted experience was never derived: nothing is withheld, and the
    # derived rows of the untouched experience keep being served.
    assert withheld_derived_ids(rig.db, agent_instance=INSTANCE, kind=DERIVED_META) == set()
    assert withheld_derived_ids(rig.db, agent_instance="jung_other", kind=DERIVED_META) == set()
    assert rig.meta.get_latest_reading("admin") is not None


def test_guard_is_inert_on_databases_without_the_circuit_tables():
    import sqlite3

    from engines.interiority_derived_guard import (
        DERIVED_META, exclusion_clause, withheld_derived_ids,
    )

    conn = sqlite3.connect(":memory:")
    assert withheld_derived_ids(conn, agent_instance=INSTANCE, kind=DERIVED_META) == set()
    assert exclusion_clause(conn, agent_instance=INSTANCE, kind=DERIVED_META) == ("", [])


class _EchoBuilder:
    """Stands in for the real builder, which reads the latest derived rows."""

    db = None

    def __init__(self, *_a, **_k):
        pass

    def build_current_mind_state(self, **_kwargs):
        meta = self.db.conn.execute(
            "SELECT integration_note FROM agent_meta_consciousness ORDER BY id DESC LIMIT 1"
        ).fetchone()
        will = self.db.conn.execute(
            "SELECT will_conflict FROM agent_will_states ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return {
            "current_phase": "synthetic", "knowledge_gaps": ["safe_gap"],
            "meta_consciousness_note": meta["integration_note"] if meta else None,
            "will_conflict": will["will_conflict"] if will else None,
            "response_bias": f"vies {ECHO}" if meta else None,
        }


def _persist(manager, result, suffix="1"):
    full = {
        **result, "trigger_name": "t", "trigger_source": "s", "completed_at": result["started_at"],
        "duration_ms": 1, "input_summary": "", "source_refs": None,
    }
    manager._save_phase_result(full, register_post_commit=False)
    return manager.db.conn


def _persisted_text(conn):
    chunks = []
    for table in ("consciousness_loop_phase_results", "consciousness_loop_artifacts"):
        for row in conn.execute(f"SELECT * FROM {table}"):
            chunks.extend(str(row[key] or "") for key in row.keys())
    return "\n".join(chunks)


def test_identity_phase_persists_references_only_when_experiences_were_fed(rig, monkeypatch):
    rig.replies = {"meta": META_ECHO, "will": WILL_ECHO}
    rig.experience(content=RAW)
    manager = _identity_manager(rig.db, monkeypatch, real_engines=True)
    _EchoBuilder.db = rig.db
    sys.modules["agent_identity_context_builder"].AgentIdentityContextBuilder = _EchoBuilder

    result = manager._run_identity_phase(_phase_result("loop-1"))
    conn = _persist(manager, result)

    assert RAW in rig.prompts["meta"][0] and RAW in rig.prompts["will"][0]  # engines really ran
    stored = _persisted_text(conn)
    assert ECHO not in stored and RAW not in stored
    assert ECHO not in result["output_summary"]
    raw = result["raw_result"]
    assert raw["meta_consciousness"]["redacted"] == "interiority_derived"
    assert raw["meta_consciousness"]["id"] and raw["will_state"]["id"]
    assert raw["current_mind_state"]["knowledge_gaps"] == ["safe_gap"]
    assert "meta_consciousness_note" not in raw["current_mind_state"]
    # The derived rows themselves stay reachable by the erase.
    erase_relation(conn, rig.relation)
    assert verify_relation_erase(conn, rig.relation) == {}
    assert _marker_cells(rig.db, ECHO) == {}


def test_identity_phase_without_experiences_keeps_the_existing_summaries(rig, monkeypatch):
    rig.replies = {"meta": META_ECHO, "will": WILL_ECHO}
    manager = _identity_manager(rig.db, monkeypatch, real_engines=True)
    _EchoBuilder.db = rig.db
    sys.modules["agent_identity_context_builder"].AgentIdentityContextBuilder = _EchoBuilder

    result = manager._run_identity_phase(_phase_result("loop-2"))

    assert ECHO in result["output_summary"]
    assert ECHO in result["raw_result"]["meta_consciousness"]["integration_note"]
    assert asm.IDS_KEY not in result["raw_result"]["current_mind_state"]
