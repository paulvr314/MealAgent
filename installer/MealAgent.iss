; Built by build.py. Installs for the current user, so no admin rights needed.
; The user's data is in %LOCALAPPDATA%\MealAgent and is never touched here,
; so it survives updates and uninstalling.

[Setup]
AppId={{6B1E0E57-3C0B-4B53-9E1B-5C1F0D6B7A24}
AppName=MealAgent
AppVersion={#Version}
PrivilegesRequired=lowest
DefaultDirName={localappdata}\Programs\MealAgent
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableReadyPage=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
SetupIconFile=icon.ico
UninstallDisplayIcon={app}\MealAgent.exe
OutputDir=..\dist
OutputBaseFilename=MealAgent-Setup
WizardStyle=modern
CloseApplications=no

[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\dist\MealAgent\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{autodesktop}\MealAgent"; Filename: "{app}\MealAgent.exe"
Name: "{autoprograms}\MealAgent"; Filename: "{app}\MealAgent.exe"

[Run]
Filename: "{app}\MealAgent.exe"; Description: "Open MealAgent"; Flags: nowait postinstall skipifsilent

[Code]
// MealAgent has no window, so Windows can't ask it to close.
procedure StopApp;
var
  Code: Integer;
begin
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM MealAgent.exe', '', SW_HIDE, ewWaitUntilTerminated, Code);
  Sleep(500);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  StopApp;
  Result := '';
end;

function InitializeUninstall: Boolean;
begin
  StopApp;
  Result := True;
end;
