"""Локальное сравнение вокальных фрагментов с помощью ECAPA-TDNN."""

from __future__ import annotations

import hashlib
import os
import statistics
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MAX_FILES_PER_GROUP = 5
MAX_AUDIO_SECONDS = 10.0
MIN_AUDIO_SECONDS = 1.0
SAMPLE_RATE = 16000
SAME_SPEAKER_THRESHOLD = 0.50
DIFFERENT_SPEAKER_THRESHOLD = 0.25
AUDIO_EXTENSIONS = {".wav", ".mp3", ".flac", ".ogg"}
MODEL_FILES = (
    "hyperparams.yaml",
    "embedding_model.ckpt",
    "mean_var_norm_emb.ckpt",
    "classifier.ckpt",
    "label_encoder.txt",
    "custom.py",
)


class VoiceComparisonError(Exception):
    pass


class AudioInputError(VoiceComparisonError):
    pass


class ComparisonCancelled(VoiceComparisonError):
    pass


@dataclass(frozen=True)
class ComparisonReport:
    reference_count: int
    target_count: int
    score: float
    minimum: float
    maximum: float
    device_name: str
    elapsed_seconds: float
    fallback_reason: str = ""

    @property
    def pair_count(self) -> int:
        return self.reference_count * self.target_count

    @property
    def verdict(self) -> str:
        if self.score >= SAME_SPEAKER_THRESHOLD:
            return "Скорее один голос"
        if self.score < DIFFERENT_SPEAKER_THRESHOLD:
            return "Скорее разные голоса"
        return "Результат неопределённый"

    @property
    def explanation(self) -> str:
        if self.pair_count == 1:
            return "Для оценки устойчивости добавьте 3–5 фрагментов с каждой стороны."
        spread = self.maximum - self.minimum
        if spread <= 0.15:
            return "Сходство устойчиво между разными фрагментами."
        if spread <= 0.30:
            return "Есть умеренный разброс между фрагментами."
        return "Большой разброс: проверьте наличие бэк-вокала, пауз и посторонних голосов."

    def as_text(self) -> str:
        lines = [
            f"Итог: {self.verdict}",
            f"Медианное сходство: {self.score:.4f}",
            f"Диапазон: {self.minimum:.4f}…{self.maximum:.4f}",
            f"Сравнено пар: {self.pair_count} ({self.reference_count} × {self.target_count})",
            f"Устройство: {self.device_name}",
            f"Время обработки: {self.elapsed_seconds:.1f} с",
            self.explanation,
        ]
        if self.fallback_reason:
            lines.append(f"CUDA недоступна, выполнен расчёт на CPU: {self.fallback_reason}")
        lines.append("Оценка ориентировочная: модель обучена на речи, поэтому пение может менять пороги сходства.")
        return "\n".join(lines)


def model_directory() -> Path:
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS")) / "plainchat" / "assets" / "voice_model"
    return Path(__file__).resolve().parents[2] / ".tools" / "voice_model"


def validate_inputs(reference_files: Sequence[str | Path], target_files: Sequence[str | Path]) -> None:
    groups = (("эталонные", "эталонных", reference_files), ("проверяемые", "проверяемых", target_files))
    for accusative, genitive, files in groups:
        if not files:
            raise AudioInputError(f"Добавьте {accusative} фрагменты.")
        if len(files) > MAX_FILES_PER_GROUP:
            raise AudioInputError(f"Можно выбрать не более {MAX_FILES_PER_GROUP} {genitive} фрагментов.")
        for raw_path in files:
            path = Path(raw_path)
            if path.suffix.lower() not in AUDIO_EXTENSIONS:
                raise AudioInputError(f"Неподдерживаемый формат: {path.name}")
            if not path.is_file():
                raise AudioInputError(f"Файл не найден: {path}")
    reference_paths = {Path(path).resolve() for path in reference_files}
    target_paths = {Path(path).resolve() for path in target_files}
    if reference_paths & target_paths:
        raise AudioInputError("Один и тот же файл нельзя использовать как эталон и как проверяемый фрагмент.")


