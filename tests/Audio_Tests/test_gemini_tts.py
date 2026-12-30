from __future__ import annotations

import base64
import io
import json
import queue
import threading
import unittest
import wave
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

from ai_adventure.ai.request_metrics import _attempt_cost
from ai_adventure.app.logging_setup import JsonLinesLogFormatter
from ai_adventure.audio.gemini_alignment import RecognizedWord
from ai_adventure.audio.narration import NarrationPlayer, _merge_gemini_passages, build_narration_chunks
from ai_adventure.audio.narration_cache import NarrationCache
from ai_adventure.audio.tts.tts_manager import create_tts_manager
from ai_adventure.audio.tts_request import TTSSynthesisMetrics, TTSRequest
from ai_adventure.audio.tts_settings import GEMINI_TTS_MODELS
from benchmark_report import build_report, read_records


def _audio_fixture(frames=2400) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setparams((1, 2, 24_000, 0, "NONE", "not compressed"))
        wav.writeframes(b"\x00\x00" * frames)
    return buffer.getvalue()


class GeminiTtsTests(unittest.TestCase):
    def test_gemini_merges_sentences_without_inventing_a_narrator_for_two_npcs(self):
        self.assertEqual(len(_merge_gemini_passages(
            build_narration_chunks("The door opens. The lantern flickers.")
        )), 1)
        first = '"Hello there. Come inside."'
        second = '"Thank you. Where is the captain?"'
        chunks = build_narration_chunks(f"{first}\n\n{second}", speaker_cues=[
            {"anchor_text": first, "speaker_id": "guard", "voice_id": "am_puck"},
            {"anchor_text": second, "speaker_id": "guest", "voice_id": "am_onyx"},
        ])
        self.assertEqual([part.speaker_id for part in _merge_gemini_passages(chunks)], ["guard", "guest"])

    def test_mixed_scene_requests_one_wav_and_replays_verified_passages(self):
        text = 'The door opens. "Please come inside." The lantern flickers.'
        speaker = {"anchor_text": '"Please come inside."', "speaker_id": "guard", "voice_id": "am_puck"}
        effects = [{"anchor_text": "The lantern flickers.", "filename": "spark.wav", "position": "before"}]
        chunks = build_narration_chunks(text, speaker_cues=[speaker], sound_effect_cues=effects)
        expected_wav = _audio_fixture(24_000)
        client = MagicMock()
        create = client.__enter__.return_value.interactions.create
        create.return_value = SimpleNamespace(
            status="completed", output_audio=SimpleNamespace(data=base64.b64encode(expected_wav).decode("ascii")),
        )
        words = [RecognizedWord(word, index / 10, (index + 1) / 10)
                 for index, word in enumerate("the door opens please come inside the lantern flickers".split())]
        with TemporaryDirectory() as directory, patch(
            "ai_adventure.audio.tts.gemini_tts.read_api_key", return_value="fixture-key",
        ), patch("ai_adventure.audio.tts.gemini_tts.create_gemini_client", return_value=client), patch(
            "ai_adventure.audio.tts.gemini_tts.is_ai_enabled", return_value=True,
        ), patch("ai_adventure.audio.gemini_alignment._recognize_words", return_value=words) as align, patch(
            "ai_adventure.ai.request_metrics.AppPaths.create",
        ) as app_paths:
            root = Path(directory)
            app_paths.return_value.benchmark_log_file = root / "benchmark.jsonl"
            manager = create_tts_manager(model_path=root / "local.onnx", voices_path=root / "voices.bin",
                                         output_directory=root, gemini_api_key_path=root / "key")
            player = NarrationPlayer(manager)
            recording = NarrationCache(root / "save.db", "turn", 1)
            for _ in range(2):
                output = queue.Queue()
                player._produce_chunks(
                    0, chunks, output, "af_sarah", tts_engine="gemini-3.8-flash-tts", recording=recording,
                )
                segments = [output.get_nowait() for _ in range(3)]
                self.assertIsNone(output.get_nowait())
                self.assertEqual("".join(part.display_text for part in segments), text)
                self.assertEqual(segments[2].sound_effects_before, ("spark.wav",))
                lengths = []
                for segment in segments:
                    with wave.open(io.BytesIO(segment.cached_audio), "rb") as wav:
                        lengths.append(wav.getnframes())
                self.assertEqual(lengths, [7200, 7200, 9600])
            create.assert_called_once()
            align.assert_called_once()
            kwargs = create.call_args.kwargs
            self.assertEqual(kwargs["generation_config"]["speech_config"], {"speakers": [
                {"speaker": "speaker_1", "voice": "Despina"},
                {"speaker": "speaker_2", "voice": "Puck"},
            ]})
            self.assertEqual([part["annotations"][0]["speaker"] for part in kwargs["input"][0]["content"]],
                             ["speaker_1", "speaker_2", "speaker_1"])

    def test_gemini_fallback_preserves_full_text_without_another_request(self):
        text = 'The door opens. "Hello." "Come in."'
        first = {"anchor_text": '"Hello."', "speaker_id": "first", "voice_id": "am_puck"}
        second = {"anchor_text": '"Come in."', "speaker_id": "second", "voice_id": "am_onyx"}
        for cues, expected_calls in (([first, second], 0), ([first], 1)):
            with self.subTest(cues=cues), TemporaryDirectory() as directory:
                path = Path(directory) / "scene.wav"
                path.write_bytes(_audio_fixture())
                manager = Mock()
                manager.synthesize_to_file.return_value = path
                player = NarrationPlayer(manager)
                output = queue.Queue()
                with patch("ai_adventure.audio.gemini_alignment._recognize_words", return_value=[]):
                    player._produce_chunks(
                        0, build_narration_chunks(text, speaker_cues=cues), output, "af_sarah",
                        tts_engine="gemini-3.8-flash-tts",
                    )
                result = output.get_nowait()
                self.assertEqual(result.display_text, text)
                self.assertIsNone(result.cached_audio)
                self.assertIsNone(output.get_nowait())
                self.assertEqual(manager.synthesize_to_file.call_count, expected_calls)

    def test_audio_models_request_wav_and_report_actual_engine_model_and_voice(self):
        expected_wav = _audio_fixture()
        client = MagicMock()
        client.__enter__.return_value.interactions.create.return_value = SimpleNamespace(
            status="completed",
            output_audio=SimpleNamespace(data=base64.b64encode(expected_wav).decode("ascii")),
            usage=SimpleNamespace(
                total_input_tokens=10, total_output_tokens=60,
                output_tokens_by_modality=[SimpleNamespace(modality="AUDIO", tokens=50)],
            ),
        )
        with TemporaryDirectory() as directory, patch(
            "ai_adventure.audio.tts.gemini_tts.read_api_key", return_value="fixture-key",
        ), patch(
            "ai_adventure.audio.tts.gemini_tts.create_gemini_client", return_value=client,
        ), patch("ai_adventure.audio.tts.gemini_tts.is_ai_enabled", return_value=True), patch(
            "ai_adventure.ai.request_metrics.AppPaths.create",
        ) as app_paths:
            root = Path(directory)
            benchmark_path = root / "gemini_benchmark.jsonl"
            app_paths.return_value.benchmark_log_file = benchmark_path
            manager = create_tts_manager(
                model_path=root / "local.onnx", voices_path=root / "local.bin",
                output_directory=root, gemini_api_key_path=root / "api-key",
            )
            for model in GEMINI_TTS_MODELS:
                with self.subTest(model=model):
                    metrics = TTSSynthesisMetrics()
                    path = manager.synthesize_to_file(
                        TTSRequest("Hello there ...p", "af_sarah", 0.85, metrics=metrics, engine=model),
                    )
                    self.assertIsNotNone(path)
                    self.assertEqual(path.read_bytes(), expected_wav)
                    request = client.__enter__.return_value.interactions.create.call_args.kwargs
                    self.assertEqual(request["model"], model)
                    self.assertFalse(request["store"])
                    self.assertEqual(request["response_format"], {"type": "audio", "mime_type": "audio/wav"})
                    self.assertEqual(request["generation_config"], {"speech_config": [{"voice": "Despina"}]})
                    text_part = request["input"][0]["content"][0]
                    self.assertEqual(text_part["text"], "Hello there.")
                    self.assertEqual(text_part["annotations"][0]["type"], "speech_metadata")
                    self.assertEqual((metrics.backend, metrics.model, metrics.voice), ("gemini", model, "Despina"))
                    self.assertEqual(metrics.audio_ms, 100.0)
            self.assertIsNone(manager.engine)
            records, malformed = read_records(benchmark_path, tts_only=True)
            self.assertEqual(malformed, 0)
            self.assertEqual(len(records), 2)
            for record in records:
                attempt, = record["attempts"]
                self.assertEqual(record["message_type"], "Speech Generation")
                self.assertEqual(attempt["audio_output_token_count"], 50)
                self.assertEqual(attempt["candidates_token_count"], 60)
                self.assertTrue(record["cost_complete"])
            stats = build_report(records)["model_breakdown"]
            lite = stats["gemini-3.8-flash-lite-tts"]
            flash = stats["gemini-3.8-flash-tts"]
            self.assertEqual(lite["audio_output_tokens"], 50)
            self.assertLess(lite["estimated_cost_usd"], flash["estimated_cost_usd"])

            client.__enter__.return_value.interactions.create.return_value.usage = None
            self.assertIsNotNone(manager.synthesize_to_file(TTSRequest("Hello", "af_sarah", engine=model)))
            last = read_records(benchmark_path, tts_only=True)[0][-1]
            self.assertIsNone(last["estimated_cost_usd"])
            self.assertFalse(last["cost_complete"])
            self.assertNotIn("Hello", benchmark_path.read_text(encoding="utf-8"))

    def test_tts_pricing_switches_to_published_january_rates(self):
        for model, audio_rate in (("gemini-3.8-flash-lite-tts", 6), ("gemini-3.8-flash-tts", 9)):
            attempt = {
                "model": model, "prompt_token_count": 1_000_000, "audio_output_token_count": 1_000_000,
            }
            self.assertEqual(_attempt_cost(attempt, timestamp="2026-12-31T23:59:59+00:00")[0], 0.5 + audio_rate)
            self.assertEqual(_attempt_cost(attempt, timestamp="2027-01-01T00:00:00+00:00")[0], 1 + 2 * audio_rate)

    def test_missing_key_preserves_display_text_and_logs_cloud_failure(self):
        model = "gemini-3.8-flash-tts"
        with TemporaryDirectory() as directory, patch(
            "ai_adventure.audio.tts.gemini_tts.is_ai_enabled", return_value=True,
        ), patch("ai_adventure.audio.tts.gemini_tts.create_gemini_client") as client:
            root = Path(directory)
            manager = create_tts_manager(
                model_path=root / "local.onnx", voices_path=root / "local.bin",
                output_directory=root, gemini_api_key_path=root / "missing-key",
            )
            player = NarrationPlayer.__new__(NarrationPlayer)
            player.tts_manager = manager
            player.enabled = player.narrator_enabled = True
            player.volume = player.speed = 1.0
            player._session_id = 1
            player._state_lock = threading.Lock()
            player._generation_lock = threading.Lock()
            output = queue.Queue()
            with self.assertLogs("ai_adventure.audio", level="INFO") as captured:
                player._produce_chunks(
                    1, build_narration_chunks("The story continues."), output, "af_sarah", tts_engine=model,
                )
            client.assert_not_called()
            item = output.get_nowait()
            self.assertEqual(item.display_text, "The story continues.")
            self.assertIsNone(item.audio_path)
            self.assertIsNone(output.get_nowait())
            formatter = JsonLinesLogFormatter()
            chunk, summary = [
                json.loads(formatter.format(record))["tts"]
                for record in captured.records if hasattr(record, "tts_metrics")
            ]
            self.assertEqual((chunk["backend"], chunk["model"], chunk["failure_reason"]),
                             ("gemini", model, "missing_api_key"))
            self.assertEqual(summary["models"], [model])
            self.assertEqual(summary["failed_chunks"], 1)
