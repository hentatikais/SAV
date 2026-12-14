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
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from i18n import tr, tr_type_alerte

logger = logging.getLogger("sav.notifications")

# Script PowerShell sans interpolation directe : titre et message transitent via variables d'environnement.
_PS_NOTIFY_SCRIPT = (
    "$handled = $false; "
    "try { "
    "  [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null; "
    "  [Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null; "
    "  $appId = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe'; "
    "  $escTitle = [System.Security.SecurityElement]::Escape($env:SAV_NOTIF_TITLE); "
    "  $escMsg = [System.Security.SecurityElement]::Escape($env:SAV_NOTIF_MSG); "
    "  $xml = New-Object Windows.Data.Xml.Dom.XmlDocument; "
    "  $xml.LoadXml(\"<toast><visual><binding template='ToastGeneric'><text>$escTitle</text><text>$escMsg</text></binding></visual></toast>\"); "
    "  $toast = [Windows.UI.Notifications.ToastNotification]::new($xml); "
    "  [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($appId).Show($toast); "
    "  $handled = $true; "
    "} catch { $handled = $false } "
    "if (-not $handled) { "
    "  Add-Type -AssemblyName System.Windows.Forms; "
    "  Add-Type -AssemblyName System.Drawing; "
    "  $n = New-Object System.Windows.Forms.NotifyIcon; "
    "  $n.Icon = [System.Drawing.SystemIcons]::Information; "
    "  $n.BalloonTipIcon = if ($env:SAV_NOTIF_CRITICAL -eq '1') { 'Error' } else { 'Warning' }; "
    "  $n.BalloonTipTitle = $env:SAV_NOTIF_TITLE; "
    "  $n.BalloonTipText = $env:SAV_NOTIF_MSG; "
    "  $n.Visible = $true; "
    "  $t = [int]$env:SAV_NOTIF_TIMEOUT; "
    "  $n.ShowBalloonTip($t); "
    "  Start-Sleep -Milliseconds ([Math]::Min([Math]::Max($t, 4000), 12000)); "
    "  $n.Dispose(); "
    "}"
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
        if lang == "ar":
            from i18n_ui_ar import translate_ui_text_ar

            for al in a_notifier[:3]:
                num = str(al.get("numero_dossier") or f"#{al.get('id_reclamation')}")
                type_label = tr_type_alerte(str(al.get("type_alerte") or ""), "ar")
                raw_msg = str(al.get("message") or "").strip()
                msg_ar = translate_ui_text_ar(raw_msg) if raw_msg else ""
                if msg_ar and msg_ar != raw_msg and msg_ar != type_label:
                    lignes.append(f"• {num} : {type_label} — {msg_ar}")
                else:
                    lignes.append(f"• {num} : {type_label}")
        else:
            for al in a_notifier[:3]:
                num = str(al.get("numero_dossier") or f"#{al.get('id_reclamation')}")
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


# =============================================================================
# AGENT SILENCIEUX D'ALERTES POUR POSTES RÉSEAU (APP FERMÉE)
# =============================================================================

ALERT_AGENT_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
ALERT_AGENT_VALUE_NAME = "MeublesCinqEtoiles_SAV_AlertAgent"
VELOPACK_APP_ID = "MeublesCinqEtoiles.SAV"


def resolve_velopack_desktop_exe() -> Optional[Path]:
    """Retourne le chemin de SAV_Desktop.exe installé via Velopack s'il existe."""
    local_app = os.environ.get("LOCALAPPDATA", "").strip()
    if not local_app:
        return None
    cand = Path(local_app) / VELOPACK_APP_ID / "current" / "SAV_Desktop.exe"
    return cand if cand.is_file() else None


def get_alert_agent_command(working_dir: Optional[Path] = None) -> str:
    """
    Construit la ligne de commande de l'agent d'alertes silencieux pour le démarrage Windows.
    Privilégie l'exécutable Velopack (`%LOCALAPPDATA%\\MeublesCinqEtoiles.SAV\\current\\SAV_Desktop.exe`)
    pour rester automatiquement à jour lors des mises à jour Velopack.
    """
    wd = (working_dir or Path.cwd()).resolve()
    vpk_exe = resolve_velopack_desktop_exe()
    if vpk_exe is not None:
        return f'"{vpk_exe}" --agent-alertes --workdir "{wd}"'

    exe = Path(sys.executable).resolve()
    if exe.name.lower() in ("python.exe", "pythonw.exe"):
        pyw = exe.with_name("pythonw.exe")
        runner = pyw if pyw.is_file() else exe
        script = (Path(__file__).resolve().parent / "sav_main.py").resolve()
        return f'"{runner}" "{script}" --agent-alertes --workdir "{wd}"'
    return f'"{exe}" --agent-alertes --workdir "{wd}"'


def is_alert_agent_autostart_enabled() -> bool:
    """Indique si l'agent d'alertes SAV est enregistré au démarrage de session Windows (HKCU Run)."""
    if os.name != "nt":
        return False
    try:
        import winreg  # type: ignore

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, ALERT_AGENT_RUN_KEY, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, ALERT_AGENT_VALUE_NAME)
            return bool(str(val or "").strip())
    except FileNotFoundError:
        return False
    except Exception:
        return False


