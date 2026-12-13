"""Хранение чатов и настроек. Вызывается только из потока интерфейса.

Чаты лежат отдельными JSON-файлами, чтобы список открывался быстро даже с большими вложениями.

Формат чата:
    {"id", "title", "model", "profile", "profileModels", "folders", "selectedFiles", "summary",
     "createdAt", "updatedAt", "messages": [...]}
Сообщения:
    пользователь: {"id", "role": "user", "text", "attachments": [вложение из attachments.py]}
    ассистент: {"id", "role": "assistant", "text", "model", "tools": [...],
                "exchange": [технические tool_calls/tool_result], "usageEntries": [...],
                "pending"?, "error"?, "note"?, "excludedFromContext"?}
"""

from __future__ import annotations

import json
import os
import re
import uuid
from pathlib import Path
from typing import Any

ID_PATTERN = re.compile(r"^[a-zA-Z0-9-]{8,64}$")


def _write_atomic(path: Path, text: str) -> None:
    """Пишет через временный файл, чтобы сбой не оставил файл обрезанным."""
    temporary = path.with_name(f"{path.name}.{uuid.uuid4()}.tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def _read_json(path: Path, fallback: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return fallback


class Store:
    def __init__(self, directory: str | Path) -> None:
        self.directory = Path(directory)
        self.chats_dir = self.directory / "chats"
        self.index_file = self.directory / "chats-index.json"
        self.settings_file = self.directory / "settings.json"
        self.chats_dir.mkdir(parents=True, exist_ok=True)

    def get_settings(self) -> dict[str, Any]:
        settings = _read_json(self.settings_file, {})
        return settings if isinstance(settings, dict) else {}

    def update_settings(self, **changes: Any) -> dict[str, Any]:
        settings = {**self.get_settings(), **changes}
        _write_atomic(self.settings_file, json.dumps(settings, ensure_ascii=False, indent=2))
        return settings

    def chat_file(self, chat_id: str) -> Path:
        if not ID_PATTERN.match(chat_id):
            raise ValueError("Некорректный идентификатор чата")
        return self.chats_dir / f"{chat_id}.json"

    def list_chats(self) -> list[dict[str, Any]]:
        index = _read_json(self.index_file, None)
        if isinstance(index, list):
            ids = [item.get("id") for item in index if isinstance(item, dict)]
            actual = {path.stem for path in self.chats_dir.glob("*.json")}
            if len(ids) == len(index) and len(ids) == len(set(ids)) and set(ids) == actual:
                return index
        return self._rebuild_index()

    def _rebuild_index(self) -> list[dict[str, Any]]:
        """Индекс потерян или повреждён: собираем его заново из файлов чатов."""
        items = []
        for path in self.chats_dir.glob("*.json"):
            chat = _read_json(path, None)
            if isinstance(chat, dict) and chat.get("id"):
                items.append(self._index_item(chat))
        return self._write_index(items)

    @staticmethod
    def _index_item(chat: dict[str, Any]) -> dict[str, Any]:
        return {"id": chat["id"], "title": chat.get("title", "Чат"), "updatedAt": chat.get("updatedAt", 0)}

    def _write_index(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        items = sorted(items, key=lambda item: item.get("updatedAt", 0), reverse=True)
        _write_atomic(self.index_file, json.dumps(items, ensure_ascii=False))
        return items

    def get_chat(self, chat_id: str) -> dict[str, Any] | None:
        chat = _read_json(self.chat_file(chat_id), None)
        return chat if isinstance(chat, dict) else None

    def save_chat(self, chat: dict[str, Any]) -> list[dict[str, Any]]:
        _write_atomic(self.chat_file(chat["id"]), json.dumps(chat, ensure_ascii=False))
        items = [item for item in self.list_chats() if item["id"] != chat["id"]]
        return self._write_index([self._index_item(chat), *items])

    def delete_chat(self, chat_id: str) -> list[dict[str, Any]]:
        self.chat_file(chat_id).unlink(missing_ok=True)
        return self._write_index([item for item in self.list_chats() if item["id"] != chat_id])
