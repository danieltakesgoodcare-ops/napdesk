"""Tests for Nap Desk. Run from the NapDesk folder:  python -m unittest discover tests
They use a fake Ollama and a temporary ClaudeQueue, so nothing real is touched."""
import base64
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="napdesk_test_"))
os.environ["NAPDESK_HOME"] = str(TMP / "ClaudeQueue")
sys.path.insert(0, str(HERE))
import napdesk  # noqa: E402

napdesk.setup_logging()


class FakeOllama(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_DELETE(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        body = json.dumps({"models": [{"name": "qwen3:8b"}, {"name": "qwen3:4b"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if data.get("model") == "missing":
            body = b'{"error":"model not found"}'
            self.send_response(404)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(200)
        self.end_headers()
        if data.get("stream") is False:
            self.wfile.write(json.dumps({"message": {"role": "assistant", "content": "hello"}, "done": True}).encode())
            return
        for w in ["Hel", "lo ", "there"]:
            self.wfile.write((json.dumps({"message": {"content": w}, "done": False}) + "\n").encode())
            self.wfile.flush()
        self.wfile.write(b'{"done":true}\n')


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class NapDeskTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fake = ThreadingHTTPServer(("127.0.0.1", 0), FakeOllama)
        threading.Thread(target=cls.fake.serve_forever, daemon=True).start()
        napdesk.OLLAMA = f"http://127.0.0.1:{cls.fake.server_address[1]}"
        cls.srv, cls.port = napdesk.start_server()
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.port}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.fake.shutdown()
        shutil.rmtree(TMP, ignore_errors=True)

    def setUp(self):
        self.proj = Path(tempfile.mkdtemp(dir=TMP, prefix="proj_"))
        (self.proj / "grades.py").write_text("print('old')\n", encoding="utf-8")

    # ---- helpers ----
    def post(self, path, body, token=True, host=None, raw=None):
        data = raw if raw is not None else json.dumps(body).encode()
        req = urllib.request.Request(self.url + path, data=data, method="POST",
                                     headers={"Content-Type": "application/json"})
        if token:
            req.add_header("X-Token", napdesk.TOKEN)
        if host:
            req.add_header("Host", host)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def tool(self, name, **args):
        code, body = self.post("/tool/" + name, {"root": str(self.proj), "session": "s1", **args})
        return code, json.loads(body)

    # ---- page and access ----
    def test_page_has_token_and_host_check(self):
        with urllib.request.urlopen(self.url + "/") as r:
            html = r.read().decode()
            self.assertEqual(r.headers["X-Frame-Options"], "DENY")  # no other website can show it and trick you into a click
            self.assertIn("frame-ancestors 'none'", r.headers["Content-Security-Policy"])
        self.assertIn(napdesk.TOKEN, html)
        self.assertNotIn("__TOKEN__", html)
        code, _ = self.post("/models", {}, host="evil.example")
        self.assertEqual(code, 403)

    def test_post_needs_token(self):
        code, _ = self.post("/models", {}, token=False)
        self.assertEqual(code, 403)

    def test_bad_json_and_big_body(self):
        code, _ = self.post("/session/list", None, raw=b"{not json")
        self.assertEqual(code, 400)
        req = urllib.request.Request(self.url + "/session/save", data=b"{}", method="POST",
                                     headers={"X-Token": napdesk.TOKEN,
                                              "Content-Length": str(napdesk.MAX_BODY + 1)})
        try:
            urllib.request.urlopen(req, timeout=10)
            self.fail("expected 413")
        except urllib.error.HTTPError as e:
            self.assertEqual(e.code, 413)
        except (ConnectionError, urllib.error.URLError):
            pass  # server refused and closed: also fine

    def test_reading_outside_the_project_asks(self):
        for c in (r"type C:\Users\me\secret.txt", "cat /etc/passwd", "cat ../other/key", r"dir ..", "cat ~/.ssh/id_rsa",
                  r'Get-Content "D:\x.txt"', r"cat src\..\..\x", r"git diff --no-index a C:\x"):
            self.assertTrue(napdesk.policy(c)["risky"], c)
        for c in ("git diff main..dev", "git show HEAD~2", "dir /b", r"type src\main.py", "cat src/main.py", "ls", "python -m pytest tests/unit", "git status"):
            self.assertFalse(napdesk.policy(c)["risky"], c)

    # ---- models and chat ----
    def test_models(self):
        code, body = self.post("/models", {})
        self.assertEqual(code, 200)
        self.assertEqual([m["name"] for m in json.loads(body)["models"]], ["qwen3:8b", "qwen3:4b"])

    def test_chat_stream_and_once(self):
        code, body = self.post("/ollama/chat", {"model": "qwen3:8b", "messages": [], "stream": True})
        self.assertEqual(code, 200)
        text = "".join(json.loads(l).get("message", {}).get("content", "") for l in body.splitlines() if l.strip())
        self.assertEqual(text, "Hello there")
        code, body = self.post("/ollama/chat", {"model": "qwen3:8b", "messages": [], "stream": False})
        self.assertEqual(json.loads(body)["message"]["content"], "hello")

    def test_ollama_error_passed_on(self):
        code, body = self.post("/ollama/chat", {"model": "missing", "messages": []})
        self.assertEqual(code, 404)
        self.assertIn("model not found", json.loads(body)["error"])

    def test_only_chat_and_generate_proxied(self):
        for path in ("delete", "pull"):
            code, _ = self.post("/ollama/" + path, {"model": "qwen3:8b"})
            self.assertEqual(code, 403)

    def test_model_names_are_checked(self):
        for ok in ("qwen3:8b", "phi4-mini", "moondream", "hf.co/user/model:Q4_K_M", "qwen2.5-coder:14b"):
            self.assertEqual(napdesk.model_name(ok), ok)
        for bad in ("", "../x", "a b", "x;rm -rf", "-x", "x:" + "a" * 80):
            with self.assertRaises(ValueError):
                napdesk.model_name(bad)

    def test_pull_streams_progress_and_refuses_bad_names(self):
        code, body = self.post("/models/pull", {"model": "qwen3:8b"})
        self.assertEqual(code, 200)
        self.assertTrue(body.strip())
        code, body = self.post("/models/pull", {"model": "x; del *"})
        self.assertNotEqual(code, 200)
        self.assertIn("valid model name", json.loads(body)["error"])

    def test_remove_model(self):
        code, body = self.post("/models/delete", {"model": "qwen3:4b"})
        self.assertEqual(code, 200)
        self.assertIn("Removed qwen3:4b", json.loads(body)["result"])

    def test_pdf_without_pypdf_says_how_to_add_it(self):
        from unittest import mock
        with mock.patch.dict(sys.modules, {"pypdf": None}):
            self.assertIn("pip install pypdf", napdesk.pdf_text("")["error"])

    def test_ollama_down_gives_clear_error(self):
        saved = napdesk.OLLAMA, napdesk.ensure_ollama
        napdesk.OLLAMA = f"http://127.0.0.1:{free_port()}"
        napdesk.ensure_ollama = lambda: False
        try:
            code, body = self.post("/ollama/chat", {"model": "x", "messages": []})
        finally:
            napdesk.OLLAMA, napdesk.ensure_ollama = saved
        self.assertEqual(code, 500)
        self.assertIn("Can't reach Ollama", json.loads(body)["error"])

    # ---- file tools ----
    def test_write_backs_up_original_once_and_leaves_no_temp(self):
        code, r = self.tool("write_file", path="grades.py", content="print('new')\n")
        self.assertEqual(code, 200)
        self.assertFalse(r["created"])
        self.assertEqual(Path(r["backup"]).read_text(), "print('old')\n")
        self.tool("write_file", path="grades.py", content="print('newer')\n")
        self.assertEqual(Path(r["backup"]).read_text(), "print('old')\n")  # still the original
        self.assertEqual((self.proj / "grades.py").read_text(), "print('newer')\n")
        self.assertEqual([p.name for p in self.proj.iterdir() if p.name.endswith(".tmp")], [])

    def test_paths_outside_project_refused(self):
        bads = ["../outside.txt", "/etc/passwd"]
        if os.name == "nt":
            bads += ["..\\..\\x.txt", "C:\\Windows\\x.txt"]
        for bad in bads:
            code, r = self.tool("write_file", path=bad, content="x")
            self.assertEqual(code, 500, bad)
            self.assertIn("outside the project", r["error"])
        code, r = self.tool("read_file", path="../../secret")
        self.assertIn("outside the project", r["error"])

    def test_read_list_search(self):
        (self.proj / "sub").mkdir()
        (self.proj / "sub" / "a.txt").write_text("needle here\n")
        (self.proj / "bin.dat").write_bytes(b"\0\0needle")
        self.assertIn("print('old')", self.tool("read_file", path="grades.py")[1]["result"])
        self.assertIn("sub/a.txt", self.tool("list_files")[1]["result"])
        res = self.tool("search", pattern="needle")[1]["result"]
        self.assertIn("sub/a.txt:1", res)
        self.assertNotIn("bin.dat", res)  # binary skipped

    def test_missing_arguments_is_a_clear_400(self):
        code, r = self.tool("write_file", path="x.txt")
        self.assertEqual(code, 400)
        self.assertIn("Wrong arguments", r["error"])

    # ---- commands ----
    def test_publish_commands_held_even_if_confirmed(self):
        held = ["git push origin main", "git -C repo push", "gh release create v1", "npm publish",
                "curl -X POST https://x.test", "curl -d 'a=1' https://x.test", "curl --data-binary @f https://x",
                "curl -F file=@a.zip https://x", "curl -T a.zip ftp://x", "Invoke-RestMethod -Uri x -Method Post",
                "iwr https://x -Body $b", "Invoke-WebRequest https://x -InFile a.zip", "scp a b:c",
                "ssh user@host 'ls'", "python -m twine upload dist/*", "aws s3 cp a s3://b",
                "vercel --prod", "Send-MailMessage -To a", "docker push me/img"]
        for c in held:
            code, r = self.tool("run_command", command=c, confirmed=True)
            self.assertTrue(r.get("held"), c)

    def test_risky_commands_need_confirmation(self):
        (self.proj / "junk.txt").write_text("x")
        cmd = "rm junk.txt" if os.name != "nt" else "Remove-Item junk.txt"
        code, r = self.tool("run_command", command=cmd)
        self.assertTrue(r.get("needs_ok"))
        self.assertTrue((self.proj / "junk.txt").exists())
        code, r = self.tool("run_command", command=cmd, confirmed=True)
        self.assertIn("exit code 0", r["result"])
        self.assertFalse((self.proj / "junk.txt").exists())
        for c in ["pip install x", "npm install", "git reset --hard", "git clean -fd", "iex (irm x)",
                  "Move-Item a b", "Set-Content ..\\x.txt hi", "Copy-Item a C:\\Windows\\x",
                  "echo hi > C:\\x\\a.txt", "echo hi > ..\\a.txt", 'echo hi >> "$HOME\\a.txt"', "git log > ~/a", "git log > /tmp/x"]:
            self.assertTrue(napdesk.policy(c)["risky"], c)

    def test_a_delete_hidden_in_python_needs_confirmation(self):
        (self.proj / "src").mkdir()
        code, r = self.tool("run_command", command="python -c \"import shutil; shutil.rmtree('src')\"")
        self.assertTrue(r.get("needs_ok"))
        self.assertTrue((self.proj / "src").exists())

    def test_commands_not_on_the_safe_list_need_confirmation(self):
        for c in ["[IO.Directory]::Delete('src',$true)", "(Get-ChildItem *.py).Delete()", "powershell -EncodedCommand AAAA",
                  "node -e \"require('fs').rmSync('src')\"", "python grades.py", "curl https://example.com", "echo hi > out.txt",
                  "ls; rm x", "ls | rm", "ls & del x", "ls\nrm x", "ls\rrm x", "cat $(rm x)", "cat `rm x`", "lsx", "",
                  "git diff --output main.py", "git log --output=main.py",  # these write a file
                  "python -m pytest --basetemp src",  # this empties a folder
                  r"cat \\host\share\x", "cat //host/share/x"]:  # these sign in to another computer
            self.assertTrue(napdesk.policy(c)["risky"], c)

    def test_safe_commands_are_not_flagged(self):
        for c in ["git status", "git diff", "git diff --stat HEAD~1", "git log -5", "git log --oneline -5", "git show HEAD:src/app.py",
                  "python -m pytest", "python -m pytest -q tests/test_a.py::test_b", "python -m unittest discover -s tests",
                  "Get-ChildItem", "Get-ChildItem -Recurse -Filter *.py", "ls src", "dir", "type README.md", 'cat "my notes.txt"',
                  "python -m pytest 2>&1", "git status 2>$null", "git status 2>/dev/null"]:
            self.assertEqual(napdesk.policy(c), {"held": False, "risky": False}, c)

    def test_runaway_command_is_stopped_with_its_children(self):
        if os.name == "nt":
            self.skipTest("Linux check of the same logic")
        saved = napdesk.CMD_TIMEOUT
        napdesk.CMD_TIMEOUT = 2
        try:
            t = time.time()
            code, r = self.tool("run_command", command="(sleep 4; echo late > late.txt) & sleep 30")
            self.assertLess(time.time() - t, 15)
            self.assertIn("Stopped", r["result"])
            time.sleep(4)
            self.assertFalse((self.proj / "late.txt").exists(), "child process kept running")
        finally:
            napdesk.CMD_TIMEOUT = saved

    # ---- sessions ----
    def session(self, sid="s1", changed=None):
        return {"id": sid, "title": "t", "status": "needs-claude-check", "workspace": str(self.proj),
                "agentRoot": str(self.proj), "log": [{"kind": "user", "mode": "agent", "text": "hi"}],
                "changed": changed or {}, "chat": [], "agent": []}

    def test_parallel_saves_never_corrupt(self):
        errors = []

        def go(i):
            s = self.session("par")
            s["log"] = [{"kind": "user", "mode": "chat", "text": "x" * (i * 5000)}]
            code, _ = self.post("/session/save", s)
            if code != 200:
                errors.append(code)
        ths = [threading.Thread(target=go, args=(i,)) for i in range(20)]
        [t.start() for t in ths]
        [t.join() for t in ths]
        self.assertEqual(errors, [])
        json.loads((napdesk.SESSIONS / "par.json").read_text("utf-8"))
        md = (napdesk.SESSIONS / "par.md").read_text("utf-8-sig")
        self.assertTrue(md.startswith("---"))
        code, body = self.post("/session/list", {})
        self.assertIn("par", [s["id"] for s in json.loads(body)["sessions"]])

    def test_load_missing_session_is_404(self):
        code, _ = self.post("/session/load", {"id": "nope"})
        self.assertEqual(code, 404)

    def test_undo_restores_edits_and_moves_new_files(self):
        sid = "undo1"
        _, r1 = self.tool("write_file", path="grades.py", content="broken\n", session=sid)
        _, r2 = self.tool("write_file", path="new/helper.py", content="x=1\n", session=sid)
        changed = {"grades.py": {"backup": r1["backup"], "created": False},
                   "new/helper.py": {"backup": r2["backup"], "created": True}}
        self.post("/session/save", self.session(sid, changed))
        code, body = self.post("/session/undo", {"id": sid})
        r = json.loads(body)
        self.assertEqual(code, 200, r)
        self.assertEqual((self.proj / "grades.py").read_text(), "print('old')\n")
        self.assertFalse((self.proj / "new" / "helper.py").exists())
        stash = list((napdesk.SESSIONS / f"{sid}_undone").glob("*"))[0]
        self.assertEqual((stash / "grades.py").read_text(), "broken\n")      # kept, not lost
        self.assertEqual((stash / "new" / "helper.py").read_text(), "x=1\n")
        self.assertEqual(r["session"]["changed"], {})
        self.assertIn("Undo of this session", r["session"]["log"][-1]["text"])
        code, body = self.post("/session/undo", {"id": sid})
        self.assertIn("Nothing to undo", json.loads(body)["result"])

    def test_undo_refuses_backup_outside_session_folder(self):
        sid = "undo2"
        (self.proj / "grades.py").write_text("agent version\n")
        evil = TMP / "evil.txt"
        evil.write_text("not a backup")
        self.post("/session/save", self.session(sid, {"grades.py": {"backup": str(evil), "created": False}}))
        _, body = self.post("/session/undo", {"id": sid})
        self.assertIn("no backup found", json.loads(body)["result"])
        self.assertEqual((self.proj / "grades.py").read_text(), "agent version\n")

    # ---- start-up ----
    def test_busy_port_falls_back_to_next(self):
        saved = napdesk.PORT
        blocker = socket.socket()
        blocker.bind(("127.0.0.1", 0))
        blocker.listen()
        napdesk.PORT = blocker.getsockname()[1]
        try:
            srv, port = napdesk.start_server()
            srv.server_close()
            self.assertNotEqual(port, napdesk.PORT)
        finally:
            napdesk.PORT = saved
            blocker.close()

    def test_errors_are_logged(self):
        self.tool("write_file", path="../x", content="x")
        log = (napdesk.QUEUE / "napdesk.log").read_text("utf-8")
        self.assertIn("outside the project", log)


    # ---- Claude link ----
    def test_claude_reply_shows_and_moves_to_completed_then_reopens(self):
        sid = "clauderep"
        napdesk.save_session({"id": sid, "title": "Q", "status": "needs-claude-check",
                              "log": [{"kind": "note", "mode": "chat", "t": "x", "text": "help?"}]})
        self.assertEqual(napdesk.claude_status()["waiting"] >= 1, True)
        napdesk.claude_reply(sid, 'Answer with "quotes"\nand lines', finished=True)
        self.assertFalse((napdesk.SESSIONS / f"{sid}.json").exists())
        done = json.loads((napdesk.COMPLETED / f"{sid}.json").read_text("utf-8"))
        self.assertEqual(done["status"], "checked")
        self.assertEqual(done["log"][-1]["kind"], "claude")
        self.assertIn("Claude replied", (napdesk.COMPLETED / f"{sid}.md").read_text("utf-8-sig"))
        listed = {s["id"]: s for s in napdesk.list_sessions()}
        self.assertTrue(listed[sid]["done"] and listed[sid]["replied"])
        self.assertEqual(napdesk.load_session(sid)["status"], "checked")
        # the user writes in it again: it goes back to the open folder, not duplicated
        done["log"].append({"kind": "user", "mode": "chat", "t": "y", "text": "thanks, one more"})
        done["status"] = "needs-claude-check"
        napdesk.save_session(done)
        self.assertTrue((napdesk.SESSIONS / f"{sid}.json").exists())
        self.assertFalse((napdesk.COMPLETED / f"{sid}.json").exists())

    def test_page_save_keeps_a_claude_reply_it_never_saw(self):
        sid = "claudekeep"
        page = {"id": sid, "title": "Q", "status": "needs-claude-check",
                "log": [{"kind": "user", "mode": "chat", "t": "1", "text": "hi"}]}
        napdesk.save_session(json.loads(json.dumps(page)))
        napdesk.claude_reply(sid, "Claude's answer")
        page["log"].append({"kind": "user", "mode": "chat", "t": "2", "text": "typed before the reply showed"})
        napdesk.save_session(page)
        kinds = [e["kind"] for e in napdesk.load_session(sid)["log"]]
        self.assertIn("claude", kinds)
        self.assertEqual(len(kinds), 3)

    def test_claude_answers_on_the_tab_the_note_came_from(self):
        sid = "claudetab"
        napdesk.save_session({"id": sid, "title": "Q", "status": "needs-claude-check",
                              "log": [{"kind": "note", "mode": "agent", "t": "1", "text": "check the fix"}]})
        s = napdesk.claude_reply(sid, "Looks right")
        self.assertEqual(s["log"][-1]["mode"], "agent")


@unittest.skipUnless(os.name == "nt", "the queue worker is a Windows script")
class QueueWorker(unittest.TestCase):
    def test_only_real_code_prompts_go_to_the_coding_model(self):
        text = (HERE / "queue" / "worker.ps1").read_text(encoding="utf-8")
        picker = text[text.index("function Get-Model"):text.index("foreach ($job in $jobs)")]
        code = ["Write a Python script to rename files", "fix the bug in this", "Write a function that sorts a list",
                "Explain this MATLAB plot command", "```\nx = 1\n```", "help with my C++ homework"]
        plain = ["Summarize my class notes", "Make a study guide for my test", "Explain the transfer function",
                 "Write 15 scenes, one JSON object per line", "Write a video script about DAJ", "find a promo code"]
        lines = ["$have = 'qwen2.5-coder:7b', 'qwen3:8b'", picker]
        lines += ["Get-Model ([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('%s')))"
                  % base64.b64encode(p.encode()).decode() for p in code + plain]
        out = subprocess.run(["powershell", "-NoProfile", "-Command", "-"], input="\n".join(lines) + "\n\n",
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(out.stdout.split(), ["qwen2.5-coder:7b"] * len(code) + ["qwen3:8b"] * len(plain), out.stderr)


if __name__ == "__main__":
    unittest.main()
