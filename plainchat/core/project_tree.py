from __future__ import annotations

import os

import shiboken6
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

PATH_ROLE = Qt.ItemDataRole.UserRole
ROOT_ROLE = Qt.ItemDataRole.UserRole + 1
REL_ROLE = Qt.ItemDataRole.UserRole + 2
DIR_ROLE = Qt.ItemDataRole.UserRole + 3


class ProjectTree(QFrame):
    selection_changed = Signal(list)
    expand_requested = Signal(object, str, str)
    auto_select_requested = Signal()
    clear_requested = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("projectTree")
        self._selected: set[str] = set()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(4)

        actions = QHBoxLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(4)
        self.auto_button = QPushButton("Выбрать важные")
        self.auto_button.setObjectName("projectAction")
        self.auto_button.setToolTip(
            "Отметить манифесты, сборку, код, ресурсы и README в пределах бюджета контекста"
        )
        self.auto_button.clicked.connect(self.auto_select_requested.emit)
        actions.addWidget(self.auto_button)
        self.clear_button = QPushButton("Снять")
        self.clear_button.setObjectName("projectAction")
        self.clear_button.setToolTip("Снять выбор со всех файлов")
        self.clear_button.clicked.connect(self.clear_requested.emit)
        actions.addWidget(self.clear_button)
        actions.addStretch(1)
        layout.addLayout(actions)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Файлы проекта", "tok"])
        self.tree.setIndentation(12)
        self.tree.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        header = self.tree.header()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        self.tree.setColumnWidth(1, 48)
        self.tree.itemExpanded.connect(self._expanded)
        self.tree.itemChanged.connect(self._changed)
        layout.addWidget(self.tree)

    @staticmethod
    def _dummy(item: QTreeWidgetItem) -> None:
        item.addChild(QTreeWidgetItem(["Загрузка…", ""]))

    def set_roots(self, roots: list[str], selected: list[str]) -> None:
        self.tree.blockSignals(True)
        self.tree.clear()
        for root in roots:
            item = QTreeWidgetItem([os.path.basename(root) or root, ""])
            item.setData(0, ROOT_ROLE, root)
            item.setData(0, REL_ROLE, "")
            item.setData(0, DIR_ROLE, True)
            item.setToolTip(0, root)
            self.tree.addTopLevelItem(item)
            self._dummy(item)
        self.tree.blockSignals(False)
        self._selected = set(selected)
        for row in range(self.tree.topLevelItemCount()):
            self.tree.expandItem(self.tree.topLevelItem(row))

    def set_selected(self, selected: list[str]) -> None:
        self._selected = set(selected)
        self.tree.blockSignals(True)

        def visit(item: QTreeWidgetItem) -> None:
            path = item.data(0, PATH_ROLE)
            if path and not item.data(0, DIR_ROLE):
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(
                    0,
                    Qt.CheckState.Checked
                    if path in self._selected
                    else Qt.CheckState.Unchecked,
                )
            for row in range(item.childCount()):
                visit(item.child(row))

        for row in range(self.tree.topLevelItemCount()):
            visit(self.tree.topLevelItem(row))
        self.tree.blockSignals(False)

    def _expanded(self, item: QTreeWidgetItem) -> None:
        if item.childCount() == 1 and not item.child(0).data(0, PATH_ROLE):
            self.expand_requested.emit(
                item,
                item.data(0, ROOT_ROLE),
                item.data(0, REL_ROLE),
            )

    def populate(self, item: QTreeWidgetItem, entries: list[dict]) -> None:
        if not shiboken6.isValid(item):
            return
        self.tree.blockSignals(True)
        item.takeChildren()
        for entry in entries:
            child = QTreeWidgetItem([
                entry["name"],
                f"~{entry['tokens'] / 1000:.1f}k" if not entry["isDir"] else "",
            ])
            child.setData(0, PATH_ROLE, entry["path"])
            child.setData(0, ROOT_ROLE, item.data(0, ROOT_ROLE))
            child.setData(0, REL_ROLE, entry["relative"])
            child.setData(0, DIR_ROLE, entry["isDir"])
            child.setToolTip(0, entry["path"])
            item.addChild(child)
            if entry["isDir"]:
                self._dummy(child)
            else:
                child.setFlags(child.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                child.setCheckState(
                    0,
                    Qt.CheckState.Checked
                    if entry["path"] in self._selected
                    else Qt.CheckState.Unchecked,
                )
        self.tree.blockSignals(False)

    def _changed(self, item: QTreeWidgetItem, _column: int) -> None:
        path = item.data(0, PATH_ROLE)
        if not path or item.data(0, DIR_ROLE):
            return
        if item.checkState(0) == Qt.CheckState.Checked:
            self._selected.add(path)
        else:
            self._selected.discard(path)
        self.selection_changed.emit(self.selected_paths())

    def selected_paths(self) -> list[str]:
        return sorted(self._selected)
