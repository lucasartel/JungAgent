"""M2 integrated local acceptance across verified transport and lifecycle."""
from __future__ import annotations

import pytest
from pathlib import Path

from tests.m2_transport_identity_support import (
    _INSTANCE_A, _INSTANCE_B, _conversation, _db, _denials, _generator, _register, _issued,
)
from engines.interiority_circuit import InteriorityCircuit
from engines.transport_identity import admit_transport_request
from engines import interiority_lifecycle


def test_m2_integrated_transport_relations_correction_revoke_and_delete(tmp_path):
    db = _db(tmp_path)
    rel_alice = _register(db, "alice", instance=_INSTANCE_A)
    rel_agent = db.register_agent_relation(
        agent_instance=_INSTANCE_A, participant_user_id="agent:helper",
        relation_type="agent", status="active", consent_status="granted",
    )
    rel_alice_other_instance = _register(db, "alice", instance=_INSTANCE_B)
    rel_pending = db.register_agent_relation(
        agent_instance=_INSTANCE_A, participant_user_id="pending-user",
        status="active", consent_status="pending",
    )
    conv_alice = _conversation(db, rel_alice, instance=_INSTANCE_A, user="alice")
    conv_agent = _conversation(db, rel_agent, instance=_INSTANCE_A, user="agent:helper")
    _conversation(db, rel_alice_other_instance, instance=_INSTANCE_B, user="alice")
    circuit = InteriorityCircuit(db, _generator, agent_instance=_INSTANCE_A)

    proof = _issued(db, "alice", rel_alice)
    for missing_or_invalid in (None, "invalid-transport-proof-value"):
        with pytest.raises(ValueError):
            admit_transport_request(db, credential=missing_or_invalid)
    with pytest.raises(ValueError, match="agent_instance_authentication_mismatch"):
        admit_transport_request(
            db, credential=proof["secret"], claimed_instance=_INSTANCE_B,
        )
    with pytest.raises(ValueError, match="relation_scope_required_for_production"):
        admit_transport_request(db, credential=proof["secret"], claimed_participant="agent:helper")
    with pytest.raises(ValueError, match="relation_scope_required_for_production"):
        admit_transport_request(db, credential=proof["secret"], claimed_relation_id=rel_agent)
    assert len(_denials(db)) == 5
    assert proof["secret"] not in repr(_denials(db))
    identity = admit_transport_request(db, credential=proof["secret"])
    claims = identity.claims()
    exp = circuit.intake_experience(
        **claims, content="conteudo privado para aceite M2",
        source_refs=[f"conversation#{conv_alice}"], idempotency_key="m2-e2e-exp",
    )
    proposed = circuit.propose_question(
        **claims, topic="M2", the_gap="Como verificar o fluxo integrado?",
        question_kind="sense_question", source_kind="conversation",
        relevance_justification="aceite do circuito integrado",
        source_refs=[f"conversation#{conv_alice}"],
    )
    elaborated = circuit.elaborate(
        **claims, idempotency_key="m2-e2e-elab",
        source_refs=[f"conversation#{conv_alice}"],
        experience_id=exp["experience_id"], gap_id=proposed["gap_id"],
    )
    assert elaborated["status"] == "completed"
    assert circuit.retrieve_context(**claims)["items"]
    assert circuit.query_questions(**claims)["items"]

    correction = circuit.apply_correction(
        **claims, idempotency_key="m2-e2e-correction", action="correction",
        target_kind="experience", target_id=exp["experience_id"],
        reason="revisao integrada", source_refs=[f"conversation#{conv_alice}"],
    )
    withheld = circuit.retrieve_context(**claims)
    assert withheld["correction_withheld"]["pending"] > 0
    decisions = [
        {"record_kind": i["record_kind"], "record_id": i["record_id"],
         "decision": "retained", "material_version": i["material_version"]}
        for i in correction["impacts"]
    ]
    circuit.reconcile_correction(
        **claims, correction_id=correction["correction_id"], decisions=decisions,
    )
    assert circuit.export_circuit(**claims)["operation"] == "export.export"

    # The relation_type=agent participant is independently admitted and isolated.
    agent_identity = admit_transport_request(
        db, credential=_issued(db, "agent:helper", rel_agent)["secret"]
    )
    agent_exp = circuit.intake_experience(
        **agent_identity.claims(), content="conteudo do agente participante",
        source_refs=[f"conversation#{conv_agent}"], idempotency_key="m2-agent-exp",
    )
    assert db.conn.execute(
        "SELECT origin_relation_id FROM interiority_experiences WHERE id = ?",
        (agent_exp["experience_id"],),
    ).fetchone()[0] == rel_agent
    other_instance = admit_transport_request(
        db, credential=_issued(db, "alice", rel_alice_other_instance,
                               instance=_INSTANCE_B)["secret"]
    )
    cross_instance = circuit.retrieve_context(**other_instance.claims())
    assert cross_instance.get("reason") == "relation_scope_required_for_production"
    pending_identity = _issued(db, "pending-user", rel_pending)
    with pytest.raises(ValueError, match="relation_not_eligible"):
        circuit.intake_experience(
            **admit_transport_request(db, credential=pending_identity["secret"]).claims(),
            content="pending must not enter", source_refs=[f"conversation#{conv_alice}"],
            idempotency_key="m2-pending-exp",
        )

    revoked = circuit.revoke_relation(**claims)
    assert revoked["operation"] == "revocation.revoke"
    assert db.get_agent_relation(rel_alice)["status"] == "revoked"
    assert db.get_agent_relation(rel_agent)["status"] == "active"
    for read in (
        circuit.retrieve_context(**claims),
        circuit.query_questions(**claims),
        circuit.export_circuit(**claims),
    ):
        assert read["scope"] is None
        assert read["items"] == []
    blocked_writes = (
        lambda: circuit.intake_experience(
            **claims, content="blocked", source_refs=[f"conversation#{conv_alice}"],
            idempotency_key="m2-revoked-write",
        ),
        lambda: circuit.propose_question(
            **claims, topic="blocked", the_gap="blocked", question_kind="sense_question",
            source_kind="conversation", relevance_justification="blocked",
            source_refs=[f"conversation#{conv_alice}"],
        ),
        lambda: circuit.revise_question(
            **claims, gap_id=proposed["gap_id"], new_state="investigating",
        ),
        lambda: circuit.elaborate(
            **claims, idempotency_key="m2-revoked-elab",
            source_refs=[f"conversation#{conv_alice}"], experience_id=exp["experience_id"],
        ),
        lambda: circuit.apply_correction(
            **claims, idempotency_key="m2-revoked-correction", action="retraction",
            target_kind="experience", target_id=exp["experience_id"], reason="blocked",
            source_refs=[f"conversation#{conv_alice}"],
        ),
        lambda: circuit.reconcile_correction(
            **claims, correction_id=correction["correction_id"], decisions=decisions,
        ),
    )
    for write in blocked_writes:
        with pytest.raises(ValueError, match="relation_not_eligible"):
            write()

    users_root = tmp_path / "users"
    for relation, instance, name in (
        (rel_alice, _INSTANCE_A, "private.md"),
        (rel_alice_other_instance, _INSTANCE_B, "neighbor.md"),
    ):
        namespace = users_root / "instances" / instance / "relations" / relation / "users" / "alice"
        namespace.mkdir(parents=True)
        (namespace / name).write_text("fixture privado")
    legacy = users_root / "alice"
    legacy.mkdir(parents=True)
    (legacy / "legacy.md").write_text("legado preservado")
    deleted = circuit.delete_relation(**claims, users_root=users_root)
    assert deleted["operation"] == "deletion.delete"
    assert deleted["completed"] is True
    assert deleted["verification"] == {"sqlite": True, "files": True}
    assert deleted["files"]["erased"]["files_removed"] == 1
    assert deleted["files"]["remaining"]["files"] == 0
    assert (users_root / "instances" / _INSTANCE_B / "relations" / rel_alice_other_instance / "users" / "alice" / "neighbor.md").exists()
    assert (legacy / "legacy.md").exists()
    assert db.get_agent_relation(rel_alice)["consent_status"] == "revoked"
    assert db.conn.execute(
        "SELECT COUNT(*) FROM transport_credentials WHERE relation_id = ?", (rel_alice,)
    ).fetchone()[0] == 0
    assert db.get_agent_relation(rel_agent)["status"] == "active"
    assert db.get_agent_relation(rel_alice_other_instance)["status"] == "active"
    assert db.conn.execute(
        "SELECT COUNT(*) FROM relation_erase_events WHERE relation_id = ?", (rel_alice,)
    ).fetchone()[0] >= 1


