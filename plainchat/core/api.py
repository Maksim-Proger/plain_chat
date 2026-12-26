"""Клиент OpenAI-совместимых API ProxyAPI с адресом для каждого профиля.

Документация: https://proxyapi.ru/docs/openai-compatible-api
"""

from __future__ import annotations

import asyncio
import codecs
import json
import re
import ssl
from collections.abc import AsyncIterable, AsyncIterator, Callable, Sequence
from typing import Any

import httpx
import truststore

from .net_security import validate_endpoint_url

DEFAULT_BASE_URL = "https://api.proxyapi.ru/v1"
RETRY_DELAYS = (1.0, 2.0, 4.0)
RETRYABLE_STATUSES = {429, 502}
NO_CONNECTION = "Нет связи с ProxyAPI. Проверьте интернет и повторите."
STREAM_BROKEN = "Соединение оборвалось до конца ответа. Нажмите «Повторить»."

# Модели подолгу думают молча, поэтому чтение ждём дольше обычного.
TIMEOUT = httpx.Timeout(connect=30.0, read=600.0, write=120.0, pool=30.0)

# В /v1/models нет сведений о возможностях модели, поэтому нетекстовые отсеиваем по имени.
NON_TEXT_MODEL = re.compile(
    r"embed|whisper|tts|transcri|dall-?e|image|imagen|sora|veo|video|moderation|rerank"
    r"|speech|audio|flux|diffusion|midjourney|seedream|seedance|kling|music|lyria",
    re.IGNORECASE,
)


