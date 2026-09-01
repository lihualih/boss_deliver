; BOSS 自动投递 · Inno Setup 安装脚本
; 用法: ISCC.exe build_installer.iss
; 产物: dist/BossDeliver_Setup_v0.1.0.exe

#define MyAppName "BOSS 自动投递"
#define MyAppVersion "0.1.0"
#define MyAppPublisher "lihualih"
#define MyAppURL "https://github.com/你的用户名/boss_deliver"
#define MyAppExeName "boss_deliver.exe"

[Setup]
AppId={{8B5A9F2E-1C3D-4E7A-9B5F-2D8E1C4A6B9D}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
DefaultDirName={autopf}\BossDeliver
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
OutputDir=dist
OutputBaseFilename=BossDeliver_Setup_v{#MyAppVersion}
SetupIconFile=assets\icon.ico
Compression=lzma2/ultra64
SolidCompression=yes
LZMAUseSeparateProcess=yes
LZMANumBlockThreads=4
DiskSpanning=no
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName}
VersionInfoVersion={#MyAppVersion}
ArchitecturesInstallIn64BitMode=x64compatible
ArchitecturesAllowed=x64compatible
; 界面语言（默认英文，中文包需单独下载）
;[Languages]
;Name: "chinesesimp"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Files]
; 安装整个 boss_deliver 目录（PyInstaller 产物）
Source: "dist\boss_deliver\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
; 桌面快捷方式（指向 运行.bat，让用户看到中文）
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\运行.bat"; Tasks: desktopicon
; 开始菜单
Name: "{group}\{#MyAppName}"; Filename: "{app}\运行.bat"
Name: "{group}\卸载 {#MyAppName}"; Filename: "{uninstallexe}"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加任务:"; Flags: checkedonce

[Run]
; 安装完成后勾选"运行"才执行
Filename: "{app}\运行.bat"; Description: "启动 {#MyAppName}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; 卸载时保留用户数据（.boss_profile），不勾选则删
Type: filesandordirs; Name: "{app}\_internal\.boss_profile"; Tasks:

[Code]
// 检查是否已有同名进程在跑
function InitializeSetup: Boolean;
var
  ResultCode: Integer;
begin
  if CheckForMutexes('Global\boss_deliver_single_instance') then
  begin
    MsgBox('{#MyAppName} 正在运行中，请先关闭再安装。', mbError, MB_OK);
    Result := False;
  end
  else
    Result := True;
end;
