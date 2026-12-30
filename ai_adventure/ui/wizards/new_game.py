from __future__ import annotations

from datetime import date

from ai_adventure.ai.model_catalog import DEFAULT_IMAGE_MODEL, DEFAULT_TEXT_MODEL, FLASH_RATE_CHANGE_DATE, standard_text_rates
from ai_adventure.app.api_key_store import has_accepted_terms
from ai_adventure.template_images import normalize_template_images
from ai_adventure.saved_characters import SavedCharacterLibrary
from ai_adventure.ui.saved_characters import SavedCharactersDialog, save_profile
from ai_adventure.ui.new_game_ideas import NewGameIdeaDialog
from ai_adventure.character_identity import normalize_character_age
from ai_adventure.ui.widgets.character_identity import CharacterAgeInput, CharacterMeasurements, CharacterSpeciesCombo
from ai_adventure.ui.widgets.world_species import WorldSpeciesEditor
from ai_adventure.ui.tutorial import TutorialController
from ai_adventure.story_preferences import SCI_FI_GENRE, normalize_game_genres

from PySide6.QtWidgets import QWidgetAction, QListView
from PySide6.QtGui import QStandardItemModel

from ai_adventure.skills.attributes import starting_skill_attribute
from ai_adventure.stats import ATTRIBUTES, POINT_COSTS, RULES_VERSION, rank_stats, point_buy_cost, starting_attributes, attribute_modifier

from ai_adventure.ui.widgets.inputs import FeatureToggleCheckBox
from ai_adventure.audio.tts_settings import DEFAULT_TTS_VOLUME_PERCENT
from ai_adventure.ui.themes_audio import SoundManagerProtocol

from ai_adventure.ui.common import *  # noqa: F401,F403
from ai_adventure.ui.dialogues import *  # noqa: F401,F403


DEFAULT_STARTING_SKILLS = (
    ("Acrobatics", "Balance, tumbling, and controlled movement through hazards."),
    ("Animal Handling", "Calm, guide, or read the behavior of animals."),
    ("Appraisal", "Estimate an object's value, quality, or authenticity."),
    ("Athletics", "Climb, jump, swim, lift, and perform feats of physical strength."),
    ("Bluff", "Mislead others through convincing lies, feints, or concealment of intent."),
    ("Crafting", "Make, repair, or assess objects using appropriate tools and materials."),
    ("Deception", "Create a false impression or conceal the truth through speech or action."),
    ("Empathy", "Read another person's emotional state, motives, or sincerity."),
    ("First Aid", "Stabilize injuries and provide immediate practical medical care."),
    ("Foraging", "Find and identify useful food, water, and natural materials in the wild."),
    ("History", "Recall significant events, customs, lineages, and historical context."),
    ("Insight", "Interpret behavior and infer a person's likely intentions."),
    ("Investigation", "Search carefully, connect clues, and draw conclusions from evidence."),
    ("Medicine", "Diagnose illness or injury and choose appropriate treatment."),
    ("Perception", "Notice nearby details, changes, sounds, or hidden activity."),
    ("Persuasion", "Influence others with clear reasoning, tact, or a compelling appeal."),
    ("Research", "Locate, compare, and evaluate information in records or other sources."),
    ("Sleight of Hand", "Perform delicate manual tasks without drawing attention."),
    ("Stealth", "Move or act without being detected."),
    ("Survival", "Navigate and endure outdoors, using the environment safely."),
    ("Technology", "Operate, understand, or troubleshoot devices and technical systems."),
    ("Tracking", "Follow a trail and infer direction or activity from traces."),
    ("Melee Weapons", "Use, maintain, and handle close-combat weapons such as swords, axes, and knives."),
    ("Ranged Weapons", "Use, maintain, and handle ranged weapons such as bows, crossbows, and firearms."),
)
DEFAULT_GAME_GENRES = (
    "Fantasy", SCI_FI_GENRE, "Cyberpunk", "Futuristic", "Mystery", "Detective", "Horror",
    "Survival", "Historical", "Adventure", "Romance", "Western",
    "Post-apocalyptic", "Political intrigue", "Space opera", "Cozy life",
)
DEFAULT_STARTER_ITEM_SUGGESTIONS = (
    ("Backpack", "A practical pack for carrying everyday travel gear.", ("*",), False),
    ("Notebook", "A small book for notes, sketches, clues, or records.", ("*",), False),
    ("Gloves", "Protective handwear suited to the setting and its hazards.", ("*",), False),
    ("Boots", "Sturdy footwear chosen for the local terrain.", ("*",), False),
    ("Rope", "A length of strong cord useful for climbing, hauling, or tying.", ("*",), False),
    ("Lantern", "A portable light source with fuel or power appropriate to the world.", ("*",), False),
    ("Water Bottle", "A reusable container for carrying drinking water.", ("*",), False),
    ("First Aid Kit", "Basic supplies for cleaning and dressing minor injuries.", ("*",), False),
    ("Sword", "A bladed hand weapon suited to the world's materials and fighting style.", ("fantasy", "historical", "western"), False),
    ("Alembic", "A small distilling vessel used for careful chemical or alchemical work.", ("fantasy", "historical", "steampunk"), False),
    ("Alchemy Flasks", "A padded set of small containers for prepared reagents and mixtures.", ("fantasy", "historical", "steampunk"), False),
    ("Spellbook", "A personal volume of magical notes, formulae, or rituals.", ("fantasy",), True),
    ("Pistol", "A compact firearm with ammunition appropriate to the setting.", ("western", "historical", "detective", "sci-fi", "cyberpunk", "steampunk", "post-apocalyptic"), False),
    ("Datapad", "A handheld electronic device for notes, records, or reference material.", ("sci-fi", "space opera", "cyberpunk"), False),
    ("Comms Device", "A portable device for sending and receiving messages.", ("sci-fi", "space opera", "cyberpunk", "post-apocalyptic"), False),
    ("Repair Kit", "A compact collection of tools and supplies for field repairs.", ("sci-fi", "space opera", "cyberpunk", "steampunk", "post-apocalyptic"), False),
)
DEFAULT_GAME_QUESTS = (
    "Find the Missing Courier",
    "Investigate a Disturbance",
    "Deliver a Sealed Letter",
    "Recover a Stolen Item",
)
DEFAULT_GAME_QUEST_DESCRIPTIONS = {
    "find the missing courier": "Locate a traveler carrying news or supplies before the trail goes cold.",
    "investigate a disturbance": "Learn what caused a recent disruption and decide how to respond.",
    "deliver a sealed letter": "Carry a private message to its intended recipient and learn whether it arrives safely.",
    "recover a stolen item": "Trace a missing possession and return it to the person who needs it.",
}
DEFAULT_MAGIC_TRADITIONS = (
    "Arcane", "Divine", "Primal", "Psychic", "Elemental", "Shadow",
    "Spirit-binding", "Rune craft", "Alchemy",
)
DEFAULT_MAGIC_TRADITION_DESCRIPTIONS = {
    "arcane": "Magic shaped through study, patterns, symbols, and deliberate technique.",
    "divine": "Power granted or mediated through faith, vows, sacred forces, or deities.",
    "primal": "Magic drawn from living nature, weather, beasts, and the cycles of the world.",
    "psychic": "Power expressed through perception, emotion, memory, and mental force.",
    "elemental": "Magic that channels forces such as flame, tide, stone, wind, or lightning.",
    "shadow": "Practices that work through darkness, concealment, fear, or the unseen.",
    "spirit-binding": "Ritual relationships with spirits, ancestors, or other unseen beings.",
    "rune craft": "Power encoded in marks, spoken formulas, and carefully prepared objects.",
    "alchemy": "Transformative work using ingredients, reactions, and prepared mixtures.",
}


class _StatsWizardPage(QWizardPage):
    def __init__(self, owner):
        super().__init__(owner)
        self.owner = owner

    def isComplete(self) -> bool:
        return (self.owner._point_buy_remaining() >= 0
                and not self.owner._duplicate_starting_skill_names())


class _StartingSkillCombo(QWidget):
    """A skill dropdown with an explicit custom-name entry."""

    CUSTOM_DATA = "__custom_skill__"
    selection_changed = Signal()

    def __init__(self, choices: list[tuple[str, str]], parent: QWidget | None = None):
        super().__init__(parent)
        self.attribute_input: QComboBox
        self.combo = QComboBox()
        self.combo.setEditable(False)
        self.combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.combo.addItem("Select a skill…", "")
        self.combo.addItem("[Custom skill…]", self.CUSTOM_DATA)
        for name, description in choices:
            self.combo.addItem(name, (name, description))
        self._custom_active = False
        line_edit = self.combo.lineEdit()
        if line_edit is not None:
            line_edit.setReadOnly(True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.combo)
        self.combo.currentIndexChanged.connect(self._sync_custom_visibility)
        self.combo.currentIndexChanged.connect(lambda _index: self.selection_changed.emit())
        self.combo.editTextChanged.connect(lambda _text: self.selection_changed.emit())
        self.combo.activated.connect(self._focus_custom_input)
        self._sync_custom_visibility()

    def _sync_custom_visibility(self, _index: int = -1) -> None:
        if self.combo.currentData() == self.CUSTOM_DATA:
            self._custom_active = True
        elif self.combo.currentIndex() >= 0:
            self._custom_active = False
        self.combo.setEditable(self._custom_active)
        line_edit = self.combo.lineEdit()
        if line_edit is not None:
            line_edit.setFont(self.combo.font())
            line_edit.setReadOnly(not self._custom_active)
            line_edit.setPlaceholderText(
                "Custom skill name" if self._custom_active else ""
            )
            if self._custom_active and self.combo.currentData() == self.CUSTOM_DATA:
                line_edit.clear()

    def _focus_custom_input(self, index: int) -> None:
        if self.combo.itemData(index) == self.CUSTOM_DATA:
            line_edit = self.combo.lineEdit()
            if line_edit is not None:
                line_edit.setFocus()

    def text(self) -> str:
        if self._custom_active:
            line_edit = self.combo.lineEdit()
            return line_edit.text() if line_edit is not None else ""
        data = self.combo.currentData()
        return str(data[0]) if isinstance(data, tuple) else ""

    def setText(self, value: str) -> None:
        wanted = str(value or "").strip()
        for index in range(2, self.combo.count()):
            data = self.combo.itemData(index)
            if isinstance(data, tuple) and data[0].casefold() == wanted.casefold():
                self.combo.setCurrentIndex(index)
                return
        if wanted:
            custom_index = self.combo.findData(self.CUSTOM_DATA)
            self.combo.setCurrentIndex(custom_index)
            line_edit = self.combo.lineEdit()
            if line_edit is not None:
                line_edit.setText(wanted)
        else:
            self.combo.setCurrentIndex(0)

    def selected_description(self) -> str | None:
        if self._custom_active:
            return None
        data = self.combo.currentData()
        return str(data[1]) if isinstance(data, tuple) else None


class _MultiChoiceInput(QWidget):
    """A checkable dropdown for short values that may be selected together."""

    selection_changed = Signal()

    def __init__(
        self,
        choices: list[str] | tuple[str, ...],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.button = QPushButton("Choose one or more…")
        self.button.setMinimumHeight(32)
        self.menu = QMenu(self.button)
        self.button.setMenu(self.menu)
        self._checks: dict[str, QCheckBox] = {}
        for choice in choices:
            self._add_choice(str(choice), checked=False)
        self.menu.addSeparator()
        self.custom_action = self.menu.addAction("[Custom…]")
        self.custom_action.triggered.connect(self._add_custom_choice)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.button)

    def _add_choice(self, choice: str, *, checked: bool) -> None:
        clean = normalize_game_genres(choice)
        if not clean or clean.casefold() in {name.casefold() for name in self._checks}:
            if clean and checked:
                for name, checkbox in self._checks.items():
                    if name.casefold() == clean.casefold():
                        checkbox.setChecked(True)
                        break
            return
        checkbox = QCheckBox(clean)
        checkbox.setChecked(checked)
        checkbox.toggled.connect(self._refresh_label)
        action = QWidgetAction(self.menu)
        action.setDefaultWidget(checkbox)
        if hasattr(self, "custom_action"):
            self.menu.insertAction(self.custom_action, action)
        else:
            self.menu.addAction(action)
        self._checks[clean] = checkbox

    def _add_custom_choice(self) -> None:
        value, accepted = QInputDialog.getText(self, "Custom Genre", "Genre:")
        if accepted and value.strip():
            self._add_choice(value, checked=True)
            self._refresh_label()

    def _refresh_label(self, _checked: bool = False) -> None:
        selected = self.text()
        self.button.setText(selected or "Choose one or more…")
        self.button.setToolTip(selected)
        self.selection_changed.emit()

    def text(self) -> str:
        return ", ".join(
            name for name, checkbox in self._checks.items() if checkbox.isChecked()
        )

    def setText(self, value: str) -> None:
        selected = [item.strip() for item in str(value or "").split(",") if item.strip()]
        for checkbox in self._checks.values():
            checkbox.setChecked(False)
        for item in selected:
            self._add_choice(item, checked=True)
        self._refresh_label()


class _GeminiApiKeyWizardPage(QWizardPage):
    """Collects consent and the local Google Gemini API key."""

    def __init__(
        self,
        api_key_path: Path,
        terms_acceptance_path: Path,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)

        self.api_key_path = api_key_path.expanduser().resolve()
        self.terms_acceptance_path = terms_acceptance_path.expanduser().resolve()
        self.setTitle("Google Gemini API Key")
        self.setSubTitle(
            "Enter the key this device will use for Gemini-powered adventures."
        )

        self.api_key_input = QLineEdit()
        self.api_key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key_input.setPlaceholderText("Paste your Google Gemini API Key")
        self.api_key_input.setText(read_api_key(self.api_key_path))
        self.api_key_input.setToolTip(
            "The key is kept locally and is never included in save files or templates."
        )

        self.terms_text = QTextEdit(self)
        self.terms_text.setReadOnly(True)
        self.terms_text.setMinimumHeight(250)
        self.terms_text.setMaximumHeight(360)
        self.terms_text.setPlainText(self._terms_text())
        self._terms_accepted = has_accepted_terms(self.terms_acceptance_path, self.terms_text.toPlainText())

        self.help_link = QLabel(
            '<a href="api-key-help">What is a Google Gemini API Key?</a>'
        )
        self.help_link.setTextFormat(Qt.TextFormat.RichText)
        self.help_link.setTextInteractionFlags(
            Qt.TextInteractionFlag.LinksAccessibleByMouse
            | Qt.TextInteractionFlag.LinksAccessibleByKeyboard
        )
        self.help_link.setOpenExternalLinks(False)
        self.help_link.setStyleSheet("color: #2563eb; font-size: 12px;")
        self.help_link.linkActivated.connect(self._show_api_key_help)

        self.terms_checkbox = QCheckBox(
            "I have read and agree to the Terms of Use.", self
        )
        self.security_checkbox = QCheckBox(
            "I understand that providing and storing my Google Gemini API Key, "
            "even locally on my own device, is insecure.", self
        )

        self.api_key_input.textChanged.connect(self.completeChanged)
        self.terms_checkbox.toggled.connect(self.completeChanged)
        self.security_checkbox.toggled.connect(self.completeChanged)

        layout = QVBoxLayout()
        layout.addWidget(QLabel("Google Gemini API Key:"))
        layout.addWidget(self.api_key_input)
        if self._terms_accepted:
            self.terms_text.hide()
            self.terms_checkbox.hide()
            self.security_checkbox.hide()
        else:
            layout.addSpacing(8)
            layout.addWidget(QLabel("Terms of Use and Arbitration Notice:"))
            layout.addWidget(self.terms_text)
            layout.addWidget(self.terms_checkbox)
            layout.addWidget(self.security_checkbox)
        layout.addWidget(self.help_link, alignment=Qt.AlignmentFlag.AlignLeft)
        self.setLayout(layout)

    def is_configured(self) -> bool:
        """Returns whether a saved key and current acceptance already exist."""
        return bool(self.api_key_input.text().strip()) and self._terms_accepted

    def isComplete(self) -> bool:
        """Requires a key and both acknowledgements before advancing."""

        return bool(self.api_key_input.text().strip()) and (
            self._terms_accepted or (self.terms_checkbox.isChecked() and self.security_checkbox.isChecked())
        )

    def validatePage(self) -> bool:
        """Stores the key locally when the user advances past this page."""

        if not self.api_key_input.text().strip():
            QMessageBox.warning(
                self,
                "Missing Google Gemini API Key",
                "Enter a Google Gemini API key before continuing.",
            )
            return False

        if not self.isComplete():
            QMessageBox.warning(
                self,
                "Acknowledgements Required",
                "Read and accept both acknowledgements before continuing.",
            )
            return False

        try:
            key = self.api_key_input.text().strip()
            if key != read_api_key(self.api_key_path):
                write_api_key(self.api_key_path, key)
            if not self._terms_accepted:
                record_terms_acceptance(self.terms_acceptance_path, self.terms_text.toPlainText())
                self._terms_accepted = True
        except (OSError, ValueError) as error:
            LOGGER.exception("Failed to store the local Gemini API key.")
            QMessageBox.critical(
                self,
                "Could Not Store API Key",
                f"The API key could not be stored locally:\n{error}",
            )
            return False

        return True

    def _terms_text(self) -> str:
        """Returns the visible local-storage terms and arbitration notice."""

        return (
            "AI Adventure Local API-Key Terms of Use and Arbitration Notice\n\n"
            "1. Local storage. By entering a Google Gemini API Key, you authorize "
            "AI Adventure to use it to authenticate requests to Google's Gemini "
            "service. AI Adventure will store the key only in the following local "
            "file on this device:\n\n"
            f"{self.api_key_path}\n\n"
            "On Windows, the key is encrypted at rest with Windows Data Protection "
            "API (DPAPI), tied to the current Windows user. AI Adventure does not "
            "hard-code or store a separate decryption key. The key is decrypted only "
            "in memory when a Gemini request needs it.\n\n"
            "The key is not written to save files, new-game templates, logs, story "
            "history, prompts, or any AI Adventure cloud service. AI Adventure has "
            "no remote key-storage service and will never upload this key for storage "
            "in a cloud, database, synchronization service, or other remote location.\n\n"
            "After both acknowledgements are accepted, AI Adventure also writes a "
            "small local receipt containing the UTC timestamp, terms version, and a "
            "fingerprint of this text. The receipt never contains the API key and is "
            "not uploaded or included in saves.\n\n"
            "2. Requests to Google. The original key must be available locally because "
            "it is sent through the Google Gemini SDK as the credential for a request. "
            "A one-way hash or Caesar/substitution cipher is not used: a hash cannot "
            "authenticate with Gemini, and a simple substitution would only disguise "
            "the key rather than protect it. Google "
            "may process the credential under Google's own terms and policies; this "
            "notice describes AI Adventure's storage behavior, not Google's systems.\n\n"
            "3. Security. Anyone or any software with access to this device or the "
            "local file may be able to read or misuse the key. You are responsible for "
            "protecting this device, revoking exposed keys, and following Google's "
            "key-management guidance. Do not share the key in screenshots, messages, "
            "save files, or bug reports.\n\n"
            "4. Arbitration. To the maximum extent permitted by applicable law, any "
            "dispute between you and the publisher of AI Adventure concerning this "
            "local API-key handling notice will be resolved individually through "
            "binding arbitration rather than a class action or class-wide proceeding. "
            "This clause does not change Google's separate terms, does not authorize "
            "remote storage, and does not limit rights that cannot legally be waived. "
            "This product notice is not a substitute for jurisdiction-specific legal "
            "review."
        )

    def _show_api_key_help(self, _link: str) -> None:
        """Shows plain-language instructions for obtaining a Gemini API key."""

        dialog = QDialog(self)
        dialog.setWindowTitle("What is a Google Gemini API Key?")
        dialog.resize(600, 440)

        explanation = QTextEdit()
        explanation.setReadOnly(True)
        explanation.setPlainText(
            "An API key is a secret-looking string that identifies your Google "
            "project when an application asks Google Gemini to do work. It is similar "
            "to a password for a program: keep it private, use only keys you created, "
            "and revoke it if you think it was exposed.\n\n"
            "To get one, sign in to Google AI Studio, open the API-key area, choose "
            "Create API key, and select or create a Google Cloud project when Google "
            "asks you to do so. Copy the key once it is shown.\n\n"
            "In AI Adventure, paste that key into the Google Gemini API Key field. "
            "The app will save it locally. You can update it in Main Menu Settings. "
            "You do not need to edit a .env file. If the key is ever exposed, revoke "
            "it in Google AI Studio and create a replacement.\n\n"
            "Google's screens and account requirements can change, so follow the "
            "current instructions shown by Google when creating or managing your key."
        )

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.reject)

        layout = QVBoxLayout()
        layout.addWidget(explanation)
        layout.addWidget(buttons)
        dialog.setLayout(layout)
        dialog.exec()


def open_gemini_key_settings(parent: QWidget, api_key_path: Path, terms_acceptance_path: Path) -> None:
    """Opens the app-wide credential form outside the New Game flow."""
    dialog = QWizard(parent)
    dialog.setWindowTitle("Google Gemini API Key")
    dialog.setButtonText(QWizard.WizardButton.FinishButton, "Save")
    page = _GeminiApiKeyWizardPage(api_key_path, terms_acceptance_path, dialog)
    if page.is_configured():
        page.setSubTitle("Update the saved key used by all adventures on this device.")
    dialog.addPage(page)
    try:
        dialog.exec()
    finally:
        dialog.deleteLater()


