"""
mem0_memory_adapter.py - Adaptador de Memória via mem0

Substitui:
- build_rich_context()       → get_context()
- flush_if_needed()          → não necessário (sem limite de janela)
- llm_fact_extractor.py      → mem0 extrai fatos automaticamente
- correction_detector.py     → mem0 deduplica automaticamente
- ChromaDB + BM25             → mem0.search() via Qdrant Cloud

O que permanece inalterado:
- jung_rumination.py
- agent_identity_consolidation_job.py
- fragment_detector.py / irt_engine.py
- SQLite (fonte de verdade para jobs internos)

Configuração via variáveis de ambiente:
    QDRANT_URL               → URL do cluster Qdrant Cloud (ex: https://xyz.qdrant.io)
    QDRANT_API_KEY           → Chave do Qdrant Cloud
    OPENROUTER_API_KEY      → Preferido para embeddings via OpenRouter
    OPENAI_API_KEY           → Fallback para embeddings 1536d
    OPENROUTER_API_KEY       → Para extração de fatos via LLM (já existe)
    MEM0_LLM_MODEL           → Modelo para extração (default: openai/gpt-4o-mini)
    OPENAI_EMBEDDING_MODEL   → Modelo de embedding (default: text-embedding-3-small)
    OPENAI_EMBEDDING_BASE_URL → Base URL opcional para embeddings
    OPENAI_EMBEDDING_API_KEY  → Chave opcional especifica para embeddings
"""

import os
import inspect
import logging
import math
import sqlite3
import stat
import urllib.parse
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# Limite explicito de leitura do namespace. O padrao do ``get_all`` e 20 — com
# ele um namespace cheio truncaria a contagem. 1000 acompanha o proprio lote de
# ``delete_all`` do mem0; ao bater no teto o estado marca ``truncated``.
_NAMESPACE_LIMIT = 1000


class NamespaceReadUnsupported(RuntimeError):
    """A API instalada nao consegue provar a ausencia de vetores.

    Nao e erro de rede: e incompatibilidade de capacidade (falta escopo,
    limite ou opt-in de expiradas). Vira ``unknown`` no relatorio, nunca
    limpo.
    """


def _namespace_rows(results: Any) -> List[Dict[str, Any]]:
    """Entradas cruas de ``get_all``, SEM filtrar payload.

    Um registro sem campo ``memory`` continua sendo registro: contagem que
    descarta payload conta menos do que existe. Aceita as chaves provadas nas
    versoes publicadas — ``results`` (>=0.1.23) e ``memories`` (0.1.x
    antigo) — e lista pura (api_version antiga). Formato nao reconhecido
    LEVANTA: resposta inesperada nao pode virar lista vazia, que e como uma
    falha viraria ``count=0`` e ``clean=True``.
    """
    if isinstance(results, dict):
        if "results" in results:
            rows = results["results"]
        elif "memories" in results:
            rows = results["memories"]
        else:
            raise ValueError("mem0_response_without_known_key")
    elif isinstance(results, (list, tuple)):
        rows = results
    else:
        raise ValueError("mem0_response_unexpected_type")
    if not isinstance(rows, (list, tuple)):
        raise ValueError("mem0_entries_not_a_list")
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("mem0_entry_not_an_object")
    return list(rows)


def _namespace_query(namespace: str, get_all: Any) -> Dict[str, Any]:
    """Kwargs de ``get_all`` escolhidos POR PARAMETRO, nao por palheta.

    A assinatura varia muito entre as versoes permitidas por
    ``mem0ai>=0.1.0`` (levantdado na propria PyPI): 0.1.0 tem
    ``user_id``/``limit`` sem ``filters``; 0.1.104..1.0.4 tem ``filters``
    JUNTO COM ``user_id``/``limit`` e sem ``top_k``/``show_expired`` (probar
    so ``filters`` e passar ``top_k`` quebraria com TypeError); 2.0.2 tem
    ``top_k`` sem ``show_expired``; 2.0.15+ tem os tres. Entao cada
    capacidade e conferida separadamente e so entao e usada.

    Sem ``show_expired`` nao ha como provar que expiradas estao incluidas:
    levanta ``NamespaceReadUnsupported`` para o chamador reportar
    ``unknown`` em vez de limpo.
    """
    try:
        parameters = inspect.signature(get_all).parameters
    except (TypeError, ValueError) as exc:
        raise NamespaceReadUnsupported("signature_unavailable") from exc

    if "filters" in parameters:
        kwargs: Dict[str, Any] = {"filters": {"user_id": namespace}}
    elif "user_id" in parameters:
        kwargs = {"user_id": namespace}
    else:
        raise NamespaceReadUnsupported("no_scope_parameter")

    if "top_k" in parameters:
        kwargs["top_k"] = _NAMESPACE_LIMIT
    elif "limit" in parameters:
        kwargs["limit"] = _NAMESPACE_LIMIT
    else:
        raise NamespaceReadUnsupported("no_limit_parameter")

    if "show_expired" not in parameters:
        raise NamespaceReadUnsupported("expired_unverifiable")
    kwargs["show_expired"] = True
    return kwargs


def relation_namespace(relation_id) -> str:
    """Namespace Qdrant de uma Relation: ``relation:<relation_id>``.

    Unica fonte da convencao — ``_memory_user_id`` monta a mesma chave e o
    expurgo (``core/db/erase_vectors.py``) apaga por ela sem passar pelo
    resolvedor, que resolveria para a Relation do participante e nao para a
    Relation pedida.
    """
    return f"relation:{relation_id}"


