"""Pure, fail-closed sanitization helpers for conflicting legacy diary handles.

Used by ``scripts/migrate_legacy_agent_diary.py`` when the operator explicitly
passes ``--drop-conflicting-sources``. Only ``timeline.json`` list entries and
``sessions/*.md`` lines whose *only* ``source#id`` handles are proven SQLite
conflicts may be omitted from the migrated copy. Originals are never modified.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Set, Tuple

from agent_diary import PROFILE_SOURCE_RE


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class SanitizedFile:
    rel_path: str
    kind: str
    content: bytes
    source_sha256: str
    destination_sha256: str
    omitted_count: int
    omitted_sources: List[str]
    omitted_by_source: Dict[str, int]

    def to_omission_record(self) -> Dict[str, Any]:
        """Return a content-free audit record suitable for the manifest."""
        return {
            "rel_path": self.rel_path,
            "kind": self.kind,
            "omitted_count": self.omitted_count,
            "omitted_sources": list(self.omitted_sources),
            "omitted_by_source": dict(self.omitted_by_source),
            "source_sha256": self.source_sha256,
            "destination_sha256": self.destination_sha256,
        }


def _collect_strings(obj: Any) -> Iterator[str]:
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for key, val in obj.items():
            if isinstance(key, str):
                yield key
            yield from _collect_strings(val)
    elif isinstance(obj, list):
        for item in obj:
            yield from _collect_strings(item)


def _extract_handles(text: str) -> Set[str]:
    return set(PROFILE_SOURCE_RE.findall(text))


def _extract_json_handles(rel_path: str, text: str) -> Set[str]:
    handles: Set[str] = set()

    def _pairs_hook(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        for key, value in pairs:
            if isinstance(key, str):
                handles.update(_extract_handles(key))
            if key in out:
                for piece in _collect_strings(out[key]):
                    handles.update(_extract_handles(piece))
            out[key] = value
        return out

    try:
        data = json.loads(text, object_pairs_hook=_pairs_hook)
    except json.JSONDecodeError as exc:
        raise ValueError(f"legacy_diary_invalid_json:{rel_path}") from exc
    for piece in _collect_strings(data):
        handles.update(_extract_handles(piece))
    return handles


def extract_handles_from_text(rel_path: str, text: str) -> Set[str]:
    """Extract source#id handles, decoding JSON keys and values first."""
    if rel_path.lower().endswith(".json"):
        return _extract_json_handles(rel_path, text)
    return _extract_handles(text)


