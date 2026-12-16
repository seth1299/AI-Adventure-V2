"""Normalization for a player character's species, age, and measurements."""

from collections.abc import Mapping
from typing import TypedDict

from ai_adventure.world_species import SpeciesProfile


MAX_CHARACTER_AGE = 2_147_483_647
CM_PER_INCH = 2.54
KG_PER_LB = 0.45359237
MAX_HEIGHT_CM = 30_480.0
MAX_WEIGHT_LB = 1_000_000.0
CHARACTER_MEASUREMENT_FIELDS = ("height_cm", "height_unit", "weight_lb", "weight_unit")


class CharacterMeasurementValues(TypedDict):
    height_cm: float | None
    height_unit: str
    weight_lb: float | None
    weight_unit: str


def normalize_character_measurements(profile: Mapping[str, object]) -> CharacterMeasurementValues:
    """Keep physical values in fixed units and preferences in separate fields."""
    height_unit = profile.get("height_unit")
    weight_unit = profile.get("weight_unit")
    return {
        "height_cm": _positive_measurement(profile.get("height_cm"), MAX_HEIGHT_CM),
        "height_unit": "cm" if height_unit == "cm" else "ft/in",
        "weight_lb": _positive_measurement(profile.get("weight_lb"), MAX_WEIGHT_LB),
        "weight_unit": "kg" if weight_unit == "kg" else "lb",
    }


def _positive_measurement(value: object, maximum: float) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (float, int, str)):
        return None
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return None
    if not 0 < number <= maximum:
        return None
    return round(number, 6) or None


def normalize_character_age(value: object) -> int | None:
    if isinstance(value, str) and value.strip().isdecimal():
        try:
            value = int(value)
        except ValueError:
            return None
    if type(value) is int and 1 <= value <= MAX_CHARACTER_AGE:
        return value
    return None


def resolve_character_species(value: object, roster: list[SpeciesProfile]) -> str:
    """Use a matching roster name, otherwise prefer Human or the first species."""
    name = value.strip() if isinstance(value, str) else ""
    if not roster:
        return name
    names = {profile["name"].casefold(): profile["name"] for profile in roster}
    return names.get(name.casefold()) or names.get("human") or roster[0]["name"]
