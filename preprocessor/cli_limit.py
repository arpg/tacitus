"""A Claude CLI answer that is a usage or rate limit, by its reason.

`claude -p --output-format json` answers a run that the plan's limit stops
with an error envelope in place of the reply. The reason is in fields
where the CLI gives them, and in the CLI's own limit line otherwise:

  * a `rate_limit_event` (a stream or verbose run) with `status`
    "rejected": its `rateLimitType` names the window (five_hour,
    seven_day, ...) and `resetsAt` says when it resets (epoch seconds or
    milliseconds); rate_limits.parse_event reads the same event;
  * an error field: `api_error_status` 429, or `api_error_type` /
    `error` / `error.type` of `rate_limit_error` or `rate_limit`;
  * the CLI's limit line as the answer's first words: "You've hit your
    session limit · resets 11am" (the five-hour window), "You've hit your
    weekly limit · resets 2am (America/Denver)", "You've hit your usage
    limit", and the older "Claude AI usage limit reached|<epoch>".

The line is read only at the start of the answer (or of stderr), so a
reply that mentions a limit in its text is never one. classify() gives
{"kind": "usage" | "rate", "window", "resets_at", "resets", "how"} or
None; words() gives the one quiet line a run reports. The self-tests use
it (tests/evals/provider.py, tests/release/run_release.py) to stop at the
first case that meets a limit instead of running every case into it.
"""
from __future__ import annotations

import json
import math
import re
from datetime import datetime, timezone

USAGE, RATE = "usage", "rate"
# The plain name of each window the CLI names.
WINDOW_WORDS = {"five_hour": "five-hour", "seven_day": "weekly", "seven_day_opus": "weekly Opus",
                "seven_day_sonnet": "weekly Sonnet"}
# The window a limit line's word names.
_LINE_WINDOWS = {"session": "five_hour", "5-hour": "five_hour", "five-hour": "five_hour",
                 "weekly": "seven_day", "opus": "seven_day_opus", "sonnet": "seven_day_sonnet"}
_NAME = re.compile(r"^[a-z0-9_]{1,40}$")
# The CLI's limit line, at the start of the answer.
_LINE = re.compile(r"^\W{0,4}(?:you['’]ve|you have) (?:hit|reached) your "
                   r"(?:(?P<word>[a-z0-9-]{1,20})(?: [a-z0-9-]{1,20})? )?limit\b", re.I)
_OLD_LINE = re.compile(r"^\W{0,4}claude(?: ai)? usage limit reached(?:\|(?P<epoch>\d{9,13}))?", re.I)
_RESETS = re.compile(r"\bresets? (?:at |on )?(?P<when>[^\n|]{1,60})", re.I)
_RATE_TYPES = frozenset({"rate_limit_error", "rate_limit"})
_PRINTABLE = re.compile(r"[^\x20-\x7e]")


def _epoch(v) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        try:
            v = float(str(v).strip())
        except (TypeError, ValueError):
            return None
    v = float(v)
    if not math.isfinite(v) or v <= 0:
        return None
    return v / 1000.0 if v > 1e12 else v


def _plain(text, limit: int = 60) -> str:
    return " ".join(_PRINTABLE.sub(" ", str(text or "").replace("·", " ")).split())[:limit]


def _items(parsed) -> list[dict]:
    """The JSON objects an answer holds: the envelope, a verbose run's
    list, or a stream's lines (parsed by the caller or from stdout)."""
    if isinstance(parsed, dict):
        return [parsed]
    if isinstance(parsed, list):
        return [x for x in parsed if isinstance(x, dict)]
    return []


def _stream_items(stdout: str) -> list[dict]:
    out = []
    for line in (stdout or "").splitlines()[:400]:
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if isinstance(d, dict):
                out.append(d)
    return out


def _from_event(item: dict) -> dict | None:
    if item.get("type") != "rate_limit_event":
        return None
    info = item.get("rate_limit_info", item.get("rateLimitInfo"))
    if not isinstance(info, dict) or str(info.get("status") or "") != "rejected":
        return None
    window = str(info.get("rateLimitType") or "")
    return {"kind": USAGE, "window": window if _NAME.match(window) else "",
            "resets_at": _epoch(info.get("resetsAt", info.get("resets_at"))), "resets": "", "how": "event"}


