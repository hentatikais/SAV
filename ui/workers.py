# -*- coding: utf-8 -*-
"""
ui/workers.py — Workers asynchrones QThreadPool (Hard Constraint #4).

Garantit qu'aucune requête SQL (Polysoft ou Base SAV), génération PDF ou traitement média
ne bloque jamais le thread principal Qt.
"""

from __future__ import annotations

from typing import Any, Callable

from PySide6.QtCore import QObject, QRunnable, Signal, Slot


class WorkerSignals(QObject):
    """Signaux émis par un `AsyncWorker` vers le thread principal Qt."""
    finished = Signal(object)
    error = Signal(Exception)


class AsyncWorker(QRunnable):
    """Exécute une fonction bloquante sur le `QThreadPool` global."""

    def __init__(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
        super().__init__()
        self.fn = fn
        self.args = args
        self.kwargs = kwargs
        self.signals = WorkerSignals()

    @Slot()
    def run(self) -> None:
        try:
            result = self.fn(*self.args, **self.kwargs)
            self.signals.finished.emit(result)
        except Exception as exc:
            self.signals.error.emit(exc)
