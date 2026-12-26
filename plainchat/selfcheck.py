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
    from plainchat.core.mcp import McpManager, _definition, protect_mcp_servers, runtime_mcp_servers
    from plainchat.core.net_security import validate_endpoint_url

    definition, meta = _definition("fs", {
        "name": "read_file",
        "description": "Read",
        "inputSchema": {"type": "object", "properties": {}},
        "annotations": {"readOnlyHint": True},
    })
    name = definition["function"]["name"]
    assert name == "mcp__fs__read_file"
    assert meta["readOnly"] and meta["tool"] == "read_file"
    manager = McpManager([])
    manager.meta[name] = {**meta, "config": {}}
    assert manager.requires_approval(name, {"agentMode": "ask"})
    manager.meta[name]["config"]["trustedReadOnly"] = True
    assert not manager.requires_approval(name, {"agentMode": "ask"})

    class MemoryVault:
        def __init__(self) -> None:
            self.values = {}

        def write(self, value: str, slot: str) -> None:
            self.values[slot] = value

        def read(self, slot: str) -> str:
            return self.values.get(slot, "")

        def clear(self, slot: str) -> None:
            self.values.pop(slot, None)

    vault = MemoryVault()
    protected, changed = protect_mcp_servers(
        [{"name": "remote", "headers": {"Authorization": "Bearer test-token"}}], vault
    )
    assert changed and "headers" not in protected[0] and "test-token" not in str(protected)
    runtime = runtime_mcp_servers(protected, vault)
    assert runtime[0]["headers"]["Authorization"] == "Bearer test-token"
    validate_endpoint_url("https://example.com")
    validate_endpoint_url("http://127.0.0.1")
    validate_endpoint_url("http://example.com", allow_insecure_http=True)
    for url in ("http://example.com", "ftp://example.com"):
        try:
            validate_endpoint_url(url)
        except ValueError:
            pass
        else:
            raise AssertionError(f"Небезопасный адрес принят: {url}")
    return "MCP tools/list, подтверждения, HTTPS и DPAPI-ссылки на секреты работают"


def _check_markdown() -> str:
    from plainchat.core.markdown_render import render_markdown

    html = render_markdown("**a** https://example.com\n\n| x |\n|---|\n| y |").html
    assert "<strong>" in html and "<table" in html and 'href="https://example.com"' in html
    return "таблицы и ссылки работают"


def _check_voice(report_directory: Path) -> str:
    import array
    import math
    import tempfile
    import wave

    from plainchat.core.audio_trim import export_clip, load_audio_peaks
    from plainchat.core.vocal_separate import DEFAULT_MODEL, vocal_model_directory
    from plainchat.core.voice_compare import ComparisonReport, MODEL_FILES, VoiceComparisonEngine, model_directory

    directory = model_directory()
    missing = [name for name in MODEL_FILES if not (directory / name).is_file()]
    assert not missing, f"нет файлов модели: {missing}"
    vocal_directory = vocal_model_directory()
    assert (vocal_directory / DEFAULT_MODEL).is_file(), "нет модели BS-RoFormer"
    assert (vocal_directory / DEFAULT_MODEL.replace(".ckpt", ".yaml")).is_file(), "нет конфигурации BS-RoFormer"
    report = ComparisonReport(3, 3, 0.6, 0.5, 0.7, "CPU", 1.0)
    assert report.pair_count == 9 and report.verdict == "Скорее один голос"
    assert "0.6000" in report.as_text()

    def write_wav(path: Path, scale: float) -> None:
        samples = array.array("h", (
            int(12000 * scale * (math.sin(2 * math.pi * 220 * index / 16000)
            + 0.3 * math.sin(2 * math.pi * 440 * index / 16000)))
            for index in range(32000)
        ))
        if sys.byteorder != "little":
            samples.byteswap()
        with wave.open(str(path), "wb") as output:
            output.setnchannels(1)
            output.setsampwidth(2)
            output.setframerate(16000)
            output.writeframes(samples.tobytes())

    with tempfile.TemporaryDirectory(prefix="voice-check-", dir=report_directory) as temporary:
        work = Path(temporary)
        reference = work / "reference.wav"
        target = work / "target.wav"
        write_wav(reference, 1.0)
        write_wav(target, 0.9)
        peaks = load_audio_peaks(reference)
        assert len(peaks.minima) > 1 and abs(peaks.duration - 2.0) < 0.001
        clip = export_clip(reference, work / "clip.wav", 0.25, 1.75)
        import soundfile

        with soundfile.SoundFile(str(clip)) as exported:
            assert exported.samplerate == 16000 and exported.channels == 1 and exported.frames == 24000
        result = VoiceComparisonEngine(work / "cache").compare([reference], [target])
        assert result.score > 0.99, result.score
    return f"реальный инференс ECAPA-TDNN: {result.score:.4f}, {result.device_name}; обрезка WAV работает"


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
        window.close()
        window.deleteLater()
        from PySide6.QtWidgets import QApplication

        QApplication.processEvents()
        return f"окно {image.width()}x{image.height()}"

    def check_voice_window() -> str:
        from plainchat.ui.voice_window import VoiceWindow

        window = VoiceWindow(Path(report_path).parent / "voice-check")
        image = window.grab().toImage()
        assert image.width() > 0 and window.reference_list.count() == 0
        window.shut_down()
        window.close()
        window.deleteLater()
        from PySide6.QtWidgets import QApplication

        QApplication.processEvents()
        return f"окно сравнения голосов {image.width()}x{image.height()}"

    def check_trim_window() -> str:
        from plainchat.ui.audio_trim_window import AudioTrimWindow

        window = AudioTrimWindow(
            Path(report_path).parent / "trim-check",
            add_reference=lambda _path: True,
            add_target=lambda _path: True,
        )
        image = window.grab().toImage()
        assert image.width() > 0 and not window.download_button.isEnabled()
        window.shut_down()
        window.close()
        window.deleteLater()
        from PySide6.QtWidgets import QApplication

        QApplication.processEvents()
        return f"окно обрезки аудио {image.width()}x{image.height()}"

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
    check("voice", lambda: _check_voice(Path(report_path).resolve().parent))
    check("voice_window", check_voice_window)
    check("trim_window", check_trim_window)
    check("window", check_window)
    check("network", _check_network)

    report = {"frozen": bool(getattr(sys, "frozen", False)), "python": sys.version.split()[0], "checks": results}
    Path(report_path).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if all(item["ok"] for item in results.values()) else 1
