from __future__ import annotations

import re


_STARTING_NPC_ROLE_LABEL = re.compile(
    r"(?:(?:the|a|an|local|old|young|village|town|city|guild|party|squad)\s+)*"
    r"(?:npc|unknown|unnamed|contact|healer|medic|doctor|nurse|priest|cleric|"
    r"merchant|shopkeeper|innkeeper|bartender|blacksmith|guard|captain|scout|"
    r"warrior|tank|fighter|mage|wizard|thief|rogue|guide|companion|ally|recruit)"
    r"(?:\s*#?\d+)?",
    re.IGNORECASE,
)


def starting_npc_name_is_role_label(name: str) -> bool:
    """Identify common NPC placeholders without guessing from an unfamiliar name."""
    return _STARTING_NPC_ROLE_LABEL.fullmatch(name.strip()) is not None


GENERIC_PROPER_NOUN_PLACEHOLDER_RULE = (
    "Do not use bare category labels as final proper nouns for meaningful "
    "institutions, factions, shops, taverns, roads, landmarks, districts, or "
    "locations. Names such as 'the Police Department', 'the Church', "
    "'the Market', 'the Tavern', 'the Guild', 'the Harbor', 'the Hospital', "
    "'the Academy', 'the Manor', and 'the Warehouse' are placeholders unless "
    "the player explicitly supplied that exact name. Give each important "
    "entity an in-world proper name, official office/precinct name, or local "
    "nickname; if the prose says it is known locally by a nickname, use that "
    "nickname or a concrete official name as the durable lore key. For "
    "example, prefer 'The Blue Wall' or 'Heights Central Precinct' over "
    "'the Police Department' when writing lore keys."
)
