"""Extract live tool/shell events from CLI stream-json lines (cursor-agent & agy).

Returns dicts for the web UI: {"phase":"start"|"end", "name", "cmd", "id", "ok", "out"}
Tolerant by design: cursor-agent emits {"type":"tool_call","subtype":"started|completed",
"tool_call":{"shellToolCall":{"args":{...},"result":{...}}}}; agy's headless stream-json
uses its own envelope, so we also scan recursively for *ToolCall / tool_use / tool_result
shaped nodes.
"""
import json

_CMD_KEYS = ("CommandLine", "command", "cmd", "command_line", "shell_command", "script")
_ARG_KEYS = ("path", "file_path", "pattern", "query", "url", "description")
_OUT_KEYS = ("interleavedOutput", "stdout", "output", "content", "text", "stderr")


def _cmd_from(args):
    if not isinstance(args, dict):
        return ""
    for k in _CMD_KEYS:
        v = args.get(k)
        if isinstance(v, str) and v.strip():
            return v[:600]
    for k in _ARG_KEYS:
        v = args.get(k)
        if isinstance(v, str) and v.strip():
            return v[:300]
    try:
        return json.dumps(args, ensure_ascii=False)[:200]
    except Exception:
        return ""


def _out_of(res):
    if isinstance(res, str):
        return res[:4000]
    if isinstance(res, dict):
        for k in _OUT_KEYS:
            v = res.get(k)
            if isinstance(v, str) and v:
                return v[:4000]
        for v in res.values():
            if isinstance(v, dict):
                for k in _OUT_KEYS:
                    vv = v.get(k)
                    if isinstance(vv, str) and vv:
                        return vv[:4000]
        if res.get("failure") is not None:
            f = res["failure"]
            if isinstance(f, dict):
                for k in _OUT_KEYS + ("error", "message"):
                    vv = f.get(k)
                    if isinstance(vv, str) and vv:
                        return vv[:4000]
            return json.dumps(f, ensure_ascii=False)[:1000]
    try:
        return json.dumps(res, ensure_ascii=False)[:300]
    except Exception:
        return ""


def _ok_of(res):
    if isinstance(res, dict):
        nodes = [res] + [v for v in res.values() if isinstance(v, dict)]
        for n in nodes:
            for k in ("exitCode", "exit_code"):
                if k in n:
                    return n.get(k) in (0, None)
            if isinstance(n.get("success"), bool):
                return n["success"]
            if isinstance(n.get("is_error"), bool):
                return not n["is_error"]
        if res.get("failure") is not None:
            return False
    return True


def _pretty(name):
    n = (name or "tool").replace("ToolCall", "").replace("_", " ")
    return n.strip() or "tool"


def _from_toolcall_node(key, info, env):
    args = info.get("args") if isinstance(info.get("args"), dict) else info.get("input")
    res = info.get("result")
    phase = "end" if res is not None else "start"
    ev = {"phase": phase, "name": _pretty(key),
          "cmd": _cmd_from(args or {}),
          "id": env.get("call_id") or env.get("toolUseId") or info.get("toolCallId") or ""}
    if phase == "end":
        ev["ok"] = _ok_of(res)
        ev["out"] = _out_of(res)
    return ev


def _scan(o, depth=0):
    if depth > 6:
        return None
    if isinstance(o, list):
        for x in o[:6]:
            r = _scan(x, depth + 1)
            if r:
                return r
        return None
    if not isinstance(o, dict):
        return None
    for k, v in o.items():
        if isinstance(v, dict) and (k.endswith("ToolCall") or k in ("tool_call", "toolCall")):
            inner = None
            for kk, vv in v.items():
                if isinstance(vv, dict) and (kk.endswith("ToolCall") or "args" in vv or "result" in vv):
                    inner = (kk, vv)
                    break
            if inner:
                return _from_toolcall_node(inner[0], inner[1], o)
            if "args" in v or "result" in v:
                return _from_toolcall_node(k, v, o)
    t = o.get("type")
    if t == "tool_use":
        return {"phase": "start", "name": _pretty(o.get("name")),
                "cmd": _cmd_from(o.get("input") or {}),
                "id": o.get("id") or ""}
    if t == "tool_result":
        return {"phase": "end", "name": "tool", "cmd": "",
                "id": o.get("tool_use_id") or "",
                "ok": not o.get("is_error"), "out": _out_of(o.get("content"))}
    if isinstance(o.get("name"), str) and o.get("name") in ("run_command", "shell", "bash") \
            and isinstance(o.get("args"), dict) and _cmd_from(o["args"]):
        return {"phase": "start", "name": o["name"], "cmd": _cmd_from(o["args"]),
                "id": o.get("id") or o.get("call_id") or ""}
    for v in o.values():
        if isinstance(v, (dict, list)):
            r = _scan(v, depth + 1)
            if r:
                return r
    return None


def tool_event(obj):
    if not isinstance(obj, dict):
        return None
    if obj.get("event") == "step_update":          # agy schema
        su = obj.get("step_update") or {}
        if su.get("step_type") == "tool":
            ti = su.get("tool_info") or {}
            params = ti.get("parameters") or {}
            cmd = params.get("CommandLine") or params.get("command") or _cmd_from(params)
            name = su.get("tool_name") or ti.get("name") or "tool"
            sid = str(su.get("step_index", ""))
            if su.get("state") == "DONE":
                out = ti.get("output") or ""
                import re as _re
                m = _re.search(r"exited with code (\d+)", out or "")
                ok = (m.group(1) == "0") if m else True
                return {"phase": "end", "name": _pretty(name), "cmd": cmd,
                        "id": sid, "ok": ok, "out": out[:4000]}
            return {"phase": "start", "name": _pretty(name), "cmd": cmd, "id": sid}
        return None
    if obj.get("event") in ("init", "result"):
        return None
    t = obj.get("type")
    if t == "tool_call":
        tc = obj.get("tool_call")
        if isinstance(tc, dict):
            for k, v in tc.items():
                if isinstance(v, dict) and ("args" in v or "result" in v):
                    return _from_toolcall_node(k, v, obj)
        return None
    if t in ("assistant", "user", "message"):
        msg = obj.get("message")
        if isinstance(msg, dict):
            content = msg.get("content")
            if isinstance(content, list):
                for b in content:
                    if isinstance(b, dict) and b.get("type") in ("tool_use", "tool_result"):
                        r = _scan(b, 3) or (
                            {"phase": "start", "name": _pretty(b.get("name")),
                             "cmd": _cmd_from(b.get("input") or {}), "id": b.get("id") or ""}
                            if b.get("type") == "tool_use" else
                            {"phase": "end", "name": "tool", "cmd": "",
                             "id": b.get("tool_use_id") or "",
                             "ok": not b.get("is_error"),
                             "out": _out_of(b.get("content"))})
                        if r:
                            return r
    return _scan(obj, 0)
