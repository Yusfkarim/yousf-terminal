"""Isolated, loopback-only FreeLLMAPI gateways for the five OpenCode slots."""
import http.client
import json
import os
import pwd
import re
import secrets
import socket
import sqlite3
import subprocess
import threading
import time
from urllib.parse import urlsplit

ROOT = os.environ.get('FREELLM_ROOT', '/opt/freellmapi')
DATA = os.environ.get('FREELLM_DATA', '/data/freellmapi')
NODE = os.environ.get('FREELLM_NODE', '/usr/local/bin/freellm-node')
PORT_BASE = int(os.environ.get('FREELLM_PORT_BASE', '13100'))
_processes = {}
_locks = {i: threading.Lock() for i in range(1, 6)}

def start(n):
    if n not in _locks: return False
    with _locks[n]:
        proc = _processes.get(n)
        if proc and proc.poll() is None: return True
        home = os.path.join(DATA, 'oc%d' % n)
        os.makedirs(home, mode=0o700, exist_ok=True)
        os.chmod(home, 0o700)
        keyfile = os.path.join(home, 'encryption.key')
        if not os.path.exists(keyfile):
            fd = os.open(keyfile, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'w') as f: f.write(secrets.token_hex(32))
        with open(keyfile) as f: key = f.read().strip()
        if not re.fullmatch('[a-f0-9]{64}', key): return False
        if os.geteuid() == 0:
            user = pwd.getpwnam('freellm%d' % n)
            os.chown(home, user.pw_uid, user.pw_gid)
            os.chown(keyfile, user.pw_uid, user.pw_gid)
        env = {'PATH': '/usr/local/bin:/usr/bin:/bin', 'HOME': home, 'LANG': 'C.UTF-8',
               'NODE_ENV': 'production', 'HOST': '127.0.0.1', 'PORT': str(PORT_BASE+n),
               'ENCRYPTION_KEY': key, 'FREEAPI_DB_PATH': os.path.join(home, 'freeapi.db'),
               'CLIENT_DIST': os.path.join(ROOT, 'client', 'dist-%d' % n)}
        cmd = [NODE, os.path.join(ROOT, 'server', 'dist', 'index.js')]
        if os.geteuid() == 0:
            cmd = ['/usr/sbin/runuser', '-u', 'freellm%d' % n, '--'] + cmd
        with open(os.path.join(home, 'service.log'), 'ab') as log:
            proc = subprocess.Popen(cmd, cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                                    stdout=log, stderr=log, start_new_session=True)
        _processes[n] = proc
        until = time.monotonic()+30
        while time.monotonic()<until and proc.poll() is None:
            try:
                with socket.create_connection(('127.0.0.1', PORT_BASE+n), .25): return True
            except OSError: time.sleep(.2)
        return False

def coding_candidate(model_id, name):
    """Conservative family heuristic, not a guarantee of model quality.

    Include known coding-oriented names or mainstream coding-capable families;
    exclude router aliases, safety filters, tiny / roleplay models. This check
    is only applied after the gateway advertises tool calling support.
    """
    text = (model_id + ' ' + name).lower()
    if any(x in text for x in ('router', 'auto', 'guard', 'safety', 'moderation', 'embedding', 'rerank', 'uncensored', 'roleplay')):
        return False
    if re.search(r'(?:^|[^0-9])(?:0[.]\d+|1|2|3|4)b(?:[^a-z0-9]|$)', text):
        return False
    return bool(re.search(r'coder|coding|poolside[-_/ ]+laguna|(?:^|[-_/ ])code(?:[-_/ ]|$)|codestral|devstral|deepseek|qwen|gpt[-_. ]?oss|gpt[-_. ]?[45]|nemotron|mistral|mixtral|glm[-_. ]?[45]|kimi|gemini|claude|dots3|llama[-_. ]?3[._-]?3', text))

