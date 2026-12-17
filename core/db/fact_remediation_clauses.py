"""Lexicon, quote, sentence, and clause helpers for fact remediation grounding."""
from __future__ import annotations

import re
from typing import Optional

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
        "fica", "ficou", "fique", "ficasse",
        "continua", "continue", "segue", "siga",
        "permanece", "permaneca", "trabalha", "trabalhe", "mora", "more",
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
_CORRECTION_MARKER_PHRASES: tuple[tuple[str, ...], ...] = (
    ("on", "second", "thought"),
    ("mudei", "de", "ideia"),
    ("pensando", "melhor"),
    ("pensando", "bem"),
    ("refletindo", "melhor"),
    ("lembrando", "melhor"),
    ("lembrando", "bem"),
    ("melhor", "dizendo"),
    ("ou", "melhor"),
    ("quer", "dizer"),
    ("em", "tempo"),
    ("na", "verdade"),
    ("na", "real"),
    ("scratch", "that"),
    ("never", "mind"),
    ("i", "mean"),
    ("reconsiderando",),
    ("corrigindo",),
    ("retificando",),
    ("relembrando",),
    ("recordando",),
    ("alias",),
    ("digo",),
    ("espere",),
    ("espera",),
    ("desculpa",),
    ("desculpe",),
    ("perdao",),
    ("actually",),
    ("correction",),
    ("nevermind",),
    ("rather",),
    ("sorry",),
    ("wait",),
)
_PARENTHETICAL_EPISTEMIC_PHRASES: frozenset[tuple[str, ...]] = frozenset(
    {
        ("se", "nao", "me", "engano"),
        ("se", "eu", "nao", "me", "engano"),
        ("se", "nao", "estou", "enganado"),
        ("se", "nao", "estou", "enganada"),
        ("se", "nao", "me", "falha", "a", "memoria"),
        ("pelo", "que", "lembro"),
        ("pelo", "que", "eu", "lembro"),
        ("pelo", "que", "me", "lembro"),
        ("pelo", "que", "sei"),
        ("pelo", "que", "eu", "sei"),
        ("ate", "onde", "sei"),
        ("ate", "onde", "me", "lembro"),
        ("que", "eu", "saiba"),
        ("que", "eu", "me", "lembre"),
        ("ao", "que", "parece"),
        ("ao", "que", "tudo", "indica"),
        ("na", "minha", "opiniao"),
        ("no", "meu", "entendimento"),
        ("creio", "eu"),
        ("acho", "eu"),
        ("quem", "sabe"),
        ("if", "i", "recall"),
        ("if", "i", "remember"),
        ("if", "i", "am", "not", "mistaken"),
        ("as", "far", "as", "i", "know"),
        ("as", "far", "as", "i", "remember"),
        ("to", "the", "best", "of", "my", "knowledge"),
    }
)


def _find_subsequence_starts(haystack: list[str], needle: list[str]) -> list[int]:
    if not needle or len(needle) > len(haystack):
        return []
    limit = len(haystack) - len(needle) + 1
    return [idx for idx in range(limit) if haystack[idx : idx + len(needle)] == needle]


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


_ALTERNATIVE_QUESTION_CONJUNCTIONS = frozenset({"ou", "or"})
_NON_ALTERNATIVE_OU_BIGRAMS = frozenset({("ou", "melhor"), ("ou", "seja")})
_ANAPHORA_LINK_TOKENS = _ANAPHORA_OR_META_TOKENS | frozenset(
    {"nisso", "disso", "nisto", "disto", "naquilo", "daquilo"}
)
_ANAPHORA_MODALITY_EXTRA_TOKENS = frozenset(
    {
        "sim", "seja", "sejam", "fosse", "fossem", "esteja", "estejam",
        "pode", "podem", "possa", "possam", "tal",
        "yes", "maybe", "perhaps", "not", "be", "is", "are", "was", "were",
    }
)


def _clause_is_question(clause: str) -> bool:
    stripped = clause.lstrip()
    if stripped.startswith(">"):
        return "?" in stripped
    return "?" in _unquoted_sentence(clause)


def _clause_is_question_or_alternative(clauses: list[str], idx: int) -> bool:
    """Return True if a clause is a question or opens a disjunctive alternative question."""
    if _clause_is_question(clauses[idx]):
        return True
    for next_clause in clauses[idx + 1 :]:
        next_tokens = _TOKEN_RE.findall(next_clause)
        if not next_tokens:
            continue
        if next_tokens[0] not in _ALTERNATIVE_QUESTION_CONJUNCTIONS:
            return False
        if len(next_tokens) >= 2 and (next_tokens[0], next_tokens[1]) in _NON_ALTERNATIVE_OU_BIGRAMS:
            return False
        if _clause_is_question(next_clause):
            return True
    return False


def _strip_correction_markers(tokens: list[str], claim_tokens: set[str]) -> list[str]:
    """Strip leading and trailing self-correction discourse markers not present in the claim."""
    remaining = list(tokens)
    while remaining:
        matched = False
        for phrase in _CORRECTION_MARKER_PHRASES:
            plen = len(phrase)
            if (
                len(remaining) >= plen
                and tuple(remaining[:plen]) == phrase
                and not any(tok in claim_tokens for tok in phrase)
            ):
                remaining = remaining[plen:]
                matched = True
                break
        if not matched:
            break
    while remaining:
        matched = False
        for phrase in _CORRECTION_MARKER_PHRASES:
            plen = len(phrase)
            if (
                len(remaining) >= plen
                and tuple(remaining[-plen:]) == phrase
                and not any(tok in claim_tokens for tok in phrase)
            ):
                remaining = remaining[:-plen]
                matched = True
                break
        if not matched:
            break
    return remaining


def _is_parenthetical_epistemic_clause(
    tokens: list[str],
    claim_tokens: set[str],
) -> bool:
    """Return True when ``tokens`` form a parenthetical epistemic or memory hedge."""
    if not tokens:
        return False
    phrase = tuple(tokens)
    return phrase in _PARENTHETICAL_EPISTEMIC_PHRASES and not any(
        tok in claim_tokens for tok in phrase
    )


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
