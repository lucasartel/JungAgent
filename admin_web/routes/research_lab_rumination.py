"""Rumination dashboard and control handlers for legacy research lab routes."""
from typing import Dict, Optional

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

from admin_web.routes.research_lab_context import (
    UNSAFE_ADMIN_ENDPOINTS_ENABLED,
    get_db,
    internal_error_response,
    logger,
    templates,
)

async def jung_lab_dashboard(
    request: Request,
    admin: Dict = None
):
    """Dashboard do Sistema de Ruminação Cognitiva (Admin only)"""
    from instance_config import ADMIN_USER_ID
    from jung_rumination import RuminationEngine
    from admin_web.instance_selector import (
        effective_instance,
        instance_nav_context,
        resolve_selected_instance,
        strict_instance_clause,
    )
    import os

    db = get_db()
    selected = resolve_selected_instance(db, request, admin)
    instance = effective_instance(selected, db)
    rumination = RuminationEngine(db, agent_instance=instance)

    # C12c6: visibilidade pessoal fail-CLOSED do admin (C12c2/P1) —
    # Relation elegível ⇒ (relation_id IS NULL OR = R) + instância;
    # revogada/não verificável ⇒ 403 com sentinela canônica.
    cursor = db.conn.cursor()
    from core.db.legacy_exports import (
        _col_or_null,
        _table_columns,
        _tag_scope,
        scope_counts,
    )
    from core.db.relation_scope import (
        personal_scope_clause,
        resolve_personal_export_scope,
    )

    try:
        dash_scope = resolve_personal_export_scope(
            db, ADMIN_USER_ID, agent_instance=rumination._agent_instance()
        )
    except ValueError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    frag_sql, frag_params = personal_scope_clause(
        cursor, table="rumination_fragments", relation_id=dash_scope.relation_id,
        agent_instance=rumination._agent_instance(),
    )
    frag_strict, frag_strict_params = strict_instance_clause(
        cursor, "rumination_fragments", rumination._agent_instance()
    )
    tens_sql, tens_params = personal_scope_clause(
        cursor, table="rumination_tensions", relation_id=dash_scope.relation_id,
        agent_instance=rumination._agent_instance(),
    )
    tens_strict, tens_strict_params = strict_instance_clause(
        cursor, "rumination_tensions", rumination._agent_instance()
    )
    insi_sql, insi_params = personal_scope_clause(
        cursor, table="rumination_insights", relation_id=dash_scope.relation_id,
        agent_instance=rumination._agent_instance(),
    )
    insi_strict, insi_strict_params = strict_instance_clause(
        cursor, "rumination_insights", rumination._agent_instance()
    )
    frag_cols = _table_columns(cursor, "rumination_fragments")
    tens_cols = _table_columns(cursor, "rumination_tensions")
    insi_cols = _table_columns(cursor, "rumination_insights")
    frag_rel = _col_or_null(frag_cols, "relation_id")
    tens_rel = _col_or_null(tens_cols, "relation_id")
    insi_rel = _col_or_null(insi_cols, "relation_id")

    # Compute dashboard stats with the exact same instance + Relation scope as
    # the lists below (never bleed legacy NULL rows into non-default instances).
    def _count_where(table: str, where_sql: str, params: tuple, extra: str = ""):
        return int(cursor.execute(
            f"SELECT COUNT(*) FROM {table} WHERE user_id = ?{where_sql}{extra}",
            (ADMIN_USER_ID, *params),
        ).fetchone()[0] or 0)

    frag_where = f"{frag_sql}{frag_strict}"
    frag_where_params = (*frag_params, *frag_strict_params)
    tens_where = f"{tens_sql}{tens_strict}"
    tens_where_params = (*tens_params, *tens_strict_params)
    insi_where = f"{insi_sql}{insi_strict}"
    insi_where_params = (*insi_params, *insi_strict_params)

    stats = {
        "fragments_total": _count_where("rumination_fragments", frag_where, frag_where_params) if frag_cols else None,
        "fragments_unprocessed": (
            _count_where("rumination_fragments", frag_where, frag_where_params, " AND processed = 0")
            if "processed" in frag_cols else None
        ),
        "tensions_total": _count_where("rumination_tensions", tens_where, tens_where_params) if tens_cols else None,
        "tensions_open": (
            _count_where("rumination_tensions", tens_where, tens_where_params, " AND status = 'open'")
            if "status" in tens_cols else None
        ),
        "tensions_maturing": (
            _count_where("rumination_tensions", tens_where, tens_where_params, " AND status = 'maturing'")
            if "status" in tens_cols else None
        ),
        "tensions_ready": (
            _count_where("rumination_tensions", tens_where, tens_where_params, " AND status = 'ready_for_synthesis'")
            if "status" in tens_cols else None
        ),
        "insights_total": _count_where("rumination_insights", insi_where, insi_where_params) if insi_cols else None,
        "insights_ready": (
            _count_where("rumination_insights", insi_where, insi_where_params, " AND status = 'ready'")
            if "status" in insi_cols else None
        ),
        "insights_delivered": (
            _count_where("rumination_insights", insi_where, insi_where_params, " AND status = 'delivered'")
            if "status" in insi_cols else None
        ),
    }

    # Buscar últimos fragmentos (rotulados: NULL de relation_id não comprova
    # origem global — labeling C12c2).
    cursor.execute(f"""
        SELECT id, fragment_type, content, source_quote, emotional_weight,
               datetime(created_at, 'localtime') as created_at, {frag_rel}
        FROM rumination_fragments
        WHERE user_id = ?{frag_sql}{frag_strict}
        ORDER BY created_at DESC
        LIMIT 10
    """, (ADMIN_USER_ID, *frag_params, *frag_strict_params))
    fragments = _tag_scope([dict(row) for row in cursor.fetchall()])

    # Buscar tensões ativas
    cursor.execute(f"""
        SELECT id, tension_type, pole_a_content, pole_b_content,
               tension_description, intensity, maturity_score, status,
               datetime(first_detected_at, 'localtime') as created_at,
               datetime(last_revisited_at, 'localtime') as last_revisit, {tens_rel}
        FROM rumination_tensions
        WHERE user_id = ? AND status != 'archived'{tens_sql}{tens_strict}
        ORDER BY maturity_score DESC, first_detected_at DESC
        LIMIT 10
    """, (ADMIN_USER_ID, *tens_params, *tens_strict_params))
    tensions = _tag_scope([dict(row) for row in cursor.fetchall()])

    # Buscar insights (ready e delivered)
    cursor.execute(f"""
        SELECT id, symbol_content, question_content, full_message, depth_score, status,
               datetime(crystallized_at, 'localtime') as created_at,
               datetime(delivered_at, 'localtime') as delivered_at, {insi_rel}
        FROM rumination_insights
        WHERE user_id = ?{insi_sql}{insi_strict}
        ORDER BY crystallized_at DESC
        LIMIT 10
    """, (ADMIN_USER_ID, *insi_params, *insi_strict_params))
    insights = _tag_scope([dict(row) for row in cursor.fetchall()])

    scope_summary = {
        "fragments": scope_counts(fragments),
        "tensions": scope_counts(tensions),
        "insights": scope_counts(insights),
    }

    # Verificar se scheduler está rodando
    scheduler_running = os.path.exists("rumination_scheduler.pid")
    scheduler_pid = None
    if scheduler_running:
        try:
            with open("rumination_scheduler.pid", "r") as f:
                scheduler_pid = int(f.read().strip())
        except Exception as e:
            logger.warning(f"Erro ao ler rumination_scheduler.pid: {e}")
            scheduler_running = False

    nav = instance_nav_context(db, request, admin, explicit=selected or "")
    return templates.TemplateResponse(
        "jung_lab.html",
        {
            "request": request,
            "admin": admin,
            "stats": stats,
            "fragments": fragments,
            "tensions": tensions,
            "insights": insights,
            "scope_counts": scope_summary,
            "unsafe_admin_endpoints_enabled": UNSAFE_ADMIN_ENDPOINTS_ENABLED,
            "scheduler_running": scheduler_running,
            "scheduler_pid": scheduler_pid,
            "active_nav": "rumination",
            "agent_instance": rumination._agent_instance(),
            **nav,
        }
    )


