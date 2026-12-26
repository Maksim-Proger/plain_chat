"""Хранение ключей API и секретных заголовков MCP, зашифрованных средствами Windows (DPAPI).

Расшифровать файлы может только та же учётная запись Windows на этом компьютере.
"""

from __future__ import annotations

import ctypes
import re
from ctypes import wintypes
from pathlib import Path

CRYPTPROTECT_UI_FORBIDDEN = 0x1


class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]


def _blob_from(data: bytes) -> tuple[_Blob, ctypes.Array]:
    # Буфер возвращается вместе со структурой, иначе сборщик мусора освободит его раньше времени.
    buffer = ctypes.create_string_buffer(data, len(data))
    return _Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char))), buffer


def _take_bytes(blob: _Blob) -> bytes:
    try:
        return ctypes.string_at(blob.data, blob.size)
    finally:
        ctypes.windll.kernel32.LocalFree(blob.data)


def protect(data: bytes) -> bytes:
    source, _buffer = _blob_from(data)
    result = _Blob()
    if not ctypes.windll.crypt32.CryptProtectData(
        ctypes.byref(source), None, None, None, None, CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(result)
    ):
        raise OSError("Не удалось зашифровать ключ средствами Windows")
    return _take_bytes(result)


def unprotect(data: bytes) -> bytes:
    source, _buffer = _blob_from(data)
    result = _Blob()
    if not ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(source), None, None, None, None, CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(result)
    ):
        raise OSError("Не удалось расшифровать ключ")
    return _take_bytes(result)


class KeyVault:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def key_path(self, slot: str = "basic") -> Path:
        if slot == "basic":
            return self.path
        if slot == "strong":
            return self.path.with_name(f"{self.path.stem}-strong{self.path.suffix}")
        if re.fullmatch(r"mcp-[0-9a-f]{32}", slot):
            return self.path.with_name(f"{slot}.dpapi")
        raise ValueError(f"Неизвестный профиль ключа: {slot}")

    def read(self, slot: str = "basic") -> str:
        """Возвращает ключ профиля; до отдельной настройки усиленный использует основной."""
        path = self.key_path(slot)
        if slot == "strong" and not path.exists():
            path = self.path
        try:
            return unprotect(path.read_bytes()).decode("utf-8")
        except (OSError, UnicodeDecodeError):
            return ""

    def write(self, key: str, slot: str = "basic") -> None:
        self.key_path(slot).write_bytes(protect(key.encode("utf-8")))

    def clear(self, slot: str = "basic") -> None:
        self.key_path(slot).unlink(missing_ok=True)
