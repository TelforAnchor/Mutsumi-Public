# 启动本地 GPT-SoVITS api_v2（自备音色）
#
# 用法：在仓库根目录执行
#   pwsh -File scripts\start_tts.ps1
# 或者右键“使用 PowerShell 运行”。
#
# 保持这个窗口开着；关掉窗口就等于关掉语音服务。
# 服务起来后，到后台「设置 · 生活」打开「让她说话（TTS）」。

$ErrorActionPreference = "Stop"

$voiceDir = $env:MUTSUMI_SOVITS_DIR
if (-not $voiceDir) { $voiceDir = Join-Path $PSScriptRoot "..\data\GPT-SoVITS" }
$python = Join-Path $voiceDir "runtime\python.exe"
$config = Join-Path $voiceDir "GPT_SoVITS\configs\tts_infer.yaml"

if (-not (Test-Path $python)) {
    Write-Host "找不到语音包的 python：$python" -ForegroundColor Red
    exit 1
}
if (-not (Test-Path $config)) {
    Write-Host "找不到 TTS 配置：$config" -ForegroundColor Red
    exit 1
}

Write-Host "启动 GPT-SoVITS api_v2 ..." -ForegroundColor Cyan
Write-Host "地址：http://127.0.0.1:9880"
Write-Host "音色：自备（configs\tts_infer.yaml 的 custom 段）"
Write-Host "首次加载模型需要几十秒；看到监听 9880 后即可回后台开启 TTS。"
Write-Host ""

Set-Location $voiceDir
& $python "api_v2.py" -a "127.0.0.1" -p "9880" -c "GPT_SoVITS\configs\tts_infer.yaml"

# 正常退出（Ctrl+C / 关闭窗口）后会走到这里
Write-Host ""
Write-Host "TTS 服务已停止。" -ForegroundColor Yellow
