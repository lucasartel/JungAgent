"""Espelho SQLite puro de ``has_direct_polarity_conflict`` para triggers.

Permite avaliar conflitos diretos de polaridade diretamente em
``trg_int_anc_upd_conversations`` sem UDFs Python persistidas, distinguindo
imediatamente edicoes benignas de contradicoes no momento da escrita.

Simbolos/emojis Unicode puramente opacos (nao-palavra, nao-espaco, nao-delimitador
e nao-combinantes sob ``casefold`` + NFKD) sao tratados diretamente em SQL com
paridade exata com o avaliador Python. Apenas caracteres fora desse subconjunto
(por exemplo letras nao-latinas ou espacos/combinantes exoticos) marcam
``stale = 1`` (fail-closed) para reconciliacao em Python sob teto de trabalho.
"""
from __future__ import annotations

from functools import lru_cache
import json
import re
from typing import Iterable, List, Sequence, Tuple
import unicodedata

from core.db.interiority_anchor_eval import (
    POLARITY_OPPOSITES,
    extract_polarity_propositions,
)

# Exact NFKD + casefold folding for Portuguese/Latin-1 letters, combining
# diacritics, and common typographic punctuation. Any remaining character
# outside ``{\n} U [0x20..0x7E]`` falls back to ``stale = 1``.
_SQL_FOLD_REPLACEMENTS: Tuple[Tuple[str, str], ...] = (
    ("É", "__copula__"), ("é", "__copula__"),
    ("Á", "a"), ("À", "a"), ("Â", "a"), ("Ã", "a"), ("Ä", "a"), ("Å", "a"),
    ("á", "a"), ("à", "a"), ("â", "a"), ("ã", "a"), ("ä", "a"), ("å", "a"),
    ("È", "e"), ("Ê", "e"), ("Ë", "e"), ("è", "e"), ("ê", "e"), ("ë", "e"),
    ("Í", "i"), ("Ì", "i"), ("Î", "i"), ("Ï", "i"),
    ("í", "i"), ("ì", "i"), ("î", "i"), ("ï", "i"),
    ("Ó", "o"), ("Ò", "o"), ("Ô", "o"), ("Õ", "o"), ("Ö", "o"),
    ("ó", "o"), ("ò", "o"), ("ô", "o"), ("õ", "o"), ("ö", "o"),
    ("Ú", "u"), ("Ù", "u"), ("Û", "u"), ("Ü", "u"),
    ("ú", "u"), ("ù", "u"), ("û", "u"), ("ü", "u"),
    ("Ç", "c"), ("ç", "c"), ("Ñ", "n"), ("ñ", "n"),
    ("Ý", "y"), ("Ÿ", "y"), ("ý", "y"), ("ÿ", "y"),
    ("̀", ""), ("́", ""), ("̂", ""),
    ("̃", ""), ("̈", ""), ("̧", ""),
    ("…", "..."), ("‼", "!!"), ("⁉", "!?"), ("ℹ", "i"),
    ("“", ":"), ("”", ":"), ("‘", ":"), ("’", ":"),
    ("–", ":"), ("—", ":"), ("«", ":"), ("»", ":"),
    ("•", ":"),
    ("\t", " "), ("\r", " "), ("\f", " "), ("\v", " "),
)

_WORD_CHARS = "abcdefghijklmnopqrstuvwxyz0123456789_"
_ALNUM_CHARS = "abcdefghijklmnopqrstuvwxyz0123456789"
_NON_WORD_ASCII = "".join(
    chr(cp)
    for cp in range(0x20, 0x7F)
    if chr(cp) not in _WORD_CHARS and not ("A" <= chr(cp) <= "Z")
)
_NON_ALNUM_ASCII = _NON_WORD_ASCII + "_"

# Curated Unicode blocks containing emojis, variation selectors, ZWJ/keycap
# joiners, symbols, arrows, Latin-1 punctuation, and subdivision flag tags.
_OPAQUE_SCAN_BLOCKS: Tuple[Tuple[int, int], ...] = (
    (0x00A1, 0x00FF),
    (0x2000, 0x2BFF),
    (0x3030, 0x303F),
    (0xFE00, 0xFE0F),
    (0x1F000, 0x1FFFF),
    (0xE0000, 0xE007F),
)
_RE_WORD_CHAR = re.compile(r"\w")
_RE_SPACE_CHAR = re.compile(r"\s")
_CLAUSE_DELIMS = frozenset("\n.;,!?")


