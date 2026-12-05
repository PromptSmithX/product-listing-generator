; AppVersion is passed by scripts/build_installer.py, from app.__version__.
#ifndef AppVersion
  #error AppVersion must be supplied by build.bat
#endif

[Setup]
AppId={{5BB51AC5-ED21-4AE8-9E6A-BDEDE6751D40}
AppName=Trợ lý nội dung sản phẩm
AppVersion={#AppVersion}
VersionInfoVersion={#AppVersion}
DefaultDirName={localappdata}\Programs\ProductListingGenerator
DefaultGroupName=Trợ lý nội dung sản phẩm
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir=..\dist
OutputBaseFilename=ProductListingGenerator-Setup-{#AppVersion}
SetupIconFile=app.ico
UninstallDisplayIcon={app}\ProductListingGenerator.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
AppMutex=ProductListingGenerator.Desktop.1
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "vietnamese"; MessagesFile: "languages\Vietnamese.isl"

[Files]
; Only immutable program files are shipped. No .env/data/exports are installed.
Source: "..\dist\ProductListingGenerator\*"; DestDir: "{app}"; Excludes: ".env,data\*,exports\*"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "vendor\MicrosoftEdgeWebview2Setup.exe"; Flags: dontcopy

[Icons]
Name: "{group}\Trợ lý nội dung sản phẩm"; Filename: "{app}\ProductListingGenerator.exe"
Name: "{autodesktop}\Trợ lý nội dung sản phẩm"; Filename: "{app}\ProductListingGenerator.exe"

[Run]
Filename: "{app}\ProductListingGenerator.exe"; Description: "Mở ứng dụng"; Flags: nowait postinstall skipifsilent

[Code]
const
  WebViewClient = '\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';

function ValidWebViewVersion(Root: Integer; Key: String): Boolean;
var Version: String;
begin
  Result := RegQueryStringValue(Root, Key, 'pv', Version) and
    (Trim(Version) <> '') and (Trim(Version) <> '0.0.0.0');
end;

function HasWebView2(): Boolean;
begin
  Result := ValidWebViewVersion(HKLM64, 'SOFTWARE\WOW6432Node' + WebViewClient) or
    ValidWebViewVersion(HKCU, 'Software' + WebViewClient);
end;

procedure CurStepChanged(CurStep: TSetupStep);
var ExitCode: Integer;
begin
  if (CurStep = ssPostInstall) and (not HasWebView2()) then begin
    ExtractTemporaryFile('MicrosoftEdgeWebview2Setup.exe');
    if not Exec(ExpandConstant('{tmp}\MicrosoftEdgeWebview2Setup.exe'),
      '/silent /install', '', SW_HIDE, ewWaitUntilTerminated, ExitCode) then
      Log('WebView2 bootstrapper could not start')
    else
      Log(Format('WebView2 bootstrapper exit code: %d', [ExitCode]));
    if not HasWebView2() then
      SuppressibleMsgBox('Chưa cài được WebView2. Ứng dụng sẽ mở bằng trình duyệt. Kiểm tra Internet rồi chạy lại bộ cài nếu cần.', mbInformation, MB_OK, IDOK);
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usPostUninstall then begin
    // Silent uninstall always preserves private data. Explicit interactive Yes only.
    if not UninstallSilent then
      if MsgBox('Xoá cả dữ liệu và API key?', mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then begin
        DeleteFile(ExpandConstant('{app}\.env'));
        DelTree(ExpandConstant('{app}\data'), True, True, True);
        DelTree(ExpandConstant('{app}\exports'), True, True, True);
        RemoveDir(ExpandConstant('{app}'));
      end;
  end;
end;
