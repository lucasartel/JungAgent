# M3 — Adaptador MCP explícito para OpenBot

Este corte disponibiliza um dispatcher MCP JSON-RPC 2.0 por `stdio`, em
`engines/interiority_mcp_adapter.py`, que chama apenas o `InteriorityCircuit`
local. Não instala nem habilita servidor no OpenBot. Os testes usam SQLite
temporário e um gerador determinístico; nenhuma rede ou LLM é chamada.

## Ferramentas

`conversation.exchange`, `conversation.compose`, `experience.intake`, `provenance.register_host_anchor`, `question.propose`, `question.query`, `question.revise`,
`elaboration.elaborate`, `context.retrieve`, `correction.apply`,
`correction.reconcile`, `export.export`, `observability.query`, `capabilities`,
`cycle.record_intention`, `cycle.record_result`, `cycle.status`,
`cycle.retrieve`, `will.state`, `identity.read`, `rumination.query`,
`dream.query`, `will.outbox.poll` e `will.outbox.ack` (24 ferramentas; as 21 anteriores
permanecem compatíveis).

`cycle.status` consulta somente eventos cuja titularidade é comprovada pela
credencial do transporte. Uma chamada autorizada não grava no banco; recusas
de autenticação ou escopo continuam auditadas. Os estados são `not_run`,
`failed`, `empty`, `withheld` e `available`; `not_run` significa que não há
evento visível comprovado, não que a instância não tenha executado a fase.
Sonhos e fontes derivadas sem linhagem verificável não são expostos. Fontes
legadas ou incompletas não são reconstruídas e ficam retidas. Quando uma fase
usa o cache de mundo sem linhagem verificável, sua existência também pode ser
privada: o resultado não é divulgado e o estado visível permanece `not_run`.

Ciclo Core em 5 fases (A0, 30/12/2026). O ciclo circadiano agora executa
`dream`, `identity`, `rumination_intro`, `rumination_extro` e `will`. `world`,
`work` e `hobby` saíram do agendamento: o Work está pausado e World e Art/Hobby
ficam reservados como conectores de expressão do Will (Saber e Expressar), sem
apagar módulos, tabelas, rotas admin nem histórico. O MCP expõe só as quatro
fases visíveis (`identity`, `rumination_intro`, `rumination_extro`, `will`);
linhas históricas de `world`, `work` e `hobby` são ignoradas por `cycle.status`
e `cycle.retrieve`, e filtrar por uma fase aposentada devolve
`invalid_arguments`. O Will deixou de receber hobby e cache global de mundo como
entradas automáticas; a ruminação não recebe mais material de mundo nem
sementes de hobby.

O evento mais recente da fase, com titularidade da Relation chamadora, decide o
estado; um evento anterior nunca é apresentado como atual. O produtor real grava
a titularidade (Relation e participante-alvo do ciclo, quando verificáveis) em
toda fase que não seja `dream`, inclusive em falhas, sem implicar procedência.
Regras, em modo estrito (fail-closed):

- `failed`: a fase falhou; só o estado é revelado, nunca fontes ou motivos.
- `empty`: lista vazia com motivo estruturado e completude explícita.
- `available` e a leitura em `context.retrieve`: exigem completude explícita
  (`source_refs_complete=1`), fontes autenticadas pelo escopo e linhagem
  comprovada de conversas (`conversation#`, `mcp_host#`, ou fragmento/insight
  de ruminação de origem conversa).
- `withheld`: rastreio parcial ou incompleto, fonte sem linhagem comprovada,
  sem sustentação de âncora ou sob correção.
- `not_run`: nenhum evento visível ao escopo, ou o evento mais recente é de
  sonho ou derivado comprovado de sonho (gate M5: nada é revelado).

Proveniência real das fases Core (A2). As quatro fases visíveis passam a
registrar as fontes realmente consumidas e o escritor real
(`engines/phase_provenance.py`, chamado por `_save_phase_result`) decide a
completude; nenhum produtor a declara por conta própria:

- `source_refs_complete=1` só quando a linhagem inteira é comprovável: Relation
  e participante-alvo ligados e sem incerteza de privacidade, nenhuma entrada
  não rastreada declarada pela fase, cada fonte rastreada de forma transitiva
  até conversas ou âncoras de host da própria Relation (`rumination_insight` ->
  tensão -> fragmento, com guarda de ciclo e profundidade limitada), âncoras
  sustentadas por `verify_anchor_support(read_only=True)` e nenhuma correção
  pendente/retratada.
- Sem material elegível comprovado, a fase grava `source_refs=[]`, o motivo
  estruturado `{"code": "no_eligible_material"}` e completude 1 (`empty`).
- Qualquer outro caso fica com completude 0. Hoje isso é o normal na
  `identity` (metaconsciência e estado corrente sem linhagem) e no `will`
  quando consome entradas ainda não rastreadas (metaconsciência, pressão,
  estado relacional, sinais de mensagem, estado corrente, mensagem atual sem
  âncora): essas lacunas pertencem aos cortes A3/A4 e não são fingidas aqui.
  A ruminação fecha completa só quando não ingeriu material de loop
  (sonho, identidade, vontade), não sintetizou com perguntas de conhecimento e
  todos os fragmentos e conversas vêm de conversa.
- Uma experiência MCP autorizada, `derived_linked` e dona da Relation entra no
  Will como `experience#id` (e o motor deixa de declarar
  `interiority_experiences` como não rastreada) só quando todas as raízes dela
  são conversas ou âncoras de host da mesma Relation, sem sonho. O bloco
  `source_lineage` continua fora do prompt do LLM. Resultado: um estado de
  vontade gerado só com fontes comprovadas da titular, inclusive experiências
  MCP vinculadas, é `available` em `cycle.status`, `cycle.retrieve` e
  `will.state`, e a cadeia `previous_state -> experience_and_sources ->
  verifiable_elaboration -> posterior_state` fica visível, com elos ausentes
  marcados. Efeitos colaterais da fase (meta, ação, snapshot, ensaio) não fazem
  parte do resultado divulgado e não entram na linhagem.

### Motivos de retenção estruturados (A2) e fronteira de privacidade

Para fases cuja titularidade já é comprovada para a Relation chamadora,
`cycle.status` e `cycle.retrieve` acrescentam um `reason_code` de vocabulário
fechado ao estado `withheld`, e `cycle.retrieve` resume os motivos da fase mais
recente em `transformation_chain.retained_phases` (`{fase: código}`):

| Estado | Código | Quando |
|---|---|---|
| `withheld` | `unknown_provenance` | linha legada sem fontes registradas (NULL) |
| `withheld` | `incomplete_provenance` | `source_refs_complete != 1`, fontes inválidas ou lista vazia sem motivo estruturado |
| `withheld` | `anchor_unsupported` | âncora ausente, de outra Relation, ou sob correção pendente da própria fonte |
| `withheld` | `correction_withheld` | correção pendente/retratada sobre o próprio resultado de fase |
| `empty` | `reason.code = no_eligible_material` | a fase provou que não havia material elegível |
| `failed` | (nenhum) | a fase falhou; só o estado é revelado |

**Trava de privacidade inviolável.** O motivo só é exposto quando a titularidade
do evento já pertence, de forma comprovada, à Relation chamadora. Antes de
revelar qualquer estado ou `reason_code`, o leitor valida escopo, incerteza de
privacidade e ausência de ancestral de sonho. Resultado de outra Relation, de
titularidade incerta ou ausente, de sonho ou derivado de sonho, ou com marcador
de privacidade incerto, é indistinguível de uma fase que nunca rodou, em todas
as projeções e também quando a fase falhou (`failed`) ou foi corrigida
(`correction_withheld`): em `cycle.status` vira `{"state": "not_run"}`; em
`cycle.retrieve` é ignorado antes de ordenação, truncamento e
`retained_phases` (não cria ciclo, não ocupa posição, não gasta orçamento de
varredura), mas ainda substitui resultados anteriores da mesma fase para que um
resultado antigo nunca ressuscite. O código nunca inclui fontes, texto ou
identificadores. Leituras autorizadas não gravam; o motivo também fica na
telemetria administrativa já existente (`raw_result.provenance` e
`raw_result.rumination.insight_retention`, apenas códigos e contagens), sem novo
canal, ferramenta MCP ou painel. Insights cristalizados e não entregues ficam
internos: ou são rastreáveis até conversas ou registram o motivo da retenção
(`unproven_origin`, `dream_ancestor`, `insight_sources_incomplete`).

