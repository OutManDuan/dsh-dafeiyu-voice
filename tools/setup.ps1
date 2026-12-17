<#
.SYNOPSIS
  Rebuilds the local Python environment and downloads the two offline speech models.
.DESCRIPTION
  Run this once after cloning or copying the project. It creates .venv, installs
  the Python dependencies, and downloads the two offline speech models. It is
  also the repair command for a deleted .venv/models directory. It never edits
  DSH profile files.
#>
[CmdletBinding()]
param(
  [string]$Python = 'python',
  [string]$IndexUrl = 'https://pypi.tuna.tsinghua.edu.cn/simple'
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$venv = Join-Path $root '.venv'
$venvPython = Join-Path $venv 'Scripts\python.exe'
$models = Join-Path $root 'models'

function Invoke-Download {
  param([string]$Url, [string]$Destination, [long]$MinimumBytes)
  if ((Test-Path $Destination) -and ((Get-Item $Destination).Length -ge $MinimumBytes)) {
    Write-Host "exists  $Destination"
    return
  }
  $parent = Split-Path -Parent $Destination
  New-Item -ItemType Directory -Path $parent -Force | Out-Null
  $part = "$Destination.part"
  Remove-Item $part -ErrorAction SilentlyContinue
  Write-Host "download $Url"
  & curl.exe -sSL --fail --retry 3 --retry-delay 2 --max-time 300 -o $part $Url
  if ($LASTEXITCODE -ne 0) { throw "Download failed: $Url" }
  if ((Get-Item $part).Length -lt $MinimumBytes) { throw "Downloaded file is too small: $part" }
  Move-Item -Force $part $Destination
}

if (-not (Test-Path $venvPython)) {
  Write-Host "Creating Python virtual environment at $venv"
  & $Python -m venv $venv
  if ($LASTEXITCODE -ne 0) { throw "Could not create venv with '$Python'. Install Python 3.11+ x64 first." }
}

Write-Host "Installing Python dependencies from $IndexUrl"
& $venvPython -m pip install --disable-pip-version-check --only-binary=:all: -i $IndexUrl numpy sounddevice sherpa-onnx pypinyin
if ($LASTEXITCODE -ne 0) {
  Write-Warning "Mirror install failed; retrying the default PyPI index."
  & $venvPython -m pip install --disable-pip-version-check --only-binary=:all: numpy sounddevice sherpa-onnx pypinyin
  if ($LASTEXITCODE -ne 0) { throw 'Python dependency installation failed.' }
}

$kws = Join-Path $models 'kws-wenetspeech'
$kwsBase = 'https://www.modelscope.cn/models/pkufool/sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01/resolve/master'
$kwsFiles = @(
  @('encoder-epoch-12-avg-2-chunk-16-left-64.int8.onnx', 4700000),
  @('decoder-epoch-12-avg-2-chunk-16-left-64.int8.onnx', 170000),
  @('joiner-epoch-12-avg-2-chunk-16-left-64.int8.onnx', 60000),
  @('tokens.txt', 1500)
)
foreach ($item in $kwsFiles) { Invoke-Download -Url "$kwsBase/$($item[0])" -Destination (Join-Path $kws $item[0]) -MinimumBytes $item[1] }

$sv = Join-Path $models 'sensevoice-int8'
$svBase = 'https://www.modelscope.cn/models/pengzhendong/sherpa-onnx-sense-voice-zh-en-ja-ko-yue/resolve/master'
Invoke-Download -Url "$svBase/model.int8.onnx" -Destination (Join-Path $sv 'model.int8.onnx') -MinimumBytes 239000000
Invoke-Download -Url "$svBase/tokens.txt" -Destination (Join-Path $sv 'tokens.txt') -MinimumBytes 300000

# sherpa-onnx requires keyword lines without a UTF-8 BOM.
New-Item -ItemType Directory -Path $kws -Force | Out-Null
[IO.File]::WriteAllText((Join-Path $kws 'keywords.txt'), "d à f éi y ú @大肥鱼`n", [Text.UTF8Encoding]::new($false))

Write-Host ''
Write-Host 'Local voice runtime is ready:'
Write-Host "  Python : $venvPython"
Write-Host "  Models : $models"
Write-Host 'Next: install this folder as a DSH bundle and enable it in Plugins.'
