#!/usr/bin/env python3
"""
Web Terminal module — tmux-backed persistent sessions, embedded into app.py.

Complete hacker-style redesign: matrix rain, glitch effects, scan beams,
pulsing neon UI, real-time CPU/RAM/Disk stats panel, session switcher.

Each terminal session is a detached tmux session. Processes live 100%
independently of the browser. Only explicit STOP terminates a session.

Stdlib only. Served under /terminal on port 8080 (Fly HTTPS).
"""
import os, re, json, time, queue, subprocess, threading, socket, base64, shutil
import urllib.parse

ANSI_RE = re.compile(rb'\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07|\x1b[@-Z\\-_]')

def strip_ansi(b):
    return ANSI_RE.sub(b'', b)

_START = time.time()

SESSIONS_DIR = os.environ.get("WEBTERM_SESSIONS_DIR", "/data/terminal-sessions")
os.makedirs(SESSIONS_DIR, exist_ok=True)

TMUX = shutil.which("tmux") or "/usr/bin/tmux"
PROMPT_RE = re.compile(r'[#$]\s*$')
MAX_EVENTS = 10 * 1024 * 1024


# ── system stats ──────────────────────────────────────────────────────────
_STATS_CACHE = {}

def get_system_stats():
    """Return CPU%, RAM usage, Disk usage."""
    stats = {}
    try:
        # CPU usage (sample /proc/stat)
        with open("/proc/stat") as f:
            line = f.readline()
        parts = line.split()[1:]
        cpu_total = sum(int(x) for x in parts)
        cpu_idle = int(parts[3])
        _STATS_CACHE["cpu_total"] = cpu_total
        _STATS_CACHE["cpu_idle"] = cpu_idle
        if "cpu_total" in _STATS_CACHE.get("_prev", {}):
            dt = cpu_total - _STATS_CACHE["_prev"]["cpu_total"]
            di = cpu_idle - _STATS_CACHE["_prev"]["cpu_idle"]
            cpu_pct = round((1 - di / dt) * 100, 1) if dt > 0 else 0
        else:
            cpu_pct = 0.0
        _STATS_CACHE["_prev"] = {"cpu_total": cpu_total, "cpu_idle": cpu_idle}
        stats["cpu"] = cpu_pct
        # CPU cores
        stats["cpu_cores"] = os.cpu_count() or 1
    except Exception:
        stats["cpu"] = 0.0
        stats["cpu_cores"] = 1

    try:
        # RAM usage
        with open("/proc/meminfo") as f:
            meminfo = {}
            for line in f:
                parts = line.split()
                if len(parts) >= 2:
                    meminfo[parts[0].rstrip(":")] = int(parts[1])
        total = meminfo.get("MemTotal", 0)
        available = meminfo.get("MemAvailable", meminfo.get("MemFree", 0))
        used = total - available
        stats["ram_total_gb"] = round(total / 1024 / 1024, 1)
        stats["ram_used_gb"] = round(used / 1024 / 1024, 1)
        stats["ram_pct"] = round(used / total * 100, 1) if total > 0 else 0
    except Exception:
        stats["ram_total_gb"] = 0
        stats["ram_used_gb"] = 0
        stats["ram_pct"] = 0

    try:
        # Disk usage (/data mount)
        du = subprocess.run(["df", "-B1", "/data"], capture_output=True, text=True, timeout=5)
        lines = du.stdout.strip().split("\n")
        if len(lines) >= 2:
            parts = lines[1].split()
            if len(parts) >= 4:
                total_b = int(parts[1])
                used_b = int(parts[2])
                avail_b = int(parts[3])
                stats["disk_total_gb"] = round(total_b / 1024 / 1024 / 1024, 1)
                stats["disk_used_gb"] = round(used_b / 1024 / 1024 / 1024, 1)
                stats["disk_avail_gb"] = round(avail_b / 1024 / 1024 / 1024, 1)
                stats["disk_pct"] = round(used_b / total_b * 100, 1) if total_b > 0 else 0
    except Exception:
        stats["disk_total_gb"] = 0
        stats["disk_used_gb"] = 0
        stats["disk_avail_gb"] = 0
        stats["disk_pct"] = 0

    stats["uptime"] = round(time.time() - _START)
    stats["hostname"] = socket.gethostname()
    return stats


# ── TerminalSession ───────────────────────────────────────────────────────
class TerminalSession:
    def __init__(self, session_id):
        self.id = session_id
        self.name = session_id
        self.dir = os.path.join(SESSIONS_DIR, session_id)
        os.makedirs(self.dir, exist_ok=True)
        self.raw_path = os.path.join(self.dir, "raw.log")
        self.events_path = os.path.join(self.dir, "events.jsonl")
        self.meta_path = os.path.join(self.dir, "meta.json")
        self.history_path = os.path.join(self.dir, "history.json")
        self.subscribers = []
        self._lock = threading.Lock()
        self._offset = 0
        self._stopped = False
        self._current_cmd = None
        self._load_meta()
        self._load_history()
        if os.path.exists(self.raw_path):
            self._offset = os.path.getsize(self.raw_path)
        self._poll_thread = threading.Thread(target=self._poll_loop, daemon=True)
        self._poll_thread.start()

    def _load_meta(self):
        try:
            with open(self.meta_path) as f:
                self._meta = json.load(f)
        except Exception:
            self._meta = {"id": self.id, "name": self.name, "status": "unknown",
                          "pid": 0, "cwd": "/app", "startedAt": int(time.time()),
                          "lastCommand": "", "createdAt": int(time.time())}

    def _save_meta(self):
        try:
            with open(self.meta_path, 'w') as f:
                json.dump(self._meta, f)
        except Exception:
            pass

    def _load_history(self):
        try:
            with open(self.history_path) as f:
                self._history = json.load(f)
        except Exception:
            self._history = []

    def _save_history(self):
        try:
            with open(self.history_path, 'w') as f:
                json.dump(self._history, f)
        except Exception:
            pass

    def _create_tmux(self):
        try:
            subprocess.run([TMUX, 'kill-session', '-t', self.name],
                           capture_output=True, timeout=3)
        except Exception:
            pass
        # Kill any stale pipe-pane "cat >> raw.log" process from a previous
        # session that survived kill-session. If left alive it keeps appending
        # to raw.log and, combined with the truncation below, causes output to
        # be re-emitted (duplicated) on the next command.
        try:
            subprocess.run(['pkill', '-f', 'cat >> ' + self.raw_path],
                           capture_output=True, timeout=3)
        except Exception:
            pass
        open(self.raw_path, 'w').close()
        open(self.events_path, 'w').close()
        self._offset = 0
        subprocess.run(
            [TMUX, 'new-session', '-d', '-s', self.name,
             '-x', '200', '-y', '50', 'bash -i'],
            capture_output=True, timeout=5)
        subprocess.run(
            [TMUX, 'pipe-pane', '-t', self.name, '-o',
             'cat >> %s' % self.raw_path],
            capture_output=True, timeout=3)
        try:
            r = subprocess.run(
                [TMUX, 'list-panes', '-t', self.name, '-F', '#{pane_pid}'],
                capture_output=True, text=True, timeout=3)
            self._meta['pid'] = int(r.stdout.strip())
        except Exception:
            self._meta['pid'] = 0
        self._meta['status'] = 'running'
        self._meta['startedAt'] = int(time.time())
        self._meta['cwd'] = '/app'
        self._save_meta()
        self._emit({"t": "meta", "name": self.name, "pid": self._meta['pid']})

    def _emit(self, event):
        line = json.dumps(event)
        with self._lock:
            subs = list(self.subscribers)
        try:
            with open(self.events_path, 'a') as f:
                f.write(line + "\n")
            if os.path.getsize(self.events_path) > MAX_EVENTS:
                self._trim_events()
        except Exception:
            pass
        for q in subs:
            try:
                q.put(line)
            except Exception:
                pass

    def _trim_events(self):
        try:
            with open(self.events_path, 'rb') as f:
                f.seek(-MAX_EVENTS, 2)
                data = f.read()
            with open(self.events_path, 'wb') as f:
                f.write(data)
        except Exception:
            pass

    def _poll_loop(self):
        while not self._stopped:
            try:
                if os.path.exists(self.raw_path):
                    size = os.path.getsize(self.raw_path)
                    if size < self._offset:
                        self._offset = 0
                        size = 0
                    if size > self._offset:
                        with open(self.raw_path, 'rb') as f:
                            f.seek(self._offset)
                            data = f.read(size - self._offset)
                            self._offset = size
                        if data:
                            self._process_output(data)
            except Exception:
                pass
            time.sleep(0.2)

    def _process_output(self, data):
        data = strip_ansi(data)
        if not data:
            return
        text = data.decode('utf-8', 'replace')
        self._emit({"t": "out", "d": text})
        if self._current_cmd and PROMPT_RE.search(text):
            self._emit({"t": "done"})
            self._current_cmd = None

    def send_cmd(self, cmd):
        cmd = (cmd or "").rstrip("\n")
        if not cmd:
            return False
        if not self._history or self._history[-1] != cmd:
            self._history.append(cmd)
            self._save_history()
        self._emit({"t": "cmd", "cmd": cmd})
        self._current_cmd = cmd
        self._meta['lastCommand'] = cmd
        self._save_meta()
        try:
            # Auto-restart the tmux session if it is gone (stopped / killed / VM
            # reboot) so commands are never silently sent into a dead session.
            if not self.is_running():
                self._create_tmux()
            r1 = subprocess.run([TMUX, 'send-keys', '-t', self.name, '-l', cmd],
                                capture_output=True, timeout=3)
            if r1.returncode != 0:
                return False
            r2 = subprocess.run([TMUX, 'send-keys', '-t', self.name, 'Enter'],
                                capture_output=True, timeout=3)
            if r2.returncode != 0:
                return False
            return True
        except Exception:
            return False

    def interrupt(self):
        try:
            subprocess.run([TMUX, 'send-keys', '-t', self.name, 'C-c'],
                           capture_output=True, timeout=3)
            return True
        except Exception:
            return False

    def stop(self):
        try:
            subprocess.run([TMUX, 'kill-session', '-t', self.name],
                           capture_output=True, timeout=5)
            self._meta['status'] = 'stopped'
            self._save_meta()
            self._emit({"t": "status", "status": "stopped"})
            self._emit({"t": "done"})
            self._current_cmd = None
            return True
        except Exception:
            return False

    def clear(self):
        try:
            open(self.events_path, 'w').close()
            self._emit({"t": "clear"})
            return True
        except Exception:
            return False

    def is_running(self):
        try:
            r = subprocess.run([TMUX, 'has-session', '-t', self.name],
                               capture_output=True, timeout=3)
            return r.returncode == 0
        except Exception:
            return False

    def get_output_lines(self):
        try:
            with open(self.events_path, 'r') as f:
                return f.readlines()
        except Exception:
            return []

    def get_history(self):
        return list(self._history)

    def get_info(self):
        info = dict(self._meta)
        info["running"] = self.is_running()
        return info

    def add_subscriber(self):
        q = queue.Queue()
        with self._lock:
            self.subscribers.append(q)
        return q

    def remove_subscriber(self, q):
        with self._lock:
            try:
                self.subscribers.remove(q)
            except ValueError:
                pass

    def delete(self):
        self.stop()
        self._stopped = True
        try:
            for f in [self.raw_path, self.events_path, self.meta_path, self.history_path]:
                if os.path.exists(f):
                    os.remove(f)
            os.rmdir(self.dir)
        except Exception:
            pass


