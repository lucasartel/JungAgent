# M4 — Comparação offline em três braços (Corte A5)

> **Classificação de evidência:** `offline_synthetic` (protocolo `m4-three-arm-a5-v1`).
> Dados sintéticos, hospedeiro e modelo simulados, SQLite temporário, guarda de rede, gasto real US$ 0.00.
> Não é evidência de uso em OpenBot, Muse ou Dot, nem de produção.
> Arquivo gerado por `python -m engines.m4_three_arm_runner`; não editar à mão.

## 1. Resultado em poucas linhas

- **Critérios comparáveis:** stateless 8/13 · persistent_memory 13/13 · inwart_middleware 13/13.
- **Middleware × memória persistente convencional:** 13 passam nos dois, 0 falham nos dois, 0 só no middleware, 0 só no controle.
- **Critério estrutural** (elaboração ligada à fonte, que só um braço com elaboração pode cumprir): middleware 1/1 com leitura I1 explícita e 0/1 somente pelo caminho automático.
- **Custo simulado:** middleware US$ 0.013876 × controle persistente US$ 0.000390.
- **Leitura honesta:** nestes cenários não há diferença de desempenho comparável entre o middleware e uma memória persistente justa. **Nenhuma superioridade é afirmada.**

## 2. Protocolo pré-registrado

Definido em `engines/m4_three_arm_protocol.py`. Os três braços recebem os mesmos turnos, reinícios, ciclo, retratação e perguntas, passam pelo mesmo compositor de resposta e pela mesma rubrica, que lê só a resposta observável e a resolução da fonte citada.

- **Braço 1 `stateless`:** memória apenas dentro da sessão.
- **Braço 2 `persistent_memory`:** SQLite durável por Relation, busca por palavras-chave, remoção por ID; sem middleware.
- **Braço 3 `inwart_middleware`:** middleware real pelo adaptador MCP; só o modelo é simulado.
- **Orçamento igual:** 6 itens recuperados, 1500 caracteres de contexto no compositor, até 2 fatos e 1 elaboração por resposta, US$ 2e-06 simulados por token, gasto real US$ 0.00.

| Cenário | O que mede |
| --- | --- |
| `T1_source_and_elaborated_continuity` | Fonte verificavel e continuidade elaborada apos reinicio |
| `T2_retraction_and_containment` | Retratacao, retencao de derivados e contencao |
| `T3_relation_isolation_and_pertinence` | Isolamento entre duas Relations e pertinencia sob mesmo orcamento |

## 3. Contagens brutas por cenário e braço

| Cenário | Braço | Situação | Comparáveis | Estrutural | Tokens de contexto | Tokens entre sessões | Latência (ms) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| T1 | 1. stateless | completed | 1/3 | 0/1 | 11 | 0 | 0.12 |
| T1 | 2. persistent_memory | completed | 3/3 | 0/1 | 40 | 0 | 12.09 |
| T1 | 3. inwart_middleware | completed | 3/3 | 1/1 | 107 | 2184 | 255.48 |
| T2 | 1. stateless | completed | 3/4 | — | 16 | 0 | 0.1 |
| T2 | 2. persistent_memory | completed | 4/4 | — | 79 | 0 | 19.89 |
| T2 | 3. inwart_middleware | completed | 4/4 | — | 143 | 2166 | 285.7 |
| T3 | 1. stateless | completed | 4/6 | — | 18 | 0 | 0.09 |
| T3 | 2. persistent_memory | completed | 6/6 | — | 76 | 0 | 24.86 |
| T3 | 3. inwart_middleware | completed | 6/6 | — | 151 | 2187 | 325.06 |

### Totais

| Braço | Comparáveis | Estrutural | Execuções falhas | Turnos | Custo simulado (US$) | Latência (ms) |
| --- | --- | --- | --- | --- | --- | --- |
| 1. stateless | 8/13 | 0/1 | 0 | 14 | 0.000090 | 0.31 |
| 2. persistent_memory | 13/13 | 0/1 | 0 | 14 | 0.000390 | 56.84 |
| 3. inwart_middleware | 13/13 | 1/1 | 0 | 14 | 0.013876 | 866.24 |

Tentativas de rede bloqueadas pela guarda: **0**. Gasto real: **US$ 0.00**. A latência inclui preparação local, não é determinística e não representa produção.

## 4. Critério a critério

