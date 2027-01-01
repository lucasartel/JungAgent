"""Review I2 (final): the dream fingerprint survives until the last gate of a replay.

Offline, synthetic, $0. ``apply_retention`` keeps ``_dream_digest`` while the
package is still going to be validated, re-proves the current dream text against
it under the lock, and strips the field only from what reaches the client. A
package that names a ``dream_id`` without a fingerprint that matches the current
dream is served without the dream (fail closed).
"""
import json

import pytest

from tests.test_conversation_compose import (
    _legacy_dream_world, _status, _switch_dream_reading)

_SECRET = "pending synthetic insight"


def _compose(adapter, key, text="t"):
    return adapter.call("conversation.compose", {"user_input": text, "idempotency_key": key})


def _edit(db, dream_id, insight="EDITED_AFTER_FIRST_CHECK"):
    db.conn.execute("UPDATE agent_dreams SET extracted_insight=? WHERE id=?", (insight, dream_id))
    db.conn.commit()


def _assert_withheld(out, *secrets):
    # ``reflective_context`` is a fresh, separately verified read (it may carry the
    # CURRENT dream text as symbolic material); the stored package must not.
    blob = json.dumps({k: v for k, v in out.items() if k != "reflective_context"},
                      ensure_ascii=False)
    assert out["dream_id"] is None and out["dream_delivered"] is False
    assert out["identity_block"] == "" and "dream_withheld" in out["warnings"]
    assert "_dream_digest" not in out
    for secret in (_SECRET, *secrets):
        assert secret not in blob


def test_digest_is_never_handed_to_the_client_but_a_valid_replay_still_serves_the_dream(tmp_path):
    db, adapter, dream_id = _legacy_dream_world(tmp_path)
    _switch_dream_reading(db, True)
    first = _compose(adapter, "dg-1")
    replay = _compose(adapter, "dg-1")
    assert first["dream_id"] == dream_id and replay == first
    assert "_dream_digest" not in first and "_dream_digest" not in replay
    assert _SECRET in first["identity_block"]
    stored = json.loads(db.conn.execute(
        "SELECT package_json FROM interiority_mcp_compositions").fetchone()[0])
    assert stored["_dream_digest"]  # persisted for replay validation, internal only


def test_replay_edited_between_the_first_and_the_last_check_leaks_no_old_text(tmp_path):
    db, adapter, dream_id = _legacy_dream_world(tmp_path)
    _switch_dream_reading(db, True)
    first = _compose(adapter, "dg-2")
    assert _SECRET in first["identity_block"]
    real_stored = adapter._compose_stored

    def edit_after_first_check(**kwargs):
        package = real_stored(**kwargs)  # the replay's first validation passed
        _edit(db, dream_id)              # ...then the dream changes before the last gate
        return package

    adapter._compose_stored = edit_after_first_check
    replay = _compose(adapter, "dg-2")
    _assert_withheld(replay, "EDITED_AFTER_FIRST_CHECK")
    assert _status(db, dream_id) == "delivered"


def test_first_composition_edited_before_the_last_gate_leaks_no_old_text(tmp_path):
    db, adapter, dream_id = _legacy_dream_world(tmp_path)
    _switch_dream_reading(db, True)
    real_stored = adapter._compose_stored

    def edit_after_storing(**kwargs):
        package = real_stored(**kwargs)  # stored, consumed and not yet served
        _edit(db, dream_id)
        return package

    adapter._compose_stored = edit_after_storing
    out = _compose(adapter, "dg-3")
    _assert_withheld(out, "EDITED_AFTER_FIRST_CHECK")


@pytest.mark.parametrize("shape", ["missing", "empty", "wrong", "not_text"])
def test_historical_package_with_dream_id_and_no_valid_digest_is_withheld(tmp_path, shape):
    db, adapter, dream_id = _legacy_dream_world(tmp_path)
    _switch_dream_reading(db, True)
    first = _compose(adapter, "dg-4")
    assert first["dream_id"] == dream_id
    package = json.loads(db.conn.execute(
        "SELECT package_json FROM interiority_mcp_compositions").fetchone()[0])
    if shape == "missing":
        package.pop("_dream_digest")
    else:
        package["_dream_digest"] = {"empty": "", "wrong": "0" * 64, "not_text": 7}[shape]
    db.conn.execute("UPDATE interiority_mcp_compositions SET package_json=?",
                    (json.dumps(package, sort_keys=True),))
    db.conn.commit()
    replay = _compose(adapter, "dg-4")
    _assert_withheld(replay)


def test_package_without_any_dream_is_unaffected_by_the_fail_closed_rule(tmp_path):
    db, adapter, _ = _legacy_dream_world(tmp_path, with_dream=False)
    _switch_dream_reading(db, True)
    first = _compose(adapter, "dg-5")
    replay = _compose(adapter, "dg-5")
    assert first["dream_id"] is None and replay == first
    assert first["identity_block"] != "" and "dream_withheld" not in first["warnings"]
