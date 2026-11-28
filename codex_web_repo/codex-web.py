#!/usr/bin/env python3
"""codex-web.py — web host for the Codex CLI.

Mobile-friendly browser front end for Codex: streaming chat, model picker,
workspace browser, file viewer, and session list with resume.
Everything runs through the local `codex` binary, so the ChatGPT session
already installed on this machine is what backs it.

    python3 codex-web.py                 # serve on :8098
    PORT=9000 LINK_TOKEN=secret python3 codex-web.py
"""
import json
import os
import pathlib
import re
import secrets
import sys
import signal
import subprocess
import threading
import time
import urllib.parse
import urllib.request
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import chat_sessions as sessions_mod
import llm_providers as provs_mod
import limit_times

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import codex_accounts as accounts
import codex_skills as skills
import codex_history as history
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CODEX_HOME = pathlib.Path(os.environ.get("CODEX_HOME", pathlib.Path.home() / ".codex"))
CODEXH = str(CODEX_HOME)
TOKEN = os.environ.get("LINK_TOKEN") or secrets.token_urlsafe(12)
PORT = int(os.environ.get("PORT", "8098"))
DEFAULT_CWD = os.environ.get("DEFAULT_CWD", str(pathlib.Path.home()))
CODEX_BIN = os.environ.get("CODEX_BIN", "codex")
DEVICE_URL = "https://auth.openai.com/codex/device"
MAX_FILE_BYTES = 400_000
SKIP_DIRS = {"/proc", "/sys", "/dev", "/run", "/snap"}

QUEUE_RETRY_SECONDS = int(os.environ.get("CODEX_QUEUE_RETRY", "300"))
QUEUE_MAX_RETRIES = int(os.environ.get("CODEX_QUEUE_MAX", "12"))
MAX_ROTATIONS = int(os.environ.get("CODEX_MAX_ROTATIONS", "8"))
JOBS = {}
JOB_LOCK = threading.Lock()
LOGINS = {}
LOGIN_LOCK = threading.Lock()


def job_new(cmd, cwd, model, prompt):
    job_id = secrets.token_hex(6)
    with JOB_LOCK:
        JOBS[job_id] = {
            "id": job_id, "cmd": cmd, "cwd": cwd, "model": model, "prompt": prompt,
            "started": time.time(), "proc": None, "state": "running", "thread_id": None,
        }
    return JOBS[job_id]


def job_get(job_id):
    with JOB_LOCK:
        return JOBS.get(job_id)


def job_drop(job_id):
    with JOB_LOCK:
        JOBS.pop(job_id, None)


# ------------------------------------------------------------------- helpers --

def sse(event, data):
    payload = json.dumps({"event": event, "data": data}, ensure_ascii=False)
    return f"data: {payload}\n\n".encode()


def list_models():
    models = []
    try:
        out = subprocess.run(
            ["python3", str(pathlib.Path(__file__).with_name("codex_chat.py")), "--list-models"],
            capture_output=True, text=True, timeout=30,
            env={**os.environ, "CODEX_HOME": str(CODEX_HOME)},
        )
        models = [m.strip() for m in out.stdout.splitlines() if m.strip()]
    except Exception:
        pass
    if not models:
        for slug in accounts.load_index():
            try:
                models = accounts.models(slug)
            except Exception:
                continue
            if models: break
    if not models:
        # Original project defaults. Actual account model catalog, when
        # available, takes precedence; defaults do not guarantee access.
        models = ["gpt-6-luna", "gpt-5.6-terra", "gpt-5.6-luna", "gpt-reserve"]
    return models


def safe_workspace(path):
    root = pathlib.Path(DEFAULT_CWD).resolve()
    path = pathlib.Path(path or root).resolve()
    if not path.is_relative_to(root):
        raise PermissionError("outside workspace")
    return str(path)


def list_dir(path):
    path = safe_workspace(path)
    if not os.path.isdir(path):
        raise FileNotFoundError(path)
    entries = []
    with os.scandir(path) as it:
        for entry in it:
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            entries.append({
                "name": entry.name,
                "path": entry.path,
                "dir": entry.is_dir(follow_symlinks=False),
                "size": st.st_size,
                "mtime": st.st_mtime,
                "hidden": entry.name.startswith("."),
            })
    entries.sort(key=lambda e: (not e["dir"], e["name"].lower()))
    return {"path": path, "parent": os.path.dirname(path) if path != str(pathlib.Path(DEFAULT_CWD).resolve()) else None,
            "entries": entries[:800]}


def read_file(path):
    path = safe_workspace(path)
    if not os.path.isfile(path):
        raise FileNotFoundError(path)
    size = os.path.getsize(path)
    if size > MAX_FILE_BYTES:
        with open(path, "rb") as fh:
            head = fh.read(4096)
        return {"path": path, "size": size, "truncated": True, "binary": True,
                "content": "", "head": head.decode("utf-8", "replace")}
    data = open(path, "rb").read()
    if b"\x00" in data[:4096]:
        return {"path": path, "size": size, "truncated": False, "binary": True, "content": ""}
    return {"path": path, "size": size, "truncated": False, "binary": False,
            "content": data.decode("utf-8", "replace")}


def fetch_limits():
    try:
        auth = json.loads((CODEX_HOME / "auth.json").read_text())
    except (OSError, ValueError):
        # The web app normally signs in to per-account homes, not the main home.
        index = accounts.load_index()
        current = accounts.current_account()
        slugs = ([current] if current in index else []) + [x for x in index if x != current]
        for slug in slugs:
            if accounts.valid_slug(slug) and (accounts.account_home(slug) / "auth.json").exists():
                data = accounts.usage(slug)
                if data.get("reason"): return {"error": data["reason"]}
                return data
        return {"error": "not logged in"}
    tokens = auth.get("tokens", {})
    tok = tokens.get("access_token")
    if not tok:
        return {"error": "not logged in"}
    req = urllib.request.Request(
        "https://chatgpt.com/backend-api/codex/usage?client_version=0.167.2")
    req.add_header("Authorization", f"Bearer {tok}")
    req.add_header("chatgpt-account-id", tokens.get("account_id", ""))
    req.add_header("User-Agent", "codex_cli_rs/0.167.2")
    try:
        usage = json.loads(urllib.request.urlopen(req, timeout=20).read().decode())
    except Exception as exc:
        return {"error": str(exc)}
    rl = usage.get("rate_limit", {})
    windows = {}
    for name in ("primary_window", "secondary_window"):
        w = rl.get(name)
        if w:
            windows[name] = {
                "used_percent": w.get("used_percent"),
                "window_seconds": w.get("limit_window_seconds"),
                "resets_at": w.get("reset_at"),
            }
    return {
        "email": usage.get("email"),
        "plan": usage.get("plan_type"),
        "allowed": rl.get("allowed"),
        "limit_reached": rl.get("limit_reached"),
        "windows": windows,
        "promo": (usage.get("promo") or {}).get("message"),
        "unlimited": (usage.get("credits") or {}).get("unlimited"),
    }


