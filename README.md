# Nap Desk

**Keep working with local AI models while your cloud AI is out of usage, and have it all checked later.**

Nap Desk is a small app that runs on your own computer. When Claude (or any cloud assistant) hits its usage limit, you open Nap Desk and keep going with the free models on your machine through [Ollama](https://ollama.com). Everything you do in it is saved as a plain file, so when the cloud assistant is back it can read what happened, fix what the small models got wrong, and finish the job.

**▶ [Watch the 1-minute how-to video](https://danieltakesgoodcare-ops.github.io/napdesk/)** ([direct link](docs/how-to.mp4))

![Nap Desk](docs/screenshot.png)

## Two ways to use it

**No home lab? Start here.** Install Nap Desk on your Windows computer. It uses the free models on that computer. [Install](#install-windows).

**Got a home lab? Start here.** Nap Desk runs on a server too, with Ollama included, and you open it from any of your devices over Tailscale. Your laptop does none of the AI work. [How to set it up](https://github.com/danieltakesgoodcare-ops/napdesk/tree/home-server#run-it-on-a-home-server-self-hosted-edition).

## What it does

- **Chat**: talk to a local model. Leave the model box on **Auto** and Nap Desk picks one for each message (a code model for code, a vision model for pictures, a fast one for short questions, a bigger one for hard ones), or pick one yourself.
- **Ask all models**: send one question to the models you tick and compare the answers side by side.
- **Models tab** (1.3): see what's installed, download more free models from a built-in list (or any name from the Ollama library) with a progress bar, remove ones you don't use, and choose which model Auto uses for each kind of message.
- **Attach files** (1.3): add text, code, PDFs or images to a message with 📎 Attach, drag and drop, or paste a screenshot. Images go to a model that can see them. PDFs need the free `pypdf` package (`pip install pypdf`).
- **Code agent**: a local model works in a project folder you pick. It can list, read and search files, write files and run commands.
  - Edits are backed up first, and **Undo this session's file changes** puts the originals back.
  - With auto-approve on, only commands that look at files, check git or run your tests run by themselves, and only inside the project folder. Everything else waits for you to click **Approve**, because any script can delete files.
  - Commands that publish or send things (git push, uploads, deploys, email) never run in Nap Desk. They're held for your cloud assistant to review.
- **Notes for Claude**: leave a note on a session ("check this change, I'm not sure it's right").
- **Saved sessions**: each session is saved to `ClaudeQueue\sessions\` as a `.md` file you can read and a `.json` copy for the app, marked `status: needs-claude-check`.

## Make it better with a shared brain

Let your AIs keep notes in one folder and open it in Obsidian, so a local model can take over where your cloud AI stopped: [the use case, step by step](docs/obsidian-brain.md).

More of my projects: [DAJ](https://danieltakesgoodcare-ops.github.io/daj/), a study app with its own local AI, [Strike Notes](https://danieltakesgoodcare-ops.github.io/strike-notes/about.html), a free notes app, and [what I built with AI in 2026](https://github.com/danieltakesgoodcare-ops/ai-lab-2026).

## How it works

```
 you ──> Nap Desk (127.0.0.1:8765) ──> Ollama (local models)
              │
              └─> ClaudeQueue\sessions\<id>.md   (status: needs-claude-check)
                                │
          cloud assistant back ─┘  reads it, checks the work, fixes or undoes it,
                                   then moves it to ClaudeQueue\completed\
```

- `napdesk.py` is a small web server using only Python's standard library. It listens on `127.0.0.1` only and refuses requests from other hosts or without the page's private token.
- `index.html` is the whole interface.
- The **queue** (`queue/`) is a second, hands-off path. Drop a prompt in `ClaudeQueue\inbox\` (or run `add.ps1 "your prompt"`), and `worker.ps1`, run every 15 minutes by Windows Task Scheduler, writes a local-model draft into `drafts\` for checking later.

### Talking back and forth with your cloud assistant (1.2)

- Press **Send to Claude** to leave a note. Your cloud assistant (Claude Code, for example on a schedule) runs
  `python napdesk.py reply <session id> <reply.txt> [--done]` and its answer appears in purple inside that session, even while the page is open.
  `--done` moves the finished session to `ClaudeQueue\completed\sessions` (it reopens if you write in it again).
- After each check it runs `python napdesk.py checked "<summary>"`, and the box at the top left shows when it last checked, what's waiting, and how many jobs it left in the queue for the local models.

Nothing is sent anywhere except to Ollama on your own computer.

## Install (Windows)

1. Install [Python 3](https://www.python.org/downloads/) and [Ollama](https://ollama.com), then pull a model or two:
   ```
   ollama pull qwen3:8b
   ollama pull qwen2.5-coder:7b
   ```
2. Download this repository (Code → Download ZIP) and unzip it anywhere.
3. Double-click `napdesk.cmd`. Nap Desk opens in your browser at http://127.0.0.1:8765. If it doesn't, the reason is in `%USERPROFILE%\ClaudeQueue\napdesk.log`.

Optional, for the queue: copy the files in `queue/` to `%USERPROFILE%\ClaudeQueue\` and add a Task Scheduler task that runs `powershell -NoProfile -ExecutionPolicy Bypass -File %USERPROFILE%\ClaudeQueue\worker.ps1` every 15 minutes.

Settings (environment variables): `NAPDESK_PORT` (default 8765, moves to the next free port if busy) and `NAPDESK_HOME` (where sessions are saved, default `%USERPROFILE%\ClaudeQueue`).

Nap Desk works on macOS and Linux too (run `python3 napdesk.py`); the queue worker is Windows-only.

## Claude Code plugin

Two skills for [Claude Code](https://claude.com/claude-code): `check-nap-desk` checks and finishes what the local models did, `hand-to-local` lines up work for them to save usage. In Claude Code:

```
/plugin marketplace add danieltakesgoodcare-ops/napdesk
/plugin install nap-desk@napdesk
```

The plugin only holds instructions. Nap Desk itself is installed as described above.

## Tests

```
python -m unittest discover tests
```

## Limits

Local 7–8B models make mistakes, especially in the code agent. Keep auto-approve off on projects that matter, and treat everything Nap Desk makes as a draft until it's been checked. The held-command list is a strong safeguard, not a guarantee.

## License

MIT. Made by Daniel Johnson.
