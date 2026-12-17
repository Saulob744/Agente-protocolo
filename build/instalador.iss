#define MyAppName "Agente Protocolo"
#define MyAppVersion "1.2.0"
#define MyAppPublisher "SESP / CTIC - Governo do Estado do Paraná"
#define MyAppExeName "AgenteProtocolo.exe"

[Setup]
AppId={{8F4B2C1A-9E3D-4A7B-B6C5-1D2E3F4A5B6C}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={localappdata}\Programs\AgenteProtocolo
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist\installer
OutputBaseFilename=Instalador_AgenteProtocolo
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
SetupIconFile=..\assets\agente_protocolo.ico
UninstallDisplayIcon={app}\{#MyAppExeName}

[Languages]
Name: "brazilianportuguese"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"
Name: "autostart"; Description: "Iniciar automaticamente ao ligar o computador"; GroupDescription: "Inicialização:"; Flags: checkedonce
Name: "lembrete24h"; Description: "Perguntar automaticamente a cada 24 horas sem uso se desejo rodar novamente"; GroupDescription: "Inicialização:"; Flags: checkedonce

[Files]
Source: "..\dist\AgenteProtocolo\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\_internal\assets\agente_protocolo.ico"
Name: "{group}\Desinstalar {#MyAppName}"; Filename: "{uninstallexe}"; IconFilename: "{app}\_internal\assets\agente_protocolo.ico"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\_internal\assets\agente_protocolo.ico"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "AgenteProtocolo"; ValueData: """{app}\{#MyAppExeName}"" --autostart"; Flags: uninsdeletevalue; Tasks: autostart

[Run]
Filename: "schtasks.exe"; Parameters: "/Create /F /SC HOURLY /MO 1 /TN ""AgenteProtocolo_Lembrete24h"" /TR ""\""{app}\{#MyAppExeName}\"" --check-24h"""; Flags: runhidden; Tasks: lembrete24h
Filename: "{app}\{#MyAppExeName}"; Description: "Abrir o {#MyAppName} agora"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "schtasks.exe"; Parameters: "/Delete /F /TN ""AgenteProtocolo_Lembrete24h"""; Flags: runhidden; RunOnceId: "RemoveLembrete24h"