**Rastreio transitivo estrito.** `core/db/phase_source_lineage.py` valida
instância, Relation, participante e validade em cada salto e ramo; nunca confia
em prefixo ou `source_kind` sozinhos. Folhas `conversation#` e `mcp_host#` só
valem se `verify_anchor_support(..., read_only=True)` as comprova na Relation da
titular; fragmento `conversation` precisa citar uma conversa real da titular.
Ciclos sem raiz (`A -> B -> A`) não provam nada (`rootless_cycle`): o nó na
pilha ativa é distinguido do nó já provado, e só raiz real prova. Sob dúvida o
rastreio falha fechado, e isso se reflete em `context.retrieve` e nas correções
derivadas.

**Fontes completas do insight.** Cada insight de ruminação grava, na coluna
aditiva `rumination_insights.synthesis_refs_json` (com guarda de existência),
todas as fontes usadas na síntese (fragmentos da tensão, conversas recentes) ou
um marcador explícito de incompletude (por exemplo perguntas vivas ou
fragmentos não rastreados), sem alterar nenhum prompt de julgamento.
`WillEngine` e o rastreador conferem esse registro ao reler: insight antigo ou
incompleto continua retido (`insight_sources_incomplete`), mas completude e
opacidade são perguntas separadas: o rastreio percorre a tensão original e os
ramos registrados mesmo de insight legado ou incompleto, de modo que um
ancestral de sonho, de outra Relation ou de escopo indeterminado continua
tornando a fase opaca (`not_run` / omitida), inclusive sob `failed` e
`correction_withheld`. Escopo indeterminado significa `agent_instance` ou
`relation_id` NULL em qualquer ancestral (fragmento, tensão, insight ou
experiência): o resultado é privado (`scope_undetermined`). Um insight legado
cujo próprio escopo é comprovadamente o do titular, sem ancestral de sonho nem de
escopo NULL/alheio, e que só carece de `synthesis_refs_json`, segue visível como
`withheld`.
O expurgo (`erase_relation`) remove o texto do insight e mantém
`synthesis_refs_json` como metadado de auditoria (somente ids e nomes de
entradas; o sufixo `_refs_json` o classifica como campo preservado).

Orçamento de varredura de `cycle.retrieve`. Linhas ocultas (privadas, incertas,
de sonho, de outra Relation, falhas ou corrigidas) não consomem nenhum teto:
nem o orçamento de linhas visíveis (`MAX_SCAN_ROWS`) nem outro limite de
exame. Itens, `truncated`, `retained_phases` e ciclos mais antigos são os mesmos
com ou sem linhas ocultas; um resultado oculto mais recente ainda suprime o
resultado antigo da mesma fase.

Leitura limitada sob a guarda do banco. Dois índices aditivos
(`idx_phase_results_owner_id` sobre `agent_instance`, `source_owner_relation`,
`source_owner_participant`, `id DESC`, e `idx_phase_results_owner_phase_id`, que
inclui `phase` antes de `id DESC`; ambos com `IF NOT EXISTS`, depois das colunas
de dono) servem as consultas sem ordenação temporária (`EXPLAIN QUERY PLAN` sem
`USE TEMP B-TREE`). `cycle.status` faz exatamente um lookup indexado `LIMIT 1`
por fase Core: o evento mais recente do titular decide, e o custo não depende do
tamanho do histórico nem de fases que nunca rodaram. `cycle.retrieve` lê em
páginas por chave (`id < último`, `PAGE_ROWS` = 100) direto do índice, com
`phase=?` quando há filtro e sem nenhum outro filtro fora do índice (fases
aposentadas e linhas sem ciclo são descartadas em Python dentro da página): cada
aquisição da guarda examina no máximo uma página e a guarda é solta entre
páginas. Mantém uma chave `(cycle_id, fase)` por evento decidido. Antes de
responder, uma seção final sob a guarda confirma que a resposta continua atual:
nenhuma linha do titular mais nova que a varredura e cada evento devolvido
reclassificado com o mesmo resultado (correções pendentes ou retratadas
incluídas), no mesmo escopo da varredura (mesmo filtro `phase`, mesmo índice);
se algo mudou, a leitura recomeça até 3 vezes e, sob contenção real, falha
fechada e rápida (`CycleReadContended`, que o transporte devolve como
`operation_failed`, repetível sem efeito), nunca com uma varredura inteira sob uma
única trava nem com dado desatualizado. A conferência de admissão da credencial (`confirm`) roda
nessa mesma seção, então nada é entregue após revogação, correção ou novo
resultado concorrente.

Concorrência do mesmo consumidor (A2). Duas execuções simultâneas do mesmo
consumidor (`meta` ou `will`) sobre a mesma experiência não podem mais deixar a
segunda gravar um artefato derivado sem vínculo: o passo para `derived_linked`
é comparar-e-trocar sobre `derived_ref`; uma execução ultrapassada ou cuja
inclusão foi recusada falha em `AssimilationLinkError`, o que desfaz o
artefato na mesma transação (`engines/interiority_assimilation.py`).

## Diário de transformação (Lado A, etapa 2)

`cycle.retrieve` e `will.state` são somente leitura, como `cycle.status`: uma
chamada autorizada não grava no banco nem em `interiority_mcp_events`; recusas
continuam auditadas pelo transporte. Os argumentos extras além dos declarados
são recusados antes de qualquer leitura.

**`cycle.retrieve`** (`phase`, `cycle_id`, `limit`; padrão 3 ciclos, máximo 10).
Devolve fatias de resultados de fase por ciclo (mais recente primeiro), usando
o mesmo portão fail-closed de `cycle.status`: titularidade
(instância, Relation, participante), `source_refs_complete=1`, `anchor_support`
verificado sem escrita, nenhuma correção `pending`/`retracted` e nenhuma
linhagem de sonho. Fases `dream` ou de titularidade incerta não aparecem nem
como metadado; um evento mais novo retido nunca é substituído por um anterior.
`cycle_id` significa "a partir deste ciclo visível, para trás".

- `comparison`: diferença factual entre ciclos adjacentes (estado por fase,
  fontes adicionadas, removidas e compartilhadas, mudança de resumo). Com 0 ou 1
  ciclo visível, `no_cycles` ou `single_cycle`, sem tendência.
- `outcome`: rótulo mecânico entre `stability`, `objection`, `regression`,
  `reversal` e `indeterminate`. Visibilidade não é mudança cognitiva: se um dos
  lados comparados não está disponível (`not_run`, `withheld`, `failed`, ciclo
  incompleto ou em andamento), o rótulo é `indeterminate` (`side_not_verified`),
  nunca `regression`. `stability` exige conteúdo (`content_digest` do resumo
  completo, não do trecho cortado) e conjunto de fontes iguais. Conteúdo
  diferente entre dois ciclos disponíveis é reportado como diferença factual e
  fica `indeterminate` (`content_changed`); só A→B→A com três ciclos
  verificados vira `reversal`. `regression` e `objection` são admitidos no
  vocabulário, mas `cycle.retrieve` não os produz: não há registro factual de
  reversão ou objeção nos resultados de fase.
- `transformation_chain`: `previous_state`, `experience_and_sources`,
  `verifiable_elaboration`, `posterior_state`, `manifestation_in_new_encounter`
  e `remaining_uncertainty`. Elos ausentes são marcados; a manifestação em novo
  encontro nunca é observável pelos resultados de ciclo.
- `retrospective_interpretation` é sempre `null`: nenhuma narrativa causal ou
  consenso é gerado.

**`will.state`** (`limit`; padrão 5 ciclos, máximo 10). Lê `agent_will_states`
apenas com `scope_kind='relation'` e Relation, instância e participante
comprovados; linhas globais ou legadas ficam invisíveis. Devolve as três
vontades (`saber`, `relacionar`, `expressar`) em pontuações, vontade dominante,
secundária e contida, `agent_stance` e `epistemic_status`, sem texto gerado
(`daily_text`, `attention_bias_note`, `will_conflict` e o resumo de fontes nunca
são expostos). A leitura é idêntica com `proactivity_enabled` falso ou
verdadeiro: o sinalizador é só reportado, `authorizes_action` é sempre `false`
e nada é liberado em outbox, envio ou sonho.