async def run_manual_digest(
    request: Request,
    admin: Dict = None
):
    """Executa digestão manual do sistema de ruminação"""
    from instance_config import ADMIN_USER_ID
    from jung_rumination import RuminationEngine

    try:
        from admin_web.instance_selector import effective_instance, resolve_selected_instance
        from engines.instance_consciousness_scheduler import _InstanceDatabaseView

        db = get_db()
        selected = resolve_selected_instance(db, request, admin)
        instance = effective_instance(selected, db)
        scoped_db = _InstanceDatabaseView(db, instance) if selected else db
        rumination = RuminationEngine(scoped_db, agent_instance=instance)

        # Executar digestão
        digest_stats = rumination.digest(ADMIN_USER_ID)

        # Verificar se há insights para entregar
        delivered_id = rumination.check_and_deliver(ADMIN_USER_ID)

        # Obter estatísticas atualizadas
        stats = rumination.get_stats(ADMIN_USER_ID)

        return JSONResponse({
            "success": True,
            "agent_instance": instance,
            "digest_stats": digest_stats,
            "delivered_insight_id": delivered_id,
            "current_stats": stats,
            "message": "Digestão executada com sucesso"
        })

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"❌ Erro na digestão manual: {e}", exc_info=True)
        return internal_error_response("Erro ao executar digestão manual")


