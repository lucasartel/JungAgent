"""
memory_flush.py - Pre-compaction flush para o JungAgent

Antes de truncar um chat_history longo, extrai os fragmentos
psicologicamente relevantes das mensagens mais antigas e os persiste
tanto em user_facts_v2 (SQLite) quanto no log diário (.md).

Uso:
    from memory_flush import flush_if_needed
    chat_history = flush_if_needed(db, anthropic_client, user_id, user_name, chat_history)
"""

import inspect
import logging
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

FLUSH_THRESHOLD = 20          # mensagens no chat_history antes de disparar flush
KEEP_RECENT = 12              # quantas mensagens manter após flush


def _accepts_kwarg(fn, name: str) -> bool:
    """Retorna True se ``fn`` aceitar o argumento nomeado ``name``."""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    if name in params:
        return True
    return any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
    )


def flush_if_needed(
    db,
    anthropic_client,
    user_id: str,
    user_name: str,
    chat_history: List[Dict],
    *,
    agent_instance: Optional[str] = None,
    relation_id: Optional[str] = None,
) -> List[Dict]:
    """
    Se chat_history tiver mais de FLUSH_THRESHOLD mensagens, extrai fragmentos
    relevantes das mensagens que serão descartadas e as persiste.

    Retorna o chat_history truncado apenas se a extração/preservação concluir;
    em bloqueio de vínculo ou falha, retorna o chat_history original intacto.
    """
    if len(chat_history) <= FLUSH_THRESHOLD:
        return chat_history

    to_flush = chat_history[:-KEEP_RECENT]
    keep = chat_history[-KEEP_RECENT:]

    logger.info(
        "🔄 [FLUSH] chat_history=%d msgs → flushing %d, mantendo %d",
        len(chat_history),
        len(to_flush),
        len(keep),
    )

    flushed = _extract_and_persist(
        db,
        anthropic_client,
        user_id,
        user_name,
        to_flush,
        agent_instance=agent_instance,
        relation_id=relation_id,
    )
    if not flushed:
        logger.warning(
            "⚠️ [FLUSH] preservação não confirmada; mantendo histórico original (%d msgs)",
            len(chat_history),
        )
        return chat_history

    return keep


def _resolve_db_manager(db):
    """Resolve o HybridDatabaseManager real.

    O caller em core/engine.py passa db=self.db (HybridDatabaseManager).
    Mas por segurança, se alguém passar o JungianEngine (que tem .db),
    resolve o manager real. Sem isso, fact_extractor e _save_fact_v2
    não existem no objeto recebido e os fatos são silenciosamente descartados.
    """
    if hasattr(db, "fact_extractor") and hasattr(db, "_save_fact_v2"):
        return db  # já é o HybridDatabaseManager
    if hasattr(db, "db") and hasattr(db.db, "fact_extractor"):
        return db.db  # JungianEngine → HybridDatabaseManager
    return db


def _verified_flush_scope(
    db,
    user_id: str,
    *,
    agent_instance: Optional[str] = None,
    relation_id: Optional[str] = None,
) -> Optional[Tuple[str, str]]:
    """Valida vínculo e consentimento antes de qualquer envio ao LLM.

    Fail-closed: sem resolvedor, sem vínculo resolvido, com divergência de
    instância/participante ou sem ``status='active'`` + ``consent_status='granted'``,
    retorna ``None`` para bloquear chamada externa, log de arquivo e escrita.
    """
    resolver = getattr(db, "resolve_relation_id", None)
    getter = getattr(db, "get_agent_relation", None)
    if not callable(resolver) or not callable(getter):
        logger.warning("⚠️ [FLUSH] bloqueado: relation_scope_unavailable")
        return None

    instance = str(
        (agent_instance or "").strip()
        or (getattr(db, "agent_instance", None) or "").strip()
    ).strip()

    try:
        params = inspect.signature(resolver).parameters
        kwargs: Dict[str, Optional[str]] = {
            "agent_instance": instance or None,
            "participant_user_id": str(user_id),
        }
        if "relation_id" in params and relation_id:
            kwargs["relation_id"] = str(relation_id)
        resolved = resolver(**kwargs)
    except Exception as exc:
        logger.warning(
            "⚠️ [FLUSH] bloqueado: relation_resolution_failed (%s)",
            type(exc).__name__,
        )
        return None

    if not resolved:
        logger.warning("⚠️ [FLUSH] bloqueado: relation_scope_required")
        return None
    if relation_id and str(resolved) != str(relation_id):
        logger.warning("⚠️ [FLUSH] bloqueado: relation_scope_mismatch")
        return None

    try:
        relation = getter(str(resolved))
    except Exception as exc:
        logger.warning(
            "⚠️ [FLUSH] bloqueado: relation_lookup_failed (%s)",
            type(exc).__name__,
        )
        return None

    if not isinstance(relation, dict):
        logger.warning("⚠️ [FLUSH] bloqueado: relation_not_found")
        return None

    owner = relation.get("participant_user_id")
    if owner is not None and str(owner) != str(user_id):
        logger.warning("⚠️ [FLUSH] bloqueado: relation_participant_mismatch")
        return None

    rel_instance = str(relation.get("agent_instance") or "").strip()
    if instance and rel_instance and rel_instance != instance:
        logger.warning("⚠️ [FLUSH] bloqueado: relation_instance_mismatch")
        return None

    from core.db.relations import is_relation_eligible

    if not is_relation_eligible(relation):
        logger.warning("⚠️ [FLUSH] bloqueado: relation_not_eligible")
        return None

    final_instance = instance or rel_instance
    if not final_instance:
        logger.warning("⚠️ [FLUSH] bloqueado: instance_scope_missing")
        return None
    return final_instance, str(resolved)