def _error_type(item: dict) -> str:
    err = item.get("error")
    if isinstance(err, dict):
        err = err.get("type")
    for v in (item.get("api_error_type"), err):
        if isinstance(v, str) and v in _RATE_TYPES:
            return v
    return ""


def _from_fields(item: dict) -> dict | None:
    status = item.get("api_error_status")
    if status == 429 or str(status) == "429" or _error_type(item):
        return {"kind": RATE, "window": "", "resets_at": None, "resets": "", "how": "fields"}
    return None


def _from_line(text: str) -> dict | None:
    head = (text or "").lstrip()[:300]
    m = _OLD_LINE.match(head)
    if m:
        return {"kind": USAGE, "window": "", "resets_at": _epoch(m.group("epoch")) if m.group("epoch") else None,
                "resets": "", "how": "line"}
    m = _LINE.match(head)
    if not m:
        return None
    word = (m.group("word") or "").lower()
    r = _RESETS.search(head.splitlines()[0] if head else "")
    return {"kind": USAGE, "window": _LINE_WINDOWS.get(word, ""), "resets_at": None,
            "resets": _plain(r.group("when")) if r else "", "how": "line"}


def _result_text(item: dict) -> str:
    v = item.get("result")
    return v if isinstance(v, str) else ""


def classify(stdout: str = "", stderr: str = "", parsed=None) -> dict | None:
    """The limit a CLI answer met, or None. `parsed` is the answer's JSON
    when the caller has read it (an envelope or a verbose run's list);
    otherwise stdout is read as JSON, then as a stream of JSON lines.
    Fields first, the CLI's limit line second; a limit line adds its
    window and reset words to what the fields say. Never raises."""
    try:
        items = _items(parsed)
        if not items and stdout:
            try:
                items = _items(json.loads(stdout))
            except ValueError:
                items = _stream_items(stdout)
        found = None
        for item in items:
            found = _from_event(item) or found
        if found is None:
            for item in items:
                found = found or _from_fields(item)
        texts = [_result_text(i) for i in items if i.get("type") in (None, "result") or "result" in i]
        if not items:
            texts.append(stdout or "")
        texts.append(stderr or "")
        line = next((x for x in map(_from_line, texts) if x), None)
        if found is None:
            return line
        if line:
            found["window"] = found["window"] or line["window"]
            found["resets"] = found["resets"] or line["resets"]
            found["resets_at"] = found["resets_at"] or line["resets_at"]
            if found["kind"] == RATE:
                found["kind"] = USAGE
        return found
    except Exception:
        return None


def resets_text(limit: dict | None, tz=None) -> str:
    """When the limit resets, in the CLI's own words or from its time; ''."""
    if not limit:
        return ""
    if limit.get("resets"):
        return _plain(limit["resets"])
    at = _epoch(limit.get("resets_at"))
    if at is None:
        return ""
    when = datetime.fromtimestamp(at, tz or timezone.utc)
    return when.strftime("%Y-%m-%d %H:%M %Z").strip()


def words(limit: dict | None) -> str:
    """The run's one line: "the weekly usage limit was reached, resets
    2am (America/Denver)"; '' for no limit."""
    if not limit:
        return ""
    if limit.get("kind") == RATE and not limit.get("window"):
        head = "the service's rate limit was reached"
    else:
        name = WINDOW_WORDS.get(str(limit.get("window") or ""), "")
        head = f"the {name} usage limit was reached" if name else "the usage limit was reached"
    when = resets_text(limit)
    return f"{head}, resets {when}" if when else head


def stored(limit: dict | None) -> dict | None:
    """The limit as a run record keeps it: checked fields only."""
    if not limit:
        return None
    return {"kind": limit.get("kind") if limit.get("kind") in (USAGE, RATE) else USAGE,
            "window": str(limit.get("window") or "") if _NAME.match(str(limit.get("window") or "")) else "",
            "resets_at": _epoch(limit.get("resets_at")), "resets": _plain(limit.get("resets")),
            "how": str(limit.get("how") or "")[:8]}
