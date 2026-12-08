# -*- coding: utf-8 -*-
"""
win_service.py — Wrapper natif Service Windows (SCM) en Python pur (`ctypes`, zéro dépendance externe).

Permet d'exécuter `SAV_Serveur_Mobile.exe` comme un véritable Service Windows (`SAV_Serveur_Mobile_MCE`) :
  - Démarre automatiquement au boot de Windows Server (même sans session ouverte).
  - Redémarre automatiquement en cas de crash (`sc failure ... restart`).
  - Arrêt propre sur `STOP` / `SHUTDOWN` via le Service Control Manager (SCM).
"""

from __future__ import annotations

import ctypes
import logging
import os
import subprocess
import threading
from ctypes import wintypes
from pathlib import Path
from typing import Callable, Optional, Tuple

SERVICE_NAME = "SAV_Serveur_Mobile_MCE"
SERVICE_DISPLAY_NAME = "Module SAV - Serveur Mobile, Base Hrana & STT (MEUBLES CINQ ETOILES)"
SERVICE_DESCRIPTION = (
    "Serveur local 127.0.0.1:8000 (API PWA Techniciens, Base distante Hrana v2, Dictee STT) "
    "pour le Module SAV MEUBLES CINQ ETOILES."
)

# Constantes Win32 SCM
SERVICE_WIN32_OWN_PROCESS = 0x00000010
SERVICE_STOPPED = 0x00000001
SERVICE_START_PENDING = 0x00000002
SERVICE_STOP_PENDING = 0x00000003
SERVICE_RUNNING = 0x00000004
SERVICE_ACCEPT_STOP = 0x00000001
SERVICE_ACCEPT_SHUTDOWN = 0x00000004
SERVICE_CONTROL_STOP = 0x00000001
SERVICE_CONTROL_INTERROGATE = 0x00000004
SERVICE_CONTROL_SHUTDOWN = 0x00000005
NO_ERROR = 0

logger = logging.getLogger("sav.service")


class SERVICE_STATUS(ctypes.Structure):
    _fields_ = [
        ("dwServiceType", wintypes.DWORD),
        ("dwCurrentState", wintypes.DWORD),
        ("dwControlsAccepted", wintypes.DWORD),
        ("dwWin32ExitCode", wintypes.DWORD),
        ("dwServiceSpecificExitCode", wintypes.DWORD),
        ("dwCheckPoint", wintypes.DWORD),
        ("dwWaitHint", wintypes.DWORD),
    ]


def build_service_binpath(exe_path: Path, workdir: Path) -> str:
    """Construit le paramètre `binPath` exact pour `sc.exe create`."""
    return f'"{exe_path.resolve()}" --service --workdir "{workdir.resolve()}"'


