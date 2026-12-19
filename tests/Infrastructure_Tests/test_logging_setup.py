from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ai_adventure.ai.request_metrics import measured_operation
from ai_adventure.app.app_paths import AppPaths
from ai_adventure.app.logging_setup import ApplicationFileHandler, configure_logging
from benchmark_report import read_records


class LoggingSetupTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.logs_dir = Path(directory.name) / "logs"
        self.root = logging.getLogger()
        self.addCleanup(self.root.setLevel, self.root.level)
        self.addCleanup(self.close_logs)
        self.enterContext(patch.dict(os.environ, {"AI_ADVENTURE_PLAYTESTING_BUILD": "0"}))

    def close_logs(self):
        for handler in self.root.handlers[:]:
            if isinstance(handler, ApplicationFileHandler):
                self.root.removeHandler(handler)
                handler.close()

    def read_log(self, category):
        contents = (self.logs_dir / f"{category}.jsonl").read_text(encoding="utf-8")
        return [json.loads(line) for line in contents.splitlines()]

    def test_log_files_are_created_alongside_existing_logs(self):
        with patch.dict(os.environ, {"APPDATA": str(self.logs_dir.parent)}):
            paths = AppPaths.create()
        legacy = paths.logs_dir / "ai_adventure.log"
        legacy.write_text("old log", encoding="utf-8")
        legacy_info = paths.logs_dir / "info.log"
        legacy_info.write_text("old info log", encoding="utf-8")
        paths.benchmark_log_file.write_text("benchmark history", encoding="utf-8")

        configure_logging(paths.logs_dir)

        self.assertEqual(
            {path.name for path in paths.logs_dir.iterdir()},
            {"ai_adventure.log", "info.log", "gemini_benchmark.jsonl", "debug.jsonl", "info.jsonl",
             "error.jsonl", "exception.jsonl"},
        )
        self.assertEqual(legacy.read_text(encoding="utf-8"), "old log")
        self.assertEqual(legacy_info.read_text(encoding="utf-8"), "old info log")
        self.assertEqual(paths.benchmark_log_file.read_text(encoding="utf-8"), "benchmark history")

    def test_multiline_records_append_as_single_json_lines(self):
        configure_logging(self.logs_dir)
        first = self.read_log("info")
        logger = logging.getLogger("ai_adventure.test")
        logger.info("fresh run\n“ready”", stack_info=True)
        records = self.read_log("info")
        self.assertEqual(records[:-1], first)
        self.assertEqual(len(records), 2)
        record = records[1]
        self.assertEqual(record["schema_version"], 1)
        self.assertEqual(record["severity"], "INFO")
        self.assertEqual(record["logger"], logger.name)
        self.assertEqual(record["filename"], Path(__file__).name)
        self.assertIsInstance(record["line"], int)
        self.assertEqual(record["function"], "test_multiline_records_append_as_single_json_lines")
        self.assertRegex(record["timestamp_utc"], r"\.\d{3}\+00:00$")
        self.assertRegex(record["session_id"], r"^[0-9a-f]{32}$")
        self.assertTrue(record["build_id"])
        self.assertRegex(record["record_id"], r"^[0-9a-f]{32}$")
        self.assertNotEqual(record["record_id"], records[0]["record_id"])
        self.assertEqual(record["thread"], "MainThread")
        self.assertEqual(record["message"], "fresh run\n“ready”")
        self.assertIn("Stack (most recent call last):\n", record["stack"])

    def test_reconfiguration_preserves_current_session_and_unrelated_handlers(self):
        unrelated = logging.NullHandler()
        self.root.addHandler(unrelated)
        self.addCleanup(self.root.removeHandler, unrelated)
        configure_logging(self.logs_dir)
        logging.info("first message")
        configure_logging(self.logs_dir)
        logging.info("second message")
        messages = [record["message"] for record in self.read_log("info")]
        self.assertEqual(messages.count("first message"), 1)
        self.assertEqual(messages.count("second message"), 1)
        self.assertIn(unrelated, self.root.handlers)

    def test_new_process_starts_fresh_log(self):
        script = """
import logging
import sys
from pathlib import Path
from ai_adventure.app.logging_setup import configure_logging

configure_logging(Path(sys.argv[1]))
logging.error(sys.argv[2])
"""
        session_ids = []
        build_ids = []
        for message in ("previous session", "current session"):
            subprocess.run(
                [sys.executable, "-c", script, str(self.logs_dir), message],
                check=True, capture_output=True, timeout=15,
            )
            record, = self.read_log("error")
            self.assertEqual(record["message"], message)
            session_ids.append(record["session_id"])
            build_ids.append(record["build_id"])
        self.assertNotEqual(*session_ids)
        self.assertEqual(*build_ids)

    def test_records_route_once_and_debug_requires_playtesting(self):
        logger = logging.getLogger("ai_adventure.test")
        configure_logging(self.logs_dir)
        logger.debug("normal debug should be absent")
        logger.info("application ready")
        logger.warning("using backup")
        logger.error("operation rejected")
        logger.critical("cannot continue")
        try:
            raise ValueError("failure details")
        except ValueError:
            logger.exception("operation failed")
            logger.warning("recovered from failure", exc_info=True)
        with patch.dict(os.environ, {"AI_ADVENTURE_PLAYTESTING_BUILD": "1"}):
            configure_logging(self.logs_dir)
            logger.debug("playtesting debug")

        expected = {
            "debug": ["playtesting debug"],
            "info": ["application ready", "using backup"],
            "error": ["operation rejected", "cannot continue"],
            "exception": ["operation failed", "recovered from failure"],
        }
        contents = {category: self.read_log(category) for category in expected}
        for category, records in contents.items():
            messages = [record["message"] for record in records if record["logger"] == logger.name]
            self.assertEqual(messages, expected[category])
        for record in contents["exception"]:
            self.assertEqual(record["exception_type"], "ValueError")
            self.assertIn("Traceback (most recent call last):\n", record["traceback"])
            self.assertIn("ValueError: failure details", record["traceback"])
        session_ids = {record["session_id"] for records in contents.values() for record in records}
        self.assertEqual(len(session_ids), 1)
        build_ids = {record["build_id"] for records in contents.values() for record in records}
        self.assertEqual(len(build_ids), 1)

    def test_benchmark_and_app_logs_share_ids_and_report_filters_match(self):
        @measured_operation
        def operation():
            return True

        with patch.dict(os.environ, {"APPDATA": str(self.logs_dir.parent)}):
            paths = AppPaths.create()
            self.logs_dir = paths.logs_dir
            legacy = {"record_type": "gemini_operation", "timestamp_utc": "2020-01-01T00:00:00+00:00"}
            paths.benchmark_log_file.write_text(json.dumps(legacy) + "\n", encoding="utf-8")
            configure_logging(self.logs_dir)
            with ThreadPoolExecutor() as executor:
                self.assertTrue(executor.submit(operation).result(timeout=10))

        records, malformed = read_records(paths.benchmark_log_file)
        self.assertEqual(malformed, 0)
        historical, benchmark = records
        self.assertEqual(historical, legacy)
        summary = self.read_log("info")[-1]
        for key in ("build_id", "session_id", "operation_id"):
            self.assertEqual(summary[key], benchmark[key])
            self.assertTrue(benchmark[key])
        match = {"build_id": summary["build_id"], "session_id": summary["session_id"]}
        self.assertEqual(read_records(paths.benchmark_log_file, date(2020, 1, 2), **match), ([benchmark], 0))
        self.assertEqual(read_records(paths.benchmark_log_file, build_id="wrong"), ([], 0))
        self.assertEqual(read_records(paths.benchmark_log_file, session_id="wrong"), ([], 0))

    def test_raw_gemini_response_logging_is_build_gated(self):
        from ai_adventure.ai.gemini_service import GeminiNarrationService, GeminiSettings
        from google import genai

        raw = json.dumps({"response": "The messenger arrives.", "suggested_actions": [], "events": [], "out_of_game": True})
        for build in ("0", "1"):
            logs_dir = self.logs_dir / build
            with patch.dict(os.environ, {"AI_ADVENTURE_PLAYTESTING_BUILD": build}):
                configure_logging(logs_dir)
                with patch.object(genai, "Client"), patch(
                    "ai_adventure.ai.gemini_service._create_interaction_with_retry",
                    return_value=SimpleNamespace(output_text=raw),
                ), patch(
                    "ai_adventure.ai.gemini_service._repair_gemini_creative_terms", return_value=raw,
                ), patch("ai_adventure.ai.request_metrics._append_benchmark_record"):
                    GeminiNarrationService(GeminiSettings(api_key="test-key", model="gemini-3.8-flash")).generate_story_response(
                        {"conversation_mode": "out_of_game", "player_command": "Ask a question"}
                    )
            for path in logs_dir.glob("*.jsonl"):
                contents = path.read_text(encoding="utf-8")
                messages = [json.loads(line)["message"] for line in contents.splitlines()]
                has_raw_response = any("Gemini raw story response:" in message for message in messages)
                self.assertEqual(has_raw_response, build == "1" and path.stem == "debug")
                self.assertNotIn("test-key", contents)


if __name__ == "__main__":
    unittest.main()
