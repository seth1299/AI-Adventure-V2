"""A window-local spotlight and screen-driven tutorial controller."""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QKeyEvent, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QAbstractButton, QApplication, QFrame, QHBoxLayout, QLabel, QPushButton,
    QScrollArea, QVBoxLayout, QWidget,
)
from shiboken6 import isValid

from ai_adventure.app.tutorial import TutorialCard, TutorialCatalog, TutorialProgress


_WINDOW_EVENTS = {
    QEvent.Type.Show, QEvent.Type.Hide, QEvent.Type.WindowActivate, QEvent.Type.WindowDeactivate,
}
_GEOMETRY_EVENTS = {
    QEvent.Type.Move, QEvent.Type.Resize, QEvent.Type.LayoutRequest, QEvent.Type.FontChange,
    QEvent.Type.Show, QEvent.Type.Hide, QEvent.Type.ParentChange,
}
_BLOCKED_INPUT = {
    QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease, QEvent.Type.MouseButtonDblClick,
    QEvent.Type.MouseMove, QEvent.Type.Wheel, QEvent.Type.ContextMenu,
    QEvent.Type.KeyPress, QEvent.Type.KeyRelease,
    QEvent.Type.Shortcut, QEvent.Type.TouchBegin, QEvent.Type.TouchUpdate, QEvent.Type.TouchEnd,
    QEvent.Type.DragEnter, QEvent.Type.DragMove, QEvent.Type.Drop,
}


def _plain_label(text: str = "") -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    return label


