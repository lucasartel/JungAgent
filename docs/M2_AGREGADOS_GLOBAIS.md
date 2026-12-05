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
| Agregado sem cruzar instancias | `processing_queue.stats` passa a contar UMA instancia: o escopo e resolvido no servidor (`_worker_instance`, mesma cadeia do `will_scope`) e o `agent_instance` do chamador vale como pedido, nunca como prova; sem recorte de fila o escopo e o mesmo | `tests/test_m2_aggregate_stats_isolation.py` |
| Espelho de indexacao | `knowledge_unit_index_stats` conta projecao (`knowledge_unit_index`) e fila da MESMA instancia; instancia sem material devolve agregado vazio, nunca o dos vizinhos | idem |
| Auditavel por instancia | `stats_report` / `knowledge_unit_index_stats_report` devolvem o envelope do agregado: `aggregate_key`, `agent_instance`, `queue_kind`, `scope`, `counts`, `counts_total`, `legacy_unscoped`, `text_free`, `captured_at` — so metadados, recomputados na leitura (contrato M0, Secao 5) | idem |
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

## Compatibilidade e trilha de revisao

- Formas de retorno preservadas: `stats()` continua `status -> contagem`;
  `knowledge_unit_index_stats()` continua `projected` + status da fila.
  A mudanca e de escopo (o padrao deixa de cruzar instancias), nao de forma.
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

- `tests/test_m2_aggregate_stats_isolation.py` (arquivo novo): 9 testes —
  isolamento por instancia, envelope auditavel sem texto privado, vazamento
  negativo, agregado vazio de instancia sem material, legado em quarentena
  contado fora do escopo, schema legado fail-closed, falha de consulta
  observavel sem fallback global e o espelho de indexacao com as mesmas
  garantias.
- Regressao dos modulos tocados, rodada separadamente:
  `tests/test_r1a2_processing_queue.py`, `tests/test_r1c_knowledge_unit_index.py`
  e `tests/test_remote_db_probe_processing_queue.py` — 62 passed.
- `python -m py_compile` nos modulos e no teste novos;
  `git diff --check origin/main...HEAD` limpo. Suíte completa fica para a
  CI `test` (Python 3.11; validacoes locais em Python 3.12).

## Fora de escopo deste corte

Politica de seguranca e controle de acesso existentes; execucao autonoma
(Fase VII); efeitos externos; novos agregados; mudanca de schema; deploy ou
qualquer acao em producao.
