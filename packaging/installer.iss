; Инсталлятор Windows. Запускается из packaging/build.ps1.
; Ставится для текущего пользователя и не требует прав администратора.

#define AppVersion "2.0.0"

[Setup]
AppId={{6F2C1E7A-5B3D-4C8E-9A41-3D7E2B1C0F52}
AppName=PlainChat
AppVersion={#AppVersion}
AppPublisher=PlainChat
DefaultDirName={autopf}\PlainChat
DefaultGroupName=PlainChat
DisableProgramGroupPage=yes
DisableDirPage=auto
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=PlainChat-Setup-{#AppVersion}
SetupIconFile=icon.ico
UninstallDisplayIcon={app}\PlainChat.exe
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
CloseApplications=yes

[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"

[Tasks]
Name: "desktopicon"; Description: "Создать значок на рабочем столе"; GroupDescription: "Дополнительно:"

[Files]
Source: "..\dist\PlainChat\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\PlainChat"; Filename: "{app}\PlainChat.exe"
Name: "{autodesktop}\PlainChat"; Filename: "{app}\PlainChat.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\PlainChat.exe"; Description: "Запустить PlainChat"; Flags: nowait postinstall skipifsilent
