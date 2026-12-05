"""Testes do corte R1a-2: fila de processamento + retry de extração (F-4)."""
from __future__ import annotations

import importlib.util
import json
import os
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]

if "openai" in sys.modules:
    if not hasattr(sys.modules["openai"], "OpenAI"):
        sys.modules["openai"].OpenAI = object
else:
    _oai = type(sys)("openai")
    _oai.OpenAI = object
    sys.modules["openai"] = _oai

from core.db.processing_queue import (  # noqa: E402
    DEFAULT_MAX_ATTEMPTS,
    QUEUE_ATTACHMENT_EXTRACTION,
    claim_due,
    drain,
    enqueue,
    ensure_schema,
    mark_done,
    mark_failed,
    mark_skipped,
    internal_stats,
)


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _make_queue_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE work_project_attachments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id INTEGER NOT NULL,
            filename TEXT,
            stored_path TEXT,
            size_bytes INTEGER,
            mime_type TEXT,
            uploaded_by TEXT,
            extraction_status TEXT DEFAULT 'pending',
            extracted_text TEXT,
            extracted_at DATETIME,
            page_count INTEGER,
            word_count INTEGER,
            org_id TEXT,
            agent_instance TEXT,
            origin_class TEXT,
            origin_relation_id TEXT,
            uploaded_at DATETIME,
            expires_at DATETIME
        )
        """
    )
    conn.commit()
    return conn


class _DB:
    """Envelope mínimo compatível com a API da fila."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self.agent_instance = os.getenv("AGENT_INSTANCE", "test_jung_v0")


def _real_schema_db(tmp_path) -> _DB:
    """DB com o schema CANÔNICO completo (todas as tabelas, inclusive as que
    o ``WorkEngine`` consulta na construção). Fixture mínimo não serve aqui."""
    from core.database import HybridDatabaseManager

    db = HybridDatabaseManager.__new__(HybridDatabaseManager)
    db.conn = sqlite3.connect(str(tmp_path / "real.db"), check_same_thread=False)
    db.conn.row_factory = sqlite3.Row
    import threading

    db._lock = threading.Lock()
    db.agent_instance = os.getenv("AGENT_INSTANCE", "test_jung_v0")
    db._init_sqlite_schema()
    return db


class TestQueueCore:
    def test_enqueue_and_dedupe(self):
        db = _DB(_make_queue_db())
        first = enqueue(db, queue_kind="q", dedupe_key="k1", payload={"a": 1})
        second = enqueue(db, queue_kind="q", dedupe_key="k1", payload={"a": 2})
        assert first is not None
        assert second is None
        assert internal_stats(db, "q") == {"pending": 1}

    def test_claim_is_atomic_and_increments_attempts(self):
        db = _DB(_make_queue_db())
        enqueue(db, queue_kind="q", dedupe_key="k1")
        claimed = claim_due(db, queue_kind="q", now=_now())
        assert len(claimed) == 1
        assert claimed[0]["retry_attempts"] == 1
        # Item em running não é re-claimado.
        again = claim_due(db, queue_kind="q", now=_now())
        assert again == []

    def test_drain_success_marks_done(self):
        db = _DB(_make_queue_db())
        enqueue(db, queue_kind="q", dedupe_key="k1")
        seen = []

        def handler(connection, item):
            seen.append(item["dedupe_key"])
            return {}

        counts = drain(db, queue_kind="q", handler=handler, now=_now())
        assert counts == {"processed": 1, "done": 1, "failed": 0,
                          "exhausted": 0, "skipped": 0, "stale": 0}
        assert seen == ["k1"]
        assert internal_stats(db, "q") == {"done": 1}

    def test_drain_failure_backs_off_then_exhausts(self):
        db = _DB(_make_queue_db())
        enqueue(db, queue_kind="q", dedupe_key="k1", max_attempts=2)

        def handler(connection, item):
            raise RuntimeError("boom")

        # Tentativa 1 → failed com backoff.
        c1 = drain(db, queue_kind="q", handler=handler, now=_now())
        assert c1["failed"] == 1
        row = db.conn.execute(
            "SELECT status, retry_attempts, next_at FROM processing_queue"
        ).fetchone()
        assert row["status"] == "failed"
        assert row["retry_attempts"] == 1
        assert row["next_at"] is not None

        # Antes do backoff não reivindica.
        assert claim_due(db, queue_kind="q", now=_now()) == []

        # Após o backoff, tentativa 2 → exhausted.
        future = _now() + timedelta(hours=1)
        c2 = drain(db, queue_kind="q", handler=handler, now=future)
        assert c2["exhausted"] == 1
        row = db.conn.execute(
            "SELECT status, retry_attempts FROM processing_queue"
        ).fetchone()
        assert row["status"] == "exhausted"
        assert row["retry_attempts"] == 2

    def test_drain_skip_does_not_count_as_failure(self):
        db = _DB(_make_queue_db())
        enqueue(db, queue_kind="q", dedupe_key="k1")

        def handler(connection, item):
            return {"skip": True}

        counts = drain(db, queue_kind="q", handler=handler, now=_now())
        assert counts["skipped"] == 1
        assert counts["failed"] == 0

    def test_mark_failed_missing_item_raises(self):
        db = _DB(_make_queue_db())
        ensure_schema(db)
        with pytest.raises(ValueError, match="processing_queue_item_missing"):
            mark_failed(db, 9999, error="x", expected_attempt=1)

    def test_max_attempts_defaults(self):
        db = _DB(_make_queue_db())
        enqueue(db, queue_kind="q", dedupe_key="k1")
        row = db.conn.execute("SELECT max_attempts FROM processing_queue").fetchone()
        assert row["max_attempts"] == DEFAULT_MAX_ATTEMPTS


