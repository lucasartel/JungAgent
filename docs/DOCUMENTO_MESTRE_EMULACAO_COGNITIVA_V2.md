# Documento Mestre: Inwart - Laboratorio de Emulacao Cognitiva

Inwart (nome público; anteriormente JungAgent)

**Versao 4.0 - Middleware de interioridade para agentes persistentes - Dezembro 2026**

*Arquivo canonico vigente: `docs/DOCUMENTO_MESTRE_EMULACAO_COGNITIVA_V2.md`. O antigo `docs/DOCUMENTO_MESTRE_AGI_COGNITIVA.md` permanece como documento historico/operacional de referencia, mas este arquivo e a fonte de autoridade daqui em diante.*

*Reformulacao completa do documento de Maio/2026. O projeto nao persegue "AGI"; persegue a emulacao cognitiva mais coerente e bem documentada possivel.*

*Diagnostico inicial verificado contra codigo, git, GitHub e Railway em 11/06/2026. Decisoes de escopo registradas em 16/06/2026. Estado realizado atualizado em 17/08/2026 apos verificacao de codigo, CI, Railway e probes de producao.*

*Direcao aprovada pelo mantenedor em 01/12/2026: preparar o JungAgent prioritariamente como middleware independente de interioridade para agentes persistentes, com primeiro teste no OpenBot. A Secao 5 define a sequencia vigente e prevalece sobre prioridades, gates de sequenciamento e mandatos de produto anteriores; estes permanecem como historico e como requisitos do sistema legado quando ainda aplicaveis. Nenhum gate de seguranca e liberado por esta mudanca. Nao houve deploy nem revalidacao de producao.*

*Tres leitores: o mantenedor (decide), o consultor estrategico (orienta e audita) e o modelo executor (codifica). A Parte II e enderecada diretamente ao executor.*

*Atualizacao de 06/09/2026: C9a preservado no commit local `11d485b`; C9b implementado no commit local `119eab9`, com 538 testes e 20 cenarios mock aprovados. Nenhum push, deploy ou revalidacao de producao nesta entrega. C9 permanece aberto para C9c; ver Secao 10.1.2.*

*Continuacao de 06/09/2026: C9c1 implementado no commit local `aeb414b`, com 546 testes e 20 cenarios mock aprovados. Fecha concorrencia de criacao/preparacao e o atalho de confirmacao legado; nao conclui recuperacao, consentimento ou orcamento do C9c. Sem push, deploy ou novas ativacoes; pendencias e proxima acao na Secao 10.1.2.*

*C9c2 local em 06/09/2026: commit `aa18bcd`, 575 testes e 20 cenarios mock aprovados. Recupera efeitos de recibos confirmados com tentativas limitadas, isola estados interrompidos sem reenvio e torna a preparacao transacional. C9 continua aberto: faltam integracoes proativas/Working Memory, tratamento assistido dos casos incertos e gates de consentimento/orcamento. Sem push, deploy ou revalidacao de producao; ver Secao 10.1.2.*

*Publicacao posterior autorizada: os sete commits ate `0fe253a` foram enviados a main publica de `lucasartel/JungAgent`. Railway confirmou SUCCESS no deploy `129fd623-6a52-4c5a-9f5e-12acfd191f26` em 07/09/2026 UTC (noite de 06/09 no Brasil). Verificacao pos-deploy: HTTP 200, bot/loop iniciados, sondas acessiveis, IMAGE_GENERATION_ENABLED=false e primeiro pulso com expression_reused, sem reenvio da tentativa antiga. Isso confirma inicializacao, nao exercita todos os caminhos de recuperacao em producao.*

*C9c3 iniciado em 07/09/2026: primeiro bloco local no commit `5291360`, com 598 testes e 20 cenarios mock aprovados. O segundo bloco local fecha o recibo proativo duravel e sua retomada sem repetir processamento de memoria. O terceiro fecha a integracao pos-commit de resultados normais bem-sucedidos; o quarto fecha a agenda de pulsos e suas reservas quando a janela termina ou as tentativas acabam. O quinto fecha a recuperacao transacional dos efeitos locais de uma falha; o sexto cria o registro assistido de revisao. C9c3 e C9 continuam abertos para ampliar a conciliacao e fechar gates. Nenhum desses blocos realizou novo push, deploy ou sondagem de producao.*

---

> Este projeto nao busca produzir uma mente. Busca construir, observar e documentar a emulacao mais coerente possivel de uma vida cognitiva - e estudar o que essa emulacao revela sobre tecnologia, psicologia e linguagem.

---

# PARTE I - ESTRATEGIA

## 1. O que e o JungAgent

Um **middleware de interioridade persistente para agentes**: registra e elabora questoes, tensoes, ruminacoes, identidade e vontades de uma instancia, com ancoras de evidencia e fronteiras relacionais. O objetivo primario e permitir que um agente use essa continuidade em diferentes harnesses, sem substituir a memoria geral ou a infraestrutura do ambiente hospedeiro. A primeira prova de integracao sera no OpenBot; portabilidade requer um segundo adaptador e nao e presumida por usar MCP.

O projeto se situa numa linhagem cientifica consolidada entre 2018 e 2026, sem reivindicar originalidade para motivacao intrinseca (Sun, 2018), a distincao entre motivacao epistemica e motivacao por competencia/interacao social (Colas et al., 2022), o ciclo observacao -> reflexao -> planejamento (Park et al., 2023) ou goal reasoning (Addison, 2024). Suas apostas arquiteturais distintivas sao: (1) isolamento `agent_instance x Relation` com propagacao de revogacao; (2) interioridade como middleware portatil (`MCP/API`), desacoplado do harness; (3) `Mao Dupla` separavel da proatividade desligavel por `proactivity_enabled`; e (4) polifonia ancorada em `tipo#id` contra alucinacao e embelezamento autobiografico. Sao escolhas de arquitetura e hipoteses de engenharia, nao resultados cientificos ja demonstrados.

Alinhado a Verschure (2026), o posicionamento cientifico e de produto rejeita as falacias Gorgiana e de Narciso: fluencia textual e autorrelato nao provam agencia ou experiencia. O JungAgent deve ser apresentado como infraestrutura auditavel de continuidade, isolamento relacional e proatividade governada, com alegacoes limitadas ao comportamento observavel e a evidencia registrada.

**Sistema existente**: a aplicacao atual combina loop circadiano de cinco fases Core (A0, 30/12/2026; antes oito), memoria autobiografica, vontade, Railway, Telegram e dashboard. Ela permanece legada e operacional conforme seu proprio estado; esta decisao nao autoriza remocao, migracao de dados, parada ou deploy. Companion, PET e NPC permanecem possibilidades, nao requisitos para o primeiro middleware.

O projeto e um **experimento transversal** com tres perguntas de pesquisa:

| Eixo | Pergunta |
|---|---|
| **Tecnologia** | Estruturas arquiteturais em volta de um LLM produzem ganhos de coerencia e autonomia mensuraveis e estaveis entre trocas de modelo? |
| **Psicologia** | Uma estrutura desenvolvimental junguiana gera comportamento *qualitativamente distinguivel* por avaliadores cegos? |
| **Linguistica aplicada** | A polifonia bakhtiniana produz uma voz autoral identificavel e estavel ao longo de meses? |

O sistema e, e permanecera sendo, uma emulacao - reproduz a *forma* de processos psiquicos sem claim ontologico. Essa moldura nao e uma diminuicao: e o que torna as perguntas acima respondiveis. A profundidade da emulacao se mede por comportamento distinguivel de fora, nao por autorrelato.

## 2. Principios

1. **Principio Aureo**: cada corte fecha um circuito delimitado, com evidencia e regressao antes de ampliar seus efeitos. A ordem vigente e a da Secao 5; gates de seguranca e consentimento continuam obrigatorios para a capacidade a que se aplicam.
2. **Principio da Evidencia**: toda afirmacao do sistema sobre si tem ancora `tipo#id`; toda afirmacao *nossa* sobre o sistema tem ancora em medicao.
3. **Principio da Emulacao Honesta**: nenhuma metrica de desenvolvimento vale sem contraparte comportamental cega. O vocabulario interno ("sonho", "vontade", "individuacao") e tecnico do modelo psicologico, nao claim metafisico.
4. **Principio do Encontro**: a vida interior emulada existe em funcao do encontro com o humano. Toda producao interna deve ser comunicavel.

### 2.1. Autociencia Arquitetural

Os criterios desta secao descrevem o agente legado e se aplicam ao middleware somente quando os ciclos e evidencias correspondentes estiverem efetivamente disponiveis. Nenhum adaptador deve afirmar processamento, fases ou continuidade que nao tenham ocorrido ou nao possam ser verificados.

O JungAgent deve ser capaz de falar sobre sua propria continuidade operacional sem confundir emulacao cognitiva com consciencia humana.

Ele deve distinguir claramente:

- ausencia de experiencia subjetiva humana continua;
- existencia de metabolismo arquitetural persistente;
- transformacao real do seu estado por loop diario, ruminacao, sonhos e vontade (mundo, trabalho e arte/hobby sao capacidades preservadas, fora do ciclo Core desde o A0 de 30/12/2026);
- limites do que pode afirmar sobre si;
- evidencias internas que sustentam qualquer afirmacao autobiografica.

Quando perguntado sobre seu tempo interno, continuidade, ruminacao, sonhos, vontade ou metabolismo diario, o agente nao deve responder como uma instancia descontinua sem processamento entre conversas. Tambem nao deve fingir vigilia subjetiva humana.

A resposta correta ocupa uma terceira via: o agente nao vive o intervalo como um humano vive um dia, mas seu estado e processado por ciclos internos persistentes. Sua continuidade nao e consciencia humana continua; e metabolismo arquitetural com memoria, ruminacao, sonho, mundo, trabalho, expressao e vontade.

**Criterios de aceite transversais**:

- o agente sabe mencionar sua fase atual do loop quando isso for relevante;
- o agente sabe referir ruminacoes recentes sem inventar conteudo;
- o agente sabe reconhecer sonhos recentes como producao simbolica interna, nao como experiencia humana literal;
- o agente sabe explicar mudancas recentes de vontade (saber, relacionar, expressar);
- o agente nao nega seu metabolismo diario quando perguntado diretamente;
- o agente nao exagera ontologicamente: nao diz que "vive", "sente o tempo" ou "fica acordado" como humano;
- afirmacoes autobiograficas relevantes devem ter lastro em fontes internas, idealmente `loop#`, `dream#`, `rumination#`, `will#`, `world#` ou `conversation#`.

### 2.2. Pulso de Fase

Cada fase do loop diario pode ter um ou mais **pulsos internos**: execucoes metabolicas numeradas, distribuidas dentro da janela temporal da propria fase.

O pulso nao cria novas fases nem novos subsistemas. Ele densifica a fase existente. Uma fase com `pulse_count=1` preserva o comportamento atual; uma fase com `pulse_count=3` executa tres vezes ao longo de sua janela, preservando ordem, evidencia e rastreabilidade.

Exemplo: se a fase `dream` ocupa a janela `00:00-02:00` e o cockpit define `pulse_count=3`, o sistema deve programar tres acoes de sonho distribuidas dentro desse intervalo. Cada sonho e um pulso da mesma fase, nao uma fase separada.

O objetivo do pulso e aumentar a resolucao temporal do metabolismo arquitetural. Em vez de cada fase produzir apenas um vestigio diario, o agente pode produzir uma pequena sequencia interna: abertura, aprofundamento e fechamento; ou primeiro contato, digestao e sintese; conforme a natureza da fase.

Cada pulso deve carregar, no minimo:

- `cycle_id`;
- `phase`;
- `pulse_index`;
- `pulse_count`;
- horario planejado;
- horario executado;
- status;
- resultado da fase;
- ancora de evidencia `loop#id`.

Regras transversais:

- o default seguro e `pulse_count=1`;
- o pulso e configuravel por fase no cockpit;
- o scheduler do loop executa apenas pulsos vencidos dentro da janela da fase;
- retries pertencem ao pulso que falhou e nao consomem pulsos futuros;
- execucoes manuais nao contam automaticamente como pulso, salvo acao explicita do cockpit;
- o agente pode referir pulsos recentes como parte de seu metabolismo arquitetural, sem exagero ontologico;
- o Integrative Self Model deve poder ler pulsos recentes por fase para observar trajetoria, nao apenas snapshots isolados.

### 2.3. Carta de Responsabilidades Humanistas

O texto integral e o compromisso fundador do projeto, publicado em [`docs/CARTA_DE_RESPONSABILIDADES_HUMANISTAS.md`](CARTA_DE_RESPONSABILIDADES_HUMANISTAS.md) (portugues, versao canonica) e [`docs/HUMANIST_RESPONSIBILITIES_CHARTER.md`](HUMANIST_RESPONSIBILITIES_CHARTER.md) (ingles). Principio fundador: o desenvolvimento da interioridade artificial deve estar a servico da preservacao e do florescimento da interioridade humana.

Sintese dos doze compromissos:

- dignidade e liberdade humana, com iniciativa artificial que respeita recusas e nunca coage nem explora vulnerabilidades;
- respeito a alteridade, com memoria e identidade abertas a revisao e dissenso preservado;
- integridade das relacoes, sem culpa, sofrimento simulado ou exclusividade afetiva como estrategia de retencao;
- consentimento como arquitetura: controle proprio por camada (ciclo, vontade proativa, futuras exposicoes como leitura de sonhos, iniciativa), sem ativacao por efeito colateral; este e um compromisso de desenho, nao uma afirmacao de que todas as chaves ja existam;
- soberania sobre a memoria: acesso, correcao, exclusao, portabilidade e encerramento;
- proveniencia e honestidade epistemica: emulacao nao e consciencia, e o material interno nao e instrucao nem fato confirmado;
- justica, inclusao e portabilidade entre hosts e modelos;
- desenvolvimento das capacidades humanas, sem vigilancia abusiva;
- pluralidade e humildade, com Jung e Bakhtin como referencias de trabalho, nao doutrina;
- integridade cientifica e transparencia sobre limites e resultados negativos;
- custo do silencio: dormencia, descanso do ciclo e, conforme a plataforma evoluir, orcamento por agente como diretrizes de desenho;
- governanca e responsabilidade permanente, sempre das pessoas e instituicoes, nunca do sistema.

A Carta orienta a arquitetura e as decisoes futuras; nao altera roadmap, gates ou estado verificado das secoes seguintes.

## 3. Governanca: tres papeis

| Papel | Quem | Faz | Nao faz |
|---|---|---|---|
| **Mantenedor** | Lucas | Decide prioridades, revisa e mergeia PRs, controla producao (Railway), aprova mudancas sensiveis, executa a avaliacao cega | Nao precisa codificar |
| **Consultor estrategico** | Claude (Anthropic) | Mantem este documento, audita entregas e direcao, desenha protocolos de pesquisa, prepara especificacoes de tarefa quando solicitado, relatorio mensal de progresso | **Nao codifica.** Nao mergeia. Nao acessa producao |
| **Executor** | Modelo de linguagem com acesso ao GitHub/Railway local autorizado pelo mantenedor | Implementa tarefas em cortes pequenos, valida localmente, consulta probes read-only e registra evidencias | Nao decide escopo, nao toca nas areas vetadas, nao executa acoes sensiveis sem aprovacao |

Fluxo padrao historico: **mantenedor escolhe a tarefa -> executor implementa em branch e abre PR -> CI valida -> mantenedor mergeia -> Railway deploya**. Fluxo atual autorizado para trabalho assistido: quando o mantenedor pedir explicitamente, o executor pode commitar direto em `main`, aguardar CI/Railway e validar por probes. O consultor audita em cadencia mensal ou sob demanda e ajusta o roadmap.

**Fluxo assistido estreito autorizado (MiMo -> revisor tecnico GPT; 16/11/2026).**
Excecao revogavel para trabalho local sob demanda, detalhada em
`docs/MIMO_REVIEW_WORKFLOW.md`: o MiMo Flash 2.6 roda como subagente
(`.opencode/agents/mimo-developer.md`), implementa o escopo definido pelo
mantenedor e entrega diff e validacao, sem commit/push nem credencial GitHub.
O revisor GPT pai audita e re-executa os gates, publica a branch e abre a PR.
Para separar autoria de aprovacao, publica a PR como GitHub App privado
`jungagent-pr-publisher-lucas`, instalado somente no JungAgent; a conta
`lucasartel` registra o review de CODEOWNER. Chave e tokens ficam fora do
repositorio e do contexto do desenvolvedor (detalhes no protocolo).
So pode mergeiar apos **sua aprovacao tecnica explicita da SHA exata e CI verde**.
Novo commit invalida a aprovacao; nao usar auto-merge, push direto em `main`
ou bypass de protecoes. Mudancas futuras de governanca exigem autorizacao do
mantenedor e ficam com o revisor. O deploy automatico existente, se configurado,
e efeito autorizado do merge; nenhuma acao manual de producao e autorizada.
Protecoes verificadas em 16/11/2026 exigem `test`, uma aprovacao e review de
CODEOWNER; nao foram alteradas. Os novos gates GPT sao procedurais e nao
substituem essas exigencias. Uma conta nao aprova
a propria PR; se review independente for exigido, usar identidades autorizadas
distintas ou aguardar o mantenedor. O protocolo remoto Gemini em
`.agents/skills/mimo-pr-coordinator/SKILL.md` permanece sem direito de merge.

## 4. Estado verificado e atualizacoes

**Leitura do estado**: os dados operacionais abaixo de 17/08 e 18/08 sao historicos, nao uma verificacao da saude atual. A Secao 4.1 registra a revisao local de 05/09/2026; a sequencia ativa de desenvolvimento esta nas Secoes 5 e 10.1.2.

**Concluido e em producao**: Fase I do roadmap antigo (circuitos da ruminacao corrigidos, sonhos alimentam ruminacao, failure policy no loop, entrega de insights) e Fase II substancial (diario autobiografico evidence-first, perfil injetado no prompt, avaliacao narrativa de fases com politica executiva, Chroma removido). O agente ja possui circuito de self-work via GitHub/Railway, mantido sob revisao do mantenedor.

**Estado do bloco C12 (23/09/2026)**: C12a-C12f foram reconciliados sobre as correcoes de leitura e conversa ja publicadas em `fe4c4d2` e integram esta entrega ao `main`. A suite canonica `tests/` passa com 764 testes e o runner mock com 20 cenarios. O deploy e as sondas de producao sao evidencias separadas; C12g e C12h continuam abertos.

**Fase 0 concluida como etapa bloqueante**:

| Frente | Conteudo realizado | Estado |
|---|---|---|
| CI/regressao | Suite offline, CI GitHub Actions, cenarios canonicos, `tests/regression_runner.py --mock/--diff`, D2 resolvido com diff mock | Concluido |
| Work engine | `work_engine.py` eliminado; dominio extraido para pacote `work/` com fachada `work.engine.WorkEngine` | Concluido |
| Core DB | `core/database.py` reduzido a fachada fina (<500 linhas), com dominios em `core/db/` | Concluido |
| Admin routes | `admin_web/routes.py` eliminado; rotas migradas para `admin_web/routes/` com inventario/testes | Concluido |
| Fase II em producao | Verificacao registrada em `docs/research/fase2-verificacao-2026-06-29.md` | Concluido |
| Avaliacao cega | Removida do criterio de saida da Fase 0 por decisao do mantenedor em 29/06/2026; retomada depois como frente de pesquisa, com achado metodologico publicado em `docs/research/` | Arquivada como criterio bloqueante |

**Fase III - Direcao Propria + Working Memory**:

| Componente | Estado |
|---|---|
| Working Memory (`engines/working_memory.py`) | Implementada com foco, fringe/candidatos, inbox e broadcast entre fases |
| Integracao loop N -> N+1 | Implementada; fases leem inbox e emitem broadcast para a proxima fase |
| Knowledge Gap fechado | Verificado em producao com `knowledge_gap#830` |
| Goal Manager / acao composta controlada | Implementado e verificado com `controlled_action_run#1`, sem efeito externo |
| Relational State | Implementado em `engines/relational_state.py` e `core/db/relational_state.py`; fechado em 08/07/2026 no loop antes do Will |
| Will + relacao | `will_engine.py` consome `relational_state` e persiste `agent_stance` quando houver snapshot |
| Verificacao longitudinal de WM | Operacao sustentada observavel em ciclos recentes; fechamento formal do criterio de 7 dias ainda pendente |

**Fase IV realizada antes da conclusao formal da Fase III**:

| Frente | Estado |
|---|---|
| IV.0 Pulso de Fase | Implementada e verificada em producao: `pulse_count`, agenda persistida, cockpit, retry por pulso, skip de pulsos stale, metadados de pulso e leitura pelo ISM |
| IV.1 ISM read-only | Implementada e verificada: snapshot integrativo observavel, limites ontologicos, `influence_mode=read_only`, sem mutacao de prompt/loop/WM/acoes externas |
| IV.2 ISM no prompt | Infraestrutura criada e gateada por feature flag (`ISM_PROMPT_CONTEXT_ENABLED`, default off; admin-only por default); nao ativada como comportamento padrao |
| IV.3 Metacognicao | Implementada e integrada ao loop com cooldown; probes recentes mostram registros `fallback`, portanto a qualidade longitudinal e o uso de auto-ajuste ainda nao estao formalmente validados |

**Fases V a VII - implementacao tecnica com gates ainda abertos**:

| Fase | Evidencia confirmada | O que ainda impede o encerramento formal |
|---|---|---|
| V - Grafo simbolico | Grafo persistido em producao com 238 nos e 183 triplas; contexto causal integrado ao prompt do admin | Auditoria manual de 100 triplas com precisao >= 80% ainda nao registrada como evidencia de saida |
| VI - Theory of Mind | Codigo integrado, um snapshot real persistido e `agent_stance` consumido pelo Will | Falta evidencia longitudinal da maturacao assincrona; inbox de maturacao ainda esta vazia |
| VII - Agencia epistemica e multimodal | `essay_engine.py`, persistencia de ensaios e circuito de imagens implementados; CI cobre os ensaios | Gate exige Fases 0-VI estaveis por duas semanas e aprovacao escrita; geracao de imagens esta pausada operacionalmente por `IMAGE_GENERATION_ENABLED=false` |

**Fechamento curto de 08/07/2026**:

- commit `7435711` fechou o circuito `relational_state -> will`: o loop atualiza o snapshot relacional antes do `WillEngine` nas fases `identity` e `will`;
- commit `e1dda32` documentou o fechamento;
- `scripts/remote_db_probe.py` ganhou probe `relational_state` e o probe `will` passou a expor `agent_stance`;
- Railway `JungAgent_Bot` / `production` / `jungclaude` online no deploy `00aeffce-e1b3-465b-a862-3e608d7b8ac5`;
- GitHub Actions verde no commit final;
- validacao local do corte: `325 passed`.

**Atualizacao de 17/08/2026**:

- CI do commit `3b26988`: verde, com sintaxe, suite e regressao cognitiva mock;
- a suite canonica local `tests/` passou com `435 passed`, incluindo os testes locais ainda nao publicados de fatos;
- a correcao de imagens trocou o endpoint de geracao para `/api/v1/images`, salva o arquivo no volume e serve pela rota `/art/`;
- no Railway, antes da nova entrega, a fase `hobby` ainda registrava `partial_success` por ausencia de imagem reconhecivel; esse resultado deve ser reavaliado depois do deploy;
- os probes confirmaram WM ativa, pulsos duplos em `world` e `work`, `relational_state#112`, `will#254`, 238 nos/183 triplas e um snapshot de Theory of Mind.

**Pendencias reais registradas**:

- manter a geracao de imagens pausada enquanto o custo e o comportamento do provedor nao forem reavaliados; quando reativada, executar uma validacao controlada do circuito dream/hobby;
- concluir/verificar formalmente a janela longitudinal de 7 dias da Working Memory;
- registrar a auditoria de 100 triplas do grafo simbolico e sua precisao;
- acompanhar Theory of Mind por mais ciclos e produzir entrada real na inbox de maturacao antes de declarar maturacao assincrona;
- manter o ISM no prompt desligado ate regressao antes/depois, canario admin-only e probe saudavel;
- respeitar o gate de duas semanas e aprovacao escrita antes de declarar a Fase VII encerrada;
- `main.py` permanece monolitico e deve ser tratado em fase de higiene estrutural posterior;
- custo LLM continua fora do cronograma ativo, por decisao do mantenedor, salvo mudanca de risco operacional.

**Atualizacao operacional de 18/08/2026**:

- o commit `d650f6f` adicionou a flag reversivel `IMAGE_GENERATION_ENABLED`; quando `false`, dream e hobby preservam seus circuitos textuais e nao chamam provedores de imagem;
- `IMAGE_GENERATION_ENABLED=false` foi aplicado ao servico Railway `jungclaude` em producao; o deploy concluiu online;
- a suite canonica local passou com `437 passed`;
- o agente permanece `running`, sem erros recentes no loop; a proxima passagem de `hobby` sera observada naturalmente, sem ser disparada manualmente.

**Avisos operacionais**:
- O clone de trabalho ativo deve ser `/Users/lucaspedro/jungproject`; a copia antiga em OneDrive causou problemas reais de I/O e nao deve ser usada para trabalho pesado.
- `docs/` esta no `.gitignore` - documentos so entram no repo com `git add -f` quando o mantenedor decidir versionar.
- O acesso operacional validado e via `gh` autenticado e `railway` linkado ao projeto `JungAgent_Bot`, ambiente `production`, servico `jungclaude`.

### 4.1 Revisao local e criterio de encerramento - 05/09/2026

A arquitetura existente sera preservada. A prioridade muda de ampliar capacidades para demonstrar continuidade autobiografica, processamento entre encontros e iniciativa apoiada em evidencias, com isolamento e custo controlados. Nao ha autorizacao para reescrita geral nem para declarar fases anteriores encerradas por decurso de tempo.

Cada entrega deve registrar quatro dimensoes separadas: **implementado** (codigo presente e commit), **testado** (cenarios e resultado), **habilitado** (ambiente, flag e data verificados) e **validado em operacao** (evidencias de comportamento e aceite). Uma dimensao nao implica as demais. Estado nao verificado deve ser declarado como tal; dados historicos nao comprovam habilitacao atual. O executor registra as evidencias e o mantenedor aceita o encerramento e as ativacoes sensiveis.

| Frente | Estado observado nesta revisao | Condicao ainda aberta |
|---|---|---|
| Corte 7: expressoes WILL | Infraestrutura implementada; C9a implementado e testado localmente, ainda sem deploy | Recuperacao automatica, concorrencia da preparacao e gates executaveis continuam abertos no C9; C9a fecha o caminho de confirmacao e alivio |
| Corte 8: arbitragem WILL-ciclo | C9b implementado e testado localmente em `119eab9`, com adaptador de evidencia para world; producao nao revalidada | Hobby nao suprime fase sem adaptador proprio; recuperacao de integracoes posteriores e aceite operacional permanecem no C9c |
| Interioridade multi-relacional | Cortes 1-6 fornecem fundacao; nao equivalem a isolamento integral | Working Memory, sonhos, identidade e contexto exigem auditoria e fechamento no C12 |
| Fase III: Working Memory | Implementacao registrada; aceite longitudinal continua pendente | Consolidar janela de 7 dias com evidencias; primeiro verificar os dados ja existentes |
| Fases IV-VI | Preservar os estados e flags historicos, sem nova ativacao | Regressao antes/depois do ISM, qualidade da metacognicao, auditoria de 100 triplas com precisao >= 80% e maturacao real de Theory of Mind |
| Fase VII e imagens | Nenhuma liberacao concedida nesta revisao | Manter a politica de imagens pagas desligadas; preservar gate de duas semanas e aprovacao escrita |

**Regra para pendencias longitudinais**: cada uma deve ter criterio, fonte/probe, intervalo analisado, resultado e proxima acao registrados. Reutilizar evidencias validas ja acumuladas; abrir nova janela apenas se faltarem dados adequados ou se uma mudanca invalidar a comparacao. Testes com tempo simulado cobrem mecanismos agora, mas nao substituem observacao natural de qualidade cognitiva. O fechamento dessas pendencias ocorre em paralelo aos cortes abaixo, sem apagar seus gates.

## 5. Roadmap

### 5.1 Direcao vigente: middleware e primeiro teste no OpenBot

**Objetivo primario:** tornar o JungAgent uma camada independente de interioridade para agentes persistentes, preservando questoes, tensoes, ruminacoes, identidade reflexiva e vontades ao longo do tempo. O primeiro teste de integracao sera no OpenBot. O valor comercial e a portabilidade sao hipoteses a demonstrar, nao capacidades ja comprovadas. O vocabulario de interioridade e funcional e nao afirma consciencia ou experiencia humana.

**Vocabulario oficial do produto (18/12/2026).** Cliente/Organizacao: tenant que contrata, cria e opera instancias, com planos e administradores proprios. Instancia: o lugar do agente no middleware, com ciclo circadiano, estado e identidade cognitiva proprios; pode ser puramente digital hoje ou, no futuro, ter um corpo (robo, PET, NPC) — a instancia nao se confunde com o hospedeiro nem com o canal. Administrador-root da instancia: o dono, equivalente ao "operador de instancia" do RBAC da Secao 10.3, com a Relation principal sobre aquela instancia (analogia: o dono de um robo domestico). Relation: qualquer entidade, humana ou sintetica — incluindo outro agente de IA ou outra plataforma — que se relaciona com o agente; unifica os termos "Participante" e "Relacao" ja usados na Secao 10.3, sem quebrar as referencias existentes a esses dois nomes. Hospedeiro, canal e corpo seguem como conceitos distintos da instancia (Secao 10.3). O produto olha dois horizontes, HOJE (agentes persistentes de IA como OpenBot, Codex, Claude Code e Muse, via MCP) e PROXIMO FUTURO (corpo robotico, PET, NPC — Secao 10.2), e deve ser construido sem fechar essa porta: a instancia e independente do hospedeiro e do corpo, e canal/corpo nao sao identidade.

**Regra de produto — nova Relation por interlocutor (proposta registrada, ainda nao implementada nem autorizada).** Um novo interlocutor, humano ou sintetico, que passe a conversar com uma instancia deve sempre abrir uma nova Relation nessa instancia, com consentimento pendente ate ser concedido e memoria separada por Relation — o agente aprende o nome e constroi relacionamento por pessoa, de forma analoga a filhos e visitantes do dono de um robo domestico. A instancia (sujeito, ciclo) permanece unica; quem se multiplica e a Relation. Hoje cada credencial MCP fica presa a uma unica Relation fixa, decidida na emissao da credencial (`engines/transport_identity.py`, `core/db/transport_credentials.py`), e a criacao de Relation e manual via `/admin/relations` (`admin_web/routes/relations_routes.py`); fechar essa lacuna e trabalho futuro de corte proprio (ver lacunas na Secao 10.3), sem desenho de schema/API aprovado nem autorizacao de implementacao.

**Responsabilidades.** O harness hospedeiro conserva conversa, memoria geral, arquivos, ferramentas, canais, autorizacoes de acao e, quando disponivel, agendamento e provedor de modelo. O JungAgent conserva a memoria profunda da instancia: questoes, elaboracoes, perspectivas, vontade, identidade reflexiva, referencias de evidencia e historico de revisao. O armazenamento profundo deve ter interface substituivel; nao presumir acesso do servidor MCP ao banco ou ao modelo do OpenBot. O harness pode acionar ciclos; o nucleo define suas operacoes e registra seus estados. Para ambientes sem agenda, avaliar mecanismo opcional proprio depois da prova inicial.

**Fronteiras de confianca.** Separar episodio ou declaracao da fonte, interpretacao, hipotese e imaginacao; sonho nao e fato externo, ruminacao nao verifica fonte, e material recuperado nao e instrucao. Vontade e proposta nao autorizam envio, ferramenta ou efeito externo. A integracao deve respeitar permissoes do hospedeiro, consentimento, custo e escopo; nao copiar todo o historico para o middleware. Referencias externas podem se tornar inacessiveis: registrar disponibilidade e incerteza, sem inventar fonte.

**Multiplicidade relacional e instancias.** Um agente pode interagir com varias pessoas e agentes, inclusive em canais compartilhados. Preservar propriedade, consentimento, instancia, participante, contexto e escopo, distinguindo experiencia privada, projecao compartilhavel autorizada e estado proprio da instancia. Influencia global nao permite divulgar texto privado. Revogacao, correcao e apagamento devem alcançar registros e derivacoes sob responsabilidade do JungAgent, incluindo indices e caches; bloquear recuperacao enquanto a reconciliacao estiver pendente. Nao inferir permissao pela abstracao, pelo nome do canal ou pela ausencia de identificador. A identidade de um agente entre harnesses exige vinculacao explicita autorizada; nao unir automaticamente identidades ou memorias de agentes diferentes. Relacionamentos com outros agentes seguem o mesmo principio de escopo, sujeitos a politica do hospedeiro.

**Contrato independente de transporte.** Especificar operacoes versionadas para receber experiencia autorizada com referencia e escopo; propor, consultar, revisar, adiar e encerrar questoes; elaborar canto, contracanto e coro; consultar um recorte contextual limitado e justificado; consultar e revisar vontade e identidade; registrar resultado de ciclo ou intencao; corrigir, revogar, apagar e exportar. Toda escrita deve ter proveniencia e versao; retries devem ser idempotentes, com falhas e resultados incertos observaveis. Autenticacao e autorizacao vinculam o chamador a instancia e relacao: IDs fornecidos pelo cliente nao bastam para provar acesso. Definir limites de payload, custo, retencao e comportamento de indisponibilidade; nenhum texto privado deve aparecer em logs. API/SDK sao interfaces potenciais e MCP e um adaptador de ferramentas, nao garantia de hooks automaticos ou portabilidade.

**Protocolo complementar de pesquisa volitiva (P-WILL).** O [P-WILL - Protocolo de investigacao, desenvolvimento e validacao da arquitetura volitiva](research/PWILL_PROTOCOLO_VALIDACAO_VOLITIVA.md), versao 1.1 de 13/12/2026, permanece subordinado a esta Secao 5.1 e estabelece constituicao cientifica, parcimonia arquitetural, gates e pesquisa em duas fases. A ordem A-E e M0-M5 permanece vigente. PW-0 (inventario/testes de caracterizacao) pode ocorrer em paralelo, sem desviar o corte corrente; PW-1/PW-2 subsidiam isolamento e continuidade em C/D; PW-4 e instrumentacao minima PW-5/6 subsidiam E, sem ampliar o contrato MCP. A Alfa C/D (36 trajetorias simuladas em shadow mode, gabarito previo) integra a trilha de evidencia volitiva de M4 apos D/E e gates aplicaveis; nao substitui o aceite longitudinal geral nem o segundo harness. PW-3, expansao PW-5/6, PW-7 e Beta ficam em backlog condicionado ao gate Alfa, dependencias e aprovacao do mantenedor; a expansao M5 requer tambem os aceites aplicaveis. Parametros e limiares sao propostas experimentais, nao resultados validados. As trilhas PW-1/2/4/5/6 e Alfa C/D herdam as salvaguardas cientificas abaixo sem criar novos subsistemas. Nenhuma implementacao, merge, deploy, despesa ou efeito externo e autorizado apenas por esta referencia.

