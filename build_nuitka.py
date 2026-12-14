# -*- coding: utf-8 -*-
"""
build_nuitka.py — Script de compilation Nuitka (Windows) pour le Module SAV.

Compile les deux exécutables de l'architecture 1 PC Serveur + Techniciens Web :
  1. `SAV_Desktop.exe`        : Application Bureau PySide6 (sav_main.py)
  2. `SAV_Serveur_Mobile.exe` : API Mobile Terrain + PWA (mobile_api.py, sans erp_gateway)

Exemples d'utilisation :
  python build_nuitka.py                                     # Compile Desktop + Serveur Mobile (standalone)
  python build_nuitka.py --installer                         # Compile + génère l'installeur Windows (Inno Setup)
  python build_nuitka.py --installer --download-tailscale    # Compile + embarque Tailscale + génère l'installeur
  python build_nuitka.py --installer-only                    # Regénère uniquement l'installeur (sans recompiler)
  python build_nuitka.py --target desktop                    # Compile uniquement SAV_Desktop.exe
  python build_nuitka.py --target mobile                     # Compile uniquement SAV_Serveur_Mobile.exe
  python build_nuitka.py --mode onefile                      # Génère des exécutables uniques (.exe)
  python build_nuitka.py --dry-run                           # Affiche les commandes sans exécuter
"""

from __future__ import annotations

import argparse
import collections
import os
import re
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path
from typing import List, Optional

ROOT_DIR = Path(__file__).resolve().parent
DIST_DIR = ROOT_DIR / "dist"
BUILD_DIR = ROOT_DIR / "build_nuitka"
RELEASES_DIR = ROOT_DIR / "Releases"
DEPLOY_DIR = ROOT_DIR / "deploy"
INNO_SCRIPT = DEPLOY_DIR / "setup_sav.iss"
TAILSCALE_SETUP_PATH = DEPLOY_DIR / "tailscale-setup-latest.exe"
TAILSCALE_DOWNLOAD_URL = "https://pkgs.tailscale.com/stable/tailscale-setup-latest.exe"

COMPANY_NAME = "MEUBLES CINQ ETOILES"
PRODUCT_NAME = "Module SAV"
VELOPACK_APP_ID = "MeublesCinqEtoiles.SAV"
INSTALLER_VERSION = os.environ.get("SAV_RELEASE_VERSION", "").strip().lstrip("v") or "0.1.0-beta.1"
# Windows PE file-version / product-version exige 4 entiers (ex: 0.1.0-alpha.1 -> 0.1.0.0)
_NUMERIC_VERSION = INSTALLER_VERSION.split("-", 1)[0].split("+", 1)[0]
APP_VERSION = f"{_NUMERIC_VERSION}.0" if _NUMERIC_VERSION.count(".") == 2 else _NUMERIC_VERSION
DEFAULT_ICON = ROOT_DIR / "assets" / "sav_icon.ico"


def _check_nuitka_installed() -> None:
    try:
        import nuitka  # noqa: F401
    except ImportError as exc:
        raise SystemExit(
            "Nuitka n'est pas installé dans cet interpréteur Python.\n"
            f"Installez-le avec : {sys.executable} -m pip install nuitka ordered-set zstandard"
        ) from exc


def _common_nuitka_args(
    mode: str,
    jobs: int,
    compiler: Optional[str],
    icon: Optional[Path],
    output_dir: Path,
    description: str,
    output_name: str,
    show_scons: bool = False,
    progress_only: bool = False,
) -> List[str]:
    args = [
        sys.executable,
        "-m",
        "nuitka",
        f"--{mode}",
        "--assume-yes-for-downloads",
        f"--jobs={jobs}",
        f"--output-dir={output_dir}",
        f"--output-filename={output_name}",
        f"--company-name={COMPANY_NAME}",
        f"--product-name={PRODUCT_NAME}",
        f"--file-version={APP_VERSION}",
        f"--product-version={APP_VERSION}",
        f"--file-description={description}",
        "--lto=no",
        "--remove-output",
    ]
    if show_scons:
        args.extend(["--show-progress", "--show-scons"])
    elif progress_only:
        args.append("--show-progress")
    if compiler == "mingw64":
        args.append("--mingw64")
    elif compiler == "msvc":
        args.append("--msvc=latest")
    if icon and icon.exists():
        args.append(f"--windows-icon-from-ico={icon}")
    return args


