"""Portable character profiles for starting a fresh adventure."""

import json
import logging
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
from functools import cache
from pathlib import Path
from tempfile import NamedTemporaryFile
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4, uuid5, NAMESPACE_URL

from ai_adventure.character_identity import (
    CHARACTER_MEASUREMENT_FIELDS, normalize_character_age, normalize_character_measurements,
)
from ai_adventure.template_images import template_image_bytes


CHARACTER_PROFILE_FIELDS = ("name", "name_pronunciation", "pronouns", "appearance", "backstory", "notes")
CHARACTER_IDENTITY_FIELDS = (*CHARACTER_PROFILE_FIELDS, "gender_identity", "species", "age", *CHARACTER_MEASUREMENT_FIELDS)
_FORMAT = "ai_adventure_character"
_VERSION = 1
_MAX_FILE_BYTES = 16 * 1024 * 1024
_BUNDLED_CHARACTERS = Path(__file__).with_name("data") / "characters" / "default_characters.json"
LOGGER = logging.getLogger(__name__)


def _profile_fields(character: Any) -> dict[str, Any]:
    if not isinstance(character, dict) or any(not isinstance(character.get(field), str)
                                              for field in CHARACTER_PROFILE_FIELDS):
        raise ValueError("The file must contain the Character page's profile fields.")
    profile = {field: character[field] for field in CHARACTER_PROFILE_FIELDS}
    for field in ("species", "gender_identity"):
        value = character.get(field)
        if isinstance(value, str) and value.strip():
            profile[field] = value.strip()
    if (age := normalize_character_age(character.get("age"))) is not None:
        profile["age"] = age
    measurements = normalize_character_measurements(character)
    for value_key, unit_key, default_unit in (
        ("height_cm", "height_unit", "ft/in"), ("weight_lb", "weight_unit", "lb"),
    ):
        if measurements[value_key] is not None:
            profile[value_key] = measurements[value_key]
        if measurements[value_key] is not None or measurements[unit_key] != default_unit:
            profile[unit_key] = measurements[unit_key]
    return profile


def _portrait_record(name: str, png_base64: Any) -> dict[str, str]:
    if not name.strip() or not isinstance(png_base64, str) or not png_base64:
        raise ValueError("The saved character portrait is invalid.")
    record = {"subject_type": "player", "display_name": name.strip(), "png_base64": png_base64}
    request = SimpleNamespace(subject_type="player", display_name=name)
    if template_image_bytes([record], request) is None:
        raise ValueError("The saved character portrait must be a valid PNG image.")
    return record


def load_saved_character(path: Path) -> tuple[dict[str, Any], dict[str, str] | None, str]:
    """Validate a profile and its portrait before the caller replaces any fields."""
    with path.open("rb") as file:
        data = file.read(_MAX_FILE_BYTES + 1)
    if len(data) > _MAX_FILE_BYTES:
        raise ValueError("The saved character file exceeds 16 MB.")
    try:
        payload = json.loads(data)
    except (ValueError, RecursionError) as error:
        raise ValueError("The file is not a valid saved character.") from error
    if not isinstance(payload, dict) or payload.get("format") != _FORMAT:
        raise ValueError("Choose an AI Adventure saved character file.")
    if type(payload.get("version")) is not int or payload["version"] != _VERSION:
        raise ValueError("This saved character file uses an unsupported version.")
    character = _profile_fields(payload.get("character"))
    portrait = _portrait_record(character["name"], payload["portrait_png"]) if "portrait_png" in payload else None
    library_name = payload.get("library_name", "")
    if not isinstance(library_name, str):
        raise ValueError("The saved character library name is invalid.")
    return character, portrait, library_name.strip()


