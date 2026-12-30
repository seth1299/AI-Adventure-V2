"""Shared image picker with a thumbnail grid and editable folder address."""

from collections import OrderedDict
from pathlib import Path

from PySide6.QtCore import QEvent, QFileInfo, QSettings, QSize, Qt
from PySide6.QtGui import QIcon, QImageReader, QPixmap
from PySide6.QtWidgets import (
    QComboBox, QDialogButtonBox, QFileDialog, QFileSystemModel, QGridLayout,
    QLineEdit, QListView, QStyle, QStyledItemDelegate, QStyleOptionViewItem, QToolButton,
)

from ai_adventure.app.app_paths import AppPaths
from ai_adventure.bundled_images import IMAGE_EXTENSIONS
from ai_adventure.visual_assets import descriptive_image_stem


_THUMBNAIL_SIZE = QSize(112, 112)
_GRID_CELL_SIZE = QSize(144, 148)
_LAST_FOLDER_KEY = "lastUploadFolder"


class _ThumbnailDelegate(QStyledItemDelegate):
    """Load thumbnails only for files the grid paints, with a bounded cache."""

    def __init__(self, view: QListView) -> None:
        super().__init__(view)
        self._view = view
        self._icons: OrderedDict[tuple[str, int, int], QIcon] = OrderedDict()

    def sizeHint(self, option, index) -> QSize:
        if self._view.viewMode() == QListView.ViewMode.IconMode:
            return QSize(_GRID_CELL_SIZE.width() - 6, _GRID_CELL_SIZE.height() - 6)
        return super().sizeHint(option, index)

    def paint(self, painter, option, index) -> None:
        if self._view.viewMode() != QListView.ViewMode.IconMode:
            super().paint(painter, option, index)
            return

        tile = QStyleOptionViewItem(option)
        self.initStyleOption(tile, index)
        tile.decorationAlignment = Qt.AlignmentFlag.AlignCenter
        tile.displayAlignment = Qt.AlignmentFlag.AlignHCenter
        info = index.data(QFileSystemModel.Roles.FileInfoRole)
        if info is not None and info.isFile() and f".{info.suffix().casefold()}" in IMAGE_EXTENSIONS:
            icon = self._thumbnail(info)
            if not icon.isNull():
                tile.icon = icon
                tile.decorationSize = _THUMBNAIL_SIZE
                tile.features |= QStyleOptionViewItem.ViewItemFeature.HasDecoration
        self._view.style().drawControl(QStyle.ControlElement.CE_ItemViewItem, tile, painter, self._view)

    def _thumbnail(self, info: QFileInfo) -> QIcon:
        key = (info.absoluteFilePath(), info.size(), info.lastModified().toMSecsSinceEpoch())
        if key in self._icons:
            self._icons.move_to_end(key)
            return self._icons[key]
        reader = QImageReader(key[0])
        reader.setAutoTransform(True)
        size = reader.size()
        icon = QIcon()
        if size.isValid():
            if size.width() > _THUMBNAIL_SIZE.width() or size.height() > _THUMBNAIL_SIZE.height():
                reader.setScaledSize(size.scaled(_THUMBNAIL_SIZE, Qt.AspectRatioMode.KeepAspectRatio))
            image = reader.read()
            if not image.isNull():
                icon = QIcon(QPixmap.fromImage(image))
        self._icons[key] = icon
        if len(self._icons) > 256:
            self._icons.popitem(last=False)
        return icon


def image_picker_directory(images_dir: Path | None, save_dir: Path | None) -> str:
    """Choose the fallback folder when no remembered upload folder is available."""
    if images_dir is not None:
        if save_dir is not None:
            grouped = images_dir / descriptive_image_stem(save_dir.name, maximum_length=96)
            if grouped.is_dir():
                return str(grouped)
        if images_dir.is_dir():
            return str(images_dir)
    return str(save_dir) if save_dir is not None else str(Path.home())


def _image_picker_settings() -> QSettings | None:
    try:
        paths = AppPaths.create()
    except OSError:
        return None
    root = paths.local_app_data_dir or paths.app_data_dir
    return QSettings(str(root / "image_picker.ini"), QSettings.Format.IniFormat)


