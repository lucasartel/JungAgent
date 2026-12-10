# M3 — Adaptador MCP explícito para OpenBot

Este corte disponibiliza um dispatcher MCP JSON-RPC 2.0 por `stdio`, em
`engines/interiority_mcp_adapter.py`, que chama apenas o `InteriorityCircuit`
local. Não instala nem habilita servidor no OpenBot. Os testes usam SQLite
temporário e um gerador determinístico; nenhuma rede ou LLM é chamada.

## Ferramentas

`experience.intake`, `question.propose`, `question.query`, `question.revise`,
`elaboration.elaborate`, `context.retrieve`, `correction.apply`,
`correction.reconcile`, `export.export`, `capabilities`,
`cycle.record_intention` e `cycle.record_result`.

Todas as chamadas de ferramentas, inclusive capacidades e registro de ciclo,
passam por `admit_transport_request`. O segredo é lido da configuração de
transporte `JUNGAGENT_TRANSPORT_CREDENTIAL` (ou passado ao construtor do
adaptador pelo hospedeiro); nunca é aceito nos argumentos JSON-RPC. Os claims
opcionais `agent_instance`, `participant_user_id` e `relation_id` são
comparados com a credencial e substituídos pelos valores verificados antes de
chamar o circuito. IDs falsificados, segredo ausente, inválido ou revogado
falham fechados.

O hospedeiro cria banco, circuito e gerador explicitamente e chama
`serve_stdio(adapter)`. `initialize`, `tools/list`, `tools/call` e `ping` usam
framing de uma mensagem JSON por linha. Não há dependência MCP externa.

## Capacidades e observabilidade

`capabilities` declara ferramentas invocáveis e ciclo explícito como
disponíveis. Captura automática de turno, injeção automática no prompt e
atestação da identidade do participante são `false`/não comprovadas. Um
gerador só roda quando `elaboration.elaborate` é chamado e fornecido pelo
hospedeiro.

O adaptador mantém trilha em memória por chamada com operação, versão do
contrato, duração, status, código estável de falha e campos de tokens/custo
(nulos quando o gerador não informa esses valores). Não inclui payloads,
conteúdo privado, claims nem credenciais. Ciclos têm registro explícito e
idempotente por `cycle_ref`; esse registro é local ao processo do adaptador.

## Instalação e teste manual futuro

1. O mantenedor deve criar um harness que inicialize o banco autorizado,
   `InteriorityCircuit`, gerador explícito e `InteriorityMCPAdapter`.
2. Armazenar o segredo de transporte como configuração protegida do servidor
   MCP e configurar o comando do host para executar `serve_stdio`.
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
