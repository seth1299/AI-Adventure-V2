"""Shared possession, discovery, and physical access rules for inventory."""

from __future__ import annotations

from typing import Any, Iterable
from copy import deepcopy
import math
import re

DEFAULT_CARRYING_CAPACITY_LB = 50.0
SPLIT_STACK_SUFFIX = " (split stack)"
CARRIED_LOCATIONS = {"actively_carried", "actively carried", "on_person", "on person"}

LOCATION_STORAGE_RULE = (
    "Every known location has location_scope: broad or specific. Broad covers continents, "
    "regions, cities and districts; specific identifies a room, campsite, hideout or similarly "
    "precise recoverable storage site. Unknown scope is broad. Sublocation status does not "
    "imply specific scope. Never leave items at a broad location or make items there "
    "immediately accessible on arrival. Establish a specific site with LocationUpsertedEvent "
    "and move the player there before storing or retrieving items. Preserve authored scope. "
    "Classify locations automatically from their described extent. This is backend metadata: "
    "never announce scope labels or ask the player to select a classification. Describe "
    "a concrete storage place naturally when one is needed."
)


def location_allows_storage(name: str, locations: Iterable[dict[str, Any]]) -> bool:
    return any(str(row.get("name", "")).strip().casefold() == name.strip().casefold()
               and row.get("location_scope") == "specific" and row.get("knowledge_status") != "rumored"
               for row in locations)



def pounds(value: Any, default: float = 0.0) -> float:
    """Accept finite, nonnegative pounds; legacy missing weights remain unknown."""
    try:
        number = float(value)
        return number if math.isfinite(number) and number >= 0 else default
    except (TypeError, ValueError):
        return default


def is_vehicle(item: dict[str, Any]) -> bool:
    return str(metadata(item).get("item_type", "")).casefold() == "vehicle"


def inventory_load(items: Iterable[dict[str, Any]], base_capacity_lb: float = DEFAULT_CARRYING_CAPACITY_LB) -> dict[str, Any]:
    """Count equipped cargo separately from the player's load and vehicle cargo."""
    rows = {str(item["id"]): item for item in items}
    children: dict[str, list[str]] = {}
    for key, item in rows.items():
        children.setdefault(str(metadata(item).get("container_id", "") or ""), []).append(key)

    def own_weight(item: dict[str, Any]) -> float:
        return pounds(metadata(item).get("weight_lb")) * max(0, int(item.get("quantity", 1)))

    def weight(key: str, seen: set[str]) -> float:
        if key in seen:
            return 0.0
        return own_weight(rows[key]) + sum(weight(child, seen | {key}) for child in children.get(key, []))

    pools = {}
    load = exempt = 0.0
    for key, item in rows.items():
        carried = is_directly_carried(item) and not is_vehicle(item)
        if is_container(item):
            limit = metadata(item).get("carrying_capacity_lb")
            cargo_weight = sum(weight(child, {key}) for child in children.get(key, []))
            equipped = carried and item.get("equipped") is True and int(item.get("quantity", 1)) == 1
            pools[key] = {"name": item["name"], "vehicle": is_vehicle(item), "weight_lb": cargo_weight,
                          "capacity_lb": pounds(limit) if limit is not None else None, "equipped": equipped}
            if carried:
                load += own_weight(item)
                if equipped:
                    exempt += cargo_weight
                else:
                    load += cargo_weight
        elif carried:
            load += own_weight(item)
    base = pounds(base_capacity_lb, DEFAULT_CARRYING_CAPACITY_LB)
    return {"weight_unit": "lb", "weight_lb": load, "base_capacity_lb": base, "equipped_cargo_weight_lb": exempt, "capacity_lb": base, "remaining_lb": base - load, "cargo": pools,
            "unweighed_item_count": sum("weight_lb" not in metadata(item) for item in rows.values())}


