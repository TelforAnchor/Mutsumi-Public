$ErrorActionPreference = "Stop"
$voiceDir = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot "..\data\GPT-SoVITS-v5"))
$python = Join-Path $voiceDir "runtime\Scripts\python.exe"
$config = "GPT_SoVITS/configs/mutsumi_v5.yaml"
if (-not (Test-Path -LiteralPath $python)) {
    throw "V5 runtime is missing."
}
$env:PYTHONIOENCODING = "utf-8"
$env:PATH = (Join-Path $voiceDir "..\GPT-SoVITS\runtime") + ";" + $env:PATH
Set-Location -LiteralPath $voiceDir
& $python "api_v2.py" -a "127.0.0.1" -p "9881" -c $config
exit $LASTEXITCODE
