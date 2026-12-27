# -*- coding: utf-8 -*-
"""Zero-cost translation helpers (web chat prompt-pack bridge & optional free-tier APIs)."""
from autosub.translate.prompt_pack import (
    apply_web_translations,
    export_web_prompt_pack,
    parse_web_translation_reply,
)

__all__ = [
    "export_web_prompt_pack",
    "parse_web_translation_reply",
    "apply_web_translations",
]
