# Build Twitch TTS: frontend -> PyInstaller onedir -> models next to exe.
# Normal build keeps runtime files in dist\TwitchTTS (config, data, logs, models)
# by moving them aside before PyInstaller and putting them back after.
# -Clean builds a shareable copy into dist_clean\TwitchTTS without config.json,
# users.json, data\ (tokens, DB, cloud keys) and logs\.
param([switch]$Clean)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    Write-Host "Creating .venv (Python 3.12)..."
    python -m venv .venv
    & .\.venv\Scripts\python.exe -m pip install --upgrade pip
}
Write-Host "Installing/checking Python dependencies..."
& .\.venv\Scripts\python.exe -m pip install -q -r requirements-dev.txt
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }

# Conda-based Python keeps runtime DLLs (ffi.dll, libssl, sqlite3, ...) in
# <base>\Library\bin; PyInstaller needs them on PATH to bundle the build.
$basePython = (& .\.venv\Scripts\python.exe -c "import sys; print(sys.base_prefix)").Trim()
foreach ($candidate in @((Join-Path $basePython "Library\bin"), (Join-Path $basePython "DLLs"), $basePython)) {
    if ((Test-Path $candidate) -and ($env:PATH -notlike "*$candidate*")) {
        $env:PATH = "$candidate;$env:PATH"
    }
}

Write-Host "Building frontend panel..."
Push-Location frontend
if (-not (Test-Path "node_modules")) { npm install --no-audit --no-fund }
if ($LASTEXITCODE -ne 0) { throw "npm install failed" }
npm run build
if ($LASTEXITCODE -ne 0) { throw "frontend build failed" }
Pop-Location

# A running exe locks its files and its runtime data must not be moved while it writes.
Get-Process -Name "TwitchTTS" -ErrorAction SilentlyContinue | ForEach-Object {
    Write-Host "Stopping running TwitchTTS (PID $($_.Id))..."
    Stop-Process -Id $_.Id -Force -ErrorAction SilentlyContinue
}
Start-Sleep -Milliseconds 500

$distRoot = if ($Clean) { "dist_clean" } else { "dist" }
$dist = Join-Path $root "$distRoot\TwitchTTS"
$backup = Join-Path $root ".tmp\dist-runtime-backup"
$runtimeItems = @("config.json", "users.json", "data", "logs", "models")

if (-not $Clean) {
    if (Test-Path $backup) { Remove-Item -Recurse -Force $backup }
    if (Test-Path $dist) {
        New-Item -ItemType Directory -Force -Path $backup | Out-Null
        foreach ($item in $runtimeItems) {
            $src = Join-Path $dist $item
            if (Test-Path $src) { Move-Item -Force $src (Join-Path $backup $item) }
        }
    }
}

function Restore-DistRuntime {
    if ($Clean) { return }
    if (-not (Test-Path $backup)) { return }
    if (-not (Test-Path $dist)) { New-Item -ItemType Directory -Force -Path $dist | Out-Null }
    foreach ($item in $runtimeItems) {
        $src = Join-Path $backup $item
        if (Test-Path $src) {
            $dst = Join-Path $dist $item
            if (Test-Path $dst) { Remove-Item -Recurse -Force $dst }
            Move-Item -Force $src $dst
        }
    }
    Remove-Item -Recurse -Force $backup -ErrorAction SilentlyContinue
}

Write-Host "Building exe (PyInstaller)..."
try {
    $pyiArgs = @("--noconfirm", "--clean")
    if ($Clean) { $pyiArgs += @("--distpath", (Join-Path $root $distRoot)) }
    $pyiArgs += "tts_app.spec"
    & .\.venv\Scripts\python.exe -m PyInstaller @pyiArgs
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed" }
} catch {
    Restore-DistRuntime
    throw
}

if (-not (Test-Path $dist)) { throw "Build output not found: $dist" }
Restore-DistRuntime

# Models are not embedded into exe: copy once if missing (~680 MB).
# Clean builds for release never include models (see tools/release.py and install_models.ps1).
if (-not $Clean) {
    $modelsDst = Join-Path $dist "models"
    if (-not (Test-Path $modelsDst)) {
        Write-Host "Copying TTS models next to exe..."
        Copy-Item -Recurse -Force (Join-Path $root "models") $modelsDst
    }
}

if ($Clean) {
    Write-Host ""
    Write-Host "Clean build (no config.json / users.json / data / logs / models): $dist\TwitchTTS.exe"
    Write-Host "Release archive without models: tools\release.py --build"
} else {
    # First build on a clean machine: copy local settings and tokens from the repo.
    foreach ($file in @("config.json", "users.json")) {
        $dst = Join-Path $dist $file
        $src = Join-Path $root $file
        if (-not (Test-Path $dst) -and (Test-Path $src)) { Copy-Item -Force $src $dst }
    }
    $dataDst = Join-Path $dist "data"
    if (-not (Test-Path $dataDst)) { New-Item -ItemType Directory -Force -Path $dataDst | Out-Null }
    foreach ($file in @("tokens.json", "cloud_tts.json", "fish_voices.json", "cloud_voices.json")) {
        $dst = Join-Path $dataDst $file
        $src = Join-Path $root "data\$file"
        if (-not (Test-Path $dst) -and (Test-Path $src)) { Copy-Item -Force $src $dst }
    }
    Write-Host ""
    Write-Host "Done: $dist\TwitchTTS.exe"
    Write-Host "Note: this folder contains runtime secrets (config.json, data\). Do not share it as is;"
    Write-Host "      use .\build.ps1 -Clean for a shareable build in dist_clean\TwitchTTS."
}