def list_sessions(limit=60, home=None, slug="main"):
    root = (home or CODEX_HOME) / "sessions"
    sessions = []
    try: names = history.titles(CODEX_HOME)
    except (OSError, ValueError): names = {}
    if not root.exists():
        return sessions
    files = sorted(root.rglob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    for path in files[:limit]:
        meta, first_user = {}, ""
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                for i, line in enumerate(fh):
                    try:
                        rec = json.loads(line)
                    except Exception:
                        continue
                    if rec.get("type") == "session_meta":
                        meta = rec.get("payload", {})
                    elif rec.get("type") == "response_item" and not first_user:
                        payload = rec.get("payload", {})
                        if payload.get("type") == "message" and payload.get("role") == "user":
                            content = payload.get("content", [])
                            for part in content:
                                if isinstance(part, dict) and part.get("text"):
                                    first_user = history.clean_user_text(part["text"])
                                    if first_user: break
                            if first_user:
                                break
                    if meta and first_user:
                        break
        except OSError:
            continue
        try: modified = path.stat().st_mtime
        except OSError: continue
        sessions.append({
            "account": slug,
            "id": meta.get("session_id") or meta.get("id") or path.stem,
            "cwd": meta.get("cwd", ""),
            "time": meta.get("timestamp", ""),
            "model": meta.get("model", ""),
            "originator": meta.get("originator", ""),
            "preview": (first_user or "").replace("\n", " ")[:160],
            "title": names.get(history.key(slug, meta.get("session_id") or meta.get("id") or path.stem), ""),
            "modified": modified,
        })
    return sessions


def turn_models_file():
    return pathlib.Path(CODEXH) / "turn-models.json"


def log_turn_model(key, model):
    """Remember which model answered turn N of a thread (for the UI footer)."""
    if not key or not model:
        return
    try:
        p = turn_models_file()
        data = json.loads(p.read_text()) if p.exists() else {}
        data.setdefault(key, []).append(model)
        data[key] = data[key][-200:]
        p.write_text(json.dumps(data))
    except Exception:
        pass


def turn_models(key):
    try:
        return (json.loads(turn_models_file().read_text()) or {}).get(key) or []
    except Exception:
        return []


def read_session(slug, session_id):
    """Read conversation records from a known account's Codex session.

    Do not accept paths or access arbitrary files; session identity is checked
    against metadata and a filename inside that account's sessions directory.
    """
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", session_id or ""):
        raise ValueError("invalid session id")
    if slug == "main":
        home = CODEX_HOME
    elif accounts.valid_slug(slug) and slug in accounts.load_index():
        home = accounts.account_home(slug)
    else:
        raise FileNotFoundError("account not found")
    info = next((x for x in list_sessions(limit=10000, home=home, slug=slug)
                 if x["id"] == session_id), None)
    if not info:
        raise FileNotFoundError("session not found")
    root = (home / "sessions").resolve()
    candidates = [p for p in root.rglob("*.jsonl")
                  if p.name.endswith(session_id + ".jsonl") and p.resolve().is_relative_to(root)]
    if not candidates:
        raise FileNotFoundError("session file not found")
    path = max(candidates, key=lambda p: p.stat().st_mtime)
    messages, fallback = [], []
    size = 0
    with path.open("r", encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                record = json.loads(line)
            except (ValueError, TypeError):
                continue
            payload = record.get("payload") or {}
            if not isinstance(payload, dict):
                continue
            role, text = None, ""
            if record.get("type") == "response_item" and payload.get("type") == "message":
                role = payload.get("role")
                content = payload.get("content") or []
                if isinstance(content, str): text = content
                elif isinstance(content, list):
                    text = "\n".join(part.get("text", "") for part in content
                                      if isinstance(part, dict) and isinstance(part.get("text"), str))
            elif record.get("type") == "event_msg" and payload.get("type") in ("user_message", "agent_message"):
                role = "user" if payload.get("type") == "user_message" else "assistant"
                text = payload.get("message") or ""
                if not isinstance(text, str): text = ""
                if text.strip(): fallback.append({"role": role, "text": text[:100000]})
                continue
            if role not in ("user", "assistant") or not text.strip(): continue
            if role == "user":
                text = history.clean_user_text(text)
                if not text: continue
            text = text[:100000]
            size += len(text)
            messages.append({"role": role, "text": text})
            if size > 2000000: break
    info["messages"] = (messages or fallback)[-500:]
    return info


def session_files(slug, session_id):
    """Find exact local rollout files, confined to a registered account."""
    if not isinstance(session_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", session_id):
        raise ValueError("Invalid session ID")
    if slug == "main":
        home = CODEX_HOME
    elif isinstance(slug, str) and accounts.valid_slug(slug) and slug in accounts.load_index():
        home = accounts.account_home(slug)
        if not home.resolve().is_relative_to(accounts.ACCOUNTS_DIR.resolve()):
            raise PermissionError("Invalid account location")
    else:
        raise FileNotFoundError("Account not found")
    root = (home / "sessions").resolve()
    if not root.is_relative_to(home.resolve()): raise PermissionError("Invalid sessions location")
    result = []
    if root.is_dir():
        for file in root.rglob("*.jsonl"):
            if file.is_symlink() or not file.name.endswith(session_id + ".jsonl"):
                continue
            if not file.resolve().is_relative_to(root): continue
            try:
                with file.open(encoding="utf-8", errors="replace") as fh:
                    for i, line in enumerate(fh):
                        if i > 30: break
                        try: record = json.loads(line)
                        except ValueError: continue
                        if record.get("type") == "session_meta":
                            meta = record.get("payload") or {}
                            if session_id in (meta.get("id"), meta.get("session_id")):
                                result.append(file)
                            break
            except OSError: continue
    if not result: raise FileNotFoundError("Session not found")
    return result


def delete_session(slug, session_id):
    with JOB_LOCK:
        if any(j.get("state") == "running" and j.get("thread_id") == session_id and j.get("account") == slug for j in JOBS.values()):
            raise RuntimeError("Stop the active session before deleting it")
        files = session_files(slug, session_id)
        for file in files: file.unlink()
    try: history.forget(CODEX_HOME, slug, session_id)
    except (OSError, ValueError):
        # The rollout is already removed; do not report it as a failed deletion.
        print("[codex-web] Could not remove the obsolete title metadata", file=sys.stderr)


# ------------------------------------------------------------------- rewind ---
CKPT_FILE = pathlib.Path(CODEXH) / "web-checkpoints.json"


def _ck_load():
    try:
        return json.loads(CKPT_FILE.read_text() or "{}")
    except Exception:
        return {}


def _ck_save(data):
    try:
        CKPT_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = CKPT_FILE.with_suffix(".json")
        tmp.write_text(json.dumps(data))
        tmp.replace(CKPT_FILE)
    except Exception:
        pass


def ck_record(key, cwd, turn, sha):
    """Workspace state captured BEFORE `turn` ran, for real rewinds."""
    if not sha:
        return
    with JOB_LOCK:
        data = _ck_load()
        e = data.setdefault(str(key), {"cwd": str(cwd or ""), "turns": []})
        e["cwd"] = str(cwd or "")
        e["turns"] = [t for t in e.get("turns", []) if t.get("turn") != int(turn)]
        e["turns"].append({"turn": int(turn), "sha": sha, "at": time.time()})
        e["turns"] = sorted(e["turns"], key=lambda x: x.get("turn", 0))[-200:]
        _ck_save(data)


def ck_lookup(key, keep_turn):
    """Checkpoint to restore when turns up to `keep_turn` are kept.

    Turns are recorded before they run, so the record of turn keep_turn+1 is
    exactly the workspace state right after keep_turn finished.
    """
    with JOB_LOCK:
        e = _ck_load().get(str(key)) or {}
    cwd = e.get("cwd") or ""
    for t in e.get("turns", []):
        if int(t.get("turn", 0)) == int(keep_turn) + 1:
            return t.get("sha"), cwd
    # No record of the state right after the kept turn: the workspace is
    # already where it should be, so do not roll anything back.
    return None, cwd


def _rollout_lines(path):
    try:
        return path.read_text(encoding="utf-8", errors="replace").splitlines(True)
    except OSError:
        return []


def _user_turn_starts(lines):
    """Line index where each user turn begins inside one rollout file."""
    recs = []
    for line in lines:
        try:
            recs.append(json.loads(line))
        except (ValueError, TypeError):
            recs.append(None)
    def is_item_user(r):
        if not r or r.get("type") != "response_item":
            return False
        pl = r.get("payload") or {}
        return isinstance(pl, dict) and pl.get("type") == "message" and pl.get("role") == "user"
    def is_event_user(r):
        if not r or r.get("type") != "event_msg":
            return False
        pl = r.get("payload") or {}
        return isinstance(pl, dict) and pl.get("type") == "user_message"
    primary = is_item_user if any(is_item_user(r) for r in recs) else is_event_user
    starts = [i for i, r in enumerate(recs) if primary(r)]
    merged = []
    for i in starts:
        # only an event_msg twin sitting DIRECTLY before its response_item
        # belongs to the same turn; a wider gap is the NEXT user turn and
        # merging it made rewinds past turn 1 delete nothing at all
        if merged and i - merged[-1] == 1:
            continue
        merged.append(i)
    return merged


def truncate_session(slug, session_id, keep_turns):
    """Delete every rollout record from turn keep_turns+1 onwards."""
    removed = 0
    for path in session_files(slug, session_id):
        lines = _rollout_lines(path)
        if not lines:
            continue
        starts = _user_turn_starts(lines)
        if keep_turns >= len(starts):
            continue
        cut = starts[keep_turns]
        # a turn's event_msg twin can sit just before its response_item record
        while cut > 0:
            try:
                prev = json.loads(lines[cut - 1])
            except (ValueError, TypeError):
                break
            pl = (prev or {}).get("payload") if isinstance(prev, dict) else None
            if (isinstance(prev, dict) and prev.get("type") == "event_msg"
                    and isinstance(pl, dict) and pl.get("type") == "user_message"):
                cut -= 1
                continue
            break
        if cut <= 0:
            continue
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text("".join(lines[:cut]), encoding="utf-8")
        tmp.replace(path)
        removed += len(lines) - cut
    return removed


# -------------------------------------------------------------------- handler --

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "codex-web"

    def log_message(self, *args):
        pass

    def _guard(self):
        path = urllib.parse.urlparse(self.path).path
        parts = [p for p in path.split("/") if p]
        if not parts or parts[0] != TOKEN:
            self._json({"error": "forbidden"}, 403)
            return None
        return parts[1:]

    def _json(self, payload, status=200):
        raw = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _html(self, body, status=200):
        raw = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode())
        except Exception:
            return {}

    def do_GET(self):
        route = self._guard()
        if route is None:
            return
        query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        name = route[0] if route else ""
        # the rest of the path is the action; it can have more than one
        # segment (e.g. "accounts/login"), so it must NOT be split on "/"
        sub = "/".join(route[1:])

        try:
            if name in ("", "index"):
                page = (pathlib.Path(__file__).with_name("codex-web.html"))
                return self._html(page.read_text())
            if name == "api" and len(route) > 1:
                action = sub
                if action == "skills":
                    skill_cwd = safe_workspace(query.get("cwd", [DEFAULT_CWD])[0])
                    slug = accounts.current_account()
                    skill_home = accounts.account_home(slug) if accounts.valid_slug(slug) and slug in accounts.load_index() else CODEX_HOME
                    if skill_home == CODEX_HOME and not (CODEX_HOME / "auth.json").exists():
                        for a in accounts.load_index():
                            if accounts.valid_slug(a) and (accounts.account_home(a) / "auth.json").exists():
                                skill_home = accounts.account_home(a); break
                    return self._json(skills.discovered(skill_cwd, CODEX_BIN, skill_home))
                if action == "models":
                    return self._json({"models": list_models(),
                                       "cwd": DEFAULT_CWD,
                                       "home": str(pathlib.Path.home()),
                                       "limits": fetch_limits()})
                if action == "dirs":
                    return self._json(list_dir(query.get("path", [DEFAULT_CWD])[0]))
                if action == "file":
                    return self._json(read_file(query.get("path", [""])[0]))
                if action == "sessions":
                    sessions = list_sessions()
                    for slug in accounts.load_index():
                        if accounts.valid_slug(slug):
                            sessions.extend(list_sessions(home=accounts.account_home(slug), slug=slug))
                    for m in sessions_mod.list_meta(str(CODEX_HOME)):
                        sessions.append({"id": m["id"], "title": m["title"],
                                         "preview": "", "account": "llm",
                                         "cwd": m.get("cwd"),
                                         "modified": m.get("updated"), "prov": 1})
                    sessions.sort(key=lambda x: x.get("modified", 0), reverse=True)
                    return self._json({"sessions": sessions[:60]})
                if action == "session":
                    slug = query.get("account", ["main"])[0]
                    session_id = query.get("id", [""])[0]
                    if slug == "llm":
                        d = sessions_mod.get(str(CODEX_HOME), session_id)
                        if not d:
                            return self._json({"error": "not found"}, 404)
                        return self._json({"id": d["id"], "cwd": d.get("cwd"),
                                             "messages": [{"role": t["role"],
                                                           "text": t["text"],
                                                           "model": t.get("model"),
                                                           "account": t.get("account")}
                                                          for t in d.get("turns", [])]})
                    data = read_session(slug, session_id)
                    models = turn_models("%s:%s" % (slug, session_id))
                    i = 0
                    for m in data.get("messages") or []:
                        if m.get("role") == "assistant" and i < len(models):
                            m["model"] = models[i]
                            m["account"] = slug
                            i += 1
                    return self._json(data)
                if action == "providers":
                    return self._json({"providers": provs_mod.list_masked(str(CODEX_HOME))})
                if action == "system-prompt":
                    try:
                        txt = open(os.path.join(CODEXH, "system-prompt.txt")).read()
                    except Exception:
                        txt = ""
                    return self._json({"text": txt, "cwd": str(DEFAULT_CWD)})
                if action == "accounts":
                    main_state = None
                    main_auth = CODEX_HOME / "auth.json"
                    if main_auth.exists():
                        try:
                            data = json.loads(main_auth.read_text())
                            tokens = data.get("tokens", {})
                            main_state = {"access_token": tokens.get("access_token"),
                                          "account_id": tokens.get("account_id", "")}
                        except Exception:
                            main_state = None
                    return self._json({"accounts": accounts.pool(),
                                       "main": accounts._main_usage(main_state or {}),
                                       "current": accounts.current_account()})
                if action == "accounts/login":
                    return self._account_login_state(query)
                if action == "limits":
                    return self._json(fetch_limits())
                if action == "health":
                    return self._json({"ok": True, "jobs": len(JOBS)})
            self._json({"error": "not found"}, 404)
        except FileNotFoundError as exc:
            self._json({"error": f"not found: {exc}"}, 404)
        except PermissionError as exc:
            self._json({"error": f"permission denied: {exc}"}, 403)
        except Exception as exc:
            self._json({"error": str(exc)}, 500)

    def do_POST(self):
        route = self._guard()
        if route is None:
            return
        body = self._body()
        name = route[0] if route else ""
        sub = "/".join(route[1:])

        if name == "api" and len(route) > 1:
            action = sub
            if action == "providers":
                pp, err = provs_mod.add(CODEXH, str(body.get("label") or ""),
                                        str(body.get("base") or ""),
                                        str(body.get("wire") or "openai"),
                                        str(body.get("strategy") or "wait"),
                                        body.get("keys") or ([] if not body.get("key") else [body.get("key")]),
                                        body.get("models") or [])
                if err:
                    return self._json({"error": err}, 400)
                return self._json({"ok": True, "provider": pp,
                                   "providers": provs_mod.list_masked(CODEXH)})
            if action == "providers/keys":
                pp = provs_mod.add_key(CODEXH, str(body.get("id") or ""),
                                       str(body.get("key") or ""))
                if not pp:
                    return self._json({"error": "provider and key required"}, 400)
                return self._json({"ok": True, "providers": provs_mod.list_masked(CODEXH)})
            if action == "providers/keys/revive":
                pp = provs_mod.revive_key(CODEXH, str(body.get("id") or ""),
                                                      str(body.get("kid") or ""))
                if not pp:
                        return self._json({"error": "unknown provider"}, 404)
                return self._json({"ok": True, "providers": provs_mod.list_masked(CODEXH)})
            if action == "providers/keys/remove":
                provs_mod.remove_key(CODEXH, str(body.get("id") or ""),
                                     str(body.get("kid") or ""))
                return self._json({"ok": True, "providers": provs_mod.list_masked(CODEXH)})
            if action == "providers/keys/test":
                pid = str(body.get("id") or "")
                pp = provs_mod.get_by_id(CODEXH, pid)
                if not pp:
                    return self._json({"error": "unknown provider"}, 404)
                kid = str(body.get("kid") or "")
                key = next((k["key"] for k in pp["keys"] if k["id"] == kid), None)
                if key is None and body.get("key"):
                    key = str(body.get("key"))
                if key is None:
                    return self._json({"error": "unknown key"}, 404)
                return self._json(provs_mod.test_key(CODEXH, pp, key))
            if action == "providers/models":
                pid = str(body.get("id") or "")
                pp = provs_mod.get_by_id(CODEXH, pid)
                if pp is None and body.get("base"):
                    pp = {"id": "tmp", "label": "tmp", "base": str(body.get("base") or "").rstrip("/"),
                          "wire": str(body.get("wire") or "openai"), "strategy": "wait",
                          "models": [], "keys": []}
                if not pp:
                    return self._json({"error": "unknown provider"}, 404)
                key = str(body.get("key") or "") or (
                    next((k["key"] for k in provs_mod.available_keys(pp)), "") if pp["keys"] else "")
                models, err = provs_mod.fetch_models(CODEXH, pp, key or None)
                if err:
                    return self._json({"error": err}, 502)
                return self._json({"ok": True, "models": models,
                                   "providers": provs_mod.list_masked(CODEXH)})
            if action == "providers/strategy":
                pp = provs_mod.set_strategy(CODEXH, str(body.get("id") or ""),
                                            str(body.get("strategy") or ""))
                if not pp:
                    return self._json({"error": "bad provider/strategy"}, 400)
                return self._json({"ok": True, "providers": provs_mod.list_masked(CODEXH)})
            if action == "providers/test":
                pid = str(body.get("id") or "")
                pp = provs_mod.get_by_id(CODEXH, pid)
                if not pp:
                    return self._json({"error": "unknown provider"}, 404)
                ks = provs_mod.available_keys(pp)
                if not ks:
                    return self._json({"ok": False, "detail": "no fresh key available"})
                return self._json(provs_mod.test_key(CODEXH, pp, ks[0]["key"]))
            if action == "providers/remove":
                provs_mod.remove(CODEXH, str(body.get("id") or ""))
                return self._json({"ok": True, "providers": provs_mod.list_masked(CODEXH)})

            if action == "system-prompt":
                txt = str(body.get("text") or "")
                try:
                    os.makedirs(CODEXH, exist_ok=True)
                    open(os.path.join(CODEXH, "system-prompt.txt"), "w").write(txt)
                except Exception:
                    pass
                ok = sessions_mod.apply_system_prompt(str(DEFAULT_CWD), txt, "codex")
                return self._json({"ok": ok})
            if action == "sessions/rewind":
                return self._rewind(body)
            if action in ("sessions/rename", "sessions/delete"):
                slug, session_id = body.get("account", ""), body.get("id", "")
                if slug == "llm":
                    if action == "sessions/rename":
                        t = sessions_mod.rename(str(CODEX_HOME), session_id,
                                                str(body.get("title") or ""))
                        return self._json({"ok": True, "title": t})
                    sessions_mod.forget(str(CODEX_HOME), session_id)
                    return self._json({"ok": True})
                try:
                    session_files(slug, session_id)
                    if action == "sessions/rename":
                        title = history.rename(CODEX_HOME, slug, session_id, body.get("title"))
                        return self._json({"ok": True, "title": title})
                    delete_session(slug, session_id)
                    return self._json({"ok": True})
                except FileNotFoundError:
                    return self._json({"error": "Session not found"}, 404)
                except PermissionError:
                    return self._json({"error": "Access denied"}, 403)
                except ValueError as exc:
                    return self._json({"error": str(exc)}, 400)
                except RuntimeError as exc:
                    return self._json({"error": str(exc)}, 409)
                except OSError:
                    return self._json({"error": "Could not change the session"}, 500)
            if action in ("skills/install", "skills/create"):
                try:
                    if action == "skills/install":
                        name = skills.install(body.get("name"))
                    else:
                        name = skills.create(body.get("name"), body.get("description"), body.get("instructions"))
                    return self._json({"ok": True, "name": name})
                except FileExistsError:
                    return self._json({"error": "Skill already exists; not overwritten"}, 409)
                except ValueError as exc:
                    return self._json({"error": str(exc)}, 400)
                except OSError:
                    return self._json({"error": "Could not save skill"}, 500)
            if action == "run":
                return self._stream_run(body)
            if action == "accounts/login":
                return self._account_login(body)
            if action == "accounts/remove":
                slug = accounts.valid_slug(body.get("slug", ""))
                accounts.remove(slug)
                with LOGIN_LOCK:
                    LOGINS.pop(slug, None)
                return self._json({"ok": True, "accounts": accounts.pool()})
            if action == "resume":
                return self._stream_run(body, resume=True)
            if action == "stop":
                job = job_get(body.get("job_id", ""))
                if job:
                    job["cancelled"] = True
                    if job.get("proc"):
                        try:
                            os.killpg(os.getpgid(job["proc"].pid), signal.SIGTERM)
                        except Exception:
                            job["proc"].terminate()
                    job["state"] = "stopped"
                    return self._json({"ok": True})
                return self._json({"ok": False})
        self._json({"error": "not found"}, 404)

    def _account_login(self, body):
        label = (body.get("label") or "").strip()
        # the slug becomes a folder name - it must be one safe path segment
        slug = accounts.valid_slug(body.get("slug")) or accounts.slugify(label or "account")

        if (accounts.account_home(slug) / "auth.json").exists():
            info = accounts.usage(slug)
            return self._json({"ok": True, "slug": slug, "already": True,
                               "status": "authenticated",
                               "email": info.get("email"),
                               "plan": info.get("plan")})

        with LOGIN_LOCK:
            live = LOGINS.get(slug)
        if live and live.get("proc") and live["proc"].poll() is None:
            code = accounts.current_code(slug) or live.get("code")
            return self._json({"ok": True, "slug": slug, "code": code,
                               "url": DEVICE_URL, "status": live.get("status", "waiting")})

        proc = accounts.start_device_login(slug, label)
        code = accounts.read_code(slug, proc)
        entry = {"slug": slug, "proc": proc, "code": code, "status": "waiting"}
        with LOGIN_LOCK:
            LOGINS[slug] = entry
        if not code:
            state = accounts.login_state(slug)
            return self._json({"ok": False, "slug": slug,
                               "error": state.get("detail") or "the login did not start",
                               "log": state.get("log", "")[-600:]}, 502)

        def watch():
            """Wait for the sign-in, renew the code when it expires."""
            while True:
                for _ in range(10):
                    if (accounts.account_home(slug) / "auth.json").exists():
                        entry["status"] = "authenticated"
                        try:
                            entry["proc"].terminate()
                        except Exception:
                            pass
                        return
                    live_proc = entry.get("proc")
                    if live_proc is not None and live_proc.poll() is not None:
                        entry["status"] = "failed"
                        return
                    time.sleep(2)
                # the one-time code expires after 15 minutes -> ask for a new one
                if accounts.current_code(slug) is None:
                    try:
                        entry["proc"].terminate()
                    except Exception:
                        pass
                    new_proc = accounts.start_device_login(slug, label)
                    new_code = accounts.read_code(slug, new_proc)
                    entry["proc"] = new_proc
                    entry["code"] = new_code
                    entry["status"] = "waiting"

        threading.Thread(target=watch, daemon=True).start()
        return self._json({"ok": True, "slug": slug, "code": code,
                           "url": DEVICE_URL, "status": "waiting"})

    def _account_login_state(self, query):
        """Live state of one pending login - the page polls this."""
        slug = accounts.valid_slug(query.get("slug", [""])[0])
        if not slug:
            return self._json({"ok": False, "error": "bad slug"}, 400)
        state = accounts.login_state(slug)
        code = accounts.current_code(slug)
        out = {"ok": True, "slug": slug, "code": code,
               "state": state.get("state"), "detail": state.get("detail")}
        if state.get("log"):
            out["log"] = state["log"][-600:]
        if state.get("state") == "ready":
            info = accounts.usage(slug)
            out.update({"email": info.get("email"), "plan": info.get("plan"),
                        "windows": info.get("windows")})
        return self._json(out)

    def _rewind(self, body):
        """Rewind to (and keep) user turn N: everything after it is deleted."""
        sid = str(body.get("session") or body.get("id") or "")
        acct = str(body.get("account") or "")
        try:
            n = int(body.get("turn") or 0)
        except Exception:
            n = 0
        if not sid or n < 1:
            return self._json({"error": "bad session/turn"}, 400)
        d = sessions_mod.get(CODEXH, sid) if acct in ("", "llm") else None
        if d:
            cut, seen = None, 0
            turns = d.get("turns") or []
            for i, t in enumerate(turns):
                if t.get("role") == "user":
                    seen += 1
                    if seen == n:
                        cut = i + 1
                        if i + 1 < len(turns) and turns[i + 1].get("role") == "assistant":
                            cut = i + 2
                        break
            if cut is None:
                return self._json({"error": "turn not found"}, 400)
            d2, sha = sessions_mod.truncate_after(CODEXH, sid, cut)
            rcwd = (d2 or {}).get("cwd") or str(DEFAULT_CWD)
            ok, detail = sessions_mod.rewind(rcwd, sha)
            return self._json({"ok": True, "rewound_workspace": ok, "detail": detail,
                               "account": "llm",
                               "session": {"id": sid, "cwd": rcwd,
                                           "messages": [{"role": t["role"], "text": t["text"]}
                                                        for t in (d2 or {}).get("turns", [])]}})
        if acct == "llm":
            return self._json({"error": "session not found"}, 404)
        slug = acct or "main"
        with JOB_LOCK:
            busy = any(j.get("state") == "running" and j.get("thread_id") == sid
                       for j in JOBS.values())
        if busy:
            return self._json({"error": "Stop the active session before rewinding it"}, 400)
        try:
            removed = truncate_session(slug, sid, n)
        except (ValueError, FileNotFoundError, PermissionError) as e:
            return self._json({"error": str(e)}, 400)
        sha, ckcwd = ck_lookup("%s:%s" % (slug, sid), n)
        ok, detail = sessions_mod.rewind(ckcwd or str(DEFAULT_CWD), sha)
        try:
            msgs = read_session(slug, sid).get("messages") or []
        except Exception:
            msgs = []
        return self._json({"ok": True, "removed_records": removed,
                           "rewound_workspace": ok, "detail": detail,
                           "account": slug,
                           "session": {"id": sid, "cwd": ckcwd or str(DEFAULT_CWD),
                                       "messages": msgs}})

    def _stream_run(self, body, resume=False):
        prompt = (body.get("prompt") or "").strip()
        if not prompt:
            return self._json({"error": "prompt required"}, 400)
        try:
            cwd = safe_workspace(body.get("cwd") or DEFAULT_CWD)
        except (PermissionError, ValueError):
            return self._json({"error": "outside workspace"}, 403)
        model = body.get("model") or "gpt-6-luna"
        sandbox = body.get("sandbox") or "workspace-write"
        if sandbox not in ("workspace-write", "read-only"):
            return self._json({"error": "unsupported sandbox"}, 400)
        session_id = body.get("session_id") or ""

        try:
            os.makedirs(cwd, exist_ok=True)
        except OSError:
            pass
        try:
            sp = open(os.path.join(CODEXH, "system-prompt.txt")).read()
        except Exception:
            sp = ""
        if sp.strip():
            sessions_mod.apply_system_prompt(cwd, sp, "codex")

        active = accounts.pick(requested_model=model)
        if resume:
            slug = body.get("account") or ""
            if slug == "llm" and str(body.get("provider") or ""):
                pass                      # provider chat: no codex account needed
            elif slug == "main":
                active = {"slug":"main", "home":str(CODEX_HOME)}
            elif accounts.valid_slug(slug) and slug in accounts.load_index():
                active = {"slug":slug, "home":str(accounts.account_home(slug))}
            else:
                return self._json({"error":"Session account unavailable"}, 400)
        prov_id = str(body.get("provider") or "")
        if prov_id:
            p = provs_mod.get_by_id(str(CODEX_HOME), prov_id)
            if not p:
                return self._json({"error": "unknown provider"}, 400)
            psid = str(body.get("session_id") or "")
            psess = sessions_mod.get(str(CODEX_HOME), psid) if psid else None
            if psess is None:
                psess = sessions_mod.new_session(str(CODEX_HOME), cwd=cwd)
            psess = sessions_mod.append_turn(str(CODEX_HOME), psess["id"], "user", prompt)
            msgs = [{"role": "user" if t["role"] == "user" else "assistant",
                     "content": t["text"] or ""}
                    for t in (psess.get("turns") or [])[-40:]]
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()
            collected = []

            def emit(t):
                collected.append(t)
                try:
                    self.wfile.write(sse("event", {"type": "item.completed",
                                    "item": {"type": "agent_message", "text": t}}))
                    self.wfile.flush()
                except Exception:
                    pass
            def on_key(masked, reason, strategy):
                try:
                    self.wfile.write(sse("keyrotate", {"key": masked,
                                         "reason": reason, "strategy": strategy}))
                    self.wfile.flush()
                except Exception:
                    pass

            def on_wait(secs):
                try:
                    self.wfile.write(sse("keywait", {"secs": secs}))
                    self.wfile.flush()
                except Exception:
                    pass
            ok, err = provs_mod.stream_chat(CODEXH, p, msgs, emit, on_key,
                                            on_wait, model=model or None)
            if not ok:
                try:
                    self.wfile.write(sse("error", {"message": err or "provider failed"}))
                    self.wfile.flush()
                except Exception:
                    pass
            sha = sessions_mod.checkpoint(cwd, psess["id"])
            sessions_mod.append_turn(str(CODEX_HOME), psess["id"], "assistant",
                                     "".join(collected), checkpoint=sha,
                                     account="llm:" + p["label"],
                                     model=model)
            try:
                self.wfile.write(sse("done", {"code": 0 if ok else 1,
                                              "session": psess["id"]}))
                self.wfile.flush()
            except Exception:
                pass
            return
        if not active:
            # No account passed the quota check. That is not a reason to stop
            # the work: signed-in accounts that are merely parked on their reset
            # time are waited for, and an unreachable quota API is tried anyway.
            now = time.time()
            cand = []
            for _s, _meta in sorted(accounts.load_index().items(),
                                    key=lambda kv: (kv[1].get("added") or 0, kv[0])):
                if not accounts.valid_slug(_s):
                    continue
                if (accounts.account_home(_s) / "auth.json").exists():
                    cand.append({"slug": _s, "home": str(accounts.account_home(_s))})
            if (CODEX_HOME / "auth.json").exists():
                cand.insert(0, {"slug": "main", "home": str(CODEX_HOME)})
            if not cand:
                return self._json({"error": "No usable account. Sign in using Accounts."}, 400)
            exhausted = accounts.load_exhausted()
            parked_all = all(float(exhausted.get(c["slug"]) or 0) > now for c in cand)
            # active stays None when every account is parked: the job starts and
            # waits for the account that comes back soonest instead of failing.
            active = None if parked_all else cand[0]
        used_slugs = []

        def build(model_name, home=None, fresh=False, text=None):
            ask = text or prompt
            c = [CODEX_BIN, "exec", "--json", "--skip-git-repo-check", "--color", "never",
                 "--cd", cwd, "-m", model_name, "-s", sandbox]
            # In workspace-write mode grant only the skill folders, not the
            # account home containing credentials. Codex's built-in installer
            # writes to CODEX_HOME/skills; shared user skills live in HOME.
            if sandbox == "workspace-write":
                skill_dirs = [skills.skills_dir(), pathlib.Path(home or CODEX_HOME) / "skills"]
                for directory in skill_dirs:
                    directory.mkdir(parents=True, exist_ok=True)
                    c += ["--add-dir", str(directory)]
            if resume and session_id and not fresh:
                # same account, same thread: real continuation
                c += ["resume", session_id, ask]
            else:
                # new thread (first run, or a new account after a quota switch)
                c += ["--", ask]
            return c

        def build_env(home=None):
            env = dict(os.environ)
            if home:
                env["CODEX_HOME"] = home
            return env

        cmd = build(model)
        job = job_new(cmd, cwd, model, prompt)
        job["account"] = active.get("slug") if active else None
        if resume and session_id: job["thread_id"] = session_id
        if not prov_id:
            pre_sha = sessions_mod.checkpoint(cwd, "pre-turn")
            job["pre_sha"] = pre_sha
            if resume and session_id:
                run_slug = (active or {}).get("slug") or "main"
                try:
                    nturn = len([m for m in (read_session(run_slug, session_id).get("messages") or [])
                                 if m.get("role") == "user"]) + 1
                except Exception:
                    nturn = 1
                ck_record("%s:%s" % (run_slug, session_id), cwd, nturn, pre_sha)
            else:
                job["pending_ck"] = {"cwd": cwd, "turn": 1, "sha": pre_sha}
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()

        LIMIT_MARKERS = ("usage limit", "rate limit", "429", "usage_limited",
                         "limit_reached", "quota", "exhausted", "luna reserve",
                         "credits are depleted", "included usage",
                         "luna-reserve-recovery", "continue with luna")

        def run(model_name, home=None, fresh=False, text=None):
            """Run one attempt, streaming events.

            Returns (code, stderr_text, stdout_text) - both texts are scanned for
            usage-limit markers, because codex reports limits either way.
            """
            command = build(model_name, home, fresh, text)
            proc = subprocess.Popen(
                command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                stdin=subprocess.DEVNULL, text=True, bufsize=1,
                start_new_session=True, env=build_env(home),
            )
            job["proc"] = proc
            captured = []
            spoken = []
            write_lock = threading.Lock()

            def pump(stream, event):
                for line in stream:
                    line = line.rstrip("\n")
                    if not line.strip():
                        continue
                    if event == "stderr":
                        captured.append(line)
                    else:
                        spoken.append(line)
                        if len(spoken) > 1200:
                            del spoken[:600]
                    try:
                        payload = json.loads(line)
                    except Exception:
                        payload = {"type": "raw", "text": line}
                    if event == "event" and isinstance(payload, dict) and payload.get("type") == "thread.started":
                        tid = payload.get("thread_id")
                        with JOB_LOCK: job["thread_id"] = tid
                        pend = job.get("pending_ck")
                        if tid and pend and pend.get("sha"):
                            ck_record("%s:%s" % (job.get("account") or "main", tid),
                                      pend["cwd"], pend["turn"], pend["sha"])
                            job["pending_ck"] = None
                    try:
                        with write_lock:
                            self.wfile.write(sse(event, payload))
                            self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError):
                        return

            err_thread = threading.Thread(target=pump, args=(proc.stderr, "stderr"), daemon=True)
            err_thread.start()
            pump(proc.stdout, "event")
            proc.wait(timeout=30)
            err_thread.join(timeout=2)
            return proc.returncode, "\n".join(captured), "\n".join(spoken[-600:])

        try:
            self.wfile.write(sse("job", {"job_id": job["id"], "cmd": cmd}))
            self.wfile.flush()

            STRONG_MARKERS = ("usage limit", "rate limit", "429", "usage_limited",
                              "limit_reached", "quota exceeded", "quota limit",
                              "out of quota", "out of usage", "credits are depleted",
                              "insufficient_quota", "exceeded your", "too many requests",
                              "upgrade your plan", "daily limit", "weekly limit",
                              "exhausted", "is limited", "reached your limit",
                              "luna reserve", "continue with luna", "included usage")

            def limited(text):
                low = text.lower()
                return any(m in low for m in LIMIT_MARKERS)

            def is_notice(text):
                """True when a message IS a usage-limit notice.

                A normal answer that merely mentions a quota must never knock the
                account out of the pool, so the notice has to be short,
                single-line and built around a strong marker.
                """
                t = (text or "").strip()
                if not t or len(t) > 200 or "\n" in t:
                    return False
                return any(m in t.lower() for m in STRONG_MARKERS)

            def spoken_is_limit(text):
                """Limits reported inside codex's own JSON event stream.

                `text` is the raw stdout (one JSON event per line), so it is
                parsed: an `error` event is trusted as-is, while an assistant
                message only counts when the message itself is the notice.
                """
                said = []
                for line in (text or "").splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        payload = json.loads(line)
                    except Exception:
                        continue
                    if not isinstance(payload, dict):
                        continue
                    if payload.get("type") == "error" and \
                            limited(str(payload.get("message") or "")):
                        return True
                    item = payload.get("item") or {}
                    if isinstance(item, dict) and item.get("text"):
                        said.append(str(item["text"]))
                    msg = payload.get("message") or {}
                    if isinstance(msg, dict):
                        for part in (msg.get("content") or []):
                            if isinstance(part, dict) and part.get("text"):
                                said.append(str(part["text"]))
                return any(is_notice(t) for t in said)

            current_home = active["home"] if active else None
            current_slug = active["slug"] if active else "main"
            if active:
                used_slugs.append(current_slug)
                accounts.touch(current_slug) if current_slug != "main" else None
                self.wfile.write(sse("account", {
                    "slug": current_slug, "email": active.get("email"),
                    "plan": active.get("plan"), "home": current_home,
                }))
                self.wfile.flush()

            def park(slug, text):
                """Park an account until its real reset time, when we know it."""
                until = None
                try:
                    u = accounts.usage(slug) if slug else None      # works for "main" too
                    w = ((u or {}).get("windows") or {}).get("primary_window") or {}
                    r = float(w.get("resets_at") or 0)
                    if r > time.time():
                        until = min(r, time.time() + 6 * 3600)
                except Exception:
                    until = None
                if until is None:
                    try:
                        eta = limit_times.reset_eta(text or "")
                    except Exception:
                        eta = None
                    if eta and eta > time.time():
                        until = min(eta, time.time() + 6 * 3600)
                accounts.mark_exhausted(slug, until=until)
                return until

            def carry_text(slug, sid):
                """Replay the transcript so the SAME task continues on a new account."""
                try:
                    msgs = read_session(slug, sid).get("messages") or []
                except Exception:
                    msgs = []
                tail = [m for m in msgs if (m.get("text") or "").strip()][-8:]
                # the current prompt is not in the rollout yet, but guard anyway
                while tail and tail[-1].get("role") == "user" and \
                        (tail[-1].get("text") or "").strip() == prompt:
                    tail = tail[:-1]
                if not tail:
                    return prompt
                lines = ["%s: %s" % ("User" if m.get("role") == "user" else "Assistant",
                                     (m.get("text") or "")[:1200]) for m in tail]
                return ("(The previous account ran out of usage mid-conversation, so this "
                        "chat continues on a new account and a new thread. Earlier "
                        "messages:\n" + "\n".join(lines) +
                        ")\n\nContinue with this next step:\n" + prompt)

            model_used = model
            if active:
                code, err_text, out_text = run(model, current_home)
                hit_limit = limited(err_text) or spoken_is_limit(out_text)
                if hit_limit:
                    # this account is done for now - the pool moves on to the next one
                    park(current_slug, err_text + "\n" + out_text)
            else:
                code, err_text, out_text = 1, "", ""
                hit_limit = True        # nothing to run yet: wait for a reset

            if hit_limit:
                fresh = False
                text = None
                # 1. reserve model on the same account (separate allocation)
                if active and model != "gpt-reserve":
                    self.wfile.write(sse("fallback", {
                        "from": model, "to": "gpt-reserve",
                        "reason": "usage limit reached - continuing on the reserve model",
                    }))
                    self.wfile.flush()
                    code, err_text, out_text = run("gpt-reserve", current_home, fresh, text)
                    model_used = "gpt-reserve"
                    hit_limit = limited(err_text) or spoken_is_limit(out_text)
                    if hit_limit:
                        park(current_slug, err_text + "\n" + out_text)

                # 2. rotate to the next account in the pool - mid-conversation too
                rotations = 0
                while hit_limit and rotations < MAX_ROTATIONS:
                    if resume and session_id and text is None:
                        text = carry_text(current_slug, session_id)
                        fresh = True
                    nxt = accounts.pick(requested_model=model, exclude=tuple(used_slugs))
                    if not nxt or nxt["slug"] in used_slugs:
                        break
                    rotations += 1
                    used_slugs.append(nxt["slug"])
                    self.wfile.write(sse("rotate", {
                        "from": current_slug, "to": nxt["slug"],
                        "email": nxt.get("email"), "plan": nxt.get("plan"),
                        "fresh": 1 if fresh else 0,
                        "reason": "account quota exhausted - continuing on the next account",
                    }))
                    self.wfile.flush()
                    current_slug, current_home = nxt["slug"], nxt["home"]
                    with JOB_LOCK: job["account"], job["thread_id"] = current_slug, None
                    code, err_text, out_text = run(model, current_home, fresh, text)
                    hit_limit = limited(err_text) or spoken_is_limit(out_text)
                    if hit_limit:
                        park(current_slug, err_text + "\n" + out_text)

                # 3. every account is parked: keep the job alive and wait for the
                #    next real reset instead of stopping the work
                attempt = 0
                while hit_limit and attempt < QUEUE_MAX_RETRIES and not job.get("cancelled"):
                    attempt += 1
                    until = accounts.soonest_reset()
                    wait = QUEUE_RETRY_SECONDS
                    if accounts.pick(requested_model=model) is None and until:
                        wait = int(min(max(5, until - time.time()), QUEUE_RETRY_SECONDS))
                    eta = time.strftime("%H:%M", time.localtime(until)) if until else ""
                    self.wfile.write(sse("queued", {
                        "attempt": attempt, "retry_in": wait, "reset_at": eta,
                        "message": ("all accounts exhausted - waiting for the next reset"
                                    + (" at " + eta if eta else "")
                                    + ", retrying in %ds (attempt %d/%d)"
                                      % (wait, attempt, QUEUE_MAX_RETRIES)),
                        "model": model,
                    }))
                    self.wfile.flush()
                    deadline = time.time() + wait
                    while time.time() < deadline and not job.get("cancelled"):
                        time.sleep(1)
                    if job.get("cancelled"):
                        break
                    nxt = accounts.pick(requested_model=model)
                    if not nxt:
                        continue                  # still parked: wait another round
                    if resume and session_id and text is None and nxt["slug"] != current_slug:
                        text = carry_text(current_slug, session_id)
                        fresh = True
                    if nxt["slug"] not in used_slugs:
                        used_slugs.append(nxt["slug"])
                    self.wfile.write(sse("rotate", {
                        "from": current_slug, "to": nxt["slug"],
                        "email": nxt.get("email"), "plan": nxt.get("plan"),
                        "fresh": 1 if fresh else 0,
                        "reason": "quota reset - continuing the same task",
                    }))
                    self.wfile.flush()
                    current_slug, current_home = nxt["slug"], nxt["home"]
                    with JOB_LOCK: job["account"], job["thread_id"] = current_slug, None
                    code, err_text, out_text = run(model, current_home, fresh, text)
                    hit_limit = limited(err_text) or spoken_is_limit(out_text)
                    if hit_limit:
                        park(current_slug, err_text + "\n" + out_text)

            job["state"] = "done"
            sid = job.get("thread_id") or session_id
            if sid:
                log_turn_model("%s:%s" % (current_slug, sid), model_used)
            self.wfile.write(sse("done", {"job_id": job["id"], "code": code,
                                          "limited": hit_limit,
                                          "model": model_used,
                                          "account": current_slug}))
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            job["state"] = "disconnected"
        except Exception as exc:
            try:
                self.wfile.write(sse("error", {"message": str(exc)}))
                self.wfile.flush()
            except Exception:
                pass
            job["state"] = "error"
        finally:
            job_drop(job["id"])


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main():
    try: skills.ensure_defaults()
    except OSError as exc: print(f"[codex-web] Cannot install default skills: {exc}", file=sys.stderr)
    print(f"[codex-web] http://127.0.0.1:{PORT}/{TOKEN}", flush=True)
    print(f"[codex-web] token: {TOKEN}", flush=True)
    print(f"[codex-web] cwd default: {DEFAULT_CWD}", flush=True)
    with Server(("127.0.0.1", PORT), Handler) as httpd:
        httpd.serve_forever()


if __name__ == "__main__":
    main()
