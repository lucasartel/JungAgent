# M2 — consulta de questões e export do circuito

Este corte disponibiliza `question.query` e `export.export` no circuito local
M1/M2. Ambos resolvem a Relation vinculada no servidor, recusam escopo
inválido e aplicam o ledger de `derived_corrections`; consultas excluem
questões `pending`/`retracted` antes do limite e reportam as retenções. O
export faz uma leitura própria e atômica do circuito, restrita à Relation
verificada. Ele não aplica o limite do recorte contextual nem corta texto;
inclui experiências recusadas, questões em qualquer estado e as vozes
desbloqueadas de cada elaboração. Material `pending`/`retracted` mantém seus
metadados, mas seu conteúdo fica retido e contado em `correction_withheld`.

Replay idempotente de `experience.intake` informa retenção e não devolve
conteúdo quando a experiência está bloqueada. O teste cobre também uma
Relation do tipo `agent` em duas Relations distintas no mesmo banco.

Este documento **não declara aceite integral do M2**. A interface administrativa
de cadastro de Relations ainda valida tipos próprios; ampliar essa lista para
`agent` depende de revisão do mantenedor por ser uma mudança em política de
acesso. O export local não pagina nem trunca o conjunto atual da Relation;
`limit` é `null`, `offset` é `0` e `truncated` é sempre `false`.