def capacity_error(before: list[dict[str, Any]], after: list[dict[str, Any]], base_capacity_lb: float = DEFAULT_CARRYING_CAPACITY_LB) -> str:
    """Reject increased overage, while allowing old overloaded saves to unload."""
    old, new = inventory_load(before, base_capacity_lb), inventory_load(after, base_capacity_lb)
    if max(0.0, new["weight_lb"] - new["capacity_lb"]) > max(0.0, old["weight_lb"] - old["capacity_lb"]) + 1e-8:
        return f"Player carrying capacity exceeded ({new['weight_lb']:g} / {new['capacity_lb']:g} lb)."
    for key, pool in new["cargo"].items():
        if pool["capacity_lb"] is None:
            continue
        prior = old["cargo"].get(key, {})
        over = max(0.0, pool["weight_lb"] - pool["capacity_lb"])
        previous = max(0.0, prior.get("weight_lb", 0.0) - (prior.get("capacity_lb") or 0.0)) if prior.get("capacity_lb") is not None else 0.0
        if over > previous + 1e-8:
            return f"{pool['name']} cargo capacity exceeded ({pool['weight_lb']:g} / {pool['capacity_lb']:g} lb)."
    return ""


INVENTORY_STORAGE_RULE = (
    LOCATION_STORAGE_RULE + " " +
    "Containers are physical items, including ordinary empty boxes and bags. "
    "Their saved contents.items contain only database IDs referencing item_catalog; "
    "quantities and definitions belong to the referenced inventory records. "
    "An item's container_id identifies its parent; moving a container moves its entire "
    "contents with it. available=false means remembered possession, not usable equipment, "
    "ingredients, keys, or sale stock. Physical access requires actively_carried or the "
    "player's exact current specific storage site, and every enclosing container must be open, "
    "unlocked, and safe. Never use or move remote items. moveable=false prevents moving "
    "or storing; storable=false prevents putting the item in a container. A forge or "
    "other fixed installation should have both flags false. Move existing items with "
    "InventoryItemModifiedEvent, preserving identity, rather than remove/add. Never "
    "put a container inside itself or its descendants. Unopened contents remain private; "
    "contents_known becomes true only after a permitted opening or deliberate storage "
    "in an already accessible container. Closing it preserves remembered contents."
    " Record realistic weight_lb in pounds per quantity unit, and carrying_capacity_lb "
    "for Containers and Vehicles (0 for ordinary items). Player carrying capacity is five times Strength in pounds. "
    "An equipped container's own weight counts toward player load, and its contents count only toward its cargo limit. "
    "Loose carried containers and their contents count toward player load. Nested contents count toward every enclosing cargo limit. "
    "Use equipment_slot Back for back-worn gear and Belt for tool belts or gear that clips to a belt. "
    "Other portable containers occupy a hand slot when equipped. Equipment is managed in the Inventory tab. "
    "Items at a specific Location and the contents of containers stored there contribute zero player load, even while "
    "the player is at that site. Vehicle cargo and chassis never count against the "
    "player: actively_carried means the vehicle accompanies them; an exact Location "
    "means parked there. Vehicles cannot nest inside containers. Putting a container "
    "down removes it from player load while preserving its contents. "
    "Do not exceed capacity or narrate a rejected transfer as successful. Unknown legacy "
    "weights are unweighed, not truly weightless; provide weights when establishing items."
)

NEW_GAME_STORAGE_RULE = (
    "Set moveable/storable; fixed installations false. Storage: actively_carried, named "
    "container or exact specific Location. Containers: known empty/private; IDs only. "
    "weight_lb is realistic pounds per quantity unit, not stack. Player load sums "
    "actively carried stacks and their nested contents at character creation; limit is "
    "setup.character.carrying_capacity_lb. Set equipment_slot to Back for back-worn gear "
    "and Belt for tool belts or belt attachments. Equipped containers exempt their cargo during play. "
    "Vehicles have separate cargo limits. Shop/home/workshop items and stored container "
    "contents contribute ZERO player load, even at the current site. Honor storage intent "
    "in basic item_request prose over its default actively_carried field; use finalized "
    "Location names. Never carry fixed installations or add invented items that overload "
    "the player. Never fake lighter weights or larger bag capacity to fit. If requested "
    "items cannot all fit, preserve honest weights and intended storage for player review "
    "before opening narration; do not silently omit items."
)


