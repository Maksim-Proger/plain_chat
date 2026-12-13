"""Самопроверка готовой программы: PlainChat.exe --self-check=путь-к-отчёту.json

Показывает, что все части программы на месте. Запускать можно на любом компьютере: окно не
открывается, в ProxyAPI уходит один запрос с заведомо неверным ключом, ответ на него — ошибка 401.
"""

from __future__ import annotations

import asyncio
import io
import json
import sys
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

BAD_KEY = "plainchat-invalid-key"


def minimal_pdf(text: str) -> bytes:
    stream = f"BT /F1 12 Tf 20 100 Td ({text}) Tj ET"
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] /Contents 4 0 R "
        "/Resources << /Font << /F1 5 0 R >> >> >>",
        f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    pdf = "%PDF-1.4\n"
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(pdf))
        pdf += f"{number} 0 obj\n{body}\nendobj\n"
    xref = len(pdf)
    pdf += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n"
    pdf += "".join(f"{offset:010d} 00000 n \n" for offset in offsets)
    pdf += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n"
    return pdf.encode("ascii")


def minimal_docx(text: str) -> bytes:
    namespace = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    document = (
        f'<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="{namespace}"><w:body>'
        f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>"
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("word/document.xml", document)
    return buffer.getvalue()


def _check_network() -> str:
    from plainchat.core.api import ApiError, list_models, make_client

    async def request() -> str:
        async with make_client() as client:
            try:
                await list_models(client, api_key=BAD_KEY)
            except ApiError as err:
                if err.status == 401:
                    return "ProxyAPI доступен, HTTPS работает"
                raise
        raise AssertionError("ProxyAPI принял заведомо неверный ключ")

    return asyncio.run(request())


def _check_image_formats() -> str:
    from PySide6.QtGui import QImageReader

    available = {bytes(item).decode() for item in QImageReader.supportedImageFormats()}
    missing = {"png", "jpg", "gif", "webp"} - available
    assert not missing, f"нет поддержки: {sorted(missing)}"
    return "png, jpg, gif, webp"


def _check_translation() -> str:
    from PySide6.QtCore import QLibraryInfo, QLocale, QTranslator

    translator = QTranslator()
    path = QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)
    assert translator.load(QLocale(QLocale.Language.Russian), "qtbase", "_", path), f"нет перевода в {path}"
    return "русский перевод Qt на месте"


def _check_documents() -> str:
    from plainchat.core.attachments import from_bytes

    assert "Hello" in from_bytes("a.pdf", minimal_pdf("Hello"))["text"]
    assert "Привет" in from_bytes("a.docx", minimal_docx("Привет"))["text"]
    return "PDF и DOCX читаются"


def _check_keyvault() -> str:
    from plainchat.core.keyvault import protect, unprotect

    assert unprotect(protect(b"check")) == b"check"
    return "шифрование Windows работает"


def _check_profiles() -> str:
    from plainchat.core.keyvault import KeyVault
    from plainchat.ui.settings_dialog import ProfileEditor

    vault = KeyVault("api-key.dpapi")
    assert vault.key_path("basic") != vault.key_path("strong")
    editor = ProfileEditor("Проверка")
    editor.set_data(
        {
            "baseUrl": "https://api.proxyapi.ru/openrouter/v1/",
            "model": "anthropic/claude-sonnet-5-5",
            "reasoningEffort": "high",
        },
        has_key=False,
    )
    profile = editor.value()
    assert profile["baseUrl"] == "https://api.proxyapi.ru/openrouter/v1"
    assert profile["model"] == "anthropic/claude-sonnet-5-5"
    assert profile["reasoningEffort"] == "high"
    editor.deleteLater()
    return "у профилей разные адреса, ключи и произвольные идентификаторы моделей"


def _check_agent() -> str:
    from plainchat.core.agent_tools import (
        _decode_edit, _match_newlines, _patched_text, tool_requires_approval,
    )
    from plainchat.core.context import tool_definitions

    names = {tool["function"]["name"] for tool in tool_definitions([], False)}
    assert {"web_search", "fetch_url"} <= names
    assert "run_command" not in names
    terminal_names = {
        tool["function"]["name"]
        for tool in tool_definitions(["C:\\"], False, {"allowTerminal": True})
    }
    assert "run_command" in terminal_names
    assert tool_requires_approval("run_command", {}, {"agentMode": "never"})
    assert tool_requires_approval(
        "write_file", {"expected_sha256": "x"}, {"agentMode": "never"}
    )
    assert not tool_requires_approval("edit_file", {}, {"agentMode": "ask_when_needed"})
    text, encoding, bom = _decode_edit(b"\xef\xbb\xbfone\r\ntwo\r\n")
    assert bom and encoding == "utf-8" and _match_newlines(text, "x\ny") == "x\r\ny"
    assert _patched_text("a=1\nb=2\n", [("a=1", "a=3"), ("b=2", "b=4")]) == "a=3\nb=4\n"
    return "apply_patch, ревизии, кодировки, интернет и подтверждения работают"


