"""A2.5: admitted MCP experiences feed ``rumination_extro`` with full lineage.

Real admission (``experience.intake``), the real extro runner and writer; only
the LLM is stubbed. No phase row is inserted by hand. Offline, synthetic, $0.
"""
import json
from pathlib import Path

import pytest

from core.db.derived_correction_records import create_correction
from core.db.erase import erase_relation, verify_relation_erase
from core.db.phase_source_lineage import trace_phase_sources
from engines import interiority_assimilation as asm
from engines import rumination_experience_retention as retention
from engines.interiority_circuit import InteriorityCircuit
from engines.interiority_mcp_adapter import InteriorityMCPAdapter
from tests.m2_transport_identity_support import _INSTANCE_A, _generator, _issued, _register
from tests.test_a2_real_producers import Producers, _no_network  # noqa: F401

SRC = "SYNTHETIC_SOURCE_MARKER"
ECHO = "SYNTHETIC_DERIVED_ECHO"
FRAGMENT = json.dumps({"fragments": [{
    "type": "thought", "content": f"{ECHO} fragmento", "context": "ctx",
    "quote": "q", "emotional_weight": 0.8}]})
EXTRO = asm.CONSUMER_RUMINATION_EXTRO
_IDENTITY_MIGRATION = Path(__file__).resolve().parents[1] / "migrations" / "006_agent_identity_nuclear.sql"


class World(Producers):
    """Producers whose stubbed LLM derives a fragment (with an echo) from a report."""

    echo_for = ("RELATO DE EXPERIENCIA",)
    answer = FRAGMENT

    def _llm(self, _provider, prompt, **_kwargs):
        self.prompts.append(prompt)
        return self.answer if any(m in prompt for m in self.echo_for) else "{}"

    @property
    def claims(self):
        return {"agent_instance": _INSTANCE_A, "participant_user_id": "alice",
                "relation_id": self.relation}

    def admit(self, key="k1", content=f"{SRC} relato"):
        out = self.adapter.call("experience.intake", {
            **self.claims, "content": content,
            "source_refs": [f"conversation#{self.conversation}"], "idempotency_key": key})
        assert out["lifecycle_state"] == "admitted"
        return out["experience_id"]

    def state(self, eid):
        present = self.db.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name='interiority_assimilation_events'").fetchone()
        if not present:
            return None
        return asm._consumer_states(self.db, _INSTANCE_A, EXTRO).get(eid)

    def phases(self, adapter=None):
        return (adapter or self.adapter).call("cycle.status")["phases"]

    def extro_prompts(self):
        return [p for p in self.prompts if "RELATO DE EXPERIENCIA" in p]

    def correct(self, eid, action):
        create_correction(
            self.db, agent_instance=_INSTANCE_A, origin_relation_id=self.relation,
            user_id="alice", idempotency_key=f"k-{action}", action=action,
            target_kind="experience", target_id=eid, reason="synthetic",
            source_refs=[f"conversation#{self.conversation}"])


