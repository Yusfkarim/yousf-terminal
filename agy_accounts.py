"""Multi-account pool for the Antigravity CLI (agy).

Same isolation idea as cursor_accounts: one HOME per account, because agy
keeps its OAuth tokens under $HOME/.gemini. Headless sign-in works like the
SSH flow: `agy` prints a Google OAuth URL, the user signs in in a real
browser, the callback page shows an authorization code, and that code is
pasted back here (POST api/accounts/code) and written to the waiting
process' stdin.
"""
import json, os, pty, re, subprocess, threading, time, pathlib, shutil

BASE = pathlib.Path(os.environ.get("AGY_WEB_HOME", "/data/agy-web")) / "accounts"
INDEX_FILE = BASE / "index.json"
LIMITS_FILE = BASE / "limits.json"
EXHAUST_WINDOW = 1800          # seconds to skip an account after a limit hit
LOGIN_TTL = 90                 # agy itself stops waiting after 60 s
URL_RE = re.compile(r"(https://accounts\.google\.com/o/oauth2/auth\?\S+)")
LOCK = threading.Lock()
from limit_times import parse_reset, reset_eta   # shared reset-time parsing
LOGINS = {}                    # slug -> {"proc": Popen, "url": str, "started": float}
# Probing the CLI is an authentication attempt against the vendor: doing it
# every few seconds made Cursor mail "unrecognized device" alerts. Ten minutes
# keeps the Accounts sheet honest without hammering the auth endpoint.
STATUS_TTL = 600

_STATUS_CACHE = {}

BIN_CANDIDATES = (
    "/data/agy-runtime/.local/bin/agy",     # bootstrapped on the Fly volume
    os.path.expanduser("~/.local/bin/agy"),
    "/usr/local/bin/agy",
    "/usr/bin/agy",
)


def _bin():
    env = os.environ.get("AGY_BIN")
    if env:
        found = shutil.which(env) or (env if os.access(env, os.X_OK) else None)
        if found:
            return found
    found = shutil.which("agy")
    if found:
        return found
    for cand in BIN_CANDIDATES:
        if cand and os.access(cand, os.X_OK):
            return cand
    return None


def bin_error():
    return ("agy (Antigravity CLI) is not installed yet. The server installs "
            "it on the volume at first boot; wait a minute and press retry.")


def account_home(slug):
    return BASE / slug


def valid_slug(slug):
    return bool(re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,31}", slug or ""))


def slugify(label):
    s = re.sub(r"[^a-z0-9._-]+", "-", (label or "").lower()).strip("-.")
    return s or "agy"


def _env(slug):
    home = account_home(slug)
    home.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(home, 0o700)
    except OSError:
        pass
    # per-account HOME: agy stores OAuth tokens in $HOME/.gemini
    return {**os.environ,
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(home / ".config"),
            "XDG_DATA_HOME": str(home / ".local" / "share"),
            "XDG_CACHE_HOME": str(home / ".cache"),
            "NO_COLOR": "1",
            "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin")}


# ---------------------------------------------------------------- index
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


def remove(slug):
    if not valid_slug(slug):
        return False
    index = load_index()
    index.pop(slug, None)
    save_index(index)
    target = account_home(slug)
    subprocess.run(["rm", "-rf", str(target)], check=False)
    LOGINS.pop(slug, None)
    return True


# ---------------------------------------------------------------- limits
def load_limits():
    try:
        if LIMITS_FILE.exists():
            return json.loads(LIMITS_FILE.read_text())
    except Exception:
        pass
    return {}


EXHAUST_MAX = 6 * 3600         # never trust a reset claim further out than this


def mark_exhausted(slug, msg=""):
    """Park the account until the vendor's own reset time (when it gives one)."""
    try:
        data = load_limits()
        now = time.time()
        eta = reset_eta(msg)
        until = now + EXHAUST_WINDOW
        if eta and eta > now:
            until = min(eta, now + EXHAUST_MAX)
        data[slug] = {"until": until, "at": now, "msg": (msg or "")[:400],
                      "reset": parse_reset(msg), "reset_at": eta}
        BASE.mkdir(parents=True, exist_ok=True)
        LIMITS_FILE.write_text(json.dumps(data, indent=2))
    except Exception:
        pass


def soonest_reset(only_signed_in=True):
    """(slug, until) of the parked account that becomes usable again first."""
    now = time.time()
    best = (None, None)
    for slug, ent in load_limits().items():
        until = ent.get("until", 0) if isinstance(ent, dict) else float(ent or 0)
        if until <= now:
            continue
        if only_signed_in and not _status(slug).get("logged_in"):
            continue
        if best[1] is None or until < best[1]:
            best = (slug, until)
    return best


def limit_info(slug):
    ent = load_limits().get(slug)
    if not ent:
        return None
    if ent.get("until", 0) < time.time():
        return {"hit": True, "parked": False, "at": ent.get("at"),
                "msg": ent.get("msg"), "reset": ent.get("reset")}
    return {"hit": True, "parked": True, "until": ent.get("until"),
            "at": ent.get("at"), "msg": ent.get("msg"), "reset": ent.get("reset")}