def save_character(path: Path, character: dict[str, Any], portrait: dict[str, str] | None = None, *,
                   library_name: str = "") -> None:
    """Atomically replace the portable profile, including any portrait and library name."""
    character = _profile_fields(character)
    payload: dict[str, Any] = {"format": _FORMAT, "version": _VERSION, "character": character}
    if library_name := library_name.strip():
        payload["library_name"] = library_name
    if portrait is not None:
        if portrait.get("subject_type") != "player" or portrait.get("display_name", "").strip().casefold() != character["name"].strip().casefold():
            raise ValueError("The portrait does not belong to this character.")
        record = _portrait_record(character["name"], portrait.get("png_base64"))
        payload["portrait_png"] = record["png_base64"]
    data = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    if len(data) > _MAX_FILE_BYTES:
        raise ValueError("The saved character file exceeds 16 MB.")
    temporary = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as file:
            temporary = Path(file.name)
            file.write(data)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


@dataclass(frozen=True)
class SavedCharacter:
    id: str
    profile: dict[str, Any]
    portrait: dict[str, str] | None
    modified_at: datetime | None
    library_name: str = ""

    @property
    def bundled(self) -> bool:
        return self.modified_at is None

    @property
    def display_name(self) -> str:
        return self.library_name or self.profile["name"]


@cache
def _bundled_characters() -> tuple[SavedCharacter, ...]:
    try:
        content = json.loads(_BUNDLED_CHARACTERS.read_text(encoding="utf-8"))
        entries = content["characters"]
        if not isinstance(entries, list):
            raise ValueError("Expected a list of characters.")
    except (OSError, ValueError, TypeError, KeyError):
        LOGGER.exception("Could not read the bundled characters.")
        return ()

    characters = {}
    for entry in entries:
        try:
            profile = _profile_fields(entry["character"])
            name = entry.get("library_name", profile["name"]).strip()
            if not name or not profile["name"].strip():
                raise ValueError("Missing character name.")
            character_id = uuid5(NAMESPACE_URL, f"ai-adventure:bundled-character:{name.casefold()}").hex
            portrait = _portrait_record(profile["name"], entry["portrait_png"]) if "portrait_png" in entry else None
            characters.setdefault(character_id, SavedCharacter(character_id, profile, portrait, None, name))
        except (AttributeError, KeyError, TypeError, ValueError):
            LOGGER.warning("Skipped an invalid bundled character.")
    return tuple(characters.values())


