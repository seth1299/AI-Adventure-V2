from __future__ import annotations

from io import BytesIO
import tempfile
import types
import unittest
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

from PIL import Image, ImageDraw

from ai_adventure.ai.gemini_service import (
    NEW_GAME_RESPONSE_JSON_SCHEMA,
    build_gemini_new_game_prompt,
)
from ai_adventure.persistence.save_repository import SaveRepository
from ai_adventure.visual_assets import (
    DISPLAY_IMAGE_MAX_PIXELS,
    GeminiVisualAssetService,
    VisualAssetRequest,
    build_visual_asset_requests,
    find_reusable_inventory_asset,
    save_relative_image_filename,
    descriptive_image_stem,
    save_scaled_png,
    save_scaled_jpeg,
)


class _VisualRepository:
    def get_setting(self, key: str, default=None):
        return {
            "player_name": "Kit Vale",
            "player.appearance": "A short scout in pale armor with a long rifle.",
        }.get(key, default)

    def list_history(self):
        return [{"kind": "story", "message_id": "opening", "content": "Begin."}]

    def list_mechanical_events(self):
        return [
            {
                "event_type": "LocationUpsertedEvent",
                "payload": {"name": "Glass Market"},
                "status": "applied",
                "message_id": "turn-1",
            },
            {
                "event_type": "InventoryItemAddedEvent",
                "payload": {"item_name": "Ripe Banana"},
                "status": "applied",
                "message_id": "turn-1",
            },
            {
                "event_type": "NpcUpsertedEvent",
                "payload": {"npc_id": "dock_warden"},
                "status": "applied",
                "message_id": "turn-2",
            },
        ]

    def ensure_travel_locations(self):
        return [{"name": "Glass Market", "description": "Blue awnings over wet stone."}]

    def list_inventory_items(self):
        return [
            {
                "name": "Ripe Banana",
                "category": "Food",
                "description": "A curved yellow fruit with a few brown freckles.",
            }
        ]

    def list_player_visible_npcs(self, limit=50):
        return [
            {
                "npc_id": "dock_warden",
                "display_name": "Dock Warden",
                "description": "A broad woman in an orange rain cape.",
                "notes": "Keeps order at the piers.",
            }
        ][:limit]

    def list_bestiary_entries(self):
        return []


