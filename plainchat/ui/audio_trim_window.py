"""Окно извлечения вокала, обрезки и пакетной передачи фрагментов."""

from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QObject, QRectF, QThread, Qt, QUrl, Signal, Slot
from PySide6.QtGui import QCloseEvent, QColor, QPainter, QPen
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from plainchat.core.audio_trim import (
    AudioPeaks,
    AudioTrimError,
    export_clip,
    load_audio_peaks,
    next_clip_path,
)
from plainchat.core.vocal_separate import next_vocal_path
from plainchat.core.voice_compare import AUDIO_EXTENSIONS, MAX_AUDIO_SECONDS, MIN_AUDIO_SECONDS

from . import theme
from .widgets import ElidedLabel

MAX_CLIPS = 5


def format_time(seconds: float) -> str:
    minutes = int(seconds // 60)
    remainder = seconds - minutes * 60
    return f"{minutes:02d}:{remainder:05.2f}"


class VocalWorker(QObject):
    finished = Signal(object)

    def __init__(self, source: Path, destination: Path) -> None:
        super().__init__()
        self.source = source
        self.destination = destination

    @Slot()
    def run(self) -> None:
        from plainchat.core.vocal_separate import VocalSeparationEngine

        try:
            result = VocalSeparationEngine().separate(self.source, self.destination)
        except Exception as error:  # noqa: BLE001 — ошибку нужно показать в окне
            self.finished.emit(error)
        else:
            self.finished.emit(result)


class WaveformWidget(QWidget):
    selection_changed = Signal(float, float)
    playhead_changed = Signal(float)

    def __init__(self) -> None:
        super().__init__()
        self.audio: AudioPeaks | None = None
        self.duration = 0.0
        self.selection_start = 0.0
        self.selection_end = 0.0
        self.playhead = 0.0
        self._drag_start: float | None = None
        self.setMinimumHeight(190)
        self.setCursor(Qt.CursorShape.CrossCursor)

    def set_audio(self, audio: AudioPeaks) -> None:
        self.audio = audio
        self.duration = audio.duration
        self.playhead = 0.0
        self._drag_start = None
        self.update()

    def set_selection(self, start: float, end: float) -> None:
        self.selection_start = start
        self.selection_end = end
        self.update()

    def set_playhead(self, position: float) -> None:
        self.playhead = max(0.0, min(position, self.duration))
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        colors = theme.colors()
        painter.fillRect(self.rect(), QColor(colors["soft"]))
        painter.setPen(QColor(colors["muted"]))
        if self.audio is None:
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Откройте аудиофайл")
            return
        width = max(1, self.width())
        height = self.height()
        start_x = self.selection_start / self.duration * width
        end_x = self.selection_end / self.duration * width
        selection_color = QColor(colors["accent"])
        selection_color.setAlpha(45)
        painter.fillRect(QRectF(start_x, 0, max(1.0, end_x - start_x), height), selection_color)
        center = height / 2
        scale = center * 0.88
        painter.setPen(QPen(QColor(colors["muted"]), 1))
        count = len(self.audio.minima)
        for x in range(width):
            index = min(count - 1, int(x / width * count))
            painter.drawLine(
                x,
                int(center - self.audio.maxima[index] * scale),
                x,
                int(center - self.audio.minima[index] * scale),
            )
        playhead_x = self.playhead / self.duration * width
        painter.setPen(QPen(QColor(colors["accent"]), 2))
        painter.drawLine(int(playhead_x), 0, int(playhead_x), height)
        painter.setPen(QColor(colors["border"]))
        painter.drawRect(self.rect().adjusted(0, 0, -1, -1))

    def _position(self, x: int) -> float:
        return max(0.0, min(1.0, x / max(1, self.width() - 1))) * self.duration

    def mousePressEvent(self, event) -> None:
        if self.audio is not None and event.button() == Qt.MouseButton.LeftButton:
            self._drag_start = self._position(event.position().toPoint().x())
            self.playhead_changed.emit(self._drag_start)
            self.set_playhead(self._drag_start)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._drag_start is not None:
            current = self._position(event.position().toPoint().x())
            start = min(self._drag_start, current)
            end = min(start + MAX_AUDIO_SECONDS, max(self._drag_start, current))
            self.selection_changed.emit(start, end)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self._drag_start is not None:
            current = self._position(event.position().toPoint().x())
            start = min(self._drag_start, current)
            end = min(start + MAX_AUDIO_SECONDS, max(self._drag_start, current))
            if end - start >= 0.1:
                self.selection_changed.emit(start, end)
            self._drag_start = None
        super().mouseReleaseEvent(event)


class WaveformArea(QScrollArea):
    def __init__(self) -> None:
        super().__init__()
        self.waveform = WaveformWidget()
        self.zoom = 1
        self.setWidget(self.waveform)
        self.setWidgetResizable(False)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setFixedHeight(214)

    def set_zoom(self, zoom: int) -> None:
        self.zoom = zoom
        self._resize_waveform()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._resize_waveform()

    def _resize_waveform(self) -> None:
        width = max(100, self.viewport().width() - 2)
        self.waveform.setFixedSize(width * self.zoom, 190)


class AudioTrimWindow(QMainWindow):
    def __init__(
        self,
        cache_dir: Path,
        *,
        add_reference: Callable[[list[str]], bool],
        add_target: Callable[[list[str]], bool],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.cache_dir = cache_dir
        self.add_reference = add_reference
        self.add_target = add_target
        self.audio: AudioPeaks | None = None
        self.selection_start = 0.0
        self.selection_end = 0.0
        self._updating = False
        self._selection_playback = False
        self._separation_thread: QThread | None = None
        self._separation_worker: VocalWorker | None = None
        self._close_after_worker = False
        self.setWindowTitle("Обрезка аудио")
        self.setMinimumSize(900, 760)
        self.resize(1000, 840)

        self.player = QMediaPlayer(self)
        self.audio_output = QAudioOutput(self)
        self.audio_output.setVolume(0.8)
        self.player.setAudioOutput(self.audio_output)
        self.player.positionChanged.connect(self._position_changed)
        self.player.playbackStateChanged.connect(self._playback_state_changed)
        self.player.errorOccurred.connect(self._playback_error)
        self._build_ui()
        self._set_controls_enabled(False)
        self._refresh_clip_controls()

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(9)

        title = QLabel("Обрезка аудио")
        title.setObjectName("settingsTitle")
        layout.addWidget(title)
        hint = QLabel(
            "Откройте песню или извлеките вокал. Каждый фрагмент 1–10 секунд попадает в список; "
            "потом весь список можно скачать или добавить в сравнение."
        )
        hint.setObjectName("settingsHint")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        file_row = QHBoxLayout()
        self.open_button = QPushButton("Открыть аудио")
        self.open_button.setObjectName("secondaryButton")
        self.open_button.clicked.connect(self.open_file)
        file_row.addWidget(self.open_button)
        self.source_combo = QComboBox()
        self.source_combo.setMinimumWidth(230)
        self.source_combo.currentIndexChanged.connect(self._source_changed)
        file_row.addWidget(self.source_combo)
        self.file_label = ElidedLabel("Файл не выбран")
        file_row.addWidget(self.file_label, 1)
        self.separate_button = QPushButton("Отделить вокал")
        self.separate_button.setObjectName("secondaryButton")
        self.separate_button.clicked.connect(self.separate_vocals)
        file_row.addWidget(self.separate_button)
        layout.addLayout(file_row)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 0)
        self.progress_bar.setVisible(False)
        layout.addWidget(self.progress_bar)

        self.waveform_area = WaveformArea()
        self.waveform_area.waveform.selection_changed.connect(self._waveform_selection)
        self.waveform_area.waveform.playhead_changed.connect(self._seek)
        layout.addWidget(self.waveform_area)
        self.position_label = QLabel("00:00.00 / 00:00.00")
        self.position_label.setObjectName("settingsHint")
        layout.addWidget(self.position_label)

        selection_row = QHBoxLayout()
        selection_row.addWidget(QLabel("Начало"))
        self.start_edit = QDoubleSpinBox()
        self.start_edit.setDecimals(2)
        self.start_edit.setSingleStep(0.1)
        self.start_edit.setSuffix(" с")
        self.start_edit.valueChanged.connect(self._start_changed)
        selection_row.addWidget(self.start_edit)
        selection_row.addWidget(QLabel("Конец"))
        self.end_edit = QDoubleSpinBox()
        self.end_edit.setDecimals(2)
        self.end_edit.setSingleStep(0.1)
        self.end_edit.setSuffix(" с")
        self.end_edit.valueChanged.connect(self._end_changed)
        selection_row.addWidget(self.end_edit)
        self.duration_label = QLabel("0.00 с")
        selection_row.addWidget(self.duration_label)
        selection_row.addStretch(1)
        selection_row.addWidget(QLabel("Масштаб"))
        self.zoom_combo = QComboBox()
        for zoom in (1, 2, 4, 8, 16):
            self.zoom_combo.addItem(f"{zoom}×", zoom)
        self.zoom_combo.currentIndexChanged.connect(lambda: self.waveform_area.set_zoom(self.zoom_combo.currentData()))
        selection_row.addWidget(self.zoom_combo)
        layout.addLayout(selection_row)

        playback_row = QHBoxLayout()
        self.play_button = QPushButton("Проиграть фрагмент")
        self.play_button.setObjectName("secondaryButton")
        self.play_button.clicked.connect(self.play_selection)
        playback_row.addWidget(self.play_button)
        self.stop_button = QPushButton("Стоп")
        self.stop_button.setObjectName("secondaryButton")
        self.stop_button.clicked.connect(self.stop_playback)
        playback_row.addWidget(self.stop_button)
        playback_row.addStretch(1)
        self.cut_button = QPushButton("Обрезать")
        self.cut_button.setObjectName("primaryButton")
        self.cut_button.clicked.connect(self.cut_clip)
        playback_row.addWidget(self.cut_button)
        layout.addLayout(playback_row)

        self.status_label = QLabel("Откройте WAV, MP3, FLAC или OGG.")
        self.status_label.setObjectName("settingsHint")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        clips_header = QHBoxLayout()
        clips_label = QLabel("Готовые отрезки")
        clips_label.setObjectName("settingsLabel")
        clips_header.addWidget(clips_label)
        self.clips_count_label = QLabel("0/5")
        clips_header.addWidget(self.clips_count_label)
        clips_header.addStretch(1)
        self.remove_clip_button = QPushButton("Удалить выбранный")
        self.remove_clip_button.setObjectName("secondaryButton")
        self.remove_clip_button.clicked.connect(self.remove_selected_clips)
        clips_header.addWidget(self.remove_clip_button)
        layout.addLayout(clips_header)
        self.clip_list = QListWidget()
        self.clip_list.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        self.clip_list.setMaximumHeight(145)
        self.clip_list.itemSelectionChanged.connect(self._refresh_clip_controls)
        layout.addWidget(self.clip_list)

        actions = QHBoxLayout()
        self.download_button = QPushButton("Скачать")
        self.download_button.setObjectName("secondaryButton")
        self.download_button.clicked.connect(self.download_clips)
        actions.addWidget(self.download_button)
        self.compare_button = QPushButton("Добавить в сравнение")
        self.compare_button.setObjectName("primaryButton")
        self.compare_button.clicked.connect(self.add_all_to_comparison)
        actions.addWidget(self.compare_button)
        layout.addLayout(actions)
        layout.addStretch(1)

    def _set_controls_enabled(self, enabled: bool) -> None:
        for widget in (
            self.source_combo,
            self.start_edit,
            self.end_edit,
            self.zoom_combo,
            self.play_button,
            self.stop_button,
            self.separate_button,
        ):
            widget.setEnabled(enabled)
        self.open_button.setEnabled(enabled or self._separation_thread is None)
        self._refresh_clip_controls()

    def _refresh_clip_controls(self) -> None:
        count = self.clip_list.count()
        busy = self._separation_thread is not None
        self.clips_count_label.setText(f"{count}/{MAX_CLIPS}")
        self.cut_button.setEnabled(self.audio is not None and count < MAX_CLIPS and not busy)
        self.remove_clip_button.setEnabled(bool(self.clip_list.selectedItems()) and not busy)
        self.download_button.setEnabled(count > 0 and not busy)
        self.compare_button.setEnabled(count > 0 and not busy)

    def open_file(self, path: str | Path | None = None) -> None:
        if path is None:
            extensions = " ".join(f"*{extension}" for extension in sorted(AUDIO_EXTENSIONS))
            selected, _filter = QFileDialog.getOpenFileName(
                self, "Открыть аудио", "", f"Аудио ({extensions});;Все файлы (*)"
            )
            if not selected:
                return
            path = selected
        self.source_combo.clear()
        self._load_audio(Path(path), register=True, kind="Исходный")

    def _load_audio(self, path: Path, *, register: bool, kind: str) -> None:
        try:
            audio = load_audio_peaks(path)
            if audio.duration < MIN_AUDIO_SECONDS:
                raise AudioTrimError("Нужен аудиофайл длительностью не менее одной секунды.")
        except AudioTrimError as error:
            QMessageBox.critical(self, "Обрезка аудио", str(error))
            return
        self.stop_playback()
        self.audio = audio
        self.player.setSource(QUrl.fromLocalFile(str(audio.path.resolve())))
        self.file_label.set_full_text(str(audio.path))
        self.waveform_area.waveform.set_audio(audio)
        self.zoom_combo.setCurrentIndex(0)
        self.waveform_area.set_zoom(1)
        self.start_edit.setRange(0, audio.duration - MIN_AUDIO_SECONDS)
        self.end_edit.setRange(MIN_AUDIO_SECONDS, audio.duration)
        self._set_selection(0.0, min(MAX_AUDIO_SECONDS, audio.duration))
        self._set_playhead(0.0)
        if register:
            self.source_combo.addItem(f"{kind}: {path.name}", str(path))
        index = self.source_combo.findData(str(path))
        if index >= 0:
            self.source_combo.blockSignals(True)
            self.source_combo.setCurrentIndex(index)
            self.source_combo.blockSignals(False)
        self._set_controls_enabled(True)
        self.status_label.setText(
            f"Длительность: {format_time(audio.duration)}; {audio.sample_rate} Гц; каналов: {audio.channels}."
        )

    def _source_changed(self, index: int) -> None:
        if index >= 0:
            path = Path(self.source_combo.itemData(index))
            kind = "Вокал" if "_vocals_" in path.stem else "Исходный"
            self._load_audio(path, register=False, kind=kind)

    def separate_vocals(self) -> None:
        if self.audio is None or self._separation_thread is not None:
            return
        source = self.audio.path
        destination = next_vocal_path(source, self.cache_dir / "separated")
        self._separation_thread = QThread(self)
        self._separation_worker = VocalWorker(source, destination)
        self._separation_worker.moveToThread(self._separation_thread)
        self._separation_thread.started.connect(self._separation_worker.run)
        self._separation_worker.finished.connect(self._on_separation_finished)
        self._separation_worker.finished.connect(self._separation_worker.deleteLater)
        self._separation_worker.finished.connect(self._separation_thread.quit)
        self._separation_thread.finished.connect(self._on_separation_thread_finished)
        self.progress_bar.setVisible(True)
        self._set_controls_enabled(False)
        self.open_button.setEnabled(False)
        self.status_label.setText("Извлечение вокала на этом компьютере…")
        self._separation_thread.start()

    @Slot(object)
    def _on_separation_finished(self, result: object) -> None:
        if self._close_after_worker:
            return
        if isinstance(result, Path):
            self._load_audio(result, register=True, kind="Вокал")
            self.status_label.setText(f"Вокал извлечён: {result.name}")
        elif isinstance(result, Exception):
            self.status_label.setText("Не удалось извлечь вокал.")
            QMessageBox.critical(self, "Извлечение вокала", str(result))

    @Slot()
    def _on_separation_thread_finished(self) -> None:
        if self._separation_thread is not None:
            self._separation_thread.deleteLater()
        self._separation_worker = None
        self._separation_thread = None
        self.progress_bar.setVisible(False)
        self._set_controls_enabled(self.audio is not None)
        if self._close_after_worker:
            self.close()

    def _set_selection(self, start: float, end: float) -> None:
        if self.audio is None:
            return
        if end < start:
            start, end = end, start
        start = max(0.0, min(start, self.audio.duration))
        end = max(0.0, min(end, self.audio.duration))
        if end - start > MAX_AUDIO_SECONDS:
            end = start + MAX_AUDIO_SECONDS
        if end - start < MIN_AUDIO_SECONDS:
            end = min(self.audio.duration, start + MIN_AUDIO_SECONDS)
            start = max(0.0, end - MIN_AUDIO_SECONDS)
        self.selection_start = start
        self.selection_end = min(end, start + MAX_AUDIO_SECONDS)
        self._updating = True
        self.start_edit.setValue(self.selection_start)
        self.end_edit.setValue(self.selection_end)
        self._updating = False
        self.duration_label.setText(f"{self.selection_end - self.selection_start:.2f} с")
        self.waveform_area.waveform.set_selection(self.selection_start, self.selection_end)

    def _waveform_selection(self, start: float, end: float) -> None:
        self._set_selection(start, end)

    def _start_changed(self, value: float) -> None:
        if not self._updating:
            end = max(value + MIN_AUDIO_SECONDS, self.selection_end)
            if end - value > MAX_AUDIO_SECONDS:
                end = value + MAX_AUDIO_SECONDS
            self._set_selection(value, end)

    def _end_changed(self, value: float) -> None:
        if not self._updating:
            start = min(value - MIN_AUDIO_SECONDS, self.selection_start)
            if value - start > MAX_AUDIO_SECONDS:
                start = value - MAX_AUDIO_SECONDS
            self._set_selection(start, value)

    def _seek(self, position: float) -> None:
        self.player.setPosition(round(position * 1000))
        self._set_playhead(position)

    def _set_playhead(self, position: float) -> None:
        duration = self.audio.duration if self.audio is not None else 0.0
        self.waveform_area.waveform.set_playhead(position)
        self.position_label.setText(f"{format_time(position)} / {format_time(duration)}")

    def play_selection(self) -> None:
        if self.audio is None:
            return
        self._selection_playback = True
        self.player.setPosition(round(self.selection_start * 1000))
        self.player.play()
        self.status_label.setText("Проигрывается выбранный фрагмент.")

    def stop_playback(self) -> None:
        self._selection_playback = False
        self.player.stop()
        self._set_playhead(0.0)
        if self.audio is not None:
            self.status_label.setText("Воспроизведение остановлено.")

    def _position_changed(self, milliseconds: int) -> None:
        position = milliseconds / 1000
        self._set_playhead(position)
        if self._selection_playback and milliseconds >= round(self.selection_end * 1000):
            self._selection_playback = False
            self.player.pause()
            self.status_label.setText("Фрагмент проигран.")

    def _playback_state_changed(self, state: QMediaPlayer.PlaybackState) -> None:
        if state == QMediaPlayer.PlaybackState.StoppedState:
            self._selection_playback = False

    def _playback_error(self, _error: QMediaPlayer.Error, message: str) -> None:
        self._selection_playback = False
        self.status_label.setText(f"Ошибка воспроизведения: {message}")

    def cut_clip(self) -> None:
        if self.audio is None or self.clip_list.count() >= MAX_CLIPS:
            return
        destination = next_clip_path(self.audio.path, self.cache_dir / "clips")
        try:
            exported = export_clip(self.audio.path, destination, self.selection_start, self.selection_end)
        except AudioTrimError as error:
            QMessageBox.critical(self, "Обрезка аудио", str(error))
            return
        item = QListWidgetItem(f"{exported.name} — {self.selection_end - self.selection_start:.2f} с")
        item.setData(Qt.ItemDataRole.UserRole, str(exported))
        item.setToolTip(str(exported))
        self.clip_list.addItem(item)
        self.status_label.setText(f"Фрагмент добавлен в список: {exported.name}")
        self._refresh_clip_controls()

    def remove_selected_clips(self) -> None:
        for item in self.clip_list.selectedItems():
            Path(item.data(Qt.ItemDataRole.UserRole)).unlink(missing_ok=True)
            self.clip_list.takeItem(self.clip_list.row(item))
        self._refresh_clip_controls()

    def _clip_paths(self) -> list[str]:
        return [self.clip_list.item(row).data(Qt.ItemDataRole.UserRole) for row in range(self.clip_list.count())]

    @staticmethod
    def _copy_unique(source: Path, directory: Path) -> Path:
        directory.mkdir(parents=True, exist_ok=True)
        candidate = directory / source.name
        number = 1
        while candidate.exists() or source.resolve() == candidate.resolve():
            candidate = directory / f"{source.stem}_{number}{source.suffix}"
            number += 1
        shutil.copy2(source, candidate)
        return candidate

    def download_clips(self) -> None:
        paths = [Path(path) for path in self._clip_paths()]
        if not paths:
            return
        try:
            if len(paths) == 1:
                selected, _filter = QFileDialog.getSaveFileName(
                    self, "Скачать фрагмент", str(Path(paths[0].name).resolve()), "WAV (*.wav)"
                )
                if not selected:
                    return
                destination = Path(selected).with_suffix(".wav")
                if destination.resolve() == paths[0].resolve():
                    self.status_label.setText("Фрагмент уже находится по этому пути.")
                    return
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(paths[0], destination)
                saved = [destination]
            else:
                selected = QFileDialog.getExistingDirectory(self, "Папка для всех фрагментов")
                if not selected:
                    return
                saved = [self._copy_unique(path, Path(selected)) for path in paths]
        except OSError as error:
            QMessageBox.critical(self, "Скачивание", str(error))
            return
        self.status_label.setText(f"Скачано фрагментов: {len(saved)}.")

    def add_all_to_comparison(self) -> None:
        paths = self._clip_paths()
        if not paths:
            return
        box = QMessageBox(self)
        box.setWindowTitle("Добавить в сравнение")
        box.setText(f"Добавить фрагменты: {len(paths)} шт.")
        reference_button = box.addButton("В эталон", QMessageBox.ButtonRole.AcceptRole)
        target_button = box.addButton("В проверяемые", QMessageBox.ButtonRole.AcceptRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        clicked = box.clickedButton()
        if clicked == reference_button:
            success = self.add_reference(paths)
            label = "эталон"
        elif clicked == target_button:
            success = self.add_target(paths)
            label = "проверяемые"
        else:
            return
        if success:
            self.clip_list.clear()
            self.status_label.setText(f"Фрагменты добавлены в список «{label}».")
            self._refresh_clip_controls()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._separation_thread is not None and self._separation_thread.isRunning():
            self._close_after_worker = True
            self.status_label.setText("Окно закроется после завершения извлечения вокала…")
            event.ignore()
            return
        self.shut_down()
        super().closeEvent(event)

    def shut_down(self) -> None:
        self._selection_playback = False
        self.player.stop()
        if self._separation_thread is not None and self._separation_thread.isRunning():
            self._separation_thread.quit()
            self._separation_thread.wait()
