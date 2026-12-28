"""A recorder for the bot's message turn: it drives the real
handle_message_async (ea-chat-bot.py) with every name the turn reads from
outside its own body put in place by a fake, and writes down, in order,
everything the turn does through them (docs/dev/bot-split.md, Part 5).

What a fake stands for: the chat front end (posts, edits, reactions, the
stop button), the model arms (the Claude run, the Codex and Antigravity
harnesses, the on-prem agent and pipeline), the mediator-side helpers
(drafts, staged cards, the ledger's claims), the session registry, the
config, the clocks and the heartbeat's thread. Each fake records its call
with its arguments and returns what the case scripts, or a default that
lets a plain turn run to its reply. The constants the turn reads (the
prompt strings, the paths, the limits) are made-up markers, so a recording
changes only when the turn's own code changes, never with a guide, a prompt
file or a helper's body.

A fake is found by the name the original handle_message_async reads, in
the bot and in every part module that holds the same object under that
name, so the recording holds whether the turn's code is one function in
the bot or phases in a part. The modules the turn imports in its body
(`from preprocessor import session_registry as _sessions`) are fake
modules for the length of the turn.

    python3 tests/turn_harness.py --check          every case against its golden file
    python3 tests/turn_harness.py --update         write the golden files again
    python3 tests/turn_harness.py --show <case>    one case's recording
    python3 tests/turn_harness.py --coverage       the turn's branches the cases take
    python3 tests/turn_harness.py --coverage --expressions   every branch side (Python 3.14)

The golden files are tests/turn_goldens/<case>.txt; the cases are
tests/turn_cases.py. Every value in them is made up.
"""
from __future__ import annotations

import ast
import copy
import dataclasses
import hashlib
import importlib.util
import logging
import os
import sys
import tempfile
import types
from pathlib import Path, PurePosixPath
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parents[1]
GOLDENS = Path(__file__).resolve().parent / "turn_goldens"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))


# ── Scripted values ────────────────────────────────────────────────────


class Seq:
    """Return these values one call at a time; the last one repeats."""

    def __init__(self, *values):
        self.values = list(values)
        self.i = 0

    def next(self):
        v = self.values[min(self.i, len(self.values) - 1)]
        self.i += 1
        return v


class Plain:
    """A stand-in's attribute as it is, with no recording of its calls."""

    def __init__(self, value):
        self.value = value


class Raise:
    """Raise this exception when called."""

    def __init__(self, exc: BaseException):
        self.exc = exc


class Call:
    """Compute the value from the call's arguments; with `harness=True` the
    harness comes first, for a fake that changes the bot's state."""

    def __init__(self, fn, harness: bool = False):
        self.fn = fn
        self.harness = harness


class Result:
    """A model run's result (the bot's ClaudeResult), made when returned."""

    def __init__(self, **fields):
        self.fields = fields


CANCELLED = "the turn's own stop"   # Raise(CANCELLED): the bot's _TurnCancelled


class Modules(set):
    """The modules a message needs, printed in sorted order: the turn logs
    the set, and a plain set's order changes with the hash seed."""

    def __repr__(self):
        return "{" + ", ".join(repr(x) for x in sorted(self)) + "}" if self else "set()"


class RoutingRefused(ValueError):
    """model_routing.RoutingRefused, for the fake `_routing`."""

    tech = "the record of the models set up here is not usable"


class FakePath(PurePosixPath):
    """A path whose files live in the case (`files`): exists and read_text
    answer from there, and nothing touches a disk."""

    FILES: dict = {}

    def exists(self):
        return str(self) in FakePath.FILES

    def read_text(self, *a, **k):
        if str(self) not in FakePath.FILES:
            raise FileNotFoundError(str(self))
        return FakePath.FILES[str(self)]


# ── The tape: one ordered record of the turn ───────────────────────────


class Tape:
    def __init__(self):
        self.lines: list[list[str]] = []
        self.blobs: dict[str, str] = {}
        self.labels: dict[int, str] = {}
        self.counts: dict[str, int] = {}
        self.kept: list = []       # a labelled object lives as long as the tape: no id is reused
        self.refs: dict[int, str] = {}   # a result's list and dict fields, by id: "<result 1>.tool_calls"

    def label(self, obj, kind: str) -> str:
        if id(obj) not in self.labels:
            self.kept.append(obj)
            self.counts[kind] = self.counts.get(kind, 0) + 1
            self.labels[id(obj)] = f"<{kind} {self.counts[kind]}>"
        return self.labels[id(obj)]

    def text(self, s: str) -> str:
        if len(s) <= 72 and "\n" not in s:
            return repr(s)
        key = hashlib.sha1(s.encode("utf-8", "surrogatepass")).hexdigest()[:10]
        self.blobs.setdefault(key, s)
        return f"<text {key}>"

    def render(self, v) -> str:
        if isinstance(v, str):
            return self.text(v)
        if id(v) in self.refs:
            return self.refs[id(v)]
        if isinstance(v, FakePath):
            return f"Path({str(v)!r})"
        if v is None or isinstance(v, (bool, int, float)):
            return repr(v)
        if isinstance(v, tuple):
            inner = ", ".join(self.render(x) for x in v)
            return f"({inner},)" if len(v) == 1 else f"({inner})"
        if isinstance(v, list):
            return "[" + ", ".join(self.render(x) for x in v) + "]"
        if isinstance(v, (set, frozenset)):
            return "{" + ", ".join(sorted(self.render(x) for x in v)) + "}" if v else "set()"
        if isinstance(v, dict):
            return "{" + ", ".join(f"{self.render(k)}: {self.render(x)}" for k, x in v.items()) + "}"
        if isinstance(v, BaseException):
            if isinstance(v, (NameError, AttributeError, TypeError)):
                return f"<{type(v).__name__}>"      # Python words these differently by version
            return f"<{type(v).__name__}: {v}>"
        if dataclasses.is_dataclass(v) and not isinstance(v, type):
            if id(v) in self.labels:
                return self.labels[id(v)]
            label = self.label(v, "result")
            parts = []
            for f in dataclasses.fields(v):
                val = getattr(v, f.name)
                default = (f.default if f.default is not dataclasses.MISSING
                           else f.default_factory() if f.default_factory is not dataclasses.MISSING
                           else object())
                if val != default:
                    parts.append(f"{f.name}={self.render(val)}")
                if isinstance(val, (list, dict)):
                    self.kept.append(val)
                    self.refs[id(val)] = f"{label}.{f.name}"
            return f"{label} {type(v).__name__}(" + ", ".join(parts) + ")"
        if isinstance(v, types.SimpleNamespace):
            return "ns(" + ", ".join(f"{k}={self.render(x)}" for k, x in vars(v).items()) + ")"
        if isinstance(v, Fake) or hasattr(type(v), "_label") or "_label" in getattr(v, "__dict__", {}):
            return v._label
        if isinstance(v, types.ModuleType):
            return f"<module {v.__name__.rsplit('.', 1)[-1]}>"
        if callable(v):
            return "<fn>"
        return self.label(v, type(v).__name__)

    def call(self, name: str, args, kwargs) -> list[str]:
        parts = [self.render(a) for a in args] + [f"{k}={self.render(x)}" for k, x in kwargs.items()]
        entry = [f"{name}({', '.join(parts)})"]
        self.lines.append(entry)
        return entry

    def note(self, line: str) -> None:
        self.lines.append([line])

    def dump(self) -> str:
        return "\n".join(" ".join(e) for e in self.lines) + "\n"