def _instance_slug() -> str:
    """Segmento seguro da instancia para nomes de arquivo/colecao.

    Mesma regra de ``world_consciousness`` (``world_state_cache.<slug>``), para
    que os artefatos derivados por instancia sigam UM so vocabulario.
    """
    try:
        from instance_config import AGENT_INSTANCE
    except Exception:
        AGENT_INSTANCE = "jung_v1"

    safe_instance = "".join(
        char if char.isalnum() or char in ("_", "-") else "_"
        for char in str(AGENT_INSTANCE).strip()
    ).strip("_")
    return safe_instance or "jung_v1"


def _default_collection_name() -> str:
    configured = os.getenv("QDRANT_COLLECTION_NAME")
    if configured:
        return configured.strip()
    return f"jung_memories_{_instance_slug()}"


def _cache_dir() -> str:
    """Diretorio dos caches derivados por instancia (mesma cadeia do mundo)."""
    volume_dir = os.getenv("RAILWAY_VOLUME_MOUNT_PATH")
    if volume_dir:
        return volume_dir
    if os.path.exists("/data"):
        return "/data"
    return "./data"


# Familia do cache de historico do mem0: ``mem0_history.<carimbo>.db``.
_HISTORY_CACHE_PREFIX = "mem0_history."
_HISTORY_CACHE_SUFFIX = ".db"
# Limite conservador de componente de caminho em bytes (Linux/ext4: 255).
_FILENAME_MAX_BYTES = 255
# Marcador de CRIACAO do cache de historico: tabela gravada DENTRO do proprio
# arquivo pela instancia dona, no momento em que o runtime opt-in cria o
# arquivo. ``history``/``messages`` sao do mem0; esta tabela e do corte e
# carimba a ORIGEM do arquivo (quem o criou). Sem ela, o conteudo do arquivo
# nao tem dono verificavel — uma copia do cache de outra instancia tem o
# mesmo formato, o mesmo nome possivel e nenhum rastro de quem a fez.
# A gravacao e feita pelo MESMO descritor que criou o arquivo
# (``_write_history_cache_marker``): entre a criacao e a gravacao nao ha
# reabertura do caminho — uma troca do arquivo nesse intervalo nunca joga o
# marcador dentro de um cache alheio.
_HISTORY_CACHE_MARKER_TABLE = "cache_origin_evidence"


def history_cache_stamp(instance: Any) -> Optional[str]:
    """Carimbo LOSSLESS da instancia para o nome do arquivo de cache.

    Percent-encoding (``urllib.parse.quote``) e INJETIVO: nomes distintos
    produzem arquivos distintos — a normalizacao do ``_instance_slug`` colidia
    (``a/b`` e ``a_b`` viravam o mesmo arquivo) e atribuia linhas de uma
    instancia a outra. O carimbo decodifica de volta ao nome exato, entao o
    vinculo arquivo<->instancia e verificavel por round-trip.

    ``None`` quando o nome nao produz arquivo verificavel (vazio apos o corte
    de espacos, ou acima do limite de bytes do filesystem): sem carimbo
    verificavel nao ha atribuicao possivel.
    """
    text = str(instance or "").strip()
    if not text:
        return None
    stamp = urllib.parse.quote(text, safe="")
    filename = f"{_HISTORY_CACHE_PREFIX}{stamp}{_HISTORY_CACHE_SUFFIX}"
    if len(filename.encode("utf-8")) > _FILENAME_MAX_BYTES:
        return None
    return stamp


def history_cache_filename(instance: Any) -> Optional[str]:
    """Nome do arquivo de cache carimbado da instancia (``None`` sem carimbo)."""
    stamp = history_cache_stamp(instance)
    if stamp is None:
        return None
    return f"{_HISTORY_CACHE_PREFIX}{stamp}{_HISTORY_CACHE_SUFFIX}"


def history_cache_path_for(instance: Any) -> Optional[str]:
    """Caminho do cache de historico CARIMBADO da instancia (sem override).

    Um arquivo por instancia, no mesmo diretorio dos caches de mundo
    (``RAILWAY_VOLUME_MOUNT_PATH``/``/data``/``./data``). ``None`` quando o
    nome da instancia nao produz carimbo verificavel.
    """
    name = history_cache_filename(instance)
    if name is None:
        return None
    return os.path.join(_cache_dir(), name)


def history_cache_instance_of(path: Any) -> Optional[str]:
    """Instancia carimbada no nome do arquivo — ``None`` se nao e provavel.

    So devolve a instancia quando o nome do arquivo e EXATAMENTE o carimbo
    dela (round-trip verificado: o nome decodificado reproduz o mesmo
    carimbo). Qualquer outro nome nao prova dono e nunca rende atribuicao.
    """
    base = os.path.basename(str(path or ""))
    if not (
        base.startswith(_HISTORY_CACHE_PREFIX)
        and base.endswith(_HISTORY_CACHE_SUFFIX)
        and len(base) > len(_HISTORY_CACHE_PREFIX) + len(_HISTORY_CACHE_SUFFIX)
    ):
        return None
    raw = base[len(_HISTORY_CACHE_PREFIX) : -len(_HISTORY_CACHE_SUFFIX)]
    try:
        instance = urllib.parse.unquote(raw, errors="strict")
    except Exception:
        return None
    if not instance or history_cache_stamp(instance) != raw:
        return None
    return instance


