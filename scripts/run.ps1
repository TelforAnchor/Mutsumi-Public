# Start the bot.
#   powershell -ExecutionPolicy Bypass -File scripts\run.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\run.ps1 -Reload
param(
    [switch]$Reload
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root

# Match setup.ps1: keep scratch space inside the project and load the
# self-disabling temp-dir shim (no-op on a normal machine).
$tmp = Join-Path $root "var\tmp"
New-Item -ItemType Directory -Force -Path $tmp | Out-Null
$env:TEMP = $tmp
$env:TMP = $tmp
$env:TMPDIR = $tmp
$env:PYTHONPATH = Join-Path $root "scripts\devtemp"

$venvPython = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $venvPython)) {
    throw "venv not found. Run scripts\setup.ps1 first."
}

$host_ = if ($env:MUTSUMI_ADMIN_HOST) { $env:MUTSUMI_ADMIN_HOST } else { "127.0.0.1" }
$port = if ($env:MUTSUMI_ADMIN_PORT) { $env:MUTSUMI_ADMIN_PORT } else { "18080" }

$args = @("-m", "uvicorn", "app.main:app", "--host", $host_, "--port", $port)
if ($Reload) { $args += @("--reload") }

Write-Host "==> http://${host_}:${port}/  (admin + api docs at /api/docs)"
& $venvPython @args