def catalog_models(n, key):
    """Fetch enabled chat models, excluding synthetic router and Claude aliases."""
    conn = http.client.HTTPConnection('127.0.0.1', PORT_BASE+n, timeout=12)
    try:
        conn.request('GET', '/v1/models?available=true', headers={'Authorization': 'Bearer '+key, 'Accept': 'application/json'})
        resp = conn.getresponse()
        if resp.status != 200: raise ValueError('catalog unavailable')
        data = json.loads(resp.read(4*1024*1024))
        if not isinstance(data, dict) or not isinstance(data.get('data'), list): raise ValueError('bad catalog')
        models = {}
        for row in data['data']:
            if not isinstance(row, dict) or row.get('available') is not True: continue
            if row.get('execution_status') not in ('ready', 'exhausted'): continue
            mid = row.get('id')
            if not isinstance(mid,str) or not mid or len(mid)>300 or any(ord(c)<32 for c in mid): continue
            name = row.get('name')
            if not isinstance(name,str) or not name or len(name)>300: name=mid
            window = row.get('context_window') or row.get('context_length')
            if isinstance(window,bool) or not isinstance(window,(int,float)) or not (4096 <= window <= 2000000): window=32000
            params = row.get('supported_parameters')
            tools = isinstance(params,list) and 'tools' in params
            if not tools or not coding_candidate(mid, name): continue
            models[mid] = {'name': name, 'tool_call': tools, 'limit': {'context': int(window), 'output': 4096}}
        return models
    finally:
        conn.close()

def config(n):
    """Load this slot's model catalog, leaving user config and auth untouched."""
    if not start(n): return None
    db = os.path.join(DATA, 'oc%d' % n, 'freeapi.db')
    try:
        with sqlite3.connect('file:'+db+'?mode=ro', uri=True, timeout=5) as c:
            row = c.execute("select value from settings where key='unified_api_key'").fetchone()
        if not row or not row[0]: return None
        key = row[0]
        try:
            models = catalog_models(n, key)
        except (OSError, ValueError, http.client.HTTPException):
            # Discovery failure leaves other providers untouched.
            return None
        # Do not offer a generic router model; the user wants named coders.
        if not models: return None
        return {'provider': {'server-freellmapi': {'npm': '@ai-sdk/openai-compatible',
                'name': 'FreeLLMAPI (slot %d)' % n,
                'options': {'baseURL': 'http://127.0.0.1:%d/v1' % (PORT_BASE+n), 'apiKey': key},
                'models': models}}}
    except (OSError, sqlite3.Error): return None

def match(path):
    m = re.match(r'^/free([1-5])(?:/|$)', path)
    return int(m.group(1)) if m else None

def proxy(h, n):
    if not start(n): return h.send_error(503, 'FreeLLMAPI failed to start')
    u = urlsplit(h.path)
    prefix = '/free%d' % n
    if u.path == prefix:
        h.send_response(302); h.send_header('Location', prefix+'/'); h.send_header('Content-Length','0'); h.end_headers(); return
    origin = h.headers.get('Origin')
    if origin:
        o = urlsplit(origin)
        if o.scheme not in ('http','https') or o.netloc.lower() != h.headers.get('Host','').lower():
            return h.send_error(403)
    try: length = int(h.headers.get('Content-Length','0'))
    except ValueError: return h.send_error(400)
    if length < 0 or length > 26*1024*1024: return h.send_error(413)
    if h.headers.get('Transfer-Encoding'): return h.send_error(400)
    body = h.rfile.read(length) if length else None
    target = u.path[len(prefix):] or '/'
    if u.query: target += '?' + u.query
    headers = {'Host': '127.0.0.1:%d' % (PORT_BASE+n), 'Accept-Encoding': 'identity'}
    for name in ('Accept','Authorization','Content-Type','User-Agent','Range','If-None-Match','If-Modified-Since'):
        value = h.headers.get(name)
        if value is not None: headers[name] = value
    conn = http.client.HTTPConnection('127.0.0.1', PORT_BASE+n, timeout=300)
    try:
        conn.request(h.command, target, body=body, headers=headers)
        r = conn.getresponse(); h.send_response(r.status)
        for k,v in r.getheaders():
            if k.lower() not in ('connection','transfer-encoding','keep-alive','content-encoding','set-cookie','location'):
                h.send_header(k,v)
        h.send_header('Cache-Control','no-store')
        if not r.getheader('Content-Length'):
            h.send_header('Connection','close'); h.close_connection=True
        h.end_headers()
        if h.command != 'HEAD':
            while True:
                buf = r.read1(65536)
                if not buf: break
                h.wfile.write(buf); h.wfile.flush()
    except (OSError,http.client.HTTPException): h.close_connection=True
    finally: conn.close()
