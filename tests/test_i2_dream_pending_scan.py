"""I2: bounded scan and lock behaviour of the pending-dream reader.

Offline, synthetic, $0. Split from ``test_i2_dream_query.py`` to keep each test
file within the 500-line convention; same ``I2World`` fixture.
"""
import pytest

from tests.i2_support import I2World
from tests.m2_transport_identity_support import _INSTANCE_A


@pytest.fixture
def world(tmp_path, monkeypatch):
    return I2World(tmp_path, monkeypatch)


def test_verified_latest_pending_dream_caps_total_scanned_rows(world, monkeypatch):
    """I2 item 1: verified_latest_pending_dream stops at MAX_SCAN_ROWS over hidden rows."""
    from engines import dream_read

    monkeypatch.setattr(dream_read, "MAX_SCAN_ROWS", 10)
    monkeypatch.setattr(dream_read, "BATCH_ROWS", 4)
    old_dream = world.dream("VALIDO_ANTIGO")
    for n in range(15):
        world.dream(f"OCULTO_{n}", refs=["conversation#99999"])
    world.db.conn.execute(
        "UPDATE agent_dreams SET created_at=datetime('now', '-10 minutes') WHERE id=?",
        (old_dream,))
    world.db.conn.commit()
    world.enable()

    checked = []
    real_verify = dream_read.verify_owned_pending_dream

    def spy_verify(*args, **kwargs):
        checked.append(args[1])
        return real_verify(*args, **kwargs)

    monkeypatch.setattr(dream_read, "verify_owned_pending_dream", spy_verify)
    out = dream_read.verified_latest_pending_dream(
        world.db,
        agent_instance=_INSTANCE_A,
        relation_id=world.relation,
        participant_user_id="alice",
        require_switch=True,
    )
    assert out is None
    assert len(checked) == 10


def test_pending_dream_releases_db_lock_between_batches_and_allows_concurrent_progress(
    world, monkeypatch
):
    """I2: dream_delivery.pending_dream releases db_lock between scan batches."""
    import contextlib
    import threading

    from core.db import db_lock as lock_module
    from core.db.db_lock import db_lock
    from engines import dream_delivery, dream_read

    monkeypatch.setattr(dream_read, "BATCH_ROWS", 2)
    valid_id = world.dream("VALIDO_NO_LOTE_3")
    world.db.conn.execute(
        "UPDATE agent_dreams SET created_at=datetime('now', '-10 minutes') WHERE id=?",
        (valid_id,),
    )
    for n in range(4):
        hidden_id = world.dream(f"OCULTO_{n}", refs=["conversation#99999"])
        world.db.conn.execute(
            "UPDATE agent_dreams SET created_at=datetime('now', ?) WHERE id=?",
            (f"-{n + 1} minutes", hidden_id),
        )
    world.db.conn.commit()
    world.enable()

    real_lock = dream_read.db_lock
    held_before_batch = []
    writer_ran = threading.Event()
    writer_error = []

    def concurrent_write():
        try:
            with db_lock(world.db):
                world.db.conn.execute(
                    "UPDATE agent_dreams SET symbolic_theme='UPDATED_MID_SCAN' "
                    "WHERE id=-1"
                )
                world.db.conn.commit()
                writer_ran.set()
        except BaseException as exc:  # pragma: no cover - surfaced by assertion
            writer_error.append(exc)

    @contextlib.contextmanager
    def observing_lock(db):
        held_before_batch.append(bool(getattr(lock_module._local, "held", [])))
        if len(held_before_batch) == 2:
            t = threading.Thread(target=concurrent_write)
            t.start()
            t.join(timeout=5.0)
            assert not t.is_alive(), "concurrent operation blocked by outer db_lock"
        with real_lock(db):
            yield

    monkeypatch.setattr(dream_read, "db_lock", observing_lock)
    found = dream_delivery.pending_dream(
        world.db,
        instance=_INSTANCE_A,
        relation=world.relation,
        participant="alice",
        require_switch=True,
    )
    assert found is not None and int(found["id"]) == valid_id
    assert len(held_before_batch) >= 3
    assert all(not held for held in held_before_batch), held_before_batch
    assert writer_ran.is_set() and not writer_error


@pytest.mark.parametrize("change", ["revoked", "switch_off", "erased"])
def test_pending_dream_revalidates_security_gates_between_batches(
    world, monkeypatch, change
):
    """I2: revocation, switch-off or erasure between batches stops pending_dream."""
    import contextlib

    from core.db.erase import _ensure_audit_table
    from engines import dream_delivery, dream_read

    monkeypatch.setattr(dream_read, "BATCH_ROWS", 2)
    valid_id = world.dream("VALIDO_BLOQUEADO")
    world.db.conn.execute(
        "UPDATE agent_dreams SET created_at=datetime('now', '-10 minutes') WHERE id=?",
        (valid_id,),
    )
    for n in range(4):
        hidden_id = world.dream(f"OCULTO_GATE_{n}", refs=["conversation#99999"])
        world.db.conn.execute(
            "UPDATE agent_dreams SET created_at=datetime('now', ?) WHERE id=?",
            (f"-{n + 1} minutes", hidden_id),
        )
    if change == "erased":
        _ensure_audit_table(world.db.conn.cursor())
    world.db.conn.commit()
    world.enable()

    checked = []
    real_verify = dream_read.verify_owned_pending_dream

    def spy_verify(*args, **kwargs):
        checked.append(args[1])
        return real_verify(*args, **kwargs)

    real_lock = dream_read.db_lock
    exits = [0]

    @contextlib.contextmanager
    def mutate_after_first_batch(db):
        with real_lock(db):
            yield
        exits[0] += 1
        if exits[0] == 1:
            if change == "revoked":
                world.db.conn.execute(
                    "UPDATE agent_relations SET consent_status='revoked' "
                    "WHERE relation_id=?",
                    (world.relation,),
                )
                world.db.conn.commit()
            elif change == "switch_off":
                world.enable(False)
            elif change == "erased":
                world.db.conn.execute(
                    "INSERT INTO relation_erase_events (event_key, relation_id, event_type) "
                    "VALUES ('ev-pending-dream', ?, 'erase_relation')",
                    (world.relation,),
                )
                world.db.conn.commit()

    monkeypatch.setattr(dream_read, "verify_owned_pending_dream", spy_verify)
    monkeypatch.setattr(dream_read, "db_lock", mutate_after_first_batch)
    out = dream_delivery.pending_dream(
        world.db,
        instance=_INSTANCE_A,
        relation=world.relation,
        participant="alice",
        require_switch=True,
    )
    assert out is None
    assert exits[0] == 2
    assert valid_id not in checked
