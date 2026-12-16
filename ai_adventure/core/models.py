from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from ai_adventure.locations import KnownLocation
from ai_adventure.stats import ATTRIBUTES


@dataclass
class AdventureMetadata:
    """Player-facing metadata for an adventure save."""

    title: str = "New Adventure"

    def to_dict(self) -> dict[str, Any]:
        """Returns a JSON-serializable metadata dictionary."""

        return asdict(self)


@dataclass
class PlayerState:
    """State that belongs directly to the player character."""

    name: str = ""
    name_pronunciation: str = ""
    pronouns: str = "They/Them"
    appearance: str = ""
    backstory: str = ""
    condition: str = "Healthy"
    notes: str = ""
    health_current: int = 20
    health_max: int = 20
    attributes: dict[str, int] = field(default_factory=lambda: dict.fromkeys(ATTRIBUTES, 10))
    modifiers: dict[str, int] = field(default_factory=lambda: dict.fromkeys(ATTRIBUTES, 0))
    level: int = 1
    xp: int = 0
    progression_records: list[dict[str, Any]] = field(default_factory=list)
    reward_choices: int = 0
    skill_advances: int = 0
    carrying_capacity_lb: float = 50.0
    equipment: dict[str, str] = field(default_factory=dict)
    hunger: int | None = None
    thirst: int | None = None
    energy: int | None = None
    species: str = ""
    age: int | None = None
    height_cm: float | None = None
    height_unit: str = "ft/in"
    weight_lb: float | None = None
    weight_unit: str = "lb"

    def to_dict(self) -> dict[str, Any]:
        """Returns a JSON-serializable player-state dictionary."""

        return asdict(self)


@dataclass
class WorldState:
    """State for the current scene and broader world."""

    location: str = "Tavern"
    time: str = "Day 1, Morning"
    weather: str = "Clear"
    flags: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Returns a JSON-serializable world-state dictionary."""

        return asdict(self)


@dataclass
class TravelState:
    """Player-known map data and the hidden movement values used for estimates."""

    locations: list[KnownLocation] = field(default_factory=list)
    move_speed_mph: float = 3.0
    travel_mode: str = "On Foot"
    speed_multiplier: float = 1.0

    def to_dict(self) -> dict[str, Any]:
        """Returns a JSON-serializable travel-state dictionary."""

        return {
            "locations": [location.to_dict() for location in self.locations],
            "move_speed_mph": self.move_speed_mph,
            "travel_mode": self.travel_mode,
            "speed_multiplier": self.speed_multiplier,
        }


@dataclass
class InventoryItem:
    """An item owned by the player."""

    id: str | None = None
    name: str = ""
    category: str = ""
    quantity: int = 1
    equipped: bool = False
    description: str = ""
    value_base_units: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Returns a JSON-serializable inventory-item dictionary."""

        return asdict(self)


@dataclass
class InventoryState:
    """The player's complete inventory."""

    items: list[InventoryItem] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Returns a JSON-serializable inventory-state dictionary."""

        return {"items": [item.to_dict() for item in self.items]}


@dataclass
class ItemCatalogEntry:
    """A remembered item definition, whether or not it is currently owned."""

    id: str | None = None
    name: str = ""
    category: str = ""
    description: str = ""
    value_base_units: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)
    first_seen_at: str = ""
    updated_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Returns a JSON-serializable item-catalog dictionary."""

        return asdict(self)


@dataclass
class ItemCatalogState:
    """The master list of item definitions remembered for this save."""

    items: list[ItemCatalogEntry] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Returns a JSON-serializable item-catalog state."""

        return {"items": [item.to_dict() for item in self.items]}


@dataclass
class CurrencyState:
    """The player's money and denomination definitions."""

    balance_base_units: int = 0
    denominations: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Returns a JSON-serializable currency-state dictionary."""

        return asdict(self)


@dataclass
class CalendarState:
    """The current custom calendar and derived date/time fields."""

    current_minute: int = 480
    absolute_day: int = 1
    year: int = 1
    month_index: int = 0
    month_number: int = 1
    month_name: str = "Month 1"
    week_of_month: int = 1
    day_of_month: int = 1
    day_of_week_index: int = 0
    day_of_week_name: str = "Monday"
    season_index: int = 0
    season_name: str = "Spring"
    season_hint: str = "spring"
    time_of_day_minutes: int = 480
    time_label: str = "Morning"
    date_label: str = "Monday, Month 1 1, Year 1"
    display_label: str = "Monday, Month 1 1, Year 1, Morning"
    days_per_month: int = 28
    days_per_year: int = 336
    days_per_week: int = 7
    weeks_per_month: int = 4
    months_per_year: int = 12
    seasons_per_year: int = 4
    time_display: str = "narrative"
    settings: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Returns a JSON-serializable calendar-state dictionary."""

        return asdict(self)


