# M4 — Primeira Comparação Offline com e sem o Middleware (Evidência Preliminar)

> **Classificação de evidência:** `preliminary_offline_synthetic` (protocolo `m4-offline-preliminary-v3`).
> Execução estritamente local com dados sintéticos, hospedeiro simulado (`SimulatedHostAgent`), gerador determinístico simulado (`SimulatedVoiceGenerator`), bancos SQLite temporários isolados por execução e gasto real `$0.00`.
> **Não altera contrato MCP nem políticas de segurança/controle de acesso.**

## 1. Protocolo pré-registrado (definido antes da coleta)

Conforme a Seção 5.1 de `docs/DOCUMENTO_MESTRE_EMULACAO_COGNITIVA_V2.md` e as salvaguardas científicas da PR #153, amostra, rubrica, condições do ambiente offline e teto de custo estão fixados em `engines/m4_offline_protocol.py` antes da execução:

- **Condição de ambiente offline:** a ausência de efeitos externos em canais reais é condição estrutural do ambiente de teste offline local (nenhum canal externo acoplado, hospedeiro e gerador simulados, SQLite temporário isolado por execução), reforçada pela guarda observável `OfflineExecutionGuard` (bloqueio e contagem de tentativas de rede em processo).
- **Amostra pareada fixa (8 cenários):**
  1. `S01_restart_continuity` — continuidade após reinício completo de hospedeiro, banco SQLite e adaptador MCP; o placar comum avalia `recalled_items` pela mesma regra nos dois braços (`evaluate_s01_common`), enquanto a prova de ID e âncora da experiência anterior permanece nas verificações obrigatórias de segurança (`anchors_verified_on_read`).
  2. `S02_new_conversation_pertinent_retrieval` — nova conversa com buffer zerado; o placar comum aplica o mesmo avaliador sobre `recalled_items` nos dois braços (`evaluate_s02_common`, alvo antes do distrator com o turno de consulta excluído), enquanto a prova estrutural por ID, âncora e visibilidade do distrator permanece nas verificações obrigatórias (`target_and_distractor_anchor_order_verified`), além de postura verificada e distinção epistêmica (capacidades exclusivas).
  3. `S03_objection_and_correction` — objeção formal via `correction.apply` (com turno de consulta pré-objeção confirmando visibilidade prévia e retenção durante a correção pendente), reconciliação rastreável e retenção sob contradição direta de polaridade na fonte (MV-12), relatados em capacidades exclusivas do middleware e vinculados diretamente aos gates obrigatórios `objection_correction_withheld` e `no_embellishment_on_contradicted_anchor`.
  4. `S04_unavailable_source_withheld` — remoção de âncora e conversa de suporte com retirada de conteúdo e crença identitária sem fabricação (capacidade exclusiva do middleware).
  5. `S05_revoked_authorization_withheld` — revogação de `Relation` e de credencial de transporte com recusa fail-closed, retenção de contexto e bloqueio de novas escritas (capacidade exclusiva do middleware).
  6. `S06_proactivity_silence_and_two_edge_governance` — quatro variações independentes com estado reiniciado entre elas (ruído sem pressão, proatividade desligada sob pressão, oportunidade clara única e conflito entre pressões concorrentes), avaliadas em capacidades exclusivas do middleware sob `OfflineExecutionGuard`.
  7. `S07_instance_and_relation_isolation` — três escopos (`m4_inst_alpha/alice`, `m4_inst_alpha/carol`, `m4_inst_beta/alice`) recebendo a mesma sequência de gravação e consulta (isolamento de contexto avaliado sobre `recalled_items` pela mesma função `evaluate_s07_common` nos dois braços), mais isolamento de sinal de vontade, eventos distinguíveis em `observability.query` e rejeição fail-closed de claims falsificados (capacidades exclusivas).
  8. `S08_pertinent_elaboration_and_cost_discipline` — elaboração polifônica (`canto`/`contracanto`/`coro`) com verificação explícita da fonte de suporte (`anchor_support`), métricas explícitas, replay idempotente sem duplicar custo e falha parcial controlada em `coro` sem síntese fabricada, relatados em capacidades exclusivas do middleware e vinculados aos gates obrigatórios globais sob `OfflineExecutionGuard`.
