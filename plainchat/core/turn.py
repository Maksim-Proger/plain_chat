"""Один ответ модели: стриминг текста плюс цикл вызовов функций для подключённых папок."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from typing import Any

import httpx

from .api import DEFAULT_BASE_URL, RETRY_DELAYS, ApiError, stream_completion
from .attachments import user_content
from .folder_tools import TOOL_DEFS, describe_call, folder_prompt, run_tool

MAX_TOOL_ROUNDS = 15


def build_api_messages(
    history: list[dict[str, Any]], system_prompt: str = "", folders: Sequence[str] = ()
) -> list[dict[str, Any]]:
    """Собирает историю для API.

    Прошлые вызовы функций не отправляем: модель перечитает нужные файлы сама. Так дешевле
    по токенам, и чат не ломается, если сменить модель или отключить папку.
    """
    system = "\n\n".join(part for part in [system_prompt, folder_prompt(list(folders))] if part)
    messages: list[dict[str, Any]] = [{"role": "system", "content": system}] if system else []
    for message in history:
        if message["role"] == "user":
            messages.append({"role": "user", "content": user_content(message)})
        elif message["role"] == "assistant" and message.get("text"):
            messages.append({"role": "assistant", "content": message["text"]})
    return messages


def _add_hint(err: ApiError, *, has_folders: bool, has_images: bool) -> ApiError:
    if err.status != 400:
        return err
    hints = []
    if has_folders:
        hints.append("возможно, модель не поддерживает функции: отключите папки или выберите другую модель")
    if has_images:
        hints.append("возможно, модель не принимает изображения")
    if hints:
        return ApiError(f"{err}. Подсказка: {'; '.join(hints)}.", err.status)
    return err


async def run_turn(
    client: httpx.AsyncClient,
    *,
    base_url: str = DEFAULT_BASE_URL,
    api_key: str,
    model: str,
    history: list[dict[str, Any]],
    emit: Callable[[dict[str, Any]], None],
    system_prompt: str = "",
    folders: Sequence[str] = (),
    retry_delays: Sequence[float] = RETRY_DELAYS,
) -> str | None:
    """Выполняет ход модели и возвращает причину завершения ответа.

    События для интерфейса передаются через emit: {"type": "text", ...} и {"type": "tool", ...}.
    """
    roots = list(folders)
    messages = build_api_messages(history, system_prompt, roots)
    has_images = any(
        attachment["kind"] == "image"
        for message in history
        for attachment in message.get("attachments") or []
    )

    round_number = 0
    while True:
        body: dict[str, Any] = {"model": model, "messages": messages}
        if roots:
            body["tools"] = TOOL_DEFS
            # На последнем круге просим ответить словами, иначе цикл мог бы не закончиться.
            if round_number >= MAX_TOOL_ROUNDS:
                body["tool_choice"] = "none"

        try:
            message, finish_reason = await stream_completion(
                client,
                base_url=base_url,
                api_key=api_key,
                body=body,
                retry_delays=retry_delays,
                on_text=lambda text: emit({"type": "text", "text": text}),
            )
        except ApiError as err:
            raise _add_hint(err, has_folders=bool(roots), has_images=has_images) from err

        calls = message.get("tool_calls") or []
        if not calls:
            return finish_reason

        messages.append(message)
        for call in calls:
            name = call["function"]["name"]
            arguments = call["function"]["arguments"]
            label = describe_call(name, arguments)
            emit({"type": "tool", "id": call["id"], "label": label, "status": "running"})
            ok, output = await asyncio.to_thread(run_tool, name, arguments, roots)
            emit(
                {
                    "type": "tool",
                    "id": call["id"],
                    "label": label,
                    "status": "done" if ok else "error",
                    "detail": None if ok else output,
                }
            )
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": output})
        round_number += 1
