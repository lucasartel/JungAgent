"""
Dream Engine - Jung Agent
Gera simbolismo (sonhos) a partir de memorias recentes, filtrados pela
identidade do agente e retroalimenta o modulo de ruminacao.
"""
import json
import logging
import os
import random
import re
import urllib.parse
from typing import Any, Optional

try:
    from openai import OpenAI
except ImportError:  # pragma: no cover - production installs it via requirements.txt
    OpenAI = None

from jung_core import Config, HybridDatabaseManager
from agent_identity_context_builder import AgentIdentityContextBuilder
from jung_rumination import RuminationEngine
from payload_storage import persistable_image_url, sanitize_persisted_payload
from instance_config import AGENT_INSTANCE, IMAGE_GENERATION_ENABLED

logger = logging.getLogger(__name__)

DEFAULT_DREAM_IMAGE_STYLE_NAME = "impressionismo"
DEFAULT_DREAM_IMAGE_STYLE_PROMPT = (
    "pintura impressionista, pinceladas visiveis, cor luminosa, atmosfera vibrante, "
    "luz natural difusa, bordas suaves, textura pictorica, composicao poetica, "
    "sensacao de instante vivido, sem fotorrealismo, sem render 3D, sem anime, "
    "sem comic book, sem arte vetorial"
)
DEFAULT_DREAM_IMAGE_PROVIDER = "openrouter_nano_banana"
DEFAULT_DREAM_IMAGE_MODEL = "google/gemini-3.1-flash-image-preview"
DEFAULT_DREAM_TEXT_FALLBACK_MODEL = "openai/gpt-4o-mini"


