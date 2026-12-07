# M0 — Inventario do nucleo reutilizavel (dependencias, dados e licencas)

**Status:** especificacao revisavel (M0 da Secao 5.1 do documento mestre). Nenhuma
implementacao, migracao de dados ou mudanca de politica de seguranca faz parte
deste corte.

**Base:** `origin/main` em `59862ee8c063a596d252782f8712654d2ae2a70e` (02/12/2026).
Metadados de licenca consultados no PyPI em 02/12/2026.

**Marcacao de evidencia:** `verificado` = observado direto no repositorio ou em
metadado publico consultado nesta data; `nao verificado` = nao conferido neste
corte e tratado como incerteza em `docs/M0_CONTRATO_INTEGRACAO.md`.

---

## 1. Escopo do inventario

Este inventario responde a tres perguntas do M0:

1. Quais dependencias, dados e licencas existem no nucleo que o middleware de
   interioridade pode reutilizar?
2. Onde esta a fronteira entre **memoria profunda** (responsabilidade do
   middleware) e **memoria geral** (responsabilidade do harness hospedeiro)?
3. O que e reaproveitavel, o que e legado e o que deve ficar fora do nucleo?

Nada aqui autoriza remocao, migracao ou parada do sistema legado (Secao 5.1 do
mestre: o sistema existente permanece operacional).

## 2. Licenca do repositorio

- `LICENSE`: **MIT**, `Copyright (c) 2025 lucasartel` — *verificado*.

## 3. Dependencias de terceiros e licencas

Licencas abaixo sao as **declaradas pelos proprios pacotes no PyPI** em
02/12/2026 (*verificado* via API publica). A coluna "Papel" reflete o uso real
observado no codigo desta base.

| Pacote | Papel atual | Licenca declarada (PyPI) | No nucleo reutilizavel |
|---|---|---|---|
| `openai` | chamadas de modelo (`llm_providers.py`, `core/engine.py`, `core/embeddings.py`, `core/database.py`, `dream_engine.py`) | Apache-2.0 | sim |
| `anthropic` | fallback de modelo (`llm_providers.py`, `core/engine.py`, `core/database.py`) | Apache-2.0 | sim |
| `httpx` | HTTP de apoio (`consciousness_loop.py`, `engines/controlled_action.py`, `work/autonomy.py`, `work/briefs.py`) | BSD-3-Clause | sim (apoio) |
| `requests` | envio de mensagens ao Telegram em funcao de integracao (`jung_rumination.py`, `_send_telegram_text_chunks`) | Apache-2.0 | nao (funcao de integracao) |
| `mem0ai` | memoria semantica (`mem0_memory_adapter.py`) | Apache-2.0 | adaptador |
| `qdrant-client` | vetores (`mem0_memory_adapter.py`) | Apache-2.0 | adaptador |
| `rank-bm25` | busca hibrida legada (`bm25_search.py`) | Apache-2.0 | legado |
| `chromadb` | armazenamento vetorial legado (substituido por mem0) | Apache-2.0 (classificador) | legado |
| `langchain`, `langchain-chroma`, `langchain-community` | pipeline legado de embeddings | MIT | legado |
| `sentence-transformers` | embeddings legados | Apache-2.0 | legado |
| `pydantic` | modelos de dados | MIT | sim |
| `numpy` | suporte numerico | BSD-3-Clause | sim (apoio) |
| `python-dotenv` | carregamento de configuracao (`core/config.py`) | BSD-3-Clause | sim (apoio) |
| `fastapi`, `uvicorn`, `jinja2`, `python-multipart` | admin web (`main.py`, `admin_web/`) | MIT / BSD-3-Clause | nao (interface legada) |
| `python-telegram-bot` | interface Telegram (`telegram_bot.py`) | **LGPL-3.0-only** | nao (interface legada) |
| `bcrypt` | autenticacao do admin (`admin_web/auth*`) | Apache-2.0 | nao |
| `stripe` | pagamentos (`payment_gateway.py`) | MIT (classificador) | nao |
| `reportlab` | geracao de PDF | BSD | nao |
| `PyPDF2` | leitura/paginacao de anexos PDF (`engines/work_scheduler.py`, `engines/work_task_manager.py`, `work/attachments.py`) | BSD (classificador) | nao (funcao de integracao) |

