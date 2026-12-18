param(
  [Parameter(Mandatory = $true)][string]$StatusPath,
  [string]$PositionFile = '',
  [string]$LogFile = '',
  [int]$ParentPid = 0,
  [double]$Scale = 1.0,
  [double]$X = [double]::NaN,
  [double]$Y = [double]::NaN
)

# 大肥鱼桌面小人 —— 一个透明、无边框、置顶的 WPF 窗口，读取 runtime/status.json
# 并显示语音助手当前是 待命/等待/工作/回复 等状态。每个状态播放一张透明动画
# （DeepSeek 鲸鱼娘「蓝毛小女仆」dsh-pet 系列，由 tools/make_pet_animations.py
# 从 pet/assets/sheets 生成 pet/assets/states 的 60 帧横向序列）；
# 不依赖任何第三方运行时（Windows PowerShell 5.1 自带 WPF）。

$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false) } catch { }

Add-Type -AssemblyName PresentationFramework
Add-Type -AssemblyName PresentationCore
Add-Type -AssemblyName WindowsBase

$script:BaseWidth = 196
$script:BaseHeight = 136
$script:ScaleValue = [Math]::Min(2.0, [Math]::Max(0.6, [double]$Scale))
if ([double]::IsNaN($script:ScaleValue)) { $script:ScaleValue = 1.0 }
$script:AssetsDir = Join-Path $PSScriptRoot 'assets'
if (-not $PositionFile) { $PositionFile = Join-Path (Split-Path -Parent $StatusPath) 'pet-position.json' }
if (-not $LogFile) { $LogFile = Join-Path (Split-Path -Parent $StatusPath) 'pet.log' }
$script:PositionFile = $PositionFile
$script:LogFile = $LogFile

