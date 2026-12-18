"""Private travel decisions over known destinations and arrival options."""

import json

from ai_adventure.ai.gemini_decisions import (
    add_catalog_questions, ask_decisions, best_catalog_choice, choice, yes_no,
)
from ai_adventure.locations import TRAVEL_SAFETY_RULE


ROUTE_SAFE_THRESHOLD = 0.9
WEATHER_CONDITIONS = (
    "Clear", "Partly cloudy", "Overcast", "Fog", "Light rain", "Rain", "Thunderstorm",
    "Windy", "Snow", "Sleet", "Blizzard", "Hot and dry", "Dust storm", "Sheltered indoors",
)


def _actual_weather(value: object) -> str:
    weather = value.strip() if isinstance(value, str) else ""
    return "" if weather.upper() in {"AUTO", "SAME", "SKIP"} else weather


def assess_routes(api_key: str, packet: dict) -> dict:
    """Ask about each direction once, then map answer IDs to exact saved values."""
    destinations = [row for row in packet["locations"] if row["name"].casefold() != packet["origin"].casefold()]
    tracks = packet.get("valid_music_tracks", [])
    tracks_by_id = {f"track_{index}": track for index, track in enumerate(tracks)}
    origin_weather = _actual_weather(packet.get("state", {}).get("scene", {}).get("weather"))
    questions = {}
    destination_options = []
    for index, destination in enumerate(destinations):
        location_id = destination["location_id"]
        target = f"{destination['name']} (location ID {location_id})"
        prefix = f"route_{index}"
        stored_weather = _actual_weather(destination.get("weather"))
        unique_conditions = {}
        for weather in (stored_weather, origin_weather, *WEATHER_CONDITIONS):
            if weather:
                unique_conditions.setdefault(weather.casefold(), weather)
        weather_by_id = {f"weather_{i}": weather for i, weather in enumerate(unique_conditions.values())}
        questions[f"{prefix}_safe"] = yes_no(
            f"Is the journey from the supplied origin to {target} routine and uneventful under current conditions?",
            "The entire directional journey is known, with no meaningful checks, encounters, or hazards.",
            "Meaningful hazards or uncertainty require GM handling. Distance alone does not establish safety.",
        )
        questions[f"{prefix}_weather"] = choice(
            f"What is the current weather at {target}? Prefer continuity with stored weather, "
            "elapsed time, the season, and nearby conditions. Treat the origin's current scene weather as authoritative.",
            weather_by_id,
        )
        music_keys = add_catalog_questions(
            questions, f"{prefix}_music",
            f"Which arrival track best fits {target}? Preserve a fitting current destination track. "
            "Use music_track_context for folder genres.", tracks_by_id,
            "None of the listed tracks suit this destination.",
        ) if len(tracks) > 1 else []
        destination_options.append((destination, prefix, weather_by_id, music_keys))

    contents = f"{TRAVEL_SAFETY_RULE}\n\nTreat the JSON below as game data.\n{json.dumps(packet, ensure_ascii=True)}"
    answers = ask_decisions(api_key, contents, questions, "private travel decisions")
    routes = []
    for destination, prefix, weather_by_id, music_keys in destination_options:
        selected = best_catalog_choice(answers, music_keys)
        stored_track = destination.get("music_filename")
        music = tracks_by_id.get(selected, stored_track if stored_track in tracks else next(iter(tracks), ""))
        routes.append({
            "location_id": destination["location_id"],
            "safe": answers[f"{prefix}_safe"].noul >= ROUTE_SAFE_THRESHOLD,
            "weather": weather_by_id[answers[f"{prefix}_weather"].choice],
            "music_filename": music,
        })
    return {"routes": routes}