class ApiError(Exception):
    """Ошибка API с текстом, готовым для показа пользователю."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def make_client() -> httpx.AsyncClient:
    """Создаёт HTTP-клиент. Сертификаты берутся из хранилища Windows, а не из файла в программе."""
    context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    return httpx.AsyncClient(verify=context, timeout=TIMEOUT)


def friendly_message(status: int, detail: str = "") -> str:
    suffix = f" ({detail})" if detail else ""
    messages = {
        400: "Запрос отклонён",
        401: "Ключ API не принят. Проверьте его в настройках",
        402: "Не хватает средств на балансе ProxyAPI или исчерпан бюджет ключа",
        403: "Этому ключу запрещён доступ к модели. Проверьте настройки ключа в консоли ProxyAPI",
        404: "Модель не найдена. Выберите другую",
        429: "Слишком много запросов. Подождите немного и повторите",
        502: "Сервис модели сейчас недоступен. Повторите чуть позже",
        504: "Сервис модели сейчас недоступен. Повторите чуть позже",
    }
    return messages.get(status, f"Ошибка сервера {status}") + suffix


async def _error_from_response(response: httpx.Response) -> ApiError:
    detail: Any = ""
    try:
        raw = (await response.aread()).decode("utf-8", "replace")
    except httpx.HTTPError:
        raw = ""  # Тела нет: хватит кода ответа.
    try:
        parsed = json.loads(raw)
    except ValueError:
        detail = raw
    else:
        if isinstance(parsed, dict):
            error = parsed.get("error")
            nested = error.get("message") if isinstance(error, dict) else error
            detail = parsed.get("detail") or nested or raw
        else:
            detail = raw
    if not isinstance(detail, str):
        detail = json.dumps(detail, ensure_ascii=False)
    return ApiError(friendly_message(response.status_code, detail[:500]), response.status_code)


async def _send(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    api_key: str,
    json_body: dict[str, Any] | None = None,
    retry_delays: Sequence[float] = RETRY_DELAYS,
) -> httpx.Response:
    """Отправляет запрос и возвращает открытый ответ. Закрыть его должен вызывающий код."""
    try:
        validate_endpoint_url(url)
    except ValueError as error:
        raise ApiError(str(error)) from error
    attempt = 0
    while True:
        request = client.build_request(
            method, url, headers={"Authorization": f"Bearer {api_key}"}, json=json_body
        )
        try:
            response = await client.send(request, stream=True)
        except httpx.HTTPError as err:
            raise ApiError(NO_CONNECTION) from err
        if response.is_success:
            return response
        try:
            if response.status_code in RETRYABLE_STATUSES and attempt < len(retry_delays):
                await asyncio.sleep(retry_delays[attempt])
                attempt += 1
                continue
            raise await _error_from_response(response)
        finally:
            await response.aclose()


async def list_models(
    client: httpx.AsyncClient, *, base_url: str = DEFAULT_BASE_URL, api_key: str
) -> list[dict[str, Any]]:
    response = await _send(client, "GET", f"{base_url}/models", api_key=api_key)
    try:
        payload = json.loads(await response.aread())
    except httpx.HTTPError as err:
        raise ApiError(NO_CONNECTION) from err
    finally:
        await response.aclose()
    models = [
        {
            "id": item["id"],
            "vendor": item.get("owned_by") or item["id"].split("/")[0],
            "text": not NON_TEXT_MODEL.search(item["id"]),
        }
        for item in payload.get("data", [])
        if isinstance(item.get("id"), str)
    ]
    return sorted(models, key=lambda model: model["id"])


async def parse_sse(chunks: AsyncIterable[bytes]) -> AsyncIterator[str]:
    """Разбирает поток SSE на события.

    Границы сетевых пакетов могут проходить посреди строки и даже посреди символа. Строки делим
    только по \\n: str.splitlines разрезал бы JSON по символам вроде U+2028, которые в нём законны.
    """
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    buffer = ""
    data: list[str] = []
    async for chunk in chunks:
        buffer += decoder.decode(chunk)
        while (end := buffer.find("\n")) >= 0:
            line = buffer[:end].removesuffix("\r")
            buffer = buffer[end + 1 :]
            if line == "":
                if data:
                    yield "\n".join(data)
                    data = []
            elif line.startswith("data:"):
                data.append(line[5:].removeprefix(" "))
    buffer += decoder.decode(b"", final=True)
    if buffer.startswith("data:"):
        data.append(buffer[5:].removesuffix("\r").removeprefix(" "))
    if data:
        yield "\n".join(data)


def merge_delta(message: dict[str, Any], delta: dict[str, Any]) -> None:
    """Склеивает дельту с сообщением и сохраняет незнакомые поля.

    Документация просит возвращать сообщение ассистента с вызовом функций как есть, а в нём
    могут быть служебные поля конкретных моделей (reasoning, подписи и т. п.).
    """
    for key, value in delta.items():
        if key == "role" or value is None:
            continue
        if key == "tool_calls":
            _merge_tool_calls(message, value)
        elif isinstance(value, str):
            message[key] = message.get(key, "") + value
        elif isinstance(value, list):
            message[key] = [*message.get(key, []), *value]
        else:
            message[key] = value


def _merge_tool_calls(message: dict[str, Any], deltas: list[dict[str, Any]]) -> None:
    calls: list[dict[str, Any]] = message.setdefault("tool_calls", [])
    for position, delta in enumerate(deltas):
        rest = dict(delta)
        index = rest.pop("index", None)
        call_id = rest.pop("id", None)
        call_type = rest.pop("type", None)
        function = rest.pop("function", None) or {}
        if not isinstance(function, dict) or (call_id is not None and not isinstance(call_id, str)):
            raise ApiError("Некорректный вызов инструмента в потоке.")

        if isinstance(index, bool) or (index is not None and not isinstance(index, int)):
            raise ApiError("Некорректный индекс вызова инструмента.")
        if isinstance(index, int):
            if not 0 <= index < 100:
                raise ApiError("Индекс вызова инструмента вне допустимого диапазона.")
            slot = index
        elif call_id:
            slot = next((i for i, c in enumerate(calls) if c["id"] == call_id), len(calls))
        else:
            slot = position
        while len(calls) <= slot:
            calls.append({"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
        call = calls[slot]

        if call_id:
            call["id"] = call_id
        if call_type:
            call["type"] = call_type
        for key, value in function.items():
            if key == "name":
                call["function"]["name"] += value or ""
            elif key == "arguments":
                if value:
                    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
                    call["function"]["arguments"] += text
            else:
                call["function"][key] = value
        call.update(rest)


async def stream_completion(
    client: httpx.AsyncClient,
    *,
    base_url: str = DEFAULT_BASE_URL,
    api_key: str,
    body: dict[str, Any],
    on_text: Callable[[str], None] | None = None,
    retry_delays: Sequence[float] = RETRY_DELAYS,
) -> tuple[dict[str, Any], str | None, dict[str, Any]]:
    """Выполняет потоковый запрос. Возвращает сообщение, причину завершения и usage."""
    response = await _send(
        client,
        "POST",
        f"{base_url}/chat/completions",
        api_key=api_key,
        json_body={
            **body,
            "stream": True,
            "stream_options": {"include_usage": True},
        },
        retry_delays=retry_delays,
    )

    message: dict[str, Any] = {"role": "assistant"}
    finish_reason: str | None = None
    finished = False
    usage: dict[str, Any] = {}
    try:
        async for event in parse_sse(response.aiter_bytes()):
            if len(event) > 4_000_000:
                raise ApiError("SSE-событие превышает допустимый размер.")
            if event.strip() == "[DONE]":
                finished = True
                break
            try:
                chunk = json.loads(event)
            except ValueError as err:
                raise ApiError("Сервис вернул некорректное SSE-событие.") from err
            if not isinstance(chunk, dict):
                raise ApiError("Сервис вернул некорректный формат потока.")
            if chunk.get("usage"):
                usage = chunk["usage"]
            if chunk.get("error"):
                error = chunk["error"]
                text = error.get("message") if isinstance(error, dict) else str(error)
                raise ApiError(text or "Сервис модели вернул ошибку")
            # В последнем фрагменте choices пуст: там только usage.
            choices = chunk.get("choices") or []
            if not isinstance(choices, list):
                raise ApiError("Некорректный список choices в потоке.")
            if not choices:
                continue
            choice = choices[0]
            if not isinstance(choice, dict):
                raise ApiError("Некорректный choice в потоке.")
            delta = choice.get("delta")
            if delta:
                if not isinstance(delta, dict):
                    raise ApiError("Некорректная дельта в потоке.")
                merge_delta(message, delta)
                if delta.get("content") and on_text:
                    on_text(delta["content"])
            if choice.get("finish_reason"):
                finish_reason = choice["finish_reason"]
    except httpx.HTTPError as err:
        raise ApiError(STREAM_BROKEN) from err
    finally:
        await response.aclose()

    if not finished and not finish_reason:
        raise ApiError(STREAM_BROKEN)

    # Часть сервисов отвергает пустой текст, а аргументы функции могут прийти пустыми.
    if not message.get("content"):
        message.pop("content", None)
    for call in message.get("tool_calls", []):
        call["function"]["arguments"] = call["function"]["arguments"] or "{}"
    return message, finish_reason, usage
