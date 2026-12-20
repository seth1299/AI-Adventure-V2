"""Player-facing action labels and separately composed submission prompts."""
import re
from typing import Any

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
    "Example: label='Rest and eat', prompt='take some time to rest and eat'."
)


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