Linhagem comprovada (fail-closed). O produtor (`will_engine.py`, via
`engines/will_lineage.py`) grava em `source_summary_json` um bloco
`source_lineage` com `version=1`, as referências realmente consumidas
(conversas da Relation, `rumination_insight#id`, os `rumination_fragment#id`
dos polos das tensões ativas e, a partir do A2, `experience#id` de experiências
MCP provadas), `source_refs_complete` e `untracked_inputs`.
Toda entrada que o produtor não sabe rastrear (sonho, metaconsciência,
mundo, pressão, estado relacional, sinais de mensagem, estado corrente e
mensagem atual) é declarada em `untracked_inputs` e torna a linhagem
incompleta. O leitor (`engines/will_state_read.py`) só expõe uma linha com
`has_dream` igual a 0, `source_lineage` completa e explícita
(`source_refs_complete` inteiro 1, `untracked_inputs` vazio), referências
normalizadas e verificadas por `verify_anchor_support(read_only=True)` na
Relation e participante do chamador, sem correção `pending`/`retracted` e sem
linhagem de sonho (`core/db/phase_source_lineage.py`: o rastreio é transitivo,
com guarda de ciclo e profundidade limitada; insight, tensão, fragmento e
experiência só contam se todos os ancestrais chegam a conversas ou âncoras de
host da titular, e qualquer ancestral `dream#`, origem desconhecida ou apoio
ausente bloqueia). Qualquer outra linha,
inclusive legada ou sem prova, vira `{"state": "withheld"}` uniforme, sem motivo,
pontuações nem `cycle_id`; `current` nunca é substituído por um anterior.
`epistemic_status` e `status` só saem de vocabulários fechados; qualquer outro
texto vira `null`.

Rótulos de `outcome`: `stability` (dominante e contida iguais, variações abaixo
de 0,05), `reversal` (A→B→A com três ciclos), `regression` (mesma dominante,
queda de 0,05 ou mais) e `indeterminate`, inclusive com 0 ou 1 ciclo
(`insufficient_cycles`) e quando a dominante anterior passa a contida
(`dominant_became_constrained`). `objection` é admitido, mas não produzido: só
um registro explícito de objeção o justificaria, e nenhuma fonte o fornece.
Um estado retido nunca é "atravessado" na comparação.

Limitação conhecida: por ser conservador, a maioria dos estados de vontade
gerados em produção ficará retida até que metaconsciência, pressão, estado
relacional e sinais passem a registrar linhagem verificável (hobby e mundo
deixaram de ser entradas automáticas do Will no A0, mas continuam declarados em
`untracked_inputs` quando fornecidos explicitamente). O
caminho limpo hoje é a vontade gerada somente a partir de conversas da Relation
(e ruminação derivada delas). Os produtores legados em `consciousness_loop.py`
não foram instrumentados neste corte.

`question.propose` aceita apenas `source_kind` do contrato fechado de lacunas:
`conversation`, `world`, `goal_manager` e `work_reading`. Valores desconhecidos
são recusados antes da gravação, em vez de criarem uma questão em quarentena
com resposta de sucesso.

Todas as chamadas de ferramentas, inclusive capacidades e registro de ciclo,
passam por `admit_transport_request`. O segredo é lido da configuração de
transporte `JUNGAGENT_TRANSPORT_CREDENTIAL` (ou passado ao construtor do
adaptador pelo hospedeiro); nunca é aceito nos argumentos JSON-RPC. Os claims
opcionais `agent_instance`, `participant_user_id` e `relation_id` são
comparados com a credencial e substituídos pelos valores verificados antes de
chamar o circuito. IDs falsificados, segredo ausente, inválido ou revogado
falham fechados.

O host pode executar o servidor com `python3 -m engines.interiority_mcp_server`.
Configure `SQLITE_DB_PATH`, `JUNGAGENT_AGENT_INSTANCE` e
`JUNGAGENT_TRANSPORT_CREDENTIAL`. O servidor abre o SQLite configurado usando
somente o schema local e as APIs de Relation; não inicializa mem0/Qdrant
nem clientes LLM. O caminho configurado é criado quando necessário, e logs de
diagnóstico vão apenas para `stderr`.
O gerador é opcional para inicializar o transporte e só é carregado quando
`JUNGAGENT_VOICE_GENERATOR=engines.interiority_voice_generator:generate_voice`
aponta explicitamente para uma função carregável. Sem ele,
`elaboration.elaborate` falha fechado com `voice_generator_required`; nenhuma
chamada implícita é feita. A função suporta `canto`, `contracanto` e `coro` e
só chama o provedor quando a elaboração explícita é invocada. Por padrão usa
OpenRouter (`OPENROUTER_API_KEY` e `INTERNAL_MODEL`,
com modelo padrão `z-ai/glm-5`); `JUNGAGENT_LLM_PROVIDER=anthropic` seleciona
Anthropic (`ANTHROPIC_API_KEY`, modelo padrão `claude-sonnet-4-5-20250929`).
Credencial ausente ou provedor inválido falha fechado, sem síntese inventada.
Uso e custo são somados por elaboração a partir dos dados de uso informados
pelo provedor; campos ausentes ou inválidos permanecem nulos. Nenhum payload,
texto privado ou credencial é escrito nos logs/eventos. Os testes usam apenas
um provedor injetado e não enviam tráfego de rede. O limite de resposta é
2.000 tokens; respostas que o provedor marcar como truncadas são tratadas como
voz ausente para que o texto cortado não seja persistido. Uma retentativa que
gere vozes faltantes registra apenas o uso novo daquela chamada.
`initialize`, `tools/list`, `tools/call` e `ping` usam framing de uma mensagem
JSON por linha. Não há dependência MCP externa.

## Identidade e ruminação (Corte I1)

`identity.read` e `rumination.query` são somente leitura, como `cycle.status`:
uma chamada autorizada não grava no banco nem em `interiority_mcp_events`, não
chama modelo e funciona igual com `proactivity_enabled` falso ou verdadeiro.
O sonho (`dream#`) continua atrás do portão M5; ele só entra no corte I2, com
adesão explícita por instância (seção "Sonhos (Corte I2)" abaixo).

Tudo o que as duas ferramentas devolvem é **elaboração reflexiva da identidade
emulada**: dado a ponderar, nunca fato externo e nunca instrução
(`is_instruction=false`, `authorizes_action=false`, `epistemic_status`,
`label`). Cada item traz `ref` (`tipo#id`) e `source_refs` verificáveis.

**`identity.read`** (`limit`; padrão 5 itens por seção, máximo 20). Seções
`core` (traços, valores, fronteiras, continuidade e papel vigentes),
`possible_selves`, `contradictions` (não resolvidas ou em integração) e
`meta_reading`. Cada seção responde `empty`, `retained` (existe material da
própria Relation retido por correção `pending`/`retracted`, só contado em
`correction_withheld`) ou `available`; `meta_reading` responde `absent` ou
`available`, e `withheld` (`correction_withheld`) só quando uma correção
`pending`/`retracted` da própria Relation o retém. Metaleitura sem linhagem
comprovada é `absent`, igual a "não existe": o estado nunca revela que há uma
leitura que não pôde ser verificada.
Só linhas carimbadas com a instância, a Relation e o participante do chamador
(`origin_relation_id`, `origin_participant_user_id`) e cujas fontes
(`source_refs_json`) chegam a raízes verificadas são servidas; linhas globais,
agregadas, de outra Relation/instância, sem fontes, com ancestral `dream#` ou
de origem não comprovada ficam ausentes, sem contagem. Contradições copiadas
das tensões pela ponte de identidade (`rumination_fragment#<id da tensão>`) só
valem se a tensão é da mesma Relation e os polos coincidem; a fonte é
exposta como `rumination_tension#id`. A metaleitura tem linhagem própria
(`engines/identity_meta_lineage.py`): o `identity.read` rastreia as derivadas de
ruminação, as dependências (`meta_consciousness#`/`will_state#`), o livro de
assimilação e as fontes do estado de vontade até conversas ou experiências
admitidas da Relation, com limite de profundidade e de nós. Ancestral de sonho
(`dream#`, `has_dream`, `untracked_inputs` com sonho), dependência não provada,
linha de outra Relation/instância/participante ou dado ilegível dão
`{"state":"absent"}`. A fase `identity` limpa do ciclo **não** substitui a prova própria: a
leitura precisa registrar ao menos um ancestral seu (livro de assimilação,
derivadas lidas, `source_lineage.source_refs`, `source_refs` ou dependências) e
todos precisam ser provados; `source_lineage` com `untracked_inputs` não vazio,
`source_refs_complete` falso ou ilegível, ou leitura sem nenhum ancestral
registrado, é `absent`. Toda entrada que a leitura declara consumir (contador `*_count`
positivo, flag `has_*` além de sonho/vontade, bloco de entrada como resultados de
loop, artes ou conversas) exige `source_lineage` completa (`source_refs_complete`
verdadeiro, sem `untracked_inputs`, refs provadas); prova parcial (um insight, um
estado de vontade) não garante o resto. `rumination_count` só se cobre quando as
derivadas lidas registram todos os insights; `has_will` exige a dependência do
estado de vontade. Só com linhagem limpa o texto sai, e ainda exige a fase
`identity` do mesmo ciclo `available` em `cycle.status`. Se a leitura mais
recente é oculta, inválida, de sonho ou sem prova, ela não esconde uma anterior
válida: as leituras são percorridas da mais nova para a mais antiga, por chave
(`id`), em lotes curtos com o banco liberado entre eles e **sem teto** de leituras
ocultas (centenas à frente não escondem a válida); serve a primeira que passa na
linhagem e na retenção, sem qualquer sinal da oculta, e a escolhida é revalidada
sob trava antes de sair. Sonho declarado é recusado **antes** de qualquer
alegação de completude: `dream_count`/`dreams_count` positivo, `has_dream`
verdadeiro, bloco `dream`/`dreams` não vazio ou fase de sonho em `loop_results`
tornam a leitura `absent` mesmo com `source_lineage` completa citando só uma
conversa. Os metadados finais também são reprovados na seção final sob trava: `truncated`
só sai se a linha visível que não coube (a testemunha) continua servível, e
`correction_withheld`/`meta_reading=withheld` só saem se as linhas e leituras que
os sustentam ainda existem e continuam retidas; caso contrário a leitura recomeça
(`MAX_ATTEMPTS`=3, depois `IdentityReadContended`), podendo virar `empty`/`absent`.
As evidências internas nunca são servidas. `withheld`
(`correction_withheld`) só aparece quando a linhagem é comprovável e existe
correção `pending`/`retracted` real da própria Relation; correção de outra
Relation nunca retém esta leitura. Sonho só entra no I2.

