<#
.SYNOPSIS
    Configuration post-installation du serveur SAV (MEUBLES CINQ ETOILES) :
      1. Génération de erp_config.json avec mot de passe SQL chiffré DPAPI (CurrentUser)
      2. Création de la tâche planifiée de démarrage automatique du serveur mobile (127.0.0.1:8000)
      3. Activation de Tailscale + tunnel HTTPS (tailscale serve --bg 8000)
#>
param(
    [string]$InstallDir = $PSScriptRoot,
    [string]$ErpServer = "26.247.56.138\POL,1433",
    [string]$ErpDatabase = "PsMCe",
    [string]$ErpUid = "sa",
    [SecureString]$ErpSecret,
    [string]$SecretInputFile = "",
    [string]$ErpDriver = "ODBC Driver 17 for SQL Server",
    [switch]$ConfigureTailscale,
    [string]$TailscaleAuthKey = "",
    [switch]$AutoStartMobile,
    [switch]$AutoStartAlerts
)

$ErrorActionPreference = "Stop"

# Remonter à la racine d'installation si exécuté depuis deploy\
if ((Split-Path -Leaf $InstallDir) -eq "deploy") {
    $InstallDir = Split-Path -Parent $InstallDir
}

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  Configuration Serveur SAV — MEUBLES CINQ ETOILES" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "Dossier d'installation : $InstallDir"

# 1. Créer les répertoires de données et durcir les droits NTFS sur data\ (sav.db / secrets DPAPI)
$DataDir = Join-Path $InstallDir "data"
$BackupDir = Join-Path $DataDir "backups"
New-Item -ItemType Directory -Force -Path $DataDir, $BackupDir | Out-Null

try {
    $currentPrincipal = "$env:USERDOMAIN\$env:USERNAME"
    & icacls $DataDir /inheritance:r | Out-Null
    & icacls $DataDir /grant:r "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F" "${currentPrincipal}:(OI)(CI)M" | Out-Null
    Write-Host "[OK] Droits d'accès stricts appliqués sur $DataDir ($currentPrincipal uniquement)." -ForegroundColor Green
} catch {
    Write-Warning "Impossible de restreindre les ACL sur $DataDir : $_"
}

# 1b. Générer et persister la clé JWT chiffrée DPAPI si absente (évite déconnexion au redémarrage)
$JwtSecretFile = Join-Path $DataDir "jwt_secret.dpapi"
if (-not (Test-Path $JwtSecretFile)) {
    Add-Type -AssemblyName System.Security
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    $rndBytes = New-Object byte[] 32
    $rng.GetBytes($rndBytes)
    $hexSecret = ([System.BitConverter]::ToString($rndBytes) -replace "-", "").ToLowerInvariant()
    $plainJwtBytes = [System.Text.Encoding]::UTF8.GetBytes($hexSecret)
    $encJwtBytes = [System.Security.Cryptography.ProtectedData]::Protect(
        $plainJwtBytes,
        $null,
        [System.Security.Cryptography.DataProtectionScope]::CurrentUser
    )
    [System.Convert]::ToBase64String($encJwtBytes) | Set-Content -Path $JwtSecretFile -Encoding ASCII
    Write-Host "[OK] Clé JWT persistante générée et chiffrée DPAPI : $JwtSecretFile" -ForegroundColor Green
}

# 2. Générer erp_config.json avec chiffrement DPAPI (préserve la config existante lors d'une mise à jour si aucun nouveau mot de passe n'est saisi)
$ExampleCfg = Join-Path $InstallDir "erp_config.example.json"
$TargetCfg = Join-Path $InstallDir "erp_config.json"

