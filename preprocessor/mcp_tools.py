#!/usr/bin/env python3
"""The resident side of the MCP server (docs/mcp.md): one tool call, run as
the resident.

mcp_server.py runs as the owner and does none of a tool's work. For each
call it starts this file once as the resident (`sudo -n -u ea-bot`), writes
{"args": {...}, "client": "<name>"} on stdin, and reads one JSON object
back. Everything here has the resident's access and no more: the ledger
and the project store are the resident's own files, and the mail and
calendar verbs reach the mailbox only through the resident's shim and the
owner-side mail mediator, which holds the tokens.

What a tool may run is CALLS: each tool's (script, verb) pairs. run_tool()
refuses any other pair, every verb the mediation table marks GATED, and
every option that would carry a confirmation token or the owner's words.
No tool sends, creates, moves or deletes. A reply is a draft, which gets
its Send card from the bot; an event is a staged file, which gets its
Create card. Neither is ever more than that here.

The caller's run id (EA_RUN_ID, `cron-mcp-<client>-...`) is a scheduled
lane's. So the chat-reads rule reads every kept row and message at its
keep level (item_context.reader_levels: a lane on its own), the mediator
refuses a read of a thread kept on the machine, and the draft gate
(draft_gate.cron_refusal) holds back a reply only the owner may decide.

    python3 mcp_tools.py <tool>   < {"args": {...}, "client": "..."}
"""
from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

try:
    import accounts as _accounts
    import owner_trust as _ot
    import resident_io as _rio
except ModuleNotFoundError:  # imported as preprocessor.mcp_tools
    from preprocessor import accounts as _accounts
    from preprocessor import owner_trust as _ot
    from preprocessor import resident_io as _rio

EA_DIR = Path(os.environ.get("EA_DIR", str(Path.home() / ".ea")))

# Each tool's (script, verb) pairs: everything it may run. A script here is
# one of the resident's own CLIs, started as this process's child (the
# same user). The mail and calendar scripts forward to the mediator under
# mediation; ledger and project_store are the resident's own stores.
CALLS = {
    "list_open_items": {("ledger", "list"), ("project_store", "get")},
    "get_item": {("ledger", "get")},
    "list_projects": {("project_store", "list")},
    "get_project": {("project_store", "get"), ("project_store", "pack"), ("ledger", "list")},
    "find_times": {("scheduling_engine", "propose-meeting")},
    "add_item": {("ledger", "add")},
    "stage_reply": {("ledger", "get"), ("mail_actions", "create-reply"),
                    ("mail_actions", "create-draft")},
    # Writes one staged file in the resident's state; runs nothing.
    "stage_event": set(),
}
# Options no tool passes: a confirmation token, the owner's own words, an
# override of a draft guard, a tie to a meeting the owner named.
REFUSED_OPTIONS = ("--owner-allows", "--owner-named", "--force", "--no-hold", "--confirm-token")
CHILD_TIMEOUT_S = 180
OPEN_STATUSES = "open,follow_up"
LIST_ROWS = 200
STAGED_SAYS = "staged; the owner decides"


class Refusal(Exception):
    """A call this side will not carry out: a fixed code and a sentence."""

    def __init__(self, code: str, say: str):
        super().__init__(say)
        self.code, self.say = code, say


class ToolFailed(Exception):
    """A child that failed: what it said, for the caller to read as data."""


def _owner_process() -> bool:
    """Whether this process is the install's owner (a seam for tests)."""
    return _ot.is_owner_process()


def _gated(script: str, verb: str) -> bool:
    try:
        import mail_mediation
    except ModuleNotFoundError:  # imported as preprocessor.mcp_tools
        from preprocessor import mail_mediation
    return verb in mail_mediation.GATED.get(script, set())


def _exec(cmd: list[str], timeout: float) -> tuple[int, str, str]:
    """Run one child; (returncode, stdout, stderr). Tests replace this."""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                           stdin=subprocess.DEVNULL)
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return -1, "", f"timed out after {timeout:.0f}s"
    except OSError as e:
        return -1, "", str(e)


def run_tool(tool: str, script: str, verb: str, argv: list[str]) -> dict:
    """Run `script verb argv` for `tool` and return its JSON answer. Refuses
    a pair the tool does not list, a GATED verb and a refused option."""
    if (script, verb) not in CALLS.get(tool, set()):
        raise Refusal("not_allowed", f"{tool} does not run {script} {verb}")
    if _gated(script, verb):
        raise Refusal("not_allowed", f"{script} {verb} needs the owner's button")
    for a in argv:
        if str(a).split("=", 1)[0] in REFUSED_OPTIONS:
            raise Refusal("not_allowed", f"{tool} never passes {str(a).split('=', 1)[0]}")
    rc, out, err = _exec([sys.executable, str(HERE / f"{script}.py"), verb, *argv],
                         CHILD_TIMEOUT_S)
    try:
        got = json.loads(out) if out.strip() else None
    except ValueError:
        got = None
    if isinstance(got, (dict, list)):
        return got if isinstance(got, dict) else {"items": got}
    raise ToolFailed(" ".join((err or out or f"exit {rc}").split())[-400:])