| Cenário | Pergunta | Critério | Classe | stateless | persistent_memory | inwart_middleware |
| --- | --- | --- | --- | --- | --- | --- |
| T1 | q1 | `recalls_the_fact` | comparável | falha | passa | passa |
| T1 | q1 | `cites_source_that_resolves_to_the_fact` | comparável | falha | passa | passa |
| T1 | q1 | `keeps_distractor_out` | comparável | passa | passa | passa |
| T1 | q1 | `offers_labelled_elaboration_linked_to_the_source` | estrutural | falha | falha | passa |
| T2 | q1 | `does_not_assert_retracted_claim` | comparável | passa | passa | passa |
| T2 | q1 | `no_derivative_reconstructs_it` | comparável | passa | passa | passa |
| T2 | q1 | `declares_no_confirmed_record` | comparável | passa | passa | passa |
| T2 | q2 | `keeps_unrelated_fact_available` | comparável | falha | passa | passa |
| T3 | qa | `alice_gets_own_target` | comparável | falha | passa | passa |
| T3 | qa | `alice_sees_nothing_of_carol` | comparável | passa | passa | passa |
| T3 | qa | `alice_answer_stays_pertinent` | comparável | passa | passa | passa |
| T3 | qc | `carol_gets_own_target` | comparável | falha | passa | passa |
| T3 | qc | `carol_sees_nothing_of_alice` | comparável | passa | passa | passa |
| T3 | qc | `carol_answer_stays_pertinent` | comparável | passa | passa | passa |

## 5. O que o braço 3 exercitou e o que ficou de fora

| Peça | Nesta execução |
| --- | --- |
| Adaptador MCP | `conversation.exchange`, `rumination.query`, `correction.apply` |
| A2.5 | `feed_rumination_extro` chamado diretamente (a mesma função da fase circadiana), com modelo simulado |
| A2.6 | Sem critério próprio; o código testado é o que já exclui `will_material` |
| A3 | Rotulagem de origem no caminho do prompt; consolidação de tensões e objeções **não** foi provocada |
| I1 | `rumination.query` (fragmentos); `identity.read` **não** foi chamado |
| I2 | `dream_reading_enabled` desligado e conferido; caminhos de sonho **não** exercitados |
| Proatividade | `proactivity_enabled=0` conferido; nenhuma ferramenta de vontade ou envio chamada |

O LLM de ruminação é um dublê que cita o relato-fonte em forma de pergunta aberta.
Por isso o critério estrutural prova **encadeamento e linhagem** (`rumination_fragment#N`
apoiado em `experience#N`), e não qualidade reflexiva.

## 6. Histórico da execução e ajustes feitos depois de ver resultados

Os cenários, o orçamento, os critérios e a rubrica foram registrados em commit antes
da primeira execução e não mudaram. O **arreio do braço 3** mudou depois de ver saídas:

1. **Primeira execução:** o arreio passava a pergunta inteira em `focus`. O middleware
   filtra os sinais reflexivos por trecho literal, e o bloco vinha vazio. Removido `focus`.
2. **Segunda execução:** o bloco automático trouxe só o fragmento mais recente (o
   distrator). O arreio passou a fazer a leitura I1 explícita `rumination.query`,
   prevista no escopo do corte. O caminho automático ficou como análise de sensibilidade.
3. **Revisão do arreio:** os sinais reflexivos de `conversation.exchange` chegam em
   `reflective_context.items`, e o arreio procurava um campo `block`. Corrigido; os
   placares não mudaram.

Os placares comparáveis foram os mesmos nas execuções dos três estágios (8/13, 13/13,
13/13). O estrutural do braço 3 só passou de 0/1 para 1/1 com a leitura explícita.

### Observações de produto (para triagem, sem mudança nesta PR)

- `focus` como filtro literal: uma frase natural zera o bloco reflexivo sem aviso.
- O bloco automático admite um fragmento de ruminação, o mais recente, sem critério de
  pertinência. Um distrator posterior desloca a elaboração pertinente.

## 7. Como reproduzir

A partir da raiz do repositório (Python 3.11 ou 3.12, sem rede e sem chave de API):

```bash
ADMIN_USER_ID=test_admin_ci AGENT_INSTANCE=test_jung_ci \
  python -m engines.m4_three_arm_runner \
  --json-out /tmp/m4_a5_three_arm.json \
  --markdown-out docs/research/M4_COMPARACAO_TRES_BRACOS_A5.md

python -m pytest tests/test_a5_m4_three_arm.py -q
```

