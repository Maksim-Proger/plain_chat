"""Мост между интерфейсом Qt и сетевым кодом на asyncio.

Сеть и чтение файлов работают в отдельном потоке, чтобы окно не подвисало. Вернуться в поток
интерфейса можно только через Bridge: трогать виджеты из другого потока нельзя.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import threading
from collections.abc import Callable, Coroutine
from typing import Any

from PySide6.QtCore import QObject, Signal, Slot


class AsyncRunner:
    """Цикл asyncio в фоновом потоке."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run, name="plainchat-async", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def submit(self, coroutine: Coroutine[Any, Any, Any]) -> concurrent.futures.Future:
        return asyncio.run_coroutine_threadsafe(coroutine, self.loop)

    def shutdown(self, timeout: float = 3.0) -> None:
        """Отменяет незавершённые задачи и останавливает цикл."""

        async def cancel_all() -> None:
            tasks = [task for task in asyncio.all_tasks() if task is not asyncio.current_task()]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

        try:
            self.submit(cancel_all()).result(timeout)
        except (concurrent.futures.TimeoutError, RuntimeError):
            pass
        self.loop.call_soon_threadsafe(self.loop.stop)
        self._thread.join(timeout)


class Bridge(QObject):
    """Выполняет переданную функцию в потоке интерфейса."""

    _call = Signal(object)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._call.connect(self._execute)

    def post(self, function: Callable[[], None]) -> None:
        self._call.emit(function)

    @Slot(object)
    def _execute(self, function: Callable[[], None]) -> None:
        function()
