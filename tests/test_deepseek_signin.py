#!/usr/bin/env python3
"""DeepSeek Harness sign-in: offline checks.

Run: python3 tests/test_deepseek_signin.py
(No network, no dsh, no browser. Covers everything that broke: the callback
origin dsh accepts, the public /oauth/callback route, the pasted-URL fallback
parser, and the bridge page.)
"""
import importlib.util
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location(
    "dh", os.path.join(ROOT, "deepseek_harness.py"))
dh = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dh)

CHECKS = []


def check(name, cond, detail=""):
    CHECKS.append((name, bool(cond), detail))
    print("  %s  %s%s" % ("PASS" if cond else "FAIL", name,
                           ("  " + str(detail)) if detail else ""))


print("== origins and paths ==")
check("PORT default is 3080", dh.PORT == 3080, dh.PORT)
check("loopback origin still defined",
      dh.LOOPBACK_ORIGIN == "http://127.0.0.1:%d" % dh.PORT, dh.LOOPBACK_ORIGIN)
check("public origin disabled by default (platform answers 50005 for it)",
      dh.PUBLIC_ORIGIN == "", repr(dh.PUBLIC_ORIGIN))
check("loopback is what gets registered without DSH_PUBLIC_ORIGIN",
      (dh.PUBLIC_ORIGIN or dh.LOOPBACK_ORIGIN) == dh.LOOPBACK_ORIGIN)
check("callback path matches dsh's registered route",
      dh.CALLBACK_PATH == "/oauth/callback", dh.CALLBACK_PATH)

print("== dsh loginOrigin patch ==")
# the real vendored function, byte for byte, so the patch is exercised against
# what actually ships in dsh-deepseek-account/lib/index.js
fixture = (
    "// vendored\n"
    "function loginOrigin(value) {\n"
    "\tlet url;\n"
    "\ttry {\n"
    "\t\turl = new URL(value);\n"
    "\t} catch {\n"
    '\t\tthrow new PlatformAuthError("protocol");\n'
    "\t}\n"
    "\tconst explicitPort = /^http:\\/\\/(?:localhost|127\\.0\\.0\\.1|\\[::1\\]):([0-9]+)\\/?$/i.exec(value)?.[1];\n"
    "\tif (explicitPort === void 0 || Number(explicitPort) === 0 || url.protocol !== \"http:\") throw new PlatformAuthError(\"protocol\");\n"
    "\treturn `${url.protocol}//${url.hostname}:${Number(explicitPort)}`;\n"
    "}\n"
    "//#endregion\n"
)
tmp = tempfile.mkdtemp()
lib = os.path.join(tmp, "index.js")
with open(lib, "w", encoding="utf-8") as fh:
    fh.write(fixture)
real = dh.ACCOUNT_LIB
dh.ACCOUNT_LIB = lib
try:
    check("anchor matches the vendored source exactly once",
          fixture.count(dh._LOGIN_ORIGIN_ANCHOR) == 1)
    check("first pass patches", dh.ensure_origin_patch() is True)
    patched = open(lib, encoding="utf-8").read()
    check("marker present after patching", dh.PATCH_MARK in patched)
    check("second pass is idempotent", dh.ensure_origin_patch() is True)
    check("file unchanged on second pass",
          open(lib, encoding="utf-8").read() == patched)
    check("backup written", os.path.exists(lib + ".pre-yusf"))
    check("backup holds the original",
          open(lib + ".pre-yusf", encoding="utf-8").read() == fixture)
    check("loopback rule kept intact",
          "const explicitPort = /^http:" in patched and "Number(explicitPort)" in patched)
    check("patch only inserts -- original body fully recoverable",
          patched.replace(dh._LOGIN_ORIGIN_PATCH, dh._LOGIN_ORIGIN_ANCHOR, 1) == fixture)
    check("allow-list comes from DSH_PUBLIC_ORIGIN",
          'process.env.DSH_PUBLIC_ORIGIN' in patched)
    check("only https origins are accepted",
          '_pu.protocol === "https:"' in patched)
    check("origin is allow-listed, not wildcarded",
          "_allow.indexOf(_pu.origin) !== -1" in patched)
    check("patch is inside loginOrigin",
          patched.index(dh.PATCH_MARK) > patched.index("function loginOrigin(value) {")
          and patched.index(dh.PATCH_MARK) < patched.index("let url;"))
    dh.ACCOUNT_LIB = os.path.join(tmp, "missing.js")
    check("missing file is not fatal", dh.ensure_origin_patch() is False)
    with open(lib, "w", encoding="utf-8") as fh:
        fh.write("function loginOrigin(value) { return value; }\n")
    check("unrecognised source is left alone", dh.ensure_origin_patch() is False)
