"""Launcher-side wrapper for the private Antigravity CLI web backend."""
import os, signal, socket, subprocess, threading, time

PORT = int(os.environ.get("AGY_WEB_PORT", "8121"))
HOME = os.environ.get("AGY_WEB_HOME", "/data/agy-web")
process = None
lock = threading.Lock()


def _token():
    global _TOK
    try:
        return _TOK
    except NameError:
        import secrets
        _TOK = secrets.token_urlsafe(32)
        return _TOK


def start():
    global process
    with lock:
        return _start()


def _writable_home():
    """The Fly volume is /data; fall back when it is absent or read-only so a
    missing directory can never keep the tool from starting (or stopping)."""
    for cand in (HOME, '/var/lib/agy-web', '/tmp/agy-web'):
        try:
            os.makedirs(cand, exist_ok=True)
            if os.access(cand, os.W_OK):
                return cand
        except OSError:
            continue
    return '/tmp/agy-web'


def _start():
    global process
    if process and process.poll() is None:
        return True
    home = _writable_home()
    work = os.path.join(home, "workspace")
    os.makedirs(work, exist_ok=True)
    if os.geteuid() == 0:
        import pwd
        try:
            user = pwd.getpwnam("agyweb")
            for root, dirs, files in os.walk(home):
                os.chown(root, user.pw_uid, user.pw_gid)
                for f in dirs + files:
                    p = os.path.join(root, f)
                    if not os.path.islink(p):
                        os.chown(p, user.pw_uid, user.pw_gid)
            os.chmod(home, 0o700)
        except KeyError:
            pass
    env = {'PATH': '/data/agy-runtime/.local/bin:/root/.local/bin:' + os.environ.get('PATH', '/usr/local/bin:/usr/bin:/bin'),
           'HOME': home, 'AGY_WEB_HOME': home, 'DEFAULT_CWD': work,
           'PORT': str(PORT), 'AGY_LINK_TOKEN': _token(), 'LANG': 'C.UTF-8',
           'AGY_BIN': os.environ.get('AGY_BIN', 'agy')}
    script = os.path.join(os.path.dirname(__file__), 'antigravity-web.py')
    cmd = ['python3', script]
    if os.geteuid() == 0:
        import pwd
        try:
            pwd.getpwnam("agyweb")
            cmd = ['/usr/sbin/runuser', '-u', 'agyweb', '--', '/usr/bin/env', 'HOME=' + home] + cmd
        except KeyError:
            pass
    with open('/tmp/agy-web.log', 'ab') as log:
        process = subprocess.Popen(cmd, env=env, stdin=subprocess.DEVNULL,
                                   stdout=log, stderr=log, start_new_session=True)
    for _ in range(100):
        if process.poll() is not None:
            return False
        try:
            s = socket.create_connection(('127.0.0.1', PORT), timeout=0.2)
            s.close()
            return True
        except OSError:
            time.sleep(0.1)
    return False


def stop():
    global process
    with lock:
        if process and process.poll() is None:
            try:
                os.killpg(os.getpgid(process.pid), signal.SIGTERM)
            except Exception:
                try:
                    process.terminate()
                except Exception:
                    pass
            try:
                process.wait(timeout=5)
            except Exception:
                try:
                    os.killpg(os.getpgid(process.pid), signal.SIGKILL)
                except Exception:
                    pass
        process = None
    return True


def running():
    return bool(process and process.poll() is None)


def proxy(handler):
    import http.client
    from urllib.parse import urlsplit
    u = urlsplit(handler.path)
    path = u.path
    prefix = "/tool-antigravity"
    if path == prefix:
        path = "/"
    elif path.startswith(prefix + "/"):
        path = "/" + _token() + path[len(prefix):]
    else:
        path = "/" + _token() + path
    if u.query:
        path += "?" + u.query
    try:
        con = http.client.HTTPConnection('127.0.0.1', PORT, timeout=300)
        body = None
        if handler.command == 'POST':
            n = int(handler.headers.get('Content-Length') or 0)
            body = handler.rfile.read(n)
        headers = {'X-Agy-Token': _token()}
        if body is not None:
            headers['Content-Type'] = handler.headers.get('Content-Type', 'application/json')
        con.request(handler.command, path, body=body, headers=headers)
        resp = con.getresponse()
        handler.send_response(resp.status)
        for k, v in resp.getheaders():
            if k.lower() in ('transfer-encoding', 'connection', 'keep-alive'):
                continue
            handler.send_header(k, v)
        handler.end_headers()
        while True:
            chunk = resp.read1(65536)
            if not chunk:
                break
            handler.wfile.write(chunk)
            handler.wfile.flush()
        con.close()
    except Exception as exc:
        try:
            msg = ("Antigravity Web backend error: %s" % exc).encode()
            handler.send_response(502)
            handler.send_header('Content-Type', 'text/plain; charset=utf-8')
            handler.send_header('Content-Length', str(len(msg)))
            handler.end_headers()
            handler.wfile.write(msg)
        except Exception:
            pass