class TestExtractionRetryBackfill:
    def test_backfill_enqueues_pending_and_failed(self):
        db = _DB(_make_queue_db())
        now = _now().isoformat()
        db.conn.executemany(
            """
            INSERT INTO work_project_attachments
                (project_id, filename, stored_path, mime_type, extraction_status,
                 agent_instance, origin_class, origin_relation_id, uploaded_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (1, "a.pdf", "/tmp/a.pdf", "application/pdf", "pending",
                 db.agent_instance, "relation_scoped", "rel-A", now),
                (1, "b.pdf", "/tmp/b.pdf", "application/pdf", "failed",
                 db.agent_instance, "relation_scoped", "rel-A", now),
                (1, "c.pdf", "/tmp/c.pdf", "application/pdf", "extracted",
                 db.agent_instance, "relation_scoped", "rel-A", now),
                (1, "d.csv", "/tmp/d.csv", "text/csv", "failed",
                 db.agent_instance, "relation_scoped", "rel-A", now),
            ],
        )
        db.conn.commit()
        retry = _load_module(
            "work.extraction_retry_test", REPO_ROOT / "work" / "extraction_retry.py"
        )
        created = retry.enqueue_pending_extractions(db, table="work_project_attachments")
        # Só PDFs pending/failed (2); extracted e csv ficam de fora.
        assert created == 2
        rows = db.conn.execute(
            "SELECT dedupe_key, origin_relation_id, agent_instance "
            "FROM processing_queue ORDER BY dedupe_key"
        ).fetchall()
        assert [r["dedupe_key"] for r in rows] == [
            "work_project_attachments:1",
            "work_project_attachments:2",
        ]
        # O dono do anexo é copiado — a fila não reclassifica a origem.
        assert all(r["origin_relation_id"] == "rel-A" for r in rows)
        assert all(r["agent_instance"] == db.agent_instance for r in rows)

    def test_backfill_ignores_other_instances(self):
        """P1-1: anexo de OUTRA instância não é enfileirado nem reclassificado."""
        db = _DB(_make_queue_db())
        now = _now().isoformat()
        db.conn.execute(
            """
            INSERT INTO work_project_attachments
                (project_id, filename, stored_path, mime_type, extraction_status,
                 agent_instance, origin_relation_id, uploaded_at)
            VALUES (1, 'b.pdf', '/tmp/b.pdf', 'application/pdf', 'pending',
                    'other_instance', 'rel-B', ?)
            """,
            (now,),
        )
        db.conn.commit()
        retry = _load_module(
            "work.extraction_retry_test", REPO_ROOT / "work" / "extraction_retry.py"
        )
        assert retry.enqueue_pending_extractions(db, table="work_project_attachments") == 0
        assert db.conn.execute("SELECT COUNT(*) FROM processing_queue").fetchone()[0] == 0

    def test_backfill_is_idempotent(self):
        db = _DB(_make_queue_db())
        db.conn.execute(
            """
            INSERT INTO work_project_attachments
                (project_id, stored_path, mime_type, extraction_status, agent_instance)
            VALUES (1, '/tmp/a.pdf', 'application/pdf', 'pending', ?)
            """,
            (db.agent_instance,),
        )
        db.conn.commit()
        retry = _load_module(
            "work.extraction_retry_test", REPO_ROOT / "work" / "extraction_retry.py"
        )
        first = retry.enqueue_pending_extractions(db, table="work_project_attachments")
        second = retry.enqueue_pending_extractions(db, table="work_project_attachments")
        assert first == 1
        assert second == 0

    def test_unknown_table_rejected(self):
        db = _DB(_make_queue_db())
        retry = _load_module(
            "work.extraction_retry_test", REPO_ROOT / "work" / "extraction_retry.py"
        )
        with pytest.raises(ValueError, match="extraction_retry_unknown_table"):
            retry.enqueue_pending_extractions(db, table="users")


class TestExtractionHandler:
    @staticmethod
    def _attach(db, *, status="failed", path="/tmp/r1a2.pdf", exists=True):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        if exists:
            Path(path).write_bytes(b"%PDF-1.4 test")
        cur = db.conn.execute(
            """
            INSERT INTO work_project_attachments
                (project_id, filename, stored_path, mime_type, extraction_status)
            VALUES (1, ?, ?, 'application/pdf', ?)
            """,
            (Path(path).name, path, status),
        )
        db.conn.commit()
        return cur.lastrowid

    def test_handler_extracts_and_completes(self, monkeypatch, tmp_path):
        db = _real_schema_db(tmp_path)
        att_id = self._attach(db)
        retry = _load_module(
            "work.extraction_retry_test", REPO_ROOT / "work" / "extraction_retry.py"
        )

        def fake_extract(self, attachment_id, file_path):
            # Sem gravação: a extração é pura; quem grava é
            # store_project_extraction, sob validação de posse.
            return {
                "status": "extracted",
                "text": "ok",
                "page_count": 3,
                "word_count": 1,
                "error": None,
            }

        from work import WorkEngine

        monkeypatch.setattr(WorkEngine, "extract_project_pdf", fake_extract)
        enqueue(
            db,
            queue_kind=QUEUE_ATTACHMENT_EXTRACTION,
            dedupe_key=f"work_project_attachments:{att_id}",
            payload={
                "table": "work_project_attachments",
                "attachment_id": att_id,
                "stored_path": f"/tmp/r1a2.pdf",
            },
        )
        counts = drain(
            db,
            queue_kind=QUEUE_ATTACHMENT_EXTRACTION,
            handler=retry.handle_attachment_extraction,
            now=_now(),
        )
        assert counts["done"] == 1
        row = db.conn.execute(
            "SELECT extraction_status FROM work_project_attachments WHERE id=?",
            (att_id,),
        ).fetchone()
        assert row["extraction_status"] == "extracted"

    def test_handler_missing_file_raises(self):
        db = _DB(_make_queue_db())
        att_id = self._attach(db, exists=False, path="/tmp/r1a2_missing.pdf")
        retry = _load_module(
            "work.extraction_retry_test", REPO_ROOT / "work" / "extraction_retry.py"
        )
        enqueue(
            db,
            queue_kind=QUEUE_ATTACHMENT_EXTRACTION,
            dedupe_key=f"work_project_attachments:{att_id}",
            payload={
                "table": "work_project_attachments",
                "attachment_id": att_id,
                "stored_path": "/tmp/r1a2_missing.pdf",
            },
        )
        counts = drain(
            db,
            queue_kind=QUEUE_ATTACHMENT_EXTRACTION,
            handler=retry.handle_attachment_extraction,
            now=_now(),
        )
        assert counts["failed"] == 1
        row = db.conn.execute(
            "SELECT status, last_error FROM processing_queue"
        ).fetchone()
        assert row["status"] == "failed"
        assert "extraction_file_missing" in row["last_error"]

    def test_handler_skips_already_extracted(self):
        db = _DB(_make_queue_db())
        att_id = self._attach(db, status="extracted")
        retry = _load_module(
            "work.extraction_retry_test", REPO_ROOT / "work" / "extraction_retry.py"
        )
        enqueue(
            db,
            queue_kind=QUEUE_ATTACHMENT_EXTRACTION,
            dedupe_key=f"work_project_attachments:{att_id}",
            payload={
                "table": "work_project_attachments",
                "attachment_id": att_id,
                "stored_path": "/tmp/r1a2.pdf",
            },
        )
        counts = drain(
            db,
            queue_kind=QUEUE_ATTACHMENT_EXTRACTION,
            handler=retry.handle_attachment_extraction,
            now=_now(),
        )
        assert counts["skipped"] == 1

    def test_handler_skips_deleted_attachment(self):
        db = _DB(_make_queue_db())
        retry = _load_module(
            "work.extraction_retry_test", REPO_ROOT / "work" / "extraction_retry.py"
        )
        enqueue(
            db,
            queue_kind=QUEUE_ATTACHMENT_EXTRACTION,
            dedupe_key="work_project_attachments:4242",
            payload={
                "table": "work_project_attachments",
                "attachment_id": 4242,
                "stored_path": "/tmp/gone.pdf",
            },
        )
        counts = drain(
            db,
            queue_kind=QUEUE_ATTACHMENT_EXTRACTION,
            handler=retry.handle_attachment_extraction,
            now=_now(),
        )
        assert counts["skipped"] == 1

    def test_handler_raises_when_extrator_returns_failed(self, monkeypatch, tmp_path):
        db = _real_schema_db(tmp_path)
        att_id = self._attach(db)
        retry = _load_module(
            "work.extraction_retry_test", REPO_ROOT / "work" / "extraction_retry.py"
        )

        def fake_extract(self, attachment_id, file_path):
            return {
                "status": "failed",
                "text": None,
                "page_count": None,
                "word_count": None,
                "error": "bad pdf",
            }

        from work import WorkEngine

        monkeypatch.setattr(WorkEngine, "extract_project_pdf", fake_extract)
        enqueue(
            db,
            queue_kind=QUEUE_ATTACHMENT_EXTRACTION,
            dedupe_key=f"work_project_attachments:{att_id}",
            payload={
                "table": "work_project_attachments",
                "attachment_id": att_id,
                "stored_path": "/tmp/r1a2.pdf",
            },
        )
        counts = drain(
            db,
            queue_kind=QUEUE_ATTACHMENT_EXTRACTION,
            handler=retry.handle_attachment_extraction,
            now=_now(),
        )
        assert counts["failed"] == 1
        row = db.conn.execute("SELECT last_error FROM processing_queue").fetchone()
        assert "extraction_not_extracted" in row["last_error"]


class TestOrphanDecisions:
    """F-1/F-2: decisões sobre órfãos registradas neste corte (R1a-2)."""

    def _production_sources(self):
        import re

        skip = {"tests", ".venv", "archive", "migrations", "docs", "tmp"}
        insert_re = re.compile(
            r"INSERT\s+(?:OR\s+\w+\s+)?INTO\s+user_milestones", re.I
        )
        # Guarda por linha: DELETE/UPDATE são só plumbing de reset/expurgo,
        # um leitor real traz SELECT na mesma linha do FROM.
        from_re = re.compile(r"\bFROM\s+user_milestones", re.I)
        select_re = re.compile(r"\bSELECT\b", re.I)
        producers, consumers = [], []
        for path in sorted(REPO_ROOT.rglob("*.py")):
            rel = path.relative_to(REPO_ROOT)
            if not rel.parts or rel.parts[0] in skip:
                continue
            src = path.read_text(errors="ignore")
            if insert_re.search(src):
                producers.append(str(rel))
            if any(
                select_re.search(line) and from_re.search(line)
                for line in src.splitlines()
            ):
                consumers.append(str(rel))
        return producers, consumers

    def test_user_milestones_retired_has_no_producer(self):
        """F-1 decidido: aposentar. Um produtor novo quebra esta decisão."""
        producers, consumers = self._production_sources()
        assert producers == [], f"user_milestones ganhou produtor: {producers}"
        assert consumers == [], f"user_milestones ganhou consumidor: {consumers}"

    def test_queue_exists_in_canonical_schema(self):
        from core.db.schema import SchemaDatabaseMixin

        class _Fixture(SchemaDatabaseMixin):
            def __init__(self):
                self.conn = sqlite3.connect(":memory:")

        db = _Fixture()
        db._init_sqlite_schema()
        names = {
            row[0]
            for row in db.conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        assert "processing_queue" in names


class TestMaturationCircuit:
    """F-2: política → inbox → fila (handoff), sem envio externo."""

    @staticmethod
    def _tom_db(tmp_path, instance="test_jung"):
        from core.database import HybridDatabaseManager

        db = HybridDatabaseManager.__new__(HybridDatabaseManager)
        db.conn = sqlite3.connect(str(tmp_path / "maturation.db"), check_same_thread=False)
        db.conn.row_factory = sqlite3.Row
        import threading

        db._lock = threading.Lock()
        db.agent_instance = instance
        db._init_sqlite_schema()
        return db

    def test_policy_defers_reflexive_message(self, tmp_path):
        from engines.theory_of_mind import TheoryOfMindEngine

        db = self._tom_db(tmp_path)
        tom = TheoryOfMindEngine(db, agent_instance="test_jung")
        text = (
            "Como voce ve a relacao entre liberdade e responsabilidade "
            "no seu proprio agir quando ninguem esta olhando?"
        )
        should_defer, threshold, rationale = tom.evaluate_message_maturation_policy(
            user_id="participant-1", message_text=text
        )
        assert should_defer is True
        assert threshold > 0.0
        assert "maturation" in rationale or "deferred" in rationale

    def test_policy_passes_admin_and_short_messages(self, tmp_path):
        import instance_config
        from engines.theory_of_mind import TheoryOfMindEngine

        db = self._tom_db(tmp_path)
        tom = TheoryOfMindEngine(db, agent_instance="test_jung")
        assert tom.evaluate_message_maturation_policy(
            user_id=str(instance_config.ADMIN_USER_ID), message_text="x " * 50
        )[0] is False
        assert tom.evaluate_message_maturation_policy(
            user_id="participant-1", message_text="tudo bem?"
        )[0] is False

    def test_engine_defer_creates_inbox_item(self, tmp_path, monkeypatch):
        from core.config import Config
        from core.engine import JungianEngine

        monkeypatch.setattr(Config, "THEORY_OF_MIND_MATURATION_DEFER_ENABLED", True)
        db = self._tom_db(tmp_path)
        db.register_agent_relation(
            agent_instance="test_jung",
            participant_user_id="participant-1",
            consent_status="granted",
        )
        engine = JungianEngine.__new__(JungianEngine)
        engine.db = db
        text = (
            "Tenho pensado sobre o que significa confiar em alguem depois "
            "de ter sido decepcionado tantas vezes, e queria ouvir voce."
        )
        result = engine._defer_message_to_maturation(
            user_id="participant-1", message=text
        )
        assert result is not None and result["item_id"] > 0
        row = db.conn.execute(
            "SELECT status, inbound_message_text FROM async_maturation_inbox WHERE id = ?",
            (result["item_id"],),
        ).fetchone()
        assert row["status"] == "maturing"
        assert "decepcionado" in row["inbound_message_text"]

    def test_engine_defer_passes_admin(self, tmp_path, monkeypatch):
        import instance_config
        from core.config import Config
        from core.engine import JungianEngine

        monkeypatch.setattr(Config, "THEORY_OF_MIND_MATURATION_DEFER_ENABLED", True)
        db = self._tom_db(tmp_path)
        engine = JungianEngine.__new__(JungianEngine)
        engine.db = db
        assert engine._defer_message_to_maturation(
            user_id=str(instance_config.ADMIN_USER_ID), message="x " * 50
        ) is None

    def test_engine_defer_is_off_by_default(self, tmp_path):
        """Flag desligada (default) = nenhuma interceptação, resposta preservada."""
        from core.config import Config
        from core.engine import JungianEngine

        assert Config.THEORY_OF_MIND_MATURATION_DEFER_ENABLED is False
        db = self._tom_db(tmp_path)
        db.register_agent_relation(
            agent_instance="test_jung",
            participant_user_id="participant-1",
            consent_status="granted",
        )
        engine = JungianEngine.__new__(JungianEngine)
        engine.db = db
        text = (
            "Tenho pensado sobre o que significa confiar em alguem depois "
            "de ter sido decepcionado tantas vezes, e queria ouvir voce."
        )
        assert engine._defer_message_to_maturation(
            user_id="participant-1", message=text
        ) is None
        assert db.conn.execute(
            "SELECT COUNT(*) FROM async_maturation_inbox"
        ).fetchone()[0] == 0

    def test_drain_enqueues_matured_with_relation_stamp(self, tmp_path, monkeypatch):
        from core.db.processing_queue import QUEUE_MATURATION_INBOX

        db = self._tom_db(tmp_path)
        relation_id = db.register_agent_relation(
            agent_instance="test_jung",
            participant_user_id="participant-1",
            consent_status="granted",
        )
        item_id = db.add_maturation_inbox_item(
            agent_instance="test_jung",
            user_id="participant-1",
            inbound_message_text="mensagem reflexiva longa o bastante para maturar",
            relational_threshold=0.30,
            relation_id=relation_id,
        )
        import will_engine

        monkeypatch.setattr(
            will_engine,
            "load_latest_will_state",
            lambda *a, **kw: {"relacionar_score": 0.55},
        )
        drain_mod = _load_module(
            "engines.maturation_drain_test",
            REPO_ROOT / "engines" / "maturation_drain.py",
        )
        result = drain_mod.run_maturation_drain(db)
        assert result["matured"] == 1
        assert result["created"] == 1
        queued = db.conn.execute(
            "SELECT queue_kind, ownership_class, origin_relation_id, payload_json "
            "FROM processing_queue WHERE queue_kind = ?",
            (QUEUE_MATURATION_INBOX,),
        ).fetchone()
        assert queued is not None
        assert queued["ownership_class"] == "relation_private"
        assert queued["origin_relation_id"] == relation_id
        payload = json.loads(queued["payload_json"])
        assert payload["maturation_item_id"] == item_id
        # O envio não aconteceu: a caixa NÃO pode estar 'delivered'.
        inbox = db.conn.execute(
            "SELECT status FROM async_maturation_inbox WHERE id = ?", (item_id,)
        ).fetchone()
        assert inbox["status"] == "maturing"

    def test_drain_keeps_item_maturing_when_will_is_low(self, tmp_path, monkeypatch):
        db = self._tom_db(tmp_path)
        relation_id = db.register_agent_relation(
            agent_instance="test_jung",
            participant_user_id="participant-1",
            consent_status="granted",
        )
        db.add_maturation_inbox_item(
            agent_instance="test_jung",
            user_id="participant-1",
            inbound_message_text="mensagem reflexiva longa o bastante para maturar",
            relational_threshold=0.30,
            relation_id=relation_id,
        )
        import will_engine

        monkeypatch.setattr(
            will_engine,
            "load_latest_will_state",
            lambda *a, **kw: {"relacionar_score": 0.10},
        )
        drain_mod = _load_module(
            "engines.maturation_drain_test",
            REPO_ROOT / "engines" / "maturation_drain.py",
        )
        result = drain_mod.run_maturation_drain(db)
        assert result["matured"] == 0
        assert result["created"] == 0

    def test_drain_is_idempotent(self, tmp_path, monkeypatch):
        db = self._tom_db(tmp_path)
        relation_id = db.register_agent_relation(
            agent_instance="test_jung",
            participant_user_id="participant-1",
            consent_status="granted",
        )
        db.add_maturation_inbox_item(
            agent_instance="test_jung",
            user_id="participant-1",
            inbound_message_text="mensagem reflexiva longa o bastante para maturar",
            relational_threshold=0.30,
            relation_id=relation_id,
        )
        import will_engine

        monkeypatch.setattr(
            will_engine,
            "load_latest_will_state",
            lambda *a, **kw: {"relacionar_score": 0.55},
        )
        drain_mod = _load_module(
            "engines.maturation_drain_test",
            REPO_ROOT / "engines" / "maturation_drain.py",
        )
        first = drain_mod.run_maturation_drain(db)
        second = drain_mod.run_maturation_drain(db)
        assert first["created"] == 1
        assert second["created"] == 0
        assert second["skipped"] == 1

    def test_delivered_only_when_transport_closes(self, tmp_path):
        from core.db.processing_queue import QUEUE_MATURATION_INBOX

        db = self._tom_db(tmp_path)
        relation_id = db.register_agent_relation(
            agent_instance="test_jung",
            participant_user_id="participant-1",
            consent_status="granted",
        )
        item_id = db.add_maturation_inbox_item(
            agent_instance="test_jung",
            user_id="participant-1",
            inbound_message_text="mensagem reflexiva longa o bastante para maturar",
            relational_threshold=0.30,
            relation_id=relation_id,
        )
        from core.db.processing_queue import enqueue

        queue_id = enqueue(
            db,
            queue_kind=QUEUE_MATURATION_INBOX,
            dedupe_key=f"maturation:{item_id}",
            payload={"maturation_item_id": item_id, "user_id": "participant-1"},
            agent_instance="test_jung",
            ownership_class="relation_private",
            origin_relation_id=relation_id,
        )
        drain_mod = _load_module(
            "engines.maturation_drain_test",
            REPO_ROOT / "engines" / "maturation_drain.py",
        )
        queue_item = db.conn.execute(
            "SELECT * FROM processing_queue WHERE id = ?", (queue_id,)
        ).fetchone()
        queue_item = dict(queue_item)
        queue_item["payload"] = json.loads(queue_item["payload_json"])
        assert drain_mod.mark_delivered_for_queue_item(db, queue_item) is True
        assert db.conn.execute(
            "SELECT status FROM async_maturation_inbox WHERE id = ?", (item_id,)
        ).fetchone()["status"] == "delivered"

    def test_delivered_helper_rejects_item_without_source(self, tmp_path):
        db = self._tom_db(tmp_path)
        drain_mod = _load_module(
            "engines.maturation_drain_test",
            REPO_ROOT / "engines" / "maturation_drain.py",
        )
        with pytest.raises(ValueError, match="maturation_queue_item_missing_source"):
            drain_mod.mark_delivered_for_queue_item(db, {"payload": {}})


class TestP1SchedulerWithRealSchema:
    """P1-1/P1-2: o scheduler roda com os schemas REAIS, sem injeção de métodos."""

    def test_backfill_handles_legacy_task_attachments(self, tmp_path):
        """P1-1: work_task_attachments não tem project_id nem colunas de tenancy."""
        db = _real_schema_db(tmp_path)
        now = datetime.now(timezone.utc).isoformat()
        db.conn.execute(
            """
            INSERT INTO work_task_attachments
                (task_id, filename, stored_path, mime_type, extraction_status, uploaded_at)
            VALUES (1, 'legado.pdf', '/tmp/legado.pdf', 'application/pdf', 'failed', ?)
            """,
            (now,),
        )
        db.conn.commit()
        retry = _load_module(
            "work.extraction_retry_test", REPO_ROOT / "work" / "extraction_retry.py"
        )
        created = retry.enqueue_pending_extractions(db, table="work_task_attachments")
        # Sem ``agent_instance`` a tabela não é atribuível: o backfill a pula
        # em vez de classificar por aproximação com a instância do processo.
        assert created == 0
        assert db.conn.execute("SELECT COUNT(*) FROM processing_queue").fetchone()[0] == 0

    def test_backfill_handles_project_attachments_with_tenancy(self, tmp_path):
        db = _real_schema_db(tmp_path)
        now = datetime.now(timezone.utc).isoformat()
        db.conn.execute(
            """
            INSERT INTO work_project_attachments
                (project_id, filename, stored_path, mime_type, extraction_status,
                 agent_instance, origin_class, origin_relation_id, uploaded_at)
            VALUES (1, 'novo.pdf', '/tmp/novo.pdf', 'application/pdf', 'pending',
                    ?, 'relation_scoped', 'rel-A', ?)
            """,
            (db.agent_instance, now),
        )
        db.conn.commit()
        retry = _load_module(
            "work.extraction_retry_test", REPO_ROOT / "work" / "extraction_retry.py"
        )
        assert retry.enqueue_pending_extractions(db, table="work_project_attachments") == 1
        row = db.conn.execute(
            "SELECT origin_relation_id FROM processing_queue"
        ).fetchone()
        assert row["origin_relation_id"] == "rel-A"

    def test_full_round_uses_work_engine_not_db(self, tmp_path, monkeypatch):
        """P1-2: o handler usa WorkEngine; o banco real não tem o extrator."""
        from work import WorkEngine

        db = _real_schema_db(tmp_path)
        assert not hasattr(db, "_extract_and_store_project_pdf")

        pdf = tmp_path / "doc.pdf"
        pdf.write_bytes(b"%PDF-1.4 fake")
        db.conn.execute(
            """
            INSERT INTO work_project_attachments
                (project_id, filename, stored_path, mime_type, extraction_status,
                 agent_instance)
            VALUES (1, 'doc.pdf', ?, 'application/pdf', 'failed', ?)
            """,
            (str(pdf), db.agent_instance),
        )
        db.conn.commit()
        att_id = db.conn.execute(
            "SELECT id FROM work_project_attachments"
        ).fetchone()[0]

        retry = _load_module(
            "work.extraction_retry_test", REPO_ROOT / "work" / "extraction_retry.py"
        )
        # Substitui a extração do WorkEngine (não do banco) por um fake.
        calls = {}

        def fake_extract(self, attachment_id, file_path):
            calls["obj"] = type(self).__name__
            return {
                "status": "extracted",
                "text": "ok",
                "page_count": 1,
                "word_count": 1,
                "error": None,
            }

        monkeypatch.setattr(WorkEngine, "extract_project_pdf", fake_extract)
        result = retry.run_extraction_retry(db, limit=5)
        assert calls["obj"] == "WorkEngine"
        assert result["counts"]["done"] == 1
        assert db.conn.execute(
            "SELECT extraction_status FROM work_project_attachments WHERE id=?",
            (att_id,),
        ).fetchone()[0] == "extracted"

    def test_round_does_not_fail_on_mixed_tables(self, tmp_path):
        """Backfill das duas tabelas + dreno numa única rodada."""
        db = _real_schema_db(tmp_path)
        now = datetime.now(timezone.utc).isoformat()
        db.conn.execute(
            """
            INSERT INTO work_task_attachments
                (task_id, filename, stored_path, mime_type, extraction_status, uploaded_at)
            VALUES (1, 'a.pdf', '/tmp/a.pdf', 'application/pdf', 'failed', ?)
            """,
            (now,),
        )
        db.conn.execute(
            """
            INSERT INTO work_project_attachments
                (project_id, filename, stored_path, mime_type, extraction_status,
                 agent_instance, uploaded_at)
            VALUES (1, 'b.pdf', '/tmp/b.pdf', 'application/pdf', 'pending', ?, ?)
            """,
            (db.agent_instance, now),
        )
        db.conn.commit()
        retry = _load_module(
            "work.extraction_retry_test", REPO_ROOT / "work" / "extraction_retry.py"
        )
        # Arquivos inexistentes → falha operacional, mas a rodada NÃO interrompe.
        # A tabela legada de tarefas é pulada (sem instância atribuível).
        result = retry.run_extraction_retry(db, limit=10)
        assert result["backfilled"]["work_task_attachments"] == 0
        assert result["backfilled"]["work_project_attachments"] == 1
        assert result["counts"]["failed"] == 1
        stats_now = internal_stats(db, QUEUE_ATTACHMENT_EXTRACTION)
        assert stats_now.get("failed") == 1


class TestP1InterruptedAndSkip:
    """P1-3: claim interrompido é recuperado; skip vira destino terminal."""

    def test_interrupted_running_item_is_recovered(self):
        db = _DB(_make_queue_db())
        enqueue(db, queue_kind="q", dedupe_key="k1")
        claimed = claim_due(db, queue_kind="q", now=_now())
        assert len(claimed) == 1
        assert claimed[0]["status"] == "running"

        # Imediatamente depois do claim: não reivindica (dentro do backoff).
        assert claim_due(db, queue_kind="q", now=_now()) == []

        # Processo morreu; após o backoff o item volta a ficar elegível.
        later = _now() + timedelta(hours=1)
        recovered = claim_due(db, queue_kind="q", now=later)
        assert len(recovered) == 1
        assert recovered[0]["retry_attempts"] == 2

    def test_interrupted_on_last_attempt_exhausts_not_hangs(self):
        """P2-3: interrupção na ÚLTIMA tentativa não deixa ``running`` eterno."""
        db = _DB(_make_queue_db())
        enqueue(db, queue_kind="q", dedupe_key="k1", max_attempts=1)
        claimed = claim_due(db, queue_kind="q", now=_now())
        assert len(claimed) == 1
        row = db.conn.execute(
            "SELECT status, retry_attempts FROM processing_queue"
        ).fetchone()
        assert row["status"] == "running"
        assert row["retry_attempts"] == 1

        # Processo morreu. Depois do backoff a seleção jamais alcançaria o
        # item (attempts == max): a reconciliação o move para ``exhausted``.
        later = _now() + timedelta(hours=1)
        assert claim_due(db, queue_kind="q", now=later) == []
        row = db.conn.execute(
            "SELECT status, last_error, next_at FROM processing_queue"
        ).fetchone()
        assert row["status"] == "exhausted"
        assert row["last_error"] == "interrupted_attempts_exhausted"
        assert row["next_at"] is None

    def test_interrupted_item_exhausts_instead_of_hanging(self):
        db = _DB(_make_queue_db())
        enqueue(db, queue_kind="q", dedupe_key="k1", max_attempts=2)
        claim_due(db, queue_kind="q", now=_now())
        later = _now() + timedelta(hours=1)
        claim_due(db, queue_kind="q", now=later)
        row = db.conn.execute(
            "SELECT status, retry_attempts FROM processing_queue"
        ).fetchone()
        # Segunda tentativa consumida; item segue running até finalizar.
        assert row["retry_attempts"] == 2
        # Sem tentativas restantes: não há novo claim e não fica pendurado.
        assert claim_due(db, queue_kind="q", now=_now() + timedelta(days=1)) == []
        row = db.conn.execute(
            "SELECT status, last_error FROM processing_queue"
        ).fetchone()
        assert row["status"] == "exhausted"
        assert row["last_error"] == "interrupted_attempts_exhausted"

    def test_skip_finalizes_item_as_terminal(self):
        db = _DB(_make_queue_db())
        enqueue(db, queue_kind="q", dedupe_key="k1")

        def handler(connection, item):
            return {"skip": True}

        counts = drain(db, queue_kind="q", handler=handler, now=_now())
        assert counts["skipped"] == 1
        row = db.conn.execute(
            "SELECT status, next_at, last_error FROM processing_queue"
        ).fetchone()
        # Terminal: não volta a running nem gera retry.
        assert row["status"] == "skipped"
        assert row["next_at"] is None
        assert row["last_error"] is None
        assert claim_due(db, queue_kind="q", now=_now() + timedelta(days=1)) == []

    def test_skipped_item_is_not_reprocessed_by_backfill(self):
        db = _DB(_make_queue_db())
        enqueue(db, queue_kind="q", dedupe_key="k1")
        drain(db, queue_kind="q", handler=lambda c, i: {"skip": True}, now=_now())
        # Dedupe: não nasce outro item para a mesma chave.
        assert enqueue(db, queue_kind="q", dedupe_key="k1") is None
        assert internal_stats(db, "q") == {"skipped": 1}

    def test_stale_executor_cannot_overwrite_newer_result(self):
        """P1-2: finalização de executor antigo é rejeitada."""
        db = _DB(_make_queue_db())
        enqueue(db, queue_kind="q", dedupe_key="k1")

        # Executor A reivindica (tentativa 1) e fica lento.
        executor_a = claim_due(db, queue_kind="q", now=_now())
        assert executor_a[0]["retry_attempts"] == 1

        # O claim de A vence; executor B reivindica (tentativa 2) e conclui.
        later = _now() + timedelta(hours=1)
        executor_b = claim_due(db, queue_kind="q", now=later)
        assert executor_b[0]["retry_attempts"] == 2
        assert mark_done(
            db, executor_b[0]["id"], expected_attempt=executor_b[0]["retry_attempts"]
        ) is True

        row = db.conn.execute("SELECT status FROM processing_queue").fetchone()
        assert row["status"] == "done"

        # Executor A (tentativa 1) agora registra uma falha: no-op.
        state = mark_failed(
            db, executor_a[0]["id"], error="late failure",
            expected_attempt=executor_a[0]["retry_attempts"],
        )
        assert state["status"] == "stale"
        row = db.conn.execute(
            "SELECT status, last_error FROM processing_queue"
        ).fetchone()
        assert row["status"] == "done"
        assert row["last_error"] is None

    def test_stale_executor_skip_is_rejected(self):
        db = _DB(_make_queue_db())
        enqueue(db, queue_kind="q", dedupe_key="k1")
        executor_a = claim_due(db, queue_kind="q", now=_now())
        later = _now() + timedelta(hours=1)
        executor_b = claim_due(db, queue_kind="q", now=later)
        assert mark_done(
            db, executor_b[0]["id"], expected_attempt=executor_b[0]["retry_attempts"]
        ) is True
        assert mark_skipped(
            db, executor_a[0]["id"], expected_attempt=executor_a[0]["retry_attempts"]
        ) is False
        row = db.conn.execute("SELECT status FROM processing_queue").fetchone()
        assert row["status"] == "done"

    def test_drain_counts_stale_finalizations(self):
        db = _DB(_make_queue_db())
        enqueue(db, queue_kind="q", dedupe_key="k1")
        moment = _now() + timedelta(hours=2)

        def slow_then_fail(connection, item):
            # Enquanto o handler de A roda, o claim de A vence e B reivindica
            # e conclui. Depois A registra uma falha tardia.
            later = moment + timedelta(hours=1)
            other = claim_due(connection, queue_kind="q", now=later)
            if other:
                mark_done(
                    connection,
                    other[0]["id"],
                    expected_attempt=other[0]["retry_attempts"],
                )
            raise RuntimeError("late failure from A")

        counts = drain(db, queue_kind="q", handler=slow_then_fail, now=moment)
        assert counts["stale"] == 1
        assert counts["failed"] == 0
        row = db.conn.execute("SELECT status FROM processing_queue").fetchone()
        assert row["status"] == "done"


class TestAtomicAttachmentAndTerminalStates:
    """P1/P2 da rodada 4: a proteção alcança o ANEXO e os estados terminais."""

    @staticmethod
    def _pdf(tmp_path, name="doc.pdf"):
        pdf = tmp_path / name
        pdf.write_bytes(b"%PDF-1.4 fake")
        return pdf

    def test_overlapping_attempts_cannot_clobber_attachment(self, tmp_path, monkeypatch):
        """Executor antigo não sobrescreve o ANEXO de um mais novo."""
        from work import WorkEngine

        db = _real_schema_db(tmp_path)
        pdf = self._pdf(tmp_path)
        db.conn.execute(
            """
            INSERT INTO work_project_attachments
                (project_id, filename, stored_path, mime_type, extraction_status,
                 agent_instance)
            VALUES (1, 'doc.pdf', ?, 'application/pdf', 'failed', ?)
            """,
            (str(pdf), db.agent_instance),
        )
        db.conn.commit()
        att_id = db.conn.execute(
            "SELECT id FROM work_project_attachments"
        ).fetchone()[0]

        retry = _load_module(
            "work.extraction_retry_test", REPO_ROOT / "work" / "extraction_retry.py"
        )
        enqueue(
            db,
            queue_kind=QUEUE_ATTACHMENT_EXTRACTION,
            dedupe_key=f"work_project_attachments:{att_id}",
            payload={
                "table": "work_project_attachments",
                "attachment_id": att_id,
                "stored_path": str(pdf),
            },
        )

        # Executor A reivindica (tentativa 1) e é lento.
        executor_a = claim_due(db, queue_kind=QUEUE_ATTACHMENT_EXTRACTION, now=_now())
        assert executor_a[0]["retry_attempts"] == 1

        # Claim de A vence; executor B reivindica (tentativa 2) e conclui.
        later = _now() + timedelta(hours=1)
        executor_b = claim_due(db, queue_kind=QUEUE_ATTACHMENT_EXTRACTION, now=later)
        assert executor_b[0]["retry_attempts"] == 2

        good = {
            "status": "extracted",
            "text": "conteudo bom",
            "page_count": 2,
            "word_count": 2,
            "error": None,
        }
        outcome = retry._persist_atomically(
            db,
            queue_item_id=executor_b[0]["id"],
            expected_attempt=executor_b[0]["retry_attempts"],
            table="work_project_attachments",
            attachment_id=att_id,
            result=good,
        )
        assert outcome == "done"

        row = db.conn.execute(
            "SELECT extraction_status, extracted_text FROM work_project_attachments "
            "WHERE id=?",
            (att_id,),
        ).fetchone()
        assert row["extraction_status"] == "extracted"
        assert row["extracted_text"] == "conteudo bom"

        # Executor A agora tenta gravar uma FALHA sobre o anexo: rejeitado.
        bad = {
            "status": "failed",
            "text": None,
            "page_count": None,
            "word_count": None,
            "error": "late failure",
        }
        stale = retry._persist_atomically(
            db,
            queue_item_id=executor_a[0]["id"],
            expected_attempt=executor_a[0]["retry_attempts"],
            table="work_project_attachments",
            attachment_id=att_id,
            result=bad,
        )
        assert stale == "stale"

        row = db.conn.execute(
            "SELECT extraction_status, extracted_text FROM work_project_attachments "
            "WHERE id=?",
            (att_id,),
        ).fetchone()
        # O anexo NÃO foi corrompido pelo executor antigo.
        assert row["extraction_status"] == "extracted"
        assert row["extracted_text"] == "conteudo bom"
        qrow = db.conn.execute("SELECT status FROM processing_queue").fetchone()
        assert qrow["status"] == "done"

    def test_terminal_state_not_overwritten_by_same_attempt(self):
        """P2: ``exhausted`` não volta a ``done`` pela mesma tentativa."""
        db = _DB(_make_queue_db())
        enqueue(db, queue_kind="q", dedupe_key="k1", max_attempts=1)
        claimed = claim_due(db, queue_kind="q", now=_now())
        assert claimed[0]["retry_attempts"] == 1
        # Interrompido na última tentativa → reconciliado para exhausted.
        assert claim_due(db, queue_kind="q", now=_now() + timedelta(hours=1)) == []
        row = db.conn.execute("SELECT status FROM processing_queue").fetchone()
        assert row["status"] == "exhausted"

        # A MESMA tentativa tenta finalizar como done: rejeitado.
        assert mark_done(
            db, claimed[0]["id"], expected_attempt=claimed[0]["retry_attempts"]
        ) is False
        assert mark_skipped(
            db, claimed[0]["id"], expected_attempt=claimed[0]["retry_attempts"]
        ) is False
        state = mark_failed(
            db, claimed[0]["id"], error="late",
            expected_attempt=claimed[0]["retry_attempts"],
        )
        assert state["status"] == "stale"
        row = db.conn.execute("SELECT status FROM processing_queue").fetchone()
        assert row["status"] == "exhausted"

    def test_done_not_overwritten_by_repeat_finalization(self):
        db = _DB(_make_queue_db())
        enqueue(db, queue_kind="q", dedupe_key="k1")
        claimed = claim_due(db, queue_kind="q", now=_now())
        attempt = claimed[0]["retry_attempts"]
        assert mark_done(db, claimed[0]["id"], expected_attempt=attempt) is True
        # Segunda finalização da MESMA tentativa: no-op (já não é running).
        assert mark_done(db, claimed[0]["id"], expected_attempt=attempt) is False
        assert mark_skipped(db, claimed[0]["id"], expected_attempt=attempt) is False
        row = db.conn.execute("SELECT status FROM processing_queue").fetchone()
        assert row["status"] == "done"

    def test_extractor_failure_does_not_touch_attachment(self, monkeypatch, tmp_path):
        """Extrator devolveu failed: nada é gravado no anexo (sem sobrescrita)."""
        from work import WorkEngine

        db = _real_schema_db(tmp_path)
        pdf = self._pdf(tmp_path)
        db.conn.execute(
            """
            INSERT INTO work_project_attachments
                (project_id, filename, stored_path, mime_type, extraction_status,
                 agent_instance, extracted_text)
            VALUES (1, 'doc.pdf', ?, 'application/pdf', 'failed', ?, 'texto anterior')
            """,
            (str(pdf), db.agent_instance),
        )
        db.conn.commit()
        att_id = db.conn.execute(
            "SELECT id FROM work_project_attachments"
        ).fetchone()[0]

        retry = _load_module(
            "work.extraction_retry_test", REPO_ROOT / "work" / "extraction_retry.py"
        )
        item = {
            "id": enqueue(
                db,
                queue_kind=QUEUE_ATTACHMENT_EXTRACTION,
                dedupe_key=f"work_project_attachments:{att_id}",
                payload={
                    "table": "work_project_attachments",
                    "attachment_id": att_id,
                    "stored_path": str(pdf),
                },
            ),
            "retry_attempts": 1,
        }

        def fake_extract(self, attachment_id, file_path):
            return {
                "status": "failed",
                "text": None,
                "page_count": None,
                "word_count": None,
                "error": "bad pdf",
            }

        monkeypatch.setattr(WorkEngine, "extract_project_pdf", fake_extract)
        counts = drain(
            db,
            queue_kind=QUEUE_ATTACHMENT_EXTRACTION,
            handler=retry.handle_attachment_extraction,
            now=_now(),
        )
        assert counts["failed"] == 1
        row = db.conn.execute(
            "SELECT extraction_status, extracted_text FROM work_project_attachments "
            "WHERE id=?",
            (att_id,),
        ).fetchone()
        # O texto pré-existente não foi apagado por uma tentativa que falhou.
        assert row["extraction_status"] == "failed"
        assert row["extracted_text"] == "texto anterior"

    def test_joint_rollback_survives_concurrent_shared_commit(self, tmp_path, monkeypatch):
        """Rollback conjunto (anexo + fila) mesmo com commit na conexão compartilhada.

        Reproduz o cenário do reviewer: o scheduler roda em outra thread e
        ``db.conn`` é compartilhado. Uma outra operação que dê ``commit()`` na
        conexão compartilhada DURANTE a nossa transação confirmaria a gravação
        parcial do anexo — e o rollback posterior não desfaria mais nada:
        anexo ``extracted`` com fila ``running``. Com conexão privada o
        commit alheio não alcança o nosso trabalho.
        """
        from work import WorkEngine

        db = _real_schema_db(tmp_path)
        pdf = tmp_path / "doc.pdf"
        pdf.write_bytes(b"%PDF-1.4 fake")
        db.conn.execute(
            """
            INSERT INTO work_project_attachments
                (project_id, filename, stored_path, mime_type, extraction_status,
                 agent_instance, extracted_text)
            VALUES (1, 'doc.pdf', ?, 'application/pdf', 'failed', ?, 'texto original')
            """,
            (str(pdf), db.agent_instance),
        )
        db.conn.commit()
        att_id = db.conn.execute(
            "SELECT id FROM work_project_attachments"
        ).fetchone()[0]

        retry = _load_module(
            "work.extraction_retry_test", REPO_ROOT / "work" / "extraction_retry.py"
        )
        enqueue(
            db,
            queue_kind=QUEUE_ATTACHMENT_EXTRACTION,
            dedupe_key=f"work_project_attachments:{att_id}",
            payload={
                "table": "work_project_attachments",
                "attachment_id": att_id,
                "stored_path": str(pdf),
            },
        )
        claimed = claim_due(db, queue_kind=QUEUE_ATTACHMENT_EXTRACTION, now=_now())
        item_id = claimed[0]["id"]
        attempt = claimed[0]["retry_attempts"]

        original_store = retry._store_with_cursor

        def store_then_shared_commit(connection, table, attachment_id, result, cursor, engine=None):
            affected = original_store(
                connection, table, attachment_id, result, cursor, engine
            )
            # Outra operação, na MESMA conexão compartilhada, dá commit no
            # meio da nossa transação — é exatamente o risco reportado.
            connection.conn.commit()
            return affected

        monkeypatch.setattr(retry, "_store_with_cursor", store_then_shared_commit)

        # Falha induzida na atualização da fila, DEPOIS da gravação do anexo.
        def boom(value):
            raise RuntimeError("induced queue update failure")

        monkeypatch.setattr(retry, "_iso", boom)

        with pytest.raises(RuntimeError, match="induced queue update failure"):
            retry._persist_atomically(
                db,
                queue_item_id=item_id,
                expected_attempt=attempt,
                table="work_project_attachments",
                attachment_id=att_id,
                result={
                    "status": "extracted",
                    "text": "conteudo novo",
                    "page_count": 1,
                    "word_count": 1,
                    "error": None,
                },
            )

        # Rollback conjunto: nem o anexo nem a fila avançaram.
        row = db.conn.execute(
            "SELECT extraction_status, extracted_text FROM work_project_attachments "
            "WHERE id=?",
            (att_id,),
        ).fetchone()
        assert row["extraction_status"] == "failed"
        assert row["extracted_text"] == "texto original"
        qrow = db.conn.execute(
            "SELECT status FROM processing_queue WHERE id=?", (item_id,)
        ).fetchone()
        assert qrow["status"] == "running"
