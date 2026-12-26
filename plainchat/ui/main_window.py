"""Главное окно: связывает интерфейс, хранилище и запросы к модели."""

from __future__ import annotations

import asyncio
import base64
import concurrent.futures
import json
import os
import threading
import time
import uuid
from collections.abc import Callable, Coroutine
from copy import deepcopy
from dataclasses import dataclass, field
from functools import partial
from typing import Any

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QSize, Qt, QTimer
from PySide6.QtGui import QCloseEvent, QColor, QGuiApplication, QImage, QKeySequence, QPainter, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from plainchat.core.api import DEFAULT_BASE_URL, ApiError, list_models, make_client
from plainchat.core.attachments import from_bytes, process_paths
from plainchat.core.context import build_api_messages, tool_definitions
from plainchat.core.folder_tools import is_inside
from plainchat.core.keyvault import KeyVault
from plainchat.core.store import Store
from plainchat.core.turn import run_turn
from plainchat.core.metering import (
    BudgetError,
    ExpenseTracker,
    Rates,
    TokenLimitExceeded,
    estimate_cost,
    estimate_request,
)
from plainchat.core.net_security import validate_endpoint_url
from plainchat.core.mcp import protect_mcp_servers, runtime_mcp_servers
from plainchat.core.project_files import (
    AUTO_SELECT_MAX_TOKENS,
    load_project_files,
    scan_directory,
    select_relevant_files,
)
from plainchat.core.project_tree import ProjectTree

from . import theme
from .async_runner import AsyncRunner, Bridge
from .chat_view import ChatView, pixmap_from_data_url
from .composer import Composer
from .model_picker import ModelPicker
from .settings_dialog import SettingsDialog
from .voice_window import VoiceWindow
from .widgets import Chip, ElidedLabel

MAX_IMAGE_SIDE = 2048
SHRINK_ABOVE_BYTES = 4 * 1024 * 1024
RENDER_INTERVAL_MS = 60
CHAT_ID_ROLE = Qt.ItemDataRole.UserRole


def shrink_image(data: bytes, extension: str) -> tuple[bytes, str] | None:
    """Большие фото уменьшаем заранее: запрос дешевле, и сервис модели его не отклонит."""
    if extension not in (".png", ".jpg", ".jpeg"):
        return None
    image = QImage.fromData(data)
    if image.isNull():
        return None
    if len(data) <= SHRINK_ABOVE_BYTES and max(image.width(), image.height()) <= MAX_IMAGE_SIDE:
        return None
    if max(image.width(), image.height()) > MAX_IMAGE_SIDE:
        image = image.scaled(
            MAX_IMAGE_SIDE,
            MAX_IMAGE_SIDE,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
    # В JPEG нет прозрачности: кладём картинку на белый фон.
    canvas = QImage(image.size(), QImage.Format.Format_RGB32)
    canvas.fill(QColor("white"))
    painter = QPainter(canvas)
    painter.drawImage(0, 0, image)
    painter.end()
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    canvas.save(buffer, "JPEG", 85)
    return bytes(buffer.data()), "image/jpeg"


def new_id() -> str:
    return str(uuid.uuid4())


def now_ms() -> int:
    return int(time.time() * 1000)


def folder_name(path: str) -> str:
    return os.path.basename(path.rstrip("\\/")) or path


def chat_title(message: dict[str, Any]) -> str:
    attachments = message.get("attachments") or []
    source = message.get("text") or (attachments[0]["name"] if attachments else "Новый чат")
    line = source.strip().splitlines()[0] if source.strip() else "Новый чат"
    return f"{line[:60]}…" if len(line) > 60 else line


@dataclass
class Draft:
    """Неотправленное сообщение. У каждого чата своё."""

    text: str = ""
    attachments: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


@dataclass
class Stream:
    """Идущий ответ модели. Несколько чатов могут отвечать одновременно."""

    chat: dict[str, Any]
    message: dict[str, Any]
    future: concurrent.futures.Future | None = None
    compacting: bool = False
    stop_requested: threading.Event = field(default_factory=threading.Event)


class ChatRow(QWidget):
    """Строка списка чатов с кнопкой удаления при наведении."""

    def __init__(self, title: str, active: bool, on_delete: Callable[[], None]) -> None:
        super().__init__()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 0, 5, 0)
        layout.setSpacing(4)
        self.title_label = ElidedLabel(title)
        self.title_label.setObjectName("chatRowTitle")
        font = self.title_label.font()
        font.setBold(active)
        self.title_label.setFont(font)
        layout.addWidget(self.title_label, 1)
        self.delete_button = QToolButton()
        self.delete_button.setObjectName("chatDelete")
        self.delete_button.setIcon(theme.icon("close", theme.colors()["muted"], 12))
        self.delete_button.setFixedSize(22, 22)
        self.delete_button.setToolTip("Удалить чат")
        self.delete_button.setAccessibleName(f"Удалить чат {title}")
        self.delete_button.clicked.connect(lambda: on_delete())
        self.delete_button.setVisible(False)
        layout.addWidget(self.delete_button)

    def enterEvent(self, event) -> None:
        self.delete_button.setVisible(True)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.delete_button.setVisible(False)
        super().leaveEvent(event)