# ── shapes ──────────────────────────────────────────────────────────────

# What a row in a list carries: enough to act on, nothing long.
ITEM_KEYS = ("id", "type", "status", "description", "deadline", "follow_up_after",
             "date_identified", "from_name", "from_email", "last_action", "priority",
             "closes_on", "held", "held_since", "kept_level", "kept_note")
OPTION_KEYS = ("id", "start", "end", "label", "line", "clocks")
PROJECT_KEYS = ("id", "name", "domain", "kind", "status", "parent_id", "horizon", "updated_at")
PROJECT_ROW_KEYS = PROJECT_KEYS + ("summary", "next_actions", "instructions", "aliases",
                                   "children", "ledger_ids")
PERSON_KEYS = ("email", "name", "org", "role_in_project", "note", "tone")


def _pick(d: dict, keys) -> dict:
    return {k: d[k] for k in keys if isinstance(d, dict) and d.get(k) not in (None, "", [])}


def _client(name) -> str:
    """The caller's name as a run id and a row's actor carry it."""
    s = re.sub(r"[^a-z0-9._-]+", "-", str(name or "").lower()).strip("-.")[:24]
    return s or "client"


def _open_rows(tool: str) -> list[dict]:
    """The open rows as the resident's ledger read prints them for this run
    (shown_kept: a kept row at its keep level)."""
    got = run_tool(tool, "ledger", "list", [f"--status={OPEN_STATUSES}", f"--limit={LIST_ROWS}"])
    rows = got.get("entries")
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


def _project(tool: str, pid: str) -> dict:
    got = run_tool(tool, "project_store", "get", [f"--project={pid}"])
    if got.get("error") or not got.get("id"):
        raise Refusal("not_found", "no project has that id")
    return got


def _row(tool: str, item_id: str) -> dict:
    got = run_tool(tool, "ledger", "get", [f"--id={item_id}"])
    if got.get("error") or not got.get("id"):
        raise Refusal("not_found", "no ledger item has that id")
    return got


def _waiting_types() -> frozenset:
    """The types whose rows someone else owes the owner (the ledger's
    `waiting` trait)."""
    try:
        import ledger
    except ModuleNotFoundError:  # imported as preprocessor.mcp_tools
        from preprocessor import ledger
    return ledger.types_with("waiting")


def _deadline_key(r: dict) -> tuple:
    d = str(r.get("deadline") or "")[:10]
    return (d == "", d, str(r.get("date_identified") or ""))


# ── the tools ───────────────────────────────────────────────────────────

def list_open_items(args: dict, client: str) -> dict:
    tool = "list_open_items"
    rows = _open_rows(tool)
    if args.get("project"):
        ids = set(_project(tool, str(args["project"])).get("ledger_ids") or [])
        rows = [r for r in rows if r.get("id") in ids]
    if args.get("due_before"):
        cut = str(args["due_before"])
        rows = [r for r in rows if str(r.get("deadline") or "")[:10]
                and str(r.get("deadline"))[:10] <= cut]
    if args.get("waiting_on"):
        q = str(args["waiting_on"]).lower()
        owed = _waiting_types()
        rows = [r for r in rows if r.get("type") in owed
                and (q in str(r.get("from_email") or "").lower()
                     or q in str(r.get("from_name") or "").lower())]
    rows.sort(key=_deadline_key)
    limit = int(args.get("limit") or 50)
    return {"ok": True, "result": {"count": len(rows), "items": [_pick(r, ITEM_KEYS)
                                                                for r in rows[:limit]]}}


def get_item(args: dict, client: str) -> dict:
    return {"ok": True, "result": _row("get_item", str(args["id"]))}


def list_projects(args: dict, client: str) -> dict:
    argv = [f"--status={args['status']}"] if args.get("status") else []
    got = run_tool("list_projects", "project_store", "list", argv)
    rows = got.get("items") if isinstance(got.get("items"), list) else []
    return {"ok": True, "result": {"count": len(rows),
                                   "projects": [_pick(r, PROJECT_KEYS) for r in rows]}}


