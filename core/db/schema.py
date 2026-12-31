from __future__ import annotations

import logging
import sqlite3

logger = logging.getLogger(__name__)


class SchemaDatabaseMixin:
    def _init_sqlite_schema(self):
        """Cria schema SQLite completo"""
        cursor = self.conn.cursor()
        
        # ========== USUÃRIOS ==========
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id TEXT PRIMARY KEY,
                user_name TEXT NOT NULL,
                first_name TEXT,
                last_name TEXT,
                registration_date DATETIME DEFAULT CURRENT_TIMESTAMP,
                total_sessions INTEGER DEFAULT 1,
                last_seen DATETIME DEFAULT CURRENT_TIMESTAMP,
                platform TEXT DEFAULT 'telegram',
                platform_id TEXT,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)
        
        # ========== CONVERSAS (METADADOS) ==========
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS conversations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                user_name TEXT NOT NULL,
                session_id TEXT,
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
                
                -- ConteÃºdo
                user_input TEXT NOT NULL,
                ai_response TEXT NOT NULL,
                
                -- AnÃ¡lise arquetÃ­pica
                archetype_analyses TEXT,
                detected_conflicts TEXT,
                
                -- MÃ©tricas
                tension_level REAL DEFAULT 0.0,
                affective_charge REAL DEFAULT 0.0,
                existential_depth REAL DEFAULT 0.0,
                intensity_level INTEGER DEFAULT 5,
                complexity TEXT DEFAULT 'medium',
                
                -- ExtraÃ§Ã£o
                keywords TEXT,
                
                -- Linking ChromaDB
                chroma_id TEXT UNIQUE,
                
                platform TEXT DEFAULT 'telegram',
                
                FOREIGN KEY (user_id) REFERENCES users(user_id)
            )
        """)
        
        # Relation binding is additive so existing conversation history remains readable.
        try:
            cursor.execute("ALTER TABLE conversations ADD COLUMN relation_id TEXT")
        except sqlite3.OperationalError as exc:
            if "duplicate column name" not in str(exc).lower():
                logger.warning("Could not add conversations.relation_id: %s", exc)
        try:
            cursor.execute("ALTER TABLE conversations ADD COLUMN agent_instance TEXT")
        except sqlite3.OperationalError as exc:
            if "duplicate column name" not in str(exc).lower():
                logger.warning("Could not add conversations.agent_instance: %s", exc)
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_conversations_cognitive_scope "
            "ON conversations(agent_instance, relation_id, user_id, timestamp DESC)"
        )

        # ========== FATOS ESTRUTURADOS ==========
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS user_facts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                
                -- CategorizaÃ§Ã£o
                fact_category TEXT NOT NULL,
                fact_subcategory TEXT,
                
                -- ConteÃºdo
                fact_key TEXT NOT NULL,
                fact_value TEXT NOT NULL,
                
                -- Rastreabilidade
                first_mentioned_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                last_updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                source_conversation_id INTEGER,
                confidence REAL DEFAULT 1.0,
                
                -- Versionamento
                version INTEGER DEFAULT 1,
                is_current BOOLEAN DEFAULT 1,
                
                FOREIGN KEY (user_id) REFERENCES users(user_id),
                FOREIGN KEY (source_conversation_id) REFERENCES conversations(id)
            )
        """)
        
        # ========== PADRÃ•ES DETECTADOS ==========
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS user_patterns (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                
                pattern_type TEXT NOT NULL,
                pattern_name TEXT NOT NULL,
                pattern_description TEXT,
                
                frequency_count INTEGER DEFAULT 1,
                first_detected_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                last_occurrence_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                
                supporting_conversation_ids TEXT,
                confidence_score REAL DEFAULT 0.5,
                
                FOREIGN KEY (user_id) REFERENCES users(user_id)
            )
        """)
        
        # ========== MARCOS DO USUÃRIO ==========
        # R1a-2 (F-1) — APOSENTADA. Sem produtor e sem consumidor em todo o
        # repositorio (o INSERT de marcos do agente e em `milestones`, usada
        # por agent_development). Mantida apenas por compatibilidade de schema:
        # nao ha DROP no projeto. NAO criar produtor aqui sem decisao nova do
        # mantenedor — a decisao vigente deste corte e aposentar.
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS user_milestones (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                agent_instance TEXT,
                relation_id TEXT,
                ownership_class TEXT NOT NULL DEFAULT 'legacy_unscoped',
                provenance_json TEXT NOT NULL DEFAULT '{}',
                
                milestone_type TEXT NOT NULL,
                milestone_title TEXT NOT NULL,
                milestone_description TEXT,
                
                achieved_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                related_conversation_id INTEGER,
                
                before_state TEXT,
                after_state TEXT,
                
                FOREIGN KEY (user_id) REFERENCES users(user_id),
                FOREIGN KEY (related_conversation_id) REFERENCES conversations(id)
            )
        """)
        
        # ========== CONFLITOS ARQUETÃPICOS ==========
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS archetype_conflicts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                conversation_id INTEGER,
                
                archetype1 TEXT NOT NULL,
                archetype2 TEXT NOT NULL,
                conflict_type TEXT,
                tension_level REAL,
                description TEXT,
                
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
                
                FOREIGN KEY (user_id) REFERENCES users(user_id),
                FOREIGN KEY (conversation_id) REFERENCES conversations(id)
            )
        """)
        
        # ========== DESENVOLVIMENTO DO AGENTE ==========
        # MigraÃ§Ã£o: Verificar se tabela precisa ser recriada com user_id
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='agent_development'")
        table_exists = cursor.fetchone() is not None

        if table_exists:
            # Verificar se coluna user_id existe
            cursor.execute("PRAGMA table_info(agent_development)")
            columns = [row[1] for row in cursor.fetchall()]

            if 'user_id' not in columns:
                logger.warning("âš ï¸ Migrando agent_development para nova estrutura com user_id...")

                # 1. Salvar dados antigos
                cursor.execute("SELECT * FROM agent_development WHERE id = 1")
                old_data = cursor.fetchone()

                # 2. Dropar tabela antiga
                cursor.execute("DROP TABLE IF EXISTS agent_development")

                # 3. Criar nova tabela
                cursor.execute("""
                    CREATE TABLE agent_development (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        user_id TEXT NOT NULL,

                        phase INTEGER DEFAULT 1,
                        total_interactions INTEGER DEFAULT 0,

                        self_awareness_score REAL DEFAULT 0.0,
                        moral_complexity_score REAL DEFAULT 0.0,
                        emotional_depth_score REAL DEFAULT 0.0,
                        autonomy_score REAL DEFAULT 0.0,

                        depth_level REAL DEFAULT 0.0,
                        autonomy_level REAL DEFAULT 0.0,

                        last_updated DATETIME DEFAULT CURRENT_TIMESTAMP,

                        FOREIGN KEY (user_id) REFERENCES users(user_id)
                    )
                """)

                # 4. Migrar dados para todos os usuÃ¡rios existentes
                if old_data:
                    cursor.execute("SELECT user_id FROM users")
                    users = cursor.fetchall()

                    for user_row in users:
                        user_id = user_row[0]
                        cursor.execute("""
                            INSERT INTO agent_development
                            (user_id, phase, total_interactions, self_awareness_score,
                             moral_complexity_score, emotional_depth_score, autonomy_score,
                             depth_level, autonomy_level, last_updated)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """, (
                            user_id,
                            old_data[1] if len(old_data) > 1 else 1,  # phase
                            old_data[2] if len(old_data) > 2 else 0,  # total_interactions
                            old_data[3] if len(old_data) > 3 else 0.0,  # self_awareness_score
                            old_data[4] if len(old_data) > 4 else 0.0,  # moral_complexity_score
                            old_data[5] if len(old_data) > 5 else 0.0,  # emotional_depth_score
                            old_data[6] if len(old_data) > 6 else 0.0,  # autonomy_score
                            old_data[7] if len(old_data) > 7 else 0.0,  # depth_level
                            old_data[8] if len(old_data) > 8 else 0.0,  # autonomy_level
                            old_data[9] if len(old_data) > 9 else 'CURRENT_TIMESTAMP'  # last_updated
                        ))

                    logger.info(f"âœ… Migrados dados de agent_development para {len(users)} usuÃ¡rios")

                self.conn.commit()
        else:
            # Tabela nÃ£o existe, criar nova estrutura
            cursor.execute("""
                CREATE TABLE agent_development (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL,

                    phase INTEGER DEFAULT 1,
                    total_interactions INTEGER DEFAULT 0,

                    self_awareness_score REAL DEFAULT 0.0,
                    moral_complexity_score REAL DEFAULT 0.0,
                    emotional_depth_score REAL DEFAULT 0.0,
                    autonomy_score REAL DEFAULT 0.0,

                    depth_level REAL DEFAULT 0.0,
                    autonomy_level REAL DEFAULT 0.0,

                    last_updated DATETIME DEFAULT CURRENT_TIMESTAMP,

                    FOREIGN KEY (user_id) REFERENCES users(user_id)
                )
            """)

        # Criar Ã­ndice Ãºnico para garantir um registro por usuÃ¡rio
        cursor.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS idx_agent_dev_user
            ON agent_development(user_id)
        """)
        
        # ========== MILESTONES DO AGENTE ==========
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS milestones (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                
                milestone_type TEXT NOT NULL,
                description TEXT,
                phase INTEGER,
                interaction_count INTEGER,
                
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)
        
        # ========== ANÃLISES COMPLETAS ==========
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS full_analyses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                user_name TEXT NOT NULL,

                mbti TEXT,
                dominant_archetypes TEXT,
                phase INTEGER DEFAULT 1,
                full_analysis TEXT,

                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
                platform TEXT DEFAULT 'telegram',

                FOREIGN KEY (user_id) REFERENCES users(user_id)
            )
        """)

        # ========== SONHOS DO AGENTE (MOTOR ONÃRICO) ==========
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS agent_dreams (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                agent_instance TEXT,
                ownership_class TEXT NOT NULL DEFAULT 'legacy_unscoped',
                origin_class TEXT NOT NULL DEFAULT 'legacy_unscoped',
                origin_relation_id TEXT,
                origin_participant_user_id TEXT,
                source_refs_json TEXT NOT NULL DEFAULT '[]',
                provenance_json TEXT NOT NULL DEFAULT '{}',
                
                dream_content TEXT NOT NULL,
                symbolic_theme TEXT,
                extracted_insight TEXT,
                regulatory_function TEXT,
                compensated_attitude TEXT,
                dream_mood TEXT,
                
                status TEXT DEFAULT 'pending', -- 'pending', 'faded', 'delivered'
                
                image_url TEXT,
                image_prompt TEXT,
                image_provider TEXT,
                image_model TEXT,
                image_status TEXT,
                image_raw_response_json TEXT,

                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                delivered_at DATETIME,
                
                FOREIGN KEY (user_id) REFERENCES users(user_id)
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS agent_hobby_artifacts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                agent_instance TEXT,
                relation_id TEXT,
                scope_kind TEXT NOT NULL DEFAULT 'global',
                cycle_id TEXT,
                title TEXT,
                summary TEXT,
                image_prompt TEXT,
                image_url TEXT,
                provider TEXT DEFAULT 'minimax',
                status TEXT DEFAULT 'generated',
                critique_summary TEXT,
                critique_json TEXT,
                evaluation_model TEXT,
                evaluated_at DATETIME,
                inspirations_json TEXT,
                raw_response_json TEXT,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,

                FOREIGN KEY (user_id) REFERENCES users(user_id)
            )
        """)

        # Auto-migraÃ§Ã£o para bancos antigos
        try:
            cursor.execute("ALTER TABLE agent_dreams ADD COLUMN image_url TEXT;")
        except sqlite3.OperationalError:
            pass # Coluna jÃ¡ existe
            
        try:
            cursor.execute("ALTER TABLE agent_dreams ADD COLUMN image_prompt TEXT;")
        except sqlite3.OperationalError:
            pass # Coluna jÃ¡ existe

        for column_name, column_type in (
            ("regulatory_function", "TEXT"),
            ("compensated_attitude", "TEXT"),
            ("dream_mood", "TEXT"),
            ("image_provider", "TEXT"),
            ("image_model", "TEXT"),
            ("image_status", "TEXT"),
            ("image_raw_response_json", "TEXT"),
            ("agent_instance", "TEXT"),
            ("ownership_class", "TEXT NOT NULL DEFAULT 'legacy_unscoped'"),
            ("origin_class", "TEXT NOT NULL DEFAULT 'legacy_unscoped'"),
            ("origin_relation_id", "TEXT"),
            ("origin_participant_user_id", "TEXT"),
            ("source_refs_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("provenance_json", "TEXT NOT NULL DEFAULT '{}'"),
        ):
            try:
                cursor.execute(f"ALTER TABLE agent_dreams ADD COLUMN {column_name} {column_type};")
            except sqlite3.OperationalError:
                pass

        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_agent_dreams_cognitive_scope "
            "ON agent_dreams(agent_instance, origin_class, origin_relation_id, created_at DESC)"
        )

        try:
            cursor.execute("ALTER TABLE agent_hobby_artifacts ADD COLUMN critique_summary TEXT;")
        except sqlite3.OperationalError:
            pass

        try:
            cursor.execute("ALTER TABLE agent_hobby_artifacts ADD COLUMN critique_json TEXT;")
        except sqlite3.OperationalError:
            pass

        try:
            cursor.execute("ALTER TABLE agent_hobby_artifacts ADD COLUMN evaluation_model TEXT;")
        except sqlite3.OperationalError:
            pass

        try:
            cursor.execute("ALTER TABLE agent_hobby_artifacts ADD COLUMN evaluated_at DATETIME;")
        except sqlite3.OperationalError:
            pass

        # ========== PESQUISA AUTÃ”NOMA (Caminho Extrovertido) ==========
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS external_research (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                agent_instance TEXT,
                ownership_class TEXT NOT NULL DEFAULT 'legacy_unscoped',
                origin_class TEXT NOT NULL DEFAULT 'legacy_unscoped',
                origin_relation_id TEXT,
                origin_participant_user_id TEXT,
                source_refs_json TEXT NOT NULL DEFAULT '[]',
                provenance_json TEXT NOT NULL DEFAULT '{}',
                
                topic TEXT NOT NULL,
                source_url TEXT,
                raw_excerpt TEXT,
                synthesized_insight TEXT,
                trigger_reason TEXT,
                research_lens TEXT,
                private_trigger_json TEXT,
                public_finding TEXT,
                finding_scope TEXT NOT NULL DEFAULT 'quarantined',
                
                status TEXT DEFAULT 'active', -- 'active', 'archived'
                
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                
                FOREIGN KEY (user_id) REFERENCES users(user_id)
            )
        """)

        for column_name, column_type in (
            ("status", "TEXT DEFAULT 'active'"),
            ("raw_excerpt", "TEXT"),
            ("source_url", "TEXT"),
            ("trigger_reason", "TEXT"),
            ("research_lens", "TEXT"),
            ("agent_instance", "TEXT"),
            ("ownership_class", "TEXT NOT NULL DEFAULT 'legacy_unscoped'"),
            ("origin_class", "TEXT NOT NULL DEFAULT 'legacy_unscoped'"),
            ("origin_relation_id", "TEXT"),
            ("origin_participant_user_id", "TEXT"),
            ("source_refs_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("provenance_json", "TEXT NOT NULL DEFAULT '{}'"),
            ("private_trigger_json", "TEXT"),
            ("public_finding", "TEXT"),
            ("finding_scope", "TEXT NOT NULL DEFAULT 'quarantined'"),
        ):
            try:
                cursor.execute(f"ALTER TABLE external_research ADD COLUMN {column_name} {column_type};")
            except sqlite3.OperationalError:
                pass

        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_external_research_cognitive_scope "
            "ON external_research(agent_instance, origin_relation_id, finding_scope, status, created_at DESC)"
        )

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS scholar_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                agent_instance TEXT,
                ownership_class TEXT NOT NULL DEFAULT 'legacy_unscoped',
                origin_class TEXT NOT NULL DEFAULT 'legacy_unscoped',
                origin_relation_id TEXT,
                origin_participant_user_id TEXT,
                source_refs_json TEXT NOT NULL DEFAULT '[]',
                provenance_json TEXT NOT NULL DEFAULT '{}',
                trigger_source TEXT DEFAULT 'unknown',
                status TEXT NOT NULL,
                topic TEXT,
                history_excerpt TEXT,
                result_summary TEXT,
                error_message TEXT,
                article_chars INTEGER DEFAULT 0,
                research_id INTEGER,
                started_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                finished_at DATETIME,
                FOREIGN KEY (user_id) REFERENCES users(user_id),
                FOREIGN KEY (research_id) REFERENCES external_research(id)
            )
        """)

        for column_name, column_type in (
            ("agent_instance", "TEXT"),
            ("ownership_class", "TEXT NOT NULL DEFAULT 'legacy_unscoped'"),
            ("origin_class", "TEXT NOT NULL DEFAULT 'legacy_unscoped'"),
            ("origin_relation_id", "TEXT"),
            ("origin_participant_user_id", "TEXT"),
            ("source_refs_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("provenance_json", "TEXT NOT NULL DEFAULT '{}'"),
        ):
            try:
                cursor.execute(f"ALTER TABLE scholar_runs ADD COLUMN {column_name} {column_type};")
            except sqlite3.OperationalError:
                pass

        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_scholar_runs_cognitive_scope "
            "ON scholar_runs(agent_instance, origin_relation_id, status, started_at DESC)"
        )

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS agent_will_states (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                cycle_id TEXT NOT NULL,
                phase TEXT NOT NULL,
                trigger_source TEXT DEFAULT 'unknown',
                status TEXT DEFAULT 'generated',
                saber_score REAL DEFAULT 0.34,
                relacionar_score REAL DEFAULT 0.33,
                expressar_score REAL DEFAULT 0.33,
                dominant_will TEXT,
                secondary_will TEXT,
                constrained_will TEXT,
                will_conflict TEXT,
                attention_bias_note TEXT,
                daily_text TEXT,
                source_summary_json TEXT,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users(user_id)
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS agent_will_message_signals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                conversation_id INTEGER,
                cycle_id TEXT NOT NULL,
                phase TEXT DEFAULT 'conversation',
                source TEXT DEFAULT 'conversation',
                saber_delta REAL DEFAULT 0.34,
                relacionar_delta REAL DEFAULT 0.33,
                expressar_delta REAL DEFAULT 0.33,
                dominant_signal TEXT,
                signal_summary TEXT,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users(user_id),
                FOREIGN KEY (conversation_id) REFERENCES conversations(id)
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS agent_will_pressure_state (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                cycle_id TEXT NOT NULL,
                saber_pressure REAL DEFAULT 0,
                relacionar_pressure REAL DEFAULT 0,
                expressar_pressure REAL DEFAULT 0,
                dominant_pressure TEXT,
                threshold_crossed BOOLEAN DEFAULT 0,
                refractory_until_saber DATETIME,
                refractory_until_relacionar DATETIME,
                refractory_until_expressar DATETIME,
                last_release_will TEXT,
                last_release_at DATETIME,
                last_action_status TEXT,
                last_action_summary TEXT,
                source_markers_json TEXT,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users(user_id)
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS agent_will_pulse_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                cycle_id TEXT NOT NULL,
                trigger_source TEXT DEFAULT 'will_pulse',
                saber_pressure REAL DEFAULT 0,
                relacionar_pressure REAL DEFAULT 0,
                expressar_pressure REAL DEFAULT 0,
                winning_will TEXT,
                decision_reason TEXT,
                action_attempted TEXT,
                action_summary TEXT,
                status TEXT DEFAULT 'no_action',
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users(user_id)
            )
        """)

        # ========== ANÃLISES PSICOMÃ‰TRICAS (RH) ==========
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS user_psychometrics (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                agent_instance TEXT,
                relation_id TEXT,
                ownership_class TEXT NOT NULL DEFAULT 'legacy_unscoped',
                provenance_json TEXT NOT NULL DEFAULT '{}',
                version INTEGER DEFAULT 1,

                -- Big Five (OCEAN) - scores 0-100
                openness_score INTEGER,
                openness_level TEXT,
                openness_description TEXT,

                conscientiousness_score INTEGER,
                conscientiousness_level TEXT,
                conscientiousness_description TEXT,

                extraversion_score INTEGER,
                extraversion_level TEXT,
                extraversion_description TEXT,

                agreeableness_score INTEGER,
                agreeableness_level TEXT,
                agreeableness_description TEXT,

                neuroticism_score INTEGER,
                neuroticism_level TEXT,
                neuroticism_description TEXT,

                big_five_confidence INTEGER,
                big_five_interpretation TEXT,

                -- InteligÃªncia Emocional (EQ) - scores 0-100
                eq_self_awareness INTEGER,
                eq_self_management INTEGER,
                eq_social_awareness INTEGER,
                eq_relationship_management INTEGER,
                eq_overall INTEGER,
                eq_leadership_potential TEXT,
                eq_details TEXT,

                -- Estilos de Aprendizagem (VARK) - scores 0-100
                vark_visual INTEGER,
                vark_auditory INTEGER,
                vark_reading INTEGER,
                vark_kinesthetic INTEGER,
                vark_dominant TEXT,
                vark_recommended_training TEXT,

                -- Valores Pessoais (Schwartz) - JSON
                schwartz_values TEXT,
                schwartz_top_3 TEXT,
                schwartz_cultural_fit TEXT,
                schwartz_retention_risk TEXT,

                -- Resumo Executivo
                executive_summary TEXT,

                -- Metadados
                analysis_date DATETIME DEFAULT CURRENT_TIMESTAMP,
                conversations_analyzed INTEGER,
                last_updated DATETIME DEFAULT CURRENT_TIMESTAMP,

                FOREIGN KEY (user_id) REFERENCES users(user_id)
            )
        """)

        # ========== LACUNAS DE CONHECIMENTO (CARÃŠNCIA DE SABERES) ==========
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS knowledge_gaps (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                agent_instance TEXT,
                ownership_class TEXT NOT NULL DEFAULT 'legacy_unscoped',
                origin_class TEXT NOT NULL DEFAULT 'legacy_unscoped',
                origin_relation_id TEXT,
                origin_participant_user_id TEXT,
                source_refs_json TEXT NOT NULL DEFAULT '[]',
                provenance_json TEXT NOT NULL DEFAULT '{}',
                
                topic TEXT NOT NULL,
                the_gap TEXT NOT NULL,
                importance_score REAL DEFAULT 0.5,
                source_origin TEXT,
                knowledge_kind TEXT,
                target_area TEXT,
                target_scope TEXT,
                focus_terms_json TEXT,
                source_reason TEXT,
                public_question TEXT,
                private_trigger_json TEXT,
                
                status TEXT DEFAULT 'open',
                closure_summary TEXT,
                closure_journal_entry TEXT,
                closure_source_type TEXT,
                closure_source_id TEXT,
                closure_evidence_json TEXT,
                
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                resolved_at DATETIME,
                
                FOREIGN KEY (user_id) REFERENCES users(user_id)
            )
        """)

        for column_def in [
            "source_origin TEXT",
            "knowledge_kind TEXT",
            "target_area TEXT",
            "target_scope TEXT",
            "focus_terms_json TEXT",
            "source_reason TEXT",
            "closure_summary TEXT",
            "closure_journal_entry TEXT",
            "closure_source_type TEXT",
            "closure_source_id TEXT",
            "closure_evidence_json TEXT",
            "agent_instance TEXT",
            "ownership_class TEXT NOT NULL DEFAULT 'legacy_unscoped'",
            "origin_class TEXT NOT NULL DEFAULT 'legacy_unscoped'",
            "origin_relation_id TEXT",
            "origin_participant_user_id TEXT",
            "source_refs_json TEXT NOT NULL DEFAULT '[]'",
            "provenance_json TEXT NOT NULL DEFAULT '{}'",
            "public_question TEXT",
            "private_trigger_json TEXT",
            # R1a-4: proveniencia (origem) distinta de propriedade.
            # NULL = nao registrado — linhas historicas ficam como estao (sem
            # backfill). Uma ESCRITA NOVA com origem indeterminada tambem
            # nasce NULL, mas e distinguida por provenance_json.origin_indeterminate.
            "source_kind TEXT",
            # R1a-4: chave de identidade normalizada (dedup). NULL nas linhas
            # historicas: o dedup vale entre escritas posteriores ao corte.
            "dedup_key TEXT",
            # Contagem de observacoes: NULL = nao contado (legado), 1 = primeira
            # observacao. Recorrencia NUNCA prova descoberta nem eleva confianca.
            "observation_count INTEGER",
            "last_observed_at DATETIME",
            # R1a-4: quarentena de PROVENIENCIA. Escrita nova sem produtor
            # validado fica bloqueada para consumo ate ser classificada;
            # linhas historicas nascem 0 (legado nao e proveniencia
            # indeterminada — situacoes diferentes).
            "origin_quarantined INTEGER NOT NULL DEFAULT 0",
        ]:
            try:
                cursor.execute(f"ALTER TABLE knowledge_gaps ADD COLUMN {column_def}")
            except sqlite3.OperationalError:
                pass

        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_knowledge_gaps_cognitive_scope "
            "ON knowledge_gaps(agent_instance, origin_relation_id, origin_class, status, importance_score DESC)"
        )
        # R1a-4: idempotencia garantida pelo proprio SQLite, entre conexoes e
        # processos. O ``dedup_key`` carrega o escopo completo, entao a
        # restricao NAO funde Relations/participantes diferentes. Linhas
        # historicas tem dedup_key NULL e o UNIQUE do SQLite considera NULLs
        # distintos — o historico e preservado.
        cursor.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_knowledge_gaps_dedup "
            "ON knowledge_gaps(agent_instance, dedup_key)"
        )

        # ========== QUESTOES CANDIDATAS (Complemento R1 — fronteira 1) ==========
        # Additive: estende knowledge_gaps (nao cria um quarto sistema de
        # memoria). ``question_kind``/``question_version`` sao classificador
        # e contador (audit-safe no expurgo); os demais conteuem material
        # privado e estao em _ERASE_FIELDS. NULL = linha nao registrada
        # neste complemento (legado permanece legado, sem backfill).
        # Escrita: core/db/knowledge_questions.py (modo observacao).
        for column_def in [
            "question_kind TEXT",
            "question_state TEXT",
            "question_version INTEGER",
            "question_interpretation_json TEXT",
            "relevance_justification TEXT",
            "linked_unit_ids TEXT",
            "question_support_json TEXT",
            "question_state_reason TEXT",
        ]:
            try:
                cursor.execute(f"ALTER TABLE knowledge_gaps ADD COLUMN {column_def}")
            except sqlite3.OperationalError:
                pass

        # Historico de revisoes das questoes (derivado da lacuna): apagado
        # inteiro com a Relation no expurgo (_ERASE_DELETE_TABLES), como as
        # demais projecoes derivadas.
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS knowledge_gap_revisions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                gap_id INTEGER NOT NULL,
                agent_instance TEXT,
                origin_relation_id TEXT,
                question_version INTEGER,
                question_state TEXT,
                change_kind TEXT,
                reason TEXT,
                snapshot_json TEXT,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_knowledge_gap_revisions_gap "
            "ON knowledge_gap_revisions(gap_id, question_version)"
        )

        # R1c (lado de questoes do Complemento R1): projecao derivada do
        # vinculo questao<->unidade, com versao carimbada e estado do
        # suporte. O canonico continua sendo
        # ``knowledge_gaps.linked_unit_ids``; a linha e APAGADA com a
        # Relation no expurgo (``_ERASE_DELETE_TABLES``). Escrita:
        # ``core/db/knowledge_question_links.py``.
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS knowledge_question_unit_links (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                gap_id INTEGER NOT NULL,
                unit_id INTEGER NOT NULL,
                agent_instance TEXT,
                origin_relation_id TEXT,
                pinned_content_version INTEGER,
                unit_content_version INTEGER,
                unit_status TEXT,
                link_state TEXT NOT NULL,
                stale_reason TEXT,
                superseded_by INTEGER,
                linked_at DATETIME,
                refreshed_at DATETIME
            )
        """)
        cursor.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_knowledge_question_unit_links "
            "ON knowledge_question_unit_links(gap_id, unit_id)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_knowledge_question_unit_links_scope "
            "ON knowledge_question_unit_links(agent_instance, origin_relation_id)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_knowledge_question_unit_links_unit "
            "ON knowledge_question_unit_links(unit_id)"
        )

        # ========== UNIDADES DE CONHECIMENTO (R1b — consolidacao conceitual) ==========
        # Registro canonico da consolidacao: cada unidade tem identidade,
        # versao, escopo de propriedade, proveniencia e estado epistemico.
        # A escrita e gateada em core/db/knowledge_units.py (ancoras
        # verificaveis, admissao F-5 para global, revisao para
        # validated_synthesis); este CREATE so define o armazenamento.
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS knowledge_units (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                unit_key TEXT NOT NULL,
                content TEXT NOT NULL,
                unit_kind TEXT NOT NULL,
                content_version INTEGER NOT NULL DEFAULT 1,
                status TEXT NOT NULL DEFAULT 'active',
                epistemic_status TEXT NOT NULL,
                agent_instance TEXT NOT NULL,
                ownership_class TEXT NOT NULL,
                origin_class TEXT NOT NULL,
                origin_relation_id TEXT,
                origin_participant_user_id TEXT,
                source_kind TEXT NOT NULL,
                source_refs_json TEXT NOT NULL DEFAULT '[]',
                provenance_json TEXT NOT NULL DEFAULT '{}',
                origin_quarantined INTEGER NOT NULL DEFAULT 0,
                observation_count INTEGER NOT NULL DEFAULT 1,
                last_observed_at DATETIME,
                superseded_by INTEGER,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)
        # Idempotencia entre conexoes/processos: a chave embute o escopo
        # declarado (mesma decisao R1a-4 — a classe GRAVADA nao entra na
        # chave, para nao partir a mesma unidade em admitida e recusada).
        cursor.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_knowledge_units_scope "
            "ON knowledge_units(agent_instance, unit_key)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_knowledge_units_scope "
            "ON knowledge_units(agent_instance, origin_relation_id, status)"
        )

        # R1c-1: projecao de recuperacao das unidades — DERIVADA de
        # knowledge_units (a canonica manda; a projecao nunca serve como
        # evidencia propria). ``id`` e o id da unidade (1:1 com
        # knowledge_units.id, mesmo nome de PK das demais tabelas);
        # search_text guarda a normalizacao de busca (caixa baixa sem
        # acentos); a linha sai daqui quando a unidade sai de `active` e no
        # expurgo da Relation (core/db/erase.py: linha apagada, nao redigida).
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS knowledge_unit_index (
                id INTEGER PRIMARY KEY,
                agent_instance TEXT NOT NULL,
                unit_key TEXT NOT NULL,
                content_version INTEGER NOT NULL,
                ownership_class TEXT NOT NULL,
                origin_relation_id TEXT,
                search_text TEXT NOT NULL,
                indexed_at DATETIME
            )
        """)
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_knowledge_unit_index_scope "
            "ON knowledge_unit_index(agent_instance, origin_relation_id)"
        )

        # ========== LOOP DE CONSCIENCIA ==========
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS consciousness_loop_state (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                agent_instance TEXT NOT NULL UNIQUE,
                status TEXT DEFAULT 'idle',
                cycle_id TEXT,
                loop_mode TEXT DEFAULT '24h',
                current_phase TEXT,
                next_phase TEXT,
                phase_started_at DATETIME,
                phase_deadline_at DATETIME,
                last_completed_phase TEXT,
                last_cycle_completed_at DATETIME,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                notes TEXT
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS consciousness_loop_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                cycle_id TEXT,
                agent_instance TEXT NOT NULL,
                phase TEXT NOT NULL,
                status TEXT NOT NULL,
                started_at DATETIME,
                completed_at DATETIME,
                duration_seconds REAL,
                trigger_name TEXT,
                trigger_source TEXT,
                execution_mode TEXT,
                input_summary TEXT,
                output_summary TEXT,
                warnings_json TEXT,
                errors_json TEXT,
                metrics_json TEXT,
                phase_result_id INTEGER,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS consciousness_loop_phase_results (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                cycle_id TEXT,
                agent_instance TEXT NOT NULL,
                phase TEXT NOT NULL,
                trigger_name TEXT,
                trigger_source TEXT,
                started_at DATETIME,
                completed_at DATETIME,
                duration_ms INTEGER,
                status TEXT NOT NULL,
                input_summary TEXT,
                output_summary TEXT,
                artifacts_created_json TEXT,
                warnings_json TEXT,
                errors_json TEXT,
                metrics_json TEXT,
                raw_result_json TEXT,
                source_refs TEXT,
                source_empty_reason TEXT,
                source_owner_relation TEXT,
                source_owner_participant TEXT,
                source_refs_complete INTEGER NOT NULL DEFAULT 0,
                source_privacy_uncertain INTEGER,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)
        # Existing databases keep historical phase results without a proven
        # source list. They remain NULL and are never promoted to sourced data.
        phase_result_columns = {
            row[1] for row in cursor.execute(
                "PRAGMA table_info(consciousness_loop_phase_results)"
            )
        }
        if "source_refs" not in phase_result_columns:
            cursor.execute(
                "ALTER TABLE consciousness_loop_phase_results ADD COLUMN source_refs TEXT"
            )
        for column in ("source_empty_reason", "source_owner_relation", "source_owner_participant"):
            if column not in phase_result_columns:
                cursor.execute(
                    f"ALTER TABLE consciousness_loop_phase_results ADD COLUMN {column} TEXT"
                )
        if "source_refs_complete" not in phase_result_columns:
            cursor.execute(
                "ALTER TABLE consciousness_loop_phase_results ADD COLUMN "
                "source_refs_complete INTEGER NOT NULL DEFAULT 0"
            )
        if "source_privacy_uncertain" not in phase_result_columns:
            cursor.execute(
                "ALTER TABLE consciousness_loop_phase_results ADD COLUMN source_privacy_uncertain INTEGER"
            )
        # Owner-ordered reads (cycle.status / cycle.retrieve) walk one holder's
        # results newest first without a temporary sort. Created only after the
        # owner columns above are guaranteed to exist (additive, idempotent).
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_phase_results_owner_id ON "
            "consciousness_loop_phase_results"
            "(agent_instance, source_owner_relation, source_owner_participant, id DESC)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_phase_results_owner_phase_id ON "
            "consciousness_loop_phase_results"
            "(agent_instance, source_owner_relation, source_owner_participant, phase, id DESC)"
        )

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS consciousness_loop_artifacts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                cycle_id TEXT,
                agent_instance TEXT NOT NULL,
                phase TEXT NOT NULL,
                artifact_type TEXT,
                artifact_id TEXT,
                artifact_table TEXT,
                summary TEXT,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS consciousness_phase_config (
                phase TEXT PRIMARY KEY,
                enabled BOOLEAN DEFAULT 1,
                order_index INTEGER NOT NULL,
                default_duration_minutes INTEGER NOT NULL,
                retry_limit INTEGER DEFAULT 2,
                cooldown_minutes INTEGER DEFAULT 10,
                pulse_count INTEGER DEFAULT 1,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS consciousness_phase_pulses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                cycle_id TEXT NOT NULL,
                agent_instance TEXT NOT NULL,
                phase TEXT NOT NULL,
                pulse_index INTEGER NOT NULL,
                pulse_count INTEGER NOT NULL,
                scheduled_at DATETIME NOT NULL,
                executed_at DATETIME,
                status TEXT NOT NULL DEFAULT 'pending',
                attempts INTEGER NOT NULL DEFAULT 0,
                phase_result_id INTEGER,
                last_error TEXT,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(agent_instance, cycle_id, phase, pulse_index)
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS agent_meta_consciousness (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                agent_instance TEXT NOT NULL,
                cycle_id TEXT,
                phase TEXT DEFAULT 'identity',
                status TEXT DEFAULT 'generated',
                dominant_form TEXT,
                emergent_shift TEXT,
                dominant_gravity TEXT,
                blind_spot TEXT,
                integration_note TEXT,
                internal_questions_json TEXT,
                source_summary_json TEXT,
                trigger_source TEXT,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,

                FOREIGN KEY (user_id) REFERENCES users(user_id)
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS agent_settings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                setting_key TEXT NOT NULL UNIQUE,
                value_json TEXT NOT NULL,
                updated_by TEXT,
                notes TEXT,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS agent_settings_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                setting_key TEXT NOT NULL,
                old_value_json TEXT,
                new_value_json TEXT NOT NULL,
                updated_by TEXT,
                notes TEXT,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # ========== WORK / INTEGRATIONS ==========
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS work_skill_providers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                provider_key TEXT NOT NULL UNIQUE,
                display_name TEXT NOT NULL,
                credential_schema_json TEXT,
                capabilities_json TEXT,
                enabled BOOLEAN DEFAULT 1,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS work_projects (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                project_key TEXT NOT NULL UNIQUE,
                name TEXT NOT NULL,
                description TEXT,
                directive TEXT,
                status TEXT DEFAULT 'active',
                priority INTEGER DEFAULT 50,
                default_destination_id INTEGER,
                allowed_skills_json TEXT,
                editorial_policy TEXT,
                seo_policy TEXT,
                autonomy_policy_json TEXT,
                daily_action_limit INTEGER DEFAULT 3,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (default_destination_id) REFERENCES work_destinations(id)
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS work_destinations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                destination_key TEXT NOT NULL UNIQUE,
                provider_key TEXT NOT NULL,
                label TEXT NOT NULL,
                base_url TEXT NOT NULL,
                username TEXT NOT NULL,
                secret_ciphertext TEXT NOT NULL,
                default_voice_mode TEXT DEFAULT 'endojung',
                default_delivery_mode TEXT DEFAULT 'draft',
                last_test_status TEXT,
                last_test_message TEXT,
                last_tested_at DATETIME,
                config_json TEXT,
                is_active BOOLEAN DEFAULT 1,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS work_briefs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                origin TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'queued',
                trigger_source TEXT,
                priority INTEGER DEFAULT 50,
                destination_id INTEGER,
                voice_mode TEXT DEFAULT 'endojung',
                delivery_mode TEXT DEFAULT 'draft',
                content_type TEXT DEFAULT 'post',
                objective TEXT NOT NULL,
                source_seed TEXT,
                admin_telegram_id TEXT,
                title_hint TEXT,
                notes TEXT,
                raw_input TEXT,
                extracted_json TEXT,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (destination_id) REFERENCES work_destinations(id)
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS work_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                cycle_id TEXT,
                phase TEXT DEFAULT 'work',
                trigger_source TEXT,
                selected_brief_id INTEGER,
                destination_id INTEGER,
                status TEXT DEFAULT 'running',
                input_summary TEXT,
                output_summary TEXT,
                metrics_json TEXT,
                errors_json TEXT,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (selected_brief_id) REFERENCES work_briefs(id),
                FOREIGN KEY (destination_id) REFERENCES work_destinations(id)
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS work_artifacts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                brief_id INTEGER NOT NULL,
                run_id INTEGER,
                destination_id INTEGER,
                status TEXT DEFAULT 'composed',
                title TEXT,
                excerpt TEXT,
                body TEXT,
                slug TEXT,
                tags_json TEXT,
                categories_json TEXT,
                cta TEXT,
                editorial_note TEXT,
                provider_payload_json TEXT,
                voice_mode TEXT DEFAULT 'endojung',
                content_type TEXT DEFAULT 'post',
                external_id TEXT,
                external_url TEXT,
                published_at DATETIME,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (brief_id) REFERENCES work_briefs(id),
                FOREIGN KEY (run_id) REFERENCES work_runs(id),
                FOREIGN KEY (destination_id) REFERENCES work_destinations(id)
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS work_approval_tickets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                brief_id INTEGER NOT NULL,
                artifact_id INTEGER NOT NULL,
                destination_id INTEGER NOT NULL,
                action TEXT NOT NULL,
                status TEXT DEFAULT 'pending',
                requested_by TEXT,
                reviewed_by TEXT,
                review_note TEXT,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                reviewed_at DATETIME,
                executed_at DATETIME,
                FOREIGN KEY (brief_id) REFERENCES work_briefs(id),
                FOREIGN KEY (artifact_id) REFERENCES work_artifacts(id),
                FOREIGN KEY (destination_id) REFERENCES work_destinations(id)
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS work_delivery_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticket_id INTEGER,
                artifact_id INTEGER,
                destination_id INTEGER,
                provider_key TEXT,
                action TEXT,
                status TEXT,
                external_id TEXT,
                external_url TEXT,
                response_json TEXT,
                error_message TEXT,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (ticket_id) REFERENCES work_approval_tickets(id),
                FOREIGN KEY (artifact_id) REFERENCES work_artifacts(id),
                FOREIGN KEY (destination_id) REFERENCES work_destinations(id)
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS work_experience_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_key TEXT UNIQUE,
                project_id INTEGER,
                event_type TEXT NOT NULL,
                summary TEXT NOT NULL,
                source_table TEXT,
                source_id TEXT,
                source_kind TEXT DEFAULT 'work',
                metadata_json TEXT,
                rumination_fragment_id INTEGER,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (project_id) REFERENCES work_projects(id)
            )
        """)

        for table, column_def in [
            ("work_briefs", "project_id INTEGER"),
            ("work_briefs", "action_type TEXT DEFAULT 'create_content'"),
            ("work_runs", "project_id INTEGER"),
            ("work_runs", "autonomy_decision_json TEXT"),
            ("work_artifacts", "project_id INTEGER"),
            ("work_artifacts", "provider_payload_json TEXT"),
            ("work_approval_tickets", "project_id INTEGER"),
            ("work_delivery_events", "project_id INTEGER"),
            ("rumination_fragments", "source_kind TEXT DEFAULT 'conversation'"),
            ("rumination_fragments", "source_table TEXT"),
            ("rumination_fragments", "source_id TEXT"),
            ("rumination_fragments", "source_metadata_json TEXT"),
        ]:
            try:
                cursor.execute(f"ALTER TABLE {table} ADD COLUMN {column_def}")
            except sqlite3.OperationalError:
                pass

        # ========== DADOS DO PILOTO UNESCO (JAISD) ==========
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS unesco_pilot_data (
                user_id TEXT PRIMARY KEY,
                
                baseline_stress_score INTEGER,
                baseline_trait_challenge TEXT,
                baseline_expectation TEXT,
                
                post_test_stress_score INTEGER,
                dossier_accuracy_rating INTEGER,
                
                safety_triggers_count INTEGER DEFAULT 0,
                
                extracted_archetype TEXT,
                primary_cognitive_distortion TEXT,
                qualitative_feedback TEXT,
                
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                completed_at DATETIME,
                origin_relation_id TEXT,
                
                FOREIGN KEY (user_id) REFERENCES users(user_id)
            )
        """)
        # C12f (r2): origem verificavel do registro do piloto — sem ela o
        # escopo por org nao pode liberar o dado (master-only). Bancos
        # criados antes ganham a coluna com NULL (dados antigos = sem
        # origem comprovada, por definicao).
        pilot_columns = {
            row[1]
            for row in cursor.execute(
                "PRAGMA table_info(unesco_pilot_data)"
            ).fetchall()
        }
        if "origin_relation_id" not in pilot_columns:
            cursor.execute(
                "ALTER TABLE unesco_pilot_data ADD COLUMN origin_relation_id TEXT"
            )

        # ========== ÃNDICES DE PERFORMANCE ==========
        # Conversas
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_conv_user ON conversations(user_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_conv_timestamp ON conversations(timestamp DESC)")  # DESC para ORDER BY
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_conv_user_timestamp ON conversations(user_id, timestamp DESC)")  # Composto
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_conv_chroma ON conversations(chroma_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_conv_session ON conversations(session_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_conv_relation ON conversations(relation_id, timestamp DESC)")

        # Conflitos
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_conflict_user ON archetype_conflicts(user_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_conflict_conversation ON archetype_conflicts(conversation_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_conflict_timestamp ON archetype_conflicts(timestamp DESC)")

        # UsuÃ¡rios
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_users_platform ON users(platform, platform_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_users_last_seen ON users(last_seen DESC)")

        # Fatos
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_facts_user_category ON user_facts(user_id, fact_category, is_current)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_facts_current ON user_facts(is_current, user_id)")  # Para buscas de fatos atuais

        # PadrÃµes
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_patterns_user ON user_patterns(user_id, pattern_type)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_patterns_confidence ON user_patterns(confidence_score DESC)")

        # Milestones
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_milestones_type ON milestones(milestone_type)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_milestones_timestamp ON milestones(timestamp DESC)")

        # AnÃ¡lises
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_analyses_user ON full_analyses(user_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_analyses_timestamp ON full_analyses(timestamp DESC)")

        # Psicometria
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_psychometrics_user ON user_psychometrics(user_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_psychometrics_version ON user_psychometrics(user_id, version DESC)")

        # Lacunas
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_gaps_user ON knowledge_gaps(user_id, status)")

        # Loop de consciencia
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_loop_events_cycle ON consciousness_loop_events(agent_instance, cycle_id, created_at DESC)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_loop_results_cycle ON consciousness_loop_phase_results(agent_instance, cycle_id, created_at DESC)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_loop_artifacts_cycle ON consciousness_loop_artifacts(agent_instance, cycle_id, created_at DESC)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_phase_pulses_due ON consciousness_phase_pulses(agent_instance, cycle_id, phase, status, scheduled_at)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_meta_consciousness_user_cycle ON agent_meta_consciousness(agent_instance, user_id, cycle_id, created_at DESC)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_agent_settings_key ON agent_settings(setting_key)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_agent_settings_history_key ON agent_settings_history(setting_key, created_at DESC)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_will_states_user_cycle ON agent_will_states(user_id, cycle_id, created_at DESC)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_will_message_signals_cycle ON agent_will_message_signals(user_id, cycle_id, created_at DESC)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_will_pressure_user_cycle ON agent_will_pressure_state(user_id, cycle_id, updated_at DESC)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_will_pulse_events_user_cycle ON agent_will_pulse_events(user_id, cycle_id, created_at DESC)")

        # Work / integrations
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_work_destinations_provider ON work_destinations(provider_key, is_active)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_work_projects_status ON work_projects(status, priority DESC, created_at DESC)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_work_briefs_status ON work_briefs(status, origin, priority DESC, created_at DESC)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_work_briefs_project ON work_briefs(project_id, status, created_at DESC)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_work_runs_cycle ON work_runs(cycle_id, created_at DESC)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_work_artifacts_brief ON work_artifacts(brief_id, created_at DESC)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_work_tickets_status ON work_approval_tickets(status, created_at DESC)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_work_delivery_status ON work_delivery_events(status, created_at DESC)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_work_experience_project ON work_experience_events(project_id, created_at DESC)")
        try:
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_rumination_fragments_source ON rumination_fragments(source_kind, source_table, source_id)")
        except sqlite3.OperationalError:
            pass

        try:
            cursor.execute("ALTER TABLE consciousness_phase_config ADD COLUMN pulse_count INTEGER DEFAULT 1")
        except sqlite3.OperationalError:
            pass

        try:
            cursor.execute("ALTER TABLE agent_will_states ADD COLUMN agent_stance TEXT")
        except sqlite3.OperationalError:
            pass

        # Corte 0: a leitura metaconsciente pode carregar texto derivado de
        # experiencia MCP; o carimbo de Relation (aditivo, NULL legado) a
        # torna alcancavel pelo expurgo por Relation.
        try:
            cursor.execute("ALTER TABLE agent_meta_consciousness ADD COLUMN relation_id TEXT")
        except sqlite3.OperationalError as exc:
            if "duplicate column name" not in str(exc).lower():
                raise

        # R1: extend work_projects with deadline, effort and progress tracking
        # so reading tasks (and any long-term project) can have explicit targets.
        for col_def in (
            "deadline_at DATETIME",
            "effort_target REAL",
            "effort_unit TEXT",
            "progress_value REAL DEFAULT 0",
            "progress_unit TEXT",
            "last_progress_at DATETIME",
        ):
            col_name = col_def.split()[0]
            try:
                cursor.execute(f"ALTER TABLE work_projects ADD COLUMN {col_def}")
            except sqlite3.OperationalError:
                pass

        if hasattr(self, "_init_integrative_self_schema"):
            self._init_integrative_self_schema()

        if hasattr(self, "_init_working_memory_schema"):
            self._init_working_memory_schema()

        if hasattr(self, "_init_relational_state_schema"):
            self._init_relational_state_schema()

        if hasattr(self, "_init_relations_schema"):
            self._init_relations_schema()

        if hasattr(self, "_init_agent_instances_schema"):
            self._init_agent_instances_schema()

        if hasattr(self, "_init_availability_schema"):
            self._init_availability_schema()

        if hasattr(self, "_init_will_scope_schema"):
            self._init_will_scope_schema()

        if hasattr(self, "_init_will_expression_schema"):
            self._init_will_expression_schema()

        if hasattr(self, "_init_will_phase_arbitration_schema"):
            self._init_will_phase_arbitration_schema()

        cursor.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'agent_relations'"
        )
        relations_available = cursor.fetchone() is not None
        if relations_available:
            cursor.execute(
                """UPDATE conversations
                   SET agent_instance = (
                       SELECT agent_instance FROM agent_relations
                       WHERE agent_relations.relation_id = conversations.relation_id
                   )
                   WHERE agent_instance IS NULL AND relation_id IS NOT NULL"""
            )

        # Cognitive ownership is additive; old rows remain explicitly unbound
        # until one Relation claims the singleton-era participant history.
        for table in (
            "user_facts",
            "user_facts_v2",
            "user_patterns",
            "user_milestones",
            "agent_development",
        ):
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,))
            if cursor.fetchone():
                for column in ("relation_id", "agent_instance"):
                    try:
                        cursor.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT")
                    except sqlite3.OperationalError as exc:
                        if "duplicate column name" not in str(exc).lower():
                            logger.warning("Could not add %s.%s: %s", table, column, exc)
                cursor.execute(
                    f"CREATE INDEX IF NOT EXISTS idx_{table}_cognitive_scope "
                    f"ON {table}(agent_instance, relation_id, user_id)"
                )
                if relations_available:
                    cursor.execute(
                        f"""UPDATE {table}
                            SET agent_instance = (
                                SELECT agent_instance FROM agent_relations
                                WHERE agent_relations.relation_id = {table}.relation_id
                            )
                            WHERE agent_instance IS NULL AND relation_id IS NOT NULL"""
                    )

        # C12b (T1-2a): agent_development é um contador por escopo cognitivo,
        # não mais um por usuário — o índice único legado bloqueava múltiplas
        # Relations do mesmo usuário.
        cursor.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='agent_development'"
        )
        if cursor.fetchone():
            try:
                cursor.execute("DROP INDEX IF EXISTS idx_agent_dev_user")
                cursor.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS idx_agent_dev_user"
                    " ON agent_development(user_id, COALESCE(relation_id, ''),"
                    " COALESCE(agent_instance, ''))"
                )
            except sqlite3.Error as exc:
                logger.warning("Could not rescope idx_agent_dev_user: %s", exc)

        for table in (
            "user_milestones",
            "user_psychometrics",
            "archetype_conflicts",
            "full_analyses",
        ):
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,))
            if not cursor.fetchone():
                continue
            columns = {row[1] for row in cursor.execute(f"PRAGMA table_info({table})")}
            for column, definition in (
                ("agent_instance", "TEXT"),
                ("relation_id", "TEXT"),
                ("ownership_class", "TEXT NOT NULL DEFAULT 'legacy_unscoped'"),
                ("provenance_json", "TEXT NOT NULL DEFAULT '{}'"),
            ):
                if column not in columns:
                    cursor.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
            cursor.execute(
                f"CREATE INDEX IF NOT EXISTS idx_{table}_relation_scope "
                f"ON {table}(agent_instance, relation_id, user_id)"
            )

        identity_tables = (
            "agent_identity_core",
            "agent_identity_contradictions",
            "agent_possible_selves",
            "agent_narrative_chapters",
            "agent_relational_identity",
            "agent_self_knowledge_meta",
            "agent_agency_memory",
        )
        for table in identity_tables:
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,))
            if not cursor.fetchone():
                continue
            columns = {row[1] for row in cursor.execute(f"PRAGMA table_info({table})")}
            for column, definition in (
                ("ownership_class", "TEXT NOT NULL DEFAULT 'legacy_unscoped'"),
                ("origin_class", "TEXT NOT NULL DEFAULT 'legacy_unscoped'"),
                ("origin_relation_id", "TEXT"),
                ("origin_participant_user_id", "TEXT"),
                ("source_refs_json", "TEXT NOT NULL DEFAULT '[]'"),
                ("provenance_json", "TEXT NOT NULL DEFAULT '{}'"),
            ):
                if column not in columns:
                    cursor.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
            cursor.execute(
                f"CREATE INDEX IF NOT EXISTS idx_{table}_origin_scope "
                f"ON {table}(agent_instance, origin_relation_id, origin_class)"
            )

        # C12e/M2: trilha de revisao das promocoes ao nucleo identitario
        # (veredito R3a por observacao). Criada no schema canonico para
        # existir desde o init; o extrator
        # (agent_identity_extractor._ensure_promotion_reviews) garante de novo,
        # idempotente, em bancos anteriores.
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS agent_identity_promotion_reviews (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                agent_instance TEXT NOT NULL,
                origin_relation_id TEXT,
                origin_participant_user_id TEXT NOT NULL,
                attribute_type TEXT,
                content TEXT NOT NULL,
                source_ref TEXT NOT NULL,
                decision TEXT NOT NULL,
                reason TEXT NOT NULL,
                epistemic_status TEXT,
                policy_version TEXT,
                evidence_count INTEGER NOT NULL DEFAULT 0,
                reviewed_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_identity_promotion_reviews_claim"
            " ON agent_identity_promotion_reviews"
            " (agent_instance, content, COALESCE(origin_relation_id, ''))"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_identity_promotion_reviews_source"
            " ON agent_identity_promotion_reviews (agent_instance, source_ref)"
        )

        # Rumination ownership is additive because these tables may also be
        # created lazily by RuminationEngine in older databases.
        for table in (
            "rumination_fragments",
            "rumination_tensions",
            "rumination_insights",
            "rumination_log",
        ):
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,))
            if not cursor.fetchone():
                continue
            for column in ("agent_instance", "relation_id"):
                try:
                    cursor.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT")
                except sqlite3.OperationalError as exc:
                    if "duplicate column name" not in str(exc).lower():
                        logger.warning("Could not add %s.%s: %s", table, column, exc)
            cursor.execute(
                f"CREATE INDEX IF NOT EXISTS idx_{table}_cognitive_scope "
                f"ON {table}(agent_instance, relation_id, user_id)"
            )
            if relations_available:
                cursor.execute(
                    f"""UPDATE {table}
                        SET agent_instance = (
                            SELECT agent_instance FROM agent_relations
                            WHERE agent_relations.relation_id = {table}.relation_id
                        )
                        WHERE agent_instance IS NULL AND relation_id IS NOT NULL"""
                )

        if hasattr(self, "_init_action_proposals_schema"):
            self._init_action_proposals_schema()

        if hasattr(self, "_init_work_tasks_schema"):
            self._init_work_tasks_schema()

        if hasattr(self, "_init_meta_cognition_schema"):
            self._init_meta_cognition_schema()

        if hasattr(self, "_init_symbolic_graph_schema"):
            self._init_symbolic_graph_schema()

        if hasattr(self, "_init_theory_of_mind_schema"):
            self._init_theory_of_mind_schema()

        if hasattr(self, "_init_essays_schema"):
            self._init_essays_schema()

        # R1a-2: fila de processamento de material autorizado (retry/backoff).
        # Criada no schema canonico para existir desde o init; a API em
        # core/db/processing_queue.py garante de novo (idempotente).
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS processing_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                queue_kind TEXT NOT NULL,
                dedupe_key TEXT NOT NULL,
                payload_json TEXT NOT NULL DEFAULT '{}',
                status TEXT NOT NULL DEFAULT 'pending',
                retry_attempts INTEGER NOT NULL DEFAULT 0,
                max_attempts INTEGER NOT NULL DEFAULT 5,
                next_at TEXT,
                last_error TEXT,
                org_id TEXT,
                agent_instance TEXT,
                ownership_class TEXT NOT NULL DEFAULT 'instance_global',
                origin_class TEXT,
                origin_relation_id TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(queue_kind, dedupe_key)
            )
            """
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_processing_queue_due "
            "ON processing_queue(queue_kind, status, next_at)"
        )

        # R2: project-level attachments (replaces work_task_attachments)
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS work_project_attachments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                project_id INTEGER NOT NULL,
                filename TEXT NOT NULL,
                stored_path TEXT NOT NULL,
                size_bytes INTEGER,
                mime_type TEXT,
                uploaded_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                uploaded_by TEXT DEFAULT 'admin',
                extracted_text TEXT,
                extraction_status TEXT DEFAULT 'pending',
                extracted_at DATETIME,
                page_count INTEGER,
                word_count INTEGER,
                expires_at DATETIME,
                FOREIGN KEY (project_id) REFERENCES work_projects(id)
            )
            """
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_work_project_attachments_project "
            "ON work_project_attachments(project_id)"
        )
        # C12f (T3-2): TTL de anexo — bancos criados antes da coluna ganham
        # a migração aditiva (CREATE IF NOT EXISTS não altera tabela existente).
        attachment_columns = {
            row[1]
            for row in cursor.execute(
                "PRAGMA table_info(work_project_attachments)"
            ).fetchall()
        }
        if "expires_at" not in attachment_columns:
            cursor.execute(
                "ALTER TABLE work_project_attachments ADD COLUMN expires_at DATETIME"
            )

        # C12c4: a migracao de tenancy DEPOIS de TODAS as tabelas work —
        # work_project_attachments e criada aqui embaixo; aplicada antes,
        # um banco novo ficaria sem as colunas de origem nos anexos e o
        # INSERT carimbado falharia (P1 da revisao do PR #48).
        if hasattr(self, "_init_work_tenancy_schema"):
            self._init_work_tenancy_schema()

        self.conn.commit()
        logger.info("âœ… Schema SQLite criado/verificado com Ã­ndices de performance")
