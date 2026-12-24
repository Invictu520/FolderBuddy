; Inno Setup recipe for FolderBuddy-Setup.exe, used by windows/build.ps1
;
; Installs for the current user only. That takes no administrator, and so there is
; one question less.

[Setup]
AppId={{CAAEE298-0540-43B7-BEE5-FAF9746F00A3}
AppName=FolderBuddy
AppVersion={#Version}
AppVerName=FolderBuddy
AppPublisher=Invictu520
AppPublisherURL=https://github.com/Invictu520/FolderBuddy
VersionInfoVersion={#Version}
DefaultDirName={autopf}\FolderBuddy
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
OutputDir=..\dist
OutputBaseFilename=FolderBuddy-Setup
SetupIconFile=..\pictures\icon.ico
UninstallDisplayIcon={app}\FolderBuddy.exe
WizardStyle=modern
Compression=lzma2/max
SolidCompression=yes
; Nothing to decide except for the icon on the desktop
DisableWelcomePage=yes
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableReadyPage=yes
; The app creates something with this name while it is running, see is_first()
AppMutex=FolderBuddy
CloseApplications=no

[Languages]
Name: "de"; MessagesFile: "compiler:Languages\German.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"

[InstallDelete]
; What an older version may have had and this one doesn't
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\dist\FolderBuddy\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\FolderBuddy"; Filename: "{app}\FolderBuddy.exe"
Name: "{autodesktop}\FolderBuddy"; Filename: "{app}\FolderBuddy.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\FolderBuddy.exe"; Description: "{cm:LaunchProgram,FolderBuddy}"; Flags: nowait postinstall skipifsilent
