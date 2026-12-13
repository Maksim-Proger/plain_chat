"""Окно настроек."""

from __future__ import annotations

import json
from typing import Any

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from plainchat.core.api import DEFAULT_BASE_URL

from .widgets import PopupComboBox


class ProfileEditor(QGroupBox):
    def __init__(self, title: str) -> None:
        super().__init__(title)
        layout = QFormLayout(self)
        self.base_url_edit = QLineEdit()
        self.base_url_edit.setPlaceholderText(DEFAULT_BASE_URL)
        layout.addRow("Адрес API", self.base_url_edit)
        self.key_edit = QLineEdit()
        self.key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.key_edit.setAccessibleName(f"{title}: ключ API")
        layout.addRow("Ключ API", self.key_edit)
        self.model_edit = QLineEdit()
        self.model_edit.setPlaceholderText("Идентификатор модели")
        layout.addRow("Модель", self.model_edit)
        self.cache_box = QCheckBox("Передавать Anthropic cache_control")
        layout.addRow(self.cache_box)
        self.reasoning_combo = PopupComboBox()
        self.reasoning_combo.addItem("Авто", "")
        self.reasoning_combo.addItem("Низкое", "low")
        self.reasoning_combo.addItem("Среднее", "medium")
        self.reasoning_combo.addItem("Высокое", "high")
        layout.addRow("Мышление", self.reasoning_combo)
        self.free_box = QCheckBox("Бесплатная модель, нулевой тариф подтверждён")
        layout.addRow(self.free_box)
        self.rates: dict[str, QDoubleSpinBox] = {}
        for key, label in (
            ("input", "Вход"),
            ("output", "Выход"),
            ("cacheRead", "Чтение кэша"),
            ("cacheWrite", "Запись кэша"),
        ):
            editor = QDoubleSpinBox()
            editor.setRange(0, 1_000_000_000)
            editor.setDecimals(4)
            editor.setSuffix(" ₽/М")
            self.rates[key] = editor
            layout.addRow(label, editor)

    def set_data(
        self, profile: dict[str, Any], *, has_key: bool, default_base_url: str = DEFAULT_BASE_URL
    ) -> None:
        self.base_url_edit.setText(profile.get("baseUrl") or default_base_url)
        self.key_edit.clear()
        self.key_edit.setPlaceholderText(
            "Ключ сохранён. Введите новый, чтобы заменить" if has_key else "sk-…"
        )
        self.model_edit.setText(profile.get("model") or "")
        self.cache_box.setChecked(bool(profile.get("anthropicCache")))
        effort = profile.get("reasoningEffort") or ""
        index = self.reasoning_combo.findData(effort)
        self.reasoning_combo.setCurrentIndex(max(0, index))
        raw_rates = profile.get("rates")
        rates = raw_rates if isinstance(raw_rates, dict) else {}
        configured = "input" in rates and "output" in rates
        numeric_rates = {}
        for key, editor in self.rates.items():
            try:
                value = float(rates.get(key, 0) or 0)
            except (TypeError, ValueError):
                value = 0
            numeric_rates[key] = value
            editor.setValue(value)
        self.free_box.setChecked(configured and not any(numeric_rates.values()))

    def value(self) -> dict[str, Any]:
        rates = {key: editor.value() for key, editor in self.rates.items()}
        configured = self.free_box.isChecked() or rates["input"] > 0 or rates["output"] > 0
        if self.free_box.isChecked():
            rates = {key: 0 for key in rates}
        elif configured:
            rates["cacheRead"] = rates["cacheRead"] or rates["input"]
            rates["cacheWrite"] = rates["cacheWrite"] or rates["input"]
        return {
            "baseUrl": self.base_url_edit.text().strip().rstrip("/") or DEFAULT_BASE_URL,
            "model": self.model_edit.text().strip(),
            "anthropicCache": self.cache_box.isChecked(),
            "reasoningEffort": self.reasoning_combo.currentData(),
            "rates": rates if configured else {},
        }

    def api_key(self) -> str:
        return self.key_edit.text().strip()


