# M2 — Corte revisavel: isolamento de instancias e relacoes no circuito M1

**Status:** corte implementado e testado localmente; **nao declara aceite
integral do M2**. Base: `origin/main` apos as PRs #121 (M0) e #122 (M1).
Garantias C12 adaptadas ao contrato M0 (`docs/M0_CONTRATO_INTEGRACAO.md`,
principios 2 e 5) sobre os modulos `interiority_*` entregues no M1.

Nada aqui altera politica de seguranca, habilita execucao autonoma, envia
mensagens ou toca producao; persistencia, proveniencia e trilha de revisao
existentes sao preservadas.

## O que este corte cobre

| Garantia | Como fica | Teste |
|---|---|---|
| Duas instancias, >= 2 relacoes, agentes participantes | Cenario unico com `jung_m2_a`/`jung_m2_b` sobre o MESMO banco (caso mais duro de tenancy), participante `alice` nas duas instancias, `carol`/`dave` em relacoes vizinhas | `tests/test_m2_instance_relation_isolation.py` |
| Isolamento e vazamento negativo | Recorte de contexto so mostra material da Relation verificada da propria instancia; marcadores do outro escopo nunca aparecem | idem |
| Agregado de escopo sem cruzar instancias | `count_out_of_personal_scope` passa a respeitar a dimensao `agent_instance` (o parametro ja existia e era ignorado); linhas legadas sem carimbo continuam contadas | idem |
| Opt-in (consentimento pendente) | Relation sem `consent_status='granted'` nao produz nem le (`relation_not_eligible:*`), nada e gravado | idem |
| Revogacao | Revogar consentimento/status fecha leitura e escrita (fail-closed) sem travar a Relation vizinha da outra instancia | idem |
| Exclusao das derivacoes envolvidas | `core/db/erase.py` redige experiencias, eventos, elaboracoes e vozes da Relation alvo campo a campo (`verify_relation_erase` limpo) preservando a outra Relation e a outra instancia | idem |
| Verificacao de escopo; IDs falsificados recusados | `engines/interiority_scope.py`: instancia vinculada server-side (construcao do `InteriorityCircuit` ou cadeia canonica do agente) e Relation so resolve com consistencia de cadastro conferida sob essa instancia — `participant_user_id` segue sendo alegacao do chamador; autenticacao/autorizacao do principal e do adaptador | `tests/test_m2_falsified_scope_ids.py` |

## Mecanismo (verificacao de escopo)

O que se verifica e a **consistencia do cadastro** (par alegado contra a
linha de `agent_relations`, sob a instancia vinculada) — nao a identidade do
participante: `participant_user_id` e alegacao do chamador, e a
autenticacao/autorizacao do principal continua dependente do adaptador do
hospedeiro (item 4 abaixo). Cadastro de Relation nao e autenticacao de
identidade.

`engines/interiority_scope.py` resolve o escopo de todo pedido em ordem
fail-closed:

1. participante sem alegacao nao le nem produz
   (`relation_scope_required_for_production`);
2. `agent_instance` de cliente que contradiz a instancia vinculada e
   recusado (`agent_instance_authentication_mismatch`) — claim nunca amplia
   o tenancy;
3. `relation_id` de cliente so resolve com linha existente em
   `agent_relations` cuja consistencia com o par alegado (participante,
   instancia) sob a instancia vinculada e conferida pelo resolvedor
   canonico (`resolve_relation_id`); sem resolvedor, a conferencia e
   impossivel e o claim e recusado
   (`consent_gate_unavailable_for_relation_scope`). Toda recusa de Relation —
   sem cadastro, de outro participante ou de outra instancia — responde a
   MESMA sentinela canonica (`relation_scope_required_for_production`,
   identica a ausencia de Relation): sem oraculo de existencia. Os mismatches
   internos (`relation_participant_mismatch` /
   `relation_agent_instance_mismatch`) sao normalizados para essa sentinela,
   nunca expostos;
4. o restante segue `resolve_cognitive_origin` e o gate de elegibilidade
   (`require_eligible_relation`), inalterados.

Os tres pontos de entrada do circuito (`intake_experience`,
`propose_question`/`revise_question`, `elaborate`, `retrieve_context`) usam
essa resolucao; a leitura continua em envelope fechado (nada lido, nada
afirmado) e a escrita recusa com a sentinela auditavel.