class NewGameWizard(QWizard):
    """Multi-step new-game setup flow."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        simple: bool = False,
        template_setup: dict[str, Any] | None = None,
        saved_character_library: SavedCharacterLibrary | None = None,
        saved_species_dir: Path | None = None,
        skill_catalog: list[dict[str, Any]] | None = None,
        starter_item_catalog: list[dict[str, Any]] | None = None,
        currency_catalog: dict[str, dict[str, Any]] | None = None,
        choice_catalogs: dict[str, list[str]] | None = None,
        choice_descriptions: dict[str, dict[str, str]] | None = None,
        tts_enabled: bool = True,
        audio_defaults: dict[str, Any] | None = None,
        voice_options: dict[str, str] | None = None,
        on_sample_voice: SampleVoiceCallback | None = None,
        on_tts_settings_saved: Callable[[dict[str, Any]], None] | None = None,
        custom_voice_storage_path: Path | str | None = None,
        api_key_path: Path | str | None = None,
        terms_acceptance_path: Path | str | None = None,
        sound_manager: SoundManagerProtocol | None = None,
        on_save_and_exit: Callable[[dict[str, Any]], bool] | None = None,
        on_save_as: Callable[[dict[str, Any]], bool] | None = None,
    ) -> None:
        super().__init__(parent)

        self.simple = simple
        self._template_images = []
        self.saved_character_library = saved_character_library
        self._saved_character_id: str | None = None
        self.clear_table_buttons: dict[QTableWidget, QPushButton] = {}
        self.tts_enabled = bool(tts_enabled)
        self.voice_options = voice_options or available_narrator_voices()
        self.on_sample_voice = on_sample_voice
        self.on_tts_settings_saved = on_tts_settings_saved
        self.custom_voice_storage_path = custom_voice_storage_path
        self.sound_manager = sound_manager
        self.on_save_and_exit = on_save_and_exit
        self.on_save_as = on_save_as
        self._music_preview_active = False
        self._last_page_id = -1
        self.skill_catalog = self._merge_skill_catalog(skill_catalog or [])
        self.skill_attributes = {
            str(item.get("name", "")).casefold(): starting_skill_attribute(item.get("attribute"))
            for item in (skill_catalog or []) if isinstance(item, dict)
        }
        self.starter_item_catalog = self._merge_starter_item_catalog(starter_item_catalog or [])
        self.currency_catalog = currency_catalog or {}
        self.choice_catalogs = {
            key: list(values)
            for key, values in (choice_catalogs or {}).items()
            if isinstance(values, list)
        }
        self.choice_catalogs.setdefault("genres", list(DEFAULT_GAME_GENRES))
        self.choice_catalogs.setdefault("quests", list(DEFAULT_GAME_QUESTS))
        self.choice_catalogs.setdefault("traditions", list(DEFAULT_MAGIC_TRADITIONS))
        self.choice_catalogs.setdefault(
            "calendar_days", list(GREGORIAN_CALENDAR_SETTINGS["day_names"])
        )
        self.choice_catalogs.setdefault(
            "calendar_months", list(GREGORIAN_CALENDAR_SETTINGS["month_names"])
        )
        self.choice_catalogs.setdefault(
            "calendar_seasons",
            [str(season["name"]) for season in GREGORIAN_CALENDAR_SETTINGS["seasons"]],
        )
        self.choice_catalogs.setdefault(
            "calendar_weather",
            [
                "clear", "cloudy", "rain", "snow", "fog", "windy", "stormy",
                "dry", "humid",
                *[
                    str(season["weather_hint"])
                    for season in GREGORIAN_CALENDAR_SETTINGS["seasons"]
                ],
            ],
        )
        self.choice_descriptions = {
            key: {str(name).casefold(): str(description) for name, description in values.items()}
            for key, values in (choice_descriptions or {}).items()
        }
        self.choice_descriptions.setdefault(
            "traditions", dict(DEFAULT_MAGIC_TRADITION_DESCRIPTIONS)
        )
        default_quest_descriptions = self.choice_descriptions.setdefault("quests", {})
        for name, description in DEFAULT_GAME_QUEST_DESCRIPTIONS.items():
            if len(description) > len(default_quest_descriptions.get(name, "")):
                default_quest_descriptions[name] = description
        self.api_key_path = (
            Path(api_key_path).expanduser().resolve()
            if api_key_path is not None
            else AppPaths.create().gemini_api_key_path
        )
        self.terms_acceptance_path = (
            Path(terms_acceptance_path).expanduser().resolve()
            if terms_acceptance_path is not None
            else self.api_key_path.parent / "gemini_api_key_terms_acceptance.json"
        )
        self.audio_defaults = normalize_app_settings(
            {"audio": audio_defaults or {}},
            tts_enabled=self.tts_enabled,
        )["audio"]
        self.narrator_enabled_checkbox: QCheckBox | None = None
        self.tts_volume_slider: QSlider | None = None
        self.tts_volume_label: QLabel | None = None
        self.tts_voice_combo: QComboBox | None = None
        self.sample_voice_button: QPushButton | None = None
        self.tts_speed_slider: QSlider | None = None
        self.tts_settings_widget: TTSSettingsWidget | None = None
        self._legacy_currency_description = ""
        self._legacy_economy_examples: list[dict[str, Any]] = []
        self._pronunciation_map: PronunciationMap = {}
        self._starting_location_row_id_counter = 0
        self._custom_calendar_settings = dict(GREGORIAN_CALENDAR_SETTINGS)
        default_modes = normalize_ai_mode_preferences({})
        self._new_game_ai_settings: dict[str, Any] = {
            "text_model": default_modes["text_model"],
            "model_intelligence": default_modes["model_intelligence"],
            "model_tone": default_modes["model_tone"],
            "response_length": default_modes["response_length"],
            "allowed_content_categories": default_modes[
                "allowed_content_categories"
            ],
            "additional_context": "",
        }
        self._new_game_image_settings = normalize_image_preferences({})

        self.setWindowTitle("New Game Wizard")
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.WindowTitleHint
            | Qt.WindowType.WindowSystemMenuHint
            | Qt.WindowType.WindowMinMaxButtonsHint
            | Qt.WindowType.WindowCloseButtonHint
        )
        self.setMaximumSize(16777215, 16777215)
        self.setSizeGripEnabled(True)
        screen = QApplication.primaryScreen()
        if screen is None:
            self.resize(960, 700)
        else:
            available = screen.availableGeometry()
            self.resize(
                min(1100, max(780, int(available.width() * 0.82))),
                min(800, max(620, int(available.height() * 0.82))),
            )
        self._apply_theme()

        self._build_adventure_page()
        if self.simple:
            self.setWindowTitle("Simple New Game")
            self.setButtonText(QWizard.WizardButton.FinishButton, "Start Adventure")
            self._build_simple_options_pages()
        else:
            self._build_advanced_pages(saved_species_dir)
            self._configure_save_and_exit_button()
        self._configure_tab_navigation()

        self.currentIdChanged.connect(self._schedule_page_heading_style)
        self._last_page_id = self.currentId()
        self.currentIdChanged.connect(self._handle_wizard_page_changed)
        self._style_current_page_headings()
        self._music_preview_timer = QTimer(self)
        self._music_preview_timer.setInterval(250)
        self._music_preview_timer.timeout.connect(self._check_music_preview_finished)

        if template_setup is not None and not self.simple:
            self.load_setup(template_setup)

    def _build_advanced_pages(self, saved_species_dir: Path | None) -> None:
        self.world_species_page = QWizardPage(self)
        self.world_species_page.setTitle("World Species")
        self.world_species_page.setSubTitle("Choose which species inhabit your world.")
        self.world_species_editor = WorldSpeciesEditor(self.world_species_page, saved_species_dir=saved_species_dir)
        species_layout = QVBoxLayout(self.world_species_page)
        species_layout.setContentsMargins(0, 0, 0, 0)
        species_layout.addWidget(self.world_species_editor)
        self.addPage(self.world_species_page)
        self._build_ai_settings_page()
        self._build_api_key_page()
        self._build_starting_locations_page()
        self._build_starting_task_page()
        self._build_starting_npcs_page()
        self._build_starting_party_page()
        self._build_character_page()
        self._build_skills_page()
        self._build_magic_page()
        self._build_fighting_page()
        self._build_inventory_currency_page()
        self._build_audio_page()
        if self.tts_enabled:
            self._build_tts_page()
        self._build_calendar_page()

    def register_tutorial(self, tutorial: TutorialController) -> None:
        tutorial.register(
            "wizard_adventure", self.page(self.adventure_page_id),
            name=self.title_input, world_details=self.world_context_input,
        )
        if self.simple:
            return
        tutorial.register("wizard_world_species", self.world_species_page, roster=self.world_species_editor.roster)
        tutorial.register(
            "wizard_starting_locations", self.page(self.starting_locations_page_id),
            add_location=self.add_starting_location_button,
        )
        tutorial.register("wizard_character", self.page(self.character_page_id), name=self.character_name_input)

    def _configure_tab_navigation(self) -> None:
        """Makes Tab traverse controls instead of indenting multiline editors."""

        for editor_type in (QTextEdit, QPlainTextEdit):
            for editor in self.findChildren(editor_type):
                editor.setTabChangesFocus(True)

    @staticmethod
    def _merge_skill_catalog(saved_skills: list[dict[str, Any]]) -> list[tuple[str, str]]:
        """Combines built-in and template skills, keeping the fullest description."""
        merged: dict[str, tuple[str, str]] = {}
        for name, description in DEFAULT_STARTING_SKILLS:
            merged[name.casefold()] = (name, description)
        for skill in saved_skills:
            if not isinstance(skill, dict):
                continue
            name = str(skill.get("name", "")).strip()
            description = str(skill.get("description", "")).strip()
            if not name:
                continue
            key = name.casefold()
            existing = merged.get(key)
            if existing is None or len(description) > len(existing[1]):
                merged[key] = (name, description)
        return sorted(merged.values(), key=lambda item: item[0].casefold())

    @staticmethod
    def _merge_starter_item_catalog(
        saved_items: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Combines built-in and template item ideas, retaining genre tags."""
        merged: dict[str, dict[str, Any]] = {}
        for name, description, genres, magic_related in DEFAULT_STARTER_ITEM_SUGGESTIONS:
            merged[name.casefold()] = {
                "name": name,
                "description": description,
                "genres": set(genres),
                "magic_related": magic_related,
            }
        for item in saved_items:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name", "")).strip()
            description = str(item.get("description", "")).strip()
            genres = item.get("genres", [])
            magic_related = bool(item.get("magic_related", False))
            if isinstance(genres, str):
                genres = [part.strip() for part in genres.replace(";", ",").split(",")]
            if not name:
                continue
            key = name.casefold()
            current = merged.get(key)
            if current is None:
                current = {
                    "name": name,
                    "description": description,
                    "genres": set(),
                    "magic_related": magic_related,
                }
                merged[key] = current
            elif len(description) > len(current["description"]):
                current["description"] = description
            current["magic_related"] = current["magic_related"] or magic_related
            current["genres"].update(normalize_game_genres(genre).casefold() for genre in genres if str(genre).strip())
        return [
            {**item, "genres": tuple(sorted(item["genres"]))}
            for item in sorted(merged.values(), key=lambda entry: entry["name"].casefold())
        ]

    def _refresh_starter_item_suggestions(self, *_args: Any) -> None:
        """Refreshes the item picker for the genres currently selected."""
        combo = getattr(self, "starter_item_suggestion_combo", None)
        if combo is None:
            return
        selected_genres = {
            genre.strip().casefold()
            for genre in self.genre_input.text().split(",")
            if genre.strip()
        }
        world_contains_magic = not self.no_world_magic_checkbox.isChecked()
        combo.blockSignals(True)
        self.starter_item_suggestions_table.setColumnHidden(1, not world_contains_magic)
        combo.clear()
        combo.addItem("Choose a suggested item…", None)
        for item in self.starter_item_catalog:
            genres = item["genres"]
            if not world_contains_magic and item["magic_related"]:
                continue
            if "*" not in genres and not selected_genres.intersection(genres):
                continue
            name, description = item["name"], item["description"]
            combo.addItem(
                name,
                (name, description, bool(item["magic_related"])),
            )
            combo.setItemData(combo.count() - 1, description, Qt.ItemDataRole.ToolTipRole)
        combo.setCurrentIndex(0)
        combo.blockSignals(False)

    def _add_selected_starter_item_suggestion(self) -> None:
        """Copies a catalog item into the editable starter item idea table."""
        data = self.starter_item_suggestion_combo.currentData()
        if not isinstance(data, tuple) or len(data) not in {2, 3}:
            return
        name, description = str(data[0]), str(data[1])
        magic_related = bool(data[2]) if len(data) == 3 else False
        _append_starter_suggestion_table_row(
            self.starter_item_suggestions_table,
            "Item",
            f"{name}: {description}",
            magic_related=magic_related,
        )
        self.starter_item_suggestion_combo.setCurrentIndex(0)

    def _configure_save_and_exit_button(self) -> None:
        """Adds the partial-template save action when persistence is available."""

        if self.on_save_and_exit is None:
            return
        self.setOption(QWizard.WizardOption.HaveCustomButton1, True)
        self.setButtonText(QWizard.WizardButton.CustomButton1, "Save + Exit")
        self.setOption(QWizard.WizardOption.HaveCustomButton2, True)
        self.setButtonText(QWizard.WizardButton.CustomButton2, "Save")
        self.button(QWizard.WizardButton.CustomButton2).setToolTip("Save the current template using its last saved name.")
        if self.on_save_as is not None:
            self.setOption(QWizard.WizardOption.HaveCustomButton3, True)
            self.setButtonText(QWizard.WizardButton.CustomButton3, "Save As")
            self.button(QWizard.WizardButton.CustomButton3).setToolTip("Choose a name and save a template copy.")
        self.customButtonClicked.connect(self._handle_custom_wizard_button)

    def _clear_table_button(self, table: QTableWidget, subject: str, *,
                            after_clear: Callable[[], None] | None = None,
                            clear: Callable[[], None] | None = None) -> QPushButton:
        """Create the shared quick-clear action for an editable Wizard list."""
        button = QPushButton("Clear")
        button.setObjectName("clearWizardTableButton")
        button.setAccessibleName(f"Clear {subject}")
        button.setToolTip(f"Clear {subject} from this list.")

        def clear_rows() -> None:
            if clear is not None:
                clear()
            else:
                table.setRowCount(0)
            if after_clear is not None:
                after_clear()

        button.clicked.connect(clear_rows)
        self.clear_table_buttons[table] = button
        return button

    def _clear_starting_skill_table(self, level: int) -> None:
        table = self.skill_tables[level]
        if self.skill_preset_combo.currentData() == "custom":
            table.setRowCount(0)
        else:
            # Preset slots must retain their levels and count for AI completion.
            for row in range(table.rowCount()):
                skill = table.cellWidget(row, 1)
                skill.setText("")
                table.cellWidget(row, 2).clear()
                _set_combo_to_data(skill.attribute_input, "")
        self._sync_starting_skill_inputs()

    def _clear_currency_table(self) -> None:
        self.currency_table.setRowCount(0)
        self.starting_wealth_amounts_table.setRowCount(0)
        self._append_currency_row({})
        self._sync_currency_base_value_row()
        self._sync_starting_wealth_currency_options()

    def _handle_custom_wizard_button(self, button: Any) -> None:
        """Saves the current form as a template, optionally closing the wizard."""

        button_value = getattr(button, "value", button)
        if button_value not in {
            QWizard.WizardButton.CustomButton1.value,
            QWizard.WizardButton.CustomButton2.value,
            QWizard.WizardButton.CustomButton3.value,
        }:
            return
        callback = (self.on_save_as if button_value == QWizard.WizardButton.CustomButton3.value
                    else self.on_save_and_exit)
        if callback is None:
            return
        if not self._validate_unique_starting_skills():
            return
        if not callback(self.build_template_setup()):
            return
        if button_value == QWizard.WizardButton.CustomButton1.value:
            self.reject()

    def accept(self) -> None:
        if self.simple or self._validate_unique_starting_skills():
            super().accept()

    def _validate_unique_starting_skills(self) -> bool:
        duplicates = self._duplicate_starting_skill_names()
        if duplicates:
            QMessageBox.warning(self, "Duplicate Skill Names",
                                "Each starting skill needs a unique name. Rename or remove "
                                "the duplicate entries: " + ", ".join(duplicates))
            return False
        return True

    def nextId(self) -> int:
        """Skips Party dynamically when the setup explicitly has no NPCs."""

        if (
            self.currentId() == getattr(self, "starting_npcs_page_id", -1)
            and hasattr(self, "no_starting_npcs_checkbox")
            and self.no_starting_npcs_checkbox.isChecked()
        ):
            character_page_id = getattr(self, "character_page_id", -1)
            if character_page_id >= 0:
                return character_page_id
        return super().nextId()

    def _apply_theme(self) -> None:
        """Applies a cohesive local theme to the new-game wizard."""

        self.setObjectName("newGameWizard")
        self.setWizardStyle(QWizard.WizardStyle.ModernStyle)
        use_dark_theme = _application_uses_dark_theme()
        colors = (
            {
                "window": "#202124",
                "window_text": "#f1f3f4",
                "base": "#121416",
                "alternate_base": "#2a2d30",
                "border": "#5b6268",
                "muted_border": "#4b5258",
                "placeholder": "#a9b0b6",
                "button": "#303437",
                "button_hover": "#3c4247",
                "button_pressed": "#262a2d",
                "button_disabled": "#25282b",
                "disabled_text": "#8b949e",
                "accent": "#4c8fcb",
                "accent_dark": "#2f6fb0",
                "drop_down": "#25292d",
                "group": "#25282b",
                "grid": "#3d444b",
                "selection": "#2f6fb0",
                "selection_text": "#ffffff",
            }
            if use_dark_theme
            else {
                "window": "#f5f7fb",
                "window_text": "#111827",
                "base": "#ffffff",
                "alternate_base": "#eef2f7",
                "border": "#64748b",
                "muted_border": "#94a3b8",
                "placeholder": "#4b5563",
                "button": "#e5e7eb",
                "button_hover": "#dbe4ee",
                "button_pressed": "#cbd5e1",
                "button_disabled": "#edf1f5",
                "disabled_text": "#6b7280",
                "accent": "#2563eb",
                "accent_dark": "#1d4ed8",
                "drop_down": "#e2e8f0",
                "group": "#eef2f7",
                "grid": "#cbd5e1",
                "selection": "#1d4ed8",
                "selection_text": "#ffffff",
            }
        )

        palette = self.palette()
        palette.setColor(QPalette.ColorRole.Window, QColor(colors["window"]))
        palette.setColor(QPalette.ColorRole.WindowText, QColor(colors["window_text"]))
        palette.setColor(QPalette.ColorRole.Base, QColor(colors["base"]))
        palette.setColor(QPalette.ColorRole.AlternateBase, QColor(colors["alternate_base"]))
        palette.setColor(QPalette.ColorRole.Text, QColor(colors["window_text"]))
        palette.setColor(QPalette.ColorRole.PlaceholderText, QColor(colors["placeholder"]))
        palette.setColor(QPalette.ColorRole.Button, QColor(colors["button"]))
        palette.setColor(QPalette.ColorRole.ButtonText, QColor(colors["window_text"]))
        palette.setColor(QPalette.ColorRole.Highlight, QColor(colors["selection"]))
        palette.setColor(QPalette.ColorRole.HighlightedText, QColor(colors["selection_text"]))
        palette.setColor(QPalette.ColorRole.ToolTipBase, QColor(colors["button"]))
        palette.setColor(QPalette.ColorRole.ToolTipText, QColor(colors["window_text"]))
        self.setPalette(palette)

        stylesheet = """
            QWizard#newGameWizard {
                background-color: {colors["window"]};
                color: {colors["window_text"]};
            }

            QWizard#newGameWizard QWidget {
                background-color: {colors["window"]};
                color: {colors["window_text"]};
                font-size: 15px;
            }

            QWizard#newGameWizard QWizardPage,
            QWizard#newGameWizard QFrame {
                background-color: {colors["window"]};
                color: {colors["window_text"]};
            }

            QWizard#newGameWizard QLabel {
                background-color: transparent;
                color: {colors["window_text"]};
                font-size: 15px;
            }

            QWizard#newGameWizard QLabel#newGameWizardPageTitle {
                font-size: 26px;
                font-weight: 700;
                padding: 8px 0 2px 0;
            }

            QWizard#newGameWizard QLabel#newGameWizardPageSubtitle {
                color: {colors["placeholder"]};
                font-size: 17px;
                padding: 0 0 10px 0;
            }

            QWizard#newGameWizard QLineEdit,
            QWizard#newGameWizard QTextEdit,
            QWizard#newGameWizard QComboBox,
            QWizard#newGameWizard QSpinBox {
                background-color: {colors["base"]};
                border: 1px solid {colors["border"]};
                border-radius: 5px;
                color: {colors["window_text"]};
                font-size: 15px;
                padding: 6px;
                selection-background-color: {colors["selection"]};
                selection-color: {colors["selection_text"]};
            }

            QWizard#newGameWizard QComboBox {
                padding-right: 40px;
            }

            QWizard#newGameWizard QSpinBox {
                padding-right: 36px;
            }

            QWizard#newGameWizard QSpinBox#attributePointBuySpinBox {
                padding-right: 4px;
            }

            QWizard#newGameWizard QLineEdit::placeholder,
            QWizard#newGameWizard QTextEdit::placeholder {
                color: {colors["placeholder"]};
            }

            QWizard#newGameWizard QTextEdit {
                padding: 8px;
            }

            QWizard#newGameWizard QCheckBox {
                background-color: transparent;
                color: {colors["window_text"]};
                font-size: 15px;
                spacing: 8px;
            }

            QWizard#newGameWizard QCheckBox::indicator {
                background-color: {colors["base"]};
                border: 1px solid {colors["border"]};
                border-radius: 3px;
                height: 16px;
                width: 16px;
            }

            QWizard#newGameWizard QCheckBox::indicator:hover {
                border-color: {colors["accent"]};
            }

            QWizard#newGameWizard QCheckBox::indicator:checked {
                background-color: {colors["accent"]};
                border-color: {colors["accent_dark"]};
            }

            QWizard#newGameWizard QGroupBox {
                background-color: {colors["group"]};
                border: 1px solid {colors["muted_border"]};
                border-radius: 6px;
                color: {colors["window_text"]};
                font-weight: 600;
                margin-top: 12px;
                padding: 10px;
            }

            QWizard#newGameWizard QGroupBox::title {
                subcontrol-origin: margin;
                left: 10px;
                background-color: {colors["group"]};
                color: {colors["window_text"]};
                padding: 0 4px;
            }

            QWizard#newGameWizard QScrollArea {
                background-color: transparent;
                border: 0;
            }

            QWizard#newGameWizard QScrollArea > QWidget > QWidget {
                background-color: {colors["window"]};
            }

            QWizard#newGameWizard QSlider::groove:horizontal {
                background-color: {colors["alternate_base"]};
                border: 1px solid {colors["muted_border"]};
                border-radius: 4px;
                height: 8px;
            }

            QWizard#newGameWizard QSlider::handle:horizontal {
                background-color: {colors["accent"]};
                border: 1px solid {colors["accent_dark"]};
                border-radius: 7px;
                margin: -4px 0;
                width: 14px;
            }

            QWizard#newGameWizard QLineEdit:focus,
            QWizard#newGameWizard QTextEdit:focus,
            QWizard#newGameWizard QComboBox:focus,
            QWizard#newGameWizard QSpinBox:focus {
                border-color: {colors["accent"]};
            }

            QWizard#newGameWizard QComboBox::drop-down {
                background-color: {colors["drop_down"]};
                border: 0;
                border-left: 1px solid {colors["muted_border"]};
                border-top-right-radius: 4px;
                border-bottom-right-radius: 4px;
                subcontrol-origin: border;
                subcontrol-position: top right;
                width: 32px;
            }

            QWizard#newGameWizard QComboBox::down-arrow {
                image: none;
                width: 0;
                height: 0;
                border-left: 5px solid transparent;
                border-right: 5px solid transparent;
                border-top: 6px solid {colors["window_text"]};
            }

            QWizard#newGameWizard QSpinBox::up-button,
            QWizard#newGameWizard QSpinBox::down-button {
                background-color: {colors["drop_down"]};
                border-left: 1px solid {colors["muted_border"]};
                subcontrol-origin: border;
                width: 28px;
            }

            QWizard#newGameWizard QSpinBox::up-button {
                border-top-right-radius: 4px;
                border-bottom: 1px solid {colors["muted_border"]};
                subcontrol-position: top right;
                height: 14px;
            }

            QWizard#newGameWizard QSpinBox::down-button {
                border-bottom-right-radius: 4px;
                subcontrol-position: bottom right;
                height: 14px;
            }

            QWizard#newGameWizard QComboBox QAbstractItemView {
                background-color: {colors["base"]};
                border: 1px solid {colors["border"]};
                color: {colors["window_text"]};
                selection-background-color: {colors["selection"]};
                selection-color: {colors["selection_text"]};
            }

            QWizard#newGameWizard QTableWidget {
                background-color: {colors["base"]};
                alternate-background-color: {colors["alternate_base"]};
                border: 1px solid {colors["border"]};
                border-radius: 5px;
                color: {colors["window_text"]};
                gridline-color: {colors["grid"]};
                selection-background-color: {colors["selection"]};
                selection-color: {colors["selection_text"]};
            }

            QWizard#newGameWizard QHeaderView::section {
                background-color: {colors["drop_down"]};
                border: 0;
                border-right: 1px solid {colors["grid"]};
                color: {colors["window_text"]};
                font-size: 14px;
                font-weight: 600;
                padding: 9px 7px;
            }

            QWizard#newGameWizard QPushButton {
                background-color: {colors["button"]};
                border: 1px solid {colors["border"]};
                border-radius: 5px;
                color: {colors["window_text"]};
                font-size: 14px;
                min-width: 76px;
                padding: 7px 14px;
            }

            QWizard#newGameWizard QPushButton#rowRemoveButton {
                min-width: 66px;
                padding: 5px 10px;
            }

            QWizard#newGameWizard QPushButton:hover {
                background-color: {colors["button_hover"]};
                border-color: {colors["muted_border"]};
            }

            QWizard#newGameWizard QPushButton:pressed {
                background-color: {colors["button_pressed"]};
            }

            QWizard#newGameWizard QPushButton#starterInventoryModeButton:checked {
                background-color: {colors["accent"]};
                border-color: {colors["accent_dark"]};
                color: {colors["selection_text"]};
            }

            QWizard#newGameWizard QPushButton:default {
                background-color: {colors["accent"]};
                border-color: {colors["accent_dark"]};
                color: {colors["selection_text"]};
            }

            QWizard#newGameWizard QPushButton:disabled {
                background-color: {colors["button_disabled"]};
                border-color: {colors["grid"]};
                color: {colors["disabled_text"]};
            }
            """

        for color_name, color_value in colors.items():
            stylesheet = stylesheet.replace(f'{{colors["{color_name}"]}}', color_value)

        self.setStyleSheet(_scale_stylesheet_font_sizes(stylesheet))
        self._wizard_subtitle_color = colors["placeholder"]

    def _schedule_page_heading_style(self, _page_id: int) -> None:
        """Restyles Qt's shared title labels after the page text changes."""

        from shiboken6 import isValid
        if not isValid(self):
            return
        QTimer.singleShot(0, self, self._style_current_page_headings)

    def _style_current_page_headings(self) -> None:
        """Makes the current page title and subtitle visibly distinct."""

        page = self.currentPage()
        if page is None:
            return

        title = page.title()
        subtitle = page.subTitle()
        title_styled = False
        subtitle_styled = False
        for label in self.findChildren(QLabel):
            if not title_styled and label.text() == title:
                label.setObjectName("newGameWizardPageTitle")
                label.setStyleSheet(
                    f"font-size: {round(26 * _active_ui_font_scale())}px; "
                    "font-weight: 700; padding: 8px 0 2px 0;"
                )
                label.ensurePolished()
                heading_width = max(320, self.width() - 100)
                title_height = label.heightForWidth(heading_width)
                if title_height <= 0:
                    title_height = label.fontMetrics().lineSpacing() + 10
                label.setSizePolicy(
                    QSizePolicy.Policy.Preferred,
                    QSizePolicy.Policy.Fixed,
                )
                label.setFixedHeight(title_height)
                label.updateGeometry()
                title_styled = True
                continue
            if not subtitle_styled and label.text() == subtitle:
                label.setObjectName("newGameWizardPageSubtitle")
                label.setStyleSheet(
                    f"color: {self._wizard_subtitle_color}; font-size: "
                    f"{round(17 * _active_ui_font_scale())}px; "
                    "padding: 0 0 10px 0;"
                )
                label.ensurePolished()
                heading_width = max(320, self.width() - 100)
                subtitle_height = label.heightForWidth(heading_width)
                if subtitle_height <= 0:
                    subtitle_height = label.fontMetrics().lineSpacing() + 10
                label.setSizePolicy(
                    QSizePolicy.Policy.Preferred,
                    QSizePolicy.Policy.Fixed,
                )
                label.setFixedHeight(subtitle_height)
                label.updateGeometry()
                subtitle_styled = True

    def build_setup(self) -> dict[str, Any]:
        """Builds a normalized setup dictionary from wizard fields."""

        return normalize_new_game_setup(self.build_template_setup())

    def build_template_setup(self) -> dict[str, Any]:
        """Builds a raw wizard-shaped setup suitable for a partial template."""

        if self.simple:
            image_model = self.simple_image_combo.currentData()
            return {
                "title": self.title_input.text(),
                "character": {
                    "name": self.character_name_input.text(),
                    "gender_identity": self.character_gender_combo.currentData(),
                    "backstory": self.backstory_input.toPlainText(),
                },
                "specified_genre": self.genre_input.text(),
                "world_context": self.world_context_input.toPlainText(),
                "rules_version": RULES_VERSION,
                "skill_preset": "beginner",
                "audio": {**self.audio_defaults, **self._tts_settings_value()},
                "ai_settings": {
                    "text_model": self.simple_gm_combo.currentData(),
                    "model_intelligence": "faster" if self.simple_gm_combo.currentIndex() == 0 else "smarter",
                    "allowed_content_categories": self.model_content_combo.selected_categories(),
                    "additional_context": self.additional_ai_context_input.toPlainText().strip(),
                },
                "images": {"enabled": bool(image_model), "model": image_model},
            }

        self._new_game_ai_settings = self._new_game_ai_settings_from_controls()
        self._new_game_image_settings = self._new_game_image_settings_from_controls()
        calendar_type = self.calendar_type_combo.currentData() or "gregorian"
        calendar_settings = self._calendar_settings_for_setup(str(calendar_type))
        starting_calendar: dict[str, Any] = {}
        season_name = self.calendar_start_season_input.text().strip()
        if season_name:
            starting_calendar["season_name"] = season_name
        if self.calendar_start_year_input.value() > 0:
            starting_calendar["year"] = self.calendar_start_year_input.value()
        if self.calendar_start_month_input.value() > 0:
            starting_calendar["month_number"] = self.calendar_start_month_input.value()
        if self.calendar_start_day_input.value() > 0:
            starting_calendar["day_of_month"] = self.calendar_start_day_input.value()
        if self.calendar_start_time_checkbox.isChecked():
            start_time = self.calendar_start_time_input.time()
            starting_calendar["time_of_day_minutes"] = (
                start_time.hour() * 60 + start_time.minute()
            )
        economy_examples = deepcopy(self._legacy_economy_examples)

        skills = [
            {
                "name": skill_input.text(),
                "description": description_input.text(),
                "attribute": skill_input.attribute_input.currentData() or "",
                "level": level,
                "requires_ai_invention": (
                    not skill_input.text().strip()
                    or not description_input.text().strip()
                ),
            }
            for level, skill_input, description_input in self.skill_inputs
        ]
        selected_start_location = self._selected_starting_location_for_setup()
        setup = {
            "title": self.title_input.text(),
            "character": {
                **self._character_profile_from_controls(),
                "attributes": {a: widget.value() for a, widget in self.attribute_inputs.items()},
            },
            "skills": skills,
            "skill_preset": str(self.skill_preset_combo.currentData() or "professional"),
            "skill_level_plan": [level for level, _name, _description in self.skill_inputs],
            "magic": self._magic_setup_from_controls(),
            "fighting": self._fighting_setup_from_controls(),
            "survival": {"enabled": bool(self.survival_tracking_combo.currentData())},
            "rules_version": RULES_VERSION,
            "rank_baseline": str(self.rank_baseline_combo.currentData() or "professional"),
            "starter_inventory_mode": self._starter_inventory_mode(),
            "starter_items": self._starter_items_from_table(),
            "starting_npcs": self._starting_npcs_from_table(),
            "no_starting_npcs": self.no_starting_npcs_checkbox.isChecked()
            if hasattr(self, "no_starting_npcs_checkbox")
            else False,
            "starting_party_npc_ids": self._starting_party_npc_ids_from_table(),
            "starting_locations": self._starting_locations_from_table(),
            "starting_task": self._starting_task_from_controls(),
            "calendar": calendar_settings,
            "starting_calendar": starting_calendar,
            "starting_weather": self.calendar_start_weather_input.text().strip(),
            "audio": {
                "music_enabled": self.music_enabled_checkbox.isChecked(),
                "music_volume": self.music_volume_slider.value(),
                "sound_effects_enabled": (
                    self.sound_effects_enabled_checkbox.isChecked()
                ),
                "sound_effects_volume": self.sound_effects_volume_slider.value(),
                "background_ambience_enabled": (
                    self.background_ambience_enabled_checkbox.isChecked()
                ),
                "background_ambience_volume": (
                    self.background_ambience_volume_slider.value()
                ),
                **self._tts_settings_value(),
            },
            "pronunciation_map": dict(self._pronunciation_map),
            "ai_settings": dict(self._new_game_ai_settings),
            "images": dict(self._new_game_image_settings),
            "narration": {
                "tense": self.narration_tense_combo.currentData(),
                "style": self.narration_style_combo.currentData(),
            },
            "currency_denominations": self._currency_denominations_from_table(),
            "starting_wealth": self._starting_wealth_from_controls(),
            "currency_description": (
                describe_economy_examples(economy_examples)
                or self._legacy_currency_description
            ),
            "economy_examples": economy_examples,
            "specified_genre": self.genre_input.text(),
            "game_style": self.game_style_input.toPlainText(),
            "start_location": (
                selected_start_location.get("name") or self.start_location_input.text()
            ),
            "start_location_mode": (
                selected_start_location.get("location_mode")
                or self.start_location_mode_combo.currentData()
                or "suggestion"
            ),
            "opening_scene_request": self.opening_scene_request_input.toPlainText(),
            "world_context": self.world_context_input.toPlainText(),
            "world_species": self.world_species_editor.species(),
        }

        if self._template_images:
            setup["template_images"] = normalize_template_images(self._template_images)
        return setup

    def load_setup(self, setup: dict[str, Any]) -> None:
        """Populates wizard fields from a reusable setup template."""

        self._template_images = normalize_template_images(setup.get("template_images"))
        self._saved_character_id = None
        if setup.get("rules_version") != RULES_VERSION:
            raise ValueError("This template uses older rules. Create a new Stats template; no conversion is performed.")
        # Partial templates can be completed in the wizard.
        import copy
        setup = copy.deepcopy(setup)
        attributes = (setup.get("character") or {}).get("attributes")
        if attributes:
            setup["character"].pop("attributes", None)
        clean_setup = normalize_new_game_setup(setup)
        if attributes:
            clean_setup["character"]["attributes"] = attributes
        character = clean_setup["character"]
        calendar = clean_setup["calendar"]
        audio = {
            **clean_setup["audio"],
            "tts_custom_voices": merge_custom_voices(
                clean_setup["audio"].get("tts_custom_voices", []),
                self.audio_defaults.get("tts_custom_voices", []),
            ),
        }
        self._pronunciation_map = normalize_pronunciation_map(
            clean_setup.get("pronunciation_map", {})
        )
        narration = clean_setup["narration"]
        ai_settings = clean_setup["ai_settings"]

        self.title_input.setText(clean_setup["title"])
        self.genre_input.setText(clean_setup["specified_genre"])
        self.game_style_input.setPlainText(clean_setup["game_style"])
        self.start_location_input.setText(clean_setup["start_location"])
        self.opening_scene_request_input.setPlainText(
            clean_setup["opening_scene_request"]
        )
        _set_combo_to_data(
            self.start_location_mode_combo,
            clean_setup["start_location_mode"],
        )
        self.world_context_input.setPlainText(clean_setup["world_context"])
        self.world_species_editor.set_species(clean_setup["world_species"])
        self.starting_locations_table.setRowCount(0)

        for location in clean_setup["starting_locations"]:
            self._append_starting_location_row(location)

        self._refresh_starting_location_dropdowns()
        self._select_starting_location_combo_by_name(clean_setup["start_location"])
        self._load_starting_task(clean_setup["starting_task"])
        no_starting_npcs = bool(clean_setup.get("no_starting_npcs", False))
        self.starting_npcs_table.setRowCount(0)

        for npc in clean_setup["starting_npcs"]:
            self._append_starting_npc_row(npc)

        self._set_starting_party_npc_ids(
            clean_setup.get("starting_party_npc_ids", [])
        )

        if hasattr(self, "no_starting_npcs_checkbox"):
            self.no_starting_npcs_checkbox.blockSignals(True)
            self.no_starting_npcs_checkbox.setChecked(
                no_starting_npcs and self.starting_npcs_table.rowCount() == 0
            )
            self.no_starting_npcs_checkbox.blockSignals(False)
            self._sync_starting_npcs_controls()

        self._apply_new_game_ai_settings(
            {
                **ai_settings,
                "narration_tense": narration["tense"],
                "narration_style": narration["style"],
            },
            clean_setup["images"],
        )

        self.character_capacity_input.setValue(character.get("carrying_capacity_lb", 50))
        self._load_character_profile(character)
        self._load_magic_setup(clean_setup["magic"])
        self._load_fighting_setup(clean_setup["fighting"])
        survival = setup.get("survival")
        self._survival_choice_explicit = isinstance(survival, dict) and "enabled" in survival
        self.survival_tracking_combo.blockSignals(True)
        _set_combo_to_data(self.survival_tracking_combo, clean_setup["survival"]["enabled"])
        self.survival_tracking_combo.blockSignals(False)

        preset_index = self.skill_preset_combo.findData(clean_setup.get("skill_preset", "professional"))
        self.skill_preset_combo.setCurrentIndex(max(0, preset_index))
        if clean_setup.get("skill_preset") == "custom":
            for table in self.skill_tables.values():
                table.setRowCount(0)
            for skill in clean_setup["skills"]:
                self._add_starting_skill_row(
                    _safe_int(skill.get("level"), 1),
                    str(skill.get("name", "")),
                    str(skill.get("description", "")),
                    str(skill.get("attribute", "")),
                )
        else:
            for index, (_, skill_input, description_input) in enumerate(self.skill_inputs):
                skill = clean_setup["skills"][index] if index < len(clean_setup["skills"]) else {}
                skill_input.setText(str(skill.get("name", "")))
                description_input.setText(str(skill.get("description", "")))
                _set_combo_to_data(skill_input.attribute_input, starting_skill_attribute(skill.get("attribute")))

        _set_combo_to_data(self.rank_baseline_combo, clean_setup["rank_baseline"])
        for attribute, value in character["attributes"].items():
            self.attribute_inputs[attribute].setValue(value)
        self._refresh_point_buy()

        self.starter_items_table.setRowCount(0)
        self.starter_item_suggestions_table.setRowCount(0)
        self._set_starter_inventory_mode(clean_setup["starter_inventory_mode"])
        for item in clean_setup["starter_items"]:
            if item.get("requires_ai_invention") and item.get("item_request"):
                _append_starter_suggestion_table_row(
                    self.starter_item_suggestions_table,
                    "Item",
                    str(item["item_request"]),
                    magic_related=bool(item.get("magic_related", False)),
                )
            else:
                self._append_starter_item_row(item)

        self.currency_table.setRowCount(0)

        for denomination in clean_setup["currency_denominations"]:
            self._append_currency_row(denomination)

        self._load_starting_wealth(clean_setup["starting_wealth"])

        self._legacy_economy_examples = clean_setup["economy_examples"]

        self._legacy_currency_description = (
            "" if clean_setup["economy_examples"] else clean_setup["currency_description"]
        )

        _set_combo_to_data(
            self.calendar_type_combo,
            _calendar_type_from_settings(calendar),
        )
        self.calendar_generation_guidance_input.setPlainText(
            str(calendar.get("generation_guidance", "") or "")
        )
        starting_calendar = clean_setup.get("starting_calendar", {})
        if not isinstance(starting_calendar, dict):
            starting_calendar = {}
        self.calendar_start_season_input.setText(
            str(starting_calendar.get("season_name", "") or "")
        )
        self.calendar_start_year_input.setValue(
            min(9999, max(0, _safe_int(starting_calendar.get("year"), 0)))
        )
        self.calendar_start_month_input.setValue(
            min(24, max(0, _safe_int(starting_calendar.get("month_number"), 0)))
        )
        self.calendar_start_day_input.setValue(
            min(366, max(0, _safe_int(starting_calendar.get("day_of_month"), 0)))
        )
        raw_start_time = starting_calendar.get("time_of_day_minutes")
        has_start_time = raw_start_time is not None
        start_minutes = min(1439, max(0, _safe_int(raw_start_time, 8 * 60)))
        self.calendar_start_time_input.setTime(
            QTime(start_minutes // 60, start_minutes % 60)
        )
        self.calendar_start_time_checkbox.setChecked(has_start_time)
        self.calendar_start_weather_input.setText(
            str(clean_setup.get("starting_weather", "") or "")
        )
        self._custom_calendar_settings = dict(calendar)
        self._sync_calendar_settings_button()
        self.music_enabled_checkbox.setChecked(bool(audio["music_enabled"]))
        self.music_volume_slider.setValue(int(audio["music_volume"]))
        self.sound_effects_enabled_checkbox.setChecked(
            bool(audio["sound_effects_enabled"])
        )
        self.sound_effects_volume_slider.setValue(int(audio["sound_effects_volume"]))
        self.background_ambience_enabled_checkbox.setChecked(
            bool(audio["background_ambience_enabled"])
        )
        self.background_ambience_volume_slider.setValue(
            int(audio["background_ambience_volume"])
        )

        if self.tts_settings_widget is not None:
            self.tts_settings_widget.load_audio_settings(audio)

    def _apply_new_game_ai_settings(
        self,
        raw_settings: dict[str, Any],
        raw_images: dict[str, Any] | None = None,
    ) -> None:
        """Applies normalized settings to the dedicated wizard page."""

        modes = normalize_ai_mode_preferences(raw_settings)
        images = normalize_image_preferences(raw_images)
        narration = normalize_narration_preferences(
            {
                "tense": raw_settings.get("narration_tense"),
                "style": raw_settings.get("narration_style"),
            }
        )
        self._new_game_ai_settings = {
            "text_model": modes["text_model"],
            "model_intelligence": modes["model_intelligence"],
            "model_tone": modes["model_tone"],
            "response_length": modes["response_length"],
            "allowed_content_categories": modes[
                "allowed_content_categories"
            ],
            "additional_context": str(
                raw_settings.get("additional_context", "")
            ).strip(),
        }
        self._new_game_image_settings = images
        _set_combo_to_data(self.text_model_combo, modes["text_model"])
        self.smarter_ai_checkbox.setChecked(
            modes["model_intelligence"] == "smarter"
        )
        _set_combo_to_data(self.model_tone_combo, modes["model_tone"])
        _set_combo_to_data(self.response_length_combo, modes["response_length"])
        self.model_content_combo.set_selected_categories(
            list(modes["allowed_content_categories"])
        )
        _set_combo_to_data(self.narration_tense_combo, narration["tense"])
        _set_combo_to_data(self.narration_style_combo, narration["style"])
        self.additional_ai_context_input.setPlainText(
            self._new_game_ai_settings["additional_context"]
        )
        self.generated_images_enabled_checkbox.setChecked(images["enabled"])
        _set_combo_to_data(self.image_model_combo, images["model"])
        _set_combo_to_data(self.image_style_combo, images["style"])
        self._refresh_new_game_ai_descriptions()

    def _new_game_ai_settings_from_controls(self) -> dict[str, Any]:
        """Builds the normalized text-model preferences from page controls."""

        modes = normalize_ai_mode_preferences(
            {
                "text_model": self.text_model_combo.currentData(),
                "model_intelligence": (
                    "smarter" if self.smarter_ai_checkbox.isChecked() else "faster"
                ),
                "model_tone": self.model_tone_combo.currentData(),
                "response_length": self.response_length_combo.currentData(),
                "allowed_content_categories": (
                    self.model_content_combo.selected_categories()
                ),
            }
        )
        return {
            "text_model": modes["text_model"],
            "model_intelligence": modes["model_intelligence"],
            "model_tone": modes["model_tone"],
            "response_length": modes["response_length"],
            "allowed_content_categories": modes["allowed_content_categories"],
            "additional_context": self.additional_ai_context_input.toPlainText().strip(),
        }

    def _new_game_image_settings_from_controls(self) -> dict[str, Any]:
        """Builds normalized image-generation preferences from page controls."""

        return normalize_image_preferences(
            {
                "enabled": self.generated_images_enabled_checkbox.isChecked(),
                "model": self.image_model_combo.currentData(),
                "style": self.image_style_combo.currentData(),
            }
        )

    def _refresh_new_game_ai_descriptions(self) -> None:
        """Refreshes model-page descriptions and mode guidance."""

        text_model = text_model_metadata(self.text_model_combo.currentData())
        image_model = image_model_metadata(self.image_model_combo.currentData())
        image_style = image_style_metadata(self.image_style_combo.currentData())
        modes = normalize_ai_mode_preferences(
            {
                "model_tone": self.model_tone_combo.currentData(),
                "response_length": self.response_length_combo.currentData(),
                "allowed_content_categories": (
                    self.model_content_combo.selected_categories()
                ),
            }
        )
        today = date.today().isoformat()
        rates = standard_text_rates(text_model, today)
        text_tier = "Free tier available" if text_model["free_tier"] else "Paid API key required"
        text_price = f"${rates['input']:.2f} input / ${rates['output']:.2f} output per 1M tokens."
        if text_model["scheduled_increase"] and today < FLASH_RATE_CHANGE_DATE:
            future_rates = standard_text_rates(text_model, FLASH_RATE_CHANGE_DATE)
            text_price += f" From Jan 1, 2027, ${future_rates['input']:.2f} input / ${future_rates['output']:.2f} output."
        self.text_model_description.setText(f"{text_model['description']}\n{text_price} {text_tier}.")
        image_rates = image_model["rates"]
        image_price = image_model["size_prices"]["1K"]
        self.image_model_description.setText(
            f"{image_model['description']}\n${image_price:.4f} per 1K image in AI Adventure "
            f"plus ${image_rates['input']:.2f} per 1M input tokens. Paid API key required."
        )
        if text_model["scheduled_increase"] and today >= FLASH_RATE_CHANGE_DATE:
            text_model = {**text_model, "cost_rating": 7}
        self.image_style_description.setText(str(image_style["description"]))
        self._update_model_rating_bars(self.text_model_ratings, text_model, False)
        self._update_model_rating_bars(self.image_model_ratings, image_model, True)
        self.model_tone_description.setText(str(modes["model_tone_description"]))
        self.response_length_description.setText(
            str(modes["response_length_description"])
        )
        self.model_content_description.setText(
            "No Restrictions: all configurable Gemini harm categories may appear."
            if not modes["blocked_content_labels"]
            else "Allowed categories: "
            + (", ".join(modes["allowed_content_labels"]) or "None")
            + "."
        )
        enabled = self.generated_images_enabled_checkbox.isChecked()
        self.image_model_field.setVisible(enabled)
        self.image_style_field.setVisible(enabled)

    @staticmethod
    def _new_game_ai_choice_field(
        title: str,
        control: QWidget,
        description: QLabel,
        details: QWidget | None = None,
    ) -> QWidget:
        field = QWidget()
        layout = QVBoxLayout(field)
        layout.setContentsMargins(0, 3, 0, 6)
        layout.addWidget(QLabel(title))
        layout.addWidget(control)
        if details is not None:
            layout.addWidget(details)
        layout.addWidget(description)
        return field

    @staticmethod
    def _model_rating_bars() -> QWidget:
        """Creates the comparative rating bars shown under a model selector."""

        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(0, 2, 0, 2)
        # Keep the rating rows readable when the application font is enlarged.
        # A fixed 17 px height lets the format text overlap the neighboring row.
        layout.setSpacing(6)
        for key in ("cost_rating", "intelligence_rating", "speed_rating"):
            bar = QProgressBar()
            bar.setObjectName(f"model_{key}")
            bar.setRange(0, 10)
            bar.setValue(0)
            bar.setTextVisible(True)
            bar.setMinimumHeight(max(24, bar.fontMetrics().height() + 8))
            layout.addWidget(bar)
        return widget

    @staticmethod
    def _update_model_rating_bars(
        widget: QWidget,
        metadata: Any,
        image_model: bool,
    ) -> None:
        """Updates bars, using Quality instead of Intelligence for images."""

        labels = (
            ("Cost", "cost_rating"),
            (
                "Quality" if image_model else "Intelligence",
                "quality_rating" if image_model else "intelligence_rating",
            ),
            ("Speed", "speed_rating"),
        )
        for bar, (label, key) in zip(widget.findChildren(QProgressBar), labels):
            value = max(0, min(10, int(metadata.get(key, 0))))
            bar.setValue(value)
            bar.setFormat(f"{label}: {value}/10")
            bar.setStyleSheet(
                "QProgressBar::chunk { background-color: "
                f"{NewGameWizard._rating_bar_color(value, key == 'cost_rating')}; }}"
            )

    @staticmethod
    def _rating_bar_color(value: int, inverted: bool = False) -> str:
        """Returns a traffic-light color for a 1-to-10 model rating."""

        rating = max(0, min(10, int(value)))
        if inverted:
            if rating <= 4:
                return "#2eaf62"
            if rating <= 6:
                return "#d9a441"
            return "#d9534f"
        if rating >= 7:
            return "#2eaf62"
        if rating >= 5:
            return "#d9a441"
        return "#d9534f"

    def _open_ideas(self, topics: dict[str, str]) -> None:
        dialog = NewGameIdeaDialog(
            self, topics, self.genre_input.text(),
            self.character_gender_combo.currentData() or "",
        )
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def _idea_button(self, topic: str, title: str, *, text: str = "Idea…") -> QPushButton:
        button = QPushButton(text)
        button.setAccessibleName(title)
        button.setToolTip(title)
        button.setObjectName(f"idea_{topic}")
        button.clicked.connect(lambda: self._open_ideas({topic: title}))
        return button

    def _with_idea(self, editor: QWidget, topic: str, title: str) -> QWidget:
        row = QWidget()
        row.setFocusProxy(editor)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(editor, 1)
        layout.addWidget(self._idea_button(topic, title), alignment=Qt.AlignmentFlag.AlignTop)
        return row

    def _build_character_gender_combo(self) -> None:
        self.character_gender_combo = _NoWheelComboBox()
        self.character_gender_combo.addItem("Not specified", "")
        for gender in ("Male", "Female", "Nonbinary"):
            self.character_gender_combo.addItem(gender, gender)

    def _build_adventure_page(self) -> None:
        """Builds the adventure/world setup page."""

        page = QWizardPage()
        page.setTitle("Adventure Premise" if self.simple else "Adventure")
        page.setSubTitle(
            "Choose a genre or leave it open for the Game Master. The Game Master can fill in the rest."
            if self.simple else "Name the save and describe the kind of game you want."
        )

        self.title_input = QLineEdit()
        self.title_input.setText("New Adventure")
        self.genre_input = _MultiChoiceInput(self.choice_catalogs["genres"])
        self.world_context_input = QTextEdit()
        self.world_context_input.setPlaceholderText(
            "Named locations, factions, guilds, religions, political tensions, tone, themes..."
        )

        layout = QFormLayout()
        _configure_responsive_form(layout)
        layout.addRow("Game Name:", self._with_idea(self.title_input, "title", "Game Name Idea"))
        layout.addRow("Genres (select all that apply):", self.genre_input)
        if self.simple:
            self.character_name_input = QLineEdit()
            self.character_name_input.setPlaceholderText("Leave blank to let the Game Master choose")
            self._build_character_gender_combo()
            layout.addRow("Gender:", self.character_gender_combo)
            layout.addRow("Character Name:", self._with_idea(self.character_name_input, "character_name", "Character Name Idea"))
            self.backstory_input = QTextEdit()
            self.backstory_input.setPlaceholderText("Optional character history, goals, or relationships")
            layout.addRow("Backstory:", self._with_idea(self.backstory_input, "backstory", "Backstory Idea"))
        else:
            self.game_style_input = QTextEdit()
            self.game_style_input.setPlaceholderText(
                "Tone, realism, pacing, themes, or playstyle preferences..."
            )
            layout.addRow("Game Style:", self._with_idea(self.game_style_input, "style", "Game Style Idea"))
            self.start_location_input = QLineEdit()
            self.start_location_input.setPlaceholderText(
                "Optional: deserted island, frozen sea, crime scene, ruined store..."
            )
            self.start_location_input.setVisible(False)
            self.start_location_mode_combo = _NoWheelComboBox()
            self.start_location_mode_combo.addItem("Use as suggestion", "suggestion")
            self.start_location_mode_combo.addItem("Use exactly this", "exact")
            self.start_location_mode_combo.setVisible(False)
            self.opening_scene_request_input = QTextEdit()
            self.opening_scene_request_input.setPlaceholderText(
                "Optional: describe the situation, mood, event, or hook you want the opening scene to begin with..."
            )
        layout.addRow("World Details:", self._with_idea(self.world_context_input, "world", "World Details Idea"))
        if self.simple:
            more_ideas = QPushButton("More Ideas…")
            more_ideas.setToolTip("Browse ideas for your world details or backstory")
            more_ideas.clicked.connect(lambda: self._open_ideas({
                "location": "Location", "skill": "Skill", "opening": "Opening Scene",
                "npc": "NPC", "quest": "Quest", "item": "Starting Item",
            }))
            layout.addRow("", _button_row(more_ideas))
        page.setLayout(layout)

        self.adventure_page_id = self.addPage(page)

    def _build_simple_options_pages(self) -> None:
        page = QWizardPage()
        page.setTitle("Game Master and Images")
        self.simple_gm_combo = _NoWheelComboBox()
        self.simple_gm_combo.addItem("Fast", DEFAULT_TEXT_MODEL)
        self.simple_gm_combo.addItem("Smart", "gemini-3.6-flash")
        for index in range(self.simple_gm_combo.count()):
            model = text_model_metadata(self.simple_gm_combo.itemData(index))
            self.simple_gm_combo.setItemData(index, model["label"], Qt.ItemDataRole.ToolTipRole)
        self.simple_image_combo = _NoWheelComboBox()
        self.simple_image_combo.addItem("None", "")
        self.simple_image_combo.addItem("Fast", DEFAULT_IMAGE_MODEL)
        self.simple_image_combo.addItem("Quality", "gemini-nano-banana-3")
        for index in range(1, self.simple_image_combo.count()):
            model = image_model_metadata(self.simple_image_combo.itemData(index))
            self.simple_image_combo.setItemData(index, model["label"], Qt.ItemDataRole.ToolTipRole)
        form = QFormLayout(page)
        _configure_responsive_form(form)
        form.addRow("Game Master Type", self.simple_gm_combo)
        form.addRow("Image Generation", self.simple_image_combo)
        self.addPage(page)

        if self.tts_enabled:
            self._build_tts_page()

        safety_page = QWizardPage()
        safety_page.setTitle("Content Safety")
        safety_page.setSubTitle("Choose which content may appear in this adventure.")
        self.model_content_combo = ContentCategoryComboBox(parent=safety_page)
        self.additional_ai_context_input = QTextEdit(safety_page)
        self.additional_ai_context_input.setPlaceholderText("Optional topics or themes you want the Game Master to avoid")
        safety_form = QFormLayout(safety_page)
        _configure_responsive_form(safety_form)
        safety_form.addRow("Allowed Content", self.model_content_combo)
        safety_form.addRow("Content Boundaries", self.additional_ai_context_input)
        self.addPage(safety_page)
        self._build_api_key_page()

    def _build_api_key_page(self) -> None:
        """Builds the local Gemini API-key and consent page."""

        # Let addPage parent the form only when it belongs in the wizard.
        page = _GeminiApiKeyWizardPage(self.api_key_path, self.terms_acceptance_path)
        self.api_key_page = None
        if page.is_configured():
            return
        self.api_key_page = page
        self.addPage(page)

    def _build_starting_locations_page(self) -> None:
        """Builds the requested starting Travel locations page."""

        page = QWizardPage()
        page.setTitle("Locations")
        page.setSubTitle("Add starting locations the player character may know.")

        self.start_location_combo = _NoWheelComboBox()
        self.start_location_combo.addItem("Select from starting locations", "")
        self.start_location_combo.currentIndexChanged.connect(
            lambda _index: self._sync_start_location_from_locations_combo()
        )

        self.starting_locations_table = _AppTableWidget(0, 7)
        self.starting_locations_table.setColumnHidden(6, not is_playtesting_build())
        self.starting_locations_table.setHorizontalHeaderLabels(
            ["Name", "Description", "Location Mode", "Sublocation?", "Within", "Remove", "Location Scope"]
        )
        _configure_inline_table(
            self.starting_locations_table,
            STARTING_LOCATION_COLUMN_WIDTHS,
            minimum_height=240,
        )

        self.add_starting_location_button = QPushButton("Add Location")
        self.add_starting_location_button.clicked.connect(
            lambda: self._append_starting_location_row({})
        )

        layout = QVBoxLayout()
        form = QFormLayout()
        _configure_responsive_form(form)
        form.addRow("Start Location:", self.start_location_combo)
        layout.addLayout(form)
        _configure_responsive_table(
            self.starting_locations_table,
            stretch_columns={0, 1, 4},
            compact_columns={2, 3, 5},
        )
        location_idea = self._idea_button("location", "Location Idea", text="Location Idea…")
        layout.addWidget(_button_row(self.add_starting_location_button, location_idea, self._clear_table_button(
            self.starting_locations_table, "starting locations",
            after_clear=self._refresh_starting_location_dropdowns)))
        layout.addWidget(self.starting_locations_table)
        opening_scene_group = QGroupBox("Opening Scene Request")
        opening_scene_group_layout = QVBoxLayout(opening_scene_group)
        opening_scene_group_layout.addWidget(
            QLabel(
                "Suggest what you would like the first scene to be about at the selected starting location."
            )
        )
        opening_scene_group_layout.addWidget(self._with_idea(self.opening_scene_request_input, "opening", "Opening Scene Idea"))
        layout.addWidget(opening_scene_group, 1)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        page.setLayout(layout)

        self.starting_locations_page_id = self.addPage(page)

    def _append_starting_location_row(self, location: dict[str, Any]) -> None:
        """Adds one requested starting location row to the wizard table."""

        self._starting_location_row_id_counter += 1
        _append_starting_location_table_row(
            self.starting_locations_table,
            location,
            self._starting_location_row_id_counter,
            self._remove_starting_location_row,
            name_options=self.choice_catalogs.get("locations", []),
        )
        row = self.starting_locations_table.rowCount() - 1
        name_widget = self.starting_locations_table.cellWidget(row, 0)
        sublocation_widget = self.starting_locations_table.cellWidget(row, 3)
        parent_widget = self.starting_locations_table.cellWidget(row, 4)

        if isinstance(name_widget, _CatalogComboBox):
            name_widget.editTextChanged.connect(
                lambda _text: self._refresh_starting_location_dropdowns()
            )
        elif isinstance(name_widget, QLineEdit):
            name_widget.textChanged.connect(
                lambda _text: self._refresh_starting_location_dropdowns()
            )

        if isinstance(sublocation_widget, QCheckBox):
            sublocation_widget.toggled.connect(
                lambda _checked: self._refresh_starting_location_dropdowns()
            )

        if isinstance(parent_widget, QComboBox):
            parent_widget.currentIndexChanged.connect(
                lambda _index: self._refresh_starting_location_dropdowns()
            )
        description_widget = self.starting_locations_table.cellWidget(row, 1)
        if isinstance(description_widget, QLineEdit):
            def location_name_is_present() -> bool:
                if isinstance(name_widget, _CatalogComboBox):
                    if name_widget.currentData() == name_widget.CUSTOM_DATA:
                        name_editor = name_widget.lineEdit()
                        return bool(name_editor is not None and name_editor.text().strip())
                    return bool(name_widget.text().strip())
                if isinstance(name_widget, QLineEdit):
                    return bool(name_widget.text().strip())
                return False

            description_widget.setEnabled(
                location_name_is_present()
            )

            def sync_description_enabled(*_args: Any) -> None:
                description_widget.setEnabled(location_name_is_present())

            if isinstance(name_widget, _CatalogComboBox):
                name_widget.editTextChanged.connect(sync_description_enabled)
                name_widget.currentIndexChanged.connect(sync_description_enabled)
            elif isinstance(name_widget, QLineEdit):
                name_widget.textChanged.connect(sync_description_enabled)
        if isinstance(name_widget, _CatalogComboBox) and isinstance(description_widget, QLineEdit):
            name_widget.currentIndexChanged.connect(
                lambda _index, source=name_widget, target=description_widget:
                    self._apply_catalog_description(source, target, "locations")
            )
            if not description_widget.text().strip():
                self._apply_catalog_description(name_widget, description_widget, "locations")

        self._refresh_starting_location_dropdowns()

    def _remove_starting_location_row(self, button: QPushButton) -> None:
        """Removes the starting location row containing button."""

        _remove_table_row_by_button(self.starting_locations_table, button)
        self._refresh_starting_location_dropdowns()

    def _apply_catalog_description(
        self, name_input: _CatalogComboBox, description_input: QLineEdit, category: str
    ) -> None:
        name = name_input.text().strip().casefold()
        description = self.choice_descriptions.get(category, {}).get(name, "")
        description_input.setText(description)

    def _apply_catalog_text_description(
        self, name_input: _CatalogComboBox, description_input: QWidget, category: str
    ) -> None:
        description = self.choice_descriptions.get(
            category, {}
        ).get(name_input.text().strip().casefold(), "")
        if isinstance(description_input, QTextEdit):
            description_input.setPlainText(description)
        elif isinstance(description_input, QLineEdit):
            description_input.setText(description)

    def _starting_locations_from_table(self) -> list[dict[str, Any]]:
        """Reads requested starting location rows from the wizard table."""

        return _starting_locations_from_table(self.starting_locations_table)

    def _selected_starting_location_for_setup(self) -> dict[str, str]:
        """Returns the Locations-page selected start location, if any."""

        if not hasattr(self, "start_location_combo"):
            return {}

        row_id = self.start_location_combo.currentData()

        if row_id in (None, ""):
            return {}

        row = _starting_location_row_for_id(self.starting_locations_table, row_id)

        if row < 0:
            return {}

        name_widget = self.starting_locations_table.cellWidget(row, 0)
        mode_widget = self.starting_locations_table.cellWidget(row, 2)
        name = _starting_location_name_from_widget(name_widget)

        if not name:
            return {}

        return {
            "name": name,
            "location_mode": (
                str(mode_widget.currentData())
                if isinstance(mode_widget, QComboBox)
                else "suggestion"
            ),
        }

    def _sync_start_location_from_locations_combo(self) -> None:
        """Uses the Locations-page selection as the actual starting location."""

        if not hasattr(self, "start_location_combo"):
            return

        row_id = self.start_location_combo.currentData()
        if row_id in (None, ""):
            return

        row = _starting_location_row_for_id(self.starting_locations_table, row_id)

        if row < 0:
            return

        name_widget = self.starting_locations_table.cellWidget(row, 0)
        mode_widget = self.starting_locations_table.cellWidget(row, 2)
        name = _starting_location_name_from_widget(name_widget)

        if not name:
            return

        self.start_location_input.setText(name)

        if isinstance(mode_widget, QComboBox):
            _set_combo_to_data(
                self.start_location_mode_combo,
                str(mode_widget.currentData() or "suggestion"),
            )

    def _refresh_starting_location_dropdowns(self) -> None:
        """Keeps start and parent-location dropdowns aligned with live row names."""

        if not hasattr(self, "starting_locations_table"):
            return

        locations = _starting_location_options_from_table(self.starting_locations_table)
        selected_start = (
            self.start_location_combo.currentData()
            if hasattr(self, "start_location_combo")
            else ""
        )

        if hasattr(self, "start_location_combo"):
            self.start_location_combo.blockSignals(True)
            self.start_location_combo.clear()
            self.start_location_combo.addItem("Select from starting locations", "")

            for row_id, name in locations:
                self.start_location_combo.addItem(name, row_id)

            _set_combo_to_data(self.start_location_combo, str(selected_start or ""))
            self.start_location_combo.blockSignals(False)

        valid_ids = {row_id for row_id, _name in locations}
        _sync_starting_location_parent_dropdowns(
            self.starting_locations_table,
            locations,
        )
        if hasattr(self, "starting_npcs_table"):
            _sync_starting_npc_location_dropdowns(
                self.starting_npcs_table,
                locations,
                existing_location_ids={
                    _starting_location_row_id_for_row(self.starting_locations_table, row)
                    for row in range(self.starting_locations_table.rowCount())
                    if not self.starting_locations_table.isRowHidden(row)
                },
            )
        if hasattr(self, "starting_party_table"):
            self._sync_starting_party_choices()

        if str(selected_start or "") not in valid_ids and hasattr(
            self,
            "start_location_combo",
        ):
            self.start_location_combo.setCurrentIndex(0)
            if selected_start not in (None, ""):
                self.start_location_input.clear()
            return

        self._sync_start_location_from_locations_combo()

    def _select_starting_location_combo_by_name(self, name: str) -> None:
        """Selects a structured start-location row by visible location name."""

        if not hasattr(self, "start_location_combo"):
            return

        clean_name = str(name or "").strip().casefold()

        if not clean_name:
            return

        for index in range(self.start_location_combo.count()):
            if self.start_location_combo.itemText(index).strip().casefold() == clean_name:
                self.start_location_combo.setCurrentIndex(index)
                return

    def _build_starting_task_page(self) -> None:
        """Builds the optional opening quest page."""

        page = QWizardPage()
        page.setTitle("Starting Quest")
        page.setSubTitle("Choose whether the save starts with an active quest.")

        self.starting_task_mode_combo = _NoWheelComboBox()
        self.starting_task_mode_combo.addItem("No starting quest", "none")
        self.starting_task_mode_combo.addItem("Let the A.I. create one", "ai")
        self.starting_task_mode_combo.addItem("Use a custom starting quest", "custom")
        self.starting_task_mode_combo.currentIndexChanged.connect(
            lambda _index: self._sync_starting_task_controls()
        )

        self.starting_task_guidance_input = QTextEdit()
        self.starting_task_guidance_input.setPlaceholderText(
            "Optional: describe the kind of starting quest you have in mind. "
            "The A.I. will use this as inspiration and fill in the details."
        )
        self.starting_task_guidance_input.setMinimumHeight(120)
        self.starting_task_guidance_input.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Expanding,
        )
        self.starting_task_guidance_group = QGroupBox("Optional A.I. Quest Nudge")
        guidance_layout = QVBoxLayout()
        guidance_layout.addWidget(self._with_idea(self.starting_task_guidance_input, "quest", "Quest Idea"))
        self.starting_task_guidance_group.setLayout(guidance_layout)

        self.starting_task_name_input = _CatalogComboBox(
            self.choice_catalogs.get("quests", []),
            placeholder="Choose a saved quest or select Custom",
        )
        self.starting_task_description_input = QTextEdit()
        self.starting_task_description_input.setPlaceholderText(
            "What the quest is about. Leave blanks for the A.I. to complete."
        )
        self.starting_task_requester_input = _CatalogComboBox(
            ["Self", "A local faction", "A shopkeeper", *self.choice_catalogs.get("npcs", [])],
            placeholder="Choose a saved NPC or select Custom",
        )
        self.starting_task_location_input = _CatalogComboBox(
            self.choice_catalogs.get("locations", []),
            placeholder="Choose a saved location or select Custom",
        )
        self.starting_task_reward_input = QLineEdit()
        self.starting_task_reward_input.setPlaceholderText("Reward, N/A, or blank")
        self.starting_task_due_date_input = QLineEdit()
        self.starting_task_due_date_input.setPlaceholderText("Deadline, N/A, or blank")

        self.starting_task_custom_group = QGroupBox("Custom Quest Draft")
        custom_form = QFormLayout()
        _configure_responsive_form(custom_form)
        custom_form.addRow("Name:", self.starting_task_name_input)
        custom_form.addRow("Description:", self.starting_task_description_input)
        custom_form.addRow("Requester:", self.starting_task_requester_input)
        custom_form.addRow("Location:", self.starting_task_location_input)
        custom_form.addRow("Reward:", self.starting_task_reward_input)
        custom_form.addRow("Due:", self.starting_task_due_date_input)
        custom_form.addRow("", _button_row(self._idea_button("quest", "Quest Idea", text="Quest Idea…")))
        self.starting_task_custom_group.setLayout(custom_form)
        self.starting_task_name_input.currentIndexChanged.connect(
            lambda _index: self._apply_catalog_text_description(
                self.starting_task_name_input,
                self.starting_task_description_input,
                "quests",
            )
        )

        layout = QVBoxLayout()
        layout.addWidget(QLabel("Opening quest mode"))
        layout.addWidget(self.starting_task_mode_combo)
        layout.addWidget(self.starting_task_guidance_group)
        layout.addWidget(self.starting_task_custom_group)
        layout.addStretch()
        page.setLayout(layout)

        self.addPage(page)
        self._sync_starting_task_controls()

    def _sync_starting_task_controls(self) -> None:
        """Shows custom quest fields only when custom mode is selected."""

        if not hasattr(self, "starting_task_custom_group"):
            return

        mode = self.starting_task_mode_combo.currentData()
        self.starting_task_guidance_group.setVisible(mode == "ai")
        is_custom = mode == "custom"
        self.starting_task_custom_group.setVisible(is_custom)

    def _starting_task_from_controls(self) -> dict[str, Any]:
        """Reads the optional starting quest page."""

        mode = str(self.starting_task_mode_combo.currentData() or "none")
        return {
            "mode": mode,
            "guidance": self.starting_task_guidance_input.toPlainText(),
            "task": {
                "name": self.starting_task_name_input.text(),
                "category": "Quest",
                "description": self.starting_task_description_input.toPlainText(),
                "requester": self.starting_task_requester_input.text(),
                "location": self.starting_task_location_input.text(),
                "reward": self.starting_task_reward_input.text(),
                "due_date": self.starting_task_due_date_input.text(),
                "due_elapsed_minutes": -1,
            },
        }

    def _load_starting_task(self, starting_task: dict[str, Any]) -> None:
        """Loads optional starting quest controls from normalized setup."""

        task_setup = starting_task if isinstance(starting_task, dict) else {}
        task = task_setup.get("task", {})
        if not isinstance(task, dict):
            task = {}

        _set_combo_to_data(
            self.starting_task_mode_combo,
            str(task_setup.get("mode", "none")),
        )
        self.starting_task_guidance_input.setPlainText(
            str(task_setup.get("guidance", ""))
        )
        self.starting_task_name_input.setText(str(task.get("name", "")))
        self.starting_task_description_input.setPlainText(
            str(task.get("description", ""))
        )
        self.starting_task_requester_input.setText(str(task.get("requester", "")))
        self.starting_task_location_input.setText(str(task.get("location", "")))
        self.starting_task_reward_input.setText(str(task.get("reward", "")))
        self.starting_task_due_date_input.setText(str(task.get("due_date", "")))
        self._sync_starting_task_controls()

    def _build_starting_npcs_page(self) -> None:
        """Builds the requested starting NPCs page."""

        page = QWizardPage()
        page.setTitle("NPCs")
        page.setSubTitle(
            "Add starting NPCs the player character may know. Suggestion lets the AI develop "
            "the description. It keeps names and callsigns like Ellen or Ghost, and names "
            "characters entered as a role like Healer."
        )

        self.starting_npcs_table = _AppTableWidget(0, 5)
        self.starting_npcs_table.setHorizontalHeaderLabels(
            ["Name", "Location", "Description", "Description Mode", "Remove"]
        )
        _configure_inline_table(
            self.starting_npcs_table,
            STARTING_NPC_COLUMN_WIDTHS,
            minimum_height=240,
        )
        _configure_responsive_table(
            self.starting_npcs_table,
            stretch_columns={0, 1, 2},
            compact_columns={3, 4},
        )

        self.no_starting_npcs_checkbox = QCheckBox("No starting NPCs")
        self.no_starting_npcs_checkbox.toggled.connect(
            self._handle_no_starting_npcs_toggled
        )
        self.add_npc_button = QPushButton("Add NPC")
        self.add_npc_button.clicked.connect(lambda: self._append_starting_npc_row({}))

        npc_editor_layout = QVBoxLayout()
        npc_editor_layout.setContentsMargins(0, 0, 0, 0)
        npc_editor_layout.setSpacing(8)
        npc_idea = self._idea_button("npc", "NPC Idea", text="NPC Idea…")
        npc_editor_layout.addWidget(_button_row(self.add_npc_button, npc_idea, self._clear_table_button(
            self.starting_npcs_table, "starting NPCs", after_clear=self._sync_starting_party_choices)))
        npc_editor_layout.addWidget(self.starting_npcs_table)
        self.starting_npcs_editor_container = QWidget()
        self.starting_npcs_editor_container.setLayout(npc_editor_layout)
        self.starting_npcs_editor_container.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Maximum,
        )

        layout = QVBoxLayout()
        layout.addWidget(self.no_starting_npcs_checkbox)
        layout.addWidget(self.starting_npcs_editor_container)
        layout.addStretch()
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        page.setLayout(layout)

        self.starting_npcs_page_id = self.addPage(page)
        self._sync_starting_npcs_controls()

    def _append_starting_npc_row(self, npc: dict[str, Any]) -> None:
        """Adds one requested starting NPC row to the wizard table."""

        _append_starting_npc_table_row(
            self.starting_npcs_table,
            npc,
            self._remove_starting_npc_row,
            location_options=_starting_location_options_from_table(
                self.starting_locations_table
            ),
            change_callback=self._sync_starting_party_choices,
            name_options=self.choice_catalogs.get("npcs", []),
        )
        row = self.starting_npcs_table.rowCount() - 1
        name_widget = self.starting_npcs_table.cellWidget(row, 0)
        description_widget = self.starting_npcs_table.cellWidget(row, 2)
        if isinstance(name_widget, _CatalogComboBox) and isinstance(description_widget, QLineEdit):
            name_widget.currentIndexChanged.connect(
                lambda _index, source=name_widget, target=description_widget:
                    self._apply_catalog_description(source, target, "npcs")
            )
            if not description_widget.text().strip():
                self._apply_catalog_description(name_widget, description_widget, "npcs")
        self._sync_starting_party_choices()

    def _remove_starting_npc_row(self, button: QPushButton) -> None:
        """Removes the starting NPC row containing button."""

        _remove_table_row_by_button(self.starting_npcs_table, button)
        self._sync_starting_party_choices()

    def _starting_npcs_from_table(self) -> list[dict[str, Any]]:
        """Reads requested starting NPC rows from the wizard table."""

        if (
            hasattr(self, "no_starting_npcs_checkbox")
            and self.no_starting_npcs_checkbox.isChecked()
        ):
            return []

        return _starting_npcs_from_table(self.starting_npcs_table)

    def _handle_no_starting_npcs_toggled(self, checked: bool) -> None:
        """Confirms and applies the no-starting-NPCs option."""

        if checked and self.starting_npcs_table.rowCount() > 0:
            result = QMessageBox.question(
                self,
                "Clear Starting NPCs",
                "Are you sure you want to clear all NPCs?",
            )

            if result != QMessageBox.StandardButton.Yes:
                self.no_starting_npcs_checkbox.blockSignals(True)
                self.no_starting_npcs_checkbox.setChecked(False)
                self.no_starting_npcs_checkbox.blockSignals(False)
                self._sync_starting_npcs_controls()
                return

            self.starting_npcs_table.setRowCount(0)
            self._sync_starting_party_choices()

        self._sync_starting_npcs_controls()

    def _sync_starting_npcs_controls(self) -> None:
        """Hides starting NPC editing while the no-NPCs option is active."""

        if not hasattr(self, "no_starting_npcs_checkbox"):
            return

        allow_npcs = not self.no_starting_npcs_checkbox.isChecked()
        self.starting_npcs_editor_container.setVisible(allow_npcs)

    def _build_starting_party_page(self) -> None:
        """Builds the starting-party selector from the Wizard NPC list."""

        page = QWizardPage()
        page.setTitle("Party")
        page.setSubTitle(
            "Choose which starting NPCs are already traveling with the player."
        )

        self.starting_party_npc_combo = QComboBox()
        self.add_starting_party_member_button = QPushButton("Add to Party")
        self.add_starting_party_member_button.clicked.connect(
            self._add_selected_starting_party_member
        )
        selection_controls = _button_row(
            self.starting_party_npc_combo,
            self.add_starting_party_member_button,
        )
        selection_form = QFormLayout()
        _configure_responsive_form(selection_form)
        selection_form.addRow("NPC to Add:", selection_controls)
        self.starting_party_selection_container = QWidget()
        self.starting_party_selection_container.setLayout(selection_form)

        self.starting_party_table = _AppTableWidget(0, 3)
        self.starting_party_table.setHorizontalHeaderLabels(
            ["NPC", "Starting Location", "Remove"]
        )
        _configure_inline_table(
            self.starting_party_table,
            (360, 320, 90),
            minimum_height=240,
        )
        _configure_responsive_table(
            self.starting_party_table,
            stretch_columns={0, 1},
            compact_columns={2},
        )
        explanation = QLabel(
            "Party members remain the same NPCs shown on the NPC page and retain "
            "the same hidden NPC ID. Removing an NPC there also removes them here."
        )
        explanation.setWordWrap(True)
        self.starting_party_empty_label = QLabel()
        self.starting_party_empty_label.setWordWrap(True)

        layout = QVBoxLayout()
        layout.addWidget(explanation)
        layout.addWidget(self.starting_party_selection_container)
        layout.addWidget(self.starting_party_empty_label)
        layout.addWidget(_button_row(self._clear_table_button(
            self.starting_party_table, "starting party", after_clear=self._sync_starting_party_choices)))
        layout.addWidget(self.starting_party_table)
        layout.addStretch()
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        page.setLayout(layout)
        self.starting_party_page_id = self.addPage(page)
        self._sync_starting_party_choices()

    def _starting_npc_choices(self) -> list[dict[str, str]]:
        """Reads current NPC names and locations with their stable hidden IDs."""

        choices: list[dict[str, str]] = []
        for row in range(self.starting_npcs_table.rowCount()):
            name_widget = self.starting_npcs_table.cellWidget(row, 0)
            location_widget = self.starting_npcs_table.cellWidget(row, 1)
            if not isinstance(name_widget, (QLineEdit, _CatalogComboBox)):
                continue
            npc_id = str(name_widget.property("npc_id") or "").strip()
            if not npc_id:
                continue
            name = name_widget.text().strip() or f"Unnamed NPC {row + 1}"
            location = (
                location_widget.currentText().strip()
                if isinstance(location_widget, QComboBox)
                and location_widget.currentData() not in (None, "")
                else ""
            )
            choices.append({"npc_id": npc_id, "name": name, "location": location})
        return choices

    def _starting_party_npc_ids_from_table(self) -> list[str]:
        """Reads selected party identities from the Party page."""

        npc_ids: list[str] = []
        for row in range(self.starting_party_table.rowCount()):
            item = self.starting_party_table.item(row, 0)
            npc_id = (
                str(item.data(Qt.ItemDataRole.UserRole) or "").strip()
                if item is not None
                else ""
            )
            if npc_id and npc_id not in npc_ids:
                npc_ids.append(npc_id)
        return npc_ids

    def _set_starting_party_npc_ids(self, npc_ids: Any) -> None:
        """Loads selected IDs, dropping any that are absent from the NPC page."""

        requested = (
            [str(value).strip() for value in npc_ids]
            if isinstance(npc_ids, list)
            else []
        )
        available = {choice["npc_id"] for choice in self._starting_npc_choices()}
        self.starting_party_table.setRowCount(0)
        for npc_id in requested:
            if npc_id in available:
                self._append_starting_party_member_row(npc_id)
        self._sync_starting_party_choices()

    def _append_starting_party_member_row(self, npc_id: str) -> None:
        """Adds one selected NPC identity to the Party table."""

        choice = next(
            (
                entry
                for entry in self._starting_npc_choices()
                if entry["npc_id"] == npc_id
            ),
            None,
        )
        if choice is None or npc_id in self._starting_party_npc_ids_from_table():
            return
        row = self.starting_party_table.rowCount()
        self.starting_party_table.insertRow(row)
        name_item = QTableWidgetItem(choice["name"])
        name_item.setData(Qt.ItemDataRole.UserRole, npc_id)
        location_item = QTableWidgetItem(choice["location"] or "Not specified")
        location_item.setData(Qt.ItemDataRole.UserRole, npc_id)
        self.starting_party_table.setItem(row, 0, name_item)
        self.starting_party_table.setItem(row, 1, location_item)
        _set_remove_row_button(
            self.starting_party_table,
            row,
            2,
            "party member",
            self._remove_starting_party_member_row,
        )

    def _remove_starting_party_member_row(self, button: QPushButton) -> None:
        """Removes one confirmed member from the starting party."""

        if _remove_table_row_by_button(self.starting_party_table, button) >= 0:
            self._sync_starting_party_choices()

    def _add_selected_starting_party_member(self) -> None:
        """Adds the NPC currently selected in the dropdown."""

        npc_id = str(self.starting_party_npc_combo.currentData() or "").strip()
        if npc_id:
            self._append_starting_party_member_row(npc_id)
            self._sync_starting_party_choices()

    def _sync_starting_party_choices(self) -> None:
        """Refreshes Party selections and options from the live Wizard NPC rows."""

        if not hasattr(self, "starting_party_table"):
            return
        choices = self._starting_npc_choices()
        choices_by_id = {choice["npc_id"]: choice for choice in choices}
        selected_ids = [
            npc_id
            for npc_id in self._starting_party_npc_ids_from_table()
            if npc_id in choices_by_id
        ]

        self.starting_party_table.setRowCount(0)
        for npc_id in selected_ids:
            self._append_starting_party_member_row(npc_id)

        previous_id = str(self.starting_party_npc_combo.currentData() or "").strip()
        self.starting_party_npc_combo.blockSignals(True)
        self.starting_party_npc_combo.clear()
        for choice in choices:
            if choice["npc_id"] in selected_ids:
                continue
            label = choice["name"]
            if choice["location"]:
                label = f"{label} — {choice['location']}"
            self.starting_party_npc_combo.addItem(label, choice["npc_id"])
        restored_index = self.starting_party_npc_combo.findData(previous_id)
        if restored_index >= 0:
            self.starting_party_npc_combo.setCurrentIndex(restored_index)
        self.starting_party_npc_combo.blockSignals(False)
        self.add_starting_party_member_button.setEnabled(
            self.starting_party_npc_combo.count() > 0
        )
        has_choices = self.starting_party_npc_combo.count() > 0
        has_party_members = self.starting_party_table.rowCount() > 0
        has_any_npcs = bool(choices)
        self.starting_party_selection_container.setVisible(has_choices)
        self.starting_party_table.setVisible(has_party_members)
        if not has_any_npcs:
            empty_text = "Add NPCs on the previous page before choosing a starting party."
        elif not has_party_members:
            empty_text = "No NPCs are in the starting party yet."
        else:
            empty_text = ""
        self.starting_party_empty_label.setText(empty_text)
        self.starting_party_empty_label.setVisible(bool(empty_text))

    def _build_character_page(self) -> None:
        """Builds the character page."""

        page = QWizardPage()
        page.setTitle("Character")
        page.setSubTitle("Describe the player character.")

        self.character_name_input = QLineEdit()
        self.character_name_input.setText("Player Name")
        self.character_name_pronunciation_input = QLineEdit()
        self.character_name_pronunciation_input.setPlaceholderText(
            "Optional: kah-tha-lah, or /kəˈθɑlə/ for exact IPA"
        )
        self.character_pronouns_combo = _NoWheelComboBox()
        for pronouns in CHARACTER_PRONOUN_OPTIONS:
            self.character_pronouns_combo.addItem(pronouns, pronouns)
        self.character_pronouns_combo.addItem("Other", "other")
        self.character_custom_pronouns_input = QLineEdit()
        self.character_custom_pronouns_input.setPlaceholderText(
            "Enter custom pronouns, such as Xe/Xem"
        )
        self.character_pronouns_combo.currentIndexChanged.connect(
            self._sync_character_pronoun_controls
        )
        self._set_character_pronouns(DEFAULT_CHARACTER_PRONOUNS)
        self._build_character_gender_combo()
        self._preferred_character_species = ""
        self.character_species_combo = CharacterSpeciesCombo()
        self.character_species_combo.activated.connect(self._remember_character_species)
        self.world_species_editor.roster_changed.connect(self._sync_character_species)
        self._sync_character_species()
        self.character_age_input = CharacterAgeInput()
        self.character_measurements = CharacterMeasurements()

        self.appearance_input = QTextEdit()
        self.backstory_input = QTextEdit()
        self.character_capacity_input = QDoubleSpinBox()
        self.character_capacity_input.setRange(0, 1_000_000)
        self.character_capacity_input.setDecimals(2)
        self.character_capacity_input.setSuffix(" lb")
        self.character_capacity_input.setValue(50)
        self.character_capacity_input.setReadOnly(True)
        self.character_capacity_input.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.character_capacity_input.setToolTip("Derived from Strength × 5 lb. Cargo in equipped containers is tracked separately during play.")
        self.character_notes_input = QTextEdit()

        self.appearance_input.setPlaceholderText("Appearance, clothing, visible traits, voice...")
        self.backstory_input.setPlaceholderText("Origin, history, goals, relationships...")
        self.character_notes_input.setPlaceholderText("Other character notes the AI should know...")

        layout = QFormLayout()
        self.character_form_layout = layout
        _configure_responsive_form(layout)
        self.load_saved_character_button = QPushButton("Choose Saved Character…")
        self.load_saved_character_button.clicked.connect(self._choose_saved_character)
        self.save_character_button = QPushButton("Save to Saved Characters")
        self.save_character_button.clicked.connect(self._save_to_character_library)
        library_buttons = _button_row(self.load_saved_character_button, self.save_character_button)
        library_buttons.setVisible(self.saved_character_library is not None)
        layout.addRow(library_buttons)
        layout.addRow("Name:", self._with_idea(self.character_name_input, "character_name", "Character Name Idea"))
        layout.addRow("Name Pronunciation:", self.character_name_pronunciation_input)
        layout.addRow("Pronouns:", self.character_pronouns_combo)
        layout.addRow("Custom Pronouns:", self.character_custom_pronouns_input)
        layout.addRow("Gender:", self.character_gender_combo)
        layout.addRow("Species:", self.character_species_combo)
        layout.addRow("Age:", self.character_age_input)
        self.character_measurements.add_rows(layout)
        layout.addRow("Appearance:", self._with_idea(self.appearance_input, "appearance", "Appearance Idea"))
        layout.addRow("Backstory:", self._with_idea(self.backstory_input, "backstory", "Backstory Idea"))
        layout.addRow("Base carrying capacity:", self.character_capacity_input)
        layout.addRow("Notes:", self.character_notes_input)
        self._sync_character_pronoun_controls()
        page.setLayout(layout)

        self.character_page_id = self.addPage(page)

    def _remember_character_species(self, _index: int) -> None:
        self._preferred_character_species = self.character_species_combo.currentData() or ""

    def _sync_character_species(self) -> None:
        self.character_species_combo.set_species(self.world_species_editor.species(), self._preferred_character_species)

    def _character_profile_from_controls(self) -> dict[str, Any]:
        return {
            "name": self.character_name_input.text(),
            "name_pronunciation": self.character_name_pronunciation_input.text(),
            "pronouns": self._character_pronouns_from_controls(),
            "gender_identity": self.character_gender_combo.currentData() or "",
            "species": self.character_species_combo.currentData() or "",
            "age": self.character_age_input.age(),
            **self.character_measurements.profile(),
            "appearance": self.appearance_input.toPlainText(),
            "backstory": self.backstory_input.toPlainText(),
            "notes": self.character_notes_input.toPlainText(),
        }

    def _load_character_profile(self, character: dict[str, Any]) -> None:
        self.character_name_input.setText(character["name"])
        self.character_name_pronunciation_input.setText(character["name_pronunciation"])
        self._set_character_pronouns(character["pronouns"])
        gender = str(character.get("gender_identity") or "").strip()
        gender_index = self.character_gender_combo.findData(gender)
        if gender_index < 0:
            self.character_gender_combo.addItem(gender, gender)
            gender_index = self.character_gender_combo.count() - 1
        self.character_gender_combo.setCurrentIndex(gender_index)
        self._preferred_character_species = character.get("species") or ""
        self._sync_character_species()
        self.character_age_input.setValue(normalize_character_age(character.get("age")) or 0)
        self.character_measurements.set_profile(character)
        self.appearance_input.setPlainText(character["appearance"])
        self.backstory_input.setPlainText(character["backstory"])
        self.character_notes_input.setPlainText(character["notes"])

    def _save_to_character_library(self) -> None:
        if self.saved_character_library is None:
            return
        character = self._character_profile_from_controls()
        name = character["name"].strip().casefold()
        portrait = next((image for image in self._template_images if image["subject_type"] == "player"
                         and image["display_name"].casefold() == name), None)
        if portrait is None and self._saved_character_id is not None and name:
            attached = next((image for image in self._template_images if image["subject_type"] == "player"), None)
            if attached is not None:
                portrait = {**attached, "display_name": character["name"].strip()}
        saved_id = save_profile(self, self.saved_character_library, character, portrait=portrait,
                                character_id=self._saved_character_id)
        if saved_id is not None:
            self._saved_character_id = saved_id
            if portrait is not None:
                self._template_images = [image for image in self._template_images if image["subject_type"] != "player"]
                self._template_images.append(portrait)

    def _choose_saved_character(self) -> None:
        if self.saved_character_library is None:
            return
        dialog = SavedCharactersDialog(self.saved_character_library, self, choose=True)
        dialog.exec()
        character = dialog.selected_character
        dialog.deleteLater()
        if character is None:
            return
        self._saved_character_id = None if character.bundled else character.id
        self._load_character_profile(character.profile)
        self._template_images = [image for image in self._template_images if image["subject_type"] != "player"]
        if character.portrait is not None:
            self._template_images.append(character.portrait)

    def _sync_character_pronoun_controls(self, _index: int = -1) -> None:
        """Shows custom pronoun entry only when Other is selected."""

        is_custom = self.character_pronouns_combo.currentData() == "other"
        if hasattr(self, "character_form_layout"):
            self.character_form_layout.setRowVisible(
                self.character_custom_pronouns_input,
                is_custom,
            )
        else:
            self.character_custom_pronouns_input.setVisible(is_custom)

    def _character_pronouns_from_controls(self) -> str:
        """Returns the Wizard's canonical player-character pronouns."""

        if self.character_pronouns_combo.currentData() == "other":
            return normalize_character_pronouns(
                self.character_custom_pronouns_input.text()
            )
        return normalize_character_pronouns(
            self.character_pronouns_combo.currentData()
        )

    def _set_character_pronouns(self, pronouns: Any) -> None:
        """Loads standard or custom canonical pronouns into the Wizard."""

        canonical = normalize_character_pronouns(pronouns)
        index = self.character_pronouns_combo.findData(canonical)
        is_custom = index < 0
        if is_custom:
            index = self.character_pronouns_combo.findData("other")
        self.character_pronouns_combo.setCurrentIndex(max(0, index))
        self.character_custom_pronouns_input.setText(canonical if is_custom else "")
        self._sync_character_pronoun_controls()

    def _build_skills_page(self) -> None:
        """Builds the starting skills page."""

        page = _StatsWizardPage(self)
        page.setTitle("Stats and Skills")
        page.setSubTitle("Choose a starting experience profile, then name and describe its skills.")

        self.skill_inputs: list[tuple[int, _StartingSkillCombo, QLineEdit]] = []
        self.skill_tables: dict[int, _AppTableWidget] = {}
        self.skill_table_controls: dict[int, QWidget] = {}
        content = QWidget()
        layout = QVBoxLayout()

        self.skill_preset_combo = _NoWheelComboBox()
        preset_options = (
            ("Professional Adventurer", "professional"),
            ("Experienced Adventurer", "experienced"),
            ("Average Adventurer", "average"),
            ("Beginner Adventurer", "beginner"),
            ("Blank Slate / Hardcore Mode", "blank"),
            ("Custom", "custom"),
        )
        for label, key in preset_options:
            self.skill_preset_combo.addItem(label, key)
        layout.addWidget(QLabel("Starting Skill Profile"))
        layout.addWidget(self.skill_preset_combo)
        self.stats_page = page
        self.rank_baseline_combo = _NoWheelComboBox()
        for key in ("professional", "experienced", "average", "beginner", "blank"):
            self.rank_baseline_combo.addItem(key.title(), key)
        self.rank_baseline_combo.currentIndexChanged.connect(self._reset_point_buy)
        self.rank_baseline_label = QLabel("Custom rank baseline")
        layout.addWidget(self.rank_baseline_label)
        layout.addWidget(self.rank_baseline_combo)
        self.attribute_inputs = {}
        self._last_valid_attributes = {attribute: 8 for attribute in ATTRIBUTES}
        attribute_grid = QGridLayout()
        attribute_grid.setHorizontalSpacing(18)
        attribute_grid.setVerticalSpacing(8)
        self.attribute_previews = {}
        for index, attribute in enumerate(ATTRIBUTES):
            control = _NoWheelSpinBox()
            control.setRange(8, 18)
            control.setValue(8)
            control.setObjectName("attributePointBuySpinBox")
            control.setAlignment(Qt.AlignmentFlag.AlignCenter)
            control.valueChanged.connect(
                lambda value, name=attribute: self._handle_attribute_point_buy_change(
                    name, value
                )
            )
            self.attribute_inputs[attribute] = control
            control.setFixedWidth(80)
            control.setToolTip(f"{attribute} score (8–18)")

            row_widget = QWidget()
            row_layout = QHBoxLayout(row_widget)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(6)
            name = QLabel(attribute)
            name.setMinimumWidth(88)
            refund_preview = QLabel()
            refund_preview.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            refund_preview.setMinimumWidth(76)
            refund_preview.setToolTip("Remaining points after decreasing this attribute by 1")
            increase_preview = QLabel()
            increase_preview.setMinimumWidth(76)
            increase_preview.setToolTip("Remaining points after increasing this attribute by 1")
            self.attribute_previews[attribute] = (refund_preview, increase_preview)
            row_layout.addWidget(name)
            row_layout.addWidget(refund_preview)
            row_layout.addWidget(control)
            row_layout.addWidget(increase_preview)
            row_layout.addStretch(1)
            attribute_grid.addWidget(row_widget, index % 2, index // 2)
        self.point_buy_summary = QLabel()
        self.point_buy_summary.setWordWrap(True)
        layout.addLayout(attribute_grid)
        layout.addWidget(self.point_buy_summary)
        reset = QPushButton("Reset attributes to 8")
        reset.clicked.connect(lambda: self._reset_point_buy(blank=True))
        allocate = QPushButton("Allocate balanced attributes")
        allocate.clicked.connect(lambda: self._reset_point_buy())
        layout.addWidget(_button_row(reset, allocate))

        self.skill_name_error = QLabel()
        self.skill_name_error.setObjectName("duplicateStartingSkillError")
        self.skill_name_error.setWordWrap(True)
        self.skill_name_error.setStyleSheet("color: #e57373;")
        self.skill_name_error.hide()
        layout.addWidget(self.skill_name_error)
        layout.addWidget(_button_row(self._idea_button("skill", "Skill Idea", text="Skill Idea…")))

        for level in range(5, 0, -1):
            group = QGroupBox(f"Level {level}")
            group_layout = QVBoxLayout()

            meaning_label = QLabel(SKILL_LEVEL_DESCRIPTIONS[level])
            meaning_label.setWordWrap(True)
            group_layout.addWidget(meaning_label)
            table = _AppTableWidget(0, 4)
            table.setHorizontalHeaderLabels(["Remove", "Skill", "Description for AI", "Related Stat"])
            table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
            table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
            table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
            table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
            table.verticalHeader().setVisible(False)
            table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
            table.setSizePolicy(
                QSizePolicy.Policy.Expanding,
                QSizePolicy.Policy.Expanding,
            )
            _configure_auto_height_table(table)
            _configure_table_wheel_passthrough(table)
            self.skill_tables[level] = table

            add_button = QPushButton("Add Skill")
            add_button.setObjectName("addStartingSkillButton")
            add_button.clicked.connect(lambda _checked=False, skill_level=level: self._add_starting_skill_row(skill_level))
            controls = QWidget()
            controls_layout = QHBoxLayout()
            controls_layout.setContentsMargins(0, 0, 0, 0)
            controls_layout.addWidget(add_button)
            controls_layout.addWidget(self._clear_table_button(
                table, f"level {level} skills", clear=lambda skill_level=level: self._clear_starting_skill_table(skill_level)))
            controls_layout.addStretch()
            controls.setLayout(controls_layout)
            group_layout.addWidget(controls)
            group_layout.addWidget(table)
            self.skill_table_controls[level] = controls

            group.setLayout(group_layout)
            layout.addWidget(group)

        self.skill_preset_combo.currentIndexChanged.connect(self._apply_starting_skill_preset)
        self._apply_starting_skill_preset()

        layout.addStretch()
        content.setLayout(layout)

        scroll_area = QScrollArea()
        scroll_area.setWidgetResizable(True)
        scroll_area.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll_area.setWidget(content)

        page_layout = QVBoxLayout()
        page_layout.addWidget(scroll_area)
        page.setLayout(page_layout)
        self.addPage(page)

    def _add_starting_skill_row(
        self,
        level: int,
        name: str = "",
        description: str = "",
        attribute: str | None = None,
    ) -> None:
        table = self.skill_tables[level]
        row = table.rowCount()
        table.insertRow(row)
        _set_remove_row_button(
            table,
            row,
            0,
            "skill",
            lambda button, skill_level=level: self._remove_starting_skill_row(
                skill_level,
                button,
            ),
            name_column=1,
        )
        skill_input = _StartingSkillCombo(self.skill_catalog)
        skill_input.attribute_input = _NoWheelComboBox()
        skill_input.attribute_input.addItem("Let the A.I. Decide", "")
        for stat in ATTRIBUTES:
            skill_input.attribute_input.addItem(stat, stat)
        selected_attribute = attribute if attribute is not None else self.skill_attributes.get(name.casefold())
        _set_combo_to_data(skill_input.attribute_input, starting_skill_attribute(selected_attribute))
        skill_input.setText(name)
        description_input = QLineEdit(description)
        description_input.setPlaceholderText("What this skill covers and when it applies")
        skill_input.combo.currentIndexChanged.connect(
            lambda _index, name_widget=skill_input, description_widget=description_input:
                self._sync_starting_skill_description(name_widget, description_widget)
        )
        if not description and skill_input.selected_description() is not None:
            description_input.setText(skill_input.selected_description() or "")
        table.setCellWidget(row, 1, skill_input)
        table.setCellWidget(row, 2, description_input)
        table.setCellWidget(row, 3, skill_input.attribute_input)
        skill_input.selection_changed.connect(self._refresh_starting_skill_choices)
        self._sync_starting_skill_inputs()

    def _sync_starting_skill_description(
        self, skill_input: _StartingSkillCombo, description_input: QLineEdit
    ) -> None:
        description = skill_input.selected_description()
        name = skill_input.text()
        _set_combo_to_data(skill_input.attribute_input, self.skill_attributes.get(name.casefold(), ""))
        if description is not None:
            description_input.setText(description)
        elif skill_input.combo.currentData() == skill_input.CUSTOM_DATA:
            description_input.clear()

    def _remove_starting_skill_row(
        self,
        level: int,
        button: QPushButton,
    ) -> None:
        """Removes one confirmed custom skill row."""

        table = self.skill_tables[level]
        if _remove_table_row_by_button(table, button) >= 0:
            self._sync_starting_skill_inputs()

    def _sync_starting_skill_inputs(self) -> None:
        self.skill_inputs = []
        for level in range(5, 0, -1):
            table = self.skill_tables[level]
            for row in range(table.rowCount()):
                name_input = table.cellWidget(row, 1)
                description_input = table.cellWidget(row, 2)
                if isinstance(name_input, _StartingSkillCombo) and isinstance(description_input, QLineEdit):
                    self.skill_inputs.append((level, name_input, description_input))
        self._refresh_starting_skill_choices()

    @staticmethod
    def _skill_name_key(name: str) -> str:
        return " ".join(name.split()).casefold()

    def _duplicate_starting_skill_names(self) -> list[str]:
        names: dict[str, str] = {}
        duplicates: dict[str, str] = {}
        for _level, skill, _description in getattr(self, "skill_inputs", []):
            name = " ".join(skill.text().split())
            key = self._skill_name_key(name)
            if key and key in names:
                duplicates[key] = names[key]
            elif key:
                names[key] = name
        return list(duplicates.values())

    def _refresh_starting_skill_choices(self) -> None:
        """Validate all typed names and hide unavailable catalog choices."""
        duplicate_names = self._duplicate_starting_skill_names()
        duplicate_keys = {self._skill_name_key(name) for name in duplicate_names}
        for _level, skill_input, _description in self.skill_inputs:
            other_names = {
                self._skill_name_key(other.text())
                for _other_level, other, _other_description in self.skill_inputs
                if other is not skill_input and other.text().strip()
            }
            combo = skill_input.combo
            duplicate = self._skill_name_key(skill_input.text()) in duplicate_keys
            combo.setStyleSheet("QComboBox { border: 1px solid #e57373; }" if duplicate else "")
            combo.setToolTip("This skill name is already used in another row." if duplicate else "")
            view = combo.view()
            model = combo.model()
            for index in range(2, combo.count()):
                data = combo.itemData(index)
                unavailable = isinstance(data, tuple) and self._skill_name_key(str(data[0])) in other_names
                if isinstance(view, QListView):
                    view.setRowHidden(index, unavailable)
                if isinstance(model, QStandardItemModel):
                    item = model.item(index)
                    if item is not None:
                        item.setEnabled(not unavailable)
        if hasattr(self, "skill_name_error"):
            self.skill_name_error.setText("Rename or remove duplicate skills: " + ", ".join(duplicate_names))
            self.skill_name_error.setVisible(bool(duplicate_names))
        if hasattr(self, "stats_page"):
            self.stats_page.completeChanged.emit()

    def _apply_starting_skill_preset(self, _index: int = -1) -> None:
        preset = str(self.skill_preset_combo.currentData() or "professional")
        plan = SKILL_PRESET_LEVEL_PLANS.get(preset, [])
        is_custom = preset == "custom"
        for level, table in self.skill_tables.items():
            table.setRowCount(0)
            table.setColumnHidden(0, not is_custom)
            count = plan.count(level)
            for _unused in range(count):
                self._add_starting_skill_row(level)
            parent_widget = table.parentWidget()
            if parent_widget is not None:
                parent_widget.setVisible(is_custom or count > 0)
            controls = self.skill_table_controls[level]
            controls.setVisible(is_custom or count > 0)
            controls.findChild(QPushButton, "addStartingSkillButton").setVisible(is_custom)
        self._sync_starting_skill_inputs()
        self._reset_point_buy()

    def _point_buy_remaining(self) -> int:
        budget, _ = rank_stats(str(self.skill_preset_combo.currentData()), str(self.rank_baseline_combo.currentData()))
        return budget - point_buy_cost({a: w.value() for a, w in self.attribute_inputs.items()})

    def _reset_point_buy(self, _index=None, *, blank=False) -> None:
        if not hasattr(self, "attribute_inputs"):
            return
        budget, _ = rank_stats(str(self.skill_preset_combo.currentData()), str(self.rank_baseline_combo.currentData()))
        attributes = {a: 8 for a in ATTRIBUTES} if blank else starting_attributes(budget)
        for a, control in self.attribute_inputs.items():
            control.blockSignals(True)
            control.setValue(attributes[a])
            control.blockSignals(False)
        self._last_valid_attributes = dict(attributes)
        self._refresh_point_buy()

    def _handle_attribute_point_buy_change(
        self, attribute: str, _value: int
    ) -> None:
        """Rejects attribute increases that would overspend the point budget."""
        attributes = {name: widget.value() for name, widget in self.attribute_inputs.items()}
        budget, _level = rank_stats(
            str(self.skill_preset_combo.currentData()),
            str(self.rank_baseline_combo.currentData()),
        )
        if point_buy_cost(attributes) > budget:
            control = self.attribute_inputs[attribute]
            control.blockSignals(True)
            control.setValue(self._last_valid_attributes.get(attribute, 8))
            control.blockSignals(False)
            attributes[attribute] = control.value()
        else:
            self._last_valid_attributes = dict(attributes)
        self._refresh_point_buy()

    def _refresh_point_buy(self, _value=None) -> None:
        if not hasattr(self, "point_buy_summary"):
            return
        custom_rank = self.skill_preset_combo.currentData() == "custom"
        self.rank_baseline_label.setVisible(custom_rank)
        self.rank_baseline_combo.setVisible(custom_rank)
        self.rank_baseline_combo.setEnabled(custom_rank)
        attributes = {a: w.value() for a, w in self.attribute_inputs.items()}
        budget, level = rank_stats(str(self.skill_preset_combo.currentData()), str(self.rank_baseline_combo.currentData()))
        remaining = self._point_buy_remaining()
        for attribute, value in attributes.items():
            refund_preview, increase_preview = self.attribute_previews[attribute]
            current_cost = POINT_COSTS[value]
            refund = current_cost - POINT_COSTS[value - 1] if value > 8 else 0
            increase_cost = POINT_COSTS[value + 1] - current_cost if value < 18 else 0
            refund_preview.setText(f"−1: {remaining + refund} left" if value > 8 else "−1: —")
            increase_preview.setText(
                f"+1: {remaining - increase_cost} left"
                if value < 18 and increase_cost <= remaining
                else "+1: —"
            )
        self.point_buy_summary.setText(f"Budget {budget} · Remaining {remaining} · Starting Player Level {level}\n"
            + " | ".join(f"{a} {attribute_modifier(v):+d}" for a, v in attributes.items())
            + f"\nHealth {2 * attributes['Constitution']} · Base capacity {5 * attributes['Strength']} lb")
        self.point_buy_summary.setStyleSheet("color: #ef4444;" if remaining < 0 else "")
        self.character_capacity_input.setValue(5 * attributes["Strength"])
        self.stats_page.completeChanged.emit()

    def _build_magic_page(self) -> None:
        """Builds world magic and optional starting player-spell controls."""

        page = QWizardPage()
        page.setTitle("Magic")
        page.setSubTitle(
            "Choose whether magic exists and how player spellcasting works at the start."
        )

        self.no_world_magic_checkbox = QCheckBox("This world does not contain magic.")
        self.magic_enabled_checkbox = QCheckBox(
            "The player character can cast spells at the start"
        )
        self.magic_casting_mode_combo = QComboBox()
        for mode in MAGIC_CASTING_MODES:
            self.magic_casting_mode_combo.addItem(MAGIC_CASTING_MODE_LABELS[mode], mode)
        # Retained as a compatibility seam for older integrations; new setup uses
        # the structured tradition table below.
        self.magic_tradition_input = QLineEdit()
        self.magic_tradition_input.setVisible(False)
        self.magic_traditions_table = _AppTableWidget(0, 3)
        self.magic_traditions_table.setHorizontalHeaderLabels(
            ["Tradition", "Description", "Remove"]
        )
        _configure_inline_table(
            self.magic_traditions_table,
            (240, 520, 90),
            minimum_height=110,
        )
        _configure_responsive_table(
            self.magic_traditions_table,
            stretch_columns={0, 1},
            compact_columns={2},
        )
        self.magic_add_tradition_button = QPushButton("Add Tradition")
        self.magic_add_tradition_button.clicked.connect(
            lambda: self._append_magic_tradition_row({})
        )
        self.magic_mana_maximum_input = _NoWheelSpinBox()
        self.magic_mana_maximum_input.setRange(1, 9999)
        self.magic_mana_maximum_input.setValue(10)

        self.magic_tier_slot_inputs: dict[int, QSpinBox] = {}
        tier_form = QFormLayout()
        for tier in range(1, 10):
            slot_input = _NoWheelSpinBox()
            slot_input.setRange(0, 99)
            slot_input.setValue(2 if tier == 1 else 0)
            self.magic_tier_slot_inputs[tier] = slot_input
            tier_form.addRow(f"Tier {tier} slots:", slot_input)
        self.magic_tier_slots_group = QGroupBox("Starting Tiered Slots")
        self.magic_tier_slots_group.setLayout(tier_form)

        mana_form = QFormLayout()
        mana_form.addRow("Maximum Mana:", self.magic_mana_maximum_input)
        self.magic_mana_group = QGroupBox("Starting Mana")
        self.magic_mana_group.setLayout(mana_form)

        self.starting_spell_requests_table = _AppTableWidget(0, 2)
        self.starting_spell_requests_table.setHorizontalHeaderLabels(
            ["Spell Description", "Remove"]
        )
        self.starting_spell_requests_table.verticalHeader().setVisible(False)
        self.starting_spell_requests_table.verticalHeader().setDefaultSectionSize(40)
        self.starting_spell_requests_table.setSelectionMode(
            QTableWidget.SelectionMode.NoSelection
        )
        _configure_responsive_table(
            self.starting_spell_requests_table,
            stretch_columns={0},
            compact_columns={1},
        )
        self.magic_add_spell_request_button = QPushButton("Add Starting Spell")
        self.magic_add_spell_request_button.clicked.connect(
            lambda: self._append_starting_spell_request_row({})
        )

        self.starting_spells_table = _AppTableWidget(0, 7)
        self.starting_spells_table.setHorizontalHeaderLabels(
            ["Name", "Tier", "School", "Mana Cost", "Prepared", "Description", "Remove"]
        )
        self.starting_spells_table.verticalHeader().setVisible(False)
        self.starting_spells_table.verticalHeader().setDefaultSectionSize(40)
        self.starting_spells_table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        _configure_responsive_table(
            self.starting_spells_table,
            stretch_columns={0, 2, 5},
            compact_columns={1, 3, 4, 6},
        )
        self.magic_add_spell_button = QPushButton("Add Starting Spell")
        self.magic_add_spell_button.clicked.connect(
            lambda: self._append_starting_spell_row({})
        )

        self.starting_spells_basic_button = QPushButton("Basic")
        self.starting_spells_advanced_button = QPushButton("Advanced")
        self.starting_spells_mode_buttons = QButtonGroup(self)
        self.starting_spells_mode_buttons.setExclusive(True)
        self.starting_spells_mode_buttons.addButton(
            self.starting_spells_basic_button,
            0,
        )
        self.starting_spells_mode_buttons.addButton(
            self.starting_spells_advanced_button,
            1,
        )
        for mode_button in (
            self.starting_spells_basic_button,
            self.starting_spells_advanced_button,
        ):
            mode_button.setObjectName("starterInventoryModeButton")
            mode_button.setCheckable(True)
        self.starting_spells_basic_button.setChecked(True)

        form = QFormLayout()
        _configure_responsive_form(form)
        form.addRow("Casting Model:", self.magic_casting_mode_combo)
        traditions_widget = QWidget()
        traditions_layout = QVBoxLayout(traditions_widget)
        traditions_layout.setContentsMargins(0, 0, 0, 0)
        traditions_layout.addWidget(self.magic_traditions_table)
        traditions_layout.addWidget(_button_row(self.magic_add_tradition_button, self._clear_table_button(
            self.magic_traditions_table, "magic traditions", after_clear=self.magic_tradition_input.clear)))
        form.addRow("Magic Traditions:", traditions_widget)

        basic_spells_layout = QVBoxLayout()
        basic_spells_explanation = QLabel(
            "Describe each spell plainly. Gemini will create its name, tier, school, "
            "cost, and complete gameplay details during game creation."
        )
        basic_spells_explanation.setWordWrap(True)
        basic_spells_layout.addWidget(basic_spells_explanation)
        basic_spells_layout.addWidget(
            _button_row(self.magic_add_spell_request_button, self._clear_table_button(
                self.starting_spell_requests_table, "starting spell ideas"))
        )
        basic_spells_layout.addWidget(self.starting_spell_requests_table)
        basic_spells_widget = QWidget()
        basic_spells_widget.setLayout(basic_spells_layout)

        advanced_spells_layout = QVBoxLayout()
        advanced_spells_layout.addWidget(_button_row(self.magic_add_spell_button, self._clear_table_button(
            self.starting_spells_table, "starting spells")))
        advanced_spells_layout.addWidget(self.starting_spells_table)
        advanced_spells_widget = QWidget()
        advanced_spells_widget.setLayout(advanced_spells_layout)

        self.starting_spells_mode_stack = QStackedWidget()
        self.starting_spells_mode_stack.addWidget(basic_spells_widget)
        self.starting_spells_mode_stack.addWidget(advanced_spells_widget)
        self.starting_spells_mode_buttons.idClicked.connect(
            self.starting_spells_mode_stack.setCurrentIndex
        )

        spells_layout = QVBoxLayout()
        spells_mode_explanation = QLabel(
            "Basic lets Gemini develop plain-language spell ideas; Advanced lets "
            "you enter exact spell values."
        )
        spells_mode_explanation.setWordWrap(True)
        spells_layout.addWidget(spells_mode_explanation)
        spells_layout.addWidget(
            _button_row(
                self.starting_spells_basic_button,
                self.starting_spells_advanced_button,
            )
        )
        spells_layout.addWidget(self.starting_spells_mode_stack)
        self.starting_spells_group = QGroupBox("Starting Spells")
        self.starting_spells_group.setLayout(spells_layout)

        player_casting_controls_layout = QVBoxLayout()
        player_casting_controls_layout.setContentsMargins(0, 0, 0, 0)
        player_casting_controls_layout.addWidget(self.magic_mana_group)
        player_casting_controls_layout.addWidget(self.magic_tier_slots_group)
        player_casting_controls_layout.addWidget(self.starting_spells_group)
        self.magic_player_casting_controls_container = QWidget()
        self.magic_player_casting_controls_container.setLayout(
            player_casting_controls_layout
        )

        explanation = QLabel(
            "Narrative casting tracks known spells without a consumable resource. "
            "Mana spends each spell's Mana Cost. Tiered casting spends one slot at "
            "the selected tier; Tier 0 spells are at-will."
        )
        explanation.setWordWrap(True)
        player_options_layout = QVBoxLayout()
        player_options_layout.setContentsMargins(0, 0, 0, 0)
        player_options_layout.addWidget(explanation)
        player_options_layout.addLayout(form)
        player_options_layout.addWidget(self.magic_player_casting_controls_container)
        player_options_layout.addStretch()
        self.magic_player_options_container = QWidget()
        self.magic_player_options_container.setLayout(player_options_layout)

        scroll_area = QScrollArea()
        scroll_area.setWidgetResizable(True)
        scroll_area.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll_area.setWidget(self.magic_player_options_container)
        self.magic_player_options_scroll = scroll_area
        layout = QVBoxLayout()
        player_magic_explanation = QLabel(
            "Leave player casting unchecked when magic exists in the world but "
            "the player character cannot use it at the start."
        )
        player_magic_explanation.setWordWrap(True)
        options_layout = QVBoxLayout()
        options_layout.setContentsMargins(0, 0, 0, 0)
        options_layout.addWidget(player_magic_explanation)
        options_layout.addWidget(self.magic_enabled_checkbox)
        options_layout.addWidget(scroll_area)
        self.magic_options_container = QWidget()
        self.magic_options_container.setLayout(options_layout)

        layout.addWidget(self.no_world_magic_checkbox)
        layout.addWidget(self.magic_options_container)
        page.setLayout(layout)

        self.no_world_magic_checkbox.toggled.connect(self._sync_magic_controls)
        self.magic_enabled_checkbox.toggled.connect(self._sync_magic_controls)
        self.magic_casting_mode_combo.currentIndexChanged.connect(self._sync_magic_controls)
        self._sync_magic_controls()
        self.addPage(page)

    def _build_ai_settings_page(self) -> None:
        """Builds the dedicated new-game A.I. configuration page."""

        page = QWizardPage()
        page.setTitle("A.I. Settings")
        page.setSubTitle(
            "Choose the text and image models used by this adventure, then tune "
            "narration and content preferences."
        )

        description_style = "font-size: 11px;"
        self.text_model_combo = _NoWheelComboBox(page)
        AISettingsDialog._add_mode_options(self.text_model_combo, TEXT_MODEL_OPTIONS)
        _set_combo_to_data(self.text_model_combo, self._new_game_ai_settings["text_model"])
        self.text_model_description = QLabel()
        self.text_model_description.setWordWrap(True)
        self.text_model_description.setStyleSheet(description_style)
        self.text_model_ratings = self._model_rating_bars()

        self.smarter_ai_checkbox = QCheckBox(
            'Do you want the A.I. to be "Smarter"?'
        )
        self.smarter_ai_checkbox.setChecked(False)
        self.smarter_ai_checkbox.setToolTip(
            "May cause longer delays between messages and slower overall gameplay, "
            "but response quality should increase."
        )
        smarter_note = QLabel(
            "May cause longer delays between messages and slower overall gameplay, "
            "but response quality should increase."
        )
        smarter_note.setWordWrap(True)
        smarter_note.setStyleSheet(description_style)

        self.generated_images_enabled_checkbox = QCheckBox(
            "Allow Gemini to generate images (local image uploads remain available)"
        )
        self.generated_images_enabled_checkbox.setChecked(True)
        self.generated_images_enabled_checkbox.setToolTip(
            "When disabled, all Generate Image buttons are hidden. You can still "
            "choose and upload your own image files."
        )
        self.image_model_combo = _NoWheelComboBox(page)
        AISettingsDialog._add_mode_options(self.image_model_combo, IMAGE_MODEL_OPTIONS)
        _set_combo_to_data(
            self.image_model_combo,
            self._new_game_image_settings["model"],
        )
        self.image_model_description = QLabel()
        self.image_model_description.setWordWrap(True)
        self.image_model_description.setStyleSheet(description_style)
        self.image_model_ratings = self._model_rating_bars()

        self.image_style_combo = _NoWheelComboBox(page)
        AISettingsDialog._add_mode_options(self.image_style_combo, IMAGE_STYLE_OPTIONS)
        _set_combo_to_data(
            self.image_style_combo,
            self._new_game_image_settings["style"],
        )
        self.image_style_description = QLabel()
        self.image_style_description.setWordWrap(True)
        self.image_style_description.setStyleSheet(description_style)

        catalog_note = QLabel(
            "Only Google Gemini API models marked Stable (GA) and supporting the "
            "required output type are listed. Catalog reviewed "
            f"{MODEL_CATALOG_REVIEWED_DATE}."
        )
        catalog_note.setWordWrap(True)
        catalog_note.setStyleSheet(description_style)
        rating_note = QLabel(
            "Prices are standard paid API rates in USD. Ratings are comparative estimates. "
            "Lower cost and higher intelligence, quality, and speed are better."
        )
        rating_note.setWordWrap(True)
        rating_note.setStyleSheet(description_style)

        model_group = QGroupBox("Models")
        model_layout = QVBoxLayout(model_group)
        model_layout.addWidget(catalog_note)
        model_layout.addWidget(rating_note)
        model_layout.addWidget(
            self._new_game_ai_choice_field(
                "Text Model",
                self.text_model_combo,
                self.text_model_description,
                self.text_model_ratings,
            )
        )
        model_layout.addWidget(self.smarter_ai_checkbox)
        model_layout.addWidget(smarter_note)
        model_layout.addWidget(self.generated_images_enabled_checkbox)
        self.image_model_field = self._new_game_ai_choice_field(
            "Image Model",
            self.image_model_combo,
            self.image_model_description,
            self.image_model_ratings,
        )
        model_layout.addWidget(self.image_model_field)
        self.image_style_field = self._new_game_ai_choice_field(
            "Image Style (applies to every generated image)",
            self.image_style_combo,
            self.image_style_description,
        )
        model_layout.addWidget(self.image_style_field)

        modes = normalize_ai_mode_preferences(self._new_game_ai_settings)
        self.model_tone_combo = _NoWheelComboBox(page)
        AISettingsDialog._add_mode_options(self.model_tone_combo, MODEL_TONE_OPTIONS)
        _set_combo_to_data(self.model_tone_combo, modes["model_tone"])
        self.model_tone_description = QLabel()
        self.model_tone_description.setWordWrap(True)
        self.model_tone_description.setStyleSheet(description_style)

        self.response_length_combo = _NoWheelComboBox(page)
        AISettingsDialog._add_mode_options(
            self.response_length_combo,
            RESPONSE_LENGTH_OPTIONS,
        )
        _set_combo_to_data(self.response_length_combo, modes["response_length"])
        self.response_length_description = QLabel()
        self.response_length_description.setWordWrap(True)
        self.response_length_description.setStyleSheet(description_style)

        self.model_content_combo = ContentCategoryComboBox(
            list(modes["allowed_content_categories"]),
            page,
        )
        self.model_content_description = QLabel()
        self.model_content_description.setWordWrap(True)
        self.model_content_description.setStyleSheet(description_style)

        behavior_group = QGroupBox("Response Preferences")
        behavior_layout = QVBoxLayout(behavior_group)
        behavior_layout.addWidget(
            self._new_game_ai_choice_field(
                "Model Tone",
                self.model_tone_combo,
                self.model_tone_description,
            )
        )
        behavior_layout.addWidget(
            self._new_game_ai_choice_field(
                "Response Length",
                self.response_length_combo,
                self.response_length_description,
            )
        )
        behavior_layout.addWidget(
            self._new_game_ai_choice_field(
                "Model Content (select every category that may appear)",
                self.model_content_combo,
                self.model_content_description,
            )
        )

        self.narration_tense_combo = _NoWheelComboBox(page)
        _add_combo_options(self.narration_tense_combo, NARRATION_TENSE_OPTIONS)
        _set_combo_to_data(self.narration_tense_combo, DEFAULT_NARRATION_TENSE)
        self.narration_tense_description = QLabel(
            "Controls the grammatical tense used for player-facing narration."
        )
        self.narration_tense_description.setWordWrap(True)
        self.narration_tense_description.setStyleSheet(description_style)

        self.narration_style_combo = _NoWheelComboBox(page)
        _add_combo_options(self.narration_style_combo, NARRATION_STYLE_OPTIONS)
        _set_combo_to_data(self.narration_style_combo, DEFAULT_NARRATION_STYLE)
        self.narration_style_description = QLabel(
            "Controls narrative person and camera while preserving hidden information."
        )
        self.narration_style_description.setWordWrap(True)
        self.narration_style_description.setStyleSheet(description_style)

        self.additional_ai_context_input = QTextEdit(page)
        self.additional_ai_context_input.setPlaceholderText(
            "Optional AI-facing guidance, style preferences, boundaries, or reminders..."
        )
        self.additional_ai_context_input.setMaximumHeight(120)
        additional_description = QLabel(
            "Persistent free-form guidance sent to the A.I. with every story turn."
        )
        additional_description.setWordWrap(True)
        additional_description.setStyleSheet(description_style)

        narration_group = QGroupBox("Narration")
        narration_layout = QVBoxLayout(narration_group)
        narration_layout.addWidget(
            self._new_game_ai_choice_field(
                "Narration Tense",
                self.narration_tense_combo,
                self.narration_tense_description,
            )
        )
        narration_layout.addWidget(
            self._new_game_ai_choice_field(
                "Narration Style",
                self.narration_style_combo,
                self.narration_style_description,
            )
        )
        narration_layout.addWidget(QLabel("Additional A.I. Context"))
        narration_layout.addWidget(self.additional_ai_context_input)
        narration_layout.addWidget(additional_description)

        content = QWidget(page)
        content_layout = QVBoxLayout(content)
        content_layout.addWidget(model_group)
        content_layout.addWidget(behavior_group)
        content_layout.addWidget(narration_group)
        content_layout.addStretch()
        scroll_area = QScrollArea(page)
        scroll_area.setWidgetResizable(True)
        scroll_area.setWidget(content)
        page_layout = QVBoxLayout(page)
        page_layout.addWidget(scroll_area)

        for combo in (
            self.text_model_combo,
            self.image_model_combo,
            self.image_style_combo,
            self.model_tone_combo,
            self.response_length_combo,
        ):
            combo.currentIndexChanged.connect(
                lambda _index: self._refresh_new_game_ai_descriptions()
            )
        self.model_content_combo.selection_changed.connect(
            self._refresh_new_game_ai_descriptions
        )
        self.generated_images_enabled_checkbox.toggled.connect(
            lambda _checked: self._refresh_new_game_ai_descriptions()
        )
        self._refresh_new_game_ai_descriptions()
        self.addPage(page)

    def _append_starting_spell_request_row(self, request: dict[str, Any]) -> None:
        """Adds one Basic-mode plain-language spell request."""

        row = self.starting_spell_requests_table.rowCount()
        self.starting_spell_requests_table.insertRow(row)
        self.starting_spell_requests_table.setRowHeight(row, 40)
        request_input = QLineEdit(str(request.get("spell_request", "")))
        request_input.setPlaceholderText(
            "For example: a protective ward that briefly turns aside an attack"
        )
        self.starting_spell_requests_table.setCellWidget(row, 0, request_input)
        _set_remove_row_button(
            self.starting_spell_requests_table,
            row,
            1,
            "spell request",
            self._remove_starting_spell_request_row,
        )

    def _remove_starting_spell_request_row(self, button: QPushButton) -> None:
        """Removes one Basic-mode spell request."""

        _remove_table_row_by_button(self.starting_spell_requests_table, button)

    def _append_starting_spell_row(self, spell: dict[str, Any]) -> None:
        """Adds one editable starting-spell row to the Wizard."""

        row = self.starting_spells_table.rowCount()
        self.starting_spells_table.insertRow(row)
        self.starting_spells_table.setRowHeight(row, 40)
        name_input = QLineEdit(str(spell.get("name", "")))
        name_input.setPlaceholderText("Spell name")
        tier_input = QSpinBox()
        tier_input.setRange(0, 9)
        tier_input.setValue(_safe_int(spell.get("tier", 0), 0))
        school_input = QLineEdit(str(spell.get("school", "")))
        school_input.setPlaceholderText("School or tradition")
        cost_input = QSpinBox()
        cost_input.setRange(0, 9999)
        cost_input.setValue(_safe_int(spell.get("mana_cost", 0), 0))
        prepared_input = QCheckBox()
        prepared_input.setChecked(bool(spell.get("prepared", True)))
        description_input = QLineEdit(str(spell.get("description", "")))
        description_input.setPlaceholderText("Practical gameplay effect")
        for column, widget in enumerate(
            (name_input, tier_input, school_input, cost_input, prepared_input, description_input)
        ):
            self.starting_spells_table.setCellWidget(row, column, widget)
        _set_remove_row_button(
            self.starting_spells_table,
            row,
            6,
            "spell",
            self._remove_starting_spell_row,
        )

    def _remove_starting_spell_row(self, button: QPushButton) -> None:
        """Removes one confirmed spell from the starting-spell table."""

        _remove_table_row_by_button(self.starting_spells_table, button)

    def _append_magic_tradition_row(self, tradition: dict[str, Any]) -> None:
        row = self.magic_traditions_table.rowCount()
        self.magic_traditions_table.insertRow(row)
        self.magic_traditions_table.setRowHeight(row, 38)
        name_input = _CatalogComboBox(
            self.choice_catalogs.get("traditions", []),
            str(tradition.get("name", "")),
            placeholder="Choose a tradition or select Custom",
        )
        description_input = QLineEdit(str(tradition.get("description", "")))
        description_input.setPlaceholderText("Describe this tradition for the AI")
        name_input.currentIndexChanged.connect(
            lambda _index, source=name_input, target=description_input:
                self._apply_catalog_description(source, target, "traditions")
        )
        if not description_input.text().strip():
            self._apply_catalog_description(name_input, description_input, "traditions")
        self.magic_traditions_table.setCellWidget(row, 0, name_input)
        self.magic_traditions_table.setCellWidget(row, 1, description_input)
        _set_remove_row_button(
            self.magic_traditions_table,
            row,
            2,
            "tradition",
            self._remove_magic_tradition_row,
        )

    def _remove_magic_tradition_row(self, button: QPushButton) -> None:
        _remove_table_row_by_button(self.magic_traditions_table, button)
        self.magic_tradition_input.clear()

    def _magic_setup_from_controls(self) -> dict[str, Any]:
        """Serializes the Wizard's authoritative magic configuration."""

        world_contains_magic = not self.no_world_magic_checkbox.isChecked()
        player_magic_enabled = (
            world_contains_magic and self.magic_enabled_checkbox.isChecked()
        )
        starting_spells_mode = self._starting_spells_mode()
        starting_spell_requests: list[dict[str, Any]] = []
        starting_spells: list[dict[str, Any]] = []
        traditions: list[dict[str, str]] = []
        for row in range(self.magic_traditions_table.rowCount()):
            name_widget = self.magic_traditions_table.cellWidget(row, 0)
            description_widget = self.magic_traditions_table.cellWidget(row, 1)
            if not isinstance(name_widget, _CatalogComboBox):
                continue
            name = name_widget.text()
            if name:
                traditions.append(
                    {
                        "name": name,
                        "description": (
                            description_widget.text().strip()
                            if isinstance(description_widget, QLineEdit)
                            else ""
                        ),
                    }
                )
        if player_magic_enabled and starting_spells_mode == "basic":
            for row in range(self.starting_spell_requests_table.rowCount()):
                request_input = self.starting_spell_requests_table.cellWidget(row, 0)
                if not isinstance(request_input, QLineEdit):
                    continue
                request = request_input.text().strip()
                if request:
                    starting_spell_requests.append(
                        {
                            "spell_request": request,
                            "requires_ai_invention": True,
                        }
                    )
        elif player_magic_enabled:
            for row in range(self.starting_spells_table.rowCount()):
                name_input = self.starting_spells_table.cellWidget(row, 0)
                tier_input = self.starting_spells_table.cellWidget(row, 1)
                school_input = self.starting_spells_table.cellWidget(row, 2)
                cost_input = self.starting_spells_table.cellWidget(row, 3)
                prepared_input = self.starting_spells_table.cellWidget(row, 4)
                description_input = self.starting_spells_table.cellWidget(row, 5)
                if not isinstance(name_input, QLineEdit):
                    continue
                name = name_input.text().strip()
                if not name:
                    continue
                starting_spells.append(
                    {
                        "name": name,
                        "tier": (
                            tier_input.value()
                            if isinstance(tier_input, QSpinBox)
                            else 0
                        ),
                        "school": (
                            school_input.text()
                            if isinstance(school_input, QLineEdit)
                            else ""
                        ),
                        "mana_cost": (
                            cost_input.value()
                            if isinstance(cost_input, QSpinBox)
                            else 0
                        ),
                        "prepared": (
                            prepared_input.isChecked()
                            if isinstance(prepared_input, QCheckBox)
                            else True
                        ),
                        "description": (
                            description_input.text()
                            if isinstance(description_input, QLineEdit)
                            else ""
                        ),
                    }
                )
        return {
            "world_contains_magic": world_contains_magic,
            "player_magic_enabled": player_magic_enabled,
            "enabled": player_magic_enabled,
            "casting_mode": str(
                self.magic_casting_mode_combo.currentData() or "narrative"
            ),
            "tradition": (
                "; ".join(
                    f"{item['name']}: {item['description']}"
                    if item["description"]
                    else item["name"]
                    for item in traditions
                )
                or self.magic_tradition_input.text().strip()
            ),
            "traditions": traditions,
            "mana_maximum": self.magic_mana_maximum_input.value(),
            "tier_slots": {
                tier: slot_input.value()
                for tier, slot_input in self.magic_tier_slot_inputs.items()
            },
            "starting_spells_mode": starting_spells_mode,
            "starting_spell_requests": starting_spell_requests,
            "starting_spells": starting_spells,
        }

    def _starting_spells_mode(self) -> str:
        """Returns the selected Basic/Advanced starting-spell mode."""

        return (
            "advanced"
            if self.starting_spells_advanced_button.isChecked()
            else "basic"
        )

    def _set_starting_spells_mode(self, mode: str) -> None:
        """Selects the starting-spell editing depth and matching editor."""

        is_advanced = str(mode).casefold() == "advanced"
        self.starting_spells_advanced_button.setChecked(is_advanced)
        self.starting_spells_basic_button.setChecked(not is_advanced)
        self.starting_spells_mode_stack.setCurrentIndex(1 if is_advanced else 0)

    def _load_magic_setup(self, magic: dict[str, Any]) -> None:
        """Loads normalized magic setup into Wizard controls."""

        self.no_world_magic_checkbox.setChecked(
            not bool(magic.get("world_contains_magic", True))
        )
        self.magic_enabled_checkbox.setChecked(
            bool(magic.get("player_magic_enabled", magic.get("enabled", False)))
        )
        _set_combo_to_data(
            self.magic_casting_mode_combo,
            str(magic.get("casting_mode", "narrative")),
        )
        self.magic_tradition_input.setText(str(magic.get("tradition", "")))
        self.magic_traditions_table.setRowCount(0)
        traditions = magic.get("traditions", [])
        if isinstance(traditions, list) and traditions:
            for tradition in traditions:
                if isinstance(tradition, dict):
                    self._append_magic_tradition_row(tradition)
        elif str(magic.get("tradition", "")).strip():
            for name in _split_list(str(magic.get("tradition", ""))):
                self._append_magic_tradition_row({"name": name, "description": ""})
        self.magic_mana_maximum_input.setValue(
            max(1, _safe_int(magic.get("mana_maximum", 10), 10))
        )
        slots = magic.get("tier_slots", {})
        if not isinstance(slots, dict):
            slots = {}
        for tier, slot_input in self.magic_tier_slot_inputs.items():
            slot_input.setValue(_safe_int(slots.get(tier, slots.get(str(tier), 0)), 0))
        self.starting_spell_requests_table.setRowCount(0)
        self.starting_spells_table.setRowCount(0)
        self._set_starting_spells_mode(
            str(magic.get("starting_spells_mode", "basic"))
        )
        for request in magic.get("starting_spell_requests", []):
            if isinstance(request, dict):
                self._append_starting_spell_request_row(request)
        for spell in magic.get("starting_spells", []):
            if isinstance(spell, dict):
                self._append_starting_spell_row(spell)
        self._sync_magic_controls()

    def _sync_magic_controls(self, _value: Any = None) -> None:
        """Shows only controls relevant to the selected casting model."""

        world_contains_magic = not self.no_world_magic_checkbox.isChecked()
        player_magic_enabled = self.magic_enabled_checkbox.isChecked()
        mode = str(self.magic_casting_mode_combo.currentData() or "narrative")
        self.magic_options_container.setVisible(world_contains_magic)
        self.magic_player_options_scroll.setVisible(world_contains_magic)
        self.magic_player_options_container.setVisible(world_contains_magic)
        show_player_casting_controls = world_contains_magic and player_magic_enabled
        self.magic_player_casting_controls_container.setVisible(
            show_player_casting_controls
        )
        self.magic_mana_group.setVisible(
            show_player_casting_controls and mode == "mana"
        )
        self.magic_tier_slots_group.setVisible(
            show_player_casting_controls and mode == "tiered"
        )
        self.starting_spells_group.setVisible(show_player_casting_controls)

    def _build_fighting_page(self) -> None:
        page = QWizardPage()
        page.setTitle("Fighting frequency")
        page.setSubTitle("Fights are narrated; the application resolves uncertain d20 tests and tracks consequences.")
        self.fighting_focus_combo = QComboBox()
        for focus in FIGHTING_FOCUS_LEVELS:
            self.fighting_focus_combo.addItem(FIGHTING_FOCUS_LABELS[focus], focus)
        _set_combo_to_data(self.fighting_focus_combo, "balanced")
        form = QFormLayout(page)
        form.addRow("Fighting frequency:", self.fighting_focus_combo)
        self._survival_choice_explicit = False
        self.survival_tracking_combo = QComboBox()
        self.survival_tracking_combo.addItem("No", False)
        self.survival_tracking_combo.addItem("Yes", True)
        self.survival_tracking_combo.setToolTip(
            "Track Hunger, Thirst, and Energy from 0 to 100%. Higher is better. "
            "Defaults to Yes for the Survival genre; your explicit choice is preserved."
        )
        self.survival_tracking_combo.currentIndexChanged.connect(self._mark_survival_choice)
        self.survival_tracking_combo.activated.connect(self._mark_survival_choice)
        self.genre_input.selection_changed.connect(self._sync_survival_genre_default)
        form.addRow("Should the game track hunger/thirst/energy? (Yes/No)", self.survival_tracking_combo)
        self._sync_survival_genre_default()
        self.addPage(page)

    def _mark_survival_choice(self, _index: int) -> None:
        self._survival_choice_explicit = True

    def _sync_survival_genre_default(self) -> None:
        if self._survival_choice_explicit:
            return
        enabled = "survival" in {genre.strip().casefold() for genre in self.genre_input.text().split(",")}
        self.survival_tracking_combo.blockSignals(True)
        _set_combo_to_data(self.survival_tracking_combo, enabled)
        self.survival_tracking_combo.blockSignals(False)

    def _fighting_setup_from_controls(self) -> dict[str, str]:
        return {"focus": str(self.fighting_focus_combo.currentData() or "balanced")}

    def _load_fighting_setup(self, preferences: dict[str, Any]) -> None:
        _set_combo_to_data(self.fighting_focus_combo, preferences.get("focus", "balanced"))




    def _build_inventory_currency_page(self) -> None:
        """Builds the starter inventory and currency page."""

        page = QWizardPage()
        page.setTitle("Inventory and Currency")
        page.setSubTitle(
            "Add requested starter items, define the world's money, and choose "
            "the Player's starting wealth."
        )

        self.starter_items_table = _AppTableWidget(0, 9)
        self.starter_items_table.setHorizontalHeaderLabels(
            ["Name", "Amount", "Category", "Description", "Value", "Storage", "Moveable", "Storable", "Remove"]
        )
        self.starter_items_table.setMinimumHeight(170)
        self.starter_items_table.verticalHeader().setVisible(False)
        self.starter_items_table.verticalHeader().setDefaultSectionSize(36)
        self.starter_items_table.horizontalHeader().setStretchLastSection(False)
        self.starter_items_table.setAlternatingRowColors(True)
        self.starter_items_table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.starter_items_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        _set_table_column_widths(self.starter_items_table, STARTER_ITEM_COLUMN_WIDTHS)
        _configure_responsive_table(
            self.starter_items_table,
            stretch_columns={0, 2, 3, 5},
            compact_columns={1, 4, 6, 7, 8},
        )

        add_item_button = QPushButton("Add Item")
        add_item_button.clicked.connect(lambda: self._append_starter_item_row({}))

        self.starter_item_suggestions_table = _build_starter_suggestion_table("Item")
        self.starter_item_suggestion_combo = _NoWheelComboBox()
        self.starter_item_suggestion_combo.setMinimumWidth(260)
        self.starter_item_suggestion_combo.setToolTip(
            "Suggestions update to match the selected game genres."
        )
        self._refresh_starter_item_suggestions()
        self.genre_input.selection_changed.connect(self._refresh_starter_item_suggestions)
        self.no_world_magic_checkbox.toggled.connect(
            self._refresh_starter_item_suggestions
        )
        add_suggested_item_button = QPushButton("Add")
        add_suggested_item_button.setToolTip("Add the selected genre suggestion")
        add_suggested_item_button.clicked.connect(self._add_selected_starter_item_suggestion)
        add_item_suggestion_button = QPushButton("Add Custom Item Idea")
        add_item_suggestion_button.clicked.connect(
            lambda: _append_starter_suggestion_table_row(
                self.starter_item_suggestions_table, "Item"
            )
        )

        self.currency_table = _AppTableWidget(0, 4)
        self.currency_table.setHorizontalHeaderLabels(["Name", "Plural Name", "Base Value", "Remove"])
        self.currency_table.setMinimumHeight(180)
        self.currency_table.verticalHeader().setVisible(False)
        self.currency_table.verticalHeader().setDefaultSectionSize(36)
        self.currency_table.horizontalHeader().setStretchLastSection(False)
        self.currency_table.setAlternatingRowColors(True)
        self.currency_table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.currency_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        _set_table_column_widths(self.currency_table, CURRENCY_COLUMN_WIDTHS)
        _configure_responsive_table(
            self.currency_table,
            stretch_columns={0, 1},
            compact_columns={2, 3},
        )

        add_currency_button = QPushButton("Add Currency")
        add_currency_button.clicked.connect(lambda: self._append_currency_row({}))

        self.starting_wealth_basic_button = QPushButton("Basic")
        self.starting_wealth_advanced_button = QPushButton("Advanced")
        self.starting_wealth_mode_buttons = QButtonGroup(self)
        self.starting_wealth_mode_buttons.setExclusive(True)
        self.starting_wealth_mode_buttons.addButton(
            self.starting_wealth_basic_button, 0
        )
        self.starting_wealth_mode_buttons.addButton(
            self.starting_wealth_advanced_button, 1
        )
        for mode_button in (
            self.starting_wealth_basic_button,
            self.starting_wealth_advanced_button,
        ):
            mode_button.setObjectName("startingWealthModeButton")
            mode_button.setCheckable(True)
        self.starting_wealth_basic_button.setChecked(True)

        self.starting_wealth_guidance_input = QPlainTextEdit()
        self.starting_wealth_guidance_input.setPlaceholderText(
            DEFAULT_STARTING_WEALTH_GUIDANCE
        )
        self.starting_wealth_guidance_input.setPlainText(
            DEFAULT_STARTING_WEALTH_GUIDANCE
        )
        self.starting_wealth_guidance_input.setMinimumHeight(85)

        basic_wealth_layout = QFormLayout()
        _configure_responsive_form(basic_wealth_layout)
        basic_wealth_layout.addRow(
            "Starting Wealth Guidance:",
            self.starting_wealth_guidance_input,
        )
        basic_wealth_widget = QWidget()
        basic_wealth_widget.setLayout(basic_wealth_layout)

        self.starting_wealth_amounts_table = _AppTableWidget(0, 3)
        self.starting_wealth_amounts_table.setHorizontalHeaderLabels(
            ["Currency", "Amount", "Remove"]
        )
        _configure_inline_table(
            self.starting_wealth_amounts_table,
            STARTING_WEALTH_COLUMN_WIDTHS,
            minimum_height=140,
        )
        _configure_responsive_table(
            self.starting_wealth_amounts_table,
            stretch_columns={0},
            compact_columns={1, 2},
        )
        self.add_starting_wealth_amount_button = QPushButton(
            "Add Starting Currency Amount"
        )
        self.add_starting_wealth_amount_button.clicked.connect(
            lambda: self._append_starting_wealth_amount_row({})
        )
        self.starting_wealth_summary_label = QLabel("Total: 0 base units")
        self.starting_wealth_summary_label.setWordWrap(True)

        advanced_wealth_layout = QFormLayout()
        _configure_responsive_form(advanced_wealth_layout)
        advanced_wealth_layout.addRow(
            "Starting Currency:", self.starting_wealth_amounts_table
        )
        advanced_wealth_layout.addRow(
            "", _button_row(self.add_starting_wealth_amount_button, self._clear_table_button(
                self.starting_wealth_amounts_table, "starting currency amounts", after_clear=self._sync_starting_wealth_summary))
        )
        advanced_wealth_layout.addRow("", self.starting_wealth_summary_label)
        advanced_wealth_widget = QWidget()
        advanced_wealth_widget.setLayout(advanced_wealth_layout)

        self.starting_wealth_mode_stack = QStackedWidget()
        self.starting_wealth_mode_stack.addWidget(basic_wealth_widget)
        self.starting_wealth_mode_stack.addWidget(advanced_wealth_widget)
        self.starting_wealth_mode_buttons.idClicked.connect(
            lambda index: self._set_starting_wealth_mode(
                "advanced" if index == 1 else "basic"
            )
        )

        self.starter_inventory_basic_button = QPushButton("Basic")
        self.starter_inventory_advanced_button = QPushButton("Advanced")
        self.starter_inventory_mode_buttons = QButtonGroup(self)
        self.starter_inventory_mode_buttons.setExclusive(True)
        self.starter_inventory_mode_buttons.addButton(
            self.starter_inventory_basic_button, 0
        )
        self.starter_inventory_mode_buttons.addButton(
            self.starter_inventory_advanced_button, 1
        )
        for mode_button in (
            self.starter_inventory_basic_button,
            self.starter_inventory_advanced_button,
        ):
            mode_button.setObjectName("starterInventoryModeButton")
            mode_button.setCheckable(True)
        self.starter_inventory_basic_button.setChecked(True)

        basic_inventory_layout = QFormLayout()
        _configure_responsive_form(basic_inventory_layout)
        _configure_responsive_table(self.starter_item_suggestions_table, stretch_columns={0}, compact_columns={1})
        basic_inventory_layout.addRow("Item / equipment ideas:", self.starter_item_suggestions_table)
        basic_inventory_layout.addRow("Genre suggestions:", _button_row(self.starter_item_suggestion_combo, add_suggested_item_button))
        basic_item_idea = self._idea_button("item", "Starting Item Idea", text="Item Idea…")
        basic_inventory_layout.addRow("", _button_row(add_item_suggestion_button, basic_item_idea, self._clear_table_button(
            self.starter_item_suggestions_table, "item and equipment ideas")))
        basic_inventory_widget = QWidget()
        basic_inventory_widget.setLayout(basic_inventory_layout)

        advanced_inventory_layout = QFormLayout()
        _configure_responsive_form(advanced_inventory_layout)
        advanced_inventory_layout.addRow("Items:", self.starter_items_table)
        advanced_item_idea = self._idea_button("item", "Starting Item Idea", text="Item Idea…")
        advanced_inventory_layout.addRow("", _button_row(add_item_button, advanced_item_idea, self._clear_table_button(
            self.starter_items_table, "starter items")))
        advanced_inventory_widget = QWidget()
        advanced_inventory_widget.setLayout(advanced_inventory_layout)

        self.starter_inventory_mode_stack = QStackedWidget()
        self.starter_inventory_mode_stack.addWidget(basic_inventory_widget)
        self.starter_inventory_mode_stack.addWidget(advanced_inventory_widget)
        self.starter_inventory_mode_buttons.idClicked.connect(
            self.starter_inventory_mode_stack.setCurrentIndex
        )

        layout = QFormLayout()
        _configure_responsive_form(layout)
        layout.addRow(self.starter_inventory_mode_stack)
        layout.addRow("Currencies:", self.currency_table)
        layout.addRow("", _button_row(add_currency_button, self._clear_table_button(
            self.currency_table, "currencies and their starting amounts", clear=self._clear_currency_table)))
        wealth_mode_label = QLabel(
            "Starting wealth: Basic lets the A.I. interpret plain-language "
            "guidance; Advanced stores the exact denomination counts below."
        )
        wealth_mode_label.setWordWrap(True)
        layout.addRow(wealth_mode_label)
        layout.addRow(
            _button_row(
                self.starting_wealth_basic_button,
                self.starting_wealth_advanced_button,
            )
        )
        layout.addRow(self.starting_wealth_mode_stack)

        content = QWidget()
        content.setLayout(layout)

        scroll_area = QScrollArea()
        scroll_area.setWidgetResizable(True)
        scroll_area.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll_area.setWidget(content)

        page_layout = QVBoxLayout()
        mode_label = QLabel(
            "Starter equipment detail: Basic lets the A.I. develop your ideas; "
            "Advanced lets you enter exact values."
        )
        mode_label.setWordWrap(True)
        page_layout.addWidget(mode_label)
        page_layout.addWidget(
            _button_row(
                self.starter_inventory_basic_button,
                self.starter_inventory_advanced_button,
            )
        )
        page_layout.addWidget(scroll_area)
        page.setLayout(page_layout)

        self._sync_starting_wealth_currency_options()
        self.addPage(page)

    def _build_audio_page(self) -> None:
        """Builds the starting audio preferences page."""

        page = QWizardPage()
        page.setTitle("Audio")
        page.setSubTitle(
            "Choose music, background ambience, and narration sound-effect preferences."
        )

        self.music_enabled_checkbox = FeatureToggleCheckBox('Music')
        self.music_enabled_checkbox.setChecked(bool(self.audio_defaults["music_enabled"]))

        self.music_volume_slider = QSlider(Qt.Orientation.Horizontal)
        self.music_volume_slider.setRange(0, 100)
        self.music_volume_slider.setValue(int(self.audio_defaults["music_volume"]))
        self.music_volume_label = QLabel(f"{self.music_volume_slider.value()}%")
        self.music_volume_slider.valueChanged.connect(
            lambda value: self.music_volume_label.setText(f"{value}%")
        )
        self.sound_effects_enabled_checkbox = FeatureToggleCheckBox('Sound effects')
        self.sound_effects_enabled_checkbox.setChecked(
            bool(self.audio_defaults["sound_effects_enabled"])
        )
        self.sound_effects_volume_slider = QSlider(Qt.Orientation.Horizontal)
        self.sound_effects_volume_slider.setRange(0, 100)
        self.sound_effects_volume_slider.setValue(
            int(self.audio_defaults["sound_effects_volume"])
        )
        self.sound_effects_volume_label = QLabel(
            f"{self.sound_effects_volume_slider.value()}%"
        )
        self.sound_effects_volume_slider.valueChanged.connect(
            lambda value: self.sound_effects_volume_label.setText(f"{value}%")
        )
        self.background_ambience_enabled_checkbox = FeatureToggleCheckBox('Background ambience')
        self.background_ambience_enabled_checkbox.setChecked(
            bool(self.audio_defaults["background_ambience_enabled"])
        )
        self.background_ambience_volume_slider = QSlider(Qt.Orientation.Horizontal)
        self.background_ambience_volume_slider.setRange(0, 100)
        self.background_ambience_volume_slider.setValue(
            int(self.audio_defaults["background_ambience_volume"])
        )
        self.background_ambience_volume_label = QLabel(
            f"{self.background_ambience_volume_slider.value()}%"
        )
        self.background_ambience_volume_slider.valueChanged.connect(
            lambda value: self.background_ambience_volume_label.setText(f"{value}%")
        )
        self.music_test_button = QPushButton("Test")
        self.music_test_button.clicked.connect(self._test_music_preview)
        self.sound_effects_test_button = QPushButton("Test")
        self.sound_effects_test_button.clicked.connect(
            self._test_sound_effects_preview
        )

        self.background_ambience_test_button = QPushButton("Test")
        self.background_ambience_test_button.clicked.connect(
            self._test_background_ambience_preview
        )

        self.music_upload_button = QPushButton("Upload Music...")
        self.music_upload_button.clicked.connect(
            lambda _checked=False: self._upload_audio_file("music")
        )
        self.sound_effects_upload_button = QPushButton("Upload Sound Effect...")
        self.sound_effects_upload_button.clicked.connect(
            lambda _checked=False: self._upload_audio_file("sound_effects")
        )
        self.background_ambience_upload_button = QPushButton(
            "Upload Background Ambience..."
        )
        self.background_ambience_upload_button.clicked.connect(
            lambda _checked=False: self._upload_audio_file("background_ambience")
        )
        self.audio_upload_status_label = QLabel(
            "Uploaded files are added to the audio catalog used by this adventure."
        )
        self.audio_upload_status_label.setWordWrap(True)
        importer_available = callable(
            getattr(self.sound_manager, "import_audio_file", None)
        )
        for button in (
            self.music_upload_button,
            self.sound_effects_upload_button,
            self.background_ambience_upload_button,
        ):
            button.setEnabled(importer_available)

        layout = QFormLayout()
        _configure_responsive_form(layout)
        layout.addRow("Background Music:", self.music_enabled_checkbox)
        layout.addRow("Music Library:", self.music_upload_button)
        layout.addRow("Music Volume:", _slider_row(self.music_volume_slider, self.music_volume_label))
        layout.addRow("Music Preview:", self.music_test_button)
        layout.addRow("Narration Sound Effects:", self.sound_effects_enabled_checkbox)
        layout.addRow(
            "Sound Effects Volume:",
            _slider_row(
                self.sound_effects_volume_slider,
                self.sound_effects_volume_label,
            ),
        )
        layout.addRow("Sound Effects Preview:", self.sound_effects_test_button)
        layout.addRow("Sound Effect Library:", self.sound_effects_upload_button)
        layout.addRow(
            "Background Ambience:",
            self.background_ambience_enabled_checkbox,
        )
        layout.addRow(
            "Ambience Volume:",
            _slider_row(
                self.background_ambience_volume_slider,
                self.background_ambience_volume_label,
            ),
        )
        layout.addRow("Ambience Preview:", self.background_ambience_test_button)
        layout.addRow(
            "Ambience Library:",
            _button_row(
                self.background_ambience_upload_button,
                self.audio_upload_status_label,
            ),
        )

        page.setLayout(layout)
        self.music_enabled_checkbox.bind_form_children(
            layout, self.music_upload_button, self.music_volume_slider, self.music_test_button,
        )
        self.sound_effects_enabled_checkbox.bind_form_children(
            layout, self.sound_effects_volume_slider, self.sound_effects_test_button, self.sound_effects_upload_button,
        )
        self.background_ambience_enabled_checkbox.bind_form_children(
            layout, self.background_ambience_volume_slider, self.background_ambience_test_button,
            self.background_ambience_upload_button,
        )
        self.audio_page_id = self.addPage(page)

    def _upload_audio_file(self, category: str) -> None:
        """Imports one user-selected audio file into the shared runtime catalog."""

        importer = getattr(self.sound_manager, "import_audio_file", None)
        if not callable(importer):
            return
        file_path, _selected_filter = QFileDialog.getOpenFileName(
            self,
            "Choose Audio File",
            "",
            "Audio (*.mp3 *.ogg *.wav);;All Files (*)",
        )
        if not file_path:
            return
        import_result = importer(Path(file_path), category)
        if not isinstance(import_result, tuple) or len(import_result) != 2:
            QMessageBox.warning(self, "Audio Import Failed", "The audio importer returned an invalid result.")
            return
        success, result = import_result
        if success:
            self.audio_upload_status_label.setText(f"Available in this game: {result}")
        else:
            QMessageBox.warning(self, "Audio Import Failed", result)

    def _test_music_preview(self) -> None:
        if self.sound_manager is None:
            return

        tracks = self.sound_manager.get_valid_track_names()
        if not tracks:
            return

        self.sound_manager.set_music_volume(self.music_volume_slider.value())
        self.sound_manager.play_music_preview(random.choice(tracks))
        self._music_preview_active = True
        self._music_preview_timer.start()

    def _test_sound_effects_preview(self) -> None:
        if self.sound_manager is None:
            return

        sound_effects = self.sound_manager.get_valid_sound_effect_names()
        if not sound_effects:
            return

        self.sound_manager.set_sound_effects_volume(
            self.sound_effects_volume_slider.value()
        )
        self.sound_manager.play_sound_effect(random.choice(sound_effects))

    def _test_background_ambience_preview(self) -> None:
        if self.sound_manager is None:
            return

        ambience_tracks = self.sound_manager.get_valid_background_ambience_names()
        if not ambience_tracks:
            return

        self.sound_manager.set_background_ambience_volume(
            self.background_ambience_volume_slider.value()
        )
        self.sound_manager.play_background_ambience(random.choice(ambience_tracks))

    def _handle_wizard_page_changed(self, page_id: int) -> None:
        previous_page_id = self._last_page_id
        self._last_page_id = page_id
        if previous_page_id == getattr(self, "audio_page_id", -1) and page_id != previous_page_id:
            self._stop_audio_previews()

    def _check_music_preview_finished(self) -> None:
        sound_manager = self.sound_manager
        if sound_manager is None:
            self._music_preview_timer.stop()
            self._music_preview_active = False
            return
        is_playing = getattr(sound_manager, "is_music_playing", None)
        if not callable(is_playing) or is_playing():
            return
        self._music_preview_timer.stop()
        self._music_preview_active = False
        sound_manager.play_music("Main_Menu.mp3")

    def _stop_audio_previews(self) -> None:
        if self.sound_manager is not None:
            if self._music_preview_active:
                self._music_preview_timer.stop()
                self.sound_manager.stop_music()
                self._music_preview_active = False
                self.sound_manager.play_music("Main_Menu.mp3")
            if hasattr(self.sound_manager, "stop_background_ambience"):
                self.sound_manager.stop_background_ambience()
            if hasattr(self.sound_manager, "stop_sound_effect"):
                self.sound_manager.stop_sound_effect()

    def _build_tts_page(self) -> None:
        """Builds the dedicated starting TTS preferences page."""

        page = QWizardPage()
        page.setTitle("TTS")
        page.setSubTitle("Choose separate narrator and player volumes, speeds, and voices before the save starts.")

        self.tts_settings_widget = TTSSettingsWidget(
            audio_settings=self.audio_defaults,
            voice_options=self.voice_options,
            on_sample_voice=self._sample_voice,
            player_pronouns_provider=None if self.simple else self._character_pronouns_from_controls,
            on_custom_voice_saved=self.on_tts_settings_saved,
            custom_voice_storage_path=self.custom_voice_storage_path,
        )
        self.narrator_enabled_checkbox = self.tts_settings_widget.narrator_enabled_checkbox
        self.tts_volume_slider = self.tts_settings_widget.tts_volume_slider
        self.tts_volume_label = self.tts_settings_widget.tts_volume_label
        self.tts_speed_slider = self.tts_settings_widget.tts_speed_slider
        self.tts_voice_combo = self.tts_settings_widget.tts_voice_combo
        self.sample_voice_button = self.tts_settings_widget.sample_voice_button

        layout = QVBoxLayout()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setWidget(self.tts_settings_widget)
        layout.addWidget(scroll)
        page.setLayout(layout)

        self.addPage(page)

    def _tts_volume_value(self) -> int:
        """Returns the requested new-game narrator volume."""

        if self.tts_volume_slider is None:
            return 0

        return self.tts_volume_slider.value()

    def _tts_voice_value(self) -> str:
        """Returns the selected new-game narrator voice id."""

        return normalize_narrator_voice(
            _combo_current_data_text(self.tts_voice_combo, DEFAULT_NARRATOR_VOICE)
        )

    def _sync_narrator_control_states(self, checked: bool) -> None:
        """Enables narrator-specific controls only when narration is enabled."""

        if self.tts_volume_slider is not None:
            self.tts_volume_slider.setEnabled(checked)
        if self.tts_voice_combo is not None:
            self.tts_voice_combo.setEnabled(checked)
        if self.sample_voice_button is not None:
            self.sample_voice_button.setEnabled(checked and self.on_sample_voice is not None)

    def _sample_voice(
        self,
        voice: str | None = None,
        volume: int | None = None,
        speed: int | None = None,
        *, text: str | None = None, tts_engine: str | None = None,
    ) -> bool:
        """Plays the selected narrator voice sample."""

        if self.on_sample_voice is None:
            return False

        return _invoke_sample_voice_callback(
            self.on_sample_voice,
            voice
            or (
                self.tts_settings_widget.active_voice_spec()
                if self.tts_settings_widget is not None
                else self._tts_voice_value()
            ),
            self._tts_volume_value() if volume is None else int(volume),
            DEFAULT_TTS_SPEED_PERCENT if speed is None else int(speed),
            text=text,
            tts_engine=tts_engine,
        )

    def _tts_settings_value(self) -> dict[str, Any]:
        """Returns new-game TTS settings."""

        if self.tts_settings_widget is None:
            return normalize_tts_audio_fields({}, tts_enabled=False)

        return self.tts_settings_widget.build_audio_settings()

    def _append_starter_item_row(self, item: dict[str, Any]) -> None:
        """Adds a starter item row to the wizard table."""

        _append_starter_item_table_row(
            self.starter_items_table,
            item,
            self._remove_starter_item_row,
        )

    def _remove_starter_item_row(self, button: QPushButton) -> None:
        """Removes the starter item row containing button."""

        _remove_table_row_by_button(self.starter_items_table, button)

    def _starter_items_from_table(self) -> list[dict[str, Any]]:
        if self._starter_inventory_mode() == "advanced":
            return _starter_items_from_table(self.starter_items_table)
        suggestions = _starter_suggestions_from_table(self.starter_item_suggestions_table, "Item")
        if self.no_world_magic_checkbox.isChecked():
            for item in suggestions:
                item["magic_related"] = False
        return suggestions

    def _starter_inventory_mode(self) -> str:
        """Returns the selected Basic/Advanced starter-equipment mode."""

        return (
            "advanced"
            if self.starter_inventory_advanced_button.isChecked()
            else "basic"
        )

    def _set_starter_inventory_mode(self, mode: str) -> None:
        """Selects the starter-equipment mode and matching editor page."""

        is_advanced = str(mode).casefold() == "advanced"
        self.starter_inventory_advanced_button.setChecked(is_advanced)
        self.starter_inventory_basic_button.setChecked(not is_advanced)
        self.starter_inventory_mode_stack.setCurrentIndex(1 if is_advanced else 0)





    def _append_currency_row(self, denomination: dict[str, Any]) -> None:
        """Adds a currency denomination row to the wizard table."""

        _append_currency_table_row(
            self.currency_table,
            denomination,
            self._remove_currency_row,
            name_options=sorted((item["name"] for item in self.currency_catalog.values()), key=str.casefold),
        )

        row = self.currency_table.rowCount() - 1
        name_input = self.currency_table.cellWidget(row, 0)
        value_input = self.currency_table.cellWidget(row, 2)
        if isinstance(name_input, _CatalogComboBox):
            name_input.currentTextChanged.connect(self._sync_starting_wealth_currency_options)
            name_input.activated.connect(lambda index: self._apply_saved_currency(name_input, index))
        if isinstance(value_input, QSpinBox):
            value_input.valueChanged.connect(self._sync_starting_wealth_currency_options)
        self._sync_starting_wealth_currency_options()

    def _apply_saved_currency(self, name_input: _CatalogComboBox, index: int) -> None:
        saved = self.currency_catalog.get(str(name_input.itemData(index) or "").casefold())
        row = _row_for_cell_widget(self.currency_table, name_input)
        if saved is None or row < 0:
            return
        self.currency_table.cellWidget(row, 1).setText(saved["plural_name"])
        value_input = self.currency_table.cellWidget(row, 2)
        other_values = {
            self.currency_table.cellWidget(other_row, 2).value()
            for other_row in range(self.currency_table.rowCount())
            if other_row != row and self.currency_table.cellWidget(other_row, 0).text()
        }
        if row > 0 and saved["value"] not in other_values:
            value_input.setValue(saved["value"])
        self._sync_starting_wealth_currency_options()

    def _remove_currency_row(self, button: QPushButton) -> None:
        """Removes the currency row containing button."""

        if _row_for_cell_widget(self.currency_table, button) == 0:
            return

        if _remove_table_row_by_button(self.currency_table, button) >= 0:
            self._sync_currency_base_value_row()
            self._sync_starting_wealth_currency_options()

    def _sync_currency_base_value_row(self) -> None:
        """Keeps the first visible currency row as the baseline denomination."""

        _sync_currency_base_value_row(self.currency_table)

    def _currency_denominations_from_table(self) -> list[dict[str, Any]]:
        """Reads currency denomination rows from the wizard table."""

        return _currency_denominations_from_table(self.currency_table)

    def _starting_wealth_mode(self) -> str:
        """Returns the selected Basic/Advanced starting-wealth mode."""

        return (
            "advanced"
            if self.starting_wealth_advanced_button.isChecked()
            else "basic"
        )

    def _set_starting_wealth_mode(self, mode: str) -> None:
        """Selects the starting-wealth mode and matching editor page."""

        is_advanced = str(mode).casefold() == "advanced"
        self.starting_wealth_advanced_button.setChecked(is_advanced)
        self.starting_wealth_basic_button.setChecked(not is_advanced)
        self.starting_wealth_mode_stack.setCurrentIndex(1 if is_advanced else 0)

    def _append_starting_wealth_amount_row(
        self,
        amount: dict[str, Any],
    ) -> None:
        """Adds one exact denomination/count row to starting wealth."""

        row = self.starting_wealth_amounts_table.rowCount()
        self.starting_wealth_amounts_table.insertRow(row)
        self.starting_wealth_amounts_table.setRowHeight(row, 36)
        denomination_combo = _NoWheelComboBox()
        denomination_combo.setMinimumWidth(TABLE_INLINE_EDITOR_MIN_WIDTH)
        denomination_combo.setMinimumHeight(TABLE_INLINE_EDITOR_HEIGHT)
        quantity_input = _table_spin_box(0, 1_000_000_000)
        quantity_input.setValue(_safe_int(amount.get("quantity"), 0))
        self.starting_wealth_amounts_table.setCellWidget(
            row, 0, denomination_combo
        )
        self.starting_wealth_amounts_table.setCellWidget(row, 1, quantity_input)
        _set_remove_row_button(
            self.starting_wealth_amounts_table,
            row,
            2,
            "starting currency amount",
            self._remove_starting_wealth_amount_row,
        )
        denomination_combo.setProperty(
            "requestedDenominationValue",
            _safe_int(amount.get("denomination_value"), 0),
        )
        denomination_combo.setProperty(
            "requestedDenominationName",
            str(amount.get("denomination_name", "")),
        )
        denomination_combo.currentIndexChanged.connect(
            self._sync_starting_wealth_summary
        )
        quantity_input.valueChanged.connect(self._sync_starting_wealth_summary)
        self._sync_starting_wealth_currency_options()

    def _remove_starting_wealth_amount_row(self, button: QPushButton) -> None:
        """Removes one exact starting-currency amount row."""

        _remove_table_row_by_button(self.starting_wealth_amounts_table, button)
        self._sync_starting_wealth_summary()

    def _sync_starting_wealth_currency_options(self, _value: Any = None) -> None:
        """Keeps exact-wealth dropdowns aligned with valid currency rows."""

        if not hasattr(self, "starting_wealth_amounts_table"):
            return
        denominations = self._currency_denominations_from_table()
        for row in range(self.starting_wealth_amounts_table.rowCount()):
            combo = self.starting_wealth_amounts_table.cellWidget(row, 0)
            if not isinstance(combo, QComboBox):
                continue
            selected_value = _safe_int(combo.currentData(), 0)
            if selected_value <= 0:
                selected_value = _safe_int(
                    combo.property("requestedDenominationValue"), 0
                )
            requested_name = str(
                combo.property("requestedDenominationName") or ""
            ).strip().casefold()
            combo.blockSignals(True)
            combo.clear()
            for denomination in denominations:
                combo.addItem(
                    str(denomination["name"]),
                    int(denomination["value"]),
                )
            selected_index = combo.findData(selected_value)
            if selected_index < 0 and requested_name:
                for index in range(combo.count()):
                    if combo.itemText(index).strip().casefold() == requested_name:
                        selected_index = index
                        break
            combo.setCurrentIndex(selected_index if selected_index >= 0 else 0)
            combo.setEnabled(bool(denominations))
            combo.setProperty("requestedDenominationValue", 0)
            combo.setProperty("requestedDenominationName", "")
            combo.blockSignals(False)
        self.add_starting_wealth_amount_button.setEnabled(bool(denominations))
        self._sync_starting_wealth_summary()

    def _starting_wealth_from_controls(self) -> dict[str, Any]:
        """Reads the player-facing starting-wealth controls."""

        amounts: list[dict[str, Any]] = []
        for row in range(self.starting_wealth_amounts_table.rowCount()):
            combo = self.starting_wealth_amounts_table.cellWidget(row, 0)
            quantity_input = self.starting_wealth_amounts_table.cellWidget(row, 1)
            if not isinstance(combo, QComboBox) or not isinstance(
                quantity_input, QSpinBox
            ):
                continue
            denomination_value = _safe_int(combo.currentData(), 0)
            if denomination_value <= 0:
                continue
            amounts.append(
                {
                    "denomination_name": combo.currentText().strip(),
                    "denomination_value": denomination_value,
                    "quantity": quantity_input.value(),
                }
            )
        return {
            "mode": self._starting_wealth_mode(),
            "guidance": self.starting_wealth_guidance_input.toPlainText(),
            "amounts": amounts,
        }

    def _load_starting_wealth(self, wealth: dict[str, Any]) -> None:
        """Loads a normalized starting-wealth contract into the Wizard."""

        self.starting_wealth_guidance_input.setPlainText(
            str(wealth.get("guidance") or DEFAULT_STARTING_WEALTH_GUIDANCE)
        )
        self.starting_wealth_amounts_table.setRowCount(0)
        for amount in wealth.get("amounts", []):
            if isinstance(amount, dict):
                self._append_starting_wealth_amount_row(amount)
        self._set_starting_wealth_mode(str(wealth.get("mode", "basic")))
        self._sync_starting_wealth_currency_options()

    def _sync_starting_wealth_summary(self, _value: Any = None) -> None:
        """Displays the exact base-unit total represented by Advanced rows."""

        if not hasattr(self, "starting_wealth_summary_label"):
            return
        total = sum(
            int(amount["denomination_value"]) * int(amount["quantity"])
            for amount in self._starting_wealth_from_controls()["amounts"]
        )
        denominations = self._currency_denominations_from_table()
        formatted = (
            format_currency_amount(total, denominations)
            if denominations
            else "0 base units"
        )
        self.starting_wealth_summary_label.setText(
            f"Total: {formatted} ({total} base units)"
        )

    def _build_calendar_page(self) -> None:
        """Builds the calendar and time page."""

        page = QWizardPage()
        page.setTitle("Calendar and Time")
        page.setSubTitle("Choose whether to use a standard, custom, or AI-generated calendar.")

        self.calendar_type_combo = _NoWheelComboBox()
        self.calendar_type_combo.addItem("Default Gregorian Calendar", "gregorian")
        self.calendar_type_combo.addItem("Custom Calendar", "custom")
        self.calendar_type_combo.addItem("AI-Generated Calendar", "ai_generated")
        self.calendar_type_combo.currentIndexChanged.connect(
            lambda _index: self._sync_calendar_settings_button()
        )

        self.calendar_start_season_input = _CatalogComboBox(
            self.choice_catalogs.get("calendar_seasons", []),
            placeholder="Choose a saved season or select Custom",
        )
        self.calendar_start_year_input = QSpinBox()
        self.calendar_start_year_input.setRange(0, 9999)
        self.calendar_start_year_input.setSpecialValueText("Use calendar default")
        self.calendar_start_month_input = QSpinBox()
        self.calendar_start_month_input.setRange(0, 24)
        self.calendar_start_month_input.setSpecialValueText("Use calendar default")
        self.calendar_start_day_input = QSpinBox()
        self.calendar_start_day_input.setRange(0, 366)
        self.calendar_start_day_input.setSpecialValueText("Use calendar default")
        self.calendar_start_day_input.setValue(0)
        self.calendar_start_time_checkbox = QCheckBox("Specify an exact starting time")
        self.calendar_start_time_checkbox.toggled.connect(
            lambda checked: self.calendar_start_time_input.setVisible(checked)
        )
        self.calendar_start_time_input = QTimeEdit(QTime(8, 0))
        self.calendar_start_time_input.setDisplayFormat("h:mm AP")
        self.calendar_start_time_input.setVisible(False)
        self.calendar_start_weather_input = _CatalogComboBox(
            self.choice_catalogs.get("calendar_weather", []),
            placeholder="Choose saved weather or select Custom",
        )

        self.calendar_generation_guidance_label = QLabel("AI Calendar Details:")
        self.calendar_generation_guidance_input = QTextEdit()
        self.calendar_generation_guidance_input.setPlaceholderText(
            "Optional: requested month names, starting season/day, calendar traditions, "
            "or other details for the A.I. to honor."
        )
        self.calendar_generation_guidance_input.setMinimumHeight(90)

        self.calendar_settings_button = QPushButton("Calendar Settings...")
        self.calendar_settings_button.clicked.connect(self._open_wizard_calendar_settings)
        self.calendar_settings_label = QLabel("Custom Settings:")

        layout = QFormLayout()
        _configure_responsive_form(layout)
        layout.addRow("Calendar:", self.calendar_type_combo)
        layout.addRow("Starting Season:", self.calendar_start_season_input)
        layout.addRow("Starting Year:", self.calendar_start_year_input)
        layout.addRow("Starting Month:", self.calendar_start_month_input)
        layout.addRow("Starting Day of Month:", self.calendar_start_day_input)
        layout.addRow("Starting Time:", self.calendar_start_time_checkbox)
        layout.addRow("", self.calendar_start_time_input)
        layout.addRow("Starting Weather:", self.calendar_start_weather_input)
        layout.addRow(self.calendar_settings_label, self.calendar_settings_button)
        layout.addRow(
            self.calendar_generation_guidance_label,
            self.calendar_generation_guidance_input,
        )
        page.setLayout(layout)

        self.addPage(page)
        self._sync_calendar_settings_button()

    def _calendar_settings_for_setup(self, calendar_type: str) -> dict[str, Any]:
        """Returns wizard calendar settings for the selected calendar mode."""

        if calendar_type == "ai_generated":
            return {
                **GREGORIAN_CALENDAR_SETTINGS,
                "calendar_type": "ai_generated",
                "ai_generated": True,
                "generation_guidance": self.calendar_generation_guidance_input.toPlainText().strip(),
            }

        if calendar_type == "custom":
            return {
                **self._custom_calendar_settings,
                "calendar_type": "custom",
                "ai_generated": False,
            }

        return {
            **GREGORIAN_CALENDAR_SETTINGS,
            "calendar_type": "gregorian",
            "ai_generated": False,
        }

    def _sync_calendar_settings_button(self) -> None:
        """Shows custom calendar editing only for custom new-game calendars."""

        if not hasattr(self, "calendar_settings_button"):
            return

        is_custom = self.calendar_type_combo.currentData() == "custom"
        self.calendar_settings_label.setVisible(is_custom)
        self.calendar_settings_button.setVisible(is_custom)
        is_ai_generated = self.calendar_type_combo.currentData() == "ai_generated"
        self.calendar_generation_guidance_label.setVisible(is_ai_generated)
        self.calendar_generation_guidance_input.setVisible(is_ai_generated)

    def _open_wizard_calendar_settings(self) -> None:
        """Opens the shared calendar settings dialog for the custom wizard calendar."""

        dialog = _main_window_override("CalendarSettingsDialog", CalendarSettingsDialog)(
            self._custom_calendar_settings,
            self,
            name_catalogs={
                "days": self.choice_catalogs.get("calendar_days", []),
                "months": self.choice_catalogs.get("calendar_months", []),
                "seasons": self.choice_catalogs.get("calendar_seasons", []),
                "weather": self.choice_catalogs.get("calendar_weather", []),
            },
        )

        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        self._custom_calendar_settings = dialog.build_settings()
        for season in self._custom_calendar_settings.get("seasons", []):
            if isinstance(season, dict):
                self.calendar_start_season_input.addChoice(str(season.get("name", "")))
                self.calendar_start_weather_input.addChoice(str(season.get("weather_hint", "")))
