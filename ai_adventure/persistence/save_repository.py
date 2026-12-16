from __future__ import annotations

from ai_adventure.skills.attributes import skill_attribute
from ai_adventure.bundled_images import (
    adventure_genre_label, adventure_image_genre, matching_bundled_image, valid_default_image,
)
from ai_adventure.audio.tts_settings import DEFAULT_TTS_VOLUME_PERCENT

import json
import logging
import re
import shutil
import sqlite3
import uuid
from collections.abc import Iterable, Iterator
from contextlib import contextmanager, closing
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from threading import local
from typing import Any

from ai_adventure.alchemy.ingredients import (
    normalize_crafting_item_rarity,
    normalize_crafting_item_notes,
    normalize_recipe_ingredients,
)
from ai_adventure.crafting import (
    DEFAULT_CRAFTING_SKILL,
    active_stage_timing,
    allocate_recipe_ingredients,
    crafting_progress_summary,
    evaluate_recipe_craftability,
    normalize_recipe_plan,
    recipe_estimated_time,
    recipe_progress,
)
from ai_adventure.ai.modes import (
    default_ai_mode_settings,
    normalize_ai_mode_preferences,
)
from ai_adventure.ai.model_catalog import (
    DEFAULT_IMAGE_MODEL,
    normalize_image_preferences,
)
from ai_adventure.ai.image_styles import DEFAULT_IMAGE_STYLE, normalize_image_style
from ai_adventure.calendar_system import (
    DEFAULT_CALENDAR_SETTINGS,
    DEFAULT_START_ELAPSED_MINUTES,
    MINUTES_PER_DAY,
    build_calendar_snapshot,
    normalize_calendar_settings,
    resolve_starting_calendar_minute,
)
from ai_adventure.audio.tts_settings import normalize_tts_audio_fields
from ai_adventure.audio.voices import DEFAULT_NARRATOR_VOICE
from ai_adventure.character_identity import normalize_character_measurements
from ai_adventure.items import normalize_equipment, normalize_item_metadata
from ai_adventure.currency import (
    DEFAULT_CURRENCY_DENOMINATIONS,
    normalize_currency_denominations,
)
from ai_adventure.item_categories import normalize_inventory_category
from ai_adventure.inventory_storage import CARRIED_LOCATIONS, is_directly_carried, inventory_access, move_destinations, move_error, inventory_load, capacity_error, pounds, batch_move_destinations, plan_batch_move, move_quantity_options
from ai_adventure.inventory_storage import SPLIT_STACK_SUFFIX, inventory_item_base_name
from ai_adventure.persistence.inventory_containers import synchronize_container_records
from ai_adventure.new_game_setup import normalize_new_game_setup
from ai_adventure.survival import CRAFTING_WAIT_NEEDS_PER_HOUR, CRAFTING_WORK_NEEDS_PER_HOUR, SURVIVAL_METERS
from ai_adventure.persistence.survival import SurvivalRepository
from ai_adventure.persistence.timed_events import TimedEventsRepository
from ai_adventure.narration_preferences import (
    DEFAULT_NARRATION_STYLE,
    DEFAULT_NARRATION_TENSE,
)
from ai_adventure.locations import (
    DEFAULT_MOVE_SPEED_MPH,
    DEFAULT_TRAVEL_MODE,
    DEFAULT_TRAVEL_SPEED_MULTIPLIER,
    KnownLocation,
    clean_player_location_name,
    ensure_location_ids,
    normalize_known_location,
    normalize_known_locations,
)
from ai_adventure.notes import normalize_note_entries
from ai_adventure.magic import (
    magic_resource_specs,
    normalize_magic_advancement_category,
    normalize_magic_advancement_significance,
    normalize_magic_setup,
)
from ai_adventure.skills.rules import MAX_SKILL_LEVEL, XP_THRESHOLDS_BY_LEVEL, bonus_for_level, clamp_skill_level, level_for_xp
from ai_adventure.text_sanitization import sanitize_english_text


from ai_adventure.persistence.player_stats import PlayerStatsRepository
from ai_adventure.stats import RULES_VERSION, ATTRIBUTES

LOGGER = logging.getLogger(__name__)
GM_SECRET_STATUSES = frozenset({"active", "revealed", "retired"})
_LEGACY_HISTORY_GAME_TIME = re.compile(r"Day ([1-9][0-9]*), ([^,\r\n]+)")


@dataclass(frozen=True)
class SaveSummary:
    """
    Lightweight save-game summary shown on the Main Menu.

    Args:
        title: Player-facing save title.
        db_path: Path to the save's SQLite database.
        last_modified: Last modified timestamp.
    """

    title: str
    db_path: Path
    last_modified: datetime


class DuplicateSaveTitleError(ValueError):
    """Raised when a new save title already exists."""


class SaveFileOperationError(ValueError):
    """Raised when a save file operation cannot be performed safely."""


