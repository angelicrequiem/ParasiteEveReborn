<#
.SYNOPSIS
  Build and install the full Parasite Eve AI Voice Pack (all ~1,750 character dialogue lines + ~320 Phone Calls).
  Resumes automatically if interrupted (only regenerates changed lines).
#>
param(
    [string]$Disc1 = "H:\LaunchBox\Games\Sony Playstation\Parasite Eve (USA) (Disc 1).cue",
    [string]$Disc2 = "H:\LaunchBox\Games\Sony Playstation\Parasite Eve (USA) (Disc 2).cue",
    [string]$Backend = "kokoro",
    [ValidateSet("adpcm", "pcm16")]
    [string]$Codec = "pcm16",
    [string]$ModelDir = "C:\Users\angel\.gemini\antigravity\scratch\pe-voice-pack\models\kokoro",
    [string]$OutDir = "C:\Users\angel\.gemini\antigravity\scratch\pe-voice-pack\full-out",
    [string]$InstallTo = "C:\Recomp Library\parasite-eve-pc\voices",
    [int]$Limit = 0
)

$ErrorActionPreference = "Stop"
$Builder = Join-Path $PSScriptRoot "build_pack.py"

$ArgsList = @(
    $Builder,
    "--disc", $Disc1, $Disc2,
    "--backend", $Backend,
    "--codec", $Codec,
    "--format", "zip",
    "--out", $OutDir,
    "--install-to", $InstallTo
)
if ($Backend -eq "kokoro" -and (Test-Path $ModelDir)) {
    $ArgsList += @("--model-dir", $ModelDir)
}
if ($Limit -gt 0) {
    $ArgsList += @("--limit", "$Limit")
}

Write-Host "Building Parasite Eve AI Voice Pack ($Backend / $Codec)..." -ForegroundColor Cyan
& python @ArgsList
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
Write-Host "`nDone! Launch parasite-eve-pc.exe and open F1 -> PE Enhancements -> Voices." -ForegroundColor Green
