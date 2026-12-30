<#
.SYNOPSIS
  Build and run The Prompt That Ate the Project in a Docker container (Windows).

.PARAMETER Port
  Host port to publish (default 8000). The container always listens on 8000.
.PARAMETER Tag
  Image tag (default promptsim:latest).
.PARAMETER Mount
  Bind-mount .\dialogs into the container so stories prepared or published from
  the UI persist on the host (otherwise the image's baked-in copy is used).
.PARAMETER Detach
  Run in the background (docker run -d) instead of attached with logs.
.PARAMETER NoBuild
  Skip docker build and run the existing image.
.PARAMETER NoBrowser
  Do not open the browser automatically.

.EXAMPLE
  .\run-docker.ps1
  .\run-docker.ps1 -Mount -Port 9000 -Detach
#>
[CmdletBinding()]
param(
    [int]$Port = 8000,
    [string]$Tag = "promptsim:latest",
    [switch]$Mount,
    [switch]$Detach,
    [switch]$NoBuild,
    [switch]$NoBrowser
)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$name = "promptsim"

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) { throw "docker was not found on PATH." }

if (-not $NoBuild) {
    Write-Host "Building image $Tag..." -ForegroundColor Cyan
    docker build -t $Tag .
    if ($LASTEXITCODE -ne 0) { throw "docker build failed." }
}

$existing = docker ps -aq --filter "name=^/$name$"
if ($existing) {
    Write-Host "Removing existing container $name..." -ForegroundColor DarkGray
    docker rm -f $name | Out-Null
}

$args = @("run", "--name", $name, "-p", "$Port`:8000")
if ($Mount) {
    $dialogs = (Resolve-Path ".\dialogs").Path
    $args += @("-v", "$dialogs`:/app/dialogs")
}
if ($Detach) { $args += "-d" } else { $args += @("--rm", "-it") }
$args += $Tag

$url = "http://127.0.0.1:$Port/"
Write-Host "Starting container $name at $url" -ForegroundColor Green
if (-not $NoBrowser) {
    Start-Job -ScriptBlock { param($u) Start-Sleep -Seconds 3; Start-Process $u } -ArgumentList $url | Out-Null
}
docker @args
if ($Detach) {
    Write-Host "Container running in the background. Logs: docker logs -f $name   Stop: docker rm -f $name" -ForegroundColor Green
}
