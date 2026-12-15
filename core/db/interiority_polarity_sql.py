"""Espelho SQLite puro de ``has_direct_polarity_conflict`` para triggers.

Permite avaliar conflitos diretos de polaridade diretamente em
``trg_int_anc_upd_conversations`` sem UDFs Python persistidas, distinguindo
imediatamente edicoes benignas de contradicoes no momento da escrita.

Cobre 100% do espectro Unicode — incluindo letras acentuadas, ``ß``/``ẞ``,
emojis, cirilico, grego, CJK, ligaduras, espacos/delimitadores Unicode, marcas
combinantes e byte NUL (``char(0)`` via fatiamento BLOB) — com paridade exata
ao pipeline ``casefold -> replace('é') -> NFKD -> strip combining`` do avaliador
Python. Linhas sem ``polarity_claims_json`` migrado (ou com JSON invalido)
tambem sao avaliadas sincronamente contra ``interiority_experiences.content``,
sem gerar pendencias ``stale = 1`` nas atualizacoes de conversa.
"""
from __future__ import annotations

from functools import lru_cache
import json
import re
import sys
from typing import Dict, Iterable, List, Sequence, Tuple
import unicodedata

from core.db.interiority_anchor_eval import (
    POLARITY_OPPOSITES,
    extract_polarity_propositions,
)

# Fast-path NFKD + casefold folding for Portuguese/Latin-1/German letters,
# common combining diacritics, and typographic punctuation (0 recursion).
_SQL_FOLD_REPLACEMENTS: Tuple[Tuple[str, str], ...] = (
    ("É", "__copula__"), ("é", "__copula__"),
    *((c, "a") for c in "ÁÀÂÃÄÅáàâãäå"),
    *((c, "e") for c in "ÈÊËèêë"),
    *((c, "i") for c in "ÍÌÎÏíìîï"),
    *((c, "o") for c in "ÓÒÔÕÖóòôõö"),
    *((c, "u") for c in "ÚÙÛÜúùûü"),
    ("Ç", "c"), ("ç", "c"), ("Ñ", "n"), ("ñ", "n"),
    *((c, "y") for c in "ÝŸýÿ"),
    ("ß", "ss"), ("ẞ", "ss"),
    *((c, "") for c in "\u0300\u0301\u0302\u0303\u0308\u0327"),
    ("…", "..."), ("‼", "!!"), ("⁉", "!?"), ("ℹ", "i"),
    *((c, ":") for c in "“”‘’–—«»•"),
    *((c, " ") for c in "\t\r\f\v"),
)

_ASCII_SAFE_CHARS = "\n" + "".join(chr(cp) for cp in range(0x20, 0x7F))
_WORD_CHARS = "abcdefghijklmnopqrstuvwxyz0123456789_"
_ALNUM_CHARS = "abcdefghijklmnopqrstuvwxyz0123456789"
_NON_WORD_ASCII = "".join(
    chr(cp)
    for cp in range(0x20, 0x7F)
    if chr(cp) not in _WORD_CHARS and not ("A" <= chr(cp) <= "Z")
)
_NON_ALNUM_ASCII = _NON_WORD_ASCII + "_"
_RE_WORD_CHAR = re.compile(r"^\w$")
_RE_SPACE_CHAR = re.compile(r"^\s$")


def _to_glob_ranges(cps: Iterable[int]) -> str:
    ranges: List[List[int]] = []
    for cp in sorted(cps):
        if not ranges or cp > ranges[-1][1] + 1:
            ranges.append([cp, cp])
        else:
            ranges[-1][1] = cp
    return "".join(
        f"{chr(a)}-{chr(b)}" if b > a + 1 else (chr(a) + chr(b) if b == a + 1 else chr(a))
        for a, b in ranges
    )