class ImageFileDialog(QFileDialog):
    """Qt image picker with a pasteable full-path address bar."""

    def __init__(self, parent=None, caption="Select Image", directory=""):
        super().__init__(parent, caption)
        self._address_editor = None
        self._pending_address = None
        self.setOption(QFileDialog.Option.DontUseNativeDialog, True)
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        self.setSizeGripEnabled(True)
        self.resize(960, 640)
        self.setFileMode(QFileDialog.FileMode.ExistingFile)
        self.setNameFilters(["Images (*.png *.jpg *.jpeg *.webp *.bmp)", "All Files (*)"])
        self._folder_settings = _image_picker_settings()
        remembered = (
            self._folder_settings.value(_LAST_FOLDER_KEY, "", type=str)
            if self._folder_settings is not None else ""
        )
        if remembered and QFileInfo(remembered).isDir():
            self.setDirectory(remembered)
        elif directory:
            self.setDirectory(directory)
        self.accepted.connect(self._remember_selected_folder)
        self._add_view_selector()
        address = self.findChild(QComboBox, "lookInCombo")
        if address is not None:
            address.setEditable(True)
            address.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
            address.setEditText(self.directory().absolutePath())
            address.setAccessibleName("Folder path")
            address.setToolTip("Paste a folder or image file path and press Enter.")
            editor = address.lineEdit()
            self._address_editor = editor
            editor.installEventFilter(self)
            address.installEventFilter(self)
            editor.textEdited.connect(self._address_edited)
            self.directoryEntered.connect(self._sync_address)

    def _remember_selected_folder(self) -> None:
        if self._folder_settings is None:
            return
        selected = self.selectedFiles()
        if selected:
            image = QFileInfo(selected[0])
            if image.isFile():
                self._folder_settings.setValue(_LAST_FOLDER_KEY, image.absolutePath())
                self._folder_settings.sync()

    def _add_view_selector(self) -> None:
        view = self.findChild(QListView, "listView")
        layout = self.layout()
        if view is None or not isinstance(layout, QGridLayout):
            return
        toolbar_item = layout.itemAtPosition(0, 1)
        toolbar = toolbar_item.layout() if toolbar_item is not None else None
        if toolbar is None:
            return
        self._thumbnail_delegate = _ThumbnailDelegate(view)
        view.setItemDelegate(self._thumbnail_delegate)
        list_icon_size = view.iconSize()
        list_grid_size = view.gridSize()
        list_flow = view.flow()
        list_wrapping = view.isWrapping()
        list_resize_mode = view.resizeMode()
        selector = QComboBox(self)
        selector.setObjectName("imageViewModeCombo")
        selector.setAccessibleName("Image browser view")
        selector.addItem("Thumbnail grid", "grid")
        selector.addItem("List view", "list")
        selector.addItem("Detail view", "detail")
        toolbar.addWidget(selector)
        for name in ("listModeButton", "detailModeButton"):
            button = self.findChild(QToolButton, name)
            if button is not None:
                button.hide()

        def apply_view() -> None:
            mode = selector.currentData()
            grid = mode == "grid"
            view.setViewMode(QListView.ViewMode.IconMode if grid else QListView.ViewMode.ListMode)
            view.setMovement(QListView.Movement.Static)
            view.setFlow(QListView.Flow.LeftToRight if grid else list_flow)
            view.setWrapping(grid or list_wrapping)
            view.setResizeMode(QListView.ResizeMode.Adjust if grid else list_resize_mode)
            view.setIconSize(_THUMBNAIL_SIZE if grid else list_icon_size)
            view.setGridSize(_GRID_CELL_SIZE if grid else list_grid_size)
            self.setViewMode(QFileDialog.ViewMode.Detail if mode == "detail" else QFileDialog.ViewMode.List)

        selector.currentIndexChanged.connect(apply_view)
        apply_view()

    def _sync_address(self, directory: str) -> None:
        self._pending_address = None
        if self._address_editor is not None:
            self._address_editor.setText(directory)

    def _address_edited(self, text: str) -> None:
        # QFileDialog only considers the filename when enabling Open. Keep the
        # typed address separately: its internal combo may reset on focus loss.
        self._pending_address = text
        buttons = self.findChild(QDialogButtonBox, "buttonBox")
        if buttons is not None:
            button = buttons.button(QDialogButtonBox.StandardButton.Open)
            if button is not None:
                button.setEnabled(True)

    def accept(self) -> None:
        if self._pending_address is not None:
            self._open_address(self._pending_address)
            return
        super().accept()

    def eventFilter(self, watched, event):
        if (self._address_editor is not None
                and watched in (self._address_editor, self._address_editor.parentWidget())
                and event.type() in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress)
                and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)):
            if event.type() == QEvent.Type.ShortcutOverride:
                event.accept()
            else:
                self._open_address(self._address_editor.text())
            return True
        return super().eventFilter(watched, event)

    def _open_address(self, text: str) -> None:
        path = Path(text.strip().strip('"')).expanduser()
        if not path.is_absolute():
            path = Path(self.directory().absolutePath()) / path
        if path.is_dir():
            self.setDirectory(str(path))
            self._sync_address(self.directory().absolutePath())
        elif path.is_file():
            self.setDirectory(str(path.parent))
            self.selectFile(str(path))
            filename = self.findChild(QLineEdit, "fileNameEdit")
            if filename is not None:
                filename.setText(path.name)
            self._sync_address(self.directory().absolutePath())
