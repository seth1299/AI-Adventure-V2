from __future__ import annotations

import logging
import os
import re
import tempfile
import time
import uuid
from abc import ABC, abstractmethod
from concurrent.futures import CancelledError
import importlib
from pathlib import Path
from collections.abc import Callable
from typing import Any, ClassVar, Literal, cast

from ai_adventure.audio.ssmd import strip_ssmd_markup_for_plain_tts
from ai_adventure.audio.pronunciation import (
    strip_phoneme_overrides,
)
from ai_adventure.audio.tts_request import TTSRequest
from ai_adventure.audio.tts_settings import (
    GEMINI_TTS_MODELS,
    normalize_narrator_voice_spec,
    parse_voice_blend_spec,
)
from ai_adventure.audio.voices import (
    DEFAULT_NARRATOR_VOICE,
    KOKORO_VOICES,
)
from ai_adventure.text_sanitization import sanitize_english_text


LOGGER = logging.getLogger(__name__)
PYKOKORO_MODEL_QUALITY = "q8"
PYKOKORO_SPACY_MODEL = "en_core_web_sm"
_PHONEMIZER_MISMATCH_WARNING_RE = re.compile(
    r"^words count mismatch on \d+(?:\.\d+)?% of the lines \(\d+/\d+\)$"
)
PykokoroModelQuality = Literal[
    "fp32",
    "fp16",
    "fp16-gpu",
    "q8",
    "q8f16",
    "q4",
    "q4f16",
    "uint8",
    "uint8f16",
]


class _BenignPhonemizerWarningFilter(logging.Filter):
    """Suppresses one known-benign phonemizer summary warning."""

    def filter(self, record: logging.LogRecord) -> bool:
        return not _PHONEMIZER_MISMATCH_WARNING_RE.fullmatch(record.getMessage())


def _configure_phonemizer_warning_filter() -> None:
    """Hides only the recurring benign Kokoro phonemizer summary warning."""

    phonemizer_logger = logging.getLogger("phonemizer")
    if any(
        isinstance(log_filter, _BenignPhonemizerWarningFilter)
        for log_filter in phonemizer_logger.filters
    ):
        return
    phonemizer_logger.addFilter(_BenignPhonemizerWarningFilter())


def _configure_kokoro_cli_no_console_windows() -> None:
    """Prevent the espeak CLI fallback from flashing a console on Windows.

    kokorog2p normally uses the native espeak library, but falls back to its
    CLI wrapper when that library cannot be loaded.  The wrapper launches
    ``espeak-ng`` with ``subprocess.run`` and does not set Windows' hidden
    console flag.  Keep the fallback available while limiting the fix to that
    third-party module instead of changing subprocess behavior application-wide.
    """

    if os.name != "nt":
        _configure_phonemizer_warning_filter()
        return

    _configure_phonemizer_warning_filter()

    try:
        cli_wrapper: Any = importlib.import_module(
            "kokorog2p.backends.espeak.cli_wrapper"
        )
    except ImportError:
        return

    if getattr(cli_wrapper, "_ai_adventure_no_console", False):
        return

    import subprocess

    original_subprocess = cli_wrapper.subprocess

    class _SubprocessProxy:
        def run(self, *args: Any, **kwargs: Any) -> Any:
            kwargs.setdefault("creationflags", subprocess.CREATE_NO_WINDOW)
            return subprocess.run(*args, **kwargs)

        def __getattr__(self, name: str) -> Any:
            return getattr(original_subprocess, name)

    cli_wrapper.subprocess = _SubprocessProxy()
    cli_wrapper._ai_adventure_no_console = True


class TTSEngine(ABC):
    """Abstract text-to-speech engine."""

    DEFAULT_VOICE: ClassVar[str] = ""
    backend: ClassVar[str] = "unknown"
    model: str | None = None

    def get_available_voices(self) -> dict[str, str]:
        """Returns display-name-to-engine-voice mappings."""

        return {}

    def get_default_voice(self) -> str:
        """Returns the engine's default voice identifier."""

        return self.DEFAULT_VOICE

    @abstractmethod
    def synthesize_to_file(self, request: TTSRequest) -> Path:
        """Synthesizes request text to an audio file."""


