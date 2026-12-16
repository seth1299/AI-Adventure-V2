from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ai_adventure.new_game_setup import normalize_new_game_setup
from ai_adventure.saved_characters import CHARACTER_IDENTITY_FIELDS, SavedCharacter, SavedCharacterLibrary
from ai_adventure.stats import RULES_VERSION
from ai_adventure.template_images import normalize_template_images


LOGGER = logging.getLogger(__name__)
TEMPLATE_SCHEMA_VERSION = 4
_BUNDLED_TEMPLATES = Path(__file__).with_name("data") / "templates" / "default_templates.json"


@dataclass(frozen=True)
class NewGameTemplate:
    """A reusable new-game wizard setup."""

    name: str
    setup: dict[str, Any]
    bundled: bool = False

    @property
    def compatible(self) -> bool:
        return self.setup.get("rules_version") == RULES_VERSION


def load_new_game_templates(
    template_path: Path,
    *,
    legacy_template_path: Path | None = None,
    normalize_setups: bool = True,
    include_bundled: bool = False,
) -> list[NewGameTemplate]:
    """Loads reusable new-game setup templates."""
    source = legacy_template_path if not template_path.exists() and legacy_template_path is not None else template_path
    templates = _read_new_game_templates(source, normalize_setups=normalize_setups)
    if include_bundled:
        local_names = {template.name.casefold() for template in templates}
        templates.extend(
            NewGameTemplate(template.name, template.setup, bundled=True)
            for template in _read_new_game_templates(_BUNDLED_TEMPLATES, normalize_setups=normalize_setups)
            if template.name.casefold() not in local_names
        )
    return sorted(templates, key=lambda template: (template.bundled, template.name.casefold()))


def _read_new_game_templates(source_path: Path, *, normalize_setups: bool) -> list[NewGameTemplate]:
    try:
        data = json.loads(source_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, json.JSONDecodeError):
        LOGGER.exception("Failed to load new-game templates from %s.", source_path)
        return []

    return _parse_template_payload(data, source_path, normalize_setups=normalize_setups)


def template_character_reference(setup: dict[str, Any]) -> tuple[str, str]:
    name = setup.get("saved_character")
    character_id = setup.get("saved_character_id")
    return (name.strip() if isinstance(name, str) else "", character_id.strip() if isinstance(character_id, str) else "")


def resolve_template_character(
    setup: dict[str, Any], library: SavedCharacterLibrary | None, *, bundled_only: bool = False,
) -> SavedCharacter | None:
    name, character_id = template_character_reference(setup)
    if not (name or character_id):
        return None
    if library is None:
        raise ValueError("The saved-character library is unavailable.")
    return library.resolve(name, character_id=character_id, bundled_only=bundled_only)


def setup_with_template_character(setup: dict[str, Any], character: SavedCharacter) -> dict[str, Any]:
    """Expand a reference for use in the wizard, keeping game-specific attributes."""
    setup = dict(setup)
    setup.pop("saved_character", None)
    setup.pop("saved_character_id", None)
    raw_profile = setup.get("character")
    profile = {key: value for key, value in raw_profile.items() if key not in CHARACTER_IDENTITY_FIELDS} if isinstance(raw_profile, dict) else {}
    setup["character"] = {**profile, **character.profile}
    images = [image for image in normalize_template_images(setup.get("template_images")) if image["subject_type"] != "player"]
    if character.portrait is not None:
        images.append(character.portrait)
    if images or "template_images" in setup:
        setup["template_images"] = images
    return setup


def load_new_game_template(template_path: Path) -> dict[str, Any] | None:
    """Loads the first reusable new-game setup template, if available."""

    templates = load_new_game_templates(template_path)

    if not templates:
        return None

    return templates[0].setup


def save_new_game_template(
    template_path: Path,
    setup: dict[str, Any],
    *,
    template_name: str | None = None,
    normalize_setup: bool = True,
    legacy_template_path: Path | None = None,
) -> bool:
    """Adds or updates a reusable new-game setup template."""

    clean_setup = _template_setup_payload(setup, normalize_setup=normalize_setup)
    clean_name = _template_name(template_name, clean_setup)
    templates = [
        template
        for template in load_new_game_templates(
            template_path, legacy_template_path=legacy_template_path, normalize_setups=False,
        )
        if template.name.casefold() != clean_name.casefold()
    ]
    templates.append(NewGameTemplate(clean_name, clean_setup))
    templates.sort(key=lambda template: template.name.casefold())

    return write_new_game_templates(template_path, templates)


def delete_new_game_template(
    template_path: Path, template_name: str, *, legacy_template_path: Path | None = None,
) -> bool:
    """Removes a reusable new-game setup template by display name."""

    clean_name = str(template_name or "").strip().casefold()

    if not clean_name:
        return False

    templates = [
        template
        for template in load_new_game_templates(
            template_path, legacy_template_path=legacy_template_path, normalize_setups=False,
        )
        if template.name.casefold() != clean_name
    ]
    return write_new_game_templates(template_path, templates)


def template_setup_has_changes(
    original_setup: Any,
    current_setup: Any,
) -> bool:
    """Returns whether template data other than the separate save title changed."""

    original = _json_safe_value(original_setup)
    current = _json_safe_value(current_setup)
    if isinstance(original, dict):
        original.pop("title", None)
    if isinstance(current, dict):
        current.pop("title", None)
    return original != current


