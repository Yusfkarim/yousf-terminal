"""Custom LLM providers (OpenAI-compatible + Ollama) shared by all web tools.

Provider: {id, label, base, wire, strategy, models:[...], keys:[{id,key,until,at,msg}]}
 - strategy "wait":   an exhausted key parks until its reset, queue position kept
                      (exhausted keys sit at the end, refreshed keys return to place)
 - strategy "delete": an exhausted key is removed permanently
Keys rotate automatically: first fresh key in original order is used; on a quota /
auth error the next key takes over.
Stored per-tool at <home>/providers.json (volume, survives deploys).
"""
import json
import os
import secrets
import time
import urllib.error
import urllib.request

DEAD = 4102444800          # "dead forever" marker (year 2100) when no reset info
WIRES = ("openai", "ollama")
STRATEGIES = ("wait", "delete")
DEFAULT_PARK = 3600          # seconds to park a key when no reset info is given
WAIT_CAP = 1800              # max total waiting per run


def _path(home):
    return os.path.join(home, "providers.json")


def _migrate(p):
    if "keys" not in p:
        p = dict(p)
        p["keys"] = [{"id": "k-" + secrets.token_hex(3), "key": p.pop("key", ""),
                      "until": 0, "at": 0, "msg": ""}] if p.get("key") else []
        p["models"] = [p.pop("model")] if p.get("model") else []
        p.setdefault("strategy", "wait")
    p.setdefault("strategy", "wait")
    p.setdefault("models", [])
    for k in p["keys"]:
        k.setdefault("until", 0)
        k.setdefault("at", 0)
        k.setdefault("msg", "")
    return p


def load(home):
    try:
        d = json.load(open(_path(home)))
        return [_migrate(p) for p in d.get("providers", [])
                if isinstance(p, dict) and p.get("id")]
    except Exception:
        return []


def _mask(key):
    key = key or ""
    if len(key) <= 6:
        return "****"
    return "****" + key[-4:]


def list_masked(home):
    out = []
    for p in load(home):
        q = dict(p)
        q["keys"] = [{"id": k["id"], "masked": _mask(k["key"]),
                      "until": k["until"], "at": k["at"], "msg": (k["msg"] or "")[:160],
                      "quota": k.get("quota")}
                     for k in p["keys"]]
        out.append(q)
    return out


def save(home, providers):
    os.makedirs(home, exist_ok=True)
    json.dump({"providers": providers}, open(_path(home), "w"), indent=1)


def get_by_id(home, pid):
    for p in load(home):
        if p.get("id") == pid:
            return p
    return None


def _store(home, p):
    provs = load(home)
    for i, x in enumerate(provs):
        if x["id"] == p["id"]:
            provs[i] = p
            break
    save(home, provs)


def add(home, label, base, wire, strategy, keys, models):
    label = (label or "").strip() or "custom"
    base = (base or "").strip().rstrip("/")
    wire = wire if wire in WIRES else "openai"
    strategy = strategy if strategy in STRATEGIES else "wait"
    if not base:
        return None, "base url is required"
    ks = [{"id": "k-" + secrets.token_hex(3), "key": (k or "").strip(),
           "until": 0, "at": 0, "msg": ""} for k in (keys or []) if (k or "").strip()]
    p = {"id": "p-" + secrets.token_hex(4), "label": label, "base": base,
         "wire": wire, "strategy": strategy, "models": list(models or []),
         "keys": ks}
    provs = load(home)
    provs.append(p)
    save(home, provs)
    return p, None


def add_key(home, pid, key):
    p = get_by_id(home, pid)
    if not p or not (key or "").strip():
        return None
    p["keys"].append({"id": "k-" + secrets.token_hex(3), "key": key.strip(),
                      "until": 0, "at": 0, "msg": ""})
    _store(home, p)
    return p


