"""Хранение ключа API, зашифрованного средствами Windows (DPAPI).

Расшифровать файл может только та же учётная запись Windows на этом компьютере.
"""

from __future__ import annotations

import ctypes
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

    def read(self) -> str:
        """Возвращает ключ или пустую строку, если ключа нет или его нельзя расшифровать."""
        try:
            return unprotect(self.path.read_bytes()).decode("utf-8")
        except (OSError, UnicodeDecodeError):
            return ""

    def write(self, key: str) -> None:
        self.path.write_bytes(protect(key.encode("utf-8")))

    def clear(self) -> None:
        self.path.unlink(missing_ok=True)
