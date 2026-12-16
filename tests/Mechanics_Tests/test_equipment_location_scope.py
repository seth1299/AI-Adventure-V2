import os
import json
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication
from ai_adventure.ai.gemini_service import build_new_game_response_schema, build_story_response_schema
from ai_adventure.application.new_game_service import _travel_locations_for_save
from ai_adventure.events.event_applier import EventApplier
from ai_adventure.container_flow import container_event_issues
from ai_adventure.inventory_storage import inventory_access
from ai_adventure.items import item_is_valid_for_slot
from ai_adventure.locations import normalize_known_location
from ai_adventure.persistence.save_repository import SaveRepository
from ai_adventure.ui.screens.character import CharacterScreen
from ai_adventure.ui.screens.inventory import InventoryScreen
from ai_adventure.ui.screens.travel import TravelScreen
from ai_adventure.ui.new_game_form_helpers import _append_starting_location_table_row, _starting_locations_from_table
from ai_adventure.ui.table_helpers import _AppTableWidget


class EquipmentLocationScopeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.repo = SaveRepository.create_new_save(Path(directory.name), "Scope")
        self.repo.set_state_value("location", "North America")
        self.repo.set_travel_locations([{"name": "North America", "location_scope": "broad"},
                                        {"name": "Hideout", "location_scope": "specific"}])
        self.repo.replace_inventory_items([
            {"name": "Dagger", "category": "Weapon", "weapon_hands": "one-handed", "quantity": 1},
            {"name": "Rations", "category": "Food", "quantity": 1},
            {"name": "Backpack", "category": "Container", "quantity": 1, "weight_lb": 2,
             "carrying_capacity_lb": 20, "container": {"is_open": True, "contents_initialized": True}},
        ])

    def test_hand_slot_validation_rejects_food_preserves_weapons_and_bags(self):
        items = {item["name"]: item for item in self.repo.list_inventory_items()}
        for slot in ["Main Hand", "Off Hand"]:
            self.assertTrue(item_is_valid_for_slot(items["Dagger"], slot))
            self.assertFalse(item_is_valid_for_slot(items["Rations"], slot))
            self.assertFalse(item_is_valid_for_slot(items["Backpack"], slot))
        self.assertTrue(item_is_valid_for_slot(items["Backpack"], "Back"))
        self.repo.set_player_equipment({"Main Hand": "Rations"})
        self.assertNotIn("Rations", self.repo.get_player_equipment().values())

    def test_character_scroll_and_inventory_equipment_dropdowns(self):
        screen = CharacterScreen()
        self.addCleanup(screen.close)
        screen.set_repository(self.repo)
        screen.resize(800, 500)
        screen.show()
        self.app.processEvents()
        inventory = InventoryScreen()
        self.addCleanup(inventory.close)
        inventory.set_repository(self.repo)
        combo = inventory.equipment_combos["Main Hand"]
        self.assertNotIn("Rations", [combo.itemText(i) for i in range(combo.count())])
        self.assertGreater(screen.sheet_scroll.verticalScrollBar().maximum(), 0)
        self.assertGreaterEqual(screen.profile_backstory_display.viewport().height(),
                                screen.profile_backstory_display.document().size().height())
        self.assertIn("2 / 50 lb", inventory.carrying_label.text())
        before = self.repo.inventory_load()
        self.repo.set_player_equipment({"Back": "Backpack"})
        self.assertEqual(before["capacity_lb"], self.repo.inventory_load()["capacity_lb"])

    def test_belt_equips_only_attachable_gear_and_shares_one_slot(self):
        self.repo.add_inventory_item("Tool Belt", "Equipment", 1, "A belt with pockets.")
        self.repo.add_inventory_item("Lantern", "Tool", 1, "A lantern with a carabiner.")
        inventory = InventoryScreen()
        self.addCleanup(inventory.close)
        inventory.set_repository(self.repo)
        belt = inventory.equipment_combos["Belt"]
        self.assertEqual({belt.itemData(i) for i in range(belt.count())}, {"", "Tool Belt", "Lantern"})
        belt.setCurrentIndex(belt.findData("Tool Belt"))
        self.assertEqual(self.repo.get_player_equipment()["Belt"], "Tool Belt")
        self.assertTrue(next(pool for pool in self.repo.inventory_load()["cargo"].values()
                             if pool["name"] == "Tool Belt")["equipped"])
        belt.setCurrentIndex(belt.findData("Lantern"))
        self.assertEqual(self.repo.get_player_equipment()["Belt"], "Lantern")
        self.assertFalse(next(item for item in self.repo.list_inventory_items() if item["name"] == "Tool Belt")["equipped"])

    def test_broad_storage_is_rejected_and_specific_site_round_trip_works(self):
        dagger = self.repo.list_inventory_items()[0]
        self.assertNotIn(("Leave at North America", "North America"), self.repo.inventory_move_destinations(dagger["id"]))
        with self.assertRaisesRegex(ValueError, "precise place"):
            self.repo.move_inventory_item(dagger["id"], "North America")
        self.repo.set_state_value("location", "Hideout")
        self.repo.move_inventory_item(dagger["id"], "Hideout")
        self.assertTrue(self.repo.inventory_access()[dagger["id"]]["available"])
        self.repo.set_state_value("location", "North America")
        self.assertFalse(self.repo.inventory_access()[dagger["id"]]["available"])
        self.repo.set_state_value("location", "Hideout")
        self.repo.move_inventory_item(dagger["id"], "actively_carried")

    def test_items_recorded_at_broad_area_are_not_available_on_arrival(self):
        rows = [{"id": "1", "name": "Dagger", "storage_location": "North America", "metadata": {}}]
        self.assertFalse(inventory_access(rows, "North America", self.repo.get_travel_locations())["1"]["available"])
        self.assertFalse(inventory_access(rows, "North America")["1"]["available"])

    def test_event_move_rejects_broad_and_new_site_can_be_established_in_same_batch(self):
        applier = EventApplier(self.repo)
        move = {"type": "InventoryItemModifiedEvent", "payload": {
            "target_name": "Dagger", "new_storage_location": "North America"}}
        self.assertEqual(applier.apply_event(move).status, "skipped")
        events = [
            {"type": "LocationUpsertedEvent", "payload": {
                "name": "Safe Room", "location_scope": "specific", "x_miles": 0, "y_miles": 0}},
            {"type": "StatusUpdatedEvent", "payload": {"location": "Safe Room", "minutes_passed": 0}},
            {"type": "InventoryItemModifiedEvent", "payload": {
                "target_name": "Dagger", "new_storage_location": "Safe Room"}},
        ]
        context = {"state": {"scene": {"location": "North America"},
                    "travel": {"locations": self.repo.get_travel_locations()},
                    "inventory": {"items": self.repo.list_inventory_items()}}}
        self.assertEqual(container_event_issues(events, context), [])
        results = applier.apply_events(events)
        self.assertTrue(all(result.status == "applied" for result in results))
        self.assertEqual(next(i for i in self.repo.list_inventory_items() if i["name"] == "Dagger")["storage_location"], "Safe Room")

    def test_scope_round_trip_and_sublocation_does_not_imply_specific(self):
        broad = normalize_known_location({"name": "District", "is_sublocation": True, "parent_location": "City"})
        self.assertEqual(broad.location_scope, "broad")
        table = _AppTableWidget(0, 7)
        self.addCleanup(table.close)
        _append_starting_location_table_row(table, {"name": "Hideout", "location_scope": "specific"}, 1, lambda _: None)
        self.assertEqual(_starting_locations_from_table(table)[0]["location_scope"], "specific")
        self.repo.upsert_travel_location({"name": "Hideout", "description": "A small room"})
        self.assertEqual(self.repo.find_travel_location("Hideout")["location_scope"], "specific")
        reopened = SaveRepository(self.repo.db_path)
        self.assertEqual(reopened.find_travel_location("Hideout")["location_scope"], "specific")

    def test_travel_scope_can_be_marked_explicitly(self):
        screen = TravelScreen(playtesting_tools=True)
        self.addCleanup(screen.close)
        screen.set_repository(self.repo)
        screen.scope_selector.setCurrentIndex(screen.scope_selector.findData("specific"))
        self.assertEqual(self.repo.find_travel_location("North America")["location_scope"], "specific")

    def test_gemini_creation_and_story_require_scope(self):
        creation = build_new_game_response_schema({})
        self.assertIn("location_scope", creation["properties"]["locations"]["items"]["required"])
        story = build_story_response_schema({"selection": {"tags": ["travel"]}})
        branches = story["properties"]["events"]["items"]["anyOf"]
        location = next(b for b in branches if b["properties"]["type"]["enum"] == ["LocationUpsertedEvent"])
        self.assertIn("location_scope", location["properties"]["payload"]["required"])

    def test_creation_service_preserves_authored_scope_with_missing_or_renamed_result(self):
        from types import SimpleNamespace
        setup = {"starting_locations": [{"name": "My Room", "location_mode": "exact", "location_scope": "specific"}]}
        rows = _travel_locations_for_save([], setup, SimpleNamespace(start_location=""))
        self.assertEqual(rows[0]["location_scope"], "specific")
        setup["starting_locations"][0]["location_mode"] = "suggestion"
        rows = _travel_locations_for_save([{"name": "Safe Room", "source_index": 0, "location_scope": "broad"}], setup, SimpleNamespace(start_location=""))
        self.assertEqual(rows[0]["name"], "Safe Room")
        self.assertEqual(rows[0]["location_scope"], "specific")

    def test_new_game_parser_keeps_ai_scope_when_template_has_no_explicit_choice(self):
        from ai_adventure.ai.gemini_service import parse_gemini_new_game_response
        from ai_adventure.inventory_storage import inventory_access

        for authored, expected in ((None, "specific"), ("broad", "broad"), ("specific", "specific")):
            with self.subTest(authored=authored):
                requested = {"name": "My Cottage", "location_mode": "suggestion"}
                if authored is not None:
                    requested["location_scope"] = authored
                setup = {"starting_locations": [requested]}
                result = parse_gemini_new_game_response(json.dumps({
                    "world_summary": "A cottage outside a city.",
                    "start_location": "Meadowview Cottage", "weather": "Clear",
                    "introductory_message": "You sit beside the cottage hearth.",
                    "locations": [{"name": "Meadowview Cottage", "source_index": 0,
                                   "description": "A single-story home with a workshop.",
                                   "location_scope": "specific", "x_miles": -2.5, "y_miles": 1}],
                }), setup_packet={"setup": setup})
                rows = _travel_locations_for_save(result.locations, setup, result)
                self.assertEqual(rows[0]["location_scope"], expected)
                access = inventory_access([{"id": "loom", "storage_location": "Meadowview Cottage"}],
                                          "Meadowview Cottage", rows)
                self.assertEqual(access["loom"]["available"], expected == "specific")