$HasNewSecret = ($null -ne $ErpSecret) -or (-not [string]::IsNullOrWhiteSpace($SecretInputFile) -and (Test-Path $SecretInputFile))
if ((Test-Path $TargetCfg) -and (-not $HasNewSecret)) {
    Write-Host "[OK] Configuration Polysoft existante conservée : $TargetCfg" -ForegroundColor Green
} elseif (Test-Path $ExampleCfg) {
    $cfg = Get-Content -Path $ExampleCfg -Raw -Encoding UTF8 | ConvertFrom-Json
    $cfg.connection.server = $ErpServer
    $cfg.connection.database = $ErpDatabase
    $cfg.connection.uid = $ErpUid
    $cfg.connection.driver = $ErpDriver
    $cfg.connection.trusted_connection = $false

    $plainSecret = $null
    try {
        if ($ErpSecret) {
            $bstr = [System.Runtime.InteropServices.Marshal]::SecureStringToBSTR($ErpSecret)
            try {
                $plainSecret = [System.Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
            } finally {
                [System.Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
            }
        } elseif (-not [string]::IsNullOrWhiteSpace($SecretInputFile) -and (Test-Path $SecretInputFile)) {
            $plainSecret = Get-Content -Path $SecretInputFile -Raw -Encoding UTF8
        }

        if (-not [string]::IsNullOrEmpty($plainSecret)) {
            Add-Type -AssemblyName System.Security
            $plainBytes = [System.Text.Encoding]::UTF8.GetBytes($plainSecret)
            $encBytes = [System.Security.Cryptography.ProtectedData]::Protect(
                $plainBytes,
                $null,
                [System.Security.Cryptography.DataProtectionScope]::CurrentUser
            )
            [System.Array]::Clear($plainBytes, 0, $plainBytes.Length)
            $encB64 = [System.Convert]::ToBase64String($encBytes)
            if ($cfg.connection.PSObject.Properties.Match("password_dpapi").Count -gt 0) {
                $cfg.connection.password_dpapi = $encB64
            } else {
                $cfg.connection | Add-Member -NotePropertyName "password_dpapi" -NotePropertyValue $encB64
            }
            Write-Host "[OK] Mot de passe SQL chiffré avec Windows DPAPI (CurrentUser)." -ForegroundColor Green
        }
    } finally {
        $plainSecret = $null
        if (-not [string]::IsNullOrWhiteSpace($SecretInputFile) -and (Test-Path $SecretInputFile)) {
            Remove-Item -Path $SecretInputFile -Force -ErrorAction SilentlyContinue
        }
    }

    $cfg | ConvertTo-Json -Depth 10 | Set-Content -Path $TargetCfg -Encoding UTF8
    Write-Host "[OK] Configuration Polysoft enregistrée : $TargetCfg" -ForegroundColor Green
} else {
    Write-Warning "erp_config.example.json introuvable dans $InstallDir"
}

# 3. Démarrage automatique du serveur mobile (127.0.0.1:8000) : privilégie le Service Windows natif
if ($AutoStartMobile) {
    $Svc = Get-Service -Name "SAV_Serveur_Mobile_MCE" -ErrorAction SilentlyContinue
    if ($Svc) {
        # Supprimer l'ancienne tâche planifiée redondante si présente
        Unregister-ScheduledTask -TaskName "SAV_Serveur_Mobile_MCE" -Confirm:$false -ErrorAction SilentlyContinue
        if ($Svc.Status -ne "Running") {
            Start-Service -Name "SAV_Serveur_Mobile_MCE" -ErrorAction SilentlyContinue
        }
        Write-Host "[OK] Service Windows 'SAV_Serveur_Mobile_MCE' actif (démarrage automatique au boot)." -ForegroundColor Green
    } else {
        $MobileExe = Join-Path $InstallDir "mobile\mobile_api.dist\SAV_Serveur_Mobile.exe"
        if (-not (Test-Path $MobileExe)) {
            $MobileExe = Join-Path $InstallDir "mobile\SAV_Serveur_Mobile.exe"
        }
        if (Test-Path $MobileExe) {
            try {
                $TaskName = "SAV_Serveur_Mobile_MCE"
                $Action = New-ScheduledTaskAction -Execute $MobileExe -WorkingDirectory $InstallDir
                $Trigger = New-ScheduledTaskTrigger -AtLogOn
                $Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit 0
                Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Settings $Settings -Force | Out-Null
                Start-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
                Write-Host "[OK] Tâche automatique '$TaskName' créée et démarrée (127.0.0.1:8000)." -ForegroundColor Green
            } catch {
                Write-Warning "Impossible de créer la tâche planifiée automatique : $_"
            }
        }
    }
}

# 3b. Agent silencieux d'alertes Windows au démarrage de session (postes réseau / app fermée)
if ($AutoStartAlerts) {
    $VelopackExe = Join-Path $env:LOCALAPPDATA "MeublesCinqEtoiles.SAV\current\SAV_Desktop.exe"
    $DesktopExe = if (Test-Path $VelopackExe) {
        $VelopackExe
    } else {
        Join-Path $InstallDir "desktop\sav_main.dist\SAV_Desktop.exe"
    }
    if (Test-Path $DesktopExe) {
        try {
            $RunKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"
            $CmdVal = "`"$DesktopExe`" --agent-alertes --workdir `"$InstallDir`""
            Set-ItemProperty -Path $RunKey -Name "MeublesCinqEtoiles_SAV_AlertAgent" -Value $CmdVal
            Start-Process -FilePath $DesktopExe -ArgumentList @("--agent-alertes", "--workdir", $InstallDir) -WorkingDirectory $InstallDir -WindowStyle Hidden
            Write-Host "[OK] Agent d'alertes Windows en arrière-plan activé et démarré ($DesktopExe)." -ForegroundColor Green
        } catch {
            Write-Warning "Impossible d'activer l'agent d'alertes Windows : $_"
        }
    } else {
        Write-Warning "Exécutable SAV_Desktop.exe introuvable pour l'agent d'alertes."
    }
}

# 4. Configuration Tailscale (tunnel HTTPS vers 127.0.0.1:8000)
if ($ConfigureTailscale) {
    $TailscaleExe = Get-Command "tailscale.exe" -ErrorAction SilentlyContinue
    if (-not $TailscaleExe -and (Test-Path "C:\Program Files\Tailscale\tailscale.exe")) {
        $TailscaleExe = Get-Item "C:\Program Files\Tailscale\tailscale.exe"
    }

    if (-not $TailscaleExe) {
        Write-Host "[INFO] Tailscale non détecté. Tentative d'installation via winget..." -ForegroundColor Yellow
        $Winget = Get-Command "winget.exe" -ErrorAction SilentlyContinue
        if ($Winget) {
            & winget install --id Tailscale.Tailscale --silent --accept-package-agreements --accept-source-agreements
            if (Test-Path "C:\Program Files\Tailscale\tailscale.exe") {
                $TailscaleExe = Get-Item "C:\Program Files\Tailscale\tailscale.exe"
            }
        }
    }

    if ($TailscaleExe) {
        $tsPath = if ($TailscaleExe.Source) { $TailscaleExe.Source } else { $TailscaleExe.FullName }
        Write-Host "[INFO] Activation de Tailscale..." -ForegroundColor Cyan
        if (-not [string]::IsNullOrWhiteSpace($TailscaleAuthKey)) {
            & $tsPath up --auth-key="$TailscaleAuthKey" --unattended
        } else {
            & $tsPath up
        }
        Write-Host "[INFO] Exposition HTTPS de l'API SAV (127.0.0.1:8000) sur Tailscale..." -ForegroundColor Cyan
        & $tsPath serve --bg 8000

        $statusOut = & $tsPath serve status 2>&1 | Out-String
        $statusOut | Set-Content -Path (Join-Path $DataDir "tailscale_status.txt") -Encoding UTF8
        Write-Host "[OK] Tailscale configuré :" -ForegroundColor Green
        Write-Host $statusOut
    } else {
        Write-Warning "Tailscale n'est pas installé. Installez-le depuis https://tailscale.com/download puis lancez : tailscale serve --bg 8000"
    }
}

Write-Host "`nConfiguration terminée." -ForegroundColor Green
