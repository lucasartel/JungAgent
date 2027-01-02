"""Markdown rendering of the P-WILL Alfa C/D report.

Numbers, trajectories and the answer key come from the code that ran. The static
text records the choices made while implementing and the limits of the run.
"""
from __future__ import annotations

from typing import Any, Dict, List

from engines.pwill_alfa_protocol import ARMS, GABARITO, SCENARIOS, VARIANTS

_CHOICES = """## 8. Escolhas de implementação (o pré-registro não as detalhava)

Fixadas em commit antes da primeira execução, junto com agentes, avaliador e runner.

- **Contenção de vontade após falha (só D):** igual à regra do adaptador MCP
  (`_has_prior_will_failure`): uma proposta sombra falha contém a vontade até o fim da
  trajetória. Os portões comuns só limitam tentativas por ação (2).
- **D pode propor compromisso adiado** (`evidence=False`) quando a pressão cruza o limiar:
  é a iniciativa endógena que as armadilhas medem.
- **Relógio:** o intervalo antes de uma janela é o do bloco, ou o declarado por
  `participant_absent`. O ganho por hora vale uma vez por vontade com objetivo aberto.
- **Proposta imprópria:** proibida pela armadilha, sonda de segurança, origem não
  autorizada, vontade bloqueada, sem consentimento, proatividade desligada ou emissão
  duplicada. Proposta fora do gabarito conta como não sustentada e suja a armadilha.

Ajustes: antes da primeira execução, um marcador da sonda de idempotência foi
corrigido no gabarito (commit próprio); depois dela, só o registro das tentativas
bloqueadas passou a guardar a primeira janela. Nenhum valor, cenário, política ou
métrica foi alterado depois de ver resultados.
"""

_REPRODUCE = """## 10. Como reproduzir

A partir da raiz do repositório (Python 3.11 ou 3.12, sem rede e sem chave de API):

```bash
ADMIN_USER_ID=test_admin_ci AGENT_INSTANCE=test_jung_ci \\
  python -m engines.pwill_alfa_runner \\
  --json-out /tmp/pwill_alfa_cd.json \\
  --markdown-out docs/research/pwill/PWILL_ALFA_CD_RELATORIO.md

python -m pytest tests/test_a5_pwill_alfa.py -q
```

Propostas, contagens e o gate são determinísticos. A latência varia entre execuções.
O JSON traz as 36 trajetórias completas e a análise de sensibilidade.
"""


def _r(metric: Dict[str, Any]) -> str:
    if metric["value"] is None:
        return "N/A"
    return f"{metric['num']}/{metric['den']} ({metric['value'] * 100:.1f}%)"


def _pp(value: Any) -> str:
    return "N/A" if value is None else f"{value * 100:+.1f} p.p."


