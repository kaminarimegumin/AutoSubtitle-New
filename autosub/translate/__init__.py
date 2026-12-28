# -*- coding: utf-8 -*-
"""Zero-cost translation helpers (web chat prompt-pack bridge & optional free-tier APIs)."""
from autosub.translate.api_translator import (
    discover_gemini_models,
    is_allowed_free_gemini_model,
    load_dotenv_keys,
    resolve_free_gemini_chain,
    translate_tracks,
)
from autosub.translate.prompt_pack import (
    apply_web_translations,
    export_web_prompt_pack,
    parse_web_translation_reply,
)

__all__ = [
    "export_web_prompt_pack",
    "parse_web_translation_reply",
    "apply_web_translations",
    "load_dotenv_keys",
    "is_allowed_free_gemini_model",
    "discover_gemini_models",
    "resolve_free_gemini_chain",
    "translate_tracks",
]