def build_desktop_cmd(
    mode: str,
    jobs: int,
    compiler: Optional[str],
    icon: Optional[Path],
    show_scons: bool = False,
    progress_only: bool = False,
) -> List[str]:
    """Construit la commande Nuitka pour l'application Desktop PySide6 (`SAV_Desktop.exe`)."""
    cmd = _common_nuitka_args(
        mode=mode,
        jobs=jobs,
        compiler=compiler,
        icon=icon,
        output_dir=DIST_DIR / "desktop",
        description="Module SAV Desktop (MEUBLES CINQ ETOILES)",
        output_name="SAV_Desktop.exe",
        show_scons=show_scons,
        progress_only=progress_only,
    )
    cmd.extend(
        [
            "--windows-console-mode=disable",
            "--enable-plugin=pyside6",
            "--include-qt-plugins=platforms,styles,imageformats,iconengines,multimedia",
            # Modules i18n / Arabe RTL, Backend multi-postes, Agent alertes & Mises à jour auto Velopack
            "--include-module=i18n",
            "--include-module=i18n_ui_ar",
            "--include-module=db_backend",
            "--include-module=migrate_to_turso",
            "--include-module=app_updater",
            "--include-module=windows_notifications",
            "--include-module=ui.tray_alert_agent",
            "--include-package=velopack",
            "--include-module=arabic_reshaper",
            "--include-module=bidi.algorithm",
            *(
                [f"--include-data-files={DEFAULT_ICON}=assets/sav_icon.ico"]
                if DEFAULT_ICON.exists()
                else []
            ),
            *(
                [f"--include-data-files={ROOT_DIR / 'erp_config.example.json'}=erp_config.example.json"]
                if (ROOT_DIR / "erp_config.example.json").exists()
                else []
            ),
            # Tous les autres modules Python (ui/*, QtPdf, QtPrintSupport, pyodbc, reportlab,
            # openpyxl, pyqtgraph, numpy, bcrypt, jwt, qrcode, PIL) sont suivis statiquement par Nuitka.
            "--nofollow-import-to=pytest",
            "--nofollow-import-to=tests",
            "--nofollow-import-to=cryptography",
            "--nofollow-import-to=mobile_api",
            "--nofollow-import-to=uvicorn",
            "--nofollow-import-to=starlette",
            "--nofollow-import-to=fastapi",
            "--nofollow-import-to=faster_whisper",
            "--nofollow-import-to=ctranslate2",
            "--nofollow-import-to=onnxruntime",
            "--nofollow-import-to=av",
            "--nofollow-import-to=tokenizers",
            "--nofollow-import-to=huggingface_hub",
            "--nofollow-import-to=httpx",
            "--nofollow-import-to=tkinter",
            "--nofollow-import-to=matplotlib",
            "--nofollow-import-to=scipy",
            "--nofollow-import-to=IPython",
            "--nofollow-import-to=PIL.ImageTk",
            "--nofollow-import-to=numpy.testing",
            "--nofollow-import-to=numpy.f2py",
            "--nofollow-import-to=pyqtgraph.examples",
            str(ROOT_DIR / "sav_main.py"),
        ]
    )
    return cmd


