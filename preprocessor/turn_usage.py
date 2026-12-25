#!/usr/bin/env python3
"""The usage line under a chat reply: the plan limits of the provider that
ran the turn, never another provider's.

The bot names the provider whose plan a turn spent: the harness that ran
it (model_routing.harness_of the tier the footer's label names), whose
login holds the plan. `turn_footer` builds the line in
claude_usage.format_usage_footer's shape, by harness:

  claude   the resident's Claude plan: claude_usage.footer_usage, the
           saved reading the Claude runs report (no API call per reply).
  codex    the resident's Codex plan: the windows codex_harness.limits()
           saves, read from that file with no call (`codex_footer_usage`):
           the primary window (5 hours) as "session", the secondary as
           "weekly", each with its reset time. A reading older than
           codex_harness.LIMITS_TTL_S, or none, starts one refresh in the
           background (codex_harness.limits, one `codex app-server` read
           that saves its answer), at most once per that gap per process,
           so a later reply has it. This reply never waits for it.
  other    the local model, a harness with no reader here, or '' when
           the bot cannot tell: the elapsed time alone.

For every provider a reading older than claude_usage.SHOW_AGE_AFTER_S
shows its age ("checked 2h ago"), and a window that reset since the
reading shows no percent (it is unknown now). A failed read gives the
elapsed time alone.

The `usage` command adds, under Claude's report, the report of each other
harness some task runs on (`more_reports`: Codex's is `codex_report`).
"""
from __future__ import annotations

import math
import re
import threading
import time
from datetime import datetime, timezone

try:
    import brand as _brand
    import claude_usage
except ModuleNotFoundError:  # imported as preprocessor.turn_usage
    from preprocessor import brand as _brand
    from preprocessor import claude_usage

# Codex's windows by the slot codex_harness.read_limits names, and the keys
# of claude_usage's shape they fill.
CODEX_WINDOWS = {"primary": ("session_percent_used", "session_reset"),
                 "secondary": ("daily_percent_used", "daily_reset")}
# The report names each slot as claude_usage._window_label does.
CODEX_WINDOW_NAMES = {"primary": "five_hour", "secondary": "seven_day"}
# The reading comes from `codex app-server` run as the resident, so a
# reply carries none of its text: the windows as numbers, the plan's name
# only when it is a plain token.
_PLAIN_TOKEN = re.compile(r"[A-Za-z0-9_.-]{1,40}")

_REFRESH_MEMO: dict = {}
_MEMO_LOCK = threading.Lock()


def _codex_ghost():
    try:
        import codex_harness
    except ModuleNotFoundError:
        from preprocessor import codex_harness
    return codex_harness


def _when(value) -> datetime | None:
    """A time as an aware datetime: Unix seconds (codex app-server's
    resetsAt; milliseconds read as such), else an ISO string. None when
    it cannot be read."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(value / 1000 if value > 1e11 else value, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str) and value.strip():
        try:
            d = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    return None


def _plain_token(value) -> str:
    return value if isinstance(value, str) and _PLAIN_TOKEN.fullmatch(value) else ""


def usage_from_codex(reading, now: datetime | None = None) -> dict:
    """claude_usage's footer shape from a Codex reading (codex_harness.limits:
    {"plan", "primary": {"used_percent", "window_minutes", "resets_at"},
    "secondary": {...}, "read_at"}), plus:
      provider   "codex"
      plan       the Codex plan's name
      as_of      when the reading was taken (ISO)
      age_s      its age in seconds
      ended      the slots whose window reset since the reading (their
                 percent is unknown now, so it is None)
    {"error"} when there is no reading or it holds no window."""
    now = now or datetime.now(timezone.utc)
    if not isinstance(reading, dict):
        return {"error": "no Codex reading yet"}
    taken = _when(reading.get("read_at"))
    if taken is None:
        return {"error": "no Codex reading yet"}
    out = {"session_percent_used": None, "session_reset": "",
           "daily_percent_used": None, "daily_reset": "", "error": None,
           "provider": "codex", "plan": _plain_token(reading.get("plan")),
           "as_of": taken.isoformat(), "age_s": max(0, int((now - taken).total_seconds())),
           "ended": []}
    seen = False
    for slot, (pct_key, reset_key) in CODEX_WINDOWS.items():
        w = reading.get(slot)
        pct = w.get("used_percent") if isinstance(w, dict) else None
        if isinstance(pct, bool) or not isinstance(pct, (int, float)) or not math.isfinite(pct) \
                or not 0 <= pct <= 1000:
            continue
        seen = True
        reset = _when(w.get("resets_at"))
        out[reset_key] = reset.isoformat() if reset else ""
        if reset is not None and reset <= now:
            out["ended"].append(slot)
        else:
            out[pct_key] = float(pct)
    if not seen:
        return {"error": "the Codex reading holds no window"}
    return out


def _spawn(fn) -> None:
    threading.Thread(target=fn, daemon=True, name="codex-limits").start()


def _refresh_soon(refresh, spawn, memo: dict, gap_s: float) -> bool:
    """Start `refresh` through `spawn` unless one started in the last
    `gap_s` seconds; True when it started."""
    with _MEMO_LOCK:
        t = time.monotonic()
        last = memo.get("at")
        if last is not None and t - last < gap_s:
            return False
        memo["at"] = t

    def run():
        try:
            refresh()
        except Exception:  # noqa: BLE001
            pass
    (spawn or _spawn)(run)
    return True


def codex_footer_usage(*, load=None, refresh=None, spawn=None, now: datetime | None = None,
                       memo: dict | None = None, gap_s: float | None = None) -> dict:
    """The Codex usage a reply footer shows: the saved reading as it is
    (`load`, default codex_harness.cached_limits), never waiting for a new
    one. A reading older than `gap_s` (codex_harness.LIMITS_TTL_S), or none,
    starts `refresh` (codex_harness.limits) through `spawn` (a daemon
    thread), at most once per gap. Never raises."""
    try:
        memo = _REFRESH_MEMO if memo is None else memo
        when = now or datetime.now(timezone.utc)
        if load is None or refresh is None or gap_s is None:
            cg = _codex_ghost()
            load = load or cg.cached_limits
            refresh = refresh or cg.limits
            gap_s = cg.LIMITS_TTL_S if gap_s is None else gap_s
        try:
            usage = usage_from_codex(load(), when)
        except Exception as e:  # noqa: BLE001
            usage = {"error": str(e) or "the Codex reading could not be read"}
        age = usage.get("age_s")
        if not isinstance(age, (int, float)) or age >= gap_s:
            _refresh_soon(refresh, spawn, memo, gap_s)
        return usage
    except Exception as e:  # noqa: BLE001
        return {"error": str(e) or "Codex usage failed"}


def turn_footer(provider: str, elapsed_sec: float, *, label: str | None = None,
                now: datetime | None = None, claude_reader=None, codex_reader=None) -> str:
    """The footer line for a turn `provider` ran (the harness, 'claude' or
    'codex'): that provider's plan, never another's. Any other provider,
    '' included, and a failed read give the elapsed time alone. Never
    raises. `label` opens the line; the default is the assistant's name."""
    if label is None:
        label = _brand.assistant()
    # Each harness's own reading, by harness (model_routing.HARNESS_FILES'
    # keys): a hosted model on a harness reads that harness's login.
    readers = {"claude": claude_reader or claude_usage.footer_usage,
               "codex": codex_reader or codex_footer_usage}
    reader = readers.get(str(provider or "").strip().lower())
    try:
        usage = reader() if reader is not None else {"error": "no plan for this model"}
        if not isinstance(usage, dict):
            usage = {"error": "unexpected usage payload"}
    except Exception as e:  # noqa: BLE001
        usage = {"error": str(e) or "usage failed"}
    try:
        return claude_usage.format_usage_footer(usage, elapsed_sec, label=label, now=now)
    except Exception:  # noqa: BLE001
        return f"\n\n---\n_{label}: {float(elapsed_sec or 0):.0f}s_"


