"""Two-pass participant claim grounding classification for fact remediation."""
from __future__ import annotations

from core.db.fact_remediation_clauses import (
    _ANAPHORA_OR_META_TOKENS,
    _CLAIM_CONNECTOR_TOKENS,
    _CLAUSE_SPLIT_RE,
    _GROUNDING_STOPWORDS,
    _NEGATION_TOKENS,
    _TOKEN_RE,
    _clause_has_explicit_refutation,
    _clause_is_question_or_alternative,
    _find_subsequence_starts,
    _prepare_blockquotes_for_split,
    _split_sentences,
    _strip_correction_markers,
    _unquoted_sentence,
)
from core.db.fact_remediation_matching import (
    _clause_shifts_topic,
    _is_anaphoric_modality_sentence,
    _is_anaphoric_refutation_sentence,
    _is_elliptical_claim_negation,
    _resolve_clause_modality,
    _sentence_targets_claim,
)
from core.db.knowledge_unit_index import search_text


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
        cand_tokens = _TOKEN_RE.findall(unquoted_cand)
        if cand_tokens and not _strip_correction_markers(cand_tokens, claim_tokens):
            return False
        return not any(
            tok in _ANAPHORA_OR_META_TOKENS and tok not in claim_tokens
            for tok in cand_tokens
        )

    def _sentence_has_modality_targeting_claim(candidate_sent: str) -> bool:
        unquoted_cand = _unquoted_sentence(candidate_sent)
        if not unquoted_cand:
            return False
        clauses = _CLAUSE_SPLIT_RE.split(unquoted_cand)
        pending_modality = False
        for clause_idx, clause in enumerate(clauses):
            if _clause_is_question_or_alternative(clauses, clause_idx):
                pending_modality = False
                continue
            stripped_tokens = _strip_correction_markers(
                _TOKEN_RE.findall(clause), claim_tokens
            )
            if not stripped_tokens:
                continue
            effective_modality, pending_modality, skip_clause = _resolve_clause_modality(
                stripped_tokens,
                claim_tokens,
                pending_modality=pending_modality,
            )
            if skip_clause:
                continue
            if not effective_modality:
                continue
            targets_claim, _ = _sentence_targets_claim(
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
            if targets_claim:
                return True
        return False

    def _later_sentence_undermines_claim(
        later_sentences: list[str],
        *,
        chain_active: bool,
        include_modality: bool,
    ) -> bool:
        for later_sent in later_sentences:
            if _is_elliptical_claim_negation(
                later_sent,
                val_sig=val_sig,
                claim_negated=claim_negated,
                claim_tokens=claim_tokens,
            ):
                return True
            if include_modality and _sentence_has_modality_targeting_claim(later_sent):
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
        pending_modality_marker = False
        clauses = _CLAUSE_SPLIT_RE.split(sentence)
        for clause_idx, clause in enumerate(clauses):
            if _clause_is_question_or_alternative(clauses, clause_idx):
                continue
            clause_tokens = _strip_correction_markers(_TOKEN_RE.findall(clause), claim_tokens)
            if not clause_tokens:
                continue
            effective_clause_has_modality, pending_modality_marker, skip_clause = (
                _resolve_clause_modality(
                    clause_tokens,
                    claim_tokens,
                    pending_modality=pending_modality_marker,
                )
            )
            if skip_clause or effective_clause_has_modality:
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
                    clause,
                    val_sig=val_sig,
                    claim_negated=claim_negated,
                    claim_tokens=claim_tokens,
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
        matched_positive_clause = False
        undermined_in_sentence = False
        sentence_chain_active = False
        pending_modality_marker = False
        for clause in _CLAUSE_SPLIT_RE.split(unquoted):
            clause_tokens = _TOKEN_RE.findall(clause)
            if not clause_tokens:
                continue
            stripped_tokens = _strip_correction_markers(clause_tokens, claim_tokens)
            if not stripped_tokens:
                continue
            effective_clause_has_modality, pending_modality_marker, skip_clause = (
                _resolve_clause_modality(
                    stripped_tokens,
                    claim_tokens,
                    pending_modality=pending_modality_marker,
                    allow_new_pending=not sentence_chain_active,
                )
            )
            if skip_clause:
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
            if (not effective_clause_has_modality) and clause_matches_same and not clause_has_refutation:
                matched_positive_clause = True
                sentence_chain_active = True
                continue
            if sentence_chain_active and (
                _is_anaphoric_refutation_sentence(clause, claim_tokens, claim_negated)
                or _is_anaphoric_modality_sentence(clause, claim_tokens)
                or _is_elliptical_claim_negation(
                    clause,
                    val_sig=val_sig,
                    claim_negated=claim_negated,
                    claim_tokens=claim_tokens,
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
