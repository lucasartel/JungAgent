# M2 — Corte revisavel: retratacao e correcao de material derivado (item 3)

**Status:** corte implementado e testado localmente; **nao declara aceite
integral do M2**. Base: `origin/main` apos as PRs #122 (M1), #123/#124
(isolamento), #125 (R3a) e #126 (bloqueio de promocao identitaria). Cobre o
item 3 do `docs/M2_CORTE_ISOLAMENTO.md` — correcao de derivacoes, que ate
aqui so tinha exclusao (`core/db/erase.py`) — sob o contrato M0
(`docs/M0_CONTRATO_INTEGRACAO.md`, operacao `correction.apply`, principios
2-5 e Secao 7).

Nada aqui altera politica de seguranca, habilita execucao autonoma, envia
mensagens ou toca producao; persistencia, proveniencia e trilha de revisao
existentes sao preservadas.

## 1. Inventario: caminhos e dados derivados do circuito M1

O circuito M1 (`engines/interiority_circuit.py`) tem **uma fonte externa de
conteudo** (o gerador explicito de vozes) e **dois tipos de fonte persistida**
das quais todo o resto deriva por referencias explicitas:

| Familia | Tabela | Papel | Linhagem |
|---|---|---|---|
| Experiencia | `interiority_experiences` | fonte (M0 3.1) | derivada de `source_refs` externos (`tipo#id`) |
| Eventos de ciclo de vida | `interiority_experience_events` | historico proprio da fonte | `experience_id` |
| Questao viva | `knowledge_gaps` (com `question_kind`) | fonte (M0 3.2, reuso R1) | derivada de `source_refs` |
| Revisoes/ancoras da questao | `knowledge_gap_revisions`, `knowledge_question_anchors` | historico/proveniencia da fonte | `gap_id` |
| Elaboracao (canto/contracanto/coro) | `interiority_elaborations` | **derivado** | `experience_id` ou `gap_id` (+ `source_refs`) |
| Vozes | `interiority_voices` | **derivado** | `elaboration_id` |

Caminhos de **leitura** do circuito: `context.retrieve`
(`engines/interiority_context.py`) — questoes vivas (`search_knowledge_questions`),
experiencias admitidas (`list_experiences_in_scope`) e elaboracoes com vozes
(`list_elaborations_in_scope` + `voices_for`). Caminhos de **replay de
escrita** (`experience.intake`/`elaboration.elaborate` por chave de
idempotencia) devolvem o resultado original registrado.

**Regra de linhagem deste corte**: so a linhagem por referencia explicita
(`experience_id`/`gap_id`/`elaboration_id`) e alcancada. Historico proprio da
fonte (eventos, revisoes, ancoras) nao e material derivado e nao e bloqueado;
linhagem implicita por `source_refs` (ex.: questao que ancora a mesma fonte
de uma experiencia) permanece aberta (Secao 5).

## 2. O menor circuito completo coberto

`correction.apply` -> propagacao fonte->derivacoes -> bloqueio de recuperacao
-> `correction.reconcile` -> retomada da leitura, tudo no mesmo escopo
(instancia + Relation):

1. **Pedido** (`engines/interiority_corrections.apply_correction`): acao
   `correction` (alegacao de correcao) ou `retraction` (retratacao) sobre um
   alvo (`experience`, `question` ou `elaboracao`) com `reason` e
   `source_refs` (proveniencia do proprio pedido) e `idempotency_key`
   vinculada ao pedido original.
