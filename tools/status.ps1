<#
.SYNOPSIS
  Shows the voice-wake bridge status, recent events and the helper log tail.
#>
[CmdletBinding()]
param([int]$Tail = 8)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$runtime = Join-Path $root 'runtime'
$statusPath = Join-Path $runtime 'status.json'
$eventsPath = Join-Path $runtime 'events.jsonl'
$logPath = Join-Path $runtime 'bridge.log'

Write-Host '=== 大肥鱼语音唤醒 · 状态 ==='
if (Test-Path $statusPath) {
  try {
    $s = Get-Content $statusPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $s.PSObject.Properties | ForEach-Object {
      $value = $_.Value
      if ($value -is [string] -and $value.Length -gt 280) { $value = $value.Substring(0, 280) + '…' }
      Write-Host ("{0,-18} {1}" -f $_.Name, $value)
    }
  } catch {
    Write-Host "status.json 无法解析：$($_.Exception.Message)"
  }
} else {
  Write-Host '尚无 status.json。请确认已安装并启用「大肥鱼语音唤醒」插件，且 DSH 已加载它。'
}

Write-Host ''
Write-Host "=== 最近事件（$Tail 条）==="
if (Test-Path $eventsPath) {
  Get-Content $eventsPath -Encoding UTF8 -Tail $Tail
} else {
  Write-Host '（无）'
}

Write-Host ''
Write-Host "=== bridge.log 末尾（$Tail 行）==="
if (Test-Path $logPath) {
  Get-Content $logPath -Encoding UTF8 -Tail $Tail
} else {
  Write-Host '（无）'
}

Write-Host ''
Write-Host '=== helper 进程 ==='
$found = @()
try {
  $found = @(Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction Stop |
    Where-Object { $_.CommandLine -and $_.CommandLine -match 'voice_helper\.py' })
} catch {
  Write-Host "进程检查失败：$($_.Exception.Message)"
}
if ($found.Count -gt 0) {
  $found | ForEach-Object { Write-Host ("PID {0}: {1}" -f $_.ProcessId, $_.CommandLine) }
} else {
  Write-Host '未发现 voice_helper.py 进程（插件可能被停用，或 DSH 未运行）。'
}