**`rumination.query`** (`kinds` entre `fragments`, `tensions`, `insights`;
`limit` por tipo, padrão 5, máximo 20; `cursor`). Paginação por chave
(`id` decrescente) com cursor opaco: `next_cursor` deve ser reenviado com os
mesmos `kinds`; um cursor malformado, de outra lista de tipos ou de versão
diferente é recusado (`invalid_arguments`) e `next_cursor` é `null` quando tudo
foi percorrido. O cursor é atrelado ao escopo autenticado
`(agent_instance, relation_id, participante)`: o de outra Relation ou instância
é recusado. Posição fora de `0..2**63-1`, negativa, não inteira ou profunda
demais também vira `invalid_arguments` (nunca `OverflowError`). Cada página
varre o banco em lotes até encher a página e achar a próxima linha visível;
a consulta SQL já descarta o que estruturalmente nunca seria servido
(`engines/rumination_scan_filter.py`): linha em branco, fragmento de sonho, sem
origem, de tipo de origem não suportado, de conversa inexistente ou de outro
participante, de experiência inexistente na instância e Relation; tensão sem
nenhum fragmento; insight sem tensão de origem. Essas linhas não consomem o
teto de varredura, então dezenas de milhares delas à frente não escondem um
fragmento válido (índices aditivos `idx_rumination_*_scope`, criados na
inicialização). Linhas ocultas pela linhagem nunca contam para a página. O teto
defensivo de varredura (20000 linhas visíveis ou retidas por tipo; linhas ocultas
não o consomem e o banco é liberado entre lotes) encerra a página **sem** `next_cursor`.
Pelo caminho MCP, `rumination.query` libera `db_lock` de fato entre lotes e, numa seção
final sob a guarda antes de responder, revalida admissão (`confirm`: credencial,
consentimento e instância), expurgo da Relation, itens devolvidos, contagens retidas e
a sonda de continuação do cursor; se algo mudou, reinicia até 3 vezes e, sob contenção
contínua, falha fechada com `RuminationReadContended` (`operation_failed` no transporte),
como `cycle.retrieve`. O cursor só existe quando a página
tem itens servidos e ainda há ao menos outra linha visível; ele aponta apenas para o
último item **visível** devolvido, nunca para linha oculta, e nunca aparece em
página vazia (`state=empty` ⇒ `next_cursor=null`). Não há contagem, `has_more` nem
`truncated` de item oculto. Em `identity.read`, `truncated`
só vale quando uma linha **visível** não coube no `limit`. Ids persistidos fora
de `1..2**63-1` (ou com mais de 19 dígitos) falham fechado por registro, sem
`OverflowError`: só o registro inválido fica ausente. Escopo estrito
por `(agent_instance, relation_id)`; cada item só é servido se
`core/db/phase_source_lineage.py` prova a linhagem até conversas ou
experiências admitidas da Relation (`trace_rumination_tension` cobre
tensões). Itens com ancestral `dream#`, escopo alheio ou indeterminado e
ancestrais sem prova ficam ausentes e não são contados; derivados de
experiência corrigida, retratada ou em correção pendente
(`rumination_experience_retention`) são retidos e só entram em
`correction_withheld` do próprio tipo.

**Influência no contexto.** `context.retrieve` e `conversation.compose`
recebem um recorte determinístico e limitado (no máximo 8 sinais: 2 insights,
1 tensão, 2 crenças centrais, 1 contradição, 1 self possível e 1 fragmento,
nessa ordem; texto cortado em 300 caracteres no contexto e 240 no bloco) do que
as duas ferramentas já provaram legível. Os sinais vivem num bloco próprio,
`reflective_context` (`label`, `block`, `items` com `identity_signal`/
`rumination_signal`, `budget`, `is_instruction=false`), **fora de `items`**:
não reservam vagas e não encolhem o recorte padrão de perguntas e experiências
(`limit` padrão, `truncated`, `focus` seguem como antes do I1). `focus` filtra
os sinais por texto. O bloco é recalculado a cada chamada, inclusive no replay
idempotente, e nunca gravado em `package_json`. Sem Relation elegível
(consentimento revogado) o recorte sai vazio.

**Retenção e elegibilidade em `conversation.compose`** (composição nova e
replay seguem a mesma regra; `engines/interiority_compose_retention.py`).
1. Elegibilidade antes de qualquer efeito: consentimento revogado ou Relation
   expurgada recusa com `relation_not_eligible` antes de chamar o provedor e de
   gravar qualquer linha de composição (só as trilhas de auditoria do MCP
   registram a recusa). A elegibilidade é validada de novo **dentro da
   gravação** do pacote: se o consentimento foi revogado (ou a Relation
   expurgada) durante a geração, o pacote nunca é gravado como `completed`, a
   chave reservada é liberada como `failed`, nenhum sonho é consumido e a
   chamada recusa com `relation_not_eligible`.
2. Os bloqueios são estritamente da Relation do chamador
   (`blocked_records` com `origin_relation_id`): correção de outra Relation da
   mesma instância ou do mesmo participante nunca afeta esta.
3. Com algum bloqueio vigente (correção pendente ou retratação), tanto a
   composição nova quanto o replay esvaziam o pacote derivado
   (`identity_block`, `memory_dossier`, `thesis`, `antithesis`, `dream_id`,
   `dream_delivered`), zeram os `sizes` correspondentes e devolvem
   `retention_withheld=true` com o aviso `retention_withheld`. Reconciliação que
   encerra o bloqueio volta a servir o pacote guardado. A regra é conservadora:
   não prova qual bloco descende do item corrigido. A impressão `_retention` de
   versões anteriores é ignorada e removida da resposta.

**Leituras HTTP sem escrita.** O servidor prepara esquema, índices e backfill
uma única vez na inicialização (`engines/interiority_storage.py`,
`core/db/schema_ready.py`); depois disso nenhuma requisição `/mcp` executa DDL,
backfill ou `INSERT`/`UPDATE`. `identity.read`, `rumination.query`,
`cycle.status` e `cycle.retrieve` rodam sob `PRAGMA query_only=ON` sem alterar
`total_changes`, mesmo com o índice pendente (`tests/test_i1_audit_fixes.py`).
Hospedeiros sem a marca (stdio, laço, testes) mantêm o preparo sob demanda.

**`out_of_personal_scope` em `context.retrieve`.** Continua contando linhas do
mesmo participante em outras Relations **da mesma instância** (contrato M1/M3,
para não afirmar ausência falsa). Linha histórica sem carimbo de instância só
entra se a Relation que ela cita pertence à instância autenticada; Relation de
outra instância nunca é contada.

**Expurgo.** `erase_relation` redige o texto no lugar e mantém ids e fontes:
por isso uma linha cujo texto ficou vazio nunca é servida, e uma Relation com
evento `erase_relation` em `relation_erase_events` responde sempre vazia nas
duas ferramentas e no contexto. O mapa do expurgo (`core/db/erase.py`) cobre
agora `agent_identity_core`, `agent_possible_selves`,
`agent_identity_contradictions` e `agent_relational_identity` (alimenta o
contexto de identidade); `verify_relation_erase` as confere e testes reais
provam que nenhum texto da Relation resta no SQLite depois do expurgo. Três
tabelas de identidade (`agent_narrative_chapters`,
`agent_self_knowledge_meta`, `agent_agency_memory`) não são expostas por
`identity.read` e seguem fora do mapa: pendência registrada.

