"""Exercise the installed SDK against an in-memory HTTP transport, without a key."""

import base64
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import httpx2 as httpx
from google import genai

from ai_adventure.ai import gemini_service as g
from ai_adventure.ai import request_metrics as metrics
from ai_adventure.ai.gemini_client import create_decisions_client, create_gemini_client
from ai_adventure.ai.gemini_decisions import ask_decisions, yes_no
from ai_adventure.application.story_turn_service import StoryTurnService
from ai_adventure.visual_assets import GeminiVisualAssetService, VisualAssetRequest


def completed(text='{"answer":1}', **fields):
    return {
        "id": "offline-interaction", "status": "completed",
        "steps": [{"type": "model_output", "content": [{"type": "text", "text": text}]}],
        **fields,
    }


def decision_response(sent, selections):
    answers = {}
    for key, question in sent["questions"].items():
        if question["type"] == "noul":
            probability = selections.get(key, 0.02)
            answers[key] = {"type": "noul", "noul": probability, "confidence": max(probability, 1 - probability)}
        else:
            selected = selections.get(key, next(iter(question["criteria"])))
            answers[key] = {"type": "choice", "choice": selected, "confidence": 1.0,
                            "probabilities": {option: float(option == selected) for option in question["criteria"]}}
    return {"answers": answers, "usage": {"total_input_tokens": 100, "total_output_tokens": 0, "total_tokens": 100}}