class VisualAssetTests(unittest.TestCase):
    def test_crafting_items_use_the_inventory_cutout_pipeline(self):
        class CraftingRepository(_VisualRepository):
            def list_crafting_items(self):
                return [{"name": "Iron Ingot", "item_uuid": "ingot", "description": "A dull iron bar."}]

        requests = build_visual_asset_requests(CraftingRepository())
        request = next(request for request in requests if request.subject_key == "ingot")
        self.assertEqual(request.subject_type, "inventory")
        self.assertTrue(request.uses_transparent_background)
        self.assertIn("#FF00FF", request.prompt)

    def test_isolated_subject_prompts_reserve_uniform_background(self):
        for subject_type in ("skill", "inventory", "player", "npc", "bestiary", "location", "region_map"):
            with self.subTest(subject_type=subject_type):
                request = VisualAssetRequest(subject_type, "subject", "Subject", "Visible details.")
                cutout = subject_type not in {"location", "region_map"}
                self.assertEqual(request.uses_transparent_background, cutout)
                for prompt in (request.prompt, request.external_prompt):
                    if cutout:
                        self.assertIn("#FF00FF", prompt)
                        self.assertIn("No tile, plaque", prompt)
                    else:
                        self.assertNotIn("#FF00FF", prompt)

    def test_skill_icon_key_removes_background_and_holes_preserving_symbol(self):
        source = Image.new("RGB", (64, 64), (255, 0, 255))
        draw = ImageDraw.Draw(source)
        draw.rectangle((12, 12, 51, 51), fill=(210, 210, 210))
        draw.rectangle((24, 24, 39, 39), fill=(255, 0, 255))
        source.putpixel((11, 12), (255, 64, 255))
        data = BytesIO()
        source.save(data, format="PNG")
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "icon.png"
            save_scaled_png(data.getvalue(), target, max_pixels=64, remove_icon_background=True)
            with Image.open(target) as saved:
                self.assertEqual(saved.mode, "RGBA")
                self.assertEqual(saved.getpixel((0, 0))[3], 0)
                self.assertEqual(saved.getpixel((32, 32))[3], 0)
                self.assertEqual(saved.getpixel((16, 16)), (210, 210, 210, 255))
                self.assertGreater(saved.getpixel((11, 12))[3], 0)
                self.assertLess(saved.getpixel((11, 12))[3], 255)
            # Other image categories keep their colors and opaque backgrounds.
            save_scaled_png(data.getvalue(), target, max_pixels=64)
            with Image.open(target) as saved:
                self.assertEqual(saved.getpixel((0, 0)), (255, 0, 255))

    def test_skill_icon_key_preserves_existing_alpha(self):
        source = Image.new("RGBA", (64, 64), (255, 0, 255, 0))
        source.putpixel((32, 32), (120, 80, 40, 128))
        data = BytesIO()
        source.save(data, format="PNG")
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "icon.png"
            save_scaled_png(data.getvalue(), target, max_pixels=64, remove_icon_background=True)
            with Image.open(target) as saved:
                self.assertEqual(saved.tobytes(), source.tobytes())

    def test_import_detects_near_magenta_matte_in_jpeg(self):
        source = Image.new("RGB", (96, 120), (246, 4, 248))
        draw = ImageDraw.Draw(source)
        draw.rectangle((20, 12, 75, 119), fill=(80, 110, 140))
        draw.rectangle((36, 36, 59, 59), fill=(246, 4, 248))
        data = BytesIO()
        source.save(data, format="JPEG", quality=85)
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "portrait.png"
            save_scaled_png(data.getvalue(), target, allow_upscale=False, detect_icon_background=True)
            with Image.open(target) as saved:
                self.assertEqual(saved.size, source.size)
                self.assertEqual(saved.getpixel((4, 4))[3], 0)
                self.assertEqual(saved.getpixel((48, 48))[3], 0)
                with Image.open(data) as jpeg:
                    self.assertEqual(saved.getpixel((48, 84)), (*jpeg.getpixel((48, 84)), 255))

    def test_import_preserves_art_without_a_clear_magenta_matte(self):
        custom_art = Image.new("RGB", (64, 64), (80, 100, 120))
        ImageDraw.Draw(custom_art).rectangle((16, 16, 47, 47), fill=(255, 0, 255))
        frame = Image.new("RGB", (128, 128), (255, 0, 255))
        ImageDraw.Draw(frame).rectangle((1, 1, 126, 126), fill=(80, 100, 120))
        swatch = Image.new("RGB", (64, 64), (255, 0, 255))
        transparent = swatch.convert("RGBA")
        transparent.putpixel((32, 32), (80, 100, 120, 128))
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "portrait.png"
            for source in (custom_art, frame, swatch, transparent):
                with self.subTest(mode=source.mode, size=source.size, corner=source.getpixel((0, 0))):
                    data = BytesIO()
                    source.save(data, format="PNG")
                    save_scaled_png(
                        data.getvalue(), target, allow_upscale=False, detect_icon_background=True,
                    )
                    with Image.open(target) as saved:
                        self.assertEqual(saved.mode, source.mode)
                        self.assertEqual(saved.tobytes(), source.tobytes())

    def test_cutout_removes_dark_magenta_fringe_without_stripping_interior_purple(self):
        source = Image.new("RGB", (64, 64), (255, 0, 255))
        draw = ImageDraw.Draw(source)
        draw.rectangle((12, 12, 51, 51), fill=(180, 140, 90))
        # A dark, blended key fringe that the original RGB distance left opaque.
        draw.line((12, 12, 12, 51), fill=(180, 45, 170))
        draw.rectangle((28, 28, 35, 35), fill=(130, 30, 140))
        data = BytesIO()
        source.save(data, format="PNG")
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "cutout.png"
            save_scaled_png(data.getvalue(), target, max_pixels=64, remove_icon_background=True)
            with Image.open(target) as saved:
                r, g, b, alpha = saved.getpixel((12, 20))
                self.assertLess(alpha, 255)
                self.assertLessEqual(min(r, b), g)
                self.assertEqual(saved.getpixel((31, 31)), (130, 30, 140, 255))
                self.assertEqual(saved.getpixel((20, 20)), (180, 140, 90, 255))

    def test_cutout_cleans_spill_inside_holes_and_preserves_light_edge_detail(self):
        source = Image.new("RGB", (64, 64), (255, 0, 255))
        draw = ImageDraw.Draw(source)
        draw.rectangle((10, 10, 53, 53), fill=(200, 160, 100))
        draw.rectangle((24, 24, 39, 39), fill=(255, 0, 255))
        source.putpixel((23, 30), (180, 45, 170))
        source.putpixel((9, 20), (255, 64, 255))
        data = BytesIO()
        source.save(data, format="PNG")
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "cutout.png"
            save_scaled_png(data.getvalue(), target, max_pixels=64, remove_icon_background=True)
            with Image.open(target) as saved:
                r, g, b, alpha = saved.getpixel((23, 30))
                self.assertLess(alpha, 255)
                self.assertLessEqual(min(r, b), g)
                r, g, b, alpha = saved.getpixel((9, 20))
                self.assertEqual((r, g, b), (255, 255, 255))
                self.assertGreater(alpha, 0)
                self.assertLess(alpha, 128)

    def test_skill_icon_key_rejects_missing_background_or_empty_icon(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "icon.png"
            for color, error in [((70, 55, 40), "uniform magenta"), ((255, 0, 255), "only background")]:
                data = BytesIO()
                Image.new("RGB", (64, 64), color).save(data, format="PNG")
                with self.assertRaisesRegex(ValueError, error):
                    save_scaled_png(data.getvalue(), target, remove_icon_background=True)
                self.assertFalse(target.exists())

    def test_image_service_uses_image_only_model_request(self) -> None:
        captured: dict[str, object] = {}

        class _Interactions:
            sdk_configuration = types.SimpleNamespace(retry_config=types.SimpleNamespace(max_retries=4))
            def create(self, **kwargs):
                captured.update(kwargs)
                import base64
                return types.SimpleNamespace(
                    status="completed",
                    output_image=types.SimpleNamespace(
                        data=base64.b64encode(b"image-bytes").decode(), mime_type="image/png",
                    ),
                )

        fake_genai = types.ModuleType("google.genai")
        setattr(
            fake_genai,
            "Client",
            lambda **_kwargs: types.SimpleNamespace(interactions=_Interactions()),
        )
        fake_google = types.ModuleType("google")
        setattr(fake_google, "genai", fake_genai)
        request = VisualAssetRequest(
            subject_type="location",
            subject_key="glass market",
            display_name="Glass Market",
            description="Blue awnings over wet stone.",
        )

        with (
            patch.dict(
                "sys.modules",
                {
                    "google": fake_google,
                    "google.genai": fake_genai,
                },
            ),
            patch("ai_adventure.visual_assets.read_api_key", return_value="key"),
        ):
            data, mime_type = GeminiVisualAssetService(
                api_key_path=Path("api-key.txt"),
            ).generate(request)

        self.assertEqual(data, b"image-bytes")
        self.assertEqual(mime_type, "image/png")
        self.assertEqual(captured["model"], "gemini-3.1-flash-lite-image")
        self.assertFalse(captured["store"])
        self.assertEqual(captured["input"], request.prompt)
        self.assertNotIn("Glass Market", captured["input"])
        self.assertIn("Blue awnings over wet stone.", captured["input"])
        self.assertEqual(captured["response_format"], [{
            "type": "image", "aspect_ratio": "1:1", "image_size": "1K",
        }])

    def test_new_game_contract_mentions_visual_quality_without_image_schema_fields(self) -> None:
        prompt = build_gemini_new_game_prompt(
            {"packet_type": "new_game_setup", "requirements": {}}
        )
        schema_text = str(NEW_GAME_RESPONSE_JSON_SCHEMA).casefold()

        self.assertIn("do not add image fields", prompt.casefold())
        self.assertNotIn("image_prompt", schema_text)
        self.assertNotIn("image_url", schema_text)
        self.assertNotIn("image_base64", schema_text)

    def test_requests_cover_all_surfaces_and_link_introducing_messages(self) -> None:
        requests = build_visual_asset_requests(_VisualRepository())
        by_subject = {(request.subject_type, request.subject_key): request for request in requests}

        self.assertEqual(
            {subject_type for subject_type, _key in by_subject},
            {"player", "location", "inventory", "npc"},
        )
        self.assertEqual(by_subject[("player", "player_character")].message_ids, ("opening",))
        self.assertEqual(by_subject[("location", "glass market")].message_ids, ("turn-1",))
        self.assertEqual(by_subject[("inventory", "ripe banana")].message_ids, ("turn-1",))
        self.assertEqual(by_subject[("npc", "dock_warden")].message_ids, ("turn-2",))
        self.assertEqual(by_subject[("location", "glass market")].maximum_pixels, 1024)
        self.assertEqual(by_subject[("inventory", "ripe banana")].maximum_pixels, 1024)

    def test_requests_include_player_known_bestiary_creatures(self) -> None:
        class _BestiaryRepository(_VisualRepository):
            def list_bestiary_entries(self):
                return [
                    {
                        "creature_id": "mist_strider",
                        "name": "Mist-Strider",
                        "details": "A tall six-legged creature with translucent fur.",
                    }
                ]

            def list_mechanical_events(self):
                return [
                    *super().list_mechanical_events(),
                    {
                        "event_type": "BestiaryEntryUpsertedEvent",
                        "payload": {
                            "creature_id": "mist_strider",
                            "name": "Mist-Strider",
                        },
                        "status": "applied",
                        "message_id": "turn-3",
                    },
                ]

        requests = build_visual_asset_requests(_BestiaryRepository())
        creature = next(request for request in requests if request.subject_type == "bestiary")

        self.assertEqual(creature.subject_key, "mist_strider")
        self.assertEqual(creature.message_ids, ("turn-3",))
        self.assertEqual(creature.aspect_ratio, "1:1")
        self.assertIn("single non-human creature illustration", creature.prompt)

    def test_inventory_map_is_an_item_without_regional_map_instructions(self) -> None:
        class _MapRepository(_VisualRepository):
            def ensure_travel_locations(self):
                return [
                    {
                        "name": "Riverbend City",
                        "description": "A river city.",
                        "x_miles": 0,
                        "y_miles": 0,
                    },
                    {
                        "name": "Dark Forest",
                        "description": "A forest east of the city.",
                        "x_miles": 8,
                        "y_miles": 0,
                    },
                    {"name": "Oakhaven", "description": "A forbidden example."},
                ]

            def list_inventory_items(self):
                return [
                    {
                        "name": "Basic Regional Map",
                        "category": "Document",
                        "description": (
                            "A hand-inked parchment map showing Riverbend City and "
                            "surrounding roads and forests."
                        ),
                    }
                ]

        request = next(
            request
            for request in build_visual_asset_requests(_MapRepository())
            if request.subject_type == "inventory"
        )

        for prompt in (request.prompt, request.external_prompt):
            self.assertNotIn("Basic Regional Map", prompt)
            self.assertIn("hand-inked parchment map", prompt)
            self.assertNotIn('"Oakhaven"', prompt)
            self.assertNotIn("Dark Forest", prompt)
            self.assertNotIn("compass", prompt)
            self.assertNotIn("Directional relationships", prompt)
            self.assertNotIn("east is right", prompt)
            self.assertNotIn("x_miles", prompt)

    def test_book_prompt_uses_wordless_cover_and_omits_title(self) -> None:
        class BookRepository(_VisualRepository):
            def list_inventory_items(self):
                return [{"name": "Riverbank Vegetation Folio", "category": "Book",
                         "description": "A bound reference book about riverbank plants."}]

        request = next(r for r in build_visual_asset_requests(BookRepository())
                       if r.subject_type == "inventory")
        for prompt in (request.prompt, request.external_prompt):
            self.assertTrue(prompt.startswith("Create one inventory illustration"))
            self.assertNotIn("Riverbank Vegetation Folio", prompt)
            self.assertIn("A bound reference book about riverbank plants.", prompt)
            self.assertIn("Return only the image", prompt.splitlines()[0])
            self.assertIn("completely wordless", prompt)
            self.assertNotIn("Glass Market", prompt)
            self.assertNotIn("compass", prompt)
            self.assertNotIn("Directional relationships", prompt)

    def test_each_subject_starts_with_an_explicit_creation_task(self) -> None:
        for kind in ("player", "npc", "location", "inventory", "skill", "bestiary", "region_map"):
            with self.subTest(kind=kind):
                request = VisualAssetRequest(kind, "subject", "Test subject", "Visible details.")
                for prompt in (request.prompt, request.external_prompt):
                    self.assertTrue(prompt.startswith("Create one "))
                    self.assertIn("Return only the image", prompt.splitlines()[0])
                    self.assertNotIn("Test subject", prompt)
                    if kind != "region_map":
                        self.assertNotIn("known geography", prompt)

    def test_regional_map_has_its_own_geography_prompt(self) -> None:
        from ai_adventure.region_map import regional_map_request

        request = regional_map_request(_VisualRepository())
        self.assertEqual(request.prompt, request.external_prompt)
        self.assertIn("for the Travel tab", request.prompt)
        self.assertIn("north-up, top-down", request.prompt)
        self.assertNotIn("Glass Market", request.prompt)
        self.assertIn("site numbers as layout references only", request.prompt)
        self.assertNotIn("Optional lettering", request.prompt)

    def test_portrait_omits_subject_name_from_description_and_context(self) -> None:
        request = VisualAssetRequest(
            subject_type="npc",
            subject_key="mandel_cole",
            display_name="Mandel Cole",
            description="MANDEL COLE wears a rumpled suit and a dripping fedora.",
            world_context="Mandel Cole lives in a city with period-authentic 1940s vehicles.",
        )

        for prompt in (request.prompt, request.external_prompt):
            self.assertNotIn("mandel cole", prompt.casefold())
            self.assertNotIn("Reference identity", prompt)
            self.assertIn("a rumpled suit and a dripping fedora", prompt)
            self.assertIn("completely wordless", prompt)
        self.assertIn("period-authentic 1940s vehicles", request.prompt)
        self.assertEqual(request.display_name, "Mandel Cole")
        self.assertTrue(request.filename.startswith("mandel_cole_"))

    def test_filename_is_descriptive_bounded_and_versioned(self) -> None:
        request = VisualAssetRequest(
            subject_type="inventory",
            subject_key="ripe banana",
            display_name="Ripe Banana / Market Special!",
            description="A yellow banana.",
        )

        self.assertRegex(request.filename, r"^ripe_banana_market_special_[0-9a-f]{8}\.png$")
        self.assertLessEqual(len(request.filename), 77)
        self.assertEqual(descriptive_image_stem("***"), "generated_image")

    def test_image_prompt_carries_era_and_world_constraints(self) -> None:
        request = VisualAssetRequest(
            subject_type="inventory",
            subject_key="black sedan",
            display_name="Black Sedan",
            description="A plain black four-door car.",
            world_context=(
                "Genre: Detective mystery\n"
                "World context: Set in 1940; period-authentic vehicles only."
            ),
        )

        self.assertIn("1940", request.prompt)
        self.assertIn("period-authentic vehicles", request.prompt)
        self.assertIn("do not default to modern designs", request.prompt)

    def test_selected_style_is_in_every_prompt_and_asset_identity(self) -> None:
        digital = VisualAssetRequest(
            subject_type="location",
            subject_key="old_station",
            display_name="Old Station",
            description="A weathered rural station with faded paint.",
        )
        noir = VisualAssetRequest(
            subject_type="location",
            subject_key="old_station",
            display_name="Old Station",
            description="A weathered rural station with faded paint.",
            image_style="film_noir",
        )

        self.assertIn(
            "Selected visual style: film_noir (Film Noir)",
            noir.prompt,
        )
        self.assertIn("black-and-white film noir", noir.prompt)
        self.assertNotEqual(digital.asset_id, noir.asset_id)

    def test_identity_hash_ignores_volatile_world_summary(self) -> None:
        base = VisualAssetRequest(
            subject_type="player",
            subject_key="player_123",
            display_name="Avery Stone",
            description="A weathered traveler in a blue coat.",
            world_context="Genre: Mystery",
        )
        with_summary = VisualAssetRequest(
            subject_type="player",
            subject_key="player_123",
            display_name="Avery Stone",
            description="A weathered traveler in a blue coat.",
            world_context="Genre: Mystery\nPlayer-known world summary: A large city.",
        )

        self.assertEqual(base.asset_id, with_summary.asset_id)
        self.assertEqual(base.descriptor_hash, with_summary.descriptor_hash)

    def test_requests_apply_the_saved_style_to_every_subject(self) -> None:
        class _StyledRepository(_VisualRepository):
            def get_setting(self, key: str, default=None):
                if key == "images.style":
                    return "watercolor"
                return super().get_setting(key, default)

        requests = build_visual_asset_requests(_StyledRepository())

        self.assertTrue(requests)
        self.assertEqual({request.image_style for request in requests}, {"watercolor"})
        self.assertTrue(
            all(
                "Selected visual style: watercolor" in request.prompt
                for request in requests
            )
        )

    def test_requests_use_stable_entity_ids_and_save_grouped_filenames(self) -> None:
        class _IdentifiedRepository(_VisualRepository):
            db_path = Path("C:/saves/Example_Save/adventure.db")

            def get_setting(self, key: str, default=None):
                values = {
                    "player_name": "Kit Vale",
                    "player.appearance": "A short scout in pale armor.",
                    "player.id": "player_abc123",
                }
                return values.get(key, default)

            def ensure_travel_locations(self):
                return [
                    {
                        "name": "Glass Market",
                        "location_id": "loc_abc123",
                        "description": "Blue awnings over wet stone.",
                    }
                ]

            def list_inventory_items(self):
                return [
                    {
                        "name": "Canvas Backpack",
                        "category": "Container",
                        "description": "A worn canvas backpack.",
                        "metadata": {
                            "item_uuid": "item_abc123",
                            "basic_name": "Backpack",
                        },
                    }
                ]

        requests = build_visual_asset_requests(_IdentifiedRepository())
        by_type = {request.subject_type: request for request in requests}
        self.assertEqual(by_type["player"].subject_key, "player_abc123")
        self.assertEqual(by_type["location"].subject_key, "loc_abc123")
        self.assertEqual(by_type["inventory"].subject_key, "item_abc123")
        self.assertEqual(by_type["inventory"].basic_name, "Backpack")
        self.assertEqual(
            save_relative_image_filename(_IdentifiedRepository(), by_type["inventory"]),
            "example_save/inventory/canvas_backpack_"
            + by_type["inventory"].descriptor_hash[:8]
            + ".png",
        )

    def test_fuzzy_reuse_finds_a_compatible_inventory_image_in_another_save(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            saves_dir = root / "saves"
            source_repository = SaveRepository.create_new_save(saves_dir, "Source")
            target_repository = SaveRepository.create_new_save(saves_dir, "Target")
            source_repository.set_setting("world.genre", "Fantasy")
            target_repository.set_setting("world.genre", "fantasy")
            source_request = VisualAssetRequest(
                subject_type="inventory",
                subject_key="source_item",
                display_name="Canvas Backpack",
                description="Container. A worn canvas backpack with leather straps.",
                basic_name="Backpack",
            )
            source_filename = save_relative_image_filename(source_repository, source_request)
            source_path = root / "images" / source_filename
            source_path.parent.mkdir(parents=True)
            Image.new("RGB", (1024, 1024), (10, 20, 30)).save(source_path, format="PNG")
            source_repository.ensure_visual_asset(
                asset_id=source_request.asset_id,
                subject_type=source_request.subject_type,
                subject_key=source_request.subject_key,
                display_name=source_request.display_name,
                descriptor_hash=source_request.descriptor_hash,
                filename=source_filename,
                prompt="The filename and prompt must not be used for reuse decisions.",
                model="test",
                image_style=source_request.image_style,
                visual_description=source_request.description,
                basic_name=source_request.basic_name,
                resolution_tier=source_request.image_size,
                ready=True,
            )
            source_repository.set_visual_asset_status(source_request.asset_id, "ready")

            target_request = VisualAssetRequest(
                subject_type="inventory",
                subject_key="target_item",
                display_name="Leather Canvas Backpack",
                description="Container. A worn canvas backpack with leather straps and a brass buckle.",
                basic_name="Backpack",
            )
            reusable = find_reusable_inventory_asset(
                images_dir=root / "images",
                saves_dir=saves_dir,
                repository=target_repository,
                request=target_request,
            )

            self.assertIsNotNone(reusable)
            assert reusable is not None
            self.assertEqual(reusable["source_path"], source_path)
            target_repository.set_setting("world.genre", "Cyberpunk")
            self.assertIsNone(find_reusable_inventory_asset(
                images_dir=root / "images", saves_dir=saves_dir,
                repository=target_repository, request=target_request,
            ))
            target_repository.set_setting("world.genre", "Fantasy")

            mismatched_style = VisualAssetRequest(
                subject_type="inventory",
                subject_key="target_item_watercolor",
                display_name="Leather Canvas Backpack",
                description=(
                    "Container. A worn canvas backpack with leather straps and a brass buckle."
                ),
                image_style="watercolor",
            )
            self.assertIsNone(
                find_reusable_inventory_asset(
                    images_dir=root / "images",
                    saves_dir=saves_dir,
                    repository=target_repository,
                    request=mismatched_style,
                )
            )

            # Older versions cached the full genre list with the legacy spelling.
            with source_repository.transaction() as connection:
                connection.execute("UPDATE visual_assets SET image_genre = ? WHERE asset_id = ?",
                                   ("cyberpunk_rpg_science_fiction", source_request.asset_id))
            target_repository.set_setting("world.genre", "Cyberpunk, RPG, Sci-Fi")
            reusable = find_reusable_inventory_asset(
                images_dir=root / "images", saves_dir=saves_dir,
                repository=target_repository, request=target_request,
            )
            self.assertIsNotNone(reusable)
            self.assertEqual(reusable["source_path"], source_path)

    def test_save_assigns_player_and_location_ids(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = SaveRepository.create_new_save(Path(temp_dir), "Identity Test")
            repository.set_travel_locations(
                [{"name": "Old Station", "description": "A weathered station."}]
            )

            player_id = repository.get_player_id()
            locations = repository.get_travel_locations()

            self.assertRegex(player_id, r"^player_[0-9a-f]{32}$")
            self.assertRegex(str(locations[0]["location_id"]), r"^loc_[0-9a-f]{32}$")
            self.assertEqual(locations[0]["name"], "Old Station")

    def test_location_and_item_prompts_keep_the_subject_free_of_people(self) -> None:
        location_prompt = VisualAssetRequest(
            subject_type="location",
            subject_key="homely town",
            display_name="Homely Town",
            description="A welcoming town with warm lights and narrow streets.",
        ).prompt.casefold()
        item_prompt = VisualAssetRequest(
            subject_type="inventory",
            subject_key="silver pen",
            display_name="Silver Pen",
            description="A slim silver pen with a blue enamel cap.",
        ).prompt.casefold()

        self.assertIn("do not include any people", location_prompt)
        self.assertIn("never as a request to depict a human", location_prompt)
        self.assertIn("by itself", item_prompt)
        self.assertIn("do not show a person, face, body, hand, arm", item_prompt)

    def test_inventory_image_prompt_uses_one_quantity_neutral_representative_item(self) -> None:
        request = VisualAssetRequest(
            subject_type="inventory",
            subject_key="glass_vial",
            display_name="Glass Vial",
            description="A clear glass vial with a cork stopper.",
        )

        self.assertIn("exactly one representative item", request.prompt)
        self.assertIn("never depict a stack, group, or repeated copies", request.prompt)
        self.assertIn("generic item-trait metadata", request.prompt)

    def test_image_prompts_avoid_synthetic_visual_tells(self) -> None:
        prompt = VisualAssetRequest(
            subject_type="location",
            subject_key="old_station",
            display_name="Old Station",
            description="A weathered rural station with faded paint.",
        ).prompt.casefold()

        for phrase in (
            "avoid excessive drop shadows",
            "perfect symmetry",
            "dramatic cinematic color grading",
            "overly saturated colors",
            "unnaturally clean or flawless surfaces",
            "small imperfections",
        ):
            self.assertIn(phrase, prompt)

    def test_scaled_cache_is_a_small_rgb_jpeg(self) -> None:
        source = Image.new("RGBA", (1200, 800), (240, 220, 30, 255))
        image_bytes = BytesIO()
        source.save(image_bytes, format="PNG")

        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "ripe_banana.jpg"
            width, height = save_scaled_jpeg(image_bytes.getvalue(), target)

            self.assertLessEqual(max(width, height), DISPLAY_IMAGE_MAX_PIXELS)
            with Image.open(target) as saved:
                self.assertEqual(saved.format, "JPEG")
                self.assertEqual(saved.mode, "RGB")
                self.assertEqual(saved.size, (width, height))

    def test_scaled_cache_is_a_1k_rgb_png(self) -> None:
        source = Image.new("RGB", (1200, 800), (240, 220, 30))
        image_bytes = BytesIO()
        source.save(image_bytes, format="PNG")

        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "location.png"
            width, height = save_scaled_png(
                image_bytes.getvalue(),
                target,
                max_pixels=1024,
            )
            self.assertEqual((width, height), (1024, 683))
            with Image.open(target) as saved:
                self.assertEqual(saved.format, "PNG")
                self.assertEqual(saved.mode, "RGB")
                self.assertEqual(saved.size, (width, height))

    def test_png_cache_preserves_transparent_and_translucent_pixels(self) -> None:
        source = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        source.putpixel((32, 32), (255, 20, 10, 128))
        data = BytesIO()
        source.save(data, format="PNG")
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "icon.png"
            save_scaled_png(data.getvalue(), target, max_pixels=64)
            with Image.open(target) as saved:
                self.assertEqual(saved.mode, "RGBA")
                self.assertEqual(saved.getpixel((0, 0)), (0, 0, 0, 0))
                self.assertEqual(saved.getpixel((32, 32)), (255, 20, 10, 128))

    def test_upload_scaling_keeps_small_images_and_shrinks_large_images(self) -> None:
        for source_size, expected_size in [((32, 32), (32, 32)), ((600, 400), (600, 400)), ((2048, 1024), (1024, 512))]:
            with self.subTest(source_size=source_size), tempfile.TemporaryDirectory() as directory:
                original = Path(directory) / "original.png"
                target = Path(directory) / "cache" / "copy.png"
                Image.new("RGBA", source_size, (200, 10, 50, 100)).save(original)
                original_bytes = original.read_bytes()
                dimensions = save_scaled_png(original_bytes, target, allow_upscale=False)
                self.assertEqual(dimensions, expected_size)
                self.assertEqual(original.read_bytes(), original_bytes)
                with Image.open(target) as saved:
                    self.assertEqual(saved.mode, "RGBA")
                    self.assertEqual(saved.getpixel((0, 0))[3], 100)

    def test_png_cache_preserves_palette_transparency_when_resized(self) -> None:
        source = Image.new("P", (32, 32), 0)
        source.putpalette([0, 0, 0, 255, 0, 0] + [0] * 762)
        source.paste(1, (8, 8, 24, 24))
        data = BytesIO()
        source.save(data, format="PNG", transparency=0)
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "icon.png"
            save_scaled_png(data.getvalue(), target, max_pixels=128)
            with Image.open(target) as saved:
                self.assertEqual(saved.mode, "RGBA")
                self.assertEqual(saved.size, (128, 128))
                self.assertEqual(saved.getpixel((0, 0))[3], 0)
                self.assertEqual(saved.getpixel((64, 64))[3], 255)

    def test_repository_persists_structured_visual_asset_metadata(self) -> None:
        request = VisualAssetRequest(
            subject_type="location",
            subject_key="glass_market",
            display_name="Glass Market",
            description="Blue awnings over wet stone.",
            image_style="watercolor",
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = SaveRepository.create_new_save(Path(temp_dir), "Metadata")
            record = repository.ensure_visual_asset(
                asset_id=request.asset_id,
                subject_type=request.subject_type,
                subject_key=request.subject_key,
                display_name=request.display_name,
                descriptor_hash=request.descriptor_hash,
                filename=save_relative_image_filename(repository, request),
                prompt="Prompt text is not the reuse metadata source.",
                model="test",
                image_style=request.image_style,
                visual_description=request.description,
                resolution_tier=request.image_size,
            )

            self.assertEqual(record["image_style"], "watercolor")
            self.assertEqual(record["visual_description"], request.description)
            self.assertEqual(record["basic_name"], "")
            self.assertEqual(record["resolution_tier"], "1K")

    def test_basic_item_name_reuses_variants_with_different_display_adjectives(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            saves_dir = root / "saves"
            source_repository = SaveRepository.create_new_save(saves_dir, "Source")
            target_repository = SaveRepository.create_new_save(saves_dir, "Target")
            source_repository.set_setting("world.genre", "Detective")
            target_repository.set_setting("world.genre", "Detective")
            source_request = VisualAssetRequest(
                subject_type="inventory",
                subject_key="source_fedora",
                display_name="Grey Felt Fedora",
                basic_name="Fedora",
                description="Armor. A grey felt fedora with a black ribbon band.",
            )
            source_filename = save_relative_image_filename(source_repository, source_request)
            source_path = root / "images" / source_filename
            source_path.parent.mkdir(parents=True)
            Image.new("RGB", (1024, 1024), (30, 30, 30)).save(source_path, format="PNG")
            source_repository.ensure_visual_asset(
                asset_id=source_request.asset_id,
                subject_type=source_request.subject_type,
                subject_key=source_request.subject_key,
                display_name=source_request.display_name,
                descriptor_hash=source_request.descriptor_hash,
                filename=source_filename,
                prompt="unused",
                model="test",
                image_style=source_request.image_style,
                visual_description=source_request.description,
                basic_name=source_request.basic_name,
                resolution_tier=source_request.image_size,
                ready=True,
            )
            source_repository.set_visual_asset_status(source_request.asset_id, "ready")

            target_request = VisualAssetRequest(
                subject_type="inventory",
                subject_key="target_fedora",
                display_name="Wide Brimmed Fedora",
                basic_name="Fedora",
                description="Armor. A dark felt fedora with a black ribbon band.",
            )
            reusable = find_reusable_inventory_asset(
                images_dir=root / "images",
                saves_dir=saves_dir,
                repository=target_repository,
                request=target_request,
            )

            self.assertIsNotNone(reusable)

    def test_map_named_inventory_assets_use_the_1k_image_tier(self) -> None:
        request = VisualAssetRequest(
            subject_type="inventory",
            subject_key="regional_map",
            display_name="Regional Map",
            description="A hand-inked map of the surrounding settlements.",
        )

        self.assertFalse(request.is_large_format)
        self.assertEqual(request.image_size, "1K")
        self.assertEqual(request.maximum_pixels, 1024)

    def test_repository_tracks_reuse_messages_failures_and_paid_attempts(self) -> None:
        request = VisualAssetRequest(
            subject_type="inventory",
            subject_key="ripe banana",
            display_name="Ripe Banana",
            description="A curved yellow fruit.",
            message_ids=("turn-1",),
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = SaveRepository.create_new_save(Path(temp_dir), "Images")
            record = repository.ensure_visual_asset(
                asset_id=request.asset_id,
                subject_type=request.subject_type,
                subject_key=request.subject_key,
                display_name=request.display_name,
                descriptor_hash=request.descriptor_hash,
                filename=request.filename,
                prompt=request.prompt,
                model="gemini-3.1-flash-lite-image",
                message_ids=request.message_ids,
            )
            self.assertEqual(record["status"], "queued")

            repository.set_visual_asset_status(request.asset_id, "generating")
            repository.set_visual_asset_status(request.asset_id, "failed", error_message="quota")
            self.assertEqual(repository.visual_asset_generation_count(), 1)
            self.assertEqual(repository.reset_failed_visual_assets(), 1)

            repository.set_visual_asset_status(request.asset_id, "generating")
            self.assertEqual(repository.visual_asset_generation_count(), 2)

            repository.set_visual_asset_status(
                request.asset_id,
                "ready",
                width=384,
                height=384,
            )
            ready = repository.get_visual_asset("inventory", "RIPE BANANA")
            self.assertIsNotNone(ready)
            assert ready is not None
            self.assertEqual(ready["filename"], request.filename)
            linked = repository.list_visual_assets_for_message("turn-1")
            self.assertEqual([asset["asset_id"] for asset in linked], [request.asset_id])

    def test_repository_persists_skipped_initial_image_without_retrying_it(self) -> None:
        request = VisualAssetRequest(
            subject_type="player",
            subject_key="player_1",
            display_name="Kit Vale",
            description="A short scout in pale armor.",
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = SaveRepository.create_new_save(Path(temp_dir), "Skipped")
            repository.ensure_visual_asset(
                asset_id=request.asset_id,
                subject_type=request.subject_type,
                subject_key=request.subject_key,
                display_name=request.display_name,
                descriptor_hash=request.descriptor_hash,
                filename=request.filename,
                prompt=request.prompt,
                model="test",
            )
            repository.set_visual_asset_status(request.asset_id, "skipped")

            record = repository.get_visual_asset_by_id(request.asset_id)
            self.assertIsNotNone(record)
            assert record is not None
            self.assertEqual(record["status"], "skipped")
            self.assertEqual(repository.reset_failed_visual_assets(), 0)

    def test_repository_accepts_bestiary_visual_assets(self) -> None:
        request = VisualAssetRequest(
            subject_type="bestiary",
            subject_key="mist_strider",
            display_name="Mist-Strider",
            description="A tall six-legged creature with translucent fur.",
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = SaveRepository.create_new_save(Path(temp_dir), "Images")
            record = repository.ensure_visual_asset(
                asset_id=request.asset_id,
                subject_type=request.subject_type,
                subject_key=request.subject_key,
                display_name=request.display_name,
                descriptor_hash=request.descriptor_hash,
                filename=request.filename,
                prompt=request.prompt,
                model="gemini-3.1-flash-lite-image",
            )

            self.assertEqual(record["subject_type"], "bestiary")
            self.assertEqual(record["subject_key"], "mist_strider")


if __name__ == "__main__":
    unittest.main()
