#!/usr/bin/env python3
"""yusf.fly.dev — five isolated opencode web servers behind one login.

What this app is (and is not):
  * NO ROOT Terminal. Nothing but the opencode slots and the login gate.
  * "/" is the launcher: five entries ("سێرڤەری ١ … ٥"), live status,
    up to 5 running at once, without automatic eviction, all behind TERM_PASS.
  * /oc1../oc5 302-redirect to each slot's native b64 URL
    (/<base64url("/data/ocN")>/…), which the proxy then forwards to the
    slot's own loopback opencode (port 4100 + N).
  * Each slot is fully isolated: its own port, its own HOME / config /
    data under /data/ocN. No shared state between slots.
  * Slots auto-start on first visit. Opening another slot never stops one.
  * Everything is behind the same TERM_PASS cookie login (/login).
"""
import json
import os
from threading import Thread
import secrets
import desktop
import freellm_router
import kilo_desktop
import devin_desktop
import vscode_desktop
import cyberstrike_desktop
import android_desktop
import extra_desktops
import codex_desktop
import codex_web
import deepseek_harness
import cursor_web
import antigravity_web
import claude_desktop
import opencode_desktop
import ubuntu_desktop
import webterm_web
import threading
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
# Only these exact files are served, no traversal possible.
_STATIC_FILES = {
    "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json", "no-cache"),
    "/manus-routes.json": ("manus-routes.json", "application/json", "no-cache"),
    "/sw.js": ("sw.js", "text/javascript; charset=utf-8", "no-cache"),
    "/favicon-64.png": ("icons/favicon-64.png", "image/png", "public, max-age=86400"),
    "/favicon-32.png": ("icons/favicon-32.png", "image/png", "public, max-age=86400"),
    "/icons/icon-192.png": ("icons/icon-192.png", "image/png", "public, max-age=604800"),
    "/icons/icon-512.png": ("icons/icon-512.png", "image/png", "public, max-age=604800"),
    "/icons/icon-maskable-512.png": ("icons/icon-maskable-512.png", "image/png", "public, max-age=604800"),
    "/icons/apple-touch-icon.png": ("icons/apple-touch-icon.png", "image/png", "public, max-age=604800"),
}
def _icon_assets():
    """Serve card icons with a content stamp and a short cache.

    They were shipped as `public, max-age=604800`: a browser that had once
    downloaded an old mark kept showing it for a week no matter what we
    deployed. The URL now carries ?v=<mtime+size> so a new file is a new URL,
    and the file itself is only cached briefly.
    """
    out = {}
    for name in ("vscode", "androidstudio", "opencode", "cyberstrike"):
        out["/icons/icon-%s.svg" % name] = ("icon-%s.svg" % name, "image/svg+xml")
    for name in ("qoder", "devin", "kilo", "antigravity", "codex", "deepai",
                 "deepseek", "goose", "ohmypi", "orca", "qwencoder", "opencode",
                 "cursor", "claude", "ubuntu"):
        out["/icons/icon-%s.png" % name] = ("icon-%s.png" % name, "image/png")
    return out


ICON_ASSETS = _icon_assets()


def icon_stamp(name):
    """Short cache-buster for one icon file (empty when it is missing)."""
    rel = None
    for url, (fname, _ct) in ICON_ASSETS.items():
        if fname == name:
            rel = fname
            break
    if not rel:
        return ""
    try:
        st = os.stat(os.path.join(STATIC_DIR, rel))
        return "%x%x" % (int(st.st_mtime), st.st_size)
    except OSError:
        return ""


def icon_url(name):
    stamp = icon_stamp(name)
    return "/icons/%s?v=%s" % (name, stamp) if stamp else "/icons/%s" % name


for _url, (_fname, _ctype) in ICON_ASSETS.items():
    _STATIC_FILES[_url] = (_fname, _ctype, "public, max-age=300, must-revalidate")


def _bake_icon_stamps(html):
    """Resolve every `?v=__STAMP__` to that file's real mtime+size stamp."""
    import re as _re

    def _one(m):
        name = m.group(1)
        return 'src="/icons/%s?v=%s"' % (name, icon_stamp(name) or "0")

    html = _re.sub(r'src="/icons/(icon-[a-z]+\.(?:png|svg))\?v=__STAMP__"', _one, html)

    def _one_js(m):
        return '/icons/%s?v=%s' % (m.group(1), icon_stamp(m.group(1)) or '0')

    return _re.sub(r'/icons/(icon-[a-z]+\.(?:png|svg))\?v=__ICONSTAMP_[a-z]+__', _one_js, html)



LAUNCHER_PAGE_BAKED = None  # filled in right after LAUNCHER_PAGE is defined

# ── every desktop, one list ────────────────────────────────────────────────
# The VNC page must show *all* graphical machines, not a hand-picked three.
_DESK_SPECS = [
    # key,      n,  title,              kind,                  home,                       vnc,  page or None
    ("kilo",     7,  "Kilo Desktop",     "X11 · port 5901",     ("KILO_HOME", "/data/kilo"),                       "127.0.0.1:5901", None),
    ("codex",    8,  "Codex Web",        "web",                 None,                       None, "/codex-web/"),
    ("devin",    9,  "Devin Desktop",    "X11 · port 5903",     ("DEVIN_HOME", "/data/devin-desktop"),             "127.0.0.1:5903", None),
    ("vscode",  10,  "VS Code Desktop",  "X11 · port 5904",     ("VSCODE_HOME", "/data/vscode-desktop"),            "127.0.0.1:5904", None),
    ("android", 11,  "Android Studio",   "X11 · port 5905",     ("ANDROID_DESKTOP_HOME", "/data/android-desktop"),   "127.0.0.1:5905", None),
    ("deepai",  12,  "DeepAI Code",      "X11 · port 5912",     ("EXTRA_HOME", "/data/extra-desktops/deepai"),     "127.0.0.1:5912", None),
    ("qoder",   13,  "Qoder IDE",        "X11 · port 5913",     ("EXTRA_HOME", "/data/extra-desktops/qoder"),      "127.0.0.1:5913", None),
    ("orca",    15,  "Orca",             "X11 · port 5915",     ("EXTRA_HOME", "/data/extra-desktops/orca"),       "127.0.0.1:5915", None),
    ("qwencoder", 16, "Qwen Coder",      "X11 · port 5916",     ("EXTRA_HOME", "/data/extra-desktops/qwencoder"),  "127.0.0.1:5916", None),
    ("goose",   17,  "Goose",            "X11 · port 5917",     ("EXTRA_HOME", "/data/extra-desktops/goose"),      "127.0.0.1:5917", None),
    ("antigravity", 18, "Antigravity CLI", "web",                None,                       None, "/tool-antigravity/"),
    ("deepseek", 19, "DeepSeek Harness", "API key sign-in · 3080", None,                    "127.0.0.1:3080", "/tool-deepseek/"),
    ("cursor",  20,  "Cursor Web",       "web",                 None,                       None, "/tool-cursor/"),
    ("claude",  21,  "Claude Code",   "X11 · Ubuntu 24.04 · port 5920", ("CLAUDE_HOME", "/data/claude-desktop"), "127.0.0.1:5920", None),
    ("opencode", 22, "OpenCode Desktop", "X11 · Ubuntu 24.04 · port 5921", ("OPENCODE_HOME", "/data/opencode-desktop"), "127.0.0.1:5921", None),
    ("ubuntu", 23, "Ubuntu Desktop", "XFCE · TigerVNC · port 5922", ("UBUNTU_DESKTOP_HOME", "/data/ubuntu-desktop"), "127.0.0.1:5922", None),
    ("cyberstrike", 24, "CyberStrike Desktop", "X11 · port 5905", ("CYBERSTRIKE_HOME", "/data/cyberstrike"), "127.0.0.1:5905", None),
]


def _is_running(key, n):
    try:
        if key == "desktop":return bool(desktop.running())
        if key == "kilo":   return bool(kilo_desktop.running())
        if key == "codex":  return bool(codex_desktop.running())
        if key == "devin":  return bool(devin_desktop.running())
        if key == "vscode": return bool(vscode_desktop.running())
        if key == "android":return bool(android_desktop.running())
        if key == "deepseek":return bool(deepseek_harness.running())
        if key == "cursor":  return bool(cursor_web.running())
        if key == "claude":  return bool(claude_desktop.running())
        if key == "opencode": return bool(opencode_desktop.running())
        if key == "ubuntu": return bool(ubuntu_desktop.running())
        if key == "cyberstrike": return bool(cyberstrike_desktop.running())
        if key == "antigravity": return bool(antigravity_web.running())
        return bool(extra_desktops.running(n))
    except Exception:
        return False


def _read_pw(spec):
    env, default = spec
    base = os.environ.get(env) if env else None
    base = base or default
    try:
        with open(os.path.join(base, ".vnc_password")) as fh:
            return fh.read().strip()
    except OSError:
        return ""


def desktops_payload():
    out = []
    for key, n, title, kind, home, vnc, page in _DESK_SPECS:
        running = _is_running(key, n)
        out.append({
            "key": key, "n": n, "title": title, "kind": kind,
            "running": running,
            "vnc": vnc if running else "",
            "password": _read_pw(home) if (running and home) else "",
            "page": page,
        })
    return out

