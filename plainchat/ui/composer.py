"""Поле ввода сообщения с кнопками и плашками вложений."""

from __future__ import annotations

import math

from PySide6.QtCore import QMimeData, QSize, Qt, Signal
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QFrame, QHBoxLayout, QPushButton, QSizePolicy, QTextEdit, QToolButton, QVBoxLayout, QWidget

from . import theme
from .widgets import Chip, FlowLayout, delete_children

MAX_INPUT_HEIGHT = 240


class InputEdit(QTextEdit):
    """Многострочное поле. Enter отправляет, Shift+Enter переносит строку."""

    submitted = Signal()
    files_pasted = Signal(list)
    image_pasted = Signal(QImage)

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("input")
        self.setAcceptRichText(False)
        # Перетаскивание обрабатывает главное окно: туда можно бросать и файлы, и папки.
        self.setAcceptDrops(False)
        self.setPlaceholderText("Сообщение")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setTabChangesFocus(True)
        self.document().setDocumentMargin(2)
        self.setViewportMargins(6, 0, 0, 0)
        self.textChanged.connect(self.fit_height)
        self.document().documentLayout().documentSizeChanged.connect(self.fit_height)
        self.fit_height()

    def fit_height(self) -> None:
        height = math.ceil(self.document().size().height())
        self.setFixedHeight(min(height, MAX_INPUT_HEIGHT))
        policy = Qt.ScrollBarPolicy.ScrollBarAsNeeded if height > MAX_INPUT_HEIGHT else Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        self.setVerticalScrollBarPolicy(policy)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            self.submitted.emit()
            return
        super().keyPressEvent(event)

    def canInsertFromMimeData(self, source: QMimeData) -> bool:
        return source.hasUrls() or source.hasImage() or source.hasText()

    def insertFromMimeData(self, source: QMimeData) -> None:
        # Файлы из проводника вкладываем, снимок экрана тоже, остальное вставляем обычным текстом.
        paths = [url.toLocalFile() for url in source.urls() if url.isLocalFile()]
        if paths:
            self.files_pasted.emit(paths)
        elif source.hasText() and source.text().strip():
            self.insertPlainText(source.text())
        elif source.hasImage():
            self.image_pasted.emit(QImage(source.imageData()))


class Composer(QFrame):
    enter_pressed = Signal()
    send_clicked = Signal()
    attach_clicked = Signal()
    folder_clicked = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("composer")
        self.setProperty("dragging", False)
        self.setMaximumWidth(780)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 8, 8, 8)
        layout.setSpacing(5)

        self.context = QWidget()
        self.context_layout = FlowLayout(self.context)
        self.context_layout.setContentsMargins(6, 0, 0, 0)
        self.context.setVisible(False)
        layout.addWidget(self.context)

        self.editor = InputEdit()
        self.editor.submitted.connect(self.enter_pressed)
        layout.addWidget(self.editor)

        actions = QHBoxLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(2)
        self.attach_button = self._tool_button("Файл")
        self.attach_button.clicked.connect(self.attach_clicked)
        self.folder_button = self._tool_button("Папка")
        self.folder_button.clicked.connect(self.folder_clicked)
        actions.addWidget(self.attach_button)
        actions.addWidget(self.folder_button)
        actions.addStretch(1)
        self.send_button = QPushButton()
        self.send_button.setObjectName("sendButton")
        self.send_button.setFixedSize(32, 32)
        self.send_button.setIconSize(QSize(16, 16))
        self.send_button.clicked.connect(self.send_clicked)
        actions.addWidget(self.send_button)
        layout.addLayout(actions)

        self._streaming = False
        self.apply_icons()

    @staticmethod
    def _tool_button(text: str) -> QToolButton:
        button = QToolButton()
        button.setObjectName("toolButton")
        button.setText(text)
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        return button

    def apply_icons(self) -> None:
        muted = theme.colors()["muted"]
        self.attach_button.setIcon(theme.icon("attach", muted))
        self.folder_button.setIcon(theme.icon("folder", muted))
        self._apply_send_icon()

    def _apply_send_icon(self) -> None:
        c = theme.colors()
        color = c["accent_text"] if self.send_button.isEnabled() else c["muted"]
        self.send_button.setIcon(theme.icon("stop" if self._streaming else "send", color))
        label = "Остановить" if self._streaming else "Отправить"
        self.send_button.setToolTip(label)
        self.send_button.setAccessibleName(label)

    def set_send_state(self, *, streaming: bool, can_send: bool) -> None:
        self._streaming = streaming
        self.send_button.setEnabled(streaming or can_send)
        self._apply_send_icon()

    def set_chips(self, chips: list[Chip]) -> None:
        delete_children(self.context_layout)
        for chip in chips:
            self.context_layout.addWidget(chip)
        self.context.setVisible(bool(chips))

    def set_dragging(self, dragging: bool) -> None:
        self.setProperty("dragging", dragging)
        self.style().unpolish(self)
        self.style().polish(self)
