# M2 — Agregados globais auditaveis por instancia (primeiro corte)

**Status:** corte implementado e testado localmente; **nao declara aceite
integral do M2**. Base: `origin/main` em `0b6f95cdcb57371ce08ec95756423a9ddde2e33b`
(apos as PRs #123-#128). Item 5 de `docs/M2_CORTE_ISOLAMENTO.md` (C12
remanescente), que pedia agregados globais auditaveis por instancia.

Nada aqui altera politica de seguranca, habilita execucao autonoma, envia
mensagens ou toca producao; persistencia, compatibilidade e trilha de revisao
existentes sao preservadas.

## O que este corte cobre

Primeiro agregado global ainda pendente confirmado em codigo: o agregado de
observabilidade da fila de processamento e o seu espelho de indexacao —
contagens globais (`GROUP BY status` sem escopo de instancia) que cruzavam
instancias e contavam linhas legadas sem carimbo.

| Garantia | Como fica | Teste |
|---|---|---|
| Agregado sem cruzar instancias | `processing_queue.stats` passa a contar UMA instancia: o escopo e resolvido e VALIDADO no servidor (`resolve_stats_scope`, mesma cadeia de `core/db/relation_scope`) e o `agent_instance` do chamador vale como pedido — pedido que contradiz o vinculo confiavel e recusado (`agent_instance_authentication_mismatch`), mesmo com a instancia alegada existindo no banco; sem recorte de fila o escopo e o mesmo | `tests/test_m2_aggregate_stats_isolation.py` |
| Autorizacao do agregado global | o total cross-Relation da instancia e do nivel OPERADOR: chamada interna do servidor (sem participante) ou o admin da instancia; uma Relation nunca le o total | `tests/test_m2_aggregate_stats_relations.py` |
| Isolamento por Relation | o nivel RELATION exige Relation com posse VERIFICADA sob a instancia vinculada e conta apenas as linhas carimbadas com a propria Relation — nunca as de outra Relation, nunca as globais da instancia e nunca o legado; fila e projecao do espelho consultam o MESMO escopo validado | idem |
| `legacy_unscoped` so no operador | a contagem de legado e GLOBAL do banco (linhas nao atributiveis, inclusive legado pre-tenancy de outras instancias em banco compartilhado): visivel apenas no nivel operador; no nivel Relation a chave existe vazia (`None`) e nunca e somada a nenhum escopo | idem |
| Espelho de indexacao | `knowledge_unit_index_stats` conta projecao (`knowledge_unit_index`) e fila da MESMA instancia; instancia sem material devolve agregado vazio, nunca o dos vizinhos | idem |
| Auditavel por instancia | `stats_report` / `knowledge_unit_index_stats_report` devolvem o envelope do agregado: `aggregate_key`, `agent_instance`, `queue_kind`, `scope` (`instance`/`relation`, com `relation_id` no recorte), `counts`, `counts_total`, `legacy_unscoped`, `text_free`, `captured_at` — so metadados, recomputados na leitura (contrato M0, Secao 5); recusa de escopo responde `available: False` com a sentinela canonica, `scope: "refused"` e sem ecoar o claim como instancia validada | idem |
| Sem conteudo privado | o envelope nunca le `payload_json`, `dedupe_key` nem `last_error` (campos que podem carregar texto privado); sentinelas de teste em todos eles nunca aparecem na saida (vazamento negativo) | idem |
| Registros legados | linhas sem carimbo de instancia (NULL) ficam FORA das contagens de qualquer instancia (fail-closed) e aparecem apenas como `legacy_unscoped`, contadas mas nunca somadas ao escopo | idem |
| Falhas sem ampliar acesso | schema legado sem a coluna de escopo responde `available: False` (`instance_scope_column_missing`); falha de consulta responde `available: False` (`queue_stats_query_failed`) com log de contexto — nunca uma contagem global silenciosa; a superficie compativel propaga a excecao | idem |

## Mecanismo (por que e auditavel)

