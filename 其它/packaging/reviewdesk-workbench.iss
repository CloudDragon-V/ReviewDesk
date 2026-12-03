#define MyAppName "ReviewDesk Reading"
#ifndef MyAppVersion
#define MyAppVersion "0.6.3"
#endif
#ifndef BundleDir
#define BundleDir "..\运行文件\v063"
#endif
#ifdef VerificationBuild
  #undef MyAppName
  #define MyAppName "ReviewDesk Reading Verification"
#endif
[Setup]
#ifdef VerificationBuild
AppId={{29B78AD1-518F-46DA-99B4-BA77057115EE}
#else
AppId={{A3C99F8B-48EE-4C35-8C32-5F773401F8E7}
#endif
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher=ReviewDesk Project
#ifdef VerificationBuild
DefaultDirName={localappdata}\Programs\ReviewDeskReadingVerification
DefaultGroupName=ReviewDesk Reading Verification
#else
DefaultDirName={localappdata}\Programs\ReviewDeskReading
DefaultGroupName=ReviewDesk Reading
#endif
DisableProgramGroupPage=yes
AllowNoIcons=yes
#ifdef VerificationBuild
OutputDir=..\verification
OutputBaseFilename=ReviewDeskReading-{#MyAppVersion}-Verification-Setup
#else
OutputDir=..\安装包
OutputBaseFilename=ReviewDeskReading-{#MyAppVersion}-Setup-win-x64
#endif
SetupIconFile=..\..\前端功能\resources\reviewdesk.ico
UninstallDisplayIcon={app}\ReviewDeskReading.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
#ifdef VerificationBuild
CloseApplications=no
#else
CloseApplications=yes
#endif
LicenseFile=..\LICENSE

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

#ifndef VerificationBuild
[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"; Flags: unchecked
#endif

[Files]
Source: "{#BundleDir}\ReviewDeskReading.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#BundleDir}\_internal\*"; DestDir: "{app}\_internal"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#BundleDir}\需求规则目录\*"; DestDir: "{app}\需求规则目录"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#BundleDir}\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#BundleDir}\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#BundleDir}\WORKBENCH_THIRD_PARTY_NOTICES.md"; DestDir: "{app}"; Flags: ignoreversion

#ifndef VerificationBuild
[Icons]
Name: "{group}\ReviewDesk Reading"; Filename: "{app}\ReviewDeskReading.exe"
Name: "{autodesktop}\ReviewDesk Reading"; Filename: "{app}\ReviewDeskReading.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\ReviewDeskReading.exe"; Description: "Launch ReviewDesk Reading"; Flags: nowait postinstall skipifsilent
#endif
