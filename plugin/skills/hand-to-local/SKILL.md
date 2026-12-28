---
name: hand-to-local
description: Hand bulk or low-stakes work to the user's local models through Nap Desk's queue to save Claude usage. Use when the user asks to save usage, to queue something for the local models, or to line up work before a usage limit.
---

# Hand work to the local models

The queue is the `inbox` folder in `NAPDESK_HOME`, or in `ClaudeQueue` in the user's home folder. If it doesn't exist, say that the queue isn't set up and stop.

**Good for the queue:** first drafts, summaries of text you paste in, rewording, lists of ideas, boilerplate code.

**Keep these yourself:** facts that must be right, anything needing the web, email or the user's accounts, changes across a project, and anything private the user didn't choose to queue.

1. Write one `.txt` file per job, UTF-8, with a clear name. The model sees only that file, so put in everything it needs: the task, the source text, the form of the answer and its length.
2. Start the file with `From Claude:` so the user can tell it from their own prompts. Never overwrite a file that is already there.
3. Tell the user what you queued. A worker writes the results to `drafts`, and nothing counts as finished until the `check-nap-desk` skill has checked it.
