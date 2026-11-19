"""Превращает файлы в то, что можно отправить модели: картинки в data URL, остальное в текст."""

from __future__ import annotations

import base64
import io
import os
import zipfile
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from pypdf import PdfReader
from pypdf.errors import PdfReadError

MAX_FILE_BYTES = 50 * 1024 * 1024
MAX_IMAGE_BYTES = 20 * 1024 * 1024
MAX_ATTACHMENT_CHARS = 400_000
MAX_DOCX_XML_BYTES = 200 * 1024 * 1024

IMAGE_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}

WORD_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

# Получает файл и расширение, возвращает (новые байты, mime) или None, если менять не нужно.
ImageShrinker = Callable[[bytes, str], "tuple[bytes, str] | None"]


class AttachmentError(Exception):
    """Файл нельзя прикрепить. Текст ошибки показывается пользователю."""


def looks_binary(data: bytes) -> bool:
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return False
    return b"\0" in data[:8192]


def decode_text(data: bytes) -> str:
    """UTF-8, затем UTF-16 по метке BOM, затем Windows-1251: старые русские файлы часто в ней."""
    if data[:2] == b"\xff\xfe":
        return data[2:].decode("utf-16-le", "replace")
    if data[:2] == b"\xfe\xff":
        return data[2:].decode("utf-16-be", "replace")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1251", "replace")


def pdf_to_text(data: bytes) -> str:
    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted and not reader.decrypt(""):
        raise AttachmentError("PDF защищён паролем")
    return "\n".join(page.extract_text() or "" for page in reader.pages).strip()


def docx_to_text(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        if archive.getinfo("word/document.xml").file_size > MAX_DOCX_XML_BYTES:
            raise AttachmentError("документ слишком большой")
        root = ElementTree.fromstring(archive.read("word/document.xml"))

    def paragraph_text(paragraph: ElementTree.Element) -> str:
        parts: list[str] = []
        for node in paragraph.iter():
            if node.tag == f"{WORD_NS}t":
                parts.append(node.text or "")
            elif node.tag == f"{WORD_NS}tab":
                parts.append("\t")
            elif node.tag in (f"{WORD_NS}br", f"{WORD_NS}cr"):
                parts.append("\n")
        return "".join(parts)

    def block_lines(parent: ElementTree.Element) -> Iterable[str]:
        for child in parent:
            if child.tag == f"{WORD_NS}p":
                yield paragraph_text(child)
            elif child.tag == f"{WORD_NS}tbl":
                for row in child.iter(f"{WORD_NS}tr"):
                    cells = row.findall(f"{WORD_NS}tc")
                    yield "\t".join(
                        " ".join(paragraph_text(p) for p in cell.iter(f"{WORD_NS}p")) for cell in cells
                    )
            else:
                yield from block_lines(child)

    return "\n".join(block_lines(root)).strip()


def bytes_to_text(data: bytes, extension: str) -> str | None:
    """Возвращает текст документа или None, если это двоичный файл неизвестного формата."""
    if extension == ".pdf":
        return pdf_to_text(data)
    if extension == ".docx":
        return docx_to_text(data)
    if looks_binary(data):
        return None
    return decode_text(data)


def from_bytes(name: str, data: bytes, shrink_image: ImageShrinker | None = None) -> dict[str, Any]:
    extension = Path(name).suffix.lower()
    if len(data) > MAX_FILE_BYTES:
        raise AttachmentError("файл больше 50 МБ")

    if extension in IMAGE_MIME:
        shrunk = shrink_image(data, extension) if shrink_image else None
        content, mime = shrunk or (data, IMAGE_MIME[extension])
        if len(content) > MAX_IMAGE_BYTES:
            raise AttachmentError("изображение больше 20 МБ")
        encoded = base64.b64encode(content).decode("ascii")
        return {
            "kind": "image",
            "name": name,
            "mime": mime,
            "size": len(content),
            "dataUrl": f"data:{mime};base64,{encoded}",
        }

    try:
        text = bytes_to_text(data, extension)
    except AttachmentError:
        raise
    except (PdfReadError, zipfile.BadZipFile, KeyError, ElementTree.ParseError, ValueError) as err:
        raise AttachmentError("не удалось прочитать файл: он повреждён или защищён паролем") from err
    if text is None:
        raise AttachmentError("этот формат не поддерживается")
    if not text.strip():
        if extension == ".pdf":
            raise AttachmentError("в PDF нет текстового слоя (похоже на скан). Прикрепите страницы картинками")
        raise AttachmentError("файл пуст")
    truncated = len(text) > MAX_ATTACHMENT_CHARS
    return {
        "kind": "text",
        "name": name,
        "size": len(data),
        "truncated": truncated,
        "text": text[:MAX_ATTACHMENT_CHARS],
    }


def from_path(path: str, shrink_image: ImageShrinker | None = None) -> dict[str, Any]:
    if os.path.getsize(path) > MAX_FILE_BYTES:
        raise AttachmentError("файл больше 50 МБ")
    return from_bytes(os.path.basename(path), Path(path).read_bytes(), shrink_image)


def process_paths(paths: Iterable[str], shrink_image: ImageShrinker | None = None) -> list[dict[str, Any]]:
    """Обрабатывает выбранные пути. Папки и ошибки возвращаются отдельными элементами списка."""
    results: list[dict[str, Any]] = []
    for path in paths:
        try:
            if os.path.isdir(path):
                results.append({"kind": "folder", "path": path})
            else:
                results.append(from_path(path, shrink_image))
        except (AttachmentError, OSError) as err:
            results.append({"kind": "error", "name": os.path.basename(path), "error": str(err)})
    return results


def user_content(message: dict[str, Any]) -> str | list[dict[str, Any]]:
    """Формирует сообщение пользователя в формате chat/completions."""
    attachments = message.get("attachments") or []
    files = []
    for attachment in attachments:
        if attachment["kind"] == "text":
            name = attachment["name"].replace('"', "'")
            note = " (файл обрезан: он слишком большой)" if attachment.get("truncated") else ""
            files.append(f'<file name="{name}"{note}>\n{attachment["text"]}\n</file>')
    text = "\n\n".join(part for part in [*files, message.get("text") or ""] if part)
    images = [a for a in attachments if a["kind"] == "image"]
    if not images:
        return text
    return [
        *([{"type": "text", "text": text}] if text else []),
        *({"type": "image_url", "image_url": {"url": a["dataUrl"]}} for a in images),
    ]