def _marker_instance(instance: Any) -> str:
    """Nome de instancia usado no marcador de criacao (sem espacos laterais)."""
    return str(instance or "").strip()


def _open_history_cache_ro(path: Any) -> sqlite3.Connection:
    """Abre o cache de historico SOMENTE LEITURA (``mode=ro``), URI escapado.

    O carimbo lossless da instancia pode conter ``%`` (ex.: ``a%2Fb``) e o URI
    do SQLite decodificaria outro arquivo — o caminho vai ESCAPADO. Nunca cria
    arquivo: ``mode=ro`` falha em vez de criar.
    """
    uri = "file:" + urllib.parse.quote(str(path), safe="/") + "?mode=ro"
    return sqlite3.connect(uri, uri=True)


def history_cache_fd_link(fd: Any) -> Optional[str]:
    """Caminho que resolve para o MESMO arquivo do descritor ``fd``, se existir.

    ``/proc/self/fd/<fd>`` (ou ``/dev/fd/<fd>``) abre o MESMO arquivo do
    descritor — mesmo renomeado ou ja removido do caminho — e e o unico jeito
    de comprovar que leitura/gravacao e o arquivo criado. ``None`` quando o
    descritor nao e acessivel por nome: sem esse elo a prova e impossivel e
    quem chama RECUSA a atribuicao (fail-closed).
    """
    for candidate in (f"/proc/self/fd/{fd}", f"/dev/fd/{fd}"):
        if os.path.lexists(candidate):
            return candidate
    return None


def history_cache_evidence(conn: Any, instance: Any) -> bool:
    """O marcador de criacao DENTRO do arquivo declara exatamente ``instance``?

    ``True`` somente com UMA linha de ``cache_origin_evidence`` cuja instancia
    e a pedida. Tabela ausente, marcador ilegivel (arquivo que nao e o cache
    registrado), de OUTRA instancia ou duplicado respondem ``False``: sem
    evidencia de criacao, nada e atribuido. A leitura usa a conexao passada —
    quem chama e responsavel por garantir que a conexao e a do arquivo que
    esta sendo conferido (leitura pineada no inventario).
    """
    name = _marker_instance(instance)
    if not name:
        return False
    try:
        rows = conn.execute(
            f"SELECT instance FROM {_HISTORY_CACHE_MARKER_TABLE}"
        ).fetchall()
    except Exception:
        return False
    return len(rows) == 1 and str(rows[0][0]) == name


def _write_history_cache_marker(fd: int, name: str) -> bool:
    """Grava o marcador de criacao no MESMO arquivo criado, pelo descritor.

    A gravacao passa pelo PROPRIO descritor (``history_cache_fd_link``), nunca
    reabrindo o caminho: a substituicao do arquivo entre a criacao e a gravacao
    nao alcanca o marcador, que so pode cair no arquivo que esta funcao
    registra. O marcador e reconferido no proprio arquivo antes do retorno.
    Sem descritor acessivel por nome, criacao==gravacao e incomprovavel e a
    gravacao e recusada (fail-closed): sem prova, nada e atribuido.
    """
    fd_path = history_cache_fd_link(fd)
    if fd_path is None:
        return False
    uri = "file:" + urllib.parse.quote(fd_path, safe="/") + "?mode=rw"
    try:
        conn = sqlite3.connect(uri, uri=True)
        try:
            # Journal em memoria: o lado do descritor nao tem diretorio para o
            # arquivo "-journal" e esta e uma gravacao unica e pequena.
            conn.execute("PRAGMA journal_mode=MEMORY")
            conn.execute(
                f"CREATE TABLE IF NOT EXISTS {_HISTORY_CACHE_MARKER_TABLE} "
                "(instance TEXT PRIMARY KEY, created_at TEXT NOT NULL)"
            )
            conn.execute(
                f"INSERT OR REPLACE INTO {_HISTORY_CACHE_MARKER_TABLE} "
                "(instance, created_at) VALUES (?, ?)",
                (name, datetime.now(timezone.utc).isoformat()),
            )
            conn.commit()
            if not history_cache_evidence(conn, name):
                return False
        finally:
            conn.close()
    except Exception as exc:
        logger.warning(
            "mem0: falha ao registrar criacao do cache error_type=%s",
            type(exc).__name__,
        )
        return False
    return True