def revive_key(home, pid, kid):
    p = get_by_id(home, pid)
    if not p:
        return None
    for k in p["keys"]:
        if k["id"] == kid:
            k["until"] = 0
            k["msg"] = ""
    _store(home, p)
    return p


def remove_key(home, pid, kid):
    p = get_by_id(home, pid)
    if not p:
        return False
    p["keys"] = [k for k in p["keys"] if k["id"] != kid]
    _store(home, p)
    return True


def remove(home, pid):
    save(home, [p for p in load(home) if p.get("id") != pid])
    return True


def set_strategy(home, pid, strategy):
    p = get_by_id(home, pid)
    if not p or strategy not in STRATEGIES:
        return None
    p["strategy"] = strategy
    _store(home, p)
    return p


def _chat_url(p):
    base = p["base"]
    if p["wire"] == "ollama":
        if base.endswith("/api/chat"):
            return base
        if base.endswith("/api"):
            return base + "/chat"
        return base + "/api/chat"
    if base.endswith("/chat/completions"):
        return base
    if base.endswith("/v1"):
        return base + "/chat/completions"
    return base + "/v1/chat/completions"


def _models_url(p):
    base = p["base"]
    if p["wire"] == "ollama":
        return base + "/api/tags" if not base.endswith("/api/tags") else base
    if base.endswith("/models"):
        return base
    if base.endswith("/v1"):
        return base + "/models"
    return base + "/v1/models"


def _reset_from(exc_or_headers, msg=""):
    """Best-effort reset timestamp: Retry-After / ratelimit headers / text."""
    import email.utils
    hdrs = getattr(exc_or_headers, "headers", None) or exc_or_headers or {}
    def h(name):
        try:
            return hdrs.get(name)
        except Exception:
            return None
    ra = h("Retry-After") or h("retry-after")
    if ra:
        try:
            return time.time() + float(ra)
        except Exception:
            try:
                return email.utils.parsedate_to_datetime(ra).timestamp()
            except Exception:
                pass
    for name in ("x-ratelimit-reset-requests", "x-ratelimit-reset-tokens",
                 "x-ratelimit-reset", "ratelimit-reset", "x-ratelimit-reset-requests"):
        v = h(name)
        if v:
            try:
                val = float(v)
                return val if val > 1e9 else time.time() + val
            except Exception:
                pass
    import re as _re
    m = _re.search(r"(?:reset|retry)\s*(?:in|after)?\s*(\d+)\s*(s|sec|seconds|m|min|minutes|h|hours)?",
                   (msg or "").lower())
    if m:
        n = float(m.group(1))
        unit = (m.group(2) or "s")[:1]
        mult = {"s": 1, "m": 60, "h": 3600}.get(unit, 1)
        return time.time() + n * mult
    m = _re.search(r"(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2})?)", msg or "")
    if m:
        try:
            import datetime
            return datetime.datetime.fromisoformat(m.group(1).replace(" ", "T")).timestamp()
        except Exception:
            pass
    return None


def probe_quota(p, key):
    """Best-effort quota/limit info for one key (real calls only)."""
    out = {"at": time.time(), "detail": "", "remaining": None,
           "limit": None, "reset": None}
    try:
        with _req(_models_url(p), key) as resp:
            hdrs = resp.headers
            rem = (hdrs.get("x-ratelimit-remaining-requests")
                   or hdrs.get("anthropic-ratelimit-requests-remaining"))
            lim = (hdrs.get("x-ratelimit-limit-requests")
                   or hdrs.get("anthropic-ratelimit-requests-limit"))
            rst = _reset_from(hdrs)
            if rem: out["remaining"] = rem
            if lim: out["limit"] = lim
            if rst: out["reset"] = rst
            body = resp.read().decode("utf8", "ignore")
        if "openrouter.ai" in p["base"]:
            try:
                with _req(p["base"].rstrip("/") + "/credits", key) as r2:
                    d = json.loads(r2.read().decode() or "{}")
                data = d.get("data") or {}
                if data.get("total_credits") is not None:
                    out["remaining"] = round(float(data["total_credits"])
                                             - float(data.get("total_usage") or 0), 2)
                    out["limit"] = data["total_credits"]
                    out["detail"] = "credits left: %s of %s" % (out["remaining"], out["limit"])
            except Exception:
                pass
        if out["remaining"] is None and out["limit"] is None:
            out["detail"] = "provider exposes no quota info — limit unknown until a key fails"
        elif not out["detail"]:
            out["detail"] = "remaining %s / %s" % (out["remaining"], out["limit"])
        return out
    except urllib.error.HTTPError as e:
        rst = _reset_from(e, e.read()[:300].decode("utf8", "ignore"))
        out["detail"] = "HTTP %s" % e.code
        out["reset"] = rst
        return out
    except Exception as e:
        out["detail"] = "unreachable: %s" % str(e)[:120]
        return out