class Fake:
    """A stand-in object: each attribute named in `attrs` is a recorder."""

    def __init__(self, harness: "Harness", label: str, attrs: dict, **values):
        self._label = label
        for attr, default in attrs.items():
            setattr(self, attr, default.value if isinstance(default, Plain)
                    else harness.recorder(f"{label}.{attr}", default))
        for k, v in values.items():
            setattr(self, k, v)


# ── The defaults: a plain turn runs to its reply ───────────────────────

PROFILE = "/ea/config/user-profile.json"
# A run's tool log: (name, seconds, summary, result, input).
TOOL_CALLS = [("Bash", 1.5, "ledger.py list", None, {"command": "ledger.py list"})]


def _split_tag(text):
    for tier in ("fable", "local", "codex", "gemini"):
        if text.startswith(f"@{tier} "):
            return tier, text[len(tier) + 2:]
    return "", text


def _resolve(**k):
    tag = k.get("tag") or ""
    if tag:
        return {"tier": tag, "source": "tag", "explicit": True, "note": ""}
    return {"tier": "opus", "source": "default", "explicit": False, "note": ""}


def _named(entry):
    """A fake of a builder that fills the `named` list it is handed."""
    def fn(*a, **k):
        if isinstance(k.get("named"), list):
            k["named"].append(entry)
        return entry[1]
    return fn


def _examine(**k):
    """The reply check's second pass: the fake reads what a real one reads
    (the held cards, the run's drafts, the code reading, the runner)."""
    k["hold_staged"]()
    k["drafts"]()
    k["code_read"]("check")
    return {"held": [], "bounced": False, "second_s": 0.0, "record": None}


