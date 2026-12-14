"""
user_profile_writer.py - Camada de memória textual do JungAgent

Mantém dois níveis de memória em arquivos .md, sob o volume persistente
(RAILWAY_VOLUME_MOUNT_PATH > /data > ./data):
  {volume}/users/instances/{instance}/relations/{relation}/users/{user}/sessions/YYYY-MM-DD.md
  {volume}/users/instances/{instance}/relations/{relation}/users/{user}/profile.md
"""

import os
import logging
from datetime import datetime
from typing import List, Dict, Optional

from engines.participant_files import participant_dir

logger = logging.getLogger(__name__)

def _volume_root() -> str:
    """Volume persistente, mesmo padrao de will_engine/world_consciousness:
    RAILWAY_VOLUME_MOUNT_PATH > /data detectado > ./data local.
    Sem isso, perfis e logs escritos em /app/data desaparecem a cada deploy."""
    data_dir = os.getenv("RAILWAY_VOLUME_MOUNT_PATH")
    if not data_dir:
        data_dir = "/data" if os.path.exists("/data") else "./data"
    return data_dir


DATA_DIR = os.path.join(_volume_root(), "users")
AGENT_DIR = os.path.join(_volume_root(), "agent")


def _user_dir(user_id: str, *, agent_instance: str, relation_id: str) -> str:
    path = participant_dir(
        DATA_DIR, agent_instance=agent_instance, relation_id=relation_id, user_id=user_id
    )
    (path / "sessions").mkdir(parents=True, exist_ok=True)
    return str(path)


def write_session_entry(
    user_id: str,
    user_name: str,
    user_input: str,
    ai_response: str,
    metadata: Optional[Dict] = None,
    tag: str = "",
    raise_on_error: bool = False,
    agent_instance: Optional[str] = None,
    relation_id: Optional[str] = None,
) -> None:
    """
    Appenda uma entrada de conversa no log diário do usuário.
    tag: string opcional ex. '[FLUSH]' para marcar entradas de flush de contexto.
    """
    if not agent_instance or not relation_id:
        raise ValueError("relation_file_scope_required")
    try:
        today = datetime.now().strftime("%Y-%m-%d")
        session_path = os.path.join(
            _user_dir(user_id, agent_instance=agent_instance, relation_id=relation_id),
            "sessions", f"{today}.md",
        )

        meta = metadata or {}
        tension = meta.get("tension_level", 0.0)
        charge = meta.get("affective_charge", 0.0)
        ts = datetime.now().strftime("%H:%M")

        tag_str = f" {tag}" if tag else ""
        entry = (
            f"\n## {ts}{tag_str}\n"
            f"**Usuário:** {user_input}\n\n"
            f"**Jung:** {ai_response}\n\n"
            f"_tensão={tension:.1f} | carga_afetiva={charge:.1f}_\n"
        )

        is_new_file = not os.path.exists(session_path)
        with open(session_path, "a", encoding="utf-8") as f:
            if is_new_file:
                f.write(f"# Sessão {today} — {user_name}\n")
                logger.info(f"📄 [SESSION LOG] Novo arquivo criado: sessions/{today}.md (user={user_id[:8]})")
            f.write(entry)
        logger.debug(f"📄 [SESSION LOG] Entrada gravada em sessions/{today}.md (tag='{tag or '-'}')")

    except Exception as e:
        logger.warning(f"⚠️ user_profile_writer: erro ao gravar sessão de {user_id}: {e}")
        if raise_on_error:
            raise


