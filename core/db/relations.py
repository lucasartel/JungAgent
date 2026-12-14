"""Persistence for scoped relationships between an agent and participants."""
from __future__ import annotations

import importlib.util
import json
import sys
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

try:
    from core.db.cognitive_ownership import explicit_flag, flag_enabled
except ImportError:  # Same direct-file guard as core/db/knowledge_gaps.py.
    _own_path = Path(__file__).with_name("cognitive_ownership.py")
    _own_spec = importlib.util.spec_from_file_location(
        "cognitive_ownership_for_relations", _own_path
    )
    _own_mod = importlib.util.module_from_spec(_own_spec)
    assert _own_spec.loader is not None
    sys.modules[_own_spec.name] = _own_mod
    _own_spec.loader.exec_module(_own_mod)
    explicit_flag = _own_mod.explicit_flag
    flag_enabled = _own_mod.flag_enabled


RELATION_STATUSES = {"active", "paused", "revoked", "archived"}
CONSENT_STATUSES = {"pending", "granted", "revoked"}


# ---------------------------------------------------------------------------
# Elegibilidade C12g — gate unico de revogacao (leitura/producao de conteudo)
# ---------------------------------------------------------------------------

def is_relation_eligible(relation: Optional[Mapping[str, Any]]) -> bool:
    """Uma Relation so lê/produz conteudo quando ativa e com consentimento concedido.

    Politica C12g unica: status='active' E consent_status='granted'.
    Relation ausente nunca e elegivel (fail-closed).
    """
    if not relation:
        return False
    return (
        relation.get("status") == "active"
        and relation.get("consent_status") == "granted"
    )


def relation_ineligibility_sentinel(relation: Optional[Mapping[str, Any]]) -> str:
    """Sentinel estavel de recusa por estado/consentimento da Relation."""
    data = relation or {}
    return "relation_not_eligible:status=%s,consent=%s" % (
        data.get("status"),
        data.get("consent_status"),
    )


