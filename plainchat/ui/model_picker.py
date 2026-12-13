"""Всплывающий список моделей с поиском и избранным."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QEvent, QModelIndex, QPoint, QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QVBoxLayout,
    QWidget,
)

from . import theme

MODEL_ID_ROLE = Qt.ItemDataRole.UserRole
FAVORITE_ROLE = Qt.ItemDataRole.UserRole + 1
CURRENT_ROLE = Qt.ItemDataRole.UserRole + 2
STAR_WIDTH = 32


class ModelDelegate(QStyledItemDelegate):
    """Рисует строку модели со звёздочкой. Виджеты в строках на сотнях моделей заметно тормозили бы."""

    def sizeHint(self, _option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        return QSize(0, 30 if index.data(MODEL_ID_ROLE) else 28)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        c = theme.colors()
        rect = option.rect
        model_id = index.data(MODEL_ID_ROLE)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not model_id:
            painter.setPen(QColor(c["muted"]))
            font = QFont(option.font)
            font.setPointSizeF(font.pointSizeF() - 1)
            painter.setFont(font)
            painter.drawText(
                rect.adjusted(8, 0, -8, -2),
                Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignLeft,
                index.data(Qt.ItemDataRole.DisplayRole),
            )
            painter.restore()
            return

        highlighted = option.state & (QStyle.StateFlag.State_MouseOver | QStyle.StateFlag.State_Selected)
        if highlighted:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(c["hover"]))
            painter.drawRoundedRect(rect, 6, 6)

        font = QFont(option.font)
        font.setBold(bool(index.data(CURRENT_ROLE)))
        painter.setFont(font)
        painter.setPen(QColor(c["text"]))
        text_rect = rect.adjusted(8, 0, -STAR_WIDTH, 0)
        elided = painter.fontMetrics().elidedText(model_id, Qt.TextElideMode.ElideRight, text_rect.width())
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, elided)

        favorite = bool(index.data(FAVORITE_ROLE))
        painter.setFont(theme.icon_font(14))
        painter.setPen(QColor(c["accent"] if favorite else c["muted"]))
        star_rect = QRect(rect.right() - STAR_WIDTH, rect.top(), STAR_WIDTH, rect.height())
        painter.drawText(star_rect, Qt.AlignmentFlag.AlignCenter, theme.GLYPHS["star_filled" if favorite else "star"])
        painter.restore()


class ModelList(QListWidget):
    """Список, где щелчок по звёздочке и по названию означают разное."""

    model_clicked = Signal(str)
    star_clicked = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("modelList")
        self.setItemDelegate(ModelDelegate(self))
        self.setMouseTracking(True)
        self.setUniformItemSizes(False)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.viewport().setAttribute(Qt.WidgetAttribute.WA_Hover)

    def mouseReleaseEvent(self, event) -> None:
        position = event.position().toPoint()
        item = self.itemAt(position)
        model_id = item.data(MODEL_ID_ROLE) if item else None
        if model_id and event.button() == Qt.MouseButton.LeftButton:
            if position.x() >= self.viewport().width() - STAR_WIDTH:
                self.star_clicked.emit(model_id)
            else:
                self.model_clicked.emit(model_id)
            return
        super().mouseReleaseEvent(event)


class ModelPicker(QFrame):
    model_chosen = Signal(str)
    favorite_toggled = Signal(str)
    show_all_changed = Signal(bool)

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent, Qt.WindowType.Popup)
        self.setObjectName("modelPicker")
        self.setFixedWidth(theme.px(420))
        self.models: list[dict[str, Any]] = []
        self.current: str | None = None
        self.favorites: set[str] = set()
        self.show_all = False
        self.message = ""

        layout = QVBoxLayout(self)
        layout.setContentsMargins(1, 1, 1, 1)
        layout.setSpacing(0)
        self.search = QLineEdit()
        self.search.setObjectName("modelSearch")
        self.search.setPlaceholderText("Поиск модели")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.rebuild)
        self.search.installEventFilter(self)
        layout.addWidget(self.search)

        self.list = ModelList()
        self.list.model_clicked.connect(self.model_chosen)
        self.list.star_clicked.connect(self.favorite_toggled)
        layout.addWidget(self.list, 1)

        self.message_label = QLabel()
        self.message_label.setObjectName("modelMessage")
        self.message_label.setWordWrap(True)
        self.message_label.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.addWidget(self.message_label, 1)

        self.show_all_box = QCheckBox("Показать и нетекстовые модели")
        self.show_all_box.setObjectName("modelShowAll")
        self.show_all_box.toggled.connect(self._on_show_all)
        layout.addWidget(self.show_all_box)

    def set_data(
        self,
        *,
        models: list[dict[str, Any]],
        current: str | None,
        favorites: list[str],
        show_all: bool,
        message: str = "",
    ) -> None:
        self.models = models
        self.current = current
        self.favorites = set(favorites)
        self.show_all = show_all
        self.message = message
        self.show_all_box.blockSignals(True)
        self.show_all_box.setChecked(show_all)
        self.show_all_box.blockSignals(False)
        self.rebuild()

    def open_at(self, anchor: QPoint) -> None:
        self.search.clear()
        self.rebuild()
        window = self.parentWidget().window()
        width = theme.px(420)
        height = min(theme.px(520), max(240, window.height() - 70))
        self.setFixedWidth(width)
        self.setFixedHeight(height)
        window_rect = QRect(window.mapToGlobal(QPoint(0, 0)), window.size())
        x = min(max(anchor.x(), window_rect.left() + 8), window_rect.right() - width - 8)
        y = anchor.y() - height
        if y < window_rect.top() + 8:
            y = window_rect.top() + 8
        self.move(x, y)
        self.show()
        self.search.setFocus()

    def _on_show_all(self, checked: bool) -> None:
        self.show_all = checked
        self.show_all_changed.emit(checked)
        self.rebuild()

    def _visible_models(self) -> list[dict[str, Any]]:
        query = self.search.text().strip().lower()
        return [
            model
            for model in self.models
            if (self.show_all or model["text"] or model["id"] in self.favorites)
            and (not query or query in model["id"].lower())
        ]

    def rebuild(self) -> None:
        self.list.clear()
        message = self.message
        visible = self._visible_models() if not message else []
        if not message and not visible:
            message = "Ничего не найдено." if self.models else "Загрузка моделей…"
        self.message_label.setText(message)
        self.message_label.setVisible(bool(message))
        self.list.setVisible(not message)
        if message:
            return

        favorites = [model for model in visible if model["id"] in self.favorites]
        groups: dict[str, list[dict[str, Any]]] = {}
        if favorites:
            groups["Избранное"] = favorites
        for model in visible:
            if model["id"] not in self.favorites:
                groups.setdefault(model["vendor"], []).append(model)

        for title, models in groups.items():
            header = QListWidgetItem(title)
            header.setFlags(Qt.ItemFlag.NoItemFlags)
            self.list.addItem(header)
            for model in models:
                item = QListWidgetItem(model["id"])
                item.setData(MODEL_ID_ROLE, model["id"])
                item.setData(FAVORITE_ROLE, model["id"] in self.favorites)
                item.setData(CURRENT_ROLE, model["id"] == self.current)
                item.setToolTip(model["id"])
                self.list.addItem(item)

    def visible_ids(self) -> list[str]:
        items = (self.list.item(row) for row in range(self.list.count()))
        return [item.data(MODEL_ID_ROLE) for item in items if item.data(MODEL_ID_ROLE)]

    def _move_selection(self, step: int) -> None:
        count = self.list.count()
        row = self.list.currentRow()
        for _ in range(count):
            row = (row + step) % count
            if self.list.item(row).data(MODEL_ID_ROLE):
                self.list.setCurrentRow(row)
                return

    def eventFilter(self, watched, event) -> bool:
        if watched is self.search and event.type() == QEvent.Type.KeyPress:
            key = event.key()
            if key in (Qt.Key.Key_Down, Qt.Key.Key_Up) and self.list.count():
                self._move_selection(1 if key == Qt.Key.Key_Down else -1)
                return True
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                item = self.list.currentItem()
                ids = self.visible_ids()
                if item and item.data(MODEL_ID_ROLE):
                    self.model_chosen.emit(item.data(MODEL_ID_ROLE))
                elif len(ids) == 1:
                    self.model_chosen.emit(ids[0])
                return True
            if key == Qt.Key.Key_Escape:
                self.hide()
                return True
        return super().eventFilter(watched, event)
