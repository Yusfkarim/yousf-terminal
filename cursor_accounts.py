"""Multi-account pool for the Cursor CLI (cursor-agent).

Every account is one isolated CURSOR_CONFIG_DIR: credentials and settings
live inside that directory (AGENT_CLI_CREDENTIAL_STORE=file keeps them in a
plain owner-only file, which is what a container without a keychain needs).
Several accounts can stay signed in at the same time; the pool serves one
account at a time and moves on when a usage limit is hit.
"""
import json, os, re, subprocess, threading, time, pathlib, shutil

BASE = pathlib.Path(os.environ.get("CURSOR_WEB_HOME", "/data/cursor-web")) / "accounts"
INDEX_FILE = BASE / "index.json"
STATE_FILE = BASE / "login-state.json"
EXHAUSTED_FILE = BASE / "exhausted.json"
EXHAUST_WINDOW = 1800          # seconds to skip an account after a limit hit
LOGIN_TTL = 600                # a login link stays valid this long
URL_RE = re.compile(r"(https://cursor\.com/loginDeepControl\?\S+)")
LOCK = threading.Lock()
from limit_times import parse_reset, reset_eta   # shared reset-time parsing


BIN_CANDIDATES = (
    "/data/cursor-runtime/.local/bin/cursor-agent",   # bootstrapped on the Fly volume
    os.path.expanduser("~/.local/bin/cursor-agent"),
    "/usr/local/bin/cursor-agent",
    "/usr/bin/cursor-agent",
)


def _bin():
    """Absolute path to cursor-agent, or None when it is not installed yet."""
    env = os.environ.get("CURSOR_BIN")
    if env:
        found = shutil.which(env) or (env if os.access(env, os.X_OK) else None)
        if found:
            return found
    found = shutil.which("cursor-agent")
    if found:
        return found
    for cand in BIN_CANDIDATES:
        if cand and os.access(cand, os.X_OK):
            return cand
    return None


def bin_error():
    return ("cursor-agent is not installed yet. The server installs it on the "
            "volume at first boot; wait a minute and press retry.")


def account_home(slug):
    return BASE / slug


def valid_slug(slug):
    return bool(re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,31}", slug or ""))


def slugify(label):
    slug = re.sub(r"[^a-z0-9._-]+", "-", (label or "").lower()).strip("-.")
    return valid_slug(slug) and slug or "account"


def load_index():
    try:
        if INDEX_FILE.exists():
            return json.loads(INDEX_FILE.read_text())
    except Exception:
        pass
    return {}


def save_index(index):
    BASE.mkdir(parents=True, exist_ok=True)
    INDEX_FILE.write_text(json.dumps(index, indent=2))


def register(slug, label):
    index = load_index()
    if slug not in index:
        index[slug] = {"label": label, "added": time.time()}
        save_index(index)
    return slug


def _env(slug):
    home = account_home(slug)
    home.mkdir(parents=True, exist_ok=True)
    os.chmod(home, 0o700)
    # HOME must be the account dir too: the CLI also falls back to a global
    # credential store under $HOME/.config, which made EVERY account look
    # signed in as soon as the first one was (a fresh config dir still
    # authenticated against the shared home).
    return {**os.environ,
            "CURSOR_CONFIG_DIR": str(home),
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(home / ".config"),
            "XDG_DATA_HOME": str(home / ".local" / "share"),
            "XDG_CACHE_HOME": str(home / ".cache"),
            "AGENT_CLI_CREDENTIAL_STORE": "file",
            "NO_OPEN_BROWSER": "1",
            "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin")}


def login_log(slug):
    return account_home(slug) / "login.log"


