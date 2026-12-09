# M2 — consulta de questões e export do circuito

Este corte disponibiliza `question.query` e `export.export` no circuito local
M1/M2. Ambos resolvem a Relation vinculada no servidor, recusam escopo
inválido e aplicam o ledger de `derived_corrections`; consultas excluem
questões `pending`/`retracted` antes do limite e reportam as retenções. O
export usa linhas do recorte contextual e rotula cada uma por Relation ou
estado global da instância.

Replay idempotente de `experience.intake` informa retenção e não devolve
conteúdo quando a experiência está bloqueada. O teste cobre também uma
Relation do tipo `agent` em duas Relations distintas no mesmo banco.

Este documento **não declara aceite integral do M2**. A interface administrativa
de cadastro de Relations ainda valida tipos próprios; ampliar essa lista para
`agent` depende de revisão do mantenedor por ser uma mudança em política de
acesso. O export local também preserva o teto de 50 itens do recorte; export
com paginação completa segue aberto.