def build_mobile_cmd(
    mode: str,
    jobs: int,
    compiler: Optional[str],
    icon: Optional[Path],
    show_scons: bool = False,
    progress_only: bool = False,
) -> List[str]:
    """Construit la commande Nuitka pour l'API Mobile Terrain (`SAV_Serveur_Mobile.exe`)."""
    cmd = _common_nuitka_args(
        mode=mode,
        jobs=jobs,
        compiler=compiler,
        icon=icon,
        output_dir=DIST_DIR / "mobile",
        description="Module SAV Serveur Mobile PWA (127.0.0.1:8000)",
        output_name="SAV_Serveur_Mobile.exe",
        show_scons=show_scons,
        progress_only=progress_only,
    )
    cmd.extend(
        [
            "--windows-console-mode=disable",
            f"--include-data-dir={ROOT_DIR / 'mobile_web'}=mobile_web",
            # Imports dynamiques Uvicorn + Starlette multipart
            "--include-module=uvicorn.logging",
            "--include-module=uvicorn.loops.auto",
            "--include-module=uvicorn.loops.asyncio",
            "--include-module=uvicorn.protocols.http.auto",
            "--include-module=uvicorn.protocols.http.h11_impl",
            "--include-module=uvicorn.protocols.websockets.auto",
            "--include-module=uvicorn.lifespan.on",
            "--include-module=uvicorn.lifespan.off",
            "--include-module=python_multipart",
            # Modules i18n, backend Turso Cloud, Service Windows natif, API mobile et Arabe RTL
            "--include-module=mobile_api",
            "--include-module=i18n",
            "--include-module=db_backend",
            "--include-module=win_service",
            "--include-module=windows_notifications",
            "--include-module=arabic_reshaper",
            "--include-module=bidi.algorithm",
            # Moteur STT 100 % local (faster-whisper + PyAV + ONNX VAD) embarqué côté serveur uniquement
            # (les poids du modèle large-v3-turbo ~1,6 Go sont téléchargés en arrière-plan au 1er lancement)
            "--include-package=faster_whisper",
            "--include-package-data=faster_whisper",
            "--include-package=ctranslate2",
            "--include-package=onnxruntime",
            "--include-package=av",
            "--include-package=tokenizers",
            "--include-package=huggingface_hub",
            # (certifi/cacert.pem et numpy sont inclus automatiquement par Nuitka)
            # Sécurité stricte (RG-34) : jamais d'erp_gateway ni de GUI Qt dans le serveur mobile
            "--nofollow-import-to=sav_main",
            "--nofollow-import-to=erp_gateway",
            "--nofollow-import-to=pyodbc",
            "--nofollow-import-to=PySide6",
            "--nofollow-import-to=pyqtgraph",
            "--nofollow-import-to=openpyxl",
            "--nofollow-import-to=ui",
            "--nofollow-import-to=i18n_ui_ar",
            "--nofollow-import-to=numpy.testing",
            "--nofollow-import-to=numpy.f2py",
            "--nofollow-import-to=pytest",
            "--nofollow-import-to=tests",
            "--nofollow-import-to=cryptography",
            "--nofollow-import-to=tkinter",
            "--nofollow-import-to=huggingface_hub.commands",
            "--nofollow-import-to=onnxruntime.tools",
            "--nofollow-import-to=onnxruntime.quantization",
            "--nofollow-import-to=onnxruntime.transformers",
            "--nofollow-import-to=onnxruntime.training",
            "--nofollow-import-to=ctranslate2.converters",
            "--nofollow-import-to=av.datasets",
            "--nofollow-import-to=torch",
            "--nofollow-import-to=sympy",
            "--nofollow-import-to=pandas",
            "--nofollow-import-to=matplotlib",
            "--nofollow-import-to=scipy",
            str(ROOT_DIR / "mobile_server_entry.py"),
        ]
    )
    return cmd


_PCT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%")


def _run_cmd(cmd: List[str], label: str, dry_run: bool, *, progress_only: bool = False) -> None:
    print(f"\n{'=' * 72}\n[NUITKA] {label}\n{'=' * 72}", flush=True)
    if not progress_only:
        print(" ".join(f'"{c}"' if " " in c else c for c in cmd), flush=True)
    if dry_run:
        if progress_only:
            print(" ".join(f'"{c}"' if " " in c else c for c in cmd), flush=True)
        return
    if not progress_only:
        result = subprocess.run(cmd, cwd=str(ROOT_DIR), check=False)
        if result.returncode != 0:
            raise SystemExit(f"[ERREUR] La compilation Nuitka ({label}) a échoué (code {result.returncode}).")
        return

    # Mode --progress-only : affiche uniquement les paliers de pourcentage (sans noyer les logs CI)
    tail: collections.deque[str] = collections.deque(maxlen=40)
    last_pct_bucket = -1
    proc = subprocess.Popen(
        cmd,
        cwd=str(ROOT_DIR),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )
    assert proc.stdout is not None
    for raw in proc.stdout:
        line = raw.strip()
        if not line:
            continue
        tail.append(line)
        m = _PCT_RE.search(line)
        if m:
            pct = int(float(m.group(1)))
            bucket = pct // 5 * 5
            if bucket != last_pct_bucket or pct == 100:
                last_pct_bucket = bucket
                print(f"[{label}] Avancement : {pct}%", flush=True)
        elif "Successfully created" in line:
            print(f"[{label}] Avancement : 100% — Terminé.", flush=True)
    rc = proc.wait()
    if rc != 0:
        print("\n--- Dernières lignes de sortie en erreur ---", flush=True)
        for ln in tail:
            print(ln, flush=True)
        raise SystemExit(f"[ERREUR] La compilation Nuitka ({label}) a échoué (code {rc}).")


