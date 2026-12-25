; Build with build.py (Inno Setup 7, x64 installer and x64 application).
[Setup]
AppId={{7A75F608-61D0-4E63-A607-B181FE7C3A06}
AppName=RepoMind
AppPublisher=RepoMind contributors
AppPublisherURL=https://github.com/youngcarl/RepoMind
AppVersion={#AppVersion}
VersionInfoVersion={#AppVersion}.0
DefaultDirName={localappdata}\Programs\RepoMind
DefaultGroupName=RepoMind
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
SetupArchitecture=x64
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
WizardStyle=modern dynamic
Compression=lzma2/normal
SolidCompression=yes
OutputBaseFilename=RepoMind-Setup-{#AppVersion}-x64
SetupIconFile=mark.ico
UninstallDisplayIcon={app}\RepoMind.exe
AppMutex=Local\RepoMind.7A75F608.61D0
CloseApplications=no

[Languages]
Name: "zh"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"
Name: "en"; MessagesFile: "compiler:Default.isl"

[Files]
Source: "{#Bundle}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\RepoMind"; Filename: "{app}\RepoMind.exe"; WorkingDir: "{app}"

[Run]
Filename: "{app}\RepoMind.exe"; Description: "{cm:LaunchProgram,RepoMind}"; Flags: nowait postinstall skipifsilent
