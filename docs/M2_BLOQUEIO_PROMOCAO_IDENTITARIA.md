# M2 — Bloqueio de promocao identitaria nos fluxos de consolidacao (C12e)

**Status:** corte implementado e testado localmente; **nao declara aceite
integral do M2**. Fecha o item 2 de `docs/M2_CORTE_ISOLAMENTO.md`: impedir
promocao de texto incompleto ou hipotese sem evidencia para identidade
nuclear. O veredito `core/db/cognitive_ownership.assess_identity_promotion`
(R3a) ja gateava a ponte ruminacao→identidade; este corte fecha sobre ele os
fluxos de consolidacao de identidade C12e — o extrator
`agent_identity_extractor.store_extracted_identity`, funil unico do job de
consolidacao (`agent_identity_consolidation_job`), do trigger admin
(`admin_web/routes/agent_identity_routes.py`) e do consciousness loop.

Nada aqui altera politica de seguranca, habilita execucao autonoma, envia
mensagens ou toca producao; proveniencia, trilha de revisao e isolamento
existentes sao preservados.

## O que este corte cobre

| Garantia | Como fica | Teste |
|---|---|---|
| Texto incompleto nao vira nucleo | Todo item `nuclear` passa por `assess_identity_promotion` (completude/legibilidade via `is_insight_text_complete`); recusa `incomplete_content:*` fica na trilha, `agent_identity_core` intacto | `tests/test_c12e_identity_promotion_gate.py` |
| Hipotese sem evidencia nao vira nucleo | `evidence_count` = fontes corroboradoras distintas do MESMO claim no MESMO escopo, resolvidas no servidor (trilha de revisao + referencias da linha existente + fonte atual); piso `min_evidence_count = 2` — observacao de fonte unica fica `insufficient_supporting_evidence` | idem |
| Classe epistemica | Simbolo episodico e conceito de dominio extraidos como "nuclear" sao recusados (`episodic_symbol_not_identity_claim` / `domain_concept_not_identity_claim`) | idem |
| Trilha de revisao | Toda decisao — `promoted`, `reaffirmed`, `deferred` ou `refused` — e gravada em `agent_identity_promotion_reviews` (claim, fonte, motivo do veredito, `epistemic_status`, versao da politica, `evidence_count`, escopo) | idem |
| Proveniencia | Linhas promovidas carimbam `source_refs_json` com TODAS as fontes corroboradoras e `provenance_json` com `epistemic_status`, `confidence_policy`, `promotion_reason`, `evidence_count`, `maturation_days`; reafirmacao mescla as referencias e a proveniencia existentes em vez de sobrescrever | idem |
| Reafirmacao sem duplicar origem | Nova observacao de claim ja nuclear revisa a linha existente (mesmo conteudo, mesmo escopo) sem inserir linha duplicada; replay da mesma conversa nao infla evidencia | idem |
| Isolamento por instancia e Relation | Evidencia e revisao sao consultadas por `agent_instance` + `COALESCE(origin_relation_id,'')`; claim em Relation/instancia vizinha nunca corrobora o escopo alheio e o nucleo so nasce no escopo resolvido no servidor | idem |
| Expurgo por Relation (C12g) | A trilha nasce no schema canonico e entra no inventario de `core/db/erase.py`: `content`, `decision` e `reason` sao redigidos com a Relation; escopo, referencias, classificadores, politica, contagem e timestamp seguem audit-safe | `tests/test_c12t33_erase_relation.py` |
| Fail-safe | Sem veredito nao ha promocao: falha do gate e recusa fechada (`refused`/`promotion_gate_unavailable`) auditavel, sem derrubar as demais categorias; erro de persistencia mantem o rollback transacional existente | idem |

## Mecanismo

1. **Veredito unico.** O extrator nao decide promocao: chama
   `assess_identity_promotion` com a politica declarativa
   `IDENTITY_CONSOLIDATION_POLICY` (`c12e_consolidation_v1`). A politica exige
   o que o fluxo mede no servidor — completude, classe epistemica e
   corroboracao (`min_evidence_count = 2`, igual a base) — e mantem os pisos de
   profundidade/novidade em zero porque o extrator nao produz esses scores
   (novidade e resolvida no servidor, entre nova promocao e reafirmacao).
   A certeza gravada vem de `compute_certainty` (politica declarativa), nunca
   do `certainty` auto-reportado pela extracao.
