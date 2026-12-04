<#
  Creates "TidalAPO" shortcuts on the Desktop and in the Start menu (with the TidalAPO icon).

  Source checkout (default): the shortcut runs .venv\Scripts\pythonw.exe -m tidalapo, so it
  always starts the current code, without a console window.
  Portable build: pass -Exe "C:\path\to\TidalAPO\TidalAPO.exe".

      powershell -ExecutionPolicy Bypass -File packaging\create_shortcuts.ps1
      powershell -ExecutionPolicy Bypass -File packaging\create_shortcuts.ps1 -Exe D:\Apps\TidalAPO\TidalAPO.exe
      powershell -ExecutionPolicy Bypass -File packaging\create_shortcuts.ps1 -Remove

  Only the two .lnk files are written (or removed); nothing else on the system is changed. Each gets
  TidalAPO's AppUserModelID so it shares one taskbar button with the running app.
#>
param([string]$Exe = "", [switch]$NoDesktop, [switch]$Remove)
$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot
$icon = Join-Path $repo "packaging\tidalapo.ico"
$places = @()
if (-not $NoDesktop) { $places += [Environment]::GetFolderPath("Desktop") }
$places += Join-Path ([Environment]::GetFolderPath("Programs")) ""

if ($Remove) {
    foreach ($p in $places) {
        $lnk = Join-Path $p "TidalAPO.lnk"
        if (Test-Path $lnk) { Remove-Item $lnk; Write-Host "removed $lnk" }
    }
    return
}

if ($Exe) {
    $target = (Resolve-Path $Exe).Path
    $arguments = ""
    $workdir = Split-Path -Parent $target
    if (-not (Test-Path $icon)) { $icon = $target }
} else {
    $target = Join-Path $repo ".venv\Scripts\pythonw.exe"
    if (-not (Test-Path $target)) { throw "No virtual environment at $repo\.venv - set it up first (see README)." }
    $arguments = "-m tidalapo"
    $workdir = $repo
    if (-not (Test-Path $icon)) {
        & (Join-Path $repo ".venv\Scripts\python.exe") (Join-Path $repo "packaging\make_icon.py")
    }
}

$shell = New-Object -ComObject WScript.Shell
foreach ($p in $places) {
    $lnk = Join-Path $p "TidalAPO.lnk"
    $s = $shell.CreateShortcut($lnk)
    $s.TargetPath = $target
    $s.Arguments = $arguments
    $s.WorkingDirectory = $workdir
    $s.IconLocation = "$icon,0"
    $s.Description = "TidalAPO - WASAPI exclusive music player with Equalizer APO presets"
    $s.Save()
    Write-Host "created $lnk"
    # Same AppUserModelID as the running window (TidalAPO.Player): a pinned shortcut and the open app then
    # share ONE taskbar button instead of two.
    if ($Exe) {
        Start-Process -FilePath $target -ArgumentList @("--stamp-shortcut", "`"$lnk`"") -Wait -WindowStyle Hidden
    } else {
        Push-Location $repo
        try { & (Join-Path $repo ".venv\Scripts\python.exe") -m tidalapo --stamp-shortcut $lnk } finally { Pop-Location }
    }
}
