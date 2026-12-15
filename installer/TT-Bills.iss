#ifndef MyAppVersion
  #define MyAppVersion "0.1.0"
#endif

#define MyAppName "TT Bills"
#define MyAppPublisher "RDGN Tunis"
#define MyAppExeName "TT-Bills.exe"

[Setup]
AppId={{B253C11C-4043-40E9-9911-BE7AE1A9C0A7}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={localappdata}\Programs\RDGN\TT Bills
DefaultGroupName=RDGN\TT Bills
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\artifacts
OutputBaseFilename=TT-Bills-Setup
SetupIconFile=..\assets\tt_bills_logo.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
WizardStyle=modern
Compression=lzma2
SolidCompression=yes
CloseApplications=yes
RestartApplications=no
ArchitecturesInstallIn64BitMode=x64
ArchitecturesAllowed=x64
SetupLogging=yes

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"; Flags: unchecked

[Files]
Source: "..\dist\TT-Bills\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\RDGN\TT Bills"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\_internal\assets\tt_bills_logo.ico"
Name: "{autodesktop}\TT Bills"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\_internal\assets\tt_bills_logo.ico"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "Launch TT Bills"; Flags: nowait postinstall skipifsilent

[Code]
var
  ServicePage: TInputQueryWizardPage;

procedure InitializeWizard;
begin
  ServicePage := CreateInputQueryPage(wpSelectDir,
    'Connect to TT Bills on this computer',
    'The local API connects securely to your Neon Production database.',
    'Use the default local address unless your setup guide says otherwise.');
  ServicePage.Add('Local Production API URL', False);
  ServicePage.Values[0] := 'http://127.0.0.1:8000';
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  Address: String;
begin
  Result := True;
  if CurPageID = ServicePage.ID then begin
    Address := Trim(ServicePage.Values[0]);
    Address := Lowercase(Address);
    if (Address <> 'http://127.0.0.1:8000') then begin
      MsgBox('Use the local API address http://127.0.0.1:8000.', mbError, MB_OK);
      Result := False;
    end;
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  ConfigDirectory, ConfigFile, Contents: String;
begin
  if CurStep = ssPostInstall then begin
    ConfigDirectory := ExpandConstant('{userappdata}\RDGN\TT Bills');
    ForceDirectories(ConfigDirectory);
    ConfigFile := ConfigDirectory + '\client.ini';
    if not FileExists(ConfigFile) then begin
      Contents := '[urls]' + #13#10 + 'Production=' + Trim(ServicePage.Values[0]) + #13#10;
      SaveStringToFile(ConfigFile, Contents, False);
    end;
  end;
end;