def _req(url, key=None, data=None, timeout=30):
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    body = json.dumps(data).encode() if data is not None else None
    r = urllib.request.Request(url, data=body, headers=headers,
                               method="POST" if data is not None else "GET")
    return urllib.request.urlopen(r, timeout=timeout)


KEY_ERR_MARKERS = ("401", "402", "403", "429", "quota", "rate limit", "usage limit",
                   "insufficient", "credit", "limit reached", "too many requests",
                   "exhausted", "billing")


def _is_key_error(err):
    low = (err or "").lower()
    return any(m in low for m in KEY_ERR_MARKERS)


def fetch_models(home, p, key=None):
    """Real model list from the provider; saves it on the provider."""
    keys = [key] if key else [k["key"] for k in sorted(
        p["keys"], key=lambda k: k["until"])]
    keys = keys or [""]
    last = None
    for k in keys:
        try:
            with _req(_models_url(p), k) as resp:
                d = json.loads(resp.read().decode() or "{}")
            if p["wire"] == "ollama":
                names = [m.get("name") for m in d.get("models", []) if m.get("name")]
            else:
                names = [m.get("id") for m in d.get("data", []) if m.get("id")]
            if not names:
                return [], "provider replied but listed no models"
            p["models"] = names
            _store(home, p)
            return names, None
        except Exception as e:
            last = str(e)[:200]
    return [], last or "cannot reach provider"


def test_key(home, p, key):
    """Real check for one key: model list, else a tiny chat."""
    try:
        with _req(_models_url(p), key) as resp:
            d = json.loads(resp.read().decode() or "{}")
        if p["wire"] == "ollama":
            names = [m.get("name") for m in d.get("models", []) if m.get("name")]
        else:
            names = [m.get("id") for m in d.get("data", []) if m.get("id")]
        q = probe_quota(p, key)
        for k in p["keys"]:
            if k["key"] == key:
                k["quota"] = q
        _store(home, p)
        return {"ok": True, "detail": "connected; %d models%s%s" % (
            len(names), "" if not p["models"] or set(p["models"]) & set(names)
            else " (saved list: %d)" % len(p["models"]),
            " · " + q["detail"] if q["detail"] else ""),
            "models": names[:60], "quota": q}
    except urllib.error.HTTPError as e:
        if e.code not in (404, 405):
            return {"ok": False, "detail": "HTTP %s: %s" % (
                e.code, e.read()[:200].decode("utf8", "ignore"))}
    except Exception as e:
        return {"ok": False, "detail": "cannot reach provider: %s" % str(e)[:200]}
    model = (p.get("models") or ["test"])[0]
    got = []
    ok, err = _stream_one(p, key, model, [{"role": "user", "content": "ping"}],
                          lambda t: got.append(t), max_tokens=8, timeout=30)
    if ok:
        return {"ok": True, "detail": "chat ok (no /models endpoint); replied: %s"
                % "".join(got)[:80], "models": []}
    return {"ok": False, "detail": err or "chat failed"}


def available_keys(p):
    now = time.time()
    return [k for k in p["keys"] if k["until"] <= now]


