from __future__ import annotations

from hashlib import sha256
from io import BytesIO
import json
import logging
import queue
import re
import threading
import time
import wave
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Protocol
from uuid import uuid4

from ai_adventure.audio.narration_cache import NarrationCache
from ai_adventure.audio.gemini_alignment import prepare_gemini_speech, split_gemini_recording
from ai_adventure.audio.ssmd import (
    apply_ssmd_say_as_tags,
    apply_structural_pause_markers,
    normalize_tts_time_text as _normalize_plain_tts_time_text,
)
from ai_adventure.audio.tts_request import TTSRequest, TTSSpeechPassage, TTSSynthesisMetrics
from ai_adventure.audio.tts_settings import (
    DEFAULT_TTS_VOLUME_PERCENT,
    GEMINI_TTS_MODELS,
    LOCAL_TTS_ENGINE,
    normalize_narrator_voice_spec,
    tts_speed_multiplier,
)
from ai_adventure.audio.voices import (
    DEFAULT_NARRATOR_VOICE,
    NARRATOR_SAMPLE_TEXT,
    PLAYER_SAMPLE_TEXT,
)
from ai_adventure.audio.voice_previews import PREVIEW_DIRECTORY, PREVIEW_TEXT, preview_key
from ai_adventure.text_sanitization import EnglishTextNormalization, sanitize_english_text


LOGGER = logging.getLogger(__name__)

TTS_CHANNEL_INDEX = 1
MAX_CHUNK_LENGTH = 900
PLAYBACK_POLL_INTERVAL_MS = 10


class TTSManagerProtocol(Protocol):
    """Runtime surface NarrationPlayer needs from a TTS manager."""

    @property
    def is_available(self) -> bool:
        """Returns True when a TTS engine is ready."""
        ...

    def synthesize_to_file(self, request: TTSRequest) -> Path | None:
        """Synthesizes speech using the active engine, if available."""
        ...

    def get_default_voice(self) -> str:
        """Returns the active engine's default voice."""
        ...

    def get_available_voices(self) -> dict[str, str]:
        """Returns display-name-to-engine voice mappings."""
        ...


@dataclass(frozen=True)
class NarrationChunk:
    """Paired display and TTS text for one narration segment."""

    display_text: str
    tts_text: str
    voice_id: str = ""
    sound_effects_before: tuple[str, ...] = ()
    sound_effects_after: tuple[str, ...] = ()
    is_player: bool = False
    speaker_id: str = ""


@dataclass(frozen=True)
class GeneratedNarrationChunk:
    """A generated audio file and the display text it speaks."""

    audio_path: Path | None
    display_text: str
    sound_effects_before: tuple[str, ...] = ()
    sound_effects_after: tuple[str, ...] = ()
    volume: float | None = None
    cached_audio: bytes | None = None