class SaveRepository(PlayerStatsRepository, SurvivalRepository, TimedEventsRepository):
    """
    SQLite-backed repository for one adventure save.

    The repository is the only layer allowed to directly read/write save data.
    The UI should call repository methods instead of touching files directly.
    """

    DATABASE_NAME = "adventure.db"

    def __init__(self, db_path: Path) -> None:
        """
        Args:
            db_path: Path to this save's SQLite database.
        """

        if db_path.exists() and db_path.stat().st_size:
            with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
                try:
                    version = connection.execute("SELECT value FROM meta WHERE key = 'rules_version'").fetchone()
                except sqlite3.Error:
                    version = None
                if version is None or version[0] != RULES_VERSION:
                    raise SaveFileOperationError("This save uses older rules. Create a new game for Stats; the original save has not been changed.")
        self.db_path = db_path
        self._active_message_id: str | None = None
        self._transaction_state = local()
        # Spectator saves already contain the current schema and must not run
        # gameplay normalization or equipment writes when reopened.
        if db_path.exists() and db_path.stat().st_size and self.get_setting("survival.fate", "alive") == "accepted":
            with self._connect() as connection:
                self._history_has_game_time = any(
                    row[1] == "game_time"
                    for row in connection.execute("PRAGMA table_info(history_entries)")
                )
            return
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize_schema()
        self.set_meta("rules_version", RULES_VERSION)
        with self.transaction():
            self._sync_player_equipment()

    @classmethod
    def create_new_save(
        cls,
        saves_dir: Path,
        title: str,
        setup: dict[str, Any] | None = None,
        *, defer_starting_inventory: bool = False,
    ) -> "SaveRepository":
        """
        Creates a new save directory and SQLite database.

        Args:
            saves_dir: Directory where save folders are stored.
            title: Player-facing adventure title.

        Returns:
            Repository for the newly created save.
        """

        clean_title = title.strip() or "New Adventure"
        cls._raise_for_duplicate_save_title(saves_dir, clean_title)

        safe_title = _slugify(clean_title)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        save_dir = _unique_save_dir(saves_dir, safe_title, timestamp)
        db_path = save_dir / cls.DATABASE_NAME

        repository = cls(db_path)
        repository.set_meta("title", clean_title)
        repository.set_setting("player.id", f"player_{uuid.uuid4().hex}")

        if setup is not None:
            repository.apply_new_game_setup(setup, defer_starting_inventory=defer_starting_inventory)
            LOGGER.info("Created new configured save at %s.", db_path)
            return repository

        repository.set_setting("player_name", "Player Name")
        repository.set_setting("player.name_pronunciation", "")
        repository.set_setting("player.pronouns", "They/Them")
        repository.initialize_player_stats({a: 10 for a in ATTRIBUTES})
        repository.set_setting("player.appearance", "")
        repository.set_setting("player.backstory", "")
        repository.set_setting("player.notes", "")
        repository.set_setting("ai.additional_context", "")
        repository.set_setting("ai.narration_tense", DEFAULT_NARRATION_TENSE)
        repository.set_setting("ai.narration_style", DEFAULT_NARRATION_STYLE)
        repository._set_default_ai_mode_settings()
        repository.set_setting("images.enabled", True)
        repository.set_setting("images.model", DEFAULT_IMAGE_MODEL)
        repository.set_setting("images.style", DEFAULT_IMAGE_STYLE)
        repository.set_setting("audio.music_enabled", True)
        repository.set_setting("audio.sound_effects_enabled", True)
        repository.set_setting("audio.background_ambience_enabled", True)
        repository.set_setting("audio.narrator_enabled", True)
        repository.set_setting("audio.music_volume", 25)
        repository.set_setting("audio.sound_effects_volume", 35)
        repository.set_setting("audio.background_ambience_volume", 15)
        for key, value in normalize_tts_audio_fields({}).items():
            repository.set_setting(f"audio.{key}", value)
        repository.set_setting("tts.pronunciation_map", {})
        repository.set_setting("audio.current_music", "")
        repository.set_setting("audio.current_background_ambience", "")
        repository.set_note_entries([])
        repository.set_notes_share_with_ai(False)
        repository.set_currency_denominations(DEFAULT_CURRENCY_DENOMINATIONS)
        repository.set_calendar_settings(DEFAULT_CALENDAR_SETTINGS)
        repository.set_current_calendar_minute(DEFAULT_START_ELAPSED_MINUTES)
        calendar_snapshot = build_calendar_snapshot(
            DEFAULT_START_ELAPSED_MINUTES,
            DEFAULT_CALENDAR_SETTINGS,
        )
        repository.set_state_value("location", "Tavern")
        repository.set_state_value("time", calendar_snapshot["display_label"])
        repository.set_state_value("weather", "Clear")
        repository.set_state_value("condition", "Healthy")
        repository.add_inventory_item(
            "Healing Draught",
            "Potion",
            1,
            "A mild red draught meant to steady minor wounds and fatigue.",
            metadata={"weight_lb": 0.5},
        )
        repository.add_inventory_item(
            "Iron Dagger",
            "Weapon",
            1,
            "A plain iron dagger with a worn leather grip.",
            metadata={"weight_lb": 1},
        )
        repository.add_inventory_item(
            "Lantern",
            "Tool",
            1,
            "A brass lantern with a shuttered flame chamber.",
            metadata={"weight_lb": 2},
        )
        repository.add_inventory_item(
            "Trail Ration",
            "Food",
            3,
            "Dried bread, hard cheese, and smoked fruit wrapped for travel.",
            metadata={"weight_lb": 1},
        )
        repository.add_inventory_item(
            "Waterskin",
            "Tool",
            1,
            "A sealed waterskin suitable for a day's travel.",
            metadata={"weight_lb": 2},
        )
        repository.upsert_skill(
            "Crafting",
            "Identifying useful materials, preparing components, repairing items, and making simple preparations.",
            1,
        )
        repository.upsert_skill(
            "Athletics",
            "Climbing, lifting, jumping, and other physical effort.",
            1,
        )
        repository.upsert_skill(
            "Awareness",
            "Noticing danger, details, tracks, and hidden movement.",
            1,
        )
        repository.upsert_skill(
            "Melee",
            "Using hand weapons in close combat.",
            1,
        )
        repository.upsert_skill(
            "Persuasion",
            "Influencing others through charm, reason, or presence.",
            1,
        )
        repository.append_history("system", "New adventure created.")

        LOGGER.info("Created new save at %s.", db_path)

        return repository

    def apply_new_game_setup(self, setup: dict[str, Any], *, defer_starting_inventory: bool = False) -> None:
        """
        Applies player-authored new-game wizard setup to a fresh save.

        Args:
            setup: Raw setup dictionary from the New Game Wizard.
        """

        clean_setup = normalize_new_game_setup(setup)
        character = clean_setup["character"]
        title = clean_setup["title"]
        start_location = clean_setup["start_location"]
        calendar_settings = clean_setup["calendar"]
        audio_settings = clean_setup["audio"]
        narration_preferences = clean_setup["narration"]
        image_preferences = normalize_image_preferences(clean_setup["images"])
        self.set_meta("title", title)
        self.set_setting("player_name", character["name"])
        self.set_setting("player.name_pronunciation", character["name_pronunciation"])
        self.set_setting("player.pronouns", character["pronouns"])
        self.set_setting("player.species", character["species"])
        self.set_setting("player.age", character["age"])
        self.set_player_measurements(character)
        self.initialize_player_stats(character["attributes"], clean_setup["starting_player_level"])
        self.set_setting("player.appearance", character["appearance"])
        self.set_setting("player.backstory", character["backstory"])
        self.set_setting("player.notes", character["notes"])
        self.set_setting("ai.additional_context", clean_setup["ai_additional_context"])
        self.set_setting("ai.narration_tense", narration_preferences["tense"])
        self.set_setting("ai.narration_style", narration_preferences["style"])
        self._set_ai_mode_settings(clean_setup["ai_settings"])
        self.set_setting("images.enabled", image_preferences["enabled"])
        self.set_setting("images.model", image_preferences["model"])
        self.set_setting("images.style", image_preferences["style"])
        self.set_setting("audio.music_enabled", bool(audio_settings["music_enabled"]))
        self.set_setting(
            "audio.sound_effects_enabled",
            bool(audio_settings["sound_effects_enabled"]),
        )
        self.set_setting(
            "audio.background_ambience_enabled",
            bool(audio_settings["background_ambience_enabled"]),
        )
        self.set_setting("audio.narrator_enabled", bool(audio_settings["narrator_enabled"]))
        self.set_setting("audio.music_volume", int(audio_settings["music_volume"]))
        self.set_setting(
            "audio.sound_effects_volume",
            int(audio_settings["sound_effects_volume"]),
        )
        self.set_setting(
            "audio.background_ambience_volume",
            int(audio_settings["background_ambience_volume"]),
        )
        for key, value in normalize_tts_audio_fields(audio_settings).items():
            self.set_setting(f"audio.{key}", value)
        self.set_setting("tts.pronunciation_map", clean_setup["pronunciation_map"])
        self.set_setting("audio.current_music", "")
        self.set_setting("audio.current_background_ambience", "")
        self.set_setting("new_game.setup", clean_setup)
        self.set_setting("world.setup_context", clean_setup["world_context"])
        self.set_setting("world.species", clean_setup["world_species"])
        self.set_setting("world.genre", clean_setup["specified_genre"])
        self.set_setting("world.game_style", clean_setup["game_style"])
        self.set_setting("fighting.focus", clean_setup["fighting"]["focus"])
        self.set_setting("survival.enabled", clean_setup["survival"]["enabled"])
        if clean_setup["survival"]["enabled"]:
            for meter in SURVIVAL_METERS:
                self.set_state_value(f"player.{meter}", "100")
        self.set_setting("currency.description", clean_setup["currency_description"])
        self.set_note_entries([])
        self.set_notes_share_with_ai(False)
        self.set_currency_denominations(clean_setup["currency_denominations"])
        starting_wealth = clean_setup["starting_wealth"]
        self.set_state_value(
            "currency.balance",
            str(
                int(starting_wealth["balance_base_units"])
                if starting_wealth["mode"] == "advanced"
                else 0
            ),
        )
        self.set_calendar_settings(calendar_settings)
        starting_minute = resolve_starting_calendar_minute(
            clean_setup.get("starting_calendar", {}),
            calendar_settings,
            default_current_minute=DEFAULT_START_ELAPSED_MINUTES,
        )
        self.set_current_calendar_minute(starting_minute)
        self.set_state_value("location", start_location)
        self.set_state_value(
            "time",
            build_calendar_snapshot(starting_minute, calendar_settings)["display_label"],
        )
        self.set_state_value("weather", clean_setup["starting_weather"] or "Clear")
        self.set_state_value("condition", "Healthy")

        # Validate the complete starting load together: a bag can appear after
        # its contents in the authored list without creating a temporary overload.
        starter_items = [item for item in clean_setup["starter_items"]
                         if not item.get("requires_ai_invention") and str(item.get("name", "")).strip()]
        if starter_items and not defer_starting_inventory:
            self.replace_inventory_items(starter_items)

        for skill in clean_setup["skills"]:
            if str(skill.get("name", "")).strip():
                self.upsert_skill(
                    skill["name"],
                    skill["description"],
                    int(skill["level"]),
                    attribute=skill.get("attribute"),
                )

        self.set_magic_configuration(clean_setup["magic"])
        self.learn_starting_spells(
            clean_setup["magic"]["starting_spells"],
            source="New Game Wizard",
        )

        self.append_history("system", "New adventure created from wizard setup.")

    @classmethod
    def list_saves(cls, saves_dir: Path) -> list[SaveSummary]:
        """
        Lists available saves.

        Args:
            saves_dir: Directory where save folders are stored.

        Returns:
            Save summaries sorted by most recently modified first.
        """

        if not saves_dir.exists():
            LOGGER.warning("Saves directory does not exist: %s", saves_dir)
            return []

        summaries: list[SaveSummary] = []

        for db_path in saves_dir.glob(f"*/{cls.DATABASE_NAME}"):
            try:
                modified = datetime.fromtimestamp(db_path.stat().st_mtime)
                title = cls._read_save_title(db_path, default=db_path.parent.name)
                summaries.append(
                    SaveSummary(
                        title=title,
                        db_path=db_path,
                        last_modified=modified,
                    )
                )
            except Exception:
                LOGGER.exception("Failed to read save summary from %s.", db_path)

        summaries.sort(key=lambda summary: summary.last_modified, reverse=True)
        return summaries

    @staticmethod
    def _read_save_title(db_path: Path, *, default: str) -> str:
        """Reads a save title without initializing or modifying the database."""

        read_only_uri = f"{db_path.resolve().as_uri()}?mode=ro"
        connection = sqlite3.connect(read_only_uri, uri=True)
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            row = connection.execute(
                "SELECT value FROM meta WHERE key = ?",
                ("title",),
            ).fetchone()
        finally:
            connection.close()

        if row is None or not str(row[0]).strip():
            return default
        return str(row[0])

    @staticmethod
    def read_save_setting(db_path: Path, key: str, default: Any = None) -> Any:
        """Reads one setting without initializing or modifying the database."""

        if not key.strip():
            return default

        read_only_uri = f"{db_path.resolve().as_uri()}?mode=ro"
        connection = sqlite3.connect(read_only_uri, uri=True)
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            row = connection.execute(
                "SELECT value_json FROM settings WHERE key = ?",
                (key,),
            ).fetchone()
        finally:
            connection.close()

        if row is None:
            return default

        try:
            return json.loads(str(row[0]))
        except (TypeError, ValueError):
            return default

    @classmethod
    def save_title_exists(cls, saves_dir: Path, title: str) -> bool:
        """Returns True when a save already uses this player-facing title."""

        return cls._save_title_exists(saves_dir, title)

    @classmethod
    def rename_save(cls, saves_dir: Path, db_path: Path, new_title: str) -> Path:
        """Renames an existing save's title and containing directory."""

        save_dir = cls._save_dir_for_db_path(saves_dir, db_path)
        clean_title = new_title.strip() or "New Adventure"
        resolved_db_path = save_dir / cls.DATABASE_NAME

        if cls._save_title_exists(
            saves_dir,
            clean_title,
            exclude_db_path=resolved_db_path,
        ):
            raise DuplicateSaveTitleError(
                f"A save named '{clean_title}' already exists."
            )

        target_save_dir = _unique_save_dir(
            saves_dir,
            _slugify(clean_title),
            datetime.now().strftime("%Y%m%d_%H%M%S_%f"),
        )
        if target_save_dir.resolve() != save_dir.resolve():
            save_dir.rename(target_save_dir)

        renamed_db_path = target_save_dir / cls.DATABASE_NAME
        repository = cls(renamed_db_path)
        repository.set_meta("title", clean_title)
        return renamed_db_path

    @classmethod
    def delete_save(cls, saves_dir: Path, db_path: Path) -> None:
        """Deletes one save directory after validating it belongs to saves_dir."""

        save_dir = cls._save_dir_for_db_path(saves_dir, db_path)
        shutil.rmtree(save_dir)

    @classmethod
    def _save_title_exists(
        cls,
        saves_dir: Path,
        title: str,
        *,
        exclude_db_path: Path | None = None,
    ) -> bool:
        """Returns True when another save already uses this title."""

        clean_title = _normalize_save_title(title)

        if not clean_title:
            clean_title = _normalize_save_title("New Adventure")

        resolved_excluded = exclude_db_path.resolve() if exclude_db_path is not None else None

        return any(
            _normalize_save_title(summary.title) == clean_title
            and (
                resolved_excluded is None
                or summary.db_path.resolve() != resolved_excluded
            )
            for summary in cls.list_saves(saves_dir)
        )

    @classmethod
    def _save_dir_for_db_path(cls, saves_dir: Path, db_path: Path) -> Path:
        """Returns the validated save directory for db_path."""

        resolved_saves_dir = saves_dir.resolve()
        resolved_db_path = db_path.resolve()

        if resolved_db_path.name != cls.DATABASE_NAME:
            raise SaveFileOperationError("Selected path is not an adventure save database.")

        save_dir = resolved_db_path.parent

        if save_dir.parent != resolved_saves_dir:
            raise SaveFileOperationError("Selected save is not inside the configured saves directory.")

        if not resolved_db_path.exists():
            raise SaveFileOperationError("Selected save no longer exists.")

        return save_dir

    @classmethod
    def _raise_for_duplicate_save_title(cls, saves_dir: Path, title: str) -> None:
        """Rejects duplicate player-facing save titles."""

        clean_title = title.strip() or "New Adventure"

        if cls.save_title_exists(saves_dir, clean_title):
            raise DuplicateSaveTitleError(
                f"A save named '{clean_title}' already exists."
            )

    def set_meta(self, key: str, value: str) -> None:
        """
        Stores metadata for this save.

        Args:
            key: Metadata key.
            value: Metadata value.
        """

        if not key.strip():
            LOGGER.error("Attempted to write blank metadata key.")
            return

        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO meta (key, value)
                VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, value),
            )

    def get_meta(self, key: str, default: str = "") -> str:
        """
        Reads metadata from this save.

        Args:
            key: Metadata key.
            default: Fallback value if the key does not exist.

        Returns:
            Stored metadata value or default.
        """

        if not key.strip():
            LOGGER.error("Attempted to read blank metadata key.")
            return default

        with self._connect() as connection:
            row = connection.execute(
                "SELECT value FROM meta WHERE key = ?",
                (key,),
            ).fetchone()

        if row is None:
            return default

        return str(row["value"])

    def set_state_value(self, key: str, value: str) -> None:
        """
        Stores a simple game-state value.

        Args:
            key: State key.
            value: State value.
        """

        if not key.strip():
            LOGGER.error("Attempted to write blank state key.")
            return

        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO game_state (key, value)
                VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, value),
            )

    def get_state_snapshot(self) -> dict[str, str]:
        """
        Reads the current state snapshot.

        Returns:
            Dictionary of game-state key/value pairs.
        """

        with self._connect() as connection:
            rows = connection.execute(
                "SELECT key, value FROM game_state ORDER BY key"
            ).fetchall()

        return {str(row["key"]): str(row["value"]) for row in rows}

    def get_state_value(self, key: str, default: str = "") -> str:
        """
        Reads one simple game-state value.

        Args:
            key: State key.
            default: Fallback when key does not exist.

        Returns:
            Stored state value or default.
        """

        if not key.strip():
            LOGGER.error("Attempted to read blank state key.")
            return default

        with self._connect() as connection:
            row = connection.execute(
                "SELECT value FROM game_state WHERE key = ?",
                (key,),
            ).fetchone()

        if row is None:
            return default

        return str(row["value"])

    def add_inventory_item(
        self,
        name: str,
        category: str,
        quantity: int,
        description: str,
        value_base_units: int = 0,
        metadata: Any | None = None,
    ) -> None:
        """
        Adds an inventory item.

        Args:
            name: Item name.
            category: Item category.
            quantity: Quantity to add.
            description: Short item description.
            value_base_units: Item value in baseline currency units.
            metadata: Optional structured equipment/combat metadata.
        """

        clean_name = name.strip()

        if not clean_name:
            LOGGER.error("Attempted to add inventory item with blank name.")
            return

        category = normalize_inventory_category(
            category,
            name=clean_name,
            description=description,
            item_type=(metadata or {}).get("item_type", "")
            if isinstance(metadata, dict)
            else "",
        )

        if quantity <= 0:
            LOGGER.warning(
                "Invalid inventory quantity '%s' for item '%s'. Defaulting to 1.",
                quantity,
                clean_name,
            )
            quantity = 1

        clean_value = max(0, _safe_int(value_base_units, default=0) or 0)
        raw_metadata = dict(metadata) if isinstance(metadata, dict) else {}
        with self._connect() as catalog_connection:
            known = catalog_connection.execute("SELECT metadata_json FROM item_catalog WHERE name = ? COLLATE NOCASE LIMIT 1", (clean_name,)).fetchone()
        if known is not None:
            catalog_metadata = _decode_json_dict(known["metadata_json"], "item catalog metadata")
            for field in ("weight_lb", "carrying_capacity_lb", "equipment_slot"):
                if field not in raw_metadata and field in catalog_metadata:
                    raw_metadata[field] = catalog_metadata[field]
        clean_metadata = normalize_item_metadata(
            raw_metadata,
            name=clean_name,
            category=category,
            description=description,
        )
        clean_metadata["quantity_unit"] = _inventory_quantity_unit(raw_metadata)
        clean_metadata["storage_location"] = _inventory_storage_location(raw_metadata)

        with self.transaction() as connection:
            before_capacity = self.list_inventory_items()
            item_uuid = str(raw_metadata.get("item_uuid", "")).strip()
            if not item_uuid:
                catalog_row = connection.execute(
                    "SELECT metadata_json FROM item_catalog WHERE name = ? COLLATE NOCASE "
                    "ORDER BY id ASC LIMIT 1",
                    (clean_name,),
                ).fetchone()
                if catalog_row is not None:
                    item_uuid = str(
                        _decode_json_dict(
                            catalog_row["metadata_json"], "item catalog metadata"
                        ).get("item_uuid", "")
                    ).strip()
            clean_metadata["item_uuid"] = item_uuid or str(uuid.uuid4())
            metadata_json = _encode_json_dict(clean_metadata)
            rows = connection.execute(
                """
                SELECT id, category, quantity, storage_location, description, value_base_units, metadata_json
                FROM inventory_items
                WHERE name = ? COLLATE NOCASE
                ORDER BY id ASC
                """,
                (clean_name,),
            ).fetchall()

            if rows:
                primary_row = rows[0]
                if str(primary_row["storage_location"]).casefold() != _inventory_storage_location(clean_metadata).casefold():
                    raise ValueError("This item stack is stored elsewhere; move it first or use a distinct item name.")
                existing_metadata = _decode_json_dict(primary_row["metadata_json"], "inventory item metadata")
                for field in ("moveable", "storable", "container", "container_id", "weight_lb", "carrying_capacity_lb", "equipment_slot"):
                    if field not in raw_metadata and field in existing_metadata:
                        clean_metadata[field] = existing_metadata[field]
                metadata_json = _encode_json_dict(clean_metadata)
                duplicate_ids = [row["id"] for row in rows[1:]]
                existing_quantity = sum(int(row["quantity"]) for row in rows)
                existing_value = max(int(row["value_base_units"]) for row in rows)
                updated_category = category.strip() or str(primary_row["category"])
                updated_description = description.strip() or str(primary_row["description"])
                updated_quantity = existing_quantity + quantity
                updated_value = clean_value if clean_value > 0 else existing_value
                updated_metadata = metadata_json
                connection.execute(
                    """
                    UPDATE inventory_items
                    SET category = ?,
                        quantity = ?,
                        storage_location = ?,
                        description = ?,
                        value_base_units = ?,
                        metadata_json = ?
                    WHERE id = ?
                    """,
                    (
                        updated_category,
                        updated_quantity,
                        _inventory_storage_location(clean_metadata),
                        updated_description,
                        updated_value,
                        updated_metadata,
                        primary_row["id"],
                    ),
                )

                if duplicate_ids:
                    placeholders = ", ".join("?" for _ in duplicate_ids)
                    connection.execute(
                        f"DELETE FROM inventory_items WHERE id IN ({placeholders})",
                        duplicate_ids,
                    )
            else:
                connection.execute(
                    """
                    INSERT INTO inventory_items (
                        name,
                        category,
                        quantity,
                        storage_location,
                        description,
                        value_base_units,
                        metadata_json
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        clean_name,
                        category.strip(),
                        quantity,
                        _inventory_storage_location(clean_metadata),
                        description.strip(),
                        clean_value,
                        metadata_json,
                    ),
                )

            catalog_id = _upsert_item_catalog_entry(
                connection,
                name=clean_name,
                category=category,
                description=description,
                value_base_units=clean_value,
                metadata=clean_metadata,
            )
            connection.execute(
                "UPDATE inventory_items SET id = ? WHERE name = ? COLLATE NOCASE AND id != ?",
                (catalog_id, clean_name, catalog_id),
            )
            synchronize_container_records(connection, _upsert_item_catalog_entry)
            if any(item["equipped"] for item in before_capacity):
                self._sync_player_equipment()
            self._check_inventory_capacity(before_capacity)

        self.append_history("inventory", f"Added {quantity} x {clean_name}.")

    def list_inventory_items(self) -> list[dict[str, Any]]:
        """
        Reads all inventory items.

        Returns:
            List of inventory item dictionaries.
        """

        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT
                    id,
                    name,
                    category,
                    quantity,
                    equipped,
                    storage_location,
                    description,
                    value_base_units,
                    metadata_json
                FROM inventory_items
                ORDER BY name COLLATE NOCASE
                """
            ).fetchall()

        return [_inventory_row_to_dict(row) for row in rows]

    def player_carrying_capacity_lb(self) -> float:
        return self.player_stats()["carrying_capacity_lb"]

    def inventory_load(self) -> dict[str, Any]:
        return inventory_load(self.list_inventory_items(), self.player_carrying_capacity_lb())

    def _check_inventory_capacity(self, before: list[dict[str, Any]]) -> None:
        error = capacity_error(before, self.list_inventory_items(), self.player_carrying_capacity_lb())
        if error:
            raise ValueError(error)

    def inventory_access(self) -> dict[str, dict[str, Any]]:
        return inventory_access(self.list_inventory_items(), self.get_state_value("location", ""), self.get_travel_locations())

    def list_accessible_inventory_items(self) -> list[dict[str, Any]]:
        items = self.list_inventory_items()
        access = inventory_access(items, self.get_state_value("location", ""), self.get_travel_locations())
        return [item for item in items if access[str(item["id"])]["available"] and access[str(item["id"])]["known"]]

    def inventory_move_destinations(self, item_id: str) -> list[tuple[str, str]]:
        return move_destinations(item_id, self.list_inventory_items(), self.get_state_value("location", ""), self.player_carrying_capacity_lb(), self.get_travel_locations())

    def inventory_move_quantity_options(self, item_id: str) -> list[tuple[str, str, int]]:
        return move_quantity_options(item_id, self.list_inventory_items(), self.get_state_value("location", ""),
                                     self.player_carrying_capacity_lb(), self.get_travel_locations())

    def move_inventory_item(self, item_id: str, destination: str, *, quantity: int | None = None) -> None:
        """Atomically move a whole stack or split off and move a specified quantity."""
        with self.transaction():
            items = self.list_inventory_items()
            by_id = {str(item["id"]): item for item in items}
            if destination not in by_id:
                named = [item for item in items if item["name"].casefold() == destination.casefold() and "container" in item["metadata"]]
                if len(named) == 1:
                    destination = str(named[0]["id"])
            error = move_error(item_id, destination, items, self.get_state_value("location", ""), self.player_carrying_capacity_lb(), self.get_travel_locations(), quantity=quantity)
            if error:
                raise ValueError(error)
            if destination.casefold() in CARRIED_LOCATIONS and is_directly_carried(by_id[item_id]):
                return
            self._relocate_inventory_item(item_id, destination, quantity=quantity)

    def inventory_batch_move_destinations(self, item_ids: list[str]) -> list[tuple[str, str]]:
        return batch_move_destinations(item_ids, self.list_inventory_items(), self.get_state_value("location", ""),
                                       self.player_carrying_capacity_lb(), self.get_travel_locations())

    def move_inventory_items(self, item_ids: list[str], destination: str) -> None:
        """Move whole stacks together or roll back the entire selection."""
        with self.transaction():
            self.require_active_adventure()
            roots = plan_batch_move(item_ids, destination, self.list_inventory_items(),
                                    self.get_state_value("location", ""), self.player_carrying_capacity_lb(),
                                    self.get_travel_locations())
            for item_id in roots:
                self._relocate_inventory_item(item_id, destination)

    def _relocate_inventory_item(self, item_id: str, destination: str, *, quantity: int | None = None) -> None:
        """Persist one move after validating either a single or complete batch plan."""
        with self.transaction() as connection:
            by_id = {str(item["id"]): item for item in self.list_inventory_items()}
            item = by_id[item_id]
            quantity = item["quantity"] if quantity is None else quantity
            partial = quantity < item["quantity"]
            item_metadata = dict(item["metadata"])
            old_parent = str(item_metadata.pop("container_id", "") or "")
            if old_parent and not partial:
                parent = by_id[old_parent]
                parent_metadata = parent["metadata"]
                parent_metadata["container"]["contents"]["items"].remove(item_id)
                contents = parent_metadata["container"]["contents"]
                parent_metadata["container"]["contents_taken"] = not contents["items"] and not contents["currency_base_units"]
                connection.execute("UPDATE inventory_items SET metadata_json = ? WHERE id = ?", (_encode_json_dict(parent_metadata), old_parent))
            if destination in by_id:
                item_metadata["container_id"] = destination
                storage = str(by_id[destination]["name"])
            else:
                storage = destination
            item_metadata["storage_location"] = storage
            if partial:
                self._insert_inventory_split(connection, item, quantity, storage, item_metadata)
            else:
                connection.execute("UPDATE inventory_items SET storage_location = ?, equipped = 0, metadata_json = ? WHERE id = ?", (storage, _encode_json_dict(item_metadata), item_id))
            synchronize_container_records(connection, _upsert_item_catalog_entry)
            if item["equipped"]:
                self._sync_player_equipment()
            self.append_history("inventory", f"Moved {quantity} x {inventory_item_base_name(item)} to {storage}.")

    def _insert_inventory_split(self, connection: sqlite3.Connection, item: dict[str, Any],
                                quantity: int, storage: str, item_metadata: dict[str, Any]) -> None:
        """Give a separately stored stack its own catalog-backed inventory ID."""
        original_name = inventory_item_base_name(item)
        base_name = f"{original_name}{SPLIT_STACK_SUFFIX}"
        name, suffix = base_name, 2
        while connection.execute("SELECT 1 FROM item_catalog WHERE name = ? COLLATE NOCASE", (name,)).fetchone():
            name = f"{base_name} {suffix}"
            suffix += 1
        item_metadata.update(item_uuid=str(uuid.uuid4()), manifest_name=original_name)
        catalog_id = _upsert_item_catalog_entry(
            connection, name=name, category=item["category"], description=item["description"],
            value_base_units=item["value_base_units"], metadata=item_metadata,
        )
        connection.execute("UPDATE inventory_items SET quantity = quantity - ? WHERE id = ?", (quantity, item["id"]))
        connection.execute(
            """INSERT INTO inventory_items
               (id, name, category, quantity, storage_location, description, value_base_units, metadata_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (catalog_id, name, item["category"], quantity, storage, item["description"],
             item["value_base_units"], _encode_json_dict(item_metadata)),
        )

    def preview_starting_inventory(self, items: list[dict[str, Any]], *, base_capacity_lb: float) -> dict[str, Any]:
        """Evaluate the exact persisted container graph, rolling back every preview write."""
        class PreviewComplete(Exception):
            pass

        preview: dict[str, Any] = {}
        try:
            with self.transaction():
                self.set_setting("player.carrying_capacity_lb", base_capacity_lb)
                self.replace_inventory_items(items, allow_empty=True, check_capacity=False)
                rows = self.list_inventory_items()
                preview = {
                    "items": rows,
                    "load": inventory_load(rows, base_capacity_lb),
                    "error": capacity_error([], rows, base_capacity_lb),
                }
                raise PreviewComplete()
        except PreviewComplete:
            return preview

    def replace_inventory_items(self, items: list[dict[str, Any]], *, allow_empty: bool = False,
                                check_capacity: bool = True) -> None:
        """
        Replaces the player's starting inventory list.

        This is intended for new-game synthesis, where AI-finalized starter items
        should replace blank/default setup inventory instead of being appended.
        """

        clean_items: list[dict[str, Any]] = []
        seen_names: set[str] = set()

        for raw_item in items:
            if not isinstance(raw_item, dict):
                continue

            name = str(raw_item.get("name", raw_item.get("item_name", ""))).strip()

            if not name or name.casefold() in seen_names:
                continue

            try:
                quantity = int(raw_item.get("quantity", raw_item.get("amount", 1)))
            except (TypeError, ValueError):
                quantity = 1

            try:
                value_base_units = int(
                    raw_item.get(
                        "value_base_units",
                        raw_item.get("base_unit_value", raw_item.get("value", 0)),
                    )
                )
            except (TypeError, ValueError):
                value_base_units = 0

            raw_metadata = raw_item.get("metadata", {})
            raw_metadata = {**(raw_metadata if isinstance(raw_metadata, dict) else {}),
                            **{key: value for key, value in raw_item.items() if key != "metadata"}}
            clean_metadata = normalize_item_metadata(
                raw_metadata,
                name=name,
                category=str(raw_item.get("category", "Item")),
                description=str(raw_item.get("description", "")),
            )
            clean_metadata["quantity_unit"] = _inventory_quantity_unit(raw_metadata)
            clean_metadata["storage_location"] = _inventory_storage_location(raw_metadata)
            clean_metadata["item_uuid"] = (
                str(raw_metadata.get("item_uuid", "")).strip() or str(uuid.uuid4())
            )
            clean_items.append(
                {
                    "name": name,
                    "category": str(raw_item.get("category", "Item")).strip() or "Item",
                    "quantity": max(1, quantity),
                    "description": str(raw_item.get("description", "")).strip(),
                    "value_base_units": max(0, value_base_units),
                    "metadata": clean_metadata,
                }
            )
            seen_names.add(name.casefold())

        if not clean_items and not allow_empty:
            LOGGER.warning("Skipped replace_inventory_items because no valid items were provided.")
            return

        with self.transaction() as connection:
            before_capacity = self.list_inventory_items()
            connection.execute("DELETE FROM inventory_items")
            catalog_ids = {
                str(item["name"]).casefold(): _upsert_item_catalog_entry(
                    connection,
                    name=item["name"],
                    category=item["category"],
                    description=item["description"],
                    value_base_units=item["value_base_units"],
                    metadata=item["metadata"],
                )
                for item in clean_items
            }
            connection.executemany(
                """
                INSERT INTO inventory_items (
                    id,
                    name,
                    category,
                    quantity,
                    storage_location,
                    description,
                    value_base_units,
                    metadata_json
                )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        catalog_ids[item["name"].casefold()],
                        item["name"],
                        item["category"],
                        item["quantity"],
                        _inventory_storage_location(item["metadata"]),
                        item["description"],
                        item["value_base_units"],
                        _encode_json_dict(item["metadata"]),
                    )
                    for item in clean_items
                ],
            )
            synchronize_container_records(connection, _upsert_item_catalog_entry)
            self._sync_player_equipment()
            if check_capacity:
                self._check_inventory_capacity(before_capacity)
        self.append_history("inventory", "Starting inventory finalized.")

    def upsert_item_catalog_entry(
        self,
        *,
        name: str,
        category: str = "",
        description: str = "",
        value_base_units: int = 0,
        metadata: Any | None = None,
    ) -> None:
        """Adds or updates one remembered item definition."""

        clean_name = name.strip()

        if not clean_name:
            LOGGER.error("Attempted to upsert item catalog entry with blank name.")
            return

        clean_value = max(0, _safe_int(value_base_units, default=0) or 0)

        with self._connect() as connection:
            _upsert_item_catalog_entry(
                connection,
                name=clean_name,
                category=category,
                description=description,
                value_base_units=clean_value,
                metadata=metadata,
            )

    def list_item_catalog(self) -> list[dict[str, Any]]:
        """Reads all remembered item definitions without inventory quantities."""

        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT
                    id,
                    name,
                    category,
                    description,
                    value_base_units,
                    metadata_json,
                    first_seen_at,
                    updated_at
                FROM item_catalog
                ORDER BY name COLLATE NOCASE
                """
            ).fetchall()

        return [_item_catalog_row_to_dict(row) for row in rows]

    def remove_inventory_item(self, name: str, quantity: int, *, item_id: str | None = None) -> None:
        """
        Removes or decreases inventory items by name.

        Args:
            name: Item name.
            quantity: Quantity to remove.
            item_id: Exact inventory stack when the caller already selected one.
        """

        clean_name = name.strip()

        if not clean_name:
            LOGGER.error("Attempted to remove inventory item with blank name.")
            return

        if quantity <= 0:
            LOGGER.warning("Invalid remove quantity '%s' for '%s'.", quantity, clean_name)
            return

        with self.transaction() as connection:
            before_capacity = self.list_inventory_items()
            row = connection.execute(
                """
                SELECT id, quantity
                FROM inventory_items
                WHERE name = ? AND (? IS NULL OR id = ?)
                ORDER BY id ASC
                LIMIT 1
                """,
                (clean_name, item_id, item_id),
            ).fetchone()

            if row is None:
                LOGGER.warning("Attempted to remove missing inventory item: %s", clean_name)
                return

            current_quantity = int(row["quantity"])
            new_quantity = current_quantity - quantity

            if new_quantity > 0:
                connection.execute(
                    "UPDATE inventory_items SET quantity = ? WHERE id = ?",
                    (new_quantity, row["id"]),
                )
            else:
                item_row = connection.execute("SELECT metadata_json FROM inventory_items WHERE id = ?", (row["id"],)).fetchone()
                item_metadata = _decode_json_dict(item_row["metadata_json"], "inventory item metadata")
                contents = item_metadata.get("container", {}).get("contents", {})
                if contents.get("items") or contents.get("currency_base_units"):
                    raise ValueError("Empty the container before removing it, or move it to its new location.")
                parent_id = str(item_metadata.get("container_id", "") or "")
                if parent_id:
                    parent_row = connection.execute("SELECT metadata_json FROM inventory_items WHERE id = ?", (parent_id,)).fetchone()
                    parent_metadata = _decode_json_dict(parent_row["metadata_json"], "container metadata")
                    parent_contents = parent_metadata["container"]["contents"]
                    parent_contents["items"] = [value for value in parent_contents["items"] if value != str(row["id"])]
                    parent_metadata["container"]["contents_taken"] = not parent_contents["items"] and not parent_contents["currency_base_units"]
                    connection.execute("UPDATE inventory_items SET metadata_json = ? WHERE id = ?", (_encode_json_dict(parent_metadata), parent_id))
                connection.execute(
                    "DELETE FROM inventory_items WHERE id = ?",
                    (row["id"],),
                )
            synchronize_container_records(connection, _upsert_item_catalog_entry)
            self._sync_player_equipment()
            self._check_inventory_capacity(before_capacity)
        self.append_history("inventory", f"Removed {quantity} x {clean_name}.")

    def modify_inventory_item(
        self,
        *,
        target_name: str,
        new_name: str | None = None,
        category: str | None = None,
        description: str | None = None,
        quantity: int | None = None,
        value_base_units: int | None = None,
        metadata: Any | None = None,
    ) -> None:
        """
        Modifies one inventory item by name.

        Args:
            target_name: Existing item name.
            new_name: Optional replacement name.
            category: Optional replacement category.
            description: Optional replacement description.
            quantity: Optional replacement quantity.
            value_base_units: Optional replacement value in baseline currency units.
            metadata: Optional replacement metadata.
        """

        clean_target = target_name.strip()

        if not clean_target:
            LOGGER.error("Attempted to modify inventory item with blank target name.")
            return

        with self.transaction() as connection:
            before_capacity = self.list_inventory_items()
            row = connection.execute(
                """
                SELECT id, name, category, description, quantity, storage_location, value_base_units, metadata_json
                FROM inventory_items
                WHERE name = ?
                ORDER BY id ASC
                LIMIT 1
                """,
                (clean_target,),
            ).fetchone()

            if row is None:
                LOGGER.warning("Attempted to modify missing inventory item: %s", clean_target)
                return

            updates = metadata if isinstance(metadata, dict) else {}
            if "storage_location" in updates and _clean_storage_location(updates["storage_location"]).casefold() != str(row["storage_location"]).casefold():
                self.move_inventory_item(str(row["id"]), _clean_storage_location(updates["storage_location"]))
                row = connection.execute("SELECT id, name, category, description, quantity, storage_location, value_base_units, metadata_json FROM inventory_items WHERE id = ?", (row["id"],)).fetchone()

            updated_name = new_name.strip() if new_name and new_name.strip() else row["name"]
            updated_category = (
                category.strip()
                if category is not None and category.strip()
                else row["category"]
            )
            updated_description = (
                description.strip()
                if description is not None and description.strip()
                else row["description"]
            )
            updated_quantity = int(row["quantity"])
            updated_value = int(row["value_base_units"])
            updated_storage_location = str(row["storage_location"] or "actively_carried")
            existing_metadata = _decode_json_dict(
                row["metadata_json"], "inventory item metadata"
            )
            metadata_updates = metadata if isinstance(metadata, dict) else {}
            updated_metadata = normalize_item_metadata(
                {**existing_metadata, **metadata_updates},
                name=str(updated_name),
                category=str(updated_category),
                description=str(updated_description),
            )
            merged_metadata = {**existing_metadata, **metadata_updates}
            updated_metadata["quantity_unit"] = _inventory_quantity_unit(merged_metadata)
            updated_metadata["storage_location"] = _inventory_storage_location(merged_metadata)
            updated_storage_location = updated_metadata["storage_location"]
            updated_metadata["item_uuid"] = str(merged_metadata.get("item_uuid", "")).strip() or str(uuid.uuid4())

            if quantity is not None:
                if quantity <= 0:
                    LOGGER.warning(
                        "Invalid modified quantity '%s' for '%s'. Keeping previous quantity.",
                        quantity,
                        clean_target,
                    )
                else:
                    updated_quantity = quantity

            if value_base_units is not None:
                if value_base_units < 0:
                    LOGGER.warning(
                        "Invalid modified value '%s' for '%s'. Keeping previous value.",
                        value_base_units,
                        clean_target,
                    )
                else:
                    updated_value = value_base_units

            connection.execute(
                """
                UPDATE inventory_items
                SET name = ?,
                    category = ?,
                    description = ?,
                    quantity = ?,
                    storage_location = ?,
                    value_base_units = ?,
                    metadata_json = ?
                WHERE id = ?
                """,
                (
                    updated_name,
                    updated_category,
                    updated_description,
                    updated_quantity,
                    updated_storage_location,
                    updated_value,
                    _encode_json_dict(updated_metadata),
                    row["id"],
                ),
            )
            _upsert_item_catalog_entry(
                connection,
                name=updated_name,
                category=str(updated_category),
                description=updated_description,
                value_base_units=updated_value,
                metadata=updated_metadata,
            )
            synchronize_container_records(connection, _upsert_item_catalog_entry)
            self._sync_player_equipment(renamed=(str(row["name"]), updated_name))
            self._check_inventory_capacity(before_capacity)
        self.append_history("inventory", f"Modified inventory item: {clean_target}.")

    def add_crafting_item(
        self,
        *,
        name: str,
        category: str = "Material",
        description: str = "",
        location: str = "",
        uses: list[str] | None = None,
        notes: str = "",
        rarity: str = "Common",
        value_base_units: int = 0,
        item_uuid: str = "",
        default_image: str | None = None,
    ) -> None:
        """
        Adds or updates a discovered useful crafting item/material.

        Args:
            name: Item/material name.
            description: Short player-facing description.
            location: General environments or source areas where it is commonly found.
            uses: Known uses or experimentation hints.
            rarity: Common, Uncommon, Rare, or Very Rare.
            value_base_units: Reasonable per-unit value in baseline currency units.
        """

        clean_name = name.strip()

        if not clean_name:
            LOGGER.error("Attempted to add crafting item/material with blank name.")
            return

        discovered_at = datetime.now().isoformat(timespec="seconds")
        clean_category = category.strip() or "Material"
        clean_description = description.strip() or notes.strip()
        clean_location = location.strip()
        clean_uses = uses or []
        clean_rarity = normalize_crafting_item_rarity(rarity)
        clean_value = max(0, _safe_int(value_base_units, default=0) or 0)
        clean_notes = normalize_crafting_item_notes(notes, clean_rarity)

        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO crafting_items (
                    name,
                    category,
                    description,
                    location,
                    uses_json,
                    rarity,
                    notes,
                    value_base_units,
                    discovered_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(name) DO UPDATE SET
                    category = excluded.category,
                    description = excluded.description,
                    location = excluded.location,
                    uses_json = excluded.uses_json,
                    rarity = excluded.rarity,
                    notes = excluded.notes,
                    value_base_units = excluded.value_base_units
                """,
                (
                    clean_name,
                    clean_category,
                    clean_description,
                    clean_location,
                    _encode_string_list(clean_uses),
                    clean_rarity,
                    clean_notes,
                    clean_value,
                    discovered_at,
                ),
            )
            _upsert_item_catalog_entry(
                connection,
                name=clean_name,
                category=clean_category,
                description=clean_description,
                value_base_units=clean_value,
                metadata={"item_uuid": item_uuid, **({"default_image": default_image} if default_image is not None else {})},
            )

        self.append_history("crafting", f"Discovered crafting item/material: {clean_name}.")

    def list_crafting_items(self) -> list[dict[str, Any]]:
        """
        Reads discovered useful crafting items/materials.

        Returns:
            List of crafting item/material dictionaries.
        """

        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT
                    id,
                    name,
                    category,
                    description,
                    location,
                    uses_json,
                    rarity,
                    notes,
                    value_base_units,
                    discovered_at
                FROM crafting_items
                ORDER BY name COLLATE NOCASE
                """
            ).fetchall()
            catalog_rows = connection.execute(
                "SELECT name, metadata_json FROM item_catalog"
            ).fetchall()
            catalog_uuids = {
                str(row["name"]).casefold(): str(
                    _decode_json_dict(row["metadata_json"], "item catalog metadata").get(
                        "item_uuid", ""
                    )
                ).strip()
                for row in catalog_rows
            }

        reagents: list[dict[str, Any]] = []

        for row in rows:
            reagents.append(
                {
                    "id": row["id"],
                    "name": row["name"],
                    "category": row["category"],
                    "description": row["description"],
                    "location": row["location"],
                    "uses": _decode_string_list(row["uses_json"], "uses"),
                    "rarity": normalize_crafting_item_rarity(row["rarity"]),
                    "notes": normalize_crafting_item_notes(
                        row["notes"], row["rarity"]
                    ),
                    "value_base_units": max(0, int(row["value_base_units"] or 0)),
                    "item_uuid": catalog_uuids.get(str(row["name"]).casefold(), ""),
                    "metadata": {
                        "item_uuid": catalog_uuids.get(str(row["name"]).casefold(), "")
                    },
                    "discovered_at": row["discovered_at"],
                }
            )

        return reagents

    def add_crafting_recipe(
        self,
        *,
        name: str,
        ingredients: list[dict[str, Any]] | list[str],
        result: str,
        notes: str = "",
        value_base_units: int = 0,
        result_item_uuid: str = "",
        result_item_name: str = "",
        result_item_description: str = "",
        result_weight_lb: float | None = None,
        skill_name: str = DEFAULT_CRAFTING_SKILL,
        stages: list[dict[str, Any]] | None = None,
        required_tool_item_uuids: list[str] | None = None,
        required_tool_item_names: list[str] | None = None,
    ) -> None:
        """
        Adds or updates a discovered crafting recipe.

        Args:
            name: Recipe name.
            ingredients: Known item/material ingredients.
            result: Recipe result.
            notes: Freeform notes.
        """

        clean_name = name.strip()

        if not clean_name:
            LOGGER.error("Attempted to add crafting recipe with blank name.")
            return

        discovered_at = datetime.now().isoformat(timespec="seconds")
        clean_ingredients = normalize_recipe_ingredients(ingredients)
        clean_value = max(0, _safe_int(value_base_units, default=0) or 0)

        with self._connect() as connection:
            catalog_rows = connection.execute(
                "SELECT name, metadata_json FROM item_catalog"
            ).fetchall()
            catalog_uuids = {
                str(row["name"]).casefold(): str(
                    _decode_json_dict(row["metadata_json"], "item catalog metadata").get("item_uuid", "")
                ).strip()
                for row in catalog_rows
            }
            for ingredient in clean_ingredients:
                item_uuid = catalog_uuids.get(
                    str(ingredient.get("reagent_name", "")).casefold(),
                    str(ingredient.get("item_uuid", "")),
                )
                if item_uuid:
                    ingredient["item_uuid"] = item_uuid

            catalog_by_uuid = {
                str(
                    _decode_json_dict(row["metadata_json"], "item catalog metadata").get(
                        "item_uuid", ""
                    )
                ).strip(): str(row["name"])
                for row in catalog_rows
            }
            clean_tool_ids = list(
                dict.fromkeys(
                    str(item).strip()
                    for item in (required_tool_item_uuids or [])
                    if str(item).strip()
                )
            )
            clean_tool_names = list(
                dict.fromkeys(
                    str(item).strip()
                    for item in (required_tool_item_names or [])
                    if str(item).strip()
                )
            )
            for tool_name in clean_tool_names:
                tool_uuid = catalog_uuids.get(tool_name.casefold(), "")
                if tool_uuid and tool_uuid not in clean_tool_ids:
                    clean_tool_ids.append(tool_uuid)

            clean_result_name = result_item_name.strip() or result.strip()
            clean_result_description = str(result_item_description or "").strip()
            if clean_result_description == notes.strip():
                clean_result_description = ""
            catalog_description = clean_result_description or f"Crafted {clean_result_name}."
            result_metadata = {"weight_lb": pounds(result_weight_lb)} if result_weight_lb is not None else {}
            clean_result_uuid = result_item_uuid.strip()
            if not clean_result_uuid and clean_result_name:
                clean_result_uuid = catalog_uuids.get(clean_result_name.casefold(), "")
            if not clean_result_uuid and clean_result_name:
                _upsert_item_catalog_entry(
                    connection,
                    name=clean_result_name,
                    category="Consumable",
                    description=catalog_description,
                    value_base_units=clean_value,
                    metadata=result_metadata,
                )
                result_row = connection.execute(
                    "SELECT metadata_json FROM item_catalog WHERE name = ? COLLATE NOCASE",
                    (clean_result_name,),
                ).fetchone()
                if result_row is not None:
                    clean_result_uuid = str(
                        _decode_json_dict(
                            result_row["metadata_json"], "item catalog metadata"
                        ).get("item_uuid", "")
                    ).strip()
            elif clean_result_uuid and clean_result_uuid not in catalog_by_uuid:
                # Preserve a model-supplied deterministic result ID even when
                # this recipe is the first place that introduces the result.
                _upsert_item_catalog_entry(
                    connection,
                    name=clean_result_name,
                    category="Consumable",
                    description=catalog_description,
                    value_base_units=clean_value,
                    metadata={**result_metadata, "item_uuid": clean_result_uuid},
                )
            if result_metadata and clean_result_uuid:
                result_row = connection.execute("SELECT id, metadata_json FROM item_catalog WHERE name = ? COLLATE NOCASE", (clean_result_name,)).fetchone()
                if result_row is not None:
                    saved_metadata = _decode_json_dict(result_row["metadata_json"], "recipe result metadata")
                    if "weight_lb" not in saved_metadata:
                        saved_metadata.update(result_metadata)
                        connection.execute("UPDATE item_catalog SET metadata_json = ? WHERE id = ?", (_encode_json_dict(saved_metadata), result_row["id"]))
            plan = normalize_recipe_plan(
                {
                    "skill_name": skill_name,
                    "stages": stages or [],
                    "required_tool_item_uuids": clean_tool_ids,
                    "required_tool_item_names": clean_tool_names,
                    "result_item_uuid": clean_result_uuid,
                    "result_item_name": clean_result_name,
                    "result_item_description": clean_result_description,
                }
            )
            all_tool_names = clean_tool_names + [
                str(tool_name).strip()
                for stage in plan["stages"]
                for tool_name in stage.get("required_tool_item_names", [])
                if str(tool_name).strip()
            ]
            for tool_name in dict.fromkeys(all_tool_names):
                tool_key = tool_name.casefold()
                if not catalog_uuids.get(tool_key):
                    # Reserve a catalog identity even before the player owns
                    # the tool. Later inventory additions by name will reuse
                    # this UUID, so a recipe discovered first remains usable.
                    _upsert_item_catalog_entry(
                        connection,
                        name=tool_name,
                        category="Tool",
                        description=f"Required tool for crafting {clean_name}.",
                    )
                    tool_row = connection.execute(
                        "SELECT metadata_json FROM item_catalog WHERE name = ? COLLATE NOCASE "
                        "ORDER BY id ASC LIMIT 1",
                        (tool_name,),
                    ).fetchone()
                    if tool_row is not None:
                        catalog_uuids[tool_key] = str(
                            _decode_json_dict(
                                tool_row["metadata_json"], "item catalog metadata"
                            ).get("item_uuid", "")
                        ).strip()

            for tool_name in clean_tool_names:
                tool_uuid = catalog_uuids.get(tool_name.casefold(), "")
                if tool_uuid and tool_uuid not in plan["required_tool_item_uuids"]:
                    plan["required_tool_item_uuids"].append(tool_uuid)
            # Tool names are accepted as a model-facing convenience, but the
            # persisted plan must use catalog UUIDs for enforcement.  Resolve
            # stage-local names here as well as recipe-wide names so a passive
            # stage cannot accidentally become name-only and bypass identity
            # matching.
            for stage in plan["stages"]:
                stage_tool_ids = list(stage.get("required_tool_item_uuids", []))
                for tool_name in stage.get("required_tool_item_names", []):
                    tool_uuid = catalog_uuids.get(str(tool_name).casefold(), "")
                    if tool_uuid and tool_uuid not in stage_tool_ids:
                        stage_tool_ids.append(tool_uuid)
                stage["required_tool_item_uuids"] = stage_tool_ids
            connection.execute(
                """
                INSERT INTO crafting_recipes (
                    name,
                    ingredients_json,
                    result,
                    notes,
                    value_base_units,
                    recipe_data_json,
                    discovered_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(name) DO UPDATE SET
                    ingredients_json = excluded.ingredients_json,
                    result = excluded.result,
                    notes = excluded.notes,
                    value_base_units = excluded.value_base_units,
                    recipe_data_json = excluded.recipe_data_json
                """,
                (
                    clean_name,
                    json.dumps(clean_ingredients, ensure_ascii=False),
                    result.strip(),
                    notes.strip(),
                    clean_value,
                    json.dumps(plan, ensure_ascii=False, sort_keys=True),
                    discovered_at,
                ),
            )

        self.append_history("crafting", f"Discovered recipe: {clean_name}.")

    def list_crafting_recipes(self) -> list[dict[str, Any]]:
        """
        Reads discovered crafting recipes.

        Returns:
            List of recipe dictionaries.
        """

        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT
                    id,
                    name,
                    ingredients_json,
                    result,
                    notes,
                    value_base_units,
                    recipe_data_json,
                    discovered_at
                FROM crafting_recipes
                ORDER BY name COLLATE NOCASE
                """
            ).fetchall()

        recipes: list[dict[str, Any]] = []

        for row in rows:
            recipes.append(
                {
                    "id": row["id"],
                    "name": row["name"],
                    "ingredients": normalize_recipe_ingredients(
                        _decode_json_list(row["ingredients_json"], "ingredients")
                    ),
                    "result": row["result"],
                    "notes": row["notes"],
                    "value_base_units": row["value_base_units"],
                    **normalize_recipe_plan(
                        _decode_json_dict(row["recipe_data_json"], "recipe details")
                    ),
                    "discovered_at": row["discovered_at"],
                }
            )

        unbound = [ingredient for recipe in recipes for ingredient in recipe["ingredients"]
                   if not ingredient.get("item_uuid")]
        if unbound:
            catalog_ids = {item["name"].casefold(): item["metadata"].get("item_uuid")
                           for item in self.list_item_catalog()}
            for ingredient in unbound:
                identity = catalog_ids.get(ingredient["reagent_name"].casefold())
                if identity:
                    ingredient["item_uuid"] = identity
        return recipes

    def craft_recipe(self, recipe_id: str, *, quantity: int = 1, until_done: bool = False) -> dict[str, Any]:
        """Apply work, elapsed time, needs, and output in one transaction."""
        try:
            with self.transaction() as connection:
                needs_before = self.survival_status()
                if needs_before["fate"] != "alive":
                    return {"status": "blocked", "message": "Crafting is paused because the adventure is not active."}
                start_minute = self.get_current_calendar_minute()
                before = self.crafting_progress(recipe_id)
                result = self._craft_recipe(recipe_id, quantity=quantity, until_done=until_done)
                action_message = result["message"]
                progress = self.crafting_progress(recipe_id)
                if progress is not None and result.get("status") == "completed":
                    progress.update(
                        percentage=100, active_work_remaining=0, actions_remaining=0,
                        active_minutes_remaining=0, passive_minutes_remaining=0,
                    )
                if progress is not None and result.get("status") != "rejected":
                    previous = before["percentage"] if before else 0
                    result["progress"] = progress
                    result["previous_percentage"] = previous
                    result["message"] = (
                        f"{result['message']} "
                        f"Progress: {previous:g}% → {progress['percentage']:g}%. "
                        f"{crafting_progress_summary(progress)}"
                    )
                end_minute = self.get_current_calendar_minute()
                result["minutes_spent"] = end_minute - start_minute
                if end_minute > start_minute:
                    result["message"] += f" Elapsed: {result['minutes_spent']} min. Game time: {self.get_state_value('time')}."
                    needs_after = self.survival_status()
                    if needs_after["enabled"]:
                        result["survival_changes"] = {
                            meter: needs_after[meter] - needs_before[meter] for meter in SURVIVAL_METERS
                        }
                        changes = [f"{meter.title()} {needs_after[meter]}% ({delta:+d})"
                                   for meter, delta in result["survival_changes"].items() if delta]
                        if changes:
                            result["message"] += " " + ", ".join(changes) + "."
                status = result.get("status")
                if progress is not None and status != "rejected" and (
                    status == "completed" or progress != before or end_minute > start_minute
                ):
                    summary = action_message
                    if status == "active":
                        summary = f"Worked on {progress['recipe_name']}."
                    elif status != "completed":
                        summary = f"{progress['recipe_name']} - {action_message}"
                    if status != "completed":
                        summary += f" {progress['percentage']:g}% complete."
                    self.append_history("crafting_update", summary, turn_id=self._active_message_id or "")
                    if self._active_message_id is None:
                        # A pre-crafting snapshot would undo this separate player action.
                        connection.execute("DELETE FROM message_snapshots")
                return result
        except ValueError as error:
            if "capacity exceeded" not in str(error):
                raise
            return {"status": "blocked", "message": str(error), "recipe_id": recipe_id, "minutes_spent": 0}

    def _spend_crafting_minutes(self, minutes: int, *, active: bool) -> int:
        if minutes <= 0:
            return 0
        rates = CRAFTING_WORK_NEEDS_PER_HOUR if active else CRAFTING_WAIT_NEEDS_PER_HOUR
        elapsed = self.spend_survival_minutes(minutes, rates)
        if elapsed:
            current_minute = self.get_current_calendar_minute() + elapsed
            self.set_current_calendar_minute(current_minute)
            snapshot = build_calendar_snapshot(current_minute, self.get_calendar_settings())
            self.set_state_value("time", str(snapshot["display_label"]))
            self.mark_survival_death()
        return elapsed

    def crafting_progress(self, recipe_id: str) -> dict[str, Any] | None:
        """Read progress for new and saved recipes using the current skill and clock."""
        recipe = next(
            (item for item in self.list_crafting_recipes() if str(item["id"]) == str(recipe_id)),
            None,
        )
        if recipe is None:
            return None
        processes = self.get_setting("crafting.processes", [])
        process = next(
            (item for item in processes if isinstance(item, dict)
             and str(item.get("recipe_id", "")) == str(recipe_id)),
            None,
        ) if isinstance(processes, list) else None
        progress = recipe_progress(
            recipe, process, self.list_skills(), current_minute=self.get_current_calendar_minute()
        )
        return {**progress, "recipe_name": recipe["name"]}

    def _craft_recipe(self, recipe_id: str, *, quantity: int, until_done: bool) -> dict[str, Any]:
        """Advances one deterministic crafting interaction for a recipe."""

        clean_recipe_id = str(recipe_id or "").strip()
        recipe = next(
            (
                item
                for item in self.list_crafting_recipes()
                if str(item.get("id", "")) == clean_recipe_id
            ),
            None,
        )
        if recipe is None:
            return {"status": "rejected", "message": "That recipe is no longer known."}

        requested_quantity = max(1, min(999, int(quantity or 1)))
        processes = self.get_setting("crafting.processes", [])
        if not isinstance(processes, list):
            processes = []
        process = next(
            (
                item
                for item in processes
                if isinstance(item, dict)
                and str(item.get("recipe_id", "")) == clean_recipe_id
            ),
            None,
        )
        skills = self.list_skills()
        plan = normalize_recipe_plan(recipe)

        if process is None:
            availability = evaluate_recipe_craftability(
                recipe,
                self.list_accessible_inventory_items(),
                quantity=requested_quantity,
            )
            if not availability["craftable"]:
                return {
                    "status": "rejected",
                    "message": _crafting_availability_message(availability),
                    "availability": availability,
                }
            if not plan["result_item_uuid"]:
                return {
                    "status": "rejected",
                    "message": "This recipe has no deterministic result item ID.",
                }
            if not self._consume_crafting_ingredients(recipe, requested_quantity):
                return {
                    "status": "rejected",
                    "message": "The required ingredients changed before crafting began.",
                }
            process = {
                "recipe_id": clean_recipe_id,
                "quantity": requested_quantity,
                "location": self.get_state_value("location", ""),
                "stage_index": 0,
                "active_work_completed": 0,
                "passive_due_minute": None,
            }
            processes.append(process)

        stages = plan["stages"]
        level = int(recipe_estimated_time(recipe, skills)["skill_level"])
        while (stage_index := int(process["stage_index"])) < len(stages):
            stage = stages[stage_index]
            if not self._tools_available(recipe, stage):
                self.set_setting("crafting.processes", processes)
                return {
                    "status": "blocked",
                    "message": "Crafting is paused because a required tool or piece of equipment is unavailable.",
                    "recipe_id": clean_recipe_id,
                }

            if stage["kind"] == "active":
                required, duration = active_stage_timing(stage, int(process["quantity"]), level)
                previous = min(required, int(process["active_work_completed"]))
                target = required if until_done else min(required, previous + level)
                target_minute = duration * target // required
                previous_minute = min(target_minute, duration * previous // required + int(process.get("active_minute_credit", 0)))
                minutes = target_minute - previous_minute
                elapsed = self._spend_crafting_minutes(minutes, active=True)
                if elapsed == minutes:
                    process.update(active_work_completed=target, active_minute_credit=0)
                else:
                    # Keep any elapsed work that falls short of the next full unit.
                    paid = previous_minute + elapsed
                    done = min(target, ((paid + 1) * required - 1) // duration)
                    process.update(active_work_completed=done, active_minute_credit=paid - duration * done // required)
                if self.survival_status()["fate"] != "alive":
                    break
                if target < required:
                    self.set_setting("crafting.processes", processes)
                    return {"status": "active", "message": "Active work advanced.", "recipe_id": clean_recipe_id}
            else:
                now = self.get_current_calendar_minute()
                due = process["passive_due_minute"]
                started = due is None
                if started:
                    due = now + int(stage["duration_minutes"])
                    process["passive_due_minute"] = due
                remaining = max(0, int(due) - now)
                if not until_done and (started or remaining):
                    self.set_setting("crafting.processes", processes)
                    return {
                        "status": "passive",
                        "message": f"Passive stage {'started' if started else 'still underway'}. {remaining} min left.",
                        "recipe_id": clean_recipe_id,
                    }
                if until_done:
                    self._spend_crafting_minutes(remaining, active=False)
                    if self.survival_status()["fate"] != "alive":
                        break

            process.update(stage_index=stage_index + 1, active_work_completed=0, active_minute_credit=0,
                           passive_due_minute=None)
            if not until_done and stage_index + 1 < len(stages):
                next_stage = stages[stage_index + 1]
                if stage["kind"] == "active" and next_stage["kind"] == "passive":
                    # Let the passive timer run while the player does other things.
                    # Its start is the end of the active work just performed.
                    if self._tools_available(recipe, next_stage):
                        process["passive_due_minute"] = (
                            self.get_current_calendar_minute() + int(next_stage["duration_minutes"])
                        )
                        status, message = "passive", "Active work finished. The passive stage has begun."
                    else:
                        status, message = "blocked", "The next passive stage requires a tool that is not available."
                else:
                    status, message = "ready", "Stage finished. The next stage is ready to continue."
                self.set_setting("crafting.processes", processes)
                return {"status": status, "message": message, "recipe_id": clean_recipe_id}
        else:
            processes.remove(process)
            self.set_setting("crafting.processes", processes)
            return self._finish_crafting_process(recipe, process)

        self.set_setting("crafting.processes", processes)
        return {
            "status": "interrupted",
            "message": "Crafting stopped when a survival meter reached 0%.",
            "recipe_id": clean_recipe_id,
        }

    def _consume_crafting_ingredients(
        self, recipe: dict[str, Any], quantity: int
    ) -> bool:
        """Atomically consumes recipe ingredients by stable item UUID and unit."""

        with self.transaction():
            rows = self.list_accessible_inventory_items()
            allocations = allocate_recipe_ingredients(recipe, rows, quantity=quantity)
            if allocations is None:
                return False
            for row, consumed in zip(rows, allocations):
                if consumed:
                    self.remove_inventory_item(str(row["name"]), consumed, item_id=str(row["id"]))
        self.append_history(
            "crafting", f"Consumed ingredients for {recipe.get('name', 'recipe')}."
        )
        return True

    def _tools_available(self, recipe: dict[str, Any], stage: dict[str, Any]) -> bool:
        """Checks recipe and current-stage tools by stable item UUID."""

        plan = normalize_recipe_plan(recipe)
        required = list(plan["required_tool_item_uuids"])
        required.extend(str(item) for item in stage.get("required_tool_item_uuids", []))
        # A tool name is display/context data only. If it was not resolved to
        # a UUID when the recipe was stored, do not allow a prose name match
        # to make the recipe appear craftable.
        if len(plan["required_tool_item_uuids"]) < len(
            plan["required_tool_item_names"]
        ) or len(stage.get("required_tool_item_uuids", [])) < len(
            stage.get("required_tool_item_names", [])
        ):
            return False
        owned = {
            str(item.get("metadata", {}).get("item_uuid", "")).strip()
            for item in self.list_accessible_inventory_items()
            if isinstance(item.get("metadata"), dict)
            and int(item.get("quantity", 0) or 0) > 0
        }
        return all(item_id and item_id in owned for item_id in required)

    def _finish_crafting_process(
        self, recipe: dict[str, Any], process: dict[str, Any]
    ) -> dict[str, Any]:
        """Adds the deterministic result item after all stages complete."""

        result_uuid = str(recipe.get("result_item_uuid", "")).strip()
        catalog = next(
            (
                item
                for item in self.list_item_catalog()
                if str(item.get("metadata", {}).get("item_uuid", "")).strip()
                == result_uuid
            ),
            None,
        )
        if catalog is None:
            return {
                "status": "rejected",
                "message": "The recipe result item is missing from the item catalog.",
            }
        count = max(1, int(process.get("quantity", 1)))
        description = str(catalog.get("description") or "").strip()
        fallback_description = f"Crafted {catalog['name']}."
        if description in {"", str(recipe.get("notes") or "").strip(), fallback_description,
                           f"Made by crafting {recipe['name']}."}:
            description = str(recipe.get("result_item_description") or "").strip() or fallback_description
        self.add_inventory_item(
            name=str(catalog["name"]),
            category=str(catalog.get("category", "Consumable")),
            quantity=count,
            description=description,
            value_base_units=max(0, int(catalog.get("value_base_units", 0) or 0)),
            metadata={"item_uuid": result_uuid, "quantity_unit": "each"},
        )
        return {
            "status": "completed",
            "message": f"Crafted {count} × {catalog['name']}.",
            "recipe_id": str(recipe.get("id", "")),
        }

    def get_magic_configuration(self) -> dict[str, Any]:
        """Returns the normalized casting configuration for this save."""

        return normalize_magic_setup(self.get_setting("magic.configuration", {}))

    def set_magic_configuration(self, raw_magic: Any) -> dict[str, Any]:
        """Stores magic configuration and rebuilds its initial resource pools."""

        magic = normalize_magic_setup(raw_magic)
        self.set_setting("magic.configuration", magic)
        specs = magic_resource_specs(magic)
        with self._connect() as connection:
            connection.execute("DELETE FROM magic_resource_pools")
            for pool in specs:
                connection.execute(
                    """
                    INSERT INTO magic_resource_pools (
                        pool_id, name, resource_type, tier, current_amount,
                        maximum_amount, recovery_rule
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        pool["pool_id"], pool["name"], pool["resource_type"],
                        pool["tier"], pool["current_amount"],
                        pool["maximum_amount"], pool["recovery_rule"],
                    ),
                )
        return magic

    def upsert_spell_catalog(
        self,
        *,
        name: str,
        spell_id: str = "",
        tier: int = 0,
        school: str = "",
        description: str = "",
        casting_time: str = "Action",
        range: str = "",
        duration: str = "",
        requirements: str = "",
        mana_cost: int = 0,
        metadata: dict[str, Any] | None = None,
        prepared: bool = True,
    ) -> dict[str, Any] | None:
        """Creates or updates one authoritative spell definition."""

        del prepared
        clean_name = name.strip()
        if not clean_name:
            return None
        clean_tier = max(0, min(9, _safe_int(tier, default=0)))
        clean_cost = max(0, _safe_int(mana_cost, default=0))
        timestamp = datetime.now().isoformat(timespec="seconds")
        with self._connect() as connection:
            existing = connection.execute(
                "SELECT spell_id, created_at FROM spell_catalog WHERE name = ? COLLATE NOCASE",
                (clean_name,),
            ).fetchone()
            clean_id = (
                str(existing["spell_id"])
                if existing is not None
                else (spell_id.strip() or f"spell_{uuid.uuid4().hex}")
            )
            created_at = timestamp if existing is None else str(existing["created_at"])
            connection.execute(
                """
                INSERT INTO spell_catalog (
                    spell_id, name, tier, school, description, casting_time,
                    range_text, duration, requirements, mana_cost, metadata_json,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(spell_id) DO UPDATE SET
                    name = excluded.name,
                    tier = excluded.tier,
                    school = excluded.school,
                    description = excluded.description,
                    casting_time = excluded.casting_time,
                    range_text = excluded.range_text,
                    duration = excluded.duration,
                    requirements = excluded.requirements,
                    mana_cost = excluded.mana_cost,
                    metadata_json = excluded.metadata_json,
                    updated_at = excluded.updated_at
                """,
                (
                    clean_id, clean_name, clean_tier, school.strip(),
                    description.strip(), casting_time.strip() or "Action",
                    range.strip(), duration.strip(), requirements.strip(), clean_cost,
                    _encode_json_dict(metadata or {}), created_at, timestamp,
                ),
            )
        return self.get_spell(clean_id)

    def get_spell(self, spell_id: str) -> dict[str, Any] | None:
        """Reads a spell definition by hidden durable identifier."""

        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM spell_catalog WHERE spell_id = ?", (spell_id.strip(),)
            ).fetchone()
        return None if row is None else _spell_row_to_dict(row)

    def learn_character_spell(
        self,
        spell_id: str,
        *,
        prepared: bool = True,
        source: str = "",
    ) -> dict[str, Any] | None:
        """Marks one catalog spell as known by the player character."""

        spell = self.get_spell(spell_id)
        if spell is None:
            return None
        timestamp = datetime.now().isoformat(timespec="seconds")
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO character_spells (
                    spell_id, known, prepared, favorite, source, learned_at
                ) VALUES (?, 1, ?, 0, ?, ?)
                ON CONFLICT(spell_id) DO UPDATE SET
                    known = 1,
                    prepared = excluded.prepared,
                    source = CASE WHEN excluded.source != '' THEN excluded.source ELSE source END
                """,
                (spell_id, int(prepared), source.strip(), timestamp),
            )
        return next(
            (entry for entry in self.list_character_spells() if entry["spell_id"] == spell_id),
            None,
        )

    def set_character_spell_prepared(self, spell_id: str, prepared: bool) -> bool:
        """Changes the player's preparation marker for a known spell."""

        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE character_spells SET prepared = ? WHERE spell_id = ? AND known = 1",
                (int(prepared), spell_id.strip()),
            )
        return cursor.rowcount > 0

    def list_character_spells(self) -> list[dict[str, Any]]:
        """Lists player-known spells with their complete catalog definitions."""

        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT sc.*, cs.known, cs.prepared, cs.favorite, cs.source, cs.learned_at
                FROM character_spells cs
                JOIN spell_catalog sc ON sc.spell_id = cs.spell_id
                WHERE cs.known = 1
                ORDER BY sc.tier, sc.name COLLATE NOCASE
                """
            ).fetchall()
        return [_character_spell_row_to_dict(row) for row in rows]

    def learn_starting_spells(
        self,
        raw_spells: Any,
        *,
        source: str,
    ) -> list[dict[str, Any]]:
        """Stores complete starting spells and grants them to the player."""

        magic = normalize_magic_setup(
            {
                "world_contains_magic": True,
                "player_magic_enabled": True,
                "starting_spells_mode": "advanced",
                "starting_spells": raw_spells,
            }
        )
        learned_spells: list[dict[str, Any]] = []
        for spell in magic["starting_spells"]:
            stored_spell = self.upsert_spell_catalog(
                spell_id=str(spell.get("spell_id", "")),
                name=str(spell.get("name", "")),
                tier=_safe_int(spell.get("tier"), default=0),
                school=str(spell.get("school", "")),
                description=str(spell.get("description", "")),
                casting_time=str(spell.get("casting_time", "Action")),
                range=str(spell.get("range", "")),
                duration=str(spell.get("duration", "")),
                requirements=str(spell.get("requirements", "")),
                mana_cost=_safe_int(spell.get("mana_cost"), default=0),
                prepared=bool(spell.get("prepared", True)),
            )
            if stored_spell is None:
                continue
            learned = self.learn_character_spell(
                str(stored_spell["spell_id"]),
                prepared=bool(spell.get("prepared", True)),
                source=source,
            )
            if learned is not None:
                learned_spells.append(learned)
        return learned_spells

    def list_magic_resource_pools(self) -> list[dict[str, Any]]:
        """Lists the current deterministic magic resources."""

        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM magic_resource_pools ORDER BY tier, name COLLATE NOCASE"
            ).fetchall()
        return [dict(row) for row in rows]

    def cast_character_spell(
        self,
        spell_id: str,
        *,
        cast_tier: int | None = None,
        target: str = "",
        message_id: str = "",
    ) -> dict[str, Any]:
        """Validates and records one player-authorized cast, consuming resources."""

        magic = self.get_magic_configuration()
        spell = next(
            (row for row in self.list_character_spells() if row["spell_id"] == spell_id),
            None,
        )
        if not magic["enabled"]:
            return {"status": "rejected", "message": "Magic is disabled for this save."}
        if spell is None:
            return {"status": "rejected", "message": "The player does not know that spell."}
        selected_tier = max(int(spell["tier"]), _safe_int(cast_tier, default=int(spell["tier"])))
        selected_tier = min(9, selected_tier)
        pool_id = ""
        amount_spent = 0
        mode = str(magic["casting_mode"])

        with self._connect() as connection:
            if mode == "mana":
                pool_id = "mana"
                amount_spent = max(0, int(spell["mana_cost"]))
            elif mode == "tiered" and selected_tier > 0:
                pool_id = f"tier_{selected_tier}"
                amount_spent = 1

            if pool_id:
                pool = connection.execute(
                    "SELECT current_amount FROM magic_resource_pools WHERE pool_id = ?",
                    (pool_id,),
                ).fetchone()
                if pool is None or int(pool["current_amount"]) < amount_spent:
                    return {
                        "status": "rejected",
                        "message": "The required magic resource is not available.",
                    }
                connection.execute(
                    "UPDATE magic_resource_pools SET current_amount = current_amount - ? WHERE pool_id = ?",
                    (amount_spent, pool_id),
                )

            timestamp = datetime.now().isoformat(timespec="seconds")
            cursor = connection.execute(
                """
                INSERT INTO spell_cast_history (
                    spell_id, cast_tier, pool_id, amount_spent, target,
                    status, message_id, cast_at
                ) VALUES (?, ?, ?, ?, ?, 'cast', ?, ?)
                """,
                (
                    spell_id, selected_tier, pool_id, amount_spent,
                    target.strip(), message_id.strip(), timestamp,
                ),
            )

        return {
            "status": "cast",
            "message": f"Cast {spell['name']}.",
            "cast_id": int(cursor.lastrowid or 0),
            "spell_id": spell_id,
            "spell_name": spell["name"],
            "cast_tier": selected_tier,
            "pool_id": pool_id,
            "amount_spent": amount_spent,
        }

    def list_spell_cast_history(self, limit: int = 50) -> list[dict[str, Any]]:
        """Lists recent spell casts with player-facing spell names."""

        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT sch.*, sc.name AS spell_name
                FROM spell_cast_history sch
                LEFT JOIN spell_catalog sc ON sc.spell_id = sch.spell_id
                ORDER BY sch.id DESC LIMIT ?
                """,
                (max(1, limit),),
            ).fetchall()
        return [dict(row) for row in rows]

    def record_magic_advancement(
        self,
        *,
        category: str,
        reason: str,
        significance: str = "meaningful",
        spell_id: str = "",
        source: str = "",
        message_id: str | None = None,
    ) -> dict[str, Any]:
        """Records one validated, narratively meaningful magic-development entry."""

        magic = self.get_magic_configuration()
        if not magic["world_contains_magic"]:
            return {
                "status": "rejected",
                "message": "Magic advancement cannot occur in a world without magic.",
            }
        clean_category = normalize_magic_advancement_category(category)
        if not clean_category:
            return {"status": "rejected", "message": "Unsupported magic advancement category."}
        clean_reason = str(reason or "").strip()[:500]
        if not clean_reason:
            return {"status": "rejected", "message": "Magic advancement requires a reason."}
        clean_significance = normalize_magic_advancement_significance(significance)
        clean_spell_id = str(spell_id or "").strip()
        clean_source = str(source or "").strip()[:160]
        resolved_message_id = self._resolve_message_id(message_id)

        if clean_spell_id and self.get_spell(clean_spell_id) is None:
            return {"status": "rejected", "message": "Referenced magic-advancement spell does not exist."}

        with self._connect() as connection:
            if clean_category == "meaningful_cast":
                if not clean_spell_id:
                    return {
                        "status": "rejected",
                        "message": "Meaningful casting advancement requires an exact spell_id.",
                    }
                cast = connection.execute(
                    """
                    SELECT 1 FROM spell_cast_history
                    WHERE message_id = ? AND spell_id = ? AND status = 'cast'
                    LIMIT 1
                    """,
                    (resolved_message_id, clean_spell_id),
                ).fetchone()
                if cast is None:
                    return {
                        "status": "rejected",
                        "message": (
                            "Meaningful casting advancement requires that exact spell "
                            "to have been cast in the current response."
                        ),
                    }

            dedupe_material = "\x1f".join(
                (
                    resolved_message_id,
                    clean_category,
                    clean_spell_id,
                    clean_reason.casefold(),
                )
            )
            dedupe_key = uuid.uuid5(uuid.NAMESPACE_URL, dedupe_material).hex
            existing = connection.execute(
                "SELECT * FROM magic_advancement_history WHERE dedupe_key = ?",
                (dedupe_key,),
            ).fetchone()
            if existing is not None:
                return {
                    "status": "duplicate",
                    "message": "That magic advancement is already recorded for this response.",
                    "entry": dict(existing),
                }

            advancement_id = f"magic_adv_{uuid.uuid4().hex}"
            timestamp = datetime.now().isoformat(timespec="seconds")
            elapsed_minutes = self.get_current_calendar_minute()
            connection.execute(
                """
                INSERT INTO magic_advancement_history (
                    advancement_id, category, significance, reason, spell_id,
                    source, message_id, elapsed_minutes, dedupe_key, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    advancement_id,
                    clean_category,
                    clean_significance,
                    clean_reason,
                    clean_spell_id,
                    clean_source,
                    resolved_message_id,
                    elapsed_minutes,
                    dedupe_key,
                    timestamp,
                ),
            )
            row = connection.execute(
                "SELECT * FROM magic_advancement_history WHERE advancement_id = ?",
                (advancement_id,),
            ).fetchone()

        return {
            "status": "recorded",
            "message": "Recorded meaningful magic advancement.",
            "entry": dict(row) if row is not None else {},
        }

    def list_magic_advancement_history(self, limit: int = 50) -> list[dict[str, Any]]:
        """Lists the newest durable magic-development records first."""

        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT advancement_id, category, significance, reason, spell_id,
                       source, message_id, elapsed_minutes, created_at
                FROM magic_advancement_history
                ORDER BY created_at DESC, rowid DESC
                LIMIT ?
                """,
                (max(1, int(limit)),),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_magic_advancement_summary(self) -> dict[str, Any]:
        """Builds compact authoritative counts and lasting milestone evidence."""

        with self._connect() as connection:
            total_row = connection.execute(
                "SELECT COUNT(*) AS total FROM magic_advancement_history"
            ).fetchone()
            category_rows = connection.execute(
                """
                SELECT category, COUNT(*) AS count
                FROM magic_advancement_history
                GROUP BY category ORDER BY category
                """
            ).fetchall()
            milestone_rows = connection.execute(
                """
                SELECT advancement_id, category, significance, reason, spell_id,
                       source, message_id, elapsed_minutes, created_at
                FROM magic_advancement_history
                WHERE significance = 'milestone'
                ORDER BY created_at DESC, rowid DESC
                LIMIT 10
                """
            ).fetchall()
        return {
            "total_meaningful_advancements": int(total_row["total"] if total_row else 0),
            "counts_by_category": {
                str(row["category"]): int(row["count"]) for row in category_rows
            },
            "important_milestones": [dict(row) for row in milestone_rows],
        }

    def upsert_active_magic_effect(
        self,
        *,
        name: str,
        effect_id: str = "",
        spell_id: str = "",
        target: str = "",
        description: str = "",
        start_elapsed_minutes: int = -1,
        end_elapsed_minutes: int = -1,
        requires_concentration: bool = False,
        active: bool = True,
    ) -> dict[str, Any] | None:
        """Creates or updates a currently tracked magical effect."""

        clean_name = name.strip()
        if not clean_name:
            return None
        clean_id = effect_id.strip() or f"effect_{uuid.uuid4().hex}"
        timestamp = datetime.now().isoformat(timespec="seconds")
        with self._connect() as connection:
            existing = connection.execute(
                "SELECT created_at FROM active_magic_effects WHERE effect_id = ?",
                (clean_id,),
            ).fetchone()
            created_at = timestamp if existing is None else str(existing["created_at"])
            connection.execute(
                """
                INSERT INTO active_magic_effects (
                    effect_id, spell_id, name, target, description,
                    start_elapsed_minutes, end_elapsed_minutes,
                    requires_concentration, active, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(effect_id) DO UPDATE SET
                    spell_id = excluded.spell_id,
                    name = excluded.name,
                    target = excluded.target,
                    description = excluded.description,
                    start_elapsed_minutes = excluded.start_elapsed_minutes,
                    end_elapsed_minutes = excluded.end_elapsed_minutes,
                    requires_concentration = excluded.requires_concentration,
                    active = excluded.active,
                    updated_at = excluded.updated_at
                """,
                (
                    clean_id, spell_id.strip(), clean_name, target.strip(),
                    description.strip(), _safe_int(start_elapsed_minutes, default=-1),
                    _safe_int(end_elapsed_minutes, default=-1),
                    int(requires_concentration), int(active), created_at, timestamp,
                ),
            )
        return next(
            (effect for effect in self.list_active_magic_effects(False) if effect["effect_id"] == clean_id),
            None,
        )

    def list_active_magic_effects(self, active_only: bool = True) -> list[dict[str, Any]]:
        """Lists tracked magical effects."""

        query = "SELECT * FROM active_magic_effects"
        parameters: tuple[Any, ...] = ()
        if active_only:
            query += " WHERE active = 1"
        query += " ORDER BY updated_at DESC, name COLLATE NOCASE"
        with self._connect() as connection:
            rows = connection.execute(query, parameters).fetchall()
        return [dict(row) for row in rows]

    def upsert_skill(self, name: str, description: str, level: int, attribute: str | None = None, default_image: str | None = None) -> None:
        """
        Creates or updates a player skill.

        Args:
            name: Skill name.
            description: Skill description.
            level: Skill level from 1 to 5.
            attribute: Default related stat; omitted updates retain the saved value.
        """

        clean_name = name.strip()

        if not clean_name:
            LOGGER.error("Attempted to upsert skill with blank name.")
            return

        clean_level = clamp_skill_level(level)
        bonus = bonus_for_level(clean_level)
        existing_skill = self.get_skill(clean_name) or {}
        default_image = valid_default_image(default_image if default_image is not None else existing_skill.get("default_image"), "skills")
        related_stat = skill_attribute(
            attribute or existing_skill.get("attribute"), clean_name
        )

        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO skills (name, description, level, xp, bonus, attribute, default_image)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(name) DO UPDATE SET
                    description = excluded.description,
                    attribute = excluded.attribute,
                    default_image = excluded.default_image,
                    level = MAX(skills.level, excluded.level),
                    bonus = MAX(skills.bonus, excluded.bonus),
                    xp = MAX(skills.xp, excluded.xp)
                """,
                (clean_name, description.strip(), clean_level, XP_THRESHOLDS_BY_LEVEL[clean_level], bonus,
                 related_stat, default_image),
            )

        self.append_history("skill", f"Skill updated: {clean_name} Level {clean_level}.")

    def replace_skills(self, skills: list[dict[str, Any]]) -> None:
        """
        Replaces the player's starting skill list.

        This is intended for new-game synthesis, where AI-finalized skill names and
        descriptions should replace wizard placeholders instead of being appended.
        """

        clean_skills: list[dict[str, Any]] = []
        seen_names: set[str] = set()

        for raw_skill in skills:
            if not isinstance(raw_skill, dict):
                continue

            name = str(raw_skill.get("name", "")).strip()
            description = str(raw_skill.get("description", "")).strip()

            try:
                level = int(raw_skill.get("level", 0))
            except (TypeError, ValueError):
                level = 0

            if not name or not description or level <= 0:
                continue

            if name.casefold() in seen_names:
                LOGGER.warning("Skipped duplicate skill during replace_skills: %s", name)
                continue

            clean_level = clamp_skill_level(level)
            clean_skills.append(
                {
                    "name": name,
                    "description": description,
                    "level": clean_level,
                    "bonus": bonus_for_level(clean_level),
                    "attribute": skill_attribute(raw_skill.get("attribute"), name),
                    "default_image": valid_default_image(raw_skill.get("default_image"), "skills"),
                }
            )
            seen_names.add(name.casefold())

        if not clean_skills:
            LOGGER.warning("Skipped replace_skills because no valid skills were provided.")
            return

        with self._connect() as connection:
            connection.execute("DELETE FROM skills")
            connection.executemany(
                """
                INSERT INTO skills (name, description, level, xp, bonus, attribute, default_image)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        skill["name"],
                        skill["description"],
                        skill["level"],
                        XP_THRESHOLDS_BY_LEVEL[skill["level"]],
                        skill["bonus"],
                        skill["attribute"],
                        skill["default_image"],
                    )
                    for skill in clean_skills
                ],
            )

        self.append_history("skill", "Starting skills finalized.")

    def add_skill_xp(self, name: str, xp_amount: int) -> dict[str, Any] | None:
        """
        Adds XP to a skill and levels it up if thresholds are met.

        Args:
            name: Skill name.
            xp_amount: XP to add.

        Returns:
            Updated skill dictionary, or None when missing or already at max level.
        """

        clean_name = name.strip()

        if not clean_name:
            LOGGER.error("Attempted to add XP to blank skill name.")
            return None

        if xp_amount <= 0:
            LOGGER.warning("Ignored non-positive XP amount '%s' for %s.", xp_amount, clean_name)
            return None

        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT name, description, level, xp
                FROM skills
                WHERE name = ?
                """,
                (clean_name,),
            ).fetchone()

            if row is None:
                LOGGER.warning("Attempted to add XP to missing skill: %s", clean_name)
                return None

            current_level = int(row["level"])
            if current_level >= MAX_SKILL_LEVEL:
                return None
            new_xp = int(row["xp"]) + xp_amount
            new_level = level_for_xp(current_level, new_xp)
            new_bonus = bonus_for_level(new_level)

            connection.execute(
                """
                UPDATE skills
                SET xp = ?, level = ?, bonus = ?
                WHERE name = ?
                """,
                (new_xp, new_level, new_bonus, clean_name),
            )

        self.append_history(
            "skill",
            f"Added {xp_amount} XP to {clean_name}. Level {new_level}, bonus +{new_bonus}.",
        )
        return self.get_skill(clean_name)

    def get_skill(self, name: str) -> dict[str, Any] | None:
        """
        Reads one skill by name.

        Args:
            name: Skill name.

        Returns:
            Skill dictionary or None.
        """

        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT id, name, description, level, xp, bonus, attribute, default_image
                FROM skills
                WHERE name = ?
                """,
                (name.strip(),),
            ).fetchone()

        if row is None:
            return None

        return dict(row)

    def list_skills(self) -> list[dict[str, Any]]:
        """
        Reads all player skills.

        Returns:
            List of skill dictionaries.
        """

        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT id, name, description, level, xp, bonus, attribute, default_image
                FROM skills
                ORDER BY name COLLATE NOCASE
                """
            ).fetchall()

        return [dict(row) for row in rows]



    def upsert_npc(
        self,
        *,
        name: str,
        npc_id: str = "",
        display_name: str = "",
        role: str = "",
        location: str = "",
        public_description: str = "",
        player_facing_information: str = "",
        gender_identity: str = "",
        age: str = "",
        species: str = "",
        knowledge_scope: list[str] | None = None,
        known_facts: list[str] | None = None,
        disposition: str = "",
    ) -> dict[str, Any] | None:
        """
        Creates or updates an NPC memory profile.

        Args:
            name: Internal canonical NPC name. This may be hidden from the player.
            npc_id: Stable NPC identifier. Generated from name/role/location if blank.
            display_name: Player-visible name label for the NPCs tab.
            role: Internal role, job, or scene function. This may be hidden from the player.
            location: Usual or last-known location.
            public_description: Observable public description.
            player_facing_information: Player-safe information for the NPCs tab.
            gender_identity: Player-visible gender identity, when established.
            age: Player-visible age or age description, when established.
            species: Player-visible species, when established.
            knowledge_scope: Plain-language topics this NPC can plausibly know.
            known_facts: Specific facts this NPC has learned.
            disposition: Current broad attitude toward the player.

        Returns:
            Stored NPC dictionary, or None when name is blank.
        """

        clean_name = name.strip()

        if not clean_name:
            LOGGER.warning("Skipped NPC upsert with blank name.")
            return None

        clean_role = role.strip()
        clean_location = location.strip()
        requested_display_name = display_name.strip()
        clean_display_name = requested_display_name or _fallback_npc_display_name(
            clean_name,
            clean_role,
        )
        clean_public_description = public_description.strip()
        clean_player_facing_information = (
            player_facing_information.strip()
            or clean_public_description
            or clean_role
        )
        clean_gender_identity = gender_identity.strip()
        clean_age = age.strip()
        clean_species = species.strip()
        explicit_npc_id = npc_id.strip()
        clean_npc_id = explicit_npc_id or _npc_id_from_parts(
            clean_name,
            clean_role,
            clean_location,
        )
        timestamp = datetime.now().isoformat(timespec="seconds")

        with self._connect() as connection:
            existing = connection.execute(
                """
                SELECT knowledge_scope_json, known_facts_json
                FROM npcs
                WHERE id = ?
                """,
                (clean_npc_id,),
            ).fetchone()

            if existing is None:
                matching_npc = self._find_matching_npc_for_upsert(
                    connection,
                    name=clean_name,
                    display_name=clean_display_name,
                    role=clean_role,
                    location=clean_location,
                )

                if matching_npc is not None:
                    clean_npc_id = str(matching_npc["id"])
                    clean_name = str(matching_npc["name"]) or clean_name
                    existing = matching_npc

            if existing is None:
                merged_knowledge_scope = _clean_string_list(knowledge_scope or [])
                merged_known_facts = _clean_string_list(known_facts or [])
                created_at = timestamp
            else:
                merged_knowledge_scope = _merge_string_lists(
                    _decode_string_list(existing["knowledge_scope_json"], "npc knowledge scope"),
                    knowledge_scope or [],
                )
                merged_known_facts = _merge_string_lists(
                    _decode_string_list(existing["known_facts_json"], "npc known facts"),
                    known_facts or [],
                )
                created_at = connection.execute(
                    "SELECT created_at FROM npcs WHERE id = ?",
                    (clean_npc_id,),
                ).fetchone()["created_at"]

            connection.execute(
                """
                INSERT INTO npcs (
                    id,
                    name,
                    display_name,
                    role,
                    location,
                    public_description,
                    player_facing_information,
                    gender_identity,
                    age,
                    species,
                    knowledge_scope_json,
                    known_facts_json,
                    disposition,
                    created_at,
                    updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name = excluded.name,
                    display_name = CASE
                        WHEN ? != '' THEN excluded.display_name
                        ELSE npcs.display_name
                    END,
                    role = CASE
                        WHEN excluded.role != '' THEN excluded.role
                        ELSE npcs.role
                    END,
                    location = CASE
                        WHEN excluded.location != '' THEN excluded.location
                        ELSE npcs.location
                    END,
                    public_description = CASE
                        WHEN excluded.public_description != '' THEN excluded.public_description
                        ELSE npcs.public_description
                    END,
                    player_facing_information = CASE
                        WHEN excluded.player_facing_information != '' THEN excluded.player_facing_information
                        ELSE npcs.player_facing_information
                    END,
                    gender_identity = CASE
                        WHEN excluded.gender_identity != '' THEN excluded.gender_identity
                        ELSE npcs.gender_identity
                    END,
                    age = CASE
                        WHEN excluded.age != '' THEN excluded.age
                        ELSE npcs.age
                    END,
                    species = CASE
                        WHEN excluded.species != '' THEN excluded.species
                        ELSE npcs.species
                    END,
                    knowledge_scope_json = excluded.knowledge_scope_json,
                    known_facts_json = excluded.known_facts_json,
                    disposition = CASE
                        WHEN excluded.disposition != '' THEN excluded.disposition
                        ELSE npcs.disposition
                    END,
                    updated_at = excluded.updated_at
                """,
                (
                    clean_npc_id,
                    clean_name,
                    clean_display_name,
                    clean_role,
                    clean_location,
                    clean_public_description,
                    clean_player_facing_information,
                    clean_gender_identity,
                    clean_age,
                    clean_species,
                    _encode_string_list(merged_knowledge_scope),
                    _encode_string_list(merged_known_facts),
                    disposition.strip(),
                    created_at,
                    timestamp,
                    requested_display_name,
                ),
            )

        return self.get_npc(clean_npc_id)

    def _find_matching_npc_for_upsert(
        self,
        connection: sqlite3.Connection,
        *,
        name: str,
        display_name: str,
        role: str,
        location: str,
    ) -> sqlite3.Row | None:
        """Finds an existing NPC when Gemini changes its internal identifier."""

        clean_location = location.casefold()

        if not clean_location:
            return None

        rows = connection.execute(
            """
            SELECT
                id,
                name,
                display_name,
                role,
                location,
                public_description,
                player_facing_information,
                knowledge_scope_json,
                known_facts_json,
                disposition,
                created_at,
                updated_at
            FROM npcs
            WHERE lower(location) = lower(?)
            """,
            (location,),
        ).fetchall()

        scored_rows: list[tuple[int, sqlite3.Row]] = []

        for row in rows:
            score = _npc_match_score(
                name=name,
                display_name=display_name,
                role=role,
                location=location,
                existing_name=str(row["name"]),
                existing_display_name=str(row["display_name"]),
                existing_role=str(row["role"]),
                existing_location=str(row["location"]),
            )

            if score >= 8:
                scored_rows.append((score, row))

        if not scored_rows:
            return None

        scored_rows.sort(
            key=lambda item: (
                item[0],
                str(item[1]["updated_at"]),
                str(item[1]["id"]),
            ),
            reverse=True,
        )

        if len(scored_rows) > 1 and scored_rows[0][0] == scored_rows[1][0]:
            LOGGER.info(
                "Skipped ambiguous NPC identity merge for name=%r role=%r location=%r.",
                name,
                role,
                location,
            )
            return None

        LOGGER.info(
            "Resolved NPC upsert %r at %r to existing npc_id %r.",
            name,
            location,
            scored_rows[0][1]["id"],
        )
        return scored_rows[0][1]

    def add_npc_knowledge(
        self,
        *,
        npc_id: str = "",
        name: str = "",
        facts: list[str],
        role: str = "",
        location: str = "",
    ) -> dict[str, Any] | None:
        """
        Adds one or more known facts to an NPC profile.

        Args:
            npc_id: Stable NPC identifier.
            name: NPC display name, used to create a minimal profile if needed.
            facts: Facts the NPC plausibly learned.
            role: Optional role when creating a minimal profile.
            location: Optional location when creating a minimal profile.

        Returns:
            Updated NPC dictionary, or None when the NPC cannot be resolved.
        """

        clean_facts = _clean_string_list(facts)

        if not clean_facts:
            LOGGER.warning("Skipped NPC knowledge update with no facts.")
            return None

        clean_npc_id = npc_id.strip()
        npc = self.get_npc(clean_npc_id) if clean_npc_id else None

        if npc is None and name.strip():
            npc = self.get_npc_by_name(name.strip())

        if npc is None and name.strip():
            npc = self.upsert_npc(
                npc_id=clean_npc_id,
                name=name.strip(),
                role=role,
                location=location,
            )

        if npc is None:
            LOGGER.warning("Skipped NPC knowledge update for unknown NPC.")
            return None

        updated_facts = _merge_string_lists(npc.get("known_facts", []), clean_facts)
        return self.upsert_npc(
            npc_id=str(npc["npc_id"]),
            name=str(npc["name"]),
            display_name=str(npc.get("display_name", "")),
            role=str(npc.get("role", "")),
            location=str(npc.get("location", "")),
            public_description=str(npc.get("public_description", "")),
            player_facing_information=str(npc.get("player_facing_information", "")),
            gender_identity=str(npc.get("gender_identity", "")),
            age=str(npc.get("age", "")),
            species=str(npc.get("species", "")),
            knowledge_scope=list(npc.get("knowledge_scope", [])),
            known_facts=updated_facts,
            disposition=str(npc.get("disposition", "")),
        )

    def get_npc(self, npc_id: str) -> dict[str, Any] | None:
        """
        Reads one NPC by stable identifier.

        Args:
            npc_id: Stable NPC identifier.

        Returns:
            NPC dictionary, or None when not found.
        """

        clean_npc_id = npc_id.strip()

        if not clean_npc_id:
            return None

        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT
                    id,
                    name,
                    display_name,
                    role,
                    location,
                    public_description,
                    player_facing_information,
                    gender_identity,
                    age,
                    species,
                    knowledge_scope_json,
                    known_facts_json,
                    disposition,
                    created_at,
                    updated_at
                FROM npcs
                WHERE id = ?
                """,
                (clean_npc_id,),
            ).fetchone()

        if row is None:
            return None

        return _npc_row_to_dict(row)

    def set_active_merchant_npc(self, npc_id: str | None) -> None:
        """Sets the transient NPC whose merchant interface is currently open."""

        self.set_setting("merchant.active_npc_id", str(npc_id or "").strip())

    def get_active_merchant_npc_id(self) -> str:
        """Returns the current merchant conversation target, if any."""

        return str(self.get_setting("merchant.active_npc_id", "") or "").strip()

    def upsert_merchant_profile(
        self, npc_id: str, *, can_sell: bool = True, can_buy: bool = True
    ) -> dict[str, Any] | None:
        """Creates or updates one NPC's merchant capabilities."""

        clean_id = str(npc_id).strip()
        if not clean_id or self.get_npc(clean_id) is None:
            return None
        timestamp = datetime.now().isoformat(timespec="seconds")
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO merchant_profiles (npc_id, can_sell, can_buy, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(npc_id) DO UPDATE SET
                    can_sell = excluded.can_sell, can_buy = excluded.can_buy,
                    updated_at = excluded.updated_at
                """,
                (clean_id, int(can_sell), int(can_buy), timestamp, timestamp),
            )
        return self.get_merchant_profile(clean_id)

    def get_merchant_profile(self, npc_id: str) -> dict[str, Any] | None:
        """Reads one merchant capability profile."""

        with self._connect() as connection:
            row = connection.execute(
                "SELECT npc_id, can_sell, can_buy FROM merchant_profiles WHERE npc_id = ?",
                (str(npc_id).strip(),),
            ).fetchone()
        if row is None:
            return None
        return {"npc_id": row["npc_id"], "can_sell": bool(row["can_sell"]), "can_buy": bool(row["can_buy"])}

    def upsert_merchant_stock(
        self, *, npc_id: str, item_id: str, quantity: int, unit_price_base_units: int,
        stock_id: str = "", item_name: str = ""
    ) -> dict[str, Any] | None:
        """Stores one deterministic item listing using a catalog item ID."""

        clean_npc = str(npc_id).strip()
        clean_item = str(item_id).strip()
        quantity = max(0, int(quantity))
        price = max(0, int(unit_price_base_units))
        with self._connect() as connection:
            npc = connection.execute("SELECT 1 FROM npcs WHERE id = ?", (clean_npc,)).fetchone()
            item = connection.execute("SELECT name FROM item_catalog WHERE id = ?", (clean_item,)).fetchone()
            if npc is None or item is None:
                return None
            clean_name = str(item_name).strip() or str(item["name"])
            clean_stock = str(stock_id).strip() or f"stock_{uuid.uuid4().hex}"
            timestamp = datetime.now().isoformat(timespec="seconds")
            connection.execute(
                """
                INSERT INTO merchant_stock
                    (stock_id, npc_id, item_id, item_name, quantity, unit_price_base_units, active, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)
                ON CONFLICT(stock_id) DO UPDATE SET
                    npc_id=excluded.npc_id, item_id=excluded.item_id, item_name=excluded.item_name,
                    quantity=excluded.quantity, unit_price_base_units=excluded.unit_price_base_units,
                    active=1, updated_at=excluded.updated_at
                """,
                (clean_stock, clean_npc, clean_item, clean_name, quantity, price, timestamp, timestamp),
            )
            row = connection.execute(
                "SELECT stock_id, npc_id, item_id, item_name, quantity, unit_price_base_units, active FROM merchant_stock WHERE stock_id = ?",
                (clean_stock,),
            ).fetchone()
        return dict(row) if row is not None else None

    def list_merchant_stock(self, npc_id: str) -> list[dict[str, Any]]:
        """Lists active deterministic goods offered by an NPC."""

        with self._connect() as connection:
            rows = connection.execute(
                "SELECT stock_id, npc_id, item_id, item_name, quantity, unit_price_base_units, active FROM merchant_stock WHERE npc_id = ? AND active = 1 ORDER BY item_name COLLATE NOCASE",
                (str(npc_id).strip(),),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_merchant_buy_offers(self, npc_id: str) -> list[dict[str, Any]]:
        """Lists active committed offers for items the NPC buys from the player."""

        with self._connect() as connection:
            rows = connection.execute(
                "SELECT offer_id, npc_id, item_id, item_name, unit_price_base_units, max_quantity, active FROM merchant_buy_offers WHERE npc_id = ? AND active = 1 ORDER BY item_name COLLATE NOCASE",
                (str(npc_id).strip(),),
            ).fetchall()
        return [dict(row) for row in rows]

    def upsert_merchant_buy_offer(
        self, *, npc_id: str, item_id: str, unit_price_base_units: int,
        max_quantity: int = 0, offer_id: str = "", item_name: str = ""
    ) -> dict[str, Any] | None:
        """Commits a validated offer before it is shown in the Merchant tab."""

        clean_npc, clean_item = str(npc_id).strip(), str(item_id).strip()
        with self._connect() as connection:
            npc = connection.execute("SELECT 1 FROM npcs WHERE id = ?", (clean_npc,)).fetchone()
            item = connection.execute("SELECT name FROM item_catalog WHERE id = ?", (clean_item,)).fetchone()
            if npc is None or item is None:
                return None
            clean_offer = str(offer_id).strip() or f"offer_{uuid.uuid4().hex}"
            timestamp = datetime.now().isoformat(timespec="seconds")
            connection.execute(
                """
                INSERT INTO merchant_buy_offers
                    (offer_id, npc_id, item_id, item_name, unit_price_base_units, max_quantity, active, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)
                ON CONFLICT(offer_id) DO UPDATE SET
                    npc_id=excluded.npc_id, item_id=excluded.item_id, item_name=excluded.item_name,
                    unit_price_base_units=excluded.unit_price_base_units, max_quantity=excluded.max_quantity,
                    active=1, updated_at=excluded.updated_at
                """,
                (clean_offer, clean_npc, clean_item, str(item_name).strip() or str(item["name"]),
                 max(0, int(unit_price_base_units)), max(0, int(max_quantity)), timestamp, timestamp),
            )
            row = connection.execute("SELECT * FROM merchant_buy_offers WHERE offer_id = ?", (clean_offer,)).fetchone()
        return dict(row) if row is not None else None

    def execute_merchant_transaction(
        self, *, transaction_id: str, npc_id: str, direction: str,
        reference_id: str, quantity: int
    ) -> dict[str, Any]:
        """Atomically applies one player buy or sell transaction."""

        direction = str(direction).strip().casefold()
        if direction not in {"buy", "sell"} or quantity <= 0:
            raise ValueError("Invalid merchant transaction.")
        with self.transaction() as connection:
            existing = connection.execute("SELECT * FROM merchant_transactions WHERE transaction_id = ?", (transaction_id,)).fetchone()
            if existing is not None:
                return dict(existing)
            table = "merchant_stock" if direction == "buy" else "merchant_buy_offers"
            id_column = "stock_id" if direction == "buy" else "offer_id"
            row = connection.execute(f"SELECT * FROM {table} WHERE {id_column} = ? AND npc_id = ? AND active = 1", (reference_id, npc_id)).fetchone()
            if row is None:
                raise ValueError("That merchant offer is no longer available.")
            if direction == "buy":
                if int(row["quantity"]) < quantity:
                    raise ValueError("The merchant does not have enough stock.")
                item = connection.execute("SELECT * FROM item_catalog WHERE id = ?", (row["item_id"],)).fetchone()
                if item is None:
                    raise ValueError("The catalog item no longer exists.")
                total = int(row["unit_price_base_units"]) * quantity
                balance = int(self._state_value_from_connection(connection, "currency.balance", "0") or 0)
                if balance < total:
                    raise ValueError("You do not have enough currency.")
                metadata = _decode_json_dict(item["metadata_json"], "merchant item metadata")
                metadata["storage_location"] = "actively_carried"
                connection.execute("UPDATE merchant_stock SET quantity = quantity - ?, updated_at = ? WHERE stock_id = ?", (quantity, datetime.now().isoformat(timespec="seconds"), reference_id))
                connection.execute("INSERT INTO game_state (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", ("currency.balance", str(balance - total)))
                existing_item = next((owned for owned in self.list_inventory_items() if owned["name"].casefold() == str(item["name"]).casefold()), None)
                if existing_item is not None and (existing_item["storage_location"] != "actively_carried" or "container" in existing_item["metadata"]):
                    raise ValueError("This item already has a separate stored instance; use a distinct item name.")
                self.add_inventory_item(str(item["name"]), str(item["category"]), quantity, str(item["description"]), int(item["value_base_units"]), metadata=metadata)
                item_name = str(item["name"])
            else:
                inventory = connection.execute("SELECT * FROM inventory_items WHERE name = ? COLLATE NOCASE ORDER BY id LIMIT 1", (row["item_name"],)).fetchone()
                if inventory is None or int(inventory["quantity"]) < quantity:
                    raise ValueError("You do not have enough of that item.")
                if str(inventory["id"]) not in {str(item["id"]) for item in self.list_accessible_inventory_items()}:
                    raise ValueError("That item is not currently accessible for sale.")
                inventory_metadata = _decode_json_dict(inventory["metadata_json"], "inventory metadata")
                contents = inventory_metadata.get("container", {}).get("contents", {})
                if contents.get("items") or contents.get("currency_base_units"):
                    raise ValueError("Empty the container before selling it.")
                total = int(row["unit_price_base_units"]) * quantity
                balance = int(self._state_value_from_connection(connection, "currency.balance", "0") or 0)
                new_quantity = int(inventory["quantity"]) - quantity
                self.remove_inventory_item(str(inventory["name"]), quantity)
                connection.execute("INSERT INTO game_state (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", ("currency.balance", str(balance + total)))
                item_name = str(inventory["name"])
            timestamp = datetime.now().isoformat(timespec="seconds")
            connection.execute("INSERT INTO merchant_transactions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (transaction_id, npc_id, direction, reference_id, str(row["item_id"]), item_name, quantity, int(row["unit_price_base_units"]), total, timestamp))
            result = connection.execute("SELECT * FROM merchant_transactions WHERE transaction_id = ?", (transaction_id,)).fetchone()
        self.append_history("merchant", f"Merchant {direction}: {quantity} x {item_name} for {total} base currency units.")
        return dict(result)

    @staticmethod
    def _state_value_from_connection(connection: sqlite3.Connection, key: str, default: str = "") -> str:
        row = connection.execute("SELECT value FROM game_state WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row is not None else default

    def get_npc_by_name(self, name: str) -> dict[str, Any] | None:
        """
        Reads one NPC by exact internal or display name.

        Args:
            name: NPC display name.

        Returns:
            NPC dictionary, or None when not found.
        """

        clean_name = name.strip()

        if not clean_name:
            return None

        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT
                    id,
                    name,
                    display_name,
                    role,
                    location,
                    public_description,
                    player_facing_information,
                    gender_identity,
                    age,
                    species,
                    knowledge_scope_json,
                    known_facts_json,
                    disposition,
                    created_at,
                    updated_at
                FROM npcs
                WHERE name = ? OR display_name = ?
                ORDER BY updated_at DESC
                LIMIT 1
                """,
                (clean_name, clean_name),
            ).fetchone()

        if row is None:
            return None

        return _npc_row_to_dict(row)

    def list_npcs(self, limit: int = 50) -> list[dict[str, Any]]:
        """
        Lists stored NPC profiles.

        Args:
            limit: Maximum NPCs to return.

        Returns:
            NPC dictionaries ordered by most recently updated first.
        """

        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT
                    id,
                    name,
                    display_name,
                    role,
                    location,
                    public_description,
                    player_facing_information,
                    gender_identity,
                    age,
                    species,
                    knowledge_scope_json,
                    known_facts_json,
                    disposition,
                    created_at,
                    updated_at
                FROM npcs
                ORDER BY updated_at DESC, name COLLATE NOCASE
                LIMIT ?
                """,
                (max(1, limit),),
            ).fetchall()

        return [_npc_row_to_dict(row) for row in rows]

    def list_player_visible_npcs(self, limit: int = 50) -> list[dict[str, Any]]:
        """
        Lists only NPC fields safe to display directly to the player.

        Args:
            limit: Maximum NPCs to return.

        Returns:
            Player-visible NPC dictionaries with no private knowledge fields.
        """

        visible_npcs: list[dict[str, Any]] = []

        for npc in _coalesce_npc_profiles(self.list_npcs(limit=limit)):
            description = str(npc.get("public_description") or "").strip()
            notes = str(
                npc.get("player_facing_information")
                or npc.get("public_description")
                or npc.get("role")
                or ""
            ).strip()

            visible_npcs.append(
                {
                    "id": npc["id"],
                    "display_name": (
                        npc.get("display_name")
                        or npc.get("name")
                        or "Unknown NPC"
                    ),
                    "description": description,
                    "gender_identity": npc.get("gender_identity", ""),
                    "age": npc.get("age", ""),
                    "species": npc.get("species", ""),
                    "location": npc["location"],
                    "notes": notes,
                }
            )

        return visible_npcs

    def upsert_party_member(self, npc_id: str, *, status: str | None = None, combat_style: str | None = None, skills: list[str] | None = None) -> dict[str, Any] | None:
        if self.get_npc(npc_id) is None:
            return None
        timestamp = datetime.now().isoformat(timespec="seconds")
        with self._connect() as connection:
            existing = connection.execute("SELECT * FROM party_members WHERE npc_id = ?", (npc_id,)).fetchone()
            connection.execute("""INSERT INTO party_members (npc_id, status, combat_style, skills_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(npc_id) DO UPDATE SET status=excluded.status,
                combat_style=excluded.combat_style, skills_json=excluded.skills_json, updated_at=excluded.updated_at""",
                (npc_id, status if status is not None else existing["status"] if existing else "Active",
                 combat_style if combat_style is not None else existing["combat_style"] if existing else "",
                 _encode_string_list(_clean_string_list(skills)) if skills is not None else existing["skills_json"] if existing else "[]",
                 timestamp, timestamp))
        return next((m for m in self.list_party_members() if m["npc_id"] == npc_id), None)

    def remove_party_member(self, npc_id: str) -> bool:
        """Removes party membership without deleting the canonical NPC profile."""

        clean_npc_id = npc_id.strip()
        if not clean_npc_id:
            return False
        with self._connect() as connection:
            cursor = connection.execute(
                "DELETE FROM party_members WHERE npc_id = ?",
                (clean_npc_id,),
            )
        return cursor.rowcount > 0

    def list_party_members(self) -> list[dict[str, Any]]:
        """Lists party-specific data joined to canonical player-visible NPC data."""

        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT
                    p.npc_id,
                    p.status,
                    p.combat_style,
                    p.skills_json,
                    p.created_at AS party_created_at,
                    p.updated_at AS party_updated_at,
                    n.name,
                    n.display_name,
                    n.role,
                    n.location,
                    n.public_description,
                    n.player_facing_information,
                    n.gender_identity,
                    n.age,
                    n.species,
                    n.knowledge_scope_json,
                    n.known_facts_json,
                    n.disposition,
                    n.created_at,
                    n.updated_at
                FROM party_members AS p
                JOIN npcs AS n ON n.id = p.npc_id
                ORDER BY n.display_name COLLATE NOCASE, n.name COLLATE NOCASE
                """
            ).fetchall()
        members = [_party_member_row_to_dict(row) for row in rows]
        for member in members:
            member["inventory"] = self.list_party_inventory_items(
                str(member.get("npc_id", ""))
            )
            member["equipment"] = [
                item
                for item in member["inventory"]
                if bool(item.get("equipped", False))
                or str(item.get("equipment_slot", "")).strip()
            ]
        return members

    def add_party_inventory_item(
        self,
        npc_id: str,
        name: str,
        category: str,
        quantity: int,
        description: str,
        value_base_units: int = 0,
        metadata: Any | None = None,
    ) -> None:
        """Adds an item to one current party member's dedicated inventory."""

        clean_npc_id = npc_id.strip()
        clean_name = name.strip()
        if not clean_npc_id or self.get_npc(clean_npc_id) is None:
            LOGGER.warning("Skipped party inventory add for unknown NPC %r.", npc_id)
            return
        with self._connect() as connection:
            party_exists = connection.execute(
                "SELECT 1 FROM party_members WHERE npc_id = ?",
                (clean_npc_id,),
            ).fetchone()
        if party_exists is None:
            LOGGER.warning("Skipped party inventory add for non-party NPC %r.", npc_id)
            return
        if not clean_name:
            LOGGER.warning("Skipped party inventory add with blank name.")
            return
        clean_quantity = max(1, _safe_int(quantity, default=1))
        raw_metadata = metadata if isinstance(metadata, dict) else {}
        clean_category = normalize_inventory_category(
            category,
            name=clean_name,
            description=description,
            item_type=str(raw_metadata.get("item_type", "")),
        )
        clean_metadata = normalize_item_metadata(
            raw_metadata,
            name=clean_name,
            category=clean_category,
            description=description,
        )
        clean_metadata["quantity_unit"] = _inventory_quantity_unit(raw_metadata)
        clean_metadata["storage_location"] = (
            _inventory_storage_location(raw_metadata)
            if "storage_location" in raw_metadata
            else "on_person"
        )
        clean_metadata["item_uuid"] = (
            str(raw_metadata.get("item_uuid", "")).strip() or str(uuid.uuid4())
        )
        equipped = _safe_bool(raw_metadata.get("equipped"), default=False)
        equipment_slot = str(
            raw_metadata.get("equipment_slot", raw_metadata.get("slot", "")) or ""
        ).strip()
        clean_value = max(0, _safe_int(value_base_units, default=0))

        with self._connect() as connection:
            existing = connection.execute(
                """
                SELECT id, category, quantity, description, value_base_units,
                       metadata_json, equipped, equipment_slot
                FROM party_inventory_items
                WHERE npc_id = ? AND name = ? COLLATE NOCASE
                ORDER BY id ASC
                LIMIT 1
                """,
                (clean_npc_id, clean_name),
            ).fetchone()
            if existing is None:
                connection.execute(
                    """
                    INSERT INTO party_inventory_items (
                        npc_id, name, category, quantity, equipped, equipment_slot,
                        storage_location, description, value_base_units, metadata_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        clean_npc_id,
                        clean_name,
                        clean_category,
                        clean_quantity,
                        int(equipped),
                        equipment_slot,
                        _inventory_storage_location(clean_metadata),
                        description.strip(),
                        clean_value,
                        _encode_json_dict(clean_metadata),
                    ),
                )
            else:
                connection.execute(
                    """
                    UPDATE party_inventory_items
                    SET category = ?, quantity = ?, equipped = ?, equipment_slot = ?,
                        storage_location = ?, description = ?, value_base_units = ?,
                        metadata_json = ?
                    WHERE id = ?
                    """,
                    (
                        clean_category or str(existing["category"]),
                        int(existing["quantity"]) + clean_quantity,
                        int(equipped or bool(existing["equipped"])),
                        equipment_slot or str(existing["equipment_slot"] or ""),
                        _inventory_storage_location(clean_metadata),
                        description.strip() or str(existing["description"]),
                        max(clean_value, int(existing["value_base_units"])),
                        _encode_json_dict(clean_metadata),
                        existing["id"],
                    ),
                )
            _upsert_item_catalog_entry(
                connection,
                name=clean_name,
                category=clean_category,
                description=description,
                value_base_units=clean_value,
                metadata=clean_metadata,
            )
        self.append_history(
            "inventory",
            f"Added {clean_quantity} x {clean_name} to party member {clean_npc_id}.",
        )

    def list_party_inventory_items(
        self,
        npc_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Lists dedicated inventory items for one party member or the whole party."""

        query = """
            SELECT id, npc_id, name, category, quantity, equipped, equipment_slot,
                   storage_location, description, value_base_units, metadata_json
            FROM party_inventory_items
        """
        parameters: tuple[Any, ...] = ()
        clean_npc_id = str(npc_id or "").strip()
        if clean_npc_id:
            query += " WHERE npc_id = ?"
            parameters = (clean_npc_id,)
        query += " ORDER BY npc_id COLLATE NOCASE, name COLLATE NOCASE"
        with self._connect() as connection:
            rows = connection.execute(query, parameters).fetchall()
        return [_party_inventory_row_to_dict(row) for row in rows]

    def remove_party_inventory_item(
        self,
        npc_id: str,
        name: str,
        quantity: int,
    ) -> None:
        """Removes or decreases an item in one party member's inventory."""

        clean_npc_id = npc_id.strip()
        clean_name = name.strip()
        clean_quantity = max(1, _safe_int(quantity, default=1))
        if not clean_npc_id or not clean_name:
            return
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT id, quantity FROM party_inventory_items
                WHERE npc_id = ? AND name = ? COLLATE NOCASE
                ORDER BY id ASC LIMIT 1
                """,
                (clean_npc_id, clean_name),
            ).fetchone()
            if row is None:
                LOGGER.warning(
                    "Attempted to remove missing party inventory item %s for %s.",
                    clean_name,
                    clean_npc_id,
                )
                return
            new_quantity = int(row["quantity"]) - clean_quantity
            if new_quantity > 0:
                connection.execute(
                    "UPDATE party_inventory_items SET quantity = ? WHERE id = ?",
                    (new_quantity, row["id"]),
                )
            else:
                connection.execute(
                    "DELETE FROM party_inventory_items WHERE id = ?",
                    (row["id"],),
                )
        self.append_history(
            "inventory",
            f"Removed {clean_quantity} x {clean_name} from party member {clean_npc_id}.",
        )

    def modify_party_inventory_item(
        self,
        *,
        npc_id: str,
        target_name: str,
        new_name: str | None = None,
        category: str | None = None,
        description: str | None = None,
        quantity: int | None = None,
        value_base_units: int | None = None,
        metadata: Any | None = None,
    ) -> None:
        """Modifies one item in a party member's dedicated inventory."""

        clean_npc_id = npc_id.strip()
        clean_target = target_name.strip()
        if not clean_npc_id or not clean_target:
            return
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT id, name, category, description, quantity, equipped,
                       equipment_slot, storage_location, value_base_units, metadata_json
                FROM party_inventory_items
                WHERE npc_id = ? AND name = ? COLLATE NOCASE
                ORDER BY id ASC LIMIT 1
                """,
                (clean_npc_id, clean_target),
            ).fetchone()
            if row is None:
                LOGGER.warning(
                    "Attempted to modify missing party inventory item %s for %s.",
                    clean_target,
                    clean_npc_id,
                )
                return
            updated_name = (
                new_name.strip() if isinstance(new_name, str) and new_name.strip()
                else str(row["name"])
            )
            updated_category = (
                category.strip() if isinstance(category, str) and category.strip()
                else str(row["category"])
            )
            updated_description = (
                description.strip()
                if isinstance(description, str) and description.strip()
                else str(row["description"])
            )
            updated_quantity = (
                max(1, int(quantity)) if quantity is not None and int(quantity) > 0
                else int(row["quantity"])
            )
            updated_value = (
                max(0, int(value_base_units))
                if value_base_units is not None and int(value_base_units) >= 0
                else int(row["value_base_units"])
            )
            existing_metadata = _decode_json_dict(
                row["metadata_json"], "party inventory item metadata"
            )
            updates = metadata if isinstance(metadata, dict) else {}
            merged_metadata = {**existing_metadata, **updates}
            normalized_metadata = normalize_item_metadata(
                merged_metadata,
                name=updated_name,
                category=updated_category,
                description=updated_description,
            )
            normalized_metadata["quantity_unit"] = _inventory_quantity_unit(merged_metadata)
            normalized_metadata["storage_location"] = (
                _inventory_storage_location(merged_metadata)
                if "storage_location" in merged_metadata
                else _clean_storage_location(row["storage_location"])
            )
            normalized_metadata["item_uuid"] = (
                str(merged_metadata.get("item_uuid", "")).strip() or str(uuid.uuid4())
            )
            equipped = _safe_bool(
                merged_metadata.get("equipped"),
                default=bool(row["equipped"]),
            )
            equipment_slot = str(
                merged_metadata.get(
                    "equipment_slot",
                    merged_metadata.get("slot", row["equipment_slot"]),
                )
                or ""
            ).strip()
            connection.execute(
                """
                UPDATE party_inventory_items
                SET name = ?, category = ?, quantity = ?, equipped = ?,
                    equipment_slot = ?, storage_location = ?, description = ?,
                    value_base_units = ?, metadata_json = ?
                WHERE id = ?
                """,
                (
                    updated_name,
                    updated_category,
                    updated_quantity,
                    int(equipped),
                    equipment_slot,
                    normalized_metadata["storage_location"],
                    updated_description,
                    updated_value,
                    _encode_json_dict(normalized_metadata),
                    row["id"],
                ),
            )
            _upsert_item_catalog_entry(
                connection,
                name=updated_name,
                category=updated_category,
                description=updated_description,
                value_base_units=updated_value,
                metadata=normalized_metadata,
            )
        self.append_history(
            "inventory",
            f"Modified {clean_target} for party member {clean_npc_id}.",
        )

    def list_relevant_npcs(
        self,
        *,
        location: str = "",
        query_text: str = "",
        limit: int = 8,
    ) -> list[dict[str, Any]]:
        """
        Lists NPCs likely relevant to the current story turn.

        Args:
            location: Current player location.
            query_text: Player command text.
            limit: Maximum NPCs to return.

        Returns:
            Relevant NPC dictionaries.
        """

        clean_location = location.strip().casefold()
        clean_query = query_text.strip().casefold()
        query_tokens = {
            token
            for token in re.split(r"[^a-zA-Z0-9']+", clean_query)
            if len(token) >= 3
        }
        scored_npcs: list[tuple[int, dict[str, Any]]] = []

        for npc in _coalesce_npc_profiles(self.list_npcs(limit=100)):
            score = 0
            name = str(npc.get("name", "")).casefold()
            role = str(npc.get("role", "")).casefold()
            npc_location = str(npc.get("location", "")).casefold()

            if clean_location and npc_location == clean_location:
                score += 4
            if name and name in clean_query:
                score += 4
            if role and role in clean_query:
                score += 3
            if query_tokens and query_tokens.intersection(
                set(re.split(r"[^a-zA-Z0-9']+", " ".join([name, role, npc_location])))
            ):
                score += 1

            if score > 0:
                scored_npcs.append((score, npc))

        scored_npcs.sort(
            key=lambda item: (
                item[0],
                str(item[1].get("updated_at", "")),
                str(item[1].get("name", "")),
            ),
            reverse=True,
        )
        return [npc for _, npc in scored_npcs[: max(1, limit)]]

    def upsert_gm_secret(
        self,
        *,
        title: str,
        details: str,
        secret_id: str = "",
        reveal_condition: str = "",
        related_npc_ids: list[str] | None = None,
        related_locations: list[str] | None = None,
        status: str = "active",
    ) -> dict[str, Any] | None:
        """
        Creates or updates one AI-only secret-memory record.

        Args:
            title: Concise internal label for the hidden fact.
            details: Canonical GM-only truth the AI must remember.
            secret_id: Stable identifier used for later updates.
            reveal_condition: Circumstances under which the player could learn it.
            related_npc_ids: Stable NPC ids connected to the secret.
            related_locations: Locations connected to the secret.
            status: active, revealed, or retired.

        Returns:
            Stored secret dictionary, or None when required content is blank.
        """

        clean_title = title.strip()
        clean_details = details.strip()

        if not clean_title or not clean_details:
            LOGGER.warning("Skipped GM secret upsert without title and details.")
            return None

        clean_secret_id = _gm_secret_id(secret_id or clean_title)
        clean_status = status.strip().casefold() or "active"

        if clean_status not in GM_SECRET_STATUSES:
            LOGGER.warning(
                "Invalid GM secret status %r; defaulting to active.",
                status,
            )
            clean_status = "active"

        timestamp = datetime.now().isoformat(timespec="seconds")

        with self._connect() as connection:
            existing = connection.execute(
                """
                SELECT
                    title,
                    details,
                    reveal_condition,
                    related_npc_ids_json,
                    related_locations_json,
                    created_at
                FROM gm_secrets
                WHERE secret_id = ?
                """,
                (clean_secret_id,),
            ).fetchone()
            created_at = timestamp if existing is None else str(existing["created_at"])
            merged_npc_ids = _merge_string_lists(
                (
                    []
                    if existing is None
                    else _decode_string_list(
                        existing["related_npc_ids_json"],
                        "GM secret related NPC ids",
                    )
                ),
                related_npc_ids or [],
            )
            merged_locations = _merge_string_lists(
                (
                    []
                    if existing is None
                    else _decode_string_list(
                        existing["related_locations_json"],
                        "GM secret related locations",
                    )
                ),
                related_locations or [],
            )

            connection.execute(
                """
                INSERT INTO gm_secrets (
                    secret_id,
                    title,
                    details,
                    reveal_condition,
                    related_npc_ids_json,
                    related_locations_json,
                    status,
                    created_at,
                    updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(secret_id) DO UPDATE SET
                    title = excluded.title,
                    details = excluded.details,
                    reveal_condition = excluded.reveal_condition,
                    related_npc_ids_json = excluded.related_npc_ids_json,
                    related_locations_json = excluded.related_locations_json,
                    status = excluded.status,
                    updated_at = excluded.updated_at
                """,
                (
                    clean_secret_id,
                    clean_title,
                    clean_details,
                    reveal_condition.strip(),
                    _encode_string_list(merged_npc_ids),
                    _encode_string_list(merged_locations),
                    clean_status,
                    created_at,
                    timestamp,
                ),
            )

        return self.get_gm_secret(clean_secret_id)

    def get_gm_secret(self, secret_id: str) -> dict[str, Any] | None:
        """Reads one AI-only secret-memory record by stable id."""

        clean_secret_id = _gm_secret_id(secret_id)

        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT
                    secret_id,
                    title,
                    details,
                    reveal_condition,
                    related_npc_ids_json,
                    related_locations_json,
                    status,
                    created_at,
                    updated_at
                FROM gm_secrets
                WHERE secret_id = ?
                """,
                (clean_secret_id,),
            ).fetchone()

        return None if row is None else _gm_secret_row_to_dict(row)

    def list_gm_secrets(
        self,
        *,
        active_only: bool = False,
    ) -> list[dict[str, Any]]:
        """
        Lists AI-only secret-memory records.

        Args:
            active_only: Excludes revealed and retired records when true.
        """

        where_clause = "WHERE status = 'active'" if active_only else ""

        with self._connect() as connection:
            rows = connection.execute(
                f"""
                SELECT
                    secret_id,
                    title,
                    details,
                    reveal_condition,
                    related_npc_ids_json,
                    related_locations_json,
                    status,
                    created_at,
                    updated_at
                FROM gm_secrets
                {where_clause}
                ORDER BY created_at ASC, secret_id COLLATE NOCASE
                """
            ).fetchall()

        return [_gm_secret_row_to_dict(row) for row in rows]

    def upsert_miscellaneous(
        self,
        *,
        name: str,
        category: str,
        details: str,
        misc_id: str = "",
    ) -> dict[str, Any] | None:
        """Creates or replaces one general world-lore record."""

        clean_name = " ".join(name.strip().split())
        clean_category = _normalize_miscellaneous_category(category)
        clean_details = details.strip()

        if not clean_name or not clean_details:
            LOGGER.warning("Skipped miscellaneous upsert without name and details.")
            return None

        clean_misc_id = _miscellaneous_id(misc_id or clean_name)
        timestamp = datetime.now().isoformat(timespec="seconds")

        with self._connect() as connection:
            existing = connection.execute(
                "SELECT created_at FROM miscellaneous WHERE misc_id = ?",
                (clean_misc_id,),
            ).fetchone()
            created_at = timestamp if existing is None else str(existing["created_at"])
            connection.execute(
                """
                INSERT INTO miscellaneous (
                    misc_id,
                    name,
                    category,
                    details,
                    created_at,
                    updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(misc_id) DO UPDATE SET
                    name = excluded.name,
                    category = excluded.category,
                    details = excluded.details,
                    updated_at = excluded.updated_at
                """,
                (
                    clean_misc_id,
                    clean_name,
                    clean_category,
                    clean_details,
                    created_at,
                    timestamp,
                ),
            )

        return self.get_miscellaneous(clean_misc_id)

    def get_miscellaneous(self, misc_id: str) -> dict[str, Any] | None:
        """Reads one miscellaneous world-lore record by stable id."""

        clean_misc_id = _miscellaneous_id(misc_id)
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT misc_id, name, category, details, created_at, updated_at
                FROM miscellaneous
                WHERE misc_id = ?
                """,
                (clean_misc_id,),
            ).fetchone()

        return None if row is None else _miscellaneous_row_to_dict(row)

    def list_miscellaneous(self) -> list[dict[str, Any]]:
        """Lists every general world-lore record for always-on AI context."""

        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT misc_id, name, category, details, created_at, updated_at
                FROM miscellaneous
                ORDER BY created_at ASC, name COLLATE NOCASE, misc_id
                """
            ).fetchall()

        return [_miscellaneous_row_to_dict(row) for row in rows]

    def list_bestiary_entries(self) -> list[dict[str, Any]]:
        """Lists player-known creature lore without consulting GM-secret state."""

        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT creature_id, name, details, created_at, updated_at
                FROM bestiary
                ORDER BY name COLLATE NOCASE, creature_id
                """
            ).fetchall()

        return [_bestiary_row_to_dict(row) for row in rows]

    def upsert_bestiary_entry(
        self,
        *,
        name: str,
        details: str,
        creature_id: str = "",
    ) -> dict[str, Any] | None:
        """Creates or replaces one player-known creature record."""

        clean_name = " ".join(name.strip().split())
        clean_details = details.strip()
        if not clean_name or not clean_details:
            LOGGER.warning("Skipped Bestiary upsert without name and details.")
            return None

        clean_creature_id = _bestiary_id(creature_id or clean_name)
        timestamp = datetime.now().isoformat(timespec="seconds")
        with self._connect() as connection:
            existing = connection.execute(
                "SELECT created_at FROM bestiary WHERE creature_id = ?",
                (clean_creature_id,),
            ).fetchone()
            created_at = timestamp if existing is None else str(existing["created_at"])
            connection.execute(
                """
                INSERT INTO bestiary (
                    creature_id, name, details, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(creature_id) DO UPDATE SET
                    name = excluded.name,
                    details = excluded.details,
                    updated_at = excluded.updated_at
                """,
                (clean_creature_id, clean_name, clean_details, created_at, timestamp),
            )

        return self.get_bestiary_entry(clean_creature_id)

    def get_bestiary_entry(self, creature_id: str) -> dict[str, Any] | None:
        """Reads one player-known creature record by stable id."""

        clean_creature_id = _bestiary_id(creature_id)
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT creature_id, name, details, created_at, updated_at
                FROM bestiary WHERE creature_id = ?
                """,
                (clean_creature_id,),
            ).fetchone()
        return None if row is None else _bestiary_row_to_dict(row)

    @staticmethod
    def create_message_id() -> str:
        """Returns a globally unique identifier for one conversation message."""

        return uuid.uuid4().hex

    @contextmanager
    def message_context(self, message_id: str | None) -> Iterator[None]:
        """Associates repository writes in a scope with one conversation message."""

        previous_message_id = self._active_message_id
        self._active_message_id = (
            str(message_id or "").strip() or previous_message_id
        )
        try:
            yield
        finally:
            self._active_message_id = previous_message_id

    def _resolve_message_id(self, message_id: str | None = None) -> str:
        """Resolves an explicit, scoped, or newly generated message ID."""

        return (
            str(message_id or "").strip()
            or self._active_message_id
            or self.create_message_id()
        )

    def append_history(
        self,
        kind: str,
        content: str,
        *,
        message_id: str | None = None,
        sound_effect_cues: list[dict[str, str]] | None = None,
        speaker_cues: list[dict[str, str]] | None = None,
        subjects: list[dict[str, str]] | None = None,
        turn_id: str = "",
        suggested_actions: list[dict[str, str]] | None = None,
    ) -> str:
        """
        Appends an entry to the adventure history.

        Args:
            kind: Entry category, such as player, story, system, inventory, or alchemy.
            content: Entry text.
            message_id: Optional conversation message ID.
            sound_effect_cues: Exact one-shot narration cue anchors for replay.
            speaker_cues: Exact anchored speaker/voice assignments for replay.
            subjects: Optional stable subject references, e.g. type=npc and id=npc_mara.
            turn_id: Shared exchange ID; each history row retains its own message ID.

        Returns:
            The associated conversation message ID.
        """

        clean_content = sanitize_english_text(content)

        if not clean_content:
            LOGGER.warning("Skipped blank history entry of kind '%s'.", kind)
            return self._resolve_message_id(message_id)

        resolved_message_id = self._resolve_message_id(message_id)
        clean_sound_effect_cues = [
            {
                "filename": str(cue.get("filename", "") or "").strip(),
                "anchor_text": sanitize_english_text(cue.get("anchor_text", "")),
                "position": str(cue.get("position", "") or "").strip().casefold(),
            }
            for cue in (sound_effect_cues or [])
            if isinstance(cue, dict)
            and str(cue.get("filename", "") or "").strip()
            and str(cue.get("anchor_text", "") or "").strip()
            and str(cue.get("position", "") or "").strip().casefold()
            in {"before", "after"}
        ]
        clean_speaker_cues = [
            {
                "anchor_text": sanitize_english_text(cue.get("anchor_text", "")),
                "speaker_id": sanitize_english_text(
                    cue.get("speaker_id", "")
                ).casefold(),
                "speaker_name": sanitize_english_text(cue.get("speaker_name", "")),
                "voice_profile": str(
                    cue.get("voice_profile", "neutral") or "neutral"
                ).strip().casefold(),
                "voice_id": str(cue.get("voice_id", "") or "").strip(),
                "speaker_role": str(cue.get("speaker_role", "character") or "character"),
            }
            for cue in (speaker_cues or [])
            if isinstance(cue, dict)
            and str(cue.get("anchor_text", "") or "").strip()
            and str(cue.get("speaker_id", "") or "").strip()
            and str(cue.get("voice_id", "") or "").strip()
        ]

        calendar = build_calendar_snapshot(
            self.get_current_calendar_minute(), self.get_calendar_settings()
        )
        game_time = calendar["display_label"]
        with self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT INTO history_entries (
                    message_id,
                    kind,
                    content,
                    sound_effect_cues_json,
                    speaker_cues_json,
                    hidden,
                    created_at, turn_id, suggested_actions_json, game_time
                )
                VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?, ?)
                """,
                (
                    resolved_message_id,
                    kind.strip() or "misc",
                    clean_content,
                    json.dumps(clean_sound_effect_cues, ensure_ascii=False),
                    json.dumps(clean_speaker_cues, ensure_ascii=False),
                    datetime.now().isoformat(timespec="seconds"),
                    turn_id,
                    json.dumps(suggested_actions or [], ensure_ascii=False),
                    game_time,
                ),
            )
            inferred = self.find_history_subjects(clean_content, speaker_cues=speaker_cues) if kind in {"player", "story"} else []
            for subject in [*(subjects or []), *inferred]:
                subject_type = str(subject.get("type", "")).strip()
                subject_id = str(subject.get("id", "")).strip()
                if subject_type and subject_id:
                    connection.execute(
                        "INSERT OR IGNORE INTO history_subjects VALUES (?, ?, ?)",
                        (cursor.lastrowid, subject_type, subject_id),
                    )
        return resolved_message_id

    def find_history_subjects(
        self, text: str, *, speaker_cues: list[dict[str, str]] | None = None,
    ) -> list[dict[str, str]]:
        """Match known stable IDs or unambiguous full names, never private NPC facts."""
        with self._connect() as connection:
            candidates = [
                ("npc", str(row["id"]), (row["name"], row["display_name"]))
                for row in connection.execute("SELECT id, name, display_name FROM npcs")
            ] + [
                ("item", str(row["id"]), (row["name"],))
                for row in connection.execute("SELECT id, name FROM item_catalog")
            ]
        names: dict[str, set[tuple[str, str]]] = {}
        for kind, subject_id, aliases in candidates:
            for alias in aliases:
                if str(alias or "").strip():
                    names.setdefault(str(alias).strip().casefold(), set()).add((kind, subject_id))
        folded = text.casefold()
        found = {
            next(iter(identities)) for name, identities in names.items()
            if len(identities) == 1 and re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", folded)
        }
        speaker_ids = {str(cue.get("speaker_id", "")).casefold() for cue in speaker_cues or []}
        for kind, subject_id, _ in candidates:
            if (kind == "npc" and subject_id.casefold() in speaker_ids) or re.search(
                r"(?<!\w)" + re.escape(subject_id.casefold()) + r"(?!\w)", folded
            ):
                found.add((kind, subject_id))
        return [{"type": kind, "id": subject_id} for kind, subject_id in sorted(found)]

    def link_history_turn_subjects(
        self, turn_id: str, *, text: str = "", speaker_cues: list[dict[str, str]] | None = None,
    ) -> None:
        """Share subjects across a completed player/narrator exchange atomically."""
        if not turn_id:
            return
        inferred = self.find_history_subjects(text, speaker_cues=speaker_cues)
        with self._connect() as connection:
            rows = connection.execute("SELECT id FROM history_entries WHERE turn_id = ?", (turn_id,)).fetchall()
            existing = connection.execute(
                "SELECT DISTINCT s.subject_type, s.subject_id FROM history_subjects s "
                "JOIN history_entries h ON h.id = s.history_id WHERE h.turn_id = ?", (turn_id,),
            ).fetchall()
            subjects = {(row[0], row[1]) for row in existing} | {(s["type"], s["id"]) for s in inferred}
            connection.executemany("INSERT OR IGNORE INTO history_subjects VALUES (?, ?, ?)",
                                   [(row[0], kind, sid) for row in rows for kind, sid in subjects])

    def recall_subject_history(
        self, subjects: list[dict[str, str]], *, before_id: int | None = None,
        per_subject: int = 4, limit: int = 6, max_chars: int = 6000,
    ) -> list[dict[str, Any]]:
        """Indexed, bounded recall of older live conversation excerpts only."""
        if per_subject <= 0 or limit <= 0 or max_chars <= 0:
            return []
        max_chars = min(max_chars, 6000)
        pools = []
        with self._connect() as connection:
            for subject in subjects[:3]:
                pools.append(connection.execute(
                    "SELECT h.id, h.message_id, h.kind, h.content, h.created_at FROM history_subjects s "
                    "JOIN history_entries h ON h.id = s.history_id "
                    "WHERE s.subject_type = ? AND s.subject_id = ? AND h.hidden = 0 "
                    "AND h.kind IN ('player', 'story') AND (? IS NULL OR h.id < ?) "
                    "ORDER BY s.history_id DESC LIMIT ?",
                    (subject["type"], subject["id"], before_id, before_id, min(per_subject, 4)),
                ).fetchall())
        selected = {}
        # Round-robin so one busy subject cannot consume the whole budget.
        for offset in range(min(per_subject, 4)):
            for pool in pools:
                if offset >= len(pool) or len(selected) >= min(limit, 6) or max_chars <= 0:
                    continue
                entry = dict(pool[offset])
                if entry["id"] in selected:
                    continue
                text = sanitize_english_text(entry["content"])
                cap = min(1200, max_chars)
                entry["content"] = text if len(text) <= cap else text[:max(0, cap - 1)] + "…"
                entry["excerpted"] = len(text) > cap
                max_chars -= len(entry["content"])
                selected[entry["id"]] = entry
        return sorted(selected.values(), key=lambda entry: entry["id"])

    def append_mechanical_event(
        self,
        event_type: str,
        payload: dict[str, Any],
        status: str,
        message: str,
        *,
        message_id: str | None = None,
    ) -> None:
        """
        Stores a mechanical event application result.

        Args:
            event_type: Event type name.
            payload: Event payload.
            status: applied, skipped, failed, or dropped before application.
            message: Short status message.
            message_id: Optional conversation message ID.
        """

        resolved_message_id = self._resolve_message_id(message_id)

        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO mechanical_events (
                    message_id,
                    event_type,
                    payload_json,
                    status,
                    message,
                    created_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    resolved_message_id,
                    event_type.strip() or "UnknownEvent",
                    json.dumps(payload),
                    status,
                    message.strip(),
                    datetime.now().isoformat(timespec="seconds"),
                ),
            )

    def list_mechanical_events(self, *, limit: int | None = None) -> list[dict[str, Any]]:
        """
        Reads mechanical event history.

        Returns:
            List of mechanical event dictionaries.
        """

        if limit is not None and limit < 0:
            raise ValueError("Event limit must be non-negative.")
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT id, message_id, event_type, payload_json, status, message, created_at
                FROM mechanical_events
                """ + (" ORDER BY id DESC LIMIT ?" if limit is not None else " ORDER BY id ASC"),
                (limit,) if limit is not None else (),
            ).fetchall()
        if limit is not None:
            rows.reverse()

        events: list[dict[str, Any]] = []

        for row in rows:
            try:
                payload = json.loads(str(row["payload_json"]))
            except json.JSONDecodeError:
                LOGGER.exception("Mechanical event payload contained invalid JSON.")
                payload = {}

            events.append(
                {
                    "id": row["id"],
                    "message_id": row["message_id"],
                    "event_type": row["event_type"],
                    "payload": payload,
                    "status": row["status"],
                    "message": row["message"],
                    "created_at": row["created_at"],
                }
            )

        return events

    def list_history(
        self, *, limit: int | None = None, before_id: int | None = None,
        after_id: int | None = None, kinds: tuple[str, ...] | None = None,
        hidden: bool | None = None,
    ) -> list[dict[str, Any]]:
        """
        Reads history chronologically; a limit selects the newest matching rows.

        ID cursors are exclusive, allowing stable pages while new rows arrive.

        Returns:
            List of history entry dictionaries.
        """

        if limit is not None and limit < 0:
            raise ValueError("History limit must be non-negative.")
        where, parameters = _history_query_filters(before_id, after_id, kinds, hidden)
        game_time_column = (
            "game_time" if getattr(self, "_history_has_game_time", True)
            else "'' AS game_time"
        )
        with self._connect() as connection:
            rows = connection.execute(
                f"""
                SELECT id, message_id, kind, content, sound_effect_cues_json,
                       speaker_cues_json, hidden, created_at, turn_id, suggested_actions_json,
                       {game_time_column}
                FROM history_entries
                """ + where + (" ORDER BY id DESC LIMIT ?" if limit is not None else " ORDER BY id ASC"),
                (*parameters, limit) if limit is not None else parameters,
            ).fetchall()
        if limit is not None:
            rows.reverse()

        history: list[dict[str, Any]] = []
        subjects_by_id: dict[int, list[dict[str, str]]] = {}
        calendar_settings = None
        legacy_dates: dict[str, str] = {}
        with self._connect() as connection:
            for offset in range(0, len(rows), 400):
                ids = [row["id"] for row in rows[offset:offset + 400]]
                for subject in connection.execute(
                    "SELECT history_id, subject_type, subject_id FROM history_subjects WHERE history_id IN ("
                    + ",".join("?" for _ in ids) + ") ORDER BY subject_type, subject_id", ids,
                ):
                    subjects_by_id.setdefault(subject[0], []).append({"type": subject[1], "id": subject[2]})
        for row in rows:
            entry = dict(row)
            legacy_time = _LEGACY_HISTORY_GAME_TIME.fullmatch(entry["game_time"])
            if legacy_time:
                day, time_label = legacy_time.groups()
                if day not in legacy_dates:
                    if calendar_settings is None:
                        calendar_settings = self.get_calendar_settings()
                    legacy_dates[day] = build_calendar_snapshot(
                        (int(day) - 1) * MINUTES_PER_DAY, calendar_settings
                    )["date_label"]
                entry["game_time"] = f"{legacy_dates[day]}, {time_label}"
            try:
                actions = json.loads(entry.pop("suggested_actions_json", "[]"))
            except (TypeError, json.JSONDecodeError):
                actions = []
            entry["suggested_actions"] = [action for action in actions if isinstance(action, dict)
                                           and action.get("label") and action.get("prompt")][:4] if isinstance(actions, list) else []
            entry["subjects"] = subjects_by_id.get(entry["id"], [])
            entry["hidden"] = bool(entry.get("hidden", 0))
            entry["content"] = sanitize_english_text(entry.get("content", ""))
            try:
                raw_cues = json.loads(str(entry.pop("sound_effect_cues_json", "[]")))
            except json.JSONDecodeError:
                LOGGER.warning("History entry %s has invalid sound cue JSON.", entry["id"])
                raw_cues = []
            entry["sound_effect_cues"] = (
                [
                    {
                        **cue,
                        "anchor_text": sanitize_english_text(
                            cue.get("anchor_text", "")
                        ),
                    }
                    for cue in raw_cues
                    if isinstance(cue, dict)
                ]
                if isinstance(raw_cues, list)
                else []
            )
            try:
                raw_speaker_cues = json.loads(
                    str(entry.pop("speaker_cues_json", "[]"))
                )
            except json.JSONDecodeError:
                LOGGER.warning(
                    "History entry %s has invalid speaker cue JSON.", entry["id"]
                )
                raw_speaker_cues = []
            entry["speaker_cues"] = (
                [
                    {
                        **cue,
                        "anchor_text": sanitize_english_text(
                            cue.get("anchor_text", "")
                        ),
                        "speaker_id": sanitize_english_text(
                            cue.get("speaker_id", "")
                        ).casefold(),
                        "speaker_name": sanitize_english_text(
                            cue.get("speaker_name", "")
                        ),
                    }
                    for cue in raw_speaker_cues
                    if isinstance(cue, dict)
                ]
                if isinstance(raw_speaker_cues, list)
                else []
            )
            history.append(entry)
        return history

    def count_history(
        self, *, before_id: int | None = None, after_id: int | None = None,
        kinds: tuple[str, ...] | None = None, hidden: bool | None = None,
    ) -> int:
        """Count matching entries without fetching or decoding their contents."""
        where, parameters = _history_query_filters(before_id, after_id, kinds, hidden)
        with self._connect() as connection:
            return int(connection.execute(
                "SELECT COUNT(*) FROM history_entries" + where, parameters
            ).fetchone()[0])

    def set_history_entry_hidden(self, history_entry_id: int, hidden: bool) -> bool:
        """Hides or restores one conversation entry without deleting its history."""

        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE history_entries SET hidden = ? WHERE id = ?",
                (1 if hidden else 0, int(history_entry_id)),
            )
            return cursor.rowcount > 0

    def ensure_visual_asset(
        self,
        *,
        asset_id: str,
        subject_type: str,
        subject_key: str,
        display_name: str,
        descriptor_hash: str,
        filename: str,
        prompt: str,
        model: str,
        message_ids: tuple[str, ...] | list[str] = (),
        ready: bool = False,
        image_style: str = "",
        visual_description: str = "",
        basic_name: str = "",
        resolution_tier: str = "",
    ) -> dict[str, Any]:
        """Creates one versioned visual-asset record and links related messages."""

        clean_asset_id = str(asset_id or "").strip()
        clean_subject_type = str(subject_type or "").strip().casefold()
        clean_subject_key = str(subject_key or "").strip().casefold()
        filename_path = Path(str(filename or ""))
        clean_filename = filename_path.as_posix()
        if (
            not clean_asset_id
            or clean_subject_type
            not in {"player", "location", "inventory", "npc", "bestiary", "skill", "region_map"}
            or not clean_subject_key
            or not clean_filename
            or filename_path.is_absolute()
            or ".." in filename_path.parts
        ):
            raise ValueError("Visual assets require a valid id, subject, key, and filename.")

        timestamp = datetime.now().isoformat(timespec="seconds")
        requested_status = "ready" if ready else "queued"
        raw_image_style = str(image_style or "").strip()
        clean_image_style = (
            normalize_image_style(raw_image_style) if raw_image_style else ""
        )
        clean_visual_description = " ".join(
            str(visual_description or "").split()
        ).strip()
        clean_basic_name = " ".join(str(basic_name or "").split()).strip()[:120]
        clean_resolution_tier = str(resolution_tier or "").strip().upper()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO visual_assets (
                    asset_id, subject_type, subject_key, display_name,
                    descriptor_hash, filename, prompt, model, image_style,
                    visual_description, basic_name, resolution_tier, status, error_message,
                    width, height, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', 0, 0, ?, ?)
                ON CONFLICT(asset_id) DO UPDATE SET
                    display_name = excluded.display_name,
                    filename = excluded.filename,
                    prompt = excluded.prompt,
                    model = excluded.model,
                    image_style = excluded.image_style,
                    visual_description = excluded.visual_description,
                    basic_name = excluded.basic_name,
                    resolution_tier = excluded.resolution_tier,
                    status = CASE
                        WHEN visual_assets.status = 'ready' THEN 'ready'
                        WHEN excluded.status = 'ready' THEN 'ready'
                        ELSE visual_assets.status
                    END,
                    updated_at = excluded.updated_at
                """,
                (
                    clean_asset_id,
                    clean_subject_type,
                    clean_subject_key,
                    str(display_name or "").strip(),
                    str(descriptor_hash or "").strip(),
                    clean_filename,
                    str(prompt or "").strip(),
                    str(model or "").strip(),
                    clean_image_style,
                    clean_visual_description,
                    clean_basic_name,
                    clean_resolution_tier,
                    requested_status,
                    timestamp,
                    timestamp,
                ),
            )
            for message_id in message_ids:
                clean_message_id = str(message_id or "").strip()
                if not clean_message_id:
                    continue
                connection.execute(
                    """
                    INSERT OR IGNORE INTO message_visual_assets (message_id, asset_id)
                    VALUES (?, ?)
                    """,
                    (clean_message_id, clean_asset_id),
                )
            row = connection.execute(
                "SELECT * FROM visual_assets WHERE asset_id = ?",
                (clean_asset_id,),
            ).fetchone()
        return dict(row) if row is not None else {}

    def set_visual_asset_status(
        self,
        asset_id: str,
        status: str,
        *,
        error_message: str = "",
        width: int = 0,
        height: int = 0,
    ) -> None:
        """Updates one image generation record after worker completion."""

        clean_status = str(status or "").strip().casefold()
        if clean_status not in {"queued", "generating", "ready", "failed", "skipped"}:
            raise ValueError(f"Unsupported visual asset status: {status}")
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE visual_assets
                SET status = ?,
                    error_message = ?,
                    width = ?,
                    height = ?,
                    image_genre = COALESCE(?, image_genre),
                    generation_requested = CASE
                        WHEN ? = 'generating' THEN generation_requested + 1
                        ELSE generation_requested
                    END,
                    updated_at = ?
                WHERE asset_id = ?
                """,
                (
                    clean_status,
                    str(error_message or "").strip()[:500],
                    max(0, int(width)),
                    max(0, int(height)),
                    adventure_image_genre(self.get_setting) if clean_status == "ready" else None,
                    clean_status,
                    datetime.now().isoformat(timespec="seconds"),
                    str(asset_id or "").strip(),
                ),
            )

    def get_visual_asset(self, subject_type: str, subject_key: str) -> dict[str, Any] | None:
        """Returns the newest ready image for one visible subject."""

        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM visual_assets
                WHERE subject_type = ? AND subject_key = ? AND status = 'ready'
                ORDER BY updated_at DESC, created_at DESC
                LIMIT 1
                """,
                (
                    str(subject_type or "").strip().casefold(),
                    str(subject_key or "").strip().casefold(),
                ),
            ).fetchone()
        asset = dict(row) if row is not None else None
        default_image = ""
        subject_type = str(subject_type).strip().casefold()
        if subject_type not in {"skill", "inventory", "location"}:
            return asset
        genre = adventure_genre_label(self.get_setting)
        style = self.get_setting("images.style", DEFAULT_IMAGE_STYLE)
        if subject_type == "skill":
            with self._connect() as connection:
                skill = connection.execute(
                    "SELECT default_image, name FROM skills WHERE lower(id) = ? OR name = ? COLLATE NOCASE",
                    (str(subject_key).casefold(), subject_key),
                ).fetchone()
            if skill:
                default_image = matching_bundled_image("skills", skill[1], genre=genre, style=style, default=skill[0])
        elif subject_type == "inventory":
            with self._connect() as connection:
                item = connection.execute(
                    "SELECT metadata_json, name FROM item_catalog WHERE lower(json_extract(metadata_json, '$.item_uuid')) = ? OR name = ? COLLATE NOCASE",
                    (str(subject_key).casefold(), subject_key),
                ).fetchone()
            if item:
                metadata = _decode_json_dict(item[0], "default image metadata")
                default_image = matching_bundled_image("items", item[1], genre=genre, style=style,
                                                       default=metadata.get("default_image"), basic_name=metadata.get("basic_name", ""))
        elif genre:
            key = str(subject_key).casefold()
            location = next((entry for entry in self.get_travel_locations()
                             if key in {entry["location_id"].casefold(), entry["name"].casefold()}), None)
            if location and location["knowledge_status"] != "rumored":
                default_image = matching_bundled_image("locations", location["name"], genre=genre, style=style,
                                                       description=location["description"], terrain=location["terrain"])
        if default_image:
            asset = {**(asset or {}), "subject_type": subject_type, "default_image": default_image}
        return asset

    def link_visual_asset_messages(self, asset_id: str, message_ids: Iterable[str]) -> None:
        """Reuse a portrait in later turns without changing its identity or priority."""
        with self.transaction() as connection:
            for message_id in message_ids:
                if str(message_id or "").strip():
                    connection.execute(
                        "INSERT OR IGNORE INTO message_visual_assets (message_id, asset_id) VALUES (?, ?)",
                        (str(message_id).strip(), asset_id),
                    )

    def list_visual_assets_for_message(self, message_id: str) -> list[dict[str, Any]]:
        """Returns ready images linked to one conversation turn."""

        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT va.*
                FROM message_visual_assets AS mva
                JOIN visual_assets AS va ON va.asset_id = mva.asset_id
                WHERE mva.message_id = ? AND va.status = 'ready'
                ORDER BY
                    CASE va.subject_type
                        WHEN 'player' THEN 0
                        WHEN 'location' THEN 1
                        WHEN 'npc' THEN 2
                        ELSE 3
                    END,
                    va.display_name COLLATE NOCASE
                """,
                (str(message_id or "").strip(),),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_visual_asset_by_id(self, asset_id: str) -> dict[str, Any] | None:
        """Returns one exact visual-asset version regardless of status."""

        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM visual_assets WHERE asset_id = ?",
                (str(asset_id or "").strip(),),
            ).fetchone()
        return dict(row) if row is not None else None

    def visual_asset_generation_count(self) -> int:
        """Returns the total paid generation attempts recorded for this save."""

        with self._connect() as connection:
            row = connection.execute(
                "SELECT COALESCE(SUM(generation_requested), 0) AS count FROM visual_assets"
            ).fetchone()
        return int(row["count"]) if row is not None else 0

    def reset_failed_visual_assets(self) -> int:
        """Requeues failed images only when the player explicitly requests a retry."""

        with self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE visual_assets
                SET status = 'queued', error_message = '', updated_at = ?
                WHERE status = 'failed'
                """,
                (datetime.now().isoformat(timespec="seconds"),),
            )
        return max(0, int(cursor.rowcount))

    def capture_message_snapshot(self, message_id: str) -> None:
        """Captures the complete database state immediately before one response."""

        clean_message_id = str(message_id or "").strip()
        if not clean_message_id:
            raise ValueError("A message ID is required for a state snapshot.")

        with self._connect() as connection:
            snapshot: dict[str, dict[str, Any]] = {}
            table_rows = connection.execute(
                """
                SELECT name
                FROM sqlite_master
                WHERE type = 'table'
                  AND name NOT IN ('message_snapshots', 'sqlite_sequence')
                ORDER BY name
                """
            ).fetchall()

            for table_row in table_rows:
                table_name = str(table_row["name"])
                quoted_table = _quote_sql_identifier(table_name)
                columns = [
                    str(column["name"])
                    for column in connection.execute(
                        f"PRAGMA table_info({quoted_table})"
                    ).fetchall()
                ]
                rows = connection.execute(
                    f"SELECT * FROM {quoted_table}"
                ).fetchall()
                snapshot[table_name] = {
                    "columns": columns,
                    "rows": [list(row) for row in rows],
                }

            connection.execute(
                """
                INSERT INTO message_snapshots (message_id, snapshot_json, created_at)
                VALUES (?, ?, ?)
                ON CONFLICT(message_id) DO UPDATE SET
                    snapshot_json = excluded.snapshot_json,
                    created_at = excluded.created_at
                """,
                (
                    clean_message_id,
                    json.dumps(snapshot, ensure_ascii=False),
                    datetime.now().isoformat(timespec="seconds"),
                ),
            )
            connection.execute(
                "DELETE FROM message_snapshots WHERE message_id <> ?",
                (clean_message_id,),
            )

    def has_message_snapshot(self, message_id: str) -> bool:
        """Returns whether a response can still be safely regenerated."""

        clean_message_id = str(message_id or "").strip()
        if not clean_message_id:
            return False
        with self._connect() as connection:
            row = connection.execute(
                "SELECT 1 FROM message_snapshots WHERE message_id = ?",
                (clean_message_id,),
            ).fetchone()
        return row is not None

    def rollback_message(self, message_id: str) -> bool:
        """Restores the latest saved pre-response state for one message."""

        clean_message_id = str(message_id or "").strip()
        if not clean_message_id:
            return False

        with self._connect() as connection:
            self.require_active_adventure()
            if clean_message_id in self.get_setting("survival.protected_snapshots", []):
                raise RuntimeError("A pre-recovery snapshot cannot undo the survival recovery penalty.")
            row = connection.execute(
                "SELECT snapshot_json FROM message_snapshots WHERE message_id = ?",
                (clean_message_id,),
            ).fetchone()
            if row is None:
                return False

            try:
                snapshot = json.loads(str(row["snapshot_json"]))
            except json.JSONDecodeError:
                LOGGER.exception(
                    "Cannot roll back message %s because its snapshot is invalid.",
                    clean_message_id,
                )
                return False

            if not isinstance(snapshot, dict):
                return False

            # Keep these presentation preferences when restoring gameplay state.
            presentation_settings = connection.execute(
                "SELECT key, value_json FROM settings WHERE key IN "
                "('ui.tab_layout', 'ui.location_image_mode', 'ui.location_image_pinned')"
            ).fetchall()
            # Restore the complete snapshot before checking relationships. The
            # snapshot's alphabetical table order can put children before parents.
            connection.execute("PRAGMA defer_foreign_keys = ON")
            for table_name in snapshot:
                connection.execute(
                    f"DELETE FROM {_quote_sql_identifier(table_name)}"
                )

            for table_name, table_snapshot in snapshot.items():
                if not isinstance(table_snapshot, dict):
                    continue
                columns = [
                    str(column)
                    for column in table_snapshot.get("columns", [])
                ]
                rows = table_snapshot.get("rows", [])
                if not columns or not isinstance(rows, list):
                    continue
                quoted_table = _quote_sql_identifier(table_name)
                quoted_columns = ", ".join(
                    _quote_sql_identifier(column) for column in columns
                )
                placeholders = ", ".join("?" for _ in columns)
                connection.executemany(
                    f"INSERT INTO {quoted_table} ({quoted_columns}) "
                    f"VALUES ({placeholders})",
                    [tuple(row) for row in rows if isinstance(row, list)],
                )

            connection.executemany(
                "INSERT OR REPLACE INTO settings(key, value_json) VALUES (?, ?)",
                presentation_settings,
            )
            synchronize_container_records(connection, _upsert_item_catalog_entry)
            if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise sqlite3.IntegrityError("Snapshot contains invalid record relationships.")

            connection.execute(
                "DELETE FROM message_snapshots WHERE message_id = ?",
                (clean_message_id,),
            )

        return True

    def upsert_active_task(
        self,
        *,
        name: str,
        category: str = "Task",
        status: str = "Active",
        description: str = "",
        requester: str = "",
        location: str = "",
        reward: str = "",
        due_date: str = "",
        due_elapsed_minutes: int | None = None,
        notes: str = "",
    ) -> dict[str, Any] | None:
        """
        Creates or updates a visible active task.

        Args:
            name: Task name.
            category: Task category such as Quest, Commission, or Order.
            status: Current task status.
            description: What needs to happen.
            requester: Person or faction associated with the task.
            location: Relevant location.
            reward: Expected reward, cost, or exchange.
            due_date: In-world due date label or N/A.
            due_elapsed_minutes: Absolute due minute, or -1 for no exact deadline.
            notes: Additional player-visible task notes.

        Returns:
            Stored task dictionary, or None if the task name is blank.
        """

        clean_name = name.strip()

        if not clean_name:
            LOGGER.error("Attempted to upsert active task with blank name.")
            return None

        clean_category = category.strip() or "Task"
        clean_status = status.strip() or "Active"
        parsed_due_elapsed = (
            None
            if due_elapsed_minutes is None
            else _safe_int(due_elapsed_minutes, default=-1)
        )
        clean_due_elapsed = (
            -1
            if parsed_due_elapsed is None
            else max(-1, parsed_due_elapsed)
        )
        timestamp = datetime.now().isoformat(timespec="seconds")

        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO active_tasks (
                    name,
                    category,
                    status,
                    description,
                    requester,
                    location,
                    reward,
                    due_date,
                    due_elapsed_minutes,
                    notes,
                    created_at,
                    updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(name) DO UPDATE SET
                    category = excluded.category,
                    status = excluded.status,
                    description = CASE
                        WHEN excluded.description != '' THEN excluded.description
                        ELSE active_tasks.description
                    END,
                    requester = CASE
                        WHEN excluded.requester != '' THEN excluded.requester
                        ELSE active_tasks.requester
                    END,
                    location = CASE
                        WHEN excluded.location != '' THEN excluded.location
                        ELSE active_tasks.location
                    END,
                    reward = CASE
                        WHEN excluded.reward != '' THEN excluded.reward
                        ELSE active_tasks.reward
                    END,
                    due_date = CASE
                        WHEN excluded.due_date != '' THEN excluded.due_date
                        ELSE active_tasks.due_date
                    END,
                    due_elapsed_minutes = CASE
                        WHEN excluded.due_elapsed_minutes >= 0 THEN excluded.due_elapsed_minutes
                        WHEN excluded.due_date != '' THEN excluded.due_elapsed_minutes
                        ELSE active_tasks.due_elapsed_minutes
                    END,
                    notes = CASE
                        WHEN excluded.notes != '' THEN excluded.notes
                        ELSE active_tasks.notes
                    END,
                    updated_at = excluded.updated_at
                """,
                (
                    clean_name,
                    clean_category,
                    clean_status,
                    description.strip(),
                    requester.strip(),
                    location.strip(),
                    reward.strip(),
                    due_date.strip(),
                    clean_due_elapsed,
                    notes.strip(),
                    timestamp,
                    timestamp,
                ),
            )

        return self.get_active_task(clean_name)

    def complete_active_task(self, name: str, notes: str = "") -> dict[str, Any] | None:
        """
        Marks an active task as completed.

        Args:
            name: Task name.
            notes: Optional completion notes.

        Returns:
            Updated task dictionary, or None when no matching task exists.
        """

        clean_name = name.strip()

        if not clean_name:
            LOGGER.error("Attempted to complete active task with blank name.")
            return None

        timestamp = datetime.now().isoformat(timespec="seconds")

        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT notes
                FROM active_tasks
                WHERE name = ?
                """,
                (clean_name,),
            ).fetchone()

            if row is None:
                LOGGER.warning("Attempted to complete missing active task: %s", clean_name)
                return None

            updated_notes = notes.strip() or str(row["notes"])
            connection.execute(
                """
                UPDATE active_tasks
                SET status = 'Completed',
                    notes = ?,
                    completed_at = ?,
                    updated_at = ?
                WHERE name = ?
                """,
                (updated_notes, timestamp, timestamp, clean_name),
            )

        return self.get_active_task(clean_name)

    def get_active_task(self, name: str) -> dict[str, Any] | None:
        """
        Reads one task by exact name.

        Args:
            name: Task name.

        Returns:
            Task dictionary, or None when missing.
        """

        clean_name = name.strip()

        if not clean_name:
            return None

        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT
                    id,
                    name,
                    category,
                    status,
                    description,
                    requester,
                    location,
                    reward,
                    due_date,
                    due_elapsed_minutes,
                    notes,
                    created_at,
                    updated_at,
                    completed_at
                FROM active_tasks
                WHERE name = ?
                """,
                (clean_name,),
            ).fetchone()

        if row is None:
            return None

        return self._active_task_row_dict(dict(row))

    def list_active_tasks(
        self,
        *,
        include_completed: bool = False,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """
        Lists current active tasks.

        Args:
            include_completed: Whether completed tasks should be included.
            limit: Maximum tasks to return.

        Returns:
            Task dictionaries.
        """

        where_clause = "" if include_completed else "WHERE status != 'Completed'"

        with self._connect() as connection:
            rows = connection.execute(
                f"""
                SELECT
                    id,
                    name,
                    category,
                    status,
                    description,
                    requester,
                    location,
                    reward,
                    due_date,
                    due_elapsed_minutes,
                    notes,
                    created_at,
                    updated_at,
                    completed_at
                FROM active_tasks
                {where_clause}
                ORDER BY updated_at DESC, name COLLATE NOCASE
                LIMIT ?
                """,
                (max(1, limit),),
            ).fetchall()

        calendar_settings = self.get_calendar_settings()
        return [
            self._active_task_row_dict(dict(row), calendar_settings=calendar_settings)
            for row in rows
        ]

    def _active_task_row_dict(
        self,
        row: dict[str, Any],
        *,
        calendar_settings: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Returns an active-task row with a display label for exact deadlines."""

        due_elapsed_minutes = _safe_int(row.get("due_elapsed_minutes"), default=-1)
        row["due_elapsed_minutes"] = due_elapsed_minutes

        if due_elapsed_minutes >= 0:
            row["due_date"] = build_calendar_snapshot(
                due_elapsed_minutes,
                calendar_settings or self.get_calendar_settings(),
            )["display_label"]

        return row

    def set_note_entries(self, entries: Any) -> None:
        """Stores the player's structured, tagged notes."""

        self.set_setting("notes.entries", normalize_note_entries(entries))

    def get_note_entries(self) -> list[dict[str, Any]]:
        """Reads the player's structured, tagged notes."""

        return normalize_note_entries(self.get_setting("notes.entries", []))

    def set_notes_share_with_ai(self, share_with_ai: bool) -> None:
        """Stores whether all player notes should be included in AI context."""

        self.set_setting("notes.share_with_ai", bool(share_with_ai))

    def get_notes_share_with_ai(self) -> bool:
        """Reads the global sharing override; individual notes retain their choices."""

        return _safe_bool(self.get_setting("notes.share_with_ai", False), default=False)

    def set_world_summary(self, summary: str) -> None:
        """
        Stores the AI-synthesized world summary for this save.

        Args:
            summary: Player-known world summary.
        """

        self.set_setting("world.summary", str(summary).strip())

    def get_world_summary(self) -> str:
        """
        Reads the stored world summary.

        Returns:
            Player-known world summary.
        """

        return str(self.get_setting("world.summary", ""))

    def get_travel_locations(self) -> list[dict[str, Any]]:
        """Reads structured player-known locations used by the Travel screen."""

        raw_locations = self.get_setting("travel.locations", [])
        stored_locations = raw_locations
        aliases = self.get_setting("travel.location_aliases", {})
        if isinstance(aliases, dict) and aliases and isinstance(raw_locations, list):
            by_alias = {str(key).casefold(): value for key, value in aliases.items()}
            raw_locations = [
                {**location, "parent_location": by_alias.get(
                    str(location.get("parent_location", "")).casefold(),
                    location.get("parent_location", ""),
                )} if isinstance(location, dict) else location
                for location in raw_locations
            ]
        locations = ensure_location_ids(normalize_known_locations(raw_locations))
        serialized = [location.to_dict() for location in locations]
        if stored_locations != serialized and self.get_setting("survival.fate", "alive") != "accepted":
            original_by_name = {
                str(location.get("name", "")).casefold(): location
                for location in stored_locations if isinstance(location, dict)
            } if isinstance(stored_locations, list) else {}
            conflicts = []
            for location in serialized:
                original = original_by_name.get(location["name"].casefold(), {})
                if location["knowledge_status"] != "rumored" and (location["x_miles"] is None or location["y_miles"] is None) and (
                    original.get("x_miles") is not None or original.get("y_miles") is not None
                ):
                    conflicts.append({
                        "name": location["name"], "original": original,
                        "reason": "Invalid or conflicting map coordinates; no replacement inferred.",
                    })
            with self.transaction():
                if conflicts:
                    previous = self.get_setting("travel.position_conflicts", [])
                    self.set_setting("travel.position_conflicts",
                                     (previous if isinstance(previous, list) else []) + conflicts)
                self.set_setting("travel.locations", serialized)
        return serialized

    def set_travel_locations(self, locations: Any) -> None:
        """Stores normalized structured player-known travel locations."""

        normalized = ensure_location_ids(normalize_known_locations(locations))
        self.set_setting(
            "travel.locations",
            [location.to_dict() for location in normalized],
        )

    def ensure_travel_locations(self) -> list[dict[str, Any]]:
        """Bootstraps travel data from the current scene when needed."""

        if self.get_setting("survival.fate", "alive") == "accepted":
            return self.get_travel_locations()
        locations = [
            normalize_known_location(location) for location in self.get_travel_locations()
        ]
        locations = [location for location in locations if location is not None]
        indexes_by_name = {
            location.name.casefold(): index for index, location in enumerate(locations)
        }
        changed = False
        current_location = clean_player_location_name(
            self.get_state_value("location", "")
        )

        if current_location and current_location.casefold() not in indexes_by_name:
            indexes_by_name[current_location.casefold()] = len(locations)
            locations.append(
                KnownLocation(
                    name=current_location,
                    location_id=f"loc_{uuid.uuid4().hex}",
                    description="Current player location.",
                    weather=self.get_state_value("weather", ""),
                )
            )
            changed = True

        current_index = indexes_by_name.get(current_location.casefold())
        if current_index is not None:
            current = locations[current_index]
            weather = self.get_state_value("weather", "")
            if current.weather != weather:
                locations[current_index] = replace(current, weather=weather)
                changed = True

        if changed:
            self.set_travel_locations([location.to_dict() for location in locations])

        return [location.to_dict() for location in locations]

    def get_player_id(self) -> str:
        """Returns the save-scoped stable identity for the player character."""

        player_id = str(self.get_setting("player.id", "") or "").strip()
        if not player_id:
            player_id = f"player_{uuid.uuid4().hex}"
            self.set_setting("player.id", player_id)
        return player_id

    def find_travel_location(self, name: str) -> dict[str, Any] | None:
        """Finds one structured location by its player-visible name."""

        clean_name = clean_player_location_name(name)

        if not clean_name:
            return None

        for location in self.ensure_travel_locations():
            if str(location.get("name", "")).casefold() == clean_name.casefold():
                return location

        return None

    def upsert_travel_location(self, raw_location: Any) -> bool:
        """Adds or updates player-known location metadata without duplicating names."""

        incoming = normalize_known_location(raw_location)

        if incoming is None:
            return False
        if incoming.knowledge_status == "rumored" and incoming.name.casefold() == self.get_state_value("location", "").casefold():
            return False

        locations = normalize_known_locations(self.get_setting("travel.locations", []))
        incoming_data = incoming.to_dict()
        raw_data = raw_location if isinstance(raw_location, dict) else {}

        for index, existing in enumerate(locations):
            if existing.name.casefold() != incoming.name.casefold():
                continue
            if existing.knowledge_status == "confirmed" and incoming.knowledge_status == "rumored":
                return False

            merged_data = existing.to_dict()
            merged_data["name"] = incoming.name

            for key in (
                "description",
                "x_miles",
                "y_miles",
                "terrain",
                "travel_multiplier",
                "travel_notes",
                "weather",
                "music_filename",
                "location_scope",
                "knowledge_status",
                "is_sublocation",
                "parent_location",
            ):
                aliases = {
                    "x_miles": ("x_miles", "x"),
                    "y_miles": ("y_miles", "y"),
                }.get(key, (key,))

                if any(alias in raw_data for alias in aliases):
                    merged_data[key] = incoming_data[key]

            locations[index] = normalize_known_location(merged_data) or existing
            self.set_travel_locations([location.to_dict() for location in locations])
            return True

        locations.append(incoming)
        self.set_travel_locations([location.to_dict() for location in locations])
        return True

    def get_travel_profile(self) -> dict[str, Any]:
        """Reads hidden movement values used for mathematically calculated travel."""

        return {
            "move_speed_mph": _bounded_float(
                self.get_setting("travel.move_speed_mph", DEFAULT_MOVE_SPEED_MPH),
                default=DEFAULT_MOVE_SPEED_MPH,
                minimum=0.1,
                maximum=100.0,
            ),
            "travel_mode": str(
                self.get_setting("travel.mode", DEFAULT_TRAVEL_MODE)
            ).strip()
            or DEFAULT_TRAVEL_MODE,
            "speed_multiplier": _bounded_float(
                self.get_setting(
                    "travel.speed_multiplier",
                    DEFAULT_TRAVEL_SPEED_MULTIPLIER,
                ),
                default=DEFAULT_TRAVEL_SPEED_MULTIPLIER,
                minimum=0.1,
                maximum=20.0,
            ),
        }

    def set_travel_mode(self, mode: str, speed_multiplier: Any) -> bool:
        """Updates the hidden current travel mode after a validated story event."""

        clean_mode = str(mode or "").strip()

        if not clean_mode:
            return False

        self.set_setting("travel.mode", clean_mode)
        self.set_setting(
            "travel.speed_multiplier",
            _bounded_float(
                speed_multiplier,
                default=DEFAULT_TRAVEL_SPEED_MULTIPLIER,
                minimum=0.1,
                maximum=20.0,
            ),
        )
        return True

    def _set_default_ai_mode_settings(self) -> None:
        """Stores the default save-specific AI behavior modes."""

        self._set_ai_mode_settings(default_ai_mode_settings())

    def _set_ai_mode_settings(self, raw_settings: dict[str, Any]) -> None:
        """Stores normalized save-specific AI behavior modes."""

        settings = normalize_ai_mode_preferences(raw_settings)
        self.set_setting("ai.text_model", settings["text_model"])
        self.set_setting(
            "ai.model_intelligence",
            settings["model_intelligence"],
        )
        self.set_setting("ai.model_tone", settings["model_tone"])
        self.set_setting("ai.response_length", settings["response_length"])
        self.set_setting(
            "ai.allowed_content_categories",
            settings["allowed_content_categories"],
        )

    def set_setting(self, key: str, value: Any) -> None:
        """
        Stores a user setting as JSON.

        Args:
            key: Setting key.
            value: JSON-serializable setting value.
        """

        if not key.strip():
            LOGGER.error("Attempted to write blank setting key.")
            return

        try:
            encoded = json.dumps(value)
        except TypeError:
            LOGGER.exception("Setting '%s' could not be JSON encoded.", key)
            return

        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO settings (key, value_json)
                VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json
                """,
                (key, encoded),
            )

    def get_setting(self, key: str, default: Any = None) -> Any:
        """
        Reads a user setting.

        Args:
            key: Setting key.
            default: Fallback if setting does not exist or cannot be decoded.

        Returns:
            Decoded setting value or default.
        """

        if not key.strip():
            LOGGER.error("Attempted to read blank setting key.")
            return default

        with self._connect() as connection:
            row = connection.execute(
                "SELECT value_json FROM settings WHERE key = ?",
                (key,),
            ).fetchone()

        if row is None:
            return default

        try:
            return json.loads(str(row["value_json"]))
        except json.JSONDecodeError:
            LOGGER.exception("Setting '%s' contained invalid JSON.", key)
            return default

    def list_settings(self) -> dict[str, Any]:
        """
        Reads all user settings.

        Returns:
            Dictionary of decoded setting values keyed by setting name.
        """

        with self._connect() as connection:
            rows = connection.execute(
                "SELECT key, value_json FROM settings ORDER BY key"
            ).fetchall()

        settings: dict[str, Any] = {}

        for row in rows:
            key = str(row["key"])

            try:
                settings[key] = json.loads(str(row["value_json"]))
            except json.JSONDecodeError:
                LOGGER.exception("Setting '%s' contained invalid JSON.", key)

        return settings

    def set_currency_denominations(self, denominations: Any) -> None:
        """
        Stores player-provided currency denominations.

        Args:
            denominations: Denomination dictionaries with name, plural_name, and value.
        """

        self.set_setting(
            "currency.denominations",
            normalize_currency_denominations(
                denominations,
                fallback_denominations=[],
            ),
        )

    def get_currency_denominations(self) -> list[dict[str, Any]]:
        """
        Reads currency denominations for this save.

        Returns:
            Clean denomination dictionaries sorted from smallest to largest.
        """

        stored_denominations = self.get_setting("currency.denominations", None)

        if stored_denominations is None:
            return normalize_currency_denominations(DEFAULT_CURRENCY_DENOMINATIONS)

        return normalize_currency_denominations(
            stored_denominations,
            fallback_denominations=[],
        )

    def set_calendar_settings(self, settings: Any) -> None:
        """
        Stores player-provided calendar and time-display settings.

        Args:
            settings: Calendar settings dictionary.
        """

        self.set_setting(
            "calendar.settings",
            normalize_calendar_settings(settings),
        )

    def get_calendar_settings(self) -> dict[str, Any]:
        """
        Reads calendar settings for this save.

        Returns:
            Clean calendar settings dictionary.
        """

        return normalize_calendar_settings(
            self.get_setting(
                "calendar.settings",
                DEFAULT_CALENDAR_SETTINGS,
            )
        )

    def set_current_calendar_minute(self, current_minute: int) -> None:
        """Stores the current absolute in-world minute with calendar state."""

        self.set_setting(
            "calendar.current_minute",
            max(0, _safe_int(current_minute, default=DEFAULT_START_ELAPSED_MINUTES)),
        )

    def get_current_calendar_minute(self) -> int:
        """Reads the current absolute in-world minute for this save."""

        stored_minute = self.get_setting(
            "calendar.current_minute",
            DEFAULT_START_ELAPSED_MINUTES,
        )
        return max(0, _safe_int(stored_minute, default=DEFAULT_START_ELAPSED_MINUTES))

    def list_calendar_events(self) -> list[dict[str, Any]]:
        """Returns normalized persistent calendar events for this save."""

        raw_events = self.get_setting("calendar.events", [])
        if not isinstance(raw_events, list):
            return []

        events: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for raw_event in raw_events:
            event = _normalize_calendar_event(raw_event)
            event_id = event.get("event_id", "")
            if not event_id or event_id in seen_ids:
                continue
            seen_ids.add(event_id)
            events.append(event)
        return sorted(
            events,
            key=lambda event: (
                int(event["year"]) if event["recurrence"] != "yearly" else 0,
                int(event["month"]),
                int(event["day"]),
                int(event["time_of_day_minutes"]),
                str(event["title"]).casefold(),
            ),
        )

    def upsert_calendar_event(self, event: Any) -> dict[str, Any] | None:
        """Creates or updates one persistent calendar event."""

        clean_event = _normalize_calendar_event(event)
        if not clean_event.get("event_id") or not clean_event.get("title"):
            LOGGER.warning("Skipped invalid calendar event: %r", event)
            return None

        events = self.list_calendar_events()
        replaced = False
        for index, existing in enumerate(events):
            if existing["event_id"] == clean_event["event_id"]:
                events[index] = clean_event
                replaced = True
                break
        if not replaced:
            events.append(clean_event)
        self.set_setting("calendar.events", events)
        if clean_event["origin"] != "player":
            self.append_history("calendar", f"Saved calendar event: {clean_event['title']}.")
        return clean_event

    def delete_calendar_event(self, event_id: str) -> bool:
        """Deletes one persistent calendar event by stable identifier."""

        clean_id = str(event_id or "").strip()
        events = self.list_calendar_events()
        deleted_event = next(
            (event for event in events if event["event_id"] == clean_id),
            None,
        )
        remaining = [event for event in events if event["event_id"] != clean_id]
        if len(remaining) == len(events):
            return False
        self.set_setting("calendar.events", remaining)
        if deleted_event is not None and deleted_event["origin"] != "player":
            self.append_history("calendar", f"Deleted calendar event: {clean_id}.")
        return True

    def set_player_measurements(self, profile: dict[str, Any]) -> None:
        """Store a character's dimensions and display preferences together."""
        with self.transaction():
            for field, value in normalize_character_measurements(profile).items():
                self.set_setting(f"player.{field}", value)

    def get_player_equipment(self) -> dict[str, str]:
        """Reads current player equipment."""

        return normalize_equipment(
            self.get_setting("player.equipment", {}),
            [item for item in self.list_inventory_items() if is_directly_carried(item)],
        )

    def set_player_equipment(self, equipment: Any) -> dict[str, str]:
        """Stores current player equipment and returns the normalized result."""

        with self.transaction():
            before = self.list_inventory_items()
            accessible = self.list_accessible_inventory_items()
            clean_equipment = normalize_equipment(equipment, accessible)
            names = {name.casefold() for name in clean_equipment.values() if name}
            for item in accessible:
                if item["name"].casefold() not in names or is_directly_carried(item):
                    continue
                item_id = str(item["id"])
                error = move_error(item_id, "actively_carried", self.list_inventory_items(),
                                   self.get_state_value("location", ""), self.player_carrying_capacity_lb(),
                                   self.get_travel_locations(), check_capacity=False)
                if error:
                    raise ValueError(error)
                self._relocate_inventory_item(item_id, "actively_carried")
            self._store_player_equipment(clean_equipment)
            self._check_inventory_capacity(before)
            return clean_equipment

    def _sync_player_equipment(self, *, renamed: tuple[str, str] | None = None) -> None:
        equipment = self.get_setting("player.equipment", {})
        if renamed and isinstance(equipment, dict):
            old_name, new_name = renamed
            equipment = {slot: new_name if str(name).casefold() == old_name.casefold() else name
                         for slot, name in equipment.items()}
        carried = [item for item in self.list_inventory_items() if is_directly_carried(item)]
        self._store_player_equipment(normalize_equipment(equipment, carried))

    def _store_player_equipment(self, equipment: dict[str, str]) -> None:
        self.set_setting("player.equipment", equipment)
        self._sync_inventory_equipped_flags(equipment)

    def _sync_inventory_equipped_flags(self, equipment: dict[str, str]) -> None:
        """Keeps inventory flags aligned with the canonical equipment map."""

        equipped_names = {
            str(item_name).strip().casefold()
            for item_name in equipment.values()
            if str(item_name).strip()
        }

        with self._connect() as connection:
            connection.execute("UPDATE inventory_items SET equipped = 0")

            for item_name in equipped_names:
                connection.execute(
                    """
                    UPDATE inventory_items
                    SET equipped = 1
                    WHERE name = ? COLLATE NOCASE
                    """,
                    (item_name,),
                )




    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Share one connection and commit only at the outermost scope.

        Scopes are local to this repository and thread. Nested scopes join the
        outer transaction; any exception marks it for rollback even if a caller
        catches the exception. Keep network and media work outside this scope.
        """
        state = self._transaction_state
        active_connection = getattr(state, "connection", None)
        if active_connection is not None:
            try:
                yield active_connection
            except BaseException:
                state.rollback_only = True
                raise
            return

        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        state.connection = connection
        state.rollback_only = False
        try:
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("BEGIN")
            yield connection
            if state.rollback_only:
                raise RuntimeError("Repository transaction aborted after a nested failure.")
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            state.connection = None
            state.rollback_only = False
            connection.close()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """Join the active transaction, or commit one standalone operation."""
        with self.transaction() as connection:
            yield connection

    def _initialize_schema(self) -> None:
        """Creates database tables if they do not already exist."""

        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS game_state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS inventory_items (
                    id TEXT PRIMARY KEY NOT NULL DEFAULT ('rec_' || lower(hex(randomblob(16)))),
                    name TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT '',
                    quantity INTEGER NOT NULL DEFAULT 1,
                    equipped INTEGER NOT NULL DEFAULT 0,
                    storage_location TEXT NOT NULL DEFAULT 'actively_carried',
                    description TEXT NOT NULL DEFAULT '',
                    value_base_units INTEGER NOT NULL DEFAULT 0,
                    metadata_json TEXT NOT NULL DEFAULT '{}'
                );

                CREATE TABLE IF NOT EXISTS party_inventory_items (
                    id TEXT PRIMARY KEY NOT NULL DEFAULT ('rec_' || lower(hex(randomblob(16)))),
                    npc_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT '',
                    quantity INTEGER NOT NULL DEFAULT 1,
                    equipped INTEGER NOT NULL DEFAULT 0,
                    equipment_slot TEXT NOT NULL DEFAULT '',
                    storage_location TEXT NOT NULL DEFAULT 'on_person',
                    description TEXT NOT NULL DEFAULT '',
                    value_base_units INTEGER NOT NULL DEFAULT 0,
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    FOREIGN KEY (npc_id) REFERENCES npcs(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_party_inventory_owner
                ON party_inventory_items(npc_id, name COLLATE NOCASE);

                CREATE TABLE IF NOT EXISTS item_catalog (
                    id TEXT PRIMARY KEY NOT NULL DEFAULT ('rec_' || lower(hex(randomblob(16)))),
                    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    category TEXT NOT NULL DEFAULT '',
                    description TEXT NOT NULL DEFAULT '',
                    value_base_units INTEGER NOT NULL DEFAULT 0,
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    first_seen_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS crafting_items (
                    id TEXT PRIMARY KEY NOT NULL DEFAULT ('rec_' || lower(hex(randomblob(16)))),
                    name TEXT NOT NULL UNIQUE,
                    category TEXT NOT NULL DEFAULT 'Material',
                    description TEXT NOT NULL DEFAULT '',
                    location TEXT NOT NULL DEFAULT '',
                    uses_json TEXT NOT NULL DEFAULT '[]',
                    rarity TEXT NOT NULL DEFAULT 'Common',
                    notes TEXT NOT NULL DEFAULT '',
                    value_base_units INTEGER NOT NULL DEFAULT 0,
                    discovered_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS crafting_recipes (
                    id TEXT PRIMARY KEY NOT NULL DEFAULT ('rec_' || lower(hex(randomblob(16)))),
                    name TEXT NOT NULL UNIQUE,
                    ingredients_json TEXT NOT NULL DEFAULT '[]',
                    result TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    value_base_units INTEGER NOT NULL DEFAULT 0,
                    recipe_data_json TEXT NOT NULL DEFAULT '{}',
                    discovered_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS skills (
                    id TEXT PRIMARY KEY NOT NULL DEFAULT ('rec_' || lower(hex(randomblob(16)))),
                    name TEXT NOT NULL UNIQUE,
                    description TEXT NOT NULL DEFAULT '',
                    level INTEGER NOT NULL DEFAULT 1,
                    xp INTEGER NOT NULL DEFAULT 0,
                    bonus INTEGER NOT NULL DEFAULT 1,
                    attribute TEXT NOT NULL DEFAULT 'Intelligence',
                    default_image TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS event_receipts (
                    message_id TEXT NOT NULL, event_key TEXT NOT NULL,
                    result_json TEXT NOT NULL,
                    PRIMARY KEY(message_id, event_key)
                );
                CREATE TABLE IF NOT EXISTS progression_records (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    kind TEXT NOT NULL, source_id TEXT NOT NULL,
                    details_json TEXT NOT NULL, created_at TEXT NOT NULL,
                    UNIQUE(kind, source_id)
                );
                CREATE TABLE IF NOT EXISTS d20_tests (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    attribute TEXT NOT NULL,
                    test_kind TEXT NOT NULL DEFAULT 'check',
                    attribute_modifier INTEGER NOT NULL,
                    skill_bonus INTEGER NOT NULL,
                    rolls_json TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    message_id TEXT NOT NULL DEFAULT '',
                    request_id TEXT NOT NULL UNIQUE,
                    skill_name TEXT NOT NULL,
                    level INTEGER NOT NULL,
                    bonus INTEGER NOT NULL,
                    roll INTEGER NOT NULL,
                    total INTEGER NOT NULL,
                    dc INTEGER NOT NULL,
                    outcome TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS spell_catalog (
                    spell_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    tier INTEGER NOT NULL DEFAULT 0,
                    school TEXT NOT NULL DEFAULT '',
                    description TEXT NOT NULL DEFAULT '',
                    casting_time TEXT NOT NULL DEFAULT 'Action',
                    range_text TEXT NOT NULL DEFAULT '',
                    duration TEXT NOT NULL DEFAULT '',
                    requirements TEXT NOT NULL DEFAULT '',
                    mana_cost INTEGER NOT NULL DEFAULT 0,
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS character_spells (
                    spell_id TEXT PRIMARY KEY,
                    known INTEGER NOT NULL DEFAULT 1,
                    prepared INTEGER NOT NULL DEFAULT 1,
                    favorite INTEGER NOT NULL DEFAULT 0,
                    source TEXT NOT NULL DEFAULT '',
                    learned_at TEXT NOT NULL,
                    FOREIGN KEY (spell_id) REFERENCES spell_catalog(spell_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS magic_resource_pools (
                    pool_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    resource_type TEXT NOT NULL,
                    tier INTEGER NOT NULL DEFAULT 0,
                    current_amount INTEGER NOT NULL DEFAULT 0,
                    maximum_amount INTEGER NOT NULL DEFAULT 0,
                    recovery_rule TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS spell_cast_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    spell_id TEXT NOT NULL,
                    cast_tier INTEGER NOT NULL DEFAULT 0,
                    pool_id TEXT NOT NULL DEFAULT '',
                    amount_spent INTEGER NOT NULL DEFAULT 0,
                    target TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'cast',
                    message_id TEXT NOT NULL DEFAULT '',
                    cast_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS magic_advancement_history (
                    advancement_id TEXT PRIMARY KEY,
                    category TEXT NOT NULL,
                    significance TEXT NOT NULL DEFAULT 'meaningful',
                    reason TEXT NOT NULL,
                    spell_id TEXT NOT NULL DEFAULT '',
                    source TEXT NOT NULL DEFAULT '',
                    message_id TEXT NOT NULL DEFAULT '',
                    elapsed_minutes INTEGER NOT NULL DEFAULT -1,
                    dedupe_key TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS active_magic_effects (
                    effect_id TEXT PRIMARY KEY,
                    spell_id TEXT NOT NULL DEFAULT '',
                    name TEXT NOT NULL,
                    target TEXT NOT NULL DEFAULT '',
                    description TEXT NOT NULL DEFAULT '',
                    start_elapsed_minutes INTEGER NOT NULL DEFAULT -1,
                    end_elapsed_minutes INTEGER NOT NULL DEFAULT -1,
                    requires_concentration INTEGER NOT NULL DEFAULT 0,
                    active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS timed_events (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL COLLATE NOCASE,
                    location TEXT NOT NULL COLLATE NOCASE,
                    location_id TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT 'Process',
                    quantity INTEGER NOT NULL DEFAULT -1 CHECK(quantity >= -1),
                    quantity_unit TEXT NOT NULL DEFAULT '',
                    quantity_is_estimate INTEGER NOT NULL DEFAULT 0 CHECK(quantity_is_estimate IN (0,1)),
                    current_state TEXT NOT NULL,
                    next_state TEXT NOT NULL,
                    ready_at_minute INTEGER NOT NULL DEFAULT -1 CHECK(ready_at_minute >= -1),
                    notes TEXT NOT NULL DEFAULT '',
                    lifecycle TEXT NOT NULL DEFAULT 'active' CHECK(lifecycle IN ('active','completed','cancelled')),
                    is_estimate INTEGER NOT NULL DEFAULT 1 CHECK(is_estimate IN (0,1)),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(name, location_id)
                );

                CREATE TABLE IF NOT EXISTS active_tasks (
                    id TEXT PRIMARY KEY NOT NULL DEFAULT ('rec_' || lower(hex(randomblob(16)))),
                    name TEXT NOT NULL UNIQUE,
                    category TEXT NOT NULL DEFAULT 'Task',
                    status TEXT NOT NULL DEFAULT 'Active',
                    description TEXT NOT NULL DEFAULT '',
                    requester TEXT NOT NULL DEFAULT '',
                    location TEXT NOT NULL DEFAULT '',
                    reward TEXT NOT NULL DEFAULT '',
                    due_date TEXT NOT NULL DEFAULT '',
                    due_elapsed_minutes INTEGER NOT NULL DEFAULT -1,
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    completed_at TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS npcs (
                    id TEXT PRIMARY KEY NOT NULL,
                    name TEXT NOT NULL,
                    display_name TEXT NOT NULL DEFAULT '',
                    role TEXT NOT NULL DEFAULT '',
                    location TEXT NOT NULL DEFAULT '',
                    public_description TEXT NOT NULL DEFAULT '',
                    player_facing_information TEXT NOT NULL DEFAULT '',
                    gender_identity TEXT NOT NULL DEFAULT '',
                    age TEXT NOT NULL DEFAULT '',
                    species TEXT NOT NULL DEFAULT '',
                    knowledge_scope_json TEXT NOT NULL DEFAULT '[]',
                    known_facts_json TEXT NOT NULL DEFAULT '[]',
                    disposition TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS merchant_profiles (
                    npc_id TEXT PRIMARY KEY,
                    can_sell INTEGER NOT NULL DEFAULT 0,
                    can_buy INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY (npc_id) REFERENCES npcs(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS merchant_stock (
                    stock_id TEXT PRIMARY KEY,
                    npc_id TEXT NOT NULL,
                    item_id TEXT NOT NULL,
                    item_name TEXT NOT NULL,
                    quantity INTEGER NOT NULL DEFAULT 0,
                    unit_price_base_units INTEGER NOT NULL DEFAULT 0,
                    active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY (npc_id) REFERENCES npcs(id) ON DELETE CASCADE,
                    FOREIGN KEY (item_id) REFERENCES item_catalog(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_merchant_stock_npc
                ON merchant_stock(npc_id, active, item_name COLLATE NOCASE);

                CREATE TABLE IF NOT EXISTS merchant_buy_offers (
                    offer_id TEXT PRIMARY KEY,
                    npc_id TEXT NOT NULL,
                    item_id TEXT NOT NULL,
                    item_name TEXT NOT NULL,
                    unit_price_base_units INTEGER NOT NULL DEFAULT 0,
                    max_quantity INTEGER NOT NULL DEFAULT 0,
                    active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY (npc_id) REFERENCES npcs(id) ON DELETE CASCADE,
                    FOREIGN KEY (item_id) REFERENCES item_catalog(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS merchant_transactions (
                    transaction_id TEXT PRIMARY KEY,
                    npc_id TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    reference_id TEXT NOT NULL,
                    item_id TEXT NOT NULL,
                    item_name TEXT NOT NULL,
                    quantity INTEGER NOT NULL,
                    unit_price_base_units INTEGER NOT NULL,
                    total_base_units INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (npc_id) REFERENCES npcs(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS party_members (
                    npc_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL DEFAULT 'Active',
                    combat_style TEXT NOT NULL DEFAULT '',
                    skills_json TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY (npc_id) REFERENCES npcs(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS gm_secrets (
                    secret_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    details TEXT NOT NULL,
                    reveal_condition TEXT NOT NULL DEFAULT '',
                    related_npc_ids_json TEXT NOT NULL DEFAULT '[]',
                    related_locations_json TEXT NOT NULL DEFAULT '[]',
                    status TEXT NOT NULL DEFAULT 'active',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS miscellaneous (
                    misc_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT 'Miscellaneous',
                    details TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS history_entries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    message_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    content TEXT NOT NULL,
                    sound_effect_cues_json TEXT NOT NULL DEFAULT '[]',
                    speaker_cues_json TEXT NOT NULL DEFAULT '[]',
                    hidden INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    turn_id TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS history_subjects (
                    history_id INTEGER NOT NULL REFERENCES history_entries(id) ON DELETE CASCADE,
                    subject_type TEXT NOT NULL,
                    subject_id TEXT NOT NULL,
                    PRIMARY KEY (history_id, subject_type, subject_id)
                );
                CREATE INDEX IF NOT EXISTS idx_history_subject_lookup
                ON history_subjects(subject_type, subject_id, history_id DESC);

                CREATE TABLE IF NOT EXISTS mechanical_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    message_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    message TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_history_kind_id
                ON history_entries(kind, id);

                CREATE TABLE IF NOT EXISTS message_snapshots (
                    message_id TEXT PRIMARY KEY,
                    snapshot_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS visual_assets (
                    asset_id TEXT PRIMARY KEY,
                    subject_type TEXT NOT NULL,
                    subject_key TEXT NOT NULL,
                    display_name TEXT NOT NULL,
                    descriptor_hash TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    prompt TEXT NOT NULL,
                    model TEXT NOT NULL,
                    image_style TEXT NOT NULL DEFAULT '',
                    visual_description TEXT NOT NULL DEFAULT '',
                    basic_name TEXT NOT NULL DEFAULT '',
                    resolution_tier TEXT NOT NULL DEFAULT '',
                    image_genre TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'queued',
                    error_message TEXT NOT NULL DEFAULT '',
                    width INTEGER NOT NULL DEFAULT 0,
                    height INTEGER NOT NULL DEFAULT 0,
                    generation_requested INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS bestiary (
                    creature_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    details TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_visual_assets_subject
                ON visual_assets(subject_type, subject_key, updated_at);

                CREATE TABLE IF NOT EXISTS message_visual_assets (
                    message_id TEXT NOT NULL,
                    asset_id TEXT NOT NULL,
                    PRIMARY KEY (message_id, asset_id),
                    FOREIGN KEY (asset_id) REFERENCES visual_assets(asset_id) ON DELETE CASCADE
                );

                DROP TABLE IF EXISTS alchemy_notes;
                DROP TABLE IF EXISTS alchemy_reagents;
                DROP TABLE IF EXISTS alchemy_recipes;
                """
            )
            _ensure_column(connection, "skills", "attribute", "TEXT NOT NULL DEFAULT 'Intelligence'")
            _ensure_column(connection, "d20_tests", "survival_modifier", "INTEGER NOT NULL DEFAULT 0")
            _ensure_column(connection, "d20_tests", "survival_values_json", "TEXT NOT NULL DEFAULT '{}'")
            _ensure_column(connection, "skills", "default_image", "TEXT NOT NULL DEFAULT ''")
            _ensure_column(
                connection,
                "visual_assets",
                "generation_requested",
                "INTEGER NOT NULL DEFAULT 0",
            )
            _ensure_column(
                connection,
                "visual_assets",
                "image_style",
                "TEXT NOT NULL DEFAULT ''",
            )
            _ensure_column(
                connection,
                "visual_assets",
                "visual_description",
                "TEXT NOT NULL DEFAULT ''",
            )
            _ensure_column(
                connection,
                "visual_assets",
                "basic_name",
                "TEXT NOT NULL DEFAULT ''",
            )
            _ensure_column(
                connection,
                "visual_assets",
                "resolution_tier",
                "TEXT NOT NULL DEFAULT ''",
            )
            _ensure_column(connection, "visual_assets", "image_genre", "TEXT NOT NULL DEFAULT ''")
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_visual_assets_reuse
                ON visual_assets(subject_type, image_style, resolution_tier, status)
                """
            )
            _ensure_column(
                connection,
                "inventory_items",
                "value_base_units",
                "INTEGER NOT NULL DEFAULT 0",
            )
            _ensure_column(
                connection,
                "crafting_items",
                "category",
                "TEXT NOT NULL DEFAULT 'Material'",
            )
            _ensure_column(
                connection,
                "crafting_items",
                "rarity",
                "TEXT NOT NULL DEFAULT 'Common'",
            )
            _ensure_column(
                connection,
                "crafting_items",
                "notes",
                "TEXT NOT NULL DEFAULT ''",
            )
            _ensure_column(
                connection,
                "crafting_items",
                "value_base_units",
                "INTEGER NOT NULL DEFAULT 0",
            )
            _ensure_column(
                connection,
                "crafting_recipes",
                "value_base_units",
                "INTEGER NOT NULL DEFAULT 0",
            )
            _ensure_column(
                connection,
                "crafting_recipes",
                "recipe_data_json",
                "TEXT NOT NULL DEFAULT '{}'",
            )
            _ensure_column(
                connection,
                "inventory_items",
                "metadata_json",
                "TEXT NOT NULL DEFAULT '{}'",
            )
            _ensure_column(
                connection,
                "inventory_items",
                "storage_location",
                "TEXT NOT NULL DEFAULT 'actively_carried'",
            )
            _ensure_column(
                connection,
                "inventory_items",
                "equipped",
                "INTEGER NOT NULL DEFAULT 0",
            )
            _ensure_column(
                connection,
                "item_catalog",
                "metadata_json",
                "TEXT NOT NULL DEFAULT '{}'",
            )
            _ensure_column(
                connection,
                "npcs",
                "display_name",
                "TEXT NOT NULL DEFAULT ''",
            )
            _ensure_column(
                connection,
                "history_entries",
                "message_id",
                "TEXT NOT NULL DEFAULT ''",
            )
            _ensure_column(connection, "history_entries", "turn_id", "TEXT NOT NULL DEFAULT ''")
            _ensure_column(connection, "history_entries", "suggested_actions_json", "TEXT NOT NULL DEFAULT '[]'")
            _ensure_column(connection, "history_entries", "game_time", "TEXT NOT NULL DEFAULT ''")
            connection.execute("CREATE INDEX IF NOT EXISTS idx_history_turn ON history_entries(turn_id)")
            _ensure_column(
                connection,
                "history_entries",
                "sound_effect_cues_json",
                "TEXT NOT NULL DEFAULT '[]'",
            )
            _ensure_column(
                connection,
                "history_entries",
                "speaker_cues_json",
                "TEXT NOT NULL DEFAULT '[]'",
            )
            _ensure_column(
                connection,
                "history_entries",
                "hidden",
                "INTEGER NOT NULL DEFAULT 0",
            )
            _ensure_column(
                connection,
                "mechanical_events",
                "message_id",
                "TEXT NOT NULL DEFAULT ''",
            )
            _ensure_column(
                connection,
                "npcs",
                "player_facing_information",
                "TEXT NOT NULL DEFAULT ''",
            )
            _ensure_column(
                connection,
                "npcs",
                "gender_identity",
                "TEXT NOT NULL DEFAULT ''",
            )
            _ensure_column(
                connection,
                "npcs",
                "age",
                "TEXT NOT NULL DEFAULT ''",
            )
            _ensure_column(
                connection,
                "npcs",
                "species",
                "TEXT NOT NULL DEFAULT ''",
            )
            _ensure_column(
                connection,
                "active_tasks",
                "due_elapsed_minutes",
                "INTEGER NOT NULL DEFAULT -1",
            )
            self._migrate_calendar_minute_from_game_state(connection)
            self._migrate_legacy_spells(connection)
            self._coalesce_inventory_stacks(connection)
            self._seed_item_catalog_from_inventory(connection)
            self._synchronize_item_identity_metadata(connection)
            synchronize_container_records(connection, _upsert_item_catalog_entry)

    def _migrate_calendar_minute_from_game_state(
        self,
        connection: sqlite3.Connection,
    ) -> None:
        """Moves legacy current-time storage out of game_state."""

        legacy_row = connection.execute(
            "SELECT value FROM game_state WHERE key = ?",
            ("elapsed_minutes",),
        ).fetchone()

        if legacy_row is not None:
            existing_row = connection.execute(
                "SELECT value_json FROM settings WHERE key = ?",
                ("calendar.current_minute",),
            ).fetchone()
            if existing_row is None:
                current_minute = max(
                    0,
                    _safe_int(
                        legacy_row["value"],
                        default=DEFAULT_START_ELAPSED_MINUTES,
                    ),
                )
                connection.execute(
                    """
                    INSERT INTO settings (key, value_json)
                    VALUES (?, ?)
                    ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json
                    """,
                    ("calendar.current_minute", json.dumps(current_minute)),
                )

        connection.execute(
            "DELETE FROM game_state WHERE key = ?",
            ("elapsed_minutes",),
        )

    def _migrate_legacy_spells(self, connection: sqlite3.Connection) -> None:
        """Moves legacy spell.<name>.known flags into the relational magic model."""

        rows = connection.execute(
            "SELECT key, value FROM game_state WHERE key LIKE 'spell.%.known'"
        ).fetchall()
        timestamp = datetime.now().isoformat(timespec="seconds")
        migrated_any = False
        for row in rows:
            if str(row["value"]).strip().casefold() not in {"true", "1", "yes"}:
                continue
            key = str(row["key"])
            name = key.removeprefix("spell.").removesuffix(".known").strip()
            if not name:
                continue
            existing = connection.execute(
                "SELECT spell_id FROM spell_catalog WHERE name = ? COLLATE NOCASE",
                (name,),
            ).fetchone()
            spell_id = (
                str(existing["spell_id"])
                if existing is not None
                else f"spell_{uuid.uuid4().hex}"
            )
            connection.execute(
                """
                INSERT OR IGNORE INTO spell_catalog (
                    spell_id, name, tier, description, created_at, updated_at
                ) VALUES (?, ?, 0, 'Imported from legacy spell knowledge.', ?, ?)
                """,
                (spell_id, name, timestamp, timestamp),
            )
            connection.execute(
                """
                INSERT OR IGNORE INTO character_spells (
                    spell_id, known, prepared, source, learned_at
                ) VALUES (?, 1, 1, 'Legacy save migration', ?)
                """,
                (spell_id, timestamp),
            )
            migrated_any = True
        if migrated_any:
            existing_configuration = connection.execute(
                "SELECT 1 FROM settings WHERE key = 'magic.configuration'"
            ).fetchone()
            if existing_configuration is None:
                connection.execute(
                    "INSERT INTO settings (key, value_json) VALUES (?, ?)",
                    (
                        "magic.configuration",
                        json.dumps(
                            normalize_magic_setup(
                                {"enabled": True, "casting_mode": "narrative"}
                            )
                        ),
                    ),
                )
        connection.execute("DELETE FROM game_state WHERE key LIKE 'spell.%.known'")

    def _coalesce_inventory_stacks(self, connection: sqlite3.Connection) -> None:
        """Merges duplicate inventory rows by case-insensitive item name."""

        rows = connection.execute(
            """
            SELECT
                id,
                name,
                category,
                quantity,
                description,
                value_base_units,
                metadata_json
            FROM inventory_items
            ORDER BY name COLLATE NOCASE, id ASC
            """
        ).fetchall()
        groups: dict[str, list[sqlite3.Row]] = {}

        for row in rows:
            groups.setdefault(str(row["name"]).casefold(), []).append(row)

        for matching_rows in groups.values():
            if len(matching_rows) <= 1:
                continue

            primary_row = matching_rows[0]
            duplicate_ids = [row["id"] for row in matching_rows[1:]]
            merged_quantity = sum(int(row["quantity"]) for row in matching_rows)
            merged_category = next(
                (
                    str(row["category"]).strip()
                    for row in matching_rows
                    if str(row["category"]).strip()
                ),
                "",
            )
            merged_description = next(
                (
                    str(row["description"]).strip()
                    for row in matching_rows
                    if str(row["description"]).strip()
                ),
                "",
            )
            merged_value = max(int(row["value_base_units"]) for row in matching_rows)
            merged_metadata = next(
                (
                    str(row["metadata_json"])
                    for row in matching_rows
                    if str(row["metadata_json"]).strip()
                    and str(row["metadata_json"]).strip() != "{}"
                ),
                "{}",
            )
            connection.execute(
                """
                UPDATE inventory_items
                SET category = ?,
                    quantity = ?,
                    description = ?,
                    value_base_units = ?,
                    metadata_json = ?
                WHERE id = ?
                """,
                (
                    merged_category,
                    merged_quantity,
                    merged_description,
                    merged_value,
                    merged_metadata,
                    primary_row["id"],
                ),
            )
            placeholders = ", ".join("?" for _ in duplicate_ids)
            connection.execute(
                f"DELETE FROM inventory_items WHERE id IN ({placeholders})",
                duplicate_ids,
            )

    def _seed_item_catalog_from_inventory(self, connection: sqlite3.Connection) -> None:
        """Ensures existing inventory rows are represented in the item catalog."""

        rows = connection.execute(
            """
            SELECT name, category, description, value_base_units, metadata_json
            FROM inventory_items
            ORDER BY id ASC
            """
        ).fetchall()

        for row in rows:
            _upsert_item_catalog_entry(
                connection,
                name=str(row["name"]),
                category=str(row["category"]),
                description=str(row["description"]),
                value_base_units=int(row["value_base_units"]),
                metadata=_decode_json_dict(row["metadata_json"], "inventory item metadata"),
            )

    def _synchronize_item_identity_metadata(self, connection: sqlite3.Connection) -> None:
        """Backfills one stable UUID across catalog and matching inventory rows."""

        catalog_rows = connection.execute(
            "SELECT id, name, metadata_json FROM item_catalog ORDER BY id ASC"
        ).fetchall()
        for row in catalog_rows:
            catalog_metadata = _decode_json_dict(row["metadata_json"], "item catalog metadata")
            item_uuid = str(catalog_metadata.get("item_uuid", "")).strip() or str(uuid.uuid4())
            catalog_metadata["item_uuid"] = item_uuid
            connection.execute(
                "UPDATE item_catalog SET metadata_json = ? WHERE id = ?",
                (_encode_json_dict(catalog_metadata), row["id"]),
            )
            inventory_rows = connection.execute(
                "SELECT id, metadata_json FROM inventory_items WHERE name = ? COLLATE NOCASE",
                (row["name"],),
            ).fetchall()
            for inventory_row in inventory_rows:
                inventory_metadata = _decode_json_dict(
                    inventory_row["metadata_json"], "inventory item metadata"
                )
                inventory_metadata["item_uuid"] = item_uuid
                connection.execute(
                    "UPDATE inventory_items SET metadata_json = ? WHERE id = ?",
                    (_encode_json_dict(inventory_metadata), inventory_row["id"]),
                )


def _quote_sql_identifier(value: str) -> str:
    """Quotes an identifier read from SQLite's own schema metadata."""

    return '"' + str(value).replace('"', '""') + '"'


def _slugify(value: str) -> str:
    """
    Converts text into a filesystem-safe slug.

    Args:
        value: Input text.

    Returns:
        Filesystem-safe slug.
    """

    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "_", value.strip())
    cleaned = cleaned.strip("_")

    if not cleaned:
        LOGGER.warning("Blank save title slugified to default name.")
        return "New_Adventure"

    return cleaned[:40]


