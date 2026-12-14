; Trigami Windows installer (Inno Setup 6). ARCHITECTURE 1.14. Built by packaging\build.py, which passes:
;   /DAppVersion=0.1.0 /DAppBuild=1 /DWinVersion=0.1.0.1 /DSourceExe=<trigami.exe> /DSourceDir=<repo root> [/DSigned=1 /Strigami=<sign command>]
; Per-user by default (no admin prompt); the first wizard page offers "all users" only if the person chooses to elevate.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef AppBuild
  #define AppBuild "0"
#endif
#ifndef WinVersion
  #define WinVersion "0.0.0.0"
#endif
#ifndef SourceDir
  #define SourceDir ".."
#endif
#ifndef ToolsDir
  #define ToolsDir SourceDir + "\packaging\tools\bundled"
#endif
#ifndef AdminHelperExe
  #define AdminHelperExe SourceDir + "\dist\admin-helper\TrigamiAdminHelper.exe"
#endif
#ifndef SourceExe
  #define SourceExe SourceDir + "\dist\trigami.exe"
#endif

[Setup]
AppId={{6F1B3D5E-7C41-4A9B-9B0A-3D2E8A5C7F10}
AppName=Trigami
AppVersion={#AppVersion} (build {#AppBuild})
AppVerName=Trigami {#AppVersion}
AppPublisher=Trigami
AppPublisherURL=https://trigami.dev
AppSupportURL=https://trigami.dev
VersionInfoVersion={#WinVersion}
VersionInfoProductName=Trigami
VersionInfoDescription=Trigami Setup
DefaultDirName={autopf}\Trigami
DefaultGroupName=Trigami
DisableProgramGroupPage=yes
DisableDirPage=auto
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputBaseFilename=Trigami-Setup-{#AppVersion}
SetupIconFile={#SourceDir}\trigami\ui\static\trigami.ico
UninstallDisplayIcon={app}\trigami.exe
LicenseFile={#SourceDir}\LICENSE
WizardStyle=modern
Compression=lzma2/max
SolidCompression=yes
CloseApplications=yes
RestartApplications=no
ChangesEnvironment=yes
#ifdef Signed
SignTool=trigami
SignedUninstaller=yes
#endif

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop icon"; Flags: unchecked
Name: "addtopath"; Description: "Add Trigami to my &PATH (so you can type trigami in a terminal)"; Flags: unchecked

[Files]
Source: "{#SourceExe}"; DestDir: "{app}"; Flags: ignoreversion
; The optional admin helper (build 38a, item 4d): the program only. Nothing is installed or registered here; the person
; chooses "Admin helper > Install" in Settings, which asks Windows once and copies it into Program Files.
Source: "{#AdminHelperExe}"; DestDir: "{app}\admin-helper"; Flags: ignoreversion
Source: "{#SourceDir}\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#SourceDir}\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#SourceDir}\THIRD_PARTY_NOTICES.md"; DestDir: "{app}"; Flags: ignoreversion
; Bundled tools (build 38a): MinGit and ripgrep, downloaded and SHA-256 checked by packaging\bundled_tools.py.
; Trigami uses them only when the PC has no git or rg of its own. Per-user, like everything else here.
Source: "{#ToolsDir}\mingit\*"; DestDir: "{app}\tools\mingit"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#ToolsDir}\ripgrep\*"; DestDir: "{app}\tools\ripgrep"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
; trigami.exe is a console program (shells wait for it and the terminal view works); conhost --headless runs it with no console window.
Name: "{autoprograms}\Trigami"; Filename: "{sys}\conhost.exe"; Parameters: "--headless ""{app}\trigami.exe"" gui"; WorkingDir: "{%USERPROFILE}"; IconFilename: "{app}\trigami.exe"; Comment: "Open Trigami"
Name: "{autoprograms}\Trigami Terminal"; Filename: "{sys}\conhost.exe"; Parameters: "--headless ""{app}\trigami.exe"" --internal-terminal"; WorkingDir: "{%USERPROFILE}"; IconFilename: "{app}\trigami.exe"; Comment: "Trigami in Windows Terminal (or a plain console)"
Name: "{autodesktop}\Trigami"; Filename: "{sys}\conhost.exe"; Parameters: "--headless ""{app}\trigami.exe"" gui"; WorkingDir: "{%USERPROFILE}"; IconFilename: "{app}\trigami.exe"; Tasks: desktopicon

[Run]
Filename: "{sys}\conhost.exe"; Parameters: "--headless ""{app}\trigami.exe"" gui"; WorkingDir: "{%USERPROFILE}"; Description: "Open Trigami now"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; The unpack cache of the onefile exe (not settings). Settings are handled in [Code] below.
Type: filesandordirs; Name: "{localappdata}\Trigami"
Type: filesandordirs; Name: "{localappdata}\Microsoft\Windows Terminal\Fragments\Trigami"

[Code]
const
  EnvKey = 'Environment';

var
  RemoveSettings: Boolean;

function SettingsDir(): String;
begin
  Result := ExpandConstant('{%USERPROFILE}') + '\.trigami';
end;

function ReplaceAll(const S, From, To_: String): String;
begin
  Result := S;
  StringChangeEx(Result, From, To_, True);
end;

{ ---- QuantLink sharing choice (build 104) ----
  A page with one pre-ticked box. Unticked by default for the EU/EEA, the UK, Switzerland or an unknown region (Windows
  GetUserGeoID + GetGeoInfoW). The answer goes to %USERPROFILE%\.trigami\installer-choices.json for the app to read once.
  A silent install (/SILENT, /VERYSILENT: the update path) shows no page and writes nothing, so the app shows its own one-time line. }
type
  TSysTime = record
    Year, Month, DayOfWeek, Day, Hour, Minute, Second, Milliseconds: Word;
  end;

function GetUserGeoID(GeoClass: Cardinal): Integer; external 'GetUserGeoID@kernel32.dll stdcall';
function GetGeoInfoW(Location: Integer; GeoType: Cardinal; GeoData: String; cchData: Integer; LangId: Word): Integer; external 'GetGeoInfoW@kernel32.dll stdcall';
procedure GetSystemTime(var T: TSysTime); external 'GetSystemTime@kernel32.dll stdcall';

var
  QuantLinkPage: TInputOptionWizardPage;
  RegionCode: String;

function RegionDefaultsOff(const Iso2: String): Boolean;
begin
  { EU/EEA (AT BE BG HR CY CZ DK EE FI FR DE GR HU IE IT LV LT LU MT NL PL PT RO SK SI ES SE IS LI NO), GB, CH, the EU outermost regions and nearby territories (RE GP MQ GF YT MF AX GI JE GG IM); unknown -> off. }
  Result := (Iso2 = '') or (Pos('|' + Iso2 + '|',
    '|AT|BE|BG|HR|CY|CZ|DK|EE|FI|FR|DE|GR|HU|IE|IT|LV|LT|LU|MT|NL|PL|PT|RO|SK|SI|ES|SE|IS|LI|NO|GB|CH|RE|GP|MQ|GF|YT|MF|AX|GI|JE|GG|IM|') > 0);
end;

function DetectRegion(): String;
var
  Id, N: Integer;
  Buf: String;
begin
  Result := '';
  try
    Id := GetUserGeoID(16);  { GEOCLASS_NATION }
    if Id <= 0 then Exit;
    SetLength(Buf, 16);
    N := GetGeoInfoW(Id, 4, Buf, 16, 0);  { GEO_ISO2 }
    if N >= 3 then Result := Uppercase(Copy(Buf, 1, 2));
  except
    Result := '';
  end;
end;

function EpochNow(): Integer;
var
  T: TSysTime;
  Y, M, Days, I: Integer;
  DIM: array[1..12] of Integer;
begin
  GetSystemTime(T);
  DIM[1] := 31; DIM[2] := 28; DIM[3] := 31; DIM[4] := 30; DIM[5] := 31; DIM[6] := 30;
  DIM[7] := 31; DIM[8] := 31; DIM[9] := 30; DIM[10] := 31; DIM[11] := 30; DIM[12] := 31;
  Days := 0;
  for Y := 1970 to T.Year - 1 do
    if ((Y mod 4 = 0) and (Y mod 100 <> 0)) or (Y mod 400 = 0) then Days := Days + 366 else Days := Days + 365;
  for I := 1 to T.Month - 1 do
  begin
    Days := Days + DIM[I];
    if (I = 2) and (((T.Year mod 4 = 0) and (T.Year mod 100 <> 0)) or (T.Year mod 400 = 0)) then Days := Days + 1;
  end;
  Days := Days + T.Day - 1;
  Result := Days * 86400 + T.Hour * 3600 + T.Minute * 60 + T.Second;
end;

procedure InitializeWizard();
begin
  RegionCode := DetectRegion();
  QuantLinkPage := CreateInputOptionPage(wpSelectTasks, 'Help QuantLink grow', 'Share what worked, never what is yours',
    'Trigami can share scrubbed solutions with QuantLink so other people''s Trigami learns from them. Nothing personal is sent.',
    False, False);
  QuantLinkPage.Add('Help QuantLink grow: share scrubbed solutions with Trigami (no names, files or passwords). You can turn this off anytime in Settings.');
  QuantLinkPage.Values[0] := not RegionDefaultsOff(RegionCode);
end;

procedure WriteQuantLinkChoice();
var
  Dir, Choice, Json: String;
begin
  if WizardSilent then Exit;  { the update path: no file, so the app shows its own first-start line }
  if QuantLinkPage.Values[0] then Choice := 'on' else Choice := 'off';
  Json := '{"quantlink_share": "' + Choice + '", "shown_at": ' + IntToStr(EpochNow()) + ', "region": "' + RegionCode + '"}';
  Dir := SettingsDir();
  ForceDirectories(Dir);
  SaveStringToFile(Dir + '\installer-choices.json', Json, False);
end;

procedure WriteTerminalFragment();
var
  Dir, Exe, Json: String;
begin
  { Windows Terminal reads per-user profile fragments from this folder; it gives the Trigami Terminal shortcut its theme. }
  Dir := ExpandConstant('{localappdata}') + '\Microsoft\Windows Terminal\Fragments\Trigami';
  ForceDirectories(Dir);
  Exe := ReplaceAll(ExpandConstant('{app}\trigami.exe'), '\', '\\');
  Json := '{"profiles":[{"name":"Trigami Terminal","commandline":"\"' + Exe + '\" tui","colorScheme":"Trigami",' +
          '"font":{"face":"JetBrains Mono","size":11},"padding":"8","cursorShape":"bar","opacity":100,"useAcrylic":false,"tabTitle":"Trigami"}],' +
          '"schemes":[{"name":"Trigami","background":"#0B1020","foreground":"#E8ECF8","cursorColor":"#2EF2E0","selectionBackground":"#27314E",' +
          '"black":"#080C19","red":"#FF9684","green":"#4FE3D0","yellow":"#F2D58A","blue":"#8396FF","purple":"#B48CFF","cyan":"#2EF2E0","white":"#A6B0CB",' +
          '"brightBlack":"#27314E","brightRed":"#FFB3A5","brightGreen":"#7FF0E0","brightYellow":"#F7E3AE","brightBlue":"#A3B1FF","brightPurple":"#E07CF5",' +
          '"brightCyan":"#7DF7EC","brightWhite":"#E8ECF8"}]}';
  SaveStringToFile(Dir + '\trigami.json', Json, False);
end;

procedure AddToPath();
var
  Cur, Dir: String;
begin
  Dir := ExpandConstant('{app}');
  if not RegQueryStringValue(HKEY_CURRENT_USER, EnvKey, 'Path', Cur) then Cur := '';
  if Pos(';' + Uppercase(Dir) + ';', ';' + Uppercase(Cur) + ';') > 0 then Exit;
  if (Cur <> '') and (Copy(Cur, Length(Cur), 1) <> ';') then Cur := Cur + ';';
  RegWriteExpandStringValue(HKEY_CURRENT_USER, EnvKey, 'Path', Cur + Dir);
end;

procedure RemoveFromPath();
var
  Cur, Dir: String;
  P: Integer;
begin
  Dir := ExpandConstant('{app}');
  if not RegQueryStringValue(HKEY_CURRENT_USER, EnvKey, 'Path', Cur) then Exit;
  Cur := ';' + Cur + ';';
  P := Pos(';' + Uppercase(Dir) + ';', Uppercase(Cur));
  if P = 0 then Exit;
  Delete(Cur, P, Length(Dir) + 1);
  Cur := Copy(Cur, 2, Length(Cur) - 2);
  RegWriteExpandStringValue(HKEY_CURRENT_USER, EnvKey, 'Path', Cur);
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
  begin
    WriteTerminalFragment();
    WriteQuantLinkChoice();
    if WizardIsTaskSelected('addtopath') then AddToPath();
  end;
end;

function CmdLineParamExists(const Name: String): Boolean;
var
  I: Integer;
begin
  Result := False;
  for I := 1 to ParamCount do
    if CompareText(ParamStr(I), Name) = 0 then Result := True;
end;

function InitializeUninstall(): Boolean;
begin
  Result := True;
  RemoveSettings := False;
  if UninstallSilent then
    RemoveSettings := CmdLineParamExists('/REMOVESETTINGS')
  else if DirExists(SettingsDir()) then
    RemoveSettings := MsgBox('Also remove your Trigami settings, chat history and logs?' + #13#10 + #13#10 +
      SettingsDir() + #13#10 + #13#10 +
      'Choose No to keep them (a later install picks them up again). Your project files are never touched.',
      mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Code: Integer;
begin
  if CurUninstallStep = usUninstall then
  begin
    { Before the exe is deleted: undo what the command sandbox added (folder permission entries, and any
      the sandbox network block's filters, one UAC prompt; see trigami/uninstall.py), while the settings still exist. }
    Exec(ExpandConstant('{app}\trigami.exe'), '--internal-uninstall-cleanup', '', SW_HIDE, ewWaitUntilTerminated, Code);
    RemoveFromPath();
  end;
  if (CurUninstallStep = usPostUninstall) and RemoveSettings then
    DelTree(SettingsDir(), True, True, True);
end;