@dataclass
class ReagentKnowledge:
    """A discovered useful crafting item/material."""

    id: str | None = None
    name: str = ""
    category: str = "Material"
    description: str = ""
    location: str = ""
    uses: list[str] = field(default_factory=list)
    rarity: str = "Common"
    notes: str = ""
    value_base_units: int = 0
    item_uuid: str = ""
    discovered_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Returns a JSON-serializable reagent dictionary."""

        return asdict(self)


@dataclass
class RecipeIngredient:
    """One known-reagent ingredient in an alchemical recipe."""

    reagent_name: str = ""
    item_uuid: str = ""
    quantity: int = 1
    measure_amount: int = 1
    measure_unit: str = "each"

    def to_dict(self) -> dict[str, Any]:
        """Returns a JSON-serializable recipe-ingredient dictionary."""

        return asdict(self)


@dataclass
class RecipeKnowledge:
    """A discovered alchemical recipe."""

    id: str | None = None
    name: str = ""
    ingredients: list[RecipeIngredient] = field(default_factory=list)
    result: str = ""
    notes: str = ""
    value_base_units: int = 0
    skill_name: str = "Crafting"
    stages: list[dict[str, Any]] = field(default_factory=list)
    required_tool_item_uuids: list[str] = field(default_factory=list)
    required_tool_item_names: list[str] = field(default_factory=list)
    result_item_uuid: str = ""
    result_item_name: str = ""
    discovered_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Returns a JSON-serializable recipe dictionary."""

        return asdict(self)


@dataclass
class AlchemyNotebookState:
    """The player's discovered alchemical knowledge."""

    known_reagents: list[ReagentKnowledge] = field(default_factory=list)
    known_recipes: list[RecipeKnowledge] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Returns a JSON-serializable alchemy-state dictionary."""

        return {
            "known_reagents": [reagent.to_dict() for reagent in self.known_reagents],
            "known_recipes": [recipe.to_dict() for recipe in self.known_recipes],
        }


@dataclass
class HistoryEntry:
    """One durable history timeline entry."""

    id: int | None = None
    message_id: str = ""
    kind: str = "misc"
    content: str = ""
    sound_effect_cues: list[dict[str, str]] = field(default_factory=list)
    speaker_cues: list[dict[str, str]] = field(default_factory=list)
    hidden: bool = False
    created_at: str = ""
    turn_id: str = ""
    subjects: list[dict[str, str]] = field(default_factory=list)
    suggested_actions: list[dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Returns a JSON-serializable history-entry dictionary."""

        return asdict(self)


@dataclass
class HistoryState:
    """The full adventure timeline."""

    entries: list[HistoryEntry] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Returns a JSON-serializable history-state dictionary."""

        return {"entries": [entry.to_dict() for entry in self.entries]}


@dataclass
class Skill:
    """A player skill with a plain reliability bonus."""

    id: str | None = None
    name: str = ""
    description: str = ""
    level: int = 1
    xp: int = 0
    bonus: int = 1
    attribute: str = "Intelligence"
    default_image: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Returns a JSON-serializable skill dictionary."""

        return asdict(self)


@dataclass
class D20Test:
    """One resolved d20 test."""

    id: int | None = None
    attribute: str = "Strength"
    test_kind: str = "check"
    attribute_modifier: int = 0
    skill_bonus: int = 0
    rolls: list[int] = field(default_factory=list)
    reason: str = ""
    skill_name: str = ""
    level: int = 0
    bonus: int = 1
    roll: int = 0
    total: int = 0
    dc: int = 15
    outcome: str = "failure"
    created_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Returns a JSON-serializable skill-check dictionary."""

        return asdict(self)


@dataclass
class SkillsState:
    """Player skills and recent d20 tests."""

    skills: list[Skill] = field(default_factory=list)
    recent_checks: list[D20Test] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Returns a JSON-serializable skills-state dictionary."""

        return {
            "skills": [skill.to_dict() for skill in self.skills],
            "recent_checks": [check.to_dict() for check in self.recent_checks],
        }