class PyKokoroTTSEngine(TTSEngine):
    """PyKokoro pipeline TTS engine with SSMD and voice blending support."""

    DEFAULT_VOICE: ClassVar[str] = DEFAULT_NARRATOR_VOICE
    AVAILABLE_VOICES: ClassVar[dict[str, str]] = KOKORO_VOICES
    backend = "pykokoro"

    def __init__(
        self,
        *,
        output_directory: str | Path | None = None,
        model_quality: str = PYKOKORO_MODEL_QUALITY,
    ) -> None:
        """Initializes the PyKokoro pipeline wrappers."""

        _configure_kokoro_cli_no_console_windows()
        from pykokoro import KokoroPipeline, PipelineConfig
        from pykokoro.generation_config import GenerationConfig
        from pykokoro.tokenizer import TokenizerConfig
        from pykokoro.voice_manager import VoiceBlend

        self.spacy_model = _resolve_pykokoro_spacy_model()
        self.output_directory = Path(output_directory or tempfile.gettempdir())
        self.output_directory.mkdir(parents=True, exist_ok=True)
        self._KokoroPipeline = KokoroPipeline
        self._PipelineConfig = PipelineConfig
        self._GenerationConfig = GenerationConfig
        self._TokenizerConfig = TokenizerConfig
        self._VoiceBlend = VoiceBlend
        self.model_quality: PykokoroModelQuality = _normalize_pykokoro_model_quality(
            model_quality
        )
        self.model = f"kokoro-{self.model_quality}"
        self._pipeline_cache: dict[tuple[str, float, str], Any] = {}
        LOGGER.info("PyKokoro TTS initialized with %s model quality.", self.model_quality)

    def get_available_voices(self) -> dict[str, str]:
        """Returns Kokoro voice choices."""

        return dict(self.AVAILABLE_VOICES)

    def synthesize_to_file(self, request: TTSRequest) -> Path:
        """Synthesizes SSMD-aware text into a WAV file."""

        import soundfile as sf

        metrics = request.metrics
        clean_text = sanitize_english_text(
            strip_phoneme_overrides(request.text),
            normalization=metrics.normalization if metrics is not None else None,
        )
        if metrics is not None:
            metrics.prepared_characters = len(clean_text)
        if not clean_text:
            if metrics is not None:
                metrics.failure_reason = "empty_prepared_text"
            raise ValueError("Cannot synthesize empty text.")

        output_path = self.output_directory / f"ai_adventure_tts_{uuid.uuid4().hex}.wav"
        voice_spec = normalize_narrator_voice_spec(request.voice or self.DEFAULT_VOICE)
        speed = max(0.5, min(2.0, float(request.speed)))
        language_code = str(request.language or "en-us").strip() or "en-us"
        if metrics is not None:
            metrics.language = language_code
        pipeline = self._pipeline_for(voice_spec, speed, language_code)
        result = pipeline.run(clean_text)
        sample_rate = int(getattr(result, "sample_rate", 24000) or 24000)
        sf.write(
            str(output_path),
            result.audio,
            sample_rate,
        )
        if metrics is not None:
            metrics.audio_ms = round(len(result.audio) * 1000 / sample_rate, 2)
        return output_path

    def _pipeline_for(self, voice_spec: str, speed: float, language_code: str) -> Any:
        """Returns a cached pipeline for one voice/speed/language tuple."""

        cache_key = (voice_spec, round(speed, 3), language_code)

        if cache_key in self._pipeline_cache:
            return self._pipeline_cache[cache_key]

        generation = self._GenerationConfig(
            lang=language_code,
            speed=speed,
            pause_mode="auto",
            pause_clause=0.25,
            pause_sentence=0.55,
            pause_paragraph=0.95,
            pause_variance=0.05,
        )
        config = self._PipelineConfig(
            voice=self._voice_for_spec(voice_spec),
            model_quality=self.model_quality,
            generation=generation,
            tokenizer_config=self._TokenizerConfig(
                spacy_model=self.spacy_model,
                spacy_model_size="sm",
            ),
        )
        pipeline = self._KokoroPipeline(config)
        self._pipeline_cache[cache_key] = pipeline
        return pipeline

    def _voice_for_spec(self, voice_spec: str) -> Any:
        """Returns a PyKokoro voice id or VoiceBlend."""

        blend = parse_voice_blend_spec(voice_spec)

        if blend is None:
            return voice_spec

        return self._VoiceBlend.parse(
            f"{blend['voice_a']}:{blend['voice_a_weight']},"
            f"{blend['voice_b']}:{blend['voice_b_weight']}"
        )


