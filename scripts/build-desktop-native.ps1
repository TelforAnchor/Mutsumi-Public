$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$locator = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
$vs = & $locator -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (!$vs) {throw 'Install the Visual Studio C++ desktop build tools first.'}
$tools = (Get-ChildItem (Join-Path $vs 'VC\Tools\MSVC') -Directory | Sort-Object Name -Descending | Select-Object -First 1).FullName
$sdk = Join-Path ${env:ProgramFiles(x86)} 'Windows Kits\10'
$ver = (Get-ChildItem (Join-Path $sdk 'Lib') -Directory | Sort-Object Name -Descending | Select-Object -First 1).Name
$out = Join-Path $root 'app\desktop\bin'
$build = Join-Path $root 'build\desktop'
New-Item -ItemType Directory -Force $out,$build | Out-Null
$env:INCLUDE = "$tools\include;$sdk\Include\$ver\ucrt;$sdk\Include\$ver\um;$sdk\Include\$ver\shared"
$env:LIB = "$tools\lib\x64;$sdk\Lib\$ver\um\x64;$sdk\Lib\$ver\ucrt\x64"
Push-Location $build
try {
    & "$tools\bin\Hostx64\x64\cl.exe" /nologo /std:c++17 /O2 /MT /EHsc /LD (Join-Path $root 'native\desktop\render_pass.cpp') /link "/OUT:$out\pet_render_hd.dll" opengl32.lib user32.lib
    if ($LASTEXITCODE -ne 0) {throw "Native render build failed: $LASTEXITCODE"}
} finally { Pop-Location }
