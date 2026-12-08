import json
import os
import sys

# core/__init__ re-exports embeddings; this module does not exercise that API.
if "openai" in sys.modules and not hasattr(sys.modules["openai"], "OpenAI"):
    sys.modules["openai"].OpenAI = object
elif "openai" not in sys.modules:
    import types
    _openai_stub = types.ModuleType("openai")
    _openai_stub.OpenAI = object
    sys.modules["openai"] = _openai_stub

from core.db import erase_world_cache as erase


INSTANCE = "org/a"


def _names(root, instance=INSTANCE):
    import re
    slug = re.sub(r"[^a-zA-Z0-9_.-]+", "_", instance).strip("._") or "instance"
    return root / f"world_state_cache.{slug}.json", root / f"world_state_history.{slug}.jsonl"


def _payload(instance=INSTANCE):
    return {
        "agent_instance": instance,
        "atmosphere": "public synthesis",
        "dominant_tensions": ["public theme"],
        "knowledge_gap": {"gap_question": "PRIVATE_GAP"},
        "knowledge_resolution_summary": "PRIVATE_SUMMARY",
        "knowledge_journal_entry": "PRIVATE_JOURNAL",
        "knowledge_gap_closure": {"text": "PRIVATE_CLOSURE"},
        "epistemic_object": {"found_fact": "PRIVATE_FACT"},
        "epistemic_receipts": {"text": "PRIVATE_RECEIPT"},
        "source_refs": ["relation#private"],
    }


def _write(root, instance=INSTANCE):
    root.mkdir(parents=True, exist_ok=True)
    cache, history = _names(root, instance)
    cache.write_text(json.dumps(_payload(instance)), encoding="utf-8")
    history.write_text(json.dumps(_payload(instance)) + "\n", encoding="utf-8")
    return cache, history


def test_redaction_preserves_public_summary_and_removes_private_epistemic_fields(tmp_path):
    cache, history = _write(tmp_path)
    report = erase.redact_instance_world_cache(INSTANCE, str(tmp_path))
    assert report["state"] == "verified"
    for path, records in ((cache, [json.loads(cache.read_text())]), (history, [json.loads(history.read_text())])):
        item = records[0]
        assert item["agent_instance"] == INSTANCE
        assert item["atmosphere"] == "public synthesis"
        assert item["dominant_tensions"] == ["public theme"]
        assert not any(key in item for key in erase.PRIVATE_FIELDS)


def test_erasure_is_per_instance_and_preserves_legacy_singletons(tmp_path):
    cache, history = _write(tmp_path)
    legacy = [tmp_path / "world_state_cache.json", tmp_path / "world_state_history.jsonl"]
    for path in legacy:
        path.write_text("legacy", encoding="utf-8")
    report = erase.erase_instance_world_cache(INSTANCE, str(tmp_path))
    assert report["state"] == "verified"
    assert not cache.exists() and not history.exists()
    assert all(path.read_text(encoding="utf-8") == "legacy" for path in legacy)


def test_slug_collision_rejects_payload_owned_by_other_instance(tmp_path):
    cache, history = _write(tmp_path, "a/b")
    report = erase.erase_instance_world_cache("a_b", str(tmp_path))
    assert report["state"] == "unknown"
    assert "instance_binding_mismatch" in {entry.get("reason") for entry in report["files"].values()}
    assert cache.exists() and history.exists()


def test_symlink_and_hardlink_are_refused(tmp_path):
    cache, history = _write(tmp_path)
    link = tmp_path / "linked.json"
    link.symlink_to(cache)
    # Point the target at a symlink loop; the operation must refuse it.
    cache.unlink()
    cache.symlink_to(link)
    report = erase.erase_instance_world_cache(INSTANCE, str(tmp_path))
    assert report["state"] == "unknown"
    assert cache.is_symlink()
    assert history.exists()


def test_hardlinked_cache_inode_is_refused(tmp_path):
    cache, history = _write(tmp_path)
    alias = tmp_path / "history-alias.jsonl"
    os.link(history, alias)
    report = erase.erase_instance_world_cache(INSTANCE, str(tmp_path))
    assert report["state"] == "unknown"
    assert report["files"][history.name]["reason"] == "shared_or_nonregular_file"
    assert cache.exists() and history.exists() and alias.exists()


def test_substitution_after_preflight_is_refused(monkeypatch, tmp_path):
    cache, history = _write(tmp_path)
    original_lstat = erase.os.lstat
    target_identity_reads = 0

    def replacing_lstat(path, *args, **kwargs):
        nonlocal target_identity_reads
        if os.fspath(path) == os.fspath(cache):
            target_identity_reads += 1
            if target_identity_reads == 3:
                replacement = tmp_path / "replacement.json"
                replacement.write_text(json.dumps(_payload("other")), encoding="utf-8")
                os.replace(replacement, cache)
        return original_lstat(path, *args, **kwargs)

    monkeypatch.setattr(erase.os, "lstat", replacing_lstat)
    report = erase.erase_instance_world_cache(INSTANCE, str(tmp_path))
    assert report["state"] == "unknown"
    assert report["files"][cache.name]["reason"] == "file_replaced_before_operation"
    assert json.loads(cache.read_text(encoding="utf-8"))["agent_instance"] == "other"
    assert history.exists()


def test_unreadable_payload_is_unknown_and_not_reported_as_zero(tmp_path):
    cache, history = _write(tmp_path)
    cache.write_text("not-json", encoding="utf-8")
    report = erase.erase_instance_world_cache(INSTANCE, str(tmp_path))
    assert report["state"] == "unknown"
    assert report["files"][cache.name]["reason"] == "payload_unreadable"
    assert cache.exists()
    assert history.exists()


def test_bm25_legacy_module_has_no_repository_callers():
    # The legacy implementation is retired; its module is removed in this cut.
    from pathlib import Path
    assert not (Path(__file__).resolve().parents[1] / "bm25_search.py").exists()
