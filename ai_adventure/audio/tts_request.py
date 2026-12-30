"""Synthesis request shared by narration and TTS backends."""

from collections.abc import Callable
from dataclasses import dataclass, field

from ai_adventure.audio.tts_settings import LOCAL_TTS_ENGINE
from ai_adventure.text_sanitization import EnglishTextNormalization


@dataclass
class TTSSynthesisMetrics:
    """Optional diagnostics for one synthesis request."""

    backend: str | None = None
    model: str | None = None
    language: str | None = None
    voice: str | None = None
    prepared_characters: int | None = None
    audio_ms: float | None = None
    initialization_ms: float | None = None
    failure_reason: str | None = None
    error_type: str | None = None
    normalization: EnglishTextNormalization = field(default_factory=EnglishTextNormalization)


@dataclass(frozen=True)
class TTSSpeechPassage:
    """One speaker's text within a single cloud synthesis request."""

    text: str
    speaker: str
    voice: str
    speed: float


@dataclass(frozen=True)
class TTSRequest:
    """A single text-to-speech synthesis request."""

    text: str
    voice: str
    speed: float = 1.0
    language: str = "en-us"
    metrics: TTSSynthesisMetrics | None = field(default=None, repr=False, compare=False)
    engine: str = LOCAL_TTS_ENGINE
    is_cancelled: Callable[[], bool] | None = field(default=None, repr=False, compare=False)
    passages: tuple[TTSSpeechPassage, ...] = ()
