$ErrorActionPreference = 'Stop'
# WorkBuddy 官方 CLI 的登录辅助。
# 重要：WorkBuddy 安装包自带的 codebuddy-lite-wb.mjs 是 headless bundle，没有交互式
# TUI，无法执行 /login。这里优先寻找 PATH / npm 全局目录里的完整版 codebuddy CLI；
# 找不到就给出明确说明，不再误启动 lite 版。
$full = $null
$cmd = Get-Command codebuddy -ErrorAction SilentlyContinue
if ($cmd -and $cmd.Source -notmatch 'codebuddy-lite-wb') { $full = $cmd.Source }
if (-not $full) {
  foreach ($candidate in @(
      (Join-Path $env:APPDATA 'npm\codebuddy.ps1'),
      (Join-Path $env:APPDATA 'npm\codebuddy.cmd'),
      (Join-Path $env:LOCALAPPDATA 'Programs\codebuddy\codebuddy.exe')
    )) {
    if (Test-Path -LiteralPath $candidate) { $full = $candidate; break }
  }
}
if (-not $full) {
  Write-Host '没有找到带交互界面的完整版 WorkBuddy Code CLI。'
  Write-Host 'WorkBuddy 安装包里的 codebuddy-lite-wb.mjs 是 headless 精简版，没有 /login，不能用来登录。'
  Write-Host '请先安装官方完整版代码助手 CLI，例如在已联网的 PowerShell 里运行：'
  Write-Host '  npm install -g @tencent-ai/codebuddy-code'
  Write-Host '装好后重新运行本脚本，在 TUI 里输入 /login 回车，按浏览器提示登录，然后退出。'
  exit 1
}
Write-Host '即将启动完整版 WorkBuddy Code CLI。'
Write-Host '1) 输入 /login 回车；2) 按浏览器提示完成登录；3) 成功后退出（/exit 或两次 Ctrl+C）。'
Remove-Item Env:ELECTRON_RUN_AS_NODE -ErrorAction SilentlyContinue
& $full @args
exit $LASTEXITCODE
