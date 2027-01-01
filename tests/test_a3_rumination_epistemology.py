"""A3: tensions mature without duplication, objections stay, dreams stay dreams.

Real engine, real schema and real loop runner; only the LLM is stubbed.
Offline, synthetic, $0.
"""
import json

import pytest

from core.db.erase import erase_relation, verify_relation_erase
from core.db.phase_source_lineage import trace_phase_sources
from engines import rumination_epistemics as epistemics
from engines import rumination_experience_retention as retention
from engines import rumination_tension_consolidation as consolidation
from tests.m2_transport_identity_support import _INSTANCE_A, _conversation, _register
from tests.test_a2_real_producers import SYNTHESIS, Producers, _no_network  # noqa: F401

SOLITUDE = "quer recolhimento e silencio"
BOND = "teme perder os amigos"


class World(Producers):
    """Answers each rumination prompt by its kind; records what the model read."""

    detection = {"tensions": []}
    extraction = {"fragments": []}
    novelty = {"novelty_score": 0.9}

    def _llm(self, _provider, prompt, **_kwargs):
        self.prompts.append(prompt)
        if "TENSOES INTERNAS" in prompt:
            return json.dumps(self.detection)
        if "FRAGMENTOS SIGNIFICATIVOS" in prompt:
            return json.dumps(self.extraction)
        if "Compare o novo insight" in prompt:
            return json.dumps(self.novelty)
        return SYNTHESIS

    def seen(self, marker):
        return [prompt for prompt in self.prompts if marker in prompt]

    def fragment(self, content, kind="conversation", *, fragment_type="desejo",
                 relation=None, user="alice", processed=0, table=None, source=None):
        relation = relation or self.relation
        conversation = None
        if kind == "conversation":
            conversation = _conversation(self.db, relation, instance=_INSTANCE_A, user=user)
        fragment_id = self.db.conn.execute(
            "INSERT INTO rumination_fragments (user_id,agent_instance,relation_id,fragment_type,"
            "content,source_quote,source_kind,source_conversation_id,source_table,source_id,"
            "emotional_weight,processed) VALUES (?,?,?,?,?,'q',?,?,?,?,0.8,?)",
            (user, _INSTANCE_A, relation, fragment_type, content, kind, conversation,
             table, source, processed)).lastrowid
        self.db.conn.commit()
        return fragment_id

    def detect(self, ids_a, ids_b, pole_a=SOLITUDE, pole_b=BOND, *, relation=None, user="alice"):
        self.detection = {"tensions": [{
            "type": "desejo_medo",
            "pole_a": {"content": pole_a, "fragment_ids": ids_a},
            "pole_b": {"content": pole_b, "fragment_ids": ids_b},
            "description": "d", "intensity": 0.8}]}
        return self.engine.detect_tensions(user, relation_id=relation or self.relation)

    def pair(self, kind="conversation", **kwargs):
        return [self.fragment("f1", kind, **kwargs)], [self.fragment("f2", kind, **kwargs)]

    def tensions(self):
        return [dict(row) for row in self.db.conn.execute(
            "SELECT * FROM rumination_tensions ORDER BY id")]

    def trace(self, ref):
        return trace_phase_sources(
            self.db, [ref], agent_instance=_INSTANCE_A, relation_id=self.relation,
            participant_user_id="alice")

    def synthesize(self, tension_id):
        row = self.db.conn.execute(
            "SELECT * FROM rumination_tensions WHERE id=?", (tension_id,)).fetchone()
        return self.engine._synthesize_tension(dict(row))


