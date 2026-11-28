"""Shared parsing of vendor rate-limit reset times.

Every tool (Cursor, Antigravity, Codex) needs the same thing when an account
runs out of usage: know WHEN it comes back, so the pool can park it for exactly
that long and keep serving from the next account instead of stopping the work.

Public helpers:
  parse_reset(msg) -> the reset hint as written by the vendor (or None)
  reset_eta(msg)   -> absolute epoch seconds for that hint (or None)
"""
import re
import time


def parse_reset(msg):
    """Pull a reset/retry time out of the vendor's own limit message.

    Handles ISO stamps, durations ('in 5 hours'), month-day ('Nov 21'),
    clock times ('5:00 PM') and bare epoch seconds.
    """
    m = re.search(
        r"(?:resets?|reset|retry|renew|renews|try again|back (?:at|in)|"
        r"available (?:at|in)|again (?:at|in))\s*"
        r"(?:in|at|on|after|by)?\s*"
        r"(\d{4}-\d{2}-\d{2}[T ][0-9:]+(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?"
        r"|\d+\s*(?:seconds?|secs?|s\b|minutes?|mins?|m\b|hours?|hrs?|h\b|days?|d\b)"
        r"|[A-Za-z]{3,9}\.? \d{1,2}(?:st|nd|rd|th)?(?:,? \d{4})?(?:,? \d{1,2}:\d{2}(?:\s?[ap]m)?)?"
        r"|\d{1,2}:\d{2}(?:\s?[ap]m)?\b"
        r"|\b1[0-9]{9}\b)",
        msg or "", re.I)
    return m.group(1).strip() if m else None


_UNIT_SECONDS = (("sec", 1), ("min", 60), ("hour", 3600), ("hr", 3600), ("day", 86400))


def _eta_from(raw):
    """Absolute epoch time from a reset hint: '5 hours', ISO stamp, 'Nov 21',
    '5:00 PM' or a bare epoch. Returns None when nothing can be trusted."""
    if not raw:
        return None
    import datetime as _dt
    import calendar as _cal
    s = str(raw).strip()
    low = s.lower()
    m = re.match(r"(\d+)\s*([a-z]+)", low)
    if m:
        n, unit = int(m.group(1)), m.group(2)
        for prefix, secs in _UNIT_SECONDS:
            if unit.startswith(prefix):
                return time.time() + n * secs
        if unit in ("h", "d", "s", "m"):
            return time.time() + n * {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit]
    utc = bool(re.search(r"(Z|[+-]\d{2}:?\d{2})$", s))
    body = re.sub(r"(Z|z|[+-]\d{2}:?\d{2})$", "", s).strip()
    body = re.sub(r"\.\d+$", "", body).strip()
    if not body:
        return None
    now = _dt.datetime.now()
    date_fmts = ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S",
                 "%Y-%m-%d %H:%M", "%Y-%m-%d", "%b %d, %Y %I:%M %p",
                 "%B %d, %Y %I:%M %p", "%b %d %Y %I:%M %p", "%b %d, %Y",
                 "%B %d, %Y", "%b %d %Y")
    nodatetime_fmts = ("%b %d %I:%M %p", "%B %d %I:%M %p", "%b %d, %I:%M %p",
                       "%b %d", "%B %d")
    time_fmts = ("%I:%M %p", "%H:%M", "%I %p")
    for group, shift in ((date_fmts, None), (nodatetime_fmts, "year"),
                         (time_fmts, "day")):
        for fmt in group:
            try:
                dt = _dt.datetime.strptime(body, fmt)
            except Exception:
                continue
            if shift == "year":
                dt = dt.replace(year=now.year)
                if dt < now - _dt.timedelta(minutes=2):
                    if (dt.month, dt.day) == (now.month, now.day):
                        dt = dt.replace(hour=23, minute=59, second=0)
                    else:
                        try:
                            dt = dt.replace(year=now.year + 1)
                        except ValueError:
                            dt = dt + _dt.timedelta(days=365)
            elif shift is None:
                pass
            else:
                dt = dt.replace(year=now.year, month=now.month, day=now.day)
                if dt < now - _dt.timedelta(minutes=2):
                    dt = dt + _dt.timedelta(days=1)
            if utc:
                return float(_cal.timegm(dt.timetuple()))
            return dt.timestamp()
    m = re.search(r"\b(1[0-9]{9})\b", s)
    if m:
        return float(m.group(1))
    return None
def reset_eta(msg):
    """When the vendor says the limit resets - epoch seconds, or None."""
    return _eta_from(parse_reset(msg))


def reset_eta(msg):
    """When the vendor says the limit resets - epoch seconds, or None."""
    return _eta_from(parse_reset(msg))
