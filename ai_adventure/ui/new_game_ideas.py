"""A copyable preview for local New Game suggestions."""

import random

from PySide6.QtWidgets import (
    QApplication, QComboBox, QDialog, QDialogButtonBox, QHBoxLayout,
    QPlainTextEdit, QPushButton, QVBoxLayout, QWidget,
)

from ai_adventure.new_game_ideas import idea_candidates


class NewGameIdeaDialog(QDialog):
    def __init__(
        self, parent: QWidget, topics: dict[str, str], genres: str, gender: str = "",
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(next(iter(topics.values())) if len(topics) == 1 else "New Game Ideas")
        self.resize(540, 230)
        self._genres = genres
        self._gender = gender

        layout = QVBoxLayout(self)
        self.topic_combo = QComboBox()
        for key, label in topics.items():
            self.topic_combo.addItem(label, key)
        self.topic_combo.setAccessibleName("Idea topic")
        if len(topics) > 1:
            layout.addWidget(self.topic_combo)
        else:
            self.topic_combo.setParent(self)
            self.topic_combo.hide()

        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setAccessibleName("Idea preview")
        layout.addWidget(self.preview)

        self.reroll_button = QPushButton("New Idea")
        self.reroll_button.clicked.connect(self._roll)
        self.copy_button = QPushButton("Copy")
        self.copy_button.clicked.connect(self._copy)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        actions = QHBoxLayout()
        actions.addWidget(self.reroll_button)
        actions.addWidget(self.copy_button)
        actions.addStretch()
        actions.addWidget(buttons)
        layout.addLayout(actions)
        self.topic_combo.currentIndexChanged.connect(self._roll)
        self._roll()

    def _roll(self) -> None:
        choices = idea_candidates(self.topic_combo.currentData(), self._genres, self._gender)
        previous = self.preview.toPlainText()
        alternatives = [idea for idea in choices if idea != previous]
        self.preview.setPlainText(random.choice(alternatives or choices) if choices else "No ideas are available.")
        self.copy_button.setEnabled(bool(choices))
        self.reroll_button.setEnabled(len(choices) > 1)

    def _copy(self) -> None:
        selection = self.preview.textCursor()
        if selection.hasSelection():
            self.preview.copy()
        else:
            QApplication.clipboard().setText(self.preview.toPlainText())
