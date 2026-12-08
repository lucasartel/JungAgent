# M2 — Corte revisavel: inventario e plano verificavel de revogacao e exclusao de derivacoes vetoriais e caches (item 5 / I6)

**Status:** inventario **SOMENTE LEITURA** implementado; caminhos verificaveis
de exclusao por instancia do cache local do mem0 e dos caches de mundo, com
redacao seletiva do conteudo privado, entregues em cortes proprios. O indice
BM25 legado sem leitor local foi aposentado. Este documento **nao declara
aceite integral do M2**
e **nao executa nem autoriza nenhum expurgo em producao**. Base: `origin/main`
apos as PRs #127-#130. Cobre a primeira lacuna
comprovada do item 5 do `docs/M2_CORTE_ISOLAMENTO.md` — inventario/expurgo de
vetores (C12g) e a incerteza **I6** do contrato M0
(`docs/M0_CONTRATO_INTEGRACAO.md`): o inventario de delecao das derivacoes
vetoriais e de caches do mem0, que ate aqui era `PARTIAL` sem produto
verificavel.

Nada aqui altera politica de seguranca ou controle de acesso, habilita
execucao autonoma, envia mensagens ou toca producao. Os caminhos de expurgo
sao operacoes explicitas e verificaveis; nenhum expurgo roda por conta propria.

## 1. Inventario: produtores, indices, caches, leitores e caminhos de exclusao

| Familia | Produtores | Indices/caches | Leitores | Caminho de exclusao |
|---|---|---|---|---|
| Vetores mem0/Qdrant | `mem0_memory_adapter.add_exchange` -> `Memory.add` (extracao de memorias via `MEM0_LLM_MODEL`) | colecao Qdrant `jung_memories_<instance>`; namespace `relation:<relation_id>` (`mem0_memory_adapter.relation_namespace`) | `get_context`, `get_all_memories`, `core/db/semantic_memory.py` | `core/db/erase_vectors.erase_relation_vectors` (namespace exato, preflight + verificacao pos-apagagem) |
| Chave pre-Relation (legado) | gravacoes anteriores ao corte de Relations | mesma colecao, chave crua do participante | leitura de compatibilidade do admin (mestre, checkpoint 01/12) | **nenhum** — reportada (`_legacy_report`), nunca apagada por inferencia |
| Cache local do mem0 `history` | `SQLiteManager.add_history` do mem0 2.2.1 a cada ADD/UPDATE/DELETE de memoria — o evento DELETE **grava o texto apagado** (`memory/main.py`, `_delete_memory`) | SQLite local (antes `~/.mem0/history.db`; alvo por instancia `mem0_history.<carimbo>.db`, ativo so com o opt-in `MEM0_HISTORY_DB_PER_INSTANCE`) | nenhum no repositorio (API `Memory.history`, fora do JungAgent) | `core/db/erase_history_cache.erase_instance_history_cache` (arquivo carimbado da instancia, preflight + remocao por identidade + contagem nova; por Relation: `not_erased_by_inference`) |
| Cache local do mem0 `messages` | `SQLiteManager.save_messages` (ultimas 10 mensagens brutas por escopo de sessao) | mesmo SQLite local | o proprio mem0 (`get_last_messages` alimenta a extracao) | mesmo caminho da linha acima (o arquivo carimbado e removido inteiro) |
| Cache de mundo | `world_consciousness.py:312-315` (`world_state_cache.<instance>.json`, `world_state_history.<instance>.jsonl`) | arquivos por instancia; payload e registros JSONL precisam provar `agent_instance` | `instance_dashboard.py:76`, `consciousness_loop.py:2331`, `engines/synthesis_action.py:148` | `core/db/erase_world_cache.erase_instance_world_cache` e `redact_instance_world_cache` (preflight, identidade regular sem link compartilhado, operacao e verificacao nova) |
| Projecao de indexacao R1c | `core/db/knowledge_unit_index.py` (fila `processing_queue`, `refresh_unit_index`) | tabela `knowledge_unit_index` | `search_knowledge_units` | `core/db/erase.py` (`_ERASE_DELETE_TABLES`: linha apagada com a Relation) |
| Indice BM25 legado | `bm25_search.py` | stub de compatibilidade inerte, sem cache ou índice | nenhum no repositorio; `rg` confirmou ausência de importadores/chamadores | aposentado; busca retorna vazio sem reter dados |
| Fallback semantico SQLite | `core/db/semantic_memory._fallback_keyword_search` | tabelas-fonte (nao derivadas) | `semantic_search` | expurgo das tabelas-fonte (`core/db/erase.py`) |

