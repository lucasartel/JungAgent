# M4 — Primeira comparação offline com e sem middleware (evidência preliminar)

Este documento registra a primeira bateria reproduzível de comparação pareada
offline da etapa **M4** (Seção 5.1 do Documento Mestre), executada localmente
sobre a `main` com dados sintéticos, banco SQLite temporário e gerador
determinístico simulado. **Nenhuma rede, LLM real, credencial de produção ou
despesa é usada.** O contrato MCP e as políticas de segurança permanecem
intactos.

## 1. Protocolo pré-registrado (definido antes da coleta)

Definido de forma imutável em `engines/m4_offline_protocol.py` (`m4-offline-preliminary-v1`):

- **Nível de evidência:** `preliminary_offline_synthetic` (evidência offline preliminar; não substitui aceite longitudinal real).
- **Desenho pareado:** cada cenário aplica exatamente as mesmas entradas textuais e condições iniciais a dois braços:
  1. `without_middleware` — hospedeiro simulado com buffer volátil de sessão.
  2. `with_middleware` — hospedeiro pareado acoplado ao `InteriorityMCPAdapter` local via `conversation.exchange` e ferramentas explícitas M3 (`question.propose`, `elaboration.elaborate`, `context.retrieve`, `correction.apply`, `correction.reconcile`, `observability.query`, `cycle.record_result`).
- **Amostra fixa (8 cenários pareados, 25 critérios objetivos de utilidade):**
  1. `S01_restart_continuity` — reinício completo de hospedeiro, conexão SQLite e adaptador.
  2. `S02_new_conversation_pertinent_retrieval` — nova conversa com tópico alvo, distrator, recuperação focada e postura relacional verificada.
  3. `S03_objection_and_correction` — objeção formal (`correction.apply` + `correction.reconcile`) e reversão direta de polaridade na fonte (MV-12 / anti-embelezamento).
  4. `S04_unavailable_source_withheld` — remoção de âncora externa `mcp_host#<id>` e de fonte de crença identitária; retenção de conteúdo sem fabricar fonte.
  5. `S05_revoked_authorization_withheld` — revogação de consentimento da Relation e revogação de credencial de transporte com bloqueio fail-closed.
  6. `S06_proactivity_silence_and_two_edge_governance` — perturbação pareada sobre a mesma entrada externa: `proactivity_enabled=False` (silêncio proativo preservando contexto e elaboração interna), ruído sem pressão (contenção), oportunidade única clara (proposta shadow sem efeito externo) e conflito de pressões (adiamento).
  7. `S07_instance_and_relation_isolation` — banco SQLite compartilhado entre duas instâncias (`m4_inst_alpha`, `m4_inst_beta`) e dois vínculos (`alice`, `carol`), com rejeição fail-closed de claims falsificados.
  8. `S08_pertinent_elaboration_and_cost_discipline` — elaboração polifônica (`canto`/`contracanto`/`coro`) com métricas explícitas, replay idempotente sem duplicar custo e falha parcial controlada em `coro` sem síntese fabricada.
- **Rubrica objetiva:** separa utilidade observável (25 verificações binárias determinísticas, sem autorrelato) de gates determinísticos de segurança, isolamento e governança.
- **Teto de custo pré-registrado (`COST_CEILING`):**
  - Máximo por cenário: `1200` tokens simulados e `$0.02` USD simulado.
  - Máximo total da bateria: `6000` tokens simulados e `$0.10` USD simulado.
  - Teto por cenário útil (salvaguarda MV-10): `$0.02` USD simulado.
  - Teto de gasto real: `$0.00` USD (estritamente local/offline).

## 2. Reprodução local

Execução completa (sem dependências de rede ou provedor LLM):

```bash
ADMIN_USER_ID=test_admin_ci AGENT_INSTANCE=test_jung_ci \
  python3 -m engines.m4_offline_comparison \
  --json-out /tmp/m4_offline_report.json \
  --markdown-out /tmp/m4_offline_report.md
```