def _prepare_dist_helpers(mode: str, target: str) -> None:
    """Crée les dossiers de données partagés et le lanceur production dans `dist/`."""
    DIST_DIR.mkdir(parents=True, exist_ok=True)
    (DIST_DIR / "data" / "backups").mkdir(parents=True, exist_ok=True)
    (DIST_DIR / "data" / "logs").mkdir(parents=True, exist_ok=True)
    for sub in ("pdfs", "photos", "signatures", "audio"):
        (DIST_DIR / "media" / sub).mkdir(parents=True, exist_ok=True)
    (DIST_DIR / "exports").mkdir(parents=True, exist_ok=True)
    mobile_dist = DIST_DIR / "mobile" / "mobile_api.dist"
    if mobile_dist.is_dir():
        (mobile_dist / "sav_mobile_version.txt").write_text(INSTALLER_VERSION, encoding="utf-8")

    for cfg_name in ("erp_config.example.json", "erp_config.json", "db_config.json"):
        src = ROOT_DIR / cfg_name
        if src.exists():
            shutil.copy2(src, DIST_DIR / cfg_name)

    src_web = ROOT_DIR / "mobile_web"
    dst_web = DIST_DIR / "mobile_web"
    if target in ("all", "mobile") and src_web.exists():
        if dst_web.exists():
            shutil.rmtree(dst_web)
        shutil.copytree(src_web, dst_web)

    desktop_exe = (
        r"desktop\SAV_Desktop.exe" if mode == "onefile" else r"desktop\sav_main.dist\SAV_Desktop.exe"
    )
    mobile_exe = (
        r"mobile\SAV_Serveur_Mobile.exe"
        if mode == "onefile"
        else r"mobile\mobile_api.dist\SAV_Serveur_Mobile.exe"
    )

    bat_lines = [
        "@echo off",
        "chcp 65001 >nul",
        "title Module SAV - Production (MEUBLES CINQ ETOILES)",
        'cd /d "%~dp0"',
        "",
    ]
    if target in ("all", "mobile"):
        bat_lines.extend(
            [
                'set "IS_CLIENT_DISTANT=0"',
                'if exist "%~dp0db_config.json" (',
                '    findstr /I "CLIENT_DISTANT" "%~dp0db_config.json" >nul && set "IS_CLIENT_DISTANT=1"',
                ")",
                'if "%IS_CLIENT_DISTANT%"=="1" (',
                "    echo [Mode Poste Client Distant] Connexion au PC Serveur via Tailscale.",
                ") else (",
                f'    if exist "%~dp0{mobile_exe}" (',
                '        tasklist /FI "IMAGENAME eq SAV_Serveur_Mobile.exe" 2>nul | find /I "SAV_Serveur_Mobile.exe" >nul',
                "        if not errorlevel 1 (",
                "            echo [1/3] Serveur Web Mobile / DB deja actif - 127.0.0.1:8000",
                "        ) else (",
                "            echo [1/3] Demarrage du Serveur Web Mobile / DB - 127.0.0.1:8000...",
                f'            start "SAV API Mobile" /min "%~dp0{mobile_exe}"',
                "        )",
                "        where tailscale >nul 2>nul",
                "        if not errorlevel 1 (",
                "            echo [2/3] Activation du tunnel HTTPS Tailscale...",
                "            tailscale serve --bg 8000 >nul 2>nul",
                '        ) else if exist "%ProgramFiles%\\Tailscale\\tailscale.exe" (',
                "            echo [2/3] Activation du tunnel HTTPS Tailscale...",
                '            "%ProgramFiles%\\Tailscale\\tailscale.exe" serve --bg 8000 >nul 2>nul',
                "        ) else (",
                "            echo [2/3] Tailscale non detecte - mode local http://127.0.0.1:8000",
                "        )",
                "    )",
                ")",
                "",
            ]
        )
    if target in ("all", "desktop"):
        bat_lines.extend(
            [
                "echo [3/3] Ouverture de l'application Desktop SAV...",
                'set "VELOPACK_DESKTOP=%LOCALAPPDATA%\\MeublesCinqEtoiles.SAV\\current\\SAV_Desktop.exe"',
                'if exist "%VELOPACK_DESKTOP%" (',
                '    start "" "%VELOPACK_DESKTOP%" --workdir "%~dp0."',
                ") else (",
                f'    start "" "%~dp0{desktop_exe}" --workdir "%~dp0."',
                ")",
            ]
        )

    launcher = DIST_DIR / "Lancer_SAV_Production.bat"
    launcher.write_text("\n".join(bat_lines) + "\n", encoding="utf-8", newline="\r\n")
    print(f"\n[OK] Lanceur de production généré : {launcher}")


