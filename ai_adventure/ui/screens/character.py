from __future__ import annotations
from math import ceil
from typing import cast
from PySide6.QtWidgets import QBoxLayout, QLayout

from ai_adventure.character_identity import CHARACTER_MEASUREMENT_FIELDS
from ai_adventure.saved_characters import SavedCharacterLibrary
from ai_adventure.ui.saved_characters import save_profile
from ai_adventure.ui.widgets.character_identity import CharacterAgeInput, CharacterMeasurements, CharacterSpeciesCombo
from ai_adventure.world_species import normalize_world_species
from ai_adventure.ui.common import *  # noqa: F401,F403
from ai_adventure.ui.dialogues import *  # noqa: F401,F403


class _ProfileTextSizing:
    """Let the sheet scroll while profile text takes only its wrapped height."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.document().documentLayout().documentSizeChanged.connect(self._fit_text)
        self._fit_text()

    def _fit_text(self, *_args):
        minimum_lines = 1 if self.isReadOnly() else 3
        height = max(
            ceil(self.document().size().height()),
            self.fontMetrics().lineSpacing() * minimum_lines,
        ) + self.frameWidth() * 2 + 6
        if self.height() != height:
            self.setFixedHeight(height)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_text()


class _ProfileEditor(_ProfileTextSizing, QTextEdit):
    pass


class _ProfileDisplay(_ProfileTextSizing, MarkdownDisplay):
    pass


class CharacterScreen(RepositoryBackedWidget):
    """Dungeons-and-Dragons-style character sheet."""

    def __init__(
        self,
        *,
        playtesting_tools: bool = False,
        tts_enabled: bool = True,
        saved_character_library: SavedCharacterLibrary | None = None,
    ) -> None:
        super().__init__()

        self.playtesting_tools = bool(playtesting_tools)
        self.tts_enabled = bool(tts_enabled)
        self.saved_character_library = saved_character_library
        self._loading_character = False
        self._saving_character = False
        self._editing_profile = False
        self._last_saved_character_payload: dict[str, Any] | None = None
        self._profile_markdown_target: QTextEdit | None = None
        self.name_input = QLineEdit()
        self.name_input.editingFinished.connect(self._save_character)
        self.name_pronunciation_input = QLineEdit()
        self.name_pronunciation_input.setPlaceholderText(
            "Optional: kah-tha-lah, or /kəˈθɑlə/ for exact IPA"
        )
        self.name_pronunciation_input.editingFinished.connect(self._save_character)
        self.pronouns_combo = _NoWheelComboBox()
        for pronouns in CHARACTER_PRONOUN_OPTIONS:
            self.pronouns_combo.addItem(pronouns, pronouns)
        self.pronouns_combo.addItem("Other", "other")
        self.custom_pronouns_input = QLineEdit()
        self.custom_pronouns_input.setPlaceholderText(
            "Enter custom pronouns, such as Xe/Xem"
        )
        self.pronouns_combo.currentIndexChanged.connect(
            self._handle_pronouns_changed
        )
        self.custom_pronouns_input.editingFinished.connect(self._save_character)
        self.gender_input = QLineEdit()
        self.gender_input.setPlaceholderText("Optional")
        self.gender_input.editingFinished.connect(self._save_character)
        self.species_combo = CharacterSpeciesCombo()
        self.species_combo.currentIndexChanged.connect(self._save_character)
        self.age_input = CharacterAgeInput()
        self.age_input.editingFinished.connect(self._save_character)
        self.measurements = CharacterMeasurements()
        self.measurements.height.changed.connect(self._save_character)
        self.measurements.weight.changed.connect(self._save_character)
        self.appearance_input = _ProfileEditor()
        self.backstory_input = _ProfileEditor()
        self.notes_input = _ProfileEditor()
        for text_edit in [
            self.appearance_input,
            self.backstory_input,
            self.notes_input,
        ]:
            text_edit.setAcceptRichText(False)
            text_edit.installEventFilter(self)

        self.appearance_input.setPlaceholderText("Visible traits, clothing, manner, scars, voice...")
        self.backstory_input.setPlaceholderText("Origin, important history, relationships, goals...")
        self.notes_input.setPlaceholderText("Player notes about this character...")

        identity_group = QGroupBox("Identity")
        identity_layout = QFormLayout()
        identity_layout.addRow("Name:", self.name_input)
        identity_layout.addRow("Pronouns:", self.pronouns_combo)
        self.custom_pronouns_label = QLabel("Custom Pronouns:")
        identity_layout.addRow(
            self.custom_pronouns_label,
            self.custom_pronouns_input,
        )
        identity_layout.addRow("Gender:", self.gender_input)
        self.name_pronunciation_label = QLabel("Name Pronunciation:")
        identity_layout.addRow(
            self.name_pronunciation_label,
            self.name_pronunciation_input,
        )
        identity_layout.addRow("Species:", self.species_combo)
        identity_layout.addRow("Age:", self.age_input)
        self.measurements.add_rows(identity_layout)
        identity_layout.addRow("Appearance:", self.appearance_input)
        identity_layout.addRow("Backstory:", self.backstory_input)
        identity_layout.addRow("Notes:", self.notes_input)
        identity_group.setLayout(identity_layout)
        self._profile_markdown_target = self.backstory_input

        self.condition_group = QGroupBox("Status")
        condition_layout = QFormLayout()
        self.condition_label = QLabel("Healthy")
        self.condition_label.setStyleSheet("font-size: 16px; font-weight: 600;")
        condition_layout.addRow("Condition:", self.condition_label)
        self.health_label = QLabel()
        self.health_label.setTextFormat(Qt.TextFormat.PlainText)
        condition_layout.addRow("Health:", self.health_label)
        self.condition_group.setLayout(condition_layout)

        self.portrait_group = QGroupBox("Portrait")
        portrait_layout = QVBoxLayout()
        self.portrait_label = ClickableImageLabel()
        self.portrait_label.setMinimumWidth(220)
        portrait_layout.addWidget(self.portrait_label, 0, Qt.AlignmentFlag.AlignHCenter)
        self.select_portrait_button = QPushButton("Select Image...")
        self.select_portrait_button.clicked.connect(self._select_portrait_image)
        self.copy_image_prompt_button = QPushButton("Copy Image Prompt")
        self.copy_image_prompt_button.clicked.connect(
            lambda: self.copy_visual_asset_prompt("player", self.repository().get_player_id() if self.repository() else ""))
        self.create_portrait_button = QPushButton("Create new image for me")
        self.create_portrait_button.clicked.connect(self._create_portrait_image)
        for button in (self.select_portrait_button, self.create_portrait_button,
                       self.copy_image_prompt_button):
            portrait_layout.addWidget(button)
        self.portrait_group.setLayout(portrait_layout)
        self.portrait_group.setFixedWidth(304)
        self.portrait_group.hide()

        self.profile_title_label = QLabel()
        self.profile_title_label.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self.profile_title_label.setStyleSheet("font-size: 24px; font-weight: 700;")

        self.profile_pronouns_label = QLabel()
        self.profile_gender_label = QLabel()
        self.profile_gender_label.setTextFormat(Qt.TextFormat.PlainText)
        self.profile_pronunciation_label = QLabel()
        self.profile_species_label = QLabel()
        self.profile_species_label.setTextFormat(Qt.TextFormat.PlainText)
        self.profile_age_label = QLabel()
        self.profile_height_label = QLabel()
        self.profile_weight_label = QLabel()
        self.profile_pronouns_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.profile_pronunciation_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        profile_identity_layout = QFormLayout()
        profile_identity_layout.addRow("Pronouns:", self.profile_pronouns_label)
        profile_identity_layout.addRow("Gender:", self.profile_gender_label)
        profile_identity_layout.addRow(
            "Name Pronunciation:", self.profile_pronunciation_label
        )
        profile_identity_layout.addRow("Species:", self.profile_species_label)
        profile_identity_layout.addRow("Age:", self.profile_age_label)
        profile_identity_layout.addRow("Height:", self.profile_height_label)
        profile_identity_layout.addRow("Weight:", self.profile_weight_label)
        self.profile_identity_display = QWidget()
        self.profile_identity_display.setLayout(profile_identity_layout)

        self.profile_appearance_display = _ProfileDisplay()
        self.profile_backstory_display = _ProfileDisplay()
        self.profile_notes_display = _ProfileDisplay()

        self.profile_appearance_group = QGroupBox("Appearance")
        appearance_layout = QVBoxLayout()
        appearance_layout.addWidget(self.profile_appearance_display)
        self.profile_appearance_group.setLayout(appearance_layout)
        self.profile_backstory_group = QGroupBox("Backstory")
        backstory_layout = QVBoxLayout()
        backstory_layout.addWidget(self.profile_backstory_display)
        self.profile_backstory_group.setLayout(backstory_layout)
        self.profile_notes_group = QGroupBox("Notes")
        notes_layout = QVBoxLayout()
        notes_layout.addWidget(self.profile_notes_display)
        self.profile_notes_group.setLayout(notes_layout)

        read_profile_layout = QVBoxLayout()
        read_profile_layout.addWidget(self.profile_identity_display)
        read_profile_layout.addWidget(self.profile_appearance_group)
        read_profile_layout.addWidget(self.profile_backstory_group)
        read_profile_layout.addWidget(self.profile_notes_group)
        read_profile_layout.addStretch()
        self.read_profile_page = QWidget()
        self.read_profile_page.setLayout(read_profile_layout)

        markdown_toolbar = QHBoxLayout()
        self._profile_markdown_buttons: list[QPushButton] = []
        self._add_profile_markdown_button(markdown_toolbar, "B", "Bold", "bold")
        self._add_profile_markdown_button(markdown_toolbar, "I", "Italic", "italic")
        self._add_profile_markdown_button(markdown_toolbar, "U", "Underline", "underline")
        self._add_profile_markdown_button(markdown_toolbar, "• List", "Bulleted list", "bullet")
        self._add_profile_markdown_button(markdown_toolbar, "1. List", "Numbered list", "numbered")
        self._add_profile_markdown_button(markdown_toolbar, "H", "Heading", "heading")
        self._add_profile_markdown_button(markdown_toolbar, "Quote", "Block quote", "quote")
        self._add_profile_markdown_button(markdown_toolbar, "Code", "Inline code", "code")
        markdown_toolbar.addStretch()
        editor_layout = QVBoxLayout()
        editor_layout.addLayout(markdown_toolbar)
        editor_layout.addWidget(identity_group)
        self.edit_profile_page = QWidget()
        self.edit_profile_page.setLayout(editor_layout)

        self.profile_pages = QStackedWidget()
        self.profile_pages.addWidget(self.read_profile_page)
        self.profile_pages.addWidget(self.edit_profile_page)

        self.edit_profile_button = QPushButton("Edit Profile")
        self.edit_profile_button.clicked.connect(self._toggle_profile_editor)
        portrait_layout.addWidget(self.edit_profile_button)
        self.save_character_button = QPushButton("Save to Saved Characters")
        self.save_character_button.clicked.connect(self._save_to_character_library)
        self.save_character_button.setVisible(saved_character_library is not None)
        portrait_layout.addWidget(self.save_character_button)

        header_layout = QVBoxLayout()
        header_layout.addWidget(self.profile_title_label)
        header_layout.addWidget(self.condition_group)
        header_layout.addWidget(self.profile_pages)

        header_layout.addStretch()
        details = QWidget()
        details.setLayout(header_layout)
        details.setMaximumWidth(1000)
        columns = QHBoxLayout()
        self._profile_columns = columns
        columns.addWidget(self.portrait_group, 0, Qt.AlignmentFlag.AlignTop)
        columns.addWidget(details, 1)
        columns.addStretch()
        sheet_layout = QVBoxLayout()
        sheet_layout.addLayout(columns)
        sheet_layout.addStretch()

        sheet_layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        sheet = QWidget()
        sheet.setLayout(sheet_layout)
        self.sheet_scroll = QScrollArea()
        self.sheet_scroll.setWidgetResizable(True)
        self.sheet_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.sheet_scroll.setWidget(sheet)
        layout = QVBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.sheet_scroll)
        self.setLayout(layout)
        self._set_pronouns(DEFAULT_CHARACTER_PRONOUNS)
        self._sync_contextual_controls(None)
        self._set_profile_editing(False)

    def resizeEvent(self, event) -> None:
        # Keep the details readable on smaller windows rather than squeezing
        # them into the space left beside the portrait.
        self._profile_columns.setDirection(
            QBoxLayout.Direction.TopToBottom if event.size().width() < 1100
            else QBoxLayout.Direction.LeftToRight
        )
        super().resizeEvent(event)

    def _add_profile_markdown_button(
        self,
        layout: QHBoxLayout,
        label: str,
        tooltip: str,
        action: str,
    ) -> None:
        """Adds a portable-Markdown formatting control for profile editors."""

        button = QPushButton(label)
        button.setToolTip(tooltip)
        button.setMaximumWidth(78)
        button.clicked.connect(
            lambda _checked=False, name=action: self._apply_profile_markdown(name)
        )
        if action == "bold":
            button.setShortcut("Ctrl+B")
        elif action == "italic":
            button.setShortcut("Ctrl+I")
        elif action == "underline":
            button.setShortcut("Ctrl+U")
        layout.addWidget(button)
        self._profile_markdown_buttons.append(button)

    def _apply_profile_markdown(self, action: str) -> None:
        """Applies portable Markdown to the active profile text editor."""

        editor = self._profile_markdown_target
        if editor is None:
            return

        cursor = editor.textCursor()
        start = cursor.selectionStart()
        end = cursor.selectionEnd()
        text = editor.toPlainText()
        wrappers = {
            "bold": ("**", "**", "bold text"),
            "italic": ("*", "*", "italic text"),
            "underline": ("<u>", "</u>", "underlined text"),
            "code": ("`", "`", "code"),
        }
        if action in wrappers:
            prefix, suffix, placeholder = wrappers[action]
            updated, selection_start, selection_end = wrap_markdown_text(
                text,
                start,
                end,
                prefix,
                suffix,
                placeholder=placeholder,
            )
        else:
            cursor.setPosition(start)
            cursor.movePosition(QTextCursor.MoveOperation.StartOfBlock)
            block_start = cursor.position()
            cursor.setPosition(end)
            cursor.movePosition(QTextCursor.MoveOperation.EndOfBlock)
            block_end = cursor.position()
            selected_lines = text[block_start:block_end]
            if action == "numbered":
                replacement = prefix_markdown_lines(selected_lines, "", numbered=True)
            else:
                prefixes = {"bullet": "- ", "heading": "## ", "quote": "> "}
                replacement = prefix_markdown_lines(selected_lines, prefixes[action])
            updated = text[:block_start] + replacement + text[block_end:]
            selection_start = block_start
            selection_end = block_start + len(replacement)

        editor.setPlainText(updated)
        cursor = editor.textCursor()
        cursor.setPosition(selection_start)
        cursor.setPosition(selection_end, QTextCursor.MoveMode.KeepAnchor)
        editor.setTextCursor(cursor)
        editor.setFocus()

    def _toggle_profile_editor(self) -> None:
        """Toggles the read-only profile view and its Markdown editors."""

        self._set_profile_editing(not self._editing_profile)
        if self._editing_profile:
            self.name_input.setFocus()

    def _set_profile_editing(self, editing: bool) -> None:
        """Selects the profile page and keeps the profile action descriptive."""

        self._editing_profile = bool(editing)
        self.profile_pages.setCurrentWidget(
            self.edit_profile_page if self._editing_profile else self.read_profile_page
        )
        for page in (self.read_profile_page, self.edit_profile_page):
            page.setSizePolicy(
                QSizePolicy.Policy.Preferred,
                QSizePolicy.Policy.Preferred if page is self.profile_pages.currentWidget()
                else QSizePolicy.Policy.Ignored,
            )
        self.edit_profile_button.setText(
            "View Profile" if self._editing_profile else "Edit Profile"
        )

        enabled = self._editing_profile
        for button in self._profile_markdown_buttons:
            button.setEnabled(enabled)

    def _sync_profile_preview(self, *, has_portrait: bool) -> None:
        """Copies the current profile values into the read-only Markdown view."""

        self.profile_title_label.setText(self.name_input.text().strip() or "Unnamed Character")
        self.profile_pronouns_label.setText(self._pronouns_from_controls() or "Not specified")
        self.profile_gender_label.setText(self.gender_input.text().strip() or "Not specified")
        pronunciation = self.name_pronunciation_input.text().strip()
        self.profile_pronunciation_label.setText(pronunciation or "Not specified")
        self.profile_species_label.setText(self.species_combo.currentData() or "Not specified")
        age = self.age_input.age()
        self.profile_age_label.setText(f"{age} years" if age is not None else "Not specified")
        self.profile_height_label.setText(self.measurements.height.display_text())
        self.profile_weight_label.setText(self.measurements.weight.display_text())
        _set_markdown_text(
            self.profile_appearance_display,
            self.appearance_input.toPlainText(),
            preserve_blank_lines=True,
        )
        _set_markdown_text(
            self.profile_backstory_display,
            self.backstory_input.toPlainText(),
            preserve_blank_lines=True,
        )
        _set_markdown_text(
            self.profile_notes_display,
            self.notes_input.toPlainText(),
            preserve_blank_lines=True,
        )
        self.profile_appearance_group.setVisible(not has_portrait)

    def _handle_pronouns_changed(self, _index: int = -1) -> None:
        """Shows custom pronoun entry when needed and saves the selection."""

        self._sync_pronoun_controls()
        if (
            self.pronouns_combo.currentData() == "other"
            and not self.custom_pronouns_input.text().strip()
        ):
            return
        self._save_character()

    def _sync_pronoun_controls(self) -> None:
        """Shows custom pronoun entry only when Other is selected."""

        is_custom = self.pronouns_combo.currentData() == "other"
        self.custom_pronouns_label.setVisible(is_custom)
        self.custom_pronouns_input.setVisible(is_custom)

    def _pronouns_from_controls(self) -> str:
        """Returns canonical standard or custom pronouns from the sheet."""

        if self.pronouns_combo.currentData() == "other":
            return normalize_character_pronouns(self.custom_pronouns_input.text())
        return normalize_character_pronouns(self.pronouns_combo.currentData())

    def _set_pronouns(self, pronouns: Any) -> None:
        """Loads canonical standard or custom pronouns into the sheet."""

        canonical = normalize_character_pronouns(pronouns)
        index = self.pronouns_combo.findData(canonical)
        is_custom = index < 0
        if is_custom:
            index = self.pronouns_combo.findData("other")
        self.pronouns_combo.setCurrentIndex(max(0, index))
        self.custom_pronouns_input.setText(canonical if is_custom else "")
        self._sync_pronoun_controls()

    def _sync_contextual_controls(
        self,
        repository: SaveRepository | None,
    ) -> None:
        """Shows only character controls relevant to the save's active systems."""

        narrator_enabled = bool(
            self.tts_enabled
            and (
                repository is None
                or _bool_setting(
                    repository.get_setting("audio.narrator_enabled", True),
                    True,
                )
            )
        )
        self.condition_group.setVisible(True)
        self.name_pronunciation_label.setVisible(narrator_enabled)
        self.name_pronunciation_input.setVisible(narrator_enabled)

    def refresh(self) -> None:
        """Reloads the character sheet."""

        repository = self.repository()
        self._loading_character = True

        try:
            if repository is None:
                self.portrait_group.hide()
                self.name_input.clear()
                self.name_pronunciation_input.clear()
                self._set_pronouns(DEFAULT_CHARACTER_PRONOUNS)
                self.gender_input.clear()
                self.species_combo.set_species([], "")
                self.age_input.setValue(0)
                self.measurements.set_profile({})
                self.appearance_input.clear()
                self.backstory_input.clear()
                self.notes_input.clear()
                self.health_label.setText(f"{DEFAULT_PLAYER_MAX_HEALTH} / {DEFAULT_PLAYER_MAX_HEALTH}")
                self.condition_label.setText("Healthy")
                self._sync_contextual_controls(None)
                self._sync_profile_preview(has_portrait=False)
                self._set_profile_editing(False)
                return

            state = StateManager(repository).load_state()
            self.name_input.setText(state.player.name)
            self.name_pronunciation_input.setText(state.player.name_pronunciation)
            self._set_pronouns(state.player.pronouns)
            self.gender_input.setText(str(state.settings.values.get("player.gender_identity") or ""))
            self.species_combo.set_species(
                normalize_world_species(state.settings.values.get("world.species")),
                state.player.species,
                default_to_roster=False,
            )
            self.age_input.setValue(state.player.age or 0)
            self.measurements.set_profile({field: getattr(state.player, field) for field in CHARACTER_MEASUREMENT_FIELDS})
            self.appearance_input.setPlainText(state.player.appearance)
            self.backstory_input.setPlainText(state.player.backstory)
            self.notes_input.setPlainText(state.player.notes)
            self.health_label.setText(f"{state.player.health_current} / {state.player.health_max}")
            self.condition_label.setText(state.player.condition or "Healthy")
            portrait_asset = repository.get_visual_asset(
                "player",
                repository.get_player_id(),
            )
            has_portrait = _set_generated_image(
                self.portrait_label,
                self.visual_asset_path(portrait_asset),
                maximum_width=280,
                maximum_height=340,
                accessible_name=f"Generated portrait of {state.player.name}",
            )
            self.portrait_group.setVisible(True)
            self.create_portrait_button.setVisible(
                self.visual_asset_generation_enabled()
            )
            self._sync_contextual_controls(repository)
            self._sync_profile_preview(has_portrait=has_portrait)
            self._set_profile_editing(False)
        finally:
            self._loading_character = False
            self._last_saved_character_payload = (
                self._character_profile_from_controls() if repository is not None else None
            )

    def _select_portrait_image(self) -> None:
        repository = self.repository()
        if repository is not None:
            self.choose_visual_asset("player", repository.get_player_id())

    def _save_to_character_library(self) -> None:
        repository = self.repository()
        library = self.saved_character_library
        if repository is not None and library is not None:
            player_id = repository.get_player_id()
            portrait = repository.get_visual_asset("player", player_id)
            save_profile(self, library, self._character_profile_from_controls(), portrait_path=self.visual_asset_path(portrait),
                         character_id=library.id_for_player(player_id))

    def _create_portrait_image(self) -> None:
        repository = self.repository()
        if repository is not None:
            self.create_visual_asset("player", repository.get_player_id())

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """Autosaves multi-line character fields when focus leaves them."""

        profile_editors = (
            self.appearance_input,
            self.backstory_input,
            self.notes_input,
        )
        if event.type() == QEvent.Type.FocusIn and watched in profile_editors:
            self._profile_markdown_target = cast(QTextEdit, watched)

        if (
            event.type() == QEvent.Type.FocusOut
            and watched in profile_editors
        ):
            QTimer.singleShot(0, self._save_character)

        return super().eventFilter(watched, event)

    def _character_profile_from_controls(self) -> dict[str, Any]:
        return {
            "name": self.name_input.text().strip(),
            "name_pronunciation": self.name_pronunciation_input.text().strip(),
            "pronouns": self._pronouns_from_controls(),
            "gender_identity": self.gender_input.text().strip(),
            "species": self.species_combo.currentData() or "",
            "age": self.age_input.age(),
            **self.measurements.profile(),
            "appearance": self.appearance_input.toPlainText().strip(),
            "backstory": self.backstory_input.toPlainText().strip(),
            "notes": self.notes_input.toPlainText().strip(),
        }

    def _save_character(self) -> None:
        """Persists the editable character sheet."""

        repository = self.repository()

        if repository is None or self._loading_character or self._saving_character:
            return
        if repository.survival_status()["fate"] != "alive":
            return

        payload = self._character_profile_from_controls()
        if payload == self._last_saved_character_payload:
            return

        self._saving_character = True
        try:
            previous_name = repository.get_setting("player_name", "")
            pronunciation_map = repository.get_setting("tts.pronunciation_map", {})
            if str(previous_name).strip().casefold() != payload["name"].casefold():
                pronunciation_map = set_authoritative_pronunciation(
                    pronunciation_map,
                    previous_name,
                    "",
                )
            pronunciation_map = set_authoritative_pronunciation(
                pronunciation_map,
                payload["name"],
                payload["name_pronunciation"],
            )
            repository.set_setting("player_name", payload["name"])
            repository.set_setting(
                "player.name_pronunciation",
                payload["name_pronunciation"],
            )
            repository.set_setting("player.pronouns", payload["pronouns"])
            repository.set_setting("player.gender_identity", payload["gender_identity"])
            repository.set_setting("player.species", payload["species"])
            repository.set_setting("player.age", payload["age"])
            repository.set_player_measurements(payload)
            repository.set_setting("tts.pronunciation_map", pronunciation_map)
            repository.set_setting("player.appearance", payload["appearance"])
            repository.set_setting("player.backstory", payload["backstory"])
            repository.set_setting("player.notes", payload["notes"])
            self._last_saved_character_payload = payload
        finally:
            self._saving_character = False

        self._sync_profile_preview(
            has_portrait=self.portrait_group.isVisible(),
        )
        self.notify_repository_changed()