def start_login(slug, label=None):
    """Begin a browser login for one account; returns (proc, url|None)."""
    with LOCK:
        slug = register(slug, label or slug)
        logp = login_log(slug)
        logp.parent.mkdir(parents=True, exist_ok=True)
        logf = open(logp, "w", encoding="utf-8", errors="replace")
        binary = _bin()
        if binary is None:
            logf.write(bin_error() + "\n")
            logf.flush()
            save_login_state(slug, {"pid": None, "started": time.time(),
                                    "url": None, "error": bin_error()})
            return None, None
        try:
            proc = subprocess.Popen([binary, "login"], env=_env(slug),
                                    stdout=logf, stderr=subprocess.STDOUT,
                                    stdin=subprocess.DEVNULL, text=True,
                                    start_new_session=True)
        except OSError as exc:
            logf.write("failed to run %s: %s\n" % (binary, exc))
            logf.flush()
            save_login_state(slug, {"pid": None, "started": time.time(),
                                    "url": None, "error": str(exc)})
            return None, None
        url = None
        deadline = time.time() + 30
        while time.time() < deadline and url is None:
            if proc.poll() is not None:
                break
            try:
                m = URL_RE.search(logp.read_text(errors="replace"))
                if m:
                    url = m.group(1)
            except Exception:
                pass
            if url is None:
                time.sleep(0.5)
        save_login_state(slug, {"pid": proc.pid, "started": time.time(), "url": url})
        return proc, url


def save_login_state(slug, state):
    data = load_login_states()
    data[slug] = state
    BASE.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(data, indent=2))


def load_login_states():
    try:
        if STATE_FILE.exists():
            return json.loads(STATE_FILE.read_text())
    except Exception:
        pass
    return {}


def login_state(slug):
    """live: is the account signed in yet?"""
    st = _status(slug)
    login = load_login_states().get(slug) or {}
    if not st.get("logged_in") and login.get("started") and \
            time.time() - float(login.get("started") or 0) < LOGIN_TTL:
        st = _status(slug, fresh=True)   # a login is in flight: probe now
    out = {"state": "waiting", "detail": st.get("raw", "waiting for the browser sign-in"),
           "url": (load_login_states().get(slug) or {}).get("url"),
           "email": st.get("email"), "plan": st.get("plan"),
           "limit": limit_info(slug)}
    if st.get("logged_in"):
        out["state"] = "ready"
        out["detail"] = "signed in"
    else:
        started = (load_login_states().get(slug) or {}).get("started") or 0
        if time.time() - started > LOGIN_TTL:
            out["state"] = "expired"
            out["detail"] = "the link expired - request a new one"
    return out


# Probing the CLI is an authentication attempt against the vendor: doing it
# every few seconds made Cursor mail "unrecognized device" alerts. Ten minutes
# keeps the Accounts sheet honest without hammering the auth endpoint.
STATUS_TTL = 600

_STATUS_CACHE = {}


def forget_status(slug=None):
    """Drop cached CLI status so the next read probes the vendor again."""
    if slug is None:
        _STATUS_CACHE.clear()
    else:
        _STATUS_CACHE.pop(slug, None)


def _status(slug, fresh=False):
    """Ask the CLI who is signed in for one config dir (cached 10 min)."""
    now = time.time()
    hit = _STATUS_CACHE.get(slug)
    if hit and not fresh and now - hit[0] < STATUS_TTL:
        return hit[1]
    out = {"logged_in": False, "raw": "", "email": None, "plan": None}
    if _bin() is None:
        out["raw"] = "cursor-agent not installed yet"
        return out
    try:
        r = subprocess.run([_bin(), "status", "--format", "json"], env=_env(slug),
                           capture_output=True, text=True, timeout=20)
        text = (r.stdout or r.stderr or "").strip()
        out["raw"] = text[:200]
        try:
            data = json.loads(text)
            # cursor-agent 2026.11 reports {"status":"authenticated",
            # "isAuthenticated":true,"hasAccessToken":true,
            # "userInfo":{"email":...}} -- the old keys (loggedIn/user/email)
            # never matched, so a signed-in account still read "not signed in".
            info = data.get("userInfo") or data.get("user") or {}
            if not isinstance(info, dict):
                info = {}
            out["logged_in"] = bool(
                data.get("loggedIn") or data.get("logged_in")
                or data.get("isAuthenticated")
                or data.get("hasAccessToken")
                or str(data.get("status", "")).lower() == "authenticated"
                or data.get("email") or info.get("email"))
            out["email"] = data.get("email") or info.get("email")
            out["plan"] = (data.get("plan") or data.get("membership")
                           or info.get("plan") or info.get("membership")
                           or info.get("subscriptionTier"))
        except Exception:
            low = text.lower()
            out["logged_in"] = ("not logged in" not in low
                                and "not signed in" not in low
                                and "unauthenticated" not in low
                                and ("logged in" in low or "signed in" in low
                                     or "authenticated" in low))
            m = re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", text)
            out["email"] = m.group(0) if m else None
    except Exception as exc:
        out["raw"] = f"status failed: {exc}"
    _STATUS_CACHE[slug] = (now, out)
    return out