2. **Propagacao** (`core/db/derived_correction_lineage.closure`): alvo +
   derivacoes deterministicas viram impactos com `role`
   (`source`/`derivation`) e fonte imediata (`upstream_kind`/`upstream_id` —
   voz -> elaboracao -> experiencia/questao). So linhas do MESMO escopo sao
   alcancadas. **Derivacoes novas** (corrida entre pedido e elaboracao) sao
   capturadas de forma transacional ao nascer
   (`core/db/derived_correction_records.capture_new_derivation`): a gravacao
   da elaboracao e a captura do bloqueio sao UM commit sob a guarda
   `core.db.db_lock` (`create_captured_elaboration`) — a derivacao nunca fica
   visivel a leitor concorrente sem o bloqueio aplicado —, a **voz nova
   tambem nasce capturada** (`record_captured_voice`: gravacao e captura no
   MESMO commit) e fica bloqueada ate a decisao DELA, mesmo quando a
   reconciliacao ja marcou a elaboracao (ou a fonte) como `retained` — a
   captura acha o pedido pela elaboracao em QUALQUER estado e o registro novo
   entra `pending` (`retracted` so quando a linhagem foi retirada), reabrindo
   o pedido `reconciled`; a captura roda tambem quando a geracao falha e o
   resultado de `elaborate` so devolve conteudo desbloqueado. Fonte bloqueada
   recusa nova geracao (`refused`, motivo auditavel): nada derivado de fonte
   `pending`/`retracted` entra na leitura.
3. **Bloqueio de recuperacao**: `retraction` nasce com todos os impactos
   `retracted` (exclusao definitiva da leitura, tombstone auditavel);
   `correction` nasce com todos `pending` e `context.retrieve` **nao entrega
   o material** enquanto houver reconciliacao pendente — as contagens por
   estado vem em `correction_withheld` (nunca silenciosa, nunca ausencia).
   O bloqueio de questoes e aplicado antes do corte da busca
   (`exclude_ids`): material bloqueado nunca consome a janela de resultados,
   nunca oculta questao elegivel nem torna `truncated` falso.
4. **Reconciliacao** (`reconcile_correction`): decisao por registro
   (`retracted` = retirado; `retained` = mantido apos revisao) com `reason`
   e `reviewer_id`, gravada na trilha (`derived_correction_impacts`).
   Cada decisao carrega a `material_version` do material que o revisor LEU
   (vem em cada impacto do envelope): decisao sobre versao que ja mudou e
   recusada (`correction_impact_material_changed`), decisao sem versao e
   recusada (`correction_impact_material_version_required`) e a gravacao
   reconfere a versao (CAS) contra a mudanca concorrente entre a leitura e a
   escrita. A troca efetiva do material (retentativa que grava conteudo novo
   na linha da voz; `question.revise` que troca o estado, a interpretacao e a
   justificativa da questao, na mesma transacao da gravacao; o fechamento da
   elaboracao (`finalize_elaboration`) que troca o `status`/`warnings`
   visiveis dela, na mesma transacao do fechamento) avanca a versao e
   devolve o impacto a `pending`.
   Decisoes parciais mantem o pedido `pending_reconciliation` e o bloqueio
   nos registros restantes; sem impactos pendentes o pedido fecha como
   `reconciled`.
5. **Retomada**: registros `retained` voltam a ser lidos; `retracted` e
   `pending` continuam fora do recorte. Regra de uniao: decisao `retained`
   de um pedido nunca desbloqueia o bloqueio de outro pedido.

Tabelas novas: `derived_corrections` (pedido: acao, alvo, motivo,
referencias, status) e `derived_correction_impacts` (trilha por registro:
papel, fonte imediata, estado/decisao, versao do material revisado, motivo,
revisor, carimbos).

## 3. Garantias e testes