def _normalize_save_title(value: str) -> str:
    """Normalizes player-facing save titles for uniqueness checks."""

    return re.sub(r"\s+", " ", value.strip()).casefold()


def _unique_save_dir(saves_dir: Path, safe_title: str, timestamp: str) -> Path:
    """Returns a save directory path that does not collide on disk."""

    save_dir = saves_dir / f"{safe_title}_{timestamp}"

    if not save_dir.exists():
        return save_dir

    suffix = 2
    while True:
        candidate = saves_dir / f"{safe_title}_{timestamp}_{suffix}"
        if not candidate.exists():
            return candidate
        suffix += 1


def _npc_id_from_parts(name: str, role: str, location: str) -> str:
    """Builds a stable NPC id from visible NPC information."""

    raw_value = "_".join(
        part.strip()
        for part in [name, role, location]
        if part.strip()
    )
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "_", raw_value.casefold()).strip("_")

    if not cleaned:
        return "unknown_npc"

    return cleaned[:80]


def _gm_secret_id(value: str) -> str:
    """Builds a stable internal id for AI-only secret memory."""

    cleaned = re.sub(r"[^a-zA-Z0-9]+", "_", value.strip().casefold()).strip("_")
    return (cleaned or "unnamed_secret")[:100]


def _miscellaneous_id(value: str) -> str:
    """Builds a stable id for one miscellaneous world-lore record."""

    cleaned = re.sub(r"[^a-zA-Z0-9]+", "_", value.strip().casefold()).strip("_")
    return (cleaned or "unnamed_miscellaneous_entry")[:100]