def defaults(h: "Harness") -> dict:
    """name -> default return (a value, or Call for one made from the call)."""
    ok = Result(output="Done: the reply.", cost_usd=0.25, num_turns=3, tool_calls=TOOL_CALLS)
    return {
        # the gate
        "_purge_stale_bodies": None,
        "_register_dispatch": None,
        "_thread_busy": False,
        "_cancel_thread_runs": [],
        "_swap_reaction": None,
        "report_usage": {"session": 12},
        "format_usage_report": "Usage: 12% of the session.",
        "_handle_bot_command": False,
        "_owner_paused": False,
        "_quick_answer": None,
        "_quick_record": None,
        # the session and the lane
        "_quick_corrected": None,
        "fetch_thread_history": "[User] the earlier ask\n[EA] the earlier answer",
        "_detect_skill": Call(_named(("skill:drafting.md", "SKILL TEXT"))),
        "_handle_context_export": None,
        "_try_resident_dispatch": False,
        "_room_rotate_lock": Call(lambda channel: h.fake_ctx("room lock")),
        "_maybe_rotate_room_session": None,
        "_bind_room_session": None,
        "_session_lock": Call(lambda sid: h.fake_lock()),
        "_channel_scope": None,
        # the prompt
        "_detect_needed_modules": Call(lambda *a: Modules(h.case.get("modules", ()))),
        "_detect_skills_logic": [],
        "_resident_text": Call(lambda p: "PROFILE JSON" if str(p) == PROFILE else None),
        "_body_file_path": Call(lambda ts: f"/ea/state/body-{ts}.txt"),
        "_tools_block": "TOOLS BLOCK",
        "_reply_scan_for": ("REPLIES THAT WAIT", [{"id": "row-1"}, {"id": "row-2"}], 1),
        "_turn_lane": "main",
        "_build_scheduling_context": Call(_named(("schedule", "SCHEDULING CONTEXT"))),
        "_read_file_safe": Call(lambda p: f"FILE {p.name}"),
        "_load_briefing_extract": ("BRIEFING EXTRACT", ["item-1"]),
        "_instructions_block": Call(lambda t: f"INSTRUCTIONS[{t}]"),
        "_build_claude_md": Call(lambda mods, args=None, named=None: (
            named.append(("operating_file", "CORE")) if isinstance(named, list) else None)
            or ("CORE+BARE" if args else "CORE")),
        "_conversation_index_for": "CONVERSATION INDEX",
        "_side_drafts_note": "SIDE DRAFTS",
        "_lane_cwd": Call(lambda lane: f"/lanes/{lane}"),
        "_prompt_size_record": Call(lambda prompt, parts, **k: {"kind": k.get("kind"), "bytes": len(prompt)}),
        # the run
        "_new_run_id": "run-0001",
        "_begin_run_tally": None,
        "_remote_scheduling_live": None,
        "_pipeline_scheduling_live": (None, {"fallback": "withheld", "steps": 4, "seconds": 3.5,
                                             "backstop": {"verdict": "withhold"}, "withdrawn": 1}),
        "_redo_name": Call(lambda: {"claude": "Claude", "codex": "Codex"}[h.run_arm("claude")]),
        "_hosted_fallback_notice": Call(lambda err, name: f":warning: {name} failed ({err})."),
        "_needs_mcp": False,
        "_build_allowed_tools": Call(lambda mcp: "Bash,Read,mcp" if mcp else "Bash,Read"),
        "_model_flags": Call(lambda m, e: ["--model", m] + (["--effort", e] if e else [])),
        "_run_claude_streaming": ok,
        "_raw_tool_markup": False,
        "_used_scheduling_tools": False,
        "_backstop_remote_turn": ({"verdict": "ok"}, []),
        "_withdraw_remote_turn": ["draft-w1"],
        "_restore_remote_revisions": [],
        "_settle_withheld_revisions": (1, 0),
        "_settled_lines": "\nPUT BACK 1",
        "_post_claimed_actions": None,
        # after the run
        "_quick_failed": None,
        "_checked_runner": Call(lambda rid, run: run),
        "_room_env": Call(lambda rid: {"EA_ROOM_PROJECT": "p"}),
        "_reply_check_code": "code reading",
        "_claim_event_actions": [],
        "_reply_check_log": None,
        "_reply_scan_owner": {"owner@example.org"},
        "_scrub_turn_reply": Call(lambda ch, text: text),
        "_record_invocation": "\n_footer_",
        "_note_answer": None,
        "_staged_exists": False,
        "_ghost_note_turn": None,
        "_run_draft_bodies": {},
        "_format_scheduler_trace": "",
        "_smart_chunk": Call(lambda text, limit: [text[i:i + limit] for i in range(0, len(text), limit)] or [""]),
        "_retry_button": None,
        "_offer_model_signin": False,
        "_write_scheduler_dump": None,
        "_surface_run_drafts": [],
        "_called_gmail_draft_tool": False,
        "_post_unjournalled_gmail_drafts": None,
        "_open_rooms_for_new_projects": None,
        "_attach_reply_files": None,
        "_warn_if_button_promised": None,
        "_remote_llm_shadow_scheduling": None,
        "_codex_ghost_turn": None,
        # the end of the turn
        "_failed_line": None,
        "_unregister_dispatch": None,
        "_check_turn_claims": None,
        "_reply_turn_ended": None,
        "_handoff_turn_ended": None,
        "_note_turn_ended": None,
        "_usage_refresh_run": None,
    }


# Module-like globals of the bot: name -> {attribute: default}.
def namespaces(h: "Harness") -> dict:
    return {
        "_tiers": {
            "split_tag": Call(_split_tag),
            "resolve": Call(_resolve),
            "tier_of_model": Call(lambda m, arm=None: "local" if arm == "remote" else "opus"),
            "arm_of": Call(lambda t: "codex" if t == "codex" else "antigravity" if t == "gemini" else "claude"),
            "model_for": Call(lambda t, default_model=None: (f"model-{t}", "high" if t == "fable" else "")),
            "chat_floor_note": "The chat floor keeps this lane on a hosted model.",
            "label": Call(lambda t, backstop=None, note="": f"{t}" + (f" ({note})" if note else "")),
            "note_turn": None,
        },
        "_routing": {
            "is_hosted": Call(lambda t: t != "local"),
            "is_base": Call(lambda n: n in ("claude", "opus", "fable")),
            "harness_of": Call(lambda n: {"codex": "codex", "gemini": "antigravity",
                                          "antigravity": "antigravity"}.get(n, "claude" if n in ("claude", "opus", "fable") else "")),
            "for_model": Call(lambda n: types.SimpleNamespace(name=n.title())),
            "base": Plain(lambda: types.SimpleNamespace(name="Claude", key="claude", arm="claude")),
            "RoutingRefused": Plain(RoutingRefused),
            "run_arm": Plain(h.run_arm),
            "fallback": Plain(lambda n: "claude" if "claude" in h.up() and n != "claude" else ""),
        },
        "_brand": {"assistant": "Tacitus"},
        "_quick": {"take_note": "", "remember_note": None},
        "_turn_cancel": {
            "is_cancel": Call(lambda t: t.strip().lower() in ("stop", "cancel")),
            "own_words": Call(lambda t: t),
            "take_stop_note": "",
        },
        "_turn_progress": {"Progress": Call(lambda: h.fake_progress())},
        "_turn_usage": {"more_reports": ["Codex: 40% of the week."],
                        "claude_in_use": Call(lambda: "claude" in h.up())},
        "_claude_cli": {"plugin_dir_flags": ["--plugin-dir", "/plugins/one"]},
        "_owner_staged": {"after_turn": ""},
        "_LIVE_RUNS": {"begin": None, "cancelled": False, "finish": False, "forget": None,
                       "register": None, "unregister": None},
        "_WITHDRAWN": {"has": False},
        "_TURN_ITEMS": {"pop": None},
        "_TURN_WORDS": {"get": None},
        "_HARNESS_TURNS": {"get": Call(lambda name: h.harness_turn(name))},
        "_active_threads": {"discard": None},
    }


