# M3 / Corte D — Circuito entre sessões via entrada HTTP MCP (evidência local sintética)

**Status:** validação local sintética concluída para o Corte 2 da Seção 5.1 (sem alteração de política de segurança/acesso, sem produção, sem credenciais reais, sem PR/push, workflow, merge ou deploy).

**Base:** `origin/main` em `dd746e9097b9030fd731d0a0de4122b8d71da570`.

---

## 1. Fronteira do reinício e separação entre simulação local e plataforma real

O teste `tests/test_m3_cross_session_http_mcp.py` atravessa o handler HTTP MCP real (`admin_web/routes/interiority_mcp_routes.py`, `POST /mcp`) usando SQLite persistente em disco e duas sessões de cliente separadas:

- **O que foi reiniciado entre a Sessão 1 e a Sessão 2:**
  1. Conexão SQLite do `HybridDatabaseManager` fechada (`db1.conn.close()`) e reaberta em nova instância (`db2`) sobre o mesmo arquivo SQLite.
  2. Módulo `admin_web.routes.interiority_mcp_routes` removido de `sys.modules` e recarregado com `init_interiority_mcp_routes(db2)`, descartando o estado anterior `_db`.
  3. Cliente simulado da Sessão 1 (`client1`) descartado; a Sessão 2 inicia um cliente novo (`client2`) com buffer em memória vazio, portando apenas o cabeçalho `Authorization: Bearer <credencial>`.
  4. Em cada requisição `POST /mcp`, `_dispatch()` (`admin_web/routes/interiority_mcp_routes.py:97-106`) instancia `InteriorityCircuit` e `InteriorityMCPAdapter` isolados por requisição.
- **O que NÃO foi reiniciado/executado:**
  - Processo OS completo com servidor ASGI (`uvicorn`/`FastAPI` em socket TCP), pois `fastapi` e `uvicorn` não estão instalados no ambiente offline de teste (o endpoint `mcp_post` é exercitado diretamente via stub de `APIRouter`/`JSONResponse`, no mesmo padrão de `tests/test_m3_http_mcp_routes.py`).
  - Cliente MCP real do OpenBot ou outro hospedeiro em produção/staging.
- **Uso modelado do contexto pelo cliente vs. plataforma real:**
  - `_SimulatedHTTPMCPClient.compose_modeled_reply` modela apenas localmente como um cliente consome `context.items` verificados (`anchor_valid == True`, `content` não vazio, excluindo o turno atual `exp2_id`) e os omite sob correção pendente ou revogação.
  - O acionamento é **explícito/manual** (`tools/call` em JSON-RPC 2.0; `automatic_turn_capture == False` e `automatic_prompt_injection == False`). Essa modelagem **não substitui** a evidência de uso efetivo por uma plataforma real (OpenBot ou segundo hospedeiro do Corte 3).

---

## 2. Matriz de evidências (reuso de #154/#155/#156/#158 + lacuna fechada)

| Requisito do Corte 2 | Evidência já existente reaproveitada | Lacuna fechada neste corte (`tests/test_m3_cross_session_http_mcp.py`) | Limite restante |
|---|---|---|---|
| Handshake HTTP `POST /mcp`, Bearer 401 uniforme e rejeição de claims divergentes (`-32602`) | `tests/test_m3_http_mcp_routes.py` (`test_http_mcp_requires_bearer_and_handles_jsonrpc`, `test_http_mcp_revoked_and_expired_credentials_share_401`, `test_http_mcp_null_params_and_arguments_and_claims`) | Reproduzido no fluxo entre sessões e estendido para claim divergente de `agent_instance` (`-32602`) após reabertura | Transporte via stub FastAPI sem socket `uvicorn` |
| `conversation.exchange`: idempotência (1 experiência + 1 `mcp_host#`) e conflito com conteúdo distinto sem sobrescrever/duplicar | `tests/test_m3_mcp_adapter.py` (`test_conversation_exchange_captures_idempotently_and_returns_scoped_context`); `tests/test_m3_http_mcp_routes.py` (`test_http_conversation_exchange_authenticates_two_instances_on_shared_db`) | Executado ponta a ponta via `POST /mcp` na Sessão 1 antes da reabertura do backend, checando contagens SQLite (`1`/`1`) e preservação do texto original após `idempotency_key_payload_mismatch` | Texto sintético; gerador de teste `_generator` |
| Recuperação na Sessão 2 entre os primeiros resultados por ID e fonte `mcp_host#<id>` verificável, sem usar turno atual como evidência | `engines/m4_offline_scenarios.py` (`S01_restart_continuity`, `S02_new_conversation_pertinent_retrieval` via adaptador direto) | Comprovado via `POST /mcp` após reabertura de `db2` e módulo de rotas (`context.retrieve` e `conversation.exchange` da Sessão 2 excluindo `exp2_id`), com `exp1_id` na posição 0, `anchor_valid == True` e `anchor_support.refs[mcp_host#] == "verified"` | Sem cliente MCP real do OpenBot |
| Isolamento por `Relation` e `agent_instance` distinta no mesmo banco | `tests/test_m3_mcp_adapter.py` (`test_conversation_exchange_keeps_instance_and_relation_context_isolated`, `test_cycles_and_scoped_observability_survive_adapter_restart`); `tests/test_m3_http_mcp_routes.py` (`test_http_mcp_keeps_concurrent_identity_scopes_separate`) | Comprovado após reabertura de `db2` via `POST /mcp` com cliente da `Relation`/`agent_instance` B (`items == []` em `context.retrieve` e `observability.query` isolado) | Sem tráfego HTTP concorrente em múltiplos processos OS |
| Credencial e `Relation` revogadas | `tests/test_m3_mcp_adapter.py` (`test_adapter_rejects_forged_claims_and_revoked_credentials`, `test_conversation_exchange_refuses_after_relation_revocation`); `tests/test_m3_http_mcp_routes.py` (`test_http_mcp_revoked_and_expired_credentials_share_401`); `S05` | Comprovado após persistência e reabertura via `POST /mcp`: revogar `Relation` devolve envelope fechado (`scope=None, items=[]`) na leitura e `invalid_or_refused_request` em `conversation.exchange`; revogar a credencial devolve HTTP `401` | Sem emissão/revogação via UI ao vivo |
| Correção pendente e reconciliação conforme contrato (`retained` e `retracted`) | `tests/test_m3_mcp_adapter.py` (`test_explicit_m3_flow_persists_and_retrieves_without_private_observability`); `engines/m4_offline_scenarios_corrections.py` (`S03` com `retracted` via adaptador direto) | Comprovado ponta a ponta via `POST /mcp` a partir de `conversation.exchange`: `correction.apply` retém o item/conteúdo (`correction_withheld.pending >= 1`), `correction.reconcile(retained)` restaura o item com âncora `mcp_host#` válida e `correction.reconcile(retracted)` mantém o segundo turno retido | Sem revisão humana real via cockpit |
| Uso modelado do contexto pelo cliente vs. uso por plataforma real | `engines/m4_offline_protocol.py` (`SimulatedHostAgent`) + `docs/M3_ADAPTADOR_MCP_OPENBOT.md` | `_SimulatedHTTPMCPClient` demonstra consumo apenas de contexto prévio verificado e ausência após correção/revogação | Uso por plataforma real (OpenBot / segundo hospedeiro) segue pendente do ensaio remoto/Corte 3 |
