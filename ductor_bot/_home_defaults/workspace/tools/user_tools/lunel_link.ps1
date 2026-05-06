param(
  [Parameter(Position = 0)]
  [string] $Action = "status",
  [string] $RootDir = "C:\FORMAZIONE_APP",
  [string] $SessionId = "",
  [string] $ExtraPorts = "3000,15173",
  [string] $DuctorHome = "$env:USERPROFILE\.ductor",
  [switch] $New,
  [switch] $ForceLink,
  [switch] $NoDoubleControl,
  [switch] $Visible,
  [switch] $DebugLog,
  [switch] $InternalStopExisting
)

$ErrorActionPreference = "Stop"
$allowedActions = @("status", "start", "stop", "reconnect", "_worker-start", "_worker-stop")
if ($allowedActions -notcontains $Action) {
  throw "Unsupported action '$Action'. Use: status, start, stop, reconnect."
}

$statePath = Join-Path $DuctorHome "lunel-link-state.json"
$logsDir = Join-Path $DuctorHome "logs"
$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$outPath = Join-Path $logsDir "lunel-ai-linked-$stamp.out.log"
$errPath = Join-Path $logsDir "lunel-ai-linked-$stamp.err.log"

function Get-LunelSessionCode([string] $TargetRootDir) {
  $configPath = Join-Path $env:APPDATA "lunel\config.json"
  if (-not (Test-Path $configPath)) { return $null }
  try {
    $config = Get-Content -Raw -Path $configPath | ConvertFrom-Json
    foreach ($session in @($config.sessions)) {
      if ($TargetRootDir -and $session.rootDir -eq $TargetRootDir) { return $session.sessionCode }
    }
    if (-not $TargetRootDir -and $config.sessions.Count -gt 0) { return $config.sessions[0].sessionCode }
  } catch {
    return $null
  }
  return $null
}

function Get-SessionCodeFromLog([string] $LogPath) {
  if (-not $LogPath -or -not (Test-Path $LogPath)) { return $null }
  try {
    $match = Select-String -Path $LogPath -Pattern "Session code:\s*(\S+)" | Select-Object -Last 1
    if ($match -and $match.Matches.Count -gt 0) { return $match.Matches[0].Groups[1].Value }
  } catch {
    return $null
  }
  return $null
}

