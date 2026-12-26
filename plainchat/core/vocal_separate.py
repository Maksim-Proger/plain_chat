"""Локальное извлечение вокальной дорожки с помощью BS-RoFormer."""

from __future__ import annotations

import logging
import os
import re
import sys
from pathlib import Path

DEFAULT_MODEL = "model_bs_roformer_ep_317_sdr_12.9755.ckpt"


class VocalSeparationError(Exception):
    pass


def vocal_model_directory() -> Path:
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS")) / "plainchat" / "assets" / "vocal_model"
    return Path(__file__).resolve().parents[2] / ".tools" / "vocal_model"


def next_vocal_path(source: str | Path, destination_dir: str | Path) -> Path:
    stem = re.sub(r"[^\w.-]+", "_", Path(source).stem, flags=re.UNICODE).strip("._") or "audio"
    directory = Path(destination_dir)
    number = 1
    while True:
        candidate = directory / f"{stem[:60]}_vocals_{number:03d}.wav"
        if not candidate.exists():
            return candidate
        number += 1


class VocalSeparationEngine:
    def __init__(self, model_dir: str | Path | None = None) -> None:
        self.model_dir = Path(model_dir) if model_dir is not None else vocal_model_directory()

    def separate(self, source: str | Path, destination: str | Path) -> Path:
        import torch

        destination_path = Path(destination)
        destination_path.parent.mkdir(parents=True, exist_ok=True)
        self.model_dir.mkdir(parents=True, exist_ok=True)
        if torch.cuda.is_available():
            try:
                return self._separate(source, destination_path, use_gpu=True)
            except RuntimeError:
                torch.cuda.empty_cache()
        return self._separate(source, destination_path, use_gpu=False)

    def _separate(self, source: str | Path, destination: Path, *, use_gpu: bool) -> Path:
        import soundfile
        from audio_separator.separator import Separator

        try:
            samples, sample_rate = soundfile.read(str(source), dtype="float32", always_2d=True)
        except Exception as error:
            raise VocalSeparationError(f"Не удалось прочитать аудиофайл: {error}") from error
        class NumpySeparator(Separator):
            def check_ffmpeg_installed(self):
                return None

        separator = NumpySeparator(
            log_level=logging.WARNING,
            model_file_dir=str(self.model_dir),
            output_dir=str(destination.parent),
            output_format="WAV",
            output_single_stem="Vocals",
            use_soundfile=True,
            use_native_fp16=use_gpu,
        )
        if not use_gpu:
            separator.torch_device = separator.torch_device_cpu
        try:
            separator.load_model(model_filename=DEFAULT_MODEL)
            stems = separator.separate_numpy(samples, sample_rate=sample_rate)
            vocals = stems["Vocals"]
            temporary = destination.with_name(f"{destination.stem}.tmp.wav")
            soundfile.write(temporary, vocals, separator.sample_rate, format="WAV", subtype="PCM_16")
            os.replace(temporary, destination)
        except RuntimeError:
            if use_gpu:
                raise
            raise VocalSeparationError("Не удалось извлечь вокал на CPU.") from None
        except Exception as error:
            raise VocalSeparationError(f"Не удалось извлечь вокал: {error}") from error
        return destination