class KokoroOnnxTTSEngine(TTSEngine):
    """Local Kokoro-ONNX TTS engine."""

    DEFAULT_VOICE: ClassVar[str] = DEFAULT_NARRATOR_VOICE
    AVAILABLE_VOICES: ClassVar[dict[str, str]] = KOKORO_VOICES
    backend = "kokoro_onnx"
    LANGUAGE_BY_VOICE_PREFIX: ClassVar[dict[str, str]] = {
        "a": "en-us",
        "b": "en-gb",
        "e": "es",
        "f": "fr-fr",
        "h": "hi",
        "i": "it",
        "p": "pt-br",
        "z": "zh",
    }

    def __init__(
        self,
        *,
        model_path: str | Path,
        voices_path: str | Path,
        output_directory: str | Path | None = None,
    ) -> None:
        """Initializes Kokoro once so chunked narration can reuse it."""

        _configure_kokoro_cli_no_console_windows()
        from kokoro_onnx import Kokoro

        self.model_path = Path(model_path)
        self.model = self.model_path.name
        self.voices_path = Path(voices_path)
        self.output_directory = Path(output_directory or tempfile.gettempdir())
        self.output_directory.mkdir(parents=True, exist_ok=True)

        if not self.model_path.exists():
            raise FileNotFoundError(f"Kokoro model file not found: {self.model_path}")

        if not self.voices_path.exists():
            raise FileNotFoundError(f"Kokoro voices file not found: {self.voices_path}")

        self._kokoro = Kokoro(str(self.model_path), str(self.voices_path))
        LOGGER.info("Kokoro-ONNX TTS initialized.")

    def get_available_voices(self) -> dict[str, str]:
        """Returns Kokoro voice choices."""

        return dict(self.AVAILABLE_VOICES)

    def synthesize_to_file(self, request: TTSRequest) -> Path:
        """Synthesizes text into a WAV file."""

        import soundfile as sf

        metrics = request.metrics
        annotated_text = sanitize_english_text(
            strip_phoneme_overrides(request.text),
            normalization=metrics.normalization if metrics is not None else None,
        )
        clean_text = strip_ssmd_markup_for_plain_tts(annotated_text)
        if metrics is not None:
            metrics.prepared_characters = len(clean_text)
        if not clean_text:
            if metrics is not None:
                metrics.failure_reason = "empty_prepared_text"
            raise ValueError("Cannot synthesize empty text.")

        output_path = self.output_directory / f"ai_adventure_tts_{uuid.uuid4().hex}.wav"
        voice_id = normalize_narrator_voice_spec(request.voice or self.DEFAULT_VOICE)
        voice = self._voice_for_spec(voice_id)
        blend = parse_voice_blend_spec(voice_id)
        language_voice_id = str(blend["voice_a"]) if blend is not None else voice_id
        language_code = self.LANGUAGE_BY_VOICE_PREFIX.get(
            language_voice_id[:1].lower(),
            str(request.language or "en-us").strip() or "en-us",
        )
        if metrics is not None:
            metrics.language = language_code

        create_kwargs: dict[str, Any] = {
            "voice": voice,
            "speed": max(0.5, min(2.0, float(request.speed))),
            "lang": language_code,
        }

        samples, sample_rate = self._kokoro.create(
            clean_text,
            **create_kwargs,
        )
        sf.write(str(output_path), samples, sample_rate)
        if metrics is not None:
            metrics.audio_ms = round(len(samples) * 1000 / sample_rate, 2)
        return output_path

    def _voice_for_spec(self, voice_spec: str) -> Any:
        """Returns either a voice id or a blended Kokoro style vector."""

        blend = parse_voice_blend_spec(voice_spec)

        if blend is None:
            return voice_spec

        voice_a = self._kokoro.get_voice_style(str(blend["voice_a"]))
        voice_b = self._kokoro.get_voice_style(str(blend["voice_b"]))
        weight_a = float(blend["voice_a_weight"]) / 100.0
        weight_b = 1.0 - weight_a
        return (voice_a * weight_a + voice_b * weight_b).astype("float32")