@lru_cache(maxsize=1)
def _safe_opaque_glob() -> str:
    """Computa faixas GLOB de caracteres nao-ASCII puramente opacos.

    Cada codigo incluido e verificado dinamicamente contra o mesmo pipeline
    ``casefold() -> replace('é') -> NFKD -> strip combining`` do avaliador
    Python, garantindo que atua exatamente como separador nao-palavra e
    nao-espaco (equivalente a ``:``) em todas as expressoes regulares.
    """
    ranges: List[List[int]] = []
    for lo, hi in _OPAQUE_SCAN_BLOCKS:
        for cp in range(lo, hi + 1):
            ch = chr(cp)
            folded = unicodedata.normalize(
                "NFKD", ch.casefold().replace("é", "__copula__")
            )
            stripped = "".join(c for c in folded if not unicodedata.combining(c))
            if not stripped:
                continue
            if any(
                _RE_WORD_CHAR.match(c)
                or _RE_SPACE_CHAR.match(c)
                or c in _CLAUSE_DELIMS
                for c in stripped
            ):
                continue
            if not ranges or cp > ranges[-1][1] + 1:
                ranges.append([cp, cp])
            else:
                ranges[-1][1] = cp
    return "".join(
        f"{chr(a)}-{chr(b)}"
        if b > a + 1
        else (chr(a) + chr(b) if b == a + 1 else chr(a))
        for a, b in ranges
    )


def extract_polarity_conflict_claims(content: str) -> List[List[str]]:
    """Extrai pares unicos ``[conflict_polarity, subject_key]`` do conteudo."""
    claims = set()
    for polarity, subject_words in extract_polarity_propositions(content):
        if not subject_words:
            continue
        opposite = POLARITY_OPPOSITES.get(polarity)
        if opposite:
            claims.add((opposite, " ".join(subject_words)))
    return sorted([list(pair) for pair in claims])


def encode_polarity_claims_json(content: str) -> str:
    """Serializa as afirmacoes de polaridade da experiencia em JSON canonico."""
    return json.dumps(
        extract_polarity_conflict_claims(content),
        separators=(",", ":"),
        ensure_ascii=True,
    )


