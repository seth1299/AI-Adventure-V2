"""Select a few optional material examples for open-ended discovery turns."""

import csv
import logging
import re
from functools import cache
from hashlib import sha256
from importlib.resources import files
from typing import Any

from ai_adventure.alchemy.ingredients import CRAFTING_INGREDIENT_CATEGORIES
from ai_adventure.bundled_images import adventure_image_genre
from ai_adventure.core.models import AdventureState
from ai_adventure.locations import KnownLocation


LOGGER = logging.getLogger(__name__)
MAX_REAGENT_EXAMPLES = 3
_SEARCH = re.compile(r"\b(?:search\w*|look\w*|find\w*|seek\w*|gather\w*|collect\w*|harvest\w*|scout\w*|survey\w*|scaveng\w*)\b", re.I)
_FORAGE = re.compile(r"\bforag(?:e|es|ed|ing)\b", re.I)
_TARGET = re.compile(
    r"\b(?:reagents?|herbs?|fungi|mushrooms?|minerals?|salvage|"
    r"(?:(?:crafting|alchemical|wild|natural|useful)\s+)?(?:ingredients?|materials?|plants?))\b", re.I,
)
_NOVELTY = re.compile(
    r"\b(?:something (?:else|different|new|unfamiliar|unusual)|"
    r"(?:different|new|unfamiliar|other|unusual) (?:reagents?|herbs?|ingredients?|materials?|plants?))\b", re.I,
)
_LOOKUP = re.compile(
    r"\b(?:look\w* up|(?:search|check)\w* (?:my|our|the) (?:inventory|pack|backpack|notes|journal|catalog|glossary))\b", re.I,
)
_FAMILIAR = re.compile(r"\b(?:more of the same|same reagents?|already (?:know|found)|previously found)\b", re.I)
_ALTERNATIVES = re.compile(r"\b(?:besides|other than|apart from|instead of)\b", re.I)
_HABITAT_TERMS = {
    "forest": r"forest\w*|rainforests?|woodland\w*|woods|groves?|jungles?",
    "wetland": r"wetlands?|marsh\w*|swamps?|bogs?|fens?|bayous?",
    "river": r"rivers?|riverbanks?|streams?|creeks?|brooks?|lakes?|ponds?|freshwater",
    "coast": r"coast\w*|beach\w*|shore\w*|seaside|ocean\w*|tidal|tide ?pools?|reefs?",
    "grassland": r"grassland\w*|meadows?|plains|prairies?|steppes?|savannas?",
    "cave": r"caves?|caverns?|mines?|underground|grotto\w*",
    "mountain": r"mountains?|cliffs?|alpine|crags?|ridges?",
    "desert": r"deserts?|dunes?|badlands|arid",
    "tundra": r"tundra|glaciers?|icefields?|snowfields?|permafrost",
    "urban": r"cities|city|towns?|villages?|alleys?|backstreets?|urban|districts?|ruins?",
    "industrial": r"workshops?|factories|factory|scrapyards?|salvage yards?|industrial|maintenance bays?|engine rooms?",
    "agriculture": r"farms?|gardens?|orchards?|greenhouses?|hydroponic\w*|fields",
}
_HABITAT_PATTERNS = {name: re.compile(rf"\b(?:{terms})\b", re.I) for name, terms in _HABITAT_TERMS.items()}

REAGENT_DISCOVERY_RULE = (
    "For a plausible successful search that asks for something different, favor one genuinely distinct material suited "
    "to the searched habitat and setting. A fresh area or sustained effort on an open-ended search can also warrant "
    "one distinct find, even if familiar materials are present. Use a new definition for a distinct material and reuse "
    "the existing item and UUID for the same material. Routine gathering and repeated passes through the same patch "
    "can yield familiar stock, clues to a new habitat, or nothing. Do not guarantee a new find each turn or override "
    "checks, availability, or time costs. "
    "The examples are inspiration, with no established existence, availability, or discovery in this world. Adapt them "
    "or invent a different suitable material. Use the example's craft types and possible uses as suggestions. "
    "Record new crafting knowledge through ReagentDiscoveredEvent and actual "
    "collection through InventoryItemAddedEvent."
)