# ── the `usage` command ──────────────────────────────────────────────

def harnesses_in_use(*, routing: dict | None = None, tiers: dict | None = None) -> set[str]:
    """The harnesses some task runs on (model_routing.hosted_model, with
    the owner's routing block and tiers block unless given, and its
    harness). Empty when the routing cannot be read."""
    try:
        try:
            import model_routing
        except ModuleNotFoundError:
            from preprocessor import model_routing
        return {model_routing.harness_of(model_routing.hosted_model(t, routing=routing, tiers=tiers))
                for t in model_routing.TASKS} - {""}
    except Exception:  # noqa: BLE001
        return set()


def format_codex_report(usage: dict, now: datetime | None = None) -> str:
    """The Codex part of the `usage` report: the plan, each window with its
    reset time, and how old the reading is."""
    if usage.get("error"):
        return ":warning: I could not read the Codex usage just now."
    lines = [":bar_chart: *Codex Usage*", ""]
    if usage.get("plan"):
        lines.append(f"*Plan:* {usage['plan']}")
    ended = usage.get("ended") or []
    for slot, (pct_key, reset_key) in CODEX_WINDOWS.items():
        name = CODEX_WINDOW_NAMES[slot]
        pct = usage.get(pct_key)
        reset = usage.get(reset_key) or ""
        if pct is not None:
            lines.append(claude_usage._report_window(name, pct, reset, now))
        elif slot in ended:
            lines.append(f"*{claude_usage._window_label(name)}:* it reset at "
                         f"{claude_usage._absolute_time(reset, now)}. No newer reading yet.")
    lines += ["", f"_Checked {claude_usage.format_age(usage.get('age_s'))}_"]
    return "\n".join(lines)


def codex_report(*, fetch=None, now: datetime | None = None) -> str:
    """The Codex part of the `usage` report from `fetch` (codex_harness.limits:
    the saved windows while under its TTL, else one `codex app-server`
    read). Never raises."""
    when = now or datetime.now(timezone.utc)
    try:
        usage = usage_from_codex((fetch or _codex_ghost().limits)(), when)
    except Exception as e:  # noqa: BLE001
        usage = {"error": str(e) or "Codex usage failed"}
    return format_codex_report(usage, now=when)


# The `usage` command's part for each harness beside Claude's own report
# (claude_usage.report_usage), by harness.
REPORTS = {"codex": codex_report}


def claude_in_use() -> bool:
    """Claude is set up on this computer, so the `usage` command opens with
    its report. True when that cannot be read: its report then says why."""
    try:
        try:
            import model_routing
        except ModuleNotFoundError:
            from preprocessor import model_routing
        return model_routing.is_set_up(model_routing.BASE)
    except Exception:  # noqa: BLE001
        return True


def more_reports(*, routing: dict | None = None, tiers: dict | None = None,
                 reports: dict | None = None) -> list[str]:
    """The `usage` command's parts after Claude's report: one for each
    harness some task runs on that has one (REPORTS). Never raises."""
    reports = REPORTS if reports is None else reports
    out = []
    for harness in sorted(harnesses_in_use(routing=routing, tiers=tiers)):
        if harness in reports:
            try:
                out.append(reports[harness]())
            except Exception:  # noqa: BLE001
                pass
    return out
