"""
llm_providers.py - Provider LLM Unificado
==========================================

Rota primária: z-ai/glm-5 via OpenRouter (OPENROUTER_API_KEY)
Fallback:      Claude Sonnet 4.5 via Anthropic (ANTHROPIC_API_KEY)

Inclui AnthropicCompatWrapper — substituto drop-in para anthropic.Anthropic()
que chama OpenRouter internamente, permitindo redirecionar todas as chamadas
internas (extração de fatos, flush, consolidação) sem alterar os módulos
consumidores.
"""

import inspect
import os
import re
import logging
import threading
from typing import Optional
from abc import ABC, abstractmethod

logger = logging.getLogger(__name__)

_ANOMALY_COUNTS_LOCK = threading.Lock()
_ANOMALY_COUNTS: dict[str, dict[str, int]] = {}
_INTERNAL_CALLER_MODULES = frozenset({"llm_providers", "engines.fallback_diagnostics"})

# ============================================================
# CONFIGURAÇÃO
# ============================================================

DEFAULT_MODEL = os.getenv("INTERNAL_MODEL", "z-ai/glm-5")
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
_CLAUDE_5_5_MODEL_RE = re.compile(
    r"(?:^|[/:~])claude-[a-z0-9-]+-5\.5(?:$|[/:@-])",
    re.IGNORECASE,
)


def expanded_retry_max_tokens(
    max_tokens: int,
    *,
    ceiling: int = 8000,
    min_bump: int = 1500,
) -> int:
    """Calcula orcamento ampliado para retry unico sem nunca reduzir o valor inicial."""
    base = max(1, int(max_tokens))
    return max(base, min(ceiling, max(base * 2, base + min_bump)))


def callable_accepts_reasoning_effort(fn) -> bool:
    """Retorna True se o callable aceita o kwarg reasoning_effort ou **kwargs."""
    try:
        params = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(
        p.name == "reasoning_effort" or p.kind is inspect.Parameter.VAR_KEYWORD
        for p in params
    )


def _is_claude_5_5_model(model: Optional[str]) -> bool:
    """Retorna True para slugs da família Claude 5.5 (ex.: anthropic/claude-haiku-5.5)."""
    return bool(model and _CLAUDE_5_5_MODEL_RE.search(model))


def _usage_get(obj, key: str):
    if obj is None:
        return None
    if isinstance(obj, dict):
        return obj.get(key)
    return getattr(obj, key, None)


def _extract_usage_metrics(resp) -> dict:
    """Extrai contagem de tokens (incluindo reasoning_tokens) sem ler conteúdo."""
    usage = getattr(resp, "usage", None)
    details = _usage_get(usage, "completion_tokens_details")
    return {
        "prompt_tokens": _usage_get(usage, "prompt_tokens"),
        "completion_tokens": _usage_get(usage, "completion_tokens"),
        "total_tokens": _usage_get(usage, "total_tokens"),
        "reasoning_tokens": _usage_get(details, "reasoning_tokens"),
    }


def _infer_caller_module() -> str:
    """Resolve o modulo chamador fora de llm_providers sem inspecionar payloads."""
    frame = inspect.currentframe()
    try:
        current = frame.f_back if frame is not None else None
        while current is not None:
            mod_name = str(current.f_globals.get("__name__") or "").strip()
            if mod_name and mod_name not in _INTERNAL_CALLER_MODULES:
                return mod_name
            current = current.f_back
        return "unknown"
    finally:
        del frame


def _record_llm_anomaly(module: str, *, is_empty: bool, is_truncated: bool) -> dict[str, int]:
    """Incrementa contadores por modulo em memoria (thread-safe, sem texto)."""
    key = (module or "unknown").strip() or "unknown"
    with _ANOMALY_COUNTS_LOCK:
        bucket = _ANOMALY_COUNTS.setdefault(
            key, {"empty": 0, "truncated": 0, "total": 0}
        )
        if is_empty:
            bucket["empty"] += 1
        if is_truncated:
            bucket["truncated"] += 1
        bucket["total"] += 1
        return dict(bucket)


