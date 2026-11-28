"""DeepSeek Harness (dsh) as an on-demand web server behind the login gate.

dsh is DeepSeek's open agent runtime: `dsh web` serves a local UI. It needs
Node >= 24.9, which lives in /data/node24 on the volume, and the npm package is
installed under /data/dsh-npm/node_modules/@deepseek-ai/dsh.

Signing in to a DeepSeek *account* is the one part dsh cannot do from a remote
host on its own: `loginOrigin()` accepts only `http://127.0.0.1:<port>/` as the
callback origin, so the browser UI's own origin (https://yusf.fly.dev) is
rejected with `account: protocol`, and the authorization code is delivered by a
redirect to `http://127.0.0.1:3080/oauth/callback` -- an address that resolves
to the *visitor's* machine, where nothing listens. There is no polling
fallback: `run()` awaits that one callback hit.

So this module (a) rewrites `callbackOrigin` to the loopback origin dsh wants,
and (b) serves a small sign-in bridge at `/tool-deepseek/__signin` that hands
the visitor the authorize URL and then replays the callback URL they paste back
into dsh internally, which completes the PKCE exchange.
"""
import http.client, json, os, socket, subprocess, threading, time, uuid
from urllib.parse import urlparse, parse_qs, urlsplit

PORT = int(os.environ.get('DSH_PORT', '3080'))
HOME = os.environ.get('DSH_HOME_DIR', '/data/deepseek-harness')
LOG = os.path.join(HOME, 'logs', 'web.log')
STARTER = '/app/deepseek-start.sh'
BIN = '/usr/local/lib/node_modules/@deepseek-ai/dsh/lib/bin.js'
PKG_JSON = '/data/dsh-npm/node_modules/@deepseek-ai/dsh/package.json'
LOOPBACK_ORIGIN = 'http://127.0.0.1:%d' % PORT
CALLBACK_PATH = '/oauth/callback'
SIGNIN_PATH = '/__signin'
# Measured against DeepSeek's own API: `auth_init` with a public redirect_uri
# answers {"code":50005,"msg":"PAYLOAD_SCHEMA_MISMATCH"} -- only
# http://127.0.0.1:<port>/oauth/callback is accepted, so the loopback origin is
# the only one that can start an attempt. DSH_PUBLIC_ORIGIN stays available (and
# the loginOrigin patch below still honours it) in case that ever changes; it is
# deliberately empty by default so dsh behaves exactly as upstream.
PUBLIC_ORIGIN = (os.environ.get('DSH_PUBLIC_ORIGIN') or '').rstrip('/')
ACCOUNT_LIB = ('/data/dsh-npm/node_modules/@deepseek-ai/'
               'dsh-deepseek-account/lib/index.js')
# A real browser *inside* the container. DeepSeek only redirects to a loopback
# origin, so a browser that shares the container's loopback completes the whole
# sign-in by itself: its 127.0.0.1:3080 IS this dsh. It is shown to the visitor
# through noVNC, embedded in the bridge page.
BROWSER_DISPLAY = os.environ.get('DSH_BROWSER_DISPLAY', ':91')
BROWSER_RFB = int(os.environ.get('DSH_BROWSER_RFB', '5991'))
BROWSER_HTTP = int(os.environ.get('DSH_BROWSER_HTTP', '6091'))
BROWSER_CDP = int(os.environ.get('DSH_BROWSER_CDP', '9291'))
BROWSER_HOME = os.path.join(HOME, 'browser')
NOVNC_WEB = '/usr/share/novnc'
VNC_PREFIX = SIGNIN_PATH + '/vnc'
POOL_FILE = os.path.join(HOME, 'pool.json')
CRED_FILE = os.path.join(HOME, 'home', '.dsh', '.credentials.yaml')
GRANT_KEY = 'deepseek-account-platform/default'
DEVICE_KEY = 'deepseek-account-platform/device'
_pool_lock = threading.Lock()
_pool_thread = None
_POOL_HOST = ''
_browser_lock = threading.Lock()
_browser_procs = []
PATCH_MARK = 'yusf-launcher: accept the public HTTPS origin'

process = None
lock = threading.Lock()
_cookies = {}            # host -> (set-cookie header, minted monotonic)
_delivery = {}           # attempt id -> last delivery report


def running():
    with lock:
        if process and process.poll() is None:
            return True
        # adopt an orphan left by an app restart
        try:
            port_free = False
            with socket.create_connection(('127.0.0.1', PORT), timeout=.4):
                pass
        except OSError:
            port_free = True
        return not port_free


def _wait_ready(seconds=120):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        try:
            with socket.create_connection(('127.0.0.1', PORT), timeout=.4):
                return True
        except OSError:
            time.sleep(.4)
    return False


_LOGIN_ORIGIN_ANCHOR = 'function loginOrigin(value) {\n\tlet url;'
_LOGIN_ORIGIN_PATCH = (
    'function loginOrigin(value) {\n'
    '\t/* ' + PATCH_MARK + ' */\n'
    '\ttry {\n'
    '\t\tconst _pu = new URL(value);\n'
    '\t\tconst _allow = String(process.env.DSH_PUBLIC_ORIGIN || "")\n'
    '\t\t\t.split(",").map(function (s) { return s.trim(); }).filter(Boolean);\n'
    '\t\tif (_pu.protocol === "https:" && !_pu.username && !_pu.password &&\n'
    '\t\t\t\t!_pu.search && !_pu.hash && _allow.indexOf(_pu.origin) !== -1)\n'
    '\t\t\treturn _pu.origin;\n'
    '\t} catch {}\n'
    '\t/* end yusf-launcher */\n'
    '\tlet url;')


def ensure_origin_patch():
    """Teach dsh's `loginOrigin()` our public origin.

    Upstream accepts only `http://127.0.0.1:<port>/`, which makes a remote
    sign-in impossible: the browser UI sends `location.origin` and dsh answers
    `account: protocol`. The patch is applied in place on the volume, is
    idempotent, keeps a `.pre-yusf` backup, and only ever *adds* an allow-listed
    HTTPS origin -- the loopback rule is untouched."""
    try:
        with open(ACCOUNT_LIB, 'r', encoding='utf-8') as fh:
            src = fh.read()
    except OSError:
        return False
    if PATCH_MARK in src:
        return True
    if src.count(_LOGIN_ORIGIN_ANCHOR) != 1:
        return False
    try:
        with open(ACCOUNT_LIB + '.pre-yusf', 'w', encoding='utf-8') as fh:
            fh.write(src)
        patched = src.replace(_LOGIN_ORIGIN_ANCHOR, _LOGIN_ORIGIN_PATCH, 1)
        with open(ACCOUNT_LIB, 'w', encoding='utf-8') as fh:
            fh.write(patched)
        return PATCH_MARK in patched
    except OSError:
        return False


def start():
    """Boot `dsh web` on 127.0.0.1:PORT. Returns once the port answers."""
    global process
    if running():
        return True
    with lock:
        try:
            os.makedirs(os.path.join(HOME, 'logs'), exist_ok=True)
        except OSError:
            return False
        cmd = (['bash', STARTER] if os.path.exists(STARTER)
               else ['/data/node24/bin/node', BIN, 'web', '--port', str(PORT),
                     '--host', '127.0.0.1', '--no-open'])
        env = dict(os.environ)
        env['PATH'] = '/data/node24/bin:' + env.get('PATH', '')
        env['HOME'] = os.path.join(HOME, 'home')
        # read by the loginOrigin patch above
        env['DSH_PUBLIC_ORIGIN'] = PUBLIC_ORIGIN
        cred_ensure_version()          # a version-less document bricks boot
        ensure_origin_patch()
        try:
            with open(LOG, 'ab') as log:
                process = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log,
                                           stderr=log, start_new_session=True, env=env)
        except OSError:
            return False
    return _wait_ready()


