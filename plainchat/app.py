"""Запуск программы."""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import os
import sys
import time
import traceback
from pathlib import Path

from PySide6.QtCore import QLibraryInfo, QLocale, QTranslator
from PySide6.QtGui import QFont, QIcon
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication

from plainchat.core.api import DEFAULT_BASE_URL
from plainchat.core.keyvault import KeyVault
from plainchat.core.store import Store
from plainchat.ui import theme
from plainchat.ui.main_window import MainWindow

ASSETS = Path(__file__).parent / "assets"
APP_USER_MODEL_ID = "PlainChat.Desktop"


def default_data_dir() -> Path:
    return Path(os.environ.get("APPDATA") or Path.home()) / "PlainChat"


def resolve_base_url() -> str:
    """Подмена адреса работает только при запуске из исходников: готовая программа шлёт ключ лишь в ProxyAPI."""
    if getattr(sys, "frozen", False):
        return DEFAULT_BASE_URL
    return os.environ.get("PLAINCHAT_BASE_URL") or DEFAULT_BASE_URL


def install_crash_log(data_dir: Path) -> None:
    """В готовой программе нет консоли, поэтому необработанные ошибки пишем в файл."""

    def hook(kind, value, trace) -> None:
        try:
            with open(data_dir / "crash.log", "a", encoding="utf-8") as log:
                log.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
                log.write("".join(traceback.format_exception(kind, value, trace)))
        except OSError:
            pass

    sys.excepthook = hook


def create_application(argv: list[str]) -> QApplication:
    # Иначе Windows покажет на панели задач значок Python, а не программы.
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    app = QApplication(argv)
    app.setApplicationName("PlainChat")
    app.setStyle("Fusion")
    app.setWindowIcon(QIcon(str(ASSETS / "icon.png")))

    font = QFont()
    font.setFamilies(["Segoe UI Variable Text", "Segoe UI"])
    font.setPointSizeF(10.5)
    app.setFont(font)

    translator = QTranslator(app)
    translations = QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)
    if translator.load(QLocale(QLocale.Language.Russian), "qtbase", "_", translations):
        app.installTranslator(translator)

    theme.apply_theme(app)
    return app


def activate_running_instance(server_name: str) -> bool:
    """Если программа уже запущена, просит её показать окно и возвращает True."""
    socket = QLocalSocket()
    socket.connectToServer(server_name)
    if not socket.waitForConnected(300):
        return False
    socket.write(b"show")
    socket.flush()
    socket.waitForBytesWritten(300)
    socket.disconnectFromServer()
    return True


def listen_for_other_instances(server_name: str, window: MainWindow) -> QLocalServer:
    def bring_to_front() -> None:
        connection = server.nextPendingConnection()
        if connection is not None:
            connection.deleteLater()
        if window.isMinimized():
            window.showNormal()
        window.show()
        window.raise_()
        window.activateWindow()

    QLocalServer.removeServer(server_name)
    server = QLocalServer(window)
    server.listen(server_name)
    server.newConnection.connect(bring_to_front)
    return server


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv if argv is None else argv)
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--data-dir", help="Папка данных вместо стандартной")
    parser.add_argument("--self-check", help="Проверить части программы и записать отчёт в указанный файл")
    args, qt_args = parser.parse_known_args(argv[1:])

    data_dir = Path(args.data_dir) if args.data_dir else default_data_dir()
    data_dir.mkdir(parents=True, exist_ok=True)
    install_crash_log(data_dir)

    app = create_application([argv[0], *qt_args])

    def build_window() -> MainWindow:
        return MainWindow(
            store=Store(data_dir), vault=KeyVault(data_dir / "api-key.dpapi"), base_url=resolve_base_url()
        )

    if args.self_check:
        from plainchat import selfcheck

        return selfcheck.run(args.self_check, build_window)

    # Два окна с одной папкой данных затирали бы правки друг друга.
    server_name = "plainchat-" + hashlib.sha256(str(data_dir.resolve()).lower().encode()).hexdigest()[:16]
    if activate_running_instance(server_name):
        return 0

    window = build_window()
    listen_for_other_instances(server_name, window)
    window.show()
    return app.exec()