def history_cache_attest(path: Any, instance: Any) -> Dict[str, Any]:
    """Registra a CRIACAO do cache da instancia (evidencia de origem no arquivo).

    Chamado pelo runtime opt-in (``_build_mem0_config``) no momento em que o
    arquivo de cache e CRIADO. Um arquivo ja existente NUNCA e adotado — ele
    pode ser uma COPIA do cache de outra instancia (ou um renomeado) e adotar
    seria atribuir linhas alheias a esta instancia — e responde ``skipped``.
    Sem este registro o inventario nunca atribui contagens ao arquivo.

    Criacao e gravacao do marcador sao o MESMO arquivo: o marcador e gravado
    pelo PROPRIO descritor que criou o arquivo (``_write_history_cache_marker``),
    nunca reabrindo o caminho — a troca do arquivo entre a criacao e a gravacao
    nao joga o marcador dentro de um cache alheio. Ao final, o caminho ainda
    precisa nomear ESSE arquivo (mesmo inode, arquivo comum, um so nome) e a
    gravacao e conferida no proprio arquivo; sem essa prova a atribuicao e
    RECUSADA (``skipped``/``cache_origin_unverifiable``) e o inventario responde
    ``unknown`` sem contagens.

    Estados: ``attested`` (arquivo criado agora e registrado para a
    instancia), ``already_attested`` (o arquivo ja declara exatamente esta
    instancia) ou ``skipped`` com motivo estavel (nome sem vinculo
    verificavel, arquivo existente sem a declaracao desta instancia, criacao e
    gravacao nao comprovadamente o mesmo arquivo, falha de escrita). Limites
    declarados: quem pode reescrever o CONTEUDO do arquivo pode forjar o
    marcador — a prova e de que o arquivo e o mesmo criado pela instancia,
    nao de autoria de cada linha.
    """
    name = _marker_instance(instance)
    if not name or history_cache_instance_of(path) != name:
        return {"state": "skipped", "reason": "cache_path_binding_unverifiable"}
    try:
        fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        try:
            conn = _open_history_cache_ro(path)
        except Exception:
            return {"state": "skipped", "reason": "cache_origin_unverifiable"}
        try:
            if history_cache_evidence(conn, name):
                return {"state": "already_attested"}
        finally:
            conn.close()
        return {"state": "skipped", "reason": "cache_origin_unverifiable"}
    except Exception as exc:
        logger.warning(
            "mem0: falha ao criar cache de historico error_type=%s",
            type(exc).__name__,
        )
        return {"state": "skipped", "reason": "cache_origin_unverifiable"}
    try:
        created = os.fstat(fd)
        if not (
            stat.S_ISREG(created.st_mode)
            and created.st_nlink == 1
            and _write_history_cache_marker(fd, name)
        ):
            return {"state": "skipped", "reason": "cache_origin_unverifiable"}
        # A gravacao foi pelo descritor que criou o arquivo; falta provar que o
        # caminho ainda nomeia ESSE arquivo — trocado no intervalo, o caminho
        # guarda outro cache e a atribuicao e recusada.
        current = os.lstat(str(path))
        if not (
            stat.S_ISREG(current.st_mode)
            and current.st_nlink == 1
            and (current.st_dev, current.st_ino) == (created.st_dev, created.st_ino)
        ):
            return {"state": "skipped", "reason": "cache_origin_unverifiable"}
    except Exception as exc:
        logger.warning(
            "mem0: falha ao registrar criacao do cache error_type=%s",
            type(exc).__name__,
        )
        return {"state": "skipped", "reason": "cache_origin_unverifiable"}
    finally:
        os.close(fd)
    return {"state": "attested"}


def history_cache_origin(path: Any, instance: Any) -> Dict[str, Any]:
    """Prova de ORIGEM do arquivo de cache: criacao REGISTRADA pela instancia.

    O nome carimbado prova como o caminho foi construido e o ``lstat`` prova a
    IDENTIDADE de filesystem do nome (arquivo comum, sem link simbolico, com um
    unico nome) — nenhum dos dois prova quem escreveu o CONTEUDO: uma copia
    byte a byte do cache de outra instancia sob o nome desta passaria nas duas
    conferencias e atribuiria linhas alheias a ela. A prova de origem e o
    marcador de criacao gravado dentro do arquivo pela instancia dona, pelo
    MESMO descritor que o criou (``history_cache_attest``/
    ``history_cache_evidence``): so o arquivo que
    declara exatamente esta instancia e ``verified``.

    Copia do cache de outra instancia, arquivo renomeado, arquivo sem
    marcador, marcador ilegivel ou de outra instancia respondem
    ``unknown``/``cache_origin_unverifiable`` — sem prova, nada e atribuido.

    Limites declarados: quem pode reescrever o conteudo do arquivo pode forjar
    o marcador (a prova e de que o arquivo e o mesmo criado pela instancia,
    nao de autoria de cada linha) e um bind mount continua indistinguivel.
    Conferencia PONTUAL por caminho: a prova decisiva e reconferida na leitura
    pineada do inventario (``attributed_cache_state``), sobre o MESMO arquivo
    lido.
    """
    name = _marker_instance(instance)
    try:
        info = os.lstat(str(path))
    except FileNotFoundError:
        return {"state": "absent"}
    except Exception as exc:
        logger.warning(
            "mem0: prova de origem do cache indisponivel error_type=%s",
            type(exc).__name__,
        )
        return {"state": "unknown", "reason": "cache_origin_unverifiable"}
    # ``lstat`` nao segue o link: um symlink cai fora de ``S_ISREG`` ja aqui.
    if not (stat.S_ISREG(info.st_mode) and info.st_nlink == 1):
        return {"state": "unknown", "reason": "cache_origin_unverifiable"}
    try:
        conn = _open_history_cache_ro(path)
    except Exception as exc:
        logger.warning(
            "mem0: marcador de origem do cache ilegivel error_type=%s",
            type(exc).__name__,
        )
        return {"state": "unknown", "reason": "cache_origin_unverifiable"}
    try:
        if not history_cache_evidence(conn, name):
            return {"state": "unknown", "reason": "cache_origin_unverifiable"}
    finally:
        conn.close()
    return {"state": "verified"}


