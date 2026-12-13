"""Лента сообщений."""

from __future__ import annotations

import base64
from collections.abc import Callable
from typing import Any

import shiboken6
from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QGuiApplication, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import theme
from .widgets import BubbleText, Chip, MarkdownView, delete_children

COLUMN_WIDTH = 780
STICK_TO_BOTTOM_PIXELS = 80
TOOL_MARKS = {"running": "…", "error": "✕", "done": "✓"}


def pixmap_from_data_url(data_url: str) -> QPixmap:
    pixmap = QPixmap()
    pixmap.loadFromData(base64.b64decode(data_url.split(",", 1)[1]))
    return pixmap


class UserMessage(QWidget):
    """Сообщение пользователя справа. Раскладка ручная, чтобы облачко могло сжиматься вместе с окном."""

    GAP = 6

    def __init__(self, message: dict[str, Any]) -> None:
        super().__init__()
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.attachments: list[QWidget] = []
        for attachment in message.get("attachments") or []:
            if attachment["kind"] == "image":
                image = QLabel(self)
                image.setObjectName("messageImage")
                image.setToolTip(attachment["name"])
                pixmap = pixmap_from_data_url(attachment["dataUrl"])
                # Большие картинки уменьшаем, маленькие оставляем как есть.
                if pixmap.width() > 260 or pixmap.height() > 200:
                    pixmap = pixmap.scaled(
                        260,
                        200,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                image.setPixmap(pixmap)
                image.adjustSize()
                self.attachments.append(image)
            else:
                chip = Chip(attachment["name"])
                chip.setParent(self)
                chip.resize(min(chip.sizeHint().width(), Chip.MAX_WIDTH), chip.height())
                self.attachments.append(chip)
        self.bubble = BubbleText(message["text"], self) if message.get("text") else None
        self._arrange()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._arrange()

    def _arrange(self) -> None:
        width = max(self.width(), 100)
        max_width = int(width * 0.85)
        y = 0
        row: list[QWidget] = []
        row_width = 0

        def flush_row() -> None:
            nonlocal y, row, row_width
            if not row:
                return
            x = width - row_width
            height = max(item.height() for item in row)
            for item in row:
                item.move(x, y + height - item.height())
                x += item.width() + self.GAP
            y += height + self.GAP
            row = []
            row_width = 0

        for item in self.attachments:
            needed = item.width() + (self.GAP if row else 0)
            if row and row_width + needed > width:
                flush_row()
                needed = item.width()
            row.append(item)
            row_width += needed
        flush_row()

        if self.bubble is not None:
            self.bubble.fit(max_width)
            self.bubble.move(width - self.bubble.width(), y)
            y += self.bubble.height()
        else:
            y = max(0, y - self.GAP)
        self.setFixedHeight(y)


class AssistantMessage(QWidget):
    """Ответ модели. Обновляется по мере поступления текста."""

    def __init__(
        self,
        message: dict[str, Any],
        on_retry: Callable[[], None],
        on_continue: Callable[[], None] | None = None,
    ) -> None:
        super().__init__()
        self.message = message
        self._shown_text: str | None = None
        self._shown_tools: list[tuple[str, str, str]] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self.tool_log = QWidget()
        self.tool_layout = QVBoxLayout(self.tool_log)
        self.tool_layout.setContentsMargins(0, 0, 0, 0)
        self.tool_layout.setSpacing(1)
        layout.addWidget(self.tool_log)

        self.view = MarkdownView()
        layout.addWidget(self.view)

        self.thinking = QLabel("Думает…")
        self.thinking.setObjectName("thinking")
        layout.addWidget(self.thinking)

        self.note = QLabel()
        self.note.setObjectName("messageNote")
        self.note.setWordWrap(True)
        layout.addWidget(self.note)

        self.error = QLabel()
        self.error.setObjectName("messageError")
        self.error.setWordWrap(True)
        self.error.setTextFormat(Qt.TextFormat.PlainText)
        self.error.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.error)

        self.actions = QWidget()
        actions = QHBoxLayout(self.actions)
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(2)
        self.copy_button = self._action_button("Копировать")
        self.copy_button.clicked.connect(self._copy)
        self.retry_button = self._action_button("Повторить")
        self.retry_button.clicked.connect(lambda: on_retry())
        self.continue_button = self._action_button("Продолжить")
        self.continue_button.clicked.connect(lambda: on_continue and on_continue())
        actions.addWidget(self.copy_button)
        actions.addWidget(self.retry_button)
        actions.addWidget(self.continue_button)
        actions.addStretch(1)
        layout.addWidget(self.actions)

    @staticmethod
    def _action_button(text: str) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName("messageAction")
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setAutoDefault(False)
        return button

    def refresh(self, is_last: bool) -> None:
        message = self.message
        text = message.get("text") or ""
        tools = message.get("tools") or []
        pending = bool(message.get("pending"))

        signature = [(tool["label"], tool["status"], tool.get("detail") or "") for tool in tools]
        if signature != self._shown_tools:
            self._shown_tools = signature
            delete_children(self.tool_layout)
            for tool in tools:
                container = QWidget()
                tool_layout = QVBoxLayout(container)
                tool_layout.setContentsMargins(0, 0, 0, 0)
                tool_layout.setSpacing(1)
                label = f"{TOOL_MARKS.get(tool['status'], '')} {tool['label']}"
                button = QToolButton()
                button.setObjectName("toolLine")
                button.setProperty("status", tool["status"])
                button.setText(f"▸ {label}")
                detail = QLabel(tool.get("detail") or "Нет вывода")
                detail.setObjectName("toolDetail")
                detail.setWordWrap(True)
                detail.setTextFormat(Qt.TextFormat.PlainText)
                detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                detail.hide()

                def toggle(checked: bool, button=button, detail=detail, label=label) -> None:
                    button.setText(f"{'▾' if checked else '▸'} {label}")
                    detail.setVisible(checked)

                button.clicked.connect(toggle)
                tool_layout.addWidget(button)
                tool_layout.addWidget(detail)
                self.tool_layout.addWidget(container)
        self.tool_log.setVisible(bool(tools))

        if text != self._shown_text:
            self._shown_text = text
            self.view.set_markdown(text)
        self.view.setVisible(bool(text))

        self.thinking.setVisible(pending and not text)
        self.note.setText(message.get("note") or "")
        self.note.setVisible(bool(message.get("note")))
        self.error.setText(message.get("error") or "")
        self.error.setVisible(bool(message.get("error")))

        self.copy_button.setVisible(bool(text))
        self.retry_button.setVisible(is_last and not message.get("excludedFromContext"))
        truncated = "упёрлась в лимит длины" in (message.get("note") or "")
        self.continue_button.setVisible(is_last and truncated and not pending)
        self.actions.setVisible(not pending and (bool(text) or is_last))

    def rethemed(self) -> None:
        """Перерисовывает текст с цветами новой темы."""
        from . import theme

        self.view.document().setDefaultStyleSheet(theme.document_css())
        self._shown_text = None
        self.refresh(self.retry_button.isVisibleTo(self.actions))

    def _copy(self) -> None:
        QGuiApplication.clipboard().setText(self.message.get("text") or "")
        self.copy_button.setText("Скопировано")
        QTimer.singleShot(1200, self._reset_copy_label)

    def _reset_copy_label(self) -> None:
        if shiboken6.isValid(self.copy_button):
            self.copy_button.setText("Копировать")