# ── SessionManager ───────────────────────────────────────────────────────
class SessionManager:
    def __init__(self):
        self.sessions = {}
        self._next_id = 1
        self._load_existing()

    def _load_existing(self):
        try:
            r = subprocess.run([TMUX, 'list-sessions', '-F', '#{session_name}'],
                               capture_output=True, text=True, timeout=5)
            for line in r.stdout.strip().split('\n'):
                name = line.strip()
                if name and name.startswith('wt-'):
                    self._ensure_session(name)
                    try:
                        num = int(name.split('-')[-1])
                        self._next_id = max(self._next_id, num + 1)
                    except Exception:
                        pass
        except Exception:
            pass

    def _ensure_session(self, sid):
        if sid not in self.sessions:
            s = TerminalSession(sid)
            if s.is_running():
                self.sessions[sid] = s
        return self.sessions.get(sid)

    def create(self):
        sid = 'wt-%d' % self._next_id
        self._next_id += 1
        while sid in self.sessions:
            sid = 'wt-%d' % self._next_id
            self._next_id += 1
        s = TerminalSession(sid)
        s._create_tmux()
        self.sessions[sid] = s
        return s

    def get(self, sid):
        return self._ensure_session(sid)

    def list(self):
        out = []
        for sid, s in sorted(self.sessions.items()):
            info = s.get_info()
            out.append({
                "id": sid, "name": sid,
                "status": info.get("status", "unknown"),
                "running": info.get("running", False),
                "pid": info.get("pid", 0),
                "startedAt": info.get("startedAt", 0),
                "lastCommand": info.get("lastCommand", ""),
            })
        return out

    def delete(self, sid):
        s = self.sessions.get(sid)
        if s:
            s.delete()
            del self.sessions[sid]
            return True
        return False


_manager = SessionManager()


def start_reader():
    pass


# ── file storage ──────────────────────────────────────────────────────────
FILE_DIR = os.environ.get("WEBTERM_FILES_DIR", "/data/webterm-files")
os.makedirs(FILE_DIR, exist_ok=True)


def _sanitize(name):
    name = os.path.basename(name or "")
    name = re.sub(r'[^A-Za-z0-9._-]', '_', name)
    if not name:
        name = "file.py"
    if not name.endswith(".py"):
        name += ".py"
    return name


def _file_path(name):
    return os.path.join(FILE_DIR, _sanitize(name))


def list_files():
    try:
        out = []
        for f in sorted(os.listdir(FILE_DIR)):
            if not f.endswith(".py"):
                continue
            try:
                st = os.stat(os.path.join(FILE_DIR, f))
                out.append({"name": f, "size": st.st_size, "mtime": int(st.st_mtime)})
            except OSError:
                continue
        return out
    except Exception:
        return []