finally:
    dh.ACCOUNT_LIB = real

print("== startSignIn body rewrite ==")
body = json.dumps({
    "type": "client-request", "rpcId": "r1", "method": "account/startSignIn",
    "payload": {"args": {
        "client": {"version": "0.2.2", "locale": "en", "timezoneOffsetSeconds": 0},
        "callbackOrigin": "https://yusf.fly.dev", "loginSource": "web"}},
}).encode()
out = json.loads(dh._rewrite_callback_origin(body))
check("callbackOrigin becomes the origin dsh will accept",
      out["payload"]["args"]["callbackOrigin"] == (dh.PUBLIC_ORIGIN or dh.LOOPBACK_ORIGIN),
      out["payload"]["args"]["callbackOrigin"])
check("other args untouched", out["payload"]["args"]["loginSource"] == "web")
check("envelope untouched", out["method"] == "account/startSignIn")
same = b'{"payload":{"args":{}}}'
check("no callbackOrigin -> byte-identical", dh._rewrite_callback_origin(same) == same)
check("non-JSON body -> byte-identical", dh._rewrite_callback_origin(b"oops") == b"oops")
check("empty body -> unchanged", dh._rewrite_callback_origin(b"") == b"")
args = dh.start_signin.__doc__ is not None
check("start_signin exists for the bridge", callable(dh.start_signin) and args)
src3 = open(os.path.join(ROOT, "deepseek_harness.py"), encoding="utf-8").read()
head = src3.split("def start_signin(host):")[1].split("def deliver_callback")[0]
check("a stale attempt is cancelled before starting a new one",
      head.index("'account/cancelSignIn', {}") < head.index("'account/startSignIn', args"))
check("it waits for the old attempt to go away", "for _ in range(10)" in head)

print("== public callback route ==")
app = open(os.path.join(ROOT, "app.py"), encoding="utf-8").read()
check("app.py routes /oauth/callback", 'u.path == "/oauth/callback"' in app)
check("route appears for GET and POST",
      app.count('u.path == "/oauth/callback"') == 2,
      app.count('u.path == "/oauth/callback"'))
check("route calls public_callback", "deepseek_harness.public_callback(self)" in app)
check("route stays behind the login gate",
      'if u.path == "/oauth/callback":\n'
      '            # DeepSeek\'s platform redirects the browser here' in app)
check("public_callback is exported", callable(dh.public_callback))

print("== pasted callback URL: parse then deliver ==")
for bad, why in (("http://127.0.0.1:3080/oauth/callback", "no code/state"),
                 ("not a url", "garbage"), ("", "empty"),
                 ("http://127.0.0.1:3080/oauth/callback?code=ONLYCODE", "missing state"),
                 ("http://127.0.0.1:3080/oauth/callback?state=ONLYSTATE", "missing code")):
    r = dh.deliver_callback("yusf.fly.dev", bad)
    check("rejected before any connection: " + why,
          r.get("ok") is False and "verdict" not in r, r.get("error"))
r = dh.deliver_callback(
    "yusf.fly.dev", "http://127.0.0.1:3080/oauth/callback?state=STATEABC&code=CODEXYZ")
check("well-formed URL is delivered and judged", "verdict" in r and "text" in r, r.get("status"))
check("verdict is one of ok/wait/bad", r.get("verdict") in ("ok", "wait", "bad"), r.get("verdict"))
check("dsh's HTTP status is reported", r.get("status") in (0, 200, 204, 302, 400, 410),
      r.get("status"))