class SavedCharacterLibrary:
    """Discover and store profiles in the application's character directory."""

    def __init__(self, directory: Path, *, include_bundled: bool = False) -> None:
        self.directory = directory
        self._bundled = {entry.id: entry for entry in _bundled_characters()} if include_bundled else {}

    def migrate_from(self, *directories: Path) -> None:
        """Copy old profiles once per source while retaining their original IDs."""
        for directory in directories:
            try:
                source = directory.resolve()
                if source == self.directory.resolve() or not source.is_dir():
                    continue
                source_id = uuid5(NAMESPACE_URL, f"ai-adventure:character-migration:{source}").hex
                marker = self.directory / f".imported-{source_id}"
                if marker.exists():
                    continue
                previous = SavedCharacterLibrary(source)
                for path in source.glob("*.character.json"):
                    character_id = path.name.removesuffix(".character.json")
                    try:
                        entry = previous.get(character_id)
                    except ValueError:
                        LOGGER.warning("Skipped an invalid old saved character %s.", path.name)
                        continue
                    if entry is not None and character_id not in self._bundled and not self._path(character_id).exists():
                        self.save(entry.profile, entry.portrait, character_id=character_id, library_name=entry.library_name)
                self.directory.mkdir(parents=True, exist_ok=True)
                marker.touch()
            except (OSError, ValueError, RuntimeError):
                LOGGER.exception("Could not import saved characters from %s.", directory)

    @staticmethod
    def id_for_player(player_id: str) -> str:
        return uuid5(NAMESPACE_URL, f"ai-adventure:saved-character:{player_id}").hex

    def _path(self, character_id: str) -> Path:
        if UUID(character_id).hex != character_id:
            raise ValueError("Invalid saved character ID.")
        path = self.directory / f"{character_id}.character.json"
        if path.is_symlink():
            raise ValueError("Saved character files must be stored in the library.")
        return path

    def _hidden_marker(self, character_id: str) -> Path:
        if UUID(character_id).hex != character_id:
            raise ValueError("Invalid saved character ID.")
        return self.directory / f".hidden-{character_id}"

    def is_hidden(self, character_id: str) -> bool:
        return self._hidden_marker(character_id).is_file()

    def set_hidden(self, character_id: str, hidden: bool) -> None:
        """Store visibility by stable ID without modifying a character file."""
        marker = self._hidden_marker(character_id)
        if not hidden:
            marker.unlink(missing_ok=True)
            return
        if character_id not in self._bundled and not self._path(character_id).is_file():
            raise ValueError("This saved character no longer exists.")
        self.directory.mkdir(parents=True, exist_ok=True)
        try:
            with marker.open("xb"):
                pass
        except FileExistsError:
            if not marker.is_file():
                raise

    def list(self, *, include_hidden: bool = False) -> list[SavedCharacter]:
        entries = list(self.bundled())
        for path in self.directory.glob("*.character.json"):
            character_id = path.name.removesuffix(".character.json")
            if character_id in self._bundled:
                continue
            try:
                if entry := self.get(character_id):
                    entries.append(entry)
            except (OSError, ValueError):
                LOGGER.warning("Could not read saved character %s.", path.name)
        visible = entries if include_hidden else [entry for entry in entries if not self.is_hidden(entry.id)]
        return sorted(visible, key=lambda entry: (
            entry.bundled, entry.display_name.casefold(),
            -entry.modified_at.timestamp() if entry.modified_at else 0, entry.id,
        ))

    def bundled(self) -> tuple[SavedCharacter, ...]:
        return deepcopy(tuple(self._bundled.values()))

    def get(self, character_id: str) -> SavedCharacter | None:
        if entry := self._bundled.get(character_id):
            return deepcopy(entry)
        path = self._path(character_id)
        try:
            profile, portrait, library_name = load_saved_character(path)
            modified_at = datetime.fromtimestamp(path.stat().st_mtime)
        except FileNotFoundError:
            return None
        return SavedCharacter(character_id, profile, portrait, modified_at, library_name)

    def save(self, profile: dict[str, Any], portrait: dict[str, str] | None = None, *,
             character_id: str | None = None, library_name: str = "") -> str:
        if not _profile_fields(profile)["name"].strip():
            raise ValueError("Enter a character name before saving.")
        character_id = character_id or uuid4().hex
        if character_id in self._bundled:
            raise ValueError("Duplicate the bundled character before editing it.")
        self.directory.mkdir(parents=True, exist_ok=True)
        save_character(self._path(character_id), profile, portrait, library_name=library_name)
        return character_id

    def delete(self, character_id: str) -> None:
        if character_id in self._bundled:
            raise ValueError("Bundled characters cannot be deleted.")
        self._path(character_id).unlink()
        try:
            self.set_hidden(character_id, False)
        except OSError:
            LOGGER.warning("Could not remove visibility preference for deleted character %s.", character_id)

    def resolve(self, name: str, *, character_id: str = "", bundled_only: bool = False) -> SavedCharacter:
        """Resolve an ID or an unambiguous case-insensitive character name."""
        if character_id:
            entry = self.get(character_id)
            if entry is not None and (entry.bundled or not bundled_only):
                return entry
        else:
            key = name.strip().casefold()
            # Hidden profiles remain available to templates that already reference them.
            candidates = self.bundled() if bundled_only else self.list(include_hidden=True)
            matches = [entry for entry in candidates if entry.display_name.casefold() == key]
            if not matches:
                matches = [entry for entry in candidates if entry.profile["name"].strip().casefold() == key]
            if len(matches) == 1:
                return matches[0]
            if matches:
                raise ValueError(f'More than one saved character matches "{name}". Choose one from Saved Characters.')
        raise ValueError(f'Saved character "{name}" could not be found.')
