import logging
import os
from typing import Optional

logger = logging.getLogger(__name__)

TRUE_VALUES = {"1", "true", "yes", "on"}
FALSE_VALUES = {"0", "false", "no", "off"}


def _normalized_env(name: str, default: str) -> str:
    return os.getenv(name, default).strip().lower()


def env_flag(name: str, default: bool = False) -> bool:
    raw_value = _normalized_env(name, "true" if default else "false")
    return raw_value in TRUE_VALUES


def unsafe_admin_endpoints_enabled() -> bool:
    return env_flag("ENABLE_UNSAFE_ADMIN_ENDPOINTS", default=False)


def proactive_messages_enabled() -> bool:
    from instance_config import PROACTIVE_ENABLED

    return PROACTIVE_ENABLED


def telegram_non_reply_enabled() -> bool:
    """Fail-closed master switch for platform-initiated Telegram outbound sends.

    Direct replies to user-initiated Telegram messages are unaffected.
    Defaults to False; requires explicit opt-in via TELEGRAM_NON_REPLY_ENABLED.
    """
    return env_flag("TELEGRAM_NON_REPLY_ENABLED", default=False)


def allow_telegram_non_reply(path: str, log: Optional[logging.Logger] = None) -> bool:
    """Check the Telegram non-reply switch and log one content-free line when blocking."""
    if telegram_non_reply_enabled():
        return True
    target_logger = log or logger
    target_logger.info(
        "TELEGRAM OUTBOUND blocked: path=%s reason=telegram_non_reply_disabled",
        path,
    )
    return False


def should_use_secure_cookie(request) -> bool:
    raw_value = _normalized_env("SESSION_COOKIE_SECURE", "auto")

    if raw_value in TRUE_VALUES:
        return True

    if raw_value in FALSE_VALUES:
        return False

    forwarded_proto = request.headers.get("x-forwarded-proto", "")
    if forwarded_proto:
        primary_proto = forwarded_proto.split(",")[0].strip().lower()
        if primary_proto:
            return primary_proto == "https"

    return request.url.scheme.lower() == "https"
