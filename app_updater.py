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
from pathlib import Path
from typing import Any, Callable, Dict, Optional

APP_ID = "MeublesCinqEtoiles.SAV"
APP_VERSION = "0.1.0-beta.4"
DEFAULT_UPDATE_REPO_URL = "https://github.com/hentatikais/SAV"
MOBILE_UPDATE_ASSET_NAME = "SAV_Serveur_Mobile-win.zip"

logger = logging.getLogger("sav.updater")


def get_mobile_server_version() -> str:
    """Retourne la version du Serveur Mobile en cours d'exécution (`sav_mobile_version.txt` ou `APP_VERSION`)."""
    import sys
    from pathlib import Path

    try:
        ver_file = Path(sys.executable).resolve().parent / "sav_mobile_version.txt"
        if ver_file.is_file():
            ver = ver_file.read_text(encoding="utf-8").strip().lstrip("v")
            if ver:
                return ver
    except Exception:
        pass
    return APP_VERSION


def detect_local_mobile_workdir() -> Optional[Path]:
    """
    Détecte le dossier d'installation local du Serveur Mobile (PC Serveur uniquement).
    Retourne `None` sur un Poste Client Distant ou si `SAV_Serveur_Mobile.exe` est absent localement.
    """
    import sys
    from pathlib import Path

    try:
        from db_backend import load_db_config

        if load_db_config().mode_poste == "CLIENT_DISTANT":
            return None
    except Exception:
        pass

    exe_dir = Path(sys.executable).resolve().parent
    candidates = [
        Path.cwd(),
        exe_dir.parent.parent,
        exe_dir.parent,
        Path(r"C:\Program Files\MeublesCinqEtoiles\SAV"),
    ]
    seen: set[str] = set()
    for base in candidates:
        try:
            key = str(base.resolve()).lower()
        except Exception:
            continue
        if key in seen:
            continue
        seen.add(key)
        if (base / "mobile" / "mobile_api.dist" / "SAV_Serveur_Mobile.exe").is_file():
            return base.resolve()
    return None


def get_local_mobile_version(workdir: Optional[Path] = None) -> Optional[str]:
    """Lit `sav_mobile_version.txt` dans `<workdir>/mobile/mobile_api.dist/` si présent."""
    base = workdir or detect_local_mobile_workdir()
    if base is None:
        return None
    ver_file = base / "mobile" / "mobile_api.dist" / "sav_mobile_version.txt"
    if not ver_file.is_file():
        return None
    try:
        ver = ver_file.read_text(encoding="utf-8").strip().lstrip("v")
        return ver or None
    except Exception:
        return None


def _resolve_mobile_archive_url(source_url: str, target_version: str) -> str:
    url = source_url.strip().rstrip("/")
    ver = target_version.strip().lstrip("v")
    if "github.com/" in url.lower():
        if url.endswith(".git"):
            url = url[:-4]
        return f"{url}/releases/download/v{ver}/{MOBILE_UPDATE_ASSET_NAME}"
    return f"{url}/{MOBILE_UPDATE_ASSET_NAME}"


def _extract_mobile_archive_safe(zip_path: Path, staging_dir: Path) -> None:
    import zipfile

    root = staging_dir.resolve()
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            rel = info.filename.replace("\\", "/").lstrip("/")
            if not rel or ".." in rel.split("/"):
                raise ValueError(f"Entrée ZIP invalide (path traversal) : {info.filename}")
            dest = (root / rel).resolve()
            dest.relative_to(root)
            dest.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, open(dest, "wb") as dst:
                dst.write(src.read())


def _is_dir_writable(folder: Path) -> bool:
    import uuid

    probe = folder / f".sav_write_test_{uuid.uuid4().hex[:8]}"
    try:
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return True
    except Exception:
        return False


def _run_ps_script_sync(ps_script: Path, *, elevate: bool = False) -> int:
    import subprocess
    import sys

    args = f'-NoProfile -ExecutionPolicy Bypass -File "{ps_script}"'
    if not elevate or sys.platform != "win32":
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps_script)],
            capture_output=True,
            text=True,
            timeout=180,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode != 0:
            logger.warning("Script MAJ mobile (%s) stderr=%s", proc.returncode, (proc.stderr or "")[:400])
        return proc.returncode

    import ctypes
    from ctypes import wintypes

    class SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("fMask", wintypes.ULONG),
            ("hwnd", wintypes.HWND),
            ("lpVerb", wintypes.LPCWSTR),
            ("lpFile", wintypes.LPCWSTR),
            ("lpParameters", wintypes.LPCWSTR),
            ("lpDirectory", wintypes.LPCWSTR),
            ("nShow", ctypes.c_int),
            ("hInstApp", wintypes.HINSTANCE),
            ("lpIDList", ctypes.c_void_p),
            ("lpClass", wintypes.LPCWSTR),
            ("hkeyClass", wintypes.HKEY),
            ("dwHotKey", wintypes.DWORD),
            ("hIcon", wintypes.HANDLE),
            ("hProcess", wintypes.HANDLE),
        ]

    SEE_MASK_NOCLOSEPROCESS = 0x00000040
    SW_HIDE = 0
    sei = SHELLEXECUTEINFOW()
    sei.cbSize = ctypes.sizeof(SHELLEXECUTEINFOW)
    sei.fMask = SEE_MASK_NOCLOSEPROCESS
    sei.lpVerb = "runas"
    sei.lpFile = "powershell.exe"
    sei.lpParameters = args
    sei.nShow = SW_HIDE
    if not ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(sei)):
        raise PermissionError("Élévation administrateur refusée pour mettre à jour le Serveur Mobile.")
    h_proc = sei.hProcess
    if not h_proc:
        return 0
    try:
        ctypes.windll.kernel32.WaitForSingleObject(h_proc, 180000)
        exit_code = wintypes.DWORD(0)
        ctypes.windll.kernel32.GetExitCodeProcess(h_proc, ctypes.byref(exit_code))
        return int(exit_code.value)
    finally:
        ctypes.windll.kernel32.CloseHandle(h_proc)


