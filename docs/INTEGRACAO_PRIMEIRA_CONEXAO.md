# Integracao inicial do servidor MCP de interioridade

Guia pratico para a primeira conexao de um host ao endpoint `/mcp` do JungAgent (contrato `0.1`, protocolo MCP `2024-11-05`). Todos os exemplos abaixo usam **dados sinteticos**.

## Pre-requisitos

- Credencial Bearer ativa e vinculada a uma Relation elegivel, enviada no header `Authorization: Bearer <token>`.
- Negociacao MCP via `initialize` com suporte a `2024-11-05`.
- Os campos opcionais `agent_instance`, `participant_user_id` e `relation_id` podem ser omitidos; quando enviados, precisam coincidir com o vinculo da credencial Bearer (exceto `conversation.compose`, que nao aceita esses campos).

## Fluxo minimo: capacidades -> ancora -> intake -> leitura

```mermaid
flowchart LR
    A["1. capabilities"] --> B["2. provenance.register_host_anchor"]
    B --> C["3. experience.intake"]
    C --> D["4. context.retrieve"]
```

### 1. Consultar capacidades e limites (`capabilities`)

Requisicao:

```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "method": "tools/call",
  "params": {
    "name": "capabilities",
    "arguments": {}
  }
}
```

Resposta (`content[0].text` deserializado):

```json
{
  "tools_invocable": true,
  "explicit_cycle_flow": true,
  "explicit_turn_capture": true,
  "automatic_turn_capture": false,
  "automatic_prompt_injection": false,
  "participant_identity_attestation": false,
  "model_generation": "explicit_injected_generator_only",
  "limits": {
    "experience_content_max_chars": 4000,
    "source_refs_max": 20,
    "host_anchor_operation_max_chars": 160,
    "host_anchor_version_max_chars": 40,
    "idempotency_key_max_chars": 128,
    "idempotency_key_format": "non_empty_trimmed_string",
    "will_outbox_poll_min_limit": 1,
    "will_outbox_poll_max_limit": 50,
    "context_item_content_max_chars": 300,
    "context_max_items": 20
  }
}
```

### 2. Registrar ancora do host (`provenance.register_host_anchor`)

Experiencias nao aceitam referencias em texto livre. Registre primeiro a operacao do host para obter um `source_ref` no formato `mcp_host#<id>`.

Requisicao:

```json
{
  "jsonrpc": "2.0",
  "id": 2,
  "method": "tools/call",
  "params": {
    "name": "provenance.register_host_anchor",
    "arguments": {
      "host_operation": "host.chat.turn",
      "operation_version": "1"
    }
  }
}
```

Resposta:

```json
{
  "contract_version": "0.1",
  "operation": "provenance.register_host_anchor",
  "source_ref": "mcp_host#1",
  "reused": false
}
```

### 3. Admitir experiencia ancorada (`experience.intake`)

Envie `content`, `source_refs` contendo o `source_ref` devolvido no passo anterior e uma `idempotency_key` unica.

Requisicao:

```json
{
  "jsonrpc": "2.0",
  "id": 3,
  "method": "tools/call",
  "params": {
    "name": "experience.intake",
    "arguments": {
      "content": "Registro sintetico da primeira conexao de integracao.",
      "source_refs": ["mcp_host#1"],
      "idempotency_key": "exemplo-primeira-conexao-001"
    }
  }
}
```

Resposta:

```json
{
  "contract_version": "0.1",
  "operation": "experience.intake",
  "reused": false,
  "experience_id": 1,
  "lifecycle_state": "admitted",
  "refusal_reason": null,
  "pending_review": false,
  "source_refs": ["mcp_host#1"],
  "anchor_support": {
    "supported": true,
    "pending_review": false,
    "refs": {"mcp_host#1": "verified"}
  },
  "version": 1
}
```

### 4. Ler contexto de volta (`context.retrieve`)

Requisicao:

```json
{
  "jsonrpc": "2.0",
  "id": 4,
  "method": "tools/call",
  "params": {
    "name": "context.retrieve",
    "arguments": {
      "focus": "primeira conexao",
      "limit": 5
    }
  }
}
```

Resposta (trecho ilustrativo):

```json
{
  "contract_version": "0.1",
  "operation": "context.retrieve",
  "limit": 5,
  "truncated": false,
  "items": [
    {
      "item_kind": "experience",
      "item_id": 1,
      "epistemic_class": "source_report",
      "lifecycle_state": "admitted",
      "content": "Registro sintetico da primeira conexao de integracao.",
      "content_truncated": false,
      "source_refs": ["mcp_host#1"],
      "anchor_valid": true
    }
  ]
}
```

- `content_truncated`: booleano por item. E `true` apenas para itens do tipo `experience` cujo conteudo valido foi cortado no limite (`limits.context_item_content_max_chars`, hoje `300`), sem revelar o tamanho original. Perguntas (`question`) e sinteses de elaboracao (`elaboration`) nao sofrem esse corte e devolvem `content_truncated: false`.
- `truncated`: booleano da lista inteira (indica que havia mais itens alem de `limit`; `limit` em `context.retrieve` e ajustado para o intervalo efetivo `1..20`, aceitando valores como `0` e `21`).

## Formato estruturado de erros e recusas

Em toda recusa de `tools/call` (tanto erros com `isError: true` quanto recusas registradas com `isError: false`, como `experience_refused`, `question_refused` e `scope_refused`), a resposta preserva `content[0].text` no formato anterior e acrescenta um objeto `error` com texto fixo (sem eco de dados enviados pelo cliente):

```json
{
  "content": [{"type": "text", "text": "source_refs_invalid_format"}],
  "isError": true,
  "error": {
    "code": "source_refs_invalid_format",
    "message": "All supplied source_refs were discarded because none matched '<prefix>#<id>'. Accepted prefixes: loop, conversation, dream, will, meta, rumination_insight, rumination_fragment, experience, mcp_host, work_run, work_ticket, work_delivery, hobby_artifact, agent_development, knowledge_gap, research.",
    "next_step": "Call provenance.register_host_anchor with host_operation and operation_version, then retry using the returned source_ref (mcp_host#<id>)."
  }
}
```

## Tabela de erros mais comuns

