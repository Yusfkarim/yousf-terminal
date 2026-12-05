"""CyberStrike Web backend: `cyberstrike web` served through the launcher.

The GitHub release is the open-source CLI/TUI; its `web` subcommand serves
the bundled web UI on a local port. This module runs that server on demand
and reverse-proxies it under /cyberstrike/, rewriting the root-absolute
asset/API paths the bundled frontend hard-codes so it works behind the
launcher's path prefix. The caller checks authorization before any request.
"""
import http.client, os, pwd, re, secrets, signal, socket, subprocess, threading, time
from urllib.parse import urlsplit

PORT = int(os.environ.get('CYBERSTRIKE_WEB_PORT', '4096'))
HOME = os.environ.get('CYBERSTRIKE_HOME', '/data/cyberstrike')
BIN = os.environ.get('CYBERSTRIKE_WEB_BIN', '/data/development-tools/opt/cyberstrike/cyberstrike')
PREFIX = '/cyberstrike'

process = None
lock = threading.Lock()

# Root-absolute path prefixes the bundled frontend hard-codes. The launcher
# serves the app under /cyberstrike/, so every quoted reference to them is
# rewritten in JS/CSS responses.
_JS_RE = re.compile(
    r'(["\'`])/(api|assets|auth|bolt|command|config|dev|event|experimental|'
    r'file|find|formatter|global|instance|log|lsp|mcp|methodology|new-session|'
    r'path|permission|project|provider|pty|question|server|session|skill|tui|vcs|agent)\b')


def _writable_home():
    for cand in (HOME, '/var/lib/cyberstrike-web', '/tmp/cyberstrike-web'):
        try:
            os.makedirs(cand, exist_ok=True)
            if os.access(cand, os.W_OK):
                return cand
        except OSError:
            continue
    return '/tmp/cyberstrike-web'


def _server_password():
    pwfile = os.path.join(HOME, '.server_password')
    if os.path.exists(pwfile):
        try:
            with open(pwfile) as fh:
                pw = fh.read().strip()
            if pw:
                return pw
        except OSError:
            pass
    pw = secrets.token_urlsafe(12)
    fd = os.open(pwfile, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w') as fh:
        fh.write(pw + '\n')
    return pw


def start():
    global process
    with lock:
        if process and process.poll() is None:
            return True
        home = _writable_home()
        work = os.path.join(home, 'workspace')
        os.makedirs(work, exist_ok=True)
        pw = _server_password()
        if os.geteuid() == 0:
            try:
                user = pwd.getpwnam('cyberstrikeuser')
                for root, dirs, files in os.walk(home):
                    os.chown(root, user.pw_uid, user.pw_gid)
                    for f in dirs + files:
                        p = os.path.join(root, f)
                        if not os.path.islink(p):
                            os.chown(p, user.pw_uid, user.pw_gid)
                os.chmod(home, 0o700)
            except KeyError:
                pass
        env = {'PATH': os.environ.get('PATH', '/usr/local/bin:/usr/bin:/bin'),
               'HOME': home, 'LANG': 'C.UTF-8',
               'CYBERSTRIKE_SERVER_PASSWORD': pw}
        cmd = [BIN, 'web', '--port', str(PORT), '--hostname', '127.0.0.1']
        if os.geteuid() == 0:
            try:
                pwd.getpwnam('cyberstrikeuser')
                cmd = ['/usr/sbin/runuser', '-u', 'cyberstrikeuser', '--',
                       '/usr/bin/env', 'HOME=' + home] + cmd
            except KeyError:
                pass
        logpath = os.path.join(home, 'web.log')
        with open(logpath, 'ab') as log:
            process = subprocess.Popen(cmd, env=env, stdin=subprocess.DEVNULL,
                                       stdout=log, stderr=log, start_new_session=True)
        for _ in range(150):
            if process.poll() is not None:
                return False
            try:
                with socket.create_connection(('127.0.0.1', PORT), .1):
                    return True
            except OSError:
                time.sleep(.2)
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
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(os.getpgid(process.pid), signal.SIGKILL)
                except Exception:
                    pass
                process.wait()
        process = None
        if os.geteuid() == 0:
            subprocess.run(['pkill', '-TERM', '-u', 'cyberstrikeuser'],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)


def running():
    with lock:
        return bool(process and process.poll() is None)


def _rewrite(ctype, data):
    if not data:
        return data
    ct = (ctype or '').split(';')[0].strip().lower()
    try:
        text = data.decode('utf-8')
    except UnicodeDecodeError:
        return data
    if ct == 'text/html':
        text = text.replace('="/', '="' + PREFIX + '/').replace("='/", "='" + PREFIX + '/')
    elif ct == 'text/css':
        text = (text.replace('url("/', 'url("' + PREFIX + '/')
                        .replace("url('/", "url('" + PREFIX + '/')
                        .replace('url(/', 'url(' + PREFIX + '/'))
    elif 'javascript' in ct or ct in ('application/x-javascript', 'text/jsx'):
        text = _JS_RE.sub(lambda m: m.group(1) + PREFIX + '/' + m.group(2), text)
    return text.encode('utf-8')


def proxy(h):
    if not running():
        return h.send_error(503, 'CyberStrike Web is stopped')
    u = urlsplit(h.path)
    if h.command in ('POST', 'PUT', 'PATCH', 'DELETE'):
        origin = h.headers.get('Origin')
        if origin and (urlsplit(origin).netloc.lower() != h.headers.get('Host', '').lower()
                       or urlsplit(origin).scheme not in ('http', 'https')):
            return h.send_error(403)
        try:
            n = int(h.headers.get('Content-Length', '0'))
        except ValueError:
            return h.send_error(400)
        if n < 0 or n > 16 * 1024 * 1024:
            return h.send_error(413)
        body = h.rfile.read(n)
    else:
        body = None
    rest = u.path[len(PREFIX):] or '/'
    target = rest + (('?' + u.query) if u.query else '')
    conn = http.client.HTTPConnection('127.0.0.1', PORT, timeout=300)
    try:
        conn.request(h.command, target, body=body,
                     headers={'Accept-Encoding': 'identity'})
        resp = conn.getresponse()
        data = resp.read()
        ctype = resp.getheader('Content-Type', 'application/octet-stream')
        data = _rewrite(ctype, data)
        h.send_response(resp.status)
        h.send_header('Content-Type', ctype)
        h.send_header('Cache-Control', 'no-store')
        h.send_header('X-Content-Type-Options', 'nosniff')
        h.send_header('Referrer-Policy', 'no-referrer')
        if resp.getheader('Content-Length'):
            h.send_header('Content-Length', str(len(data)))
        else:
            h.send_header('Connection', 'close')
            h.close_connection = True
        h.end_headers()
        if h.command != 'HEAD':
            h.wfile.write(data)
    except (OSError, http.client.HTTPException):
        h.close_connection = True
    finally:
        conn.close()
