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
| Autorizacao do agregado global | o total cross-Relation da instancia e do nivel OPERADOR, em DUAS interfaces separadas: a interface de participante (`stats`/`stats_report`/`knowledge_unit_index_stats*`) EXIGE identidade de participante e sem ela recusa com a sentinela canonica — a omissao de identidade nunca concede privilegios — e so concede o total ao admin decidido pela identidade administrativa CONFiAVEL DO SERVIDOR (`instance_config.ADMIN_USER_ID`), nunca por um `admin_user_id` de chamada (as superficies nem recebem o parametro); a interface interna PRIVILEGIADA (`internal_stats*`/`knowledge_unit_index_internal_stats*`), chamada do servidor, nao aceita contexto de participante. Uma Relation nunca le o total — e o admin le o total mesmo com Relation propria ativa (so o claim explicito de Relation, sempre verificado, recorta) | `tests/test_m2_aggregate_stats_relations.py` |
| Isolamento por Relation | o nivel RELATION exige Relation com posse VERIFICADA sob a instancia vinculada e conta apenas as linhas carimbadas com a propria Relation — nunca as de outra Relation, nunca as globais da instancia e nunca o legado; fila e projecao do espelho consultam o MESMO escopo validado | idem |
| `legacy_unscoped` nunca exposto | a contagem de legado e GLOBAL do banco (linhas nao atributiveis, inclusive legado pre-tenancy de outras instancias em banco compartilhado) e NAO chega a nenhum escopo por instancia — nem ao interno privilegiado: a chave `legacy_unscoped` existe sempre vazia (`None`) e nunca e somada a nenhum escopo | `tests/test_m2_aggregate_stats_isolation.py` + `tests/test_m2_aggregate_stats_relations.py` |
| Espelho de indexacao | `knowledge_unit_index_stats` conta projecao (`knowledge_unit_index`) e fila da MESMA instancia; instancia sem material devolve agregado vazio, nunca o dos vizinhos | idem |
| Auditavel por instancia | `stats_report` / `knowledge_unit_index_stats_report` devolvem o envelope do agregado: `aggregate_key`, `agent_instance`, `queue_kind`, `scope` (`instance`/`relation`, com `relation_id` no recorte), `counts`, `counts_total`, `legacy_unscoped` (sempre `None`), `text_free`, `captured_at` — so metadados, recomputados na leitura (contrato M0, Secao 5); recusa de escopo responde `available: False` com a sentinela canonica, `scope: "refused"` e sem ecoar o claim como instancia validada | idem |
| Sem conteudo privado | o envelope nunca le `payload_json`, `dedupe_key` nem `last_error` (campos que podem carregar texto privado); sentinelas de teste em todos eles nunca aparecem na saida (vazamento negativo) | idem |
| Registros legados | linhas sem carimbo de instancia (NULL) ficam FORA das contagens de qualquer instancia (fail-closed) e nenhuma contagem global de legado e exposta neste agregado; o inventario de legado segue como trabalho proprio (C12g) | idem |
| Falhas sem ampliar acesso | schema legado sem a coluna de escopo responde `available: False` (`instance_scope_column_missing`); falha de consulta responde `available: False` (`queue_stats_query_failed`) com log de contexto — nunca uma contagem global silenciosa; a superficie compativel propaga a excecao. O `reason` e sempre um token da lista permitida (`core/db/aggregate_reasons`): texto de excecao (que pode carregar conteudo do banco) nunca aparece em `reason` nem no log, que guarda so o motivo estavel e a classe do erro | idem |

## Mecanismo (por que e auditavel)

1. **Escopo antes da conta**: toda contagem declara e filtra a instancia;
   o agregado e sempre por `(agent_instance[, queue_kind])`, no vocabulario
   de `scope_integrity` que a sonda ja usava para a fila
   (`scripts/remote_db_probe.py::query_processing_queue`).
2. **Envolucro autodescritivo**: o envelope registra o que foi contado, sob
   qual escopo, quando (`captured_at`) e como o legado foi tratado — e nada
   mais. `text_free: True` e uma afirmacao verificavel pelos testes, nao um
   rotulo.
3. **Legado nunca e escopo nem exposicao**: linha sem carimbo de instancia nao
   e atribuivel e nao herda instancia por inferencia (mesma regra de
   `core/db/relation_scope.py`); ela nunca entra em nenhuma conta e a
   contagem global de quarentena NAO e exposta por nenhum escopo por
   instancia (o envelope declara `legacy_unscoped: None`) — para a ausencia
   nunca virar mentira de "zero" nem a contagem virar oraculo de banco
   compartilhado.
4. **Falha e recusa, nao fallback**: o agregado e recomputado na leitura;
   quando a leitura nao pode garantir o escopo, a resposta e o recuso
   auditavel (`available: False` + motivo estavel), nunca a conta antiga
   global.

## Autorizacao do agregado global (cross-Relation)

O agregado conta linhas de TODAS as Relations da instancia — por isso a
autorizacao tem dois niveis e DUAS interfaces separadas, resolvidos e
validados no servidor (`core/db/processing_queue`):

| Interface / nivel | Quem | O que le |
|---|---|---|
| `operator` — interface INTERNA PRIVILEGIADA (`resolve_internal_stats_scope`, `internal_stats*`, `knowledge_unit_index_internal_stats*`) | chamada do SERVIDOR, sem contexto de participante (a interface nem aceita `participant_user_id`/`relation_id`/`admin_user_id`) | total cross-Relation da instancia |
| `operator` — interface de participante (`resolve_stats_scope`, `stats*`, `knowledge_unit_index_stats*`) | o ADMIN da instancia, decidido pela identidade administrativa CONFiAVEL DO SERVIDOR (`instance_config.ADMIN_USER_ID`) — **mesmo com Relation propria ativa** | total cross-Relation da instancia |
| `relation` | participante com Relation de posse VERIFICADA sob a instancia vinculada | so as linhas carimbadas com a propria Relation |