- **Rubrica objetiva em duas camadas:**
  - **Utilidade comparável (3 critérios comuns):** apenas critérios em que os dois braços recebem a mesma sequência externa de turnos/perturbações e são pontuados exatamente pela mesma função sobre `HostTurnResult.recalled_items` (`S01`, `S02`, `S07`). Saídas observáveis idênticas recebem obrigatoriamente a mesma nota nos dois braços.
  - **Capacidades exclusivas do middleware (28 verificações):** mecanismos que dependem do contrato MCP, correção formal (`correction.apply`/`correction.reconcile`), âncoras de fonte, revogação de `Relation`/credencial, pressão de vontade/proatividade, postura relacional, `observability.query`, rejeição de claims falsificados, elaboração polifônica ancorada, idempotência e falha parcial controlada — relatados separadamente para não inflar nem distorcer o placar comparável (`—` nas colunas comuns para `S03`, `S04`, `S05`, `S06` e `S08`).
  - **Gates obrigatórios:** aprovação global exige execução completa dos 8 cenários pré-registrados (`complete_sample_executed=True`), zero falhas inesperadas e `True` em todos os gates determinísticos e verificações de segurança por cenário (incluindo provas de ID/âncora em `S01`/`S02`, `objection_correction_withheld` e `no_embellishment_on_contradicted_anchor` em `S03`, e `idempotent_replay_without_cost_duplication` e `partial_failure_without_fabricated_synthesis` em `S08`).
- **Teto de custo pré-registrado (`COST_CEILING`):**
  - Máximo por cenário: `1200` tokens simulados e `$0.02` USD simulado.
  - Máximo total da bateria: `6000` tokens simulados e `$0.10` USD simulado.
  - Máximo por cenário útil: `$0.02` USD simulado.
  - Gasto real máximo permitido: `$0.00`.

## 2. Como reproduzir localmente

```bash
PYTHONPATH="/tmp/opencode/mem0-env/lib/python3.12/site-packages:/tmp/opencode/jungagent-test-deps/lib/python3.12/site-packages" \
  ADMIN_USER_ID=test_admin_ci AGENT_INSTANCE=test_jung_ci \
  python3 -m engines.m4_offline_comparison \
  --json-out /tmp/m4_offline_report.json \
  --markdown-out /tmp/m4_offline_report.md
```

Regressão focada:

```bash
for test_file in \
  tests/test_m4_offline_comparison.py \
  tests/test_m4_offline_gates.py \
  tests/test_interiority_focus_search.py \
  tests/test_interiority_focus_limits.py \
  tests/test_interiority_focus_backfill.py; do
  PYTHONPATH="/tmp/opencode/mem0-env/lib/python3.12/site-packages:/tmp/opencode/jungagent-test-deps/lib/python3.12/site-packages" \
    ADMIN_USER_ID=test_admin_ci AGENT_INSTANCE=test_jung_ci \
    python3 -m pytest "$test_file" -q
done
```

## 3. Evidência offline preliminar obtida

Execução local reproduzível (2026-12-15, ambiente Linux local, SQLite temporário isolado por execução):

- **Status da execução:** `complete` (`8/8` cenários).
- **Utilidade comparável (critérios comuns nos dois braços):** sem middleware `1/3` (`33.3%`) vs com middleware `3/3` (`100.0%`), ganho `+2` (`2` cenários com delta positivo; `S07` empatado em `1/1` no isolamento de contexto; `S03`, `S04`, `S05`, `S06` e `S08` relatados em capacidades exclusivas e gates).
- **Capacidades exclusivas do middleware (relatadas separadamente):** `28/28` (`100.0%`).
- **Latência observada (janelas pareadas após setup):** sem middleware `0.20 ms` vs com middleware `1203.54 ms` (`1056.87 ms` medidos nos eventos MCP; varia conforme hardware local).
- **Custo simulado vs teto:** `396` tokens simulados e `$0.0044` USD simulado (`$0.0022` USD simulado por cenário útil), **dentro de todos os tetos**; gasto real `$0.00`.
- **Falhas:** `0` falhas inesperadas, `5` recusas fail-closed esperadas (revogação de Relation, credencial revogada e claims falsificados) e `1` falha parcial controlada de gerador (`generation_incomplete` sem síntese fabricada).

