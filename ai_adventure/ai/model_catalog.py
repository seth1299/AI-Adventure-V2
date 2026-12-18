from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ai_adventure.ai.image_styles import DEFAULT_IMAGE_STYLE, normalize_image_style


# Stable models for standard Gemini Developer API text and image requests.
# Ratings compare this catalog and are editorial, based on price and model positioning.
MODEL_CATALOG_REVIEWED_DATE = "2026-12-16"
FLASH_RATE_CHANGE_DATE = "2027-01-01"

DEFAULT_TEXT_MODEL = "gemini-3.5-flash-lite"
DEFAULT_IMAGE_MODEL = "gemini-3.1-flash-lite-image"


def _text_option(model, label, description, *, ratings, input_rate, output_rate, cached_rate,
                 free_tier=True, faster_thinking="minimal", scheduled_increase=False):
    return {
        "value": model, "label": label, "description": description,
        "cost_rating": ratings[0], "intelligence_rating": ratings[1], "speed_rating": ratings[2],
        "url": f"https://aistudio.google.com/docs/models/{model}", "free_tier": free_tier,
        "rates": {"input": input_rate, "output": output_rate, "cached_input": cached_rate},
        "scheduled_increase": scheduled_increase, "faster_thinking": faster_thinking,
    }


def _image_option(model, label, description, *, ratings, input_rate, text_rate, image_rate, size_prices):
    return {
        "value": model, "label": label, "description": description,
        "cost_rating": ratings[0], "quality_rating": ratings[1], "speed_rating": ratings[2],
        "url": f"https://aistudio.google.com/docs/models/{model}", "free_tier": False,
        "rates": {"input": input_rate, "output": text_rate, "image": image_rate},
        "size_prices": size_prices,
    }


TEXT_MODEL_OPTIONS: tuple[dict[str, Any], ...] = (
    _text_option("gemini-4-carbon", "Gemini 4 Carbon", "Flagship reasoning for complex scenes and long-running plots.",
                 ratings=(10, 10, 5), input_rate=4.0, output_rate=20.0, cached_rate=0.20,
                 free_tier=False, faster_thinking="low"),
    _text_option("gemini-4-neon", "Gemini 4 Neon", "Frontier reasoning with faster task completion than Carbon.",
                 ratings=(9, 10, 7), input_rate=3.0, output_rate=15.0, cached_rate=0.15,
                 free_tier=False, faster_thinking="low"),
    _text_option("gemini-4-hydrogen", "Gemini 4 Hydrogen", "A faster Gemini 4 model for interactive narration and everyday tasks.",
                 ratings=(7, 9, 8), input_rate=1.5, output_rate=7.5, cached_rate=0.075,
                 faster_thinking="low"),
    _text_option("gemini-3.8-flash", "Gemini 3.8 Flash", "The strongest Gemini 3 Flash model for complex reasoning and structured output.",
                 ratings=(6, 9, 8), input_rate=0.75, output_rate=3.75, cached_rate=0.075,
                 faster_thinking="low", scheduled_increase=True),
    _text_option("gemini-3.6-flash", "Gemini 3.6 Flash", "General-purpose Flash with a minimal-thinking option for faster turns.",
                 ratings=(6, 8, 9), input_rate=0.75, output_rate=3.75, cached_rate=0.075, scheduled_increase=True),
    _text_option("gemini-3.5-flash-lite", "Gemini 3.5 Flash-Lite", "Low-latency text generation for everyday turns at a lower cost.",
                 ratings=(4, 6, 9), input_rate=0.30, output_rate=2.50, cached_rate=0.03),
    _text_option("gemini-3.1-flash-lite", "Gemini 3.1 Flash-Lite", "Budget-friendly text generation for lightweight turns.",
                 ratings=(3, 5, 9), input_rate=0.25, output_rate=1.50, cached_rate=0.025),
)

