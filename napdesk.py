"""Nap Desk: one place to use every local model (chat, ask-all, coding agent)
while Claude is out of usage. Everything is saved to ClaudeQueue\\sessions so
Claude can review it later.

Run:  python napdesk.py   (or double-click the Nap Desk desktop icon)
Only standard-library Python; talks to Ollama on this computer only.
"""
import json
import logging
import logging.handlers
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

VERSION = "1.4"
PORT = int(os.environ.get("NAPDESK_PORT", "8765"))
ALLOWED_HOSTS = {"127.0.0.1", "localhost"}  # opt-in remote access: add a Tailscale host below
BIND = os.environ.get("NAPDESK_BIND", "127.0.0.1")  # 0.0.0.0 inside a container, behind a Tailscale proxy
_extra_host = os.environ.get("NAPDESK_ALLOWED_HOST", "").strip().lower()
if _extra_host:
    ALLOWED_HOSTS.add(_extra_host)
HERE = Path(__file__).resolve().parent
QUEUE = Path(os.environ.get("NAPDESK_HOME") or (Path.home() / "ClaudeQueue"))
SESSIONS = QUEUE / "sessions"
COMPLETED = QUEUE / "completed" / "sessions"   # sessions Claude has finished with
CLAUDE_STATUS = QUEUE / "claude-status.json"   # Claude writes this after each check
OLLAMA = os.environ.get("NAPDESK_OLLAMA") or "http://127.0.0.1:11434"
TOKEN = secrets.token_hex(16)
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".next", ".idea", ".vs"}
MAX_READ = 120_000
MAX_BODY = 32 * 1024 * 1024          # biggest request the page may send
MAX_SEARCH_FILES = 5000              # search stops after this many files
CMD_TIMEOUT = 180                    # seconds a command may run
NO_WINDOW = 0x08000000 if os.name == "nt" else 0
NEW_GROUP = 0x00000200 if os.name == "nt" else 0   # CREATE_NEW_PROCESS_GROUP

log = logging.getLogger("napdesk")


def setup_logging():
    """pythonw has no console, so every error goes to ClaudeQueue\\napdesk.log."""
    try:
        QUEUE.mkdir(parents=True, exist_ok=True)
        h = logging.handlers.RotatingFileHandler(QUEUE / "napdesk.log", maxBytes=1_000_000,
                                                 backupCount=2, encoding="utf-8")
        h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(h)
        log.setLevel(logging.INFO)
    except OSError:
        pass