def update_local_mobile_server(
    target_version: str,
    *,
    source_url: Optional[str] = None,
    access_token: Optional[str] = None,
    workdir: Optional[Path] = None,
    timeout: float = 120.0,
) -> Dict[str, Any]:
    """
    Télécharge `SAV_Serveur_Mobile-win.zip` de la release cible et met à jour
    `<workdir>\\mobile\\mobile_api.dist` + `mobile_web` sur le PC Serveur,
    en arrêtant puis redémarrant le service Windows `SAV_Serveur_Mobile_MCE`.
    Préserve intégralement `data/`, `media/`, `db_config.json` et `erp_config.json`.
    """
    import shutil
    import tempfile
    import urllib.error
    import urllib.request
    from pathlib import Path

    target_dir = workdir or detect_local_mobile_workdir()
    if target_dir is None:
        return {"updated": False, "skipped": True, "reason": "not_server"}

    url = (source_url or get_update_source_url()).strip()
    if not url:
        return {"updated": False, "skipped": True, "reason": "unconfigured"}

    zip_url = _resolve_mobile_archive_url(url, target_version)
    tok = (access_token or os.environ.get("SAV_GITHUB_TOKEN", "")).strip()
    headers = {"User-Agent": "SAV-Updater/1.0"}
    if tok:
        headers["Authorization"] = f"Bearer {tok}"

    staging = Path(tempfile.mkdtemp(prefix="sav_mobile_upd_"))
    try:
        zip_path = staging / MOBILE_UPDATE_ASSET_NAME
        req = urllib.request.Request(zip_url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp, open(zip_path, "wb") as out:
                shutil.copyfileobj(resp, out)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                logger.info("Archive mobile absente de la release (%s) — ignorée.", zip_url)
                return {"updated": False, "skipped": True, "reason": "asset_not_found", "url": zip_url}
            raise

        payload_dir = staging / "payload"
        _extract_mobile_archive_safe(zip_path, payload_dir)
        src_mobile = payload_dir / "mobile" / "mobile_api.dist"
        if not (src_mobile / "SAV_Serveur_Mobile.exe").is_file():
            raise RuntimeError("Archive serveur mobile invalide (SAV_Serveur_Mobile.exe manquant).")

        dst_mobile = target_dir / "mobile" / "mobile_api.dist"
        dst_web = target_dir / "mobile_web"
        src_web = payload_dir / "mobile_web"

        ver_clean = target_version.strip().lstrip("v")
        (src_mobile / "sav_mobile_version.txt").write_text(ver_clean, encoding="utf-8")

        ps_lines = [
            "$ErrorActionPreference = 'Stop'",
            f"$WorkDir = '{str(target_dir).replace(chr(39), chr(39)*2)}'",
            f"$SrcMobile = '{str(src_mobile).replace(chr(39), chr(39)*2)}'",
            f"$DstMobile = '{str(dst_mobile).replace(chr(39), chr(39)*2)}'",
            f"$SrcWeb = '{str(src_web).replace(chr(39), chr(39)*2)}'",
            f"$DstWeb = '{str(dst_web).replace(chr(39), chr(39)*2)}'",
            "$Svc = Get-Service -Name 'SAV_Serveur_Mobile_MCE' -ErrorAction SilentlyContinue",
            "$HadSvc = $null -ne $Svc",
            "if ($HadSvc -and $Svc.Status -ne 'Stopped') {",
            "    Stop-Service -Name 'SAV_Serveur_Mobile_MCE' -Force -ErrorAction SilentlyContinue",
            "    for ($i = 0; $i -lt 30; $i++) {",
            "        Start-Sleep -Milliseconds 500",
            "        $Svc = Get-Service -Name 'SAV_Serveur_Mobile_MCE' -ErrorAction SilentlyContinue",
            "        if ($Svc.Status -eq 'Stopped') { break }",
            "    }",
            "}",
            "Get-Process -Name 'SAV_Serveur_Mobile' -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue",
            "Start-Sleep -Milliseconds 700",
            "New-Item -ItemType Directory -Force -Path $DstMobile | Out-Null",
            "& robocopy $SrcMobile $DstMobile /MIR /R:4 /W:1 /NFL /NDL /NJH /NJS | Out-Null",
            "if ($LASTEXITCODE -ge 8) { exit $LASTEXITCODE }",
            "if (Test-Path $SrcWeb) {",
            "    New-Item -ItemType Directory -Force -Path $DstWeb | Out-Null",
            "    & robocopy $SrcWeb $DstWeb /E /R:4 /W:1 /NFL /NDL /NJH /NJS | Out-Null",
            "    if ($LASTEXITCODE -ge 8) { exit $LASTEXITCODE }",
            "}",
            "if ($HadSvc) {",
            "    Start-Service -Name 'SAV_Serveur_Mobile_MCE'",
            "} else {",
            "    $Exe = Join-Path $DstMobile 'SAV_Serveur_Mobile.exe'",
            "    if (Test-Path $Exe) {",
            "        Start-Process -FilePath $Exe -ArgumentList @('--workdir', $WorkDir) -WorkingDirectory $WorkDir -WindowStyle Hidden",
            "    }",
            "}",
            "exit 0",
        ]
        ps_file = staging / "apply_mobile_update.ps1"
        ps_file.write_text("\n".join(ps_lines), encoding="utf-8")

        needs_uac = not _is_dir_writable(dst_mobile)
        rc = _run_ps_script_sync(ps_file, elevate=needs_uac)
        if rc != 0:
            raise RuntimeError(f"Échec de la mise à jour du Serveur Mobile (code PowerShell/Robocopy {rc}).")
        return {"updated": True, "skipped": False, "version": ver_clean, "workdir": str(target_dir)}
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def get_current_app_version() -> str:
    """Retourne la version réelle installée (manifeste Velopack, `sav_version.txt`, sinon `APP_VERSION`)."""
    import sys
    from pathlib import Path

    try:
        exe_dir = Path(sys.executable).resolve().parent
        if (exe_dir.parent / "Update.exe").is_file() or (exe_dir / "Update.exe").is_file():
            import velopack  # type: ignore

            mgr = velopack.UpdateManager(velopack.HttpSource("http://127.0.0.1"))
            ver = str(mgr.get_current_version() or "").strip().lstrip("v")
            if ver:
                return ver
    except Exception:
        pass
    try:
        ver_file = Path(sys.executable).resolve().parent / "sav_version.txt"
        if ver_file.is_file():
            ver = ver_file.read_text(encoding="utf-8").strip().lstrip("v")
            if ver:
                return ver
    except Exception:
        pass
    return APP_VERSION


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
    cur_fallback = get_current_app_version()
    if not url:
        return {
            "status": "unconfigured",
            "available": False,
            "current_version": cur_fallback,
            "target_version": None,
            "message": "URL GitHub / serveur de mises à jour non configurée.",
            "update_info": None,
            "manager": None,
        }
    try:
        mgr = _make_update_manager(url, access_token=access_token)
        current_ver = str(mgr.get_current_version() or cur_fallback)
        update_info = mgr.check_for_updates()
        if update_info is None:
            mobile_wd = detect_local_mobile_workdir()
            mobile_ver = get_local_mobile_version(mobile_wd) if mobile_wd is not None else None
            mobile_outdated = (mobile_wd is not None) and (mobile_ver != current_ver)
            return {
                "status": "up_to_date",
                "available": False,
                "current_version": current_ver,
                "target_version": None,
                "mobile_outdated": mobile_outdated,
                "mobile_version": mobile_ver,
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
                "current_version": cur_fallback,
                "target_version": None,
                "message": f"Mode développement / non installé via Velopack (v{cur_fallback}).",
                "update_info": None,
                "manager": None,
            }
        return {
            "status": "error",
            "available": False,
            "current_version": cur_fallback,
            "target_version": None,
            "message": f"Vérification impossible : {msg}",
            "update_info": None,
            "manager": None,
        }


def download_and_apply_update(
    manager: Any,
    update_info: Any,
    progress_callback: Optional[Callable[[int], None]] = None,
    *,
    source_url: Optional[str] = None,
    access_token: Optional[str] = None,
) -> None:
    """
    Télécharge le paquet Desktop Velopack, met à jour le Serveur Mobile local s'il est
    présent sur ce PC Serveur, puis applique la mise à jour Desktop et redémarre.
    """
    if progress_callback is not None:
        manager.download_updates(update_info, progress_callback)
    else:
        manager.download_updates(update_info)

    target_asset = getattr(update_info, "TargetFullRelease", None)
    target_ver = str(getattr(target_asset, "Version", "") or "").strip().lstrip("v")
    if target_ver and detect_local_mobile_workdir() is not None:
        try:
            update_local_mobile_server(
                target_ver,
                source_url=source_url,
                access_token=access_token,
            )
        except Exception as exc:
            logger.error("Échec mise à jour Serveur Mobile v%s : %s", target_ver, exc)
            raise RuntimeError(
                f"Téléchargement Desktop prêt, mais la mise à jour du Serveur Mobile a échoué : {exc}"
            ) from exc

    manager.apply_updates_and_restart(update_info)