class TTSManager:
    """Facade for whichever TTS engine is currently available."""

    def __init__(
        self,
        engine: TTSEngine | None = None,
        disabled_reason: str = "",
        *,
        engine_factory: Callable[[], TTSEngine] | None = None,
        default_voice: str = "",
        available_voices: dict[str, str] | None = None,
        gemini_engine_factory: Callable[[str], TTSEngine] | None = None,
    ) -> None:
        self.engine = engine
        self.disabled_reason = disabled_reason.strip()
        self._engine_factory = engine_factory
        self._gemini_engine_factory = gemini_engine_factory
        self._default_voice = default_voice
        self._available_voices = available_voices or {}

    @property
    def is_available(self) -> bool:
        """Returns True when a TTS engine is ready."""

        return any((self.engine, self._engine_factory, self._gemini_engine_factory))

    def synthesize_to_file(self, request: TTSRequest) -> Path | None:
        """Synthesizes speech using the active engine, if available."""

        metrics = request.metrics
        try:
            if request.engine in GEMINI_TTS_MODELS:
                if metrics is not None:
                    metrics.backend = "gemini"
                    metrics.model = request.engine
                engine = self._gemini_engine_factory(request.engine) if self._gemini_engine_factory else None
            else:
                initialization_ms = self._ensure_engine()
                if metrics is not None:
                    metrics.initialization_ms = initialization_ms
                engine = self.engine
            if engine is None:
                if metrics is not None:
                    metrics.failure_reason = "engine_unavailable"
                LOGGER.warning("Selected TTS engine is unavailable.")
                return None
            if metrics is not None:
                metrics.backend = engine.backend
                metrics.model = engine.model
            return engine.synthesize_to_file(request)
        except CancelledError:
            return None
        except Exception as error:
            if metrics is not None:
                metrics.failure_reason = metrics.failure_reason or "engine_error"
                metrics.error_type = type(error).__name__
            LOGGER.warning("TTS synthesis failed (%s).", type(error).__name__)
            return None

    def get_available_voices(self) -> dict[str, str]:
        """Returns voices supported by the active engine."""

        if self.engine is None:
            return dict(self._available_voices)

        return self.engine.get_available_voices()

    def get_default_voice(self) -> str:
        """Returns the active engine's default voice."""

        if self.engine is None:
            return self._default_voice

        return self.engine.get_default_voice()

    def _ensure_engine(self) -> float | None:
        """Lazily initialize the engine and return the time spent if attempted."""

        if self.engine is not None or self._engine_factory is None:
            return None

        started = time.perf_counter()
        try:
            self.engine = self._engine_factory()
            self._engine_factory = None
            self.disabled_reason = ""
        except Exception as error:
            self.disabled_reason = f"Failed to initialize TTS engine: {error}"
            self._engine_factory = None
            LOGGER.warning(self.disabled_reason)
        return round((time.perf_counter() - started) * 1000, 2)


