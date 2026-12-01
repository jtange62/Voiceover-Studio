; Inno Setup script for the Windows installer. Built by build.bat when Inno Setup 6 is installed:
;   dist\VoiceoverStudio-Setup-<version>.exe
; Installs for the current user only, so it never asks for administrator rights.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#define AppName "Voiceover Studio"
#define AppExe "Voiceover Studio.exe"

[Setup]
; Identifies the app across versions so a new installer upgrades in place. Never change it.
AppId={{6C1B0C55-7C1E-4B62-9B5B-6B1B8D7E4F21}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=Voiceover Studio
AppPublisherURL=https://github.com/jtange62/Voiceover-Studio
AppSupportURL=https://github.com/jtange62/Voiceover-Studio/issues
DefaultDirName={localappdata}\Programs\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
DisableDirPage=auto
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=dist
OutputBaseFilename=VoiceoverStudio-Setup-{#AppVersion}
SetupIconFile=assets\icon.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
; Ask a running copy to close before replacing its files.
CloseApplications=yes
RestartApplications=no

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Shortcuts:"; Flags: unchecked

[Files]
Source: "dist\{#AppName}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[InstallDelete]
; Files from an older version that the new one no longer ships must not linger.
Type: filesandordirs; Name: "{app}\_internal"

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "Open {#AppName}"; Flags: nowait postinstall skipifsilent

[Code]
// The offline engine is several GB the app downloaded itself, outside the install folder.
// Voices and projects in Documents are the user's work and are never touched.
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Engine: String;
begin
  if CurUninstallStep <> usPostUninstall then
    exit;
  Engine := ExpandConstant('{localappdata}\{#AppName}\local-engine');
  // A silent uninstall cannot ask, so it removes the engine unless told to keep it.
  if not DirExists(Engine) or (Pos('/KEEPENGINE', Uppercase(GetCmdTail)) > 0) then
    exit;
  if UninstallSilent or (MsgBox('Also remove the offline engine (several GB)?' + #13#10#13#10 +
      'Your voices and projects in Documents\{#AppName} are kept either way.',
      mbConfirmation, MB_YESNO) = IDYES) then
  begin
    DelTree(Engine, True, True, True);
    RemoveDir(ExpandConstant('{localappdata}\{#AppName}'));
  end;
end;