def set_alert_agent_autostart(enabled: bool, working_dir: Optional[Path] = None) -> Tuple[bool, str]:
    """Active ou désactive le démarrage automatique de l'agent d'alertes Windows (HKCU Run, sans UAC)."""
    if os.name != "nt":
        return False, "Le démarrage automatique Windows n'est disponible que sous Windows."
    try:
        import winreg  # type: ignore

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            ALERT_AGENT_RUN_KEY,
            0,
            winreg.KEY_SET_VALUE | winreg.KEY_READ,
        ) as key:
            if enabled:
                cmd = get_alert_agent_command(working_dir=working_dir)
                winreg.SetValueEx(key, ALERT_AGENT_VALUE_NAME, 0, winreg.REG_SZ, cmd)
                return True, "Alertes Windows en arrière-plan activées au démarrage de session."
            try:
                winreg.DeleteValue(key, ALERT_AGENT_VALUE_NAME)
            except FileNotFoundError:
                pass
            return True, "Alertes Windows en arrière-plan désactivées au démarrage."
    except Exception as exc:
        logger.warning("Impossible de modifier le démarrage automatique des alertes : %s", exc)
        return False, f"Erreur registre Windows : {exc}"


def launch_alert_agent_background(working_dir: Optional[Path] = None) -> bool:
    """Lance l'agent d'alertes silencieux immédiatement en arrière-plan (détaché, sans fenêtre)."""
    if os.name != "nt":
        return False
    wd = (working_dir or Path.cwd()).resolve()
    vpk_exe = resolve_velopack_desktop_exe()
    if vpk_exe is not None:
        argv = [str(vpk_exe), "--agent-alertes", "--workdir", str(wd)]
    else:
        exe = Path(sys.executable).resolve()
        if exe.name.lower() in ("python.exe", "pythonw.exe"):
            pyw = exe.with_name("pythonw.exe")
            runner = pyw if pyw.is_file() else exe
            script = (Path(__file__).resolve().parent / "sav_main.py").resolve()
            argv = [str(runner), str(script), "--agent-alertes", "--workdir", str(wd)]
        else:
            argv = [str(exe), "--agent-alertes", "--workdir", str(wd)]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
    try:
        subprocess.Popen(
            argv,
            cwd=str(wd),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
        )
        return True
    except Exception as exc:
        logger.warning("Impossible de lancer l'agent d'alertes en arrière-plan : %s", exc)
        return False


def _acquire_single_instance_mutex(name: str = r"Local\MeublesCinqEtoiles_SAV_AlertAgent") -> Optional[int]:
    """Acquiert un mutex Windows nommé pour éviter les instances multiples de l'agent d'alertes."""
    if os.name != "nt":
        return 1
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.CreateMutexW(None, False, name)
        if not handle:
            return None
        # ERROR_ALREADY_EXISTS = 183
        if kernel32.GetLastError() == 183:
            kernel32.CloseHandle(handle)
            return None
        return int(handle)
    except Exception:
        return 1


def _release_single_instance_mutex(handle: Optional[int]) -> None:
    if os.name != "nt" or not handle or handle == 1:
        return
    try:
        import ctypes

        ctypes.windll.kernel32.CloseHandle(handle)
    except Exception:
        pass


def is_alert_agent_running(name: str = r"Local\MeublesCinqEtoiles_SAV_AlertAgent") -> bool:
    """Indique si une instance de l'agent d'alertes Windows tourne déjà dans la session courante."""
    if os.name != "nt":
        return False
    try:
        import ctypes

        SYNCHRONIZE = 0x00100000
        h = ctypes.windll.kernel32.OpenMutexW(SYNCHRONIZE, False, name)
        if h:
            ctypes.windll.kernel32.CloseHandle(h)
            return True
        return False
    except Exception:
        return False


