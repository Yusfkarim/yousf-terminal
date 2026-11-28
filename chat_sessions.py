"""Saved chat sessions + workspace checkpoints (codex-style, for both webs).

Sessions live under <home>/sessions/<id>.json and hold every turn plus the
git checkpoint of the workspace taken right after that turn finished. The
rewind button truncates the conversation after a chosen turn AND rolls the
workspace back to that turn's checkpoint (git reset --hard + clean), so the
work done by later turns really disappears.
"""
import json, os, re, subprocess, time, pathlib, secrets

CHECKPOINT_MARK = "web-turn-checkpoint"


# ------------------------------------------------------------------ sessions
def sessions_dir(home):
    d = pathlib.Path(home) / "sessions"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _path(home, sid):
    return sessions_dir(home) / ("%s.json" % sid)


def new_session(home, account="", cwd="", title=""):
    sid = secrets.token_hex(8)
    data = {"id": sid, "title": title or "", "account": account, "cwd": cwd,
            "cli_session": None, "created": time.time(),
            "updated": time.time(), "turns": []}
    _path(home, sid).write_text(json.dumps(data, indent=2))
    return data


def get(home, sid):
    p = _path(home, sid)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text())
    except Exception:
        return None


def save(home, data):
    data["updated"] = time.time()
    _path(home, data["id"]).write_text(json.dumps(data, indent=2))


def list_meta(home):
    out = []
    for p in sorted(sessions_dir(home).glob("*.json")):
        try:
            d = json.loads(p.read_text())
        except Exception:
            continue
        first_user = next((t["text"] for t in d.get("turns", [])
                           if t.get("role") == "user"), "")
        out.append({"id": d["id"], "title": d.get("title") or first_user[:40] or "new chat",
                    "account": d.get("account"), "created": d.get("created", 0),
                    "updated": d.get("updated", 0), "turns": len(d.get("turns", []))})
    out.sort(key=lambda m: m["updated"], reverse=True)
    return out


def rename(home, sid, title):
    d = get(home, sid)
    if not d:
        return None
    d["title"] = (title or "")[:80]
    save(home, d)
    return d["title"]


def forget(home, sid):
    p = _path(home, sid)
    if p.exists():
        p.unlink()
        return True
    return False


def append_turn(home, sid, role, text, checkpoint=None, account=None,
                cli_session=None, model=None):
    d = get(home, sid) or new_session(home)
    if d["id"] != sid:
        d = new_session(home)
        d["id"] = sid
    turn = {"role": role, "text": text, "ts": time.time(),
            "checkpoint": checkpoint}
    if model:
        turn["model"] = model          # which model produced this answer
    if account:
        turn["account"] = account      # which account served it
    d["turns"].append(turn)
    if account:
        d["account"] = account
    if cli_session:
        d["cli_session"] = cli_session
    if not d.get("title"):
        first = next((t["text"] for t in d["turns"] if t["role"] == "user"), "")
        d["title"] = first[:40]
    save(home, d)
    return d


def truncate_after(home, sid, turn_idx):
    """Keep turns[0:turn_idx]; return (session, checkpoint sha to restore)."""
    d = get(home, sid)
    if not d:
        return None, None
    kept = d["turns"][:turn_idx]
    sha = None
    for t in reversed(kept):
        if t.get("checkpoint"):
            sha = t["checkpoint"]
            break
    d["turns"] = kept
    d["cli_session"] = None      # later turns are gone: start a fresh CLI chat
    save(home, d)
    return d, sha


# ------------------------------------------------------------------ git repo
def ensure_repo(cwd):
    if not cwd or not os.path.isdir(cwd):
        return False
    if os.path.isdir(os.path.join(cwd, ".git")):
        return True
    try:
        subprocess.run(["git", "init", "-q"], cwd=cwd, check=True,
                       capture_output=True, timeout=30)
        subprocess.run(["git", "config", "user.email", "web@local"],
                       cwd=cwd, check=True, capture_output=True, timeout=15)
        subprocess.run(["git", "config", "user.name", "web"],
                       cwd=cwd, check=True, capture_output=True, timeout=15)
        return True
    except Exception:
        return False


def _git(cwd, *args):
    # safe.directory=* : the workspace may be owned by the service user while
    # a repair shell runs as root (git otherwise refuses with "dubious ownership")
    return subprocess.run(["git", "-c", "safe.directory=*"] + list(args),
                          cwd=cwd, capture_output=True, text=True, timeout=120)


def checkpoint(cwd, label=""):
    """Commit the workspace state; returns the commit sha (or None)."""
    if not ensure_repo(cwd):
        return None
    try:
        _git(cwd, "add", "-A")
        r = _git(cwd, "commit", "-q", "--allow-empty",
                 "-m", "%s %s" % (CHECKPOINT_MARK, label))
        if r.returncode != 0:
            return None
        r = _git(cwd, "rev-parse", "HEAD")
        return r.stdout.strip() or None
    except Exception:
        return None


def rewind(cwd, sha):
    """Roll the workspace back to a checkpoint, deleting later work."""
    if not cwd or not sha or not os.path.isdir(os.path.join(cwd, ".git")):
        return False, "no workspace checkpoint available"
    r = _git(cwd, "reset", "--hard", sha)
    if r.returncode != 0:
        return False, (r.stderr or "git reset failed")[:300]
    c = _git(cwd, "clean", "-fd")
    return True, "workspace rolled back; later work removed"


def apply_system_prompt(cwd, text, kind):
    """Write the editable system prompt where the CLI really reads it.

    kind="cursor": a .cursor/rules file (alwaysApply). kind="agy": a managed
    block inside AGENTS.md.
    """
    if not cwd or not os.path.isdir(cwd):
        return False
    text = (text or "").strip()
    try:
        if kind == "cursor":
            d = pathlib.Path(cwd) / ".cursor" / "rules"
            d.mkdir(parents=True, exist_ok=True)
            f = d / "zz-web-system-prompt.mdc"
            if text:
                f.write_text("---\ndescription: web system prompt\n"
                             "globs:\nalwaysApply: true\n---\n" + text + "\n")
            elif f.exists():
                f.unlink()
            return True
        tag = "codex" if kind == "codex" else "agy"
        start = "<!-- %s-web-system-prompt:start -->" % tag
        end = "<!-- %s-web-system-prompt:end -->" % tag
        f = pathlib.Path(cwd) / "AGENTS.md"
        old = f.read_text() if f.exists() else ""
        block = ""
        if text:
            block = start + "\n" + text + "\n" + end + "\n"
        if start in old and end in old:
            old = re.sub(re.escape(start) + r".*?" + re.escape(end) + r"\n?",
                         block, old, flags=re.S)
        else:
            old = (old.rstrip() + "\n\n" if old.strip() else "") + block
        f.write_text(old)
        return True
    except Exception:
        return False