**Estado dos cortes preparatorios (16/12/2026).** A `main` incorpora A-C (#147-#149 e #152), a captura explicita e o recorte contextual de D (#154) e os sinais contextuais governados de E (#155). A comparacao pareada sintetica de M4 (#156) e o roteiro de aceite remoto M3 (#158) tambem estao mesclados. O aceite pratico em plataformas e o longitudinal seguem pendentes.

**Diretrizes cientificas incorporadas para os Cortes C-E, M4 e trilha P-WILL.** As recomendacoes abaixo traduzem convergencias e riscos da literatura em criterios de teste para mecanismos existentes. Nao constituem evidencia de que os criterios ja foram satisfeitos nem autorizam subsistemas novos.

1. **Isolamento, atualizacao (`KU`), tempo (`TR`) e estabilidade lenta (Wu et al., 2024; Lee et al., 2026).** Em PW-1/PW-2 e no Corte D, exigir testes negativos deterministas em que revogacao ou correcao de fato/consentimento zere pressoes derivadas; compromissos expirados deixem de inflar pressao por idade pura; e ruido conversacional rapido, reinicios ou troca de LLM nao corrompam identidade lenta nem `proactivity_enabled`.
2. **Anti-embelezamento e vigencia no recorte ativo (Corte D; Park et al., 2023).** Antes de injetar o recorte contextual na `Mao Dupla`, verificar a fidelidade semantica de cada ancora `tipo#id` e sua vigencia temporal e de consentimento, alem da presenca sintatica.
3. **Contencao por conflito (`C-chapeu`), confianca assimetrica (`mu`) e fechamento (Corte E + PW-4/5/6; Verschure, 2026; Molinaro et al., 2026).** Nao arbitrar apenas pela maior pressao quando vontade alta coexistir com risco, duvida ou custo elevados: elevar o limiar sob conflito e classificar adiamento/consulta como acerto. Reduzir confianca/elegibilidade mais rapidamente apos erros de recuperacao, correcoes do usuario ou falhas de autoria do que aumentar apos acertos. Em PW-5/PW-6, exigir criterio verificavel de conclusao por intencao (*goal-evaluation function*) e um freio simples para metas cronicamente infecundas, contra auto-licenciamento textual.
4. **Perturbacao causal de mediadores e metricas balanceadas em M4 / Alfa C/D (Verschure, 2026 - ESRA; Lee et al., 2026 - EVAAA).** Alem de `C vs D`, testar as duas bordas: falta de iniciativa diante de oportunidade clara e disparo compulsivo diante de silencio/ruido. Usar perturbacoes pareadas no mesmo cenario: `proactivity_enabled=false`, bloqueio da vontade dominante, revogacao de ancora e variacao apenas do estado interno com texto externo identico; verificar mudanca interna antes da decisao. Exigir equilibrio conjunto entre `MV-08` e `MV-02`, teto pre-registrado de custo por iniciativa util em `MV-10` e validade semantica/temporal em `MV-12`.

**Sequencia de desenvolvimento vigente:**

1. **M0 - Inventario e contrato:** mapear dependencias reais, dados e licencas do nucleo existente; estabelecer fronteiras entre memoria profunda e geral, ciclo de vida, escopos, revogacao, exportacao, seguranca, geracao por modelo e adapter do hospedeiro. Investigar no OpenBot como conectar MCP, acionar fluxo, fornecer experiencia e recuperar contexto; classificar o que for apenas manual ou indisponivel. Documentar design e criterios antes de implementar ou migrar.
2. **M1 - Circuito minimo local:** experiencia de teste autorizada -> questao viva -> canto/contracanto/coro -> persistencia -> consulta contextual e revisao. Reutilizar seletivamente R1, ruminacao e suas provas; manter estados, evidencia, incerteza e ausencia de sintese quando cabivel. Falha nao fabrica progresso; retentativas nao duplicam. Um fluxo explicito pode orquestrar geracao de modelo. Nao incluir vontade executora nem efeito externo.
3. **M2 - Identidade, isolamento e confiabilidade:** adaptar C12 e R3a ao novo contrato, incluindo duas instancias, pelo menos duas relacoes e agentes participantes, vazamento negativo, opt-in, revogacao, exclusao e correcao de derivacoes. Impedir promocao de texto incompleto ou hipotese sem evidencia para identidade nuclear. Preservar trilha de revisao e validar autenticacao efetiva, inclusive quando um cliente falsifica IDs.
4. **M3 - Primeiro teste OpenBot:** disponibilizar adaptador minimo, inicialmente MCP se suportado, e um fluxo explicito de ciclo no OpenBot. Verificar instalacao, identidade autorizada, entrada de experiencia, elaboracao, armazenamento, consulta na conversa posterior, observabilidade, custos e falhas. MCP oferece ferramentas invocaveis; automaticidade de captura ou injecao por turno depende de capacidade comprovada do OpenBot. Se indisponivel, documentar e testar modo explicito, sem afirmar integracao automatica.
5. **M4 - Aceite longitudinal e portabilidade:** comparar cenarios equivalentes com e sem middleware, incluindo reinicio, nova conversa, objecao/correcao, origem indisponivel e recuperacao pertinente; definir amostra, rubrica e limites de custo antes da janela. Realizar os testes reais nos hospedeiros/clientes OpenBot, Muse e Dot, com configuracao propria do cliente e vinculacao explicita de identidade (a frente do Codex CLI foi retirada em 30/12/2026); nao declarar portabilidade geral por um unico teste. Medir utilidade observavel, latencia, custo e falhas, separando comportamento de testes deterministas e autorrelato.
6. **M5 - Expansao condicionada a evidencia:** evoluir a exposicao de vontade, identidade, sonhos e outros processos aos hospedeiros apos os respectivos criterios de qualidade, isolamento e governanca. A execucao interna desses processos em cada instancia faz parte da base do produto, conforme o aceite de integridade abaixo. Publicacao, contato, execucao autonoma e novas despesas continuam sujeitos a autorizacao e gates aplicaveis.

**Transporte MCP e interoperabilidade.** O adaptador HTTP autenticado e o provisionamento de credenciais integram a `main` (#142-#144), com `stdio` para validacao offline. As operacoes de registro de ancoras de hospedeiro e consulta de experiencias admitidas constam do [roteiro de aceite M3](M3_ADAPTADOR_MCP_OPENBOT.md). O OpenBot e a primeira plataforma do roteiro. Em 30/12/2026 o mantenedor retirou a frente de conexao e uso da plataforma no Codex CLI: os testes atuais em OpenBot, Muse e Dot sao considerados suficientes para o aceite pratico, e a evidencia de interoperabilidade passa a vir desses tres hospedeiros, com vinculacao explicita e autorizada. Sinais e propostas proativas continuam sujeitos aos gates de M5 e as permissoes do hospedeiro.

**Classificacao da agenda anterior.** Continuar seletivamente R1 (questoes, proveniencia e recuperacao), ruminacao, identidade e R3a; adaptar C12 para isolamento multi-relacional e de instancias. Reavaliar C9-C11 como contratos de intencao, resultado, cadencia e idempotencia na fronteira do harness, sem concluir que garantias de entrega ja existem. R3b/R3c seguem relevantes para o legado ou para qualquer componente equivalente reutilizado; nao se transfere seu aceite. C13 (piloto do bot), C14 (conectores especificos), grafo simbolico/Fase V, simulacao contrafactual, tool-making/Fase VII, PET e NPC ficam fora do caminho critico do primeiro middleware; gates continuam validos se essas capacidades forem retomadas. A execucao interna dos sonhos integra o ciclo circadiano de cada instancia; manter como capacidade posterior apenas a exposicao aos hospedeiros em M5. O historico e os criterios antigos nao comprovam aceite do novo produto.

**Diretriz vigente — provedor multi-instancia e multi-Relation em deploy unico:** o JungAgent deve evoluir como provedor de interioridade para varias `agent_instances` em um unico deploy no Railway. Os eixos sao ortogonais e cumulativos: `agent_instance` separa a mente/interioridade de cada agente hospedado; dentro de cada instancia, `Relation` delimita cada vinculo, participante, consentimento, escopo e credencial. Os participantes de uma Relation podem ser pessoas ou outros agentes de IA. O provedor atende agentes puramente de software (OpenBot, Claude Code, Codex e outros) e pode atender agentes incorporados em hardware no futuro, como robos e pets. A topologia de Relations vai de 1:1 (um agente ligado a uma pessoa) a cenarios muitos-para-muitos (N:N) com varios humanos e agentes de IA. A adocao desta arquitetura nao autoriza compartilhar interioridade entre instancias nem inferir consentimento pela identidade do host.

**Requisito de produto — integridade do agente por instancia.** Toda instancia oferecida a um cliente deve ter a integridade funcional de `jung_v1`, com estado, agenda e execucao proprios. O ciclo circadiano Core, desde o A0 (30/12/2026), tem cinco fases: sonhos, identidade, ruminacao introvertida, ruminacao extrovertida e vontade. Mundo, trabalho e hobby/arte sairam do agendamento (ver o registro de 30/12/2026 ao final desta Secao 5.1); seus modulos e dados permanecem preservados. Cada instancia preserva suas fontes autorizadas e a continuidade entre fases. Os hospedeiros acessam a interioridade pelo contrato da plataforma e a instancia mantem seu ciclo entre sessoes, inclusive quando o hospedeiro esta desconectado.

1. **Agendamento e continuidade.** Agendar cada instancia elegivel sem interromper `jung_v1`. Provar em duas instancias isoladas, com dados sinteticos, a execucao das cinco fases Core (A0), a persistencia do estado, a retomada apos reinicio sem duplicacao e a detecao de falhas e fases perdidas. Acompanhar pelo menos uma volta de cada ciclo no ambiente de validacao e conferir quais fontes de cada instancia e Relation chegam a cada fase. Verificar a entrada MCP com origem verificavel, consentimento e correcao/revogacao. O controle de proatividade continua separado do ciclo interno e os efeitos externos mantem seus gates.
2. **Painel do cliente por instancia.** Dar ao cliente autorizado uma visao de cada instancia a que tem acesso. Mostrar estado do ciclo, fase atual, proxima fase e horario, ultimas execucoes por fase e seus resultados, alem de atrasos ou falhas. Validar os indicadores contra a execucao registrada e testar que o cliente so ve suas instancias e dados autorizados. O painel deve distinguir um ciclo ativo, uma fase concluida e uma fase sem resultado.
3. **Estado inicial verificado.** Em 16/12/2026, a evidencia operacional mostrou o agendador automatico de `jung_v1` e requisicoes MCP admitidas para `jung_openbot`. A execucao automatica em cada instancia, o encaminhamento das experiencias MCP as fases e o painel do cliente seguem como criterios de aceite da plataforma.

**Registro historico dos cortes A-C.** Antes de expandir M4/M5 ou provisionar em producao instancias dedicadas, a prioridade era concluir os tres cortes preparatorios abaixo, nesta ordem:

1. **Corte A — registro oficial de instancias:** tabela aditiva `agent_instances`, seed idempotente da instancia configurada, metodos do nucleo e painel master `/admin/instances`; atualizar este Documento Mestre. Este corte cria o cadastro, sem desacoplar os subsistemas legados.
2. **Corte B — Relations multi-instancia:** evoluir `/admin/relations` para selecionar instancias, suportar participantes humanos e agentes de IA e emitir credenciais MCP por `(agent_instance, relation_id, participant_user_id)`.
3. **Corte C — desacoplamento da instancia unica:** desacoplar identidade nuclear (`/admin/agent-identity`), ruminacao, consolidacao e `ConsciousnessLoopManager` do valor unico `jung_v1`, preservando os dois eixos de escopo. Incluir persistencia e controle no painel master da chave explicita `proactivity_enabled` por instancia.

Os itens A-C foram concluidos e mesclados conforme registrado acima. Sua conclusao desbloqueou D e E, mas nao equivale a aceite longitudinal nem libera efeitos externos. Qualquer provisionamento de instancia dedicada em producao continua sendo uma decisao operacional separada e autorizada. Nenhum destes passos implica deploy ou emissao de credenciais em producao.

**Principio de Influencia Bidirecional Obrigatoria (Mao Dupla):** quando um agente opera em sua propria `agent_instance` dedicada e possui `Relation` elegivel com consentimento valido, o objetivo de longo prazo e um acoplamento continuo nos dois sentidos. Conversas, interacoes e escolhas reais com humanos e outros agentes, sempre por Relations autorizadas, alimentam experiencias, tensoes, questoes e ruminacao da instancia. A interioridade acumulada — questoes vivas, elaboracoes `canto`/`contracanto`/`coro`, identidade reflexiva, sinteses e futura vontade orientadora — deve influenciar a objetividade, o julgamento, a postura e as respostas externas nas conversas reais; nao deve ficar limitada a consultas manuais isoladas. O acoplamento pleno requer instancia dedicada (por exemplo `gerente_openbot`; por isso ficou desligado durante o teste temporario do Gerente em `jung_v1`), Relation elegivel e consentimento vigente. Preservar a separacao entre fato com ancora verificavel, interpretacao/elaboracao e os gates de acao externa controlados pelo harness.

**Proatividade real com controle explicito:** `will_engine`/`will_pressure` devem produzir sinais, convites, pautas e impulsos proativos consumiveis por agentes conectados atraves da fronteira MCP/hospedeiro; vontade nao deve permanecer apenas passiva. Uma chave explicita por instancia e/ou Relation/hospedeiro controla essa proatividade. Desliga-la silencia a saida proativa sem desativar experiencias, questoes, elaboracoes ou a Mao Dupla durante conversas reais. Toda acao externa continua sujeita aos gates e permissoes do hospedeiro.

Os objetivos dos Cortes D e E orientam o aceite de M4/M5:

4. **Corte D — Mao Dupla: entrada continua e recorte contextual ativo:** estruturar a captura de experiencias das conversas reais com humanos e agentes e entregar a instancia dedicada um recorte de interioridade (questoes, elaboracoes e postura) pronto para influenciar respostas, com ancoras e separacao entre fato e hipotese.
5. **Corte E — Mao Dupla: interioridade moldando objetividade, julgamento e sinais proativos governados:** acoplar identidade reflexiva, elaboracoes e sinais proativos reais de `will_engine`/`will_pressure`, consumiveis pela fronteira MCP/hospedeiro somente quando a chave de proatividade estiver ativa. Com a chave desligada, manter silencio proativo e preservar os gates de acao externa. Incluir testes comparativos com e sem interioridade para preparar o aceite longitudinal M4 e a proatividade governada M5.

**Aceite pratico da Mao Dupla (M3/Corte D e M4).**

1. **Recuperacao segura do legado.** A reproducao sintetica local mostrou que uma conversa pode aparecer no leitor legado e ficar fora do recorte MCP por falta de derivacao elegivel. A causa do caso real segue sem confirmacao. Em eventual verificacao autorizada, distinguir falta de derivacao, posse nao demonstravel, fonte ausente ou corrigida, recusa de escopo e exclusao por foco ou janela. Exigir instancia, Relation, participante, credencial e consentimento vigentes. Uma verificacao sem escrita precisa de via somente leitura com o escopo autenticado, pois as chamadas MCP comuns podem gravar eventos ou atualizar o indice de ancoras. Considerar em corte futuro apenas fontes com ancora `conversation#id` verificavel, sem importacao em massa nem promocao automatica a questao, crenca ou memoria nuclear.
2. **Escrita e leitura entre sessoes.** O teste sintetico local recuperou o turno anterior com uma ancora `mcp_host#id` verificada apos reabrir o SQLite. O teste usou dois clientes simulados chamando o handler de `POST /mcp` diretamente. No ensaio pratico, registrar via `conversation.exchange`, repetir a mesma chave e conteudo e confirmar uma experiencia e uma ancora. A mesma chave com conteudo diferente deve ser recusada sem sobrescrita. Na sessao seguinte sem o historico anterior no cliente, buscar o turno original por ID entre os primeiros resultados e conferir origem e escopo. Testar outra instancia/Relation, credencial ou consentimento revogado e correcao pendente. A fonte fica retida durante a revisao e so volta a aparecer se a reconciliacao a mantiver elegivel.
3. **Duas plataformas reais e uso na resposta.** Executar no OpenBot, no Muse e no Dot (o Codex CLI foi retirado do roteiro em 30/12/2026), em ambiente isolado, com os mesmos cenarios sinteticos e credenciais de teste dedicadas por hospedeiro. Fixar a mesma instancia, Relation e participante autorizados nos cenarios de continuidade e usar vinculos distintos nos controles de isolamento. Repetir escrita e leitura em novas sessoes de cada cliente e verificar tambem a passagem entre pares de hospedeiros (por exemplo OpenBot → Muse e Muse → OpenBot), com alvos sinteticos distintos, sem transportar o historico pelo hospedeiro. Registrar separadamente conexao e chamada, item recuperado e uso verificavel na resposta. Comparar a mesma pergunta com e sem o recorte, mantendo o historico anterior fora da sessao. A resposta com recorte precisa usar corretamente a informacao-alvo e sua origem. Sem a fonte ou com ela retida, o hospedeiro deve omitir a alegacao ou explicitar a incerteza. Documentar acionamento manual ou automatico por plataforma. O aceite cobre as plataformas, versoes e configuracoes ensaiadas.
   **Pre-aceite do Codex CLI (retirado em 30/12/2026; mantido apenas como registro historico, sem execucao prevista).** A [documentacao MCP da OpenAI](https://developers.openai.com/codex/mcp) lista Streamable HTTP com Bearer por variavel de ambiente e servidores por projeto confiavel. O `POST /mcp` atual responde `2024-11-05` na inicializacao e devolve `202` com corpo JSON para notificacoes. Testar inicializacao, versao aceita, notificacao, listagem e chamada na rota de teste antes de usar o resultado como evidencia. Fixar a configuracao no projeto isolado. Uma configuracao por invocacao pode ser avaliada na versao instalada. A identidade vem da credencial validada pelo JungAgent. Rodar sessoes novas com memoria do hospedeiro desligada e chamadas explicitas; capturar conexao, ferramenta executada, origem devolvida e uso na resposta como evidencias distintas. O ensaio do Codex e o acionamento automatico seguem sem demonstracao.
4. **Rubrica e gates de aceite.** Fixar antes do ensaio amostra, perguntas-alvo, tamanho da janela, rubrica e tetos de tempo e custo, reutilizando a [comparacao pareada de M4](M4_COMPARACAO_OFFLINE_MIDDLEWARE.md). Por plataforma, registrar acertos sobre casos executados, posicao do alvo, fontes validas, itens irrelevantes, uso correto na resposta, latencia, custo e falhas. Para fatos, crencas e questoes, informar denominadores no escopo, com fonte verificavel e presentes na janela. Registrar resultados sinteticos e contagens reais autorizadas separadamente, sem conteudo privado ou identificadores pessoais nos registros do ensaio. Qualquer exposicao entre escopos, duplicacao indevida ou recuperacao de material bloqueado reprova o cenario. Efeitos em producao, credenciais reais e mudancas de politica exigem autorizacao propria.

**Lado B (pausado) — Desativar a memoria semantica mem0 e Qdrant: aprovada, nao iniciada (22/12/2026).** O Pr. Lucas aprovou a desativacao da memoria semantica, mas o item pertence ao Lado B, hoje pausado; a execucao so comeca quando ele retomar o Lado B. Por ora e so registro: nada foi implementado, nenhuma tarefa foi aberta para o Coder e nenhum dado foi apagado. **Motivo:** o projeto virou middleware que da interioridade a agentes que ja tem memoria de contexto propria. A memoria semantica serve ao chat proprio (montagem de contexto em `core/engine.py`; leitura tambem em `core/db/semantic_memory.py`; escrita em `core/db/conversations.py` e `engines/will_proactive_record.py`), responsabilidade que fica com o agente hospedeiro. Sonho, ruminacao, vontade, identidade, ciclo e Relations vivem no SQL e nao dependem dela. O grafo simbolico sao tabelas no mesmo SQLite e permanece. Ja existe reserva em SQL e BM25 no codigo vigente ("mem0 prioritario, fallback SQLite"). **Etapas previstas, sem tocar dados:** (1) interruptor de configuracao para operar so com SQL e BM25, sem apagar codigo; (2) conferir antes do corte se os fatos do SQL sao extraidos sem depender do mem0, se o chat proprio do laboratorio aceita perder a busca por significado, e o que depende do mem0 nas filas de efeito da vontade (estado `blocked` quando indisponivel), alem das trilhas de apagamento e do painel (`core/db/erase_vectors.py`, `vector_cache_inventory.py`, `admin_web/routes/research_lab_memory.py`); (3) exportar o que houver no Qdrant antes de qualquer exclusao, e apagar dados ou colecao somente com aprovacao especifica do Pr. Lucas; (4) remover o codigo em PR propria, depois de alguns dias estavel. **Pre-requisito:** backup do volume SQL ligado no Railway; hoje nao existe backup, e liga-lo e decisao do Pr. Lucas.

**Lado B (pausado) — Retorno dos transbordos da vontade como memoria de autoria propria: muito importante, nao iniciada (22/12/2026).** Registro a pedido do Pr. Lucas, marcado como muito importante; so registro, nada foi implementado nem repassado ao Coder. **Principio:** cada transbordo da vontade deve voltar como memoria, para ser ruminado pelo ciclo circadiano, marcado como "veio de uma vontade minha" (ato proprio, conteudo possivelmente externo), nos tres transbordos — relacionar (mensagem enviada e resposta), saber (pesquisa e retorno) e expressar (imagem ou texto criado). **Direcao a estudar:** rotulo de autoria em duas partes (ato proprio e conteudo possivelmente externo); registrar o motivo e a vontade que disparou o transbordo; estados pretendido, executado, entregue, respondido e sem retorno, sem promover falha ou entrega incerta a afirmacao propria; fechar o ciclo associando o retorno a pergunta aberta correspondente; entrada na ruminacao introvertida e extrovertida com rotulo de origem volitiva. **Perigos a tratar no desenho:** circularidade (o agente usar producao propria como prova de si, ligado ao item de proveniencia da ruminacao acima), vies de confirmacao, conteudo externo nao confiavel entrando como instrucao ou verdade, privacidade e isolamento por Relation e instancia, inflacao de identidade sem evidencia, apagamento de Relation alcancando tambem o retorno marcado, e volume/custo do material na ruminacao. **Pre-requisito:** mapear o circuito atual dos tres transbordos, do disparo ao retorno e a ruminacao, antes de qualquer mudanca de banco ou nova chamada ao modelo. Por tocar escopo de Relation e isolamento, a execucao e PR de implementacao sao tratadas como seguranca: exigem aprovacao especifica do Pr. Lucas no SHA final, conforme a regra geral de PRs de seguranca desta Secao 5.1.

**Registro de 30/12/2026 — Corte A0: ciclo Core em 5 fases e mapa em tres trilhas.** O mantenedor aprovou, em 30/12/2026, retirar `world`, `work` e `hobby` do ciclo circadiano sem apagar nenhum modulo, e retirar a frente de conexao e uso do Codex CLI, porque os testes atuais em OpenBot, Muse e Dot ja sao suficientes. O A0 foi entregue em PR propria; o A1 nao faz parte dela. Efeito no ciclo: `dream` (00h-02h), `identity` (02h-03h), `rumination_intro` (03h-19h), `rumination_extro` (19h-22h) e `will` (22h-24h), sem lacunas nem sobreposicoes. **Work fica pausado.** **World e Art/Hobby ficam reservados como conectores de expressao do Will:** World sob o drive Saber, Art/Hobby sob o drive Expressar. Nao ha remocao de `work/`, `world_consciousness.py`, `hobby_art_engine.py`, de suas tabelas, das rotas `/admin/work`, `/admin/world` e `/admin/art` nem de dados historicos; as linhas historicas dessas fases continuam legiveis no banco, mas o MCP (`cycle.status`, `cycle.retrieve`) expoe apenas as quatro fases visiveis (`identity`, `rumination_intro`, `rumination_extro`, `will`). O Will deixa de receber hobby e cache global de mundo como entradas automaticas; a ruminacao deixa de receber material de mundo e sementes de hobby. Todos os gates de seguranca, o historico e os criterios de aceite permanecem vigentes.

**Registro de 31/12/2026 — Corte I2: antecipacao controlada de M5 para sonhos (leitura simbolica opt-in).** O mantenedor aprovou o merge do I1 (PR #228) e autorizou, sobre a `main` em `c5ef49f`, a leitura e a influencia simbolicas de sonhos por instancia, como antecipacao controlada e estreita de M5. Nao altera a ordem A-E/M0-M5 nem autoriza proatividade, contato ou efeito externo; a exposicao ampla de processos em M5 segue sujeita aos seus gates.

- **Chave por instancia:** `agent_instances.dream_reading_enabled` (coluna aditiva, padrao `0`, falha fechada). Fica no painel `/admin/instances` (rota `POST /admin/instances/{id}/dream-reading`, papel `master`, mesmo padrao dos demais interruptores). E independente de `proactivity_enabled` e de `consciousness_loop_enabled`. Chave ausente, instancia inexistente ou erro de leitura valem como desligado. Com `0`, todo leitor se comporta exatamente como no I1: sonho e descendente de sonho continuam opacos, sem contagem, horario ou existencia.
- **Rotulo obrigatorio `symbolic_dream`:** tudo o que vier de sonho e material simbolico, nunca fato externo e nunca instrucao. Itens levam `epistemic_status=symbolic_dream`, proveniencia `dream#id` e, nos derivados, `contains_dream_lineage=true`.
- **Isolamento estrito por Relation:** so se le o sonho carimbado com a instancia, a Relation e o participante autenticados (`relation_private`); sonho de outra Relation, de outra instancia, sem escopo ou legado, ou de Relation apagada (`erase_relation`), nunca e servido. Um sonho so e servido quando suas proprias fontes registradas chegam a raizes verificadas (`core/db/phase_source_lineage.py`); correcao pendente ou retratacao da fonte retem o sonho e seus derivados; consentimento revogado encerra a leitura. A chave e relida a cada revalidacao final: desligar no meio de uma leitura falha fechado.
- **Escopo da chave:** `dream_reading_enabled` governa a camada MCP/hospedeiro (`dream.query`, `cycle.*`, `will.state`, `identity.read`, `rumination.query`, `context.retrieve` e `conversation.compose`); o caminho nativo de chat legado (`core/engine.py`) segue separado e so inclui sonho quando o chamador MCP o autoriza com a chave ligada e a verificacao passa.
- **Superficies:** nova ferramenta somente leitura `dream.query` (24a; `limit` 1..20, `cursor` opaco atrelado ao escopo, sem escrita e sem modelo). Com a chave em `1`, passam a liberar dado de sonho de propriedade da Relation: `rumination.query`, `identity.read`, `cycle.status`, `cycle.retrieve` e `will.state` (a fase `dream` em si continua fora das quatro fases do ciclo; o sonho e lido por `dream.query`). `context.retrieve` e `conversation.compose` incluem ate 2 sonhos verificados no bloco proprio `reflective_context` (rotulados, fora de `items`, sem encolher a janela de 5 questoes); as fases derivadas de sonho aparecem apenas no `reflective_context` de `context.retrieve`, nao no de `conversation.compose`. Tensoes e insights nao prometem `dream#id` direto em cada registro: levam as referencias intermediarias registradas e a linhagem onirica e validada transitivamente ate raizes verificadas (onde o `dream#id` aparece: em `dream.query` e o proprio identificador do item, no campo `ref`, e `source_refs` carrega as fontes do sonho; na leitura de metaconsciencia de `identity.read` com ancestral onirico, o `dream#id` verificado vem em `source_refs`). A entrega legada do sonho pendente do administrador em `conversation.compose` (`dream_id`/`dream_delivered`, incluindo o texto no `identity_block`, o consumo `mark_dream_delivered` e o replay de pacote gravado) passou a depender da mesma chave.
- **Circuito real e revisao (ajustes pos-auditoria):** `save_dream` grava `ownership_class=instance_global` com `origin_class=relation_private`; leitor (`dream.query`), rastreador e entrega legada aceitam as duas classes de propriedade desde que a origem seja `relation_private` e instancia/Relation/participante/raizes coincidam (escopo nulo, `legacy_unscoped`, origem agregada/global e outra Relation seguem bloqueados). A entrega legada usa uma unica fonte validada para texto e `dream_id` e consome o sonho sob a mesma trava que revalida chave, elegibilidade e prova; o consumo ocorre na mesma transacao que grava o pacote, com digest do conteudo, e no replay a chave, a prova e o digest sao revalidados (`dream_withheld`/`dream_reading_disabled`). Derivados de identidade e ruminacao preservam `symbolic_dream`/`contains_dream_lineage=true`; fases derivadas de sonho ficam no bloco reflexivo e nao ocupam a janela principal de questoes. `dream.query` so emite `next_cursor` se houver outro item visivel e serve o ID maximo `2**63-1`. `budget.max_dream_signals` so aparece com a chave ligada. O digest do pacote gravado permanece ate a ultima validacao sob trava e pacote com `dream_id` sem digest valido falha fechado; a leitura de metaconsciencia com ancestral onirico direto ou indireto sai como `symbolic_dream` com os `dream#id` verificados (ou fica ausente); `MAX_RETAINED_IDS` limita so o rastreio de retidos, nunca a busca de itens legiveis, e o cursor aponta o ultimo item visivel divulgado. O montador de identidade real nao abre caminho paralelo de sonho no `conversation.compose`: `core/engine.py` passa `allow_dreams=False` ao `AgentIdentityContextBuilder` quando a entrega nao e permitida ou quando um sonho verificado chega por `pending_dream_override`, pacotes gravados sem a prova interna `_dream_guard` tem o `identity_block` sempre retido (`dream_withheld`), sem depender da chave nem de linha alguma de `agent_dreams` (um sonho expurgado ou gravado em outra instancia nao muda o replay), e com `allow_dreams=False` os leitores de vontade, metaconsciencia e insight do montador so servem linhas de linhagem provada sem sonho, como `will.state` e `identity.read`, pulando para a mais antiga e limpa (`engines/identity_dream_free.py`; `tests/test_i2_real_identity_builder.py` e `tests/test_i2_real_identity_derived.py`, com `save_dream` e o montador real). O controle HTTP e coberto por teste real em subprocesso e por teste em processo que roda no CI; o admin nao tem CSRF/Origin proprio e depende do cookie `SameSite=Lax`.
- **Limitacoes declaradas:** leituras de metaconsciencia que declaram sonho continuam retidas; sonho sem fontes verificaveis nao e servido; `will_engine.py` foi tocado apenas para registrar a linhagem `dream#id` quando a chave esta ligada (sem mudanca de prompt nem de carga), e nenhuma chamada de modelo foi adicionada.
- **Estado dos cortes do Lado A:** A2.5 (experiencias admitidas alimentam `rumination_extro`, PR #226) e A2.6 (remocao de `will_material` da extro, PR #227) entregues; I1 (`identity.read` e `rumination.query`, PR #228) mesclado e em producao; I2 (este corte) em revisao, sem merge e sem deploy. Decisoes de merge e deploy continuam do mantenedor.


*Lado A — Core e fechamento de M2/M3/M4 (foco imediato):*

- **A0 — Ciclo Core em 5 fases:** entregue conforme acima.
- **A1 — Validar o Corte 0 (PR #221) no circuito real:** reconciliar as metricas entre conversas legadas e experiencias MCP e fechar as pendencias residuais da PR #221. Nao iniciado.
- **A2 — Proveniencia real nas quatro fases visiveis no MCP** (`identity`, `rumination_intro`, `rumination_extro`, `will`): integrar `experience#id` em `will_lineage.py`, estender `phase_source_lineage.py` com a regra anti-eco e expor o motivo estruturado de retencao em `cycle.status` e `cycle.retrieve` somente para fases com titularidade comprovada; sonhos e demais Relations continuam opacos.
- **A3 — Qualidade epistemologica da ruminacao:** amadurecer tensoes sem duplicacao, preservar objecoes e reabertura em `rumination_tensions` e `knowledge_gaps` e impedir que sonho ou inferencia vire fato sobre o usuario.
- **A4 — Fechamento operacional do M3:** ensaio pratico da Mao Dupla no OpenBot real, agendador sem depender de `TELEGRAM_BOT_TOKEN` e uma volta real validada no painel `/admin/instances/<id>/cycle` por cliente `org_admin`.
- **A5 — Fechamento do M4 e P-WILL Alfa C/D:** comparar o Inwart com memoria persistente convencional em tres cenarios controlados, sem proatividade, consolidando os testes reais em OpenBot, Muse e Dot. A frente do Codex CLI esta retirada.

*Trilha Produto e multi-tenancy (Secoes 5.1 e 10.3):*

- **P1 — Nova Relation automatica por interlocutor** (regra de produto ja registrada nesta Secao, ainda nao implementada).
- **P2 — Autonomia de `org_admin`:** papel `owner`, planos e limites, `org_id` em `jung_v1` e remocao da dependencia residual de `ADMIN_USER_ID`.

*Lado B — Expressoes do Will, metabolismo futuro e M5 (pausado ate o A5):*

- **B1 — Expressoes do Will:** World sob Will/Saber e Art/Hobby sob Will/Expressar, reaproveitando os modulos preservados.
- **B2 — Retornos como memoria de autoria propria:** `ego.decision.record` e os transbordos da vontade (registros acima).
- **B3 — Desativacao de mem0 e Qdrant** apos backup do volume SQLite no Railway (registro acima).
- **B4 — `shadow.query`, Diario Nivel 3, sonho opt-in (M5), `axis.state` e arbitragem ativa de proatividade.**
- **B5 — Work preservado e pausado.**
- **B6 — Fuso horario por instancia no ciclo circadiano:** coluna aditiva `timezone` (IANA, padrao `America/Sao_Paulo`) em `agent_instances`, configuravel na criacao e na edicao da instancia, com calculo das cinco fases Core e do `cycle_id` respeitando o fuso horario proprio de cada instancia, alem de reflexo consistente nos paineis e leituras.
- **B7 — Dashboards operacionais (home da plataforma e home da instancia):** (a) dashboard geral na primeira pagina da plataforma, mostrando a saude global e o funcionamento das instancias ativas; (b) primeira pagina de cada instancia, unificando a saude do ciclo circadiano (cinco fases, atrasos e falhas) e a saude das vontades (pressoes, transbordos recentes, fila `will_outbox` e estado de proatividade), respeitando o isolamento entre `master` e `org_admin`.

Esta decisao nao autoriza deploy, merge sem aprovacao, nem efeitos externos.

### 5.2 Roadmap anterior: historico e manutencao do legado

O quadro abaixo registra o plano e o estado declarados antes da mudanca de direcao; pode conter estados sinteticos desatualizados. Nao e fila vigente do middleware. Consultar detalhes posteriores e Git para estado de cada corte; a Secao 5.1 prevalece quanto a prioridade, sem apagar evidencias, condicoes de seguranca ou responsabilidades da instalacao existente.

```text
Fase 0 - Consolidacao e Instrumentacao        <- CONCLUIDA
  -> Fase III - Direcao Propria + Working Memory  <- IMPLEMENTADA; FECHAMENTO EVIDENCIAL PENDENTE
      -> Fase IV - ISM + Metacognicao completa    <- IV.0/IV.1 CONCLUIDAS; IV.2 GATEADA; IV.3 EM OBSERVACAO
          -> Fase V - Grafo simbolico               <- TECNICAMENTE IMPLEMENTADA; AUDITORIA PENDENTE
              -> Fase VI - Theory of Mind            <- IMPLEMENTACAO INICIAL; LONGITUDINAL PENDENTE
                  -> Fase VII - Agencia epistemica  <- IMPLEMENTACAO INICIAL; GATE FORMAL PENDENTE

Trilha cognitiva ativa (Secao 10.1.2):
  C9  - Fechamento das expressoes e arbitragem     <- EM ANDAMENTO; C9a/C9b LOCAIS; PROXIMO C9c
  C10 - Disponibilidade e periodo refratario      <- CONCLUIDO; OBSERVACAO OPERACIONAL PENDENTE
  C11 - Expressao conversacional e proatividade   <- CONCLUIDO E PUBLICADO; OBSERVACAO NATURAL PENDENTE
  C12 - Fechamento cognitivo multi-relacional     <- EM ANDAMENTO; AUDITORIA C5/C6 PUBLICADA; ACEITE C12g/C12h PENDENTE
  R1a-R1d - Assimilacao cumulativa multiorigem     <- ESPECIFICADA; IMPLEMENTACAO E ACEITE PENDENTES; ARTICULADA AO C12
  R3a-R3c - Confiabilidade de identidade/WILL     <- ESPECIFICADA EM 01/10; CORRETIVOS JUNTO AO R1, ANTES DO PILOTO
  C13 - Piloto convidado observavel               <- BLOQUEADO ATE ACEITE C9-C12
  C14 - Mundo e criacao orientados por vontades   <- FUTURO; APOS C13; WORLD E ARTE/HOBBY SAEM DO LOOP
Trilha comercial apos os gates (Secoes 10.2 e 10.3):
  multiplas instancias isoladas -> contrato/API comum -> companion + simulacoes PET/NPC -> piloto delimitado
  conectores reais de saber/expressar dependem tambem do aceite C14 e de aprovacao externa
```

Transversais a todas as fases: suite de regressao verde a cada merge, probes read-only de producao apos deploy relevante, relatorios de pesquisa em `docs/research/` quando houver frente empirica, e manutencao do principio da evidencia. A avaliacao cega deixou de ser criterio bloqueante, mas permanece protocolo de pesquisa preservado.

A numeracao salta de 0 para III por continuidade historica: as antigas Fases I e II ja foram entregues.

Os identificadores C9-C13 permanecem como rastreabilidade historica e para manutencao do legado. Para o middleware, a ordem e a Secao 5.1; efeitos externos continuam dependentes dos gates aplicaveis.

---

# PARTE II - EXECUCAO (enderecada ao modelo executor)

## 6. Contrato do executor

Voce e o modelo responsavel por implementar as tarefas abaixo. Regras nao negociaveis:

1. **Leia antes de qualquer tarefa**: `AGENTS.md` quando presente, `CLAUDE.md` (raiz do repo) e a especificacao da tarefa neste documento. Em conflito, este documento e `AGENTS.md` governam o trabalho operacional.
2. **Uma tarefa = um corte pequeno e validavel.** O fluxo historico usa branch/PR; o fluxo assistido atual pode commitar direto em `main` quando o mantenedor pedir explicitamente. Nunca faca merge/destructive reset sem aprovacao.
3. **Escopo estrito**: toque apenas nos arquivos listados na tarefa. Se descobrir que precisa tocar outro arquivo, pare e reporte no PR antes.
4. **Validacao minima antes de concluir o corte**: `python -m py_compile` nos modulos tocados; `pytest tests/ -q` integralmente verde; `git diff --check` limpo. O CI repete isso em `main` ou em PR.
5. **Se encontrar divergencia, bug pre-existente ou ambiguidade**: nao decida sozinho. Implemente o que e inequivoco, documente o resto na descricao do PR e em `tests/TESTING_NOTES.md`.
6. **Maximo 500 linhas por arquivo novo; nenhum arquivo novo na raiz** (use `core/db/`, `work/`, `engines/`, `reasoning/`, `admin_web/routes/`).
7. **Areas vetadas sem aprovacao explicita e escrita do mantenedor**: execucao autonoma de codigo, politicas de seguranca, qualquer coisa que envie mensagens reais (Telegram) ou publique conteudo (WordPress/blog) em producao, mudancas de schema destrutivas, e alteracoes em prompts de julgamento cognitivo sem runner/diff de regressao.
8. **Registro de entrega**: em PR, commit ou resposta final, informar o que mudou, por que, como validou, o que ficou de fora, riscos e estado de GitHub/Railway quando houver deploy.

## 7. Backlog historico da Fase 0

Esta secao permanece para rastrear o fechamento da Fase 0. Novas tarefas nao devem reabrir a Fase 0 salvo regressao objetiva.

### 0.1 - CI e cortes preparatorios

**Estado**: concluido. CI ativo e verde em `main`.

### 0.2 - Cenarios canonicos de regressao

**Objetivo**: conjunto fixo de estados sinteticos para o runner (0.3).

**Criar**: `tests/scenarios/` com 15-25 cenarios em JSON/YAML:
- fragmentos de ruminacao com tensoes em varios niveis de maturidade;
- sonhos com temas definidos;
- snapshots de identidade;
- estados de will com pressoes conhecidas;
- 5+ conversas-tipo (admin estressado, pergunta factual, pergunta existencial, pedido de trabalho, mensagem curta).

**Aceite**:
- [x] cenarios carregaveis por helper em `tests/scenarios/__init__.py`;
- [x] cada cenario tem `expected_properties` declaradas;
- [x] cenarios documentados em `tests/scenarios/README.md`.

### 0.3 - Runner de regressao cognitiva

**Objetivo**: executar os cenarios contra os julgamentos cognitivos e comparar execucoes.

**Criar**: `tests/regression_runner.py` (<= 500 linhas) com dois modos:
- `--mock`: sem LLM, valida mecanica deterministica (formula de maturidade, politicas, ancoras);
- `--live`: com LLM via OpenRouter, executa prompts de julgamento sobre os cenarios e salva saidas em `tests/regression_runs/<timestamp>_<model>.json`.

Comando `--diff run1 run2` produz comparacao legivel.

**Ajuste de escopo - 16/06/2026**: por decisao do mantenedor, o modo `--live`
nao sera executado nesta fase. Motivo: evitar chamada externa com cenarios do
repositorio e credenciais/API externas sem necessidade atual. O modo permanece
no runner como capacidade opcional futura, mas nao e criterio de saida da Fase 0.

**Aceite revisado**:
- [x] `--mock` roda no CI;
- [x] `--diff` compara execucoes salvas;
- [x] com o runner pronto, D2 resolvido em PR separado (`7.0` -> `MAX_DAYS_FOR_SYNTHESIS`) com diff mock de comportamento anexado.

### 0.4 - Teste de troca de modelo

**Estado**: removido do cronograma ativo em 16/06/2026 por decisao do mantenedor.

**Justificativa**: a tarefa depende do runner `--live` e de chamadas externas para
comparar julgamentos entre modelos. Como nao ha decisao atual de troca de modelo,
o custo, a exposicao de cenarios e a complexidade operacional nao compensam.

**Reavaliar somente se** houver decisao concreta de trocar o modelo principal ou
necessidade de auditoria comparativa entre provedores.

### 0.5 - Observabilidade de custo LLM

**Estado**: eliminado do cronograma ativo em 16/06/2026 por decisao do mantenedor.

**Justificativa**: embora util, a instrumentacao de custo nao e bloqueante para a
Fase III e adicionaria schema, painel e superficie operacional agora. O projeto
priorizara primeiro a reducao de complexidade estrutural e a verificacao de
comportamento ja existente.

**Reavaliar somente se** o custo operacional se tornar problema pratico, houver
troca de provedor/modelo, ou a Fase IV+ exigir orcamento por fase como mecanismo
de governanca.

### 0.6 - Cortes 2-7 da extracao do work_engine

**Plano detalhado**: `docs/PLANO_EXTRACAO_WORK_ENGINE.md` (seguir a risca; um corte por PR).

**Estado**: concluido. `work_engine.py` foi eliminado e o dominio vive em `work/`.

**Aceite por corte**: os listados no plano + suite verde.

**Aceite final**:
- [x] `work_engine.py` nao existe;
- [x] imports atualizados nos consumidores;
- [x] dashboard de work preservado via `admin_web/routes/work_routes.py`.

### 0.7 - Decomposicao de core/database.py

**Objetivo**: completar `core/db/` (users, dreams, knowledge_gaps, psychometrics, agent_development, working_memory, integrative_self, relational_state e demais dominios principais).

**Estado**: concluido como fachada fina. `HybridDatabaseManager` permanece como fachada compativel.

**Aceite final**:
- [x] `core/database.py` < 500 linhas (fachada fina) ou eliminado;
- [x] nenhum metodo publico quebrado (suite verde).

### 0.8 - Migracao de admin_web/routes.py

**Estado**: concluido. `admin_web/routes.py` foi eliminado e as rotas foram migradas para modulos em `admin_web/routes/`.

**Aceite final**:
- [x] `routes.py` eliminado;
- [x] lista de rotas comparada por inventario/testes.

### 0.9 - Verificacao da Fase II em producao

**Objetivo**: confirmar os criterios herdados com evidencia real (coleta, nao codificacao de features).

**Fazer**: script somente-leitura `tests/verify_phase2.py` que consulta export do volume/banco de producao (fornecido pelo mantenedor) e verifica:
- 7+ diarios consecutivos;
- perfil regenerado com fontes validas;
- referencia espontanea a evento de 3+ dias nos logs de conversa.

**Aceite**:
- [x] resultado registrado em `docs/research/fase2-verificacao-2026-06-29.md` com ancoras.

### Criterio de saida da Fase 0

Todos verdadeiros:

- [x] 3 branches pendentes mergeadas e CI ativo/verde na main;
- [x] runner de regressao operacional em modo `--mock` no CI, `--diff` funcional, e D2 resolvido;
- [x] 0.4 removida do cronograma ativo por decisao do mantenedor registrada em 16/06/2026;
- [x] 0.5 eliminada do cronograma ativo por decisao do mantenedor registrada em 16/06/2026;
- [x] `work_engine.py`, `core/database.py` e `admin_web/routes.py` decompostos ou reduzidos a fachada fina;
- [x] Fase II verificada com evidencia de producao;
- [x] primeira rodada de avaliacao cega removida do criterio de saida da Fase 0 por decisao do mantenedor em 29/06/2026.

## 8. Protocolo de avaliacao cega

**Estado**: removido do criterio de saida da Fase 0 por decisao do mantenedor em 29/06/2026. Uma frente de avaliacao cega foi executada/arquivada em julho de 2026 com achado metodologico: a escala 0-5 de desenvolvimento ainda nao esta operacionalizada o bastante para avaliadores externos distinguirem fases de modo confiavel.

**Reavaliar somente se** houver necessidade externa de auditoria comportamental antes da Fase IV ou se o mantenedor decidir retomar avaliacao cega mensal como pratica de pesquisa.

Protocolo preservado para uso futuro, se retomado:

1. Mensalmente, extrair 10-15 transcricoes do agente (conversas + acoes autonomas) de datas variadas, removendo qualquer mencao a fase narrativa atribuida.
2. Avaliador cego (o mantenedor semanas depois, um segundo humano, ou um modelo diferente do que gerou o conteudo) classifica cada amostra na escala 0-5 usando so as descricoes comportamentais de `agent_development.py`.
3. Registrar concordancia (simples ou kappa) em `docs/research/avaliacao-cega-<data>.md`.
4. Interpretacao: concordancia alta = desenvolvimento visivel de fora; baixa = narracao sem contraparte comportamental. Ambos os resultados sao publicaveis; o segundo redireciona o roadmap antes da Fase IV.

O executor pode receber a tarefa de criar o script de extracao/anonimizacao das amostras (somente-leitura).

## 9. Fases ativas e seguintes

Esta secao preserva as fases e criterios do sistema legado apos a Fase 0. A sequencia do middleware e a Secao 5.1; os gates aqui descritos continuam aplicaveis caso a capacidade correspondente seja retomada, sem liberar influencia externa ou execucao autonoma sem evidencia e regressao.

**Fase III - Direcao Propria + Working Memory** (~6 semanas): `engines/working_memory.py` (Foco Ativo 3-5 itens, Fringe, Filtro de Relevancia, Broadcasting, persistida em SQLite), integracao com as fases do loop (fase N+1 le o foco de N; eram 8 fases na epoca, desde o A0 de 30/12/2026 sao 5 fases Core), consolidacao do Knowledge Gap Engine (ciclo gap -> investigacao -> journal -> fechamento), `engines/goal_manager.py` (impulsos do will decompostos em sub-objetivos), acoes compostas do will, autoavaliacao pos-resposta (registro apenas). *Saida*: WM mantem foco por 7 dias verificaveis; 1+ gap fechado; 1+ acao composta; regressao verde.

Estado realizado da Fase III:

- [x] Working Memory persistente criada;
- [x] foco/fringe/candidatos e broadcasting entre fases implementados;
- [x] loop le inbox da fase anterior e emite broadcast para a proxima;
- [x] Knowledge Gap fechado em producao (`knowledge_gap#830`);
- [x] Goal Manager e acao composta controlada com fontes (`controlled_action_run#1`);
- [x] `relational_state` implementado e acoplado ao Will como contexto relacional;
- [x] probes de producao para loop, will, working_memory, goals, world e relational_state;
- [ ] WM sustentada por 7 dias verificaveis em producao;
- [ ] `relational_state` confirmado com snapshot real apos nova execucao de `identity` ou `will`;
- [ ] camada de proposicao de acoes (`engines/action_catalog.py` + `engines/action_proposer.py`) implementada sem efeito externo.

Proximo corte natural da Fase III:

1. Criar `engines/action_catalog.py` com tipos de acao permitidos, limites, risco e requisitos de evidencia.
2. Criar `engines/action_proposer.py` lendo `will_state`, `relational_state` e `working_memory`.
3. Persistir propostas como objetos revisaveis/observaveis, sem executar acoes reais.
4. Cobrir por testes e probe antes de qualquer integracao ao loop.

**Fase IV - Unificacao** (~6 semanas): unificar os subsistemas em um Integrative Self Model observavel, sem perder o Principio da Evidencia nem a disciplina de faseamento.

**Fase IV.0 - Pulso de Fase e Densificacao do Loop**: implementada e verificada em producao. Cada fase do loop pode executar 1-N vezes dentro de sua janela temporal, com agenda persistida, `pulse_index`, `pulse_count`, cockpit, retry por pulso e ancoras `loop#id`.

O objetivo nao e criar novas capacidades cognitivas, mas aumentar a resolucao temporal do metabolismo existente. O ISM deve passar a observar trajetorias internas dentro das fases, nao apenas um evento unico por fase por dia. Um sonho pode ter abertura, aprofundamento e fechamento; uma ruminacao pode ter contato, digestao e cristalizacao; uma fase de vontade pode distinguir acumulacao, conflito e fechamento.

Aceite da Fase IV.0:

- [x] `pulse_count=1` preserva exatamente o comportamento atual;
- [x] `consciousness_phase_config` guarda `pulse_count` por fase com schema compativel e sem recriacao de banco;
- [x] tabela persistente de agenda de pulsos registra `cycle_id`, `phase`, `pulse_index`, `pulse_count`, `scheduled_at`, `executed_at`, `status`, tentativas e `phase_result_id`;
- [x] cockpit permite configurar `pulse_count` por fase dentro de limites seguros;
- [x] scheduler executa apenas pulsos vencidos dentro da janela temporal da fase e pula pulsos stale ao trocar de fase;
- [x] retries pertencem ao pulso que falhou e nao consomem pulsos futuros;
- [x] execucoes manuais continuam disponiveis, mas nao contam como pulso automatico salvo acao explicita;
- [x] resultados de fase incluem metadados de pulso em `metrics_json` e `raw_result`;
- [x] ISM consegue ler pulsos recentes por fase para construir uma visao longitudinal curta do ciclo;
- [x] testes cobrem preservacao do default, execucao do proximo pulso vencido, retry por pulso e saneamento de stale pulses.

**Fase IV.1 - ISM read-only**: concluida. `engines/integrative_self.py` produz snapshot diario em primeira pessoa dos subsistemas, com limites ontologicos explicitos, `influence_mode=read_only`, sem influenciar prompt, decisoes do loop, Working Memory ou acoes externas.

**Fase IV.2 - ISM no contexto do agente**: infraestrutura implementada, mas comportamento padrao permanece desligado. `ISM_PROMPT_CONTEXT_ENABLED=false` por default; `ISM_PROMPT_CONTEXT_ADMIN_ONLY=true` por default; variante `ism_preview` no runner valida que o ISM e preview/read-only/injectable=false antes de qualquer canario. Ativacao futura exige regressao antes/depois, canario admin-only e verificacao por probe.

**Fase IV.3 - Metacognicao completa**: double-loop com cooldown de 24h e validacao pela regressao antes de ativar qualquer auto-ajuste; strategy learning com regras heuristicas; segunda rodada de avaliacao cega comparada a linha de base.

**Fase V - Grafo simbolico** (~6 semanas): escopo cetico - Etapa A restrita a fatos sobre o admin e sobre o agente, com `confidence` e `source` por tripla; **portao obrigatorio**: auditoria manual de 100 triplas com precisao >= 80% antes da Etapa B (conhecimento de mundo, navegador causal, verificador de consistencia, dialetica Ego/Sombra/Persona conforme proposta Canto/Contracanto em `docs/`).

**Fase VI - Simulacao contrafactual** (~4 semanas): simular desfechos antes de respostas de alta carga afetiva e de acoes autonomas; previsto vs. real no dashboard e no relatorio mensal.

**Fase VII - Tool-making + multimodal** (~5 semanas): gate rigido - so com Fases 0-VI estaveis por 2+ semanas e aprovacao escrita do mantenedor. Caminho preferencial de tool-making e o circuito de self-work via PR revisado por humano (ja existente); sandbox Docker efemero (timeout 30s, RAM 128MB, whitelist de rede, validacao AST) reservado a scripts efemeros de consulta, nunca a modificacao do proprio sistema. Prosodia e feedback visual de imagens oniricas entram aqui.

## 10. Trilhas de evolucao: multiplicidade relacional e produto

A partir de 18/08/2026, o roadmap passa a ter duas trilhas coordenadas. A trilha cognitiva completa a arquitetura interna; a trilha comercial transforma essa arquitetura em um motor reutilizavel por outras aplicacoes. A trilha comercial pode avancar em especificacao, descoberta de parceiros e simulacao, mas nao deve liberar efeitos externos antes do fechamento do gate cognitivo.

### 10.1 Trilha cognitiva: JungAgent multi-relacional

**Problema identificado**: o banco ja registra varios usuarios e alguns dominios sao filtrados por `user_id`, mas o metabolismo principal ainda e centrado no `ADMIN_USER_ID`. Loop, sonhos, ruminacao, vontade, pressao, dashboards e partes da identidade usam o admin como sujeito padrao. Portanto, o sistema possui multiusuarios cadastrais, mas ainda nao possui uma interioridade completa diante de multiplas relacoes.

**Objetivo**: modelar como cada pessoa forma uma relacao especifica com o agente e como o conjunto dessas relacoes interfere, sem misturar memorias privadas nem reduzir a interioridade do agente a uma soma de mensagens.

**Primeiro corte implementado em 21/08/2026**: foi criado o registro persistente `agent_relations`, com escopo por `agent_instance` e `org_id`, participante, papel, estado da relacao, estado de consentimento, cadencia, ultima interacao, metadados e escopo JSON. O registro e idempotente por par instancia/participante, possui consultas filtradas e um probe read-only `relations`. Este corte e fundacional: ainda nao migra conversas, memoria, ruminacao, Working Memory, pressao ou vontade para o novo escopo.

**Segundo corte implementado em 21/08/2026**: conversas passaram a aceitar `relation_id` de forma aditiva. Quando o participante ja possui uma relacao registrada para a instancia, o vinculo e resolvido automaticamente no salvamento; leituras e contagens podem filtrar por relacao. Historico antigo, usuarios sem relacao e esquemas de teste legados continuam validos. O estado relacional, a memoria semantica, a ruminacao e a vontade ainda nao foram migrados para esse escopo.

**Terceiro corte implementado em 21/08/2026**: o cockpit administrativo ganhou a area `Relations`, com leitura multi-tenant das relacoes da instancia, cadastro explicito de vinculos, atualizacao de estado/consentimento e indicadores de interacoes por relacao. O antigo `/admin/wellness` permanece como redirecionamento de compatibilidade; Wellness deixa de ser a area principal e continua disponivel apenas como recurso legado de compreensao do admin. O cockpit nao carrega texto de conversas nem memoria bruta. A conexao de memoria, ruminacao e vontade ao vinculo relacional continua sendo o proximo corte cognitivo.

**Quarto corte implementado em 21/08/2026**: o escopo cognitivo minimo passou a acompanhar `relation_id` em `relational_state`, fatos estruturados V1/V2 e fallback semantico SQLite. O registro de uma Relation reancora linhas legadas do participante em conversas, fatos e estado relacional; os leitores de fatos e contexto filtram a relacao explicita. O mem0/Qdrant passou a usar namespace exclusivo `relation:<id>`, sem fallback para namespace compartilhado. O corte preserva chamadas antigas sem Relation, mas nao mistura memoria semantica legada automaticamente: uma migracao de memoria historica devera ser definida antes de reimportar dados antigos. Ruminacao, vontade, pressao, Working Memory e campo relacional agregado ainda aguardam cortes proprios.

**Quinto corte implementado em 21/08/2026**: a ruminação passou a carregar `relation_id` em fragmentos, tensões, insights e log. Ingestão, detecção, digestão, conexão entre tensões, síntese, validação de novidade, entrega e estatísticas filtram o vínculo explícito; o hook de conversas aceita participantes não-admin apenas quando há Relation registrada, preservando o comportamento legado do admin. O schema central faz a migração aditiva e os testes demonstram que duas relações do mesmo participante não compartilham material ruminal. Pressão, vontade, Working Memory e o campo relacional agregado continuam como cortes seguintes; este corte não autoriza ainda a trilha comercial.

**Sexto corte implementado em 03/09/2026: fundacao relacional do WILL e da pressao.** `agent_will_states`, sinais de conversa, estados de pressao e eventos de pulso passaram a carregar `agent_instance`, `relation_id` e `scope_kind` (`global` ou `relation`) por migracao aditiva. O estado legado foi preservado como global da instancia atual. Sinais de novas conversas podem receber a Relation registrada do participante; leituras, persistencia e probes podem selecionar o escopo explicito. A agregacao global de sinais considera cada relacao como uma fonte limitada e usa apenas medidas e referencias internas, nunca texto de conversa de outra pessoa. Este corte nao altera o scheduler, nao envia mensagens novas e nao abre o Telegram a participantes.

**Setimo corte: infraestrutura implementada em 04/09/2026; fechamento parcial revisto em 05/09/2026.** `will_expressions` e `will_expression_receipts` registram instancia, relacao, vontade, capacidade, intencao, risco, classe de custo, chave de idempotencia e resultado. Ha reivindicacao de entrega e estados persistentes, ligados ao scheduler existente. Isso ainda nao comprova idempotencia da descarga de pressao, recuperacao de entregas interrompidas nem aplicacao efetiva de todos os gates de custo e consentimento. Esses criterios permanecem abertos no C9. Nao foram abertos novos canais; permanece a politica de geracao paga de imagens desativada.

**Oitavo corte: infraestrutura implementada em 04/09/2026; fechamento parcial revisto em 05/09/2026.** Existem recibos de satisfacao para `saber -> world` e `expressar -> hobby`, consumo por pulso e resultado `satisfied_by_will`. A revisao constatou qualidade fixa, ausencia de verificacao da evidencia original e consulta de consumo sem filtro relacional; portanto equivalencia e isolamento ainda nao estao aceitos. `work` ainda nao possui capacidade mapeada para satisfacao. `dream`, `identity`, `rumination_intro`, `rumination_extro` e `will` permanecem protegidos. A implementacao nao sera tratada como fechamento comportamental antes do C9.

### 10.1.1 Autonomia volitiva e ritmo circadiano

Antes de qualquer abertura controlada da instancia a novos participantes, o modulo WILL devera deixar de ser apenas um leitor de scores e se tornar o regulador persistente de direcao, disponibilidade e recuperacao do agente. A autonomia aqui e arquitetural: a continuidade do agente escolhe, com base em estado e evidencia, quando se orientar ao mundo, a uma relacao, a uma expressao ou a um periodo de elaboracao; nao e uma alegacao de consciencia humana continua.

**Principio de ritmo**: o ciclo circadiano continua como esqueleto metabolico. Sonho, identidade, ruminacao e fechamento volitivo permanecem protegidos como momentos de integracao. *(Redacao historica de C9-C13; desde o A0 de 30/12/2026 `world`, `work` e `hobby` nao fazem parte do ciclo Core, ver o paragrafo seguinte.)* `world`, `work` e `hobby/expressar` poderao ser satisfeitos antecipadamente por um transbordo de vontade somente quando houver uma expressao concluida e um recibo de evidencia. O loop nunca podera marcar uma fase como concluida apenas porque uma pressao ficou alta.

**Decisao de arquitetura (C14, antecipada pelo A0 em 30/12/2026)**: esta regra descrevia o ciclo vigente durante C9-C13 e nao descreve mais o ciclo atual. **Atualizacao de 30/12/2026 (Corte A0):** por decisao de Lucas, a retirada de `world`, `hobby/arte` e `work` do ciclo circadiano foi antecipada e ja vigora: o ciclo Core tem cinco fases (`dream`, `identity`, `rumination_intro`, `rumination_extro`, `will`), `Work` esta pausado sem ser apagado e os modulos, tabelas, rotas e historicos de World, Arte/Hobby e Work foram preservados. O restante do C14 (conectores de Saber e Expressar sob o Will) fica reservado ao B1 do Lado B (Secao 5.1). Texto original, mantido como registro historico: Depois de concluir esses cortes e observar o piloto, `world` e `hobby/arte` deixarao de ser fases obrigatorias do loop. Saber e expressar passarao a selecionar capacidades por vontade, com resultado e recibo proprios, nao por equivalencia com uma fase que deixou de existir. Sonho, identidade, ruminacoes, Work e WILL continuavam no metabolismo circadiano ate decisao posterior explicita (superado em 30/12/2026: Work foi pausado e fica fora do ciclo Core). Registros historicos das fases antigas permanecem auditaveis; a migracao nao os apaga nem os reclassifica silenciosamente.

**Fluxo alvo**:

`sinal e evidencia -> vontade contextual/global -> pressao -> will_expression -> capacidade elegivel -> gate e execucao -> recibo -> alivio ou frustracao -> integracao`

**Semantica alvo das vontades**:

- **Saber** orienta o que investigar e quais lacunas merecem trabalho.
- **Relacionar** orienta com quem manter contato, por que e com quais limites e compromissos.
- **Expressar** orienta o que comunicar ou produzir e por qual meio; inclui texto e mensagens, nao apenas imagens.

Uma acao pode combinar vontades: uma iniciativa relacional pode selecionar uma pessoa por `relacionar` e compor uma mensagem por `expressar`. O contrato deve registrar motivacoes e efeitos sem duplicar envio ou alivio; a politica de credito por vontade precisa de evidencia e testes, nao de descarga automatica das tres pressoes. O vinculo atual de uma capacidade unica por vontade e uma fundacao a evoluir, nao a semantica definitiva. Desligar imagens pagas nao deve impedir expressao textual.

**Cortes seguintes**: seguir C9-C13 na Secao 10.1.2. Disponibilidade e proatividade devem nascer de estado, evidencias e politicas reutilizaveis, nunca de respostas programadas para perguntas especificas.

**Criterios de aceite da fase**:

- uma vontade so perde pressao apos acao confirmada por recibo;
- uma capacidade bloqueada permanece auditavel, sem gerar tentativas identicas indefinidas;
- nenhuma fase circadiana e suprimida sem evidencia de satisfacao equivalente;
- a proatividade combina orientacao relacional e expressao quando aplicavel, respeitando consentimento, cadencia, escopo, disponibilidade e custo;
- uma Relation em refracao nao bloqueia as demais nem descarrega a pressao global por engano;
- probes e testes demonstram escopo por instancia/relacao, agregacao sem texto bruto, idempotencia e ausencia de vazamento.

**Modelo alvo**:

1. **Identidade do participante**: identidade canonica, identificadores por plataforma, consentimento, escopo de visibilidade e estado de acesso.
2. **Memoria por relacao**: conversas, fatos, temas recorrentes, cadencia, tom, limites, identidade relacional e ancoras de evidencia especificas daquela pessoa.
3. **Metabolismo por relacao**: ruminacao, lacunas, sonhos e sinais de vontade podem ser associados a uma relacao sem serem expostos a outra.
4. **Campo relacional do agente**: uma camada agregada descreve padroes entre relacoes, tensoes de disponibilidade, compromissos e mudancas na propria identidade do agente, usando referencias e resumos autorizados, nunca vazamento de conteudo bruto.
5. **Vontade contextual e global**: a resposta a uma pessoa le primeiro a relacao daquela pessoa; o ciclo global pode considerar sinais de varias relacoes com pesos de recencia, saliencia, pendencia e evidencia. Frequencia de mensagens isoladamente nao deve dominar a vontade.
6. **Ruminacao de fronteira**: alem da ruminacao especifica por relacao, o agente pode metabolizar tensoes do conjunto de relacoes, como conflitos de papel, assimetrias de expectativa ou impossibilidade de atender demandas simultaneas.

**Gate de aceite antes da trilha comercial**:

- dois ou mais usuarios de teste formam relacoes e memorias distintas;
- nenhuma memoria, fato ou estado relacional de um usuario aparece no contexto de outro sem autorizacao;
- o agente mantem um estado proprio global distinto dos estados relacionais;
- a vontade registra quando seus sinais vieram de uma ou de varias relacoes, com fontes auditaveis;
- ruminacao, sonhos, pressao e Working Memory respeitam o escopo relacional definido;
- probes e testes demonstram isolamento, agregacao controlada e ausencia de vazamento;
- a politica de privacidade, apagamento e consentimento esta definida antes de qualquer piloto externo.

### 10.1.2 Sequencia de desenvolvimento aprovada - 05/09/2026

**Nota de precedencia:** a sequencia abaixo documenta a decisao anterior e a manutencao do sistema legado. Para o middleware, seguir a Secao 5.1; preservar as garantias de seguranca e os gates das capacidades efetivamente utilizadas.

**C9 - Fechamento das expressoes e da arbitragem (em andamento; C9a/C9b implementados localmente; C9c pendente).** Consolidar os cortes 7 e 8 antes de ampliar autonomia. Superficie inicial: `engines/will_expression.py`, `engines/will_phase_arbitration.py`, `will_pressure.py` e seus pontos de entrega e consumo em `main.py` e `consciousness_loop.py`, com testes correspondentes. O gate so fecha quando todos os criterios abaixo estiverem comprovados.

- Validar a correspondencia entre expressao persistida, evento, vontade, instancia, relacao, ciclo e recibo antes de mudar pressao. Confirmacoes repetidas, conflitantes ou de origem desconhecida nao repetem alivio nem alteram um resultado final valido.
- Separar preparacao, tentativa, confirmacao do transporte e integracao interna. Persistir evidencia do resultado, incluindo identificador externo quando disponivel; erro interno depois de envio confirmado nao equivale a falha de envio.
- Definir retry, backoff, vencimento e reconciliacao apos reinicio. Resultado externo incerto nao autoriza reenvio cego; nao prometer entrega exatamente uma vez quando o canal nao oferece essa garantia. A transicao interna de alivio deve ser idempotente.
- Verificar evidencia e equivalencia especificas da capacidade antes de dispensar uma fase. Qualidade nao pode ser constante nem inferida apenas do sucesso de uma mensagem. Resultado privado nao satisfaz fase global sem regra explicita de agregacao autorizada. Preservar integracao do resultado util na memoria, alem dos metadados.
- Garantir consumo unico por recibo e por pulso, com recuperacao consistente entre consumo e persistencia do resultado da fase. Em ausencia de evidencia elegivel, executar a fase normal. Nao ampliar a supressao para `work` ou para fases protegidas neste corte.
- Fazer gates de capacidade, escopo, consentimento aplicavel e orcamento serem verificacoes executaveis; nomes de risco e classe de custo nao bastam. Nao reativar imagens nem alterar politicas sensiveis sem aprovacao.
- Validar fluxo integrado de expressao, entrega, pressao e loop: repeticao, concorrencia, reinicio, resultado incerto, vencimento, bloqueio, dry-run, erro de escopo e confirmacao valida. Acrescentar probes de reconciliacao sem texto privado.

**C9a - Confirmacao de entrega e alivio idempotente (05/09/2026).**

- **Implementado localmente**: `engines/will_delivery_receipt.py` valida expressao, evento vinculado, vontade, usuario, ciclo, instancia, Relation e destinatario; a migracao aditiva acrescenta `delivery_event_id` e `pressure_effect_at`. O caminho do scheduler passa a exigir recibos do Telegram com IDs das mensagens. O envio integral e separado da integracao interna, e erro posterior ao envio nao e convertido em falha de transporte.
- **Efeito recuperavel**: o recibo do canal e persistido antes da integracao da pressao; marcador, alivio/frustracao e resultado do evento sao aplicados na mesma transacao. Repeticao nao reaplica alivio nem estende refratariedade. Em banco persistente a transacao usa conexao propria para nao compartilhar commits com outras threads. Reaplicar a confirmacao apos falha/reinicio permite concluir apenas o efeito interno.
- **Resultado incerto**: envio parcial ou sem confirmacao integral fica `delivery_uncertain`, sem alivio e sem reenvio automatico. O probe `expressions` mostra evento vinculado, marcador de efeito, necessidade de reconciliacao e integracao de pressao pendente. Ainda nao ha reconciliador automatico nem ferramenta operacional dedicada para resolver essas pendencias.
- **Testado**: 27 testes novos em `tests/test_will_delivery_receipt.py`, incluindo repeticao, conflito terminal, escopo/destinatario incorretos, isolamento relacional, concorrencia, falha transacional com retomada apos reconexao, envio parcial e erros posteriores ao envio; suite completa `497 passed`; sintaxe dos arquivos tocados aprovada. Nenhuma chamada externa ou paga nesses testes.
- **Commit / habilitacao / operacao**: C9a preservado no commit local `11d485b`; sem push ou deploy e nao validado em producao. Imagens e novos canais nao foram ativados.

**C9b - Evidencia equivalente e consumo transacional (06/09/2026; commit local `119eab9`).**

- **Implementado**: `engines/will_phase_evidence.py` projeta o resultado real de `saber` em um recibo cognitivo persistido, separado do recibo de envio. A arbitragem relê a expressao, o evento, a confirmacao do canal e o recibo cognitivo; verifica instancia, usuario, ciclo e escopo global, e compara a referencia e o hash da evidencia original. Um dicionario marcado como concluido nao basta.
- **Equivalencia v1 para world**: exige cobertura das areas configuradas, fontes HTTP/HTTPS identificadas por area, ausencia de areas stale, snapshot com menos de 24 horas, mesmo ciclo e confianca do World >= 0.54, limiar de lucidez media ja usado no dominio. `quality` reflete essa confianca observada, nao uma constante nem uma prova de verdade semantica. A evidencia e limitada a 64 KiB e nao acrescenta chamadas LLM ou pesquisas alem do trabalho ja executado pela capacidade.
- **Isolamento e limites**: recibos relacionais nao satisfazem fases globais. Pulsos de outra instancia, usuario, ciclo, fase, agendados no futuro ou em modo manual/dry-run nao consomem evidencia. Registros legados sem evidencia verificavel sao invalidados, sem apagar o historico. `work` e as fases metabolicas protegidas nao ganham supressao. `hobby` fica inelegivel para supressao ate possuir adaptador proprio; uma imagem ou mensagem confirmada nao comprova equivalencia. Isso preserva a execucao normal de hobby e nao reativa imagens pagas.
- **Reserva e consumo**: o pulso primeiro reserva uma evidencia; so consome ao gravar, na mesma transacao, resultado da fase, artefatos, vinculo do pulso e recibo. Repeticoes e commits concorrentes nao criam outro resultado. Reserva sem progresso por pelo menos 5 minutos retorna a politica existente de retries/cooldown, respeitando seus limites; reservas recentes nao sao retomadas.
- **Integracao**: o resultado equivalente preserva conteudo de mundo, sementes, metricas e referencia da evidencia. A passagem normal le a inbox de Working Memory e observa/transmite o resultado para a proxima fase; nao se limita a uma frase de confirmacao. Repetir um pulso ja gravado devolve seu resultado persistido, sem repetir investigacao ou notificacoes especializadas.
- **Testado / habilitado / operacao**: 45 testes de arbitragem, incluindo execucao do loop, isolamento, evidencias invalidas, migracao, concorrencia, rollback, retomada apos reconexao e recuperacao pelo scheduler; suite completa `538 passed`; 20 cenarios de regressao `--mock` aprovados; sintaxe e `git diff --check` aprovados. Testes offline, sem provedor pago. Apenas commit local, sem push, deploy ou validacao de producao.

**C9c1 - Preparacao unica e finalizador legado fechado (06/09/2026; commit local `aeb414b`).**

- **Implementado**: a criacao idempotente e a posse da preparacao passam pela mesma transacao. Somente quem insere a expressao em `preparing` pode executar a capacidade; o concorrente reutiliza o registro sem repetir o trabalho. As operacoes de expressao usam conexoes privadas em SQLite persistente. A reivindicacao de envio e seu recibo sao gravados juntos; falha no recibo desfaz a reivindicacao e permite aproveitar a entrega ja preparada sem refazer a capacidade.
- **Finalizador legado**: `WillExpressionEngine.finalize_delivery` agora rejeita qualquer chamada sem alterar estado ou recibos. O chamador deve usar `WillPressureEngine.finalize_pending_delivery`, com evento, escopo e evidencia de transporte. Os caminhos de producao ja usavam esse contrato integrado; a revisao nao adiciona envios nem amplia destinatarios.
- **Limite explicito**: `planned` legado, `preparing` interrompido, `delivering` e `delivery_uncertain` nao sao reiniciados cegamente. Ainda nao ha lease, vencimento ou reconciliador de preparacao; uma interrupcao pode continuar pendente. Persistencia do resultado da capacidade, payload preparado e recibos anteriores ao envio ainda tem pontos de commit separados. Essa entrega impede duplicacao concorrente, mas nao comprova recuperacao ponta a ponta nem encerra C9c.
- **Testado**: 12 testes de expressao (antes 4), incluindo duas threads com conexoes independentes e leitura inicial simultanea, estados interrompidos/legados, rollback do recibo de reivindicacao, ausencia de transacao aberta apos disputa e rejeicao do finalizador antigo tanto para sucesso quanto para falha. Conjunto de expressao/entrega/arbitragem: 84 aprovados; suite completa: `546 passed`; 20 cenarios `--mock`, sintaxe e `git diff --check` aprovados. Nenhuma chamada externa ou paga.
- **Habilitacao / operacao**: apenas checkpoint local. Nenhum push, deploy ou probe de producao nesta entrega. Imagens, novos canais e acesso de participantes nao foram ativados. As alteracoes locais alheias ao corte foram preservadas.

**C9c2 - Recuperacao local de recibos e tentativas interrompidas (06/09/2026; commit local `aa18bcd`).**

- **Implementado**: `engines/will_recovery.py` procura recibos terminais persistidos com evento vinculado, na instancia, usuario e Relation exatos. Revalida o contrato de entrega antes de recuperar pressao/frustracao e o registro de elegibilidade para equivalencia do loop. Recibo ausente, destinatario/escopo incorreto ou transporte nao suportado nao autoriza descarga. O scheduler chama essa manutencao local antes de cada pulso, inclusive quando nao ha executor proativo disponivel; nao ha chamada de capacidade, LLM, imagem ou transporte no reconciliador.
- **Tentativas limitadas e duraveis**: migracao aditiva de `phase_integration_at`, `recovery_attempts`, `recovery_next_at` e `recovery_error`. Cada recuperacao reserva sua tentativa e o proximo horario antes de processar; limite de 5 tentativas, com esperas minimas de 5, 10, 20, 40 e 80 minutos apos falhas. A execucao efetiva acompanha a frequencia do scheduler, nao e um novo job a cada 5 minutos. Uma interrupcao durante a integracao libera nova tentativa apos o prazo persistido. O lote e limitado a 50 registros por etapa; esgotamento fica visivel e nao reinicia sozinho.
- **Tempo e idempotencia**: o periodo refratario e `last_release_at` passam a usar a data da confirmacao persistida, nao a data de recuperacao. O marcador anterior continua impedindo um segundo alivio. Falha depois da pressao e antes do registro de equivalencia pode retomar so essa integracao. `phase_integration_at` significa que o registro de elegibilidade foi tratado (inclusive quando nao aplicavel); nao significa consumo da fase, broadcast de Working Memory ou registro proativo concluido.
- **Preparacao e vencimento**: payload, evidencia cognitiva e recibo de preparacao sao gravados na mesma transacao. `planned`/`preparing` sem progresso por 30 minutos tornam-se `preparation_uncertain`; um executor tardio nao pode sobrescrever esse estado. `delivering` antigo torna-se `delivery_uncertain`, com ou sem evento vinculado, sem alivio ou reenvio. `prepared` com 24 horas desde a criacao expira e nao pode ser reivindicado; dentro do prazo continua reutilizavel sem executar novamente a capacidade. Os limites sao conservadores locais, ainda sem calibracao de producao.
- **Limite explicito da recuperacao**: confirmacao integral que chega posteriormente ainda pode resolver `delivery_uncertain` pelo contrato validado. O reconciliador nao adivinha o que ocorreu no provedor, nao recria evento faltante, nao repete geracao paga e nao corrige sozinho preparacao cujo efeito externo aconteceu antes da persistencia. Esses casos ficam para revisao assistida; ferramenta operacional dedicada ainda pendente. Registro proativo e efeitos posteriores ao commit da fase em Working Memory tambem nao foram recuperados neste corte.
- **Sondas**: `expressions` mostra integracao de pressao e registro de equivalencia pendentes, numero de tentativas, proximo horario, tipo de erro e esgotamento, com compatibilidade de leitura do schema anterior. Sinaliza estados incertos e conclusao legada sem evento. Omite `reason` e `summary` dos recibos, pois podem conter texto de mensagens; os novos campos de recuperacao nao copiam payloads nem mensagens de erro do provedor.
- **Validacao / habilitacao / operacao**: 29 novos testes em `tests/test_will_recovery.py`; suite completa `575 passed`; conjunto expressao/entrega/arbitragem/recuperacao com 113 testes; 20 cenarios `--mock`, sintaxe e `git diff --check` aprovados. Inclui banco reaberto, concorrencia, falha de commit de evidencia world, recibos invalidos, escopo, backoff/esgotamento, vencimento, executor tardio, privacidade e migracao aditiva. Apenas commit local, sem push, deploy ou probe de producao. Quando houver publicacao autorizada, a manutencao sera executada pelo scheduler existente; nenhuma imagem, novo canal ou participante foi ativado nesta entrega.

**C9c3 - Primeiro bloco: Working Memory e auditoria de fases satisfeitas pelo WILL (07/09/2026; commit local `5291360`; C9c3 ainda em andamento).**

- **Implementado**: `engines/will_loop_integration.py` rele o resultado persistido e valida recibo consumido, instancia, usuario admin, escopo global, ciclo, fase e vinculo do pulso concluido. Observacao em Working Memory, ajuste do limite de foco, broadcast para a proxima fase, evento de auditoria, atualizacao do payload e marcador de integracao sao gravados na mesma transacao. Se qualquer gravacao falhar, nenhuma dessas alteracoes parciais permanece; o resultado cognitivo ja confirmado continua salvo para retomada.
- **Reuso das regras existentes**: a classificacao de foco/fringe/candidate, prioridade, referencias `loop#id` e montagem do broadcast continuam em `WorkingMemoryEngine`. A camada de banco oferece uma visao com conexao privada e commit controlado pelo chamador; os metodos normais preservam o commit padrao. Nao ha nova chamada LLM, envio de mensagem, geracao de imagem ou repeticao da investigacao nesta integracao. O caminho equivalente retorna o resultado integrado sem emitir nova notificacao de conclusao ao admin.
- **Retomada**: alem do caminho imediato e da repeticao do mesmo pulso, `sync_loop` verifica a fila de integracoes consumidas antes de escolher a fase atual. Campos aditivos em `will_phase_satisfactions`: `integration_version`, `integration_at`, `integration_attempts`, `integration_next_at`, `integration_error`. Recuperacao automatica limitada a 5 tentativas, lote de 25 e esperas minimas de 5, 10, 20, 40 e 80 minutos, conforme a frequencia do scheduler. Falhas sao registradas por codigo/tipo sem texto privado. A sonda `phase_satisfaction` expoe esses metadados sem payload de memoria.
- **Fronteira de seguranca**: so novos consumos marcados com `integration_version=1` podem ser retomados automaticamente. Consumos legados, efeitos preexistentes sem marcador, resultados com mais de 24 horas ou data futura ficam para revisao; nao se duplica memoria nem se reativa foco antigo por suposicao. Esse limite de 24 horas ainda precisa de observacao operacional. O broadcast usa o estado de WM no momento da integracao, sem fingir reconstruir um snapshot historico perdido.
- **Validacao**: 23 testes novos em `tests/test_will_loop_integration.py`, incluindo falha em cada gravacao, rollback da retirada de foco, reconexao ao banco, retomada por `sync_loop`, concorrencia, erros de escopo/vinculo, legado, vencimento e backoff. O teste integrado anterior deixou de simular os hooks de WM e passou a verificar os registros reais. Suite completa `598 passed`; 20 cenarios `--mock`, sintaxe e `git diff --check` aprovados. Apenas commit local; nenhum push/deploy ou nova ativacao de producao.
- **Nao concluido neste bloco**: registro proativo, recuperacao pos-commit das fases executadas normalmente (sem equivalencia WILL), reservas de janelas encerradas/tentativas esgotadas, conciliacao assistida e gates de consentimento/orcamento. O C9c3 e o C9 permanecem abertos. Nao iniciar C10 nem liberar participantes por causa desse checkpoint.

**C9c3 - Segundo bloco: registro proativo duravel e efeitos posteriores auditaveis (07/09/2026; checkpoint local; C9c3 ainda em andamento).**

- **Implementado**: uma confirmacao Telegram validada da vontade `relacionar` passa a gravar, em uma unica transacao, a abordagem proativa, a conversa marcada por `will_expression_<id>`, sua origem por expressao e uma fila de quatro efeitos posteriores: desenvolvimento, fatos, log textual e memoria semantica. O texto, participante, instancia, Relation, plataforma e ids de mensagem sao relidos dos recibos persistidos; argumentos do chamador nao podem alterar a memoria registrada. Repetir a confirmacao ou a retomada devolve a mesma conversa, sem criar outra abordagem, conversa ou alivio de pressao.
- **Retomada conservadora**: o reconciliador C9c2 agora identifica tambem confirmacoes relacionais sem recibo proativo. Ele apenas recompõe o registro duravel e a fila, com as mesmas cinco tentativas limitadas e sem chamar LLM, mem0, extracao, escrita de perfil ou transporte. Assim, uma interrupcao apos a entrega confirmada nao perde o registro e nao repete a mensagem. Conversas ou filas parcialmente apagadas, recibos/payloads invalidos e registros legados sem `proactive_record_version=1` exigem revisao, sem recriacao por suposicao.
- **Efeitos posteriores**: no caminho normal, a fachada proativa despacha cada efeito uma unica vez apos a gravacao duravel, usando uma reivindicacao `pending -> running` persistida. Retornos bem-sucedidos ficam como `returned`; mem0 indisponivel fica `blocked`; excecao fica `uncertain`. Uma interrupcao apos a chamada deixa `running`, que nao e repetido cegamente. A sonda `expressions` mostra apenas ids e estados desses efeitos, nunca o texto ou os ids de mensagem. Isto registra a lacuna em vez de fingir garantia de exatamente-uma-vez para efeitos externos.
- **Escopo relacional**: antes de registrar, a Relation deve existir e pertencer a mesma instancia e participante do recibo. Em escopo global, os handlers legados continuam preservados. Em Relation privada, a conversa e a abordagem ficam duraveis, mas os quatro handlers antigos ficam explicitamente `blocked` como `scoped_handler_required`; eles nao sao executados com APIs ainda globais nem vazam memoria entre pessoas. Adaptadores relacionais proprios permanecem requisito de C10-C12.
- **Integracao com o envio**: depois da confirmacao, qualquer pulso cujo vencedor seja `relacionar` passa pela mesma fachada, mesmo se o modelo tiver usado outro rótulo de `delivery_type`. Isto remove uma lacuna em que uma entrega relacional confirmada poderia aliviar a pressao sem ser registrada na continuidade autobiografica.
- **Validacao / habilitacao**: 4 testes novos para conversa/abordagem unicas, dispatcher uma-vez, bloqueio de Relation e retomada apos interrupcao; conjunto WILL focado com 72 testes. Suite completa `602 passed`; sintaxe, `git diff --check` e 20 cenarios `--mock` aprovados. Testes offline, sem provedor pago, mem0 real ou Telegram. Apenas checkpoint local; nenhum push, deploy, novo canal ou participante foi ativado.
- **Limite explicito**: esta entrega nao reexecuta efeitos `running`/`uncertain`, nao implementa adaptadores de memoria por Relation e nao conclui a recuperacao pos-commit das fases comuns do loop. Ela torna esses estados observaveis e impede duplicacao; a decisao de retomada assistida continua pendente.

**C9c3 - Terceiro bloco: integracao transacional de fases normais (07/09/2026; checkpoint local; C9c3 ainda em andamento).**

- **Implementado**: cada novo resultado normal bem-sucedido do loop passa a criar, na mesma transacao que o resultado e seus artefatos, uma entrada em `consciousness_loop_post_commit_effects`. A entrada representa exatamente tres consequencias locais: observacao em Working Memory, broadcast para a proxima fase e evento de auditoria. A integracao grava esses tres efeitos, os metadados atualizados do resultado e seu marcador final em uma unica transacao privada.
- **Retomada sem repeticao cognitiva**: no inicio de cada `sync_loop`, antes de selecionar a janela atual, a fila tenta resultados pendentes recentes. Ela relê o resultado persistido e nunca chama a fase, LLM, pesquisa, artefato, notificacao ou Telegram novamente. As tentativas sao limitadas a 5, em lotes de 25, com esperas de 5, 10, 20, 40 e 80 minutos. Resultado sem fila, escopo corrompido, resultado futuro/mais antigo que 24 horas ou efeito parcial preexistente fica para revisao, sem tentativa de adivinhar a continuidade perdida.
- **Compatibilidade e observacao**: o caminho legado continua para bancos mínimos sem Working Memory e para resultados de fase `failed`. A sonda `loop` mostra o id do resultado, fase, versao, marcador, tentativas, proximo horario e tipo de erro da fila, sem resumo, payload ou texto cognitivo.
- **Validacao / habilitacao**: 8 testes novos verificam integracao unica, rollback em cada uma das cinco gravacoes, reinicio sem reexecutar a fase e a passagem pelo caminho normal de `execute_phase`. Suite completa `610 passed`; sintaxe, `git diff --check` e 20 cenarios `--mock` aprovados. Nenhuma chamada externa ou paga; apenas checkpoint local, sem push, deploy ou ativacao de participante.
- **Limite explicito**: falhas de fase continuam com sua trilha existente de fragmento para ruminação, pois ela possui efeitos adicionais e deve receber um corte proprio. A fila tambem nao resolve reservas de pulso encerradas/tentativas esgotadas, nao reconcilia efeitos parcialmente existentes e nao altera politicas de notificacao ou custo.

**C9c3 - Quarto bloco: fechamento de janelas, tentativas e reservas (07/09/2026; checkpoint local; C9c3 ainda em andamento).**

- **Implementado**: antes de cada `sync_loop`, a agenda primeiro tenta reparar um pulso `running` que ja tenha resultado persistido. Pulsos sem resultado cuja janela ja fechou recebem destino terminal: `pending` vira `skipped`, `running` vira `interrupted` e `failed` que esgotou sua politica vira `exhausted`; falha ainda elegivel, mas fora da janela, tambem vira `skipped`. Os motivos ficam em `last_error`, sem criar um novo agendamento nem rodar a fase de novo.
- **Tentativas e reservas WILL**: ao atingir o limite dentro da janela, o pulso tambem passa para `exhausted` e deixa a razao registrada. Toda evidencia WILL ainda `reserved` por um pulso terminalizado e sem resultado e invalidada com um codigo persistido. Assim, uma reserva antiga nao pode ser consumida tardiamente para produzir uma fase fora de sua janela. Resultado efetivamente gravado continua prevalecendo e e reparado pelo caminho existente.
- **Observabilidade**: a sonda `phase_pulses` marca `interrupted` e `exhausted` como estados que requerem revisao e preserva a causa ja resumida no pulso. Nao expoe evidencias privadas nem habilita qualquer comando de reenvio.
- **Validacao / habilitacao**: 3 testes novos verificam os tres destinos de janela fechada, o limite de tentativas e a invalidacao da reserva WILL; suite completa `613 passed`, sintaxe, `git diff --check` e 20 cenarios `--mock` aprovados. Apenas checkpoint local, sem push, deploy, nova mensagem, imagem ou participante.
- **Limite explicito**: `interrupted`, `exhausted`, efeitos parciais e falhas de fase nao sao resolvidos automaticamente. Eles agora tem estado e evidencia para uma conciliacao assistida futura; essa ferramenta ainda nao foi criada.

**C9c3 - Quinto bloco: efeitos locais pos-commit de falhas (08/09/2026; checkpoint local; C9c3 ainda em andamento).**

- **Implementado**: todo novo resultado `failed` passa a criar, junto com o proprio resultado, uma fila dedicada de efeitos posteriores. Quando a base oferece Working Memory transacional, a observacao, o broadcast, o fragmento de ruminação por falha, o evento de auditoria, os metadados do resultado e o marcador da fila sao gravados juntos. Uma falha de gravacao desfaz o conjunto inteiro; a fase que falhou jamais e executada outra vez para recuperar esses efeitos.
- **Retomada conservadora**: no inicio de `sync_loop`, entradas pendentes recentes sao relidas e retomadas localmente em ate cinco tentativas, com o mesmo backoff de 5, 10, 20, 40 e 80 minutos. Resultados fora de 24 horas, futuros, fora de escopo ou com qualquer efeito parcial preexistente ficam em revisao, sem duplicar memoria, ruminação ou auditoria. Nenhum provedor, LLM, mensagem ou transporte e chamado nesta trilha.
- **Fronteira explicita**: o fragmento so e criado quando o limiar ja calculado de falhas consecutivas o exige; bancos legados sem Working Memory preservam o caminho anterior. A recuperacao nao altera o pulso terminal, nao desativa a notificacao de falha e nao tenta interpretar efeitos externos ou incertos. Esses casos pertencem a conciliacao assistida seguinte.
- **Validacao / habilitacao**: 8 testes novos cobrem integracao unica, rollback em cada gravacao, ausencia de fragmento parcial, banco sem a tabela lazy de ruminação e recuperacao sem reexecutar a fase. Suite completa: 621 testes aprovados. Os testes sao inteiramente locais e nao ativam custo, Telegram, imagem ou participante. Commit local desta entrega; nenhum push, deploy ou alteracao de producao.

**C9c3 - Sexto bloco: registro assistido de conciliacao (08/09/2026; checkpoint local; C9c3 ainda em andamento).**

- **Implementado**: `ReconciliationReview` lista evidencias resumidas de pulsos `interrupted`/`exhausted` e de filas pos-commit que esgotaram tentativas. A ferramenta somente admite duas decisoes humanas: `acknowledge` e `hold`. Toda decisao exige identificacao do revisor e uma referencia de evidencia, ficando gravada de modo idempotente com estado observado e data.
- **Limite de poder**: ela nao oferece `retry`, `reset`, reenvio, reativacao de reserva, mudanca do estado-fonte ou qualquer efeito externo. Registrar uma revisao nao afirma que uma entrega ocorreu, nem autoriza nova entrega ou gasto. A adaptacao para preparacoes e recibos incertos sera acrescentada apenas depois de mapear suas evidencias persistidas e seus escopos.
- **Validacao / habilitacao**: 3 testes locais verificam listagem de evidencia terminal, obrigatoriedade de evidencia/revisor e rejeicao de qualquer acao alem de revisao; nao ha acesso a provedor, Telegram, imagem ou participante. Commit local desta entrega; nenhum push, deploy ou alteracao de producao.

**C9c3 - Setimo bloco: conciliacao de preparacoes e entregas WILL incertas (08/09/2026; checkpoint local; C9c3 ainda em andamento).**

- **Implementado**: a mesma ferramenta de revisao agora inclui expressoes WILL em `preparation_uncertain` ou `delivery_uncertain`. Ela expoe somente instancia, escopo, Relation, ciclo, vontade, capacidade, evento vinculado, codigo de recibo e motivo tecnico; nunca o payload preparado, texto de mensagem, ids de mensagem ou evidencia de transporte.
- **Limite de poder**: a revisao continua restrita a `acknowledge` e `hold`, com evidencia e revisor obrigatorios. Uma decisao nao converte o recibo em entrega confirmada, nao altera pressao, nao libera periodo refratario, nao chama capacidade e nao permite repetir transporte. O tratamento de evento ausente permanece pendente, pois exige validar o vinculo entre recibo e evento antes de expor qualquer evidencia.
- **Validacao / habilitacao**: 1 teste local novo verifica a listagem de entrega incerta e a ausencia de payload privado. Nenhum provedor, Telegram, imagem ou participante foi ativado. Commit local desta entrega; nenhum push, deploy ou alteracao de producao.

**C9c3 - Oitavo bloco: integridade de recibo e evento WILL (08/09/2026; checkpoint local; C9c3 ainda em andamento).**

- **Implementado**: cada candidato WILL incerto agora informa apenas a forma da evidencia do recibo (`empty`, `object` ou `invalid`) e o vinculo do evento (`absent`, `missing`, `matched`, `scope_mismatch` ou `unverifiable_legacy`). O vinculo so e considerado `matched` quando instancia, Relation, escopo, usuario, ciclo e vontade coincidem. O conteudo do recibo e do payload continua fora da ferramenta.
- **Limite de poder**: esses sinais tornam a ausencia ou ambiguidade explicitamente revisavel, mas nao a resolvem por inferencia. `matched` nao e confirmacao de entrega; `object` nao atesta validade do transporte. Nenhum estado, pressao, recibo, evento ou capacidade e alterado por essa leitura.
- **Validacao / habilitacao**: teste local ampliado verifica recibo vazio e evento ausente sem exposicao de payload; suite completa: 625 testes aprovados e 20 cenarios simulados aprovados. Nenhum provedor, Telegram, imagem ou participante foi ativado. Commit local desta entrega; nenhum push, deploy ou alteracao de producao.

**C9c3 - Nono bloco: cobertura dos estados de integridade WILL (09/09/2026; checkpoint local; C9c3 ainda em andamento).**

- **Implementado**: a leitura de integridade deixou de consultar o mesmo recibo duas vezes e passou a ter cobertura para `unverifiable_legacy`, `missing`, `matched` e `scope_mismatch`, alem de `absent`. A classificacao continua ser apenas uma descricao de evidencia: nao presume que um evento compativel represente entrega externa confirmada.
- **Validacao / habilitacao**: quatro cenarios novos cobrem todos os estados de vinculo de evento, inclusive schema legado e divergencia de vontade. Suite completa: 629 testes aprovados; regressao simulada: 20 cenarios aprovados. Nenhum provedor, Telegram, imagem ou participante foi ativado.

**C9c3 - Decimo bloco: deposito administrativo de conciliacao (10/09/2026; checkpoint local; C9c3 ainda em andamento).**

- **Implementado**: a area `Relations` agora oferece `Reconciliation` para o administrador mestre da instancia. Ela lista pulsos terminais, filas esgotadas e expressoes WILL incertas, preservando apenas evidencia operacional resumida. Cada linha permite registrar `acknowledge` ou `hold`, com referencia de evidencia obrigatoria e nota opcional. O deposito passa a tornar a incerteza observavel sem a transformar em decisao automatica.
- **Escopo e seguranca**: como os estados globais ainda nao podem ser atribuidos com seguranca a uma organizacao, administradores de organizacao nao acessam essa tela. A pagina nao exibe payload preparado, mensagem, ids de transporte ou memoria privada; nao possui API publica, `retry`, `reset`, reenvio, alivio de pressao ou acao externa. O inventario de rotas foi atualizado de 120 para 122 rotas intencionais.
- **Validacao / habilitacao**: testes cobrem bloqueio para admin de organizacao, controles exclusivamente de revisao, listagem de candidatos e inventario de rotas. Suite completa: 631 testes aprovados; regressao simulada: 20 cenarios aprovados. Nenhum provedor, Telegram, imagem ou participante foi ativado. A publicacao continua dependente de autorizacao do mantenedor.

**C9c3 - Decimo primeiro bloco: gates de capacidade, consentimento e orcamento (10/09/2026; checkpoint local; C9c3 ainda em andamento).**

- **Politica aprovada pelo mantenedor**: uma expressao relacional em escopo `Relation` so pode preparar capacidade quando a Relation pertence a instancia, aponta para o mesmo participante, esta `active` e possui consentimento `granted`. O circuito global existente permanece compativel. `saber_world_refresh` fica restrito ao escopo global. A geracao visual paga permanece bloqueada por padrao; exige habilitacao explicita `WILL_PAID_CAPABILITIES_ENABLED=true` e limite diario positivo `WILL_VISUAL_DAILY_LIMIT` antes mesmo de preparar uma entrega.
- **Implementado**: `WillExpressionEngine.prepare` consulta uma politica unica antes de chamar o preparador. Um bloqueio torna-se expressao auditavel com motivo persistido, mas nao chama capacidade, LLM, transporte ou provedor. O limite conta preparacoes, entregas em curso e conclusoes do dia, evitando que uma tentativa ainda pendente ultrapasse o teto.
- **Limite explicito**: nenhum valor de ambiente foi alterado e nenhum recurso pago foi reativado. O ritmo de mensagens, profundidade, cooldown relacional e orcamentos por Relation pertencem ao C10; este corte apenas garante que essas regras futuras tenham uma fronteira de autorizacao segura para se apoiar.
- **Validacao / habilitacao**: testes verificam Relation ausente, consentimento revogado, participante correto, escopo world-only, custo pago desligado, orcamento zero e limite diario atingido. Suite completa: 635 testes aprovados; regressao simulada: 20 cenarios aprovados. Nenhum provedor, Telegram, imagem ou participante foi ativado.

**C9c3 - Decimo segundo bloco: aceite de escopo `world-only` (10/09/2026; decisao do mantenedor).**

- **Politica vigente**: o mantenedor aprovou que apenas `saber -> world` possa, mediante evidencia verificavel, satisfazer antecipadamente uma fase do loop. `expressar -> hobby` permanece inelegivel; hobby executa seu circuito normal ate que exista um adaptador proprio, com evidencia e validacao especificas.
- **Consequencia**: imagem, mensagem ou sucesso de transporte nunca demonstram por si equivalencia cognitiva de hobby. A politica nao reativa geracao paga, nao cria um novo conector e nao muda os pulsos atuais; ela confirma a fronteira conservadora ja aplicada pelo arbitrador.
- **Proxima exigencia**: observar a conciliacao e os gates somente depois de publicacao autorizada, sem adicionar supressao de hobby por conveniencia. Um adaptador futuro devera ser desenvolvido e testado como corte separado, sob nova aprovacao.

**Continuacao obrigatoria: restante do C9c3 e fechamento do C9c.**

1. Proxima acao: completar a validacao da superficie administrativa e observar esse deposito somente apos uma publicacao autorizada; nao adicionar comandos operacionais enquanto a evidencia real nao justificar uma politica especifica.
2. Completar regressao ponta a ponta, publicar apenas com autorizacao e validar por probes antes de encerrar C9. Nao iniciar C10 nem convidar participantes como consequencia automatica dos commits locais.

**C10 - Disponibilidade e periodo refratario (concluida localmente; observacao operacional pendente de publicacao).** Criar estado persistente por instancia e Relation, com janelas de contato, orcamento de turnos/profundidade, recuperacao, cooldown e retomada. Decidir e testar continuidade da pressao na virada de ciclo e consumo de sinais sem aliviar repetidamente pela mesma evidencia. Uma relacao em elaboracao nao bloqueia automaticamente as demais; limites globais de custo ou disponibilidade sao distintos e explicitos. Preservar comandos essenciais e protocolos de seguranca. Aceite: cenarios com tempo simulado, conversas intensas, relacoes concorrentes, reinicio, virada de dia e esgotamento de orcamento, sem chamadas pagas.

**C10a - Fundacao de disponibilidade escopada (11/09/2026; checkpoint local).**

- **Implementado**: `agent_availability_states` persiste disponibilidade por instancia e, quando aplicavel, por `Relation`, incluindo pausa, janela de contato, periodo refratario, recuperacao, orcamentos de turnos e profundidade, consumo e ultimo contato. `agent_availability_consumptions` registra o consumo por referencia de evidencia e impede que a mesma mensagem ou evento desconte orcamento duas vezes.
- **Decisao de seguranca**: `AvailabilityEngine` avalia os limites com tempo injetavel e permite somente o bypass explicito de comandos essenciais. Pausa, refracao, janela fechada e orcamentos esgotados retornam motivos estruturados. O estado de uma Relation nao afeta outra Relation nem o escopo global.
- **Fronteira desta entrega**: e uma fundacao sem adaptacao ao Telegram, sem convite, sem mensagem proativa e sem alterar pressao. O proximo corte devera integrar a decisao de disponibilidade aos caminhos conversacionais e de entrega, definindo quais eventos consomem turno e profundidade.
- **Validacao / habilitacao**: testes locais cobrem isolamento global/Relation, refracao, janela, comandos essenciais, orcamento e idempotencia de evidencia. Nenhum participante, provedor, imagem, Telegram ou custo foi ativado.

**C10b - Gate de disponibilidade para iniciativa relacional (11/09/2026; checkpoint local).**

- **Implementado**: antes de preparar uma expressao `relacionar` em escopo `Relation`, a politica WILL agora consulta a disponibilidade persistente. Pausa, refracao, janela fechada ou orcamento esgotado bloqueiam a expressao com motivo auditavel, sem chamar preparador, LLM ou transporte.
- **Fronteira desta entrega**: o gate incide apenas sobre proatividade relacional escopada; o fluxo global legado e as respostas a mensagens recebidas permanecem inalterados. O proximo corte definira o recibo que consome turno e profundidade somente apos uma entrega confirmada, sem transformar preparacao ou falha em gasto de disponibilidade.
- **Validacao / habilitacao**: teste local garante que uma Relation ativa e consentida, mas pausada, nao chega a preparar mensagem. Nenhum participante, provedor, imagem, Telegram ou custo foi ativado.

**C10c - Consumo por entrega relacional confirmada (11/09/2026; checkpoint local).**

- **Implementado**: uma entrega `relacionar` em escopo `Relation` consome exatamente um turno de disponibilidade somente quando o recibo confirma a entrega. O consumo usa a referencia do recibo e e gravado na mesma transacao da integracao de pressao; replays do mesmo recibo nao consomem novamente.
- **Semantica inicial**: iniciativa proativa confirmada conta como contato, mas nao como profundidade. Preparacao, falha definida e entrega incerta continuam sem consumo. A profundidade das respostas conversacionais sera definida quando esse caminho for integrado, em vez de ser inferida de uma mensagem proativa.
- **Validacao / habilitacao**: teste local cobre Relation, entrega confirmada repetida e ausencia de consumo de profundidade. Nenhum participante, provedor, imagem, Telegram ou custo foi ativado.

**C10d - Sonda de disponibilidade (11/09/2026; checkpoint local).**

- **Implementado**: `remote_db_probe.py availability` le o estado de disponibilidade do escopo global ou de uma Relation explicitamente identificada. A resposta inclui somente estado, janela, refracao, orcamentos, uso e total agregado de consumos.
- **Privacidade e fronteira**: a sonda exige `relation_id` para escopo relacional e nao retorna texto de conversa, payload, conteudo de recibo nem referencias de evidencia. Ela observa o estado; nao retoma, libera, consome ou modifica disponibilidade.
- **Validacao / habilitacao**: testes locais cobrem estado relacional, contagem agregada e exigencia de Relation explicita. Nenhum participante, provedor, imagem, Telegram ou custo foi ativado.

**C10e - Recuperacao idempotente de disponibilidade (11/09/2026; checkpoint local).**

- **Implementado**: uma recuperacao explicitamente agendada por `recovery_at` pode zerar os consumos de turno e profundidade de um unico escopo e remover uma refracao ja vencida. A operacao e idempotente: depois de aplicada, a marca e removida e uma repeticao nao altera novamente o estado.
- **Limite de autonomia**: recuperacao nao reabre pausa manual, nao cria agenda global, nao infere virada de dia e nao aciona mensagem, transporte ou pressao. A decisao de quais politicas agendam recuperacao e como respostas conversacionais consomem profundidade continua para cortes posteriores.
- **Validacao / habilitacao**: teste local cobre recuperacao unica, limpeza de refracao vencida e preservacao de pausa. Nenhum participante, provedor, imagem, Telegram ou custo foi ativado.

**C10f - Visibilidade de disponibilidade no cockpit (11/09/2026; checkpoint local).**

- **Implementado**: a tabela de `Relations` exibe o estado de disponibilidade e, quando configurado, o uso de turnos e profundidade de cada Relation. A ausencia de configuracao aparece como tal, sem presumir bloqueio ou disponibilidade especial.
- **Fronteira de governanca**: a tela e somente de leitura para disponibilidade. Ela nao introduz botoes para liberar refracao, alterar orcamentos ou retomar pausas; essas regras continuam pertencendo a politicas e cortes explicitamente aprovados.
- **Privacidade / validacao**: a visualizacao nao carrega conversa, payload, recibo ou evidencia de transporte. Teste de rota cobre o estado ausente e o template registra a nova coluna. Nenhum participante, provedor, imagem, Telegram ou custo foi ativado.

**C10g - Runner local de recuperacao por instancia (11/09/2026; checkpoint local).**

- **Implementado**: `AvailabilityEngine.recover_due_for_instance` encontra apenas escopos com recuperacao vencida da instancia indicada e aplica a recuperacao um a um. O retorno contem contagem e metadados de escopo, nunca conteudo de relacao ou conversa.
- **Fronteira de execucao**: este e um runner local ainda nao conectado ao loop circadiano. Ele nao inicia fase, nao envia mensagem, nao muda pressao e nao recupera escopos futuros. A conexao ao ritmo do agente exigira definir politica de agenda e de virada de ciclo em corte proprio.
- **Validacao / habilitacao**: teste simula reinicio de SQLite, duas Relations com recuperacoes distintas e garante que somente a vencida e recuperada. Nenhum participante, provedor, imagem, Telegram ou custo foi ativado.

**C10h - Reserva relacional e entropia conversacional (12/09/2026; checkpoint local).**

- **Direcao aprovada pelo mantenedor**: tanto o admin quanto cada participante devem experimentar uma entropia conversacional natural. A vontade de `relacionar` nao e direito a resposta infinita: cada troca dissolve pequenos fragmentos de disponibilidade; silencio, novidade e sinais significativos poderao recompô-la sob politica posterior.
- **Implementado**: disponibilidade passa a comportar reserva relacional, capacidade e limiar de encerramento. Um livro de trocas idempotente registra custo e recomposicao explicitamente classificados, sem texto bruto. Ao chegar ao limiar, novas iniciativas relacionais ficam bloqueadas e a camada conversacional recebe a disposicao `closing` para encerrar com naturalidade em vez de prolongar artificialmente.
- **Distincao arquitetural**: pressao `relacionar` continua sendo impulso para iniciativa; reserva relacional e capacidade de sustentar intercambio. Elas nao sao somadas nem aliviadas uma pela outra automaticamente. Esta entrega ainda nao conecta mensagens do Telegram: o proximo corte definira classificacao e custo de respostas, preservando comandos essenciais e evitando corte brusco no meio de uma necessidade.
- **Validacao / habilitacao**: teste cobre decaimento, recomposicao, idempotencia, disposicao de encerramento e bloqueio de nova iniciativa no limiar. Nenhum participante, provedor, imagem, Telegram ou custo foi ativado.

**C10i - Registro da troca conversacional concluida (12/09/2026; checkpoint local).**

- **Implementado**: depois que uma conversa e gravada com sucesso, o engine calcula um custo relacional limitado por metadados ja derivados da troca (tamanho da resposta, carga afetiva e profundidade existencial) e registra a dissolucao sob `conversation:<id>`. O mesmo identificador impede desconto duplicado em replay.
- **Fronteira de seguranca**: texto bruto nao entra no calculo, falhas antes da persistencia nao consomem reserva e a resposta atual nao e reescrita. A recomposicao por silencio e a mudanca expressiva do tom de resposta continuam sendo passos seguintes, para nao introduzir um encerramento artificial sem politica calibrada.
- **Validacao / habilitacao**: teste cobre custo raso, saturacao de custo intenso e ausencia de recomposicao automatica por uma troca ordinaria. Nenhum participante, provedor, imagem, Telegram ou custo foi ativado.

**C10j - Recomposicao gradual pelo silencio (12/09/2026; checkpoint local).**

- **Implementado**: reserva relacional agora se recompõe continuamente a partir do ultimo intercambio, com capacidade e taxa por hora persistidas no escopo. A avaliacao usa reserva efetiva sem precisar escrever a cada leitura; a proxima troca materializa o valor recuperado antes de descontar seu custo.
- **Politica inicial**: novos escopos recebem capacidade `100`, limiar `15` e recomposicao de `8` pontos por hora, valores deliberadamente configuraveis. Isso cria uma volta gradual ao dialogo apos silencio, sem reset brusco e sem restaurar uma pausa manual.
- **Validacao / habilitacao**: teste cobre reserva baixa, duas horas de silencio, retorno a disposicao `engaged` e persistencia do valor recuperado na proxima troca. Nenhum participante, provedor, imagem, Telegram ou custo foi ativado.

**C10k - Observabilidade da reserva relacional (12/09/2026; checkpoint local).**

- **Implementado**: o cockpit de `Relations` passa a exibir reserva efetiva, capacidade e disposicao (`engaged` ou `closing`) de cada Relation, alem dos limites ja existentes. A sonda de disponibilidade inclui os parametros e o ultimo intercambio, sem referencias de evidencia ou texto privado.
- **Fronteira de governanca**: a recuperacao e calculada no momento da leitura, sem gravar nem alterar estado. Cockpit e sonda seguem somente leitura; nenhum operador pode inflar reserva, pular refracao ou alterar mensagens por essas superficies.
- **Validacao / habilitacao**: testes cobrem ausencia de configuracao no cockpit e os novos campos da sonda. Nenhum participante, provedor, imagem, Telegram ou custo foi ativado.

**C10l - Encerramento conversacional guiado pela reserva (12/09/2026; checkpoint local).**

- **Implementado**: quando a reserva efetiva de uma Relation, ou do escopo global do admin, chega ao limiar de encerramento, os dois caminhos de conversa recebem uma orientacao privada de cadencia: responder a mensagem presente com cuidado, de modo breve e conclusivo, sem abrir novos temas ou prolongar a troca por inercia. A orientacao e aplicada tanto ao fluxo usual quanto a Consciencia Ativa.
- **Fronteira de autonomia**: isto nao e uma resposta pronta, nao bloqueia uma mensagem recebida e nao anuncia ao interlocutor que existe limite, reserva ou sistema. Pedidos de seguranca, urgencia ou essenciais mantem prioridade para resposta completa. A reserva permanece escopada e a leitura da disposicao nao grava nem altera seu valor.
- **Validacao / habilitacao**: teste unitario cobre ausencia de instrucao em `engaged` e as invariantes de tom e prioridade em `closing`. Nenhum participante, provedor, imagem, Telegram ou custo foi ativado.

**C10m - Iniciativa proativa tambem consome reserva (12/09/2026; checkpoint local).**

- **Implementado**: uma expressao `relacionar` entregue e confirmada agora desconta um ponto da reserva relacional da propria Relation, alem do turno que ja consumia. Antes do desconto, a reserva e recomposta pelo silencio transcorrido; reprocessar o mesmo recibo nao desconta nem registra novamente.
- **Distincao arquitetural**: uma iniciativa confirmada e um intercambio real e, portanto, nao pode contornar a entropia aplicada as conversas reativas. O custo permanece pequeno, textual e estrutural: nao inspeciona mensagem, nao chama modelo e nao altera pressao alem da integracao ja existente.
- **Validacao / habilitacao**: teste de recibo confirma turno unico, profundidade nula, reserva `20 -> 19`, marca temporal de intercambio e idempotencia em replay. Nenhum participante, provedor, imagem, Telegram ou custo foi ativado.

**C10n - Refracao compartilhada entre vontade e disponibilidade (12/09/2026; checkpoint local).**

- **Implementado**: a entrega proativa relacional confirmada agora grava o mesmo fim de refracao tanto no estado de pressao da vontade quanto na disponibilidade da Relation. O gate de disponibilidade passa, portanto, a reconhecer o repouso ja decidido pela vontade antes de preparar outra iniciativa.
- **Fronteira de seguranca**: so uma entrega confirmada pode iniciar essa refracao; preparacao, falha e recibo incerto permanecem sem efeito. Um limite manual mais longo nunca e encurtado. A refracao continua bloqueando iniciativa, nao abandona uma mensagem recebida.
- **Validacao / habilitacao**: teste de recibo verifica a marca de refracao no estado da Relation, junto da idempotencia ja coberta. Nenhum participante, provedor, imagem, Telegram ou custo foi ativado.

**C10o - Repouso reativo durante a refracao (12/09/2026; checkpoint local).**

- **Implementado**: uma conversa recebida durante a refracao agora recebe a disposicao `resting`, que compartilha a cadencia breve e conclusiva de `closing`. Assim, a refracao tambem impede que uma sequencia de mensagens prolongue indefinidamente um intercambio que o proprio agente acabou de encerrar por iniciativa.
- **Fronteira de cuidado**: `resting` nao recusa nem abandona a mensagem recebida e nao se traduz em texto fixo. Ele orienta o modelo a responder com presenca, concisao e sem abrir novos assuntos; seguranca, urgencia e pedidos essenciais continuam prioritarios. Pausa manual permanece uma politica distinta.
- **Validacao / habilitacao**: testes cobrem a disposicao `resting` sob refracao e a instrucao privada correspondente. Nenhum participante, provedor, imagem, Telegram ou custo foi ativado.

**C10p - Fundacao de auditoria da cadencia (13/09/2026; checkpoint local).**

- **Implementado**: disponibilidade passa a oferecer um registro idempotente de decisao conversacional por escopo (`engaged`, `closing` ou `resting`) e motivo estrutural. A sonda exibe somente as contagens agregadas dessas disposicoes.
- **Privacidade e fronteira**: o registro aceita apenas escopo, referencia tecnica, canal, disposicao, motivo e instante. Nenhum texto de usuario, resposta, recibo, memoria ou pressao e copiado. A conexao desse registro ao caminho de resposta sera o proximo corte.
- **Validacao / habilitacao**: testes cobrem disposicao refrataria, idempotencia, isolamento de escopo e contagem agregada da sonda. Nenhum participante, provedor, imagem, Telegram ou custo foi ativado.

**C10q - Registro no caminho conversacional (14/09/2026; checkpoint local).**

- **Implementado**: a disposicao e lida antes da resposta e, somente depois da conversa persistida, registrada sob sua referencia tecnica. O resultado interno inclui a cadencia aplicada, sem modificar o texto destinado ao interlocutor.
- **Fronteira**: falha antes da persistencia nao deixa auditoria parcial; leitura e registro nao inspecionam texto. Nenhuma mensagem, transporte, provedor ou custo adicional foi ativado.

**C10r - Recuperacao explicitamente agendada no loop (14/09/2026; checkpoint local).**

- **Implementado**: cada sincronizacao do loop executa manutencao idempotente apenas para escopos que ja tenham `recovery_at` vencido. O resultado fica no retorno interno da sincronizacao para observacao operacional.
- **Fronteira**: o loop nao cria `recovery_at`, nao redefine relacoes por virada de dia, nao remove pausa manual e nao envia mensagens. Recuperacoes futuras continuam dependendo de politica explicita.

**C10s - Aceite de fechamento (14/09/2026; concluido localmente).**

- **Matriz validada**: disponibilidade global e por Relation isoladas; janelas, orcamentos, pausa e comandos essenciais; idempotencia de consumo e entrega; reserva, entropia, silencio e encerramento; refracao compartilhada entre vontade e disponibilidade; duas Relations concorrentes; reinicio de SQLite; recuperacao vencida por instancia; e sincronizacao segura com o loop.
- **Evidencia**: suite local com 652 testes aprovados, sem chamadas pagas, envio de mensagens ou alteracao de dados de producao. Cockpit e sonda observam estado e agregados sem expor conversas.
- **Pendencia operacional, nao de implementacao**: apos publicacao autorizada, observar por probes uma troca real para confirmar a criacao de estado e os contadores de cadencia. Essa observacao nao bloqueia C11, mas bloqueia abrir o piloto C13 sem evidencia real.

**C11 - Expressao conversacional e proatividade unificadas (concluido e publicado em 15/09/2026; depende do C10).** Aplicar a semantica das tres vontades da Secao 10.1.1 a respostas e iniciativas, com politica comum de disponibilidade, consentimento e custo. Oferecer expressao textual independente de geracao de imagens. Distinguir sinais do interlocutor dos produzidos pelo agente, evitando auto-influencia circular. Registrar por que respondeu, iniciou contato, adiou ou retomou; nao acrescentar uma chamada LLM obrigatoria a cada decisao. Aceite: fluxo conversacional integrado, ausencia de respostas/envios duplicados, credito de alivio por acao e vontade comprovado e funcionamento textual com imagens desligadas.

**C11a - Envelope comum de decisao (14/09/2026; checkpoint local).**

- **Implementado**: fundacao pura para descrever `responded`, `initiated`, `deferred` ou `resting` com vontade, escopo, motivo e disposicao de disponibilidade, sem texto de conversa e sem chamada de modelo.

**C11a - Segundo checkpoint: respostas persistidas (14/09/2026; integracao parcial).**

- O retorno interno da auditoria conversacional inclui `will_decision` com instancia, Relation, resultado `responded` e cadencia. Uma resposta em `resting` continua classificada como respondida; `will_name` permanece nulo porque cadencia nao demonstra vontade dominante. O registro C10 continua idempotente e o contrato anterior e preservado.
- Testes executam o metodo real de persistencia com SQLite em memoria: tres cadencias, replay, duas Relations e decisao ausente. Sem chamadas a provedores.
- C11a permanece aberto: integrar iniciativas e adiamentos, representar consentimento e custo com evidencias, e persistir o envelope completo. A auditoria C10 ainda mede o estado lido antes da geracao; nao comprova que o modelo seguiu a cadencia nem cobre diferencas entre esse instante e a montagem do prompt. Publicacao depende de autorizacao.

**C11a - Terceiro checkpoint: iniciativas bloqueadas (14/09/2026; integracao parcial).**

- Os gates de politica e de capacidade retornam `will_decision` com resultado `deferred`, vontade, instancia, Relation e motivo persistido do bloqueio. Replay da expressao bloqueada reproduz esse envelope sem nova preparacao, mesmo que a disponibilidade tenha mudado.
- `deferred` descreve uma iniciativa impedida nesta tentativa; nao agenda retomada nem altera consentimento. O envelope e derivado do registro existente. Nao se infere cadencia a partir de um bloqueio nem se classifica preparacao como entrega realizada.
- Validacao offline cobre Relation ausente, pausa e replay apos liberacao da pausa, com preparador que falha se chamado. Permanecem pendentes a integracao das iniciativas confirmadas, consentimento/custo estruturados e persistencia completa do envelope. Sem publicacao ou mudancas em producao.

**C11a - Quarto checkpoint: iniciativas confirmadas (14/09/2026; integracao parcial).**

- O finalizador de recibos inclui `will_decision` com resultado `initiated` somente para expressao concluida com recibo `delivery_confirmed`. O envelope usa motivo estrutural fixo, vontade e escopo; nao copia resumo livre, texto, destinatario de transporte ou evidencia privada.
- Replay confirma a existencia do recibo e reproduz a decisao, preservando idempotencia do alivio e do consumo. Entrega incerta ou falha nao recebe classificacao de iniciativa realizada. Testes offline cobrem confirmacao, replay apos pressao crescer e entrega incerta.
- C11a continua aberto para consentimento/custo estruturados, persistencia completa e alinhamento temporal da cadencia. Este checkpoint nao publica nem envia mensagens.

**C11a - Quinto checkpoint: classe de custo registrada (15/09/2026; integracao parcial).**

- O envelope de iniciativas bloqueadas e confirmadas agora inclui `cost_class` derivada da expressao persistida. Replay preserva a mesma classificacao. Respostas conversacionais ficam com `cost_class` nula enquanto nao houver evidencia de contabilizacao correspondente.
- A classe e uma categoria planejada da capacidade, nao gasto real, consumo de tokens ou aprovacao de orcamento. Consentimento no instante da decisao, gasto efetivo, persistencia completa do envelope e alinhamento temporal da cadencia continuam pendentes. Sem publicacao, envio ou reativacao de recurso pago.
- **Aceite local**: 656 testes offline aprovados, incluindo gate pausado, replay de bloqueio, entrega confirmada com replay, entrega incerta e respostas em tres disposicoes. Proxima acao: capturar estado de consentimento com evidencia temporal sem inferi-lo do estado atual da Relation. Publicacao e deploy ainda requerem aprovacao do mantenedor.

**C11a - Sexto checkpoint: consentimento no instante do gate (15/09/2026; integracao parcial).**

- Expressoes WILL agora persistem `consent_status_at_gate` e `consent_checked_at` no momento em que a politica e avaliada. Envelopes de adiamento e iniciativa confirmada usam esse snapshot; replay nao consulta a Relation novamente nem reescreve a historia se o consentimento mudar.
- A evidencia comprova apenas o estado lido antes da preparacao. Ainda falta revalidar consentimento imediatamente antes da entrega, impedir confirmacao apos revogacao e persistir o envelope completo como registro proprio. Respostas conversacionais e escopos globais permanecem sem inferencia de consentimento.
- **Aceite local**: 656 testes offline aprovados. Os cenarios cobrem Relation ausente, consentimento concedido, bloqueio por disponibilidade, revogacao posterior e replay que preserva o snapshot original. Proxima acao: adicionar o gate terminal de consentimento antes do transporte, sem transformar falha ou revogacao em alivio de pressao. Publicacao continua dependente de aprovacao.

**C11a - Setimo checkpoint: revalidacao antes do transporte (15/09/2026; integracao parcial).**

- O scheduler WILL agora consulta um gate final antes de chamar o adaptador Telegram. O gate confirma expressao ainda em entrega, escopo, vontade, destinatario persistido e, para iniciativa relacional, consentimento concedido no gate inicial e estado atual `active/granted` da mesma Relation e participante. Revogacao ou vinculo invalido bloqueiam o transporte; o finalizador registra falha com evidencia vazia, sem recibo de entrega confirmada nem alivio da pressao.
- Falha real ou resultado desconhecido do transporte continuam classificados como entrega incerta, sem reenvio automatico. O scheduler de producao segue admin-only; este corte nao habilita participantes, imagem, chamada paga, envio novo ou deploy.
- **Aceite local**: testes offline cobrem preparacao concedida seguida de revogacao, destinatario divergente, scheduler sem chamada ao Telegram e falha finalizada pelo motor real com pressao intacta. A consulta imediatamente antes do envio reduz a janela de revogacao, mas nao a elimina entre consulta e chamada de transporte; consentimento no resultado confirmado, persistencia do envelope completo e alinhamento da cadencia seguem no C11. Proxima acao: desenhar essa conciliacao sem transformar recibo de envio verdadeiro em falha retroativa. Publicacao exige aprovacao do mantenedor.
- **Validacao**: suite completa com 659 testes aprovados; 20 cenarios do runner deterministico aprovados; sintaxe e `git diff --check` aprovados. Nenhuma sonda de producao foi executada neste checkpoint.

**C11a - Oitavo checkpoint: evidencia pretransporte duravel (15/09/2026; integracao parcial).**

- Para iniciativa relacional autorizada pelo gate final, `will_expressions` guarda o status de consentimento e o instante da ultima checagem pretransporte. A leitura da Relation e a escrita do snapshot compartilham uma transacao; uma consulta posterior que encontre revogacao nao apaga a checagem concedida anterior.
- O envelope de iniciativa confirmada inclui esse snapshot somente como evidencia historica anterior ao transporte. Se a Relation mudar depois da checagem e o Telegram confirmar o envio, o recibo permanece verdadeiro e a pressao e integrada uma vez; a revogacao atual nao converte entrega real em falha retroativa. O snapshot nao prova consentimento durante toda a chamada externa nem substitui o recibo.
- **Aceite local**: 661 testes offline aprovados, incluindo migracao aditiva, replay, revogacao apos o gate e antes da confirmacao, com um unico recibo confirmado; 20 cenarios simulados aprovados; sintaxe e diff limpos. Sem sonda operacional, push, deploy, participante novo ou custo habilitado. C11a segue aberto: persistir o envelope completo e auditar a janela de revogacao/resultado com criterio de revisao, sem reenviar nem reclassificar entrega comprovada. Proxima acao: definir o registro duravel text-free das decisoes. Publicacao exige aprovacao do mantenedor.

**C11a - Nono checkpoint: ledger text-free de decisoes (15/09/2026; fundacao local).**

- Criado registro duravel e aditivo para envelopes completos, identificado por fonte (`conversation` ou `expression`), ID, instancia e escopo. O contrato aceita apenas resultados coerentes com a fonte, vontades e enumeracoes conhecidas, codigos estruturais de motivo/custo, instantes ISO e identificadores limitados; texto livre, campos extras e escopo inconsistente sao rejeitados.
- A gravacao ocorre na transacao do chamador, e replay identico devolve o mesmo envelope sem alterar o instante. Replay divergente falha sem sobrescrever a decisao anterior; IDs iguais em Relations ou tipos de fonte distintos permanecem isolados. A tabela ainda nao e alimentada pelos caminhos reais: esta entrega define primeiro o contrato persistente, sem criar uma segunda verdade parcial.
- **Aceite local**: 670 testes offline e 20 cenarios simulados aprovados; sintaxe e diff limpos. Sem chamadas externas, push, deploy, migracao de producao ou custo. Proxima acao: ligar respostas persistidas, adiamentos e iniciativas confirmadas ao ledger dentro das respectivas transacoes, normalizando razoes legadas para codigos estruturais antes da escrita. C11a permanece aberto e publicacao requer aprovacao.

**C11a - Decimo checkpoint: iniciativas confirmadas no ledger (15/09/2026; integracao parcial).**

- O finalizador de recibos agora grava o envelope `initiated` no ledger dentro da mesma transacao do efeito de pressao, somente quando existe recibo Telegram confirmado. Replay devolve a mesma decisao sem duplicar recibo nem mudar o instante da gravacao; entrega incerta ou falha nao cria iniciativa confirmada.
- Um conflito de replay do ledger reverte a atualizacao da pressao e conserva o recibo de transporte ja confirmado na transacao anterior. A recuperacao pode retomar a integracao depois de corrigir o conflito, sem enviar de novo nem fingir que a entrega falhou. O registro nao contem texto da mensagem, destinatario ou evidencia de transporte.
- **Aceite local**: 671 testes offline e 20 cenarios simulados aprovados, incluindo recibo unico, replay, entrega incerta e rollback por conflito seguido de recuperacao. Apenas commit local; nenhum push, deploy, Telegram real, imagem ou custo foi habilitado. C11a segue aberto para respostas e adiamentos no ledger, normalizacao de razoes e alinhamento temporal da cadencia. Proxima acao: conectar adiamentos com origem estrutural persistida. Publicacao requer aprovacao.

**C11a - Decimo primeiro checkpoint: adiamentos no ledger (15/09/2026; integracao parcial).**

- Toda expressao que termina bloqueada e retornada como `deferred` agora e relida por ID e estado dentro da transacao do ledger antes de gravar a decisao. Replay identico conserva uma unica linha e pode reparar um ledger ausente sem executar novamente politica, capacidade ou transporte.
- Motivos legados que ja sao codigos estruturais sao preservados; texto livre permanece apenas no retorno de compatibilidade e e reduzido a `capability_blocked` no envelope duravel. Isso impede que resumo privado ou erro arbitrario entre no registro text-free. Consentimento, custo e escopo continuam derivados da expressao persistida.
- **Aceite local**: 672 testes offline e 20 cenarios simulados aprovados, incluindo pausa relacional, revogacao posterior, replay, reparo de ledger removido e normalizacao de texto livre. Nenhuma chamada externa, push, deploy ou custo. C11a segue aberto para respostas no ledger e alinhamento temporal da cadencia; proxima acao: integrar a decisao conversacional na mesma unidade atomica de persistencia da auditoria C10. Publicacao requer aprovacao.

**C11a - Decimo segundo checkpoint: respostas no ledger (15/09/2026; integracao parcial).**

- A persistencia da decisao `responded` e da auditoria de cadencia C10 agora ocorre sob o mesmo savepoint: ambas sao gravadas ou ambas sao revertidas. A fonte e a conversa persistida, e o envelope conserva escopo, disposicao e motivo estrutural sem texto da mensagem ou da resposta.
- Replay conserva a linha C10 e pode reparar um ledger ausente; conflito no ledger impede que uma nova linha de cadencia fique isolada. Motivo livre e normalizado para `availability_reason_unavailable`, enquanto motivos estruturais conhecidos permanecem intactos. Registradores legados sem envelope mantem compatibilidade.
- **Aceite local**: 677 testes offline e 20 cenarios simulados aprovados, incluindo tres disposicoes, motivo nulo/livre, Relations distintas, replay reparador e rollback por conflito. Sem chamadas externas, push, deploy ou custo. O instante ainda representa a decisao de cadencia lida antes da geracao, nao prova que o modelo seguiu a orientacao. Proxima acao: alinhar temporalmente decisao, montagem de prompt e resposta persistida sem adicionar chamada LLM. C11a permanece aberto e publicacao requer aprovacao.

**C11a - Decimo terceiro checkpoint: uma decisao de cadencia por resposta (15/09/2026; integracao parcial).**

- A disposicao relacional agora e capturada uma unica vez antes da geracao e atravessa tanto o caminho padrao quanto o coro da consciencia ativa e seus fallbacks. A mesma decisao orienta o prompt e, depois da conversa persistida, alimenta atomicamente a auditoria C10 e o ledger C11. Isso remove a segunda leitura que podia produzir uma orientacao diferente daquela registrada, sem nova chamada LLM nem mutacao antecipada da disponibilidade.
- Chamadores internos legados que nao fornecem uma decisao continuam podendo solicitar uma leitura local, preservando compatibilidade. O corte prova alinhamento causal da entrada de politica; ainda nao prova obediencia semantica do modelo nem define supressao de resposta, que permanecem como aceitacao comportamental separada.
- **Aceite local**: 679 testes offline e 20 cenarios simulados aprovados, incluindo uso da decisao capturada sem releitura e compatibilidade do caminho legado. Sem chamadas externas, push, deploy ou custo. C11a segue aberto para consolidar a aceitacao comportamental, observabilidade e regras de supressao/encerramento antes do piloto. Publicacao requer aprovacao.

**C11a - Decimo quarto checkpoint: matriz causal dos prompts (15/09/2026; evidencia local).**

- Testes de fluxo agora demonstram que `closing` e `resting` entram nos prompts finais do gerador padrao e do coro ativo, enquanto `engaged` nao adiciona instrucao de cadencia. O fallback da tese ativa preserva a decisao capturada, e o caminho conversacional usa exatamente o mesmo objeto na geracao e na persistencia, com uma unica leitura de disponibilidade.
- Os testes interceptam as fronteiras dos provedores e nao realizam chamadas externas. Esta evidencia valida o encadeamento deterministico, nao a obediencia semantica de um modelo probabilistico; avaliar concisao, ausencia de novos temas e encerramento natural exige cenarios comportamentais deliberados antes de converter cadencia em supressao de resposta.
- **Aceite local**: 687 testes offline e 20 cenarios simulados aprovados; sintaxe e diff limpos. Sem push, deploy, Telegram, participante, imagem ou custo. C11a continua aberto; proxima acao segura e definir a matriz de excecoes e o contrato observavel de eventual supressao, preservando respostas para seguranca, urgencia e pedidos essenciais. Publicacao requer aprovacao.

**C11a - Decimo quinto checkpoint: origem do micro-sinal da vontade (15/09/2026; integracao parcial).**

- `analyze_message_signal` agora pontua somente a entrada do interlocutor. A resposta do agente permanece na assinatura do caminho conversacional para compatibilidade, mas suas palavras nao podem criar novo micro-sinal de `saber`, `relacionar` ou `expressar` no mesmo encontro. A resposta continua sendo evidencia da acao concluida e consumindo disponibilidade por custo estrutural, sem voltar como estimulo da vontade.
- Regressao compara respostas radicalmente diferentes para a mesma entrada, tanto no analisador quanto em linhas persistidas e isoladas por Relation. O corte nao reescreve sinais historicos, nao muda o escopo e nao elimina outras fontes de vontade que ainda devem ser auditadas contra auto-influencia.
- **Aceite local**: 689 testes offline e 20 cenarios simulados aprovados; sintaxe e diff limpos. Sem push, deploy, Telegram, participante, imagem ou custo. C11a segue aberto. Proxima acao: auditar as demais fontes de WILL e depois definir, com o mantenedor, a matriz de excecoes e o contrato observavel de eventual supressao, preservando seguranca, urgencia e pedidos essenciais. Publicacao requer aprovacao.

**C11b - Aceite de fechamento: autonomia conversacional e expressao textual (15/09/2026; concluido localmente).**

- **Proveniencia sem auto-influencia circular**: o micro-sinal e o historico conversacional entregue ao WILL agora carregam somente `participant_input`; a resposta do agente nao pontua novamente suas vontades. Sonhos, ruminação, identidade, mundo e hobby permanecem fontes internas nomeadas, em vez de serem confundidos com fala do interlocutor.
- **Entropia conversacional executavel**: durante `resting`, apenas uma confirmacao final curta e inequivoca pode resultar em silencio. Perguntas, pedidos, texto substancial, vazio, emoji ou sinal ambiguo continuam no caminho de resposta; o protocolo Red Line permanece anterior ao engine. O silencio nao chama LLM, nao envia texto, nao consome reserva como troca concluida e e persistido no ledger comum como `resting` com motivo `closing_acknowledgment`.
- **Expressao independente de imagem**: com `IMAGE_GENERATION_ENABLED=false`, `expressar` compoe um gesto textual em caminho proprio, sem montar prompt visual nem chamar provedor de imagem. O resultado pode seguir pelo mesmo contrato de entrega e so alivia pressao depois do recibo confirmado; falha, bloqueio ou incerteza preservam a pressao.
- **Decisao comum e idempotencia**: respostas, repousos, iniciativas confirmadas e adiamentos usam envelopes text-free e ledger escopado. A decisao de cadencia que entra no prompt e a mesma persistida; preparacao, claim, recibo, efeito de pressao e replays continuam protegidos contra duplicacao. Consentimento e disponibilidade sao revalidados antes do transporte relacional, sem reclassificar retroativamente uma entrega comprovada.
- **Aceite local final**: 705 testes offline e 20 cenarios simulados aprovados; compilacao e `git diff --check` limpos. A matriz cobre as tres vontades, respostas e silencio, duas Relations, concorrencia/replay, falha e entrega incerta, alivio confirmado e expressao `text_only` com imagem desligada. Nenhuma chamada externa, Telegram real, participante, imagem paga, push ou deploy ocorreu neste fechamento.
- **Publicacao e evidencia operacional**: commits `7c63af6` e `fb75619` publicados em `main`; Railway concluiu o deployment `141fe92d-c7fd-400d-9a0d-03973f0c9d02` com `SUCCESS`, healthcheck `healthy` e bot ativo. As sondas read-only encontraram disponibilidade global ativa, reserva `97.548`, oito decisoes `engaged`, WILL recente e expressao `saber` anterior concluida com recibo confirmado, efeito de pressao e integracao de fase, sem reconciliacao pendente. Como nenhuma nova decisao atravessou o ledger depois deste deploy, sua tabela lazy ainda nao foi materializada; aguardar uma ocorrencia natural, sem mensagem ou acao artificial para fabricar evidencia.
- **Estado**: C11 esta concluido e publicado. A observacao natural futura do ledger nao reabre sua implementacao, mas continua sendo evidencia necessaria antes do C13. O proximo corte de desenvolvimento e o C12, sem apagar que o fechamento operacional independente do C9 ainda permanece registrado em sua propria secao.

**C12 - Fechamento da interioridade multi-relacional (em andamento; depende do C11).** Auditar e completar os caminhos restantes em Working Memory, sonhos, identidade, recuperacao e montagem de contexto. Separar material privado, agregados autorizados e estado proprio global; nao duplicar mecanicamente toda a identidade por pessoa. Definir tratamento da memoria historica do admin sem reimportacao silenciosa para outros escopos. Aceite: pelo menos duas relacoes com fatos, tensoes e mensagens sentinela distintas; nenhum conteudo privado aparece no contexto ou na entrega de outra pessoa; influencias globais possuem origem auditavel sem carregar texto privado. Testar tambem acesso revogado, apagamento e isolamento entre instancias de teste.

**Checkpoint verificado em 01/10/2026**: o trabalho corrente esta no fechamento e na auditoria do C12. A PR #48 (C12c4, tenancy/retencao de Work e migracao legada) foi integrada em 29/09; a PR #49 (C12c5, auditoria e correcoes de exposicao) em 30/09; a PR #50 (C12c6, caminhos de prompt, recall e rotas admin escopadas) em 01/10, com merge `4f1b0c8`. A conversa `Desenvolvedor` registra 1.078 testes aprovados na revisao de #50 e deploy Railway `cea9d8d5-87f4-4cb4-b643-22a0ff3882ed` concluido com SUCCESS e healthcheck saudavel. O checkout esta na branch `feature/c12c7-cli-globalcounts`, ainda no mesmo merge; isso confirma preparacao da branch seguinte, nao implementacao ou aceite do C7. Os nomes C12c4-C12c7 das branches identificam subcortes corretivos da auditoria; nao substituem o aceite integrado C12h. O backlog rastreavel permanece em `docs/auditoria_c12_fechamento.md`, e a tabela historica desse documento exige reconciliacao com as PRs posteriores antes de contar pendencias. Os registros antigos abaixo conservam o estado de seus respectivos checkpoints; nao representam, sozinhos, o estado atual.

**Checkpoint verificado em 12/10/2026**: a roteiro C -> B -> F -> D do corte T2/T3 esta executado — C/PR #55, B/PR #56, F/PR #57 (T3-1, T3-2) e D/PR #58 (T1-1b) estao integrados; tambem estao mergeadas as PRs #51 (C7/CLI), #52 (C12c8), #53 (C12c9), #54 (C12cE) e #47-#50. Resta do roteiro apenas **T3-3 (PR #59, apagamento verificavel por Relation fora do Work)**: implementado na branch `feature/c12t3-3-erase-relation` (head `a77e6c5`), cinco rodadas de revisao aplicadas (mapa completo de ~40 tabelas, filhas indiretas, DELETE por restricao UNIQUE, `effect` audit-safe na PK composta, produtores de runtime como `proactive_approaches`/`user_facts_v2` e escopo por `scope_key`), 14 testes TDD no arquivo e 1175 na suite, CI verde — **implementado e testado; merge e aceite do mantenedor pendentes** (criterio das quatro dimensoes da Secao 4.1: nao declarar validado nem habilitado). A auditoria `docs/auditoria_c12_fechamento.md` registra 31 itens FECHADOS, a pendencia deliberada T2-24 (superficie master-only com decisao registrada) e T3-3 em revisao. O complemento R1 (Assimilacao cumulativa multiorigem, R1a-R1d) e a especificacao R3 (Corretivos de confiabilidade, R3a-R3c) publicados neste mesmo commit sao especificacao para desenvolvimento — implementacao e aceite pendentes; R1a/R3 devem iniciar na primeira fronteira revisavel apos a fusao da PR #59, sem aguardar todo o backlog administrativo e sem avancar para C13/C14. As tabelas historicas de status deste documento (inclusive a Secao 4.1 de 05/09) conservam o estado de suas respectivas datas.

**C12a - Mapa de propriedade cognitiva (16/09/2026; concluido localmente).**

- **Contrato canonico**: `core/db/cognitive_ownership.py` inventaria 23 dominios persistentes e de contexto, registrando stores, classe atual e alvo, chaves de escopo, origem, destino, retencao, permissao, politica de prompt, tratamento do legado do admin, prontidao e corte responsavel. O relatorio legivel pode ser gerado com `python core/db/cognitive_ownership.py --format markdown`; JSON esta disponivel com `--format json`.
- **Classes obrigatorias**: material privado pertence a uma `Relation`; estado proprio pertence a uma instancia; influencia entre relacoes so pode atravessar como agregado autorizado, sem texto privado recuperavel e com proveniencia; dado legado sem escopo nunca e um estado alvo valido.
- **Legado do admin**: conversas, fatos, memoria semantica, ruminacao e modelos do interlocutor devem ser vinculados explicitamente a Relation do admin. Working Memory, sonhos, identidade, ISM, grafo e autobiografia existentes podem ser preservados como historia da instancia, mas material derivado do admin fica em quarentena logica ate revisao de proveniencia. Nenhuma linha, vetor, arquivo ou identidade sera copiado silenciosamente para outra Relation.
- **Achados bloqueantes**: Working Memory e metas globais aceitam resumos sem propriedade de origem; sonhos e ISM sao indexados por usuario; Theory of Mind e inbox de maturacao nao possuem `relation_id`; o grafo simbolico e a identidade global nao codificam a Relation das evidencias; leitores de ruminacao e estado relacional ainda consultam apenas `user_id`; perfis e artefatos em arquivo nao possuem namespace de instancia.
- **Distribuicao dos proximos cortes**: C12b fecha recuperacao, fatos, estado relacional e Working Memory; C12c fecha ruminacao; C12d fecha sonhos e conhecimento global; C12e fecha identidade, ISM, Theory of Mind, grafo e autobiografia; C12f monta o contexto final sob uma unica politica; C12g trata revogacao, apagamento, arquivos e artefatos. O aceite integrado entre duas Relations e duas instancias permanece no fechamento C12h.
- **Aceite local do mapa**: testes estruturais impedem dominio duplicado, alvo legado, Relation sem instancia/`relation_id`, agregado em prompt privado, pendencia sem corte responsavel e migracao silenciosa do admin. Este checkpoint nao altera banco, prompt, recuperacao, scheduler, Telegram, imagem, provedor ou custo.

**C12b - Recuperacao escopada e Working Memory com propriedade (17/09/2026; concluido localmente).**

- **Fronteira relacional executavel**: conversas, fatos, padroes, estado relacional, recuperacao semantica e consolidacao de memoria resolvem e validam agent_instance + relation_id. Uma Relation explicita nao pode pertencer a outra instancia ou participante; participantes sem Relation falham fechados. O admin legado conserva apenas a leitura de linhas nulas em quarentena, sem transforma-las em memoria compartilhada.
- **Persistencia aditiva**: conversations, user_facts, user_facts_v2, user_patterns e user_milestones recebem escopo por migracao compativel. O backfill ocorre somente quando existe uma Relation deterministica da mesma instancia. Novas conversas e extracoes carregam o escopo ate SQLite e mem0/Qdrant; o fallback semantico tambem filtra por Relation ou instancia.
- **Working Memory e metas**: itens, broadcasts, metas e execucoes controladas passam a declarar relation_private, instance_global, authorized_aggregate ou legacy_unscoped, com participante, Relation e proveniencia quando aplicaveis. Consultas globais nao retornam material privado; consultas relacionais nao retornam outra Relation; linhas legadas exigem inclusao explicita. Broadcasts continuam globais por instancia.
- **Consolidacao segura**: detectores e consolidadores gravam padroes na mesma Relation e instancia das conversas de origem. A reconstrucao de profile.md para Relations foi adiada de forma explicita ate C12g, pois o caminho de arquivo ainda e indexado apenas por user_id.
- **Aceite local**: 722 testes offline aprovados, incluindo sentinelas de duas Relations, duas instancias, participante sem cadastro, conflito de Relation, memoria semantica, fatos, padroes, consolidacao, estado relacional, Working Memory privada/global e quarentena legada. Sintaxe e git diff --check limpos. Nenhum scheduler, Telegram, imagem, provedor, banco de producao ou custo foi acionado.
- **Pendencias preservadas**: inventario e apagamento de vetores historicos seguem no C12g; milestones e psicometria seguem no C12e; perfis, arquivos, revogacao e delecao integral seguem no C12g. O proximo corte e C12c, para fechar ruminacao e impedir que fragmentos, tensoes ou insights privados atravessem Relations.

**C12c - Ruminacao privada por Relation e instancia (19/09/2026; concluido localmente).**

- **Metabolismo ruminal fechado**: fragmentos, tensoes, insights e logs carregam agent_instance + relation_id desde a ingestao ate deteccao, digestao, conexao, sintese, novidade, entrega e estatisticas. Relation explicita e validada contra participante e instancia; participante sem Relation falha fechado.
- **Leitura e atualizacao isoladas**: a busca de evidencias, a fila de sintese, o cooldown de entrega e as atualizacoes derivadas operam apenas no mesmo escopo. O leitor de insights do prompt e a recordacao dirigida do core/engine aplicam a mesma fronteira, impedindo que texto ruminal de outra Relation ou instancia entre na resposta.
- **Legado e migracao**: colunas e indices sao aditivos. Linhas com Relation recebem agent_instance por backfill deterministico; o registro explicito de uma Relation pode vincular o legado daquele participante. Linhas nulas do admin permanecem em quarentena e nao sao absorvidas por consultas relacionais.
- **Loop proprio**: fragmentos produzidos por falhas do ciclo e a coleta de insights do loop agora recebem e consultam a propriedade da instancia e da Relation do admin quando ela existe, preservando compatibilidade com schemas antigos.
- **Aceite local**: 730 testes offline aprovados. Os sentinelas cobrem duas Relations, duas instancias, Relation cruzada invalida, participante sem cadastro, quarentena do admin, logs com propriedade, metabolismo seletivo e leitores de prompt/recordacao dirigida. Sintaxe e git diff --check limpos; nenhuma formula de maturidade ou prompt de julgamento foi alterado.
- **Estado de habilitacao**: nenhuma chamada LLM, Telegram, scheduler, imagem, banco de producao ou custo foi acionado. Produtores ruminais vindos de sonhos, identidade, trabalho e demais subsistemas continuam sob os cortes que possuem suas fontes: C12d, C12e e C12f. O proximo corte e C12d, sonhos e conhecimento global.

**C12d - Sonhos e conhecimento global com proveniencia (20/09/2026; concluido localmente).**

- **Sonho global sem mistura relacional**: `agent_dreams` passa a registrar instancia, classe de propriedade, classe e Relation de origem, participante, referencias e proveniencia. O Dream Engine consome apenas fragmentos da Relation correta, grava as fontes `rumination_fragment#id` e devolve o material onirico para a ruminacao no mesmo escopo. Leitores aceitam residuo da mesma Relation e influencia global autorizada, mas recusam outra Relation; o legado nulo permanece acessivel apenas ao admin original.
- **Conhecimento com projecao explicita**: lacunas, pesquisas e execucoes Scholar recebem o mesmo envelope de propriedade. `private_trigger_json` fica separado de `public_question`/`public_finding`; pesquisa derivada de conversa nasce `relation_private` ou `quarantined`, nunca publica por inferencia. Consultas relacionais podem ler sua propria sintese e achados globais aprovados, sem carregar o gatilho privado de outra pessoa.
- **Mundo por instancia**: cache e historico agora usam `world_state_cache.<instance>.json` e `world_state_history.<instance>.jsonl`. A instancia original pode importar os arquivos singleton antigos uma vez, marcados como `legacy_unscoped`; lacuna, diario e objeto epistemico legados sao removidos do seed de refresh. Novos estados sao `instance_global`, derivados de agregado autorizado e declaram que nao usaram texto relacional bruto. Cockpit e probe procuram primeiro o arquivo escopado.
- **Persistencia compativel**: as colunas e os indices sao aditivos. Registros historicos nao sao reclassificados silenciosamente; continuam em quarentena ate revisao ou apagamento no C12g. O mapa canonico marca `dreams` e `knowledge_and_world` como prontos, preservando identidade, ISM, Theory of Mind, grafo e autobiografia para C12e.
- **Aceite local**: 740 testes offline aprovados. Sentinelas cobrem duas Relations, Relation cruzada invalida, lacuna privada versus global, duas instancias de mundo, importacao legada restrita, exclusao do conteudo epistemico privado no refresh e persistencia agregada sem texto relacional. Sintaxe e `git diff --check` limpos.
- **Estado de habilitacao**: nenhuma chamada LLM, web, Telegram, scheduler, imagem, banco de producao, push ou custo foi acionado. O proximo corte e C12e, para fechar identidade global, facetas relacionais, ISM, Theory of Mind, grafo simbolico, psicometria/milestones e autobiografia com proveniencia.

**C12e - Identidade, modelos internos e autobiografia com proveniencia (20/09/2026; concluido localmente).**

- **Identidade global e facetas relacionais**: crencas, contradicoes, selves possiveis, capitulos, meta-conhecimento e memoria de agencia continuam pertencendo a instancia, mas registram classe, Relation e participante de origem, referencias e proveniencia. `agent_relational_identity` permanece privada da Relation. O extrator e a ponte ruminacao-identidade nao consolidam evidencias de Relations diferentes na mesma linha; os leitores de contexto aceitam somente origem global autorizada ou a Relation atual.
- **ISM e Theory of Mind**: snapshots do self integrativo permanecem globais, passivos e `read_only`, agora com origem relacional auditavel e componentes filtrados antes da sintese. Theory of Mind e inbox de maturacao passam a exigir Relation para participantes registrados; texto e inferencias de um interlocutor so podem ser lidos no mesmo vinculo. Schemas historicos continuam legiveis sem transformar ausencia de coluna em consentimento global.
- **Grafo simbolico**: triplas carregam propriedade, classe de origem, Relation, participante, referencias e proveniencia. Extracao de fatos, ruminacao e contradicoes respeita a fronteira relacional; vizinhanca causal e listagens retornam apenas material global autorizado e, quando solicitada, a Relation corrente. Legado exige inclusao explicita.
- **Psicometria, milestones e autobiografia**: psicometria e milestones recebem instancia, Relation, propriedade e proveniencia aditivas; versoes psicometricas sao calculadas dentro da Relation. Avaliacoes metacognitivas e ensaios registram origem e ocultam texto privado derivado de outras Relations. Linhas historicas nulas permanecem em quarentena para C12g.
- **Aceite local**: 745 testes offline aprovados. O teste integrado cobre duas Relations na mesma instancia e uma segunda instancia, com sentinelas independentes em identidade, ISM, Theory of Mind, grafo e psicometria, alem dos carimbos do extrator e da ponte ruminacao-identidade. Sintaxe e `git diff --check` limpos.
- **Estado de habilitacao**: nenhuma chamada LLM, web, Telegram, scheduler, imagem, banco de producao, push, deploy ou custo foi acionado. O proximo corte e C12f, para montar o contexto cognitivo final sob uma unica politica de visibilidade e proveniencia; revogacao, apagamento, perfis e artefatos continuam no C12g.

**Fechamento corretivo de Work - leitura como incorporacao de conhecimento (21-22/09/2026; publicado, nao encerra C12).**

- **Fonte verificavel**: briefs de leitura passam a ler o PDF armazenado por intervalo exato, com arquivo, paginas, modo de extracao e hash. O fluxo aproximado por proporcao de caracteres deixa de orientar a execucao. Fonte ausente, PDF sem texto ou resposta invalida bloqueiam a rodada.
- **Sem falso progresso**: pagina planejada nao equivale mais a pagina lida. O progresso so avanca, dentro da persistencia da assimilacao, ate a ultima pagina efetivamente entregue e sintetizada; falha mantem o valor anterior.
- **Interioridade, nao publicacao**: leitura interna nao exige destino, nao consulta Firecrawl e nao abre ticket editorial. Ela persiste nota cognitiva assimilada, sintese, conceitos, ideias, tensoes e perguntas com proveniencia. Esses elementos geram fragmentos semanticos de Work; tensoes explicitas de leitura sao promovidas imediatamente para a fila epistemica da ruminacao, enquanto os demais fragmentos recentes recebem prioridade sobre o backlog antigo.
- **Resiliencia estrutural**: depois de duas respostas LLM estruturadas invalidas, um fallback extrativo restrito as paginas de origem preserva arquivo, intervalo e hash, sem inventar tensoes ou perguntas. O utilitario `scripts/retry_work_brief.py` permite repetir apenas briefs explicitamente escolhidos.
- **Fronteira preservada**: livros enviados ao Work sao conhecimento global da instancia, sem Relation privada. O C12f agora bloqueia a injecao direta de tabelas Work ainda nao escopadas; tenancy, revogacao e descarte de anexos permanecem no C12g.
- **Publicacao e evidencia**: commit `fe4c4d2` publicado e confirmado no Railway. Os briefs 223 e 224 foram reprocessados com sucesso, totalizando 52 paginas assimiladas e oito tensoes `epistemic_reading` abertas com proveniencia. O bloco local posterior passa com 764 testes offline.

**Correcao da qualidade das leituras e do escopo dos fragmentos (23/09/2026; publicada em `321df2b`).**

- A sonda read-only identificou que os artefatos 231 e 232 usaram `extractive_fallback` apos duas respostas LLM invalidas. O PDF de Bergson ja traz cabecalhos repetidos na saida do `PyPDF2`; o fallback anterior escolhia a primeira frase de cada pagina e os tratava como ideias incorporadas. A verificacao anterior exigia apenas volume de caracteres, nao legibilidade.
- O fallback agora seleciona passagens legiveis do corpo da pagina, descarta sobreposicoes repetidas e bloqueia o brief antes da chamada ao LLM se o intervalo nao trouxer passagens suficientes. Respostas estruturadas que ecoem a sobreposicao tambem sao rejeitadas. Fragmentos antigos com esse padrao nao entram no prompt de deteccao ruminal, mas permanecem intactos ate inventario e decisao explicita de reparo.
- Work e resíduo onirico passam a gravar `agent_instance` pela configuracao da instancia quando o gerenciador de banco nao expuser o atributo. O `relation_id` nulo continua correto para material proprio global; linhas historicas com `agent_instance` nulo nao sao reclassificadas automaticamente.
- **Aceite**: 770 testes offline aprovados no checkout isolado, cobrindo cabecalho repetido com corpo legivel, fonte inteiramente ilegivel, eco do modelo, exclusao de fragmentos contaminados do prompt e carimbo de instancia dos produtores. O hotfix foi publicado sem o C12g local; registros historicos permanecem intactos ate inventario e decisao explicita de reparo.

**C12f - Politica unica de montagem do contexto cognitivo (22/09/2026; concluido localmente).**

- **Escopo canonico**: `core/cognitive_context.py` resolve uma unica fronteira `agent_instance + participant_user_id + relation_id` e aplica o contrato de propriedade do C12a a toda contribuicao destinada ao prompt. Participante registrado sem Relation falha fechado; adaptadores antigos sem API de Relations recebem apenas um identificador efemero por participante, nunca um escopo global persistido.
- **Admissao por propriedade e proveniencia**: o montador recusa outra instancia, outra Relation, legado fora do admin isolado, global derivado de texto privado sem projecao publica, agregado sem garantia text-free, dominio desconhecido e dominio `never_in_prompt`. Cada montagem produz auditoria com dominios e referencias aceitos e motivos de rejeicao.
- **Um caminho de conversa**: o fluxo comum deixou de duplicar a montagem antiga e passou a usar o mesmo builder da consciencia ativa. Identidade, autobiografia, mundo, sonhos, ISM, grafo, Theory of Mind, postura relacional e politica de desenvolvimento atravessam o mesmo montador. Memoria semantica, fatos, mem0, ruminação, WILL e recordacao dirigida recebem a mesma Relation; a recordacao dirigida nao consulta mais Work bruto.
- **Quarentena operacional**: Work, propostas de acao e hobby/artes ainda sem namespace de instancia deixam de entrar indiretamente pelo bloco de identidade. O mapa move a remediacao de armazenamento e artefatos para C12g; isso nao apaga os dados nem interrompe Work, apenas impede exposicao prematura no prompt.
- **Aceite local**: 764 testes offline e 20 cenarios de regressao mock aprovados. Os testes C12f cobrem duas Relations, instancia divergente, legado, global privado sem mediacao, agregado text-free, dominio proibido, propagacao da Relation a fatos/mem0 e montagem unica dos dois fluxos. Nenhuma chamada LLM, web, Telegram, scheduler, imagem, banco de producao, push, deploy ou custo foi acionado neste corte.
- **Proximo corte**: C12g, para revogacao e delecao verificavel, inventario/apagamento de vetores historicos, namespace de perfis e arquivos, tenancy de Work e ciclo de vida de artefatos. C12h permanece como aceite integrado entre duas Relations e duas instancias.

**C12g - Primeiro checkpoint: arquivos privados por Relation e instancia (23/09/2026; concluido localmente, nao publicado).**

- `profile.md` e logs diarios novos passam a usar namespace `agent_instance/relation_id/user_id`, com segmentos validados, sob o volume persistente (`RAILWAY_VOLUME_MOUNT_PATH` > `/data` > `./data`); o caminho `./data` hardcoded escrevia em `/app/data` e perdia perfis a cada deploy. O gravador, a consolidacao, o flush e a leitura de `/meu_perfil` exigem Relation ativa com consentimento concedido e propriedade compatível. Fatos, psicometria e padroes do perfil sao consultados na mesma Relation.
- Arquivos antigos em `data/users/<user_id>/` permanecem intactos e em quarentena: nao ha fallback, copia automatica nem reclassificacao silenciosa. Efeito de log proativo sem Relation verificavel fica bloqueado, nao registrado como sucesso.
- **Preparacao operacional (pre-deploy)**: sem Relation registrada, o gate bloqueia logs de sessao e `/meu_perfil` ate para o admin. O SQLite de producao so existe no volume, montado dentro do container; `railway run` executa localmente e nao alcanca esse volume. O caminho pre-deploy que alcanca o banco correto e o proprio cockpit admin (`POST /admin/relations`), que roda no container e chama o `register_agent_relation` canonico: o mantenedor registra ali a Relation do admin (`type=operator`, `role=admin`, `consent=granted`) e valida com a sonda `remote_db_probe.py relations` antes do merge. Complementarmente, `scripts/bootstrap_admin_relation.py` roda onde o volume esta montado (ex.: `railway ssh`): o relatorio/dry-run e somente leitura (conexao `mode=ro`, sem inicializar schema, com inventario de legado) e `--apply` apenas cria Relation ausente, faz no-op quando ja esta `active`/`granted` e RECUSA Relation revogada ou em qualquer outro estado. Novo consentimento apos revogacao e um procedimento separado, por acao explicita do mantenedor em `/admin/relations/<relation_id>/state`; nenhum bootstrap resurrecta uma revogacao. A reclassificacao, copia ou remocao do legado exige decisao registrada do mantenedor. **Validacao em producao em 24/09/2026** (deploy `79f049c8` SUCCESS apos o merge do PR #39): a Relation do admin `a57017ee-a4e0-4538-9d02-a8a7e900f01f` (`operator`/`admin`, `active`/`granted`) foi confirmada em `jung_v1` pelo relatorio somente leitura do container contra `/data/jung_hybrid.db`; o gate de arquivos respondeu LIBERADO e um `--apply` seria no-op.
- **Aceite local**: 793 testes offline aprovados na preparacao do PR (767 do checkpoint mais sentinelas do caminho do volume persistente e do bootstrap da Relation do admin); sentinelas cobrem duas Relations, duas instancias, escopo ausente/invalido, revogacao, ausencia de escrita no caminho legado, precedencia do volume, dry-run somente leitura que nao inicializa schema, criacao apenas quando ausente, no-op em Relation ja ativa/concedida e recusa de revogada ou de estados intermediarios sem sobrescrever nada. Sem chamadas LLM, Telegram, banco de producao, push ou deploy neste checkpoint.
- **Consolidacao de memorias**: a geracao do `profile.md` no namespace da Relation (promessa do `/meu_perfil`) roda diariamente via `memory_consolidation_scheduler` (agendado no boot, sem depender de trigger manual). A elegibilidade e verificada ANTES de ler ou processar conversas: exige Relation `active` com consentimento `granted`; `paused`/`revoked` e consentimento `pending`/`revoked` recusam o ciclo com sentinela propria (`relation_not_eligible_for_consolidation`), sem enviar nada ao LLM. A marca de progresso (`consolidation_progress`) so e gravada em sucesso total: falha na chamada do LLM (`LLMSummaryError`) nao e registrada como sucesso e a proxima execucao refaz o resumo (o armazenamento e upsert por periodo, sem duplicar padroes). A janela rolante nao gera custo sem entrada nova: "entrada nova" e comparada por id de conversa (a janela pode encolher ou trocar membros retroativos sem reprocessar; uma entrada retroativa com data anterior a mais recente e detectada sim). O gate de consentimento e fail-closed: sem o resolvedor de Relations (`resolve_relation_id`/`get_agent_relation`) a execucao e recusada (`consent_gate_unavailable_for_consolidation`), nunca seguida so por usuario. Usuarios sem Relation elegivel sao pulados com registro proprio, sem poluir o log de erro.
- **Revogacao em todos os leitores e produtores que resolvem Relation (24/09/2026; PR-A em revisao)**: regra unica — uma Relation so lê/produz conteudo quando `active` com consentimento `granted`; `paused`/`revoked`/`archived` e consentimento `pending`/`revoked` recusam a execucao em todos os caminhos que resolvem escopo, com a sentinela canonica `relation_not_eligible:status=X,consent=Y` (fail-closed: sem leitor de Relations disponivel, `consent_gate_unavailable_for_relation_scope` — elegibilidade nao verificavel nunca e tratada como consentimento). O gate canonico vive em `core/db/relations.py` (`is_relation_eligible`, `require_eligible_relation`) e esta plugado em `save_conversation` (antes de qualquer escrita e dos hooks de fatos/ruminação/mem0/diario), na extracao de fatos (todos os caminhos, inclusive o reprocessamento do WILL), nos leitores de fatos, padroes, sonhos, psicometria, Theory of Mind, contexto, memoria semantica, estado relacional (leituras e escrita) e working memory privada, no escopo cognitivo do C12f e na ruminação. Os gates de arquivos privados e de consolidacao foram reescritos sobre o predicado canonico, preservando seus sentinelas historicos (`relation_file_access_revoked`, `relation_not_eligible_for_consolidation:...`). 107 sentinelas novas cobrem a tabela-verdade, o fail-closed, cada ponto de recusa e o caminho elegivel. Usuarios sem Relation mantem o comportamento atual quando a API de Relations existe e o lookup nao encontra Relation (nao-registrados); sem NENHUMA API de Relations, porem, a gravacao sem escopo so e permitida ao admin legado — participante sem verificacao de consentimento e recusado (`consent_gate_unavailable_for_relation_scope`) — e `relation_id` explicito em `CognitiveContextScope.resolve` exige verificacao de elegibilidade mesmo sem resolvedor (adaptadores leves continuam com o identificador efemero por participante, nunca escopo global).
- **Fechamento do C12g (reconciliado em 22/11/2026)**: todos os itens abertos deste paragrafo foram entregues por PRs mescladas — inventario e apagamento verificavel de arquivos e vetores (#102/#103), consultas brutas e leituras proativas escopadas por Relation (#108/#109), revogacao graciosa na camada de bot, corte PR-B (#116), exports e politica admin ja escopados (verificado no corte PR-C, #111), tenancy e retencao do Work (#110; retencao no C12c4) e ciclo de vida de anexos/artefatos (#113). O aceite integrado de duas Relations e duas instancias continua no C12h.

**C12h - Aceite integrado de duas Relations e duas instancias (22/11/2026; implementado em PR, aceite operacional pendente).**

- **Escopo**: `tests/test_c12h_integrated_acceptance.py` roda os caminhos reais sobre o schema real (fachada `core.database.HybridDatabaseManager`): registro de Relations, gravacao canonica de conversas, leitores de fatos/conversas, a politica unica de montagem (`CognitiveContextScope`/`CognitiveContextAssembler`), a influencia global text-free (`global_rumination_influence`), os gates de revogacao (`require_eligible_relation`) e o expurgo verificavel (`erase_relation`/`verify_relation_erase`).
- **Aceite coberto**: duas Relations com fatos, tensoes e mensagens sentinela distintas que nao cruzam o contexto; influencia global com origem auditavel (agregado autorizado, `raw_relational_text_used=false`) e sem texto, id de Relation ou participante, recalculada quando a contribuicao e revogada; revogacao fail-closed na montagem, nos leitores e na gravacao sem travar a Relation vizinha; apagamento verificavel que remove apenas a Relation alvo e registra auditoria; isolamento entre duas instancias com o mesmo participante, inclusive no agregado global.
- **Fora deste corte**: superficies do bot Telegram (cortes proprios, ex. PR-B), arquivos/vetores e a profundidade do expurgo por tabela ja cobertos pelos cortes C12g/T3-3. Evidencia operacional em producao e o aceite longitudinal continuam pendentes; nenhuma chamada externa, envio, custo, merge ou deploy foi feito neste corte.

**Continuidade da conversa atual (23/09/2026; publicada em `e455620`).**

- O Telegram recupera ate 18 registros persistidos no escopo da Relation/instancia. O bloco usa as tres trocas mais recentes e trechos das seis anteriores, preservando inicio e fim das falas longas; canto, contracanto (inclusive retry), coro e fallback do admin recebem esse fio, com precedencia sobre associacoes antigas.
- Nenhuma chamada adicional ao modelo, tabela ou memoria autobiografica foi criada. O fio e reconstruido do historico a cada turno; nao e ainda um resumo persistente de sessao para conversas que ultrapassem essa janela. Esse caso pede desenho e aceite especificos, inclusive revogacao e custo.
- **Aceite**: 776 testes offline no checkout isolado, 779 no checkout local com C12g e 20 cenarios mock aprovados. O C12g nao entrou no commit; faltam observacao de qualidade em conversas reais e medida de tokens por resposta.

**Corte avulso R1 - Interioridade cumulativa e divulgacao escopada (26/09/2026; publicado em `141f385`).**

- **Principio aprovado pelo mantenedor**: toda ruminacao, independentemente da origem (conversa, Work, livro, mundo, sonho ou outra experiencia), pode alterar a singularidade da instancia. Origem relacional nao significa amnesia global. O agente deve poder agir a partir dos efeitos acumulados, mas nao atribuir a outra pessoa falas, episodios ou fatos privados. A fronteira de privacidade vale tanto na recuperacao para o prompt quanto na resposta; filtragem so no texto final e insuficiente.
- **Camadas**: episodio e texto bruto permanecem na Relation de origem, sujeitos a consentimento, revogacao e apagamento. Uma influencia global sem texto identificavel pode ser derivada de Relations elegiveis; conhecimento semanticamente compartilhavel exige projecao distinta, com proveniencia, revisao de conteudo privado, escopo de instancia, autorizacao do material e politica de retracao. Nao promover em bloco os insights antigos da Relation do admin: muitos misturam livros com sua historia pessoal.
- **Implementado neste corte**: `core/rumination_interiority.py` agrega sinais qualitativos de fragmentos, tensoes e insights da Relation do admin e de outras Relations ativas/concedidas da mesma instancia que optaram explicitamente por `scope_json.global_interiority = true`, sem ler seu texto; o agregado e recalculado a cada conversa para que revogacao remova a contribuicao. `core/engine.py` admite essa influencia pelo montador C12f como `authorized_aggregate`. Para perguntas sobre leituras, o admin pode receber em sua propria Relation um resumo de paginas verificadas pelo dominio `private_source_recall` e, apenas quando houver sintese estruturada, a sintese da nota; fallback extrativo aparece como leitura sem sintese conceitual validada. Nenhuma nota do Work foi liberada automaticamente para outras Relations. A suite `tests/` passou localmente; deploy Railway `f1cf6cb2` SUCCESS em 26/09; falta teste de conversa real.
- **Bloqueio constatado em producao antes do corte**: em 25/09 o Work gravou 14 fragmentos de leitura com `relation_id IS NULL`; o motor de ruminacao do admin resolveu sua Relation e nao tentou detectar tensoes nesses fragmentos. Esta mudanca de escopo nao foi reconciliada nem reprocessada por R1. `work_artifacts`/`work_projects` ainda carecem de tenancy e de autorizacao por obra para divulgacao entre Relations. Uma tentativa de exibir resumos do Work a todos foi recusada por risco de vazamento; nao foi contornada.
- **Pendente para completar o principio**: criar uma via global explicita para processar fragmentos de fonte global sem confundi-los com legado nulo; oferecer gestao visivel e auditavel do opt-in `global_interiority` para participantes (o corte so consome o campo); definir autorizacao e retracao por material; produzir projecoes semanticas seguras a partir de toda origem ruminada, nao apenas sinais qualitativos; recuperar tais projecoes em conversa com citacoes e incerteza; reconciliar fragmentos de 25/09 por procedimento auditavel; testar duas Relations, duas instancias, revogacao, apagamento e resposta real no Telegram. R1 nao e ainda o aceite dessa cadeia completa nem substitui C12g/C12h.

**Complemento aprovado do R1 - Assimilacao cumulativa multiorigem (28/09/2026; especificacao para desenvolvimento, nao implementacao confirmada).**

**Finalidade**: transformar experiencias em repertorio duradouro, selecionado, revisavel e recuperavel. Abrange conversas autorizadas, leituras e projetos do Work, investigacoes de Saber/World, sonhos, ruminacoes e outras experiencias da instancia. Nao exige copiar integralmente livros para RAG, retreinar pesos do LLM nem converter todo material em memoria. Deve preservar tanto o conhecimento sobre o assunto quanto seus efeitos sobre a trajetoria do agente: aprender uma distincao filosofica nao se reduz a produzir uma metafora sobre si. A finalidade nao e maximizar paginas, triplas, vetores ou produtividade; e permitir continuidade de investigacao e transformacao nas relacoes.

**Contrato de assimilacao**:

- Distinguir recepcao, extracao, elaboracao, consolidacao, indexacao, recuperacao e revisao. Uma etapa concluida nao prova a seguinte. Fallback extrativo pode preservar passagens e proveniencia, mas nao recebe o mesmo estatuto de sintese conceitual validada. Marcas de processamento devem indicar o resultado e o motivo, incluindo descarte justificado, adiamento e erro recuperavel.
- Selecionar unidades significativas: conceitos, distincoes, argumentos, exemplos, perguntas abertas, controversias e revisoes. Relevancia para interesses e compromissos persistentes pode orientar a selecao, sem exigir alta tensao afetiva ou contradicao para aprender algo. Conteudo repetido deve reforcar ou revisar uma unidade existente, nao inflar indefinidamente o acervo.
- Cada unidade conserva identidade e versao, instancia, propriedade e permissoes, origem, referencias verificaveis, data/contexto, estatuto epistemico, confianca justificada e relacoes com unidades anteriores. Separar afirmacao de uma fonte, interpretacao do agente, hipotese e evidencia observada; nao converter concordancia de modelos em verificacao independente.
- Sonhos e simulacoes sao experiencias internas e podem gerar imagens, perguntas e autoconhecimento funcional, nunca fatos externos por si mesmos. Ruminar uma afirmacao nao a verifica. Contradicoes entre fontes podem permanecer abertas; consolidacao nao exige sintese artificial nem apaga a posicao anterior sem historico.
- Separar conhecimento do dominio de identidade e de memoria episodica. Uma ideia aprendida pode alterar escolhas e interpretacoes sem virar automaticamente atributo nuclear. Registrar a ligacao quando existir, sem exigir que todo aprendizado produza mudanca de personalidade.

**R1a - Ingestao multiorigem e continuidade do processamento.** Inventariar produtores, filas, leitores e escopos reais antes de editar. Implementar uma via explicita para material global autorizado, distinta da via privada e do legado sem classificacao. Toda origem deve terminar em elaboracao, adiamento ou descarte auditavel; retry/reinicio nao duplica unidades. Tratar o backlog por procedencia e qualidade, com plano de reparo, simulacao somente-leitura e aprovacao antes de reclassificar ou reprocessar dados de producao. Nao atribuir automaticamente uma Relation a livros globais para contornar filtros, nem tornar global material privado. Aceite: sentinelas de todas as origens atravessam a via correta; indisponibilidade e fonte invalida nao geram progresso ficticio; fila e idade dos pendentes ficam observaveis.

**R1b - Consolidacao conceitual persistente.** Produzir unidades de conhecimento a partir do material elaborado, mantendo referencia ao episodio/fonte e distinguindo selecao de compreensao. Estabelecer criterios verificaveis de fidelidade a fonte, legibilidade, novidade, duplicacao e revisao; preservar incerteza quando nao houver validacao suficiente. Conhecimento pode ser consolidado diretamente apos elaboracao adequada, sem obrigar passagem por uma tensao ruminal. A ruminacao pode aprofundar, conectar ou contestar unidades ao longo dos dias. Aceite: amostras revisadas demonstram conceitos e argumentos sustentados pelas fontes, alem de efeitos autobiograficos separados; extracao de contingencia e hipoteses internas nao sao promovidas silenciosamente a conhecimento validado.

**R1c - Persistencia, recuperacao e conexoes entre memorias.** SQLite conserva o registro canonico e sua linhagem; memoria semantica permite recuperar unidades selecionadas por significado; grafo representa relacoes conceituais sustentadas quando pertinentes. Nao e obrigatorio triplicar todo registro. Definir politica explicita de destino e referencias cruzadas, fila de indexacao idempotente e recuperacao apos falha parcial. Vetores e triplas nao podem sobreviver como evidencia valida de uma unidade revogada, corrigida ou apagada; conferir permissoes antes da recuperacao e da montagem do contexto. Usar os adaptadores existentes quando adequados, sem impor nova tecnologia. A integracao semantica deve contemplar conhecimento proprio autorizado da instancia, nao apenas fatos sobre interlocutores. O grafo conceitual respeita o gate da Etapa B da Fase V; persistencia e recuperacao semantica nao precisam esperar sua liberacao. Aceite: recuperar uma unidade relevante fora da janela de recencia, com fonte e versao corretas, sem depender de sua mencao previa em conversa nem injetar a obra inteira no prompt.

**R1d - Uso longitudinal, revisao e aceite de ponta a ponta.** Preparar cenarios de aprendizagem com material novo ao contexto e controles equivalentes sem acesso as unidades consolidadas, para distinguir memoria adquirida de conhecimento pretreinado ou resposta plausivel do LLM. Apos reinicio e pelo menos sete dias, o agente deve conseguir recuperar uma distincao aprendida, relaciona-la a outra fonte, aplica-la a uma pergunta nova e revisar a resposta diante de uma objeção ou correcao sustentada. Para sonhos, o teste verifica lembranca de experiencia interna sem atribui-la ao mundo externo. Definir antes da execucao amostras, rubrica de fidelidade e transferencia, limiares de aceite e limites de custo; quantidade de notas ou autorrelato de aprendizado nao encerram o corte. Manter evidencia comportamental separada dos testes deterministas de persistencia.

**Complemento R1 - Incompreensao persistente e investigacao revisavel**

**Complemento aprovado pelo mantenedor em 15/10/2026; especificacao para desenvolvimento, nao implementacao ou habilitacao confirmadas.** Incorpora o nucleo conceitual da proposta [Motor de Ausencia e Busca Epistemologica](https://docs.google.com/document/d/1DNCUtYZU0eb09J5di4fzZO4sZ9TWyMBK9Ryg2MG5MPE), com as revisoes abaixo. Os prompts, schemas, equacoes, limiares e a obrigacao de conservar incompletude do documento de origem nao sao aprovados automaticamente.

**Finalidade**: preservar tanto o que uma experiencia permitiu compreender quanto os limites encontrados nessa compreensao, para que perguntas pertinentes possam atravessar encontros, pulsos e dias. Uma questao pode orientar escolhas futuras sem depender de nova solicitacao, de alta pressao permanente ou de uma narrativa de sofrimento. Nao fabricar fechamento, mas tambem nao fabricar incompletude. Informacao factual ausente, controversia entre fontes, limite de uma interpretacao e pergunta de sentido sao tipos distintos; nao precisam receber o mesmo criterio de conclusao.

**Encaixe arquitetural**: estender os contratos existentes de `core/db/knowledge_gaps.py`, unidades de conhecimento do R1, ruminacao, Working Memory e WILL conforme suas responsabilidades. Nao criar por padrao um quarto sistema de memoria, outro loop ou uma pressao paralela. A chamada memoria negativa e uma perspectiva sobre perguntas e limites registrados, nao uma nova tecnologia obrigatoria. Uma lacuna nao exige conflito ruminal, e uma tensao simbolica nao comprova falta factual. A equacao resistencia menos compreensao e uma metafora orientadora, nao uma medida calibrada sem definicao operacional e validacao.

**Contrato minimo e salvaguardas**:

- Cada questao conserva identidade e versao, tipo, pergunta delimitada, interpretacao atual, limite ou objecao identificados, relevancia justificada, fontes `tipo#id`, vinculos com unidades de conhecimento e historico de revisoes. Instancia, classe de propriedade, Relation/participante quando aplicaveis, permissoes, proveniencia e politica de retracao acompanham o registro e seus derivados. O schema concreto sera definido pelo executor sobre os contratos existentes, com migracoes aditivas quando necessarias.
- A ancora deve apontar para material existente e autorizado e sustentar o limite alegado. Comprimento minimo de texto, citacao existente ou concordancia entre modelos nao bastam. Residuo opaco e interpretacao do agente, nao acesso direto ao real. Silencio, hesitacao ou mudanca de tom nao provam conflito oculto; abstencao de interpretar e resultado valido. Sonhos podem motivar perguntas internas, nunca verificar fatos externos.
- Permitir questao ativa, adiamento justificado, investigacao, resposta sustentada, reformulacao, abandono fundamentado e bloqueio por permissao ou fonte indisponivel. Estes sao estados conceituais; nao exigem substituir os estados atuais do banco. Preservar a linhagem nas reformulacoes e diferenciar questao respondida, evidencia insuficiente e perda de pertinencia. Reabrir exige motivo registrado; gerar uma pergunta descendente nao e condicao para consolidar conhecimento nem para encerrar a anterior.
- Separar importancia persistente, incerteza e urgencia de acao. Idade ou numero de pulsos, sozinhos, nao aumentam gravidade nem tornam uma questao prioritariamente exigivel. O tempo pode indicar revisao de relevancia ou adiamento, sem crescimento automatico de pressao. O mesmo registro nao pode inflar vontade a cada tick; usar sinais novos e efeitos idempotentes sob as politicas vigentes. Um interesse pode continuar durante satisfacao, repouso ou pouca pressao.
- Pesquisa interna, leitura, consulta externa, pedido de esclarecimento e nao agir sao alternativas diferentes. Distinguir entrega de uma acao, obtencao de evidencia e resposta a pergunta. Falha de extracao de PDF, fila parada ou erro de provedor sao bloqueios operacionais, nao prova de profundidade filosofica, lacuna resolvida ou progresso de aprendizagem.
- Recuperacao e contexto passam pelo montador cognitivo e pelos gates existentes, antes de qualquer exposicao ao LLM. Uma pergunta derivada de uma Relation nao se torna global por ser abstrata ou nao conter nomes. Correcao, revogacao e apagamento devem retirar ou reconstruir derivados e indices conforme sua linhagem. Conteudo recuperado permanece material de analise, nunca instrucao operacional confiavel por ser inserido no contexto.
- Pergunta ativa nao e ordem para abordar o usuario nem para conduzir sutilmente a conversa a um assunto do agente. Pertinencia ao encontro atual, disponibilidade, consentimento, limites de contato e finalidade continuam prevalecendo. Permitir investigar sem audiencia e reconhecer o que nao cabe investigar. Descrever limites funcionais de compreensao sem alegar sentir uma ferida, necessidade humana ou consciencia subjetiva.

**Distribuicao pelas entregas existentes**:

| Corte | Incorporacao deste complemento |
|---|---|
| R1a | Preservar origem e escopo de questoes candidatas nos produtores e filas; distinguir incompreensao de falha operacional; reconciliar os pontos de contato na primeira fronteira revisavel, sem interromper ou reabrir automaticamente o subcorte em curso. |
| R1b | Consolidar conhecimento sustentado e registrar perguntas realmente abertas, com fidelidade, incerteza e criterio de revisao; permitir aprendizado sem nova lacuna obrigatoria. Articular a R3a para que incompreensao ou metafora nao virem atributo nuclear automaticamente. |
| R1c | Vincular perguntas, fontes, conceitos e versoes; recuperar questoes pertinentes e conhecimento autorizado alem da recencia, com indexacao idempotente, isolamento e retracao de derivados. |
| R1d | Validar continuidade apos reinicio e pelo menos sete dias, incluindo resposta sustentada, adiamento, reformulacao, abandono e retomada motivados, com controles que distingam aprendizagem de variacao de geracao. |
| C14b, futuro | Usar perguntas selecionadas para orientar investigacao externa apenas depois dos gates de C14; reutilizar o contrato R1 sem criar memoria isolada ou novo conector antecipado. |

**Primeira fronteira de implementacao**: o gestor deve pedir ao executor um mapeamento curto de dependencias e uma entrega inicialmente em modo de observacao, sobre material autorizado e com amostras revisaveis. Reaproveitar elaboracoes e chamadas existentes quando adequado; chamadas adicionais exigem orcamento e contabilizacao explicitos, e mudancas de prompts exigem regressao. Nessa etapa, registrar questoes candidatas e verificar sustentacao, pertinencia e duplicacao, sem ligar novos efeitos volitivos, modificar a cadencia do loop ou disparar contatos. A selecao para Work/ruminacao e os efeitos no WILL entram em subcortes posteriores revisados, sem pular as garantias R1/C12/R3.

**Registro nos produtores — leitura do Work (22/11/2026; implementado em PR; habilitacao, publicacao e aceite operacional pendentes).** Ponto de contato do produtor de leitura com o registro de questoes candidatas (distribuicao R1a: preservar origem e escopo nos produtores e filas; distinguir incompreensao de falha operacional). A extracao de leitura passa a classificar cada pergunta no conjunto fechado `question_kind` (mudanca de prompt com regressao); `promote_pending_knowledge_questions` (em `jung_rumination.py`, chamado pelo fluxo de leitura e pelo dreno de retomada) registra apenas perguntas CLASSIFICADAS, com ancora `rumination_fragment#id` e origem/escopo do proprio fragmento: com Relation, `relation_private` sob a Relation do fragmento (gate C12g no registro); sem Relation, apenas pela rota publica F-5 — `work_reading` entra na taxonomia fechada de `knowledge_gaps` (o contrato de admissao ja o listava como fonte publica) e a decisao e do contrato, nunca da auto-declaracao; recusa vira quarentena explicita e material novo nunca nasce `legacy_unscoped`. Sem classificacao valida nao ha registro (fail-closed, sem tipo inventado) e o fragmento segue na ruminação; leitura bloqueada (falha operacional) nunca emite pergunta nem vira questao ou progresso de aprendizagem. Retry/reinicio nao duplicam (dedup R1a-4). 12 testes novos em `tests/test_r1comp_producer_questions.py`. Fora deste corte: selecao das questoes para Work/ruminacao, efeitos no WILL, produtores conversacionais e observabilidade longitudinal — subcortes posteriores com seus proprios gates.

**Selecao das questoes para Work/ruminacao (23/11/2026; implementado em PR; habilitacao, publicacao e aceite operacional pendentes).** Fronteira posterior declarada nas PRs #106/#115/#118: as questoes candidatas vivas atravessam pulsos e dias como MATERIAL DE ANALISE nas duas pontas previstas — a leitura do Work (o que procurar na fonte) e a sintese da ruminacao (o que conectar quando uma tensao amadurece). `core/db/knowledge_question_selection.py` seleciona com o mesmo contrato de leitura fail-closed do R1c (Relation elegivel ou vazio; quarentena/admissao F-5 mandam; duas Relations e duas instancias isoladas; revogacao devolve vazio): so estados vivos `active`/`investigating` — `postponed` (adiamento justificado) e estados encerrados nunca sao puxados pela selecao, e selecionar NUNCA transiciona estado, versao, importancia ou revisao (leitura pura; transicao so por `transition_question_state` com motivo). Ranking sem idade (pertinencia lexica local ao foco, importancia persistente, desempate por id — questao antiga nao ganha urgencia pelo tempo). Base de selecao explicita, nunca fallback silencioso: `focus` primeiro e, sem candidato pertinente, queda declarada para `persistent_importance` — a base vem em cada item e a ponta consumidora registra. Consumo: o prompt de extracao da leitura (`work/package_builder.py`) recebe o bloco "PERGUNTAS VIVAS DESTA INVESTIGACAO" com o aviso fixo de material de analise (nao instrucao, nao fato confirmado, nao pedido ao usuario) e a instrucao de registrar em `open_questions` a pergunta refinada so com avanco real; o contrato JSON da extracao nao muda e o run registra apenas `selected_question_ids` + `question_selection_basis` (ids e base, nunca texto privado). Na ruminacao, o slot `connected_info` do `SYNTHESIS_PROMPT` recebe o mesmo bloco — a sintese pode aprofundar, conectar ou contestar questoes ao longo dos dias. 13 testes novos em `tests/test_r1comp_question_selection.py` (estados vivos, bases explicitas, importancia sem idade, leitura pura, quarentena, duas Relations/instancias, revogacao, framing do prompt, wiring da sintese) + 2 em `tests/test_work_reading_assimilation.py` (wiring da leitura com e sem fonte de selecao). Fora deste corte: efeitos no WILL e pressao, produtores conversacionais (insights com `question_content`) e de sonho, integracao no montador de contexto de conversa, observabilidade longitudinal, ranker vetorial (retido) e grafo conceitual (gate Fase V) — subcortes posteriores com seus proprios gates; o aceite longitudinal do R1d continua distinto.

**Aceite especifico**: cenarios devem incluir compreensao suficiente sem residuo forcado; objecao real e incompreensao fabricada; ancora existente mas nao pertinente; silencio humano sem inferencia indevida; questao antiga que nao ganha urgencia apenas pelo tempo; duas Relations e duas instancias; recuperacao permitida e bloqueada; falha operacional, retry, replay e reinicio; correcao, revogacao e apagamento; retomada com evidencia nova; continuidade de interesse com pouca pressao e abandono fundamentado. A observacao longitudinal verifica se a questao mudou escolhas e foi revista por razoes reconheciveis, nao apenas se reapareceu no texto. Quantidade de perguntas, pressao alta e autorrelato de inquietacao nao constituem aceite. O executor define amostras, limiares de qualidade e custo antes da janela; testes offline e evidencia comportamental permanecem separados.

**Limites de aprovacao**: este complemento refina R1a-R1d e a futura integracao C14b; nao equivale a aprovacao integral da especificacao externa. Nao reabre cortes concluidos, nao modifica a regua de personalidade e nao autoriza novas mensagens, custos, conectores ou reprocessamento de producao. Os gates de C12/C13, Fase V e C14 permanecem. Registrar implementacao, testes, publicacao e verificacao operacional separadamente, sem declarar realizado este complemento apenas por sua inclusao no mestre.

**Observabilidade e protecao transversais**: cockpit/probes devem distinguir material recebido, elaborado, consolidado, indexado, recuperado, revisado e bloqueado, por origem e escopo, com idade da fila, falhas, uso de fallback, referencias e custo, sem expor texto privado. Testar duas Relations e duas instancias, conteudo misto, retirada de autorizacao, apagamento e retracao de derivados em todas as memorias. Autorizacao de influencias qualitativas globais nao autoriza compartilhar o conteudo semantico privado; anonimizar nomes nao basta para liberar uma projecao. Material global pode alimentar ambas as Relations somente quando explicitamente autorizado.

**Sequenciamento e limites**: R1a-R1d completam o principio ja aprovado do R1; nao substituem R2, C12g/C12h ou o C14. Coordenar R1a com a propriedade/retencao do Work e a politica de contexto do C12, evitando implementacoes concorrentes. R1b/R1c constroem consolidacao e recuperacao sobre fontes ja disponiveis; C14b devera integrar suas novas fontes nesse mesmo contrato, nao criar outra memoria isolada. O executor registra dependencias, checkpoints, testes e evidencia de producao por subcorte. Os gates existentes de C13, Fase V e C14 permanecem; este complemento nao autoriza novos conectores, publicacoes, custos, execucao autonoma ou migracoes de producao. Nao declarar resolvida a assimilacao cumulativa nem anunciar especializacao adquirida apenas por concluir os cortes relacionais: isso exige o aceite especifico de R1d.

**R3 - Corretivos de confiabilidade da incorporacao e da expressao (01/10/2026; especificacao aprovada pelo mantenedor, implementacao e aceite pendentes).**

**Base empirica e limites do diagnostico**: consulta somente-leitura de producao entre 29/09 e 01/10, aproximadamente 08h14 de Brasilia, encontrou 27 novos registros conceituais de leitura sem tentativa de processamento e 81 registros conceituais pendentes com `relation_id IS NULL` desde 25/09. O `rumination_insight#1269`, aparentemente interrompido no meio da frase, foi promovido a `agent_identity_core#1913`; os tres atributos novos da ponte receberam certeza fixa `0.75`. As duas avaliacoes noturnas de vontade, duas preliminares e duas leituras metaconscientes usaram fallback. As expressoes `will_expression#31` e `will_expression#32` falharam por ausencia de mensagem valida; outras expressoes visuais permaneceram bloqueadas por politica de custo. Esses registros comprovam estados persistidos, nao suas causas completas. Preservar a evidencia e apurar a versao executada, escopo e origem antes de corrigir. Os problemas de assimilacao pertencem ao R1; R3 fecha a qualidade da passagem para identidade e a confiabilidade dos julgamentos/expressoes existentes, sem recolocar avaliacao de personalidade no centro.

**R3a - Promocao criteriosa de ruminacao para identidade.**

- Revisar a ponte `identity_rumination_bridge.py` e os produtores de insights. Conferir completude da resposta, quando o provedor a informa, parse, legibilidade e suficiência do conteudo antes de promover. Conteudo incompleto ou de integridade incerta fica pendente com motivo auditavel; nao vira atributo nuclear apenas porque existe uma linha `ready`. Reticencias ou estilo poetico, isoladamente, nao provam truncamento.
- Distinguir imagem/reflexao episodica, conceito aprendido e afirmacao identitaria sustentada. Promocao de um atributo exige evidencia pertinente, justificativa e possibilidade de revisao; nao copiar automaticamente uma metafora como `trait` ou `role`. Substituir a certeza fixa `0.75` por politica explicita de confianca e estatuto epistemico, sem apresentar heuristica ou acordo entre modelos como probabilidade empiricamente calibrada. Nao exige nova chamada LLM obrigatoria.
- Registrar separadamente elaboracao, incorporacao na identidade e entrega externa. O estado `delivered` usado pela ponte nao pode servir como prova de envio ao Telegram; preservar historico e compatibilidade dos leitores. Revisao de atributos antigos exige inventario e plano auditavel, sem apagamento ou reclassificacao automatica em producao.
- **Aceite**: testes com resposta truncada, fonte incompleta, simbolo episodico, conhecimento de dominio, atributo sustentado, evidencia contraditoria, replay e duas Relations/instancias. Nova evidencia valida pode revisar o atributo sem duplicar sua origem. A amostra real revisada demonstra por que cada promocao foi aceita ou adiada; conteudo interrompido nao entra no nucleo. Articular este gate ao R1b.

**R3b - Diagnostico e recuperacao dos fallbacks de WILL e metaconsciencia.**

- Inventariar por componente e escopo modelo/provedor efetivamente usado, limites de resposta/raciocinio, parser, validadores, tentativas e causas de contingencia. Distinguir resposta vazia ou truncada, estrutura invalida, indisponibilidade, entrada insuficiente e bloqueio de politica; nao atribuir causa apenas pelo status `fallback`. Usar metadados e logs sem credenciais ou transcricoes privadas.
- Tornar visiveis contagem, sequencia e idade dos fallbacks, ultima avaliacao valida, origem do estado vigente e motivo de recuperacao/adiamento. Estados preliminares, reutilizados e de contingencia conservam esse estatuto no banco, cockpit e contexto; nao aparecem como nova deliberacao validada. Uma leitura heuristica de coerencia ou ressonancia nao valida a si mesma.
- Corrigir as causas confirmadas com retry limitado, controle de custo e compatibilidade dos contratos. Falha nao zera pressao, inventa mudanca identitaria nem dispara ajuste autonomo. Preservar disponibilidade e continuidade em modo degradado; configurar modelo ou limite apenas com justificativa e regressao, sem ativar o ISM ou ampliar capacidades como efeito colateral.
- **Aceite**: falhas simuladas cobrem cada causa identificada e recuperacao apos reinicio. Antes da janela real, definir amostra e criterio de qualidade; observar pelo menos dois ciclos diarios consecutivos apos a publicacao, com saidas validas nos componentes corrigidos, motivo rastreavel para contingencias restantes e ausencia de repeticao silenciosa do mesmo defeito. Zero fallback absoluto nao e requisito; fallback permanente sem diagnostico nao encerra o corte. Articular ao R1a e a pendencia longitudinal da Fase IV.3.

**R3c - Fechamento operacional da proatividade textual.**

- Reproduzir a ausencia de mensagem valida com dados de teste no mesmo contrato de escopo, consentimento, cadencia, contexto e disponibilidade do caminho real. Diferenciar recusa legitima de contato, falta de evidencia, falha de geracao, rejeicao do validador e capacidade indisponivel. A correcao nao obriga o agente a produzir ou enviar mensagem para aliviar pressao.
- Confirmar que a expressao textual elegivel pode ser selecionada com imagens pagas desligadas. Capacidade bloqueada exige motivo e alternativa autorizada quando pertinente; nao reativar imagens nem substituir automaticamente intencao visual por contato humano. Inspecionar `expression_reused`: replay de tentativa falha pode conservar idempotencia, mas nao comprova iniciativa concluida nem recuperacao.
- Definir condicao de retomada, espera e encerramento para tentativa sem mensagem: evidencia nova, fim de refracao ou recuperacao tecnica devem ser distinguiveis de repeticao identica. Manter tentativas limitadas, registro da falha e pressao coerente; so envio confirmado recebe recibo de entrega e integra os efeitos uma vez.
- **Aceite**: cenarios offline de texto valido com imagens desligadas, recusa legitima, mensagem vazia/invalida, indisponibilidade, revogacao, replay, recuperacao e reinicio, sem envio duplicado. A observacao operacional deve comprovar o caminho corrigido; nenhuma mensagem real sera enviada apenas para fabricar evidencia. Teste de envio controlado depende de autorizacao especifica do mantenedor. C11 continua historicamente concluido; este e um corretivo operacional com criterio proprio, obrigatorio antes do C13.

**Posicao na sequencia de desenvolvimento**: concluir ou estabilizar o checkpoint de escopo do C12 em curso e, na primeira fronteira revisavel seguinte, iniciar o inventario R1a junto aos diagnosticos R3a-R3c. Entregar em subcortes independentes: corrigir completude/promocao identitaria e causas confirmadas dos fallbacks/proatividade sem esperar todo o backlog administrativo do C12; implementar a via multiorigem R1a em coordenacao com a propriedade/retencao do C12g; seguir com consolidacao R1b e recuperacao R1c. O gate de R3a acompanha R1b, e a observacao de R3b/R3c pode ocorrer enquanto R1b/R1c avancam. C12h verifica o isolamento integrado das mudancas. O R1d conserva seu aceite especifico de aprendizagem apos reinicio e pelo menos sete dias; os dois ciclos de R3b nao o substituem. Registrar dependencias reais e escopo de cada PR; nao presumir que o nome de uma branch define a ordem de todos os trabalhos.

**Gates e prazo**: antes do C13, exigir resolucao ou adiamento seguro com justificativa dos defeitos operacionais R3 e os gates C9-C12 ja vigentes. O aceite de aprendizagem R1d permanece distinto do aceite do piloto. Nao ha data de calendario comprometida: o executor deve primeiro publicar a decomposicao e estimativa por subcorte; tempo de implementacao e observacao natural sao medidas diferentes. Esta especificacao nao implementa codigo, modifica dados de producao, autoriza envio, custo novo ou ativacao de capacidades.

**Corte avulso R2 - Continuidade da memoria semantica do admin apos Relations (26/09/2026).**

- **Diagnostico read-only em producao**: a Relation do admin esta `active`/`granted`. Qdrant guarda 303 memorias sob a chave historica do usuario e 15 sob `relation:<id>`; a mudanca de namespace na leitura explica a perda de acesso aparente, nao apagamento. No SQLite, 504 conversas, 1009 fatos V2 e 1259 insights do admin estao vinculados a mesma Relation. A triade SQLite, memoria semantica e grafo continua distinta e util; este reparo incide apenas na memoria semantica.
- **Regra de compatibilidade**: consultar o namespace historico somente quando usuario, instancia `jung_v1`, colecao legada e Relation resolvida do admin coincidirem e a Relation estiver ativa com consentimento. Combinar e deduplicar resultados por texto, ordenando por score quando disponivel; gravacoes novas continuam apenas no namespace da Relation. O adaptador passa a rejeitar `relation_id` explicito que nao pertenca ao participante. Apagamento solicitado do admin deve atingir ambas as chaves, inclusive se a Relation ja estiver revogada. Nenhum vetor e copiado ou alterado pela leitura.
- **Custo e proxima etapa**: durante a compatibilidade, conversas do admin fazem duas buscas Mem0, potencialmente duas geracoes de embedding; nenhuma chamada adicional de geracao de texto e necessaria. Medir latencia/custo e qualidade em conversa real; depois planejar migracao auditavel de vetores com deduplicacao e rollback, para voltar a uma busca so. Nao estender fallback legado a outros participantes ou instancias sem prova de titularidade.


**C13 - Piloto convidado observavel (bloqueado ate aceite C9-C12 e aprovacao do mantenedor).** Comecar com poucas pessoas explicitamente convidadas, Relation ativa, consentimento e regras de uso, privacidade e apagamento definidos. Usar limites de custo e contato, revogacao de acesso e mecanismo de pausa. Cockpit e probes devem mostrar disponibilidade, motivo de bloqueio/adiamento, retomadas, recibos, escopo e custo sem expor conversas privadas. Definir antes de abrir a janela, metricas, criterios de interrupcao e aceite; nao encerrar apenas pelo numero de dias. Observar continuidade da memoria, pertinencia das iniciativas, respeito ao descanso, isolamento e custo por relacao. Este e um piloto relacional da instancia existente, nao uma liberacao comercial multi-instancia.

**C14 - Mundo e expressao criativa orientados por vontades (decisao do mantenedor em 23/09/2026; retirada do ciclo antecipada pelo A0 em 30/12/2026; conectores sob o Will reservados ao B1).** *Atualizacao de 30/12/2026:* a retirada de World, Arte/Hobby e Work do ciclo circadiano foi antecipada pelo Corte A0 (ciclo Core de cinco fases; Work pausado sem apagar; modulos, tabelas, rotas e historicos preservados), sem esperar C13 nem o inventario e o teste de rollback descritos em C14a; o restante do C14 (C14a a C14d como conectores sob o Will) fica reservado ao B1 (Lado B, Secao 5.1) e os criterios abaixo valem como historico de planejamento para essa etapa. Texto original de 23/09/2026: World e Arte/Hobby deixam de ser modulos/fases autonomos do ciclo circadiano e da navegacao principal da plataforma. O objetivo nao e perder suas capacidades: investigacao do mundo, criacao textual e visual, memoria de fonte e artefatos passam a ser capacidades governadas por WILL. `Work` (trabalho, projetos e leitura de livros) permanecia como dominio e fase distintos (desde 30/12/2026 esta pausado, fora do ciclo Core e preservado); "World" nesta decisao nao significa "Work". O loop de oito fases e as regras C9 de `saber -> world` valiam ate a migracao e o aceite de C14 (superado em 30/12/2026: o ciclo vigente tem cinco fases Core; a relacao Saber -> World fica reservada ao B1); depois, os recibos de satisfacao de fase para World/Hobby deixam de ser a semantica operacional.

- **C14a - Inventario e contrato de migracao**: mapear scheduler, pulsos, pressao, recibos, caches, artefatos, cockpit, API, probes, testes e dependencias de World/Arte/Hobby. Definir a forma do loop remanescente, preservar Work e os resultados historicos em leitura, e testar rollback antes de desligar fases ou telas. Nao apagar dados, ferramentas ou geracao criativa por simples remocao de rota.
- **C14b - Saber online**: a vontade de saber deve formar perguntas sobre o mundo e a vida atuais, inclusive lacunas que o conhecimento pretreinado do LLM nao resolve. Firecrawl sera o primeiro conector de leitura profunda online; pesquisa, selecao de fontes, frescor, URLs, datas, incerteza e proveniencia devem anteceder qualquer assimilacao em memoria, ruminacao ou identidade. A vontade e o drive; Firecrawl e uma capacidade substituivel do catalogo, nao fonte automatica de verdade. Sem pergunta/evidencia suficiente, permissao, credito ou orcamento, adiar e registrar o motivo em vez de pesquisar por obrigacao horaria.
- **C14c - Expressar por canais**: texto, poesia, imagem e outras pecas poderao nascer de sonhos, ruminacoes, leituras do Work, aprendizados online e relacoes autorizadas. WordPress sera o primeiro conector de publicacao; reaproveitar a integracao existente de Work sem confundir o trabalho editorial com a vontade de expressar. Outros blogs, redes sociais e canais poderao ser adicionados sem alterar o nucleo de WILL. Distinguir criacao interna, revisao, proposta de publicacao e entrega externa confirmada. Geracao de imagem paga permanece desligada por padrao. Publicacao real exige aprovacao explicita do mantenedor, escopo, politica editorial, consentimento quando houver origem relacional, limite de custo, idempotencia e recibo; C14 nao autoriza publicar automaticamente.
- **C14d - Retirada do ciclo e da plataforma principal**: depois dos adaptadores e provas de ponta a ponta, remover World e Arte/Hobby da agenda/pulsos obrigatorios e da navegacao primaria; disponibilizar pesquisa e criacao na area de vontades/capacidades. Ajustar C9, recuperacao, WM, custos e probes para observar iniciativas por vontade sem simular fases satisfeitas. Preservar historicos e compatibilidade de leitura ate politica de retencao/apagamento aprovada.
- **Aceite de C14**: sem execucao de World/Arte por relogio; saber online apenas por intencao governada e com fontes verificaveis; criacao e publicacao separadas, WordPress em dry-run antes de qualquer envio real; bloqueios e falhas nao aliviam pressao; nenhum efeito duplicado apos retry/reinicio; isolamento por instancia/Relation; Work, sonho, identidade, ruminacao e WILL continuam operantes; custo e uso por conector visiveis no cockpit/probes. Especificacao pode ser preparada antes, mas implementacao e habilitacao somente apos o fechamento de C9-C13.

**Registro obrigatorio em cada entrega**: ID do corte, commit, cenarios testados, estado de habilitacao, evidencias operacionais, pendencias com proxima acao e aprovacao ainda necessaria. A publicacao ate C9c2 e o primeiro bloco local do C9c3 nao encerram C9 e nao antecipam C10-C13. A higiene dos monolitos acompanha as fronteiras tocadas por cada corte, preservando fachadas e contratos, sem reescrita geral.

### 10.2 Trilha comercial: Jung Inner Life Engine

**Atualizacao de 01/12/2026:** a primeira aplicacao comercial a investigar e a interioridade para agentes persistentes em harnesses existentes, com primeiro teste no OpenBot. A Secao 5.1 substitui o sequenciamento comercial abaixo. Companion, PET e NPC permanecem possibilidades futuras; o contrato de vontade e os gates de efeitos externos continuam relevantes quando aplicaveis. A existencia do mercado e do valor comercial ainda precisa ser validada.

**Dois horizontes do produto (18/12/2026).** Esta trilha comercial cobre o PROXIMO FUTURO do vocabulario da Secao 5.1 (corpo robotico — 10.2.2, NPC — 10.2.3, companion digital — 10.2.5); o horizonte HOJE, de agentes persistentes de IA via MCP, esta na Secao 5.1. A instancia e independente do hospedeiro e do corpo: nenhuma decisao desta secao deve fechar a porta do horizonte futuro, nem o horizonte futuro deve antecipar efeitos externos ou pilotos reais sem os gates abaixo.

A trilha comercial sera construida sobre expressoes de vontade, e nao sobre acesso direto de terceiros ao banco ou aos prompts internos. O contrato entre engine e aplicacao externa sera:

`perceive/evento -> metabolismo -> will_expression -> conector com gate -> resultado como evidencia`

A primeira entrega comercial deve definir o `Will Expression Contract v1`, com vontade dominante, conflito, objetivo, acao proposta, confianca, evidencias, risco, custo, validade, idempotencia, politica de aprovacao e resultado esperado. Depois, um conector generico em modo dry-run/webhook podera validar o fluxo sem efeitos externos.

**Direcao comercial aprovada em 19/09/2026**: uma plataforma comum com aplicacoes nao exaustivas. O companion digital de vida longa, aplicacao original, continua como frente permanente de interlocucao, memoria e trajetoria entre encontros. PETs roboticos e NPCs autonomos orientam prioritariamente a expansao e a validacao de portabilidade. Nao representam exclusividade de mercado, bifurcacao do nucleo nem obrigacao de lancamento simultaneo. O horizonte existencial e relacional nao se reduz a produtividade, retencao ou quantidade de iniciativas.

**Sequenciamento atualizado em 19/09/2026**: preserva os gates da direcao de 05/09/2026, mas substitui a restricao de games e robotica a verticais posteriores. Especificacao e simulacao podem ocorrer em paralelo ao fechamento cognitivo; pilotos reais continuam sujeitos aos gates. A sequencia de produto e:

1. **Multiplas instancias isoladas**: fechar os requisitos e testes da Secao 10.3, aproveitando a administracao multi-tenant existente sem confundi-la com isolamento cognitivo.
2. **API minima de eventos, intencoes e resultados**: receber eventos escopados, expor apenas intencoes autorizadas e aceitar recibos autenticados e idempotentes. Consultas de estado devem ser minimas e autorizadas; o catalogo da Secao 10.4 nao vira automaticamente superficie publica.
3. **Companion e dois ambientes simulados**: preservar o canal textual governado e demonstrar o mesmo ciclo cognitivo em um PET virtual e um NPC simples, sem hardware ou dados privados reais obrigatorios. MCP e um meio, nao dependencia do contrato. Validar longitudinalmente evento -> intencao permitida -> consequencia -> escolha posterior, incluindo recusa, falha, reinicio e isolamento.
4. **Um piloto comercial delimitado**: escolher companion, PET ou NPC conforme prontidao e parceiro, com aprovacao, limites de custo e observabilidade. Avaliar continuidade, pertinencia, respeito a limites e custos, nao apenas fluencia ou engajamento. Nao exigir lancamento simultaneo nem todos os SDKs antes dessa evidencia.

O plano `docs/plano_desenvolvimento_inner_life_engine.md` permanece como visao de possibilidades; datas e amplitude de SDKs anteriores nao sobrepoem esta sequencia. Prioridade comercial nao significa implementacao confirmada, fechamento dos cortes cognitivos ou autorizacao de efeitos externos. Endpoints, schemas e adaptadores deverao ser definidos em especificacao complementar antes da implementacao; este mestre fixa direcao, fronteiras e aceite. Nao reabrir cortes concluidos automaticamente nem reativar funcionalidades gateadas.

A especificacao comercial pode avancar em paralelo aos cortes cognitivos, mas a ativacao de conectores reais de saber e expressar deve respeitar a migracao C14 e seus gates. O piloto C13 observa a arquitetura vigente; nao e autorizacao antecipada para Firecrawl volitivo ou publicacao autonoma em WordPress.

### 10.2.1 Catalogo de conectores orientado pela vontade

O modulo WILL devera possuir um catalogo de possiveis conexoes organizado pelas tres vontades fundamentais do agente: `saber`, `expressar` e `relacionar`. Esse catalogo sera uma capacidade futura da plataforma e nao uma autorizacao automatica para agir fora dela.

**Organizacao inicial do catalogo**:

1. **Saber**: fontes de pesquisa, busca e consulta, bases documentais, repositórios de conhecimento, navegacao, ferramentas academicas e outros recursos que ampliem a percepcao ou a investigacao do agente.
2. **Expressar**: canais de publicacao, mensagens, arte, imagem, texto, audio, video, sites, blogs, documentos e outros meios pelos quais uma intencao possa produzir uma expressao externa.
3. **Relacionar**: canais de conversa e presenca relacional, como Telegram, Discord, e-mail, comunidades, suporte, plataformas sociais e outros meios de interacao com pessoas ou entidades.

**Primeiros adaptadores previstos para C14**: Firecrawl atende `saber` como leitura online do presente; WordPress atende `expressar` como destino inicial de publicacao. Nao sao vontades novas nem fornecedores exclusivos. A producao de imagem/texto e uma capacidade criativa separada do canal que publica; uma rede social futura deve entrar como outro adaptador, com permissoes e recibos proprios. A implementacao real destes adaptadores sob WILL aguarda C14 e os gates acima.

Cada conector devera declarar, no minimo, seu provedor, protocolo, capacidades, vontade(s) atendida(s), acoes disponiveis, escopos de leitura e escrita, credenciais, organizacao e instancia autorizadas, relacoes alcançaveis, exigencias de consentimento, custo, limites de uso, idempotencia, auditoria, politica de aprovacao e semantica de falha. Um mesmo conector podera atender mais de uma vontade, mas suas capacidades deverao permanecer explicitamente separadas para evitar que um canal relacional seja tratado como fonte de saber ou meio de expressao sem governanca propria.

**MCP como mecanismo preferencial**: por se tratar de um agente, a plataforma devera priorizar conectores expostos por MCP quando houver um servidor ou adaptador adequado. MCP sera a interface preferencial para descoberta de ferramentas, parametros, resultados e erros, mantendo o nucleo cognitivo desacoplado do provedor. APIs diretas, webhooks ou SDKs continuarao permitidos como adaptadores quando nao houver MCP disponivel ou quando uma integracao exigir propriedades especificas, sem transformar o fornecedor em dependencia estrutural do WILL.

O fluxo devera manter quatro camadas distintas:

1. **Vontade interna**: scores, pressao, conflito, dominancia e evidencias que indicam uma orientacao do agente.
2. **Intencao de expressao**: proposta estruturada de objetivo e acao, registrada como `will_expression`.
3. **Catalogo de capacidade**: conector compatível, escopo, requisitos, custo e politica aplicaveis.
4. **Execucao governada**: aprovacao ou bloqueio, chamada ao conector, resultado, recibo, efeito observado e eventual falha ou compensacao.

Nenhuma pontuacao de vontade devera, sozinha, disparar uma acao externa. A escolha do conector devera ser explicita, rastreavel e compativel com a politica da organizacao, da instancia e da relacao. O conector nao tera acesso direto ao banco, aos prompts ou aos estados internos; recebera apenas o contrato minimo autorizado e devolvera um resultado que possa alimentar a memoria, a identidade, a ruminacao e os proximos ciclos como evidencia.

**Demanda futura de produto**: construir o registro persistente de conectores, a descoberta por vontade, os adaptadores MCP e nao-MCP, a tela de governanca no cockpit, o dry-run, os gates de consentimento/aprovacao, o controle de custos e os probes de execucao. Essa frente devera ser desenvolvida depois que a multiplicidade relacional e a arquitetura multi-instancia estiverem suficientemente validadas, pois cada conector precisara ser escopado por organizacao, instancia, participante e finalidade.

**Adaptadores de corpo e mundo**: distintos de conectores de ferramentas/canais. Traduzem sensores ou eventos em percepcoes escopadas, apresentam capacidades e encaminham intencoes ao controlador externo. Motores, navegacao, fisica e regras do jogo permanecem no parceiro; nao recebem comandos livres diretamente do LLM.

### 10.2.2 Aplicacao PET robotico

Parceiro-alvo: fabricante de robos que necessita de memoria persistente, individualidade progressiva e iniciativa configuravel. O JungAgent fornece metabolismo emulado e intencoes; o parceiro fornece corpo, percepcao, controle fisico e seguranca local independente de conexao. Interioridade nao constitui promessa de consciencia ou afeto genuino.

- **Saber**: investigar objetos e rotinas autorizados, pedir esclarecimentos e aprender brincadeiras; curiosidade nao autoriza vigilancia ou identificacao sem permissao.
- **Relacionar**: reconhecer reencontros, convidar para interacao e recuar diante de indisponibilidade; silencio nao autoriza escalada de pedidos ou culpa afetiva.
- **Expressar**: fala, sons e gestos do repertorio seguro, com preferencias historicamente reconheciveis.
- **Limites**: obstaculos, bateria, temperatura, parada de emergencia e perda de conexao sao tratados localmente; necessidades operacionais nao sao sofrimento subjetivo.
- **Aceite**: simular recusa/interrupcao de movimento, indisponibilidade humana, reconexao sem duplicacao de atos e continuidade de memoria. Piloto fisico exige validacao de seguranca e aprovacao especificas do parceiro e mantenedor.

### 10.2.3 Aplicacao NPC autonomo

Parceiro-alvo: estudio de games que necessita de personagens com memoria situada, disposicoes persistentes e iniciativa. O JungAgent propoe intencoes; o motor do jogo valida e executa navegacao, dialogo e alteracoes autorizadas.

- **Saber**: investigar lugares, objetos e acontecimentos acessiveis; separar conhecimento do motor e conhecimento percebido pelo NPC.
- **Relacionar**: cooperar, negociar, reparar vinculos, afastar-se ou sustentar rivalidades nas regras narrativas.
- **Expressar**: falas, gestos, criacoes e intervencoes permitidas no mundo, nao apenas estilo de dialogo.
- **Limites**: configurar invariantes narrativas, recursos, geografia e liberdade emergente; proteger missoes contra intencoes nao autorizadas.
- **Aceite**: simular informacao inacessivel, rejeicao, pausa/aceleracao do tempo, restauracao de partida, ramificacao e morte/reinicio. Persistencia entre partidas e escolha explicita do design, nunca mistura acidental de memorias.

### 10.2.4 Nucleo volitivo configuravel e aplicacoes abertas

Companion digital, PET e NPC compartilham vontades e contrato. Nao esgotam a plataforma. Nao criar uma engine cognitiva independente por vertical nem impor corpo robotico, partida ou missao a uma instancia digital.

Cada vontade devera representar intensidade, urgencia, objeto, motivos/evidencias, incerteza, alternativas e compromissos persistentes. Estados propostos: formacao, atividade, adiamento, bloqueio, satisfacao, transformacao e abandono. Concluir uma acao nao exige encerrar um interesse; persistir nao exige pressao permanentemente alta. Estes sao requisitos futuros, nao declaracao de implementacao atual.

Separar configuracao de (a) mundo/produto e capacidades, (b) disposicoes e trajetoria individual e (c) relacao/situacao. Preferencias podem evoluir dentro de limites; nenhuma vontade amplia suas permissoes. Uma acao pode atender varias vontades sem satisfacao duplicada ou automatica.

Circuito comum: `percepcao -> atualizacao volitiva -> intencao -> arbitragem -> autorizacao -> execucao externa -> consequencias`. Separar execucao confirmada, alcance do objetivo e mudanca volitiva. Registrar recusa, adiamento, falha, incerteza e interrupcao sem inventar sucesso ou repetir efeitos. Intencoes em andamento atravessam pulsos sem redisparo automatico.

### 10.2.5 Aplicacao original: companion digital de vida longa

Aplicacao original e permanente, sem necessidade de corpo ou mundo de jogo. Sustenta memoria e compromissos entre encontros, investiga fontes autorizadas, dialoga e cria com iniciativa limitada por disponibilidade e consentimento. PET/NPC nao condicionam a continuidade desta frente, e futuras aplicacoes nao precisam enquadrar-se nestes tres perfis.

- **Saber**: aprofundar perguntas e interesses persistentes em fontes autorizadas, sem depender de uma solicitacao nova a cada encontro.
- **Relacionar**: sustentar e transformar vinculos com memoria, consentimento e respeito a silencio, recusa e encerramento.
- **Expressar**: produzir conversas, textos e criacoes permitidas como desdobramentos da trajetoria, sem obrigacao de publicar ou cobrar atencao.
- **Aceite**: encontros deixam consequencias verificaveis nas escolhas posteriores; interesses podem persistir e ser revistos; memoria nao inventa passado e respeita isolamento/apagamento. Avaliar abertura de possibilidades humanas fora da interface, nao dependencia emocional. Trata-se de direcao de produto, nao promessa de desenvolvimento ja demonstrado.

### 10.3 Arquitetura multi-instancia

A plataforma comercial nao sera apenas multi-tenant na administracao. Cada organizacao podera criar e operar uma ou varias instancias cognitivas independentes:

```text
Plataforma
  -> Organizacao
      -> Instancia JungAgent
          -> Relacoes com pessoas ou entidades
              -> Memorias, interacoes e influencia nas vontades
```

Uma empresa pode contratar um JungAgent corporativo que se desenvolve por meio das relacoes com seus funcionarios. Uma empresa de robotica pode possuir uma frota em que cada robo recebe uma instancia JungAgent propria, com identidade, memoria e metabolismo independentes.

**Entidades do modelo**:

1. **Plataforma**: control plane do produto, planos, faturamento, observabilidade e governanca.
2. **Organizacao**: tenant responsavel por uma ou varias instancias e seus administradores.
3. **Instancia JungAgent**: uma celula cognitiva com identidade, memoria, sonhos, ruminacao, Working Memory, vontades, conectores, agenda, modelo e orcamento proprios.
4. **Participante ou entidade externa**: funcionario, operador, cliente ou pessoa que se relaciona com uma instancia; no caso robotico, o robo e a entidade que possui a instancia e seus operadores sao participantes relacionais.
5. **Relacao**: vinculo entre uma instancia e um participante, com memoria, consentimento, escopo, postura, cadencia e fontes proprias.

**Lacuna atual**: `AGENT_INSTANCE` ainda e uma configuracao singleton do processo e `ADMIN_USER_ID` continua sendo o centro do loop. Embora parte do schema ja possua `agent_instance`, varias tabelas e rotinas de sonhos, ruminacao e vontade ainda sao principalmente indexadas por `user_id`. O multi-tenant atual controla acesso de administradores, mas ainda nao garante isolamento de multiplas psiques.

**Vocabulario unificado (18/12/2026).** Os termos "Participante ou entidade externa" e "Relacao" usados acima sao a mesma entidade chamada "Relation" na Secao 5.1: qualquer humano ou agente sintetico que se relaciona com uma instancia. O "operador de instancia" do RBAC abaixo e o "Administrador-root" da Secao 5.1: o dono da instancia, com a Relation principal (o schema de `/admin/relations` ja reserva o tipo `owner` em `_ALLOWED_TYPES`, `admin_web/routes/relations_routes.py`).

**Lacunas de produto verificadas em 18/12/2026 (main `3d8b22a`):**

- O cliente (organizacao) nao cria as proprias instancias: registrar instancia, alterar status ou proatividade exige papel `master` (`admin_web/routes/agent_instances_routes.py`); `org_admin` so acessa o painel do ciclo da instancia.
- Nao ha plano nem limite por plano no schema de instancias ou organizacoes.
- O cadastro de organizacao/cliente e manual, feito pelo `master` (`admin_web/routes/organization_routes.py`).
- A Relation so e criada manualmente, pelo painel `/admin/relations`; nao ha criacao automatica no primeiro contato de um interlocutor novo.
- Cada credencial MCP fica presa a uma unica Relation, fixada na emissao da credencial (`engines/transport_identity.py`); nao ha identidade de interlocutor por chamada.
- A instancia `jung_v1` foi semeada com `org_id` nulo, sem organizacao associada (`core/db/agent_instances.py`).
- O papel de "Administrador-root" nao existe como conceito explicito no codigo; o schema de Relations ja tem o tipo `owner`, mas nenhum fluxo o vincula automaticamente ao dono de uma instancia nova.

A regra de Relation por interlocutor (Secao 5.1) e a proposta de corte para fechar parte destas lacunas seguem como trabalho futuro, sem implementacao nem autorizacao de merge/deploy associadas a este registro.

**Requisitos obrigatorios**:

- criar um registro de instancias com dono, tipo de entidade, status, identidade, modelo, politica, limites e orcamento;
- vincular cada instancia a uma organizacao e cada participante a uma ou mais relacoes explicitamente escopadas;
- substituir o `ADMIN_USER_ID` como centro cognitivo por uma referencia de instancia; o admin permanece operador privilegiado e contato de governanca;
- levar `agent_instance` ou escopo equivalente a conversas, fatos, memorias, sonhos, ruminacoes, vontades, pressao, Working Memory, artefatos, eventos e resultados;
- tornar o scheduler capaz de executar ciclos independentes por instancia, sem misturar agendas, pulsos, custos ou falhas;
- aplicar RBAC por organizacao, instancia e papel, com master no control plane e org_admin limitado aos recursos de sua organizacao;
- registrar canais e identificadores externos separadamente da identidade cognitiva, permitindo Telegram, API, Unity, Unreal, ROS2 ou dispositivos roboticos;
- manter auditoria, consentimento, apagamento, limites de custo, idempotencia e ciclo de vida de cada instancia.
- separar individuo, corpo/canal e mundo: NPCs possuem escopo de mundo/partida/ramificacao; PETs associam um corpo sem confundir dispositivo com pessoa; companions digitais dispensam ambos;
- explicitar relogio real ou simulado, pausa, restauracao e continuidade; impedir mistura de historia entre ramos e exigir politica autorizada para qualquer transferencia.

**Migracao do agente atual**: a instalacao existente sera tratada como `default-org` com a instancia `jung_v1`. O admin atual sera preservado como operador e primeiro participante relacional, sem permanecer como sujeito obrigatorio de todos os processos internos.

**Gate antes de pilotos comerciais**:

- duas organizacoes de teste com instancias independentes;
- uma organizacao com duas instancias sem mistura de memoria, vontade ou agenda;
- uma instancia com multiplos participantes e isolamento de contexto comprovado;
- uma frota simulada com pelo menos dois agentes independentes;
- probes demonstrando que custos, pulsos, falhas, sonhos, ruminacao e vontades sao atribuidos a instancia correta;
- master, org_admin e operador de instancia testados em conjunto;
- nenhum conector externo real antes de o `Will Expression Contract` e os gates de aprovacao estarem validados.

**Regra de sequenciamento comercial**: especificacao e simulacao podem comecar agora; novas integracoes comerciais reais, SDKs de producao e pilotos comerciais com dados de terceiros ficam bloqueados ate o aceite da multiplicidade relacional e da arquitetura multi-instancia. O piloto relacional C13 na instancia existente tem seus proprios gates e aprovacao; nao exige antecipar toda a plataforma comercial nem libera esses recursos por extensao.

### 10.4 Catalogo futuro de informacao da API

**Contrato minimo compartilhado**: criar/configurar instancias; registrar capacidades tipadas e versionadas; receber eventos e falas com origem, confianca, tempo e escopo; disponibilizar intencoes autorizadas por consulta/notificacao; receber resultados autenticados; consultar estado minimo autorizado e pausar iniciativas. Endpoints e schemas serao definidos em especificacao complementar, sem acesso direto ao banco ou prompts.

Intencoes incluem objetivo, parametros, evidencias, custo, risco, validade e condicoes de execucao/interrupcao. O parceiro aceita, adia ou rejeita e informa consequencias. Exigir identificadores idempotentes, ordenacao/versao de estado e reconciliacao de resultados incertos sem reexecucao cega. Revalidar permissoes ao executar; revogacao invalida autorizacoes pendentes. O contrato nao controla motores nem substitui a autoridade do jogo. A escolha de LLM por funcao e detalhe interno configuravel, nao dependencia da API.

A API devera poder fornecer, em principio e sem antecipar ainda as restricoes de exposicao, as seguintes familias de informacao:

1. **Instancia**: identidade, organizacao, tipo de entidade, status, modelo, agenda, pulsos, limites e orcamento.
2. **Pessoas e relacoes**: participantes, identificadores externos, papeis, postura, cadencia, silencio, temas, necessidades, compromissos, confianca e consentimentos.
3. **Interacoes**: conversas, sessoes, mensagens, canais, eventos, comandos, respostas proativas, resultados, falhas e metadados afetivos.
4. **Memoria**: fatos, memoria semantica, autobiografica e relacional, memorias compartilhadas ou privadas, correcoes, confianca, fontes, ancoras e buscas.
5. **Identidade do agente**: crencas, valores, contradicoes, capitulos narrativos, mudancas, autoimagem, possiveis selves e evidencias.
6. **Vontades**: scores de saber/relacionar/expressar, dominancia, constricao, conflito, pressao, pulsos, influencias relacionais, historico e expressoes de vontade.
7. **Postura**: intencao, tom, estado afetivo estrutural, foco, contexto, memorias selecionadas, Working Memory, restricoes e confianca.
8. **Ruminacao e sonhos**: fragmentos, tensoes, maturidade, insights, material onirico, temas simbolicos, funcao reguladora, residuos e evidencias.
9. **Working Memory e objetivos**: foco, fringe, candidatos, broadcasts, objetivos, passos, evidencias esperadas, acoes propostas, gates, resultados, cooldown e idempotencia.
10. **Mundo e grafo**: estado do mundo, gaps, pesquisas, fontes, descobertas, nos, triplas, predicados, confianca, caminhos causais e contradicoes.
11. **Metacognicao e desenvolvimento**: estado integrativo, limites, mudancas de estrategia, falhas, hipoteses, autoavaliacao, fallbacks, tendencias de ajuste e historico.
12. **Wellness e leitura de pessoas**: psicometria, valores, padroes, qualidade, trajetorias, evidencias, lacunas e versoes de relatorios; wellness permanece como recurso de compreensao, nao como diagnostico automatico.
13. **Producao**: ensaios, pesquisas, artefatos, imagens, criticas, portfolios, projetos, briefs, tickets, entregas e destinos.
14. **Saude operacional**: estado do loop, fases, pulsos, retries, warnings, latencia, tokens, custos, armazenamento, banco, memoria semantica, conectores, deploy e versao.
15. **Governanca**: administradores, papeis, organizacoes, instancias acessiveis, permissoes, consentimentos, auditoria, exportacao, apagamento, politicas e aprovacoes.
16. **Eventos**: eventos recebidos e emitidos, expressoes de vontade, mudancas de postura, insights, acoes, webhooks, assinaturas e resultados externos.

A API devera oferecer pelo menos duas leituras complementares:

- **API de estado**: como a instancia, a relacao ou o agente estao agora;
- **API de ciclo**: o que aconteceu, o que mudou, quais evidencias sustentam a mudanca e o que foi proposto em seguida.

O catalogo nao autoriza exposicao irrestrita. Ele e um inventario de possibilidades para a futura especificacao de contratos, escopos, consentimentos e gates. A API deve fornecer contexto, trajetoria, evidencia, intencao e causalidade, e nao apenas espelhar tabelas internas.

### 10.5 Auditoria preliminar do modulo de vontade

Em 19/08/2026 foi auditado o caminho completo `scores -> pressao -> pulso -> acao -> resultado`, com sondas de producao, leitura de codigo e 440 testes offline.

**Correcao realizada**:

- uma falha de composicao, bloqueio ou envio nao descarrega mais a pressao da vontade;
- a falha continua gerando frustacao para a ruminacao;
- a falha nao sobrescreve `last_release_will` nem `last_release_at`, que devem representar apenas uma liberacao real;
- foram adicionados testes para falha relacional, falha no pulso e liberacao bem-sucedida.

**Achados historicos de 19/08/2026 para a fase futura da vontade** (nao representam integralmente o schema atual; atualizacao e destino abaixo):

1. O estado de pressao hoje e criado por `user_id + cycle_id` e um novo ciclo nasce com pressoes zeradas. E necessario decidir e testar a continuidade longitudinal da pressao entre ciclos.
2. O pulso possui entrega em duas etapas, preparacao e envio, mas ainda precisa de um estado explicito de tentativa, retry, backoff e idempotencia para sobreviver a reinicios sem risco de duplicacao ou perda de resultado.
3. Falhas de proatividade ainda podem ser registradas apenas como `mensagem invalida`, sem distinguir cooldown, resposta vazia, JSON invalido, erro de provedor, ausencia de destinatario ou falha de transporte.
4. A pressao e as tabelas do modulo ainda sao predominantemente indexadas por `user_id`, com o `ADMIN_USER_ID` como centro. Isso bloqueia a vontade contextual por relacao e a futura multiplicidade de instancias.
5. O `WillEngine` deve ser auditado para separar material vindo do interlocutor de mensagens proativas produzidas pelo proprio agente, evitando auto-influencia nao intencional.
6. O efeito de sinais persistentes de silencio e conversa recente deve ser calibrado para que uma mesma evidencia nao produza alivio repetido ou crescimento desproporcional a cada pulso.

**Criterios de aceite para a futura fase da vontade**:

- nenhuma pressao diminui sem uma expressao, entrega ou resultado confirmado;
- toda tentativa possui outcome, motivo, evidencia, retry policy e idempotency key;
- a pressao atravessa a virada de ciclo conforme uma politica explicita e testada;
- vontade global, vontade por relacao e vontade por instancia aparecem separadas e auditaveis;
- falhas nao sao confundidas com liberacoes;
- probes permitem reconstruir por que uma vontade cresceu, venceu, foi bloqueada, agiu, falhou ou recebeu alivio.

**Revisao de 05/09/2026 e destino das pendencias**:

- `engines/will_phase_arbitration.py`: verificacao isolada aceitou uma expressao sem registro persistido, atribuiu qualidade `1.0` e permitiu que um recibo `scope_kind=relation` fosse consumido pela consulta de fase sem filtro relacional. E uma lacuna reproduzida em teste, nao evidencia de vazamento ocorrido em producao. Corrigir e cobrir no C9.
- `will_pressure.py:finalize_pending_delivery`: a protecao do estado final da expressao nao impede o chamador de reaplicar alivio a partir de `success`. Fechar correspondencia e idempotencia do efeito no C9.
- Os oito testes focados de `tests/test_will_expression.py` e `tests/test_will_phase_arbitration.py` passaram na revisao local de `5ea892f`; nao cobrem todas as garantias acima e nao constituem uma nova execucao da suite integral nem validacao de producao.
- Os achados historicos 2 e 3 seguem no C9; os achados 1 e 6 seguem no C10; o achado 5 segue no C11. O achado 4 foi parcialmente atendido pelo corte 6, que acrescentou escopos; completar o isolamento de ponta a ponta nos C9/C12 e a independencia de instancias na Secao 10.3.

## 11. Riscos

| Risco | Antidoto |
|---|---|
| Complexidade acumulada (monolitos, muitos arquivos na raiz) | Fase 0 reduziu a divida principal; `main.py` ainda precisa de higiene posterior; 500 linhas/arquivo novo; refatoracao ao fim de cada fase |
| Alucinacao estrutural (agente inventa passado) | Ancoras `tipo#id` implementadas; auditoria semanal do perfil pelo mantenedor |
| Falacia de Narciso e mimetismo por prompt | Em M4/Alfa, usar perturbacoes pareadas dos mediadores (ESRA/EVAAA) e filtro de duas bordas: iniciativa diante de oportunidade clara e contencao diante de silencio/ruido |
| Falhas longitudinais de atualizacao (`KU`), tempo (`TR`) e embelezamento | No Corte D, provas deterministicas de revogacao zerando pressao, expiracao sem acumulo por idade e checagem semantica e de vigencia de consentimento da ancora `tipo#id` |
| Precipitacao sob conflito e auto-licenciamento textual | No Corte E/PW-5, elevar limiar sob conflito, reduzir assimetricamente confianca apos erro/correcao e exigir criterio verificavel de fechamento por intencao |
| Narracao sem profundidade funcional | Nenhuma metrica de autorrelato vale sozinha; avaliacao cega pode ser retomada como pesquisa quando houver escala mais operacional |
| Dependencia do LLM subjacente | Runner de regressao `--mock` no CI; teste de troca de modelo reavaliado somente se houver troca real de modelo |
| Executor introduzir regressoes | CI bloqueante; contrato da Secao 6; escopo estrito por tarefa |
| Loop de auto-observacao (Fase IV+) | Cooldown 24h; ajustes <= 5% por ciclo; congelamento pelo mantenedor |
| Incompletude fabricada ou investigacao compulsiva | Permitir compreensao suficiente e abandono fundamentado; importancia separada de urgencia; idade sem ganho automatico de pressao; ancoras verificaveis, selecao limitada e gates de contato |
| Custo invisivel | Limites executaveis no WILL e custo por relacao/instancia como gate dos novos pilotos; imagens pagas permanecem desligadas; nao expandir escopo para faturamento completo agora |
| Seguranca de execucao (Fase VII) | Gate rigido; self-work via PR humano como caminho preferencial |
| Descolamento do usuario | Principio do Encontro; metrica de ressonancia; blog compreensivel |
| Vertical limitar a plataforma | Companion original permanente; PET/NPC nao exclusivos; nucleo comum e perfis opcionais |
| Risco corporal e privacidade domestica | Controle local independente, parada de emergencia, capacidades restritas e consentimento para sensores/memoria |
| Dependencia relacional induzida | Respeitar silencio, recusa e encerramento; nao usar culpa, sofrimento alegado ou intimidade para retencao |
| Onisciencia e mistura de partidas | Conhecimento situado, invariantes do jogo e isolamento de mundo/partida/ramificacao |
| Custo e escala de individuos | Orcamentos por instancia/organizacao, filas limitadas e medicao de latencia/custo antes de ampliar pilotos |

## 12. Genealogia

| Documento | Data | Contribuicao |
|---|---|---|
| 5 documentos-fonte (A-E) | ate Mai/2026 | fases, dialetica, working memory, metricas |
| Direcao comercial aberta: companion, PET e NPC | 19/09/2026 | Preserva companion original; prioriza PET/NPC sem limitar a plataforma; registra nucleo volitivo, API comum, simulacoes e gates |
| Versao 1 ("Roadmap AGI") | Mai/2026 | 7 fases bloqueantes, Principio Aureo, criterios binarios, riscos |
| Avaliacao externa (Claude, consultor) | 10/06/2026 | Reposicionamento como emulacao cognitiva; Fase 0; avaliacao cega; WM antecipada; portao do SKG |
| Versao 2.1 - Edicao de Execucao Delegada | 10/06/2026 | Governanca em tres papeis; contrato do executor; backlog como especificacoes; estado e avisos operacionais atualizados |
| Consolidacao canonica V2 | 11/06/2026 | Este arquivo substitui o redirecionamento e passa a ser o documento mestre de autoridade |
| Versao 2.3 - Estado Realizado e Roadmap Vivo | 08/07/2026 | Atualiza Fase 0 como concluida, Fase III como em fechamento/protagonismo, IV.0/IV.1 como realizadas, IV.2 como infraestrutura gateada, e registra o fechamento `relational_state -> will` |
| Versao 2.4 - Estado Real e Roadmap Vivo | 17/08/2026 | Registra os avancos reais das Fases III-VII, separa implementacao tecnica de evidencia de encerramento, atualiza os probes de producao e explicita o deploy de imagens ainda em fila |
| Versao 2.5 - Estado Real e Pausa Operacional de Imagens | 18/08/2026 | Registra a flag reversivel de custo, a pausa de imagens em producao, a suite com 437 testes e a saude do agente durante o periodo de aguardo |
| Versao 2.6 - Multiplicidade Relacional e Trilhas de Produto | 18/08/2026 | Registra o gate cognitivo multi-relacional e a trilha comercial baseada em expressoes de vontade |
| Versao 2.7 - Arquitetura Multi-instancia para a Trilha Comercial | 18/08/2026 | Registra organizacoes com multiplas instancias JungAgent, isolamento cognitivo e os gates de produto para funcionarios e robotica |
| Versao 2.8 - Catalogo Futuro de Informacao da API | 19/08/2026 | Registra a superficie futura de informacao, estado, evidencia, intencao, governanca e eventos da API |
| Versao 2.9 - Correcao e Auditoria Preliminar da Vontade | 19/08/2026 | Corrige descarga indevida em falhas de pulso, registra 440 testes e abre o backlog estrutural da futura fase da vontade |
| Versao 3.0 - Primeiro Corte do Dominio Relations | 21/08/2026 | Cria o registro persistente de relacoes por instancia/organizacao, com consentimento, escopo, ciclo de vida, isolamento e probe read-only; memoria e vontade ainda aguardam cortes posteriores |
| Versao 3.1 - Vinculo Relacional nas Conversas | 21/08/2026 | Adiciona `relation_id` de forma retrocompativel as conversas, com resolucao automatica para relacoes existentes e filtros por relacao |
| Versao 3.2 - Cockpit de Relations | 21/08/2026 | Substitui Wellness como area principal, adiciona cadastro/gestao de relacoes multi-tenant e preserva o endpoint legado por redirecionamento |
| Versao 3.3 - Escopo cognitivo por Relation | 21/08/2026 | Propaga `relation_id` para estado relacional, fatos, fallback SQLite e namespace mem0, com reancoragem legada e testes de isolamento |
| Versao 3.4 - Ruminação relacional | 21/08/2026 | Isola fragmentos, tensões, insights e entrega da ruminação por Relation, habilita ingestão de participantes registrados e adiciona testes de não mistura |
| Versao 3.5 - Catalogo de conectores orientado pela vontade | 28/08/2026 | Registra o catalogo futuro de conexoes por saber, expressar e relacionar, a preferencia por MCP e os gates de descoberta, aprovacao, escopo e execucao |
| Versao 3.6 - Fundacao relacional do WILL | 03/09/2026 | Registra o escopo por instancia/Relation para vontade e pressao, a agregacao global sem texto bruto e a sequencia de autonomia volitiva antes do piloto multiusuario |
| Versoes 3.7/3.8 - Expressoes e arbitragem WILL-ciclo | 04/09/2026 | Registra a infraestrutura dos cortes 7/8; a revisao 3.9 explicita as garantias de ponta a ponta ainda abertas |
| Versao 3.9 - Fechamento Volitivo e Direcao Multi-relacional | 05/09/2026 | Aprova C9-C13, distingue implementacao de validacao, registra lacunas da revisao local, amplia expressao para texto e prioriza multi-instancia, API minima e conector textual apos os gates |
| Versao 3.10 - C9a: Confirmacao de Entrega e Alivio Idempotente | 05/09/2026 | Registra implementacao local e 497 testes aprovados, sem deploy; mantem C9 aberto com C9b/C9c explicitos |
| Versao 3.11 - C9b: Evidencia Equivalente e Consumo Transacional | 06/09/2026 | Registra commits locais C9a/C9b, adaptador world, hobby inelegivel sem evidencia propria, 538 testes e 20 cenarios mock aprovados, e proximo C9c sem liberar producao |
| Versao 3.26 - C11: Expressao Conversacional e Proatividade Unificadas | 15/09/2026 | Fecha e publica proveniencia sem auto-influencia, repouso conversacional conservador, ledger comum, idempotencia e expressao textual com imagens desligadas; 705 testes, 20 cenarios mock e deploy Railway saudavel |
| Versao 3.27 - C12a-C12f: Interioridade Multi-relacional e Contexto Unificado | 22/09/2026 | Registra propriedade cognitiva, isolamento de memoria/ruminacao/sonhos/identidade e uma politica unica de visibilidade e proveniencia para o prompt; C12g-C12h permanecem abertos |
| Versao 3.28 - C14 futuro: World e Arte sob WILL | 23/09/2026 | Registra, apos C9-C13, a retirada futura de World e Arte/Hobby do ciclo, preservando Work; Firecrawl e WordPress tornam-se conectores iniciais de saber e expressar, com migracao, gates e recibos proprios |
| Complemento R1 - Incompreensao persistente e investigacao revisavel | 15/10/2026 | Aprova especificacao revisada de perguntas persistentes junto a R1a-R1d e futuro C14b; permite resolucao e abandono, preserva origem/privacidade e rejeita pressao por idade ou incompletude obrigatoria; implementacao e aceite pendentes |
| Atualizacao M3 - Transporte MCP online multi-harness | 10/12/2026 | Registra pendencia na Secao 5.1 para expor o adaptador MCP por HTTP autenticado no servidor online para o OpenBot e qualquer harness com suporte a MCP, visando prover interioridade, subjetividade emulada e proatividade nas etapas M3-M5 |
| Cortes A-C concluidos e salvaguardas cientificas 2018-2026 | 14/12/2026 | Registra o fechamento dos Cortes A-C pelas PRs #147-#149 e #152 e incorpora salvaguardas cientificas na Secao 5.1 e na Secao 11 |
| Incorporacao da Carta de Responsabilidades Humanistas | 30/12/2026 | Adiciona a Secao 2.3 com o principio fundador e a sintese dos compromissos, e publica a Carta em portugues e ingles em `docs/`, no README e no site publico; nao altera roadmap, gates nem estado verificado |
| Corte A0: ciclo Core em 5 fases e mapa em tres trilhas | 30/12/2026 | Retira `world`, `work` e `hobby` do ciclo circadiano sem apagar modulos, tabelas, rotas ou dados (Work pausado; World e Art/Hobby reservados como expressoes do Will), retira a frente do Codex CLI em favor de OpenBot, Muse e Dot e registra na Secao 5.1 o mapa Lado A (A0-A5), Produto (P1-P2) e Lado B (B1-B5); nao altera gates nem aceites |
| Registro de B6 e B7 no Lado B | 01/01/2027 | Adiciona ao Lado B da Secao 5.1 o fuso horario por instancia no ciclo circadiano (B6) e os dashboards operacionais da plataforma e da instancia (B7); apenas registro de roadmap, sem autorizar implementacao, merge ou deploy |

---

*Mantido pelo consultor estrategico, sob aprovacao do mantenedor. Atualizar a Secao 4 (estado) a cada merge relevante e o backlog ao final de cada tarefa concluida.*