# Modules the turn imports in its body: module -> {attribute: default}.
def local_modules(h: "Harness") -> dict:
    return {
        "session_registry": {
            "side_key": Call(lambda ts, name: f"{ts}~{name}"),
            "lookup": ("sess-new-0001", False, {}),
            "stage_token": "tok-1",
            "session_exists": True,
            "remember": None,
            "title_from_message": Call(lambda t: t[:24]),
            "sides": [],
            "session_cwd": "/sessions/cwd-1",
            "invalidate": None,
            "mark_used": None,
            "prune": None,
        },
        "ea_config": {
            "is_ea_enabled": True,
            "get_chat_sessions": "per-topic",
            "get_models": {"scheduler": "model-sched"},
            "get_efforts": {"scheduler": "low"},
            "is_room_reply_check_enabled": True,
        },
        "resident_bridge": {"enabled": False},
        "model_arms": {
            "arm_for": "claude",
            "remote_model": "local-27b",
            "arm_of": "",
            "note_turn": None,
        },
        "tool_gateway": {"lane_env": {"EA_GATEWAY": "1"}},
        "preferences": {"render": "USER RULES"},
        "remote_sched_prompt": {"compose": "COMPACT PROMPT", "instructions_text": "COMPACT CORE"},
        "draft_events": {"offset": 4096, "gmail_ids_in": []},
        "reply_check": {
            "applies": False,
            "harness_of": Call(lambda claude=True, hosted="": "claude" if claude else (hosted or "local")),
            "kinds_for": Call(lambda kind: ["status", "absence"] if kind == "project" else ["inability"]),
            "SECOND_PASS_TIMEOUT_S": 240,
        },
        "reply_check_pass": {
            "examine": Call(_examine),
            "merge": "The checked reply.",
            "run_drafts": {},
            "runner_for": Call(lambda harness, **k: h.fake_runner(k)),
        },
        "reply_scan": {"unanswered": [], "footer": ""},
        "style_guard": {"strip_em_dashes": Call(lambda t: (t.replace("—", ","), t.count("—")))},
        "dispatch_log": {"log_claude": None},
        "prompt_logic": {"_extract_entities": {"entity-a"}},
        "opik_trace": {"trace_slack": None},
        "commute_order": {"turn_ended": None},
    }


# The constants the turn reads: made-up values, set for every case.
CONSTANTS = {
    "BACKSTOP_RESULT_CHARS": 12000,
    "CANCEL_HINT_S": 540,
    "CHANNEL_ID": "C-MAIN",
    "EA_BOT_SCRIPT_DIR": FakePath("/resident/ea-system"),
    "EA_CHANNEL_LABEL": "#assistant",
    "EA_DIR": FakePath("/ea"),
    "MODEL": "model-default",
    "OWNER_TEXT_RULE": "OWNER TEXT RULE",
    "REMOTE_ARM_ARGS": ("--tools", "Bash,Read,Write", "--bare"),
    "REMOTE_ARM_TIMEOUT_S": 420,
    "ROOM_ROTATION_NOTE": "ROOM ROTATION NOTE",
    "ROOM_TIMEOUT_SECONDS": 1800,
    "SCHED_CHANNEL_ID": "C-SCHED",
    "SCRIPT_DIR": FakePath("/repo"),
    "SESSION_WAIT_MAX_S": 1200,
    "SIDE_HISTORY_NOTE": "SIDE HISTORY:\n",
    "STAGED_ACTION_FILES": [("event", "pending-event.json"), ("update", "pending-event-update.json")],
    "STAGE_TOKEN_NOTE": "STAGE TOKEN {token}",
    "STALL_SECONDS": 300,
    "TIMEOUT_SECONDS": 900,
    "TURN_FAILED_LINE": ":x: The turn failed.",
    "_DISALLOWED_TOOLS": "WebFetch",
    "_DRAINING": False,
    "_STYLE_RULES": "STYLE RULES",
}


class PromptStrings(dict):
    """The platform's prompt strings: each key reads as a marker."""

    def __missing__(self, key):
        return f"PS[{key}]"


# ── The harness ────────────────────────────────────────────────────────