| `error.code` | Quando ocorre | Proximo passo |
|---|---|---|
| `source_refs_required` | Nenhuma referencia enviada (`[]`, ausente ou apenas espacos). | Chamar `provenance.register_host_anchor` e reenviar `source_refs` com o `mcp_host#<id>` retornado. |
| `source_refs_invalid_format` | `source_refs` foi enviado, mas todas as entradas foram descartadas por nao seguirem `<prefixo>#<id>`. | Usar um prefixo aceito (listado em `error.message`) ou registrar a ancora via `provenance.register_host_anchor`. |
| `source_refs_too_many` | Mais de `limits.source_refs_max` (`20`) referencias validas **distintas** apos normalizacao/deduplicacao (nao aplicado em `question.propose`). | Reduzir a lista para no maximo 20 referencias validas distintas. |
| `experience_refused` | Pelo menos uma ancora nao pode ser verificada neste escopo (recusa gravada com `lifecycle_state: "refused"`). | Registrar uma ancora valida nesta Relation via `provenance.register_host_anchor` e reenviar com nova `idempotency_key`. |
| `experience_content_required` | `content` vazio ou so espacos. | Enviar texto nao vazio em `content`. |
| `experience_content_too_long` | `content` excede `limits.experience_content_max_chars` (`4000`, apos trim em `experience.intake` e antes do trim em `conversation.exchange`). | Encurtar `content` para no maximo 4000 caracteres. |
| `host_anchor_operation_invalid` | `host_operation` (> 160 chars apos trim) ou `operation_version` (> 40 chars apos trim) ausente, nao string ou acima do limite. | Enviar strings nao vazias dentro dos limites efetivos apos trim. |
| `idempotency_key_required` | `idempotency_key` ausente ou so espacos. | Enviar string nao vazia (apos trim) com ate 128 caracteres. |
| `idempotency_key_too_long` | `idempotency_key` excede 128 caracteres apos trim. | Encurtar `idempotency_key` para no maximo 128 caracteres. |
| `idempotency_key_payload_mismatch` | Reuso da mesma `idempotency_key` com dados diferentes do pedido original. | Usar nova `idempotency_key` para pedido alterado ou reenviar o mesmo payload para replay. |
| `question_source_kind_invalid` | `source_kind` fora do enum declarado em `question.propose`. | Consultar `inputSchema.properties.source_kind.enum` via `tools/list`. |
| `will_outbox_limit_invalid` | `limit` de `will.outbox.poll` fora de `1..50`. | Enviar inteiro entre 1 e 50. |
| `will_delivery_confirmation_required` | `will.outbox.ack` com `outcome: "delivered"` sem `message_ids` validos. | Enviar `message_ids` da entrega ou usar `outcome: "failed"`. |
| `transport_identity_required` | Chamada sem credencial Bearer. | Configurar `Authorization: Bearer <token>`. |
| `transport_identity_unproven` | Credencial invalida, expirada ou revogada. | Confirmar se a credencial segue ativa e nao revogada. |
| `relation_scope_required_for_production` | Relation inativa, sem consentimento ou claim divergente. | Verificar elegibilidade da Relation e omitir claims conflitantes. |
| `invalid_arguments` | Argumento desconhecido ou fora do formato esperado pelo schema. | Conferir `inputSchema` (incluindo `required`) via `tools/list`. |

## Limites operacionais (`capabilities.limits`)

Consulte sempre `capabilities` em tempo de execucao; os valores sao derivados diretamente das constantes do codigo:

| Chave | Valor atual | Descricao |
|---|---|---|
| `experience_content_max_chars` | `4000` | Limite efetivo de `content` (apos trim em `experience.intake`; antes do trim em `conversation.exchange`) |
| `source_refs_max` | `20` | Limite efetivo de referencias validas distintas apos normalizacao/deduplicacao (nao aplicado em `question.propose`) |
| `host_anchor_operation_max_chars` | `160` | Limite efetivo de `host_operation` apos trim |
| `host_anchor_version_max_chars` | `40` | Limite efetivo de `operation_version` apos trim |
| `idempotency_key_max_chars` | `128` | Limite efetivo de `idempotency_key` apos trim |
| `idempotency_key_format` | `non_empty_trimmed_string` | Formato exigido pela validacao de chave |
| `will_outbox_poll_min_limit` | `1` | Limite minimo estrito em `will.outbox.poll` |
| `will_outbox_poll_max_limit` | `50` | Limite maximo estrito em `will.outbox.poll` |
| `context_item_content_max_chars` | `300` | Limite de exibicao do `content` apenas para itens `experience` em `context.retrieve` |
| `context_max_items` | `20` | Limite maximo efetivo de itens em `context.retrieve` (valores fora de `1..20` sao ajustados para `1` ou `20`) |

## Compatibilidade e escopo

- Clientes que leem apenas `content[0].text` continuam funcionando sem alteracoes; `error` e `content_truncated` e `capabilities.limits` sao campos adicionais.
- `next_step` e `message` do objeto `error` sao sempre textos fixos e nunca repetem dados enviados pelo cliente nem conteudo de outra Relation.
- Em `experience.intake`, quando a ancora e recusada, o objeto `error` (`experience_refused`) e o `error_code` registrado em `observability.query` sao identicos para ancora inexistente e ancora de outra Relation. Os campos legados `refusal_reason` e `anchor_support` permanecem inalterados para compatibilidade.