1. **Escopo antes da conta**: toda contagem declara e filtra a instancia;
   o agregado e sempre por `(agent_instance[, queue_kind])`, no vocabulario
   de `scope_integrity` que a sonda ja usava para a fila
   (`scripts/remote_db_probe.py::query_processing_queue`).
2. **Envolucro autodescritivo**: o envelope registra o que foi contado, sob
   qual escopo, quando (`captured_at`) e como o legado foi tratado — e nada
   mais. `text_free: True` e uma afirmacao verificavel pelos testes, nao um
   rotulo.
3. **Legado nunca e escopo**: linha sem carimbo de instancia nao e atribuivel
   e nao herda instancia por inferencia (mesma regra de
   `core/db/relation_scope.py`); ela e contada a parte, para a ausencia nunca
   virar mentira de "zero".
4. **Falha e recusa, nao fallback**: o agregado e recomputado na leitura;
   quando a leitura nao pode garantir o escopo, a resposta e o recuso
   auditavel (`available: False` + motivo estavel), nunca a conta antiga
   global.

## Autorizacao do agregado global (cross-Relation)

O agregado conta linhas de TODAS as Relations da instancia — por isso a
autorizacao tem dois niveis, resolvidos e validados no servidor
(`core/db/processing_queue.resolve_stats_scope`):

| Nivel | Quem | O que le |
|---|---|---|
| `operator` | chamada interna do servidor (sem participante) ou o admin da instancia | total cross-Relation da instancia + `legacy_unscoped` |
| `relation` | participante com Relation de posse VERIFICADA sob a instancia vinculada | so as linhas carimbadas com a propria Relation |

- **Claim de instancia nunca escolhe o tenancy**: e conferido contra o
  vinculo confiavel do servidor
  (`engines.interiority_scope.bind_instance` + `authenticated_instance`, mesma
  cadeia de `core/db/relation_scope`); divergencia recusa com
  `agent_instance_authentication_mismatch` antes de qualquer consulta, mesmo
  com a instancia alegada existindo e tendo linhas no banco.
- **Claim de Relation com posse verificada**, pela mesma verificacao de
  `core/db/relation_scope` (fail-closed, sem oraculo de existencia): Relation
  de outro participante, de outra instancia ou inexistente respondem a MESMA
  sentinela `relation_scope_required_for_production`; Relation inelegivel
  responde `relation_not_eligible:...`; claim sem participante recusa (sem
  participante nao ha posse a conferir).
- **Participante sem Relation resolvida nunca cai no total cross-Relation**;
  o recorte de Relation nunca inclui as linhas globais da instancia
  (`origin_relation_id IS NULL`) nem o legado — uma Relation nao infera a
  atividade de outra.
- **`legacy_unscoped` e contagem global do banco** (linhas sem instancia, nao
  atributiveis — inclusive legado pre-tenancy de outras instancias em banco
  compartilhado): so o operador a ve; no nivel Relation a chave e `None`, e
  ela nunca e somada a nenhum escopo.

Nada disso autentica o principal: a identidade do participante continua sendo
responsabilidade do adaptador do hospedeiro (contrato M0). Esta superficie e
server-side — quem a expor a participantes DEVE passar
`participant_user_id`/`relation_id` e recebe o recorte correto; a superficie
sem participante e do operador da instancia.

## Compatibilidade e trilha de revisao

- Formas de retorno preservadas: `stats()` continua `status -> contagem`;
  `knowledge_unit_index_stats()` continua `projected` + status da fila.
  A mudanca e de escopo (o padrao deixa de cruzar instancias), nao de forma.
- Parametros novos sao OPCIONAIS (`participant_user_id`, `relation_id`,
  `admin_user_id`); chamadores internos sem claim seguem como antes. O
  comportamento novo e deliberado: claim de instancia divergente do vinculo
  passa a ser RECUSADO (antes o claim escolhia a instancia consultada), e
  participante com Relation passa a receber so o proprio recorte.
- O vinculo validado vale para os agregados; os caminhos de executor da fila
  (`claim_due`/`drain`/`mark_*`, que usam `_worker_instance`) mantem o
  contrato proprio de executor e nao foram tocados.