@lru_cache(maxsize=1)
def _unicode_fold_tables() -> Tuple[str, str, str, str]:
    r"""Classifica todos os code points nao-ASCII para dobramento exato em SQLite.

    Qualquer caractere fora de ASCII seguro reduz-se exatamente a:
    - ``''`` (marcas combinantes removidas apos NFKD);
    - ``'_'`` (caracteres ``\w`` nao-ASCII, equivalentes a ``_`` em todas as regexes);
    - mapeamento canonico em ``special_json`` (letras/ligaduras/espacos/pontuacao);
    - ``':'`` (demais simbolos/emojis puramente opacos).
    """
    cat_fn = unicodedata.category
    comb_fn = unicodedata.combining
    decomp_fn = unicodedata.decomposition
    norm_fn = unicodedata.normalize
    empty_cps: List[int] = []
    word_cps: List[int] = []
    special_map: Dict[str, str] = {}

    for cp in range(0x80, sys.maxunicode + 1):
        ch = chr(cp)
        cat = cat_fn(ch)
        if cat in ("Cn", "Co", "Cs"):
            continue
        cf = ch.casefold()
        if cf == ch and not decomp_fn(ch):
            if comb_fn(ch):
                empty_cps.append(cp)
            elif cat[0] == "L":
                word_cps.append(cp)
            elif (cat[0] == "N" or cat in ("Mn", "Mc", "Pc")) and _RE_WORD_CHAR.match(ch):
                word_cps.append(cp)
            elif (cat[0] == "Z" or cat == "Cc") and _RE_SPACE_CHAR.match(ch):
                special_map[ch] = " "
            continue
        if cf == "é":
            special_map[ch] = "__copula__"
            continue
        folded = norm_fn("NFKD", cf)
        stripped = "".join(c for c in folded if not comb_fn(c))
        if not stripped:
            empty_cps.append(cp)
            continue
        out: List[str] = []
        for c in stripped:
            oc = ord(c)
            if oc < 0x80:
                if c == "\n": out.append("\n")
                elif oc in (9, 11, 12, 13, 28, 29, 30, 31, 32): out.append(" ")
                elif "A" <= c <= "Z": out.append("_")
                elif 0x20 <= oc <= 0x7E: out.append(c)
                else: out.append(":")
            elif _RE_SPACE_CHAR.match(c): out.append(" ")
            elif _RE_WORD_CHAR.match(c): out.append("_")
            else: out.append(":")
        mapped = "".join(out)
        if set(mapped) == {":"}:
            continue
        if set(mapped) == {"_"}:
            word_cps.append(cp)
        else:
            special_map[ch] = mapped

    return (
        _to_glob_ranges(empty_cps),
        _to_glob_ranges(word_cps),
        _to_glob_ranges(ord(c) for c in special_map),
        json.dumps(special_map, ensure_ascii=False, separators=(",", ":")),
    )


def extract_polarity_conflict_claims(content: str) -> List[List[str]]:
    """Extrai pares unicos ``[conflict_polarity, subject_key]`` do conteudo."""
    claims = {
        (POLARITY_OPPOSITES[pol], " ".join(words))
        for pol, words in extract_polarity_propositions(content)
        if words and pol in POLARITY_OPPOSITES
    }
    return sorted([list(pair) for pair in claims])


def encode_polarity_claims_json(content: str) -> str:
    """Serializa as afirmacoes de polaridade da experiencia em JSON canonico."""
    return json.dumps(extract_polarity_conflict_claims(content), separators=(",", ":"), ensure_ascii=True)


