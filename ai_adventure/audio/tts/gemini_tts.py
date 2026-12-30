"""Gemini audio-output backend for single- and multi-speaker narration."""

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
from ai_adventure.audio.gemini_alignment import prepare_gemini_speech
from ai_adventure.audio.gemini_tts_pacing import GEMINI_TTS_PACER, retry_delay_seconds
from ai_adventure.audio.tts.tts_manager import TTSEngine
from ai_adventure.audio.tts_request import TTSRequest, TTSSpeechPassage
from ai_adventure.audio.tts_settings import GEMINI_TTS_MODELS, gemini_voice_for_local_spec


LOGGER = logging.getLogger(__name__)


class GeminiTTSEngine(TTSEngine):
    """Generate one WAV per request via Gemini Interactions."""

    backend = "gemini"

    def __init__(self, *, model: str, api_key_path: Path, output_directory: Path) -> None:
        if model not in GEMINI_TTS_MODELS:
            raise ValueError("Unsupported Gemini TTS model.")
        self.model = model
        self.api_key_path = api_key_path
        self.output_directory = output_directory

    def synthesize_to_file(self, request: TTSRequest) -> Path:
        metrics = request.metrics
        passages = request.passages or (TTSSpeechPassage(request.text, "Narrator", request.voice, request.speed),)
        voices = {part.speaker: gemini_voice_for_local_spec(part.voice) for part in passages}
        if len(voices) > 2:
            raise ValueError("Gemini narration supports at most two speakers per request.")
        texts = [
            prepare_gemini_speech(part.text, normalization=metrics.normalization if metrics is not None else None)
            for part in passages
        ]
        if metrics is not None:
            metrics.voice = ", ".join(voices.values())
            metrics.language = "auto"
            metrics.prepared_characters = sum(map(len, texts))
        if not all(texts):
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

        if len(voices) == 1:
            speech_config = [{"voice": next(iter(voices.values()))}]
            content = [_speech_content("\n\n".join(texts), passages[0].speed)]
        else:
            speech_config = {"speakers": [
                {"speaker": speaker, "voice": voice} for speaker, voice in voices.items()
            ]}
            content = [_speech_content(text, part.speed, part.speaker) for text, part in zip(texts, passages)]
        return self._generate_tts_audio(api_key, content, speech_config, metrics, request.is_cancelled)

    @measured_operation
    def _generate_tts_audio(self, api_key, content, speech_config, metrics, is_cancelled) -> Path:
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
                        input=[{"type": "user_input", "content": content}],
                        response_format={"type": "audio", "mime_type": "audio/wav"},
                        generation_config={"speech_config": speech_config},
                        store=False,
                    )
                break
            except Exception as error:
                if getattr(error, "status_code", None) != 429:
                    raise
                delay = retry_delay_seconds(error, attempt)
                GEMINI_TTS_PACER.pause(self.model, delay)
                details = {"http_status": 429, "retry_delay_seconds": delay}
                LOGGER.info("Gemini TTS rate limited. Retrying the same request after %.1f seconds.", delay,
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


def _speech_content(text: str, speed: float, speaker: str = "") -> dict:
    content = {"type": "text", "text": text}
    annotation = {"type": "speech_metadata"}
    if speaker:
        annotation["speaker"] = speaker
    if speed != 1.0:
        pace = "slower" if speed < 1.0 else "faster"
        annotation["style"] = f"Read {pace} than the default pace, targeting {speed:.2f} times normal speed."
    if speaker or speed != 1.0:
        content["annotations"] = [annotation]
    return content