O que este corte **nao** alcanca (ja identificado, sem mudanca): linhagem
implicita por `source_refs`, unidades de conhecimento como derivados de
correcao (`docs/M2_CORRECAO_DERIVACOES.md`, Secao 5) e leitores fora de
`context.retrieve`.

## 2. O que este corte entrega

- **`core/db/vector_cache_inventory.py`** (somente leitura): envelope
  auditavel text-free por escopo com as familias `vectors`, `cache`,
  `legacy_cache`, o plano de exclusao `erasure` e `legacy_unscoped: None` em
  todos os escopos. Duas superficies, a mesma cadeia validada dos agregados
  (M2, item 5): `vector_cache_inventory` (participante —
  `processing_queue.resolve_stats_scope`) e `internal_vector_cache_inventory`
  (interna privilegiada — `resolve_internal_stats_scope`).
- **Cache local por instancia** (`mem0_memory_adapter.history_cache_path_for` /
  `history_cache_binding` / `legacy_history_cache_path`): um arquivo
  `mem0_history.<carimbo>.db` por instancia (carimbo LOSSLESS por
  percent-encoding: nomes distintos nunca colidem e o nome decodifica de volta
  a instancia — round-trip verificado; mesmo diretorio dos caches de mundo:
  `RAILWAY_VOLUME_MOUNT_PATH`/`/data`/`./data`). As contagens do cache so sao
  atribuidas com o **vinculo arquivo<->instancia provado** — o arquivo ativo e
  o proprio arquivo carimbado da instancia VALIDADA (nunca o caminho da
  configuracao global de outro processo) — e com a **origem do arquivo com
  EVIDENCIA DE CRIACAO** (`history_cache_origin`): o nome prova como o caminho
  foi construido e o `lstat` prova a identidade do nome (arquivo comum, sem
  link, um so nome), mas **nenhum dos dois prova quem escreveu o conteudo** —
  uma copia byte a byte do cache de OUTRA instancia sob o nome desta passaria
  nas duas conferencias e atribuiria linhas alheias a ela (reproduzido na
  revisao). A prova de origem e o **marcador de criacao gravado DENTRO do
  arquivo** pela instancia dona no momento em que o runtime o cria
  (`history_cache_attest`/`history_cache_evidence`, tabela
  `cache_origin_evidence`), gravado pelo **mesmo descritor que criou o
  arquivo** — nunca reabrindo o caminho: a troca do arquivo entre a criacao e
  a gravacao nao alcanca o marcador (ele so cai no arquivo criado) e, sem o
  caminho comprovadamente o mesmo arquivo no fim, responde
  `skipped`/`cache_origin_unverifiable` (reproduzido na revisao). Copia do
  cache de outra instancia, arquivo
  renomeado, arquivo pre-existente nunca adotado, symlink, inode compartilhado
  ou marcador ilegivel respondem `unknown`/`cache_origin_unverifiable` e
  **nunca atribui contagens**. A leitura e a prova vao do **mesmo arquivo**
  (`attributed_cache_state`: descritor pineado, `O_NOFOLLOW`, leitura pelo
  proprio descritor, identidade reconferida apos a leitura e o caminho
  precisando continuar apontando para o mesmo inode): uma substituicao do
  arquivo durante a leitura tambem responde `unknown` sem contagens. *Limites
  declarados:* quem pode reescrever o conteudo do arquivo pode forjar o
  marcador (a prova e de que o arquivo e o mesmo criado pela instancia, nao de
  autoria de cada linha) e um bind mount continua indistinguivel. Override
  operacional `MEM0_HISTORY_DB_PATH` pode apontar varias instancias ao mesmo
  arquivo: sem dono provavel o inventario responde `unknown`/`cache_path_binding_unverifiable`
  e **nunca atribui contagens**. Antes o mem0 usava `~/.mem0/history.db`,
  arquivo UNICO compartilhado por todas as instancias, sem carimbo de escopo.
  O arquivo antigo **nao e movido nem apagado**: vira legado reportado
  (`legacy_history_cache_path`).