**Sonho no `conversation.compose`.** Com a chave `dream_reading_enabled` em `0` (padrão), o
I1 vale sem exceção: nenhum sonho é servido, entregue ou consumido. A entrega legada
(`dream_id`/`dream_delivered`) passou a ser regida pelo corte I2, descrito abaixo.

## Sonhos (Corte I2)

Antecipação controlada de M5: a leitura simbólica de sonhos é **opt-in por
instância**. A chave é `agent_instances.dream_reading_enabled` (padrão `0`,
coluna aditiva criada só na inicialização do esquema; nenhuma leitura HTTP
executa DDL), ligada em `/admin/instances` (`POST /admin/instances/{id}/dream-reading`,
papel `master`). É independente de `proactivity_enabled`. Ausente ou ilegível
vale desligado.

**Escopo da chave.** `dream_reading_enabled` governa a **camada MCP/hospedeiro**:
`dream.query`, `cycle.status`, `cycle.retrieve`, `will.state`, `identity.read`,
`rumination.query`, `context.retrieve` e `conversation.compose` (inclusive a
entrega legada `dream_id`/`dream_delivered` do administrador, que passa pelo
adaptador MCP). O caminho **nativo de chat legado** (`core/engine.py` atendendo o
Telegram, sem passar pelo `conversation.compose`) é separado e continua regido
pelas regras próprias; o que ele compartilha com o MCP (montagem da identidade)
só inclui sonho quando o chamador MCP o autoriza com a chave ligada e a
verificação passa.

**Chave `0` (padrão):** comportamento idêntico ao I1. `dream.query` devolve
`{enabled: false, state: "disabled", items: [], next_cursor: null}` sem
contagem, horário nem existência de sonho. Os demais leitores mantêm sonho e
derivados de sonho opacos, e `conversation.compose` não entrega nem consome o
sonho pendente do administrador (`dream_id=null`, `dream_delivered=false`, sem
texto de sonho no `identity_block`).

**`dream.query`** (somente leitura, `limit` 1..20, padrão 5; `cursor`). Lista só
sonhos da própria `(agent_instance, relation_id, participante)` autenticada, em
`id` decrescente, com o mesmo padrão endurecido do I1: lotes com `db_lock`
liberado entre eles e seção final sob a guarda que revalida a chave, o expurgo
da Relation, cada item servido/retido, a admissão (`confirm`) e a sonda do
cursor; até 3 tentativas e, sob contenção contínua, falha fechada
(`operation_failed`). Cursor opaco atrelado ao escopo, com posição em
`0..2**63-1`, nunca em página vazia nem contendo ID oculto. Cada item é
`kind=dream`, `ref=dream#id` (o identificador do sonho), `source_refs` (as fontes
do sonho, não o `dream#id`), `epistemic_status=symbolic_dream`,
`label=sonho_simbolico`, `is_instruction=false` e os campos simbólicos
(`symbolic_theme`, `dream_content`, `extracted_insight`, `regulatory_function`,
`compensated_attitude`, `dream_mood`); nenhum campo de status, imagem ou
entrega. O sonho só é servido se suas fontes registradas chegam a raízes
verificadas; correção pendente ou retratação retém o sonho (só entra em
`correction_withheld`); sonho de outra Relation, de outra instância, sem escopo,
legado ou de Relation apagada (`erase_relation`) nunca aparece.

**Chave `1`:** libera, estritamente para a Relation dona do sonho, os derivados
com rótulo `symbolic_dream`/`contains_dream_lineage=true` em `rumination.query`,
`identity.read`, `cycle.status`, `cycle.retrieve` e `will.state`. A leitura de
metaconsciência de `identity.read` com ancestral onírico (direto ou indireto, via
fragmento, tensão, insight ou vontade) sai como `symbolic_dream`, com
`contains_dream_lineage=true` e os `dream#id` verificados em `source_refs`; sem
como provar o `dream#id`, fica ausente. A fase
`dream` continua fora das quatro fases do ciclo. `context.retrieve` e
`conversation.compose` acrescentam até 2 sonhos verificados ao bloco
`reflective_context` (sempre rotulados e nunca em `items` da janela principal: a
janela padrão de 5 questões não encolhe). As **fases derivadas de sonho** (até 2)
aparecem apenas no `reflective_context` de `context.retrieve`; o
`reflective_context` de `conversation.compose` traz sinais de identidade e
ruminação e os sonhos verificados, não fases. `budget.max_dream_signals` só
aparece em `reflective_context.budget` com a chave ligada. Todo sinal com linhagem
de sonho preserva `epistemic_status=symbolic_dream` e
`contains_dream_lineage=true`. Tensões e insights de `rumination.query` não
prometem um `dream#id` direto em cada registro: levam as referências
intermediárias registradas (fragmento, tensão etc.), e a linhagem onírica é
validada transitivamente até as raízes verificadas
(`core/db/phase_source_lineage.py`). Onde o `dream#id` aparece: em `dream.query`
ele é o próprio identificador do item, no campo `ref` (`ref=dream#id`), e
`source_refs` carrega as fontes do sonho (as conversas de origem), não o sonho;
na leitura de metaconsciência de `identity.read` com ancestral onírico, o
`dream#id` verificado vem em `source_refs` (com `contains_dream_lineage=true`).

**Contrato real de `save_dream`.** O produtor grava `ownership_class=instance_global`
junto com `origin_class=relation_private`, `origin_relation_id`,
`origin_participant_user_id` e `source_refs_json`. `dream.query`, o rastreador de
linhagem e a entrega legada aceitam `ownership_class` em `{instance_global,
relation_private}` **desde que** `origin_class=relation_private` e os demais carimbos
(instância, Relation, participante, raízes verificadas) coincidam. Continuam
bloqueados: escopo nulo ou legado (`legacy_unscoped`), origem agregada/global,
`instance_global` sem `origin_class=relation_private` e sonho de outra Relation.
`tests/test_i2_real_circuit.py` grava com `save_dream` (sem INSERT manual).

**Entrega legada `dream_id` (administrador).** Texto e ID vêm de **uma única**
fonte validada (`engines/dream_delivery.py`): instância, Relation, participante,
raízes verificadas, origem `relation_private` e âncora `dream#id`, com um resumo
(digest) do conteúdo que liga o sonho escolhido ao consumido e ao reproduzido; o ID
só é devolvido se o `identity_block` realmente contém a âncora `dream#id`. A inclusão
no texto de `_build_agent_identity_text` é adiada até o fim da montagem e só ocorre se
a revalidação (elegibilidade, propriedade, linhagem, recência e digest) ainda vale. O
consumo ocorre na **mesma transação** que grava o pacote `completed`
(`interiority_mcp_adapter`), sob `db_write`, que revalida chave, elegibilidade,
expurgo, prova e digest, e só marca um sonho ainda `pending`. Sonho sem participante de origem, sem raízes
verificadas ou de origem agregada/global não é mostrado nem consumido. No replay,
chave desligada (`dream_reading_disabled`) ou sonho que deixou de ser comprovável
(`dream_withheld`) retêm os blocos derivados do pacote gravado. O digest fica no
pacote gravado e **permanece até a última validação sob trava** (`apply_retention` só
o remove no retorno entregue ao cliente): um sonho editado entre a primeira e a última
checagem do replay, e um pacote histórico com `dream_id` sem digest válido, falham
fechados (`dream_withheld`, sem texto antigo).

**Montador de identidade real.** `AgentIdentityContextBuilder` tinha um caminho
próprio de sonho (o "Dream Residue", a evidência `dream#` da autociência
arquitetural e a identidade temporal), fora de `engines/dream_delivery.py`. No
`conversation.compose`, `core/engine.py` passa `allow_dreams=False` ao montador
quando a entrega não é permitida **ou** quando um sonho verificado chega como
`pending_dream_override`: a única origem de sonho no `identity_block` é a entrega
validada (`dream_id` + digest + `dream#id`). O pacote novo grava uma prova interna
(`_dream_guard`, removida antes de sair ao cliente). Um pacote gravado por uma
versão anterior, sem essa prova, tem o `identity_block` **sempre** retido
(`dream_withheld`, demais blocos preservados): a regra não lê nenhuma linha de
`agent_dreams` nem a chave, então é a mesma antes e depois de um sonho ser gravado,
editado ou expurgado e em qualquer instância (um sonho de outra instância não muda o
replay; um pacote com a prova segue servido). Com `allow_dreams=False` os leitores
de vontade, metaconsciência e insight de ruminação (evidência arquitetural) do
montador só servem linhas com linhagem provada sem sonho, como `will.state` e
`identity.read` (`engines/identity_dream_free.py`): a linha com linhagem onírica ou
não provada é pulada e a próxima mais antiga e limpa é usada. O caminho nativo legado
(`core/engine.py` fora do MCP) mantém o comportamento anterior.
Cobertura com o montador real (sem fixture que o substitua) e `save_dream`:
`tests/test_i2_real_identity_builder.py` e `tests/test_i2_real_identity_derived.py`.

