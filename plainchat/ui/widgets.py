"""Небольшие общие элементы интерфейса."""

from __future__ import annotations

import math
from collections.abc import Callable

from PySide6.QtCore import QPoint, QRect, QSize, Qt, QUrl
from PySide6.QtGui import QCursor, QDesktopServices, QFont, QGuiApplication, QPixmap, QTextDocument, QTextOption
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLayoutItem,
    QSizePolicy,
    QTextBrowser,
    QToolButton,
    QToolTip,
    QWidget,
)

from plainchat.core.markdown_render import render_markdown

from . import theme

SAFE_LINK_SCHEMES = {"http", "https", "mailto"}


class PopupComboBox(QComboBox):
    """Комбо, чей список не выходит за границы окна приложения."""

    def showPopup(self) -> None:
        super().showPopup()
        popup = self.view().window()
        window = self.window()
        bounds = QRect(window.mapToGlobal(QPoint(0, 0)), window.size())
        geometry = popup.frameGeometry()
        x = min(max(geometry.x(), bounds.left() + 4), bounds.right() - geometry.width() - 4)
        y = geometry.y()
        if y + geometry.height() > bounds.bottom() - 4:
            y = self.mapToGlobal(self.rect().topLeft()).y() - geometry.height() - 4
        y = max(y, bounds.top() + 4)
        popup.move(x, y)


class ElidedLabel(QLabel):
    """Подпись, которая обрезает длинный текст многоточием."""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self._full_text = ""
        self.set_full_text(text)

    def set_full_text(self, text: str) -> None:
        self._full_text = text
        self._apply_elide()
        self.updateGeometry()

    def full_text(self) -> str:
        return self._full_text

    def sizeHint(self) -> QSize:
        return QSize(self.fontMetrics().horizontalAdvance(self._full_text) + 2, super().sizeHint().height())

    def minimumSizeHint(self) -> QSize:
        return QSize(0, super().minimumSizeHint().height())

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._apply_elide()

    def _apply_elide(self) -> None:
        elided = self.fontMetrics().elidedText(self._full_text, Qt.TextElideMode.ElideRight, self.width())
        if elided != self.text():
            self.setText(elided)


class Chip(QFrame):
    """Плашка вложения или папки с кнопкой удаления."""

    MAX_WIDTH = 280

    def __init__(
        self,
        label: str,
        *,
        tooltip: str = "",
        variant: str = "",
        on_remove: Callable[[], None] | None = None,
        thumbnail: QPixmap | None = None,
    ) -> None:
        super().__init__()
        self.setObjectName("chip")
        self.setProperty("variant", variant)
        self.setToolTip(tooltip or label)
        self.setMaximumWidth(self.MAX_WIDTH)
        self.setFixedHeight(28)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 0, 4 if on_remove else 8, 0)
        layout.setSpacing(6)
        if thumbnail is not None:
            image = QLabel()
            image.setPixmap(
                thumbnail.scaled(
                    20,
                    20,
                    Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    Qt.TransformationMode.SmoothTransformation,
                ).copy(0, 0, 20, 20)
            )
            layout.addWidget(image)
        self.label = ElidedLabel(label)
        self.label.setObjectName("chipLabel")
        layout.addWidget(self.label, 1)
        if on_remove:
            remove = QToolButton()
            remove.setObjectName("chipRemove")
            remove.setIcon(theme.icon("close", theme.colors()["muted"], 12))
            remove.setFixedSize(18, 18)
            remove.setToolTip("Убрать")
            remove.setAccessibleName(f"Убрать: {label}")
            remove.clicked.connect(lambda: on_remove())
            layout.addWidget(remove)