def ready_slugs():
    return [s for s in load_index() if _status(s).get("logged_in")]


EXHAUST_MAX = 6 * 3600         # never trust a reset claim further out than this


def _load_exhausted():
    try:
        if EXHAUSTED_FILE.exists():
            return json.loads(EXHAUSTED_FILE.read_text())
    except Exception:
        pass
    return {}


def mark_exhausted(slug, msg=""):
    """Park the account until the vendor's own reset time (when it gives one)."""
    try:
        data = _load_exhausted()
        now = time.time()
        eta = reset_eta(msg)
        until = now + EXHAUST_WINDOW
        if eta and eta > now:
            until = min(eta, now + EXHAUST_MAX)
        data[slug] = {"until": until, "at": now, "msg": (msg or "")[:400],
                      "reset": parse_reset(msg), "reset_at": eta}
        BASE.mkdir(parents=True, exist_ok=True)
        EXHAUSTED_FILE.write_text(json.dumps(data, indent=2))
    except Exception:
        pass


def soonest_reset(only_signed_in=True):
    """(slug, until) of the parked account that becomes usable again first."""
    now = time.time()
    best = (None, None)
    for slug, ent in _load_exhausted().items():
        until = ent.get("until", 0) if isinstance(ent, dict) else float(ent or 0)
        if until <= now:
            continue
        if only_signed_in and not _status(slug).get("logged_in"):
            continue
        if best[1] is None or until < best[1]:
            best = (slug, until)
    return best


def limit_info(slug):
    """Real per-account limit state: what Cursor said and when it was caught."""
    try:
        ent = json.loads(EXHAUSTED_FILE.read_text()).get(slug) if EXHAUSTED_FILE.exists() else None
    except Exception:
        ent = None
    if not ent:
        return None
    if isinstance(ent, (int, float)):        # legacy plain timestamp
        ent = {"until": float(ent), "at": float(ent) - EXHAUST_WINDOW, "msg": "", "reset": None}
    if ent.get("until", 0) < time.time():
        return {"hit": True, "parked": False, "at": ent.get("at"),
                "msg": ent.get("msg"), "reset": ent.get("reset")}
    return {"hit": True, "parked": True, "until": ent.get("until"),
            "at": ent.get("at"), "msg": ent.get("msg"), "reset": ent.get("reset")}


def pick(exclude=()):
    """First signed-in, non-exhausted account; None when the pool is empty."""
    data = {}
    try:
        if EXHAUSTED_FILE.exists():
            data = json.loads(EXHAUSTED_FILE.read_text())
    except Exception:
        pass
    now = time.time()
    for slug in load_index():
        if slug in exclude:
            continue
        ent = data.get(slug, 0)
        until = ent.get("until", 0) if isinstance(ent, dict) else float(ent or 0)
        if until > now:
            continue
        if _status(slug).get("logged_in"):
            return slug
    return None


def pool():
    out = []
    for slug, meta in load_index().items():
        st = _status(slug)
        out.append({"slug": slug, "label": meta.get("label", slug),
                    "signed_in": bool(st.get("logged_in")),
                    "email": st.get("email"), "plan": st.get("plan"),
                    "limit": limit_info(slug),
                    "added": meta.get("added", 0)})
    out.sort(key=lambda a: a["added"])
    return out


def remove(slug):
    if not valid_slug(slug):
        return False
    index = load_index()
    index.pop(slug, None)
    save_index(index)
    target = account_home(slug)
    if target.is_dir():
        shutil.rmtree(target, ignore_errors=True)
    return True