@cache
def _example_rows() -> tuple[dict[str, str], ...]:
    resource = files("ai_adventure.data").joinpath("reagents", "examples.csv")
    try:
        with resource.open(encoding="utf-8-sig", newline="") as stream:
            return tuple(
                row for row in csv.DictReader(stream)
                if all(row.get(field) for field in ("name", "habitats", "genre", "description", "craft_types"))
                and row.get("possible_uses") is not None
            )
    except (OSError, UnicodeError, csv.Error):
        LOGGER.warning("Could not load bundled reagent examples", exc_info=True)
        return ()


def _habitats(text: str) -> set[str]:
    return {name for name, pattern in _HABITAT_PATTERNS.items() if pattern.search(text)}


def _pipe_values(value: str) -> list[str]:
    return [part for raw_part in value.split("|") if (part := raw_part.strip())]


def _material_key(name: str) -> str:
    return " ".join(re.findall(r"[\w]+", name.casefold()))


def _searches_for_material(text: str) -> bool:
    return not _LOOKUP.search(text) and bool(_FORAGE.search(text) or (_SEARCH.search(text) and _TARGET.search(text)))


def reagent_search_context(
    state: AdventureState, actions: list[str], *, planner_selected_reagent: bool = False,
) -> tuple[KnownLocation | None, list[dict[str, Any]]] | None:
    """Keep examples out of unrelated, routine crafting and item-specific turns."""
    possible = [action for action in actions if not _LOOKUP.search(action) and (
        _searches_for_material(action) or (_NOVELTY.search(action) and _SEARCH.search(action))
    )]
    if not possible:
        return None
    recent = [entry.content for entry in state.history.entries if entry.kind == "player" and not entry.hidden]
    if recent and recent[-1].strip().casefold() in {action.strip().casefold() for action in actions}:
        recent.pop()
    has_recent_search = any(_searches_for_material(entry) for entry in recent[-3:])
    established = {_material_key(reagent.name) for reagent in state.alchemy.known_reagents}
    named_materials = established.copy()
    for item in (*state.item_catalog.items, *state.inventory.items):
        names = {_material_key(item.name), _material_key(str(item.metadata.get("basic_name") or ""))}
        established.update(names)
        if item.category in CRAFTING_INGREDIENT_CATEGORIES:
            named_materials.update(names)
    named_materials = {name for name in named_materials if name and not _TARGET.fullmatch(name)}
    for action in possible:
        wants_novelty = bool(_NOVELTY.search(action) or _ALTERNATIVES.search(action))
        if not _searches_for_material(action) and not (has_recent_search or planner_selected_reagent):
            continue
        action_key = f" {_material_key(action)} "
        if not wants_novelty and (_FAMILIAR.search(action) or any(f" {name} " in action_key for name in named_materials)):
            continue
        return _select_examples(state, action, established)
    return None


def _select_examples(
    state: AdventureState, action: str, established: set[str],
) -> tuple[KnownLocation | None, list[dict[str, Any]]]:
    location = state.world.location.strip()
    site = next((entry for entry in state.travel.locations if entry.name.casefold() == location.casefold()), None)
    habitats = _habitats(action)
    if not habitats:
        if site is None:
            habitats = _habitats(location)
        else:
            habitats = (_habitats(site.terrain) or _habitats(location)
                        or _habitats(f"{site.description} {site.parent_location}"))
    genre = adventure_image_genre(state.settings.values.get)
    seed = f"{location.casefold()}:{state.calendar.current_minute // 30}"
    candidates = []
    for row in _example_rows():
        row_habitats = set(_pipe_values(row["habitats"]))
        match = habitats & row_habitats
        if (_material_key(row["name"]) in established
                or (row["genre"] != "any" and row["genre"] not in genre)
                or (habitats and not match)):
            continue
        order = sha256(f"{seed}:{row['name']}".encode()).digest()
        candidates.append(((-len(match), row["genre"] == "any", order), row))
    candidates.sort(key=lambda candidate: candidate[0])
    examples = [
        {"name": row["name"], "habitats": _pipe_values(row["habitats"]),
         "description": row["description"], "craft_types": _pipe_values(row["craft_types"]),
         "possible_uses": _pipe_values(row["possible_uses"])}
        for _, row in candidates[:MAX_REAGENT_EXAMPLES]
    ]
    return site, examples