- **Cache ATIVO x arquivo HISTORICO, nunca confundidos**: os campos de topo da
  secao `cache` descrevem o runtime (`runtime`: `per_instance` com o opt-in
  ligado, sem override e com caminho por instancia efetivo; `shared_default`
  quando o runtime cai no padrao compartilhado do mem0 — opt-in desligado OU
  opt-in ligado com instancia sem caminho verificavel, onde a configuracao
  nao tem `history_db_path` que usar; `shared_override` com
  `MEM0_HISTORY_DB_PATH`). **O modo reflete o caminho efetivamente usado**: o
  inventario nunca informa `per_instance` quando a configuracao recorreu ao
  cache compartilhado (revisao). O arquivo carimbado da instancia que **nao**
  e o ativo aparece so em `historical_file`, sempre com `active: False`.
  Ausente ou antigo, ele continua sendo apenas o arquivo historico e **nunca e
  apresentado como inventario do runtime** (revisao do corte).
- **Mudanca de runtime SEPARADA e opt-in** (`MEM0_HISTORY_DB_PER_INSTANCE`,
  default OFF): trocar o arquivo ativo do mem0 **nao e somente leitura** —
  tambem troca o historico de MENSAGENS que o mem0 le (tabelas
  `history`/`messages`: `Memory.history`, o `get_last_messages` que alimenta a
  extracao e o texto gravado em cada ADD/UPDATE/DELETE, inclusive o texto
  apagado em DELETE); as linhas anteriores continuam no arquivo antigo e **nao
  sao migradas**. O padrao preserva o comportamento existente (sem
  `history_db_path` no config: o mem0 segue no proprio historico padrao dele) e
  a decisao de virar o runtime e do mantenedor (testes de compatibilidade em
  `test_mem0_history_runtime_switch_is_opt_in_and_preserves_existing_behavior`).
- **Contagens sem escopo nunca expostas, e legado sem oraculo**: o legado
  compartilhado (arquivo unico pre-corte, que pode conter linhas de OUTRA
  instancia) e reportado SEM contagens em interface nenhuma — participante,
  admin ou interna (`legacy_cache_shared_unscoped`): `attributed: None` sozinho
  nao ocultava as contagens. Alem das contagens, a interface de PARTICIPANTE
  tambem **nao revela presenca nem estado** do arquivo: la o estado e uniforme
  (`not_reported`) e o arquivo nem e consultado (ausente, valido ou invalido, a
  mesma resposta); o estado da quarentena segue observavel so na interface
  interna privilegiada, para o plano de exclusao.
- **Zero sem prova nunca e inventario completo**: sem Relations registradas o
  estado e o da disponibilidade do armazenamento, apurada **com prova de
  acesso** (`storage_probe`/`storage_phase` de `erase_vectors`: URL configurada
  e objeto adaptador nao comprovam que o Qdrant responde — so a leitura real de
  sondagem vira `ready`; adaptador presente e inacessivel vira
  `unavailable`/`vector_store_unavailable`, sem leitura vira
  `unknown`/`storage_access_unproven`) com `count: None` fora da fase `ready`,
  e o total por instancia cobre SOMENTE as Relations registradas
  (`coverage: registered_relations`, `complete: False`).
- **Falha de registro vira recusa, nunca excecao crua**: registro ausente ou
  inacessivel responde o envelope de recusa (`available: False`) com
  `registry_unavailable` nas duas interfaces.
- **Separacao explicita inventario x expurgo**: o inventario nao chama
  `delete`/`delete_all` nem qualquer escrita; o expurgo de vetores continua em
  `core/db/erase_vectors.py`; para os caches NAO existe caminho de expurgo e o
  envelope registra isso (`erasure.cache.status = pending_own_cut`,
  `erasure.legacy_cache.status = not_erased_by_inference`).

## 3. Garantias e testes (`tests/test_m2_vector_cache_inventory.py`, 30)

