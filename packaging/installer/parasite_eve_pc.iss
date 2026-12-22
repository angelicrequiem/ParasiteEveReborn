; Parasite Eve PC (AI Voiced Edition) - Inno Setup 6 Installer Script
; Bundles:
;   - Custom parasite-eve-pc.exe (PE Enhancements + PE Voices + CLUT-aware HD hook + cutscene opts + FPS toggle)
;   - Parasite Eve (USA) Disc 1 & Disc 2 images (auto-configured on install)
;   - Full Gemini 3.8 Scene-Directed AI Voice Pack (pe1-ai-gemini.pevoice, 2,233 clips)
;   - HD Upscaled Backgrounds Pack (8,194 textures, pre-enabled)
;   - HD TIM & 3D Model Textures Pack (184 exact CLUT+XXH3 textures, auto-detected)
;   - HD CGI-Upscaled FMV Cutscenes (all 47 movies, realesrgan-x4plus 60/40 blend, 640x480)
;   - Optional ReShade Cinematic / CRT / Clean-Sharp presets (shaders\)
;   - Custom mitochondria DNA icon & dark NYC winter wizard artwork
;   - Portable self-contained layout (portable.txt + userdata\)

#define AppName "Parasite Eve PC (AI Voiced Edition)"
#define AppShortName "Parasite Eve PC"
#define AppVersion "1.2.0"
#define AppPublisher "Parasite Eve PC + PE Voices (Gemini 3.8)"
#define AppExeName "parasite-eve-pc.exe"
#define StageDir "C:\Users\angel\.gemini\antigravity\scratch\pe-installer\stage"
#define AssetsDir "C:\Users\angel\.gemini\antigravity\scratch\pe-installer\assets"