def _sql_lit(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _sql_in(words: Iterable[str]) -> str:
    return "(" + ", ".join(_sql_lit(w) for w in words) + ")"


def _build_fold_ctes(source_exprs: Sequence[str]) -> Tuple[str, str]:
    """Gera CTEs planos (profundidade <= 10) que dobram texto para ASCII."""
    src_rows = " UNION ALL ".join(
        f"SELECT {idx}, lower(COALESCE({expr}, ''))"
        for idx, expr in enumerate(source_exprs, start=1)
    )
    ctes = [f"_f0(sid, txt) AS ({src_rows})"]
    chunks = [
        _SQL_FOLD_REPLACEMENTS[i : i + 8]
        for i in range(0, len(_SQL_FOLD_REPLACEMENTS), 8)
    ]
    for step_idx, chunk in enumerate(chunks, start=1):
        expr = "txt"
        for src, dst in chunk:
            if src in ("\t", "\r", "\f", "\v"):
                expr = f"replace({expr}, char({ord(src)}), ' ')"
            else:
                expr = f"replace({expr}, {_sql_lit(src)}, {_sql_lit(dst)})"
        ctes.append(f"_f{step_idx}(sid, txt) AS (SELECT sid, {expr} FROM _f{step_idx - 1})")
    return ", ".join(ctes), f"_f{len(chunks)}"


def _unsupported_predicate(col: str = "txt") -> str:
    safe_lit = _sql_lit(_safe_opaque_glob())
    return (
        f"(({col} GLOB '*[^' || char(10) || ' -~]*'"
        f" AND {col} GLOB '*[^' || char(10) || ' -~' || {safe_lit} || ']*')"
        f" OR instr({col}, char(0)) > 0)"
    )


def build_unsupported_text_sql(source_exprs: Sequence[str]) -> str:
    """Retorna expressao SQL booleana indicando texto fora do subconjunto exato."""
    if not source_exprs:
        return "0"
    fold_ctes, last_cte = _build_fold_ctes(source_exprs)
    return (
        f"EXISTS (WITH {fold_ctes} SELECT 1 FROM {last_cte}"
        f" WHERE {_unsupported_predicate('txt')} LIMIT 1)"
    )


def build_polarity_propositions_cte(source_exprs: Sequence[str]) -> str:
    """Retorna bloco ``WITH RECURSIVE ...`` cujo ultimo CTE e ``_props(polarity, subject_key)``."""
    fold_ctes, last_cte = _build_fold_ctes(source_exprs)
    unsupported = _unsupported_predicate("txt")
    non_word_lit = _sql_lit(_NON_WORD_ASCII)
    word_lit = _sql_lit(_WORD_CHARS)
    non_alnum_lit = _sql_lit(_NON_ALNUM_ASCII)
    alnum_lit = _sql_lit(_ALNUM_CHARS)

    aux_words = _sql_in(("foi", "foram", "esta", "estao"))
    incomp_1 = _sql_in(("incompleto", "incompleta", "incompletos", "incompletas"))
    comp_w = _sql_in((
        "concluido", "concluida", "concluidos", "concluidas",
        "completo", "completa", "completos", "completas",
    ))
    paid_w = _sql_in((
        "quitado", "quitada", "quitados", "quitadas",
        "pago", "paga", "pagos", "pagas",
    ))
    acc_w = _sql_in((
        "aceito", "aceita", "aceitos", "aceitas",
        "aprovado", "aprovada", "aprovados", "aprovadas",
    ))
    rej_w = _sql_in((
        "recusado", "recusada", "recusados", "recusadas",
        "rejeitado", "rejeitada", "rejeitados", "rejeitadas",
    ))
    act_w = _sql_in(("ativo", "ativa", "ativos", "ativas"))
    rev_w = _sql_in((
        "revogado", "revogada", "revogados", "revogadas",
        "cancelado", "cancelada", "cancelados", "canceladas",
    ))
    true_w = _sql_in(("verdadeiro", "verdadeira", "verdadeiros", "verdadeiras"))
    false_w = _sql_in(("falso", "falsa", "falsos", "falsas"))
    stop_w = _sql_in((
        "o", "a", "os", "as", "um", "uma", "de", "do", "da",
        "esta", "estao", "foi", "foram", "e", "copula",
        "nao", "ja", "em", "ainda", "ficou", "segue",
    ))

    seps = (
        "char(10)", "'.'", "';'", "','", "'!'", "'?'",
        "' e '", "' e' || char(10)",
        "' mas '", "' mas' || char(10)",
        "' porem '", "' porem' || char(10)",
        "' ' || char(10)",
    )
    next_delim = (
        "COALESCE(NULLIF(MIN("
        + ", ".join(
            f"CASE WHEN instr(rest, {sep}) > 0 THEN instr(rest, {sep}) ELSE 999999999 END"
            for sep in seps
        )
        + "), 999999999), 0)"
    )
    sp_nl_tail = "ltrim(substr(rest, pos), ' ' || char(10))"
    sp_nl_e = f"(substr({sp_nl_tail}, 1, 2) IN ('e ', 'e' || char(10)))"
    sp_nl_mas = f"(substr({sp_nl_tail}, 1, 4) IN ('mas ', 'mas' || char(10)))"
    sp_nl_porem = f"(substr({sp_nl_tail}, 1, 6) IN ('porem ', 'porem' || char(10)))"

    return (
        f"WITH RECURSIVE {fold_ctes}, "
        f"_ws(sid, txt) AS ("
        f" SELECT sid, txt FROM {last_cte} WHERE NOT {unsupported}"
        " UNION ALL"
        " SELECT sid, replace(txt, '  ', ' ') FROM _ws WHERE instr(txt, '  ') > 0"
        "), "
        "_norm(sid, txt) AS (SELECT sid, txt FROM _ws WHERE instr(txt, '  ') = 0), "
        "_clauses(sid, phase, cid, clause, rest, pos) AS ("
        " SELECT sid, 0, 0, '', txt, 0 FROM _norm WHERE txt != ''"
        " UNION ALL"
        " SELECT sid,"
        " CASE WHEN phase = 0 THEN 1 ELSE 0 END,"
        " CASE WHEN phase = 1 THEN cid + 1 ELSE cid END,"
        " CASE WHEN phase = 0 THEN '' WHEN pos = 0 THEN rest ELSE substr(rest, 1, pos - 1) END,"
        " CASE"
        "  WHEN phase = 0 THEN rest"
        "  WHEN pos = 0 THEN ''"
        "  WHEN substr(rest, pos, 1) = char(10) THEN ltrim(substr(rest, pos), char(10))"
        "  WHEN substr(rest, pos, 1) IN ('.', ';', ',', '!', '?') THEN substr(rest, pos + 1)"
        "  WHEN substr(rest, pos, 2) = ' ' || char(10) THEN"
        f"   CASE WHEN {sp_nl_e} THEN ltrim(substr({sp_nl_tail}, 2), ' ' || char(10))"
        f"    WHEN {sp_nl_mas} THEN ltrim(substr({sp_nl_tail}, 4), ' ' || char(10))"
        f"    WHEN {sp_nl_porem} THEN ltrim(substr({sp_nl_tail}, 6), ' ' || char(10))"
        "    ELSE ltrim(substr(rest, pos + 1), char(10)) END"
        "  WHEN substr(rest, pos, 3) = ' e ' THEN substr(rest, pos + 3)"
        "  WHEN substr(rest, pos, 3) = ' e' || char(10) THEN ltrim(substr(rest, pos + 3), ' ' || char(10))"
        "  WHEN substr(rest, pos, 5) = ' mas ' THEN substr(rest, pos + 5)"
        "  WHEN substr(rest, pos, 5) = ' mas' || char(10) THEN ltrim(substr(rest, pos + 5), ' ' || char(10))"
        "  WHEN substr(rest, pos, 7) = ' porem ' THEN substr(rest, pos + 7)"
        "  WHEN substr(rest, pos, 7) = ' porem' || char(10) THEN ltrim(substr(rest, pos + 7), ' ' || char(10))"
        "  ELSE substr(rest, pos + 1) END,"
        f" CASE WHEN phase = 0 THEN {next_delim} ELSE 0 END"
        " FROM _clauses WHERE rest != ''"
        "), "
        "_scan(sid, phase, cid, clause, pos, prev_end, widx, word, prev_gap, start_pos, gap_len, tok_len) AS ("
        " SELECT sid, 0, cid, clause, 1, 1, 0, '', '', 1, 0, 0"
        " FROM _clauses WHERE phase = 0 AND cid > 0 AND clause != ''"
        " UNION ALL"
        " SELECT sid,"
        " CASE WHEN phase = 0 THEN 1 ELSE 0 END,"
        " cid, clause,"
        " CASE WHEN phase = 0 THEN pos"
        "  WHEN gap_len + tok_len > 0 THEN pos + gap_len + tok_len"
        "  ELSE pos + 1 END,"
        " CASE WHEN phase = 1 AND tok_len > 0 THEN pos + gap_len + tok_len ELSE prev_end END,"
        " CASE WHEN phase = 1 AND tok_len > 0 THEN widx + 1 ELSE widx END,"
        " CASE WHEN phase = 1 AND tok_len > 0 THEN substr(clause, pos + gap_len, tok_len) ELSE '' END,"
        " CASE WHEN phase = 1 AND tok_len > 0 THEN substr(clause, prev_end, pos + gap_len - prev_end) ELSE '' END,"
        " CASE WHEN phase = 1 AND tok_len > 0 THEN pos + gap_len ELSE start_pos END,"
        f" CASE WHEN phase = 0 THEN length(substr(clause, pos)) - length(ltrim(substr(clause, pos), {non_word_lit})) ELSE 0 END,"
        f" CASE WHEN phase = 0 THEN length(ltrim(substr(clause, pos), {non_word_lit}))"
        f"  - length(ltrim(ltrim(substr(clause, pos), {non_word_lit}), {word_lit})) ELSE 0 END"
        " FROM _scan WHERE (phase = 0 AND pos <= length(clause)) OR phase = 1"
        "), "
        "_toks AS ("
        " SELECT sid, cid, clause, widx, word, prev_gap, start_pos"
        " FROM _scan WHERE phase = 0 AND word != ''"
        "), "
        "_matches AS ("
        " SELECT t0.sid, t0.cid, t0.clause, t0.widx, t0.start_pos,"
        " CASE"
        f"  WHEN t0.word IN {incomp_1}"
        f"   OR (t0.word = 'nao' AND t1.prev_gap = ' ' AND t1.word IN {comp_w})"
        f"   OR (t0.word = 'nao' AND t1.prev_gap = ' ' AND t1.word IN {aux_words} AND t2.prev_gap = ' ' AND t2.word IN {comp_w}) THEN 1"
        "  WHEN t0.word = 'pendente'"
        "   OR (t0.word = 'em' AND t1.prev_gap = ' ' AND t1.word = 'aberto')"
        f"   OR (t0.word = 'nao' AND t1.prev_gap = ' ' AND t1.word IN {paid_w})"
        f"   OR (t0.word = 'nao' AND t1.prev_gap = ' ' AND t1.word IN {aux_words} AND t2.prev_gap = ' ' AND t2.word IN {paid_w}) THEN 2"
        f"  WHEN t0.word IN {paid_w} THEN 3"
        f"  WHEN t0.word IN {comp_w} THEN 4"
        f"  WHEN t0.word IN {acc_w} THEN 5"
        f"  WHEN t0.word IN {rej_w} THEN 6"
        f"  WHEN t0.word IN {act_w} THEN 7"
        f"  WHEN t0.word IN {rev_w} THEN 8"
        f"  WHEN t0.word IN {true_w} THEN 9"
        f"  WHEN t0.word IN {false_w} THEN 10"
        "  ELSE 0 END AS prio"
        " FROM _toks t0"
        " LEFT JOIN _toks t1 ON t1.sid = t0.sid AND t1.cid = t0.cid AND t1.widx = t0.widx + 1"
        " LEFT JOIN _toks t2 ON t2.sid = t0.sid AND t2.cid = t0.cid AND t2.widx = t0.widx + 2"
        "), "
        "_best AS ("
        " SELECT m.sid, m.cid, m.clause, m.widx, m.start_pos, m.prio"
        " FROM _matches m WHERE m.prio > 0 AND NOT EXISTS ("
        "  SELECT 1 FROM _matches m2"
        "  WHERE m2.sid = m.sid AND m2.cid = m.cid AND m2.prio > 0"
        "   AND (m2.prio < m.prio OR (m2.prio = m.prio AND m2.widx < m.widx))"
        " )"
        "), "
        "_best_pol AS ("
        " SELECT b.sid, b.cid, substr(b.clause, 1, b.start_pos - 1) AS prefix,"
        " CASE WHEN (t0.prev_gap = ' ' AND ("
        "  tm1.word = 'nao'"
        "  OR (tm2.word = 'nao' AND tm1.prev_gap = ' ')"
        "  OR (tm3.word = 'nao' AND tm2.prev_gap = ' ' AND tm1.prev_gap = ' ')"
        " )) THEN"
        "  CASE b.prio WHEN 1 THEN 'complete' WHEN 2 THEN 'paid' WHEN 3 THEN 'unpaid'"
        "   WHEN 4 THEN 'incomplete' WHEN 5 THEN 'rejected' WHEN 6 THEN 'accepted'"
        "   WHEN 7 THEN 'revoked' WHEN 8 THEN 'active' WHEN 9 THEN 'false' WHEN 10 THEN 'true' END"
        " ELSE"
        "  CASE b.prio WHEN 1 THEN 'incomplete' WHEN 2 THEN 'unpaid' WHEN 3 THEN 'paid'"
        "   WHEN 4 THEN 'complete' WHEN 5 THEN 'accepted' WHEN 6 THEN 'rejected'"
        "   WHEN 7 THEN 'active' WHEN 8 THEN 'revoked' WHEN 9 THEN 'true' WHEN 10 THEN 'false' END"
        " END AS polarity"
        " FROM _best b"
        " JOIN _toks t0 ON t0.sid = b.sid AND t0.cid = b.cid AND t0.widx = b.widx"
        " LEFT JOIN _toks tm1 ON tm1.sid = b.sid AND tm1.cid = b.cid AND tm1.widx = b.widx - 1"
        " LEFT JOIN _toks tm2 ON tm2.sid = b.sid AND tm2.cid = b.cid AND tm2.widx = b.widx - 2"
        " LEFT JOIN _toks tm3 ON tm3.sid = b.sid AND tm3.cid = b.cid AND tm3.widx = b.widx - 3"
        "), "
        "_subj(sid, phase, cid, polarity, rest, after_gap, w_len, acc) AS ("
        " SELECT sid, 0, cid, polarity, prefix, '', 0, '' FROM _best_pol"
        " UNION ALL"
        " SELECT sid,"
        " CASE WHEN phase = 0 THEN 1 ELSE 0 END,"
        " cid, polarity,"
        " CASE WHEN phase = 0 THEN rest"
        "  WHEN after_gap = '' THEN ''"
        "  WHEN w_len > 0 THEN substr(after_gap, w_len + 1)"
        "  ELSE substr(after_gap, 2) END,"
        f" CASE WHEN phase = 0 THEN ltrim(rest, {non_alnum_lit}) ELSE '' END,"
        f" CASE WHEN phase = 0 THEN length(ltrim(rest, {non_alnum_lit}))"
        f"  - length(ltrim(ltrim(rest, {non_alnum_lit}), {alnum_lit})) ELSE 0 END,"
        f" CASE WHEN phase = 1 AND w_len > 0 AND substr(after_gap, 1, w_len) NOT IN {stop_w} THEN"
        "  CASE WHEN acc = '' THEN substr(after_gap, 1, w_len) ELSE acc || ' ' || substr(after_gap, 1, w_len) END"
        " ELSE acc END"
        " FROM _subj WHERE (phase = 0 AND rest != '') OR phase = 1"
        "), "
        "_props(polarity, subject_key) AS ("
        " SELECT polarity, acc FROM _subj WHERE phase = 0 AND rest = '' AND acc != ''"
        ")"
    )


def build_conversation_polarity_trigger_sql(
    cols: set[str],
    *,
    struct_exists: str,
) -> Tuple[str, str]:
    """Retorna expressoes ``(valid_sql, stale_sql)`` para ``trg_int_anc_upd_conversations``."""
    text_exprs = [f"NEW.{col}" for col in ("user_input", "ai_response") if col in cols]
    if not text_exprs:
        return (
            f"CASE WHEN {struct_exists} THEN 1 ELSE 0 END",
            "0",
        )
    unsupported_sql = build_unsupported_text_sql(text_exprs)
    props_cte = build_polarity_propositions_cte(text_exprs)
    claims_col = "interiority_experience_anchor_refs.polarity_claims_json"
    conflict_exists = (
        f"EXISTS ({props_cte}"
        f" SELECT 1 FROM _props p JOIN json_each({claims_col}) c"
        " WHERE json_extract(c.value, '$[0]') = p.polarity"
        " AND json_extract(c.value, '$[1]') = p.subject_key LIMIT 1)"
    )
    claims_missing = f"({claims_col} IS NULL OR NOT json_valid({claims_col}))"
    valid_sql = (
        f"CASE WHEN NOT ({struct_exists}) THEN 0"
        f" WHEN {claims_col} = '[]' THEN 1"
        f" WHEN {claims_missing} THEN valid"
        f" WHEN ({unsupported_sql}) THEN valid"
        f" WHEN ({conflict_exists}) THEN 0"
        " ELSE 1 END"
    )
    stale_sql = (
        f"CASE WHEN NOT ({struct_exists}) THEN 0"
        f" WHEN {claims_col} = '[]' THEN 0"
        f" WHEN {claims_missing} THEN 1"
        f" WHEN ({unsupported_sql}) THEN 1"
        " ELSE 0 END"
    )
    return valid_sql, stale_sql


ANCHOR_POLARITY_MIGRATION_NAME = "experience_anchor_polarity_v1"


def ensure_polarity_claims_backfilled(cursor, *, now_iso: str) -> None:
    """Preenche ``polarity_claims_json`` de ancoras de conversa de forma retomavel."""
    pol_state = cursor.execute(
        "SELECT completed FROM interiority_index_state WHERE index_name = ?",
        (ANCHOR_POLARITY_MIGRATION_NAME,),
    ).fetchone()
    if pol_state is not None and int(pol_state[0]) == 1:
        return
    pending = cursor.execute(
        "SELECT DISTINCT r.experience_id, e.content"
        " FROM interiority_experience_anchor_refs r"
        " JOIN interiority_experiences e ON e.id = r.experience_id"
        " WHERE r.anchor_table = 'conversations'"
        " AND r.polarity_claims_json IS NULL"
    ).fetchall()
    if pending:
        cursor.executemany(
            "UPDATE interiority_experience_anchor_refs"
            " SET polarity_claims_json = ?"
            " WHERE anchor_table = 'conversations' AND experience_id = ?",
            [(encode_polarity_claims_json(str(row[1] or "")), int(row[0])) for row in pending],
        )
    cursor.execute(
        "INSERT OR REPLACE INTO interiority_index_state"
        " (index_name, last_experience_id, completed, updated_at)"
        " VALUES (?, 0, 1, ?)",
        (ANCHOR_POLARITY_MIGRATION_NAME, now_iso),
    )
