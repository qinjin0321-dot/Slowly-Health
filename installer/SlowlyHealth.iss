#ifdef TestInstall
  #define ProductName "慢一点 安装测试"
  #define ProductId "{D2E50573-4B9F-4E6C-BD3C-656BE019452A}"
  #define InstallDirectory "{localappdata}\Programs\SlowlyHealthInstallerQA"
  #define ReceiptKey "Software\SlowlyHealth\InstallerQA"
  #define DesktopFolder "{app}\qa-shell\Desktop"
  #define MenuFolder "{app}\qa-shell\StartMenu"
  #define StartupFolder "{app}\qa-shell\Startup"
  #define UpdateMarker "{app}\qa-profile\desktop-update-pending.json"
  #ifdef TestMissingWebView2
    #define InstallerName "SlowlyHealth-Setup-QA-MissingWebView2"
  #else
    #define InstallerName "SlowlyHealth-Setup-QA"
  #endif
#else
  #define ProductName "慢一点"
  #define ProductId "{CF767816-36FD-4CB8-B15A-A03FB028A156}"
  #define InstallDirectory "{localappdata}\Programs\SlowlyHealth"
  #define ReceiptKey "Software\SlowlyHealth\Installer"
  #define DesktopFolder "{userdesktop}"
  #define MenuFolder "{userprograms}"
  #define StartupFolder "{userstartup}"
  #define UpdateMarker "{localappdata}\SlowlyHealthDesktop\desktop-update-pending.json"
  #define InstallerName "SlowlyHealth-Setup"
#endif