async def control_scheduler(
    action: str,
    admin: Dict = None
):
    """Controla o scheduler de ruminação (start/stop)"""
    import subprocess
    import os
    import signal
    import sys

    pid_file = "rumination_scheduler.pid"

    try:
        if action == "start":
            # Verificar se já está rodando
            if os.path.exists(pid_file):
                return JSONResponse({
                    "success": False,
                    "message": "Scheduler já está rodando"
                }, status_code=400)

            # Iniciar processo em background
            python_exe = sys.executable
            process = subprocess.Popen(
                [python_exe, "rumination_scheduler.py"],
                start_new_session=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL
            )

            # Salvar PID
            with open(pid_file, "w") as f:
                f.write(str(process.pid))

            return JSONResponse({
                "success": True,
                "pid": process.pid,
                "message": "Scheduler iniciado com sucesso"
            })

        elif action == "stop":
            # Verificar se está rodando
            if not os.path.exists(pid_file):
                return JSONResponse({
                    "success": False,
                    "message": "Scheduler não está rodando"
                }, status_code=400)

            # Ler PID e matar processo
            with open(pid_file, "r") as f:
                pid = int(f.read().strip())

            try:
                os.kill(pid, signal.SIGTERM)
                os.remove(pid_file)

                return JSONResponse({
                    "success": True,
                    "message": "Scheduler parado com sucesso"
                })
            except ProcessLookupError:
                # Processo já morreu, apenas remove PID file
                os.remove(pid_file)
                return JSONResponse({
                    "success": True,
                    "message": "Scheduler não estava rodando (PID file removido)"
                })

        else:
            return JSONResponse({
                "success": False,
                "message": f"Ação inválida: {action}"
            }, status_code=400)

    except Exception as e:
        logger.error(f"❌ Erro ao controlar scheduler: {e}", exc_info=True)
        return internal_error_response("Erro ao controlar scheduler")


