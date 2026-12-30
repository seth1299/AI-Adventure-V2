import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PySide6.QtCore import QEventLoop, QObject, QTimer, Signal
from PySide6.QtGui import QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QPushButton, QWizard, QWizardPage

from ai_adventure.app.api_key_store import read_api_key
from ai_adventure.app.app_paths import AppPaths
from ai_adventure.application.new_game_service import NewGameService
from ai_adventure.application.opening_request import OpeningRequest, opening_request_path
from ai_adventure.new_game_ideas import idea_candidates
from ai_adventure.new_game_setup import normalize_new_game_setup
from ai_adventure.persistence.save_repository import SaveRepository
from ai_adventure.ui.image_sources import NewGameImageSourceDialog
from ai_adventure.ui.main_window import MainWindow
from ai_adventure.ui.dialogues import MainMenuSettingsDialog
from ai_adventure.ui.new_game_ideas import NewGameIdeaDialog
from ai_adventure.ui.wizards.new_game import NewGameWizard
from ai_adventure.ui.workers.visual_assets import _VisualAssetCoordinator
from ai_adventure.visual_assets import VisualAssetRequest
from tests.qt_test_case import QtTestCase


class NewGameOpeningTests(QtTestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_wizard_ideas_are_filtered_copyable_and_do_not_replace_inputs(self):
        paths = self.window.app_paths
        for simple, genre, gender, sample_name in (
            (True, "Fantasy", "Female", "Mira Alderwell"),
            (False, "Detective/Mystery", "Nonbinary", "Robin Vale"),
        ):
            with self.subTest(simple=simple):
                wizard = NewGameWizard(
                    simple=simple, tts_enabled=False, api_key_path=paths.gemini_api_key_path,
                    terms_acceptance_path=paths.gemini_terms_acceptance_path,
                )
                self.addCleanup(wizard.close)
                wizard.genre_input.setText(genre)
                wizard.character_gender_combo.setCurrentText(gender)
                wizard.character_name_input.setText("Keep this name")
                wizard.backstory_input.setPlainText("Keep this backstory")
                before = wizard.build_setup()
                names = idea_candidates("character_name", genre, gender)
                self.assertIn(sample_name, names)
                self.assertNotIn("Cassian Holt", names)

                def inspect(dialog):
                    first = dialog.preview.toPlainText()
                    self.assertIn(first, names)
                    self.assertTrue(dialog.preview.isReadOnly())
                    QTest.keyClicks(dialog.preview, "Typing cannot alter this")
                    self.assertEqual(dialog.preview.toPlainText(), first)
                    dialog.reroll_button.click()
                    second = dialog.preview.toPlainText()
                    self.assertIn(second, names)
                    self.assertNotEqual(second, first)
                    cursor = dialog.preview.textCursor()
                    cursor.setPosition(0)
                    cursor.setPosition(4, QTextCursor.MoveMode.KeepAnchor)
                    dialog.preview.setTextCursor(cursor)
                    dialog.copy_button.click()
                    self.assertEqual(self.app.clipboard().text(), second[:4])
                    return QDialog.DialogCode.Rejected

                with patch.object(NewGameIdeaDialog, "exec", inspect):
                    wizard.findChild(QPushButton, "idea_character_name").click()
                self.assertEqual(wizard.build_setup(), before)
                self.assertFalse(wizard.character_gender_combo.isEditable())

                if simple:
                    def browse(dialog):
                        for topic in ("location", "skill"):
                            dialog.topic_combo.setCurrentIndex(dialog.topic_combo.findData(topic))
                            self.assertIn(dialog.preview.toPlainText(), idea_candidates(topic, genre))
                        return QDialog.DialogCode.Rejected

                    more = next(button for button in wizard.findChildren(QPushButton)
                                if button.text() == "More Ideas…")
                    with patch.object(NewGameIdeaDialog, "exec", browse):
                        more.click()
                    self.assertEqual(wizard.build_setup(), before)
                else:
                    for topic in ("location", "skill", "npc", "quest", "item", "opening", "backstory"):
                        self.assertIsNotNone(wizard.findChild(QPushButton, f"idea_{topic}"))
                    wizard.load_setup({
                        **before, "character": {**before["character"], "gender_identity": "Agender"},
                    })
                    self.assertEqual(wizard.build_setup()["character"]["gender_identity"], "Agender")

    def test_simple_wizard_saves_presets_and_reuses_local_key_and_terms(self):
        paths = self.window.app_paths
        wizard_args = {
            "api_key_path": paths.gemini_api_key_path,
            "terms_acceptance_path": paths.gemini_terms_acceptance_path,
        }
        wizard = NewGameWizard(simple=True, **wizard_args)
        self.addCleanup(wizard.close)
        self.assertEqual([wizard.page(i).title() for i in wizard.pageIds()],
                         ["Adventure Premise", "Game Master and Images", "TTS", "Content Safety", "Google Gemini API Key"])
        default = wizard.build_setup()
        self.assertEqual(default["ai_settings"]["text_model"], "gemini-3.5-flash-lite")
        self.assertFalse(default["images"]["enabled"])
        wizard.genre_input.setText("Fantasy")
        wizard.character_name_input.setText("Ada")
        wizard.world_context_input.setPlainText("The Northwatch guards the Glass Road.")
        wizard.simple_gm_combo.setCurrentIndex(1)
        wizard.simple_image_combo.setCurrentIndex(1)
        self.assertEqual(wizard.build_setup()["images"]["model"], "gemini-3.1-flash-lite-image")
        wizard.simple_image_combo.setCurrentIndex(2)
        wizard.model_content_combo.set_selected_categories([])
        wizard.additional_ai_context_input.setPlainText("Avoid spiders.")
        setup = wizard.build_setup()
        self.assertEqual(setup["ai_settings"]["text_model"], "gemini-3.6-flash")
        self.assertEqual(setup["ai_settings"]["allowed_content_categories"], [])
        self.assertEqual(setup["ai_settings"]["additional_context"], "Avoid spiders.")
        self.assertEqual(setup["images"]["model"], "gemini-nano-banana-3")
        self.assertTrue(setup["images"]["enabled"])
        self.assertEqual(setup["character"]["name"], "Ada")
        self.assertEqual(setup["world_context"], "The Northwatch guards the Glass Road.")

        wizard.restart()
        for _ in range(4):
            wizard.next()
        key_page = wizard.currentPage()
        key_page.api_key_input.setText("offline-original")
        self.assertFalse(key_page.isComplete())
        key_page.terms_checkbox.setChecked(True)
        key_page.security_checkbox.setChecked(True)
        wizard.button(QWizard.WizardButton.FinishButton).click()
        self.assertEqual(wizard.result(), QDialog.DialogCode.Accepted)
        self.assertEqual(read_api_key(paths.gemini_api_key_path), "offline-original")
        receipt = paths.gemini_terms_acceptance_path.read_bytes()

        for simple in (False, True):
            new_wizard = NewGameWizard(simple=simple, **wizard_args)
            self.addCleanup(new_wizard.close)
            self.assertIsNone(new_wizard.api_key_page)
            self.assertNotIn(
                "Google Gemini API Key",
                [page.title() for page in new_wizard.findChildren(QWizardPage)],
            )

        def manage_key(dialog):
            dialog.restart()
            page = dialog.currentPage()
            self.assertTrue(page.isComplete())
            self.assertTrue(page.terms_checkbox.isHidden())
            page.api_key_input.setText("offline-replacement")
            dialog.button(QWizard.WizardButton.FinishButton).click()
            return dialog.result()

        def settings(dialog):
            dialog.gemini_key_button.click()
            return QDialog.DialogCode.Rejected

        with patch.object(MainMenuSettingsDialog, "exec", settings), \
                patch.object(QWizard, "exec", manage_key):
            self.window.open_main_menu_settings()
        self.assertEqual(read_api_key(paths.gemini_api_key_path), "offline-replacement")
        self.assertEqual(paths.gemini_terms_acceptance_path.read_bytes(), receipt)

        def start_simple(dialog):
            dialog.restart()
            dialog.title_input.setText("Quick Adventure")
            for _ in dialog.pageIds()[1:]:
                dialog.next()
            dialog.button(QWizard.WizardButton.FinishButton).click()
            return dialog.result()

        self.window.playtesting_build = False
        self.window.ai_enabled = False
        with patch.object(self.window, "_choose_new_game_template_setup", return_value=("simple", None, None)), \
                patch.object(NewGameWizard, "exec", start_simple):
            self.window.start_new_game_wizard()
        created = self.window.active_repository
        self.assertEqual(created.get_meta("title"), "Quick Adventure")
        self.assertTrue(created.get_setting("new_game.simple_setup"))
        self.assertFalse(created.get_setting("images.enabled"))

    def test_wizard_save_as_tracks_last_successful_template_name(self):
        from PySide6.QtWidgets import QInputDialog, QMessageBox
        from ai_adventure.new_game_templates import load_new_game_templates, save_new_game_template

        self.window.playtesting_build = False
        path = self.window.app_paths.new_game_templates_path
        save_new_game_template(path, self.setup, template_name="Original")
        original_setup = load_new_game_templates(path, normalize_setups=False)[0].setup
        wizard = Mock()
        wizard.build_setup.return_value = self.setup

        def use_wizard():
            save = wizard_type.call_args.kwargs["on_save_as"]
            self.assertTrue(save(self.setup))
            self.assertEqual(prompt.call_args.args[-1], "Original")
            self.assertFalse(save(self.setup))  # Cancelled naming dialog.
            self.assertEqual(prompt.call_args.args[-1], "New Copy")
            with patch("ai_adventure.ui.main_window.save_new_game_template", return_value=False):
                self.assertFalse(save(self.setup))
            self.assertEqual(prompt.call_args.args[-1], "New Copy")
            self.assertTrue(save(self.setup))
            self.assertEqual(prompt.call_args.args[-1], "New Copy")
            edited = normalize_new_game_setup({**self.setup, "game_style": "Saved directly without a popup"})
            wizard.build_setup.return_value = edited
            prompt_count, confirmation_count = prompt.call_count, information.call_count
            self.assertTrue(wizard_type.call_args.kwargs["on_save_and_exit"](edited))
            self.assertEqual(prompt.call_count, prompt_count)
            self.assertEqual(information.call_count, confirmation_count)
            question.assert_called_once()
            return QDialog.DialogCode.Accepted

        wizard.exec.side_effect = use_wizard
        with patch.object(self.window, "_choose_new_game_template_setup", return_value=("advanced", self.setup, "Original")), \
                patch("ai_adventure.ui.main_window.NewGameWizard", return_value=wizard) as wizard_type, \
                patch.object(QInputDialog, "getText", side_effect=[
                    (" New Copy ", True), ("Cancelled", False), ("Failed Copy", True), ("New Copy", True),
                ]) as prompt, \
                patch.object(QMessageBox, "information") as information, \
                patch.object(QMessageBox, "warning"), \
                patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes) as question, \
                patch.object(self.window, "_prompt_for_modified_template_action") as modified, \
                patch.object(self.window, "_create_new_game_from_setup") as create:
            self.window.start_new_game_wizard()
        modified.assert_not_called()
        self.assertEqual(create.call_args.kwargs["image_template_name"], "New Copy")
        templates = load_new_game_templates(path, normalize_setups=False)
        self.assertEqual({template.name for template in templates}, {"Original", "New Copy"})
        self.assertEqual(next(template.setup for template in templates if template.name == "Original"),
                         original_setup)
        self.assertEqual(next(template.setup for template in templates if template.name == "New Copy")["game_style"],
                         "Saved directly without a popup")

    def test_unnamed_wizard_save_prompts_for_first_name_and_reports_write_failures(self):
        from PySide6.QtWidgets import QInputDialog, QMessageBox
        with patch.object(QInputDialog, "getText", return_value=("First Draft", True)) as prompt, \
                patch.object(QMessageBox, "information") as information:
            self.assertEqual(self.window._save_new_game_wizard_progress(self.setup, save_as=False), "First Draft")
            prompt.assert_called_once()
            information.assert_called_once()
        with patch("ai_adventure.ui.main_window.save_new_game_template", return_value=False), \
                patch.object(QInputDialog, "getText") as prompt, \
                patch.object(QMessageBox, "information") as information, \
                patch.object(QMessageBox, "warning") as warning:
            self.assertIsNone(self.window._save_new_game_wizard_progress(
                self.setup, suggested_name="First Draft", save_as=False))
            prompt.assert_not_called()
            information.assert_not_called()
            warning.assert_called_once()

    def test_source_dialog_previews_bundled_skill_and_crafting_art_without_generation(self):
        from PIL import Image
        from ai_adventure.visual_assets import build_visual_asset_requests

        art = self.root / "bundled"
        (art / "skills" / "art_styles" / "digital_art").mkdir(parents=True)
        (art / "items").mkdir()
        skill_path = art / "skills" / "art_styles" / "digital_art" / "first_aid.png"
        item_path = art / "items" / "Backpack.png"
        Image.new("RGBA", (64, 64), (100, 80, 50, 128)).save(skill_path)
        Image.new("RGB", (64, 64), (40, 70, 100)).save(item_path)
        coordinator = self.window.game_shell.visual_asset_coordinator
        with patch("ai_adventure.bundled_images.bundled_images_root", return_value=art):
            self.repository.set_setting("world.genre", "Cyberpunk, RPG, Science fiction")
            self.repository.upsert_skill("First Aid", "Stabilize injuries.", 1)
            self.repository.add_crafting_item(
                name="Backpack", description="A leather pack.", default_image="items/Backpack.png",
            )
            requests = [request for request in build_visual_asset_requests(self.repository)
                        if request.display_name in {"First Aid", "Backpack"}]
            self.assertEqual(len(requests), 2)

            def choose(dialog):
                for request in requests:
                    preview = dialog._preview_labels[request.asset_id]
                    expected = skill_path if request.subject_type == "skill" else item_path
                    self.assertEqual(Path(preview.property("imageViewerPath")), expected)
                    self.assertFalse(preview.pixmap().isNull())
                    self.assertFalse(preview.isHidden())
                    self.assertIn("kept unless replaced", dialog._rows[request.asset_id][0].text())
                create.assert_not_called()
                dialog.continue_button.click()
                for request in requests:
                    self.assertEqual(dialog._rows[request.asset_id][0].text(), "Using existing image")
                return dialog.result()

            with patch.object(coordinator, "create_initial_image") as create, \
                    patch.object(self.window, "_finish_initial_visual_generation"), \
                    patch.object(NewGameImageSourceDialog, "exec", choose):
                self.window._show_new_game_image_source_dialog(self.repository, requests)
                create.assert_not_called()
            for request in requests:
                self.assertIsNotNone(self.repository.get_visual_asset(request.subject_type, request.subject_key))

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        paths = AppPaths(app_data_dir=self.root, saves_dir=self.root / "saves",
                         logs_dir=self.root / "logs",
                         local_app_data_dir=self.root)
        paths.saves_dir.mkdir()
        for name, value in (("is_playtesting_build", True), ("_create_narration_player", None)):
            patcher = patch("ai_adventure.ui.main_window." + name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.window = MainWindow(paths)
        self.addCleanup(self.window.close)
        self.setup = normalize_new_game_setup({"title": "Opening recovery"})
        self.repository = NewGameService.create_repository(paths.saves_dir, self.setup)
        self.repository.set_setting("new_game.opening_pending", True)
        self.window.open_repository(self.repository, new_game=True)
        self.checkpoint = opening_request_path(self.repository.db_path)
        self.packet = {"packet_type": "new_game_setup", "setup": {"title": "Exact saved setup"}}
        OpeningRequest(self.checkpoint, self.packet)
        self.window._pending_new_game_repository = self.repository
        self.window._pending_new_game_setup = self.setup

    def test_failed_opening_preserves_request_and_retry_after_reopening_save(self):
        coordinator = self.window.game_shell.visual_asset_coordinator
        history = self.repository.list_history()
        with patch.object(coordinator, "prepare_initial_batch") as prepare, \
                patch.object(self.window.new_game_service, "apply_fallback") as fallback:
            self.window._finish_failed_new_game_generation(temporary_failure=True)
        prepare.assert_not_called()
        fallback.assert_not_called()
        self.assertEqual(self.repository.list_history(), history)
        self.assertEqual(OpeningRequest(self.checkpoint).setup_packet, self.packet)
        story = self.window.game_shell.story_screen
        self.assertFalse(story.opening_retry_box.isHidden())
        self.assertFalse(story.submit_button.isEnabled())

        self.window.return_to_menu()
        reopened = SaveRepository(self.repository.db_path)
        with patch.object(coordinator, "scan") as scan:
            self.window.open_repository(reopened)
        scan.assert_not_called()
        self.assertFalse(story.opening_retry_box.isHidden())
        self.assertTrue(story._initial_generation_pending)
        self.assertFalse(story.submit_button.isEnabled())

    def test_opening_failure_displays_provider_reason_without_spending_on_images(self):
        message = "Gemini could not complete the request (HTTP 400): invalid safety setting."
        with patch.object(self.window.game_shell.visual_asset_coordinator, "prepare_initial_batch") as prepare:
            self.window._handle_new_game_generation_request_failure(message)
        prepare.assert_not_called()
        self.assertIn(message, self.window.game_shell.story_screen.opening_retry_message.text())
        self.assertTrue(self.checkpoint.exists())

    def test_worker_waits_for_inventory_approval_before_writing_opening(self):
        from ai_adventure.ui.starting_inventory import StartingInventoryReviewDialog
        received = []
        class ReviewService:
            def __init__(self, **_kwargs):
                pass

            def generate_new_game_world_staged(self, packet, *, inventory_review_callback, **_kwargs):
                items = inventory_review_callback({"starting_items": [
                    {"name": "Anvil", "category": "Tool", "quantity": 1, "weight_lb": 200,
                     "source_index": -1, "storage_location": "actively_carried"},
                ]}, packet, None)
                received.append(items)
                return SimpleNamespace(world_summary="A workshop.", introductory_message="You begin empty handed.",
                    approved_starter_items=items, finalized_starter_items=[], finalized_skills=[], suggested_events=[])

        def approve(dialog):
            self.assertFalse(dialog.continue_button.isEnabled())
            self.assertTrue(self.window._new_game_progress_dialog.isHidden())
            self.assertEqual(received, [])
            self.assertEqual(len(self.repository.list_history(kinds=("story",))), 0)
            dialog.quantity_inputs[0].setValue(0)
            dialog.accept()
            return dialog.result()

        with patch("ai_adventure.ui.workers.gemini.GeminiNarrationService", ReviewService), \
                patch.object(StartingInventoryReviewDialog, "exec", approve), \
                patch.object(self.window, "_complete_new_game_generation") as complete:
            self.window._show_new_game_progress_dialog()
            self.window._start_new_game_generation(self.repository, self.setup)
            thread = self.window._new_game_thread
            loop = QEventLoop()
            thread.finished.connect(loop.quit)
            QTimer.singleShot(5000, loop.quit)
            loop.exec()
            self.assertTrue(thread.wait(1000))
            self.app.processEvents()
            self.window._release_new_game_progress()
        self.assertEqual(received, [[]])
        self.assertTrue(self.repository.get_setting("new_game.opening_ready"))
        self.assertEqual(self.repository.list_inventory_items(), [])
        complete.assert_called_once_with(self.repository)

    def test_retry_reads_saved_packet_without_rebuilding_it(self):
        received = []

        class FailedWorker(QObject):
            completed = Signal(object)
            phase_changed = Signal(str)
            configuration_error = Signal(str)
            request_failed = Signal(str)
            failed = Signal()
            finished = Signal()

            def __init__(self, packet, api_key_path, *, opening_request_path):
                super().__init__()
                received.append((packet, opening_request_path))

            def run(self):
                self.request_failed.emit("Unavailable")
                self.finished.emit()

        with patch("ai_adventure.ui.main_window._GeminiNewGameWorker", FailedWorker), \
                patch.object(self.window, "_build_new_game_setup_packet", side_effect=AssertionError("rebuilt")):
            self.window._retry_new_game_opening()
            thread = self.window._new_game_thread
            loop = QEventLoop()
            thread.finished.connect(loop.quit)
            QTimer.singleShot(3000, loop.quit)
            loop.exec()
            self.assertTrue(thread.wait(1000))
        self.assertEqual(received, [(self.packet, self.checkpoint)])
        self.assertTrue(self.checkpoint.is_file())

    def test_valid_opening_is_hidden_and_silent_until_selected_images_finish(self):
        requests = [VisualAssetRequest(subject_type="location", subject_key=str(i),
                    display_name=f"Place {i}", description="A forest.") for i in range(2)]
        coordinator = self.window.game_shell.visual_asset_coordinator
        story = self.window.game_shell.story_screen
        result = SimpleNamespace(world_summary="A quiet beginning.",
            introductory_message="Morning light reaches the forest.", finalized_character={},
            finalized_starter_items=[], finalized_skills=[], suggested_events=[],
            speaker_cues=[], sound_effect_cues=[])
        original_exec = NewGameImageSourceDialog.exec

        def choose(dialog):
            self.assertTrue(self.repository.get_setting("new_game.opening_ready"))
            self.assertTrue(story._initial_generation_pending)
            self.assertTrue(self.checkpoint.is_file())
            narrate.assert_not_called()
            dialog._rows[requests[0].asset_id][2].click()
            create.assert_not_called()
            dialog.continue_button.click()
            narrate.assert_not_called()
            # Even a coordinator completion must not reveal behind the modal.
            self.window._handle_initial_visuals_ready(self.repository)
            narrate.assert_not_called()
            QTimer.singleShot(0, lambda: coordinator.asset_status_changed.emit(
                requests[0].asset_id, "ready", ""))
            return original_exec(dialog)

        with patch.object(coordinator, "prepare_initial_batch", return_value=requests), \
                patch.object(coordinator, "restore_initial_template_images", return_value=requests), \
                patch.object(coordinator, "create_initial_image", return_value=(True, "")) as create, \
                patch.object(coordinator, "skip_initial_image") as skip, \
                patch.object(story, "narrate_latest_story", return_value=False) as narrate, \
                patch.object(NewGameImageSourceDialog, "exec", choose):
            self.window._handle_new_game_generation_result(result)
        create.assert_called_once_with(self.repository, requests[0])
        skip.assert_called_once_with(self.repository, requests[1])
        narrate.assert_called_once_with(reveal_progressively=True)
        self.assertFalse(story._initial_generation_pending)
        self.assertFalse(self.checkpoint.exists())
        self.assertFalse(self.repository.get_setting("new_game.opening_pending"))
        self.assertEqual(len(self.repository.list_history(kinds=("story",))), 1)

    def test_empty_opening_never_starts_images_or_commits_world(self):
        coordinator = self.window.game_shell.visual_asset_coordinator
        with patch.object(coordinator, "prepare_initial_batch") as prepare, \
                patch.object(self.window.new_game_service, "commit_generated_world") as commit, \
                self.assertLogs("ai_adventure.ui.main_window", level="ERROR"):
            self.window._handle_new_game_generation_result(SimpleNamespace(introductory_message=" "))
        commit.assert_not_called()
        prepare.assert_not_called()
        self.assertTrue(self.checkpoint.exists())

    def test_simple_opening_without_images_starts_play_without_an_image_prompt(self):
        self.repository.set_setting("new_game.simple_setup", True)
        self.repository.set_setting("images.enabled", False)
        coordinator = self.window.game_shell.visual_asset_coordinator
        story = self.window.game_shell.story_screen
        result = SimpleNamespace(
            world_summary="A quiet beginning.",
            introductory_message="Morning light reaches the forest.",
            finalized_character={}, finalized_starter_items=[], finalized_skills=[], suggested_events=[],
            speaker_cues=[], sound_effect_cues=[],
        )
        with patch.object(coordinator, "prepare_initial_batch") as prepare, \
                patch.object(story, "narrate_latest_story", return_value=False) as narrate:
            self.window._handle_new_game_generation_result(result)
        prepare.assert_not_called()
        narrate.assert_called_once_with(reveal_progressively=True)
        self.assertFalse(self.repository.get_setting("new_game.opening_pending"))

    def test_delivery_failure_retains_request_and_retry_uses_committed_opening(self):
        self.repository.append_history("story", "An already validated opening.")
        self.repository.set_setting("new_game.opening_ready", True)
        coordinator = self.window.game_shell.visual_asset_coordinator
        story = self.window.game_shell.story_screen
        with patch.object(story, "narrate_latest_story", side_effect=RuntimeError("Display failed")), \
                self.assertLogs("ai_adventure.ui.main_window", level="ERROR"):
            self.window._finish_initial_visual_generation(self.repository)
        self.assertTrue(self.checkpoint.exists())
        self.assertTrue(self.repository.get_setting("new_game.opening_ready"))
        self.assertTrue(self.repository.get_setting("new_game.opening_pending"))
        with patch.object(self.window, "_start_new_game_generation") as generate, \
                patch.object(coordinator, "prepare_initial_batch", return_value=[]), \
                patch.object(story, "narrate_latest_story", return_value=False):
            self.window._retry_new_game_opening()
        generate.assert_not_called()
        self.assertEqual(len(self.repository.list_history(kinds=("story",))), 1)
        self.assertFalse(self.checkpoint.exists())

    def test_prepared_assets_and_worker_drain_do_not_queue_unselected_images(self):
        coordinator = _VisualAssetCoordinator(images_dir=self.root / "images",
                                              api_key_path=self.root / "key", enabled=True)
        self.repository.set_setting("new_game.opening_pending", False)
        request_builder = patch("ai_adventure.ui.workers.visual_assets.AssetGenerationService.requests_for",
            return_value=[VisualAssetRequest(subject_type="location", subject_key=str(i),
                    display_name=f"Place {i}", description="A forest.") for i in range(3)])
        request_builder.start()
        self.addCleanup(request_builder.stop)
        requests = coordinator.prepare_initial_batch(self.repository)
        self.assertGreater(len(requests), 1)
        for request in requests:
            self.assertEqual(self.repository.get_visual_asset_by_id(request.asset_id)["status"], "skipped")
        with patch("ai_adventure.ui.workers.visual_assets.read_api_key", return_value="test-key"), \
                patch.object(coordinator, "_start_next"):
            self.assertTrue(coordinator.create_initial_image(self.repository, requests[0])[0])
            self.assertEqual([entry[1] for entry in coordinator._queue], [requests[0]])
            coordinator._queue.clear()
            coordinator._queued_requests.clear()
            self.repository.set_visual_asset_status(requests[0].asset_id, "ready")
            coordinator._clear_worker()
            self.assertEqual(coordinator._queue, [])
            coordinator.scan(self.repository)
            self.assertEqual(coordinator._queue, [])
