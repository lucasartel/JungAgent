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
| Vazamento de leitura metaconsciente | `_latest_meta_consciousness` (`will_engine.py`) passa a ler pela INSTANCIA DO ESCOPO efetivamente autorizado (com `NULL` = migracao sem carimbo visivel), mesma politica das conversas; `_recent_rumination`, `_active_rumination_tensions`, `_recent_conversations` e `_latest_relational_state` seguem a mesma fonte | `::test_meta_diagnostics_never_cross_instances`, `::test_source_payload_diagnostics_follow_the_authorized_scope` |
| Vazamento no diagnostico de cooldown | Caminho escopado inalterado; caminho legado mantem o pick textual permissivo, mas nunca decide com historico de outra instancia | `::test_proactive_cooldown_diagnostics_never_cross_scopes` |
| Claims de Relation verificados; resposta uniforme | `verify_relation_scope_claim` (reuso de `engines.interiority_scope.verify_relation_claim`): o claim so resolve com consistencia de cadastro sob a instancia vinculada. Claim sem cadastro, de outro participante ou de outra instancia responde a MESMA sentinela canonica `relation_scope_required_for_production` — sem oraculo de existencia — no escopo do Will (`engines/will_scope.py`) e no resolvedor de consultas brutas (`core/db/relation_scope.py`) | `::test_falsified_relation_claims_answer_one_uniform_sentinel` |
| Falhas observaveis e fechadas | Recusa com sentinela/codigo estavel (`scope_denied`, `relation_scope_required_for_production`), nenhuma linha gravada, gerador nunca alcancado e nenhuma degradacao para escopo mais amplo | `::test_proactive_diagnostics_refusal_is_observable_and_closed`, `::test_falsified_relation_claims_answer_one_uniform_sentinel` |
| Participante obrigatorio no claim | Participante vazio nunca confere posse (a Relation nao resolve so por existir); fluxos de pressao/entrega/leitura propagam o `user_id` do pedido | `::test_relation_claims_refuse_empty_participant`, `::test_pressure_and_will_flows_propagate_the_participant`, `::test_delivery_record_propagates_the_participant` |
| Instancia vinculada nunca substituida pela recebida | Alegacao de outra instancia recusa `agent_instance_authentication_mismatch`, inclusive com Relation valida nela | `::test_instance_claims_cannot_substitute_the_bound_instance` |
| Leitores SQLite verificam o escopo | Os dois leitores `*_from_sqlite` conferem o claim com API de Relations sobre a conexao + participante | `::test_sqlite_readers_verify_relation_scope_with_a_relations_api` |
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

A verificacao confere o par ALEGADO (participante, instancia) e, desde a
rodada de revisao deste corte, o participante e OBRIGATORIO quando ha claim
de Relation: participante vazio nunca confere posse e uma Relation existente
nao resolve so por existir (sentinela canonica uniforme). A implementacao
canonica segue em `engines/interiority_scope.verify_relation_claim`
(importavel sem `core.__init__`, para que os consumidores leves de
`engines/will_scope` nao puxem embeddings/provedores).

