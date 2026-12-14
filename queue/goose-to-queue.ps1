# Copies new or updated Goose sessions into the Claude Queue so Claude reviews them like Nap Desk sessions.
# Set up by Claude 2026-12-13. Run every 15 minutes by the Windows task "Goose to Claude Queue".
# Each Goose session becomes sessions\goose_<id>.md with "status: needs-claude-check".
# goose-seen.json remembers which sessions (and which version of each) were already copied.
param([switch]$MarkAllSeen)
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$sessions = Join-Path $root 'sessions'
$seenFile = Join-Path $root 'goose-seen.json'
$log = Join-Path $root 'goose-to-queue.log'
function Write-Log($m) { Add-Content -LiteralPath $log -Value "$(Get-Date -Format s) $m" -Encoding utf8 }

$goose = (Get-Command goose -ErrorAction SilentlyContinue).Source
if (-not $goose) { Write-Log 'goose not found on PATH'; exit 0 }
New-Item -ItemType Directory -Force $sessions | Out-Null

$seen = @{}
if (Test-Path $seenFile) { (Get-Content $seenFile -Raw | ConvertFrom-Json).PSObject.Properties | ForEach-Object { $seen[$_.Name] = $_.Value } }

try { $list = @((& $goose session list --format json 2>$null | Out-String | ConvertFrom-Json) | ForEach-Object { $_ }) }
catch { Write-Log "couldn't list sessions: $_"; exit 0 }

$utf8 = New-Object Text.UTF8Encoding $false
foreach ($s in $list) {
  $id = [string]$s.id; $stamp = [string]$s.updated_at
  if (-not $id -or $seen[$id] -eq $stamp) { continue }
  if (-not $MarkAllSeen) {
    $tmp = Join-Path $env:TEMP "goose_$id.md"
    try { & $goose session export --session-id $id --format markdown -o $tmp 2>$null | Out-Null } catch { Write-Log "export failed for ${id}: $_"; continue }
    if (-not (Test-Path $tmp)) { Write-Log "export made no file for $id"; continue }
    $body = Get-Content $tmp -Raw; Remove-Item $tmp -ErrorAction SilentlyContinue
    $head = @(
      '---', 'status: needs-claude-check', "title: $($s.name)", "started: $($s.created_at)", "updated: $stamp",
      "project: $($s.working_dir)", 'app: Goose', "goose_session: $id", '---', '',
      "# Goose session: $($s.name)", '',
      '> Goose keeps no backups of files it changes. To check its edits, look at the project folder above',
      '> (git diff if it is a git repository) and run the project''s tests.', '')
    [IO.File]::WriteAllText((Join-Path $sessions "goose_$id.md"), (($head -join "`r`n") + $body), $utf8)
    Write-Log "copied $id ($($s.name))"
  }
  $seen[$id] = $stamp
}
[IO.File]::WriteAllText($seenFile, ($seen | ConvertTo-Json), $utf8)
