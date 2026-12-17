"""Clause matching, modality, and anaphoric helpers for fact remediation grounding."""
from __future__ import annotations

from typing import Optional

from core.db.fact_remediation_clauses import (
    _ANAPHORA_ALLOWED_TOKENS,
    _ANAPHORA_LINK_TOKENS,
    _ANAPHORA_MODALITY_EXTRA_TOKENS,
    _ANAPHORA_OR_META_TOKENS,
    _CHAIN_FILLER_TOKENS,
    _CLAUSE_SPLIT_RE,
    _ELLIPTICAL_CONNECTORS,
    _GROUNDING_STOPWORDS,
    _MODALITY_AMBIGUITY_TOKENS,
    _NEGATION_TOKENS,
    _POSSESSIVE_PREPOSITIONS,
    _TOKEN_RE,
    _clause_has_explicit_refutation,
    _clause_is_question_or_alternative,
    _find_subsequence_starts,
    _is_anaphoric_allowed_token,
    _is_parenthetical_epistemic_clause,
    _strip_correction_markers,
    _unquoted_sentence,
)


def _clause_modality_state(
    stripped_tokens: list[str],
    claim_tokens: set[str],
) -> tuple[bool, bool]:
    """Return ``(has_modality, is_isolated_modality)`` for stripped clause tokens."""
    has_modality = any(
        tok in _MODALITY_AMBIGUITY_TOKENS and tok not in claim_tokens
        for tok in stripped_tokens
    )
    is_isolated = (
        bool(stripped_tokens)
        and has_modality
        and all(
            (tok in _MODALITY_AMBIGUITY_TOKENS or tok in _GROUNDING_STOPWORDS)
            and tok not in claim_tokens
            for tok in stripped_tokens
        )
    )
    return has_modality, is_isolated


def _resolve_clause_modality(
    stripped_tokens: list[str],
    claim_tokens: set[str],
    *,
    pending_modality: bool,
    allow_new_pending: bool = True,
) -> tuple[bool, bool, bool]:
    """Return ``(effective_has_modality, next_pending_modality, should_skip_clause)``."""
    is_epistemic = _is_parenthetical_epistemic_clause(stripped_tokens, claim_tokens)
    if is_epistemic and (pending_modality or allow_new_pending):
        return True, True, True
    has_modality, is_isolated = _clause_modality_state(stripped_tokens, claim_tokens)
    if is_isolated and allow_new_pending:
        return True, True, True
    return has_modality or is_epistemic or pending_modality, False, False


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
    # Look back to the preceding non-preposition significant token.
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
            for tok in _strip_correction_markers(clause_tokens, ignored_tokens)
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
                clause,
                val_sig=val_sig,
                claim_negated=claim_negated,
                claim_tokens=claim_tokens,
            )
        ):
            matches_opposite = True
    return matches_any, matches_same and not matches_opposite


def _clause_shifts_topic(clause: str, claim_tokens: set[str]) -> bool:
    unquoted = _unquoted_sentence(clause)
    if not unquoted:
        return True
    tokens = _strip_correction_markers(_TOKEN_RE.findall(unquoted), claim_tokens)
    if not tokens:
        return False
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
    if not unquoted:
        return False
    allowed_tokens = claim_tokens | _ANAPHORA_ALLOWED_TOKENS
    non_modality_tokens: list[str] = []
    has_unhedged_refutation = False
    clauses = _CLAUSE_SPLIT_RE.split(unquoted)
    for clause_idx, clause in enumerate(clauses):
        if _clause_is_question_or_alternative(clauses, clause_idx):
            continue
        raw_tokens = _TOKEN_RE.findall(clause)
        if not raw_tokens:
            continue
        clause_tokens = _strip_correction_markers(raw_tokens, claim_tokens)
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
    if not unquoted:
        return False
    allowed_tokens = (
        claim_tokens
        | _ANAPHORA_ALLOWED_TOKENS
        | _MODALITY_AMBIGUITY_TOKENS
        | _ANAPHORA_MODALITY_EXTRA_TOKENS
    )
    clauses = _CLAUSE_SPLIT_RE.split(unquoted)
    for clause_idx, clause in enumerate(clauses):
        if _clause_is_question_or_alternative(clauses, clause_idx):
            continue
        clause_tokens = _strip_correction_markers(_TOKEN_RE.findall(clause), claim_tokens)
        if not clause_tokens:
            continue
        if not any(tok in _MODALITY_AMBIGUITY_TOKENS and tok not in claim_tokens for tok in clause_tokens):
            if _clause_shifts_topic(clause, claim_tokens):
                return False
            continue
        if any(tok in _ANAPHORA_LINK_TOKENS and tok not in claim_tokens for tok in clause_tokens):
            return True
        if all(_is_anaphoric_allowed_token(tok, allowed_tokens) for tok in clause_tokens):
            return True
    return False


def _is_elliptical_claim_negation(
    sentence: str,
    *,
    val_sig: list[str],
    claim_negated: bool,
    claim_tokens: Optional[set[str]] = None,
) -> bool:
    if claim_negated:
        return False
    unquoted = _unquoted_sentence(sentence)
    if not unquoted:
        return False
    ignored = claim_tokens or set()
    clauses = _CLAUSE_SPLIT_RE.split(unquoted)
    for clause_idx, clause in enumerate(clauses):
        if _clause_is_question_or_alternative(clauses, clause_idx):
            continue
        tokens = _strip_correction_markers(_TOKEN_RE.findall(clause), ignored)
        if not tokens or len(tokens) > 8:
            continue
        if not any(tok in _NEGATION_TOKENS for tok in tokens):
            continue
        sig_tokens = [
            tok
            for tok in tokens
            if tok not in _GROUNDING_STOPWORDS and tok not in _NEGATION_TOKENS
        ]
        for start in _find_subsequence_starts(sig_tokens, val_sig):
            before = sig_tokens[:start]
            after = sig_tokens[start + len(val_sig) :]
            if all(tok in _ELLIPTICAL_CONNECTORS for tok in before + after):
                return True
    return False
