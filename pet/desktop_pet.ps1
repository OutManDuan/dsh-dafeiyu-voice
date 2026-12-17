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
# 并显示语音助手当前是 待命/等待/工作/回复 等状态。图片直接使用用户提供的参考图
# （tools/make_pet_art.py 去白底到 pet/assets/character.png，不重画角色）；
# 不依赖任何第三方运行时（Windows PowerShell 5.1 自带 WPF）。

$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false) } catch { }

Add-Type -AssemblyName PresentationFramework
Add-Type -AssemblyName PresentationCore
Add-Type -AssemblyName WindowsBase

$script:BaseWidth = 264
$script:BaseHeight = 338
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
    Main = '待命中'; Sub = '不工作 · 喊“大肥鱼”唤醒'; Bubble = '待命中…'
    Accent = '#7C8DB5'; BubbleBg = '#EEF2FB'; BubbleFg = '#2B355B'
  }
  'waiting' = @{
    Main = '等待中'; Sub = '在听 · 说完请带 over'; Bubble = '我在听～'
    Accent = '#1AA6B7'; BubbleBg = '#E5FAFD'; BubbleFg = '#14525E'
  }
  'working' = @{
    Main = '工作中'; Sub = '正在思考，请稍等'; Bubble = '让我想想…'
    Accent = '#E39A2B'; BubbleBg = '#FFF5E2'; BubbleFg = '#6A4A16'
  }
  'replying' = @{
    Main = '回复中'; Sub = '正在为你朗读回复'; Bubble = '♪ 正在说～'
    Accent = '#2EAD7C'; BubbleBg = '#E6F9F0'; BubbleFg = '#165542'
  }
  'starting' = @{
    Main = '启动中'; Sub = '语音助手正在准备'; Bubble = '马上就好…'
    Accent = '#887AE0'; BubbleBg = '#F0EDFF'; BubbleFg = '#403884'
  }
  'error' = @{
    Main = '出错了'; Sub = '看看 DSH 里的提示'; Bubble = '呜…'
    Accent = '#D95669'; BubbleBg = '#FFEAEF'; BubbleFg = '#782C39'
  }
  'paused' = @{
    Main = '已暂停'; Sub = '桌面小人休息中'; Bubble = '已暂停…'
    Accent = '#8B99AE'; BubbleBg = '#EEF2F7'; BubbleFg = '#344054'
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
      if ($null -ne $Status) { $detail = [string]$Status.detail }
      if ($detail -match '退下|超时') { return '已退下 · 喊“大肥鱼”唤醒' }
      return '不工作 · 喊“大肥鱼”唤醒'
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

$script:CharacterImage = $null
function Load-PetCharacter {
  $path = Join-Path $script:AssetsDir 'character.png'
  if (-not (Test-Path -LiteralPath $path)) { throw "缺少桌面小人图片: $path" }
  $bitmap = New-Object System.Windows.Media.Imaging.BitmapImage
  $bitmap.BeginInit()
  $bitmap.CacheOption = [System.Windows.Media.Imaging.BitmapCacheOption]::OnLoad
  $bitmap.UriSource = New-Object System.Uri($path)
  $bitmap.EndInit()
  $bitmap.Freeze()
  $script:CharacterImage = $bitmap
}

function Apply-PetVisual {
  param([string]$VisualState, $Status)
  if (-not $script:StateInfo.ContainsKey($VisualState)) { $VisualState = 'idle' }
  $info = $script:StateInfo[$VisualState]
  $script:VisualState = $VisualState
  $script:StatusObject = $Status
  $script:AnimationClock = 0.0
  $script:Ui.MainText.Text = $info.Main
  $script:Ui.SubText.Text = Get-Subtitle $VisualState $Status
  $script:Ui.BubbleText.Text = $info.Bubble
  $script:Ui.Pill.Background = Get-PetBrush $info.Accent
  $script:Ui.Bubble.Background = Get-PetBrush $info.BubbleBg
  $script:Ui.Bubble.BorderBrush = Get-PetBrush $info.Accent
  $script:Ui.BubbleDot.Fill = Get-PetBrush $info.Accent
  $script:Ui.BubbleText.Foreground = Get-PetBrush $info.BubbleFg
  $script:Ui.PulseDot.Fill = Get-PetBrush '#FFFFFF'
  $script:Ui.Halo.Fill = Get-PetBrush $info.Accent
  $script:Ui.Halo.Opacity = switch ($VisualState) {
    'replying' { 0.21 }
    'working' { 0.17 }
    'waiting' { 0.16 }
    'error' { 0.14 }
    default { 0.10 }
  }
  foreach ($bar in $script:Bars) { $bar.Background = Get-PetBrush $info.Accent }
  if ($VisualState -eq 'replying') {
    $script:Ui.BubbleBars.Visibility = [System.Windows.Visibility]::Visible
  } else {
    $script:Ui.BubbleBars.Visibility = [System.Windows.Visibility]::Collapsed
  }
  $script:Ui.CharImage.Source = $script:CharacterImage
  if ($script:CharRotate) { $script:CharRotate.Angle = 0.0 }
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
        Width="264" Height="338"
        WindowStyle="None" AllowsTransparency="True" Background="Transparent"
        Topmost="True" ShowInTaskbar="False" ShowActivated="False"
        ResizeMode="NoResize" WindowStartupLocation="Manual" SizeToContent="Manual">
  <Viewbox Stretch="Uniform">
    <Grid Width="264" Height="338">
      <Grid.RowDefinitions>
        <RowDefinition Height="56"/>
        <RowDefinition Height="224"/>
        <RowDefinition Height="58"/>
      </Grid.RowDefinitions>
      <Border x:Name="Bubble" Grid.Row="0" HorizontalAlignment="Center" VerticalAlignment="Bottom"
              CornerRadius="15,15,15,5" Padding="14,7,16,8" BorderThickness="1.5"
              Background="#EEF2FB" BorderBrush="#7C8DB5" Margin="0,0,0,4">
        <Border.Effect>
          <DropShadowEffect BlurRadius="12" ShadowDepth="2" Opacity="0.18" Color="#1B2444"/>
        </Border.Effect>
        <StackPanel Orientation="Horizontal" VerticalAlignment="Center">
          <Ellipse x:Name="BubbleDot" Width="7" Height="7" Margin="0,1,7,0" VerticalAlignment="Center" Fill="#7C8DB5"/>
          <TextBlock x:Name="BubbleText" Text="Zzz…" FontFamily="Microsoft YaHei UI" FontSize="13"
                     FontWeight="SemiBold" Foreground="#2B355B" VerticalAlignment="Center"/>
          <StackPanel x:Name="BubbleBars" Orientation="Horizontal" Visibility="Collapsed"
                      VerticalAlignment="Center" Margin="8,1,0,0">
            <Border x:Name="Bar0" Width="3" Height="6" CornerRadius="1.5" Background="#2EAD7C" Margin="1.5,0"/>
            <Border x:Name="Bar1" Width="3" Height="12" CornerRadius="1.5" Background="#2EAD7C" Margin="1.5,0"/>
            <Border x:Name="Bar2" Width="3" Height="8" CornerRadius="1.5" Background="#2EAD7C" Margin="1.5,0"/>
          </StackPanel>
        </StackPanel>
      </Border>
      <Ellipse x:Name="Halo" Grid.Row="1" Width="204" Height="204" Fill="#7C8DB5" Opacity="0.14"
               HorizontalAlignment="Center" VerticalAlignment="Center" IsHitTestVisible="False">
        <Ellipse.Effect>
          <BlurEffect Radius="28" RenderingBias="Quality"/>
        </Ellipse.Effect>
      </Ellipse>
      <Image x:Name="CharImage" Grid.Row="1" Stretch="Uniform" MaxWidth="238" MaxHeight="224"
             HorizontalAlignment="Center" VerticalAlignment="Center"
             RenderOptions.BitmapScalingMode="HighQuality" Cursor="SizeAll" RenderTransformOrigin="0.5,0.86">
        <Image.Effect>
          <DropShadowEffect BlurRadius="14" ShadowDepth="4" Opacity="0.28" Color="#111C3B"/>
        </Image.Effect>
      </Image>
      <Border x:Name="Pill" Grid.Row="2" HorizontalAlignment="Center" VerticalAlignment="Center"
              CornerRadius="22" Padding="14,6,20,8" Background="#7C8DB5">
        <Border.Effect>
          <DropShadowEffect BlurRadius="12" ShadowDepth="3" Opacity="0.22" Color="#111C3B"/>
        </Border.Effect>
        <StackPanel Orientation="Horizontal" VerticalAlignment="Center">
          <Grid Width="16" Height="16" VerticalAlignment="Center" Margin="0,1,9,0">
            <Ellipse Fill="#3DFFFFFF" Width="16" Height="16"/>
            <Ellipse x:Name="PulseDot" Width="9" Height="9" Fill="White" HorizontalAlignment="Center"
                     VerticalAlignment="Center" RenderTransformOrigin="0.5,0.5">
              <Ellipse.RenderTransform>
                <ScaleTransform ScaleX="1" ScaleY="1"/>
              </Ellipse.RenderTransform>
            </Ellipse>
          </Grid>
          <StackPanel>
            <TextBlock x:Name="MainText" Text="待命中" Foreground="White" FontFamily="Microsoft YaHei UI"
                       FontSize="15" FontWeight="Bold" Margin="0,-1,0,0"/>
            <TextBlock x:Name="SubText" Text="不工作 · 喊“大肥鱼”唤醒" Foreground="#EBFFFFFF"
                       FontFamily="Microsoft YaHei UI" FontSize="10.5" Margin="0,1,0,0"/>
          </StackPanel>
        </StackPanel>
      </Border>
    </Grid>
  </Viewbox>
</Window>
'@

try {
  Load-PetCharacter
  $window = [System.Windows.Markup.XamlReader]::Parse($xaml)
  $script:Window = $window
  $script:Ui = @{
    Bubble = $window.FindName('Bubble')
    BubbleDot = $window.FindName('BubbleDot')
    BubbleText = $window.FindName('BubbleText')
    BubbleBars = $window.FindName('BubbleBars')
    Bar0 = $window.FindName('Bar0')
    Bar1 = $window.FindName('Bar1')
    Bar2 = $window.FindName('Bar2')
    CharImage = $window.FindName('CharImage')
    Halo = $window.FindName('Halo')
    Pill = $window.FindName('Pill')
    PulseDot = $window.FindName('PulseDot')
    MainText = $window.FindName('MainText')
    SubText = $window.FindName('SubText')
  }
  $script:Bars = @($script:Ui.Bar0, $script:Ui.Bar1, $script:Ui.Bar2)
  $script:Ui.CharImage.Source = $script:CharacterImage

  # Animate the untouched reference illustration with a gentle breathing bob
  # (and a small wiggle while replying) instead of redrawing different poses.
  $script:CharTranslate = New-Object System.Windows.Media.TranslateTransform
  $script:CharRotate = New-Object System.Windows.Media.RotateTransform
  $transformGroup = New-Object System.Windows.Media.TransformGroup
  $transformGroup.Children.Add($script:CharTranslate) | Out-Null
  $transformGroup.Children.Add($script:CharRotate) | Out-Null
  $script:Ui.CharImage.RenderTransform = $transformGroup
  $window.Width = $script:BaseWidth * $script:ScaleValue
  $window.Height = $script:BaseHeight * $script:ScaleValue
  $window.Topmost = $true
  $window.ShowActivated = $false

  $script:VisualState = ''
  $script:AnimationClock = 0.0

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
  $script:Ui.Bubble.ContextMenu = $menu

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
      $t = $script:AnimationClock
      $current = $script:VisualState
      if (-not $current -or -not $script:StateInfo.ContainsKey($current)) { return }

      $amplitude = switch ($current) {
        'replying' { 3.0 }
        'waiting' { 2.0 }
        'working' { 1.2 }
        'starting' { 1.0 }
        'error' { 0.6 }
        default { 1.5 }
      }
      $speed = switch ($current) {
        'replying' { 4.8 }
        'waiting' { 2.4 }
        'working' { 3.4 }
        'idle' { 1.6 }
        default { 2.0 }
      }
      # Gentle breathing bob (faster when replying, slower while idle).
      $script:CharTranslate.Y = [Math]::Sin($t * $speed) * $amplitude
      $pulse = 0.78 + 0.22 * [Math]::Sin($t * 4.2)
      $script:Ui.PulseDot.RenderTransform.ScaleX = $pulse
      $script:Ui.PulseDot.RenderTransform.ScaleY = $pulse

      if ($current -eq 'replying') {
        # Small happy wiggle and animated speaking bars in the bubble.
        $script:CharRotate.Angle = [Math]::Sin($t * 4.8) * 1.7
        for ($i = 0; $i -lt $script:Bars.Count; $i++) {
          $script:Bars[$i].Height = 4.0 + [Math]::Abs([Math]::Sin($t * 8.5 + $i * 1.15)) * 11.0
        }
      } else {
        $script:CharRotate.Angle = 0.0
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
