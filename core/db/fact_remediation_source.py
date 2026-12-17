"""Scope, V1 summary, and source-confirmation helpers for fact remediation."""
from __future__ import annotations

import os
import re
import sqlite3
import threading
from pathlib import Path
from typing import Any, Dict, Optional

from core.db.fact_paraphrase_approvals import (
    compute_source_digest,
    verify_paraphrase_approval,
)
from core.db.interiority_anchor_eval import has_direct_polarity_conflict
from core.db.knowledge_question_anchors import VERIFIED, verify_anchor_support
from core.db.knowledge_unit_index import search_text
from core.db.relations import RelationsDatabaseMixin, require_eligible_relation
from engines.interiority_scope import verify_relation_claim

MAX_SQLITE_INT = 2**63 - 1
_GROUNDING_STOPWORDS = frozenset(
    {
        "o", "a", "os", "as", "um", "uma", "uns", "umas",
        "e", "que",
        "eu", "ele", "ela", "voce", "foi", "era", "esta", "estao",
        "sao", "ser", "ter", "tem", "como",
    }
)
_POSSESSIVE_PREPOSITIONS = frozenset({"de", "do", "da", "dos", "das"})
_CLAIM_CONNECTOR_TOKENS = frozenset(
    {
        "fica", "ficou", "continua", "segue", "permanece", "trabalha", "mora",
        "em", "no", "na", "nos", "nas", "para", "por", "atualmente", "hoje", "agora",
    }
)
_MODALITY_AMBIGUITY_TOKENS = frozenset(
    {
        "se", "caso", "talvez", "sera", "acaso", "suponha", "supondo",
        "hipotese", "provavelmente", "possivelmente", "aparentemente",
        "supostamente", "duvido", "acho", "parece", "ou",
    }
)
_REFUTATION_TOKENS = frozenset(
    {
        "falso", "falsa", "falsos", "falsas", "falsidade",
        "inveridico", "inveridica", "inverdade",
        "incorreto", "incorreta", "incorretos", "incorretas",
        "errado", "errada", "errados", "erradas",
        "equivoco", "equivocado", "equivocada",
        "enganoso", "enganosa", "engano",
        "mentira", "mentiroso", "mentirosa",
        "boato", "rumor", "fake", "mito",
        "infundado", "infundada", "improcedente",
        "inexato", "inexata", "impreciso", "imprecisa",
        "invalido", "invalida", "ficticio", "ficticia",
        "inventado", "inventada", "inventou", "inventei", "inventaram",
        "nego", "nega", "negam", "neguei", "negou", "negar", "negado", "negada", "negando", "negacao",
        "refuto", "refuta", "refutam", "refutei", "refutou", "refutar", "refutado", "refutada", "refutando",
        "desminto", "desmente", "desmentem", "desmenti", "desmentiu", "desmentir", "desmentido", "desmentida", "desmentindo",
        "contesto", "contesta", "contestam", "contestei", "contestou", "contestar", "contestado", "contestada", "contestando",
        "discordo", "discorda", "discordam", "discordei", "discordou", "discordar", "discordando",
        "rejeito", "rejeita", "rejeitam", "rejeitei", "rejeitou", "rejeitar", "rejeitado", "rejeitada", "rejeitando",
        "descarto", "descarta", "descartam", "descartei", "descartou", "descartar", "descartado", "descartada", "descartando",
        "false", "untrue", "incorrect", "wrong", "bogus", "lie", "myth",
        "deny", "denies", "denied", "refute", "refutes", "refuted",
        "dispute", "disputed", "debunked", "reject", "rejected", "disagree",
    }
)
_EPISTEMIC_TRUTH_TOKENS = frozenset(
    {
        "verdade", "verdadeiro", "verdadeira", "procede", "confere",
        "certo", "certa", "correto", "correta", "exato", "exata",
        "real", "fato", "caso", "assim",
        "disse", "falei", "afirmei", "escrevi", "confirmo", "aceito", "concordo",
        "true", "right", "correct", "accurate", "so",
    }
)
_ANAPHORA_OR_META_TOKENS = frozenset(
    {
        "isso", "isto", "aquilo", "essa", "esta", "esse", "este",
        "frase", "afirmacao", "declaracao", "alegacao", "texto",
        "citacao", "fala", "informacao", "dado", "fato", "noticia", "historia",
        "that", "this", "claim", "statement",
    }
)
_NEGATION_TOKENS = frozenset({"nao", "nunca", "jamais", "nem", "sem"})
_CLAUSE_SPLIT_RE = re.compile(r"[,;]+|\s+(?:mas|porem|contudo|todavia)\s+")
_TOKEN_RE = re.compile(r"[^\W_]+")
_QUOTE_PAIRS = {'"': '"', "“": "”", "«": "»", "‘": "’", "'": "'", "`": "`"}
_ELLIPTICAL_CONNECTORS = _CLAIM_CONNECTOR_TOKENS | _ANAPHORA_OR_META_TOKENS | frozenset(
    {"mas", "porem", "contudo", "todavia", "na", "verdade"}
)
_ANAPHORA_ALLOWED_TOKENS = (
    _GROUNDING_STOPWORDS
    | _POSSESSIVE_PREPOSITIONS
    | _ELLIPTICAL_CONNECTORS
    | _NEGATION_TOKENS
    | _REFUTATION_TOKENS
    | _EPISTEMIC_TRUTH_TOKENS
    | frozenset({"sobre", "nisso", "disso", "nisto", "disto", "naquilo", "daquilo"})
)
_ANAPHORA_DEGREE_TOKENS = frozenset(
    {
        "completamente", "totalmente", "absolutamente", "inteiramente",
        "plenamente", "claramente", "obviamente", "realmente", "simplesmente",
        "puramente", "categoricamente", "redondamente", "definitivamente",
        "evidentemente", "flagrantemente", "certamente", "seguramente",
        "decididamente", "francamente", "visivelmente", "manifestamente",
        "notoriamente", "indiscutivelmente", "inquestionavelmente",
        "total", "completo", "completa", "absoluto", "absoluta",
        "puro", "pura", "mero", "mera", "grande", "maior",
        "muito", "muita", "bem", "tudo", "nada", "mesmo", "demais",
        "ja", "ainda", "tambem", "so", "apenas",
        "completely", "totally", "utterly", "entirely", "fully",
        "clearly", "obviously", "really", "simply", "purely",
        "flatly", "patently", "outright", "definitely", "certainly",
        "absolutely", "very", "quite", "all", "just", "even",
    }
)
_NON_ADVERB_MENTE_WORDS = frozenset(
    {
        "semente", "demente", "dormente", "clemente", "veemente", "inclemente",
        "comente", "aumente", "alimente", "experimente", "fundamente",
        "tormente", "fermente",
    }
)
_NON_ADVERB_LY_WORDS = frozenset(
    {
        "family", "supply", "reply", "rally", "belly", "bully", "folly",
        "jelly", "jolly", "lily", "ally", "july", "italy", "holy",
        "apply", "imply", "comply", "rely",
    }
)
_CHAIN_FILLER_TOKENS = (
    _GROUNDING_STOPWORDS
    | _POSSESSIVE_PREPOSITIONS
    | _ELLIPTICAL_CONNECTORS
    | frozenset({"me", "te", "se", "nos", "vos", "lhe", "lhes"})
)


