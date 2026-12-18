$ErrorActionPreference = 'Stop'
# 使用带交互界面的完整版 WorkBuddy Code CLI 登录（已放在工作区 _wb_cli_full 目录）。
# 进入后输入 /login 回车，选择 Chinese Site，按浏览器/扫码提示登录；成功后退出。
# 登录凭据保存在 workbuddy/cli-home，voice_bridge.py 默认使用同一配置目录。
$workspaceRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$full = Join-Path $workspaceRoot '_wb_cli_full\codebuddy.exe'
if (-not (Test-Path -LiteralPath $full)) {
  $cmd = Get-Command codebuddy -ErrorAction SilentlyContinue
  if ($cmd -and $cmd.Source -notmatch 'codebuddy-lite-wb') { $full = $cmd.Source } else { $full = $null }
}
if (-not $full -or -not (Test-Path -LiteralPath $full)) {
  Write-Host '没有找到完整版 WorkBuddy Code CLI。随 WorkBuddy 安装包的 codebuddy-lite-wb.mjs 是 headless 精简版，没有 /login。'
  exit 1
}
$env:CODEBUDDY_CONFIG_DIR = Join-Path $PSScriptRoot 'cli-home'
Remove-Item Env:ELECTRON_RUN_AS_NODE -ErrorAction SilentlyContinue
Set-Location -LiteralPath $workspaceRoot
Write-Host '即将启动完整版 WorkBuddy Code CLI。'
Write-Host '1) 输入 /login 回车；2) 选择 Chinese Site；3) 按浏览器/扫码提示完成登录；4) 成功后退出。'
& $full @args
exit $LASTEXITCODE
