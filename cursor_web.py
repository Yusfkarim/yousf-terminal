"""Private Cursor Web backend; launcher handles user authentication."""
import http.client, os, pwd, secrets, signal, socket, subprocess, threading, time
from urllib.parse import urlsplit
PORT = int(os.environ.get('CURSOR_WEB_PORT','8120'))
HOME = os.environ.get('CURSOR_WEB_HOME','/data/cursor-web')
def _writable_home():
    """Pick a HOME we can actually create. /data is the Fly volume; when it is
    absent (local dev) or not writable yet, fall back instead of raising --
    an unhandled error here killed the request socket and Fly showed a 502."""
    for cand in (HOME, '/var/lib/cursor-web', '/tmp/cursor-web'):
        try:
            os.makedirs(cand, exist_ok=True)
            if os.access(cand, os.W_OK):
                return cand
        except OSError:
            continue
    return '/tmp/cursor-web'


process = None
lock = threading.Lock()
token = secrets.token_urlsafe(32)

def start():
    global process
    with lock:
        if process and process.poll() is None: return True
        home = _writable_home()
        work = os.path.join(home, 'workspace')
        os.makedirs(work, exist_ok=True)
        if os.geteuid() == 0:
            try:
                user = pwd.getpwnam('cursorweb')
                for root, dirs, files in os.walk(home):
                    os.chown(root, user.pw_uid, user.pw_gid)
                    for f in dirs + files:
                        p = os.path.join(root, f)
                        if not os.path.islink(p): os.chown(p, user.pw_uid, user.pw_gid)
                os.chmod(home, 0o700)
            except KeyError:
                pass
        env = {'PATH': '/data/cursor-runtime/.local/bin:/root/.local/bin:'+os.environ.get('PATH','/usr/local/bin:/usr/bin:/bin'),
               'HOME': home, 'CURSOR_WEB_HOME': home, 'DEFAULT_CWD': work,
               'PORT': str(PORT), 'LINK_TOKEN': token, 'LANG': 'C.UTF-8',
               'CURSOR_BIN': os.environ.get('CURSOR_BIN','cursor-agent'),
               'AGENT_CLI_CREDENTIAL_STORE': 'file', 'NO_OPEN_BROWSER': '1'}
        script = os.path.join(os.path.dirname(__file__), 'cursor-web.py')
        cmd = ['python3', script]
        if os.geteuid() == 0:
            try:
                pwd.getpwnam('cursorweb')
                cmd = ['/usr/sbin/runuser','-u','cursorweb','--','/usr/bin/env','HOME='+home]+cmd
            except KeyError:
                pass
        with open('/tmp/cursor-web.log','ab') as log:
            process = subprocess.Popen(cmd, env=env, stdin=subprocess.DEVNULL,
                                       stdout=log, stderr=log, start_new_session=True)
        for _ in range(100):
            if process.poll() is not None: return False
            try:
                with socket.create_connection(('127.0.0.1',PORT),.1): return True
            except OSError: time.sleep(.1)
        return False

def stop():
    global process
    with lock:
        if process and process.poll() is None:
            try: os.killpg(os.getpgid(process.pid), signal.SIGTERM)
            except Exception:
                try: process.terminate()
                except Exception: pass
        process = None

def running():
    return process is not None and process.poll() is None

def proxy(h):
    if not running(): return h.send_error(503,'Cursor Web is stopped')
    u = urlsplit(h.path)
    if h.command == 'POST':
        origin = h.headers.get('Origin')
        if origin and (urlsplit(origin).netloc.lower()!=h.headers.get('Host','').lower() or urlsplit(origin).scheme not in ('http','https')): return h.send_error(403)
        try: n = int(h.headers.get('Content-Length','0'))
        except ValueError: return h.send_error(400)
        if n < 0 or n > 1024*1024: return h.send_error(413)
        body = h.rfile.read(n)
    else: body = None
    rest = u.path[len('/tool-cursor'):] or '/'
    target = '/'+token+rest+(('?' + u.query) if u.query else '')
    conn = http.client.HTTPConnection('127.0.0.1',PORT,timeout=300)
    try:
        conn.request(h.command,target,body=body,headers={'Content-Type':'application/json','Accept-Encoding':'identity'})
        resp = conn.getresponse()
        h.send_response(resp.status)
        ctype = resp.getheader('Content-Type','application/octet-stream')
        h.send_header('Content-Type',ctype); h.send_header('Cache-Control','no-store'); h.send_header('X-Content-Type-Options','nosniff')
        h.send_header('Referrer-Policy','no-referrer')
        if resp.getheader('Content-Length'): h.send_header('Content-Length',resp.getheader('Content-Length'))
        else: h.send_header('Connection','close'); h.close_connection=True
        h.end_headers()
        while True:
            chunk = resp.read1(65536)
            if not chunk: break
            h.wfile.write(chunk); h.wfile.flush()
    except (OSError,http.client.HTTPException):
        h.close_connection=True
    finally: conn.close()
