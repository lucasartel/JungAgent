# M2 — Agregado de vontade global auditavel por instancia

**Status:** corte implementado e testado localmente; **nao declara aceite
integral do M2**. Base: `origin/main` em `9b15956` (apos a PR #129). Item
remanescente de `docs/M2_AGREGADOS_GLOBAIS.md` (limites, item 1): o campo
relacional agregado / agregacao de vontade global (`will_global_aggregation`,
`aggregate_provenance`) seguia apenas declarada no mapa de ownership
(`core/db/cognitive_ownership.py`).

Nada aqui altera politica de seguranca, habilita execucao autonoma, envia
mensagens ou toca producao; persistencia, compatibilidade e trilha de revisao
existentes sao preservadas.

## O que este corte cobre

A agregacao de vontade global: as contribuicoes numericas LIMITADAS das
Relations que alimentam o metabolismo global de vontade (o "campo relacional
agregado" do `will_engine`), agora sob escopo resolvido e VALIDADO no servidor
e com envelope auditavel por instancia — em `core/db/will_global_aggregation.py`.

| Garantia | Como fica | Teste |
|---|---|---|
| Escopo validado no servidor | a cadeia de autorizacao e a MESMA do agregado da fila (`core/db/processing_queue.resolve_stats_scope` / `resolve_internal_stats_scope`, implementacao unica — os dois agregados nunca divergem): o `agent_instance` recebido e CLAIM e so resolve igual ao vinculo confiavel do servidor (`agent_instance_authentication_mismatch`), mesmo com a instancia alegada existindo no banco | `tests/test_m2_will_global_aggregation.py` |
| Autorizacao em duas interfaces separadas | interface de PARTICIPANTE (`will_global_aggregate_report`) EXIGE identidade — a omissao nunca concede privilegios (sentinela canonica `relation_scope_required_for_production`) — e so concede o total cross-Relation ao admin decidido pela identidade administrativa CONFiAVEL DO SERVIDOR (`instance_config.ADMIN_USER_ID`), mesmo com Relation propria ativa; as superficies nem recebem `admin_user_id`. A interface INTERNA PRIVILEGIADA (`internal_will_global_aggregate_report`) e chamada do servidor e nao aceita contexto de participante | idem |
| Isolamento entre instancias e Relations | o nivel Relation so le as contribuicoes da PROPRIA Relation (posse verificada, fail-closed, sem oraculo de existencia); nunca as de outra Relation, nunca as globais da instancia e nunca o legado. As fontes internas globais (`agent_will_states`/`agent_will_pressure_state`/`agent_will_pulse_events`) so saem no nivel operador | idem |
| Sem texto privado, sem identificadores | o envelope carrega so contagens, escores numericos limitados e proveniencia text-free: nunca `signal_summary`, `source`, `user_id` nem `source_relation_ids`. `text_free: True` e verificado por teste (vazamento negativo com marcadores) | idem |
| Contribuicao LIMITADA | so as `PER_RELATION_LIMIT` (10) linhas mais recentes de cada Relation pesam; a media e por Relation e depois entre Relations (`relation_mean_then_mean`) — o campo nunca cresce sem limite com o historico | idem |
| Legado conservador | linhas sem carimbo de instancia (NULL) ou sem Relation/escopo nunca entram em conta alguma (fail-closed); a contagem global de legado nunca e exposta por nenhum escopo por instancia (`legacy_unscoped` sempre `None`), nem pelo interno privilegiado | idem |
| Falha e recusa, nao substituicao | schema legado sem colunas de escopo (`instance_scope_column_missing` / `relation_scope_column_missing`) ou falha de consulta (`will_global_aggregate_query_failed`) devolvem `available: False` com motivo estavel — nunca um agregado global silencioso, nunca uma media neutra no lugar do erro. O `reason` e sempre um token da lista permitida (`core/db/aggregate_reasons`): texto de excecao — que pode carregar conteudo do banco (ex.: `ValueError` de conversao) — nunca aparece em `reason` nem no log, que guarda so o motivo estavel e a classe do erro | idem |
| Auditavel por instancia | o envelope declara `aggregate_key`, `agent_instance`, `scope` (`instance`/`relation`, com `relation_id` no recorte), `cycle_id`, `counts`, `scores`, `internal_source_counts` (so operador), `legacy_unscoped` (`None`), `text_free`, `aggregate_provenance` e `captured_at` — tudo recomputado na leitura (contrato M0, Secao 5); recusa de escopo responde `available: False` com `scope: "refused"` sem ecoar o claim como instancia validada | idem |

## Mecanismo (por que e auditavel)

1. **Escopo antes da conta**: nenhuma contagem acontece antes de o escopo
   estar resolvido e validado (participante obrigatorio na interface de
   participante; claim de instancia conferido contra o vinculo; Relation com
   posse verificada). Quem consulta so enxerga o que esse escopo autoriza.
2. **Envolucro autodescritivo**: `aggregate_provenance` registra as tabelas
   lidas, o `scope_kind`, o limite por Relation, a regra de agregacao e que o
   valor e recomputado na leitura — e nada mais. `text_free: True` e uma
   afirmacao verificavel pelos testes, nao um rotulo.
3. **Identificadores nao cruzam**: a agregacao e por Relation e depois entre
   Relations; o resultado e sempre numeros do escopo autorizado. Os
   identificadores de Relation (que o helper antigo devolvia em
   `source_relation_ids`) deixaram de entrar no campo global do Will — o
   prompt do metabolismo recebe contagens e a direcao predominante, nunca
   quem contribuiu.
4. **Legado nunca e escopo nem exposicao**: linha sem carimbo nao e
   atribuivel e nao herda instancia por inferencia; ela nunca entra em conta
   e a contagem global de quarentena nao e exposta (`legacy_unscoped: None`).
   Linha global sem Relation nao e contribuicao de Relation e tambem nao conta.
5. **Falha e recusa**: o agregado e recomputado na leitura; quando a leitura
   nao pode garantir o escopo (schema legado, consulta, claim), a resposta e o
   recuso auditavel com motivo estavel — o campo global do Will fica
   `available: False` em vez de receber uma media fabricada.

## Chamador (metabolismo global do Will)

`will_engine._global_will_aggregate_summary` substitui o helper direto
(`_aggregate_relation_message_signals`) como unico caminho do campo
`global_relation_signal_summary` de `_build_source_payload`:

- usa a interface interna privilegiada (o contexto e do servidor, sem
  participante), sob o vinculo de servidor do motor;
- **claim de instancia nunca escolhe o tenancy**: a instancia recebida e
  conferida contra o vinculo do motor
  (`engines.interiority_scope.authenticated_instance`); divergencia responde
  `agent_instance_authentication_mismatch` e o campo recusa em vez de agregar
  outra instancia;
- falha do agregado vira `available: False` com motivo estavel e
  `source_summary.global_relation_signal_count` fica `None` — nunca zero
  silencioso e nunca media neutra;
- o resumo textual do campo e derivado apenas de contagens e do vocabulario
  fixo de vontades (sem texto privado e sem identificadores).

## Compatibilidade e trilha de revisao

- O agregado e um modulo novo server-side; nada foi persistido (tudo e
  recomputado na leitura) e nenhuma tabela, coluna ou migracao nova existe.
- O contrato do helper antigo mudou de forma deliberada: `source_relation_ids`
  saiu do campo global (identificadores nunca cruzam Relations) e a contagem
  silenciosa de zero/medias neutras em falha virou recusa observavel. O teste
  que afirmava a presenca dos ids foi atualizado para o contrato novo
  (`tests/test_will_relation_scope.py`), preservando a garantia de isolamento
  e de ausencia de texto.
- Leitores internos existentes do Will (`load_latest_will_state*`, diagnostico
  R3a, diario/identidade) nao foram tocados; apenas o campo agregado global do
  `_build_source_payload` mudou.
- A regra de retencao do mapa de ownership ("Keep global history") se
  mantem: revogacao de consentimento fecha a leitura do recorte proprio (gate
  canonico), mas nao reescreve o historico numerico ja agregado.

## Limites remanescentes (M2 segue aberto)

1. **Demais agregados globais**: contagens do cockpit (`instance_dashboard`),
   estatisticas de identidade legadas e a memoria historica do admin seguem
   sem envelope auditavel por instancia.
2. **Fontes internas globais**: neste corte elas entram como CONTAGEM
   text-free (so nivel operador); as series temporais numericas internas
   (`agent_will_states:global`, `agent_will_pressure_state:global`,
   `agent_will_pulse_events:global`) seguem sem envelope proprio.
3. **Vetores** (C12g / I6 do contrato M0): inventario e expurgo de vetores
   historicos do mem0/Qdrant continuam `PARTIAL`.
4. **Autenticacao efetiva**: a atestacao da identidade do participante pelo
   hospedeiro segue nao comprovada (`docs/M2_AUTENTICACAO_TRANSPORTE.md`) —
   `participant_user_id` continua sendo alegacao do chamador da camada acima.
5. **Elegibilidade das contribuicoes**: as contribuicoes numericas sao
   historico text-free retido (regra do mapa de ownership); o corte nao filtra
   contribuicoes passadas de Relation revogada — regra de retencao/expurgo de
   historico agregado segue aberta.

Nenhum item acima e declarado aceito por este corte; a suíte completa roda na
CI `test`.

## Validacao deste corte

- `tests/test_m2_will_global_aggregation.py` (arquivo novo): 16 testes —
  agregado do operador limitado/text-free/sem identificadores, limite por
  Relation verificavel, vazamento negativo de texto e identificadores,
  recorte da propria Relation, Relation sem acesso as fontes internas,
  omissao de identidade sem privilegio (e assinaturas sem `admin_user_id`),
  claim de instancia falsificado recusado, recusas uniformes sem oraculo de
  existencia (Relation alheia, inexistente, de outra instancia, sem
  participante), Relation inelegivel, admin confiavel lendo o total mesmo com
  Relation propria (e recortando so com claim explicito), legado fora de toda
  conta e de toda exposicao, schema legado fail-closed, falha de consulta
  observavel sem substituicao e os dois comportamentos do chamador (claim
  nunca escolhe o tenancy; falha nunca vira media neutra).
- Regressao dos chamadores/modulos tocados, rodada separadamente:
  `tests/test_will_relation_scope.py`, `tests/test_will_engine_relational.py`,
  `tests/test_m2_aggregate_stats_isolation.py`,
  `tests/test_m2_aggregate_stats_relations.py`,
  `tests/test_m2_r3a_diagnostics_isolation.py`,
  `tests/test_c12g_diary_will_scope.py`,
  `tests/test_c12c5_closing_audit.py` — 73 passed.
- `python -m py_compile` nos modulos e no teste novos;
  `git diff --check origin/main...HEAD` limpo. Suíte completa fica para a
  CI `test` (Python 3.11; validacoes locais em Python 3.12).

## Fora de escopo deste corte

Politica de seguranca ou controle de acesso EXISTENTES — a autorizacao
definida aqui cobre apenas a superficie nova do agregado, nos termos pedido
pela revisao; execucao autonoma (Fase VII); efeitos externos; novos agregados;
mudanca de schema; deploy ou qualquer acao em producao.