function Normalize-PathText([string] $Value) {
  if (-not $Value) { return "" }
  try { return ([System.IO.Path]::GetFullPath($Value)).TrimEnd("\").ToLowerInvariant() }
  catch { return $Value.Trim().TrimEnd("\").ToLowerInvariant() }
}

function Get-DuctorCodexSessionId([string] $TargetRootDir) {
  $sessionsPath = Join-Path $DuctorHome "sessions.json"
  if (-not (Test-Path $sessionsPath)) { return "" }
  try {
    $target = Normalize-PathText $TargetRootDir
    $data = Get-Content -Raw -Path $sessionsPath | ConvertFrom-Json
    $matches = @()
    foreach ($entry in @($data.PSObject.Properties.Value)) {
      $repoPath = [string] $entry.repo_path
      if ($target -and (Normalize-PathText $repoPath) -ne $target) { continue }
      $codex = $entry.provider_sessions.codex
      $id = [string] $codex.session_id
      if (-not $id) { continue }
      $matches += [pscustomobject]@{ id = $id; updated = [string] $entry.last_active }
    }
    return ($matches | Sort-Object updated -Descending | Select-Object -First 1).id
  } catch {
    return ""
  }
}

if (-not $SessionId) {
  $SessionId = Get-DuctorCodexSessionId $RootDir
}

function Read-State() {
  if (-not (Test-Path $statePath)) { return $null }
  try { return Get-Content -Raw -Path $statePath | ConvertFrom-Json } catch { return $null }
}

function Write-State($Status, $Extra) {
  New-Item -ItemType Directory -Force -Path $DuctorHome | Out-Null
  $payload = @{
    status = $Status
    updated_at = (Get-Date).ToString("o")
    root_dir = $RootDir
    session_id = $SessionId
    session_code = Get-LunelSessionCode $RootDir
    extra_ports = $ExtraPorts
    stdout = $outPath
    stderr = $errPath
  }
  foreach ($key in $Extra.Keys) { $payload[$key] = $Extra[$key] }
  $payload | ConvertTo-Json -Depth 5 | Set-Content -Path $statePath -Encoding UTF8
}

function Stop-LunelProcesses() {
  $stopped = @()
  Get-CimInstance Win32_Process |
    Where-Object { $_.CommandLine -like "*lunel-cli*" -or $_.CommandLine -like "*lunel-pty*" } |
    ForEach-Object {
      $stopped += [int] $_.ProcessId
      Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
    }
  return $stopped
}

function Show-Status() {
  $state = Read-State
  if ($null -eq $state) {
    @{ status = "missing"; state = $statePath; lunel_alive = $false } | ConvertTo-Json -Depth 4
    return
  }
  $pidAlive = $false
  if ($state.lunel_pid) {
    $pidAlive = [bool](Get-Process -Id ([int] $state.lunel_pid) -ErrorAction SilentlyContinue)
  }
  $sessionCode = Get-SessionCodeFromLog $state.stdout
  if (-not $sessionCode) { $sessionCode = $state.session_code }
  if (-not $sessionCode) { $sessionCode = Get-LunelSessionCode $state.root_dir }
  @{
    status = $state.status
    lunel_pid = $state.lunel_pid
    lunel_alive = $pidAlive
    session_code = $sessionCode
    session_id = $state.session_id
    root_dir = $state.root_dir
    double_control = $state.double_control
    force_link = $state.force_link
    stdout = $state.stdout
    stderr = $state.stderr
    updated_at = $state.updated_at
  } | ConvertTo-Json -Depth 4
}

function Start-SelfWorker([string] $WorkerAction, [bool] $StopExisting) {
  $args = @(
    "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $PSCommandPath,
    $WorkerAction,
    "-RootDir", $RootDir,
    "-ExtraPorts", $ExtraPorts,
    "-DuctorHome", $DuctorHome
  )
  if ($SessionId) { $args += @("-SessionId", $SessionId) }
  if ($New) { $args += "-New" }
  if ($ForceLink) { $args += "-ForceLink" }
  if ($NoDoubleControl) { $args += "-NoDoubleControl" }
  if ($Visible) { $args += "-Visible" }
  if ($DebugLog) { $args += "-DebugLog" }
  if ($StopExisting) { $args += "-InternalStopExisting" }
  $proc = Start-Process -FilePath "powershell.exe" -ArgumentList $args -WindowStyle Hidden -PassThru
  @{
    status = if ($WorkerAction -eq "_worker-stop") { "stop-worker-launched" } else { "worker-launched" }
    worker_pid = $proc.Id
    state = $statePath
    updated_at = (Get-Date).ToString("o")
  } | ConvertTo-Json -Depth 4
}

function Start-LunelDetached() {
  New-Item -ItemType Directory -Force -Path $logsDir | Out-Null
  Write-State "worker-starting" @{}
  if ($InternalStopExisting) { Stop-LunelProcesses | Out-Null }

  $lunelCmd = (Get-Command lunel-cli.cmd -ErrorAction Stop).Source
  $lunelArgs = @()
  if ($New) { $lunelArgs += "--new" }
  if ($DebugLog) { $lunelArgs += "--debug" }
  if ($ExtraPorts.Trim()) {
    $lunelArgs += "--extra-ports"
    $lunelArgs += $ExtraPorts
  }

  $doubleControl = -not [bool] $NoDoubleControl
  $forceValue = if ($doubleControl -or $ForceLink) { "1" } else { "0" }
  $ductorSessionsPath = Join-Path $DuctorHome "sessions.json"
  $doubleValue = if ($doubleControl) { "1" } else { "0" }
  if ($Visible) {
    $argLine = $lunelArgs -join " "
    $psCommand = @(
      "`$env:LUNEL_DUCTOR_SESSIONS_PATH = '$ductorSessionsPath'",
      "`$env:LUNEL_DUCTOR_DOUBLE_CONTROL = '$doubleValue'",
      "`$env:LUNEL_SHOW_SAVED_QR = '1'",
      "`$env:LUNEL_CODEX_LINK_SESSION_ID = '$SessionId'",
      "`$env:LUNEL_CODEX_LINK_TITLE = 'Telegram Bot Codex'",
      "`$env:LUNEL_CODEX_FORCE_LINK = '$forceValue'",
      "`$env:NODE_NO_WARNINGS = '1'",
      "& '$lunelCmd' $argLine 2>> '$errPath' | Tee-Object -FilePath '$outPath' -Append"
    ) -join "; "
    $proc = Start-Process -FilePath "powershell.exe" `
      -ArgumentList @("-NoExit", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", $psCommand) `
      -WorkingDirectory $RootDir `
      -PassThru
  } else {
    $script = "set LUNEL_DUCTOR_SESSIONS_PATH=$ductorSessionsPath&& set LUNEL_DUCTOR_DOUBLE_CONTROL=$doubleValue&& set LUNEL_SHOW_SAVED_QR=1&& set LUNEL_CODEX_LINK_SESSION_ID=$SessionId&& set LUNEL_CODEX_LINK_TITLE=Telegram Bot Codex&& set LUNEL_CODEX_FORCE_LINK=$forceValue&& set NODE_NO_WARNINGS=1&& `"$lunelCmd`" " + ($lunelArgs -join " ")
    $proc = Start-Process -FilePath "cmd.exe" `
      -ArgumentList @("/c", $script) `
      -WorkingDirectory $RootDir `
      -RedirectStandardOutput $outPath `
      -RedirectStandardError $errPath `
      -PassThru
  }

  Write-State "started" @{
    lunel_pid = $proc.Id
    new_pairing = [bool] $New
    double_control = $doubleControl
    force_link = $forceValue -eq "1"
    visible = [bool] $Visible
  }
}

switch ($Action) {
  "status" { Show-Status }
  "start" { Start-SelfWorker "_worker-start" $false }
  "stop" { Start-SelfWorker "_worker-stop" $false }
  "reconnect" { Start-SelfWorker "_worker-start" $true }
  "_worker-start" { Start-LunelDetached }
  "_worker-stop" {
    $stopped = Stop-LunelProcesses
    Write-State "stopped" @{ stopped_pids = $stopped }
  }
}