@pytest.fixture
def world(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


# -- maturing without duplication ---------------------------------------------

def test_the_same_tension_matures_in_one_row(world):
    first_a, first_b = world.pair()
    (created,) = world.detect(first_a, first_b)
    new_a, new_b = world.pair()
    report = world.fragment("relato", "experience", table="interiority_experiences", source="7")

    (matured,) = world.detect(new_a, new_b, "quer silencio e recolhimento",
                              "teme perder amigos")

    (row,) = world.tensions()
    assert matured == created == row["id"]
    assert row["pole_a_content"] == SOLITUDE  # the first wording is kept
    assert json.loads(row["pole_a_fragment_ids"]) == first_a + new_a
    assert json.loads(row["pole_b_fragment_ids"]) == first_b + new_b
    assert row["evidence_count"] == 4
    # Ancestry of the call that reinforced it is recorded, as on creation.
    assert report in json.loads(row["experience_input_fragment_ids"])
    assert row["id"] in retention.withheld(world.db, _INSTANCE_A, "tensions", retention.SCOPE_ALL)
    processed = world.db.conn.execute(
        "SELECT processed FROM rumination_fragments WHERE id=?", (new_a[0],)).fetchone()[0]
    assert processed == 1


def test_inverted_poles_preserve_orientation_and_epistemic_support(world):
    first_a = [world.fragment("fala silencio", "conversation")]
    first_b = [world.fragment("leitura amigos", "work_reading")]
    (created,) = world.detect(first_a, first_b)

    new_for_a = [world.fragment("nova fala silencio", "conversation")]
    new_for_b = [world.fragment("nova leitura amigos", "work_reading")]
    candidate = consolidation.Candidate(
        "desejo_medo", "teme perder amigos", "quer silencio e recolhimento",
        new_for_b, new_for_a)
    decision = consolidation.plan(
        world.engine, "alice", world.relation, candidate, new_for_b + new_for_a)
    assert decision.action == "merge" and decision.swapped is True

    (matured,) = world.detect(
        new_for_b, new_for_a, "teme perder amigos", "quer silencio e recolhimento")

    (row,) = world.tensions()
    assert matured == created == row["id"]
    assert row["pole_a_content"] == SOLITUDE and row["pole_b_content"] == BOND
    assert json.loads(row["pole_a_fragment_ids"]) == first_a + new_for_a
    assert json.loads(row["pole_b_fragment_ids"]) == first_b + new_for_b
    basis = epistemics.synthesis_basis(world.db, row).splitlines()
    assert basis[0] == "POLO A: apoiado em fala ou relato (fato ancorado apenas no que foi dito)."
    assert basis[1] == "POLO B: apoiado em leitura externa: ideia do material, nao fato sobre a pessoa."


def test_inverted_poles_match_on_shared_evidence_without_swapping_ids(world):
    first_a = [world.fragment("fala silencio", "conversation")]
    first_b = [world.fragment("leitura amigos", "work_reading")]
    (created,) = world.detect(first_a, first_b)

    extra_a = world.fragment("nova fala silencio", "conversation")
    extra_b = world.fragment("nova leitura amigos", "work_reading")
    inverted_a = "teme perder os amigos verdadeiros antigos queridos"
    inverted_b = "quer silencio absoluto profundo interior"
    score, negated = consolidation.compare_poles(inverted_a, inverted_b, SOLITUDE, BOND)
    assert consolidation.SAME_POLES_SHARED_EVIDENCE <= score < consolidation.SAME_POLES
    assert negated is False

    (matured,) = world.detect(
        [first_b[0], extra_b], [first_a[0], extra_a], inverted_a, inverted_b)

    (row,) = world.tensions()
    assert matured == created == row["id"]
    assert json.loads(row["pole_a_fragment_ids"]) == first_a + [extra_a]
    assert json.loads(row["pole_b_fragment_ids"]) == first_b + [extra_b]
    basis = epistemics.synthesis_basis(world.db, row).splitlines()
    assert basis[0].startswith("POLO A: apoiado em fala ou relato")
    assert basis[1].startswith("POLO B: apoiado em leitura externa")


def test_a_repetition_without_new_evidence_changes_nothing(world):
    old_a, old_b = world.pair()
    world.detect(old_a, old_b)
    before = world.tensions()
    world.fragment("outra coisa"), world.fragment("mais uma")
    assert world.detect(old_a, old_b) == []
    assert world.tensions() == before


def test_another_relation_or_instance_never_absorbs_a_detection(world):
    world.detect(*world.pair())
    bob = _register(world.db, "bob", instance=_INSTANCE_A)
    world.db.conn.execute("INSERT OR IGNORE INTO users (user_id,user_name) VALUES ('bob','Bob')")
    ids = world.pair(relation=bob, user="bob")

    world.detect(*ids, relation=bob, user="bob")

    mine, theirs = world.tensions()
    assert theirs["relation_id"] == bob and theirs["reopened_from_tension_id"] is None
    assert json.loads(mine["pole_a_fragment_ids"]) != ids[0]
    world.db.conn.execute(
        "UPDATE rumination_tensions SET agent_instance='other_instance' WHERE id=?", (mine["id"],))
    new_a, new_b = world.pair()
    candidate = consolidation.Candidate("desejo_medo", SOLITUDE, BOND, new_a, new_b)
    decision = consolidation.plan(
        world.engine, "alice", world.relation, candidate, new_a + new_b)
    assert (decision.action, decision.target) == ("insert", None)


def test_an_archived_tension_comes_back_with_new_evidence(world):
    (tension,) = world.detect(*world.pair())
    world.db.conn.execute("UPDATE rumination_tensions SET status='archived' WHERE id=?", (tension,))
    world.detect(*world.pair())
    (row,) = world.tensions()
    assert (row["status"], row["reopen_kind"]) == ("open", "new_evidence")


# -- objections and reopening -------------------------------------------------

def test_a_counter_reading_stands_beside_the_old_one(world):
    (first,) = world.detect(*world.pair())
    new_a = [world.fragment("nao quer mais silencio", fragment_type="contradicao")]
    new_b = [world.fragment("amigos")]

    (second,) = world.detect(new_a, new_b, "nao quer recolhimento e silencio", BOND)

    old, new = world.tensions()
    assert (old["id"], new["id"]) == (first, second)
    assert old["pole_a_content"] == SOLITUDE and old["status"] == "open"
    assert new["reopened_from_tension_id"] == first
    assert new["reopen_kind"] == "counter_evidence"
    assert json.loads(new["objection_fragment_ids"]) == new_a


def test_a_synthesized_tension_is_reopened_and_its_insight_keeps_its_proof(world):
    (first,) = world.detect(*world.pair())
    insight = world.synthesize(first)
    assert insight and world.trace(f"rumination_insight#{insight}").proven
    world.db.conn.execute(
        "UPDATE rumination_tensions SET status='synthesized' WHERE id=?", (first,))
    before = world.tensions()[0]
    objection = world.fragment("mas procurei os amigos ontem", fragment_type="contradicao")
    support = world.fragment("amigos")

    (second,) = world.detect([objection], [support])

    old, new = world.tensions()
    assert old == before and new["id"] == second
    assert (new["reopened_from_tension_id"], new["reopen_kind"]) == (first, "counter_evidence")
    assert world.trace(f"rumination_insight#{insight}").proven
    world.prompts.clear()
    world.synthesize(second)
    (prompt,) = world.seen("BASE EPISTEMICA")
    assert "reaberta" in prompt and "OBJECOES REGISTRADAS" in prompt
    assert "mas procurei os amigos ontem" in prompt

    # The next reinforcement matures the successor, not the synthesized row.
    new_a, new_b = world.pair()
    world.db.conn.execute("DELETE FROM rumination_insights WHERE source_tension_id=?", (second,))
    assert world.detect(new_a, new_b) == [second]
    assert world.tensions()[0] == before


def test_a_connected_tension_of_an_insight_is_not_rewritten(world):
    (linked,) = world.detect(*world.pair())
    other, _ = world.ready_tension()
    world.db.conn.execute(
        "INSERT INTO rumination_insights (user_id,agent_instance,relation_id,source_tension_id,"
        "connected_tension_ids,full_message) VALUES ('alice',?,?,?,?,'m')",
        (_INSTANCE_A, world.relation, other, json.dumps([linked])))
    before = world.tensions()[0]
    world.detect(*world.pair())
    rows = world.tensions()
    assert rows[0] == before and rows[-1]["reopened_from_tension_id"] == linked


def test_reading_tensions_consolidate_too(world):
    for _ in range(2):
        world.fragment("ler e lento / ler e vivo", "work_reading",
                       fragment_type="knowledge_tension")
        world.engine.promote_pending_knowledge_tensions("alice", relation_id=world.relation)
    (row,) = world.tensions()
    assert row["tension_type"] == "epistemic_reading" and row["evidence_count"] == 2


# -- dream and inference never become fact ------------------------------------

@pytest.mark.parametrize("kind", ["dream", "loop_material"])
def test_dream_or_inference_does_not_reinforce_a_waking_tension(world, kind):
    world.detect(*world.pair())
    before = world.tensions()
    echo_a, echo_b = world.pair(kind)
    assert world.detect(echo_a, echo_b) == []
    assert world.tensions() == before


def test_waking_evidence_is_not_buried_inside_a_dream_tension(world):
    world.detect(*world.pair("dream"))
    (dreamed,) = world.tensions()
    new_a, new_b = world.pair()
    world.detect(new_a, new_b)
    old, new = world.tensions()
    assert old == dreamed
    assert json.loads(new["pole_a_fragment_ids"]) == new_a
    assert world.trace(f"rumination_fragment#{new_a[0]}").proven


def test_each_prompt_says_where_the_material_comes_from(world):
    world.engine.ingest({
        "user_id": "alice", "relation_id": world.relation, "user_input": "residuo",
        "ai_response": "", "conversation_id": -1, "source_kind": "dream",
        "source_table": "agent_dreams", "source_id": 1, "tension_level": 0.9,
        "affective_charge": 0.9, "existential_depth": 0.9})
    (extraction,) = world.seen("FRAGMENTOS SIGNIFICATIVOS")
    assert "RESIDUO ONIRICO" in extraction and "MENSAGEM DO USUARIO" not in extraction

    (tension,) = world.detect(*world.pair("dream"))
    (detection,) = world.seen("TENSOES INTERNAS")
    assert "Origem: sonho (residuo simbolico)" in detection
    world.synthesize(tension)
    (synthesis,) = world.seen("BASE EPISTEMICA")
    assert "apenas residuo de sonho" in synthesis and "nunca fato" in synthesis


def test_the_loop_stores_dream_residue_as_dream(world):
    # The loop only reads dreams that carry no origin Relation.
    dream = world.db.conn.execute(
        "INSERT INTO agent_dreams (user_id,agent_instance,dream_content,"
        "symbolic_theme,extracted_insight) VALUES ('alice',?,'c','mar','porta no mar')",
        (_INSTANCE_A,)).lastrowid
    world.db.conn.commit()
    world.extraction = {"fragments": [{
        "type": "desejo", "content": "porta", "quote": "porta no mar", "emotional_weight": 0.9}]}
    world.monkeypatch.setattr(world.engine.__class__, "_relation_allowed", lambda *_a: True)

    world.run("intro")

    (row,) = world.db.conn.execute(
        "SELECT id, source_table, source_id FROM rumination_fragments "
        "WHERE source_kind='dream'").fetchall()
    assert (row["source_table"], row["source_id"]) == ("agent_dreams", str(dream))
    assert world.seen("RESIDUO ONIRICO")
    # A dream nobody owns keeps everything derived from it opaque.
    assert world.trace(f"rumination_fragment#{row['id']}").private


# -- correction, retraction and erasure ---------------------------------------

def test_erase_reaches_every_a3_record(world):
    (first,) = world.detect(*world.pair())
    new_a = [world.fragment("nao", fragment_type="contradicao")]
    world.detect(new_a, [world.fragment("x")], "nao quer recolhimento e silencio", BOND)
    assert world.tensions()[1]["objection_fragment_ids"]
    world.synthesize(first)

    erase_relation(world.db.conn, world.relation)

    assert verify_relation_erase(world.db.conn, world.relation) == {}
    for row in world.tensions():
        assert SOLITUDE not in json.dumps(row) and BOND not in json.dumps(row)
