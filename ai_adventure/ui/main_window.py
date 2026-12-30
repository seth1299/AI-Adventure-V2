from __future__ import annotations

from ai_adventure.template_images import capture_template_image
from ai_adventure.currency import normalize_currency_denominations
from ai_adventure.saved_characters import SavedCharacterLibrary
from ai_adventure.ui.saved_characters import SavedCharactersDialog
from ai_adventure.new_game_templates import resolve_template_character, save_template_image, setup_with_template_character
from ai_adventure.application.opening_request import OpeningRequest, opening_request_path
from ai_adventure.app.tutorial import TutorialCatalog, TutorialProgress

from ai_adventure.ui.widgets.containers import CurrentPageStackedWidget

import logging
from math import ceil
from time import monotonic

from ai_adventure.ui.common import *  # noqa: F401,F403
from ai_adventure.ui.dialogues import *  # noqa: F401,F403
from ai_adventure.ui.image_sources import NewGameImageSourceDialog
from ai_adventure.ui.game_shell import *  # noqa: F401,F403
from ai_adventure.ui.game_shell import _DetachedTabWindow
from ai_adventure.ui.screens.main_menu import MainMenuScreen
from ai_adventure.ui.screens.help import ApplicationHelpDialog
from ai_adventure.ui.tutorial import TutorialController
from ai_adventure.ui.screens.story import StoryScreen
from ai_adventure.ui.screens.character import CharacterScreen
from ai_adventure.ui.screens.bestiary import BestiaryScreen
from ai_adventure.ui.screens.travel import TravelScreen
from ai_adventure.ui.screens.calendar import CalendarScreen
from ai_adventure.ui.screens.inventory import *  # noqa: F401,F403
from ai_adventure.ui.common import _inventory_item_display_name, _inventory_quantity_display
from ai_adventure.ui.screens.party import PartyScreen
from ai_adventure.ui.screens.npcs import NpcsScreen
from ai_adventure.ui.screens.tasks import ActiveTasksScreen
from ai_adventure.ui.screens.stats import StatsScreen
from ai_adventure.ui.screens.magic import MagicScreen
from ai_adventure.ui.screens.alchemy import AlchemyNotebookScreen
from ai_adventure.ui.screens.notes import NotesScreen
from ai_adventure.ui.screens.settings import SettingsScreen
from ai_adventure.ui.wizards.new_game import (
    DEFAULT_GAME_GENRES,
    DEFAULT_GAME_QUESTS,
    DEFAULT_GAME_QUEST_DESCRIPTIONS,
    DEFAULT_MAGIC_TRADITIONS,
    DEFAULT_MAGIC_TRADITION_DESCRIPTIONS,
    NewGameWizard,
    open_gemini_key_settings,
)
from ai_adventure.ui.workers.gemini import (
    GeminiNewGameWorker as _GeminiNewGameWorker,
    GeminiD20TestPlanWorker as _GeminiD20TestPlanWorker,
    GeminiStoryWorker as _GeminiStoryWorker,
    GeminiVisualAssetWorker as _GeminiVisualAssetWorker,
)
from ai_adventure.ui.workers.visual_assets import _VisualAssetCoordinator

_ExtractedMainMenuScreen = MainMenuScreen

LOGGER = logging.getLogger(__name__)