def _bestiary_id(value: str) -> str:
    """Builds a stable id for one Bestiary creature."""

    cleaned = "_".join(str(value).strip().casefold().split())
    return (cleaned or "unnamed_creature")[:100]


def _normalize_miscellaneous_category(value: str) -> str:
    """Normalizes public creature-lore aliases into the Bestiary category."""

    cleaned = " ".join(str(value or "").strip().split()) or "Miscellaneous"
    if cleaned.casefold() in {
        "creature",
        "creatures",
        "monster",
        "monsters",
        "beast",
        "beasts",
    }:
        return "Creature"
    return cleaned


def _fallback_npc_display_name(name: str, role: str) -> str:
    """Chooses a player-visible fallback when the model did not provide one."""

    clean_name = name.strip()
    clean_role = role.strip()

    if clean_name and not _looks_like_internal_npc_name(clean_name):
        return clean_name

    return clean_role or clean_name or "Unknown NPC"


def _looks_like_internal_npc_name(value: str) -> bool:
    """Returns True for slug-like model identifiers such as copper_kettle_bartender."""

    clean_value = value.strip()

    if "_" not in clean_value:
        return False

    return bool(re.fullmatch(r"[a-z0-9_]+", clean_value))


def _coalesce_npc_profiles(npcs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Collapses obvious duplicate NPC rows for player-facing and AI context lists."""

    coalesced: list[dict[str, Any]] = []

    for npc in npcs:
        match_index = next(
            (
                index
                for index, existing in enumerate(coalesced)
                if _npc_match_score(
                    name=str(npc.get("name", "")),
                    display_name=str(npc.get("display_name", "")),
                    role=str(npc.get("role", "")),
                    location=str(npc.get("location", "")),
                    existing_name=str(existing.get("name", "")),
                    existing_display_name=str(existing.get("display_name", "")),
                    existing_role=str(existing.get("role", "")),
                    existing_location=str(existing.get("location", "")),
                )
                >= 8
            ),
            None,
        )

        if match_index is None:
            coalesced.append(dict(npc))
        else:
            coalesced[match_index] = _merge_npc_profiles(coalesced[match_index], npc)

    return coalesced


def _merge_npc_profiles(
    first: dict[str, Any],
    second: dict[str, Any],
) -> dict[str, Any]:
    """Merges two likely duplicate NPC profiles without mutating the database."""

    primary, secondary = _preferred_npc_profile(first, second)
    merged = dict(primary)

    for key in ["name", "display_name", "role", "location", "disposition"]:
        if not str(merged.get(key, "")).strip() and str(secondary.get(key, "")).strip():
            merged[key] = secondary[key]

    for key in ["public_description", "player_facing_information"]:
        primary_text = str(merged.get(key, "")).strip()
        secondary_text = str(secondary.get(key, "")).strip()

        if len(secondary_text) > len(primary_text):
            merged[key] = secondary_text

    merged["knowledge_scope"] = _merge_string_lists(
        list(first.get("knowledge_scope", [])),
        list(second.get("knowledge_scope", [])),
    )
    merged["known_facts"] = _merge_string_lists(
        list(first.get("known_facts", [])),
        list(second.get("known_facts", [])),
    )
    merged["updated_at"] = max(
        str(first.get("updated_at", "")),
        str(second.get("updated_at", "")),
    )

    return merged


def _preferred_npc_profile(
    first: dict[str, Any],
    second: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Picks the profile whose identifier looks more stable."""

    first_id = str(first.get("id", ""))
    second_id = str(second.get("id", ""))

    if len(second_id) < len(first_id):
        return second, first

    return first, second


def _npc_match_score(
    *,
    name: str,
    display_name: str,
    role: str,
    location: str,
    existing_name: str,
    existing_display_name: str,
    existing_role: str,
    existing_location: str,
) -> int:
    """Scores whether two NPC descriptions appear to be the same person."""

    score = 0

    if location.strip().casefold() == existing_location.strip().casefold():
        score += 4

    if role.strip() and role.strip().casefold() == existing_role.strip().casefold():
        score += 4

    requested_aliases = _npc_aliases(name, display_name)
    existing_aliases = _npc_aliases(existing_name, existing_display_name)

    if requested_aliases and existing_aliases:
        if requested_aliases.intersection(existing_aliases):
            score += 6
        elif _tokens_for_match(" ".join(requested_aliases)).intersection(
            _tokens_for_match(" ".join(existing_aliases))
        ):
            score += 2

    requested_internal_names = _npc_aliases(name)
    existing_internal_names = _npc_aliases(existing_name)

    if _has_alias_containment(requested_internal_names, existing_internal_names):
        score += 5

    return score


def _npc_aliases(*values: str) -> set[str]:
    """Returns clean case-folded NPC aliases."""

    return {
        str(value).strip().casefold()
        for value in values
        if str(value).strip()
    }


def _has_alias_containment(
    requested_aliases: set[str],
    existing_aliases: set[str],
) -> bool:
    """Returns True when one NPC alias is an expanded form of another."""

    for requested_alias in requested_aliases:
        for existing_alias in existing_aliases:
            if (
                len(requested_alias) >= 4
                and len(existing_alias) >= 4
                and (
                    requested_alias in existing_alias
                    or existing_alias in requested_alias
                )
            ):
                return True

    return False


def _tokens_for_match(value: str) -> set[str]:
    """Returns stable-ish tokens useful for loose NPC identity matching."""

    return {
        token
        for token in re.split(r"[^a-zA-Z0-9']+", value.casefold())
        if len(token) >= 4
    }


def _clean_string_list(values: list[str]) -> list[str]:
    """Returns a clean, de-duplicated string list."""

    clean_values: list[str] = []
    seen: set[str] = set()

    for value in values:
        clean_value = str(value).strip()
        lookup = clean_value.casefold()

        if clean_value and lookup not in seen:
            clean_values.append(clean_value)
            seen.add(lookup)

    return clean_values


def _merge_string_lists(existing: list[str], additions: list[str]) -> list[str]:
    """Merges existing and new string lists without case-insensitive duplicates."""

    return _clean_string_list([*existing, *additions])


def _safe_int(value: Any, *, default: int = -1) -> int:
    """Safely converts a value to int."""

    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _safe_bool(value: Any, *, default: bool) -> bool:
    """Safely converts a saved value to bool."""

    if isinstance(value, bool):
        return value

    if isinstance(value, str):
        normalized = value.strip().casefold()

        if normalized in {"true", "1", "yes", "on"}:
            return True

        if normalized in {"false", "0", "no", "off", ""}:
            return False

    return default


def _ensure_column(
    connection: sqlite3.Connection,
    table_name: str,
    column_name: str,
    column_definition: str,
) -> None:
    """Adds a SQLite column when an existing save predates it."""

    rows = connection.execute(f"PRAGMA table_info({table_name})").fetchall()
    existing_columns = {str(row["name"]) for row in rows}

    if column_name in existing_columns:
        return

    connection.execute(
        f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_definition}"
    )