class NarrationPlayer:
    """Generates and plays text-to-speech narration in queued chunks."""

    def __init__(
        self, tts_manager: TTSManagerProtocol, *, voice_preview_cache: Path | None = None
    ) -> None:
        self.tts_manager = tts_manager
        self._voice_preview_cache = voice_preview_cache
        self.enabled = True
        self.volume = DEFAULT_TTS_VOLUME_PERCENT / 100.0
        self.voice = normalize_narrator_voice_spec(tts_manager.get_default_voice())
        self.speed = 1.0
        self.player_volume = DEFAULT_TTS_VOLUME_PERCENT / 100.0
        self.player_speed = 1.0
        self.narrator_enabled = True
        self.tts_engine = LOCAL_TTS_ENGINE
        self.player_enabled = True
        self._pygame: Any = None
        self._initialized = False
        self._session_id = 0
        self._state_lock = threading.Lock()
        self._generation_lock = threading.Lock()

        self._initialize_audio()

    def set_speaker_preferences(self, audio: dict[str, Any]) -> None:
        """Applies independent player and narrator playback preferences."""
        from ai_adventure.audio.tts_settings import normalize_tts_audio_fields
        clean = normalize_tts_audio_fields(audio)
        self.player_volume = clean["player_tts_volume"] / 100.0
        self.player_speed = tts_speed_multiplier(clean["player_tts_speed"])
        self.narrator_enabled = clean["narrator_enabled"]
        self.player_enabled = clean["player_enabled"]
        self.tts_engine = clean["tts_engine"]

    def _initialize_audio(self) -> None:
        """Initializes pygame audio for narration playback."""

        try:
            import pygame

            if not pygame.mixer.get_init():
                pygame.mixer.init()

            self._pygame = pygame
            self._initialized = True
        except Exception as error:
            self._pygame = None
            self._initialized = False
            LOGGER.warning("Narrator playback is unavailable: %s", error)

    def set_enabled(self, enabled: bool) -> None:
        """Enables or disables narration."""

        self.enabled = bool(enabled)

        if not self.enabled:
            self.stop()

    def set_volume(self, volume: float | int | None) -> None:
        """Sets TTS playback volume as either 0.0-1.0 or 0-100."""

        if volume is None:
            return

        try:
            parsed_volume = float(volume)
        except (TypeError, ValueError):
            LOGGER.warning("Invalid TTS volume value: %r", volume)
            return

        if parsed_volume > 1.0:
            parsed_volume = parsed_volume / 100.0

        self.volume = max(0.0, min(1.0, parsed_volume))

        if self._initialized and self._pygame is not None:
            try:
                self._pygame.mixer.Channel(TTS_CHANNEL_INDEX).set_volume(self.volume)
            except Exception as error:
                LOGGER.warning("Failed to update active narrator volume: %s", error)

    def set_voice(self, voice: str | None) -> None:
        """Sets the active narrator voice."""

        self.voice = normalize_narrator_voice_spec(voice or self.get_default_voice())

    def set_speed(self, speed: float | int | None) -> None:
        """Sets the TTS generation speed."""

        if speed is None:
            return

        try:
            parsed_speed = float(speed)
        except (TypeError, ValueError):
            LOGGER.warning("Invalid TTS speed value: %r", speed)
            return

        if parsed_speed > 2.0:
            parsed_speed = tts_speed_multiplier(parsed_speed)

        self.speed = max(0.5, min(2.0, parsed_speed))

    def get_default_voice(self) -> str:
        """Returns the active engine's default voice."""

        return normalize_narrator_voice_spec(self.tts_manager.get_default_voice())

    def get_available_voices(self) -> dict[str, str]:
        """Returns display-name-to-engine voice mappings."""

        try:
            return self.tts_manager.get_available_voices()
        except Exception as error:
            LOGGER.warning("Failed to read available narrator voices: %s", error)
            return {}

    def play_sample(
        self,
        *,
        voice: str | None = None,
        volume: float | int | None = None,
        speed: float | int | None = None,
        text: str | None = None,
        sound_effect_cues: list[dict[str, str]] | None = None,
        speaker_cues: list[dict[str, str]] | None = None,
        tts_text_transform: Callable[[str], str] | None = None,
        on_sound_effect: Callable[[str], None] | None = None,
        tts_engine: str | None = None,
        recording: NarrationCache | None = None,
    ) -> bool:
        """Plays a sample using the selected or currently configured engine."""

        previous_enabled = self.enabled

        sample_volume = self.volume
        if volume is not None:
            parsed_volume = float(volume)
            if isinstance(volume, int) or parsed_volume > 1.0:
                parsed_volume /= 100.0
            sample_volume = max(0.0, min(1.0, parsed_volume))
        sample_speed = self.speed
        if speed is not None:
            parsed_speed = float(speed)
            if isinstance(speed, int) or parsed_speed > 2.0:
                parsed_speed /= 100.0
            sample_speed = max(0.5, min(2.0, parsed_speed))

        self.set_enabled(True)

        def restore_enabled() -> None:
            if not previous_enabled:
                self.set_enabled(False)

        engine = tts_engine or self.tts_engine
        voice_spec = normalize_narrator_voice_spec(voice or self.voice)
        preset = preview_key(engine, voice_spec)
        if (
            preset is not None and recording is None
            and text in (None, PLAYER_SAMPLE_TEXT) and not sound_effect_cues
            and not speaker_cues and tts_text_transform is None and on_sound_effect is None
            and self._initialized and self._pygame is not None
        ):
            session_id = self._begin_playback()
            threading.Thread(
                target=self._play_voice_preview,
                args=(session_id, engine, voice_spec, preset, sample_volume, sample_speed, restore_enabled),
                daemon=True,
            ).start()
            return True

        started = self.narrate(
            NARRATOR_SAMPLE_TEXT if text is None else text,
            voice=voice,
            sound_effect_cues=sound_effect_cues,
            speaker_cues=speaker_cues,
            tts_text_transform=tts_text_transform,
            on_sound_effect=on_sound_effect,
            on_complete=restore_enabled,
            recording=recording,
            _sample_preferences=(sample_volume, sample_speed),
            _tts_engine=tts_engine,
        )

        if not started:
            restore_enabled()

        return started

    def _play_voice_preview(
        self, session_id: int, engine: str, voice: str, preset: str,
        volume: float, speed: float, on_complete: Callable[[], None],
    ) -> None:
        """Play a shipped preset clip or retain the first synthesis at this pace."""
        audio_path = None
        generated = None
        try:
            bundled = PREVIEW_DIRECTORY / engine / f"{preset}.ogg"
            if speed == 1.0 and bundled.is_file():
                audio_path = bundled
            else:
                cached = None
                if self._voice_preview_cache is not None:
                    cached = self._voice_preview_cache / engine / f"{preset}_{speed:.3f}.wav"
                with self._generation_lock:
                    if not self._is_active_session(session_id):
                        return
                    if cached is not None and cached.is_file():
                        audio_path = cached
                    else:
                        generated = self.tts_manager.synthesize_to_file(TTSRequest(
                            text=PREVIEW_TEXT, voice=voice, speed=speed, engine=engine,
                            is_cancelled=lambda: not self._is_active_session(session_id),
                        ))
                        audio_path = generated
                        if generated is not None and cached is not None:
                            try:
                                cached.parent.mkdir(parents=True, exist_ok=True)
                                generated.replace(cached)
                                audio_path = cached
                            except OSError as error:
                                LOGGER.warning("Unable to retain voice preview: %s", error)

            if audio_path is not None and self._is_active_session(session_id):
                self._play_file_blocking(audio_path, session_id, volume=volume)
        finally:
            _delete_file(generated)
            if self._is_active_session(session_id):
                on_complete()

    def narrate(
        self,
        text: str,
        *,
        voice: str | None = None,
        sound_effect_cues: list[dict[str, str]] | None = None,
        speaker_cues: list[dict[str, str]] | None = None,
        tts_text_transform: Callable[[str], str] | None = None,
        on_chunk_start: Callable[[str], None] | None = None,
        on_sound_effect: Callable[[str], None] | None = None,
        on_complete: Callable[[], None] | None = None,
        recording: NarrationCache | None = None,
        _sample_preferences: tuple[float, float] | None = None,
        _tts_engine: str | None = None,
    ) -> bool:
        """Starts narrating text in generated chunks."""

        tts_engine = _tts_engine or self.tts_engine
        if tts_engine not in GEMINI_TTS_MODELS:
            recording = None
        if not self.enabled or (recording is None and not self.tts_manager.is_available):
            return False

        normalization = EnglishTextNormalization()
        try:
            chunks = build_narration_chunks(
                text,
                sound_effect_cues=sound_effect_cues,
                speaker_cues=speaker_cues,
                tts_text_transform=tts_text_transform,
                normalization=normalization,
                require_cue_anchors=tts_engine in GEMINI_TTS_MODELS,
            )
        except UnresolvedNarrationCue as error:
            LOGGER.info("Showing Gemini narration as text: %s", error)
            return False
        if tts_engine not in GEMINI_TTS_MODELS:
            chunks = _merge_compatible_narration_chunks(chunks)

        if not chunks:
            if normalization.unsupported_unicode_characters:
                LOGGER.info("TTS message contained no speakable text.", extra={"tts_metrics": {
                    "event": "message",
                    "narration_id": uuid4().hex,
                    "requested_engine": tts_engine,
                    "status": "no_speakable_text",
                    "input_characters": len(text),
                    "unsupported_unicode_characters": normalization.unsupported_unicode_characters,
                    "chunk_count": 0,
                    "generated_chunks": 0,
                    "synthesized_characters": 0,
                }})
            return False

        if not self._initialized or self._pygame is None:
            LOGGER.warning("Cannot narrate because audio playback is unavailable.")
            return False

        session_id = self._begin_playback()

        session_voice = normalize_narrator_voice_spec(
            voice or self.voice or DEFAULT_NARRATOR_VOICE
        )
        audio_queue: queue.Queue[GeneratedNarrationChunk | None] = queue.Queue()
        producer = threading.Thread(
            target=self._produce_chunks,
            args=(session_id, chunks, audio_queue, session_voice, _sample_preferences),
            kwargs={
                "input_characters": len(text),
                "unsupported_unicode_characters": normalization.unsupported_unicode_characters,
                "tts_engine": tts_engine,
                "recording": recording,
            },
            daemon=True,
        )
        consumer = threading.Thread(
            target=self._play_chunks,
            args=(
                session_id,
                audio_queue,
                on_chunk_start,
                on_sound_effect,
                on_complete,
            ),
            daemon=True,
        )
        producer.start()
        consumer.start()
        return True

    def _begin_playback(self) -> int:
        self.stop()
        with self._state_lock:
            self._session_id += 1
            return self._session_id

    def stop(self) -> None:
        """Stops active narration and invalidates pending generated chunks."""

        with self._state_lock:
            self._session_id += 1

        if self._initialized and self._pygame is not None:
            try:
                self._pygame.mixer.Channel(TTS_CHANNEL_INDEX).stop()
            except Exception as error:
                LOGGER.warning("Failed to stop narrator playback: %s", error)

    def _produce_chunks(
        self,
        session_id: int,
        chunks: list[NarrationChunk],
        audio_queue: queue.Queue[GeneratedNarrationChunk | None],
        voice: str,
        sample_preferences: tuple[float, float] | None = None,
        *,
        input_characters: int | None = None,
        unsupported_unicode_characters: int = 0,
        tts_engine: str = LOCAL_TTS_ENGINE,
        recording: NarrationCache | None = None,
    ) -> None:
        """Generates audio files while earlier chunks are being played."""

        if tts_engine in GEMINI_TTS_MODELS:
            self._produce_gemini_passages(
                session_id, _merge_gemini_passages(chunks), audio_queue, voice,
                sample_preferences, tts_engine, recording,
            )
            return

        narration_id = uuid4().hex
        started = time.perf_counter()
        generated = failed = muted = synthesized_characters = 0
        synthesis_ms = audio_ms = 0.0
        backends = set()
        models = set()
        completed = False
        try:
            for chunk_index, chunk in enumerate(chunks, start=1):
                if not self._is_active_session(session_id):
                    return

                with self._generation_lock:
                    if not self._is_active_session(session_id):
                        return

                    audible = sample_preferences is not None or (
                        self.player_enabled if chunk.is_player else self.narrator_enabled
                    )
                    volume, speed = sample_preferences or (
                        (self.player_volume, self.player_speed) if chunk.is_player
                        else (self.volume, self.speed)
                    )
                    audio_path = None
                    if audible:
                        metrics = TTSSynthesisMetrics()
                        request = TTSRequest(
                            text=chunk.tts_text,
                            voice=normalize_narrator_voice_spec(chunk.voice_id or voice),
                            speed=speed,
                            metrics=metrics,
                            engine=tts_engine,
                            is_cancelled=lambda: not self._is_active_session(session_id),
                        )
                        chunk_started = time.perf_counter()
                        audio_path = self.tts_manager.synthesize_to_file(request)
                        elapsed_ms = (time.perf_counter() - chunk_started) * 1000

                if not self._is_active_session(session_id):
                    _delete_file(audio_path)
                    return

                if audible:
                    succeeded = audio_path is not None
                    generated += int(succeeded)
                    failed += int(not succeeded)
                    if succeeded:
                        synthesized_characters += metrics.prepared_characters or 0
                    synthesis_ms += elapsed_ms
                    audio_ms += metrics.audio_ms or 0
                    if metrics.backend:
                        backends.add(metrics.backend)
                    if metrics.model:
                        models.add(metrics.model)
                    unsupported = metrics.normalization.unsupported_unicode_characters
                    unsupported_unicode_characters += unsupported
                    LOGGER.info("TTS chunk synthesis finished.", extra={"tts_metrics": {
                        "event": "chunk",
                        "narration_id": narration_id,
                        "chunk_index": chunk_index,
                        "chunk_count": len(chunks),
                        "status": "generated" if succeeded else "failed",
                        "input_characters": len(chunk.tts_text),
                        "prepared_characters": metrics.prepared_characters,
                        "unsupported_unicode_characters": unsupported,
                        "backend": metrics.backend,
                        "model": metrics.model,
                        "language": metrics.language,
                        "voice": metrics.voice or request.voice,
                        "speed": request.speed,
                        "synthesis_ms": round(elapsed_ms, 2),
                        "initialization_ms": metrics.initialization_ms,
                        "audio_ms": metrics.audio_ms,
                        "failure_reason": metrics.failure_reason,
                        "error_type": metrics.error_type,
                    }})
                else:
                    muted += 1

                queue_item = GeneratedNarrationChunk(
                    audio_path=audio_path,
                    volume=volume,
                    display_text=chunk.display_text,
                    sound_effects_before=chunk.sound_effects_before,
                    sound_effects_after=chunk.sound_effects_after,
                )

                if not self._is_active_session(session_id):
                    _delete_file(audio_path)
                    return
                audio_queue.put_nowait(queue_item)
            completed = self._is_active_session(session_id)
        finally:
            status = "completed"
            if not completed:
                status = "interrupted" if self._is_active_session(session_id) else "cancelled"
            elif failed:
                status = "partial" if generated else "failed"
            elif not generated:
                status = "muted"
            LOGGER.info("TTS message synthesis finished.", extra={"tts_metrics": {
                "event": "message",
                "narration_id": narration_id,
                "status": status,
                "source": "sample" if sample_preferences is not None else "narration",
                "input_characters": input_characters,
                "synthesized_characters": synthesized_characters,
                "unsupported_unicode_characters": unsupported_unicode_characters,
                "chunk_count": len(chunks),
                "generated_chunks": generated,
                "cached_chunks": 0,
                "failed_chunks": failed,
                "muted_chunks": muted,
                "unprocessed_chunks": len(chunks) - generated - failed - muted,
                "backends": sorted(backends),
                "models": sorted(models),
                "requested_engine": tts_engine,
                "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
                "synthesis_ms": round(synthesis_ms, 2),
                "audio_ms": round(audio_ms, 2),
            }})
            audio_queue.put_nowait(None)

    def _produce_gemini_passages(
        self, session_id: int, chunks: list[NarrationChunk],
        audio_queue: queue.Queue[GeneratedNarrationChunk | None], voice: str,
        sample_preferences: tuple[float, float] | None, engine: str, recording: NarrationCache | None,
    ) -> None:
        """Synthesize the response once, then re-use its aligned PCM for playback."""
        started = time.perf_counter()
        narration_id = uuid4().hex
        metrics = TTSSynthesisMetrics(backend="gemini", model=engine)
        audio_path = None
        generated = replayed = 0
        status = "text_fallback"
        def active() -> bool:
            return self._is_active_session(session_id)

        try:
            if not active():
                return
            speaker_names = {
                key: f"speaker_{index}" for index, key in enumerate(
                    dict.fromkeys(_gemini_speaker_key(chunk) for chunk in chunks), start=1,
                )
            }
            if not speaker_names or len(speaker_names) > 2:
                metrics.failure_reason = "unsupported_cast"
                return
            audible = [
                index for index, chunk in enumerate(chunks)
                if sample_preferences is not None or (self.player_enabled if chunk.is_player else self.narrator_enabled)
            ]
            if not audible:
                status = "muted"
                return
            preferences = [
                sample_preferences or ((self.player_volume, self.player_speed) if chunk.is_player
                                       else (self.volume, self.speed))
                for chunk in chunks
            ]
            signature = sha256(json.dumps(["gemini-aligned-v1", [
                (chunk.display_text, chunk.sound_effects_before, chunk.sound_effects_after, _gemini_speaker_key(chunk))
                for chunk in chunks
            ]]).encode("utf-8")).hexdigest()
            cached = recording.load(signature, len(chunks)) if recording is not None else None
            if cached is not None:
                metrics.model, cached_parts = cached
                audio_by_index = {index: cached_parts[index] for index in audible}
                replayed = len(audible)
            else:
                passages = tuple(TTSSpeechPassage(
                    chunks[index].tts_text, speaker_names[_gemini_speaker_key(chunks[index])],
                    normalize_narrator_voice_spec(chunks[index].voice_id or voice), preferences[index][1],
                ) for index in audible)
                prepared = [prepare_gemini_speech(part.text) for part in passages]
                if not all(re.search(r"\w", passage) for passage in prepared):
                    metrics.failure_reason = "empty_prepared_passage"
                    return
                with self._generation_lock:
                    if not active():
                        return
                    audio_path = self.tts_manager.synthesize_to_file(TTSRequest(
                        text="\n\n".join(part.text for part in passages), voice=voice, metrics=metrics,
                        engine=engine, is_cancelled=lambda: not active(), passages=passages,
                    ))
                if audio_path is None or not active():
                    return
                generated = 1
                parts = split_gemini_recording(audio_path.read_bytes(), prepared)
                if not active():
                    return
                audio_by_index = dict(zip(audible, parts, strict=True))
                if recording is not None and len(audible) == len(chunks):
                    recording.store(signature, engine, parts)
            status = "cached_replay" if replayed else "completed"
            for index, chunk in enumerate(chunks):
                if not active():
                    return
                audio_queue.put_nowait(GeneratedNarrationChunk(
                    None, chunk.display_text, chunk.sound_effects_before, chunk.sound_effects_after,
                    volume=preferences[index][0], cached_audio=audio_by_index.get(index),
                ))
        except (ImportError, RuntimeError, OSError, ValueError, EOFError, wave.Error) as error:
            metrics.failure_reason = "alignment_unavailable"
            LOGGER.info("Gemini narration timing could not be verified: %s", error)
        finally:
            _delete_file(audio_path)
            if active() and status in {"text_fallback", "muted"}:
                audio_queue.put_nowait(GeneratedNarrationChunk(None, "".join(chunk.display_text for chunk in chunks)))
            elapsed = round((time.perf_counter() - started) * 1000, 2)
            if metrics.failure_reason and active():
                LOGGER.info("Gemini TTS request could not be played.", extra={"tts_metrics": {
                    "event": "chunk", "narration_id": narration_id, "status": "failed",
                    "backend": "gemini", "model": engine, "failure_reason": metrics.failure_reason,
                }})
            LOGGER.info("Gemini narration finished preparing playback.", extra={"tts_metrics": {
                "event": "message", "narration_id": narration_id, "requested_engine": engine,
                "status": status if active() else "cancelled", "chunk_count": len(chunks),
                "generated_chunks": generated, "cached_chunks": replayed,
                "failed_chunks": int(status == "text_fallback"), "models": [metrics.model or engine],
                "backends": ["gemini"], "elapsed_ms": elapsed, "audio_ms": metrics.audio_ms or 0,
                "input_characters": sum(len(chunk.display_text) for chunk in chunks),
                "synthesized_characters": (metrics.prepared_characters or 0) if generated else 0,
            }})
            audio_queue.put_nowait(None)

    def _play_chunks(
        self,
        session_id: int,
        audio_queue: queue.Queue[GeneratedNarrationChunk | None],
        on_chunk_start: Callable[[str], None] | None,
        on_sound_effect: Callable[[str], None] | None,
        on_complete: Callable[[], None] | None,
    ) -> None:
        """Plays generated chunks in order."""

        while True:
            queue_item = audio_queue.get()

            if queue_item is None:
                if self._is_active_session(session_id) and on_complete is not None:
                    on_complete()
                return

            try:
                if not self._is_active_session(session_id):
                    continue
                if on_sound_effect is not None:
                    for filename in queue_item.sound_effects_before:
                        on_sound_effect(filename)
                if on_chunk_start is not None:
                    on_chunk_start(queue_item.display_text)
                audio = queue_item.cached_audio if queue_item.cached_audio is not None else queue_item.audio_path
                if audio is not None:
                    self._play_file_blocking(audio, session_id, volume=queue_item.volume)
                if on_sound_effect is not None:
                    for filename in queue_item.sound_effects_after:
                        on_sound_effect(filename)
            finally:
                _delete_file(queue_item.audio_path)

    def _play_file_blocking(self, audio: Path | bytes, session_id: int, *, volume: float | None = None) -> None:
        """Plays one generated narration file and waits for it to finish."""

        if self._pygame is None:
            return

        try:
            if isinstance(audio, bytes):
                sound = self._pygame.mixer.Sound(file=BytesIO(audio))
            else:
                sound = self._pygame.mixer.Sound(str(audio))
            channel = self._pygame.mixer.Channel(TTS_CHANNEL_INDEX)
            channel.set_volume(self.volume if volume is None else volume)
            channel.play(sound)

            while self._is_active_session(session_id) and channel.get_busy():
                self._pygame.time.wait(PLAYBACK_POLL_INTERVAL_MS)
        except Exception as error:
            LOGGER.warning("Failed to play narrator chunk: %s", error)

    def _is_active_session(self, session_id: int) -> bool:
        """Returns True when the session is still current and enabled."""

        with self._state_lock:
            return self.enabled and session_id == self._session_id

