"""Формирование контекста со стабильным префиксом."""

from __future__ import annotations

from copy import deepcopy
from typing import Any, Sequence

from .agent_tools import agent_tool_definitions
from .attachments import user_content
from .folder_tools import TOOL_DEFS, folder_prompt
from .metering import estimate_text

CACHE_CONTROL = {"type": "ephemeral"}
KEEP_TOOL_RESULTS = 4
TOOL_STUB = (
    "[Старый результат инструмента удалён из контекста. "
    "При необходимости запроси файл или вывод заново.]"
)


def strip_cache_control(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: strip_cache_control(item)
            for key, item in value.items()
            if key != "cache_control"
        }
    if isinstance(value, list):
        return [strip_cache_control(item) for item in value]
    return value


def tool_definitions(
    folders: Sequence[str], anthropic_cache: bool, settings: dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    settings = settings or {}
    tools = deepcopy(TOOL_DEFS) if folders else []
    tools.extend(
        agent_tool_definitions(
            list(folders), allow_terminal=bool(settings.get("allowTerminal"))
        )
    )
    if tools and anthropic_cache:
        tools[-1]["cache_control"] = dict(CACHE_CONTROL)
    return tools


def build_api_messages(
    history: list[dict[str, Any]],
    system_prompt: str = "",
    folders: Sequence[str] = (),
    *,
    files: Sequence[dict[str, Any]] = (),
    summary: str = "",
    anthropic_cache: bool = False,
) -> list[dict[str, Any]]:
    roots = sorted(folders)
    system = "\n\n".join(
        part for part in [system_prompt, folder_prompt(roots)] if part
    )
    messages: list[dict[str, Any]] = []

    if system:
        content: Any = system
        if anthropic_cache and estimate_text(system) >= 1024:
            content = [{
                "type": "text",
                "text": system,
                "cache_control": dict(CACHE_CONTROL),
            }]
        messages.append({"role": "system", "content": content})

    ordered_files = sorted(files, key=lambda item: item["name"].casefold())
    if ordered_files:
        blocks = []
        for item in ordered_files:
            note = ' truncated="true"' if item.get("truncated") else ""
            blocks.append({
                "type": "text",
                "text": (
                    f'<file name="{item["name"].replace(chr(34), chr(39))}"{note}>\n'
                    f'{item["text"]}\n</file>'
                ),
            })
        if anthropic_cache and estimate_text(
            "\n".join(block["text"] for block in blocks)
        ) >= 1024:
            blocks[-1]["cache_control"] = dict(CACHE_CONTROL)
        messages.append({"role": "user", "content": blocks})
        messages.append({
            "role": "assistant",
            "content": "Содержимое прикреплённых файлов проекта учтено.",
        })

    # Резюме изменяется, поэтому находится после кэшируемого префикса.
    if summary:
        messages.append({
            "role": "user",
            "content": (
                "Резюме предыдущей истории. Сохрани его решения и текущую задачу:\n\n"
                + summary
            ),
        })

    for message in history:
        if message.get("excludedFromContext"):
            continue
        if message["role"] == "user":
            messages.append({
                "role": "user",
                "content": user_content(message),
            })
        elif message["role"] == "assistant":
            messages.extend(deepcopy(message.get("exchange") or []))
            final_text = message["apiText"] if "apiText" in message else message.get("text")
            if final_text:
                messages.append({
                    "role": "assistant",
                    "content": final_text,
                })

    tool_indexes = [
        index for index, message in enumerate(messages)
        if message.get("role") == "tool"
    ]
    for index in tool_indexes[:-KEEP_TOOL_RESULTS]:
        messages[index]["content"] = TOOL_STUB
    return messages