def _upsert_item_catalog_entry(
    connection: sqlite3.Connection,
    *,
    name: str,
    category: str = "",
    description: str = "",
    value_base_units: int = 0,
    metadata: Any | None = None,
) -> str:
    """Adds or updates the durable item definition catalog."""

    clean_name = name.strip()

    if not clean_name:
        return ""

    clean_category = category.strip()
    clean_description = description.strip()
    clean_value = max(0, _safe_int(value_base_units, default=0) or 0)
    raw_metadata = metadata if isinstance(metadata, dict) else {}
    clean_metadata = normalize_item_metadata(
        metadata,
        name=clean_name,
        category=clean_category,
        description=clean_description,
    )
    # Storage belongs to the current inventory instance, never the durable catalog.
    clean_metadata.pop("storage_location", None)
    clean_metadata.pop("container_id", None)
    clean_metadata.pop("manifest_name", None)
    # Keep a stable, AI-facing identity separate from the player-visible name.
    clean_metadata["item_uuid"] = str(raw_metadata.get("item_uuid", "")).strip() or str(uuid.uuid4())
    metadata_json = _encode_json_dict(clean_metadata)
    now = datetime.now().isoformat(timespec="seconds")
    row = connection.execute(
        """
        SELECT id, category, description, value_base_units, metadata_json, first_seen_at
        FROM item_catalog
        WHERE name = ? COLLATE NOCASE OR json_extract(metadata_json, '$.item_uuid') = ?
        ORDER BY id ASC
        LIMIT 1
        """,
        (clean_name, str(raw_metadata.get("item_uuid", "") or "")),
    ).fetchone()

    if row is None:
        connection.execute(
            """
            INSERT INTO item_catalog (
                name,
                category,
                description,
                value_base_units,
                metadata_json,
                first_seen_at,
                updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                clean_name,
                clean_category,
                clean_description,
                clean_value,
                metadata_json,
                now,
                now,
            ),
        )
        return str(
            connection.execute(
                "SELECT id FROM item_catalog WHERE name = ? COLLATE NOCASE",
                (clean_name,),
            ).fetchone()["id"]
        )

    existing_metadata = _decode_json_dict(
        row["metadata_json"],
        "item catalog metadata",
    )
    for field in ("moveable", "storable", "weight_lb", "carrying_capacity_lb", "equipment_slot", "default_image", "skill_book"):
        if field not in raw_metadata and field in existing_metadata:
            clean_metadata[field] = existing_metadata[field]
    if not str(raw_metadata.get("item_uuid", "")).strip():
        clean_metadata["item_uuid"] = str(
            existing_metadata.get("item_uuid", clean_metadata["item_uuid"])
        ).strip()
    metadata_json = _encode_json_dict(clean_metadata)

    connection.execute(
        """
        UPDATE item_catalog
        SET name = ?,
            category = ?,
            description = ?,
            value_base_units = ?,
            metadata_json = ?,
            updated_at = ?
        WHERE id = ?
        """,
        (
            clean_name,
            clean_category or str(row["category"]),
            clean_description or str(row["description"]),
            clean_value if clean_value > 0 else int(row["value_base_units"]),
            metadata_json,
            now,
            row["id"],
        ),
    )
    return str(row["id"])


def _inventory_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    """Converts an inventory row to a plain dictionary."""

    metadata = _decode_json_dict(row["metadata_json"], "inventory item metadata")
    metadata["quantity_unit"] = _inventory_quantity_unit(metadata)
    storage_location = _clean_storage_location(row["storage_location"])
    metadata["storage_location"] = storage_location
    normalized_metadata = normalize_item_metadata(
        metadata,
        name=str(row["name"]),
        category=str(row["category"]),
        description=str(row["description"]),
    )
    normalized_metadata["quantity_unit"] = metadata["quantity_unit"]
    normalized_metadata["storage_location"] = storage_location
    normalized_metadata["item_uuid"] = str(metadata.get("item_uuid", "")).strip()
    return {
        "id": row["id"],
        "name": row["name"],
        "category": row["category"],
        "quantity": row["quantity"],
        "quantity_unit": metadata["quantity_unit"],
        "storage_location": storage_location,
        "equipped": bool(row["equipped"]),
        "description": row["description"],
        "value_base_units": row["value_base_units"],
        "metadata": normalized_metadata,
    }


def _item_catalog_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    """Converts an item catalog row to a plain dictionary."""

    metadata = _decode_json_dict(row["metadata_json"], "item catalog metadata")
    metadata.setdefault("item_uuid", str(uuid.uuid5(uuid.NAMESPACE_URL, f"ai-adventure:item:{row['id']}")))
    normalized_metadata = normalize_item_metadata(
        metadata,
        name=str(row["name"]),
        category=str(row["category"]),
        description=str(row["description"]),
    )
    normalized_metadata["item_uuid"] = str(metadata["item_uuid"])
    return {
        "id": row["id"],
        "name": row["name"],
        "category": row["category"],
        "description": row["description"],
        "value_base_units": row["value_base_units"],
        "metadata": normalized_metadata,
        "first_seen_at": row["first_seen_at"],
        "updated_at": row["updated_at"],
    }


class _NpcIdentityDict(dict[str, Any]):
    """NPC records expose only ``id`` while tolerating legacy in-process reads."""

    def __getitem__(self, key: str) -> Any:
        return super().__getitem__("id" if key == "npc_id" else key)

    def get(self, key: str, default: Any = None) -> Any:
        return super().get("id" if key == "npc_id" else key, default)


def _npc_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    """Converts an NPC database row to a plain dictionary."""

    return _NpcIdentityDict({
        "id": row["id"],
        "name": row["name"],
        "display_name": row["display_name"],
        "role": row["role"],
        "location": row["location"],
        "public_description": row["public_description"],
        "player_facing_information": row["player_facing_information"],
        "gender_identity": row["gender_identity"],
        "age": row["age"],
        "species": row["species"],
        "knowledge_scope": _decode_string_list(
            row["knowledge_scope_json"],
            "npc knowledge scope",
        ),
        "known_facts": _decode_string_list(row["known_facts_json"], "npc known facts"),
        "disposition": row["disposition"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    })


def _party_member_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    """Converts a joined party/NPC row to one player-safe party record."""

    return {
        "npc_id": row["npc_id"],
        "name": row["name"],
        "display_name": row["display_name"] or row["name"] or "Unknown NPC",
        "role": row["role"],
        "location": row["location"],
        "description": row["public_description"],
        "notes": row["player_facing_information"],
        "gender_identity": row["gender_identity"],
        "age": row["age"],
        "species": row["species"],
        "status": row["status"],
        "combat_style": row["combat_style"],
        "skills": _decode_string_list(row["skills_json"], "party skills"),
        "party_created_at": row["party_created_at"],
        "party_updated_at": row["party_updated_at"],
    }


def _party_inventory_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    """Converts a dedicated party-inventory row to a player-safe dictionary."""

    metadata = _decode_json_dict(
        row["metadata_json"],
        "party inventory item metadata",
    )
    metadata["quantity_unit"] = _inventory_quantity_unit(metadata)
    storage_location = _clean_storage_location(row["storage_location"])
    metadata["storage_location"] = storage_location
    metadata["item_uuid"] = str(metadata.get("item_uuid", "")).strip()
    normalized_metadata = normalize_item_metadata(
        metadata,
        name=str(row["name"]),
        category=str(row["category"]),
        description=str(row["description"]),
    )
    normalized_metadata["quantity_unit"] = metadata["quantity_unit"]
    normalized_metadata["storage_location"] = storage_location
    normalized_metadata["item_uuid"] = metadata["item_uuid"]
    return {
        "id": row["id"],
        "npc_id": row["npc_id"],
        "name": row["name"],
        "category": row["category"],
        "quantity": row["quantity"],
        "quantity_unit": metadata["quantity_unit"],
        "storage_location": storage_location,
        "equipped": bool(row["equipped"]),
        "equipment_slot": row["equipment_slot"],
        "description": row["description"],
        "value_base_units": row["value_base_units"],
        "metadata": normalized_metadata,
    }


def _spell_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    """Converts one authoritative spell definition to a plain dictionary."""

    return {
        "spell_id": row["spell_id"],
        "name": row["name"],
        "tier": row["tier"],
        "school": row["school"],
        "description": row["description"],
        "casting_time": row["casting_time"],
        "range": row["range_text"],
        "duration": row["duration"],
        "requirements": row["requirements"],
        "mana_cost": row["mana_cost"],
        "metadata": _decode_json_dict(row["metadata_json"], "spell metadata"),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _character_spell_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    """Converts a joined character-spell row to a plain dictionary."""

    spell = _spell_row_to_dict(row)
    spell.update(
        {
            "known": bool(row["known"]),
            "prepared": bool(row["prepared"]),
            "favorite": bool(row["favorite"]),
            "source": row["source"],
            "learned_at": row["learned_at"],
        }
    )
    return spell


def _inventory_quantity_unit(metadata: dict[str, Any]) -> str:
    """Returns the persisted measurement unit for an inventory quantity."""

    value = str(metadata.get("quantity_unit", "each") or "each").strip()
    return value or "each"


def _normalize_calendar_event(raw_event: Any) -> dict[str, Any]:
    """Normalizes a one-time or yearly recurring calendar event."""

    if not isinstance(raw_event, dict):
        return {}
    title = str(raw_event.get("title", raw_event.get("name", "")) or "").strip()
    event_id = str(raw_event.get("event_id", raw_event.get("id", "")) or "").strip()
    if not event_id and title:
        event_id = re.sub(r"[^a-z0-9]+", "_", title.casefold()).strip("_")
    recurrence = str(raw_event.get("recurrence", "none") or "none").strip().casefold()
    if recurrence not in {"none", "yearly"}:
        recurrence = "none"
    origin = str(raw_event.get("origin", "game") or "game").strip().casefold()
    if origin not in {"game", "player"}:
        origin = "game"
    time_of_day_minutes = _safe_int(
        raw_event.get("time_of_day_minutes", -1),
        default=-1,
    )
    if time_of_day_minutes < 0:
        time_of_day_minutes = -1
    else:
        time_of_day_minutes = min(1439, time_of_day_minutes)
    return {
        "event_id": event_id,
        "title": title,
        "description": str(raw_event.get("description", "") or "").strip(),
        "category": str(raw_event.get("category", "Event") or "Event").strip(),
        "month": max(1, _safe_int(raw_event.get("month", 1), default=1)),
        "day": max(1, _safe_int(raw_event.get("day", 1), default=1)),
        "duration_days": max(1, _safe_int(raw_event.get("duration_days", 1), default=1)),
        "recurrence": recurrence,
        "year": max(1, _safe_int(raw_event.get("year", 1), default=1)),
        "time_of_day_minutes": time_of_day_minutes,
        "importance": str(raw_event.get("importance", "") or "").strip(),
        "details": str(raw_event.get("details", raw_event.get("notes", "")) or "").strip(),
        "origin": origin,
    }


def _inventory_storage_location(metadata: dict[str, Any]) -> str:
    """Returns the persisted free-text inventory storage label."""

    return _clean_storage_location(metadata.get("storage_location", "actively_carried"))


def _clean_storage_location(value: Any) -> str:
    """Normalizes one inventory table storage-location value."""

    clean_value = " ".join(str(value or "actively_carried").strip().split())
    if clean_value.casefold() in {"actively carried", "actively_carried", "on person", "on_person"}:
        return "actively_carried"
    return clean_value[:120] or "actively_carried"


def _gm_secret_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    """Converts an AI-only secret-memory row to a plain dictionary."""

    return {
        "secret_id": row["secret_id"],
        "title": row["title"],
        "details": row["details"],
        "reveal_condition": row["reveal_condition"],
        "related_npc_ids": _decode_string_list(
            row["related_npc_ids_json"],
            "GM secret related NPC ids",
        ),
        "related_locations": _decode_string_list(
            row["related_locations_json"],
            "GM secret related locations",
        ),
        "status": row["status"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _miscellaneous_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    """Converts a miscellaneous world-lore row to a plain dictionary."""

    return {
        "misc_id": row["misc_id"],
        "name": row["name"],
        "category": row["category"],
        "details": row["details"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _bestiary_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    """Converts a Bestiary row to a plain dictionary."""

    return {
        "creature_id": str(row["creature_id"]),
        "name": str(row["name"]),
        "details": str(row["details"]),
        "created_at": str(row["created_at"]),
        "updated_at": str(row["updated_at"]),
    }


def _encode_string_list(values: list[str]) -> str:
    """Encodes a clean string list as JSON."""

    clean_values = [
        str(value).strip()
        for value in values
        if str(value).strip()
    ]

    return json.dumps(clean_values)


def _encode_json_dict(value: Any) -> str:
    """Encodes a JSON dictionary."""

    return json.dumps(value if isinstance(value, dict) else {}, sort_keys=True)


def _decode_string_list(raw_json: Any, label: str) -> list[str]:
    """Decodes a JSON string list, logging and recovering from invalid data."""

    try:
        values = json.loads(str(raw_json))
    except json.JSONDecodeError:
        LOGGER.exception("Invalid JSON list for alchemy %s.", label)
        return []

    if not isinstance(values, list):
        LOGGER.warning("Alchemy %s JSON was not a list.", label)
        return []

    return [
        str(value).strip()
        for value in values
        if str(value).strip()
    ]


def _decode_json_dict(raw_json: Any, label: str) -> dict[str, Any]:
    """Decodes a JSON dictionary."""

    try:
        value = json.loads(str(raw_json or "{}"))
    except json.JSONDecodeError:
        LOGGER.exception("Invalid JSON dictionary for %s.", label)
        return {}

    if not isinstance(value, dict):
        LOGGER.warning("%s JSON was not a dictionary.", label)
        return {}

    return value


def _crafting_availability_message(availability: dict[str, Any]) -> str:
    """Formats deterministic crafting requirements for a player-facing error."""

    missing = [
        str(item.get("name", "required ingredient"))
        for item in availability.get("missing_ingredients", [])
        if isinstance(item, dict)
    ]
    missing.extend(
        str(item)
        for item in availability.get("missing_tools", [])
        if str(item).strip()
    )
    if missing:
        return "Cannot craft yet; unavailable requirements: " + ", ".join(
            dict.fromkeys(missing)
        ) + "."
    return "Cannot craft this recipe yet."


def _decode_json_list(raw_json: Any, label: str) -> list[Any]:
    """Decodes a JSON list, preserving structured entries."""

    try:
        values = json.loads(str(raw_json))
    except json.JSONDecodeError:
        LOGGER.exception("Invalid JSON list for alchemy %s.", label)
        return []

    if not isinstance(values, list):
        LOGGER.warning("Alchemy %s JSON was not a list.", label)
        return []

    return values


def _history_query_filters(
    before_id: int | None, after_id: int | None,
    kinds: tuple[str, ...] | None, hidden: bool | None,
) -> tuple[str, tuple[Any, ...]]:
    clauses: list[str] = []
    parameters: list[Any] = []
    if before_id is not None:
        clauses.append("id < ?")
        parameters.append(before_id)
    if after_id is not None:
        clauses.append("id > ?")
        parameters.append(after_id)
    if kinds is not None:
        clauses.append("kind IN (" + ",".join("?" for _ in kinds) + ")" if kinds else "0")
        parameters.extend(kinds)
    if hidden is not None:
        clauses.append("hidden = ?")
        parameters.append(int(hidden))
    return (" WHERE " + " AND ".join(clauses) if clauses else "", tuple(parameters))


def _bounded_float(value: Any, *, default: float, minimum: float, maximum: float) -> float:
    """Parses a finite bounded float for persisted hidden travel settings."""

    try:
        parsed = float(value)
    except (TypeError, ValueError):
        parsed = default

    if parsed != parsed or parsed in {float("inf"), float("-inf")}:
        parsed = default

    return round(max(minimum, min(maximum, parsed)), 2)
