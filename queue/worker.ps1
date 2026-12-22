# Local queue worker: answers every prompt in inbox\ with a local Ollama model
# and saves a draft in drafts\ for Claude to check later. Runs on a schedule.
$ErrorActionPreference = 'Stop'
$root   = $PSScriptRoot
$inbox  = Join-Path $root 'inbox'
$drafts = Join-Path $root 'drafts'
$done   = Join-Path $root 'done'
$failed = Join-Path $root 'failed'
$log    = Join-Path $root 'worker.log'
$maxTries = 3
foreach ($d in $inbox, $drafts, $done, $failed) { New-Item -ItemType Directory -Force $d | Out-Null }

# keep the log from growing forever: keep one old copy once it passes 1 MB
if ((Test-Path $log) -and (Get-Item $log).Length -gt 1MB) { Move-Item $log "$log.old" -Force }
function Write-Log($msg) { Add-Content -Encoding utf8 $log "$(Get-Date -Format s)  $msg" }

# only one worker at a time (scheduled run + a manual run could overlap)
$mutex = New-Object Threading.Mutex($false, 'Global\ClaudeQueueWorker')
try { $gotLock = $mutex.WaitOne(0) }
catch [Threading.AbandonedMutexException] { $gotLock = $true }  # last run crashed; take over
if (-not $gotLock) { exit 0 }

# skip files changed in the last 10 seconds: they may still be being written
$jobs = Get-ChildItem $inbox -File |
    Where-Object { $_.Extension -in '.txt', '.md' -and $_.LastWriteTime -lt (Get-Date).AddSeconds(-10) } |
    Sort-Object LastWriteTime
if (-not $jobs) { exit 0 }

$api = 'http://127.0.0.1:11434'
function Test-Ollama { try { Invoke-RestMethod "$api/api/tags" -TimeoutSec 5 } catch { $null } }
$tags = Test-Ollama
if (-not $tags) {
    Start-Process ollama -ArgumentList 'serve' -WindowStyle Hidden
    for ($i = 0; $i -lt 20 -and -not $tags; $i++) { Start-Sleep 3; $tags = Test-Ollama }
    if (-not $tags) { Write-Log 'Ollama is not running; will try again next time.'; exit 1 }
}
$have = @($tags.models | ForEach-Object name | Where-Object { $_ -notmatch 'embed' })
if (-not $have) { Write-Log 'Ollama has no chat models installed; nothing to do.'; exit 1 }

function Get-Model($text) {
    # Everyday words (class, test, function, JSON, script) don't count: they sent study and writing prompts to the coding model.
    $codey = $text -match '(?i)```|\b(coding|source code|codebase|debug|debugging|refactor|regex|python|javascript|typescript|powershell|bash|html|css|sql|java|matlab|verilog|vhdl|arduino)\b|\bc\+\+|\b(write|fix|review)\b.{0,30}\b(code|function|bug|unit tests?)\b'
    if ($codey -and $have -contains 'qwen2.5-coder:7b') { return 'qwen2.5-coder:7b' }
    foreach ($m in 'qwen3:8b', 'qwen3.5:4b', 'qwen3:4b') { if ($have -contains $m) { return $m } }
    return $have[0]
}

foreach ($job in $jobs) {
    $prompt = [IO.File]::ReadAllText($job.FullName)
    if (-not $prompt.Trim()) { Move-Item $job.FullName $done -Force; continue }
    $model = Get-Model $prompt
    Write-Log "Working on $($job.Name) with $model"
    $body = @{
        model  = $model
        stream = $false
        think  = $false
        system = 'You are drafting an answer that Claude will review before the user sees it. Be accurate, complete and plain-spoken. If something is unclear or you are unsure, say so at the end under "Open questions".'
        prompt = $prompt
    } | ConvertTo-Json -Depth 4
    try {
        $resp = Invoke-WebRequest "$api/api/generate" -Method Post -ContentType 'application/json; charset=utf-8' `
                    -Body ([Text.Encoding]::UTF8.GetBytes($body)) -TimeoutSec 1800 -UseBasicParsing
        $reader = New-Object IO.StreamReader($resp.RawContentStream, [Text.Encoding]::UTF8)
        $answer = ($reader.ReadToEnd() | ConvertFrom-Json).response
        # drop any "thinking" the model printed before its real answer
        $answer = ($answer -replace '(?s)^.*</think>\s*', '').Trim()
        if (-not $answer) { throw 'the model gave an empty answer' }
    } catch {
        $err = $_.Exception.Message
        # count tries in a small side file; after $maxTries, park the prompt in failed\
        $triesFile = Join-Path $inbox ".$($job.Name).tries"
        $tries = 1 + [int]((Get-Content $triesFile -ErrorAction SilentlyContinue) -join '')
        Set-Content $triesFile $tries
        if ($tries -ge $maxTries) {
            Move-Item $job.FullName (Join-Path $failed $job.Name) -Force
            Remove-Item $triesFile -Force -ErrorAction SilentlyContinue
            Write-Log "Gave up on $($job.Name) after $tries tries: $err. Moved to failed\"
        } else {
            Write-Log "Failed on $($job.Name) (try $tries of $maxTries): $err"
        }
        continue   # stays in inbox, retried next run
    }
    $stamp = Get-Date -Format 'yyyy-MM-dd_HHmm'
    $out = @"
---
status: needs-claude-check
model: $model
drafted: $(Get-Date -Format s)
source: $($job.Name)
---

## Prompt

$prompt

## Local draft

$answer
"@
    [IO.File]::WriteAllText((Join-Path $drafts "$stamp`_$($job.BaseName).md"), $out, (New-Object Text.UTF8Encoding $false))
    Move-Item $job.FullName (Join-Path $done "$stamp`_$($job.Name)") -Force
    Remove-Item (Join-Path $inbox ".$($job.Name).tries") -Force -ErrorAction SilentlyContinue
    Write-Log "Draft saved for $($job.Name)"
}
$mutex.ReleaseMutex()