VNC_PAGE = """<!doctype html>
<html lang="ckb" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>VNC · هەموو دێسکتۆپەکان</title>
<link rel="manifest" href="/manifest.webmanifest">
<meta name="theme-color" content="#0a0a0c">
<link rel="icon" href="/icons/icon-orca.png" type="image/png">
<style>
  :root{color-scheme:dark;--bg:#08080a;--panel:#101015;--panel2:#0c0c11;--line:#1f1f28;
    --hk:#4fd1c5;--ink:#f2f2f6;--dim:#8d8d99;--dim2:#6a6a78;--acc:#4fd1c5;--acc2:#0ea5e9;--r:16px}
  *{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
  body{margin:0;min-height:100vh;color:var(--ink);
    font-family:"Noto Naskh Arabic","Noto Kufi Arabic",ui-sans-serif,system-ui,-apple-system,sans-serif;
    background:radial-gradient(1000px 560px at 86% -10%,rgba(79,209,197,.12),transparent 60%),
               radial-gradient(820px 480px at 4% -6%,rgba(14,165,233,.10),transparent 62%),#08080a;
    background-attachment:fixed}
  .wrap{max-width:760px;margin:0 auto;padding:26px 16px 44px}
  header{text-align:center;margin-bottom:20px}
  .brand{display:inline-flex;align-items:center;gap:8px;padding:5px 13px;border-radius:999px;
    background:rgba(255,255,255,.04);border:1px solid rgba(255,255,255,.08);font-size:11px;color:var(--dim)}
  .brand .lg{width:14px;height:14px;border-radius:5px;background:linear-gradient(135deg,var(--acc),var(--acc2));
    box-shadow:0 0 12px rgba(79,209,197,.55)}
  h1{margin:14px 0 5px;font-size:clamp(21px,5.6vw,26px);font-weight:700}
  .sub{margin:0;font-size:12.5px;color:var(--dim);line-height:1.95}
  .pill{display:inline-flex;align-items:center;gap:7px;margin-top:12px;padding:6px 13px;border-radius:999px;
    font-size:11.5px;background:var(--panel);border:1px solid var(--line);color:#bdbdc8}
  .dot{width:8px;height:8px;border-radius:50%;background:#45454f;flex:none}
  .dot.on{background:#34d399;box-shadow:0 0 9px rgba(52,211,153,.85)}
  .dot.warn{background:#fbbf24;box-shadow:0 0 9px rgba(251,191,36,.75)}

  .sect{display:flex;align-items:center;gap:10px;margin:24px 2px 12px}
  .sect h2{margin:0;font-size:12.5px;font-weight:700;color:#cfcfd8;white-space:nowrap}
  .sect .rule{height:1px;flex:1;background:linear-gradient(90deg,var(--line),transparent)}
  .sect .n{font-size:10.5px;color:var(--dim2);padding:2px 8px;border-radius:999px;border:1px solid var(--line)}

  .box{background:var(--panel);border:1px solid var(--line);border-radius:var(--r);padding:15px 16px;margin-bottom:12px}
  .box h3{margin:0 0 4px;font-size:13px;font-weight:700;display:flex;align-items:center;gap:8px}
  .box p{margin:0;font-size:11.5px;color:var(--dim);line-height:1.95}

  /* desktop cards */
  .grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:11px}
  @media (min-width:700px){.grid{grid-template-columns:repeat(3,minmax(0,1fr))}}
  .dc{position:relative;background:linear-gradient(180deg,rgba(255,255,255,.045),rgba(255,255,255,.012));
    border:1px solid var(--line);border-radius:15px;padding:14px 13px 13px;overflow:hidden}
  .dc::after{content:"";position:absolute;inset:-45% -45% auto auto;width:130px;height:130px;border-radius:50%;
    background:radial-gradient(circle,rgba(79,209,197,.15),transparent 68%);opacity:0;transition:opacity .25s}
  .dc:hover::after{opacity:1}
  .dc .top{display:flex;align-items:center;gap:8px;margin-bottom:9px;flex-wrap:wrap}
  .dc .ico{width:34px;height:34px;border-radius:10px;display:grid;place-items:center;flex:none;
    background:#0b0b0f;border:1px solid #1d1d26;overflow:hidden}
  .dc .ico img{width:34px;height:34px;display:block}
  .dc .nm{flex:1;min-width:0}
  .dc .nm{flex:1 1 90px}
  .dc .nm b{display:block;font-size:12px;font-weight:700;line-height:1.35;direction:ltr;text-align:right;
    overflow-wrap:anywhere}
  .dc .nm span{font-size:9.5px;color:var(--dim2);direction:ltr;display:block;text-align:right;
    margin-top:1px;letter-spacing:.2px}
  .dc .st{flex:none}
  .dc .st{display:inline-flex;align-items:center;gap:5px;font-size:10px;font-weight:600;
    padding:3px 8px;border-radius:999px;background:#131319;border:1px solid #23232d;color:var(--dim)}
  .dc .st.on{color:#a7f3d0;background:rgba(52,211,153,.09);border-color:rgba(52,211,153,.24)}
  .dc .st .d{width:5px;height:5px;border-radius:50%;background:#45454f}
  .dc .st.on .d{background:#34d399}
  .rows{margin-top:10px;display:flex;flex-direction:column;gap:6px}
  .r{display:flex;align-items:center;justify-content:space-between;gap:8px;
    background:var(--panel2);border:1px solid #1b1b23;border-radius:9px;padding:6px 9px}
  .r .lb{font-size:9.5px;color:var(--dim2);letter-spacing:.2px}
  .r code{direction:ltr;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:11.5px;
    color:#b7f7ee;letter-spacing:.3px}
  .r code.empty{color:#55555f}
  .acts{display:flex;gap:7px;margin-top:10px}
  .btn{flex:1;padding:9px 8px;border-radius:10px;border:1px solid #26262f;background:#14141a;color:var(--ink);
    font-size:11.5px;font-weight:650;cursor:pointer;font-family:inherit;transition:.15s;text-align:center;
    text-decoration:none;display:block}
  .btn:hover{background:#1b1b22;border-color:#33333f}
  .btn.pri{background:linear-gradient(180deg,#f1f1f5,#d9d9e2);color:#0b0b0d;border-color:#fff}
  .btn.pri:hover{filter:brightness(1.04)}
  .btn.off{color:#ffb3a2;border-color:#5c2b38;background:radial-gradient(circle at 50% 30%,#331820,#1b0e13);
    display:inline-flex;align-items:center;justify-content:center;padding:0;min-width:52px;
    box-shadow:0 4px 14px -7px rgba(0,0,0,.9),inset 0 1px 0 rgba(255,255,255,.06)}
  .btn.off svg{width:22px;height:22px;display:block}
  .btn.off:hover{box-shadow:0 0 0 4px rgba(229,72,77,.14),inset 0 1px 0 rgba(255,255,255,.08)}
  .btn.off:hover{background:#241016;border-color:#5c2b38}
  .btn[disabled]{opacity:.5;cursor:default}
  .spin{width:11px;height:11px;border-radius:50%;border:2px solid rgba(0,0,0,.25);
    border-top-color:#0b0b0d;display:inline-block;vertical-align:-1px;margin-inline-end:5px;animation:sp .7s linear infinite}
  @keyframes sp{to{transform:rotate(360deg)}}

  .kv{display:flex;align-items:center;justify-content:space-between;gap:10px;margin-top:9px;
    background:var(--panel2);border:1px solid #1b1b23;border-radius:10px;padding:9px 11px}
  .kv span{font-size:10.5px;color:var(--dim2)}
  .kv code{direction:ltr;font-family:ui-monospace,Menlo,monospace;font-size:12px;color:#b7f7ee}

  ol.steps{margin:8px 0 0;padding-inline-start:18px;font-size:11.5px;color:var(--dim);line-height:2.1}
  ol.steps b{color:#dcdce4}
  .tabs{display:flex;gap:7px;margin:12px 0 0;flex-wrap:wrap}
  .tab{padding:7px 12px;border-radius:9px;font-size:11px;font-weight:600;cursor:pointer;
    background:#12121a;border:1px solid #22222c;color:var(--dim);font-family:inherit}
  .tab.act{background:#e9e9ef;color:#0b0b0d;border-color:#fff}
  .foot{text-align:center;margin-top:18px;font-size:11.5px}
  .foot a{color:#6f6f7c;text-decoration:none}
  .foot a:hover{color:var(--ink)}
</style>
</head>
<body>
<div id="dragon" aria-hidden="true">
  <svg viewBox="0 0 640 640" xmlns="http://www.w3.org/2000/svg">
    <path d="M96 214c58-34 118-44 168-22 26 11 44 31 52 54 5 15 3 30-5 43-8 12-21 19-36 20-19 1-34-9-40-25-4-11-2-23 6-31 6-6 14-9 22-8"/>
    <path d="M232 176c14-30 40-52 74-58 26-5 52 1 72 16 16 12 26 29 28 48 2 17-3 34-14 46-9 10-22 16-36 16"/>
    <path d="M166 300c8 34 30 62 62 78 34 17 74 18 110 3"/>
    <path d="M338 262l40-30 10 42-34 20"/>
    <path d="M132 246c-24 6-44 22-54 44-10 24-8 51 6 73"/>
    <path d="M84 363c22 30 56 48 94 50"/>
    <path d="M420 300c18 18 28 42 27 67"/>
    <circle cx="330" cy="206" r="6" fill="#ff2a4a" stroke="none"/>
  </svg>
</div>
<canvas id="mx"></canvas>
<div id="grid"></div>
<div id="scan"></div>
<div id="beam"></div>
<button class="themebtn" id="themebtn" type="button" title="شەو / ڕۆژ" aria-label="شەو / ڕۆژ">
  <svg id="thicon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round">
    <circle cx="12" cy="12" r="4.2"/><path d="M12 2.6v2M12 19.4v2M2.6 12h2M19.4 12h2M5.2 5.2l1.4 1.4M17.4 17.4l1.4 1.4M18.8 5.2l-1.4 1.4M6.6 17.4l-1.4 1.4"/>
  </svg>
</button>
<div class="wrap">
  <header>
    <div class="brand"><span class="lg"></span> yusf.fly.dev</div>
    <h1>VNC و Tailscale</h1>
    <p class="sub">هەموو دێسکتۆپەکان لە یەک شوێن · ناونیشان و پاسوۆردی هەر کام</p>
    <span class="pill"><span class="dot" id="tdot"></span><span id="tstate">پشکنینی Tailscale…</span></span>
  </header>

  <div class="sect"><h2>دێسکتۆپەکان</h2><span class="rule"></span><span class="n" id="dcnt">…</span></div>
  <div class="grid" id="dgrid">
    <div class="dc" style="height:150px;opacity:.5"></div>
    <div class="dc" style="height:150px;opacity:.5"></div>
  </div>

  <div class="sect"><h2>ناونیشانی Tailscale</h2><span class="rule"></span></div>
  <div class="box">
    <div class="kv"><span>ناونیشانی نۆد</span><code id="ip">…</code></div>
    <div class="kv"><span>ناوی ئامێر</span><code id="host">…</code></div>
    <div class="kv"><span>دۆخی Tailscale</span><code id="tst">…</code></div>
    <a class="btn pri" id="login" target="_blank" rel="noopener noreferrer" hidden
       style="margin-top:11px">بەستنەوەی Tailscale ↗</a>
  </div>

  <div class="sect"><h2>چۆن لە مۆبایل بە VNC ببەستێیتەوە</h2><span class="rule"></span></div>
  <div class="box">
    <ol class="steps">
      <li>لە مۆبایل <b>Tailscale</b> دابمەزرێنە و بە هەژماری کاروان بچۆ ژوورەوە.</li>
      <li>لە Play Store <b>VNC Viewer</b> (RealVNC) دابمەزرێنە.</li>
      <li>ناونیشانی سەرەوە دابنێ: <code style="font-size:10.5px">100.112.174.17:59XX</code> — ژمارەی پۆرتی هەر دێسکتۆپێک لە کارتەکەیدایە.</li>
      <li>پاسوۆردەکەی کارتەکە بنووسە. (٨ پیتە، وەک <code style="font-size:10.5px">113bf83a</code>)</li>
    </ol>
    <p style="margin-top:9px;color:#6f6f7c">تێبینی: پاسوۆرد تەنها کاتێک دەردەکەوێت کە دێسکتۆپەکە چالاک بێت.</p>
  </div>

  <div class="foot"><a href="/">گەڕانەوە بۆ سێرڤەرەکان</a></div>
</div>
<script>
const ICONS = {
kilo:'/icons/icon-kilo.png?v=__ICONSTAMP_kilo__',
  codex:'/icons/icon-codex.png?v=__ICONSTAMP_codex__', devin:'/icons/icon-devin.png?v=__ICONSTAMP_devin__',
  vscode:'/icons/icon-vscode.svg?v=__ICONSTAMP_vscode__', android:'/icons/icon-androidstudio.svg?v=__ICONSTAMP_androidstudio__',
  deepai:'/icons/icon-deepai.png?v=__ICONSTAMP_deepai__', qoder:'/icons/icon-qoder.png?v=__ICONSTAMP_qoder__',
  ohmypi:'/icons/icon-ohmypi.png?v=__ICONSTAMP_ohmypi__', orca:'/icons/icon-orca.png?v=__ICONSTAMP_orca__',
  qwencoder:'/icons/icon-qwencoder.png?v=__ICONSTAMP_qwencoder__', goose:'/icons/icon-goose.png?v=__ICONSTAMP_goose__',
  antigravity:'/icons/icon-antigravity.png?v=__ICONSTAMP_antigravity__', deepseek:'/icons/icon-deepseek.png?v=__ICONSTAMP_deepseek__',
  cursor:'/icons/icon-cursor.png?v=__ICONSTAMP_cursor__',
  claude:'/icons/icon-claude.png?v=__ICONSTAMP_claude__', opencode:'/icons/icon-opencode.png?v=__ICONSTAMP_opencode__',
  ubuntu:'/icons/icon-ubuntu.png?v=__ICONSTAMP_ubuntu__',
};
let DESKS = [];

function card(d){
  const on = !!d.running;
  return `<div class="dc" data-key="${d.key}">
    <div class="top">
      <span class="ico"><img src="${ICONS[d.key] || '/icons/icon-deepseek.png'}" alt=""></span>
      <span class="nm"><b>${d.title}</b><span>${d.kind}</span></span>
      <span class="st ${on?'on':''}"><span class="d"></span>${on?'چالاکە':'کوژاوەتەوە'}</span>
    </div>
    <div class="rows">
      <div class="r"><span class="lb">پۆرت</span><code>${d.vnc || '—'}</code></div>
      <div class="r"><span class="lb">پاسوۆرد</span><code class="${d.password?'':'empty'}">${d.password || 'سەرەتا چالاکی بکە'}</code></div>
    </div>
    <div class="acts">
      <button class="btn pri" data-act="open" data-key="${d.key}">${d.vnc ? 'کردنەوە ↗' : 'دەستپێکردن'}</button>
      ${d.running ? `<button class="btn off" data-act="stop" data-key="${d.key}" title="کوژاندنەوە" aria-label="کوژاندنەوە"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M12 3.2v8.6"/><path d="M6.6 6.4a7.6 7.6 0 1 0 10.8 0"/></svg></button>` : ''}
    </div>
  </div>`;
}

function render(){
  const g = document.getElementById('dgrid');
  const running = DESKS.filter(d => d.running).length;
  document.getElementById('dcnt').textContent = running + ' لە ' + DESKS.length + ' چالاکە';
  g.innerHTML = DESKS.map(card).join('');
  g.querySelectorAll('button[data-act]').forEach(b => {
    b.addEventListener('click', async () => {
      const key = b.dataset.key;
      if (b.dataset.act === 'open') {
        const d = DESKS.find(x => x.key === key);
        if (d.page) { location.href = d.page; return; }
        b.disabled = true; b.innerHTML = '<span class="spin"></span> چاوەڕوان بە…';
        try {
          const r = await fetch('/api/desktop-start', {method:'POST',
            headers:{'Content-Type':'application/json'}, body: JSON.stringify({n: d.n})});
          if (r.ok) refresh();
          else { b.disabled = false; b.textContent = 'دووبارە هەوڵ بدە'; }
        } catch(_) { b.disabled = false; b.textContent = 'دووبارە هەوڵ بدە'; }
      } else {
        b.disabled = true;
        try {
          await fetch('/api/stop', {method:'POST', headers:{'Content-Type':'application/json'},
            body: JSON.stringify({n: DESKS.find(x => x.key === key).n})});
        } catch(_) {}
        refresh();
      }
    });
  });
}

async function refresh(){
  try {
    const r = await fetch('/api/vnc-all', {cache:'no-store'});
    const j = await r.json();
    DESKS = j.desktops || [];
    render();
    document.getElementById('ip').textContent = j.ip ? j.ip : 'چاوەڕوانی پەیوەندی';
    document.getElementById('host').textContent = j.hostname || 'yusf-antigravity';
    document.getElementById('tstate').textContent = j.state === 'Running' ? 'Tailscale پەیوەستە ✓' : (j.state || '…');
    document.getElementById('tst').textContent = j.state || '…';
    const d = document.getElementById('tdot');
    d.classList.toggle('on', j.state === 'Running');
    d.classList.toggle('warn', j.state && j.state !== 'Running');
    const a = document.getElementById('login');
    a.hidden = !(j.login && j.login.startsWith('https://login.tailscale.com/'));
    if (!a.hidden) a.href = j.login;
  } catch(e) { /* keep the last render */ }
}
refresh(); setInterval(refresh, 5000);
</script>
</body>
</html>
"""

try:
    import oc_servers
    OC_IMPORT_ERROR = None
except Exception as e:  # pragma: no cover
    oc_servers = None
    OC_IMPORT_ERROR = e

PORT = int(os.environ.get("PORT", "8080"))
LOGIN_USER = os.environ.get("TERM_USER", "yusf")
LOGIN_PASS = os.environ.get("TERM_PASS")
if not LOGIN_PASS:
    raise SystemExit("Set TERM_PASS before starting.")
SESSION = secrets.token_hex(16)

