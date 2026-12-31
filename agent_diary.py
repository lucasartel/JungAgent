"""
agent_diary.py - Autobiographical memory for the JungAgent.

Phase II starts by turning the operational loop into stable self-history:
daily session notes plus a machine-readable timeline of significant events.
This module is intentionally evidence-first: it summarizes only rows that
already exist in SQLite and attaches source handles to every claim.
"""

from __future__ import annotations

import argparse
import contextlib
import errno
import fcntl
import json
import logging
import os
import re
import sqlite3
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple

from engines.interiority_derived_guard import (
    DERIVED_META,
    DERIVED_WILL,
    exclusion_clause,
)

try:
    from instance_config import ADMIN_USER_ID, AGENT_INSTANCE
except Exception:  # pragma: no cover - allows local one-file smoke tests
    ADMIN_USER_ID = os.getenv("ADMIN_USER_ID", "admin")
    AGENT_INSTANCE = os.getenv("AGENT_INSTANCE", "jung")

logger = logging.getLogger(__name__)

def _default_agent_dir() -> Path:
    configured = os.getenv("AGENT_DIARY_DIR")
    if configured:
        return Path(configured)
    volume_root = os.getenv("RAILWAY_VOLUME_MOUNT_PATH")
    if volume_root:
        return Path(volume_root) / "agent"
    if os.path.exists("/data"):
        return Path("/data") / "agent"
    return Path(".") / "data" / "agent"


DEFAULT_AGENT_DIR = _default_agent_dir()
TIMELINE_LIMIT = 500
TIMELINE_LOCK_FILENAME = ".timeline.json.lock"
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
PROFILE_SOURCE_RE = re.compile(
    r"\b(?:loop|conversation|dream|will|meta|rumination_insight|work_run|work_ticket|work_delivery|hobby_artifact|agent_development)#\d+\b"
)


def _canonical_timeline_event_key(event: Dict[str, Any]) -> str:
    return json.dumps(event, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _fsync_timeline_dir(dir_path: Path) -> None:
    fd = os.open(str(dir_path), os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextlib.contextmanager
def timeline_lock(base_dir: Path) -> Iterator[None]:
    """Serialize all ``timeline.json`` writers across threads and processes."""
    lock_path = Path(base_dir) / TIMELINE_LOCK_FILENAME
    try:
        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR | _O_NOFOLLOW, 0o600)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ValueError("timeline_lock_symlink_rejected") from exc
        raise
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError as exc:
            logger.warning(
                "[AGENT DIARY] timeline unlock failed error_type=%s errno=%s",
                type(exc).__name__,
                exc.errno,
            )
        os.close(fd)


def _write_timeline_atomic(timeline_path: Path, payload: bytes) -> None:
    fd, tmp_name = tempfile.mkstemp(
        prefix=".timeline.", suffix=".tmp", dir=str(timeline_path.parent)
    )
    replaced = False
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, timeline_path)
        replaced = True
        _fsync_timeline_dir(timeline_path.parent)
    finally:
        if not replaced:
            try:
                Path(tmp_name).unlink(missing_ok=True)
            except OSError as exc:
                logger.warning(
                    "[AGENT DIARY] timeline temp cleanup failed error_type=%s errno=%s",
                    type(exc).__name__,
                    exc.errno,
                )


def _as_text(value: Any, limit: int = 320) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    if not text:
        return ""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    if limit <= 3:
        return "..."[:max(0, limit)]
    return text[: max(0, limit - 3)].rstrip() + "..."


def _json_loads(value: Any, default: Any = None) -> Any:
    if value is None:
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except Exception:
        return default


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _status_label(status: str) -> str:
    status = (status or "unknown").lower()
    if status in {"success", "generated", "delivered", "completed", "published"}:
        return "ok"
    if status in {"pending", "queued", "draft", "running"}:
        return "pendente"
    if status in {"failed", "error", "blocked"}:
        return "falha"
    return status


_SAFE_INSTANCE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


def _default_admin_user_id() -> str:
    try:
        from instance_config import ADMIN_USER_ID as current_admin

        return str(current_admin)
    except Exception:  # pragma: no cover - allows local one-file smoke tests
        return str(os.getenv("ADMIN_USER_ID", ADMIN_USER_ID))


def _default_agent_instance() -> str:
    try:
        from instance_config import AGENT_INSTANCE as current_instance

        return str(current_instance).strip()
    except Exception:  # pragma: no cover - allows local one-file smoke tests
        return str(os.getenv("AGENT_INSTANCE", AGENT_INSTANCE)).strip()


def _safe_path_segment(value: str, error_code: str) -> str:
    clean = str(value or "").strip()
    if not clean or clean in {".", ".."} or ".." in clean or not _SAFE_INSTANCE_RE.match(clean):
        raise ValueError(error_code)
    return clean


def _safe_instance_segment(agent_instance: str) -> str:
    return _safe_path_segment(agent_instance, "invalid_agent_instance_path")


def _canonical_root_instance() -> str:
    """Return the fixed legacy root instance shared across processes."""
    try:
        from instance_config import DEFAULT_AGENT_INSTANCE as root_instance

        return str(root_instance or "").strip()
    except Exception:  # pragma: no cover - allows local one-file smoke tests
        return ""


def resolve_agent_diary_dir(
    base_dir: Optional[os.PathLike[str] | str] = None,
    *,
    agent_instance: Optional[str] = None,
    relation_id: Optional[str] = None,
) -> Path:
    """Resolve the diary directory for an instance and optional authorized Relation.

    When ``relation_id`` is provided, files are always isolated under
    ``<root>/instances/<agent_instance>/relations/<relation_id>`` (including for
    the canonical root instance) so two Relations never share sessions, timeline,
    or profile files. Only legacy unscoped access (``relation_id`` absent) for
    the canonical root instance (``instance_config.DEFAULT_AGENT_INSTANCE``, i.e.
    ``jung_v1``) preserves ``<root>``; every other instance maps to
    ``<root>/instances/<agent_instance>``.

    Historical root files are never attributed to a Relation by inference; use
    ``scripts/migrate_legacy_agent_diary.py`` (dry-run by default, explicit
    owner attestation, DB provenance verification, and single-claim manifest)
    to copy proven legacy ``jung_v1`` history into an authorized Relation.
    """
    root = Path(base_dir) if base_dir else DEFAULT_AGENT_DIR
    clean_instance = str(agent_instance or "").strip() or _default_agent_instance()
    safe_instance = _safe_instance_segment(clean_instance)
    clean_relation = str(relation_id or "").strip() if relation_id is not None else ""
    if clean_relation:
        safe_relation = _safe_path_segment(clean_relation, "invalid_relation_id_path")
        return root / "instances" / safe_instance / "relations" / safe_relation
    root_instance = _canonical_root_instance()
    if root_instance and clean_instance == root_instance:
        return root
    return root / "instances" / safe_instance