function Write-PetLog {
  param([string]$Message)
  $line = '[{0}] {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Message
  try {
    $dir = Split-Path -Parent $script:LogFile
    if ($dir -and -not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
    Add-Content -LiteralPath $script:LogFile -Value $line -Encoding UTF8
  } catch { }
}

function Write-PetEvent {
  param([string]$EventName, [string]$VisualState)
  try {
    $payload = [ordered]@{
      type = 'pet'
      event = $EventName
      state = $VisualState
      at = (Get-Date).ToString('o')
    }
    [Console]::Out.WriteLine(($payload | ConvertTo-Json -Compress))
  } catch { }
}

# 如果日志太长，只在启动时截断，避免无限增长。
try {
  if ($LogFile -and (Test-Path -LiteralPath $LogFile) -and (Get-Item -LiteralPath $LogFile).Length -gt 64KB) {
    Remove-Item -LiteralPath $LogFile -Force -ErrorAction SilentlyContinue
  }
} catch { }

$script:StateInfo = @{
  'idle' = @{
    Main = '待命中'; Sub = '不工作 · 喊“大肥鱼”唤醒'; Accent = '#7C8DB5'
  }
  'waiting' = @{
    Main = '等待中'; Sub = '在听 · 说完请带 over'; Accent = '#1AA6B7'
  }
  'working' = @{
    Main = '工作中'; Sub = '正在思考，请稍等'; Accent = '#E39A2B'
  }
  'replying' = @{
    Main = '回复中'; Sub = '正在为你朗读回复'; Accent = '#2EAD7C'
  }
  'starting' = @{
    Main = '启动中'; Sub = '语音助手正在准备'; Accent = '#887AE0'
  }
  'error' = @{
    Main = '出错了'; Sub = '看看 DSH 里的提示'; Accent = '#D95669'
  }
  'paused' = @{
    Main = '已暂停'; Sub = '桌面小人休息中'; Accent = '#8B99AE'
  }
}

function Get-PetBrush {
  param([string]$Hex)
  $converter = New-Object System.Windows.Media.BrushConverter
  return $converter.ConvertFromString($Hex)
}

function Get-VisualState {
  param($Status)
  if ($null -eq $Status) { return 'starting' }
  $state = [string]$Status.state
  switch ($state) {
    'listening' { return 'idle' }
    'active' { return 'waiting' }
    'processing' { return 'working' }
    'speaking' { return 'replying' }
    'starting' { return 'starting' }
    'fatal' { return 'error' }
    'stopped' { return 'paused' }
    'muted' { return 'paused' }
    default {
      if ($Status.processing -eq $true) { return 'working' }
      return 'idle'
    }
  }
}

function Get-Subtitle {
  param([string]$VisualState, $Status)
  switch ($VisualState) {
    'idle' {
      $detail = ''
      $wakeWord = '大肥鱼'
      if ($null -ne $Status) {
        $detail = [string]$Status.detail
        if ($Status.wakeWord) { $wakeWord = ([string]$Status.wakeWord).Trim() }
      }
      if (-not $wakeWord) { $wakeWord = '大肥鱼' }
      if ($detail -match '退下|超时') { return ('已退下 · 喊“{0}”唤醒' -f $wakeWord) }
      return ('不工作 · 喊“{0}”唤醒' -f $wakeWord)
    }
    'waiting' { return '在听 · 说完请带 over' }
    'working' { return '正在思考，请稍等' }
    'replying' { return '正在为你朗读回复' }
    'starting' { return '语音助手正在准备' }
    'error' { return '看看 DSH 里的提示' }
    'paused' { return '桌面小人休息中' }
    default { return '' }
  }
}

$script:PetAnimations = @{}
$script:AnimFps = 12.0
function Load-PetAnimations {
  $manifestPath = Join-Path $script:AssetsDir 'states\manifest.json'
  if (-not (Test-Path -LiteralPath $manifestPath)) { throw "缺少桌面小人动画清单: $manifestPath" }
  $manifest = Get-Content -LiteralPath $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
  $frameSize = [int]$manifest.frameSize
  $script:AnimFps = [double]$manifest.fps
  $stateDir = Join-Path $script:AssetsDir 'states'
  foreach ($prop in $manifest.states.PSObject.Properties) {
    $state = [string]$prop.Name
    $entry = $prop.Value
    $path = Join-Path $stateDir ([string]$entry.file)
    if (-not (Test-Path -LiteralPath $path)) { throw "缺少桌面小人动画: $path" }
    $bitmap = New-Object System.Windows.Media.Imaging.BitmapImage
    $bitmap.BeginInit()
    $bitmap.CacheOption = [System.Windows.Media.Imaging.BitmapCacheOption]::OnLoad
    $bitmap.UriSource = New-Object System.Uri($path)
    $bitmap.EndInit()
    $bitmap.Freeze()
    $frameCount = [int]$entry.frames
    if (($bitmap.PixelWidth -ne ($frameSize * $frameCount)) -or ($bitmap.PixelHeight -ne $frameSize)) {
      throw "桌面小人动画尺寸不符: $path"
    }
    $frames = @()
    for ($i = 0; $i -lt $frameCount; $i++) {
      $rect = New-Object System.Windows.Int32Rect(($i * $frameSize), 0, $frameSize, $frameSize)
      $crop = New-Object System.Windows.Media.Imaging.CroppedBitmap($bitmap, $rect)
      $crop.Freeze()
      $frames += $crop
    }
    $script:PetAnimations[$state] = @{ Frames = $frames }
  }
  Write-PetLog ('animations loaded: {0} (frames={1}, fps={2})' -f (($script:PetAnimations.Keys | Sort-Object) -join ', '), $script:PetAnimations['idle'].Frames.Count, $script:AnimFps)
}

function Apply-PetVisual {
  param([string]$VisualState, $Status)
  if (-not $script:StateInfo.ContainsKey($VisualState)) { $VisualState = 'idle' }
  $info = $script:StateInfo[$VisualState]
  $script:VisualState = $VisualState
  $script:StatusObject = $Status
  $script:AnimationClock = 0.0
  $script:FrameIndex = -1
  $script:Ui.MainText.Text = $info.Main
  $script:Ui.SubText.Text = Get-Subtitle $VisualState $Status
  $script:Ui.Pill.Background = Get-PetBrush '#F9FBFF'
  $script:Ui.Pill.BorderBrush = Get-PetBrush $info.Accent
  $script:Ui.Halo.Fill = Get-PetBrush $info.Accent
  $script:Ui.Halo.Opacity = switch ($VisualState) {
    'replying' { 0.26 }
    'working' { 0.22 }
    'waiting' { 0.21 }
    'error' { 0.16 }
    default { 0.12 }
  }
  $animation = $script:PetAnimations[$VisualState]
  if ($null -eq $animation) { throw "没有该状态的桌面小人动画: $VisualState" }
  $script:Ui.CharImage.Source = $animation.Frames[0]
  $script:FrameIndex = 0
  Write-PetLog ('state -> {0} ({1})' -f $VisualState, $(if ($null -ne $Status) { [string]$Status.state } else { 'no-status' }))
  Write-PetEvent 'state' $VisualState
}

function Read-PetStatus {
  try {
    if (-not (Test-Path -LiteralPath $StatusPath)) { return $null }
    $raw = [System.IO.File]::ReadAllText($StatusPath, [System.Text.Encoding]::UTF8)
    if (-not $raw -or -not $raw.Trim()) { return $null }
    return ($raw | ConvertFrom-Json)
  } catch { return $null }
}

function Update-PetFromStatus {
  try {
    $status = Read-PetStatus
    if ($null -eq $status) {
      if ($script:VisualState -ne 'starting') { Apply-PetVisual 'starting' $null }
      return
    }
    $visual = Get-VisualState $status
    if ($visual -ne $script:VisualState) {
      Apply-PetVisual $visual $status
    } else {
      $script:StatusObject = $status
      $sub = Get-Subtitle $visual $status
      if ($script:Ui.SubText.Text -ne $sub) { $script:Ui.SubText.Text = $sub }
    }
  } catch {
    # 状态文件正在写入时忽略这一次，下一次 tick 重试。
  }
}

function Read-SavedPosition {
  try {
    if ($script:PositionFile -and (Test-Path -LiteralPath $script:PositionFile)) {
      $saved = Get-Content -LiteralPath $script:PositionFile -Raw -Encoding UTF8 | ConvertFrom-Json
      $sx = [double]$saved.x
      $sy = [double]$saved.y
      if (-not [double]::IsNaN($sx) -and -not [double]::IsNaN($sy)) { return @{ x = $sx; y = $sy } }
    }
  } catch { }
  return $null
}

function Save-PetPosition {
  try {
    if (-not $script:PositionFile) { return }
    $dir = Split-Path -Parent $script:PositionFile
    if ($dir -and -not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
    $payload = [ordered]@{
      x = [Math]::Round($script:Window.Left, 1)
      y = [Math]::Round($script:Window.Top, 1)
    } | ConvertTo-Json
    [System.IO.File]::WriteAllText($script:PositionFile, $payload, (New-Object System.Text.UTF8Encoding($false)))
  } catch { }
}

function Set-DefaultPetPosition {
  $work = [System.Windows.SystemParameters]::WorkArea
  $script:Window.Left = [Math]::Max($work.Left, $work.Right - $script:Window.Width - 14)
  $script:Window.Top = [Math]::Max($work.Top, $work.Bottom - $script:Window.Height - 8)
}

$xaml = @'
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="大肥鱼桌面小人"
        Width="196" Height="136"
        WindowStyle="None" AllowsTransparency="True" Background="Transparent"
        Topmost="True" ShowInTaskbar="False" ShowActivated="False"
        ResizeMode="NoResize" WindowStartupLocation="Manual" SizeToContent="Manual"
        UseLayoutRounding="True" SnapsToDevicePixels="True"
        TextOptions.TextFormattingMode="Display">
  <Viewbox Stretch="Uniform">
    <Grid Width="196" Height="136" SnapsToDevicePixels="True">
      <Ellipse x:Name="Halo" Width="118" Height="118" Fill="#7C8DB5" Opacity="0.12"
               HorizontalAlignment="Center" VerticalAlignment="Top" Margin="0,4,0,0" IsHitTestVisible="False">
        <Ellipse.Effect>
          <BlurEffect Radius="20" RenderingBias="Quality"/>
        </Ellipse.Effect>
      </Ellipse>
      <Image x:Name="CharImage" Width="118" Height="118" Stretch="Uniform"
             HorizontalAlignment="Center" VerticalAlignment="Top" Margin="0,4,0,0"
             RenderOptions.BitmapScalingMode="HighQuality" Cursor="SizeAll">
        <Image.Effect>
          <DropShadowEffect BlurRadius="9" ShadowDepth="2" Opacity="0.24" Color="#111C3B"/>
        </Image.Effect>
      </Image>
      <Border x:Name="Pill" HorizontalAlignment="Center" VerticalAlignment="Bottom" Margin="0,0,0,4"
              CornerRadius="12" Padding="8,2,8,3" Background="#F9FBFF" BorderBrush="#7C8DB5" BorderThickness="1">
        <Border.Effect>
          <DropShadowEffect BlurRadius="7" ShadowDepth="2" Opacity="0.30" Color="#0F1D36"/>
        </Border.Effect>
        <StackPanel Orientation="Horizontal" VerticalAlignment="Center">
          <StackPanel>
            <TextBlock x:Name="MainText" Text="待命中" Foreground="#142645" FontFamily="Microsoft YaHei UI"
                       FontSize="13" FontWeight="Bold" Margin="0,-1,0,0"
                       TextOptions.TextFormattingMode="Display"/>
            <TextBlock x:Name="SubText" Text="不工作 · 喊“大肥鱼”唤醒" Foreground="#24395E"
                       FontFamily="Microsoft YaHei UI" FontSize="9.5" FontWeight="Bold" Margin="0,0,0,0"
                       TextOptions.TextFormattingMode="Display"/>
          </StackPanel>
        </StackPanel>
      </Border>
    </Grid>
  </Viewbox>
</Window>
'@

try {
  Load-PetAnimations
  $window = [System.Windows.Markup.XamlReader]::Parse($xaml)
  $script:Window = $window
  $script:Ui = @{
    CharImage = $window.FindName('CharImage')
    Halo = $window.FindName('Halo')
    Pill = $window.FindName('Pill')
    MainText = $window.FindName('MainText')
    SubText = $window.FindName('SubText')
  }
  $window.Width = $script:BaseWidth * $script:ScaleValue
  $window.Height = $script:BaseHeight * $script:ScaleValue
  $window.Topmost = $true
  $window.ShowActivated = $false

  $script:VisualState = ''
  $script:AnimationClock = 0.0
  $script:FrameIndex = -1

  # Initial position: explicit config X/Y, then a saved drag position, then bottom-right.
  $placed = $false
  if (-not [double]::IsNaN($X) -and -not [double]::IsNaN($Y)) {
    $window.Left = $X
    $window.Top = $Y
    $placed = $true
  }
  if (-not $placed) {
    $saved = Read-SavedPosition
    if ($null -ne $saved) {
      $window.Left = $saved.x
      $window.Top = $saved.y
    } else {
      Set-DefaultPetPosition
    }
  }

  # Right-click -> reset to bottom-right (recover a lost window).
  $menu = New-Object System.Windows.Controls.ContextMenu
  $resetItem = New-Object System.Windows.Controls.MenuItem
  $resetItem.Header = '回到右下角'
  $resetItem.Add_Click({
    Set-DefaultPetPosition
    Save-PetPosition
  })
  [void]$menu.Items.Add($resetItem)
  $window.ContextMenu = $menu
  $script:Ui.CharImage.ContextMenu = $menu
  $script:Ui.Pill.ContextMenu = $menu

  # Left-drag anywhere on the character / pills; the position is saved after the drag.
  $window.Add_PreviewMouseLeftButtonDown({
    param($sender, $eventArgs)
    if ($eventArgs.ChangedButton -eq [System.Windows.Input.MouseButton]::Left) {
      try {
        $script:Window.DragMove()
        Save-PetPosition
      } catch { }
      $eventArgs.Handled = $true
    }
  })

  $script:StatusTimer = New-Object System.Windows.Threading.DispatcherTimer
  $script:StatusTimer.Interval = [TimeSpan]::FromMilliseconds(120)
  $script:StatusTimer.Add_Tick({ Update-PetFromStatus })

  $script:AnimTimer = New-Object System.Windows.Threading.DispatcherTimer
  $script:AnimTimer.Interval = [TimeSpan]::FromMilliseconds(50)
  $script:AnimTimer.Add_Tick({
    try {
      $script:AnimationClock += 0.05
      $current = $script:VisualState
      if (-not $current -or -not $script:StateInfo.ContainsKey($current)) { return }
      $animation = $script:PetAnimations[$current]
      if ($null -ne $animation) {
        $frameCount = $animation.Frames.Count
        if ($frameCount -gt 0) {
          $idx = [int][Math]::Floor($script:AnimationClock * $script:AnimFps) % $frameCount
          if ($idx -ne $script:FrameIndex) {
            $script:FrameIndex = $idx
            $script:Ui.CharImage.Source = $animation.Frames[$idx]
          }
        }
      }
    } catch { }
  })

  $window.Add_Loaded({
    try {
      $script:StatusTimer.Start()
      $script:AnimTimer.Start()
      $initial = Read-PetStatus
      if ($null -ne $initial) {
        $visual = Get-VisualState $initial
        Apply-PetVisual $visual $initial
      } else {
        Apply-PetVisual 'starting' $null
      }
      $script:PetLogTimer = New-Object System.Windows.Threading.DispatcherTimer
      $script:PetLogTimer.Interval = [TimeSpan]::FromSeconds(1)
      $script:PetLogTimer.Add_Tick({
        if ($ParentPid -gt 0) {
          $parent = Get-Process -Id $ParentPid -ErrorAction SilentlyContinue
          if ($null -eq $parent) {
            try { $script:Window.Close() } catch { }
          }
        }
      })
      $script:PetLogTimer.Start()
      Write-PetLog ('ready pid={0} parent={1} scale={2} assets={3}' -f $PID, $ParentPid, $script:ScaleValue, $script:AssetsDir)
      Write-PetEvent 'ready' $script:VisualState
    } catch {
      Write-PetLog ('loaded error: ' + $_.Exception.Message)
    }
  })

  $window.Add_Closed({
    try { $script:StatusTimer.Stop() } catch { }
    try { $script:AnimTimer.Stop() } catch { }
    try { if ($script:PetLogTimer) { $script:PetLogTimer.Stop() } } catch { }
    Write-PetLog 'window closed'
  })

  [void]$window.ShowDialog()
  exit 0
} catch {
  Write-PetLog ('fatal: ' + $_.Exception.Message + ' ' + $_.ScriptStackTrace)
  [Console]::Error.WriteLine('大肥鱼桌面小人启动失败: ' + $_.Exception.Message + ' ' + $_.ScriptStackTrace)
  exit 1
}