LOGIN_PAGE = """<!doctype html>
<html lang="en" dir="ltr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>yusf — login</title>
<link rel="manifest" href="/manifest.webmanifest">
<meta name="theme-color" content="#0b0b0d">
<link rel="icon" href="/favicon-64.png" sizes="64x64" type="image/png">
<link rel="apple-touch-icon" href="/icons/apple-touch-icon.png">
<style>
  :root { color-scheme: dark; }
  * { box-sizing: border-box; }
  body { margin: 0; min-height: 100vh; display: grid; place-items: center;
         background: #0b0b0d; color: #e6e6e6; font-family: ui-sans-serif, system-ui, sans-serif; }
  .card { width: min(360px, 92vw); padding: 28px 26px; background: #131316;
          border: 1px solid #26262b; border-radius: 14px; box-shadow: 0 20px 60px rgba(0,0,0,.5); }
  h1 { margin: 0 0 2px; font-size: 20px; letter-spacing: .5px; font-weight: 650; }
  p.sub { margin: 0 0 18px; font-size: 12px; color: #8a8a93; }
  label { display: block; font-size: 11px; color: #9a9aa3; margin: 12px 0 4px; text-transform: uppercase; letter-spacing: 1px; }
  input { width: 100%; padding: 10px 12px; border-radius: 9px; border: 1px solid #2c2c33;
          background: #0e0e11; color: #f0f0f0; font-size: 14px; outline: none; }
  input:focus { border-color: #3d3d46; }
  button { width: 100%; margin-top: 18px; padding: 11px; border: 0; border-radius: 9px;
           background: #e6e6e6; color: #111; font-weight: 650; font-size: 14px; cursor: pointer; }
  button:hover { background: #ffffff; }
  .err { margin-top: 12px; min-height: 16px; color: #ff7b72; font-size: 12px; text-align: center; }
</style>
</head>
<body>
  <form class="card" id="f">
    <h1>yusf</h1>
    <p class="sub">five isolated opencode servers — /oc1 … /oc5</p>
    <label for="u">username</label>
    <input id="u" name="u" autocomplete="username" value="yusf" required>
    <label for="p">password</label>
    <input id="p" name="p" type="password" autocomplete="current-password" required autofocus>
    <button type="submit">log in</button>
    <div class="err" id="err"></div>
  </form>
<script>
const f = document.getElementById('f'), err = document.getElementById('err');
f.addEventListener('submit', async (e) => {
  e.preventDefault(); err.textContent = '';
  try {
    const r = await fetch('/login', { method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ u: f.u.value, p: f.p.value }) });
    if (r.ok) { location.replace('/'); return; }
    err.textContent = 'wrong username or password';
  } catch (_) { err.textContent = 'network error'; }
});
</script>
</body>
</html>
"""


