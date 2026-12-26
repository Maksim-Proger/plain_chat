"""Ответ модели, инструменты, usage и бюджетные проверки каждого запроса."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from typing import Any

import httpx

from .agent_tools import (
    AGENT_TOOL_NAMES, TERMINAL_TOOL, WRITE_TOOLS, mutation_preview,
    run_agent_tool, tool_requires_approval,
)
from .api import DEFAULT_BASE_URL, RETRY_DELAYS, ApiError, stream_completion
from .context import (
    KEEP_TOOL_RESULTS, TOOL_STUB, build_api_messages, strip_cache_control, tool_definitions,
)
from .folder_tools import canonical_roots, describe_call, run_tool
from .metering import ExpenseTracker, Rates, estimate_request
from .mcp import McpManager

MAX_TOOL_ROUNDS = 15
MAX_TOOL_CALLS_PER_ROUND = 12
MAX_TOOL_CALLS_PER_TURN = 40


def _add_hint(err: ApiError, *, has_tools: bool, has_images: bool) -> ApiError:
    if err.status != 400:
        return err
    hints = []
    if has_tools:
        hints.append("возможно, модель не поддерживает функции")
    if has_images:
        hints.append("возможно, модель не принимает изображения")
    return ApiError(
        f"{err}. Подсказка: {'; '.join(hints)}." if hints else str(err),
        err.status,
    )


async def run_turn(
    client: httpx.AsyncClient,
    *,
    base_url: str = DEFAULT_BASE_URL,
    api_key: str,
    model: str,
    history: list[dict[str, Any]],
    emit: Callable[[dict[str, Any]], None],
    expenses: ExpenseTracker,
    rates: Rates | None,
    settings: dict[str, Any],
    chat_id: str,
    system_prompt: str = "",
    folders: Sequence[str] = (),
    files: Sequence[dict[str, Any]] = (),
    summary: str = "",
    anthropic_cache: bool = False,
    reasoning_effort: str = "",
    tools_enabled: bool = True,
    approve_tool: Callable[[str, str, str], bool] | None = None,
    allow_token_overflow: bool = False,
    stopping: Callable[[], bool] = lambda: False,
    retry_delays: Sequence[float] = RETRY_DELAYS,
) -> str | None:
    roots = canonical_roots(list(folders))

    def check_stop() -> None:
        if stopping():
            raise asyncio.CancelledError

    messages = build_api_messages(
        history,
        system_prompt,
        roots,
        files=files,
        summary=summary,
        anthropic_cache=anthropic_cache,
    )
    tools = tool_definitions(roots, anthropic_cache, settings) if tools_enabled else []
    mcp_manager = McpManager(settings.get("mcpServers")) if tools_enabled else None
    if mcp_manager:
        tools.extend(await asyncio.to_thread(mcp_manager.discover))
        for number, error in enumerate(mcp_manager.errors, start=1):
            emit({
                "type": "tool", "id": f"mcp-error-{number}", "label": "MCP-сервер",
                "status": "error", "detail": error, "mutating": False,
            })
    has_images = any(
        attachment["kind"] == "image"
        for message in history
        for attachment in message.get("attachments") or []
    )
    exchange: list[dict[str, Any]] = []
    round_number = 0
    call_count = 0
    seen_ids: set[str] = set()

    while True:
        check_stop()
        tool_indexes = [index for index, item in enumerate(messages) if item.get("role") == "tool"]
        for index in tool_indexes[:-KEEP_TOOL_RESULTS]:
            if messages[index].get("content") != TOOL_STUB:
                messages[index]["content"] = TOOL_STUB
        active_tools = tools if round_number < MAX_TOOL_ROUNDS and call_count < MAX_TOOL_CALLS_PER_TURN else []
        allowed = {definition["function"]["name"] for definition in active_tools}
        body: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "max_tokens": int(settings.get("maxOutputTokens", 4096)),
        }
        if reasoning_effort:
            body["reasoning_effort"] = reasoning_effort
        if active_tools:
            body["tools"] = active_tools

        reservation = expenses.reserve(
            estimate_request(messages, active_tools),
            rates,
            settings,
            allow_token_overflow,
        )
        round_text: list[str] = []

        def on_text(text: str) -> None:
            round_text.append(text)
            emit({"type": "text", "text": text})

        async def complete(request_body: dict[str, Any]) -> tuple[dict[str, Any], str | None, dict[str, Any]]:
            try:
                return await stream_completion(
                    client,
                    base_url=base_url,
                    api_key=api_key,
                    body=request_body,
                    retry_delays=retry_delays,
                    on_text=on_text,
                )
            except ApiError as err:
                if err.status != 400:
                    raise
                fallback = strip_cache_control(request_body) if anthropic_cache else dict(request_body)
                if fallback != request_body:
                    try:
                        return await stream_completion(
                            client,
                            base_url=base_url,
                            api_key=api_key,
                            body=fallback,
                            retry_delays=retry_delays,
                            on_text=on_text,
                        )
                    except ApiError as second:
                        if not (reasoning_effort and second.status == 400):
                            raise
                        fallback = {
                            key: value for key, value in fallback.items()
                            if key != "reasoning_effort"
                        }
                        return await stream_completion(
                            client,
                            base_url=base_url,
                            api_key=api_key,
                            body=fallback,
                            retry_delays=retry_delays,
                            on_text=on_text,
                        )
                if reasoning_effort:
                    fallback = {
                        key: value for key, value in request_body.items()
                        if key != "reasoning_effort"
                    }
                    return await stream_completion(
                        client,
                        base_url=base_url,
                        api_key=api_key,
                        body=fallback,
                        retry_delays=retry_delays,
                        on_text=on_text,
                    )
                raise

        try:
            message, finish_reason, usage = await complete(body)
        except asyncio.CancelledError:
            entry = expenses.settle(
                reservation, None, chat_id=chat_id, model=model, rates=rates
            )
            emit({"type": "usage", "entry": entry})
            raise
        except ApiError as err:
            expenses.cancel(reservation)
            raise _add_hint(err, has_tools=bool(tools), has_images=has_images) from err
        except Exception:
            expenses.cancel(reservation)
            raise

        entry = expenses.settle(
            reservation, usage, chat_id=chat_id, model=model, rates=rates
        )
        emit({"type": "usage", "entry": entry})

        check_stop()
        calls = message.get("tool_calls") or []
        if not calls:
            emit({"type": "final_text", "text": "".join(round_text)})
            return finish_reason
        if finish_reason != "tool_calls":
            emit({"type": "final_text", "text": "".join(round_text)})
            if finish_reason in ("length", "content_filter"):
                return finish_reason
            raise ApiError("Прерванный пакет вызовов не выполнен.")
        if not allowed or len(calls) > min(MAX_TOOL_CALLS_PER_ROUND, MAX_TOOL_CALLS_PER_TURN - call_count):
            raise ApiError("Инструменты отключены или достигнут лимит вызовов. Пакет не выполнен.")
        for call in calls:
            function = call.get("function")
            call_id = call.get("id")
            if (
                not isinstance(call_id, str) or not call_id or call_id in seen_ids
                or call.get("type") != "function" or not isinstance(function, dict)
                or not isinstance(function.get("name"), str) or function["name"] not in allowed
                or not isinstance(function.get("arguments"), str)
            ):
                raise ApiError("Получен некорректный или неразрешённый вызов. Пакет не выполнен.")
            seen_ids.add(call_id)

        batch = [message]
        for call in calls:
            name = call["function"]["name"]
            arguments = call["function"]["arguments"]
            label = describe_call(name, arguments)
            is_mcp = bool(mcp_manager and name in mcp_manager.meta)
            mutating = name in WRITE_TOOLS or name == TERMINAL_TOOL or (
                is_mcp and not mcp_manager.is_trusted_read_only(name)
            )
            event = {"type": "tool", "id": call["id"], "label": label, "mutating": mutating}
            started = False
            worker = None
            try:
                check_stop()
                approved = True
                needs_approval = (
                    mcp_manager.requires_approval(name, settings)
                    if is_mcp else tool_requires_approval(name, arguments, settings)
                )
                if needs_approval:
                    emit({**event, "status": "waiting"})
                    details = arguments
                    if mutating and name != TERMINAL_TOOL:
                        details = await asyncio.to_thread(mutation_preview, name, arguments, roots)
                    approved = bool(approve_tool and await asyncio.to_thread(approve_tool, name, label, details))
                check_stop()
                if not approved:
                    status, output = "rejected", "Действие отклонено пользователем."
                else:
                    if is_mcp:
                        worker = asyncio.create_task(asyncio.to_thread(mcp_manager.call, name, arguments))
                    else:
                        worker = asyncio.create_task(asyncio.to_thread(
                            run_agent_tool if name in AGENT_TOOL_NAMES else run_tool,
                            name, arguments, roots, *([settings] if name in AGENT_TOOL_NAMES else []),
                        ))
                    emit({**event, "status": "running"})
                    started = True
                    ok, output = await asyncio.shield(worker)
                    status = "done" if ok else "error"
            except asyncio.CancelledError:
                if not started:
                    emit({**event, "status": "skipped", "detail": "Отменено до запуска."})
                    output = "Действие отменено до запуска."
                elif mutating:
                    try:
                        ok, output = await asyncio.shield(worker)
                        status = "done" if ok else "error"
                    except (Exception, asyncio.CancelledError) as err:
                        status, output = "unknown", f"Итог действия не подтверждён: {err}"
                    emit({**event, "status": status, "detail": output})
                else:
                    output = "Результат чтения больше не ожидается."
                    emit({**event, "status": "skipped", "detail": output})
                batch.append({"role": "tool", "tool_call_id": call["id"], "content": output})
                batch.extend(
                    {"role": "tool", "tool_call_id": rest["id"], "content": "Не запускался: ход остановлен."}
                    for rest in calls[len(batch) - 1:]
                )
                emit({"type": "exchange", "messages": [*exchange, *batch]})
                raise
            except Exception as err:
                status = "unknown" if started and mutating else "error"
                output = f"Не удалось выполнить действие: {err}"
            emit({**event, "status": status, "detail": output})
            batch.append({"role": "tool", "tool_call_id": call["id"], "content": output})

        messages.extend(batch)
        exchange.extend(batch)
        emit({"type": "exchange", "messages": list(exchange)})
        call_count += len(calls)
        round_number += 1
