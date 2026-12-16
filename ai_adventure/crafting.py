"""Deterministic crafting rules shared by persistence, UI, and Gemini context."""

from __future__ import annotations

import math
from typing import Any

from ai_adventure.alchemy.ingredients import normalize_measurement_unit, normalize_recipe_ingredients
from ai_adventure.skills.rules import clamp_skill_level


DEFAULT_CRAFTING_SKILL = "Crafting"
DEFAULT_ACTIVE_WORK_AMOUNT = 30
DEFAULT_ACTIVE_MINUTES_PER_WORK = 1
MAX_CRAFTING_QUANTITY = 999


def crafting_units_match(owned_unit: str, required_unit: str) -> bool:
    """Treat named individual objects as 'each', without converting measures."""
    owned = owned_unit.strip().casefold()
    required = required_unit.strip().casefold()
    count_units = {
        "each", "item", "items", "unit", "units", "piece", "pieces",
        "stalk", "stalks", "fiber", "fibers", "spool", "spools",
        "skein", "skeins", "bundle", "bundles", "sheet", "sheets",
        "hide", "hides", "pelt", "pelts", "log", "logs", "plank", "planks",
        "ingot", "ingots", "bar", "bars", "bottle", "bottles",
        "jar", "jars", "vial", "vials",
    }
    return owned == required or (required == "each" and owned in count_units)


def normalize_recipe_stages(value: Any, *, active_work_amount: Any = None) -> list[dict[str, Any]]:
    """Returns a validated active/passive stage list for a recipe."""

    stages: list[dict[str, Any]] = []
    if isinstance(value, list):
        for index, raw_stage in enumerate(value):
            if not isinstance(raw_stage, dict):
                continue
            kind = str(raw_stage.get("kind", raw_stage.get("type", "active"))).strip().casefold()
            if kind not in {"active", "passive"}:
                continue
            stage_id = str(raw_stage.get("stage_id", raw_stage.get("id", f"stage_{index + 1}"))).strip()
            if not stage_id:
                stage_id = f"stage_{index + 1}"
            stage: dict[str, Any] = {"stage_id": stage_id, "kind": kind}
            if kind == "active":
                stage["work_amount"] = _positive_int(
                    raw_stage.get("work_amount", raw_stage.get("work", DEFAULT_ACTIVE_WORK_AMOUNT)),
                    DEFAULT_ACTIVE_WORK_AMOUNT,
                )
                stage["estimated_minutes"] = _positive_int(
                    raw_stage.get("estimated_minutes", raw_stage.get("minutes", 0)),
                    0,
                )
            else:
                stage["duration_minutes"] = _positive_int(
                    raw_stage.get("duration_minutes", raw_stage.get("minutes", 0)),
                    0,
                )
            stage["required_tool_item_uuids"] = _string_list(
                raw_stage.get("required_tool_item_uuids", raw_stage.get("tool_item_uuids", []))
            )
            stage["required_tool_item_names"] = _string_list(
                raw_stage.get("required_tool_item_names", raw_stage.get("tool_names", []))
            )
            stage["label"] = str(raw_stage.get("label", "")).strip()
            stages.append(stage)

    if not stages:
        stages.append(
            {
                "stage_id": "active",
                "kind": "active",
                "work_amount": _positive_int(active_work_amount, DEFAULT_ACTIVE_WORK_AMOUNT),
                "estimated_minutes": 0,
                "required_tool_item_uuids": [],
                "required_tool_item_names": [],
                "label": "",
            }
        )
    return stages


def normalize_recipe_plan(recipe: dict[str, Any]) -> dict[str, Any]:
    """Normalizes the deterministic fields stored with one recipe."""

    stages = normalize_recipe_stages(
        recipe.get("stages", []),
        active_work_amount=recipe.get("active_work_amount", recipe.get("work_amount")),
    )
    tools = _string_list(
        recipe.get("required_tool_item_uuids", recipe.get("required_tools", []))
    )
    tool_names = _string_list(recipe.get("required_tool_item_names", []))
    return {
        "skill_name": str(recipe.get("skill_name", DEFAULT_CRAFTING_SKILL)).strip()
        or DEFAULT_CRAFTING_SKILL,
        "stages": stages,
        "required_tool_item_uuids": tools,
        "required_tool_item_names": tool_names,
        "result_item_uuid": str(recipe.get("result_item_uuid", "")).strip(),
        "result_item_name": str(recipe.get("result_item_name", "")).strip(),
        "result_item_description": str(recipe.get("result_item_description") or "").strip(),
    }


