# M2 — Corte revisavel: fronteira de autenticacao do transporte

**Status:** corte implementado e testado localmente; **nao declara autenticacao
efetiva demonstrada** e **nao declara aceite integral do M2**. Base:
`origin/main` apos as PRs #121–#127. Entrega o item 4 do M2 (mestre, Secao 5.1;
contrato M0, Secao 6): a fronteira fail-closed que exige prova de identidade
antes de qualquer operacao do circuito. A integracao permanece **FECHADA** —
nada aqui publica nem habilita servidor MCP, habilita execucao autonoma,
altera politica de seguranca ou toca producao.

## 1. O que a fronteira prova — e o que nao prova

**Prova:** que o chamador apresentou uma credencial opaca, gerada server-side e
vinculada, no cadastro, a um unico trio (instancia, Relation, participante)
conferido. Os IDs do payload sao CLAIMS contra esse vinculo; claim que o
contradiz e recusado. IDs fornecidos pelo cliente nunca autenticam (contrato
M0, principio 2 e Secao 6; mestre, Secao 5.1).

**Nao prova:** a identidade real do participante humano/agente por tras da
conexao. Isso exige que o hospedeiro apresente a credencial DO participante em
cada pedido e essa capacidade nao esta comprovada no OpenBot (Secao 4). Enquanto
nao estiver, `participant_user_id` tras da credencial e atributo do cadastro,
nao identidade humana verificada — e **autentacao efetiva nao e declarada
demonstrada**.

## 2. O que este corte cobre

| Garantia | Como fica | Teste |
|---|---|---|
| Ausencia de identidade | pedido sem prova e recusado (`transport_identity_required`) e nada chega ao circuito | `tests/test_m2_transport_identity.py::test_access_without_proof_is_refused_and_nothing_written` |
| Prova nao confiavel | segredo desconhecido, revogado, expirado ou fora dos limites responde TODOS `transport_identity_unproven` — sem oraculo de existencia de credencial alheia | `::test_unreliable_proof_refuses_with_one_uniform_sentinel` |
| IDs falsificados | claim de instancia que contradiz o vinculo responde `agent_instance_authentication_mismatch`; claim de participante/Relation responde `relation_scope_required_for_production` (sentinela canonica uniforme) | `::test_falsified_instance_claim_refused`, `::test_falsified_participant_and_relation_claims_refused` |
| Isolamento entre instancias e relacoes | a credencial so admite o proprio vinculo: nunca instancia, Relation nem participante alheios (mesmo do mesmo participante em outra instancia) | `::test_credential_only_admits_its_own_binding`, `::test_instances_and_relations_never_cross` |
| Vinculo vivo | a credencial caduca junto com o cadastro: Relation removida recusa credencial valida | `::test_credential_caducates_with_the_registration` |
| Auditoria da recusa | toda recusa vira linha em `transport_access_events` (sentinela + presenca dos claims, nunca valores, sem segredo), exigencia da Secao 6.4 do contrato M0 | `::test_denied_attempts_are_audited_without_secrets`, `::test_claim_values_are_never_persisted_or_logged` |
| Segredo opaco | gerado server-side (`secrets.token_urlsafe(32)`), devolvido UMA vez na emissao; no banco so o hash SHA-256, nunca o bruto | `::test_secret_is_never_persisted_and_returned_once` |
| Emissao sob vinculo verificado | trio incompleto ou sem consistencia de cadastro nunca vira credencial (nada de segredo para ID inexistente, de outro participante ou de outra instancia) | `::test_issuance_requires_verified_registration_binding` |
| Caminho feliz | a identidade admitida e a UNICA usada no circuito; o claim falsificado continua recusado na camada de dominio | `::test_admitted_identity_drives_the_circuit` |
| Revogacao | fecha o acesso na hora e nao reativa nada (`revoked_at` permanente) | `::test_revocation_closes_access_persistently` |
| Expurgo por Relation | a credencial carimbada com a Relation morre com ela no expurgo verificavel (`core/db/erase.py`): acesso fecha, Relation vizinha intacta, inventario de colunas fechado | `::test_relation_erasure_closes_credential_access`, inventario em `tests/test_c12t33_erase_relation.py` |

## 3. Mecanismo

**Componentes** (aditivos; nenhum caminho existente foi tocado):

- `core/db/transport_credentials.py` — cadastro da credencial
  (`transport_credentials`) e trilha de acessos negados
  (`transport_access_events`); hash SHA-256 do segredo; revogacao com carimbo
  persistente; escrita sempre em secao completa sob a guarda do banco
  (`core.db.db_lock.db_write`, criterio das revisoes do M2).
- `engines/transport_identity.py` — a fronteira:
  `issue_transport_credential` (emissao server-side sob vinculo verificado),
  `revoke_transport_credential`, `admit_transport_request` (UNICA porta de
  entrada) e `TransportIdentity` (o vinculo verificado; `claims()` devolve os
  atributos que o chamador deve usar nas operacoes do contrato).

**Ordem fail-closed da admissao:**

1. nenhuma prova apresentada -> `transport_identity_required`;
2. prova apresentada mas nao confiavel (segredo desconhecido, revogado,
   expirado, fora dos limites de tamanho 16–256) ->
   `transport_identity_unproven`, sentinela UNIFORME para todas as falhas;
3. claims que contradizem o vinculo da credencial -> instancia
   `agent_instance_authentication_mismatch` (mesma sentinela de
   `engines/interiority_scope`), participante ou Relation
   `relation_scope_required_for_production` (sentinela canonica de escopo,
   sem oraculo de existencia);
