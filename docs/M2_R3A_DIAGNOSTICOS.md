# M2/R3a — Diagnostico de fallback e proatividade sob o contrato M2

**Status:** corte implementado e testado localmente; **nao declara aceite
integral do M2 nem do R3a/R3b/R3c**. Base: `origin/main` apos as PRs #121
(M0), #122 (M1), #123 (isolamento M2) e #124 (ajustes de revisao M2).

Este corte cumpre o item **"R3a adaptado ao novo contrato"** do
`docs/M2_CORTE_ISOLAMENTO.md`: os diagnosticos de fallback
(`agent_will_states`/`agent_meta_consciousness`) e de proatividade
(`proactive_approaches`, cooldown relacional) passam a resolver escopo com a
mesma verificacao M2 do circuito de interioridade — isolamento por instancia
e Relation, trilha de revisao preservada e falhas observaveis e fechadas.
Nada aqui altera politica de seguranca, habilita execucao autonoma, envia
mensagens ou toca producao.

## Inventario dos fluxos de diagnostico (estado antes do corte)

| Familia | Pontos de entrada | Escopo antes |
|---|---|---|
| Telemetria de fallback | `compute_table_fallback_telemetry` (`engines/fallback_diagnostics.py`), produtores `WillEngine.refresh_cycle_state` e `AgentMetaConsciousnessEngine.generate_cycle_reading`, leitores admin/CLI | `user_id` + clausula livre do chamador; claim de `relation_id` aceito como estava (`engines/will_scope.resolve_will_scope` so confrontava a instancia, e so quando a linha existia) |
| Proatividade | `generate_pressure_based_message_with_diagnostics`, `_relational_cooldown_until`, `_last_proactive_timestamp`, leituras de `proactive_approaches` | resolvedor canonico em parte dos fluxos; claim de Relation sem verificacao de posse; cooldown legado decidia com historico de qualquer instancia |
| Payload do Will | `_latest_meta_consciousness` (`will_engine.py`) e ganhos de pressao (`will_pressure.py`) | `WHERE user_id = ?` apenas — leitura metaconsciente de OUTRA instancia entrava no diagnostico |

Testes existentes preservados: `tests/test_r3b_fallback_diagnostics.py`,
`test_r3c_proactive_diagnostics.py`, `test_r3c_scoped_cooldown_*.py`,
`test_c12g_admin_proactive_scope.py`, `test_c12g_remaining_raw_scopes.py`,
`test_c12g_revocation_raw_queries.py`, `test_will_relation_scope.py` e os
`tests/test_m2_*` (circuito) seguem verdes e inalterados.

## O que este corte cobre

| Garantia | Como fica | Teste |
|---|---|---|
| Isolamento por instancia e Relation nos diagnosticos | Escopo resolvido por `scope_context`/`resolve_will_scope` e filtrado em SQL (`scope_where_clause`); cada escopo diagnostica so as proprias linhas de `agent_will_states` | `tests/test_m2_r3a_diagnostics_isolation.py::test_fallback_telemetry_is_isolated_per_instance_and_relation` |
| Vazamento de leitura metaconsciente | `_latest_meta_consciousness` (`will_engine.py`) passa a filtrar por instancia canonica (com `NULL` = migracao sem carimbo visivel), mesma politica das conversas | `::test_meta_diagnostics_never_cross_instances` |
| Vazamento no diagnostico de cooldown | Caminho escopado inalterado; caminho legado mantem o pick textual permissivo, mas nunca decide com historico de outra instancia | `::test_proactive_cooldown_diagnostics_never_cross_scopes` |
| Claims de Relation verificados; resposta uniforme | `verify_relation_scope_claim` (reuso de `engines.interiority_scope.verify_relation_claim`): o claim so resolve com consistencia de cadastro sob a instancia vinculada. Claim sem cadastro, de outro participante ou de outra instancia responde a MESMA sentinela canonica `relation_scope_required_for_production` — sem oraculo de existencia — no escopo do Will (`engines/will_scope.py`) e no resolvedor de consultas brutas (`core/db/relation_scope.py`) | `::test_falsified_relation_claims_answer_one_uniform_sentinel` |
| Falhas observaveis e fechadas | Recusa com sentinela/codigo estavel (`scope_denied`, `relation_scope_required_for_production`), nenhuma linha gravada, gerador nunca alcancado e nenhuma degradacao para escopo mais amplo | `::test_proactive_diagnostics_refusal_is_observable_and_closed`, `::test_falsified_relation_claims_answer_one_uniform_sentinel` |
| Trilha de revisao preservada | `knowledge_gap_revisions` (revisao de questoes) e a trilha persistida `source_summary_json.r3b_diagnostics` nao sao reescritas pelos diagnosticos; cada escopo le so a propria trilha | `::test_review_trail_is_preserved_through_diagnostics`, `::test_fallback_telemetry_is_isolated_per_instance_and_relation` |