def get_llm_anomaly_counts() -> dict[str, dict[str, int]]:
    """Retorna snapshot dos contadores de respostas vazias e truncadas por modulo."""
    with _ANOMALY_COUNTS_LOCK:
        return {mod: dict(counts) for mod, counts in _ANOMALY_COUNTS.items()}


def reset_llm_anomaly_counts() -> None:
    """Limpa contadores em memoria (util para testes)."""
    with _ANOMALY_COUNTS_LOCK:
        _ANOMALY_COUNTS.clear()


def _log_openrouter_response_anomaly(
    model: str,
    resp,
    choice,
    content,
    max_tokens: int,
    *,
    module: Optional[str] = None,
    reasoning_effort: Optional[str] = None,
) -> None:
    """Registra apenas metadados seguros quando a resposta vem vazia ou truncada."""
    finish_reason = getattr(choice, "finish_reason", None) or "unknown"
    is_empty = not isinstance(content, str) or not content.strip()
    is_truncated = finish_reason == "length"
    if not is_empty and not is_truncated:
        return
    resolved_module = (module or "").strip() or _infer_caller_module()
    counts = _record_llm_anomaly(
        resolved_module, is_empty=is_empty, is_truncated=is_truncated
    )
    usage = _extract_usage_metrics(resp)
    label = "empty content" if is_empty else "truncated response"
    logger.warning(
        "OpenRouter returned %s module=%s model=%s finish_reason=%s max_tokens=%s "
        "reasoning_effort=%s prompt_tokens=%s completion_tokens=%s reasoning_tokens=%s "
        "total_tokens=%s response_id=%s module_empty_count=%s module_truncated_count=%s",
        label,
        resolved_module,
        model,
        finish_reason,
        max_tokens,
        reasoning_effort if reasoning_effort is not None else "unset",
        usage["prompt_tokens"],
        usage["completion_tokens"],
        usage["reasoning_tokens"],
        usage["total_tokens"],
        getattr(resp, "id", None),
        counts["empty"],
        counts["truncated"],
    )


# ============================================================
# ANTHROPIC COMPAT WRAPPER
# Imita a interface anthropic.Anthropic().messages.create()
# mas chama OpenRouter internamente.
# Usado para redirecionar fact_extractor, consolidação, flush,
# identity extractor etc. sem alterar nenhum desses módulos.
# ============================================================

class _Content:
    def __init__(self, text: str):
        self.text = text


class _AnthropicFakeResponse:
    def __init__(self, text: str):
        self.content = [_Content(text)]


class _AnthropicFakeMessages:
    def __init__(self, openrouter_client, model: str):
        self._client = openrouter_client
        self._model = model

    def create(self, model=None, max_tokens=2000, temperature=0.7,
               messages=None, system=None, reasoning_effort: Optional[str] = None, **kwargs):
        msgs = list(messages or [])
        if system:
            msgs = [{"role": "system", "content": system}] + msgs
        request_kwargs = {
            "model": self._model,       # sempre usa o modelo configurado em INTERNAL_MODEL
            "max_tokens": max_tokens,
            "messages": msgs,
        }
        # Claude 5.5 rejects non-default temperature (OpenRouter migration guide).
        if temperature is not None and not _is_claude_5_5_model(self._model):
            request_kwargs["temperature"] = temperature
        if reasoning_effort is not None:
            request_kwargs["extra_body"] = {
                "reasoning": {"effort": reasoning_effort}
            }
        resp = self._client.chat.completions.create(**request_kwargs)
        choice = resp.choices[0]
        content = choice.message.content
        _log_openrouter_response_anomaly(
            self._model,
            resp,
            choice,
            content,
            max_tokens,
            module=_infer_caller_module(),
            reasoning_effort=reasoning_effort,
        )
        return _AnthropicFakeResponse(content)


