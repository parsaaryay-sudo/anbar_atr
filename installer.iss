#define MyAppName "AnbarAtr"
#define MyAppVersion "1.0.0"
#define MyAppExeName "AnbarAtr.exe"

[Setup]
AppId={{8D6E6B7E-4D1F-4F2A-9C3B-9E1234567890}
AppName=مدیریت انبار عطر
AppVersion={#MyAppVersion}
DefaultDirName={localappdata}\Programs\{#MyAppName}
DefaultGroupName=مدیریت انبار عطر
PrivilegesRequired=lowest
DisableProgramGroupPage=yes
OutputDir=Output
OutputBaseFilename=AnbarAtr-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
SetupIconFile=assets\icon.ico

[Files]
Source: "dist\AnbarAtr\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\مدیریت انبار عطر"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\مدیریت انبار عطر"; Filename: "{app}\{#MyAppExeName}"

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "اجرای مدیریت انبار عطر"; Flags: nowait postinstall skipifsilent

[Code]
function IsWebView2Installed(): Boolean;
var
  Version: String;
begin
  Result :=
    RegQueryStringValue(HKLM64, 'SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', Version) or
    RegQueryStringValue(HKCU, 'Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', Version);
end;

procedure InitializeWizard();
begin
  if not IsWebView2Installed() then
    MsgBox('برای اجرای این برنامه، Microsoft Edge WebView2 Runtime لازم است.', mbInformation, MB_OK);
end;
