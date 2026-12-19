# Build the admin GUI into app/admin/static/ (served by FastAPI).
#   powershell -ExecutionPolicy Bypass -File scripts\build-web.ps1
#
# NOTE: if you run this inside a restricted/sandboxed shell, the bundler may
# fail with `spawn EPERM` -- esbuild talks to its helper process over pipes,
# which some sandboxes forbid. Run it in a normal terminal in that case.

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$web = Join-Path $root "web"
$buildTemp = New-Item -ItemType Directory -Force -Path (Join-Path $root "var/webtmp")
$env:TEMP = $env:TMP = $env:TMPDIR = $buildTemp.FullName

if (-not (Test-Path -LiteralPath (Join-Path $web "node_modules"))) {
    Write-Host "==> node_modules missing, running npm install"
    Push-Location $web
    try { npm.cmd ci --no-audit --no-fund; if ($LASTEXITCODE -ne 0) { throw "npm ci failed" } } finally { Pop-Location }
}

# 先 lint 再打包。
#
# 顺序很重要：`vite build` **发现不了**「用了没定义的变量」——Rollup 会把未知
# 标识符当成浏览器全局变量原样留下，构建照样成功，直到用户点了那个按钮才在浏览器
# 里炸出 `xxx is not defined`。这个坑真发生过（改函数参数名时漏改了函数体里的一处
# 引用）。eslint 的 no-undef 才是能提前拦住它的那个开关，所以它必须挡在 build 前面。
Write-Host "==> linting"
Push-Location $web
try {
    & npm.cmd run lint
    if ($LASTEXITCODE -ne 0) { throw "lint failed -- fix the errors above before building" }
} finally {
    Pop-Location
}

Write-Host "==> building"
Push-Location $web
try {
    & npm.cmd run build
    if ($LASTEXITCODE -ne 0) { throw "build failed" }
} finally {
    Pop-Location
}

$static = Join-Path $root "app\admin\static"
if (-not (Test-Path -LiteralPath $static)) { throw "build output not found: $static" }
$size = (Get-ChildItem -Recurse -File $static | Measure-Object -Property Length -Sum).Sum
Write-Host ("==> done: {0} ({1:N1} KB)" -f $static, ($size / 1KB))
Write-Host "    restart the bot (or just refresh the page) to pick it up."
