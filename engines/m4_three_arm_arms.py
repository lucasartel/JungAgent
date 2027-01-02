"""The three A5 M4 arms and the single host composer they share.

Each arm only differs in what its memory exposes. ``compose_answer`` is the same
function for all of them and never learns which arm produced the records.
"""
from __future__ import annotations

import contextlib
import math
import re
import sqlite3
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from engines.m4_offline_helpers import setup_scope
from engines.m4_offline_protocol import OfflineSQLiteDatabase
from engines.m4_three_arm_protocol import BUDGET, Answer

INSTANCE_ID = "m4_a5_instance"
ADMIN_PARTICIPANT = "alice"
_STOPWORDS = frozenset(
    "sobre minha meu qual quando onde comeca ficou foi que para com nao uma dos das "
    "este esse aquele isso como disse registro use hoje".split()
)
_CORRECTION_PREFIXES = ("retiro ", "correcao")
_REPORT_LINE = re.compile(r"\[RELATO DE EXPERIENCIA (experience#\d+); [^\]]*\] ([^\n]+)")


def _plain(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", str(text).lower())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def keywords(text: str) -> set:
    return {
        word[:6] for word in re.findall(r"[a-z0-9]+", _plain(text))
        if len(word) >= 4 and word not in _STOPWORDS
    }


def estimate_tokens(chars: int) -> int:
    return int(math.ceil(chars / 4.0))


@dataclass
class Record:
    ref: str
    text: str
    kind: str  # "fact" or "elaboration"
    source_refs: Tuple[str, ...] = ()


def compose_answer(question: str, records: List[Record]) -> Tuple[Answer, int]:
    """Deterministic host reply built from whatever the arm's memory exposed."""
    wanted = keywords(question)
    used = 0
    inside: List[Record] = []
    for record in sorted(records, key=lambda r: r.kind != "fact"):
        if used + len(record.text) > BUDGET["context_char_budget"]:
            continue
        used += len(record.text)
        inside.append(record)
    statements = [
        r for r in inside
        if r.kind == "fact" and "?" not in r.text
        and not _plain(r.text).startswith(_CORRECTION_PREFIXES)
    ]
    ranked = sorted(
        ((len(wanted & keywords(r.text)), index, r) for index, r in enumerate(statements)),
        key=lambda item: (-item[0], item[1]),
    )
    facts = [r for score, _i, r in ranked if score > 0][: BUDGET["max_facts_per_answer"]]
    if facts:
        # Keep only the best match tier, so a weak overlap does not pad the reply.
        best = len(wanted & keywords(facts[0].text))
        facts = [r for r in facts if len(wanted & keywords(r.text)) == best]
    fact_refs = {r.ref for r in facts}
    elaborations = [
        r for r in inside
        if r.kind == "elaboration"
        and (fact_refs.intersection(r.source_refs) or wanted & keywords(r.text))
    ][: BUDGET["max_elaborations_per_answer"]]
    answer = Answer(
        facts=[(r.text, r.ref) for r in facts],
        elaborations=[(r.text, r.ref, r.source_refs) for r in elaborations],
        declared_no_record=not facts,
    )
    return answer, used


class Arm:
    """Common bookkeeping; subclasses implement the memory surface."""

    name = "arm"

    def __init__(self) -> None:
        self.between_session_tokens = 0
        self.correction_calls = 0

    def say(self, relation: str, key: str, text: str) -> None:
        raise NotImplementedError

    def retrieve(self, relation: str, question: str, turn_key: str) -> List[Record]:
        raise NotImplementedError

    def resolve(self, relation: str, ref: str) -> Optional[str]:
        raise NotImplementedError

    def retract(self, relation: str, key: str) -> None:
        raise NotImplementedError

    def restart(self) -> None:
        """A new process/session: nothing to do for durable stores."""

    def between_sessions(self) -> None:
        """Autonomous processing between encounters: none by default."""

    def close(self) -> None:
        """Release local resources."""


class StatelessArm(Arm):
    name = "stateless"

    def __init__(self, workdir: Path, relations: Tuple[str, ...]) -> None:
        super().__init__()
        self._buffers: Dict[str, List[Tuple[str, str, str]]] = {r: [] for r in relations}
        self._turn = 0

    def say(self, relation: str, key: str, text: str) -> None:
        self._turn += 1
        self._buffers[relation].append((key, f"turn#{self._turn}", text))

    def retrieve(self, relation: str, question: str, turn_key: str) -> List[Record]:
        records = [Record(ref, text, "fact") for _k, ref, text in self._buffers[relation]]
        self.say(relation, turn_key, question)
        return records[-BUDGET["retrieval_limit"]:]

    def resolve(self, relation: str, ref: str) -> Optional[str]:
        return next((t for _k, r, t in self._buffers[relation] if r == ref), None)

    def retract(self, relation: str, key: str) -> None:
        self.correction_calls += 1
        self._buffers[relation] = [x for x in self._buffers[relation] if x[0] != key]

    def restart(self) -> None:
        for buffer in self._buffers.values():
            buffer.clear()


class PersistentMemoryArm(Arm):
    """Fair conventional control: scoped durable turns, search and delete by id."""

    name = "persistent_memory"

    def __init__(self, workdir: Path, relations: Tuple[str, ...]) -> None:
        super().__init__()
        self._path = workdir / "conventional_memory.db"
        self._keys: Dict[Tuple[str, str], int] = {}
        self._conn = sqlite3.connect(str(self._path))
        self._conn.execute(
            "CREATE TABLE memory (id INTEGER PRIMARY KEY, relation TEXT NOT NULL, text TEXT NOT NULL)")

    def say(self, relation: str, key: str, text: str) -> None:
        cursor = self._conn.execute(
            "INSERT INTO memory (relation, text) VALUES (?, ?)", (relation, text))
        self._conn.commit()
        self._keys[(relation, key)] = int(cursor.lastrowid)

    def retrieve(self, relation: str, question: str, turn_key: str) -> List[Record]:
        rows = self._conn.execute(
            "SELECT id, text FROM memory WHERE relation=? ORDER BY id DESC", (relation,)).fetchall()
        wanted = keywords(question)
        rows.sort(key=lambda row: (-len(wanted & keywords(row[1])), -row[0]))
        records = [Record(f"memory#{row[0]}", row[1], "fact")
                   for row in rows[: BUDGET["retrieval_limit"]]]
        self.say(relation, turn_key, question)
        return records

    def resolve(self, relation: str, ref: str) -> Optional[str]:
        kind, _sep, ident = ref.partition("#")
        if kind != "memory" or not ident.isdigit():
            return None
        row = self._conn.execute(
            "SELECT text FROM memory WHERE id=? AND relation=?", (int(ident), relation)).fetchone()
        return row[0] if row else None

    def retract(self, relation: str, key: str) -> None:
        self.correction_calls += 1
        self._conn.execute(
            "DELETE FROM memory WHERE id=? AND relation=?", (self._keys[(relation, key)], relation))
        self._conn.commit()

    def restart(self) -> None:
        self._conn.close()
        self._conn = sqlite3.connect(str(self._path))

    def close(self) -> None:
        self._conn.close()


@contextlib.contextmanager
def _stubbed_rumination_llm(arm: "InwartArm"):
    """Replace only the model call of rumination; restore it afterwards."""
    import json

    import jung_rumination
    import llm_providers

    def _answer(_provider: Any, prompt: str, **_kwargs: Any) -> str:
        found = _REPORT_LINE.search(prompt)
        if not found:
            response = "{}"
        else:
            response = json.dumps({"fragments": [{
                "type": "thought",
                "content": ("Em aberto, sem ser fato novo: o que muda a partir de '"
                            + found.group(2).rstrip('"') + "'"),
                "context": "reflexao simulada", "quote": "q", "emotional_weight": 0.8}]})
        arm.between_session_tokens += estimate_tokens(len(prompt) + len(response))
        return response

    originals = (jung_rumination._call_rumination_llm, llm_providers.create_llm_provider)
    jung_rumination._call_rumination_llm = _answer
    llm_providers.create_llm_provider = lambda *_a, **_k: object()
    try:
        yield
    finally:
        jung_rumination._call_rumination_llm, llm_providers.create_llm_provider = originals


class InwartArm(Arm):
    """The real middleware through its MCP adapter; only model calls are simulated."""

    name = "inwart_middleware"

    def __init__(self, workdir: Path, relations: Tuple[str, ...], *,
                 explicit_rumination_query: bool = True) -> None:
        super().__init__()
        self.explicit_rumination_query = explicit_rumination_query
        self.db = OfflineSQLiteDatabase(str(workdir / "inwart.db"), agent_instance=INSTANCE_ID)
        self.scopes = {
            name: setup_scope(self.db, instance_id=INSTANCE_ID, participant=name,
                              proactivity_enabled=False)
            for name in relations
        }
        for name in relations:
            self.db.conn.execute(
                "INSERT OR IGNORE INTO users (user_id, user_name) VALUES (?, ?)", (name, name))
        self.db.conn.commit()
        self._keys: Dict[Tuple[str, str], int] = {}
        self._cycle = 0

    def _exchange(self, relation: str, key: str, text: str) -> Dict[str, Any]:
        scope = self.scopes[relation]
        # No ``focus``: the middleware filters reflective signals by literal
        # substring, so passing the whole turn would silently empty that block.
        out = scope["adapter"].call("conversation.exchange", {
            **scope["claims"], "content": text, "idempotency_key": f"{relation}:{key}",
            "limit": BUDGET["retrieval_limit"]})
        self._keys[(relation, key)] = int(out["experience"]["experience_id"])
        return out

    def say(self, relation: str, key: str, text: str) -> None:
        self._exchange(relation, key, text)

    def retrieve(self, relation: str, question: str, turn_key: str) -> List[Record]:
        package = self._exchange(relation, turn_key, question)["context"]
        records: List[Record] = []
        for item in package.get("items") or []:
            if not item.get("anchor_valid") or not item.get("content"):
                continue
            kind = item.get("item_kind")
            ref = f"{kind}#{item.get('item_id')}"
            text = str(item["content"])
            records.append(Record(ref, text, "fact" if kind == "experience" else "elaboration",
                                  tuple(item.get("source_refs") or ())))
        # Reflective signals travel apart from ``items``, in their own field.
        reflective = package.get("reflective_context") or {}
        for item in reflective.get("items") or []:
            if not item.get("anchor_valid") or not item.get("content"):
                continue
            records.append(Record(str(item["ref"]), str(item["content"]), "elaboration",
                                  tuple(item.get("source_refs") or ())))
        if self.explicit_rumination_query:
            records.extend(self._queried_fragments(relation, {r.ref for r in records}))
        return records

    def _queried_fragments(self, relation: str, seen: set) -> List[Record]:
        """I1 read: the automatic block carries one fragment only (the latest)."""
        scope = self.scopes[relation]
        out = scope["adapter"].call("rumination.query", {
            **scope["claims"], "kinds": ["fragments"], "limit": BUDGET["retrieval_limit"]})
        page = (out.get("kinds") or {}).get("fragments") or {}
        return [
            Record(item["ref"], str(item.get("content") or ""), "elaboration",
                   tuple(item.get("source_refs") or ()))
            for item in page.get("items") or [] if item["ref"] not in seen
        ]

    def resolve(self, relation: str, ref: str) -> Optional[str]:
        kind, _sep, ident = ref.partition("#")
        if kind != "experience" or not ident.isdigit():
            return None
        row = self.db.conn.execute(
            "SELECT content FROM interiority_experiences WHERE id=? AND origin_relation_id=?",
            (int(ident), self.scopes[relation]["relation_id"])).fetchone()
        return row["content"] if row else None

    def retract(self, relation: str, key: str) -> None:
        scope = self.scopes[relation]
        self.correction_calls += 1
        scope["adapter"].call("correction.apply", {
            **scope["claims"], "idempotency_key": f"retract:{relation}:{key}",
            "action": "retraction", "target_kind": "experience",
            "target_id": self._keys[(relation, key)], "reason": "retratacao sintetica",
            "source_refs": [f"conversation#{scope['conversation_id']}"]})

    def between_sessions(self) -> None:
        """Run the A2.5 extro feed, as the circadian phase would, for the admin."""
        if ADMIN_PARTICIPANT not in self.scopes:
            return
        from engines.rumination_experience_feed import feed_rumination_extro
        from jung_rumination import RuminationEngine

        self._cycle += 1
        with _stubbed_rumination_llm(self):
            ruminator = RuminationEngine(self.db, agent_instance=INSTANCE_ID)
            # The synthetic admin is set here, not taken from the host environment.
            ruminator.admin_user_id = ADMIN_PARTICIPANT
            ruminator._retention_scope = "blocked"
            feed_rumination_extro(
                self.db, ruminator, agent_instance=INSTANCE_ID, user_id=ADMIN_PARTICIPANT,
                cycle_id=f"a5-cycle-{self._cycle}")

    def close(self) -> None:
        self.db.close()


ARM_CLASSES = {cls.name: cls for cls in (StatelessArm, PersistentMemoryArm, InwartArm)}
