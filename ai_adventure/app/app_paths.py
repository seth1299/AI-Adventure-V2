from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

from ai_adventure.app.features import is_playtesting_build


@dataclass(frozen=True)
class AppPaths:
    """
    Centralized application paths.

    Args:
        app_data_dir: Root directory for saves, logs, and user settings.
        local_app_data_dir: Device-local root used for credentials and receipts.
        saves_dir: Directory containing save folders.
        logs_dir: Directory containing log files.
    """

    app_data_dir: Path
    saves_dir: Path
    logs_dir: Path
    local_app_data_dir: Path | None = None

    @property
    def benchmark_log_file(self) -> Path:
        """Append-only JSON Lines log containing Gemini benchmark metrics."""

        return self.logs_dir / "gemini_benchmark.jsonl"

    @property
    def repo_root(self) -> Path:
        """Returns the local project root when running from source."""

        return Path(__file__).resolve().parents[2]

    @property
    def legacy_app_dir(self) -> Path:
        """Returns the sibling legacy app directory used for local asset migration."""

        return self.repo_root.parent / "AI-Adventure"

    @property
    def sounds_dir(self) -> Path:
        """Returns the app-managed sound asset directory."""

        return self.app_data_dir / "sounds"

    @property
    def sound_effects_dir(self) -> Path:
        """Returns the app-managed one-shot sound-effect directory."""

        return self.app_data_dir / "sound_effects"

    @property
    def background_ambience_dir(self) -> Path:
        """Returns the app-managed looping background-ambience directory."""

        return self.app_data_dir / "background_ambience_tracks"

    @property
    def images_dir(self) -> Path:
        """Returns the persistent cross-save generated-image cache directory."""

        return self.app_data_dir / "images"

    @property
    def package_audio_dir(self) -> Path:
        """Returns the packaged source-tree audio asset directory."""

        return self.repo_root / "ai_adventure" / "audio"

    @property
    def package_default_images_dir(self) -> Path:
        """Returns the discoverable packaged item and skill artwork directory."""
        return self.repo_root / "ai_adventure" / "images"

    @property
    def package_data_dir(self) -> Path:
        """Returns the packaged source-tree data asset directory."""

        return self.repo_root / "ai_adventure" / "data"

    @property
    def app_icon_path(self) -> Path:
        """Returns the packaged application icon path."""

        return self.package_data_dir / "app_icon.ico"

    @property
    def package_music_tracks_dir(self) -> Path:
        """Returns the packaged music-track directory."""

        return self.package_audio_dir / "music_tracks"

    @property
    def package_sound_effects_dir(self) -> Path:
        """Returns the packaged one-shot sound-effect directory."""

        return self.package_audio_dir / "sound_effects"

    @property
    def package_background_ambience_dir(self) -> Path:
        """Returns the packaged looping background-ambience directory."""

        return self.package_audio_dir / "background_ambience_tracks"

    @property
    def package_tts_dir(self) -> Path:
        """Returns the packaged TTS asset directory."""

        return self.package_audio_dir / "tts"

    @property
    def tts_output_dir(self) -> Path:
        """Returns the temporary app-managed narration output directory."""

        return self.app_data_dir / "tts_cache"

    @property
    def tts_models_dir(self) -> Path:
        """Returns the app-managed TTS model directory."""

        return self.app_data_dir / "models" / "tts"

    @property
    def new_game_templates_path(self) -> Path:
        """Returns the reusable new-game wizard templates path."""

        return self.app_data_dir / "new_game_templates.json"

    @property
    def saved_characters_dir(self) -> Path:
        return self.saves_dir / "saved_characters"

    @property
    def legacy_saved_character_dirs(self) -> tuple[Path, ...]:
        directories = (self.app_data_dir / "saved_characters",)
        if getattr(sys, "frozen", False):
            directories += (Path(sys.executable).parent / "saved_characters",)
        return directories

    @property
    def saved_species_dir(self) -> Path:
        return self.app_data_dir / "saved_species"

    @property
    def legacy_new_game_template_path(self) -> Path:
        """Returns the old single-template new-game wizard path."""

        return self.app_data_dir / "new_game_template.json"

    @property
    def app_settings_path(self) -> Path:
        """Returns the app-level settings file path."""

        return self.app_data_dir / "settings.json"

    @property
    def tutorial_script_path(self) -> Path:
        return self.app_data_dir / "tutorial.json"

    @property
    def tutorial_progress_path(self) -> Path:
        return self.app_data_dir / "tutorial_progress.json"

    @property
    def gemini_api_key_path(self) -> Path:
        """Returns the exact local file used for the Gemini API key."""

        storage_root = self.local_app_data_dir or self.app_data_dir
        return (storage_root / "gemini_api_key.txt").expanduser().resolve()

    @property
    def gemini_terms_acceptance_path(self) -> Path:
        """Returns the local, non-secret terms-acceptance receipt path."""

        storage_root = self.local_app_data_dir or self.app_data_dir
        return (storage_root / "gemini_api_key_terms_acceptance.json").expanduser().resolve()

    @property
    def kokoro_model_path(self) -> Path:
        """Returns the best known Kokoro ONNX model path."""

        full_model = self.package_tts_dir / "kokoro-v1.0.onnx"
        fp16_model = self.package_tts_dir / "kokoro-v1.0.fp16.onnx"
        prefer_fp16 = os.getenv("AI_ADVENTURE_KOKORO_PRECISION", "").casefold() == "fp16"
        package_models = (fp16_model, full_model) if prefer_fp16 else (full_model, fp16_model)
        return self._first_existing_path(
            os.getenv("AI_ADVENTURE_KOKORO_MODEL_PATH"),
            *package_models,
            self.tts_models_dir / "kokoro" / "kokoro-v1.0.onnx",
            self.repo_root / "models" / "tts" / "kokoro" / "kokoro-v1.0.onnx",
            self.legacy_app_dir / "models" / "tts" / "kokoro" / "kokoro-v1.0.onnx",
            fallback=self.tts_models_dir / "kokoro" / "kokoro-v1.0.onnx",
        )

    @property
    def kokoro_voices_path(self) -> Path:
        """Returns the best known Kokoro voices file path."""

        return self._first_existing_path(
            os.getenv("AI_ADVENTURE_KOKORO_VOICES_PATH"),
            self.package_tts_dir / "voices-v1.0.bin",
            self.tts_models_dir / "kokoro" / "voices-v1.0.bin",
            self.repo_root / "models" / "tts" / "kokoro" / "voices-v1.0.bin",
            self.legacy_app_dir / "models" / "tts" / "kokoro" / "voices-v1.0.bin",
            fallback=self.tts_models_dir / "kokoro" / "voices-v1.0.bin",
        )

    @classmethod
    def create(cls) -> "AppPaths":
        """
        Creates platform-appropriate application paths.

        Returns:
            AppPaths with all required directories created.
        """

        app_data_env = os.getenv("APPDATA")
        local_app_data_env = os.getenv("LOCALAPPDATA")

        app_directory_name = (
            "AI Adventure Playtesting"
            if is_playtesting_build()
            else "AI Adventure"
        )

        if app_data_env is not None and app_data_env.strip():
            app_data_dir = Path(app_data_env) / app_directory_name
        else:
            fallback_directory_name = (
                ".ai_adventure_playtesting"
                if is_playtesting_build()
                else ".ai_adventure"
            )
            app_data_dir = Path.home() / fallback_directory_name

        if local_app_data_env is not None and local_app_data_env.strip():
            local_app_data_dir = Path(local_app_data_env) / app_directory_name
        else:
            local_app_data_dir = app_data_dir

        saves_dir = app_data_dir / "saves"
        logs_dir = app_data_dir / "logs"
        sounds_dir = app_data_dir / "sounds"
        images_dir = app_data_dir / "images"
        tts_output_dir = app_data_dir / "tts_cache"

        saves_dir.mkdir(parents=True, exist_ok=True)
        logs_dir.mkdir(parents=True, exist_ok=True)
        sounds_dir.mkdir(parents=True, exist_ok=True)
        images_dir.mkdir(parents=True, exist_ok=True)
        tts_output_dir.mkdir(parents=True, exist_ok=True)

        return cls(
            app_data_dir=app_data_dir,
            saves_dir=saves_dir,
            logs_dir=logs_dir,
            local_app_data_dir=local_app_data_dir,
        )

    def _first_existing_path(
        self,
        *candidates: str | Path | None,
        fallback: Path,
    ) -> Path:
        """Returns the first existing candidate path, otherwise a fallback."""

        for candidate in candidates:
            if candidate is None:
                continue

            candidate_path = Path(candidate).expanduser()

            if candidate_path.exists():
                return candidate_path

        return fallback