def stop():
    global process
    with lock:
        if process and process.poll() is None:
            try:
                os.killpg(os.getpgid(process.pid), 15)
            except (ProcessLookupError, OSError):
                pass
            try:
                process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(os.getpgid(process.pid), 9)
                except (ProcessLookupError, OSError):
                    pass
        process = None
    subprocess.run(['pkill', '-f', 'dsh/lib/bin.js'], check=False,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(20):
        try:
            with socket.create_connection(('127.0.0.1', PORT), timeout=.3):
                time.sleep(.3)
        except OSError:
            break
    _cookies.clear()


def launch_token():
    """The one-shot token dsh prints at boot; it must be traded for a cookie."""
    for log in (LOG, os.path.join(HOME, 'logs', 'w2.log'), os.path.join(HOME, 'logs', 'w3.log')):
        try:
            with open(log, 'r', errors='replace') as fh:
                text = fh.read()
        except OSError:
            continue
        i = text.rfind('token=')
        if i > 0:
            tok = text[i + 6:].split()[0].strip()
            if tok:
                return tok
    return ''


def _cookie_for(host, token):
    """Trade the launch token for dsh's signed cookie, in *our* authority.

    dsh binds the cookie to the Host it sees. The browser reaches it through the
    dashboard, so the exchange must be done with the public Host header and the
    resulting Set-Cookie handed back to the browser."""
    if not token:
        return ''
    for _attempt in range(3):
        try:
            c = http.client.HTTPConnection('127.0.0.1', PORT, timeout=15)
            c.request('GET', '/?token=' + token, headers={'Host': host})
            r = c.getresponse()
            sc = ''
            for k, v in r.getheaders():
                if k.lower() == 'set-cookie' and 'dsh-auth' in v:
                    sc = v.split(';')[0].strip()
            r.read()
            c.close()
            if sc:
                return sc
        except (OSError, http.client.HTTPException):
            pass
        time.sleep(.5)
    return ''


def session_cookie(host, force=False):
    """Cached dsh session cookie for `host`.

    Minting one per proxied request cost an extra round trip on every asset and
    every RPC call; the cookie is valid for 30 days, so keep it and re-mint only
    when dsh actually rejects it."""
    hit = _cookies.get(host)
    now = time.monotonic()
    if hit and not force and now - hit[1] < 3600:
        return hit[0]
    sc = _cookie_for(host, launch_token())
    if sc:
        _cookies[host] = (sc, now)
        return sc
    return hit[0] if hit else ''


def restart():
    """Bounce dsh so it prints a fresh launch token.

    Never call this from the request path: a restart throws away every signed
    cookie *and* any in-flight sign-in attempt (its PKCE verifier lives in
    memory), which is how the proxy used to spin -- each 401 restarted dsh, the
    restart invalidated the cookies, and the next request 401'd again."""
    stop()
    time.sleep(1)
    return start()


# --------------------------------------------------------------------------
# dsh RPC (the /api channel: POST /api/<service>/<method>, JSON envelope)
# --------------------------------------------------------------------------

def _dsh_version():
    try:
        with open(PKG_JSON, 'r', errors='replace') as fh:
            return json.load(fh).get('version') or 'web'
    except (OSError, ValueError):
        return 'web'


def rpc(host, endpoint, args=None, timeout=30):
    """Call one dsh endpoint server-side. Returns (ok, value_or_error)."""
    body = json.dumps({
        'type': 'client-request',
        'rpcId': str(uuid.uuid4()),
        'method': endpoint,
        'payload': {'args': args if isinstance(args, dict) else {}},
    }).encode()
    cookie = session_cookie(host)
    try:
        c = http.client.HTTPConnection('127.0.0.1', PORT, timeout=timeout)
        c.request('POST', '/api/' + endpoint, body=body, headers={
            'Host': host, 'Content-Type': 'application/json',
            'Content-Length': str(len(body)),
            'Cookie': cookie, 'Accept': 'application/json',
        })
        r = c.getresponse()
        raw = r.read()
        c.close()
    except (OSError, http.client.HTTPException) as e:
        return False, {'code': 'proxy/unreachable', 'message': str(e)}
    if r.status != 200:
        return False, {'code': 'proxy/http-%d' % r.status,
                       'message': raw[:200].decode('utf-8', 'replace')}
    try:
        env = json.loads(raw.decode('utf-8', 'replace'))
    except ValueError:
        return False, {'code': 'proxy/bad-json', 'message': raw[:200].decode('utf-8', 'replace')}
    res = env.get('result') or {}
    if res.get('ok') is True:
        return True, res.get('value')
    return False, res.get('error') or {'code': 'gateway/unknown', 'message': 'no result'}


def account_state(host):
    ok, val = rpc(host, 'account/getState')
    return val if ok else {'status': 'unknown', 'attempt': None,
                           'links': {}, 'error': val}


def start_signin(host):
    """Start a *fresh* sign-in attempt and return it.

    `account/startSignIn` joins an already-running attempt, which is how a
    visitor ends up approving a link whose PKCE challenge belongs to a dead
    attempt -- the platform then answers `biz_code 1 / INVALID_CODE`. Cancelling
    first guarantees the authorize URL we hand out is the live one."""
    state = account_state(host)
    attempt = state.get('attempt') or {}
    if attempt.get('phase') in ('initializing', 'waiting-browser',
                                'exchanging', 'committing'):
        rpc(host, 'account/cancelSignIn', {}, timeout=20)
        for _ in range(10):
            time.sleep(.4)
            left = (account_state(host).get('attempt') or {}).get('phase')
            if left not in ('initializing', 'waiting-browser',
                            'exchanging', 'committing'):
                break
    args = {
        'client': {'version': _dsh_version(), 'locale': 'en',
                   'timezoneOffsetSeconds': -time.timezone if not time.daylight else -time.altzone},
        'callbackOrigin': PUBLIC_ORIGIN or LOOPBACK_ORIGIN,
        'loginSource': 'web',
    }
    return rpc(host, 'account/startSignIn', args, timeout=45)


def deliver_callback(host, url):
    """Replay a pasted `http://127.0.0.1:3080/oauth/callback?state=..&code=..`.

    dsh holds the callback response open until the PKCE exchange finishes and
    then answers 302 (authorized), 200 with an HTML failure page, 400 (state or
    code shape rejected) or 410 (attempt gone). Waiting for it synchronously is
    what lets the bridge tell the visitor *why* it failed instead of showing a
    phase that never changes."""
    try:
        q = urlsplit(url).query or ''
    except ValueError:
        q = ''
    if not q and 'code=' in url:
        q = url.split('?', 1)[1] if '?' in url else url
    params = parse_qs(q, keep_blank_values=True)
    code = (params.get('code') or [''])[0]
    state = (params.get('state') or [''])[0]
    if not code or not state:
        return {'ok': False, 'error': 'پێویستە ناونیشانەکە هەردوو پارامیتەری code و state لەخۆبگرێت.'}
    target = '%s?state=%s&code=%s' % (CALLBACK_PATH, state, code)

    VERDICT = {
        302: ('ok', 'لۆگین تەواو بوو ✓ — ئێستا /tool-deepseek/ بکەرەوە.'),
        200: ('bad', 'platform کۆدەکەی ڕەتکردەوە (INVALID_CODE): بەسەرچووە یان '
                     'هی هەوڵێکی کۆن بوو. هەنگاوی ١ دووبارە بکە و لینکە نوێکە بەکاربهێنە.'),
        400: ('bad', 'state/code ناگونجێت لەگەڵ هەوڵە چالاکەکە — ئەم لینکە هی هەوڵێکی '
                     'کۆنە. هەنگاوی ١ دووبارە بکە و هەر لینکە نوێکە بکەرەوە.'),
        410: ('bad', 'هەوڵەکە پێشتر تەواو بووە یان بەسەرچووە — هەوڵێکی نوێ دەست پێ بکە.'),
        204: ('wait', 'dsh وەڵامی دایەوە بەڵام هێشتا تەواو نەبووە — دۆخەکە دەخوێندرێتەوە.'),
    }
    report = {'started_at': time.time(), 'status': None, 'target': target}
    _delivery['last'] = report
    try:
        c = http.client.HTTPConnection('127.0.0.1', PORT, timeout=120)
        c.request('GET', target, headers={'Host': host,
                                          'Cookie': session_cookie(host)})
        r = c.getresponse()
        report['status'] = r.status
        report['location'] = r.getheader('location') or ''
        report['body'] = r.read(400).decode('utf-8', 'replace')[:160]
        c.close()
    except (OSError, http.client.HTTPException) as e:
        report['status'] = 0
        report['error'] = str(e)
    report['finished_at'] = time.time()
    kind, text = VERDICT.get(report['status'],
                             ('bad', 'dsh وەڵامی نەدایەوە (کۆد: %s)' % report['status']))
    after = account_state(host)
    if after.get('status') in ('credential-stored', 'signed-in'):
        kind, text = 'ok', 'لۆگین تەواو بوو ✓ — ئێستا /tool-deepseek/ بکەرەوە.'
    report['verdict'] = kind
    report['text'] = text
    return {'ok': kind != 'bad', 'delivered': True, 'verdict': kind, 'text': text,
            'status': report['status'], 'state_prefix': state[:6] + '…',
            'account_status': after.get('status')}


def last_delivery():
    return _delivery.get('last') or {}


def _rewrite_callback_origin(body):
    """Point the browser UI's own sign-in at the loopback origin.

    Upstream `loginOrigin()` rejects anything but http://127.0.0.1:<port>/ with
    `account: protocol`; with the patch above it also accepts PUBLIC_ORIGIN, so
    the redirect lands on this launcher instead of the visitor's machine."""
    try:
        env = json.loads(body.decode('utf-8'))
        args = (env.get('payload') or {}).get('args')
        if isinstance(args, dict) and 'callbackOrigin' in args:
            args['callbackOrigin'] = PUBLIC_ORIGIN or LOOPBACK_ORIGIN
            return json.dumps(env).encode('utf-8')
    except (ValueError, UnicodeDecodeError, AttributeError):
        pass
    return body


# --------------------------------------------------------------------------
# sign-in bridge page
# --------------------------------------------------------------------------

SIGNIN_PAGE = """<!doctype html>
<html lang="ckb" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>DeepSeek · لۆگین</title>
<style>
:root{color-scheme:dark;--bg:#08080a;--panel:#101015;--line:#1f1f28;--ink:#f2f2f6;
 --dim:#9a9aa6;--acc:#4fd1c5;--acc2:#0ea5e9;--ok:#34d399;--warn:#fbbf24;--bad:#f87171;--r:16px}
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
body{margin:0;min-height:100vh;color:var(--ink);padding:18px 12px 60px;
 font-family:"Noto Naskh Arabic","Noto Kufi Arabic",ui-sans-serif,system-ui,sans-serif;
 background:radial-gradient(900px 500px at 88% -10%,rgba(79,209,197,.13),transparent 60%),
            radial-gradient(760px 440px at 4% -6%,rgba(14,165,233,.10),transparent 62%),var(--bg)}
.wrap{max-width:720px;margin:0 auto}
a.back{display:inline-block;color:var(--dim);text-decoration:none;font-size:12.5px;margin-bottom:12px}
h1{font-size:clamp(19px,5.2vw,24px);margin:0 0 4px}
.sub{color:var(--dim);font-size:12.6px;line-height:2;margin:0 0 14px}
.tabs{display:flex;gap:7px;background:var(--panel);border:1px solid var(--line);
 border-radius:14px;padding:6px;margin-bottom:12px;position:sticky;top:8px;z-index:5}
.tab{flex:1;font:inherit;font-size:12.6px;font-weight:600;border:0;border-radius:10px;
 padding:9px 6px;background:transparent;color:var(--dim);cursor:pointer}
.tab.on{background:linear-gradient(135deg,var(--acc),var(--acc2));color:#04121a}
.pane{display:none;background:var(--panel);border:1px solid var(--line);border-radius:var(--r);padding:15px}
.pane.on{display:block}
#plive{display:block;margin-top:12px}
.prow{display:flex;gap:8px;align-items:center;padding:8px 2px;
  border-bottom:1px solid var(--line);flex-wrap:wrap}
.prow .plab{flex:1;font-size:13px;min-width:140px}
.prow button{padding:7px 10px;font-size:12px}
.chk{display:flex;gap:8px;align-items:center;font-size:13px;font-weight:600}
h2{font-size:14.5px;margin:0 0 10px}
button{font:inherit;border:0;border-radius:12px;padding:11px 15px;cursor:pointer;font-size:13.4px;font-weight:600}
.pri{background:linear-gradient(135deg,var(--acc),var(--acc2));color:#04121a;width:100%}
.gho{background:rgba(255,255,255,.05);border:1px solid var(--line);color:var(--ink)}
textarea{width:100%;font:inherit;font-size:12.6px;color:var(--ink);background:#0b0b0f;
 border:1px solid var(--line);border-radius:12px;padding:11px;direction:ltr;text-align:left;
 min-height:74px;resize:vertical;word-break:break-all}
.row{display:flex;gap:8px;flex-wrap:wrap;margin-top:9px}
.st{display:flex;align-items:center;gap:9px;font-size:12.8px;padding:10px 12px;border-radius:12px;
 background:#0b0b0f;border:1px solid var(--line);margin-bottom:9px;word-break:break-word;line-height:1.9}
.dot{width:9px;height:9px;border-radius:50%;flex:none;background:#45454f}
.dot.ok{background:var(--ok);box-shadow:0 0 9px rgba(52,211,153,.8)}
.dot.wait{background:var(--warn);box-shadow:0 0 9px rgba(251,191,36,.7)}
.dot.bad{background:var(--bad);box-shadow:0 0 9px rgba(248,113,113,.7)}
code{direction:ltr;display:inline-block;background:#0b0b0f;border:1px solid var(--line);border-radius:8px;
 padding:2px 7px;font-size:11.6px;color:var(--acc);word-break:break-all}
ol{margin:6px 0 0;padding-inline-start:19px;color:var(--dim);font-size:12.5px;line-height:2.1}
.msg{font-size:12.8px;margin-top:9px;min-height:19px;line-height:1.95}
.msg.ok{color:var(--ok)}.msg.bad{color:var(--bad)}.msg.wait{color:var(--warn)}
.hide{display:none}
.hint{color:var(--dim);font-size:11.8px;line-height:2;margin:8px 0 0}
.big{font-size:15px;font-weight:700;color:var(--ink)}
.cdown{font-variant-numeric:tabular-nums;color:var(--warn);font-weight:700}
.note{border-right:3px solid var(--acc2);background:#0b0b0f;border-radius:10px;padding:10px 12px;
 font-size:11.9px;color:var(--dim);line-height:2;margin-top:10px}
</style>
</head>
<body>
<div class="wrap">
<a class="back" href="/tool-deepseek/">→ گەڕانەوە بۆ DeepSeek Harness</a>
<h1>لۆگینی هەژماری DeepSeek</h1>
<p class="sub">هەموو هەنگاوەکان لە <b>یەک پەڕەدا</b> بە تاب بەڕێوە دەچن. تەنها پەسەندکردنی
DeepSeek لە پەنجەرەیەکی بچووکدا دەکرێتەوە و خۆکارانە دەگەڕێتەوە — چونکە لاپەڕەکەی ئەوان
لە پشت <code>WAF challenge</code>ـەوەیە و ناهێڵێت لە ناو پەڕەیەکدا بنیشێت
(<code>x-amzn-waf-action: challenge</code>)، هەروەها ناونیشانی گەڕانەوەی پەبڵیک ڕەت دەکاتەوە
(<code>code 50005 PAYLOAD_SCHEMA_MISMATCH</code>).</p>

<div class="tabs">
  <button class="tab on" data-t="1" id="tb1">١ · دەستپێکردن</button>
  <button class="tab" data-t="2" id="tb2">٢ · پەسەندکردن</button>
  <button class="tab" data-t="3" id="tb3">٣ · کۆد</button>
  <button class="tab" data-t="4" id="tb4">٤ · پوولی ئەکاونت</button>
</div>

<section class="pane on" id="p1">
  <h2>هەوڵێکی نوێ دروست بکە</h2>
  <div class="st"><span class="dot" id="d1"></span><span id="s1">پشکنینی دۆخ…</span></div>
  <button class="pri" id="b1">دەستپێکردنی لۆگین</button>
  <p class="hint">هەر جارێک لێی بدەیت هەوڵێکی <b>تازە</b> دروست دەبێت و هەوڵە کۆنەکە هەڵدەوەشێتەوە،
  بۆیە لینکەکە هەمیشە ئەوەی چالاکە. هەوڵەکە ١٠ خولەک تەمەنی هەیە.</p>
  <div class="msg" id="m1"></div>
</section>

<section class="pane" id="p2">
  <h2>پەسەندکردن — لە <b>براوزەری ناو سێرڤەرەکە</b>دا</h2>
  <div class="st"><span class="dot" id="d2"></span><span id="s2">سەرەتا هەنگاوی ١ بکە</span></div>
  <button class="pri" id="b4">🖥 کردنەوەی براوزەری سێرڤەرەکە لەم پەڕەیەدا</button>
  <div class="row"><button class="gho" id="vncfull" style="flex:1;display:none">کردنەوەی بینەرەکە لە تابی تەواودا</button></div>
  <div class="row" id="vncbar" style="display:none"><span class="dot" id="d5"></span>
    <span id="s5" style="flex:1;font-size:13px"></span>
    <button class="gho" id="b5">🔄 هەوڵی نوێ</button></div>
  <iframe id="vncframe" class="hide" title="براوزەری سێرڤەر"
    style="width:100%;height:66vh;border:1px solid var(--line);border-radius:12px;background:#000;margin-top:9px"></iframe>
  <div class="note">بۆچی ئەمە کار دەکات: ئەو براوزەرە <b>لەناو هەمان کانتەینەر</b>ـە، بۆیە
  <code>127.0.0.1:3080</code> بۆ ئەو = هەمان dshـە — دوای <b>Log in</b> گەڕانەوەکە خۆکار
  تەواو دەبێت و هیچ کۆپیکردنێک پێویست نییە. یەکەم جار وشەی نهێنی خۆت لەو براوزەرەدا بنووسە؛
  دانیشتنەکە لەسەر volume پاشەکەوت دەکرێت، بۆیە جارانی داهاتوو تەنها یەک کلیکە.
  مۆبایل: پەنجە بۆ کلیک، دوو پەنجە بۆ zoom.</div>
  <h2 style="margin-top:14px">یاخود: پەنجەرەیەکی بچووکی کرووم</h2>
  <button class="gho" id="b2" style="width:100%" disabled>کردنەوەی پەنجەرەی لۆگین</button>
  <div class="row"><button class="gho" id="copy" style="flex:1">کۆپیکردنی لینک</button>
    <button class="gho" id="cancel">هەڵوەشاندنەوە</button></div>
  <p class="hint">لینک: <code id="authurl">—</code></p>
  <ol>
    <li>پەنجەرەکە دەکرێتەوە؛ بچۆرە ژوورەوە و <b>Authorize</b> لێ بدە.</li>
    <li>پەنجەرەکە دەچێتە <code>http://127.0.0.1:3080/oauth/callback?…</code> و
        «This site can't be reached» پیشان دەدات — چاوەڕوانکراوە.</li>
    <li>دایبخە؛ ئەم پەڕەیە خۆکارانە دەچێتە تابی <b>٣ · کۆد</b> و دەیبەستەوە.</li>
  </ol>
  <div class="note">ئەگەر پەنجەرەکە نەکرایەوە (popup blocker)، لینکەکە کۆپی بکە و لە تابێکی نوێ بیکەرەوە.</div>
  <div class="msg" id="m2"></div>
</section>

<section class="pane" id="p3">
  <h2>کۆدەکە لێرە بخە — نەک لە چات</h2>
  <textarea id="cb" placeholder="http://127.0.0.1:3080/oauth/callback?state=...&code=..."></textarea>
  <p class="hint">لە پەنجەرەی «can't be reached»ـەکە: <code>Ctrl+L</code> پاشان <code>Ctrl+C</code>
  (لە مۆبایلدا ناونیشانەکە هەڵبژێرە و کۆپی بکە).</p>
  <div class="row"><button class="pri" id="b3" style="flex:1">تەواوکردنی لۆگین</button></div>
  <div class="st hide" id="deliv"><span class="dot wait"></span><span id="delivtxt"></span></div>
  <div class="msg" id="m3"></div>
  <div class="note">کۆدەکە <b>تاکە-بەکارهێنان</b>ـە و نزیکەی <b>١ خولەک</b> تەمەنی هەیە:
  خێرا بیخە. ئەگەر دواکەوت platform دەڵێت <code>INVALID_CODE</code> و دەبێت هەنگاوی ١ دووبارە بکەیت.</div>
</section>

<section class="pane" id="p4">
  <h2>پوولی ئەکاونتەکان — سنور تەواو بوو، بچۆ بۆ دواتر</h2>
  <label class="chk"><input type="checkbox" id="pauto" checked>
    گەڕانی خۆکار: کاتێک هەموو جزدانەکانی ئەکاونتی چالاک ٠ بوون،
    خۆکارانە بگەڕێ بۆ ئەکاونتی دواتر (بێ وەستانی چات)</label>
  <div id="plist" style="margin:10px 0"></div>
  <div class="row"><button class="pri" id="b6">+ ئەکاونتی نوێ بۆ پوول</button>
    <button class="gho" id="b7">نوێکردنەوە</button></div>
  <div class="msg" id="m4"></div>
  <div class="st"><span class="dot" id="d6"></span><span id="s6">—</span></div>
  <p class="hint">هەر ئەکاونتێک بە سەرکەوتوویی لۆگین بکات خۆکار زیاد دەبێت بۆ پوولەکە.
  گەڕانەکە تەنها گرانتی هەژمار دەگۆڕێت — مێژووی چات و دانیشتنەکە دەمێنێتەوە؛
  باڵانس لە ڕێی <code>account/getBalance</code> پێوانە دەکرێت (USD + جزدانی بۆنەس).</p>
</section>

<section class="pane" id="plive">
  <h2>دۆخی زیندوو</h2>
  <div class="st"><span class="dot" id="d4"></span><span id="s4">—</span></div>
  <p class="hint">کاتی ماوە: <span class="cdown" id="cd">—</span> · هەموو ١.٥ چرکەیەک نوێ دەبێتەوە.
  کلیلەکە و مۆدێلەکان سەربەخۆ لە لۆگینی هەژمار کار دەکەن (<code>DEEPSEEK_API_KEY</code>) —
  لۆگینی هەژمار تەنها باڵانس و کۆتا و ئاگادارییەکان زیاد دەکات.</p>
</section>
</div>

<script>
const $=id=>document.getElementById(id);
const PH={initializing:['wait','هەوڵەکە دروست دەبێت…'],
 'waiting-browser':['wait','چاوەڕوانی پەسەندکردنە — تابی ٢'],
 exchanging:['wait','کۆدەکە گەیشتووە، دەگۆڕدرێت بە تۆکن…'],
 committing:['wait','تۆکنەکە پاشەکەوت دەکرێت…'],
 succeeded:['ok','لۆگین سەرکەوتوو بوو ✓'],
 failed:['bad','هەوڵەکە شکستی هێنا'],
 cancelled:['bad','هەڵوەشێنرایەوە'],
 expired:['bad','بەسەرچوو — هەنگاوی ١ دووبارە بکە']};
let busy=false,pop=null,deadline=0,signed=false,redir=false,signedAtLoad=null;
function tab(n){
  for(const k of ['1','2','3','4']){
    $('tb'+k).classList.toggle('on',k===String(n));
    $('p'+k).classList.toggle('on',k===String(n));
  }
}
document.querySelectorAll('.tab').forEach(b=>b.onclick=()=>tab(b.dataset.t));
async function api(op,extra){
  const r=await fetch('/tool-deepseek/__signin/api',{method:'POST',
    headers:{'content-type':'application/json'},
    body:JSON.stringify(Object.assign({op},extra||{}))});
  return r.json();
}
function setSt(id,cls,txt){$(id).className='dot'+(cls?' '+cls:'');$(id.replace('d','s')).textContent=txt;}
function msg(id,cls,txt){const m=$(id);m.className='msg'+(cls?' '+cls:'');m.textContent=txt||'';}
async function refresh(){
  let j;try{j=await api('state');}catch(e){return;}
  const v=j.state||{};const at=v.attempt||null;
  signed=(v.status==='credential-stored'||v.status==='signed-in');
  const ph=at?at.phase:null;
  deadline=at&&at.expiresAt?at.expiresAt:0;
  setSt('d1',signed?'ok':(at?'wait':''),
    signed?'هەژمار لۆگین کراوە ✓':(at?('هەوڵێک چالاکە: '+ph):'هیچ هەوڵێک نییە — دوگمەکە لێ بدە'));
  setSt('d2',signed?'ok':(ph==='waiting-browser'?'wait':''),
    signed?'تەواوە ✓':(at&&at.authorizeUrl?'ئامادەیە — پەنجەرەکە بکەرەوە':'سەرەتا هەنگاوی ١ بکە'));
  setSt('d4',signed?'ok':(ph==='failed'||ph==='expired'?'bad':(at?'wait':'')),
    signed?'لۆگین تەواوە ✓ — بگەڕێوە بۆ Harness'
         :(ph?('قۆناغ: '+ph+(at.errorCode?(' · هەڵە: '+at.errorCode):'')):'هیچ هەوڵێک نییە'));
  if(at&&at.authorizeUrl){
    $('authurl').textContent=at.authorizeUrl;$('b2').disabled=false;
  }else{$('b2').disabled=true;}
  if(signedAtLoad===null){
    signedAtLoad=signed;
    if(signed){msg('m1','ok','هەژمارەکە هێشتا چالاکە ✓ — پێویست بە لۆگین ناکات. '
      +'بۆ چات بچۆ بۆ Harness؛ بۆ ئەکاونتێکی تر تابی ٢ یان ٤ بەکاربهێنە.');}
  }
  if(signed&&!signedAtLoad&&!redir){
    redir=true;
    if(bpoll){clearInterval(bpoll);bpoll=null;}
    msg('m1','ok','سەرکەوتوو! دەچیتەوە بۆ Harness…');
    setTimeout(()=>{location.href='/tool-deepseek/';},1600);
  }
  if(j.delivery&&j.delivery.status!=null){
    $('deliv').classList.remove('hide');
    const k=j.delivery.verdict==='ok'?'ok':(j.delivery.verdict==='wait'?'wait':'bad');
    $('deliv').firstElementChild.className='dot '+k;
    $('delivtxt').textContent='وەڵامی dsh: HTTP '+j.delivery.status+' — '+(j.delivery.text||'');
  }
}
function watchPopup(){
  if(!pop)return;
  const t=setInterval(()=>{
    if(!pop||pop.closed){clearInterval(t);pop=null;
      if(!signed){tab(3);$('cb').focus();
        msg('m3','wait','پەنجەرەکە داخرا — ئێستا ناونیشانەکە لە خانەکە بخە (خێرا، کۆدەکە ١ خولەک تەمەنی هەیە).');}
    }
  },700);
}
$('b1').onclick=async()=>{
  if(busy)return;busy=true;msg('m1','wait','هەوڵێکی نوێ دروست دەکرێت…');
  const j=await api('start');busy=false;
  if(j.ok){msg('m1','ok','هەوڵی نوێ ئامادەیە — بچۆ بۆ تابی ٢.');tab(2);}
  else msg('m1','bad','شکست: '+((j.error&&(j.error.message||j.error.code))||'هەڵەی نادیار'));
  refresh();
};
async function openServerBrowser(){
  if(busy)return;busy=true;msg('m2','wait','براوزەری سێرڤەرەکە ئامادە دەکرێت… (یەکەم جار چەند چرکەیەک)');
  const j=await api('browser');busy=false;
  if(!j.ok){msg('m2','bad','براوزەرەکە هەڵنەسا: '+(j.reason||'هەڵەی نادیار'));return;}
  msg('m2','ok','براوزەری سێرڤەرەکە ئامادەیە — لاپەڕەی DeepSeek لە خوارەوەیە.');
  $('vncframe').classList.remove('hide');
  $('vncframe').src=j.vnc;
  $('vncfull').style.display='block';
  $('vncfull').dataset.u=j.vnc;
  watchBrowser();
}
$('b4').onclick=openServerBrowser;
$('b5').onclick=openServerBrowser;
$('vncfull').onclick=()=>{const u=$('vncfull').dataset.u; if(u)window.open(u,'_blank');};
let bpoll=null;
const LIVE=['waiting-browser','initializing','exchanging','committing'];
function watchBrowser(){
  if(bpoll)clearInterval(bpoll);
  bpoll=setInterval(async()=>{
    let j;try{j=await api('browser-state');}catch(e){return;}
    if(!j||!j.ok)return;
    if(!j.running){
      setSt('d5','bad','براوزەری سێرڤەرەکە وەستاوە — دوگمی سەرەوە لێ بدە بۆ هەڵساندنەوە');
      setSt('d2','bad','بینەرەکە پەیوەست نابێت؛ سێرڤەر براوزەری نییە');
      const f=$('vncframe');if(f&&!f.classList.contains('hide')){f.classList.add('hide');f.src='';}
      return;}
    const pg=(j.pages||[])[0];
    const u=pg?(pg.url||''):'';
    const t=pg?((pg.title||'').slice(0,48)):'';
    $('vncbar').style.display='flex';
    if(j.account_status==='signed-in'||j.phase==='succeeded'){
      setSt('d5','ok','تەواو بوو — هەژمارەکە چووەتە ژوورەوە ✅');
      setSt('d2','ok','تەواو بوو ✅');
      clearInterval(bpoll);bpoll=null;tab(0);refresh();poolRefresh();return;}
    const left=deadline?Math.max(0,Math.round((deadline-Date.now())/1000)):0;
    if(LIVE.indexOf(j.phase)<0||left<=0){
      setSt('d5','bad','هەوڵەکە مردووە — «🔄 هەوڵی نوێ» لێ بدە');
      setSt('d2','bad','پەڕەی ناو بینەرەکە کۆنە؛ 🔄 لێ بدە');
      msg('m2','bad','هەوڵی لۆگین تەنها ١٠ خولەک تەمەنی هەیە و بەسەرچوو. '
                    +'دوگمی «🔄 هەوڵی نوێ» هەوڵێکی تازە دروست دەکات و بینەرەکە پێی نوێ دەکاتەوە.');
      return;}
    const mm=Math.floor(left/60)+':'+String(left%60).padStart(2,'0');
    let txt;
    if(u.indexOf('/sign_in')>=0){setSt('d5','wait',
      'ماوە '+mm+' — لاپەڕەی چوونەژوورەوەی DeepSeek: ئیمەیڵ و وشەی نهێنی بنووسە (تەنها یەک جار)');}
    else if(u.indexOf('/dsh/authorize')>=0){setSt('d5','ok',
      'ماوە '+mm+' — لاپەڕەی پەسەندکردنە: Log in لێ بدە');}
    else if(u.indexOf('/oauth/callback')>=0){setSt('d5','ok',
      'کۆدەکە گەڕایەوە — چاوەڕوانی بەستنەوە…');}
    else {setSt('d5','wait','ماوە '+mm+' — '+t);}
    txt=$('s5').textContent;setSt('d2',u.indexOf('/sign_in')>=0?'wait':'ok',txt);
  },3000);
}
function esc(t){return (t||'').replace(/[<>&]/g,
  c=>({'<':'&lt;','>':'&gt;','&':'&amp;'}[c]));}
async function poolRefresh(){
  let j;try{j=await api('pool-list');}catch(e){return;}
  if(!j||!j.ok)return;
  $('pauto').checked=!!j.auto;
  const L=j.entries||[];
  $('plist').innerHTML=L.map(e=>{
    const cls=e.id===j.activeId?'ok':(e.status==='exhausted'?'bad':'wait');
    const bal=e.balanceHint?(' · باڵانس: '+e.balanceHint.total):'';
    const act=e.id===j.activeId?' — چالاک ✓':'';
    return '<div class="prow"><span class="dot '+cls+'"></span>'
      +'<span class="plab">'+esc(e.label)+bal+act+'</span>'
      +'<button class="gho" data-use="'+e.id+'">چالاککردن</button>'
      +'<button class="gho" data-del="'+e.id+'">سڕینەوە</button></div>';
  }).join('')||'<p class="hint">هیچ ئەکاونتێک نییە — لۆگینێک بکە یان «+ ئەکاونتی نوێ».</p>';
  $('plist').querySelectorAll('[data-use]').forEach(b=>b.onclick=async()=>{
    const r=await api('pool-use',{id:b.dataset.use});
    msg('m4',r.ok?'ok':'bad',r.ok?('چالاک کرا: '+(r.profile||'')):(r.error||'نەکرا'));
    poolRefresh();});
  $('plist').querySelectorAll('[data-del]').forEach(b=>b.onclick=async()=>{
    await api('pool-remove',{id:b.dataset.del});poolRefresh();});
  const lr=j.lastRotation;
  if(j.balance){setSt('d6',j.balance.alive?'ok':'bad',
    'باڵانسی ئەکاونتی چالاک: '+j.balance.total
    +(j.balance.alive?'':' — تەواو بووە، چاوەڕوانی گەڕان…'));}
  else if(lr){setSt('d6','ok','دواین گەڕان: '+new Date(lr.at*1000).toLocaleTimeString());}
  else setSt('d6','',L.length+' ئەکاونت لە پوولدا');
}
$('b6').onclick=()=>{tab(2);openServerBrowser();};
$('b7').onclick=poolRefresh;
$('pauto').onchange=async()=>{await api('pool-auto',{on:$('pauto').checked});};
setInterval(()=>{if($('tb4').classList.contains('on'))poolRefresh();},5000);
$('b2').onclick=async()=>{
  const u=$('authurl').textContent;
  if(!u||u==='—'){msg('m2','bad','سەرەتا هەنگاوی ١ بکە.');return;}
  pop=window.open(u,'dshlogin','width=560,height=780,noopener=no');
  if(!pop){msg('m2','bad','پەنجەرەکە بەربەستکرا — لینکەکە کۆپی بکە و لە تابێکی نوێ بیکەرەوە.');return;}
  msg('m2','wait','پەنجەرەکە کرایەوە — پەسەند بکە، پاشان دایبخە.');
  watchPopup();
};
window.addEventListener('focus',()=>{if(!signed&&deadline)tab(3);});
$('copy').onclick=async()=>{
  const u=$('authurl').textContent;
  try{await navigator.clipboard.writeText(u);msg('m2','ok','لینک کۆپی کرا.');}
  catch(e){msg('m2','bad','کۆپی نەکرا — دەستکرد کۆپی بکە.');}
};
$('cancel').onclick=async()=>{const j=await api('cancel');
  msg('m2',j.ok?'ok':'bad',j.ok?'هەڵوەشێنرایەوە.':'هەڵوەشاندنەوە نەکرا.');refresh();};
$('b3').onclick=async()=>{
  const u=$('cb').value.trim();
  if(!u){msg('m3','bad','سەرەتا ناونیشانی callback بخە.');return;}
  if(busy)return;busy=true;msg('m3','wait','دەگەیەندرێتە dsh…');
  const j=await api('deliver',{url:u});busy=false;
  msg('m3',j.verdict==='ok'?'ok':(j.verdict==='wait'?'wait':'bad'),
      j.text||j.error||'نەتوانرا بگەیەندرێت.');
  refresh();
};
const Q=new URLSearchParams(location.search);
if(Q.get('err')){
  const e=Q.get('err');
  const why={'invalid-code':'platform کۆدەکەی ڕەتکردەوە (INVALID_CODE) — بەسەرچووە یان هی هەوڵێکی کۆن بوو. هەنگاوی ١ دووبارە بکە.',
             protocol:'dsh ناونیشانی گەڕانەوەکەی ڕەتکردەوە، یان وەڵامی platform نەگونجا',
             expired:'هەوڵەکە بەسەرچووە — هەنگاوی ١ دووبارە بکە',
             storage:'پاشەکەوتکردنی تۆکنەکە شکستی هێنا',
             network:'سێرڤەرەکە نەیتوانی بە platform بگات',
             '400':'state/code ناگونجێت لەگەڵ هەوڵە چالاکەکە — هەنگاوی ١ دووبارە بکە',
             '410':'هەوڵەکە پێشتر تەواو بووە یان بەسەرچووە'}[e]
            ||('گەڕانەوەکە نەگەیشتە dsh (کۆد: '+e+')');
  tab(3);msg('m3','bad','هەڵە: '+why);
}
setInterval(()=>{
  if(!deadline){$('cd').textContent='—';return;}
  const left=Math.max(0,Math.round((deadline-Date.now())/1000));
  $('cd').textContent=left>0?(Math.floor(left/60)+':'+String(left%60).padStart(2,'0')):'بەسەرچوو';
},500);
refresh();setInterval(refresh,1500);
</script>
</body>
</html>
"""


# dsh's own Sign in button cannot finish on a remote host: the platform sends
# the browser to http://127.0.0.1:3080/oauth/callback. Offer the bridge from
# inside the harness page so nobody has to guess the path.
SIGNIN_BANNER = (
    '<a id="dsh-signin-bridge" href="__signin" dir="rtl" '
    'style="position:fixed;left:12px;bottom:12px;z-index:2147483000;'
    "font:600 12.5px/1.6 'Noto Naskh Arabic','Noto Kufi Arabic',system-ui,sans-serif;"
    'text-decoration:none;padding:9px 15px;border-radius:999px;color:#04121a;'
    'background:linear-gradient(135deg,#4fd1c5,#0ea5e9);'
    'box-shadow:0 6px 22px rgba(0,0,0,.5)">'
    'چوونەژوورەوەی هەژمار'
    '</a>').encode('utf-8')


def _json(h, obj, status=200):
    b = json.dumps(obj, ensure_ascii=False).encode('utf-8')
    h.send_response(status)
    h.send_header('Content-Type', 'application/json; charset=utf-8')
    h.send_header('Content-Length', str(len(b)))
    h.send_header('Cache-Control', 'no-store')
    h.end_headers()
    if h.command != 'HEAD':
        h.wfile.write(b)


def _html(h, text, status=200):
    b = text.encode('utf-8')
    h.send_response(status)
    h.send_header('Content-Type', 'text/html; charset=utf-8')
    h.send_header('Content-Length', str(len(b)))
    h.send_header('Cache-Control', 'no-store')
    h.end_headers()
    if h.command != 'HEAD':
        h.wfile.write(b)


def reap_stale_attempt(host):
    """dsh keeps reporting `waiting-browser` long after the platform let the
    attempt die; a zombie attempt makes every UI think a sign-in is in flight.
    Cancel it the moment its expiresAt is in the past."""
    try:
        st = account_state(host)
        at = st.get('attempt') or {}
        exp = at.get('expiresAt') or 0
        if at.get('phase') in ('waiting-browser', 'initializing') \
                and exp and exp < time.time() * 1000:
            ok, _v = rpc(host, 'account/cancelSignIn',
                         {'client': _pool_client()})
            if not ok:
                rpc(host, 'account/cancelSignIn', {})
            return True
    except Exception:                          # noqa: BLE001
        pass
    return False


def _pool_client():
    return {'version': _dsh_version(), 'locale': 'en',
            'timezoneOffsetSeconds': 0}


def _cred_parse(text):
    """Minimal reader for dsh's .credentials.yaml (records of scalar payloads)."""
    recs, cur, inpayload = {}, None, False
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line.strip() or line.startswith('#') or line == 'records:':
            continue
        if line.startswith('refs:'):
            break
        if line.startswith('  ') and line.endswith(':') and line.count(' ') == 2:
            cur = line.strip()[:-1]
            recs[cur] = {'kind': 'grant', 'payload': {}}
            inpayload = False
        elif cur and line.startswith('    kind: '):
            recs[cur]['kind'] = line.split('kind: ', 1)[1]
        elif cur and line.strip() == 'payload:':
            inpayload = True
        elif cur and inpayload and line.startswith('      ') and ': ' in line:
            k, v = line.strip().split(': ', 1)
            recs[cur]['payload'][k] = v
    return recs


def _cred_serialize(recs):
    # dsh >= 0.2.2-rc.5 rejects a document without `version: 1` at the top
    # ("pre-release flat layout") — the credentials plugin then fails and the
    # whole harness refuses to boot, so every write must carry the version.
    out = ['version: 1', 'records:']
    for key, rec in recs.items():
        out.append('  %s:' % key)
        out.append('    kind: %s' % rec.get('kind', 'grant'))
        out.append('    payload:')
        for k, v in rec.get('payload', {}).items():
            out.append('      %s: %s' % (k, v))
    out.append('refs: {}')
    return '\n'.join(out) + '\n'


def _cred_read():
    try:
        with open(CRED_FILE, encoding='utf-8') as f:
            return _cred_parse(f.read())
    except OSError:
        return {}


def _cred_write(recs):
    tmp = CRED_FILE + '.tmp-pool'
    with open(tmp, 'w', encoding='utf-8') as f:
        f.write(_cred_serialize(recs))
    os.chmod(tmp, 0o600)
    os.replace(tmp, CRED_FILE)


def cred_ensure_version():
    """Self-heal a credentials file written before the `version: 1` rule.

    Older pool builds serialized the records without the version line; dsh
    now refuses to boot such a document. Prepend the line in place (atomic,
    0600) when the first content line is not already a version declaration.
    """
    try:
        with open(CRED_FILE, encoding='utf-8') as f:
            text = f.read()
    except OSError:
        return False
    if not text.strip():
        return True                          # empty store needs no version
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith('#'):
            continue
        if s.startswith('version:'):
            return True
        break
    tmp = CRED_FILE + '.tmp-ver'
    try:
        with open(tmp, 'w', encoding='utf-8') as f:
            f.write('version: 1\n' + text)
        os.chmod(tmp, 0o600)
        os.replace(tmp, CRED_FILE)
        return True
    except OSError:
        return False


HEADLESS_PROFILE = os.path.join(HOME, 'home', '.dsh', 'profiles', 'headless')
HEADLESS_PATCH = os.path.join(HEADLESS_PROFILE, 'cordis.patch.yml')
# The shipped dsh-headless bundle disables credentials/authorization/
# deepseek-account, so `dsh --profile headless` only speaks to the api-key
# route (DEEPSEEK_API_KEY). The swarm runs headless on the *signed-in
# account* instead: re-enable the three plugins and point the default model
# at the account provider, exactly like the web profile's own patch does.
HEADLESS_PATCH_BODY = '''\
- id: credentials
  name: "@deepseek-ai/dsh-credentials-local"
  disabled: false
- id: authorization
  name: "@deepseek-ai/dsh-authorization"
  disabled: false
- id: deepseek-account
  name: "@deepseek-ai/dsh-deepseek-account"
  disabled: false
- id: agent-default-model
  name: "@deepseek-ai/dsh-agent-default-model"
  config:
    provider: deepseek-account
    model: deepseek-flash
    reasoningEffort: low
- id: permission
  name: "@deepseek-ai/dsh-permission-presets"
  config:
    presets:
      read-only:
        sandbox: read-only
        approval: ask
      workspace-write:
        sandbox: workspace-write
        approval: ask
      danger-full-access:
        sandbox: danger-full-access
        approval: never
    defaultPreset: danger-full-access
'''


def ensure_headless_account():
    """Keep the headless profile able to chat on the signed-in account."""
    try:
        os.makedirs(HEADLESS_PROFILE, exist_ok=True)
        cur = ''
        try:
            with open(HEADLESS_PATCH, encoding='utf-8') as f:
                cur = f.read()
        except OSError:
            pass
        if 'deepseek-account' in cur and 'disabled: false' in cur:
            return True
        tmp = HEADLESS_PATCH + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            f.write(HEADLESS_PATCH_BODY)
        os.replace(tmp, HEADLESS_PATCH)
        return True
    except OSError:
        return False


def _balance_total(raw):
    """(sum, any-wallet-alive, wallets) from an account/getBalance value."""
    wallets = list(raw.get('value') or []) + list(raw.get('bonusWallets') or [])
    tot, alive = 0.0, False
    for w in wallets:
        try:
            v = float(w.get('balance', '0') or 0)
        except (TypeError, ValueError):
            v = 0.0
        tot += v
        alive = alive or v > 0
    return tot, alive, wallets


def _current_token():
    rec = _cred_read().get(GRANT_KEY) or {}
    return (rec.get('payload') or {}).get('token') or ''


def pool_load():
    try:
        with open(POOL_FILE, encoding='utf-8') as f:
            d = json.load(f)
    except (OSError, ValueError):
        d = {}
    d.setdefault('auto', True)
    d.setdefault('entries', [])
    d.setdefault('lastRotation', None)
    return d


def pool_save(d):
    tmp = POOL_FILE + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.chmod(tmp, 0o600)
    os.replace(tmp, POOL_FILE)


def pool_active_id():
    tok = _current_token()
    if not tok:
        return None
    for e in pool_load()['entries']:
        if ((e.get('records', {}).get(GRANT_KEY, {})
              .get('payload', {}).get('token')) == tok):
            return e.get('id')
    return None


def pool_capture(host):
    """Store the currently committed grant as a pool entry (or refresh it)."""
    recs = _cred_read()
    g, dv = recs.get(GRANT_KEY), recs.get(DEVICE_KEY)
    if not g:
        return False, 'no grant stored - sign in first'
    info = {}
    ok, prof = rpc(host, 'account/getProfile', {'client': _pool_client()})
    if ok and isinstance(prof, dict):
        info = prof.get('value') or {}
    uid = info.get('id') or ''
    label = ((info.get('name') or 'ئەکاونت') + ' · ' + (info.get('contact') or ''))
    saved = {GRANT_KEY: g}
    if dv:
        saved[DEVICE_KEY] = dv
    tok_now = (g.get('payload') or {}).get('token') or ''
    with _pool_lock:
        d = pool_load()
        # same account again (re-login or a failed profile query): match by
        # user id OR by the grant token so the pool never doubles up
        ent = next((e for e in d['entries']
                    if (uid and e.get('userId') == uid)
                    or tok_now and (e.get('records', {}).get(GRANT_KEY, {})
                                    .get('payload', {}).get('token')) == tok_now),
                   None)
        if ent is None:
            ent = {'id': 'p-%s' % uuid.uuid4().hex[:8], 'userId': uid,
                   'addedAt': time.time()}
            d['entries'].append(ent)
        if uid:
            ent['userId'] = uid
        if label.strip(' ·') != 'ئەکاونت' or not ent.get('label'):
            ent['label'] = label.strip(' ·')
        ent['records'] = saved
        ent['capturedAt'] = time.time()
        ent['status'] = 'ready'
        pool_save(d)
    return True, {k: v for k, v in ent.items() if k != 'records'}


def pool_use(host, eid):
    """Swap the stored grant to pool entry `eid`; chat session keeps running."""
    with _pool_lock:
        d = pool_load()
        ent = next((e for e in d['entries'] if e.get('id') == eid), None)
        if not ent or GRANT_KEY not in ent.get('records', {}):
            return False, 'unknown pool entry'
        recs = _cred_read()
        recs[GRANT_KEY] = ent['records'][GRANT_KEY]
        if DEVICE_KEY in ent['records']:
            recs[DEVICE_KEY] = ent['records'][DEVICE_KEY]
        _cred_write(recs)
        for e in d['entries']:
            e['status'] = 'active' if e is ent else (
                'ready' if e.get('status') == 'active' else e.get('status'))
        ent['lastUsedAt'] = time.time()
        pool_save(d)
    ok, prof = rpc(host, 'account/getProfile', {'client': _pool_client()})
    info = (prof or {}).get('value') if ok and isinstance(prof, dict) else {}
    return True, (info or {}).get('contact') or (info or {}).get('name') or eid


def pool_remove(eid):
    with _pool_lock:
        d = pool_load()
        if pool_active_id() == eid:
            return {'ok': False, 'error': 'ئەکاونتی چالاک ناسڕدرێتەوە - سەرەتا دانەیەکی تر چالاک بکە'}
        before = len(d['entries'])
        d['entries'] = [e for e in d['entries'] if e.get('id') != eid]
        pool_save(d)
        return {'ok': len(d['entries']) < before}


def _pool_log(line):
    try:
        os.makedirs(os.path.join(HOME, 'logs'), exist_ok=True)
        with open(os.path.join(HOME, 'logs', 'pool.log'), 'a',
                  encoding='utf-8') as f:
            f.write('%s %s\n' % (time.strftime('%Y-%m-%d %H:%M:%S'), line))
    except OSError:
        pass


def _pool_watch():
    """Every 45 s: if the active account's wallets are all zero, hop to the
    next pool entry so an ongoing chat never dies on a quota wall."""
    while True:
        time.sleep(45)
        host = _POOL_HOST
        if not host:
            continue
        try:
            d = pool_load()
            if not d.get('auto') or len(d['entries']) < 2:
                continue
            reap_stale_attempt(host)
            act = pool_active_id()
            if not act:
                continue
            # backfill labels/userIds whenever the platform answers again
            for e in d['entries']:
                if e.get('userId') or not e.get('records', {}).get(GRANT_KEY):
                    continue
                oko, prof = rpc(host, 'account/getProfile',
                                {'client': _pool_client()})
                info = (prof or {}).get('value') if oko and isinstance(
                    prof, dict) else None
                if info and info.get('id'):
                    with _pool_lock:
                        d2 = pool_load()
                        me = next((x for x in d2['entries']
                                   if x.get('id') == e.get('id')), None)
                        if me:
                            me['userId'] = info.get('id')
                            me['label'] = ((info.get('name') or 'ئەکاونت')
                                           + ' · '
                                           + (info.get('contact') or '')
                                           ).strip(' ·')
                            pool_save(d2)
                break
            ok, raw = rpc(host, 'account/getBalance', {'client': _pool_client()})
            if not ok or not isinstance(raw, dict):
                continue
            tot, alive, _wallets = _balance_total(raw)
            with _pool_lock:
                d = pool_load()
                ent = next((e for e in d['entries'] if e.get('id') == act), None)
                if ent:
                    ent['balanceHint'] = {'total': round(tot, 6),
                                          'alive': alive, 'at': time.time()}
                    if not alive:
                        ent['status'] = 'exhausted'
                pool_save(d)
            if alive:
                continue
            nxt = next((e for e in d['entries']
                        if e.get('id') != act
                        and e.get('status') != 'exhausted'), None)
            if not nxt:
                continue
            pool_use(host, nxt['id'])
            with _pool_lock:
                d = pool_load()
                d['lastRotation'] = {'at': time.time(), 'from': act,
                                     'to': nxt['id'], 'reason': 'balance-zero'}
                pool_save(d)
            _pool_log('rotated %s -> %s (balance zero)' % (act, nxt['id']))
        except Exception as e:                      # noqa: BLE001 - never die
            _pool_log('watch error: %r' % e)


def signin(h, host):
    """Serve /tool-deepseek/__signin (page) and its JSON API."""
    global _POOL_HOST, _pool_thread
    _POOL_HOST = host
    if _pool_thread is None or not _pool_thread.is_alive():
        _pool_thread = threading.Thread(target=_pool_watch, daemon=True,
                                        name='dsh-pool-watch')
        _pool_thread.start()
    if h.command == 'GET':
        return _html(h, SIGNIN_PAGE)
    if h.command != 'POST':
        return h.send_error(405)
    try:
        n = int(h.headers.get('Content-Length') or 0)
        req = json.loads(h.rfile.read(n).decode('utf-8') or '{}') if n else {}
    except (ValueError, UnicodeDecodeError):
        req = {}
    op = req.get('op')
    if op == 'state':
        reap_stale_attempt(host)
        st = account_state(host)
        if st.get('status') in ('credential-stored', 'signed-in') \
                and pool_active_id() is None:
            # every successful login joins the pool automatically
            try:
                pool_capture(host)
            except Exception:                  # noqa: BLE001
                pass
        return _json(h, {'ok': True, 'state': st,
                         'delivery': last_delivery()})
    if op == 'start':
        ok, val = start_signin(host)
        if ok and browser_running():
            # keep the embedded viewer on the fresh attempt, never on a dead one
            start_login_browser(((val or {}).get('attempt') or {}).get('authorizeUrl'))
        return _json(h, {'ok': ok, 'value': val if ok else None,
                         'error': None if ok else val, 'state': account_state(host)})
    if op == 'cancel':
        ok, val = rpc(host, 'account/cancelSignIn', {'client': {
            'version': _dsh_version(), 'locale': 'en',
            'timezoneOffsetSeconds': 0}})
        if not ok:                      # some builds take no arguments at all
            ok, val = rpc(host, 'account/cancelSignIn', {})
        return _json(h, {'ok': ok, 'error': None if ok else val})
    if op == 'deliver':
        return _json(h, deliver_callback(host, str(req.get('url') or '')))
    if op == 'browser':
        ok, val = start_signin(host)
        url = ((val or {}).get('attempt') or {}).get('authorizeUrl') if ok else None
        # the attempt needs a moment before the platform hands out the URL, and
        # chromium must open WITH it or the visitor sees an empty tab
        for _ in range(20):
            if url:
                break
            time.sleep(.5)
            url = ((account_state(host).get('attempt') or {}).get('authorizeUrl'))
        started, why = start_login_browser(url)
        return _json(h, {'ok': bool(started), 'reason': why,
                         'running': browser_running(),
                         'authorizeUrl': url,
                         'vnc': '/tool-deepseek' + VNC_PREFIX +
                                '/vnc.html?autoconnect=1&resize=scale'
                                '&reconnect=1&reconnect_delay=2000'
                                '&path=tool-deepseek' + VNC_PREFIX + '/websockify'})
    if op == 'browser-state':
        pages, err = browser_pages()
        st = account_state(host)
        return _json(h, {'ok': pages is not None, 'error': err,
                         'running': browser_running(), 'pages': pages or [],
                         'account_status': st.get('status'),
                         'phase': (st.get('attempt') or {}).get('phase')})
    if op == 'browser-stop':
        stop_login_browser()
        return _json(h, {'ok': True, 'running': browser_running()})
    if op == 'pool-list':
        d = pool_load()
        act = pool_active_id()
        out = []
        for e in d['entries']:
            tok = ((e.get('records', {}).get(GRANT_KEY, {})
                    .get('payload', {}).get('token')) or '')
            out.append({'id': e.get('id'), 'label': e.get('label'),
                        'userId': e.get('userId'),
                        'status': 'active' if e.get('id') == act
                                  else e.get('status'),
                        'balanceHint': e.get('balanceHint'),
                        'token': (tok[:12] + '…') if tok else '',
                        'addedAt': e.get('addedAt'),
                        'lastUsedAt': e.get('lastUsedAt')})
        bal = None
        okb, raw = rpc(host, 'account/getBalance', {'client': _pool_client()})
        if okb and isinstance(raw, dict):
            tot, alive, _w = _balance_total(raw)
            bal = {'total': round(tot, 6), 'alive': alive}
        return _json(h, {'ok': True, 'entries': out, 'activeId': act,
                         'auto': bool(d.get('auto')), 'balance': bal,
                         'lastRotation': d.get('lastRotation')})
    if op == 'pool-capture':
        ok, ent = pool_capture(host)
        return _json(h, {'ok': ok, 'entry': ent if ok else None,
                         'error': None if ok else ent})
    if op == 'pool-use':
        ok, info = pool_use(host, req.get('id'))
        return _json(h, {'ok': ok, 'profile': info if ok else None,
                         'error': None if ok else info})
    if op == 'pool-remove':
        return _json(h, pool_remove(req.get('id')))
    if op == 'pool-auto':
        with _pool_lock:
            d = pool_load()
            d['auto'] = bool(req.get('on'))
            pool_save(d)
        return _json(h, {'ok': True, 'auto': d['auto']})
    return _json(h, {'ok': False, 'error': 'unknown op'}, 400)


def _port_open(port):
    try:
        with socket.create_connection(('127.0.0.1', port), timeout=.4):
            return True
    except OSError:
        return False


def browser_running():
    return _port_open(BROWSER_RFB) and _port_open(BROWSER_HTTP)


def browser_pages():
    """What the container's chromium is looking at, via its DevTools port."""
    import urllib.request
    try:
        with urllib.request.urlopen(
                'http://127.0.0.1:%d/json/list' % BROWSER_CDP, timeout=6) as r:
            data = json.loads(r.read().decode('utf-8', 'replace'))
    except Exception as e:                       # noqa: BLE001 - report, never crash
        return None, str(e)
    pages = [{'type': d.get('type'), 'title': d.get('title'), 'url': d.get('url')}
             for d in data if d.get('type') == 'page']
    return pages, None


def _spawn(cmd, env):
    with open(os.path.join(BROWSER_HOME, 'logs', 'browser.log'), 'ab') as log:
        pr = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log,
                              stderr=log, start_new_session=True, env=env)
    _browser_procs.append(pr)
    return pr