async def diagnose_rumination(
    agent_instance: Optional[str] = None,
    admin: Dict = None
):
    """
    Diagnóstico completo do sistema de ruminação
    Verifica conversas, fragmentos, tensões e possíveis problemas
    """
    if not UNSAFE_ADMIN_ENDPOINTS_ENABLED:
        raise HTTPException(status_code=404, detail="Not found")

    from instance_config import ADMIN_USER_ID
    from jung_rumination import RuminationEngine

    try:
        db = get_db()
        instance = agent_instance
        if instance:
            from admin_web.instance_selector import resolve_selected_instance, strict_instance_clause

            instance = resolve_selected_instance(db, None, admin, explicit=instance)
        cursor = db.conn.cursor()

        # C12c6: quarentena legado nas leituras de conteúdo do diagnóstico.
        from core.db.relation_scope import legacy_quarantine_clause

        conv_sql, conv_params = legacy_quarantine_clause(
            cursor, table="conversations", agent_instance=instance
        )
        if instance:
            conv_strict, conv_strict_params = strict_instance_clause(
                cursor, "conversations", instance
            )
            conv_sql = f"{conv_sql}{conv_strict}"
            conv_params = [*conv_params, *conv_strict_params]

        diagnosis = {
            "admin_user_id": ADMIN_USER_ID,
            "conversations": {},
            "rumination_tables": {},
            "problems": [],
            "recommendations": []
        }

        # 1. VERIFICAR CONVERSAS
        cursor.execute(f'SELECT COUNT(*) FROM conversations WHERE 1=1{conv_sql}', conv_params)
        total_conversations = cursor.fetchone()[0]
        diagnosis["conversations"]["total"] = total_conversations

        cursor.execute(
            f'SELECT COUNT(*) FROM conversations WHERE user_id = ?{conv_sql}',
            (ADMIN_USER_ID, *conv_params),
        )
        admin_conversations = cursor.fetchone()[0]
        diagnosis["conversations"]["admin_total"] = admin_conversations

        if admin_conversations > 0:
            # Conversas por plataforma
            cursor.execute(f'''
                SELECT platform, COUNT(*) as count
                FROM conversations
                WHERE user_id = ?{conv_sql}
                GROUP BY platform
            ''', (ADMIN_USER_ID, *conv_params))
            diagnosis["conversations"]["by_platform"] = {
                row[0] or "NULL": row[1] for row in cursor.fetchall()
            }

            # Última conversa (mesma quarentena das contagens — P1 da
            # revisão do PR #50: last/recent_samples não podiam ficar só
            # filtrados por user_id)
            cursor.execute(f'''
                SELECT timestamp, platform, user_input
                FROM conversations
                WHERE user_id = ?{conv_sql}
                ORDER BY timestamp DESC
                LIMIT 1
            ''', (ADMIN_USER_ID, *conv_params))
            last = cursor.fetchone()
            if last:
                diagnosis["conversations"]["last"] = {
                    "timestamp": last[0],
                    "platform": last[1],
                    "preview": last[2][:100] if last[2] else None
                }

            # Últimas 5 conversas com plataforma (para debug)
            cursor.execute(f'''
                SELECT timestamp, platform, user_input
                FROM conversations
                WHERE user_id = ?{conv_sql}
                ORDER BY timestamp DESC
                LIMIT 5
            ''', (ADMIN_USER_ID, *conv_params))
            diagnosis["conversations"]["recent_samples"] = [
                {
                    "timestamp": row[0],
                    "platform": row[1],
                    "preview": row[2][:60] if row[2] else None
                }
                for row in cursor.fetchall()
            ]
        else:
            diagnosis["problems"].append({
                "severity": "CRITICAL",
                "issue": "Não há conversas do admin no banco de dados",
                "details": f"User ID configurado: {ADMIN_USER_ID}"
            })
            diagnosis["recommendations"].append({
                "action": "Verificar se o bot está rodando e recebendo mensagens",
                "steps": [
                    "1. Enviar mensagem de teste no Telegram",
                    "2. Verificar logs do Railway para erros",
                    f"3. Confirmar que seu Telegram ID é: {ADMIN_USER_ID}",
                    "4. Verificar se o bot está salvando conversas corretamente"
                ]
            })

        # 2. VERIFICAR TABELAS DE RUMINAÇÃO
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE '%rumination%'")
        # C12c6: whitelist literal (mesma lista de research_lab_debug) —
        # nomes vindos do sqlite_master nunca entram em f-string sem checagem.
        allowed_rumination_tables = (
            "rumination_fragments",
            "rumination_tensions",
            "rumination_insights",
            "rumination_log",
        )
        tables = [
            row[0]
            for row in cursor.fetchall()
            if row[0] in allowed_rumination_tables
        ]

        if not tables:
            diagnosis["problems"].append({
                "severity": "HIGH",
                "issue": "Tabelas de ruminação não existem",
                "details": "As tabelas deveriam ser criadas automaticamente"
            })
            diagnosis["recommendations"].append({
                "action": "Reiniciar o serviço web para criar as tabelas",
                "steps": [
                    "1. Fazer deploy no Railway",
                    "2. Aguardar inicialização completa",
                    "3. Acessar /admin/jung-lab novamente"
                ]
            })
        else:
            diagnosis["rumination_tables"]["found"] = tables

            for table in tables:
                table_sql, table_params = legacy_quarantine_clause(
                    cursor, table=table, agent_instance=instance
                )
                if instance:
                    table_strict, table_strict_params = strict_instance_clause(
                        cursor, table, instance
                    )
                    table_sql = f"{table_sql}{table_strict}"
                    table_params = [*table_params, *table_strict_params]
                cursor.execute(
                    f'SELECT COUNT(*) FROM {table} WHERE user_id = ?{table_sql}',
                    (ADMIN_USER_ID, *table_params),
                )
                count = cursor.fetchone()[0]
                diagnosis["rumination_tables"][table] = {
                    "count": count
                }

                if count > 0:
                    # Get sample
                    cursor.execute(
                        f'SELECT * FROM {table} WHERE user_id = ?{table_sql} LIMIT 1',
                        (ADMIN_USER_ID, *table_params),
                    )
                    diagnosis["rumination_tables"][table]["has_data"] = True

            # Verificar problemas específicos
            frag_count = diagnosis["rumination_tables"].get("rumination_fragments", {}).get("count", 0)
            tension_count = diagnosis["rumination_tables"].get("rumination_tensions", {}).get("count", 0)

            if admin_conversations > 0 and frag_count == 0:
                # Verificar se tem conversas telegram
                cursor.execute(f'''
                    SELECT COUNT(*) FROM conversations
                    WHERE user_id = ? AND platform = 'telegram'{conv_sql}
                ''', (ADMIN_USER_ID, *conv_params))
                telegram_count = cursor.fetchone()[0]

                if telegram_count == 0:
                    diagnosis["problems"].append({
                        "severity": "HIGH",
                        "issue": "Há conversas mas NENHUMA tem platform='telegram'",
                        "details": f"Hook de ruminação só processa platform='telegram'. Conversas: {admin_conversations}, Telegram: {telegram_count}"
                    })
                    diagnosis["recommendations"].append({
                        "action": "FIX: Atualizar conversas antigas para platform='telegram'",
                        "steps": [
                            f"1. Executar SQL: UPDATE conversations SET platform='telegram' WHERE user_id='{ADMIN_USER_ID}' AND (platform IS NULL OR platform != 'telegram')",
                            "2. Enviar nova mensagem no Telegram",
                            "3. Verificar se agora cria fragmentos"
                        ]
                    })
                else:
                    diagnosis["problems"].append({
                        "severity": "HIGH",
                        "issue": "Há conversas mas não há fragmentos",
                        "details": f"O hook de ruminação pode não estar sendo chamado ou a LLM não está extraindo fragmentos. Telegram: {telegram_count}/{admin_conversations}"
                    })
                    diagnosis["recommendations"].append({
                        "action": "Verificar logs do bot para erros no hook de ruminação",
                        "steps": [
                            "1. Verificar logs Railway para warnings: '⚠️ Erro no hook de ruminação'",
                            "2. Verificar se há mensagem '🧠 Ruminação: Ingestão executada' nos logs",
                            "3. Testar enviar nova mensagem e verificar se cria fragmentos"
                        ]
                    })

            if frag_count > 0 and tension_count == 0:
                diagnosis["problems"].append({
                    "severity": "MEDIUM",
                    "issue": "Há fragmentos mas não há tensões",
                    "details": f"Com {frag_count} fragmentos, deveria haver pelo menos algumas tensões detectadas"
                })
                diagnosis["recommendations"].append({
                    "action": "Verificar detecção de tensões",
                    "steps": [
                        "1. Enviar mais mensagens com temas contraditórios",
                        "2. Verificar logs da LLM durante detecção",
                        f"3. Considerar que pode precisar de mais fragmentos (atual: {frag_count})"
                    ]
                })

        # 3. STATUS GERAL
        if len(diagnosis["problems"]) == 0:
            if admin_conversations > 0:
                diagnosis["status"] = "OK"
                diagnosis["message"] = "Sistema funcionando corretamente"
            else:
                diagnosis["status"] = "NO_DATA"
                diagnosis["message"] = "Sistema pronto mas sem dados para processar"
        else:
            diagnosis["status"] = "ERROR"
            diagnosis["message"] = f"Encontrados {len(diagnosis['problems'])} problemas"

        return JSONResponse(diagnosis)

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"❌ Erro no diagnóstico: {e}", exc_info=True)
        return JSONResponse({
            "status": "ERROR",
            "error": str(e),
            "problems": [{
                "severity": "CRITICAL",
                "issue": "Erro ao executar diagnóstico",
                "details": str(e)
            }]
        }, status_code=500)