def sanitize_tts_text(text: str) -> str:
    """Removes UI-only text and prepares SSMD text for TTS synthesis."""

    clean_text = sanitize_narration_display_text(text)
    return prepare_ssmd_tts_text(clean_text)


def prepare_ssmd_tts_text(text: str) -> str:
    """Adds supported SSMD normalization and pause markers."""

    clean_text = _remove_markdown_escape_backslashes(str(text or "")).strip()

    if not clean_text:
        return ""

    # Spaced or doubled dashes separate clauses; an internal word hyphen does not.
    clean_text = re.sub(
        r"(?<=[\w\)\]\"'])(?:[ \t]+-+[ \t]*|-+[ \t]+|--+)(?=[A-Za-z\"'])",
        ", ", clean_text,
    )
    # Older saved narration lost Unicode dash spacing. Recover the common
    # article-led clause form without splitting fully hyphenated compounds.
    clean_text = re.sub(
        r"\b([A-Za-z][A-Za-z']*)-(a|an|the)(?=[ \t]+[A-Za-z])",
        r"\1, \2", clean_text, flags=re.IGNORECASE,
    )
    return apply_ssmd_say_as_tags(apply_structural_pause_markers(clean_text)).strip()


def _remove_markdown_escape_backslashes(text: str) -> str:
    """Removes Markdown escape markers that should never be spoken aloud."""

    # ``sanitize_narration_display_text`` may already have removed the escaped
    # punctuation (for example ``\*word\*`` becomes ``\word\``), so at this
    # stage every remaining backslash is presentation syntax rather than prose.
    return str(text or "").replace("\\", "")


