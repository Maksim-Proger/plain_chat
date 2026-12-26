"""Отдельное окно локального сравнения голосов."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QThread, Qt, Signal, Slot
from PySide6.QtGui import QCloseEvent, QGuiApplication
from PySide6.QtWidgets import (
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from plainchat.core.voice_compare import (
    AUDIO_EXTENSIONS,
    MAX_AUDIO_SECONDS,
    MAX_FILES_PER_GROUP,
    AudioInputError,
    ComparisonCancelled,
    ComparisonReport,
    VoiceComparisonError,
)

if TYPE_CHECKING:
    from .audio_trim_window import AudioTrimWindow


class VoiceWorker(QObject):
    progress = Signal(str, int, int)
    finished = Signal(object)

    def __init__(self, references: list[str], targets: list[str], cache_dir: Path) -> None:
        super().__init__()
        self.references = references
        self.targets = targets
        self.cache_dir = cache_dir
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    @Slot()
    def run(self) -> None:
        from plainchat.core.voice_compare import VoiceComparisonEngine

        try:
            engine = VoiceComparisonEngine(
                self.cache_dir,
                progress=self.progress.emit,
                cancelled=lambda: self._cancelled,
            )
            report = engine.compare(self.references, self.targets)
        except ComparisonCancelled:
            self.finished.emit(None)
        except Exception as error:  # noqa: BLE001 — текст любой ошибки нужно показать пользователю
            self.finished.emit(error)
        else:
            self.finished.emit(report)


class VoiceWindow(QMainWindow):
    def __init__(self, cache_dir: Path, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.cache_dir = cache_dir
        self.trim_window: AudioTrimWindow | None = None
        self._thread: QThread | None = None
        self._worker: VoiceWorker | None = None
        self._close_after_worker = False
        self._last_report = ""
        self.setWindowTitle("Сравнение голосов")
        self.setMinimumSize(720, 700)
        self.resize(820, 780)
        self._build_ui()

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        title = QLabel("Сравнение голосов")
        title.setObjectName("settingsTitle")
        layout.addWidget(title)
        hint = QLabel(
            f"Добавьте 3–5 сольных вокальных фрагментов с каждой стороны. "
            f"Используются первые {MAX_AUDIO_SECONDS:.0f} секунд каждого файла. "
            "Аудио обрабатывается только на этом компьютере."
        )
        hint.setObjectName("settingsHint")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        lists = QHBoxLayout()
        self.reference_list = self._make_file_group("Эталонный голос", lists)
        self.target_list = self._make_file_group("Проверяемый голос", lists)
        layout.addLayout(lists, 1)

        self.prepare_button = QPushButton("Подготовить фрагменты")
        self.prepare_button.setObjectName("secondaryButton")
        self.prepare_button.clicked.connect(self.open_trim_window)
        layout.addWidget(self.prepare_button)

        self.compare_button = QPushButton("Сравнить")
        self.compare_button.setObjectName("primaryButton")
        self.compare_button.clicked.connect(self.start_comparison)
        layout.addWidget(self.compare_button)

        self.status_label = QLabel("Выберите файлы для сравнения.")
        self.status_label.setObjectName("settingsHint")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)
        self.progress_bar = QProgressBar()
        self.progress_bar.setVisible(False)
        layout.addWidget(self.progress_bar)

        report_label = QLabel("Краткий отчёт")
        report_label.setObjectName("settingsLabel")
        layout.addWidget(report_label)
        self.report_view = QTextBrowser()
        self.report_view.setOpenExternalLinks(False)
        self.report_view.setMinimumHeight(190)
        layout.addWidget(self.report_view)
        self.copy_button = QPushButton("Копировать отчёт")
        self.copy_button.setObjectName("secondaryButton")
        self.copy_button.setEnabled(False)
        self.copy_button.clicked.connect(self.copy_report)
        layout.addWidget(self.copy_button)

    def _make_file_group(self, title: str, parent_layout: QHBoxLayout) -> QListWidget:
        group = QGroupBox(f"{title} — до {MAX_FILES_PER_GROUP} файлов")
        layout = QVBoxLayout(group)
        file_list = QListWidget()
        file_list.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        file_list.setToolTip("WAV, MP3, FLAC или OGG; лучше без бэк-вокала и сильной реверберации")
        layout.addWidget(file_list, 1)
        buttons = QHBoxLayout()
        add_button = QPushButton("Добавить")
        add_button.clicked.connect(lambda: self.pick_files(file_list))
        remove_button = QPushButton("Удалить")
        remove_button.clicked.connect(lambda: self.remove_selected(file_list))
        buttons.addWidget(add_button)
        buttons.addWidget(remove_button)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        parent_layout.addWidget(group, 1)
        return file_list

    def pick_files(self, target: QListWidget) -> None:
        extensions = " ".join(f"*{extension}" for extension in sorted(AUDIO_EXTENSIONS))
        paths, _filter = QFileDialog.getOpenFileNames(
            self,
            "Выберите вокальные фрагменты",
            "",
            f"Аудио ({extensions});;Все файлы (*)",
        )
        if not paths:
            return
        existing = {target.item(row).data(Qt.ItemDataRole.UserRole) for row in range(target.count())}
        for path in paths:
            if path not in existing and Path(path).suffix.lower() in AUDIO_EXTENSIONS:
                item = QListWidgetItem(Path(path).name)
                item.setData(Qt.ItemDataRole.UserRole, path)
                item.setToolTip(path)
                target.addItem(item)
                existing.add(path)
        if target.count() > MAX_FILES_PER_GROUP:
            while target.count() > MAX_FILES_PER_GROUP:
                target.takeItem(target.count() - 1)
            QMessageBox.information(self, "Сравнение голосов", f"Оставлены первые {MAX_FILES_PER_GROUP} файлов.")

    @staticmethod
    def remove_selected(file_list: QListWidget) -> None:
        for item in file_list.selectedItems():
            file_list.takeItem(file_list.row(item))

    def open_trim_window(self) -> None:
        from .audio_trim_window import AudioTrimWindow

        if self.trim_window is None:
            self.trim_window = AudioTrimWindow(
                self.cache_dir,
                add_reference=lambda paths: self.add_prepared_clips(paths, self.reference_list),
                add_target=lambda paths: self.add_prepared_clips(paths, self.target_list),
                parent=self,
            )
        self.trim_window.show()
        self.trim_window.raise_()
        self.trim_window.activateWindow()

    def add_prepared_clips(self, paths: list[str], target: QListWidget) -> bool:
        existing = {target.item(row).data(Qt.ItemDataRole.UserRole) for row in range(target.count())}
        if len(paths) != len(set(paths)) or any(path in existing for path in paths):
            QMessageBox.information(self, "Сравнение голосов", "Некоторые фрагменты уже добавлены.")
            return False
        if target.count() + len(paths) > MAX_FILES_PER_GROUP:
            QMessageBox.information(
                self,
                "Сравнение голосов",
                f"В списке может быть не более {MAX_FILES_PER_GROUP} фрагментов. "
                f"Сейчас там {target.count()}, добавляется {len(paths)}.",
            )
            return False
        for path in paths:
            item = QListWidgetItem(Path(path).name)
            item.setData(Qt.ItemDataRole.UserRole, path)
            item.setToolTip(path)
            target.addItem(item)
        return True

    @staticmethod
    def _paths(file_list: QListWidget) -> list[str]:
        return [file_list.item(row).data(Qt.ItemDataRole.UserRole) for row in range(file_list.count())]

    def start_comparison(self) -> None:
        if self._thread is not None:
            return
        references = self._paths(self.reference_list)
        targets = self._paths(self.target_list)
        if not references or not targets:
            QMessageBox.information(self, "Сравнение голосов", "Добавьте хотя бы один файл в каждую группу.")
            return
        self._last_report = ""
        self.report_view.clear()
        self.copy_button.setEnabled(False)
        self.compare_button.setEnabled(False)
        self.progress_bar.setVisible(True)
        self.progress_bar.setRange(0, len(references) + len(targets))
        self.progress_bar.setValue(0)
        self.status_label.setText("Загрузка локальной модели…")

        self._thread = QThread(self)
        self._worker = VoiceWorker(references, targets, self.cache_dir)
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._worker.progress.connect(self._on_progress)
        self._worker.finished.connect(self._on_finished)
        self._worker.finished.connect(self._worker.deleteLater)
        self._worker.finished.connect(self._thread.quit)
        self._thread.finished.connect(self._on_thread_finished)
        self._thread.start()

    @Slot(str, int, int)
    def _on_progress(self, message: str, done: int, total: int) -> None:
        self.status_label.setText(message)
        self.progress_bar.setMaximum(max(1, total))
        self.progress_bar.setValue(done)

    @Slot(object)
    def _on_finished(self, result: object) -> None:
        if self._close_after_worker:
            return
        if isinstance(result, ComparisonReport):
            self._last_report = result.as_text()
            self.report_view.setPlainText(self._last_report)
            self.status_label.setText(result.verdict)
            self.copy_button.setEnabled(True)
        elif isinstance(result, Exception):
            if isinstance(result, (AudioInputError, VoiceComparisonError)):
                message = str(result)
            else:
                message = f"{type(result).__name__}: {result}"
            self.status_label.setText("Сравнение не выполнено.")
            self.report_view.setPlainText(message)
        else:
            self.status_label.setText("Сравнение отменено.")

    @Slot()
    def _on_thread_finished(self) -> None:
        if self._thread is not None:
            self._thread.deleteLater()
        self._worker = None
        self._thread = None
        self.compare_button.setEnabled(True)
        self.progress_bar.setVisible(False)
        if self._close_after_worker:
            self.close()

    def copy_report(self) -> None:
        if self._last_report:
            QGuiApplication.clipboard().setText(self._last_report)
            self.status_label.setText("Отчёт скопирован в буфер обмена.")

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._thread is not None and self._thread.isRunning():
            self._close_after_worker = True
            self._worker.cancel()
            self.compare_button.setEnabled(False)
            self.status_label.setText("Остановка после текущего фрагмента…")
            event.ignore()
            return
        super().closeEvent(event)

    def shut_down(self) -> None:
        if self.trim_window is not None:
            self.trim_window.shut_down()
        if self._thread is not None and self._thread.isRunning():
            self._worker.cancel()
            self._thread.quit()
            self._thread.wait()