class FactRemediationError(ValueError):
    """Fail-closed domain error with a stable machine-readable code."""

    def __init__(self, code: str, details: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(code)
        self.code = code
        self.details = details or {}


class ScopedRelationsDB(RelationsDatabaseMixin):
    """Lightweight Relations adapter over an already-opened SQLite connection."""

    def __init__(self, conn: sqlite3.Connection, agent_instance: str) -> None:
        self.conn = conn
        self.agent_instance = agent_instance
        self._lock = threading.RLock()


def _sqlite_file_uri(db_path: str, *, mode: str) -> str:
    if isinstance(db_path, os.PathLike):
        raw = os.fspath(db_path)
    elif isinstance(db_path, str):
        raw = db_path
    else:
        raw = ""
    if not isinstance(raw, str) or not raw:
        raise sqlite3.OperationalError("unable to open database file")
    try:
        resolved = Path(raw).resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        raise sqlite3.OperationalError("unable to open database file") from None
    if not resolved.is_file():
        raise sqlite3.OperationalError("unable to open database file")
    return f"{resolved.as_uri()}?mode={mode}"


def connect_read_only(db_path: str) -> sqlite3.Connection:
    uri = _sqlite_file_uri(db_path, mode="ro")
    conn = sqlite3.connect(uri, uri=True, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    return conn


def connect_read_write(db_path: str) -> sqlite3.Connection:
    uri = _sqlite_file_uri(db_path, mode="rw")
    conn = sqlite3.connect(uri, uri=True, timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    return conn


def parse_positive_int(value: Any) -> Optional[int]:
    """Parse a strict positive ASCII integer within SQLite's 64-bit bound."""
    if isinstance(value, bool):
        return None
    raw = str(value).strip() if value is not None else ""
    if not raw or not raw.isascii() or not raw.isdigit():
        return None
    digits = raw.lstrip("0")
    if not digits or len(digits) > len(str(MAX_SQLITE_INT)):
        return None
    parsed = int(digits)
    return parsed if 1 <= parsed <= MAX_SQLITE_INT else None


def table_exists(cursor: sqlite3.Cursor, table: str) -> bool:
    row = cursor.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=? LIMIT 1",
        (table,),
    ).fetchone()
    return row is not None


def table_columns(cursor: sqlite3.Cursor, table: str) -> set[str]:
    if not table_exists(cursor, table):
        return set()
    return {str(row[1]) for row in cursor.execute(f"PRAGMA table_info({table})")}


def verify_eligible_scope(
    db: ScopedRelationsDB,
    cursor: sqlite3.Cursor,
    *,
    agent_instance: str,
    relation_id: str,
    participant_user_id: str,
) -> Dict[str, Any]:
    if not table_exists(cursor, "agent_relations"):
        raise FactRemediationError("consent_gate_unavailable_for_relation_scope")
    try:
        verified_relation = verify_relation_claim(
            db,
            participant_user_id=participant_user_id,
            instance=agent_instance,
            relation_id=relation_id,
        )
    except ValueError as exc:
        raise FactRemediationError(str(exc)) from None
    if not verified_relation:
        raise FactRemediationError("relation_scope_required_for_production")
    try:
        return require_eligible_relation(db, verified_relation)
    except ValueError as exc:
        raise FactRemediationError(str(exc)) from None


def v1_summary(
    cursor: sqlite3.Cursor,
    *,
    agent_instance: str,
    relation_id: str,
    participant_user_id: str,
) -> Dict[str, Any]:
    """Text-free summary of legacy V1 ``user_facts`` rows."""
    if not table_exists(cursor, "user_facts"):
        return {
            "table_present": False,
            "scoped_current_count": 0,
            "legacy_unscoped_current_count": 0,
            "total_current_count": 0,
        }
    cols = table_columns(cursor, "user_facts")
    total_current = int(
        cursor.execute("SELECT COUNT(*) FROM user_facts WHERE is_current = 1").fetchone()[0]
    )
    if "agent_instance" in cols and "relation_id" in cols:
        scoped_current = int(
            cursor.execute(
                "SELECT COUNT(*) FROM user_facts"
                " WHERE is_current = 1 AND agent_instance = ? AND relation_id = ? AND user_id = ?",
                (agent_instance, relation_id, participant_user_id),
            ).fetchone()[0]
        )
        unscoped_current = int(
            cursor.execute(
                "SELECT COUNT(*) FROM user_facts"
                " WHERE is_current = 1 AND (agent_instance IS NULL OR agent_instance = ''"
                " OR relation_id IS NULL OR relation_id = '')"
            ).fetchone()[0]
        )
    else:
        scoped_current = 0
        unscoped_current = total_current
    return {
        "table_present": True,
        "scoped_current_count": scoped_current,
        "legacy_unscoped_current_count": unscoped_current,
        "total_current_count": total_current,
    }


def _find_subsequence_starts(haystack: list[str], needle: list[str]) -> list[int]:
    if not needle or len(needle) > len(haystack):
        return []
    limit = len(haystack) - len(needle) + 1
    return [idx for idx in range(limit) if haystack[idx : idx + len(needle)] == needle]


def _is_foreign_possessive_head(
    clause_tokens: list[str],
    sig_positions: list[tuple[int, str]],
    type_sig_start: int,
    allowed_head_tokens: set[str],
) -> bool:
    raw_type_start = sig_positions[type_sig_start][0]
    if raw_type_start < 2:
        return False
    prev_raw = clause_tokens[raw_type_start - 1]
    if prev_raw not in _POSSESSIVE_PREPOSITIONS:
        return False
    # In ``clause_sig_tokens``, the possessive preposition may or may not be present
    # just before ``type_sig_start``; look back to the preceding non-preposition token.
    lookback = type_sig_start - 1
    while lookback >= 0 and sig_positions[lookback][1] in _POSSESSIVE_PREPOSITIONS:
        lookback -= 1
    if lookback < 0:
        return False
    return sig_positions[lookback][1] not in allowed_head_tokens


def _has_attribute_head(
    clause_tokens: list[str],
    sig_positions: list[tuple[int, str]],
    target_sig_start: int,
    attr_sig: list[str],
) -> bool:
    if not attr_sig or target_sig_start <= 0:
        return False
    clause_sig_tokens = [tok for _, tok in sig_positions]
    raw_target_start = sig_positions[target_sig_start][0]
    if raw_target_start >= 2 and clause_tokens[raw_target_start - 1] in _POSSESSIVE_PREPOSITIONS:
        lookback = target_sig_start - 1
        while lookback >= 0 and sig_positions[lookback][1] in _POSSESSIVE_PREPOSITIONS:
            lookback -= 1
        if lookback < 0 or sig_positions[lookback][0] != raw_target_start - 2:
            return False
        start = lookback - len(attr_sig) + 1
        return start >= 0 and clause_sig_tokens[start : lookback + 1] == attr_sig
    start = target_sig_start - len(attr_sig)
    return start >= 0 and clause_sig_tokens[start:target_sig_start] == attr_sig


def _find_closing_quote(text: str, start_idx: int, open_q: str, close_q: str) -> int:
    if open_q in ("'", "`") and start_idx > 0 and text[start_idx - 1].isalnum():
        return -1
    pos = text.find(close_q, start_idx + 1)
    while pos != -1:
        if close_q in ("'", "`") and pos + 1 < len(text) and text[pos + 1].isalnum():
            pos = text.find(close_q, pos + 1)
            continue
        return pos
    return -1


def _prepare_blockquotes_for_split(text: str) -> str:
    lines: list[str] = []
    for raw_line in str(text or "").splitlines():
        stripped = raw_line.strip()
        if stripped.startswith(">"):
            if lines and lines[-1].strip() and lines[-1].strip()[-1] not in ".!?":
                lines[-1] = lines[-1] + "."
            quote_sentences = _split_sentences(stripped)
            if not quote_sentences:
                lines.append(">")
                continue
            for idx, segment in enumerate(quote_sentences):
                marked = segment if segment.lstrip().startswith(">") else f"> {segment}"
                if (
                    idx == len(quote_sentences) - 1
                    and marked.lstrip(">").strip()
                    and marked[-1] not in ".!?"
                ):
                    marked = marked + "."
                lines.append(marked)
        else:
            lines.append(raw_line)
    return "\n".join(lines)


def _unquoted_sentence(sentence: str) -> str:
    """Return sentence text with markdown blockquotes and quoted segments removed."""
    stripped = sentence.lstrip()
    if not stripped or stripped.startswith(">"):
        return ""
    parts: list[str] = []
    idx = 0
    while idx < len(sentence):
        ch = sentence[idx]
        if ch in _QUOTE_PAIRS:
            close_idx = _find_closing_quote(sentence, idx, ch, _QUOTE_PAIRS[ch])
            if close_idx != -1:
                parts.append(" ")
                idx = close_idx + 1
                continue
            if not "".join(parts).strip():
                return ""
        parts.append(ch)
        idx += 1
    return "".join(parts).strip()


def _split_sentences(text: str) -> list[str]:
    """Split text into sentences without breaking inside balanced quotes across lines."""
    raw = str(text or "")
    if not raw:
        return []
    sentences: list[str] = []
    start = 0
    closing_quote: Optional[str] = None
    line_is_blockquote = raw.lstrip(" \t").startswith(">")

    def _emit_segment(segment_text: str) -> None:
        segment = segment_text.strip()
        if not segment:
            return
        if line_is_blockquote and not segment.lstrip().startswith(">"):
            sentences.append(f"> {segment}")
        else:
            sentences.append(segment)

    for idx, ch in enumerate(raw):
        if closing_quote is not None:
            if ch == closing_quote and not (
                closing_quote in ("'", "`")
                and idx + 1 < len(raw)
                and raw[idx + 1].isalnum()
            ):
                closing_quote = None
            continue
        if ch in _QUOTE_PAIRS and _find_closing_quote(raw, idx, ch, _QUOTE_PAIRS[ch]) != -1:
            closing_quote = _QUOTE_PAIRS[ch]
            continue
        if ch == "\n":
            _emit_segment(raw[start:idx])
            start = idx + 1
            line_is_blockquote = raw[start:].lstrip(" \t").startswith(">")
        elif ch in ".!?":
            _emit_segment(raw[start : idx + 1])
            start = idx + 1

    _emit_segment(raw[start:])
    return sentences


def _clause_is_question(clause: str) -> bool:
    stripped = clause.lstrip()
    if stripped.startswith(">"):
        return "?" in stripped
    return "?" in _unquoted_sentence(clause)


def _clause_negates_truth(clause_tokens: list[str], claim_tokens: set[str]) -> bool:
    has_negation = any(
        tok in _NEGATION_TOKENS and tok not in claim_tokens for tok in clause_tokens
    )
    if not has_negation:
        return False
    return any(
        tok in _EPISTEMIC_TRUTH_TOKENS and tok not in claim_tokens
        for tok in clause_tokens
    )


def _clause_has_explicit_refutation(
    clause_tokens: list[str],
    claim_tokens: set[str],
    claim_negated: bool,
) -> bool:
    has_refutation = any(
        tok in _REFUTATION_TOKENS and tok not in claim_tokens for tok in clause_tokens
    )
    has_negated_truth = (not claim_negated) and _clause_negates_truth(
        clause_tokens, claim_tokens
    )
    return has_refutation or has_negated_truth


def _is_anaphoric_allowed_token(tok: str, allowed_tokens: set[str]) -> bool:
    if tok in allowed_tokens or tok in _ANAPHORA_DEGREE_TOKENS:
        return True
    if len(tok) > 5 and tok.endswith("mente") and tok not in _NON_ADVERB_MENTE_WORDS:
        return True
    if len(tok) > 4 and tok.endswith("ly") and tok not in _NON_ADVERB_LY_WORDS:
        return True
    return False


def _clause_shifts_topic(clause: str, claim_tokens: set[str]) -> bool:
    unquoted = _unquoted_sentence(clause)
    if not unquoted:
        return True
    tokens = _TOKEN_RE.findall(unquoted)
    if any(tok in _ANAPHORA_OR_META_TOKENS and tok not in claim_tokens for tok in tokens):
        return False
    content_tokens = [
        tok for tok in tokens if tok not in _CHAIN_FILLER_TOKENS and tok not in claim_tokens
    ]
    return len(content_tokens) >= 3


def _is_anaphoric_refutation_sentence(
    sentence: str,
    claim_tokens: set[str],
    claim_negated: bool,
) -> bool:
    unquoted = _unquoted_sentence(sentence)
    if not unquoted or "?" in unquoted:
        return False
    allowed_tokens = claim_tokens | _ANAPHORA_ALLOWED_TOKENS
    non_modality_tokens: list[str] = []
    has_unhedged_refutation = False
    for clause in _CLAUSE_SPLIT_RE.split(unquoted):
        clause_tokens = _TOKEN_RE.findall(clause)
        if not clause_tokens:
            continue
        if any(
            tok in _MODALITY_AMBIGUITY_TOKENS and tok not in claim_tokens
            for tok in clause_tokens
        ):
            continue
        non_modality_tokens.extend(clause_tokens)
        if _clause_has_explicit_refutation(clause_tokens, claim_tokens, claim_negated):
            has_unhedged_refutation = True
    if not has_unhedged_refutation or not non_modality_tokens:
        return False
    return all(_is_anaphoric_allowed_token(tok, allowed_tokens) for tok in non_modality_tokens)


def _is_anaphoric_modality_sentence(sentence: str, claim_tokens: set[str]) -> bool:
    unquoted = _unquoted_sentence(sentence)
    if not unquoted or "?" in unquoted:
        return False
    tokens = _TOKEN_RE.findall(unquoted)
    if not tokens:
        return False
    if not any(tok in _MODALITY_AMBIGUITY_TOKENS and tok not in claim_tokens for tok in tokens):
        return False
    return len(tokens) <= 5 or any(
        tok in _ANAPHORA_OR_META_TOKENS and tok not in claim_tokens for tok in tokens
    )


def _is_elliptical_claim_negation(
    sentence: str,
    *,
    val_sig: list[str],
    claim_negated: bool,
) -> bool:
    if claim_negated:
        return False
    unquoted = _unquoted_sentence(sentence)
    if not unquoted or "?" in unquoted:
        return False
    tokens = _TOKEN_RE.findall(unquoted)
    if not tokens or len(tokens) > 8:
        return False
    if not any(tok in _NEGATION_TOKENS for tok in tokens):
        return False
    sig_tokens = [
        tok
        for tok in tokens
        if tok not in _GROUNDING_STOPWORDS and tok not in _NEGATION_TOKENS
    ]
    starts = _find_subsequence_starts(sig_tokens, val_sig)
    if not starts:
        return False
    for start in starts:
        before = sig_tokens[:start]
        after = sig_tokens[start + len(val_sig) :]
        if all(tok in _ELLIPTICAL_CONNECTORS for tok in before + after):
            return True
    return False


def _clause_matches_claim(
    clause_tokens: list[str],
    *,
    type_sig: list[str],
    attr_sig: list[str],
    val_sig: list[str],
    type_offsets_in_val: list[int],
    attr_in_val: bool,
    allowed_bridge: set[str],
    allowed_head_tokens: set[str],
) -> bool:
    sig_positions = [
        (idx, tok) for idx, tok in enumerate(clause_tokens) if tok not in _GROUNDING_STOPWORDS
    ]
    clause_sig_tokens = [tok for _, tok in sig_positions]
    val_sig_starts = _find_subsequence_starts(clause_sig_tokens, val_sig)
    if not val_sig_starts:
        return False

    if type_offsets_in_val:
        for val_start in val_sig_starts:
            for offset in type_offsets_in_val:
                if _is_foreign_possessive_head(
                    clause_tokens, sig_positions, val_start + offset, allowed_head_tokens
                ):
                    continue
                if (
                    attr_in_val
                    or _has_attribute_head(clause_tokens, sig_positions, val_start + offset, attr_sig)
                    or _has_attribute_head(clause_tokens, sig_positions, val_start, attr_sig)
                ):
                    return True
        return False

    type_sig_starts = _find_subsequence_starts(clause_sig_tokens, type_sig)
    for type_start in type_sig_starts:
        if _is_foreign_possessive_head(
            clause_tokens, sig_positions, type_start, allowed_head_tokens
        ):
            continue
        attr_before_type = _has_attribute_head(
            clause_tokens, sig_positions, type_start, attr_sig
        )
        type_end = type_start + len(type_sig)
        for val_start in val_sig_starts:
            if val_start < type_end:
                continue
            between_sig = clause_sig_tokens[type_end:val_start]
            if not all(tok in allowed_bridge for tok in between_sig):
                continue
            if (
                attr_before_type
                or attr_in_val
                or bool(_find_subsequence_starts(between_sig, attr_sig))
            ):
                return True
    return False


def _sentence_targets_claim(
    sentence: str,
    *,
    type_sig: list[str],
    attr_sig: list[str],
    val_sig: list[str],
    type_offsets_in_val: list[int],
    attr_in_val: bool,
    allowed_bridge: set[str],
    allowed_head_tokens: set[str],
    claim_negated: bool,
    claim_tokens: Optional[set[str]] = None,
    allow_negation_in_clause: bool = False,
    ignore_modality_clauses: bool = False,
    strip_quotes: bool = False,
) -> tuple[bool, bool]:
    """Return ``(matches_any_polarity, matches_same_polarity)`` for one sentence."""
    text = _unquoted_sentence(sentence) if strip_quotes else sentence
    if not text:
        return False, False
    matches_any = False
    matches_same = False
    matches_opposite = False
    ignored_tokens = claim_tokens or set()
    for clause in _CLAUSE_SPLIT_RE.split(text):
        clause_tokens = _TOKEN_RE.findall(clause)
        if not clause_tokens:
            continue
        if ignore_modality_clauses and any(
            tok in _MODALITY_AMBIGUITY_TOKENS and tok not in ignored_tokens
            for tok in clause_tokens
        ):
            continue
        clause_negated = any(tok in _NEGATION_TOKENS for tok in clause_tokens)
        matched = _clause_matches_claim(
            clause_tokens,
            type_sig=type_sig,
            attr_sig=attr_sig,
            val_sig=val_sig,
            type_offsets_in_val=type_offsets_in_val,
            attr_in_val=attr_in_val,
            allowed_bridge=allowed_bridge,
            allowed_head_tokens=allowed_head_tokens,
        )
        if (not matched) and allow_negation_in_clause and (not claim_negated) and clause_negated:
            non_neg_tokens = [tok for tok in clause_tokens if tok not in _NEGATION_TOKENS]
            matched = _clause_matches_claim(
                non_neg_tokens,
                type_sig=type_sig,
                attr_sig=attr_sig,
                val_sig=val_sig,
                type_offsets_in_val=type_offsets_in_val,
                attr_in_val=attr_in_val,
                allowed_bridge=allowed_bridge,
                allowed_head_tokens=allowed_head_tokens,
            )
        if matched:
            matches_any = True
            if clause_negated == claim_negated:
                matches_same = True
            else:
                matches_opposite = True
        elif (
            allow_negation_in_clause
            and matches_any
            and _is_elliptical_claim_negation(
                clause, val_sig=val_sig, claim_negated=claim_negated
            )
        ):
            matches_opposite = True
    return matches_any, matches_same and not matches_opposite


def _classify_participant_grounding(
    fact_type: str,
    fact_attribute: str,
    fact_value: str,
    user_input: str,
) -> str:
    """Classify participant message grounding as ``confirmed``, ``contradicted``, or ``unconfirmed``."""
    norm_type = search_text(fact_type)
    norm_attr = search_text(fact_attribute)
    norm_value = search_text(fact_value)
    prepared_lines = [
        search_text(line)
        for line in _prepare_blockquotes_for_split(user_input).splitlines()
    ]
    norm_input = "\n".join(line for line in prepared_lines if line)
    if not norm_type or not norm_attr or not norm_value or not norm_input or "?" in norm_value:
        return "unconfirmed"

    type_tokens = _TOKEN_RE.findall(norm_type)
    type_sig = [tok for tok in type_tokens if tok not in _GROUNDING_STOPWORDS]
    attr_tokens = _TOKEN_RE.findall(norm_attr)
    attr_sig = [tok for tok in attr_tokens if tok not in _GROUNDING_STOPWORDS]
    val_tokens = _TOKEN_RE.findall(norm_value)
    val_sig = [tok for tok in val_tokens if tok not in _GROUNDING_STOPWORDS]
    if not type_sig or not attr_sig or not val_sig:
        return "unconfirmed"

    type_offsets_in_val = _find_subsequence_starts(val_sig, type_sig)
    attr_in_val = bool(_find_subsequence_starts(val_sig, attr_sig))
    allowed_bridge = set(attr_sig) | _CLAIM_CONNECTOR_TOKENS
    allowed_head_tokens = set(attr_sig) | set(type_sig)
    claim_tokens = set(type_tokens) | set(attr_tokens) | set(val_tokens)
    claim_negated = any(tok in _NEGATION_TOKENS for tok in val_tokens)

    sentences = _split_sentences(norm_input)

    def _sentence_breaks_anaphoric_chain(candidate_sent: str) -> bool:
        targets_claim, _ = _sentence_targets_claim(
            candidate_sent,
            type_sig=type_sig,
            attr_sig=attr_sig,
            val_sig=val_sig,
            type_offsets_in_val=type_offsets_in_val,
            attr_in_val=attr_in_val,
            allowed_bridge=allowed_bridge,
            allowed_head_tokens=allowed_head_tokens,
            claim_negated=claim_negated,
            claim_tokens=claim_tokens,
            allow_negation_in_clause=True,
            ignore_modality_clauses=True,
            strip_quotes=False,
        )
        if targets_claim:
            return False
        unquoted_cand = _unquoted_sentence(candidate_sent)
        if not unquoted_cand:
            return True
        return not any(
            tok in _ANAPHORA_OR_META_TOKENS and tok not in claim_tokens
            for tok in _TOKEN_RE.findall(unquoted_cand)
        )

    def _later_sentence_undermines_claim(
        later_sentences: list[str],
        *,
        chain_active: bool,
        include_modality: bool,
    ) -> bool:
        for later_sent in later_sentences:
            if _is_elliptical_claim_negation(
                later_sent, val_sig=val_sig, claim_negated=claim_negated
            ):
                return True
            if chain_active and (
                _is_anaphoric_refutation_sentence(later_sent, claim_tokens, claim_negated)
                or (include_modality and _is_anaphoric_modality_sentence(later_sent, claim_tokens))
            ):
                return True
            if chain_active and _sentence_breaks_anaphoric_chain(later_sent):
                chain_active = False
        return False

    # Pass 1: detect explicit participant refutations across the entire message.
    for sent_idx, sentence in enumerate(sentences):
        sentence_targeted_claim = False
        for clause in _CLAUSE_SPLIT_RE.split(sentence):
            if _clause_is_question(clause):
                continue
            clause_tokens = _TOKEN_RE.findall(clause)
            if not clause_tokens:
                continue
            if any(
                tok in _MODALITY_AMBIGUITY_TOKENS and tok not in claim_tokens
                for tok in clause_tokens
            ):
                continue
            c_matches_any, c_matches_same = _sentence_targets_claim(
                clause,
                type_sig=type_sig,
                attr_sig=attr_sig,
                val_sig=val_sig,
                type_offsets_in_val=type_offsets_in_val,
                attr_in_val=attr_in_val,
                allowed_bridge=allowed_bridge,
                allowed_head_tokens=allowed_head_tokens,
                claim_negated=claim_negated,
                claim_tokens=claim_tokens,
                allow_negation_in_clause=True,
                ignore_modality_clauses=False,
                strip_quotes=False,
            )
            if c_matches_any:
                sentence_targeted_claim = True
                if (not c_matches_same) or _clause_has_explicit_refutation(
                    clause_tokens, claim_tokens, claim_negated
                ):
                    return "contradicted"
                continue
            if sentence_targeted_claim and (
                _is_anaphoric_refutation_sentence(clause, claim_tokens, claim_negated)
                or _is_elliptical_claim_negation(
                    clause, val_sig=val_sig, claim_negated=claim_negated
                )
            ):
                return "contradicted"
            if sentence_targeted_claim and _clause_shifts_topic(clause, claim_tokens):
                sentence_targeted_claim = False
        if sentence_targeted_claim and _later_sentence_undermines_claim(
            sentences[sent_idx + 1 :],
            chain_active=True,
            include_modality=False,
        ):
            return "contradicted"

    # Pass 2: require an unquoted declarative match unundermined by the rest of the message.
    for sent_idx, sentence in enumerate(sentences):
        unquoted = _unquoted_sentence(sentence)
        if not unquoted or "?" in unquoted:
            continue
        unquoted_tokens = _TOKEN_RE.findall(unquoted)
        if any(
            tok in _MODALITY_AMBIGUITY_TOKENS and tok not in claim_tokens
            for tok in unquoted_tokens
        ):
            continue
        matched_positive_clause = False
        undermined_in_sentence = False
        sentence_chain_active = False
        for clause in _CLAUSE_SPLIT_RE.split(unquoted):
            clause_tokens = _TOKEN_RE.findall(clause)
            if not clause_tokens:
                continue
            _, clause_matches_same = _sentence_targets_claim(
                clause,
                type_sig=type_sig,
                attr_sig=attr_sig,
                val_sig=val_sig,
                type_offsets_in_val=type_offsets_in_val,
                attr_in_val=attr_in_val,
                allowed_bridge=allowed_bridge,
                allowed_head_tokens=allowed_head_tokens,
                claim_negated=claim_negated,
                claim_tokens=claim_tokens,
                allow_negation_in_clause=False,
                ignore_modality_clauses=False,
                strip_quotes=False,
            )
            clause_has_refutation = _clause_has_explicit_refutation(
                clause_tokens, claim_tokens, claim_negated
            )
            if clause_matches_same and not clause_has_refutation:
                matched_positive_clause = True
                sentence_chain_active = True
                continue
            if sentence_chain_active and (
                _is_anaphoric_refutation_sentence(clause, claim_tokens, claim_negated)
                or _is_anaphoric_modality_sentence(clause, claim_tokens)
                or _is_elliptical_claim_negation(
                    clause, val_sig=val_sig, claim_negated=claim_negated
                )
            ):
                undermined_in_sentence = True
                break
            if sentence_chain_active and _clause_shifts_topic(clause, claim_tokens):
                sentence_chain_active = False
        if not matched_positive_clause or undermined_in_sentence:
            continue
        _, sentence_matches_same = _sentence_targets_claim(
            unquoted,
            type_sig=type_sig,
            attr_sig=attr_sig,
            val_sig=val_sig,
            type_offsets_in_val=type_offsets_in_val,
            attr_in_val=attr_in_val,
            allowed_bridge=allowed_bridge,
            allowed_head_tokens=allowed_head_tokens,
            claim_negated=claim_negated,
            claim_tokens=claim_tokens,
            allow_negation_in_clause=False,
            ignore_modality_clauses=False,
            strip_quotes=False,
        )
        if not sentence_matches_same:
            continue
        if _later_sentence_undermines_claim(
            sentences[sent_idx + 1 :],
            chain_active=sentence_chain_active,
            include_modality=True,
        ):
            continue
        earlier_unattached_refutation = False
        has_non_claim_antecedent = False
        for earlier_sent in sentences[:sent_idx]:
            if _is_anaphoric_refutation_sentence(
                earlier_sent, claim_tokens, claim_negated
            ) and any(
                tok in _ANAPHORA_OR_META_TOKENS and tok not in claim_tokens
                for tok in _TOKEN_RE.findall(_unquoted_sentence(earlier_sent))
            ):
                if not has_non_claim_antecedent:
                    earlier_unattached_refutation = True
                    break
            elif _sentence_breaks_anaphoric_chain(earlier_sent):
                has_non_claim_antecedent = True
            else:
                has_non_claim_antecedent = False
        if earlier_unattached_refutation:
            continue
        return "confirmed"

    return "unconfirmed"


def _has_positive_participant_grounding(
    fact_type: str,
    fact_attribute: str,
    fact_value: str,
    user_input: str,
) -> bool:
    """Conservatively check full claim grounding (entity + attribute + value) in one declarative clause."""
    return (
        _classify_participant_grounding(
            fact_type, fact_attribute, fact_value, user_input
        )
        == "confirmed"
    )


def verify_fact_source(
    db: ScopedRelationsDB,
    cursor: sqlite3.Cursor,
    *,
    source_conversation_id: Any,
    agent_instance: str,
    relation_id: str,
    participant_user_id: str,
    fact_type: str,
    fact_attribute: str,
    fact_value: str,
    confidence: Optional[float] = None,
    context: Optional[str] = None,
    paraphrase_attestation: Optional[str] = None,
    paraphrase_approval_id: Optional[str] = None,
    fact_id: Optional[int] = None,
    expected_version: Optional[int] = None,
    table_name: str = "user_facts_v2",
) -> Dict[str, Any]:
    """Confirm that the source conversation exists, is in scope, positively supports, and does not contradict."""
    clean_attestation: Optional[str] = None
    if paraphrase_attestation is not None:
        if not isinstance(paraphrase_attestation, str) or len(paraphrase_attestation.strip()) < 5:
            raise FactRemediationError("invalid_paraphrase_attestation")
        clean_attestation = paraphrase_attestation.strip()

    clean_approval_id: Optional[str] = None
    if paraphrase_approval_id is not None:
        if not isinstance(paraphrase_approval_id, str) or not paraphrase_approval_id.strip():
            raise FactRemediationError("invalid_paraphrase_approval_id")
        clean_approval_id = paraphrase_approval_id.strip()
        if clean_attestation is None:
            raise FactRemediationError("paraphrase_attestation_required")

    source_id = parse_positive_int(source_conversation_id)
    if source_id is None:
        return {"confirmed": False, "reason": "source_missing", "source_conversation_id": None}
    if not table_exists(cursor, "conversations"):
        return {"confirmed": False, "reason": "source_missing", "source_conversation_id": source_id}

    conv_cols = table_columns(cursor, "conversations")
    row = cursor.execute("SELECT * FROM conversations WHERE id = ?", (source_id,)).fetchone()
    if row is None:
        return {"confirmed": False, "reason": "source_missing", "source_conversation_id": source_id}
    conv = dict(row)

    if "agent_instance" not in conv_cols or "relation_id" not in conv_cols:
        return {"confirmed": False, "reason": "source_unverifiable", "source_conversation_id": source_id}
    conv_inst = str(conv.get("agent_instance") or "")
    conv_rel = str(conv.get("relation_id") or "")
    conv_user = str(conv.get("user_id") or "")
    if not conv_inst.strip() or not conv_rel.strip():
        return {"confirmed": False, "reason": "source_unverifiable", "source_conversation_id": source_id}
    if conv_inst != agent_instance or conv_rel != relation_id or conv_user != participant_user_id:
        return {"confirmed": False, "reason": "source_out_of_scope", "source_conversation_id": source_id}
    if "origin_quarantined" in conv_cols and int(conv.get("origin_quarantined") or 0):
        return {"confirmed": False, "reason": "source_out_of_scope", "source_conversation_id": source_id}

    source_ref = f"conversation#{source_id}"
    support = verify_anchor_support(
        db,
        [source_ref],
        agent_instance=agent_instance,
        relation_id=relation_id,
        participant_user_id=participant_user_id,
    )
    if (support.get("refs") or {}).get(source_ref) != VERIFIED:
        return {
            "confirmed": False,
            "reason": "source_unverifiable",
            "source_conversation_id": source_id,
            "anchor_support": support,
        }

    user_input = str(conv.get("user_input") or "")
    ai_response = str(conv.get("ai_response") or "")
    sources = [user_input, ai_response]
    if not any(text.strip() for text in sources):
        return {"confirmed": False, "reason": "source_empty", "source_conversation_id": source_id}
    if not user_input.strip():
        return {
            "confirmed": False,
            "reason": "source_unconfirmed",
            "match_mode": None,
            "paraphrase_attested": False,
            "source_conversation_id": source_id,
            "source_ref": source_ref,
        }

    candidate_texts = [
        str(fact_value or ""),
        f"{fact_type} {fact_value}".strip(),
        f"{fact_type} {fact_attribute} {fact_value}".strip(),
        f"{fact_attribute} {fact_value}".strip(),
        f"{fact_attribute} {fact_type} {fact_value}".strip(),
    ]
    if context:
        candidate_texts.append(str(context))
    for candidate in candidate_texts:
        if candidate and any(
            has_direct_polarity_conflict(candidate, source_text) for source_text in sources
        ):
            return {
                "confirmed": False,
                "reason": "source_contradicted",
                "source_conversation_id": source_id,
                "source_ref": source_ref,
            }

    grounding = _classify_participant_grounding(
        fact_type, fact_attribute, fact_value, user_input
    )
    if grounding == "contradicted":
        return {
            "confirmed": False,
            "reason": "source_contradicted",
            "explicit_refutation": True,
            "source_conversation_id": source_id,
            "source_ref": source_ref,
        }

    if grounding == "confirmed":
        source_digest = compute_source_digest(
            source_conversation_id=source_id,
            agent_instance=agent_instance,
            relation_id=relation_id,
            participant_user_id=participant_user_id,
            user_input=user_input,
            ai_response=ai_response,
        )
        return {
            "confirmed": True,
            "reason": None,
            "match_mode": "participant_source_lexical",
            "paraphrase_attested": False,
            "source_conversation_id": source_id,
            "source_ref": source_ref,
            "source_digest": source_digest,
        }

    if clean_attestation is not None:
        approval_check = verify_paraphrase_approval(
            cursor,
            approval_id=clean_approval_id,
            attestation_text=clean_attestation,
            table_name=table_name,
            fact_id=fact_id,
            expected_version=expected_version,
            agent_instance=agent_instance,
            relation_id=relation_id,
            participant_user_id=participant_user_id,
            fact_type=fact_type,
            fact_attribute=fact_attribute,
            new_value=fact_value,
            confidence=confidence,
            context=context,
            source_conversation_id=source_id,
            user_input=user_input,
            ai_response=ai_response,
        )
        if not approval_check["verified"]:
            return {
                "confirmed": False,
                "reason": approval_check["reason"],
                "match_mode": None,
                "paraphrase_attested": False,
                "source_conversation_id": source_id,
                "source_ref": source_ref,
            }
        return {
            "confirmed": True,
            "reason": None,
            "match_mode": "paraphrase_attested",
            "paraphrase_attested": True,
            "paraphrase_approval_id": approval_check["approval_id"],
            "approver_id": approval_check["approver_id"],
            "paraphrase_attestation": clean_attestation,
            "source_digest": approval_check["source_digest"],
            "change_digest": approval_check["change_digest"],
            "source_conversation_id": source_id,
            "source_ref": source_ref,
        }

    return {
        "confirmed": False,
        "reason": "source_unconfirmed",
        "match_mode": None,
        "paraphrase_attested": False,
        "source_conversation_id": source_id,
        "source_ref": source_ref,
    }