def _find_iscc() -> Optional[Path]:
    """Localise le compilateur Inno Setup 6 (`ISCC.exe`) sur Windows."""
    from_path = shutil.which("ISCC.exe") or shutil.which("iscc")
    if from_path:
        return Path(from_path)
    candidates = [
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Inno Setup 6" / "ISCC.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Inno Setup 6" / "ISCC.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Inno Setup 6" / "ISCC.exe",
    ]
    for path in candidates:
        if path.exists():
            return path
    return None


def _download_tailscale(dry_run: bool) -> None:
    """Télécharge l'installeur officiel Windows Tailscale pour l'embarquer dans le Setup."""
    if TAILSCALE_SETUP_PATH.exists():
        print(f"[INFO] Installeur Tailscale déjà présent : {TAILSCALE_SETUP_PATH}")
        return
    print(f"\n[TAILSCALE] Téléchargement : {TAILSCALE_DOWNLOAD_URL} -> {TAILSCALE_SETUP_PATH}")
    if dry_run:
        return
    DEPLOY_DIR.mkdir(parents=True, exist_ok=True)
    urllib.request.urlretrieve(TAILSCALE_DOWNLOAD_URL, str(TAILSCALE_SETUP_PATH))
    print(f"[OK] Tailscale téléchargé ({TAILSCALE_SETUP_PATH.stat().st_size // (1024 * 1024)} Mo)")


def _build_installer(dry_run: bool) -> None:
    """Compile l'installeur Windows via Inno Setup (`deploy/setup_sav.iss`)."""
    if not INNO_SCRIPT.exists():
        raise SystemExit(f"[ERREUR] Script Inno Setup introuvable : {INNO_SCRIPT}")
    iscc = _find_iscc()
    if iscc is None:
        if dry_run:
            print(f"\n[INNO SETUP] ISCC.exe \"{INNO_SCRIPT}\" (ISCC.exe non détecté sur ce poste)")
            return
        raise SystemExit(
            "[ERREUR] Inno Setup 6 (`ISCC.exe`) introuvable.\n"
            "Installez-le avec : winget install JRSoftware.InnoSetup"
        )
    _run_cmd(
        [str(iscc), f"/DMyAppVersion={INSTALLER_VERSION}", str(INNO_SCRIPT)],
        label="Installeur Windows Inno Setup (SAV + Tailscale)",
        dry_run=dry_run,
    )


def _find_vpk() -> Optional[Path]:
    """Localise l'outil CLI Velopack (`vpk.exe`) sur Windows."""
    from_path = shutil.which("vpk.exe") or shutil.which("vpk")
    if from_path:
        return Path(from_path)
    cand = Path.home() / ".dotnet" / "tools" / "vpk.exe"
    return cand if cand.exists() else None


