"""Поле ввода сообщения с кнопками и плашками вложений."""

from __future__ import annotations

import math

from PySide6.QtCore import QMimeData, QSize, Qt, Signal
from PySide6.QtGui import QAction, QImage
from PySide6.QtWidgets import QComboBox, QFrame, QHBoxLayout, QLabel, QMenu, QPushButton, QSizePolicy, QTextEdit, QToolButton, QVBoxLayout, QWidget

from . import theme
from .widgets import Chip, FlowLayout, PopupComboBox, delete_children

MAX_INPUT_HEIGHT = 240
# Сколько ширины в поле выбора занимает не текст: отступы из стиля и запас до стрелки.
COMBO_PADDING = 18
COMBO_SLACK = 10
# Отступы подписи кнопки из стиля.
TOOL_BUTTON_PADDING = 16


def max_input_height() -> int:
    return theme.px(MAX_INPUT_HEIGHT)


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
        limit = max_input_height()
        self.setFixedHeight(min(height, limit))
        policy = Qt.ScrollBarPolicy.ScrollBarAsNeeded if height > limit else Qt.ScrollBarPolicy.ScrollBarAlwaysOff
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
    strong_toggled = Signal(bool)
    compress_clicked = Signal()
    clear_clicked = Signal()
    thinking_changed = Signal(str)
    approval_changed = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("composer")
        self.setProperty("dragging", False)
        self.setMaximumWidth(theme.px(780))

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
        self.plus_button = self._tool_button("")
        self.plus_button.setFixedWidth(34)
        self.plus_button.setToolTip("Действия: файл, папка, сжатие, очистка")
        self.plus_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(self.plus_button)
        for title, signal in (
            ("Прикрепить файл", self.attach_clicked),
            ("Подключить папку", self.folder_clicked),
            (None, None),
            ("Сжать историю", self.compress_clicked),
            ("Очистить чат", self.clear_clicked),
        ):
            if title is None:
                menu.addSeparator()
                continue
            action = QAction(title, menu)
            action.triggered.connect(lambda _checked=False, target=signal: target.emit())
            menu.addAction(action)
        self.plus_button.setMenu(menu)
        actions.addWidget(self.plus_button)

        self.strong_button = self._tool_button("Усиленная")
        self.strong_button.setToolTip("Переключить чат на усиленный профиль модели")
        self.strong_button.setCheckable(True)
        self.strong_button.toggled.connect(self.strong_toggled)
        actions.addWidget(self.strong_button)

        self.thinking_combo = PopupComboBox()
        self.thinking_combo.setToolTip("Уровень мышления для этого чата")
        self.thinking_combo.setFixedWidth(92)
        for label, value in (("Авто", ""), ("Low", "low"), ("Medium", "medium"), ("High", "high")):
            self.thinking_combo.addItem(label, value)
        self.thinking_combo.currentIndexChanged.connect(
            lambda _index: self.thinking_changed.emit(self.thinking_combo.currentData())
        )
        actions.addWidget(self.thinking_combo)

        self.approval_combo = PopupComboBox()
        self.approval_combo.setToolTip("Подтверждение действий агента для этого чата")
        self.approval_combo.setFixedWidth(112)
        for label, value in (("Всегда", "ask"), ("При риске", "ask_when_needed"), ("Нет", "never")):
            self.approval_combo.addItem(label, value)
        self.approval_combo.currentIndexChanged.connect(
            lambda _index: self.approval_changed.emit(self.approval_combo.currentData())
        )
        actions.addWidget(self.approval_combo)
        actions.addStretch(1)
        self.estimate_label = QLabel()
        self.estimate_label.setObjectName("requestEstimate")
        actions.addWidget(self.estimate_label)
        self.send_button = QPushButton()
        self.send_button.setObjectName("sendButton")
        self.send_button.setFixedSize(theme.px(32), theme.px(32))
        self.send_button.setIconSize(QSize(theme.px(16), theme.px(16)))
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
        self.plus_button.setIcon(theme.icon("add", theme.colors()["muted"]))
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

    def set_strong(self, strong: bool) -> None:
        self.strong_button.blockSignals(True)
        self.strong_button.setChecked(strong)
        self.strong_button.blockSignals(False)

    def insert_action_widget(self, index: int, widget: QWidget) -> None:
        actions = self.layout().itemAt(self.layout().count() - 1).layout()
        actions.insertWidget(index, widget)

    def set_chat_controls(self, thinking: str, approval: str) -> None:
        for combo, value in ((self.thinking_combo, thinking), (self.approval_combo, approval)):
            index = combo.findData(value)
            combo.blockSignals(True)
            combo.setCurrentIndex(max(0, index))
            combo.blockSignals(False)

    def set_estimate(self, text: str) -> None:
        self.estimate_label.setText(text)
        self.estimate_label.setToolTip(text)