def _extract_and_persist(
    db,
    anthropic_client,
    user_id: str,
    user_name: str,
    messages: List[Dict],
    *,
    agent_instance: Optional[str] = None,
    relation_id: Optional[str] = None,
) -> bool:
    """
    Usa o LLM interno para extrair fragmentos importantes das mensagens e
    os persiste em user_facts_v2 e no log diário.

    Retorna True somente quando a extração conclui com sucesso (fragmentos
    persistidos ou confirmação explícita de 'nenhum' fragmento relevante).
    Retorna False quando o vínculo é recusado, o cliente/provedor falha ou
    nada pôde ser persistido.
    """
    # Resolver o HybridDatabaseManager real (defensivo).
    db = _resolve_db_manager(db)

    # Gate fail-closed de escopo e consentimento ANTES de enviar trechos ao LLM.
    scope = _verified_flush_scope(
        db,
        user_id,
        agent_instance=agent_instance,
        relation_id=relation_id,
    )
    if scope is None:
        return False
    verified_instance, verified_relation = scope

    if anthropic_client is None:
        logger.warning("⚠️ [FLUSH] cliente LLM indisponível; flush ignorado")
        return False

    # Montar texto das mensagens para o LLM analisar
    text_block = "\n".join(
        f"{'Usuário' if m['role'] == 'user' else 'Jung'}: {m['content'][:300]}"
        for m in messages
    )

    prompt = (
        "Analise o trecho de conversa abaixo e extraia APENAS os fragmentos "
        "psicologicamente relevantes que devem ser preservados a longo prazo "
        "(fatos sobre a vida do usuário, eventos importantes, sentimentos "
        "recorrentes, valores, decisões de vida). "
        "Responda como uma lista de frases curtas em português. "
        "Se não houver nada relevante, responda 'nenhum'.\n\n"
        f"{text_block}"
    )

    fragments: Optional[str] = None
    try:
        msg = anthropic_client.messages.create(
            model="claude-haiku-4-5-20251001",
            max_tokens=400,
            temperature=0.2,
            messages=[{"role": "user", "content": prompt}],
        )
        fragments = msg.content[0].text.strip()
    except Exception as e:
        logger.warning("⚠️ [FLUSH] LLM indisponível (%s)", type(e).__name__)
        return False

    if not fragments:
        logger.warning("⚠️ [FLUSH] resposta vazia do LLM; flush não confirmado")
        return False

    if fragments.lower().startswith("nenhum"):
        logger.info("🔄 [FLUSH] Nenhum fragmento relevante encontrado")
        return True

    # Nunca registrar conteúdo potencialmente íntimo no log; apenas metadados.
    logger.info(
        "🔄 [FLUSH] Fragmentos extraídos (chars=%d, msgs=%d)",
        len(fragments),
        len(messages),
    )

    session_log_saved = False
    saved_facts = 0
    saved_gaps = 0

    # Persistir como entrada especial no log diário
    try:
        from engines.participant_files import relation_file_scope
        from user_profile_writer import write_session_entry
        scope_params = inspect.signature(relation_file_scope).parameters
        if len(scope_params) >= 4:
            file_instance, file_relation = relation_file_scope(
                db, user_id, verified_relation, verified_instance
            )
        else:
            file_instance, file_relation = verified_instance, verified_relation
        if str(file_instance) != str(verified_instance) or str(file_relation) != str(verified_relation):
            logger.warning("⚠️ [FLUSH] log diário bloqueado: file_scope_mismatch")
        else:
            entry_kwargs = {
                "user_id": user_id,
                "user_name": user_name,
                "user_input": "[FRAGMENTOS RECUPERADOS ANTES DO FLUSH]",
                "ai_response": fragments,
                "tag": "[FLUSH]",
                "agent_instance": file_instance,
                "relation_id": file_relation,
            }
            if _accepts_kwarg(write_session_entry, "raise_on_error"):
                entry_kwargs["raise_on_error"] = True
            write_session_entry(**entry_kwargs)
            session_log_saved = True
    except Exception as e:
        logger.warning("⚠️ [FLUSH] Erro ao gravar log diário (%s)", type(e).__name__)

    # Tentar salvar como fatos via extrator existente
    try:
        if hasattr(db, 'fact_extractor') and db.fact_extractor:
            get_facts_fn = getattr(db, "_get_current_facts", None)
            if callable(get_facts_fn) and _accepts_kwarg(get_facts_fn, "relation_id"):
                existing_facts = get_facts_fn(user_id, relation_id=verified_relation)
            else:
                logger.warning(
                    "⚠️ [FLUSH] leitura de fatos sem suporte a relation_id; usando lista vazia"
                )
                existing_facts = []
            extracted, corrections, gaps = db.fact_extractor.extract_facts(
                user_input=fragments,
                user_id=user_id,
                existing_facts=existing_facts,
            )
            save_fn = getattr(db, "_save_fact_v2", None)
            can_save_scoped = callable(save_fn) and _accepts_kwarg(save_fn, "relation_id")
            if extracted and not can_save_scoped:
                logger.warning(
                    "⚠️ [FLUSH] escrita de fatos bloqueada: relation_scope_unavailable"
                )
            # Persistir fatos novos (confiança reduzida por ser flush)
            if can_save_scoped:
                for fact in extracted:
                    save_kwargs = {
                        "user_id": user_id,
                        "category": fact.category,
                        "fact_type": fact.fact_type,
                        "attribute": fact.attribute,
                        "value": fact.value,
                        "confidence": fact.confidence * 0.8,
                        "extraction_method": "flush",
                        "context": fact.context,
                        "conversation_id": None,
                        "relation_id": verified_relation,
                    }
                    save_fn(**save_kwargs)
                    saved_facts += 1
            # Tratar correções: registrar mas não aplicar — o contexto da
            # conversa original foi descartado, então não há lastro para
            # reescrever o fato de forma segura.
            if corrections:
                logger.info(
                    "🔄 [FLUSH] %d correções detectadas mas não aplicadas "
                    "(contexto de conversa descartado); fatos originais preservados",
                    len(corrections),
                )
            # Persistir knowledge gaps descobertos — viram exploráveis depois.
            gap_fn = getattr(db, "add_knowledge_gap", None)
            can_save_gap = callable(gap_fn) and _accepts_kwarg(gap_fn, "relation_id")
            if gaps and not can_save_gap:
                logger.warning(
                    "⚠️ [FLUSH] escrita de knowledge_gap bloqueada: relation_scope_unavailable"
                )
            if can_save_gap:
                pass_gap_instance = _accepts_kwarg(gap_fn, "agent_instance")
                for gap in gaps:
                    try:
                        gap_kwargs = {
                            "user_id": user_id,
                            "topic": gap.topic,
                            "the_gap": gap.the_gap,
                            "importance": gap.importance,
                            "relation_id": verified_relation,
                            # R1a-4: origem declarada. Sem ancora de conversa — o
                            # flush trabalha sobre mensagens ja descartadas, sem id
                            # recuperavel; fica sem source_refs em vez de inventado.
                            "source_kind": "conversation",
                        }
                        if pass_gap_instance:
                            gap_kwargs["agent_instance"] = verified_instance
                        gap_fn(**gap_kwargs)
                        saved_gaps += 1
                    except Exception as gap_exc:
                        logger.warning(
                            "⚠️ [FLUSH] Erro ao salvar knowledge gap (%s)",
                            type(gap_exc).__name__,
                        )
            logger.info(
                "🔄 [FLUSH] %d fatos salvos de %d msgs descartadas",
                saved_facts,
                len(messages),
            )
    except Exception as e:
        logger.error("⚠️ [FLUSH] Erro ao salvar fatos (%s)", type(e).__name__)

    if not (session_log_saved or saved_facts > 0 or saved_gaps > 0):
        logger.warning(
            "⚠️ [FLUSH] nenhum dado persistido de %d msgs; mantendo histórico original",
            len(messages),
        )
        return False
    return True