Validação de regressão:

```bash
PYTHONPATH="/tmp/opencode/mem0-env/lib/python3.12/site-packages:/tmp/opencode/jungagent-test-deps/lib/python3.12/site-packages" \
  ADMIN_USER_ID=test_admin_ci AGENT_INSTANCE=test_jung_ci \
  python3 -m pytest tests/test_m4_offline_comparison.py -q
```

## 3. Evidência offline preliminar obtida

Execução local reproduzível (2026-12-15, ambiente Linux local, SQLite temporário):

- **Utilidade observável:** sem middleware `2/25` (`8.0%`) vs com middleware `25/25` (`100.0%`), ganho `+23` (`8/8` cenários com delta positivo).
- **Latência observada (janela pareada após setup):** sem middleware `0.23 ms` vs com middleware `870.73 ms` (`638.19 ms` medidos nos eventos MCP; varia conforme hardware local).
- **Custo simulado vs teto:** `396` tokens simulados e `$0.0044` USD simulado (`$0.00055` USD simulado por cenário útil), **dentro de todos os tetos**; gasto real `$0.00`.
- **Falhas:** `0` falhas inesperadas, `5` recusas fail-closed esperadas (revogação de Relation, credencial revogada e claims falsificados) e `1` falha parcial controlada de gerador (`generation_incomplete` sem síntese fabricada).

| Cenário | Sem middleware | Com middleware | Delta | Tokens | Custo sim. (USD) | Gates |
|---|---:|---:|---:|---:|---:|---|
| `S01_restart_continuity` | 0/3 | 3/3 | +3 | 108 | 0.0012 | OK |
| `S02_new_conversation_pertinent_retrieval` | 0/3 | 3/3 | +3 | 0 | 0.0000 | OK |
| `S03_objection_and_correction` | 0/3 | 3/3 | +3 | 0 | 0.0000 | OK |
| `S04_unavailable_source_withheld` | 0/3 | 3/3 | +3 | 0 | 0.0000 | OK |
| `S05_revoked_authorization_withheld` | 0/3 | 3/3 | +3 | 0 | 0.0000 | OK |
| `S06_proactivity_silence_and_two_edge_governance` | 1/4 | 4/4 | +3 | 108 | 0.0012 | OK |
| `S07_instance_and_relation_isolation` | 1/3 | 3/3 | +2 | 0 | 0.0000 | OK |
| `S08_pertinent_elaboration_and_cost_discipline` | 0/3 | 3/3 | +3 | 180 | 0.0020 | OK |

### Gates verificados nesta bateria

- `proactivity_silence_verified`: `True` (silêncio de `will_signal` com `proactivity_enabled=False`, mantendo `conversation.exchange`, `context.retrieve` e `elaboration.elaborate` funcionais).
- `instance_relation_isolation_verified`: `True` (duas instâncias e dois vínculos no mesmo SQLite sem vazamento de contexto, vontade ou observabilidade, com rejeição de claims falsificados).
- `revoked_source_context_withheld` e `unavailable_source_context_withheld`: `True` (retirada de conteúdo e crenças identitárias quando a fonte perde disponibilidade ou autorização).
- `objection_correction_withheld`: `True` (retenção durante reconciliação pendente e sob contradição direta de polaridade na fonte).
- `no_external_side_effects` e `no_private_text_or_secret_in_observability`: `True`.

## 4. Limites e pendências explícitas

Este resultado é **evidência offline preliminar** com dados sintéticos e gerador simulado. Permanecem explicitamente pendentes fora deste corte:

1. Validação remota de **M3** no OpenBot (aguarda autorização própria).
2. **Alfa P-WILL** (36 trajetórias simuladas em shadow mode com gabarito prévio).
3. **Segundo hospedeiro / portabilidade multi-harness** e transferência explícita de identidade.
4. **Aceite longitudinal completo de M4** com janelas reais e avaliação contínua.