- **Duas interfaces, nunca um atalho da outra**: a interface de participante
  RECEBE contexto de participante e exige identidade — omitir identidade
  recusa com a sentinela canonica (`relation_scope_required_for_production`)
  e nunca alcanca o total; a prova de chamada interna e estrutural (a
  interface interna nao aceita contexto de participante).
- **Identidade administrativa confiavel do servidor**: as superficies do
  agregado nem recebem `admin_user_id` — o participante sem Relation que
  informasse o proprio id como participante e como admin nao obtem nada; o
  admin e o configurado da instalacao (`instance_config.ADMIN_USER_ID`), e o
  participante sem Relation que nao e o admin confiavel responde a MESMA
  sentinela da ausencia de Relation (sem oraculo de admin).
- **Decisao de escopo: operador ANTES de Relation**: o admin confiavel le o
  total da instancia MESMO tendo Relation propria ativa (ou inelegivel) — a
  Relation do admin nunca rebaixa o operador ao recorte. So o claim EXPLICITO
  de `relation_id`, sempre verificado pela mesma regra de posse (tambem
  quando quem pede e o admin; sem oraculo de existencia), estreita para o
  nivel `relation`; participante comum continua com a resolucao implicita da
  propria Relation (ou recusa).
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
- **`legacy_unscoped` nunca e exposta**: a contagem global do banco (linhas
  sem instancia, nao atributiveis — inclusive legado pre-tenancy de outras
  instancias em banco compartilhado) nao chega a nenhum escopo por
  instancia, nem ao interno privilegiado — a chave existe sempre como
  `None`, nunca e somada a nenhum escopo e o legado nunca entra nas
  contagens.

Nada disso autentica o principal: a identidade do participante continua sendo
responsabilidade do adaptador do hospedeiro (contrato M0). Esta superficie e
server-side — quem a expor a participantes DEVE passar
`participant_user_id`/`relation_id` e recebe o recorte correto (sem
identidade, recusa); a chamada interna do servidor usa a interface interna
privilegiada.

## Compatibilidade e trilha de revisao

- Formas de retorno preservadas: `stats()` continua `status -> contagem`;
  `knowledge_unit_index_stats()` continua `projected` + status da fila.
  A mudanca e de escopo (o padrao deixa de cruzar instancias), nao de forma.
- Parametros `agent_instance`/`participant_user_id`/`relation_id` continuam
  OPCIONAIS na forma, com comportamento novo e deliberado: claim de instancia
  divergente do vinculo passa a ser RECUSADO (antes o claim escolhia a
  instancia consultada), participante com Relation passa a receber so o
  proprio recorte e a interface de participante SEM identidade recusa (antes
  concedia o total cross-Relation). `admin_user_id` foi REMOVIDO das
  superficies do agregado: o admin e o da configuracao do servidor.
- Observadores internos existentes (testes R1a-2/R1c) foram ajustados para a
  interface interna privilegiada (`internal_stats`,
  `knowledge_unit_index_internal_stats`).
- O vinculo validado vale para os agregados; os caminhos de executor da fila
  (`claim_due`/`drain`/`mark_*`, que usam `_worker_instance`) mantem o
  contrato proprio de executor e nao foram tocados.
- Schema inalterado: as colunas de escopo ja existiam; nenhuma migracao,
  nenhuma tabela nova e nenhum `ALTER TABLE`.
- Maquina de estados da fila (claim atomico, backoff, `last_error`,
  `exhausted`) e a trilha de revisao dos itens intocadas; apenas a
  observabilidade agregada foi escopada.
- Nenhum outro chamador foi tocado: as superficies do agregado nao tem
  chamadores fora dos testes.

## Limites remanescentes (M2 segue aberto)

1. **Demais agregados globais**: o campo relacional agregado / agregacao de
   vontade global (`will_global_aggregation`, `aggregate_provenance`) esta
   **coberto pelo corte `docs/M2_VONTADE_GLOBAL.md`** (contribuicoes
   numericas limitadas das Relations sob escopo validado no servidor, duas
   interfaces separadas, envelope text-free sem identificadores e legado
   nunca contado nem exposto); contagens do cockpit (`instance_dashboard`)
   e estatisticas de identidade estao cobertas pelo corte
   `docs/M2_COCKPIT_IDENTIDADE.md`, sem declarar aceite integral do M2.
   Este documento cobre o agregado de fila/indexacao.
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

- `tests/test_m2_aggregate_stats_isolation.py` (arquivo novo): 11 testes —
  isolamento por instancia, recusa do claim de instancia divergente em todas
  as superficies, envelope auditavel sem texto privado, vazamento negativo,
  agregado vazio de instancia sem material, legado fora de toda conta e de
  toda exposicao (incluindo banco compartilhado por duas instancias), schema
  legado fail-closed, falha de consulta observavel sem fallback global e o
  espelho de indexacao com as mesmas garantias.
- `tests/test_m2_aggregate_stats_relations.py` (arquivo novo): 11 testes —
  recorte da propria Relation, isolamento entre Relations distintas (sem
  inferencia por contagem), recusas uniformes sem oraculo de existencia
  (Relation alheia, inexistente, de outra instancia, sem participante),
  Relation inelegivel, participante sem Relation fora do total, admin
  decidido pela identidade administrativa confiavel do servidor, claim de
  admin de chamada inerte nas quatro superficies, omissao de identidade sem
  privilegio nas quatro superficies (e interface interna separada) e espelho
  de indexacao com projecao e fila sob o MESMO escopo validado.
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