| Garantia | Como fica | Teste |
|---|---|---|
| Correcao/retratacao rastreavel ate a fonte e suas derivacoes | impacto por registro com `role` e `upstream_kind`/`upstream_id`; pedido com `source_refs` e `reason` | `tests/test_m2_derived_corrections.py` |
| Leitura segura com reconciliacao pendente | `pending`/`retracted` fora de `context.retrieve`; `correction_withheld` por estado; voz bloqueada nao entrega `content` | idem |
| Material derivado novo sob fonte bloqueada | geracao recusada (`refused`, motivo auditavel); derivacoes nascidas depois do pedido — inclusive na corrida com a geracao — capturadas de forma transacional na trilha do pedido | idem |
| Bloqueio antes de qualquer leitura ou retorno do conteudo | verificacao da fonte, gravacao da elaboracao e captura do bloqueio sao UMA guarda + UM commit (`create_captured_elaboration`); a captura roda tambem quando a geracao falha; o resultado de `elaborate` so devolve conteudo desbloqueado (`correction_withheld`; voz bloqueada com `content=None`/`withheld=True`; sintese marcada `withheld`) e a leitura concorrente nunca enxerga a derivacao sem o bloqueio | `test_correction_in_the_creation_window_never_exposes_the_derivation`, `test_failure_mid_generation_still_blocks_the_material` |
| Voz nascida na corrida com a reconciliacao | a voz nova entra na trilha no NASCIMENTO (gravacao + captura no MESMO commit, `record_captured_voice`) e fica bloqueada ate a decisao DELA — inclusive durante a geracao e mesmo com a reconciliacao tendo marcado a elaboracao (ou a fonte) como `retained`, quando a captura encontra o pedido pela elaboracao em qualquer estado; o impacto novo `pending` reabre o pedido `reconciled` | `test_partial_reconciliation_mid_generation_blocks_new_voices_at_birth`, `test_reconciled_mid_generation_new_voice_is_captured_and_reopens_the_request` |
| Concurrencia entre processos | a guarda `core.db.db_lock` e exclusiva TAMBEM entre processos (mutex por transacao SQLite em `<banco>.guard`): com dois processos sobre o mesmo arquivo, a confirmacao de uma correcao nao cai entre a lista de bloqueios e a busca de conteudo, nem entre a verificacao da fonte e a gravacao da elaboracao; e o fechamento da elaboracao (`finalize_elaboration`) roda inteiro — leitura, atualizacao, versionamento e commit/rollback — sob a mesma guarda: o `context.retrieve` nunca le a lista de bloqueios antes do fechamento e busca o material que voltou a `pending` depois dele, e um `commit` concorrente na mesma conexao (`db.transaction` sob `db._lock`, `ensure_schema` do circuito) nao confirma a transacao do fechamento pela metade | `test_second_process_confirmation_cannot_land_inside_the_read_window`, `test_second_process_correction_cannot_land_inside_the_source_verification_window`, `test_second_process_finalize_cannot_land_inside_the_read_window`, `test_finalize_window_shared_connection_commit_cannot_interfere`, `test_finalize_failure_rolls_back_inside_the_guard_window` |
| Isolamento entre instancias e Relations | escopo fail-closed do M2 (`engines/interiority_scope.py`); alvo de outro escopo recusado (`correction_target_out_of_scope`); impactos carimbados por instancia + Relation | idem |
| Preservacao dos demais escopos | correcao/retratacao numa Relation nao altera leitura nem linhas de outra Relation/instancia | idem |
| Decisao amarrada a versao do material | cada decisao carrega a `material_version` que o revisor leu (vem em cada impacto do envelope); repeticao atrasada de decisao velha e mudanca concorrente do material sao recusadas (`correction_impact_material_changed`), decisao sem versao e recusada (`correction_impact_material_version_required`) e o conteudo novo so aparece com decisao sobre a versao nova — bloqueio ate la. Vale para todo caminho que troca material decidido: retentativa de voz, `question.revise` (estado/interpretacao/justificativa, na mesma transacao da gravacao da questao) e o fechamento da elaboracao (`status`/`warnings` visiveis, na mesma transacao do fechamento) | `test_late_replay_of_an_old_decision_never_unveils_the_new_material`, `test_material_change_during_a_decision_is_refused_and_keeps_the_block`, `test_question_change_after_retained_demands_a_new_decision`, `test_question_change_during_pending_rejects_the_stale_decision`, `test_elaboration_status_change_after_retained_demands_a_new_decision`, `test_elaboration_status_change_during_pending_rejects_the_stale_decision` |
| Repeticao idempotente | `UNIQUE(agent_instance, idempotency_key)` + replay do payload (`idempotency_key_payload_mismatch`); reconciliacao repetida sobre a versao vigente do material e no-op; corrida de chave devolve o vencedor | idem |
| Falhas observaveis | codigos `ValueError` (`correction_target_not_found`, `correction_target_out_of_scope`, `correction_impact_unknown`, `correction_impact_already_resolved`, `correction_impact_material_changed`, `correction_impact_material_version_required`, `correction_decisions_required`, ...); transacao unica com rollback | idem |
| Expurgo por Relation completo | `derived_corrections`/`derived_correction_impacts` no mapa de `core/db/erase.py` (motivo/decisao redigidos; escopo e auditoria preservados) | idem |