class AnthropicCompatWrapper:
    """
    Substituto drop-in para anthropic.Anthropic() que usa OpenRouter internamente.

    Suporta:
        client.messages.create(model=..., max_tokens=..., temperature=...,
                                messages=[...], system=...) → response.content[0].text

    O parâmetro `model` é ignorado — sempre usa o modelo configurado em INTERNAL_MODEL.
    """

    def __init__(self, openrouter_client, model: str = DEFAULT_MODEL):
        self.messages = _AnthropicFakeMessages(openrouter_client, model)
        logger.info(f"✅ AnthropicCompatWrapper inicializado (modelo: {model} via OpenRouter)")


# ============================================================
# ABSTRACT BASE CLASS (mantida para compatibilidade)
# ============================================================

class LLMProvider(ABC):
    """Interface abstrata para provedores de LLM"""

    @abstractmethod
    def get_response(
        self,
        prompt: str,
        temperature: float = 0.7,
        max_tokens: int = 2000
    ) -> str:
        """Gera resposta do LLM"""
        pass

    @abstractmethod
    def get_model_name(self) -> str:
        """Retorna nome do modelo sendo usado"""
        pass


# ============================================================
# OPENROUTER PROVIDER (PRIMÁRIO)
# ============================================================

class OpenRouterProvider(LLMProvider):
    """Provedor via OpenRouter — primário para todos os LLM calls."""

    def __init__(self, model: str = DEFAULT_MODEL):
        self.api_key = os.getenv("OPENROUTER_API_KEY")
        if not self.api_key:
            raise ValueError("❌ OPENROUTER_API_KEY não encontrado no .env")
        self.model = model
        logger.info(f"✅ OpenRouterProvider inicializado (modelo: {self.model})")

    def get_response(
        self,
        prompt: str,
        temperature: float = 0.7,
        max_tokens: int = 2000,
        reasoning_effort: Optional[str] = None,
    ) -> str:
        from openai import OpenAI
        client = OpenAI(base_url=OPENROUTER_BASE_URL, api_key=self.api_key)
        request_kwargs = {
            "model": self.model,
            "max_tokens": max_tokens,
            "messages": [{"role": "user", "content": prompt}],
        }
        # Claude 5.5 rejects non-default temperature (OpenRouter migration guide).
        # Omit the parameter for claude-*-5.5 while leaving all other models untouched.
        if temperature is not None and not _is_claude_5_5_model(self.model):
            request_kwargs["temperature"] = temperature
        if reasoning_effort is not None:
            request_kwargs["extra_body"] = {
                "reasoning": {"effort": reasoning_effort}
            }
        try:
            resp = client.chat.completions.create(**request_kwargs)
            choice = resp.choices[0]
            content = choice.message.content
            _log_openrouter_response_anomaly(
                self.model,
                resp,
                choice,
                content,
                max_tokens,
                module=_infer_caller_module(),
                reasoning_effort=reasoning_effort,
            )
            return content
        except Exception as e:
            logger.error(f"❌ Erro ao chamar OpenRouter: {e}")
            raise Exception(f"Erro ao chamar OpenRouter: {e}")

    def get_model_name(self) -> str:
        return f"OpenRouter ({self.model})"


# ============================================================
# CLAUDE PROVIDER (FALLBACK)
# ============================================================

