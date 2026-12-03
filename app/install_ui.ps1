# chirp UI installer — venv, tray dependencies, autostart, launch.
# Run:  powershell -ExecutionPolicy Bypass -File install_ui.ps1 [-NoAutostart] [-NoStart]
param(
    [switch]$NoAutostart,
    [switch]$NoStart
)

$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$plugin = Split-Path -Parent $here
$venv = Join-Path $here '.venv'
$venvPy = Join-Path $venv 'Scripts\python.exe'
$venvPyw = Join-Path $venv 'Scripts\pythonw.exe'

if (-not (Test-Path $venvPy)) {
    Write-Host "creating venv in $venv"
    $uv = Get-Command uv -ErrorAction SilentlyContinue
    if ($uv) {
        uv venv $venv --python 3.11
        if ($LASTEXITCODE -ne 0) { throw "uv venv failed (exit $LASTEXITCODE)" }
    } else {
        Write-Host "uv not found; falling back to python -m venv"
        python -m venv $venv
        if ($LASTEXITCODE -ne 0) { throw "python -m venv failed (exit $LASTEXITCODE)" }
        & $venvPy -m pip install --upgrade pip
        if ($LASTEXITCODE -ne 0) { throw "pip upgrade failed (exit $LASTEXITCODE)" }
    }
}

Write-Host "installing pystray + pillow + tkinterdnd2 + numpy"
$requirements = @("pystray>=0.19,<1", "pillow>=11,<14", "tkinterdnd2>=0.4,<1", "numpy>=2,<3", "pywebview>=6,<7")
$uv = Get-Command uv -ErrorAction SilentlyContinue
if ($uv) {
    uv pip install --python $venvPy @requirements
    if ($LASTEXITCODE -ne 0) { throw "uv pip install failed (exit $LASTEXITCODE)" }
} else {
    & $venvPy -m pip install @requirements
    if ($LASTEXITCODE -ne 0) { throw "pip install failed (exit $LASTEXITCODE)" }
}

$tray = Join-Path $here 'chirp_tray.py'
$panel = Join-Path $here 'chirp_panel.py'
if (-not (Test-Path $tray) -or -not (Test-Path $panel)) {
    throw "chirp app files missing next to install_ui.ps1"
}

if (-not $NoAutostart) {
    $runKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
    $value = '"' + $venvPyw + '" "' + $tray + '"'
    New-ItemProperty -Path $runKey -Name 'ChirpTray' -Value $value -PropertyType String -Force | Out-Null
    Write-Host "autostart registered (HKCU Run\ChirpTray)"
}

$identity = Join-Path $here 'register_toast_identity.ps1'
if (Test-Path $identity) {
    & $identity
} else {
    Write-Host "warning: register_toast_identity.ps1 missing; toasts will show as Python"
}

if (-not $NoStart) {
    Start-Process -FilePath $venvPyw -ArgumentList ('"' + $tray + '"') -WindowStyle Hidden
    Write-Host "tray started"
}

Write-Host "panel: $panel"
Write-Host "settings: $(Join-Path $plugin 'settings.json')"