- Schema inalterado: as colunas de escopo ja existiam; nenhuma migracao,
  nenhuma tabela nova e nenhum `ALTER TABLE`.
- Maquina de estados da fila (claim atomico, backoff, `last_error`,
  `exhausted`) e a trilha de revisao dos itens intocadas; apenas a
  observabilidade agregada foi escopada.
- Chamadores existentes (`knowledge_unit_index_stats`, testes R1a-2/R1c)
  seguem funcionando sem ajuste.

## Limites remanescentes (M2 segue aberto)

1. **Demais agregados globais**: o campo relacional agregado / agregacao de
   vontade global (`will_global_aggregation`, `aggregate_provenance` ainda so
   declarada no mapa de ownership), contagens do cockpit
   (`instance_dashboard`) e estatisticas de identidade legadas seguem sem
   envelope auditavel por instancia. Este corte cobre apenas o PRIMEIRO
   agregado pendente (fila/indexacao).
2. **Memoria historica do admin** (C12 remanescente): definir o tratamento
   sem reimportacao silenciosa para outros escopos; segue aberto.
3. **Vetores** (C12g / I6 do contrato M0): inventario e expurgo de vetores
   historicos do mem0/Qdrant continuam `PARTIAL`; segue aberto.
4. **Autenticacao efetiva**: a atestacao da identidade do participante pelo
   hospedeiro segue nao comprovada (`docs/M2_AUTENTICACAO_TRANSPORTE.md`);
   credencial prova posse de vinculo cadastrado, nao a pessoa — autenticacao
   efetiva nao declarada.
5. **Dimensao de Relation da telemetria de metaconsciencia** e tabelas
   pre-tenancy seguem como nos limites de `docs/M2_R3A_DIAGNOSTICOS.md`.
6. **Retencao/expurgo de logs de observabilidade**: nao aplicavel aqui (nada
   e persistido pelo agregado; tudo e recomputado na leitura), mas as trilhas
   de auditoria persistidas de cortes anteriores (`transport_access_events`,
   `relation_erase_events`) continuam sem politica de retencao propria.

Nenhum item acima e declarado aceito por este corte; a suíte completa roda na
CI `test`.

## Validacao deste corte

- `tests/test_m2_aggregate_stats_isolation.py` (arquivo novo): 10 testes —
  isolamento por instancia, recusa do claim de instancia divergente em todas
  as superficies, envelope auditavel sem texto privado, vazamento negativo,
  agregado vazio de instancia sem material, legado em quarentena contado fora
  do escopo, schema legado fail-closed, falha de consulta observavel sem
  fallback global e o espelho de indexacao com as mesmas garantias.
- `tests/test_m2_aggregate_stats_relations.py` (arquivo novo): 9 testes —
  recorte da propria Relation, isolamento entre Relations distintas (sem
  inferencia por contagem), recusas uniformes sem oraculo de existencia
  (Relation alheia, inexistente, de outra instancia, sem participante),
  Relation inelegivel, participante sem Relation fora do total, admin como
  operador, `legacy_unscoped` so no operador e espelho de indexacao com
  projecao e fila sob o MESMO escopo validado.
- Regressao dos modulos tocados, rodada separadamente:
  `tests/test_r1a2_processing_queue.py`, `tests/test_r1c_knowledge_unit_index.py`
  e `tests/test_remote_db_probe_processing_queue.py` — 62 passed.
- `python -m py_compile` nos modulos e no teste novos;
  `git diff --check origin/main...HEAD` limpo. Suíte completa fica para a
  CI `test` (Python 3.11; validacoes locais em Python 3.12).

## Fora de escopo deste corte

Politica de seguranca ou controle de acesso EXISTENTES — a autorizacao
definida aqui cobre apenas a superficie nova do agregado, nos termos pedido
pela revisao; execucao autonoma (Fase VII); efeitos externos; novos agregados;
mudanca de schema; deploy ou qualquer acao em producao.
