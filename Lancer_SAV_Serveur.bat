@echo off
chcp 65001 >nul
cd /d "%~dp0"

set PYTHON_EXE=C:\Users\henta\AppData\Local\Programs\Python\Python312\python.exe
if not exist "%PYTHON_EXE%" set PYTHON_EXE=python

echo [1/3] Demarrage du serveur Web Techniciens (127.0.0.1:8000)...
start "SAV Mobile API" /MIN "%PYTHON_EXE%" -m uvicorn mobile_api:app --host 127.0.0.1 --port 8000

where tailscale >nul 2>&1
if %ERRORLEVEL% EQU 0 (
    echo [2/3] Activation HTTPS Tailscale ^(tailscale serve --bg 8000^)...
    tailscale serve --bg 8000
) else (
    echo [2/3] Tailscale non detecte — PWA accessible en local sur http://127.0.0.1:8000
)

echo [3/3] Lancement de l'application Desktop SAV...
"%PYTHON_EXE%" sav_main.py
