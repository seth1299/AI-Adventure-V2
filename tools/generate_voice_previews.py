"""Generate compact release assets with `python -m tools.generate_voice_previews`."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
from tempfile import TemporaryDirectory

import soundfile

from ai_adventure.app.api_key_store import read_api_key
from ai_adventure.audio.tts.tts_manager import KokoroOnnxTTSEngine
from ai_adventure.audio.tts_request import TTSRequest
from ai_adventure.audio.tts_settings import GEMINI_TTS_MODELS, LOCAL_TTS_ENGINE
from ai_adventure.audio.voice_previews import PREVIEW_DIRECTORY, PREVIEW_TEXT, preview_key
from ai_adventure.audio.voices import KOKORO_VOICES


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
            wav = engine.synthesize_to_file(TTSRequest(text=PREVIEW_TEXT, voice=voice, speed=1.0))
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