class Harness:
    def __init__(self, bot):
        self.bot = bot
        self.tape = Tape()
        self.script: dict = {}
        self.case: dict = {}
        self.clock = 1000.0
        self.wall = 1_800_000_000.0

    # recorders
    def recorder(self, name: str, default):
        def fn(*args, **kwargs):
            entry = self.tape.call(name, args, kwargs)
            spec = self.script.get(name, default)
            if isinstance(spec, Seq):
                spec = spec.next()
            if isinstance(spec, Raise):
                exc = self.bot._TurnCancelled() if spec.exc == CANCELLED else spec.exc
                entry.append(f"-> raise {self.tape.render(exc)}")
                raise exc
            if isinstance(spec, Call):
                value = spec.fn(self, *args, **kwargs) if spec.harness else spec.fn(*args, **kwargs)
            else:
                value = self.made(spec)
            entry.append(f"-> {self.tape.render(value)}")
            return value
        fn._turn_fake = name
        return fn

    def made(self, spec):
        """A scripted value as the turn gets it: a fresh copy of a list, set
        or dict each call (the turn may change it), a Result made into the
        bot's ClaudeResult."""
        if isinstance(spec, Result):
            return self.bot.ClaudeResult(**copy.deepcopy(spec.fields))
        if isinstance(spec, tuple):
            return tuple(self.made(x) for x in spec)
        if isinstance(spec, list):
            return [self.made(x) for x in spec]
        if isinstance(spec, (set, dict)):
            return type(spec)(spec)
        return spec

    def drain(self):
        """A restart's SIGTERM lands while the run is going."""
        self.bot._DRAINING = True
        self.tape.note("(the bot starts draining)")

    # fake objects
    def fake_ctx(self, name):
        tape = self.tape

        class Ctx:
            _label = f"<{name}>"

            def __enter__(self_):
                tape.note(f"enter {name}")

            def __exit__(self_, *exc):
                tape.note(f"exit {name}")
                return False
        return Ctx()

    def fake_lock(self):
        lock = Fake(self, "", {})
        lock._label = self.tape.label(lock, "lock")
        lock.acquire = self.recorder(f"{lock._label}.acquire", True)
        lock.release = self.recorder(f"{lock._label}.release", None)
        return lock

    def fake_progress(self):
        p = Fake(self, "", {})
        p._label = self.tape.label(p, "progress")
        p.summary = self.recorder("progress.summary", "")
        p.minutes = self.recorder("progress.minutes", 3)
        p.started = self.case.get("progress_started", self.clock)
        return p

    def fake_runner(self, kwargs):
        """The reply check's runner: it runs the turn's resume (Claude) and
        names the process it starts."""
        if callable(kwargs.get("resume")) and self.case.get("check_resume"):
            kwargs["resume"]("verify these sentences")
        if callable(kwargs.get("on_process")):
            kwargs["on_process"]("proc-1")
        return "<runner>"

    def up(self) -> tuple:
        """The hosted models set up on the case's computer."""
        return self.case.get("up", ("claude", "codex", "antigravity"))

    def run_arm(self, arm):
        """model_routing.run_arm on that computer."""
        if arm not in ("claude", "codex", "antigravity") or arm in self.up():
            return arm
        if not self.up():
            raise RoutingRefused("Claude is not set up on this computer.")
        return self.up()[0]

    def harness_turn(self, name):
        if name in ("codex", "antigravity"):
            return self.recorder(f"harness_turn[{name}]", self.case.get("harness_result", (None, None)))
        return None

    # the clocks and the heartbeat's thread
    def fake_time(self):
        h = self

        def monotonic():
            h.clock += 1.5
            return h.clock

        def wall():
            h.wall += 1.0
            return h.wall
        return types.SimpleNamespace(monotonic=monotonic, time=wall)

    def fake_threading(self):
        h = self
        beats = list(self.case.get("heartbeat", []))

        class Event:
            def __init__(self_):
                self_._label = h.tape.label(self_, "event")
                self_.flag = False

            def wait(self_, timeout=None):
                if self_.flag or not beats:
                    return True
                beats.pop(0)
                h.tape.note(f"{self_._label}.wait({timeout}) -> False")
                return False

            def set(self_):
                h.tape.note(f"{self_._label}.set()")
                self_.flag = True

        class Thread:
            def __init__(self_, target=None, daemon=None, **k):
                self_.target = target

            def start(self_):
                h.tape.note("thread.start()")
                self_.target()
        return types.SimpleNamespace(Event=Event, Thread=Thread)

    def fake_datetime(self):
        import datetime as _dt
        fixed = _dt.datetime(2026, 3, 4, 9, 30)
        return types.SimpleNamespace(now=lambda *a: types.SimpleNamespace(astimezone=lambda *a: fixed))

    def fake_frontend(self):
        fe = Fake(self, "FRONTEND", {
            "post": Call(lambda **k: self.next_ref()),
            "update": self.case.get("update_ok", True),
            "react": self.case.get("react_ok", True),
            "set_turn_control": None,
            "mark_turn_cancelled": None,
        }, limits=types.SimpleNamespace(message_chars=self.case.get("message_chars", 3000)))
        return fe

    def next_ref(self):
        self.refs = getattr(self, "refs", 0) + 1
        return f"ref-{self.refs}"


# ── The bot, imported once with a scratch home ─────────────────────────

_BOT = None
_SCRATCH = None


def import_bot(prepare=None):
    """ea-chat-bot.py with a scratch home and a fake `ea-bot` account
    entry, so it imports on a host without the account (a CI runner) and
    reads nothing of a real one. `prepare` is called with the scratch
    owner-private directory before the import."""
    global _BOT, _SCRATCH
    if _BOT is not None:
        return _BOT
    import pwd
    import slack_bolt
    import slack_bolt.adapter.socket_mode as _sm
    from preprocessor import claude_cli
    _SCRATCH = Path(tempfile.mkdtemp(prefix="turn-harness-"))
    home = _SCRATCH / "home"
    resident = _SCRATCH / "resident"
    for d in (home / ".ea" / "state", home / ".ea-private", resident):
        d.mkdir(parents=True, exist_ok=True)
    if prepare:
        prepare(home / ".ea-private")
    env = {"HOME": str(home), "SLACK_BOT_TOKEN": "xoxb-test", "SLACK_APP_TOKEN": "xapp-test",
           "EA_SLACK_CHANNEL_NAME": "assistant-test", "EA_SLACK_CHANNEL_ID": "C00000TEST",
           "EA_PRIVATE_DIR": str(home / ".ea-private"), "EA_DIR": str(home / ".ea"),
           "EA_BOT_HOME": str(resident), "CLAUDE_BIN": "/bin/false"}
    saved = {k: os.environ.get(k) for k in list(env) + ["EA_ISOLATION_MODE"]}
    real_getpwnam = pwd.getpwnam

    def getpwnam(name):
        if name == "ea-bot":
            return types.SimpleNamespace(pw_dir=str(resident), pw_name="ea-bot", pw_uid=65000, pw_gid=65000)
        return real_getpwnam(name)
    real_app, real_handler = slack_bolt.App, _sm.SocketModeHandler
    real_venv = claude_cli.resident_venv_missing
    import preprocessor.chatbot as _parts
    for name in [m for m in sys.modules if m.startswith("preprocessor.chatbot.")]:
        del sys.modules[name]
        vars(_parts).pop(name.rsplit(".", 1)[1], None)
    try:
        os.environ.update(env)
        os.environ.pop("EA_ISOLATION_MODE", None)
        pwd.getpwnam = getpwnam
        slack_bolt.App = MagicMock(name="StubApp")
        _sm.SocketModeHandler = MagicMock(name="StubSocketModeHandler")
        claude_cli.resident_venv_missing = lambda venv, requirements: None
        spec = importlib.util.spec_from_file_location("ea_chat_bot", str(ROOT / "ea-chat-bot.py"))
        module = importlib.util.module_from_spec(spec)
        sys.modules["ea_chat_bot"] = module
        spec.loader.exec_module(module)
    finally:
        pwd.getpwnam = real_getpwnam
        slack_bolt.App, _sm.SocketModeHandler = real_app, real_handler
        claude_cli.resident_venv_missing = real_venv
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    _BOT = module
    return module


