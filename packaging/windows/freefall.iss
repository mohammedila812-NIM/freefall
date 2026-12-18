; Inno Setup script for Freefall Windows installer (per-user install, no UAC prompt)
#ifndef AppVersion
  #define AppVersion "0.3.0"
#endif
#ifndef SourceDir
  #define SourceDir "..\..\dist\Freefall"
#endif

[Setup]
AppId={{8F9C9E3A-7E18-4D9C-8B4A-2A77C51F42B9}
AppName=Freefall
AppVersion={#AppVersion}
AppPublisher=Freefall contributors
AppPublisherURL=https://github.com/walidboulanouar/freefall
DefaultDirName={localappdata}\Programs\Freefall
DefaultGroupName=Freefall
PrivilegesRequired=lowest
DisableProgramGroupPage=yes
LicenseFile=..\..\LICENSE
OutputDir=..\..\dist
OutputBaseFilename=Freefall-windows-x64-setup
SetupIconFile=freefall.ico
UninstallDisplayIcon={app}\Freefall.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Freefall"; Filename: "{app}\Freefall.exe"
Name: "{autodesktop}\Freefall"; Filename: "{app}\Freefall.exe"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueName: "Freefall"; Flags: uninsdeletevalue; ValueType: none

[Run]
Filename: "{app}\Freefall.exe"; Description: "{cm:LaunchProgram,Freefall}"; Flags: nowait postinstall skipifsilent