**Paginação de `dream.query`.** `next_cursor` só existe se houver outro item
**legível** depois da página e sempre aponta a posição do último item visível já
divulgado (linha retida por correção/retratação ou oculta nunca gera cursor, nem página
vazia recebe cursor); o filtro inicial inclui o ID máximo `2**63-1`. `MAX_RETAINED_IDS`
(100) limita só o **rastreio e a contagem** dos retidos próprios da Relation por página
(`correction_withheld` chega no máximo a esse valor) e a revalidação final sob trava;
não interrompe a busca por itens legíveis: 101 retidos antes de um sonho legível
devolvem esse sonho, contagem 100 e nenhum cursor.

**Chave por HTTP.** `POST /admin/instances/{id}/dream-reading` exige `master`, registra
uma linha de auditoria (`dream_reading_enabled`, instância, `admin_id` e papel) e
responde 303. O admin não tem token CSRF nem verificação de `Origin`: a proteção
contra POST entre sites é o cookie de sessão `SameSite=Lax` (o navegador não o envia
em POST de outro site, que chega como 401). `tests/test_i2_admin_route.py` cobre o
HTTP real em subprocesso (quando `fastapi`/`httpx` existem) e, **sempre**, em processo
com o middleware e o `SessionManager` reais (401 sem sessão ou com cookie forjado, 403
não-master, 303 + coluna + auditoria com `admin_id`, 400 inválido ou instância
desconhecida), de modo que o CI com só `requirements-test.txt` não o ignora; fixa também
o atributo `samesite="lax"` do cookie.

Limitações: leituras de metaconsciência que declaram sonho seguem retidas; sonho
sem fontes verificáveis não é servido.

## Capacidades e observabilidade

`capabilities` declara ferramentas invocáveis, captura de turno explícita e
ciclo explícito como disponíveis. Captura automática de turno, injeção
automática no prompt e atestação da identidade do participante continuam
`false`/não comprovadas. Um gerador só roda quando `elaboration.elaborate` é
chamado e fornecido pelo hospedeiro.

`conversation.exchange` é o caminho do hospedeiro para cada turno autorizado:
recebe o texto e uma chave idempotente, registra uma âncora `mcp_host#<id>`
vinculada à Relation autenticada, admite a experiência e devolve o recorte
contextual atual e a postura relacional disponível. O gate de Relation valida
instância, participante e consentimento antes da escrita e da leitura; uma
repetição com a mesma chave e conteúdo reutiliza a experiência, e conteúdo
diferente é recusado. O hospedeiro ainda precisa chamar a ferramenta por turno;
este contrato não afirma captura automática nem injeta o retorno na resposta.

Cada item do recorte é classificado como questão aberta, relato de fonte ou
interpretação e carrega suas referências `tipo#id`. As âncoras são verificadas
novamente no momento da leitura, incluindo existência e escopo atual; conteúdo
com âncora ausente, não autorizada ou sem verificação suficiente é retido.
Uma postura relacional só é exposta quando vem de um snapshot do dia com fontes
verificadas. `proactivity_enabled` é apenas reportado, nunca alterado nem
acionado por `conversation.exchange`.

O adaptador persiste ciclos e eventos em tabelas SQLite aditivas. Ciclos são
idempotentes por `cycle_ref` dentro de `(agent_instance, relation_id)` e
mantêm conflito de resultado após reinício. `observability.query` é autenticada
e retorna apenas eventos do escopo verificado. A trilha guarda operação,
versão, duração, status, código estável e tokens/custo (nulos quando não
informados); não inclui payloads, conteúdo privado, claims nem credenciais.
Um gerador pode expor métricas explicitamente em `last_metrics` como um mapa
com `tokens` e `cost`; valores inválidos são descartados e ausência permanece
nula. A exclusão de uma Relation apaga seus ciclos e eventos M3, incluindo as
referências de ciclo e métricas de uso.

## Instalação e teste manual futuro

1. O mantenedor configura o caminho SQLite, a instância, a credencial e, se
   necessário, `JUNGAGENT_VOICE_GENERATOR=modulo:funcao` no host.
2. Configurar o comando do servidor MCP como `python3 -m engines.interiority_mcp_server`.
3. Registrar e testar o servidor MCP manualmente no OpenBot após revisão e
   autorização próprias. Este PR não altera essa configuração.
4. Em um fluxo explicitamente iniciado, chamar `capabilities`, registrar
   `cycle.record_intention`, executar as operações desejadas e registrar
   `cycle.record_result`. Verificar persistência em sessão posterior.

## Limites

Este corte não prova identidade humana do participante, não liga captura ou
injeção automática, não cria um harness de produção nem abre conexão real no
OpenBot. Também não fornece portabilidade para outro hospedeiro, agendamento
próprio, geração implícita de modelo, execução autônoma, efeitos externos ou
política nova de acesso. É uma prova offline do adaptador e do caminho
explícito, não um teste integrado ao OpenBot ao vivo.

`provenance.register_host_anchor` registra uma operação MCP do host e sua
versão na Relation autenticada, retornando uma referência `mcp_host#<id>`.
Essa âncora e `experience#<id>` só são verificadas para a mesma instância,
Relation e participante; a experiência precisa estar admitida e sem bloqueio
de correção/retratação. Referências externas inventadas, ausentes ou de outro
escopo continuam bloqueadas. A exclusão da Relation remove os registros de
âncoras do host.

## Transporte HTTP/MCP (M3)

O servidor web expõe `POST /mcp` para JSON-RPC 2.0 (`initialize`, `notifications/initialized`, `ping`, `tools/list` e `tools/call`). Cada requisição deve enviar `Authorization: Bearer <credencial>` emitida pelo mecanismo `transport_identity`; credenciais ausentes, inválidas, revogadas ou expiradas recebem a mesma resposta HTTP 401. IDs de instância, participante e Relation são derivados do vínculo verificado da credencial. Claims incompatíveis são recusados.

O transporte cria estado do adaptador por requisição para impedir mistura de escopo entre chamadas concorrentes. O gerador de voz continua sendo opt-in via `JUNGAGENT_VOICE_GENERATOR=modulo:funcao`; o endpoint não captura turnos nem injeta prompts automaticamente. O modo local `stdio` continua disponível e não depende do servidor web. Métodos HTTP diferentes de POST não são aceitos pelo endpoint.

### Provisionar a credencial

No cockpit `/admin/relations`, emita uma credencial para a Relation correta. O
segredo aparece apenas na resposta imediata da emissão; copie-o diretamente
para a configuração protegida do cliente MCP, pois o JungAgent guarda somente
seu hash e não consegue recuperá-lo. O cockpit lista apenas IDs e datas e
permite revogação. Para operação sem cockpit, use
`python scripts/operations/transport_credentials.py --db-path /caminho/explicito.db`
com os subcomandos `list --relation-id`, `issue --relation-id` e
`revoke --credential-id`. O comando `issue` imprime o segredo uma vez em
stdout, portanto não redirecione essa saída para logs. O `POST /mcp` rejeita
corpos acima de 1 MiB antes de interpretar JSON.

## Roteiro de aceite remoto no OpenBot (Seção 5.1)

Este roteiro prepara a primeira validação ao vivo do adaptador M3 por URL
remota (`POST /mcp` em host HTTPS autorizado pelo mantenedor) a partir do
cliente MCP do OpenBot. Nenhum segredo real, dado pessoal ou conteúdo de
produção entra no ensaio: toda chamada usa `agent_instance` e `Relation`
dedicadas ao teste, `idempotency_key` própria e texto exclusivamente sintético.

### Etapas que exigem autorização explícita do mantenedor

Este corte documenta o protocolo e o confronta com os testes locais offline; ele
não executa o ensaio ao vivo nem altera configuração real. Antes de iniciar a
validação remota, o mantenedor precisa autorizar explicitamente:

1. **Vínculo de ensaio no servidor remoto:** selecionar ou criar uma
   `agent_instance` dedicada em `/admin/instances` e uma `Relation` elegível
   (`status="active"`, `consent_status="granted"`) em `/admin/relations` (nunca
   usar vínculos reais de participantes em produção).
2. **Emissão da credencial de transporte:** emitir uma credencial opaca para
   essa `Relation` via `POST /admin/relations/{relation_id}/transport-credentials/issue`
   ou `scripts/operations/transport_credentials.py --db-path ... issue --relation-id ...`,
   copiando o segredo diretamente para a configuração protegida do cliente MCP
   sem gravá-lo em arquivos do repositório ou logs.