| Garantia | Como fica | Teste |
|---|---|---|
| Inventario do escopo proprio com contagens | Relation conta o proprio namespace; instancia soma as Relations registradas (`coverage: registered_relations`, `complete: False`) | `test_relation_inventory_counts_own_vectors_and_never_attributes_the_cache`, `test_instance_inventory_totals_vectors_and_counts_the_instance_cache` |
| Isolamento por instancia e Relation | duas instancias e duas Relations no mesmo banco nunca cruzam contagens; cache local e um arquivo por instancia | `test_two_instances_never_cross_counts` |
| Vinculo arquivo<->instancia verificavel | caminho derivado da instancia VALIDADA (nunca da config global do processo); carimbo lossless com round-trip | `test_cache_binding_is_scoped_to_the_validated_instance_not_global_config`, `test_cache_path_stamp_is_lossless_and_scoped_per_instance` |
| Origem do arquivo com evidencia de criacao, nao so o nome | nome e `lstat` nao provam quem escreveu o conteudo: copia do cache de outra instancia, arquivo renomeado e arquivo sem marcador respondem `unknown` SEM contagens (`cache_origin_unverifiable`) — so o marcador de criacao gravado dentro do arquivo pela instancia dona pelo mesmo descritor que criou o arquivo (`history_cache_attest`) prova origem — a troca do arquivo entre a criacao e a gravacao nunca escreve o marcador em cache alheio e recusa a atribuicao (`skipped`/`cache_origin_unverifiable`, inventario `unknown` sem contagens); link simbolico, inode compartilhado e nao-arquivo tambem nunca atribuem | `test_cache_copy_of_another_instance_is_never_attributed`, `test_renamed_cache_file_is_never_attributed_to_its_new_name`, `test_cache_without_creation_evidence_is_never_attributed`, `test_substitution_between_creation_and_marker_refuses_attribution`, `test_cache_origin_rejects_symlink_to_another_instance_cache`, `test_cache_origin_rejects_file_shared_by_two_names`, `test_cache_origin_requires_a_plain_file` |
| Leitura e prova do MESMO arquivo | atribuicao por descritor pineado (leitura pelo proprio descritor, identidade reconferida apos a leitura): substituicao do arquivo durante a leitura responde `unknown` sem contagens | `test_substitution_during_read_refuses_attribution` |
| Modo de runtime reflete o caminho efetivo | opt-in ligado com instancia sem caminho verificavel faz a config recorrer ao padrao compartilhado do mem0: `shared_default`, nunca `per_instance` | `test_runtime_mode_reflects_the_effective_shared_fallback` |
| Cache ATIVO x arquivo HISTORICO | os campos de topo sao o runtime (`runtime`); o arquivo carimbado nao ativo so aparece em `historical_file` (`active: False`), inclusive quando ausente; os dois modos e a troca entre eles estao cobertos | `test_cache_section_separates_active_cache_from_historical_file`, `test_absent_historical_file_is_never_the_runtime_inventory` |
| Nomes distintos nunca colidem | `a/b` e `a_b` produzem arquivos distintos, cada um so le as linhas do dono | `test_distinct_instance_names_never_collide_in_cache_paths` |
| Sem vinculo provado, estado `unknown` | override compartilhado nunca atribui contagens (`cache_path_binding_unverifiable`) | `test_shared_override_never_attributes_cache_counts` |
| Contagens sem escopo nunca expostas | legado compartilhado (inclusive linhas de outra instancia) sem contagens em interface nenhuma (`legacy_cache_shared_unscoped`) | `test_legacy_counts_are_never_exposed_on_any_interface`, `test_legacy_cache_is_reported_never_attributed_and_never_erased` |
| Legado sem oraculo para participantes | estado uniforme (`not_reported`) sem consultar o arquivo — ausente, valido ou invalido, a mesma resposta; estado so na interface interna | `test_participant_interface_never_consults_the_shared_legacy_file` |
| Registro ausente/inacessivel = recusa | envelope de recusa com `registry_unavailable` nas DUAS interfaces, nunca excecao crua | `test_registry_failures_are_refusal_envelopes_on_both_interfaces` |
| Zero sem prova nunca e inventario completo | sem Relations registradas o estado e o do armazenamento (`unknown`/`unavailable`, `count: None` fora da fase `ready`) | `test_zero_relations_never_present_verified_zero_without_storage_proof` |
| Disponibilidade com prova de acesso | `ready` exige leitura real: adaptador presente e inacessivel nunca e `ready` (`vector_store_unavailable`); sem leitura, `storage_access_unproven` | `test_storage_ready_requires_a_real_read_not_configuration` |
| Claim alheio/inexistente sem oraculo | sentinela canonica uniforme (`relation_scope_required_for_production`), sem nenhuma contagem consultada | `test_foreign_and_missing_relation_claims_refuse_uniformly` |
| Revogacao recusa com sentinela de elegibilidade | `relation_not_eligible`, fail-closed | `test_ineligible_relation_is_refused_with_eligibility_sentinel` |
| Falha de adaptador e recusa observavel, nunca zero | `unknown`/`unavailable`/`partial` com `count: None`; soma parcial nunca vira total | `test_adapter_failures_are_observable_refusals_never_zero` |
| Falha de leitura de cache nunca e zero | ausencia de arquivo e a unica ausencia que vira zero (e prova); sem evidencia de criacao legivel o estado e `unknown` SEM contagens e, com origem provada, schema errado vira `unavailable` observavel | `test_cache_failures_are_observable_refusals_never_zero` |
| Linhas de cache sem escopo nunca viram contagem de Relation | `cache_rows_not_relation_attributable` | `test_relation_inventory_counts_own_vectors_and_never_attributes_the_cache` |
| Troca de arquivo ativo e opt-in separado | `MEM0_HISTORY_DB_PER_INSTANCE` default OFF preserva o comportamento existente (sem `history_db_path`); o efeito sobre o historico de mensagens do mem0 esta documentado | `test_mem0_history_runtime_switch_is_opt_in_and_preserves_existing_behavior` |
| Envelope text-free | texto de memoria/mensagem e identidade de participante nunca aparecem | `test_envelope_never_carries_private_markers` |
| Caminho de exclusao verificavel por familia | `erasure` fixo no envelope: so vetores tem caminho | `test_legacy_cache_is_reported_never_attributed_and_never_erased` |

