from __future__ import annotations

import logging
from functools import wraps
from ai_adventure.ui.survival_controller import SurvivalController
from ai_adventure.ui.travel_controller import TravelAssessmentController
from ai_adventure.ui.tutorial import TutorialController

from ai_adventure.ui.common import *  # noqa: F401,F403
from ai_adventure.ui.dialogues import *  # noqa: F401,F403
from ai_adventure.ui.screens.merchant import MerchantScreen
from ai_adventure.ui.workers.visual_assets import _VisualAssetCoordinator
from ai_adventure.ui.screens.alchemy import *  # noqa: F401,F403
from ai_adventure.ui.screens.bestiary import *  # noqa: F401,F403
from ai_adventure.ui.screens.calendar import *  # noqa: F401,F403
from ai_adventure.ui.screens.character import *  # noqa: F401,F403
from ai_adventure.ui.screens.inventory import *  # noqa: F401,F403
from ai_adventure.ui.screens.magic import *  # noqa: F401,F403
from ai_adventure.ui.screens.npcs import *  # noqa: F401,F403
from ai_adventure.ui.screens.notes import *  # noqa: F401,F403
from ai_adventure.ui.screens.party import *  # noqa: F401,F403
from ai_adventure.ui.screens.settings import *  # noqa: F401,F403
from ai_adventure.ui.screens.stats import *  # noqa: F401,F403
from ai_adventure.ui.screens.story import *  # noqa: F401,F403
from ai_adventure.ui.screens.tasks import *  # noqa: F401,F403
from ai_adventure.ui.screens.timed_events import TimeSensitiveEventsScreen
from ai_adventure.ui.screens.travel import *  # noqa: F401,F403


LOGGER = logging.getLogger(__name__)


def _persist_tab_changes(method):
    """Save once after a complete tab operation, including nested operations."""
    @wraps(method)
    def changed(self, *args, **kwargs):
        self._tab_layout_depth += 1
        try:
            return method(self, *args, **kwargs)
        finally:
            self._tab_layout_depth -= 1
            self._persist_tab_layout()
    return changed


