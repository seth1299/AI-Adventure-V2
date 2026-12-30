from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from types import SimpleNamespace
from unittest.mock import patch

from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication, QDialog, QInputDialog, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from ai_adventure.app.app_paths import AppPaths
from ai_adventure.app.tutorial import TutorialCatalog, TutorialProgress
from ai_adventure.persistence.save_repository import SaveRepository
from ai_adventure.ui.main_window import MainWindow
from ai_adventure.ui.screens.help import ApplicationHelpDialog
from ai_adventure.ui.themes_audio import apply_application_theme
from ai_adventure.ui.tutorial import TutorialController
from tests.qt_test_case import QtTestCase


def edit_main_menu_script(path, text):
    path.write_text(json.dumps({
        "topics": [{
            "id": "main_menu",
            "section": "main_menu",
            "title": "Main Menu",
            "cards": [{"id": "new_game", "title": "New Game", "targets": ["new_game"], "text": text, "build": "standard"}],
        }],
    }), encoding="utf-8")


class TutorialTests(QtTestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        (root / "saves").mkdir()
        self.paths = AppPaths(root, root / "saves", root)
        self.addCleanup(apply_application_theme, "Light")

    def make_window(self):
        with (
            patch("ai_adventure.ui.main_window._SoundManagerClass", None),
            patch("ai_adventure.ui.main_window.is_ai_enabled", return_value=False),
            patch("ai_adventure.ui.main_window.is_tts_enabled", return_value=False),
            patch("ai_adventure.ui.main_window._create_narration_player", return_value=None),
        ):
            window = MainWindow(self.paths)
        self.addCleanup(window.close)
        window.show()
        self.app.setActiveWindow(window)
        return window

    def wait_for(self, condition):
        deadline = monotonic() + 3
        while not condition() and monotonic() < deadline:
            QTest.qWait(10)
        self.assertTrue(condition(), "Timed out waiting for the Qt tutorial")

    def overlay(self, controller, *, title=None, host=None):
        def visible_overlay():
            sequence = controller._sequence
            if (
                sequence is not None
                and sequence.overlay.isVisible()
                and (host is None or sequence.host is host)
                and (title is None or sequence.overlay.title.text() == title)
            ):
                return sequence.overlay
            return None

        self.wait_for(lambda: visible_overlay() is not None)
        return visible_overlay()

    def test_first_launch_arrows_skip_input_block_and_focus(self):
        host = QWidget()
        self.addCleanup(host.close)
        new_game = QPushButton("New Game")
        saves = QLabel("Saves")
        settings = QPushButton("Settings")
        help_button = QPushButton("Help")
        layout = QVBoxLayout(host)
        for widget in (new_game, saves, settings, help_button):
            layout.addWidget(widget)
        controller = TutorialController(
            TutorialCatalog(self.paths.tutorial_script_path, playtesting=False),
            TutorialProgress.load(self.paths.tutorial_progress_path),
            host,
        )
        controller.register(
            "main_menu", host, new_game=new_game, existing_saves=saves, settings=settings, help=help_button,
        )
        host.resize(840, 500)
        host.show()
        self.app.setActiveWindow(host)
        new_game.setFocus()
        overlay = self.overlay(controller, title="New Game")
        self.assertFalse(overlay.back.isEnabled())
        QTest.mouseClick(new_game, Qt.MouseButton.LeftButton)
        self.assertEqual(controller.progress.used_targets, set())
        QTest.keyClick(overlay.forward, Qt.Key.Key_Tab)
        self.assertIs(self.app.focusWidget(), overlay.skip)
        QTest.keyClick(overlay.skip, Qt.Key.Key_Backtab)
        self.assertIs(self.app.focusWidget(), overlay.forward)
        QTest.keyClick(overlay.forward, Qt.Key.Key_Return)
        self.assertEqual(overlay.title.text(), "Existing Saves")
        overlay.back.click()
        self.assertEqual(overlay.title.text(), "New Game")
        QTest.keyClick(overlay.forward, Qt.Key.Key_Escape)
        self.assertIsNone(controller._sequence)
        self.assertIs(self.app.focusWidget(), new_game)
        initial_progress = TutorialProgress.load(self.paths.tutorial_progress_path)
        self.assertEqual(initial_progress.seen_cards, {"main_menu.new_game", "main_menu.existing_saves"})

        host.hide()
        host.show()
        self.app.setActiveWindow(host)
        remaining = self.overlay(controller, title="Settings and Help")
        self.assertEqual(remaining.forward.text(), "Done")

    def test_disabled_button_use_and_help_survive_restart(self):
        window = self.make_window()
        controller = window.tutorial
        overlay = self.overlay(controller, title="New Game")
        overlay.disable.click()
        self.assertIsNone(controller._sequence)
        self.assertFalse(TutorialProgress.load(self.paths.tutorial_progress_path).enabled)

        # Use an as-yet-unseen button while automatic pop-ups are off.
        window.main_menu.settings_button.clicked.disconnect(window.open_main_menu_settings)
        window.main_menu.help_button.clicked.disconnect(window.open_application_help)
        window.main_menu.settings_button.click()
        window.main_menu.help_button.click()
        window.close()

        restarted = self.make_window()
        self.assertFalse(restarted.tutorial.progress.enabled)
        self.assertTrue({
            "main_menu.settings", "main_menu.help",
        }.issubset(restarted.tutorial.progress.used_targets))
        help_state = {}

        def use_help():
            reference = self.app.activeModalWidget()
            if isinstance(reference, ApplicationHelpDialog):
                help_state["tabs"] = [reference.tabs.tabText(i) for i in range(reference.tabs.count())]
                help_state["enabled"] = reference.automatic_tutorials.isChecked()
                reference.automatic_tutorials.setChecked(True)
            if reference is not None:
                reference.reject()

        QTimer.singleShot(0, use_help)
        restarted.main_menu.help_button.click()
        self.assertEqual(help_state, {
            "tabs": ["Main Menu and Saves", "New Game Setup", "In-Game Interface"],
            "enabled": False,
        })
        self.assertTrue(TutorialProgress.load(self.paths.tutorial_progress_path).enabled)
        restarted.main_menu.hide()
        restarted.main_menu.show()
        self.app.setActiveWindow(restarted)
        overlay = self.overlay(restarted.tutorial, title="Existing Saves")
        self.assertEqual(overlay.forward.text(), "Done")

    def test_hidden_targets_stay_unseen_and_modal_temporarily_owns_input(self):
        host = QWidget()
        self.addCleanup(host.close)
        scroll = QScrollArea()
        body = QWidget()
        body.setFixedSize(500, 900)
        button = QPushButton("Map", body)
        button.setGeometry(16, 120, 140, 25)
        button.hide()
        scroll.setWidget(body)
        QVBoxLayout(host).addWidget(scroll)
        host.resize(660, 380)
        controller = TutorialController(
            TutorialCatalog(self.paths.tutorial_script_path, playtesting=False),
            TutorialProgress.load(self.paths.tutorial_progress_path),
            host,
        )
        controller.register("game_travel", host, map=button)
        host.show()
        self.app.setActiveWindow(host)
        QTest.qWait(25)
        self.assertIsNone(controller._sequence)
        self.assertEqual(controller.progress.seen_cards, set())
        host.hide()
        button.show()
        host.show()
        self.app.setActiveWindow(host)
        confirmation = QDialog(host)
        confirmation.setModal(True)
        confirmation.show()
        self.app.setActiveWindow(confirmation)
        QTest.qWait(25)
        self.assertIsNone(controller._sequence)
        confirmation.reject()
        self.app.setActiveWindow(host)
        overlay = self.overlay(controller, title="Map")
        top = overlay._targets[0].top()
        scroll.verticalScrollBar().setValue(50)
        self.wait_for(lambda: overlay._targets[0].top() == top - 50)
        host.resize(700, 420)
        self.wait_for(lambda: overlay.size() == host.size())

    def test_modal_new_game_choices_and_wizard_pages(self):
        window = self.make_window()
        controller = window.tutorial
        self.overlay(controller, title="New Game").skip.click()
        errors = []

        def in_chooser(callback):
            dialog = self.app.activeModalWidget()
            try:
                self.assertEqual(dialog.objectName(), "newGameChoice")
                callback(dialog)
            except BaseException as error:
                errors.append(error)
                if dialog is not None:
                    dialog.reject()

        def cancel_chooser(dialog):
            overlay = self.overlay(controller, title="Simple, Advanced, or Load Template", host=dialog)
            self.assertEqual(len(overlay._targets), 3)
            QTest.keyClick(overlay.forward, Qt.Key.Key_Escape)
            self.assertIs(self.app.activeModalWidget(), dialog)
            QTest.keyClick(dialog, Qt.Key.Key_Escape)

        QTimer.singleShot(0, lambda: in_chooser(cancel_chooser))
        self.assertEqual(window._choose_new_game_template_setup(), (None, None, None))
        self.assertEqual(errors, [])

        visited = []

        def inspect_wizard():
            wizard = self.app.activeModalWidget()
            try:
                self.assertEqual(wizard.objectName(), "newGameWizard")
                self.overlay(controller, title="Game Name", host=wizard).skip.click()
                wizard.next()
                self.overlay(controller, title="Species roster", host=wizard).forward.click()
                wizard.back()
                self.overlay(controller, title="World Details", host=wizard).skip.click()
                wizard.setCurrentId(wizard.starting_locations_page_id)
                self.overlay(controller, title="Add Location", host=wizard).skip.click()
                wizard.setCurrentId(wizard.character_page_id)
                self.overlay(controller, title="Character Name", host=wizard).skip.click()
                visited.append("wizard")
            except BaseException as error:
                errors.append(error)
            finally:
                if wizard is not None:
                    wizard.reject()

        def choose_scratch(dialog):
            QTimer.singleShot(0, inspect_wizard)
            next(button for button in dialog.findChildren(QPushButton) if button.text() == "Advanced").click()

        QTimer.singleShot(0, lambda: in_chooser(choose_scratch))
        window.start_new_game_wizard()
        self.assertEqual(errors, [])
        self.assertEqual(visited, ["wizard"])
        self.assertIn("new_game_choice.scratch", controller.progress.used_targets)

        def choose_simple(dialog):
            next(button for button in dialog.findChildren(QPushButton) if button.text() == "Simple").click()

        QTimer.singleShot(0, lambda: in_chooser(choose_simple))
        self.assertEqual(window._choose_new_game_template_setup(), ("simple", None, None))
        self.assertEqual(errors, [])

        def choose_template(dialog):
            next(button for button in dialog.findChildren(QPushButton) if button.text() == "Load Template").click()

        from ai_adventure.new_game_templates import NewGameTemplate
        from ai_adventure.stats import RULES_VERSION

        setup = {"title": "Test Template", "rules_version": RULES_VERSION}
        template = NewGameTemplate("Original", setup)
        QTimer.singleShot(0, lambda: in_chooser(choose_template))
        with (
            patch("ai_adventure.ui.main_window.load_new_game_templates", return_value=[template]),
            patch.object(QInputDialog, "getItem", return_value=("Original", True)),
            patch.object(window, "_template_setup_with_available_title", return_value=setup),
        ):
            self.assertEqual(window._choose_new_game_template_setup(), ("advanced", setup, "Original"))
        self.assertEqual(errors, [])
        self.assertIn("new_game_choice.load_template", controller.progress.used_targets)

    def test_docked_and_detached_game_tutorials_share_progress_across_saves(self):
        window = self.make_window()
        controller = window.tutorial
        self.overlay(controller, title="New Game").skip.click()
        game = window.game_shell
        first = SaveRepository(self.paths.saves_dir / "first.sqlite")
        second = SaveRepository(self.paths.saves_dir / "second.sqlite")
        with patch.object(game, "_scan_visual_assets_if_active"):
            window.open_repository(first)
            self.overlay(controller, title="Action input").skip.click()
            game.tabs.setCurrentWidget(game.inventory_screen)
            self.overlay(controller, title="Move selected", host=window).forward.click()
            game._detach_tab("character", QPoint(150, 100))
            detached = game._detached_windows["character"]
            self.app.setActiveWindow(detached)
            self.overlay(controller, title="Edit Profile", host=detached).skip.click()
            detached.close()
            self.app.setActiveWindow(window)
            self.overlay(controller, title="Save to Saved Characters", host=window).skip.click()
            window.return_to_menu()
            self.overlay(controller, title="Existing Saves").skip.click()
            window.open_repository(second)
            self.overlay(controller, title="Submit and Queue").skip.click()
            game.tabs.setCurrentWidget(game.inventory_screen)
            QTest.qWait(25)
            self.assertIsNone(controller._sequence)
            window.return_to_menu()

    def test_catalog_edit_and_invalid_fallback_used_by_spotlight_and_help(self):
        path = self.paths.tutorial_script_path
        catalog = TutorialCatalog(path, playtesting=False)
        self.assertFalse(path.exists())
        self.assertEqual(catalog.editable_script(), path)
        edited_text = "<b>Edited</b> tutorial text\n" + ("A paragraph to scroll through. " * 150).strip()
        edit_main_menu_script(path, text=edited_text)
        catalog.editable_script()

        window = self.make_window()
        overlay = self.overlay(window.tutorial, title="New Game")
        self.assertEqual(overlay.description.text(), edited_text)
        self.assertEqual(overlay.description.textFormat(), Qt.TextFormat.PlainText)
        self.wait_for(lambda: overlay.text_scroll_area.verticalScrollBar().maximum() > 0)
        overlay.text_scroll_area.setFocus()
        QTest.keyClick(overlay.text_scroll_area, Qt.Key.Key_PageDown)
        self.wait_for(lambda: overlay.text_scroll_area.verticalScrollBar().value() > 0)
        overlay.forward.click()
        self.assertEqual(overlay.title.text(), "Existing Saves")
        reference = ApplicationHelpDialog(window, window.tutorial)
        self.assertTrue(any("<b>Edited</b>" in label.text() for label in reference.findChildren(QLabel)))

        path.write_text("{malformed", encoding="utf-8")
        with self.assertLogs("ai_adventure.app.tutorial", level="WARNING"):
            fallback = TutorialCatalog(path, playtesting=False)
        self.assertEqual(fallback.topics["main_menu"].cards[0].text, "Choose New Game to set up a new adventure.")
        self.assertEqual(TutorialCatalog(self.paths.app_data_dir / "no-override.json", playtesting=True)
                         .topics["main_menu"].cards[0].title, "New Playtest")