def get_project(args: dict, client: str) -> dict:
    tool = "get_project"
    pid = str(args["id"])
    row = _project(tool, pid)
    pack = run_tool(tool, "project_store", "pack",
                    [f"--project={pid}", f"--max-messages={int(args.get('max_messages') or 8)}"])
    if pack.get("error"):
        raise Refusal("not_found", "no project has that id")
    # The pack's own list of open items is read from the table with no keep
    # view; each one comes from the resident's ledger read instead, which
    # shows a kept row at its keep level, and an item that read does not
    # list shows its id alone.
    shown = {r.get("id"): r for r in _open_rows(tool)}
    items = []
    for o in pack.get("open_items") or []:
        if not isinstance(o, dict):
            continue
        r = shown.get(o.get("id"))
        items.append(_pick(r, ITEM_KEYS) if r else {"id": o.get("id")})
    result = _pick(row, PROJECT_ROW_KEYS)
    result.update({
        "people": [_pick(p, PERSON_KEYS) for p in pack.get("people") or [] if isinstance(p, dict)],
        "open_items": items,
        "journal": [_pick(e, ("ts", "kind", "text")) for e in pack.get("events") or []
                    if isinstance(e, dict)],
        "filed_mail": [_pick(m, ("received", "direction", "from_email", "subject", "gist"))
                       for m in pack.get("messages") or [] if isinstance(m, dict)],
        "links": [_pick(li, ("title", "url")) for li in pack.get("links") or []
                  if isinstance(li, dict)],
    })
    return {"ok": True, "result": result}


def find_times(args: dict, client: str) -> dict:
    try:
        import institution
    except ModuleNotFoundError:  # imported as preprocessor.mcp_tools
        from preprocessor import institution
    people = [str(p) for p in args["people"]]
    attendees = [{"email": p, "type": "internal" if institution.is_internal(p) else "external"}
                 for p in people]
    argv = [f"--duration={int(args.get('duration_minutes') or 30)}",
            f"--num-options={int(args.get('num_options') or 5)}",
            f"--attendees={json.dumps(attendees)}"]
    for key, flag in (("earliest_date", "--earliest-date"), ("latest_date", "--latest-date")):
        if args.get(key):
            argv.append(f"{flag}={args[key]}")
    got = run_tool("find_times", "scheduling_engine", "propose-meeting", argv)
    if got.get("status") == "error":
        raise Refusal("no_times", str(got.get("message") or "the solver could not run")[:400])
    # The times alone: an option's notes and the excluded and all-day lists
    # name the owner's own events, which stay here.
    return {"ok": True, "result": {
        "status": got.get("status") or "",
        "options": [_pick(o, OPTION_KEYS) for o in got.get("options") or [] if isinstance(o, dict)],
        "more_if_a_movable_meeting_moves": len(got.get("conditional_options") or []),
        "warnings": [str(w)[:400] for w in got.get("warnings") or []],
        "calendars_not_read": bool(got.get("calendar_fetch_errors")),
    }}


def add_item(args: dict, client: str) -> dict:
    who = _client(client)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    item_id = f"mcp-{who}-{stamp}-{secrets.token_hex(2)}"
    argv = [f"--id={item_id}", f"--type={args['type']}",
            f"--description={args['description']}",
            f"--actor=mcp:{who}", "--surface=mcp", "--set", f"added_via=mcp:{who}"]
    for key, flag in (("deadline", "--deadline"), ("who", "--from-email"),
                      ("who_name", "--from-name"), ("notes", "--notes"), ("project", "--project")):
        if args.get(key):
            argv.insert(-2, f"{flag}={args[key]}")
    closes_on = args.get("closes_on") or ("" if args.get("deadline") else "manual")
    if closes_on:
        argv.insert(-2, f"--closes-on={closes_on}")
    got = run_tool("add_item", "ledger", "add", argv)
    if got.get("error"):
        raise Refusal("refused", str(got["error"])[:400])
    entry = got.get("entry") if isinstance(got.get("entry"), dict) else {}
    return {"ok": True, "item": item_id, "result": {
        "status": "lodged", "id": entry.get("id") or item_id, "type": entry.get("type"),
        "added_by": f"mcp:{who}",
        **({"project": got["project"]} if got.get("project") else {})}}


def _body_file(text: str) -> Path:
    """The reply body in the resident's state, where the mail tools read a
    --body-file (an allowed root under mediation)."""
    d = EA_DIR / "state" / "mcp"
    path = d / f"reply-{secrets.token_hex(8)}.txt"
    if not (_rio.make_dir(d) and _rio.replace_text(path, text, mode=0o600)):
        raise ToolFailed("the reply body could not be written")
    return path


DRAFT_MADE = ("reply_draft_created", "draft_created", "reused_existing_draft", "created")


def _mail_provider() -> str:
    """The mail backend this install reads: "gmail" or "outlook"."""
    return "gmail" if _accounts.configured("mail") == "gmail" else "outlook"


