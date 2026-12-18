from __future__ import annotations

import unittest

from ai_adventure.ai.model_catalog import (
    DEFAULT_IMAGE_MODEL,
    DEFAULT_TEXT_MODEL,
    IMAGE_MODEL_OPTIONS,
    KNOWN_IMAGE_MODELS,
    KNOWN_TEXT_MODELS,
    TEXT_MODEL_OPTIONS,
    standard_text_rates,
    text_model_metadata,
    normalize_image_model,
    normalize_image_preferences,
    normalize_text_model,
    thinking_config_for_text_model,
)
from ai_adventure.ai.gemini_service import _structured_output_config
from ai_adventure.ai.image_styles import (
    DEFAULT_IMAGE_STYLE,
    IMAGE_STYLE_OPTIONS,
    KNOWN_IMAGE_STYLES,
    image_style_metadata,
    normalize_image_style,
)


class GeminiModelCatalogTests(unittest.TestCase):
    def test_catalog_contains_only_the_reviewed_ga_output_models(self) -> None:
        self.assertEqual(
            KNOWN_TEXT_MODELS,
            {
                "gemini-3.8-flash",
                "gemini-4-carbon",
                "gemini-4-neon",
                "gemini-4-hydrogen",
                "gemini-3.6-flash",
                "gemini-3.5-flash-lite",
                "gemini-3.1-flash-lite",
            },
        )
        self.assertEqual(
            KNOWN_IMAGE_MODELS,
            {
                "gemini-nano-banana-3",
                "gemini-nano-banana-2.1",
                "gemini-3.1-flash-lite-image",
                "gemini-3-pro-image",
            },
        )
        for option in (*TEXT_MODEL_OPTIONS, *IMAGE_MODEL_OPTIONS):
            self.assertTrue(option["label"])
            self.assertTrue(option["description"])
            self.assertTrue(option["url"].startswith("https://aistudio.google.com/"))

    def test_unknown_or_wrong_modality_models_fall_back_safely(self) -> None:
        self.assertEqual(normalize_text_model("gemini-3-pro-image"), DEFAULT_TEXT_MODEL)
        self.assertEqual(normalize_text_model("models/gemini-3.7-flash"), "gemini-3.8-flash")
        self.assertEqual(normalize_image_model("gemini-3.7-flash"), DEFAULT_IMAGE_MODEL)
        self.assertEqual(
            normalize_image_model("models/gemini-nano-banana-2.1"),
            "gemini-nano-banana-2.1",
        )

    def test_thinking_control_matches_each_model_generation(self) -> None:
        self.assertEqual(
            thinking_config_for_text_model("gemini-3.7-flash", smarter=False),
            {"thinking_level": "low"},
        )
        self.assertEqual(
            thinking_config_for_text_model("gemini-3.6-flash", smarter=False),
            {"thinking_level": "minimal"},
        )
        self.assertEqual(
            thinking_config_for_text_model("gemini-3.1-flash-lite", smarter=True),
            {"thinking_level": "high"},
        )

    def test_existing_model_choices_migrate_to_current_equivalents(self) -> None:
        self.assertEqual(normalize_text_model("models/gemini-2.5-pro"), "gemini-3.8-flash")
        self.assertEqual(normalize_image_model("gemini-3.1-flash-image"), "gemini-nano-banana-2.1")
        self.assertEqual(normalize_image_model("gemini-2.5-flash-image"), "gemini-nano-banana-2.1")
        self.assertEqual(normalize_text_model("gemini-2.5-flash-image"), DEFAULT_TEXT_MODEL)
        self.assertEqual(
            thinking_config_for_text_model("gemini-2.5-pro", smarter=False),
            {"thinking_level": "low"},
        )
        self.assertEqual(
            thinking_config_for_text_model("gemini-2.5-flash", smarter=True),
            {"thinking_level": "high"},
        )

    def test_current_and_scheduled_rates_and_legacy_replacements(self) -> None:
        self.assertEqual(normalize_text_model("gemini-4-argon"), "gemini-4-carbon")
        self.assertEqual(normalize_text_model("gemini-3.5-flash"), "gemini-3.6-flash")
        for model in ("gemini-4-carbon", "gemini-4-neon", "gemini-4-hydrogen", "gemini-3.8-flash"):
            self.assertEqual(thinking_config_for_text_model(model, smarter=False), {"thinking_level": "low"})
        for model in ("gemini-3.6-flash", "gemini-3.8-flash"):
            metadata = text_model_metadata(model)
            self.assertEqual(standard_text_rates(metadata, "2026-12-31")["output"], 3.75)
            self.assertEqual(standard_text_rates(metadata, "2027-01-01")["output"], 7.50)

    def test_structured_requests_omit_non_universal_sampling_arguments(self) -> None:
        for model in KNOWN_TEXT_MODELS:
            with self.subTest(model=model):
                config = _structured_output_config(
                    {"type": "object", "properties": {}},
                    model=model,
                    ai_preferences={"model_intelligence": "faster"},
                )
                self.assertNotIn("temperature", config)
                self.assertNotIn("top_p", config)
                self.assertNotIn("top_k", config)
                self.assertNotIn("candidate_count", config)
                thinking = config["generation_config"]
                self.assertNotEqual(
                    "thinking_level" in thinking,
                    "thinking_budget" in thinking,
                )

    def test_image_generation_can_be_disabled_without_losing_model_choice(self) -> None:
        preferences = normalize_image_preferences(
            {
                "enabled": False,
                "model": "gemini-3-pro-image",
                "style": "oil_painting",
            }
        )

        self.assertFalse(preferences["enabled"])
        self.assertEqual(preferences["model"], "gemini-3-pro-image")
        self.assertEqual(preferences["style"], "oil_painting")

    def test_image_style_catalog_is_complete_and_normalized(self) -> None:
        self.assertEqual(len(IMAGE_STYLE_OPTIONS), 12)
        self.assertEqual(
            KNOWN_IMAGE_STYLES,
            {option["value"] for option in IMAGE_STYLE_OPTIONS},
        )
        for option in IMAGE_STYLE_OPTIONS:
            self.assertTrue(option["label"])
            self.assertTrue(option["description"])
            self.assertTrue(option["prompt"])
        self.assertEqual(normalize_image_style("Noire"), "film_noir")
        self.assertEqual(normalize_image_style("unknown"), DEFAULT_IMAGE_STYLE)
        self.assertEqual(image_style_metadata("crayon")["label"], "Crayon")


if __name__ == "__main__":
    unittest.main()