## 4. Mecanismo (estados e sentinelas)

- **Pedido**: `pending_reconciliation` -> `reconciled` (CAS versionado); um
  impacto novo `pending` (registro nascido depois) devolve o pedido a
  `pending_reconciliation`.
- **Impacto**: `pending` -> `retracted` | `retained` (decisao final, uma
  vez; decisao igual repetida sobre a versao vigente do material e no-op,
  decisao diferente responde `correction_impact_already_resolved`). Cada
  impacto carrega a `material_version` do material revisado: a troca efetiva
  do material (retentativa de voz; `question.revise`; fechamento da
  elaboracao, que troca `status`/`warnings`) avanca a versao
  (decisao amarrada a versao antiga responde
  `correction_impact_material_changed`) e devolve o impacto `retained` a
  `pending`. Retratacao nasce `retracted`.
  Registro novo na trilha nasce `pending` (`retracted` quando a linhagem foi
  retirada) e nunca herda `retained`: a decisao foi sobre o material antigo e
  o novo fica bloqueado ate a decisao dele.
- **Leitura**: bloqueado = impacto `pending` (bloqueio ate revisao) ou
  `retracted` (retirada permanente). O recorte nunca afirma ausencia: a
  contagem por estado vem em `correction_withheld`.
- **Escopo**: mesma porta fail-closed do circuito (instancia vinculada
  server-side + Relation com cadastro verificado +
  `require_eligible_relation`); pedido/decisao de outro escopo responde
  `correction_out_of_scope`, sem oraculo sobre alheios.
- **Sem mudanca de conteudo da fonte**: este corte registra e propaga a
  correcao/retratacao; reescrita do texto da fonte continua com os mecanismos
  existentes (`question.revise` CAS para questoes — que troca material
  decidido e por isso avanca a `material_version` do impacto) e permanece
  aberta para experiencias/vozes (Secao 5).

## 5. O que permanece aberto (nao declarado aceito)

1. **Reescrita/substituicao de conteudo da fonte** (experiencias, vozes):
   `correction` hoje bloqueia, propaga e reconcilia; o texto corrigido em si
   entra como novo registro (nova experiencia/elaboracao), nunca sobrescrito.
2. **Linhagem implicita por `source_refs`** e derivados fora do circuito M1
   (unidades de conhecimento e `knowledge_question_unit_links` do R1c,
   indices e caches vetoriais mem0/Qdrant — incerteza I6 do contrato M0).
3. **Leitores fora de `context.retrieve`**: montagem de prompt legada,
   cockpit/admin, probes e replay de escrita nao aplicam o bloqueio.
4. **Autenticacao de transporte** (item 4 do M2): `participant_user_id`,
   `reviewer_id` e claims de Relation continuam alegacao do chamador ate o
   adaptador do hospedeiro provar a identidade. A fronteira fail-closed de
   credencial por vinculo foi entregue em `docs/M2_AUTENTICACAO_TRANSPORTE.md`,
   mas a atestacao da identidade do participante segue nao comprovada —
   autenticacao efetiva nao declarada.
5. **C12 remanescente** (item 5 do M2): agregados globais auditaveis por
   instancia, memoria historica do admin e inventario/expurgo de vetores.
6. **Retencao/tombstone de longo prazo** dos pedidos reconciliados e
   politica de expurgo do proprio ledger alem do expurgo por Relation.

Nenhum item acima e declarado aceito por este corte; a suíte completa roda na
CI `test`.
