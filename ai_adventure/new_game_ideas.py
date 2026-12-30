"""Local, genre-aware suggestions for New Game setup."""

from functools import cache
import json
import logging
from pathlib import Path
import re

from ai_adventure.story_preferences import normalize_game_genres


IDEAS_PATH = Path(__file__).with_name("data") / "ideas" / "new_game.json"
LOGGER = logging.getLogger(__name__)

_NAME_GROUPS = {
    "male": "male", "man": "male",
    "female": "female", "woman": "female",
    "nonbinary": "nonbinary", "enby": "nonbinary", "nb": "nonbinary",
}


@cache
def _idea_catalog() -> dict:
    try:
        catalog = json.loads(IDEAS_PATH.read_text(encoding="utf-8"))
        if not isinstance(catalog, dict):
            raise ValueError("Expected an object keyed by genre.")
        return catalog
    except (OSError, ValueError) as error:
        LOGGER.warning("Could not load New Game ideas: %s", error)
        return {}


def idea_candidates(topic: str, genres: str, gender: str = "") -> tuple[str, ...]:
    """Collect suggestions from matching genres, or from the whole bank if none match."""

    catalog = _idea_catalog()
    genres_selected = {
        normalize_game_genres(part).casefold() for part in re.split(r"[,/;]", genres)
    }
    groups = [group for group in catalog.values() if genres_selected.intersection(group["aliases"])]
    name_group = _NAME_GROUPS.get(re.sub(r"[\s_-]+", "", gender.casefold()))
    ideas = []
    for group in groups or catalog.values():
        if topic == "character_name":
            names = group["character_names"]
            ideas.extend(names[name_group] if name_group else (
                name for options in names.values() for name in options
            ))
        else:
            ideas.extend(group.get(topic, []))
    return tuple(dict.fromkeys(ideas))
