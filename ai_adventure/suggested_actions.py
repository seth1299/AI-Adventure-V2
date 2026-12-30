"""Player-facing action labels and separately composed submission prompts."""
import re
from typing import Any

from ai_adventure.item_names import singularize_item_name

ACTION_SCHEMA = {"anyOf": [
    {"type": "object", "properties": {
        "label": {"type": "string", "maxLength": 80, "description": "Short, friendly button label, e.g. Rest and eat."},
        "prompt": {"type": "string", "maxLength": 600, "description": "A detailed action phrase starting with a base-form verb, without a subject or 'will'. Express only this option's intent."},
    }, "required": ["label", "prompt"], "additionalProperties": False},
    {"type": "string"},
]}

ACTION_RULE = (
    "Return suggested_actions as objects with label and prompt. label is a short, friendly "
    "button caption (e.g. Rest and eat); prompt is the fuller action phrase for the editable draft. "
    "Start prompt with a base-form verb such as 'search' or 'take'. The app supplies the "
    "subject and 'will', so omit the character name, pronouns as the subject, and auxiliary verbs. "
    "Describe intent, never guaranteed success, invented dialogue, rewards, or additional "
    "unrequested actions. Keep labels and prompts faithful to the same option. "
    "Base every option on the scene after the response and its events. Omit actions already completed "
    "or targets already consumed, removed, or depleted. If the player just took every item from a find, "
    "suggest using those items or looking for a new source. Only suggest collecting more when the scene "
    "establishes more remain. "
    "Example: label='Rest and eat', prompt='take some time to rest and eat'."
)


_PICKUP_ACTION = re.compile(
    r"^(?:(?:the player character|i|you|he|she|they|[\w' -]+) will )?"
    r"(?:(?:carefully|gently|quickly)\s+)?"
    r"(?:harvest|gather|collect|pick(?: up)?|take|retrieve|loot)\s+"
    r"(?:(?:the|both|all|of|two|three|pair|\d+)\s+)*(.+?)[.!?]?$",
    re.IGNORECASE,
)


def filter_repeated_pickups(actions: list[dict], turn_events: list[dict]) -> list[dict]:
    """Hide direct pickups of the same items this turn already awarded."""
    acquired = set()
    for event in turn_events:
        if event["status"] != "applied":
            continue
        payload = event["payload"]
        if event["event_type"] in {"InventoryItemAddedEvent", "ItemAddedEvent"} and not payload.get("owner_npc_id"):
            items = [payload]
        elif event["event_type"] == "ContainerContentsTakenEvent":
            items = payload.get("items", [])
        else:
            continue
        for item in items:
            for name in (item.get("item_name"), item.get("name"), item.get("basic_name")):
                if name:
                    acquired.add(singularize_item_name(str(name).casefold()))

    def repeats_pickup(action: dict) -> bool:
        # Prefer the submitted intent. It can distinguish a new search or a
        # fresh source even when the shorter button label is ambiguous.
        prompt = str(action.get("prompt") or action.get("label") or "").strip()
        match = _PICKUP_ACTION.fullmatch(prompt)
        if not match:
            return False
        target = re.sub(r"\s+(?:carefully|gently|quickly)$", "", match[1].casefold())
        target = singularize_item_name(target)
        return target in acquired or re.sub(r" (?:flower|blossom)$", "", target) in acquired

    return [action for action in actions if not repeats_pickup(action)] if acquired else actions


def action_prompts(raw_actions: Any) -> dict[str, str]:
    return {
        str(action["label"]).strip(): str(action["prompt"]).strip()
        for action in raw_actions if isinstance(action, dict)
        and str(action.get("label", "")).strip() and str(action.get("prompt", "")).strip()
    } if isinstance(raw_actions, list) else {}


def compose_action_prompt(
    text: str, *, style: str = "second_person_limited", player_name: str = "", fallback_label: str = "",
) -> str:
    """Compose a draft from a verb phrase or an older, fully worded suggestion."""
    text = str(text or "").strip() or fallback_label.strip()
    name = str(player_name).strip() or "The player character"
    actor = name if str(style).startswith("third_person") else "I"
    subjects = rf"(?:{re.escape(name)}|the player character|I|you|he|she|they)"
    bare_will = "" if name.casefold() == "will" else "|will"
    lead_in = rf"(?:{subjects}(?:['’]ll|\s+(?:will|intends?\s+to)){bare_will})"
    intent = re.sub(rf"^(?:{lead_in}\s+)+", "", text, flags=re.IGNORECASE).strip()
    subject = re.match(rf"{subjects}(?=\s)", intent, flags=re.IGNORECASE)
    if subject:
        # A complete clause already has an inflected verb. Use the label when
        # the clause's perspective does not match the current narration style.
        if subject.group().casefold() == actor.casefold() or not fallback_label:
            return intent if intent.endswith((".", "?", "!")) else intent + "."
        intent = fallback_label.strip()
    if not intent:
        intent = fallback_label.strip()
        if not intent:
            return ""
    # Preserve proper names and acronyms; ordinary imperative verbs become clauses.
    words = intent.split(" ", 1)
    if words[0] in {"Look", "Ask", "Rest", "Eat", "Take", "Inspect", "Check", "Head", "Search", "Go", "Talk", "Follow", "Examine", "Open", "Wait", "Continue", "Review", "Put", "Move", "Return"}:
        intent = intent[0].lower() + intent[1:]
    if not intent.endswith((".", "?", "!")):
        intent += "."
    return f"{actor} will {intent}"


def saved_actions(
    labels: list[str], prompts: dict[str, str], *, style: str = "second_person_limited", player_name: str = "",
) -> list[dict[str, str]]:
    return [
        {
            "label": str(label),
            "prompt": compose_action_prompt(
                prompts.get(label, label), style=style, player_name=player_name, fallback_label=label,
            ),
        }
        for label in labels[:4] if str(label).strip()
    ]


def strip_terminal_turn_prompt(text: str) -> str:
    """Removes Gemini-supplied end-of-turn prompt text before app formatting."""

    clean_text = str(text).strip()

    if not clean_text:
        return ""

    return re.sub(
        (
            r"(?:\s*\n*)what\s+"
            r"(?:do|does|did|will)\s+"
            r"(?:you|i|[A-Za-z][^?\n]{0,80}?)\s+"
            r"(?:(?:do\s+)?(?:now|next)|do)\?\s*$"
        ),
        "",
        clean_text,
        flags=re.IGNORECASE,
    ).strip()