3. **Configuração do gerador e teto de custo (quando validar `elaboration.elaborate`):**
   confirmar `JUNGAGENT_VOICE_GENERATOR=engines.interiority_voice_generator:generate_voice`
   e a chave do provedor correspondente (`OPENROUTER_API_KEY` + `INTERNAL_MODEL`
   ou `JUNGAGENT_LLM_PROVIDER=anthropic` + `ANTHROPIC_API_KEY`) no serviço
   remoto, definindo previamente o teto de chamadas e custo do ensaio.
4. **Registro e ativação do servidor MCP no OpenBot:** cadastrar a URL remota
   `https://<host-autorizado>/mcp` e o cabeçalho `Authorization: Bearer <credencial>`
   no OpenBot e executar a bateria sintética abaixo.
5. **Encerramento e limpeza pós-ensaio:** revogar a credencial de teste emitida
   (`revoke` no cockpit ou CLI) após o fechamento do roteiro.
6. **Fora deste escopo:** alterações em política de segurança, captura/injeção
   automática de turnos, execução autônoma, envio real a usuários, merge e deploy.

### Sequência de validação ao vivo (dados sintéticos)

Em todas as chamadas de ferramenta abaixo, o cliente envia `tools/call` em JSON-RPC 2.0 sobre `POST /mcp` com `Authorization: Bearer <credencial>` e lê o retorno parseando `result.content[0].text` como JSON quando `result.isError == false` (quando `result.isError == true`, `result.content[0].text` traz o código de erro estável, como `idempotency_key_payload_mismatch` ou `invalid_or_refused_request`).

```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "method": "tools/call",
  "params": {
    "name": "conversation.exchange",
    "arguments": {
      "content": "Turno sintetico de aceite remoto M3 sem dados privados.",
      "idempotency_key": "m3-remote-turn-01",
      "focus": "aceite remoto",
      "limit": 5
    }
  }
}
```

1. **Conexão autenticada e descoberta de capacidades**
   - Configurar o cliente MCP do OpenBot com `POST https://<host-autorizado>/mcp`
     e `Authorization: Bearer <credencial>`.
   - Executar `initialize`: esperar HTTP `200`, `protocolVersion == "2024-11-05"`,
     `serverInfo.name == "jungagent-interiority"` e `capabilities.tools`.
   - Enviar `notifications/initialized` (sem `id`): esperar HTTP `202` e corpo `{}`.
   - Executar `ping` (`result == {}`) e `tools/list`: conferir as 15 ferramentas
     do contrato `0.1`, com menção explícita de que os claims opcionais
     (`agent_instance`, `participant_user_id`, `relation_id`) devem coincidir
     com a credencial Bearer.
   - Chamar `capabilities` via `tools/call` e conferir no JSON de
     `result.content[0].text`: `tools_invocable == true`,
     `explicit_cycle_flow == true`, `explicit_turn_capture == true`,
     `automatic_turn_capture == false`, `automatic_prompt_injection == false`,
     `participant_identity_attestation == false` e
     `model_generation == "explicit_injected_generator_only"`.

2. **Turno explícito com `conversation.exchange` (dados sintéticos)**
   - Abrir ciclo explícito com `cycle.record_intention` usando `cycle_ref`
     sintético (ex.: `m3-remote-acceptance-01`, até 128 caracteres).
   - Chamar `conversation.exchange` via `tools/call` (como no exemplo acima) com
     texto sintético (1 a 4.000 caracteres, sem dados privados),
     `idempotency_key` única (1 a 128 caracteres), `focus` sintético e `limit`
     entre `1` e `20`.
   - Parsear `result.content[0].text` e conferir no retorno:
     - `experience.operation == "experience.intake"`,
       `experience.lifecycle_state == "admitted"`, `experience.experience_id`
       e `experience.source_refs` contendo uma referência `mcp_host#<id>`
       registrada atomicamente na mesma transação;
     - `context.scope` com `agent_instance` e `relation_id` iguais ao vínculo
       da credencial, e `context.items` com item `epistemic_class == "source_report"`,
       `anchor_valid == true`, `anchor_support.refs` com veredito `"verified"` e
       `scope_label` (`origin_class`, `origin_relation_id`) compatível com a
       `Relation` da credencial;
     - `posture` (chave sempre presente; seu valor é `null` quando falta um
       snapshot do dia com fontes verificadas — retorno esperado em um vínculo
       novo de ensaio — e traz o objeto da postura apenas quando esse snapshot
       existe e tem fontes verificadas), `proactivity_enabled`, `will_signal`
       (passivo/não executor) e `identity_reflection` (apenas crenças nucleares
       com fontes vigentes).
   - Validar idempotência:
     - Repetir `conversation.exchange` com a **mesma** `idempotency_key` e o
       **mesmo** `content`: esperar `experience.reused == true` e o mesmo
       `experience.experience_id`, sem duplicar a experiência nem a âncora
       `mcp_host#<id>`.
     - Repetir a mesma `idempotency_key` com `content` diferente: esperar
       `result.isError == true` e `result.content[0].text == "idempotency_key_payload_mismatch"`.

3. **Elaboração explícita e fechamento de ciclo**
   - (Opcional) Chamar `question.propose` via `tools/call` informando todos os
     argumentos obrigatórios: `topic`, `the_gap`, `question_kind` (ex.:
     `"sense_question"`), `source_kind` no conjunto fechado (`"conversation"`,
     `"world"`, `"goal_manager"`, `"work_reading"`), `relevance_justification` e
     `source_refs: ["experience#<experience_id>"]`, esperando `accepted == true`
     e o `gap_id` retornado em `result.content[0].text`.
   - Chamar `elaboration.elaborate` via `tools/call` com:
     - `idempotency_key` dedicada (ex.: `"m3-remote-elab-01"`);
     - `source_refs: ["experience#<experience_id>"]` (ou as âncoras vigentes
       correspondentes);
     - `experience_id: <experience.experience_id>` retornado pelo turno se a
       elaboração deve usar o conteúdo da experiência;
     - `gap_id: <gap_id>` quando houver questão criada na etapa anterior (e
       `subject` sintético opcional).
   - Esperar no JSON de `result.content[0].text`: `status == "completed"`, `voices`
     com `canto`, `contracanto` e `coro` (`status == "recorded"` em cada voz) e
     `anchor_support` gravado. A resposta da ferramenta não expõe contagem de
     tokens por voz; o teto de 2.000 tokens de saída (`max_tokens=2000` por voz)
     é imposto pelo gerador nas chamadas enviadas ao provedor LLM (enquanto o
     agregado total da operação pode ser conferido depois em `tokens` de
     `observability.query`).
   - Fechar o ciclo com `cycle.record_result` (`cycle_ref` igual ao da Etapa 2,
     `status: "ok"`), esperando `result == "ok"` e
     `execution_confirmed == "confirmed"`.

4. **Recuperação com âncora em conversa posterior**
   - Iniciar uma **nova conversa/sessão** no OpenBot (sem depender do histórico
     volátil da sessão anterior) usando o mesmo servidor MCP autenticado.
   - Chamar `context.retrieve` (com `focus` sintético e `limit`), `question.query`
     e, quando aplicável, um novo `conversation.exchange`.
   - Conferir em `context.retrieve` (parseando `result.content[0].text`):
     - `scope` (`agent_instance`, `relation_id`) igual ao vínculo da credencial e
       `scope_label` (`origin_class`, `origin_relation_id`) compatível em cada item;
     - `items[]` retornando os registros da sessão anterior identificados por
       `item_kind` e `item_id`, conferindo `source_refs` por tipo: a experiência
       (`item_kind == "experience"`, `item_id == <experience_id>`) conserva
       `mcp_host#<id>`; a questão opcional (`item_kind == "question"`,
       `item_id == <gap_id>`) referencia `experience#<experience_id>` conforme
       enviado em `question.propose`; e a elaboração (`item_kind == "elaboration"`,
       `item_id == <elaboration_id>`) preserva as âncoras válidas já enviadas em
       `source_refs` (bem como as âncoras da experiência quando `experience_id`
       é informado) e acrescenta automaticamente `knowledge_gap#<gap_id>` quando
       `gap_id` é passado em `elaboration.elaborate`. No exemplo que envia
       apenas `experience#<experience_id>` em `source_refs` (sem `gap_id`), a
       existência de uma questão aberta, por si só, não acrescenta essa
       referência;
     - em cada item, `anchor_valid == true` e `anchor_support.refs` com veredito
       `"verified"` reavaliado na leitura;
     - `epistemic_class` (`source_report`, `open_question`, `interpretation`),
       `out_of_personal_scope` e `correction_withheld`.
   - Conferir em `question.query`: procurar o ID da questão (`items[].id == <gap_id>`)
     somente se `question.propose` tiver criado a questão na Etapa 3.
   - Chamar `observability.query` e limitar a conferência aos eventos persistidos
     para o vínculo autenticado (`agent_instance`, `relation_id`) anteriores à
     própria chamada de `observability.query`, dentro do `limit` informado
     (1 a 500, padrão 100, em ordem do mais recente para o mais antigo), com
     `operation`, `contract_version`, `duration_ms`, `status`, `error_code`,
     `tokens` e `cost`, sem vazar texto privado, prompts, claims ou segredos.
     Chamadas de handshake/controle (`initialize`, `notifications/initialized`,
     `ping`, `tools/list`), recusas anteriores ao adaptador (HTTP `401`,
     parse/método inválido ou claims divergentes recusados com `-32602` na rota)
     e chamadas `tools/call` que falham no adaptador antes de definir o escopo
     (como `unknown_operation`, `invalid_arguments` ou falha prévia de identidade,
     cujo registro fica apenas em memória) não aparecem nessa consulta.

