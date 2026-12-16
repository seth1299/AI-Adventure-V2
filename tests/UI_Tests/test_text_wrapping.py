"""Viewport bounds for input text and rendered Story messages."""
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QPlainTextEdit, QTextEdit

from ai_adventure.persistence.save_repository import SaveRepository
from ai_adventure.ui.widgets.inputs import install_plain_text_paste
from ai_adventure.ui.primitives import _set_markdown_text
from tests.qt_test_case import QtTestCase


class TextWrappingTests(QtTestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        install_plain_text_paste(cls.app)

    def assert_wrapped(self, editor):
        self.app.processEvents()
        block = editor.document().begin()
        line_count = 0
        while block.isValid():
            layout = block.layout()
            line_count += layout.lineCount()
            for index in range(layout.lineCount()):
                self.assertLessEqual(layout.lineAt(index).naturalTextWidth(), editor.viewport().width() + 1)
            self.assertFalse(block.blockFormat().nonBreakableLines())
            block = block.next()
        self.assertGreater(line_count, 1)
        self.assertEqual(editor.horizontalScrollBar().maximum(), 0)

    def test_dynamic_multiline_inputs_wrap_words_and_long_tokens_with_vertical_scrolling(self):
        for editor_type in (QTextEdit, QPlainTextEdit):
            with self.subTest(editor=editor_type.__name__):
                editor = editor_type()
                editor.resize(260, 100)
                editor.show()
                text = 'World details with spaces. ' * 30 + 'X' * 400
                editor.setPlainText(text)
                self.assert_wrapped(editor)
                self.assertGreater(editor.verticalScrollBar().maximum(), 0)
                editor.resize(180, 100)
                self.assert_wrapped(editor)
                self.assertEqual(editor.toPlainText(), text)
                editor.close()

    def test_preformatted_content_cannot_override_viewport_wrapping(self):
        editor = QTextEdit()
        editor.resize(240, 100)
        editor.show()
        editor.setHtml('<pre>' + 'Old template details ' * 40 + '</pre>')
        self.assert_wrapped(editor)
        self.assertFalse(editor.acceptRichText())
        self.assertGreater(editor.verticalScrollBar().maximum(), 0)
        editor.close()

    def test_story_markdown_code_blocks_wrap_without_changing_message_text(self):
        from ai_adventure.ui.screens.story import StoryScreen

        messages = {"player": "X" * 400, "story": "Z" * 400}
        with TemporaryDirectory() as directory:
            repository = SaveRepository.create_new_save(Path(directory), "Wrapping Test")
            for role, text in messages.items():
                repository.append_history(role, f"```json\n{text}\n```")

            screen = StoryScreen()
            screen.set_repository(repository)
            screen.resize(600, 500)
            screen.show()
            self.app.processEvents()

            editors = screen.conversation_contents.findChildren(QTextEdit)
            self.assertEqual(len(editors), len(messages))
            for (role, text), editor in zip(messages.items(), editors):
                with self.subTest(role=role):
                    self.assertTrue(editor.isVisible())
                    self.assert_wrapped(editor)
                    self.assertEqual(editor.toPlainText(), text)

                    replacement = "Y" * 500
                    _set_markdown_text(editor, f"```json\n{replacement}\n```", preserve_blank_lines=True)
                    self.assert_wrapped(editor)
                    self.assertEqual(editor.toPlainText(), replacement)
            screen.close()


if __name__ == "__main__":
    unittest.main()
