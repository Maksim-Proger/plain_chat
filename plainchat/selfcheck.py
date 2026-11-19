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


def _check_markdown() -> str:
    from plainchat.core.markdown_render import render_markdown

    html = render_markdown("**a** https://example.com\n\n| x |\n|---|\n| y |").html
    assert "<strong>" in html and "<table" in html and 'href="https://example.com"' in html
    return "таблицы и ссылки работают"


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
    check("keyvault", _check_keyvault)
    check("markdown", _check_markdown)
    check("image_formats", _check_image_formats)
    check("translation", _check_translation)
    check("window", check_window)
    check("network", _check_network)

    report = {"frozen": bool(getattr(sys, "frozen", False)), "python": sys.version.split()[0], "checks": results}
    Path(report_path).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if all(item["ok"] for item in results.values()) else 1