def test_lifecycle_rejects_forged_scope_and_reports_unverified_files(tmp_path):
    db = _db(tmp_path)
    relation = _register(db, "alice", instance=_INSTANCE_A)
    circuit = InteriorityCircuit(db, agent_instance=_INSTANCE_A)
    before = db.get_agent_relation(relation)
    with pytest.raises(ValueError, match="agent_instance_authentication_mismatch"):
        circuit.revoke_relation(
            participant_user_id="alice", relation_id=relation, agent_instance=_INSTANCE_B,
        )
    with pytest.raises(ValueError, match="relation_scope_required_for_production"):
        circuit.delete_relation(
            participant_user_id="mallory", relation_id=relation,
        )
    assert db.get_agent_relation(relation) == before

    real_root = tmp_path / "actual-users"
    real_root.mkdir()
    link_root = tmp_path / "linked-users"
    link_root.symlink_to(real_root, target_is_directory=True)
    result = circuit.delete_relation(
        participant_user_id="alice", relation_id=relation, users_root=Path(link_root),
    )
    assert result["completed"] is False
    assert result["verification"] == {"sqlite": True, "files": False}


def test_lifecycle_delete_fails_closed_on_file_removal_failure(tmp_path, monkeypatch):
    db = _db(tmp_path)
    relation = _register(db, "alice", instance=_INSTANCE_A)
    circuit = InteriorityCircuit(db, agent_instance=_INSTANCE_A)
    monkeypatch.setattr(interiority_lifecycle, "erase_relation_files", lambda *a, **k: {
        "scope": "resolved", "files_removed": 0, "removal_failures": 1,
    })
    result = circuit.delete_relation(
        participant_user_id="alice", relation_id=relation,
        users_root=tmp_path / "users",
    )
    assert result["completed"] is False
    assert result["verification"]["files"] is False
    assert result["files"]["erased"]["removal_failures"] == 1


def test_lifecycle_revoke_is_idempotent_and_returns_persisted_timestamp(tmp_path):
    db = _db(tmp_path)
    relation = _register(db, "alice", instance=_INSTANCE_A)
    circuit = InteriorityCircuit(db, agent_instance=_INSTANCE_A)
    first = circuit.revoke_relation(participant_user_id="alice", relation_id=relation)
    second = circuit.revoke_relation(participant_user_id="alice", relation_id=relation)
    assert second["revoked_at"] == first["revoked_at"]
    assert second["revoked_at"] == db.get_agent_relation(relation)["revoked_at"]


def test_lifecycle_delete_reports_configured_missing_vector_adapter(tmp_path, monkeypatch):
    db = _db(tmp_path)
    relation = _register(db, "alice", instance=_INSTANCE_A)
    circuit = InteriorityCircuit(db, agent_instance=_INSTANCE_A)
    monkeypatch.delenv("QDRANT_URL", raising=False)
    result = circuit.delete_relation(
        participant_user_id="alice", relation_id=relation,
        users_root=tmp_path / "users", vectors_configured=True,
        vector_adapter=None,
    )
    assert result["completed"] is False
    assert result["verification"]["vectors"] is False
