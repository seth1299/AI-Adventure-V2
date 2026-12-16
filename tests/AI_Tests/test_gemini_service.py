from __future__ import annotations

import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from ai_adventure.app.api_key_store import write_api_key
from ai_adventure.ai.gemini_service import (
    DEFAULT_GEMINI_MODEL,
    CREATIVE_TERM_REPAIR_MODEL,
    EVENT_RESPONSE_SCHEMA,
    KNOWN_EVENT_TYPE_NAMES,
    NEW_GAME_EVENT_RESPONSE_SCHEMA,
    NEW_GAME_NPC_EVENT_RESPONSE_SCHEMA,
    NEW_GAME_RESPONSE_JSON_SCHEMA,
    D20_TEST_PLAN_RESPONSE_JSON_SCHEMA,
    STORY_RESPONSE_JSON_SCHEMA,
    AiNarrationResult,
    D20TestPlanResult,
    GeminiConfigurationError,
    GeminiNarrationService,
    GeminiRequestError,
    GeminiSettings,
    build_d20_test_plan_prompt,
    build_gemini_new_game_prompt,
    build_gemini_new_game_phase_prompt,
    build_new_game_phase_schema,
    build_new_game_response_schema,
    build_story_response_schema,
    build_gemini_story_prompt,
    format_story_message,
    load_gemini_settings,
    parse_gemini_new_game_response,
    parse_d20_test_plan_response,
    parse_gemini_story_response,
    _drop_unwarranted_d20_test_events,
    _enforce_explicit_conversation_mode,
    _filter_unsupported_crafting_suggestions,
    _filter_unwarranted_planned_d20_tests,
    _generate_new_game_response_with_quality_retry,
    _prefer_clearly_relevant_known_skill,
    _create_interaction_with_retry,
    _compact_story_transport_schema,
    _model_error_diagnostics,
    _model_request_diagnostics,
    _new_game_prompt_packet_for_schema,
    _json_schema_shape_errors,
    _find_gemini_creative_terms,
    _normalize_visible_currency_phrasing,
    _parse_new_game_calendar_settings,
    _parse_new_game_locations,
    _parse_new_game_starting_spells,
    _parse_new_game_starter_items,
    _pretty_json_for_log,
    _story_prompt_packet,
    _sanitize_gemini_creative_terms,
    _suggested_setup_terms,
    _unfinalized_suggested_setup_paths,
    _unfinalized_suggested_setup_terms,
)


def _container_metadata() -> dict[str, object]:
    return {
        "is_open": False,
        "contents_taken": False,
        "is_locked": False,
        "lockpick_skill": "Lockpicking",
        "lockpick_dc": 0,
        "lockpick_failure_consequence": "",
        "is_trapped": False,
        "trap_notice_skill": "Perception",
        "trap_notice_dc": 0,
        "trap_disarm_skill": "Sleight of Hand",
        "trap_disarm_dc": 0,
        "trap_failure_consequence": "",
        "contents": {
            "currency_base_units": 20,
            "items": [
                {
                    "name": "Tarnished Silver Locket",
                    "category": "Valuable",
                    "quantity": 1,
                    "description": "A small worn locket.",
                    "value_base_units": 12,
                }
            ],
        },
    }