def _modules(bot) -> list:
    return [bot] + [m for k, m in sorted(sys.modules.items()) if k.startswith("preprocessor.chatbot.")
                    and m is not None]


def _snapshot(root: Path) -> dict:
    out = {}
    for p in sorted(root.rglob("*")):
        if p.is_file() and "logs" not in p.parts:
            out[str(p.relative_to(root))] = hashlib.sha1(p.read_bytes()).hexdigest()[:10]
    return out


class _Capture(logging.Handler):
    def __init__(self, tape: Tape):
        super().__init__(logging.DEBUG)
        self.tape = tape

    def emit(self, record):
        line = f"log {record.levelname} {self.tape.render(record.getMessage())}"
        if record.exc_info and record.exc_info[1] is not None:
            line += f" exc={self.tape.render(record.exc_info[1])}"
        self.tape.note(line)


ARGS = ("channel", "thread_ts", "msg_ts", "user_msg", "user_id", "is_thread_reply", "timeout_s",
        "session_key")


def run_case(name: str, case: dict) -> tuple[str, dict]:
    """Run one case through handle_message_async: its recording as text,
    and the long texts it names, by key."""
    bot = import_bot()
    case = copy.deepcopy(case)      # a Seq starts from its first value every run
    h = Harness(bot)
    h.case = case
    h.script = dict(case.get("script", {}))
    FakePath.FILES = dict(case.get("files", {}))
    mods = _modules(bot)
    saved: list = []

    def put(name_, value):
        orig = bot.__dict__.get(name_, _MISSING)
        hit = False
        for m in mods:
            if name_ in m.__dict__ and (m is bot or m.__dict__[name_] is orig):
                saved.append((m, name_, m.__dict__[name_]))
                setattr(m, name_, value)
                hit = True
        if not hit:
            saved.append((bot, name_, _MISSING))
            setattr(bot, name_, value)

    import preprocessor as _pkg
    saved_mods: list = []
    capture = _Capture(h.tape)
    logger = logging.getLogger("ea-chat-bot")
    level, propagate = logger.level, logger.propagate
    before = _snapshot(_SCRATCH)
    try:
        for k, v in defaults(h).items():
            put(k, h.recorder(k, v))
        for k, attrs in namespaces(h).items():
            put(k, Fake(h, k, attrs))
        consts = dict(CONSTANTS)
        consts.update(case.get("consts", {}))
        for k, v in consts.items():
            put(k, v)
        put("_PS", PromptStrings())
        put("time", h.fake_time())
        put("threading", h.fake_threading())
        put("datetime", h.fake_datetime())
        fe = h.fake_frontend()
        put("FRONTEND", fe)
        web = case.get("turn_control", None)
        put("_turn_control_web", fe if web == "frontend" else
            Fake(h, "web", {"set_turn_control": case.get("turn_control_raises", None),
                            "mark_turn_cancelled": case.get("mark_raises", None)})
            if web == "other" else None)
        for mod, attrs in local_modules(h).items():
            fake = types.ModuleType(f"preprocessor.{mod}")
            for attr, default in attrs.items():
                if attr.isupper():
                    setattr(fake, attr, default)
                else:
                    setattr(fake, attr, h.recorder(f"{mod}.{attr}", default))
            key = f"preprocessor.{mod}"
            saved_mods.append((key, sys.modules.get(key, _MISSING), getattr(_pkg, mod, _MISSING)))
            sys.modules[key] = fake
            setattr(_pkg, mod, fake)
        logger.addHandler(capture)
        logger.setLevel(logging.DEBUG)
        logger.propagate = False
        args = {"channel": "C-MAIN", "thread_ts": "1700000000.000100", "msg_ts": "1700000000.000100",
                "user_msg": "What is on my calendar this week?", "user_id": "U-OWNER",
                "is_thread_reply": False, "timeout_s": None, "session_key": ""}
        args.update(case.get("args", {}))
        # The owner sent the case's message himself, unless the case says
        # the bot built its turn (`built`).
        put("_OWNER_SENT", {} if case.get("built") else {str(args["msg_ts"] or ""): True})
        h.tape.note("args: " + ", ".join(f"{k}={h.tape.render(args[k])}" for k in ARGS))
        try:
            result = bot.handle_message_async(**args)
            h.tape.note(f"returned {h.tape.render(result)}")
        except BaseException as e:   # noqa: BLE001  (a turn that raises is recorded as such)
            h.tape.note(f"raised {h.tape.render(e)}")
    finally:
        logger.removeHandler(capture)
        logger.setLevel(level)
        logger.propagate = propagate
        for m, k, v in reversed(saved):
            if v is _MISSING:
                m.__dict__.pop(k, None)
            else:
                setattr(m, k, v)
        for key, mod, attr in reversed(saved_mods):
            if mod is _MISSING:
                sys.modules.pop(key, None)
            else:
                sys.modules[key] = mod
            if attr is _MISSING:
                vars(_pkg).pop(key.rsplit(".", 1)[1], None)
            else:
                setattr(_pkg, key.rsplit(".", 1)[1], attr)
    after = _snapshot(_SCRATCH)
    changed = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
    h.tape.note("files: " + (", ".join(f"{k} {after.get(k, 'gone')}" for k in changed) or "none changed"))
    return f"# turn: {name}\n# {case.get('about', '')}\n" + h.tape.dump(), dict(h.tape.blobs)


