"""Generate compact release assets with `python -m tools.generate_voice_previews`."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import sleep

import soundfile

from ai_adventure.app.api_key_store import read_api_key
from ai_adventure.audio.tts.tts_manager import KokoroOnnxTTSEngine, TTSEngine
from ai_adventure.audio.tts_request import TTSRequest
from ai_adventure.audio.tts_settings import GEMINI_TTS_MODELS, LOCAL_TTS_ENGINE
from ai_adventure.audio.voice_previews import PREVIEW_DIRECTORY, PREVIEW_TEXT, preview_key
from ai_adventure.audio.voices import KOKORO_VOICES


def synthesize_preview(engine: TTSEngine, voice: str) -> Path:
    request = TTSRequest(text=PREVIEW_TEXT, voice=voice, speed=1.0)
    for attempt in range(1, 4):
        try:
            return engine.synthesize_to_file(request)
        except Exception as error:
            if getattr(error, "status_code", None) != 429 or attempt == 3:
                raise
            retry_after = error.response.headers.get("Retry-After", "")
            delay = int(retry_after) + 1 if retry_after.isdecimal() else 60
            if delay > 120:
                raise RuntimeError(
                    f"{engine.model} asked for a {delay}s pause. Rerun after the limit resets."
                ) from error
            print(f"{engine.model} rate limited; retrying {voice} in {delay}s", flush=True)
            sleep(delay)
    raise RuntimeError("Preview retry loop ended without an audio file.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("engine", choices=(LOCAL_TTS_ENGINE, *GEMINI_TTS_MODELS))
    parser.add_argument("--voice", choices=tuple(KOKORO_VOICES.values()))
    app_data = os.getenv("LOCALAPPDATA") or os.getenv("APPDATA")
    default_key_path = (
        Path(app_data) / "AI Adventure" / "gemini_api_key.txt" if app_data
        else Path.home() / ".ai_adventure" / "gemini_api_key.txt"
    )
    parser.add_argument("--api-key-file", type=Path, default=default_key_path)
    args = parser.parse_args()
    if args.engine in GEMINI_TTS_MODELS and not read_api_key(args.api_key_file):
        parser.error("Save a valid Gemini API key in the app or pass --api-key-file.")

    destination = PREVIEW_DIRECTORY / args.engine
    destination.mkdir(parents=True, exist_ok=True)
    voices = (args.voice,) if args.voice else tuple(KOKORO_VOICES.values())
    with TemporaryDirectory() as scratch:
        if args.engine == LOCAL_TTS_ENGINE:
            model_dir = PREVIEW_DIRECTORY.parent / "tts"
            engine = KokoroOnnxTTSEngine(
                model_path=model_dir / "kokoro-v1.0.onnx",
                voices_path=model_dir / "voices-v1.0.bin",
                output_directory=scratch,
            )
        else:
            from ai_adventure.audio.tts.gemini_tts import GeminiTTSEngine

            engine = GeminiTTSEngine(
                model=args.engine, api_key_path=args.api_key_file, output_directory=Path(scratch)
            )

        for voice in voices:
            target = destination / f"{preview_key(args.engine, voice)}.ogg"
            if target.is_file():
                continue
            wav = synthesize_preview(engine, voice)
            samples, sample_rate = soundfile.read(wav, dtype="float32")
            if not len(samples):
                raise ValueError(f"Empty preview for {voice}.")
            staged = target.with_suffix(".tmp")
            try:
                soundfile.write(staged, samples, sample_rate, format="OGG", subtype="VORBIS")
                staged.replace(target)
            finally:
                staged.unlink(missing_ok=True)
            wav.unlink()
            print(f"Generated {args.engine}/{target.name}", flush=True)


if __name__ == "__main__":
    main()
