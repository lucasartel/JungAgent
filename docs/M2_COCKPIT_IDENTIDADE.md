# M2 — agregados auditaveis do cockpit e identidade

Este corte fecha os agregados globais ainda pendentes apontados em
`M2_AGREGADOS_GLOBAIS.md`: contagens do cockpit e estatisticas de identidade.
Nao declara aceite integral do M2.

As interfaces internas e de participante sao distintas. Ambas validam o
vinculo da instancia pelo resolvedor compartilhado dos agregados; a interface
de participante recebe identidade e Relation explicitamente. Consultas usam
`agent_instance = ?`, nunca contam linhas sem escopo (`legacy_unscoped` fica
`None`) e retornam envelopes `text_free` com falha estavel para schema antigo
ou erro de consulta. As telas mantem as chaves numericas historicas quando o
agregado esta disponivel, junto ao envelope para auditoria.

O corte nao altera politica de acesso existente, leitores de contexto,
execucao autonoma, schema, producao nem comportamento de LLM. O item de
memoria historica do admin, autenticacao efetiva pelo hospedeiro e demais
limites M2 permanecem abertos.

Validacao: `tests/test_m2_cockpit_identity_aggregates.py` (SQLite temporario,
isolamento, recusa, schema fail-closed, interfaces separadas e formato do
envelope). A suite completa permanece para CI.
