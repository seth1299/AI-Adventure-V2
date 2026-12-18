"""Shared Decisions API transport and typed answer validation."""

from collections.abc import Mapping
import time
from typing import Any

from ai_adventure.ai.gemini_client import create_decisions_client
from ai_adventure.ai.request_metrics import record_attempt
from ai_adventure.text_sanitization import sanitize_english_text


DECISION_MODEL = "gemini-decision-2"
MAX_QUESTIONS = 1000
MAX_OPTIONS = 255


def yes_no(instructions: str, yes: str, no: str) -> dict:
    return {"type": "noul", "instructions": instructions, "criteria": {
        "true_description": yes, "false_description": no,
    }}


def choice(instructions: str, criteria: dict[str, str]) -> dict:
    return {"type": "choice", "instructions": instructions, "criteria": criteria}


def add_catalog_questions(questions: dict, key: str, instructions: str,
                          options: dict[str, str], no_match: str) -> list[str]:
    """Give each group of options a way to report that none of its entries fit."""
    keys = []
    entries = list(options.items())
    for offset in range(0, len(entries), MAX_OPTIONS - 1):
        group = f"{key}_{offset}"
        questions[group] = choice(instructions, {
            "none": no_match, **dict(entries[offset:offset + MAX_OPTIONS - 1]),
        })
        keys.append(group)
    return keys


def best_catalog_choice(answers: Mapping, keys: list[str], minimum: float = 0.0) -> str | None:
    matches = (answers[key] for key in keys if answers[key].choice != "none")
    best = max(matches, key=lambda answer: answer.confidence, default=None)
    return best.choice if best is not None and best.confidence >= minimum else None


def ask_decisions(api_key: str, contents: str, questions: dict[str, dict], label: str) -> dict[str, Any]:
    if not questions:
        return {}
    entries = list(questions.items())
    answers = {}
    contents = sanitize_english_text(contents)
    with create_decisions_client(api_key) as client:
        for offset in range(0, len(entries), MAX_QUESTIONS):
            batch = dict(entries[offset:offset + MAX_QUESTIONS])
            response = None
            valid = False
            started = time.perf_counter()
            try:
                response = client.decisions.create(
                    model=DECISION_MODEL, input=contents, questions=batch, timeout=8.0,
                )
                answers.update(_validated_answers(response, batch))
                valid = True
            finally:
                record_attempt(label=label, model=DECISION_MODEL, attempt=1,
                               started=started, response=response,
                               details={"api": "decisions", "succeeded": valid})
    return answers


def _validated_answers(response: Any, questions: dict[str, dict]) -> Mapping[str, Any]:
    answers = getattr(response, "answers", None)
    if not isinstance(answers, Mapping) or answers.keys() != questions.keys():
        raise ValueError("Gemini returned an incomplete decision response.")
    for key, question in questions.items():
        answer = answers[key]
        if answer.type != question["type"]:
            raise ValueError(f"Gemini returned an unexpected answer type for {key}.")
        confidence = answer.confidence
        if not isinstance(confidence, (float, int)) or not 0 <= confidence <= 1:
            raise ValueError(f"Gemini returned invalid confidence for {key}.")
        if answer.type == "noul":
            if not isinstance(answer.noul, (float, int)) or not 0 <= answer.noul <= 1:
                raise ValueError(f"Gemini returned an invalid yes/no probability for {key}.")
        elif answer.choice not in question["criteria"]:
            raise ValueError(f"Gemini returned an unknown option for {key}.")
    return answers
