# M3 — Adaptador MCP explícito para OpenBot

Este corte disponibiliza um dispatcher MCP JSON-RPC 2.0 por `stdio`, em
`engines/interiority_mcp_adapter.py`, que chama apenas o `InteriorityCircuit`
local. Não instala nem habilita servidor no OpenBot. Os testes usam SQLite
temporário e um gerador determinístico; nenhuma rede ou LLM é chamada.

## Ferramentas

`conversation.exchange`, `experience.intake`, `provenance.register_host_anchor`, `question.propose`, `question.query`, `question.revise`,
`elaboration.elaborate`, `context.retrieve`, `correction.apply`,
`correction.reconcile`, `export.export`, `observability.query`, `capabilities`,
`cycle.record_intention` e `cycle.record_result`.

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

## Lacuna temporal de compromissos

O contrato M3 ainda não possui um objeto executável de compromisso com prazo
de validade nem uma regra de expiração para o recorte contextual. A validade
diária da postura e a expiração de credenciais não equivalem a expiração de
compromissos. Esse critério temporal permanece pendente para um corte posterior;
nenhum compromisso é inferido ou acumulado por idade neste adaptador.
