; Makes the Setup.exe. Run it through build.ps1, which passes AppVersion.
; With /DTrial it installs beside a real Halo, under another name.
#ifdef Trial
  #define AppName "Halo Trial"
  #define AppGuid "7D0E3F0B-52F5-4B0E-9C1C-6A1E1C5A7F02"
#else
  #define AppName "Halo"
  #define AppGuid "3B8C2C0E-0F0B-4D5E-8F43-9C5D7C1E6A11"
#endif

[Setup]
AppId={{{#AppGuid}}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
VersionInfoVersion={#AppVersion}
DefaultDirName={localappdata}\Programs\{#AppName}
DisableProgramGroupPage=yes
; An update stays where Halo is.
DisableDirPage=auto
; Only for the user who installs it, so it never needs an administrator.
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
OutputDir=..\dist
OutputBaseFilename={#StringChange(AppName, " ", "-")}-Setup-{#AppVersion}
SetupIconFile=..\build\halo.ico
UninstallDisplayIcon={app}\Halo.exe
UninstallDisplayName={#AppName}
#ifdef Fast
Compression=zip/1
#else
Compression=lzma2/normal
#endif
LZMANumBlockThreads=4
#ifdef Fast
SolidCompression=no
#else
SolidCompression=yes
#endif
WizardStyle=modern
CloseApplications=no

[Tasks]
Name: autostart; Description: "Start {#AppName} with Windows, in the tray"; Flags: unchecked; Check: IsFirstInstall
Name: desktopicon; Description: "Put an icon on the desktop"; Flags: unchecked

[InstallDelete]
; Files of an older version that the new one no longer has. The data is in another folder.
Type: filesandordirs; Name: "{app}\_internal"
Type: filesandordirs; Name: "{app}\licences"

[Files]
Source: "..\dist\Halo\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\build\licences\*"; DestDir: "{app}\licences"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\Halo.exe"; AppUserModelID: "Halo.Assistant"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\Halo.exe"; Tasks: desktopicon; AppUserModelID: "Halo.Assistant"

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "Halo"; ValueData: """{app}\Halo.exe"" ui --hidden"; Tasks: autostart

[Run]
Filename: "{app}\Halo.exe"; Description: "Open {#AppName}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: files; Name: "{app}\data-folder.txt"

[Code]
var
  DataPage: TInputDirWizardPage;

// Afterwards only Halo itself changes whether it starts with Windows.
function IsFirstInstall: Boolean;
begin
  Result := not FileExists(ExpandConstant('{app}\data-folder.txt'));
end;

function ChosenData: String;
begin
  Result := RemoveBackslashUnlessRoot(DataPage.Values[0]);
end;

procedure InitializeWizard;
begin
  DataPage := CreateInputDirPage(wpSelectDir, 'Where should your data go?',
    'Settings, chats, notes and the downloaded AI files. Updates never touch this folder.',
    'The speech files need 0.8 GB. The local AI is kept by Ollama and is not in this folder.',
    False, '');
  DataPage.Add('');
  DataPage.Values[0] := ExpandConstant('{param:DATADIR|}');
  if DataPage.Values[0] = '' then
    DataPage.Values[0] := GetPreviousData('DataDir', ExpandConstant('{localappdata}\{#AppName}'));
end;

procedure RegisterPreviousData(PreviousDataKey: Integer);
begin
  SetPreviousData(PreviousDataKey, 'DataDir', ChosenData);
end;

function IsInside(Folder, Outer: String): Boolean;
begin
  Result := Pos(Lowercase(AddBackslash(Outer)), Lowercase(AddBackslash(Folder))) = 1;
end;

function DataProblem: String;
begin
  Result := '';
  if IsInside(ChosenData, WizardDirValue) then
    Result := 'Choose a data folder outside the program folder, because an update empties that one.'
  else if Length(ChosenData) < 4 then
    Result := 'Choose a folder, and not a whole drive.'
  // Removing Halo's data later must not remove what other programs keep there.
  else if (CompareText(ChosenData, ExpandConstant('{localappdata}\{#AppName}')) <> 0)
    and (CompareText(ChosenData, RemoveBackslashUnlessRoot(GetPreviousData('DataDir', ''))) <> 0)
    and not FileExists(ChosenData + '\halo.db') and not FileExists(ChosenData + '\settings.json')
    and (DirExists(ChosenData + '\models') or DirExists(ChosenData + '\logs')
      or DirExists(ChosenData + '\screenshots')) then
    Result := 'Another program seems to use this folder. Choose a new or empty one.';
end;

function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;
  if (CurPageID = DataPage.ID) and (DataProblem <> '') then begin
    MsgBox(DataProblem, mbError, MB_OK);
    Result := False;
  end;
end;

// Ends a running Halo, so that its files can be replaced.
function QuitHalo(Folder: String): Boolean;
var
  Code: Integer;
begin
  Result := True;
  if FileExists(Folder + '\Halo.exe') and FileExists(Folder + '\data-folder.txt') then
    Result := Exec(Folder + '\Halo.exe', 'quit', '', SW_HIDE, ewWaitUntilTerminated, Code)
      and (Code = 0);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := DataProblem;
  if (Result = '') and not QuitHalo(ExpandConstant('{app}')) then
    Result := 'Halo is still running. Quit it from its icon next to the clock and try again.';
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Lines: TArrayOfString;
begin
  if CurStep = ssPostInstall then begin
    SetArrayLength(Lines, 1);
    Lines[0] := ChosenData;
    ForceDirectories(ChosenData);
    if not SaveStringsToUTF8File(ExpandConstant('{app}\data-folder.txt'), Lines, False) then
      RaiseException('The data folder could not be saved.');
  end;
end;

function InitializeUninstall: Boolean;
begin
  Result := QuitHalo(ExpandConstant('{app}'));
  if not Result then
    MsgBox('Halo is still running. Quit it from its icon next to the clock and try again.',
      mbError, MB_OK);
end;

// Only what Halo itself made. The folder may hold other things, and the user's files stay.
procedure RemoveData(Folder: String);
begin
  DelTree(Folder + '\models', True, True, True);
  DelTree(Folder + '\logs', True, True, True);
  DelTree(Folder + '\screenshots', True, True, True);
  DelTree(Folder + '\halo.db*', False, True, False);
  DeleteFile(Folder + '\settings.json');
  DeleteFile(Folder + '\audit.jsonl');
  DeleteFile(Folder + '\latency.jsonl');
  DeleteFile(Folder + '\halo.lock');
  RemoveDir(Folder + '\files');
  RemoveDir(Folder);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Lines: TArrayOfString;
  Started: String;
begin
  if CurUninstallStep <> usUninstall then
    exit;
  if RegQueryStringValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Run', 'Halo', Started)
    and (Pos(Lowercase(ExpandConstant('"{app}\')), Lowercase(Started)) = 1) then
    RegDeleteValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Run', 'Halo');
  if LoadStringsFromFile(ExpandConstant('{app}\data-folder.txt'), Lines)
    and (GetArrayLength(Lines) > 0) and (Length(Lines[0]) > 3) and DirExists(Lines[0]) then
    // A silent removal keeps the data, unless /REMOVEDATA says otherwise.
    if (Pos('/REMOVEDATA', Uppercase(GetCmdTail)) > 0) or (SuppressibleMsgBox('Also delete your chats, notes, settings, screenshots and downloaded AI files?' + #13#10
      + Lines[0], mbConfirmation, MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES) then
      RemoveData(Lines[0]);
end;
