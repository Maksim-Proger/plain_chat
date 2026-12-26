"""Загружает и проверяет модель BS-RoFormer для локального извлечения вокала."""

from __future__ import annotations

import hashlib
import os
import subprocess
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DESTINATION = ROOT / ".tools" / "vocal_model"
FILES = {
    "model_bs_roformer_ep_317_sdr_12.9755.ckpt": (
        "https://github.com/TRvlvr/model_repo/releases/download/all_public_uvr_models/model_bs_roformer_ep_317_sdr_12.9755.ckpt",
        639331213,
        "5b84f37e8d444c8cb30c79d77f613a41c05868ff9c9ac6c7049c00aefae115aa",
    ),
    "model_bs_roformer_ep_317_sdr_12.9755.yaml": (
        "https://raw.githubusercontent.com/TRvlvr/application_data/main/mdx_model_data/mdx_c_configs/model_bs_roformer_ep_317_sdr_12.9755.yaml",
        2273,
        "2bfdd16c656bd9519aba757cc4f8834b7ede675eb1e00ec4772d74ae1c41af7f",
    ),
}


def valid(path: Path, size: int, expected: str) -> bool:
    if not path.is_file() or path.stat().st_size != size:
        return False
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(4 * 1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest() == expected


def main() -> None:
    DESTINATION.mkdir(parents=True, exist_ok=True)
    for name, (url, size, expected) in FILES.items():
        target = DESTINATION / name
        if valid(target, size, expected):
            print(f"Проверен: {name}")
            continue
        temporary = target.with_suffix(target.suffix + ".part")
        print(f"Загрузка: {name}", flush=True)
        try:
            subprocess.run(
                ["curl", "-L", "--fail", "--silent", "--show-error", "--retry", "3", "--output", str(temporary), url],
                check=True,
            )
        except (OSError, subprocess.CalledProcessError):
            with urllib.request.urlopen(url, timeout=120) as response, temporary.open("wb") as output:
                while chunk := response.read(1024 * 1024):
                    output.write(chunk)
        if not valid(temporary, size, expected):
            temporary.unlink(missing_ok=True)
            raise RuntimeError(f"Контрольная сумма не совпала: {name}")
        os.replace(temporary, target)
    print(f"Модель BS-RoFormer готова: {DESTINATION}")


if __name__ == "__main__":
    main()
