# Inwart

Reflective continuity for long-lived AI agents.

Inwart (previously known publicly as JungAgent) is a research and development initiative focused on digital interiority.

Website: [inwart.org](https://inwart.org/)

This repository retains its historical GitHub name (`lucasartel/JungAgent`). It develops an independent interiority middleware for persistent AI agents that connects to agent harnesses (the systems that coordinate models, tools, and conversations). The codebase also houses the original research application, referred to below as **the JungAgent application**, including its eight-phase daily loop, admin dashboard, and optional Telegram interface.

The project explores a concrete architectural question:

> What happens when a persistent AI system is structured not only to answer prompts, but to preserve, revisit, and revise unresolved questions and state across encounters?

## Important note on terminology

Terms used in this repository such as **dream**, **rumination**, **will**, and **world consciousness** name computational models and symbolic data-processing pipelines. They do not claim consciousness, feelings, subjective experience, or human-like awareness.

## What Inwart is building

Most LLM applications are organized around stateless prompt-response turns.

Inwart acts as a separate interiority layer for persistent agents:

- **The host harness** retains its general memory, conversations, files, tools, channels, and action permissions.
- **The interiority layer** stores scoped experiences, open questions, reflective identity records, elaborations, and source anchors across encounters.
- **Explicit exchange** connects the host and the middleware through a bounded contract over MCP (`POST /mcp` over HTTP or `stdio`; automatic turn capture and prompt injection depend on the host).
- **Bounded initiative** keeps proactivity separate from memory exchange. Producing a proposal or queueing an outbox item does not grant permission to send messages or execute external actions.

Its theoretical influences include:

- Carl Jung, for concepts around psyche structure, symbolic material, and individuation
- Mikhail Bakhtin, for dialogism, polyphony, and the non-neutrality of language

## Current status

Capabilities are treated as available only when supported by code and evidence in this repository:

- **Implemented in this repository:**
  - Multi-instance registry (`agent_instances` with `host_kind` values `native`, `openbot`, `claude_code`, `codex`, `mcp_client`, `other`) and orthogonal Relation-level consent/scoping with per-Relation Bearer transport credentials.
  - Authenticated MCP middleware server (`POST /mcp` JSON-RPC 2.0, MCP protocol `2024-11-05`, contract version `0.1`, plus a local `stdio` host) exposing 18 explicit tools including `will.outbox.poll` and `will.outbox.ack` (`engines/interiority_mcp_adapter.py`, `engines/interiority_mcp_server.py`, `admin_web/routes/interiority_mcp_routes.py`).
  - Eight-phase daily loop (`consciousness_loop.py`) with configurable pulses (up to 8 per phase), retry/cooldown policies, per-instance opt-in (`consciousness_loop_enabled`), and durable scheduler leases (`engines/instance_consciousness_scheduler.py`).
  - Computational subsystems for rumination, dream generation, identity tracking, world context, work briefs, hobby art generation, and will dynamics with an instance-scoped delivery outbox.
  - FastAPI admin dashboard (including `/admin/instances`, `/admin/relations`, `/admin/instance/setup`, identity, rumination, dreams, world consciousness, will, art/hobby, and visual map).
  - SQLite operational persistence and `mem0` + Qdrant semantic memory controlled by `SEMANTIC_MEMORY_ENABLED` (default `true`; legacy ChromaDB runtime removed).
  - Optional Telegram interface (`telegram_bot.py`) with direct replies active and all platform-initiated (non-reply) outbound sends blocked fail-closed by default (`TELEGRAM_NON_REPLY_ENABLED=false`).
- **In progress:**
  - Ongoing operational integration with OpenBot (already connected) and testing with additional MCP clients.
  - Completion of verification gates documented in [`docs/DOCUMENTO_MESTRE_EMULACAO_COGNITIVA_V2.md`](docs/DOCUMENTO_MESTRE_EMULACAO_COGNITIVA_V2.md).
- **Future directions (not yet implemented or validated):**
  - Broader portability across agent harnesses.
  - Longitudinal behavioral evaluation.
  - Long-lived digital companions, robotic pets, autonomous NPCs in virtual worlds, and epistemic research partners.

## Core architecture

### Instances and Relations

A single deployment can host multiple isolated agent instances in the `agent_instances` table (`core/db/agent_instances.py`). Each instance has:

- an `instance_id`, `display_name`, `host_kind` (`native`, `openbot`, `claude_code`, `codex`, `mcp_client`, or `other`), and `status` (`active`, `paused`, or `archived`);
- three per-instance boolean flags, all defaulting to `0` (disabled) on new instances:
  - `consciousness_loop_enabled`: opts the instance into the daily loop scheduler (note: the configured legacy `AGENT_INSTANCE` default is still scheduled unconditionally in `engines/instance_consciousness_scheduler.py`);
  - `proactivity_enabled`: opts the instance into the will-pulse scheduler and `will.outbox.poll`;
  - `telegram_phase_notifications_enabled`: opts the instance into Telegram phase alerts (currently has no web UI toggle in `/admin/instances`).

**Relations** (`/admin/relations`) form an orthogonal consent and scoping axis binding an `(agent_instance, participant_user_id)` pair. MCP transport credentials (`Authorization: Bearer <token>`) are issued and revoked per Relation and automatically scope every request to that instance, participant, and Relation.

### Persistent memory

Conversation traces and derived records are persisted in SQLite (operational source of truth) and optionally indexed in Qdrant via `mem0` (semantic memory):

- user facts and recurring patterns
- milestones and relational signals
- agent identity structures
- scoped experiences, open questions, elaborations, and provenance anchors (`mcp_host#<id>`)

### Rumination

The rumination subsystem (`jung_rumination.py`) revisits stored fragments and processes them into tensions and insights, with bridge logic (`identity_rumination_bridge.py`) connecting rumination outputs to identity records.

### Dream engine

The dream module (`dream_engine.py`) processes recent stored material through symbolic prompts to generate narratives. Paid image generation is opt-in (`IMAGE_GENERATION_ENABLED=false` by default).

### Identity

The application maintains a persistent identity layer (`agent_identity_*.py`, `core/engine.py`) covering:

- core identity
- contradictions
- possible selves
- relational identity
- current mind state

These records are updated programmatically from interactions and scheduled internal processing.

### World consciousness

The world-context module (`world_consciousness.py`) ingests external context and present-day themes to supply:

- temporal context and external tensions
- continuity of tracked world themes
- seeds for the Work and Hobby/Art phases

### Will dynamics and outbox

The will module (`will_engine.py`, `will_pressure.py`) tracks internal weighting across three computational drives:

- **Saber (Knowing):** interpreting, distinguishing, and conceptualizing information
- **Relacionar (Relating):** maintaining contact and continuity in dialogue
- **Expressar (Expressing):** producing structured language, symbol, or form

For outbound initiative, the per-instance will-pulse scheduler (`engines/will_pulse_scheduler_instances.py`) never sends messages directly to an external host. Instead, it queues items into an instance- and Relation-scoped **outbox** (`engines/adapters/openbot_will_adapter.py`):

1. The host polls `will.outbox.poll` (`limit` 1 to 50) using its Relation-bound Bearer token.
2. If `agent_instances.proactivity_enabled` is `0`, the tool returns `status="disabled"`. If the Relation scope is missing or ineligible, it returns `status="refused"`.
3. The host decides whether and how to deliver any returned item to the user.
4. The host reports the result via `will.outbox.ack` with `outcome="delivered"` (plus `message_ids`) or `outcome="failed"` (plus `reason`).
5. Unclaimed `pending` items expire after `will_outbox_pending_ttl_hours` (default `24` hours in `instance_settings.py`) and are marked `status="expired"` (`failure_reason="pending_ttl_expired"`) while preserving the row for audit.

See [`docs/INSTRUCAO_PADRAO_OUTBOX_VONTADE.md`](docs/INSTRUCAO_PADRAO_OUTBOX_VONTADE.md) for the reference polling instructions (draft in Portuguese).

### Visual map

The admin area includes visual inspection views (`admin_web/routes/research_lab_mind.py`) showing how fragments, tensions, and insights cluster over time.

## The daily loop

The daily cycle (`consciousness_loop.py`) schedules eight phases across 24 hours:

| Window | Key | Phase | Behavior |
|---|---|---|---|
| `00:00–02:00` | `dream` | Dream | Runs `DreamEngine` on recent material (images only when `IMAGE_GENERATION_ENABLED=true`). |
| `02:00–03:00` | `identity` | Identity | Consolidates identity records from stored interactions and pending experiences. |
| `03:00–06:00` | `rumination_intro` | Rumination (I) | Runs introverted rumination over fragments, tensions, and insights. |
| `06:00–09:00` | `world` | World Consciousness | Refreshes external world state and produces `work_seeds` and `hobby_seeds`. |
| `09:00–15:00` | `work` | Work/Action | Plans and executes pending instance-scoped `work_briefs`. When no brief is pending, the phase finishes cleanly with no work executed (`work_no_briefs`). |
| `15:00–19:00` | `hobby` | Hobby/Art | Generates a cycle art piece from `hobby_seeds` and recent material (`HobbyArtEngine`). Paid image-provider calls require `IMAGE_GENERATION_ENABLED=true`. |
| `19:00–22:00` | `rumination_extro` | Rumination (II) | Runs extroverted rumination collecting material from the day. |
| `22:00–24:00` | `will` | Will | Updates the three will drives and goal threads. |

Loop execution mechanics:

- **Pulses:** each phase can run up to `8` scheduled pulses per cycle (`MAX_PHASE_PULSE_COUNT = 8`, configured in `consciousness_phase_config`).
- **Retries and cooldown:** default policy is `2` retries (`max_attempts = 3`) with a `10`-minute cooldown (`DEFAULT_PHASE_RETRY_LIMIT`, `DEFAULT_PHASE_RETRY_COOLDOWN_MINUTES`).
- **Instance leases:** `engines/instance_consciousness_scheduler.py` isolates runs per instance using durable leases (`consciousness_loop_scheduler_leases`, 180s lease, 30s heartbeat).
- **Timezone limitation:** `consciousness_loop.py` currently hardcodes `LOOP_TIMEZONE = ZoneInfo("America/Sao_Paulo")` (falling back to UTC-3) instead of reading `INSTANCE_TIMEZONE`.
- **Legacy code note:** the `placeholder_summary` strings in `consciousness_loop.py` are leftover metadata from early scaffolding; all eight phase runners listed above are implemented and wired in `execute_phase()`.

## Interfaces

### MCP middleware (primary integration interface)

Host harnesses connect to Inwart through JSON-RPC 2.0 over HTTP (`POST /mcp`, max payload 1 MB) or locally via `stdio` (`engines/interiority_mcp_server.py`).

- **Protocol:** MCP `2024-11-05`, Inwart contract version `0.1`
- **Authentication:** `Authorization: Bearer <token>` bound to an active Relation (issued in `/admin/relations`). Optional `agent_instance`, `participant_user_id`, and `relation_id` arguments may be omitted; if sent, they must match the credential (except `conversation.compose`, which rejects caller-supplied identity fields).
- **Exposed tools (18):**

| Area | Tools |
|---|---|
| Capabilities | `capabilities` |
| Provenance & intake | `provenance.register_host_anchor`, `experience.intake` |
| Context & conversation | `context.retrieve`, `conversation.exchange`, `conversation.compose` |
| Questions & elaboration | `question.propose`, `question.query`, `question.revise`, `elaboration.elaborate` |
| Corrections & export | `correction.apply`, `correction.reconcile`, `export.export` |
| Cycles & observability | `cycle.record_intention`, `cycle.record_result`, `observability.query` |
| Will outbox | `will.outbox.poll`, `will.outbox.ack` |

Guides in this repository (currently in Portuguese):
- [`docs/INTEGRACAO_PRIMEIRA_CONEXAO.md`](docs/INTEGRACAO_PRIMEIRA_CONEXAO.md) — minimal first-connection flow (`capabilities` -> `provenance.register_host_anchor` -> `experience.intake` -> `context.retrieve`), synthetic examples, schemas, and limits.
- [`docs/M3_ADAPTADOR_MCP_OPENBOT.md`](docs/M3_ADAPTADOR_MCP_OPENBOT.md) — original M3 adapter design reference (written before `conversation.compose` and `will.outbox.*` were added).

### Admin web dashboard

Built with FastAPI, Jinja2, and HTMX. Main areas include:

- instance registry and flag controls (`/admin/instances`)
- per-instance circadian cycle monitoring dashboard (`/admin/instances/<instance_id>/cycle`, authorized via `require_org_admin`)
- Relations and MCP transport credentials (`/admin/relations`)
- installation healthcheck (`/admin/instance/setup`)
- identity, rumination, dreams, world consciousness, will, art/hobby, and visual map

### Public landing page

Served at `/` (`admin_web/templates/home.html`).

### Telegram bot (optional / legacy interface)

The Telegram integration (`telegram_bot.py`) remains in the codebase for direct conversational access when configured:

- Direct replies to user-initiated Telegram messages work when `TELEGRAM_BOT_TOKEN` is set.
- **All platform-initiated (non-reply) outbound Telegram sends** (proactive messages, phase alerts, dream/hobby/rumination notifications, and will delivery) are blocked fail-closed by default via `TELEGRAM_NON_REPLY_ENABLED=false` (`security_config.py`).
- Phase notifications are additionally gated per instance by `telegram_phase_notifications_enabled` (default `0`).

> **Current runtime limitation:** in `main.py`, `lifespan()` checks `TELEGRAM_BOT_TOKEN` before registering background schedulers and returns early when the token is absent. Without `TELEGRAM_BOT_TOKEN`, the HTTP server (FastAPI, `/mcp`, `/admin`, `/health`, `/`) still starts, **but** the daily loop, will-pulse scheduler, world consciousness refresh, memory/identity consolidation, extraction retry, maturation drain, and knowledge-unit index schedulers do not start.

## Wellness position

The application is scoped for reflective dialogue and self-knowledge, not for clinical diagnosis or therapeutic substitution.

Design commitments present in the codebase include:

- reflective support rather than clinical authority
- crisis redirection (CVV `188` / `cvv.org.br` in `telegram_bot.py` and system prompt rules in `core/config.py`)
- Relation erasure pathways (`core/db/erase.py`, `scripts/erase_relation.py`)
- pseudonymized user identifiers and LGPD-aware consent handling (`telegram_bot.py`)

## Installation

A single deployed service hosts the FastAPI web app, the `/mcp` endpoint, SQLite persistence, and (when `TELEGRAM_BOT_TOKEN` is set) the background schedulers and optional Telegram bot. Inside that service, you can register multiple isolated `agent_instances` and bind each host harness via a Relation and Bearer credential.

For a new client-facing deployment using MCP:

1. Deploy the service with persistent storage for SQLite and create a master admin account (`setup_instance.py`).
2. Configure `TELEGRAM_BOT_TOKEN` if you expect `main.py` to start the background schedulers inside the web process (see the current startup limitation below).
3. Register the agent instance in `/admin/instances` and assign it to the correct **Organization** (`org_id`). The form defaults to `No organization` (`admin_web/templates/agent_instances.html`), and `/admin/instances/<instance_id>/cycle` only serves `org_admin` accounts whose `org_id` matches the instance's `org_id` (`core/db/instance_cycle_dashboard.py`). New rows start with `consciousness_loop_enabled=0` and `proactivity_enabled=0` in the database; keep `proactivity_enabled` off until you explicitly opt in to outbox polling.
4. Create a Relation for `(instance, participant)` in `/admin/relations` and issue a Bearer transport credential.
5. Connect your MCP host to `POST /mcp` using `Authorization: Bearer <token>`, following [`docs/INTEGRACAO_PRIMEIRA_CONEXAO.md`](docs/INTEGRACAO_PRIMEIRA_CONEXAO.md).
6. **Required before delivery:** enable `consciousness_loop_enabled` for that instance in `/admin/instances` and verify its dedicated cycle dashboard at `/admin/instances/<instance_id>/cycle` **using the client's authorized account** (confirming both visibility of their own instance and isolation from other instances/organizations).

Each client-facing instance must have its own active, complete eight-phase daily cycle and an operational monitoring dashboard at `/admin/instances/<instance_id>/cycle`. Per [`docs/DOCUMENTO_MESTRE_EMULACAO_COGNITIVA_V2.md`](docs/DOCUMENTO_MESTRE_EMULACAO_COGNITIVA_V2.md), enabling the flag alone is not acceptance: before treating an instance as delivered, observe a full eight-phase cycle in the validation environment (persisted state, restart recovery without duplication, and failure/missed-phase visibility), confirm the dashboard indicators match recorded runs, and verify isolation so each authorized client sees only their own instances and data.

Authorized access to `/admin/instances/<instance_id>/cycle` (`admin_web/routes/agent_instances_routes.py`, `core/db/instance_cycle_dashboard.py`):

- Protected by `require_org_admin` and served with `Cache-Control: private, no-store`.
- `master` admins can inspect the cycle dashboard for any registered instance.
- `org_admin` accounts can inspect only instances whose `agent_instances.org_id` matches their own `org_id`; requests for unknown or unauthorized instances return `404 Instância não encontrada`.
- The view reads persisted operational state (`consciousness_loop_state`, latest `consciousness_loop_phase_results`, allowed failure categories, and summary counts) without bootstrapping the scheduler.

> **Current startup limitation without `TELEGRAM_BOT_TOKEN`:** in `main.py`, `lifespan()` returns early when `TELEGRAM_BOT_TOKEN` is unset. Without that token, the HTTP server (`/`, `/health`, `/mcp`, `/admin`) still starts, **but** the daily loop and the other background schedulers do not start. As a result, a deployment running `main.py` without `TELEGRAM_BOT_TOKEN` cannot execute the required per-instance daily cycle inside the web process and is not a complete client-facing delivery.

Older multi-tenant organization routes still exist as legacy infrastructure and are not the recommended path for new installations.

### Requirements

- **Python 3.11+** (`runtime.txt` pins `python-3.11.7`; `Dockerfile` uses `python:3.11-slim`)
- **Persistent storage** for the SQLite database
- **At least one LLM provider key** (e.g., `OPENROUTER_API_KEY`; optional fallbacks: `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `XAI_API_KEY`)
- **Master admin account** for the web dashboard (`setup_instance.py`)
- **Optional — Qdrant cluster or endpoint** if keeping `SEMANTIC_MEMORY_ENABLED=true` (recommended for semantic memory; otherwise set `SEMANTIC_MEMORY_ENABLED=false` to run SQLite-only)
- **Telegram bot token** from BotFather (optional for Telegram chat, **currently required** in `main.py` to start the background schedulers, including the required per-instance daily cycle, inside the web process)

### Environment

Copy `.env.example` and adjust values for your deployment:

```bash
cp .env.example .env
```

Key variables (model values below reflect the current defaults in `core/config.py`, `dream_engine.py`, `hobby_art_engine.py`, and `.env.example`; treat them as defaults/examples):

```bash
# Default legacy instance identity
INSTANCE_NAME=JungAgent
AGENT_INSTANCE=jung_v1
INSTANCE_TIMEZONE=America/Sao_Paulo

# Admin identity (legacy / Telegram setup)
ADMIN_PLATFORM=telegram
ADMIN_PLATFORM_ID=
TELEGRAM_ADMIN_IDS=
ADMIN_USER_ID=

# LLM providers and default models
OPENROUTER_API_KEY=your-openrouter-key
OPENAI_API_KEY=optional-openai-key
CONVERSATION_MODEL=z-ai/glm-5
INTERNAL_MODEL=z-ai/glm-5
DREAM_TEXT_FALLBACK_MODEL=openai/gpt-4o-mini

# Paid image generation (opt-in)
IMAGE_GENERATION_ENABLED=false
DREAM_IMAGE_PROVIDER=openrouter_nano_banana
DREAM_IMAGE_MODEL=google/gemini-3.1-flash-image-preview
HOBBY_ART_IMAGE_PROVIDER=openrouter_nano_banana
HOBBY_ART_IMAGE_MODEL=google/gemini-3.1-flash-image-preview

# Semantic memory via mem0 + Qdrant (set false for SQLite-only mode)
SEMANTIC_MEMORY_ENABLED=true
QDRANT_URL=https://your-cluster.qdrant.io
QDRANT_API_KEY=your-qdrant-api-key
QDRANT_COLLECTION_NAME=jung_memories_jung_v1
MEM0_LLM_MODEL=openai/gpt-4o-mini
MEM0_LLM_BASE_URL=https://openrouter.ai/api/v1
OPENAI_EMBEDDING_MODEL=openai/text-embedding-3-small
OPENAI_EMBEDDING_BASE_URL=https://openrouter.ai/api/v1
ENABLE_LEGACY_CHROMA=false

# Proactivity, loop, and safety gates
PROACTIVE_ENABLED=true
ACTIVE_CONSCIOUSNESS_ENABLED=true
ISM_PROMPT_CONTEXT_ENABLED=false
ISM_PROMPT_CONTEXT_ADMIN_ONLY=true
ENABLE_UNSAFE_ADMIN_ENDPOINTS=false

# Telegram (optional for chat; currently required by main.py to start background schedulers)
TELEGRAM_BOT_TOKEN=
TELEGRAM_NON_REPLY_ENABLED=false
```

Notes on specific variables:

- `INSTANCE_NAME=JungAgent` is kept intentionally as the technical default because `instance_config.py` and `instance_setup.py` reference the literal `"JungAgent"`.
- `PROACTIVE_ENABLED` defaults to `true` in `instance_config.py` and `.env.example`, and controls the global will-pulse scheduler (`main.py`) and legacy proactive sending. It does **not** globally block `will.outbox.poll`: `poll_outbox()` in `engines/adapters/openbot_will_adapter.py` checks only the instance's `proactivity_enabled` flag and the verified Relation, not `PROACTIVE_ENABLED`. New instances start with `agent_instances.proactivity_enabled=0`, and platform-initiated Telegram sends remain blocked by `TELEGRAM_NON_REPLY_ENABLED=false`. To stop outbox polling as well, keep `agent_instances.proactivity_enabled=0` (disable it per instance in `/admin/instances`) in addition to setting `PROACTIVE_ENABLED=false`.
- For Telegram-based admin setups, prefer setting `ADMIN_PLATFORM_ID` to the numeric Telegram id and leaving `ADMIN_USER_ID` empty so it is derived as `sha256(ADMIN_PLATFORM_ID)[:16]`. Set `ADMIN_USER_ID` directly only when migrating an existing installation with history under a known id.
- `ISM_PROMPT_CONTEXT_ENABLED` is a feature flag for canary activation of the Integrative Self Model in the prompt; it defaults to `false`. `ISM_PROMPT_CONTEXT_ADMIN_ONLY=true` limits activation to the admin.
- `INSTANCE_TIMEZONE` is used for instance configuration and diagnostics, but `consciousness_loop.py` currently hardcodes `America/Sao_Paulo` for phase windows.

### Semantic Memory With Qdrant

SQLite and Qdrant serve different roles:

- **SQLite** is the operational source of truth: conversations, instances, Relations, dreams, rumination, identity, will, outbox, loop state, admin users, and structured records.
- **Qdrant** (via `mem0`) is the semantic memory backend, storing vectorized memories for meaning-based retrieval.

Semantic memory is controlled by `SEMANTIC_MEMORY_ENABLED` (`instance_config.py`, default `true`). Setting `SEMANTIC_MEMORY_ENABLED=false` runs the application with SQLite and textual fallback only, without deleting code or Qdrant data.

Legacy ChromaDB has been removed from the runtime (`ENABLE_LEGACY_CHROMA = False` in `core/config.py`, `self.chroma_enabled = False` in `core/database.py`). Setting `ENABLE_LEGACY_CHROMA=true` in the environment has no effect.

Current multi-instance limitation: `_default_collection_name()` in `mem0_memory_adapter.py` selects `QDRANT_COLLECTION_NAME` **once per process** (falling back to `jung_memories_<agent_instance>` derived from the process's `AGENT_INSTANCE` slug), **not** per registered `agent_instances` row. Configuring `QDRANT_COLLECTION_NAME` does **not** automatically create separate Qdrant collections for multiple instances hosted inside the same process (synthetic example):

```bash
QDRANT_COLLECTION_NAME=jung_memories_example_instance
```

How scoping currently works when Qdrant is enabled (`mem0_memory_adapter.py`):

- **Separate collections require separate processes:** to isolate unrelated instances into distinct Qdrant collections, deploy separate processes/services with distinct `AGENT_INSTANCE` and `QDRANT_COLLECTION_NAME` values.
- **Logical scoping within a single process's collection:** when a Relation resolver is attached, `_memory_user_id()` (`mem0_memory_adapter.py`) stores and queries `mem0`/Qdrant records under `relation_namespace(relation_id)` (`relation:<relation_id>`). Internally it raises `ValueError` on missing scope for non-admin users (`relation_scope_required_for_semantic_memory`), mismatched participants (`relation_participant_mismatch`), or resolver failure (`relation_scope_resolution_failed`). Not every missing Relation fails, however: without a resolver it uses `str(user_id)` (or `relation:<relation_id>` if provided), and for `ADMIN_USER_ID` with no resolved Relation it falls back to bare `str(user_id)`. Moreover, methods such as `get_context()`, `add_exchange()`, `get_all_facts()`, and `get_all_memories()` catch exceptions, log a warning, and return empty fallbacks (`""`, `None`, or `[]`), so scope errors are not guaranteed to surface visibly to the caller.
- **Legacy admin namespace exceptions (`_legacy_admin_namespace`):** the additional read against the historical bare `ADMIN_USER_ID` key is limited to `user_id == ADMIN_USER_ID`, `AGENT_INSTANCE == "jung_v1"`, active collection `jung_memories_jung_v1`, a resolved Relation matching `scoped_user_id`, and (for non-deletion checks) a truthy `_relation_eligibility_checker` result. Separately, `get_all_memories()` skips that additional historical lookup whenever an explicit `relation_id` is passed, returning only `relation:<relation_id>`.
- **Local `mem0` history cache (separate from Qdrant):** by default `mem0` keeps its shared default history database (`history.db`). Opting in via `MEM0_HISTORY_DB_PER_INSTANCE=true` selects a stamped per-instance file (`mem0_history.<percent-encoded-instance>.db`) with creation-origin attestation (`cache_origin_evidence`), subject to these limits (`mem0_memory_adapter.py`):
  - `MEM0_HISTORY_DB_PATH` takes precedence over the stamped per-instance path (and is treated as an operator-managed shared file without per-instance origin attestation or inventory attribution).
  - Pre-existing files are never retroactively attested; if an existing file lacks this instance's creation marker, attestation is skipped and inventory counts are not attributed (`cache_origin_unverifiable`).
  - If the instance name does not produce a verifiable stamped path, the runtime falls back to `mem0`'s default shared history database (`history.db`).

Do not assume a single multi-instance process auto-provisions per-instance Qdrant collections. See [`docs/QDRANT_SEMANTIC_MEMORY.md`](docs/QDRANT_SEMANTIC_MEMORY.md) for setup details (note that that document still contains historical ChromaDB fallback text superseded by the runtime behavior above).

### Local Run

Install dependencies:

```bash
pip install -r requirements.txt
```

Start the service:

```bash
python main.py
```

By default, the web server listens on `PORT` or `8000` and serves FastAPI (`/`, `/health`, `/mcp`, `/admin`). If `TELEGRAM_BOT_TOKEN` is set, it also starts the Telegram bot and the background schedulers.

Create a master admin account if your SQLite database does not already have one. Pass the same absolute `SQLITE_DB_PATH` used by the running service (relative paths are resolved inside `DATA_DIR` by `core/config.py` and can point to a different database file) and omit `--master-password` so `setup_instance.py` prompts interactively without exposing the password on the command line:

```bash
SQLITE_DB_PATH=/absolute/path/to/jung_hybrid.db python setup_instance.py \
  --master-email admin@example.com \
  --master-name "Instance Admin"
```

Then open `http://localhost:8000/admin/login`.

### Instance Setup and Healthcheck

After logging into the dashboard:

- Open `/admin/instance/setup` to inspect the default installation wiring: web admin user, `ADMIN_PLATFORM_ID` / `TELEGRAM_ADMIN_IDS` (when `ADMIN_PLATFORM=telegram`), derived `ADMIN_USER_ID`, central admin user row (with safe repair button if missing), loop state row, and the global `PROACTIVE_ENABLED` flag. (Note: this page checks the global `PROACTIVE_ENABLED` env var, not the per-instance `proactivity_enabled` column.)
- Open `/admin/instances` to register instances and toggle `status`, `proactivity_enabled`, and `consciousness_loop_enabled`.
- Open `/admin/instances/<instance_id>/cycle` (requires `master`, or `org_admin` matching the instance's `org_id`) to confirm the instance's own daily cycle is active and progressing before treating the instance as delivered.
- Open `/admin/relations` to manage Relations and issue or revoke MCP Bearer transport credentials.

You can also run the CLI healthcheck against the same absolute `SQLITE_DB_PATH` used by the running service (avoid relative `--db-path` values, which `core/config.py` resolves inside `DATA_DIR`):

```bash
SQLITE_DB_PATH=/absolute/path/to/jung_hybrid.db python instance_healthcheck.py
SQLITE_DB_PATH=/absolute/path/to/jung_hybrid.db python instance_healthcheck.py --json
```

### Railway Deploy

The repository includes a `Dockerfile`, `Procfile`, and `railway.toml`.

1. Create a Railway project from this repository.
2. Add a persistent volume and point `SQLITE_DB_PATH` to that volume (for example `/data/jung_hybrid.db`).
3. If using semantic memory (`SEMANTIC_MEMORY_ENABLED=true`), configure a Qdrant cluster and set `QDRANT_URL`, `QDRANT_API_KEY`, and `QDRANT_COLLECTION_NAME` (one collection per process; use separate services if you need separate collections per instance); otherwise set `SEMANTIC_MEMORY_ENABLED=false`.
4. Keep `ENABLE_LEGACY_CHROMA=false` and `TELEGRAM_NON_REPLY_ENABLED=false` (unless you intentionally opt into non-reply Telegram sends).
5. Set the remaining environment variables described above.
6. Deploy the service.
7. Create the master admin account if needed with `python setup_instance.py --master-email admin@example.com`.
8. Run `python instance_healthcheck.py`.
9. Verify `/admin/instance/setup`, configure instances in `/admin/instances` (enable `consciousness_loop_enabled` for every client-facing instance), confirm `/admin/instances/<instance_id>/cycle`, and issue MCP credentials in `/admin/relations`.

### Security Notes

- Keep `TELEGRAM_BOT_TOKEN`, LLM provider keys, `QDRANT_API_KEY`, and MCP Bearer transport credentials out of git and logs.
- Bind each MCP client to its own Relation-scoped Bearer credential, and revoke compromised or unused credentials in `/admin/relations`.
- Keep `TELEGRAM_NON_REPLY_ENABLED=false` unless you explicitly intend to allow platform-initiated Telegram messages.
- Keep `proactivity_enabled` set to `0` on each instance in `/admin/instances` until you intentionally activate outbox polling for that instance.
- Keep `ENABLE_UNSAFE_ADMIN_ENDPOINTS=false` in production unless performing short, controlled maintenance.
- When using Telegram, restrict access with `TELEGRAM_ADMIN_IDS`.
- Treat the SQLite database, Qdrant collections, and any historical ChromaDB directory left over from older installations as sensitive memory stores.
- Maintain backups before running migrations or repair scripts.

## Repository layout

- `admin_web/`: FastAPI admin interface, dashboards, auth, routes (including `interiority_mcp_routes.py`, `agent_instances_routes.py`, `relations_routes.py`), and templates
- `core/`: configuration, database mixins (`core/db/`), and core engine modules
- `engines/`: interiority middleware, MCP adapter/server, instance schedulers, and host adapters (`engines/adapters/`)
- `work/`: work briefs, autonomy, delivery, and extraction retry modules
- `migrations/`: SQL migrations applied on startup
- `docs/`: architecture notes, master document, MCP integration guides, deployment notes, and research reports
- `scripts/`: operational, migration, erasure, and diagnostic utilities (`scripts/diagnostics/`, `scripts/operations/`)
- `tests/`: automated pytest suite (root `test_*.py` files are legacy scripts)
- `site/`: static marketing assets
- `archive/`: historical versions, backups, and retired code kept out of the active runtime path
- `main.py`, `telegram_bot.py`, `consciousness_loop.py`, `jung_core.py`, `*_engine.py`: active runtime entrypoints and orchestration

## Technologies

- **Language:** Python 3.11+
- **Web:** FastAPI, Jinja2, HTMX
- **Middleware integration:** JSON-RPC 2.0 MCP server (`POST /mcp` HTTP and `stdio`)
- **Database:** SQLite
- **Semantic memory:** `mem0` with Qdrant (toggleable via `SEMANTIC_MEMORY_ENABLED`)
- **Bot (optional):** `python-telegram-bot`
- **LLMs:** OpenRouter integration with direct-provider fallbacks
- **Scheduling:** asynchronous recurring jobs with durable per-instance scheduler leases

## Open source

This project is open source because its central question is architectural, not only product-oriented.

If you want to inspect how Inwart approaches persistent interiority middleware alongside the original JungAgent application (memory, rumination, dreams, world context, and will), this repository is the place to start.

## Contact

**Lucas Pedro**  
Brazil  
[contato@lucaspedro.com.br](mailto:contato@lucaspedro.com.br)  
[LinkedIn](https://www.linkedin.com/in/lucas-pedro-37graus/)
