#define AppVersion "0.9.0"
#ifndef BundleDir
  #define BundleDir "..\..\运行文件\v09"
#endif
[Setup]
AppId={{D3299B1B-EC86-4ED1-B2C3-23FA34A296D2}
AppName=ReviewDesk Desktop
AppVersion={#AppVersion}
AppPublisher=ReviewDesk Project
VersionInfoVersion={#AppVersion}.0
DefaultDirName={localappdata}\Programs\ReviewDeskDesktop
DefaultGroupName=ReviewDesk Desktop
DisableProgramGroupPage=yes
AllowNoIcons=yes
OutputDir=..\..\安装包
OutputBaseFilename=ReviewDeskDesktop-{#AppVersion}-Setup-win-x64
SetupIconFile=..\..\..\前端功能\resources\reviewdesk.ico
UninstallDisplayIcon={app}\ReviewDeskDesktop.exe
Compression=lzma2/fast
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
CloseApplications=no
LicenseFile=..\..\LICENSE

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"; Flags: unchecked

[Files]
Source: "{#BundleDir}\ReviewDeskDesktop.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#BundleDir}\_internal\*"; DestDir: "{app}\_internal"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#BundleDir}\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#BundleDir}\使用说明.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#BundleDir}\THIRD_PARTY_NOTICES.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\ReviewDesk Desktop"; Filename: "{app}\ReviewDeskDesktop.exe"
Name: "{autodesktop}\ReviewDesk Desktop"; Filename: "{app}\ReviewDeskDesktop.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\ReviewDeskDesktop.exe"; Description: "Launch ReviewDesk Desktop"; Flags: nowait postinstall skipifsilent