def assert_relation_eligible(relation: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    """Fail-closed: devolve a Relation quando elegivel; senao recusa a execucao."""
    if not is_relation_eligible(relation):
        raise ValueError(relation_ineligibility_sentinel(relation))
    return dict(relation)


def require_eligible_relation(db: Any, relation_id: str) -> Dict[str, Any]:
    """Carrega a Relation pelo id e exige elegibilidade C12g (fail-closed).

    Sem o leitor de Relations disponivel a execucao tambem e recusada:
    elegibilidade nao verificavel nunca e tratada como consentimento.
    """
    reader = getattr(db, "get_agent_relation", None)
    if not callable(reader):
        raise ValueError("consent_gate_unavailable_for_relation_scope")
    relation = reader(str(relation_id))
    return assert_relation_eligible(relation)


# Familias fechadas de sentinela de recusa de escopo/consentimento de
# Relation (C12g). Cobrem os sentinelas emitidos por ``core.db.relations``,
# ``core.db.relation_scope``, ``core.db.conversations``,
# ``engines.participant_files``, ``mem0_memory_adapter`` e os leitores de
# identidade/psicometria/Theory of Mind (``relation_required_for_*``).
SCOPE_SENTINEL_PREFIXES = (
    "relation_not_eligible",
    "relation_scope_required",
    "relation_scope_unavailable",
    "relation_required_for_",
    "relation_file_",
    "consent_gate_unavailable_for_relation_scope",
)


def is_relation_scope_sentinel(error: Any) -> bool:
    """True quando o erro e uma sentinela canonica de escopo/consentimento.

    Aceita a propria excecao ou o texto da sentinela. Entradas invalidas
    (``invalid_participant_file_scope``) e erros de dominio (por exemplo
    ``question_state_*``) ficam fora: so as familias de
    ``SCOPE_SENTINEL_PREFIXES`` sao recusa de escopo, nunca erro generico
    de aplicacao nem permissao concedida por engano.
    """
    text = error if isinstance(error, str) else str(error)
    return text.startswith(SCOPE_SENTINEL_PREFIXES)


def _json_dumps(value: Mapping[str, Any]) -> str:
    return json.dumps(dict(value), ensure_ascii=False, sort_keys=True)


def _json_loads(value: Any) -> Dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    if not value:
        return {}
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _normalize_choice(value: Optional[str], allowed: set[str], field: str, default: str) -> str:
    normalized = (value or default).strip().lower()
    if normalized not in allowed:
        raise ValueError(f"invalid_{field}:{value}")
    return normalized


def _now_iso() -> str:
    return datetime.utcnow().isoformat(timespec="seconds")


class RelationsDatabaseMixin:
    """Mixin for the first multi-participant Relations domain.

    A relation is the explicit scope boundary between one agent instance and
    one participant. Existing user and relational-state data remain untouched;
    later cuts can migrate individual subsystems behind this boundary.
    """

    def _init_relations_schema(self) -> None:
        cursor = self.conn.cursor()
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS agent_relations (
                relation_id TEXT PRIMARY KEY,
                agent_instance TEXT NOT NULL,
                org_id TEXT,
                participant_user_id TEXT NOT NULL,
                participant_kind TEXT NOT NULL DEFAULT 'human',
                relation_type TEXT NOT NULL DEFAULT 'participant',
                role TEXT,
                status TEXT NOT NULL DEFAULT 'active',
                consent_status TEXT NOT NULL DEFAULT 'pending',
                consented_at DATETIME,
                revoked_at DATETIME,
                scope_json TEXT NOT NULL DEFAULT '{}',
                cadence_baseline_hours REAL,
                last_interaction_at DATETIME,
                metadata_json TEXT NOT NULL DEFAULT '{}',
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL,
                UNIQUE(agent_instance, participant_user_id)
            )
            """
        )
        columns = {row[1] for row in cursor.execute("PRAGMA table_info(agent_relations)")}
        if "participant_kind" not in columns:
            cursor.execute(
                "ALTER TABLE agent_relations ADD COLUMN participant_kind TEXT NOT NULL DEFAULT 'human'"
            )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_agent_relations_instance "
            "ON agent_relations(agent_instance, status, updated_at DESC)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_agent_relations_org "
            "ON agent_relations(org_id, agent_instance, status)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_agent_relations_participant "
            "ON agent_relations(participant_user_id, agent_instance)"
        )
        self.conn.commit()

    def register_agent_relation(
        self,
        *,
        agent_instance: str,
        participant_user_id: str,
        participant_kind: str = "human",
        org_id: Optional[str] = None,
        relation_type: str = "participant",
        role: Optional[str] = None,
        status: str = "active",
        consent_status: str = "pending",
        consented_at: Optional[str] = None,
        revoked_at: Optional[str] = None,
        scope: Optional[Mapping[str, Any]] = None,
        cadence_baseline_hours: Optional[float] = None,
        last_interaction_at: Optional[str] = None,
        metadata: Optional[Mapping[str, Any]] = None,
        merge_existing: bool = False,
    ) -> str:
        """Create or update the relation for an instance/participant pair.

        Com ``merge_existing=True`` a fusao de ``scope``/``metadata`` com o
        que ja esta gravado acontece AQUI, dentro da gravacao (leitura sob o
        lock + CAS), nunca contra uma leitura stale feita pela requisicao:
        o ``UPDATE`` so grava se o par ``scope_json``/``metadata_json`` lido
        ainda for o vigente, e em corrida a fusao e refeita contra o estado
        novo (maximo 3 tentativas, ``relation_merge_conflict``). Uma escrita
        concorrente nunca e sobrescrita; a rota passa apenas as chaves da
        propria intencao (ex.: ``memory`` do cockpit, sua fonte)."""
        clean_instance = (agent_instance or "").strip()
        clean_participant = (participant_user_id or "").strip()
        clean_participant_kind = (participant_kind or "human").strip().lower()
        if clean_participant_kind not in {"human", "ai_agent"}:
            raise ValueError("invalid_participant_kind")
        if not clean_instance:
            raise ValueError("agent_instance_required")
        if not clean_participant:
            raise ValueError("participant_user_id_required")
        clean_type = (relation_type or "participant").strip().lower()
        if not clean_type:
            raise ValueError("relation_type_required")
        clean_status = _normalize_choice(status, RELATION_STATUSES, "relation_status", "active")
        clean_consent = _normalize_choice(
            consent_status, CONSENT_STATUSES, "consent_status", "pending"
        )
        relation_id = str(uuid.uuid4())
        now = _now_iso()
        clean_consented_at = consented_at or (now if clean_consent == "granted" else None)
        clean_revoked_at = revoked_at or (
            now if clean_consent == "revoked" or clean_status == "revoked" else None
        )

        with self._lock:
            cursor = self.conn.cursor()
            statement = """
                INSERT INTO agent_relations (
                    relation_id, agent_instance, org_id, participant_user_id, participant_kind,
                    relation_type, role, status, consent_status, consented_at,
                    revoked_at, scope_json, cadence_baseline_hours,
                    last_interaction_at, metadata_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(agent_instance, participant_user_id) DO UPDATE SET
                    org_id = COALESCE(excluded.org_id, agent_relations.org_id),
                    relation_type = excluded.relation_type,
                    participant_kind = excluded.participant_kind,
                    role = COALESCE(excluded.role, agent_relations.role),
                    status = excluded.status,
                    consent_status = excluded.consent_status,
                    consented_at = COALESCE(excluded.consented_at, agent_relations.consented_at),
                    revoked_at = excluded.revoked_at,
                    scope_json = excluded.scope_json,
                    cadence_baseline_hours = COALESCE(
                        excluded.cadence_baseline_hours,
                        agent_relations.cadence_baseline_hours
                    ),
                    last_interaction_at = COALESCE(
                        excluded.last_interaction_at,
                        agent_relations.last_interaction_at
                    ),
                    metadata_json = excluded.metadata_json,
                    updated_at = excluded.updated_at
            """
            if merge_existing:
                # CAS: so grava se o par lido ainda for o vigente (mesma
                # disciplina de review_knowledge_unit na PR #104).
                statement += """
                    WHERE agent_relations.scope_json = ?
                      AND agent_relations.metadata_json = ?
                """
            for _attempt in range(3):
                expected_scope: Optional[str] = None
                expected_metadata: Optional[str] = None
                if merge_existing:
                    cursor.execute(
                        """
                        SELECT scope_json, metadata_json
                        FROM agent_relations
                        WHERE agent_instance = ? AND participant_user_id = ?
                        """,
                        (clean_instance, clean_participant),
                    )
                    current = cursor.fetchone()
                    # O que a rota pediu vence; o resto do que esta gravado
                    # (opt-in, auditoria) entra junto — na leitura vigente.
                    write_scope = {**(_json_loads(current[0]) if current else {}), **(scope or {})}
                    write_metadata = {
                        **(_json_loads(current[1]) if current else {}),
                        **(metadata or {}),
                    }
                    expected_scope = str(current[0]) if current else "{}"
                    expected_metadata = str(current[1]) if current else "{}"
                else:
                    write_scope = dict(scope or {})
                    write_metadata = dict(metadata or {})
                params: List[Any] = [
                    relation_id,
                    clean_instance,
                    (org_id or "").strip() or None,
                    clean_participant,
                    clean_participant_kind,
                    clean_type,
                    (role or "").strip() or None,
                    clean_status,
                    clean_consent,
                    clean_consented_at,
                    clean_revoked_at,
                    _json_dumps(write_scope),
                    cadence_baseline_hours,
                    last_interaction_at,
                    _json_dumps(write_metadata),
                    now,
                    now,
                ]
                if merge_existing:
                    params.extend([expected_scope, expected_metadata])
                cursor.execute(statement, tuple(params))
                if cursor.rowcount:
                    self.conn.commit()
                    break
                # Corrida: outra escrita mudou escopo/metadados entre a
                # leitura e a gravacao. Fecha a transacao vazia e refaz a
                # fusao contra o estado novo — nada do escritor concorrente
                # e sobrescrito.
                self.conn.rollback()
            else:
                raise ValueError("relation_merge_conflict")
            cursor.execute(
                """
                SELECT relation_id
                FROM agent_relations
                WHERE agent_instance = ? AND participant_user_id = ?
                """,
                (clean_instance, clean_participant),
            )
            row = cursor.fetchone()
            resolved_relation_id = str(row[0]) if row else relation_id
            self._bind_legacy_participant_rows(
                agent_instance=clean_instance,
                participant_user_id=clean_participant,
                relation_id=resolved_relation_id,
            )
            self.conn.commit()
            return resolved_relation_id

    def set_relation_scope_flag(
        self,
        *,
        relation_id: str,
        flag: str,
        enabled: bool,
        admin: str,
        history_limit: int = 10,
    ) -> Dict[str, Any]:
        """Alterna uma flag booleana de ``scope`` com auditoria atomica.

        Escritor do opt-in ``global_interiority`` (R1). Leitura, fusao e
        gravacao seguem a mesma disciplina de CAS das revisoes aceitas na
        PR #104: o ``UPDATE`` so grava se ``scope_json`` e ``metadata_json``
        ainda forem os lidos; em corrida o metodo relê e reaplica (maximo 3
        tentativas, ``relation_scope_conflict``) — uma escrita concorrente
        nunca e sobrescrita.

        So ``scope_json``, ``metadata_json`` e ``updated_at`` sao escritos:
        ``consented_at``, ``revoked_at``, status e consentimento ficam como
        estao — alternar o opt-in nunca e uma mudanca de consentimento.

        Idempotente: flag ja no valor pedido devolve ``changed=False`` sem
        gravar nada. Cada mudanca real entra em ``metadata[<flag>_history]``
        (limite ``history_limit``), calculada sobre a leitura vigente, entao
        alternancias concorrentes nao se apagam. Devolve
        ``{"relation": ..., "changed": bool}``.
        """
        clean_relation_id = (relation_id or "").strip()
        if not clean_relation_id:
            raise ValueError("relation_id_required")
        clean_flag = (flag or "").strip()
        if not clean_flag:
            raise ValueError("flag_required")
        history_key = f"{clean_flag}_history"
        limit = max(1, int(history_limit))
        # Entrada pela regra do gate (explicit_flag): bool("false") era
        # True e habilitaria sem querer; string ambigua recusa.
        target = explicit_flag(enabled, param=clean_flag, absent=False)
        from core.db.db_lock import db_lock
        with db_lock(self):
            cursor = self.conn.cursor()
            try:
                for _attempt in range(3):
                    cursor.execute(
                        """
                        SELECT scope_json, metadata_json
                        FROM agent_relations
                        WHERE relation_id = ?
                        """,
                        (clean_relation_id,),
                    )
                    row = cursor.fetchone()
                    if row is None:
                        raise ValueError("relation_not_found")
                    scope = _json_loads(row[0])
                    metadata = _json_loads(row[1])
                    # Leitura pela regra do gate (flag_enabled): valor
                    # legado "false" conta como desligado, nunca como
                    # opt-in — bool("false") era True e o enable virava
                    # "sem alteracao".
                    previous = flag_enabled(scope.get(clean_flag), absent=False)
                    if previous == target:
                        return {
                            "relation": self.get_agent_relation(clean_relation_id),
                            "changed": False,
                        }
                    now = _now_iso()
                    scope[clean_flag] = target
                    history = list(metadata.get(history_key) or [])
                    history.append({
                        "at": now + "Z",
                        "admin": str(admin or "master"),
                        "from": previous,
                        "to": target,
                    })
                    metadata[history_key] = history[-limit:]
                    cursor.execute(
                        """
                        UPDATE agent_relations
                        SET scope_json = ?, metadata_json = ?, updated_at = ?
                        WHERE relation_id = ? AND scope_json = ? AND metadata_json = ?
                        """,
                        (
                            _json_dumps(scope),
                            _json_dumps(metadata),
                            now,
                            clean_relation_id,
                            row[0],
                            row[1],
                        ),
                    )
                    if cursor.rowcount == 1:
                        self.conn.commit()
                        return {
                            "relation": self.get_agent_relation(clean_relation_id),
                            "changed": True,
                        }
                    # Corrida: a escrita concorrente venceu entre o SELECT e
                    # o UPDATE. Fecha a transacao vazia e relê/reaplica contra
                    # o estado novo — nada do outro escritor e perdido.
                    self.conn.rollback()
                raise ValueError("relation_scope_conflict")
            except Exception:
                self.conn.rollback()
                raise

    def resolve_relation_id(
        self,
        *,
        agent_instance: Optional[str] = None,
        participant_user_id: Optional[str] = None,
        relation_id: Optional[str] = None,
    ) -> Optional[str]:
        """Resolve the explicit relation scope while preserving legacy callers."""
        if relation_id:
            relation = self.get_agent_relation(str(relation_id))
            if relation:
                if agent_instance and relation.get("agent_instance") != str(agent_instance):
                    raise ValueError("relation_agent_instance_mismatch")
                if participant_user_id and relation.get("participant_user_id") != str(participant_user_id):
                    raise ValueError("relation_participant_mismatch")
            return str(relation_id)
        if not participant_user_id:
            return None
        instance = agent_instance or getattr(self, "agent_instance", None)
        if not instance:
            try:
                from instance_config import AGENT_INSTANCE
                instance = AGENT_INSTANCE
            except ImportError:
                instance = None
        if not instance:
            return None
        relation = self.get_agent_relation_for_participant(
            agent_instance=str(instance),
            participant_user_id=str(participant_user_id),
        )
        return str(relation["relation_id"]) if relation else None

    def _bind_legacy_participant_rows(
        self,
        *,
        agent_instance: str,
        participant_user_id: str,
        relation_id: str,
    ) -> None:
        """Bind pre-Relations rows to the participant's unique relation."""
        cursor = self.conn.cursor()
        for table in (
            "conversations",
            "user_facts",
            "user_facts_v2",
            "user_patterns",
            "user_milestones",
            "relational_state",
            "rumination_fragments",
            "rumination_tensions",
            "rumination_insights",
            "rumination_log",
        ):
            columns = {row[1] for row in cursor.execute(f"PRAGMA table_info({table})")}
            if "relation_id" not in columns or "user_id" not in columns:
                continue
            if "agent_instance" in columns:
                legacy_filter = (
                    " AND COALESCE(origin_class, '') != 'legacy_unscoped'"
                    if "origin_class" in columns else ""
                )
                cursor.execute(
                    f"""UPDATE {table}
                        SET relation_id = ?
                        WHERE user_id = ? AND relation_id IS NULL
                          AND agent_instance = ?{legacy_filter}""",
                    (relation_id, participant_user_id, agent_instance),
                )
            else:
                # A table without an instance stamp cannot prove that its
                # historical rows belong to this Relation. Keep them quarantined.
                continue

    def get_agent_relation(self, relation_id: str) -> Optional[Dict[str, Any]]:
        from core.db.db_lock import db_lock
        with db_lock(self):
            cursor = self.conn.cursor()
            cursor.execute(
                "SELECT * FROM agent_relations WHERE relation_id = ? LIMIT 1",
                ((relation_id or "").strip(),),
            )
            row = cursor.fetchone()
        return self._agent_relation_row_to_dict(row) if row else None

    def get_agent_relation_for_participant(
        self, *, agent_instance: str, participant_user_id: str
    ) -> Optional[Dict[str, Any]]:
        cursor = self.conn.cursor()
        cursor.execute(
            """
            SELECT * FROM agent_relations
            WHERE agent_instance = ? AND participant_user_id = ?
            LIMIT 1
            """,
            (agent_instance, participant_user_id),
        )
        row = cursor.fetchone()
        return self._agent_relation_row_to_dict(row) if row else None

    def list_agent_relations(
        self,
        *,
        agent_instance: str,
        org_id: Optional[str] = None,
        participant_user_id: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        clauses = ["agent_instance = ?"]
        params: List[Any] = [agent_instance]
        if org_id:
            clauses.append("org_id = ?")
            params.append(org_id)
        if participant_user_id:
            clauses.append("participant_user_id = ?")
            params.append(participant_user_id)
        if status:
            clean_status = _normalize_choice(status, RELATION_STATUSES, "relation_status", "active")
            clauses.append("status = ?")
            params.append(clean_status)
        params.append(max(1, min(int(limit), 500)))
        cursor = self.conn.cursor()
        cursor.execute(
            f"""
            SELECT * FROM agent_relations
            WHERE {' AND '.join(clauses)}
            ORDER BY updated_at DESC, relation_id DESC
            LIMIT ?
            """,
            tuple(params),
        )
        return [self._agent_relation_row_to_dict(row) for row in cursor.fetchall()]

    @staticmethod
    def _agent_relation_row_to_dict(row: Any) -> Dict[str, Any]:
        data = dict(row)
        data["scope"] = _json_loads(data.pop("scope_json", None))
        data["metadata"] = _json_loads(data.pop("metadata_json", None))
        return data