class _DetachableTabBar(QTabBar):
    """Keep Qt's docked reordering and preview an outside drop as a window."""

    detach_requested = Signal(str, QPoint)

    def __init__(self, tabs: QTabWidget) -> None:
        super().__init__(tabs)
        self._tabs = tabs
        self._pressed_tab_key = ""
        self._press_global_position = QPoint()
        self._detach_preview: QFrame | None = None

    def mousePressEvent(self, event: QMouseEvent) -> None:
        """Remembers the stable key for the tab being dragged."""

        if event.button() == Qt.MouseButton.LeftButton:
            self._end_drag()
            index = self.tabAt(event.position().toPoint())
            if index >= 0:
                self._pressed_tab_key = str(self.tabData(index) or "")
                self._press_global_position = event.globalPosition().toPoint()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        super().mouseMoveEvent(event)
        if not event.buttons() & Qt.MouseButton.LeftButton:
            self._end_drag()
            return
        if not self._can_detach_at(event):
            if self._detach_preview is not None:
                self._detach_preview.hide()
            return

        global_position = event.globalPosition().toPoint()
        if self._detach_preview is None:
            index = next((i for i in range(self.count()) if self.tabData(i) == self._pressed_tab_key), -1)
            if index < 0:
                self._end_drag()
                return
            self._detach_preview = self._build_detach_preview(index)

        preview = self._detach_preview
        position = global_position + QPoint(16, 18)
        screen = QApplication.screenAt(global_position)
        if screen is not None:
            area = screen.availableGeometry()
            if position.x() + preview.width() > area.right() + 1:
                position.setX(global_position.x() - preview.width() - 16)
            if position.y() + preview.height() > area.bottom() + 1:
                position.setY(global_position.y() - preview.height() - 18)
            position.setX(max(area.left(), position.x()))
            position.setY(max(area.top(), position.y()))
        preview.move(position)
        preview.show()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        tab_key = ""
        if event.button() == Qt.MouseButton.LeftButton:
            if self._can_detach_at(event):
                tab_key = self._pressed_tab_key
            self._end_drag()
        super().mouseReleaseEvent(event)
        if tab_key:
            self.detach_requested.emit(tab_key, event.globalPosition().toPoint())

    def event(self, event: QEvent) -> bool:
        if event.type() in {QEvent.Type.Hide, QEvent.Type.UngrabMouse}:
            self._end_drag()
        return super().event(event)

    def _can_detach_at(self, event: QMouseEvent) -> bool:
        return (
            bool(self._pressed_tab_key)
            and not self.rect().contains(event.position().toPoint())
            and (event.globalPosition().toPoint() - self._press_global_position).manhattanLength()
            >= QApplication.startDragDistance()
        )

    def _end_drag(self) -> None:
        self._pressed_tab_key = ""
        if self._detach_preview is not None:
            self._detach_preview.hide()
            self._detach_preview.deleteLater()
            self._detach_preview = None

    def _build_detach_preview(self, index: int) -> QFrame:
        preview = QFrame(self, Qt.WindowType.ToolTip | Qt.WindowType.WindowTransparentForInput
                         | Qt.WindowType.WindowDoesNotAcceptFocus)
        preview.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        preview.setObjectName("tabDetachPreview")
        preview.setStyleSheet(
            "QFrame#tabDetachPreview { background: palette(window); border: 1px solid palette(highlight); }"
        )
        layout = QVBoxLayout(preview)
        layout.setContentsMargins(10, 7, 10, 7)
        layout.setSpacing(6)
        title = QLabel(self.tabText(index))
        title.setTextFormat(Qt.TextFormat.PlainText)
        title.setStyleSheet("font-weight: bold;")
        layout.addWidget(title)
        page = self._tabs.widget(index)
        if page is not None and page.isVisible():
            snapshot = page.grab()
            if not snapshot.isNull():
                ratio = snapshot.devicePixelRatio()
                thumbnail = QLabel()
                thumbnail.setPixmap(snapshot.scaled(
                    round(280 * ratio), round(165 * ratio),
                    Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation,
                ))
                layout.addWidget(thumbnail, alignment=Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(QLabel("Release to open in a new window"))
        preview.adjustSize()
        return preview


class _DetachedTabWindow(QMainWindow):
    """Independent, non-modal window containing one detached game screen."""

    return_requested = Signal(str)

    def __init__(
        self,
        tab_key: str,
        title: str,
        screen: QWidget,
        parent: QWidget,
    ) -> None:
        super().__init__(parent, Qt.WindowType.Window)
        self.tab_key = tab_key
        self.setWindowTitle(title)
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setCentralWidget(screen)
        # QTabWidget.removeTab() leaves its page explicitly hidden. Reparenting
        # the page as a central widget does not clear that hidden state, so make
        # the transferred screen visible before this window is shown.
        screen.show()
        self.resize(1000, 720)

    def closeEvent(self, event: Any) -> None:
        """Returns the screen to the main tab strip before destroying the window."""

        self.takeCentralWidget()
        self.return_requested.emit(self.tab_key)
        event.accept()


class GameShell(QWidget):
    """In-game shell containing the core play screens."""

    def __init__(
        self,
        on_return_to_menu,
        *,
        on_theme_changed=None,
        sound_manager: SoundManagerProtocol | None = None,
        narration_player: NarrationPlayerProtocol | None = None,
        tts_enabled: bool = True,
        on_app_tts_settings_saved: Callable[[dict[str, Any]], None] | None = None,
        global_tts_settings_provider: Callable[[], dict[str, Any]] | None = None,
        custom_voice_storage_path: Path | str | None = None,
        gemini_api_key_path: Path | str | None = None,
        generated_images_dir: Path | str | None = None,
        playtesting_tools: bool = False,
        ai_enabled: bool = True,
        saved_character_library=None,
    ) -> None:
        """
        Args:
            on_return_to_menu: Callback for returning to the Main Menu.
        """

        super().__init__()

        self.on_return_to_menu = on_return_to_menu
        self.on_theme_changed = on_theme_changed
        self.sound_manager = sound_manager
        self.narration_player = narration_player
        self.tts_enabled = bool(tts_enabled)
        self.on_app_tts_settings_saved = on_app_tts_settings_saved
        self.global_tts_settings_provider = global_tts_settings_provider
        self.custom_voice_storage_path = custom_voice_storage_path
        self.gemini_api_key_path = (
            Path(gemini_api_key_path).expanduser().resolve()
            if gemini_api_key_path is not None
            else None
        )
        self.generated_images_dir = (
            Path(generated_images_dir).expanduser().resolve()
            if generated_images_dir is not None
            else Path.cwd() / "images"
        )
        self.playtesting_tools = bool(playtesting_tools)
        self.ai_enabled = bool(ai_enabled)
        self.repository: SaveRepository | None = None
        self._tab_layout_depth = 0
        self._saved_tab_layout: dict[str, Any] | None = None
        self.visual_asset_coordinator = _VisualAssetCoordinator(
            images_dir=self.generated_images_dir,
            api_key_path=(
                self.gemini_api_key_path or Path.cwd() / ".gemini_api_key.txt"
            ),
            enabled=(
                self.ai_enabled
                and not self.playtesting_tools
                and gemini_api_key_path is not None
                and generated_images_dir is not None
            ),
            parent=self,
        )
        self.visual_asset_coordinator.assets_changed.connect(
            self._handle_visual_assets_changed
        )
        self._image_failure_popup: QMessageBox | None = None
        self._image_failures: list[str] = []
        self.visual_asset_coordinator.generation_failed.connect(
            self._handle_image_generation_failed
        )
        self.title_label = QLabel("No Save Loaded")
        self.title_label.setStyleSheet("font-size: 18px; font-weight: bold;")

        self.menu_button = QPushButton("Main Menu")
        self.menu_button.clicked.connect(self.on_return_to_menu)

        top_bar = QHBoxLayout()
        top_bar.addWidget(self.title_label)
        top_bar.addStretch()
        top_bar.addWidget(self.menu_button)
        self.survival_controller = SurvivalController(self)
        self.travel_assessment_controller = TravelAssessmentController(self)

        self.tabs = QTabWidget()
        self.tab_bar = _DetachableTabBar(self.tabs)
        self.tabs.setTabBar(self.tab_bar)
        self.tabs.setMovable(True)
        self.tabs.setTabsClosable(True)
        self.tabs.setDocumentMode(True)
        self._tab_specs: dict[str, tuple[RepositoryBackedWidget, str, bool]] = {}
        self._tab_order: list[str] = []
        self._detached_windows: dict[str, _DetachedTabWindow] = {}
        self._tab_notifications: set[str] = set()
        self._dirty_screens: set[RepositoryBackedWidget] = set()
        self._binding_repository = False
        self._refreshing_visible = False
        self._visible_refresh_queued = False
        self._smart_hidden_tabs: set[str] = set()

        self.story_screen = StoryScreen(
            sound_manager=self.sound_manager,
            narration_player=self.narration_player,
            api_key_path=self.gemini_api_key_path,
        )
        self.character_screen = CharacterScreen(
            playtesting_tools=self.playtesting_tools,
            tts_enabled=self.tts_enabled,
            saved_character_library=saved_character_library,
        )
        self.travel_screen = TravelScreen(
            on_travel_requested=self._submit_travel_request,
            playtesting_tools=self.playtesting_tools,
        )
        self.bestiary_screen = BestiaryScreen()
        self.calendar_screen = CalendarScreen(playtesting_tools=self.playtesting_tools)
        self.timed_events_screen = TimeSensitiveEventsScreen()
        self.inventory_screen = InventoryScreen(
            playtesting_tools=self.playtesting_tools,
        )
        self.merchant_screen = MerchantScreen()
        self.npcs_screen = NpcsScreen()
        self.party_screen = PartyScreen()
        self.active_tasks_screen = ActiveTasksScreen()
        self.stats_screen = StatsScreen(playtesting_tools=self.playtesting_tools)
        self.magic_screen = MagicScreen()
        self.alchemy_screen = AlchemyNotebookScreen(
            playtesting_tools=self.playtesting_tools,
        )
        self.notes_screen = NotesScreen()
        self.settings_screen = SettingsScreen(
            on_audio_settings_changed=self._apply_audio_settings,
            on_theme_changed=self._apply_theme,
            tts_enabled=self.tts_enabled,
            voice_options=_narrator_voice_options(self.narration_player),
            on_sample_voice=self._sample_narrator_voice,
            on_app_tts_settings_saved=self.on_app_tts_settings_saved,
            global_tts_settings_provider=self.global_tts_settings_provider,
            custom_voice_storage_path=self.custom_voice_storage_path,
            ai_enabled=self.ai_enabled,
            sound_manager=self.sound_manager,
            music_enabled=not self.playtesting_tools,
            playtesting_tools=self.playtesting_tools,
        )

        self.screens: list[RepositoryBackedWidget] = [
            self.story_screen,
            self.character_screen,
            self.travel_screen,
            self.bestiary_screen,
            self.calendar_screen,
            self.timed_events_screen,
            self.inventory_screen,
            self.merchant_screen,
            self.npcs_screen,
            self.party_screen,
            self.active_tasks_screen,
            self.stats_screen,
            self.magic_screen,
            self.alchemy_screen,
            self.notes_screen,
            self.settings_screen,
        ]

        for screen in self.screens:
            screen.set_visual_assets_dir(self.generated_images_dir)
            screen.installEventFilter(self)
            screen.on_repository_changed = self._handle_screen_repository_changed
            screen.on_visual_asset_upload = self._upload_visual_asset
            screen.on_visual_asset_generate = self._generate_visual_asset

        visible_tabs = (
            [
                ("character", self.character_screen, "Character", True),
                ("stats", self.stats_screen, "Stats", True),
                ("calendar", self.calendar_screen, "Calendar", True),
                ("timed_events", self.timed_events_screen, "Time-Sensitive Events", True),
                ("inventory", self.inventory_screen, "Inventory", True),
                ("merchant", self.merchant_screen, "Merchant", True),
                ("magic", self.magic_screen, "Magic", True),
                ("party", self.party_screen, "Party", True),
                ("settings", self.settings_screen, "Settings", True),
            ]
            if self.playtesting_tools
            else [
                ("conversation", self.story_screen, "Conversation", False),
                ("character", self.character_screen, "Character", True),
                ("travel", self.travel_screen, "Travel", True),
                ("bestiary", self.bestiary_screen, "Bestiary", True),
                ("calendar", self.calendar_screen, "Calendar", True),
                ("timed_events", self.timed_events_screen, "Time-Sensitive Events", True),
                ("inventory", self.inventory_screen, "Inventory", True),
                ("merchant", self.merchant_screen, "Merchant", True),
                ("party", self.party_screen, "Party", True),
                ("npcs", self.npcs_screen, "NPCs", True),
                ("stats", self.stats_screen, "Stats", True),
                ("magic", self.magic_screen, "Magic", True),
                ("crafting", self.alchemy_screen, "Crafting", True),
                ("notes", self.notes_screen, "Notes", True),
                ("settings", self.settings_screen, "Settings", True),
            ]
        )
        for tab_key, screen, label, closable in visible_tabs:
            self._register_tab(tab_key, screen, label, closable)

        self.add_tab_button = QPushButton("+")
        self.add_tab_button.setToolTip("Restore a closed tab")
        self.add_tab_button.setFixedWidth(34)
        self.add_tab_button.setStyleSheet("font-size: 18px; font-weight: 700;")
        self.add_tab_menu = QMenu(self.add_tab_button)
        self.add_tab_menu.aboutToShow.connect(self._rebuild_add_tab_menu)
        self.add_tab_button.setMenu(self.add_tab_menu)
        self.tabs.setCornerWidget(
            self.add_tab_button,
            Qt.Corner.TopRightCorner,
        )

        self.tabs.tabCloseRequested.connect(self._close_tab)
        self.tab_bar.detach_requested.connect(self._detach_tab)
        self.tab_bar.tabMoved.connect(self._handle_tab_moved)
        self.tabs.currentChanged.connect(self._handle_tab_changed)
        self._sync_protected_tab_button()

        layout = QVBoxLayout()
        layout.addLayout(top_bar)
        layout.addWidget(self.survival_controller.banner)
        layout.addWidget(self.tabs)

        self.setLayout(layout)

    def register_tutorial(self, tutorial: TutorialController) -> None:
        anchors = {
            "conversation": {
                "action_mode": self.story_screen.action_combo,
                "input": self.story_screen.player_input,
                "submit": self.story_screen.submit_button,
                "queue": self.story_screen.queue_button,
            },
            "character": {
                "edit": self.character_screen.edit_profile_button,
                "save_character": self.character_screen.save_character_button,
            },
            "travel": {"map": self.travel_screen.map_button},
            "inventory": {"move_selected": self.inventory_screen.move_selected_button},
            "stats": {
                "skills": self.stats_screen.skills_table,
                "spend_rewards": self.stats_screen.spend_rewards_button,
            },
            "notes": {"add_entry": self.notes_screen.add_entry_button},
        }
        for key, targets in anchors.items():
            if key in self._tab_specs:
                screen, _label, _closable = self._tab_specs[key]
                tutorial.register(f"game_{key}", screen, **targets)

    def _visual_asset_request(
        self, subject_type: str, subject_key: str
    ) -> VisualAssetRequest | None:
        """Finds the current canonical request for one visible subject."""

        repository = self.repository
        clean_type = str(subject_type or "").strip().casefold()
        clean_key = str(subject_key or "").strip().casefold()
        if repository is None or not clean_type or not clean_key:
            return None
        if clean_type == "region_map" and clean_key == "region":
            from ai_adventure.region_map import regional_map_request
            return regional_map_request(repository)
        return next(
            (
                request
                for request in AssetGenerationService.requests_for(repository)
                if request.subject_type.casefold() == clean_type
                and request.subject_key.casefold() == clean_key
            ),
            None,
        )

    def _prepare_visual_asset_request(
        self, subject_type: str, subject_key: str
    ) -> tuple[SaveRepository | None, VisualAssetRequest | None, str]:
        """Ensures a current asset record before upload or generation."""

        repository = self.repository
        request = self._visual_asset_request(subject_type, subject_key)
        if repository is None:
            return None, None, "No adventure is currently loaded."
        if request is None:
            return repository, None, "That image subject is no longer available."
        model = normalize_image_model(
            repository.get_setting("images.model", DEFAULT_IMAGE_MODEL)
        )
        repository.ensure_visual_asset(
            asset_id=request.asset_id,
            subject_type=request.subject_type,
            subject_key=request.subject_key,
            display_name=request.display_name,
            descriptor_hash=request.descriptor_hash,
            filename=save_relative_image_filename(repository, request),
            prompt=request.prompt,
            model=model,
            image_style=request.image_style,
            visual_description=request.description,
            basic_name=request.basic_name,
            resolution_tier=request.image_size,
            message_ids=request.message_ids,
        )
        return repository, request, ""

    def _upload_visual_asset(
        self, subject_type: str, subject_key: str, source_path: Path
    ) -> tuple[bool, str]:
        repository, request, message = self._prepare_visual_asset_request(
            subject_type, subject_key
        )
        if repository is None or request is None:
            return False, message
        LOGGER.info(
            "Player selected image for %s/%s from %s.",
            subject_type,
            subject_key,
            source_path,
        )
        return self.visual_asset_coordinator.upload_initial_image(
            repository, request, source_path
        )

    def _generate_visual_asset(
        self, subject_type: str, subject_key: str
    ) -> tuple[bool, str]:
        repository, request, message = self._prepare_visual_asset_request(
            subject_type, subject_key
        )
        if repository is None or request is None:
            return False, message
        LOGGER.info("Player requested a new image for %s/%s.", subject_type, subject_key)
        success, message = self.visual_asset_coordinator.create_initial_image(repository, request)
        if not success and request.subject_type == "region_map":
            repository.set_visual_asset_status(request.asset_id, "failed", error_message=message)
        return success, message

    def _register_tab(
        self,
        tab_key: str,
        screen: RepositoryBackedWidget,
        label: str,
        closable: bool,
    ) -> None:
        """Registers and initially opens one restorable game tab."""

        self._tab_specs[tab_key] = (screen, label, closable)
        self._tab_order.append(tab_key)
        index = self.tabs.addTab(screen, label)
        self.tab_bar.setTabData(index, tab_key)

    def _tab_key_for_screen(self, screen: RepositoryBackedWidget) -> str:
        """Returns the stable tab key registered for a screen."""

        for tab_key, (registered, _label, _closable) in self._tab_specs.items():
            if registered is screen:
                return tab_key
        return ""

    def _display_tab_label(self, tab_key: str) -> str:
        """Returns a tab label with its unread-change marker, when present."""

        spec = self._tab_specs.get(tab_key)
        if spec is None:
            return tab_key
        label = spec[1]
        return f"{label} •" if tab_key in self._tab_notifications else label

    def _sync_tab_notification_display(self, tab_key: str) -> None:
        """Updates the docked tab or detached title for one notification state."""

        index = self._tab_index_for_key(tab_key)
        if index >= 0:
            self.tabs.setTabText(index, self._display_tab_label(tab_key))
            self.tabs.setTabToolTip(
                index,
                "Updated since you last viewed this tab."
                if tab_key in self._tab_notifications
                else "",
            )
        window = self._detached_windows.get(tab_key)
        if window is not None:
            window.setWindowTitle(
                self._detached_window_title(self._display_tab_label(tab_key))
            )

    def _mark_tab_changed(self, tab_key: str) -> None:
        """Marks a non-focused tab as having newly changed visible content."""

        if not tab_key:
            return
        current_index = self.tabs.currentIndex()
        if current_index >= 0 and self._tab_index_for_key(tab_key) == current_index:
            return
        self._tab_notifications.add(tab_key)
        self._sync_tab_notification_display(tab_key)

    def _clear_tab_changed(self, tab_key: str) -> None:
        """Clears one tab's unread-change marker after it receives focus."""

        if tab_key not in self._tab_notifications:
            return
        self._tab_notifications.discard(tab_key)
        self._sync_tab_notification_display(tab_key)
        self._rebuild_add_tab_menu()

    def _tab_index_for_key(self, tab_key: str) -> int:
        """Returns the current docked index for a stable tab key."""

        for index in range(self.tabs.count()):
            if str(self.tab_bar.tabData(index) or "") == tab_key:
                return index
        return -1

    def _sync_protected_tab_button(self) -> None:
        """Removes the close affordance from the protected Conversation tab."""

        for index in range(self.tabs.count()):
            tab_key = str(self.tab_bar.tabData(index) or "")
            spec = self._tab_specs.get(tab_key)
            if spec is not None and not spec[2]:
                self.tab_bar.setTabButton(
                    index,
                    QTabBar.ButtonPosition.RightSide,
                    None,
                )

    @Slot(int)
    @_persist_tab_changes
    def _close_tab(self, index: int) -> None:
        """Hides one closable tab until the player restores it from the plus menu."""

        tab_key = str(self.tab_bar.tabData(index) or "")
        spec = self._tab_specs.get(tab_key)
        if spec is None or not spec[2]:
            return

        screen = self.tabs.widget(index)
        self.tabs.removeTab(index)
        if screen is not None:
            screen.hide()
        self._rebuild_add_tab_menu()

    def _rebuild_add_tab_menu(self) -> None:
        """Lists every tab that is currently neither docked nor detached."""

        self.add_tab_menu.clear()
        missing_keys = [
            tab_key
            for tab_key in self._tab_order
            if self._tab_index_for_key(tab_key) < 0
            and tab_key not in self._detached_windows
        ]
        if not missing_keys:
            action = self.add_tab_menu.addAction("All tabs are open")
            action.setEnabled(False)
            return

        for tab_key in missing_keys:
            _screen, _label, _closable = self._tab_specs[tab_key]
            action = self.add_tab_menu.addAction(self._display_tab_label(tab_key))
            action.triggered.connect(
                lambda _checked=False, key=tab_key: self._restore_tab(key)
            )

    @_persist_tab_changes
    def _restore_tab(self, tab_key: str) -> None:
        """Returns one closed or detached screen to the main tab strip."""

        spec = self._tab_specs.get(tab_key)
        if spec is None:
            return

        existing_index = self._tab_index_for_key(tab_key)
        if existing_index >= 0:
            self.tabs.setCurrentIndex(existing_index)
            return

        screen, _label, _closable = spec
        screen.setParent(self.tabs)
        index = self.tabs.addTab(screen, self._display_tab_label(tab_key))
        self.tab_bar.setTabData(index, tab_key)
        screen.show()
        self.tabs.setCurrentIndex(index)
        self._smart_hidden_tabs.discard(tab_key)
        self._clear_tab_changed(tab_key)
        self._sync_protected_tab_button()

    @Slot(str, QPoint)
    @_persist_tab_changes
    def _detach_tab(self, tab_key: str, global_position: QPoint) -> None:
        """Moves one docked tab into an independent, maximizable window."""

        index = self._tab_index_for_key(tab_key)
        spec = self._tab_specs.get(tab_key)
        if index < 0 or spec is None or tab_key in self._detached_windows:
            return

        self._clear_tab_changed(tab_key)
        screen, label, _closable = spec
        self.tabs.removeTab(index)
        window = _DetachedTabWindow(
            tab_key,
            self._detached_window_title(label),
            screen,
            self,
        )
        window.return_requested.connect(self._return_detached_tab)
        window.installEventFilter(self)
        self._detached_windows[tab_key] = window
        window.move(global_position - QPoint(80, 24))
        window.show()
        self._schedule_visible_refresh()

    @Slot(str)
    @_persist_tab_changes
    def _return_detached_tab(self, tab_key: str) -> None:
        """Redocks a screen when its independent window is closed."""

        self._detached_windows.pop(tab_key, None)
        self._restore_tab(tab_key)

    def _detached_window_title(self, label: str) -> str:
        """Builds a useful title for a detached game-screen window."""

        adventure_title = self.title_label.text().strip()
        if not adventure_title or adventure_title == "No Save Loaded":
            return f"{label} - AI Adventure"
        return f"{label} - {adventure_title}"

    def _refresh_detached_window_titles(self) -> None:
        """Keeps detached windows aligned with the active save title."""

        for tab_key, window in self._detached_windows.items():
            spec = self._tab_specs.get(tab_key)
            if spec is not None:
                window.setWindowTitle(self._detached_window_title(spec[1]))

    def hideEvent(self, event: Any) -> None:
        """Hides detached screens when the game shell itself leaves view."""

        self._persist_tab_layout()
        for window in self._detached_windows.values():
            window.hide()
        super().hideEvent(event)

    def showEvent(self, event: Any) -> None:
        """Restores detached screens when the player returns to the game shell."""

        super().showEvent(event)
        self.survival_controller.schedule_check()
        for window in self._detached_windows.values():
            window.show()
        self._schedule_visible_refresh()

    def _persist_tab_layout(self) -> None:
        if self.repository is None or self._tab_layout_depth:
            return
        layout = {
            "version": 1,
            "known_tabs": list(self._tab_order),
            "open_tabs": [str(self.tab_bar.tabData(i)) for i in range(self.tabs.count())],
            "detached_tabs": list(self._detached_windows),
            "active_tab": str(self.tab_bar.tabData(self.tabs.currentIndex()) or ""),
            "smart_hidden_tabs": sorted(self._smart_hidden_tabs),
        }
        if layout == self._saved_tab_layout:
            return
        try:
            self.repository.set_setting("ui.tab_layout", layout)
        except Exception:
            LOGGER.exception("Could not persist the adventure tab layout.")
        else:
            self._saved_tab_layout = layout

    @Slot(int, int)
    def _handle_tab_moved(self, _from: int, _to: int) -> None:
        self._sync_protected_tab_button()
        self._persist_tab_layout()

    def _reset_tab_layout(self) -> None:
        """Reparent screens safely before applying another save's layout."""
        for window in list(self._detached_windows.values()):
            screen = window.takeCentralWidget()
            if screen is not None:
                screen.setParent(self)
            window.blockSignals(True)
            window.hide()
            window.deleteLater()
        self._detached_windows.clear()
        self.tabs.clear()
        self._smart_hidden_tabs.clear()
        for key in self._tab_order:
            screen, label, _closable = self._tab_specs[key]
            index = self.tabs.addTab(screen, label)
            self.tab_bar.setTabData(index, key)

    def _apply_saved_tab_layout(self, layout: dict[str, Any]) -> None:
        def keys(field):
            raw = layout.get(field, [])
            return list(dict.fromkeys(key for key in raw if isinstance(key, str) and key in self._tab_specs)) if isinstance(raw, list) else []
        opened = keys("open_tabs")
        detached = [key for key in keys("detached_tabs") if key not in opened]
        known = keys("known_tabs")
        for key in self._tab_order:
            if key not in opened and key not in detached and (key not in known or not self._tab_specs[key][2]):
                opened.append(key)
        self.tabs.clear()
        for key in opened:
            screen, label, _closable = self._tab_specs[key]
            index = self.tabs.addTab(screen, label)
            self.tab_bar.setTabData(index, key)
        for key in detached:
            screen, label, _closable = self._tab_specs[key]
            index = self.tabs.addTab(screen, label)
            self.tab_bar.setTabData(index, key)
            self._detach_tab(key, QPoint(120, 120))
        self._smart_hidden_tabs = set(keys("smart_hidden_tabs")) - set(opened) - set(detached)
        active = self._tab_index_for_key(str(layout.get("active_tab", "")))
        if active >= 0:
            self.tabs.setCurrentIndex(active)
        self._sync_protected_tab_button()
        self._rebuild_add_tab_menu()

    def set_repository(
        self, repository: SaveRepository | None, *, initially_hide_empty_tabs: bool = False,
        defer_music_playback: bool = False, defer_visual_scan: bool = False,
    ) -> None:
        self._persist_tab_layout()
        self._binding_repository = True
        self._tab_layout_depth += 1
        try:
            saved = repository.get_setting("ui.tab_layout", None) if repository is not None else None
            valid = isinstance(saved, dict) and saved.get("version") == 1 and isinstance(saved.get("open_tabs"), list)
            if repository is not None:
                self._reset_tab_layout()
            self._bind_repository(repository,
                initially_hide_empty_tabs=initially_hide_empty_tabs and not valid,
                defer_music_playback=defer_music_playback, defer_visual_scan=defer_visual_scan)
            if valid:
                self._apply_saved_tab_layout(saved)
            self._saved_tab_layout = saved if valid else None
        finally:
            self._tab_layout_depth -= 1
            self._binding_repository = False
        self._persist_tab_layout()
        self._refresh_visible_screens()

    def _bind_repository(
        self,
        repository: SaveRepository | None,
        *,
        initially_hide_empty_tabs: bool = False,
        defer_music_playback: bool = False,
        defer_visual_scan: bool = False,
    ) -> None:
        """
        Sets the active save repository for every screen.

        Args:
            repository: Active save repository, or None when returning to menu.
            defer_music_playback: Keeps the saved music stopped until the caller
                explicitly reveals the opening message.
            defer_visual_scan: Keeps visual-asset discovery deferred until the
                caller has committed any generated world entities.
        """

        self._restore_all_smart_hidden_tabs()
        self.repository = repository
        self.survival_controller.bind()
        self._tab_notifications.clear()
        self._dirty_screens.clear()

        if repository is None:
            self.title_label.setText("No Save Loaded")
        else:
            title = repository.get_meta("title", default="Untitled Adventure")
            self.title_label.setText(title)

        self._refresh_detached_window_titles()

        for screen in self.screens:
            screen.set_repository(repository)

        for tab_key in self._tab_specs:
            self._sync_tab_notification_display(tab_key)

        if repository is not None and initially_hide_empty_tabs:
            self._hide_empty_starting_tabs(repository)

        self._apply_audio_settings(start_music=not defer_music_playback)
        if not defer_visual_scan:
            self.travel_assessment_controller.schedule_check()
        if repository is not None and not defer_visual_scan:
            LOGGER.info(
                "Scheduling visual asset scan after repository page bind: %s.",
                repository.db_path,
            )
            QTimer.singleShot(
                100,
                self,
                lambda repository=repository: self._scan_visual_assets_if_active(
                    repository
                ),
            )

    def _scan_visual_assets_if_active(self, repository: SaveRepository) -> None:
        """Runs the visual scan only after the active save page is available."""

        if self.repository is not repository:
            return
        LOGGER.info("Starting deferred visual asset scan: %s.", repository.db_path)
        self.visual_asset_coordinator.scan(repository)
        LOGGER.info("Finished deferred visual asset scan: %s.", repository.db_path)

    def _hide_empty_starting_tabs(self, repository: SaveRepository) -> None:
        """Hides tabs that the new-game configuration says are initially irrelevant."""

        setup = repository.get_setting("new_game.setup", {})
        if not isinstance(setup, dict):
            setup = {}
        starting_npcs = setup.get("starting_npcs", [])
        starting_party = setup.get("starting_party_npc_ids", [])
        magic = setup.get("magic", {})
        if not isinstance(magic, dict):
            magic = {}
        requested_spells = magic.get("starting_spell_requests", [])
        starting_spells = magic.get("starting_spells", [])
        should_hide = {
            "npcs": not repository.list_player_visible_npcs()
            and not (isinstance(starting_npcs, list) and starting_npcs),
            "party": not repository.list_party_members()
            and not (isinstance(starting_party, list) and starting_party),
            "magic": not repository.list_character_spells()
            and not (isinstance(requested_spells, list) and requested_spells)
            and not (isinstance(starting_spells, list) and starting_spells),
        }
        for tab_key, hidden in should_hide.items():
            if not hidden:
                continue
            index = self._tab_index_for_key(tab_key)
            if index < 0 or tab_key in self._detached_windows:
                continue
            screen = self.tabs.widget(index)
            self.tabs.removeTab(index)
            if screen is not None:
                screen.hide()
            self._smart_hidden_tabs.add(tab_key)
        self._sync_protected_tab_button()
        self._rebuild_add_tab_menu()

    def _restore_all_smart_hidden_tabs(self) -> None:
        """Restores tabs hidden only by the previous new-game empty-state rule."""

        for tab_key in list(self._smart_hidden_tabs):
            self._dock_smart_hidden_tab(tab_key)
        self._smart_hidden_tabs.clear()

    @_persist_tab_changes
    def _dock_smart_hidden_tab(self, tab_key: str) -> None:
        """Docks a smart-hidden tab without stealing focus from the player."""

        spec = self._tab_specs.get(tab_key)
        if spec is None or self._tab_index_for_key(tab_key) >= 0:
            self._smart_hidden_tabs.discard(tab_key)
            return
        screen, _label, _closable = spec
        screen.setParent(self.tabs)
        index = self.tabs.addTab(screen, self._display_tab_label(tab_key))
        self.tab_bar.setTabData(index, tab_key)
        screen.show()
        self._smart_hidden_tabs.discard(tab_key)
        self._mark_tab_changed(tab_key)
        self._sync_protected_tab_button()

    def _reveal_populated_smart_hidden_tabs(self) -> None:
        """Reveals startup-hidden tabs once their underlying content appears."""

        repository = self.repository
        if repository is None:
            return
        setup = repository.get_setting("new_game.setup", {})
        if not isinstance(setup, dict):
            setup = {}
        magic = setup.get("magic", {})
        if not isinstance(magic, dict):
            magic = {}
        world_contains_magic = bool(magic.get("world_contains_magic", True))
        has_content = {
            "npcs": bool(repository.list_player_visible_npcs()),
            "party": bool(repository.list_party_members()),
            "magic": world_contains_magic and bool(repository.list_character_spells()),
        }
        for tab_key in list(self._smart_hidden_tabs):
            if has_content.get(tab_key, False):
                self._dock_smart_hidden_tab(tab_key)
        self._rebuild_add_tab_menu()

    def refresh_screens(
        self,
        *,
        exclude: set[RepositoryBackedWidget] | None = None,
        scan_visual_assets: bool = True,
    ) -> None:
        """Invalidate cached displays; rebuild only screens the player can see."""

        excluded_screens = exclude or set()
        # Fate restrictions still apply to every tab, but ordinary changes must
        # not walk every hidden widget tree just to reapply the same lock state.
        locked = self.repository is not None and self.repository.survival_status()["fate"] != "alive"
        for screen in self.screens:
            if screen._adventure_locked != locked:
                from ai_adventure.ui.survival import adventure_ui_guard
                adventure_ui_guard().set_locked(screen, locked)
            if screen in excluded_screens:
                self._dirty_screens.discard(screen)
            else:
                self._dirty_screens.add(screen)
        self._refresh_visible_screens()
        # Do not rebuild hidden displays to calculate their unread indicators.
        # Newly populated, automatically revealed tabs are marked explicitly.
        self._reveal_populated_smart_hidden_tabs()
        if scan_visual_assets:
            self.visual_asset_coordinator.scan(self.repository)
        self.survival_controller.schedule_check()
        self.travel_assessment_controller.schedule_check()

    def request_screen_refresh(self, screen: RepositoryBackedWidget) -> None:
        """Apply an asynchronous result now if visible, otherwise when opened."""
        self._dirty_screens.add(screen)
        self._refresh_visible_screens()

    def _refresh_visible_screens(self) -> None:
        if self._binding_repository or self._refreshing_visible:
            return
        self._refreshing_visible = True
        try:
            current = self.tabs.currentWidget()
            displayed = []
            if self.isVisible() and not self.window().isMinimized() and current is not None:
                displayed.append(current)
            for tab_key, window in self._detached_windows.items():
                if window.isVisible() and not window.isMinimized():
                    displayed.append(self._tab_specs[tab_key][0])
            for screen in displayed:
                if screen not in self._dirty_screens:
                    continue
                self._dirty_screens.discard(screen)
                try:
                    screen.sync_adventure_lock()
                    screen.refresh()
                except Exception:
                    self._dirty_screens.add(screen)
                    raise
        finally:
            self._refreshing_visible = False

    def _schedule_visible_refresh(self) -> None:
        if not self._visible_refresh_queued:
            self._visible_refresh_queued = True
            QTimer.singleShot(0, self, self._run_visible_refresh)

    def _run_visible_refresh(self) -> None:
        self._visible_refresh_queued = False
        self._refresh_visible_screens()

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.Type.Show, QEvent.Type.WindowStateChange):
            self._schedule_visible_refresh()
        return super().eventFilter(watched, event)

    @Slot()
    def _handle_visual_assets_changed(self) -> None:
        """Refreshes image-bearing surfaces after one background generation completes."""

        self.refresh_screens()

    def _handle_image_generation_failed(self, repository, request, message: str) -> None:
        """Surface background failures above the active image or wizard dialog."""

        if self.repository is None or repository.db_path.resolve() != self.repository.db_path.resolve():
            return
        reason = message.strip() or "The image could not be generated."
        self._image_failures.append(f"{request.display_name}: {reason}")
        popup = self._image_failure_popup
        if popup is None:
            parent = QApplication.activeModalWidget() or self.window()
            popup = QMessageBox(QMessageBox.Icon.Warning, "Image Generation Failed", "",
                                QMessageBox.StandardButton.Ok, parent)
            popup.setTextFormat(Qt.TextFormat.PlainText)
            popup.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            popup.finished.connect(self._clear_image_failure_popup)
            self._image_failure_popup = popup
        popup.setText(f"Could not generate an image for {request.display_name}."
                      if len(self._image_failures) == 1
                      else f"Image generation failed for {len(self._image_failures)} images.")
        summary = reason if len(reason) <= 300 else reason[:297] + "..."
        popup.setInformativeText(f"{summary}\n\nYou can try generating the image again or choose a local image.")
        popup.setDetailedText("\n\n".join(self._image_failures))
        if not popup.isVisible():
            popup.open()

    def _clear_image_failure_popup(self, _result: int) -> None:
        self._image_failure_popup = None
        self._image_failures.clear()

    def _handle_screen_repository_changed(self, source: RepositoryBackedWidget) -> None:
        """Refreshes tabs after a screen or event changes repository data."""

        if source is self.notes_screen:
            # Notes are consumed from the repository on the next story turn.
            # A local autosave has no audio, image, or other-tab side effects.
            return
        self._apply_audio_settings()
        self.refresh_screens(exclude={source})

    def _handle_tab_changed(self, index: int) -> None:
        """Handles tab-focus refreshes and clears unread-change markers."""

        if index < 0:
            return

        tab_key = str(self.tab_bar.tabData(index) or "")
        self._clear_tab_changed(tab_key)

        screen = self.tabs.widget(index)
        if screen is self.calendar_screen:
            self.calendar_screen.month_offset = 0
            self._dirty_screens.add(screen)
        elif screen is self.travel_screen:
            self._dirty_screens.add(screen)
        self._refresh_visible_screens()
        self._persist_tab_layout()

    def _submit_travel_request(
        self,
        destination: dict[str, Any],
        player_context: str,
    ) -> bool:
        """Completes assessed-safe trips locally; other trips use the story flow."""

        return self.story_screen.submit_travel_request(destination, player_context)

    def _apply_audio_settings(self, *, start_music: bool = True) -> None:
        """Applies saved audio settings to the active audio managers."""

        if self.repository is None:
            if self.sound_manager is not None:
                self.sound_manager.stop_music()
                self.sound_manager.stop_sound_effect()
            if self.narration_player is not None:
                self.narration_player.stop()
            return

        _apply_audio_settings_to_managers(
            self.repository,
            sound_manager=self.sound_manager,
            narration_player=self.narration_player,
            start_music=start_music,
        )

    def _sample_narrator_voice(
        self,
        voice: str,
        volume: int,
        speed: int = DEFAULT_TTS_SPEED_PERCENT,
        *, text: str | None = None, tts_engine: str | None = None,
    ) -> bool:
        """Plays a narrator voice sample."""

        if self.narration_player is None or not hasattr(self.narration_player, "play_sample"):
            return False

        return bool(
            self.narration_player.play_sample(
                voice=normalize_narrator_voice_spec(voice),
                volume=volume,
                speed=speed,
                text=text,
                **({"tts_engine": tts_engine} if tts_engine is not None else {}),
            )
        )

    def _apply_theme(self) -> None:
        """Notifies the main window that save-specific theme settings changed."""

        if self.on_theme_changed is not None:
            self.on_theme_changed()
