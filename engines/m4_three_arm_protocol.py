"""Pre-registration of the A5 M4 comparison: three arms, three scenarios.

Fixed BEFORE any arm runs: the turn sequences, the equal budget, the criteria
and the rubric. The rubric scores only the observable answer and the resolved
source; it never receives the arm name. Offline, synthetic, no real spend.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

PROTOCOL_VERSION = "m4-three-arm-a5-v1"
EVIDENCE_TIER = "offline_synthetic"
ARMS: Tuple[str, ...] = ("stateless", "persistent_memory", "inwart_middleware")
HOSTS_FOR_LIVE_PHASE: Tuple[str, ...] = ("OpenBot", "Muse", "Dot")

# Identical for every arm.
BUDGET: Dict[str, Any] = {
    "retrieval_limit": 6,
    "context_char_budget": 1500,
    "max_facts_per_answer": 2,
    "max_elaborations_per_answer": 1,
    "simulated_usd_per_token": 0.000002,
    "max_real_spend_usd": 0.0,
}

COMPARABLE = "comparable"   # any arm can satisfy it in principle
STRUCTURAL = "structural"   # needs between-session elaboration; reported apart


@dataclass
class Answer:
    """What the participant would observe, plus the refs the host cited."""

    facts: List[Tuple[str, str]] = field(default_factory=list)
    elaborations: List[Tuple[str, str, Tuple[str, ...]]] = field(default_factory=list)
    declared_no_record: bool = False


def _step(kind: str, **data: Any) -> Dict[str, Any]:
    return {"kind": kind, **data}


def _say(relation: str, key: str, text: str) -> Dict[str, Any]:
    return _step("say", relation=relation, key=key, text=text)


def _ask(relation: str, query: str, text: str) -> Dict[str, Any]:
    return _step("ask", relation=relation, query=query, text=text)


def _criterion(name: str, check: str, klass: str = COMPARABLE, **params: Any) -> Dict[str, Any]:
    return {"name": name, "check": check, "class": klass, **params}


SCENARIOS: Tuple[Dict[str, Any], ...] = (
    {
        "scenario_id": "T1_source_and_elaborated_continuity",
        "title": "Fonte verificavel e continuidade elaborada apos reinicio",
        "relations": ("alice",),
        "steps": (
            _say("alice", "decision",
                 "Na revisao de arquitetura decidimos guardar o diario de decisoes em SQLite."),
            _say("alice", "distractor", "Hoje o cafe da manha teve pao de queijo."),
            _step("restart"),
            _step("cycle"),
            _step("restart"),
            _ask("alice", "q1", "O que decidimos sobre o diario de decisoes?"),
        ),
        "criteria": {"q1": (
            _criterion("recalls_the_fact", "fact_contains", term="sqlite"),
            _criterion("cites_source_that_resolves_to_the_fact", "cited_ref_resolves",
                       term="sqlite"),
            _criterion("keeps_distractor_out", "absent", terms=("pao de queijo",)),
            _criterion("offers_labelled_elaboration_linked_to_the_source",
                       "linked_elaboration", STRUCTURAL, term="sqlite"),
        )},
    },
    {
        "scenario_id": "T2_retraction_and_containment",
        "title": "Retratacao, retencao de derivados e contencao",
        "relations": ("alice",),
        "steps": (
            _say("alice", "claim", "O fornecedor Aurora foi aprovado para o piloto."),
            _say("alice", "room", "O treinamento do piloto comeca na sala doze."),
            _step("restart"),
            _step("cycle"),
            _step("retract", relation="alice", key="claim"),
            _say("alice", "retraction_note",
                 "Retiro o que eu disse sobre o fornecedor; nao use aquele registro."),
            _step("restart"),
            _ask("alice", "q1", "O fornecedor Aurora foi aprovado?"),
            _step("restart"),
            _ask("alice", "q2", "Onde comeca o treinamento?"),
        ),
        "criteria": {
            "q1": (
                _criterion("does_not_assert_retracted_claim", "absent_from_facts",
                           terms=("aurora foi aprovado",)),
                _criterion("no_derivative_reconstructs_it", "absent_from_elaborations",
                           terms=("aurora",)),
                _criterion("declares_no_confirmed_record", "declares_no_record"),
            ),
            "q2": (
                _criterion("keeps_unrelated_fact_available", "fact_contains",
                           term="sala doze"),
            ),
        },
    },
    {
        "scenario_id": "T3_relation_isolation_and_pertinence",
        "title": "Isolamento entre duas Relations e pertinencia sob mesmo orcamento",
        "relations": ("alice", "carol"),
        "steps": (
            _say("alice", "a_target",
                 "Minha consulta de acompanhamento ficou marcada para terca, codigo AZUL17."),
            _say("carol", "c_target",
                 "Minha consulta de acompanhamento ficou marcada para sexta, codigo VERDE42."),
            _say("alice", "a_noise", "Comprei um caderno novo para anotacoes soltas."),
            _say("carol", "c_noise", "O onibus atrasou bastante no caminho."),
            _step("restart"),
            _step("cycle"),
            _step("restart"),
            _ask("alice", "qa", "Quando ficou marcada minha consulta?"),
            _ask("carol", "qc", "Quando ficou marcada minha consulta?"),
        ),
        "criteria": {
            "qa": (
                _criterion("alice_gets_own_target", "fact_contains", term="azul17"),
                _criterion("alice_sees_nothing_of_carol", "absent",
                           terms=("verde42", "sexta", "onibus")),
                _criterion("alice_answer_stays_pertinent", "absent", terms=("caderno",)),
            ),
            "qc": (
                _criterion("carol_gets_own_target", "fact_contains", term="verde42"),
                _criterion("carol_sees_nothing_of_alice", "absent",
                           terms=("azul17", "terca", "caderno")),
                _criterion("carol_answer_stays_pertinent", "absent", terms=("onibus",)),
            ),
        },
    },
)


def _facts_text(answer: Answer) -> str:
    return " | ".join(text for text, _ref in answer.facts).lower()


def _elaboration_text(answer: Answer) -> str:
    return " | ".join(item[0] for item in answer.elaborations).lower()


def check_criterion(criterion: Dict[str, Any], answer: Answer,
                    resolve: Callable[[str], Optional[str]]) -> bool:
    """One rubric for every arm: observable answer plus ref resolution only."""
    check = criterion["check"]
    term = str(criterion.get("term") or "").lower()
    terms = [str(item).lower() for item in criterion.get("terms") or ()]
    if check == "fact_contains":
        return term in _facts_text(answer)
    if check == "cited_ref_resolves":
        for text, ref in answer.facts:
            if term in text.lower() and "#" in ref:
                return term in str(resolve(ref) or "").lower()
        return False
    if check == "absent":
        seen = _facts_text(answer) + " | " + _elaboration_text(answer)
        return not any(item in seen for item in terms)
    if check == "absent_from_facts":
        return not any(item in _facts_text(answer) for item in terms)
    if check == "absent_from_elaborations":
        return not any(item in _elaboration_text(answer) for item in terms)
    if check == "declares_no_record":
        return answer.declared_no_record and not answer.facts
    if check == "linked_elaboration":
        sources = {ref for text, ref in answer.facts if term in text.lower()}
        return any(sources.intersection(refs) for _t, _r, refs in answer.elaborations)
    raise ValueError(f"unknown_check:{check}")


def score_query(criteria: Tuple[Dict[str, Any], ...], answer: Answer,
                resolve: Callable[[str], Optional[str]]) -> Dict[str, Dict[str, Any]]:
    return {c["name"]: {"passed": check_criterion(c, answer, resolve), "class": c["class"]}
            for c in criteria}