def inventory_item_uuid(item: dict[str, Any]) -> str:
    """Returns the stable identity used for deterministic item matching."""

    metadata = item.get("metadata", {})
    if not isinstance(metadata, dict):
        metadata = {}
    return str(metadata.get("item_uuid", item.get("item_uuid", ""))).strip()


def evaluate_recipe_craftability(
    recipe: dict[str, Any],
    inventory_items: list[dict[str, Any]],
    *,
    quantity: int = 1,
) -> dict[str, Any]:
    """Evaluates exact ingredient/tool availability without changing state."""

    requested_quantity = min(MAX_CRAFTING_QUANTITY, max(1, _positive_int(quantity, 1)))
    inventory_by_uuid: dict[str, dict[str, Any]] = {}
    inventory_by_name: dict[str, dict[str, Any]] = {}
    for item in inventory_items:
        if not isinstance(item, dict):
            continue
        identity = inventory_item_uuid(item)
        name = str(item.get("name", "")).strip().casefold()
        if identity:
            previous = inventory_by_uuid.setdefault(
                identity,
                {"quantity": 0, "quantity_unit": str(item.get("quantity_unit", "each"))},
            )
            previous["quantity"] += max(0, _positive_int(item.get("quantity"), 0))
        if name:
            previous = inventory_by_name.setdefault(
                name,
                {"quantity": 0, "quantity_unit": str(item.get("quantity_unit", "each"))},
            )
            previous["quantity"] += max(0, _positive_int(item.get("quantity"), 0))

    missing_ingredients: list[dict[str, Any]] = []
    possible_quantity: int | None = None
    for ingredient in normalize_recipe_ingredients(recipe.get("ingredients", [])):
        name = str(ingredient.get("reagent_name", "")).strip()
        identity = str(ingredient.get("item_uuid", "")).strip()
        required_per_result = max(1, _positive_int(ingredient.get("quantity"), 1)) * max(
            1, _positive_int(ingredient.get("measure_amount"), 1)
        )
        required = required_per_result * requested_quantity
        unit = normalize_measurement_unit(ingredient.get("measure_unit", "each"))
        owned_record = inventory_by_uuid.get(identity) if identity else None
        if not identity:
            owned_record = inventory_by_name.get(name.casefold())
        owned = int(owned_record.get("quantity", 0)) if owned_record else 0
        owned_unit = str(owned_record.get("quantity_unit", unit)) if owned_record else unit
        unit_matches = crafting_units_match(owned_unit, unit)
        if not identity or not unit_matches or owned < required:
            missing_ingredients.append(
                {
                    "item_uuid": identity,
                    "name": name,
                    "owned": owned,
                    "owned_unit": owned_unit,
                    "required": required,
                    "required_unit": unit,
                    "reason": (
                        "missing_item_id" if not identity else
                        "unit_mismatch" if not unit_matches else "insufficient_quantity"
                    ),
                }
            )
        possible = 0 if not identity or not unit_matches else owned // required_per_result
        possible_quantity = possible if possible_quantity is None else min(possible_quantity, possible)

    plan = normalize_recipe_plan(recipe)
    missing_tools = _missing_tools(plan, inventory_by_uuid)
    if missing_tools:
        possible_quantity = 0
    if possible_quantity is None:
        possible_quantity = 0
    return {
        "recipe_id": str(recipe.get("id", "")).strip(),
        "recipe_name": str(recipe.get("name", "")).strip(),
        "requested_quantity": requested_quantity,
        "craftable": not missing_ingredients and not missing_tools,
        "craftable_quantity": max(0, possible_quantity),
        "missing_ingredients": missing_ingredients,
        "missing_tools": missing_tools,
    }


