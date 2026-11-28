"""Cursor Web: a phone-friendly chat screen in front of the cursor-agent CLI.

Same shape as the Codex web front end: one shared link token (first path
segment or X-Cursor-Token header), relative api/ paths so it can be mounted
under any prefix, SSE streaming for runs, and an account pool that moves to
the next signed-in Cursor account when one hits its usage limit.
"""
import html
import json
import os
import pathlib
import re
import secrets
import subprocess
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import cursor_accounts as accounts
import chat_sessions as sessions_mod
import stream_tools
import llm_providers as provs_mod


def sse(event, payload):
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n".encode()

HOME = os.environ.get('CURSOR_WEB_HOME', '/data/cursor-web')

PORT = int(os.environ.get("PORT", "8120"))
TOKEN = os.environ.get("LINK_TOKEN") or secrets.token_urlsafe(12)
DEFAULT_CWD = os.environ.get("DEFAULT_CWD", str(pathlib.Path.home()))
HERE = pathlib.Path(__file__).resolve().parent

JOB_LOCK = threading.Lock()
JOB = {"proc": None, "stopped": False}

LIMIT_MARKERS = ("usage limit", "rate limit", "429", "limit reached",
                 "request limit", "too many requests", "quota", "upgrade your",
                 "daily limit", "weekly limit", "usage_limit", "rate_limit")


def bin_path():
    """Resolved absolute path of cursor-agent, or None when not installed."""
    return accounts._bin()


def list_models():
    slug = accounts.pick()
    if slug:
        try:
            r = subprocess.run([bin_path(), "--list-models"],
                               env=accounts._env(slug), capture_output=True,
                               text=True, timeout=30)
            models = []
            for line in (r.stdout or "").splitlines():
                line = line.strip()
                if not line or line.lower().startswith(("available", "model")):
                    continue
                models.append(line.split()[0] if " " in line else line)
            if models:
                return models
        except Exception:
            pass
    return ["auto", "composer-2", "gpt-5.2", "gpt-5.2-high", "claude-4.5-sonnet",
            "claude-4.5-sonnet-thinking", "gemini-3-pro"]


def extract_text(obj):
    """Pull printable text out of the many stream-json shapes."""
    if not isinstance(obj, dict):
        return ""
    for key in ("delta", "text"):
        if isinstance(obj.get(key), str):
            return obj[key]
    msg = obj.get("message")
    if isinstance(msg, dict):
        content = msg.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            return "".join(b.get("text", "") for b in content
                           if isinstance(b, dict) and b.get("type") in (None, "text"))
    content = obj.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(b.get("text", "") for b in content
                       if isinstance(b, dict) and b.get("type") in (None, "text"))
    return ""


# markers that only ever mean "this account cannot serve right now" - used to
# decide whether a reply that *is* the limit notice should rotate even when the
# CLI exited 0.
STRONG_MARKERS = ("usage limit", "rate limit", "429", "limit reached",
                  "request limit", "too many requests", "quota", "daily limit",
                  "weekly limit", "usage_limit", "rate_limit", "out of usage",
                  "upgrade your plan", "credits are depleted",
                  "insufficient_quota", "exceeded your")
WAIT_MAX_SECONDS = 15 * 60     # wait at most this long for one parked account
WAIT_ROUNDS = 4                # ... and at most this many times per request


def hits_limit(text):
    low = (text or "").lower()
    return any(m in low for m in LIMIT_MARKERS)


def hits_strong(text):
    low = (text or "").lower()
    return any(m in low for m in STRONG_MARKERS)


AUTH_MARKERS = ("unrecognized device", "authentication required",
                "authentication failed", "device verification",
                "verify your device", "sign in again", "re-authenticate",
                "invalid refresh token", "session expired")


def auth_issue(text):
    """The vendor refused because of WHO is asking, not because of quota."""
    low = (text or "").lower()
    return any(m in low for m in AUTH_MARKERS)


