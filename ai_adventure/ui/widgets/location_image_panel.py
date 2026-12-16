"""A docked or hover-revealed location preview for the Conversation screen."""

from PySide6.QtCore import QEvent, QPoint, QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QCheckBox, QFrame, QHBoxLayout, QPushButton, QVBoxLayout, QWidget

from ai_adventure.ui.primitives import ClickableImageLabel


class LocationImagePanel(QWidget):
    """Keep only a small handle in the layout when the preview is unpinned."""

    mode_changed = Signal(str)
    HIDE_DELAY_MS = 3000

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._overlay_parent = parent
        self._image_identity: str | None = None
        self._mode = "auto"
        self._preview_pending = False
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.setInterval(self.HIDE_DELAY_MS)
        self._hide_timer.timeout.connect(self._hide_if_idle)

        self.reveal_button = QPushButton("Location image")
        self.reveal_button.setToolTip(
            "Hover to preview, or click to show or hide the location image. "
            "It also closes three seconds after the pointer leaves."
        )
        self.reveal_button.clicked.connect(self._toggle_preview)
        self.pin_checkbox = QCheckBox("Keep visible")
        self.pin_checkbox.setToolTip("Reserve space for the image instead of auto-hiding it.")
        self.pin_checkbox.toggled.connect(lambda checked: self._change_mode("pinned" if checked else "auto"))
        self.hide_checkbox = QCheckBox("Keep invisible")
        self.hide_checkbox.setToolTip("Keep the location preview hidden, even when entering a new location.")
        self.hide_checkbox.toggled.connect(lambda checked: self._change_mode("hidden" if checked else "auto"))
        self.handle = QWidget(self)
        handle_layout = QHBoxLayout(self.handle)
        handle_layout.setContentsMargins(0, 0, 0, 0)
        handle_layout.addWidget(self.reveal_button)
        handle_layout.addWidget(self.pin_checkbox)
        handle_layout.addWidget(self.hide_checkbox)

        self.content = QFrame(parent)
        self.content.setObjectName("storyLocationImagePanel")
        self.content.setFrameShape(QFrame.Shape.StyledPanel)
        self.content.setAutoFillBackground(True)
        image_layout = QVBoxLayout(self.content)
        image_layout.setContentsMargins(4, 4, 4, 4)
        self.image_label = ClickableImageLabel(self.content)
        self.image_label.setObjectName("storyCurrentLocationImage")
        self.image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image_label.setStyleSheet(
            "background: rgba(15, 23, 42, 96); border-radius: 8px; padding: 3px;"
        )
        image_layout.addWidget(self.image_label)
        self.content.hide()

        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(0)
        self._layout.addWidget(self.handle, alignment=Qt.AlignmentFlag.AlignHCenter)
        for widget in (self.handle, self.reveal_button, self.content, self.image_label):
            widget.installEventFilter(self)
        self.hide()

    def set_image_identity(self, identity: str | None) -> None:
        """Reveal a new scene once, without reopening on ordinary refreshes."""
        changed = identity != self._image_identity
        self._image_identity = identity
        if identity is None:
            self._dismiss_preview()
            self.hide()
            return
        if changed and self._mode == "auto":
            self._preview_pending = True
        self.show()
        self._show_pending_preview()
        if self.content.isVisible():
            self._position_overlay()

    def set_mode(self, mode: str) -> None:
        """Restore a saved mode without emitting a preference change."""
        if mode not in ("auto", "pinned", "hidden"):
            mode = "auto"
        with QSignalBlocker(self.pin_checkbox), QSignalBlocker(self.hide_checkbox):
            self.pin_checkbox.setChecked(mode == "pinned")
            self.hide_checkbox.setChecked(mode == "hidden")
        if self._mode == mode:
            return
        was_pinned = self._mode == "pinned"
        self._mode = mode
        self.reveal_button.setEnabled(mode == "auto")
        self._dismiss_preview()
        if mode == "pinned":
            self._layout.addWidget(self.content, alignment=Qt.AlignmentFlag.AlignHCenter)
        elif was_pinned:
            self._layout.removeWidget(self.content)
            self.content.setParent(self._overlay_parent)
        self.updateGeometry()
        self._show_pending_preview()

    def _change_mode(self, mode: str) -> None:
        self.set_mode(mode)
        self.mode_changed.emit(mode)

    def _toggle_preview(self) -> None:
        if self._mode != "auto":
            return
        if self.content.isVisible():
            self._dismiss_preview()
        else:
            self.reveal()

    def _dismiss_preview(self) -> None:
        self._preview_pending = False
        self._hide_timer.stop()
        self.content.hide()

    def _show_pending_preview(self) -> None:
        if self._mode == "pinned" or self._preview_pending:
            self.reveal()

    def reveal(self) -> None:
        """Show the preview without taking keyboard focus from the conversation."""
        if self._image_identity is None or self._mode == "hidden" or not self.isVisible():
            return
        self._preview_pending = False
        self.content.show()
        self._position_overlay()
        self.content.raise_()
        if self._mode == "auto":
            self._hide_timer.start()

    def _position_overlay(self) -> None:
        if self._mode == "pinned":
            return
        self.content.adjustSize()
        anchor = self.handle.mapTo(self._overlay_parent, QPoint(0, self.handle.height()))
        x = anchor.x() + (self.handle.width() - self.content.width()) // 2
        x = max(0, min(x, self._overlay_parent.width() - self.content.width()))
        self.content.move(x, anchor.y())

    def _pointer_inside(self) -> bool:
        position = QCursor.pos()
        return any(
            widget.isVisible() and widget.rect().contains(widget.mapFromGlobal(position))
            for widget in (self.handle, self.content)
        )

    def _hide_if_idle(self) -> None:
        if self._mode == "auto" and not self._pointer_inside():
            self._dismiss_preview()

    def eventFilter(self, watched, event):
        if self._mode == "auto":
            if watched is self.reveal_button and event.type() == QEvent.Type.Enter:
                self.reveal()
            elif self.content.isVisible() and event.type() == QEvent.Type.Leave:
                self._hide_timer.start()
        return super().eventFilter(watched, event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._position_overlay()

    def moveEvent(self, event) -> None:
        super().moveEvent(event)
        self._position_overlay()

    def hideEvent(self, event) -> None:
        self._hide_timer.stop()
        self.content.hide()
        super().hideEvent(event)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        QTimer.singleShot(0, self, self._show_pending_preview)