def history_cache_binding(instance: Any) -> Dict[str, Any]:
    """Vinculo verificavel arquivo<->instancia do cache de historico da instancia.

    ``{"state": "bound", "path": ..., "origin": "verified"|"absent"}`` apenas
    quando (a) o nome do arquivo e o PROPRIO carimbo lossless da instancia
    (round-trip verificado; nomes distintos nunca colidem) e (b) a ORIGEM do
    arquivo sob esse nome esta provada (``history_cache_origin``: arquivo
    comum sem alias E marcador de criacao da instancia dentro do arquivo).
    Qualquer duvida responde ``{"state": "unknown", "reason": ...}`` e o
    inventario NUNCA atribui contagens sem esse vinculo:

    - override operacional ``MEM0_HISTORY_DB_PATH``: o mesmo arquivo pode ser
      apontado por varias instancias (configuracao global compartilhada) e as
      linhas dele nao sao atributiveis a nenhuma;
    - nome sem carimbo verificavel (vazio, longo demais, ou que nao faz
      round-trip);
    - arquivo sem a evidencia de criacao da instancia (copia do cache de outra
      instancia, renomeado, arquivo pre-existente nunca adotado pelo runtime,
      symlink ou inode compartilhado — ``cache_origin_unverifiable``): o nome
      prova o caminho, a prova de criacao prova a origem, e sem as duas nada e
      atribuido.
    """
    if os.getenv("MEM0_HISTORY_DB_PATH"):
        return {"state": "unknown", "reason": "cache_path_binding_unverifiable"}
    path = history_cache_path_for(instance)
    if path is None or history_cache_instance_of(path) != _marker_instance(instance):
        return {"state": "unknown", "reason": "cache_path_binding_unverifiable"}
    origin = history_cache_origin(path, instance)
    if origin.get("state") == "unknown":
        return {
            "state": "unknown",
            "reason": origin.get("reason", "cache_origin_unverifiable"),
        }
    return {"state": "bound", "path": path, "origin": origin["state"]}


def history_per_instance_enabled() -> bool:
    """Opt-in do runtime de cache de historico por instancia (default: OFF).

    A troca do arquivo ativo do mem0 NAO e apenas de leitura: ela tambem troca
    o historico de MENSAGENS que o mem0 le (tabelas ``history``/``messages`` —
    ``Memory.history``, o ``get_last_messages`` que alimenta a extracao e o
    texto gravado em cada ADD/UPDATE/DELETE, inclusive o texto apagado em
    DELETE). As linhas anteriores continuam no arquivo antigo e NAO sao
    migradas. Por isso a troca e opt-in e o padrao PRESERVA o comportamento
    existente; ligar o runtime por instancia e decisao do mantenedor.
    """
    try:
        from instance_config import env_flag

        return env_flag("MEM0_HISTORY_DB_PER_INSTANCE", False)
    except Exception:
        raw = str(os.getenv("MEM0_HISTORY_DB_PER_INSTANCE") or "").strip().lower()
        return raw in {"1", "true", "yes", "on"}


def configured_history_instance() -> str:
    """Instancia configurada do processo (a mesma do carimbo e da collection)."""
    try:
        from instance_config import AGENT_INSTANCE
    except Exception:
        AGENT_INSTANCE = "jung_v1"
    return str(AGENT_INSTANCE)


def history_cache_path() -> Optional[str]:
    """Caminho ATIVO do cache de historico do mem0 do processo em execucao.

    Override operacional ``MEM0_HISTORY_DB_PATH`` tem precedencia (o operador
    assume um arquivo compartilhado — e o inventario deixa de atribuir
    contagens); sem override, o arquivo CARIMBADO da instancia configurada.
    ``None`` quando nao ha caminho verificavel (nome sem carimbo): o runtime
    entao preserva o padrao do mem0, nunca um arquivo sem dono verificavel.

    O caminho so e usado quando ``history_per_instance_enabled()`` (ver
    ``_build_mem0_config``): o inventario consulta o caminho pela instancia
    VALIDADA (``history_cache_path_for``/``history_cache_binding``), nunca pela
    configuracao global do processo. E o MESMO caminho que o ``_build_mem0_config``
    usa — o modo de runtime do inventario reflete exatamente este valor.
    """
    override = os.getenv("MEM0_HISTORY_DB_PATH")
    if override:
        return override
    return history_cache_path_for(configured_history_instance())


def legacy_history_cache_path() -> str:
    """Caminho padrao do mem0 (pre-corte): compartilhado e sem carimbo.

    Reportado como legado pelo inventario — nunca atribuido a uma Relation ou
    instancia por inferencia e nunca apagado sem decisao do mantenedor.
    """
    mem0_dir = os.environ.get("MEM0_DIR") or os.path.join(
        os.path.expanduser("~"), ".mem0"
    )
    return os.path.join(mem0_dir, "history.db")