class VoiceComparisonEngine:
    def __init__(
        self,
        cache_dir: str | Path,
        *,
        progress: Callable[[str, int, int], None] | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> None:
        self.cache_dir = Path(cache_dir)
        self.embeddings_dir = self.cache_dir / "embeddings"
        self.progress = progress or (lambda _message, _done, _total: None)
        self.cancelled = cancelled or (lambda: False)

    def compare(
        self,
        reference_files: Sequence[str | Path],
        target_files: Sequence[str | Path],
    ) -> ComparisonReport:
        validate_inputs(reference_files, target_files)
        self.embeddings_dir.mkdir(parents=True, exist_ok=True)
        started = time.monotonic()
        try:
            return self._compare_on_device(reference_files, target_files, "cuda", started)
        except RuntimeError as cuda_error:
            self.progress("CUDA не сработала, переключаюсь на CPU", 0, 1)
            try:
                report = self._compare_on_device(reference_files, target_files, "cpu", started, force_cpu=True)
            except ComparisonCancelled:
                raise
            except Exception as cpu_error:
                raise VoiceComparisonError(
                    f"Ошибка CUDA: {cuda_error}; расчёт на CPU также не удался: {cpu_error}"
                ) from cpu_error
            return ComparisonReport(
                **{**report.__dict__, "fallback_reason": str(cuda_error).splitlines()[0][:240]}
            )

    def _compare_on_device(
        self,
        reference_files: Sequence[str | Path],
        target_files: Sequence[str | Path],
        requested_device: str,
        started: float,
        *,
        force_cpu: bool = False,
    ) -> ComparisonReport:
        import torch

        device, device_name, batch_size = self._select_device(torch, requested_device, force_cpu)
        try:
            classifier = self._load_classifier(device)
            total = len(reference_files) + len(target_files)
            references = self._embeddings(classifier, reference_files, batch_size, 0, total)
            targets = self._embeddings(classifier, target_files, batch_size, len(reference_files), total)
            scores = torch.mm(references, targets.transpose(0, 1)).flatten().tolist()
        except RuntimeError:
            if device == "cuda":
                torch.cuda.empty_cache()
            raise
        if not scores:
            raise VoiceComparisonError("Не удалось получить результаты сравнения.")
        self.progress("Готово", total, total)
        return ComparisonReport(
            reference_count=len(reference_files),
            target_count=len(target_files),
            score=float(statistics.median(scores)),
            minimum=float(min(scores)),
            maximum=float(max(scores)),
            device_name=device_name,
            elapsed_seconds=time.monotonic() - started,
        )

    def _select_device(self, torch: Any, requested: str, force_cpu: bool) -> tuple[str, str, int]:
        if requested == "cuda" and not force_cpu:
            if not torch.cuda.is_available():
                raise RuntimeError("CUDA-устройство не обнаружено")
            major, minor = torch.cuda.get_device_capability(0)
            architectures = torch.cuda.get_arch_list()
            if architectures and f"sm_{major}{minor}" not in architectures:
                raise RuntimeError(f"сборка PyTorch не поддерживает compute capability {major}.{minor}")
            torch.empty(1, device="cuda")
            free_bytes, _total_bytes = torch.cuda.mem_get_info(0)
            batch_size = 8 if free_bytes >= 8 * 1024**3 else 4 if free_bytes >= 4 * 1024**3 else 2
            return "cuda", f"{torch.cuda.get_device_name(0)} / CUDA", batch_size
        return "cpu", "CPU", 4

    def _load_classifier(self, device: str) -> Any:
        model_dir = model_directory()
        missing = [name for name in MODEL_FILES if not (model_dir / name).is_file()]
        if missing:
            raise VoiceComparisonError(f"Локальная модель не найдена: {model_dir}. Отсутствует: {', '.join(missing)}")
        os.environ["HF_HUB_OFFLINE"] = "1"
        os.environ["TRANSFORMERS_OFFLINE"] = "1"
        from speechbrain.inference.speaker import EncoderClassifier
        from speechbrain.utils.fetching import LocalStrategy

        runtime_dir = self.cache_dir / "runtime"
        runtime_dir.mkdir(parents=True, exist_ok=True)
        return EncoderClassifier.from_hparams(
            source=str(model_dir),
            savedir=str(runtime_dir),
            hparams_file="hyperparams.yaml",
            overrides={"pretrained_path": str(model_dir)},
            run_opts={"device": device},
            local_strategy=LocalStrategy.COPY,
        )

    def _embeddings(
        self,
        classifier: Any,
        files: Sequence[str | Path],
        batch_size: int,
        completed: int,
        total: int,
    ) -> Any:
        import torch
        import torch.nn.functional as functional

        embeddings: dict[int, Any] = {}
        pending: list[tuple[int, Path, Path, Any]] = []
        for index, raw_path in enumerate(files):
            self._check_cancelled()
            path = Path(raw_path)
            cache_file = self.embeddings_dir / f"{self._cache_key(path)}.pt"
            cached = self._read_cache(cache_file)
            if cached is not None:
                embeddings[index] = cached
                completed += 1
                self.progress(f"Из кэша: {path.name}", completed, total)
            else:
                clip = self._load_clip(path)
                pending.append((index, path, cache_file, clip))

        for start in range(0, len(pending), batch_size):
            self._check_cancelled()
            batch = pending[start:start + batch_size]
            clips = [item[3] for item in batch]
            lengths = torch.tensor([clip.shape[1] for clip in clips], dtype=torch.int64)
            longest = int(lengths.max().item())
            signals = torch.zeros(len(clips), longest, dtype=torch.float32)
            for row, clip in enumerate(clips):
                signals[row, :clip.shape[1]] = clip[0]
            with torch.inference_mode():
                encoded = classifier.encode_batch(signals, wav_lens=lengths / longest).squeeze(1)
                encoded = functional.normalize(encoded, p=2, dim=1).detach().cpu()
            for row, (index, path, cache_file, _clip) in enumerate(batch):
                embedding = encoded[row]
                temporary = cache_file.with_suffix(".tmp")
                torch.save(embedding, temporary)
                os.replace(temporary, cache_file)
                embeddings[index] = embedding
                completed += 1
                self.progress(f"Обработан: {path.name}", completed, total)
        return torch.stack([embeddings[index] for index in range(len(files))])

    def _load_clip(self, path: Path) -> Any:
        import soundfile
        import torch
        import torchaudio

        try:
            samples, sample_rate = soundfile.read(str(path), dtype="float32", always_2d=True)
            signal = torch.from_numpy(samples.T).contiguous()
        except Exception as error:
            raise AudioInputError(f"Не удалось прочитать {path.name}: {error}") from error
        if signal.shape[0] > 1:
            signal = signal.mean(dim=0, keepdim=True)
        if sample_rate != SAMPLE_RATE:
            signal = torchaudio.functional.resample(signal, sample_rate, SAMPLE_RATE)
        signal = signal[:, :int(SAMPLE_RATE * MAX_AUDIO_SECONDS)].to(dtype=torch.float32)
        if signal.shape[1] < int(SAMPLE_RATE * MIN_AUDIO_SECONDS):
            raise AudioInputError(f"{path.name}: нужен фрагмент длительностью не менее {MIN_AUDIO_SECONDS:.0f} с.")
        return signal.contiguous()

    def _read_cache(self, path: Path) -> Any | None:
        if not path.is_file():
            return None
        import torch

        try:
            embedding = torch.load(path, map_location="cpu", weights_only=True)
            if embedding.shape == (192,) and torch.isfinite(embedding).all():
                return embedding
        except (OSError, RuntimeError, ValueError, EOFError):
            pass
        return None

    @staticmethod
    def _cache_key(path: Path) -> str:
        digest = hashlib.sha256(b"plainchat-ecapa-v1-16k-mono-10s\0")
        with path.open("rb") as source:
            while chunk := source.read(1024 * 1024):
                digest.update(chunk)
        return digest.hexdigest()

    def _check_cancelled(self) -> None:
        if self.cancelled():
            raise ComparisonCancelled("Сравнение отменено.")
