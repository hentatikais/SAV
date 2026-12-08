; =============================================================================
; setup_sav.iss — Installeur Windows Inno Setup 6 (Module SAV + Tailscale)
; Société : MEUBLES CINQ ETOILES
; Architecture : 1 PC Serveur (Desktop PySide6 + API Mobile PWA) + Tailscale
; =============================================================================

#define MyAppName "Module SAV — Meubles Cinq Étoiles"
#define MyAppShortName "Module SAV"
#ifndef MyAppVersion
#define MyAppVersion "0.1.0-alpha.1"
#endif
#define MyAppPublisher "MEUBLES CINQ ETOILES"
#define MyDesktopExe "desktop\sav_main.dist\SAV_Desktop.exe"
#define MyMobileExe "mobile\mobile_api.dist\SAV_Serveur_Mobile.exe"
#define TailscaleSetupPath "..\deploy\tailscale-setup-latest.exe"
#define VelopackSetupPath "..\Releases\MeublesCinqEtoiles.SAV-win-Setup.exe"

[Setup]
AppId={{8F6C3B42-2E7B-4F31-9C4D-5A8D1E2F9012}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={autopf}\MeublesCinqEtoiles\SAV
DefaultGroupName={#MyAppName}
AllowNoIcons=yes
OutputDir=..\dist
OutputBaseFilename=Setup_SAV_MeublesCinqEtoiles_{#MyAppVersion}
SetupIconFile=..\assets\sav_icon.ico
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
DisableProgramGroupPage=yes
CloseApplications=yes

[Languages]
Name: "french"; MessagesFile: "compiler:Languages\French.isl"

[Types]
Name: "server"; Description: "Poste Serveur Principal (Desktop + Serveur Mobile / DB Hrana / STT)"
Name: "client"; Description: "Poste Client Distant (Desktop seul + connexion Tailscale)"
Name: "custom"; Description: "Installation personnalisée"; Flags: iscustom

[Components]
Name: "desktop"; Description: "Application Bureau SAV (SAV_Desktop.exe)"; Types: server client custom; Flags: fixed
Name: "server"; Description: "Serveur Web Mobile, Base Distante Hrana v2 & Dictée STT (PC Serveur uniquement)"; Types: server

[Tasks]
Name: "desktopicon"; Description: "Créer un raccourci sur le Bureau"; GroupDescription: "Raccourcis :"
Name: "autostartmobile"; Description: "Installer et démarrer le Serveur Web Mobile / DB (127.0.0.1:8000) en Service Windows automatique"; GroupDescription: "Serveur Web Techniciens :"; Components: server
Name: "autostartalerts"; Description: "Afficher les alertes SAV Windows en arrière-plan au démarrage (même app fermée — postes réseau)"; GroupDescription: "Notifications & Alertes :"; Components: desktop

[Dirs]
; Sécurité : data\ (sav.db, hash, DPAPI) réservé à l'utilisateur serveur & admins (pas de users-modify global)
Name: "{app}\data"
Name: "{app}\data\backups"
Name: "{app}\data\logs"
Name: "{app}\media"; Permissions: users-modify
Name: "{app}\media\pdfs"; Permissions: users-modify
Name: "{app}\media\photos"; Permissions: users-modify
Name: "{app}\media\signatures"; Permissions: users-modify
Name: "{app}\media\audio"; Permissions: users-modify
Name: "{app}\exports"; Permissions: users-modify

[Files]
; Icône officielle (utilisée pour les raccourcis même si Desktop est installé via Velopack)
Source: "..\assets\sav_icon.ico"; DestDir: "{app}\assets"; Flags: ignoreversion
; Application Desktop : embarque l'installeur Velopack si compilé (active les mises à jour auto GitHub),
; sinon copie directement le dossier Nuitka standalone.
#if FileExists(VelopackSetupPath)
Source: "{#VelopackSetupPath}"; DestDir: "{tmp}"; DestName: "MeublesCinqEtoiles.SAV-win-Setup.exe"; Flags: deleteafterinstall; Components: desktop
#else
Source: "..\dist\desktop\sav_main.dist\*"; DestDir: "{app}\desktop\sav_main.dist"; Flags: ignoreversion recursesubdirs createallsubdirs; Components: desktop
#endif
; Serveur Mobile API + Hrana v2 + STT compilé Nuitka (PC Serveur uniquement)
Source: "..\dist\mobile\mobile_api.dist\*"; DestDir: "{app}\mobile\mobile_api.dist"; Flags: ignoreversion recursesubdirs createallsubdirs; Components: server
; Fichiers PWA mobiles (PC Serveur uniquement)
Source: "..\mobile_web\*"; DestDir: "{app}\mobile_web"; Flags: ignoreversion recursesubdirs createallsubdirs; Components: server
; Configuration exemple, lanceur et scripts de déploiement
Source: "..\erp_config.example.json"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\dist\Lancer_SAV_Production.bat"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\deploy\configurer_serveur_sav.ps1"; DestDir: "{app}\deploy"; Flags: ignoreversion
Source: "..\deploy\tailscale_acl.json"; DestDir: "{app}\deploy"; Flags: ignoreversion
Source: "..\deploy\tailscale_setup.md"; DestDir: "{app}\deploy"; Flags: ignoreversion
; Installeur Tailscale embarqué (si téléchargé via build_nuitka.py --download-tailscale)
#if FileExists(TailscaleSetupPath)
Source: "{#TailscaleSetupPath}"; DestDir: "{tmp}"; DestName: "tailscale-setup-latest.exe"; Flags: deleteafterinstall
#endif

[Icons]
Name: "{autodesktop}\{#MyAppShortName}"; Filename: "{app}\Lancer_SAV_Production.bat"; WorkingDir: "{app}"; IconFilename: "{app}\assets\sav_icon.ico"; Tasks: desktopicon
Name: "{group}\{#MyAppShortName} (Desktop + Serveur)"; Filename: "{app}\Lancer_SAV_Production.bat"; WorkingDir: "{app}"; IconFilename: "{app}\assets\sav_icon.ico"
#if FileExists(VelopackSetupPath)
Name: "{group}\SAV Desktop uniquement"; Filename: "{localappdata}\MeublesCinqEtoiles.SAV\current\SAV_Desktop.exe"; Parameters: "--workdir ""{app}"""; WorkingDir: "{app}"; IconFilename: "{app}\assets\sav_icon.ico"
#else
Name: "{group}\SAV Desktop uniquement"; Filename: "{app}\{#MyDesktopExe}"; Parameters: "--workdir ""{app}"""; WorkingDir: "{app}"; IconFilename: "{app}\assets\sav_icon.ico"
#endif
Name: "{group}\Désinstaller {#MyAppShortName}"; Filename: "{uninstallexe}"

[Run]
; 1. Installer Tailscale silencieusement (en mode administrateur) si embarqué et demandé
#if FileExists(TailscaleSetupPath)
Filename: "{tmp}\tailscale-setup-latest.exe"; Parameters: "/quiet"; StatusMsg: "Installation de Tailscale en cours..."; Flags: waituntilterminated; Check: ShouldInstallBundledTailscale
#endif
; 1b. Installer SAV Desktop via Velopack (dans %LOCALAPPDATA% de l'utilisateur -> mises à jour auto GitHub activées !)
#if FileExists(VelopackSetupPath)
Filename: "{tmp}\MeublesCinqEtoiles.SAV-win-Setup.exe"; Parameters: "--silent"; StatusMsg: "Installation de SAV Desktop avec mises à jour automatiques Velopack..."; Flags: waituntilterminated runasoriginaluser; Components: desktop
#endif
; 1c. Installer et démarrer le Serveur Mobile / DB en Service Windows natif (auto au boot, même sans session)
Filename: "{app}\{#MyMobileExe}"; Parameters: "--install-service --workdir ""{app}"""; StatusMsg: "Installation du Service Windows SAV_Serveur_Mobile_MCE..."; Flags: waituntilterminated runhidden; Components: server; Tasks: autostartmobile
; 2. Configuration post-installation (DPAPI CurrentUser -> runasoriginaluser obligatoire !)
Filename: "powershell.exe"; Parameters: "{code:GetConfigScriptParams}"; WorkingDir: "{app}"; StatusMsg: "Configuration de Polysoft (DPAPI), du serveur mobile, des alertes et de Tailscale..."; Flags: waituntilterminated runasoriginaluser
; 3. Proposer le lancement immédiat du Module SAV
Filename: "{app}\Lancer_SAV_Production.bat"; Description: "Lancer {#MyAppShortName} maintenant"; Flags: nowait postinstall skipifsilent runasoriginaluser

[UninstallRun]
Filename: "{app}\{#MyMobileExe}"; Parameters: "--uninstall-service"; Flags: waituntilterminated runhidden; RunOnceId: "RemoveSavMobileService"

[Code]
var
  ErpPage: TInputQueryWizardPage;
  TailscalePage: TInputQueryWizardPage;
  ChkTailscale: TNewCheckBox;

procedure InitializeWizard;
begin
  { Page 1 : Configuration Polysoft SQL Server }
  ErpPage := CreateInputQueryPage(
    wpSelectTasks,
    'Configuration ERP Polysoft (Lecture Seule)',
    'Paramètres de connexion SQL Server vers votre base Polysoft.',
    'Le mot de passe SQL sera chiffré localement avec Windows DPAPI (jamais stocké en clair).'
  );
  ErpPage.Add('Serveur / Instance SQL :', False);
  ErpPage.Add('Base de données Polysoft :', False);
  ErpPage.Add('Utilisateur SQL :', False);
  ErpPage.Add('Mot de passe SQL :', True);
  ErpPage.Add('Pilote ODBC :', False);

  ErpPage.Values[0] := '26.247.56.138\POL,1433';
  ErpPage.Values[1] := 'PsMCe';
  ErpPage.Values[2] := 'sa';
  ErpPage.Values[3] := '';
  ErpPage.Values[4] := 'ODBC Driver 17 for SQL Server';

  { Page 2 : Configuration Tailscale (Accès Techniciens Web) }
  TailscalePage := CreateInputQueryPage(
    ErpPage.ID,
    'Accès Techniciens Web (Tailscale HTTPS)',
    'Expose l''API SAV locale (127.0.0.1:8000) en HTTPS chiffré sans ouvrir de port box.',
    'Laissez la clé d''authentification vide pour une connexion interactive via le navigateur.'
  );
  TailscalePage.Add('Clé Auth Tailscale (optionnelle, tskey-auth-...) :', False);
  TailscalePage.Values[0] := '';

  ChkTailscale := TNewCheckBox.Create(TailscalePage);
  ChkTailscale.Parent := TailscalePage.Surface;
  ChkTailscale.Left := 0;
  ChkTailscale.Top := TailscalePage.Edits[0].Top + TailscalePage.Edits[0].Height + 16;
  ChkTailscale.Width := TailscalePage.SurfaceWidth;
  ChkTailscale.Caption := 'Installer et configurer Tailscale automatiquement (tailscale serve --bg 8000)';
  ChkTailscale.Checked := True;
end;

function ShouldInstallBundledTailscale: Boolean;
begin
  Result := ChkTailscale.Checked and (not FileExists(ExpandConstant('{pf}\Tailscale\tailscale.exe')));
end;

function EscapePsArg(const S: String): String;
begin
  Result := S;
  StringChangeEx(Result, '"', '`"', True);
end;

function GetSecretTempFile: String;
begin
  Result := ExpandConstant('{app}\media\._erp_secret.tmp');
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  SecretFile: String;
  ResultCode: Integer;
begin
  if CurStep = ssInstall then
  begin
    { Arrêter le Service Windows SAV s'il tourne déjà pour éviter tout verrou de fichier }
    Exec('sc.exe', 'stop SAV_Serveur_Mobile_MCE', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
    if ErpPage.Values[3] <> '' then
    begin
      SecretFile := GetSecretTempFile();
      ForceDirectories(ExtractFileDir(SecretFile));
      SaveStringToFile(SecretFile, ErpPage.Values[3], False);
    end;
  end;
end;

procedure DeinitializeSetup;
var
  SecretFile: String;
begin
  SecretFile := GetSecretTempFile();
  if FileExists(SecretFile) then
    DeleteFile(SecretFile);
end;

function GetConfigScriptParams(Param: String): String;
var
  ScriptPath: String;
  SecretFile: String;
  Args: String;
begin
  ScriptPath := ExpandConstant('{app}\deploy\configurer_serveur_sav.ps1');
  SecretFile := GetSecretTempFile();
  Args := '-ExecutionPolicy Bypass -NoProfile -File "' + ScriptPath + '"'
    + ' -InstallDir "' + ExpandConstant('{app}') + '"'
    + ' -ErpServer "' + EscapePsArg(ErpPage.Values[0]) + '"'
    + ' -ErpDatabase "' + EscapePsArg(ErpPage.Values[1]) + '"'
    + ' -ErpUid "' + EscapePsArg(ErpPage.Values[2]) + '"'
    + ' -ErpDriver "' + EscapePsArg(ErpPage.Values[4]) + '"';

  if FileExists(SecretFile) then
    Args := Args + ' -SecretInputFile "' + SecretFile + '"';

  if ChkTailscale.Checked then
  begin
    Args := Args + ' -ConfigureTailscale';
    if Trim(TailscalePage.Values[0]) <> '' then
      Args := Args + ' -TailscaleAuthKey "' + EscapePsArg(Trim(TailscalePage.Values[0])) + '"';
  end;

  if WizardIsTaskSelected('autostartmobile') then
    Args := Args + ' -AutoStartMobile';

  if WizardIsTaskSelected('autostartalerts') then
    Args := Args + ' -AutoStartAlerts';

  Result := Args;
end;
