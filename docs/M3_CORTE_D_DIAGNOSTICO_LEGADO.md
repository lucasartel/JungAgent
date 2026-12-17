# M3 / Corte D — Diagnóstico da recuperação legada no MCP

**Status:** diagnóstico local e especificação do menor caminho seguro (sem alteração da política de recuperação, sem importação automática de histórico e sem acesso à produção).

**Base:** `origin/main` em `dd746e9097b9030fd731d0a0de4122b8d71da570`, com reprodução automatizada via leitores canônicos em fixtures SQLite sintéticas (`tests/test_m3_cut_d_legacy_retrieval_diagnosis.py`).

---

## 1. Por que uma conversa visível no leitor legado pode faltar no MCP

Mesmo quando `agent_instance`, `relation_id` e `participant_user_id` coincidem (`Relation` ativa com consentimento concedido), o leitor legado/painel e as ferramentas MCP leem **camadas distintas**:

| Camada / Operação | Onde está no código | Tabela(s) lida(s) | Filtro e comportamento real |
|---|---|---|---|
| Escritor de conversa legada (`save_conversation`) | `core/db/conversations.py:70-272` | Grava em `conversations` | Resolve `Relation` elegível; **não** cria `interiority_experiences`, `interiority_elaborations` nem `knowledge_gaps` com `question_kind`. |
| Leitor legado (`get_user_conversations`, `count_conversations`) | `core/db/conversations.py:274-368` | `conversations` | `user_id` + `relation_id` elegível (ou `agent_instance` para admin legado); não exige derivação M1/M3. |
| Painel admin (`_count_relation_conversations`, análise de usuário, dashboard) | `admin_web/routes/relations_routes.py:182-209`, `user_analysis_routes.py:123-295`, `dashboard_routes.py:299-323` | `conversations` | Usa `count_conversations`/`get_user_conversations` (ou `LEFT JOIN conversations` no dashboard). |
| Fronteira autenticada do adaptador MCP (`InteriorityMCPAdapter.call`) | `engines/interiority_mcp_adapter.py:60-76, 158-252`, `engines/transport_identity.py` | Credencial Bearer + cadastro de `agent_relations` | Autentica o pedido por `admit_transport_request` (`176-182`); `verify_relation_claim` (`engines/interiority_scope.py:119-191`) confere apenas consistência cadastral sob a instância vinculada, sem autenticar o principal. |
| `context.retrieve` | `engines/interiority_mcp_adapter.py:68, 158-252, 633`, `engines/interiority_circuit.py:452-479`, `engines/interiority_context.py:149-434` | `knowledge_gaps`, `interiority_experiences`, `interiority_elaborations` + `interiority_voices` | Nunca lê `conversations` como item primário. Sob `db_lock`, exclui `blocked_records` antes da busca, valida âncoras por `focus_validator` na busca indexada de experiências (`core/db/interiority_store.py:885, 957-981`) e revalida `_current_anchor_support` (`engines/interiority_context.py:59-127`) na entrega, retendo `content=None` quando `anchor_valid=False`. |
| `question.query` | `engines/interiority_mcp_adapter.py:65, 158-252, 630`, `engines/interiority_circuit.py:87-96`, `engines/interiority_export.py:40-78`, `core/db/knowledge_questions.py:663-803` | `knowledge_gaps` | Exige `question_kind IS NOT NULL`, `origin_quarantined = 0`, `question_state IN DEFAULT_RETRIEVAL_STATES` (`active`, `investigating`, `postponed`, `reformulated`), ausência em `blocked_records` (contando apenas `question` em `correction_withheld`) e pertinência lexical quando `query` não é vazio. **Não** revalida `_current_anchor_support` na consulta. |
| `export.export` | `engines/interiority_mcp_adapter.py:71, 158-252, 636`, `engines/interiority_circuit.py:98-106`, `engines/interiority_export.py:88-182` | `knowledge_gaps`, `interiority_experiences`, `interiority_elaborations` + `interiority_voices` | Lista todo o acervo M1/M2 do vínculo sem filtro de `focus`, `limit` ou `question_state`, retendo `content=None` (`withheld=True`) apenas para linhas em `blocked_records`. |

**Conclusão direta:**
1. **`context.retrieve` não consulta `conversations` diretamente.** Uma conversa gravada por `save_conversation` sem passar por `conversation.exchange`, `experience.intake`, `question.propose` ou `elaboration.elaborate` aparece no leitor legado e no painel, mas não possui derivações nas tabelas M1/M3.
2. **`question.query` exige registro de questão elegível.** Conversas brutas em `conversations` e registros legados de `knowledge_gaps` com `question_kind IS NULL` ficam fora de `search_knowledge_questions`. Além disso, `out_of_personal_scope` contabiliza apenas `interiority_experiences`, `interiority_elaborations` e `knowledge_gaps` do participante em outras Relations, nunca `conversations`.

---

## 2. Causas distintas observáveis nos leitores canônicos

Ao comparar `get_user_conversations`/`count_conversations`, `context.retrieve`, `question.query` e `export.export`, cada causa produz um padrão distinto entre **presença no painel/leitor**, **presença do item no MCP**, **presença do conteúdo** e **bloqueio**:

1. **Derivação ausente (`conversations` sem M1/M3):**
   - Leitor legado e painel mostram a conversa no vínculo; `context.retrieve`, `question.query` e `export.export` retornam `items=[]` (mesmo se houver `knowledge_gap` legado com `question_kind IS NULL`).