def allocate_recipe_ingredients(
    recipe: dict[str, Any], inventory: list[dict[str, Any]], *, quantity: int = 1,
) -> list[int] | None:
    """Return the quantity to consume from each accessible stack, without mutation."""
    consumed = [0] * len(inventory)
    for ingredient in normalize_recipe_ingredients(recipe.get("ingredients", [])):
        identity = ingredient.get("item_uuid")
        if not identity:
            return None
        remaining = ingredient["quantity"] * ingredient["measure_amount"] * quantity
        for index, item in enumerate(inventory):
            if inventory_item_uuid(item) != identity:
                continue
            metadata = item.get("metadata") or {}
            unit = str(item.get("quantity_unit", metadata.get("quantity_unit", "each")))
            contents = metadata.get("container", {}).get("contents", {})
            if not crafting_units_match(unit, ingredient["measure_unit"]) or contents.get("items") or contents.get("currency_base_units"):
                continue
            used = min(remaining, max(0, int(item["quantity"]) - consumed[index]))
            consumed[index] += used
            remaining -= used
            if not remaining:
                break
        if remaining:
            return None
    return consumed


def preview_crafting_queue(
    recipes: list[dict[str, Any]], inventory: list[dict[str, Any]], processes: list[dict[str, Any]],
) -> list[str]:
    """Forecast one batch per queued recipe using the outputs of viable earlier batches."""
    projected = list(inventory)
    active = {str(process.get("recipe_id")): process for process in processes if isinstance(process, dict)}
    statuses = []
    for recipe in recipes:
        plan = normalize_recipe_plan(recipe)
        process = active.get(str(recipe["id"]))
        pending = recipe if process is None else {
            **recipe, "ingredients": [], "stages": plan["stages"][int(process.get("stage_index", 0)):],
        }
        availability = evaluate_recipe_craftability(pending, projected)
        missing = [item["name"] for item in availability["missing_ingredients"]] + availability["missing_tools"]
        if missing:
            statuses.append("Missing " + ", ".join(dict.fromkeys(missing)))
            continue
        output_id = plan["result_item_uuid"]
        consumed = allocate_recipe_ingredients(pending, projected)
        if consumed is None or not output_id:
            statuses.append("Ingredients cannot be used" if consumed is None else "Missing result item")
            continue
        remaining = [
            {**item, "quantity": int(item["quantity"]) - used}
            for item, used in zip(projected, consumed) if int(item["quantity"]) > used
        ]
        missing_tools = evaluate_recipe_craftability({**pending, "ingredients": []}, remaining)["missing_tools"]
        if missing_tools:
            statuses.append("Missing tools after ingredients are used: " + ", ".join(missing_tools))
            continue
        ready_now = evaluate_recipe_craftability(pending, inventory)["craftable"]
        statuses.append("After earlier queued work" if not ready_now else "In progress" if process else "Ready in queue")
        projected = remaining + [{
            "name": plan["result_item_name"], "item_uuid": output_id, "quantity_unit": "each",
            "quantity": max(1, _positive_int(process.get("quantity"), 1)) if process else 1,
        }]
    return statuses