def _build_mem0_config() -> dict:
    """
    Constrói configuração do mem0 usando Qdrant Cloud como vector store.

    - Vector store: Qdrant Cloud (persistente, gratuito)
    - Embeddings: OpenAI text-embedding-3-small (1536 dimensões)
    - LLM extração: openai/gpt-4o-mini via OpenRouter
    """
    qdrant_url = os.getenv("QDRANT_URL")
    qdrant_api_key = os.getenv("QDRANT_API_KEY")
    collection_name = _default_collection_name()
    if not qdrant_url or not qdrant_api_key:
        raise ValueError("QDRANT_URL e QDRANT_API_KEY são obrigatórios para mem0")

    embedding_base_url = os.getenv("OPENAI_EMBEDDING_BASE_URL")
    if not embedding_base_url and os.getenv("OPENROUTER_API_KEY"):
        embedding_base_url = "https://openrouter.ai/api/v1"

    embedding_api_key = (
        os.getenv("OPENAI_EMBEDDING_API_KEY")
        or (
            os.getenv("OPENROUTER_API_KEY")
            if embedding_base_url and "openrouter.ai" in embedding_base_url
            else None
        )
        or os.getenv("OPENAI_API_KEY")
    )
    if not embedding_api_key:
        raise ValueError("OPENROUTER_API_KEY ou OPENAI_API_KEY necessario para embeddings do mem0")

    # LLM para extração de fatos via OpenRouter
    llm_api_key = os.getenv("OPENROUTER_API_KEY")
    if not llm_api_key:
        raise ValueError("OPENROUTER_API_KEY necessário para LLM do mem0")
        
    llm_model = os.getenv("MEM0_LLM_MODEL", "openai/gpt-4o-mini")
    llm_base_url = os.getenv("MEM0_LLM_BASE_URL", "https://openrouter.ai/api/v1")

    default_embedding_model = (
        "openai/text-embedding-3-small"
        if embedding_base_url and "openrouter.ai" in embedding_base_url
        else "text-embedding-3-small"
    )
    embedding_model = os.getenv("OPENAI_EMBEDDING_MODEL", default_embedding_model)
    if (
        embedding_base_url
        and "openrouter.ai" in embedding_base_url
        and embedding_model.startswith("text-embedding-")
    ):
        embedding_model = f"openai/{embedding_model}"

    embedder_config = {
        "model": embedding_model,
        "api_key": embedding_api_key,
    }
    if embedding_base_url:
        embedder_config["openai_base_url"] = embedding_base_url

    config = {
        "vector_store": {
            "provider": "qdrant",
            "config": {
                "collection_name": collection_name,
                "url": qdrant_url,
                "api_key": qdrant_api_key,
            },
        },
        "llm": {
            "provider": "openai",
            "config": {
                "model": llm_model,
                "api_key": llm_api_key,
                "openai_base_url": llm_base_url,
            },
        },
        "embedder": {
            "provider": "openai",
            "config": embedder_config,
        },
    }

    # Cache local do mem0 (history/messages): MUDANCA DE RUNTIME SEPARADA e
    # opt-in (revisao do corte de inventario, ponto 5). Trocar o arquivo ativo
    # NAO e somente leitura: tambem troca o historico de MENSAGENS que o mem0
    # le (tabelas ``history``/``messages``) — as linhas anteriores continuam no
    # arquivo antigo e NAO sao migradas. O padrao PRESERVA o comportamento
    # existente (sem ``history_db_path``: o mem0 segue no proprio historico
    # padrao dele); a troca so acontece com o opt-in explicito
    # ``MEM0_HISTORY_DB_PER_INSTANCE`` e a decisao de virar o runtime e do
    # mantenedor — fora deste corte de inventario (somente leitura).
    if history_per_instance_enabled():
        cache_path = history_cache_path()
        if cache_path:
            cache_parent = os.path.dirname(cache_path)
            if cache_parent:
                os.makedirs(cache_parent, exist_ok=True)
            # Evidencia de CRIACAO (so no caminho carimbado por instancia, sem
            # override compartilhado): o runtime registra o arquivo quando o
            # CRIA. Arquivo pre-existente nunca e adotado — pode ser uma copia
            # do cache de outra instancia — e fica sem atribuicao no inventario
            # (``cache_origin_unverifiable``).
            if not os.getenv("MEM0_HISTORY_DB_PATH"):
                attestation = history_cache_attest(
                    cache_path, configured_history_instance()
                )
                if attestation.get("state") == "skipped":
                    logger.warning(
                        "MEM0: cache de historico sem evidencia de origem "
                        "(%s); contagens nao serao atribuidas",
                        attestation.get("reason"),
                    )
            config["history_db_path"] = cache_path
        else:
            # Sem caminho por instancia verificavel a configuracao RECORRE ao
            # cache COMPARTILHADO padrao do mem0 — o modo de runtime do
            # inventario reflete esse caminho efetivo (nunca ``per_instance``).
            logger.warning(
                "MEM0: instancia sem carimbo de cache verificavel; "
                "historico segue no padrao do mem0"
            )
    return config