2. **Falta de posse comprovada (`legacy_unscoped`, `agent_instance IS NULL` ou `relation_id IS NULL`):**
   - `get_user_conversations` sob `relation_id` não lista a linha sem escopo e nenhuma `Relation` é inferida.
   - Se uma derivação no escopo citar `conversation#<id>` sem posse, `verify_anchor_support` (`core/db/knowledge_question_anchors.py:138-195, 198-295`) retorna `unverifiable` (`pending_review=True`). Se o item chegar à janela de `context.retrieve`, ele terá `anchor_valid=False` e `content=None`. A questão elegível ainda pode aparecer em `question.query` e no export. O export inclui `pending_review` nas experiências.
3. **Fonte indisponível, contradita ou sob correção/retratação**
   - **Fonte removida (`missing`) ou contradita (`contradicted`):** o `focus_validator` impede que o conteúdo de uma experiência com âncora inválida a promova por foco. A experiência ainda pode entrar por recência se houver vagas, com `anchor_valid=False` e `content=None`. Questões já selecionadas em `context.retrieve` têm o mesmo tratamento de conteúdo. Em `question.query`, a questão elegível continua listada, pois esse leitor não reavalia `_current_anchor_support`.
   - **Correção/retratação (`correction.apply` pendente ou retratada):** ambos `context.retrieve` e `question.query` excluem os IDs bloqueados antes do corte de `limit` (não consomem vagas) e reportam `correction_withheld` (`context.retrieve` conta todos os tipos bloqueados da Relation; `question.query` conta só `question`); `export.export` mantém o item listado com `withheld=True` e `content=None`.
4. **Recusa de escopo e fronteira sem oráculo:**
   - Credencial ausente ou inválida falha em `admit_transport_request` (`transport_identity_required` / `transport_identity_unproven`).
   - Claim de outro `relation_id` ou `participant_user_id` e ID inexistente respondem ambos `relation_scope_required_for_production`, sem distinguir existência fora do vínculo.
   - `Relation` revogada fecha `get_user_conversations` (`relation_not_eligible`) e fecha `context.retrieve`, `question.query` e `export.export` com o envelope uniforme `scope=None, items=[], reason="relation_scope_required_for_production"`.
5. **Foco, janela curta e estado da questão:**
   - **Foco e janela (`limit`, `DEFAULT_CONTEXT_LIMIT=5`):** `context.retrieve` preenche `items` com questões (`DEFAULT_RETRIEVAL_STATES`), depois experiências (`list_experiences_in_scope`) e elaborações; em `limit` curto, itens mais prioritários truncam os demais (`truncated=True`) e experiências com âncora inválida não roubam vaga quando há `focus`.
   - **Estado distinto da questão:** após `question.revise` para `answered`, `abandoned` ou `blocked`, a questão sai de `DEFAULT_RETRIEVAL_STATES` (`core/db/knowledge_questions.py:638`) e desaparece de `context.retrieve` e `question.query`, mas continua visível em `export.export`.

---

## 3. Comparação das alternativas e menor caminho seguro

| Alternativa | Comportamento | Segurança / Aderência à Seção 5.1 | Decisão |
|---|---|---|---|
| **A. Apenas diagnóstico pelos leitores existentes** | Mantém `context.retrieve` apenas sobre M1/M3 | Seguro, porém conversas pré-M3 no mesmo vínculo seguem invisíveis até captura manual. | Base diagnóstica atual (M3/Corte D, parte 1). |
| **B. Promoção automática em massa de `conversations`** | Converte histórico legado automaticamente em `knowledge_gaps`, `agent_identity_core` ou memória nuclear | **Insegura:** viola o contrato M0 e a Seção 5.1; mistura relato bruto com questão/crença e arrisca promover `legacy_unscoped`. | **Descartada.** |
| **C. Menor caminho seguro (âncora `conversation#id` verificável, sem promoção automática)** | Permite admitir ou consultar sob demanda, em corte futuro aprovado, apenas turnos com `agent_instance`, `relation_id` elegível e `user_id` coincidentes e verificáveis via `conversation#<id>` como relato de fonte (`experience`), mantendo `question.query` restrita a questões propostas e `legacy_unscoped` em revisão explícita. | Exige instância, `Relation`, participante e consentimento vigentes; preserva origem e explica recusas; sem promoção automática a questão, crença ou memória nuclear. | **Recomendada para o próximo corte específico.** |

### Regras operacionais de investigação autorizada
- **Leitura autorizada pelo vínculo.** Qualquer verificação real exige autorização explícita, escopo estabelecido pela credencial vinculada à `Relation` e uma via de consulta somente leitura que aplique esse escopo antes de consultar registros. O adaptador normal registra eventos em `interiority_mcp_events` e a recuperação com foco pode sincronizar o índice de âncoras. Para um diagnóstico estritamente sem escrita, as chamadas usadas nas fixtures ficam restritas ao ambiente isolado.
- **Limites da leitura avulsa:** abrir uma conexão SQLite ad-hoc fora do processo do servidor não compartilha `db_lock` em memória nem oferece snapshot unificado com escritas externas se o chamador não isolar o arquivo/transação; o diagnóstico automatizado neste corte não cria helper genérico novo e valida exclusivamente os leitores canônicos em fixtures sintéticas (`tests/test_m3_cut_d_legacy_retrieval_diagnosis.py`).
- **Privacidade:** nenhum dado real, identificador pessoal ou exemplo de produção deve constar no roteiro, nos testes ou em logs.

---

## 4. Limites deste corte

- Não altera `engines/interiority_context.py`, `engines/interiority_export.py` nem a política de recuperação em produção.
- Não importa histórico legado para `interiority_experiences` nem atribui `Relation` a linhas `legacy_unscoped`.
- Validação restrita a fixtures sintéticas locais offline; não há acesso à produção, envio externo, PR, merge ou deploy.