def available_automatic_template_name(
    template_path: Path,
    setup: Any,
    *,
    legacy_template_path: Path | None = None,
    include_bundled: bool = False,
) -> str | None:
    """Returns the setup title when it is safe to create a new template.

    Automatic New Game saves never overwrite an existing template. Explicit
    overwrite/save-as choices remain the only paths that may replace one.
    """

    if not isinstance(setup, dict):
        return None

    candidate = str(setup.get("title", "") or "").strip()
    if not candidate:
        return None

    existing_names = {
        template.name.casefold()
        for template in load_new_game_templates(
            template_path,
            legacy_template_path=legacy_template_path,
            normalize_setups=False,
            include_bundled=include_bundled,
        )
    }
    return candidate if candidate.casefold() not in existing_names else None


def write_new_game_templates(
    template_path: Path,
    templates: list[NewGameTemplate],
) -> bool:
    """Writes reusable new-game setup templates to disk."""

    clean_templates = [
        NewGameTemplate(
            _template_name(template.name, template.setup),
            _template_setup_payload(template.setup, normalize_setup=False),
        )
        for template in templates
    ]
    clean_templates.sort(key=lambda template: template.name.casefold())

    payload = {
        "schema_version": TEMPLATE_SCHEMA_VERSION,
        "templates": [
            {
                "name": template.name,
                "setup": template.setup,
            }
            for template in clean_templates
        ],
    }

    try:
        template_path.parent.mkdir(parents=True, exist_ok=True)
        template_path.write_text(
            json.dumps(payload, indent=2, sort_keys=True),
            encoding="utf-8",
        )
    except OSError:
        LOGGER.exception("Failed to save new-game templates to %s.", template_path)
        return False

    return True


def _parse_template_payload(
    data: Any,
    source_path: Path,
    *,
    normalize_setups: bool,
) -> list[NewGameTemplate]:
    """Normalizes both current multi-template and legacy single-template files."""

    if not isinstance(data, dict):
        LOGGER.warning("Ignored malformed new-game templates at %s.", source_path)
        return []

    raw_templates = data.get("templates")

    if isinstance(raw_templates, list):
        templates: list[NewGameTemplate] = []

        for index, raw_template in enumerate(raw_templates):
            template = _parse_template_entry(
                raw_template,
                source_path,
                index,
                normalize_setups=normalize_setups,
            )

            if template is not None:
                templates.append(template)

        return templates

    raw_setup = data.get("setup", data)

    if not isinstance(raw_setup, dict):
        LOGGER.warning("Ignored new-game template without setup at %s.", source_path)
        return []

    clean_setup = _template_setup_payload(raw_setup, normalize_setup=normalize_setups)
    return [NewGameTemplate(_template_name(data.get("name"), clean_setup), clean_setup)]


def _parse_template_entry(
    raw_template: Any,
    source_path: Path,
    index: int,
    *,
    normalize_setups: bool,
) -> NewGameTemplate | None:
    """Parses one template entry."""

    if not isinstance(raw_template, dict):
        LOGGER.warning("Ignored malformed new-game template %s in %s.", index, source_path)
        return None

    raw_setup = raw_template.get("setup")

    if not isinstance(raw_setup, dict):
        LOGGER.warning("Ignored new-game template %s without setup in %s.", index, source_path)
        return None

    clean_setup = _template_setup_payload(raw_setup, normalize_setup=normalize_setups)
    return NewGameTemplate(_template_name(raw_template.get("name"), clean_setup), clean_setup)


def _template_setup_payload(setup: Any, *, normalize_setup: bool) -> dict[str, Any]:
    """Returns a template setup payload, optionally keeping partial fields partial."""

    if (normalize_setup and isinstance(setup, dict) and setup.get("rules_version") == RULES_VERSION
            and not any(template_character_reference(setup))):
        try:
            return normalize_new_game_setup(setup)
        except ValueError:
            # Templates may be unfinished; the wizard validates before creation.
            pass

    if not isinstance(setup, dict):
        return {}

    clean_setup = _json_safe_value(setup)
    return clean_setup if isinstance(clean_setup, dict) else {}


def _json_safe_value(value: Any) -> Any:
    """Returns a JSON-safe copy without filling missing template fields."""

    if isinstance(value, dict):
        return {str(key): _json_safe_value(item) for key, item in value.items()}

    if isinstance(value, list):
        return [_json_safe_value(item) for item in value]

    if isinstance(value, (str, int, float, bool)) or value is None:
        return value

    return str(value)


def _template_name(template_name: Any, setup: dict[str, Any]) -> str:
    """Returns a stable display name for a template."""

    candidates = [
        template_name,
        setup.get("title"),
        setup["character"].get("name") if isinstance(setup.get("character"), dict) else None,
        "New Game Template",
    ]

    for candidate in candidates:
        clean_candidate = str(candidate or "").strip()

        if clean_candidate:
            return clean_candidate

    return "New Game Template"


def save_template_image(template_path: Path, template_name: str, image: dict[str, str]) -> bool:
    """Update only attachments on an existing template, retaining its form data."""
    templates = load_new_game_templates(template_path, normalize_setups=False)
    for template in templates:
        if template.name.casefold() != template_name.casefold():
            continue
        existing = normalize_template_images(template.setup.get("template_images"))
        images = normalize_template_images([*existing, image])
        return save_new_game_template(
            template_path, {**template.setup, "template_images": images},
            template_name=template.name, normalize_setup=False,
        )
    return False