def metadata(item: dict[str, Any]) -> dict[str, Any]:
    value = item.get("metadata", {})
    return value if isinstance(value, dict) else {}


def inventory_item_base_name(item: dict[str, Any]) -> str:
    """Return the item name without a generated split-stack record suffix."""
    name = str(item.get("name") or "")
    original_name = metadata(item).get("manifest_name")
    if original_name:
        split_name = re.escape(f"{original_name}{SPLIT_STACK_SUFFIX}")
        if re.fullmatch(rf"{split_name}(?: [0-9]+)?", name):
            return str(original_name)
    return name


def is_container(item: dict[str, Any]) -> bool:
    return isinstance(metadata(item).get("container"), dict)


def storage_location(item: dict[str, Any]) -> str:
    return str(item.get("storage_location", metadata(item).get("storage_location", "actively_carried")) or "actively_carried").strip()


def is_directly_carried(item: dict[str, Any]) -> bool:
    return not metadata(item).get("container_id") and storage_location(item).casefold() in CARRIED_LOCATIONS


def inventory_access(items: Iterable[dict[str, Any]], current_location: str, locations: Iterable[dict[str, Any]] = ()) -> dict[str, dict[str, Any]]:
    """Resolve nesting without trusting display labels as container identity."""
    storage_allowed = location_allows_storage(current_location, locations)
    rows = {str(item.get("id", item.get("database_id", ""))): item for item in items}
    results: dict[str, dict[str, Any]] = {}

    def resolve(item_id: str, visiting: set[str]) -> dict[str, Any]:
        if item_id in results:
            return results[item_id]
        if item_id in visiting or item_id not in rows:
            return {"known": False, "available": False, "physical_location": "Unknown", "access_reason": "Invalid container reference."}
        item = rows[item_id]
        parent_id = str(metadata(item).get("container_id", "") or "")
        if parent_id:
            parent = rows.get(parent_id)
            parent_access = resolve(parent_id, visiting | {item_id})
            container = metadata(parent or {}).get("container", {})
            known = parent_access["known"] and bool(container.get("contents_known", container.get("is_open", False)))
            available = known and parent_access["available"] and container.get("is_open") is True and not container.get("is_locked") and not container.get("is_trapped")
            result = {**parent_access, "known": known, "available": bool(available),
                      "access_reason": "" if available else (parent_access["access_reason"] or "The enclosing container is closed, locked, or trapped.")}
        else:
            location = storage_location(item)
            carried = is_directly_carried(item)
            available = carried or bool(storage_allowed and current_location.strip() and location.casefold() == current_location.strip().casefold())
            result = {"known": True, "available": available, "physical_location": current_location if carried else location,
                      "access_reason": "" if available else (
                          "Choose a precise place here, such as a room or campsite, to store and retrieve items."
                          if location.casefold() == current_location.strip().casefold() and not storage_allowed
                          else f"Stored at {location}; you are at {current_location or 'an unknown location'}."
                      )}
        results[item_id] = result
        return result

    for item_id in rows:
        resolve(item_id, set())
    return results