**Achados:**

1. *Verificado* por varredura AST dos imports: os modulos do nucleo (`core/`,
   `engines/`, `work/`, `jung_rumination.py`, `will_engine.py`,
   `dream_engine.py`, `consciousness_loop.py`, `llm_providers.py`) importam
   diretamente de terceiros `openai`, `anthropic` e `httpx` (camada de
   modelo/HTTP), **alem de** `python-dotenv` (`core/config.py`, carregamento
   de configuracao), `requests` (`jung_rumination.py`, apenas no import local
   de `_send_telegram_text_chunks`, envio ao Telegram) e `PyPDF2` (imports
   locais em `engines/work_scheduler.py`, `engines/work_task_manager.py` e
   `work/attachments.py`, leitura/paginacao de anexos PDF). `mem0ai` e
   `qdrant-client` entram somente via `mem0_memory_adapter.py`, que o documento
   mestre ja define como armazenamento de interface substituivel.
   Distincao de fronteira: `openai`, `anthropic`, `httpx` e `python-dotenv` sao
   dependencias proprias do nucleo reutilizavel (modelo, HTTP de apoio e
   configuracao); `requests` e `PyPDF2` aparecem somente em funcoes de
   integracao (Telegram e anexos PDF) e devem ficar fora do nucleo ou atras de
   interfaces substituiveis, junto com `mem0ai`/`qdrant-client`.
2. *Verificado*: a unica licenca com copyleft na lista e `python-telegram-bot`
   (LGPL-3.0-only), usada apenas na camada de interface (`telegram_bot.py`).
   O nucleo reutilizavel nao deve importar a camada Telegram; redistribuicao
   combinada com a interface exige atender a LGPLv3 (biblioteca trocavel).
   *Nao verificado:* o tratamento juridico exato para um eventual pacote do
   middleware — confirmar com o mantenedor antes de qualquer distribuicao.
3. *Verificado*: `requirements-test.txt` e minimo (`pytest`, `python-dotenv`);
   `tests/conftest.py` stuba dependencias de producao via `sys.modules`, o que
   permite rodar a suíte sem as dependencias pesadas.

## 4. Dados persistidos

### 4.1 SQLite (fonte de verdade dos jobs internos)

Schema concentrado em `core/db/schema.py` e complementado por `CREATE TABLE`
em modulos especificos (`core/db/relations.py`, `core/db/erase.py`,
`jung_rumination.py`, `core/db/knowledge_unit_index.py`) e por migracoes em
`migrations/`. Familias de armazenamento — *verificado* em
`core/db/cognitive_ownership.py` (`OWNERSHIP_CONTRACTS`, mapa canonico C12):

| Familia | Tabelas/armazenamentos declarados | Classe de origem |
|---|---|---|
| Registro de Relations | `agent_relations` (ancora de consentimento) | relation_private |
| Perfis de participante | `users` + `data/users/instances/<instance>/relations/<relation_id>/users/<user_id>/profile.md` | relation_private |
| Conversas | `conversations` | relation_private |
| Fatos estruturados | `user_facts`, `user_facts_v2`, `user_patterns`, `user_milestones` (RETIRED R1a-2/F-1), `psychometric_evidence` | legacy_unscoped -> relation_private |
| Memoria semantica | `mem0/Qdrant relation:<relation_id>` + fallback SQLite | relation_private |
| Estado relacional | `relational_state` | relation_private |
| Ruminacao | `rumination_fragments`, `rumination_tensions`, `rumination_insights`, `rumination_log` | relation_private |
| Influencia de ruminacao | agregado runtime sem texto | authorized_aggregate |
| Working Memory | `working_memory_items`, `working_memory_broadcasts` | instance_global |
| Metas e acoes controladas | `goal_threads`, `goal_steps`, `controlled_action_runs`, `action_proposals` | instance_global |
| Sonhos | `agent_dreams` | instance_global |
| Identidade | `agent_identity_core`, `agent_identity_contradictions`, `agent_possible_selves`, `agent_narrative_chapters`, `agent_relational_identity` | instance_global |
| Questoes (R1) | `knowledge_gaps` (colunas `question_*` aditivas), `knowledge_gap_revisions`, `knowledge_question_unit_links` | com escopo C12 |
| Unidades de conhecimento (R1b/R1c) | `knowledge_units`, `knowledge_unit_index` | com escopo C12 |
| Loop de consciencia | `consciousness_loop_state`, `consciousness_loop_events`, `consciousness_loop_phase_results`, `consciousness_loop_artifacts`, `consciousness_phase_config`, `consciousness_phase_pulses` | instance_global |
| Work | `work_projects`, `work_briefs`, `work_runs`, `work_artifacts`, `work_approval_tickets`, `work_delivery_events`, `work_experience_events`, `work_project_attachments`, `work_destinations`, `work_skill_providers` | com `origin_relation_id` |
| Auditoria de expurgo | `relation_erase_events` (fora dos mapas de expurgo, por desenho) | auditoria |

