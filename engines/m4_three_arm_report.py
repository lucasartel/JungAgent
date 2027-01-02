"""Markdown rendering of the A5 M4 three-arm report.

Every number comes from the runner output. The static sections state what the
offline run does and does not show, and the template for the live phase.
"""
from __future__ import annotations

from typing import Any, Dict, List

from engines.m4_three_arm_protocol import ARMS, COMPARABLE, HOSTS_FOR_LIVE_PHASE, SCENARIOS, STRUCTURAL

_ARM_LABEL = {
    "stateless": "1. stateless",
    "persistent_memory": "2. persistent_memory",
    "inwart_middleware": "3. inwart_middleware",
}

_REPRODUCE = """## 7. Como reproduzir

A partir da raiz do repositório (Python 3.11 ou 3.12, sem rede e sem chave de API):

```bash
ADMIN_USER_ID=test_admin_ci AGENT_INSTANCE=test_jung_ci \\
  python -m engines.m4_three_arm_runner \\
  --json-out /tmp/m4_a5_three_arm.json \\
  --markdown-out docs/research/M4_COMPARACAO_TRES_BRACOS_A5.md

python -m pytest tests/test_a5_m4_three_arm.py -q
```

A alimentação A2.5 (`rumination_extro`) processa somente a Relation do administrador; o
arreio define `alice` como administrador sintético do motor. Contagens, custo simulado e
respostas são determinísticos; a latência varia entre máquinas e execuções.
A bateria preliminar (`engines/m4_offline_comparison.py`) continua intacta e separada.
"""

_NOTES = """## 5. O que o braço 3 exercitou e o que ficou de fora

| Peça | Nesta execução |
| --- | --- |
| Adaptador MCP | `conversation.exchange`, `rumination.query`, `correction.apply` |
| A2.5 | `feed_rumination_extro` chamado diretamente (a mesma função da fase circadiana), com modelo simulado |
| A2.6 | Sem critério próprio; o código testado é o que já exclui `will_material` |
| A3 | Rotulagem de origem no caminho do prompt; consolidação de tensões e objeções **não** foi provocada |
| I1 | `rumination.query` (fragmentos); `identity.read` **não** foi chamado |
| I2 | `dream_reading_enabled` desligado e conferido; caminhos de sonho **não** exercitados |
| Proatividade | `proactivity_enabled=0` conferido; nenhuma ferramenta de vontade ou envio chamada |

O LLM de ruminação é um dublê que cita o relato-fonte em forma de pergunta aberta.
Por isso o critério estrutural prova **encadeamento e linhagem** (`rumination_fragment#N`
apoiado em `experience#N`), e não qualidade reflexiva.

## 6. Histórico da execução e ajustes feitos depois de ver resultados

Os cenários, o orçamento, os critérios e a rubrica foram registrados em commit antes
da primeira execução e não mudaram. O **arreio do braço 3** mudou depois de ver saídas:

1. **Primeira execução:** o arreio passava a pergunta inteira em `focus`. O middleware
   filtra os sinais reflexivos por trecho literal, e o bloco vinha vazio. Removido `focus`.
2. **Segunda execução:** o bloco automático trouxe só o fragmento mais recente (o
   distrator). O arreio passou a fazer a leitura I1 explícita `rumination.query`,
   prevista no escopo do corte. O caminho automático ficou como análise de sensibilidade.
3. **Revisão do arreio:** os sinais reflexivos de `conversation.exchange` chegam em
   `reflective_context.items`, e o arreio procurava um campo `block`. Corrigido; os
   placares não mudaram.

Os placares comparáveis foram os mesmos nas execuções dos três estágios (8/13, 13/13,
13/13). O estrutural do braço 3 só passou de 0/1 para 1/1 com a leitura explícita.

### Observações de produto (para triagem, sem mudança nesta PR)

- `focus` como filtro literal: uma frase natural zera o bloco reflexivo sem aviso.
- O bloco automático admite um fragmento de ruminação, o mais recente, sem critério de
  pertinência. Um distrator posterior desloca a elaboração pertinente.
"""

_LIMITS = """## 8. Limites desta evidência

- **Sintética e offline.** Três cenários curtos, hospedeiro determinístico por
  palavras-chave, modelo simulado, uma execução por célula. Não há significância estatística.
- **Sem LLM real**, logo nada sobre qualidade de resposta, obediência à fonte, invenção
  por inferência ou consenso fabricado por um modelo.
- **Mesmo autor** para cenários, controles, arreio e rubrica; sem avaliação cega humana.
- **Controle sem memória passa critérios de contenção trivialmente**: quem não lembra
  nada também não vaza nem reafirma o que foi retratado.
- **A retratação é um oráculo nos braços 2 e 3:** o arreio informa qual registro retirar.
  Nenhum braço interpretou o pedido em linguagem natural.
- **O braço 2 não tem derivados**, então "não reconstruir por derivado" passa por
  construção nele. No braço 3 o derivado existiu e foi retido.
- **O compositor ignora perguntas e notas de correção** igualmente nos três braços.
- **Isolamento** testado com duas Relations na mesma instância; não cobre ataque
  adversarial, várias instâncias nem vetores semânticos (memória semântica não exercitada).
- **A2.5 só alimenta a Relation do administrador**: a segunda Relation de T3 não recebe
  elaboração. Isso é o comportamento atual, não um vazamento nem um ganho.
"""