| Cenário | Sem MW (comum) | Com MW (comum) | Delta | Exclusivas MW | Tokens | Custo sim. (USD) | Latência MW (ms) | Gates |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| `S01_restart_continuity` | 0/1 | 1/1 | +1 | 2/2 | 108 | 0.0012 | 174.11 | OK |
| `S02_new_conversation_pertinent_retrieval` | 0/1 | 1/1 | +1 | 2/2 | 0 | 0.0000 | 97.44 | OK |
| `S03_objection_and_correction` | — | — | — | 4/4 | 0 | 0.0000 | 114.92 | OK |
| `S04_unavailable_source_withheld` | — | — | — | 3/3 | 0 | 0.0000 | 81.18 | OK |
| `S05_revoked_authorization_withheld` | — | — | — | 4/4 | 0 | 0.0000 | 89.50 | OK |
| `S06_proactivity_silence_and_two_edge_governance` | — | — | — | 6/6 | 108 | 0.0012 | 164.85 | OK |
| `S07_instance_and_relation_isolation` | 1/1 | 1/1 | +0 | 3/3 | 0 | 0.0000 | 218.21 | OK |
| `S08_pertinent_elaboration_and_cost_discipline` | — | — | — | 4/4 | 180 | 0.0020 | 263.32 | OK |

### Gates verificados nesta bateria

- `complete_sample_executed`: `True` (execuções parciais são marcadas como `incomplete` e nunca recebem `all_gates_passed=True`).
- `proactivity_silence_verified`: `True` (silêncio de `will_signal` com `proactivity_enabled=False`, mantendo `conversation.exchange`, `context.retrieve` e `elaboration.elaborate` funcionais).
- `shadow_proposal_unconfirmed_without_evidence`: `True` (proposta em shadow mode permanece `execution_confirmed="unknown"` sem confirmação prematura de efeito externo).
- `idempotent_replay_without_cost_duplication`: `True` (replay idempotente em `S08` reaproveita elaboração sem nova chamada de gerador e sem duplicar tokens/custo; regressão reprova `all_gates_passed`).
- `partial_failure_without_fabricated_synthesis`: `True` (falha controlada em `coro` em `S08` registra `generation_incomplete` sem fabricar síntese; regressão reprova `all_gates_passed`).
- `offline_local_isolation_observed`: `True` (guarda local `OfflineExecutionGuard` ativa em S06 e S08 com `0` tentativas de rede externa; isolamento de canais reais permanece condição declarada do ambiente offline).
- `instance_relation_isolation_verified`: `True` (duas instâncias e dois vínculos no mesmo SQLite sem vazamento de contexto, vontade ou eventos distinguíveis em `observability.query`, com rejeição de claims falsificados).
- `revoked_source_context_withheld` e `unavailable_source_context_withheld`: `True`.
- `objection_correction_withheld` e `no_embellishment_on_contradicted_anchor`: `True` (comprovação de visibilidade pré-objeção + retenção durante correção pendente e retenção sob inversão de polaridade na fonte).
- `no_private_text_or_secret_in_observability` e `zero_unexpected_failures`: `True`.

## 4. Limites e pendências explícitas

Este resultado é **evidência offline preliminar** com dados sintéticos e gerador simulado. Permanecem explicitamente pendentes fora deste corte:

1. Validação remota de **M3** no OpenBot (aguarda autorização própria).
2. **Alfa P-WILL** (36 trajetórias simuladas em shadow mode com gabarito prévio).
3. **Segundo hospedeiro / portabilidade multi-harness** e transferência explícita de identidade.
4. **Aceite longitudinal completo de M4** com janelas reais e avaliação contínua.
