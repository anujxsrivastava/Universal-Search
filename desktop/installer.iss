[Setup]
AppId=UniversalSearch.Local
AppName=Universal Search
AppVersion=1.0.0-rc.1
DefaultDirName={localappdata}\Programs\UniversalSearch
DefaultGroupName=Universal Search
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=UniversalSearch-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\UniversalSearch.exe
[Files]
Source: "..\dist\UniversalSearch\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs
[Icons]
Name: "{group}\Universal Search"; Filename: "{app}\UniversalSearch.exe"
Name: "{group}\Universal Search (background)"; Filename: "{app}\UniversalSearch.exe"; Parameters: "--background"
Name: "{group}\Universal Search (low resource)"; Filename: "{app}\UniversalSearch.exe"; Parameters: "--low-resource"
[Run]
Filename: "{app}\UniversalSearch.exe"; Description: "Open Universal Search"; Flags: nowait postinstall skipifsilent
