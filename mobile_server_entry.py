# -*- coding: utf-8 -*-
"""
mobile_server_entry.py — Point d'entrée ultra-rapide pour `SAV_Serveur_Mobile.exe` (Nuitka).

Rôle critique :
  - En mode `--service` (Service Windows `SAV_Serveur_Mobile_MCE`), ne charge AUCUNE bibliothèque lourde
    (`starlette`, `uvicorn`, `faster_whisper`, `onnxruntime`, `av`, `PIL`, `reportlab`) avant d'appeler
    `StartServiceCtrlDispatcherW()`. Le service répond au SCM Windows en < 0,3 s (évite l'erreur 1053),
    puis importe `mobile_api` et démarre Uvicorn dans le thread de travail.
  - En mode `--install-service` / `--uninstall-service` : s'exécute instantanément sans charger l'app.
  - En mode normal (sans flag) : démarre directement Uvicorn sur `127.0.0.1:8000`.
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from sav_logging import setup_logging


def _apply_cli_workdir(argv: List[str]) -> Optional[Path]:
    """Applique `--workdir <dossier>` avant toute ouverture de log ou base SQLite."""
    for idx, arg in enumerate(argv):
        if arg == "--workdir" and idx + 1 < len(argv):
            cand = Path(argv[idx + 1]).expanduser()
            if cand.is_dir():
                resolved = cand.resolve()
                os.chdir(resolved)
                return resolved
            return None
        if arg.startswith("--workdir="):
            cand = Path(arg.split("=", 1)[1]).expanduser()
            if cand.is_dir():
                resolved = cand.resolve()
                os.chdir(resolved)
                return resolved
            return None
    return None


def _silence_stdio_if_needed(force_silence: bool) -> bool:
    """Redirige stdout/stderr vers os.devnull si compilé sans console ou en Service Windows."""
    has_console = (not force_silence) and sys.stdout is not None and sys.stderr is not None
    if not has_console:
        devnull = open(os.devnull, "w", encoding="utf-8")
        if sys.stdout is None or force_silence:
            sys.stdout = devnull
        if sys.stderr is None or force_silence:
            sys.stderr = devnull
    return has_console


def main(argv: Optional[List[str]] = None) -> int:
    cli_args = list(sys.argv[1:] if argv is None else argv)
    _apply_cli_workdir(cli_args)

    if "--install-service" in cli_args:
        from win_service import install_windows_service

        ok, msg = install_windows_service(Path(sys.executable), Path.cwd(), start_now=True)
        if sys.stdout is not None:
            print(msg)
        return 0 if ok else 1

    if "--uninstall-service" in cli_args:
        from win_service import uninstall_windows_service

        ok, msg = uninstall_windows_service()
        if sys.stdout is not None:
            print(msg)
        return 0 if ok else 1

    is_service_mode = "--service" in cli_args
    os.environ["SAV_MOBILE_LAZY_APP"] = "1"
    if is_service_mode:
        os.environ.setdefault("SAV_JWT_SECRET_FILE", "data/jwt_secret_service.dpapi")

    has_console = _silence_stdio_if_needed(is_service_mode)
    setup_logging("sav_server", attach_console=has_console, capture_uvicorn=True)
    srv_log = logging.getLogger("sav.server")

    if is_service_mode:
        from win_service import run_as_windows_service

        uv_holder: Dict[str, Any] = {"server": None}

        def _start_srv() -> None:
            try:
                srv_log.info("Démarrage Service Windows SAV (workdir=%s)...", Path.cwd())
                import uvicorn
                from mobile_api import BIND_HOST, BIND_PORT, create_mobile_app

                srv_app = create_mobile_app(
                    enable_windows_notifications=False,
                    enable_stt_preload=True,
                )
                uv_config = uvicorn.Config(srv_app, host=BIND_HOST, port=BIND_PORT, log_config=None)
                uv_server = uvicorn.Server(uv_config)
                uv_server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
                uv_holder["server"] = uv_server
                uv_server.run()
            except BaseException:
                srv_log.exception("Échec fatal au démarrage du Service Windows SAV.")
                raise

        def _stop_srv() -> None:
            srv = uv_holder.get("server")
            if srv is not None:
                srv.should_exit = True

        return run_as_windows_service(_start_srv, _stop_srv)

    import uvicorn
    from mobile_api import BIND_HOST, BIND_PORT, _disable_windows_console_quick_edit, create_mobile_app

    if has_console:
        _disable_windows_console_quick_edit()

    srv_app = create_mobile_app(
        enable_windows_notifications=True,
        enable_stt_preload=True,
    )
    uvicorn.run(srv_app, host=BIND_HOST, port=BIND_PORT, log_config=None)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