def sanitize_narration_display_text(
    text: str, *, normalization: EnglishTextNormalization | None = None,
) -> str:
    """Returns visible prose that should be revealed while narration plays."""

    marker_pattern = r"\[" r"\[[^\]]+\]" r"\]"
    clean_text = re.sub(marker_pattern, " ", sanitize_english_text(text, normalization=normalization))
    clean_text = re.sub(r"`([^`]+)`", r"\1", clean_text)
    clean_text = clean_text.replace("*", "")
    clean_text = clean_text.replace("_", "")

    lines = [line.rstrip() for line in clean_text.splitlines()]

    while lines and not lines[-1].strip():
        lines.pop()

    while lines and lines[-1].strip().startswith("- "):
        lines.pop()

        while lines and not lines[-1].strip():
            lines.pop()

    clean_text = "\n".join(lines)
    clean_text = re.sub(r"^\s{0,3}#{1,6}\s*", "", clean_text, flags=re.MULTILINE)
    paragraphs = [
        re.sub(r"[ \t]+", " ", paragraph.strip())
        for paragraph in re.split(r"\n\s*\n+", clean_text)
        if paragraph.strip()
    ]
    return "\n\n".join(paragraphs).strip()


class UnresolvedNarrationCue(ValueError):
    """A cue has no reliable place in the passage."""


