<#
.SYNOPSIS
  Launch The Prompt That Ate the Project locally for testing (Windows).

.DESCRIPTION
  Creates .venv if needed, installs the project in editable mode with dev extras,
  optionally runs the test suites and story validation, then starts the server
  and opens a browser.

.PARAMETER Port
  Port to listen on (default 8000).
.PARAMETER BindHost
  Bind address (default 127.0.0.1). Alias: -Address.
.PARAMETER Tests
  Run pytest, node tests and story validation before starting.
.PARAMETER NoBrowser
  Do not open the browser automatically.
.PARAMETER NoReload
  Disable uvicorn auto-reload.
.PARAMETER ContentDir
  Story directory (default .\dialogs).

.EXAMPLE
  .\run.ps1
  .\run.ps1 -Tests -Port 8765
#>
[CmdletBinding()]
param(
    [int]$Port = 8000,
    [Alias("Address")][string]$BindHost = "127.0.0.1",
    [switch]$Tests,
    [switch]$NoBrowser,
    [switch]$NoReload,
    [string]$ContentDir = ""
)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$venvPython = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPython)) {
    Write-Host "Creating virtual environment (.venv)..." -ForegroundColor Cyan
    $base = Get-Command python -ErrorAction SilentlyContinue
    if (-not $base) { $base = Get-Command py -ErrorAction SilentlyContinue }
    if (-not $base) { throw "Python 3.15+ was not found on PATH." }
    & $base.Source -m venv .venv
}

Write-Host "Installing promptsim (editable, with dev extras)..." -ForegroundColor Cyan
& $venvPython -m pip install --quiet --upgrade pip
& $venvPython -m pip install --quiet -e ".[dev]"

if ($ContentDir) { $env:PROMPTSIM_CONTENT_DIR = (Resolve-Path $ContentDir).Path }
$env:PROMPTSIM_HOST = $BindHost
$env:PROMPTSIM_PORT = "$Port"

if ($Tests) {
    Write-Host "Running pytest..." -ForegroundColor Cyan
    & $venvPython -m pytest -q -p no:warnings
    if ($LASTEXITCODE -ne 0) { throw "pytest failed." }
    if (Get-Command node -ErrorAction SilentlyContinue) {
        Write-Host "Running node tests..." -ForegroundColor Cyan
        node --test tests/js/
        if ($LASTEXITCODE -ne 0) { throw "node tests failed." }
    } else {
        Write-Warning "node not found; skipping browser-module tests."
    }
    Write-Host "Validating stories..." -ForegroundColor Cyan
    & $venvPython -m promptsim.cli validate
    if ($LASTEXITCODE -ne 0) { throw "Story validation failed." }
}

$url = "http://$BindHost`:$Port/"
Write-Host "Starting The Prompt That Ate the Project at $url (Ctrl+C to stop)" -ForegroundColor Green
if (-not $NoBrowser) {
    Start-Job -ScriptBlock { param($u) Start-Sleep -Seconds 2; Start-Process $u } -ArgumentList $url | Out-Null
}
$reload = if ($NoReload) { @() } else { @("--reload", "--reload-dir", "promptsim") }
& $venvPython -m uvicorn promptsim.main:app --host $BindHost --port $Port @reload