class _Spotlight(QWidget):
    def __init__(self, host: QWidget) -> None:
        super().__init__(host)
        self.setObjectName("tutorialSpotlight")
        self.setAccessibleName("Interface tutorial")
        self._targets: list[QRect] = []

        self.card = QFrame(self)
        self.card.setObjectName("tutorialCard")
        self.card.setStyleSheet(
            "QFrame#tutorialCard { background-color: palette(window); "
            "border: 1px solid palette(mid); border-radius: 8px; }"
        )
        self.title = _plain_label()
        self.title.setStyleSheet("font-weight: bold;")
        self.description = _plain_label()
        self.description.setAlignment(Qt.AlignmentFlag.AlignTop)

        self.text_scroll_area = QScrollArea()
        self.text_scroll_area.setAccessibleName("Tutorial text")
        self.text_scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.text_scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.text_scroll_area.setWidgetResizable(True)
        self.text_scroll_area.setWidget(self.description)

        self.back = QPushButton("← Back")
        self.back.setAccessibleName("Previous tutorial card")
        self.back.setStyleSheet("QPushButton:disabled { color: palette(mid); }")
        self.forward = QPushButton("Next →")
        self.skip = QPushButton("Skip")
        self.skip.setAccessibleName("Skip tutorial for this visit")
        self.disable = QPushButton("Disable tutorials")
        for button in (self.back, self.forward, self.skip, self.disable):
            button.setAutoDefault(False)

        navigation = QHBoxLayout()
        navigation.addWidget(self.back)
        navigation.addStretch()
        navigation.addWidget(self.forward)
        actions = QHBoxLayout()
        actions.addWidget(self.skip)
        actions.addStretch()
        actions.addWidget(self.disable)
        layout = self._card_layout = QVBoxLayout(self.card)
        layout.setContentsMargins(12, 9, 12, 9)
        layout.setSpacing(5)
        layout.addWidget(self.title)
        layout.addWidget(self.text_scroll_area)
        layout.addLayout(navigation)
        layout.addLayout(actions)
        self.hide()

    def set_card(self, card: TutorialCard) -> None:
        self.title.setText(card.title)
        self.description.setText(card.text)
        self.text_scroll_area.verticalScrollBar().setValue(0)

    def place(self, targets: list[QRect]) -> None:
        host = self.parentWidget()
        if host is None or not targets:
            return
        self.setGeometry(host.rect())
        self._targets = targets
        gap = 8
        bounds = QRect(targets[0])
        for target in targets[1:]:
            bounds = bounds.united(target)

        layout = self._card_layout
        metrics = self.description.fontMetrics()
        preferred_width = max(410, metrics.averageCharWidth() * 36, layout.minimumSize().width())
        width = max(1, min(preferred_width, self.width() - 2 * gap))
        # Size the text independently so longer scripts scroll inside the card.
        scrollbar = self.text_scroll_area.verticalScrollBar()
        previous_scroll = scrollbar.value()
        self.text_scroll_area.setFixedHeight(0)
        layout.invalidate()
        chrome = max(layout.minimumSize().height(), layout.totalHeightForWidth(width))
        body_width = max(1, width - 42)
        body_height = max(metrics.height(), self.description.heightForWidth(body_width))
        self.description.setMinimumHeight(body_height)
        height_limit = self.height() - 2 * gap
        side_space = max(bounds.left(), self.width() - bounds.right()) - 3 * gap
        vertical_space = max(bounds.top(), self.height() - bounds.bottom()) - 3 * gap
        if side_space < width and vertical_space >= chrome + min(body_height, 2 * metrics.lineSpacing()):
            height_limit = min(height_limit, vertical_space)
        self.text_scroll_area.setFixedHeight(max(0, min(body_height, height_limit - chrome)))
        height = min(height_limit, chrome + self.text_scroll_area.height())
        self.card.setFixedSize(width, max(1, height))
        scrollbar.setValue(previous_scroll)

        center = bounds.center()
        positions = (
            QPoint(bounds.right() + 2 * gap, center.y() - height // 2),
            QPoint(bounds.left() - width - 2 * gap, center.y() - height // 2),
            QPoint(center.x() - width // 2, bounds.bottom() + 2 * gap),
            QPoint(center.x() - width // 2, bounds.top() - height - 2 * gap),
            QPoint(gap, gap), QPoint(self.width() - width - gap, gap),
            QPoint(gap, self.height() - height - gap),
            QPoint(self.width() - width - gap, self.height() - height - gap),
        )
        candidates = [
            QRect(
                max(gap, min(pos.x(), self.width() - width - gap)),
                max(gap, min(pos.y(), self.height() - height - gap)),
                width, height,
            )
            for pos in positions
        ]

        def overlap(rect: QRect) -> int:
            intersections = (rect.intersected(target.adjusted(-4, -4, 4, 4)) for target in targets)
            return sum(region.width() * region.height() for region in intersections)

        self.card.move(min(candidates, key=overlap).topLeft())
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        shade = QPainterPath()
        shade.addRect(QRectF(self.rect()))
        outlines = []
        for rect in self._targets:
            outline = QPainterPath()
            outline.addRoundedRect(QRectF(rect.adjusted(-3, -3, 3, 3)), 5, 5)
            outlines.append(outline)
            shade = shade.subtracted(outline)
        painter.fillPath(shade, QColor(0, 0, 0, 155))
        for outline in outlines:
            painter.setPen(QPen(QColor("#352200"), 4))
            painter.drawPath(outline)
            painter.setPen(QPen(QColor("#ffcf6e"), 2))
            painter.drawPath(outline)

    def focus_controls(self) -> list[QWidget]:
        controls: list[QWidget] = [self.back, self.forward, self.skip, self.disable]
        if self.text_scroll_area.verticalScrollBar().maximum() > 0:
            controls.insert(0, self.text_scroll_area)
        return [control for control in controls if control.isEnabled()]


@dataclass
class _Screen:
    topic_id: str
    widget: QWidget
    targets: dict[str, QWidget]

    def card_key(self, card: TutorialCard) -> str:
        return f"{self.topic_id}.{card.id}"

    def target_key(self, target_id: str) -> str:
        return f"{self.topic_id}.{target_id}"


@dataclass
class _Sequence:
    screen: _Screen
    host: QWidget
    overlay: _Spotlight
    cards: list[TutorialCard]
    previous_focus: QWidget | None
    index: int = 0


class TutorialController(QObject):
    def __init__(
        self, catalog: TutorialCatalog, progress: TutorialProgress, parent: QObject
    ) -> None:
        super().__init__(parent)
        self.catalog = catalog
        self.progress = progress
        self._screens: dict[int, _Screen] = {}
        self._waiting: dict[int, None] = {}
        self._sequence: _Sequence | None = None
        self._geometry_sources: set[QWidget] = set()
        self._refresh = QTimer(self)
        self._refresh.setSingleShot(True)
        self._refresh.timeout.connect(self._update)
        app = QApplication.instance()
        if isinstance(app, QApplication):
            app.installEventFilter(self)

    def register(self, topic_id: str, widget: QWidget, **targets: QWidget) -> None:
        """Register an actual screen and its static tutorial anchors."""
        key = id(widget)
        if key in self._screens:
            raise ValueError(f"Tutorial screen registered twice: {topic_id}")
        topic = self.catalog.topics.get(topic_id)
        if topic is None:
            return
        screen = _Screen(topic_id, widget, targets)
        self._screens[key] = screen
        widget.destroyed.connect(partial(self._forget, key))

        taught = {name for card in topic.cards for name in card.targets}
        for target_id in taught & targets.keys():
            target = targets[target_id]
            if isinstance(target, QAbstractButton):
                target.clicked.connect(partial(self._record_use, screen.target_key(target_id)))
        if widget.isVisible():
            self._queue(key)

    def has_unread(self, widget: QWidget) -> bool:
        screen = self._screens.get(id(widget))
        return self.progress.enabled and screen is not None and bool(self._unread(screen))

    def set_enabled(self, enabled: bool) -> None:
        if self.progress.enabled != enabled:
            self.progress.enabled = enabled
            self.progress.save()
        if not enabled:
            self._waiting.clear()
            self._dismiss()

    def _record_use(self, key: str, _checked: bool = False) -> None:
        if key not in self.progress.used_targets:
            self.progress.used_targets.add(key)
            self.progress.save()

    def _forget(self, key: int, *_args) -> None:
        self._screens.pop(key, None)
        self._waiting.pop(key, None)
        if self._sequence and id(self._sequence.screen.widget) == key:
            self._dismiss(restore_focus=False)

    def _queue(self, key: int) -> None:
        if self.progress.enabled:
            self._waiting[key] = None
            self._refresh.start()

    def _unread(self, screen: _Screen) -> list[TutorialCard]:
        topic = self.catalog.topics[screen.topic_id]
        return [
            card for card in topic.cards
            if screen.card_key(card) not in self.progress.seen_cards
            and not all(screen.target_key(name) in self.progress.used_targets for name in card.targets)
        ]

    @staticmethod
    def _target_rects(screen: _Screen, card: TutorialCard, host: QWidget) -> list[QRect]:
        rects = []
        for name in card.targets:
            widget = screen.targets.get(name)
            if widget is None or not isValid(widget) or not widget.isVisible() or widget.window() is not host:
                return []
            rect = QRect(widget.mapTo(host, QPoint()), widget.size())
            ancestor = widget.parentWidget()
            while ancestor is not None and ancestor is not host:
                rect = rect.intersected(QRect(ancestor.mapTo(host, QPoint()), ancestor.size()))
                ancestor = ancestor.parentWidget()
            rect = rect.intersected(host.rect())
            if rect.isEmpty():
                return []
            rects.append(rect)
        return rects

    def _update(self) -> None:
        if not isinstance(QApplication.instance(), QApplication):
            return
        host = QApplication.activeModalWidget() or QApplication.activeWindow()
        sequence = self._sequence
        if sequence is not None:
            widget = sequence.screen.widget
            if not isValid(widget) or not widget.isVisible() or widget.window() is not sequence.host:
                self._dismiss(restore_focus=False)
            elif host is sequence.host:
                self._show_card()
                return
            elif not any(self._screens[key].widget.window() is host for key in self._waiting):
                sequence.overlay.hide()
                return
            else:
                self._dismiss(restore_focus=False)

        if not self.progress.enabled or host is None or not host.isActiveWindow():
            return
        for key in reversed(self._waiting):
            screen = self._screens[key]
            if screen.widget.isVisible() and screen.widget.window() is host:
                break
        else:
            return
        self._waiting.pop(key)
        cards = [card for card in self._unread(screen) if self._target_rects(screen, card, host)]
        if not cards:
            return
        overlay = _Spotlight(host)
        self._sequence = _Sequence(screen, host, overlay, cards, QApplication.focusWidget())
        overlay.back.clicked.connect(lambda: self._move(-1))
        overlay.forward.clicked.connect(lambda: self._move(1))
        overlay.skip.clicked.connect(self._dismiss)
        overlay.disable.clicked.connect(lambda: self.set_enabled(False))
        self._show_card(new_card=True)

    def _show_card(self, *, new_card: bool = False) -> None:
        sequence = self._sequence
        if sequence is None:
            return
        card = sequence.cards[sequence.index]
        rects = self._target_rects(sequence.screen, card, sequence.host)
        if not rects:
            self._move(1)
            return
        overlay = sequence.overlay
        if new_card:
            overlay.set_card(card)
            self._geometry_sources = {sequence.host}
            for name in card.targets:
                widget = sequence.screen.targets[name]
                while widget is not None and widget not in self._geometry_sources:
                    self._geometry_sources.add(widget)
                    widget = widget.parentWidget()
            self._geometry_sources.add(sequence.screen.widget)
        more = self._nearby_card(sequence, 1) is not None
        overlay.forward.setText("Next →" if more else "Done")
        overlay.forward.setAccessibleName("Next tutorial card" if more else "Finish tutorial")
        overlay.back.setEnabled(self._nearby_card(sequence, -1) is not None)

        overlay.place(rects)
        overlay.show()
        overlay.raise_()
        focus = QApplication.focusWidget()
        if focus is None or not overlay.card.isAncestorOf(focus):
            overlay.forward.setFocus(Qt.FocusReason.OtherFocusReason)
        key = sequence.screen.card_key(card)
        if key not in self.progress.seen_cards:
            self.progress.seen_cards.add(key)
            self.progress.save()

    def _nearby_card(self, sequence: _Sequence, direction: int) -> int | None:
        stop = len(sequence.cards) if direction == 1 else -1
        for index in range(sequence.index + direction, stop, direction):
            if self._target_rects(sequence.screen, sequence.cards[index], sequence.host):
                return index
        return None

    def _move(self, direction: int) -> None:
        sequence = self._sequence
        if sequence is None:
            return
        index = self._nearby_card(sequence, direction)
        if index is not None:
            sequence.index = index
            self._show_card(new_card=True)
        elif direction == 1:
            self._dismiss()

    def _dismiss(self, *, restore_focus: bool = True) -> None:
        sequence, self._sequence = self._sequence, None
        self._geometry_sources.clear()
        if sequence is None:
            return
        if isValid(sequence.overlay):
            sequence.overlay.hide()
            sequence.overlay.deleteLater()
        focus = sequence.previous_focus
        if restore_focus and focus is not None and isValid(focus) and focus.isVisible():
            focus.setFocus(Qt.FocusReason.OtherFocusReason)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        event_type = event.type()
        if event_type in {QEvent.Type.Show, QEvent.Type.Hide}:
            key = id(watched)
            if key in self._screens:
                if event_type == QEvent.Type.Show:
                    self._queue(key)
                else:
                    self._waiting.pop(key, None)
                    if self._sequence and self._sequence.screen.widget is watched:
                        self._dismiss(restore_focus=False)
        if self._waiting or self._sequence:
            if event_type in _WINDOW_EVENTS and isinstance(watched, QWidget) and watched.isWindow():
                self._refresh.start()
            elif event_type in _GEOMETRY_EVENTS and watched in self._geometry_sources:
                self._refresh.start()

        sequence = self._sequence
        if sequence is None or not sequence.overlay.isVisible():
            return False
        overlay = sequence.overlay
        if event_type == QEvent.Type.FocusIn and isinstance(watched, QWidget):
            if watched.window() is sequence.host and not overlay.card.isAncestorOf(watched):
                self._refresh.start()
        if event_type not in _BLOCKED_INPUT and event_type != QEvent.Type.ShortcutOverride:
            return False
        widget = watched
        while widget is not None and not isinstance(widget, QWidget):
            widget = widget.parent()
        if widget is None or widget.window() is not sequence.host:
            return False
        if event_type == QEvent.Type.ShortcutOverride:
            event.accept()
            return True
        if event_type == QEvent.Type.KeyPress and isinstance(event, QKeyEvent):
            key = event.key()
            if key == Qt.Key.Key_Escape:
                self._dismiss()
                return True
            if key in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
                controls = overlay.focus_controls()
                if not controls:
                    return True
                backwards = key == Qt.Key.Key_Backtab or bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
                current = controls.index(widget) if widget in controls else (0 if backwards else -1)
                controls[(current + (-1 if backwards else 1)) % len(controls)].setFocus()
                return True
            if key in (Qt.Key.Key_Enter, Qt.Key.Key_Return) and isinstance(widget, QAbstractButton):
                if overlay.card.isAncestorOf(widget):
                    widget.click()
                    return True
        return not overlay.card.isAncestorOf(widget)