def _sql_lit(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _sql_in(words: Iterable[str]) -> str:
    return "(" + ", ".join(_sql_lit(w) for w in words) + ")"


def _build_fold_ctes(source_exprs: Sequence[str], *, content_expr: str | None = None, content_cond: str | None = None) -> Tuple[str, str]:
    """Gera CTEs planos (profundidade <= 10) que dobram texto comum para ASCII."""
    raw_rows = [f"SELECT {idx}, CAST(COALESCE({expr}, '') AS BLOB)" for idx, expr in enumerate(source_exprs, start=1)]
    if content_expr is not None:
        cond = f" WHERE {content_cond}" if content_cond else ""
        raw_rows.append(f"SELECT 0, CAST(COALESCE({content_expr}, '') AS BLOB){cond}")
    ctes = [
        f"_raw(sid, b) AS ({' UNION ALL '.join(raw_rows)})",
        (
            "_nul(sid, rest, pos, acc) AS ("
            " SELECT sid, b, instr(b, x'00'), '' FROM _raw WHERE instr(b, x'00') > 0"
            " UNION ALL"
            " SELECT sid,"
            " CASE WHEN pos > 0 THEN substr(rest, pos + 1) ELSE x'' END,"
            " CASE WHEN pos > 0 THEN instr(substr(rest, pos + 1), x'00') ELSE 0 END,"
            " CASE WHEN pos > 0 THEN acc || CAST(substr(rest, 1, pos - 1) AS TEXT) || ':'"
            "  ELSE acc || CAST(rest AS TEXT) END"
            " FROM _nul WHERE length(rest) > 0)"
        ),
        (
            "_f0(sid, txt) AS ("
            " SELECT sid, lower(CAST(b AS TEXT)) FROM _raw WHERE instr(b, x'00') = 0"
            " UNION ALL"
            " SELECT sid, lower(acc) FROM _nul WHERE length(rest) = 0)"
        ),
    ]
    chunks = [_SQL_FOLD_REPLACEMENTS[i : i + 8] for i in range(0, len(_SQL_FOLD_REPLACEMENTS), 8)]
    for step_idx, chunk in enumerate(chunks, start=1):
        expr = "txt"
        for src, dst in chunk:
            if src in ("\t", "\r", "\f", "\v"):
                expr = f"replace({expr}, char({ord(src)}), ' ')"
            else:
                expr = f"replace({expr}, {_sql_lit(src)}, {_sql_lit(dst)})"
        ctes.append(f"_f{step_idx}(sid, txt) AS (SELECT sid, {expr} FROM _f{step_idx - 1})")
    return ", ".join(ctes), f"_f{len(chunks)}"


def build_polarity_propositions_cte(source_exprs: Sequence[str], *, content_expr: str | None = None, content_cond: str | None = None) -> str:
    """Retorna bloco ``WITH RECURSIVE ...`` cujo ultimo CTE e ``_props(sid, polarity, subject_key)``."""
    fold_ctes, last_cte = _build_fold_ctes(source_exprs, content_expr=content_expr, content_cond=content_cond)
    empty_glob, word_glob, special_glob, special_json = _unicode_fold_tables()
    safe_ascii_lit = _sql_lit(_ASCII_SAFE_CHARS)
    empty_glob_lit = _sql_lit(f"[{empty_glob}]")
    word_glob_lit = _sql_lit(f"[{word_glob}]")
    special_glob_lit = _sql_lit(f"[{special_glob}]")
    special_json_lit = _sql_lit(special_json)
    needs_ufold = "(txt GLOB '*[^' || char(10) || ' -~]*')"
    non_word_lit = _sql_lit(_NON_WORD_ASCII)
    word_lit = _sql_lit(_WORD_CHARS)
    non_alnum_lit = _sql_lit(_NON_ALNUM_ASCII)
    alnum_lit = _sql_lit(_ALNUM_CHARS)

    aux_words = _sql_in(("foi", "foram", "esta", "estao"))
    incomp_1 = _sql_in(("incompleto", "incompleta", "incompletos", "incompletas"))
    comp_w = _sql_in(("concluido", "concluida", "concluidos", "concluidas", "completo", "completa", "completos", "completas"))
    paid_w = _sql_in(("quitado", "quitada", "quitados", "quitadas", "pago", "paga", "pagos", "pagas"))
    acc_w = _sql_in(("aceito", "aceita", "aceitos", "aceitas", "aprovado", "aprovada", "aprovados", "aprovadas"))
    rej_w = _sql_in(("recusado", "recusada", "recusados", "recusadas", "rejeitado", "rejeitada", "rejeitados", "rejeitadas"))
    act_w = _sql_in(("ativo", "ativa", "ativos", "ativas"))
    rev_w = _sql_in(("revogado", "revogada", "revogados", "revogadas", "cancelado", "cancelada", "cancelados", "canceladas"))
    true_w = _sql_in(("verdadeiro", "verdadeira", "verdadeiros", "verdadeiras"))
    false_w = _sql_in(("falso", "falsa", "falsos", "falsas"))
    stop_w = _sql_in(("o", "a", "os", "as", "um", "uma", "de", "do", "da", "esta", "estao", "foi", "foram", "e", "copula", "nao", "ja", "em", "ainda", "ficou", "segue"))

    seps = ("char(10)", "'.'", "';'", "','", "'!'", "'?'", "' e '", "' e' || char(10)", "' mas '", "' mas' || char(10)", "' porem '", "' porem' || char(10)", "' ' || char(10)")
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
        "_uf(sid, phase, acc, rest, rem, ch) AS ("
        f" SELECT sid, 0, '', txt, '', '' FROM {last_cte}"
        f" WHERE {needs_ufold}"
        " UNION ALL"
        " SELECT sid,"
        " CASE WHEN phase = 0 THEN 1 ELSE 0 END,"
        " CASE WHEN phase = 0 THEN acc"
        "  WHEN rem = '' THEN acc || rest"
        "  ELSE acc || substr(rest, 1, length(rest) - length(rem)) ||"
        "   CASE"
        "    WHEN ch IN (char(9), char(11), char(12), char(13), char(28), char(29), char(30), char(31)) THEN ' '"
        f"    WHEN ch GLOB {empty_glob_lit} THEN ''"
        f"    WHEN ch GLOB {word_glob_lit} THEN '_'"
        f'    WHEN ch GLOB {special_glob_lit} THEN COALESCE(json_extract({special_json_lit}, \'$."\' || ch || \'"\'), \':\')'
        "    ELSE ':' END"
        " END,"
        " CASE WHEN phase = 0 THEN rest"
        "  WHEN rem = '' THEN ''"
        "  ELSE substr(rem, 2) END,"
        f" CASE WHEN phase = 0 THEN ltrim(rest, {safe_ascii_lit}) ELSE '' END,"
        f" CASE WHEN phase = 0 THEN substr(ltrim(rest, {safe_ascii_lit}), 1, 1) ELSE '' END"
        " FROM _uf WHERE (phase = 0 AND rest != '') OR phase = 1"
        "), "
        "_folded(sid, txt) AS ("
        f" SELECT sid, txt FROM {last_cte} WHERE NOT {needs_ufold}"
        " UNION ALL"
        " SELECT sid, acc FROM _uf WHERE phase = 0 AND rest = ''"
        "), "
        "_ws(sid, txt) AS ("
        " SELECT sid, txt FROM _folded"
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
        "_props(sid, polarity, subject_key) AS ("
        " SELECT sid, polarity, acc FROM _subj WHERE phase = 0 AND rest = '' AND acc != ''"
        ")"
    )