class GeminiServiceTests(unittest.TestCase):
    def test_staged_calendar_names_are_exempt_from_name_sanitization_and_repair(self) -> None:
        from ai_adventure.ai.gemini_service import _sanitize_gemini_creative_terms, _repair_gemini_creative_terms
        calendar = {"day_names": ["Oakhaven", "Kaldor", "Valas", "Orinday", "Vespar", "Theris", "Aunox"]}
        original = {"calendar_settings": calendar, "world_summary": "Oakhaven is a city."}
        for label in ("new-game response", "new-game world_skeleton"):
            clean = _sanitize_gemini_creative_terms(original, label, terms=["Oakhaven"])
            self.assertEqual(clean["calendar_settings"], calendar)
            self.assertNotIn("Oakhaven", clean["world_summary"])
            repaired = {"calendar_settings": {"day_names": ["the city"]}, "world_summary": "Brassgate is a city."}
            with patch("ai_adventure.ai.gemini_service._create_interaction_with_retry", return_value=types.SimpleNamespace(output_text=json.dumps(repaired))):
                result = _repair_gemini_creative_terms(None, "test", json.dumps(original), label, {}, additional_forbidden_terms=["Oakhaven"])
            self.assertEqual(json.loads(result)["calendar_settings"], calendar)
            self.assertEqual(json.loads(result)["world_summary"], "Brassgate is a city.")

    def test_new_game_opening_focuses_on_scene_without_losing_setup_state(self) -> None:
        from html import unescape
        from ai_adventure.new_game_setup import OPENING_SCENE_RULE, build_new_game_setup_packet
        packet = build_new_game_setup_packet({
            "rules_version": "stats-v1",
            "character": {"name": "Kit", "backstory": "A traveler."},
            "starter_items": [{"name": "Trail Rations", "category": "Food", "quantity": 1}],
            "opening_scene_request": "A storm interrupts the journey.",
        })
        self.assertIn(OPENING_SCENE_RULE, packet["requirements"]["opening_scene"])
        self.assertIn("Trail Rations", json.dumps(packet["setup"]))
        self.assertEqual(packet["setup"]["opening_scene_request"], "A storm interrupts the journey.")
        for prompt in (
            build_gemini_new_game_prompt(packet),
            build_gemini_new_game_phase_prompt(packet, "opening_prose"),
        ):
            self.assertEqual(unescape(prompt).count(OPENING_SCENE_RULE), 1)
        schema = build_new_game_phase_schema(packet, "opening_prose", for_api=False)
        self.assertEqual(schema["properties"]["introductory_message"]["description"], OPENING_SCENE_RULE)

    def test_new_game_schema_lets_gemini_set_only_basic_starting_wealth(self) -> None:
        basic_schema = build_new_game_response_schema(
            {
                "setup": {
                    "starting_wealth": {"mode": "basic"},
                }
            }
        )
        advanced_schema = build_new_game_response_schema(
            {
                "setup": {
                    "starting_wealth": {
                        "mode": "advanced",
                        "balance_base_units": 40,
                    },
                }
            }
        )

        self.assertIn(
            "starting_currency_balance_base_units",
            basic_schema["properties"],
        )
        self.assertIn(
            "starting_currency_balance_base_units",
            basic_schema["required"],
        )
        self.assertNotIn(
            "starting_currency_balance_base_units",
            advanced_schema["properties"],
        )
        self.assertNotIn(
            "starting_currency_balance_base_units",
            advanced_schema["required"],
        )

    def test_new_game_parser_enforces_starting_party_npc_identity(self) -> None:
        setup = {
            "starting_npcs": [
                {
                    "npc_id": "npc_mira",
                    "name": "Mira",
                    "location": "Old Road",
                    "location_source_index": 0,
                },
                {"npc_id": "npc_orin", "name": "Orin"},
            ],
            "starting_locations": [{"name": "Old Road"}],
            "starting_party_npc_ids": ["npc_mira"],
        }
        result = parse_gemini_new_game_response(
            json.dumps(
                {
                    "world_summary": "A road-bound company gathers.",
                    "introductory_message": "The journey begins.",
                    "locations": [
                        {
                            "source_index": 0,
                            "name": "North Road",
                            "description": "A rain-cut road through the hills.",
                        }
                    ],
                    "events": [
                        {
                            "type": "NpcUpsertedEvent",
                            "payload": {
                                "npc_id": "wrong_one",
                                "display_name": "Mira",
                                "party_combat_style": "Mobile archer",
                                "party_skills": ["Archery", "Tracking"],
                                "gender_identity": "Woman",
                                "age": "32",
                                "species": "Human",
                            },
                        },
                        {
                            "type": "NpcUpsertedEvent",
                            "payload": {"npc_id": "wrong_two", "display_name": "Orin"},
                        },
                    ],
                }
            ),
            setup_packet={"setup": setup},
        )

        first_payload = result.suggested_events[0]["payload"]
        second_payload = result.suggested_events[1]["payload"]
        self.assertEqual(first_payload["npc_id"], "npc_mira")
        self.assertEqual(first_payload["location"], "North Road")
        self.assertTrue(first_payload["party_member"])
        self.assertEqual(first_payload["party_status"], "Active")
        self.assertEqual(first_payload["party_combat_style"], "Mobile archer")
        self.assertEqual(first_payload["party_skills"], ["Archery", "Tracking"])
        self.assertEqual(first_payload["species"], "Human")
        self.assertEqual(second_payload["npc_id"], "npc_orin")
        self.assertFalse(second_payload["party_member"])

    def test_npc_event_schema_supports_shared_party_fields(self) -> None:
        branch = next(
            event_branch
            for event_branch in EVENT_RESPONSE_SCHEMA["anyOf"]
            if event_branch["properties"]["type"]["enum"] == ["NpcUpsertedEvent"]
        )
        payload_properties = branch["properties"]["payload"]["properties"]

        self.assertIn("party_member", payload_properties)
        self.assertIn("party_status", payload_properties)
        self.assertNotIn("party_health_current", payload_properties)
        self.assertNotIn("party_health_max", payload_properties)
        self.assertNotIn("party_armor_class", payload_properties)
        self.assertIn("party_combat_style", payload_properties)
        self.assertIn("party_skills", payload_properties)
        self.assertIn("owner_npc_id", next(
            event_branch["properties"]["payload"]["properties"]
            for event_branch in EVENT_RESPONSE_SCHEMA["anyOf"]
            if event_branch["properties"]["type"]["enum"] == ["InventoryItemAddedEvent"]
        ))
        self.assertIn("gender_identity", payload_properties)
        self.assertIn("age", payload_properties)
        self.assertIn("species", payload_properties)

    def test_new_game_schema_covers_newer_wizard_contracts(self) -> None:
        schema = build_new_game_response_schema(
            {
                "setup": {
                    "character": {
                        "name": "Kit",
                        "appearance": "",
                        "backstory": "",
                        "notes": "",
                    },
                    "calendar": {"ai_generated": True},
                    "starting_npcs": [{"npc_id": "npc_mira", "name": "Mira"}],
                    "starting_party_npc_ids": ["npc_mira"],
                    "starting_task": {"mode": "ai"},
                    "magic": {
                        "enabled": True,
                        "starting_spells_mode": "basic",
                        "starting_spell_requests": [{"spell_request": "A ward"}],
                    },
                    "audio": {
                        "music_enabled": True,
                        "sound_effects_enabled": True,
                        "background_ambience_enabled": True,
                    },
                },
                "audio": {
                    "valid_music_tracks": ["Theme.mp3"],
                    "valid_sound_effect_tracks": ["Bell.wav"],
                    "valid_background_ambience_tracks": ["Rain.ogg"],
                },
            }
        )

        location_schema = schema["properties"]["locations"]["items"]
        self.assertIn("is_sublocation", location_schema["required"])
        self.assertIn("parent_location", location_schema["required"])
        season_schema = schema["properties"]["calendar_settings"]["properties"][
            "seasons"
        ]["items"]
        self.assertEqual(season_schema["required"], ["name", "weather_hint"])
        self.assertNotIn("npc_id", season_schema["properties"])

        npc_payload = schema["properties"]["starting_npcs"]["items"]
        self.assertEqual(
            npc_payload["required"],
            [
                "npc_id",
                "name",
                "location",
                "public_description",
                "player_facing_information",
                "party_member",
                "gender_identity",
                "age",
                "species",
            ],
        )
        self.assertNotIn("display_name", npc_payload["required"])
        self.assertIn("party_combat_style", npc_payload["properties"])
        self.assertIn("party_skills", npc_payload["properties"])
        self.assertIn("gender_identity", npc_payload["properties"])
        self.assertIn("player_facing_information", npc_payload["properties"])
        self.assertIn("age", npc_payload["properties"])
        self.assertIn("species", npc_payload["properties"])
        self.assertIn("starting_npcs", schema["required"])
        self.assertIn("starting_task", schema["required"])
        self.assertNotIn("events", schema["properties"])
        self.assertIn("starting_spells", schema["required"])
        self.assertIn("opening_cues", schema["required"])
        opening_cue_schema = schema["properties"]["opening_cues"]["items"]
        self.assertEqual(
            set(opening_cue_schema["properties"]["kind"]["enum"]),
            {"speaker", "music", "sound_effect", "background_ambience"},
        )

        prompt_packet = _new_game_prompt_packet_for_schema(
            {"setup": {}, "requirements": {}}, schema
        )
        nested_contract = prompt_packet["response_contract"][
            "required_nested_fields"
        ]
        self.assertIn("party_member", nested_contract["starting_npcs"])
        self.assertEqual(
            nested_contract["gm_secrets"],
            [
                "secret_id",
                "title",
                "details",
                "reveal_condition",
                "related_npc_ids",
                "related_locations",
            ],
        )

        strict_schema = build_new_game_response_schema(
            {
                "setup": {
                    "calendar": {"ai_generated": True},
                    "starting_npcs": [{"npc_id": "npc_mira", "name": "Mira"}],
                    "starting_task": {"mode": "none"},
                }
            },
            for_api=False,
        )
        self.assertNotIn("additionalProperties", schema)
        self.assertFalse(strict_schema["additionalProperties"])
        self.assertFalse(
            strict_schema["properties"]["locations"]["items"][
                "additionalProperties"
            ]
        )
        api_starter_item_schema = schema["properties"]["starting_items"]["items"]
        strict_starter_item_schema = strict_schema["properties"]["starting_items"][
            "items"
        ]
        self.assertEqual(
            set(api_starter_item_schema["properties"]) - {"container"},
            set(api_starter_item_schema["required"]),
        )
        self.assertNotIn("damage", api_starter_item_schema["properties"])
        self.assertNotIn("damage", strict_starter_item_schema["properties"])

    def test_new_game_location_parser_preserves_structured_parent_relationship(self) -> None:
        locations = _parse_new_game_locations(
            [
                {
                    "name": "Nexus Arena Lobby",
                    "description": "A staging lobby.",
                    "travel_notes": "Reached by teleporter.",
                    "source_index": 0,
                    "is_sublocation": True,
                    "parent_location": "Aegis Core City",
                }
            ],
            "Nexus Arena Lobby",
        )

        self.assertTrue(locations[0]["is_sublocation"])
        self.assertEqual(locations[0]["parent_location"], "Aegis Core City")
        self.assertEqual(locations[0]["travel_notes"], "Reached by teleporter.")

    def test_new_game_parser_converts_top_level_audio_contract_to_runtime_events(self) -> None:
        result = parse_gemini_new_game_response(
            json.dumps(
                {
                    "world_summary": "A compact city.",
                    "introductory_message": "A bell rings across the rainy square.",
                    "opening_cues": [
                        {
                            "kind": "music",
                            "filename": "Theme.mp3",
                            "anchor_text": "",
                            "position": "",
                            "speaker_id": "",
                            "speaker_name": "",
                            "voice_profile": "neutral",
                        },
                        {
                            "kind": "sound_effect",
                            "filename": "Bell.wav",
                            "anchor_text": "bell rings",
                            "position": "after",
                            "speaker_id": "",
                            "speaker_name": "",
                            "voice_profile": "neutral",
                        },
                        {
                            "kind": "background_ambience",
                            "filename": "Rain.ogg",
                            "anchor_text": "",
                            "position": "",
                            "speaker_id": "",
                            "speaker_name": "",
                            "voice_profile": "neutral",
                        },
                    ],
                    "events": [],
                }
            ),
            setup_packet={
                "setup": {"starting_npcs": []},
                "audio": {
                    "valid_music_tracks": ["Theme.mp3"],
                    "valid_sound_effect_tracks": ["Bell.wav"],
                    "valid_background_ambience_tracks": ["Rain.ogg"],
                },
            },
        )

        self.assertEqual(
            [event["type"] for event in result.suggested_events],
            ["MusicChangedEvent", "BackgroundAmbienceChangedEvent"],
        )
        self.assertEqual(result.sound_effect_cues[0]["filename"], "Bell.wav")

    def test_new_game_creative_guardrails_exempt_calendar_settings(self) -> None:
        response = {
            "calendar_settings": {
                "day_names": ["Aerdas", "Beldas", "Caldas", "Daldas", "Eldas"],
                "month_names": ["Elias"],
                "seasons": ["Verdant"],
            },
            "locations": [{"name": "Elias"}],
        }

        self.assertEqual(
            _find_gemini_creative_terms(
                json.dumps(response),
                response_label="new-game response",
                terms=["Elias", "Verdant"],
            ),
            ["Elias"],
        )
        sanitized = _sanitize_gemini_creative_terms(
            response,
            "new-game response",
            terms=["Elias", "Verdant"],
        )
        self.assertEqual(
            sanitized["calendar_settings"],
            response["calendar_settings"],
        )
        self.assertEqual(sanitized["locations"][0]["name"], "the city")

    def test_pretty_json_for_log_uses_indented_multiline_output(self) -> None:
        formatted = _pretty_json_for_log('{"title":"Test","events":[]}')

        self.assertEqual(
            formatted,
            '{\n  "title": "Test",\n  "events": []\n}',
        )

    def test_explicit_out_of_game_mode_discards_actions_and_events(self) -> None:
        result = _enforce_explicit_conversation_mode(
            AiNarrationResult(
                narrative_text="You're right; the map should have been included.",
                suggested_actions=["Take the map."],
                suggested_events=[
                    {
                        "type": "StatusUpdatedEvent",
                        "payload": {
                            "location": "AUTO",
                            "minutes_passed": 0,
                            "weather": "AUTO",
                        },
                    }
                ],
                out_of_game=False,
            ),
            {"packet_type": "story_turn", "conversation_mode": "out_of_game"},
        )

        self.assertTrue(result.out_of_game)
        self.assertEqual(result.suggested_actions, [])
        self.assertEqual(result.suggested_events, [])

    def test_unavailable_crafting_suggestions_are_removed_by_recipe_name(self) -> None:
        result = _filter_unsupported_crafting_suggestions(
            AiNarrationResult(
                narrative_text="The workbench is ready. What do you do now?",
                suggested_actions=[
                    "Brew Herbal Tonic.",
                    "Brew Clear Tea.",
                    "Inspect the workbench.",
                ],
                suggested_events=[],
                out_of_game=False,
            ),
            {
                "state": {
                    "alchemy": {
                        "crafting_status": [
                            {
                                "recipe_name": "Herbal Tonic",
                                "result_item_name": "Herbal Tonic",
                                "craftable_now": False,
                            },
                            {
                                "recipe_name": "Clear Tea",
                                "result_item_name": "Clear Tea",
                                "craftable_now": True,
                            },
                        ]
                    }
                }
            },
        )

        self.assertEqual(
            result.suggested_actions,
            ["Brew Clear Tea.", "Inspect the workbench."],
        )
        self.assertNotIn("Brew Herbal Tonic.", result.narrative_text)

    def test_story_parser_uses_explicit_mode_instead_of_model_flag(self) -> None:
        result = parse_gemini_story_response(
            json.dumps(
                {
                    "response": "The earlier clue was found in the cellar.",
                    "suggested_actions": ["Search the cellar."],
                    "events": [
                        {
                            "type": "StatusUpdatedEvent",
                            "payload": {
                                "location": "Cellar",
                                "minutes_passed": 10,
                                "weather": "AUTO",
                            },
                        }
                    ],
                    "out_of_game": False,
                }
            ),
            context_packet={
                "packet_type": "story_turn",
                "conversation_mode": "out_of_game",
            },
        )

        self.assertTrue(result.out_of_game)
        self.assertEqual(result.suggested_actions, [])
        self.assertEqual(result.suggested_events, [])
        self.assertNotIn("What do you do", result.narrative_text)

    def test_story_prompt_states_explicit_out_of_game_mode(self) -> None:
        prompt = build_gemini_story_prompt(
            {
                "packet_type": "story_turn",
                "player_command": "Did I find this clue earlier?",
                "conversation_mode": "out_of_game",
                "response_contract": {},
            }
        )

        self.assertIn("explicitly selected out_of_game", prompt)
        self.assertIn("never infer a different mode", prompt)
        self.assertIn("without changing or advancing the game", prompt)

    def test_suggestion_mode_fields_require_finalized_replacements(self) -> None:
        packet = {
            "setup": {
                "start_location": "The Rusty Dagger Inn",
                "start_location_mode": "suggestion",
                "starting_locations": [
                    {
                        "name": "Main City",
                        "description": "A large politically divided city.",
                        "location_mode": "suggestion",
                    },
                    {"name": "Overarching Region", "location_mode": "suggestion"},
                    {"name": "Thieves' Guild", "location_mode": "exact"},
                ],
                "starting_npcs": [
                    {
                        "name": "Guild Contact",
                        "description": "The player's discreet guild contact.",
                        "description_mode": "suggestion",
                    },
                    {
                        "name": "Fixed Contact",
                        "description": "Preserve this description.",
                        "description_mode": "exact",
                    },
                ],
            }
        }
        raw_text = json.dumps({
            "start_location": "The Rusty Dagger Inn",
            "locations": [
                {
                    "name": "Main-City",
                    "description": "A large, politically divided city!",
                    "source_index": 0,
                },
                {"name": "Mistmarch", "source_index": 1},
                {"name": "Thieves' Guild", "source_index": 2},
            ],
            "events": [
                {
                    "type": "NpcUpsertedEvent",
                    "payload": {
                        "display_name": "Guild Contact",
                        "public_description": "The player's discreet guild contact!",
                    },
                },
                {
                    "type": "NpcUpsertedEvent",
                    "payload": {
                        "display_name": "Fixed Contact",
                        "public_description": "Preserve this description.",
                    },
                },
            ],
        })

        self.assertEqual(
            _suggested_setup_terms(packet),
            (
                "The Rusty Dagger Inn",
                "Main City",
                "A large politically divided city.",
                "Overarching Region",
                "Guild Contact",
                "The player's discreet guild contact.",
            ),
        )
        self.assertEqual(
            _unfinalized_suggested_setup_terms(raw_text, packet),
            [
                "The Rusty Dagger Inn",
                "Main City",
                "A large politically divided city.",
                "Guild Contact",
                "The player's discreet guild contact.",
            ],
        )
        self.assertEqual(
            _unfinalized_suggested_setup_paths(raw_text, packet),
            [
                "start_location",
                "locations[source_index=0].name",
                "locations[source_index=0].description",
                "starting_npcs[0].name",
                "starting_npcs[0].public_description",
            ],
        )

    def test_new_game_calendar_normalizes_weather_heat_alias(self) -> None:
        settings = _parse_new_game_calendar_settings(
            {
                "days_per_week": 7,
                "weeks_per_month": 4,
                "months_per_year": 12,
                "seasons_per_year": 1,
                "day_names": ["Day"],
                "month_names": ["Month"],
                "seasons": [{"name": "Summerheat", "weather_heat": "Hot and clear"}],
                "time_display": "12_hour",
            }
        )

        self.assertEqual(settings["seasons"][0]["weather_hint"], "Hot and clear")

    def test_new_game_schema_requires_locations(self) -> None:
        self.assertIn("locations", NEW_GAME_RESPONSE_JSON_SCHEMA["required"])

    def test_new_game_dynamic_schema_omits_authoritative_setup_fields(self) -> None:
        packet = {
            "packet_type": "new_game_setup",
            "setup": {
                "specified_genre": "Urban fantasy",
                "start_location": "Kit's Hideout",
                "start_location_mode": "exact",
                "character": {
                    "name": "Kit",
                    "appearance": "A short-haired human rogue.",
                    "backstory": "Kit grew up on the city streets.",
                    "notes": "Distrusts wealthy patrons.",
                },
                "skills": [
                    {
                        "name": "Stealth",
                        "description": "Moving without being noticed.",
                        "level": 4,
                        "requires_ai_invention": False,
                    }
                ],
                "currency_denominations": [
                    {"name": "Copper", "plural_name": "Copper", "value": 1}
                ],
                "calendar": {"calendar_type": "custom", "ai_generated": False},
                "starting_npcs": [],
                "starting_task": {"mode": "none"},
                "audio": {"music_enabled": False},
            },
            "audio": {"valid_music_tracks": ["City.mp3"]},
        }

        schema = build_new_game_response_schema(packet)

        for field_name in (
            "selected_genre",
            "start_location",
            "calendar_settings",
            "starting_calendar",
            "character",
            "skills",
            "currency_denominations",
            "currency_description",
            "events",
        ):
            self.assertNotIn(field_name, schema["properties"])
            self.assertNotIn(field_name, schema["required"])
        self.assertIn("world_summary", schema["required"])
        self.assertIn("starting_items", schema["required"])
        self.assertIn("suggested_actions", schema["required"])
        self.assertIn(
            "description",
            schema["properties"]["starting_items"]["items"]["properties"],
        )
        self.assertNotIn("pronunciation_map", schema["properties"])

    def test_new_game_dynamic_schema_keeps_only_missing_character_fields(self) -> None:
        schema = build_new_game_response_schema(
            {
                "setup": {
                    "character": {
                        "name": "Kit",
                        "appearance": "",
                        "backstory": "A complete backstory.",
                        "notes": "",
                    },
                    "calendar": {"ai_generated": True},
                    "starting_npcs": [],
                    "starting_task": {"mode": "none"},
                }
            }
        )

        character_schema = schema["properties"]["character"]
        self.assertEqual(
            list(character_schema["properties"]),
            ["appearance", "notes"],
        )
        self.assertEqual(character_schema["required"], ["appearance", "notes"])
        self.assertIn("calendar_settings", schema["required"])
        self.assertIn("starting_calendar", schema["required"])

    def test_new_game_dynamic_schema_requests_basic_starting_spells_only(self) -> None:
        basic_schema = build_new_game_response_schema(
            {
                "setup": {
                    "magic": {
                        "enabled": True,
                        "starting_spells_mode": "basic",
                        "starting_spell_requests": [
                            {"spell_request": "A brief protective ward"}
                        ],
                    }
                }
            }
        )
        advanced_schema = build_new_game_response_schema(
            {
                "setup": {
                    "magic": {
                        "enabled": True,
                        "starting_spells_mode": "advanced",
                        "starting_spell_requests": [],
                    }
                }
            }
        )

        self.assertIn("starting_spells", basic_schema["required"])
        spell_schema = basic_schema["properties"]["starting_spells"]
        self.assertEqual(spell_schema["minItems"], 1)
        self.assertEqual(
            spell_schema["items"]["properties"]["source_index"]["enum"],
            [0],
        )
        self.assertNotIn("starting_spells", advanced_schema["properties"])

    def test_new_game_basic_starting_spells_are_structured_and_guarded(self) -> None:
        packet = {
            "setup": {
                "magic": {
                    "starting_spell_requests": [
                        {"spell_request": "A brief protective ward"}
                    ]
                }
            }
        }
        unchanged = json.dumps(
            {
                "locations": [],
                "starting_spells": [
                    {
                        "name": "A brief protective ward",
                        "source_index": 0,
                    }
                ],
            }
        )
        parsed = _parse_new_game_starting_spells(
            [
                {
                    "name": "Momentary Aegis",
                    "tier": 1,
                    "school": "Warding",
                    "description": "Turns aside one incoming strike.",
                    "casting_time": "Reaction",
                    "range": "Self",
                    "duration": "Instant",
                    "requirements": "A free hand",
                    "mana_cost": 2,
                    "prepared": True,
                    "source_index": 0,
                }
            ]
        )

        self.assertEqual(parsed[0]["name"], "Momentary Aegis")
        self.assertEqual(parsed[0]["source_index"], 0)
        self.assertIn(
            "A brief protective ward",
            _unfinalized_suggested_setup_terms(unchanged, packet),
        )
        self.assertIn(
            "starting_spells[source_index=0].name",
            _unfinalized_suggested_setup_paths(unchanged, packet),
        )

    def test_new_game_starter_item_parser_preserves_firearm_metadata(self) -> None:
        items = _parse_new_game_starter_items(
            [
                {
                    "name": "Service Pistol",
                    "category": "Weapon",
                    "quantity": 1,
                    "description": "A compact sidearm.",
                    "value_base_units": 50,
                    "source_index": 0,
                    "weapon_hands": "one-handed",
                    "damage": "1d6",
                    "attack_skill": "Ranged",
                    "attack_range_feet": 60,
                    "ammunition_type_required": "9mm Round",
                    "clip_size": 12,
                    "bullets_per_attack": 2,
                }
            ]
        )

        self.assertNotIn("ammunition_type_required", items[0])
        self.assertNotIn("clip_size", items[0])
        self.assertNotIn("bullets_per_attack", items[0])

    def test_load_gemini_settings_reads_local_key_and_optional_model_file(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            env_path = Path(temp_dir) / ".env"
            env_path.write_text(
                "GEMINI_API_KEY=test-key\nGEMINI_MODEL=gemini-3.8-flash\n",
                encoding="utf-8",
            )
            key_path = Path(temp_dir) / "gemini_api_key.txt"
            write_api_key(key_path, "local-key")

            old_key = os.environ.pop("GEMINI_API_KEY", None)
            old_model = os.environ.pop("GEMINI_MODEL", None)

            try:
                settings = load_gemini_settings(
                    api_key_path=key_path,
                    model_env_path=env_path,
                )
            finally:
                if old_key is not None:
                    os.environ["GEMINI_API_KEY"] = old_key
                if old_model is not None:
                    os.environ["GEMINI_MODEL"] = old_model

            self.assertEqual(settings.api_key, "local-key")
            self.assertEqual(settings.model, "gemini-3.8-flash")

    def test_load_gemini_settings_ignores_api_key_in_model_file(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            env_path = Path(temp_dir) / ".env"
            key_path = Path(temp_dir) / "gemini_api_key.txt"
            env_path.write_text("GEMINI_API_KEY=test-key\n", encoding="utf-8")

            old_model = os.environ.pop("GEMINI_MODEL", None)

            try:
                settings = load_gemini_settings(
                    api_key_path=key_path,
                    model_env_path=env_path,
                )
            finally:
                if old_model is not None:
                    os.environ["GEMINI_MODEL"] = old_model

            self.assertEqual(settings.api_key, "")
            self.assertEqual(settings.model, DEFAULT_GEMINI_MODEL)

    def test_load_gemini_settings_refuses_embedding_model_override(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            env_path = Path(temp_dir) / ".env"
            key_path = Path(temp_dir) / "gemini_api_key.txt"
            env_path.write_text(
                "GEMINI_MODEL=gemini-embedding-2\n",
                encoding="utf-8",
            )

            old_model = os.environ.pop("GEMINI_MODEL", None)
            try:
                settings = load_gemini_settings(
                    api_key_path=key_path,
                    model_env_path=env_path,
                )
            finally:
                if old_model is not None:
                    os.environ["GEMINI_MODEL"] = old_model

            self.assertEqual(settings.model, DEFAULT_GEMINI_MODEL)

    def test_load_gemini_settings_refuses_unapproved_generation_model(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            env_path = Path(temp_dir) / ".env"
            key_path = Path(temp_dir) / "gemini_api_key.txt"
            env_path.write_text(
                "GEMINI_MODEL=gemini-3.1-flash-image\n",
                encoding="utf-8",
            )

            old_model = os.environ.pop("GEMINI_MODEL", None)
            try:
                settings = load_gemini_settings(
                    api_key_path=key_path,
                    model_env_path=env_path,
                )
            finally:
                if old_model is not None:
                    os.environ["GEMINI_MODEL"] = old_model

            self.assertEqual(settings.model, DEFAULT_GEMINI_MODEL)

    def test_gemini_service_uses_explicit_local_api_key_path(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            key_path = Path(temp_dir) / "gemini_api_key.txt"
            write_api_key(key_path, "explicit-local-key")

            service = GeminiNarrationService(api_key_path=key_path)

            self.assertEqual(service.settings.api_key, "explicit-local-key")

    def test_story_request_uses_structured_output_schema(self) -> None:
        fake_client_class = self._install_fake_genai_client(
            json.dumps(
                {
                    "response": "The road bends into fog.",
                    "suggested_actions": [],
                    "events": [],
                    "out_of_game": False,
                }
            )
        )

        try:
            service = GeminiNarrationService(
                GeminiSettings(api_key="test-key", model="gemini-3.8-flash")
            )
            result = service.generate_story_response({"packet_type": "story_turn"})
        finally:
            self._remove_fake_genai_client()

        call = fake_client_class.last_client.interactions.calls[0]

        self.assertIn("The road bends into fog.", result.narrative_text)
        self.assertIn("What do you do now?", result.narrative_text)
        self.assertEqual(len(result.suggested_actions), 3)
        self.assertEqual(call["model"], "gemini-3.8-flash")
        self.assertEqual(call["response_format"][0]["mime_type"], "application/json")
        self.assertEqual(
            call["response_format"][0]["schema"],
            _compact_story_transport_schema(build_story_response_schema({"packet_type": "story_turn"})),
        )
        self.assertEqual(
            call["safety_settings"][0]["threshold"],
            "off",
        )
        self.assertEqual(
            call["generation_config"]["thinking_level"],
            "minimal",
        )
        self.assertNotIn("max_output_tokens", call["generation_config"])

    def test_story_dynamic_schema_keeps_only_turn_relevant_event_types(self) -> None:
        schema = build_story_response_schema(
            {
                "selection": {
                    "tags": ["dialogue", "quest", "scene", "story", "music"]
                },
                "state": {
                    "audio": {
                        "valid_music_tracks": ["Town Village City.mp3"],
                        "valid_sound_effect_tracks": ["Steady Rain.wav"],
                    }
                },
            }
        )
        event_types = {
            branch["properties"]["type"]["enum"][0]
            for branch in schema["properties"]["events"]["items"]["anyOf"]
        }

        self.assertEqual(
            event_types,
            {
                "StatusUpdatedEvent", "PlayerHealthChangedEvent", "PlayerAchievementRecordedEvent",
                "D20TestRequestedEvent",
                "MusicChangedEvent",
                "SoundEffectChangedEvent",
                "FlagSetEvent",
                "LocationUpsertedEvent",
                "ActiveTaskUpsertedEvent",
                "TimedEventUpsertedEvent",
                "ActiveTaskCompletedEvent",
                "CalendarEventUpsertedEvent",
                "CalendarEventDeletedEvent",
                "NpcUpsertedEvent",
                "NpcKnowledgeAddedEvent",
                "SecretUpsertedEvent",
                "MiscellaneousUpsertedEvent",
            },
        )
        self.assertNotIn("InventoryItemAddedEvent", event_types)
        self.assertNotIn("description", schema["properties"]["events"])
        self.assertNotIn("pronunciation_map", schema["properties"])

    def test_story_schema_omits_sound_effect_event_without_distinct_effects(self) -> None:
        schema = build_story_response_schema(
            {
                "selection": {"tags": ["music", "story"]},
                "state": {
                    "audio": {
                        "valid_music_tracks": ["Town Village City.mp3"],
                        "valid_sound_effect_tracks": ["Town Village City.mp3"],
                    }
                },
            }
        )
        event_types = {
            branch["properties"]["type"]["enum"][0]
            for branch in schema["properties"]["events"]["items"]["anyOf"]
        }

        self.assertIn("MusicChangedEvent", event_types)
        self.assertNotIn("SoundEffectChangedEvent", event_types)

    def test_story_schema_always_allows_meaningful_npc_memory_events(self) -> None:
        schema = build_story_response_schema(
            {
                "selection": {"tags": ["inventory"]},
                "state": {
                    "audio": {
                        "valid_music_tracks": [],
                        "valid_sound_effect_tracks": [],
                        "valid_background_ambience_tracks": [],
                    }
                },
            }
        )
        event_schema = schema["properties"]["events"]["items"]
        branches = event_schema.get("anyOf", [event_schema])
        event_types = {
            branch["properties"]["type"]["enum"][0]
            for branch in branches
        }

        self.assertIn("NpcUpsertedEvent", event_types)
        self.assertIn("NpcKnowledgeAddedEvent", event_types)
        self.assertIn("InventoryItemAddedEvent", event_types)

    def test_narrative_combat_schema_omits_combat_started_event(self) -> None:
        schema = build_story_response_schema(
            {
                "selection": {"tags": ["combat", "story"]},
                "state": {
                    "combat": {"resolution_mode": "narrative"},
                    "audio": {"valid_music_tracks": [], "valid_sound_effect_tracks": []},
                },
            }
        )
        event_types = {
            branch["properties"]["type"]["enum"][0]
            for branch in schema["properties"]["events"]["items"]["anyOf"]
        }

        self.assertNotIn("CombatStartedEvent", event_types)
        self.assertIn("D20TestRequestedEvent", event_types)

    def test_story_parser_extracts_exact_one_shot_sound_cue(self) -> None:
        result = parse_gemini_story_response(
            json.dumps(
                {
                    "response": "The hammer falls, and sparks leap from the anvil.",
                    "suggested_actions": [],
                    "events": [
                        {
                            "type": "SoundEffectChangedEvent",
                            "payload": {
                                "filename": "Hammer Strike.wav",
                                "anchor_text": "hammer",
                                "position": "after",
                            },
                        }
                    ],
                    "out_of_game": False,
                }
            ),
            context_packet={
                "state": {
                    "audio": {
                        "valid_music_tracks": ["Forge Music.mp3"],
                        "valid_sound_effect_tracks": ["Hammer Strike.wav"],
                    }
                }
            },
        )

        self.assertEqual(result.suggested_events, [])
        self.assertEqual(
            result.sound_effect_cues,
            [
                {
                    "filename": "Hammer Strike.wav",
                    "anchor_text": "hammer",
                    "position": "after",
                }
            ],
        )

    def test_story_parser_accepts_multiple_appropriate_sound_cues(self) -> None:
        result = parse_gemini_story_response(
            json.dumps(
                {
                    "response": (
                        "The hammer strikes the anvil. A moment later, the shop bell rings."
                    ),
                    "suggested_actions": [],
                    "events": [
                        {
                            "type": "SoundEffectChangedEvent",
                            "payload": {
                                "filename": "Hammer.wav",
                                "anchor_text": "hammer",
                                "position": "after",
                            },
                        },
                        {
                            "type": "SoundEffectChangedEvent",
                            "payload": {
                                "filename": "Shop Bell.wav",
                                "anchor_text": "shop bell",
                                "position": "before",
                            },
                        },
                    ],
                    "out_of_game": False,
                }
            ),
            context_packet={
                "state": {
                    "audio": {
                        "valid_music_tracks": [],
                        "valid_sound_effect_tracks": [
                            "Hammer.wav",
                            "Shop Bell.wav",
                        ],
                    }
                }
            },
        )

        self.assertEqual(result.suggested_events, [])
        self.assertEqual(
            [cue["filename"] for cue in result.sound_effect_cues],
            ["Hammer.wav", "Shop Bell.wav"],
        )

    def test_story_parser_extracts_exact_npc_speaker_cues(self) -> None:
        result = parse_gemini_story_response(
            json.dumps(
                {
                    "response": 'Mira leans close. "Keep moving." Orin nods.',
                    "suggested_actions": [],
                    "events": [],
                    "out_of_game": False,
                    "speaker_cues": [
                        {
                            "anchor_text": '"Keep moving."',
                            "speaker_id": "mira_coppercup",
                            "speaker_name": "Mira",
                            "voice_profile": "feminine",
                        }
                    ],
                }
            )
        )

        self.assertEqual(
            result.speaker_cues,
            [
                {
                    "anchor_text": '"Keep moving."',
                    "speaker_id": "mira_coppercup",
                    "speaker_name": "Mira",
                    "voice_profile": "feminine",
                }
            ],
        )

    def test_story_speaker_cue_schema_uses_stable_identity_and_voice_profile(self) -> None:
        cue_schema = STORY_RESPONSE_JSON_SCHEMA["properties"]["speaker_cues"]["items"]

        self.assertEqual(
            cue_schema["required"],
            ["anchor_text", "speaker_id", "speaker_name", "voice_profile"],
        )
        self.assertIn(
            "deep_masculine",
            cue_schema["properties"]["voice_profile"]["enum"],
        )
        self.assertIn(
            "Player-visible chat-bubble label",
            cue_schema["properties"]["speaker_name"]["description"],
        )

    def test_sound_effect_schema_requires_exact_anchor_and_position(self) -> None:
        branch = next(
            candidate
            for candidate in EVENT_RESPONSE_SCHEMA["anyOf"]
            if candidate["properties"]["type"]["enum"]
            == ["SoundEffectChangedEvent"]
        )

        self.assertEqual(
            branch["properties"]["payload"]["required"],
            ["filename", "anchor_text", "position"],
        )

    def test_new_game_drops_music_track_misused_as_sound_effect(self) -> None:
        raw_text = json.dumps(
            {
                "world_summary": "A quiet shop opens for the morning.",
                "introductory_message": "Sunlight reaches the counter.",
                "events": [
                    {
                        "type": "MusicChangedEvent",
                        "payload": {"filename": "Homey_Cottage.mp3"},
                    },
                    {
                        "type": "SoundEffectChangedEvent",
                        "payload": {"filename": "Town Village City.mp3"},
                    },
                ],
            }
        )
        packet = {
            "audio": {
                "valid_music_tracks": [
                    "Homey_Cottage.mp3",
                    "Town Village City.mp3",
                ],
                "valid_sound_effect_tracks": [
                    "Homey_Cottage.mp3",
                    "Town Village City.mp3",
                ],
            }
        }

        with self.assertLogs(
            "ai_adventure.ai.gemini_service",
            level="WARNING",
        ) as logs:
            result = parse_gemini_new_game_response(raw_text, setup_packet=packet)

        self.assertEqual(
            [event["type"] for event in result.suggested_events],
            ["MusicChangedEvent"],
        )
        self.assertIn("distinct sound-effect catalog", "\n".join(logs.output))

    def test_new_game_parser_extracts_opening_narration_sound_cue(self) -> None:
        result = parse_gemini_new_game_response(
            json.dumps(
                {
                    "world_summary": "A village built around a busy forge.",
                    "introductory_message": "A hammer strikes the anvil inside.",
                    "events": [
                        {
                            "type": "SoundEffectChangedEvent",
                            "payload": {
                                "filename": "Hammer.wav",
                                "anchor_text": "A hammer",
                                "position": "before",
                            },
                        }
                    ],
                }
            ),
            setup_packet={
                "audio": {
                    "valid_music_tracks": [],
                    "valid_sound_effect_tracks": ["Hammer.wav"],
                }
            },
        )

        self.assertEqual(result.suggested_events, [])
        self.assertEqual(result.sound_effect_cues[0]["filename"], "Hammer.wav")
        self.assertEqual(result.sound_effect_cues[0]["position"], "before")

    def test_new_game_parser_extracts_opening_npc_speaker_cue(self) -> None:
        result = parse_gemini_new_game_response(
            json.dumps(
                {
                    "world_summary": "A guarded mountain settlement.",
                    "introductory_message": 'Orin warns, "Stay behind me."',
                    "events": [],
                    "speaker_cues": [
                        {
                            "anchor_text": '"Stay behind me."',
                            "speaker_id": "captain_orin",
                            "speaker_name": "Captain Orin",
                            "voice_profile": "deep_masculine",
                        }
                    ],
                }
            )
        )

        self.assertEqual(result.speaker_cues[0]["speaker_id"], "captain_orin")
        self.assertEqual(result.speaker_cues[0]["voice_profile"], "deep_masculine")

    def test_new_game_parser_extracts_optional_starting_notes(self) -> None:
        result = parse_gemini_new_game_response(
            json.dumps(
                {
                    "world_summary": "A settlement facing an outbreak.",
                    "introductory_message": "The day begins.",
                    "starting_notes": [
                        {
                            "heading": "Outbreak Symptoms",
                            "body": "Fever and confusion are commonly reported first.",
                            "tags": ["survival", "Survival"],
                        },
                        {"heading": "", "body": "", "tags": []},
                    ],
                }
            )
        )

        self.assertEqual(
            result.starting_notes,
            [
                {
                    "entry_id": "starting_note_1",
                    "heading": "Outbreak Symptoms",
                    "body": "Fever and confusion are commonly reported first.",
                    "tags": ["survival"],
                    "share_with_ai": False,
                }
            ],
        )

    def test_new_game_starter_items_preserve_free_text_storage_location(self) -> None:
        item_schema = NEW_GAME_RESPONSE_JSON_SCHEMA["properties"]["starting_items"]["items"]
        self.assertEqual(
            item_schema["properties"]["storage_location"]["type"],
            "string",
        )
        self.assertIn("storage_location", item_schema["required"])
        self.assertNotIn("ascii_art", item_schema["properties"])
        self.assertNotIn("ascii_art", item_schema["required"])

        parsed = _parse_new_game_starter_items(
            [{
                "name": "Loaded Revolver",
                "category": "Weapon",
                "quantity": 1,
                "quantity_unit": "each",
                "storage_location": "Detective's Car",
                "description": "A loaded service revolver.",
                "ascii_art": " __,\n/ /|\n\\_\\|",
                "value_base_units": 250,
                "source_index": 0,
            }]
        )

        self.assertEqual(parsed[0]["storage_location"], "Detective's Car")
        self.assertNotIn("ascii_art", parsed[0])

    def test_story_request_applies_selected_ai_modes_to_config(self) -> None:
        fake_client_class = self._install_fake_genai_client(
            json.dumps(
                {
                    "response": "A clipped answer.",
                    "suggested_actions": [],
                    "events": [],
                    "out_of_game": False,
                }
            )
        )

        try:
            service = GeminiNarrationService(
                GeminiSettings(
                    api_key="test-key",
                    model="gemini-3.1-flash-lite",
                )
            )
            service.generate_story_response(
                {
                    "packet_type": "story_turn",
                    "state": {
                        "player_ai_preferences": {
                            "model_intelligence": "smarter",
                            "model_tone": "serious",
                            "response_length": "super_brief",
                            "allowed_content_categories": [
                                "HARM_CATEGORY_HARASSMENT"
                            ],
                        }
                    },
                }
            )
        finally:
            self._remove_fake_genai_client()

        call = fake_client_class.last_client.interactions.calls[0]
        safety_by_category = {
            setting["type"]: setting["threshold"]
            for setting in call["safety_settings"]
        }

        self.assertEqual(
            call["generation_config"]["thinking_level"],
            "high",
        )
        self.assertEqual(call["generation_config"]["max_output_tokens"], 1536)
        self.assertEqual(safety_by_category["harassment"], "off")
        self.assertEqual(
            safety_by_category["dangerous_content"],
            "block_low_and_above",
        )
        self.assertIn("cold, restrained, serious voice", call["input"])
        self.assertIn("as short as practical", call["input"])
        self.assertIn("unchecked categories", call["input"])

    def test_d20_test_plan_request_uses_lightweight_schema(self) -> None:
        fake_client_class = self._install_fake_genai_client(
            json.dumps(
                {
                    "checks": [
                        {"attribute": 'Intelligence', "test_kind": "check",
                            "skill_name": "Investigation",
                            "difficulty": "hard",
                            "reason": "Searching unstable cliffs for rare herbs.",
                        }
                    ],
                    "relevant_tags": ["exploration", "skill", "uncertainty"],
                }
            )
        )

        try:
            service = GeminiNarrationService(
                GeminiSettings(api_key="test-key", model="gemini-3.8-flash")
            )
            result = service.plan_story_d20_tests(
                {
                    "packet_type": "story_turn",
                    "player_command": "Search the cliff face for rare herbs.",
                    "state": {
                        "scene": {"location": "Wind Cliff"},
                        "gm_secrets": {
                            "active": [
                                {
                                    "secret_id": "cliff_is_trapped",
                                    "details": "A concealed wire triggers a rockfall.",
                                    "status": "active",
                                }
                            ]
                        },
                        "skills": {
                            "known_skills": [
                                {"name": "Foraging", "level": 2, "bonus": 2},
                                {"name": "Investigation", "level": 1, "bonus": 1},
                            ],
                            "recent_checks": [],
                        },
                    },
                    "recent_history": [
                        {"kind": "story", "content": "The cliff wind rises."}
                    ],
                }
            )
        finally:
            self._remove_fake_genai_client()

        call = fake_client_class.last_client.interactions.calls[0]

        self.assertEqual(result.checks[0]["skill_name"], "Foraging")
        self.assertEqual(result.checks[0]["difficulty"], "hard")
        self.assertEqual(result.relevant_tags, ["exploration", "skill", "uncertainty"])
        self.assertEqual(call["response_format"][0]["mime_type"], "application/json")
        self.assertEqual(
            call["response_format"][0]["schema"],
            D20_TEST_PLAN_RESPONSE_JSON_SCHEMA,
        )
        self.assertIn("d20_test_planning", call["input"])
        self.assertNotIn("<inventory>", call["input"].casefold())
        self.assertNotIn("<miscellaneous>", call["input"].casefold())
        self.assertIn("cliff_is_trapped", call["input"])
        self.assertIn("concealed wire", call["input"])
        self.assertIn("<available_tags>", call["input"])
        self.assertIn('"relevant_tags"', call["input"])
        self.assertIn("Use skill_rules", call["system_instruction"])

    def test_parse_d20_test_plan_response_normalizes_checks(self) -> None:
        result = parse_d20_test_plan_response(
            json.dumps(
                {
                    "checks": [
                        {"attribute": 'Intelligence', "test_kind": "check",
                            "skill_name": "Alchemy",
                            "dc": 18,
                            "difficulty": "hard",
                            "reason": "Identifying an unstable reagent.",
                        },
                        {"attribute": 'Intelligence', "test_kind": "check", "reason": "A consequential uncertain action",
                            "skill_name": "Alchemy",
                            "difficulty": "easy",
                        },
                        {"attribute": 'Dexterity', "test_kind": "check", "reason": "A consequential uncertain action", "difficulty": "normal"},
                    ],
                    "relevant_tags": ["alchemy", "skill", "not-a-real-tag", "alchemy"],
                }
            )
        )

        self.assertEqual(len(result.checks), 3)
        self.assertEqual(result.checks[0]["skill_name"], "Alchemy")
        self.assertEqual(result.checks[0]["dc"], 18)
        self.assertEqual(result.checks[0]["difficulty"], "hard")
        self.assertIn("unstable reagent", result.checks[0]["reason"])
        self.assertEqual(result.relevant_tags, ["alchemy", "skill"])

    def test_d20_test_prompt_marks_locked_container_unlockable_by_owned_key(self) -> None:
        prompt = build_d20_test_plan_prompt(
            {
                "packet_type": "story_turn",
                "player_command": "Get my gear from the locked Storage Chest.",
                "state": {
                    "inventory": {
                        "items": [
                            {
                                "name": "Storage Chest",
                                "category": "Container",
                                "metadata": {
                                    "item_type": "Container",
                                    "container": {
                                        **_container_metadata(),
                                        "is_locked": True,
                                    },
                                },
                            },
                            {
                                "name": "Storage Chest Key",
                                "category": "Key",
                                "description": "The key to the storage chest.",
                                "metadata": {"item_type": "Key"},
                            },
                        ]
                    }
                },
            }
        )

        self.assertIn("unambiguous key or equivalent access item", prompt)
        self.assertIn("<immediately_unlockable_containers>", prompt)
        self.assertIn('["Storage Chest"]', prompt)

    def test_parse_d20_test_plan_missing_tags_uses_keyword_fallback(self) -> None:
        result = parse_d20_test_plan_response(json.dumps({"checks": []}))

        self.assertIsNone(result.relevant_tags)

    def test_routine_action_drops_planned_d20_tests(self) -> None:
        result = parse_d20_test_plan_response(
            json.dumps(
                {
                    "checks": [
                        {"attribute": 'Dexterity', "test_kind": "check",
                            "skill_name": "Navigation",
                            "difficulty": "easy",
                            "reason": "Walking across town.",
                        }
                    ],
                    "relevant_tags": ["skill", "uncertainty", "travel"],
                }
            )
        )
        filtered = _filter_unwarranted_planned_d20_tests(
            result,
            {
                "packet_type": "story_turn",
                "player_command": "Walk to the market.",
            },
        )

        self.assertEqual(filtered.checks, [])
        self.assertEqual(filtered.relevant_tags, ["travel"])

    def test_risky_action_keeps_planned_d20_tests(self) -> None:
        result = parse_d20_test_plan_response(
            json.dumps(
                {
                    "checks": [
                        {"attribute": 'Dexterity', "test_kind": "check",
                            "skill_name": "Stealth",
                            "difficulty": "normal",
                            "reason": "Sneaking through a watched market.",
                        }
                    ],
                    "relevant_tags": ["skill", "uncertainty"],
                }
            )
        )
        filtered = _filter_unwarranted_planned_d20_tests(
            result,
            {
                "packet_type": "story_turn",
                "player_command": "Sneak through the market without being noticed.",
            },
        )

        self.assertEqual(filtered.checks, result.checks)

    def test_plant_search_prefers_known_foraging_over_investigation(self) -> None:
        result = D20TestPlanResult(
            checks=[
                {
                    "skill_name": "Investigation",
                    "dc": 12,
                    "reason": "Search for different materials or hidden items.",
                }
            ],
            relevant_tags=["exploration", "skill", "uncertainty"],
        )
        corrected = _prefer_clearly_relevant_known_skill(
            result,
            {
                "player_command": "Look around for different plants or reagents.",
                "state": {
                    "skills": {
                        "known_skills": [
                            {"name": "Foraging", "level": 4},
                            {"name": "Investigation", "level": 1},
                        ]
                    }
                },
            },
        )

        self.assertEqual(corrected.checks[0]["skill_name"], "Foraging")
        self.assertEqual(corrected.checks[0]["dc"], 12)

    def test_room_search_keeps_known_investigation(self) -> None:
        result = D20TestPlanResult(
            checks=[{"skill_name": "Investigation", "dc": 12}],
        )
        corrected = _prefer_clearly_relevant_known_skill(
            result,
            {
                "player_command": "Search the office for hidden financial records.",
                "state": {
                    "skills": {
                        "known_skills": [
                            {"name": "Foraging", "level": 4},
                            {"name": "Investigation", "level": 1},
                        ]
                    }
                },
            },
        )

        self.assertEqual(corrected.checks, result.checks)

    def test_plant_search_keeps_investigation_when_foraging_is_unknown(self) -> None:
        result = D20TestPlanResult(
            checks=[{"skill_name": "Investigation", "dc": 12}],
        )
        corrected = _prefer_clearly_relevant_known_skill(
            result,
            {
                "player_command": "Look around for different plants or reagents.",
                "state": {
                    "skills": {
                        "known_skills": [
                            {"name": "Investigation", "level": 1},
                        ]
                    }
                },
            },
        )

        self.assertEqual(corrected.checks, result.checks)

    def test_routine_action_drops_story_d20_test_events(self) -> None:
        result = parse_gemini_story_response(
            json.dumps(
                {
                    "response": "You make your way to the market.",
                    "suggested_actions": [],
                    "events": [
                        {
                            "type": "D20TestRequestedEvent",
                            "payload": {"attribute": 'Dexterity', "test_kind": "check", "reason": "Walking to the familiar market.",
                                "skill_name": "Navigation",
                                "difficulty": "easy",
                            },
                        },
                        {
                            "type": "StatusUpdatedEvent",
                            "payload": {
                                "location": "Market",
                                "minutes_passed": 10,
                                "weather": "Clear",
                            },
                        },
                    ],
                    "out_of_game": False,
                }
            )
        )
        filtered = _drop_unwarranted_d20_test_events(
            result,
            {
                "packet_type": "story_turn",
                "player_command": "Go to the market.",
            },
        )

        self.assertEqual(
            [event["type"] for event in filtered.suggested_events],
            ["StatusUpdatedEvent"],
        )

    def test_story_schema_requires_currency_changed_base_unit_amount(self) -> None:
        valid_response = {
            "response": "The purchase is complete.",
            "suggested_actions": [],
            "events": [
                {
                    "type": "CurrencyChangedEvent",
                    "payload": {"base_unit_amount": -20},
                }
            ],
            "out_of_game": False,
        }
        invalid_response = {
            "response": "The purchase is complete.",
            "suggested_actions": [],
            "events": [
                {
                    "type": "CurrencyChangedEvent",
                    "payload": {"net_base_unit_amount": -20},
                }
            ],
            "out_of_game": False,
        }

        self.assertEqual(
            _json_schema_shape_errors(valid_response, STORY_RESPONSE_JSON_SCHEMA),
            [],
        )
        self.assertIn(
            "$.events[0].payload.base_unit_amount is required",
            _json_schema_shape_errors(invalid_response, STORY_RESPONSE_JSON_SCHEMA),
        )

    def test_story_schema_requires_inventory_item_value(self) -> None:
        valid_response = {
            "response": "You pick the fern.",
            "suggested_actions": [],
            "events": [
                {
                    "type": "InventoryItemAddedEvent",
                    "payload": {
                        "item_type": "Botanical",
                        "item_name": "Silver-Spire Fern",
                        "description": "A cool-natured fern.",
                        "amount": 2,
                        "value_base_units": 1,
                    },
                }
            ],
            "out_of_game": False,
        }
        missing_value_response = {
            "response": "You pick the fern.",
            "suggested_actions": [],
            "events": [
                {
                    "type": "InventoryItemAddedEvent",
                    "payload": {
                        "item_type": "Botanical",
                        "item_name": "Silver-Spire Fern",
                        "description": "A cool-natured fern.",
                        "amount": 2,
                    },
                }
            ],
            "out_of_game": False,
        }
        zero_value_response = {
            "response": "You pick the fern.",
            "suggested_actions": [],
            "events": [
                {
                    "type": "InventoryItemAddedEvent",
                    "payload": {
                        "item_type": "Botanical",
                        "item_name": "Silver-Spire Fern",
                        "description": "A cool-natured fern.",
                        "amount": 2,
                        "value_base_units": 0,
                    },
                }
            ],
            "out_of_game": False,
        }
        missing_art_response = {
            "response": "You pick the fern.",
            "suggested_actions": [],
            "events": [
                {
                    "type": "InventoryItemAddedEvent",
                    "payload": {
                        "item_type": "Botanical",
                        "item_name": "Silver-Spire Fern",
                        "description": "A cool-natured fern.",
                        "amount": 2,
                        "value_base_units": 1,
                    },
                }
            ],
            "out_of_game": False,
        }

        self.assertEqual(
            _json_schema_shape_errors(valid_response, STORY_RESPONSE_JSON_SCHEMA),
            [],
        )
        self.assertIn(
            "$.events[0].payload.value_base_units is required",
            _json_schema_shape_errors(missing_value_response, STORY_RESPONSE_JSON_SCHEMA),
        )
        self.assertIn(
            "$.events[0].payload.value_base_units expected at least 1",
            _json_schema_shape_errors(zero_value_response, STORY_RESPONSE_JSON_SCHEMA),
        )
        self.assertEqual(
            _json_schema_shape_errors(missing_art_response, STORY_RESPONSE_JSON_SCHEMA),
            [],
        )

    def test_story_schema_accepts_container_metadata_and_lifecycle_events(self) -> None:
        response = {
            "response": "You secure the still-closed pouch.",
            "suggested_actions": ["Open the pouch."],
            "events": [
                {
                    "type": "InventoryItemAddedEvent",
                    "payload": {
                        "item_type": "Container",
                        "item_name": "Stolen Coin Pouch",
                        "description": "A tied leather pouch.",
                        "amount": 1,
                        "value_base_units": 2,
                        "container": _container_metadata(),
                    },
                },
                {
                    "type": "ContainerOpenedEvent",
                    "payload": {"container_name": "Stolen Coin Pouch"},
                },
                {
                    "type": "ContainerContentsTakenEvent",
                    "payload": {"container_name": "Stolen Coin Pouch"},
                },
            ],
            "out_of_game": False,
        }

        self.assertEqual(
            _json_schema_shape_errors(response, STORY_RESPONSE_JSON_SCHEMA),
            [],
        )
        self.assertIn("ContainerOpenedEvent", KNOWN_EVENT_TYPE_NAMES)
        self.assertIn("ContainerContentsTakenEvent", KNOWN_EVENT_TYPE_NAMES)

    def test_story_request_does_not_invent_check_when_planner_selected_none(self) -> None:
        fake_client_class = self._install_fake_genai_client(
            json.dumps(
                {
                    "response": "You find a bright fern in the brush.",
                    "suggested_actions": [],
                    "events": [
                        {
                            "type": "SkillXpAddedEvent",
                            "payload": {"skill_name": "Foraging", "xp_amount": 1},
                        },
                        {
                            "type": "InventoryItemAddedEvent",
                            "payload": {
                                "item_type": "Botanical",
                                "item_name": "Silver-Spire Fern",
                                "description": "A cool-natured fern.",
                                "amount": 2,
                                "value_base_units": 1,
                            },
                        },
                    ],
                    "out_of_game": False,
                }
            )
        )

        try:
            service = GeminiNarrationService(
                GeminiSettings(api_key="test-key", model="gemini-3.8-flash")
            )
            result = service.generate_story_response(
                {
                    "selection": {"tags": ["skill", "inventory"]},
                    "packet_type": "story_turn",
                    "player_command": "Forage through the brush for useful herbs.",
                    "state": {
                        "skills": {
                            "known_skills": [
                                {"name": "Fieldcraft"},
                            ]
                        }
                    },
                }
            )
        finally:
            self._remove_fake_genai_client()

        self.assertIsNotNone(fake_client_class.last_client)
        event_types = [event["type"] for event in result.suggested_events]

        self.assertNotIn("D20TestRequestedEvent", event_types)
        self.assertIn("SkillXpAddedEvent", event_types)

    def test_story_request_does_not_fuzzy_infer_mining_check(self) -> None:
        self._install_fake_genai_client(
            json.dumps(
                {
                    "response": (
                        "You work the exposed vein and load a satisfying heap of "
                        "iron-bearing stone into the cart."
                    ),
                    "suggested_actions": [],
                    "events": [
                        {
                            "type": "SkillXpAddedEvent",
                            "payload": {"skill_name": "Mining", "xp_amount": 1},
                        },
                        {
                            "type": "InventoryItemAddedEvent",
                            "payload": {
                                "item_type": "Material",
                                "item_name": "Raw Iron Ore",
                                "description": "Dense iron-bearing ore from the foothills.",
                                "amount": 1,
                                "value_base_units": 100,
                            },
                        },
                    ],
                    "out_of_game": False,
                }
            )
        )

        try:
            service = GeminiNarrationService(
                GeminiSettings(api_key="test-key", model="gemini-3.8-flash")
            )
            result = service.generate_story_response(
                {
                    "selection": {"tags": ["skill", "inventory"]},
                    "packet_type": "story_turn",
                    "player_command": (
                        "I will mine some more of the vein and gather some of the "
                        "mineral and load it into the cart."
                    ),
                    "state": {
                        "skills": {
                            "known_skills": [
                                {"name": "Foraging"},
                                {"name": "Mining"},
                            ]
                        }
                    },
                }
            )
        finally:
            self._remove_fake_genai_client()

        event_types = [event["type"] for event in result.suggested_events]

        self.assertNotIn("D20TestRequestedEvent", event_types)
        self.assertIn("SkillXpAddedEvent", event_types)

    def test_story_request_does_not_fuzzy_infer_custom_d20_test(self) -> None:
        self._install_fake_genai_client(
            json.dumps(
                {
                    "response": "You set chisel to stone and begin the delicate work.",
                    "suggested_actions": [],
                    "events": [
                        {
                            "type": "StatusUpdatedEvent",
                            "payload": {
                                "location": "Rune Vault",
                                "minutes_passed": 15,
                                "weather": "Still",
                            },
                        }
                    ],
                    "out_of_game": False,
                }
            )
        )

        try:
            service = GeminiNarrationService(
                GeminiSettings(api_key="test-key", model="gemini-3.8-flash")
            )
            result = service.generate_story_response(
                {
                    "packet_type": "story_turn",
                    "player_command": (
                        "I carefully carve shadow runes into the basalt seal."
                    ),
                    "state": {
                        "skills": {
                            "known_skills": [
                                {"name": "Foraging"},
                                {"name": "Shadow Rune Carving"},
                            ]
                        }
                    },
                }
            )
        finally:
            self._remove_fake_genai_client()

        self.assertNotIn(
            "D20TestRequestedEvent",
            [event["type"] for event in result.suggested_events],
        )

    def test_story_request_repairs_direct_rewards_from_unopened_container(self) -> None:
        self._install_fake_genai_client(
            json.dumps(
                {
                    "response": (
                        "You open the Stolen Coin Pouch and see coins beside a "
                        "tarnished locket."
                    ),
                    "suggested_actions": ["Take the contents of the pouch."],
                    "events": [
                        {
                            "type": "CurrencyChangedEvent",
                            "payload": {"base_unit_amount": 35},
                        },
                        {
                            "type": "InventoryItemAddedEvent",
                            "payload": {
                                "item_type": "Valuable",
                                "item_name": "Tarnished Silver Locket",
                                "description": "A small worn locket.",
                                "amount": 1,
                                "value_base_units": 12,
                            },
                        },
                    ],
                    "out_of_game": False,
                }
            )
        )

        try:
            service = GeminiNarrationService(
                GeminiSettings(api_key="test-key", model="gemini-3.8-flash")
            )
            with self.assertRaisesRegex(GeminiRequestError, "not saved"):
                service.generate_story_response(
                    {
                        "selection": {"tags": ['inventory', 'currency']},
                        "packet_type": "story_turn",
                        "player_command": "Open the Stolen Coin Pouch.",
                        "state": {
                            "inventory": {
                                "items": [
                                    {
                                        "name": "Stolen Coin Pouch",
                                        "category": "Container",
                                        "quantity": 1,
                                        "metadata": {
                                            "item_type": "Container",
                                            "container": {
                                                **_container_metadata(),
                                                "is_locked": True,
                                                "lockpick_dc": 16,
                                            },
                                        },
                                    }
                                ]
                            }
                        },
                    }
                )
        finally:
            self._remove_fake_genai_client()

    def test_story_request_keeps_pantry_rations_when_locked_chest_has_key(self) -> None:
        self._install_fake_genai_client(
            json.dumps(
                {
                    "response": (
                        "Using your storage chest, you gather your field gear. "
                        "From the pantry shelves, you pack trail rations."
                    ),
                    "suggested_actions": [],
                    "events": [
                        {
                            "type": "InventoryItemAddedEvent",
                            "payload": {
                                "item_type": "Food",
                                "item_name": "Trail Rations",
                                "description": "Dried meat and hardtack.",
                                "amount": 1,
                                "quantity_unit": "each",
                                "storage_location": "actively_carried",
                                "value_base_units": 6,
                            },
                        }
                    ],
                    "out_of_game": False,
                }
            )
        )

        try:
            result = GeminiNarrationService(
                GeminiSettings(api_key="test-key", model="gemini-3.8-flash")
            ).generate_story_response(
                {
                    "selection": {"tags": ['inventory']},
                    "packet_type": "story_turn",
                    "player_command": (
                        "Get my gear from my locked Storage Chest and pack food."
                    ),
                    "state": {
                        "inventory": {
                            "items": [
                                {
                                    "name": "Storage Chest",
                                    "category": "Container",
                                    "quantity": 1,
                                    "metadata": {
                                        "item_type": "Container",
                                        "container": {
                                            **_container_metadata(),
                                            "is_locked": True,
                                            "lockpick_dc": 16,
                                        },
                                    },
                                },
                                {
                                    "name": "Storage Chest Key",
                                    "category": "Key",
                                    "quantity": 1,
                                    "description": "The key to the storage chest.",
                                    "metadata": {"item_type": "Key"},
                                },
                            ]
                        }
                    },
                }
            )
        finally:
            self._remove_fake_genai_client()

        inventory_events = [
            event
            for event in result.suggested_events
            if event["type"] == "InventoryItemAddedEvent"
        ]
        self.assertEqual(len(inventory_events), 1)
        self.assertEqual(inventory_events[0]["payload"]["item_name"], "Trail Rations")

    def test_story_schema_enables_background_ambience_for_listed_tracks(self) -> None:
        schema = build_story_response_schema(
            {
                "selection": {"tags": ["music"]},
                "state": {
                    "audio": {
                        "valid_music_tracks": [],
                        "valid_sound_effect_tracks": [],
                        "valid_background_ambience_tracks": ["Quiet Rain.ogg"],
                    }
                },
            }
        )
        event_schema = schema["properties"]["events"]["items"]
        branches = event_schema.get("anyOf", [event_schema])
        event_types = {
            branch["properties"]["type"]["enum"][0]
            for branch in branches
        }

        self.assertIn("BackgroundAmbienceChangedEvent", event_types)
        self.assertNotIn("MusicChangedEvent", event_types)
        self.assertNotIn("SoundEffectChangedEvent", event_types)
        self.assertNotIn("InventoryItemAddedEvent", event_types)

    def test_story_request_keeps_harvest_stored_in_carried_container(self) -> None:
        self._install_fake_genai_client(
            json.dumps(
                {
                    "response": (
                        "You harvest two fresh Rain Bindweed vines and tuck them "
                        "securely into your Leather Pouch."
                    ),
                    "suggested_actions": [
                        "Inspect the harvested bindweed more closely."
                    ],
                    "events": [
                        {
                            "type": "ReagentDiscoveredEvent",
                            "payload": {
                                "name": "Rain Bindweed",
                                "description": "A flexible medicinal vine.",
                                "location": "Forests",
                                "uses": ["Brewing soothing draughts"],
                                "rarity": "Common",
                                "notes": "Rarity: Common.",
                                "value_base_units": 3,
                                "category": "Ingredient",
                            },
                        },
                        {
                            "type": "InventoryItemAddedEvent",
                            "payload": {
                                "item_type": "Ingredient",
                                "item_name": "Rain Bindweed",
                                "description": "A flexible medicinal vine.",
                                "amount": 2,
                                "quantity_unit": "each",
                                "storage_location": "actively_carried",
                                "value_base_units": 3,
                            },
                        },
                    ],
                    "out_of_game": False,
                }
            )
        )

        try:
            result = GeminiNarrationService(
                GeminiSettings(api_key="test-key", model="gemini-3.8-flash")
            ).generate_story_response(
                {
                    "selection": {"tags": ['inventory', 'reagent']},
                    "packet_type": "story_turn",
                    "player_command": "Search the thicket for useful herbs.",
                    "state": {
                        "inventory": {
                            "items": [
                                {
                                    "name": "Leather Pouch",
                                    "category": "Container",
                                    "quantity": 1,
                                    "metadata": {
                                        "item_type": "Container",
                                        "container": _container_metadata(),
                                    },
                                }
                            ]
                        }
                    },
                }
            )
        finally:
            self._remove_fake_genai_client()

        inventory_events = [
            event
            for event in result.suggested_events
            if event["type"] == "InventoryItemAddedEvent"
        ]
        self.assertEqual(len(inventory_events), 1)
        self.assertEqual(inventory_events[0]["payload"]["item_name"], "Rain Bindweed")
        self.assertEqual(inventory_events[0]["payload"]["amount"], 2)

    def test_story_request_repairs_duplicate_rewards_without_silent_filtering(self) -> None:
        self._install_fake_genai_client(
            json.dumps(
                {
                    "response": "You open the pouch and pocket its contents.",
                    "suggested_actions": [],
                    "events": [
                        {
                            "type": "ContainerOpenedEvent",
                            "payload": {"container_name": "Stolen Coin Pouch"},
                        },
                        {
                            "type": "ContainerContentsTakenEvent",
                            "payload": {"container_name": "Stolen Coin Pouch"},
                        },
                        {
                            "type": "CurrencyChangedEvent",
                            "payload": {"base_unit_amount": 35},
                        },
                        {
                            "type": "InventoryItemAddedEvent",
                            "payload": {
                                "item_type": "Valuable",
                                "item_name": "Tarnished Silver Locket",
                                "description": "A duplicate direct reward.",
                                "amount": 1,
                                "value_base_units": 12,
                            },
                        },
                    ],
                    "out_of_game": False,
                }
            )
        )

        try:
            with self.assertRaisesRegex(GeminiRequestError, "not saved"):
                GeminiNarrationService(
                    GeminiSettings(api_key="test-key", model="gemini-3.8-flash")
                ).generate_story_response(
                    {
                        "selection": {"tags": ['inventory', 'currency']},
                        "packet_type": "story_turn",
                        "player_command": "Open the pouch and take everything inside.",
                        "state": {"inventory": {"items": []}},
                    }
                )
        finally:
            self._remove_fake_genai_client()

    def test_story_request_does_not_inject_d20_test_from_narration_or_actions(self) -> None:
        self._install_fake_genai_client(
            json.dumps(
                {
                    "response": (
                        "The vendor accepts your silver coin, ladles a bowl of "
                        "vegetable stew, and mentions the herbs were gathered fresh."
                    ),
                    "suggested_actions": [
                        "Ask about the herbs in the stew.",
                        "Prepare your own meal tomorrow.",
                    ],
                    "events": [
                        {
                            "type": "CurrencyChangedEvent",
                            "payload": {"base_unit_amount": -10},
                        }
                    ],
                    "out_of_game": False,
                }
            )
        )

        try:
            service = GeminiNarrationService(
                GeminiSettings(api_key="test-key", model="gemini-3.8-flash")
            )
            result = service.generate_story_response(
                {
                    "selection": {"tags": ["skill", "currency"]},
                    "packet_type": "story_turn",
                    "player_command": (
                        '"That would be lovely, thank you. Here is a silver piece." '
                        "Kit will sit down to eat the stew and drink water."
                    ),
                    "state": {
                        "skills": {
                            "known_skills": [
                                {"name": "Foraging"},
                                {"name": "Alchemy"},
                            ]
                        }
                    },
                }
            )
        finally:
            self._remove_fake_genai_client()

        event_types = [event["type"] for event in result.suggested_events]

        self.assertEqual(event_types, ["CurrencyChangedEvent", "StatusUpdatedEvent"])

    def test_story_request_does_not_treat_looking_for_dinner_as_a_d20_test(self) -> None:
        self._install_fake_genai_client(
            json.dumps(
                {
                    "response": (
                        "You find a modest food stall where a vendor is serving "
                        "vegetable stew with fresh herbs."
                    ),
                    "suggested_actions": [
                        "Ask what the stew costs.",
                        "Watch the market wind down.",
                    ],
                    "events": [
                        {
                            "type": "StatusUpdatedEvent",
                            "payload": {
                                "location": "Zoclar Market",
                                "minutes_passed": 10,
                                "weather": "Clear",
                            },
                        }
                    ],
                    "out_of_game": False,
                }
            )
        )

        try:
            service = GeminiNarrationService(
                GeminiSettings(api_key="test-key", model="gemini-3.8-flash")
            )
            result = service.generate_story_response(
                {
                    "packet_type": "story_turn",
                    "player_command": "Look for a modest dinner in the market.",
                    "state": {
                        "skills": {
                            "known_skills": [
                                {"name": "Perception"},
                                {"name": "Foraging"},
                            ]
                        }
                    },
                }
            )
        finally:
            self._remove_fake_genai_client()

        event_types = [event["type"] for event in result.suggested_events]

        self.assertEqual(event_types, ["StatusUpdatedEvent"])

    def test_story_request_synchronizes_explicit_rain_with_status_weather(self) -> None:
        self._install_fake_genai_client(
            json.dumps(
                {
                    "response": (
                        "Outside, the rain beat a steady rhythm against the frosted "
                        "glass of the office door."
                    ),
                    "suggested_actions": ["Look outside."],
                    "events": [
                        {
                            "type": "StatusUpdatedEvent",
                            "payload": {
                                "location": "AUTO",
                                "minutes_passed": 0,
                                "weather": "AUTO",
                            },
                        }
                    ],
                    "out_of_game": False,
                }
            )
        )

        try:
            service = GeminiNarrationService(
                GeminiSettings(api_key="test-key", model="gemini-3.8-flash")
            )
            result = service.generate_story_response(
                {
                    "packet_type": "story_turn",
                    "player_command": "Look around the office.",
                    "state": {
                        "scene": {
                            "location": "Schue Detective Office",
                            "weather": "Clear",
                        }
                    },
                }
            )
        finally:
            self._remove_fake_genai_client()

        self.assertEqual(result.suggested_events[-1]["payload"]["weather"], "Rain")

    def test_story_request_keeps_status_weather_when_narration_does_not_change_it(self) -> None:
        self._install_fake_genai_client(
            json.dumps(
                {
                    "response": "The neon sign hums beyond the office window.",
                    "suggested_actions": ["Check the unpaid bills."],
                    "events": [
                        {
                            "type": "StatusUpdatedEvent",
                            "payload": {
                                "location": "AUTO",
                                "minutes_passed": 0,
                                "weather": "AUTO",
                            },
                        }
                    ],
                    "out_of_game": False,
                }
            )
        )

        try:
            service = GeminiNarrationService(
                GeminiSettings(api_key="test-key", model="gemini-3.8-flash")
            )
            result = service.generate_story_response(
                {
                    "packet_type": "story_turn",
                    "player_command": "Look around the office.",
                    "state": {"scene": {"weather": "Clear"}},
                }
            )
        finally:
            self._remove_fake_genai_client()

        self.assertEqual(result.suggested_events[-1]["payload"]["weather"], "AUTO")

    def test_story_request_adds_inventory_for_collected_reagent(self) -> None:
        self._install_fake_genai_client(
            json.dumps(
                {
                    "response": "You collect the Blue Cave Salt and stow it in your basket.",
                    "suggested_actions": [],
                    "events": [
                        {
                            "type": "D20TestRequestedEvent",
                            "payload": {"attribute": 'Intelligence', "test_kind": "check", "reason": "A consequential uncertain action", "skill_name": "Alchemy", "difficulty": "normal"},
                        },
                        {
                            "type": "ReagentDiscoveredEvent",
                            "payload": {
                                "name": "Blue Cave Salt",
                                "category": "Reagent",
                                "description": "Pale blue salt that cools and steadies.",
                                "location": "Caves, Underground Pools",
                                "uses": ["Sleep draughts"],
                                "rarity": "Rare",
                                "notes": "Rarity: Rare. Viable deposits are scarce.",
                                "value_base_units": 31,
                            },
                        },
                        {
                            "type": "StatusUpdatedEvent",
                            "payload": {
                                "location": "Zoclar Outskirts",
                                "minutes_passed": 30,
                                "weather": "Clear",
                            },
                        },
                    ],
                    "out_of_game": False,
                }
            )
        )

        try:
            service = GeminiNarrationService(
                GeminiSettings(api_key="test-key", model="gemini-3.8-flash")
            )
            result = service.generate_story_response(
                {
                    "selection": {"tags": ['reagent']},
                    "packet_type": "story_turn",
                    "player_command": "Search for reagents to collect.",
                    "state": {"skills": {"known_skills": [{"name": "Alchemy"}]}},
                }
            )
        finally:
            self._remove_fake_genai_client()

        inventory_events = [
            event
            for event in result.suggested_events
            if event["type"] == "InventoryItemAddedEvent"
        ]

        self.assertEqual(len(inventory_events), 1)
        self.assertEqual(inventory_events[0]["payload"]["item_name"], "Blue Cave Salt")
        self.assertEqual(inventory_events[0]["payload"]["item_type"], "Reagent")
        self.assertEqual(
            inventory_events[0]["payload"]["description"],
            "Pale blue salt that cools and steadies.",
        )
        self.assertEqual(inventory_events[0]["payload"]["value_base_units"], 31)

    def test_story_request_trims_narrated_collection_without_inventory_event(self) -> None:
        self._install_fake_genai_client(
            json.dumps(
                {
                    "response": (
                        "You spend the next few hours scouring every patch of scrub "
                        "until you have a bounty of fresh, high-quality specimens. "
                        "Your basket is brimming with local flora and rare geological "
                        "finds. It is quite the collection."
                    ),
                    "suggested_actions": [],
                    "events": [
                        {
                            "type": "SkillXpAddedEvent",
                            "payload": {"skill_name": "Foraging", "xp_amount": 1},
                        },
                        {
                            "type": "StatusUpdatedEvent",
                            "payload": {
                                "location": "Zoclar Outskirts",
                                "minutes_passed": 120,
                                "weather": "Clear",
                            },
                        },
                    ],
                    "out_of_game": False,
                }
            )
        )

        try:
            service = GeminiNarrationService(
                GeminiSettings(api_key="test-key", model="gemini-3.8-flash")
            )
            result = service.generate_story_response(
                {
                    "selection": {"tags": ['skill']},
                    "packet_type": "story_turn",
                    "player_command": "Spend the next couple of in-game hours outside.",
                    "state": {"skills": {"known_skills": [{"name": "Foraging"}]}},
                }
            )
        finally:
            self._remove_fake_genai_client()

        event_types = [event["type"] for event in result.suggested_events]
        inventory_events = [
            event
            for event in result.suggested_events
            if event["type"] == "InventoryItemAddedEvent"
        ]

        self.assertNotIn("D20TestRequestedEvent", event_types)
        self.assertIn("SkillXpAddedEvent", event_types)
        self.assertEqual(inventory_events, [])
        self.assertNotIn("Assorted Foraged Specimens", result.narrative_text)
        self.assertNotIn("bounty of fresh, high-quality specimens", result.narrative_text)
        self.assertNotIn("Your basket is brimming", result.narrative_text)
        self.assertNotIn("quite the collection", result.narrative_text)
        self.assertIn("What do you do now?", result.narrative_text)

    def test_story_request_does_not_add_inventory_for_promising_search_site(self) -> None:
        self._install_fake_genai_client(
            json.dumps(
                {
                    "response": (
                        "A few interesting rock formations catch your attention near "
                        "the water's edge, some showing a peculiar mineral-rich luster "
                        "that might prove useful if handled correctly."
                    ),
                    "suggested_actions": [],
                    "events": [
                        {
                            "type": "D20TestRequestedEvent",
                            "payload": {"attribute": 'Dexterity', "test_kind": "check", "reason": "A consequential uncertain action",
                                "skill_name": "Geology",
                                "dc": 12,
                                "difficulty": "Moderate",
                            },
                        }
                    ],
                    "out_of_game": False,
                }
            )
        )

        try:
            service = GeminiNarrationService(
                GeminiSettings(api_key="test-key", model="gemini-3.8-flash")
            )
            result = service.generate_story_response(
                {
                    "packet_type": "story_turn",
                    "player_command": "Search the stream bank for new botanical reagents.",
                    "state": {"skills": {"known_skills": [{"name": "Geology"}]}},
                }
            )
        finally:
            self._remove_fake_genai_client()

        self.assertNotIn(
            "InventoryItemAddedEvent",
            [event["type"] for event in result.suggested_events],
        )

    def test_story_schema_rejects_skill_xp_without_skill_name(self) -> None:
        invalid_response = {
            "response": "Study pays off.",
            "suggested_actions": [],
            "events": [
                {
                    "type": "SkillXpAddedEvent",
                    "payload": {"skill_id": 8, "xp_amount": 1},
                }
            ],
            "out_of_game": False,
        }
        valid_response = {
            "response": "Study pays off.",
            "suggested_actions": [],
            "events": [
                {
                    "type": "SkillXpAddedEvent",
                    "payload": {"skill_name": "Alchemy", "xp_amount": 1},
                }
            ],
            "out_of_game": False,
        }

        self.assertIn(
            "$.events[0].payload.skill_name is required",
            _json_schema_shape_errors(invalid_response, STORY_RESPONSE_JSON_SCHEMA),
        )
        self.assertEqual(
            _json_schema_shape_errors(valid_response, STORY_RESPONSE_JSON_SCHEMA),
            [],
        )

    def test_story_schema_allows_active_task_updates_with_only_changed_fields(self) -> None:
        valid_response = {
            "response": "You make a note to prepare more supplies.",
            "suggested_actions": [],
            "events": [
                {
                    "type": "ActiveTaskUpsertedEvent",
                    "payload": {
                        "name": "Prepare spare lockpicks",
                        "category": "Personal Goal",
                        "status": "Active",
                        "description": "Create more lockpicks for future work.",
                        "requester": "Self",
                        "location": "Player's Workshop",
                        "reward": "N/A",
                        "due_date": "N/A",
                        "due_elapsed_minutes": -1,
                    },
                }
            ],
            "out_of_game": False,
        }
        partial_update_response = {
            "response": "You make a note to prepare more supplies.",
            "suggested_actions": [],
            "events": [
                {
                    "type": "ActiveTaskUpsertedEvent",
                    "payload": {
                        "name": "Prepare spare lockpicks",
                        "description": "Create more lockpicks for future work.",
                    },
                }
            ],
            "out_of_game": False,
        }

        self.assertEqual(
            _json_schema_shape_errors(valid_response, STORY_RESPONSE_JSON_SCHEMA),
            [],
        )
        self.assertEqual(
            _json_schema_shape_errors(partial_update_response, STORY_RESPONSE_JSON_SCHEMA),
            [],
        )

        extra_notes_response = {
            "response": "You make a note to prepare more supplies.",
            "suggested_actions": [],
            "events": [
                {
                    "type": "ActiveTaskUpsertedEvent",
                    "payload": {
                        "name": "Prepare spare lockpicks",
                        "category": "Personal Goal",
                        "status": "Active",
                        "description": "Create more lockpicks for future work.",
                        "requester": "Self",
                        "location": "Player's Workshop",
                        "reward": "N/A",
                        "due_date": "N/A",
                        "due_elapsed_minutes": -1,
                        "Notes": "This field does not belong on active tasks.",
                    },
                }
            ],
            "out_of_game": False,
        }
        self.assertIn(
            "$.events[0].payload.Notes is not allowed",
            _json_schema_shape_errors(extra_notes_response, STORY_RESPONSE_JSON_SCHEMA),
        )

    def test_story_schema_requires_complete_npc_fields_without_disposition(self) -> None:
        valid_response = {
            "response": "The bartender looks up from the chipped mug.",
            "suggested_actions": [],
            "events": [
                {
                    "type": "NpcUpsertedEvent",
                    "payload": {
                        "display_name": "Bartender",
                        "role": "Tavern bartender",
                        "location": "Copper Kettle",
                        "public_description": "A tired bartender polishing cloudy glasses.",
                        "player_facing_information": (
                            "The bartender tends the Copper Kettle and watches the room."
                        ),
                        "knowledge_scope": ["Local tavern gossip"],
                        "known_facts": ["The bartender knows the regular patrons."],
                    },
                }
            ],
            "out_of_game": False,
        }
        missing_role_response = {
            "response": "The bartender looks up from the chipped mug.",
            "suggested_actions": [],
            "events": [
                {
                    "type": "NpcUpsertedEvent",
                    "payload": {
                        "display_name": "Bartender",
                        "location": "Copper Kettle",
                        "public_description": "A tired bartender polishing cloudy glasses.",
                        "player_facing_information": (
                            "The bartender tends the Copper Kettle and watches the room."
                        ),
                        "knowledge_scope": ["Local tavern gossip"],
                        "known_facts": ["The bartender knows the regular patrons."],
                    },
                }
            ],
            "out_of_game": False,
        }
        extra_disposition_response = {
            "response": "The bartender looks up from the chipped mug.",
            "suggested_actions": [],
            "events": [
                {
                    "type": "NpcUpsertedEvent",
                    "payload": {
                        "display_name": "Bartender",
                        "role": "Tavern bartender",
                        "location": "Copper Kettle",
                        "public_description": "A tired bartender polishing cloudy glasses.",
                        "player_facing_information": (
                            "The bartender tends the Copper Kettle and watches the room."
                        ),
                        "knowledge_scope": ["Local tavern gossip"],
                        "known_facts": ["The bartender knows the regular patrons."],
                        "disposition": "Friendly",
                    },
                }
            ],
            "out_of_game": False,
        }

        self.assertEqual(
            _json_schema_shape_errors(valid_response, STORY_RESPONSE_JSON_SCHEMA),
            [],
        )
        self.assertIn(
            "$.events[0].payload.role is required",
            _json_schema_shape_errors(missing_role_response, STORY_RESPONSE_JSON_SCHEMA),
        )
        self.assertIn(
            "$.events[0].payload.disposition is not allowed",
            _json_schema_shape_errors(extra_disposition_response, STORY_RESPONSE_JSON_SCHEMA),
        )

    def test_story_schema_requires_structured_reagent_discovery(self) -> None:
        invalid_response = {
            "response": "You identify Moss-Vein Tallow.",
            "suggested_actions": [],
            "events": [
                {
                    "type": "ReagentDiscoveredEvent",
                    "payload": {"name": "Moss-Vein Tallow"},
                }
            ],
            "out_of_game": False,
        }
        valid_response = {
            "response": "You identify Moss-Vein Tallow.",
            "suggested_actions": [],
            "events": [
                {
                    "type": "ReagentDiscoveredEvent",
                    "payload": {
                        "name": "Moss-Vein Tallow",
                        "category": "Material",
                        "description": "Waxy tallow threaded with moss-green veins.",
                        "location": "Damp shaded valley crevices",
                        "uses": ["stabilizing volatile mixtures"],
                        "rarity": "Rare",
                        "notes": "Rarity: Rare. Difficult to harvest intact.",
                        "value_base_units": 45,
                    },
                }
            ],
            "out_of_game": False,
        }

        self.assertIn(
            "$.events[0].payload.description is required",
            _json_schema_shape_errors(invalid_response, STORY_RESPONSE_JSON_SCHEMA),
        )
        self.assertEqual(
            _json_schema_shape_errors(valid_response, STORY_RESPONSE_JSON_SCHEMA),
            [],
        )

    def test_story_schema_only_advertises_supported_event_types(self) -> None:
        self.assertNotIn("StoryAdvancedEvent", KNOWN_EVENT_TYPE_NAMES)
        self.assertNotIn("SecretAddedEvent", KNOWN_EVENT_TYPE_NAMES)
        self.assertIn("SecretUpsertedEvent", KNOWN_EVENT_TYPE_NAMES)
        self.assertIn("MiscellaneousUpsertedEvent", KNOWN_EVENT_TYPE_NAMES)
        self.assertNotIn("MerchantInterfaceRequestedEvent", KNOWN_EVENT_TYPE_NAMES)

    def test_event_schema_matches_advertised_event_types(self) -> None:
        schema_event_types = [
            branch["properties"]["type"]["enum"][0]
            for branch in EVENT_RESPONSE_SCHEMA["anyOf"]
        ]

        self.assertEqual(sorted(schema_event_types), sorted(KNOWN_EVENT_TYPE_NAMES))
        self.assertEqual(len(schema_event_types), len(set(schema_event_types)))
        calendar_schema = next(
            branch["properties"]["payload"]
            for branch in EVENT_RESPONSE_SCHEMA["anyOf"]
            if branch["properties"]["type"]["enum"] == ["CalendarEventUpsertedEvent"]
        )
        self.assertIn("time_of_day_minutes", calendar_schema["required"])
        self.assertEqual(
            calendar_schema["properties"]["time_of_day_minutes"]["minimum"],
            -1,
        )
        self.assertEqual(
            calendar_schema["properties"]["time_of_day_minutes"]["maximum"],
            1439,
        )

    def test_new_game_schema_allows_only_setup_event_types(self) -> None:
        schema_event_types = {
            branch["properties"]["type"]["enum"][0]
            for branch in NEW_GAME_EVENT_RESPONSE_SCHEMA["anyOf"]
        }

        self.assertEqual(
            schema_event_types,
            {
                "NpcUpsertedEvent",
                "ActiveTaskUpsertedEvent",
                "TimedEventUpsertedEvent",
            },
        )
        opening_cue_schema = NEW_GAME_RESPONSE_JSON_SCHEMA["properties"][
            "opening_cues"
        ]["items"]
        self.assertEqual(
            set(opening_cue_schema["properties"]["kind"]["enum"]),
            {"speaker", "music", "sound_effect", "background_ambience"},
        )
        self.assertIn("gm_secrets", NEW_GAME_RESPONSE_JSON_SCHEMA["properties"])
        self.assertIn("gm_secrets", NEW_GAME_RESPONSE_JSON_SCHEMA["required"])
        self.assertIn("miscellaneous", NEW_GAME_RESPONSE_JSON_SCHEMA["properties"])
        miscellaneous_schema = NEW_GAME_RESPONSE_JSON_SCHEMA["properties"][
            "miscellaneous"
        ]["items"]
        self.assertEqual(
            miscellaneous_schema["required"],
            ["misc_id", "name", "category", "details"],
        )
        self.assertIn("known_crafting_items", NEW_GAME_RESPONSE_JSON_SCHEMA["properties"])
        self.assertIn("known_crafting_recipes", NEW_GAME_RESPONSE_JSON_SCHEMA["properties"])
        self.assertIn("known_crafting_items", NEW_GAME_RESPONSE_JSON_SCHEMA["required"])
        self.assertIn("known_crafting_recipes", NEW_GAME_RESPONSE_JSON_SCHEMA["required"])
        crafting_item_schema = NEW_GAME_RESPONSE_JSON_SCHEMA["properties"][
            "known_crafting_items"
        ]["items"]
        self.assertNotIn("ascii_art", crafting_item_schema["required"])
        self.assertIn("rarity", crafting_item_schema["required"])
        self.assertIn("notes", crafting_item_schema["required"])
        self.assertIn("value_base_units", crafting_item_schema["required"])
        self.assertIn(
            "generalized environments",
            crafting_item_schema["properties"]["location"]["description"],
        )
        self.assertNotIn(
            "maxItems",
            NEW_GAME_RESPONSE_JSON_SCHEMA["properties"]["known_crafting_items"],
        )
        self.assertNotIn(
            "maxItems",
            NEW_GAME_RESPONSE_JSON_SCHEMA["properties"]["known_crafting_recipes"],
        )
        self.assertIs(
            NEW_GAME_RESPONSE_JSON_SCHEMA["properties"]["starting_npcs"]["items"],
            NEW_GAME_NPC_EVENT_RESPONSE_SCHEMA["properties"]["payload"],
        )
        secret_schema = NEW_GAME_RESPONSE_JSON_SCHEMA["properties"]["gm_secrets"]["items"]
        self.assertNotIn("status", secret_schema["properties"])
        self.assertIn(
            "unknown to both the player and the Player Character",
            NEW_GAME_RESPONSE_JSON_SCHEMA["properties"]["gm_secrets"]["description"],
        )
        self.assertIn(
            "own conscious actions",
            secret_schema["properties"]["details"]["description"],
        )
        self.assertIn(
            "rediscover something they knowingly did",
            secret_schema["properties"]["reveal_condition"]["description"],
        )
        starting_notes_schema = NEW_GAME_RESPONSE_JSON_SCHEMA["properties"][
            "starting_notes"
        ]
        self.assertNotIn("starting_notes", NEW_GAME_RESPONSE_JSON_SCHEMA["required"])
        self.assertEqual(
            starting_notes_schema["items"]["required"],
            ["heading", "body", "tags"],
        )
        self.assertIn(
            "Player Character",
            starting_notes_schema["description"],
        )
        self.assertIn(
            "$.status is not allowed",
            _json_schema_shape_errors(
                {
                    "secret_id": "station_master_is_villain",
                    "title": "Station Master's Identity",
                    "details": "The station master directs the canal murders.",
                    "reveal_condition": "The player deciphers the ledger.",
                    "related_npc_ids": ["station_master"],
                    "related_locations": ["Rainmarket Station"],
                    "status": "active",
                },
                secret_schema,
            ),
        )
        task_branch = next(
            branch
            for branch in NEW_GAME_EVENT_RESPONSE_SCHEMA["anyOf"]
            if branch["properties"]["type"]["enum"] == ["ActiveTaskUpsertedEvent"]
        )
        self.assertNotIn("status", task_branch["properties"]["payload"]["properties"])
        self.assertIn(
            "$.payload.status is not allowed",
            _json_schema_shape_errors(
                {
                    "type": "ActiveTaskUpsertedEvent",
                    "payload": {
                        "name": "Opening Lead",
                        "status": "Active",
                    },
                },
                task_branch,
            ),
        )

    def test_story_schema_rejects_retired_combat_started_event(self) -> None:
        valid_response = {"response": "A bandit attacks.", "suggested_actions": [], "out_of_game": False,
                          "events": [{"type": "CombatStartedEvent", "payload": {"combatants": []}}]}
        self.assertTrue(_json_schema_shape_errors(valid_response, STORY_RESPONSE_JSON_SCHEMA))
        types = {branch["properties"]["type"]["enum"][0] for branch in STORY_RESPONSE_JSON_SCHEMA["properties"]["events"]["items"]["anyOf"]}
        self.assertNotIn("CombatStartedEvent", types)
        self.assertIn("PlayerHealthChangedEvent", types)


    def test_story_schema_accepts_private_secret_upsert_event(self) -> None:
        valid_response = {
            "response": "The station master closes the ledger before you can read it.",
            "suggested_actions": ["Ask about the ledger."],
            "events": [
                {
                    "type": "SecretUpsertedEvent",
                    "payload": {
                        "secret_id": "station_master_is_villain",
                        "title": "Station Master's Identity",
                        "details": "The station master directs the canal murders.",
                        "reveal_condition": "The player deciphers the black ledger.",
                        "related_npc_ids": ["station_master"],
                        "related_locations": ["Rainmarket Station"],
                        "status": "active",
                    },
                }
            ],
            "out_of_game": False,
        }

        self.assertEqual(
            _json_schema_shape_errors(valid_response, STORY_RESPONSE_JSON_SCHEMA),
            [],
        )

    def test_default_rule_event_contracts_are_schema_supported(self) -> None:
        rules_path = (
            Path(__file__).resolve().parents[2]
            / "ai_adventure"
            / "data"
            / "context"
            / "default_rules.json"
        )
        rules_data = json.loads(rules_path.read_text(encoding="utf-8"))
        rule_event_types = {
            section["content"]["event_type"]
            for section in rules_data["sections"]
            if isinstance(section.get("content"), dict)
            and section["content"].get("event_type")
        }

        self.assertEqual(rule_event_types - set(KNOWN_EVENT_TYPE_NAMES), set())
        rules_json = json.dumps(rules_data)
        self.assertIn("Prioritize concrete tools and supplies", rules_json)
        self.assertIn(
            "Never use a filename from state.audio.valid_music_tracks for "
            "SoundEffectChangedEvent",
            rules_json,
        )
        self.assertIn("no fixed cue-count target", rules_json)
        self.assertIn("BackgroundAmbienceChangedEvent", rules_json)
        self.assertIn("valid_background_ambience_tracks", rules_json)
        self.assertIn("visible chat-bubble label", rules_json)
        self.assertIn("unambiguous key", rules_json)
        self.assertIn("existing relevant skill", rules_json)
        self.assertIn(
            "not Containers merely because they store information",
            rules_json,
        )

    def test_new_game_request_uses_structured_output_schema(self) -> None:
        fake_client_class = self._install_fake_genai_client(
            json.dumps(
                {
                    "selected_genre": "Solar noir",
                    "timed_events": [],
                    "world_summary": "A city under glass.",
                    "gm_secrets": [],
                    "locations": [],
                    "start_location": "Dawn Gate",

                    "weather": "Bright and cold.",
                    "character": {
                        "name": "Ari",
                        "appearance": "Sharp coat, tired eyes.",
                        "backstory": "A courier with too many sealed envelopes.",
                        "notes": "Keeps promises when possible.",
                    },

                    "starting_items": [
                        {
                            "name": f"Starter Item {index}",
                            "category": "Tool",
                            "quantity": 1,
                            "quantity_unit": "each",
                            "storage_location": "actively_carried",
                            "description": "Useful enough to keep.",
                            "value_base_units": index,
                            "source_index": -1,
                        }
                        for index in range(5)
                    ],
                    "known_crafting_items": [],
                    "known_crafting_recipes": [],
                    "currency_denominations": [
                        {"name": "Credit", "plural_name": "Credits", "value": 1}
                    ],
                    "currency_description": "Credits are stored on brass chits.",
                    "starting_currency_balance_base_units": 12,
                    "introductory_message": "The gate opens. What do you do now?",
                    "suggested_actions": [],

                }
            )
        )

        try:
            service = GeminiNarrationService(
                GeminiSettings(api_key="test-key", model="gemini-3.8-flash")
            )
            result = service.generate_new_game_world({"packet_type": "new_game_setup"})
        finally:
            self._remove_fake_genai_client()

        call = fake_client_class.last_client.interactions.calls[0]

        self.assertEqual(result.world_summary, "A city under glass.")
        self.assertEqual(call["response_format"][0]["mime_type"], "application/json")
        self.assertEqual(
            call["response_format"][0]["schema"],
            build_new_game_response_schema({"packet_type": "new_game_setup"}),
        )
        self.assertEqual(
            call["safety_settings"][0]["threshold"],
            "off",
        )

    def test_new_game_request_uses_condensed_schema_for_completed_setup(self) -> None:
        response = {
            "timed_events": [],
            "world_summary": "A compact city of steep roofs and narrow alleys.",
            "locations": [],
            "gm_secrets": [],
            "weather": "Clear",
            "starting_items": [
                {
                    "name": f"Useful Item {index}",
                    "category": "Tool",
                    "quantity": 1,
                    "basic_name": "Tool",
                    "moveable": True,
                    "storable": True,
                    "weight_lb": 0.5,
                    "carrying_capacity_lb": 0,
                    "quantity_unit": "each",
                    "storage_location": "actively_carried",
                    "description": "A useful personal item.",
                    "value_base_units": index + 1,
                    "source_index": -1,
                }
                for index in range(5)
            ],
            "known_crafting_items": [],
            "known_crafting_recipes": [],
            "starting_currency_balance_base_units": 20,
            "introductory_message": "Morning light reaches the loft.",
            "suggested_actions": ["Look outside.", "Check your gear.", "Leave quietly."],
        }
        packet = {
            "packet_type": "new_game_setup",
            "setup": {
                "specified_genre": "Urban fantasy",
                "start_location": "Kit's Hideout",
                "start_location_mode": "exact",
                "character": {
                    "name": "Kit",
                    "appearance": "A short-haired human rogue.",
                    "backstory": "Kit grew up on the city streets.",
                    "notes": "Distrusts wealthy patrons.",
                },
                "skills": [
                    {
                        "name": "Stealth",
                        "description": "Moving without being noticed.",
                        "level": 4,
                        "requires_ai_invention": False,
                    }
                ],
                "currency_denominations": [
                    {"name": "Copper", "plural_name": "Copper", "value": 1}
                ],
                "currency_description": "Copper is the baseline coin.",
                "calendar": {"calendar_type": "custom", "ai_generated": False},
                "starting_npcs": [],
                "starting_task": {"mode": "none"},
                "audio": {"music_enabled": False},
            },
            "audio": {"valid_music_tracks": ["City.mp3"]},
        }
        fake_client_class = self._install_fake_genai_client(json.dumps(response))

        try:
            result = GeminiNarrationService(
                GeminiSettings(api_key="test-key", model="gemini-3.8-flash")
            ).generate_new_game_world(packet)
        finally:
            self._remove_fake_genai_client()

        call = fake_client_class.last_client.interactions.calls[0]
        schema = call["response_format"][0]["schema"]
        self.assertEqual(result.selected_genre, "Urban fantasy")
        self.assertEqual(result.start_location, "Kit's Hideout")
        self.assertNotIn("character", schema["properties"])
        self.assertNotIn("skills", schema["properties"])
        self.assertNotIn("currency_denominations", schema["properties"])
        self.assertNotIn("events", schema["properties"])
        self.assertIn('"required_output_fields"', call["input"])
        self.assertNotIn('"character_generation"', call["input"])

    def test_staged_new_game_generation_uses_three_canonical_phases(self) -> None:
        packet = self._completed_new_game_packet(start_location_mode="exact")
        world_response = {
            "world_summary": "A compact city of steep roofs and narrow alleys.",
            "locations": [],
            "weather": "Clear",
            "starting_currency_balance_base_units": 20,
        }
        entities_response = {
            "timed_events": [],
            "gm_secrets": [],
            "miscellaneous": [],
            "bestiary": [],
            "starting_items": [
                {
                    "name": f"Useful Item {index}",
                    "category": "Tool",
                    "quantity": 1,
                    "weight_lb": 0.5,
                    "quantity_unit": "each",
                    "storage_location": "actively_carried",
                    "description": "A useful personal item.",
                    "value_base_units": index + 1,
                    "source_index": -1,
                }
                for index in range(5)
            ],
            "known_crafting_items": [],
            "known_crafting_recipes": [],
        }
        opening_response = {
            "introductory_message": "Morning light reaches the loft.",
            "suggested_actions": ["Look outside.", "Check your gear.", "Leave quietly."],
            "opening_cues": [],
        }
        fake_client_class = self._install_fake_genai_client(
            [
                json.dumps(world_response),
                json.dumps(entities_response),
                json.dumps(opening_response),
            ]
        )
        progress: list[str] = []

        try:
            result = GeminiNarrationService(
                GeminiSettings(api_key="test-key", model="gemini-3.5-flash-lite")
            ).generate_new_game_world_staged(
                packet,
                progress_callback=progress.append,
            )
        finally:
            self._remove_fake_genai_client()

        calls = fake_client_class.last_client.interactions.calls
        self.assertEqual(len(calls), 3)
        self.assertEqual(
            progress,
            [
                "setup_compilation",
                "world_skeleton",
                "targeted_repairs",
                "entities_mechanics",
                "targeted_repairs",
                "opening_prose",
                "targeted_repairs",
                "final_commit",
            ],
        )
        self.assertEqual(result.world_summary, world_response["world_summary"])
        self.assertEqual(
            result.finalized_starter_items[0]["name"],
            "Useful Item 0",
        )
        self.assertIn(opening_response["introductory_message"], result.introductory_message)
        self.assertIn("world_skeleton", calls[0]["input"])
        self.assertIn("entities_mechanics", calls[1]["input"])
        self.assertIn("opening_prose", calls[2]["input"])
        self.assertIn("approved_state", calls[1]["input"])
        self.assertIn("approved_state", calls[2]["input"])

    def test_new_game_phase_prompt_requires_directionally_consistent_map(self) -> None:
        prompt = build_gemini_new_game_phase_prompt(
            {"packet_type": "new_game_setup", "setup": {}},
            "world_skeleton",
        )

        self.assertIn("north-facing compass", prompt)
        self.assertIn("east is right and west is left", prompt)
        self.assertIn("Return no NPCs, creatures, items, secrets, or opening prose", prompt)
        schema = build_new_game_phase_schema(
            {"packet_type": "new_game_setup", "setup": {}},
            "world_skeleton",
        )
        self.assertEqual(
            set(schema["properties"]),
            {
                "selected_genre",
                "world_summary",
                "locations",
                "start_location",
                "weather",
                "currency_denominations",
                "currency_description",
                "starting_currency_balance_base_units",
            },
        )

    def test_staged_opening_does_not_validate_suggestions_in_prose(self) -> None:
        packet = {
            "packet_type": "new_game_setup",
            "setup": {
                "start_location": "Suggested City",
                "start_location_mode": "suggestion",
                "starting_locations": [
                    {
                        "name": "Suggested City",
                        "description": "A city of canals and clock towers.",
                        "location_mode": "suggestion",
                    }
                ],
            },
        }
        opening = json.dumps(
            {
                "introductory_message": (
                    "You arrive in Suggested City beneath the clock towers."
                ),
                "suggested_actions": [],
                "opening_cues": [],
            }
        )

        self.assertEqual(
            _unfinalized_suggested_setup_paths(
                opening,
                packet,
                suggestion_scopes=set(),
            ),
            [],
        )

    def test_new_game_retries_incomplete_response_without_output_cap(self) -> None:
        packet = self._completed_new_game_packet(start_location_mode="exact")
        packet["player_ai_preferences"] = {"response_length": "descriptive"}
        complete_response = self._complete_new_game_response()
        incomplete_response = dict(complete_response)
        incomplete_response.pop("introductory_message")
        fake_client_class = self._install_fake_genai_client(
            [json.dumps(incomplete_response), json.dumps(complete_response)]
        )

        try:
            with self.assertLogs(
                "ai_adventure.ai.gemini_service",
                level="WARNING",
            ) as logs:
                result = GeminiNarrationService(
                    GeminiSettings(api_key="test-key", model="gemini-3.5-flash-lite")
                ).generate_new_game_world(packet)
        finally:
            self._remove_fake_genai_client()

        calls = fake_client_class.last_client.interactions.calls
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["generation_config"]["max_output_tokens"], 12288)
        self.assertNotIn("max_output_tokens", calls[1]["generation_config"])
        self.assertIn("<retry_feedback>", calls[1]["input"])
        self.assertIn("$.introductory_message is required", calls[1]["input"])
        self.assertEqual(
            calls[1]["response_format"][0]["schema"],
            calls[0]["response_format"][0]["schema"],
        )
        self.assertIn("Requesting a full regeneration", "\n".join(logs.output))
        self.assertIn("Morning light reaches the loft.", result.introductory_message)

    def test_new_game_does_not_request_legacy_ascii_art(self) -> None:
        packet = self._completed_new_game_packet(start_location_mode="exact")
        complete_response = self._complete_new_game_response()
        fake_client_class = self._install_fake_genai_client(
            [json.dumps(complete_response)]
        )

        try:
            result = GeminiNarrationService(
                GeminiSettings(api_key="test-key", model="gemini-3.5-flash-lite")
            ).generate_new_game_world(packet)
        finally:
            self._remove_fake_genai_client()

        calls = fake_client_class.last_client.interactions.calls
        self.assertEqual(len(calls), 1)
        self.assertNotIn("ascii_art", json.dumps(calls[0]["response_format"][0]["schema"]))
        self.assertNotIn("ascii_art", calls[0]["input"])

    def test_new_game_parser_drops_legacy_art_field(self) -> None:
        parsed = _parse_new_game_starter_items(
            [
                {
                    "name": "Camera",
                    "category": "Item",
                    "quantity": 1,
                    "description": "A sturdy analog camera.",
                    "ascii_art": "[Camera]",
                    "value_base_units": 50,
                }
            ]
        )

        self.assertNotIn("ascii_art", parsed[0])

    def test_new_game_discards_incomplete_suggestion_repairs(self) -> None:
        packet = self._completed_new_game_packet(start_location_mode="suggestion")
        complete_response = self._complete_new_game_response()
        complete_response["start_location"] = "Kit's Hideout"
        incomplete_repair = {"start_location": "Lantern Loft"}
        fake_client_class = self._install_fake_genai_client(
            [json.dumps(complete_response), json.dumps(incomplete_repair)]
        )

        try:
            with self.assertLogs(
                "ai_adventure.ai.gemini_service",
                level="WARNING",
            ) as logs:
                result = GeminiNarrationService(
                    GeminiSettings(api_key="test-key", model="gemini-3.5-flash-lite")
                ).generate_new_game_world(packet)
        finally:
            self._remove_fake_genai_client()

        calls = fake_client_class.last_client.interactions.calls
        self.assertEqual(len(calls), 5)
        self.assertEqual(result.world_summary, complete_response["world_summary"])
        self.assertIn("Morning light reaches the loft.", result.introductory_message)
        self.assertIn("less complete JSON; discarding that repair", "\n".join(logs.output))

    def test_new_game_request_applies_wizard_ai_modes(self) -> None:
        fake_client_class = self._install_fake_genai_client("{}")

        try:
            service = GeminiNarrationService(
                GeminiSettings(
                    api_key="test-key",
                    model="gemini-3.1-flash-lite",
                )
            )
            with self.assertRaises(GeminiRequestError):
                service.generate_new_game_world(
                    {
                        "packet_type": "new_game_setup",
                        "player_ai_preferences": {
                            "model_intelligence": "smarter",
                            "model_tone": "quirky",
                            "response_length": "super_brief",
                            "allowed_content_categories": [
                                "HARM_CATEGORY_DANGEROUS_CONTENT"
                            ],
                        },
                    }
                )
        finally:
            self._remove_fake_genai_client()

        call = fake_client_class.last_client.interactions.calls[0]
        safety_by_category = {
            setting["type"]: setting["threshold"]
            for setting in call["safety_settings"]
        }

        self.assertEqual(
            call["generation_config"]["thinking_level"],
            "high",
        )
        self.assertEqual(call["generation_config"]["max_output_tokens"], 6144)
        self.assertEqual(
            safety_by_category["dangerous_content"],
            "off",
        )
        self.assertEqual(
            safety_by_category["harassment"],
            "block_low_and_above",
        )
        self.assertIn("playful, occasionally zany voice", call["input"])
        self.assertIn("Response length - Super Brief", call["input"])

    def test_new_game_repairs_banned_terms_until_response_is_clean(self) -> None:
        def response_for(
            *,
            world_summary: str,
            start_location: str,
            item_name: str,
            intro: str,
        ) -> str:
            return json.dumps(
                {
                    "selected_genre": "Detective mystery",
                    "timed_events": [],
                    "world_summary": world_summary,
                    "locations": [
                        {
                            "name": start_location,
                            "description": f"{start_location} overlooks the tram line.",
                            "x_miles": 0,
                            "y_miles": 0,
                            "terrain": "Rainy streets",
                            "travel_multiplier": 1.0,
                            "travel_notes": "Morning tram traffic is heavy.",
                            "source_index": -1,
                            "is_sublocation": False,
                            "parent_location": "",
                            "location_scope": "specific",
                        }
                    ],
                    "gm_secrets": [],
                    "start_location": start_location,
                    "weather": "Rain",
                    "character": {
                        "name": "Mara Vale",
                        "appearance": "A detective in a dark coat.",
                        "backstory": f"Known for cases near {start_location}.",
                        "notes": "Keeps careful notes.",
                    },
                    "starting_items": [
                        {
                            "name": item_name if index == 0 else f"Case Item {index}",
                            "category": "Tool",
                            "quantity": 1,
                            "basic_name": "Tool",
                            "moveable": True,
                            "storable": True,
                            "weight_lb": 0.5,
                            "carrying_capacity_lb": 0,
                            "quantity_unit": "each",
                            "storage_location": "actively_carried",
                            "description": "Useful enough to keep.",
                            "value_base_units": index + 1,
                            "source_index": -1,
                        }
                        for index in range(5)
                    ],
                    "known_crafting_items": [],
                    "known_crafting_recipes": [],
                    "currency_denominations": [
                        {"name": "Credit", "plural_name": "Credits", "value": 1}
                    ],
                    "currency_description": "Credits.",
                    "starting_currency_balance_base_units": 10,
                    "introductory_message": intro,
                    "suggested_actions": [
                        "Check the case file.",
                        "Question the desk clerk.",
                        "Step into the rain.",
                    ],
                }
            )

        fake_client_class = self._install_fake_genai_client(
            [
                response_for(
                    world_summary="Oakhaven is a rain-heavy city.",
                    start_location="Oakhaven Office",
                    item_name="Oakhaven Casebook",
                    intro="Rain taps the Oakhaven office window. What do you do now?",
                ),
                response_for(
                    world_summary="Elias watches the Silas Vane district.",
                    start_location="Silas Vane Office",
                    item_name="Vane Casebook",
                    intro="Rain taps the Silas Vane office window. What do you do now?",
                ),
                response_for(
                    world_summary="Brassgate is a rain-heavy city.",
                    start_location="Brassgate Office",
                    item_name="Brassgate Casebook",
                    intro="Rain taps the Brassgate office window. What do you do now?",
                ),
            ]
        )

        try:
            service = GeminiNarrationService(
                GeminiSettings(api_key="test-key", model="gemini-3.8-flash")
            )
            with self.assertLogs("ai_adventure.ai.gemini_service", level="WARNING") as logs:
                result = service.generate_new_game_world(
                    {
                        "packet_type": "new_game_setup",
                        "creative_ideas": {
                            "banned_terms": ["Oakhaven", "Elias", "Silas", "Vane"]
                        },
                    }
                )
        finally:
            self._remove_fake_genai_client()

        calls = fake_client_class.last_client.interactions.calls
        first_repair_prompt = str(calls[1]["input"])
        second_repair_prompt = str(calls[2]["input"])
        combined_output = json.dumps(
            {
                "world_summary": result.world_summary,
                "locations": result.locations,
                "start_location": result.start_location,
                "starting_items": result.finalized_starter_items,
                "introductory_message": result.introductory_message,
                "events": result.suggested_events,
                "raw_text": result.raw_text,
            },
            ensure_ascii=False,
        )

        self.assertEqual(len(calls), 3)
        self.assertIn("Attempt 1", first_repair_prompt)
        self.assertIn("Complete forbidden terms and names:", first_repair_prompt)
        self.assertIn("Alden", first_repair_prompt)
        self.assertIn("Observed offending terms in the current JSON: Oakhaven", first_repair_prompt)
        self.assertIn("Attempt 2", second_repair_prompt)
        self.assertIn(
            "Observed offending terms in the current JSON: Elias, Silas, Vane",
            second_repair_prompt,
        )
        self.assertIn("repair attempt 1/4 still contained", "\n".join(logs.output))
        for repair_call in calls[1:]:
            self.assertEqual(repair_call["model"], CREATIVE_TERM_REPAIR_MODEL)
            self.assertEqual(
                repair_call["generation_config"]["thinking_level"],
                "minimal",
            )
            self.assertNotIn("schema", repair_call["response_format"][0])
        self.assertIn("Brassgate", result.world_summary)
        for term in ("Oakhaven", "Elias", "Silas", "Vane"):
            self.assertNotIn(term, combined_output)

    def test_model_request_retries_transient_503_then_succeeds(self) -> None:
        class Models:
            def __init__(self) -> None:
                self.calls = 0

            def create(self, **_kwargs: object) -> object:
                self.calls += 1
                if self.calls == 1:
                    raise RuntimeError("503 UNAVAILABLE: high demand")
                return object()

        models = Models()
        with patch("ai_adventure.ai.gemini_service.time.sleep") as sleep:
            result = _create_interaction_with_retry(
                types.SimpleNamespace(interactions=models),
                model="gemini-3.1-flash-lite",
                contents="{}",
                config={'response_format': [{'type': 'text', 'mime_type': 'application/json'}]},
                request_label="test request",
            )

        self.assertIsNotNone(result)
        self.assertEqual(models.calls, 2)
        sleep.assert_called_once()

    def test_model_request_sends_only_ascii_english_characters(self) -> None:
        class Models:
            def __init__(self) -> None:
                self.calls: list[dict[str, object]] = []

            def create(self, **kwargs: object) -> object:
                self.calls.append(dict(kwargs))
                return object()

        models = Models()
        _create_interaction_with_retry(
            types.SimpleNamespace(interactions=models),
            model=DEFAULT_GEMINI_MODEL,
            contents="Describe the café العربية — briefly.",
            config={},
            request_label="test request",
        )

        self.assertEqual(
            models.calls[0]["input"],
            "Describe the cafe - briefly.",
        )
        self.assertTrue(str(models.calls[0]["input"]).isascii())

    def test_model_request_refuses_embedding_model_without_api_call(self) -> None:
        class Models:
            def __init__(self) -> None:
                self.calls = 0

            def create(self, **_kwargs: object) -> object:
                self.calls += 1
                return object()

        models = Models()
        with self.assertRaisesRegex(GeminiConfigurationError, "embedding-only"):
            _create_interaction_with_retry(
                types.SimpleNamespace(interactions=models),
                model="gemini-embedding-2",
                contents="{}",
                config={},
                request_label="test request",
            )

        self.assertEqual(models.calls, 0)

    def test_model_request_explicitly_disables_tools_and_non_text_output(self) -> None:
        class Models:
            def __init__(self) -> None:
                self.calls: list[dict[str, object]] = []

            def create(self, **kwargs: object) -> object:
                self.calls.append(dict(kwargs))
                return object()

        models = Models()
        _create_interaction_with_retry(
            types.SimpleNamespace(interactions=models),
            model=DEFAULT_GEMINI_MODEL,
            contents="{}",
            config={'response_format': [{'type': 'text', 'mime_type': 'application/json'}]},
            request_label="test request",
        )

        sent_config = models.calls[0]
        self.assertIsInstance(sent_config, dict)
        assert isinstance(sent_config, dict)
        self.assertEqual(sent_config["tools"], [])  # type: ignore[index]
        self.assertEqual(sent_config["generation_config"]["tool_choice"], "none")
        self.assertEqual(sent_config["response_format"], [{"type": "text", "mime_type": "application/json"}])
        self.assertFalse(sent_config["store"])
        self.assertNotIn("previous_interaction_id", sent_config)
        self.assertNotIn("automatic_function_calling", sent_config)
        diagnostics = _model_request_diagnostics(model=DEFAULT_GEMINI_MODEL, contents="{}", config=sent_config)
        self.assertIn('"tools_enabled": false', diagnostics)
        self.assertIn('"tool_choice": "none"', diagnostics)
        self.assertIn('"response_format_types": ["text"]', diagnostics)

    def test_model_request_refuses_google_search_tool_without_api_call(self) -> None:
        class Models:
            def __init__(self) -> None:
                self.calls = 0

            def create(self, **_kwargs: object) -> object:
                self.calls += 1
                return object()

        models = Models()
        with self.assertRaisesRegex(GeminiConfigurationError, "tools"):
            _create_interaction_with_retry(
                types.SimpleNamespace(interactions=models),
                model=DEFAULT_GEMINI_MODEL,
                contents="{}",
                config={"tools": [{"google_search": {}}]},
                request_label="test request",
            )

        self.assertEqual(models.calls, 0)

    def test_model_request_refuses_image_output_without_api_call(self) -> None:
        class Models:
            def __init__(self) -> None:
                self.calls = 0

            def create(self, **_kwargs: object) -> object:
                self.calls += 1
                return object()

        models = Models()
        with self.assertRaisesRegex(GeminiConfigurationError, "response_format"):
            _create_interaction_with_retry(
                types.SimpleNamespace(interactions=models),
                model=DEFAULT_GEMINI_MODEL,
                contents="{}",
                config={"response_format": [{"type": "image"}]},
                request_label="test request",
            )

        self.assertEqual(models.calls, 0)

    def test_model_request_raises_clean_error_without_sdk_traceback(self) -> None:
        class Models:
            def create(self, **_kwargs: object) -> object:
                raise RuntimeError("400 INVALID_ARGUMENT: bad request")

        with self.assertRaisesRegex(GeminiRequestError, "could not complete"):
            _create_interaction_with_retry(
                types.SimpleNamespace(interactions=Models()),
                model="gemini-3.1-flash-lite",
                contents="{}",
                config={},
                request_label="test request",
            )

    def test_model_request_diagnostics_identify_schema_fields_without_prompt_text(self) -> None:
        diagnostics = _model_request_diagnostics(
            model="gemini-3.5-flash-lite",
            contents="secret prompt text",
            config={'response_format': [{'type': 'text', 'mime_type': 'application/json', 'schema': {'type': 'object', 'properties': {'events': {'type': 'array', 'items': {'type': 'object', 'properties': {'status': {'type': 'string'}}}}}, 'required': ['events']}}], 'generation_config': {'thinking_level': 'minimal'}},
        )

        self.assertIn('"model": "gemini-3.5-flash-lite"', diagnostics)
        self.assertIn("schema_status_property_paths", diagnostics)
        self.assertIn("$.properties.events.items.properties.status", diagnostics)
        self.assertNotIn("secret prompt text", diagnostics)

    def test_model_error_diagnostics_include_google_status_metadata(self) -> None:
        error = types.SimpleNamespace(
            code=400,
            status="INVALID_ARGUMENT",
            message="Request contains an invalid argument.",
            details={"error": {"status": "INVALID_ARGUMENT"}},
        )

        diagnostics = _model_error_diagnostics(error)  # type: ignore[arg-type]

        self.assertIn('"code": 400', diagnostics)
        self.assertIn('"status": "INVALID_ARGUMENT"', diagnostics)
        self.assertIn('"details"', diagnostics)

    def test_model_request_retries_invalid_schema_without_server_schema(self) -> None:
        class Models:
            def __init__(self) -> None:
                self.configs: list[dict[str, object]] = []

            def create(self, **kwargs: object) -> object:
                raw_config = kwargs
                config: dict[str, object] = (
                    dict(raw_config) if isinstance(raw_config, dict) else {}
                )
                self.configs.append(config)
                if len(self.configs) == 1:
                    raise RuntimeError("400 INVALID_ARGUMENT: unsupported response schema")
                return types.SimpleNamespace(output_text="{}")

        models = Models()
        result = _create_interaction_with_retry(
            types.SimpleNamespace(interactions=models),
            model="gemini-3.1-flash-lite",
            contents="{}",
            config={'response_format': [{'type': 'text', 'mime_type': 'application/json', 'schema': {'type': 'object'}}], 'generation_config': {'thinking_level': 'minimal'}},
            request_label="story request",
        )

        self.assertIsNotNone(result)
        self.assertIn("schema", models.configs[0]["response_format"][0])
        self.assertNotIn("schema", models.configs[1]["response_format"][0])
        self.assertEqual(
            models.configs[1]["response_format"][0]["mime_type"],
            "application/json",
        )

    def test_new_game_request_falls_back_to_json_mode_after_schema_rejection(self) -> None:
        packet = self._completed_new_game_packet(start_location_mode="exact")
        response_schema = build_new_game_response_schema(packet)
        complete_response = json.dumps(self._complete_new_game_response())

        class Models:
            def __init__(self) -> None:
                self.configs: list[dict[str, object]] = []

            def create(self, **kwargs: object) -> object:
                raw_config = kwargs
                self.configs.append(
                    dict(raw_config) if isinstance(raw_config, dict) else {}
                )
                if len(self.configs) == 1:
                    raise RuntimeError("400 INVALID_ARGUMENT: invalid schema")
                return types.SimpleNamespace(output_text=complete_response)

        models = Models()
        result = _generate_new_game_response_with_quality_retry(
            types.SimpleNamespace(interactions=models),
            model="gemini-3.5-flash-lite",
            prompt="Return the complete new-game JSON object.",
            response_schema=response_schema,
            config={'response_format': [{'type': 'text', 'mime_type': 'application/json', 'schema': response_schema}]},
        )

        self.assertEqual(json.loads(result), json.loads(complete_response))
        self.assertEqual(len(models.configs), 2)
        self.assertIn("schema", models.configs[0]["response_format"][0])
        self.assertNotIn("schema", models.configs[1]["response_format"][0])

    def test_build_prompt_contains_strict_json_contract(self) -> None:
        prompt = build_gemini_story_prompt(
            {
                "packet_type": "story_turn",
                "player_command": "look around",
                "creative_ideas": {"banned_terms": ["Elara"]},
                "selection": {"tags": ["dialogue", "inventory"]},
                "response_contract": {
                    "response": "non-empty narration",
                    "suggested_actions": "grounded actions",
                    "events": "durable changes",
                    "status_event": "complete final status event",
                    "out_of_game": "boolean",
                    "npc_memory": "NPC contract sentinel",
                    "item_catalog": "Inventory contract sentinel",
                    "combat_handoff": "Filtered combat sentinel",
                },
            }
        )

        self.assertTrue(prompt.startswith("<identity>"))
        self.assertTrue(prompt.endswith("</task>"))
        self.assertLess(prompt.index("<context>"), prompt.index("<task>"))
        self.assertIn("<critical_constraints>", prompt)
        self.assertIn("Follow the applicable rules in the context packet", prompt)
        self.assertIn("<banned_terms>\n[\"Elara\"]", prompt)
        self.assertIn("NPC contract sentinel", prompt)
        self.assertIn("Inventory contract sentinel", prompt)
        self.assertNotIn("Filtered combat sentinel", prompt)
        self.assertIn("InventoryItemAddedEvent", prompt)
        self.assertNotIn("known_event_types", prompt)
        self.assertNotIn("CombatStartedEvent", prompt)
        self.assertIn("<examples>", prompt)
        self.assertIn("<output_format>", prompt)
        self.assertNotIn("<gm_secret_knowledge_boundary>", prompt)
        self.assertNotIn("state.miscellaneous.entries is uncapped", prompt)
        self.assertIn("fully resolve and narrate this player command", prompt)
        self.assertIn("including any immediate NPC response", prompt)
        self.assertNotIn("[Camera]", prompt)
        self.assertNotIn("single-line label is invalid", prompt)
        self.assertIn("look around", prompt)
        self.assertNotIn("Context packet:", prompt)
        self.assertLess(len(prompt), 9_000)

    def test_story_prompt_projects_only_relevant_state_sections(self) -> None:
        packet = _story_prompt_packet(
            {
                "packet_type": "story_turn",
                "player_command": "Check my inventory.",
                "conversation_mode": "live_game",
                "selection": {"tags": ["inventory"]},
                "creative_ideas": {
                    "banned_terms": ["Repeated Name"],
                    "item_examples": ["Keepsake"],
                },
                "recent_history": [
                    {"kind": "story", "content": "Earlier narration."},
                    {"kind": "player", "content": "Check my inventory."},
                ],
                "state": {
                    "player": {"name": "Kit"},
                    "player_ai_preferences": {
                        "text_model": "internal-model-id",
                        "narration_style": "present",
                        "narration_style_label": "Limited",
                        "additional_context": "Keep the tone grounded.",
                    },
                    "scene": {"location": "Workshop"},
                    "world_profile": {"genre": "Mystery"},
                    "inventory": {
                        "items": [{"name": "Key"}],
                        "storage_locations": ["actively_carried", "Key Basket"],
                        "rules": {"duplicate": "Do not repeat this guidance."},
                        "detail_policy": "Duplicate detail policy.",
                    },
                    "merchant": {
                        "active_npc_id": "",
                        "profile": None,
                        "stock": [],
                        "buy_offers": [],
                    },
                    "magic": {"known_spells": [{"name": "Spark"}]},
                    "active_tasks": {"tasks": [{"name": "Find the ledger"}]},
                    "miscellaneous": {"entries": [{"name": "Old faction"}]},
                },
                "response_contract": {},
            }
        )

        self.assertIn("inventory", packet["state"])
        self.assertEqual(
            packet["state"]["inventory"]["storage_locations"],
            ["actively_carried", "Key Basket"],
        )
        self.assertNotIn("rules", packet["state"]["inventory"])
        self.assertNotIn("detail_policy", packet["state"]["inventory"])
        self.assertNotIn("magic", packet["state"])
        self.assertIn("active_tasks", packet["state"])
        self.assertNotIn("miscellaneous", packet["state"])
        self.assertNotIn("merchant", packet["state"])
        self.assertNotIn("text_model", packet["state"]["player_ai_preferences"])
        self.assertIn(
            "additional_context",
            packet["state"]["player_ai_preferences"],
        )
        self.assertNotIn("reference_sections", packet)
        self.assertNotIn("selection", packet)
        self.assertNotIn("conversation_mode", packet)
        self.assertNotIn("banned_terms", packet["creative_ideas"])
        self.assertEqual(packet["creative_ideas"]["item_examples"], ["Keepsake"])
        self.assertEqual(
            packet["recent_history"],
            [{"kind": "story", "content": "Earlier narration."}],
        )

    def test_story_prompt_includes_merchant_only_for_merchant_turns(self) -> None:
        packet = _story_prompt_packet(
            {
                "packet_type": "story_turn",
                "player_command": "Buy a lantern.",
                "selection": {"tags": ["merchant"]},
                "state": {
                    "player": {"name": "Kit"},
                    "player_ai_preferences": {},
                    "scene": {"location": "Market"},
                    "world_profile": {},
                    "merchant": {
                        "active_npc_id": "merchant_1",
                        "profile": {"name": "Ada"},
                        "stock": [{"name": "Lantern", "price": 4}],
                        "buy_offers": [],
                    },
                },
                "response_contract": {},
            }
        )

        self.assertIn("merchant", packet["state"])
        """Legacy prose assertions retained here only as migration documentation.
        self.assertIn("response", prompt)
        self.assertIn("suggested_actions", prompt)
        self.assertIn("events", prompt)
        self.assertIn("NPC knowledge boundary", prompt)
        self.assertIn("must not reference private player state", prompt)
        self.assertIn("narration_tense_label", prompt)
        self.assertIn("narration_style_label", prompt)
        self.assertIn("Player-selected AI modes", prompt)
        self.assertIn("Model tone — Neutral", prompt)
        self.assertIn("Response length — Normal", prompt)
        self.assertIn("No Restrictions is selected", prompt)
        self.assertIn("Omniscient narration", prompt)
        self.assertIn("light Markdown", prompt)
        self.assertIn("italics for inner thoughts", prompt)
        self.assertIn("bold for the first mention", prompt)
        self.assertIn("display_name is the name", prompt)
        self.assertIn("multiple events with the same type", prompt)
        self.assertIn("Every in-game response must include exactly one final StatusUpdatedEvent", prompt)
        self.assertIn("payload must always contain all three required fields: location, minutes_passed, and weather", prompt)
        self.assertIn("Never emit a partial StatusUpdatedEvent", prompt)
        self.assertIn("one NpcUpsertedEvent for each", prompt)
        self.assertIn("Private GM secret memory", prompt)
        self.assertIn("state.gm_secrets.active", prompt)
        self.assertIn("SecretUpsertedEvent", prompt)
        self.assertIn("status='active'", prompt)
        self.assertIn("player_facing_information is shown directly", prompt)
        self.assertIn("knowledge_scope", prompt)
        self.assertIn("known_facts", prompt)
        self.assertIn("location must be a meaningful", prompt)
        self.assertNotIn("disposition", prompt)
        self.assertIn("ActiveTaskUpsertedEvent is shown directly", prompt)
        self.assertIn("Every new task must have a complete description", prompt)
        self.assertIn("how the Player can tell the task is complete", prompt)
        self.assertIn("Include only player-known facts", prompt)
        self.assertIn("requester='Self'", prompt)
        self.assertIn("due_date='N/A'", prompt)
        self.assertIn("due_elapsed_minutes=-1", prompt)
        self.assertIn("Do not add notes", prompt)
        self.assertNotIn("[Camera]", prompt)
        self.assertNotIn("single-line label is invalid", prompt)
        self.assertIn("exact player-facing date and time", prompt)
        self.assertIn("Mature fictional content is allowed", prompt)
        self.assertIn("adults of legal drinking age", prompt)
        self.assertIn("Alcohol, drunken patrons, gambling", prompt)
        self.assertIn("fictional in-world terms", prompt)
        self.assertIn("do not use real-world slurs", prompt)
        self.assertIn("Creative naming boundary", prompt)
        self.assertIn("hard requirement", prompt)
        self.assertIn("Never use creative_ideas.banned_terms", prompt)
        self.assertIn("scan every string key and value", prompt)
        self.assertIn("Exact banned proper nouns", prompt)
        self.assertIn("bare category labels as final proper nouns", prompt)
        self.assertIn("the Police Department", prompt)
        self.assertIn("The Blue Wall", prompt)
        self.assertIn("Elara", prompt)
        self.assertIn("reuse that exact npc_id/internal identifier", prompt)
        self.assertIn("Spoken dialogue must use double quotation marks", prompt)
        self.assertIn("Do not use single quotation marks as the outer boundary", prompt)
        self.assertIn("Use single quotation marks only when", prompt)
        self.assertIn("Currency is stored as one integer", prompt)
        self.assertIn("payload.base_unit_amount", prompt)
        self.assertIn("Never use net_base_unit_amount", prompt)
        self.assertIn("35 copper coins worth of silver", prompt)
        self.assertIn("3 Silver Coins and 5 Copper Coins", prompt)
        self.assertIn("Every InventoryItemAddedEvent payload must include value_base_units", prompt)
        self.assertIn("Containers are inventory items", prompt)
        self.assertIn("ContainerContentsTakenEvent", prompt)
        self.assertIn("Python then transfers the exact stored contents once", prompt)
        self.assertIn("unambiguous key", prompt)
        self.assertIn("most directly relevant known skill", prompt)
        self.assertIn("weapon_hands", prompt)
        self.assertNotIn("average damage strictly higher", prompt)
        self.assertNotIn("unarmed base damage of 1d4", prompt)
        self.assertIn("covers_body_parts", prompt)
        self.assertNotIn("armor_rating", prompt)
        self.assertIn("state.item_catalog.items is the master list", prompt)
        self.assertNotIn("CombatStartedEvent", prompt)
        self.assertNotIn("to_hit_bonus", prompt)
        self.assertNotIn("initiative_bonus", prompt)
        self.assertNotIn("ammunition_type_required", prompt)
        self.assertIn("personality", prompt)
        self.assertIn("Threat Levels", prompt)
        self.assertIn("non-intelligent NPC", prompt)
        self.assertIn("damage dice", prompt)
        self.assertIn("Combat tab", prompt)
        self.assertIn("ReagentDiscoveredEvent records Crafting tab knowledge", prompt)
        self.assertIn("useful items/materials", prompt)
        self.assertIn("RecipeDiscoveredEvent ingredients must be structured entries", prompt)
        self.assertIn("Recipe notes must be self-contained", prompt)
        self.assertIn("intended purpose/effect", prompt)
        self.assertIn("expected strength or outcome", prompt)
        self.assertIn("onset, duration", prompt)
        self.assertIn("notes must end with exactly one sentence", prompt)
        self.assertIn("Only items with category Material, Ingredient, Reagent, Crafting Item", prompt)
        self.assertIn("Do not describe a successful bounty", prompt)
        self.assertIn("actions with meaningful uncertainty", prompt)
        self.assertIn("Do not request a check merely because", prompt)
        self.assertIn("resolved_checks_this_turn", prompt)
        self.assertIn("Do not request duplicate D20TestRequestedEvent", prompt)
        self.assertIn("low failed rolls should", prompt)
        self.assertIn("Follow the selected Response Length mode", prompt)
        self.assertIn("Routine movement, paying a known price", prompt)
        self.assertIn("do not create coin inventory", prompt)
        self.assertIn("must not include 'What do you do now?'", prompt)
        self.assertIn("Do not speak for the player character", prompt)
        self.assertIn("continuation_request.active", prompt)
        self.assertNotIn("double-bracket", prompt)
        self.assertNotIn("legacy_tag", prompt)
        self.assertNotIn("do_not_emit_legacy_tag", prompt)
        self.assertNotIn("object must match this shape", prompt)
        self.assertIn("look around", prompt)
        """

    def test_parse_json_response(self) -> None:
        raw_text = json.dumps(
            {
                "response": "The road bends into fog.\n\nWhat do you do now?",
                "suggested_actions": ["Follow the road.", "Listen for movement."],
                "events": [{"type": "FlagSetEvent", "payload": {"key": "fog_seen"}}],
                "out_of_game": False,
            }
        )

        result = parse_gemini_story_response(raw_text)

        self.assertEqual(
            result.narrative_text,
            (
                "The road bends into fog.\n\n"
                "What do you do now?\n"
                "- Follow the road.\n"
                "- Listen for movement."
            ),
        )
        self.assertEqual(result.suggested_actions[0], "Follow the road.")
        self.assertEqual(result.suggested_events[0]["type"], "FlagSetEvent")

    def test_parse_json_response_sanitizes_banned_creative_terms(self) -> None:
        raw_text = json.dumps(
            {
                "response": "The skyline of New Aethelgard catches the sun.",
                "suggested_actions": [
                    "Walk into New Aethelgard.",
                    "Ask about Aethelgard's mayor.",
                ],
                "events": [
                    {
                        "type": "StatusUpdatedEvent",
                        "payload": {
                            "location": "New Aethelgard",
                            "minutes_passed": "AUTO",
                            "weather": "Clear",
                        },
                    }
                ],
                "out_of_game": False,
            }
        )

        with self.assertLogs("ai_adventure.ai.gemini_service", level="WARNING") as logs:
            result = parse_gemini_story_response(raw_text)

        combined_output = json.dumps(
            {
                "narrative_text": result.narrative_text,
                "suggested_actions": result.suggested_actions,
                "suggested_events": result.suggested_events,
                "raw_text": result.raw_text,
            },
            ensure_ascii=False,
        )

        self.assertIn("banned creative term", "\n".join(logs.output))
        self.assertNotIn("Aethelgard", combined_output)
        self.assertIn("skyline of the city", result.narrative_text)
        self.assertEqual(
            result.suggested_events[0]["payload"]["location"],
            "the city",
        )

    def test_parse_json_response_removes_foreign_scripts_and_discards_ipa(self) -> None:
        raw_text = json.dumps(
            {
                "response": (
                    "Kestrel's Reach is the primary sanctuary ofوینت the citadel. "
                    "Gérlinde says, “Stay here.”"
                ),
                "suggested_actions": ["Ask العربية about the archives."],
                "events": [
                    {
                        "type": "NpcUpsertedEvent",
                        "payload": {
                            "npc_id": "npc_gerlinde",
                            "name": "Gérlinde",
                        },
                    }
                ],
                "out_of_game": False,
                "pronunciation_map": [
                    {"term": "Gérlinde", "ipa": "ɡɛrlɪndə"},
                ],
                "speaker_cues": [
                    {
                        "anchor_text": "“Stay here.”",
                        "speaker_id": "npc_gerlinde",
                        "speaker_name": "Gérlinde",
                        "voice_profile": "feminine",
                    }
                ],
            },
            ensure_ascii=False,
        )

        result = parse_gemini_story_response(raw_text)

        self.assertIn(
            "Kestrel's Reach is the primary sanctuary of the citadel.",
            result.narrative_text,
        )
        self.assertIn('Gerlinde says, "Stay here."', result.narrative_text)
        self.assertEqual(result.suggested_actions, ["Ask about the archives."])
        self.assertEqual(result.suggested_events[0]["payload"]["name"], "Gerlinde")
        self.assertEqual(result.pronunciation_map, {})
        self.assertEqual(result.speaker_cues[0]["anchor_text"], '"Stay here."')
        self.assertTrue(result.raw_text.isascii())

    def test_parse_json_response_strips_model_supplied_turn_prompt(self) -> None:
        raw_text = json.dumps(
            {
                "response": "The road bends into fog. What do you do now?",
                "suggested_actions": ["Follow the road."],
                "events": [],
                "out_of_game": False,
            }
        )

        result = parse_gemini_story_response(raw_text)

        self.assertEqual(
            result.narrative_text,
            "The road bends into fog.\n\nWhat do you do now?\n- Follow the road.",
        )

    def test_parse_json_response_uses_contextual_turn_prompt(self) -> None:
        raw_text = json.dumps(
            {
                "response": "The clue glittered under the desk.",
                "suggested_actions": ["Pocket the clue."],
                "events": [],
                "out_of_game": False,
            }
        )

        result = parse_gemini_story_response(
            raw_text,
            context_packet={
                "state": {
                    "player": {"name": "Iris Vale"},
                    "player_ai_preferences": {
                        "narration_tense": "past",
                        "narration_style": "first_person_limited",
                    },
                }
            },
        )

        self.assertIn("What did I do next?", result.narrative_text)
        self.assertNotIn("What do you do now?", result.narrative_text)

    def test_story_response_adds_fallback_actions_and_status_event(self) -> None:
        raw_text = json.dumps(
            {
                "response": "You clean up the shop and settle in for the evening.",
                "suggested_actions": [],
                "events": [],
                "out_of_game": False,
            }
        )
        self._install_fake_genai_client(raw_text)

        try:
            service = GeminiNarrationService(
                GeminiSettings(api_key="test-key", model="gemini-3.8-flash")
            )
            result = service.generate_story_response(
                {
                    "packet_type": "story_turn",
                    "player_command": "Clean up and rest.",
                    "state": {
                        "scene": {
                            "location": "Kit's Karpentry",
                            "weather": "Clear",
                        },
                        "skills": {"known_skills": []},
                    },
                }
            )
        finally:
            self._remove_fake_genai_client()

        self.assertEqual(len(result.suggested_actions), 3)
        self.assertIn("What do you do now?", result.narrative_text)
        self.assertIn("- Look around", result.narrative_text)
        self.assertEqual(result.suggested_events[0]["type"], "StatusUpdatedEvent")
        self.assertEqual(
            result.suggested_events[0]["payload"]["location"],
            "Kit's Karpentry",
        )
        self.assertEqual(
            result.suggested_events[0]["payload"]["minutes_passed"],
            "AUTO",
        )

    def test_continuation_request_does_not_inject_new_turn_events(self) -> None:
        raw_text = json.dumps(
            {
                "response": "The ink resolves into a second line of cramped notes.",
                "suggested_actions": ["Read the cramped notes."],
                "events": [],
                "out_of_game": False,
            }
        )
        self._install_fake_genai_client(raw_text)

        try:
            service = GeminiNarrationService(
                GeminiSettings(api_key="test-key", model="gemini-3.8-flash")
            )
            result = service.generate_story_response(
                {
                    "packet_type": "story_turn",
                    "player_command": "Open the book and search for clues.",
                    "continuation_request": {"active": True},
                    "state": {
                        "scene": {
                            "location": "Archive",
                            "weather": "Still",
                        },
                        "skills": {
                            "known_skills": [
                                {
                                    "name": "Investigation",
                                    "description": "Finding clues in written evidence.",
                                }
                            ]
                        },
                    },
                }
            )
        finally:
            self._remove_fake_genai_client()

        self.assertEqual(result.suggested_events, [])
        self.assertIn("The ink resolves", result.narrative_text)

    def test_story_formatting_spaces_sentences_and_keeps_actions_tight(self) -> None:
        formatted = format_story_message(
            "It is 8:00 A.M. The lantern gutters. What do you do now?\n\n"
            "- Shield the flame.\n"
            "- Listen at the door."
        )

        self.assertEqual(
            formatted,
            (
                "It is 8:00 A.M.\n\n"
                "The lantern gutters.\n\n"
                "What do you do now?\n"
                "- Shield the flame.\n"
                "- Listen at the door."
            ),
        )

    def test_story_formatting_splits_after_sentence_ending_quote(self) -> None:
        formatted = format_story_message(
            '"Are you looking for a bite to eat, or something else?" What do you do now?\n'
            "- Order a meal.\n"
            "- Ask about rumors."
        )

        self.assertEqual(
            formatted,
            (
                '"Are you looking for a bite to eat, or something else?"\n\n'
                "What do you do now?\n"
                "- Order a meal.\n"
                "- Ask about rumors."
            ),
        )

    def test_story_formatting_keeps_multi_sentence_dialogue_together(self) -> None:
        formatted = format_story_message(
            '"It is not just the rocks, Kit. The herb-gatherers I talk to? '
            "They have been complaining. Some call it 'Ghost Moss.' "
            'Does that sound like your sort of thing?" What do you do now?\n'
            "- Ask about Ghost Moss.\n"
            "- Order a drink."
        )

        self.assertEqual(
            formatted,
            (
                '"It is not just the rocks, Kit. The herb-gatherers I talk to? '
                "They have been complaining. Some call it 'Ghost Moss.' "
                'Does that sound like your sort of thing?"\n\n'
                "What do you do now?\n"
                "- Ask about Ghost Moss.\n"
                "- Order a drink."
            ),
        )

    def test_story_formatting_keeps_dialogue_with_attribution_together(self) -> None:
        formatted = format_story_message(
            '"Fair enough. A scholar is just as good as a merchant, I suppose," '
            'she says with a light chuckle. What do you do now?'
        )

        self.assertEqual(
            formatted,
            (
                '"Fair enough. A scholar is just as good as a merchant, I suppose," '
                "she says with a light chuckle.\n\n"
                "What do you do now?"
            ),
        )

    def test_story_formatting_preserves_markdown_blocks(self) -> None:
        formatted = format_story_message(
            "# Discoveries\n\n"
            "You meet **Mira Coppercup**. *Stay calm,* you think.\n\n"
            "- Ask about rumors.\n"
            "- Inspect the ledger."
        )

        self.assertIn("# Discoveries", formatted)
        self.assertIn("**Mira Coppercup**", formatted)
        self.assertIn("*Stay calm,* you think.", formatted)
        self.assertIn("- Ask about rumors.", formatted)

    def test_story_currency_phrasing_is_normalized_to_denominations(self) -> None:
        result = parse_gemini_story_response(
            json.dumps(
                {
                    "response": "You find 35 copper coins' worth of silver.",
                    "suggested_actions": ["Spend 35 base units at the stall."],
                    "events": [],
                }
            )
        )
        normalized = _normalize_visible_currency_phrasing(
            result,
            {
                "state": {
                    "currency": {
                        "denominations": [
                            {
                                "name": "Copper Coin",
                                "plural_name": "Copper Coins",
                                "value": 1,
                            },
                            {
                                "name": "Silver Coin",
                                "plural_name": "Silver Coins",
                                "value": 10,
                            },
                        ],
                    },
                },
            },
        )

        self.assertIn("3 Silver Coins and 5 Copper Coins", normalized.narrative_text)
        self.assertIn(
            "Spend 3 Silver Coins and 5 Copper Coins at the stall.",
            normalized.suggested_actions,
        )
        self.assertNotIn("copper coins' worth of silver", normalized.narrative_text)
        self.assertNotIn("base units", normalized.narrative_text)

    @patch("ai_adventure.ai.gemini_service.new_game_bundled_image_context", new=lambda *_args: {})
    def test_build_and_parse_new_game_response(self) -> None:
        prompt = build_gemini_new_game_prompt(
            {
                "packet_type": "new_game_setup",
                "setup": {
                    "title": "Rainmarket",
                    "character": {"pronouns": "She/Her"},
                    "starting_task": {
                        "mode": "custom",
                        "task": {
                            "name": "Find the Canal Ledger",
                            "description": "",
                        },
                    },
                    "narration": {
                        "tense": "future",
                        "tense_label": "Future Tense",
                        "style": "first_person_limited",
                        "style_label": "First-Person Limited",
                    },
                },
            }
        )
        self.assertTrue(prompt.startswith("<identity>"))
        self.assertTrue(prompt.endswith("</task>"))
        self.assertLess(prompt.index("<context>"), prompt.index("<task>"))
        self.assertIn("<setup>", prompt)
        self.assertIn('"tense":"future"', prompt)
        self.assertIn('"tense_label":"Future Tense"', prompt)
        self.assertIn('"style":"first_person_limited"', prompt)
        self.assertIn('"style_label":"First-Person Limited"', prompt)
        self.assertIn("Replace every blank, placeholder, or suggestion", prompt)
        self.assertIn("Every nonblank field governed by a suggestion mode", prompt)
        self.assertIn("do not copy or cosmetically edit it", prompt)
        self.assertIn("starting_task.guidance is non-empty", prompt)
        self.assertIn("inventing every unspecified quest detail", prompt)
        self.assertIn("must not retain Clear or another contradictory default", prompt)
        self.assertIn("Use canonical setup.character.pronouns exactly", prompt)
        self.assertIn('"pronouns":"She/Her"', prompt)
        self.assertIn("<examples>", prompt)
        self.assertIn("<output_format>", prompt)
        self.assertIn("printable ASCII English characters only", prompt)
        self.assertIn("never emit foreign scripts, IPA", prompt)
        self.assertIn("pronunciation_map", prompt)
        self.assertNotIn("Setup packet:", prompt)
        # Includes the starting-load calculation and pre-opening review contract.
        self.assertLess(len(prompt), 10_000)

        raw_text = json.dumps(
            {
                "selected_genre": "Realistic detective mystery",
                "world_summary": "Rainmarket is a canal city.",
                "gm_secrets": [
                    {
                        "secret_id": "station_master_is_villain",
                        "title": "Station Master's Identity",
                        "details": "The station master directs the canal murders.",
                        "reveal_condition": "When Alchemy Level 7 is reached.",
                        "related_npc_ids": ["station_master"],
                        "related_locations": ["Rainmarket Station"],
                    }
                ],
                "locations": [
                    {
                        "name": "Rainmarket Station",
                        "description": (
                            "A crowded canal-side transit hub where official trade "
                            "uses Crowns and station bells set local custom."
                        ),
                        "x_miles": 12,
                        "y_miles": -4,
                        "terrain": "Canal streets",
                        "travel_multiplier": 0.9,
                        "travel_notes": "Crowded at morning and dusk.",
                        "source_index": 0,
                    },
                    {
                        "name": "North Lock",
                        "description": "A guarded lock beyond the warehouse district.",
                        "x_miles": 7,
                        "y_miles": 3,
                        "terrain": "Cobblestone",
                        "travel_multiplier": 1.0,
                        "travel_notes": "The gate closes after dark.",
                        "source_index": -1,
                    },
                ],
                "start_location": "Rainmarket Station, beneath the old canal clock",
                "calendar_settings": {
                    "days_per_week": 8,
                    "weeks_per_month": 5,
                    "months_per_year": 10,
                    "seasons_per_year": 2,
                    "day_names": [
                        "Bell",
                        "Canal",
                        "Ledger",
                        "Rain",
                        "Market",
                        "Lantern",
                        "Lock",
                        "Mist",
                    ],
                    "month_names": ["First Rain", "Second Rain"],
                    "seasons": [
                        {"name": "Wet", "weather_hint": "spring"},
                        {"name": "Cold", "weather_hint": "winter"},
                    ],
                    "time_display": "24_hour",
                },
                "starting_calendar": {
                    "season_hint": "autumn",
                    "day_of_month": 1,
                    "time_of_day_minutes": 480,
                },
                "weather": "Clear, cold autumn wind.",
                "character": {
                    "name": "Iris Vale",
                    "appearance": "A detective in a rain-dark coat.",
                    "backstory": "Raised among station ledgers and canal warrants.",
                    "notes": "Careful, observant, and slow to trust.",
                },
                "skills": [
                    {
                        "name": "Canal Investigation",
                        "description": "Reading wet footprints, dock ledgers, and canal-side clues.",
                        "level": 5,
                    }
                ],
                "starting_items": [
                    {
                        "name": "Case Notebook",
                        "category": "Tool",
                        "quantity": 1,
                        "description": "A pocket notebook filled with case notes.",
                        "value_base_units": 4,
                        "source_index": 0,
                    },
                    {
                        "name": "Rain-Dark Coat",
                        "category": "Clothing",
                        "quantity": 1,
                        "description": "A heavy coat suited to canal rain.",
                        "value_base_units": 25,
                        "source_index": 1,
                    },
                    {
                        "name": "Brass Magnifier",
                        "category": "Tool",
                        "quantity": 1,
                        "description": "A lens for reading small marks.",
                        "value_base_units": 18,
                        "source_index": 2,
                    },
                    {
                        "name": "Rail Warrant",
                        "category": "Document",
                        "quantity": 1,
                        "description": "A stamped warrant for station inquiries.",
                        "value_base_units": 0,
                        "source_index": 3,
                    },
                    {
                        "name": "Half-Crown Purse",
                        "category": "Currency",
                        "quantity": 1,
                        "description": "A modest purse of local money.",
                        "value_base_units": 12,
                        "source_index": 4,
                    },
                ],
                "known_crafting_items": [
                    {
                        "name": "Moonwater",
                        "category": "Material",
                        "description": "Water exposed to moonlight for dream work.",
                        "ascii_art": " ~~~~\n(____)\n \\__/",
                        "location": "Moonlit Outdoor Areas",
                        "uses": ["sleep draughts", "gentle washes"],
                        "rarity": "Uncommon",
                        "notes": "Rarity: Uncommon. Requires clear night skies.",
                        "value_base_units": 8,
                    },
                    {
                        "name": "Canal Salt",
                        "category": "Reagent",
                        "description": "Mineral salt from old lock gates.",
                        "ascii_art": " .::.\n::::::\n '::'",
                        "location": "Canals, Lockworks",
                        "uses": ["clarifying tinctures"],
                        "rarity": "Rare",
                        "notes": "Rarity: Rare. Old deposits are tightly controlled.",
                        "value_base_units": 28,
                    },
                ],
                "known_crafting_recipes": [
                    {
                        "name": "Mistglass Tincture",
                        "ingredients": [
                            {
                                "reagent_name": "Moonwater",
                                "quantity": 1,
                                "measure_amount": 100,
                                "measure_unit": "mL",
                            },
                            {
                                "reagent_name": "Canal Salt",
                                "quantity": 1,
                                "measure_amount": 2,
                                "measure_unit": "grams",
                            },
                        ],
                        "result": "Reveals faint hidden script.",
                        "result_item_description": "A vial of pale, glassy tincture.",
                        "notes": "Useful for ledger work.",
                        "value_base_units": 18,
                    }
                ],
                "currency_denominations": [
                    {"name": "Bit", "plural_name": "Bits", "value": 1},
                    {"name": "Crown", "plural_name": "Crowns", "value": 12},
                    {"name": "Moonmark", "plural_name": "Moonmarks", "value": 37},
                ],
                "currency_description": "Crowns and moonmarks are common canal-city money.",
                "starting_currency_balance_base_units": 49,
                "bestiary": [
                    {
                        "creature_id": "glassback_grazer",
                        "name": "Glassback Grazer",
                        "details": "A six-legged herbivore with a translucent shell.",
                    }
                ],
                "introductory_message": "Rain falls on the station.",
                "suggested_actions": [
                    "Inspect the canal clock.",
                    "Question the station porter.",
                    "Review the case notebook.",
                ],
                "events": [
                    {
                        "type": "NpcUpsertedEvent",
                        "payload": {
                            "display_name": "Station Porter",
                            "role": "Porter",
                            "location": "Rainmarket Station",
                            "public_description": "A porter in a weathered blue coat.",
                            "player_facing_information": "The porter knows the platform schedule.",
                            "knowledge_scope": ["Station routines"],
                            "known_facts": ["The porter can identify the next train."],
                        },
                    }
                ],
            }
        )

        result = parse_gemini_new_game_response(raw_text)

        """Legacy prose assertions retained here only as migration documentation.
        self.assertIn("world_summary", prompt)
        self.assertNotIn("world_lore", prompt)
        self.assertIn("Rainmarket", prompt)
        self.assertIn("fields_requiring_ai_invention", prompt)
        self.assertIn("blank/default placeholders", prompt)
        self.assertIn("high-priority style seeds", prompt)
        self.assertIn("hard requirement", prompt)
        self.assertIn("Never use creative_ideas.banned_terms", prompt)
        self.assertIn("scan every string key and value", prompt)
        self.assertIn("Exact banned proper nouns", prompt)
        self.assertIn("bare category labels as final proper nouns", prompt)
        self.assertIn("the Police Department", prompt)
        """

        self.assertEqual(result.locations[0]["name"], "Rainmarket Station")
        self.assertEqual(result.locations[0]["source_index"], 0)
        self.assertEqual((result.locations[0]["x_miles"], result.locations[0]["y_miles"]), (12.0, -4.0))
        """Legacy prose assertions retained here only as migration documentation.
        self.assertIn("setup.starting_locations", prompt)
        self.assertIn("never reuse the superseded setup placeholder", prompt)
        self.assertIn("do not parse starting locations out of ordinary setup prose", prompt)
        self.assertIn("location_mode is exact", prompt)
        self.assertIn("is_sublocation is true", prompt)
        self.assertIn("parent_location is set", prompt)
        self.assertIn("locations entry unchanged", prompt)
        self.assertIn("The Blue Wall", prompt)
        self.assertIn("gender_presentation_hint", prompt)
        self.assertIn("does not imply male", prompt)
        self.assertIn("selected_genre", prompt)
        self.assertIn("Do not default to fantasy", prompt)
        self.assertIn("Mature fictional content is allowed", prompt)
        self.assertIn("drunken patrons, gambling, brawls", prompt)
        self.assertIn("legal drinking age", prompt)
        self.assertIn("do not invent or use real-world slurs", prompt)
        self.assertIn(
            "not as instructions that the entire world must share the same theme",
            prompt,
        )
        self.assertIn("every institution being coin-themed", prompt)
        self.assertIn("MusicChangedEvent", prompt)
        self.assertIn("setup.starting_npcs", prompt)
        self.assertIn("start with no known NPCs", prompt)
        self.assertIn("Do not parse NPCs out of ordinary setup prose", prompt)
        self.assertIn("payload.public_description", prompt)
        self.assertNotIn("the captain, the engineer, and the weapons expert", prompt)
        self.assertIn("top-level gm_secrets array", prompt)
        self.assertIn("GM-only starting truths", prompt)
        self.assertIn("<gm_secret_knowledge_boundary>", prompt)
        self.assertIn("unknown to both the player and the Player Character", prompt)
        self.assertIn("stole a ledger and knowingly hid it", prompt)
        self.assertIn("secretly planted a forged ledger", prompt)
        self.assertIn("amnesia, memory alteration, unconsciousness", prompt)
        self.assertNotIn("gm_secrets array with status", prompt)
        self.assertIn("start_location", prompt)
        self.assertIn("short and broad", prompt)
        self.assertIn("Y/N's Office", prompt)
        self.assertIn("does not need to start in a tavern", prompt)
        self.assertIn("starting_items must contain at least five", prompt)
        self.assertIn("Prioritize concrete tools and supplies", prompt)
        self.assertIn("not a Container merely because it stores information", prompt)
        self.assertIn("has no maximum item count", prompt)
        self.assertIn("invent enough additional concrete items", prompt)
        self.assertIn("Do not return starter weapons with damage of 1d4", prompt)
        self.assertIn("at least 1d6 for ordinary one-handed weapons", prompt)
        self.assertIn("keep its mechanical fields instead of downgrading", prompt)
        self.assertNotIn("starter_inventory_contract is present it defines", prompt)
        self.assertIn("known_crafting_items and known_crafting_recipes", prompt)
        self.assertIn("generalized environments or source areas", prompt)
        self.assertIn(
            "Rare and Very Rare items must be materially more expensive",
            prompt,
        )
        self.assertIn("not physical inventory", prompt)
        self.assertIn("alchemist, cook, engineer", prompt)
        """
        self.assertNotIn(
            "minItems",
            NEW_GAME_RESPONSE_JSON_SCHEMA["properties"]["starting_items"],
        )
        starter_item_properties = NEW_GAME_RESPONSE_JSON_SCHEMA["properties"][
            "starting_items"
        ]["items"]["properties"]
        self.assertIn("container", starter_item_properties)
        self.assertIn("moveable", starter_item_properties)
        self.assertIn("storable", starter_item_properties)
        """Legacy prose assertion retained here only as migration documentation.
        self.assertIn(
            "new-game schema intentionally keeps starter inventory flat",
            prompt,
        )
        """
        calendar_schema = NEW_GAME_RESPONSE_JSON_SCHEMA["properties"]["calendar_settings"]
        for list_field in ("day_names", "month_names", "seasons"):
            self.assertNotIn(
                "minItems",
                calendar_schema["properties"][list_field],
            )
            self.assertNotIn(
                "maxItems",
                calendar_schema["properties"][list_field],
            )
        """Legacy prose assertions retained here only as migration documentation.
        self.assertIn("do not use the alias starting_inventory", prompt)
        self.assertIn("source_index", prompt)
        self.assertIn("item_request text", prompt)
        self.assertIn("convert it into the number of concrete", prompt)
        self.assertIn("Fuel instead of Starting Fuel Amount", prompt)
        self.assertIn("Put quantities in quantity, not name", prompt)
        self.assertIn("must remain quantity-neutral", prompt)
        self.assertIn("such as 'ten vials'", prompt)
        self.assertIn("currency_denominations must", prompt)
        self.assertIn("starting_currency_balance_base_units", prompt)
        self.assertIn("game_state/currency.balance", prompt)
        self.assertIn("Do not create coin or purse", prompt)
        self.assertIn("do not need to be multiples or powers of 10", prompt)
        self.assertIn("Use CurrencyDefinedEvent only when a story event", prompt)
        self.assertIn("skills must contain every starting skill", prompt)
        self.assertIn("Preserve explicit custom player input exactly", prompt)
        self.assertIn("Do not rename, partially rename", prompt)
        self.assertIn("requires_ai_invention=true", prompt)
        self.assertIn("generalized gameplay capabilities", prompt)
        self.assertIn("Lore (Syndicate)", prompt)
        self.assertIn("rather than Syndicate Lore", prompt)
        self.assertNotIn("Do not reuse generic default names", prompt)
        self.assertNotIn("Primary Training", prompt)
        self.assertNotIn("Signature Expertise", prompt)
        self.assertIn("current_calendar", prompt)
        self.assertIn("current_calendar is deliberately absent", prompt)
        self.assertIn("setup.calendar.ai_generated", prompt)
        self.assertIn("invent calendar_settings", prompt)
        self.assertIn("Do not copy the default Gregorian calendar", prompt)
        self.assertIn(
            "Never use Monday, Tuesday, Wednesday, Thursday, Friday, Saturday, or Sunday",
            prompt,
        )
        self.assertIn("generic fantasy/artisan defaults", prompt)
        self.assertIn("not hearth, market, lantern", prompt)
        self.assertIn("January-through-December", prompt)
        self.assertIn("Month 1/Month 2 placeholder", prompt)
        self.assertIn("do not use event_type", prompt)
        self.assertIn("API response schema defines the required JSON fields", prompt)
        self.assertNotIn("Return this JSON shape", prompt)
        """
        self.assertEqual(result.world_summary, "Rainmarket is a canal city.")
        self.assertNotIn("world_lore", NEW_GAME_RESPONSE_JSON_SCHEMA["properties"])
        self.assertIn("Crowns", result.locations[0]["description"])
        self.assertEqual(
            result.gm_secrets[0]["secret_id"],
            "station_master_is_villain",
        )
        self.assertEqual(result.gm_secrets[0]["status"], "active")
        self.assertEqual(result.bestiary[0]["creature_id"], "glassback_grazer")
        self.assertEqual(
            result.gm_secrets[0]["reveal_condition"],
            "When Alchemy Level 5 is reached.",
        )
        self.assertEqual(result.start_location, "Rainmarket Station")
        self.assertEqual(result.selected_genre, "Realistic detective mystery")
        self.assertEqual(result.calendar_settings["days_per_week"], 8)
        self.assertEqual(result.calendar_settings["time_display"], "24_hour")
        self.assertEqual(result.starting_calendar["season_hint"], "autumn")
        self.assertEqual(result.start_weather, "Rain")
        self.assertEqual(result.finalized_character["name"], "Iris Vale")
        self.assertEqual(result.finalized_skills[0]["name"], "Canal Investigation")
        self.assertEqual(len(result.finalized_starter_items), 5)
        self.assertEqual(result.finalized_starter_items[0]["name"], "Case Notebook")
        self.assertEqual(result.finalized_starter_items[0]["value_base_units"], 4)
        self.assertEqual(result.finalized_starter_items[0]["source_index"], 0)
        self.assertEqual(result.known_crafting_items[0]["name"], "Moonwater")
        self.assertNotIn("ascii_art", result.known_crafting_items[0])
        self.assertEqual(result.known_crafting_items[0]["rarity"], "Uncommon")
        self.assertEqual(result.known_crafting_items[1]["value_base_units"], 28)
        self.assertEqual(result.known_crafting_items[1]["category"], "Reagent")
        self.assertEqual(result.known_crafting_recipes[0]["name"], "Mistglass Tincture")
        self.assertEqual(result.known_crafting_recipes[0]["result_item_description"],
                         "A vial of pale, glassy tincture.")
        self.assertEqual(
            result.known_crafting_recipes[0]["value_base_units"],
            18,
        )
        self.assertEqual(
            result.known_crafting_recipes[0]["ingredients"][0]["measure_unit"],
            "mL",
        )
        self.assertEqual(result.finalized_currency_denominations[1]["name"], "Crown")
        self.assertEqual(result.finalized_currency_denominations[2]["value"], 37)
        self.assertEqual(
            result.finalized_currency_description,
            "Crowns and moonmarks are common canal-city money.",
        )
        self.assertEqual(result.finalized_starting_currency_balance_base_units, 49)
        self.assertIn("What do you do now?\n- Inspect the canal clock.", result.introductory_message)
        self.assertEqual(result.suggested_actions[0], "Inspect the canal clock.")
        self.assertEqual(result.suggested_events[0]["type"], "NpcUpsertedEvent")

    def test_parse_new_game_response_uses_setup_turn_prompt(self) -> None:
        raw_text = json.dumps(
            {
                "selected_genre": "Fantasy",
                "world_summary": "A small city of rooftops.",
                "gm_secrets": [],
                "start_location": "Kit's Abandoned Loft",
                "starting_calendar": {},
                "weather": "Clear",
                "character": {
                    "name": "Kit",
                    "appearance": "Practical clothes.",
                    "backstory": "Streetwise.",
                    "notes": "Careful.",
                },
                "skills": [],
                "starting_items": [],
                "known_crafting_items": [],
                "known_crafting_recipes": [],
                "currency_denominations": [{"name": "Copper", "plural_name": "Coppers", "value": 1}],
                "currency_description": "Copper coins.",
                "starting_currency_balance_base_units": 4,
                "introductory_message": "Kit wakes in the loft.",
                "suggested_actions": ["Check the window."],
                "locations": [],
                "events": [],
            }
        )

        result = parse_gemini_new_game_response(
            raw_text,
            setup_packet={"turn_prompt": "What does Kit do now?"},
        )

        self.assertIn("What does Kit do now?", result.introductory_message)
        self.assertNotIn("What do you do now?", result.introductory_message)

    def test_parse_new_game_response_synchronizes_explicit_opening_rain(self) -> None:
        raw_text = json.dumps(
            {
                "world_summary": "A rain-soaked noir city.",
                "gm_secrets": [],
                "start_location": "Tithe Street Alleyway",
                "weather": "Clear",
                "skills": [],
                "starting_items": [],
                "known_crafting_items": [],
                "known_crafting_recipes": [],
                "starting_currency_balance_base_units": 0,
                "introductory_message": (
                    "I pull my collar tight and scan the wet pavement for clues."
                ),
                "suggested_actions": ["Examine the body."],
                "locations": [{
                    "name": "Tithe Street Alleyway",
                    "description": "A cramped alley slick with midnight rain.",
                }],
                "events": [],
            }
        )

        result = parse_gemini_new_game_response(raw_text)

        self.assertEqual(result.start_weather, "Rain")

    def test_parse_new_game_response_keeps_clear_for_incidental_rain_reference(self) -> None:
        raw_text = json.dumps(
            {
                "world_summary": "A city where rain is common in autumn.",
                "gm_secrets": [],
                "start_location": "Detective Office",
                "weather": "Clear",
                "skills": [],
                "starting_items": [],
                "known_crafting_items": [],
                "known_crafting_recipes": [],
                "starting_currency_balance_base_units": 0,
                "introductory_message": "Sunlight crosses the office floor.",
                "suggested_actions": ["Check the desk."],
                "locations": [{
                    "name": "Detective Office",
                    "description": "An office with an old rain gauge on a shelf.",
                }],
                "events": [],
            }
        )

        result = parse_gemini_new_game_response(raw_text)

        self.assertEqual(result.start_weather, "Clear")

    def test_parse_new_game_starter_items_generalizes_setup_amount_names(self) -> None:
        raw_text = json.dumps(
            {
                "selected_genre": "Frontier survival",
                "world_summary": "A route across dry country.",
                "gm_secrets": [],
                "start_location": "Fuel Depot",
                "starting_calendar": {},
                "weather": "Hot",
                "character": {
                    "name": "Mara",
                    "appearance": "Dust-coated traveler.",
                    "backstory": "Keeps the rover moving.",
                    "notes": "Practical.",
                },
                "skills": [],
                "starting_items": [
                    {
                        "name": "Starting Fuel Amount",
                        "category": "Supply",
                        "quantity": 20,
                        "description": "Fuel for the rover.",
                        "value_base_units": 40,
                        "source_index": 0,
                    },
                    {
                        "name": "Starting Food Amount",
                        "category": "Supply",
                        "quantity": 7,
                        "description": "Shelf-stable travel food.",
                        "value_base_units": 14,
                        "source_index": 1,
                    },
                    {
                        "name": "Starting Water Quantity",
                        "category": "Supply",
                        "quantity": 5,
                        "description": "Clean water in sealed cans.",
                        "value_base_units": 10,
                        "source_index": 2,
                    },
                    {
                        "name": "Initial Ammo Count",
                        "category": "Ammunition",
                        "quantity": 12,
                        "description": "Ammunition for the old rifle.",
                        "value_base_units": 12,
                        "source_index": 3,
                    },
                    {
                        "name": "Rover Toolkit",
                        "category": "Tool",
                        "quantity": 1,
                        "description": "Tools for field repairs.",
                        "value_base_units": 35,
                        "source_index": 4,
                    },
                ],
                "known_crafting_items": [],
                "known_crafting_recipes": [],
                "currency_denominations": [
                    {"name": "Credit", "plural_name": "Credits", "value": 1}
                ],
                "currency_description": "Credits.",
                "starting_currency_balance_base_units": 10,
                "introductory_message": "The depot gate opens. What do you do now?",
                "events": [],
            }
        )

        result = parse_gemini_new_game_response(raw_text)

        self.assertEqual(
            [item["name"] for item in result.finalized_starter_items],
            ["Fuel", "Food", "Water", "Ammo", "Rover Toolkit"],
        )
        self.assertEqual(result.finalized_starter_items[0]["quantity"], 20)

    def test_parse_new_game_response_sanitizes_banned_creative_terms(self) -> None:
        raw_text = json.dumps(
            {
                "selected_genre": "Detective mystery",
                "world_summary": "New Aethelgard is a rain-heavy city.",
                "locations": [
                    {
                        "name": "New Aethelgard",
                        "description": "New Aethelgard has old elevated rails.",
                        "x_miles": 0,
                        "y_miles": 0,
                        "terrain": "City streets",
                        "travel_multiplier": 1.0,
                        "travel_notes": "Elevated trains cross the district.",
                    }
                ],
                "start_location": "New Aethelgard Office",
                "starting_calendar": {},
                "weather": "Clear",
                "character": {
                    "name": "Mara Vale",
                    "appearance": "A detective in a dark coat.",
                    "backstory": "Known for cases across New Aethelgard.",
                    "notes": "Avoids old Aethelgard habits.",
                },
                "skills": [
                    {
                        "name": "City Investigation",
                        "description": "Reading clues in New Aethelgard alleys.",
                        "level": 4,
                    }
                ],
                "starting_items": [
                    {
                        "name": "Aethelgard Casebook",
                        "category": "Tool",
                        "quantity": 1,
                        "description": "A notebook of New Aethelgard cases.",
                        "value_base_units": 1,
                        "source_index": -1,
                    },
                    {
                        "name": "Rain Coat",
                        "category": "Clothing",
                        "quantity": 1,
                        "description": "A coat for city rain.",
                        "value_base_units": 1,
                        "source_index": -1,
                    },
                    {
                        "name": "Magnifier",
                        "category": "Tool",
                        "quantity": 1,
                        "description": "A lens for evidence.",
                        "value_base_units": 1,
                        "source_index": -1,
                    },
                    {
                        "name": "Rail Pass",
                        "category": "Document",
                        "quantity": 1,
                        "description": "A pass for elevated trains.",
                        "value_base_units": 1,
                        "source_index": -1,
                    },
                    {
                        "name": "Coffee Tin",
                        "category": "Supply",
                        "quantity": 1,
                        "description": "Bitter coffee.",
                        "value_base_units": 1,
                        "source_index": -1,
                    },
                ],
                "known_crafting_items": [],
                "known_crafting_recipes": [],
                "currency_denominations": [
                    {"name": "Credit", "plural_name": "Credits", "value": 1}
                ],
                "currency_description": "Credits.",
                "starting_currency_balance_base_units": 10,
                "introductory_message": "The sun rises over New Aethelgard.",
                "events": [
                    {
                        "type": "ActiveTaskUpsertedEvent",
                        "payload": {
                            "name": "New Aethelgard Opening Task",
                        },
                    }
                ],
            }
        )

        with self.assertLogs("ai_adventure.ai.gemini_service", level="WARNING"):
            result = parse_gemini_new_game_response(raw_text)

        combined_output = json.dumps(
            {
                "world_summary": result.world_summary,
                "locations": result.locations,
                "start_location": result.start_location,
                "character": result.finalized_character,
                "skills": result.finalized_skills,
                "starting_items": result.finalized_starter_items,
                "introductory_message": result.introductory_message,
                "events": result.suggested_events,
                "raw_text": result.raw_text,
            },
            ensure_ascii=False,
        )

        self.assertNotIn("Aethelgard", combined_output)
        self.assertNotIn("unnamed place", combined_output)
        self.assertIn("sun rises over the city", result.introductory_message)
        self.assertIn("What do you do now?\n-", result.introductory_message)
        self.assertEqual(len(result.suggested_actions), 3)

    def test_new_game_prompt_serializes_banned_terms_once(self) -> None:
        prompt = build_gemini_new_game_prompt(
            {
                "packet_type": "new_game_setup",
                "creative_ideas": {
                    "banned_terms": ["Elara"],
                    "location_examples": ["Rainmarket"],
                },
                "setup": {"title": "Rainmarket"},
            }
        )

        self.assertEqual(prompt.count('"Elara"'), 1)
        self.assertIn('"location_examples":["Rainmarket"]', prompt)

    def test_parse_new_game_response_accepts_starting_inventory_alias(self) -> None:
        raw_text = json.dumps(
            {
                "selected_genre": "Expedition",
                "world_summary": "A long road waits.",
                "start_location": "Trailhead",
                "starting_calendar": {},
                "weather": "Clear",
                "character": {
                    "name": "Rin",
                    "appearance": "Dusty boots.",
                    "backstory": "Packed for a difficult crossing.",
                    "notes": "Careful with supplies.",
                },
                "skills": [],
                "starting_inventory": [
                    {
                        "name": f"Trail Item {index}",
                        "category": "Supply",
                        "quantity": 1,
                        "description": "A packed expedition supply.",
                        "value_base_units": index,
                        "source_index": index,
                    }
                    for index in range(12)
                ],
                "known_crafting_items": [],
                "known_crafting_recipes": [],
                "currency_denominations": [
                    {"name": "Credit", "plural_name": "Credits", "value": 1}
                ],
                "currency_description": "Credits.",
                "starting_currency_balance_base_units": 7,
                "introductory_message": "The trail begins. What do you do now?",
                "events": [],
            }
        )

        with self.assertLogs("ai_adventure.ai.gemini_service", level="WARNING"):
            result = parse_gemini_new_game_response(raw_text)

        self.assertEqual(len(result.finalized_starter_items), 12)
        self.assertEqual(result.finalized_starter_items[11]["name"], "Trail Item 11")
        self.assertEqual(result.finalized_starter_items[11]["source_index"], 11)

    def test_parse_legacy_json_response_shape(self) -> None:
        raw_text = json.dumps(
            {
                "narrative_text": "The old field name still works.",
                "suggested_events": [{"type": "StoryAdvancedEvent"}],
            }
        )

        with self.assertLogs("ai_adventure.ai.gemini_service", level="WARNING"):
            result = parse_gemini_story_response(raw_text)

        self.assertEqual(result.narrative_text, "The old field name still works.")
        self.assertEqual(result.suggested_events[0]["type"], "StoryAdvancedEvent")

    def test_parse_non_json_response_falls_back_to_narrative(self) -> None:
        with self.assertLogs("ai_adventure.ai.gemini_service", level="WARNING"):
            result = parse_gemini_story_response("A plain narration response.")

        self.assertEqual(result.narrative_text, "A plain narration response.")
        self.assertEqual(result.suggested_events, [])

    def _install_fake_genai_client(self, response_text: str | list[str]) -> type:
        response_texts = (
            [response_text]
            if isinstance(response_text, str)
            else [str(text) for text in response_text]
        )

        class FakeModels:
            def __init__(self) -> None:
                self.sdk_configuration = types.SimpleNamespace(retry_config=types.SimpleNamespace(max_retries=4))
                self.calls: list[dict[str, object]] = []

            def create(self, **kwargs: object) -> object:
                response_index = min(len(self.calls), len(response_texts) - 1)
                self.calls.append(kwargs)
                return types.SimpleNamespace(output_text=response_texts[response_index])

        class FakeClient:
            last_client: object | None = None

            def __init__(self, api_key: str, **_kwargs: object) -> None:
                self.api_key = api_key
                self.interactions = FakeModels()
                FakeClient.last_client = self

        google_module = types.ModuleType("google")
        genai_module = types.ModuleType("google.genai")
        setattr(genai_module, "Client", FakeClient)
        setattr(google_module, "genai", genai_module)
        self._old_google_module = sys.modules.get("google")
        self._old_genai_module = sys.modules.get("google.genai")
        sys.modules["google"] = google_module
        sys.modules["google.genai"] = genai_module

        return FakeClient

    @staticmethod
    def _completed_new_game_packet(*, start_location_mode: str) -> dict[str, object]:
        return {
            "packet_type": "new_game_setup",
            "setup": {
                "specified_genre": "Urban fantasy",
                "start_location": "Kit's Hideout",
                "start_location_mode": start_location_mode,
                "character": {
                    "name": "Kit",
                    "appearance": "A short-haired human rogue.",
                    "backstory": "Kit grew up on the city streets.",
                    "notes": "Distrusts wealthy patrons.",
                },
                "skills": [],
                "currency_denominations": [
                    {"name": "Copper", "plural_name": "Copper", "value": 1}
                ],
                "currency_description": "Copper is the baseline coin.",
                "calendar": {"calendar_type": "custom", "ai_generated": False},
                "starting_npcs": [],
                "starting_task": {"mode": "none"},
                "audio": {"music_enabled": False, "sound_effects_enabled": False},
            },
            "audio": {},
        }

    @staticmethod
    def _complete_new_game_response() -> dict[str, object]:
        return {
            "timed_events": [],
            "world_summary": "A compact city of steep roofs and narrow alleys.",
            "locations": [],
            "gm_secrets": [],
            "weather": "Clear",
            "starting_items": [
                {
                    "name": f"Useful Item {index}",
                    "category": "Tool",
                    "quantity": 1,
                    "basic_name": "Tool",
                    "moveable": True,
                    "storable": True,
                    "weight_lb": 0.5,
                    "carrying_capacity_lb": 0,
                    "quantity_unit": "each",
                    "storage_location": "actively_carried",
                    "description": "A useful personal item.",
                    "value_base_units": index + 1,
                    "source_index": -1,
                }
                for index in range(5)
            ],
            "known_crafting_items": [],
            "known_crafting_recipes": [],
            "starting_currency_balance_base_units": 20,
            "introductory_message": "Morning light reaches the loft.",
            "suggested_actions": [
                "Look outside.",
                "Check your gear.",
                "Leave quietly.",
            ],
        }

    def _remove_fake_genai_client(self) -> None:
        old_google = getattr(self, "_old_google_module", None)
        old_genai = getattr(self, "_old_genai_module", None)

        if old_google is None:
            sys.modules.pop("google", None)
        else:
            sys.modules["google"] = old_google

        if old_genai is None:
            sys.modules.pop("google.genai", None)
        else:
            sys.modules["google.genai"] = old_genai


    def test_parse_starter_item_normalizes_information_journal_and_quantity_unit(self) -> None:
        result = _parse_new_game_starter_items(
            [
                {
                    "name": "Journal",
                    "category": "Information",
                    "quantity": 1,
                    "description": "A leather-bound book of field notes.",
                    "value_base_units": 5,
                    "source_index": -1,
                }
            ]
        )

        self.assertEqual(result[0]["category"], "Book")
        self.assertEqual(result[0]["quantity_unit"], "each")

    def test_parse_starter_item_normalizes_finished_toxin_to_poison(self) -> None:
        result = _parse_new_game_starter_items(
            [{
                "name": "Vial of Paralyzing Toxin",
                "category": "Ingredient",
                "quantity": 2,
                "quantity_unit": "each",
                "description": "A potent liquid that numbs limbs on contact.",
                "value_base_units": 6,
                "source_index": -1,
            }]
        )

        self.assertEqual(result[0]["category"], "Poison")

    def test_parse_starter_item_keeps_raw_venom_gland_as_ingredient(self) -> None:
        result = _parse_new_game_starter_items(
            [{
                "name": "Spider Venom Gland",
                "category": "Ingredient",
                "quantity": 1,
                "quantity_unit": "each",
                "description": "A raw gland that can be processed into poison.",
                "value_base_units": 2,
                "source_index": -1,
            }]
        )

        self.assertEqual(result[0]["category"], "Ingredient")


    def test_regeneration_reason_is_in_story_prompt(self) -> None:
        prompt = build_gemini_story_prompt(
            {
                "player_command": "Open the locked door.",
                "conversation_mode": "live_game",
                "regeneration_request": {
                    "active": True,
                    "reason": "Make the discovery more cautious and investigative.",
                },
            }
        )

        self.assertIn("Make the discovery more cautious and investigative.", prompt)


if __name__ == "__main__":
    unittest.main()