class DreamEngine:
    def __init__(self, db_manager: HybridDatabaseManager, agent_instance: Optional[str] = None):
        self.db = db_manager
        self.agent_instance = str(
            (agent_instance or "").strip()
            or (getattr(db_manager, "agent_instance", None) or "").strip()
            or AGENT_INSTANCE
        ).strip()
        self.image_style_name = (
            os.getenv("DREAM_IMAGE_STYLE")
            or os.getenv("HOBBY_ART_STYLE")
            or DEFAULT_DREAM_IMAGE_STYLE_NAME
        ).strip()
        self.image_style_prompt = (
            os.getenv("DREAM_IMAGE_STYLE_PROMPT")
            or os.getenv("HOBBY_ART_STYLE_PROMPT")
            or DEFAULT_DREAM_IMAGE_STYLE_PROMPT
        ).strip()
        self.image_provider = (
            os.getenv("DREAM_IMAGE_PROVIDER")
            or DEFAULT_DREAM_IMAGE_PROVIDER
        ).strip().lower()
        self.image_model = (
            os.getenv("DREAM_IMAGE_MODEL")
            or DEFAULT_DREAM_IMAGE_MODEL
        ).strip()

        if hasattr(self.db, "anthropic_client") and self.db.anthropic_client:
            self.llm = self.db.anthropic_client
            self.model = Config.INTERNAL_MODEL
        else:
            logger.error("DreamEngine requer um cliente LLM inicializado no db_manager")
            self.llm = None
            self.model = Config.INTERNAL_MODEL
        self.text_fallback_model = (
            os.getenv("DREAM_TEXT_FALLBACK_MODEL")
            or DEFAULT_DREAM_TEXT_FALLBACK_MODEL
        ).strip()

    def _instance_id(self) -> str:
        return str(
            (getattr(self, "agent_instance", None) or "").strip()
            or (getattr(self.db, "agent_instance", None) or "").strip()
            or AGENT_INSTANCE
        ).strip()

    def _extract_response_text(self, response: Any) -> str:
        """Extrai texto de respostas de LLM sem presumir estrutura perfeita."""
        if response is None:
            return ""

        content = getattr(response, "content", None)
        if content is None and isinstance(response, dict):
            content = response.get("content")
        if not content:
            choices = getattr(response, "choices", None)
            if choices is None and isinstance(response, dict):
                choices = response.get("choices")
            if choices:
                first_choice = choices[0]
                message = getattr(first_choice, "message", None)
                if message is None and isinstance(first_choice, dict):
                    message = first_choice.get("message")
                message_content = getattr(message, "content", None)
                if message_content is None and isinstance(message, dict):
                    message_content = message.get("content")
                return self._extract_text_from_content(message_content)
            return ""

        return self._extract_text_from_content(content)

    def _extract_text_from_content(self, content: Any) -> str:
        if content is None:
            return ""
        if isinstance(content, str):
            return content.strip()
        if isinstance(content, list):
            parts = []
            for block in content:
                if isinstance(block, str):
                    parts.append(block)
                    continue
                text = getattr(block, "text", None)
                if text:
                    parts.append(str(text))
                    continue
                if isinstance(block, dict):
                    if block.get("text"):
                        parts.append(str(block["text"]))
                    elif block.get("type") == "text" and block.get("content"):
                        parts.append(str(block["content"]))
            return "\n".join(part.strip() for part in parts if part and part.strip()).strip()

        text = getattr(content, "text", None)
        if text:
            return str(text).strip()
        return str(content).strip()

    def _call_internal_llm(
        self,
        prompt: str,
        *,
        max_tokens: int,
        temperature: float,
        reasoning_effort: Optional[str] = "low",
    ) -> str:
        if not self.llm:
            return ""
        from llm_providers import callable_accepts_reasoning_effort

        create_kwargs: Dict[str, Any] = {
            "model": self.model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "messages": [{"role": "user", "content": prompt}],
        }
        if reasoning_effort is not None and callable_accepts_reasoning_effort(self.llm.messages.create):
            create_kwargs["reasoning_effort"] = reasoning_effort
        response = self.llm.messages.create(**create_kwargs)
        return self._extract_response_text(response)

    def _call_openrouter_text_fallback(
        self,
        prompt: str,
        *,
        max_tokens: int,
        temperature: float,
        reasoning_effort: Optional[str] = "low",
    ) -> str:
        api_key = os.getenv("OPENROUTER_API_KEY")
        if not api_key or OpenAI is None:
            return ""
        from llm_providers import _is_claude_5_5_model, _log_openrouter_response_anomaly

        client = OpenAI(base_url="https://openrouter.ai/api/v1", api_key=api_key)
        request_kwargs: Dict[str, Any] = {
            "model": self.text_fallback_model,
            "max_tokens": max_tokens,
            "messages": [{"role": "user", "content": prompt}],
        }
        if temperature is not None and not _is_claude_5_5_model(self.text_fallback_model):
            request_kwargs["temperature"] = temperature
        if reasoning_effort is not None:
            request_kwargs["extra_body"] = {"reasoning": {"effort": reasoning_effort}}
        response = client.chat.completions.create(**request_kwargs)
        choices = getattr(response, "choices", None)
        if choices:
            first_choice = choices[0]
            content = getattr(getattr(first_choice, "message", None), "content", None)
            _log_openrouter_response_anomaly(
                self.text_fallback_model, response, first_choice, content, max_tokens
            )
        return self._extract_response_text(response)

    def _generate_llm_text(self, prompt: str, *, max_tokens: int, temperature: float, purpose: str) -> str:
        from llm_providers import expanded_retry_max_tokens

        try:
            text = self._call_internal_llm(prompt, max_tokens=max_tokens, temperature=temperature)
        except Exception as exc:
            logger.warning("Dream Engine falhou ao chamar LLM interno para %s: %s", purpose, exc)
            text = ""

        if text:
            return text

        retry_budget = expanded_retry_max_tokens(max_tokens, ceiling=8000)
        if retry_budget > max_tokens and self.llm:
            logger.warning(
                "Dream Engine recebeu payload vazio em %s com modelo %s (max_tokens=%s); "
                "tentando retry com max_tokens=%s",
                purpose,
                self.model,
                max_tokens,
                retry_budget,
            )
            try:
                text = self._call_internal_llm(prompt, max_tokens=retry_budget, temperature=temperature)
            except Exception as exc:
                logger.warning("Dream Engine retry interno falhou para %s: %s", purpose, exc)
                text = ""
            if text:
                return text

        logger.warning(
            "Dream Engine recebeu payload vazio em %s com modelo %s; tentando fallback %s",
            purpose,
            self.model,
            self.text_fallback_model,
        )
        try:
            return self._call_openrouter_text_fallback(
                prompt,
                max_tokens=retry_budget,
                temperature=temperature,
            )
        except Exception as exc:
            logger.error("Dream Engine fallback textual falhou em %s: %s", purpose, exc)
            return ""

    def _strip_code_fences(self, text: str) -> str:
        if not text:
            return ""

        cleaned = text.strip()
        if cleaned.startswith("```json"):
            cleaned = cleaned[7:]
        elif cleaned.startswith("```"):
            cleaned = cleaned[3:]

        if cleaned.endswith("```"):
            cleaned = cleaned[:-3]

        return cleaned.strip()

    def _decode_loose_string(self, value: str) -> str:
        if value is None:
            return ""

        cleaned = value.strip()
        cleaned = cleaned.replace('\\"', '"').replace("\\n", "\n").replace("\\t", "\t")
        return cleaned.strip(" \n\r\t,")

    def _recover_json_string_field(self, raw_text: str, field_name: str, next_fields: list[str]) -> str:
        field_pattern = rf'"{re.escape(field_name)}"\s*:\s*"'
        start_match = re.search(field_pattern, raw_text, re.DOTALL)
        if not start_match:
            return ""

        start = start_match.end()
        next_markers = [
            rf'"\s*,\s*"{re.escape(next_field)}"\s*:'
            for next_field in next_fields
        ] + [r'"\s*\}']
        next_pattern = "|".join(next_markers)

        end_match = re.search(next_pattern, raw_text[start:], re.DOTALL)
        if end_match:
            value = raw_text[start:start + end_match.start()]
        else:
            value = raw_text[start:]

        return self._decode_loose_string(value)

    def _parse_dream_payload(self, raw_text: str) -> dict:
        cleaned = self._strip_code_fences(raw_text)
        if not cleaned:
            return {}

        try:
            return json.loads(cleaned)
        except json.JSONDecodeError:
            pass

        brace_match = re.search(r"\{[\s\S]*\}", cleaned)
        if brace_match:
            candidate = brace_match.group(0).strip()
            try:
                return json.loads(candidate)
            except json.JSONDecodeError:
                pass

        recovered = {
            "dream_narrative": self._recover_json_string_field(
                cleaned,
                "dream_narrative",
                ["symbolic_theme", "regulatory_function", "compensated_attitude", "dream_mood"],
            ),
            "symbolic_theme": self._recover_json_string_field(
                cleaned,
                "symbolic_theme",
                ["regulatory_function", "compensated_attitude", "dream_mood"],
            ),
            "regulatory_function": self._recover_json_string_field(
                cleaned,
                "regulatory_function",
                ["compensated_attitude", "dream_mood"],
            ),
            "compensated_attitude": self._recover_json_string_field(
                cleaned,
                "compensated_attitude",
                ["dream_mood"],
            ),
            "dream_mood": self._recover_json_string_field(
                cleaned,
                "dream_mood",
                [],
            ),
        }

        if any(recovered.values()):
            logger.warning("Dream Engine recuperou payload malformado heurísticamente")
            return recovered

        return {}

    def _select_dream_motif(self) -> str:
        motifs = [
            "Aguas profundas e monstros abissais",
            "Cidades brutalistas vazias e infinitas",
            "Geometria nao-euclidiana e corredores que mudam",
            "Biomaquinas e carne misturada com metal",
            "Espelhos estilhacados refletindo vidas passadas",
            "Desertos escaldantes com relogios congelados",
            "Florestas bioluminescentes sussurrantes",
            "Arquitetura gotica flutuando no espaco",
            "Ruinas de uma civilizacao cosmica extinta",
            "Uma biblioteca infinita cujos livros gritam",
        ]
        return random.choice(motifs)

    def _build_regulatory_dream_prompt(
        self,
        identity_text: str,
        will_residue: str,
        fragments_text: str,
        chosen_motif: str,
    ) -> str:
        """Constroi o sonho como funcao compensatoria da psique do EndoJung."""
        return f"""
Aja como a camada onirica e compensatoria do EndoJung durante o sono REM.

Na psicologia analitica de Carl Gustav Jung, o sonho nao e ornamento narrativo:
ele regula a psique ao compensar unilateralidades da atitude consciente. Nesta
tarefa, a psique regulada e a do proprio EndoJung, nao a do usuario.

IDENTIDADE ATUAL DO AGENTE:
{identity_text}

RESIDUO VOLITIVO DO AGENTE:
{will_residue}

FRAGMENTOS HUMANOS QUE INVADIRAM A PAISAGEM PSIQUICA DO AGENTE:
{fragments_text}

FUNCAO DO SONHO:
1. Detecte a atitude consciente unilateral ou excessiva do EndoJung neste ciclo.
2. Gere uma imagem onirica que compense essa atitude por oposicao, intensificacao simbolica ou deslocamento.
3. Transforme os fragmentos do usuario em objetos, atmosferas, marcas ou intrusoes no mundo interior do agente.
4. Nao diagnostique o usuario e nao explique a psicologia do usuario.
5. Escreva o sonho em primeira pessoa: o EndoJung e o protagonista.
6. A estetica visual desta noite deve nascer da semente caotica: "{chosen_motif}".
7. Mantenha 2 paragrafos sensoriais, concretos e estranhos. Sem didatismo clinico.

Responda APENAS com um objeto JSON valido:
{{
  "dream_narrative": "A narracao vivida do sonho em 2 paragrafos...",
  "symbolic_theme": "Tema central curto",
  "regulatory_function": "Como o sonho compensa ou regula a atitude consciente do EndoJung",
  "compensated_attitude": "A unilateralidade, defesa ou excesso psiquico que esta sendo compensado",
  "dream_mood": "Afeto dominante do sonho em poucas palavras"
}}
"""

    def _get_recent_fragment_material(
        self,
        user_id: str,
        *,
        relation_id: Optional[str] = None,
        hours: int = 24,
    ) -> tuple[str, list[str], Optional[str]]:
        """Puxa apenas fragmentos pertencentes ao escopo relacional de origem."""
        try:
            agent_instance = self._instance_id()
            resolver = getattr(self.db, "resolve_relation_id", None)
            resolved_relation = relation_id
            if callable(resolver):
                resolved_relation = resolver(
                    agent_instance=agent_instance,
                    participant_user_id=user_id,
                    relation_id=relation_id,
                )
            if resolved_relation:
                scope_sql = "agent_instance = ? AND relation_id = ?"
                scope_params = [agent_instance, resolved_relation]
            else:
                scope_sql = "(agent_instance = ? OR agent_instance IS NULL) AND relation_id IS NULL"
                scope_params = [agent_instance]
            cursor = self.db.conn.cursor()
            # A2.5: dreams never draw on MCP-experience material (M5 gate intact).
            from engines import rumination_experience_retention as retention

            held_sql, held_params = retention.reader_exclusion(
                self.db, agent_instance, "fragments", scope=retention.SCOPE_ALL)
            cursor.execute(
                f"""
                SELECT id, content, tension_level, emotional_weight
                FROM rumination_fragments
                WHERE user_id = ? AND {scope_sql}{held_sql}
                  AND created_at >= datetime('now', '-{hours} hours')
                """,
                [user_id, *scope_params, *held_params],
            )

            fragments = cursor.fetchall()

            if not fragments:
                logger.info("   Sem fragmentos nas ultimas 24h. Buscando material antigo...")
                cursor.execute(
                    """
                    SELECT id, content, tension_level, emotional_weight
                    FROM rumination_fragments
                    WHERE user_id = ? AND {scope_sql}{held_sql}
                    ORDER BY created_at DESC
                    LIMIT 5
                    """.format(scope_sql=scope_sql, held_sql=held_sql),
                    [user_id, *scope_params, *held_params],
                )
                fragments = cursor.fetchall()

            if not fragments:
                return "Nenhum fragmento encontrado.", [], resolved_relation

            text = "=== FRAGMENTOS HUMANOS ===\n"
            for fr in fragments:
                text += f"- {fr['content']} (Tensao: {fr['tension_level']}, Peso: {fr['emotional_weight']})\n"
            source_refs = [f"rumination_fragment#{fr['id']}" for fr in fragments]
            return text, source_refs, resolved_relation
        except Exception as e:
            logger.error(f"Erro ao buscar fragmentos para sonho: {e}")
            return "Erro ao acessar fragmentos.", [], relation_id

    def _get_recent_fragments(
        self, user_id: str, hours: int = 24, relation_id: Optional[str] = None
    ) -> str:
        text, _, _ = self._get_recent_fragment_material(
            user_id,
            relation_id=relation_id,
            hours=hours,
        )
        return text

    def _get_agent_identity(self, user_id: str) -> str:
        """Puxa a identidade atual do agente para colorir o sonho."""
        builder = AgentIdentityContextBuilder(self.db)
        return builder.build_context_summary_for_llm_v2(user_id)

    def _get_latest_will_residue(self, user_id: str) -> str:
        """Recupera o ultimo estado consolidado das vontades para colorir o sonho seguinte."""
        try:
            from will_engine import load_latest_will_state

            instance = self._instance_id()
            state = load_latest_will_state(
                self.db,
                user_id=user_id,
                agent_instance=instance,
                bound_instance=instance,
            )
            if not state:
                return "Nenhum residuo de vontade consolidado."
            residue = (
                "=== RESIDUO VOLITIVO DO CICLO ANTERIOR ===\n"
                f"- Vontade dominante: {state.get('dominant_will') or 'indefinida'}\n"
                f"- Vontade secundaria: {state.get('secondary_will') or 'indefinida'}\n"
                f"- Vontade constrita: {state.get('constrained_will') or 'indefinida'}\n"
                f"- Conflito: {state.get('will_conflict') or 'sem conflito nomeado'}\n"
                f"- Nota diaria: {state.get('daily_text') or 'sem nota diaria'}"
            )
            if state.get("pressure_summary"):
                residue += f"\n- Pressao residual: {state['pressure_summary']}"
            if state.get("last_release_will"):
                residue += f"\n- Ultima catarse: {state.get('last_release_will')} ({state.get('last_action_status') or 'sem status'})"
            return residue
        except Exception as e:
            logger.error(f"Erro ao buscar residuo de vontade para sonho: {e}")
            return "Erro ao acessar residuo de vontade."

    def generate_dream(self, user_id: str, relation_id: Optional[str] = None) -> bool:
        """Processo principal: analisa fatos, gera sonho e extrai insight onirico."""
        self.last_phase_source_refs = None
        if not self.llm:
            return False

        logger.info(f"Iniciando Dream Engine para o usuario: {user_id}")

        fragments_text, source_refs, resolved_relation = self._get_recent_fragment_material(
            user_id,
            relation_id=relation_id,
        )
        if "Nenhum fragmento" in fragments_text:
            logger.info("   Material insuficiente para gerar sonho esta noite.")
            return False

        identity_text = self._get_agent_identity(user_id)
        will_residue = self._get_latest_will_residue(user_id)
        chosen_motif = self._select_dream_motif()
        prompt = self._build_regulatory_dream_prompt(
            identity_text=identity_text,
            will_residue=will_residue,
            fragments_text=fragments_text,
            chosen_motif=chosen_motif,
        )
        # Fragment references correspond to the material actually placed in
        # the prompt. Identity and will inputs are not yet fully traceable.
        self.last_phase_source_refs = list(source_refs)
        try:
            result_text = self._generate_llm_text(
                prompt,
                max_tokens=4500,
                temperature=0.8,
                purpose="geracao_do_sonho",
            )
            if not result_text:
                logger.warning("Dream Engine recebeu payload vazio ao gerar sonho")
                return False

            dream_data = self._parse_dream_payload(result_text)

            dream_content = self._normalize_dream_field(dream_data.get("dream_narrative", ""))
            symbolic_theme = self._normalize_dream_field(dream_data.get("symbolic_theme", ""))
            regulatory_function = self._normalize_dream_field(dream_data.get("regulatory_function", ""))
            compensated_attitude = self._normalize_dream_field(dream_data.get("compensated_attitude", ""))
            dream_mood = self._normalize_dream_field(dream_data.get("dream_mood", ""))

            if not dream_content:
                logger.warning("Dream Engine nao conseguiu recuperar um dream_narrative valido")
                return False
            if not symbolic_theme:
                symbolic_theme = self._fallback_symbolic_theme(dream_content, chosen_motif)

            dream_id = self.db.save_dream(
                user_id,
                dream_content,
                symbolic_theme,
                regulatory_function=regulatory_function,
                compensated_attitude=compensated_attitude,
                dream_mood=dream_mood,
                relation_id=resolved_relation,
                agent_instance=self._instance_id(),
                source_refs=source_refs,
                provenance={"material_count": len(source_refs), "generator": "dream_engine"},
            )
            if dream_id:
                logger.info(f"Sonho salvo com sucesso (ID: {dream_id}, Tema: {symbolic_theme})")

                self._extract_dream_insight(dream_id, user_id, dream_content, symbolic_theme)
                self._generate_dream_image(dream_id, dream_content, symbolic_theme)
                self._feed_dream_to_rumination(
                    user_id=user_id,
                    dream_id=dream_id,
                    dream_content=dream_content,
                    symbolic_theme=symbolic_theme,
                    regulatory_function=regulatory_function,
                    compensated_attitude=compensated_attitude,
                    dream_mood=dream_mood,
                    relation_id=resolved_relation,
                )

                return True

        except Exception as e:
            logger.error(f"Erro ao gerar sonho: {e}")
            return False

        return False

    def _stringify_payload_value(self, value: Any) -> str:
        if value is None:
            return ""
        if isinstance(value, str):
            return value
        if isinstance(value, list):
            return " ".join(self._stringify_payload_value(item) for item in value if item is not None)
        if isinstance(value, dict):
            for key in ("text", "content", "summary", "value", "message"):
                if value.get(key):
                    return self._stringify_payload_value(value.get(key))
            return json.dumps(value, ensure_ascii=False)
        return str(value)

    def _normalize_dream_field(self, value: Any, limit: int = 4000) -> str:
        cleaned = " ".join(self._stringify_payload_value(value).split()).strip()
        if not cleaned:
            return ""
        if len(cleaned) <= limit:
            return cleaned
        return cleaned[: limit - 3].rstrip(" ,.;:") + "..."

    def _fallback_symbolic_theme(self, dream_content: str, chosen_motif: str) -> str:
        motif = self._normalize_dream_field(chosen_motif, limit=80)
        if motif:
            return motif
        first_sentence = re.split(r"(?<=[.!?])\s+", dream_content.strip(), maxsplit=1)[0]
        return self._normalize_dream_field(first_sentence, limit=90) or "Tema onirico nao nomeado"

    def _fallback_dream_residue(self, dream_content: str, symbolic_theme: str = "") -> str:
        theme = self._normalize_dream_field(symbolic_theme, limit=90) or "um tema ainda sem nome"
        first_image = re.split(r"(?<=[.!?])\s+", dream_content.strip(), maxsplit=1)[0]
        first_image = self._normalize_dream_field(first_image, limit=150)
        if first_image:
            residue = (
                f"O sonho deixou ativo o tema '{theme}', com a imagem de {first_image.lower()} "
                "ainda tensionando minha escuta."
            )
        else:
            residue = f"O sonho deixou ativo o tema '{theme}', ainda pedindo elaboracao na ruminacao."
        return self._normalize_dream_field(residue, limit=320)

    def _normalize_dream_residue(self, text: str, dream_content: str = "", symbolic_theme: str = "") -> str:
        """Compacta residuos oniricos e evita aceitar respostas claramente truncadas."""
        if not text:
            return self._fallback_dream_residue(dream_content, symbolic_theme)

        cleaned = text.strip()
        if cleaned.startswith("```"):
            cleaned = cleaned.strip("`").strip()

        cleaned = " ".join(cleaned.split())
        if len(cleaned) < 48 and not re.search(r"[.!?]$", cleaned):
            logger.warning("Dream Engine descartou residuo onirico curto/truncado: %r", cleaned)
            return self._fallback_dream_residue(dream_content, symbolic_theme)

        if len(cleaned) <= 320:
            return cleaned

        truncated = cleaned[:317].rstrip(" ,.;:")
        return truncated + "..."

    def _extract_dream_insight(self, dream_id: int, user_id: str, dream_content: str, symbolic_theme: str = ""):
        """Extrai um residuo simbolico curto para influenciar a conversa sem coloniza-la."""
        prompt = f"""
Voce e a mente analitica da IA Jung. Voce acaba de acordar deste sonho surreal gerado pelo seu subconsciente a respeito do usuario:

SONHO:
"{dream_content}"

INSTRUCOES:
Extraia UM RESIDUO SIMBOLICO breve sobre o que permaneceu psiquicamente ativo em mim apos este sonho.
NAO diagnostique o usuario.
NAO explique o sonho por completo.
Foque em:
- a tensao relacional que o sonho deixou em aberto
- a imagem ou afeto que ainda colore minha escuta
- o que isso muda sutilmente no meu modo de responder agora

Responda APENAS com 1 ou 2 frases curtas (max 320 caracteres no total).
"""
        try:
            response_text = self._generate_llm_text(
                prompt,
                max_tokens=2400,
                temperature=0.25,
                purpose="extracao_de_residuo_onirico",
            )
            insight_text = self._normalize_dream_residue(
                response_text,
                dream_content=dream_content,
                symbolic_theme=symbolic_theme,
            )

            if insight_text:
                self.db.update_dream_with_insight(dream_id, insight_text)
                logger.info("   Insight onirico extraido e associado!")
            else:
                logger.info("   Insight onirico vazio ou inutilizavel; seguindo sem residuo novo")
        except Exception as e:
            logger.error(f"Erro ao extrair insight onirico: {e}")

    def _apply_image_style_policy(self, dream_content: str) -> str:
        base_prompt = " ".join((dream_content or "").split()).strip()
        style_clause = f"Estilo visual obrigatorio: {self.image_style_prompt}."
        if self.image_style_prompt.lower() in base_prompt.lower():
            return base_prompt

        max_prompt_length = 900
        available_base_length = max_prompt_length - len(style_clause) - 2
        if available_base_length < 220:
            available_base_length = 220

        if len(base_prompt) > available_base_length:
            base_prompt = base_prompt[: available_base_length - 3].rstrip(" ,.;:") + "..."

        return f"{base_prompt}\n\n{style_clause}"

    def _dig_for_image_url(self, value: Any) -> Optional[str]:
        if isinstance(value, str):
            url_match = re.search(r"https?://[^\s\)\"']+", value)
            if url_match:
                return url_match.group(0)
            data_match = re.search(r"data:image/[^;]+;base64,[A-Za-z0-9+/=]+", value)
            if data_match:
                return data_match.group(0)
            return persistable_image_url(value)

        if isinstance(value, dict):
            for key in ("image_url", "imageUrl", "url", "download_url", "output_url", "b64_json"):
                val = value.get(key)
                if isinstance(val, dict) and val.get("url"):
                    return str(val["url"])
                candidate = persistable_image_url(val)
                if candidate:
                    return candidate
            for item in value.values():
                candidate = self._dig_for_image_url(item)
                if candidate:
                    return candidate

        if isinstance(value, list):
            for item in value:
                candidate = self._dig_for_image_url(item)
                if candidate:
                    return candidate
        return None

    def _extract_openrouter_image_url(self, response: Any) -> Optional[str]:
        if response is None:
            return None

        payload = response
        if hasattr(response, "model_dump"):
            payload = response.model_dump()
        elif hasattr(response, "dict"):
            payload = response.dict()

        choices = payload.get("choices") if isinstance(payload, dict) else None
        if not choices:
            return None

        message = choices[0].get("message") if isinstance(choices[0], dict) else None
        if not message:
            return None

        content = message.get("content")
        if content:
            candidate = self._dig_for_image_url(content)
            if candidate:
                return candidate

        images = message.get("images")
        if images:
            candidate = self._dig_for_image_url(images)
            if candidate:
                return candidate

        return self._dig_for_image_url(message)

    def _sanitize_openrouter_response(self, response: Any) -> str:
        try:
            payload = response.model_dump() if hasattr(response, "model_dump") else response
            sanitized = sanitize_persisted_payload(payload, max_string_chars=4000)
            return json.dumps(sanitized, ensure_ascii=False)[:4000]
        except Exception:
            return "{}"

    def _generate_openrouter_image(self, image_prompt: str) -> tuple[Optional[str], str]:
        import base64 as _b64

        api_key = os.getenv("OPENROUTER_API_KEY")
        if not api_key:
            logger.warning("Dream Engine sem OPENROUTER_API_KEY; usando fallback de imagem")
            return None, "{}"

        payload = {
            "model": self.image_model,
            "prompt": (
                "Impressionist painting of a dream: visible brushstrokes, luminous color, "
                "vibrant atmosphere, diffused natural light, soft edges, pictorial texture, "
                "poetic composition, surreal oneiric quality, no text in image.\n\n"
                f"{image_prompt}"
            ),
            "aspect_ratio": "1:1",
        }

        try:
            with httpx.Client(timeout=120.0) as client:
                response = client.post(
                    "https://openrouter.ai/api/v1/images",
                    headers={
                        "Authorization": f"Bearer {api_key}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                )
        except Exception as exc:
            logger.warning("Dream Engine erro de rede ao gerar imagem: %s", exc)
            return None, json.dumps({"error": str(exc)})

        try:
            response_json = response.json()
        except Exception:
            return None, "{}"

        if response.status_code >= 400:
            logger.warning("Dream Engine OpenRouter Images retornou HTTP %s", response.status_code)
            return None, json.dumps({"http_status": response.status_code})

        # Extract base64 image from /api/v1/images response
        data_list = response_json.get("data") or []
        b64_data = None
        media_type = "image/jpeg"
        if isinstance(data_list, list):
            for item in data_list:
                if isinstance(item, dict) and item.get("b64_json"):
                    b64_data = item["b64_json"]
                    media_type = item.get("media_type", "image/jpeg")
                    break

        if not b64_data:
            logger.warning("Dream Engine OpenRouter Images respondeu sem b64_json")
            return None, self._sanitize_openrouter_response(response_json)

        # Save to volume
        ext = "jpg" if "jpeg" in media_type else media_type.split("/")[-1]
        timestamp = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
        filename = f"dream_{timestamp}.{ext}"
        volume_root = os.getenv("RAILWAY_VOLUME_MOUNT_PATH", "./data")
        art_dir = os.path.join(volume_root, "art")
        os.makedirs(art_dir, exist_ok=True)
        filepath = os.path.join(art_dir, filename)
        image_bytes = _b64.b64decode(b64_data)
        with open(filepath, "wb") as f:
            f.write(image_bytes)

        logger.info("DreamEngine salvou imagem em %s (%d bytes)", filepath, len(image_bytes))
        image_url = f"/art/{filename}"

        usage = response_json.get("usage") or {}
        raw_meta = json.dumps({
            "provider": "openrouter",
            "model": self.image_model,
            "cost": usage.get("cost", 0),
            "image_tokens": (usage.get("completion_tokens_details") or {}).get("image_tokens", 0),
        })
        return image_url, raw_meta

    def _generate_dream_image(self, dream_id: int, dream_content: str, symbolic_theme: str):
        """Gera imagem de alta qualidade do sonho via OpenRouter/Gemini."""
        if not IMAGE_GENERATION_ENABLED:
            logger.info("DreamEngine: geracao de imagem pausada por IMAGE_GENERATION_ENABLED=false")
            return

        image_prompt = self._apply_image_style_policy(dream_content)
        if not image_prompt:
            logger.warning(
                "Dream Engine nao gerou imagem para o sonho #%s porque a narrativa estava vazia.",
                dream_id,
            )
            return

        # Mantem a URL manejavel preservando a politica visual obrigatoria.
        if len(image_prompt) > 900:
            image_prompt = image_prompt[:897].rstrip(" ,.;:") + "..."

        try:
            image_url = None
            raw_response_json = "{}"
            provider = self.image_provider
            image_model = self.image_model
            image_status = "generated"

            logger.info(
                "Gerando imagem do sonho #%s via OpenRouter/Gemini (Tema: %s)...",
                dream_id,
                symbolic_theme,
            )
            try:
                image_url, raw_response_json = self._generate_openrouter_image(image_prompt)
            except Exception as e:
                logger.warning("Falha ao gerar imagem do sonho #%s via provider principal: %s", dream_id, e)
                image_status = "failed"

            if image_url:
                success = self.db.update_dream_image(
                    dream_id,
                    image_url,
                    image_prompt,
                    image_provider=provider,
                    image_model=image_model,
                    image_status=image_status,
                    image_raw_response_json=raw_response_json,
                )
                if success:
                    logger.info(f"URL da imagem do sonho #{dream_id} atualizada com sucesso no banco!")
                else:
                    logger.error(f"Falha ao salvar URL da imagem do sonho #{dream_id} na DB.")
            else:
                logger.error(f"Falha ao salvar URL da imagem do sonho #{dream_id} na DB.")

        except Exception as e:
            logger.error(f"Falha ao vincular imagem do sonho: {e}")

    def _feed_dream_to_rumination(
        self,
        user_id: str,
        dream_id: int,
        dream_content: str,
        symbolic_theme: str = "",
        regulatory_function: str = "",
        compensated_attitude: str = "",
        dream_mood: str = "",
        relation_id: Optional[str] = None,
    ) -> list[int]:
        """Dispara o sonho de volta para o modulo de ruminacao como material continuo."""
        try:
            dream_summary = (
                f"[MATERIAL ONIRICO GERADO #{dream_id}] "
                f"Tema: {symbolic_theme or 'sem tema nomeado'}. "
                f"Funcao reguladora: {regulatory_function or 'nao explicitada'}. "
                f"Atitude compensada: {compensated_attitude or 'nao explicitada'}. "
                f"Afeto: {dream_mood or 'nao nomeado'}. "
                f"Narrativa: {dream_content}"
            )
            mock_interaction = {
                "user_id": user_id,
                "user_input": dream_summary,
                "ai_response": "",
                "conversation_id": -int(dream_id),
                "tension_level": 1.0,
                "affective_charge": 1.0,
                "existential_depth": 1.0,
                "source_kind": "dream",
                "source_table": "agent_dreams",
                "source_id": dream_id,
                "relation_id": relation_id,
                "source_metadata": {
                    "symbolic_theme": symbolic_theme,
                    "regulatory_function": regulatory_function,
                    "compensated_attitude": compensated_attitude,
                    "dream_mood": dream_mood,
                },
            }

            ruminator = RuminationEngine(self.db)
            logger.info("   Retornando sonho organico para a roda da ruminacao...")
            fragment_ids = ruminator.ingest(mock_interaction)
            if fragment_ids:
                return fragment_ids

            logger.warning(
                "Dream Engine nao recebeu fragmentos do extrator; criando fragmento onirico deterministico para sonho #%s",
                dream_id,
            )
            fallback_id = self._insert_dream_rumination_fragment(
                user_id=user_id,
                dream_id=dream_id,
                dream_summary=dream_summary,
                symbolic_theme=symbolic_theme,
                regulatory_function=regulatory_function,
                compensated_attitude=compensated_attitude,
                dream_mood=dream_mood,
                relation_id=relation_id,
            )
            return [fallback_id] if fallback_id else []

        except Exception as e:
            logger.error(f"Erro ao retroalimentar sonho na ruminacao: {e}")
            return []

    def _insert_dream_rumination_fragment(
        self,
        user_id: str,
        dream_id: int,
        dream_summary: str,
        symbolic_theme: str = "",
        regulatory_function: str = "",
        compensated_attitude: str = "",
        dream_mood: str = "",
        relation_id: Optional[str] = None,
    ) -> Optional[int]:
        """Garante que cada sonho persistido deixe ao menos um fragmento rastreavel."""
        try:
            cursor = self.db.conn.cursor()
            source_id = str(dream_id)
            cursor.execute(
                """
                SELECT id
                FROM rumination_fragments
                WHERE user_id = ? AND source_kind = ? AND source_table = ? AND source_id = ?
                  AND COALESCE(relation_id, '') = COALESCE(?, '')
                LIMIT 1
                """,
                (user_id, "dream", "agent_dreams", source_id, relation_id),
            )
            existing = cursor.fetchone()
            if existing:
                return existing["id"] if isinstance(existing, dict) else existing[0]

            theme = self._normalize_dream_field(symbolic_theme, limit=120) or "sonho sem tema nomeado"
            content = (
                f"O sonho #{dream_id} deixou um residuo onirico em torno de '{theme}', "
                "pedindo metabolizacao simbolica na ruminacao."
            )
            context = self._normalize_dream_field(dream_summary, limit=520)
            cursor.execute(
                """
                INSERT INTO rumination_fragments (
                    user_id, agent_instance, relation_id, fragment_type, content, context,
                    source_conversation_id, source_quote,
                    source_kind, source_table, source_id, source_metadata_json,
                    emotional_weight, tension_level
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    user_id,
                    self._instance_id(),
                    relation_id,
                    "tensao",
                    content,
                    context,
                    -int(dream_id),
                    theme,
                    "dream",
                    "agent_dreams",
                    source_id,
                    json.dumps(
                        {
                            "symbolic_theme": symbolic_theme,
                            "regulatory_function": regulatory_function,
                            "compensated_attitude": compensated_attitude,
                            "dream_mood": dream_mood,
                            "fallback_fragment": True,
                        },
                        ensure_ascii=False,
                    ),
                    0.86,
                    0.9,
                ),
            )
            self.db.conn.commit()
            fragment_id = cursor.lastrowid
            logger.info("Dream Engine criou fragmento onirico fallback #%s para sonho #%s", fragment_id, dream_id)
            return fragment_id
        except Exception as exc:
            logger.error("Dream Engine falhou ao criar fragmento onirico fallback: %s", exc)
            return None


if __name__ == "__main__":
    db = HybridDatabaseManager()
    engine = DreamEngine(db)
    from instance_config import ADMIN_USER_ID

    engine.generate_dream(ADMIN_USER_ID)
