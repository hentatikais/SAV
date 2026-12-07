# -*- coding: utf-8 -*-
"""
sav_logging.py — Journalisation rotative UTF-8 pour l'application Desktop (`sav_desktop.log`)
et le serveur Web Mobile (`sav_server.log`).

Fonctionnalités :
  - Rotation automatique par taille (`RotatingFileHandler`, 5 Mo × 5 fichiers de sauvegarde).
  - Encodage UTF-8 (support complet FR + Arabe).
  - Capture des exceptions non gérées (`sys.excepthook` et `threading.excepthook`), indispensable
    pour l'exécutable Desktop compilé sans console (`--windows-console-mode=disable`).
  - Aucun mot de passe, secret DPAPI ou jeton JWT ne doit jamais être journalisé.
"""

from __future__ import annotations

import logging
import os
import sys
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional, Tuple

LOG_FORMAT = "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"
LOG_DATEFMT = "%Y-%m-%d %H:%M:%S"
MAX_LOG_BYTES = 5 * 1024 * 1024  # 5 Mo par fichier
BACKUP_COUNT = 5


def _resolve_log_level(default_level: int = logging.INFO) -> int:
    raw = os.environ.get("SAV_LOG_LEVEL", "").strip().upper()
    if raw and hasattr(logging, raw):
        val = getattr(logging, raw)
        if isinstance(val, int):
            return val
    return default_level


def setup_logging(
    app_name: str,
    log_dir: str | Path = "data/logs",
    *,
    level: Optional[int] = None,
    attach_console: bool = False,
    capture_uvicorn: bool = False,
) -> Path:
    """
    Configure la journalisation rotative dans `<log_dir>/<app_name>.log`.
    Idempotent : ne duplique pas les handlers si appelé plusieurs fois pour le même fichier.
    """
    log_root = Path(log_dir)
    log_root.mkdir(parents=True, exist_ok=True)
    log_file = (log_root / f"{app_name}.log").resolve()

    eff_level = _resolve_log_level(logging.INFO) if level is None else level
    formatter = logging.Formatter(LOG_FORMAT, datefmt=LOG_DATEFMT)

    root_logger = logging.getLogger()
    root_logger.setLevel(eff_level)

    # Évite les doublons de RotatingFileHandler sur le même fichier
    already_file = any(
        isinstance(h, RotatingFileHandler) and Path(getattr(h, "baseFilename", "")).resolve() == log_file
        for h in root_logger.handlers
    )
    if not already_file:
        file_handler = RotatingFileHandler(
            filename=str(log_file),
            maxBytes=MAX_LOG_BYTES,
            backupCount=BACKUP_COUNT,
            encoding="utf-8",
        )
        file_handler.setLevel(eff_level)
        file_handler.setFormatter(formatter)
        root_logger.addHandler(file_handler)

    if attach_console:
        has_console = any(
            isinstance(h, logging.StreamHandler) and not isinstance(h, RotatingFileHandler)
            for h in root_logger.handlers
        )
        if not has_console:
            console_handler = logging.StreamHandler(sys.stdout)
            console_handler.setLevel(eff_level)
            console_handler.setFormatter(formatter)
            root_logger.addHandler(console_handler)

    if capture_uvicorn:
        for uv_name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
            uv_log = logging.getLogger(uv_name)
            uv_log.setLevel(eff_level)
            uv_log.propagate = True

    _install_exception_hooks(app_name)
    return log_file


def _install_exception_hooks(app_name: str) -> None:
    """Enregistre les exceptions non gérées dans le fichier log."""
    crash_logger = logging.getLogger(f"{app_name}.unhandled")

    def _sys_hook(exc_type, exc_value, exc_tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        crash_logger.critical("Exception non gérée (thread principal)", exc_info=(exc_type, exc_value, exc_tb))
        sys.__excepthook__(exc_type, exc_value, exc_tb)

    def _thread_hook(args: threading.ExceptHookArgs) -> None:
        if args.exc_type is not None and issubclass(args.exc_type, SystemExit):
            return
        exc_tuple = (
            (args.exc_type, args.exc_value, args.exc_traceback)
            if args.exc_type is not None and args.exc_value is not None
            else None
        )
        crash_logger.critical(
            "Exception non gérée (thread=%s)",
            getattr(args.thread, "name", "unknown"),
            exc_info=exc_tuple,
        )

    sys.excepthook = _sys_hook
    threading.excepthook = _thread_hook


def tail_log_file(log_path: str | Path, max_lines: int = 200) -> Tuple[Path, str]:
    """Lit les `max_lines` dernières lignes d'un fichier log UTF-8."""
    p = Path(log_path)
    if not p.exists():
        return p, ""
    lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    return p, "\n".join(lines[-max(1, max_lines):])
