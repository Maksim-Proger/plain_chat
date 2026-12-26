"""Анализ формы волны и сохранение вокальных фрагментов."""

from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass
from pathlib import Path

from plainchat.core.voice_compare import AUDIO_EXTENSIONS, MAX_AUDIO_SECONDS, MIN_AUDIO_SECONDS, SAMPLE_RATE

WAVEFORM_POINTS = 6000


class AudioTrimError(Exception):
    pass


@dataclass(frozen=True)
class AudioPeaks:
    path: Path
    sample_rate: int
    frames: int
    channels: int
    minima: tuple[float, ...]
    maxima: tuple[float, ...]

    @property
    def duration(self) -> float:
        return self.frames / self.sample_rate


def load_audio_peaks(path: str | Path, max_points: int = WAVEFORM_POINTS) -> AudioPeaks:
    import numpy as np
    import soundfile

    source_path = Path(path)
    if source_path.suffix.lower() not in AUDIO_EXTENSIONS:
        raise AudioTrimError(f"Неподдерживаемый формат: {source_path.name}")
    try:
        with soundfile.SoundFile(str(source_path)) as source:
            frames = int(source.frames)
            sample_rate = int(source.samplerate)
            channels = int(source.channels)
            if frames <= 0 or sample_rate <= 0:
                raise AudioTrimError(f"Аудиофайл пуст: {source_path.name}")
            frames_per_peak = max(1, math.ceil(frames / max_points))
            peak_count = math.ceil(frames / frames_per_peak)
            minima = np.full(peak_count, np.inf, dtype=np.float64)
            maxima = np.full(peak_count, -np.inf, dtype=np.float64)
            offset = 0
            while offset < frames:
                samples = source.read(min(65536, frames - offset), dtype="float32", always_2d=True)
                if not len(samples):
                    break
                mono = samples.mean(axis=1)
                block_end = offset + len(samples)
                cursor = offset
                while cursor < block_end:
                    peak_index = cursor // frames_per_peak
                    segment_end = min(block_end, (peak_index + 1) * frames_per_peak)
                    segment = mono[cursor - offset:segment_end - offset]
                    minima[peak_index] = min(minima[peak_index], float(segment.min()))
                    maxima[peak_index] = max(maxima[peak_index], float(segment.max()))
                    cursor = segment_end
                offset = block_end
    except AudioTrimError:
        raise
    except Exception as error:
        raise AudioTrimError(f"Не удалось прочитать {source_path.name}: {error}") from error
    return AudioPeaks(
        path=source_path,
        sample_rate=sample_rate,
        frames=frames,
        channels=channels,
        minima=minima.tolist(),
        maxima=maxima.tolist(),
    )


def export_clip(source: str | Path, destination: str | Path, start: float, end: float) -> Path:
    import soundfile

    source_path = Path(source)
    destination_path = Path(destination)
    if source_path.resolve() == destination_path.resolve():
        raise AudioTrimError("Нельзя перезаписать исходный аудиофайл. Выберите другое имя.")
    if end <= start:
        raise AudioTrimError("Конец фрагмента должен быть позже начала.")
    duration = end - start
    if duration < MIN_AUDIO_SECONDS or duration > MAX_AUDIO_SECONDS + 0.001:
        raise AudioTrimError(f"Длительность фрагмента должна быть от {MIN_AUDIO_SECONDS:.0f} до {MAX_AUDIO_SECONDS:.0f} секунд.")
    destination_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination_path.with_name(f"{destination_path.stem}.tmp.wav")
    try:
        with soundfile.SoundFile(str(source_path)) as audio:
            if start < 0 or end > audio.frames / audio.samplerate + 0.001:
                raise AudioTrimError("Выделенный диапазон выходит за пределы аудиофайла.")
            first_frame = min(audio.frames - 1, max(0, round(start * audio.samplerate)))
            last_frame = min(audio.frames, max(first_frame + 1, round(end * audio.samplerate)))
            audio.seek(first_frame)
            samples = audio.read(last_frame - first_frame, dtype="float32", always_2d=True)
            sample_rate = int(audio.samplerate)
        samples = samples.mean(axis=1)
        if sample_rate != SAMPLE_RATE:
            import torch
            import torchaudio

            signal = torch.from_numpy(samples).unsqueeze(0)
            samples = torchaudio.functional.resample(signal, sample_rate, SAMPLE_RATE)[0].numpy()
        soundfile.write(temporary, samples, SAMPLE_RATE, format="WAV", subtype="PCM_16")
        os.replace(temporary, destination_path)
    except AudioTrimError:
        temporary.unlink(missing_ok=True)
        raise
    except Exception as error:
        temporary.unlink(missing_ok=True)
        raise AudioTrimError(f"Не удалось сохранить фрагмент: {error}") from error
    return destination_path


def next_clip_path(source: str | Path, clips_dir: str | Path) -> Path:
    stem = re.sub(r"[^\w.-]+", "_", Path(source).stem, flags=re.UNICODE).strip("._") or "audio"
    directory = Path(clips_dir)
    number = 1
    while True:
        candidate = directory / f"{stem[:60]}_{number:03d}.wav"
        if not candidate.exists():
            return candidate
        number += 1