def _check_mcp() -> str:
    from plainchat.core.mcp import _definition

    definition, meta = _definition("fs", {
        "name": "read_file",
        "description": "Read",
        "inputSchema": {"type": "object", "properties": {}},
        "annotations": {"readOnlyHint": True},
    })
    assert definition["function"]["name"] == "mcp__fs__read_file"
    assert meta["readOnly"] and meta["tool"] == "read_file"
    return "MCP tools/list преобразуется в OpenAI tools"


def _check_markdown() -> str:
    from plainchat.core.markdown_render import render_markdown

    html = render_markdown("**a** https://example.com\n\n| x |\n|---|\n| y |").html
    assert "<strong>" in html and "<table" in html and 'href="https://example.com"' in html
    return "таблицы и ссылки работают"


def _check_metering() -> str:
    from plainchat.core.metering import Rates, Usage

    usage = Usage.from_api({
        "prompt_tokens": 105,
        "completion_tokens": 20,
        "prompt_tokens_details": {"cached_tokens": 40},
        "cache_creation_input_tokens": 5,
    })
    assert usage == Usage(input=60, output=20, cache_read=40, cache_write=5)
    cost = Rates(100, 200, 10, 150).cost(usage)
    assert abs(cost - 0.01115) < 1e-9
    return "usage, кэш и рублёвые тарифы рассчитываются"


def _check_context() -> str:
    from plainchat.core.context import TOOL_STUB, build_api_messages, strip_cache_control
    from plainchat.core.project_files import context_relevance

    assert context_relevance("app/src/main/AndroidManifest.xml") == 0
    assert context_relevance("app/src/main/java/example/MainActivity.kt") == 1
    assert context_relevance("app/src/main/res/values/strings.xml") == 2
    assert context_relevance("README.md") == 3
    assert context_relevance("app/build/outputs/app.apk") is None

    exchange = [
        {"role": "tool", "tool_call_id": str(number), "content": f"output {number}"}
        for number in range(6)
    ]
    history = [{"id": "a", "role": "assistant", "text": "done", "exchange": exchange}]
    files = [{"name": name, "text": "x" * 5000} for name in ("b.py", "a.py")]
    messages = build_api_messages(history, "static", files=files, anthropic_cache=True)
    assert messages[0]["role"] == "system"
    assert 'name="a.py"' in messages[1]["content"][0]["text"]
    assert 'name="b.py"' in messages[1]["content"][1]["text"]
    assert messages[1]["content"][-1].get("cache_control")
    assert sum(message.get("content") == TOOL_STUB for message in messages) == 2
    cleaned = strip_cache_control(messages)
    assert "cache_control" not in str(cleaned)
    return "префикс, кэш, очистка tool_result и автовыбор файлов работают"


def run(report_path: str, window_factory: Callable[[], Any]) -> int:
    """Запускает проверки, пишет отчёт в JSON и возвращает код завершения процесса."""
    results: dict[str, dict[str, Any]] = {}

    def check(name: str, function: Callable[[], str]) -> None:
        try:
            results[name] = {"ok": True, "detail": function()}
        except Exception as err:  # noqa: BLE001 — в отчёт должна попасть любая поломка
            results[name] = {"ok": False, "detail": f"{type(err).__name__}: {err}"}

    def check_window() -> str:
        window = window_factory()
        image = window.grab().toImage()
        assert image.width() > 0, "окно не отрисовалось"
        screenshot = Path(report_path).with_suffix(".png")
        window.grab().save(str(screenshot))
        window.shut_down()
        return f"окно {image.width()}x{image.height()}"

    check("documents", _check_documents)
    check("metering", _check_metering)
    check("context", _check_context)
    check("keyvault", _check_keyvault)
    check("profiles", _check_profiles)
    check("agent", _check_agent)
    check("mcp", _check_mcp)
    check("markdown", _check_markdown)
    check("image_formats", _check_image_formats)
    check("translation", _check_translation)
    check("window", check_window)
    check("network", _check_network)

    report = {"frozen": bool(getattr(sys, "frozen", False)), "python": sys.version.split()[0], "checks": results}
    Path(report_path).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if all(item["ok"] for item in results.values()) else 1