class ClaudeProvider(LLMProvider):
    """Provedor Claude via Anthropic — fallback quando OpenRouter não disponível."""

    def __init__(self, model: str = "claude-sonnet-4-5-20250929"):
        self.api_key = os.getenv("ANTHROPIC_API_KEY")
        if not self.api_key:
            raise ValueError("❌ ANTHROPIC_API_KEY não encontrado no .env")
        self.model = model
        logger.info(f"✅ ClaudeProvider inicializado (modelo: {self.model})")

    def get_response(self, prompt: str, temperature: float = 0.7,
                     max_tokens: int = 2000,
                     reasoning_effort: Optional[str] = None) -> str:
        try:
            import anthropic
        except ImportError:
            raise ImportError("❌ Biblioteca 'anthropic' não instalada")
        try:
            client = anthropic.Anthropic(api_key=self.api_key)
            message = client.messages.create(
                model=self.model, max_tokens=max_tokens,
                temperature=temperature,
                messages=[{"role": "user", "content": prompt}]
            )
            return message.content[0].text
        except Exception as e:
            logger.error(f"❌ Erro ao chamar Claude API: {e}")
            raise Exception(f"Erro ao chamar Claude API: {e}")

    def get_model_name(self) -> str:
        return f"Claude ({self.model})"


# ============================================================
# FACTORY — OpenRouter primário, Claude fallback
# ============================================================

def create_llm_provider(provider_name: Optional[str] = None) -> LLMProvider:
    if os.getenv("OPENROUTER_API_KEY"):
        logger.info(f"🔧 Criando LLM Provider: OpenRouter ({DEFAULT_MODEL})")
        return OpenRouterProvider()
    logger.info("🔧 Criando LLM Provider: Claude (fallback)")
    return ClaudeProvider()


# ============================================================
# HELPER FUNCTION (compatibilidade)
# ============================================================

# Singleton global do provider (inicializado na primeira chamada)
_provider_instance: Optional[LLMProvider] = None

def get_llm_response(
    prompt: str,
    temperature: float = 0.7,
    max_tokens: int = 2000,
    reasoning_effort: Optional[str] = None,
) -> str:
    """
    Função auxiliar para obter resposta do LLM.

    Usa Claude Sonnet 4.5 como único provider.
    O provider é inicializado apenas uma vez (singleton).

    Args:
        prompt: Prompt para o LLM
        temperature: Temperatura (0.0 = determinístico, 1.0 = criativo)
        max_tokens: Máximo de tokens na resposta
        reasoning_effort: Esforço de raciocínio opcional para OpenRouter
            (ex.: "low"). Quando None, mantém o payload inalterado.

    Returns:
        Resposta do LLM como string

    Example:
        response = get_llm_response("Explique arquétipos junguianos", temperature=0.8)
    """

    global _provider_instance

    if _provider_instance is None:
        _provider_instance = create_llm_provider()
        logger.info(f"✅ LLM Provider ativado: {_provider_instance.get_model_name()}")

    if reasoning_effort is not None:
        return _provider_instance.get_response(
            prompt, temperature, max_tokens, reasoning_effort=reasoning_effort
        )
    return _provider_instance.get_response(prompt, temperature, max_tokens)


def get_current_model_name() -> str:
    """Retorna nome do modelo LLM atualmente ativo"""

    global _provider_instance

    if _provider_instance is None:
        _provider_instance = create_llm_provider()

    return _provider_instance.get_model_name()


def reset_provider():
    """Reseta o singleton do provider (útil para testes)"""
    global _provider_instance
    _provider_instance = None
    logger.info("🔄 LLM Provider resetado")


# ============================================================
# TESTES
# ============================================================

if __name__ == "__main__":
    """Testes básicos"""

    logging.basicConfig(level=logging.INFO)

    print("="*60)
    print("TESTE: LLM Provider (Claude Sonnet 4.5)")
    print("="*60)

    print(f"\nModelo configurado: {DEFAULT_MODEL}")

    try:
        response = get_llm_response(
            "Responda em uma palavra: qual a cor do céu?",
            max_tokens=10
        )
        print(f"✅ Claude respondeu: {response}")
        print(f"   Modelo: {get_current_model_name()}")
    except Exception as e:
        print(f"❌ Erro: {e}")

    print("\n" + "="*60)
    print("✅ Teste concluído")
    print("="*60)
