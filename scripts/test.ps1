# Run lint + tests with the same environment setup as setup.ps1 / run.ps1.
#   powershell -ExecutionPolicy Bypass -File scripts\test.ps1
param(
    [switch]$Fix,
    [string]$Filter = ""
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root

$tmp = Join-Path $root "var\tmp"
New-Item -ItemType Directory -Force -Path $tmp | Out-Null
$env:TEMP = $tmp
$env:TMP = $tmp
$env:TMPDIR = $tmp
$env:PYTHONPATH = Join-Path $root "scripts\devtemp"

$venvPython = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $venvPython)) {
    throw "venv not found. Run scripts\setup.ps1 -Dev first."
}

Write-Host "==> ruff"
if ($Fix) {
    & $venvPython -m ruff check app tests --fix
} else {
    & $venvPython -m ruff check app tests --output-format concise
}
$ruffExit = $LASTEXITCODE

Write-Host ""
Write-Host "==> pytest"
if ($Filter) {
    & $venvPython -m pytest -q --no-header -k $Filter
} else {
    & $venvPython -m pytest -q --no-header
}
$pytestExit = $LASTEXITCODE

if ($ruffExit -ne 0 -or $pytestExit -ne 0) { exit 1 }
Write-Host ""
Write-Host "all checks passed"
