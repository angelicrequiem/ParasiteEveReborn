<#
.SYNOPSIS
    Compiles the standalone ParasiteEveReborn_Setup.exe WPF Web Installer (no disc images bundled).
#>
[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Root = Split-Path -Parent (Split-Path -Parent $Here)
$Src  = Join-Path $Here "ParasiteEveRebornSetup.cs"
$Icon = Join-Path $Root "packaging\windows\parasite_eve.ico"
$Art  = "C:\Users\angel\.gemini\antigravity\scratch\pe-installer\assets\wizard_large_2x.bmp"
$OutDir = "C:\Users\angel\.gemini\antigravity\scratch\pe-installer"
$OutExe = Join-Path $OutDir "ParasiteEveReborn_Setup.exe"

New-Item -ItemType Directory -Force $OutDir | Out-Null

$FxDir  = "C:\Windows\Microsoft.NET\Framework64\v4.0.30319"
$Csc    = Join-Path $FxDir "csc.exe"
$WpfDir = Join-Path $FxDir "WPF"
if (-not (Test-Path $Csc)) { throw ".NET Framework csc.exe not found at $Csc" }

$argsList = @(
    "/nologo",
    "/target:winexe",
    "/optimize+",
    "/out:$OutExe",
    "/reference:$WpfDir\PresentationFramework.dll",
    "/reference:$WpfDir\PresentationCore.dll",
    "/reference:$WpfDir\WindowsBase.dll",
    "/reference:$FxDir\System.Xaml.dll",
    "/reference:$FxDir\System.Windows.Forms.dll",
    "/reference:$FxDir\System.IO.Compression.dll",
    "/reference:$FxDir\System.IO.Compression.FileSystem.dll",
    "/reference:$FxDir\Microsoft.CSharp.dll",
    "/resource:$Icon,parasite_eve.ico",
    "/win32icon:$Icon"
)
if (Test-Path $Art) { $argsList += "/resource:$Art,sidebar.bmp" }
$argsList += $Src

Write-Host "Compiling ParasiteEveReborn_Setup.exe..." -ForegroundColor Cyan
& $Csc @argsList
if ($LASTEXITCODE -ne 0) { throw "Compilation failed (exit $LASTEXITCODE)" }

$sizeMB = [math]::Round((Get-Item $OutExe).Length / 1MB, 2)
Write-Host "Built: $OutExe ($sizeMB MB)" -ForegroundColor Green