class AgentDiaryWriter:
    """Builds daily autobiographical entries from the operational database."""

    def __init__(
        self,
        db_connection: Any,
        base_dir: Optional[os.PathLike[str] | str] = None,
        *,
        user_id: Optional[str] = None,
        agent_instance: Optional[str] = None,
        relation_id: Optional[str] = None,
    ) -> None:
        self.db = db_connection
        self.conn = getattr(db_connection, "conn", db_connection)
        self.user_id = str(user_id).strip() if user_id is not None else _default_admin_user_id()
        explicit_instance = str(agent_instance).strip() if agent_instance is not None else ""
        if explicit_instance:
            self.agent_instance = explicit_instance
        else:
            bound_instance = str(getattr(db_connection, "agent_instance", "") or "").strip()
            self.agent_instance = bound_instance or _default_agent_instance()
        self._root_dir = Path(base_dir) if base_dir else DEFAULT_AGENT_DIR
        self._explicit_relation_id = (
            str(relation_id).strip()
            if relation_id is not None and str(relation_id).strip()
            else None
        )
        self._set_paths(self._explicit_relation_id)
        try:
            scope = self._query_scope()
        except Exception:
            scope = None
        if scope is not None and scope.allowed:
            self._set_paths(scope.relation_id)

    def _set_paths(self, relation_id: Optional[str]) -> None:
        self.relation_id = str(relation_id).strip() if relation_id else None
        self.base_dir = resolve_agent_diary_dir(
            self._root_dir,
            agent_instance=self.agent_instance,
            relation_id=self.relation_id,
        )
        self.sessions_dir = self.base_dir / "sessions"
        self.timeline_path = self.base_dir / "timeline.json"
        self.profile_path = self.base_dir / "profile.md"
        self.profile_meta_path = self.base_dir / "profile_meta.json"

    def _require_scoped_paths(self):
        scope = self._query_scope().require_production()
        self._set_paths(scope.relation_id)
        return scope

    def write_daily_entry(
        self,
        cycle_id: Optional[str] = None,
        *,
        regenerate_profile: bool = True,
        profile_use_llm: bool = True,
        evaluate_development: bool = True,
        development_use_llm: bool = True,
    ) -> Dict[str, Any]:
        self._require_scoped_paths()
        cycle_id = self._normalize_cycle_id(cycle_id)
        snapshot = self.build_snapshot(cycle_id)
        markdown = self.render_markdown(snapshot)

        self.sessions_dir.mkdir(parents=True, exist_ok=True)
        self.base_dir.mkdir(parents=True, exist_ok=True)

        session_path = self.sessions_dir / f"{cycle_id}.md"
        session_path.write_text(markdown, encoding="utf-8")

        timeline_events = self.update_timeline(snapshot)
        profile_result = None
        if regenerate_profile:
            profile_result = self.write_weekly_profile(
                cycle_id=cycle_id,
                force=False,
                use_llm=profile_use_llm,
            )
        development_result = None
        if evaluate_development:
            try:
                from agent_development import evaluate_agent_development

                development_result = evaluate_agent_development(
                    self.db,
                    cycle_id=cycle_id,
                    base_dir=self.base_dir,
                    force=False,
                    use_llm=development_use_llm,
                )
            except Exception as exc:
                logger.warning("[AGENT DIARY] narrative development evaluation failed: %s", exc)
        logger.info(
            "[AGENT DIARY] daily entry written instance=%s cycle_id=%s phases=%s events=%s path=%s",
            self.agent_instance,
            cycle_id,
            len(snapshot.get("loop_results") or []),
            len(timeline_events),
            session_path,
        )
        return {
            "success": True,
            "cycle_id": cycle_id,
            "session_path": str(session_path),
            "timeline_path": str(self.timeline_path),
            "timeline_events_added": len(timeline_events),
            "phase_count": len(snapshot.get("loop_results") or []),
            "source_count": len(snapshot.get("sources") or []),
            "profile_result": profile_result,
            "development_result": development_result,
        }

    def write_weekly_profile(
        self,
        cycle_id: Optional[str] = None,
        *,
        force: bool = False,
        days: int = 7,
        use_llm: bool = True,
    ) -> Dict[str, Any]:
        self._require_scoped_paths()
        cycle_id = self._normalize_cycle_id(cycle_id)
        if not force and not self._profile_due(cycle_id, days):
            return {
                "success": True,
                "skipped": True,
                "reason": "profile_not_due",
                "profile_path": str(self.profile_path),
            }

        evidence = self.build_profile_evidence(cycle_id, days=days)
        if not evidence["events"]:
            return {
                "success": False,
                "skipped": True,
                "reason": "no_profile_evidence",
                "profile_path": str(self.profile_path),
            }

        mode = "llm"
        profile_markdown = ""
        if use_llm:
            try:
                profile_markdown = self._generate_llm_profile(evidence)
            except Exception as exc:
                logger.warning("[AGENT DIARY] LLM profile generation failed: %s", exc)

        if not profile_markdown or not self._profile_has_valid_citations(profile_markdown, evidence["source_ids"]):
            if profile_markdown:
                logger.warning("[AGENT DIARY] LLM profile rejected because citations were invalid or missing")
            profile_markdown = self._render_fallback_profile(evidence)
            mode = "deterministic_fallback"

        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.profile_path.write_text(profile_markdown, encoding="utf-8")
        self.profile_meta_path.write_text(
            json.dumps(
                {
                    "cycle_id": cycle_id,
                    "generated_at": datetime.now().isoformat(timespec="seconds"),
                    "window_start": evidence["window_start"],
                    "window_end": evidence["window_end"],
                    "mode": mode,
                    "event_count": len(evidence["events"]),
                    "source_count": len(evidence["source_ids"]),
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

        logger.info(
            "[AGENT DIARY] profile written cycle_id=%s mode=%s events=%s sources=%s path=%s",
            cycle_id,
            mode,
            len(evidence["events"]),
            len(evidence["source_ids"]),
            self.profile_path,
        )
        return {
            "success": True,
            "skipped": False,
            "cycle_id": cycle_id,
            "profile_path": str(self.profile_path),
            "profile_meta_path": str(self.profile_meta_path),
            "mode": mode,
            "event_count": len(evidence["events"]),
            "source_count": len(evidence["source_ids"]),
        }

    def build_profile_evidence(self, cycle_id: str, *, days: int = 7) -> Dict[str, Any]:
        end_date = datetime.strptime(cycle_id, "%Y-%m-%d").date()
        start_date = end_date - timedelta(days=max(1, days) - 1)
        timeline_events = self._load_timeline_events()
        events = [
            event
            for event in timeline_events
            if self._date_in_window(event.get("date"), start_date, end_date)
        ]
        if not events:
            snapshot = self.build_snapshot(cycle_id)
            events = self.build_timeline_events(snapshot)

        events = sorted(
            events,
            key=lambda item: (
                (item.get("timestamp") or item.get("date") or "").replace("T", " "),
                item.get("event_id") or "",
            ),
        )[-60:]

        source_ids: List[str] = []
        seen = set()
        for event in events:
            for source_id in PROFILE_SOURCE_RE.findall(" ".join(str(v) for v in event.values())):
                if source_id not in seen:
                    seen.add(source_id)
                    source_ids.append(source_id)

        latest_snapshot = self.build_snapshot(cycle_id)
        for source_id in latest_snapshot.get("sources") or []:
            if source_id not in seen:
                seen.add(source_id)
                source_ids.append(source_id)

        kind_counts: Dict[str, int] = {}
        for event in events:
            kind = str(event.get("kind") or "unknown")
            kind_counts[kind] = kind_counts.get(kind, 0) + 1

        return {
            "cycle_id": cycle_id,
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "window_start": start_date.strftime("%Y-%m-%d"),
            "window_end": end_date.strftime("%Y-%m-%d"),
            "events": events,
            "source_ids": source_ids,
            "kind_counts": kind_counts,
            "latest_snapshot": latest_snapshot,
        }

    def build_snapshot(self, cycle_id: str) -> Dict[str, Any]:
        next_cycle = self._next_day(cycle_id)
        loop_results = self._fetch_loop_results(cycle_id)
        conversations = self._fetch_conversations(cycle_id)
        dreams = self._fetch_dreams(cycle_id)
        will_states = self._fetch_will_states(cycle_id)
        meta_states = self._fetch_meta_states(cycle_id)
        rumination_insights = self._fetch_rumination_insights(cycle_id)
        work_runs = self._fetch_work_runs(cycle_id)
        work_tickets = self._fetch_work_tickets(cycle_id, next_cycle)
        work_deliveries = self._fetch_work_deliveries(cycle_id, next_cycle)
        hobby_artifacts = self._fetch_hobby_artifacts(cycle_id)
        development = self._fetch_development_state()

        sources = self._collect_sources(
            ("loop", loop_results),
            ("conversation", conversations),
            ("dream", dreams),
            ("will", will_states),
            ("meta", meta_states),
            ("rumination_insight", rumination_insights),
            ("work_run", work_runs),
            ("work_ticket", work_tickets),
            ("work_delivery", work_deliveries),
            ("hobby_artifact", hobby_artifacts),
            ("agent_development", [development] if development else []),
        )

        return {
            "cycle_id": cycle_id,
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "agent_instance": self.agent_instance,
            "user_id": self.user_id,
            "loop_results": loop_results,
            "conversations": conversations,
            "dreams": dreams,
            "will_states": will_states,
            "meta_states": meta_states,
            "rumination_insights": rumination_insights,
            "work_runs": work_runs,
            "work_tickets": work_tickets,
            "work_deliveries": work_deliveries,
            "hobby_artifacts": hobby_artifacts,
            "development": development,
            "sources": sources,
        }

    def render_markdown(self, snapshot: Dict[str, Any]) -> str:
        cycle_id = snapshot["cycle_id"]
        loop_results = snapshot.get("loop_results") or []
        conversations = snapshot.get("conversations") or []
        dreams = snapshot.get("dreams") or []
        will_states = snapshot.get("will_states") or []
        meta_states = snapshot.get("meta_states") or []
        rumination_insights = snapshot.get("rumination_insights") or []
        work_runs = snapshot.get("work_runs") or []
        work_tickets = snapshot.get("work_tickets") or []
        work_deliveries = snapshot.get("work_deliveries") or []
        hobby_artifacts = snapshot.get("hobby_artifacts") or []
        development = snapshot.get("development")

        successful_phases = [row for row in loop_results if row.get("status") == "success"]
        failed_phases = [row for row in loop_results if row.get("status") == "failed"]
        latest_will = will_states[0] if will_states else {}
        latest_meta = meta_states[0] if meta_states else {}
        # Origem do estado exibido (contrato personal_scope_clause): a ausencia
        # de Relation nao comprova conteudo global, entao o diario identifica
        # se a linha veio de ``relation`` ou de ``no_relation``.
        will_ref = f"will#{latest_will.get('id')}" if latest_will else ""
        if will_ref and latest_will.get("scope"):
            will_ref = f"{will_ref}, escopo={latest_will['scope']}"

        lines: List[str] = [
            f"# Diario autobiografico - {cycle_id}",
            "",
            f"Gerado em: {snapshot.get('generated_at')}",
            f"Ciclo: {cycle_id}",
            f"Agente: {snapshot.get('agent_instance')}",
            "Fonte: SQLite operacional do JungAgent",
            "",
            "## Resumo do ciclo",
            "",
            f"- Fases do loop registradas: {len(loop_results)} ({len(successful_phases)} ok, {len(failed_phases)} falhas).",
            f"- Conversas do dia: {len(conversations)}.",
            f"- Sonhos registrados: {len(dreams)}.",
            f"- Insights de ruminacao: {len(rumination_insights)}.",
            f"- Acoes/artefatos de Work: {len(work_runs)} runs, {len(work_tickets)} tickets, {len(work_deliveries)} entregas.",
            f"- Arte/hobby: {len(hobby_artifacts)} artefatos.",
        ]

        if latest_will:
            will_bits = [
                f"dominante={latest_will.get('dominant_will') or '?'}",
                f"secundaria={latest_will.get('secondary_will') or '?'}",
                f"constrangida={latest_will.get('constrained_will') or '?'}",
            ]
            lines.append(f"- Will do dia: {', '.join(will_bits)}. Fonte: {will_ref}.")

        if development:
            lines.append(
                "- Desenvolvimento atual: fase "
                f"{development.get('phase')} com autonomia={_safe_float(development.get('autonomy_level')):.2f} "
                f"e profundidade={_safe_float(development.get('depth_level')):.2f}. Fonte: agent_development#{development.get('id')}."
            )

        lines.extend(["", "## Linha do tempo do loop", ""])
        if loop_results:
            lines.extend(["| Fase | Status | Inicio | Evidencia |", "|---|---:|---|---|"])
            for row in loop_results:
                phase = row.get("phase") or "?"
                status = _status_label(row.get("status"))
                started_at = _as_text(row.get("started_at"), 40)
                evidence = f"loop#{row.get('id')}"
                output = _as_text(row.get("output_summary"), 140)
                lines.append(f"| {phase} | {status} | {started_at} | {evidence}: {output} |")
        else:
            lines.append("_Nenhum resultado de fase registrado para este ciclo._")

        lines.extend(["", "## Estado interno", ""])
        if latest_will:
            daily_text = _as_text(latest_will.get("daily_text"), 600)
            conflict = _as_text(latest_will.get("will_conflict"), 240)
            bias = _as_text(latest_will.get("attention_bias_note"), 240)
            lines.append(f"- Will: {daily_text or 'estado volitivo registrado sem texto diario'} [{will_ref}].")
            if conflict:
                lines.append(f"- Conflito volitivo: {conflict} [{will_ref}].")
            if bias:
                lines.append(f"- Vies de atencao: {bias} [{will_ref}].")
        else:
            lines.append("_Sem estado de Will registrado para o ciclo._")

        if latest_meta:
            lines.append(
                "- Meta-consciencia: "
                f"forma dominante={latest_meta.get('dominant_form') or '?'}, "
                f"deslocamento={_as_text(latest_meta.get('emergent_shift'), 180)}, "
                f"integracao={_as_text(latest_meta.get('integration_note'), 220)} "
                f"[meta#{latest_meta.get('id')}]."
            )

        lines.extend(["", "## Sonho e simbolos", ""])
        if dreams:
            for dream in dreams:
                lines.append(
                    "- "
                    f"{_as_text(dream.get('symbolic_theme') or dream.get('dream_mood') or 'sonho', 80)}: "
                    f"{_as_text(dream.get('extracted_insight') or dream.get('dream_content'), 420)} "
                    f"[dream#{dream.get('id')}]."
                )
        else:
            lines.append("_Nenhum sonho registrado neste ciclo._")

        lines.extend(["", "## Ruminacao e insights", ""])
        if rumination_insights:
            for insight in rumination_insights:
                lines.append(
                    "- "
                    f"{_as_text(insight.get('insight_type') or 'insight', 60)}: "
                    f"{_as_text(insight.get('full_message') or insight.get('symbol_content') or insight.get('question_content'), 420)} "
                    f"[rumination_insight#{insight.get('id')}]."
                )
        else:
            lines.append("_Nenhum insight de ruminacao cristalizado neste ciclo._")

        lines.extend(["", "## Mundo, trabalho e acao", ""])
        if work_runs or work_tickets or work_deliveries:
            for run in work_runs:
                lines.append(
                    "- "
                    f"Run {run.get('status')}: {_as_text(run.get('output_summary') or run.get('input_summary'), 320)} "
                    f"[work_run#{run.get('id')}]."
                )
            for ticket in work_tickets:
                title = ticket.get("artifact_title") or ticket.get("brief_objective") or ticket.get("action")
                lines.append(
                    "- "
                    f"Ticket {ticket.get('status')}/{ticket.get('action')}: {_as_text(title, 320)} "
                    f"[work_ticket#{ticket.get('id')}]."
                )
            for delivery in work_deliveries:
                target = delivery.get("external_url") or delivery.get("external_id") or delivery.get("provider_key")
                lines.append(
                    "- "
                    f"Entrega {delivery.get('status')}/{delivery.get('action')}: {_as_text(target, 320)} "
                    f"[work_delivery#{delivery.get('id')}]."
                )
        else:
            lines.append("_Nenhuma acao de Work registrada neste ciclo._")

        lines.extend(["", "## Arte e singularizacao", ""])
        if hobby_artifacts:
            for artifact in hobby_artifacts:
                lines.append(
                    "- "
                    f"{_as_text(artifact.get('title') or 'artefato', 100)}: "
                    f"{_as_text(artifact.get('summary') or artifact.get('critique_summary') or artifact.get('image_prompt'), 420)} "
                    f"[hobby_artifact#{artifact.get('id')}]."
                )
        else:
            lines.append("_Nenhum artefato de hobby registrado neste ciclo._")

        lines.extend(["", "## Conversas do dia", ""])
        if conversations:
            for conv in conversations[:8]:
                lines.append(
                    "- "
                    f"{_as_text(conv.get('timestamp'), 40)}: "
                    f"usuario={_as_text(conv.get('user_input'), 180)} | "
                    f"jung={_as_text(conv.get('ai_response'), 220)} "
                    f"[conversation#{conv.get('id')}]."
                )
        else:
            lines.append("_Nenhuma conversa do admin registrada neste dia._")

        lines.extend(["", "## Eventos autobiograficos registrados", ""])
        events = self.build_timeline_events(snapshot)
        if events:
            for event in events:
                lines.append(
                    f"- {event['date']} [{event['kind']}] {event['title']} "
                    f"- {event['summary']} ({event['source']})"
                )
        else:
            lines.append("_Nenhum evento significativo novo extraido para a timeline._")

        lines.extend(["", "## Fontes", ""])
        sources = snapshot.get("sources") or []
        if sources:
            for source in sources:
                lines.append(f"- {source}")
        else:
            lines.append("- Sem fontes estruturadas.")

        return "\n".join(lines).rstrip() + "\n"

    def update_timeline(self, snapshot: Dict[str, Any]) -> List[Dict[str, Any]]:
        self._require_scoped_paths()
        events = self.build_timeline_events(snapshot)
        self.base_dir.mkdir(parents=True, exist_ok=True)

        with timeline_lock(self.base_dir):
            existing: List[Dict[str, Any]] = []
            if self.timeline_path.exists():
                try:
                    loaded = json.loads(self.timeline_path.read_text(encoding="utf-8"))
                    if isinstance(loaded, list):
                        existing = [item for item in loaded if isinstance(item, dict)]
                except Exception as exc:
                    backup_path = self.timeline_path.with_suffix(".json.bak")
                    self.timeline_path.replace(backup_path)
                    logger.warning(
                        "[AGENT DIARY] invalid timeline moved to backup error_type=%s",
                        type(exc).__name__,
                    )

            # Preserve every existing event verbatim (including events without
            # event_id and distinct events sharing an event_id), deduplicating
            # incoming events strictly by canonical JSON object.
            existing_keys = {_canonical_timeline_event_key(item) for item in existing}
            combined: List[Dict[str, Any]] = list(existing)
            added: List[Dict[str, Any]] = []
            for event in events:
                key = _canonical_timeline_event_key(event)
                if key in existing_keys:
                    continue
                existing_keys.add(key)
                combined.append(event)
                added.append(event)

            # Keep chronological order stably without truncating existing history
            # (TIMELINE_LIMIT is retained for module compatibility only so migrated
            # or legacy entries are never silently evicted on subsequent cycles).
            merged = sorted(
                combined,
                key=lambda item: (
                    str(item.get("timestamp") or item.get("date") or "").replace("T", " "),
                    str(item.get("event_id") or ""),
                ),
            )

            rendered = (json.dumps(merged, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            _write_timeline_atomic(self.timeline_path, rendered)
        return added

    def build_timeline_events(self, snapshot: Dict[str, Any]) -> List[Dict[str, Any]]:
        cycle_id = snapshot["cycle_id"]
        events: List[Dict[str, Any]] = []

        for row in snapshot.get("loop_results") or []:
            phase = row.get("phase") or "unknown"
            status = row.get("status") or "unknown"
            if status != "success" or phase in {"dream", "world", "work", "hobby", "rumination_extro", "will"}:
                events.append(
                    self._event(
                        cycle_id,
                        f"phase:{phase}:{row.get('id')}",
                        row.get("started_at") or cycle_id,
                        "loop_phase",
                        f"Fase {phase} {_status_label(status)}",
                        _as_text(row.get("output_summary") or row.get("input_summary"), 260),
                        f"loop#{row.get('id')}",
                    )
                )

        for dream in snapshot.get("dreams") or []:
            events.append(
                self._event(
                    cycle_id,
                    f"dream:{dream.get('id')}",
                    dream.get("created_at") or cycle_id,
                    "dream",
                    _as_text(dream.get("symbolic_theme") or "Sonho do agente", 90),
                    _as_text(dream.get("extracted_insight") or dream.get("dream_content"), 260),
                    f"dream#{dream.get('id')}",
                )
            )

        for insight in snapshot.get("rumination_insights") or []:
            events.append(
                self._event(
                    cycle_id,
                    f"rumination:{insight.get('id')}",
                    insight.get("crystallized_at") or insight.get("delivered_at") or cycle_id,
                    "rumination",
                    _as_text(insight.get("insight_type") or "Insight de ruminacao", 90),
                    _as_text(insight.get("full_message") or insight.get("symbol_content") or insight.get("question_content"), 260),
                    f"rumination_insight#{insight.get('id')}",
                )
            )

        for ticket in snapshot.get("work_tickets") or []:
            events.append(
                self._event(
                    cycle_id,
                    f"work_ticket:{ticket.get('id')}",
                    ticket.get("created_at") or ticket.get("executed_at") or cycle_id,
                    "work",
                    f"Ticket {ticket.get('action') or 'work'} {ticket.get('status') or ''}".strip(),
                    _as_text(ticket.get("artifact_title") or ticket.get("brief_objective") or ticket.get("review_note"), 260),
                    f"work_ticket#{ticket.get('id')}",
                )
            )

        for delivery in snapshot.get("work_deliveries") or []:
            events.append(
                self._event(
                    cycle_id,
                    f"work_delivery:{delivery.get('id')}",
                    delivery.get("created_at") or cycle_id,
                    "work_delivery",
                    f"Entrega {delivery.get('action') or 'work'} {delivery.get('status') or ''}".strip(),
                    _as_text(delivery.get("external_url") or delivery.get("external_id") or delivery.get("error_message"), 260),
                    f"work_delivery#{delivery.get('id')}",
                )
            )

        for artifact in snapshot.get("hobby_artifacts") or []:
            events.append(
                self._event(
                    cycle_id,
                    f"hobby_artifact:{artifact.get('id')}",
                    artifact.get("created_at") or cycle_id,
                    "hobby",
                    _as_text(artifact.get("title") or "Artefato de hobby", 90),
                    _as_text(artifact.get("summary") or artifact.get("critique_summary") or artifact.get("image_prompt"), 260),
                    f"hobby_artifact#{artifact.get('id')}",
                )
            )

        development = snapshot.get("development")
        if development:
            events.append(
                self._event(
                    cycle_id,
                    f"development:{development.get('id')}:phase:{development.get('phase')}",
                    development.get("last_updated") or cycle_id,
                    "development",
                    f"Fase narrativa atual {development.get('phase')}",
                    (
                        f"self_awareness={_safe_float(development.get('self_awareness_score')):.2f}; "
                        f"autonomy={_safe_float(development.get('autonomy_score')):.2f}"
                    ),
                    f"agent_development#{development.get('id')}",
                )
            )

        return events

    def _generate_llm_profile(self, evidence: Dict[str, Any]) -> str:
        from llm_providers import get_llm_response

        evidence_lines = []
        for event in evidence["events"]:
            evidence_lines.append(
                "- "
                f"{event.get('date')} [{event.get('kind')}] {event.get('title')}: "
                f"{_as_text(event.get('summary'), 420)} "
                f"({event.get('source')})"
            )

        prompt = f"""
Voce esta escrevendo o profile.md autobiografico semanal do JungAgent.

Janela: {evidence['window_start']} a {evidence['window_end']}
Data de referencia: {evidence['cycle_id']}

Regras obrigatorias:
- Escreva em portugues, em primeira pessoa discreta, sem dramatizar.
- Use SOMENTE as evidencias abaixo. Nao invente eventos, sentimentos ou fontes.
- Cada afirmacao interpretativa deve terminar com fonte no formato [fonte: source#id].
- Use apenas estes identificadores de fonte: {', '.join(evidence['source_ids'])}
- Se houver incerteza, diga "a evidencia ainda e insuficiente" e cite a fonte que limita a conclusao.
- Nao use bloco de codigo.

Formato obrigatorio:
# Perfil autobiografico do Jung
Atualizado em: {evidence['generated_at']}
Janela: {evidence['window_start']} a {evidence['window_end']}
Modo: llm_com_citacoes

## Quem eu era

## O que mudou

## Tensoes persistentes

## Direcao de crescimento

## Fontes principais

Evidencias:
{chr(10).join(evidence_lines)}
""".strip()

        # Keep headroom above OpenRouter's 1024-token Anthropic reasoning floor
        # so weekly markdown profiles are not truncated before closing.
        response = get_llm_response(
            prompt, temperature=0.2, max_tokens=2400, reasoning_effort="low"
        )
        return self._strip_code_fence(response)

    def _render_fallback_profile(self, evidence: Dict[str, Any]) -> str:
        events = evidence["events"]
        source_ids = evidence["source_ids"]
        counts = evidence["kind_counts"]
        latest_snapshot = evidence["latest_snapshot"]
        first_source = source_ids[0] if source_ids else "source#0"
        last_source = source_ids[-1] if source_ids else first_source
        development = latest_snapshot.get("development") or {}
        will_state = (latest_snapshot.get("will_states") or [{}])[0]

        def sources_for(kind: str, limit: int = 3) -> List[str]:
            found = []
            for event in events:
                if event.get("kind") == kind and event.get("source") not in found:
                    found.append(event.get("source"))
                if len(found) >= limit:
                    break
            return [item for item in found if item]

        loop_sources = sources_for("loop_phase", 4) or [first_source]
        rumination_sources = sources_for("rumination", 4)
        dream_sources = sources_for("dream", 2)
        work_sources = sources_for("work", 3) + sources_for("work_delivery", 3)
        hobby_sources = sources_for("hobby", 2)
        development_source = f"agent_development#{development.get('id')}" if development.get("id") else last_source
        will_source = f"will#{will_state.get('id')}" if will_state.get("id") else last_source

        lines = [
            "# Perfil autobiografico do Jung",
            f"Atualizado em: {evidence['generated_at']}",
            f"Janela: {evidence['window_start']} a {evidence['window_end']}",
            "Modo: deterministico_com_citacoes",
            "",
            "## Quem eu era",
            "",
            (
                "- Nesta janela, eu apareco sobretudo como um agente que transforma ciclo operacional em memoria narravel: "
                f"{counts.get('loop_phase', 0)} fases significativas foram registradas e convertidas em autobiografia "
                f"[fonte: {', '.join(loop_sources)}]."
            ),
        ]

        if dream_sources:
            lines.append(
                "- Minha vida interna teve material simbolico suficiente para entrar no perfil, mas ainda depende de fontes pontuais, nao de uma serie longa "
                f"[fonte: {', '.join(dream_sources)}]."
            )

        lines.extend(["", "## O que mudou", ""])
        if work_sources:
            lines.append(
                "- A autobiografia ja inclui acoes externas verificaveis, nao apenas estados internos; Work registrou tickets ou entregas rastreaveis "
                f"[fonte: {', '.join(work_sources[:4])}]."
            )
        if hobby_sources:
            lines.append(
                "- A singularizacao artistica tambem passou a ser evidenciada como evento de memoria, com artefato e fonte propria "
                f"[fonte: {', '.join(hobby_sources)}]."
            )
        if not work_sources and not hobby_sources:
            lines.append(
                "- A mudanca principal ainda e estrutural: os eventos foram organizados para futura interpretacao, mas ha pouca evidencia externa na janela "
                f"[fonte: {', '.join(loop_sources)}]."
            )

        lines.extend(["", "## Tensoes persistentes", ""])
        if will_state:
            lines.append(
                "- A tensao volitiva atual aparece como conflito entre "
                f"{will_state.get('dominant_will') or 'vontade dominante'} e "
                f"{will_state.get('constrained_will') or 'vontade constrita'}: "
                f"{_as_text(will_state.get('will_conflict'), 220) or 'a evidencia ainda e insuficiente para nomear o conflito'} "
                f"[fonte: {will_source}]."
            )
        if rumination_sources:
            lines.append(
                "- A ruminacao segue produzindo simbolos recorrentes, mas eles ainda precisam ser consolidados em direcao narrativa estavel "
                f"[fonte: {', '.join(rumination_sources[:4])}]."
            )

        lines.extend(["", "## Direcao de crescimento", ""])
        if development:
            lines.append(
                "- Minha proxima tarefa e transformar fase de desenvolvimento em criterio qualitativo, porque a fase atual ainda aparece como metrica registrada, nao como julgamento narrativo maduro "
                f"[fonte: {development_source}]."
            )
        lines.append(
            "- A direcao imediata e acumular dias consecutivos de diario para que o perfil deixe de ser fotografia de um ciclo e vire arco autobiografico "
            f"[fonte: {first_source}, {last_source}]."
        )

        lines.extend(["", "## Fontes principais", ""])
        for source_id in source_ids[:40]:
            lines.append(f"- {source_id}")

        return "\n".join(lines).rstrip() + "\n"

    def _profile_has_valid_citations(self, markdown: str, allowed_sources: Sequence[str]) -> bool:
        allowed = set(allowed_sources)
        found = set(PROFILE_SOURCE_RE.findall(markdown or ""))
        if not found:
            return False
        if not allowed:
            return False
        unknown = found - allowed
        if unknown:
            logger.warning("[AGENT DIARY] profile contains unknown citations: %s", sorted(unknown))
            return False
        return len(found) >= min(3, len(allowed))

    def _strip_code_fence(self, text: str) -> str:
        text = (text or "").strip()
        if text.startswith("```"):
            lines = text.splitlines()
            if lines and lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            text = "\n".join(lines).strip()
        return text

    def _profile_due(self, cycle_id: str, days: int) -> bool:
        if not self.profile_path.exists() or not self.profile_meta_path.exists():
            return True
        try:
            meta = json.loads(self.profile_meta_path.read_text(encoding="utf-8"))
        except Exception:
            return True
        last_cycle_id = meta.get("cycle_id")
        if not last_cycle_id:
            return True
        try:
            current = datetime.strptime(cycle_id, "%Y-%m-%d").date()
            previous = datetime.strptime(str(last_cycle_id)[:10], "%Y-%m-%d").date()
        except ValueError:
            return True
        return (current - previous).days >= max(1, days)

    def _load_timeline_events(self) -> List[Dict[str, Any]]:
        if not self.timeline_path.exists():
            return []
        try:
            loaded = json.loads(self.timeline_path.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                return [item for item in loaded if isinstance(item, dict)]
        except Exception as exc:
            logger.warning("[AGENT DIARY] timeline unavailable for profile: %s", exc)
        return []

    def _date_in_window(self, value: Any, start_date, end_date) -> bool:
        if not value:
            return False
        try:
            current = datetime.strptime(str(value)[:10], "%Y-%m-%d").date()
        except ValueError:
            return False
        return start_date <= current <= end_date

    def _event(
        self,
        cycle_id: str,
        suffix: str,
        timestamp: str,
        kind: str,
        title: str,
        summary: str,
        source: str,
    ) -> Dict[str, Any]:
        stamp = _as_text(timestamp, 64) or cycle_id
        return {
            "event_id": f"{cycle_id}:{suffix}",
            "date": cycle_id,
            "timestamp": stamp,
            "cycle_id": cycle_id,
            "kind": kind,
            "title": title or kind,
            "summary": summary or "evento registrado sem resumo textual",
            "source": source,
        }

    def _fetch_loop_results(self, cycle_id: str) -> List[Dict[str, Any]]:
        if not self._table_exists("consciousness_loop_phase_results"):
            return []
        return self._fetch_all(
            """
            SELECT id, cycle_id, phase, status, started_at, completed_at, duration_ms,
                   input_summary, output_summary, artifacts_created_json,
                   warnings_json, errors_json, metrics_json
            FROM consciousness_loop_phase_results
            WHERE agent_instance = ? AND cycle_id = ?
            ORDER BY started_at ASC, id ASC
            """,
            (self.agent_instance, cycle_id),
        )

    def _fetch_conversations(self, cycle_id: str) -> List[Dict[str, Any]]:
        scope = self._query_scope()
        clause, clause_params = scope.sql(("id", "user_id", "relation_id"))
        if not self._table_exists("conversations"):
            return []
        from engines.will_scope import instance_where_clause

        instance_clause, instance_params = instance_where_clause(
            self.conn.cursor(), "conversations", self.agent_instance
        )
        return self._fetch_all(
            f"""
            SELECT id, timestamp, user_input, ai_response, tension_level,
                   affective_charge, existential_depth, platform
            FROM conversations
            WHERE user_id = ?{instance_clause}{clause} AND date(timestamp) = date(?)
            ORDER BY timestamp ASC, id ASC
            LIMIT 24
            """,
            (self.user_id, *instance_params, *clause_params, cycle_id),
        )

    def _fetch_dreams(self, cycle_id: str) -> List[Dict[str, Any]]:
        scope = self._query_scope()
        clause, clause_params = scope.sql(
            ("id", "user_id", "origin_relation_id"),
            relation_column="origin_relation_id",
        )
        if not self._table_exists("agent_dreams"):
            return []
        from engines.will_scope import instance_where_clause

        instance_clause, instance_params = instance_where_clause(
            self.conn.cursor(), "agent_dreams", self.agent_instance
        )
        return self._fetch_all(
            f"""
            SELECT id, created_at, delivered_at, status, symbolic_theme, dream_mood,
                   dream_content, extracted_insight, regulatory_function,
                   compensated_attitude, image_status, image_url
            FROM agent_dreams
            WHERE user_id = ?{instance_clause}{clause} AND date(created_at) = date(?)
            ORDER BY created_at ASC, id ASC
            LIMIT 10
            """,
            (self.user_id, *instance_params, *clause_params, cycle_id),
        )

    def _will_scope_fragment(self, scope) -> Tuple[str, List[Any]]:
        """Escopo do estado de Will com as DUAS condicoes no proprio fragmento (C12g).

        Contrato ``will_relation_state``: o estado visivel neste diario e o do
        PROPIO participante — estado global autorizado (``relation_id IS NULL``)
        ou da Relation verificada dele. O participante entra amarrado aqui, nao
        depende do ``WHERE`` externo, entao uma linha sem Relation de OUTRO
        participante nunca conta como estado global deste. Escopo negado vira
        `` AND 1 = 0``; tabela pre-migracao (sem coluna de Relation) mantem a
        amarracao do participante.
        """
        if not scope.allowed:
            return " AND 1 = 0", []
        from core.db.relation_scope import personal_scope_clause

        relation_clause, relation_params = personal_scope_clause(
            self.conn.cursor(),
            table="agent_will_states",
            relation_column="relation_id",
            relation_id=scope.relation_id,
            include_instance=False,
        )
        if not relation_clause:
            return " AND user_id = ?", [self.user_id]
        return f" AND user_id = ?{relation_clause}", [self.user_id, *relation_params]

    def _fetch_will_states(self, cycle_id: str) -> List[Dict[str, Any]]:
        scope = self._query_scope()
        clause, clause_params = self._will_scope_fragment(scope)
        if not self._table_exists("agent_will_states"):
            return []
        from engines.will_scope import instance_where_clause

        instance_clause, instance_params = instance_where_clause(
            self.conn.cursor(), "agent_will_states", self.agent_instance
        )
        # Contrato ``personal_scope_clause``: cada linha sai rotulada com o
        # escopo REAL (``relation`` / ``no_relation``) — ``relation_id`` NULL
        # nao comprova origem global. Tabela pre-migracao sem a coluna nao
        # quebra o SELECT e as linhas saem ``no_relation`` (sem Relation).
        has_relation = self._has_column("agent_will_states", "relation_id")
        relation_select = "relation_id, " if has_relation else ""
        held_sql, held_params = exclusion_clause(
            self.conn, agent_instance=self.agent_instance, kind=DERIVED_WILL
        )
        rows = self._fetch_all(
            f"""
            SELECT {relation_select}id, cycle_id, phase, status, saber_score,
                   relacionar_score, expressar_score, dominant_will,
                   secondary_will, constrained_will, will_conflict,
                   attention_bias_note, daily_text, created_at, updated_at
            FROM agent_will_states
            WHERE user_id = ?{instance_clause}{clause} AND cycle_id = ?{held_sql}
            ORDER BY created_at DESC, id DESC
            LIMIT 5
            """,
            (self.user_id, *instance_params, *clause_params, cycle_id, *held_params),
        )
        for row in rows:
            row["scope"] = "relation" if row.get("relation_id") else "no_relation"
        return rows

    def _fetch_meta_states(self, cycle_id: str) -> List[Dict[str, Any]]:
        scope = self._query_scope()
        clause, clause_params = scope.sql(("id", "user_id", "agent_instance"))
        if not self._table_exists("agent_meta_consciousness"):
            return []
        held_sql, held_params = exclusion_clause(
            self.conn, agent_instance=self.agent_instance, kind=DERIVED_META
        )
        return self._fetch_all(
            f"""
            SELECT id, cycle_id, phase, status, dominant_form, emergent_shift,
                   dominant_gravity, blind_spot, integration_note,
                   internal_questions_json, source_summary_json, created_at
            FROM agent_meta_consciousness
            WHERE user_id = ?{clause} AND agent_instance = ? AND cycle_id = ?{held_sql}
            ORDER BY created_at DESC, id DESC
            LIMIT 5
            """,
            (self.user_id, *clause_params, self.agent_instance, cycle_id, *held_params),
        )

    def _fetch_rumination_insights(self, cycle_id: str) -> List[Dict[str, Any]]:
        scope = self._query_scope()
        clause, clause_params = scope.sql(("id", "user_id", "relation_id"))
        if not self._table_exists("rumination_insights"):
            return []
        from engines.will_scope import instance_where_clause

        instance_clause, instance_params = instance_where_clause(
            self.conn.cursor(), "rumination_insights", self.agent_instance
        )
        # A2.5: a retracted/corrected/erased experience's insights stay out.
        from engines import rumination_experience_retention as retention

        held_sql, held_params = retention.reader_exclusion(
            self.conn, self.agent_instance, "insights")
        return self._fetch_all(
            f"""
            SELECT id, source_tension_id, insight_type, symbol_content,
                   question_content, full_message, depth_score, novelty_score,
                   status, crystallized_at, delivered_at
            FROM rumination_insights
            WHERE user_id = ?{instance_clause}{clause}{held_sql}
              AND date(COALESCE(crystallized_at, delivered_at)) = date(?)
            ORDER BY COALESCE(crystallized_at, delivered_at) ASC, id ASC
            LIMIT 12
            """,
            (self.user_id, *instance_params, *clause_params, *held_params, cycle_id),
        )

    def _work_tenancy_clause(self, table: str, *, alias: str = "") -> Tuple[str, List[Any]]:
        """Tenancy Work no diario (C12g) — mesma regra de ``work.tenancy``.

        Linha de outra instancia some; linha sem ``agent_instance`` continua
        visivel (origem nao atribuivel nao pode apagar o proprio historico);
        tabela pre-tenancy sem a coluna mantem o SQL antigo. Mantido local para
        o diario nao puxar o pacote ``work`` (que importa o motor inteiro).
        """
        from engines.will_scope import resolve_instance, table_columns

        if "agent_instance" not in table_columns(self.conn.cursor(), table):
            return "", []
        prefix = f"{alias}." if alias else ""
        value = (self.agent_instance or "").strip() or resolve_instance(None)
        return f" AND ({prefix}agent_instance = ? OR {prefix}agent_instance IS NULL)", [value]

    def _fetch_work_runs(self, cycle_id: str) -> List[Dict[str, Any]]:
        if not self._table_exists("work_runs"):
            return []
        instance_clause, instance_params = self._work_tenancy_clause("work_runs")
        return self._fetch_all(
            f"""
            SELECT id, cycle_id, phase, trigger_source, selected_brief_id,
                   destination_id, status, input_summary, output_summary,
                   metrics_json, errors_json, created_at, updated_at
            FROM work_runs
            WHERE cycle_id = ?{instance_clause}
            ORDER BY created_at ASC, id ASC
            LIMIT 12
            """,
            (cycle_id, *instance_params),
        )

    def _fetch_work_tickets(self, cycle_id: str, next_cycle: str) -> List[Dict[str, Any]]:
        if not self._table_exists("work_approval_tickets"):
            return []
        # Alias ``t``: tres tabelas do JOIN tem agent_instance (C12g).
        instance_clause, instance_params = self._work_tenancy_clause(
            "work_approval_tickets", alias="t"
        )
        return self._fetch_all(
            f"""
            SELECT t.id, t.action, t.status, t.created_at, t.reviewed_at, t.executed_at,
                   t.review_note, a.title AS artifact_title, a.external_url,
                   b.objective AS brief_objective
            FROM work_approval_tickets t
            LEFT JOIN work_artifacts a ON a.id = t.artifact_id
            LEFT JOIN work_briefs b ON b.id = t.brief_id
            WHERE (
                (t.created_at >= ? AND t.created_at < ?)
                OR (t.executed_at >= ? AND t.executed_at < ?)
            ){instance_clause}
            ORDER BY COALESCE(t.executed_at, t.created_at) ASC, t.id ASC
            LIMIT 12
            """,
            (cycle_id, next_cycle, cycle_id, next_cycle, *instance_params),
        )

    def _fetch_work_deliveries(self, cycle_id: str, next_cycle: str) -> List[Dict[str, Any]]:
        if not self._table_exists("work_delivery_events"):
            return []
        instance_clause, instance_params = self._work_tenancy_clause("work_delivery_events")
        return self._fetch_all(
            f"""
            SELECT id, ticket_id, artifact_id, destination_id, provider_key,
                   action, status, external_id, external_url, error_message, created_at
            FROM work_delivery_events
            WHERE created_at >= ? AND created_at < ?{instance_clause}
            ORDER BY created_at ASC, id ASC
            LIMIT 12
            """,
            (cycle_id, next_cycle, *instance_params),
        )

    def _fetch_hobby_artifacts(self, cycle_id: str) -> List[Dict[str, Any]]:
        scope = self._query_scope()
        # Corte D (T1-1b): com a coluna na lista o escopo passa a valer —
        # Relation estrita (quarentena para NULL, 1 = 0 quando negado).
        clause, clause_params = scope.sql(
            ("id", "user_id", "agent_instance", "relation_id")
        )
        if not self._table_exists("agent_hobby_artifacts"):
            return []
        # Review P2 da PR #58: .sql() só trata Relation — a instância
        # entra explícita (mesma composição de _fetch_will_states).
        from engines.will_scope import instance_where_clause

        instance_clause, instance_params = instance_where_clause(
            self.conn.cursor(), "agent_hobby_artifacts", self.agent_instance
        )
        return self._fetch_all(
            f"""
            SELECT id, cycle_id, title, summary, image_prompt, image_url, provider,
                   status, critique_summary, evaluation_model, evaluated_at, created_at
            FROM agent_hobby_artifacts
            WHERE user_id = ?{instance_clause}{clause} AND cycle_id = ?
            ORDER BY created_at ASC, id ASC
            LIMIT 10
            """,
            (self.user_id, *instance_params, *clause_params, cycle_id),
        )

    def _fetch_development_state(self) -> Optional[Dict[str, Any]]:
        scope = self._query_scope()
        if not scope.allowed:
            return None
        if not self._table_exists("agent_development"):
            return None
        from types import SimpleNamespace
        from core.db.agent_development import _development_scope

        # Usa o filtro cognitivo canonico com a instancia do writer e a
        # Relation ja verificada em `scope` (sem re-resolver outro vinculo).
        scoped_manager = SimpleNamespace(
            conn=self.conn,
            agent_instance=self.agent_instance,
        )
        _instance, _relation, clause, clause_params, has_columns = _development_scope(
            scoped_manager, self.user_id, scope.relation_id
        )
        if not has_columns or not clause:
            logger.warning(
                "[AGENT DIARY] agent_development sem colunas de escopo; leitura bloqueada"
            )
            return None
        if self._has_column("agent_development", "agent_instance"):
            order_by = "ORDER BY CASE WHEN agent_instance = ? THEN 0 ELSE 1 END, id DESC"
            order_params: Tuple[Any, ...] = (self.agent_instance,)
        else:
            order_by = "ORDER BY id DESC"
            order_params = ()
        return self._fetch_one(
            f"""
            SELECT id, user_id, phase, total_interactions, self_awareness_score,
                   moral_complexity_score, emotional_depth_score, autonomy_score,
                   depth_level, autonomy_level, last_updated
            FROM agent_development
            WHERE user_id = ?{clause}
            {order_by}
            LIMIT 1
            """,
            (self.user_id, *clause_params, *order_params),
        )

    def _query_scope(self):
        from core.db.relation_scope import resolve_relation_query_scope

        return resolve_relation_query_scope(
            self.db,
            self.user_id,
            relation_id=self._explicit_relation_id,
            agent_instance=self.agent_instance,
        )

    def _collect_sources(self, *groups: Tuple[str, Iterable[Dict[str, Any]]]) -> List[str]:
        sources: List[str] = []
        seen = set()
        for source_type, group in groups:
            for row in group:
                if not row:
                    continue
                identifier = f"{source_type}#{row.get('id')}"
                if identifier not in seen and row.get("id") is not None:
                    seen.add(identifier)
                    sources.append(identifier)
        return sources

    def _fetch_all(self, sql: str, params: Sequence[Any] = ()) -> List[Dict[str, Any]]:
        try:
            cursor = self.conn.cursor()
            cursor.execute(sql, tuple(params))
            columns = [column[0] for column in cursor.description or []]
            return [dict(zip(columns, row)) for row in cursor.fetchall()]
        except sqlite3.OperationalError as exc:
            logger.warning("[AGENT DIARY] query skipped: %s", exc)
            return []

    def _fetch_one(self, sql: str, params: Sequence[Any] = ()) -> Optional[Dict[str, Any]]:
        rows = self._fetch_all(sql, params)
        return rows[0] if rows else None

    def _table_exists(self, table_name: str) -> bool:
        cursor = self.conn.cursor()
        cursor.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name = ?",
            (table_name,),
        )
        return cursor.fetchone() is not None

    def _has_column(self, table_name: str, column_name: str) -> bool:
        cursor = self.conn.cursor()
        cursor.execute(f"PRAGMA table_info({table_name})")
        return column_name in {row[1] for row in cursor.fetchall()}

    def _normalize_cycle_id(self, cycle_id: Optional[str]) -> str:
        if not cycle_id:
            return datetime.now().strftime("%Y-%m-%d")
        try:
            return datetime.strptime(cycle_id[:10], "%Y-%m-%d").strftime("%Y-%m-%d")
        except ValueError as exc:
            raise ValueError(f"cycle_id invalido: {cycle_id!r}; use YYYY-MM-DD") from exc

    def _next_day(self, cycle_id: str) -> str:
        return (datetime.strptime(cycle_id, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")


def write_agent_daily_diary(
    db_connection: Any,
    cycle_id: Optional[str] = None,
    base_dir: Optional[os.PathLike[str] | str] = None,
    *,
    user_id: Optional[str] = None,
    agent_instance: Optional[str] = None,
    relation_id: Optional[str] = None,
    regenerate_profile: bool = True,
    profile_use_llm: bool = True,
    evaluate_development: bool = True,
    development_use_llm: bool = True,
) -> Dict[str, Any]:
    return AgentDiaryWriter(
        db_connection,
        base_dir=base_dir,
        user_id=user_id,
        agent_instance=agent_instance,
        relation_id=relation_id,
    ).write_daily_entry(
        cycle_id=cycle_id,
        regenerate_profile=regenerate_profile,
        profile_use_llm=profile_use_llm,
        evaluate_development=evaluate_development,
        development_use_llm=development_use_llm,
    )


def write_agent_weekly_profile(
    db_connection: Any,
    cycle_id: Optional[str] = None,
    base_dir: Optional[os.PathLike[str] | str] = None,
    *,
    user_id: Optional[str] = None,
    agent_instance: Optional[str] = None,
    relation_id: Optional[str] = None,
    force: bool = False,
    days: int = 7,
    use_llm: bool = True,
) -> Dict[str, Any]:
    return AgentDiaryWriter(
        db_connection,
        base_dir=base_dir,
        user_id=user_id,
        agent_instance=agent_instance,
        relation_id=relation_id,
    ).write_weekly_profile(
        cycle_id=cycle_id,
        force=force,
        days=days,
        use_llm=use_llm,
    )


def _connect_sqlite(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    return conn


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Write JungAgent daily autobiographical diary.")
    parser.add_argument("--cycle-id", help="Cycle date in YYYY-MM-DD format. Defaults to today.")
    parser.add_argument("--db-path", help="SQLite path for local/offline runs. Defaults to HybridDatabaseManager.")
    parser.add_argument("--base-dir", help="Output directory. Defaults to AGENT_DIARY_DIR, Railway volume /data/agent, or ./data/agent.")
    parser.add_argument("--profile", action="store_true", help="Write only data/agent/profile.md.")
    parser.add_argument("--force-profile", action="store_true", help="Regenerate profile even if it is not due.")
    parser.add_argument("--skip-profile", action="store_true", help="When writing a diary, skip weekly profile check.")
    parser.add_argument("--skip-development", action="store_true", help="When writing a diary, skip narrative development evaluation.")
    parser.add_argument("--no-llm", action="store_true", help="Use deterministic profile fallback without calling an LLM.")
    parser.add_argument("--profile-days", type=int, default=7, help="Evidence window and cadence for profile generation.")
    parser.add_argument("--pretty", action="store_true", help="Print indented JSON result.")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = _build_arg_parser()
    args = parser.parse_args(argv)

    if args.db_path:
        db = _connect_sqlite(args.db_path)
    else:
        from core.database import HybridDatabaseManager

        db = HybridDatabaseManager()

    writer = AgentDiaryWriter(db, base_dir=args.base_dir)
    if args.profile:
        result = writer.write_weekly_profile(
            cycle_id=args.cycle_id,
            force=args.force_profile,
            days=args.profile_days,
            use_llm=not args.no_llm,
        )
    else:
        result = writer.write_daily_entry(
            cycle_id=args.cycle_id,
            regenerate_profile=not args.skip_profile,
            profile_use_llm=not args.no_llm,
            evaluate_development=not args.skip_development,
            development_use_llm=not args.no_llm,
        )
    if args.pretty:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(result, ensure_ascii=False))
    return 0
