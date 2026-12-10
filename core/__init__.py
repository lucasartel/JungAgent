"""Core package with lazy compatibility exports.

Importing ``core.db`` modules must not eagerly load optional LLM providers.
"""
from importlib import import_module

_EXPORTS = {
    "ArchetypeInsight": ("core.models", "ArchetypeInsight"),
    "ArchetypeConflict": ("core.models", "ArchetypeConflict"),
    "Config": ("core.config", "Config"),
    "OpenAICompatibleEmbeddings": ("core.embeddings", "OpenAICompatibleEmbeddings"),
    "HybridDatabaseManager": ("core.database", "HybridDatabaseManager"),
    "ConflictDetector": ("core.conflict_detector", "ConflictDetector"),
    "JungianEngine": ("core.engine", "JungianEngine"),
    "send_to_xai": ("core.utils", "send_to_xai"),
    "send_to_llm": ("core.utils", "send_to_llm"),
    "create_user_hash": ("core.utils", "create_user_hash"),
    "format_conflict_for_display": ("core.utils", "format_conflict_for_display"),
    "format_archetype_info": ("core.utils", "format_archetype_info"),
}
__all__ = [*_EXPORTS, "DatabaseManager"]


def __getattr__(name):
    if name == "DatabaseManager":
        return __getattr__("HybridDatabaseManager")
    try:
        module_name, attribute = _EXPORTS[name]
    except KeyError as exc:
        raise AttributeError(name) from exc
    value = getattr(import_module(module_name), attribute)
    globals()[name] = value
    return value
