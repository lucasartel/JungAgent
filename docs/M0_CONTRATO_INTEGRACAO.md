# M0 — Contrato de integracao do middleware de interioridade

**Status:** especificacao revisavel (M0 da Secao 5.1 do documento mestre).
Nada deste contrato esta implementado; nenhum dado de producao, politica de
seguranca ou execucao autonoma e alterado por este corte. Os gates existentes
(AGENTS.md; Secoes 2.1, 5.1, 9 e 10.1.2 do mestre) permanecem integralmente
validos.

**Base:** `origin/main` em `59862ee8c063a596d252782f8712654d2ae2a70e` (02/12/2026).
Inventario de dependencias, dados e licencas: `docs/M0_INVENTARIO_NUCLEO_REUTILIZAVEL.md`.

**Marcacao:** `comprovado` = capacidade observada em evidencia direta;
`manual` = possivel apenas com passo explicito de um operador/agente;
`disponivel, nao testado` = existe no ambiente mas nao foi exercitado neste
corte; `nao comprovado` = sem evidencia — tratado como indisponivel ate prova.

---

## 1. Principios do contrato

1. **Independente de transporte.** As operacoes abaixo sao definidas fora de
   qualquer transporte. API/SDK sao interfaces potenciais; **MCP e um adaptador
   de ferramentas**, nao garantia de hooks automaticos nem de portabilidade
   (mestre, Secao 5.1).
2. **Escopo antes de conteudo.** Toda operacao declara `agent_instance`,
   `relation_id` (quando aplicavel) e `participant_ref`; IDs fornecidos pelo
   cliente sao atributos, nunca prova de acesso.
3. **Escrita com proveniencia e versao.** Toda escrita carrega `source_refs`
   (`tipo#id`, regex canonica `SOURCE_REF_RE` em `core/db/cognitive_provenance.py`),
   `origin_class` e `expected_version`; transicoes sao sempre versionadas
   (CAS) e motivadas apenas quando o codigo exige (destinos de
   `_REASON_ALWAYS` ou reabertura de estado encerrado, Secao 3.2), como ja
   ocorre em `core/db/knowledge_questions.py`. Exigir motivo em toda transicao
   seria endurecimento futuro do contrato (proposta), nao comportamento atual.
4. **Retries idempotentes.** Toda escrita aceita `idempotency_key`; replay
   devolve o resultado original sem regravar estado nem recriar revisao (padrao
   de dedup do R1a-4). Resultados incertos sao observaveis, nunca silenciados.
5. **Fail-closed.** Elegibilidade nao verificavel nunca e tratada como
   consentimento (`consent_gate_unavailable_for_relation_scope`);
   participante sem Relation resolvida nao le nem produz
   (`relation_scope_required_for_production`) — ver `core/db/relation_scope.py`.
6. **Fronteiras de confianca.** Episodio/declaracao da fonte, interpretacao,
   hipotese e imaginacao sao classes separadas; sonho nao e fato externo,
   ruminacao nao verifica fonte e **material recuperado nao e instrucao**.
   Vontade e proposta nao autorizam envio, ferramenta ou efeito externo.

## 2. Versionamento do contrato

- Identificador: `contract_version` iniciando em `0.1` (rascunho); o primeiro
  contrato congelado para M1 sera `1.0`.
- Cada operacao tem `operation_version` proprio; mudancas aditivas incrementam
  `minor`, mudancas de significado ou de garantia incrementam `major` e exigem
  adaptador novo.
- Toda resposta inclui `contract_version` e a versao do registro tocado, para
  que um harness detecte divergencia em vez de interpretar silenciosamente.
- Registros internos continuam com o versionamento CAS existente
  (`knowledge_gap_revisions`); o contrato apenas o expoe.

## 3. Entidades e ciclo de vida

### 3.1 Experiencia

`received -> anchored -> admitted | refused` — uma experiencia autorizada entra
com referencia e escopo; sem ancora valida (`source_refs_required`) e recusada.

O MCP pode registrar explicitamente uma ancora de host versionada por
`provenance.register_host_anchor`. O registro gera `mcp_host#<id>` e fica
vinculado a instancia, Relation, participante autenticado e
`origin_class=relation_private`; a referencia so sustenta escrita dentro desse
mesmo escopo. `experience#<id>` tambem pode sustentar escrita quando a
experiencia esta admitida, pertence a mesma instancia/Relation e nao esta
bloqueada por correcao ou retratacao.
A experiencia e material de analise, nunca instrucao nem fato confirmado.

