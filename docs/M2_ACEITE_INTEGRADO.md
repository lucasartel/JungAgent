# Aceite integrado local do M2

O teste `tests/test_m2_integrated_acceptance.py` conduz um fluxo local com
`HybridDatabaseManager`, credenciais admitidas pela fronteira de transporte,
duas instancias no mesmo SQLite, participante humano, participante
`relation_type="agent"` e uma Relation sem opt-in. Cobre entrada de experiencia,
questao, elaboracao, recuperacao, consulta, correcao pendente e conciliada,
exportacao, revogacao e exclusao verificavel. Os testes de unidade M2 existentes
complementam as recusas de prova ausente/forjada e suas auditorias sem segredo.

O aceite comprova localmente o escopo da Relation, bloqueio por consentimento,
isolamento entre instancias/participantes, preservacao das Relations vizinhas,
revogacao antes do expurgo, limpeza das celulas SQLite e do namespace local de
arquivos, remocao das credenciais da Relation e retencao da ancora de consentimento
e do evento de auditoria. Vetores sao incluidos somente quando um adaptador
vetorial e injetado explicitamente; sem adaptador, nenhum acesso externo e feito.
Qualquer verificacao incompleta retorna `completed: false` com o resultado da
superficie que nao foi comprovada.

## Fora do escopo deste aceite

- Expurgo em producao e qualquer efeito no Railway ou em bancos/volumes remotos.
- Configuracao de `MEM0_HISTORY_DB_PER_INSTANCE` e apagamento de historico legado
  sem classificacao segura por Relation.
- Bloqueio de `get_context` vetorial legado, que depende de capacidade externa
  ainda nao comprovada.
- Ampliacao de `relation_type="agent"` na interface administrativa.
- Atestacao da identidade real fornecida pelo OpenBot; a credencial valida o
  vinculo cadastrado, nao a identidade humana ou de agente por tras do host.
- Integracao OpenBot/MCP, captura automatica por turno, ou promocao ao M3.

O teste roda offline com SQLite temporario e gerador deterministico, sem LLM,
rede, Qdrant ou producao. A CI do repositório continua sendo a verificacao da
suíte completa.
