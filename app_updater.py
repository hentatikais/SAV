# -*- coding: utf-8 -*-
"""
app_updater.py — Mises à jour automatiques Velopack (GitHub Releases ou serveur HTTP/Tailscale).

Fonctionne de manière 100 % transparente :
  - En mode développement Python (`python sav_main.py`) : aucune erreur si non installé via Velopack.
  - En mode production (installé via `MeublesCinqEtoiles.SAV-win-Setup.exe`) :
      1. `init_velopack_bootstrap()` exécute les hooks Velopack dès le lancement du processus.
      2. `check_for_updates_sync()` vérifie GitHub Releases (ou une URL HTTP) en arrière-plan.
      3. `download_and_apply_update()` télécharge le paquet delta/complet et redémarre l'app.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Callable, Dict, Optional

APP_ID = "MeublesCinqEtoiles.SAV"
APP_VERSION = "0.1.0-alpha.5"
DEFAULT_UPDATE_REPO_URL = "https://github.com/hentatikais/SAV"

logger = logging.getLogger("sav.updater")


def get_update_source_url() -> str:
    """Retourne l'URL du dépôt GitHub (ou serveur HTTP) configurée pour les mises à jour Velopack."""
    env_url = os.environ.get("SAV_UPDATE_URL", "").strip()
    if env_url:
        return env_url
    try:
        from db_backend import load_db_config

        cfg = load_db_config()
        url = getattr(cfg, "update_repo_url", "") or ""
        if url.strip():
            return url.strip()
    except Exception:
        pass
    return DEFAULT_UPDATE_REPO_URL


def init_velopack_bootstrap() -> None:
    """
    Doit être appelé tout au début de `sav_main.py` (avant `QApplication`).
    Gère les événements d'installation / mise à jour / désinstallation Velopack.
    Ignoré silencieusement en mode développement Python (`python sav_main.py`).
    """
    import sys
    from pathlib import Path

    exe_path = Path(sys.executable).resolve()
    is_velopack_installed = (exe_path.parent.parent / "Update.exe").is_file() or (
        exe_path.parent / "Update.exe"
    ).is_file()
    if not is_velopack_installed:
        return
    try:
        import velopack  # type: ignore

        velopack.App().run()
    except ImportError:
        pass
    except Exception as exc:
        logger.debug("Bootstrap Velopack ignoré : %s", exc)


def _make_update_manager(source_url: str, access_token: Optional[str] = None) -> Any:
    import velopack  # type: ignore

    url = source_url.strip()
    if not url:
        raise ValueError("URL de mise à jour non configurée (dépôt GitHub ou serveur HTTP).")
    if "github.com" in url.lower():
        tok = (access_token or os.environ.get("SAV_GITHUB_TOKEN", "")).strip() or None
        source = velopack.GithubSource(url, access_token=tok, prerelease=True)
    else:
        source = velopack.HttpSource(url)
    return velopack.UpdateManager(source)


def check_for_updates_sync(
    source_url: Optional[str] = None,
    access_token: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Vérifie si une mise à jour Velopack est disponible.
    Ne lève pas d'erreur en mode dev non packagé : retourne `status='not_installed'`.
    """
    url = (source_url or get_update_source_url()).strip()
    if not url:
        return {
            "status": "unconfigured",
            "available": False,
            "current_version": APP_VERSION,
            "target_version": None,
            "message": "URL GitHub / serveur de mises à jour non configurée.",
            "update_info": None,
            "manager": None,
        }
    try:
        mgr = _make_update_manager(url, access_token=access_token)
        current_ver = str(mgr.get_current_version() or APP_VERSION)
        update_info = mgr.check_for_updates()
        if update_info is None:
            return {
                "status": "up_to_date",
                "available": False,
                "current_version": current_ver,
                "target_version": None,
                "message": f"Application à jour (v{current_ver}).",
                "update_info": None,
                "manager": mgr,
            }
        target_asset = getattr(update_info, "TargetFullRelease", None)
        target_ver = str(getattr(target_asset, "Version", "") or "nouvelle version")
        return {
            "status": "available",
            "available": True,
            "current_version": current_ver,
            "target_version": target_ver,
            "message": f"Mise à jour disponible : v{current_ver} → v{target_ver}.",
            "update_info": update_info,
            "manager": mgr,
        }
    except ImportError:
        return {
            "status": "unavailable",
            "available": False,
            "current_version": APP_VERSION,
            "target_version": None,
            "message": "Le module `velopack` n'est pas installé.",
            "update_info": None,
            "manager": None,
        }
    except Exception as exc:
        msg = str(exc)
        low = msg.lower()
        if (
            "locator" in low
            or "auto-locate" in low
            or "update.exe" in low
            or "not installed" in low
            or "not properly installed" in low
            or "portable" in low
        ):
            return {
                "status": "not_installed",
                "available": False,
                "current_version": APP_VERSION,
                "target_version": None,
                "message": f"Mode développement / non installé via Velopack (v{APP_VERSION}).",
                "update_info": None,
                "manager": None,
            }
        return {
            "status": "error",
            "available": False,
            "current_version": APP_VERSION,
            "target_version": None,
            "message": f"Vérification impossible : {msg}",
            "update_info": None,
            "manager": None,
        }


def download_and_apply_update(
    manager: Any,
    update_info: Any,
    progress_callback: Optional[Callable[[int], None]] = None,
) -> None:
    """Télécharge le paquet Velopack puis applique la mise à jour et redémarre l'application."""
    if progress_callback is not None:
        manager.download_updates(update_info, progress_callback)
    else:
        manager.download_updates(update_info)
    manager.apply_updates_and_restart(update_info)