def _sanitize_timeline_json(
    rel_path: str, text: str, conflicting_handles: Set[str]
) -> Tuple[bytes, int, Dict[str, int]]:
    dup_handles: Set[str] = set()

    def _pairs_hook(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        for key, value in pairs:
            if key in out:
                if isinstance(key, str):
                    dup_handles.update(_extract_handles(key))
                for piece in _collect_strings(out[key]):
                    dup_handles.update(_extract_handles(piece))
                for piece in _collect_strings(value):
                    dup_handles.update(_extract_handles(piece))
            out[key] = value
        return out

    try:
        data = json.loads(text, object_pairs_hook=_pairs_hook)
    except json.JSONDecodeError as exc:
        raise ValueError(f"legacy_diary_unsanitizable_conflict:{rel_path}:invalid_json") from exc
    if dup_handles & conflicting_handles:
        raise ValueError(f"legacy_diary_unsanitizable_conflict:{rel_path}:duplicate_key")
    if not isinstance(data, list):
        raise ValueError(f"legacy_diary_unsanitizable_conflict:{rel_path}:not_a_list")

    kept: List[Any] = []
    omitted_count = 0
    by_source: Dict[str, int] = {}
    for idx, entry in enumerate(data):
        handles: Set[str] = set()
        for piece in _collect_strings(entry):
            handles.update(_extract_handles(piece))
        bad = handles & conflicting_handles
        if not bad:
            kept.append(entry)
            continue
        good = handles - conflicting_handles
        if good:
            raise ValueError(
                f"legacy_diary_mixed_source_entry:{rel_path}:{idx}:{','.join(sorted(bad))}"
            )
        omitted_count += 1
        for handle in sorted(bad):
            by_source[handle] = by_source.get(handle, 0) + 1

    rendered = (json.dumps(kept, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    return rendered, omitted_count, by_source


def _sanitize_session_markdown(
    rel_path: str, text: str, conflicting_handles: Set[str]
) -> Tuple[bytes, int, Dict[str, int]]:
    kept_lines: List[str] = []
    omitted_count = 0
    by_source: Dict[str, int] = {}
    for line_no, line in enumerate(text.splitlines(keepends=True), start=1):
        handles = _extract_handles(line)
        bad = handles & conflicting_handles
        if not bad:
            kept_lines.append(line)
            continue
        good = handles - conflicting_handles
        if good:
            raise ValueError(
                f"legacy_diary_mixed_source_line:{rel_path}:{line_no}:{','.join(sorted(bad))}"
            )
        omitted_count += 1
        for handle in sorted(bad):
            by_source[handle] = by_source.get(handle, 0) + 1

    rendered = "".join(kept_lines).encode("utf-8")
    return rendered, omitted_count, by_source


def sanitize_legacy_file(
    rel_path: str, raw_bytes: bytes, conflicting_handles: Set[str]
) -> Optional[SanitizedFile]:
    """Return a sanitized copy when ``rel_path`` cites conflicting handles.

    Returns ``None`` when the file contains no handles from
    ``conflicting_handles``. Raises ``ValueError`` (fail closed) on mixed
    lines/entries, unsupported file types, malformed ``timeline.json``, or if
    any conflicting handle survives sanitization.
    """
    if not conflicting_handles:
        return None
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"legacy_diary_unreadable_file:{rel_path}") from exc

    hits = extract_handles_from_text(rel_path, text) & conflicting_handles
    if not hits:
        return None

    if rel_path == "timeline.json":
        kind = "timeline_entries"
        sanitized_bytes, omitted_count, by_source = _sanitize_timeline_json(
            rel_path, text, conflicting_handles
        )
    elif rel_path.startswith("sessions/") and rel_path.endswith(".md"):
        kind = "session_lines"
        sanitized_bytes, omitted_count, by_source = _sanitize_session_markdown(
            rel_path, text, conflicting_handles
        )
    else:
        raise ValueError(
            f"legacy_diary_unsanitizable_conflict:{rel_path}:{','.join(sorted(hits))}"
        )

    remaining = extract_handles_from_text(rel_path, sanitized_bytes.decode("utf-8")) & conflicting_handles
    if remaining:
        raise ValueError(
            f"legacy_diary_unsanitizable_conflict:{rel_path}:{','.join(sorted(remaining))}"
        )

    return SanitizedFile(
        rel_path=rel_path,
        kind=kind,
        content=sanitized_bytes,
        source_sha256=sha256_bytes(raw_bytes),
        destination_sha256=sha256_bytes(sanitized_bytes),
        omitted_count=omitted_count,
        omitted_sources=sorted(by_source),
        omitted_by_source=dict(sorted(by_source.items())),
    )


def plan_sanitized_bytes(
    items: Sequence[Tuple[str, bytes]], conflicting_handles: Set[str]
) -> Dict[str, SanitizedFile]:
    """Sanitize verified snapshot bytes in memory before claiming or copying."""
    if not conflicting_handles:
        return {}
    planned: Dict[str, SanitizedFile] = {}
    for rel_path, raw_bytes in items:
        sanitized = sanitize_legacy_file(rel_path, raw_bytes, conflicting_handles)
        if sanitized is not None:
            planned[rel_path] = sanitized
    return planned


def plan_sanitized_files(
    files: Sequence[Tuple[str, Path]], conflicting_handles: Set[str]
) -> Dict[str, SanitizedFile]:
    """Sanitize all affected legacy files in memory before claiming or copying."""
    if not conflicting_handles:
        return {}
    return plan_sanitized_bytes(
        [(rel_path, source.read_bytes()) for rel_path, source in files],
        conflicting_handles,
    )


def verify_sanitized_entry(
    *,
    rel_path: str,
    source_bytes: bytes,
    source_sha256: str,
    destination_sha256: str,
    entry: Dict[str, Any],
    audit: Dict[str, Any],
    manifest_drop: bool,
    manifest_omitted: Set[str],
    live_conflicts: Set[str],
) -> bool:
    """Validate that a sanitized copy differs strictly by proven conflicting handles."""
    raw_entry_handles = entry.get("omitted_sources")
    raw_by_source = entry.get("omitted_by_source")
    raw_count = entry.get("omitted_count")
    if (
        not isinstance(raw_entry_handles, list)
        or not raw_entry_handles
        or any(not isinstance(h, str) or not h.strip() for h in raw_entry_handles)
        or not isinstance(raw_by_source, dict)
        or isinstance(raw_count, bool)
        or not isinstance(raw_count, int)
    ):
        return False
    entry_handles = set(raw_entry_handles)
    expected_kind = "timeline_entries" if rel_path == "timeline.json" else "session_lines"
    if (
        not manifest_drop
        or len(entry_handles) != len(raw_entry_handles)
        or not entry_handles <= manifest_omitted
        or not entry_handles <= live_conflicts
        or source_sha256 != entry.get("source_sha256")
        or audit.get("kind") != expected_kind
        or audit.get("source_sha256") != entry.get("source_sha256")
        or audit.get("destination_sha256") != entry.get("sha256")
        or audit.get("omitted_count") != raw_count
        or audit.get("omitted_sources") != raw_entry_handles
        or audit.get("omitted_by_source") != raw_by_source
    ):
        return False
    try:
        source_text = source_bytes.decode("utf-8")
        if not (extract_handles_from_text(rel_path, source_text) & live_conflicts) <= entry_handles:
            return False
        expected = sanitize_legacy_file(rel_path, source_bytes, entry_handles)
    except (UnicodeDecodeError, ValueError):
        return False
    return (
        expected is not None
        and destination_sha256 == entry.get("sha256")
        and destination_sha256 == expected.destination_sha256
        and expected.omitted_count == raw_count
        and expected.omitted_sources == raw_entry_handles
        and expected.omitted_by_source == raw_by_source
    )