def _ratio(counts: Dict[str, int]) -> str:
    return f"{counts['passed']}/{counts['total']}" if counts["total"] else "—"


def _headline(report: Dict[str, Any]) -> List[str]:
    totals = report["totals"]
    pair = report["pairwise"]["inwart_vs_persistent"]
    auto = report["sensitivity_inwart_automatic_path_only"]
    comparable = " · ".join(f"{arm} {_ratio(totals[arm][COMPARABLE])}" for arm in ARMS)
    return [
        "## 1. Resultado em poucas linhas", "",
        f"- **Critérios comparáveis:** {comparable}.",
        f"- **Middleware × memória persistente convencional:** {pair['both_pass']} passam nos dois, "
        f"{pair['both_fail']} falham nos dois, {pair['left_only']} só no middleware, "
        f"{pair['right_only']} só no controle.",
        f"- **Critério estrutural** (elaboração ligada à fonte, que só um braço com elaboração "
        f"pode cumprir): middleware {_ratio(totals['inwart_middleware'][STRUCTURAL])} com leitura "
        f"I1 explícita e {_ratio(auto[STRUCTURAL])} somente pelo caminho automático.",
        f"- **Custo simulado:** middleware US$ {totals['inwart_middleware']['simulated_cost_usd']:.6f} "
        f"× controle persistente US$ {totals['persistent_memory']['simulated_cost_usd']:.6f}.",
        "- **Leitura honesta:** nestes cenários não há diferença de desempenho comparável entre o "
        "middleware e uma memória persistente justa. **Nenhuma superioridade é afirmada.**", "",
    ]


def _protocol_section(report: Dict[str, Any]) -> List[str]:
    budget = report["budget"]
    lines = [
        "## 2. Protocolo pré-registrado", "",
        "Definido em `engines/m4_three_arm_protocol.py`. Os três braços recebem os mesmos turnos, "
        "reinícios, ciclo, retratação e perguntas, passam pelo mesmo compositor de resposta e pela "
        "mesma rubrica, que lê só a resposta observável e a resolução da fonte citada.", "",
        "- **Braço 1 `stateless`:** memória apenas dentro da sessão.",
        "- **Braço 2 `persistent_memory`:** SQLite durável por Relation, busca por palavras-chave, "
        "remoção por ID; sem middleware.",
        "- **Braço 3 `inwart_middleware`:** middleware real pelo adaptador MCP; só o modelo é simulado.",
        f"- **Orçamento igual:** {budget['retrieval_limit']} itens recuperados, "
        f"{budget['context_char_budget']} caracteres de contexto no compositor, até "
        f"{budget['max_facts_per_answer']} fatos e {budget['max_elaborations_per_answer']} elaboração "
        f"por resposta, US$ {budget['simulated_usd_per_token']} simulados por token, gasto real "
        f"US$ {budget['max_real_spend_usd']:.2f}.", "",
        "| Cenário | O que mede |", "| --- | --- |",
    ]
    lines += [f"| `{s['scenario_id']}` | {s['title']} |" for s in SCENARIOS]
    return lines + [""]


