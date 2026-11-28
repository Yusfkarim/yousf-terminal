#!/usr/bin/env python3
"""OpenCode server slots — five fully isolated instances behind /oc{N}/.

Each slot N (1..5):
  * its own loopback-only port  (4100 + N), never exposed to the public directly,
  * its own HOME / config / data under /data/ocN (never shared between slots),
  * spawned on demand from the ROOT Terminal UI, up to all five slots at a time,
  * reachable only through ROOT's own reverse proxy, i.e. after ROOT's normal
    cookie login — opencode itself has no auth of its own.

opencode's web UI is built around ONE convention: the URL's first path segment
is the base64url-encoded absolute project directory (/<b64>/session/...).
It cannot live behind an arbitrary path prefix, so:
  * the pretty links /oc1 ... /oc5 302-redirect to the slot's native address
    /<b64("/data/ocN")>/ (which the app handles natively, zero patching),
  * the proxy rewrites the absolute paths the SPA asks for (/api/...,
    /assets/...) so they stay inside the slot's own /<b64>/ space.
"""
import freellm_router
import base64
import hashlib
import http.client
import json
import os
import re
import select
import socket
import subprocess
import threading
import time

BASE_DATA = os.environ.get("OC_DATA_ROOT", "/data")
START_PORT = int(os.environ.get("OC_PORT_BASE", "4101"))
SLOTS = (1, 2, 3, 4, 5)
MAX_RUNNING = len(SLOTS)
UP_HOST = "127.0.0.1"

# Top-level namespaces the opencode web UI fetches from. Rewriting root-absolute
# literals that target one of these namespaces into /<b64>/... equivalents keeps
# every API/asset call inside this slot's proxy prefix. "new-session" is NOT a
# network namespace: it is the SPA's router path for the draft-session page, so
# literals in it are navigation targets and must stay verbatim. "dev" is absent
# for the same reason ("/dev/null" is a git-diff sentinel, never fetched).
_OC_NAMESPACES = (
    "api|experimental|global|tui|vcs|sync|session|pty|project|find|file|config|"
    "provider|mcp|skill|question|permission|path|lsp|log|instance|"
    "formatter|event|command|agent|assets|auth"
)
_PREFIX_RE = re.compile(
    r'''(["\'`])/(''' + _OC_NAMESPACES + r''')(?=[/?"\'`\s)}:,]|$)([^"\'`]*)'''
)
_CSS_URL_RE = re.compile(r"url\(\s*/")
# Static icons/manifest referenced only by the SPA HTML shell
_ICON_RE = re.compile(
    r'''(["'`])/(?=(?:favicon-v3\.svg|favicon-v3\.ico|favicon-96x96-v3\.png|apple-touch-icon-v3\.png|site\.webmanifest|social-share\.png)(?:["'`\s]|$))'''
)
_LOCATION_HREF_RE = re.compile(r"url:location\.href\b")
_SLASH_RUN = re.compile(r"/+")

_TEXTUAL = ("text/", "application/json", "application/manifest+json",
            "application/javascript", "text/javascript", "image/svg+xml")
_HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "transfer-encoding", "upgrade",
}

_procs = {}   # n -> subprocess.Popen
_lock = threading.Lock()
_last_used = {}   # n -> epoch seconds of the slot's most recent request (LRU)
_sse_active = {}  # n -> number of open SSE streams (active tabs)


def _touch(n):
    _last_used[n] = time.time()


def slot_dir(n):
    return os.path.join(BASE_DATA, "oc%d" % n)


def slot_home(n):
    return slot_dir(n)


def slot_port(n):
    return START_PORT + (n - 1)


def slot_b64(n):
    raw = slot_dir(n).encode("utf-8")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def slot_prefix(n):
    return "/" + slot_b64(n)


_B64_TO_SLOT = {slot_b64(n): n for n in SLOTS}