def _run_sc(args: list[str]) -> Tuple[int, str]:
    proc = subprocess.run(
        ["sc.exe", *args],
        capture_output=True,
        text=True,
        timeout=30,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    out = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
    return proc.returncode, out


def install_windows_service(
    exe_path: Path,
    workdir: Path,
    *,
    service_name: str = SERVICE_NAME,
    start_now: bool = True,
) -> Tuple[bool, str]:
    """
    Installe (ou met à jour) le Service Windows natif `SAV_Serveur_Mobile_MCE` en démarrage automatique
    avec relance automatique en cas d'échec. Nécessite des droits Administrateur.
    """
    if os.name != "nt":
        return False, "L'installation de Service Windows n'est disponible que sous Windows."

    exe = exe_path.resolve()
    wd = workdir.resolve()
    if not exe.is_file():
        return False, f"Exécutable serveur introuvable : {exe}"

    # Arrêter / supprimer une ancienne version éventuelle du service
    _run_sc(["stop", service_name])
    _run_sc(["delete", service_name])

    binpath = build_service_binpath(exe, wd)
    # Important : sc.exe exige que chaque `cle=` et sa valeur soient deux arguments séparés !
    rc, out = _run_sc(
        [
            "create",
            service_name,
            "binPath=",
            binpath,
            "start=",
            "auto",
            "DisplayName=",
            SERVICE_DISPLAY_NAME,
        ]
    )
    if rc != 0:
        return False, f"Échec création service ({rc}) : {out}"

    _run_sc(["description", service_name, SERVICE_DESCRIPTION])
    # Relance automatique en cas de crash (5s, 15s, 30s)
    _run_sc(
        [
            "failure",
            service_name,
            "reset=",
            "86400",
            "actions=",
            "restart/5000/restart/15000/restart/30000",
        ]
    )

    if start_now:
        rc_s, out_s = _run_sc(["start", service_name])
        if rc_s != 0 and "1056" not in out_s:  # 1056 = already running
            return False, f"Service créé mais échec démarrage ({rc_s}) : {out_s}"

    return True, f"Service Windows '{service_name}' installé et démarré ({exe})."


def uninstall_windows_service(service_name: str = SERVICE_NAME) -> Tuple[bool, str]:
    """Arrête et supprime le Service Windows `SAV_Serveur_Mobile_MCE`."""
    if os.name != "nt":
        return False, "Disponible uniquement sous Windows."
    _run_sc(["stop", service_name])
    rc, out = _run_sc(["delete", service_name])
    if rc != 0 and "1060" not in out:  # 1060 = service does not exist
        return False, f"Échec suppression service ({rc}) : {out}"
    return True, f"Service Windows '{service_name}' supprimé."


def run_as_windows_service(
    start_fn: Callable[[], None],
    stop_fn: Callable[[], None],
    *,
    service_name: str = SERVICE_NAME,
) -> int:
    """
    Exécute le processus courant comme un Service Windows géré par le SCM (`StartServiceCtrlDispatcherW`).
    `start_fn()` est exécuté dans un thread dédié (doit bloquer tant que le serveur tourne).
    `stop_fn()` est appelé lors d'un arrêt `STOP` ou `SHUTDOWN` demandé par Windows.
    """
    if os.name != "nt":
        raise RuntimeError("run_as_windows_service est réservé à Windows.")

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

    LPHANDLER_FUNCTION_EX = ctypes.WINFUNCTYPE(
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.LPVOID,
    )
    LPSERVICE_MAIN_FUNCTIONW = ctypes.WINFUNCTYPE(
        None,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.LPWSTR),
    )

    class SERVICE_TABLE_ENTRYW(ctypes.Structure):
        _fields_ = [
            ("lpServiceName", wintypes.LPWSTR),
            ("lpServiceProc", LPSERVICE_MAIN_FUNCTIONW),
        ]

    advapi32.RegisterServiceCtrlHandlerExW.argtypes = [
        wintypes.LPCWSTR,
        LPHANDLER_FUNCTION_EX,
        wintypes.LPVOID,
    ]
    advapi32.RegisterServiceCtrlHandlerExW.restype = wintypes.HANDLE

    advapi32.SetServiceStatus.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(SERVICE_STATUS),
    ]
    advapi32.SetServiceStatus.restype = wintypes.BOOL

    advapi32.StartServiceCtrlDispatcherW.argtypes = [ctypes.POINTER(SERVICE_TABLE_ENTRYW)]
    advapi32.StartServiceCtrlDispatcherW.restype = wintypes.BOOL

    status_handle: dict[str, Optional[int]] = {"h": None}
    stop_event = threading.Event()
    checkpoint = {"n": 0}

    def _set_status(state: int, *, wait_hint: int = 0, exit_code: int = NO_ERROR) -> None:
        h = status_handle["h"]
        if not h:
            return
        st = SERVICE_STATUS()
        st.dwServiceType = SERVICE_WIN32_OWN_PROCESS
        st.dwCurrentState = state
        st.dwControlsAccepted = (
            (SERVICE_ACCEPT_STOP | SERVICE_ACCEPT_SHUTDOWN) if state == SERVICE_RUNNING else 0
        )
        st.dwWin32ExitCode = exit_code
        st.dwServiceSpecificExitCode = 0
        if state in (SERVICE_START_PENDING, SERVICE_STOP_PENDING):
            checkpoint["n"] += 1
            st.dwCheckPoint = checkpoint["n"]
        else:
            st.dwCheckPoint = 0
        st.dwWaitHint = wait_hint
        advapi32.SetServiceStatus(h, ctypes.byref(st))

    @LPHANDLER_FUNCTION_EX
    def _ctrl_handler(control: int, _event_type: int, _event_data: int, _context: int) -> int:
        if control in (SERVICE_CONTROL_STOP, SERVICE_CONTROL_SHUTDOWN):
            _set_status(SERVICE_STOP_PENDING, wait_hint=15000)
            stop_event.set()
            try:
                stop_fn()
            except Exception:
                logger.exception("Erreur lors de l'arrêt du service Windows.")
            return NO_ERROR
        if control == SERVICE_CONTROL_INTERROGATE:
            return NO_ERROR
        return NO_ERROR

    @LPSERVICE_MAIN_FUNCTIONW
    def _service_main(_argc: int, _argv: object) -> None:
        h = advapi32.RegisterServiceCtrlHandlerExW(service_name, _ctrl_handler, None)
        if not h:
            return
        status_handle["h"] = int(h)
        _set_status(SERVICE_START_PENDING, wait_hint=15000)

        worker_err: list[BaseException] = []

        def _worker() -> None:
            try:
                start_fn()
            except BaseException as exc:
                worker_err.append(exc)
                logger.exception("Erreur fatale dans le thread serveur Windows Service.")
            finally:
                stop_event.set()

        th = threading.Thread(target=_worker, name="sav-service-uvicorn", daemon=True)
        th.start()

        _set_status(SERVICE_RUNNING)
        stop_event.wait()

        _set_status(SERVICE_STOP_PENDING, wait_hint=15000)
        try:
            stop_fn()
        except Exception:
            pass
        th.join(timeout=15.0)
        _set_status(SERVICE_STOPPED, exit_code=(1 if worker_err else NO_ERROR))

    table = (SERVICE_TABLE_ENTRYW * 2)()
    table[0].lpServiceName = service_name
    table[0].lpServiceProc = _service_main
    table[1].lpServiceName = None
    table[1].lpServiceProc = LPSERVICE_MAIN_FUNCTIONW(0)

    ok = advapi32.StartServiceCtrlDispatcherW(table)
    if not ok:
        err = ctypes.get_last_error()
        logger.error("StartServiceCtrlDispatcherW a échoué (Win32 error=%s).", err)
        return err or 1
    return 0