Validacao local: `tests/test_m2_vector_cache_inventory.py` (30) e os arquivos
de teste dos modulos tocados (`erase_vectors`, `mem0_memory_adapter`:
`test_erase_relation_cli`, `test_c12g_relation_vectors`,
`test_c12g_vector_scope_gate`, `test_mem0_namespace_count`,
`test_mem0_real_version_compat`, `test_relation_memory_scope`), um arquivo por
vez. A suite completa roda na CI `test`.

## 4. Plano verificavel de revogacao e exclusao

Regra comum de todos os passos futuros: preflight de leitura ANTES de qualquer
remocao, verificacao por contagem NOVA depois, `unknown`/`unavailable` nunca
contam como limpo, legado nunca apagado por inferencia, e nenhum passo roda em
producao sem decisao registrada do mantenedor.

1. **Vetores por Relation** — caminho existe e e verificavel
   (`erase_relation_vectors` + `vectors_are_clean`, orquestrados por
   `scripts/erase_relation.py`). *Pendencia:* o expurgo da **chave legada** e a
   **memoria historica do admin** (mestre, checkpoint 01/12: memorias sob a
   chave historica do usuario e sob `relation:<id>`) exigem decisao registrada
   do mantenedor e acesso ao Qdrant de producao — **nao executados** e nao
   autorizados por este corte.
2. **Cache local do mem0 (`history`/`messages`)** — o caminho POR INSTANCIA
   agora EXISTE e e verificavel (`core/db/erase_history_cache.py`:
   `erase_instance_history_cache` + `history_cache_is_clean`, com a prova de
   inatividade em `core/db/erase_history_cache_quiescence.py` e a mecanica de
   nomes sem sobrescrita em `core/db/erase_history_cache_removal.py`;
   `tests/test_m2_history_cache_erase*.py`): exclusao do arquivo carimbado
   `mem0_history.<carimbo>.db` (vinculo arquivo<->instancia **e origem do
   arquivo** verificados antes de qualquer remocao — evidencia de criacao
   registrada dentro do arquivo, sem link simbolico, sem inode compartilhado;
   sem vinculo provado — override compartilhado, alias de filesystem,
   copia/rename sem marcador — nada e removido por atribuicao; substituicao do
   arquivo antes da remocao e recusada e o arquivo trocado e restaurado no
   caminho), com o mesmo formato do expurgo de vetores
   (preflight -> remocao -> contagem nova -> `unknown`/`unavailable` nunca
   limpo; falha de remocao restaura o arquivo e nunca e limpeza comprovada).
   **Inatividade COMPROVADA do SQLite e exigida**: ausencia do arquivo
   principal nunca comprova limpeza em uso (WAL guarda linhas commitadas e a
   conexao aberta segue lendo o inode removido) — antes de remover e na prova
   final vale a condicao verificavel (nenhum descritor aberto sobre o arquivo,
   varredura de `/proc`, e nenhum auxiliar `-wal`/`-shm`/`-journal`); sem essa
   prova a operacao e recusada ou responde estado incerto, nunca limpeza.
   Auxiliares sao tratados com seguranca: so o que nao pode guardar linhas
   (`-shm`, indice do WAL, e `-wal`/`-journal` vazios) e removido junto com
   identidade conferida; auxiliar com conteudo ou fora do formato (link,
   diretorio, inode compartilhado) bloqueia a operacao e nada e apagado por
   inferencia. Nomes de destino nunca sao sobrescritos: a captura reserva o
   nome proprio com `O_EXCL` e a restauracao usa link duro (ambos atomicos e
   recusados com destino ocupado).
   A exclusao POR RELATION **nao e possivel hoje sem inferencia**: o schema do
   mem0 nao carimba Relation/instancia em `history` (so `memory_id`), e os
   `memory_id`s deixam de ser atributiveis quando os pontos do Qdrant sao
   apagados. Atribuicao exige registrar `memory_id -> namespace` no nascimento
   da memoria (mudanca de escrita do adaptador, corte proprio); ate la, a
   unica regra honesta e a do envelope: nunca atribuir — hoje o caminho por
   Relation responde recusa estavel (`erase_relation_history_cache`:
   `cache_rows_not_relation_attributable`) e nenhum arquivo e tocado.
