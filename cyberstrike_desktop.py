"""On-demand CyberStrike GUI desktop, reverse-proxied only after app login."""
import http.client, os, socket, subprocess, threading, time, secrets
from urllib.parse import urlparse

PORT = int(os.environ.get('CYBERSTRIKE_DESKTOP_HTTP_PORT', '6092'))
process = None
lock = threading.Lock()


def _port_open():
    try:
        with socket.create_connection(('127.0.0.1', PORT), timeout=.3): return True
    except OSError: return False

def start():
    global process
    with lock:
        if process and process.poll() is None:
            return True
        if _port_open():
            return True
        logpath = os.path.join(os.environ.get('CYBERSTRIKE_HOME', '/data/cyberstrike'), 'desktop.log')
        os.makedirs(os.path.dirname(logpath), exist_ok=True)
        password_file = os.path.join(os.path.dirname(logpath), '.vnc_password')
        if not os.path.exists(password_file):
            fd = os.open(password_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'w') as f: f.write(secrets.token_hex(4) + '\n')
        with open(logpath, 'ab') as log:
            process = subprocess.Popen(['bash', os.path.join(os.path.dirname(__file__), 'cyberstrike-start.sh')], stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
        # First boot after a redeploy: setup-cyberstrike.sh may still be
        # fetching the binary; start.sh waits for it, so allow a long window.
        until = time.monotonic() + 150
        while time.monotonic() < until and process.poll() is None:
            try:
                with socket.create_connection(('127.0.0.1', PORT), timeout=.3): return True
            except OSError: time.sleep(.2)
        return False

def stop():
    global process
    with lock:
        if process and process.poll() is None:
            try: os.killpg(process.pid, 15)
            except ProcessLookupError: pass
            try: process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                try: os.killpg(process.pid, 9)
                except ProcessLookupError: pass
                process.wait()
        process = None
        # Electron and the CyberStrike runtime can detach into new sessions;
        # this UID is reserved exclusively for this desktop, so also stop its
        # descendants.
        if os.geteuid() == 0:
            subprocess.run(['pkill', '-TERM', '-u', 'cyberstrikeuser'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)

def running():
    with lock: return bool(process and process.poll() is None) or _port_open()

def proxy(handler):
    # The caller checks authorization before any request or WebSocket upgrade.
    if handler.headers.get('Upgrade', '').lower() == 'websocket':
        origin = urlparse(handler.headers.get('Origin', ''))
        if origin.scheme not in ('http', 'https') or origin.netloc.lower() != handler.headers.get('Host', '').lower():
            handler.send_error(403); return
    if not running():
        if not start():
            handler.send_error(503, 'Desktop failed to start; check the desktop log on the server'); return
    subpath = urlparse(handler.path).path[len('/cyberstrike-desktop'): ] or '/'
    if handler.headers.get('Upgrade', '').lower() == 'websocket':
        import oc_servers
        return oc_servers._ws_tunnel(handler, PORT, subpath)
    target = subpath + (('?' + handler.path.partition('?')[2]) if '?' in handler.path else '')
    try:
        c = http.client.HTTPConnection('127.0.0.1', PORT, timeout=20)
        c.request('GET', target, headers={'Host': '127.0.0.1', 'Accept-Encoding': 'identity'})
        r = c.getresponse(); data = r.read()
        handler.send_response(r.status)
        for key, value in r.getheaders():
            if key.lower() in ('content-type', 'last-modified'): handler.send_header(key, value)
        handler.send_header('Content-Length', str(len(data)))
        handler.send_header('Cache-Control', 'no-store')
        handler.send_header('X-Content-Type-Options', 'nosniff')
        handler.end_headers()
        if handler.command != 'HEAD': handler.wfile.write(data)
        c.close()
    except (OSError, http.client.HTTPException):
        handler.send_error(502, 'Desktop unavailable')