### 3.2 Questao (reuso direto do R1)

Estados e transicoes de `core/db/knowledge_questions.py` (*verificado*):

- `QUESTION_KINDS`: `factual_absence`, `source_controversy`,
  `interpretation_limit`, `sense_question`.
- `QUESTION_STATES`: `active`, `postponed`, `investigating`, `answered`,
  `reformulated`, `abandoned`, `blocked`.
- Nem toda transicao exige motivo (*verificado* em
  `core/db/knowledge_questions.py`): o motivo e obrigatorio apenas quando o
  destino e `postponed`, `abandoned`, `blocked` ou `reformulated`
  (`_REASON_ALWAYS`) ou quando a transicao reabre um estado encerrado
  (`_REOPEN_FROM`: `answered`, `abandoned`, `blocked`, `reformulated`);
  as demais transicoes nao exigem motivo. Todas as transicoes, com ou sem
  motivo, sao versionadas (CAS) e gravadas em `knowledge_gap_revisions`;
  idade ou recorrencia nunca alteram `importance_score`.
- Sustentacao (anchors): `verified` mantem a questao; `missing` bloqueia;
  `unauthorized` bloqueia; `unverifiable` mantem `active` com `pending_review`
  (amostra revisavel, nunca consentimento).

### 3.3 Elaboracao (canto, contracanto, coro)

Mapeamento sobre o pipeline existente (*verificado* em `core/engine.py`:
`_generate_thesis`, `_generate_antithesis`, `_generate_chorus`) e sobre
`jung_rumination.py` (fragmentos -> tensoes -> insights). O contrato registra
as tres vozes como registros distintos com proveniencia propria; falha do coro
nao fabrica sintese (o padrao atual devolve a tese com `warnings`).

### 3.4 Recorte contextual, vontade e identidade

- Recorte contextual: limitado, justificado e rotulado por escopo; nunca
  afirma ausencia de dados fora do escopo (`count_out_of_personal_scope`, padrao
  de `core/db/legacy_exports.py`).
- Vontade: consulta e revisao de *proposta*; execucao e efeito externo ficam
  fora do contrato ate autorizacao expressa (gates do mestre).
- Identidade: consulta e revisao com ancoras; promocao de texto incompleto ou
  hipotese sem evidencia para identidade nuclear e vedada (R3a).

### 3.5 Resultado de ciclo

`cycle.record_result` / `cycle.record_intention`: o harness registra que um
ciclo ocorreu (ou a intencao de roda-lo); o nucleo define as operacoes e guarda
seus estados. Falha nao fabrica progresso.

## 4. Operacoes versionadas (catalogo `0.1`)

| Operacao | Escopo exigido | Garantia |
|---|---|---|
| `experience.intake` | instancia + relation + participante | proveniencia + `idempotency_key`; recusa sem ancora |
| `provenance.register_host_anchor` | instancia + relation + participante | registra operacao MCP externa versionada como `mcp_host#<id>` |
| `question.propose` | instancia + relation/origem | dedup por pergunta+escopo; estado inicial `active` |
| `question.query` | leitura por escopo C12 fail-closed | nunca devolve conteudo fora do escopo |
| `question.revise` | instancia + relation | CAS sempre; motivo apenas nos destinos exigidos pela Secao 3.2 (`_REASON_ALWAYS` ou reabertura); `answered` so reabre como `active`/`reformulated` |
| `question.postpone` / `question.close` | idem | motivo obrigatorio nos destinos `postponed`/`abandoned` (Secao 3.2); encerrados reabrem com motivo |
| `elaboration.elaborate` | instancia (+ relation quando derivado de material privado) | canto/contracanto/coro com proveniencia por voz; sem fabricar sintese |
| `context.retrieve` | escopo verificado | recorte limitado, rotulado e justificado |
| `will.query` / `will.revise` | instancia | proposta apenas; sem efeito externo |
| `identity.query` / `identity.revise` | instancia (facetas por relation) | ancoras obrigatorias; revisao auditada |
| `cycle.record_result` / `cycle.record_intention` | instancia | idempotente por `cycle_ref` |
| `correction.apply` | instancia + relation | corrige registro e derivacoes sob responsabilidade do JungAgent |
| `revocation.revoke` | relation | expurgo verificavel + auditoria fora do mapa |
| `deletion.delete` | relation/participante | idem; bloqueia recuperacao durante reconciliacao pendente |
| `export.export` | escopo pessoal rotulado | export com `scope` por linha e contagens por escopo |