## O que falta para completar o M2 (mestre, Secao 5.1)

1. **R3a adaptado ao novo contrato**: diagnosticos de fallback/proatividade
   com o mesmo isolamento e trilha de revisao; **coberto pelo corte
   `docs/M2_R3A_DIAGNOSTICOS.md`** (verificacao de claim de Relation nos
   resolvers de escopo dos diagnosticos, isolamento de instancia nas leituras
   de metaconsciencia/cooldown e testes de regressao). Permanecem abertos os
   limites ali documentados (dimensao de Relation da telemetria de
   metaconsciencia, tabelas pre-tenancy e autenticacao de transporte).
2. **Bloqueio de promocao identitaria**: impedir promocao de texto incompleto
   ou hipotese sem evidencia para identidade nuclear. **coberto pelo corte
   `docs/M2_BLOQUEIO_PROMOCAO_IDENTITARIA.md`** (fluxos de consolidacao C12e
   fechados sobre o veredito `core/db/cognitive_ownership.assess_identity_promotion`,
   com trilha de revisao e corroboracao resolvida no servidor por instancia e
   Relation). Permanecem abertos os limites ali documentados (pisos de
   profundidade/novidade sem sinal no extrator, facetas nao nucleares,
   evidencia sem cruzamento entre fluxos e linhas legadas).
3. **Correcao de derivacoes**: retratacao/correcao de material derivado com
   proveniencia e trilha proprias; este corte cobre so exclusao.
4. **Autenticacao de transporte**: a garantia aqui e de camada de dominio
   (instancia do agente + cadastro de Relation). O adaptador do hospedeiro
   (MCP/transporte) precisa provar a identidade do participante antes de
   chamar o circuito; sem isso, `participant_user_id` continua sendo
   declaracao do chamador da camada acima. **Parcialmente coberto pelo corte
   `docs/M2_AUTENTICACAO_TRANSPORTE.md`** (fronteira fail-closed de credencial
   por vinculo (instancia, Relation, participante), que recusa prova
   ausente/nao confiavel e claims falsificados e audita as recusas); a
   atestacao da identidade do participante pelo hospedeiro segue nao
   comprovada e a integracao continua fechada — autenticacao efetiva nao
   declarada.
5. **C12 remanescente**: agregados globais auditaveis por instancia, memoria
   historica do admin e inventario/expurgo de vetores (C12g) seguem abertos.
   Agregados globais: **parcialmente coberto pelo corte
   `docs/M2_AGREGADOS_GLOBAIS.md`** (primeiro agregado pendente —
   estatisticas da fila/indexacao isoladas por instancia, com claim de
   instancia validado contra o vinculo do servidor, autorizacao em dois
   niveis e DUAS interfaces separadas (interface interna privilegiada do
   servidor vs interface de participante, com o admin decidido pela
   identidade administrativa confiavel do servidor; recorte da propria
   Relation), envelope auditavel e legado nunca contado nem exposto) e
   **pelo corte `docs/M2_VONTADE_GLOBAL.md`** (agregacao de vontade global:
   contribuicoes
   numericas limitadas das Relations sob escopo validado no servidor, duas
   interfaces separadas, envelope text-free sem identificadores, legado nunca
   contado nem exposto e falha como recusa observavel); os demais agregados
   globais seguem abertos, como registra o documento do corte. Inventario de
   vetores e caches: **parcialmente coberto pelo corte
   `docs/M2_DERIVACOES_VETORIAIS_CACHES.md`** (inventario SOMENTE LEITURA das
   derivacoes vetoriais mem0/Qdrant e dos caches locais do mem0 por Relation e
   instancia, com envelope text-free, legado nunca atribuido por inferencia e
   plano verificavel de exclusao por familia); o EXPURGO segue aberto —
   vetores legados e memoria historica do admin exigem decisao registrada do
   mantenedor e acesso externo, os caches continuam sem caminho de exclusao e o
   bloqueio de recuperacao das derivacoes vetoriais durante reconciliacao
   pendente depende de linhagem fonte->vetor e de aprovacao (ver o documento do
   corte).

Nenhum item acima e declarado aceito por este corte; a suíte completa roda na
CI `test`.