def rebuild_profile_md(
    user_id: str,
    user_name: str,
    facts: List[Dict],
    psychometrics: Optional[Dict] = None,
    patterns: Optional[List[Dict]] = None,
    *,
    agent_instance: Optional[str] = None,
    relation_id: Optional[str] = None,
) -> None:
    """
    Reescreve o profile.md do usuário com todos os dados atuais.
    Chamado após cada consolidação de memória.
    """
    if not agent_instance or not relation_id:
        raise ValueError("relation_file_scope_required")
    try:
        profile_path = os.path.join(
            _user_dir(user_id, agent_instance=agent_instance, relation_id=relation_id),
            "profile.md",
        )
        now = datetime.now().strftime("%Y-%m-%d %H:%M")

        lines = [f"# Perfil: {user_name} — atualizado em {now}\n"]

        # ── Fatos pessoais ──────────────────────────────────────────────
        pessoais = [f for f in facts if f.get("category") == "RELACIONAMENTO"]
        if pessoais:
            lines.append("\n## Fatos Pessoais\n")
            for f in pessoais:
                lines.append(
                    f"- {f['fact_type']} / {f['attribute']}: {f['fact_value']}\n"
                )

        # ── Vida profissional ────────────────────────────────────────────
        trabalho = [f for f in facts if f.get("category") == "TRABALHO"]
        if trabalho:
            lines.append("\n## Vida Profissional\n")
            for f in trabalho:
                lines.append(
                    f"- {f['fact_type']} / {f['attribute']}: {f['fact_value']}\n"
                )

        # ── Padrões comportamentais ──────────────────────────────────────
        if patterns:
            lines.append("\n## Padrões Comportamentais\n")
            for p in patterns:
                name = p.get("pattern_name", "")
                desc = p.get("pattern_description", "")
                freq = p.get("frequency_count", 1)
                lines.append(f"- **{name}** (freq={freq}): {desc}\n")

        # ── Psicometria ──────────────────────────────────────────────────
        if psychometrics:
            lines.append("\n## Psicometria\n")
            big5 = (
                f"Abertura={psychometrics.get('openness_score', '?')} | "
                f"Conscienciosidade={psychometrics.get('conscientiousness_score', '?')} | "
                f"Extroversão={psychometrics.get('extraversion_score', '?')} | "
                f"Amabilidade={psychometrics.get('agreeableness_score', '?')} | "
                f"Neuroticismo={psychometrics.get('neuroticism_score', '?')}"
            )
            lines.append(f"**Big Five:** {big5}\n\n")

            eq_overall = psychometrics.get("eq_overall")
            if eq_overall:
                lines.append(f"**Inteligência Emocional (geral):** {eq_overall}/100\n\n")

            schwartz = psychometrics.get("schwartz_top_3")
            if schwartz:
                lines.append(f"**Valores (Schwartz top 3):** {schwartz}\n\n")

            summary = psychometrics.get("executive_summary")
            if summary:
                lines.append(f"### Resumo Executivo\n{summary}\n")

        with open(profile_path, "w", encoding="utf-8") as f:
            f.writelines(lines)

        logger.info(f"✅ profile.md atualizado para {user_id} ({len(facts)} fatos)")

    except Exception as e:
        logger.warning(f"⚠️ user_profile_writer: erro ao reconstruir profile.md de {user_id}: {e}")


