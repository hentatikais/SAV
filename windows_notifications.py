# -*- coding: utf-8 -*-
"""
windows_notifications.py — Notifications système Windows exécutées côté serveur SAV.

Permet d'afficher des notifications système Windows (zone de notification / toast)
directement depuis le processus serveur (`mobile_api.py`), même lorsque l'application
Desktop Qt (`sav_main.py`) est fermée.
"""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from i18n import tr, tr_type_alerte

logger = logging.getLogger("sav.notifications")

# Script PowerShell sans interpolation directe : titre et message transitent via variables d'environnement.
_PS_NOTIFY_SCRIPT = (
    "Add-Type -AssemblyName System.Windows.Forms; "
    "Add-Type -AssemblyName System.Drawing; "
    "$n = New-Object System.Windows.Forms.NotifyIcon; "
    "$n.Icon = [System.Drawing.SystemIcons]::Information; "
    "$n.BalloonTipIcon = if ($env:SAV_NOTIF_CRITICAL -eq '1') { 'Error' } else { 'Warning' }; "
    "$n.BalloonTipTitle = $env:SAV_NOTIF_TITLE; "
    "$n.BalloonTipText = $env:SAV_NOTIF_MSG; "
    "$n.Visible = $true; "
    "$n.ShowBalloonTip([int]$env:SAV_NOTIF_TIMEOUT); "
    "Start-Sleep -Milliseconds 1500; "
    "$n.Dispose();"
)


def send_windows_notification(
    title: str,
    message: str,
    *,
    is_critical: bool = False,
    timeout_ms: int = 8000,
) -> bool:
    """
    Affiche une notification système Windows native sans dépendance externe ni interface Qt.
    Retourne `True` si la notification a été lancée avec succès, `False` sinon.
    """
    if os.name != "nt" or os.environ.get("SAV_DISABLE_WIN_NOTIFICATIONS", "").strip() == "1":
        return False

    env = os.environ.copy()
    env["SAV_NOTIF_TITLE"] = (title or "Alerte SAV")[:63]
    env["SAV_NOTIF_MSG"] = (message or "")[:250]
    env["SAV_NOTIF_CRITICAL"] = "1" if is_critical else "0"
    env["SAV_NOTIF_TIMEOUT"] = str(max(2000, min(timeout_ms, 30000)))

    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        subprocess.Popen(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-WindowStyle",
                "Hidden",
                "-Command",
                _PS_NOTIFY_SCRIPT,
            ],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creation_flags,
        )
        return True
    except Exception as exc:
        logger.warning("Impossible d'afficher la notification Windows : %s", exc)
        return False


class ServerAlertNotifier:
    """
    Surveille périodiquement `sav_db.detecter_alertes()` côté serveur et déclenche
    des notifications système Windows avec déduplication et rappel périodique.
    """

    def __init__(
        self,
        sav_db: Any,
        *,
        notify_fn: Callable[..., bool] = send_windows_notification,
        cooldown_minutes: int = 60,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.sav_db = sav_db
        self.notify_fn = notify_fn
        self.cooldown_sec = max(60, cooldown_minutes * 60)
        self.clock_fn = clock_fn
        self._notified: Dict[Tuple[int, str], float] = {}

    def check_once(self) -> int:
        """
        Vérifie les alertes actives en base, purge celles résolues et notifie les nouvelles
        (ou celles dont le délai de rappel est écoulé). Retourne le nombre d'alertes notifiées.
        """
        alertes: List[Dict[str, Any]] = self.sav_db.detecter_alertes()
        now = self.clock_fn()

        active_keys = {(int(a["id_reclamation"]), str(a["type_alerte"])) for a in alertes}
        for stale in list(self._notified.keys()):
            if stale not in active_keys:
                self._notified.pop(stale, None)

        a_notifier: List[Dict[str, Any]] = []
        for al in alertes:
            key = (int(al["id_reclamation"]), str(al["type_alerte"]))
            last_ts = self._notified.get(key)
            if last_ts is None or (now - last_ts) >= self.cooldown_sec:
                a_notifier.append(al)

        if not a_notifier:
            return 0

        lang = "fr"
        if hasattr(self.sav_db, "get_langue_interface"):
            try:
                lang = self.sav_db.get_langue_interface()
            except Exception:
                lang = "fr"

        critiques = sum(1 for a in a_notifier if str(a.get("gravite", "")).upper() == "CRITIQUE")
        crit_part = f" ({critiques} {tr('notif.critical_word', lang)})" if critiques else ""
        titre = f"{tr('notif.title_prefix', lang)} — {len(a_notifier)} {tr('notif.alert_word', lang)}{crit_part}"
        lignes: List[str] = []
        for al in a_notifier[:3]:
            num = str(al.get("numero_dossier") or f"#{al.get('id_reclamation')}")
            if lang == "ar":
                msg = tr_type_alerte(str(al.get("type_alerte") or ""), "ar")
            else:
                msg = str(al.get("message") or al.get("type_alerte") or "").strip()
            lignes.append(f"• {num} : {msg}")
        if len(a_notifier) > 3:
            lignes.append(tr("notif.more", lang, n=len(a_notifier) - 3))

        self.notify_fn(titre, "\n".join(lignes), is_critical=(critiques > 0))
        for al in a_notifier:
            self._notified[(int(al["id_reclamation"]), str(al["type_alerte"]))] = now
        return len(a_notifier)

    def _get_interval_seconds(self) -> float:
        try:
            cfg = self.sav_db.get_config_alertes()
            interval_min = int(cfg.get("intervalle_min", 5))
        except Exception:
            interval_min = 5
        return float(max(1, interval_min) * 60)

    async def run_loop(self, stop_event: asyncio.Event, *, interval_override_sec: Optional[float] = None) -> None:
        """Boucle asynchrone de surveillance tant que le serveur est actif."""
        while not stop_event.is_set():
            try:
                await asyncio.to_thread(self.check_once)
            except Exception as exc:
                logger.warning("Erreur lors de la vérification serveur des alertes : %s", exc)
            wait_sec = interval_override_sec if interval_override_sec is not None else self._get_interval_seconds()
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=wait_sec)
            except asyncio.TimeoutError:
                continue