IMAGE_MODEL_OPTIONS: tuple[dict[str, Any], ...] = (
    _image_option("gemini-nano-banana-3", "Nano Banana 3", "Current flagship for detailed artwork and complex edits, with output up to 8K in the API.",
                  ratings=(5, 10, 8), input_rate=1.50, text_rate=7.50, image_rate=30.0,
                  size_prices={"1K": 0.0336, "2K": 0.0504, "4K": 0.113, "8K": 0.3402}),
    _image_option("gemini-nano-banana-2.1", "Nano Banana 2.1", "General-purpose image generation and conversational edits, with API output up to 4K.",
                  ratings=(5, 8, 8), input_rate=1.50, text_rate=7.50, image_rate=30.0,
                  size_prices={"1K": 0.0336, "2K": 0.0504, "4K": 0.113}),
    _image_option("gemini-3.1-flash-lite-image", "Nano Banana 2 Lite", "Fast 1K image generation and editing with the lowest input-token price in this picker.",
                  ratings=(4, 6, 10), input_rate=0.25, text_rate=1.50, image_rate=30.0,
                  size_prices={"1K": 0.0336}),
    _image_option("gemini-3-pro-image", "Nano Banana Pro", "Earlier professional-grade model for detailed image generation and editing, up to 4K.",
                  ratings=(10, 9, 4), input_rate=2.0, text_rate=12.0, image_rate=120.0,
                  size_prices={"1K": 0.134, "2K": 0.134, "4K": 0.24}),
)

KNOWN_TEXT_MODELS = frozenset(option["value"] for option in TEXT_MODEL_OPTIONS)
KNOWN_IMAGE_MODELS = frozenset(option["value"] for option in IMAGE_MODEL_OPTIONS)

_TEXT_MODEL_BY_VALUE = {option["value"]: option for option in TEXT_MODEL_OPTIONS}
_IMAGE_MODEL_BY_VALUE = {option["value"]: option for option in IMAGE_MODEL_OPTIONS}


def normalize_text_model(value: Any) -> str:
    """Returns an approved GA text-output model id."""

    model = _normalize_model_id(value)
    if model == "gemini-4-argon":
        return "gemini-4-carbon"
    if model == "gemini-3.5-flash":
        return "gemini-3.6-flash"
    if model in {
        "gemini-3.7-flash", "gemini-2.5-pro", "gemini-2.5-flash", "gemini-2.5-flash-lite",
        "gemini-2.0-flash", "gemini-2.0-flash-lite", "gemini-1.5-pro", "gemini-1.5-flash",
    }:
        return "gemini-3.8-flash"
    return model if model in KNOWN_TEXT_MODELS else DEFAULT_TEXT_MODEL


def normalize_image_model(value: Any) -> str:
    """Returns an approved GA image-output model id."""

    model = _normalize_model_id(value)
    if model in {"gemini-3.1-flash-image", "gemini-2.5-flash-image"}:
        return "gemini-nano-banana-2.1"
    return model if model in KNOWN_IMAGE_MODELS else DEFAULT_IMAGE_MODEL


def text_model_metadata(value: Any) -> Mapping[str, Any]:
    """Returns display metadata for one normalized text model."""

    return _TEXT_MODEL_BY_VALUE[normalize_text_model(value)]


def image_model_metadata(value: Any) -> Mapping[str, Any]:
    """Returns display metadata for one normalized image model."""

    return _IMAGE_MODEL_BY_VALUE[normalize_image_model(value)]


def standard_text_rates(metadata: Mapping[str, Any], date: str) -> dict[str, float]:
    """Return standard text rates at the specified ISO date."""
    multiplier = 2 if metadata["scheduled_increase"] and date >= FLASH_RATE_CHANGE_DATE else 1
    return {name: rate * multiplier for name, rate in metadata["rates"].items()}


def thinking_config_for_text_model(model: Any, *, smarter: bool) -> dict[str, Any]:
    """Return a thinking level accepted by the selected model."""
    return {"thinking_level": "high" if smarter else text_model_metadata(model)["faster_thinking"]}


def normalize_image_preferences(value: Any) -> dict[str, Any]:
    """Normalizes the new-game image-generation choices."""

    raw = value if isinstance(value, Mapping) else {}
    return {
        "enabled": _bool_value(raw.get("enabled"), True),
        "model": normalize_image_model(raw.get("model")),
        "style": normalize_image_style(raw.get("style", DEFAULT_IMAGE_STYLE)),
    }


def _normalize_model_id(value: Any) -> str:
    model = str(value or "").strip().casefold()
    if model.startswith("models/"):
        model = model.removeprefix("models/")
    return model


def _bool_value(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().casefold()
        if normalized in {"true", "yes", "on", "1"}:
            return True
        if normalized in {"false", "no", "off", "0"}:
            return False
    return default