def build_narration_chunks(
    text: str,
    *,
    max_length: int = MAX_CHUNK_LENGTH,
    sound_effect_cues: list[dict[str, str]] | None = None,
    speaker_cues: list[dict[str, str]] | None = None,
    tts_text_transform: Callable[[str], str] | None = None,
    normalization: EnglishTextNormalization | None = None,
    require_cue_anchors: bool = False,
) -> list[NarrationChunk]:
    """Builds display/TTS chunks with exact effect and speaker boundaries."""

    clean_text = sanitize_narration_display_text(text, normalization=normalization)
    if not clean_text:
        return []

    before_at: dict[int, list[str]] = {}
    after_at: dict[int, list[str]] = {}
    speaker_ranges: list[tuple[int, int, str, bool, str]] = []
    natural_boundaries = _natural_sentence_boundary_offsets(clean_text)
    forced_offsets = set(natural_boundaries)
    forced_offsets.update({0, len(clean_text)})

    for raw_cue in sound_effect_cues or []:
        if not isinstance(raw_cue, dict):
            continue
        filename = str(raw_cue.get("filename", "") or "").strip()
        anchor_text = sanitize_narration_display_text(
            str(raw_cue.get("anchor_text", "") or "")
        )
        position = str(raw_cue.get("position", "after") or "after").casefold()
        if not filename or not anchor_text or position not in {"before", "after"}:
            continue
        if clean_text.count(anchor_text) != 1:
            if require_cue_anchors:
                raise UnresolvedNarrationCue("A sound effect has no unique anchor in the response.")
            LOGGER.warning(
                "Skipped narration sound cue %r because its anchor is not unique.",
                filename,
            )
            continue
        anchor_start = clean_text.index(anchor_text)
        sentence_start, sentence_end = _sentence_bounds_for_anchor(
            anchor_start,
            anchor_start + len(anchor_text),
            natural_boundaries,
            text_length=len(clean_text),
        )
        # Keep the effect associated with its sentence rather than forcing a
        # TTS/display break at an arbitrary word such as a comma.  The cue
        # still runs in the requested before/after order, but the sentence is
        # allowed to appear and be spoken as one natural unit.
        boundary = sentence_start if position == "before" else sentence_end
        target = before_at if position == "before" else after_at
        target.setdefault(boundary, []).append(filename)

    for raw_cue in speaker_cues or []:
        if not isinstance(raw_cue, dict):
            continue
        anchor_text = sanitize_narration_display_text(
            str(raw_cue.get("anchor_text", "") or "")
        )
        voice_id = str(raw_cue.get("voice_id", "") or "").strip()
        if not anchor_text or not voice_id or clean_text.count(anchor_text) != 1:
            if require_cue_anchors:
                raise UnresolvedNarrationCue("A speaker cue has no unique anchor or assigned voice.")
            LOGGER.warning(
                "Skipped narration speaker cue because its anchor is not unique "
                "or its voice ID is missing."
            )
            continue
        start = clean_text.index(anchor_text)
        end = start + len(anchor_text)
        if any(start < existing_end and end > existing_start for existing_start, existing_end, *_ in speaker_ranges):
            if require_cue_anchors:
                raise UnresolvedNarrationCue("Two speaker cues overlap.")
            LOGGER.warning("Skipped overlapping narration speaker cue %r.", anchor_text)
            continue
        is_player = raw_cue.get("speaker_role") == "player" or str(
            raw_cue.get("speaker_id", "")
        ).casefold() in {"player", "player_character"}
        speaker_ranges.append((start, end, voice_id, is_player, str(raw_cue.get("speaker_id") or voice_id)))
        forced_offsets.update({start, end})

    ranges = _narration_chunk_ranges(
        clean_text,
        forced_offsets=forced_offsets,
        max_length=max_length,
    )
    chunks: list[NarrationChunk] = []
    for start, end in ranges:
        display_text = clean_text[start:end]
        spoken_text = display_text.strip()
        if not spoken_text:
            if chunks:
                previous = chunks[-1]
                chunks[-1] = replace(
                    previous,
                    display_text=previous.display_text + display_text,
                )
            continue
        voice_id, is_player, speaker_id = next(
            ((voice, player, speaker) for left, right, voice, player, speaker in speaker_ranges
             if start >= left and end <= right), ("", False, ""),
        )
        chunks.append(
            NarrationChunk(
                display_text=display_text,
                tts_text=prepare_ssmd_tts_text(
                    tts_text_transform(spoken_text)
                    if tts_text_transform is not None
                    else spoken_text
                ),
                voice_id=voice_id,
                is_player=is_player,
                speaker_id=speaker_id,
                sound_effects_before=tuple(before_at.get(start, ())),
                sound_effects_after=tuple(after_at.get(end, ())),
            )
        )

    if chunks:
        if before_at.get(len(clean_text)):
            last = chunks[-1]
            chunks[-1] = replace(
                last,
                sound_effects_after=(
                    last.sound_effects_after + tuple(before_at[len(clean_text)])
                ),
            )
        if after_at.get(0):
            first = chunks[0]
            chunks[0] = replace(
                first,
                sound_effects_before=tuple(after_at[0]) + first.sound_effects_before,
            )
    return chunks


