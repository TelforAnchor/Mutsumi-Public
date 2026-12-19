<#
.SYNOPSIS
    一键将本地最新 Mutsumi 代码同步并热更新到指定云服务器（不动云端数据库、照片与人设）。
#>
param(
    [switch]$IncludeMasks,
    [switch]$RebuildDeps
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$AdminCfgPath = Join-Path $env:USERPROFILE ".mutsumi-public\cloud-admin.json"
$SshKey = Join-Path $env:USERPROFILE ".ssh\mutsumi_public_cloud_ed25519"

if (-not (Test-Path $AdminCfgPath)) { throw "未找到云端配置：$AdminCfgPath" }
if (-not (Test-Path $SshKey)) { throw "未找到 SSH 密钥：$SshKey" }
$cfg = Get-Content -LiteralPath $AdminCfgPath -Raw -Encoding UTF8 | ConvertFrom-Json
$HostIp = $cfg.host

$StageDir = Join-Path $RepoRoot "var\tmp\cloud-deploy"
New-Item -ItemType Directory -Path $StageDir -Force | Out-Null
$TarFile = Join-Path $StageDir "update.tar.gz"
$includeMasksFlag = if ($IncludeMasks) { "1" } else { "0" }

Write-Host "==> 正在打包最新代码（跳过 data / .venv / style.md）..." -ForegroundColor Cyan
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$env:MUTSUMI_DEPLOY_ROOT = $RepoRoot
$env:MUTSUMI_DEPLOY_OUT = $TarFile
$env:MUTSUMI_DEPLOY_MASKS = $includeMasksFlag
@'
import os, tarfile
from pathlib import Path
root = Path(os.environ["MUTSUMI_DEPLOY_ROOT"])
out = Path(os.environ["MUTSUMI_DEPLOY_OUT"])
include_masks = os.environ.get("MUTSUMI_DEPLOY_MASKS") == "1"
with tarfile.open(out, "w:gz") as tf:
    for rel in ("pyproject.toml", "README.md"):
        p = root / rel
        if p.is_file():
            tf.add(p, arcname=rel)
    for folder in ("app", "clients/sync", "deploy/cloud"):
        base = root / folder
        for p in sorted(base.rglob("*")):
            if not p.is_file() or "__pycache__" in p.parts or p.suffix in (".pyc", ".pyo"):
                continue
            rel = p.relative_to(root).as_posix()
            if rel == "app/persona/style.md":
                continue
            if not include_masks and rel.startswith("app/admin/companion_art/masks/"):
                continue
            tf.add(p, arcname=rel)
print(f"打包完成: {out.stat().st_size / 1048576:.2f} MB")
'@ | & "$RepoRoot\.venv\Scripts\python.exe" -
if ($LASTEXITCODE -ne 0) { throw "代码打包失败" }

Write-Host "==> 上传到 root@$HostIp ..." -ForegroundColor Cyan
scp -i $SshKey -o BatchMode=yes $TarFile "root@${HostIp}:/tmp/mutsumi-update.tar.gz"
if ($LASTEXITCODE -ne 0) { throw "上传失败" }

$pipLine = if ($RebuildDeps) {
    "sudo -u mutsumi /opt/mutsumi/.venv/bin/pip install --quiet --no-cache-dir -i https://mirrors.aliyun.com/pypi/simple/ /opt/mutsumi"
} else {
    "true"
}

$remote = @"
set -euo pipefail
tar -xzf /tmp/mutsumi-update.tar.gz -C /opt/mutsumi
rm -f /tmp/mutsumi-update.tar.gz
ln -sfn /opt/mutsumi/persona/style.md /opt/mutsumi/app/persona/style.md
chown -R mutsumi:mutsumi /opt/mutsumi/app /opt/mutsumi/clients /opt/mutsumi/deploy /opt/mutsumi/pyproject.toml /opt/mutsumi/README.md
$pipLine
systemctl restart mutsumi-cloud
for i in `$(seq 1 25); do
    if curl -sf http://127.0.0.1:8000/health >/tmp/mutsumi-h.json 2>/dev/null; then
        echo "HEALTH_OK=`$(cat /tmp/mutsumi-h.json)"
        rm -f /tmp/mutsumi-h.json
        exit 0
    fi
    sleep 1
done
echo "HEALTH_CHECK_FAILED"
journalctl -u mutsumi-cloud -n 30 --no-pager
exit 1
"@ -replace "`r`n", "`n"

Write-Host "==> 正在云端解包并无缝重启 mutsumi-cloud ..." -ForegroundColor Cyan
$remote | ssh -i $SshKey -o BatchMode=yes "root@$HostIp" "bash -s"
if ($LASTEXITCODE -ne 0) { throw "云端更新失败" }
Remove-Item -LiteralPath $TarFile -Force -ErrorAction SilentlyContinue
Write-Host "==> 云端更新完成！" -ForegroundColor Green
