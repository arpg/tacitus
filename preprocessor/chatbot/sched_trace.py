"""The scheduler trace: which scheduling or calendar tool fired for an
exchange, with its key arguments, result and time, as a footer on the
reply and a JSON dump per exchange (docs/SCHEDULING.md).

Moved from ea-chat-bot.py with every body unchanged (docs/dev/bot-split.md).
"""
import json
import logging
import re
from log_paths import owner_log_dir as _owner_log_dir

log = logging.getLogger("ea-chat-bot")


# ---------------------------------------------------------------------------
# Scheduler trace: a Slack footer plus a JSON dump file naming which
# scheduling/calendar tool actually fired for an exchange, with key args,
# result summary and elapsed. It is how the user tells a solver answer from
# an inferred one. See docs/SCHEDULING.md for the trace format.
# ---------------------------------------------------------------------------

# (input_summary substring, friendly label)
_SCHEDULER_TOOL_PATTERNS = [
    ("scheduling_engine.py propose-meeting", "propose-meeting"),
    ("scheduling_engine.py validate-draft",  "validate-draft"),
    ("scheduling_engine.py check-attendees", "check-attendees"),
    ("scheduling_engine.py log-decision",    "log-decision"),
    ("scheduling_engine.py review-patterns", "review-patterns"),
    ("booking_link.py propose",              "booking-propose"),
    ("booking_link.py read",                 "booking-read"),
    ("google_calendar_client.py get-events", "gcal get-events"),
    ("google_calendar_client.py create-event", "gcal create-event"),
    ("google_calendar_client.py update-event", "gcal update-event"),
    ("google_calendar_client.py delete-event", "gcal delete-event"),
    ("graph_actions.py get-event",           "outlook get-event"),
    ("graph_actions.py create-event",        "outlook create-event"),
    ("graph_actions.py update-event",        "outlook update-event"),
    ("graph_actions.py delete-event",        "outlook delete-event"),
]

_SCHEDULER_ARG_RE = re.compile(r"--(duration|days-ahead|num-options)\s+(\d+)")
# Approximate attendee count by counting top-level {} in the attendees JSON
# (its quotes escaped when Codex wraps the command in `bash -c "..."`).
# The 60-char per-value cap on truncated args can under-count; a trace can
# live with that.
_SCHEDULER_ATTENDEE_COUNT_RE = re.compile(r'\{\\?"email')
# A help call is no scheduler call. The flag ends at a space, the end, or
# the closing quote of Codex's `bash -c '...'` wrapper.
_HELP_FLAG_RE = re.compile(r"(?:^|\s)(?:-h|--help)(?=\s|$|['\"])")
# The plain line a scheduler verb ends with when Graph failed past its
# retries (graph_client.UNAVAILABLE_TEXT, THROTTLED_TEXT), and the trace's
# words for it.
_GRAPH_FAILURE_SUMMARIES = (("Outlook did not answer", "Outlook did not answer"),
                            ("Microsoft is limiting mail access", "Outlook throttled"))


def _identify_scheduler_call(tc):
    """Return (label, key_args_dict) if `tc` is a scheduler tool call, else None.

    `tc` is a 5-tuple (name, elapsed_s, input_summary, result_snippet,
    full_input_dict) from _run_claude_streaming, OR a legacy 4-tuple
    where the full input isn't available. The full dict is preferred
    because the input_summary is truncated to 60 chars per value, which
    cuts the subcommand name off a long command line.
    """
    if not tc or len(tc) < 3:
        return None
    name = tc[0]
    if name != "Bash":
        return None
    # Prefer the full input dict if available; fall back to the
    # truncated summary for backward compat.
    if len(tc) >= 5 and isinstance(tc[4], dict):
        args_str = str(tc[4].get("command", "") or "")
    else:
        args_str = str(tc[2] or "") if len(tc) > 2 else ""
    if not args_str or _HELP_FLAG_RE.search(args_str):
        return None
    for substr, label in _SCHEDULER_TOOL_PATTERNS:
        if substr in args_str:
            kv = {}
            for m in _SCHEDULER_ARG_RE.finditer(args_str):
                kv[m.group(1)] = m.group(2)
            n_attendees = len(_SCHEDULER_ATTENDEE_COUNT_RE.findall(args_str))
            if n_attendees:
                kv["attendees"] = str(n_attendees)
            return label, kv
    return None


def _summarize_scheduler_result(label, result_snippet):
    """Pick one diagnostic number from the result: the whole text at
    capture time, or a truncated snippet.

    propose-meeting, booking-propose → option count; validate-draft →
    valid/blocked; others → "ok" (we only know it ran without ERR). A
    verb that Graph failed names that failure.
    """
    s = str(result_snippet or "")
    for line, words in _GRAPH_FAILURE_SUMMARIES:
        if line in s:
            return words
    if label in ("propose-meeting", "booking-propose"):
        try:
            # The solver prints its calendar reads before the JSON.
            options = json.loads(s[s.index("{"):]).get("options")
            if isinstance(options, list):
                return f"{len(options)} options"
        except (ValueError, AttributeError):
            pass
        n = len(re.findall(r'"rank"\s*:\s*\d+', s))
        if n:
            return f"{n} options"
        if '"options"' in s and '"options": []' in s:
            return "0 options"
        return "options unknown"
    if label == "validate-draft":
        if '"valid": true' in s:
            return "valid"
        if '"valid": false' in s:
            return "blocked"
        return "?"
    return "ok"