def _narration_chunk_ranges(
    text: str,
    *,
    forced_offsets: set[int],
    max_length: int,
) -> list[tuple[int, int]]:
    """Returns ordered chunk ranges while preserving every display character."""

    boundaries = set(forced_offsets)
    boundaries.update(match.end() for match in re.finditer(r"\n\s*\n+", text))
    ordered_boundaries = sorted(
        offset for offset in boundaries if 0 <= offset <= len(text)
    )
    ranges: list[tuple[int, int]] = []

    for boundary_index in range(len(ordered_boundaries) - 1):
        start = ordered_boundaries[boundary_index]
        region_end = ordered_boundaries[boundary_index + 1]
        while region_end - start > max_length:
            search_end = start + max_length
            comma_at = text.rfind(",", start, search_end)
            space_at = text.rfind(" ", start, search_end)
            if comma_at > start:
                cut = comma_at + 1
            elif space_at > start:
                cut = space_at
            else:
                cut = search_end
            ranges.append((start, cut))
            start = cut
        if start < region_end:
            ranges.append((start, region_end))

    return ranges


_SENTENCE_ABBREVIATIONS = {
    "dr",
    "mr",
    "mrs",
    "ms",
    "prof",
    "sr",
    "jr",
    "st",
    "e.g",
    "i.e",
}


