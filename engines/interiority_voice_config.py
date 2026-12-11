"""Shared explicit loader for the configured M3 voice generator."""
from __future__ import annotations

import importlib
import os
from typing import Any


def configured_voice_generator() -> Any:
    """Load only an explicitly configured module:callable, or return None."""
    target = os.environ.get("JUNGAGENT_VOICE_GENERATOR", "").strip()
    if not target:
        return None
    module_name, separator, attribute = target.partition(":")
    if not separator or not module_name or not attribute:
        raise ValueError("voice_generator_configuration_invalid")
    generator = getattr(importlib.import_module(module_name), attribute)
    if not callable(generator):
        raise ValueError("voice_generator_configuration_invalid")
    return generator