class SettingsDialog(QDialog):
    save_requested = Signal(dict, dict)

    def __init__(self, parent: QWidget) -> None:
        super().__init__()
        self.setWindowTitle("Настройки")
        self.setModal(True)
        self.resize(640, 720)

        root = QVBoxLayout(self)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        root.addWidget(scroll, 1)
        content = QWidget()
        scroll.setWidget(content)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(6)

        title = QLabel("Настройки")
        title.setObjectName("settingsTitle")
        layout.addWidget(title)
        hint = QLabel(
            'У каждого профиля свой адрес API и ключ. Ключи хранятся зашифрованными на этом '
            'компьютере. Получить ключ можно в <a href="https://console.proxyapi.ru/">консоли ProxyAPI</a>.'
        )
        hint.setObjectName("settingsHint")
        hint.setWordWrap(True)
        hint.setOpenExternalLinks(True)
        layout.addWidget(hint)

        interface = QGroupBox("Интерфейс")
        interface_layout = QFormLayout(interface)
        self.font_combo = PopupComboBox()
        self.font_combo.addItem("Segoe UI", "segoe")
        self.font_combo.addItem("Inter", "inter")
        self.font_combo.addItem("Roboto", "roboto")
        interface_layout.addRow("Шрифт", self.font_combo)
        self.scale_combo = PopupComboBox()
        for label, value in (("90%", 0.9), ("100%", 1.0), ("115%", 1.15), ("130%", 1.3)):
            self.scale_combo.addItem(label, value)
        self.scale_combo.setCurrentIndex(1)
        interface_layout.addRow("Масштаб", self.scale_combo)
        self.chat_font_combo = PopupComboBox()
        for label, value in (("9.5 pt", 9.5), ("10.5 pt", 10.5), ("12 pt", 12.0), ("14 pt", 14.0)):
            self.chat_font_combo.addItem(label, value)
        self.chat_font_combo.setCurrentIndex(1)
        interface_layout.addRow("Шрифт диалога", self.chat_font_combo)
        scale_hint = QLabel("Масштаб меняет элементы управления; шрифт диалога настраивается отдельно.")
        scale_hint.setObjectName("settingsHint")
        scale_hint.setWordWrap(True)
        interface_layout.addRow(scale_hint)
        layout.addWidget(interface)

        prompt_label = QLabel("Системный промпт")
        prompt_label.setObjectName("settingsLabel")
        layout.addWidget(prompt_label)
        self.prompt_edit = QPlainTextEdit()
        self.prompt_edit.setPlaceholderText("Необязательно. Применяется ко всем чатам.")
        self.prompt_edit.setFixedHeight(90)
        layout.addWidget(self.prompt_edit)

        self.profiles = {
            "basic": ProfileEditor("Основная модель"),
            "strong": ProfileEditor("Усиленная модель"),
        }
        layout.addWidget(self.profiles["basic"])
        layout.addWidget(self.profiles["strong"])

        agent = QGroupBox("Агент")
        agent_layout = QFormLayout(agent)
        self.default_reasoning = PopupComboBox()
        self.default_reasoning.addItem("Авто", "")
        self.default_reasoning.addItem("Низкое", "low")
        self.default_reasoning.addItem("Среднее", "medium")
        self.default_reasoning.addItem("Высокое", "high")
        agent_layout.addRow("Мышление по умолчанию", self.default_reasoning)
        self.agent_mode = PopupComboBox()
        self.agent_mode.addItem("Всегда спрашивать", "ask")
        self.agent_mode.addItem("Спрашивать при риске", "ask_when_needed")
        self.agent_mode.addItem("Не спрашивать", "never")
        agent_layout.addRow("Подтверждения", self.agent_mode)
        self.allow_terminal = QCheckBox("Разрешить агенту команды терминала")
        agent_layout.addRow(self.allow_terminal)
        agent_hint = QLabel(
            "Чтение файлов и поиск в интернете выполняются автоматически. "
            "Изменение файлов и команды подчиняются выбранному режиму."
        )
        agent_hint.setObjectName("settingsHint")
        agent_hint.setWordWrap(True)
        agent_layout.addRow(agent_hint)
        layout.addWidget(agent)

        mcp_label = QLabel("MCP-серверы (JSON)")
        mcp_label.setObjectName("settingsLabel")
        layout.addWidget(mcp_label)
        self.mcp_edit = QPlainTextEdit()
        self.mcp_edit.setPlaceholderText(
            '[{"name": "fs", "transport": "stdio", "command": "npx", '
            '"args": ["-y", "@modelcontextprotocol/server-filesystem", "C:\\\\Projects"], "enabled": true}]'
        )
        self.mcp_edit.setFixedHeight(110)
        layout.addWidget(self.mcp_edit)

        limits = QGroupBox("Предохранители")
        limits_layout = QFormLayout(limits)
        self.max_context = QSpinBox()
        self.max_context.setRange(0, 10_000_000)
        self.max_context.setSingleStep(1000)
        self.max_context.setSuffix(" tok")
        self.max_context.setSpecialValueText("Без лимита")
        limits_layout.addRow("Контекст запроса", self.max_context)
        self.max_output = QSpinBox()
        self.max_output.setRange(1, 1_000_000)
        self.max_output.setSingleStep(256)
        self.max_output.setSuffix(" tok")
        limits_layout.addRow("Максимум вывода", self.max_output)
        self.session_limit = QDoubleSpinBox()
        self.session_limit.setRange(0, 1_000_000)
        self.session_limit.setSuffix(" ₽")
        self.session_limit.setSpecialValueText("Без лимита")
        limits_layout.addRow("Лимит сессии", self.session_limit)
        self.month_limit = QDoubleSpinBox()
        self.month_limit.setRange(0, 100_000_000)
        self.month_limit.setSuffix(" ₽")
        self.month_limit.setSpecialValueText("Без лимита")
        limits_layout.addRow("Лимит месяца", self.month_limit)
        layout.addWidget(limits)

        self.error_label = QLabel()
        self.error_label.setObjectName("settingsError")
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        root.addWidget(self.error_label)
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
        root.addLayout(buttons)

    def open_with(
        self,
        *,
        has_keys: dict[str, bool],
        settings: dict[str, Any],
        default_base_url: str = DEFAULT_BASE_URL,
    ) -> None:
        self.prompt_edit.setPlainText(settings.get("systemPrompt") or "")
        font_index = self.font_combo.findData(settings.get("uiFont") or "segoe")
        self.font_combo.setCurrentIndex(max(0, font_index))
        scale_index = self.scale_combo.findData(float(settings.get("uiScale", 1.0)))
        self.scale_combo.setCurrentIndex(scale_index if scale_index >= 0 else 1)
        chat_font_index = self.chat_font_combo.findData(float(settings.get("chatFontSize", 10.5)))
        self.chat_font_combo.setCurrentIndex(chat_font_index if chat_font_index >= 0 else 1)
        reasoning_index = self.default_reasoning.findData(settings.get("reasoningEffort") or "")
        self.default_reasoning.setCurrentIndex(max(0, reasoning_index))
        agent_index = self.agent_mode.findData(settings.get("agentMode") or "ask")
        self.agent_mode.setCurrentIndex(max(0, agent_index))
        self.allow_terminal.setChecked(bool(settings.get("allowTerminal")))
        servers = settings.get("mcpServers") or []
        self.mcp_edit.setPlainText(
            json.dumps(servers, ensure_ascii=False, indent=2) if servers else ""
        )
        profiles = settings.get("profiles") or {}
        basic = dict(profiles.get("basic") or {})
        basic.setdefault("model", settings.get("model") or "")
        self.profiles["basic"].set_data(
            basic, has_key=has_keys.get("basic", False), default_base_url=default_base_url
        )
        self.profiles["strong"].set_data(
            profiles.get("strong") or {},
            has_key=has_keys.get("strong", False),
            default_base_url=default_base_url,
        )
        self.max_context.setValue(int(settings.get("maxContextTokens", 60_000)))
        self.max_output.setValue(int(settings.get("maxOutputTokens", 4096)))
        self.session_limit.setValue(float(settings.get("sessionLimitRub", 300)))
        self.month_limit.setValue(float(settings.get("monthlyLimitRub", 3000)))
        self.error_label.hide()
        self.save_button.setEnabled(True)
        scale = float(self.scale_combo.currentData() or 1.0)
        self.resize(round(640 * scale), round(720 * scale))
        self.open()
        self.profiles["basic"].key_edit.setFocus()

    def _on_save(self) -> None:
        self.error_label.hide()
        raw_servers = self.mcp_edit.toPlainText().strip()
        try:
            servers = json.loads(raw_servers) if raw_servers else []
        except ValueError as err:
            self.show_error(f"MCP-серверы: некорректный JSON: {err}")
            return
        if not isinstance(servers, list):
            self.show_error("MCP-серверы: нужен JSON-массив объектов.")
            return
        values = {
            "systemPrompt": self.prompt_edit.toPlainText(),
            "uiFont": self.font_combo.currentData(),
            "uiScale": self.scale_combo.currentData(),
            "chatFontSize": self.chat_font_combo.currentData(),
            "reasoningEffort": self.default_reasoning.currentData(),
            "agentMode": self.agent_mode.currentData(),
            "allowTerminal": self.allow_terminal.isChecked(),
            "mcpServers": servers,
            "profiles": {slot: editor.value() for slot, editor in self.profiles.items()},
            "maxContextTokens": self.max_context.value(),
            "maxOutputTokens": self.max_output.value(),
            "sessionLimitRub": self.session_limit.value(),
            "monthlyLimitRub": self.month_limit.value(),
        }
        keys = {slot: editor.api_key() for slot, editor in self.profiles.items()}
        self.save_requested.emit(keys, values)

    def set_busy(self, busy: bool) -> None:
        self.save_button.setEnabled(not busy)

    def show_error(self, text: str) -> None:
        self.error_label.setText(text)
        self.error_label.show()