def _natural_sentence_boundary_offsets(text: str) -> set[int]:
    """Returns offsets after natural sentence endings and paragraph breaks."""

    clean_text = str(text or "")
    boundaries: set[int] = {0, len(clean_text)}
    boundaries.update(
        match.end() for match in re.finditer(r"\n\s*\n+", clean_text)
    )

    for match in re.finditer(r"[.!?]+", clean_text):
        punctuation_end = match.end()
        next_character = punctuation_end
        while next_character < len(clean_text) and clean_text[next_character] in (
            '"\'\u201d\u2019\u00bb)]}'
        ):
            next_character += 1

        if next_character < len(clean_text) and not clean_text[next_character].isspace():
            # This excludes decimal points and the first periods in common
            # abbreviations such as A.M. or e.g.
            continue

        if match.group().endswith("."):
            preceding_token = clean_text[: match.start()].rsplit(None, 1)[-1]
            preceding_token = preceding_token.lstrip('"\'\u201c\u2018([{')
            if preceding_token.casefold() in _SENTENCE_ABBREVIATIONS:
                continue

        while next_character < len(clean_text) and clean_text[next_character].isspace():
            next_character += 1
        boundaries.add(next_character)

    return boundaries


def _sentence_bounds_for_anchor(
    anchor_start: int,
    anchor_end: int,
    boundaries: set[int],
    *,
    text_length: int,
) -> tuple[int, int]:
    """Returns the natural sentence containing an audio cue anchor."""

    ordered = sorted(boundary for boundary in boundaries if 0 <= boundary <= text_length)
    sentence_start = max(
        (boundary for boundary in ordered if boundary <= anchor_start),
        default=0,
    )
    sentence_end = next(
        (boundary for boundary in ordered if boundary >= anchor_end and boundary > sentence_start),
        text_length,
    )
    return sentence_start, sentence_end