# ---------------------------------------------------------------- status
def forget_status(slug=None):
    """Drop cached CLI status so the next read probes the vendor again."""
    if slug is None:
        _STATUS_CACHE.clear()
    else:
        _STATUS_CACHE.pop(slug, None)


def _status(slug, fresh=False):
    now = time.time()
    hit = _STATUS_CACHE.get(slug)
    if hit and not fresh and now - hit[0] < STATUS_TTL:
        return hit[1]
    out = {"logged_in": False, "raw": "", "email": None, "plan": None}
    binary = _bin()
    if binary is None:
        out["raw"] = "agy not installed yet"
        return out
    try:
        r = subprocess.run([binary, "models"], env=_env(slug),
                           capture_output=True, text=True, timeout=40,
                           stdin=subprocess.DEVNULL)
        text = ((r.stdout or "") + (r.stderr or "")).strip()
        out["raw"] = text[:300]
        low = text.lower()
        out["logged_in"] = ("authentication required" not in low
                            and "authentication failed" not in low
                            and bool(text) and r.returncode == 0)
        m = re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", text)
        out["email"] = m.group(0) if m else None
    except Exception as exc:
        out["raw"] = "status failed: %s" % exc
    _STATUS_CACHE[slug] = (now, out)
    return out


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


def pick(exclude=()):
    now = time.time()
    limits = load_limits()
    for acc in pool():
        if acc["slug"] in exclude or not acc["signed_in"]:
            continue
        until = (limits.get(acc["slug"]) or {}).get("until", 0)
        if until > now:
            continue
        return acc["slug"]
    return None


# ---------------------------------------------------------------- login
def login_state(slug):
    st = _status(slug)
    info = LOGINS.get(slug)
    if not st.get("logged_in") and info and info.get("started") and \
            time.time() - float(info.get("started") or 0) < LOGIN_TTL:
        st = _status(slug, fresh=True)   # a login is in flight: probe now
    out = {"state": "waiting", "detail": st.get("raw", "waiting for sign-in"),
           "url": (info or {}).get("url"), "email": st.get("email"),
           "plan": st.get("plan"), "limit": limit_info(slug)}
    if st.get("logged_in"):
        out["state"] = "ready"
        out["detail"] = "signed in"
    else:
        started = (info or {}).get("started") or 0
        if time.time() - started > LOGIN_TTL:
            out["state"] = "expired"
            out["detail"] = "the sign-in window closed - request a new link"
    return out


def start_login(slug, label=None):
    """Spawn `agy models`; it prints the Google OAuth URL and waits for a code."""
    with LOCK:
        slug = register(slug, label or slug)
        binary = _bin()
        if binary is None:
            return None, None
        old = LOGINS.get(slug)
        if old and old.get("proc") and old["proc"].poll() is None:
            return old["proc"], old.get("url")
        logp = account_home(slug) / "login.log"
        logp.parent.mkdir(parents=True, exist_ok=True)
        logf = open(logp, "w", encoding="utf-8", errors="replace")
        # agy only enters the interactive sign-in path (print the OAuth URL,
        # then wait for a pasted code) when stdin is a TTY - hence the pty.
        # A minimal print turn is started and killed once tokens are saved.
        master, slave = pty.openpty()
        try:
            proc = subprocess.Popen([binary, "-p", "ok"], env=_env(slug),
                                    stdout=logf, stderr=subprocess.STDOUT,
                                    stdin=slave, start_new_session=True)
        except OSError as exc:
            os.close(master)
            os.close(slave)
            logf.write("failed to run %s: %s\n" % (binary, exc))
            logf.flush()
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
        os.close(slave)
        LOGINS[slug] = {"proc": proc, "url": url, "started": time.time(),
                        "logf": logf, "pty": master}
        return proc, url


def submit_code(slug, code):
    """Feed the pasted authorization code back to the waiting agy process."""
    info = LOGINS.get(slug)
    if not info or info.get("proc") is None or info["proc"].poll() is not None:
        return False, "no waiting sign-in for this account - request a new link"
    try:
        os.write(info["pty"], (code.strip() + "\n").encode())
    except Exception as exc:
        return False, "could not submit the code: %s" % exc
    deadline = time.time() + 25
    done_msg = None
    while time.time() < deadline:
        _STATUS_CACHE.pop(slug, None)
        st = _status(slug)
        if st.get("logged_in"):
            done_msg = "signed in"
            break
        if info["proc"].poll() is not None:
            break
        time.sleep(1)
    if done_msg is None:
        _STATUS_CACHE.pop(slug, None)
        if _status(slug).get("logged_in"):
            done_msg = "signed in"
    if done_msg:
        proc = info.get("proc")
        if proc and proc.poll() is None:
            proc.kill()          # stop the minimal turn; tokens are saved
        try:
            os.close(info["pty"])
        except Exception:
            pass
        return True, done_msg
    return False, "code submitted but agy did not confirm sign-in yet"