[Setup]
AppId={{#ProductId}
AppName={#ProductName}
AppVerName={#ProductName} {#ApplicationVersion}
AppPublisher=慢一点
AppPublisherURL=https://github.com/qinjin0321-dot/Slowly-Health
AppUpdatesURL=https://github.com/qinjin0321-dot/Slowly-Health/releases
DefaultDirName={#InstallDirectory}
DefaultGroupName={#ProductName}
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableWelcomePage=no
UsePreviousAppDir=no
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
MinVersion=10.0
CloseApplications=no
RestartApplications=no
SetupMutex=SlowlyHealth-Setup-{#InstallerName}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
SetupIconFile=SlowlyHealth.ico
UninstallDisplayName={#ProductName}
UninstallDisplayIcon={app}\SlowlyHealth.ico
VersionInfoDescription={#ProductName}安装向导
VersionInfoProductName={#ProductName}
VersionInfoVersion={#ApplicationVersion}
VersionInfoProductVersion={#ApplicationVersion}
OutputBaseFilename={#InstallerName}

[Languages]
Name: "zhcn"; MessagesFile: "ChineseSimplified.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"
Name: "startmenu"; Description: "创建开始菜单快捷方式"
Name: "autostart"; Description: "登录 Windows 时打开慢一点"; Flags: unchecked

[Files]
Source: "{#ApplicationSource}"; DestDir: "{app}"; DestName: "SlowlyHealth.exe"; Flags: ignoreversion
Source: "SlowlyHealth.ico"; DestDir: "{app}"; Flags: ignoreversion

[Registry]
Root: HKCU; Subkey: "{#ReceiptKey}"; ValueType: string; ValueName: "Sha256"; ValueData: "{#ApplicationSha256}"; Flags: uninsdeletevalue uninsdeletekeyifempty
Root: HKCU; Subkey: "{#ReceiptKey}"; ValueType: string; ValueName: "Version"; ValueData: "{#ApplicationVersion}"; Flags: uninsdeletevalue uninsdeletekeyifempty

[Icons]
Name: "{#DesktopFolder}\{#ProductName}"; Filename: "{app}\SlowlyHealth.exe"; WorkingDir: "{app}"; IconFilename: "{app}\SlowlyHealth.ico"; Tasks: desktopicon
Name: "{#MenuFolder}\{#ProductName}"; Filename: "{app}\SlowlyHealth.exe"; WorkingDir: "{app}"; IconFilename: "{app}\SlowlyHealth.ico"; Tasks: startmenu
Name: "{#StartupFolder}\{#ProductName}（开机启动）"; Filename: "{app}\SlowlyHealth.exe"; WorkingDir: "{app}"; IconFilename: "{app}\SlowlyHealth.ico"; Tasks: autostart

[InstallDelete]
Type: files; Name: "{#StartupFolder}\{#ProductName}（开机启动）.lnk"; Tasks: not autostart

#ifndef TestInstall
[Run]
Filename: "{app}\SlowlyHealth.exe"; Description: "打开慢一点"; Flags: nowait postinstall skipifsilent unchecked
#endif

[Code]
const
  RuntimeKey = 'SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';
  RuntimeDownload = 'https://developer.microsoft.com/microsoft-edge/webview2/#download-section';

function VersionPresent(RootKey: Integer): Boolean;
var
  Value: String;
  Version: Int64;
begin
  Result := RegQueryStringValue(RootKey, RuntimeKey, 'pv', Value) and
    StrToVersion(Value, Version) and (Version > 0);
end;

function WebView2Present: Boolean;
begin
#ifdef TestMissingWebView2
  Result := False;
#else
  Result := VersionPresent(HKLM32) or VersionPresent(HKCU32) or
    VersionPresent(HKLM64) or VersionPresent(HKCU64);
#endif
end;

function CanMaintainInstalledProgram: String;
var
  Executable: String;
  FileLock: TFileStream;
begin
  Result := '';
  if FileExists(ExpandConstant('{#UpdateMarker}')) then begin
    Result := '慢一点正在安装或恢复更新。请打开程序完成更新，退出后再重试。';
    Exit;
  end;
  Executable := ExpandConstant('{app}\SlowlyHealth.exe');
  if FileExists(Executable) then begin
    try
      FileLock := TFileStream.Create(Executable, fmOpenReadWrite or fmShareExclusive);
      FileLock.Free;
    except
      Result := '慢一点的程序文件正在使用或无法写入。请从任务栏托盘退出慢一点，再重试。';
    end;
  end;
end;

function ValidateExistingProgram: String;
var
  Executable, InstalledHash, ReceiptHash, ReceiptVersion: String;
  InstalledVersion, IncomingVersion: Int64;
begin
  Result := '';
  Executable := ExpandConstant('{app}\SlowlyHealth.exe');
  if not FileExists(Executable) then
    Exit;
  try
    InstalledHash := GetSHA256OfFile(Executable);
  except
    Result := '无法读取现有程序，请在退出慢一点后重试。';
    Exit;
  end;
  if CompareText(InstalledHash, '{#ApplicationSha256}') = 0 then
    Exit;
  if not RegQueryStringValue(HKCU, '{#ReceiptKey}', 'Sha256', ReceiptHash) or
    (CompareText(InstalledHash, ReceiptHash) <> 0) then begin
    Result := '现有程序与安装记录不同，可能已在应用内更新。请继续使用现有程序，或下载与你当前版本匹配的安装包修复。';
    Exit;
  end;
  if not RegQueryStringValue(HKCU, '{#ReceiptKey}', 'Version', ReceiptVersion) or
    not StrToVersion(ReceiptVersion, InstalledVersion) or
    not StrToVersion('{#ApplicationVersion}', IncomingVersion) or
    (ComparePackedVersion(InstalledVersion, IncomingVersion) > 0) then
    Result := '此安装包无法安全覆盖当前版本。请使用相同或更新的安装包。';
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ErrorCode: Integer;
begin
#ifndef TestInstall
  if CompareText(RemoveBackslashUnlessRoot(ExpandConstant('{app}')),
    ExpandConstant('{#InstallDirectory}')) <> 0 then begin
    Result := '请使用当前 Windows 用户的默认安装目录。';
    Exit;
  end;
#endif
  Result := CanMaintainInstalledProgram;
  if Result <> '' then
    Exit;
  Result := ValidateExistingProgram;
  if Result <> '' then
    Exit;
  if not WebView2Present then begin
    Log('WebView2 Runtime is missing.');
    if not WizardSilent and (SuppressibleMsgBox(
      '运行慢一点需要 Microsoft Edge WebView2 Runtime。是否打开微软下载页？',
      mbConfirmation, MB_YESNO, IDNO) = IDYES) then
      ShellExec('open', RuntimeDownload, '', '', SW_SHOWNORMAL, ewNoWait, ErrorCode);
    Result := '请从微软官网下载并安装 WebView2 Evergreen Runtime，然后重新运行安装向导。' + #13#10 +
      RuntimeDownload;
  end;
end;

function InitializeUninstall: Boolean;
var
  Problem: String;
begin
  Problem := CanMaintainInstalledProgram;
  Result := Problem = '';
  if not Result then begin
    Log(Problem);
    if not UninstallSilent then
      SuppressibleMsgBox(Problem, mbError, MB_OK, IDOK);
  end;
end;
