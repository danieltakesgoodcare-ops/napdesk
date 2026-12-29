# Use case: Nap Desk with an Obsidian brain

Nap Desk keeps you working on local models while your cloud AI is out of usage. The weak spot of every hand-over is memory: the local model doesn't know what the cloud AI was doing. A shared folder of notes fixes that, and [Obsidian](https://obsidian.md) is a good window onto it.

**This needs no new code.** Nap Desk doesn't have an Obsidian button. It works because both use plain `.md` files.

## How it goes
1. **The cloud AI writes as it works:** one board with every job, and one short note per project with "Where it stands" at the top.
2. **Its usage runs out.** You open the board in Obsidian and see what's next.
3. **You open Nap Desk** and attach the project's note with 📎 to your first message. The local model now has the background it was missing.
4. **Nap Desk saves the session** as a `.md` file in `ClaudeQueue\sessions`. Open `ClaudeQueue` as a vault too, or keep it inside your vault, and you can read the sessions next to your notes.
5. **The cloud AI comes back,** checks the session, fixes what's wrong and moves the card to Done.

## Why it's better than Nap Desk alone
| | Nap Desk alone | With the notes |
|---|---|---|
| What the local model knows | what you type | the state of the project, from one attached note |
| Picking up later | read the whole session | read the top of one note |
| On your phone | no | yes, if you sync the folder |
| Seeing all open jobs | the queue only | one board for you and every AI |

## Good to know
- Attach one short note, not the whole folder. Small local models lose the thread in long texts.
- Keep passwords and private data out of the notes.
- If you keep `ClaudeQueue` inside a synced vault, back it up first.

A ready template vault, and how to sync it through your own home server: [Obsidian as the brain of my AI helpers](https://github.com/danieltakesgoodcare-ops/ai-lab-2026/tree/main/obsidian-brain).
