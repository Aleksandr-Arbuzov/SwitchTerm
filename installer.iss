; Скрипт Inno Setup 6 для сборки установщика SwitchTerm
; Перед сборкой выполните build.bat (должен появиться dist\SwitchTerm.exe)

#define MyAppName "SwitchTerm"
#define MyAppVersion "1.0.0"

[Setup]
AppId={{8F3D2C61-9B4E-4A12-A1B5-7C2D6E0F1234}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher=SwitchTerm contributors
DefaultDirName={localappdata}\Programs\SwitchTerm
DefaultGroupName=SwitchTerm
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=installer_output
OutputBaseFilename=SwitchTerm_Setup_{#MyAppVersion}
SetupIconFile=app\icon.ico
UninstallDisplayIcon={app}\SwitchTerm.exe
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
RestartApplications=no
; Папку SwitchTerm_data с данными пользователя при обновлении/переустановке не трогаем.

[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Создать ярлык на рабочем столе"; GroupDescription: "Ярлыки:"

[Files]
Source: "dist\SwitchTerm.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "installer_files\Инструкция.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "installer_files\Шаблон_коммутаторы.csv"; DestDir: "{app}"; Flags: ignoreversion
Source: "installer_files\Шаблон_коммутаторы.xlsx"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\SwitchTerm"; Filename: "{app}\SwitchTerm.exe"
Name: "{group}\Удалить SwitchTerm"; Filename: "{uninstallexe}"
Name: "{autodesktop}\SwitchTerm"; Filename: "{app}\SwitchTerm.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\SwitchTerm.exe"; Description: "Запустить SwitchTerm сейчас"; Flags: nowait postinstall skipifsilent