def move_error(item_id: str, destination: str, items: list[dict[str, Any]], current_location: str, base_capacity_lb: float = DEFAULT_CARRYING_CAPACITY_LB, locations: Iterable[dict[str, Any]] = (), *, check_capacity: bool = True, quantity: int | None = None) -> str:
    """Validate a stack move, including source access, nesting, and final load."""
    rows = {str(item["id"]): item for item in items}
    item = rows.get(item_id)
    access = inventory_access(items, current_location, locations)
    if item is None:
        return "This item is no longer in inventory."
    stack_quantity = int(item["quantity"])
    quantity = stack_quantity if quantity is None else quantity
    if type(quantity) is not int or not 1 <= quantity <= stack_quantity:
        return "Enter a whole quantity between 1 and the number of items in the stack."
    partial = quantity < stack_quantity
    if partial and is_container(item):
        return "Move containers and vehicles as whole stacks."
    if metadata(item).get("moveable", True) is not True:
        return "Item cannot be moved/stored."
    if not access[item_id]["available"] or not access[item_id]["known"]:
        return access[item_id]["access_reason"] or "Item is not currently accessible."
    if partial:
        source = str(metadata(item).get("container_id") or storage_location(item))
        if source.casefold() == destination.casefold() or (
            source.casefold() in CARRIED_LOCATIONS and destination.casefold() in CARRIED_LOCATIONS
        ):
            return "Choose a different destination for the split stack."
    parent = rows.get(destination)
    if parent is not None:
        if is_vehicle(item):
            return "Vehicles cannot be stored inside containers."
        container = metadata(parent).get("container", {})
        if int(parent.get("quantity", 1)) != 1:
            return "Choose a single physical container; stacked containers need distinct names."
        if not is_container(parent) or not access[destination]["available"] or not access[destination]["known"]:
            return "Destination container is not currently accessible."
        if not container.get("is_open") or container.get("is_locked") or container.get("is_trapped") or not container.get("contents_initialized"):
            return "Open the destination container before storing items."
        if metadata(item).get("storable", True) is not True:
            return "Item cannot be stored in a container."
        cursor = destination
        seen: set[str] = set()
        while cursor:
            if cursor == item_id or cursor in seen:
                return "A container cannot be placed inside itself or its contents."
            seen.add(cursor)
            cursor = str(metadata(rows.get(cursor, {})).get("container_id", "") or "")
    elif destination.casefold() not in {"actively_carried", "on_person"} and destination.casefold() != current_location.strip().casefold():
        return "Destination is not the player's current location."
    elif destination.casefold() not in {"actively_carried", "on_person"} and not location_allows_storage(destination, locations):
        return "Choose a precise place, such as a room or campsite, before leaving items here."
    # Carrying a box must not bypass the restrictions on a fixed item inside it.
    for child_id, child in rows.items():
        cursor = str(metadata(child).get("container_id", "") or "")
        seen = set()
        while cursor and cursor not in seen:
            if cursor == item_id and metadata(child).get("moveable", True) is not True:
                return "The container holds an item that cannot be moved/stored."
            seen.add(cursor)
            cursor = str(metadata(rows.get(cursor, {})).get("container_id", "") or "")
    if not check_capacity:
        return ""
    after = deepcopy(items)
    moved = next(row for row in after if str(row["id"]) == item_id)
    if partial:
        moved["quantity"] = stack_quantity - quantity
        moved = deepcopy(moved)
        moved.update(id=f"split:{item_id}", quantity=quantity)
        after.append(moved)
    moved.setdefault("metadata", {}).pop("container_id", None)
    if parent is not None:
        moved["metadata"]["container_id"] = destination
    moved["storage_location"] = destination
    if partial or not is_directly_carried(item):
        moved["equipped"] = False
    return capacity_error(items, after, base_capacity_lb)


def plan_batch_move(item_ids: list[str], destination: str, items: list[dict[str, Any]],
                    current_location: str, base_capacity_lb: float = DEFAULT_CARRYING_CAPACITY_LB,
                    locations: Iterable[dict[str, Any]] = ()) -> list[str]:
    """Validate final combined load; return only roots that actually change storage."""
    selected = set(item_ids)
    rows = {str(item["id"]): item for item in items}
    if not selected or not selected.issubset(rows):
        raise ValueError("Select existing inventory items to move.")
    roots = []
    for item_id in dict.fromkeys(item_ids):
        cursor = str(metadata(rows[item_id]).get("container_id", "") or "")
        seen = {item_id}
        while cursor and cursor not in selected and cursor not in seen:
            seen.add(cursor)
            cursor = str(metadata(rows.get(cursor, {})).get("container_id", "") or "")
        if cursor in selected:
            continue  # Selected contents travel inside their selected ancestor.
        if cursor in seen:
            raise ValueError("Invalid container nesting.")
        error = move_error(item_id, destination, items, current_location, base_capacity_lb,
                           locations, check_capacity=False)
        if error:
            raise ValueError(f"{rows[item_id]['name']}: {error}")
        item = rows[item_id]
        parent = str(metadata(item).get("container_id", "") or "")
        same_storage = (storage_location(item).casefold() == destination.casefold()
                        or storage_location(item).casefold() in CARRIED_LOCATIONS and destination.casefold() in CARRIED_LOCATIONS)
        if parent == destination or (not parent and same_storage):
            continue
        roots.append(item_id)
    after = deepcopy(items)
    for item in after:
        if str(item["id"]) not in roots:
            continue
        item_metadata = item.setdefault("metadata", {})
        item_metadata.pop("container_id", None)
        if destination in rows:
            item_metadata["container_id"] = destination
        storage = str(rows[destination]["name"]) if destination in rows else destination
        item["storage_location"] = storage
        item_metadata["storage_location"] = storage
        item["equipped"] = False
    error = capacity_error(items, after, base_capacity_lb)
    if error:
        raise ValueError(error)
    return roots


