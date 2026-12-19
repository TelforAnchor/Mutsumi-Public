$ErrorActionPreference = 'Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)
$desktopPython = Join-Path $PWD '.venv-desktop/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $desktopPython)) {
    & .venv/Scripts/python.exe -m venv --without-pip .venv-desktop
    if ($LASTEXITCODE -ne 0) { throw 'Could not create desktop environment' }
}
& .venv/Scripts/python.exe -m pip --python $desktopPython install --index-url https://pypi.tuna.tsinghua.edu.cn/simple --disable-pip-version-check -r requirements-desktop.txt
if ($LASTEXITCODE -ne 0) { throw 'Desktop dependencies failed to install' }
if (!(Test-Path -LiteralPath 'app/desktop/bin/pet_render_hd.dll')) { & (Join-Path $PSScriptRoot 'build-desktop-native.ps1') }
Write-Host 'Desktop ready. Start the bot normally, or use the Live2D page.'