@dataclass
class CharacterSpell:
    """One authoritative spell known by the player character."""

    spell_id: str = ""
    name: str = ""
    tier: int = 0
    school: str = ""
    description: str = ""
    casting_time: str = "Action"
    range: str = ""
    duration: str = ""
    requirements: str = ""
    mana_cost: int = 0
    prepared: bool = True
    favorite: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class MagicResourcePool:
    """One deterministic mana or tiered-slot resource pool."""

    pool_id: str = ""
    name: str = ""
    resource_type: str = ""
    tier: int = 0
    current_amount: int = 0
    maximum_amount: int = 0
    recovery_rule: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ActiveMagicEffect:
    """One ongoing magical effect visible to the player and Gemini."""

    effect_id: str = ""
    spell_id: str = ""
    name: str = ""
    target: str = ""
    description: str = ""
    start_elapsed_minutes: int = -1
    end_elapsed_minutes: int = -1
    requires_concentration: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class MagicAdvancement:
    """One durable, narratively meaningful magic-development record."""

    advancement_id: str = ""
    category: str = ""
    significance: str = "meaningful"
    reason: str = ""
    spell_id: str = ""
    source: str = ""
    message_id: str = ""
    elapsed_minutes: int = -1
    created_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class MagicState:
    """The composed player-magic configuration and current tracked state."""

    configuration: dict[str, Any] = field(default_factory=dict)
    known_spells: list[CharacterSpell] = field(default_factory=list)
    resource_pools: list[MagicResourcePool] = field(default_factory=list)
    active_effects: list[ActiveMagicEffect] = field(default_factory=list)
    advancement_summary: dict[str, Any] = field(default_factory=dict)
    advancement_history: list[MagicAdvancement] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "configuration": dict(self.configuration),
            "known_spells": [spell.to_dict() for spell in self.known_spells],
            "resource_pools": [pool.to_dict() for pool in self.resource_pools],
            "active_effects": [effect.to_dict() for effect in self.active_effects],
            "advancement_summary": dict(self.advancement_summary),
            "advancement_history": [
                advancement.to_dict() for advancement in self.advancement_history
            ],
        }


@dataclass
class ActiveTask:
    """A visible ongoing quest, commission, order, or other obligation."""

    id: str | None = None
    name: str = ""
    category: str = "Task"
    status: str = "Active"
    description: str = ""
    requester: str = ""
    location: str = ""
    reward: str = ""
    due_date: str = ""
    due_elapsed_minutes: int = -1
    notes: str = ""
    created_at: str = ""
    updated_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Returns a JSON-serializable active-task dictionary."""

        return asdict(self)


@dataclass
class ActiveTasksState:
    """The player's current active tasks and pending obligations."""

    tasks: list[ActiveTask] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Returns a JSON-serializable active-tasks dictionary."""

        return {"tasks": [task.to_dict() for task in self.tasks]}


@dataclass
class SettingsState:
    """Save-specific settings that affect the adventure runtime."""

    player_name: str = ""
    theme: str = "Light"
    values: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Returns a JSON-serializable settings-state dictionary."""

        return asdict(self)


@dataclass
class AdventureState:
    """The composed source-of-truth state for an adventure save."""

    metadata: AdventureMetadata = field(default_factory=AdventureMetadata)
    player: PlayerState = field(default_factory=PlayerState)
    world: WorldState = field(default_factory=WorldState)
    travel: TravelState = field(default_factory=TravelState)
    inventory: InventoryState = field(default_factory=InventoryState)
    item_catalog: ItemCatalogState = field(default_factory=ItemCatalogState)
    currency: CurrencyState = field(default_factory=CurrencyState)
    calendar: CalendarState = field(default_factory=CalendarState)
    alchemy: AlchemyNotebookState = field(default_factory=AlchemyNotebookState)
    skills: SkillsState = field(default_factory=SkillsState)
    magic: MagicState = field(default_factory=MagicState)
    active_tasks: ActiveTasksState = field(default_factory=ActiveTasksState)
    timed_events: list[dict[str, Any]] = field(default_factory=list)
    history: HistoryState = field(default_factory=HistoryState)
    settings: SettingsState = field(default_factory=SettingsState)

    def to_dict(self) -> dict[str, Any]:
        """Returns a JSON-serializable adventure-state dictionary."""

        return {
            "metadata": self.metadata.to_dict(),
            "player": self.player.to_dict(),
            "world": self.world.to_dict(),
            "travel": self.travel.to_dict(),
            "inventory": self.inventory.to_dict(),
            "item_catalog": self.item_catalog.to_dict(),
            "currency": self.currency.to_dict(),
            "calendar": self.calendar.to_dict(),
            "alchemy": self.alchemy.to_dict(),
            "skills": self.skills.to_dict(),
            "magic": self.magic.to_dict(),
            "active_tasks": self.active_tasks.to_dict(),
            "timed_events": self.timed_events,
            "history": self.history.to_dict(),
            "settings": self.settings.to_dict(),
        }
