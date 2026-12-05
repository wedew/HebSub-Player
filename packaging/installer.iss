; Inno Setup script for HebSub Player. Compiled by scripts\build_installer.ps1.
; Installs for the current user only (no administrator rights needed).

#ifndef AppVersion
  #define AppVersion "0.1.0"
#endif
#define AppName "HebSub Player"
#define AppExe "HebSubPlayer.exe"
#define ProgId "HebSubPlayer.Video"

[Setup]
AppId={{6E0D2B6B-6A0F-4C0E-9B6B-7B5C0D3A9E41}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=HebSub Player
DefaultDirName={autopf}\HebSub Player
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
LicenseFile=..\LICENSE
InfoBeforeFile=installer-notes.txt
SetupIconFile=..\windows-player\hebsub_player\assets\icon.ico
UninstallDisplayIcon={app}\{#AppExe}
OutputDir=..\build\installer
OutputBaseFilename=HebSubPlayer-Setup-{#AppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ChangesAssociations=yes
CloseApplications=yes

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked
Name: "openwith"; Description: "Add HebSub Player to the ""Open with"" list of video files"

[Files]
Source: "..\build\dist\HebSubPlayer\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{group}\Licences"; Filename: "{app}\licenses"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Registry]
; "Open with" only: HebSub Player is offered for video files but does not take over as the default.
Root: HKA; Subkey: "Software\Classes\{#ProgId}"; ValueType: string; ValueData: "Video file"; Flags: uninsdeletekey; Tasks: openwith
Root: HKA; Subkey: "Software\Classes\{#ProgId}\DefaultIcon"; ValueType: string; ValueData: "{app}\{#AppExe},0"; Tasks: openwith
Root: HKA; Subkey: "Software\Classes\{#ProgId}\shell\open\command"; ValueType: string; ValueData: """{app}\{#AppExe}"" ""%1"""; Tasks: openwith
Root: HKA; Subkey: "Software\Classes\Applications\{#AppExe}"; ValueType: string; ValueName: "FriendlyAppName"; ValueData: "{#AppName}"; Flags: uninsdeletekey; Tasks: openwith
Root: HKA; Subkey: "Software\Classes\Applications\{#AppExe}\shell\open\command"; ValueType: string; ValueData: """{app}\{#AppExe}"" ""%1"""; Tasks: openwith
#define Ext(str e) \
  "Root: HKA; Subkey: ""Software\Classes\" + e + "\OpenWithProgids""; ValueType: string; ValueName: """ + ProgId + """; ValueData: """"; Flags: uninsdeletevalue; Tasks: openwith" + NewLine + \
  "Root: HKA; Subkey: ""Software\Classes\Applications\" + AppExe + "\SupportedTypes""; ValueType: string; ValueName: """ + e + """; ValueData: """"; Tasks: openwith"
#emit Ext(".mkv")
#emit Ext(".mp4")
#emit Ext(".avi")
#emit Ext(".mov")
#emit Ext(".m4v")
#emit Ext(".webm")
#emit Ext(".ts")
#emit Ext(".wmv")
#emit Ext(".mpg")
#emit Ext(".mpeg")
#emit Ext(".flv")

[Run]
Filename: "{app}\{#AppExe}"; Description: "Start {#AppName}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; Settings (API keys) in %APPDATA%\HebSubPlayer and the cache are left in place on purpose.
Type: filesandordirs; Name: "{app}\_internal\__pycache__"
