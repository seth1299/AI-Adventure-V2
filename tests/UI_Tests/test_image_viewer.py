from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from PySide6.QtCore import QPointF, QRect, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from ai_adventure.ui.primitives import ClickableImageLabel, ImageViewerDialog, _open_image_viewer, _set_generated_image
from tests.qt_test_case import QtTestCase


class ImageViewerCropTests(QtTestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_viewer_saves_and_resets_a_display_crop_without_writing_the_image(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "portrait.png"
            source = QPixmap(400, 300)
            source.fill(Qt.GlobalColor.darkGreen)
            self.assertTrue(source.save(str(path)))
            original = path.read_bytes()

            def show_viewer(viewer):
                viewer.show()
                self.app.processEvents()
                viewer.crop_button.click()
                view = viewer._view
                self.assertFalse(viewer.apply_crop_button.isEnabled())
                start = view.mapFromScene(QPointF(320, 250))
                end = view.mapFromScene(QPointF(80, 50))
                viewport = view.viewport()
                QTest.mousePress(viewport, Qt.MouseButton.LeftButton, pos=start)
                QTest.mouseMove(viewport, end)
                QTest.mouseRelease(viewport, Qt.MouseButton.LeftButton, pos=end)
                selection = view.selection
                self.assertLessEqual(abs(selection.width() - 240), 2)
                self.assertLessEqual(abs(selection.height() - 200), 2)

                viewer.apply_crop_button.click()
                self.assertEqual(viewer._image_item.pixmap().size(), selection.size())
                self.assertEqual(viewer._scene.sceneRect().size().toSize(), selection.size())
                self.assertEqual(viewer._pixmap.size(), source.size())
                self.assertTrue(viewer.reset_crop_button.isEnabled())

                viewer._show_actual_size()
                viewer.crop_button.click()
                self.assertEqual(viewer._image_item.pixmap().size(), source.size())
                self.assertEqual(view.selection, selection)
                QTest.keyClick(viewer, Qt.Key.Key_Escape)
                self.assertTrue(viewer.isVisible())
                self.assertEqual(viewer._image_item.pixmap().size(), selection.size())
                self.assertEqual(view.transform().m11(), 1)
                viewer.close()
                return 0

            with patch("ai_adventure.ui.primitives.AppPaths.create", return_value=SimpleNamespace(app_data_dir=root)):
                label = ClickableImageLabel()
                self.assertTrue(_set_generated_image(label, path, maximum_width=64, maximum_height=64))
                with patch.object(ImageViewerDialog, "exec", new=show_viewer):
                    _open_image_viewer(label)
                reopened = ImageViewerDialog(pixmap=source, image_path=path)
                self.assertTrue(reopened.reset_crop_button.isEnabled())
                self.assertLess(reopened._image_item.pixmap().width(), source.width())
                reopened.reset_crop_button.click()
                self.assertEqual(reopened._image_item.pixmap().size(), source.size())
                reset = ImageViewerDialog(pixmap=source, image_path=path)
                self.assertFalse(reset.reset_crop_button.isEnabled())
                self.assertEqual(reset._crop, QRect())

            self.assertEqual(path.read_bytes(), original)