def is_limit_reply(text):
    """True when the assistant reply IS a usage-limit notice.

    A real answer that merely mentions "rate limit" or "quota" must never knock
    the account out of the pool, so the notice has to be short, single-line and
    built around a strong marker - not just contain one somewhere.
    """
    t = (text or "").strip()
    if not t or len(t) > 200 or "\n" in t:
        return False
    return hits_strong(t)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "CursorWeb/1"

    def log_message(self, *args):
        pass

    # ------------------------------------------------------------- plumbing
    def _guard(self):
        path = urllib.parse.urlparse(self.path).path
        parts = [p for p in path.split("/") if p]
        if parts and parts[0] == TOKEN:
            return parts[1:]
        if self.headers.get("X-Cursor-Token") == TOKEN:
            return parts
        self._json({"error": "forbidden"}, 403)
        return None

    def _json(self, payload, status=200):
        raw = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return {}

    def do_GET(self):
        route = self._guard()
        if route is None:
            return
        if not route:
            page = (HERE / "cursor-web.html").read_text(encoding="utf-8")
            raw = page.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        if route[0] == "api" and len(route) > 1:
            action = "/".join(route[1:])
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if action == "health":
                return self._json({"ok": True, "accounts": len(accounts.ready_slugs())})
            if action == "models":
                return self._json({"models": list_models()})
            if action == "accounts":
                if (query.get("refresh") or [""])[0] == "1":
                    accounts.forget_status()
                return self._json({"accounts": accounts.pool()})
            if action == "sessions":
                return self._json({"sessions": sessions_mod.list_meta(HOME)})
            if action == "session":
                sid = (query.get("id") or [""])[0]
                d = sessions_mod.get(HOME, sid)
                if not d:
                    return self._json({"error": "not found"}, 404)
                return self._json(d)
            if action == "providers":
                return self._json({"providers": provs_mod.list_masked(HOME)})
            if action == "system-prompt":
                try:
                    txt = open(os.path.join(HOME, "system-prompt.txt")).read()
                except Exception:
                    txt = ""
                return self._json({"text": txt})
            if action == "accounts/login":
                raw = (query.get("slug") or [""])[0]
                slug = raw if accounts.valid_slug(raw) else ""
                if not slug:
                    return self._json({"error": "bad slug"}, 400)
                if (query.get("refresh") or [""])[0] == "1":
                    accounts.forget_status(slug)
                return self._json(accounts.login_state(slug))
        self._json({"error": "not found"}, 404)

    def do_POST(self):
        route = self._guard()
        if route is None:
            return
        if route[:1] != ["api"] or len(route) < 2:
            return self._json({"error": "not found"}, 404)
        action = "/".join(route[1:])
        body = self._body()
        if action == "accounts/login":
            label = str(body.get("label") or "").strip()
            raw_slug = str(body.get("slug") or "")
            index = accounts.load_index()
            if raw_slug and accounts.valid_slug(raw_slug) and raw_slug in index:
                slug = raw_slug                   # re-link an existing account
            else:
                slug = accounts.slugify(label or "cursor")
                n = 2
                while slug in index:
                    slug = f"{accounts.slugify(label or 'cursor')}-{n}"
                    n += 1
            proc, url = accounts.start_login(slug, label or slug)
            if proc is None:
                return self._json({"ok": False, "slug": slug,
                                   "error": accounts.bin_error()}, 503)
            return self._json({"ok": True, "slug": slug, "url": url})
        if action == "accounts/remove":
            raw_slug = str(body.get("slug") or "")
            slug = raw_slug if accounts.valid_slug(raw_slug) else ""
            return self._json({"ok": bool(slug) and accounts.remove(slug),
                               "accounts": accounts.pool()})
        if action == "sessions/new":
            return self._json(sessions_mod.new_session(HOME, cwd=DEFAULT_CWD))
        if action == "sessions/rename":
            t = sessions_mod.rename(HOME, str(body.get("id") or ""),
                                    str(body.get("title") or ""))
            return self._json({"ok": t is not None, "title": t})
        if action == "sessions/forget":
            return self._json({"ok": sessions_mod.forget(HOME, str(body.get("id") or "")),
                               "sessions": sessions_mod.list_meta(HOME)})
        if action == "system-prompt":
            txt = str(body.get("text") or "")
            try:
                os.makedirs(HOME, exist_ok=True)
                open(os.path.join(HOME, "system-prompt.txt"), "w").write(txt)
            except Exception:
                pass
            ok = sessions_mod.apply_system_prompt(DEFAULT_CWD, txt, "cursor")
            return self._json({"ok": ok})
        if action == "rewind":
            sid = str(body.get("session") or "")
            try:
                n = int(body.get("turn") or 0)
            except Exception:
                n = 0
            d = sessions_mod.get(HOME, sid)
            if not d or n < 1:
                return self._json({"error": "bad session/turn"}, 400)
            cut = None
            seen = 0
            for i, t in enumerate(d["turns"]):
                if t["role"] == "user":
                    seen += 1
                    if seen == n:
                        cut = i + 1
                        if i + 1 < len(d["turns"]) and d["turns"][i + 1]["role"] == "assistant":
                            cut = i + 2
                        break
            if cut is None:
                return self._json({"error": "turn not found"}, 400)
            d, sha = sessions_mod.truncate_after(HOME, sid, cut)
            ok, detail = sessions_mod.rewind(d.get("cwd") or DEFAULT_CWD, sha)
            return self._json({"ok": True, "rewound_workspace": ok,
                               "detail": detail, "session": d})
        if action == "providers":
            pp, err = provs_mod.add(HOME, str(body.get("label") or ""),
                                    str(body.get("base") or ""),
                                    str(body.get("wire") or "openai"),
                                    str(body.get("strategy") or "wait"),
                                    body.get("keys") or ([] if not body.get("key") else [body.get("key")]),
                                    body.get("models") or [])
            if err:
                return self._json({"error": err}, 400)
            return self._json({"ok": True, "provider": pp,
                               "providers": provs_mod.list_masked(HOME)})
        if action == "providers/keys":
            pp = provs_mod.add_key(HOME, str(body.get("id") or ""),
                                   str(body.get("key") or ""))
            if not pp:
                return self._json({"error": "provider and key required"}, 400)
            return self._json({"ok": True, "providers": provs_mod.list_masked(HOME)})
        if action == "providers/keys/revive":
            pp = provs_mod.revive_key(HOME, str(body.get("id") or ""),
                                      str(body.get("kid") or ""))
            if not pp:
                return self._json({"error": "unknown provider"}, 404)
            return self._json({"ok": True, "providers": provs_mod.list_masked(HOME)})
        if action == "providers/keys/remove":
            provs_mod.remove_key(HOME, str(body.get("id") or ""),
                                 str(body.get("kid") or ""))
            return self._json({"ok": True, "providers": provs_mod.list_masked(HOME)})
        if action == "providers/keys/test":
            pid = str(body.get("id") or "")
            pp = provs_mod.get_by_id(HOME, pid)
            if not pp:
                return self._json({"error": "unknown provider"}, 404)
            kid = str(body.get("kid") or "")
            key = next((k["key"] for k in pp["keys"] if k["id"] == kid), None)
            if key is None and body.get("key"):
                key = str(body.get("key"))
            if key is None:
                return self._json({"error": "unknown key"}, 404)
            return self._json(provs_mod.test_key(HOME, pp, key))
        if action == "providers/models":
            pid = str(body.get("id") or "")
            pp = provs_mod.get_by_id(HOME, pid)
            if pp is None and body.get("base"):
                pp = {"id": "tmp", "label": "tmp", "base": str(body.get("base") or "").rstrip("/"),
                      "wire": str(body.get("wire") or "openai"), "strategy": "wait",
                      "models": [], "keys": []}
            if not pp:
                return self._json({"error": "unknown provider"}, 404)
            key = str(body.get("key") or "") or (
                next((k["key"] for k in provs_mod.available_keys(pp)), "") if pp["keys"] else "")
            models, err = provs_mod.fetch_models(HOME, pp, key or None)
            if err:
                return self._json({"error": err}, 502)
            return self._json({"ok": True, "models": models,
                               "providers": provs_mod.list_masked(HOME)})
        if action == "providers/strategy":
            pp = provs_mod.set_strategy(HOME, str(body.get("id") or ""),
                                        str(body.get("strategy") or ""))
            if not pp:
                return self._json({"error": "bad provider/strategy"}, 400)
            return self._json({"ok": True, "providers": provs_mod.list_masked(HOME)})
        if action == "providers/test":
            pid = str(body.get("id") or "")
            pp = provs_mod.get_by_id(HOME, pid)
            if not pp:
                return self._json({"error": "unknown provider"}, 404)
            ks = provs_mod.available_keys(pp)
            if not ks:
                return self._json({"ok": False, "detail": "no fresh key available"})
            return self._json(provs_mod.test_key(HOME, pp, ks[0]["key"]))
        if action == "providers/remove":
            provs_mod.remove(HOME, str(body.get("id") or ""))
            return self._json({"ok": True, "providers": provs_mod.list_masked(HOME)})

        if action == "stop":
            with JOB_LOCK:
                proc = JOB.get("proc")
                JOB["stopped"] = True
            if proc and proc.poll() is None:
                try:
                    os.killpg(os.getpgid(proc.pid), 15)
                except Exception:
                    pass
            return self._json({"ok": True})
        if action == "run":
            return self._run(body)
        self._json({"error": "not found"}, 404)

    # ------------------------------------------------------------------ run

    def _proxy(self, prov_id, sess, sp, collected, model=None):
        """Run the turn through a custom/local LLM provider instead of the CLI."""
        p = provs_mod.get_by_id(HOME, prov_id)
        if not p:
            try:
                self.wfile.write(sse("error", {"text": "unknown provider"}))
                self.wfile.write(sse("done", {"code": 1, "account": "provider",
                                              "session": sess["id"]}))
                self.wfile.flush()
            except Exception:
                pass
            return
        msgs = []
        if (sp or "").strip():
            msgs.append({"role": "system", "content": sp})
        for t in (sess.get("turns") or [])[-40:]:
            msgs.append({"role": "user" if t["role"] == "user" else "assistant",
                         "content": t["text"] or ""})

        def emit(t):
            collected.append(t)
            try:
                self.wfile.write(sse("event", {"type": "assistant",
                                               "subtype": "delta", "text": t}))
                self.wfile.flush()
            except Exception:
                pass
        try:
            self.wfile.write(sse("account", {"slug": p["label"]}))
            self.wfile.flush()
        except Exception:
            pass
        def on_key(masked, reason, strategy):
            try:
                self.wfile.write(sse("keyrotate", {"key": masked, "reason": reason,
                                                   "strategy": strategy}))
                self.wfile.flush()
            except Exception:
                pass

        def on_wait(secs):
            try:
                self.wfile.write(sse("keywait", {"secs": secs}))
                self.wfile.flush()
            except Exception:
                pass
        ok, err = provs_mod.stream_chat(HOME, p, msgs, emit, on_key, on_wait,
                                        model=model or None)
        if not ok:
            try:
                self.wfile.write(sse("error", {"text": err or "provider failed"}))
                self.wfile.flush()
            except Exception:
                pass
        sha = sessions_mod.checkpoint(sess.get("cwd") or DEFAULT_CWD, sess["id"])
        sessions_mod.append_turn(HOME, sess["id"], "assistant", "".join(collected),
                                 checkpoint=sha, account="llm:" + p["label"],
                                 model=model)
        try:
            self.wfile.write(sse("done", {"code": 0 if ok else 1,
                                          "account": "llm:" + p["label"],
                                          "model": model or "",
                                          "session": sess["id"]}))
            self.wfile.flush()
        except Exception:
            pass

    def _run(self, body):
        prompt = str(body.get("prompt") or "").strip()
        if not prompt:
            return self._json({"error": "empty prompt"}, 400)
        model = str(body.get("model") or "auto")
        mode = str(body.get("mode") or "agent")
        if mode not in ("agent", "ask", "plan"):
            mode = "agent"
        requested = str(body.get("account") or "")
        prov_id = str(body.get("provider") or "")
        first = requested if (accounts.valid_slug(requested) and
                              requested in accounts.load_index()) else accounts.pick()
        # a custom/local LLM provider needs no vendor account at all
        if not first and not prov_id:
            # No account is free right now. That is only a hard failure when
            # there is nothing signed in at all: parked accounts (limit reached,
            # waiting for their reset) must let the job start and wait.
            if not accounts.load_index():
                return self._json({"error": "No signed-in Cursor account. "
                                            "Add one in Accounts first."}, 400)
        cwd = str(body.get("cwd") or DEFAULT_CWD)
        if not os.path.isdir(cwd):
            cwd = DEFAULT_CWD
        sid = str(body.get("session_id") or "")
        sess = sessions_mod.get(HOME, sid) if sid else None
        if sess is None:
            sess = sessions_mod.new_session(HOME, cwd=cwd)
        try:
            sp = open(os.path.join(HOME, "system-prompt.txt")).read()
        except Exception:
            sp = ""
        if sp.strip():
            sessions_mod.apply_system_prompt(cwd, sp, "cursor")
        sess = sessions_mod.append_turn(HOME, sess["id"], "user", prompt)
        collected = []
        cli_sid = [sess.get("cli_session")]
        cli_owner = str(sess.get("account") or "")

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()

        prov_id = str(body.get("provider") or "")
        if prov_id:
            return self._proxy(prov_id, sess, sp, collected,
                                 model=model)

        used = []

        def sse(event, payload):
            return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n".encode()

        binary = bin_path()
        if binary is None:
            self.wfile.write(sse("error", {"text": accounts.bin_error()}))
            self.wfile.write(sse("done", {"ok": False}))
            return

        carried = [""]           # transcript to replay when the CLI session dies

        def prompt_for(slug):
            """The prompt, plus context when the old CLI session cannot follow."""
            if cli_sid[0] or not carried[0]:
                return prompt
            return carried[0] + "\n\n" + prompt

        def carry_transcript():
            turns = (sess.get("turns") or [])[-8:]
            # the current prompt is already in the session: do not repeat it
            while turns and turns[-1].get("role") == "user" and \
                    (turns[-1].get("text") or "").strip() == prompt:
                turns = turns[:-1]
            if not turns:
                return
            lines = ["%s: %s" % ("User" if t.get("role") == "user" else "Assistant",
                                 (t.get("text") or "")[:800]) for t in turns]
            carried[0] = ("(The previous account ran out of usage mid-conversation, so "
                          "this chat continues on a new account. Earlier messages:\n"
                          + "\n".join(lines) + ")")

        if cli_sid[0] and cli_owner and cli_owner != first:
            # the stored CLI session belongs to another account: it cannot be
            # resumed there, so carry the conversation over in the prompt
            cli_sid[0] = None
            carry_transcript()

        def attempt(slug):
            # cursor-agent 2026.11: --mode only accepts plan|ask; agent is the
            # default. Passing "--mode agent" made every run exit 1 instantly.
            cmd = [binary, "-p", prompt_for(slug), "--output-format", "stream-json",
                   "--stream-partial-output"]
            if mode in ("ask", "plan"):
                cmd += ["--mode", mode]
            # the workspace is our own private dir; without --trust the CLI
            # stops at an interactive "Workspace Trust Required" prompt and
            # exits 1 with no output at all.
            # --yolo = full access: run everything (shell, writes) without prompts
            cmd += ["--model", model, "--approve-mcps", "--trust", "--yolo"]
            if cli_sid[0] and cli_owner == slug:
                cmd += ["--resume", cli_sid[0]]
            env = accounts._env(slug)
            env["CURSOR_WORKDIR"] = cwd
            proc = subprocess.Popen(cmd, cwd=cwd, env=env,
                                    stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE,
                                    stdin=subprocess.DEVNULL, text=True, bufsize=1,
                                    start_new_session=True)
            with JOB_LOCK:
                JOB["proc"], JOB["stopped"] = proc, False
            self.wfile.write(sse("account", {"slug": slug}))
            self.wfile.flush()
            limited = False
            streamed = False
            err_lines = []
            match = [""]         # the line that tripped the limit marker
            sent = [""]          # assistant text already forwarded as deltas
            for stream, event in ((proc.stdout, "event"), (proc.stderr, "log")):
                for line in stream:
                    line = line.rstrip("\n")
                    if not line.strip():
                        continue
                    if event == "log":
                        err_lines.append(line)
                        if hits_limit(line):
                            limited = True
                            match[0] = line[:300]
                            print("LIMIT MATCH (stderr):", line[:300], flush=True)
                        try:
                            self.wfile.write(sse("log", {"text": line}))
                            self.wfile.flush()
                        except Exception:
                            pass
                        continue
                    try:
                        obj = json.loads(line)
                    except Exception:
                        # unparseable line: surface as log, never as reply text
                        try:
                            self.wfile.write(sse("log", {"text": line}))
                            self.wfile.flush()
                        except Exception:
                            pass
                        continue
                    # thinking deltas and the user/system echo would otherwise
                    # be rendered as the assistant's reply
                    if obj.get("type") == "system" and obj.get("subtype") == "init":
                        cli_sid[0] = obj.get("session_id") or obj.get("sessionId") or cli_sid[0]
                    _ev = stream_tools.tool_event(obj)
                    if _ev:
                        try:
                            self.wfile.write(sse("tool", _ev))
                            self.wfile.flush()
                        except Exception:
                            pass
                    if obj.get("type") == "result":
                        continue          # final summary: deltas already carry it
                    if obj.get("type") in ("thinking", "system", "user"):
                        continue
                    if obj.get("type") == "assistant":
                        atext = extract_text(obj)
                        if "timestamp_ms" in obj:      # incremental delta
                            sent[0] += atext
                        else:                          # completed message
                            extra = atext[len(sent[0]):] if atext.startswith(sent[0]) else atext
                            sent[0] = atext
                            if not extra:
                                continue               # deltas already covered it
                            obj = {"type": "assistant", "subtype": "delta",
                                   "text": extra}
                    text = extract_text(obj)
                    if text:
                        streamed = True
                        collected.append(text)
                    if hits_limit(text) or hits_limit(line):
                        limited = True
                        match[0] = line[:300]
                        print("LIMIT MATCH (stdout):", line[:300], flush=True)
                    with JOB_LOCK:
                        stopped = JOB["stopped"]
                    if stopped:
                        break
                    self.wfile.write(sse(event, obj))
                    self.wfile.flush()
                if stream is proc.stdout:
                    continue
            code = proc.wait(timeout=10) if proc.poll() is None else proc.poll()
            return code, limited, "\n".join(err_lines[-12:]), streamed, match[0]

        slug = first
        waits = 0

        # every account is parked on its own reset time: do NOT reject the job.
        # Wait for the account that comes back soonest, then keep working.
        while not slug and waits < WAIT_ROUNDS:
            wslug, until = accounts.soonest_reset()
            secs = int(until - time.time()) if until else 0
            if not wslug or not until or secs <= 0 or secs > WAIT_MAX_SECONDS:
                break
            with JOB_LOCK:
                if JOB["stopped"]:
                    return None
            waits += 1
            try:
                self.wfile.write(sse("wait", {"secs": secs, "slug": wslug,
                                              "round": waits, "max": WAIT_ROUNDS}))
                self.wfile.flush()
            except Exception:
                return None
            deadline = time.time() + secs + 1
            while time.time() < deadline:
                time.sleep(1)
                with JOB_LOCK:
                    if JOB["stopped"]:
                        break
            with JOB_LOCK:
                if JOB["stopped"]:
                    return None
            slug = accounts.pick()
            used[:] = []

        if not slug:
            wslug, until = accounts.soonest_reset()
            detail = ""
            if until:
                detail = " (next reset %s)" % time.strftime(
                    "%H:%M", time.localtime(until))
            try:
                self.wfile.write(sse("error", {"text": "every signed-in account is "
                                                       "out of usage right now" + detail}))
                self.wfile.write(sse("done", {"code": 1, "model": model,
                                              "session": sess["id"]}))
                self.wfile.flush()
            except Exception:
                pass
            return None

        while slug:
            used.append(slug)
            try:
                code, limited, err_tail, streamed, matched = attempt(slug)
            except (BrokenPipeError, ConnectionResetError):
                return None
            except Exception as exc:
                try:
                    self.wfile.write(sse("error", {"text": str(exc)}))
                    self.wfile.flush()
                except Exception:
                    pass
                return None
            reply = "".join(collected).strip()
            # A reply that IS the limit notice must rotate even when the CLI
            # exited 0; an upsell mention in stderr next to a real answer must
            # not knock the account out of the pool.
            reply_is_limit = is_limit_reply(reply)
            if code != 0 and not limited and auth_issue(err_tail + "\n" + reply):
                # the vendor flagged this server (new device / dead login):
                # explain it once, do NOT rotate accounts or park anything
                try:
                    self.wfile.write(sse("error", {"text": (err_tail or reply)[:300],
                                                   "auth": 1}))
                    self.wfile.write(sse("done", {"code": code or 1,
                                                  "account": slug, "model": model,
                                                  "session": sess["id"]}))
                    self.wfile.flush()
                except Exception:
                    pass
                return None
            if limited and (code != 0 or not streamed or reply_is_limit):
                accounts.mark_exhausted(slug, matched or err_tail)
                cli_sid[0] = None            # that CLI session died with the account
                carry_transcript()
                nxt = accounts.pick(exclude=used)
                if nxt:
                    collected.clear()        # the new account restarts the task clean
                    try:
                        self.wfile.write(sse("switch", {"from": slug, "to": nxt,
                                                        "reason": "usage limit",
                                                        "reset": 1}))
                        self.wfile.flush()
                    except Exception:
                        return None
                    slug = nxt
                    continue
                # every account is parked: keep the job alive and wait for the
                # one that comes back soonest, instead of stopping the work.
                wslug, until = accounts.soonest_reset()
                secs = int(until - time.time()) if until else 0
                with JOB_LOCK:
                    stopped = JOB["stopped"]
                if until and 0 < secs <= WAIT_MAX_SECONDS and waits < WAIT_ROUNDS and not stopped:
                    waits += 1
                    try:
                        self.wfile.write(sse("wait", {"secs": secs, "slug": wslug,
                                                      "round": waits,
                                                      "max": WAIT_ROUNDS}))
                        self.wfile.flush()
                    except Exception:
                        return None
                    deadline = time.time() + secs + 1
                    while time.time() < deadline:
                        time.sleep(1)
                        with JOB_LOCK:
                            if JOB["stopped"]:
                                break
                    if until and until > time.time():
                        accounts.mark_exhausted(wslug, "")   # still parked: default window
                    used[:] = [u for u in used if u != wslug]
                    slug = wslug
                    continue
                detail = ""
                if until:
                    detail = " (next reset %s)" % time.strftime(
                        "%H:%M", time.localtime(until))
                try:
                    self.wfile.write(sse("error", {"text": "every signed-in account is "
                                                           "out of usage right now" + detail}))
                    self.wfile.flush()
                except Exception:
                    pass
                if collected:
                    sha = sessions_mod.checkpoint(cwd, sess["id"])
                    sessions_mod.append_turn(HOME, sess["id"], "assistant", reply,
                                             checkpoint=sha, account=slug,
                                             model=model)
                try:
                    self.wfile.write(sse("done", {"code": code or 1, "account": slug,
                                                  "model": model,
                                                  "session": sess["id"]}))
                    self.wfile.flush()
                except Exception:
                    pass
                return None
            if code != 0 and not streamed and not limited and err_tail:
                # surface the CLI's own error instead of a silent "exit 1"
                try:
                    self.wfile.write(sse("error", {"text": err_tail}))
                    self.wfile.flush()
                except Exception:
                    pass
            sha = sessions_mod.checkpoint(cwd, sess["id"])
            sessions_mod.append_turn(HOME, sess["id"], "assistant",
                                     "".join(collected), checkpoint=sha,
                                     account=slug, cli_session=cli_sid[0],
                                     model=model)
            try:
                self.wfile.write(sse("done", {"code": code, "account": slug,
                                              "model": model,
                                              "session": sess["id"]}))
                self.wfile.flush()
            except Exception:
                pass
            return None
        try:
            self.wfile.write(sse("error", {"text": "every signed-in account is "
                                                   "out of usage right now"}))
            self.wfile.flush()
        except Exception:
            pass
        return None


def main():
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"[cursor-web] http://127.0.0.1:{PORT}/{TOKEN}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