class GeminiInteractionsTests(unittest.TestCase):
    def setUp(self):
        self.requests = []
        self.addCleanup(patch.stopall)
        self.records = patch.object(metrics, "_append_benchmark_record").start()

    def client(self, responses, factory=create_gemini_client):
        pending = iter(responses)

        def respond(request):
            sent = json.loads(request.content)
            self.requests.append((request, sent))
            status, body = next(pending)
            return httpx.Response(status, json=body(sent) if callable(body) else body)

        http = httpx.Client(transport=httpx.MockTransport(respond))
        client = factory("offline-test-key", http_options={"httpx_client": http})
        self.addCleanup(http.close)
        self.addCleanup(client.close)
        return client

    def decisions_client(self, responses):
        client = self.client(responses, factory=create_decisions_client)
        patch("ai_adventure.ai.gemini_decisions.create_decisions_client", return_value=client).start()

    def test_requested_trap_inspection_uses_saved_trap_state(self):
        self.decisions_client([(200, lambda sent: decision_response(sent, {"action_1_check_required": 0.98}))] * 2)
        service = g.GeminiNarrationService(g.GeminiSettings(api_key="unused"))
        packet = {
            "player_command": "Roll a D20 to inspect the chest for traps.",
            "state": {"inventory": {"container_authority": [{
                "name": "Iron Chest", "available": True,
                "metadata": {"item_type": "Container", "container": {"is_trapped": False}},
            }]}},
        }
        denied = service.plan_story_d20_tests(packet)
        self.assertEqual(denied.checks, [])
        self.assertIn("no trap", denied.dropped_events[0]["reason"])
        self.assertIn("narrate finding no trap without a D20 test", g.build_gemini_story_prompt(packet))
        narration = g.AiNarrationResult(narrative_text="You examine the chest.", suggested_events=[{
            "type": "D20TestRequestedEvent", "payload": {"reason": "Look for a hidden trap"},
        }])
        self.assertEqual(g._drop_unwarranted_d20_test_events(narration, packet).suggested_events, [])

        packet["state"]["inventory"]["container_authority"][0]["metadata"]["container"]["is_trapped"] = True
        self.assertEqual(len(service.plan_story_d20_tests(packet).checks), 1)
        self.assertNotIn("narrate finding no trap without a D20 test", g.build_gemini_story_prompt(packet))

    def test_wait_safety_checks_full_duration_and_requires_high_confidence(self):
        self.decisions_client([
            (200, lambda sent: decision_response(sent, {"safe_wait": 0.97})),
            (200, lambda sent: decision_response(sent, {"safe_wait": 0.6})),
        ])
        service = g.GeminiNarrationService(g.GeminiSettings(api_key="offline"))
        self.assertTrue(service.assess_wait_safety({"location": "Home", "requested_minutes": 120}))
        self.assertFalse(service.assess_wait_safety({"location": "Home", "requested_minutes": 2880}))
        self.assertEqual(json.loads(self.requests[1][1]["input"])["requested_minutes"], 2880)

    def test_turn_batches_context_checks_and_action_dependencies_into_one_decision_request(self):
        self.decisions_client([(200, lambda sent: decision_response(sent, {
            "context_exploration": 0.91, "context_currency": 0.15,
            "action_1_check_required": 0.95, "action_1_check_skill_0": "skill_1",
            "action_1_check_difficulty": "hard", "action_1_check_circumstance": "disadvantage",
            "action_1_save_required": 0.6, "action_2_check_required": 0.95,
            "action_2_check_attribute": "Dexterity", "dependency_2_0": "1_success",
            "action_3_attack_required": 0.95, "action_3_attack_circumstance": "advantage",
        }))])
        packet = {
            "player_command": (
                "Search the cliff for herbs. On finding them, climb to the ledge. "
                "Strike the sentry while my ally distracts them. What is my skill bonus?"
            ),
            "player_actions": [
                {"action_index": 1, "action_type": "do", "text": "Search the cliff for herbs."},
                {"action_index": 2, "action_type": "do", "text": "On finding them, climb to the ledge."},
                {"action_index": 3, "action_type": "do", "text": "Strike the sentry while my ally distracts them."},
                {"action_index": 4, "action_type": "ask_gm", "text": "What is my skill bonus?"},
            ],
            "state": {"skills": {"known_skills": [{"name": "Lore"}, {"name": "Foraging", "attribute": "Wisdom"}]},
                      "gm_secrets": {"active": [{"secret_id": "cliff_is_trapped", "details": "A rockfall trap."}]}},
        }
        result = g.GeminiNarrationService(g.GeminiSettings(api_key="unused", model="gemini-3.8-flash")).plan_story_d20_tests(packet)
        self.assertEqual(result.relevant_tags, ["exploration", "skill", "uncertainty"])
        self.assertEqual(result.conditions, [{"action_index": 2, "depends_on": 1, "outcome": "success"}])
        self.assertEqual([check["action_index"] for check in result.checks], [1, 2, 3])
        first, second, third = result.checks
        self.assertEqual((first["test_kind"], first["skill_name"], first["attribute"], first["difficulty"]),
                         ("check", "Foraging", "Wisdom", "hard"))
        self.assertEqual(second["attribute"], "Dexterity")
        self.assertNotIn("skill_name", second)
        self.assertEqual(third["test_kind"], "attack")
        events = StoryTurnService.skill_plan_events(result)
        self.assertEqual(
            [(event["payload"]["advantage"], event["payload"]["disadvantage"]) for event in events],
            [(False, True), (False, False), (True, False)],
        )
        (request, sent), = self.requests
        self.assertEqual(request.url.path, "/v1beta/decisions")
        self.assertEqual(sent["model"], "gemini-decision-2")
        self.assertIn("cliff_is_trapped", sent["input"])
        self.assertFalse(any(key.startswith("action_4_") for key in sent["questions"]))
        self.assertNotIn("response_format", sent)
        record = self.records.call_args.args[0]
        (attempt,) = record["attempts"]
        self.assertEqual((attempt["api"], attempt["prompt_token_count"], attempt["candidates_token_count"]),
                         ("decisions", 100, 0))

    def test_decisions_assess_direction_with_weather_and_exact_catalog_music(self):
        self.decisions_client([(200, lambda sent: decision_response(sent, {
            "route_0_safe": 0.98, "route_0_music_0": "track_1", "route_1_safe": 0.72,
        }))])
        packet = {
            "origin": "Home", "state": {}, "locations": [
                {"location_id": "home", "name": "Home"},
                {"location_id": "town", "name": "Town", "weather": "Rain"},
                {"location_id": "forest", "name": "Forest"},
            ], "valid_music_tracks": ["Fantasy/Forest.mp3", "Fantasy/Town.mp3"],
        }
        result = g.GeminiNarrationService(g.GeminiSettings(api_key="unused")).assess_travel_routes(packet)
        town, forest = result["routes"]
        self.assertEqual(town, {"location_id": "town", "safe": True, "weather": "Rain",
                                "music_filename": "Fantasy/Town.mp3"})
        self.assertEqual(forest["location_id"], "forest")
        self.assertFalse(forest["safe"])
        self.assertEqual(len(self.requests), 1)

    def test_incomplete_decisions_response_is_rejected(self):
        self.decisions_client([(200, {"answers": {}})])
        with self.assertRaisesRegex(ValueError, "incomplete decision response"):
            ask_decisions("unused", "input", {"routine": yes_no("Routine?", "Yes", "No")}, "test decisions")
        self.assertEqual(len(self.requests), 1)

    def test_routine_action_only_rolls_when_the_scene_supplies_a_specific_risk(self):
        for probability, expected_count in ((0.05, 0), (0.98, 1)):
            with self.subTest(scene_risk=probability):
                self.decisions_client([(200, lambda sent: decision_response(sent, {
                    "action_1_check_required": 0.98, "scene_risk": probability,
                }))])
                service = g.GeminiNarrationService(g.GeminiSettings(api_key="unused"))
                result = service.plan_story_d20_tests({
                    "packet_type": "story_turn", "player_command": "Walk to the market.", "state": {},
                })
                self.assertEqual(len(result.checks), expected_count)

    def request(self, client, **kwargs):
        return g._create_interaction_with_retry(
            client, model=g.DEFAULT_GEMINI_MODEL, contents="Authoritative local context",
            config=g._structured_output_config({
                "type": "object", "properties": {"answer": {"type": "integer"}},
                "required": ["answer"], "additionalProperties": False,
            }, apply_response_length=True, ai_preferences={"response_length": "super_brief"}),
            request_label="offline request", **kwargs,
        )

    def test_real_sdk_serializes_stateless_structured_request_and_joins_output(self):
        body = completed()
        body["steps"][0]["content"] = [
            {"type": "text", "text": '{"answer":'}, {"type": "text", "text": "1}"},
        ]
        result = self.request(self.client([(200, body)]))
        self.assertEqual(result.output_text, '{"answer":1}')
        request, sent = self.requests[0]
        self.assertTrue(request.url.path.endswith("/interactions"))
        self.assertEqual(request.headers["Api-Revision"], "2026-05-20")
        self.assertFalse(sent["store"])
        self.assertNotIn("previous_interaction_id", sent)
        self.assertEqual(sent["input"], "Authoritative local context")
        self.assertEqual(sent["generation_config"]["tool_choice"], "none")
        self.assertEqual(sent["generation_config"]["max_output_tokens"], 1536)
        self.assertEqual(sent["response_format"][0]["schema"]["required"], ["answer"])
        self.assertEqual(sent["safety_settings"][0], {"type": "harassment", "threshold": "off"})
        self.assertEqual({setting["type"] for setting in sent["safety_settings"]}, {
            "harassment", "hate_speech", "sexually_explicit", "dangerous_content",
        })
        for old in ("contents", "config", "response_json_schema", "response_mime_type", "response_modalities"):
            self.assertNotIn(old, sent)

    def test_actual_sdk_errors_use_only_the_application_retry_budget(self):
        failure = (503, {"error": {"code": "unavailable", "message": "Service unavailable"}})
        for responses, succeeds in (([failure, (200, completed())], True), ([failure, failure], False)):
            with self.subTest(succeeds=succeeds), patch.object(g.time, "sleep") as sleep:
                self.requests.clear()
                client = self.client(responses)
                if succeeds:
                    self.assertEqual(self.request(client).output_text, '{"answer":1}')
                else:
                    with self.assertRaisesRegex(g.GeminiRequestError, "temporarily unavailable"):
                        self.request(client)
                self.assertEqual(len(self.requests), 2)
                sleep.assert_called_once()

    def test_schema_rejection_still_validates_and_repairs_original_contract(self):
        client = self.client([
            (400, {"error": {"code": "invalid_argument", "message": "Unsupported JSON schema"}}),
            (200, completed("{}")), (200, completed()),
        ])
        self.assertEqual(self.request(client).output_text, '{"answer":1}')
        self.assertEqual(len(self.requests), 3)
        self.assertNotIn("schema", self.requests[1][1]["response_format"][0])
        self.assertIn("response schema", self.requests[1][1]["system_instruction"])
        self.assertIn("contract_repair_feedback", self.requests[2][1]["input"])
        self.assertTrue(all(sent["store"] is False for _, sent in self.requests))

    def test_unfinished_interactions_cannot_be_accepted_even_with_valid_json(self):
        for status in ("failed", "cancelled", "incomplete", "requires_action", "queued", "in_progress"):
            with self.subTest(status=status):
                client = self.client([(200, completed(status=status))])
                with self.assertRaisesRegex(g.GeminiRequestError, "did not complete"):
                    self.request(client)

    def test_safety_errors_do_not_trigger_schema_fallback(self):
        client = self.client([(400, {"error": {"code": "safety", "message": "Request blocked"}})])
        with self.assertRaises(g.GeminiRequestError):
            self.request(client)
        self.assertEqual(len(self.requests), 1)

    def test_saved_opening_configs_drop_obsolete_civic_setting_before_serialization(self):
        config = g._structured_output_config({"type": "object"})
        config["safety_settings"].append({"type": "civic_integrity", "threshold": "off"})
        client = self.client([(200, completed())])
        g._create_interaction_with_retry(client, model=g.DEFAULT_GEMINI_MODEL, contents="Saved prompt",
                                        config=config, request_label="saved opening")
        self.assertNotIn("civic_integrity", {s["type"] for s in self.requests[0][1]["safety_settings"]})
        self.assertEqual(config["safety_settings"][-1]["type"], "civic_integrity")

    def test_permanent_errors_stop_new_game_without_schema_fallback_or_content_repairs(self):
        message = ("The value 'civic_integrity' is not supported for 'safety_settings[4].type' "
                   "on the Gemini API, it is allowed on the Gemini Enterprise Agent Platform.")
        for status, reason in ((400, message), (401, "Invalid API key"), (403, "Permission denied"),
                               (404, "Model not found"), (400, "Invalid max_output_tokens: 503")):
            with self.subTest(status=status, reason=reason), patch.object(g.time, "sleep") as sleep:
                self.requests.clear()
                client = self.client([(status, {"error": {"code": "invalid_request", "message": reason}})])
                with self.assertRaisesRegex(g.GeminiRequestRejectedError, f"HTTP {status}"):
                    g._generate_new_game_response_with_quality_retry(
                        client, model=g.DEFAULT_GEMINI_MODEL, prompt="Saved setup prompt",
                        response_schema={"type": "object"},
                        config=g._structured_output_config({"type": "object"}),
                    )
                self.assertEqual(len(self.requests), 1)
                sleep.assert_not_called()
                self.assertIn("schema", self.requests[0][1]["response_format"][0])

    def test_usage_maps_to_existing_benchmark_fields_without_losing_unknowns(self):
        client = self.client([(200, completed(usage={
            "total_input_tokens": 20, "total_output_tokens": 10,
            "total_thought_tokens": 5, "total_tokens": 35, "total_cached_tokens": 0,
        }))])

        @metrics.measured_operation
        def generate_story_response():
            return self.request(client)

        generate_story_response()
        record = self.records.call_args.args[0]
        attempt = record["attempts"][0]
        self.assertEqual(attempt["prompt_token_count"], 20)
        self.assertEqual(attempt["candidates_token_count"], 10)
        self.assertEqual(attempt["thoughts_token_count"], 5)
        self.assertEqual(attempt["cached_content_token_count"], 0)
        self.assertIsNone(attempt["tool_use_prompt_token_count"])
        self.assertEqual(attempt["api"], "interactions")
        self.assertEqual(attempt["interaction_id"], "offline-interaction")
        self.assertEqual(record["message_type"], "Normal Messages")

    def test_image_request_uses_real_sdk_image_output_and_format_controls(self):
        body = completed()
        body["steps"][0]["content"] = [{
            "type": "image", "mime_type": "image/png",
            "data": base64.b64encode(b"image-bytes").decode(),
        }]
        client = self.client([(200, body)])
        request = VisualAssetRequest(subject_type="location", subject_key="market",
                                     display_name="Market", description="Stone stalls.")
        with patch.object(genai, "Client", return_value=client), patch(
            "ai_adventure.visual_assets.read_api_key", return_value="offline-test-key",
        ):
            data, mime = GeminiVisualAssetService(api_key_path=Path("unused")).generate(request)
        self.assertEqual((data, mime), (b"image-bytes", "image/png"))
        sent = self.requests[0][1]
        self.assertFalse(sent["store"])
        self.assertEqual(sent["response_format"], [{"type": "image", "aspect_ratio": "1:1", "image_size": "1K"}])

    def test_failed_image_response_is_rejected_and_records_reported_usage(self):
        client = self.client([(200, completed(status="incomplete", usage={"total_input_tokens": 12}))])
        request = VisualAssetRequest(subject_type="location", subject_key="market",
                                     display_name="Market", description="Stone stalls.")
        with patch.object(genai, "Client", return_value=client), patch(
            "ai_adventure.visual_assets.read_api_key", return_value="offline-test-key",
        ), self.assertRaises(RuntimeError):
            GeminiVisualAssetService(api_key_path=Path("unused")).generate(request)
        record = self.records.call_args.args[0]
        self.assertFalse(record["succeeded"])
        self.assertFalse(record["attempts"][0]["succeeded"])
        self.assertEqual(record["attempts"][0]["prompt_token_count"], 12)

    def test_malformed_image_is_rejected_and_accounted_once(self):
        body = completed()
        body["steps"][0]["content"] = [{"type": "image", "mime_type": "image/png", "data": "invalid!"}]
        client = self.client([(200, body)])
        request = VisualAssetRequest(subject_type="location", subject_key="market",
                                     display_name="Market", description="Stone stalls.")
        with patch.object(genai, "Client", return_value=client), patch(
            "ai_adventure.visual_assets.read_api_key", return_value="offline-test-key",
        ), self.assertRaises(RuntimeError):
            GeminiVisualAssetService(api_key_path=Path("unused")).generate(request)
        record = self.records.call_args.args[0]
        self.assertFalse(record["succeeded"])
        self.assertEqual(record["request_count"], 1)
        self.assertFalse(record["attempts"][0]["cost_complete"])


if __name__ == "__main__":
    unittest.main()