def chunk_tts_text(text: str, *, max_length: int = MAX_CHUNK_LENGTH) -> list[str]:
    """Splits sanitized text into small ordered narration chunks."""

    clean_text = str(text or "").strip()

    if not clean_text:
        return []

    blocks = re.split(r"\n\s*\n+", clean_text)
    chunks: list[str] = []

    for block in blocks:
        block = block.strip()

        if not block:
            continue

        if len(block) > max_length:
            chunks.extend(_split_long_text(block, max_length=max_length))
            continue

        chunks.append(block)

    return chunks


def normalize_tts_time_text(text: str) -> str:
    """Converts clock-style times into text that TTS engines pronounce naturally."""

    return _normalize_plain_tts_time_text(text)


def _split_long_text(text: str, *, max_length: int) -> list[str]:
    """Splits long text on commas or spaces."""

    chunks: list[str] = []
    remaining = text.strip()

    while len(remaining) > max_length:
        split_at = max(
            remaining.rfind(",", 0, max_length),
            remaining.rfind(" ", 0, max_length),
        )

        if split_at <= 0:
            split_at = max_length

        chunks.append(remaining[:split_at].strip())
        remaining = remaining[split_at:].lstrip(" ,")

    if remaining:
        chunks.append(remaining)

    return chunks


def _delete_file(path: str | Path | None) -> None:
    """Deletes a generated narration file if possible."""

    if path is None:
        return

    try:
        Path(path).unlink(missing_ok=True)
    except Exception as error:
        LOGGER.warning("Failed to delete generated narration file %s: %s", path, error)


def _gemini_speaker_key(chunk: NarrationChunk) -> tuple[str, str, bool]:
    return chunk.speaker_id, chunk.voice_id, chunk.is_player


def _merge_gemini_passages(chunks: list[NarrationChunk]) -> list[NarrationChunk]:
    """Keep boundaries only where playback changes speaker or fires an effect."""
    merged: list[NarrationChunk] = []
    leading = ""
    leading_effects: tuple[str, ...] = ()
    for chunk in chunks:
        if not re.search(r"\w", prepare_gemini_speech(chunk.tts_text)):
            effects = chunk.sound_effects_before + chunk.sound_effects_after
            if merged:
                previous = merged[-1]
                merged[-1] = replace(previous, display_text=previous.display_text + chunk.display_text,
                                     sound_effects_after=previous.sound_effects_after + effects)
            else:
                leading += chunk.display_text
                leading_effects += effects
            continue
        if leading or leading_effects:
            chunk = replace(chunk, display_text=leading + chunk.display_text,
                            sound_effects_before=leading_effects + chunk.sound_effects_before)
            leading, leading_effects = "", ()
        if (merged and _gemini_speaker_key(merged[-1]) == _gemini_speaker_key(chunk)
                and not merged[-1].sound_effects_after and not chunk.sound_effects_before):
            previous = merged[-1]
            merged[-1] = replace(previous, display_text=previous.display_text + chunk.display_text,
                                 tts_text=f"{previous.tts_text} {chunk.tts_text}",
                                 sound_effects_after=chunk.sound_effects_after)
        else:
            merged.append(chunk)
    return merged or chunks


def _merge_compatible_narration_chunks(
    chunks: list[NarrationChunk],
    *,
    max_length: int = MAX_CHUNK_LENGTH,
) -> list[NarrationChunk]:
    """Combines only non-sentence fragments when no cue needs the boundary.

    Sentence boundaries are intentionally retained so progressive narration
    reveals approximately one sentence at a time.  This helper still joins
    fragments created when an unusually long sentence must be split by the
    maximum synthesis length.
    """

    merged: list[NarrationChunk] = []
    for chunk in chunks:
        if not merged:
            merged.append(chunk)
            continue

        previous = merged[-1]
        can_merge = (
            previous.voice_id == chunk.voice_id
            and previous.is_player == chunk.is_player
            and not previous.sound_effects_after
            and not chunk.sound_effects_before
            and not _ends_at_natural_sentence(previous.display_text)
            and len(previous.display_text) + len(chunk.display_text) <= max_length
        )
        if not can_merge:
            merged.append(chunk)
            continue

        merged[-1] = NarrationChunk(
            display_text=previous.display_text + chunk.display_text,
            tts_text=f"{previous.tts_text} ...p {chunk.tts_text}".strip(),
            voice_id=previous.voice_id,
            is_player=previous.is_player,
            sound_effects_before=previous.sound_effects_before,
            sound_effects_after=chunk.sound_effects_after,
        )

    return merged


def _ends_at_natural_sentence(text: str) -> bool:
    """Returns whether text ends at a sentence-style punctuation boundary."""

    return bool(re.search(r"[.!?]+[\"'\u201d\u2019\u00bb)]*\s*$", str(text or "")))
