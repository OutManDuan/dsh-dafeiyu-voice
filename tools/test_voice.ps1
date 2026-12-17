<#
.SYNOPSIS
  Speaks test phrases through the default speakers so the real microphone path can be tested.
.EXAMPLE
  .\test_voice.ps1 -Phrase '大肥鱼，今天几号，over。'
.EXAMPLE
  .\test_voice.ps1 -Phrase '大肥鱼。','今天北京天气怎么样，over。' -GapMs 2200
#>
[CmdletBinding()]
param(
  [Parameter(Mandatory = $true, Position = 0)]
  [string[]]$Phrase,
  [int]$GapMs = 0,
  [string]$OutputDevice = ''
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'
$player = Join-Path $PSScriptRoot 'play_wav.py'
if (-not (Test-Path $python)) { throw "Python environment not found. Run tools\setup.ps1 first: $python" }

Add-Type -AssemblyName System.Speech
$tempDir = Join-Path $PSScriptRoot '.test-audio'
New-Item -ItemType Directory -Path $tempDir -Force | Out-Null

$files = @()
$index = 0
$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
try {
  try { $synth.SelectVoice('Microsoft Huihui Desktop') } catch {
    $zh = $synth.GetInstalledVoices() | Where-Object { $_.VoiceInfo.Culture.Name -like 'zh-*' } | Select-Object -First 1
    if ($zh) { $synth.SelectVoice($zh.VoiceInfo.Name) }
  }
  foreach ($text in $Phrase) {
    $path = Join-Path $tempDir ("phrase-{0}.wav" -f $index)
    $synth.SetOutputToWaveFile($path)
    $synth.Speak($text)
    $files += $path
    $index++
  }
} finally {
  $synth.Dispose()
}

$arguments = @($player, '--gap-ms', "$GapMs")
if ($OutputDevice) { $arguments += @('--output-device', $OutputDevice) }
$arguments += $files
$env:PYTHONIOENCODING = 'utf-8'
& $python @arguments
if ($LASTEXITCODE -ne 0) { throw "Audio playback failed (exit $LASTEXITCODE)." }