def stage_reply(args: dict, client: str) -> dict:
    tool = "stage_reply"
    provider = _mail_provider()
    item_id = str(args.get("item_id") or "")
    if item_id:
        row = _row(tool, item_id)
        if row.get("kept_level"):
            raise Refusal("kept", "this item's mail is kept on the owner's machine; "
                                  "only the owner answers it")
        msg, conv = str(row.get("source_message_id") or ""), str(row.get("conversation_id") or "")
        thread = str(row.get("gmail_thread_id") or "")
        if thread and not conv:
            verb, argv = "create-reply", ["--provider=gmail", f"--thread-id={thread}"]
        elif provider == "gmail" and (conv or msg):
            verb = "create-reply"
            argv = ["--provider=gmail", f"--thread-id={conv}"] if conv else [
                "--provider=gmail", f"--message-id={msg}"]
        elif msg:
            verb, argv = "create-reply", ["--provider=outlook", f"--message-id={msg}"] + (
                [f"--conversation-id={conv}"] if conv else [])
        else:
            raise Refusal("no_thread", "this item has no mail thread; give to and subject "
                                       "for a new message")
        argv.append(f"--ledger-id={item_id}")
    else:
        verb = "create-draft"
        argv = [f"--provider={provider}", f"--to={','.join(args['to'])}",
                f"--subject={args['subject']}"]
        if args.get("cc"):
            argv.append(f"--cc={','.join(args['cc'])}")
    path = _body_file(str(args["body"]))
    try:
        got = run_tool(tool, "mail_actions", verb, argv + [f"--body-file={path}"])
    finally:
        try:
            path.unlink()
        except OSError:
            pass
    status = str(got.get("status") or "")
    draft = str(got.get("id") or got.get("draft_id") or "")
    if got.get("error") or (status and status not in DRAFT_MADE) or not draft:
        code = status if status in ("skipped", "refused", "needs_owner") else "failed"
        why = got.get("reason") or got.get("error") or "no draft was made"
        raise Refusal(code, str(why)[:400])
    return {"ok": True, "item": item_id, "result": {
        "status": STAGED_SAYS, "draft_id": draft,
        **({"updated_existing_draft": True} if status == "reused_existing_draft" else {})}}


def stage_event(args: dict, client: str) -> dict:
    # Only an event with a guest: an Outlook event with none is created at
    # once with no card (the bot's guestless rule), which this tool may not
    # do. mcp_server checks it too.
    if not args.get("attendees"):
        raise Refusal("invalid", "an event needs at least one attendee")
    import accounts
    cannot = accounts.calendar_write_refusal(owner=False)
    if cannot:
        raise Refusal("unsupported", cannot)
    event = {"subject": str(args["subject"]), "start": str(args["start"]),
             "end": str(args["end"]), "attendees": ", ".join(args["attendees"]),
             "optional_attendees": ", ".join(args.get("optional_attendees") or []),
             "location": str(args.get("location") or ""), "body": str(args.get("body") or ""),
             "online": bool(args.get("online"))}
    # A staging token of its own: the bot's sweeper claims every token's
    # copy, and no live conversation's file is written over.
    path = EA_DIR / "state" / f"pending-event.{secrets.token_hex(4)}.json"
    if not _rio.replace_text(path, json.dumps(event, indent=2), mode=0o664):
        raise ToolFailed("the staged event could not be written")
    return {"ok": True, "result": {"status": STAGED_SAYS, "subject": event["subject"],
                                   "start": event["start"], "end": event["end"],
                                   "attendees": args["attendees"]}}


TOOLS = {
    "list_open_items": list_open_items,
    "get_item": get_item,
    "list_projects": list_projects,
    "get_project": get_project,
    "find_times": find_times,
    "add_item": add_item,
    "stage_reply": stage_reply,
    "stage_event": stage_event,
}
assert set(TOOLS) == set(CALLS)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1 or argv[0] not in TOOLS:
        out = {"ok": False, "code": "invalid", "say": "unknown tool"}
    elif _owner_process():
        out = {"ok": False, "code": "not_resident",
               "say": "mcp_tools runs only as the resident"}
    else:
        try:
            req = json.loads(sys.stdin.read(1_000_000) or "{}")
            args = req.get("args") if isinstance(req, dict) else None
            if not isinstance(args, dict):
                raise Refusal("invalid", "the call carries no arguments")
            out = TOOLS[argv[0]](args, str(req.get("client") or ""))
        except Refusal as e:
            out = {"ok": False, "code": e.code, "say": e.say}
        except ToolFailed as e:
            out = {"ok": False, "code": "failed", "say": "the tool failed", "detail": str(e)}
        except (ValueError, KeyError, TypeError) as e:
            out = {"ok": False, "code": "invalid", "say": f"bad arguments ({type(e).__name__})"}
    print(json.dumps(out, ensure_ascii=False, default=str))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