[Setup]
AppId={{8D6E4A21-7C19-4E8B-9F53-2A1B6E94C301}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#AppPublisher}
DefaultDirName={localappdata}\Games\{#AppShortName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=C:\Users\angel\.gemini\antigravity\scratch\pe-installer
OutputBaseFilename=ParasiteEve-PC-Voiced-Setup
WizardStyle=modern
SetupIconFile={#AssetsDir}\parasite_eve.ico
WizardImageFile={#AssetsDir}\wizard_large_2x.bmp
WizardSmallImageFile={#AssetsDir}\wizard_small_2x.bmp
WizardImageStretch=yes
Compression=lzma2/fast
SolidCompression=no
LZMAUseSeparateProcess=yes
LZMANumBlockThreads=4
DiskSpanning=no
UninstallDisplayIcon={app}\parasite_eve.ico
UninstallDisplayName={#AppName}

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Types]
Name: "full"; Description: "Full installation (Game + Discs + Gemini 3.8 AI Voices + HD Backgrounds)"
Name: "compact"; Description: "Core installation (Game + Discs only)"
Name: "custom"; Description: "Custom installation"; Flags: iscustom

[Components]
Name: "core"; Description: "Parasite Eve PC + PE Enhancements + Disc 1 & Disc 2"; Types: full compact custom; Flags: fixed
Name: "voices"; Description: "Gemini 3.8 Full Scene-Directed AI Voice Pack (2,233 clips, 262 MB)"; Types: full custom
Name: "hd"; Description: "HD Upscaled Backgrounds Pack (8,194 textures, 325 MB)"; Types: full custom
Name: "hd_textures"; Description: "HD UI/TIM & 3D Model Textures Pack (184 textures, auto-detected)"; Types: full custom
Name: "fmv"; Description: "HD CGI-Upscaled FMV Cutscenes (all 47 movies, 640x480, 460 MB)"; Types: full custom
Name: "shaders"; Description: "Optional ReShade Presets (Cinematic, CRT-Soft, Clean-Sharp)"; Types: full custom

[Tasks]
Name: "desktopicon"; Description: "Create a &Desktop shortcut"; GroupDescription: "Additional shortcuts:"
Name: "startmenu"; Description: "Create a &Start Menu shortcut"; GroupDescription: "Additional shortcuts:"

[Dirs]
Name: "{app}\discs"
Name: "{app}\voices"
Name: "{app}\userdata"
Name: "{app}\userdata\memory-cards"
Name: "{app}\userdata\mods"

[Files]
; Core executable, icon, portable marker, docs, licenses, language folder, and discs
Source: "{#StageDir}\parasite-eve-pc.exe"; DestDir: "{app}"; Components: core; Flags: ignoreversion
Source: "{#AssetsDir}\parasite_eve.ico"; DestDir: "{app}"; Components: core; Flags: ignoreversion
Source: "{#StageDir}\portable.txt"; DestDir: "{app}"; Components: core; Flags: ignoreversion
Source: "{#StageDir}\README.md"; DestDir: "{app}"; Components: core; Flags: ignoreversion
Source: "{#StageDir}\CHANGELOG.md"; DestDir: "{app}"; Components: core; Flags: ignoreversion
Source: "{#StageDir}\LICENSE.md"; DestDir: "{app}"; Components: core; Flags: ignoreversion
Source: "{#StageDir}\THIRD_PARTY_NOTICES.md"; DestDir: "{app}"; Components: core; Flags: ignoreversion
Source: "{#StageDir}\source-commit.txt"; DestDir: "{app}"; Components: core; Flags: ignoreversion
Source: "{#StageDir}\recomplauncher.json"; DestDir: "{app}"; Components: core; Flags: ignoreversion
Source: "{#StageDir}\docs\*"; DestDir: "{app}\docs"; Components: core; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#StageDir}\lang\*"; DestDir: "{app}\lang"; Components: core; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#StageDir}\licenses\*"; DestDir: "{app}\licenses"; Components: core; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#StageDir}\discs\*"; DestDir: "{app}\discs"; Components: core; Flags: ignoreversion
Source: "{#StageDir}\userdata\pe_calls\*"; DestDir: "{app}\userdata\pe_calls"; Components: core; Flags: ignoreversion recursesubdirs createallsubdirs
; Preserve existing user mod preferences on upgrade/reinstall
Source: "{#StageDir}\userdata\pe_mods.ini"; DestDir: "{app}\userdata"; Components: core; Flags: onlyifdoesntexist

; Gemini 3.8 AI Voice Pack (store without re-compressing already-zipped .pevoice)
Source: "{#StageDir}\voices\pe1-ai-gemini.pevoice"; DestDir: "{app}\voices"; Components: voices; Flags: ignoreversion nocompression

; HD Upscaled Backgrounds Pack (pre-compressed WebP/PNG assets)
Source: "{#StageDir}\userdata\mods\upscale\*"; DestDir: "{app}\userdata\mods\upscale"; Components: hd; Flags: ignoreversion recursesubdirs createallsubdirs nocompression

; HD UI/TIM & 3D Model Textures Pack (auto-detected by parasite-eve-pc.exe in mods\hd_textures\)
Source: "{#StageDir}\mods\hd_textures\*"; DestDir: "{app}\mods\hd_textures"; Components: hd_textures; Flags: ignoreversion recursesubdirs createallsubdirs nocompression

; HD CGI-Upscaled FMV Cutscenes (auto-detected by parasite-eve-pc.exe in fmv_hd\)
Source: "C:\Users\angel\.gemini\antigravity\scratch\pe-fmv-hd-cgi\*"; DestDir: "{app}\fmv_hd"; Components: fmv; Flags: ignoreversion recursesubdirs createallsubdirs nocompression; Excludes: ".done"

; Optional ReShade post-processing presets
Source: "{#StageDir}\shaders\*"; DestDir: "{app}\shaders"; Components: shaders; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}\{#AppShortName}"; Filename: "{app}\{#AppExeName}"; WorkingDir: "{app}"; IconFilename: "{app}\parasite_eve.ico"; Tasks: startmenu
Name: "{autoprograms}\{#AppName}\Uninstall {#AppShortName}"; Filename: "{uninstallexe}"; Tasks: startmenu
Name: "{autodesktop}\{#AppShortName}"; Filename: "{app}\{#AppExeName}"; WorkingDir: "{app}"; IconFilename: "{app}\parasite_eve.ico"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExeName}"; WorkingDir: "{app}"; Description: "Launch {#AppName}"; Flags: nowait postinstall skipifsilent

[Code]
function EscapeTomlString(const S: String): String;
begin
  Result := S;
  StringChangeEx(Result, '\', '\\', True);
  StringChangeEx(Result, '"', '\"', True);
end;

procedure WritePortableConfig();
var
  UserDataDir, TomlPath, VoiceSelPath: String;
  Disc1Path, Disc2Path, HdEnabled, NL, Content: String;
begin
  UserDataDir := ExpandConstant('{app}\userdata');
  ForceDirectories(UserDataDir);
  NL := Chr(13) + Chr(10);

  if WizardIsComponentSelected('voices') then
  begin
    VoiceSelPath := UserDataDir + '\pe_voices_selection.txt';
    if not FileExists(VoiceSelPath) then
      SaveStringToFile(VoiceSelPath, 'pe1-ai-gemini', False);
  end;

  TomlPath := UserDataDir + '\parasite-eve.toml';
  if not FileExists(TomlPath) then
  begin
    Disc1Path := EscapeTomlString(ExpandConstant('{app}\discs\Parasite Eve (USA) (Disc 1).bin'));
    Disc2Path := EscapeTomlString(ExpandConstant('{app}\discs\Parasite Eve (USA) (Disc 2).bin'));
    if WizardIsComponentSelected('hd') then
      HdEnabled := 'true'
    else
      HdEnabled := 'false';

    Content :=
      Chr(35) + ' Parasite Eve desktop preferences (auto-configured by installer)' + NL +
      '[graphics]' + NL +
      'internal_resolution = 2' + NL +
      'fullscreen = false' + NL +
      'square_pixels = false' + NL +
      'disable_dithering = false' + NL +
      'geometry_correction = true' + NL +
      'frame_interpolation = true' + NL +
      'antialiasing = true' + NL +
      'model_filtering = true' + NL +
      'widescreen = true' + NL +
      'dynamic_lighting = true' + NL +
      'effect_geometry_correction = false' + NL +
      'vsync = 0' + NL + NL +
      '[audio]' + NL +
      'volume = 100' + NL + NL +
      '[game]' + NL +
      'speed = 2' + NL +
      'speed_toggle = false' + NL + NL +
      '[controls]' + NL +
      'field_run_threshold = 85' + NL + NL +
      '[discs]' + NL +
      'disc1 = "' + Disc1Path + '"' + NL +
      'disc2 = "' + Disc2Path + '"' + NL + NL +
      '[mods]' + NL +
      'hd_backgrounds = ' + HdEnabled + NL + NL +
      '[interface]' + NL +
      'show_fps = 0' + NL;

    SaveStringToFile(TomlPath, Content, False);
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
    WritePortableConfig();
end;