class Mem0MemoryAdapter:
    """
    Interface unificada entre jung_core.py e mem0 + Qdrant Cloud.

    Substitui: build_rich_context(), flush_if_needed(), LLMFactExtractor.
    """

    def __init__(self):
        from mem0 import Memory
        config = _build_mem0_config()
        self.mem = Memory.from_config(config)
        self._relation_resolver = None
        self._relation_eligibility_checker = None
        logger.info("✅ [MEM0] Adaptador inicializado (Qdrant Cloud)")

    def set_relation_resolver(self, resolver) -> None:
        """Attach the database relation resolver without coupling mem0 to SQLite."""
        self._relation_resolver = resolver

    def set_relation_eligibility_checker(self, checker) -> None:
        self._relation_eligibility_checker = checker

    def _legacy_admin_namespace(self, user_id: str, scoped_user_id: str, *, for_deletion: bool = False):
        """The original admin's Qdrant key predates Relations; never share it by user ID alone."""
        from instance_config import ADMIN_USER_ID, AGENT_INSTANCE

        if (
            str(user_id) != str(ADMIN_USER_ID)
            or str(AGENT_INSTANCE) != "jung_v1"
            or _default_collection_name() != "jung_memories_jung_v1"
            or not callable(getattr(self, "_relation_resolver", None))
        ):
            return None
        relation_id = self._relation_resolver(
            str(user_id), relation_id=scoped_user_id.removeprefix("relation:")
        )
        if not relation_id or scoped_user_id != f"relation:{relation_id}":
            return None
        if not for_deletion:
            checker = getattr(self, "_relation_eligibility_checker", None)
            if not callable(checker) or not checker(str(relation_id)):
                return None
        return str(user_id)

    @staticmethod
    def _result_rows(results):
        rows = results.get("results", []) if isinstance(results, dict) else results
        return [row for row in rows or [] if isinstance(row, dict) and row.get("memory")]

    @staticmethod
    def _merge_ranked_memories(batches, limit: int):
        ranked = []
        for source_index, rows in enumerate(batches):
            for rank, row in enumerate(rows):
                try:
                    score = float(row.get("score"))
                    if not math.isfinite(score):
                        score = None
                except (TypeError, ValueError):
                    score = None
                ranked.append((row, rank, source_index, score))
        if ranked and all(item[3] is not None for item in ranked):
            ranked.sort(key=lambda item: (-item[3], item[1], item[2]))
        else:
            ranked.sort(key=lambda item: (item[1], item[2]))
        merged, seen = [], set()
        for row, _, _, _ in ranked:
            key = " ".join(str(row["memory"]).casefold().split())
            if key and key not in seen:
                seen.add(key)
                merged.append(row)
                if len(merged) >= limit:
                    break
        return merged

    def _memory_user_id(self, user_id: str, relation_id=None) -> str:
        resolved = relation_id
        if resolved and self._relation_resolver:
            try:
                expected = self._relation_resolver(str(user_id), relation_id=resolved)
            except Exception as exc:
                raise ValueError("relation_scope_resolution_failed") from exc
            if str(expected or "") != str(resolved):
                raise ValueError("relation_participant_mismatch")
        if not resolved and self._relation_resolver:
            try:
                resolved = self._relation_resolver(str(user_id), relation_id=resolved)
            except Exception as exc:
                raise ValueError("relation_scope_resolution_failed") from exc
        if not resolved and self._relation_resolver:
            try:
                from instance_config import ADMIN_USER_ID
                is_legacy_admin = str(user_id) == str(ADMIN_USER_ID)
            except ImportError:
                is_legacy_admin = False
            if not is_legacy_admin:
                raise ValueError("relation_scope_required_for_semantic_memory")
        return relation_namespace(resolved) if resolved else str(user_id)

    def get_context(self, user_id: str, query: str, limit: int = 10, relation_id=None) -> str:
        """
        Retorna contexto formatado para injeção no system prompt.
        Substitui build_rich_context().
        """
        try:
            scoped_user_id = self._memory_user_id(user_id, relation_id)
            legacy_user_id = self._legacy_admin_namespace(user_id, scoped_user_id)
            batches = []
            for namespace in (scoped_user_id, legacy_user_id):
                if not namespace:
                    continue
                try:
                    batches.append(self._result_rows(
                        self.mem.search(query=query, user_id=namespace, limit=limit)
                    ))
                except Exception as exc:
                    logger.warning("⚠️ [MEM0] Busca em namespace indisponível: %s", exc)
            memories = self._merge_ranked_memories(batches, max(1, int(limit)))

            if not memories:
                return ""

            lines = ["[Memórias relevantes sobre o usuário:]"]
            for m in memories:
                memory_text = m.get("memory", "") if isinstance(m, dict) else str(m)
                if memory_text:
                    lines.append(f"- {memory_text}")

            context = "\n".join(lines)
            logger.info(f"✅ [MEM0] Contexto recuperado: {len(context)} chars ({len(memories)} memórias)")
            return context

        except Exception as e:
            logger.warning(f"⚠️ [MEM0] Erro ao recuperar contexto: {e}")
            return ""

    def add_exchange(self, user_id: str, user_input: str, ai_response: str, relation_id=None) -> None:
        """
        Persiste um par (usuário, assistente) no mem0.
        mem0 extrai fatos automaticamente via LLM.
        """
        try:
            messages = [
                {"role": "user", "content": user_input},
                {"role": "assistant", "content": ai_response},
            ]
            result = self.mem.add(messages=messages, user_id=self._memory_user_id(user_id, relation_id))

            n_added = 0
            if isinstance(result, dict):
                added = result.get("results", [])
                n_added = sum(1 for r in added if r.get("event") == "ADD")

            logger.info(f"✅ [MEM0] Troca persistida (user={user_id[:8]}, ~{n_added} fatos extraídos)")

        except Exception as e:
            logger.warning(f"⚠️ [MEM0] Erro ao persistir troca: {e}")

    def get_all_facts(self, user_id: str) -> str:
        """Retorna todos os fatos do usuário como texto."""
        try:
            memories = self.get_all_memories(user_id)

            if not memories:
                return ""

            lines = [f"- {m.get('memory', '')}" for m in memories if m.get("memory")]
            return "\n".join(lines)

        except Exception as e:
            logger.warning(f"⚠️ [MEM0] Erro ao recuperar todos os fatos: {e}")
            return ""

    def get_all_memories(self, user_id: str, relation_id=None) -> list:
        """Retorna todas as memórias do usuário em formato estruturado."""
        try:
            scoped_user_id = self._memory_user_id(user_id, relation_id)
            # Explicit Relation reads are exact. The historical admin namespace
            # has no Relation attribution and must never be mixed into them.
            if relation_id:
                return self._result_rows(self.mem.get_all(user_id=scoped_user_id))
            legacy_user_id = self._legacy_admin_namespace(user_id, scoped_user_id)
            batches = []
            for namespace in (scoped_user_id, legacy_user_id):
                if namespace:
                    batches.append(self._result_rows(self.mem.get_all(user_id=namespace)))
            return self._merge_ranked_memories(
                batches, sum(len(batch) for batch in batches)
            )
        except Exception as e:
            logger.warning(f"⚠️ [MEM0] Erro ao recuperar memórias estruturadas: {e}")
            return []

    def count_all_memories(self, user_id: str) -> int:
        """Conta quantas memórias o mem0 mantém para o usuário."""
        return len(self.get_all_memories(user_id))

    def namespace_state(self, namespace: str) -> Dict[str, Any]:
        """Estado autoritativo de um namespace: contagem SEM filtrar payload.

        Conta as entradas como estao — registro sem campo ``memory`` conta.
        Antes de ler, confere as capacidades da assinatura instalada
        (``_namespace_query``): ``NamespaceReadUnsupported`` propaga para o
        chamador reportar ``unknown`` em vez de limpo. Limites reais da API
        sao explicitos: ``top_k``/``limit`` fixado (o padrao de 20 truncaria
        a contagem) e ``show_expired=True``. Estouro do teto vira
        ``truncated=True``, onde a contagem e um piso: o veredito de vazio
        continua valido, porque zero nunca e artefato de teto. Erro ou formato
        inesperado LEVANTA — quem chama vira ``unavailable``, nunca zero.
        """
        get_all = self.mem.get_all
        results = get_all(**_namespace_query(namespace, get_all))
        rows = _namespace_rows(results)
        return {
            "count": len(rows),
            "truncated": len(rows) >= _NAMESPACE_LIMIT,
            "limit": _NAMESPACE_LIMIT,
        }

    def relation_state(self, relation_id: str) -> Dict[str, Any]:
        """Estado do namespace EXATO da Relation.

        Nao passa pelo resolvedor: ``_memory_user_id`` resolveria para a
        Relation do participante, que pode nao ser a Relation pedida (o
        mesmo participante pode ter Relations em outra instancia).
        """
        return self.namespace_state(relation_namespace(relation_id))

    def delete_relation(self, relation_id: str) -> None:
        """Apaga o namespace EXATO da Relation.

        Nao engole falha: uma excecao daqui e o sinal de que o apagamento nao
        aconteceu, e o chamador tem de reportar ``unavailable`` em vez de
        afirmar limpo. Nao existe caminho aqui para apagar a chave
        pre-Relation do participante — isso seria apagar por inferencia.

        A semantica real do ``delete_all`` do mem0 e: repete listagem+remocao
        em lotes de 1000 ate achar vazio (nao apaga so a primeira pagina) e
        devolve uma mensagem fixa de sucesso SEM contar nada — e pode parar
        cedo com apenas um aviso se o lote se repetir. Por isso o retorno e
        ignorado e a verificacao e sempre uma contagem nova.
        """
        self.mem.delete_all(user_id=relation_namespace(relation_id))

    def health_check(self) -> bool:
        """Verifica se mem0 está operacional."""
        try:
            self.mem.get_all(user_id="__health_check__")
            return True
        except Exception:
            return False

    def delete_all(self, user_id: str) -> bool:
        """
        Apaga TODAS as memórias do usuário no Qdrant via mem0.
        Chamado por HybridDatabaseManager.delete_user_completely().
        """
        try:
            scoped_user_id = self._memory_user_id(user_id)
            legacy_user_id = self._legacy_admin_namespace(
                user_id, scoped_user_id, for_deletion=True
            )
            deleted_all = True
            for namespace in (scoped_user_id, legacy_user_id):
                if namespace:
                    try:
                        self.mem.delete_all(user_id=namespace)
                    except Exception as exc:
                        deleted_all = False
                        logger.warning("⚠️ [MEM0] Falha ao apagar namespace: %s", exc)
            if deleted_all:
                logger.info(f"✅ [MEM0] Todas as memórias deletadas para user={user_id[:8]}")
            return deleted_all
        except Exception as e:
            logger.warning(f"⚠️ [MEM0] Erro ao deletar memórias de {user_id[:8]}: {e}")
            return False


def create_mem0_adapter() -> Optional[Mem0MemoryAdapter]:
    """
    Factory: cria Mem0MemoryAdapter se QDRANT_URL estiver configurado.
    Retorna None em caso de falha (fallback SQLite/ChromaDB ativo).
    """
    if not os.getenv("QDRANT_URL"):
        logger.info("ℹ️ [MEM0] QDRANT_URL ausente — usando sistema ChromaDB/SQLite existente")
        return None

    try:
        return Mem0MemoryAdapter()
    except ImportError:
        logger.warning("⚠️ [MEM0] mem0ai não instalado — usando ChromaDB/SQLite")
        return None
    except Exception as e:
        logger.warning(f"⚠️ [MEM0] Falha ao inicializar: {e} — fallback ativo")
        return None