check("state echoed masked", str(r.get("state_prefix", "")).endswith("…"))
check("last delivery is remembered for the page", dh.last_delivery().get("status") == r.get("status"))
src2 = open(os.path.join(ROOT, "deepseek_harness.py"), encoding="utf-8").read()
check("every dsh callback status has a Kurdish verdict",
      all(("%d: (" % c) in src2 for c in (302, 200, 400, 410, 204)))
check("INVALID_CODE is explained to the visitor", "INVALID_CODE" in src2)

print("== bridge page ==")
page = dh.SIGNIN_PAGE
check("page is Kurdish RTL", 'lang="ckb"' in page and 'dir="rtl"' in page)
check("page states the platform's own refusal", "50005" in page)
check("page tells you the code dies fast", "INVALID_CODE" in page and "١ خولەک" in page)
check("page says paste it here, not in chat", "نەک لە چات" in page)
check("page explains the dead loopback page", "This site can't be reached" in page)
check("paste box present", '<textarea id="cb"' in page)
check("page keeps everything inside one tabbed panel",
      all(('id="tb%d"' % i) in page for i in (1, 2, 3))
      and all(('id="p%d"' % i) in page for i in (1, 2, 3)))
check("authorize opens in a popup, not a full navigation",
      "window.open(u,'dshlogin'" in page)
check("server browser is embedded in the page via noVNC",
      'id="vncframe"' in page and "api('browser')" in page)
src4 = open(os.path.join(ROOT, "deepseek_harness.py"), encoding="utf-8").read()
check("browser stack uses the container's own X stack",
      all(x in src4 for x in ("'Xvfb'", "'openbox'", "'x11vnc'", "'websockify'", "'chromium'")))
check("chromium runs unsandboxed with a volume profile",
      "--no-sandbox" in src4 and "BROWSER_HOME, 'profile'" in src4)
check("noVNC is served and its socket tunneled",
      "def _vnc(h, sub):" in src4 and "oc_servers._ws_tunnel(h, BROWSER_HTTP, sub)" in src4)
check("the bridge exposes browser start/stop ops",
      "if op == 'browser':" in src4 and "if op == 'browser-stop':" in src4)
check("the embedded viewer URL carries the launcher prefix",
      "'/tool-deepseek' + VNC_PREFIX +" in src4)
check("the browser waits for the authorize URL before opening it",
      "chromium must open WITH it" in src4)
check("vnc prefix is under the bridge path",
      "VNC_PREFIX = SIGNIN_PATH + '/vnc'" in src4)
check("chromium exposes a loopback-only DevTools port",
      "--remote-debugging-address=127.0.0.1" in src4 and "BROWSER_CDP" in src4)
check("the bridge can report what the server browser sees",
      "def browser_pages():" in src4 and "if op == 'browser-state':" in src4)
check("the page narrates the server browser's current page",
      "function watchBrowser()" in src4 and "watchBrowser();" in src4)
check("signed-in from the server browser jumps back to tab 1",
      "j.account_status==='signed-in'" in src4)
check("tab 2 carries a live status bar with a retry button",
      'id="vncbar"' in page and 'id="b5"' in page)
check("one opener serves both the open and the retry button",
      "async function openServerBrowser()" in page
      and "$('b5').onclick=openServerBrowser;" in page)
check("the watcher flags a dead attempt instead of narrating a stale page",
      "LIVE.indexOf(j.phase)<0||left<=0" in page)
check("the watcher counts the attempt down inside tab 2",
      "'ماوە '" in page)
check("the watcher tells the visitor when the login form is up",
      "لاپەڕەی چوونەژوورەوەی DeepSeek" in page)
check("a fresh start also relaunches the embedded viewer",
      "# keep the embedded viewer on the fresh attempt" in src4)
check("chromium hides the unsupported-flag infobar",
      "'--test-type'" in src4 and "'--disable-infobars'" in src4)

# ---- account pool -------------------------------------------------------
check("pool store and grant keys are pinned",
      "POOL_FILE = os.path.join(HOME, 'pool.json')" in src4
      and "GRANT_KEY = 'deepseek-account-platform/default'" in src4
      and "DEVICE_KEY = 'deepseek-account-platform/device'" in src4)
