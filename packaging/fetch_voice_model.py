"""Загружает закреплённую ECAPA-TDNN и проверяет хеши каждого файла."""

from __future__ import annotations

import hashlib
import os
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

REVISION = "0f99f2d0ebe89ac095bcc5903c4dd8f72b367286"
BASE_URL = f"https://huggingface.co/speechbrain/spkrec-ecapa-voxceleb/resolve/{REVISION}"
ROOT = Path(__file__).resolve().parents[1]
DESTINATION = ROOT / ".tools" / "voice_model"
FILES = {
    "classifier.ckpt": (5534328, "fd9e3634fe68bd0a427c95e354c0c677374f62b3f434e45b78599950d860d535", True),
    "embedding_model.ckpt": (83316686, "0575cb64845e6b9a10db9bcb74d5ac32b326b8dc90352671d345e2ee3d0126a2", True),
    "hyperparams.yaml": (1919, "70e4cd0beb74ca08a2df9de6bd79d938670a4d15", False),
    "label_encoder.txt": (128619, "72c6fa7b170cbfd169df5e09326cd97febdf086a", False),
    "mean_var_norm_emb.ckpt": (1921, "1978c5e7f20d5ffd14c8a932a7e85a09816f3da9", False),
    "README.md": (5377, "6023cecccb30eba7ed77fea84a9e47d334dd3a6c", False),
}


def valid(path: Path, size: int, expected: str, lfs: bool) -> bool:
    if not path.is_file() or path.stat().st_size != size:
        return False
    data = path.read_bytes()
    if lfs:
        actual = hashlib.sha256(data).hexdigest()
    else:
        actual = hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
    return actual == expected


def main() -> None:
    DESTINATION.mkdir(parents=True, exist_ok=True)
    (DESTINATION / "custom.py").write_text("", encoding="utf-8")
    for name, (size, expected, lfs) in FILES.items():
        target = DESTINATION / name
        if valid(target, size, expected, lfs):
            print(f"Проверен: {name}")
            continue
        temporary = target.with_suffix(target.suffix + ".part")
        url = f"{BASE_URL}/{name}"
        print(f"Загрузка: {name}", flush=True)
        try:
            subprocess.run(
                ["curl", "-L", "--fail", "--silent", "--show-error", "--retry", "3", "--output", str(temporary), url],
                check=True,
            )
        except (OSError, subprocess.CalledProcessError):
            for attempt in range(4):
                try:
                    request = urllib.request.Request(url, headers={"User-Agent": "PlainChat-Build/2.1"})
                    with urllib.request.urlopen(request, timeout=120) as response, temporary.open("wb") as output:
                        while chunk := response.read(1024 * 1024):
                            output.write(chunk)
                    break
                except (OSError, urllib.error.URLError):
                    temporary.unlink(missing_ok=True)
                    if attempt == 3:
                        raise
                    time.sleep(2 ** attempt)
        if not valid(temporary, size, expected, lfs):
            temporary.unlink(missing_ok=True)
            raise RuntimeError(f"Контрольная сумма не совпала: {name}")
        os.replace(temporary, target)
    print(f"Локальная модель готова: {DESTINATION}")


if __name__ == "__main__":
    main()
