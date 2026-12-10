; Per-user Windows installer for LanShelf.
; Compile with Inno Setup 6.3 or newer.

#define MyAppName "LanShelf"
#define MyAppVersion "2.1.0"
#define MyAppPublisher "NazaTekh LTD"
#define MyAppExeName "LanShelf.exe"

[Setup]
AppId={{87BDBF2C-A5A0-44CA-8712-BBA192830DBE}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={localappdata}\Programs\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=LanShelf-{#MyAppVersion}-setup
SetupIconFile=..\assets\lanshelf.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
RestartApplications=no
AppMutex=Local\LanShelfDesktop
VersionInfoVersion={#MyAppVersion}.0
VersionInfoCompany={#MyAppPublisher}
VersionInfoDescription=LanShelf installer
VersionInfoProductName={#MyAppName}
VersionInfoProductVersion={#MyAppVersion}

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "..\dist\LanShelf\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\dist\context-menu\LanShelfShell.dll"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\dist\context-menu\Assets\LanShelf.ico"; DestDir: "{app}\Assets"; Flags: ignoreversion
; The sparse package resolves its logo paths against this external install
; folder. Without the PNGs the taskbar shows a blank icon for the
; package-hosted process.
Source: "..\dist\context-menu\Assets\*.png"; DestDir: "{app}\Assets"; Flags: ignoreversion
Source: "..\dist\context-menu\LanShelf.ContextMenu.msix"; DestDir: "{app}\ContextMenu"; Flags: ignoreversion
Source: "..\dist\context-menu\register-context-menu.ps1"; DestDir: "{app}\ContextMenu"; Flags: ignoreversion
Source: "..\dist\context-menu\unregister-context-menu.ps1"; DestDir: "{app}\ContextMenu"; Flags: ignoreversion
Source: "..\dist\context-menu\trust-certificate.ps1"; DestDir: "{app}\ContextMenu"; Flags: ignoreversion skipifsourcedoesntexist
Source: "..\dist\context-menu\NazaTekh-Local.cer"; DestDir: "{app}\ContextMenu"; Flags: ignoreversion skipifsourcedoesntexist

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
; The MSIX package is registered from [Code] after the optional certificate
; trust step, so trust is in place before Add-AppxPackage runs. If Windows 11
; package registration fails, the legacy HKCU verbs below still provide the
; "Show more options" entry.
Filename: "{app}\{#MyAppExeName}"; Parameters: "--install-menu"; Flags: runhidden waituntilterminated
Filename: "{app}\{#MyAppExeName}"; Description: "Launch LanShelf"; Flags: nowait postinstall skipifsilent

[UninstallRun]
; Remove the package before Inno deletes its external files.
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\ContextMenu\unregister-context-menu.ps1"""; Flags: runhidden waituntilterminated; RunOnceId: "LanShelfUnregisterPackage"
Filename: "{app}\{#MyAppExeName}"; Parameters: "--remove-menu"; Flags: runhidden waituntilterminated; RunOnceId: "LanShelfRemoveLegacyMenu"

[Registry]
Root: HKCU; Subkey: "Software\NazaTekh\LanShelf"; ValueType: string; ValueName: "InstallDir"; ValueData: "{app}"; Flags: uninsdeletevalue

[Code]
function TrustLanShelfCertificate(): Boolean;
var
  ResultCode: Integer;
  Params: String;
  CerPath: String;
  ScriptPath: String;
begin
  Result := False;

  CerPath := ExpandConstant('{app}\ContextMenu\NazaTekh-Local.cer');
  ScriptPath := ExpandConstant('{app}\ContextMenu\trust-certificate.ps1');

  if (not FileExists(CerPath)) or (not FileExists(ScriptPath)) then
  begin
    Log('Certificate trust helper or CER file not found; skipping.');
    Exit;
  end;

  Params := '-NoProfile -ExecutionPolicy Bypass -File "' + ScriptPath +
            '" -CerPath "' + CerPath + '"';

  try
    if ShellExec('runas', 'powershell.exe', Params,
                 ExpandConstant('{app}\ContextMenu'), SW_HIDE,
                 ewWaitUntilTerminated, ResultCode) then
    begin
      Result := (ResultCode = 0);
      Log('Certificate trust helper exit code: ' + IntToStr(ResultCode));
    end
    else
    begin
      Log('Certificate trust helper could not be started.');
    end;
  except
    Log('Certificate trust was cancelled or failed.');
    Result := False;
  end;
end;

procedure RegisterLanShelfPackage();
var
  ResultCode: Integer;
  Params: String;
  ScriptPath: String;
  MsixPath: String;
  InstallDir: String;
begin
  ScriptPath := ExpandConstant('{app}\ContextMenu\register-context-menu.ps1');
  MsixPath := ExpandConstant('{app}\ContextMenu\LanShelf.ContextMenu.msix');
  InstallDir := ExpandConstant('{app}');

  if (not FileExists(ScriptPath)) or (not FileExists(MsixPath)) then
  begin
    Log('Context-menu package files not found; skipping registration.');
    Exit;
  end;

  Params := '-NoProfile -ExecutionPolicy Bypass -File "' + ScriptPath +
            '" -Msix "' + MsixPath +
            '" -ExternalLocation "' + InstallDir + '"';

  try
    if Exec('powershell.exe', Params, InstallDir, SW_HIDE,
            ewWaitUntilTerminated, ResultCode) then
    begin
      Log('Context-menu package registration exit code: ' + IntToStr(ResultCode));
    end
    else
      Log('Context-menu package registration could not be started.');
  except
    Log('Context-menu package registration failed with an exception.');
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Answer: Integer;
  CerPath: String;
begin
  if CurStep <> ssPostInstall then
    Exit;

  CerPath := ExpandConstant('{app}\ContextMenu\NazaTekh-Local.cer');

  if FileExists(CerPath) then
  begin
    { Silent installs cannot ask; leave the certificate untouched. }
    if WizardSilent then
      Log('Silent install: skipping certificate trust prompt.')
    else
    begin
      Answer := MsgBox(
        'Trust the LanShelf certificate on this PC?' + #13#10 + #13#10 +
        'This requires administrator approval and lets Windows 11 show ' +
        '"Share with LanShelf" in the main context menu.' + #13#10 + #13#10 +
        'If you click No, LanShelf will still install, but the main menu ' +
        'entry may not appear.',
        mbConfirmation, MB_YESNO);

      if Answer = IDYES then
      begin
        if not TrustLanShelfCertificate() then
        begin
          MsgBox(
            'The certificate was not trusted. LanShelf will still install, ' +
            'but the Windows 11 main menu entry may not appear.',
            mbInformation, MB_OK);
        end;
      end
      else
        Log('User declined certificate trust.');
    end;
  end;

  { Register only after the trust step above. [Run] used to run before
    ssPostInstall, so Add-AppxPackage saw an untrusted certificate. }
  RegisterLanShelfPackage();
end;