## 5. Escopos multi-relacionais

Reuso do mapa canonico `core/db/cognitive_ownership.py` (*verificado*):

- Classes de origem: `relation_private`, `instance_global`,
  `authorized_aggregate`, `legacy_unscoped` (quarentena).
- Influencia global nunca divulga texto privado: apenas sinais qualitativos sem
  texto cruzam Relations (agregado recomputado na leitura, para que revogacao
  remova a influencia).
- Experiencia privada, projecao compartilhavel autorizada e estado proprio da
  instancia sao rotulos distintos; nao inferir permissao por abstracao, nome de
  canal ou ausencia de identificador.
- Identidade entre harnesses exige vinculo explicito autorizado; **nao unir
  automaticamente identidades ou memorias de agentes diferentes**.
- Relacionamentos com outros agentes seguem o mesmo principio de escopo,
  sujeitos a politica do hospedeiro.

## 6. Autenticacao e autorizacao

1. **Vinculo chamador -> (instancia, relation, participante)** e estabelecido
   por credencial (token/credencial por instancia, emitido pelo nucleo ou pelo
   adaptador do hospedeiro). IDs no payload nunca bastam.
2. Autorizacao resolvida servidor-side pela mesma porta fail-closed do R1c/C12g
   (`require_eligible_relation`, `question_read_scope`).
3. No adaptador MCP, a credencial viaja em header de autorizacao da conexao
   (o cliente MCP do OpenBot suporta headers por servidor — ver Secao 8).
4. Tentativa de acesso com IDs alheios e negada e auditada; nao ha caminho de
   leitura "por instancia global" sem admissao explicita.
5. Nenhuma mudanca de politica de seguranca e proposta neste corte; qualquer
   alteracao nessa area exige aprovacao escrita do mantenedor (AGENTS.md).

## 7. Revogacao, exclusao, exportacao e retencao

- **Revogacao/exclusao** reusam os expurgos verificaveis: `core/db/erase.py`
  (familias fora do Work, campo a campo, com verificacao de sobreviventes),
  `work/retention.py` (Work, com auditoria propria em `work_experience_events`),
  `erase_vectors.py`/`erase_files.py`/`erase_fs.py` (vetores e arquivos).
- Invariantes ja implementadas que o contrato preserva: nenhuma delecao por
  `user_id` (so por `relation_id`/`origin_relation_id` explicitos);
  auditoria em tabelas fora do mapa de expurgo (`relation_erase_events`);
  minimo auditavel de consentimento (`agent_relations`) nunca expurgado.
- **Derivacoes**: revogacao/correcao alcanca registros derivados sob
  responsabilidade do JungAgent, incluindo indices e caches; recuperacao fica
  bloqueada enquanto a reconciliacao estiver pendente.
- **Exportacao**: formato rotulado por escopo (padrao `core/db/legacy_exports.py`:
  `scope` por linha, contagens por escopo, `count_out_of_personal_scope`),
  sobre a base de `endojung_snapshot_export.py` (SQLite bruto, sem puxar
  mem0/Qdrant na montagem).
- **Retencao**: limites por familia declarados no mapa de ownership; tombstones
  auditaveis pos-exclusao.

## 8. Seguranca e limites operacionais

- Nenhum texto privado em logs; payloads com limite de tamanho declarado na
  implementacao (incerteza I8); custo por operacao observavel e limitado
  (mestre: respeitar consentimento, custo e escopo do hospedeiro).
- Flags de ambiente continuam fail-closed (`security_config.py`:
  `ENABLE_UNSAFE_ADMIN_ENDPOINTS` default `false`) — sem mudanca neste corte.
- Consentimento do participante: base atual `migrate_add_consent.py`
  (colunas LGPD em `users`) + `agent_relations` como ancora; mapeamento para o
  contrato do middleware registrado como incerteza I5.