LAUNCHER_PAGE = """<!doctype html>
<html lang="ckb" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>سێرڤەرەکان · yusf</title>
<link rel="manifest" href="/manifest.webmanifest">
<meta name="theme-color" content="#0a0a0c">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<link rel="icon" href="/favicon-64.png" sizes="64x64" type="image/png">
<style>
  :root{
    color-scheme:dark;
    --bg:#08080a; --panel:#111114; --panel2:#0d0d10; --line:#22222a;
    --ink:#f2f2f5; --dim:#8f8f9b; --dim2:#6b6b78;
    --accent:#4fd1c5; --accent2:#0ea5e9;
    --r:18px;
  }
  *{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
  html,body{margin:0;padding:0}
  body{
    min-height:100vh;color:var(--ink);
    font-family:"Noto Naskh Arabic","Noto Kufi Arabic",ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif;
    background:
      radial-gradient(1100px 620px at 85% -12%,rgba(79,209,197,.13),transparent 60%),
      radial-gradient(900px 520px at 8% -6%,rgba(14,165,233,.11),transparent 62%),
      linear-gradient(180deg,#0a0a0d 0%,#08080a 42%,#060608 100%);
    background-attachment:fixed;
  }
  .wrap{max-width:940px;margin:0 auto;padding:30px 18px 46px}

  /* ── header ───────────────────────────────────────────── */
  header{text-align:center;margin-bottom:26px}
  .brand{display:inline-flex;align-items:center;gap:9px;padding:6px 14px;border-radius:999px;
    background:rgba(255,255,255,.04);border:1px solid rgba(255,255,255,.08);
    font-size:11.5px;letter-spacing:.6px;color:var(--dim);backdrop-filter:blur(6px)}
  .brand .lg{width:15px;height:15px;border-radius:5px;
    background:linear-gradient(135deg,var(--accent),var(--accent2));box-shadow:0 0 14px rgba(79,209,197,.55)}
  h1{margin:16px 0 6px;font-size:clamp(24px,6vw,31px);font-weight:700;letter-spacing:-.2px;
    background:linear-gradient(180deg,#fff,#b9b9c6);-webkit-background-clip:text;background-clip:text;color:transparent}
  .sub{margin:0;font-size:13px;color:var(--dim);line-height:1.9}
  .stats{display:flex;justify-content:center;gap:8px;margin-top:15px;flex-wrap:wrap}
  .stat{display:flex;align-items:center;gap:7px;padding:7px 12px;border-radius:12px;
    background:var(--panel);border:1px solid var(--line);font-size:12px;color:var(--dim)}
  .stat b{color:var(--ink);font-variant-numeric:tabular-nums}
  .live{width:7px;height:7px;border-radius:50%;background:var(--accent);
    box-shadow:0 0 0 0 rgba(79,209,197,.6);animation:pulse 2s infinite}
  @keyframes pulse{70%{box-shadow:0 0 0 7px rgba(79,209,197,0)}100%{box-shadow:0 0 0 0 rgba(79,209,197,0)}}

  /* ── section titles ───────────────────────────────────── */
  .sect{display:flex;align-items:center;gap:10px;margin:26px 2px 13px}
  .sect h2{margin:0;font-size:13px;font-weight:700;letter-spacing:.4px;color:#cfcfd8;white-space:nowrap}
  .sect .rule{height:1px;flex:1;background:linear-gradient(90deg,var(--line),transparent)}
  .sect .n{font-size:11px;color:var(--dim2);padding:2px 8px;border-radius:999px;border:1px solid var(--line)}

  /* ── card grids ───────────────────────────────────────── */
  .grid{display:grid;gap:13px;grid-template-columns:repeat(3,minmax(0,1fr))}
  @media (max-width:660px){.grid{grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}}
  .grid.opencode{grid-template-columns:repeat(3,minmax(0,1fr))}
  @media (max-width:640px){.grid.opencode{grid-template-columns:repeat(2,minmax(0,1fr))}}

  .card{position:relative;display:flex;flex-direction:column;align-items:center;text-align:center;
    padding:20px 12px 15px;border-radius:var(--r);text-decoration:none;color:inherit;
    background:linear-gradient(180deg,rgba(255,255,255,.045),rgba(255,255,255,.012));
    border:1px solid var(--line);overflow:hidden;
    transition:transform .18s ease,border-color .18s ease,box-shadow .18s ease}
  .card::after{content:"";position:absolute;inset:-40% -40% auto auto;width:150px;height:150px;border-radius:50%;
    background:radial-gradient(circle,rgba(79,209,197,.16),transparent 68%);opacity:0;transition:opacity .25s}
  /* hacker frame: neon corner brackets that light up on hover */
  .card::before{content:"";position:absolute;inset:0;border-radius:inherit;pointer-events:none;
    background:
      linear-gradient(90deg,var(--hk) 0 16px,transparent 16px) top left/16px 1.5px no-repeat,
      linear-gradient(180deg,var(--hk) 0 16px,transparent 16px) top left/1.5px 16px no-repeat,
      linear-gradient(270deg,var(--hk) 0 16px,transparent 16px) top right/16px 1.5px no-repeat,
      linear-gradient(180deg,var(--hk) 0 16px,transparent 16px) top right/1.5px 16px no-repeat,
      linear-gradient(90deg,var(--hk) 0 16px,transparent 16px) bottom left/16px 1.5px no-repeat,
      linear-gradient(0deg,var(--hk) 0 16px,transparent 16px) bottom left/1.5px 16px no-repeat,
      linear-gradient(270deg,var(--hk) 0 16px,transparent 16px) bottom right/16px 1.5px no-repeat,
      linear-gradient(0deg,var(--hk) 0 16px,transparent 16px) bottom right/1.5px 16px no-repeat;
    opacity:.30;transition:opacity .25s ease}
  .card:hover::before{opacity:1}
  .card:hover{transform:translateY(-3px);border-color:#33333f;
    box-shadow:0 16px 40px rgba(0,0,0,.55),0 0 22px -6px rgba(79,209,197,.42),inset 0 0 24px -14px rgba(79,209,197,.9)}
  .card:hover::after{opacity:1}
  /* slow scare-scan across every card */
  @keyframes hk-scan{0%{transform:translateY(-120%)}100%{transform:translateY(320%)}}
  .card>span.hkscan{position:absolute;left:0;right:0;height:42px;pointer-events:none;
    background:linear-gradient(180deg,transparent,rgba(79,209,197,.055),transparent);
    animation:hk-scan 7s linear infinite;opacity:0;transition:opacity .3s}
  .card:hover>span.hkscan{opacity:1}
  .card:active{transform:scale(.985)}
  /* FreeLLMAPI: one real button per opencode server, not a run of digits */
  .apiwide{align-items:flex-start;flex-direction:row}
  /* in RTL the icon was being sized against the column flow and collapsed */
  .apiwide>.ico{width:52px;height:52px;border-radius:15px;margin:2px 0 0;flex:none;align-self:flex-start}
  .apiwide>.ico svg{width:26px;height:26px;display:block}
  .apiwide>.gx{flex:1;min-width:0;text-align:right}
  .apirow{display:flex;flex-wrap:wrap;gap:8px;margin-top:11px}
  .apibtn{display:flex;flex-direction:column;align-items:center;gap:3px;min-width:66px;
    padding:9px 10px 7px;border-radius:13px;text-decoration:none;flex:none;
    background:linear-gradient(160deg,rgba(79,209,197,.14),rgba(14,165,233,.07));
    border:1px solid rgba(79,209,197,.30);color:var(--ink);
    box-shadow:0 4px 14px -9px rgba(0,0,0,.9),inset 0 1px 0 rgba(255,255,255,.07);
    transition:transform .18s ease,box-shadow .18s ease,border-color .18s ease}
  .apibtn i{font-style:normal;font-size:17px;font-weight:800;line-height:1;color:#c9fff8;
    text-shadow:0 0 14px rgba(79,209,197,.75)}
  .apibtn b{font-size:9.5px;font-weight:600;color:var(--dim);white-space:nowrap}
  .apibtn:hover{transform:translateY(-2px);border-color:rgba(79,209,197,.62);
    box-shadow:0 10px 22px -12px rgba(0,0,0,.95),0 0 0 1px rgba(79,209,197,.28),inset 0 1px 0 rgba(255,255,255,.12)}
  .apibtn:active{transform:translateY(0)}
  body.light .apibtn{background:linear-gradient(160deg,rgba(13,148,136,.10),rgba(2,132,199,.05));
    border-color:rgba(13,148,136,.30)}
  body.light .apibtn i{color:#0f766e;text-shadow:none}

  .ico{width:70px;height:70px;border-radius:20px;display:grid;place-items:center;margin-bottom:13px;
    background:#0c0c10;border:1px solid rgba(255,255,255,.10);overflow:hidden;flex:none;
    box-shadow:0 6px 18px -8px rgba(0,0,0,.85),inset 0 1px 0 rgba(255,255,255,.08);
    position:relative;transition:transform .22s ease,box-shadow .22s ease}
  .card:hover .ico{transform:translateY(-2px) scale(1.04);
    box-shadow:0 12px 26px -10px rgba(0,0,0,.9),0 0 0 1px rgba(79,209,197,.35),inset 0 1px 0 rgba(255,255,255,.12)}
  .ico img{width:70px;height:70px;display:block;object-fit:cover}
  .ico svg{width:34px;height:34px}
  body.light .ico{background:#fff;border-color:rgba(0,0,0,.10);
    box-shadow:0 6px 16px -8px rgba(20,30,40,.35),inset 0 1px 0 rgba(255,255,255,.9)}
  .t{font-size:14px;font-weight:700;letter-spacing:.1px;line-height:1.45}
  .t em{display:block;font-style:normal;font-size:10.5px;font-weight:500;color:var(--dim);margin-top:3px;letter-spacing:.2px}
  .badge{display:inline-flex;align-items:center;gap:5px;margin-top:10px;padding:3.5px 9px;border-radius:999px;
    font-size:10.5px;font-weight:600;background:#131318;border:1px solid #23232c;color:var(--dim);
    font-variant-numeric:tabular-nums}
  .badge .d{width:6px;height:6px;border-radius:50%;background:#45454f;flex:none}
  .badge.on{color:#a7f3d0;background:rgba(52,211,153,.09);border-color:rgba(52,211,153,.24)}
  .badge.on .d{background:#34d399;box-shadow:0 0 8px rgba(52,211,153,.8)}
  /* external download card */
  .card.ext{background:linear-gradient(150deg,#0a160a,#0d120d);border-color:rgba(0,255,65,.22)}
  .card.ext:hover{border-color:#00ff41;box-shadow:0 0 22px rgba(0,255,65,.18)}
  .card.ext .ico img{filter:drop-shadow(0 0 8px rgba(0,255,65,.45))}
  .card.ext .t{color:#e6ffee}
  .badge .d.ext{background:#00ff41;box-shadow:0 0 8px rgba(0,255,65,.7)}
  body.light .card.ext{background:linear-gradient(150deg,#e9fff0,#e3f8ea);border-color:rgba(0,140,40,.3)}
  .num{position:absolute;top:9px;inset-inline-start:10px;font-size:10px;font-weight:700;color:#4a4a56;
    font-variant-numeric:tabular-nums;letter-spacing:.5px}
  .kill{position:absolute;top:9px;inset-inline-end:9px;width:44px;height:44px;border-radius:50%;
    display:grid;place-items:center;background:radial-gradient(circle at 50% 30%,#331820,#1b0e13);
    border:1.5px solid #5c2b38;color:#ffb3a2;cursor:pointer;padding:0;
    box-shadow:0 4px 14px -6px rgba(0,0,0,.9),inset 0 1px 0 rgba(255,255,255,.06);
    transition:transform .16s ease,background .16s ease,border-color .16s ease,box-shadow .16s ease}
  .kill svg{width:22px;height:22px;display:block}
  .kill:hover{background:radial-gradient(circle at 50% 30%,#3d1520,#22101a);border-color:#7a3547;
    color:#ffc2b6;box-shadow:0 0 0 4px rgba(229,72,77,.12);transform:scale(1.06)}
  .kill:active{transform:scale(.94)}
  .kill[hidden]{display:none}

  /* ── wide rows (VNC help / free LLM) ──────────────────── */
  .wide{display:flex;align-items:center;gap:12px;padding:15px 16px;border-radius:var(--r);
    background:var(--panel);border:1px solid var(--line);text-decoration:none;color:inherit}
  .wide:hover{border-color:#33333f}
  .wide .ico{width:38px;height:38px;margin:0;border-radius:11px}
  .wide .ico img{width:38px;height:38px}
  .wide .gx{flex:1}
  .wide .gx b{display:block;font-size:13.5px}
  .wide .gx span{font-size:11px;color:var(--dim)}

  /* ── terminal launcher (top of apps) ─────────────────── */
  .term-launch{position:relative;display:flex;align-items:center;gap:16px;padding:18px 20px;
    border-radius:16px;text-decoration:none;color:#dcdce4;overflow:hidden;
    background:linear-gradient(115deg,#06120a 0%,#04100a 40%,#07180d 100%);
    border:1px solid rgba(0,255,65,.35);
    box-shadow:0 0 0 1px rgba(0,255,65,.08),0 8px 30px rgba(0,255,65,.12),inset 0 0 30px rgba(0,255,65,.05)}
  .term-launch::before{content:"";position:absolute;left:-30%;top:0;height:100%;width:60%;
    background:linear-gradient(90deg,transparent,rgba(0,255,65,.14),transparent);
    transform:skewX(-18deg);animation:tlseep 6s linear infinite;pointer-events:none}
  @keyframes tlseep{0%{left:-60%}100%{left:130%}}
  .term-launch::after{content:"";position:absolute;inset:0;border-radius:inherit;pointer-events:none;
    background:repeating-linear-gradient(0deg,transparent 0 2px,rgba(0,0,0,.16) 2px 3px);opacity:.5}
  .term-launch>span.hkscan{position:absolute;left:0;right:0;top:0;height:50%;pointer-events:none;
    background:linear-gradient(180deg,rgba(0,255,65,.18),transparent);opacity:.6}
  .term-launch:hover{border-color:#00ff41;transform:translateY(-2px);
    box-shadow:0 0 0 1px rgba(0,255,65,.25),0 12px 40px rgba(0,255,65,.25),inset 0 0 40px rgba(0,255,65,.09)}
  .term-launch .tlico{flex:none;width:58px;height:58px;filter:drop-shadow(0 0 10px rgba(0,255,65,.5))}
  .term-launch .tlico svg{width:58px;height:58px}
  .term-launch .tx{flex:1;min-width:0;position:relative;z-index:2}
  .term-launch .tx b{display:block;font-family:ui-monospace,Menlo,Consolas,monospace;font-size:15px;
    letter-spacing:1.5px;color:#00ff41;text-shadow:0 0 8px rgba(0,255,65,.6)}
  .term-launch .tx em{display:block;font-style:normal;font-size:11.5px;color:var(--dim);margin-top:2px}
  .term-launch .tx .livestats{display:inline-flex;align-items:center;gap:6px;margin-top:7px;
    font-family:ui-monospace,Menlo,Consolas,monospace;font-size:10.5px;color:#00ff41;
    padding:3px 9px;border-radius:999px;background:rgba(0,255,65,.1);border:1px solid rgba(0,255,65,.3)}
  .term-launch .tx .ld{width:7px;height:7px;border-radius:50%;background:#00ff41;box-shadow:0 0 8px #00ff41;animation:tlpulse 1.4s ease-in-out infinite}
  @keyframes tlpulse{0%,100%{opacity:.5}50%{opacity:1}}
  .term-launch .go{flex:none;font-size:12px;color:#00ff41;font-weight:700;position:relative;z-index:2;
    padding:7px 13px;border-radius:9px;border:1px solid rgba(0,255,65,.4);background:rgba(0,255,65,.08);
    transition:.2s}
  .term-launch:hover .go{background:rgba(0,255,65,.2);border-color:#00ff41;box-shadow:0 0 12px rgba(0,255,65,.4)}
  body.light .term-launch{background:linear-gradient(115deg,#e9fff0 0%,#e3f8ea 100%);border-color:rgba(0,140,40,.4)}
  body.light .term-launch .tx b,body.light .term-launch .tx .livestats,body.light .term-launch .go{color:#008f24}

  /* ── note / footer ────────────────────────────────────── */
  .note{margin-top:24px;padding:15px 17px;border-radius:var(--r);background:var(--panel2);
    border:1px solid var(--line);font-size:11.5px;line-height:2;color:var(--dim)}
  .note b{color:#dcdce4}
  .note a{color:var(--accent)}
  .foot{text-align:center;margin-top:22px;font-size:11.5px}
  .foot a{color:var(--dim2);text-decoration:none}
  .foot a:hover{color:var(--ink)}
  .skel{height:132px;border-radius:var(--r);background:linear-gradient(100deg,#111116 30%,#17171d 50%,#111116 70%);
    background-size:200% 100%;animation:sk 1.3s infinite;border:1px solid var(--line)}
  @keyframes sk{to{background-position:-200% 0}}


  /* ── animated "hacker" backdrop ─────────────────────────────────────── */
  #dragon{position:fixed;inset:0;z-index:0;pointer-events:none;
    display:grid;place-items:center;overflow:hidden}
  #dragon svg{width:min(178vh,178vw);height:min(178vh,178vw);opacity:.20;
    filter:drop-shadow(0 0 60px rgba(255,42,74,.7)) saturate(1.6);
    animation:dragon-breathe 13s ease-in-out infinite}
  #dragon path{fill:none;stroke:#ff3555;stroke-width:3.2;stroke-linecap:round;stroke-linejoin:round;
    stroke-dasharray:1400;stroke-dashoffset:1400;animation:dragon-draw 9s ease-out forwards,
      dragon-glow 5.5s ease-in-out 2s infinite}
  @keyframes dragon-draw{to{stroke-dashoffset:0}}
  @keyframes dragon-glow{0%,100%{filter:drop-shadow(0 0 5px rgba(255,42,74,.85))}
    50%{filter:drop-shadow(0 0 20px rgba(255,42,74,1))}}
  @keyframes dragon-breathe{0%,100%{transform:scale(1) rotate(-2deg);opacity:.18}
    50%{transform:scale(1.05) rotate(2deg);opacity:.26}}
  body.light #dragon svg{opacity:.10;filter:drop-shadow(0 0 34px rgba(220,38,38,.40))}

  /* faster, brighter green code rain, plus a second red layer */
  #mx{position:fixed;inset:0;z-index:0;pointer-events:none;opacity:.46;
      mask-image:linear-gradient(180deg,#000 0%,#000 62%,transparent 100%);
      -webkit-mask-image:linear-gradient(180deg,#000 0%,#000 62%,transparent 100%)}
  #grid{position:fixed;inset:0;z-index:0;pointer-events:none;opacity:.28;
      background-image:linear-gradient(rgba(79,209,197,.10) 1px,transparent 1px),
                       linear-gradient(90deg,rgba(79,209,197,.10) 1px,transparent 1px);
      background-size:44px 44px;
      mask-image:radial-gradient(70% 55% at 50% 0%,#000 0%,transparent 78%);
      -webkit-mask-image:radial-gradient(70% 55% at 50% 0%,#000 0%,transparent 78%)}
  #scan{position:fixed;inset:0;z-index:1;pointer-events:none;opacity:.5;
      background:repeating-linear-gradient(0deg,rgba(0,0,0,0) 0 2px,rgba(0,0,0,.22) 2px 4px)}
  #beam{position:fixed;left:0;right:0;height:180px;z-index:1;pointer-events:none;
      background:linear-gradient(180deg,transparent,rgba(79,209,197,.11),transparent);
      animation:beam 9s linear infinite}
  @keyframes beam{0%{top:-200px}100%{top:110%}}
  .wrap{position:relative;z-index:2}
  body.light #mx{opacity:.16}
  body.light #scan{opacity:.25}
  body.light #grid{opacity:.35;background-image:linear-gradient(rgba(13,148,136,.12) 1px,transparent 1px),linear-gradient(90deg,rgba(13,148,136,.12) 1px,transparent 1px)}

  /* day / night switch */
  .themebtn{position:fixed;top:12px;inset-inline-end:12px;z-index:70;width:42px;height:42px;border-radius:14px;
    display:grid;place-items:center;background:rgba(19,19,24,.86);border:1px solid #2b2b35;color:#e6e6ee;
    cursor:pointer;backdrop-filter:blur(10px);box-shadow:0 8px 24px rgba(0,0,0,.45);transition:.2s}
  .themebtn:hover{border-color:#3f3f4d;transform:translateY(-1px)}
  .themebtn svg{width:19px;height:19px}
  body.light{--bg:#eef1f6;--panel:#ffffff;--panel2:#f4f6fa;--line:#dbe0ea;--ink:#131722;--dim:#5b6478;--dim2:#8590a3;
    background:radial-gradient(1000px 560px at 86% -10%,rgba(13,148,136,.14),transparent 60%),
               radial-gradient(820px 480px at 4% -6%,rgba(37,99,235,.10),transparent 62%),#eef1f6;color:#131722}
  body.light .card{background:linear-gradient(180deg,#fff,#f7f9fc);border-color:#dbe0ea}
  body.light .badge{background:#f1f4f9;border-color:#dde3ee;color:#5b6478}
  body.light .pill,body.light .stat,body.light .wide,body.light .note{background:#fff;border-color:#dbe0ea}
  body.light h1{background:linear-gradient(180deg,#111,#3d4557);-webkit-background-clip:text;background-clip:text;color:transparent}
  body.light .themebtn{background:#fff;border-color:#d7dde8;color:#23303f}
  body.light .sheet{background:linear-gradient(180deg,#fff,#f6f8fc);border-color:#dbe0ea}
  body.light .sheet h3,body.light .sheet p{color:#131722}
  body.light .sheet .nm{color:#000}


  /* ── phones: roomy, thumb-friendly, still tidy ──────────────────────── */
  /* phones: two servers per row, with a big easy-to-hit stop button */
  @media (max-width:430px){
    .wrap{padding:16px 10px 30px}
    h1{font-size:25px}
    .sub{font-size:11.5px;line-height:1.8}
    .grid,.grid.opencode{grid-template-columns:repeat(2,minmax(0,1fr));gap:11px}
    .card{padding:13px 11px 11px;flex-direction:column;align-items:center;text-align:center;gap:7px;
      border-radius:16px}
    .ico{width:56px;height:56px;border-radius:16px;margin:0}
    .ico img{width:56px;height:56px}
    .card:hover .ico{transform:none}
    .t{flex:none;font-size:13px;line-height:1.45;font-weight:700;
      display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
    .t em{display:none}
    .badge{margin:0;font-size:10px;padding:5px 10px;border-radius:999px;gap:5px;white-space:nowrap}
    .badge .d{width:6px;height:6px}
    .num{position:absolute;top:7px;inset-inline-start:9px;font-size:11px;opacity:.8}
    .kill{position:absolute;top:7px;inset-inline-end:7px;width:40px;height:40px;flex:none;
      border-radius:50%;border-width:1.5px;background:radial-gradient(circle at 50% 30%,#331820,#170c10);
      box-shadow:0 5px 16px -6px rgba(0,0,0,.95),inset 0 1px 0 rgba(255,255,255,.07)}
    .kill svg{width:20px;height:20px}
    .kill:active{transform:scale(.9)}
    .card::before{opacity:.55}
    .hkscan{display:none}
    .sect h2{font-size:12px}
    .sheet{border-radius:24px 24px 0 0;padding:22px 18px calc(22px + env(safe-area-inset-bottom))}
    .btn{padding:14px;font-size:14px}
    .stat{font-size:11.5px;padding:8px 12px}
    .themebtn{width:40px;height:40px;top:10px;inset-inline-end:10px}
  }

  /* ── confirm sheet ────────────────────────────────────── */
  .sheet-bg{position:fixed;inset:0;background:rgba(4,4,6,.72);backdrop-filter:blur(6px);
    display:grid;place-items:end center;z-index:60;padding:0 0 0}
  .sheet-bg[hidden]{display:none}
  @media (min-width:640px){.sheet-bg{place-items:center;padding:20px}}
  .sheet{width:min(430px,100%);background:linear-gradient(180deg,#16161b,#101014);
    border:1px solid #2a2a34;border-radius:22px 22px 0 0;padding:24px 20px calc(20px + env(safe-area-inset-bottom));
    box-shadow:0 -20px 60px rgba(0,0,0,.6);animation:rise .26s cubic-bezier(.2,.9,.3,1)}
  @media (min-width:640px){.sheet{border-radius:22px;padding-bottom:22px}}
  @keyframes rise{from{transform:translateY(16px);opacity:.6}to{transform:none;opacity:1}}
  .sheet .grab{width:38px;height:4px;border-radius:99px;background:#33333f;margin:-8px auto 16px}
  @media (min-width:640px){.sheet .grab{display:none}}
  .sheet h3{margin:0 0 6px;font-size:16px;font-weight:700}
  .sheet p{margin:0;font-size:12.5px;line-height:1.95;color:var(--dim)}
  .sheet .nm{color:var(--ink);font-weight:700}
  .acts{display:flex;gap:10px;margin-top:20px}
  .btn{flex:1;padding:12px;border-radius:13px;border:1px solid #2a2a34;background:#15151a;color:var(--ink);
    font-size:13.5px;font-weight:650;cursor:pointer;font-family:inherit;transition:.15s}
  .btn:hover{background:#1b1b22}
  .btn.danger{background:linear-gradient(180deg,#e5484d,#c9363b);border-color:#f16a6e;color:#fff;
    box-shadow:0 8px 24px rgba(229,72,77,.28)}
  .btn.danger:hover{filter:brightness(1.06)}
  .btn[disabled]{opacity:.55;cursor:default}
  .spin{width:13px;height:13px;border-radius:50%;border:2px solid rgba(255,255,255,.35);
    border-top-color:#fff;display:inline-block;vertical-align:-2px;margin-inline-end:7px;animation:sp .7s linear infinite}
    #dragon{position:fixed;inset:0;z-index:0;pointer-events:none;
    display:grid;place-items:center;overflow:hidden}
  #dragon svg{width:min(150vh,150vw);height:min(150vh,150vw);opacity:.14;
    filter:drop-shadow(0 0 46px rgba(255,42,74,.55)) saturate(1.5);
    animation:dragon-breathe 13s ease-in-out infinite}
  #dragon path{fill:none;stroke:#ff2a4a;stroke-width:2.4;stroke-linecap:round;stroke-linejoin:round;
    stroke-dasharray:1400;stroke-dashoffset:1400;animation:dragon-draw 9s ease-out forwards,
      dragon-glow 5.5s ease-in-out 2s infinite}
  @keyframes dragon-draw{to{stroke-dashoffset:0}}
  @keyframes dragon-glow{0%,100%{filter:drop-shadow(0 0 5px rgba(255,42,74,.85))}
    50%{filter:drop-shadow(0 0 20px rgba(255,42,74,1))}}
  @keyframes dragon-breathe{0%,100%{transform:scale(1) rotate(-1.5deg);opacity:.13}
    50%{transform:scale(1.045) rotate(1.5deg);opacity:.19}}
  body.light #dragon svg{opacity:.085;filter:drop-shadow(0 0 30px rgba(220,38,38,.35))}

@keyframes sp{to{transform:rotate(360deg)}}
</style>
</head>
<body>
<div id="dragon" aria-hidden="true">
  <svg viewBox="0 0 640 640" xmlns="http://www.w3.org/2000/svg">
    <path d="M96 214c58-34 118-44 168-22 26 11 44 31 52 54 5 15 3 30-5 43-8 12-21 19-36 20-19 1-34-9-40-25-4-11-2-23 6-31 6-6 14-9 22-8"/>
    <path d="M232 176c14-30 40-52 74-58 26-5 52 1 72 16 16 12 26 29 28 48 2 17-3 34-14 46-9 10-22 16-36 16"/>
    <path d="M166 300c8 34 30 62 62 78 34 17 74 18 110 3"/>
    <path d="M338 262l40-30 10 42-34 20"/>
    <path d="M132 246c-24 6-44 22-54 44-10 24-8 51 6 73"/>
    <path d="M84 363c22 30 56 48 94 50"/>
    <path d="M420 300c18 18 28 42 27 67"/>
    <circle cx="330" cy="206" r="6" fill="#ff2a4a" stroke="none"/>
  </svg>
</div>
<canvas id="mx"></canvas>
<div id="grid"></div>
<div id="scan"></div>
<div id="beam"></div>
<button class="themebtn" id="themebtn" type="button" title="شەو / ڕۆژ" aria-label="شەو / ڕۆژ">
  <svg id="thicon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round">
    <circle cx="12" cy="12" r="4.2"/><path d="M12 2.6v2M12 19.4v2M2.6 12h2M19.4 12h2M5.2 5.2l1.4 1.4M17.4 17.4l1.4 1.4M18.8 5.2l-1.4 1.4M6.6 17.4l-1.4 1.4"/>
  </svg>
</button>
<div class="wrap">
  <header>
    <div class="brand"><span class="lg"></span> yusf.fly.dev</div>
    <h1>سێرڤەرەکان</h1>
    <p class="sub">یەک دۆمەین · هەموو ئامراز و دێسکتۆپەکان · دەستپێکردن و کوژاندنەوە بە یەک کلیک</p>
    <div class="stats">
      <span class="stat"><span class="live"></span><span id="cntline"><b id="cnt">…</b> لە <b id="total">…</b> چالاکە</span></span>
      <span class="stat">١٦ ئامراز و دێسکتۆپ</span>
    </div>
  </header>

  <div class="sect"><h2>تەرمیناڵی هاکەر · ROOT</h2><span class="rule"></span><span class="n"> سەرەوە </span></div>
  <a class="term-launch" href="/terminal" id="termLaunch">
    <span class="hkscan" aria-hidden="true"></span>
    <span class="tlico">
      <svg viewBox="0 0 64 64" fill="none">
        <defs>
          <linearGradient id="tls" x1="0" y1="0" x2="64" y2="64" gradientUnits="userSpaceOnUse">
            <stop stop-color="#00ff41" stop-opacity="1"/>
            <stop offset="1" stop-color="#009e1f" stop-opacity="0.55"/>
          </linearGradient>
          <filter id="tlsG" x="-60%" y="-60%" width="220%" height="220%">
            <feGaussianBlur stdDeviation="3" result="b"/>
            <feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge>
          </filter>
        </defs>
        <rect x="3" y="3" width="58" height="58" rx="15" fill="#06120a" stroke="url(#tls)" stroke-opacity="0.5" stroke-width="1.6"/>
        <g filter="url(#tlsG)">
          <rect x="11" y="13" width="42" height="30" rx="5" fill="#03100a" stroke="url(#tls)" stroke-width="2.6"/>
          <rect x="11" y="13" width="42" height="6" rx="5" fill="url(#tls)" fill-opacity="0.2"/>
          <circle cx="16" cy="16" r="2.1" fill="#00ff41" fill-opacity="0.85"/>
          <circle cx="22.5" cy="16" r="2.1" fill="#00ff41" fill-opacity="0.35"/>
          <circle cx="29" cy="16" r="2.1" fill="#00ff41" fill-opacity="0.18"/>
          <path d="M17 25 L25 25 M25 25 L21 31 M25 25 L29 31" stroke="url(#tls)" stroke-width="2.8" stroke-linecap="round" stroke-linejoin="round" fill="none"/>
          <path d="M33 25 L41 25" stroke="url(#tls)" stroke-width="2" stroke-linecap="round"/>
          <rect x="15" y="47" width="34" height="9" rx="2.5" fill="none" stroke="url(#tls)" stroke-width="2"/>
          <path d="M21 51.5 L25.5 51.5 M30.5 51.5 L35 51.5 M39.5 51.5 L44 51.5" stroke="url(#tls)" stroke-width="1.9" stroke-linecap="round"/>
        </g>
      </svg>
    </span>
    <span class="tx">
      <b>TERMINAL // ROOT_ACCESS</b>
      <em>تەرمیناڵی هاکەری بەردەوام · tmux · باکگراوند · بێ Tailscale</em>
      <span class="livestats" id="tlive"><span class="ld"></span>live RAM · DISK · CPU ↗</span>
    </span>
    <span class="go">کردنەوە ↗</span>
  </a>

  <div class="sect"><h2>سێرڤەرەکانی opencode</h2><span class="rule"></span><span class="n">١–٥</span></div>
  <div class="grid opencode" id="rows">
    <div class="skel"></div><div class="skel"></div><div class="skel"></div>
  </div>

  <div class="sect"><h2>دێسکتۆپ و ئامرازەکان</h2><span class="rule"></span><span class="n">٧–٢٣</span></div>
    <div class="grid" id="tools">
    <a class="card" data-key="cyberstrike" href="/cyberstrike-desktop/"><span class="hkscan" aria-hidden="true"></span>
      <span class="num"></span>
      <button type="button" class="kill" data-key="cyberstrike" hidden title="کوژاندنەوە"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M12 3.2v8.6"/><path d="M6.6 6.4a7.6 7.6 0 1 0 10.8 0"/></svg></button>
      <span class="ico"><img src="/icons/icon-cyberstrike.svg?v=__STAMP__" alt=""></span>
      <span class="t">CyberStrike Desktop<em>دێسکتۆپی CyberStrike</em></span>
      <span class="badge"><span class="d"></span>پشکنین…</span>
    </a>
    <a class="card" data-key="kilo" href="/kilo-desktop/"><span class="hkscan" aria-hidden="true"></span> href="/kilo-desktop/"><span class="hkscan" aria-hidden="true"></span>
      <span class="num"></span>
      <button type="button" class="kill" data-key="kilo" hidden title="کوژاندنەوە"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M12 3.2v8.6"/><path d="M6.6 6.4a7.6 7.6 0 1 0 10.8 0"/></svg></button>
      <span class="ico"><img src="/icons/icon-kilo.png?v=__STAMP__" alt=""></span>
      <span class="t">Kilo Desktop<em>دێسکتۆپی Kilo</em></span>
      <span class="badge"><span class="d"></span>پشکنین…</span>
    </a>
    <a class="card" data-key="codex" href="/codex-web/"><span class="hkscan" aria-hidden="true"></span>
      <span class="num"></span>
      <button type="button" class="kill" data-key="codex" hidden title="کوژاندنەوە"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M12 3.2v8.6"/><path d="M6.6 6.4a7.6 7.6 0 1 0 10.8 0"/></svg></button>
      <span class="ico"><img src="/icons/icon-codex.png?v=__STAMP__" alt=""></span>
      <span class="t">Codex Web<em>Codex لە وێبگەڕ</em></span>
      <span class="badge"><span class="d"></span>پشکنین…</span>
    </a>
    <a class="card" data-key="antigravity" href="/tool-antigravity/"><span class="hkscan" aria-hidden="true"></span>
      <span class="num"></span>
      <button type="button" class="kill" data-key="antigravity" hidden title="stop"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-line="round"><path d="M12 3.2v8.6"/><path d="M6.6 6.4a7.6 7.6 0 1 0 10.8 0"/></svg></button>
      <span class="ico"><img src="/icons/icon-antigravity.png?v=__STAMP__" alt=""></span>
      <span class="t">Antigravity CLI<em>agy · multi-account</em></span>
      <span class="badge"><span class="d"></span>check…</span>
    </a>
    <a class="card" data-key="cursor" href="/tool-cursor/"><span class="hkscan" aria-hidden="true"></span>
      <span class="num"></span>
      <button type="button" class="kill" data-key="cursor" hidden title="کوژاندنەوە"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M12 3.2v8.6"/><path d="M6.6 6.4a7.6 7.6 0 1 0 10.8 0"/></svg></button>
      <span class="ico"><img src="/icons/icon-cursor.png?v=__STAMP__" alt=""></span>
      <span class="t">Cursor Web<em>Cursor لە وێبگەڕ</em></span>
      <span class="badge"><span class="d"></span>پشکنین…</span>
    </a>
    <a class="card" data-key="claude" href="/claude-desktop/"><span class="hkscan" aria-hidden="true"></span>
      <span class="num"></span>
      <button type="button" class="kill" data-key="claude" hidden title="کوژاندنەوە"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M12 3.2v8.6"/><path d="M6.6 6.4a7.6 7.6 0 1 0 10.8 0"/></svg></button>
      <span class="ico"><img src="/icons/icon-claude.png?v=__STAMP__" alt=""></span>
      <span class="t">Claude Code<em>ئوبونتو ٢٤ · تێرمیناڵی Claude</em></span>
      <span class="badge"><span class="d"></span>پشکنین…</span>
    </a>
    <a class="card" data-key="opencode" href="/opencode-desktop/"><span class="hkscan" aria-hidden="true"></span>
      <span class="num"></span>
      <button type="button" class="kill" data-key="opencode" hidden title="کوژاندنەوە"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M12 3.2v8.6"/><path d="M6.6 6.4a7.6 7.6 0 1 0 10.8 0"/></svg></button>
      <span class="ico"><img src="/icons/icon-opencode.png?v=__STAMP__" alt=""></span>
      <span class="t">OpenCode Desktop<em>ئوبونتو ٢٤ · دێسکتۆپی OpenCode</em></span>
      <span class="badge"><span class="d"></span>پشکنین…</span>
    </a>
    <a class="card" data-key="ubuntu" href="/ubuntu-desktop/"><span class="hkscan" aria-hidden="true"></span>
      <span class="num"></span>
      <button type="button" class="kill" data-key="ubuntu" hidden title="کوژاندنەوە"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M12 3.2v8.6"/><path d="M6.6 6.4a7.6 7.6 0 1 0 10.8 0"/></svg></button>
      <span class="ico"><img src="/icons/icon-ubuntu.png?v=__STAMP__" alt=""></span>
      <span class="t">Ubuntu Desktop<em>XFCE · دێسکتۆپی تەواوی ئوبونتو</em></span>
      <span class="badge"><span class="d"></span>پشکنین…</span>
    </a>
    <a class="card" data-key="devin" href="/devin-desktop/"><span class="hkscan" aria-hidden="true"></span>
      <span class="num"></span>
      <button type="button" class="kill" data-key="devin" hidden title="کوژاندنەوە"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M12 3.2v8.6"/><path d="M6.6 6.4a7.6 7.6 0 1 0 10.8 0"/></svg></button>
      <span class="ico"><img src="/icons/icon-devin.png?v=__STAMP__" alt=""></span>
      <span class="t">Devin Desktop<em>دێسکتۆپی Devin</em></span>
      <span class="badge"><span class="d"></span>پشکنین…</span>
    </a>
    <a class="card" data-key="vscode" href="/vscode-desktop/"><span class="hkscan" aria-hidden="true"></span>
      <span class="num"></span>
      <button type="button" class="kill" data-key="vscode" hidden title="کوژاندنەوە"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M12 3.2v8.6"/><path d="M6.6 6.4a7.6 7.6 0 1 0 10.8 0"/></svg></button>
      <span class="ico"><img src="/icons/icon-vscode.svg?v=__STAMP__" alt=""></span>
      <span class="t">VS Code<em>دێسکتۆپی VS Code</em></span>
      <span class="badge"><span class="d"></span>پشکنین…</span>
    </a>
    <a class="card" data-key="android" href="/android-desktop/"><span class="hkscan" aria-hidden="true"></span>
      <span class="num"></span>
      <button type="button" class="kill" data-key="android" hidden title="کوژاندنەوە"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M12 3.2v8.6"/><path d="M6.6 6.4a7.6 7.6 0 1 0 10.8 0"/></svg></button>
      <span class="ico"><img src="/icons/icon-androidstudio.svg?v=__STAMP__" alt=""></span>
      <span class="t">Android Studio<em>دێسکتۆپی Android</em></span>
      <span class="badge"><span class="d"></span>پشکنین…</span>
    </a>
    <a class="card" data-key="deepai" href="/tool-deepai/"><span class="hkscan" aria-hidden="true"></span>
      <span class="num"></span>
      <button type="button" class="kill" data-key="deepai" hidden title="کوژاندنەوە"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M12 3.2v8.6"/><path d="M6.6 6.4a7.6 7.6 0 1 0 10.8 0"/></svg></button>
      <span class="ico"><img src="/icons/icon-deepai.png?v=__STAMP__" alt=""></span>
      <span class="t">DeepAI Code<em>ئایدیۆری کۆدی DeepAI</em></span>
      <span class="badge"><span class="d"></span>پشکنین…</span>
    </a>
    <a class="card" data-key="qoder" href="/tool-qoder/"><span class="hkscan" aria-hidden="true"></span>
      <span class="num"></span>
      <button type="button" class="kill" data-key="qoder" hidden title="کوژاندنەوە"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M12 3.2v8.6"/><path d="M6.6 6.4a7.6 7.6 0 1 0 10.8 0"/></svg></button>
      <span class="ico"><img src="/icons/icon-qoder.png?v=__STAMP__" alt=""></span>
      <span class="t">Qoder IDE<em>Qoder 1.24</em></span>
      <span class="badge"><span class="d"></span>پشکنین…</span>
    </a>
    <a class="card" data-key="orca" href="/tool-orca/"><span class="hkscan" aria-hidden="true"></span>
      <span class="num"></span>
      <button type="button" class="kill" data-key="orca" hidden title="کوژاندنەوە"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M12 3.2v8.6"/><path d="M6.6 6.4a7.6 7.6 0 1 0 10.8 0"/></svg></button>
      <span class="ico"><img src="/icons/icon-orca.png?v=__STAMP__" alt=""></span>
      <span class="t">Orca<em>ئەیجەنتی Orca</em></span>
      <span class="badge"><span class="d"></span>پشکنین…</span>
    </a>
    <a class="card" data-key="qwencoder" href="/tool-qwencoder/"><span class="hkscan" aria-hidden="true"></span>
      <span class="num"></span>
      <button type="button" class="kill" data-key="qwencoder" hidden title="کوژاندنەوە"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M12 3.2v8.6"/><path d="M6.6 6.4a7.6 7.6 0 1 0 10.8 0"/></svg></button>
      <span class="ico"><img src="/icons/icon-qwencoder.png?v=__STAMP__" alt=""></span>
      <span class="t">Qwen Coder<em>ماڵپەڕی فەرمی</em></span>
      <span class="badge"><span class="d"></span>پشکنین…</span>
    </a>
    <a class="card" data-key="goose" href="/tool-goose/"><span class="hkscan" aria-hidden="true"></span>
      <span class="num"></span>
      <button type="button" class="kill" data-key="goose" hidden title="کوژاندنەوە"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M12 3.2v8.6"/><path d="M6.6 6.4a7.6 7.6 0 1 0 10.8 0"/></svg></button>
      <span class="ico"><img src="/icons/icon-goose.png?v=__STAMP__" alt=""></span>
      <span class="t">Goose<em>Block Goose CLI</em></span>
      <span class="badge"><span class="d"></span>پشکنین…</span>
    </a>
    <a class="card" data-key="deepseek" href="/tool-deepseek/"><span class="hkscan" aria-hidden="true"></span>
      <span class="num"></span>
      <button type="button" class="kill" data-key="deepseek" hidden title="کوژاندنەوە"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M12 3.2v8.6"/><path d="M6.6 6.4a7.6 7.6 0 1 0 10.8 0"/></svg></button>
      <span class="ico"><img src="/icons/icon-deepseek.png?v=__STAMP__" alt=""></span>
      <span class="t">DeepSeek Harness<em>dsh · agent runtime</em></span>
      <span class="badge"><span class="d"></span>پشکنین…</span>
    </a>
  </div>

  <div class="sect"><h2>خزمەتگوزارییەکانی تر</h2><span class="rule"></span></div>
  <div class="grid" style="grid-template-columns:1fr">
    <a class="wide" href="/vnc"><span class="hkscan" aria-hidden="true"></span>
      <span class="ico"><svg viewBox="0 0 24 24" fill="none" stroke="#8f8f9b" stroke-width="1.7"><rect x="2.5" y="4" width="19" height="13" rx="2"/><path d="M8 21h8M12 17v4"/></svg></span>
      <span class="gx"><b>VNC Viewer</b><span>ڕێکخستنی Tailscale و پاسوۆردی هەر سێرڤەرێک</span></span>
      <span class="go" style="font-size:12px;color:var(--accent)">کردنەوە ↗</span>
    </a>
    <a class="wide" href="/terminal"><span class="hkscan" aria-hidden="true"></span>
      <span class="ico"><svg viewBox="0 0 24 24" fill="none" stroke="#00ff41" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" style="filter:drop-shadow(0 0 5px rgba(0,255,65,.6))"><rect x="2.5" y="4" width="19" height="14" rx="2"/><path d="M6 9l3 3-3 3M12 19h6"/></svg></span>
      <span class="gx"><b>Terminal <em style="color:var(--dim)">تەرمینیالێکی ڕەسمی · کۆپی تایبەتی بۆ هەر commandێک</em></b><span>دەستپێکردنی ڕاستەوخۆ · باکگراوند · بێ Tailscale</span></span>
      <span class="go" style="font-size:12px;color:#00ff41">کردنەوە ↗</span>
    </a>
    <div class="wide apiwide">
      <span class="ico"><svg viewBox="0 0 24 24" fill="none" stroke="#4fd1c5" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M15 7.5a4.5 4.5 0 0 0-6.4 0L5 11.1a4.5 4.5 0 0 0 6.4 6.4l1.1-1.1"/><path d="M9 16.5a4.5 4.5 0 0 0 6.4 0l3.6-3.6a4.5 4.5 0 0 0-6.4-6.4L11.5 7.6"/></svg></span>
      <span class="gx"><b>FreeLLMAPI <em>کلیلی API بۆ هەموو سێرڤەرەکان</em></b>
        <span class="apirow">
          <a class="apibtn" href="/free1/"><i>١</i><b>سێرڤەری ١</b></a>
          <a class="apibtn" href="/free2/"><i>٢</i><b>سێرڤەری ٢</b></a>
          <a class="apibtn" href="/free3/"><i>٣</i><b>سێرڤەری ٣</b></a>
          <a class="apibtn" href="/free4/"><i>٤</i><b>سێرڤەری ٤</b></a>
          <a class="apibtn" href="/free5/"><i>٥</i><b>سێرڤەری ٥</b></a>
        </span>
      </span>
    </div>
  </div>

  <div class="foot"><a href="/logout">چوون دەرەوە</a></div>
</div>

<div class="sheet-bg" id="sheet" hidden>
  <div class="sheet" role="dialog" aria-modal="true" aria-labelledby="sh-t">
    <div class="grab"></div>
    <h3 id="sh-t">کوژاندنەوەی سێرڤەر</h3>
    <p>دەتەوێت <span class="nm" id="sh-n">…</span> بکوژێنیتەوە؟<br>
       سێشنی ئێستا دەوەستێت؛ داتای پارێزراو دەمێنێتەوە و لە هەر کاتێک دەتوانیت دیسان بیكەیتەوە.</p>
    <div class="acts">
      <button class="btn" id="sh-c" type="button">پاشگەزبوونەوە</button>
      <button class="btn danger" id="sh-y" type="button">بەڵێ، بیکوژێنەوە</button>
    </div>
  </div>
</div>

<script>
/* ── day / night ───────────────────────────────────────────────────────── */
(function(){
  const b=document.body, k='yusf-theme';
  const sun='<circle cx="12" cy="12" r="4.2"/><path d="M12 2.6v2M12 19.4v2M2.6 12h2M19.4 12h2M5.2 5.2l1.4 1.4M17.4 17.4l1.4 1.4M18.8 5.2l-1.4 1.4M6.6 17.4l-1.4 1.4"/>';
  const moon='<path d="M20 14.4A8.4 8.4 0 1 1 9.6 4a6.9 6.9 0 0 0 10.4 10.4z"/>';
  try{ if(localStorage.getItem(k)==='light') b.classList.add('light'); }catch(_){}
  function icon(){ document.getElementById('thicon').innerHTML =
    b.classList.contains('light') ? moon : sun; }
  icon();
  document.getElementById('themebtn').addEventListener('click',()=>{
    b.classList.toggle('light');
    try{ localStorage.setItem(k, b.classList.contains('light')?'light':'dark'); }catch(_){}
    icon();
  });
})();

/* ── falling glyph canvas (the "hacker" rain) ───────────────────────────── */
(function(){
  const c=document.getElementById('mx'), g=c.getContext('2d');
  if(!c||!g) return;
  const GLY='ｱｲｳｴｵｶｷｸｹｺｻｼｽｾｿﾀﾁﾂﾃﾄﾅﾆﾇﾈﾉﾊﾋﾌﾍﾎﾏﾐﾑﾒﾓﾔﾕﾖﾗﾘﾙﾚﾛﾜﾝ01<>[]{}/$#%&*+=';
  let W,H,cols,drops,fs=15;
  function size(){
    W=c.width=innerWidth; H=c.height=innerHeight;
    cols=Math.floor(W/fs); drops=new Array(cols).fill(0).map(()=>Math.random()*-H/fs);
  }
  size(); addEventListener('resize',size);
  let last=0;
  function tick(t){
    if(t-last>38){
      last=t;
      g.fillStyle='rgba(6,10,8,.085)'; g.fillRect(0,0,W,H);
      const light=document.body.classList.contains('light');
      g.font='700 '+fs+'px ui-monospace,monospace';
      for(let i=0;i<cols;i++){
        const ch=GLY[(Math.random()*GLY.length)|0];
        const y=drops[i]*fs;
        const r=Math.random();
        if(r<.035)      g.fillStyle = light?'#dc2626':'#ff3b5c';   // red glitch
        else if(r<.13)  g.fillStyle = light?'#0f766e':'#8fffe8';   // bright head
        else            g.fillStyle = light?'rgba(13,148,136,.55)':'rgba(34,224,158,.60)';
        g.fillText(ch,i*fs,y);
        drops[i] = y>H && Math.random()>.972 ? 0 : drops[i]+1;
      }
    }
    requestAnimationFrame(tick);
  }
  requestAnimationFrame(tick);
})();

const NAMES = ['یەکەم','دووەم','سێیەم','چوارەم','پێنجەم'];
const DIGIT = ['١','٢','٣','٤','٥','٦','٧','٨','٩','١٠','١١','١٢','١٣','١٤','١٥','١٦','١٧','١٨','١٩','٢٠','٢١','٢٢','٢٣','٢٤'];

/* Pretty confirmation sheet instead of the browser's confirm() dialog. */
let confirmResolve = null;
const sheet = document.getElementById('sheet');
const SH_YES_LABEL = document.getElementById('sh-y').textContent;
const SH_TITLE = document.getElementById('sh-t').textContent;
function askStop(name) {
  return new Promise(resolve => {
    confirmResolve = resolve;
    document.getElementById('sh-t').textContent = SH_TITLE;
    document.getElementById('sh-n').textContent = name;
    const yes = document.getElementById('sh-y');
    /* the click handler replaces the label with a spinner and then hides the
       sheet; without this reset the next open showed a stuck "wait" spinner */
    yes.textContent = SH_YES_LABEL;
    yes.disabled = false;
    sheet.hidden = false;
    yes.focus();
  });
}
function closeSheet(v) {
  sheet.hidden = true;
  if (confirmResolve) { confirmResolve(v); confirmResolve = null; }
}
document.getElementById('sh-c').addEventListener('click', () => closeSheet(false));
document.getElementById('sh-y').addEventListener('click', async () => {
  const b = document.getElementById('sh-y');
  b.disabled = true;
  b.innerHTML = '<span class="spin"></span> چاوەڕوان بە…';
  closeSheet(true);
});
sheet.addEventListener('click', e => { if (e.target === sheet) closeSheet(false); });
addEventListener('keydown', e => { if (e.key === 'Escape' && !sheet.hidden) closeSheet(false); });

async function stopServer(n, name, card) {
  if (!await askStop(name)) return;
  card.classList.add('busy');
  try {
    const r = await fetch('/api/stop', {method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({n})});
    if (!r.ok) throw new Error('stop failed');
  } catch (_) {
    card.classList.remove('busy');
    /* a silent failure looked like a dead button on phones: bring the sheet
       back with the error title and a usable yes-button */
    const yes = document.getElementById('sh-y');
    yes.textContent = SH_YES_LABEL;
    yes.disabled = false;
    document.getElementById('sh-t').textContent = 'کوژاندنەوە سەرکەوتوو نەبوو';
    sheet.hidden = false;
    return;
  }
  card.classList.remove('busy');
  refresh();
}

/* opencode slots */
const rows = document.getElementById('rows');
const cnt = document.getElementById('cnt');
const total = document.getElementById('total');
let toolCount = document.querySelectorAll('#tools .card').length;
total.textContent = DIGIT[4 + toolCount - 1] || (4 + toolCount);

function buildSlots(status) {
  const slots = status.slots || [];
  cnt.textContent = slots.filter(s => s.running).length + document.querySelectorAll('#tools .card.on-card').length;
  rows.innerHTML = slots.map(s => `
    <a class="card" href="${s.url}">
      <span class="num">${DIGIT[s.n-1]}</span>
      <span class="ico"><img src="/icons/icon-opencode.png?v=__STAMP__" alt=""></span>
      <span class="hkscan" aria-hidden="true"></span>
      <span class="t">سێرڤەری ${DIGIT[s.n-1]}<em>opencode ${NAMES[s.n-1]}</em></span>
      <span class="badge ${s.running ? 'on' : ''}"><span class="d"></span>${s.running ? 'چالاکە' : 'کوژاوەتەوە'}</span>
    </a>`).join('');
  rows.querySelectorAll('.card').forEach((card, i) => {
    const s = slots[i];
    if (!s.running) return;
    const b = document.createElement('button');
    b.type = 'button'; b.className = 'kill'; b.title = 'کوژاندنەوە';
    b.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M12 3.2v8.6"/><path d="M6.6 6.4a7.6 7.6 0 1 0 10.8 0"/></svg>';
    b.addEventListener('click', e => { e.preventDefault(); e.stopPropagation();
      stopServer(s.n, 'opencode ' + NAMES[s.n-1], card); });
    card.appendChild(b);
  });
}

/* desktop / tool cards: mark live ones and wire their stop buttons */
/* stamp the Kurdish ordinal number in each card's corner */
document.querySelectorAll('#tools .card[data-key]').forEach(card => {
  const n = {kilo:7,codex:8,devin:9,vscode:10,android:11,deepai:12,qoder:13,
             orca:15,qwencoder:16,goose:17,antigravity:18,deepseek:19,cursor:20,claude:21,opencode:22,ubuntu:23,cyberstrike:24}[card.dataset.key];
  const el = card.querySelector('.num');
  if (el && n) el.textContent = DIGIT[n-1];
});

const TOOLS = {
  kilo:7, codex:8, devin:9, vscode:10, android:11,
  deepai:12, qoder:13, orca:15, qwencoder:16, goose:17, antigravity:18, deepseek:19,
  cursor:20, claude:21, opencode:22, ubuntu:23, cyberstrike:24
};
const NAMES_LONG = {kilo:'Kilo Desktop', codex:'Codex Web', devin:'Devin Desktop',
  vscode:'VS Code', android:'Android Studio', deepai:'DeepAI Code', qoder:'Qoder IDE',
  orca:'Orca', qwencoder:'Qwen Coder', goose:'Goose', antigravity:'Antigravity CLI',
  deepseek:'DeepSeek Harness', cursor:'Cursor Web', claude:'Claude Code', opencode:'OpenCode Desktop', ubuntu:'Ubuntu Desktop', cyberstrike:'CyberStrike Desktop'};

document.querySelectorAll('#tools .kill').forEach(btn => {
  const key = btn.dataset.key;
  btn.addEventListener('click', e => {
    e.preventDefault(); e.stopPropagation();
    const card = btn.closest('.card');
    stopServer(TOOLS[key], NAMES_LONG[key], card);
  });
});

function setTool(key, running) {
  const card = document.querySelector(`#tools .card[data-key="${key}"]`);
  if (!card) return;
  card.classList.toggle('on-card', !!running);
  const badge = card.querySelector('.badge');
  badge.classList.toggle('on', !!running);
  badge.lastChild.textContent = running ? 'چالاکە' : 'کوژاوەتەوە';
  const kill = card.querySelector('.kill');
  if (kill) kill.hidden = !running;
}

async function refresh() {
  try {
    const r = await fetch('/api/status', {cache:'no-store'});
    if (!r.ok) return;
    const s = await r.json();
    buildSlots(s);
    setTool('antigravity', s.antigravity_running);
    setTool('kilo', s.kilo_running);
    setTool('codex', s.codex_running);
    setTool('devin', s.devin_running);
    setTool('vscode', s.vscode_running);
    setTool('android', s.android_running);
    setTool('deepseek', s.deepseek_running);
    setTool('cursor', s.cursor_running);
    setTool('claude', s.claude_running);
    setTool('opencode', s.opencode_running);
    setTool('ubuntu', s.ubuntu_running);
    setTool('cyberstrike', s.cyberstrike_running);
    const ex = s.extra_running || {};
    ['deepai:12','qoder:13','orca:15','qwencoder:16','goose:17'].forEach(pair => {
      const [k, n] = pair.split(':');
      setTool(k, Boolean(ex[n]));
    });
  } catch (_) {}
}
refresh();
setInterval(refresh, 3500);
if ('serviceWorker' in navigator) {
  addEventListener('load', () => navigator.serviceWorker.register('/sw.js').catch(() => {}));
}
</script>
</body>
</html>
"""