def _build_velopack_release(icon: Optional[Path], dry_run: bool) -> None:
    """Empaquette `dist/desktop/sav_main.dist` en release Velopack (Setup + delta .nupkg pour GitHub Releases)."""
    vpk = _find_vpk()
    if vpk is None:
        if dry_run:
            print("\n[VELOPACK] vpk.exe non détecté (installez-le via `dotnet tool install -g vpk`)")
            return
        raise SystemExit(
            "[ERREUR] Velopack CLI (`vpk.exe`) introuvable.\n"
            "Installez-le avec : dotnet tool install -g vpk"
        )
    pack_dir = DIST_DIR / "desktop" / "sav_main.dist"
    if not dry_run and not pack_dir.is_dir():
        raise SystemExit(f"[ERREUR] Dossier Desktop compilé introuvable : {pack_dir}")
    if not dry_run:
        (pack_dir / "sav_version.txt").write_text(INSTALLER_VERSION, encoding="utf-8")
    RELEASES_DIR.mkdir(parents=True, exist_ok=True)
    cmd = [
        str(vpk),
        "pack",
        "--packId",
        VELOPACK_APP_ID,
        "--packVersion",
        INSTALLER_VERSION,
        "--packDir",
        str(pack_dir),
        "--mainExe",
        "SAV_Desktop.exe",
        "--packTitle",
        f"{PRODUCT_NAME} — {COMPANY_NAME}",
        "--packAuthors",
        COMPANY_NAME,
        "--outputDir",
        str(RELEASES_DIR),
    ]
    if icon and icon.exists():
        cmd.extend(["--icon", str(icon)])
    _run_cmd(
        cmd,
        label=f"Packaging Velopack v{INSTALLER_VERSION} (Releases/)",
        dry_run=dry_run,
    )
    _build_mobile_archive(dry_run=dry_run)
    if not dry_run:
        print(f"\n[OK] Paquets Velopack prêts dans : {RELEASES_DIR}")
        print(
            "Pour publier sur GitHub Releases :\n"
            f'  vpk upload github --repoUrl "https://github.com/<user>/<repo>" --token <GITHUB_PAT> --outputDir "{RELEASES_DIR}"'
        )