def read_file(name):
    try:
        with open(_file_path(name), "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except Exception:
        return None


def save_file(name, content):
    try:
        with open(_file_path(name), "w", encoding="utf-8") as fh:
            fh.write(content)
        return True
    except Exception:
        return False


def delete_file(name):
    try:
        os.remove(_file_path(name))
        return True
    except Exception:
        return False


def upload_file(name, content_b64):
    try:
        data = base64.b64decode(content_b64)
        with open(_file_path(name), "wb") as fh:
            fh.write(data)
        return True
    except Exception:
        return False


def run_code(code, name=None):
    if not name:
        name = "pasted_%d.py" % int(time.time())
    name = _sanitize(name)
    path = _file_path(name)
    try:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(code)
        return True, name
    except Exception:
        return False, name


# ── path parsing ──────────────────────────────────────────────────────────
def _parse_session_path(path):
    parts = path.strip('/').split('/')
    if len(parts) >= 4 and parts[0] == 'terminal' and parts[1] == 'api' and parts[2] == 'sessions':
        sid = parts[3]
        action = parts[4] if len(parts) > 4 else None
        return sid, action
    return None, None


# ── HTML (complete hacker redesign) ───────────────────────────────────────
HTML = r"""<!DOCTYPE html>
<html lang="ku">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1, user-scalable=no">
<title>TERMINAL // ROOT_ACCESS</title>
<style>
  :root{
    --g:#00ff41; --g2:#00b324; --gd:#003d12;
    --bg:#030803; --bg2:#061206; --panel:#0a180a;
    --line:rgba(0,255,65,.18); --line2:rgba(0,255,65,.12);
    --err:#ff3b3b; --warn:#ffb800; --acc:#00ff41;
    --mono:ui-monospace,Menlo,Consolas,"JetBrains Mono",monospace;
  }
  *{box-sizing:border-box;-webkit-tap-highlight-color:transparent;}
  html,body{margin:0;height:100%;background:var(--bg);color:var(--g);font-family:var(--mono);}
  body{display:flex;flex-direction:column;overflow:hidden;position:relative;}

  /* ── background effects ─────────────────────────────────────────── */
  #matrix{position:fixed;inset:0;z-index:0;pointer-events:none;opacity:.12;}
  #grid-bg{position:fixed;inset:0;z-index:0;pointer-events:none;opacity:.15;
    background-image:
      linear-gradient(rgba(0,255,65,.06) 1px,transparent 1px),
      linear-gradient(90deg,rgba(0,255,65,.06) 1px,transparent 1px);
    background-size:32px 32px;
    mask-image:radial-gradient(70% 60% at 50% 0%,#000 0%,transparent 80%);
    -webkit-mask-image:radial-gradient(70% 60% at 50% 0%,#000 0%,transparent 80%);}
  #scanlines{position:fixed;inset:0;z-index:60;pointer-events:none;opacity:.4;
    background:repeating-linear-gradient(to bottom,rgba(0,0,0,0) 0 2px,rgba(0,0,0,.18) 2px 3px);
    mix-blend-mode:multiply;}
  #scanbeam{position:fixed;left:0;right:0;height:140px;z-index:1;pointer-events:none;
    background:linear-gradient(180deg,transparent,rgba(0,255,65,.06),transparent);
    animation:beam 7s linear infinite;}
  @keyframes beam{0%{top:-160px}100%{top:110%}}
  #vignette{position:fixed;inset:0;z-index:55;pointer-events:none;
    box-shadow:inset 0 0 120px 30px rgba(0,0,0,.6);}

  /* ── header ───────────────────────────────────────────────────── */
  header{position:relative;z-index:10;padding:8px 14px;
    border-bottom:1px solid var(--line);display:flex;align-items:center;gap:8px;
    font-size:12px;letter-spacing:1px;flex:0 0 auto;flex-wrap:wrap;
    background:linear-gradient(180deg,rgba(0,255,65,.06),transparent);}
  .tabs{display:flex;gap:6px;flex:0 0 auto;}
  .tab{background:transparent;color:var(--g2);border:1px solid var(--line2);
    border-radius:8px;padding:8px 18px;font:inherit;font-size:12.5px;font-weight:700;
    letter-spacing:1.5px;cursor:pointer;transition:.2s;position:relative;overflow:hidden;
    display:inline-flex;align-items:center;gap:7px;}
  .tab:hover{border-color:var(--g);color:var(--g);}
  .tab.act{color:#03110a;border-color:transparent;
    background:linear-gradient(135deg,#00ff41,#00b324);
    text-shadow:0 1px 0 rgba(255,255,255,.25);
    box-shadow:0 0 0 1px rgba(0,255,65,.5),0 6px 18px rgba(0,255,65,.4),inset 0 1px 0 rgba(255,255,255,.3);
    animation:tabglow 2.5s ease-in-out infinite;}
  @keyframes tabglow{0%,100%{box-shadow:0 0 0 1px rgba(0,255,65,.5),0 6px 18px rgba(0,255,65,.4),inset 0 1px 0 rgba(255,255,255,.3)}
    50%{box-shadow:0 0 0 1px rgba(0,255,65,.8),0 8px 26px rgba(0,255,65,.6),inset 0 1px 0 rgba(255,255,255,.35)}}
  .tab svg{width:15px;height:15px;flex:0 0 auto;}
  .tab.act svg{stroke:#03110a}
  .dot{width:9px;height:9px;border-radius:50%;background:var(--g);
    box-shadow:0 0 10px var(--g);flex:0 0 auto;animation:pulse 2s ease-in-out infinite;}
  .dot.off{background:#555;box-shadow:none;animation:none;}
  @keyframes pulse{0%,100%{box-shadow:0 0 8px rgba(0,255,65,.6)}50%{box-shadow:0 0 16px rgba(0,255,65,1)}}
  .title{font-weight:700;text-shadow:0 0 10px rgba(0,255,65,.8),0 0 20px rgba(0,255,65,.4);
    flex:0 0 auto;letter-spacing:2px;}
  .title::before{content:"[ ";color:var(--g2);opacity:.6;}
  .title::after{content:" ]";color:var(--g2);opacity:.6;}
  .sub{color:var(--g2);opacity:.7;font-size:10.5px;flex:0 0 auto;}
  .spacer{flex:1}
  button.ui{background:transparent;color:var(--g);border:1px solid rgba(0,255,65,.35);
    border-radius:4px;padding:5px 9px;font:inherit;font-size:11px;cursor:pointer;
    transition:.15s;position:relative;}
  button.ui:active{background:rgba(0,255,65,.15);}
  button.ui:disabled{opacity:.4;cursor:default;}
  button.ui.sm{padding:3px 7px;font-size:10.5px;}
  button.ui.stop{color:var(--err);border-color:rgba(255,59,59,.5);
    text-shadow:0 0 8px rgba(255,59,59,.5);}
  button.ui.stop:hover{background:rgba(255,59,59,.1);box-shadow:0 0 12px rgba(255,59,59,.2);}
  button.ui.pri{background:rgba(0,255,65,.18);border-color:var(--g);font-weight:700;
    box-shadow:0 0 10px rgba(0,255,65,.2);}
  button.ui.pri:hover{background:rgba(0,255,65,.28);box-shadow:0 0 16px rgba(0,255,65,.35);}

  /* ── stats panel (stacked: label line, value line, bar) ── */
  .stats-panel{position:relative;z-index:10;flex:0 0 auto;
    border-bottom:1px solid var(--line);background:linear-gradient(180deg,rgba(0,255,65,.07),rgba(0,255,65,.02));
    padding:7px 10px;display:flex;gap:8px;align-items:stretch;overflow-x:auto;
    -webkit-overflow-scrolling:touch;}
  .stat-item{display:flex;flex-direction:column;gap:3px;flex:1 1 0;min-width:84px;max-width:180px;
    padding:6px 9px;border-radius:8px;background:rgba(0,0,0,.36);border:1px solid var(--line2);}
  .stat-head{display:flex;align-items:center;gap:5px;}
  .stat-item svg{width:13px;height:13px;flex:0 0 auto;}
  .stat-item .label{color:var(--g2);font-size:9.5px;font-weight:700;letter-spacing:1px;opacity:.85;
    text-transform:uppercase;white-space:nowrap;}
  .stat-item .val{color:var(--g);font-weight:800;font-size:11px;text-shadow:0 0 6px rgba(0,255,65,.55);
    font-variant-numeric:tabular-nums;white-space:nowrap;letter-spacing:.2px;
    padding-left:18px;}
  .bar-wrap{width:100%;height:5px;background:rgba(0,255,65,.1);border-radius:3px;
    overflow:hidden;flex:0 0 auto;}
  .bar-fill{height:100%;background:linear-gradient(90deg,var(--g2),var(--g));
    border-radius:3px;transition:width .4s ease;box-shadow:0 0 6px rgba(0,255,65,.55);}
  .bar-fill.warn{background:linear-gradient(90deg,var(--warn),#ff8800);
    box-shadow:0 0 6px rgba(255,184,0,.55);}
  .bar-fill.crit{background:linear-gradient(90deg,var(--err),#ff6666);
    box-shadow:0 0 6px rgba(255,59,59,.55);}

  /* ── session switcher bar ────────────────────────────────────── */
  .sessbar{position:relative;z-index:10;display:flex;gap:5px;align-items:center;
    padding:4px 14px;border-bottom:1px solid var(--line2);
    background:rgba(0,255,65,.04);flex:0 0 auto;overflow-x:auto;
    -webkit-overflow-scrolling:touch;min-height:30px;}
  .sess-chip{display:inline-flex;align-items:center;gap:5px;padding:4px 8px 4px 11px;
    border-radius:999px;border:1px solid var(--line);font-size:11px;
    color:var(--g2);cursor:pointer;white-space:nowrap;background:transparent;
    font-family:inherit;transition:.2s;position:relative;overflow:hidden;}
  .sess-chip::before{content:"";position:absolute;left:-40%;top:0;height:100%;width:40%;
    background:linear-gradient(90deg,transparent,rgba(0,255,65,.16),transparent);
    transform:skewX(-18deg);opacity:0;transition:.3s;}
  .sess-chip:hover{border-color:var(--g);color:var(--g);}
  .sess-chip:hover::before{opacity:1;left:130%;}
  .sess-chip.act{background:rgba(0,255,65,.15);color:var(--g);border-color:var(--g);
    text-shadow:0 0 6px rgba(0,255,65,.6);box-shadow:0 0 10px rgba(0,255,65,.15);}
  .sess-chip.act::before{opacity:.6;animation:schip 3s linear infinite;}
  @keyframes schip{0%{left:-40%}100%{left:130%}}
  .sess-chip .sd{margin-left:1px}
  .sess-chip .sd{width:7px;height:7px;border-radius:50%;background:var(--g);
    flex:none;box-shadow:0 0 6px var(--g);animation:pulse 2s ease-in-out infinite;}
  .sess-chip.off .sd{background:#555;box-shadow:none;animation:none;}
  .sess-chip.off{color:#555;}
  .sess-x{display:inline-flex;align-items:center;justify-content:center;width:18px;height:18px;
    border-radius:50%;border:1px solid rgba(255,59,59,.4);background:rgba(255,59,59,.12);color:var(--err);
    cursor:pointer;flex:none;padding:0;transition:.15s;margin-left:2px;
    -webkit-appearance:none;appearance:none;}
  .sess-x svg{width:10px;height:10px;display:block;}
  .sess-x:hover{background:rgba(255,59,59,.4);border-color:var(--err);
    box-shadow:0 0 10px rgba(255,59,59,.6);transform:scale(1.12);}
  .sess-x:active{transform:scale(.92)}
  .sess-new{display:inline-flex;align-items:center;padding:3px 10px;border-radius:999px;
    border:1px dashed rgba(0,255,65,.4);color:var(--g2);font-size:11px;cursor:pointer;
    background:transparent;font-family:inherit;white-space:nowrap;transition:.2s;}
  .sess-new:hover{border-color:var(--g);color:var(--g);border-style:solid;}

  /* ── main content ────────────────────────────────────────────── */
  main{position:relative;z-index:5;flex:1 1 auto;overflow-y:auto;
    padding:10px 12px 8px;-webkit-overflow-scrolling:touch;}
  .block{border:1px solid var(--line);border-radius:6px;margin-bottom:10px;
    background:rgba(0,255,65,.025);overflow:hidden;position:relative;
    border-left:3px solid var(--g);
    animation:blockIn .3s ease-out,blockGlow 2.4s ease-in-out infinite;}
  @keyframes blockIn{from{opacity:0;transform:translateY(10px) scale(.98)}to{opacity:1;transform:none}}
  @keyframes blockGlow{0%,100%{box-shadow:0 0 0 rgba(0,255,65,0)}
    50%{box-shadow:0 0 14px rgba(0,255,65,.25),inset 0 0 12px rgba(0,255,65,.04)}}
  .block::after{content:"";position:absolute;left:0;right:0;top:0;height:2px;
    background:linear-gradient(90deg,transparent,var(--g),transparent);
    opacity:0;animation:topscan 3.2s ease-in-out infinite;pointer-events:none;}
  @keyframes topscan{0%{top:0;opacity:0}10%{opacity:.7}100%{top:100%;opacity:0}}
  .bhead{display:flex;align-items:center;gap:8px;padding:6px 10px;
    border-bottom:1px solid var(--line2);background:rgba(0,255,65,.05);}
  .bcmd{flex:1;font-size:12px;word-break:break-all;font-weight:700;
    color:#9affb0;text-shadow:0 0 6px rgba(0,255,65,.7);
    background:linear-gradient(90deg,rgba(0,255,65,.1),rgba(0,255,65,.03));
    border-radius:4px;padding:2px 7px;margin:-2px -3px;
    border-left:2px solid var(--g);}
  .bcmd::before{content:"› ";color:var(--g);opacity:.9;text-shadow:0 0 8px rgba(0,255,65,.8);}
  .bstat{font-size:9.5px;color:var(--g2);opacity:.85;flex:0 0 auto;
    padding:2px 7px;border-radius:3px;background:rgba(0,255,65,.08);
    border:1px solid var(--line2);letter-spacing:1px;}
  .bstat.done{color:var(--g);border-color:var(--g);background:rgba(0,255,65,.12);
    text-shadow:0 0 6px rgba(0,255,65,.6);}
  .bstat.err{color:var(--err);border-color:rgba(255,59,59,.4);background:rgba(255,59,59,.1);}
  .bstat.stopped{color:var(--warn);border-color:rgba(255,184,0,.4);background:rgba(255,184,0,.08);}
  .bcopy{flex:0 0 auto;}
  pre.out{margin:0;padding:10px;font-size:12.5px;line-height:1.5;white-space:pre-wrap;
    word-break:break-word;max-height:55vh;overflow:auto;position:relative;
    text-shadow:0 0 4px rgba(0,255,65,.3);}
  pre.out.running::after{content:"▋";display:inline-block;color:var(--g);margin-left:1px;
    animation:tcursor .8s steps(2) infinite;text-shadow:0 0 8px var(--g);}
  @keyframes tcursor{0%,50%{opacity:1}50.01%,100%{opacity:0}}
  .empty-note{display:flex;flex-direction:column;align-items:center;gap:12px;
    padding:42px 16px;text-align:center;animation:fadeIn .5s;}
  .empty-note .eico{width:56px;height:56px;border-radius:16px;display:grid;place-items:center;
    background:rgba(0,255,65,.06);border:1px solid rgba(0,255,65,.3);
    box-shadow:0 0 24px rgba(0,255,65,.15),inset 0 0 16px rgba(0,255,65,.06);
    animation:epulse 2.5s ease-in-out infinite;}
  @keyframes epulse{0%,100%{box-shadow:0 0 24px rgba(0,255,65,.15),inset 0 0 16px rgba(0,255,65,.06)}
    50%{box-shadow:0 0 36px rgba(0,255,65,.35),inset 0 0 20px rgba(0,255,65,.1)}}
  .empty-note .eico svg{width:30px;height:30px;}
  .empty-note .etxt{font-size:13px;color:var(--g);font-weight:700;letter-spacing:.5px;
    text-shadow:0 0 8px rgba(0,255,65,.5);}
  .empty-note .esub{font-size:11px;color:var(--g2);opacity:.7;margin-top:-4px;}
  @keyframes fadeIn{from{opacity:0;transform:translateY(8px)}to{opacity:1;transform:none}}

  /* ── footer ──────────────────────────────────────────────────── */
  footer{position:relative;z-index:10;flex:0 0 auto;border-top:1px solid var(--line);
    padding:10px 12px calc(10px + env(safe-area-inset-bottom));
    background:linear-gradient(0deg,rgba(0,255,65,.06),transparent);
    display:flex;align-items:center;gap:8px;}
  .ps{color:var(--g2);flex:0 0 auto;text-shadow:0 0 6px rgba(0,255,65,.6);
    animation:blink 1.2s steps(2) infinite;}
  @keyframes blink{50%{opacity:.3}}
  #inp{flex:1;background:rgba(0,0,0,.5);border:1px solid rgba(0,255,65,.3);
    border-radius:6px;color:var(--g);font:inherit;font-size:16px;padding:12px;
    outline:none;min-width:0;text-shadow:0 0 4px rgba(0,255,65,.3);
    transition:.2s;}
  #inp:focus{border-color:var(--g);box-shadow:0 0 12px rgba(0,255,65,.3),inset 0 0 8px rgba(0,255,65,.08);}
  .send{flex:0 0 auto;display:inline-flex;align-items:center;gap:7px;cursor:pointer;
    font:inherit;font-size:14px;font-weight:700;letter-spacing:1.5px;color:#03110a;
    padding:13px 24px;border:none;border-radius:8px;cursor:pointer;
    background:linear-gradient(135deg,#00ff41,#00b324);
    box-shadow:0 0 0 1px rgba(0,255,65,.4),0 6px 18px rgba(0,255,65,.35),inset 0 1px 0 rgba(255,255,255,.25);
    text-shadow:0 1px 0 rgba(255,255,255,.2);
    transition:transform .15s,box-shadow .2s;position:relative;overflow:hidden;}
  .send::before{content:"";position:absolute;left:-60%;top:0;height:100%;width:45%;
    background:linear-gradient(90deg,transparent,rgba(255,255,255,.45),transparent);
    transform:skewX(-20deg);animation:sendshine 4s linear infinite;}
  @keyframes sendshine{0%{left:-60%}100%{left:130%}}
  .send:hover{transform:translateY(-2px);
    box-shadow:0 0 0 1px rgba(0,255,65,.6),0 10px 26px rgba(0,255,65,.5),inset 0 1px 0 rgba(255,255,255,.3);}
  .send:active{transform:translateY(0) scale(.98);}

  /* ── files section ───────────────────────────────────────────── */
  .sect-title{font-size:11px;color:var(--g2);opacity:.8;margin:14px 0 6px;
    letter-spacing:2px;text-transform:uppercase;
    border-bottom:1px solid var(--line2);padding-bottom:3px;
    display:flex;align-items:center;gap:6px;}
  .sect-title::before{content:"";width:3px;height:12px;background:var(--g);
    border-radius:2px;box-shadow:0 0 6px var(--g);}
  .upload-row{display:flex;gap:10px;align-items:center;flex-wrap:wrap;}
  #fileInput{display:none;}
  .upload-btn{display:inline-flex;align-items:center;gap:8px;cursor:pointer;
    font:inherit;font-size:12.5px;font-weight:700;letter-spacing:1px;color:#03110a;
    padding:11px 22px;border:none;border-radius:9px;cursor:pointer;
    background:linear-gradient(135deg,#00ff41,#00b324);
    box-shadow:0 0 0 1px rgba(0,255,65,.4),0 6px 18px rgba(0,255,65,.35),inset 0 1px 0 rgba(255,255,255,.25);
    text-shadow:0 1px 0 rgba(255,255,255,.2);
    transition:transform .15s,box-shadow .2s;position:relative;overflow:hidden;}
  .upload-btn::before{content:"";position:absolute;left:-60%;top:0;height:100%;width:45%;
    background:linear-gradient(90deg,transparent,rgba(255,255,255,.45),transparent);
    transform:skewX(-20deg);animation:ubshine 4s linear infinite;}
  @keyframes ubshine{0%{left:-60%}100%{left:130%}}
  .upload-btn:hover{transform:translateY(-2px);
    box-shadow:0 0 0 1px rgba(0,255,65,.6),0 10px 26px rgba(0,255,65,.5),inset 0 1px 0 rgba(255,255,255,.3);}
  .upload-btn:active{transform:translateY(0) scale(.98);}
  .upload-btn svg{width:18px;height:18px;flex:0 0 auto;}
  body.light .upload-btn{color:#03110a}
  .fcard{border:1px solid var(--line);border-radius:6px;margin-bottom:8px;
    background:rgba(0,255,65,.025);padding:8px 10px;display:flex;align-items:center;
    gap:8px;flex-wrap:wrap;animation:blockIn .3s ease-out;}
  .fname{flex:1;font-size:12.5px;word-break:break-all;
    text-shadow:0 0 4px rgba(0,255,65,.4);min-width:0;}
  .fname::before{content:"◆ ";color:var(--g2);opacity:.5;}
  .fmeta{font-size:9.5px;color:var(--g2);opacity:.6;flex:0 0 auto;}
  .fbtns{display:flex;gap:4px;flex:0 0 auto;flex-wrap:wrap;}
  .editor-bar{display:flex;gap:6px;align-items:center;flex-wrap:wrap;margin-bottom:6px;}
  #fileName{flex:1;min-width:120px;background:rgba(0,0,0,.5);border:1px solid rgba(0,255,65,.3);
    border-radius:4px;color:var(--g);font:inherit;font-size:13px;padding:6px 8px;outline:none;
    text-shadow:0 0 4px rgba(0,255,65,.3);}
  #fileName:focus{border-color:var(--g);box-shadow:0 0 8px rgba(0,255,65,.2);}
  .code-area{width:100%;min-height:140px;background:rgba(0,0,0,.5);
    border:1px solid var(--line2);border-radius:6px;color:var(--g);font:inherit;
    font-size:13px;line-height:1.5;padding:10px;resize:vertical;outline:none;
    white-space:pre;overflow-wrap:normal;overflow-x:auto;tab-size:4;
    text-shadow:0 0 3px rgba(0,255,65,.2);}
  .code-area:focus{border-color:var(--g);box-shadow:0 0 10px rgba(0,255,65,.2);}
  .editor-actions{display:flex;gap:10px;margin-top:10px;flex-wrap:wrap;}
  /* big, beautiful editor action buttons (like upload) */
  .act-btn{display:inline-flex;align-items:center;justify-content:center;gap:7px;cursor:pointer;
    font:inherit;font-size:13px;font-weight:700;letter-spacing:1px;color:#03110a;
    padding:12px 26px;border:none;border-radius:9px;cursor:pointer;
    background:linear-gradient(135deg,#00ff41,#00b324);
    box-shadow:0 0 0 1px rgba(0,255,65,.4),0 6px 18px rgba(0,255,65,.35),inset 0 1px 0 rgba(255,255,255,.25);
    text-shadow:0 1px 0 rgba(255,255,255,.2);
    transition:transform .15s,box-shadow .2s;position:relative;overflow:hidden;}
  .act-btn::before{content:"";position:absolute;left:-60%;top:0;height:100%;width:45%;
    background:linear-gradient(90deg,transparent,rgba(255,255,255,.45),transparent);
    transform:skewX(-20deg);animation:abshine 4s linear infinite;}
  @keyframes abshine{0%{left:-60%}100%{left:130%}}
  .act-btn:hover{transform:translateY(-2px);
    box-shadow:0 0 0 1px rgba(0,255,65,.6),0 10px 26px rgba(0,255,65,.5),inset 0 1px 0 rgba(255,255,255,.3);}
  .act-btn:active{transform:translateY(0) scale(.98);}
  .act-btn svg{width:17px;height:17px;flex:0 0 auto;}
  /* secondary editor buttons (outline style) */
  .act-btn.sec{color:var(--g);background:transparent;border:1px solid rgba(0,255,65,.4);
    box-shadow:0 0 0 1px rgba(0,255,65,.08);text-shadow:0 0 6px rgba(0,255,65,.5);}
  .act-btn.sec::before{display:none;}
  .act-btn.sec:hover{background:rgba(0,255,65,.12);border-color:var(--g);
    box-shadow:0 0 12px rgba(0,255,65,.3);}
  /* small outline buttons in the editor bar (NUW/LOAD) */
  .act-btn.sm{padding:8px 16px;font-size:11.5px;letter-spacing:.8px;}
  .act-btn.sm svg{width:14px;height:14px;}
  #statusMsg{font-size:11px;color:var(--g2);opacity:.7;min-height:14px;margin-top:4px;
    text-shadow:0 0 4px rgba(0,255,65,.3);}
  #statusMsg.err{color:var(--err);text-shadow:0 0 6px rgba(255,59,59,.5);}
  .view[hidden]{display:none;}

  /* ── glitch effect for title ─────────────────────────────────── */
  .glitch{position:relative;}
  .glitch::before,.glitch::after{content:attr(data-text);position:absolute;left:0;top:0;
    width:100%;overflow:hidden;}
  .glitch::before{color:var(--err);z-index:-1;animation:glitch1 3s infinite linear alternate-reverse;}
  .glitch::after{color:#00ffff;z-index:-2;animation:glitch2 2s infinite linear alternate-reverse;}
  @keyframes glitch1{0%,100%{clip-path:inset(0 0 90% 0);transform:translate(0)}
    20%{clip-path:inset(40% 0 40% 0);transform:translate(-2px,0)}
    40%{clip-path:inset(80% 0 0 0);transform:translate(2px,0)}
    60%{clip-path:inset(20% 0 60% 0);transform:translate(-1px,0)}
    80%{clip-path:inset(60% 0 20% 0);transform:translate(1px,0)}}
  @keyframes glitch2{0%,100%{clip-path:inset(90% 0 0 0);transform:translate(0)}
    25%{clip-path:inset(30% 0 50% 0);transform:translate(2px,0)}
    50%{clip-path:inset(70% 0 10% 0);transform:translate(-2px,0)}
    75%{clip-path:inset(10% 0 70% 0);transform:translate(1px,0)}}

  @media(max-width:600px){pre.out{font-size:12px;}.code-area{font-size:12px;}
    .stats-panel{gap:6px;padding:6px 8px;}
    .stat-item{padding:5px 8px;min-width:78px;}
    .stat-item .label{font-size:9px;}
    .stat-item .val{font-size:10.5px;}
    .stat-item svg{width:12px;height:12px;}
    .bar-wrap{height:4px;}}

  /* ── Custom Modal + Toast (replaces native dialogs) ── */
  #modal-backdrop{position:fixed;inset:0;z-index:10000;background:rgba(0,0,0,.75);
    backdrop-filter:blur(3px);-webkit-backdrop-filter:blur(3px);
    display:flex;align-items:center;justify-content:center;padding:20px;
    opacity:0;pointer-events:none;transition:opacity .18s;}
  #modal-backdrop.show{opacity:1;pointer-events:auto;}
  #modal{width:100%;max-width:420px;background:linear-gradient(160deg,#0d130d,#0a0f0a);
    border:1px solid var(--line);border-radius:14px;padding:24px 22px 20px;
    box-shadow:0 0 40px rgba(0,255,65,.12),0 18px 50px rgba(0,0,0,.6);
    transform:scale(.9) translateY(12px);transition:transform .18s;}
  #modal-backdrop.show #modal{transform:scale(1) translateY(0);}
  #modal.danger{border-color:rgba(255,59,59,.55);box-shadow:0 0 40px rgba(255,59,59,.16),0 18px 50px rgba(0,0,0,.6);}
  #modal.danger .m-ico{color:var(--err);border-color:rgba(255,59,59,.4);}
  .m-ico{width:44px;height:44px;border-radius:12px;display:grid;place-items:center;
    background:rgba(0,255,65,.06);border:1px solid rgba(0,255,65,.3);margin:0 auto 14px;}
  .m-ico svg{width:24px;height:24px;}
  .m-title{font-size:15px;font-weight:800;text-align:center;color:var(--g);
    text-shadow:0 0 8px rgba(0,255,65,.5);margin-bottom:8px;letter-spacing:.5px;}
  .m-body{font-size:13px;color:var(--g2);text-align:center;line-height:1.7;
    white-space:pre-line;margin-bottom:20px;}
  .m-body b{color:var(--g);}
  .m-btns{display:flex;gap:12px;}
  .m-btn{flex:1;padding:11px 14px;border-radius:9px;font-size:13px;font-weight:800;
    cursor:pointer;border:1px solid var(--line);background:rgba(0,0,0,.4);color:var(--g2);
    font-family:var(--mono);transition:.15s;letter-spacing:.5px;}
  .m-btn:hover{background:rgba(0,255,65,.1);color:var(--g);}
  .m-btn.primary{background:linear-gradient(180deg,#00ff41,#00b324);color:#04120a;
    border-color:#00ff41;box-shadow:0 0 18px rgba(0,255,65,.35);}
  .m-btn.primary:hover{box-shadow:0 0 26px rgba(0,255,65,.55);transform:translateY(-1px);}
  .m-btn.danger{background:linear-gradient(180deg,#ff3b3b,#cc2424);color:#1a0606;
    border-color:#ff3b3b;box-shadow:0 0 18px rgba(255,59,59,.35);}
  .m-btn.danger:hover{box-shadow:0 0 26px rgba(255,59,59,.55);transform:translateY(-1px);}
  .m-btn:active{transform:scale(.97);}
  @media(max-width:480px){#modal{padding:20px 16px 16px}.m-btn{padding:13px 10px;font-size:12.5px}}

  #toast-wrap{position:fixed;left:50%;bottom:24px;transform:translateX(-50%);z-index:10001;
    display:flex;flex-direction:column;gap:8px;align-items:center;width:max-content;max-width:90vw;pointer-events:none;}
  .toast{display:flex;align-items:center;gap:9px;padding:11px 18px;border-radius:9px;
    background:linear-gradient(160deg,#0d130d,#0a0f0a);border:1px solid var(--line);
    color:var(--g);font-size:13px;font-weight:700;box-shadow:0 0 22px rgba(0,255,65,.18),0 8px 24px rgba(0,0,0,.5);
    opacity:0;transform:translateY(14px);transition:opacity .25s,transform .25s;white-space:nowrap;font-family:var(--mono);}
  .toast.show{opacity:1;transform:translateY(0);}
  .toast svg{width:15px;height:15px;flex:none;}
  .toast.err{border-color:rgba(255,59,59,.5);color:var(--err);
    box-shadow:0 0 22px rgba(255,59,59,.2),0 8px 24px rgba(0,0,0,.5);}
  .toast.ok svg{color:var(--g);}
  .toast.err svg{color:var(--err);}
</style>
</head>
<body>
<canvas id="matrix"></canvas>
<div id="grid-bg"></div>
<div id="scanbeam"></div>
<div id="scanlines"></div>
<div id="vignette"></div>

<header>
  <div class="tabs">
    <button class="tab act" id="tabTerm" type="button"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="14" rx="2"/><path d="M6 9l3 3-3 3M12 18h6"/></svg>TERMINAL</button>
    <button class="tab" id="tabFiles" type="button"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 6h7l2 2h7v11H4z"/></svg>FILES</button>
  </div>
  <span class="dot" id="dot"></span>
  <span class="title glitch" id="vtitle" data-text="TERMINAL">TERMINAL</span>
  <span class="sub" id="host">—</span>
  <span class="spacer"></span>
  <button class="ui stop" id="stopBtn" type="button" title="وەستاندنی ڕەن">STOP</button>
  <button class="ui" id="clearBtn" type="button">CLEAR</button>
</header>

<!-- real-time system stats -->
<div class="stats-panel" id="statsPanel">
  <div class="stat-item">
    <div class="stat-head">
      <svg viewBox="0 0 64 64" fill="none"><rect x="10" y="12" width="44" height="30" rx="3" stroke="#00ff41" stroke-width="3" fill="none"/><rect x="26" y="28" width="12" height="8" fill="#00ff41" fill-opacity="0.3" stroke="#00ff41" stroke-width="1.5"/></svg>
      <span class="label">CPU</span>
    </div>
    <span class="val" id="val-cpu">0%</span>
    <div class="bar-wrap"><div class="bar-fill" id="bar-cpu" style="width:0%"></div></div>
  </div>
  <div class="stat-item">
    <div class="stat-head">
      <svg viewBox="0 0 64 64" fill="none"><rect x="12" y="14" width="40" height="26" rx="3" stroke="#00ff41" stroke-width="3" fill="none"/><rect x="16" y="18" width="32" height="7" rx="1" fill="#00ff41" fill-opacity="0.2" stroke="#00ff41" stroke-width="1.5"/><rect x="16" y="27" width="32" height="7" rx="1" fill="#00ff41" fill-opacity="0.2" stroke="#00ff41" stroke-width="1.5"/></svg>
      <span class="label">RAM</span>
    </div>
    <span class="val" id="val-ram">0/0 GB</span>
    <div class="bar-wrap"><div class="bar-fill" id="bar-ram" style="width:0%"></div></div>
  </div>
  <div class="stat-item">
    <div class="stat-head">
      <svg viewBox="0 0 64 64" fill="none"><ellipse cx="32" cy="32" rx="22" ry="8" stroke="#00ff41" stroke-width="3" fill="none"/><ellipse cx="32" cy="32" rx="11" ry="4" fill="#00ff41" fill-opacity="0.2" stroke="#00ff41" stroke-width="1.5"/></svg>
      <span class="label">DISK</span>
    </div>
    <span class="val" id="val-disk">0/0 GB</span>
    <div class="bar-wrap"><div class="bar-fill" id="bar-disk" style="width:0%"></div></div>
  </div>
  <div class="stat-item">
    <div class="stat-head">
      <svg viewBox="0 0 64 64" fill="none"><circle cx="32" cy="32" r="22" stroke="#00ff41" stroke-width="3" fill="none"/><path d="M32 14a18 18 0 0 1 18 18" stroke="#00ff41" stroke-width="3" fill="none" stroke-linecap="round"/></svg>
      <span class="label">UP</span>
    </div>
    <span class="val" id="val-uptime">0s</span>
  </div>
</div>

<!-- session switcher bar -->
<div class="sessbar" id="sessbar"></div>

<main id="main">
  <div class="view" id="termView">
    <div class="empty-note" id="termEmpty">
      <span class="eico"><svg viewBox="0 0 64 64" fill="none"><rect x="11" y="13" width="42" height="30" rx="5" stroke="#00ff41" stroke-width="3" fill="none"/><path d="M17 25 L25 25 M25 25 L21 31 M25 25 L29 31" stroke="#00ff41" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" fill="none"/><rect x="15" y="47" width="34" height="9" rx="2.5" stroke="#00ff41" stroke-width="2.5" fill="none"/></svg></span>
      <span class="etxt">تەرمیناڵ ئامادەیە</span>
      <span class="esub">commandێک بنووسە و RUN بکە ↗</span>
    </div>
  </div>
  <div class="view" id="filesView" hidden>
    <div class="sect-title">⬆ ئەپڵۆدکردنی فایل</div>
    <div class="upload-row">
      <input type="file" id="fileInput" accept=".py">
      <button class="upload-btn" id="uploadBtn" type="button">
        <svg viewBox="0 0 24 24" fill="none" stroke="#03110a" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 16V4"/><path d="M7 9l5-5 5 5"/><path d="M5 20h14"/></svg>
        ئەپڵۆد فایل
      </button>
    </div>
    <div id="uploadStatus"></div>

    <div class="sect-title">فایلەکان</div>
    <div id="fileList"></div>
    <div class="empty-note" id="fileEmpty">
      <span class="eico"><svg viewBox="0 0 64 64" fill="none"><path d="M14 12h24l12 12v30H14z" stroke="#00ff41" stroke-width="3" stroke-linejoin="round" fill="none"/><path d="M38 12v12h12" stroke="#00ff41" stroke-width="3" stroke-linejoin="round" fill="none"/></svg></span>
      <span class="etxt">هێشتا فایلێک نییە</span>
      <span class="esub">لە سەرەوە ئەپڵۆد بکە یان لە خوارەوە نووسە</span>
    </div>

    <div class="sect-title">دەستکاری / پەیستکردن و ڕەن</div>
    <div class="editor-bar">
      فایل:
      <input id="fileName" type="text" placeholder="ناوی فایل (وەک script.py)" autocomplete="off">
      <button class="ui sm" id="newBtn" type="button">NUW</button>
      <button class="ui sm" id="loadBtn" type="button">LOAD</button>
    </div>
    <textarea id="codeArea" class="code-area" spellcheck="false"
      placeholder="کۆد لە دەرەوە پەیست بکە… یان ناوی فایلێک بنووسە و LOAD بکە بۆ دەستکاری."></textarea>
    <div class="editor-actions">
      <button class="act-btn" id="runBtn" type="button">
        <svg viewBox="0 0 24 24" fill="currentColor"><path d="M8 5v14l11-7z"/></svg> RUN
      </button>
      <button class="act-btn sec" id="saveBtn" type="button">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M5 4h11l3 3v13H5z"/><path d="M8 4v5h7"/></svg> SAVE
      </button>
      <button class="act-btn sec" id="clearCodeBtn" type="button">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M6 6l12 12M18 6L6 18"/></svg> CLEAR
      </button>
    </div>
    <div id="statusMsg"></div>
  </div>
</main>

<footer>
  <span class="ps">$</span>
  <input id="inp" type="text" autocomplete="off" autocapitalize="off" autocorrect="off"
         spellcheck="false" placeholder="command...">
  <button class="send" id="sendBtn" type="button">
    <svg viewBox="0 0 24 24" fill="currentColor"><path d="M8 5v14l11-7z"/></svg> RUN
  </button>
</footer>

<script>
const $=id=>document.getElementById(id);
const main=$("main"), inp=$("inp"), dot=$("dot"), hostEl=$("host");
let current=null, history=[], histIdx=-1;
let activeSid=null, sessEs=null, sessReconnectTimer=null;
let statsTimer=null;

const esc=s=>s.replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
function scrollBottom(){ main.scrollTop=main.scrollHeight; }

/* ── Custom modal + toast (replaces native confirm/alert/prompt) ── */
function showToast(msg, kind){
  const wrap=$("toast-wrap");
  const t=document.createElement("div");
  t.className="toast "+(kind||"ok");
  const ico = kind==="err"
    ? '<svg viewBox="0 0 64 64" fill="none"><circle cx="32" cy="32" r="27" stroke="currentColor" stroke-width="3" fill="none"/><path d="M22 22l20 22M42 22L22 44" stroke="currentColor" stroke-width="3" stroke-linecap="round"/></svg>'
    : '<svg viewBox="0 0 64 64" fill="none"><circle cx="32" cy="32" r="27" stroke="currentColor" stroke-width="3" fill="none"/><path d="M20 33l8 8 16-18" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" fill="none"/></svg>';
  t.innerHTML=ico+"<span>"+esc(msg)+"</span>";
  wrap.appendChild(t);
  requestAnimationFrame(()=>t.classList.add("show"));
  setTimeout(()=>{ t.classList.remove("show"); setTimeout(()=>t.remove(),300); }, 3200);
}
function showConfirmModal(opts){
  return new Promise(resolve=>{
    const back=$("modal-backdrop"), modal=$("modal");
    const ico=$("mIco"), title=$("mTitle"), body=$("mBody");
    const btnOk=$("mOk"), btnCancel=$("mCancel");
    modal.classList.toggle("danger", opts.danger);
    ico.innerHTML = opts.danger
      ? '<svg viewBox="0 0 64 64" fill="none"><path d="M16 14h32l4 6v28a4 4 0 0 1-4 4H16a4 4 0 0 1-4-4V20z" stroke="currentColor" stroke-width="3" stroke-linejoin="round" fill="none"/><path d="M28 30v14M36 30v14" stroke="currentColor" stroke-width="3" stroke-linecap="round"/></svg>'
      : '<svg viewBox="0 0 64 64" fill="none"><circle cx="32" cy="32" r="27" stroke="currentColor" stroke-width="3" fill="none"/><path d="M24 33l7 7 14-16" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" fill="none"/></svg>';
    title.textContent = opts.title || "دڵنیایی";
    body.innerHTML = opts.body || "";
    btnOk.textContent = opts.okText || "بەڵێ";
    btnOk.className = "m-btn " + (opts.danger ? "danger" : "primary");
    btnCancel.textContent = "پاشگەزبوونەوە";
    const onKey=e=>{ if(e.key==="Escape"){ done(false); } };
    function done(v){
      back.classList.remove("show");
      document.removeEventListener("keydown",onKey);
      btnOk.onclick=null; btnCancel.onclick=null; back.onclick=null;
      resolve(v);
    }
    btnOk.onclick=()=>done(true);
    btnCancel.onclick=()=>done(false);
    back.onclick=e=>{ if(e.target===back) done(false); };
    document.addEventListener("keydown",onKey);
    back.classList.add("show");
    btnOk.focus();
  });
}

function setStatus(msg,err){
  const el=$("statusMsg"); el.textContent=msg||"";
  el.classList.toggle("err",!!err);
  if(err && msg) showToast(msg,"err");
}
async function copyText(text,btn){
  try{ await navigator.clipboard.writeText(text); }
  catch(e){
    const ta=document.createElement("textarea"); ta.value=text;
    ta.style.position="fixed"; ta.style.opacity="0"; document.body.appendChild(ta);
    ta.select(); try{ document.execCommand("copy"); }catch(_){} document.body.removeChild(ta);
  }
  btn.textContent="COPIED";
  setTimeout(()=>btn.textContent="COPY",1200);
}

/* ── matrix rain canvas (adaptive, paused when hidden) ── */
(function(){
  const c=$("matrix"), g=c.getContext("2d");
  if(!c||!g)return;
  const GLY="01ｱｲｳｴｵｶｷｸｹｺｻｼｽｾｿﾀﾁﾂﾃﾄﾅﾆﾇﾈﾉﾊﾋﾌﾍﾎﾏﾐﾑﾒﾓﾔﾕﾖﾗﾘﾙﾚﾛﾜ<>[]{}/$#%&*+=ABC";
  let W,H,cols,drops,fs,step;
  function size(){
    const mobile=innerWidth<600;
    fs=mobile?16:14;
    step=mobile?55:40;
    W=c.width=innerWidth;H=c.height=innerHeight;
    cols=Math.floor(W/fs);drops=new Array(cols).fill(0).map(()=>Math.random()*-H/fs);
  }
  size();
  let rt; addEventListener("resize",()=>{clearTimeout(rt);rt=setTimeout(size,150);});
  let last=0, running=true;
  document.addEventListener("visibilitychange",()=>{running=!document.hidden; if(running)last=0;});
  function tick(t){
    if(running && t-last>step){
      last=t;
      g.fillStyle="rgba(3,8,3,.08)"; g.fillRect(0,0,W,H);
      g.font="700 "+fs+"px monospace";
      for(let i=0;i<cols;i++){
        const ch=GLY[(Math.random()*GLY.length)|0];
        const y=drops[i]*fs;
        const r=Math.random();
        if(r<.03) g.fillStyle="rgba(0,255,65,.9)";
        else if(r<.12) g.fillStyle="rgba(0,255,65,.6)";
        else g.fillStyle="rgba(0,255,65,.3)";
        g.fillText(ch,i*fs,y);
        drops[i]=y>H&&Math.random()>.97?0:drops[i]+1;
      }
    }
    requestAnimationFrame(tick);
  }
  requestAnimationFrame(tick);
})();

/* ── stats polling ── */
function updateStats(s){
  const setBar=(id,val,warn,crit)=>{
    const b=$(id);
    b.style.width=Math.min(100,val)+"%";
    b.classList.toggle("warn",warn);
    b.classList.toggle("crit",crit);
  };
  if(s.cpu!==undefined){
    $("val-cpu").textContent=s.cpu+"%";
    setBar("bar-cpu",s.cpu,s.cpu>70,s.cpu>90);
  }
  if(s.ram_pct!==undefined){
    $("val-ram").textContent=s.ram_used_gb+"G/"+Math.round(s.ram_total_gb)+"G";
    setBar("bar-ram",s.ram_pct,s.ram_pct>70,s.ram_pct>90);
  }
  if(s.disk_pct!==undefined){
    $("val-disk").textContent=s.disk_used_gb+"G/"+Math.round(s.disk_total_gb)+"G";
    setBar("bar-disk",s.disk_pct,s.disk_pct>70,s.disk_pct>90);
  }
  if(s.uptime!==undefined){
    const m=Math.floor(s.uptime/60), s2=s.uptime%60;
    $("val-uptime").textContent=m+"m "+s2+"s";
  }
}
function startStats(){
  if(statsTimer) clearInterval(statsTimer);
  const poll=()=>{
    if(document.hidden) return;
    fetch("/terminal/api/stats").then(r=>r.json()).then(updateStats).catch(()=>{});
  };
  fetch("/terminal/api/stats").then(r=>r.json()).then(updateStats).catch(()=>{});
  statsTimer=setInterval(poll,3000);
}

/* ── blocks ── */
function clearTermDisplay(){
  $("termView").innerHTML=`<div class="empty-note" id="termEmpty">
      <span class="eico"><svg viewBox="0 0 64 64" fill="none"><rect x="11" y="13" width="42" height="30" rx="5" stroke="#00ff41" stroke-width="3" fill="none"/><path d="M17 25 L25 25 M25 25 L21 31 M25 25 L29 31" stroke="#00ff41" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" fill="none"/><rect x="15" y="47" width="34" height="9" rx="2.5" stroke="#00ff41" stroke-width="2.5" fill="none"/></svg></span>
      <span class="etxt">تەرمیناڵ ئامادەیە</span>
      <span class="esub">commandێک بنووسە و RUN بکە ↗</span>
    </div>`;
  current=null;
}
function newBlock(cmd){
  const empty=$("termEmpty"); if(empty) empty.remove();
  const div=document.createElement("div"); div.className="block";
  div.innerHTML=`<div class="bhead"><span class="bcmd">${esc(cmd)}</span>
    <span class="bstat" data-stat>RUNNING</span>
    <button class="ui bcopy" data-copy>COPY</button></div>
    <pre class="out empty running" data-out>running…</pre>`;
  $("termView").appendChild(div); current=div.querySelector("[data-out]");
  scrollBottom();
  return div;
}
function appendOut(text){
  if(!current)return;
  current.textContent+=text;
  current.classList.remove("empty"); scrollBottom();
  const t=current.textContent.trimEnd();
  if(t.endsWith("# ")||t.endsWith("$ ")){
    const block=current.closest(".block");
    if(block){
      const stat=block.querySelector("[data-stat]");
      if(stat.textContent==="RUNNING"){
        stat.textContent="DONE"; stat.classList.add("done");
        current.classList.remove("running");
      }
    }
  }
}
function setStat(div,stat){
  const el=div.querySelector("[data-stat]");
  el.textContent=stat; el.classList.remove("done","err","stopped");
  if(stat==="DONE") el.classList.add("done");
  if(stat==="ERROR") el.classList.add("err");
  if(stat==="STOPPED") el.classList.add("stopped");
  const out=div.querySelector("[data-out]");
  if(out && stat!=="RUNNING") out.classList.remove("running");
}

function processEvent(ev){
  if(!ev)return;
  if(ev.t==="cmd"){
    newBlock(ev.cmd);
    setStat($("termView").lastElementChild,"RUNNING");
  } else if(ev.t==="out"){
    appendOut(ev.d);
  } else if(ev.t==="done"){
    if(current){
      const block=current.closest(".block");
      if(block && block.querySelector("[data-stat]").textContent==="RUNNING")
        setStat(block,"DONE");
    }
  } else if(ev.t==="clear"){
    clearTermDisplay();
  } else if(ev.t==="status"){
    if(ev.status==="stopped" && current){
      setStat(current.closest(".block"),"STOPPED");
    }
  }
}

/* ── SSE ── */
function connectSSE(sid){
  if(sessEs){ try{sessEs.close();}catch(_){} }
  sessEs=new EventSource("/terminal/api/sessions/"+sid+"/stream");
  sessEs.onmessage=e=>{ try{ processEvent(JSON.parse(e.data)); }catch(_){} };
  sessEs.onopen=()=>{ dot.classList.remove("off"); };
  sessEs.onerror=()=>{
    dot.classList.add("off");
    if(sessReconnectTimer) clearTimeout(sessReconnectTimer);
    sessReconnectTimer=setTimeout(()=>{ if(activeSid) connectSSE(activeSid); },2500);
  };
}

/* ── sessions ── */
async function fetchSessions(){
  try{ const r=await fetch("/terminal/api/sessions",{cache:"no-store"});
    return (await r.json()).sessions||[]; }catch(_){ return []; }
}
async function createSession(){
  try{
    const r=await fetch("/terminal/api/sessions/new",{method:"POST"});
    const j=await r.json();
    if(j.ok){ activeSid=j.id;
      try{ localStorage.setItem("wt_last_sid",activeSid); }catch(_){}
      await refreshSessions(); attachSession(activeSid); return true; }
  }catch(_){}
  return false;
}
function attachSession(sid){
  activeSid=sid;
  try{ localStorage.setItem("wt_last_sid",sid); }catch(_){}
  clearTermDisplay(); connectSSE(sid);
  fetch("/terminal/api/sessions/"+sid+"/history",{cache:"no-store"})
    .then(r=>r.json()).then(j=>{ if(j.ok){ history=j.history||[]; histIdx=history.length; } }).catch(()=>{});
  refreshSessions();
}
async function refreshSessions(){
  const sessions=await fetchSessions();
  const bar=$("sessbar");
  bar.innerHTML=sessions.map(s=>`
    <span class="sess-chip ${s.id===activeSid?'act':''} ${s.running?'':'off'}" data-sid="${s.id}">
      <span class="sd"></span>${s.id}
      <button class="sess-x" data-del="${s.id}" type="button" title="سڕینەوەی جلسةکە">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3.4" stroke-linecap="round"><path d="M6 6l12 12M18 6L6 18"/></svg>
      </button>
    </span>`).join('')+'<button class="sess-new" id="sessNew" type="button">+ NEW</button>';
  bar.querySelectorAll(".sess-chip").forEach(el=>{
    el.addEventListener("click",e=>{
      if(e.target.closest(".sess-x")) return;
      attachSession(el.dataset.sid);
    });
  });
  bar.querySelectorAll(".sess-x").forEach(b=>{
    b.addEventListener("click",async e=>{
      e.stopPropagation();
      const sid=b.dataset.del;
      const ok1=await showConfirmModal({danger:true,title:"سڕینەوەی سێشن",
        body:"تەنها سێشنی <b>("+esc(sid)+")</b> بسڕدرێتەوە؟<br>تووڵ و پرۆسەکانی تر وەک خۆیان دەمێننەوە و ناسڕێنەوە.",
        okText:"سڕینەوە"});
      if(!ok1) return;
      deleteSession(sid);
    });
  });
  $("sessNew").addEventListener("click",createSession);
  if(activeSid){
    const s=sessions.find(x=>x.id===activeSid);
    dot.classList.toggle("off", !s || !s.running);
  }
}
async function deleteSession(sid){
  try{
    await fetch("/terminal/api/sessions/"+sid+"/delete",{method:"POST"});
    setStatus("✓ جلسةکە "+sid+" بسڕایەوە (توڵ و شتەکان بەیینەی خۆیان)");
    if(activeSid===sid){
      activeSid=null;
      if(sessEs){ try{sessEs.close();}catch(_){} }
      clearTermDisplay();
      const sessions=await fetchSessions();
      if(sessions.length){ attachSession(sessions[sessions.length-1].id); }
      else { await createSession(); }
    }
  }catch(e){ setStatus("سڕینەوە سەرکەوتوو نەبوو",true); }
  refreshSessions();
}

/* ── run ── */
async function run(){
  const cmd=inp.value.trim(); if(!cmd)return;
  if(!activeSid){ await createSession(); }
  if(history[history.length-1]!==cmd) history.push(cmd);
  histIdx=history.length; inp.value="";
  newBlock(cmd); setStat($("termView").lastElementChild,"RUNNING");
  try{
    const r=await fetch("/terminal/api/sessions/"+activeSid+"/cmd",{method:"POST",
      headers:{"Content-Type":"application/json"}, body:JSON.stringify({cmd})});
    const j=await r.json();
    if(!j.ok) setStat($("termView").lastElementChild,"ERROR");
  }catch(e){ setStat($("termView").lastElementChild,"ERROR"); }
}
inp.addEventListener("keydown",e=>{
  if(e.key==="Enter"){ e.preventDefault(); run(); }
  else if(e.key==="ArrowUp"){ e.preventDefault();
    if(history.length){ histIdx=Math.max(0,histIdx-1); inp.value=history[histIdx]||""; } }
  else if(e.key==="ArrowDown"){ e.preventDefault();
    if(history.length){ histIdx=Math.min(history.length,histIdx+1); inp.value=history[histIdx]||""; } }
});
$("sendBtn").addEventListener("click",run);

/* ── STOP ── */
$("stopBtn").addEventListener("click",async()=>{
  if(!activeSid){ setStatus("هیچ sessionێک چالاک نییە",true); return; }
  const ok2=await showConfirmModal({danger:true,title:"وەستاندنی سێشن",
    body:"دەتەوێت سێشنی <b>("+esc(activeSid)+")</b> بوەستێنیت؟<br>(چەند سێشنێکی تر ئەگەر هەبن، بەردەوام دەبن)",
    okText:"بوەستێنە"});
  if(!ok2) return;
  $("stopBtn").disabled=true;
  try{
    await fetch("/terminal/api/sessions/"+activeSid+"/stop",{method:"POST"});
    setStatus("✓ sessionی "+activeSid+" بوەستێندرا");
    if(current){ const block=current.closest(".block"); if(block) setStat(block,"STOPPED"); }
  }catch(e){ setStatus("STOP سەرکەوتوو نەبوو",true); }
  setTimeout(()=>$("stopBtn").disabled=false,500);
  refreshSessions();
});

/* ── CLEAR ── */
$("clearBtn").addEventListener("click",async()=>{
  if(!activeSid)return;
  try{ await fetch("/terminal/api/sessions/"+activeSid+"/clear",{method:"POST"}); }catch(_){}
  clearTermDisplay();
});

main.addEventListener("click",e=>{
  const b=e.target.closest("[data-copy]"); if(!b)return;
  const out=b.closest(".block").querySelector("[data-out]");
  copyText(out.textContent,b);
});

/* ── tabs ── */
function switchTab(which){
  const isTerm=which==="term";
  $("tabTerm").classList.toggle("act",isTerm);
  $("tabFiles").classList.toggle("act",!isTerm);
  $("termView").hidden=!isTerm;
  $("filesView").hidden=isTerm;
  $("vtitle").textContent=isTerm?"TERMINAL":"FILES";
  $("vtitle").setAttribute("data-text",isTerm?"TERMINAL":"FILES");
  if(isTerm) scrollBottom();
  if(!isTerm) refreshFiles();
}
$("tabTerm").addEventListener("click",()=>switchTab("term"));
$("tabFiles").addEventListener("click",()=>switchTab("files"));

/* ── mobile resilience ── */
document.addEventListener("visibilitychange",()=>{
  if(!document.hidden && activeSid){
    if(sessEs){ try{sessEs.close();}catch(_){} }
    connectSSE(activeSid);
  }
});
window.addEventListener("online",()=>{
  if(activeSid){ if(sessEs){ try{sessEs.close();}catch(_){} } connectSSE(activeSid); }
});

/* ── file upload ── */
$("uploadBtn").addEventListener("click",()=>$("fileInput").click());
$("fileInput").addEventListener("change",async e=>{
  const f=e.target.files[0]; if(!f)return;
  $("uploadBtn").disabled=true;
  $("uploadStatus").innerHTML='<span style="color:var(--g2)">ऐپلۆد…</span>';
  try{
    const buf=await f.arrayBuffer();
    let bin=""; const bytes=new Uint8Array(buf);
    for(let i=0;i<bytes.length;i++) bin+=String.fromCharCode(bytes[i]);
    const b64=btoa(bin);
    const r=await fetch("/terminal/api/upload",{method:"POST",
      headers:{"Content-Type":"application/json"},
      body:JSON.stringify({name:f.name, content:b64})});
    const j=await r.json();
    if(j.ok){ $("uploadStatus").innerHTML='<span style="color:var(--g)">✓ '+esc(f.name)+' ئەپڵۆد کرا</span>'; refreshFiles(); }
    else $("uploadStatus").innerHTML='<span style="color:var(--err)">ئەپڵۆد سەرکەوتوو نەبوو</span>';
  }catch(err){ $("uploadStatus").innerHTML='<span style="color:var(--err)"> Error: '+esc(String(err))+'</span>'; }
  $("fileInput").value=""; $("uploadBtn").disabled=false;
});

/* ── file list ── */
async function refreshFiles(){
  try{
    const r=await fetch("/terminal/api/files",{cache:"no-store"});
    const j=await r.json();
    const files=j.files||[];
    const list=$("fileList");
    $("fileEmpty").style.display=files.length?"none":"block";
    list.innerHTML=files.map(f=>`
      <div class="fcard">
        <span class="fname">${esc(f.name)}</span>
        <span class="fmeta">${f.size} B</span>
        <span class="fbtns">
          <button class="ui sm pri" data-act="run" data-name="${esc(f.name)}">▶ RUN</button>
          <button class="ui sm" data-act="edit" data-name="${esc(f.name)}">EDIT</button>
          <button class="ui sm" data-act="del" data-name="${esc(f.name)}">DEL</button>
        </span>
      </div>`).join("");
    list.querySelectorAll("button[data-act]").forEach(b=>{
      b.addEventListener("click",()=>handleFileAct(b.dataset.act,b.dataset.name));
    });
  }catch(_){}
}
async function handleFileAct(act,name){
  if(act==="run"){
    if(!activeSid){ await createSession(); }
    const cmd="python3 /data/webterm-files/"+name;
    newBlock(cmd); setStat($("termView").lastElementChild,"RUNNING");
    switchTab("term");
    try{
      const r=await fetch("/terminal/api/sessions/"+activeSid+"/cmd",{method:"POST",
        headers:{"Content-Type":"application/json"}, body:JSON.stringify({cmd})});
      const j=await r.json();
      if(!j.ok) setStat($("termView").lastElementChild,"ERROR");
    }catch(e){ setStat($("termView").lastElementChild,"ERROR"); }
  } else if(act==="edit"){
    $("fileName").value=name;
    try{
      const r=await fetch("/terminal/api/file?name="+encodeURIComponent(name));
      const j=await r.json();
      if(j.ok){ $("codeArea").value=j.content||""; setStatus("فایلەکە load کرا — دەتوانیت دەستکاری بکەیت."); }
      else setStatus("load سەرکەوتوو نەبوو",true);
    }catch(e){ setStatus("Error loading file",true); }
  } else if(act==="del"){
    const ok3=await showConfirmModal({danger:true,title:"سڕینەوەی فایل",
      body:"دڵنیایت دەتەوێت فایلی <b>("+esc(name)+")</b> بسڕیتەوە؟",
      okText:"سڕینەوە"});
    if(!ok3) return;
    try{
      const r=await fetch("/terminal/api/delete-file",{method:"POST",
        headers:{"Content-Type":"application/json"}, body:JSON.stringify({name})});
      const j=await r.json();
      if(j.ok){ setStatus("✓ "+name+" بسڕایەوە"); refreshFiles(); }
      else setStatus("سڕینەوە سەرکەوتوو نەبوو",true);
    }catch(e){ setStatus("Error deleting",true); }
  }
}

/* ── editor ── */
$("newBtn").addEventListener("click",()=>{
  $("fileName").value=""; $("codeArea").value="";
  setStatus("نووسینەوەی فایلی نوێ — ناوی بنووسە و کۆد بنووسە.");
});
$("loadBtn").addEventListener("click",async()=>{
  const name=$("fileName").value.trim();
  if(!name){ setStatus("ناوی فایل بنووسە",true); return; }
  try{
    const r=await fetch("/terminal/api/file?name="+encodeURIComponent(name));
    const j=await r.json();
    if(j.ok){ $("codeArea").value=j.content||""; setStatus("✓ "+name+" load کرا."); }
    else setStatus("فایلەکە نییە یان load نەکرا",true);
  }catch(e){ setStatus("Error loading",true); }
});
$("runBtn").addEventListener("click",async()=>{
  const code=$("codeArea").value;
  if(!code.trim()){ setStatus("کۆد بنووسە یان LOAD بکە",true); return; }
  const name=$("fileName").value.trim()||"";
  try{
    const r=await fetch("/terminal/api/run-code",{method:"POST",
      headers:{"Content-Type":"application/json"},
      body:JSON.stringify({code, name})});
    const j=await r.json();
    if(j.ok){
      if(!activeSid){ await createSession(); }
      const cmd="python3 /data/webterm-files/"+j.saved_as;
      newBlock(cmd); setStat($("termView").lastElementChild,"RUNNING");
      switchTab("term");
      try{ await fetch("/terminal/api/sessions/"+activeSid+"/cmd",{method:"POST",
        headers:{"Content-Type":"application/json"}, body:JSON.stringify({cmd})}); }catch(_){}
      if(j.saved_as) $("fileName").value=j.saved_as;
      setStatus("▶ ڕەن دەست پێکرد: "+cmd);
      refreshFiles();
    } else setStatus(j.error||"ڕەن سەرکەوتوو نەبوو",true);
  }catch(e){ setStatus("Error running",true); }
});
$("saveBtn").addEventListener("click",async()=>{
  const code=$("codeArea").value;
  const name=$("fileName").value.trim();
  if(!name){ setStatus("ناوی فایل بنووسە بۆ خەزنکردن",true); return; }
  try{
    const r=await fetch("/terminal/api/save-file",{method:"POST",
      headers:{"Content-Type":"application/json"},
      body:JSON.stringify({name, content:code})});
    const j=await r.json();
    if(j.ok){ setStatus("✓ "+name+" خەزن کرا"); refreshFiles(); }
    else setStatus("خەزنکردن سەرکەوتوو نەبوو",true);
  }catch(e){ setStatus("Error saving",true); }
});
$("clearCodeBtn").addEventListener("click",()=>{ $("codeArea").value=""; setStatus(""); });

/* ── init ── */
fetch("/terminal/api/info").then(r=>r.json()).then(d=>{
  hostEl.textContent=d.host+" · pid "+d.pid;
}).catch(()=>{});

async function init(){
  let sid=null;
  try{ sid=localStorage.getItem("wt_last_sid"); }catch(_){}
  const sessions=await fetchSessions();
  let target=null;
  if(sid && sessions.find(s=>s.id===sid && s.running)) target=sid;
  else {
    const running=sessions.filter(s=>s.running);
    if(running.length) target=running[running.length-1].id;
    else if(sessions.length) target=sessions[sessions.length-1].id;
  }
  if(target) attachSession(target);
  else await createSession();
}
init();
startStats();
</script>

<div id="modal-backdrop">
  <div id="modal" role="dialog" aria-modal="true">
    <div class="m-ico" id="mIco"></div>
    <div class="m-title" id="mTitle"></div>
    <div class="m-body" id="mBody"></div>
    <div class="m-btns">
      <button class="m-btn" id="mCancel" type="button">پاشگەزبوونەوە</button>
      <button class="m-btn primary" id="mOk" type="button">بەڵێ</button>
    </div>
  </div>
</div>
<div id="toast-wrap"></div>

</body>
</html>
"""


# ── HTTP handlers ────────────────────────────────────────────────────────
def _read_json(handler):
    length = int(handler.headers.get("Content-Length", 0))
    body = handler.rfile.read(length) if length else b"{}"
    try:
        return json.loads(body)
    except Exception:
        return {}


def _send_json(handler, code, obj):
    body = json.dumps(obj).encode()
    handler.send_response(code)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def handle_get(handler, path):
    if path in ("/terminal", "/terminal/", "/terminal/index.html"):
        body = HTML.encode("utf-8")
        handler.send_response(200)
        handler.send_header("Content-Type", "text/html; charset=utf-8")
        handler.send_header("Content-Length", str(len(body)))
        handler.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        handler.end_headers()
        if handler.command != "HEAD":
            handler.wfile.write(body)
        return True

    if path == "/terminal/api/info":
        info = {"host": socket.gethostname(), "pid": os.getpid(),
                "port": 8080, "path": "/terminal",
                "sessions_dir": SESSIONS_DIR, "files_dir": FILE_DIR,
                "tmux": TMUX, "uptime": round(time.time() - _START)}
        _send_json(handler, 200, info)
        return True

    if path == "/terminal/api/stats":
        _send_json(handler, 200, get_system_stats())
        return True

    if path == "/terminal/api/sessions":
        _send_json(handler, 200, {"sessions": _manager.list()})
        return True

    if path.endswith("/stream") and "/sessions/" in path:
        sid, action = _parse_session_path(path)
        if sid:
            s = _manager.get(sid)
            if s and s.is_running():
                handler.send_response(200)
                handler.send_header("Content-Type", "text/event-stream")
                handler.send_header("Cache-Control", "no-cache")
                handler.send_header("Connection", "keep-alive")
                handler.end_headers()
                handler.wfile.write(b": connected\n\n")
                handler.wfile.flush()
                for line in s.get_output_lines():
                    line = line.strip()
                    if line:
                        handler.wfile.write(("data: " + line + "\n\n").encode("utf-8"))
                        handler.wfile.flush()
                q = s.add_subscriber()
                try:
                    while True:
                        try:
                            chunk = q.get(timeout=15)
                        except queue.Empty:
                            handler.wfile.write(b": ping\n\n")
                            handler.wfile.flush()
                            continue
                        handler.wfile.write(("data: " + chunk + "\n\n").encode("utf-8"))
                        handler.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                finally:
                    s.remove_subscriber(q)
                return True
            elif s:
                _send_json(handler, 200, {"ok": False, "error": "session not running"})
                return True

    if path.endswith("/history") and "/sessions/" in path:
        sid, action = _parse_session_path(path)
        if sid:
            s = _manager.get(sid)
            if s:
                _send_json(handler, 200, {"ok": True, "history": s.get_history()})
                return True

    if path.endswith("/output") and "/sessions/" in path:
        sid, action = _parse_session_path(path)
        if sid:
            s = _manager.get(sid)
            if s:
                events = []
                for line in s.get_output_lines():
                    line = line.strip()
                    if line:
                        try: events.append(json.loads(line))
                        except Exception: pass
                _send_json(handler, 200, {"ok": True, "events": events})
                return True

    if path == "/terminal/api/files":
        _send_json(handler, 200, {"files": list_files()})
        return True

    if path == "/terminal/api/file":
        from urllib.parse import urlparse, parse_qs
        qs = parse_qs(urlparse(handler.path).query)
        name = (qs.get("name") or [""])[0]
        content = read_file(name)
        if content is None:
            _send_json(handler, 404, {"ok": False, "error": "not found"})
        else:
            _send_json(handler, 200, {"ok": True, "name": _sanitize(name), "content": content})
        return True

    return False


def handle_post(handler, path):
    if path == "/terminal/api/sessions/new":
        s = _manager.create()
        _send_json(handler, 200, {"ok": True, "id": s.id})
        return True

    sid, action = _parse_session_path(path)
    if sid and action:
        s = _manager.get(sid)
        if not s:
            _send_json(handler, 404, {"ok": False, "error": "session not found"})
            return True
        if action == "cmd":
            data = _read_json(handler)
            ok = s.send_cmd(data.get("cmd", "").rstrip("\n"))
            _send_json(handler, 200 if ok else 500, {"ok": ok})
            return True
        if action == "interrupt":
            _send_json(handler, 200, {"ok": s.interrupt()})
            return True
        if action == "stop":
            _send_json(handler, 200, {"ok": s.stop()})
            return True
        if action == "clear":
            _send_json(handler, 200, {"ok": s.clear()})
            return True
        if action == "delete":
            _send_json(handler, 200, {"ok": _manager.delete(sid)})
            return True

    if path == "/terminal/api/upload":
        data = _read_json(handler)
        ok = upload_file(data.get("name", ""), data.get("content", ""))
        _send_json(handler, 200 if ok else 500, {"ok": ok})
        return True

    if path == "/terminal/api/save-file":
        data = _read_json(handler)
        ok = save_file(data.get("name", ""), data.get("content", ""))
        _send_json(handler, 200 if ok else 500, {"ok": ok})
        return True

    if path == "/terminal/api/delete-file":
        data = _read_json(handler)
        ok = delete_file(data.get("name", ""))
        _send_json(handler, 200 if ok else 404, {"ok": ok})
        return True

    if path == "/terminal/api/run-code":
        data = _read_json(handler)
        code = data.get("code", "")
        name = data.get("name", "")
        if not code.strip():
            _send_json(handler, 400, {"ok": False, "error": "no code"})
            return True
        ok, saved = run_code(code, name)
        if ok:
            _send_json(handler, 200, {"ok": True, "saved_as": saved, "cmd": "python3 %s" % _file_path(saved)})
        else:
            _send_json(handler, 500, {"ok": False, "error": "save failed"})
        return True

    return False