### Resultados esperados para cenários negativos, custo e falhas

| Cenário | Comportamento esperado | Evidência offline confrontada |
|---|---|---|
| Credencial ausente, desconhecida, revogada ou expirada | HTTP `401` `{"error": "Unauthorized"}` idêntico em todos os casos (sem oráculo). A ausência de cabeçalho `Authorization: Bearer` válido é recusada na rota antes de `transport_access_events`; credencial Bearer desconhecida, revogada ou expirada é auditada em `transport_access_events` apenas com presença de claims, nunca segredo | `tests/test_m3_http_mcp_routes.py` (`test_http_mcp_requires_bearer_and_handles_jsonrpc`, `test_http_mcp_revoked_and_expired_credentials_share_401`), `tests/test_m2_transport_identity.py`, `tests/test_m2_transport_identity_claims.py` |
| Vínculo divergente (claims falsificados no payload) | Em `POST /mcp`, `agent_instance`, `participant_user_id` ou `relation_id` diferente do vínculo da credencial retorna JSON-RPC `-32602` (`"Invalid params"`) antes de chamar o circuito (sem registro em `observability.query`) | `tests/test_m3_http_mcp_routes.py` (`test_http_mcp_requires_bearer_and_handles_jsonrpc`, `test_http_mcp_null_params_and_arguments_and_claims`), `tests/test_m3_mcp_adapter.py` (`test_adapter_rejects_forged_claims_and_revoked_credentials`) |
| Âncora de outra `Relation` ou outra instância | `experience.intake` grava `lifecycle_state: "refused"`; `question.propose` e `elaboration.elaborate` bloqueiam ou recusam mesmo dentro da mesma instância | `tests/test_m3_http_mcp_routes.py` (`test_http_mcp_scoped_host_and_admitted_experience_anchors`), `tests/test_m3_mcp_adapter.py` (`test_conversation_exchange_keeps_instance_and_relation_context_isolated`) |
| `Relation` revogada em `conversation.exchange` | `conversation.exchange` falha fechado (`result.isError: true`, `result.content[0].text == "invalid_or_refused_request"` no adaptador após recusa da Relation), sem gravar experiência | `tests/test_m3_mcp_adapter.py` (`test_conversation_exchange_refuses_after_relation_revocation`) |
| Âncora ausente/removida vs. correção pendente | Âncora ausente/removida em `context.retrieve` pode devolver o item sem conteúdo (`anchor_valid: false`, `anchor_support.refs[ref] == "missing"`, `content: null`). Já uma correção pendente retira o item bloqueado do recorte e incrementa `correction_withheld` (ou bloqueia a voz `coro` com `content: null` e `correction_withheld_voices`); em ambos os casos `elaboration.elaborate` recusa gerar derivação nova | `tests/test_m3_http_mcp_routes.py` (`test_http_mcp_scoped_host_and_admitted_experience_anchors`), `tests/test_m3_mcp_adapter.py` (`test_context_withholds_content_when_anchor_is_no_longer_available`, `test_explicit_m3_flow_persists_and_retrieves_without_private_observability`) |
| Gerador de voz ausente ou mal configurado | Sem `JUNGAGENT_VOICE_GENERATOR`, handshake, `conversation.exchange` e `context.retrieve` funcionam; `elaboration.elaborate` falha fechado com `voice_generator_required`. Se malformado, `POST /mcp` retorna JSON-RPC `-32603` (`"Server configuration error"`) sem traceback | `tests/test_m3_http_mcp_routes.py` (`test_http_mcp_generator_is_opt_in_for_other_operations`, `test_http_mcp_invalid_generator_configuration_is_controlled`), `tests/test_m3_mcp_adapter.py` (`test_elaboration_fails_closed_without_configured_generator`) |
| Falha do provedor LLM, chave ausente ou resposta truncada | Chave ausente registra `voice_provider_credentials_required` no detalhe da voz (`voices[].error_detail`, com voz `status: "failed"` e `content: null`); resposta com `finish_reason == "length"` ou `stop_reason == "max_tokens"` vira voz ausente; `elaboration.elaborate` fecha com `status: "partial"` ou `"failed"` sem fabricar `coro`/`synthesis`; `observability.query` grava `status: "failed"` e `error_code: "generation_incomplete"` sem logar texto privado | `tests/test_m3_mcp_adapter.py` (`test_generator_failure_has_no_fabricated_synthesis_and_records_failure`, `test_partial_voice_failure_keeps_prior_usage_without_logging_private_text`, `test_voice_generator_fails_closed_when_provider_key_is_missing`, `test_voice_generator_anthropic_extract_and_missing_key`) |
| Custo e contabilização em `observability.query` | Soma `tokens` e `cost` por elaboração a partir do retorno do provedor; valores ausentes/inválidos ficam `null`; replay sem nova geração registra `tokens: null` e `cost: null`; retentativa após `partial` registra apenas o uso novo | `tests/test_m3_http_mcp_routes.py` (`test_http_mcp_elaboration_is_nonblocking_and_generator_metrics_are_isolated`), `tests/test_m3_mcp_adapter.py` (`test_adapter_records_explicit_generator_metrics_without_payload`, `test_metrics_none_and_replay_do_not_reuse_stale_metrics`, `test_elaboration_retry_records_generation_metrics_after_partial_replay`) |
| Indisponibilidade remota (`5xx`/timeout) e limites de protocolo | Corpo > 1 MiB retorna HTTP `413` (`-32600`, `"Request too large"`) antes do parse JSON; método != `POST` não é aceito; JSON inválido `-32700`, método desconhecido `-32601`, `source_kind` inválido `question_source_kind_invalid`, conflito de ciclo `cycle_result_conflict`. Em timeout ou `5xx`, tratar o resultado como incerto; autorizar a retomada dentro do orçamento, com a mesma `idempotency_key` e o mesmo payload, somente após confirmar que a primeira chamada terminou (a chave evita duplicar o registro, mas uma retomada concorrente pode repetir chamadas pagas ao provedor) | `tests/test_m3_http_mcp_routes.py` (`test_http_mcp_rejects_oversized_body_before_json_parse`, `test_http_mcp_invalid_content_length_and_generic_notification`, `test_http_mcp_scoped_host_and_admitted_experience_anchors`), `tests/test_m3_mcp_adapter.py` (`test_cycle_records_are_scoped_copied_and_idempotent`, `test_adapter_validates_arguments_and_json_rpc_params`) |

### Confronto com a cobertura local e lacunas de validação ao vivo

Os testes locais executados offline em Python 3.12 (`tests/test_m3_http_mcp_routes.py`,
`tests/test_m3_mcp_adapter.py`, `tests/test_m2_transport_identity.py` e
`tests/test_m2_transport_identity_claims.py`, com SQLite temporário e geradores
injetados/determinísticos) cobrem todo o contrato de protocolo JSON-RPC,
autenticação Bearer, isolamento concorrente entre instâncias e `Relations`,
âncoras `mcp_host#<id>` e `experience#<id>`, recorte contextual, idempotência,
contabilização de tokens/custo e falhas fechadas. Permanecem dependentes do
ensaio ao vivo autorizado: (a) conectividade HTTPS/TLS entre o OpenBot e a URL
remota no Railway, (b) cadastro e disparo manual das ferramentas pelo cliente
MCP real do OpenBot e (c) resposta e uso reais de provedor LLM externo na
elaboração.

## Lacuna temporal de compromissos

O contrato M3 ainda não possui um objeto executável de compromisso com prazo
de validade nem uma regra de expiração para o recorte contextual. A validade
diária da postura e a expiração de credenciais não equivalem a expiração de
compromissos. Esse critério temporal permanece pendente para um corte posterior;
nenhum compromisso é inferido ou acumulado por idade neste adaptador.