## Mecanismo (verificacao de escopo dos diagnosticos)

`engines/will_scope.verify_relation_scope_claim` reusa a verificacao canonica
do circuito (`engines/interiority_scope.verify_relation_claim`): o
`relation_id` alegado so resolve quando a linha de `agent_relations` e
consistente com o par ALEGADO (participante, instancia) sob a instancia
vinculada, conferida pelo resolvedor canonico (`resolve_relation_id`). Isso e
**consistencia de cadastro, nao autenticacao de identidade**:
`participant_user_id` continua sendo alegacao do chamador e a
autenticacao/autorizacao do principal continua com o adaptador do hospedeiro
(item 4 do `docs/M2_CORTE_ISOLAMENTO.md`).

Ordem fail-closed nos dois resolvers usados pelos diagnosticos
(`engines/will_scope.scope_context`/`resolve_will_scope` e
`core/db/relation_scope.resolve_relation_query_scope`):

1. claim de Relation ausente: escopo global/legado inalterado;
2. claim presente: verificacao de cadastro — inexistente, de outro
   participante ou de outra instancia respondem a sentinela canonica unica
   `relation_scope_required_for_production` (mesma resposta da ausencia de
   Relation: leitor com envelope fechado `1 = 0`, produtor recusa em
   `require_production`); posse nao verificavel (leitor/resolvedor ausente)
   recusa `consent_gate_unavailable_for_relation_scope`;
3. elegibilidade (status/consentimento) continua com o gate canonico
   (`require_eligible_relation` → `relation_not_eligible:*`), inalterado;
4. mismatch que aparecer entre a verificacao e a resolucao (corrida) e
   normalizado para a mesma sentinela uniforme.

A verificacao confere o par ALEGADO (participante, instancia); quando o
chamador nao alega participante (chaves de escopo internas do Will), o claim
ainda exige cadastro existente sob a instancia vinculada — id sintetico
continua recusado. A implementacao canonica segue em
`engines/interiority_scope.verify_relation_claim` (importavel sem
`core.__init__`, para que os consumidores leves de `engines/will_scope` nao
puxem embeddings/provedores).

A instancia do escopo continua sendo vinculo de servidor (cadeia canonica
`resolve_instance`/`cognitive_agent_instance`, ou a instancia com que o
componente foi construido); claims de cliente que contradizem a instancia
vinculada seguem sendo recusados na camada do circuito
(`agent_instance_authentication_mismatch`).

## Notas de compatibilidade (legado)

Dois testes legados usavam `relation_id` sintetico (sem cadastro) como chave
de escopo de outra particao; sob o contrato M2 esse claim e recusado, entao
as fixtures passam a cadastrar uma Relation real (de outro participante) para
representar o escopo alheio, preservando a garantia original de cada teste:
`tests/test_will_delivery_receipt.py::test_relational_confirmation_only_changes_its_own_state`
e `tests/test_will_recovery.py::test_recovery_does_not_cross_scope`. Nenhuma
garantia foi removida ou enfraquecida.

## Limites (o que este corte NAO cobre)

- **`agent_meta_consciousness` nao tem coluna de Relation**: a telemetria de
  fallback do meta agrega por (usuario, instancia); o par (instancia,
  participante) e unico no cadastro de Relations, entao nao ha cruzamento de
  Relation nesse agregado, mas a dimensao relacional nao e filtravel sem
  migracao de schema — fora deste corte.
- **Tabelas pre-tenancy** (sem colunas de escopo) continuam com o filtro por
  usuario, como ja documentado nos contratos C12g; a coluna passa a existir
  nas migracoes de schema.
- **Caminho legado do cooldown** continua permissivo na leitura do texto
  (decisao do corte R3c, preservada); o corte acrescenta so o isolamento de
  instancia. O caminho escopado (fail-closed com codigos estaveis) e o usado
  quando ha escopo.
- **Elegibilidade/revogacao** nao muda de comportamento aqui: segue
  `relation_not_eligible:*` nos fluxos que ja a exigem.
- **Autenticacao de transporte**: a garantia e de camada de dominio. O
  adaptador do hospedeiro (MCP/transporte) precisa provar a identidade do
  participante antes de chamar os diagnosticos.
- Nao ha mudanca de politica de seguranca, cadencia de loop, custo, envio ou
  efeito externo; a suíte completa roda na CI `test`.