def match(path):
    """Classify a URL path for slot routing.

    Returns ("redirect", target) | ("proxy", slot n, prefix, rest) | None.
    """
    m = re.match(r"^/oc([1-5])(?:/|$)", path)
    if m:
        n = int(m.group(1))
        rest = path[len("/oc%d" % n):]
        if not rest:
            rest = "/"
        return ("redirect", slot_prefix(n) + rest)
    m = re.match(r"^/([A-Za-z0-9_-]{4,64})(?:/|$)", path)
    if m and m.group(1) in _B64_TO_SLOT:
        n = _B64_TO_SLOT[m.group(1)]
        rest = path[len("/" + m.group(1)):] or "/"
        return ("proxy", n, slot_prefix(n), rest)
    return None


def root_abs_redirect(path, cookie_header):
    """Redirect opencode's root-absolute SPA navigation URLs.

    The SPA pushStates "/new-session?draftId=…" into the address bar when a
    draft session starts (root-absolute, outside its /<b64> base). A real
    page load of that URL would fall through to the ROOT Terminal, so when
    the browser shows a slot's HTML we leave an ocslot=<n> cookie and use
    it here to bounce the navigation back into that slot.
    """
    if path == "/new-session" or path.startswith("/new-session/"):
        m = re.search(r"(?:^|;\s*)ocslot=([1-5])(?:;|$)", cookie_header or "")
        if m:
            # Land on the slot's home: opencode renders a usable UI at "/",
            # while "/<b64>/new-session" renders blank upstream.
            return slot_prefix(int(m.group(1))) + "/"
    return None


def _port_open(port):
    try:
        with socket.create_connection((UP_HOST, port), timeout=0.35):
            return True
    except OSError:
        return False


def _alive_locked(n):
    """True while slot n is running. Must be called with _lock held."""
    p = _procs.get(n)
    if p is not None:
        if p.poll() is None:
            return True
        _procs.pop(n, None)
    return _port_open(slot_port(n))


def running_count():
    with _lock:
        return sum(1 for n in SLOTS if _alive_locked(n))


def status():
    out = []
    with _lock:
        for n in SLOTS:
            running = _alive_locked(n)
            p = _procs.get(n)
            pid = p.pid if (p is not None and p.poll() is None) else None
            out.append({
                "n": n,
                "port": slot_port(n),
                "home": slot_home(n),
                "running": running,
                "pid": pid,
                "url": "/oc%d/" % n,
            })
    return out