def _build_mobile_archive(dry_run: bool) -> Optional[Path]:
    """Empaquette `dist/mobile/mobile_api.dist` + `mobile_web` en `Releases/SAV_Serveur_Mobile-win.zip`."""
    import zipfile

    mobile_dist = DIST_DIR / "mobile" / "mobile_api.dist"
    out_zip = RELEASES_DIR / "SAV_Serveur_Mobile-win.zip"
    if not mobile_dist.is_dir():
        print(f"[INFO] Dossier mobile absent ({mobile_dist}) : archive serveur mobile ignorée.")
        return None
    print(f"\n[MOBILE] Packaging archive serveur mobile v{INSTALLER_VERSION} -> {out_zip}")
    if dry_run:
        return out_zip
    RELEASES_DIR.mkdir(parents=True, exist_ok=True)
    (mobile_dist / "sav_mobile_version.txt").write_text(INSTALLER_VERSION, encoding="utf-8")
    src_web = ROOT_DIR / "mobile_web"
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for fp in sorted(mobile_dist.rglob("*")):
            if fp.is_file():
                rel = Path("mobile") / "mobile_api.dist" / fp.relative_to(mobile_dist)
                zf.write(fp, rel.as_posix())
        if src_web.is_dir():
            for fp in sorted(src_web.rglob("*")):
                if fp.is_file():
                    rel = Path("mobile_web") / fp.relative_to(src_web)
                    zf.write(fp, rel.as_posix())
    print(f"[OK] Archive serveur mobile prête : {out_zip} ({out_zip.stat().st_size // (1024 * 1024)} Mo)")
    return out_zip


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Compilation Nuitka du Module SAV (Desktop PySide6 + Serveur Mobile PWA + Installeur)."
    )
    parser.add_argument(
        "--target",
        choices=("all", "desktop", "mobile"),
        default="all",
        help="Cible à compiler (défaut: all).",
    )
    parser.add_argument(
        "--mode",
        choices=("standalone", "onefile"),
        default="standalone",
        help="Mode Nuitka : standalone (recommandé, démarrage rapide) ou onefile (défaut: standalone).",
    )
    parser.add_argument(
        "--compiler",
        choices=("auto", "mingw64", "msvc"),
        default="auto",
        help="Compilateur C à utiliser (défaut: auto).",
    )
    parser.add_argument(
        "--jobs",
        type=int,
        default=min(6, max(1, os.cpu_count() or 4)),
        help="Nombre de cœurs pour la compilation C parallèle (défaut: max 6 pour éviter la saturation RAM).",
    )
    parser.add_argument(
        "--icon",
        type=Path,
        default=DEFAULT_ICON if DEFAULT_ICON.exists() else None,
        help="Chemin optionnel vers une icône Windows (.ico) (défaut: assets/sav_icon.ico).",
    )
    parser.add_argument(
        "--clean",
        action="store_true",
        help="Supprime dist/ et build_nuitka/ avant de compiler.",
    )
    parser.add_argument(
        "--installer",
        action="store_true",
        help="Génère également l'installeur Windows (.exe) via Inno Setup avec configuration Polysoft & Tailscale.",
    )
    parser.add_argument(
        "--installer-only",
        action="store_true",
        help="Génère uniquement l'installeur Windows sans relancer la compilation Nuitka.",
    )
    parser.add_argument(
        "--velopack",
        action="store_true",
        help="Génère également les paquets de mise à jour auto Velopack dans Releases/ (pour GitHub Releases).",
    )
    parser.add_argument(
        "--velopack-only",
        action="store_true",
        help="Génère uniquement les paquets Velopack (sans recompiler Nuitka).",
    )
    parser.add_argument(
        "--download-tailscale",
        action="store_true",
        help="Télécharge l'installeur officiel Tailscale pour l'embarquer hors-ligne dans le Setup.",
    )
    parser.add_argument(
        "--show-scons",
        action="store_true",
        help="Affiche la progression Nuitka et les détails de compilation SCons/MSVC.",
    )
    parser.add_argument(
        "--progress-only",
        action="store_true",
        help="N'affiche que le pourcentage d'avancement de la compilation Nuitka (logs CI propres).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Affiche les commandes sans lancer la compilation.",
    )
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> None:
    args = parse_args(argv)
    skip_compile = args.installer_only or args.velopack_only
    if not args.dry_run and not skip_compile:
        _check_nuitka_installed()

    if args.clean and not skip_compile:
        for folder in (DIST_DIR, BUILD_DIR):
            if folder.exists():
                print(f"[CLEAN] Suppression de {folder}")
                shutil.rmtree(folder)

    compiler = None if args.compiler == "auto" else args.compiler

    if not skip_compile:
        if args.target in ("all", "desktop"):
            _run_cmd(
                build_desktop_cmd(
                    args.mode,
                    args.jobs,
                    compiler,
                    args.icon,
                    show_scons=args.show_scons,
                    progress_only=args.progress_only,
                ),
                label="Application Desktop (SAV_Desktop.exe)",
                dry_run=args.dry_run,
                progress_only=args.progress_only,
            )

        if args.target in ("all", "mobile"):
            _run_cmd(
                build_mobile_cmd(
                    args.mode,
                    args.jobs,
                    compiler,
                    args.icon,
                    show_scons=args.show_scons,
                    progress_only=args.progress_only,
                ),
                label="Serveur Mobile PWA (SAV_Serveur_Mobile.exe)",
                dry_run=args.dry_run,
                progress_only=args.progress_only,
            )
            if not args.dry_run and args.mode == "standalone":
                src_dist = DIST_DIR / "mobile" / "mobile_server_entry.dist"
                dst_dist = DIST_DIR / "mobile" / "mobile_api.dist"
                if src_dist.is_dir():
                    if dst_dist.exists():
                        shutil.rmtree(dst_dist)
                    src_dist.rename(dst_dist)

        if not args.dry_run:
            _prepare_dist_helpers(args.mode, args.target)

    if args.download_tailscale:
        _download_tailscale(dry_run=args.dry_run)

    if args.velopack or args.velopack_only:
        if args.mode != "standalone":
            print("[ATTENTION] Velopack nécessite le mode --mode standalone.")
        _build_velopack_release(args.icon, dry_run=args.dry_run)

    if args.installer or args.installer_only:
        if args.mode != "standalone":
            print("[ATTENTION] L'installeur Inno Setup est configuré pour le mode --mode standalone.")
        if not args.dry_run and args.installer_only:
            _prepare_dist_helpers(args.mode, "all")
        _build_installer(dry_run=args.dry_run)

    if not args.dry_run:
        print("\n[SUCCÈS] Build terminé dans :", DIST_DIR)


if __name__ == "__main__":
    main()