def _mark_key(home, p, k, err, reset_at=None):
    if p.get("strategy") == "delete":
        p["keys"] = [x for x in p["keys"] if x["id"] != k["id"]]
    else:
        k["until"] = reset_at if reset_at and reset_at > time.time() else DEAD
        k["at"] = time.time()
        k["msg"] = (err or "")[:160]
    _store(home, p)


def _stream_one(p, key, model, messages, on_delta, max_tokens=None, timeout=900):
    data = {"model": model, "messages": messages, "stream": True}
    if max_tokens:
        data["max_tokens"] = max_tokens
    try:
        resp = _req(_chat_url(p), key, data, timeout=timeout)
    except urllib.error.HTTPError as e:
        body = e.read()[:300].decode("utf8", "ignore")
        rst = _reset_from(e, body)
        return False, ("HTTP %s: %s" % (e.code, body), rst)
    except Exception as e:
        return False, ("cannot reach provider: %s" % str(e)[:200], None)
    try:
        if p["wire"] == "ollama":
            for raw in resp:
                line = raw.decode("utf8", "ignore").strip()
                if not line:
                    continue
                try:
                    o = json.loads(line)
                except Exception:
                    continue
                if o.get("error"):
                    return False, (str(o["error"])[:300], None)
                t = ((o.get("message") or {}).get("content")) or ""
                if t:
                    on_delta(t)
                if o.get("done"):
                    break
            return True, None
        buf = b""
        while True:
            chunk = resp.read(1)
            if not chunk:
                break
            buf += chunk
            if chunk == b"\n":
                line = buf.decode("utf8", "ignore").strip()
                buf = b""
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if payload == "[DONE]":
                    break
                try:
                    o = json.loads(payload)
                except Exception:
                    continue
                if o.get("error"):
                    return False, (json.dumps(o["error"])[:300], None)
                ch = (o.get("choices") or [{}])[0]
                t = (ch.get("delta") or {}).get("content") or ch.get("text") or ""
                if t:
                    on_delta(t)
        return True, None
    except Exception as e:
        return False, ("stream error: %s" % str(e)[:200], None)
    finally:
        try:
            resp.close()
        except Exception:
            pass


def stream_chat(home, p, messages, on_delta, on_key=None, on_wait=None,
                timeout=900, model=None):
    """Stream with automatic key rotation / parking / deletion."""
    model = model or (p.get("models") or [None])[0]
    if not model:
        return False, "provider has no models — fetch models first"
    tried, err_last = set(), None
    started = time.time()
    while True:
        avail = [k for k in available_keys(p) if k["id"] not in tried]
        if not avail:
            exhausted = [k for k in p["keys"]
                         if time.time() < k["until"] < DEAD]
            if (p.get("strategy") == "wait" and exhausted
                    and time.time() - started < WAIT_CAP):
                wait = min(k["until"] for k in exhausted) - time.time()
                if on_wait:
                    on_wait(max(1, int(wait)))
                time.sleep(min(max(wait, 1), 15))
                continue
            if not p["keys"]:
                return False, err_last or "provider has no keys left (deleted)"
            if any(k["until"] >= DEAD for k in p["keys"]):
                return False, ("all keys dead (no reset info) — revive or add a key",
                               None)
            return False, err_last or "no usable key available"
        k = avail[0]
        ok, res = _stream_one(p, k["key"], model, messages, on_delta, timeout=timeout)
        if ok:
            return True, None
        err, rst = (res if isinstance(res, tuple) else (res, None))
        err_last = err
        if _is_key_error(err):
            tried.add(k["id"])
            masked = _mask(k["key"])
            _mark_key(home, p, k, err, rst)
            dead = not (rst and rst > time.time())
            if on_key:
                on_key(masked, (err or "")[:120],
                       "delete" if p.get("strategy") == "delete"
                       else ("dead" if dead else "wait"))
            continue
        return False, err