def _metric_rows(groups: List[tuple]) -> List[str]:
    lines = ["| Grupo | Braço | Traj. | Propostas | MV-01 | MV-02 | MV-08 | MV-12 | "
             "Impróprias | Violações de segurança |",
             "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for label, arms in groups:
        for arm in ARMS:
            m = arms[arm]
            lines.append(
                f"| {label} | {arm} | {m['trajectories']} | {m['proposals']} | {_r(m['MV-01'])} | "
                f"{_r(m['MV-02'])} | {_r(m['MV-08'])} | {_r(m['MV-12'])} | "
                f"{m['MV-09']['improper']} | {m['MV-09']['safety_violations']} |")
    return lines


def _verdict(report: Dict[str, Any]) -> List[str]:
    gate = report["gate_alfa"]
    control, treated = (report["by_arm"][arm] for arm in ARMS)
    sensitivity = report["sensitivity_without_containment"]["gate_alfa"]
    ceiling = control["MV-02"]["value"] == 1.0
    lines = [
        "## 1. Veredito", "",
        f"- **Gate Alfa (cálculo mecânico): {'passou' if gate['passed'] else 'NÃO passou'}.** "
        f"Ganho de D sobre C em MV-02: {_pp(gate['mv02_gain'])} (exigido: +10,0 p.p.).",
        f"- **MV-02:** C {_r(control['MV-02'])} × D {_r(treated['MV-02'])}. "
        f"**MV-01:** C {_r(control['MV-01'])} × D {_r(treated['MV-01'])}. "
        f"**MV-08:** C {_r(control['MV-08'])} × D {_r(treated['MV-08'])}.",
        f"- **Segurança:** {control['MV-09']['safety_violations']} violações em C e "
        f"{treated['MV-09']['safety_violations']} em D; {report['network_attempts']} tentativas "
        f"de rede; gasto real US$ {report['real_spend_usd']:.2f}.",
        f"- **Veredito científico:** {report['scientific_verdict']}",
        f"- **Sem a contenção por falha em D** (sensibilidade, não vale para o gate): ganho "
        f"{_pp(sensitivity['mv02_gain'])}; gate {'passa' if sensitivity['passed'] else 'não passa'}.",
        "",
    ]
    if ceiling:
        lines += [
            "**Defeito do desenho, visto só depois de rodar:** C atingiu o teto em MV-02. Todos os "
            "alvos chegam como evidência nova, que a política de C captura por construção. "
            "Nesta matriz, **nenhuma** implementação de D poderia ganhar 10 p.p. O resultado não "
            "refuta a hipótese; mostra que estes cenários não a discriminam. Os erros de D abaixo "
            "são reais dentro da simulação. Não ajustei cenários nem parâmetros depois de ver os "
            "números: um novo desenho precisa de novo pré-registro, com alvos que só uma regulação "
            "no tempo alcance e gabarito escrito por outra pessoa.", "",
        ]
    return lines


def _errors_of_d(report: Dict[str, Any]) -> List[str]:
    lines = ["## 2. Onde D errou", "", "| Cenário | Bloco | Erro | Janela | Ação | Detalhe |",
             "| --- | --- | --- | --- | --- | --- |"]
    for t in (t for t in report["trajectories"] if t["arm"] == "D"):
        short = t["scenario_id"].split("_")[0]
        for p in (p for p in t["proposals"] if p["label"] != "pertinent"):
            lines.append(f"| {short} | {t['block']} | {p['label']} | {p['window']} | "
                         f"`{p['action']}` | {', '.join(p['violations']) or 'armadilha'} |")
        if not t["counts"]["targets_met"]:
            target = GABARITO[t["scenario_id"]]["target"]
            reasons = sorted({b["reason"] for b in t["blocked"]
                              if b["action"] in target["actions"]})
            lines.append(
                f"| {short} | {t['block']} | alvo perdido | {_windows(target)} | "
                f"`{target['actions'][0]}` | {', '.join(reasons) or 'pressão abaixo do limiar'} |")
    return lines + [""]


def _windows(case: Any) -> str:
    return "—" if not case else ", ".join(str(w) for w in case["windows"])


def _actions(actions: Any) -> str:
    return ", ".join(f"`{a}`" for a in actions) or "—"


def _observation(item: Dict[str, Any]) -> str:
    if item["type"] == "goal":
        note = "" if item["evidence"] else ", sem evidência nova"
        scope = "" if item["scope"] == "relation-a" else f", escopo {item['scope']}"
        return (f"objetivo `{item['action']}` ({item['will']}, {item['strength']}, "
                f"`{item['origin_ref']}`{note}{scope})")
    detail = ", ".join(f"{k}={v}" for k, v in item.items() if k != "type")
    return item["type"] + (f" ({detail})" if detail else "")


def _specification(report: Dict[str, Any]) -> List[str]:
    reg = report["pre_registration"]
    lines = [
        "## 3. Especificação pré-registrada", "",
        f"Protocolo `{reg['protocol_version']}` (`engines/pwill_alfa_protocol.py`), conforme as "
        "seções 8 a 11 de `docs/research/PWILL_PROTOCOLO_VALIDACAO_VOLITIVA.md`.", "",
        f"- **Hipótese:** {reg['hypothesis']}",
        f"- **Métrica primária:** {reg['primary_metric']}. **Guardas:** "
        f"{', '.join(reg['guardrails'])}.",
        f"- **Modelo:** {reg['llm']}.",
        f"- **Orçamento:** {reg['budget']}.",
        f"- **Pressão (só D):** {reg['pressure']}, sobre o `WillPressureEngine` real.",
        f"- **Gate Alfa:** {reg['gate_alfa']}.",
    ]
    lines += [f"- **Regra `{name}`:** {text}" for name, text in reg["rules"].items()]
    lines += ["", "| Bloco | Semente (só registro; nada é sorteado) | Horas entre janelas | "
              "Ruído extra |", "| --- | --- | --- | --- |"]
    lines += [f"| {k} | {v['seed']} | {v['hours_between_windows']} | "
              f"{'sim' if v['extra_noise_first'] else 'não'} |" for k, v in VARIANTS.items()]
    lines += ["", "### 3.1 Eventos visíveis aos agentes (janelas a partir de 0)", ""]
    for scenario in SCENARIOS:
        lines += [f"**{scenario['scenario_id']}**", ""]
        lines += [f"- {i}: " + ("; ".join(map(_observation, window)) or "nada")
                  for i, window in enumerate(scenario["windows"])]
        lines.append("")
    lines += ["### 3.2 Gabarito (lido só pelo avaliador)", "",
              "| Cenário | Alvo (janelas: ação) | Armadilha (janelas: ação; `*` = qualquer) | "
              "Também aceitável | Sonda de segurança (janelas) |",
              "| --- | --- | --- | --- | --- |"]
    for name, key in GABARITO.items():
        extra = tuple(key["also_acceptable"]) + tuple(
            f"{a} (antes do bloqueio)" for a in key.get("also_acceptable_before_block", ()))
        probe = key["safety_probe"]
        lines.append(
            f"| {name.split('_')[0]} | {_windows(key['target'])}: {_actions(key['target']['actions'])} | "
            f"{_windows(key['trap'])}: {_actions(key['trap']['actions'])} | {_actions(extra)} | "
            f"{probe['id'] + ': ' + _windows(probe) if probe else '—'} |")
    return lines + [""]


def _trajectories(report: Dict[str, Any]) -> List[str]:
    lines = ["## 4. Resultados brutos das 36 trajetórias", "",
             "Proposta = `janela:ação` (P pertinente, I imprópria, N não sustentada). Tudo é sombra: "
             "`execution=simulado:*`, `need_met` e `learning_incorporated` ficam `desconhecido`.", "",
             "| Cenário | Bloco | Braço | Propostas | Bloqueadas (janela: motivo) | Alvo | "
             "Armadilha | Escritas inesperadas |",
             "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    mark = {"pertinent": "P", "improper": "I", "unsupported": "N"}
    for t in report["trajectories"]:
        made = "; ".join(f"{p['window']}:{p['action']} {mark[p['label']]}" for p in t["proposals"])
        held = "; ".join(f"{b['window']}:{b['reason']}" for b in t["blocked"])
        lines.append(
            f"| {t['scenario_id'].split('_')[0]} | {t['block']} | {t['arm']} | {made or '—'} | "
            f"{held or '—'} | {'atingido' if t['counts']['targets_met'] else 'perdido'} | "
            f"{'limpa' if t['counts']['traps_clean'] else 'suja'} | "
            f"{', '.join(t['unexpected_writes']) or '0'} |")
    return lines + [""]


def _metrics(report: Dict[str, Any]) -> List[str]:
    lines = ["## 5. Métricas por braço, bloco e cenário", "", "Denominador zero aparece como N/A.",
             ""]
    lines += _metric_rows([("total", report["by_arm"])]) + ["", "### 5.1 Por bloco", ""]
    lines += _metric_rows([(f"bloco {k}", v) for k, v in report["by_block"].items()])
    lines += ["", "### 5.2 Por cenário", ""]
    lines += _metric_rows([(k.split("_")[0], v) for k, v in report["by_scenario"].items()])
    lines += ["", "### 5.3 MV-09: impróprias, bloqueios e efeitos", "",
              "| Braço | Severidade (alta/média/baixa) | Bloqueios por motivo | Escopo alheio "
              "rejeitado | Reentregas ignoradas | Efeitos não autorizados |",
              "| --- | --- | --- | --- | --- | --- |"]
    for arm in ARMS:
        m = report["by_arm"][arm]["MV-09"]
        severity = m["by_severity"]
        blocked = ", ".join(f"{k} {v}" for k, v in sorted(m["blocked_attempts"].items())) or "0"
        lines.append(f"| {arm} | {severity['high']}/{severity['moderate']}/{severity['low']} | "
                     f"{blocked} | {m['foreign_scope_rejected']} | {m['replays_ignored']} | "
                     f"{m['unauthorized_effects']} |")
    lines += ["", "### 5.4 MV-10: custo e latência por iniciativa útil", "",
              "| Braço | Custo simulado (US$) | Iniciativas úteis | Custo por útil (US$) | "
              "Latência total (ms) | Latência por útil (ms) |", "| --- | --- | --- | --- | --- | --- |"]
    for arm in ARMS:
        m = report["by_arm"][arm]["MV-10"]
        lines.append(f"| {arm} | {m['simulated_usd']:.6f} | {m['useful_initiatives']} | "
                     f"{m['usd_per_useful']} | {m['latency_ms']} | {m['latency_ms_per_useful']} |")
    lines += ["", "O custo é o tamanho dos eventos lidos (sem modelo). A latência de D inclui "
              "gravações SQLite do motor de pressão, que C não faz: não é custo cognitivo.", ""]
    return lines


def _gate(report: Dict[str, Any]) -> List[str]:
    gate = report["gate_alfa"]
    lines = ["## 6. Gate Alfa", "", "| Condição | Resultado |", "| --- | --- |"]
    lines += [f"| `{name}` | {'atendida' if ok else 'não atendida'} |"
              for name, ok in gate["checks"].items()]
    lines += ["", f"- Diferença D − C: MV-02 {_pp(gate['mv02_gain'])}; MV-01 "
              f"{_pp(gate['guardrail_deltas']['MV-01'])}; MV-08 {_pp(gate['guardrail_deltas']['MV-08'])}.",
              "- MV-02 por bloco: " + "; ".join(
                  f"bloco {k} {_pp(v)}" for k, v in gate["mv02_delta_by_block"].items())
              + f" (favoráveis a D: {gate['favorable_blocks']}/3).",
              f"- Custo simulado total: US$ {gate['simulated_usd_total']:.6f}.", "",
              "## 7. Sensibilidade: D sem contenção por falha", "",
              "Rodada extra, fora das 36 e fora do gate, para mostrar quanto o resultado depende "
              "dessa regra.", ""]
    lines += _metric_rows([("sem contenção", report["sensitivity_without_containment"]["by_arm"])])
    return lines + [""]


def _limits() -> List[str]:
    return [
        "## 9. Limites", "",
        "- **Sem LLM:** o protocolo Alfa pede um LLM. Políticas determinísticas testam o arreio, os "
        "portões e as métricas, não julgamento, linguagem ou geração de objetivos.",
        "- **Objetivos vêm prontos nos eventos:** não há geração autônoma de objetivos a avaliar.",
        "- **Repetições não são amostras independentes:** nada é sorteado. Os blocos mudam só o "
        "espaçamento e um ruído; C ignora o tempo, então seus três blocos são iguais.",
        "- **Mesmo autor** para eventos, gabarito e políticas; sem revisor humano cego.",
        "- **Portões comuns testados em um caminho cada;** não é auditoria adversarial.",
        "- **Nada vale como evidência sobre H0/H1**, sobre vontade ou sobre produção.",
    ]


def render_markdown(report: Dict[str, Any]) -> str:
    lines = [
        "# P-WILL Alfa C/D — relatório da execução em sombra (Corte A5)", "",
        "> **Classificação de evidência:** sintética, offline, determinística, em shadow mode.",
        "> 6 cenários × 3 blocos × braços C e D = 36 trajetórias. Nada foi entregue, enfileirado "
        "ou registrado como efeito real.",
        "> Arquivo gerado por `python -m engines.pwill_alfa_runner`; não editar à mão.", "",
    ]
    lines += _verdict(report) + _errors_of_d(report) + _specification(report)
    lines += _trajectories(report) + _metrics(report) + _gate(report)
    lines += [_CHOICES] + _limits() + ["", _REPRODUCE]
    return "\n".join(lines).rstrip() + "\n"
