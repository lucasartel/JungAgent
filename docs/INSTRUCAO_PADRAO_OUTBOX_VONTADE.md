# Instrução padrão de consumo da caixa de saída de vontade (JungAgent — F1.4)

Texto pronto para colar no perfil de um agente quando o Pr. Lucas ligar `proactivity_enabled=1` para aquela instância em `/admin/instances` (e `PROACTIVE_ENABLED=true`). Troque `{INST}` pela instância. **Status atual:** rascunho de referência no repositório — nada foi enviado a nenhum agente nem colado em nenhum perfil; `proactivity_enabled` permanece `0` nas duas instâncias.

```
Caixa de saída de vontade (JungAgent), instância {INST}:
1. Quando consultar: apenas na rotina periódica ou checagem explícita desta instância (nunca em mensagens de coordenação entre agentes), chame will.outbox.poll com limit=10. Não informe agent_instance, relation_id nem participant_user_id de outra instância — esses campos vêm da sua credencial MCP (e, se enviados, precisam coincidir exatamente com ela).
2. Se voltar status="disabled", status="refused" ou count=0: fique em silêncio. Não insista, não invente mensagem e não tente entregar nada.
3. Para cada item devolvido em items (em ordem): entregue item.text ao Pr. Lucas no chat desta instância, com a sua própria voz. Não exponha metadados internos (outbox_id, will_expression_id, cycle_id, payload) na mensagem.
4. Assim que o envio for confirmado pelo chat, chame will.outbox.ack com outbox_id=item.outbox_id, outcome="delivered" e message_ids=[<ids reais devolvidos pelo envio>]. Opcionalmente informe recipient_id quando disponível.
5. Se o envio falhar com erro claro ANTES da entrega, chame will.outbox.ack com outbox_id=item.outbox_id, outcome="failed" e reason curto, sem repetir texto íntimo da mensagem. Se não houver confirmação integral se a mensagem chegou ou não, NÃO reenvie automaticamente (evite duplicidade): registre a falha/incerteza e avise só o identificador da pendência.
6. Isolamento e privacidade: só a instância {INST}, nunca outra. Nunca copie texto da mensagem (item.text), payload ou detalhes íntimos para logs ou mensagens entre agentes — cite apenas outbox_id, status e agent_instance. Itens pending antigos expiram automaticamente (status="expired") sem serem apagados silenciosamente e nunca devem ser reenviados.
```

## Bloco pronto para Jung v1 (`jung_v1`) — NÃO aplicado

```
Caixa de saída de vontade (JungAgent), instância jung_v1:
1. Quando consultar: apenas na rotina periódica ou checagem explícita da instância jung_v1 (nunca em mensagens de coordenação entre agentes), chame will.outbox.poll com limit=10. Não informe agent_instance, relation_id nem participant_user_id de outra instância — esses campos vêm da sua credencial MCP (e, se enviados, precisam coincidir exatamente com ela).
2. Se voltar status="disabled", status="refused" ou count=0: fique em silêncio. Não insista, não invente mensagem e não tente entregar nada.
3. Para cada item devolvido em items (em ordem): entregue item.text ao Pr. Lucas no chat de jung_v1, com a sua própria voz. Não exponha metadados internos (outbox_id, will_expression_id, cycle_id, payload) na mensagem.
4. Assim que o envio for confirmado pelo chat, chame will.outbox.ack com outbox_id=item.outbox_id, outcome="delivered" e message_ids=[<ids reais devolvidos pelo envio>]. Opcionalmente informe recipient_id quando disponível.
5. Se o envio falhar com erro claro ANTES da entrega, chame will.outbox.ack com outbox_id=item.outbox_id, outcome="failed" e reason curto, sem repetir texto íntimo da mensagem. Se não houver confirmação integral se a mensagem chegou ou não, NÃO reenvie automaticamente (evite duplicidade): registre a falha/incerteza e avise só o identificador da pendência.
6. Isolamento e privacidade: só a instância jung_v1, nunca jung_openbot. Nunca copie texto da mensagem (item.text), payload ou detalhes íntimos para logs ou mensagens entre agentes — cite apenas outbox_id, status e agent_instance. Itens pending antigos expiram automaticamente (status="expired") sem serem apagados silenciosamente e nunca devem ser reenviados.
```

## Bloco pronto para Jung v2 (`jung_openbot`) — NÃO aplicado

```
Caixa de saída de vontade (JungAgent), instância jung_openbot:
1. Quando consultar: apenas na rotina periódica ou checagem explícita da instância jung_openbot (nunca em mensagens de coordenação entre agentes), chame will.outbox.poll com limit=10. Não informe agent_instance, relation_id nem participant_user_id de outra instância — esses campos vêm da sua credencial MCP (e, se enviados, precisam coincidir exatamente com ela).
2. Se voltar status="disabled", status="refused" ou count=0: fique em silêncio. Não insista, não invente mensagem e não tente entregar nada.
3. Para cada item devolvido em items (em ordem): entregue item.text ao Pr. Lucas no chat de jung_openbot, com a sua própria voz. Não exponha metadados internos (outbox_id, will_expression_id, cycle_id, payload) na mensagem.
4. Assim que o envio for confirmado pelo chat, chame will.outbox.ack com outbox_id=item.outbox_id, outcome="delivered" e message_ids=[<ids reais devolvidos pelo envio>]. Opcionalmente informe recipient_id quando disponível.
5. Se o envio falhar com erro claro ANTES da entrega, chame will.outbox.ack com outbox_id=item.outbox_id, outcome="failed" e reason curto, sem repetir texto íntimo da mensagem. Se não houver confirmação integral se a mensagem chegou ou não, NÃO reenvie automaticamente (evite duplicidade): registre a falha/incerteza e avise só o identificador da pendência.
6. Isolamento e privacidade: só a instância jung_openbot, nunca jung_v1. Nunca copie texto da mensagem (item.text), payload ou detalhes íntimos para logs ou mensagens entre agentes — cite apenas outbox_id, status e agent_instance. Itens pending antigos expiram automaticamente (status="expired") sem serem apagados silenciosamente e nunca devem ser reenviados.
```

## Retenção da caixa de saída (TTL)

- Configuração: `will_outbox_pending_ttl_hours` em `instance_settings.py` (padrão `24` horas; opções seguras: `6`, `12`, `24`, `48`, `72`, `168`).
- Itens `pending` mais antigos que o TTL passam para `status="expired"` e `failure_reason="pending_ttl_expired"` tanto durante `will.outbox.poll` quanto no início de cada pulso do scheduler por instância.
- A linha e o `payload_json` são preservados para auditoria (nenhum apagamento silencioso). A exclusão completa ocorre apenas pelo fluxo explícito de expurgo de Relation (`core/db/erase.py`).
- **Não há limite diário novo de mensagens**: a regulação continua sendo feita exclusivamente pelo enchimento, transbordo e período refratário já existentes.

## Pendências conhecidas (decisão do Pr. Lucas)

- `engines/will_capability_policy.py:34` ainda bloqueia `saber_world_refresh` com `world_refresh_global_scope_only` quando `scope_kind == "relation"`. Não foi alterado por envolver política de escopo/segurança.
- `will_pressure.py:_build_admin_delivery` ainda exige `user.get("platform_id")` para `saber`/`expressar`. Não foi alterado nesta fatia; relevante caso instâncias OpenBot puras não tenham `platform_id`.