def _desktop_session_file() -> Optional[Path]:
    local_app = os.environ.get("LOCALAPPDATA", "").strip()
    if not local_app:
        return None
    return Path(local_app) / VELOPACK_APP_ID / "active_session.json"


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0 or os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        h = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not h:
            return False
        try:
            code = wintypes.DWORD(0)
            if not ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code)):
                return False
            return int(code.value) == STILL_ACTIVE
        finally:
            ctypes.windll.kernel32.CloseHandle(h)
    except Exception:
        return False


def write_active_desktop_session(login: str) -> None:
    """Enregistre l'utilisateur Desktop actif (session Windows locale uniquement) pour l'agent Tray."""
    import json

    sf = _desktop_session_file()
    if sf is None:
        return
    try:
        sf.parent.mkdir(parents=True, exist_ok=True)
        sf.write_text(
            json.dumps({"login": (login or "").strip().lower(), "pid": os.getpid()}),
            encoding="utf-8",
        )
    except Exception:
        pass


def clear_active_desktop_session() -> None:
    """Efface le fichier de session Desktop si le PID correspond au processus courant."""
    import json

    sf = _desktop_session_file()
    if sf is None or not sf.is_file():
        return
    try:
        data = json.loads(sf.read_text(encoding="utf-8"))
        if int(data.get("pid") or 0) in (0, os.getpid()):
            sf.unlink(missing_ok=True)
    except Exception:
        try:
            sf.unlink(missing_ok=True)
        except Exception:
            pass


def read_active_desktop_session() -> Optional[str]:
    """Retourne le login Desktop actif s'il appartient à un processus vivant de la session Windows."""
    import json

    sf = _desktop_session_file()
    if sf is None or not sf.is_file():
        return None
    try:
        data = json.loads(sf.read_text(encoding="utf-8"))
        pid = int(data.get("pid") or 0)
        login = str(data.get("login") or "").strip().lower()
        if not login or not _is_pid_alive(pid):
            return None
        return login
    except Exception:
        return None


def run_client_alert_agent(
    *,
    poll_interval_sec: Optional[float] = None,
    cooldown_minutes: int = 60,
    stop_event: Optional[threading.Event] = None,
    db_factory: Optional[Callable[[], Any]] = None,
    notify_fn: Callable[..., bool] = send_windows_notification,
    single_instance: bool = True,
) -> int:
    """
    Boucle légère d'arrière-plan (sans interface Qt) destinée aux postes réseau :
    interroge périodiquement la base SAV (distante via Tailscale/Hrana ou locale)
    et affiche les notifications système Windows même lorsque l'application est fermée.
    """
    mutex_handle: Optional[int] = None
    if single_instance:
        mutex_handle = _acquire_single_instance_mutex()
        if mutex_handle is None:
            logger.info("Agent d'alertes SAV déjà actif sur cette session — arrêt de l'instance doublon.")
            return 0

    ev = stop_event or threading.Event()
    env_interval = os.environ.get("SAV_ALERT_AGENT_INTERVAL_SEC", "").strip()
    override_sec: Optional[float] = poll_interval_sec
    if override_sec is None and env_interval:
        try:
            override_sec = max(10.0, float(env_interval))
        except ValueError:
            override_sec = None

    def _default_db_factory() -> Any:
        from sav_database import SAVDatabase

        return SAVDatabase.from_config()

    factory = db_factory or _default_db_factory
    notifier: Optional[ServerAlertNotifier] = None

    try:
        logger.info("Agent d'alertes SAV démarré (workdir=%s).", Path.cwd())
        while not ev.is_set():
            try:
                if notifier is None:
                    db = factory()
                    notifier = ServerAlertNotifier(
                        db,
                        notify_fn=notify_fn,
                        cooldown_minutes=cooldown_minutes,
                    )
                notifier.check_once()
                wait_sec = override_sec if override_sec is not None else notifier._get_interval_seconds()
            except Exception as exc:
                logger.warning("Agent d'alertes : erreur temporaire de connexion/vérification (%s).", exc)
                notifier = None
                wait_sec = override_sec if override_sec is not None else 120.0
            ev.wait(timeout=max(0.05, float(wait_sec)))
        return 0
    finally:
        _release_single_instance_mutex(mutex_handle)
