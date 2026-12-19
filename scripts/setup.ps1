# Create the virtual environment and install dependencies.
#   powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
param(
    [string]$Python = "python",
    [switch]$Dev,
    [string]$IndexUrl = "https://pypi.tuna.tsinghua.edu.cn/simple"
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root
if (-not (Test-Path -LiteralPath "app/admin/static/index.html")) {
    if (!(Get-Command npm.cmd -ErrorAction SilentlyContinue)) { throw "Install Node.js 22 LTS with npm first." }
    & (Join-Path $PSScriptRoot "build-web.ps1")
}

# Some restricted/sandboxed environments refuse writes to the system temp dir,
# and refuse writes into directories created with mode 0o700 (which is what
# tempfile.mkdtemp and pytest's tmp_path do). Both break ensurepip/pip/pytest.
# The lines below fix that: a project-local scratch dir, plus a self-disabling
# startup shim that is a no-op on a normal machine.
$tmp = Join-Path $root "var\tmp"
New-Item -ItemType Directory -Force -Path $tmp | Out-Null
$env:TEMP = $tmp
$env:TMP = $tmp
$env:TMPDIR = $tmp
$env:PYTHONPATH = Join-Path $root "scripts\devtemp"

if (-not (Test-Path -LiteralPath ".venv")) {
    Write-Host "==> creating .venv"
    # --without-pip: venv installs pip by running `python -Im ensurepip`
    # (isolated mode), which ignores PYTHONPATH and therefore our temp shim.
    # We bootstrap pip ourselves two lines down instead.
    & $Python -m venv .venv --without-pip
}

$venvPython = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $venvPython)) { throw "venv python not found: $venvPython" }

& $venvPython -c "import importlib.util,sys; sys.exit(0 if importlib.util.find_spec('pip') else 1)"
$hasPip = ($LASTEXITCODE -eq 0)
if (-not $hasPip) {
    Write-Host "==> bootstrapping pip"
    & $venvPython -m ensurepip --upgrade --default-pip
    if ($LASTEXITCODE -ne 0) {
        Write-Host "==> ensurepip failed, falling back to system pip"
        & $Python -m pip install --python $venvPython --index-url $IndexUrl --upgrade pip
    }
}

# Deliberately NOT running `pip install --upgrade pip` here: it is an extra
# network round trip that can hang on a slow or filtered connection, and it is
# not needed for the project to work. Upgrade pip manually if you want to.

# Also deliberately `-r requirements.txt` and NOT `pip install -e .`:
# PEP 517 build isolation spawns a nested pip environment that hangs in
# restricted/sandboxed setups. The app is a plain package at the repo root and
# runs straight from source, so no install step is needed.
Write-Host "==> installing runtime dependencies"
& $venvPython -m pip install --index-url $IndexUrl --no-cache-dir --progress-bar off --disable-pip-version-check -r requirements.txt
if ($LASTEXITCODE -ne 0) { throw "dependency installation failed" }

if ($Dev) {
    Write-Host "==> installing dev dependencies"
    & $venvPython -m pip install --index-url $IndexUrl --no-cache-dir --progress-bar off --disable-pip-version-check -r requirements-dev.txt
    if ($LASTEXITCODE -ne 0) { throw "dev dependency installation failed" }
}

if (-not (Test-Path -LiteralPath ".env")) {
    Write-Host "==> creating .env from .env.example  (EDIT IT: API key + allowed users)"
    Copy-Item ".env.example" ".env"
}

Write-Host ""
Write-Host "Done. Next:"
Write-Host "  1. scripts\start.bat"
Write-Host "  2. Set up your account and API keys in the local admin panel."