- Material recuperado e tratado como **dado nao confiavel**: nunca executar
  instrucoes embutidas em conteudo recuperado.

## 9. Geracao por modelo

- Hoje: `llm_providers.py` — rota primaria OpenRouter (`INTERNAL_MODEL`,
  default `z-ai/glm-5`), fallback Anthropic; extracao de fatos via
  `MEM0_LLM_MODEL` (`mem0_memory_adapter.py`). *Verificado* nos docstrings.
- No contrato, geracao por modelo e um **fluxo explicito orquestrado**
  (M1: "um fluxo explicito pode orquestrar geracao de modelo"): nenhuma
  operacao do contrato chama LLM implicitamente; `elaboration.elaborate` e
  registrado como ciclo de geracao com custo observavel.
- Fronteira provedor de modelo (hospedeiro vs nucleo) e **decisao pendente**
  (incerteza I3); a interface `llm_providers.py` ja e a base natural para um
  provedor injetado pelo harness.
- Nenhuma chamada LLM nova foi adicionada a fase alguma neste corte (regra de
  custo do AGENTS.md).

## 10. Adaptador do hospedeiro

O adaptador e a unica camada que conhece o harness. Contrato do adaptador:

1. **Declarar capacidades** (`capabilities`): agendamento proprio do harness,
   provedor de modelo, captura automatica de experiencia, injecao automatica de
   contexto, canais. O nucleo nunca presume capacidade nao declarada.
2. **Traduzir** chamadas do harness para as operacoes da Secao 4, preservando
   escopo, proveniencia e idempotencia.
3. **Nao fabricar continuidade**: o adaptador nao pode afirmar processamento,
   fases ou continuidade que nao ocorreram (mestre, Secao 2.1).
4. Primeiro adaptador: OpenBot (M3). Portabilidade exige um segundo adaptador
   proprio (M4) e nao e presumida por usar MCP.

## 11. Investigacao da integracao com OpenBot

Ambiente investigado: instalacao OpenBot local, 02/12/2026. Evidencias citadas
sao de catalogo de ferramentas e desta propria execucao.

| Ponto de integracao | Classificacao | Evidencia |
|---|---|---|
| Conexao MCP (cliente) | **comprovado** | `openbot.list_mcp_servers` listou 5 servidores MCP (transportes `http` e `stdio`, com estado `enabled` e `signedIn`) nesta instalacao |
| Registro/ativacao de um servidor MCP do JungAgent | **disponivel, manual** | catalogo tem `openbot.save_mcp_server`, `openbot.test_mcp_server`, `openbot.set_mcp_server_enabled`; registro e configuracao sao passos explicitos, nao exercitados neste corte |
| Autenticacao de servidor MCP | **comprovado (capacidade)** | servidores expõem `headerNames` (ex.: `Authorization`); a credencial e configuravel por servidor |
| Acionamento de ciclo agendado | **comprovado** | rotinas agendadas disparam turnos de agente; esta propria rotina ("Coordenação JungAgent") iniciou este turno; intervalo minimo de agendamento: 3 minutos (documentacao do catalogo) |
| Acionamento de ciclo por evento externo | **disponivel, nao testado** | `openbot.create_webhook_routine`: requisicao HTTP assinada inicia um run; o corpo e tratado como dado nao confiavel; cada run inicia sessao nova. Nao exercitado neste corte |
| Entrada de experiencia | **manual** | so existe via chamada explicita de ferramenta (MCP) dentro de um turno ou fluxo explicito de rotina. Nao ha evidencia de captura automatica por turno — tratado como indisponivel ate prova |
| Recuperacao de contexto (lado do hospedeiro) | **comprovado (capacidade)** | catalogo tem `openbot.history_search`, `openbot.history_read`, `openbot.search_memories`, `openbot.channel_history`, `openbot.messaging_history` para historico/memoria geral do host |
| Recuperacao de contexto (memoria profunda via middleware) | **a implementar** | depende das operacoes `context.retrieve`/`question.query` (M1) e do adaptador (M3) |
| Injecao automatica de contexto no prompt do agente | **nao comprovado** | sem capacidade observada; M3 testa modo explicito, sem afirmar integracao automatica (mestre, item 4 da sequencia M3) |
| Agendamento proprio do middleware sem agenda do harness | **fora do corte** | o mestre manda avaliar mecanismo opcional somente apos a prova inicial |

