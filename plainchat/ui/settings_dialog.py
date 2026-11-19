"""Окно настроек."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget


class SettingsDialog(QDialog):
    # Новый ключ (пустая строка, если не меняли) и системный промпт.
    save_requested = Signal(str, str)

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("Настройки")
        self.setModal(True)
        self.setFixedWidth(480)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(5)

        title = QLabel("Настройки")
        title.setObjectName("settingsTitle")
        layout.addWidget(title)
        layout.addSpacing(10)

        key_label = QLabel("Ключ ProxyAPI")
        key_label.setObjectName("settingsLabel")
        layout.addWidget(key_label)
        self.key_edit = QLineEdit()
        self.key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.key_edit.setAccessibleName("Ключ ProxyAPI")
        layout.addWidget(self.key_edit)
        hint = QLabel(
            'Хранится зашифрованным на этом компьютере. Получить ключ можно в '
            '<a href="https://console.proxyapi.ru/">консоли ProxyAPI</a>.'
        )
        hint.setObjectName("settingsHint")
        hint.setWordWrap(True)
        hint.setOpenExternalLinks(True)
        layout.addWidget(hint)
        layout.addSpacing(12)

        prompt_label = QLabel("Системный промпт")
        prompt_label.setObjectName("settingsLabel")
        layout.addWidget(prompt_label)
        self.prompt_edit = QPlainTextEdit()
        self.prompt_edit.setPlaceholderText("Необязательно. Применяется ко всем чатам.")
        self.prompt_edit.setFixedHeight(100)
        self.prompt_edit.setAccessibleName("Системный промпт")
        layout.addWidget(self.prompt_edit)

        self.error_label = QLabel()
        self.error_label.setObjectName("settingsError")
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        layout.addWidget(self.error_label)
        layout.addSpacing(10)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.cancel_button = QPushButton("Отмена")
        self.cancel_button.setObjectName("secondaryButton")
        self.cancel_button.setAutoDefault(False)
        self.cancel_button.clicked.connect(self.reject)
        buttons.addWidget(self.cancel_button)
        self.save_button = QPushButton("Сохранить")
        self.save_button.setObjectName("primaryButton")
        self.save_button.setDefault(True)
        self.save_button.clicked.connect(self._on_save)
        buttons.addWidget(self.save_button)
        layout.addLayout(buttons)

    def open_with(self, *, has_key: bool, system_prompt: str) -> None:
        self.key_edit.clear()
        self.key_edit.setPlaceholderText("Ключ сохранён. Введите новый, чтобы заменить" if has_key else "sk-…")
        self.prompt_edit.setPlainText(system_prompt)
        self.error_label.hide()
        self.save_button.setEnabled(True)
        self.open()
        self.key_edit.setFocus()

    def _on_save(self) -> None:
        self.error_label.hide()
        self.save_requested.emit(self.key_edit.text().strip(), self.prompt_edit.toPlainText())

    def set_busy(self, busy: bool) -> None:
        self.save_button.setEnabled(not busy)

    def show_error(self, text: str) -> None:
        self.error_label.setText(text)
        self.error_label.show()