A instancia do escopo e vinculo de servidor (cadeia canonica
`resolve_instance`/`cognitive_agent_instance`, ou a instancia com que o
componente foi construido — `bound_instance`/`bind_instance`); a instancia
RECEBIDA e claim e nunca substitui a vinculada: uma alegacao que a contradiz
e recusada com `agent_instance_authentication_mismatch`, mesmo quando a
Relation alegada existe e e valida na instancia alegada. O contrato
"instancia pedida" (argumento `agent_instance` das APIs do Will/pressao,
preservado do PR #52) continua valendo para operacoes SEM claim de Relation.

## Rodada de revisao (correcoes aplicadas)

1. **Participante obrigatorio** (`engines/will_scope.py`): participante vazio
   recusa o claim (`relation_scope_required_for_production`) — direto em
   `verify_relation_scope_claim` e nos resolvedores `scope_context`/
   `resolve_will_scope` — e os fluxos relacionais propagam o `user_id` do
   pedido como participante alegado: leitores de estado/pressao
   (`will_engine.py`/`will_pressure.py`), `_get_or_create_state`,
   `recalculate_pressure`, `run_pulse`, `finalize_pending_delivery`,
   `reconcile_pending_deliveries`, registro de entrega
   (`record_pressure_based_message`) e `hobby_art_engine`. A propagacao e
   condicionada a claim de Relation: leituras globais nao auto-resolvem
   Relation (comportamento legado preservado).
2. **Instancia vinculada x alegada** (`engines/will_scope.py`,
   `core/db/relation_scope.py`): a verificacao roda sob a instancia vinculada
   no servidor; `agent_instance` recebido e claim, e o resolvedor de consultas
   brutas (`resolve_relation_query_scope`) responde
   `agent_instance_authentication_mismatch` (leitor `1 = 0`, produtor recusa em
   `require_production`) para alegacao de outra instancia — inclusive com
   Relation valida nela.
3. **Escopo efetivamente autorizado** (`will_engine.py`): `_build_source_payload`
   resolve o escopo e todas as fontes do diagnostico (metaconsciencia,
   rumina, tensoes, conversas, estado relacional) leem pela instancia do
   escopo resolvido — `self.agent_instance` nunca traz dado de outra instancia.
4. **Leitores SQLite** (`will_engine.py`/`will_pressure.py`):
   `load_latest_will_state_from_sqlite` e
   `load_latest_pressure_state_from_sqlite` verificam o claim com uma API de
   Relations sobre a propria conexao (`RawConnectionRelationsAPI`) e o
   participante do pedido — antes o verificador recebia `None` e o escopo era
   inevitavelmente recusado (leitura imprestavel).
5. **Vinculo de servidor nos leitores SQLite** (`will_engine.py`/
   `will_pressure.py`, segunda rodada de revisao): o adaptador de Relations
   passa a nascer com o vinculo de SERVIDOR (`engines.interiority_scope.
   bind_instance`, cadeia canonica) e nao com a `agent_instance` do pedido —
   antes o valor recebido era a propria instancia vinculada e uma alegacao de
   outra instancia validava a si mesma. Agora a alegacao de outra instancia e
   recusada (`agent_instance_authentication_mismatch`) mesmo com uma Relation
   VALIDA na instancia alegada; os dois leitores respondem o mesmo `None` da
   ausencia (sem oraculo) e o escopo do servidor segue legivel.
   `tests/test_m2_r3a_diagnostics_isolation.py::
   test_sqlite_readers_bind_to_the_server_instance_not_the_claim`.
6. **`bound_instance` nunca vem do recebido**
   (`jung_proactive_advanced.record_pressure_based_message`, segunda rodada de
   revisao): `payload["will_scope"]` deixou de ser repassado integralmente a
   `scope_context` — so os atributos de escopo (`agent_instance`,
   `relation_id`, `scope_kind`) sao aceitos dos dados recebidos e o vinculo e
   determinado no servidor (`bind_instance(self.db)`). O `bound_instance`
   recebido vale no maximo como CLAIM do vinculo: ecoar o vinculo do servidor
   resolve; tentar substitui-lo e recusado
   (`agent_instance_authentication_mismatch`) ANTES de `record_delivery`/
   `run_pending_effects` (nada gravado, nenhum efeito executado). O
   participante segue vindo sempre do pedido.
   `tests/test_m2_r3a_diagnostics_isolation.py::
   test_delivery_record_refuses_a_substituted_bound_instance`.

## Notas de compatibilidade (legado)

Dois testes legados usavam `relation_id` sintetico (sem cadastro) como chave
de escopo de outra particao; sob o contrato M2 esse claim e recusado, entao
as fixtures passam a cadastrar uma Relation real (de outro participante) para
representar o escopo alheio, preservando a garantia original de cada teste:
`tests/test_will_delivery_receipt.py::test_relational_confirmation_only_changes_its_own_state`
e `tests/test_will_recovery.py::test_recovery_does_not_cross_scope`. Nenhuma
garantia foi removida ou enfraquecida.

Com o participante obrigatorio (rodada de revisao), essas mesmas fixtures
passam a expressar o escopo alheio pelo DONO da Relation alheia e ganham a
assercao de que o claim alheio e recusado para o usuario do pedido (a garantia
"nao cruza escopo" fica mais forte: o escopo alheio nem resolve). Chamadas
diretas a `resolve_will_scope(relation_id=...)` sem participante
(`tests/test_will_relation_scope.py`) passam a alegar o proprio participante —
a recusa do participante vazio e coberta por
`tests/test_m2_r3a_diagnostics_isolation.py::test_relation_claims_refuse_empty_participant`.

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