def atomic_write(path: Path, text: str, encoding="utf-8"):
    """Write to a temp file, then swap it in, so a crash never leaves half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    tmp.write_text(text, encoding=encoding, newline="")
    for attempt in range(6):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:  # Windows: someone (antivirus, the worker) has it open
            if attempt == 5:
                tmp.unlink(missing_ok=True)
                raise
            time.sleep(0.2 * (attempt + 1))


# ---------- helpers ----------
def inside(root: str, rel: str) -> Path:
    """Resolve rel under root; refuse anything outside the project folder."""
    base = Path(root).resolve()
    if not base.is_dir():
        raise ValueError(f"Project folder not found: {root}")
    p = (base / (rel or ".")).resolve()
    if p != base and base not in p.parents:
        raise ValueError("That path is outside the project folder.")
    return p


def safe_id(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9_\-]", "", s or "")[:80]


def ollama_up() -> bool:
    try:
        with urllib.request.urlopen(OLLAMA + "/api/tags", timeout=3):
            return True
    except Exception:
        return False


_ollama_lock = threading.Lock()


def ensure_ollama() -> bool:
    """Start Ollama if it isn't running. The lock stops two requests from
    starting two copies of it at the same time."""
    if ollama_up():
        return True
    with _ollama_lock:
        if ollama_up():  # another request started it while we waited
            return True
        log.info("Ollama not answering; starting 'ollama serve'")
        try:
            subprocess.Popen(["ollama", "serve"], creationflags=NO_WINDOW,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception as e:
            log.error("Could not start Ollama: %s", e)
            return False
        for _ in range(30):
            time.sleep(1)
            if ollama_up():
                return True
    log.error("Ollama did not come up within 30 seconds")
    return False


# ---------- tools for the coding agent ----------
def tool_list(root, path=".", **_):
    base = inside(root, path)
    out, count = [], 0
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        rel = Path(dirpath).relative_to(Path(root).resolve())
        depth = len(rel.parts) - len(Path(path).parts) if path not in (".", "") else len(rel.parts)
        if depth > 3:
            dirnames[:] = []
            continue
        for f in sorted(filenames):
            out.append(str((rel / f).as_posix()))
            count += 1
            if count >= 400:
                out.append("... (list cut at 400 files)")
                return "\n".join(out)
    return "\n".join(out) or "(empty folder)"


def tool_read(root, path, **_):
    p = inside(root, path)
    if not p.is_file():
        return f"No file at {path}"
    data = p.read_bytes()[:MAX_READ]
    text = data.decode("utf-8-sig", errors="replace")
    if len(data) == MAX_READ:
        text += "\n... (file cut off here)"
    return text


def tool_search(root, pattern, **_):
    base = inside(root, ".")
    try:
        rx = re.compile(pattern, re.I)
    except re.error:
        rx = re.compile(re.escape(pattern), re.I)
    hits, scanned = [], 0
    for dirpath, dirnames, filenames in os.walk(base):
        dp = Path(dirpath)
        dirnames[:] = [
            d for d in dirnames
            if d not in SKIP_DIRS and not (dp / d).is_symlink()
            and ((dp / d).resolve() == base or base in (dp / d).resolve().parents)
        ]
        for f in filenames:
            fp = dp / f
            scanned += 1
            if scanned > MAX_SEARCH_FILES:
                return ("\n".join(hits) + "\n" if hits else "") + \
                    f"... (stopped after {MAX_SEARCH_FILES} files; search a smaller folder or a more exact pattern)"
            try:
                rp = fp.resolve()
                if fp.is_symlink() or (rp != base and base not in rp.parents):
                    continue
                if rp.stat().st_size > 1_000_000:
                    continue
                raw = rp.read_bytes()
                if b"\0" in raw[:4096]:  # skip binary files
                    continue
                for i, line in enumerate(raw.decode("utf-8", errors="ignore").splitlines(), 1):
                    if rx.search(line):
                        hits.append(f"{fp.relative_to(base).as_posix()}:{i}: {line.strip()[:200]}")
                        if len(hits) >= 80:
                            return "\n".join(hits) + "\n... (more matches not shown)"
            except OSError:
                continue
    return "\n".join(hits) or "No matches."


def tool_write(root, path, content, session="", **_):
    base = inside(root, ".")
    p = inside(root, path)
    rel_parts = p.relative_to(base).parts
    if any(part.lower() == ".git" for part in rel_parts):
        raise ValueError("Refused: cannot write inside .git/.")
    existed = p.is_file()
    backup = ""
    if existed and session:
        bdir = SESSIONS / f"{safe_id(session)}_backups"
        b = bdir / base.name / p.relative_to(base)
        if not b.exists():  # keep the ORIGINAL from before this session
            b.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, b)
        backup = str(b)
    if p.is_dir():
        raise ValueError(f"{path} is a folder, not a file.")
    atomic_write(p, content if isinstance(content, str) else str(content))
    return {"result": f"{'Updated' if existed else 'Created'} {path} ({len(content)} characters).",
            "backup": backup, "created": not existed, "path": p.relative_to(base).as_posix()}


# Anything that publishes or sends outside this computer never runs in Nap
# Desk, even with auto-approve: it's held for Claude to review and run later.
PUBLISH = re.compile(
    r"\bgit\b[^;|&\n]*\bpush\b"
    r"|\bgh\s+(pr|release|repo|issue|gist|workflow|api)\b"
    r"|\b(npm|yarn|pnpm|cargo|dotnet\s+nuget)\s+(publish|push)\b"
    r"|\btwine\s+upload\b|\bdocker\s+push\b"
    r"|\b(vercel|netlify|firebase|wrangler|fly|heroku|surge)\b"
    r"|\bSend-MailMessage\b|\bSmtpClient\b|\bscp\b|\brsync\b|\bsftp\b|\bftp\b|\bssh\b"
    r"|\bStart-BitsTransfer\b|\baws\s+s3\s+(cp|sync|mv)\b|\bgsutil\s+(cp|rsync|mv)\b|\baz\s+storage\b"
    r"|\b(Invoke-WebRequest|Invoke-RestMethod|iwr|irm|curl|curl\.exe|wget)\b[^\n]*-(Method|X)\s*\"?'?(POST|PUT|PATCH|DELETE)"
    r"|\b(Invoke-WebRequest|Invoke-RestMethod|iwr|irm)\b[^\n]*-(Body|InFile|Form)\b"
    r"|\b(curl|curl\.exe)\b[^\n]*\s(-d|--data\S*|-F|--form\S*|-T|--upload-file|--json)\b",
    re.I)

# With auto-approve on, only these run without a click: they just look, or run the
# project's tests. Everything else asks, because any script can delete files. The
# server enforces this too, so the page can't skip it by mistake.
# shortcut: a test can still do anything, take pytest and unittest out if one ever does harm.
SAFE = re.compile(
    r"(git (status|diff|log|show)(?!.* --out)"     # --output writes a file
    r"|(python|py) -m (pytest|unittest)(?!.* --)"  # --basetemp empties a folder
    r"|ls|dir|Get-ChildItem|cat|type|Get-Content)"
    r"(?!.*[\\/]{2})"                              # \\computer\share signs in to another computer
    r"( [\w .,:/\\*?'\"~^+-]*)?"                   # no ; | & < > $ ( ) or line break: no second command
    r"( 2>(&1|\$null|/dev/null))?", re.I)


# A path that leaves the project folder: C:\..., /etc/..., ~, .. or PowerShell PSDrives (env:, HKCU:, etc.). Reading there needs a click too.
# "main..dev", "HEAD~2" and switches like /b are fine.
OUTSIDE = re.compile(r"""(?:^|[\s'"=,:])(?:[A-Za-z]:|~|[\\/](?![A-Za-z](?:\s|$)))|(?:^|[\s'"=,:\\/])\.\.(?:[\\/\s'",]|$)""")
PSDRIVE = re.compile(r"""(?i)(?:^|[\s'"=,:])(?:env|hkcu|hklm|hkcr|hku|hkcc|cert|variable|function|alias|wsman|registry|filesystem|provider):""")


def policy(command: str) -> dict:
    command = (command or "").strip()
    unq = re.sub(r"""['"]""", "", command)
    safe = bool(SAFE.fullmatch(command)) and bool(SAFE.fullmatch(unq))
    outside = bool(OUTSIDE.search(command)) or bool(OUTSIDE.search(unq)) or bool(PSDRIVE.search(command)) or bool(PSDRIVE.search(unq))
    return {"held": bool(PUBLISH.search(command)),
            "risky": (not safe) or outside}


def shell_argv(command):
    if os.name == "nt":
        return ["powershell", "-NoProfile", "-NonInteractive", "-Command", command]
    for sh in ("pwsh", "bash", "sh"):  # lets the tests run on Linux/Mac
        if shutil.which(sh):
            return [sh, "-NoProfile", "-NonInteractive", "-Command", command] if sh == "pwsh" else [sh, "-c", command]
    raise RuntimeError("No shell found")


def kill_tree(proc):
    """Stop a command and everything it started (a dev server, a test runner...)."""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                           capture_output=True, creationflags=NO_WINDOW, timeout=20)
        else:
            import signal
            os.killpg(proc.pid, signal.SIGKILL)
    except Exception as e:
        log.warning("kill_tree failed: %s", e)
    try:
        proc.kill()
    except Exception:
        pass


def tool_run(root, command, confirmed=False, **_):
    base = inside(root, ".")
    pol = policy(command)
    if pol["held"]:
        return {"result": "Held for Claude: commands that publish or send things (push, release, "
                          "deploy, upload, email) never run in Nap Desk. It is saved for Claude to "
                          "review and run later. Carry on with the rest of the task.",
                "held": True}
    if pol["risky"] and confirmed is not True:
        return {"result": "Not run: this command isn't on the safe list, so it needs the user's "
                          "Approve click first.", "needs_ok": True}
    proc = subprocess.Popen(shell_argv(command), cwd=base, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            encoding="utf-8", errors="replace",
                            creationflags=NO_WINDOW | NEW_GROUP,
                            start_new_session=(os.name != "nt"))
    try:
        stdout, stderr = proc.communicate(timeout=CMD_TIMEOUT)
    except subprocess.TimeoutExpired:
        kill_tree(proc)
        try:
            proc.communicate(timeout=10)
        except Exception:
            pass
        log.info("Command timed out and was stopped: %s", command[:200])
        return (f"Stopped: the command ran longer than {CMD_TIMEOUT // 60} minutes, so it and "
                "anything it started were closed. If it starts a server or watcher, don't run it here.")
    out = (stdout or "") + (("\n[errors]\n" + stderr) if (stderr or "").strip() else "")
    out = out.strip() or "(no output)"
    if len(out) > 12_000:
        out = out[:6000] + "\n... (cut) ...\n" + out[-6000:]
    return f"exit code {proc.returncode}\n{out}"


TOOLS = {"list_files": tool_list, "read_file": tool_read, "search": tool_search,
         "write_file": tool_write, "run_command": tool_run}


# ---------- session files ----------
def render_markdown(s: dict) -> str:
    lines = ["---", f"status: {s.get('status', 'needs-claude-check')}",
             f"title: {s.get('title', '')}", f"started: {s.get('created', '')}",
             f"updated: {datetime.now().isoformat(timespec='seconds')}",
             f"project: {s.get('workspace') or '(none)'}", "app: Nap Desk", "---", "",
             f"# Nap Desk session: {s.get('title', '')}", ""]
    held = [e for e in s.get("log", []) if e.get("kind") == "tool" and e.get("status") == "held for Claude"]
    if held:
        lines += ["## Held for Claude (NOT run: publishes or sends)", ""]
        for e in held:
            lines.append(f"- `{e.get('args', {}).get('command', '')}`")
        lines.append("")
    changed = s.get("changed", {})
    if changed:
        lines += ["## Files changed (originals backed up)", ""]
        for path, info in changed.items():
            tag = "new file" if info.get("created") else f"backup: {info.get('backup')}"
            lines.append(f"- `{path}` ({tag})")
        lines.append("")
    lines += ["## Transcript", ""]
    for e in s.get("log", []):
        t = e.get("t", "")
        kind = e.get("kind")
        who = e.get("model", "")
        if kind == "user":
            lines += [f"### You ({e.get('mode')}, {t})", "", e.get("text", ""), ""]
        elif kind == "assistant":
            lines += [f"### {who} ({e.get('mode')}, {t})", "", e.get("text", ""), ""]
        elif kind == "tool":
            status = e.get("status", "")
            lines += [f"#### Tool `{e.get('name')}` [{status}] ({who}, {t})", "",
                      "```json", json.dumps(e.get("args", {}), indent=1)[:4000], "```", ""]
            if e.get("result"):
                lines += ["Result:", "```", str(e["result"])[:4000], "```", ""]
        elif kind == "note":
            lines += [f"> **Note for Claude ({t}):** {e.get('text', '')}", ""]
        elif kind == "claude":
            lines += [f"### Claude replied ({t})", "", e.get("text", ""), ""]
    return "\n".join(lines)


_save_lock = threading.Lock()


def _reopen(sid: str):
    """A finished session the user writes in again goes back to the open folder."""
    for name in (f"{sid}.json", f"{sid}.md", f"{sid}_backups"):
        old, new = COMPLETED / name, SESSIONS / name
        if old.exists() and not new.exists():
            SESSIONS.mkdir(parents=True, exist_ok=True)
            shutil.move(str(old), str(new))
        elif old.is_file():
            old.unlink()


def save_session(s: dict):
    sid = safe_id(s.get("id"))
    if not sid:
        raise ValueError("missing session id")
    with _save_lock:
        _reopen(sid)
        # Keep any reply Claude added while this page had the session open.
        try:
            old = json.loads((SESSIONS / f"{sid}.json").read_text("utf-8-sig"))
            have = {(e.get("t"), e.get("text")) for e in s.get("log", [])}
            missing = [e for e in old.get("log", []) if e.get("kind") == "claude"
                       and (e.get("t"), e.get("text")) not in have]
            if missing:
                s["log"] = s.get("log", []) + missing
        except (OSError, ValueError):
            pass
        atomic_write(SESSIONS / f"{sid}.json", json.dumps(s, indent=1))
        atomic_write(SESSIONS / f"{sid}.md", render_markdown(s), encoding="utf-8-sig")


def session_file(sid: str) -> Path:
    sid = safe_id(sid)
    for d in (SESSIONS, COMPLETED):
        if (d / f"{sid}.json").is_file():
            return d / f"{sid}.json"
    raise FileNotFoundError("That session isn't saved yet.")


def load_session(sid: str) -> dict:
    return json.loads(session_file(sid).read_text("utf-8-sig"))


def claude_reply(sid: str, text: str, finished: bool = False) -> dict:
    """Used by Claude (python napdesk.py reply ...): add Claude's answer to a session,
    mark it checked, and optionally move it to completed\\sessions."""
    sid = safe_id(sid)
    with _save_lock:
        f = session_file(sid)
        s = json.loads(f.read_text("utf-8-sig"))
        stamp = datetime.now().strftime("%m/%d/%Y, %I:%M:%S %p")
        # answer on the tab where the user last wrote (chat, askall or agent)
        mode = next((e.get("mode") for e in reversed(s.get("log", []))
                     if e.get("kind") in ("note", "user") and e.get("mode") in ("chat", "askall", "agent")), "chat")
        s.setdefault("log", []).append({"kind": "claude", "mode": mode, "t": stamp, "text": text})
        s["status"] = "checked"
        atomic_write(f, json.dumps(s, indent=1))
        atomic_write(f.with_suffix(".md"), render_markdown(s), encoding="utf-8-sig")
        if finished and f.parent == SESSIONS:
            COMPLETED.mkdir(parents=True, exist_ok=True)
            for name in (f"{sid}.json", f"{sid}.md", f"{sid}_backups"):
                if (SESSIONS / name).exists():
                    shutil.move(str(SESSIONS / name), str(COMPLETED / name))
    return s


def model_name(name) -> str:
    """Check a model name from the page before it goes to Ollama (e.g. qwen3:8b, library/x:tag)."""
    name = str(name or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._\-/]{0,100}(:[A-Za-z0-9._\-]{1,60})?", name):
        raise ValueError("That isn't a valid model name.")
    return name


def delete_model(name: str) -> dict:
    """Remove a downloaded model from Ollama (the page asks the user first)."""
    req = urllib.request.Request(OLLAMA + "/api/delete", data=json.dumps({"model": name}).encode(),
                                 headers={"Content-Type": "application/json"}, method="DELETE")
    with urllib.request.urlopen(req, timeout=60):
        pass
    log.info("Removed model %s", name)
    return {"result": f"Removed {name}."}


def pdf_text(data_b64: str) -> dict:
    """Pull the text out of an attached PDF. Uses pypdf if it's installed (pip install pypdf)."""
    import base64, io
    try:
        from pypdf import PdfReader
    except ImportError:
        return {"error": "To attach PDFs, install the free pypdf package once: open a terminal and run  pip install pypdf  then restart Nap Desk."}
    raw = base64.b64decode(data_b64 or "", validate=False)
    reader = PdfReader(io.BytesIO(raw))
    pages = [(pg.extract_text() or "").strip() for pg in reader.pages[:300]]
    text = "\n\n".join(f"[page {i + 1}]\n{t}" for i, t in enumerate(pages) if t)
    if not text:
        return {"error": "That PDF has no text to read (it may be scanned pictures). Try attaching page screenshots instead."}
    return {"result": text[:400000], "pages": len(reader.pages)}


def claude_status() -> dict:
    """What Nap Desk shows about Claude: last check, what's waiting, jobs for local models."""
    info = {}
    try:
        info = json.loads(CLAUDE_STATUS.read_text("utf-8-sig"))
    except (OSError, ValueError):
        pass
    waiting = 0
    if SESSIONS.is_dir():
        for f in SESSIONS.glob("*.json"):
            try:
                if json.loads(f.read_text("utf-8-sig")).get("status") != "checked":
                    waiting += 1
            except (OSError, ValueError):
                continue
    inbox = QUEUE / "inbox"
    info["waiting"] = waiting
    info["jobsQueued"] = len(list(inbox.glob("*.txt"))) if inbox.is_dir() else 0
    return info


def undo_session(sid: str) -> dict:
    """Put back every file the agent changed with write_file in this session.
    Nothing is deleted: the current versions (and files the agent created) are
    moved to ClaudeQueue\\sessions\\<id>_undone\\<time>, so the undo can itself be undone."""
    sid = safe_id(sid)
    with _save_lock:
        _reopen(sid)  # a finished session's backups live in completed\ until reopened
        s = load_session(sid)
    root = s.get("agentRoot") or s.get("workspace") or ""
    changed = s.get("changed") or {}
    if not changed:
        return {"result": "Nothing to undo: the agent hasn't changed any files in this session.",
                "session": s}
    stash = SESSIONS / f"{sid}_undone" / datetime.now().strftime("%Y%m%d_%H%M%S")
    backups_root = (SESSIONS / f"{sid}_backups").resolve()
    done, problems = [], []
    for rel, info in changed.items():
        try:
            base = inside(root, ".")
            target = inside(root, rel)
            if target.is_file():
                keep = stash / target.relative_to(base)
                keep.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(target, keep)
            if info.get("created"):
                if target.is_file():
                    target.unlink()
                done.append(f"Removed new file {rel} (a copy is in {stash})")
                continue
            b = Path(info.get("backup") or "").resolve()
            if not info.get("backup") or backups_root not in b.parents or not b.is_file():
                problems.append(f"{rel}: no backup found, left as it is")
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(b, target)
            done.append(f"Restored {rel}")
        except Exception as e:
            problems.append(f"{rel}: {e}")
    stamp = datetime.now().strftime("%m/%d/%Y, %I:%M:%S %p")
    summary = "; ".join(done + problems)
    s.setdefault("log", []).append({"kind": "note", "mode": "agent", "t": stamp,
                                    "text": f"Undo of this session's file changes: {summary}"})
    s["changed"] = {k: v for k, v in changed.items() if any(p.startswith(k + ":") for p in problems)}
    s["status"] = "needs-claude-check"
    save_session(s)
    log.info("Undo for session %s: %s", sid, summary)
    lines = done + problems
    return {"result": "\n".join(lines) + (f"\nPrevious versions were kept in {stash}" if done else ""),
            "session": s}


def list_sessions():
    files = []
    for d in (SESSIONS, COMPLETED):
        if d.is_dir():
            files += [f for f in d.glob("*.json") if not f.name.startswith(".")]
    out = []
    for f in sorted(files, key=lambda p: p.stat().st_mtime, reverse=True)[:60]:
        try:
            s = json.loads(f.read_text("utf-8-sig"))
            out.append({"id": s.get("id"), "title": s.get("title"), "status": s.get("status"),
                        "done": f.parent == COMPLETED,
                        "replied": any(e.get("kind") == "claude" for e in s.get("log", [])),
                        "updated": datetime.fromtimestamp(f.stat().st_mtime).strftime("%b %d %I:%M %p")})
        except Exception:
            continue
    return out


def pick_folder():
    code = ("import tkinter as t,tkinter.filedialog as f;r=t.Tk();r.withdraw();"
            "r.attributes('-topmost',1);print(f.askdirectory(title='Pick a project folder') or '')")
    exe = sys.executable.replace("pythonw.exe", "python.exe")
    try:
        r = subprocess.run([exe, "-c", code], capture_output=True, text=True,
                           creationflags=NO_WINDOW, timeout=600)
        return r.stdout.strip()
    except Exception as e:
        log.warning("Folder picker failed: %s", e)
        return ""


# ---------- auto-queue: prompts run one at a time, next starts when the last finishes ----------
AUTOQUEUE = QUEUE / "autoqueue.json"
DEFAULT_MODEL = (os.environ.get("NAPDESK_MODEL") or "qwen3:8b").strip()
MAX_PROMPT = 200_000          # characters
MAX_QUEUE = 500               # items kept in the queue
_q_lock = threading.RLock()
_q_wake = threading.Event()
_q_state = {"items": [], "running": True}
_q_counter = 0

_Q_PUBLIC = ("id", "prompt", "model", "status", "created", "started", "finished", "error", "answer")


def _q_now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _q_newid() -> str:
    global _q_counter
    _q_counter += 1
    return datetime.now().strftime("%H%M%S") + "-" + str(_q_counter)


def _q_item_public(it: dict) -> dict:
    return {k: it.get(k, "") for k in _Q_PUBLIC}


def q_load():
    """Read the queue from disk at startup so it survives a restart."""
    with _q_lock:
        try:
            d = json.loads(AUTOQUEUE.read_text("utf-8-sig"))
            if isinstance(d, dict) and isinstance(d.get("items"), list):
                _q_state["items"] = [x for x in d["items"] if isinstance(x, dict)]
                _q_state["running"] = bool(d.get("running", True))
                # a job that was mid-flight when we stopped goes back to pending
                for it in _q_state["items"]:
                    if it.get("status") == "running":
                        it["status"] = "pending"
                        it["started"] = ""
        except (OSError, ValueError):
            pass


def _q_save():
    try:
        atomic_write(AUTOQUEUE, json.dumps({"items": _q_state["items"],
                                            "running": _q_state["running"]}, indent=1))
    except OSError as e:
        log.warning("Could not save the auto-queue: %s", e)


def q_add(prompt, model=None) -> dict:
    prompt = str(prompt or "").strip()
    if not prompt:
        raise ValueError("Type a prompt first.")
    if len(prompt) > MAX_PROMPT:
        raise ValueError("That prompt is too long for the queue.")
    m = model_name(model) if model and str(model).strip().lower() != "auto" else DEFAULT_MODEL
    with _q_lock:
        if len([x for x in _q_state["items"] if x.get("status") in ("pending", "running")]) >= MAX_QUEUE:
            raise ValueError("The queue is full. Clear some finished items first.")
        item = {"id": _q_newid(), "prompt": prompt, "model": m, "status": "pending",
                "answer": "", "error": "", "created": _q_now(), "started": "", "finished": ""}
        _q_state["items"].append(item)
        _q_save()
    _q_wake.set()
    return {"ok": True, "item": _q_item_public(item)}


def q_list() -> dict:
    with _q_lock:
        return {"running": _q_state["running"],
                "items": [_q_item_public(it) for it in _q_state["items"]]}


def q_remove(qid) -> dict:
    """Drop a queued item. A job that is already running can't be removed."""
    with _q_lock:
        for it in _q_state["items"]:
            if it.get("id") == qid:
                if it.get("status") == "running":
                    raise ValueError("That one is running now; pause the queue to stop after it.")
                _q_state["items"].remove(it)
                _q_save()
                return {"ok": True}
        raise FileNotFoundError("No such queue item.")


def q_clear(which="finished") -> dict:
    """Remove done + errored items ('finished'), or every item that isn't running ('all')."""
    with _q_lock:
        if which == "all":
            _q_state["items"] = [it for it in _q_state["items"] if it.get("status") == "running"]
        else:
            _q_state["items"] = [it for it in _q_state["items"]
                                 if it.get("status") not in ("done", "error")]
        _q_save()
    return {"ok": True}


def q_set_running(on: bool) -> dict:
    with _q_lock:
        _q_state["running"] = bool(on)
        _q_save()
    if on:
        _q_wake.set()
    return {"ok": True, "running": bool(on)}


def _q_run_one(prompt: str, model: str) -> str:
    if not ensure_ollama():
        raise RuntimeError("Ollama is not running and could not be started.")
    body = json.dumps({"model": model, "stream": False,
                       "messages": [{"role": "user", "content": prompt}]}).encode()
    req = urllib.request.Request(OLLAMA + "/api/chat", data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=1800) as r:
        resp = json.loads(r.read())
    return (resp.get("message") or {}).get("content", "") or ""


def q_worker():
    """One job at a time, in order. Sleeps until woken by a new item or Resume."""
    while True:
        _q_wake.wait(timeout=30)
        _q_wake.clear()
        while True:
            with _q_lock:
                if not _q_state["running"]:
                    break
                nxt = next((it for it in _q_state["items"] if it.get("status") == "pending"), None)
                if nxt:
                    nxt["status"] = "running"
                    nxt["started"] = _q_now()
                    _q_save()
            if not nxt:
                break
            try:
                ans = _q_run_one(nxt["prompt"], nxt["model"])
                with _q_lock:
                    nxt["answer"], nxt["status"], nxt["finished"] = ans, "done", _q_now()
                    _q_save()
            except Exception as e:
                log.exception("Auto-queue item %s failed", nxt.get("id"))
                with _q_lock:
                    nxt["error"], nxt["status"], nxt["finished"] = str(e), "error", _q_now()
                    _q_save()


# ---------- web server ----------
class Handler(BaseHTTPRequestHandler):
    timeout = 120  # a connection that goes silent is closed
    sent = False  # True once a reply has started, so errors can't send a second one

    def log_message(self, *a):
        pass

    def _host_ok(self):
        host = (self.headers.get("Host") or "").split(":")[0].lower()
        return host in ALLOWED_HOSTS

    def _json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.sent = True
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not self._host_ok():
            return self._json({"error": "bad host"}, 403)
        if self.path in ("/", "/index.html"):
            html = (HERE / "index.html").read_text("utf-8").replace("__TOKEN__", TOKEN)
            body = html.encode()
            self.sent = True
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            # No other website may show Nap Desk inside itself and trick you into clicking Approve.
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Security-Policy", "frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/ping":
            self._json({"app": "napdesk", "version": VERSION})
        else:
            self._json({"error": "not found"}, 404)

    def _origin_ok(self):
        if (self.headers.get("Sec-Fetch-Site") or "").lower() == "cross-site":
            return False
        origin = (self.headers.get("Origin") or "").strip()
        if not origin:
            return True
        host = (self.headers.get("Host") or "").lower()
        return urllib.parse.urlsplit(origin).netloc.lower() == host

    def do_POST(self):
        if not self._host_ok() or not self._origin_ok() or not secrets.compare_digest((self.headers.get("X-Token") or "").encode(), TOKEN.encode()):
            return self._json({"error": "not allowed"}, 403)
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self._json({"error": "bad length"}, 400)
        if n < 0 or n > MAX_BODY:
            self.close_connection = True
            return self._json({"error": "That request is too big for Nap Desk."}, 413)
        try:
            data = json.loads(self.rfile.read(n) or b"{}")
            if not isinstance(data, dict):
                raise ValueError
        except (json.JSONDecodeError, ValueError, UnicodeDecodeError):
            return self._json({"error": "bad json"}, 400)
        try:
            if self.path.startswith("/ollama/"):
                name = self.path[len("/ollama/"):]
                if name not in ("chat", "generate"):  # downloads go through /models/pull
                    return self._json({"error": "not allowed"}, 403)
                return self._proxy(name, data)
            if self.path.startswith("/tool/"):
                name = self.path[len("/tool/"):]
                if name not in TOOLS:
                    return self._json({"error": "unknown tool"}, 404)
                res = TOOLS[name](**data)
                return self._json(res if isinstance(res, dict) else {"result": res})
            if self.path == "/policy":
                return self._json(policy(data.get("command", "")))
            if self.path == "/session/save":
                save_session(data)
                return self._json({"ok": True})
            if self.path == "/session/list":
                return self._json({"sessions": list_sessions()})
            if self.path == "/session/load":
                try:
                    return self._json(load_session(data.get("id")))
                except FileNotFoundError as e:
                    return self._json({"error": str(e)}, 404)
            if self.path == "/session/undo":
                return self._json(undo_session(data.get("id")))
            if self.path == "/claude/status":
                return self._json(claude_status())
            if self.path == "/queue/add":
                return self._json(q_add(data.get("prompt", ""), data.get("model")))
            if self.path == "/queue/list":
                return self._json(q_list())
            if self.path == "/queue/remove":
                try:
                    return self._json(q_remove(data.get("id")))
                except FileNotFoundError as e:
                    return self._json({"error": str(e)}, 404)
            if self.path == "/queue/clear":
                return self._json(q_clear(data.get("which", "finished")))
            if self.path == "/queue/run":
                return self._json(q_set_running(True))
            if self.path == "/queue/pause":
                return self._json(q_set_running(False))
            if self.path == "/pickfolder":
                return self._json({"folder": pick_folder()})
            if self.path == "/file/pdf":
                return self._json(pdf_text(data.get("data", "")))
            if self.path == "/models/pull":
                name = model_name(data.get("model"))
                log.info("Downloading model %s", name)
                return self._proxy("pull", {"model": name, "stream": True})
            if self.path == "/models/delete":
                return self._json(delete_model(model_name(data.get("model"))))
            if self.path == "/models":
                ok = ensure_ollama()
                if not ok:
                    return self._json({"error": "Ollama is not running and could not be started."}, 503)
                with urllib.request.urlopen(OLLAMA + "/api/tags", timeout=10) as r:
                    return self._json(json.loads(r.read()))
            return self._json({"error": "not found"}, 404)
        except TypeError as e:  # a tool called with missing or unknown arguments
            log.warning("Bad tool arguments on %s: %s", self.path, e)
            return self._safe_error(f"Wrong arguments: {e}", 400)
        except Exception as e:  # report to the page instead of crashing
            log.exception("Error on %s", self.path)
            return self._safe_error(str(e), 500)

    def _safe_error(self, msg, code):
        if not self.sent:
            try:
                return self._json({"error": msg}, code)
            except OSError:
                return None
        try:  # the reply already started (streaming): end it with an error line
            self.wfile.write((json.dumps({"error": msg, "done": True}) + "\n").encode())
            self.wfile.flush()
        except OSError:
            pass
        self.close_connection = True

    def _open_ollama(self, path, data):
        body = json.dumps(data).encode()
        for attempt in (1, 2):
            req = urllib.request.Request(f"{OLLAMA}/api/{path}", data=body,
                                         headers={"Content-Type": "application/json"})
            try:
                return urllib.request.urlopen(req, timeout=1800)
            except urllib.error.HTTPError:
                raise
            except urllib.error.URLError:
                # Ollama stopped (sleep, crash, update)? Start it again and retry once.
                if attempt == 2 or not ensure_ollama():
                    raise RuntimeError("Can't reach Ollama. Is it installed and running?")

    def _proxy(self, path, data):
        if path not in ("chat", "generate", "pull"):
            return self._json({"error": "not allowed"}, 403)
        try:
            resp = self._open_ollama(path, data)
        except urllib.error.HTTPError as e:
            return self._json({"error": e.read().decode("utf-8", "replace") or str(e)}, e.code)
        streaming = data.get("stream", True) is not False
        self.sent = True
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson" if streaming else "application/json")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.close_connection = True
        try:
            while True:
                chunk = resp.readline()
                if not chunk:
                    break
                self.wfile.write(chunk)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass  # user pressed Stop
        except Exception as e:  # Ollama died or timed out mid-answer
            log.warning("Stream from Ollama broke: %s", e)
            self._safe_error(f"The model stopped answering: {e}", 502)
        finally:
            resp.close()


def running_at(url) -> bool:
    try:
        with urllib.request.urlopen(url + "ping", timeout=2) as r:
            return b"napdesk" in r.read()
    except Exception:
        return False


class NapServer(ThreadingHTTPServer):
    # On Windows, SO_REUSEADDR (Python's default for HTTP servers) lets a second program
    # take a port that is already in use, so a busy port would never be noticed.
    allow_reuse_address = os.name != "nt"


def start_server():
    """Use the usual port, or the next free one if another program has it."""
    last = None
    for port in range(PORT, PORT + 11):
        try:
            return NapServer((BIND, port), Handler), port
        except OSError as e:
            last = e
            log.warning("Port %s is busy (%s), trying the next one", port, e)
    raise RuntimeError(f"Ports {PORT}-{PORT + 10} are all busy: {last}")


def tell_user(msg):
    """Show a message box on Windows (pythonw has no window), else print it."""
    print(msg)
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, msg, "Nap Desk", 0x10)
        except Exception:
            pass