Notas (*verificadas* nos docstrings citados):

- `user_milestones` esta **RETIRED** (sem produtor e sem consumidor); o contrato
  permanece para que linhas legadas ainda sejam expurgadas corretamente.
- Linhas com `relation_id`/`origin_relation_id` NULL estao em **quarentena
  legada** e nunca sao lidas nem compartilhadas por inferencia
  (`core/db/relation_scope.py`, `work/retention.py`).

### 4.2 Vetores (mem0 + Qdrant)

- Namespace por Relation: `relation:<relation_id>` (*verificado* em
  `core/db/cognitive_ownership.py`).
- Config por variaveis de ambiente (*verificado* em `mem0_memory_adapter.py`):
  `QDRANT_URL`, `QDRANT_API_KEY`, `OPENROUTER_API_KEY`, `OPENAI_API_KEY`,
  `MEM0_LLM_MODEL`, `OPENAI_EMBEDDING_MODEL`, `OPENAI_EMBEDDING_BASE_URL`,
  `MEM0_HISTORY_DB_PATH` (caminho do cache local de historico do mem0) e
  `MEM0_HISTORY_DB_PER_INSTANCE` (opt-in do runtime por instancia, default
  OFF).
- Cache local do mem0 (`history`/`messages`, texto derivado privado):
  `mem0_history.<carimbo>.db` por instancia (carimbo lossless, vinculo
  arquivo<->instancia verificado), inventariado somente leitura por
  `core/db/vector_cache_inventory.py`; o caminho padrao pre-corte
  (`~/.mem0/history.db`) e legado reportado SEM contagens (arquivo
  compartilhado), nunca atribuido por inferencia.
- Status no mapa de ownership: **PARTIAL** — a leitura falha fechada por
  Relation e o inventario verificavel foi entregue
  (`docs/M2_DERIVACOES_VETORIAIS_CACHES.md`); o expurgo de vetores historicos e
  o caminho de exclusao dos caches continuam abertos.

### 4.3 Arquivos e volumes

- Perfis por Relation/participante em `data/users/instances/<instance>/...`
  (*verificado* no mapa de ownership).
- Anexos de Work com expurgo proprio (`work/retention.py`).
- Producao roda em Railway com volume em `RAILWAY_VOLUME_MOUNT_PATH`
  (`AGENTS.md`, `migrate_add_consent.py`) — *nao tocado* neste corte.

## 5. Superficie do nucleo reutilizavel

