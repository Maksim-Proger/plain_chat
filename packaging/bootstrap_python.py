"""Загружает переносимый Python 3.12 в .tools для воспроизводимой сборки."""

from __future__ import annotations

import hashlib
import urllib.request
import zipfile
from pathlib import Path

VERSION = "3.12.10"
ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / ".tools"
DESTINATION = TOOLS / f"python-{VERSION}"
URL = f"https://www.nuget.org/api/v2/package/python/{VERSION}"
EXPECTED_SHA256 = "0eb85c2dfccccf1b17352de4c397f69194035b7d37149eacc16f1147d93de3b8"


def main() -> None:
    executable = DESTINATION / "tools" / "python.exe"
    if executable.is_file():
        print(f"Python {VERSION}: {executable}")
        return
    TOOLS.mkdir(exist_ok=True)
    archive = TOOLS / f"python-{VERSION}.nupkg"
    temporary = archive.with_suffix(".part")
    with urllib.request.urlopen(URL, timeout=120) as response, temporary.open("wb") as output:
        while chunk := response.read(1024 * 1024):
            output.write(chunk)
    digest = hashlib.sha256(temporary.read_bytes()).hexdigest()
    if digest != EXPECTED_SHA256:
        temporary.unlink(missing_ok=True)
        raise RuntimeError("Контрольная сумма пакета Python не совпала")
    print(f"Загружен Python {VERSION}, SHA-256: {digest}")
    with zipfile.ZipFile(temporary) as package:
        package.extractall(DESTINATION)
    temporary.replace(archive)
    if not executable.is_file():
        raise RuntimeError(f"В пакете нет {executable}")
    print(f"Переносимый Python распакован: {executable}")


if __name__ == "__main__":
    main()
