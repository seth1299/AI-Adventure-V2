"""Main Menu reference pages for the application's interface."""

from __future__ import annotations

import sys

from PySide6.QtCore import QProcess, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QMessageBox,
    QPushButton, QScrollArea, QTabWidget, QVBoxLayout, QWidget,
)

from ai_adventure.app.tutorial import HELP_SECTIONS, TutorialCatalog
from ai_adventure.ui.tutorial import TutorialController


class ApplicationHelpDialog(QDialog):
    def __init__(self, parent: QWidget, tutorial: TutorialController) -> None:
        super().__init__(parent)
        self.catalog = tutorial.catalog
        self.setObjectName("applicationHelp")
        self.setWindowTitle("Help")
        self.resize(740, 540)

        self.tabs = QTabWidget()
        for section, label in HELP_SECTIONS.items():
            page = self._section_page(self.catalog, section)
            if page is not None:
                self.tabs.addTab(page, label)

        self.automatic_tutorials = QCheckBox("Automatic tutorials")
        self.automatic_tutorials.setChecked(tutorial.progress.enabled)
        self.automatic_tutorials.toggled.connect(tutorial.set_enabled)
        open_script = QPushButton("Open tutorial script")
        open_script.setToolTip("Edit the tutorial dialogue in a text file. Restart the app to apply changes.")
        open_script.clicked.connect(self._open_script)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)

        controls = QHBoxLayout()
        controls.addWidget(self.automatic_tutorials)
        controls.addStretch()
        controls.addWidget(open_script)
        controls.addWidget(buttons)
        layout = QVBoxLayout(self)
        if self.tabs.count():
            layout.addWidget(self.tabs, 1)
        else:
            layout.addWidget(QLabel("The tutorial script could not be loaded."), 1)
        layout.addLayout(controls)

    @staticmethod
    def _section_page(catalog: TutorialCatalog, section: str) -> QScrollArea | None:
        topics = [topic for topic in catalog.topics.values() if topic.section == section]
        if not topics:
            return None
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(16, 12, 16, 12)
        for topic in topics:
            heading = QLabel(topic.title)
            heading.setTextFormat(Qt.TextFormat.PlainText)
            heading.setWordWrap(True)
            heading.setStyleSheet("font-weight: bold;")
            layout.addWidget(heading)
            for card in topic.cards:
                text = QLabel(f"{card.title}\n{card.text}")
                text.setTextFormat(Qt.TextFormat.PlainText)
                text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                text.setWordWrap(True)
                layout.addWidget(text)
            layout.addSpacing(12)
        layout.addStretch()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(page)
        return scroll

    def _open_script(self) -> None:
        try:
            path = self.catalog.editable_script().resolve()
        except OSError as error:
            QMessageBox.warning(self, "Could Not Open Tutorial Script", str(error))
            return
        if sys.platform == "win32":
            opened, _pid = QProcess.startDetached("notepad.exe", [str(path)])
        else:
            opened = QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        if not opened:
            QMessageBox.information(self, "Tutorial Script", f"Open this file in a text editor:\n{path}")