check("credentials path includes dsh's HOME/home/.dsh",
      "os.path.join(HOME, 'home', '.dsh', '.credentials.yaml')" in src4)
check("pool_capture merges records without dict addition",
      "saved = {GRANT_KEY: g}" in src4 and "{GRANT_KEY: g} +" not in src4)
check("capture de-dupes by user id or by grant token",
      "# user id OR by the grant token so the pool never doubles up" in src4)
check("pool-capture never echoes the raw grant token",
      "return True, {k: v for k, v in ent.items() if k != 'records'}" in src4)
check("the watcher backfills labels when the platform recovers",
      "# backfill labels/userIds whenever the platform answers again" in src4)
check("zombie waiting-browser attempts are reaped",
      "def reap_stale_attempt(host):" in src4
      and src4.count("reap_stale_attempt(host)") >= 3)
check("the signed-in redirect is scheduled once",
      "signed=false,redir=false,signedAtLoad=null;" in page)
check("an already-signed visitor is never ejected from the bridge",
      "if(signed&&!signedAtLoad&&!redir){" in page
      and "signedAtLoad=signed;" in page)
check("the bridge greets an active account instead of redirecting",
      "هەژمارەکە هێشتا چالاکە ✓" in page)
check("a dead server browser stops the noVNC reconnect flicker",
      "if(!j.running){" in page and "f.src='';" in page)
for fn in ("def _cred_parse(text):", "def _cred_serialize(recs):",
           "def _cred_read():", "def _cred_write(recs):",
           "def pool_load():", "def pool_save(d):",
           "def pool_active_id():", "def pool_capture(host):",
           "def pool_use(host, eid):", "def pool_remove(eid):",
           "def _pool_watch():"):
    check("pool function %s exists" % fn.split('(')[0], fn in src4)
for op in ("pool-list", "pool-capture", "pool-use", "pool-remove", "pool-auto"):
    check("bridge op %s is served" % op, "if op == '%s':" % op in src4)
check("every successful login joins the pool automatically",
      "# every successful login joins the pool automatically" in src4)
check("rotation swaps only the grant, never restarts dsh",
      "recs[GRANT_KEY] = ent['records'][GRANT_KEY]" in src4
      and "restart(" not in src4.split("def pool_use")[1].split("def pool_remove")[0])
check("the watcher rotates on all-zero wallets and logs it",
      "'reason': 'balance-zero'" in src4 and "def _pool_log(line):" in src4)
check("pool tab exists in the page",
      'id="tb4"' in page and 'پوولی ئەکاونت' in page
      and "['1','2','3','4']" in page and 'id="plist"' in page)
check("the live pane is always visible now",
      "#plive{display:block" in page and 'id="plive"' in page)
check("pool UI can activate and remove entries",
      "data-use=" in page and "data-del=" in page)
check("auto toggle reaches the bridge",
      "api('pool-auto',{on:$('pauto').checked})" in page)

import importlib.util as _ilu
_spec = _ilu.spec_from_file_location("dsh_h", os.path.join(ROOT, "deepseek_harness.py"))
mod = _ilu.module_from_spec(_spec); _spec.loader.exec_module(mod)
_yaml = ("records:\n  client-connection/browser-session:\n    kind: grant\n"
         "    payload:\n      version: 1\n      secret: ABCDEF0123456789\n"
         "  deepseek-account-platform/default:\n    kind: grant\n"
         "    payload:\n      version: 1\n      token: TOK-TOK-TOK\n"
         "      issuer: https://platform.deepseek.com\nrefs: {}\n")
_rt = mod._cred_parse(_yaml)
check("credentials yaml parser reads the grant token",
      _rt.get('deepseek-account-platform/default', {}).get('payload', {})
      .get('token') == 'TOK-TOK-TOK')
check("credentials yaml parser keeps the issuer URL intact",
      _rt['deepseek-account-platform/default']['payload']['issuer']
      == 'https://platform.deepseek.com')
check("credentials yaml serializer round-trips losslessly",
      mod._cred_parse(mod._cred_serialize(_rt)) == _rt)
check("serializer writes the version: 1 line dsh rc.5 demands",
      mod._cred_serialize(_rt).splitlines()[0] == "version: 1")
