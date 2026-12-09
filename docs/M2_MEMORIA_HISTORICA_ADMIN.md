# M2 — memória histórica do admin

Este corte cria um inventário somente leitura e `text_free` da memória histórica em quarentena, com contagens por domínio e tabela derivadas do contrato de `core/db/cognitive_ownership.py`.

## Garantias

- O registro de Relation só vincula linhas antigas que já têm `agent_instance` igual à instância validada. Linhas sem instância ou de outra instância permanecem sem vínculo.
- A interface interna usa o vínculo de servidor e informa `instance_scoped`, `instance_legacy_unscoped` e `unscoped_without_instance_quarantined` sem copiar conteúdo.
- A interface de participante exige identidade, valida o claim de instância e não revela totais globais de legado ou de linhas sem instância.
- As métricas administrativas filtram a instância configurada, excluem lacunas `origin_quarantined = 1` e mantêm os gates `require_org_admin`/`require_master` existentes.
- Memória semântica só é lida com Relation elegível e com namespace explícito; a leitura não agrega o namespace histórico sem atribuição.

## Validação

Testes de regressão cobrem a vinculação de Relation, mascaramento de contagens para participante, divergência de instância e inventário interno sem texto privado. Os testes C12 acoplados e o detalhe administrativo permanecem parte da validação local e da CI.

## Fora de escopo

Não há migração nem expurgo de produção neste corte. Alterar política de acesso continua fora de escopo, e o aceite integral do M2 não é declarado.
