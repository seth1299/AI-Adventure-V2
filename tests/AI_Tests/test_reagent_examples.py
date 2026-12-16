from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from ai_adventure.ai.gemini_service import (
    build_d20_test_plan_prompt, build_gemini_story_prompt, build_story_response_schema,
)
from ai_adventure.application.story_turn_service import StoryTurnService
from ai_adventure.context.context_builder import AiContextBuilder
from ai_adventure.core.models import (
    AdventureState, HistoryEntry, ItemCatalogEntry, ReagentKnowledge, WorldState,
)
from ai_adventure.locations import KnownLocation
from ai_adventure.persistence.save_repository import SaveRepository
from ai_adventure.turn_actions import TurnAction


class ReagentExamplesTests(unittest.TestCase):
    def test_fantasy_cave_excludes_nearby_grassland_and_science_fiction_examples(self):
        builder = AiContextBuilder.from_default_library()
        state = AdventureState(world=WorldState(location="Hollowgate"))
        state.settings.values["world.genre"] = "Fantasy"
        state.travel.locations = [KnownLocation(
            "Hollowgate", terrain="Cave", description="A chamber beneath the surrounding grasslands.",
        )]
        rows = (
            {"name": "Cavewick Thread", "habitats": "cave", "genre": "fantasy"},
            {"name": "Echochalk Pin", "habitats": "cave|mountain", "genre": "any"},
            {"name": "Windstitch Grass", "habitats": "grassland", "genre": "any"},
            {"name": "Salvaged Sensor", "habitats": "cave", "genre": "sci_fi"},
        )
        with patch("ai_adventure.context.reagent_examples._example_rows", return_value=tuple(
            {**row, "description": "Example material.", "craft_types": "Weaving", "possible_uses": ""}
            for row in rows
        )):
            packet = builder.build_story_context(state, player_command="Search for reagents.")
        prompt = build_gemini_story_prompt(packet)
        self.assertEqual([row["name"] for row in packet["reagent_examples"]], ["Cavewick Thread", "Echochalk Pin"])
        self.assertNotIn("Windstitch Grass", prompt)
        self.assertNotIn("Salvaged Sensor", prompt)

    def test_discovery_examples_reach_narration_with_habitat_and_catalog_filtering(self):
        builder = AiContextBuilder.from_default_library()
        state = AdventureState(world=WorldState(location="Mirewatch"))
        state.settings.values["world.genre"] = "Fantasy"
        state.travel.locations = [KnownLocation("Mirewatch", terrain="Wetlands")]
        state.alchemy.known_reagents = [ReagentKnowledge(name="Marshglass Reed")]
        state.item_catalog.items = [
            ItemCatalogEntry(name="Siltbell Capsule", category="Reagent"),
            ItemCatalogEntry(name="Foraging Tool", category="Tool"),
        ]
        packet = builder.build_story_context(
            state, player_command="I search for reagents with my Foraging Tool.", planner_context_tags=["exploration"],
        )
        examples = packet["reagent_examples"]
        self.assertEqual(len(examples), 3)
        self.assertTrue(all("wetland" in example["habitats"] for example in examples))
        self.assertTrue({"Marshglass Reed", "Siltbell Capsule"}.isdisjoint(example["name"] for example in examples))
        spangle = next(example for example in examples if example["name"] == "Stillwater Spangle")
        self.assertEqual(spangle["craft_types"], ["Alchemy", "Painting"])
        self.assertEqual(spangle["possible_uses"], ["Decoration", "Illumination"])
        self.assertIn("reagent", packet["selection"]["tags"])
        prompt = build_gemini_story_prompt(packet)
        self.assertIn("<reagent_examples>", prompt)
        self.assertIn('"craft_types":["Alchemy","Painting"]', prompt)
        self.assertIn('"possible_uses":["Decoration","Illumination"]', prompt)
        self.assertIn("no established existence", prompt)
        self.assertNotIn("<reagent_examples>", build_d20_test_plan_prompt(packet))
        branches = build_story_response_schema(packet)["properties"]["events"]["items"]["anyOf"]
        self.assertIn("ReagentDiscoveredEvent", [branch["properties"]["type"]["enum"][0] for branch in branches])

        state.world.location = "The Dunes"
        elsewhere = builder.build_story_context(state, player_command="Search for different reagents.")
        self.assertTrue(all("desert" in example["habitats"] for example in elsewhere["reagent_examples"]))
        self.assertTrue({example["name"] for example in examples}.isdisjoint(
            example["name"] for example in elsewhere["reagent_examples"]
        ))

    def test_only_open_ended_live_material_searches_get_examples(self):
        builder = AiContextBuilder.from_default_library()
        state = AdventureState(world=WorldState(location="The Forest"))
        state.alchemy.known_reagents = [ReagentKnowledge(name="Rainlace Lichen")]
        for command in ("Craft a recipe using these reagents", "Forage for Rainlace Lichen",
                        "Search my inventory for other reagents", "Find the same reagents again",
                        "I look for something different"):
            with self.subTest(command=command):
                packet = builder.build_story_context(state, player_command=command)
                self.assertNotIn("reagent_examples", packet)
                self.assertNotIn("reagent_discovery", packet["response_contract"])

        state.history.entries = [HistoryEntry(kind="player", content="I search for reagents.")]
        follow_up = builder.build_story_context(state, player_command="I look for something different.")
        self.assertIn("reagent_examples", follow_up)
        out_of_game = builder.build_story_context(
            state, player_command="Search for new reagents.", conversation_mode="out_of_game",
        )
        self.assertNotIn("reagent_examples", out_of_game)

    def test_spoken_and_inactive_queued_searches_get_no_examples(self):
        with TemporaryDirectory() as directory:
            repo = SaveRepository.create_new_save(Path(directory), "Reagent search")
            command = "Search for different reagents."
            for action_type, inactive in (("say", {}), ("ask_gm", {}), ("do", {1: "condition failed"})):
                with self.subTest(action_type=action_type, inactive=inactive):
                    packet = StoryTurnService.build_context_packet(
                        repo, command, player_actions=[TurnAction(action_type, command)], inactive_actions=inactive,
                    )
                    self.assertNotIn("reagent_examples", packet)
            active = StoryTurnService.build_context_packet(repo, command, player_actions=[TurnAction("do", command)])
            self.assertIn("reagent_examples", active)
