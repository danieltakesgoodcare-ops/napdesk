CLAUDE QUEUE
============
Drop a prompt here while Claude's usage is off, and a model on this computer
drafts an answer. When Claude is back, it checks the drafts and finishes them.

  inbox\    put prompts here (.txt or .md files, one prompt per file)
  drafts\   local model answers, waiting for Claude to check
  done\     prompts that have been drafted
  failed\   prompts that failed 3 times (check worker.log, then move back to inbox\)
  worker.log  what the worker did and when

Add a prompt quickly from PowerShell:
  powershell -File "$HOME\ClaudeQueue\add.ps1" "your prompt here"

The worker runs every 15 minutes on its own (Windows Task Scheduler,
task name "Claude Queue Worker"). Code prompts go to qwen2.5-coder:7b,
everything else to qwen3:8b (or qwen3.5:4b, then qwen3:4b, if it isn't installed).

Limits: local models cannot read your email or calendar, browse the web, or
change your projects. They only write drafts. Claude does the checking and
any sending.

When Claude is back, say: "check the queue"