class ChatView(QScrollArea):
    """Прокручиваемая колонка сообщений."""

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("chatScroll")
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setAcceptDrops(False)

        inner = QWidget()
        inner.setObjectName("chatInner")
        outer = QHBoxLayout(inner)
        outer.setContentsMargins(24, 8, 24, 16)
        outer.addStretch(1)
        self.column = QWidget()
        self.column.setMaximumWidth(theme.px(COLUMN_WIDTH))
        self.column.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.column_layout = QVBoxLayout(self.column)
        self.column_layout.setContentsMargins(0, 0, 0, 0)
        self.column_layout.setSpacing(18)
        outer.addWidget(self.column, 100)
        outer.addStretch(1)
        self.setWidget(inner)

        self._assistant_widgets: dict[str, AssistantMessage] = {}
        self._shown_ids: list[str] = []
        # Лента следует за ответом, только если человек не ушёл читать выше.
        self._stick = True
        bar = self.verticalScrollBar()
        bar.valueChanged.connect(self._on_scrolled)
        bar.rangeChanged.connect(self._on_range_changed)

    def minimumSizeHint(self) -> QSize:
        return QSize(200, 100)

    def apply_scale(self) -> None:
        self.column.setMaximumWidth(theme.px(COLUMN_WIDTH))

    def reset(self) -> None:
        delete_children(self.column_layout)
        self._assistant_widgets.clear()
        self._shown_ids = []

    def _on_scrolled(self, value: int) -> None:
        self._stick = self.verticalScrollBar().maximum() - value < STICK_TO_BOTTOM_PIXELS

    def _on_range_changed(self, _minimum: int, maximum: int) -> None:
        if self._stick:
            self.verticalScrollBar().setValue(maximum)

    def show_messages(
        self,
        messages: list[dict[str, Any]],
        on_retry: Callable[[], None],
        on_continue: Callable[[], None] | None = None,
    ) -> None:
        """Показывает сообщения. Совпадающее начало не перестраивается, поэтому длинный чат не тормозит."""
        new_ids = [message["id"] for message in messages]
        keep = 0
        while keep < min(len(self._shown_ids), len(new_ids)) and self._shown_ids[keep] == new_ids[keep]:
            keep += 1

        delete_children(self.column_layout, start=keep)
        for removed in self._shown_ids[keep:]:
            self._assistant_widgets.pop(removed, None)
        for message in messages[keep:]:
            if message["role"] == "user":
                self.column_layout.addWidget(UserMessage(message))
            else:
                widget = AssistantMessage(message, on_retry, on_continue)
                self._assistant_widgets[message["id"]] = widget
                self.column_layout.addWidget(widget)
        self.column_layout.addStretch(1)
        self._shown_ids = new_ids

        for widget in self._assistant_widgets.values():
            widget.refresh(widget.message["id"] == new_ids[-1])
        self._stick = True

    def show_placeholder(
        self, title: str, text: str, button_text: str | None = None, on_click: Callable[[], None] | None = None
    ) -> None:
        delete_children(self.column_layout)
        self._assistant_widgets = {}
        self._shown_ids = []
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setSpacing(8)
        heading = QLabel(title)
        heading.setObjectName("placeholderTitle")
        heading.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(heading)
        body = QLabel(text)
        body.setObjectName("placeholderText")
        body.setAlignment(Qt.AlignmentFlag.AlignCenter)
        body.setWordWrap(True)
        layout.addWidget(body)
        if button_text and on_click:
            button = QPushButton(button_text)
            button.setObjectName("primaryButton")
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda: on_click())
            layout.addWidget(button, 0, Qt.AlignmentFlag.AlignCenter)
        self.column_layout.addStretch(1)
        self.column_layout.addWidget(box)
        self.column_layout.addStretch(1)

    def refresh_message(self, message_id: str, is_last: bool = True) -> None:
        widget = self._assistant_widgets.get(message_id)
        if widget is not None:
            widget.refresh(is_last)

    def rethemed(self) -> None:
        for widget in self._assistant_widgets.values():
            widget.rethemed()

    def assistant_widgets(self) -> list[AssistantMessage]:
        return list(self._assistant_widgets.values())