def claude_cli(args) -> int:
    """Commands Claude runs to answer Nap Desk (no server needed):
      python napdesk.py reply <session id> <text file> [--done]
      python napdesk.py checked "<one-line summary>"
    Text comes from a UTF-8 file so quotes and new lines survive the shell."""
    if args[0] == "reply" and len(args) >= 3:
        text = Path(args[2]).read_text("utf-8-sig").strip()
        s = claude_reply(args[1], text, finished="--done" in args)
        print(f"Replied to {s.get('id')}: {s.get('title')}" + (" (moved to completed)" if "--done" in args else ""))
        return 0
    if args[0] == "checked" and len(args) >= 2:
        info = {"lastCheck": datetime.now().isoformat(timespec="seconds"),
                "lastCheckText": datetime.now().strftime("%b %d %I:%M %p"),
                "summary": " ".join(args[1:])[:500]}
        atomic_write(CLAUDE_STATUS, json.dumps(info, indent=1))
        print("Saved Claude's check time")
        return 0
    print(claude_cli.__doc__)
    return 2


def main():
    if len(sys.argv) > 1 and sys.argv[1] in ("reply", "checked"):
        sys.exit(claude_cli(sys.argv[1:]))
    setup_logging()
    url_file = QUEUE / "napdesk.url"
    candidates = [f"http://127.0.0.1:{PORT}/"]
    try:
        candidates.insert(0, url_file.read_text("utf-8").strip())
    except OSError:
        pass
    for url in candidates:  # already running? just open it
        if url and running_at(url):
            if "--no-browser" not in sys.argv:
                webbrowser.open(url)
            return
    try:
        SESSIONS.mkdir(parents=True, exist_ok=True)
        server, port = start_server()
    except Exception as e:
        log.exception("Nap Desk could not start")
        tell_user(f"Nap Desk could not start: {e}\n\nDetails are in {QUEUE / 'napdesk.log'}")
        sys.exit(1)
    url = f"http://127.0.0.1:{port}/"
    try:
        atomic_write(url_file, url)
    except OSError:
        pass
    threading.Thread(target=ensure_ollama, daemon=True).start()
    q_load()
    threading.Thread(target=q_worker, daemon=True).start()
    _q_wake.set()  # resume any jobs that were pending before a restart
    if "--no-browser" not in sys.argv:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    log.info("Nap Desk %s started at %s", VERSION, url)
    print(f"Nap Desk is running at {url}  (close this window to stop it)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    except Exception:
        log.exception("Nap Desk stopped with an error")
        raise
    finally:
        log.info("Nap Desk stopped")


if __name__ == "__main__":
    main()