class MainWindow(QMainWindow):
    def __init__(self, *, store: Store, vault: KeyVault, base_url: str) -> None:
        super().__init__()
        self.store = store
        self.vault = vault
        self.base_url = base_url
        self.runner = AsyncRunner()
        self.bridge = Bridge(self)
        self.client = make_client()

        self.settings = store.get_settings()
        profiles = deepcopy(self.settings.get("profiles") or {})
        basic = profiles.setdefault("basic", {})
        if not basic.get("model") and self.settings.get("model"):
            basic["model"] = self.settings["model"]
        self.settings["profiles"] = profiles
        mcp_servers, migrated = protect_mcp_servers(self.settings.get("mcpServers"), self.vault)
        if migrated:
            self.settings["mcpServers"] = mcp_servers
            self.store.update_settings(mcpServers=mcp_servers)
        self._apply_theme_preferences()
        self.has_keys = {slot: bool(vault.read(slot)) for slot in ("basic", "strong")}
        self.models: dict[str, list[dict[str, Any]]] = {"basic": [], "strong": []}
        self.models_errors: dict[str, str] = {"basic": "", "strong": ""}
        self.voice_window: VoiceWindow | None = None
        self.chat_index = store.list_chats()
        self.chat_cache: dict[str, dict[str, Any]] = {}
        self.drafts: dict[str, Draft] = {}
        self.streams: dict[str, Stream] = {}
        self._closed = False

        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.setInterval(RENDER_INTERVAL_MS)
        self._render_timer.timeout.connect(self._render_active_stream)

        self.setWindowTitle("PlainChat")
        self.setMinimumSize(860, 480)
        self.setAcceptDrops(True)
        self._build_ui()
        self._restore_geometry()

        self.expenses = ExpenseTracker(store.directory / "usage.jsonl")
        self.project_context: dict[str, list[dict]] = {}
        self.context_errors: dict[str, str] = {}
        self.current_tokens = 0

        self.estimate_timer = QTimer(self)
        self.estimate_timer.setSingleShot(True)
        self.estimate_timer.setInterval(200)
        self.estimate_timer.timeout.connect(self._update_estimate)

        QShortcut(QKeySequence("Ctrl+N"), self, activated=self.start_new_chat)
        QGuiApplication.styleHints().colorSchemeChanged.connect(self._on_color_scheme_changed)

        self.chat = self._new_chat()
        self._show_chat(self.chat)
        for slot in ("basic", "strong"):
            if self.has_keys[slot]:
                self._load_models(slot)

    # --- Построение окна ---------------------------------------------------------------------

    def _apply_theme_preferences(self) -> None:
        app = QApplication.instance()
        if app is None:
            return
        theme.apply_theme(
            app,
            self.settings.get("uiFont") or "segoe",
            float(self.settings.get("uiScale", 1.0)),
            float(self.settings.get("chatFontSize", 10.5)),
        )

    def _apply_scaled_sizes(self) -> None:
        self.sidebar.setFixedWidth(theme.px(272))
        self.project_tree.setMinimumHeight(theme.px(180))
        self.composer.setMaximumWidth(theme.px(780))
        self.chat_view.apply_scale()
        self.model_picker.setFixedWidth(theme.px(420))

    def _build_ui(self) -> None:
        root = QWidget()
        self.setCentralWidget(root)
        root_layout = QHBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        sidebar = QFrame()
        self.sidebar = sidebar
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(theme.px(272))
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(0, 0, 0, 0)
        side.setSpacing(0)

        top = QVBoxLayout()
        top.setContentsMargins(10, 8, 10, 8)
        self.new_chat_button = QPushButton("Новый чат")
        self.new_chat_button.setObjectName("newChat")
        self.new_chat_button.clicked.connect(self.start_new_chat)
        top.addWidget(self.new_chat_button)
        side.addLayout(top)

        self.chat_list = QListWidget()
        self.chat_list.setObjectName("chatList")
        self.chat_list.setContentsMargins(6, 0, 6, 0)
        self.chat_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.chat_list.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.chat_list.setViewportMargins(6, 0, 6, 0)
        self.chat_list.itemClicked.connect(self._on_chat_clicked)
        side.addWidget(self.chat_list, 1)

        self.project_tree = ProjectTree()
        self.project_tree.setMinimumHeight(theme.px(180))
        side.addWidget(self.project_tree, 1)

        self.project_tree.selection_changed.connect(self._project_selection)
        self.project_tree.expand_requested.connect(self._project_expand)
        self.project_tree.auto_select_requested.connect(self.auto_select_project_files)
        self.project_tree.clear_requested.connect(self.clear_project_file_selection)

        self.voice_button = QPushButton("Сравнение голосов")
        self.voice_button.setObjectName("openVoice")
        self.voice_button.clicked.connect(self.open_voice_comparison)
        side.addWidget(self.voice_button)

        self.settings_button = QPushButton("Настройки")
        self.settings_button.setObjectName("openSettings")
        self.settings_button.clicked.connect(self.open_settings)
        side.addWidget(self.settings_button)
        root_layout.addWidget(sidebar)

        main = QWidget()
        main.setObjectName("mainArea")
        main_layout = QVBoxLayout(main)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        topbar = QHBoxLayout()
        topbar.setContentsMargins(10, 7, 10, 7)
        self.model_button = QPushButton("Выберите модель")
        self.model_button.setObjectName("modelButton")
        self.model_button.setMaximumWidth(190)
        self.model_button.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.model_button.setIconSize(QSize(12, 12))
        self.model_button.clicked.connect(self.toggle_model_picker)
        topbar.addStretch(1)
        self.stats_label = QLabel()
        self.stats_label.setObjectName("requestEstimate")
        topbar.addWidget(self.stats_label)
        main_layout.addLayout(topbar)

        self.chat_view = ChatView()
        main_layout.addWidget(self.chat_view, 1)

        composer_row = QHBoxLayout()
        composer_row.setContentsMargins(24, 0, 24, 16)
        composer_row.addStretch(1)
        self.composer = Composer()
        self.composer.insert_action_widget(0, self.model_button)
        composer_row.addWidget(self.composer, 100)
        composer_row.addStretch(1)
        main_layout.addLayout(composer_row)
        root_layout.addWidget(main, 1)

        self.composer.enter_pressed.connect(self._on_enter_pressed)
        self.composer.send_clicked.connect(self.submit)
        self.composer.attach_clicked.connect(self.pick_files)
        self.composer.folder_clicked.connect(self.pick_folder)
        self.composer.editor.textChanged.connect(self._update_send_state)
        self.composer.editor.files_pasted.connect(self.attach_paths)
        self.composer.editor.image_pasted.connect(self.attach_image)
        self.composer.strong_toggled.connect(self._strong_toggled)
        self.composer.compress_clicked.connect(self.compress_history)
        self.composer.clear_clicked.connect(self.clear_history)
        self.composer.thinking_changed.connect(self._chat_thinking_changed)
        self.composer.approval_changed.connect(self._chat_approval_changed)

        self.model_picker = ModelPicker(self)
        self.model_picker.model_chosen.connect(self.choose_model)
        self.model_picker.favorite_toggled.connect(self.toggle_favorite)
        self.model_picker.show_all_changed.connect(self._on_show_all_changed)

        self.settings_dialog = SettingsDialog(self)
        self.settings_dialog.save_requested.connect(self._save_settings)

        self._apply_icons()

    def _apply_icons(self) -> None:
        self.new_chat_button.setIcon(theme.icon("add"))
        self.settings_button.setIcon(theme.icon("settings", theme.colors()["muted"]))
        self.model_button.setIcon(theme.icon("chevron", size=12))
        self.composer.apply_icons()

    def _on_color_scheme_changed(self, _scheme: Qt.ColorScheme) -> None:
        self._apply_theme_preferences()
        self._apply_scaled_sizes()
        self._apply_icons()
        self.chat_view.rethemed()
        self._render_chat_list()
        self._render_composer()

    def _restore_geometry(self) -> None:
        saved = self.settings.get("windowGeometry")
        if saved and self.restoreGeometry(QByteArray(base64.b64decode(saved))):
            return
        self.resize(1120, 780)

    # --- Выполнение в фоне -------------------------------------------------------------------

    def _run_async(
        self,
        coroutine: Coroutine[Any, Any, Any],
        on_done: Callable[[Any], None],
        on_error: Callable[[Exception], None],
    ) -> None:
        """Запускает задачу в фоне, а её результат передаёт обратно в поток интерфейса."""

        def finished(future: concurrent.futures.Future) -> None:
            if future.cancelled() or self._closed:
                return
            error = future.exception()
            if error is not None:
                self.bridge.post(partial(on_error, error))
            else:
                self.bridge.post(partial(on_done, future.result()))

        self.runner.submit(coroutine).add_done_callback(finished)

    # --- Чаты --------------------------------------------------------------------------------

    def _new_chat(self) -> dict[str, Any]:
        basic = (self.settings.get("profiles") or {}).get("basic") or {}
        return {
            "id": new_id(),
            "title": "Новый чат",
            "model": basic.get("model") or self.settings.get("model"),
            "profile": "basic",
            "profileModels": {"basic": basic.get("model") or self.settings.get("model")},
            "folders": [],
            "selectedFiles": [],
            "summary": "",
            "messages": [],
            "createdAt": now_ms(),
            "updatedAt": now_ms(),
        }

    def _draft(self, chat_id: str) -> Draft:
        return self.drafts.setdefault(chat_id, Draft())

    def _save_draft_text(self) -> None:
        self._draft(self.chat["id"]).text = self.composer.editor.toPlainText()

    def _show_chat(self, chat: dict[str, Any]) -> None:
        self.chat = chat
        chat.setdefault("profile", "basic")
        chat.setdefault("profileModels", {})
        if chat.get("model"):
            chat["profileModels"].setdefault(chat["profile"], chat["model"])
        chat.setdefault("selectedFiles", [])
        chat.setdefault("summary", "")
        self.composer.editor.setPlainText(self._draft(chat["id"]).text)
        self.project_tree.set_roots(list(chat["folders"]), list(chat["selectedFiles"]))
        self._reload_project_context(chat["id"])
        self._render_all()
        self.composer.editor.setFocus()

    def _on_chat_clicked(self, item: QListWidgetItem) -> None:
        self.open_chat(item.data(CHAT_ID_ROLE))

    def open_chat(self, chat_id: str) -> None:
        self._save_draft_text()
        chat = self.chat_cache.get(chat_id)
        if chat is None:
            chat = self.store.get_chat(chat_id)
            if chat is None:
                return
            # Программу закрыли посреди ответа: помечаем этот ответ как прерванный.
            for message in chat["messages"]:
                if message.get("pending"):
                    message["pending"] = False
                    if not message.get("text"):
                        message["error"] = "Ответ был прерван."
            self.chat_cache[chat_id] = chat
        self._show_chat(chat)

    def start_new_chat(self) -> None:
        self._save_draft_text()
        # Пустой чат не копим: он появится в списке только после первого сообщения.
        self._show_chat(self.chat if not self.chat["messages"] else self._new_chat())

    def _request_delete(self, chat_id: str, title: str) -> None:
        answer = QMessageBox.question(
            self,
            "Удалить чат",
            f"Удалить чат «{title}»? Это действие нельзя отменить.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        stream = self.streams.pop(chat_id, None)
        if stream and stream.future:
            stream.future.cancel()
        self.chat_index = self.store.delete_chat(chat_id)
        self.chat_cache.pop(chat_id, None)
        self.drafts.pop(chat_id, None)
        if self.chat["id"] == chat_id:
            self._show_chat(self._new_chat())
        else:
            self._render_chat_list()

    def _persist(self, chat: dict[str, Any]) -> None:
        chat["updatedAt"] = now_ms()
        self.chat_cache[chat["id"]] = chat
        self.chat_index = self.store.save_chat(chat)
        self._render_chat_list()

    # --- Отрисовка ---------------------------------------------------------------------------

    def _render_all(self) -> None:
        self._render_chat_list()
        self._render_messages()
        self._render_composer()
        self._render_model_button()
        self._render_stats()
        self.estimate_timer.start()

    def _render_chat_list(self) -> None:
        self.chat_list.clear()
        for entry in self.chat_index:
            active = entry["id"] == self.chat["id"]
            item = QListWidgetItem()
            item.setData(CHAT_ID_ROLE, entry["id"])
            item.setSizeHint(QSize(0, 32))
            self.chat_list.addItem(item)
            # Отложенно: кнопка не должна удалять собственную строку прямо из своего сигнала.
            on_delete = partial(QTimer.singleShot, 0, partial(self._request_delete, entry["id"], entry["title"]))
            self.chat_list.setItemWidget(item, ChatRow(entry["title"], active, on_delete))
            if active:
                self.chat_list.setCurrentItem(item)

    def _render_messages(self) -> None:
        if self.chat["messages"]:
            self.chat_view.show_messages(self.chat["messages"], self.retry_last, self.continue_last)
        elif not self.has_keys[self.chat.get("profile", "basic")]:
            self.chat_view.show_placeholder(
                "Добро пожаловать", "Чтобы начать, укажите ключ API активного профиля.", "Указать ключ", self.open_settings
            )
        else:
            self.chat_view.show_placeholder("Новый чат", "Напишите сообщение, прикрепите файл или подключите папку.")

    def _render_active_stream(self) -> None:
        stream = self.streams.get(self.chat["id"])
        if stream:
            self.chat_view.refresh_message(stream.message["id"])

    def _render_composer(self) -> None:
        chat = self.chat
        draft = self._draft(chat["id"])
        chips: list[Chip] = []
        for folder in chat["folders"]:
            chips.append(
                Chip(f"Папка: {folder_name(folder)}", tooltip=folder, variant="folder", on_remove=partial(self._remove_folder, folder))
            )
        for attachment in draft.attachments:
            tooltip = f"{attachment['name']}: обрезан, файл слишком большой" if attachment.get("truncated") else attachment["name"]
            thumbnail = pixmap_from_data_url(attachment["dataUrl"]) if attachment["kind"] == "image" else None
            chips.append(
                Chip(attachment["name"], tooltip=tooltip, thumbnail=thumbnail, on_remove=partial(self._remove_attachment, attachment["id"]))
            )
        for position, error in enumerate(draft.errors):
            chips.append(Chip(error, variant="error", on_remove=partial(self._remove_error, position)))
        self.composer.set_chips(chips)
        self.composer.set_strong(chat.get("profile") == "strong")
        self.composer.set_chat_controls(
            chat.get("reasoningEffort") or "",
            chat.get("agentMode") or self.settings.get("agentMode") or "ask",
        )
        self._update_send_state()

    def _update_send_state(self) -> None:
        chat_id = self.chat["id"]
        can_send = bool(self.composer.editor.toPlainText().strip() or self._draft(chat_id).attachments)
        self.composer.set_send_state(streaming=chat_id in self.streams, can_send=can_send)
        self.estimate_timer.start()

    def _profile(self, chat: dict[str, Any] | None = None) -> dict[str, Any]:
        chat = chat or self.chat
        slot = chat.get("profile", "basic")
        profile = deepcopy((self.settings.get("profiles") or {}).get(slot) or {})
        saved_model = (chat.get("profileModels") or {}).get(slot)
        if saved_model:
            profile["model"] = saved_model
        elif slot == "basic" and chat.get("model"):
            profile["model"] = chat["model"]
        elif not profile.get("model"):
            profile["model"] = self.settings.get("model") if slot == "basic" else ""
        profile["baseUrl"] = (profile.get("baseUrl") or self.base_url or DEFAULT_BASE_URL).rstrip("/")
        return profile

    def _project_expand(self, item: Any, root: str, relative: str) -> None:
        self._run_async(
            asyncio.to_thread(scan_directory, root, relative),
            lambda entries: self.project_tree.populate(item, entries),
            lambda _err: self.project_tree.populate(item, []),
        )

    def _project_selection(self, paths: list[str]) -> None:
        self.chat["selectedFiles"] = paths
        if self.chat["messages"]:
            self._persist(self.chat)
        self._reload_project_context(self.chat["id"])

    def _auto_select_budget(self) -> int:
        limit = int(self.settings.get("maxContextTokens", 60_000))
        if limit <= 0:
            return AUTO_SELECT_MAX_TOKENS
        return max(1_000, min(AUTO_SELECT_MAX_TOKENS, int(limit * 0.7)))

    def auto_select_project_files(
        self, roots: list[str] | None = None, *, notify: bool = True
    ) -> None:
        chat = self.chat
        chat_id = chat["id"]
        roots = list(roots or chat["folders"])
        if not roots:
            if notify:
                QMessageBox.information(self, "Автовыбор файлов", "Сначала подключите папку проекта.")
            return

        def done(paths: list[str]) -> None:
            current = self.chat if self.chat["id"] == chat_id else self.chat_cache.get(chat_id)
            if current is None:
                return
            selected = sorted({*(current.get("selectedFiles") or []), *paths})
            current["selectedFiles"] = selected
            if self.chat["id"] == chat_id:
                self.project_tree.set_selected(selected)
                self.estimate_timer.start()
            if current["messages"]:
                self._persist(current)
            self._reload_project_context(chat_id)
            if notify and not paths:
                QMessageBox.information(
                    self,
                    "Автовыбор файлов",
                    "Подходящие файлы не найдены или не поместились в бюджет контекста.",
                )

        def failed(err: Exception) -> None:
            if notify:
                QMessageBox.warning(self, "Автовыбор файлов", str(err))

        self._run_async(
            asyncio.to_thread(
                select_relevant_files,
                roots,
                max_tokens=self._auto_select_budget(),
            ),
            done,
            failed,
        )

    def clear_project_file_selection(self) -> None:
        self.chat["selectedFiles"] = []
        self.project_tree.set_selected([])
        if self.chat["messages"]:
            self._persist(self.chat)
        self._reload_project_context(self.chat["id"])
        self.estimate_timer.start()

    def _has_selection_under(self, root: str) -> bool:
        root_path = os.path.realpath(root)
        return any(
            is_inside(root_path, os.path.realpath(path))
            for path in self.chat.get("selectedFiles") or []
        )

    def _reload_project_context(self, chat_id: str) -> None:
        chat = self.chat if self.chat["id"] == chat_id else self.chat_cache.get(chat_id)
        if chat is None:
            return
        paths = list(chat.get("selectedFiles") or [])
        roots = list(chat["folders"])
        self.project_context.pop(chat_id, None)
        self.context_errors.pop(chat_id, None)
        if not paths:
            self.project_context[chat_id] = []
            if self.chat["id"] == chat_id:
                self.estimate_timer.start()
            return

        def done(files: list[dict[str, Any]]) -> None:
            if chat.get("selectedFiles") != paths or chat["folders"] != roots:
                return
            errors = [f"{item['name']}: {item['error']}" for item in files if item.get("error")]
            self.project_context[chat_id] = [item for item in files if not item.get("error")]
            if errors:
                self.context_errors[chat_id] = "\n".join(errors)
            else:
                self.context_errors.pop(chat_id, None)
            if self.chat["id"] == chat_id:
                self.estimate_timer.start()

        def failed(err: Exception) -> None:
            if chat.get("selectedFiles") != paths:
                return
            self.context_errors[chat_id] = str(err)
            if self.chat["id"] == chat_id:
                self.estimate_timer.start()

        self._run_async(asyncio.to_thread(load_project_files, paths, roots), done, failed)

    def _chat_thinking_changed(self, value: str) -> None:
        self.chat["reasoningEffort"] = value
        if self.chat["messages"]:
            self._persist(self.chat)

    def _chat_approval_changed(self, value: str) -> None:
        self.chat["agentMode"] = value
        if self.chat["messages"]:
            self._persist(self.chat)

    def _strong_toggled(self, strong: bool) -> None:
        self.chat["profile"] = "strong" if strong else "basic"
        self.chat["model"] = self._profile().get("model")
        if self.chat["messages"]:
            self._persist(self.chat)
        self._render_all()
        if not self.chat.get("model"):
            self.toggle_model_picker(force_open=True)

    def _request_parts(
        self, history: list[dict[str, Any]], chat: dict[str, Any] | None = None
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
        chat = chat or self.chat
        profile = self._profile(chat)
        use_cache = bool(profile.get("anthropicCache"))
        messages = build_api_messages(
            history,
            self.settings.get("systemPrompt") or "",
            chat["folders"],
            files=self.project_context.get(chat["id"], []),
            summary=chat.get("summary") or "",
            anthropic_cache=use_cache,
        )
        return messages, tool_definitions(chat["folders"], use_cache, self.settings), profile

    def _update_estimate(self) -> None:
        if self._closed:
            return
        history = list(self.chat["messages"])
        draft = self._draft(self.chat["id"])
        text = self.composer.editor.toPlainText().strip()
        if text or draft.attachments:
            history.append({"id": "estimate", "role": "user", "text": text, "attachments": draft.attachments})
        messages, tools, profile = self._request_parts(history)
        self.current_tokens = estimate_request(messages, tools)
        try:
            estimate = estimate_cost(
                self.current_tokens,
                int(self.settings.get("maxOutputTokens", 4096)),
                Rates.from_dict(profile.get("rates")),
            )
            cost = f" · ≈ {estimate.total_rub:.2f} ₽"
        except BudgetError:
            cost = " · тариф не задан"
        if self.chat["id"] in self.context_errors:
            cost = " · ошибка файла"
        self.composer.set_estimate(f"~{self.current_tokens / 1000:.1f}k tok{cost}")
        self._render_stats()

    def _render_stats(self) -> None:
        spent = self.expenses.snapshot()
        cache = self.chat.get("cacheState", "none")
        cache_text = {"hit": "кэш ✓", "write": "кэш ↑", "none": "без кэша"}.get(cache, "без кэша")
        limit = int(self.settings.get("maxContextTokens", 60_000))
        if limit > 0:
            remaining = max(0, limit - self.current_tokens)
            context = (
                f"контекст ~{self.current_tokens / 1000:.1f}k / {limit / 1000:.0f}k · "
                f"осталось ~{remaining / 1000:.1f}k"
            )
        else:
            context = f"контекст ~{self.current_tokens / 1000:.1f}k · без лимита"
        self.stats_label.setText(
            f"{context} · сессия {spent['session']:.2f} ₽ · месяц {spent['month']:.2f} ₽ · {cache_text}"
        )
        self.stats_label.setToolTip(
            "Текущий объём запроса, лимит контекста, остаток, расходы за сессию и месяц, состояние кэша"
        )

    def _approve(self, history: list[dict[str, Any]], chat: dict[str, Any]) -> bool | None:
        messages, tools, profile = self._request_parts(history, chat)
        tokens = estimate_request(messages, tools)
        rates = Rates.from_dict(profile.get("rates"))
        try:
            self.expenses.preflight(tokens, rates, self.settings)
            return False
        except TokenLimitExceeded as err:
            answer = QMessageBox.question(
                self,
                "Большой контекст",
                f"{err}\nОтправить этот запрос с превышением лимита?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return None
            try:
                self.expenses.preflight(tokens, rates, self.settings, True)
            except BudgetError as budget_err:
                QMessageBox.warning(self, "Отправка приостановлена", str(budget_err))
                return None
            return True
        except BudgetError as err:
            QMessageBox.warning(self, "Отправка приостановлена", str(err))
            return None

    def _remove_folder(self, folder: str) -> None:
        self.chat["folders"] = [f for f in self.chat["folders"] if f != folder]
        removed = os.path.realpath(folder)
        for message in self.chat["messages"]:
            if message.get("role") == "assistant" and removed in json.dumps(
                message.get("exchange") or [], ensure_ascii=False
            ):
                message["excludedFromContext"] = True
        roots = [os.path.realpath(item) for item in self.chat["folders"]]
        self.chat["selectedFiles"] = [
            path for path in self.chat.get("selectedFiles") or []
            if any(is_inside(root, os.path.realpath(path)) for root in roots)
        ]
        self.project_tree.set_roots(list(self.chat["folders"]), list(self.chat["selectedFiles"]))
        self._reload_project_context(self.chat["id"])
        if self.chat["messages"]:
            self._persist(self.chat)
        self._render_all()

    def _remove_attachment(self, attachment_id: str) -> None:
        draft = self._draft(self.chat["id"])
        draft.attachments = [a for a in draft.attachments if a["id"] != attachment_id]
        self._render_composer()

    def _remove_error(self, position: int) -> None:
        del self._draft(self.chat["id"]).errors[position]
        self._render_composer()

    # --- Отправка и ответ модели -------------------------------------------------------------

    def _on_enter_pressed(self) -> None:
        # Пока модель отвечает, Enter ничего не делает: остановить ответ можно только кнопкой.
        if self.chat["id"] not in self.streams:
            self.submit()

    def submit(self) -> None:
        chat = self.chat
        if chat["id"] in self.streams:
            self.stop(chat["id"])
            return
        draft = self._draft(chat["id"])
        text = self.composer.editor.toPlainText().strip()
        if not text and not draft.attachments:
            return
        if not self.has_keys[chat.get("profile", "basic")]:
            self.open_settings()
            return
        if not self._profile(chat).get("model"):
            self.toggle_model_picker(force_open=True)
            return
        if chat.get("selectedFiles") and (
            chat["id"] not in self.project_context or chat["id"] in self.context_errors
        ):
            QMessageBox.warning(
                self,
                "Файлы не готовы",
                self.context_errors.get(chat["id"], "Дождитесь загрузки выбранных файлов."),
            )
            return

        message = {"id": new_id(), "role": "user", "text": text, "attachments": draft.attachments}
        history = [*chat["messages"], message]
        overflow = self._approve(history, chat)
        if overflow is None:
            return
        chat["messages"].append(message)
        if len(chat["messages"]) == 1:
            chat["title"] = chat_title(message)
        self.drafts.pop(chat["id"], None)
        self.composer.editor.clear()
        self._start_turn(chat, allow_token_overflow=overflow)

    def stop(self, chat_id: str) -> None:
        stream = self.streams.get(chat_id)
        if stream:
            stream.stop_requested.set()
            if stream.future:
                stream.future.cancel()

    def retry_last(self) -> None:
        chat = self.chat
        if chat["id"] in self.streams or not chat["messages"]:
            return
        if not self._profile(chat).get("model"):
            self.toggle_model_picker(force_open=True)
            return
        if chat.get("selectedFiles") and (
            chat["id"] not in self.project_context or chat["id"] in self.context_errors
        ):
            QMessageBox.warning(
                self,
                "Файлы не готовы",
                self.context_errors.get(chat["id"], "Дождитесь загрузки выбранных файлов."),
            )
            return
        history = list(chat["messages"])
        if history[-1]["role"] == "assistant":
            previous = history[-1]
            mutations = [
                tool["label"] for tool in previous.get("tools") or []
                if tool.get("mutating") and tool.get("status") in ("done", "running", "unknown")
            ]
            if mutations:
                answer = QMessageBox.question(
                    self,
                    "Повтор после действий агента",
                    "Предыдущий ход уже выполнял действия:\n- " + "\n- ".join(mutations)
                    + "\n\nПовтор не отменяет их. Продолжить?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if answer != QMessageBox.StandardButton.Yes:
                    return
            history.pop()
        overflow = self._approve(history, chat)
        if overflow is None:
            return
        if len(chat["messages"]) != len(history):
            chat["messages"].pop()
        self._start_turn(chat, allow_token_overflow=overflow)

    def continue_last(self) -> None:
        chat = self.chat
        if chat["id"] in self.streams or not chat["messages"]:
            return
        last = chat["messages"][-1]
        if last["role"] != "assistant" or "упёрлась в лимит длины" not in (last.get("note") or ""):
            return
        if not self._profile(chat).get("model"):
            self.toggle_model_picker(force_open=True)
            return
        if chat.get("selectedFiles") and (
            chat["id"] not in self.project_context or chat["id"] in self.context_errors
        ):
            QMessageBox.warning(
                self,
                "Файлы не готовы",
                self.context_errors.get(chat["id"], "Дождитесь загрузки выбранных файлов."),
            )
            return
        message = {
            "id": new_id(),
            "role": "user",
            "text": "Продолжи с места обрыва. Не повторяй уже сказанное и не читай файлы заново без необходимости.",
            "attachments": [],
        }
        history = [*chat["messages"], message]
        overflow = self._approve(history, chat)
        if overflow is None:
            return
        chat["messages"].append(message)
        self._start_turn(chat, allow_token_overflow=overflow)

    def _approve_tool_call(self, name: str, label: str, arguments: str) -> bool:
        if self._closed:
            return False
        done = threading.Event()
        result = {"approved": False}

        def ask() -> None:
            if self._closed:
                done.set()
                return
            details = arguments if len(arguments) <= 4000 else arguments[:4000] + "\n…"
            answer = QMessageBox.question(
                self,
                "Действие агента",
                f"{label}\n\nИнструмент: {name}\nАргументы:\n{details}\n\nРазрешить?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            result["approved"] = answer == QMessageBox.StandardButton.Yes
            done.set()

        self.bridge.post(ask)
        if not done.wait(300):
            return False
        return result["approved"]

    def _start_turn(self, chat: dict[str, Any], allow_token_overflow: bool = False) -> None:
        history = list(chat["messages"])
        profile = self._profile(chat)
        assistant = {
            "id": new_id(),
            "role": "assistant",
            "text": "",
            "apiText": "",
            "tools": [],
            "exchange": [],
            "model": profile["model"],
            "pending": True,
        }
        chat["messages"].append(assistant)
        stream = Stream(chat=chat, message=assistant)
        self.streams[chat["id"]] = stream
        if self.chat["id"] == chat["id"]:
            self._render_all()
        self._persist(chat)
        turn_settings = deepcopy(self.settings)
        turn_settings["agentMode"] = chat.get("agentMode") or turn_settings.get("agentMode") or "ask"
        turn_settings["mcpServers"] = runtime_mcp_servers(turn_settings.get("mcpServers"), self.vault)
        reasoning_effort = (
            chat.get("reasoningEffort")
            or profile.get("reasoningEffort")
            or turn_settings.get("reasoningEffort")
            or ""
        )
        stream.future = self.runner.submit(
            self._turn_task(
                stream,
                base_url=profile["baseUrl"],
                api_key=self.vault.read(chat.get("profile", "basic")),
                model=profile["model"],
                history=history,
                folders=list(chat["folders"]),
                files=list(self.project_context.get(chat["id"], [])),
                summary=chat.get("summary") or "",
                system_prompt=self.settings.get("systemPrompt") or "",
                anthropic_cache=bool(profile.get("anthropicCache")),
                reasoning_effort=reasoning_effort,
                approve_tool=self._approve_tool_call,
                expenses=self.expenses,
                rates=Rates.from_dict(profile.get("rates")),
                settings=turn_settings,
                chat_id=chat["id"],
                allow_token_overflow=allow_token_overflow,
                stopping=stream.stop_requested.is_set,
            )
        )

    async def _turn_task(
        self, stream: Stream, *, base_url: str, api_key: str, **request: Any
    ) -> None:
        """Выполняется в фоновом потоке. С интерфейсом общается только через bridge."""

        def emit(event: dict[str, Any]) -> None:
            self.bridge.post(partial(self._on_turn_event, stream, event))

        try:
            if not api_key:
                raise ApiError("Сначала укажите ключ ProxyAPI в настройках.")
            finish_reason = await run_turn(self.client, base_url=base_url, api_key=api_key, emit=emit, **request)
        except asyncio.CancelledError:
            self.bridge.post(partial(self._on_turn_finished, stream, stopped=True))
            raise
        except (ApiError, BudgetError) as err:
            self.bridge.post(partial(self._on_turn_finished, stream, error=str(err)))
        except Exception as err:  # noqa: BLE001 — любая поломка должна быть видна в чате, а не повесить его
            self.bridge.post(partial(self._on_turn_finished, stream, error=f"Непредвиденная ошибка: {err}"))
        else:
            self.bridge.post(partial(self._on_turn_finished, stream, finish_reason=finish_reason))

    def _on_turn_event(self, stream: Stream, event: dict[str, Any]) -> None:
        if self.streams.get(stream.chat["id"]) is not stream:
            return
        message = stream.message
        if event["type"] == "text":
            message["text"] += event["text"]
        elif event["type"] == "final_text":
            message["apiText"] = event["text"]
        elif event["type"] == "tool":
            existing = next((tool for tool in message["tools"] if tool["id"] == event["id"]), None)
            fields = {key: event.get(key) for key in ("id", "label", "status", "detail", "mutating")}
            if existing:
                existing.update(fields)
            else:
                message["tools"].append(fields)
        elif event["type"] == "exchange":
            message["exchange"] = event["messages"]
        elif event["type"] == "usage":
            entry = event["entry"]
            message.setdefault("usageEntries", []).append(entry)
            message["costRub"] = message.get("costRub", 0) + entry["costRub"]
            stream.chat["cacheState"] = entry["cache"]
            self._render_stats()
        if event["type"] in ("tool", "exchange", "usage"):
            self._persist(stream.chat)
        if event["type"] == "tool" and event.get("mutating") and event.get("status") in ("done", "error", "unknown"):
            self._reload_project_context(stream.chat["id"])
        if self.chat["id"] == stream.chat["id"] and not self._render_timer.isActive():
            self._render_timer.start()

    def _on_turn_finished(
        self, stream: Stream, *, finish_reason: str | None = None, error: str | None = None, stopped: bool = False
    ) -> None:
        chat = stream.chat
        if self._closed or self.streams.get(chat["id"]) is not stream:
            return
        del self.streams[chat["id"]]
        message = stream.message
        message["pending"] = False

        if stream.compacting:
            incomplete = finish_reason in ("length", "content_filter")
            if error or stopped or incomplete or not message.get("text"):
                chat["messages"] = [item for item in chat["messages"] if item is not message]
                self._persist(chat)
                self._render_all()
                detail = error or ("Резюме неполное, исходная история сохранена." if incomplete else "Не удалось получить резюме.")
                QMessageBox.warning(self, "Сжатие истории", detail)
                return
            chat["historyBackup"] = {
                "messages": deepcopy([item for item in chat["messages"] if item is not message]),
                "summary": chat.get("summary") or "",
            }
            chat["summary"] = message["text"]
            message["note"] = "История сжата; исходник сохранён в historyBackup"
            message["excludedFromContext"] = True
            chat["messages"] = [message]
            self._persist(chat)
            self._render_all()
            return

        if error:
            message["error"] = error
        elif stopped:
            message["note"] = "Остановлено"
        elif finish_reason == "length":
            message["note"] = "Ответ обрезан: модель упёрлась в лимит длины."
        elif finish_reason == "content_filter":
            message["note"] = "Ответ остановлен фильтром содержимого."
        elif not message["text"]:
            message["error"] = "Модель вернула пустой ответ."
        if self.chat["id"] == chat["id"]:
            self.chat_view.refresh_message(message["id"])
            self._render_all()
        self._persist(chat)

    def compress_history(self) -> None:
        chat = self.chat
        if chat["id"] in self.streams or not chat["messages"]:
            return
        profile = deepcopy((self.settings.get("profiles") or {}).get("basic") or {})
        profile.setdefault("model", self.settings.get("model") or "")
        profile["baseUrl"] = (profile.get("baseUrl") or self.base_url).rstrip("/")
        if not profile.get("model"):
            QMessageBox.warning(self, "Сжатие истории", "Не выбрана основная модель.")
            return
        transcript_parts = []
        for item in chat["messages"]:
            part = f"{item['role']}:\n{item.get('text') or ''}"
            for attachment in item.get("attachments") or []:
                if attachment.get("text"):
                    part += f"\n[Вложение {attachment['name']}]\n{attachment['text'][:4000]}"
            for exchange_item in item.get("exchange") or []:
                if exchange_item.get("role") == "tool":
                    part += f"\n[Результат инструмента]\n{str(exchange_item.get('content') or '')[:2000]}"
            transcript_parts.append(part)
        transcript = "\n\n".join(transcript_parts)
        history = [{"id": new_id(), "role": "user", "text": transcript, "attachments": []}]
        system_prompt = (
            "Сожми историю работы над кодом. Сохрани текущую задачу, принятые решения, "
            "имена файлов, ограничения и незавершённые действия. Не выдумывай факты."
        )
        messages = build_api_messages(history, system_prompt)
        rates = Rates.from_dict(profile.get("rates"))
        overflow = False
        try:
            self.expenses.preflight(estimate_request(messages), rates, self.settings)
        except TokenLimitExceeded as err:
            answer = QMessageBox.question(
                self,
                "Большой контекст",
                f"{err}\nВсё равно сжать историю?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            overflow = True
            try:
                self.expenses.preflight(estimate_request(messages), rates, self.settings, True)
            except BudgetError as budget_err:
                QMessageBox.warning(self, "Сжатие приостановлено", str(budget_err))
                return
        except BudgetError as err:
            QMessageBox.warning(self, "Сжатие приостановлено", str(err))
            return

        assistant = {
            "id": new_id(), "role": "assistant", "text": "", "tools": [],
            "model": profile["model"], "pending": True,
        }
        chat["messages"].append(assistant)
        stream = Stream(chat=chat, message=assistant, compacting=True)
        self.streams[chat["id"]] = stream
        self._render_all()
        self._persist(chat)
        stream.future = self.runner.submit(
            self._turn_task(
                stream,
                base_url=profile["baseUrl"],
                api_key=self.vault.read("basic"),
                model=profile["model"],
                history=history,
                folders=(),
                files=(),
                system_prompt=system_prompt,
                tools_enabled=False,
                expenses=self.expenses,
                rates=rates,
                settings=deepcopy(self.settings),
                chat_id=chat["id"],
                allow_token_overflow=overflow,
                stopping=stream.stop_requested.is_set,
            )
        )

    def clear_history(self) -> None:
        if self.chat["id"] in self.streams or not self.chat["messages"]:
            return
        answer = QMessageBox.question(
            self,
            "Очистить чат",
            "Удалить историю сообщений? Выбранные файлы и папки останутся.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.chat["messages"] = []
        self.chat["summary"] = ""
        self.chat.pop("cacheState", None)
        self._persist(self.chat)
        self._render_all()

    # --- Вложения и папки --------------------------------------------------------------------

    def pick_files(self) -> None:
        paths, _filter = QFileDialog.getOpenFileNames(self, "Прикрепить файлы")
        if paths:
            self.attach_paths(paths)

    def pick_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Подключить папку")
        if folder:
            self._add_folder(os.path.normpath(folder))
            self._render_composer()

    def attach_paths(self, paths: list[str]) -> None:
        normalized = [os.path.normpath(path) for path in paths]
        chat_id = self.chat["id"]
        self._run_async(
            asyncio.to_thread(process_paths, normalized, shrink_image),
            partial(self._add_results, chat_id),
            lambda err: self._add_results(chat_id, [{"kind": "error", "name": "файл", "error": str(err)}]),
        )

    def attach_image(self, image: QImage) -> None:
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        image.save(buffer, "PNG")
        name = f"Снимок {time.strftime('%H-%M-%S')}.png"
        chat_id = self.chat["id"]
        self._run_async(
            asyncio.to_thread(from_bytes, name, bytes(buffer.data()), shrink_image),
            lambda result: self._add_results(chat_id, [result]),
            lambda err: self._add_results(chat_id, [{"kind": "error", "name": name, "error": str(err)}]),
        )

    def _add_folder(self, folder: str) -> None:
        if folder not in self.chat["folders"]:
            self.chat["folders"].append(folder)
        self.project_tree.set_roots(list(self.chat["folders"]), list(self.chat.get("selectedFiles") or []))
        self._reload_project_context(self.chat["id"])
        if self.chat["messages"]:
            self._persist(self.chat)
        self._render_all()
        if not self._has_selection_under(folder):
            self.auto_select_project_files([folder], notify=False)

    def _add_results(self, chat_id: str, results: list[dict[str, Any]]) -> None:
        draft = self._draft(chat_id)
        for result in results:
            if result["kind"] == "folder":
                if self.chat["id"] == chat_id:
                    self._add_folder(result["path"])
            elif result["kind"] == "error":
                draft.errors.append(f"{result['name']}: {result['error']}")
            else:
                draft.attachments.append({"id": new_id(), **result})
        if self.chat["id"] == chat_id:
            self._render_composer()

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            self.composer.set_dragging(True)

    def dragLeaveEvent(self, event) -> None:
        self.composer.set_dragging(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:
        self.composer.set_dragging(False)
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        if paths:
            event.acceptProposedAction()
            self.attach_paths(paths)

    # --- Модели ------------------------------------------------------------------------------

    def _render_model_button(self) -> None:
        model = self._profile().get("model") or "Выберите модель"
        self.model_button.setText(model)
        self.model_button.setToolTip(model)

    def _load_models(self, slot: str | None = None) -> None:
        slot = slot or self.chat.get("profile", "basic")
        self.models_errors[slot] = ""
        profile = (self.settings.get("profiles") or {}).get(slot) or {}
        base_url = (profile.get("baseUrl") or self.base_url).rstrip("/")

        def done(models: list[dict[str, Any]]) -> None:
            self.models[slot] = models
            self.models_errors[slot] = ""
            self._sync_model_picker()

        def failed(err: Exception) -> None:
            self.models[slot] = []
            self.models_errors[slot] = str(err)
            self._sync_model_picker()

        self._run_async(
            list_models(self.client, base_url=base_url, api_key=self.vault.read(slot)), done, failed
        )

    def _sync_model_picker(self) -> None:
        slot = self.chat.get("profile", "basic")
        if not self.has_keys[slot]:
            message = "Сначала укажите ключ активного профиля в настройках."
        else:
            message = self.models_errors[slot]
        self.model_picker.set_data(
            models=self.models[slot],
            current=self._profile().get("model"),
            favorites=self.settings.get("favorites") or [],
            show_all=bool(self.settings.get("showAllModels")),
            message=message,
        )

    def toggle_model_picker(self, *, force_open: bool = False) -> None:
        if self.model_picker.isVisible() and not force_open:
            self.model_picker.hide()
            return
        self._sync_model_picker()
        anchor = self.model_button.mapToGlobal(self.model_button.rect().topLeft())
        anchor.setY(anchor.y() - 4)
        self.model_picker.open_at(anchor)
        slot = self.chat.get("profile", "basic")
        if self.has_keys[slot] and not self.models[slot]:
            self._load_models(slot)

    def choose_model(self, model_id: str) -> None:
        slot = self.chat.get("profile", "basic")
        profiles = deepcopy(self.settings.get("profiles") or {})
        profiles.setdefault(slot, {})["model"] = model_id
        changes: dict[str, Any] = {"profiles": profiles}
        if slot == "basic":
            changes["model"] = model_id
        self.settings = self.store.update_settings(**changes)
        self.chat.setdefault("profileModels", {})[slot] = model_id
        self.chat["model"] = model_id
        if self.chat["messages"]:
            self._persist(self.chat)
        self._render_all()
        self.model_picker.hide()
        self.composer.editor.setFocus()

    def toggle_favorite(self, model_id: str) -> None:
        favorites = list(self.settings.get("favorites") or [])
        if model_id in favorites:
            favorites.remove(model_id)
        else:
            favorites.append(model_id)
        self.settings = self.store.update_settings(favorites=favorites)
        self._sync_model_picker()

    def _on_show_all_changed(self, show_all: bool) -> None:
        self.settings = self.store.update_settings(showAllModels=show_all)

    # --- Настройки ---------------------------------------------------------------------------

    def open_voice_comparison(self) -> None:
        if self.voice_window is None:
            self.voice_window = VoiceWindow(self.store.directory / "voice", self)
        self.voice_window.show()
        self.voice_window.raise_()
        self.voice_window.activateWindow()

    def open_settings(self) -> None:
        self.settings_dialog.open_with(
            has_keys=self.has_keys, settings=self.settings, default_base_url=self.base_url
        )

    def _save_settings(self, keys: dict[str, str], values: dict[str, Any]) -> None:
        try:
            for profile in values["profiles"].values():
                validate_endpoint_url(profile["baseUrl"])
        except ValueError as error:
            self.settings_dialog.show_error(str(error))
            return
        values["mcpServers"], _ = protect_mcp_servers(values.get("mcpServers"), self.vault)
        old_profiles = deepcopy(self.settings.get("profiles") or {})
        self.settings = self.store.update_settings(**values)
        self._apply_theme_preferences()
        self._apply_scaled_sizes()
        self.chat_view.reset()
        profiles = self.settings.get("profiles") or {}
        slot = self.chat.get("profile", "basic")
        model = (profiles.get(slot) or {}).get("model")
        self.chat.setdefault("profileModels", {})[slot] = model
        self.chat["model"] = model
        try:
            for profile_slot, key in keys.items():
                if key:
                    self.vault.write(key, profile_slot)
        except OSError as err:
            self.settings_dialog.show_error(str(err))
            return
        self.has_keys = {name: bool(self.vault.read(name)) for name in ("basic", "strong")}
        self._render_all()

        changed = [
            name for name in ("basic", "strong")
            if self.has_keys[name] and (
                keys.get(name)
                or (old_profiles.get(name) or {}).get("baseUrl")
                != (profiles.get(name) or {}).get("baseUrl")
            )
        ]
        if not changed:
            self._close_settings()
            return
        self.settings_dialog.set_busy(True)

        async def validate() -> list[tuple[str, Any]]:
            async def load(name: str) -> tuple[str, Any]:
                profile = profiles.get(name) or {}
                base_url = (profile.get("baseUrl") or self.base_url).rstrip("/")
                try:
                    return name, await list_models(
                        self.client, base_url=base_url, api_key=self.vault.read(name)
                    )
                except Exception as err:  # noqa: BLE001 — ошибку показываем рядом с настройками
                    return name, err

            return await asyncio.gather(*(load(name) for name in changed))

        def done(results: list[tuple[str, Any]]) -> None:
            errors = []
            for name, result in results:
                if isinstance(result, Exception):
                    self.models[name] = []
                    self.models_errors[name] = str(result)
                    title = "Основная модель" if name == "basic" else "Усиленная модель"
                    errors.append(f"{title}: {result}")
                else:
                    self.models[name] = result
                    self.models_errors[name] = ""
            self.settings_dialog.set_busy(False)
            if errors:
                self.settings_dialog.show_error("\n".join(errors))
            else:
                self._close_settings()

        def failed(err: Exception) -> None:
            self.settings_dialog.set_busy(False)
            self.settings_dialog.show_error(str(err))

        self._run_async(validate(), done, failed)

    def _close_settings(self) -> None:
        self.settings_dialog.accept()
        self._render_all()
        self.composer.editor.setFocus()

    # --- Завершение --------------------------------------------------------------------------

    def closeEvent(self, event: QCloseEvent) -> None:
        self.shut_down()
        super().closeEvent(event)

    def shut_down(self) -> None:
        """Сохраняет незаконченные ответы и останавливает фоновый поток. Можно вызывать повторно."""
        if self._closed:
            return
        self._closed = True
        try:
            self.store.update_settings(windowGeometry=base64.b64encode(bytes(self.saveGeometry())).decode("ascii"))
            for stream in self.streams.values():
                stream.message["pending"] = False
                stream.message["note"] = "Ответ прерван: программа была закрыта."
                self._persist(stream.chat)
        except OSError:
            pass  # Сбой сохранения при выходе не должен мешать закрытию.
        self.streams.clear()
        if self.voice_window is not None:
            self.voice_window.shut_down()
        try:
            self.runner.submit(self.client.aclose()).result(2)
        except (concurrent.futures.TimeoutError, RuntimeError):
            pass
        self.runner.shutdown()