3. **Caches de mundo** — caminho por instancia entregue em
   `core/db/erase_world_cache.py`: recusa `agent_instance` divergente (inclui
   colisao do `instance_slug`), symlink, inode compartilhado e payload sem
   vínculo; preserva arquivos singleton legados. A redação remove campos
   privados/epistêmicos e referências de fonte, preservando síntese pública.
   O inventário do arquivo é local e não substitui evidência de expurgo em
   produção.
4. **Indice BM25 legado** — `bm25_search.py` foi reduzido a um stub inerte
   após `rg` confirmar ausência de chamadores/importadores no clone; nenhum
   índice em memória ativo permanece para invalidar.
5. **Bloqueio de recuperacao enquanto ha reconciliacao pendente** —
   **COMPROVADO** para o circuito M1: `correction.apply` bloqueia as derivacoes
   (`core/db/derived_correction_*`) e `context.retrieve` nao entrega material
   com impacto `pending`/`retracted` (PR #127,
   `tests/test_m2_derived_corrections.py`, rodado na CI). Para as
   **derivacoes vetoriais e caches o requisito esta ABERTO e sem desenho
   possivel hoje**: nao ha linhagem fonte->vetor — `add_exchange` nao registra
   o `memory_id` devolvido pelo mem0 e nao guarda chave de idempotencia por
   origem —, entao nao ha o que bloquear POR FONTE. Proposta tecnica (nao
   implementada, depende de aprovacao): (a) registrar no nascimento
   `memory_id -> (relation, source_refs)` e negar recuperacao da memoria com
   pedido de correcao/retratacao pendente; ou (b) o bloqueio coarse do
   namespace da Relation enquanto houver pedido pendente nela. Qualquer uma
   incide sobre o leitor `get_context`, ou seja, e alteracao de controle de
   acesso: exige **aprovacao escrita do mantenedor** (AGENTS.md) antes de
   implementar.

## 5. O que permanece aberto (nao declarado aceito)

1. **Expurgo em producao** (vetores legados, memoria historica do admin,
   caches): nao executado; exige decisao registrada do mantenedor e acesso
   externo. Este corte e somente leitura.
2. **Expurgo em produção dos caches de mundo**: o caminho verificável existe,
   mas não foi executado em produção. O índice BM25 legado está aposentado;
   não há leitor ativo conhecido no repositório.
3. **Bloqueio de recuperacao das derivacoes vetoriais** durante reconciliacao
   pendente: sem linhagem fonte->vetor e com mudanca de controle de acesso;
   proposta na Secao 4, aguardando aprovacao.
4. **Migracao/reimportacao da memoria historica do admin**: segue em
   quarentena logica; nenhuma linha, vetor ou arquivo e copiado entre escopos
   (mestre, checkpoint 01/12).
5. **Decisao do runtime de cache por instancia** (`MEM0_HISTORY_DB_PER_INSTANCE`):
   a troca do arquivo ativo do mem0 nao e somente leitura — troca tambem o
   historico de mensagens lido pelo mem0 (Secao 2) e nao migra as linhas
   antigas. O opt-in esta separado e DESLIGADO por padrao (comportamento
   existente preservado); ligar em producao e decisao registrada do
   mantenedor.
6. **Opt-in de runtime**: segue decisão do mantenedor; esta entrega não altera
   `MEM0_HISTORY_DB_PER_INSTANCE` nem ativa qualquer comportamento novo.

Nenhum item acima e declarado aceito por este corte; a suite completa roda na
CI `test`. O inventario e o mapa de expurgo continuam text-free e nao
representam prova de limpeza do ambiente de producao.