_MISSING = object()


# ── Branch coverage of the turn ────────────────────────────────────────


def _functions(tree, names):
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name in names:
            yield node


def branches(fn: ast.FunctionDef) -> list[tuple]:
    """The turn's branches: (line, kind, head, target, body). `head` is the
    lines of the branch point's own test; `target` the span of lines the
    branch goes to, or None for "past the statement"; `body` the span of
    the statement's body. An `if` has its body and its else (or what
    follows it); a loop its body and its exit; a `try` each handler. A
    conditional expression or a boolean operator is not a branch here."""
    out = []
    for node in ast.walk(fn):
        if isinstance(node, (ast.If, ast.While, ast.For)):
            last = node.iter.end_lineno if isinstance(node, ast.For) else node.test.end_lineno
            head = set(range(node.lineno, last + 1))
            body = (node.body[0].lineno, node.body[-1].end_lineno)
            kinds = ("then", "else") if isinstance(node, ast.If) else ("loop", "exit")
            other = (node.orelse[0].lineno, node.orelse[-1].end_lineno) if node.orelse else None
            out.append((node.lineno, kinds[0], head, body, body))
            out.append((node.lineno, kinds[1], head, other, body))
        elif isinstance(node, ast.Try):
            for hnd in node.handlers:
                span = (hnd.body[0].lineno, hnd.body[-1].end_lineno)
                out.append((hnd.lineno, "except", set(), span, span))
    return out


def coverage(cases: dict, func_names=("handle_message_async",)) -> tuple[int, int, list]:
    """Run every case under a line tracer; (taken, total, untaken) over the
    branches of the named functions of the bot and its parts. A branch is
    taken when a line of its test is followed, in the same frame, by a line
    of the span it goes to (for "past the statement", by a line outside
    the statement's test and body, or by the frame's return); a handler
    when a line of its body runs."""
    bot = import_bot()
    files, points, ranges = {}, {}, {}
    for m in _modules(bot):
        f = getattr(m, "__file__", None)
        if f:
            files[os.path.realpath(f)] = Path(f).read_text(encoding="utf-8")
    for path, text in files.items():
        for fn in _functions(ast.parse(text), func_names):
            points.setdefault(path, []).extend(branches(fn))
            ranges.setdefault(path, []).append((fn.lineno, fn.end_lineno))
    arcs: dict = {}

    def tracer(frame, event, arg):
        path = os.path.realpath(frame.f_code.co_filename)
        if path not in ranges or not any(a <= frame.f_lineno <= b for a, b in ranges[path]):
            return None
        state = {"prev": None}

        def local(frame, event, arg):
            if event == "line":
                arcs.setdefault(path, set()).add((state["prev"], frame.f_lineno))
                state["prev"] = frame.f_lineno
            elif event == "return":
                arcs.setdefault(path, set()).add((state["prev"], -1))
            return local
        return local
    old = sys.gettrace()
    sys.settrace(tracer)
    try:
        for name, case in cases.items():
            run_case(name, case)
    finally:
        sys.settrace(old)
    taken, total, untaken = 0, 0, []
    for path, pts in points.items():
        seen = arcs.get(path, set())
        lines = files[path].splitlines()
        for line, kind, head, target, body in pts:
            total += 1
            if kind == "except":
                hit = any(target[0] <= b <= target[1] for _a, b in seen)
            elif target is not None:
                hit = any(a in head and target[0] <= b <= target[1] for a, b in seen)
            else:
                hit = any(a in head and b not in head and not body[0] <= b <= body[1] for a, b in seen)
            if hit:
                taken += 1
            else:
                untaken.append((Path(path).name, line, kind, lines[line - 1].strip()))
    return taken, total, untaken