LAUNCHER_PAGE_BAKED = _bake_icon_stamps(LAUNCHER_PAGE)



def get_cookie(headers, name):
    for part in (headers.get("Cookie") or "").split(";"):
        if "=" in part:
            k, v = part.strip().split("=", 1)
            if k == name:
                return v
    return ""


def authorized(headers):
    return get_cookie(headers, "auth") == SESSION


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    # ---------- small helpers ----------
    def _send(self, body, ctype="text/html; charset=utf-8", cookie=None):
        b = body.encode() if isinstance(body, str) else body
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(b)

    def _deny(self):
        """401 for API/fetch traffic; browser navigations get bounced to /login."""
        accept = self.headers.get("Accept", "")
        if self.command in ("GET", "HEAD") and "text/html" in accept:
            self.send_response(302)
            self.send_header("Location", "/login")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        b = b"Unauthorized"
        self.send_response(401)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _body(self):
        try:
            ln = int(self.headers.get("Content-Length", 0))
        except Exception:
            ln = 0
        if ln <= 0:
            return b""
        data = b""
        try:
            while len(data) < ln:
                chunk = self.rfile.read(ln - len(data))
                if not chunk:
                    break
                data += chunk
        except Exception:
            pass
        return data

    # ---------- opencode routing (auth required) ----------
    def _opencode(self):
        """Handle /oc{N}[/…], /<b64>[/…] and the root-absolute draft URL."""
        path = urlparse(self.path).path
        if oc_servers is None:
            body = b'{"error":"opencode slots unavailable: %s"}' % str(OC_IMPORT_ERROR).encode()
            self.send_response(503)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return True
        m = oc_servers.match(path)
        if not m:
            # Full-page load of opencode's root-absolute SPA navigation URL:
            # bounce it back to the slot that set the ocslot cookie.
            loc = oc_servers.root_abs_redirect(path, self.headers.get("Cookie"))
            if loc and self.command in ("GET", "HEAD"):
                if not authorized(self.headers):
                    self._deny()
                    return True
                oc_servers._send_redirect(self, loc, "")
                return True
            return False
        if not authorized(self.headers):
            self._deny()
            return True
        if m[0] == "redirect":
            if self.command in ("GET", "HEAD"):
                oc_servers._send_redirect(self, m[1], self.path)
                return True
            m = ("proxy", int(path.split("/")[1][2]), None, "/")  # non-GET: proxy to root
        body = None
        if self.command in ("POST", "PUT", "PATCH", "DELETE"):
            try:
                ln = int(self.headers.get("Content-Length", 0))
            except Exception:
                ln = 0
            if ln > 0:
                body = self._body()
        return oc_servers.proxy(self, m[1], body, rest=m[3])

    def _send_static(self, path):
        entry = _STATIC_FILES.get(path)
        if not entry:
            return False
        rel, ctype, cache = entry
        try:
            with open(os.path.join(STATIC_DIR, rel), "rb") as fh:
                data = fh.read()
        except Exception:
            self.send_error(404, "asset unavailable")
            return False
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache)
        if path == "/sw.js":
            self.send_header("Service-Worker-Allowed", "/")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)
        return True

    def _freellm(self):
        n = freellm_router.match(urlparse(self.path).path)
        if not n: return False
        if not authorized(self.headers):
            self._deny(); return True
        freellm_router.proxy(self, n)
        return True

    # ---------- methods ----------
    def do_GET(self):
        if self._freellm(): return
        u = urlparse(self.path)
        if u.path in _STATIC_FILES:
            return self._send_static(u.path)
        if u.path == "/login":
            return self._send(LOGIN_PAGE)
        if u.path == "/logout":
            b = b"logged out - <a href=\"/login\">login</a>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.send_header("Set-Cookie", "auth=; Path=/; Max-Age=0")
            self.end_headers()
            self.wfile.write(b)
            return
        if u.path == "/":
            if authorized(self.headers):
                return self._send(LAUNCHER_PAGE_BAKED or LAUNCHER_PAGE)
            self.send_response(302)
            self.send_header("Location", "/login")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if u.path == "/kilo-desktop" or u.path.startswith("/kilo-desktop/"):
            if not authorized(self.headers): return self._deny()
            if u.path in ("/kilo-desktop", "/kilo-desktop/"):
                if not kilo_desktop.start(): return self.send_error(503, "Kilo desktop failed to start")
                self.send_response(302)
                self.send_header("Location", "/kilo-desktop/vnc.html?autoconnect=1&resize=scale&reconnect=1&reconnect_delay=1500&path=websockify")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            return kilo_desktop.proxy(self)
        if u.path == "/claude-desktop" or u.path.startswith("/claude-desktop/"):
            if not authorized(self.headers): return self._deny()
            if u.path in ("/claude-desktop", "/claude-desktop/"):
                if not claude_desktop.start(): return self.send_error(503, "Claude desktop failed to start")
                self.send_response(302)
                self.send_header("Location", "/claude-desktop/vnc.html?autoconnect=1&resize=scale&reconnect=1&reconnect_delay=1500&path=websockify")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            return claude_desktop.proxy(self)
        if u.path == "/opencode-desktop" or u.path.startswith("/opencode-desktop/"):
            if not authorized(self.headers): return self._deny()
            if u.path in ("/opencode-desktop", "/opencode-desktop/"):
                if not opencode_desktop.start(): return self.send_error(503, "OpenCode desktop failed to start")
                self.send_response(302)
                self.send_header("Location", "/opencode-desktop/vnc.html?autoconnect=1&resize=scale&reconnect=1&reconnect_delay=1500&path=websockify")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            return opencode_desktop.proxy(self)
        if u.path == "/ubuntu-desktop" or u.path.startswith("/ubuntu-desktop/"):
            if not authorized(self.headers): return self._deny()
            if u.path in ("/ubuntu-desktop", "/ubuntu-desktop/"):
                if not ubuntu_desktop.start(): return self.send_error(503, "Ubuntu desktop failed to start (first boot installs XFCE — see /data/ubuntu-desktop/install.log)")
                self.send_response(302)
                self.send_header("Location", "/ubuntu-desktop/vnc.html?autoconnect=1&resize=scale&reconnect=1&reconnect_delay=1500&path=websockify")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            return ubuntu_desktop.proxy(self)
        if u.path == "/cyberstrike-desktop" or u.path.startswith("/cyberstrike-desktop/"):
            if not authorized(self.headers): return self._deny()
            if u.path in ("/cyberstrike-desktop", "/cyberstrike-desktop/"):
                if not cyberstrike_desktop.start(): return self.send_error(503, "CyberStrike desktop failed to start")
                self.send_response(302)
                self.send_header("Location", "/cyberstrike-desktop/vnc.html?autoconnect=1&resize=scale&reconnect=1&reconnect_delay=1500&path=websockify")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            return cyberstrike_desktop.proxy(self)
        if u.path == "/tool-cursor" or u.path.startswith("/tool-cursor/"):
            if not authorized(self.headers): return self._deny()
            try:
                if not cursor_web.start(): return self.send_error(503, "Cursor Web failed to start")
                return cursor_web.proxy(self)
            except Exception as e:
                return self.send_error(503, "Cursor Web unavailable: %s" % e)
        if u.path == "/tool-antigravity" or u.path.startswith("/tool-antigravity/"):
            if not authorized(self.headers): return self._deny()
            try:
                if not antigravity_web.start(): return self.send_error(503, "Antigravity Web failed to start")
                return antigravity_web.proxy(self)
            except Exception as e:
                return self.send_error(503, "Antigravity Web unavailable: %s" % e)
        if u.path == "/swarm" or u.path.startswith("/swarm/"):
            if not authorized(self.headers): return self._deny()
            import swarm
            return swarm.handle(self)
        for n, (slug, _title) in extra_desktops.SLOTS.items():
            prefix = "/tool-" + slug
            if u.path == prefix or u.path.startswith(prefix + "/"):
                if not authorized(self.headers): return self._deny()
                if slug == "qoder" and u.path.startswith(prefix + "/__pool"):
                    import qoder_pool
                    return qoder_pool.handle(self)
                if u.path in (prefix, prefix + "/"):
                    if not extra_desktops.start(n): return self.send_error(503, "Desktop failed to start")
                    self.send_response(302)
                    self.send_header("Location", prefix + "/vnc.html?autoconnect=1&resize=scale&reconnect=1&path=websockify")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                return extra_desktops.proxy(self, n)
        if u.path == "/vscode-desktop" or u.path.startswith("/vscode-desktop/"):
            if not authorized(self.headers): return self._deny()
            if u.path in ("/vscode-desktop", "/vscode-desktop/"):
                if not vscode_desktop.start(): return self.send_error(503, "Desktop failed to start")
                self.send_response(302)
                self.send_header("Location", "/vscode-desktop/vnc.html?autoconnect=1&resize=scale&reconnect=1&reconnect_delay=1500&path=websockify")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            return vscode_desktop.proxy(self)
        if u.path == "/android-desktop" or u.path.startswith("/android-desktop/"):
            if not authorized(self.headers): return self._deny()
            if u.path in ("/android-desktop", "/android-desktop/"):
                if not android_desktop.start(): return self.send_error(503, "Desktop failed to start")
                self.send_response(302)
                self.send_header("Location", "/android-desktop/vnc.html?autoconnect=1&resize=scale&reconnect=1&reconnect_delay=1500&path=websockify")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            return android_desktop.proxy(self)
        if u.path == "/devin-desktop" or u.path.startswith("/devin-desktop/"):
            if not authorized(self.headers): return self._deny()
            if u.path in ("/devin-desktop", "/devin-desktop/"):
                if not devin_desktop.start(): return self.send_error(503, "Devin desktop failed to start")
                self.send_response(302)
                self.send_header("Location", "/devin-desktop/vnc.html?autoconnect=1&resize=scale&reconnect=1&reconnect_delay=1500&path=websockify")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            return devin_desktop.proxy(self)
        if u.path == "/codex-web" or u.path.startswith("/codex-web/"):
            if not authorized(self.headers): return self._deny()
            if u.path in ("/codex-web", "/codex-web/"):
                if not codex_web.start(): return self.send_error(503, "Codex Web failed to start")
            return codex_web.proxy(self)
        if u.path == "/codex-desktop" or u.path.startswith("/codex-desktop/"):
            if not authorized(self.headers): return self._deny()
            if u.path in ("/codex-desktop", "/codex-desktop/"):
                if not codex_desktop.start(): return self.send_error(503, "Codex desktop failed to start")
                self.send_response(302)
                self.send_header("Location", "/codex-desktop/vnc.html?autoconnect=1&resize=scale&reconnect=1&reconnect_delay=1500&path=websockify")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            return codex_desktop.proxy(self)
        if u.path == "/oauth/callback":
            # DeepSeek's platform redirects the browser here when the harness is
            # signed in through its public origin; hand it to dsh.
            if not authorized(self.headers): return self._deny()
            try:
                if not deepseek_harness.start():
                    return self.send_error(503, "DeepSeek Harness is restarting")
                return deepseek_harness.public_callback(self)
            except Exception as e:
                return self.send_error(503, "DeepSeek Harness unavailable: %s" % e)
        if u.path == "/tool-deepseek" or u.path.startswith("/tool-deepseek/"):
            if not authorized(self.headers): return self._deny()
            if u.path == "/tool-deepseek":
                if not deepseek_harness.start():
                    return self.send_error(503, "DeepSeek Harness failed to start")
                self.send_response(302)
                self.send_header("Location", "/tool-deepseek/")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if u.path == "/tool-deepseek/":
                if not deepseek_harness.start():
                    return self.send_error(503, "DeepSeek Harness failed to start")
                # fall through to the proxy below
            return deepseek_harness.proxy(self)
        if u.path == "/vnc":
            if not authorized(self.headers): return self._deny()
            return self._send(VNC_PAGE)
        if u.path == "/terminal" or u.path.startswith("/terminal/"):
            if not authorized(self.headers): return self._deny()
            if webterm_web.handle_get(self, u.path):
                return
        if u.path == "/api/vnc-all":
            if not authorized(self.headers): return self._deny()
            payload = {"state": "starting", "login": "", "ip": "", "hostname": "yusf-antigravity"}
            try:
                pr = subprocess.run(['/usr/local/bin/tailscale', '--socket=/run/tailscale/tailscaled.sock',
                                     'status', '--json'], capture_output=True, text=True, timeout=4)
                info = json.loads(pr.stdout or "{}")
                selfnode = info.get('Self') or {}
                payload["state"] = info.get('BackendState', '')
                payload["login"] = info.get('AuthURL', '')
                payload["ip"] = next(iter(selfnode.get('TailscaleIPs') or []), '')
                payload["hostname"] = (selfnode.get('DNSName') or '').split('.')[0] or 'yusf-antigravity'
            except Exception:
                pass
            payload["desktops"] = desktops_payload()
            return self._send(json.dumps(payload), "application/json; charset=utf-8")
        if u.path == "/api/vnc-status":
            if not authorized(self.headers): return self._deny()
            try:
                p = subprocess.run(['/usr/local/bin/tailscale', '--socket=/run/tailscale/tailscaled.sock', 'status', '--json'], capture_output=True, text=True, timeout=4)
                info = json.loads(p.stdout)
                selfnode = info.get('Self') or {}
                result = {'state': info.get('BackendState', ''), 'login': info.get('AuthURL', ''),
                          'ip': next(iter(selfnode.get('TailscaleIPs') or []), ''),
                          'hostname': (selfnode.get('DNSName') or '').split('.')[0]}
            except Exception:
                result = {'state': 'starting', 'login': '', 'ip': ''}
            try:
                with open(os.path.join(os.environ.get('DESKTOP_HOME', '/data/antigravity'), '.vnc_password')) as f: result['password'] = f.read().strip()
            except OSError: result['password'] = ''
            try:
                with open(os.path.join(os.environ.get('KILO_HOME', '/data/kilo'), '.vnc_password')) as f: result['kilo_password'] = f.read().strip()
            except OSError: result['kilo_password'] = ''
            try:
                with open(os.path.join(os.environ.get('CODEX_HOME', '/data/codex'), '.vnc_password')) as f: result['codex_password'] = f.read().strip()
            except OSError: result['codex_password'] = ''
            try:
                with open(os.path.join(os.environ.get('DEVIN_HOME', '/data/devin-desktop'), '.vnc_password')) as f: result['devin_password'] = f.read().strip()
            except OSError: result['devin_password'] = ''
            result['devin_running'] = devin_desktop.running()
            result['codex_running'] = codex_desktop.running()
            result['desktop_running'] = desktop.running()
            result['kilo_running'] = kilo_desktop.running()
            try:
                with open(os.path.join(os.environ.get('CLAUDE_HOME', '/data/claude-desktop'), '.vnc_password')) as f: result['claude_password'] = f.read().strip()
            except OSError: result['claude_password'] = ''
            try:
                with open(os.path.join(os.environ.get('OPENCODE_HOME', '/data/opencode-desktop'), '.vnc_password')) as f: result['opencode_password'] = f.read().strip()
            except OSError: result['opencode_password'] = ''
            try:
                with open(os.path.join(os.environ.get('UBUNTU_DESKTOP_HOME', '/data/ubuntu-desktop'), '.vnc_password')) as f: result['ubuntu_password'] = f.read().strip()
            except OSError: result['ubuntu_password'] = ''
            try:
                with open(os.path.join(os.environ.get('CYBERSTRIKE_HOME', '/data/cyberstrike'), '.vnc_password')) as f: result['cyberstrike_password'] = f.read().strip()
            except OSError: result['cyberstrike_password'] = ''
            result['claude_running'] = claude_desktop.running()
            result['opencode_running'] = opencode_desktop.running()
            result['ubuntu_running'] = ubuntu_desktop.running()
            result['cyberstrike_running'] = cyberstrike_desktop.running()
            return self._send(json.dumps(result), 'application/json')
        if u.path == "/api/status":
            if not authorized(self.headers):
                return self._deny()
            slots = [{"n": s["n"], "running": bool(s["running"]), "url": s["url"]}
                     for s in (oc_servers.status() if oc_servers else [])]
            return self._send(json.dumps({"slots": slots,
                                          "max": oc_servers.MAX_RUNNING if oc_servers else 5,
                                          "antigravity_running": antigravity_web.running(),
                                          "kilo_running": kilo_desktop.running(),
                                          "codex_running": codex_web.running(),
                                          "devin_running": devin_desktop.running(),
                                          "vscode_running": vscode_desktop.running(),
                                          "android_running": android_desktop.running(),
                                          "extra_running": {str(n): extra_desktops.running(n) for n in extra_desktops.SLOTS},
                "deepseek_running": deepseek_harness.running(),
                                          "cursor_running": cursor_web.running(),
                                          "claude_running": claude_desktop.running(),
                                          "opencode_running": opencode_desktop.running(),
                                          "ubuntu_running": ubuntu_desktop.running(),
                                          "cyberstrike_running": cyberstrike_desktop.running(),
                                          "running": sum(1 for s in slots if s["running"])}),
                              "application/json")
        if self._opencode():
            return
        self.send_error(404)

    def do_HEAD(self):
        if self._freellm(): return
        u = urlparse(self.path)
        if u.path in _STATIC_FILES:
            return self._send_static(u.path)
        if u.path in ("/login", "/"):
            if u.path == "/":
                if authorized(self.headers):
                    return self._send(LAUNCHER_PAGE_BAKED or LAUNCHER_PAGE)
                self.send_response(302)
                self.send_header("Location", "/login")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            return self._send(LOGIN_PAGE)
        if u.path == "/terminal" or u.path.startswith("/terminal/"):
            if not authorized(self.headers): return self._deny()
            if webterm_web.handle_get(self, u.path):
                return
        if self._opencode():
            return
        self.send_error(404)

    def do_POST(self):
        if self._freellm(): return
        u = urlparse(self.path)
        # The dsh web UI talks JSON-over-POST to its own /api/*; without these
        # routes every call fell through to do_GET's 404 and the UI could never
        # sign in. Its websocket already went through, which made the page look
        # alive while every action silently failed.
        if u.path == "/oauth/callback":
            # DeepSeek's platform redirects the browser here when the harness is
            # signed in through its public origin; hand it to dsh.
            if not authorized(self.headers): return self._deny()
            try:
                if not deepseek_harness.start():
                    return self.send_error(503, "DeepSeek Harness is restarting")
                return deepseek_harness.public_callback(self)
            except Exception as e:
                return self.send_error(503, "DeepSeek Harness unavailable: %s" % e)
        if u.path == "/tool-deepseek" or u.path.startswith("/tool-deepseek/"):
            if not authorized(self.headers): return self._deny()
            if not deepseek_harness.start():
                return self.send_error(503, "DeepSeek Harness failed to start")
            return deepseek_harness.proxy(self)
        if u.path == "/tool-cursor" or u.path.startswith("/tool-cursor/"):
            if not authorized(self.headers): return self._deny()
            try:
                if not cursor_web.start():
                    return self.send_error(503, "Cursor Web failed to start")
                return cursor_web.proxy(self)
            except Exception as e:
                return self.send_error(503, "Cursor Web unavailable: %s" % e)
        if u.path == "/tool-antigravity" or u.path.startswith("/tool-antigravity/"):
            if not authorized(self.headers): return self._deny()
            try:
                if not antigravity_web.start():
                    return self.send_error(503, "Antigravity Web failed to start")
                return antigravity_web.proxy(self)
            except Exception as e:
                return self.send_error(503, "Antigravity Web unavailable: %s" % e)
        if u.path == "/swarm" or u.path.startswith("/swarm/"):
            if not authorized(self.headers): return self._deny()
            import swarm
            return swarm.handle(self)
        if u.path.startswith("/tool-"):
            slug = u.path.split("/")[1][len("tool-"):]
            for n, (s_slug, _t) in extra_desktops.SLOTS.items():
                if s_slug == slug:
                    if not authorized(self.headers): return self._deny()
                    if slug == "qoder" and u.path.startswith("/tool-qoder/__pool"):
                        import qoder_pool
                        return qoder_pool.handle(self)
                    return extra_desktops.proxy(self, n)
        if u.path.startswith("/codex-web/"):
            if not authorized(self.headers): return self._deny()
            return codex_web.proxy(self)
        if u.path == "/login":
            try:
                cred = json.loads(self._body() or b"{}")
            except Exception:
                cred = {}
            if cred.get("u") == LOGIN_USER and cred.get("p") == LOGIN_PASS:
                return self._send('{"ok":1}', "application/json",
                                  "auth=" + SESSION + "; Path=/; Max-Age=31536000; SameSite=Lax")
            return self._deny()
        if u.path == "/api/desktop-start":
            if not authorized(self.headers): return self._deny()
            try: n = int(json.loads(self._body() or b"{}").get("n", 0))
            except Exception: n = 0
            if n == 19:
                ok = deepseek_harness.start()
            elif n == 20:
                ok = cursor_web.start()
            elif n == 18:
                ok = antigravity_web.start()
            elif n == 21:
                ok = claude_desktop.start()
            elif n == 22:
                ok = opencode_desktop.start()
            elif n == 23:
                ok = ubuntu_desktop.start()
            elif n == 24:
                ok = cyberstrike_desktop.start()
            elif n in extra_desktops.SLOTS:
                ok = extra_desktops.start(n)
            elif n not in (7, 8, 9, 10, 11):
                return self.send_error(400)
            else:
                ok = {6: desktop, 7: kilo_desktop, 8: codex_desktop, 9: devin_desktop,
                      10: vscode_desktop, 11: android_desktop}[n].start()
            if not ok: return self.send_error(503, "Desktop failed to start")
            return self._send('{"ok":1}', "application/json")
        if u.path == "/api/stop":
            if not authorized(self.headers):
                return self._deny()
            try:
                n = int(json.loads(self._body() or b"{}").get("n", 0))
            except Exception:
                n = 0
            if oc_servers is None:
                return self._send('{"error":"opencode unavailable"}', "application/json")
            if n == 21:
                claude_desktop.stop()
                return self._send('{"ok":1}', "application/json")
            if n == 22:
                opencode_desktop.stop()
                return self._send('{"ok":1}', "application/json")
            if n == 23:
                ubuntu_desktop.stop()
                return self._send('{"ok":1}', "application/json")
            if n == 24:
                cyberstrike_desktop.stop()
                return self._send('{"ok":1}', "application/json")
            if n == 19:
                deepseek_harness.stop()
                return self._send('{"ok":1}', "application/json")
            if n == 20:
                cursor_web.stop()
                return self._send('{"ok":1}', "application/json")
            if n == 18:
                antigravity_web.stop()
                return self._send('{"ok":1}', "application/json")
            if n in extra_desktops.SLOTS:
                extra_desktops.stop(n)
                return self._send('{"ok":1}', "application/json")
            if n == 10:
                vscode_desktop.stop()
                return self._send('{"ok":1}', "application/json")
            if n == 11:
                android_desktop.stop()
                return self._send('{"ok":1}', "application/json")
            if n == 9:
                devin_desktop.stop()
                return self._send('{"ok":1}', "application/json")
            if n == 8:
                codex_web.stop()
                return self._send('{"ok":1}', "application/json")
            if n == 7:
                kilo_desktop.stop()
                return self._send('{"ok":1}', "application/json")
            ok, info = oc_servers.stop(n)
            return self._send(json.dumps(info), "application/json")
        if u.path == "/terminal/api/cmd" or u.path.startswith("/terminal/api/"):
            if not authorized(self.headers): return self._deny()
            if webterm_web.handle_post(self, u.path):
                return
        if self._opencode():
            return
        self.send_error(404)

    def do_PUT(self):
        if self._freellm(): return
        if self._opencode():
            return
        self.send_error(404)

    def do_PATCH(self):
        if self._freellm(): return
        if self._opencode():
            return
        self.send_error(404)

    def do_DELETE(self):
        if self._freellm(): return
        if self._opencode():
            return
        self.send_error(404)


