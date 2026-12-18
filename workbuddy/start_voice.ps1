$ErrorActionPreference = 'Stop'
# 启动「大肥鱼」语音前端 → WorkBuddy（普通桌面版）。
# 可用参数（会原样传给 voice_bridge.py）：--mock-backend、--no-pet、--allow-tools、--reply-timeout 240 等。
$root = Split-Path -Parent $PSScriptRoot
$cfg = Join-Path $root '.venv\pyvenv.cfg'
$python = 'C:\Python313\python.exe'
if (Test-Path -LiteralPath $cfg) {
  $line = Get-Content -LiteralPath $cfg -Encoding UTF8 | Where-Object { $_ -match '^\s*home\s*=' } | Select-Object -First 1
  if ($line) {
    $homeDir = ($line -replace '^\s*home\s*=\s*', '').Trim()
    $candidate = Join-Path $homeDir 'python.exe'
    if (Test-Path -LiteralPath $candidate) { $python = $candidate }
  }
}
if (-not (Test-Path -LiteralPath $python)) {
  Write-Host '找不到可用的 Python。请设置 voice_bridge.py 的 --python 参数。'
  exit 1
}
Set-Location -LiteralPath $root
& $python -X utf8 (Join-Path $PSScriptRoot 'voice_bridge.py') @args