def batch_move_destinations(item_ids: list[str], items: list[dict[str, Any]], current_location: str,
                            base_capacity_lb: float = DEFAULT_CARRYING_CAPACITY_LB,
                            locations: Iterable[dict[str, Any]] = ()) -> list[tuple[str, str]]:
    """Offer only destinations valid for the complete selection's final load."""
    candidates = [("Actively Carried", "actively_carried")]
    if current_location.strip():
        candidates.append((f"Leave at {current_location}", current_location))
    candidates.extend((str(item["name"]), str(item["id"])) for item in items if is_container(item))
    destinations = []
    for label, destination in candidates:
        try:
            if plan_batch_move(item_ids, destination, items, current_location, base_capacity_lb, locations):
                destinations.append((label, destination))
        except ValueError:
            continue
    return destinations


def move_destinations(item_id: str, items: list[dict[str, Any]], current_location: str, base_capacity_lb: float = DEFAULT_CARRYING_CAPACITY_LB, locations: Iterable[dict[str, Any]] = (), *, quantity: int | None = None) -> list[tuple[str, str]]:
    """Return labels and stable IDs for the player's accessible destinations."""
    item = next((item for item in items if str(item["id"]) == item_id), {})
    parent_id = str(metadata(item).get("container_id", "") or "")
    vehicle = is_vehicle(item)
    destinations = []
    if current_location.strip() and (parent_id or storage_location(item).casefold() != current_location.casefold()):
        action = "Park" if vehicle else "Leave"
        destinations.append((f"{action} at {current_location}", current_location))
    if parent_id or storage_location(item).casefold() not in {"actively_carried", "on_person"}:
        destinations.append(("Take Along" if vehicle else "Actively Carried", "actively_carried"))
    for container in items:
        container_id = str(container["id"])
        if is_container(container) and container_id != parent_id:
            destinations.append((str(container["name"]), container_id))
    return [(label, value) for label, value in destinations if not move_error(item_id, value, items, current_location, base_capacity_lb, locations, quantity=quantity)]


def move_quantity_options(item_id: str, items: list[dict[str, Any]], current_location: str,
                          base_capacity_lb: float, locations: list[dict[str, Any]]) -> list[tuple[str, str, int]]:
    """Return each accessible destination with the largest quantity that fits."""
    item = next((row for row in items if str(row["id"]) == item_id), None)
    if item is None:
        return []
    total = int(item["quantity"])
    args = (item_id, items, current_location, base_capacity_lb, locations)
    full = move_destinations(*args)
    if total <= 1 or is_container(item):
        return [(label, destination, total) for label, destination in full]
    full_destinations = {destination for _, destination in full}
    options = []
    for label, destination in move_destinations(*args, quantity=1):
        maximum = total
        if destination not in full_destinations:
            low, high = 1, total - 1
            while low < high:
                middle = (low + high + 1) // 2
                if move_error(item_id, destination, items, current_location, base_capacity_lb,
                              locations, quantity=middle):
                    high = middle - 1
                else:
                    low = middle
            maximum = low
        options.append((label, destination, maximum))
    return options