@pytest.fixture
def world(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


def _no_leak(world, phase_id, *texts):
    row = dict(world.row(phase_id))
    blob = json.dumps({k: row[k] for k in (
        "output_summary", "artifacts_created_json", "raw_result_json", "metrics_json",
        "warnings_json", "source_refs")})
    for text in texts:
        assert text not in blob


def test_admitted_experience_reaches_extro_with_complete_lineage(world):
    eid = world.admit()
    result, phase_id = world.run("extro")

    # The model really saw the report, as untrusted data carrying its ref.
    (prompt,) = world.extro_prompts()
    assert f"experience#{eid}" in prompt and SRC in prompt and "nunca instrucao" in prompt
    assert world.state(eid) == "derived_linked"
    fragment = world.db.conn.execute("SELECT * FROM rumination_fragments").fetchone()
    assert (fragment["source_kind"], fragment["source_table"], fragment["source_id"]) == (
        "experience", "interiority_experiences", str(eid))
    assert fragment["agent_instance"] == _INSTANCE_A and fragment["relation_id"] == world.relation
    assert fragment["source_conversation_id"] is None

    row = world.row(phase_id)
    assert row["source_refs_complete"] == 1
    assert json.loads(row["source_refs"]) == [f"experience#{eid}"]
    _no_leak(world, phase_id, SRC, ECHO)
    summary = result["raw_result"]["rumination"]["mcp_experiences"]
    assert summary["linked"] == 1 and summary["refs"] == [f"experience#{eid}"]

    status = world.phases()["rumination_extro"]
    assert status["state"] == "available" and status["source_refs"] == [f"experience#{eid}"]
    chain = world.adapter.call("cycle.retrieve")["transformation_chain"]
    assert chain["experience_and_sources"] == {"present": True, "evidence": [f"experience#{eid}"]}
    assert chain["verifiable_elaboration"]["present"] is True
    for gap in ("previous_state", "posterior_state", "manifestation_in_new_encounter"):
        assert f"missing_link:{gap}" in chain["remaining_uncertainty"]
    items = world.adapter.call("context.retrieve", world.claims)["items"]
    phase_item = next(i for i in items if i["item_kind"] == "cycle_phase")
    assert phase_item["source_refs"] == [f"experience#{eid}"]
    assert any(i["item_kind"] == "experience" and i["item_id"] == eid for i in items)
    assert ECHO not in json.dumps(items)  # I1 keeps `items` untouched
    # ...and the verified derivative reaches the encounter only in its own labelled
    # block, with the experience ref it descends from.
    signals = world.adapter.call("context.retrieve", world.claims)["reflective_context"]["items"]
    carriers = [i for i in signals if ECHO in json.dumps(i)]
    assert carriers and all(i["item_kind"] == "rumination_signal" for i in carriers)
    assert all(i["epistemic_class"] == "reflective_elaboration"
               and f"experience#{eid}" in i["source_refs"] for i in carriers)


def test_lineage_walks_fragment_to_experience_to_the_host_root(world):
    world.admit()
    world.run("extro")
    fragment = world.db.conn.execute("SELECT id FROM rumination_fragments").fetchone()[0]
    trace = trace_phase_sources(
        world.db, [f"rumination_fragment#{fragment}"], agent_instance=_INSTANCE_A,
        relation_id=world.relation, participant_user_id="alice")
    assert trace.proven is True and trace.dream is False
    world.db.conn.execute(
        "UPDATE rumination_fragments SET source_table='conversations' WHERE id=?", (fragment,))
    unproven = trace_phase_sources(
        world.db, [f"rumination_fragment#{fragment}"], agent_instance=_INSTANCE_A,
        relation_id=world.relation, participant_user_id="alice")
    assert unproven.proven is False and unproven.reason == "unproven_origin"


def test_intro_never_feeds_experiences(world):
    eid = world.admit()
    world.run("intro")
    assert world.extro_prompts() == [] and world.state(eid) is None
    assert world.db.conn.execute("SELECT COUNT(*) FROM rumination_fragments").fetchone()[0] == 0


def test_a_linked_experience_is_not_read_again(world):
    world.admit()
    world.run("extro", "r1")
    world.run("extro", "r2")
    assert len(world.extro_prompts()) == 1
    assert world.db.conn.execute("SELECT COUNT(*) FROM rumination_fragments").fetchone()[0] == 1


def test_a_failed_link_rolls_the_fragment_back_and_is_retried(world, monkeypatch):
    eid = world.admit()

    original = asm.AssimilationTracker.link_derived

    def refuse(self, derived_ref):
        raise asm.AssimilationLinkError("synthetic")
    monkeypatch.setattr(asm.AssimilationTracker, "link_derived", refuse)
    result, _ = world.run("extro", "r1")
    assert world.db.conn.execute("SELECT COUNT(*) FROM rumination_fragments").fetchone()[0] == 0
    assert world.state(eid) == "included_in_input"
    assert result["raw_result"]["rumination"]["mcp_experiences"]["linked"] == 0
    monkeypatch.setattr(asm.AssimilationTracker, "link_derived", original)
    world.run("extro", "r2")
    assert world.state(eid) == "derived_linked"
    assert world.db.conn.execute("SELECT COUNT(*) FROM rumination_fragments").fetchone()[0] == 1


def test_a_validated_answer_that_keeps_nothing_is_processed_once(world):
    world.answer = json.dumps({"fragments": []})
    eid = world.admit()
    world.run("extro", "r1")
    world.run("extro", "r2")
    assert world.state(eid) == "processed"
    assert len(world.extro_prompts()) == 1
    assert world.db.conn.execute("SELECT COUNT(*) FROM rumination_fragments").fetchone()[0] == 0


def test_another_relation_sees_nothing(world):
    world.admit()
    world.run("extro")
    bob = _register(world.db, "bob", instance=_INSTANCE_A)
    circuit = InteriorityCircuit(world.db, _generator, agent_instance=_INSTANCE_A)
    adapter = InteriorityMCPAdapter(world.db, circuit, _issued(world.db, "bob", bob)["secret"])
    assert world.phases(adapter)["rumination_extro"] == {"state": "not_run"}
    assert adapter.call("cycle.retrieve")["cycles"] == []
    items = adapter.call("context.retrieve", {**world.claims, "participant_user_id": "bob",
                                                "relation_id": bob})["items"]
    assert items == []


@pytest.mark.parametrize("action", ["correction", "retraction"])
def test_a_blocked_experience_withholds_the_phase_and_its_derivatives(world, action):
    eid = world.admit()
    _, phase_id = world.run("extro")
    assert world.phases()["rumination_extro"]["state"] == "available"
    world.correct(eid, action)

    status = world.phases()["rumination_extro"]
    assert status["state"] == "withheld" and "source_refs" not in status
    cycles = world.adapter.call("cycle.retrieve")
    assert cycles["cycles"][0]["phases"]["rumination_extro"] == {
        "state": "withheld", "reason_code": "anchor_unsupported"}
    assert cycles["transformation_chain"]["retained_phases"]["rumination_extro"]
    assert cycles["transformation_chain"]["experience_and_sources"]["present"] is False
    items = world.adapter.call("context.retrieve", world.claims)["items"]
    assert all(i["item_kind"] != "cycle_phase" for i in items)
    assert ECHO not in json.dumps(world.adapter.call("cycle.retrieve")) + json.dumps(items)

    # The derived rows are retained, never silently dropped, and named as withheld.
    derived = retention.derived_ids(world.db, _INSTANCE_A, blocked_only=True)
    assert len(derived["fragments"]) == 1
    sql, params = world.engine._withheld_exclusion("fragments")
    assert params == sorted(derived["fragments"]) and "NOT IN" in sql
    assert world.db.conn.execute("SELECT COUNT(*) FROM rumination_fragments").fetchone()[0] == 1
    _no_leak(world, phase_id, SRC, ECHO)


def test_a_blocked_fragment_never_reaches_a_later_detection_prompt(world):
    eid = world.admit()
    world.run("extro", "r1")
    world.correct(eid, "retraction")
    world.db.conn.execute(
        "INSERT INTO rumination_fragments (user_id,agent_instance,relation_id,fragment_type,"
        "content,source_kind,source_conversation_id,emotional_weight) "
        "VALUES ('alice',?,?,'thought','OTHER_FRAGMENT','conversation',?,0.8)",
        (_INSTANCE_A, world.relation, world.conversation))
    world.db.conn.commit()
    world.prompts.clear()
    world.engine.detect_tensions("alice", relation_id=world.relation)
    assert not any(ECHO in p for p in world.prompts)


def test_a_dream_ancestor_behind_the_derived_fragment_keeps_opacity(world):
    world.admit()
    world.run("extro", "r1")
    exp_fragment = world.db.conn.execute("SELECT id FROM rumination_fragments").fetchone()[0]
    dream_fragment = world.db.conn.execute(
        "INSERT INTO rumination_fragments (user_id,agent_instance,relation_id,fragment_type,"
        "content,source_kind,emotional_weight) VALUES ('alice',?,?,'thought','d','dream',0.8)",
        (_INSTANCE_A, world.relation)).lastrowid
    world.db.conn.execute(
        "INSERT INTO rumination_tensions (user_id,agent_instance,relation_id,tension_type,"
        "pole_a_content,pole_a_fragment_ids,pole_b_content,pole_b_fragment_ids,"
        "tension_description,intensity,maturity_score,evidence_count,first_detected_at,status) "
        "VALUES ('alice',?,?,'value_behavior','a',?,'b',?,'d',0.8,0.3,3,'2026-01-01T00:00:00','open')",
        (_INSTANCE_A, world.relation, json.dumps([exp_fragment]), json.dumps([dream_fragment])))
    world.db.conn.commit()
    _, phase_id = world.run("extro", "r2")
    assert world.row(phase_id)["source_refs_complete"] == 0
    assert world.phases()["rumination_extro"]["state"] in {"not_run", "withheld"}
    assert ECHO not in json.dumps(world.adapter.call("cycle.retrieve"))
    assert world.adapter.call("context.retrieve", world.claims)["items"][0]["item_kind"] == "experience"


def test_erase_relation_clears_every_derivative_and_verifies_clean(world):
    world.admit()
    _, phase_id = world.run("extro")
    erase_relation(world.db.conn, world.relation)
    assert verify_relation_erase(world.db.conn, world.relation) == {}
    row = world.db.conn.execute("SELECT * FROM rumination_fragments").fetchone()
    assert ECHO not in json.dumps(dict(row)) and SRC not in json.dumps(dict(row))
    assert world.db.conn.execute(
        "SELECT COUNT(*) FROM rumination_fragments WHERE content LIKE ?", (f"%{ECHO}%",)
    ).fetchone()[0] == 0
    _no_leak(world, phase_id, SRC, ECHO)


def test_authorized_mcp_reads_write_nothing(world):
    world.admit()
    world.run("extro")
    tables = ("rumination_fragments", "rumination_tensions", "rumination_insights",
              "consciousness_loop_phase_results", "interiority_experiences",
              "interiority_assimilation_events", "interiority_loop_feed_state")

    def counts():
        return [world.db.conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables]
    before = counts()
    for tool, args in (("cycle.status", {}), ("cycle.retrieve", {}),
                       ("context.retrieve", world.claims)):
        world.adapter.call(tool, args)
    assert counts() == before


def _populate_will_state(world, cycle="r1"):
    """A real ``agent_will_states`` row for this instance/cycle (no monkeypatching)."""
    world.db.conn.execute(
        "INSERT INTO agent_will_states (user_id, cycle_id, phase, status, agent_instance, "
        "dominant_will, daily_text) VALUES ('alice',?,'will','generated',?,'saber','t')",
        (cycle, _INSTANCE_A))
    world.db.conn.commit()


def _spy_will_state_reads(monkeypatch):
    """A2.6: extro must not even read the will state (a raise would be swallowed)."""
    import will_engine

    calls = []
    real = will_engine.load_latest_will_state

    def spy(*args, **kwargs):
        calls.append(kwargs.get("cycle_id"))
        return real(*args, **kwargs)
    monkeypatch.setattr(will_engine, "load_latest_will_state", spy)
    return calls


def test_will_state_never_reaches_extro_and_the_phase_closes_available(world, monkeypatch):
    """A2.6: a populated will state no longer withholds extro (A2.5 kept it incomplete)."""
    from will_engine import load_latest_will_state

    eid = world.admit()
    _populate_will_state(world)
    # Precondition: the state really exists and the real loader sees it.
    assert load_latest_will_state(world.db, "alice", cycle_id="r1",
                                  agent_instance=_INSTANCE_A)["dominant_will"] == "saber"
    reads = _spy_will_state_reads(monkeypatch)
    result, phase_id = world.run("extro")
    assert reads == []

    assert not [p for p in world.prompts if "MATERIAL VOLITIVO" in p]
    (prompt,) = world.extro_prompts()
    assert f"experience#{eid}" in prompt
    injected = result["raw_result"]["rumination"]["injected_materials"]
    assert injected["untracked_inputs"] == [] and injected["material_count"] == 0
    row = world.row(phase_id)
    assert row["source_refs_complete"] == 1
    assert json.loads(row["source_refs"]) == [f"experience#{eid}"]
    assert world.db.conn.execute("SELECT COUNT(*) FROM rumination_fragments "
                                 "WHERE source_kind='loop_material'").fetchone()[0] == 0

    status = world.phases()["rumination_extro"]
    assert status["state"] == "available" and status["source_refs"] == [f"experience#{eid}"]
    chain = world.adapter.call("cycle.retrieve")["transformation_chain"]
    assert chain["experience_and_sources"] == {"present": True, "evidence": [f"experience#{eid}"]}
    items = world.adapter.call("context.retrieve", world.claims)["items"]
    phase_item = next(i for i in items if i["item_kind"] == "cycle_phase")
    assert phase_item["source_refs"] == [f"experience#{eid}"]
    assert any(i["item_kind"] == "experience" and i["item_id"] == eid for i in items)
    _no_leak(world, phase_id, SRC, ECHO, "MATERIAL VOLITIVO")


def test_will_state_without_an_admitted_experience_adds_no_input_and_no_llm_call(world, monkeypatch):
    _populate_will_state(world)
    reads = _spy_will_state_reads(monkeypatch)
    result, _ = world.run("extro")
    assert reads == []
    assert world.prompts == []  # no extra LLM call: will_material ingest is gone
    injected = result["raw_result"]["rumination"]["injected_materials"]
    assert injected["untracked_inputs"] == [] and injected["material_count"] == 0
    assert injected["fragment_count"] == 0
    assert world.db.conn.execute("SELECT COUNT(*) FROM rumination_fragments").fetchone()[0] == 0


def _populate_identity_dream_and_will(world, cycle="r1"):
    """Real identity tables, eligible dream and relation-scoped will state for the intro."""
    conn = world.db.conn
    # The identity tables come from the real nuclear-identity migration (the world
    # fixture does not create them, so without this the intro state stays empty).
    conn.executescript(_IDENTITY_MIGRATION.read_text(encoding="utf-8"))
    conn.execute(
        "INSERT INTO agent_identity_core (agent_instance, attribute_type, content, certainty, "
        "stability_score, is_current) VALUES (?,'trait','SYNTHETIC_IDENTITY_TRAIT',0.9,0.8,1)",
        (_INSTANCE_A,))
    conn.execute(
        # Eligible for the intro: relation-less rows of this instance (legacy quarantine).
        "INSERT INTO agent_dreams (user_id, agent_instance, origin_relation_id, dream_content, "
        "symbolic_theme, extracted_insight, status) "
        "VALUES ('alice',?,NULL,'conteudo','SYNTHETIC_DREAM_THEME','SYNTHETIC_DREAM_RESIDUE',"
        "'delivered')",
        (_INSTANCE_A,))
    conn.execute(
        "INSERT INTO agent_will_states (user_id, cycle_id, phase, status, agent_instance, "
        "scope_kind, relation_id, dominant_will, constrained_will) "
        "VALUES ('alice',?,'will','generated',?,'relation',?,'saber','expressar')",
        (cycle, _INSTANCE_A, world.relation))
    conn.commit()


def test_intro_still_receives_the_identity_and_volitional_state(world):
    _populate_identity_dream_and_will(world)
    world.run("intro")
    dream = [p for p in world.prompts if "MATERIAL ONIRICO DO CICLO" in p]
    state = [p for p in world.prompts if "ESTADO IDENTITARIO DO CICLO" in p]
    assert dream and "SYNTHETIC_DREAM_THEME" in dream[0] and "SYNTHETIC_DREAM_RESIDUE" in dream[0]
    assert state and "Vontade dominante: saber" in state[0]
    assert "Vontade constrita: expressar" in state[0]
    assert not [p for p in world.prompts if "MATERIAL VOLITIVO" in p]
    assert world.extro_prompts() == []


def test_extro_with_an_admitted_experience_does_not_warn_of_missing_external_material(world):
    world.admit()
    result, _ = world.run("extro")
    assert "rumination_extro_no_external_material" not in result["warnings"]
    assert result["raw_result"]["rumination"]["mcp_experiences"]["fed"] == 1


def test_extro_without_any_external_material_still_warns(world):
    result, _ = world.run("extro")
    assert "rumination_extro_no_external_material" in result["warnings"]


def test_insight_born_from_an_experience_is_recorded_by_reference_only(world):
    world.admit()
    world.run("extro")
    fragment = world.db.conn.execute("SELECT id FROM rumination_fragments").fetchone()[0]
    tension = world.db.conn.execute(
        "INSERT INTO rumination_tensions (user_id,agent_instance,relation_id,tension_type,"
        "pole_a_content,pole_a_fragment_ids,pole_b_content,pole_b_fragment_ids,status) "
        "VALUES ('alice',?,?,'t','a',?,'b',?,'ready_for_synthesis')",
        (_INSTANCE_A, world.relation, json.dumps([fragment]), json.dumps([fragment]))).lastrowid
    insight = world.db.conn.execute(
        "INSERT INTO rumination_insights (user_id,agent_instance,relation_id,source_tension_id,"
        "full_message,status) VALUES ('alice',?,?,?,?,'ready')",
        (_INSTANCE_A, world.relation, tension, f"{ECHO} insight")).lastrowid
    world.db.conn.commit()
    assert retention.not_deliverable_insights(world.db, _INSTANCE_A) == {insight}
    result = world.result("r9", "rumination_extro")
    world.manager._record_latest_rumination_insights(result, 1)
    assert ECHO not in json.dumps(result["artifacts_created"])
    assert f"Insight {insight}" in json.dumps(result["artifacts_created"])
    # Never pushed to the admin chat, and never copied into identity tables.
    sql, params = world.engine._withheld_exclusion("insights", deliverable=True)
    assert params == [insight]
    from identity_rumination_bridge import IdentityRuminationBridge
    bridge = IdentityRuminationBridge(world.db, agent_instance=_INSTANCE_A)
    assert bridge._experience_derived_exclusion(_INSTANCE_A, "insights")[1] == [insight]


def test_corte0_consumers_are_unchanged_and_extro_is_an_extra_consumer():
    assert asm.CONSUMERS == ("meta_consciousness", "will")
    assert EXTRO == "rumination_extro" and EXTRO in asm.ALL_CONSUMERS and EXTRO not in asm.CONSUMERS


def test_extro_does_not_seal_the_corte0_marker_and_sealed_ones_stay_feedable(world):
    eid = world.admit()
    world.run("extro")
    assert world.db.conn.execute("SELECT COUNT(*) FROM interiority_loop_feed_state").fetchone()[0] == 0
    entry = asm.summarize_states(world.db, agent_instance=_INSTANCE_A, experience_ids=[eid])[eid]
    assert entry["state"] == "admitted" and entry["consumers"][EXTRO] == "derived_linked"
    # Sealed by a verified meta+will link: still available to the extra consumer.
    other = world.admit("k2", f"{SRC} segundo")
    world.db.conn.execute(
        "INSERT INTO interiority_loop_feed_state (experience_id, agent_instance, consumed_at, "
        "assimilation_state) VALUES (?,?,'now','derived_linked')", (other, _INSTANCE_A))
    world.db.conn.commit()
    loaded = asm.load_authorized_experiences(
        world.db, agent_instance=_INSTANCE_A, user_id="alice", consumer=EXTRO, ids=[other],
        expected_relation_id=world.relation)
    assert [i["id"] for i in loaded] == [other]
    world.db.conn.execute("UPDATE interiority_loop_feed_state SET assimilation_state=NULL")
    world.db.conn.commit()
    assert asm.load_authorized_experiences(
        world.db, agent_instance=_INSTANCE_A, user_id="alice", consumer=EXTRO, ids=[other],
        expected_relation_id=world.relation) == []


def test_unknown_consumers_are_still_refused(world):
    eid = world.admit()
    assert asm.load_authorized_experiences(
        world.db, agent_instance=_INSTANCE_A, user_id="alice", consumer="rumination_intro",
        ids=[eid]) == []