def start(n):
    """Start slot n. Returns (ok, info_dict). Enforces MAX_RUNNING."""
    with _lock:
        if n not in SLOTS:
            return False, {"error": "bad slot"}
        if _alive_locked(n):
            _touch(n)
            return True, {"ok": 1, "already": True, "running": sum(1 for m in SLOTS if _alive_locked(m))}
        running = sum(1 for m in SLOTS if _alive_locked(m))
        if running >= MAX_RUNNING:
            return False, {"error": "limit", "running": running, "max": MAX_RUNNING}
        home = slot_home(n)
        try:
            os.makedirs(home, exist_ok=True)
        except OSError as e:
            return False, {"error": "mkdir: %s" % e}
        logf = open(os.path.join(home, "server.log"), "ab")
        env = dict(os.environ)
        env["HOME"] = home
        env["XDG_CONFIG_HOME"] = os.path.join(home, ".config")
        env["XDG_DATA_HOME"] = os.path.join(home, ".local", "share")
        env["XDG_CACHE_HOME"] = os.path.join(home, ".cache")
        # Download cache is disposable; keep each slot separate on ephemeral
        # storage instead of filling the persistent volume. npm credentials,
        # installed packages, configuration, and workspace remain in HOME.
        env["npm_config_cache"] = os.path.join(os.environ.get("OPENCODE_NPM_CACHE_ROOT", "/tmp/opencode-npm-cache"), "oc%d" % n)
        env["TERM"] = "xterm-256color"
        # Merge only this isolated gateway provider; never change the default
        # model or write into the user's existing config/auth files.
        try:
            extra = freellm_router.config(n)
            if extra:
                inline = json.loads(env.get('OPENCODE_CONFIG_CONTENT', '{}'))
                if not isinstance(inline, dict): inline = {}
                providers = inline.setdefault('provider', {})
                if isinstance(providers, dict) and 'server-freellmapi' not in providers:
                    providers.update(extra['provider'])
                    env['OPENCODE_CONFIG_CONTENT'] = json.dumps(inline)
        except Exception:
            # A failed optional gateway must not block existing OpenCode slots.
            pass
        env.pop("OPENCODE_SERVER_PASSWORD", None)  # loopback-only; never needed
        port = slot_port(n)
        try:
            p = subprocess.Popen(
                ["opencode", "web", "--hostname", UP_HOST, "--port", str(port)],
                cwd=home, env=env,  # slot dir: opencode's default instance is the slot's own workspace
                stdin=subprocess.DEVNULL, stdout=logf, stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        except OSError as e:
            logf.close()
            return False, {"error": "spawn: %s" % e}
        _procs[n] = p
        _touch(n)
        logf.close()  # child keeps its own dup'd fd
        # wait briefly for the port to come up (max ~8s)
        deadline = time.time() + 8.0
        up = False
        while time.time() < deadline:
            if p.poll() is not None:
                break
            if _port_open(port):
                up = True
                break
            time.sleep(0.15)
        if p.poll() is not None:
            rc = p.returncode
            _procs.pop(n, None)
            return False, {"error": "exited rc=%s (see %s)" % (rc, os.path.join(home, "server.log"))}
        return True, {"ok": 1, "running": sum(1 for m in SLOTS if _alive_locked(m)),
                      "port": port, "warming": not up}


def stop(n):
    """Stop slot n. Returns (ok, info_dict)."""
    with _lock:
        if n not in SLOTS:
            return False, {"error": "bad slot"}
        p = _procs.pop(n, None)
        killed = False
        if p is not None:
            try:
                os.killpg(os.getpgid(p.pid), 15)  # SIGTERM the whole group
                killed = True
            except (OSError, ProcessLookupError):
                try:
                    p.terminate()
                    killed = True
                except OSError:
                    pass
            for _ in range(30):
                if p.poll() is not None:
                    break
                time.sleep(0.1)
            if p.poll() is None:
                try:
                    os.killpg(os.getpgid(p.pid), 9)
                except (OSError, ProcessLookupError):
                    try:
                        p.kill()
                    except OSError:
                        pass
        # belt & braces: nothing of ours may keep holding the port
        port = slot_port(n)
        deadline = time.time() + 3.0
        while time.time() < deadline and _port_open(port):
            time.sleep(0.1)
        still = _port_open(port)
        if still and p is None:
            # an instance we didn't spawn (e.g. adopted) — kill by pattern
            try:
                subprocess.run(["pkill", "-f", r"opencode web .*--port %d( |$)" % port],
                               timeout=3, check=False)
                time.sleep(0.3)
                still = _port_open(port)
            except Exception:
                pass
        _last_used.pop(n, None)
        _sse_active.pop(n, None)
        return True, {"ok": 1, "killed": killed, "still_running": still}


# Per-slot client-side storage namespace. opencode persists draft sessions in
# IndexedDB ("opencode-drafts") and UI state in localStorage — both are scoped
# to the *origin*, so without this every slot on one domain would share them
# (drafts appearing in every server). The script runs before any module script
# and prefixes every IndexedDB / Storage key with oc<N>.
_STORAGE_SCOPE_BODY_TMPL = (
    '(function(){var P="oc%d.";try{'
    'var io=indexedDB.open.bind(indexedDB);'
    'indexedDB.open=function(n,v){return io(P+n,v);};'
    'if(indexedDB.deleteDatabase){var iddb=indexedDB.deleteDatabase.bind(indexedDB);'
    'indexedDB.deleteDatabase=function(n){return iddb(P+n);};}'
    'if(indexedDB.databases){var dbs=indexedDB.databases.bind(indexedDB);'
    'indexedDB.databases=function(){return dbs().then(function(l){var out=[];'
    'for(var i=0;i<l.length;i++){var d=l[i];if(!d||!d.name)continue;'
    'if(d.name.lastIndexOf(P,0)===0){out.push({name:d.name.slice(P.length),version:d.version});}'
    'else if(!(/^oc[0-9]+\\./).test(d.name)){out.push(d);}}'
    'return out;});};}'
    'var proto=Storage.prototype;'
    'var pg=proto.getItem,ps=proto.setItem,pr=proto.removeItem;'
    'proto.getItem=function(k){return pg.call(this,P+k);};'
    'proto.setItem=function(k,v){return ps.call(this,P+k,v);};'
    'proto.removeItem=function(k){return pr.call(this,P+k);};'
    '}catch(e){}})();'
)

def _storage_scope_body(n):
    return (_STORAGE_SCOPE_BODY_TMPL % n).encode("utf-8")

_SCOPE_HASHES = {}

def _storage_scope_hash(n):
    if n not in _SCOPE_HASHES:
        _SCOPE_HASHES[n] = base64.b64encode(
            hashlib.sha256(_storage_scope_body(n)).digest()).decode("ascii")
    return _SCOPE_HASHES[n]

def _allow_scope_inline(headers, n):
    """Add the sha256 of this slot's inline scope script to the upstream CSP
    (opencode denies inline scripts otherwise). Only mutates when a
    Content-Security-Policy header is present; otherwise nothing to do."""
    token = "'sha256-%s'" % _storage_scope_hash(n)
    for k in list(headers):
        if k.lower() != "content-security-policy":
            continue
        v = headers[k]
        m = re.search(r"script-src([^;]*)", v, re.I)
        if m:
            if token not in m.group(1):
                v = v[:m.end(1)] + " " + token + v[m.end(1):]
        else:
            v = v.rstrip("; ") + "; script-src " + token
        headers[k] = v
    return headers


def _inject_storage_scope(payload, n):
    script = b"<script>" + _storage_scope_body(n) + b"</script>"
    m = re.search(rb"<head[^>]*>", payload, re.I)
    if m:
        return payload[:m.end()] + script + payload[m.end():]
    return script + payload


def _rewrite_body(body, prefix):
    """Rewrite root-absolute URLs inside a text body so the SPA's API/asset
    calls stay inside this slot's /<b64>/ prefix.

    Route patterns are kept verbatim because the SPA uses them for
    client-side routing, never for network fetches: any literal whose
    remainder contains ':' is a route ('/session/:id?' etc.). Keeping them
    intact is required for the SolidJS router — whose base is /<b64> — to
    match. '/new-session' needs no rule: it is absent from _OC_NAMESPACES.
    """
    text = body.decode("utf-8", "replace")
    text = _LOCATION_HREF_RE.sub("url:location.origin", text)

    def repl(m):
        quote, ns, tail = m.groups()
        if ":" in tail:
            return m.group(0)
        return quote + prefix + "/" + ns + tail

    text = _PREFIX_RE.sub(repl, text)
    text = _ICON_RE.sub(lambda m: m.group(1) + prefix + "/", text)
    text = _CSS_URL_RE.sub("url(" + prefix + "/", text)
    return text.encode("utf-8")


def _strip_hop(headers):
    return {k: v for k, v in headers.items()
            if k.lower() not in _HOP_BY_HOP and k.lower() not in
            ("host", "content-length", "content-encoding", "accept-encoding")}


def proxy(handler, n, body=None, rest=None):
    """Reverse-proxy one request for slot n to the loopback upstream.

    `rest` is the path remainder after the /<b64> prefix ("/", "/assets/…").
    Returns True when the response has been (fully) handled.
    WebSocket upgrades are tunnelled byte-for-byte.
    """
    port = slot_port(n)
    prefix = slot_prefix(n)
    _touch(n)
    if not _port_open(port):
        # Start only the requested slot; never evict other running slots.
        ok, info = start(n)
        if not ok or not _port_open(port):
            _send_plain(handler, 503,
                        "opencode #%d is starting up (or failed to start) — "
                        "refresh in a few seconds; see /data/oc%d/server.log" % (n, n),
                        "text/plain; charset=utf-8")
            return True
    is_ws = (handler.headers.get("Upgrade", "").lower() == "websocket")
    p = urlparse_path(handler.path)
    bp = prefix
    if rest is None:
        m = re.match(r"^/([A-Za-z0-9_-]{4,64})(?=/|$)", p)
        rest = p[len(m.group(0)):] if m else "/"
    path = _SLASH_RUN.sub("/", rest) or "/"

    if path == "/" and p == bp and handler.command == "GET":
        _send_redirect(handler, bp + "/", handler.path)
        return True

    if is_ws:
        return _ws_tunnel(handler, port, path)

    qs = handler.path.partition("?")[2]
    target = path + (("?" + qs) if qs else "")

    hdrs = {}
    for k, v in handler.headers.items():
        lk = k.lower()
        if lk in _HOP_BY_HOP or lk in ("host", "content-length", "accept-encoding"):
            continue
        hdrs[k] = v
    hdrs["Host"] = "%s:%d" % (UP_HOST, port)
    hdrs["Accept-Encoding"] = "identity"
    hdrs["X-Forwarded-Prefix"] = prefix

    # Freshly spawned slots may hold the port open while their first boot
    # (instance init, model catalog) completes. Don't hang the browser for
    # minutes: cap the upstream wait, then offer an auto-refresh page.
    starting_page = (
        "<!doctype html><meta charset=utf-8>"
        "<meta http-equiv=refresh content=3>"
        "<title>opencode #%d</title>"
        "<body style='margin:0;display:grid;place-items:center;height:100vh;"
        "background:#0b0b0d;color:#9a9aa3;font-family:ui-sans-serif,system-ui,sans-serif'>"
        "<div style='text-align:center'><h2 style='color:#e6e6e6;font-weight:650'>opencode #%d is starting…</h2>"
        "<p>first boot can take half a minute — this page refreshes itself</p></div>"
        "</body>" % (n, n)).encode()

    try:
        conn = http.client.HTTPConnection(UP_HOST, port, timeout=20)
        conn.request(handler.command, target, body=body, headers=hdrs)
        resp = conn.getresponse()
    except (OSError, http.client.HTTPException):
        out_headers = {"Content-Type": "text/html; charset=utf-8",
                       "Cache-Control": "no-store",
                       "Content-Length": str(len(starting_page))}
        _send_head(handler, 503, out_headers, "text/html; charset=utf-8")
        if handler.command != "HEAD":
            _write_raw(handler, starting_page)
        return True

    ctype = resp.getheader("Content-Type", "")
    rewritable = any(t in ctype.lower() for t in _TEXTUAL)
    is_sse = "text/event-stream" in ctype.lower()
    out_headers = {}
    for k, v in resp.getheaders():
        lk = k.lower()
        if lk in _HOP_BY_HOP or lk in ("content-length", "content-encoding"):
            continue
        out_headers[k] = v

    if handler.command == "HEAD":
        # relay upstream headers verbatim; no body is read or rewritten
        up_len = resp.getheader("Content-Length")
        if up_len:
            out_headers["Content-Length"] = up_len
        if "text/html" in ctype.lower():
            out_headers["Set-Cookie"] = "ocslot=%d; Path=/; HttpOnly; SameSite=Lax" % n
        resp.read()
        conn.close()
        _send_head(handler, resp.status, out_headers, ctype)
        return True

    if is_sse:
        _sse_active[n] = _sse_active.get(n, 0) + 1
        _send_head(handler, resp.status, out_headers, ctype, sse_mode=True)
        try:
            buf = b""
            while True:
                chunk = resp.read1(65536)
                _touch(n)
                if not chunk:
                    if buf:
                        _write_raw(handler, _rewrite_body(buf, prefix))
                    break
                buf += chunk
                # SSE events are line-delimited; rewrite complete lines only, so
                # nothing is held back from the browser.
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    _write_raw(handler, _rewrite_body(line, prefix) + b"\n")
        except (OSError, http.client.HTTPException):
            pass
        finally:
            _sse_active[n] = max(0, _sse_active.get(n, 1) - 1)
            try:
                conn.close()
            except Exception:
                pass
        return True

    try:
        payload = resp.read()
    except (OSError, http.client.HTTPException):
        payload = b""
    finally:
        conn.close()

    if rewritable and payload:
        payload = _rewrite_body(payload, prefix)
    if "text/html" in ctype.lower():
        out_headers["Set-Cookie"] = "ocslot=%d; Path=/; HttpOnly; SameSite=Lax" % n
        if payload:
            payload = _inject_storage_scope(payload, n)
            _allow_scope_inline(out_headers, n)
    out_headers["Content-Length"] = str(len(payload))
    _send_head(handler, resp.status, out_headers, ctype)
    _write_raw(handler, payload)
    return True


def urlparse_path(path):
    return path.split("?", 1)[0]


def _send_head(handler, status, headers, ctype, sse_mode=False):
    handler.send_response(status)
    skip = {k.lower() for k in headers}
    for k, v in headers.items():
        handler.send_header(k, v)
    if "content-type" not in skip and ctype:
        handler.send_header("Content-Type", ctype)
    if sse_mode:
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("X-Accel-Buffering", "no")
    handler.end_headers()


def _write_raw(handler, data):
    try:
        handler.wfile.write(data)
        handler.wfile.flush()
    except OSError:
        pass


def _send_plain(handler, code, text, ctype="text/plain; charset=utf-8"):
    b = text.encode("utf-8")
    handler.send_response(code)
    handler.send_header("Content-Type", ctype)
    handler.send_header("Content-Length", str(len(b)))
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    handler.wfile.write(b)


def _send_redirect(handler, location, full_path):
    q = full_path.partition("?")[2]
    loc = location + (("?" + q) if q else "")
    b = ('<!doctype html><meta charset="utf-8"><script>location.replace(%s);</script>'
         % json.dumps(loc)).encode("utf-8")
    handler.send_response(302)
    handler.send_header("Content-Type", "text/html; charset=utf-8")
    handler.send_header("Content-Length", str(len(b)))
    handler.send_header("Location", loc)
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    handler.wfile.write(b)


def _ws_tunnel(handler, port, path, keep_host=False):
    """Byte-for-byte tunnel for a WebSocket upgrade (prefix already stripped).

    keep_host=True forwards the browser's original Host header instead of the
    loopback authority; apps that fence on the public authority need that."""
    qs = handler.path.partition("?")[2]
    target = path + (("?" + qs) if "?" not in path and qs else "")
    try:
        up = socket.create_connection((UP_HOST, port), timeout=20)
    except OSError:
        _send_plain(handler, 502, '{"ok":false,"err":"upstream"}', "application/json")
        return True
    raw = ["%s %s HTTP/1.1" % (handler.command, target)]
    for k, v in handler.headers.items():
        lk = k.lower()
        if lk in ("host", "content-length", "accept-encoding"):
            continue
        raw.append("%s: %s" % (k, v))
    if keep_host:
        # forward the browser's own authority; apps that fence on it need this
        raw.append("Host: %s" % (handler.headers.get("Host") or "%s:%d" % (UP_HOST, port)))
    else:
        raw.append("Host: %s:%d" % (UP_HOST, port))
    try:
        up.sendall(("\r\n".join(raw) + "\r\n\r\n").encode("latin-1"))
    except OSError:
        up.close()
        _send_plain(handler, 502, '{"ok":false,"err":"upstream"}', "application/json")
        return True
    cli = handler.connection

    def _push(sock, data, budget=180.0):
        """Write every byte to a NON-blocking peer.

        sendall() raises BlockingIOError (an OSError) as soon as the socket's
        send buffer is full, which silently tore down tunnels the moment a
        large frame (VNC framebuffer, 64 KiB+) arrived. Pump manually instead."""
        view = memoryview(data)
        end = time.time() + budget
        while view:
            try:
                n = sock.send(view)
            except (BlockingIOError, InterruptedError):
                left = end - time.time()
                if left <= 0:
                    raise OSError("peer stalled")
                select.select([], [sock], [], min(left, 0.5))
                continue
            if not n:
                raise OSError("peer closed")
            view = view[n:]

    try:
        cli.setblocking(False)
        up.setblocking(False)
        deadline = time.time() + 3600
        idle = 0
        while time.time() < deadline:
            r, _, _ = select.select([cli, up], [], [], 60)
            if not r:
                idle += 1
                if idle > 30:
                    break
                continue
            idle = 0
            for s in r:
                other = up if s is cli else cli
                try:
                    d = s.recv(262144)
                except (BlockingIOError, InterruptedError):
                    continue
                except OSError:
                    d = b""
                if not d:
                    return True
                try:
                    _push(other, d)
                except OSError:
                    return True
    finally:
        try:
            up.close()
        except OSError:
            pass
        handler.close_connection = True
    return True
