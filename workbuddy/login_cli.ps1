$ErrorActionPreference = 'Stop'
# WorkBuddy 官方 CLI 的单独登录（只需一次）。
# 打开后请输入 /login 回车，按提示在浏览器完成登录；成功后退出（Ctrl+C 两次）。
$node = Get-ChildItem "$env:USERPROFILE\.workbuddy\binaries\node\versions" -Recurse -Depth 2 -Filter 'node.exe' -ErrorAction SilentlyContinue |
  Sort-Object FullName -Descending | Select-Object -First 1
$cli = Get-ChildItem 'D:\app\WorkBuddy\versions' -Recurse -Depth 6 -Filter 'codebuddy-lite-wb.mjs' -ErrorAction SilentlyContinue |
  Sort-Object FullName -Descending | Select-Object -First 1
if (-not $node -or -not $cli) {
  Write-Host '找不到 WorkBuddy 的 Node 或 CLI。请确认普通 WorkBuddy 已安装并能启动。'
  exit 1
}
Write-Host '即将进入 WorkBuddy CLI 交互界面。'
Write-Host '1) 输入 /login 回车；2) 在浏览器完成登录；3) 登录成功后输入 /exit 或按两次 Ctrl+C 退出。'
Write-Host ''
Remove-Item Env:ELECTRON_RUN_AS_NODE -ErrorAction SilentlyContinue
& $node.FullName $cli.FullName @args