def build_conversation_polarity_trigger_sql(cols: set[str], *, struct_exists: str) -> Tuple[str, str]:
    """Retorna expressoes ``(valid_sql, stale_sql)`` para ``trg_int_anc_upd_conversations``."""
    text_exprs = [f"NEW.{col}" for col in ("user_input", "ai_response") if col in cols]
    if not text_exprs:
        return f"CASE WHEN {struct_exists} THEN 1 ELSE 0 END", "0"
    claims_col = "interiority_experience_anchor_refs.polarity_claims_json"
    valid_pols = _sql_in(sorted(POLARITY_OPPOSITES))
    sub_expr = "json_extract(c.value, '$[1]')"
    claims_missing = (
        f"(CASE WHEN typeof({claims_col}) != 'text' THEN 1"
        f" WHEN NOT json_valid({claims_col}) THEN 1"
        f" WHEN json_type({claims_col}) != 'array' THEN 1"
        f" ELSE EXISTS (SELECT 1 FROM json_each({claims_col}) c WHERE CASE"
        "  WHEN c.type != 'array' THEN 1"
        "  WHEN json_array_length(c.value) != 2 THEN 1"
        "  WHEN json_type(c.value, '$[0]') != 'text' OR json_type(c.value, '$[1]') != 'text' THEN 1"
        f"  WHEN json_extract(c.value, '$[0]') NOT IN {valid_pols} THEN 1"
        f"  WHEN {sub_expr} = '' OR trim({sub_expr}, ' ') != {sub_expr}"
        f"   OR instr({sub_expr}, '  ') > 0 OR {sub_expr} GLOB '*[^a-z0-9 ]*'"
        f"   OR instr(CAST({sub_expr} AS BLOB), x'00') > 0 THEN 1"
        "  ELSE 0 END = 1) END)"
    )
    content_expr = (
        "(SELECT content FROM interiority_experiences"
        " WHERE id = interiority_experience_anchor_refs.experience_id)"
    )
    props_cte = build_polarity_propositions_cte(
        text_exprs, content_expr=content_expr, content_cond=claims_missing
    )
    opposite_match = " OR ".join(
        f"(pe.polarity = {_sql_lit(k)} AND ps.polarity = {_sql_lit(v)})"
        for k, v in sorted(POLARITY_OPPOSITES.items())
    )
    conflict_exists = (
        f"EXISTS ({props_cte}"
        " SELECT 1 FROM _props ps WHERE ps.sid > 0 AND ("
        f" CASE WHEN {claims_missing} THEN"
        "  EXISTS (SELECT 1 FROM _props pe"
        f"   WHERE pe.sid = 0 AND pe.subject_key = ps.subject_key AND ({opposite_match}))"
        " ELSE"
        f"  EXISTS (SELECT 1 FROM json_each({claims_col}) c"
        "   WHERE CASE WHEN c.type = 'array'"
        "    THEN json_extract(c.value, '$[0]') = ps.polarity AND json_extract(c.value, '$[1]') = ps.subject_key"
        "    ELSE 0 END)"
        " END"
        " ) LIMIT 1)"
    )
    valid_sql = (
        f"CASE WHEN NOT ({struct_exists}) THEN 0"
        f" WHEN {claims_col} = '[]' THEN 1"
        f" WHEN ({conflict_exists}) THEN 0"
        " ELSE 1 END"
    )
    return valid_sql, "0"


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
        "SELECT DISTINCT r.experience_id, e.content FROM interiority_experience_anchor_refs r"
        " JOIN interiority_experiences e ON e.id = r.experience_id"
        " WHERE r.anchor_table = 'conversations' AND r.polarity_claims_json IS NULL"
    ).fetchall()
    if pending:
        cursor.executemany(
            "UPDATE interiority_experience_anchor_refs SET polarity_claims_json = ?"
            " WHERE anchor_table = 'conversations' AND experience_id = ?",
            [(encode_polarity_claims_json(str(row[1] or "")), int(row[0])) for row in pending],
        )
    cursor.execute(
        "INSERT OR REPLACE INTO interiority_index_state (index_name, last_experience_id, completed, updated_at)"
        " VALUES (?, 0, 1, ?)",
        (ANCHOR_POLARITY_MIGRATION_NAME, now_iso),
    )
