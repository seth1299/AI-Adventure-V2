"""Gemini audio-output backend for chunked narration."""

from __future__ import annotations

import base64
import io
import logging
import time
import wave
from pathlib import Path
from uuid import uuid4

from ai_adventure.ai.gemini_client import create_gemini_client
from ai_adventure.ai.request_metrics import measured_operation, record_attempt
from ai_adventure.app.api_key_store import read_api_key
from ai_adventure.app.features import is_ai_enabled
from ai_adventure.audio.gemini_tts_pacing import GEMINI_TTS_PACER, retry_delay_seconds
from ai_adventure.audio.pronunciation import strip_phoneme_overrides
from ai_adventure.audio.ssmd import strip_ssmd_markup_for_plain_tts
from ai_adventure.audio.tts.tts_manager import TTSEngine
from ai_adventure.audio.tts_request import TTSRequest
from ai_adventure.audio.tts_settings import GEMINI_TTS_MODELS, gemini_voice_for_local_spec
from ai_adventure.text_sanitization import sanitize_english_text


LOGGER = logging.getLogger(__name__)


class GeminiTTSEngine(TTSEngine):
    """Generate one WAV per narration chunk via Gemini Interactions."""

    backend = "gemini"

    def __init__(self, *, model: str, api_key_path: Path, output_directory: Path) -> None:
        if model not in GEMINI_TTS_MODELS:
            raise ValueError("Unsupported Gemini TTS model.")
        self.model = model
        self.api_key_path = api_key_path
        self.output_directory = output_directory

    def synthesize_to_file(self, request: TTSRequest) -> Path:
        metrics = request.metrics
        voice = gemini_voice_for_local_spec(request.voice)
        text = strip_ssmd_markup_for_plain_tts(sanitize_english_text(
            strip_phoneme_overrides(request.text),
            normalization=metrics.normalization if metrics is not None else None,
        ))
        if metrics is not None:
            metrics.voice = voice
            metrics.language = "auto"
            metrics.prepared_characters = len(text)
        if not text:
            if metrics is not None:
                metrics.failure_reason = "empty_prepared_text"
            raise ValueError("Cannot synthesize empty text.")
        if not is_ai_enabled():
            if metrics is not None:
                metrics.failure_reason = "gemini_disabled"
            raise RuntimeError("Gemini is disabled.")
        api_key = read_api_key(self.api_key_path)
        if not api_key:
            if metrics is not None:
                metrics.failure_reason = "missing_api_key"
            raise RuntimeError("A Gemini API key is required for cloud narration.")

        content = {"type": "text", "text": text}
        if request.speed != 1.0:
            pace = "slower" if request.speed < 1.0 else "faster"
            content["annotations"] = [{
                "type": "speech_metadata",
                "style": f"Read {pace} than the default pace, targeting {request.speed:.2f} times normal speed.",
            }]
        return self._generate_tts_chunk(api_key, content, voice, metrics, request.is_cancelled)

    @measured_operation
    def _generate_tts_chunk(self, api_key, content, voice, metrics, is_cancelled) -> Path:
        attempt = 0
        while True:
            GEMINI_TTS_PACER.wait_for_slot(self.model, is_cancelled)
            attempt += 1
            interaction = None
            details = None
            started = time.perf_counter()
            try:
                with create_gemini_client(api_key, http_options={"timeout": 45_000}) as client:
                    interaction = client.interactions.create(
                        model=self.model,
                        input=[{"type": "user_input", "content": [content]}],
                        response_format={"type": "audio", "mime_type": "audio/wav"},
                        generation_config={"speech_config": [{"voice": voice}]},
                        store=False,
                    )
                break
            except Exception as error:
                if getattr(error, "status_code", None) != 429:
                    raise
                delay = retry_delay_seconds(error, attempt)
                GEMINI_TTS_PACER.pause(self.model, delay)
                details = {"http_status": 429, "retry_delay_seconds": delay}
                LOGGER.info("Gemini TTS rate limited. Retrying the same chunk after %.1f seconds.", delay,
                            extra={"tts_metrics": {"event": "rate_limit", "model": self.model,
                                                   "attempt": attempt, **details}})
            finally:
                record_attempt(label="TTS chunk", model=self.model, attempt=attempt, started=started,
                               response=interaction, details=details)
        audio = interaction.output_audio if interaction.status == "completed" else None
        if audio is None or not audio.data:
            if metrics is not None:
                metrics.failure_reason = "gemini_audio_missing"
            raise RuntimeError("Gemini did not return completed WAV audio.")
        try:
            wav_bytes = base64.b64decode(audio.data, validate=True)
            with wave.open(io.BytesIO(wav_bytes), "rb") as wav:
                frames = wav.getnframes()
                if frames <= 0 or not wav.readframes(1):
                    raise ValueError("Empty WAV audio.")
                duration_ms = frames * 1000 / wav.getframerate()
        except (ValueError, EOFError, wave.Error):
            if metrics is not None:
                metrics.failure_reason = "gemini_invalid_audio"
            raise
        self.output_directory.mkdir(parents=True, exist_ok=True)
        path = self.output_directory / f"ai_adventure_tts_{uuid4().hex}.wav"
        try:
            path.write_bytes(wav_bytes)
        except OSError:
            path.unlink(missing_ok=True)
            raise
        if metrics is not None:
            metrics.audio_ms = round(duration_ms, 2)
        return path