def expression_coverage(cases: dict, func_names=("handle_message_async",)) -> tuple[int, int, list]:
    """Python 3.14 and later: every branch the compiler makes in the named
    functions (an if or while test, a conditional expression, each operand
    of `and` and `or`), each side counted once by its place in the source,
    over the compiler's copies of a `finally` block. Left out: the match of
    an `except` clause, the exit of a `with` block and the annotation code,
    which no case can choose. (taken, total, untaken sides)."""
    if not hasattr(types.CodeType, "co_branches"):
        raise SystemExit("--expressions needs Python 3.14 or later (sys.monitoring branch events)")
    bot = import_bot()
    funcs = []
    for m in _modules(bot):
        for n in func_names:
            f = m.__dict__.get(n)
            if isinstance(f, types.FunctionType) and f.__module__ == m.__name__ and f not in funcs:
                funcs.append(f)
    codes = []

    def walk(c):
        if c.co_name != "__annotate__":
            codes.append(c)
        for k in c.co_consts:
            if isinstance(k, types.CodeType):
                walk(k)
    for f in funcs:
        walk(f.__code__)
    skip: dict = {}
    for f in funcs:
        path = f.__code__.co_filename
        tree = ast.parse(Path(path).read_text(encoding="utf-8"))
        spans = skip.setdefault(path, set())
        for node in ast.walk(tree):
            if isinstance(node, ast.ExceptHandler):
                spans.add(node.lineno)
            elif isinstance(node, (ast.With, ast.AsyncWith)):
                for item in node.items:
                    spans.add((item.context_expr.lineno, item.context_expr.col_offset))
    mon = sys.monitoring
    tool = 4
    mon.use_tool_id(tool, "turn-branches")
    seen = set()
    mon.register_callback(tool, mon.events.BRANCH_LEFT, lambda c, s, d: seen.add((c, s, "left")))
    mon.register_callback(tool, mon.events.BRANCH_RIGHT, lambda c, s, d: seen.add((c, s, "right")))
    try:
        for c in codes:
            mon.set_local_events(tool, c, mon.events.BRANCH_LEFT | mon.events.BRANCH_RIGHT)
        for name, case in cases.items():
            run_case(name, case)
    finally:
        for c in codes:
            mon.set_local_events(tool, c, 0)
        mon.free_tool_id(tool)
    sides: dict = {}
    for c in codes:
        pos = list(c.co_positions())
        for src, _left, _right in c.co_branches():
            line, end, col, ecol = pos[src // 2]
            if line in skip.get(c.co_filename, ()) or (line, col) in skip.get(c.co_filename, ()):
                continue
            for side in ("left", "right"):
                key = (c.co_filename, line, col, end, ecol, side)
                sides[key] = sides.get(key, False) or (c, src, side) in seen
    untaken = []
    for (path, line, col, end, ecol, side), hit in sorted(sides.items()):
        if not hit:
            text = Path(path).read_text(encoding="utf-8").splitlines()
            src = text[line - 1][col:ecol] if end == line else text[line - 1][col:].rstrip() + " ..."
            untaken.append((Path(path).name, line, side, src))
    taken = sum(1 for v in sides.values() if v)
    return taken, len(sides), untaken


# ── Command line ───────────────────────────────────────────────────────


TEXTS = GOLDENS / "texts.txt"


def text_block(key: str, s: str) -> str:
    return f"--- text {key} ({len(s)} chars)\n{s}\n--- end\n"


def read_texts() -> dict:
    """The long texts of every recording (tests/turn_goldens/texts.txt),
    by key: a prompt the turn sends is named in a recording by the hash
    of its bytes, and kept here once."""
    out, key, buf = {}, None, []
    if not TEXTS.exists():
        return out
    for line in TEXTS.read_text(encoding="utf-8").split("\n"):
        if key is None and line.startswith("--- text "):
            key, buf = line.split()[2], []
        elif key is not None and line == "--- end":
            out[key] = "\n".join(buf)
            key = None
        elif key is not None:
            buf.append(line)
    return out


def check_case(name: str, case: dict, texts: dict) -> str:
    """'' when the case's recording matches its golden file and every long
    text it names is in texts.txt with those bytes; else a diff."""
    import difflib
    got, blobs = run_case(name, case)
    path = GOLDENS / f"{name}.txt"
    want = path.read_text(encoding="utf-8") if path.exists() else ""
    problems = []
    if got != want:
        problems.append("".join(difflib.unified_diff(want.splitlines(True), got.splitlines(True),
                                                     f"golden/{name}.txt", "this run", n=2)))
    for key, s in blobs.items():
        if texts.get(key) != s:
            problems.append(f"text {key} is not in texts.txt as this run sent it:\n{s[:3000]}")
    return "\n".join(problems)


def main(argv=None) -> int:
    import argparse
    from turn_cases import CASES
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--update", action="store_true")
    ap.add_argument("--show")
    ap.add_argument("--coverage", action="store_true")
    ap.add_argument("--expressions", action="store_true",
                    help="with --coverage: every branch side the compiler makes (Python 3.14)")
    ap.add_argument("--functions", default="handle_message_async")
    a = ap.parse_args(argv)
    if a.show:
        text, blobs = run_case(a.show, CASES[a.show])
        sys.stdout.write(text + "".join(text_block(k, s) for k, s in blobs.items()))
        return 0
    if a.coverage:
        measure = expression_coverage if a.expressions else coverage
        taken, total, untaken = measure(CASES, tuple(a.functions.split(",")))
        print(f"{'branch sides' if a.expressions else 'branches'} taken: {taken} of {total}")
        for f, line, kind, src in untaken:
            print(f"  {f}:{line} {kind}: {src}")
        return 0
    GOLDENS.mkdir(exist_ok=True)
    if a.update:
        texts = {}
        for name, case in CASES.items():
            text, blobs = run_case(name, case)
            (GOLDENS / f"{name}.txt").write_text(text, encoding="utf-8")
            texts.update(blobs)
        TEXTS.write_text("".join(text_block(k, texts[k]) for k in sorted(texts)), encoding="utf-8")
        for p in GOLDENS.glob("*.txt"):
            if p != TEXTS and p.stem not in CASES:
                p.unlink()
        print(f"wrote {len(CASES)} golden files and {len(texts)} texts")
        return 0
    texts, bad = read_texts(), 0
    for name, case in CASES.items():
        problem = check_case(name, case, texts)
        if problem:
            bad += 1
            print(f"DIFFERS: {name}\n{problem[:4000]}")
    if bad:
        print(f"{bad} of {len(CASES)} cases differ from their golden files")
        return 1
    print(f"{len(CASES)} cases match their golden files")
    return 0


if __name__ == "__main__":
    # The cases import this module by its name: run that one, so a Seq or a
    # Raise in a case is the class the recorders know.
    import turn_harness
    sys.exit(turn_harness.main())
