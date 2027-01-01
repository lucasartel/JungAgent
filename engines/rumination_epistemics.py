"""A3: say where each piece of rumination material comes from, before a model reads it.

Only the person's own words and admitted reports can support a statement about
them. Dream residue is symbolic, the agent's inference is a hypothesis and
external reading is an idea of the material. These texts are added to the
existing prompts (no extra model call); they carry no private data of their own
except objection fragments that already are inputs of the tension.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, Optional

from core.db.phase_source_lineage import parse_fragment_ids
from core.db.source_kinds import (
    CONVERSATION, DREAM, EXPERIENCE, LOOP_FAILURE, LOOP_MATERIAL, WORK, WORK_READING,
)

_SPEECH, _REPORT, _DREAM, _INFERENCE, _EXTERNAL, _UNKNOWN = (
    "speech", "report", "dream", "inference", "external", "unknown")

_CLASSES = {
    CONVERSATION: _SPEECH, EXPERIENCE: _REPORT, DREAM: _DREAM,
    LOOP_MATERIAL: _INFERENCE, LOOP_FAILURE: _INFERENCE,
    WORK: _EXTERNAL, WORK_READING: _EXTERNAL,
}

_FRAMES = {
    _SPEECH: ("ORIGEM: fala da propria pessoa nesta conversa. So o que ela disse e fato "
              "sobre ela; o que voce deduz e hipotese."),
    _REPORT: ("ORIGEM: relato de experiencia admitida, trazido por um hospedeiro. E um "
              "relato: nao amplie alem do que esta escrito."),
    _DREAM: ("ORIGEM: RESIDUO ONIRICO produzido pelo agente. NAO e fala nem fato do "
             "usuario. Extraia apenas residuo simbolico, formulado como imagem ou hipotese "
             "do sonho; nao atribua nada a pessoa."),
    _INFERENCE: ("ORIGEM: estado interno ou inferencia do proprio agente. NAO e fala do "
                 "usuario. Formule como hipotese reflexiva do agente, nunca como fato "
                 "sobre a pessoa."),
    _EXTERNAL: ("ORIGEM: material externo (leitura ou trabalho). Ideias do material nao "
                "sao crencas nem fatos da pessoa."),
    _UNKNOWN: ("ORIGEM: nao verificada. Trate como hipotese, nunca como fato sobre a "
               "pessoa."),
}

_LABELS = {
    _SPEECH: "fala da pessoa", _REPORT: "relato", _DREAM: "sonho (residuo simbolico)",
    _INFERENCE: "inferencia do agente (hipotese)", _EXTERNAL: "leitura externa",
    _UNKNOWN: "nao verificada",
}


def _class(source_kind: Any) -> str:
    return _CLASSES.get(str(source_kind or ""), _UNKNOWN)


def source_frame(source_kind: Any) -> str:
    """Framing line of the extraction prompt for one ingested material."""
    return _FRAMES[_class(source_kind)]


def _fragments(db: Any, ids: Iterable[int]) -> Dict[int, tuple]:
    """``{id: (source_kind, content)}`` of the given fragment ids."""
    ordered = sorted({int(value) for value in ids})
    if not ordered:
        return {}
    conn = getattr(db, "conn", db)
    marks = ",".join("?" for _ in ordered)
    return {
        int(row[0]): (row[1], str(row[2] or ""))
        for row in conn.execute(
            f"SELECT id, source_kind, content FROM rumination_fragments WHERE id IN ({marks})",
            ordered)
    }


def origin_labels(db: Any, ids: Iterable[int]) -> Dict[int, str]:
    """Origin label per fragment, shown to tension detection."""
    return {key: _LABELS[_class(kind)] for key, (kind, _text) in _fragments(db, ids).items()}


def _support(classes: set) -> str:
    if classes & {_SPEECH, _REPORT}:
        return "apoiado em fala ou relato (fato ancorado apenas no que foi dito)"
    if _EXTERNAL in classes:
        return "apoiado em leitura externa: ideia do material, nao fato sobre a pessoa"
    if classes == {_DREAM}:
        return "apenas residuo de sonho: imagem simbolica, nunca fato sobre a pessoa"
    if classes and classes <= {_DREAM, _INFERENCE}:
        return "apenas inferencia ou sonho do agente: hipotese, nao fato"
    return "origem nao verificada: trate como hipotese"


def synthesis_basis(db: Any, tension: Dict, reopen_kind: Optional[str] = None) -> str:
    """Epistemic standing of each pole, its objections and whether it was reopened."""
    sides = [parse_fragment_ids(tension.get(name)) or set()
             for name in ("pole_a_fragment_ids", "pole_b_fragment_ids")]
    known = _fragments(db, sides[0] | sides[1])
    lines = [
        f"POLO {letter}: {_support({_class(known[i][0]) for i in ids if i in known})}."
        for letter, ids in zip("AB", sides)
    ]
    reopen_kind = reopen_kind or tension.get("reopen_kind")
    if reopen_kind == "counter_evidence":
        lines.append("Esta questao foi reaberta: surgiu material que contesta uma leitura "
                     "anterior. Preserve as duas vozes; nao declare resolvido.")
    elif reopen_kind == "new_evidence":
        lines.append("Esta questao voltou com material novo. A elaboracao anterior nao e "
                     "definitiva: pode mudar, regredir ou continuar aberta.")
    # Only objections that are already pole inputs (covered by the synthesis record).
    objections = (parse_fragment_ids(tension.get("objection_fragment_ids")) or set())
    voices = [known[i][1][:200] for i in sorted(objections) if i in known]
    if voices:
        lines.append("OBJECOES REGISTRADAS (mantenha-as audiveis, sem dissolve-las):")
        lines.extend(f"- {voice}" for voice in voices)
    return "\n".join(lines)