def _chromium_cmd(url):
    cmd = ['chromium', '--no-sandbox', '--disable-dev-shm-usage', '--disable-gpu',
           '--no-first-run', '--no-default-browser-check', '--disable-features=Translate',
           '--window-size=1150,790', '--test-type', '--disable-infobars',
           # loopback-only DevTools: lets the bridge report which page the
           # server-side browser is really on (WAF challenge vs. authorize page)
           '--remote-debugging-port=%d' % BROWSER_CDP,
           '--remote-debugging-address=127.0.0.1',
           '--user-data-dir=' + os.path.join(BROWSER_HOME, 'profile')]
    if url:
        cmd.append(url)
    return cmd


def start_login_browser(url=None, wait=45):
    """Boot Xvfb + openbox + x11vnc + websockify + chromium on a private display.

    The profile lives on the volume, so the DeepSeek session survives restarts
    and the visitor only types their password once; after that the authorize
    page is a single "Log in" click. Returns (ok, reason)."""
    with _browser_lock:
        try:
            os.makedirs(os.path.join(BROWSER_HOME, 'logs'), exist_ok=True)
            os.makedirs(os.path.join(BROWSER_HOME, 'profile'), exist_ok=True)
        except OSError as e:
            return False, str(e)
        env = dict(os.environ)
        env.update({
            'DISPLAY': BROWSER_DISPLAY,
            'HOME': BROWSER_HOME,
            'XDG_CONFIG_HOME': os.path.join(BROWSER_HOME, '.config'),
            'XDG_CACHE_HOME': os.path.join(BROWSER_HOME, '.cache'),
            'XDG_DATA_HOME': os.path.join(BROWSER_HOME, '.local', 'share'),
            'XDG_RUNTIME_DIR': os.path.join(BROWSER_HOME, '.run'),
        })
        for d in (env['XDG_CONFIG_HOME'], env['XDG_CACHE_HOME'],
                  env['XDG_DATA_HOME'], env['XDG_RUNTIME_DIR']):
            try:
                os.makedirs(d, exist_ok=True)
            except OSError:
                pass
        if browser_running():
            if url:      # fresh attempt: relaunch only the browser tab
                subprocess.run(['pkill', '-f', 'user-data-dir=%s/profile'
                                % BROWSER_HOME], check=False,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                time.sleep(.6)
                _spawn(_chromium_cmd(url), env)
            return True, 'already running'
        _spawn(['Xvfb', BROWSER_DISPLAY, '-screen', '0', '1180x820x24',
                '-nolisten', 'tcp', '-ac'], env)
        for _ in range(50):
            if os.path.exists('/tmp/.X11-unix/X%s' % BROWSER_DISPLAY.lstrip(':')):
                break
            time.sleep(.1)
        _spawn(['openbox'], env)
        _spawn(['x11vnc', '-display', BROWSER_DISPLAY, '-localhost', '-no6',
                '-nopw', '-forever', '-shared', '-rfbport', str(BROWSER_RFB)], env)
        _spawn(['websockify', '--web', NOVNC_WEB,
                '127.0.0.1:%d' % BROWSER_HTTP, '127.0.0.1:%d' % BROWSER_RFB], env)
        _spawn(_chromium_cmd(url), env)
        until = time.time() + wait
        while time.time() < until:
            if browser_running():
                return True, 'started'
            time.sleep(.4)
        return False, 'browser stack did not come up'


def stop_login_browser():
    with _browser_lock:
        subprocess.run(['pkill', '-f', 'user-data-dir=%s/profile' % BROWSER_HOME],
                       check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for pat in ('websockify --web %s' % NOVNC_WEB,
                    'x11vnc -display %s' % BROWSER_DISPLAY,
                    'Xvfb %s' % BROWSER_DISPLAY):
            subprocess.run(['pkill', '-f', pat], check=False,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        del _browser_procs[:]
        for _ in range(15):
            if not browser_running():
                break
            time.sleep(.3)


def _vnc(h, sub):
    """Serve noVNC's web UI and tunnel its WebSocket to our websockify."""
    if h.headers.get('Upgrade', '').lower() == 'websocket':
        origin = urlparse(h.headers.get('Origin', ''))
        if origin.scheme not in ('http', 'https') or \
                origin.netloc.lower() != h.headers.get('Host', '').lower():
            return h.send_error(403)
        if not browser_running():
            return h.send_error(503, 'server browser is stopped')
        import oc_servers
        return oc_servers._ws_tunnel(h, BROWSER_HTTP, sub)
    if not browser_running():
        return h.send_error(503, 'server browser is stopped')
    target = sub + (('?' + h.path.partition('?')[2]) if '?' in h.path else '')
    try:
        c = http.client.HTTPConnection('127.0.0.1', BROWSER_HTTP, timeout=25)
        c.request(h.command, target, headers={'Host': '127.0.0.1',
                                              'Accept-Encoding': 'identity'})
        r = c.getresponse()
        body = r.read()
        h.send_response(r.status)
        for k, v in r.getheaders():
            if k.lower() in ('content-type', 'last-modified', 'etag',
                             'cache-control'):
                h.send_header(k, v)
        h.send_header('Content-Length', str(len(body)))
        h.send_header('X-Content-Type-Options', 'nosniff')
        h.end_headers()
        if h.command != 'HEAD':
            h.wfile.write(body)
        c.close()
    except (OSError, http.client.HTTPException):
        h.send_error(502, 'server browser unavailable')


def public_callback(h):
    """Serve `https://<host>/oauth/callback` -- dsh's public redirect target.

    The platform sends the browser here with `?state=&code=`. dsh holds the
    response open until the PKCE exchange finishes, then answers 302 (authorized)
    or an HTML "close this tab" failure page. Neither is useful to a visitor who
    is inside this launcher, so both become a redirect: back into the harness
    when the account is signed in, otherwise to the bridge with the reason."""
    host = (h.headers.get('X-Forwarded-Host') or h.headers.get('Host')
            or 'yusf.fly.dev')
    if host.startswith('127.0.0.1') or host.startswith('localhost') or host.startswith('[::1]'):
        host = 'yusf.fly.dev'
    query = h.path.split('?', 1)[1] if '?' in h.path else ''
    target = CALLBACK_PATH + (('?' + query) if query else '')
    status = 0
    try:
        c = http.client.HTTPConnection('127.0.0.1', PORT, timeout=150)
        c.request('GET', target, headers={
            'Host': host, 'Cookie': session_cookie(host), 'Accept': '*/*'})
        r = c.getresponse()
        status = r.status
        r.read(8192)
        c.close()
    except (OSError, http.client.HTTPException):
        status = 0
    state = account_state(host)
    attempt = state.get('attempt') or {}
    if state.get('status') in ('credential-stored', 'signed-in') or status in (301, 302, 303):
        dest = '/tool-deepseek/'
    elif status == 200:
        # dsh's own failure page: the platform rejected the code (INVALID_CODE)
        dest = '/tool-deepseek%s?err=invalid-code' % SIGNIN_PATH
    else:
        dest = '/tool-deepseek%s?err=%s' % (
            SIGNIN_PATH, attempt.get('errorCode') or status or 'unreachable')
    body = ('<!doctype html><meta charset="utf-8"><title>DeepSeek</title>'
            '<p dir="rtl" style="font:14px/2 sans-serif;padding:20px">'
            'گەڕانەوە…</p>').encode('utf-8')
    h.send_response(302)
    h.send_header('Location', dest)
    h.send_header('Cache-Control', 'no-store')
    h.send_header('Content-Type', 'text/html; charset=utf-8')
    h.send_header('Content-Length', str(len(body)))
    h.end_headers()
    if h.command != 'HEAD':
        h.wfile.write(body)


def proxy(h):
    if h.headers.get('Upgrade', '').lower() == 'websocket':
        origin = urlparse(h.headers.get('Origin', ''))
        if origin.scheme not in ('http', 'https') or origin.netloc.lower() != h.headers.get('Host', '').lower():
            return h.send_error(403)
    if not running():
        if not start():
            return h.send_error(503, 'DeepSeek Harness is restarting')
    # dsh fences its cookie on the Host it sees. Behind Fly's proxy that is the
    # public authority (yusf.fly.dev), which is what we must mint for -- never
    # the loopback authority an in-container health check would send.
    host = (h.headers.get('X-Forwarded-Host')
            or h.headers.get('Host')
            or 'yusf.fly.dev')
    if host.startswith('127.0.0.1') or host.startswith('localhost') or host.startswith('[::1]'):
        host = 'yusf.fly.dev'
    path = urlparse(h.path).path[len('/tool-deepseek'):] or '/'
    if path == SIGNIN_PATH or path.startswith(SIGNIN_PATH + '/'):
        if path == VNC_PREFIX or path.startswith(VNC_PREFIX + '/'):
            return _vnc(h, path[len(VNC_PREFIX):] or '/')
        return signin(h, host)
    # Every request needs a dsh session cookie bound to the *public* authority.
    # Minting it only for "/" meant /api/* calls arrived unauthenticated --
    # dsh then answered 404 and the web UI could never sign in.
    self_extra = session_cookie(host)
    if h.headers.get('Upgrade', '').lower() == 'websocket':
        import oc_servers
        # keep the browser's own Host + Cookie; _ws_tunnel rewrites Host to the
        # loopback authority, so hand it a copy that passes dsh's trust fence
        try:
            h.headers.replace_header('Host', host)
        except (KeyError, AttributeError):
            pass
        cookie = (h.headers.get('Cookie') or '').strip()
        minted = self_extra or session_cookie(host, force=True)
        if minted:
            jar = {}
            for part in (cookie or '').split(';'):
                if '=' in part:
                    k, v = part.strip().split('=', 1)
                    jar[k] = v
            k, v = minted.split('=', 1)
            jar[k] = v
            try:
                h.headers.replace_header('Cookie', '; '.join('%s=%s' % (a, b) for a, b in jar.items()))
            except (KeyError, AttributeError):
                pass
        return oc_servers._ws_tunnel(h, PORT, path, keep_host=True)
    if '?' in h.path:
        path += '?' + h.path.partition('?')[2]

    # dsh's API is JSON-over-POST on the /api channel. Forwarding every request
    # as GET made every /api/* call 404, which is what kept the web UI from
    # signing in.
    try:
        blen = int(h.headers.get('Content-Length') or 0)
    except ValueError:
        blen = 0
    body = h.rfile.read(blen) if blen > 0 else None
    method = h.command if h.command in ('GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS') else 'GET'
    # The UI's own Sign in button sends the page origin as callbackOrigin, which
    # dsh rejects (`account: protocol`). Rewrite it so the button works too; the
    # code still has to come back through the bridge above.
    if (method == 'POST' and body and path.startswith('/api/account/startSignIn')):
        body = _rewrite_callback_origin(body)

    for _attempt in range(2):
      try:
        # Hand dsh a cookie jar: the browser's own cookies plus the session cookie
        # we minted for this authority. Without the minted one dsh answers 401.
        jar = {}
        for part in (h.headers.get('Cookie') or '').split(';'):
            if '=' in part:
                k, v = part.strip().split('=', 1)
                jar[k] = v
        if self_extra and '=' in self_extra:
            k, v = self_extra.split('=', 1)
            jar[k] = v
        fwd = {'Host': host, 'Accept-Encoding': 'identity'}
        if jar:
            fwd['Cookie'] = '; '.join('%s=%s' % (k, v) for k, v in jar.items())

        if body is not None:
            fwd['Content-Length'] = str(len(body))
            ct = h.headers.get('Content-Type')
            if ct:
                fwd['Content-Type'] = ct
        ct_in = h.headers.get('Accept')
        if ct_in:
            fwd['Accept'] = ct_in
        for extra in ('X-Requested-With', 'Origin', 'Referer', 'Sec-Fetch-Mode'):
            v = h.headers.get(extra)
            if v:
                fwd[extra] = v
        c = http.client.HTTPConnection('127.0.0.1', PORT, timeout=30)
        c.request(method, path, body=body, headers=fwd)
        r = c.getresponse()
        rbody = r.read()
        setc = [v for k, v in r.getheaders() if k.lower() == 'set-cookie']
        # follow dsh's own index bounce here instead of letting the browser
        # resolve a relative Location against our /tool-deepseek/ prefix
        if r.status in (301, 302, 303, 307, 308):
            loc = (r.getheader('location') or '').strip()
            if loc in ('./', '/', '.'):
                for sc in setc:
                    if 'dsh-auth' in sc:
                        k, v = sc.split(';')[0].split('=', 1)
                        jar[k] = v
                c.close()
                fwd['Cookie'] = '; '.join('%s=%s' % (k, v) for k, v in jar.items())
                fwd.pop('Content-Length', None)
                c = http.client.HTTPConnection('127.0.0.1', PORT, timeout=30)
                c.request('GET', path if path.endswith('/') else path + '/', headers=fwd)
                r = c.getresponse()
                rbody = r.read()
                setc = [v for k, v in r.getheaders() if k.lower() == 'set-cookie']
        if r.status == 401 and _attempt == 0:
            # A stale cookie is fixed by minting a new one. Restarting dsh here
            # (what this used to do) invalidated every cookie *and* killed any
            # live sign-in attempt, so each 401 produced the next one.
            c.close()
            self_extra = session_cookie(host, force=True)
            continue
        if (r.status == 200 and path.split('?')[0] in ('/', '/index.html')
                and 'html' in (r.getheader('content-type') or '')
                and b'</body>' in rbody):
            rbody = rbody.replace(b'</body>', SIGNIN_BANNER + b'</body>', 1)
        h.send_response(r.status)
        for k, v in r.getheaders():
            if k.lower() in ('content-type', 'last-modified', 'etag', 'location',
                             'cache-control', 'content-encoding'):
                h.send_header(k, v)
        h.send_header('Content-Length', str(len(rbody)))
        h.send_header('X-Content-Type-Options', 'nosniff')
        for sc in setc:
            if 'dsh-auth' in sc:
                h.send_header('Set-Cookie', sc)
        if self_extra and not any(k.startswith('dsh-auth') for k in jar):
            h.send_header('Set-Cookie', self_extra + '; Path=/; Max-Age=2592000; SameSite=Strict; HttpOnly')
        h.end_headers()
        if h.command != 'HEAD':
            h.wfile.write(rbody)
        c.close()
        return
      except (OSError, http.client.HTTPException):
        if _attempt == 1:
            return h.send_error(502)
    h.send_error(502)