def _scheduler_trace_summary(command, output):
    """The trace's summary of one command's whole output when it is a
    scheduler call, else None. The Codex arm reads it before its runner
    cuts the output to its end (codex_cli.parse_events `summarize`)."""
    ident = _identify_scheduler_call(("Bash", 0.0, "", "", {"command": str(command or "")}))
    return _summarize_scheduler_result(ident[0], output) if ident else None


def _format_scheduler_trace(tool_calls):
    """Build the :calendar: trace footer string, or return None if no
    scheduler tool fired this exchange. The footer is appended to the
    last reply chunk by the post-reply caller."""
    if not tool_calls:
        return None
    lines = []
    for tc in tool_calls:
        ident = _identify_scheduler_call(tc)
        if not ident:
            continue
        label, kv = ident
        elapsed = tc[1] if len(tc) > 1 else 0.0
        result = tc[3] if len(tc) > 3 else ""
        result_summary = (tc[5] if len(tc) > 5 and tc[5]
                          else _summarize_scheduler_result(label, result))
        kv_str = ", ".join(f"{k}={v}" for k, v in kv.items())
        elapsed_str = f"{elapsed:.1f}s"
        if kv_str:
            lines.append(
                f":calendar: {label} ({kv_str}) → {result_summary} /{elapsed_str}"
            )
        else:
            lines.append(f":calendar: {label} → {result_summary} /{elapsed_str}")
    if not lines:
        return None
    return "─────\n" + "\n".join(lines)


def _write_scheduler_dump(msg_ts, user_msg, thread_ts, needed_modules,
                          prompt_mode, cr, claude_text, scheduler_trace,
                          draft_id=None, always=False):
    """Write a per-exchange forensic dump to
    ~/.ea-private/logs/scheduler/<date>/<msg_ts>.json when a scheduling_engine.py
    call fired during the exchange, and for every scheduling round
    (`always`: a turn in the scheduling channel or from the proactive
    scheduler), which may confirm a time without calling the solver.

    Lets you open one file to reproduce a brutal exchange — full
    args + stdout + stderr + elapsed for every tool call, plus the
    Claude text output and the trace that was posted to Slack.

    The daily log rotation packs a day's folder 30 days old into
    scheduler/<YYYYMM>.tar.gz (docs/SETUP.md, "Logs").
    """
    tool_calls = getattr(cr, "tool_calls", None) or []
    if not always and not any(_identify_scheduler_call(tc) for tc in tool_calls):
        return None
    from datetime import datetime, timezone
    local_now = datetime.now(timezone.utc).astimezone()
    date_str = local_now.strftime("%Y-%m-%d")
    dump_dir = _owner_log_dir() / "scheduler" / date_str
    try:
        dump_dir.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        log.warning(f"Could not create scheduler dump dir {dump_dir}: {e}")
        return None
    safe_ts = str(msg_ts).replace(".", "-").replace("/", "-")
    dump_path = dump_dir / f"{safe_ts}.json"
    dump = {
        "msg_ts": msg_ts,
        "received_at": local_now.isoformat(),
        "user_message": user_msg or "",
        "thread_ts": thread_ts,
        "needed_modules": sorted(list(needed_modules or [])),
        "prompt_mode": prompt_mode,
        "tool_calls": [
            {
                "name": tc[0] if len(tc) > 0 else "",
                "elapsed_s": round(tc[1], 2) if len(tc) > 1 else 0.0,
                "args_summary": tc[2] if len(tc) > 2 else "",
                "args_full": (tc[4] if len(tc) >= 5 else None),
                "result_snippet": tc[3] if len(tc) > 3 else "",
                "result_summary": tc[5] if len(tc) > 5 else None,
                "scheduler_label": (
                    (_identify_scheduler_call(tc) or (None,))[0]
                ),
            }
            for tc in tool_calls
        ],
        "claude_text_output": claude_text or "",
        "scheduler_trace_posted_to_slack": scheduler_trace,
        "draft_id": draft_id,
        "cost_usd": getattr(cr, "cost_usd", None),
        "num_turns": getattr(cr, "num_turns", None),
        "duration_ms": getattr(cr, "duration_ms", None),
    }
    try:
        with open(dump_path, "w", encoding="utf-8") as f:
            json.dump(dump, f, indent=2, default=str)
        log.info(f"Wrote scheduler dump: {dump_path}")
    except OSError as e:
        log.warning(f"Could not write scheduler dump {dump_path}: {e}")
        return None
    return str(dump_path)
