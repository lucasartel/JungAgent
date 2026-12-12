"""Shared explicit loader for the configured M3 voice generator."""
from __future__ import annotations

import importlib
import os
from typing import Any


def configured_voice_generator(*, isolated: bool = False) -> Any:
    """Load an explicit generator, optionally creating request-local state."""
    target = os.environ.get("JUNGAGENT_VOICE_GENERATOR", "").strip()
    if not target:
        return None
    module_name, separator, attribute = target.partition(":")
    if not separator or not module_name or not attribute:
        raise ValueError("voice_generator_configuration_invalid")
    module = importlib.import_module(module_name)
    generator = getattr(module, attribute)
    if not callable(generator):
        raise ValueError("voice_generator_configuration_invalid")
    if isolated:
        factory = getattr(module, "create_voice_generator", None)
        if callable(factory) and attribute == "generate_voice":
            return factory()
    return generator