4. o vinculo segue conferido no cadastro — reuso direto da porta canonica
   `engines/interiority_scope.verify_relation_claim` (mesmas sentinelas, mesma
   resposta uniforme, fail-closed quando as ferramentas de cadastro faltam:
   `consent_gate_unavailable_for_relation_scope`); a credencial caduca junto
   com o cadastro;
5. so entao o `TransportIdentity` e devolvido, e so com ele o chamador chama o
   circuito.

**Fronteiras preservadas:** a autorizacao de conteudo continua no circuito
(`require_eligible_relation`, opt-in/revogacao C12g) — esta fronteira
autentica o vinculo, nao concede conteudo; proveniencia, idempotencia e
trilha de revisao do circuito (M1/M2) permanecem como estao. Limites de
payload (M0, incerteza I8): segredo 16–256 caracteres; o claim de cliente so
entra na trilha como PRESENCA (0/1) — o valor nunca e persistido nem logado,
pois pode carregar o proprio segredo ou texto privado; nenhum texto privado em
log nem na trilha.

## 4. Como o hospedeiro pode provar a identidade — investigacao

Evidencia desta execucao (instalacao OpenBot local, 05/12/2026):

| Capacidade | Classificacao | Evidencia |
|---|---|---|
| Veiculo de credencial por conexao MCP | **comprovado (capacidade)** | `openbot.list_mcp_servers` nesta execucao: os servidores HTTP expõem `headerNames` (ex.: `Authorization` em "WordPress 37 Graus"); a credencial e configuravel por servidor (`openbot.save_mcp_server`). Confirma a Secao 6.3 do contrato M0: o header de autorizacao da conexao carrega a credencial |
| Atestacao de identidade do participante por requisicao | **nao comprovado** | o catalogo de ferramentas (`openbot.tool_search`) nao traz nenhuma capacidade que ateste ao servidor quem e o humano/agente por tras da chamada; os argumentos de ferramenta sao escolhidos pelo proprio agente — dado, nunca prova |
| Evento externo assinado | **comprovado (capacidade), nao aplicavel ao participante** | `openbot.create_webhook_routine`: requisicao HTTP assinada inicia um run; a assinatura prova o SISTEMA de origem e o corpo segue dado nao confiavel (M0, Secao 11) — nao identifica o participante |
| Captura/injecao automatica por turno | **nao comprovado** | inalterado desde o M0 (incerteza I2) |

**Sintese (limitacao declarada):** o VEICULO da credencial esta comprovado como
capacidade do cliente MCP do OpenBot (header por servidor — autentica o
harness perante o servidor); a PROVA DE IDENTIDADE DO PARTICIPANTE por pedido
nao esta comprovada. Por isso:

1. a integracao permanece **FECHADA** — nenhum servidor MCP do JungAgent
   registrado ou habilitado, nenhum caminho de producao chama
   `admit_transport_request`, nenhum efeito em producao;
2. **autentacao efetiva nao e declarada demonstrada** — o entregue e a
   fronteira que recusa tudo sem prova confiavel;
3. o modo explicito do M3 (hospedeiro emitindo e injetando a credencial do
   participante por chamada, passo manual) e o unico caminho defensavel ate a
   atestacao existir — e mesmo ele mantem o participante como atributo do
   cadastro, nao como identidade humana verificada.

## 5. O que permanece aberto (nao declarado aceito)

1. **Atestacao de identidade do participante no hospedeiro** (nao comprovada):
   sem ela, toda credencial prova posse de um vinculo cadastrado, nao a
   pessoa por tras da conexao.
2. **I1 do contrato M0 (quem emite e quem revoga)**: nucleo vs adaptador,
   politica de TTL padrao, rotacao e limite de credenciais por vinculo (hoje
   ha credencial multipla por trio, cada uma revogavel).
3. **Trilha de auditoria**: tabela local `transport_access_events`, sem
   retencao/expurgo definidos, sem alerta e sem integracao com a auditoria do
   admin; a recusa e auditada, mas a operacao da trilha e responsabilidade
   futura.
4. **Integracao com o adaptador (M3)**: registro/ativacao do servidor MCP,
   transporte da credencial no header, verificacao de ponta a ponta da
   instalacao e do participante — tudo a prova e testar.
5. **C12 remanescente** (item 5 do M2) e os limites ja declarados nos cortes
   `docs/M2_CORTE_ISOLAMENTO.md`, `docs/M2_R3A_DIAGNOSTICOS.md`,
   `docs/M2_BLOQUEIO_PROMOCAO_IDENTITARIA.md` e
   `docs/M2_CORRECAO_DERIVACOES.md` permanecem.

## 6. Validacao deste corte

- `tests/test_m2_transport_identity.py` (arquivo novo, unico tocado):
  13 testes de regressao — ausencia de identidade, prova nao confiavel
  uniforme, falsificacao, isolamento de instancia/Relation, caducidade com o
  cadastro, emissao verificada, segredo opaco, revogacao, auditoria e caminho
  feliz ate o circuito. Suíte completa fica para a CI `test`.
- `python -m py_compile` nos modulos novos; `git diff --check origin/main...HEAD`
  limpo.

## 7. Fora de escopo deste corte

Politica de seguranca e controle de acesso existentes (nada foi alterado:
`security_config.py` e todos os caminhos atuais intactos; a fronteira nova e
aditiva e ninguem a invoca em producao); execucao autonoma (Fase VII);
efeitos externos; registro ou habilitacao de servidor MCP; emissao de
credencial em producao; deploy ou qualquer acao em producao.