| Modulo | Papel | Reaproveitamento no middleware |
|---|---|---|
| `core/db/knowledge_questions.py` | registro, estados e transicoes versionadas (CAS) das questoes R1; motivo apenas nos destinos de `_REASON_ALWAYS` ou em reabertura de estado encerrado (Secao 3.2 do contrato) | ciclo de vida de questoes |
| `core/db/knowledge_question_anchors.py` | sustentacao `tipo#id` (`verified`/`missing`/`unauthorized`/`unverifiable`) | proveniencia e fronteiras de confianca |
| `core/db/knowledge_question_selection.py` | selecao de questoes vivas para leitura/ruminacao (leitura pura, sem transicao de estado) | selecao de questoes |
| `core/db/knowledge_question_links.py`, `knowledge_units.py`, `knowledge_unit_index.py` | vinculos versionados questao<->unidade | elaboracoes |
| `core/db/cognitive_provenance.py` | proveniencia (`source_refs`, regex `SOURCE_REF_RE`) | proveniencia |
| `core/db/cognitive_ownership.py` | mapa canonico de ownership C12 (runtime-neutral) | escopos multi-relacionais |
| `core/db/relations.py`, `core/db/relation_scope.py` | elegibilidade fail-closed (`require_eligible_relation`) | autorizacao por Relation |
| `core/db/erase.py`, `erase_vectors.py`, `erase_files.py`, `erase_fs.py` | expurgo verificavel fora do Work | revogacao/exclusao |
| `work/retention.py` | expurgo do Work com auditoria propria imune | revogacao/exclusao |
| `core/db/legacy_exports.py`, `endojung_snapshot_export.py` | exportacao com escopo pessoal rotulado e `count_out_of_personal_scope` | exportacao |
| `core/engine.py` (pipeline canto/contracanto/coro), `engines/bakhtinian_polyphony.py` | elaboracao dialogica (tese/antitese/sintese) | operacao `elaborar` |
| `jung_rumination.py` | fragmentos -> tensoes -> insights | elaboracao |
| `llm_providers.py` | provedores de modelo (OpenRouter primario, Anthropic fallback) | geracao por modelo |
| `mem0_memory_adapter.py` | adaptador de memoria semantica | armazenamento substituivel |
| `security_config.py` | flags de ambiente (`ENABLE_UNSAFE_ADMIN_ENDPOINTS`, default `false`) | seguranca (sem mudanca) |

## 6. Fronteira memoria profunda x memoria geral

Definicao da Secao 5.1 do mestre: o harness hospedeiro conserva conversa,
memoria geral, arquivos, ferramentas, canais, autorizacoes de acao e (quando
disponivel) agendamento e provedor de modelo; o JungAgent conserva a **memoria
profunda da instancia**: questoes, elaboracoes, perspectivas, vontade,
identidade reflexiva, referencias de evidencia e historico de revisao.

| Conteudo | Destino | Base atual | Observacao |
|---|---|---|---|
| Questoes, estados e revisoes | profunda | `knowledge_gaps` `question_*`, `knowledge_gap_revisions` | ja versionadas (CAS); motivo so quando exigido pela Secao 3.2 do contrato |
| Elaboracoes (canto/contracanto/coro, ruminacao, unidades) | profunda | `knowledge_units*`, `rumination_*`, `core/engine.py` | preserva incerteza e ausencia de sintese |
| Identidade reflexiva | profunda | `agent_identity_*` | promocao exige evidencia (R3a) |
| Vontade | profunda | `agent_will_*` | so orientacao/proposta (M5); nunca executa |
| Referencias de evidencia | profunda | `source_refs`/ancoras `tipo#id` | somente referencia; o texto continua na origem |
| Historico de revisao e auditoria de expurgo | profunda | `knowledge_gap_revisions`, `relation_erase_events`, `work_experience_events` | trilha auditavel |
| Conversa em bruto | geral (hospedeiro) | `conversations` | o middleware nao copia o historico completo |
| Recuperacao semantica de conversa | geral (hospedeiro) | mem0/Qdrant sobre conversas | segue no hospedeiro no primeiro teste |
| Arquivos, ferramentas, canais, agendamento, provedor de modelo | hospedeiro | fora do repositorio | contrato exige capacidades declaradas |

**Consequencia de desenho:** o middleware armazena *referencias* de evidencia e
conteudo proprio de interioridade; nunca uma copia integral do historico do
hospedeiro. Referencias externas podem ficar inacessiveis: registrar
disponibilidade e incerteza, sem inventar fonte (mestre, Secao 5.1).
