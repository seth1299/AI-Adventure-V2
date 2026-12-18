from html import unescape
import json
from pathlib import Path
import unittest

from ai_adventure.ai.gemini_service import (
    STORY_RESPONSE_JSON_SCHEMA,
    NEW_GAME_RESPONSE_JSON_SCHEMA, build_gemini_story_prompt,
    _d20_test_planning_packet, _player_command_is_routine_no_check,
)
from ai_adventure.context.context_builder import AiContextBuilder
from ai_adventure.core.models import AdventureState, TravelState
from ai_adventure.locations import KnownLocation, TRAVEL_SAFETY_RULE
from ai_adventure.new_game_setup import build_new_game_setup_packet


class TravelAssessmentContractTests(unittest.TestCase):
    def test_story_context_serialization_and_prompt_preserve_weather_and_private_rule(self):
        state = AdventureState(travel=TravelState(locations=[KnownLocation(name='Town', weather='Rain')]))
        self.assertEqual(state.to_dict()['travel']['locations'][0]['weather'], 'Rain')
        packet = AiContextBuilder.from_default_library().build_story_context(state, player_command='Travel to Town.')
        self.assertEqual(packet['state']['travel']['locations'][0]['weather'], 'Rain')
        self.assertEqual(packet['response_contract']['travel_safety'], TRAVEL_SAFETY_RULE)
        prompt = unescape(build_gemini_story_prompt(packet))
        self.assertEqual(prompt.count(TRAVEL_SAFETY_RULE), 1)

    def test_location_schemas_and_new_game_guidance_support_weather(self):
        branches = STORY_RESPONSE_JSON_SCHEMA['properties']['events']['items']['anyOf']
        location = next(branch for branch in branches
                        if branch['properties']['type']['enum'] == ['LocationUpsertedEvent'])
        self.assertIn('weather', location['properties']['payload']['properties'])
        self.assertIn('weather', NEW_GAME_RESPONSE_JSON_SCHEMA['properties']['locations']['items']['properties'])
        packet = build_new_game_setup_packet({})
        self.assertIn('current weather', packet['requirements']['travel_locations'])
        defaults = json.loads(Path('ai_adventure/data/context/default_rules.json').read_text(encoding='utf-8'))
        self.assertIn('assessed-safe Travel-tab trips locally', json.dumps(defaults))
        context = json.loads(Path('ai_adventure/data/context/default_context.json').read_text(encoding='utf-8'))
        self.assertIn('Route safety is private and directional', json.dumps(context))

    def test_unsafe_travel_logistics_reach_planner_without_routine_verb_suppression(self):
        request = {
            'active': True, 'origin': {'name': 'Home'}, 'destination': {'name': 'Town'},
            'estimate': {'estimated_minutes': 60}, 'route_safety': {'safe': False, 'weather': 'Rain'},
        }
        packet = {
            'packet_type': 'story_turn', 'player_command': 'Travel to Town.',
            'travel_request': request, 'state': {},
        }
        self.assertEqual(_d20_test_planning_packet(packet)['travel_request'], request)
        self.assertFalse(_player_command_is_routine_no_check(packet))