2. **Evidencia e corroboracao, nao auto-declaracao.** O `evidence_count` nunca
   vem do LLM: sao as fontes distintas ja revisadas para o mesmo claim no
   mesmo escopo (`agent_identity_promotion_reviews`), as referencias da linha
   existente do nucleo e a conversa atual. Replays da mesma conversa contam
   uma vez. So observacoes ELEGIVEIS contam (Revisao da PR #126): recusa por
   falha do gate ou por certeza abaixo do piso falha antes do veredito e nunca
   corrobora, e observacoes que o veredito nao reconheceu como alegacao
   identitaria (texto incompleto, simbolo episodico, conceito de dominio)
   tambem nao — uma recusa seguida de uma unica observacao valida mantem o
   claim fora do nucleo (`evidence_count = 1`).
3. **Trilha de revisao.** `agent_identity_promotion_reviews` e criada no schema
   canonico (`core/db/schema.py`) e garantida de novo, aditivamente, pelo
   proprio extrator (`_ensure_promotion_reviews`), no mesmo padrao das colunas
   de proveniencia. Cada observacao vira uma linha com o veredito e o motivo
   auditavel — inclusive recusas por piso de certeza
   (`extraction_certainty_below_floor`) e por falha do gate. Como carimba a
   Relation, a trilha entra no contrato de propriedade cognitiva
   (`core/db/cognitive_ownership.py`, dominio `identity_core`) e no inventario
   de expurgo (`core/db/erase.py`): `content`, `decision` e `reason` sao
   redigidos com a Relation (as demais Relations ficam intactas), o restante
   segue audit-safe (`preserved_field`).
4. **Reafirmacao.** Claim ja existente no mesmo escopo recebe a nova evidencia
   sem duplicar linha: `supporting_conversation_ids` cresce, `source_refs_json`
   e `provenance_json` sao mesclados (o que existia — inclusive
   `contradicting_source_refs` da ponte — e preservado) e
   `last_reaffirmed_at` avanca.

## Limites remanescentes (M2 segue aberto)

1. **Profundidade/novidade sem sinal no extrator**: a politica de consolidacao
   nao bloqueia por esses eixos; se o fluxo passar a produzi-los, ligar os
   pisos a `IDENTITY_PROMOTION_POLICY` e um ajuste revisavel.
2. **Certeza auto-reportada continua como piso**: o limiar
   `MIN_CERTAINTY_FOR_NUCLEAR` (pre-veredito) segue ativo, agora com recusa
   auditavel; o veredito nao depende dele.
3. **Demais facetas identitarias**: contradicoes, selves possiveis, facetas
   relacionais, meta-conhecimento, agencia e capitulos mantem seus limiares
   proprios (`MIN_TENSION_FOR_CONTRADICTION` etc.); o veredito R3a cobre o
   nucleo (`agent_identity_core`).
4. **Evidencia nao cruza fluxos**: observacoes da extracao e insights da ponte
   ruminacao nao somam `evidence_count` entre si (a ponte continua com a sua
   contagem propria de tensao).
5. **Linhas legadas nao sao reclassificadas**: registros anteriores ao gate
   permanecem como estao ate revisao ou expurgo (C12g); novas observacoes
   sobre eles passam pelo veredito normalmente.
6. **Itens 3–5 do M2 continuam abertos** em `docs/M2_CORTE_ISOLAMENTO.md`:
   correcao de derivacoes, autenticacao de transporte e C12 remanescente.

## Aceite local

- `tests/test_c12e_identity_promotion_gate.py` (10), `tests/test_c12e_identity_ownership.py` (7),
  `tests/test_r3a_identity_promotion.py` (15), `tests/test_cognitive_ownership_contract.py` (6),
  `tests/test_c12t33_erase_relation.py` (14), `tests/test_database_schema.py` (2) e os acoplados a
  schema/expurgo (`test_c12c5_closing_audit`, `test_c12h_integrated_acceptance`,
  `test_admin_memory_detail_quarantine`, `test_c12g_relation_file_erase`,
  `test_c12c4_real_schema_flow`; 34) verdes, um arquivo por vez.
  Os novos testes de elegibilidade de evidencia falham sem a correcao
  (checagem negativa executada); `git diff --check origin/main...HEAD` limpo.
- Nenhuma chamada LLM, scheduler, Telegram, banco de producao, push ou custo
  foi acionada na validacao local; a suite completa roda na CI `test`.
