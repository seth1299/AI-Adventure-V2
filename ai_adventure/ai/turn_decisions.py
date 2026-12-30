"""Decisions questions for rule context, D20 checks, and queued actions."""

from ai_adventure.ai.gemini_decisions import (
    add_catalog_questions, ask_decisions, best_catalog_choice, choice, yes_no,
)
from ai_adventure.context.tags import CONTEXT_TAG_DESCRIPTIONS
from ai_adventure.stats import ATTRIBUTES
from ai_adventure.turn_actions import TurnAction, explicit_action_condition


TEST_KINDS = {
    "check": "an attempted action with meaningful uncertainty or opposition",
    "attack": "an attack whose ability to hit a target is uncertain",
    "save": "a reaction to resist an established hazard or effect",
}
DIFFICULTIES = {
    "trivial": "DC 5, very little opposition or difficulty, but a meaningful consequence on failure",
    "easy": "DC 10, modest difficulty",
    "normal": "DC 15, a meaningful challenge for an average adventurer",
    "hard": "DC 20, strong opposition or a difficult task",
    "very hard": "DC 25, extraordinary opposition or difficulty",
    "extreme": "DC 30, near the limit of what is possible",
}
ROLL_CIRCUMSTANCES = {
    "normal": "No material situational factor, or both an advantage and a disadvantage apply. Roll one d20.",
    "advantage": "An established circumstance materially helps this test, such as timely aid or useful leverage. Roll two d20s and keep the higher.",
    "disadvantage": "An established circumstance materially hinders this test, such as poor visibility when sight matters. Roll two d20s and keep the lower.",
}
CHECK_THRESHOLD = 0.65
CONTEXT_THRESHOLD = 0.55


def plan_turn(api_key: str, contents: str, packet: dict, *, routine_command: bool) -> dict:
    actions = packet.get("player_actions") or [{
        "action_index": 1, "action_type": "do", "text": packet["player_command"],
    }]
    questions = {
        f"context_{tag}": yes_no(
            f"Do the player's current actions materially require the narrator's rules or data about {description}?",
            "This context would affect the response to at least one current action or question.",
            "Only incidental, historical, or redundant to the current actions.",
        )
        for tag, description in CONTEXT_TAG_DESCRIPTIONS.items()
    }
    if routine_command:
        questions["scene_risk"] = yes_no(
            "Does the established scene give this otherwise routine action a concrete risk that warrants a D20 test?",
            "There is an established hazard, barrier, or opposition that affects this particular action.",
            "The scene provides no specific stakes for this action. Hypothetical or invented danger does not count.",
        )
    known_skills = {
        f"skill_{i}": skill for i, skill in enumerate(packet["known_skills"])
        if str(skill.get("name") or "").strip()
    }
    skill_options = {
        key: f"{skill['name']} (level {skill.get('level', 1)}, {skill.get('attribute') or 'no saved attribute'}). {skill.get('description') or ''}"
        for key, skill in known_skills.items()
    }
    test_questions = []
    condition_questions = []
    for action in actions:
        index = action["action_index"]
        subject = f"Player action {index}" if packet.get("player_actions") else "player_command"
        if action["action_type"] == "ask_gm":
            continue
        explicit = explicit_action_condition(TurnAction(action["action_type"], action["text"]), index)
        if index > 1 and explicit is None:
            options = {
                f"{earlier}_{outcome}": f"Action {index} is explicitly contingent on action {earlier} ending in {outcome}."
                for earlier in range(1, index) for outcome in ("success", "failure")
            }
            keys = add_catalog_questions(
                questions, f"dependency_{index}",
                f"Which earlier outcome does {subject} explicitly depend on? Mere sequencing is unconditional.",
                options, "Unconditional or no dependency on an earlier action listed here.",
            )
            condition_questions.append((index, keys))
        for kind, description in TEST_KINDS.items():
            prefix = f"action_{index}_{kind}"
            test = f"{kind} for {subject} ({description})"
            questions[f"{prefix}_required"] = yes_no(
                f"Does the game need to resolve a D20 {test} before narration? Judge the action if its stated condition holds. "
                "The player's request to roll does not establish a need or a hazard.",
                "A distinct roll materially affects an uncertain outcome with meaningful stakes in the established scene. "
                "A Retcon may need a missed check.",
                "A routine action, ordinary speech, hypothetical, presumed access, or a roll already resolved. "
                "Also choose no for a trivial task the character's skill makes straightforward, or a trap-only "
                "inspection of a container saved as trap-free. Do not imagine a trap or other hazard to justify rolling. "
                "Do not count the same uncertainty as both a check and an attack or save.",
            )
            questions[f"{prefix}_attribute"] = choice(
                f"Which attribute governs the D20 {test} if it is needed?", dict.fromkeys(ATTRIBUTES, ""),
            )
            questions[f"{prefix}_difficulty"] = choice(
                f"What is the baseline difficulty of the D20 {test}, independent of player bonuses and roll circumstance?",
                DIFFICULTIES,
            )
            questions[f"{prefix}_circumstance"] = choice(
                f"Should the player have situational Advantage, Disadvantage, or a normal roll for the D20 {test}? "
                "Use the established circumstances of this action. Do not invent conditions or count them twice "
                "through the difficulty, skill bonus, or survival modifier.",
                ROLL_CIRCUMSTANCES,
            )
            skill_keys = add_catalog_questions(
                questions, f"{prefix}_skill", f"Which available trained skill directly applies to the D20 {test}?",
                skill_options, "Use the attribute alone when none of these skills directly applies.",
            )
            test_questions.append((action, kind, prefix, skill_keys))

    answers = ask_decisions(api_key, contents, questions, "story context and D20 decisions")
    checks = []
    for action, kind, prefix, skill_keys in test_questions:
        if answers[f"{prefix}_required"].noul < CHECK_THRESHOLD:
            continue
        skill = known_skills.get(best_catalog_choice(answers, skill_keys, minimum=0.5), {})
        attribute = skill.get("attribute")
        if attribute not in ATTRIBUTES:
            attribute = answers[f"{prefix}_attribute"].choice
        circumstance = answers[f"{prefix}_circumstance"].choice
        action_text = " ".join(action["text"].split())[:240]
        reason = f"Resolve the {kind} for the attempted action: {action_text}"
        if routine_command and answers["scene_risk"].noul >= 0.8:
            reason = f"An established scene risk calls for a {kind}: {action_text}"
        check = {
            "action_index": action["action_index"], "attribute": attribute, "test_kind": kind,
            "reason": reason,
            "difficulty": answers[f"{prefix}_difficulty"].choice,
            "advantage": circumstance == "advantage",
            "disadvantage": circumstance == "disadvantage",
        }
        if skill:
            check["skill_name"] = skill["name"]
        checks.append(check)
    conditions = []
    for index, keys in condition_questions:
        if selected := best_catalog_choice(answers, keys, minimum=0.65):
            earlier, outcome = selected.split("_", 1)
            conditions.append({"action_index": index, "depends_on": int(earlier), "outcome": outcome})
    tags = {tag for tag in CONTEXT_TAG_DESCRIPTIONS if answers[f"context_{tag}"].noul >= CONTEXT_THRESHOLD}
    if checks:
        tags.update({"skill", "uncertainty"})
    return {"checks": checks, "relevant_tags": sorted(tags), "conditions": conditions}