class FlowLayout(QLayout):
    """Раскладка в строку с переносом: стандартной такой в Qt нет."""

    def __init__(self, parent: QWidget | None = None, spacing: int = 5) -> None:
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self._gap = spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item: QLayoutItem) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int) -> QLayoutItem | None:
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self) -> Qt.Orientation:
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        margins = self.contentsMargins()
        return self._arrange(QRect(0, 0, width, 0).marginsRemoved(margins), apply=False) + margins.top() + margins.bottom()

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._arrange(rect.marginsRemoved(self.contentsMargins()), apply=True)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size = QSize(0, 0)
        for item in self._items:
            size = size.expandedTo(QSize(0, item.minimumSize().height()))
        return size

    def _arrange(self, rect: QRect, *, apply: bool) -> int:
        x, y, row_height = rect.x(), rect.y(), 0
        for item in self._items:
            hint = item.sizeHint()
            width = min(hint.width(), rect.width())
            if x + width > rect.right() + 1 and row_height > 0:
                x = rect.x()
                y += row_height + self._gap
                row_height = 0
            if apply:
                item.setGeometry(QRect(QPoint(x, y), QSize(width, hint.height())))
            x += width + self._gap
            row_height = max(row_height, hint.height())
        return y + row_height - rect.y()


class MarkdownView(QTextBrowser):
    """Текст ответа модели. Высота подстраивается под содержимое, прокрутка у всего чата общая."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("markdown")
        font = QFont(self.font())
        font.setPointSizeF(theme.chat_font_size())
        self.setFont(font)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setOpenLinks(False)
        self.setAcceptDrops(False)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.document().setDocumentMargin(0)
        self.document().setIndentWidth(18)
        self.document().setDefaultStyleSheet(theme.document_css())
        self.document().documentLayout().documentSizeChanged.connect(self._fit_height)
        self.anchorClicked.connect(self._open_link)
        self._code_blocks: list[str] = []

    def set_markdown(self, text: str) -> None:
        rendered = render_markdown(text)
        self._code_blocks = rendered.code_blocks
        self.setHtml(rendered.html)

    def loadResource(self, _type: int, _name: QUrl):  # noqa: N802
        # Ничего не подгружаем по адресам из ответа модели: ни файлы, ни сеть.
        return None

    def wheelEvent(self, event) -> None:
        event.ignore()

    def _fit_height(self) -> None:
        self.setFixedHeight(max(1, math.ceil(self.document().size().height())))

    def _open_link(self, url: QUrl) -> None:
        if url.scheme() == "copy":
            number = int(url.path())
            if 0 <= number < len(self._code_blocks):
                QGuiApplication.clipboard().setText(self._code_blocks[number])
                QToolTip.showText(QCursor.pos(), "Скопировано")
        elif url.scheme() in SAFE_LINK_SCHEMES:
            QDesktopServices.openUrl(url)


class BubbleText(QTextBrowser):
    """Текст сообщения пользователя: облачко по ширине текста."""

    PADDING = 10

    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("bubble")
        font = QFont(self.font())
        font.setPointSizeF(theme.chat_font_size())
        self.setFont(font)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setOpenLinks(False)
        self.setAcceptDrops(False)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.document().setDocumentMargin(self.PADDING)
        self.setPlainText(text)
        self._text = text

    def fit(self, max_width: int) -> None:
        measure = QTextDocument()
        measure.setDefaultFont(self.font())
        measure.setDocumentMargin(self.PADDING)
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        measure.setDefaultTextOption(option)
        measure.setPlainText(self._text)
        width = min(math.ceil(measure.idealWidth()) + 2, max_width)
        measure.setTextWidth(width)
        self.resize(width, math.ceil(measure.size().height()))

    def wheelEvent(self, event) -> None:
        event.ignore()


def delete_children(layout: QLayout, start: int = 0) -> None:
    """Убирает элементы из раскладки. Удаление отложенное, поэтому его можно вызвать из их же сигналов."""
    while (item := layout.takeAt(start)) is not None:
        widget = item.widget()
        if widget is not None:
            widget.hide()
            widget.deleteLater()
