# Inwart

Inwart (previously known publicly as JungAgent) is a research and development initiative focused on digital interiority.

Website: [inwart.org](https://inwart.org/)

This repository retains its historical GitHub name (`lucasartel/JungAgent`). Our current focus is developing an independent interiority middleware for persistent AI agents that connects to agent harnesses (the systems that coordinate models, tools, and conversations). The existing codebase also houses the original research implementation, referred to in the technical and installation sections below as **the JungAgent application** (including its eight-phase daily loop and will module).

The project explores a concrete architectural question:

> What happens when a persistent AI system is structured not only to answer prompts, but to preserve, revisit, and revise unresolved questions and state across encounters?

## Important note on terminology

Terms used in this repository such as **dream**, **rumination**, **will**, and **world consciousness** name computational models and symbolic data-processing pipelines. They do not claim consciousness, feelings, subjective experience, or human-like awareness.

## What Inwart is building

Most LLM applications are organized around stateless prompt-response turns.

Inwart is being developed as a separate interiority layer for persistent agents:

- **The host harness** retains its general memory, conversations, files, tools, channels, and action permissions.
- **The interiority layer** stores scoped experiences, open questions, reflective identity records, elaborations, and source anchors across encounters.
- **Explicit exchange** connects the host and the middleware through a bounded contract (using MCP as an integration adapter; automatic hooks depend on the host).
- **Bounded initiative** keeps proactivity separate from memory exchange. Producing a proposal does not grant permission to send messages or execute external actions.

Its theoretical influences include:

- Carl Jung, for concepts around psyche structure, symbolic material, and individuation
- Mikhail Bakhtin, for dialogism, polyphony, and the non-neutrality of language

## Current status

Capabilities are treated as available only when supported by code and evidence in this repository:

- **Implemented in this repository (the JungAgent application and local middleware core):** single-admin Telegram bot and FastAPI admin dashboard, SQLite operational persistence, semantic memory adapter via `mem0` with Qdrant, computational modules for rumination, dream generation, identity tracking, world context, will dynamics, and an eight-phase daily loop, plus the local MCP adapter and HTTP routes under `engines/interiority_mcp_adapter.py`, `engines/interiority_mcp_server.py`, and `admin_web/routes/interiority_mcp_routes.py` (contract documented in [`docs/M3_ADAPTADOR_MCP_OPENBOT.md`](docs/M3_ADAPTADOR_MCP_OPENBOT.md)).
- **In progress:** first end-to-end integration of the interiority middleware with OpenBot and completion of verification gates documented in [`docs/DOCUMENTO_MESTRE_EMULACAO_COGNITIVA_V2.md`](docs/DOCUMENTO_MESTRE_EMULACAO_COGNITIVA_V2.md).
- **Future directions (not yet implemented or validated):** portability across multiple agent harnesses, longitudinal behavioral evaluation, long-lived digital companions, robotic pets, autonomous NPCs in virtual worlds, and epistemic research partners.

## Core architecture (the JungAgent application)

The middleware direction draws on the subsystems originally built and studied in the JungAgent application:

### Persistent memory

Conversation traces are persisted beyond a single turn.

The application stores:

- user facts
- recurring patterns
- milestones
- relational signals
- agent identity structures

This gives future turns structured continuity rather than relying only on short conversation windows.

### Rumination

The JungAgent application revisits fragments from stored interactions and processes them into tensions and insights.

It is implemented as a structured subsystem with:

- fragments
- tensions
- insights
- bridge logic connecting rumination outputs to identity records

### Dream engine

The dream module processes recent stored material through symbolic prompts to generate narratives and, when image generation is explicitly enabled, images.

### Identity

The application maintains a persistent identity layer rather than relying only on a static system prompt.

Its stored identity structures cover:

- core identity
- contradictions
- possible selves
- relational identity
- current mind state

These records are updated programmatically from interactions and scheduled internal processing.

### World consciousness

A world-context module ingests external context and present-day themes rather than relying only on frozen model weights.

This supplies:

- temporal context
- external tensions
- continuity of tracked world themes
- seeds for work, hobby, and symbolic modules

### Will dynamics

The will module tracks internal weighting across three computational drives:

- **Knowing**: weighting toward interpreting, distinguishing, and conceptualizing information
- **Relating**: weighting toward maintaining contact and continuity in dialogue
- **Expressing**: weighting toward producing structured language, symbol, or form

These weights are updated from memory, identity, dream, rumination, and world-context signals.

Memory supports continuity. Rumination structures unresolved material. Will tracks directional weighting.

### Visual map

The admin area includes visual inspection views showing how fragments, tensions, and insights cluster over time.

## The daily loop

The JungAgent application organizes its internal scheduling as an eight-phase daily cycle (`consciousness_loop.py`):

1. Dream
2. Identity
3. Rumination (I)
4. World Consciousness
5. Work/Action
6. Hobby/Art
7. Rumination (II)
8. Will

Each phase schedules a specific computational step in the original application. Availability of any phase inside a specific middleware integration must be verified against that integration's own evidence.

## Wellness position

The JungAgent application is scoped for reflective dialogue and self-knowledge, not for clinical diagnosis or therapeutic substitution.

Design commitments include:

- reflective support rather than clinical authority
- crisis redirection instead of replacing human care
- deletion pathways
- pseudonymized persistence
- LGPD-aware governance

## Interfaces

The repository currently includes:

- a Telegram interface for direct interaction with the JungAgent application
- an admin web interface built in FastAPI
- a public landing page presenting Inwart
- an MCP adapter interface (`stdio` JSON-RPC and HTTP routes) for the interiority middleware under development

The admin area exposes modules of the JungAgent application such as:

- identity
- rumination
- dreams
- world consciousness
- will
- art / hobby
- visual map

## Installation

The JungAgent application is currently best installed as a **single-admin agent instance**:

- one deployed service
- one Telegram bot
- one central admin user
- one persistent memory database
- one admin dashboard for inspecting the agent's internal state

The older multi-tenant / organization surfaces still exist as legacy infrastructure, but they are not the recommended path for new installations.

### Requirements

- Python 3.11+
- a Telegram bot token from BotFather
- at least one LLM provider key
- persistent storage for SQLite
- a Qdrant Cloud cluster or reachable Qdrant endpoint for semantic memory
- a master admin account for the web dashboard

### Environment

Copy the example environment file and fill in your local values:

```bash
cp .env.example .env
```

The most important variables are:

```bash
INSTANCE_NAME=JungAgent
AGENT_INSTANCE=jung_v1
INSTANCE_TIMEZONE=America/Sao_Paulo

TELEGRAM_BOT_TOKEN=your-telegram-bot-token
TELEGRAM_ADMIN_IDS=123456789

ADMIN_PLATFORM=telegram
ADMIN_PLATFORM_ID=123456789
ADMIN_USER_ID=

OPENROUTER_API_KEY=your-openrouter-key
OPENAI_API_KEY=optional-openai-key
CONVERSATION_MODEL=google/gemini-2.5-flash-lite
INTERNAL_MODEL=google/gemini-2.5-flash-lite
DREAM_TEXT_FALLBACK_MODEL=openai/gpt-4o-mini
IMAGE_GENERATION_ENABLED=false
DREAM_IMAGE_PROVIDER=openrouter_nano_banana
DREAM_IMAGE_MODEL=google/gemini-3.1-flash-image-preview
HOBBY_ART_IMAGE_PROVIDER=openrouter_nano_banana
HOBBY_ART_IMAGE_MODEL=google/gemini-3.1-flash-image-preview

QDRANT_URL=https://your-cluster.qdrant.io
QDRANT_API_KEY=your-qdrant-api-key
QDRANT_COLLECTION_NAME=jung_memories_jung_v1
MEM0_LLM_MODEL=openai/gpt-4o-mini
MEM0_LLM_BASE_URL=https://openrouter.ai/api/v1
OPENAI_EMBEDDING_MODEL=openai/text-embedding-3-small
OPENAI_EMBEDDING_BASE_URL=https://openrouter.ai/api/v1
ENABLE_LEGACY_CHROMA=false

PROACTIVE_ENABLED=true
ACTIVE_CONSCIOUSNESS_ENABLED=true
ISM_PROMPT_CONTEXT_ENABLED=false
ISM_PROMPT_CONTEXT_ADMIN_ONLY=true
ENABLE_UNSAFE_ADMIN_ENDPOINTS=false
```

Note: `INSTANCE_NAME=JungAgent` is kept intentionally as the technical default because existing setup code (`instance_config.py` and `instance_setup.py`) checks the literal `"JungAgent"`.

For new Telegram-only installations, prefer setting `ADMIN_PLATFORM_ID` to the numeric Telegram id of the instance admin and leaving `ADMIN_USER_ID` empty. The JungAgent application will derive the internal admin memory id as `sha256(ADMIN_PLATFORM_ID)[:16]`.

Set `ADMIN_USER_ID` directly only when migrating an existing installation that already has memory under a known user id.

`ISM_PROMPT_CONTEXT_ENABLED` is an IV.2 feature flag for future canary activation of the Integrative Self Model in the prompt. Keep it disabled until the local regression runner passes with `--variant ism_preview` and the production ISM preview probe is healthy. `ISM_PROMPT_CONTEXT_ADMIN_ONLY=true` keeps the first activation limited to the admin.

### Semantic Memory With Qdrant

The JungAgent application uses SQLite and Qdrant for different kinds of persistence.

SQLite is the operational source of truth: conversations, dreams, rumination, identity, will, loop state, admin users, and structured records.

Qdrant is the recommended production backend for semantic memory through `mem0`. It stores vectorized memories that can be searched by meaning and used as long-term continuity during conversation.

Legacy ChromaDB has been removed from the runtime and remains disabled (`ENABLE_LEGACY_CHROMA = False` in `core/config.py` and `self.chroma_enabled = False` in `core/database.py`). Setting `ENABLE_LEGACY_CHROMA=true` in the environment does not enable it; when `mem0`/Qdrant is unavailable, the JungAgent application operates with SQLite and textual fallback.

Use one Qdrant collection per instance:

```bash
QDRANT_COLLECTION_NAME=jung_memories_<agent_instance>
```

For example:

```bash
QDRANT_COLLECTION_NAME=jung_memories_jung_v1
```

Do not share a Qdrant collection between unrelated instances, because semantic memories can mix across agents. See [`docs/QDRANT_SEMANTIC_MEMORY.md`](docs/QDRANT_SEMANTIC_MEMORY.md) for the full setup and security notes.

### Local Run

Install dependencies:

```bash
pip install -r requirements.txt
```

Start the app:

```bash
python main.py
```

The service runs the FastAPI admin interface and the Telegram bot from the same process. By default, the web server listens on `PORT` or `8000`.

After the first boot, make sure the SQLite database exists and create a master admin account if your database does not already have one:

```bash
python setup_instance.py \
  --db-path ./data/jung_hybrid.db \
  --master-email admin@example.com \
  --master-password "change-this-password" \
  --master-name "Instance Admin"
```

Then open:

```text
http://localhost:8000/admin/login
```

### Instance Setup

After logging into the dashboard, open:

```text
/admin/instance/setup
```

This page checks whether the installation is coherently wired:

- the web admin exists
- the Telegram admin id is configured
- the Telegram admin is in the allowlist
- the derived `ADMIN_USER_ID` matches the Telegram identity
- the central admin user row exists in the JungAgent application memory database
- proactive messaging is enabled or intentionally disabled

If the central admin user row is missing, use the safe repair button on that page. It creates or aligns only the admin user row and does not replace conversation history, memories, dreams, rumination, identity, or will state.

You can also run the post-deploy CLI healthcheck:

```bash
python instance_healthcheck.py
```

For machine-readable output:

```bash
python instance_healthcheck.py --json
```

Use `--db-path` when checking a database outside the configured environment.

### Railway Deploy

The repository includes a `Dockerfile`, `Procfile`, and `railway.toml`.

For Railway:

1. Create a new Railway project from this repository.
2. Add a persistent volume and point `SQLITE_DB_PATH` to that volume, for example `/data/jung_hybrid.db`.
3. Create or reuse a Qdrant Cloud cluster for semantic memory.
4. Set `QDRANT_URL`, `QDRANT_API_KEY`, and `QDRANT_COLLECTION_NAME`.
5. Keep `ENABLE_LEGACY_CHROMA=false` (legacy ChromaDB is removed from the runtime and setting this variable to `true` has no effect).
6. Add the same environment variables described above.
7. Deploy the service.
8. Create the master admin user if needed with `python setup_instance.py --master-email admin@example.com`.
9. Run `python instance_healthcheck.py`.
10. Open `/admin/instance/setup` and verify the installation.

### Security Notes

- Keep `TELEGRAM_BOT_TOKEN` and LLM provider keys out of git.
- Keep `QDRANT_API_KEY` out of git and treat Qdrant collections as sensitive semantic memory stores.
- Keep `ENABLE_UNSAFE_ADMIN_ENDPOINTS=false` in production unless you are doing a short, controlled maintenance operation.
- Use `TELEGRAM_ADMIN_IDS` to prevent non-admin Telegram users from interacting with the private instance.
- Treat the SQLite database, Qdrant collection, and any historical ChromaDB directory left over from older installations as sensitive memory stores.
- Keep a persistent backup strategy before running migrations or manual repair scripts.

## Repository layout

The repository root is intentionally kept focused on runtime code and deployment entrypoints.

- `admin_web/`: FastAPI admin interface, dashboards, auth, routes (including MCP routes), and templates
- `core/`: configuration, database helpers, and core engine modules
- `engines/`: interiority middleware, MCP adapter/server, and lifecycle modules
- `docs/`: architecture notes, master document, middleware contracts, deployment guides, and diagnostic references
- `scripts/diagnostics/`: offline inspection helpers for memory, rumination, MCP scope probes, and Railway exports
- `scripts/operations/`: operational utilities such as exports and admin setup helpers
- `archive/`: old versions, backups, and historical material kept out of the active runtime path
- `main.py`, `telegram_bot.py`, `jung_core.py`, `*_engine.py`: active runtime and orchestration

## Technologies

- **Language:** Python
- **Web:** FastAPI
- **Bot:** python-telegram-bot
- **Database:** SQLite
- **Semantic memory:** `mem0` with Qdrant as the recommended production vector store
- **LLMs:** conversation and embedding provider integrations through OpenRouter, with direct-provider fallbacks
- **Scheduling:** asynchronous recurring jobs and internal loop orchestration
- **Middleware integration:** JSON-RPC 2.0 MCP adapter (`stdio` and HTTP routes)

## Open source

This project is open source because its central question is architectural, not only product-oriented.

If you want to inspect how Inwart approaches persistent interiority middleware alongside the original JungAgent application (memory, rumination, dreams, world context, and will), this repository is the place to start.

## Contact

**Lucas Pedro**  
Brazil  
[contato@lucaspedro.com.br](mailto:contato@lucaspedro.com.br)  
[LinkedIn](https://www.linkedin.com/in/lucas-pedro-37graus/)
