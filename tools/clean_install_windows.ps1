# DowFlow clean-install bootstrap (no Docker, no service registration).
# Run from an elevated or normal PowerShell on a fresh Windows machine:
#   powershell -NoProfile -ExecutionPolicy Bypass -File tools/clean_install_windows.ps1
# The script installs missing runtimes through winget, then delegates engine
# installation to dowflow_extension.installer. It never modifies Comet.
param(
    [switch]$VerifyOnly,
    [string]$CometPath = "films\comet"
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

function Have-Command([string]$Name) {
    return [bool](Get-Command $Name -ErrorAction SilentlyContinue)
}

function Refresh-Path {
    $machine = [Environment]::GetEnvironmentVariable("Path", "Machine")
    $user = [Environment]::GetEnvironmentVariable("Path", "User")
    $env:Path = "$machine;$user"
}

function Ensure-WingetPackage([string]$Command, [string]$Id) {
    if (Have-Command $Command) { return }
    if (-not (Have-Command "winget")) {
        throw "$Command manquant et winget indisponible. Installez $Id puis relancez."
    }
    Write-Host "Installation de $Id via winget..." -ForegroundColor Cyan
    & winget install --id $Id --exact --silent --accept-package-agreements --accept-source-agreements
    if ($LASTEXITCODE -ne 0) { throw "winget a échoué pour $Id (code $LASTEXITCODE)" }
    Refresh-Path
}

if ($VerifyOnly) {
    $python = Join-Path $Root ".venv\Scripts\python.exe"
    if (-not (Test-Path $python)) { throw "Environnement .venv absent : lancez le script sans -VerifyOnly." }
    & $python -m dowflow_extension.installer doctor --json
    exit $LASTEXITCODE
}

Ensure-WingetPackage "python" "Python.Python.3.13"
Ensure-WingetPackage "git" "Git.Git"
Ensure-WingetPackage "node" "OpenJS.NodeJS.LTS"
Ensure-WingetPackage "uv" "astral-sh.uv"

if (-not (Have-Command "pnpm")) {
    if (Have-Command "corepack") {
        Write-Host "Activation de pnpm via corepack..." -ForegroundColor Cyan
        & corepack enable
        & corepack prepare pnpm@latest --activate
    } else {
        Write-Host "Corepack absent ; pnpm reste facultatif pour DowFlow." -ForegroundColor Yellow
    }
}

if (-not (Test-Path (Join-Path $Root $CometPath))) {
    throw "Comet existant introuvable dans '$CometPath'. Placez le dépôt Comet existant puis relancez ; le script ne le clone ni ne le modifie pas."
}

$venv = Join-Path $Root ".venv"
$python = Join-Path $venv "Scripts\python.exe"
if (-not (Test-Path $python)) {
    Write-Host "Création de l'environnement Python isolé..." -ForegroundColor Cyan
    & python -m venv $venv
    if ($LASTEXITCODE -ne 0) { throw "création du venv impossible" }
}

& $python -m pip install --upgrade pip
& $python -m pip install -r (Join-Path $Root "requirements.txt")
if ($LASTEXITCODE -ne 0) { throw "installation des dépendances Python impossible" }

& $python -m dowflow_extension.installer install
if ($LASTEXITCODE -ne 0) { throw "installation des moteurs impossible" }

& $python -m dowflow_extension.installer doctor --json
Write-Host "Installation terminée. Démarrez les moteurs avec .venv\Scripts\python.exe -m dowflow_extension.service_manager start puis ouvrez http://127.0.0.1:8090/configure" -ForegroundColor Green
