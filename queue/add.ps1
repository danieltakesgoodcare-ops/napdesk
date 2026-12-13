# Add a prompt to the local queue:  powershell -File add.ps1 "your prompt here"
param([Parameter(Mandatory, ValueFromRemainingArguments)][string[]]$Text)
$inbox = Join-Path $PSScriptRoot 'inbox'
New-Item -ItemType Directory -Force $inbox | Out-Null
$name = 'prompt_' + (Get-Date -Format 'yyyy-MM-dd_HHmmss') + '_' + [guid]::NewGuid().ToString('N').Substring(0,6) + '.txt'
[IO.File]::WriteAllText((Join-Path $inbox $name), ($Text -join ' '), (New-Object Text.UTF8Encoding $false))
"Queued: $name (a local model will draft it within 15 minutes)"
