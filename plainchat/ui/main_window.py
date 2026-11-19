"""Главное окно: связывает интерфейс, хранилище и запросы к модели."""

from __future__ import annotations

import asyncio
import base64
import concurrent.futures
import os
import time
import uuid
from collections.abc import Callable, Coroutine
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
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from plainchat.core.api import ApiError, list_models, make_client
from plainchat.core.attachments import from_bytes, process_paths
from plainchat.core.keyvault import KeyVault
from plainchat.core.store import Store
from plainchat.core.turn import run_turn

from . import theme
from .async_runner import AsyncRunner, Bridge
from .chat_view import ChatView, pixmap_from_data_url
from .composer import Composer
from .model_picker import ModelPicker
from .settings_dialog import SettingsDialog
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
        self.has_key = bool(vault.read())
        self.models: list[dict[str, Any]] = []
        self.models_error = ""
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
        self.setMinimumSize(640, 480)
        self.setAcceptDrops(True)
        self._build_ui()
        self._restore_geometry()

        QShortcut(QKeySequence("Ctrl+N"), self, activated=self.start_new_chat)
        QGuiApplication.styleHints().colorSchemeChanged.connect(self._on_color_scheme_changed)

        self.chat = self._new_chat()
        self._show_chat(self.chat)
        if self.has_key:
            self._load_models()

    # --- Построение окна ---------------------------------------------------------------------

    def _build_ui(self) -> None:
        root = QWidget()
        self.setCentralWidget(root)
        root_layout = QHBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(248)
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
        self.model_button.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.model_button.setIconSize(QSize(12, 12))
        self.model_button.clicked.connect(self.toggle_model_picker)
        topbar.addWidget(self.model_button)
        topbar.addStretch(1)
        main_layout.addLayout(topbar)

        self.chat_view = ChatView()
        main_layout.addWidget(self.chat_view, 1)

        composer_row = QHBoxLayout()
        composer_row.setContentsMargins(24, 0, 24, 16)
        composer_row.addStretch(1)
        self.composer = Composer()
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
        theme.apply_theme(QApplication.instance())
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
        return {
            "id": new_id(),
            "title": "Новый чат",
            "model": self.settings.get("model"),
            "folders": [],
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
        self.composer.editor.setPlainText(self._draft(chat["id"]).text)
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
            self.chat_view.show_messages(self.chat["messages"], self.retry_last)
        elif not self.has_key:
            self.chat_view.show_placeholder(
                "Добро пожаловать", "Чтобы начать, укажите ключ ProxyAPI.", "Указать ключ", self.open_settings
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
        self._update_send_state()

    def _update_send_state(self) -> None:
        chat_id = self.chat["id"]
        can_send = bool(self.composer.editor.toPlainText().strip() or self._draft(chat_id).attachments)
        self.composer.set_send_state(streaming=chat_id in self.streams, can_send=can_send)

    def _remove_folder(self, folder: str) -> None:
        self.chat["folders"] = [f for f in self.chat["folders"] if f != folder]
        if self.chat["messages"]:
            self._persist(self.chat)
        self._render_composer()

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
        if not self.has_key:
            self.open_settings()
            return
        if not chat.get("model"):
            self.toggle_model_picker(force_open=True)
            return

        message = {"id": new_id(), "role": "user", "text": text, "attachments": draft.attachments}
        chat["messages"].append(message)
        if len(chat["messages"]) == 1:
            chat["title"] = chat_title(message)
        self.drafts.pop(chat["id"], None)
        self.composer.editor.clear()
        self._start_turn(chat)

    def stop(self, chat_id: str) -> None:
        stream = self.streams.get(chat_id)
        if stream and stream.future:
            stream.future.cancel()

    def retry_last(self) -> None:
        chat = self.chat
        if chat["id"] in self.streams or not chat["messages"]:
            return
        if not chat.get("model"):
            self.toggle_model_picker(force_open=True)
            return
        if chat["messages"][-1]["role"] == "assistant":
            chat["messages"].pop()
        self._start_turn(chat)

    def _start_turn(self, chat: dict[str, Any]) -> None:
        history = list(chat["messages"])
        assistant = {"id": new_id(), "role": "assistant", "text": "", "tools": [], "model": chat["model"], "pending": True}
        chat["messages"].append(assistant)
        stream = Stream(chat=chat, message=assistant)
        self.streams[chat["id"]] = stream
        if self.chat["id"] == chat["id"]:
            self._render_messages()
            self._render_composer()
        self._persist(chat)
        stream.future = self.runner.submit(
            self._turn_task(
                stream,
                api_key=self.vault.read(),
                model=chat["model"],
                history=history,
                folders=list(chat["folders"]),
                system_prompt=self.settings.get("systemPrompt") or "",
            )
        )

    async def _turn_task(self, stream: Stream, *, api_key: str, **request: Any) -> None:
        """Выполняется в фоновом потоке. С интерфейсом общается только через bridge."""

        def emit(event: dict[str, Any]) -> None:
            self.bridge.post(partial(self._on_turn_event, stream, event))

        try:
            if not api_key:
                raise ApiError("Сначала укажите ключ ProxyAPI в настройках.")
            finish_reason = await run_turn(self.client, base_url=self.base_url, api_key=api_key, emit=emit, **request)
        except asyncio.CancelledError:
            self.bridge.post(partial(self._on_turn_finished, stream, stopped=True))
            raise
        except ApiError as err:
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
        elif event["type"] == "tool":
            existing = next((tool for tool in message["tools"] if tool["id"] == event["id"]), None)
            fields = {key: event.get(key) for key in ("id", "label", "status", "detail")}
            if existing:
                existing.update(fields)
            else:
                message["tools"].append(fields)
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
            self._render_composer()
        self._persist(chat)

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
        if self.chat["messages"]:
            self._persist(self.chat)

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
        self.model_button.setText(self.chat.get("model") or "Выберите модель")

    def _load_models(self) -> None:
        self.models_error = ""

        def done(models: list[dict[str, Any]]) -> None:
            self.models = models
            self.models_error = ""
            self._sync_model_picker()

        def failed(err: Exception) -> None:
            self.models = []
            self.models_error = str(err)
            self._sync_model_picker()

        self._run_async(
            list_models(self.client, base_url=self.base_url, api_key=self.vault.read()), done, failed
        )

    def _sync_model_picker(self) -> None:
        if not self.has_key:
            message = "Сначала укажите ключ в настройках."
        else:
            message = self.models_error
        self.model_picker.set_data(
            models=self.models,
            current=self.chat.get("model"),
            favorites=self.settings.get("favorites") or [],
            show_all=bool(self.settings.get("showAllModels")),
            message=message,
        )

    def toggle_model_picker(self, *, force_open: bool = False) -> None:
        if self.model_picker.isVisible() and not force_open:
            self.model_picker.hide()
            return
        self._sync_model_picker()
        anchor = self.model_button.mapToGlobal(self.model_button.rect().bottomLeft())
        anchor.setY(anchor.y() + 4)
        self.model_picker.open_at(anchor)
        if self.has_key and not self.models:
            self._load_models()

    def choose_model(self, model_id: str) -> None:
        self.chat["model"] = model_id
        self.settings = self.store.update_settings(model=model_id)
        if self.chat["messages"]:
            self._persist(self.chat)
        self._render_model_button()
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

    def open_settings(self) -> None:
        self.settings_dialog.open_with(has_key=self.has_key, system_prompt=self.settings.get("systemPrompt") or "")

    def _save_settings(self, key: str, system_prompt: str) -> None:
        self.settings = self.store.update_settings(systemPrompt=system_prompt)
        if not key:
            self._close_settings()
            return
        try:
            self.vault.write(key)
        except OSError as err:
            self.settings_dialog.show_error(str(err))
            return
        self.has_key = True
        self.settings_dialog.set_busy(True)

        def done(models: list[dict[str, Any]]) -> None:
            self.models = models
            self.models_error = ""
            self.settings_dialog.set_busy(False)
            self._close_settings()

        def failed(err: Exception) -> None:
            self.models_error = str(err)
            self.settings_dialog.set_busy(False)
            self.settings_dialog.show_error(str(err))

        self._run_async(list_models(self.client, base_url=self.base_url, api_key=key), done, failed)

    def _close_settings(self) -> None:
        self.settings_dialog.accept()
        if not self.chat["messages"]:
            self._render_messages()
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
        try:
            self.runner.submit(self.client.aclose()).result(2)
        except (concurrent.futures.TimeoutError, RuntimeError):
            pass
        self.runner.shutdown()