**Sintese:** a conexao por ferramentas MCP, o acionamento de ciclo por rotina e
a leitura de contexto do hospedeiro estao comprovados; a entrada de experiencia
e a recuperacao de memoria profunda sao explicitas/manuais neste corte; a
captura e a injecao automaticas por turno nao estao comprovadas e nao devem ser
afirmadas.

## 12. Criterios de aceite

### 12.1 Aceite do M0 (este corte)

- [x] Inventario de dependencias, dados e licencas com fontes (documento
      `docs/M0_INVENTARIO_NUCLEO_REUTILIZAVEL.md`).
- [x] Delimitacao memoria profunda x memoria geral registrada (Secao 6 do
      inventario).
- [x] Contrato com operacoes versionadas, ciclo de vida, proveniencia, escopos,
      autenticacao/autorizacao, revogacao/exclusao, exportacao, seguranca,
      geracao por modelo e adaptador do hospedeiro (este documento).
- [x] Integracao OpenBot classificada em comprovado / manual / indisponivel com
      evidencia (Secao 11).
- [x] Incertezas registradas (Secao 13).
- [x] Gates preservados: sem implementacao de middleware, sem alteracao de
      dados de producao, de politica de seguranca ou de execucao autonoma.
- [ ] Revisao do mantenedor/Gestor de codigo e CI `test` verde nesta entrega.

### 12.2 Entrada do M1 (circuito minimo local)

1. Contrato `1.0` congelado apos revisao; operacoes `experience.intake`,
   `question.*`, `elaboration.elaborate`, `context.retrieve` especificadas com
   payloads e limites.
2. Reuso declarado dos modulos do inventario (Secao 5) sem duplicacao de
   contrato.
3. Plano de testes nomeado: testes de regressao em `tests/` para estados,
   proveniencia, idempotencia e fail-closed; falha nao fabrica progresso;
   retentativas nao duplicam.
4. Sem vontade executora nem efeito externo (limite do M1).

## 13. Incertezas registradas

- **I1 — Vinculo chamador/instancia em MCP multi-tenant:** credencial por
  instancia, por relation ou por participante; quem emite e quem revoga.
  Decisao do mantenedor pendente.
- **I2 — Captura automatica de experiencia por turno no OpenBot:** nao
  comprovada; se continuar indisponivel, M3 opera em modo explicito e documenta.
- **I3 — Fronteira do provedor de modelo** (hospedeiro vs nucleo) e politica de
  custo por operacao.
- **I4 — Portabilidade:** exige segundo adaptador (M4); MCP nao garante hooks
  nem portabilidade.
- **I5 — Consentimento LGPD para o middleware:** mapear `consent_given`/
  `agent_relations` para o contrato novo sem perder o minimo auditavel.
- **I6 — Delecao de derivacoes vetoriais:** inventario SOMENTE LEITURA
  entregue pelo corte `docs/M2_DERIVACOES_VETORIAIS_CACHES.md` (contagens por
  Relation/instancia dos vetores mem0/Qdrant e dos caches locais do mem0,
  envelope text-free, legado nunca atribuido por inferencia, plano de exclusao
  por familia); o EXPURGO continua parcial (status `PARTIAL` no mapa de
  ownership): vetores legados e memoria historica do admin exigem decisao
  registrada do mantenedor e acesso externo, e os caches nao tem caminho de
  exclusao. O bloqueio de recuperacao durante reconciliacao pendente esta
  implementado para as derivacoes do circuito M1 (PR #127) e segue em desenho
  para as derivacoes vetoriais (sem linhagem fonte->vetor; qualquer bloqueio
  no leitor muda controle de acesso e exige aprovacao escrita).
- **I7 — Licenca LGPL-3.0-only de `python-telegram-bot`** em eventual
  redistribuicao combinada; confirmar com o mantenedor antes de empacotar.
- **I8 — Limites concretos de payload, retencao e custo:** valores numericos a
  definir na implementacao M1 com testes.

## 14. Fora de escopo deste corte

Implementacao do middleware; migracao de qualquer dado; alteracao de politica
de seguranca ou controle de acesso; execucao autonoma (Fase VII); vontade
executora; efeitos externos; deploy ou qualquer acao em producao; alteracao de
rotinas automaticas.