def _tailscale_serve_autoconfig():
    """Re-assert `tailscale serve --tcp` for every VNC port.

    `serve` state is stored by tailscaled and normally survives, but a fresh
    tailscaled state dir (or a redeploy that wipes /run) drops it: then the
    phone's VNC Viewer can reach the tailnet IP but nothing listens on the
    port. Re-asserting `--bg` is idempotent, so just do it on every boot."""
    import shutil
    import time
    ts = shutil.which("tailscale") or "/usr/local/bin/tailscale"
    sock = "/run/tailscale/tailscaled.sock"
    ports = [5900, 5901, 5903, 5904, 5905,
             5912, 5913, 5914, 5915, 5916, 5917, 5918,
             5920, 5921, 5922,
             6080]
    # Keep re-asserting once a minute, forever: if the user logs the node in
    # AFTER this process started, the VNC ports get served on the tailnet
    # automatically, without a reboot. `serve --bg` is idempotent.
    while True:
        try:
            pr = subprocess.run([ts, "--socket=" + sock, "status", "--json"],
                                capture_output=True, text=True, timeout=5)
            st = json.loads(pr.stdout or "{}").get("BackendState", "")
        except Exception:
            st = ""
        if st == "Running":
            for p in ports:
                for attempt in range(3):
                    try:
                        r = subprocess.run(
                            [ts, "--socket=" + sock, "serve", "--bg",
                             "--tcp=%d" % p, "tcp://127.0.0.1:%d" % p],
                            capture_output=True, text=True, timeout=20)
                        if r.returncode == 0:
                            break
                    except Exception:
                        pass
                    time.sleep(2)
        time.sleep(60)


if __name__ == "__main__":
    webterm_web.start_reader()
    Thread(target=_tailscale_serve_autoconfig, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