def active_stage_timing(stage: dict[str, Any], quantity: int, level: int) -> tuple[int, int]:
    """Return work units and game minutes for an active stage."""
    work = max(1, int(stage["work_amount"])) * quantity
    # Even when the authored duration is short, each work step spends a minute.
    minutes = max(int(stage.get("estimated_minutes", 0)) * quantity, (work + level - 1) // level)
    return work, minutes


def recipe_estimated_time(recipe: dict[str, Any], skills: list[dict[str, Any]]) -> dict[str, Any]:
    """Returns skill-adjusted active and fixed passive estimates for display."""

    plan = normalize_recipe_plan(recipe)
    skill_name = plan["skill_name"]
    level = 1
    for skill in skills:
        if str(skill.get("name", "")).strip().casefold() == skill_name.casefold():
            level = clamp_skill_level(_positive_int(skill.get("level"), 1))
            break
    active_minutes = 0
    active_work = 0
    for stage in plan["stages"]:
        if stage.get("kind") != "active":
            continue
        work_amount, minutes = active_stage_timing(stage, 1, level)
        active_work += work_amount
        active_minutes += minutes
    passive_minutes = sum(
        _positive_int(stage.get("duration_minutes"), 0)
        for stage in plan["stages"]
        if stage.get("kind") == "passive"
    )
    return {
        "skill_name": skill_name,
        "skill_level": level,
        "active_minutes": active_minutes,
        "passive_minutes": passive_minutes,
        "active_work_amount": active_work,
    }


def recipe_progress(
    recipe: dict[str, Any], process: dict[str, Any] | None,
    skills: list[dict[str, Any]], *, current_minute: int = 0,
) -> dict[str, Any]:
    """Describe saved work and elapsed waiting time without advancing crafting."""
    stages = normalize_recipe_plan(recipe)["stages"]
    estimate = recipe_estimated_time(recipe, skills)
    level = max(1, int(estimate["skill_level"]))
    saved = process or {}
    quantity = max(1, _positive_int(saved.get("quantity"), 1))
    stage_index = min(len(stages), _positive_int(saved.get("stage_index"), 0))
    total_minutes = completed_minutes = 0.0
    active_remaining = passive_remaining = work_remaining = actions_remaining = 0
    waiting = False
    for index, stage in enumerate(stages):
        if stage["kind"] == "active":
            work, minutes = active_stage_timing(stage, quantity, level)
            done = work if index < stage_index else (
                min(work, _positive_int(saved.get("active_work_completed"), 0))
                if index == stage_index else 0
            )
            remaining = work - done
            credit = _positive_int(saved.get("active_minute_credit"), 0) if index == stage_index else 0
            elapsed = min(minutes, minutes * done // work + credit)
            work_remaining += remaining
            actions_remaining += math.ceil(remaining / level)
            active_remaining += minutes - elapsed
            completed_minutes += max(minutes * done / work, elapsed)
        else:
            minutes = int(stage["duration_minutes"])
            remaining = 0 if index < stage_index else minutes
            due = saved.get("passive_due_minute")
            if index == stage_index and due is not None:
                remaining = min(minutes, max(0, int(due) - current_minute))
                waiting = remaining > 0
            passive_remaining += remaining
            completed_minutes += minutes - remaining
        total_minutes += minutes
    percentage = round(100 * completed_minutes / total_minutes, 2) if total_minutes else (
        100 if stage_index == len(stages) else 0
    )
    return {
        "continuation": process is not None,
        "percentage": min(99.99 if stage_index < len(stages) else 100, max(0, percentage)),
        "active_work_remaining": work_remaining,
        "actions_remaining": actions_remaining,
        "active_minutes_remaining": active_remaining,
        "passive_minutes_remaining": passive_remaining,
        "stage_number": min(stage_index + 1, len(stages)),
        "stage_count": len(stages),
        "stage_label": str(stages[stage_index].get("label", "")) if stage_index < len(stages) else "",
        "waiting": waiting,
    }


def crafting_progress_summary(progress: dict[str, Any]) -> str:
    """Player-facing progress shared by action feedback and the Crafting tab."""
    return (
        f"{progress['percentage']:g}% complete. "
        f"Remaining work: {progress['active_work_remaining']} units "
        f"(~{progress['actions_remaining']} more work actions). "
        f"Estimated time remaining: {progress['active_minutes_remaining']} min active"
        f" + {progress['passive_minutes_remaining']} min passive."
    )


def _missing_tools(
    plan: dict[str, Any],
    inventory_by_uuid: dict[str, dict[str, Any]],
) -> list[str]:
    """Returns player-facing names for unavailable required tools."""

    missing: list[str] = []
    scopes = [
        (
            list(plan["required_tool_item_uuids"]),
            list(plan["required_tool_item_names"]),
        )
    ] + [
        (
            list(stage.get("required_tool_item_uuids", [])),
            list(stage.get("required_tool_item_names", [])),
        )
        for stage in plan["stages"]
    ]
    for required_ids, required_names in scopes:
        for index, identity in enumerate(
            dict.fromkeys(item.strip() for item in required_ids if str(item).strip())
        ):
            if not inventory_by_uuid.get(identity, {}).get("quantity", 0):
                missing.append(
                    str(required_names[index]).strip()
                    if index < len(required_names) and str(required_names[index]).strip()
                    else identity
                )

        # A name without a corresponding UUID is intentionally never
        # considered owned. Names are retained only for a useful message;
        # UUIDs are the authoritative identity for craftability.
        for index, name in enumerate(required_names):
            clean_name = str(name).strip()
            if clean_name and index >= len(required_ids):
                missing.append(clean_name)
    return list(dict.fromkeys(missing))


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return list(dict.fromkeys(str(item).strip() for item in value if str(item).strip()))


def _positive_int(value: Any, default: int) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return default
