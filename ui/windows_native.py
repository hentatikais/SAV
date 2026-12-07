# -*- coding: utf-8 -*-
"""
ui/windows_native.py — Intégration native Windows 10/11 (DWM barre de titre, thème système).
"""

from __future__ import annotations

import ctypes
import os
from typing import Any


DWMWA_USE_IMMERSIVE_DARK_MODE = 20


def apply_windows_titlebar_theme(window: Any, dark_mode: bool = False) -> bool:
    """
    Applique le thème sombre ou clair à la barre de titre native Windows 10/11
    via `dwmapi.dll` (`DwmSetWindowAttribute`).
    """
    if os.name != "nt":
        return False
    try:
        hwnd = int(window.winId())
        value = ctypes.c_int(1 if dark_mode else 0)
        res = ctypes.windll.dwmapi.DwmSetWindowAttribute(
            ctypes.c_void_p(hwnd),
            ctypes.c_uint(DWMWA_USE_IMMERSIVE_DARK_MODE),
            ctypes.byref(value),
            ctypes.sizeof(value),
        )
        return res == 0
    except Exception:
        return False


def detect_windows_dark_mode() -> bool:
    """Détecte si Windows 10/11 est actuellement configuré en thème sombre."""
    if os.name != "nt":
        return False
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        ) as key:
            val, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
            return int(val) == 0
    except Exception:
        return False