class _NewGameGenerationProgressDialog(QDialog):
    """Application-modal progress display for staged new-game generation."""

    _SEQUENCE = (
        "setup_compilation",
        "world_skeleton",
        "world_repair",
        "entities_mechanics",
        "entities_repair",
        "opening_prose",
        "opening_repair",
        "final_commit",
        "initial_visuals",
    )
    _PROGRESS = {
        "setup_compilation": 3,
        "world_skeleton": 15,
        "world_repair": 27,
        "entities_mechanics": 42,
        "entities_repair": 57,
        "opening_prose": 72,
        "opening_repair": 84,
        "final_commit": 96,
        "initial_visuals": 99,
    }
    _LABELS = {
        "setup_compilation": "Preparing the generation plan...",
        "world_skeleton": "Generating the World Skeleton...",
        "world_repair": "Checking the World Skeleton...",
        "entities_mechanics": "Generating Entities and Mechanics...",
        "entities_repair": "Checking Entities and Mechanics...",
        "opening_prose": "Writing the Opening Prose...",
        "opening_repair": "Checking the Opening Prose...",
        "final_commit": "Finalizing the new adventure...",
        "initial_visuals": "Generating the initial world images...",
    }

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._allow_close = False
        self._repair_count = 0
        self._sequence_index = -1
        self._last_stage_time = monotonic()
        self._stage_durations: list[float] = []
        self._eta_timer = QTimer(self)
        self._eta_timer.setInterval(1000)
        self._eta_timer.timeout.connect(self._update_eta)

        self.setWindowTitle("Creating New Adventure")
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.setModal(True)
        self.setWindowFlags(
            Qt.WindowType.Dialog
            | Qt.WindowType.CustomizeWindowHint
            | Qt.WindowType.WindowTitleHint
        )
        self.setFixedSize(520, 175)

        title = QLabel("Gemini is creating your new adventure.")
        title.setStyleSheet("font-size: 15px; font-weight: bold;")
        title.setWordWrap(True)
        self.stage_label = QLabel(self._LABELS["setup_compilation"])
        self.stage_label.setWordWrap(True)
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(True)
        self.eta_label = QLabel("Estimated time remaining: calculating...")
        self.eta_label.setWordWrap(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(10)
        layout.addWidget(title)
        layout.addWidget(self.stage_label)
        layout.addWidget(self.progress_bar)
        layout.addWidget(self.eta_label)

    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        self._eta_timer.start()
        self._update_eta()

    def update_phase(self, phase: str) -> None:
        """Advances the display to the next worker-reported generation phase."""

        if phase == "targeted_repairs":
            self._repair_count += 1
            repair_names = ("world_repair", "entities_repair", "opening_repair")
            stage = repair_names[min(self._repair_count - 1, len(repair_names) - 1)]
        else:
            stage = phase
        if stage not in self._PROGRESS:
            return

        sequence_index = self._SEQUENCE.index(stage)
        if sequence_index > self._sequence_index:
            now = monotonic()
            if self._sequence_index >= 0:
                self._stage_durations.append(now - self._last_stage_time)
            self._last_stage_time = now
            self._sequence_index = sequence_index

        self.stage_label.setText(self._LABELS[stage])
        self.progress_bar.setValue(self._PROGRESS[stage])
        self._update_eta()

    def finish(self) -> None:
        """Marks the opening as ready and closes the modal programmatically."""

        self._eta_timer.stop()
        self.progress_bar.setValue(100)
        self.stage_label.setText("Opening message ready.")
        self.eta_label.setText("Generation complete.")
        self._allow_close = True
        QDialog.close(self)

    def set_visual_generation_pending(self) -> None:
        """Shows that finalized world images are still being generated."""

        self.update_phase("initial_visuals")

    def _update_eta(self) -> None:
        if len(self._stage_durations) < 2:
            self.eta_label.setText("Estimated time remaining: calculating...")
            return
        average_duration = sum(self._stage_durations) / len(self._stage_durations)
        remaining_stages = max(0, len(self._SEQUENCE) - self._sequence_index)
        elapsed_current_stage = max(0.0, monotonic() - self._last_stage_time)
        remaining_seconds = max(
            0.0, average_duration * remaining_stages - elapsed_current_stage
        )
        if remaining_seconds < 1:
            estimate = "under 1 second"
        elif remaining_seconds < 60:
            estimate = f"about {ceil(remaining_seconds)} seconds"
        else:
            estimate = f"about {remaining_seconds / 60:.1f} minutes"
        self.eta_label.setText(f"Estimated time remaining: {estimate}")

    def closeEvent(self, event: Any) -> None:
        """Prevents the player from dismissing generation in progress."""

        if self._allow_close:
            self._eta_timer.stop()
            super().closeEvent(event)
        else:
            event.ignore()

    def reject(self) -> None:
        """Ignores Escape and other user-triggered dialog rejection."""

        if self._allow_close:
            super().reject()


class MainWindow(QMainWindow):
    """
    Main application window.

    Owns the Main Menu and the in-game tab shell.
    """

    def __init__(self, app_paths: AppPaths) -> None:
        """
        Args:
            app_paths: Centralized application paths.
        """

        super().__init__()

        self.app_paths = app_paths
        self.save_game_service = SaveGameService(self.app_paths.saves_dir)
        self.active_repository: SaveRepository | None = None
        self._new_game_thread: QThread | None = None
        self._new_game_worker: QObject | None = None
        self._pending_new_game_repository: SaveRepository | None = None
        self._pending_new_game_setup: dict[str, Any] | None = None
        self._new_game_progress_dialog: _NewGameGenerationProgressDialog | None = None
        self._new_game_image_source_dialog: NewGameImageSourceDialog | None = None
        self.playtesting_build = is_playtesting_build()
        self.tutorial = TutorialController(
            TutorialCatalog(app_paths.tutorial_script_path, playtesting=self.playtesting_build),
            TutorialProgress.load(app_paths.tutorial_progress_path),
            self,
        )
        self.ai_enabled = is_ai_enabled()
        self.tts_enabled = is_tts_enabled()
        self.app_settings = load_app_settings(
            self.app_paths.app_settings_path,
            fallback_theme=self._latest_saved_theme(),
            tts_enabled=self.tts_enabled,
        )
        self.new_game_service = NewGameService(
            tts_enabled=self.tts_enabled,
            audio_defaults=self.app_settings["audio"],
        )
        self.menu_theme = _normalize_theme_name(self.app_settings["theme"])
        self.sound_manager = (
            None
            if self.playtesting_build or _SoundManagerClass is None
            else _SoundManagerClass(
                prepare_sound_directory(self.app_paths),
                prepare_sound_effect_directory(self.app_paths),
                prepare_background_ambience_directory(self.app_paths),
                user_music_directory=self.app_paths.sounds_dir,
                user_sound_effects_directory=self.app_paths.sound_effects_dir,
                user_background_ambience_directory=self.app_paths.background_ambience_dir,
                packaged_music_directory=self.app_paths.package_music_tracks_dir,
                packaged_sound_effects_directory=self.app_paths.package_sound_effects_dir,
                packaged_background_ambience_directory=self.app_paths.package_background_ambience_dir,
            )
        )
        self.narration_player = _create_narration_player(self.app_paths)

        self.application_name = (
            "AI Adventure Playtesting"
            if self.playtesting_build
            else "AI Adventure"
        )
        self.setWindowTitle(self.application_name)
        self._set_app_icon()
        self.resize(1100, 750)

        self.stack = CurrentPageStackedWidget()
        self.setCentralWidget(self.stack)
        self._menu_music_watchdog = QTimer(self)
        self._menu_music_watchdog.setInterval(1000)
        self._menu_music_watchdog.timeout.connect(self._ensure_main_menu_music)

        self.saved_character_library = SavedCharacterLibrary(self.app_paths.saved_characters_dir, include_bundled=True)
        self.saved_character_library.migrate_from(*self.app_paths.legacy_saved_character_dirs)
        self.main_menu = _ExtractedMainMenuScreen(
            saves_dir=self.app_paths.saves_dir,
            save_service=self.save_game_service,
            on_new_game=self.start_new_game_wizard,
            on_load_game=self.load_game_from_path,
            on_settings=self.open_main_menu_settings,
            on_templates=self.open_new_game_templates,
            on_saved_characters=self.open_saved_characters,
            on_help=self.open_application_help,
            application_name=self.application_name,
            new_game_label="New Playtest" if self.playtesting_build else "New Game",
            show_templates=not self.playtesting_build,
        )

        self.game_shell = GameShell(
            on_return_to_menu=self.return_to_menu,
            on_theme_changed=self._apply_active_theme,
            sound_manager=self.sound_manager,
            narration_player=self.narration_player,
            tts_enabled=self.tts_enabled,
            on_app_tts_settings_saved=self._persist_app_tts_settings,
            global_tts_settings_provider=lambda: self.app_settings["audio"],
            custom_voice_storage_path=self.app_paths.app_settings_path,
            gemini_api_key_path=self.app_paths.gemini_api_key_path,
            generated_images_dir=self.app_paths.images_dir,
            playtesting_tools=self.playtesting_build,
            ai_enabled=self.ai_enabled,
            saved_character_library=self.saved_character_library,
        )
        self.game_shell.visual_asset_coordinator.initial_batch_finished.connect(
            self._handle_initial_visuals_ready
        )
        self.game_shell.story_screen.opening_retry_requested.connect(self._retry_new_game_opening)

        self.tutorial.register(
            "main_menu", self.main_menu,
            new_game=self.main_menu.new_game_button,
            existing_saves=self.main_menu.save_combo,
            settings=self.main_menu.settings_button,
            help=self.main_menu.help_button,
        )
        self.game_shell.register_tutorial(self.tutorial)
        self.stack.addWidget(self.main_menu)
        self.stack.addWidget(self.game_shell)

        self.return_to_menu()

    def _set_app_icon(self) -> None:
        """Sets the main-window icon when the packaged icon is available."""

        icon_path = self.app_paths.app_icon_path

        if not icon_path.exists():
            LOGGER.warning("Application icon not found: %s", icon_path)
            return

        icon = QIcon(str(icon_path))

        if icon.isNull():
            LOGGER.warning("Application icon could not be loaded: %s", icon_path)
            return

        self.setWindowIcon(icon)

    def start_new_game_wizard(self) -> None:
        """Opens the New Game Wizard."""

        if self.playtesting_build:
            self._start_new_playtest()
            return

        mode, template_setup, loaded_template_name = (
            self._choose_new_game_template_setup()
        )

        if mode is None:
            return
        simple = mode == "simple"

        skill_catalog: list[dict[str, Any]] = []
        starter_item_catalog: list[dict[str, Any]] = []
        currency_catalog: dict[str, dict[str, Any]] = {}
        choice_catalogs: dict[str, list[str]] = {
            "genres": list(DEFAULT_GAME_GENRES),
            "traditions": list(DEFAULT_MAGIC_TRADITIONS),
            "locations": [],
            "npcs": [],
            "quests": list(DEFAULT_GAME_QUESTS),
            "calendar_days": list(GREGORIAN_CALENDAR_SETTINGS["day_names"]),
            "calendar_months": list(GREGORIAN_CALENDAR_SETTINGS["month_names"]),
            "calendar_seasons": [
                str(season["name"]) for season in GREGORIAN_CALENDAR_SETTINGS["seasons"]
            ],
            "calendar_weather": [
                "clear", "cloudy", "rain", "snow", "fog", "windy", "stormy", "dry", "humid",
                *[
                    str(season["weather_hint"])
                    for season in GREGORIAN_CALENDAR_SETTINGS["seasons"]
                ],
            ],
        }
        choice_descriptions: dict[str, dict[str, str]] = {
            "locations": {}, "npcs": {}, "quests": {}, "traditions": {},
        }

        def add_catalog_description(category: str, name: Any, description: Any) -> None:
            clean_name = str(name or "").strip()
            clean_description = str(description or "").strip()
            if not clean_name:
                return
            key = clean_name.casefold()
            existing = choice_descriptions[category].get(key, "")
            if len(clean_description) > len(existing):
                choice_descriptions[category][key] = clean_description

        saved_templates = [] if simple else load_new_game_templates(
            self.app_paths.new_game_templates_path,
            legacy_template_path=self.app_paths.legacy_new_game_template_path,
            normalize_setups=False,
            include_bundled=True,
        )

        def template_rows(setup: dict[str, Any], key: str) -> list[Any]:
            value = setup.get(key, [])
            return value if isinstance(value, list) else []

        for saved_template in saved_templates:
            setup = saved_template.setup
            if not isinstance(setup, dict):
                continue
            skill_catalog.extend(
                skill for skill in template_rows(setup, "skills")
                if isinstance(skill, dict)
            )
            for denomination in normalize_currency_denominations(
                setup.get("currency_denominations"), fallback_denominations=[]
            ):
                currency_catalog.setdefault(denomination["name"].casefold(), denomination)
            genre = str(setup.get("specified_genre", "") or "")
            choice_catalogs["genres"].extend(
                part.strip() for part in genre.replace(";", ",").split(",") if part.strip()
            )
            template_genres = [
                part.strip()
                for part in genre.replace(";", ",").split(",")
                if part.strip()
            ]
            for item in template_rows(setup, "starter_items"):
                if not isinstance(item, dict):
                    continue
                item_name = str(item.get("item_request") or item.get("name") or "").strip()
                if item_name:
                    starter_item_catalog.append(
                        {
                            "name": item_name,
                            "description": str(item.get("description", "") or "").strip(),
                            "genres": template_genres or ["*"],
                            "magic_related": bool(item.get("magic_related", False)),
                        }
                    )
            for row in template_rows(setup, "starting_locations"):
                if isinstance(row, dict) and str(row.get("name", "")).strip():
                    choice_catalogs["locations"].append(str(row["name"]).strip())
                    add_catalog_description("locations", row.get("name"), row.get("description"))
            for row in template_rows(setup, "starting_npcs"):
                if isinstance(row, dict) and str(row.get("name", "")).strip():
                    choice_catalogs["npcs"].append(str(row["name"]).strip())
                    add_catalog_description("npcs", row.get("name"), row.get("description"))
            task = setup.get("starting_task", {})
            task = task if isinstance(task, dict) else {}
            task_body = task.get("task", {})
            if isinstance(task_body, dict) and str(task_body.get("name", "")).strip():
                choice_catalogs["quests"].append(str(task_body["name"]).strip())
                add_catalog_description("quests", task_body.get("name"), task_body.get("description"))
            magic = setup.get("magic", {})
            magic = magic if isinstance(magic, dict) else {}
            raw_traditions = magic.get("traditions", [])
            if isinstance(raw_traditions, list):
                choice_catalogs["traditions"].extend(
                    str(item.get("name", "")).strip()
                    for item in raw_traditions
                    if isinstance(item, dict) and str(item.get("name", "")).strip()
                )
                for item in raw_traditions:
                    if isinstance(item, dict):
                        add_catalog_description(
                            "traditions", item.get("name"), item.get("description")
                        )
            legacy_tradition = str(magic.get("tradition", "") or "")
            choice_catalogs["traditions"].extend(
                part.strip() for part in legacy_tradition.split(",") if part.strip()
            )
            calendar = setup.get("calendar", {})
            calendar = calendar if isinstance(calendar, dict) else {}
            for name in template_rows(calendar, "day_names"):
                choice_catalogs["calendar_days"].append(str(name))
            for name in template_rows(calendar, "month_names"):
                choice_catalogs["calendar_months"].append(str(name))
            seasons = calendar.get("seasons", [])
            if isinstance(seasons, list):
                for season in seasons:
                    if isinstance(season, dict):
                        choice_catalogs["calendar_seasons"].append(str(season.get("name", "")))
                        choice_catalogs["calendar_weather"].append(str(season.get("weather_hint", "")))
        for key, values in choice_catalogs.items():
            choice_catalogs[key] = sorted(
                {str(value).strip() for value in values if str(value).strip()},
                key=str.casefold,
            )
        for name, description in DEFAULT_GAME_QUEST_DESCRIPTIONS.items():
            add_catalog_description("quests", name, description)
        for name, description in DEFAULT_MAGIC_TRADITION_DESCRIPTIONS.items():
            add_catalog_description("traditions", name, description)

        def save_wizard_progress(setup: dict[str, Any], *, save_as: bool = False) -> bool:
            nonlocal loaded_template_name, loaded_template_baseline
            saved_name = self._save_new_game_wizard_progress(
                setup, suggested_name=loaded_template_name, save_as=save_as,
            )
            if not saved_name:
                return False
            loaded_template_name = saved_name
            try:
                loaded_template_baseline = normalize_new_game_setup(setup)
            except ValueError:
                # Partial drafts remain valid templates while the form is unfinished.
                loaded_template_baseline = deepcopy(setup)
            return True

        wizard = NewGameWizard(
            self,
            simple=simple,
            template_setup=template_setup,
            saved_character_library=self.saved_character_library,
            saved_species_dir=self.app_paths.saved_species_dir,
            skill_catalog=skill_catalog,
            starter_item_catalog=starter_item_catalog,
            currency_catalog=currency_catalog,
            choice_catalogs=choice_catalogs,
            choice_descriptions=choice_descriptions,
            tts_enabled=self.tts_enabled,
            audio_defaults=self.app_settings["audio"],
            voice_options=_narrator_voice_options(self.narration_player),
            on_sample_voice=self._play_narrator_sample,
            on_tts_settings_saved=self._persist_app_tts_settings,
            custom_voice_storage_path=self.app_paths.app_settings_path,
            api_key_path=self.app_paths.gemini_api_key_path,
            terms_acceptance_path=self.app_paths.gemini_terms_acceptance_path,
            sound_manager=self.sound_manager,
            on_save_and_exit=save_wizard_progress,
            on_save_as=lambda setup: save_wizard_progress(setup, save_as=True),
        )
        try:
            if simple:
                wizard.title_input.setText(self.save_game_service.next_available_title("New Adventure"))
            wizard.register_tutorial(self.tutorial)
            loaded_template_baseline = (
                wizard.build_setup() if loaded_template_name else None
            )

            while True:
                if wizard.exec() != QDialog.DialogCode.Accepted:
                    return

                clean_setup = wizard.build_setup()
                template_save_name: str | None = None
                image_template_name: str | None = None
                if (
                    loaded_template_name
                    and loaded_template_baseline is not None
                    and template_setup_has_changes(loaded_template_baseline, clean_setup)
                ):
                    template_action = self._prompt_for_modified_template_action(
                        loaded_template_name
                    )
                    if template_action is None:
                        continue
                    if template_action == "overwrite":
                        template_save_name = loaded_template_name
                    elif template_action == "save_as_new":
                        template_save_name = self._prompt_for_new_template_name(
                            loaded_template_name
                        )
                        if template_save_name is None:
                            continue
                elif loaded_template_name:
                    # Unchanged forms still retain new uploads chosen in the final step.
                    image_template_name = loaded_template_name

                while True:
                    clean_setup = wizard.build_setup()
                    try:
                        self._create_new_game_from_setup(
                            clean_setup,
                            template_save_name=template_save_name,
                            image_template_name=image_template_name,
                            auto_save_template_if_available=not simple and loaded_template_name is None,
                            simple_setup=simple,
                        )
                        return
                    except DuplicateSaveTitleError as error:
                        new_title = self._prompt_for_duplicate_save_title(
                            clean_setup["title"],
                            str(error),
                        )

                        if new_title is None:
                            break

                        wizard.title_input.setText(new_title)
                    except Exception:
                        LOGGER.exception("Failed to create new game.")
                        QMessageBox.critical(
                            self,
                            "New Game Failed",
                            "Could not create a new game.",
                        )
                        return
        finally:
            wizard.deleteLater()

    def _start_new_playtest(self) -> None:
        """Creates an isolated save without invoking setup generation or Gemini."""

        save_service = getattr(
            self,
            "save_game_service",
            SaveGameService(self.app_paths.saves_dir),
        )
        suggested_title = save_service.next_available_title("Stats Playtest")
        title, accepted = QInputDialog.getText(
            self,
            "New Playtest",
            "Playtest save name:",
            QLineEdit.EchoMode.Normal,
            suggested_title,
        )

        if not accepted:
            return

        clean_title = title.strip()

        if not clean_title:
            QMessageBox.warning(
                self,
                "Missing Playtest Name",
                "Enter a name for the playtest save.",
            )
            return

        try:
            save_service = getattr(
                self,
                "save_game_service",
                SaveGameService(self.app_paths.saves_dir),
            )
            repository = save_service.create(clean_title)
        except DuplicateSaveTitleError as error:
            QMessageBox.warning(self, "Playtest Name Already Exists", str(error))
            return
        except Exception:
            LOGGER.exception("Failed to create playtest save.")
            QMessageBox.critical(
                self,
                "New Playtest Failed",
                "Could not create the playtest save.",
            )
            return

        repository.set_setting("theme", self.menu_theme)
        self.open_repository(repository)

    def open_application_help(self) -> None:
        dialog = ApplicationHelpDialog(self, self.tutorial)
        dialog.exec()
        dialog.deleteLater()

    def open_main_menu_settings(self) -> None:
        """Opens app-level settings from the Main Menu."""

        dialog = MainMenuSettingsDialog(
            self,
            settings=self.app_settings,
            tts_enabled=self.tts_enabled,
            music_enabled=not self.playtesting_build,
            sound_manager=self.sound_manager,
            voice_options=_narrator_voice_options(self.narration_player),
            on_sample_voice=self._play_narrator_sample,
            custom_voice_storage_path=self.app_paths.app_settings_path,
            on_restore_defaults=lambda settings: self._apply_app_settings(settings, persist=True),
            on_gemini_key_settings=lambda parent: open_gemini_key_settings(
                parent, self.app_paths.gemini_api_key_path, self.app_paths.gemini_terms_acceptance_path,
            ),
        )

        try:
            accepted = dialog.exec() == QDialog.DialogCode.Accepted
            settings = dialog.build_settings() if accepted else self.app_settings
        finally:
            dialog.deleteLater()

        self._apply_app_settings(settings, persist=accepted)

    def open_saved_characters(self) -> None:
        dialog = SavedCharactersDialog(self.saved_character_library, self)
        dialog.exec()
        dialog.deleteLater()

    def open_new_game_templates(self) -> None:
        """Opens the app-level new-game template manager."""

        dialog = NewGameTemplateManagerDialog(
            self,
            template_path=self.app_paths.new_game_templates_path,
            legacy_template_path=self.app_paths.legacy_new_game_template_path,
            saved_character_library=getattr(self, "saved_character_library", None),
            saved_species_dir=self.app_paths.saved_species_dir,
            include_bundled=True,
            sound_manager=self.sound_manager,
            audio_defaults=self.app_settings["audio"],
            voice_options=_narrator_voice_options(self.narration_player),
            on_sample_voice=self._play_narrator_sample,
            on_tts_settings_saved=self._persist_app_tts_settings,
            custom_voice_storage_path=self.app_paths.app_settings_path,
            tts_enabled=self.tts_enabled,
        )
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def _choose_new_game_template_setup(
        self,
    ) -> tuple[str | None, dict[str, Any] | None, str | None]:
        """Chooses Simple, Advanced, or an existing template to edit in Advanced."""

        choice = QDialog(self)
        choice.setObjectName("newGameChoice")
        choice.setWindowTitle("New Game")
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        simple_button = buttons.addButton("Simple", QDialogButtonBox.ButtonRole.AcceptRole)
        advanced_button = buttons.addButton("Advanced", QDialogButtonBox.ButtonRole.ActionRole)
        template_button = buttons.addButton("Load Template", QDialogButtonBox.ButtonRole.ActionRole)
        self.tutorial.register(
            "new_game_choice", choice, simple=simple_button, scratch=advanced_button, load_template=template_button,
        )
        layout = QVBoxLayout(choice)
        prompt = QLabel("Choose Simple for a quick start, or Advanced to customize the world and character in detail.")
        prompt.setWordWrap(True)
        layout.addWidget(prompt)
        layout.addWidget(buttons)
        layout.addStretch()
        if self.tutorial.has_unread(choice):
            # Leave room below the chooser buttons for the first-time card.
            available_height = self.screen().availableGeometry().height() - 48
            height = max(310, 13 * choice.fontMetrics().lineSpacing())
            choice.resize(560, min(height, available_height))

        template_selected = QDialog.DialogCode.Accepted + 1
        advanced_selected = template_selected + 1
        buttons.accepted.connect(choice.accept)
        buttons.rejected.connect(choice.reject)
        template_button.clicked.connect(lambda: choice.done(template_selected))
        advanced_button.clicked.connect(lambda: choice.done(advanced_selected))
        simple_button.setDefault(True)
        result = choice.exec()
        choice.deleteLater()
        if result == QDialog.DialogCode.Rejected:
            return None, None, None

        if result != template_selected:
            return ("advanced" if result == advanced_selected else "simple"), None, None

        templates = load_new_game_templates(
            self.app_paths.new_game_templates_path,
            legacy_template_path=self.app_paths.legacy_new_game_template_path,
            include_bundled=True,
        )

        if not templates:
            QMessageBox.information(
                self,
                "No Templates Found",
                "No saved new-game templates were found. Starting from scratch instead.",
            )
            return "advanced", None, None

        template_names = [template.name for template in templates]
        selected_name, accepted = QInputDialog.getItem(
            self,
            "Load New Game Template",
            "Template:",
            template_names,
            0,
            False,
        )

        if not accepted:
            return None, None, None

        for template in templates:
            if template.name == selected_name:
                if not template.compatible:
                    QMessageBox.warning(self, "Older rules template", "This template predates Stats and cannot start a new adventure. It has not been changed; create a new Stats template.")
                    return None, None, None
                setup = template.setup
                try:
                    character = resolve_template_character(
                        setup, getattr(self, "saved_character_library", None), bundled_only=template.bundled,
                    )
                    if character is not None:
                        setup = setup_with_template_character(setup, character)
                except (OSError, ValueError) as error:
                    QMessageBox.warning(self, "Saved Character Unavailable", str(error))
                    return None, None, None
                if character is not None:
                    try:
                        setup = normalize_new_game_setup(setup)
                    except ValueError:
                        # Partial templates can be completed in the wizard.
                        pass
                return (
                    "advanced",
                    self._template_setup_with_available_title(
                        setup,
                        template_name=template.name,
                    ),
                    template.name,
                )

        return "advanced", None, None

    def _prompt_for_modified_template_action(self, template_name: str) -> str | None:
        """Asks how changed wizard values should affect the loaded template."""

        choice = QMessageBox(self)
        choice.setWindowTitle("Template Changed")
        choice.setText(
            f'It looks like you made changes to the template "{template_name}".'
        )
        choice.setInformativeText("What would you like to do?")
        overwrite_button = choice.addButton(
            "Overwrite Existing Template",
            QMessageBox.ButtonRole.AcceptRole,
        )
        save_new_button = choice.addButton(
            "Save as New Template",
            QMessageBox.ButtonRole.ActionRole,
        )
        game_only_button = choice.addButton(
            "Create Game Only",
            QMessageBox.ButtonRole.DestructiveRole,
        )
        cancel_button = choice.addButton(QMessageBox.StandardButton.Cancel)
        choice.exec()
        clicked = choice.clickedButton()
        if clicked == overwrite_button:
            return "overwrite"
        if clicked == save_new_button:
            return "save_as_new"
        if clicked == game_only_button:
            return "game_only"
        if clicked == cancel_button:
            return None
        return None

    def _prompt_for_new_template_name(self, source_name: str) -> str | None:
        """Prompts until a non-empty, unused template name is supplied."""

        existing_names = {
            template.name.casefold()
            for template in load_new_game_templates(
                self.app_paths.new_game_templates_path,
                legacy_template_path=self.app_paths.legacy_new_game_template_path,
                normalize_setups=False,
                include_bundled=True,
            )
        }
        suggested_name = f"{source_name} Copy"
        suffix = 2
        while suggested_name.casefold() in existing_names:
            suggested_name = f"{source_name} Copy {suffix}"
            suffix += 1

        while True:
            template_name, accepted = QInputDialog.getText(
                self,
                "Save as New Template",
                "New template name:",
                QLineEdit.EchoMode.Normal,
                suggested_name,
            )
            if not accepted:
                return None
            clean_name = template_name.strip()
            if not clean_name:
                QMessageBox.warning(
                    self,
                    "Missing Template Name",
                    "Enter a template name.",
                )
                continue
            if clean_name.casefold() in existing_names:
                QMessageBox.warning(
                    self,
                    "Template Already Exists",
                    f'A template named "{clean_name}" already exists.',
                )
                continue
            return clean_name

    def _save_new_game_wizard_progress(
        self,
        setup: dict[str, Any],
        *,
        suggested_name: str | None = None,
        save_as: bool = True,
    ) -> str | None:
        """Saves the wizard's partial state and returns the successfully saved name."""

        template_path = self.app_paths.new_game_templates_path
        default_name = (
            str(suggested_name or "").strip()
            or str(setup.get("title", "") or "").strip()
            or "New Game Draft"
        )
        prompt_for_name = save_as or not str(suggested_name or "").strip()
        while True:
            if prompt_for_name:
                template_name, accepted = QInputDialog.getText(
                    self,
                    "Save New Game Template As",
                    "Template name:",
                    QLineEdit.EchoMode.Normal,
                    default_name,
                )
                if not accepted:
                    return None
            else:
                template_name = default_name
            clean_name = template_name.strip()
            if not clean_name:
                QMessageBox.warning(
                    self,
                    "Missing Template Name",
                    "Enter a template name before saving.",
                )
                continue

            existing_names = {
                template.name.casefold()
                for template in load_new_game_templates(
                    template_path,
                    legacy_template_path=self.app_paths.legacy_new_game_template_path,
                    normalize_setups=False,
                    include_bundled=True,
                )
            }
            if prompt_for_name and clean_name.casefold() in existing_names:
                overwrite = QMessageBox.question(
                    self,
                    "Replace Existing Template?",
                    f'A template named "{clean_name}" already exists. Replace it?',
                    QMessageBox.StandardButton.Yes
                    | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if overwrite != QMessageBox.StandardButton.Yes:
                    default_name = clean_name
                    continue

            if not save_new_game_template(
                template_path,
                setup,
                template_name=clean_name,
                normalize_setup=False,
                legacy_template_path=self.app_paths.legacy_new_game_template_path,
            ):
                QMessageBox.warning(
                    self,
                    "Template Not Saved",
                    "Could not save the current New Game progress.",
                )
                return None

            if prompt_for_name:
                QMessageBox.information(
                    self,
                    "New Game Progress Saved",
                    f'Your progress was saved as the template "{clean_name}".',
                )
            return clean_name

    def _template_setup_with_available_title(
        self,
        setup: dict[str, Any],
        *,
        template_name: str = "",
    ) -> dict[str, Any]:
        """Returns template setup with a title that does not collide with saves."""

        template_setup = dict(setup)
        template_setup["title"] = _next_available_save_title(
            self.app_paths.saves_dir,
            template_name or str(template_setup.get("title", "")),
        )
        return template_setup

    def _prompt_for_duplicate_save_title(
        self,
        current_title: str,
        message: str,
    ) -> str | None:
        """Asks for a replacement save title after a duplicate title collision."""

        suggested_title = _next_available_save_title(
            self.app_paths.saves_dir,
            current_title,
        )

        while True:
            new_title, accepted = QInputDialog.getText(
                self,
                "Save Name Already Exists",
                f"{message}\n\nNew save name:",
                QLineEdit.EchoMode.Normal,
                suggested_title,
            )

            if not accepted:
                return None

            clean_title = new_title.strip()

            if clean_title:
                return clean_title

            QMessageBox.warning(
                self,
                "Missing Save Name",
                "Enter a save name before starting.",
            )

    def _create_new_game_from_setup(
        self,
        clean_setup: dict[str, Any],
        *,
        template_save_name: str | None = None,
        image_template_name: str | None = None,
        auto_save_template_if_available: bool = False,
        simple_setup: bool = False,
    ) -> None:
        """Creates a new save from normalized setup and opens the shell."""

        clean_setup = self._normalize_new_game_setup_for_runtime(clean_setup)
        new_game_service = getattr(
            self,
            "new_game_service",
            NewGameService(
                tts_enabled=getattr(self, "tts_enabled", True),
                audio_defaults=getattr(self, "app_settings", {}).get("audio", {}),
            ),
        )
        repository = new_game_service.create_repository(
            self.app_paths.saves_dir,
            clean_setup,
            theme=self.menu_theme,
            defer_starting_inventory=self.ai_enabled,
        )
        if simple_setup:
            repository.set_setting("new_game.simple_setup", True)

        effective_template_name = template_save_name
        if effective_template_name is None and auto_save_template_if_available:
            effective_template_name = available_automatic_template_name(
                self.app_paths.new_game_templates_path,
                clean_setup,
                legacy_template_path=self.app_paths.legacy_new_game_template_path,
                include_bundled=True,
            )

        if effective_template_name:
            saved = save_new_game_template(
                self.app_paths.new_game_templates_path,
                {**clean_setup, "title": effective_template_name},
                template_name=effective_template_name,
                legacy_template_path=self.app_paths.legacy_new_game_template_path,
            )
            if saved:
                repository.set_setting("new_game.template_name", effective_template_name)
            else:
                QMessageBox.warning(
                    self, "Template Not Saved",
                    "The game was created, but the template could not be saved.",
                )
        elif image_template_name:
            repository.set_setting("new_game.template_name", image_template_name)
        self.open_repository(repository, new_game=True)

        if not self.ai_enabled:
            return

        self.game_shell.story_screen.set_initial_generation_pending(True)
        self.game_shell.menu_button.setEnabled(False)
        self._show_new_game_progress_dialog()
        self._start_new_game_generation(repository, clean_setup)

    def _show_new_game_progress_dialog(self) -> None:
        """Shows the non-dismissible modal used during staged generation."""

        existing = self._new_game_progress_dialog
        if existing is not None:
            existing.finish()
        dialog = _NewGameGenerationProgressDialog(self)
        self._new_game_progress_dialog = dialog
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def _start_new_game_generation(
        self,
        repository: SaveRepository,
        setup: dict[str, Any],
    ) -> None:
        """Starts initial world synthesis without blocking the Qt UI thread."""

        self._pending_new_game_repository = repository
        self._pending_new_game_setup = dict(setup)
        repository.set_setting("new_game.opening_pending", True)
        self.game_shell.story_screen.set_initial_generation_pending(True)
        self.game_shell.menu_button.setEnabled(False)
        self.game_shell.story_screen.set_opening_retry_available(False)
        checkpoint_path = opening_request_path(repository.db_path)
        try:
            if checkpoint_path.exists():
                setup_packet = OpeningRequest(checkpoint_path).setup_packet
            else:
                setup_packet = self._build_new_game_setup_packet(setup)
                OpeningRequest(checkpoint_path, setup_packet)
        except Exception:
            LOGGER.exception("Failed to prepare the saved Gemini new-game request.")
            self._finish_failed_new_game_generation(temporary_failure=False)
            return

        thread = QThread(self)
        worker = _GeminiNewGameWorker(
            setup_packet,
            self.app_paths.gemini_api_key_path,
            opening_request_path=checkpoint_path,
        )
        worker.moveToThread(thread)

        thread.started.connect(worker.run)
        worker.completed.connect(self._handle_new_game_generation_result)
        if hasattr(worker, "inventory_review_requested"):
            worker.inventory_review_requested.connect(
                self._review_new_game_starting_inventory, Qt.ConnectionType.BlockingQueuedConnection,
            )
        worker.phase_changed.connect(self._handle_new_game_generation_phase)
        worker.configuration_error.connect(self._handle_new_game_generation_configuration_error)
        worker.request_failed.connect(self._handle_new_game_generation_request_failure)
        worker.failed.connect(self._handle_new_game_generation_failure)
        worker.finished.connect(thread.quit)
        worker.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(lambda: self._clear_new_game_worker(thread, worker))
        self._new_game_thread = thread
        self._new_game_worker = worker
        thread.start()

    def _build_new_game_setup_packet(self, setup: dict[str, Any]) -> dict[str, Any]:
        """Capture the setup and audio catalog once for subsequent retries."""
        return NewGameService.build_setup_packet(
            setup,
            valid_music_tracks=(
                self.sound_manager.get_valid_track_names()
                if self.sound_manager is not None else []
            ),
            valid_sound_effect_tracks=(
                self.sound_manager.get_valid_sound_effect_names()
                if self.sound_manager is not None else []
            ),
            valid_background_ambience_tracks=(
                getattr(self.sound_manager, "get_valid_background_ambience_names", lambda: [])()
                if self.sound_manager is not None else []
            ),
        )

    @Slot(object)
    def _review_new_game_starting_inventory(self, proposal) -> None:
        """Resolve carried load before the worker spends on opening narration."""
        repository = self._pending_new_game_repository
        if repository is None:
            return
        try:
            preview = proposal.preview(repository)
            if not preview["error"]:
                proposal.approved_items = proposal.items
                return
            from ai_adventure.ui.starting_inventory import StartingInventoryReviewDialog
            progress = self._new_game_progress_dialog
            if progress is not None:
                progress.hide()
            dialog = StartingInventoryReviewDialog(repository, proposal, self)
            try:
                if dialog.exec() == QDialog.DialogCode.Accepted:
                    proposal.approved_items = dialog.selected_items()
                    LOGGER.info("Player approved starting inventory: %s item stacks, %s lb carried.",
                                len(proposal.approved_items), dialog.preview["load"]["weight_lb"])
            finally:
                dialog.deleteLater()
                if progress is not None:
                    progress.show()
        except Exception:
            LOGGER.exception("Could not review generated starting inventory.")
            proposal.approved_items = None

    @Slot(object)
    def _handle_new_game_generation_result(self, result: Any) -> None:
        """Applies a completed initial-world response on the Qt UI thread."""

        repository = self._pending_new_game_repository
        setup = self._pending_new_game_setup

        if repository is None or setup is None:
            return

        try:
            if not str(getattr(result, "introductory_message", "") or "").strip():
                raise ValueError("Gemini did not return an opening message.")
            available_voice_ids = list(
                _narrator_voice_options(self.narration_player).values()
            )
            with repository.transaction():
                self.new_game_service.commit_generated_world(
                    repository, setup, result, available_voice_ids=available_voice_ids,
                )
                repository.set_setting("new_game.opening_ready", True)
        except Exception:
            LOGGER.exception("Failed to apply Gemini new-game synthesis.")
            self._finish_failed_new_game_generation(temporary_failure=False)
            return
        self._complete_new_game_generation(repository)

    @Slot(str)
    def _handle_new_game_generation_phase(self, phase: str) -> None:
        """Shows the active staged-generation phase in the disabled menu button."""

        labels = {
            "setup_compilation": "Preparing new game...",
            "world_skeleton": "Generating world map...",
            "entities_mechanics": "Generating entities and mechanics...",
            "inventory_review": "Checking starting inventory...",
            "opening_prose": "Writing opening scene...",
            "targeted_repairs": "Checking generated content...",
            "final_commit": "Finalizing new game...",
        }
        self.game_shell.menu_button.setText(labels.get(phase, "Generating new game..."))
        dialog = self._new_game_progress_dialog
        if isinstance(dialog, _NewGameGenerationProgressDialog):
            dialog.update_phase(phase)

    @Slot(str)
    def _handle_new_game_generation_configuration_error(self, message: str) -> None:
        """Keeps an unconfigured opening available for retry."""

        self._finish_failed_new_game_generation(temporary_failure=False, message=message)

    @Slot(str)
    def _handle_new_game_generation_request_failure(self, message: str) -> None:
        """Keeps the opening request and the provider's reason after failure."""

        self._finish_failed_new_game_generation(temporary_failure=True, message=message)

    @Slot()
    def _handle_new_game_generation_failure(self) -> None:
        """Keeps the opening request after an unexpected worker failure."""

        self._finish_failed_new_game_generation(temporary_failure=False)

    def _finish_failed_new_game_generation(self, *, temporary_failure: bool, message: str = "") -> None:
        """Retain the request for retry; never spend on images after failure."""

        repository = self._pending_new_game_repository
        setup = self._pending_new_game_setup

        if repository is None or setup is None:
            return

        self._pending_new_game_repository = None
        self._pending_new_game_setup = None
        self._release_new_game_progress()
        if self._repository_matches_active(repository):
            self.game_shell.story_screen.set_opening_retry_available(
                True, "The opening message could not be generated. Your setup and saved request "
                "are retained; no images have been generated. " +
                (message or "Retry when Gemini is available."),
            )
            self.game_shell.story_screen.retry_opening_button.setEnabled(self._new_game_thread is None)

    def _release_new_game_progress(self) -> None:
        """Release the modal and navigation lock after an attempt settles."""
        self.game_shell.menu_button.setEnabled(True)
        self.game_shell.menu_button.setText("Main Menu")
        dialog = self._new_game_progress_dialog
        self._new_game_progress_dialog = None
        if isinstance(dialog, _NewGameGenerationProgressDialog):
            dialog.finish()

    def _retry_new_game_opening(self) -> None:
        """Resume an unfinished opening from its save-local request."""
        repository = self.active_repository
        if repository is None or self._new_game_thread is not None:
            return
        self._show_new_game_progress_dialog()
        self.game_shell.menu_button.setEnabled(False)
        if repository.get_setting("new_game.opening_ready", False):
            self.game_shell.story_screen.set_opening_retry_available(False)
            self._complete_new_game_generation(repository)
        else:
            self._start_new_game_generation(repository, repository.get_setting("new_game.setup", {}))

    def _apply_new_game_fallback(
        self,
        repository: SaveRepository,
        setup: dict[str, Any],
        *,
        temporary_failure: bool = False,
    ) -> None:
        """Writes a local opening after Gemini could not initialize a new game."""

        new_game_service = getattr(
            self,
            "new_game_service",
            NewGameService(
                tts_enabled=getattr(self, "tts_enabled", True),
                audio_defaults=getattr(self, "app_settings", {}).get("audio", {}),
            ),
        )
        new_game_service.apply_fallback(
            repository,
            setup,
            temporary_failure=temporary_failure,
        )

    def _apply_new_game_generation_result(
        self,
        repository: SaveRepository,
        setup: dict[str, Any],
        result: Any,
    ) -> None:
        """Compatibility adapter for callers that still use the old method."""

        self.new_game_service.commit_generated_world(
            repository,
            setup,
            result,
            available_voice_ids=list(
                _narrator_voice_options(self.narration_player).values()
            ),
        )

    def _complete_new_game_generation(self, repository: SaveRepository) -> None:
        """Refreshes the active game and prepares its opening visual batch."""

        self._pending_new_game_repository = None
        self._pending_new_game_setup = None

        active_repository = self.active_repository
        is_active = self._repository_matches_active(repository)
        LOGGER.info(
            "Completing new-game generation: repository=%s, active_repository=%s, "
            "same_object=%s, same_db_path=%s, inventory_items=%s, skills=%s.",
            repository.db_path,
            active_repository.db_path if active_repository is not None else None,
            active_repository is repository,
            is_active,
            len(repository.list_inventory_items()),
            len(repository.list_skills()),
        )
        if not is_active:
            self.game_shell.menu_button.setEnabled(True)
            self.game_shell.menu_button.setText("Main Menu")
            dialog = self._new_game_progress_dialog
            self._new_game_progress_dialog = None
            if isinstance(dialog, _NewGameGenerationProgressDialog):
                dialog.finish()
            return

        if repository.get_setting("new_game.simple_setup", False) and not repository.get_setting("images.enabled", True):
            self._finish_initial_visual_generation(repository)
            return

        # Keep the opening hidden until every finalized initial visual request
        # has an explicit player-selected source. This prevents a new game
        # from starting paid image requests before the player chooses them.
        dialog = self._new_game_progress_dialog
        coordinator = self.game_shell.visual_asset_coordinator
        try:
            requests = coordinator.prepare_initial_batch(repository)
            setup = repository.get_setting("new_game.setup", {})
            requests = coordinator.restore_initial_template_images(
                repository, requests, setup.get("template_images", []),
            )
        except Exception:
            LOGGER.exception("Initial visual asset source selection could not start.")
            coordinator.finish_initial_batch(repository)
            self._finish_initial_visual_generation(repository)
            return

        try:
            checking = requests and coordinator.reuse_initial_images(
                repository, requests,
                on_complete=lambda: self._open_initial_image_choices(repository, requests),
            )
        except Exception:
            LOGGER.exception("Could not start initial image reuse. Showing image source choices.")
            checking = False
        if checking:
            if isinstance(dialog, _NewGameGenerationProgressDialog):
                dialog.stage_label.setText("Checking the shared image library...")
            return
        self._open_initial_image_choices(repository, requests)

    def _open_initial_image_choices(
        self, repository: SaveRepository, requests: list[VisualAssetRequest],
    ) -> None:
        coordinator = self.game_shell.visual_asset_coordinator
        if not self._repository_matches_active(repository):
            coordinator.finish_initial_batch(repository)
            return
        if not requests:
            coordinator.finish_initial_batch(repository)
            self._finish_initial_visual_generation(repository)
            return
        dialog = self._new_game_progress_dialog
        if isinstance(dialog, _NewGameGenerationProgressDialog):
            dialog.finish()
        self._show_new_game_image_source_dialog(repository, requests)

    def _retain_new_game_template_image(self, repository, request) -> None:
        """Retain a portable copy of a confirmed upload on its associated template."""
        coordinator = self.game_shell.visual_asset_coordinator
        template_name = repository.get_setting("new_game.template_name", "")
        if template_name and (repository.get_visual_asset_by_id(request.asset_id) or {}).get("status") == "ready":
            try:
                cached_path = AssetGenerationService.target_path(repository, request, coordinator.images_dir)
                image = capture_template_image(request, cached_path)
                saved = save_template_image(self.app_paths.new_game_templates_path, template_name, image)
            except Exception:
                LOGGER.exception("Could not retain uploaded template image.")
                saved = False
            if not saved:
                QMessageBox.warning(
                    self, "Template Image Not Saved",
                    "The image was added to this game, but could not be saved in the New Game Template.",
                )

    def _show_new_game_image_source_dialog(
        self,
        repository: SaveRepository,
        requests: list[VisualAssetRequest],
    ) -> None:
        """Shows per-subject image choices after the initial world is finalized."""

        coordinator = self.game_shell.visual_asset_coordinator
        generation_enabled = _bool_setting(
            repository.get_setting("images.enabled", True),
            True,
        )
        from ai_adventure.ui.image_file_dialog import image_picker_directory

        dialog = NewGameImageSourceDialog(
            requests,
            preview_path=lambda request: self.game_shell.story_screen.visual_asset_path(
                repository.get_visual_asset(request.subject_type, request.subject_key)
            ),
            image_directory=image_picker_directory(
                self.app_paths.images_dir, repository.db_path.parent,
            ),
            choose_file=lambda request, source_path: coordinator.upload_initial_image(
                repository, request, source_path,
            ),
            reset_upload=lambda request: coordinator.reset_initial_upload(repository, request),
            create_image=(
                lambda request: coordinator.create_initial_image(repository, request)
            )
            if generation_enabled
            else None,
            skip_image=lambda request: coordinator.skip_initial_image(
                repository,
                request,
            ),
            parent=self,
        )
        self._new_game_image_source_dialog = dialog
        coordinator.asset_status_changed.connect(dialog.set_asset_status)
        try:
            result = dialog.exec()
        finally:
            try:
                coordinator.asset_status_changed.disconnect(dialog.set_asset_status)
            except (RuntimeError, TypeError):
                pass
            self._new_game_image_source_dialog = None

        if result == QDialog.DialogCode.Accepted:
            for request in dialog.uploaded_requests():
                self._retain_new_game_template_image(repository, request)
            coordinator.finish_initial_batch(repository)
            self._finish_initial_visual_generation(repository)

    def _repository_matches_active(self, repository: SaveRepository) -> bool:
        """Matches saves by identity or canonical path across repository wrappers."""

        active_repository = self.active_repository
        if active_repository is repository:
            return True
        if active_repository is None:
            return False
        return Path(active_repository.db_path).resolve() == Path(repository.db_path).resolve()

    def _reveal_initial_story(self, repository: SaveRepository) -> bool:
        """Shows and narrates the committed opening after initial images settle."""

        if not self._repository_matches_active(repository):
            return False

        self.game_shell.story_screen.set_initial_generation_pending(False)
        return self.game_shell.story_screen.narrate_latest_story(
            reveal_progressively=True,
        )

    def _finish_initial_visual_generation(self, repository: SaveRepository) -> None:
        """Reveals the completed new game and releases its progress modal."""

        if not self._repository_matches_active(repository):
            return
        try:
            self._reveal_initial_story(repository)
            repository.set_setting("new_game.opening_pending", False)
            repository.set_setting("new_game.opening_ready", False)
            opening_request_path(repository.db_path).unlink(missing_ok=True)
            self.game_shell.story_screen.set_opening_retry_available(False)
        except Exception:
            LOGGER.exception("Could not reveal the opening after new-game generation.")
            self.game_shell.story_screen.set_opening_retry_available(
                True, "Your opening is saved. Retry to finish opening this game.",
            )
        finally:
            # Always release the modal and menu lock, even if a screen refresh
            # or a narration/voice integration fails during finalization.
            self.game_shell.menu_button.setEnabled(True)
            self.game_shell.menu_button.setText("Main Menu")
            dialog = self._new_game_progress_dialog
            self._new_game_progress_dialog = None
            if isinstance(dialog, _NewGameGenerationProgressDialog):
                dialog.finish()

        try:
            # The initial coordinator already reconciled every request. Avoid
            # a second scan here, which could repeat a malformed-request error
            # after the user-visible generation has otherwise completed.
            self.game_shell.refresh_screens(scan_visual_assets=False)
        except Exception:
            LOGGER.exception("Could not refresh screens after new-game generation.")

    @Slot(object)
    def _handle_initial_visuals_ready(self, repository: SaveRepository) -> None:
        """Reveals the opening after the initial visual batch settles."""

        if (self._repository_matches_active(repository)
                and self._new_game_image_source_dialog is None
                and repository.get_setting("new_game.opening_ready", False)):
            LOGGER.info(
                "Initial visual asset batch finished; revealing opening for %s.",
                repository.db_path,
            )
            self._finish_initial_visual_generation(repository)

    @Slot()
    def _clear_new_game_worker(
        self,
        thread: QThread | None = None,
        worker: QObject | None = None,
    ) -> None:
        """Drops references after the new-game request thread exits."""

        if thread is None or self._new_game_thread is thread:
            self._new_game_thread = None

        if worker is None or self._new_game_worker is worker:
            self._new_game_worker = None
        self.game_shell.story_screen.retry_opening_button.setEnabled(True)

    def _normalize_new_game_setup_for_runtime(self, setup: dict[str, Any]) -> dict[str, Any]:
        """Normalizes setup and disables narrator settings when TTS is unavailable."""

        new_game_service = getattr(
            self,
            "new_game_service",
            NewGameService(
                tts_enabled=getattr(self, "tts_enabled", True),
                audio_defaults=getattr(self, "app_settings", {}).get("audio", {}),
            ),
        )
        return new_game_service.normalize_setup(setup)

    def _apply_fallback_currency_if_needed(
        self,
        repository: SaveRepository,
        setup: dict[str, Any],
    ) -> None:
        """Stores a neutral currency when AI generation cannot run."""

        new_game_service = getattr(
            self,
            "new_game_service",
            NewGameService(
                tts_enabled=getattr(self, "tts_enabled", True),
                audio_defaults=getattr(self, "app_settings", {}).get("audio", {}),
            ),
        )
        new_game_service.apply_fallback_currency(repository, setup)

    def load_game_from_path(self, db_path: Path) -> None:
        """
        Loads an existing save.

        Args:
            db_path: Path to the save database.
        """

        resolved_path = Path(db_path).expanduser().resolve()
        LOGGER.info(
            "Load Game requested: path=%s, exists=%s, is_file=%s, current_page=%s, "
            "stack_index=%s.",
            resolved_path,
            resolved_path.exists(),
            resolved_path.is_file(),
            type(self.stack.currentWidget()).__name__
            if self.stack.currentWidget() is not None
            else None,
            self.stack.currentIndex(),
        )

        if not resolved_path.exists():
            LOGGER.error("Attempted to load missing save database: %s", db_path)
            QMessageBox.warning(self, "Load Failed", "That save file no longer exists.")
            self.main_menu.refresh_saves()
            return

        try:
            save_service = getattr(
                self,
                "save_game_service",
                SaveGameService(self.app_paths.saves_dir),
            )
            LOGGER.info(
                "Opening save repository through %s: %s.",
                type(save_service).__name__,
                resolved_path,
            )
            repository = save_service.load(resolved_path)
            LOGGER.info(
                "Save repository loaded: db_path=%s, inventory_items=%s, skills=%s.",
                repository.db_path,
                len(repository.list_inventory_items()),
                len(repository.list_skills()),
            )
        except Exception:
            LOGGER.exception("Failed to load save from %s.", resolved_path)
            QMessageBox.critical(self, "Load Failed", "Could not load that save.")
            return

        LOGGER.info("Passing loaded repository to open_repository: %s.", repository.db_path)
        self.open_repository(repository)
        LOGGER.info(
            "Load Game completed: active_repository=%s, current_page=%s, stack_index=%s, "
            "game_shell_visible=%s.",
            self.active_repository is repository,
            type(self.stack.currentWidget()).__name__
            if self.stack.currentWidget() is not None
            else None,
            self.stack.currentIndex(),
            self.game_shell.isVisible(),
        )

    def open_repository(
        self,
        repository: SaveRepository,
        *,
        new_game: bool = False,
    ) -> None:
        """
        Opens a repository in the game shell.

        Args:
            repository: Loaded save repository.
        """

        LOGGER.info(
            "Opening repository: db_path=%s, new_game=%s, previous_page=%s, "
            "previous_stack_index=%s.",
            repository.db_path,
            new_game,
            type(self.stack.currentWidget()).__name__
            if self.stack.currentWidget() is not None
            else None,
            self.stack.currentIndex(),
        )
        self._menu_music_watchdog.stop()
        self.active_repository = repository
        opening_pending = bool(repository.get_setting("new_game.opening_pending", False))
        defer_opening = opening_pending or (new_game and self.ai_enabled)
        self.game_shell.set_repository(
            repository,
            initially_hide_empty_tabs=new_game,
            defer_music_playback=defer_opening,
            defer_visual_scan=defer_opening,
        )
        self.game_shell.story_screen.set_initial_generation_pending(
            defer_opening
        )
        self.game_shell.story_screen.set_opening_retry_available(
            opening_pending, "This game's opening is unfinished. Retry using the saved opening request.",
        )
        self._apply_active_theme()
        self.stack.setCurrentWidget(self.game_shell)

        # Keep the load/new-game boundary explicit.  Audio preferences are
        # applied while binding the repository, so a successful music change
        # must never be mistaken for the page transition itself.
        if self.stack.currentWidget() is not self.game_shell:
            LOGGER.error(
                "Repository opened but the game shell was not selected; forcing "
                "the loaded-save page."
            )
            self.stack.setCurrentWidget(self.game_shell)

        LOGGER.info(
            "Bound save data to game shell: inventory_items=%s, skills=%s.",
            len(repository.list_inventory_items()),
            len(repository.list_skills()),
        )
        # A new-game commit or another queued repository notification can finish
        # between the initial screen binding and the first paint. Refresh once
        # on the next event-loop turn so data written at that boundary is visible
        # without requiring the player to change tabs.
        QTimer.singleShot(
            0,
            self,
            lambda repository=repository: self._refresh_open_repository(repository),
        )

        title = repository.get_meta("title", default="AI Adventure")
        self.setWindowTitle(f"{self.application_name} - {title}")

        LOGGER.info(
            "Opened save: %s; current_page=%s, stack_index=%s, shell_visible=%s.",
            repository.db_path,
            type(self.stack.currentWidget()).__name__
            if self.stack.currentWidget() is not None
            else None,
            self.stack.currentIndex(),
            self.game_shell.isVisible(),
        )

    def _refresh_open_repository(self, repository: SaveRepository) -> None:
        """Refreshes a still-active repository after its initial UI bind."""

        if (
            self.active_repository is repository
            and self.stack.currentWidget() is self.game_shell
        ):
            LOGGER.info(
                "Running post-bind repository refresh: db_path=%s, inventory_items=%s, "
                "skills=%s.",
                repository.db_path,
                len(repository.list_inventory_items()),
                len(repository.list_skills()),
            )
            self.game_shell.refresh_screens(scan_visual_assets=False)

    def return_to_menu(self) -> None:
        """Returns to the Main Menu."""

        self.active_repository = None
        self.game_shell.set_repository(None)
        self._apply_app_settings(self.app_settings, persist=False)
        self.main_menu.refresh_saves()
        self.stack.setCurrentWidget(self.main_menu)
        self.setWindowTitle(self.application_name)

    def _apply_active_theme(self) -> None:
        """Applies the theme saved for the currently loaded adventure."""

        if self.active_repository is None:
            self._apply_app_settings(self.app_settings, persist=False)
            return

        self.menu_theme = _normalize_theme_name(
            self.active_repository.get_setting("theme", "Light")
        )
        self.app_settings = normalize_app_settings(
            {
                **self.app_settings,
                "theme": self.menu_theme,
            },
            fallback_theme=self.menu_theme,
            tts_enabled=self.tts_enabled,
        )
        save_app_settings(self.app_paths.app_settings_path, self.app_settings)
        apply_application_theme(self.menu_theme, self.app_settings["appearance"])

    def _apply_app_settings(self, settings: dict[str, Any], *, persist: bool) -> None:
        """Applies app-level settings used when no save is active."""

        self.app_settings = normalize_app_settings(
            settings,
            fallback_theme=self.menu_theme,
            tts_enabled=self.tts_enabled,
        )
        self.menu_theme = _normalize_theme_name(self.app_settings["theme"])

        if persist:
            save_app_settings(self.app_paths.app_settings_path, self.app_settings)

        apply_application_theme(self.menu_theme, self.app_settings["appearance"])
        self._apply_menu_audio_settings()

    def _persist_app_tts_settings(self, audio_settings: dict[str, Any]) -> None:
        """Persists app-level TTS defaults from the New Game wizard."""

        self._apply_app_settings(
            {
                **self.app_settings,
                "audio": {
                    **self.app_settings["audio"],
                    **audio_settings,
                },
            },
            persist=True,
        )

    def _apply_menu_audio_settings(self) -> None:
        """Applies app-level audio settings while the Main Menu is active."""

        audio = self.app_settings["audio"]

        if self.sound_manager is not None:
            self.sound_manager.set_music_volume(audio["music_volume"])
            self.sound_manager.set_music_enabled(audio["music_enabled"])
            self.sound_manager.set_sound_effects_volume(audio["sound_effects_volume"])
            self.sound_manager.set_sound_effects_enabled(audio["sound_effects_enabled"])
            if hasattr(self.sound_manager, "set_background_ambience_volume"):
                self.sound_manager.set_background_ambience_volume(
                    audio["background_ambience_volume"]
                )
            if hasattr(self.sound_manager, "set_background_ambience_enabled"):
                self.sound_manager.set_background_ambience_enabled(
                    audio["background_ambience_enabled"]
                )

            if not audio["music_enabled"]:
                self._menu_music_watchdog.stop()
                self.sound_manager.stop_music(clear_current=False)
            else:
                available_music = getattr(
                    self.sound_manager, "get_valid_track_names", lambda: []
                )()
                if any(
                    str(track).casefold() == "main_menu.mp3"
                    for track in available_music
                ):
                    self.sound_manager.play_music("Main_Menu.mp3")
                    self._menu_music_watchdog.start()
                else:
                    self._menu_music_watchdog.stop()
            # Background ambience belongs to the active save's scene. It must not
            # continue looping while the app is showing the save-independent menu.
            if hasattr(self.sound_manager, "stop_background_ambience"):
                self.sound_manager.stop_background_ambience(clear_current=False)

        if self.narration_player is not None:
            self.narration_player.set_volume(audio["tts_volume"])
            if hasattr(self.narration_player, "set_speed"):
                self.narration_player.set_speed(audio["tts_speed"])
            if hasattr(self.narration_player, "set_voice"):
                self.narration_player.set_voice(active_voice_spec_from_audio(audio))
            self.narration_player.set_enabled(audio["narrator_enabled"] or audio["player_enabled"])
            if hasattr(self.narration_player, "set_speaker_preferences"):
                self.narration_player.set_speaker_preferences(audio)

    def _ensure_main_menu_music(self) -> None:
        """Restarts the menu soundtrack if playback ends while the menu is active."""
        if (
            self.stack.currentWidget() is not self.main_menu
            or QApplication.activeModalWidget() is not None
            or self.active_repository is not None
            or not self.app_settings["audio"]["music_enabled"]
            or self.sound_manager is None
        ):
            return
        is_music_playing = getattr(self.sound_manager, "is_music_playing", None)
        if callable(is_music_playing) and not is_music_playing():
            LOGGER.info("Main Menu soundtrack stopped; restarting Main_Menu.mp3.")
            self.sound_manager.play_music("Main_Menu.mp3")

    def _play_narrator_sample(
        self,
        voice: str,
        volume: int,
        speed: int = DEFAULT_TTS_SPEED_PERCENT,
        *, text: str | None = None, tts_engine: str | None = None,
    ) -> bool:
        """Plays a narrator voice sample."""

        if self.narration_player is None or not hasattr(self.narration_player, "play_sample"):
            return False

        return bool(
            self.narration_player.play_sample(
                voice=normalize_narrator_voice_spec(voice),
                volume=volume,
                speed=speed,
                text=text,
                **({"tts_engine": tts_engine} if tts_engine is not None else {}),
            )
        )

    def _latest_saved_theme(self) -> str:
        """Reads the most recent save's theme for the Main Menu."""

        save_service = getattr(
            self,
            "save_game_service",
            SaveGameService(self.app_paths.saves_dir),
        )
        return _normalize_theme_name(save_service.latest_theme())