def rebuild_agent_profile_md(db_connection, agent_instance: Optional[str] = None) -> None:
    """
    Gera/atualiza data/agent/self_profile.md com o estado atual da identidade do agente.
    Lê as 7 tabelas de identidade do SQLite e formata como markdown legível.
    Chamado após cada ciclo de consolidação de identidade (a cada 6h).

    db_connection: instância de HybridDatabaseManager (ou qualquer objeto com .conn)
    """
    try:
        from instance_config import AGENT_INSTANCE
        instance = str((agent_instance or "").strip() or (getattr(db_connection, "agent_instance", None) or "").strip() or AGENT_INSTANCE).strip()
        profile_dir = os.path.join(AGENT_DIR, "instances", instance)
        os.makedirs(profile_dir, exist_ok=True)
        profile_path = os.path.join(profile_dir, "self_profile.md")
        now = datetime.now().strftime("%Y-%m-%d %H:%M")
        cursor = db_connection.conn.cursor()

        def scope(table: str, base: str) -> tuple[str, tuple]:
            columns = {row[1] for row in cursor.execute(f"PRAGMA table_info({table})")}
            return (f"{base} AND agent_instance = ?", (instance,)) if "agent_instance" in columns else (f"{base} AND 1 = 0", ())

        lines = [f"# Perfil de Identidade: Jung — atualizado em {now}\n\n"]
        has_content = False

        # ── Crenças Nucleares ────────────────────────────────────────────
        try:
            where, scope_params = scope("agent_identity_core", "is_current = 1")
            cursor.execute(f"""
                SELECT attribute_type, content, certainty
                FROM agent_identity_core
                WHERE {where}
                ORDER BY certainty DESC
                LIMIT 8
            """, scope_params)
            nuclear = cursor.fetchall()
            if nuclear:
                has_content = True
                lines.append("## Crenças Nucleares\n")
                for row in nuclear:
                    attr_type, content, certainty = row[0], row[1], row[2] or 0.0
                    lines.append(f"- **[{attr_type}]** {content} _(certeza: {certainty:.2f})_\n")
                lines.append("\n")
                logger.debug(f"[AGENT PROFILE] {len(nuclear)} crenças nucleares incluídas")
            else:
                lines.append("## Crenças Nucleares\n_Aguardando consolidação (nenhuma ainda registrada)_\n\n")
                logger.info("⚠️ [AGENT PROFILE] Nenhuma crença nuclear disponível — seção vazia")
        except Exception as e:
            logger.warning(f"⚠️ [AGENT PROFILE] Erro ao ler crenças nucleares: {e}")

        # ── Contradições Internas ────────────────────────────────────────
        try:
            where, scope_params = scope("agent_identity_contradictions", "status IN ('unresolved', 'integrating')")
            cursor.execute(f"""
                SELECT pole_a, pole_b, contradiction_type, tension_level
                FROM agent_identity_contradictions
                WHERE {where}
                ORDER BY tension_level DESC
                LIMIT 5
            """, scope_params)
            contradictions = cursor.fetchall()
            if contradictions:
                has_content = True
                lines.append("## Contradições Internas Ativas\n")
                for row in contradictions:
                    pole_a, pole_b, c_type, tension = row[0], row[1], row[2] or '?', row[3] or 0.0
                    lines.append(f"- **[{c_type}]** {pole_a} ↔ {pole_b} _(tensão: {tension:.2f})_\n")
                lines.append("\n")
        except Exception as e:
            logger.warning(f"⚠️ [AGENT PROFILE] Erro ao ler contradições: {e}")

        # ── Capítulo Narrativo Atual ─────────────────────────────────────
        try:
            where, scope_params = scope("agent_narrative_chapters", "period_end IS NULL")
            cursor.execute(f"""
                SELECT chapter_name, dominant_theme, emotional_tone, dominant_locus, agency_level
                FROM agent_narrative_chapters
                WHERE {where}
                ORDER BY chapter_order DESC
                LIMIT 1
            """, scope_params)
            chapter = cursor.fetchone()
            if chapter:
                has_content = True
                name, theme, tone, locus, agency = chapter
                lines.append(f"## Capítulo Narrativo Atual: {name or 'Em desenvolvimento'}\n")
                lines.append(f"Tema: _{theme or '—'}_ | Tom: _{tone or '—'}_ | Locus: _{locus or '—'}_ | Agência: _{agency or '—'}_\n\n")
        except Exception as e:
            logger.warning(f"⚠️ [AGENT PROFILE] Erro ao ler capítulo narrativo: {e}")

        # ── Selves Possíveis ─────────────────────────────────────────────
        try:
            where, scope_params = scope("agent_possible_selves", "status = 'active'")
            cursor.execute(f"""
                SELECT self_type, description, vividness
                FROM agent_possible_selves
                WHERE {where}
                ORDER BY vividness DESC
                LIMIT 4
            """, scope_params)
            selves = cursor.fetchall()
            if selves:
                has_content = True
                lines.append("## Selves Possíveis\n")
                for row in selves:
                    s_type, desc, vividness = row[0], row[1], row[2] or 0.0
                    lines.append(f"- **[{s_type}]** {desc} _(vivacidade: {vividness:.2f})_\n")
                lines.append("\n")
        except Exception as e:
            logger.warning(f"⚠️ [AGENT PROFILE] Erro ao ler selves possíveis: {e}")

        # ── Métricas de Desenvolvimento ──────────────────────────────────
        try:
            from instance_config import ADMIN_USER_ID
            where, scope_params = scope("agent_development", "user_id = ?")
            cursor.execute(f"""
                SELECT phase, total_interactions,
                       self_awareness_score, moral_complexity_score,
                       emotional_depth_score, autonomy_score
                FROM agent_development
                WHERE {where}
            """, (ADMIN_USER_ID, *scope_params))
            dev = cursor.fetchone()
            if dev:
                has_content = True
                phase, total, sa, mc, ed, au = dev
                lines.append("## Fase de Desenvolvimento\n")
                lines.append(
                    f"Fase **{phase}** | Interações: {total}\n"
                    f"Autoconsciência: {sa:.3f} | Complexidade moral: {mc:.3f} | "
                    f"Profundidade emocional: {ed:.3f} | Autonomia: {au:.3f}\n\n"
                )
        except Exception as e:
            logger.warning(f"⚠️ [AGENT PROFILE] Erro ao ler métricas de desenvolvimento: {e}")

        with open(profile_path, "w", encoding="utf-8") as f:
            f.writelines(lines)

        char_count = sum(len(l) for l in lines)
        if has_content:
            logger.info(f"📄 [AGENT PROFILE] Arquivo gerado: data/agent/self_profile.md ({char_count} chars)")
        else:
            logger.info(
                "📄 [AGENT PROFILE] Perfil mínimo gerado (tabelas de identidade ainda vazias — "
                "aguardando consolidação)"
            )

    except Exception as e:
        logger.warning(f"⚠️ user_profile_writer: erro ao gerar self_profile.md do agente: {e}")
