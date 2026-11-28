<#
  Builds the portable Windows package: dist\TidalAPO-portable-win64.zip

  Requirements: Windows 10/11 x64, Python 3.12 x64 (py launcher), Internet access
  (PyPI + SourceForge for the pinned libmpv), tar.exe (built into Windows 10/11)
  or 7-Zip for extracting libmpv.

  Usage (from the repository root, in PowerShell):
      powershell -ExecutionPolicy Bypass -File packaging\build_windows.ps1
      powershell -ExecutionPolicy Bypass -File packaging\build_windows.ps1 -SkipTests
#>
param([switch]$SkipTests)
$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)

function Invoke-Checked([string]$Exe, [string[]]$Arguments) {
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Exe $($Arguments -join ' ') failed with exit code $LASTEXITCODE" }
}

if (-not (Test-Path .venv-build)) { Invoke-Checked "py" @("-3.12", "-m", "venv", ".venv-build") }
$py = Join-Path (Get-Location) ".venv-build\Scripts\python.exe"
Invoke-Checked $py @("-m", "pip", "install", "--upgrade", "pip")
Invoke-Checked $py @("-m", "pip", "install", "-r", "requirements-build.txt")
Invoke-Checked $py @("packaging\fetch_libmpv.py")
if (-not $SkipTests) {
    $env:QT_QPA_PLATFORM = "offscreen"
    Invoke-Checked $py @("-m", "pytest", "-q")   # DSP response tests are skipped unless ffmpeg.exe is on PATH
    Remove-Item Env:QT_QPA_PLATFORM
}
Invoke-Checked $py @("-m", "PyInstaller", "packaging\tidalapo.spec", "--noconfirm", "--clean")
Invoke-Checked "dist\TidalAPO\TidalAPO-cli.exe" @("self-test")
if (Test-Path dist\TidalAPO-portable-win64.zip) { Remove-Item dist\TidalAPO-portable-win64.zip }
Compress-Archive -Path dist\TidalAPO -DestinationPath dist\TidalAPO-portable-win64.zip
Write-Host "Done: dist\TidalAPO-portable-win64.zip (run TidalAPO\TidalAPO.exe)"