def create_tts_manager(
    *,
    model_path: str | Path,
    voices_path: str | Path,
    output_directory: str | Path,
    gemini_api_key_path: Path | None = None,
) -> TTSManager:
    """Creates the default local Kokoro TTS manager."""

    def create_cloud_engine(model: str) -> TTSEngine:
        from ai_adventure.audio.tts.gemini_tts import GeminiTTSEngine

        return GeminiTTSEngine(
            model=model, api_key_path=gemini_api_key_path, output_directory=Path(output_directory),
        )

    return TTSManager(
        engine_factory=lambda: _create_preferred_tts_engine(
            model_path=model_path,
            voices_path=voices_path,
            output_directory=output_directory,
        ),
        default_voice=KokoroOnnxTTSEngine.DEFAULT_VOICE,
        available_voices=KokoroOnnxTTSEngine.AVAILABLE_VOICES,
        gemini_engine_factory=create_cloud_engine if gemini_api_key_path is not None else None,
    )


def _create_preferred_tts_engine(
    *,
    model_path: str | Path,
    voices_path: str | Path,
    output_directory: str | Path,
) -> TTSEngine:
    """Creates the configured Kokoro engine, defaulting to kokoro-onnx."""

    if _preferred_tts_engine_name() == "pykokoro":
        try:
            return PyKokoroTTSEngine(output_directory=output_directory)
        except ImportError as error:
            LOGGER.info("PyKokoro is unavailable; using kokoro-onnx fallback: %s", error)
        except Exception as error:
            LOGGER.warning(
                "PyKokoro initialization failed; using kokoro-onnx fallback: %s",
                error,
            )

    try:
        return KokoroOnnxTTSEngine(
            model_path=model_path,
            voices_path=voices_path,
            output_directory=output_directory,
        )
    except Exception as onnx_error:
        LOGGER.warning(
            "Kokoro-ONNX initialization failed; trying PyKokoro fallback: %s",
            onnx_error,
        )

    return PyKokoroTTSEngine(output_directory=output_directory)


def _preferred_tts_engine_name() -> str:
    """Returns the configured TTS engine preference."""

    value = str(os.getenv("AI_ADVENTURE_TTS_ENGINE", "")).strip().casefold()

    if value in {"pykokoro", "py-kokoro", "py_kokoro"}:
        return "pykokoro"

    return "kokoro_onnx"


def _normalize_pykokoro_model_quality(value: str) -> PykokoroModelQuality:
    """Returns a supported PyKokoro model quality, defaulting to Q8."""

    clean_value = str(value or "").strip().casefold()

    if clean_value in {
        "fp32",
        "fp16",
        "fp16-gpu",
        "q8",
        "q8f16",
        "q4",
        "q4f16",
        "uint8",
        "uint8f16",
    }:
        return cast(PykokoroModelQuality, clean_value)

    return cast(PykokoroModelQuality, PYKOKORO_MODEL_QUALITY)


def _resolve_pykokoro_spacy_model() -> str:
    """Returns a spaCy model name or path PyKokoro can load for tokenization."""

    import spacy

    configured_path = str(os.getenv("AI_ADVENTURE_SPACY_MODEL_PATH", "")).strip()

    if configured_path:
        spacy_path = Path(configured_path)
        if spacy_path.exists():
            spacy.load(spacy_path)
            return str(spacy_path)

        LOGGER.warning("Configured spaCy model path does not exist: %s", spacy_path)

    try:
        spacy.load(PYKOKORO_SPACY_MODEL)
        return PYKOKORO_SPACY_MODEL
    except OSError:
        model_package = importlib.import_module(PYKOKORO_SPACY_MODEL)
        package_path = Path(str(model_package.__file__)).resolve().parent
        spacy.load(package_path)
        return str(package_path)