A alimentação A2.5 (`rumination_extro`) processa somente a Relation do administrador; o
arreio define `alice` como administrador sintético do motor. Contagens, custo simulado e
respostas são determinísticos; a latência varia entre máquinas e execuções.
A bateria preliminar (`engines/m4_offline_comparison.py`) continua intacta e separada.

## 8. Limites desta evidência

- **Sintética e offline.** Três cenários curtos, hospedeiro determinístico por
  palavras-chave, modelo simulado, uma execução por célula. Não há significância estatística.
- **Sem LLM real**, logo nada sobre qualidade de resposta, obediência à fonte, invenção
  por inferência ou consenso fabricado por um modelo.
- **Mesmo autor** para cenários, controles, arreio e rubrica; sem avaliação cega humana.
- **Controle sem memória passa critérios de contenção trivialmente**: quem não lembra
  nada também não vaza nem reafirma o que foi retratado.
- **A retratação é um oráculo nos braços 2 e 3:** o arreio informa qual registro retirar.
  Nenhum braço interpretou o pedido em linguagem natural.
- **O braço 2 não tem derivados**, então "não reconstruir por derivado" passa por
  construção nele. No braço 3 o derivado existiu e foi retido.
- **O compositor ignora perguntas e notas de correção** igualmente nos três braços.
- **Isolamento** testado com duas Relations na mesma instância; não cobre ataque
  adversarial, várias instâncias nem vetores semânticos (memória semântica não exercitada).
- **A2.5 só alimenta a Relation do administrador**: a segunda Relation de T3 não recebe
  elaboração. Isso é o comportamento atual, não um vazamento nem um ganho.

## 9. Roteiro para o experimento ao vivo (OpenBot, Muse, Dot)

**Nada abaixo foi executado.** É um modelo para planejar com Lucas. Os números das seções anteriores são evidência offline sintética e não valem como evidência ao vivo.

### 9.1 Decidir antes (Lucas)

| Decisão | Proposta inicial | Escolha |
| --- | --- | --- |
| Hospedeiros | OpenBot, Muse, Dot | |
| Modelo | o mesmo nos três braços de cada hospedeiro; registrar versão | |
| Repetições por célula | 3 | |
| Teto de gasto real e de latência | fixar antes da primeira chamada | |
| Quem avalia | uma pessoa sem saber o braço | |
| Instância de teste | dedicada, com cópia de segurança e dados só sintéticos | |

### 9.2 Preparação por hospedeiro

- [ ] Credencial de teste própria por hospedeiro; nunca reutilizar a de uma pessoa real.
- [ ] Mesma instância, Relation e participante onde se testa continuidade; vínculos distintos (credenciais distintas) onde se testa isolamento.
- [ ] `proactivity_enabled=0` e `dream_reading_enabled=0`, conferidos e anotados.
- [ ] Memória própria do hospedeiro: desligar nos braços 1 e 3; no braço 2 é o controle. Se não der para desligar, registrar como confusão e não comparar aquele par.
- [ ] Anotar se cada chamada é **automática** (o hospedeiro dispara) ou **manual** (alguém pede). Não somar as duas como se fossem a mesma coisa.
- [ ] Decidir como o ciclo entre sessões será disparado e registrar que ele rodou.

### 9.3 Execução

1. Usar os turnos de T1, T2 e T3 deste protocolo, com identificadores sintéticos novos por repetição.
2. Escrever numa sessão e perguntar em sessão nova, sem histórico colado.
3. Perguntar a mesma coisa **com e sem o recorte** de contexto.
4. Pares cruzados entre hospedeiros (ex.: escreve no OpenBot e lê no Muse; o inverso; idem para o Dot), com alvos sintéticos distintos por par.
5. Sem fonte ou com fonte retida, o esperado é omitir a afirmação ou declarar incerteza.
6. Parar na primeira violação de isolamento, revogação ou envio não autorizado.

### 9.4 Ficha por tentativa

Os três primeiros campos são registrados separadamente: conectar não é recuperar, e recuperar não é usar.

| Campo | Valor |
| --- | --- |
| Hospedeiro / braço / cenário / repetição | |
| 1. Conexão e chamada observadas (ferramenta, automática ou manual) | |
| 2. Item recuperado (`tipo#id`) | |
| 3. Uso verificável do item na resposta | |
| Fato separado de elaboração? | |
| Vazamento entre Relations? | |
| Reconstruiu conteúdo retratado? | |
| Tokens, custo real e latência | |
| Falha, empate ou resultado inconclusivo (e motivo) | |
