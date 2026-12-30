"""Prepare and commit an explicitly requested, safe time skip."""

from ai_adventure.application.story_turn_service import StoryTurnService
from ai_adventure.persistence.save_repository import SaveRepository


MAX_WAIT_MINUTES = 2_147_483_647


def wait_context(repository: SaveRepository, minutes: int) -> dict | None:
    """A snapshot of the evidence used to authorize the wait."""
    if type(minutes) is not int or not 1 <= minutes <= MAX_WAIT_MINUTES:
        return None
    survival = repository.survival_status()
    location = repository.get_state_value("location", "").strip()
    if survival["enabled"] or survival["fate"] != "alive" or not location:
        return None
    health = repository.player_stats()["health_current"]
    if health <= 0:
        return None
    place = repository.find_travel_location(location) or {}
    setup = repository.get_setting("new_game.setup", {})
    if not isinstance(setup, dict):
        setup = {}
    return {
        "location": location,
        "location_description": place.get("description", ""),
        "arrival_id": repository.get_setting("travel.arrival_id", ""),
        "weather": repository.get_state_value("weather", ""),
        "display_time": repository.get_state_value("time", ""),
        "elapsed_calendar_minutes": repository.get_current_calendar_minute(),
        "requested_minutes": minutes,
        "health": health,
        "genre": setup.get("specified_genre", ""),
        "world_context": setup.get("world_context", ""),
        "recent_scene": [
            {"id": entry["id"], "kind": entry["kind"], "content": entry["content"]}
            for entry in repository.list_history(limit=12, kinds=("player", "story"))
        ],
        "active_timed_events": repository.list_timed_events(),
        "active_tasks": repository.list_active_tasks(),
    }


def complete_safe_wait(repository: SaveRepository, context: dict, *, message_id: str) -> bool:
    """Apply an approved wait exactly once, only if its safety evidence still matches."""
    with repository.transaction():
        if repository.event_receipt(message_id, "local_wait"):
            return True
        minutes = context["requested_minutes"]
        if wait_context(repository, minutes) != context:
            return False

        duration = f"{minutes:,} {'minute' if minutes == 1 else 'minutes'}"
        StoryTurnService.record_player_action(repository, f"Wait for {duration}.", message_id=message_id)
        results = StoryTurnService.apply_suggested_events(
            repository, message_id=message_id, suggested_events=[{
                "type": "StatusUpdatedEvent",
                "payload": {"location": "AUTO", "weather": "AUTO", "minutes_passed": minutes},
            }],
        )
        if len(results) != 1 or results[0].status != "applied":
            raise RuntimeError("Could not apply the wait status update.")
        repository.append_history("story", f"You wait for {duration}.", message_id=message_id, turn_id=message_id)
        repository.record_event_receipt(message_id, "local_wait", {"minutes": minutes})
        return True
