"""Recorded audition clips shared by the narrator and player voice pickers."""

from pathlib import Path

from ai_adventure.audio.tts_settings import (
    GEMINI_TTS_MODELS,
    gemini_voice_for_local_spec,
)
from ai_adventure.audio.voices import KOKORO_VOICES


PREVIEW_DIRECTORY = Path(__file__).with_name("voice_previews")
PREVIEW_TEXT = "The road winds through the forest. Beyond the trees, a lantern glows."


def preview_key(engine: str, voice: str) -> str | None:
    """Return the filename stem for an engine's actual preset voice."""
    if engine in GEMINI_TTS_MODELS:
        return gemini_voice_for_local_spec(voice).casefold()
    return voice if voice in KOKORO_VOICES.values() else None