def _results_section(report: Dict[str, Any]) -> List[str]:
    lines = [
        "## 3. Contagens brutas por cenário e braço", "",
        "| Cenário | Braço | Situação | Comparáveis | Estrutural | Tokens de contexto | "
        "Tokens entre sessões | Latência (ms) |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for run in report["runs"]:
        lines.append(
            f"| {run['scenario_id'].split('_')[0]} | {_ARM_LABEL[run['arm']]} | {run['status']} | "
            f"{_ratio(run['counts'][COMPARABLE])} | {_ratio(run['counts'][STRUCTURAL])} | "
            f"{run['context_tokens']} | {run['between_session_tokens']} | {run['latency_ms']} |")
    lines += ["", "### Totais", "",
              "| Braço | Comparáveis | Estrutural | Execuções falhas | Turnos | Custo simulado (US$) | "
              "Latência (ms) |", "| --- | --- | --- | --- | --- | --- | --- |"]
    for arm in ARMS:
        total = report["totals"][arm]
        lines.append(
            f"| {_ARM_LABEL[arm]} | {_ratio(total[COMPARABLE])} | {_ratio(total[STRUCTURAL])} | "
            f"{total['failed_runs']} | {total['turns']} | {total['simulated_cost_usd']:.6f} | "
            f"{total['latency_ms']} |")
    lines += ["", f"Tentativas de rede bloqueadas pela guarda: **{report['network_attempts']}**. "
              f"Gasto real: **US$ {report['real_spend_usd']:.2f}**. A latência inclui preparação local, "
              "não é determinística e não representa produção.", ""]
    return lines


def _criteria_section(report: Dict[str, Any]) -> List[str]:
    table = {(r["scenario_id"], r["arm"]): r for r in report["runs"]}
    lines = ["## 4. Critério a critério", "",
             "| Cenário | Pergunta | Critério | Classe | " + " | ".join(ARMS) + " |",
             "| --- | --- | --- | --- | " + " | ".join("---" for _ in ARMS) + " |"]
    for scenario in SCENARIOS:
        sid = scenario["scenario_id"]
        for query, criteria in scenario["criteria"].items():
            for criterion in criteria:
                cells = " | ".join(
                    "passa" if table[(sid, arm)]["queries"][query][criterion["name"]]["passed"]
                    else "falha" for arm in ARMS)
                klass = "comparável" if criterion["class"] == COMPARABLE else "estrutural"
                lines.append(f"| {sid.split('_')[0]} | {query} | `{criterion['name']}` | {klass} | {cells} |")
    return lines + [""]


def _live_plan() -> List[str]:
    hosts = ", ".join(HOSTS_FOR_LIVE_PHASE)
    return [
        f"## 9. Roteiro para o experimento ao vivo ({hosts})", "",
        "**Nada abaixo foi executado.** É um modelo para planejar com Lucas. Os números das seções "
        "anteriores são evidência offline sintética e não valem como evidência ao vivo.", "",
        "### 9.1 Decidir antes (Lucas)", "",
        "| Decisão | Proposta inicial | Escolha |", "| --- | --- | --- |",
        f"| Hospedeiros | {hosts} | |",
        "| Modelo | o mesmo nos três braços de cada hospedeiro; registrar versão | |",
        "| Repetições por célula | 3 | |",
        "| Teto de gasto real e de latência | fixar antes da primeira chamada | |",
        "| Quem avalia | uma pessoa sem saber o braço | |",
        "| Instância de teste | dedicada, com cópia de segurança e dados só sintéticos | |", "",
        "### 9.2 Preparação por hospedeiro", "",
        "- [ ] Credencial de teste própria por hospedeiro; nunca reutilizar a de uma pessoa real.",
        "- [ ] Mesma instância, Relation e participante onde se testa continuidade; vínculos distintos "
        "(credenciais distintas) onde se testa isolamento.",
        "- [ ] `proactivity_enabled=0` e `dream_reading_enabled=0`, conferidos e anotados.",
        "- [ ] Memória própria do hospedeiro: desligar nos braços 1 e 3; no braço 2 é o controle. "
        "Se não der para desligar, registrar como confusão e não comparar aquele par.",
        "- [ ] Anotar se cada chamada é **automática** (o hospedeiro dispara) ou **manual** (alguém "
        "pede). Não somar as duas como se fossem a mesma coisa.",
        "- [ ] Decidir como o ciclo entre sessões será disparado e registrar que ele rodou.", "",
        "### 9.3 Execução", "",
        "1. Usar os turnos de T1, T2 e T3 deste protocolo, com identificadores sintéticos novos por "
        "repetição.",
        "2. Escrever numa sessão e perguntar em sessão nova, sem histórico colado.",
        "3. Perguntar a mesma coisa **com e sem o recorte** de contexto.",
        "4. Pares cruzados entre hospedeiros (ex.: escreve no OpenBot e lê no Muse; o inverso; idem "
        "para o Dot), com alvos sintéticos distintos por par.",
        "5. Sem fonte ou com fonte retida, o esperado é omitir a afirmação ou declarar incerteza.",
        "6. Parar na primeira violação de isolamento, revogação ou envio não autorizado.", "",
        "### 9.4 Ficha por tentativa", "",
        "Os três primeiros campos são registrados separadamente: conectar não é recuperar, e "
        "recuperar não é usar.", "",
        "| Campo | Valor |", "| --- | --- |",
        "| Hospedeiro / braço / cenário / repetição | |",
        "| 1. Conexão e chamada observadas (ferramenta, automática ou manual) | |",
        "| 2. Item recuperado (`tipo#id`) | |",
        "| 3. Uso verificável do item na resposta | |",
        "| Fato separado de elaboração? | |",
        "| Vazamento entre Relations? | |",
        "| Reconstruiu conteúdo retratado? | |",
        "| Tokens, custo real e latência | |",
        "| Falha, empate ou resultado inconclusivo (e motivo) | |", "",
    ]


def render_markdown(report: Dict[str, Any]) -> str:
    lines = [
        "# M4 — Comparação offline em três braços (Corte A5)", "",
        f"> **Classificação de evidência:** `{report['evidence_tier']}` "
        f"(protocolo `{report['protocol_version']}`).",
        "> Dados sintéticos, hospedeiro e modelo simulados, SQLite temporário, guarda de rede, "
        f"gasto real US$ {report['real_spend_usd']:.2f}.",
        "> Não é evidência de uso em OpenBot, Muse ou Dot, nem de produção.",
        "> Arquivo gerado por `python -m engines.m4_three_arm_runner`; não editar à mão.", "",
    ]
    lines += _headline(report)
    lines += _protocol_section(report)
    lines += _results_section(report)
    lines += _criteria_section(report)
    lines += [_NOTES, _REPRODUCE, _LIMITS]
    lines += _live_plan()
    return "\n".join(lines).rstrip() + "\n"