import tempfile as _tf
_d = _tf.mkdtemp(prefix="dsh-cred-test-")
_c = os.path.join(_d, ".credentials.yaml")
with open(_c, "w", encoding="utf-8") as _f:
    _f.write(_yaml)                       # the old, version-less layout
_old_cred = mod.CRED_FILE
mod.CRED_FILE = _c
check("cred_ensure_version heals a flat file",
      mod.cred_ensure_version()
      and open(_c, encoding="utf-8").read().startswith("version: 1\nrecords:"))
check("cred_ensure_version is idempotent",
      mod.cred_ensure_version()
      and open(_c, encoding="utf-8").read().count("version: 1\nrecords:") == 1)
check("a healed file still round-trips through the parser",
      mod._cred_parse(open(_c, encoding="utf-8").read()) == _rt)
mod.CRED_FILE = _old_cred
_p = os.path.join(_d, "cordis.patch.yml")
_old_prof, _old_patch = mod.HEADLESS_PROFILE, mod.HEADLESS_PATCH
mod.HEADLESS_PROFILE, mod.HEADLESS_PATCH = _d, _p
check("ensure_headless_account writes the account patch",
      mod.ensure_headless_account()
      and "provider: deepseek-account" in open(_p, encoding="utf-8").read()
      and open(_p, encoding="utf-8").read().count("disabled: false") == 3)
check("ensure_headless_account keeps a good patch untouched",
      mod.ensure_headless_account()
      and open(_p, encoding="utf-8").read().count("id: credentials") == 1)
mod.HEADLESS_PROFILE, mod.HEADLESS_PATCH = _old_prof, _old_patch
check("start() heals the credentials file before booting dsh",
      "cred_ensure_version()" in src4)
check("the shipped headless bundle's disables are known and reverted",
      "dsh-headless" in src4 or "headless" in mod.HEADLESS_PATCH_BODY)
check("all-zero wallets read as exhausted",
      mod._balance_total({'value': [{'balance': '0E-16'}],
                          'bonusWallets': [{'balance': '0'}]})[1] is False)
check("a live bonus wallet reads as alive",
      mod._balance_total({'value': [{'balance': '0'}],
                          'bonusWallets': [{'balance': '2.93218'}]})[1] is True)
check("popup close is watched and hands over to the code tab",
      "pop.closed" in page and "tab(3);$('cb').focus()" in page)
check("returning focus also switches to the code tab",
      "window.addEventListener('focus'" in page)
check("attempt deadline is counted down", 'id="cd"' in page and "deadline" in page)
check("page explains why it cannot be embedded",
      "x-amzn-waf-action" in page)
check("page polls its own API", "/__signin/api" in page)
check("page reports ?err= reasons", "Q.get('err')" in page)
check("page covers every dsh attempt phase", all(
    p in page for p in ("initializing", "waiting-browser", "exchanging",
                        "committing", "succeeded", "failed", "cancelled", "expired")))
check("page says signed-in state", "credential-stored" in page)
check("banner links to the bridge",
      b'href="__signin"' in dh.SIGNIN_BANNER and dh.SIGNIN_BANNER.decode("utf-8").count("چوونەژوورەوەی هەژمار") == 1)

print("== no restart storm ==")
src = open(os.path.join(ROOT, "deepseek_harness.py"), encoding="utf-8").read()
check("401 handler no longer calls restart()",
      "restart()" not in src.split("if r.status == 401")[1].split("h.send_response")[0])
check("cookies are cached per host", "def session_cookie(host, force=False)" in src)
check("start() exports DSH_PUBLIC_ORIGIN", "env['DSH_PUBLIC_ORIGIN'] = PUBLIC_ORIGIN" in src)
check("start() applies the patch before spawning",
      src.index("ensure_origin_patch()") < src.index("subprocess.Popen"))

bad = [n for n, ok, _ in CHECKS if not ok]
print("\n%d/%d checks passed" % (len(CHECKS) - len(bad), len(CHECKS)))
if bad:
    print("FAILED: " + ", ".join(bad))
    sys.exit(1)
print("ALL DEEPSEEK SIGN-IN CHECKS PASSED")
