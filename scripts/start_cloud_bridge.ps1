<#
.SYNOPSIS
    一键启动本机「本地 GPU 语音外设桥 + 每小时全量云端镜像备份 + 云端后台 SSH 安全隧道」。
.DESCRIPTION
    运行后：
    1. 自动打开加密 SSH 隧道，可在浏览器访问 http://127.0.0.1:18080/companion （云端伴侣窗）
       与 http://127.0.0.1:18080/ （云端 Web 控制台，令牌位于 ~/.mutsumi-public/cloud-admin.json）。
    2. 前台持续运行 local_edge_worker.py，在线接管云端 GPT-SoVITS 语音合成并每小时回传全量备份。
#>
param(
    [int]$LocalWebPort = 18080,
    [switch]$NoTunnel
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$AdminCfgPath = Join-Path $env:USERPROFILE ".mutsumi-public\cloud-admin.json"
$SshKey = Join-Path $env:USERPROFILE ".ssh\mutsumi_public_cloud_ed25519"
$PythonExe = Join-Path $RepoRoot ".venv\Scripts\python.exe"

if (-not (Test-Path $AdminCfgPath)) { throw "未找到云端配置：$AdminCfgPath" }
$cfg = Get-Content -LiteralPath $AdminCfgPath -Raw -Encoding UTF8 | ConvertFrom-Json
$HostIp = $cfg.host

$tunnelProc = $null
if (-not $NoTunnel -and (Test-Path $SshKey)) {
    Write-Host "==> 正在开启云端控制台安全隧道: http://127.0.0.1:$LocalWebPort -> ${HostIp}:8000" -ForegroundColor Cyan
    $tunnelArgs = @(
        "-i", $SshKey,
        "-o", "BatchMode=yes",
        "-o", "ExitOnForwardFailure=yes",
        "-o", "ServerAliveInterval=30",
        "-N",
        "-L", "127.0.0.1:${LocalWebPort}:127.0.0.1:8000",
        "root@$HostIp"
    )
    $tunnelProc = Start-Process -FilePath "ssh.exe" -ArgumentList $tunnelArgs -WindowStyle Hidden -PassThru
    Write-Host "    云端 Web 控制台: http://127.0.0.1:$LocalWebPort/" -ForegroundColor Green
    Write-Host "    云端伴侣聊天窗 : http://127.0.0.1:$LocalWebPort/companion" -ForegroundColor Green
    Write-Host "    管理令牌保存在 : $AdminCfgPath (admin_token 字段)" -ForegroundColor DarkGray
}

Write-Host "==> 正在启动本地 GPU 语音外设桥与全量云端备份回传 (按 Ctrl+C 停止)..." -ForegroundColor Cyan
$env:PYTHONPATH = $RepoRoot
try {
    & $PythonExe (Join-Path $RepoRoot "scripts\local_edge_worker.py")
} finally {
    if ($tunnelProc -and -not $tunnelProc.HasExited) {
        Stop-Process -Id $tunnelProc.Id -Force -ErrorAction SilentlyContinue
    }
}
