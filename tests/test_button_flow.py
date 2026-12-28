#!/usr/bin/env python3
"""The draft-to-button chain for Gmail, the DM breadcrumb, and the
promise check.

What must hold: a Gmail draft made through gmail_client.py is journalled
with its system and account and routed to the Gmail Send block; a Gmail id
is read from any of the three tool-output shapes and never from an Outlook
id; every DM-delivered block leaves a pointer in the originating thread;
and a reply that names a button while the run posted none is answered
with a warning, not silence. Nothing here touches the send gate: the only
new mediated verb is a read (list-drafts).
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(REPO / "preprocessor"))
import atomic_io as _atomic  # noqa: E402
os.environ["EA_DIR"] = tempfile.mkdtemp(prefix="ea-test-buttons-")

import draft_events as de  # noqa: E402
import button_promises as bp  # noqa: E402

import bot_source  # noqa: E402  (the bot's source, its parts included)
BOT_SRC = bot_source.text()


def _fn_src(name: str) -> str:
    """One top-level function's source: up to the next column-0 def or
    decorator (a decorated neighbour would otherwise ride along)."""
    start = BOT_SRC.index(f"\ndef {name}(")
    ends = [i for i in (BOT_SRC.find("\ndef ", start + 1), BOT_SRC.find("\n@", start + 1)) if i > 0]
    return BOT_SRC[start:min(ends)]


# --- journal: Gmail records ------------------------------------------------------

def test_record_carries_system_and_account():
    with tempfile.TemporaryDirectory() as td:
        de.JOURNAL = Path(td) / "draft-events.jsonl"
        de.record("created", "r6253984462940915209", verb="create-draft",
                  system="gmail", email="kit.kowalczyk1@example.com")
        de.record("created", "AAMkOUTLOOK=", verb="create-reply")
        evs = de.read_since(0)
        assert evs[0]["system"] == "gmail" and evs[0]["email"] == "kit.kowalczyk1@example.com"
        assert "system" not in evs[1] and "email" not in evs[1]
        assert de.is_gmail(evs[0]) and not de.is_gmail(evs[1])
        assert de.system_of(evs, "r6253984462940915209") == ("gmail", "kit.kowalczyk1@example.com")
        assert de.system_of(evs, "AAMkOUTLOOK=") == ("outlook", "")
        # An unstamped record with a Gmail-shaped id is still Gmail.
        assert de.system_of([{"draft_id": "r123456789", "action": "created"}],
                            "r123456789") == ("gmail", "")
        assert de.system_of([], "r123456789") == ("gmail", "")


def test_a_draft_names_the_ledger_rows_it_delivers():
    """--ledger-id on a draft verb stamps the record; a draft's create and
    update records add up to its rows, and a value that is not a row id
    is dropped."""
    with tempfile.TemporaryDirectory() as td:
        de.JOURNAL = Path(td) / "draft-events.jsonl"
        de.record("created", "AAMkD1=", verb="create-reply", ledger_ids=["row-a,row-b"])
        de.record("updated", "AAMkD1=", verb="update-draft",
                  ledger_ids=["row-b", "row-c", "x; rm -rf ~"])
        de.record("created", "AAMkD2=", verb="create-reply")
        evs = de.read_since(0)
        assert evs[0]["ledger_ids"] == ["row-a", "row-b"]
        assert "ledger_ids" not in evs[2]
        assert de.ledger_ids_of("AAMkD1=") == ["row-a", "row-b", "row-c"]
        assert de.ledger_ids_of("AAMkD2=") == [] and de.ledger_ids_of("") == []
    assert de.parse_ledger_ids("response-syn-qb01, kept-AAQk:1") == [
        "response-syn-qb01", "kept-AAQk:1"]
    assert de.parse_ledger_ids(None) == [] and de.parse_ledger_ids(["", " , "]) == []


def test_the_outlook_draft_verbs_take_ledger_id():
    import subprocess
    env = dict(os.environ, EA_DIR=tempfile.mkdtemp(prefix="ea-test-ledger-id-"))
    for verb in ("create-draft", "create-reply", "update-draft"):
        out = subprocess.run([sys.executable, str(REPO / "preprocessor" / "graph_actions.py"),
                              verb, "--help"], capture_output=True, text=True, env=env,
                             timeout=60)
        assert "--ledger-id" in out.stdout, (verb, out.stdout[-400:], out.stderr[-400:])


def test_gmail_ids_in_reads_every_tool_shape_and_no_outlook_id():
    mcp_new = '{"id": "r6253984462940915209", "message": {"id": "1a09"}}'
    mcp_old = '{"draftId": "r-123456789012"}'
    cli = '{\n  "draft_id": "r7000000000000000001",\n  "message_id": "1a0926e3604672c5"\n}'
    outlook = '{"status": "reply_draft_created", "id": "AAMkAQQQQQQQQQQQQQAQQQQQQQQQQQ="}'
    prose = "message id 1a0926e3604672c5 and r2d2 and r12345 are not drafts"
    assert de.gmail_ids_in(mcp_new) == ["r6253984462940915209"]
    assert de.gmail_ids_in(mcp_old) == ["r-123456789012"]
    assert de.gmail_ids_in(cli) == ["r7000000000000000001"]
    assert de.gmail_ids_in(outlook) == []
    assert de.gmail_ids_in(prose) == []
    assert de.gmail_ids_in(mcp_new + cli + mcp_new) == ["r6253984462940915209",
                                                        "r7000000000000000001"]
    assert de.gmail_ids_in("") == []


def test_gmail_client_journals_its_draft_mutations():
    """gmail_client.py create-draft / update-draft / delete-draft record to
    the journal (system gmail, the account), with the API stubbed."""
    import gmail_client as gc
    with tempfile.TemporaryDirectory() as td:
        de.JOURNAL = Path(td) / "draft-events.jsonl"
        body = Path(td) / "body.txt"
        body.write_text("Hi Tam,\n\nThe week of the 21st works.\n")
        real = (gc.create_draft, gc.update_draft, gc.delete_draft)
        gc.create_draft = lambda *a, **k: {"draft_id": "r111111111111", "message_id": "m",
                                          "thread_id": "t"}
        gc.update_draft = lambda *a, **k: {"draft_id": "r111111111111", "message_id": "m",
                                          "thread_id": "t"}
        gc.delete_draft = lambda *a, **k: {"status": "deleted", "draft_id": "r111111111111"}
        argv = sys.argv
        try:
            for cmd in (["create-draft", "--email", "kit.kowalczyk1@example.com", "--to", "tam.foxworth75@example.com",
                         "--subject", "Re: Advising", "--body-file", str(body),
                         "--ledger-id", "tam-advising"],
                        ["update-draft", "--email", "kit.kowalczyk1@example.com", "--draft-id",
                         "r111111111111", "--to", "tam.foxworth75@example.com", "--subject", "Re: Advising",
                         "--body-file", str(body)],
                        ["delete-draft", "--email", "kit.kowalczyk1@example.com", "--draft-id",
                         "r111111111111"]):
                sys.argv = ["gmail_client.py", *cmd]
                gc.main()
        finally:
            sys.argv = argv
            gc.create_draft, gc.update_draft, gc.delete_draft = real
        evs = de.read_since(0)
        assert [e["action"] for e in evs] == ["created", "updated", "deleted"], evs
        assert all(e["system"] == "gmail" and e["email"] == "kit.kowalczyk1@example.com" for e in evs)
        assert all(e["draft_id"] == "r111111111111" for e in evs)
        assert evs[0]["ledger_ids"] == ["tam-advising"] and "ledger_ids" not in evs[1]
        # A failed mutation journals nothing.
        gc.create_draft = lambda *a, **k: {"error": "Gmail API error"}
        try:
            sys.argv = ["gmail_client.py", "create-draft", "--email", "kit.kowalczyk1@example.com",
                        "--to", "tam.foxworth75@example.com", "--subject", "x", "--body-file", str(body)]
            gc.main()
        finally:
            sys.argv = argv
            gc.create_draft = real[0]
        assert len(de.read_since(0)) == 3


def test_list_drafts_is_a_registered_read():
    import gmail_client as gc
    import mail_mediation as M
    assert callable(gc.list_drafts)
    assert "list-drafts" in (REPO / "preprocessor" / "gmail_client.py").read_text()
    assert M.is_safe("gmail_client", "list-drafts")
    assert not M.is_gated("gmail_client", "list-drafts")
    # The gate itself is untouched.
    assert M.is_gated("gmail_client", "send-draft")
    assert M.is_gated("graph_actions", "send-draft")
    assert M.is_gated("graph_actions", "send-gmail-draft")


# --- promise check ---------------------------------------------------------------

def test_promised_reads_button_talk_and_ignores_reports_of_earlier_blocks():
    yes = [
        "Understood, no holds. The draft is ready as written; click Send on the :lock: block above and it goes to Tam.",
        ":email: Draft created to Tam re: Advising. The Send button is in your DM.",
        "Two Create buttons are posted for the holds.",
        "Click Schedule when you are ready.",
        "Review the Send/Cancel block and approve.",
        "The confirmation block shows the body that goes out.",
        # card and code wording
        "The confirmation card is in your DM.",
        "React with :check: on the card to send it.",
        "The confirmation code is in your DM.",
        "Your code is in your DM; reply with it to confirm.",
    ]
    no = [
        ":email: Draft created to Tam Prescott re: advising, week of the 21st.",
        "Archived the three list digests and closed the workshop-paper item.",
        "That draft already has a live Send button from earlier; nothing new to post.",
        "The existing :lock: block still has buttons.",
        "Sent. The email to Nico went out at 15:48.",
        "",
    ]
    for t in yes:
        assert bp.promised(t), t
    for t in no:
        assert not bp.promised(t), t
    assert ":warning:" in bp.WARNING and ":lock:" in bp.WARNING
    assert "no :lock: block or card" in bp.WARNING


# --- bot wiring (source-level; ea-chat-bot.py is not importable) ----------------

def test_bot_captures_gmail_ids_from_tool_results_and_routes_by_system():
    assert "gmail_draft_ids: list = field(default_factory=list)" in BOT_SRC
    assert "gmail_draft_ids=gmail_draft_ids," in BOT_SRC
    assert BOT_SRC.count("_draft_events.gmail_ids_in(") >= 3     # stream, mono, resident
    assert BOT_SRC.count("_post_unjournalled_gmail_drafts(") == 3  # def + mono + resident
    # The old text-only regexes are gone.
    assert "gmail_match" not in BOT_SRC
    # Every path that posts a Send block for a journal record routes by system.
    for name in ("_reconfirm_updated_drafts", "_sweep_late_resident_drafts",
                 "_resident_post_run_detection", "_surface_run_drafts"):
        assert "_draft_events.system_of(" in _fn_src(name), name
    mono = BOT_SRC[BOT_SRC.index("Draft detection via the draft-events journal"):]
    mono = mono[:mono.index("_warn_if_button_promised")]
    assert ('st.run_drafts = _surface_run_drafts(channel, thread_ts, st.journal_offset, st.run_id, "mono",\n'
            '                                         tool_calls=cr.tool_calls) or []') in mono
    surface = _fn_src("_surface_run_drafts")
    assert "_draft_events.system_of(run_events" in surface
    assert "_post_new_draft(" in surface and "_post_new_draft(" in _fn_src("_sweep_late_resident_drafts")


def test_gmail_tool_recognition():
    ns: dict = {}
    src = ("_GMAIL_DRAFT_TOOLS = " + BOT_SRC[BOT_SRC.index("_GMAIL_DRAFT_TOOLS = (") + len("_GMAIL_DRAFT_TOOLS = "):
                                             BOT_SRC.index(")", BOT_SRC.index("_GMAIL_DRAFT_TOOLS = (")) + 1]
           + "\n" + _fn_src("_is_gmail_draft_tool") + "\n" + _fn_src("_called_gmail_draft_tool"))
    exec(src, ns)
    is_tool, called = ns["_is_gmail_draft_tool"], ns["_called_gmail_draft_tool"]
    assert is_tool("mcp__claude_ai_Gmail__create_draft", {"to": "x"})
    assert is_tool("mcp__claude_ai_Gmail__update_draft", {})
    assert is_tool("Bash", {"command": "python3 /home/ea-bot/ea-system/preprocessor/gmail_client.py create-draft --email a --to b"})
    assert not is_tool("Bash", {"command": "python3 .../gmail_client.py search --query x"})
    assert is_tool("Bash", {"command": "python3 .../mail_actions.py create-reply --provider gmail --message-id m"})
    assert is_tool("Bash", {"command": "python3 .../gmail_client.py create-forward --email a"})
    assert is_tool("Bash", {"command": "python3 .../mail_actions.py update-draft --provider=gmail --draft-id d"})
    assert not is_tool("Bash", {"command": "python3 .../mail_actions.py create-reply --provider outlook"})
    assert not is_tool("Bash", {"command": "python3 .../mail_actions.py search --provider gmail"})
    assert not is_tool("Bash", {"command": "python3 .../graph_actions.py create-reply"})
    assert not is_tool("mcp__claude_ai_Gmail__search_threads", {})
    assert called([("mcp__claude_ai_Gmail__create_draft", 1.0, "", "", {})])
    assert not called([("Bash", 1.0, "", "", {}), ("Read", 0.1, "", "", {})])
    assert not called([])


def test_every_dm_block_leaves_a_pointer_and_is_tallied():
    # The posters: send, schedule, three event kinds, plugin cards.
    send = _fn_src("_post_send_confirmation")
    assert "_post_dm_breadcrumb(" in send and '_note_run_post("send")' in send
    sched = _fn_src("_post_schedule_send_confirmation")
    assert "_post_dm_breadcrumb(" in sched and '_note_run_post("schedule")' in sched
    deliver = _fn_src("_deliver_confirmation")
    assert "_post_dm_breadcrumb(" in deliver and "_note_run_post(kind)" in deliver
    for name, what in (("_post_event_confirmation", "Create"),
                       ("_post_event_update_confirmation", "Reschedule"),
                       ("_post_event_delete_confirmation", "Delete")):
        src = _fn_src(name)
        assert "_deliver_confirmation(" in src and what in src, name
        assert "_resolve_dm_channel()" not in src, f"{name} bypasses the shared delivery"
    assert "_deliver_confirmation(" in _fn_src("_post_plugin_card")
    # The breadcrumb never fires without a thread or when the request came from the DM.
    crumb = _fn_src("_post_dm_breadcrumb")
    assert "if not thread_ts or not dm_channel or not ea_channel:" in crumb
    assert "if in_dm and ea_channel == dm_channel:" in crumb
    # A card that lives in its conversation leaves no pointer there.
    for name in ("_post_send_confirmation", "_post_schedule_send_confirmation", "_deliver_confirmation"):
        assert "if not card_thread:\n" in _fn_src(name), name


def test_promise_check_runs_in_both_lanes_after_detection():
    assert BOT_SRC.count("_begin_run_tally()") == 3          # def + mono + resident
    assert BOT_SRC.count("_warn_if_button_promised(") == 3   # def + mono + resident
    resident = _fn_src("_try_resident_dispatch") if "\ndef _try_resident_dispatch(" in BOT_SRC \
        else BOT_SRC[BOT_SRC.index("_resident_post_run_detection(channel, thread_ts, journal_offset,"):]
    i = resident.index("_resident_post_run_detection(channel, thread_ts, journal_offset,")
    j = resident.index("_warn_if_button_promised(channel, thread_ts, reply")
    assert i < j, "the resident lane must detect before it judges the reply"
    mono_i = BOT_SRC.index('_claim_event_actions(newer_than=st.run_started, token=st.stage_tok),\n            "mono")')
    mono_j = BOT_SRC.index('_warn_if_button_promised(channel, thread_ts, said_before_scrub, "mono")')
    assert mono_i < mono_j
    # A ContextVar, so parallel dispatches keep separate tallies.
    assert 'contextvars.ContextVar("ea_run_posts"' in BOT_SRC


def test_prompts_no_longer_say_the_button_is_in_the_thread():
    assert "so the buttons land in this thread" not in BOT_SRC
    assert "pins the confirmation buttons to THIS conversation" not in BOT_SRC
    primer = (REPO / "preprocessor" / "resident_context.py").read_text()
    assert "goes to the user's DM" in primer and "never write where the block or its Send button is" in primer
    claude_md = (REPO / "CLAUDE.md").read_text()
    assert "buttons under your reply, or in\nthe user's DM with a pointer here" in claude_md
    # the card or the bot's pointer shows where a card is; the model never says it too
    assert "Never write where the card or\nits Send button is" in claude_md
    assert "say the\nSend button is in the user's DM" not in claude_md


def test_security_posture_unchanged():
    """No new send lever anywhere: the deny list still names every send verb,
    the mediator's GATED set is intact, and nothing in the new code calls a
    send verb."""
    import mail_mediation as M
    assert M.GATED["gmail_client"] == {"send-draft"}
    assert M.GATED["mail_actions"] == {"send-draft"}
    assert {"send-draft", "send-gmail-draft", "schedule-send", "request-confirm",
            "create-event", "update-event", "delete-event"} <= M.GATED["graph_actions"]
    deny = (REPO / "scripts" / "disallowed-tools.txt").read_text()
    for frag in ("graph_actions.py send-draft", "graph_actions.py send-gmail-draft",
                 "gmail_client.py send-draft", "mail_actions.py send-draft",
                 "mcp__claude_ai_Gmail__send_message"):
        assert frag in deny, frag
    new_code = "\n".join(_fn_src(n) for n in (
        "_post_new_draft", "_post_unjournalled_gmail_drafts", "_gmail_drafts_since",
        "_deliver_confirmation", "_post_dm_breadcrumb", "_warn_if_button_promised"))
    assert not re.search(r"send-draft|send-gmail-draft|send_message|send_draft\(", new_code)
    gmail_src = (REPO / "preprocessor" / "gmail_client.py").read_text()
    list_fn = gmail_src[gmail_src.index("def list_drafts("):gmail_src.index("def _journal(")]
    assert ".send(" not in list_fn and "drafts().send" not in list_fn


def test_send_claim_is_atomic_and_one_shot():
    """The double-send guard: build a tiny namespace with the registry
    primitives and the claim helper, then prove the first claim wins and a
    second is refused; a real failure restores the draft; an already-gone
    draft is consumed, not retried."""
    import types
    with tempfile.TemporaryDirectory() as td:
        ns = {
            "json": json, "os": os, "re": re, "time": __import__("time"), "_atomic": _atomic,
            "threading": __import__("threading"),
            "EA_DIR": Path(td), "MAX_CONFIRM_AGE_HOURS": 48,
            "_private_state": lambda name, _d=Path(td): _d / "state" / name,
            "log": types.SimpleNamespace(info=lambda *a, **k: None, debug=lambda *a, **k: None,
                                         warning=lambda *a, **k: None, error=lambda *a, **k: None),
            "app": types.SimpleNamespace(client=types.SimpleNamespace(
                chat_update=lambda **k: None, chat_postMessage=lambda **k: {"ts": "1.1"})),
        }
        start = BOT_SRC.index("# Draft-confirmation registry")
        end = BOT_SRC.index("def _replace_buttons_with_status")
        exec(compile(BOT_SRC[start:end], "bot[block]", "exec"), ns)
        note, claim = ns["_note_draft_confirmation"], ns["_claim_draft_for_send"]
        mark, state = ns["_mark_draft_confirmation"], ns["_draft_confirmation_state"]
        # A Gmail draft's block, recorded with its system.
        note("rID", "DM1", "1.1", "C1", "", email_system="gmail", gmail_email="kit.kowalczyk1@example.com")
        first = claim("rID")
        assert first and first["email_system"] == "gmail" and first["gmail_email"] == "kit.kowalczyk1@example.com"
        assert claim("rID") is None, "a second claim must be refused"
        assert state("rID") == "sending"
        # A genuine failure returns it to live -> claimable again.
        mark("rID", "live")
        assert claim("rID") is not None
        # Consumed is terminal: never claimable.
        mark("rID", "consumed")
        assert claim("rID") is None and state("rID") == "consumed"
        # The missing-draft classifier.
        miss = ns["_send_error_is_missing"]
        assert miss('<HttpError 404 ... "Requested entity was not found.">')
        assert miss(["ErrorItemNotFound"]) and miss("not found")
        assert not miss("Mailbox is over quota") and not miss("")


def test_approve_send_claims_before_spawning():
    h = _fn_src("handle_approve_send")
    assert h.index("_claim_draft_for_send(draft_id)") < h.index("_do_send")
    assert "Already sending" in h and "Already sent" in h
    # The token gate is still exactly the same call, unchanged.
    ex = _fn_src("_execute_send")
    assert 'request-confirm", "--action", "send"' in ex
    # both providers send through the unified verb, which runs each one's own send
    assert '"send-draft", "--provider", "gmail", "--account", gmail_email' in ex
    assert '"send-draft", "--provider", "outlook", "--draft-id", draft_id' in ex
    assert 'f"--confirm-token={token}"' in ex


def test_a_press_s_result_is_on_its_card_and_once_in_the_asking_conversation():
    """The card the owner pressed shows the result. The conversation that
    asked for the card says it once more, with no push; a conversation in
    the DM (where the card is) and a draft with no thread (a briefing card)
    get no second line; with no card the line is the only report."""
    import contextlib
    posts, quiet = [], []

    class FE:
        def post(self, channel=None, thread_ts=None, text=""):
            posts.append((channel, thread_ts, text, bool(quiet)))

        @contextlib.contextmanager
        def quietly(self):
            quiet.append(1)
            try:
                yield
            finally:
                quiet.pop()
    ns = {"FRONTEND": FE()}
    exec(_fn_src("_quietly") + "\n" + _fn_src("_post_result"), ns)
    post = ns["_post_result"]
    post("main", "t1", "dm", "c1", "Sent.")               # asked in Ask Tacitus
    assert posts == [("main", "t1", "Sent.", True)]
    post("dm", "t2", "dm", "c2", "Sent.")                 # asked in Action requests: the card says it
    post("main", None, "dm", "c3", "Sent.")               # a briefing card's draft: no thread
    assert len(posts) == 1
    post("main", "t4", "dm", None, ":x: Send failed.")    # no card: the line is the report
    assert posts[-1] == ("main", "t4", ":x: Send failed.", False)
    for fn in ("_execute_send", "_execute_schedule_send"):
        assert "_post_result(channel, thread_ts, confirm_channel, confirm_msg_ts, msg)" in _fn_src(fn), fn
    assert "_post_result(channel, thread_ts, card_channel, shown, msg)" in _fn_src("_event_says")


OWNER = "emerson.vasquez27@example.edu"
GMAIL_OWNER = "rowan.okafor31@example.com"
POSTED = 1_790_000_000.0             # 2026-09-21 14:13Z
LATER = "2026-09-21T14:20:00Z"       # seven minutes after the card
LATER_RFC = "Mon, 21 Sep 2026 14:20:00 +0000"


def _vanished_ns(confirms: dict, *, states: dict, convs: dict | None = None,
                 threads: dict | None = None, changed: dict | None = None, sent: list | None = None):
    """The router's sweep exec'd from the bot with its reads and effects
    stubbed: `states` is what draft-states answers per id (a missing id is
    a read that failed), `convs` an Outlook conversation's messages and
    `threads` a Gmail thread's messages, each by conversation id. `changed`
    is when draft-states says a draft last changed, `sent` the sent mail a
    listing gives (None: the read fails)."""
    import types
    from datetime import datetime, timezone
    import mail_links
    ns = {"json": json, "re": re, "time": __import__("time"), "datetime": datetime,
          "timezone": timezone, "CHANNEL_ID": "stream:4", "_USER_EMAIL": OWNER,
          "_GMAIL_ACCOUNT": "", "MAX_CONFIRM_AGE_HOURS": 48, "_mail_links": mail_links,
          "_SENT_SEEN_SYSTEMS": ("outlook", "gmail"),
          "log": types.SimpleNamespace(info=lambda *a, **k: None, debug=lambda *a, **k: None,
                                       warning=lambda *a, **k: None)}
    exec(_fn_src("_mail_client_name") + "\n" + _fn_src("_answered_line"), ns)
    src = BOT_SRC[BOT_SRC.index("VANISHED_DRAFT_CHECK_S = "):BOT_SRC.index("def _sweep_late_resident_drafts")]
    exec(compile(src, "bot[vanished]", "exec"), ns)
    exec(_fn_src("_move_draft_row") + "\n" + _fn_src("_card_says"), ns)
    exec(bot_source.defs("_SEND_UNSURE", "_SCHEDULE_UNSURE"), ns)
    rec = {"said": [], "reads": [], "lines": [], "closed": [], "filed": [], "held": [], "moved": [], "sent": [],
           "offered": []}

    def graph_json(*argv, opens="{"):
        rec["reads"].append(argv)
        if argv[0] == "list-mail":
            assert opens == "[" and argv[1:3] == ("--folder", "sentitems") and argv[5:] == ("--top", "100")
            assert argv[3] == "--since"
            return {} if sent is None else [m for m in sent if m["received"] >= argv[4]]
        if argv[0] == "draft-states":
            ids = [argv[i + 1] for i, a in enumerate(argv) if a == "--message-id"]
            return {"states": {d: states[d] for d in ids if d in states},
                    "changed": {d: at for d, at in (changed or {}).items() if d in ids},
                    "errors": {d: "503 Service Unavailable" for d in ids if d not in states}}
        if argv[0] == "get-conversation":
            return {"messages": (convs or {}).get(argv[2], [])}
        raise AssertionError(argv)

    def gmail_json(*argv, opens="{"):
        rec["reads"].append(("gmail",) + argv)
        if argv[0] == "search":
            assert opens == "[" and argv[1] == "--email" and argv[5:] == ("--max-results", "50")
            return {} if sent is None else sent
        assert argv[:2] == ("get-thread", "--email")
        return {"messages": (threads or {}).get(argv[argv.index("--thread-id") + 1], [])}

    class Cards:
        def by_ref(self, channel, ts):
            row = next((v for v in confirms.values() if v["message_ts"] == ts), {})
            return {"actions": {row.get("_action", "approve_send"): {
                "value": {"conversation_id": row.get("_conv", "")}}}}

    def close(ch, th, conv, d, **kw):
        rec["closed"].append((conv, kw["how"], kw["sent_at"]))
        kw["announced"].append("Reply about the review")

    ns.update({
        "_graph_json": graph_json, "_gmail_json": gmail_json, "_CARDS": Cards(),
        # a read of the record is a copy, as one from its file is
        "_load_draft_confirms": lambda: {d: dict(v) for d, v in confirms.items()},
        "_save_draft_confirms": confirms.update, "_draft_confirm_lock": contextlib.nullcontext(),
        "_post_result": lambda *a: rec["said"].append(a),
        "_replace_buttons_with_status": lambda ch, ts, text: rec["lines"].append((ts, text)),
        "_close_ledger_for_draft": close,
        "_note_draft_sent": lambda d, path, text, at: rec["sent"].append((d, path, text, at)),
        "_file_admissions_after_send": lambda conv: rec["filed"].append(conv),
        "_hold_offered_times": lambda conv, **k: rec["held"].append((conv, k)),
        "_offer_invite": lambda *a, **k: rec["offered"].append((a, k)),
        "_with_closed": lambda s, a: s + "".join(f"\n:white_check_mark: Off your list: {d}" for d in a),
        "_card_ref": lambda ch, ts: (ch, ts),
        "FRONTEND": types.SimpleNamespace(file_card=lambda ref: rec["moved"].append(ref) or True),
    })
    return ns, rec


def _live(ts, conv, **extra):
    return {"status": "live", "channel": "DM", "message_ts": ts, "posted_at": POSTED,
            "_conv": conv, **extra}


def test_an_outlook_draft_sent_or_deleted_there_settles_its_card():
    """Sent from Outlook: 'Sent from Outlook.' with the rows it closed on
    the same line, the rows closed as a send with the send's own time,
    admissions filing and offer holds run, and the card filed out of the
    Inbox. Deleted there: 'Deleted in Outlook', also filed, once it has
    been gone past the grace. Still a draft, or a failed read: untouched.
    A card no longer live is never read."""
    confirms = {"dSent": _live("1", "cSent"), "dGone": _live("2", "cGone"),
                "dLive": _live("3", "cLive"), "dDown": _live("4", "cDown"),
                "dDone": dict(_live("5", "cDone"), status="consumed")}
    convs = {"cSent": [{"from": {"address": "nico.dalby65@example.edu"}, "sent": "2026-09-01T00:00:00Z"},
                       {"from": {"address": OWNER}, "sent": LATER, "text": "Thanks, Nico.",
                        "to": ["nico.dalby65@example.edu"], "cc": []}],
             "cGone": [{"from": {"address": "nico.dalby65@example.edu"}, "sent": LATER}]}
    ns, rec = _vanished_ns(confirms, states={"dSent": "gone", "dGone": "gone", "dLive": "draft"},
                           convs=convs)
    t0 = POSTED + 600
    assert ns["_reconcile_vanished_drafts"](force=True, now=t0) == 1
    assert rec["lines"] == [("1", ":incoming_envelope: Sent from Outlook.\n"
                                  ":white_check_mark: Off your list: Reply about the review")]
    assert rec["closed"] == [("cSent", "outlook_send", LATER)]
    assert rec["filed"] == ["cSent"] and [c for c, _k in rec["held"]] == ["cSent"]
    assert rec["moved"] == [("DM", "1")]
    # The send record gets the words that went, against the drafted body.
    assert rec["sent"] == [("dSent", "mail_program", "Thanks, Nico.", LATER)]
    # The settled card goes to the invite offer with its line, the card's
    # To and Subject, and the words that went (invite_offer decides).
    (args, kw), = rec["offered"]
    assert args[:5] == ("DM", "1", rec["lines"][0][1], "dSent", "cSent")
    assert args[5] == {"to": "", "subject": "", "text": "Thanks, Nico."}
    assert kw["email_system"] == "outlook"
    assert confirms["dSent"]["status"] == "consumed" and confirms["dGone"]["status"] == "live"
    assert confirms["dSent"]["sent"] is True and confirms["dSent"]["sent_at"] == LATER, "its own time, not this pass's"
    # The deleted one settles once it has been gone for the grace.
    rec["lines"].clear()
    assert ns["_reconcile_vanished_drafts"](now=t0 + ns["VANISHED_DRAFT_CHECK_S"]) == 0
    assert ns["_reconcile_vanished_drafts"](now=t0 + ns["VANISHED_DELETE_GRACE_S"] + 1) == 1
    assert rec["lines"] == [("2", ":wastebasket: Deleted in Outlook; not sent.")]
    assert rec["closed"] == [("cSent", "outlook_send", LATER)], "a deleted draft closes nothing"
    assert [d for d, *_ in rec["sent"]] == ["dSent"], "a deleted draft is no send"
    assert len(rec["offered"]) == 1, "a deleted draft offers no invite"
    assert confirms["dGone"]["status"] == "consumed"
    # Home's Sent line comes from the draft that went, not the deleted one.
    import home_items
    named = {d: {**confirms[d], "rows": [f"task-{d}"]} for d in ("dSent", "dGone")}
    assert [s["rows"] for s in home_items.sent_of(named, now=t0)] == [["task-dSent"]]
    assert confirms["dLive"]["status"] == confirms["dDown"]["status"] == "live"
    asked = [a for a in rec["reads"] if a[0] == "draft-states"]
    assert all("dDone" not in a for a in asked)


def test_a_send_from_outlook_settles_its_card_within_two_minutes():
    """The check rides the router's own loop: a card inside its click window
    is read every VANISHED_DRAFT_CHECK_S, so a draft sent from Outlook
    settles its card at the first pass after it leaves Drafts, a minute at
    most, and well inside two even when Sent Items trails the send by a
    pass. One draft-states run reads every open card of the account."""
    confirms = {"dA": _live("1", "cA"), "dB": _live("2", "cB"), "dC": _live("3", "cC")}
    states = {"dA": "draft", "dB": "draft", "dC": "draft"}
    convs: dict = {}
    ns, rec = _vanished_ns(confirms, states=states, convs=convs)
    assert ns["VANISHED_DRAFT_CHECK_S"] <= 60
    t = POSTED
    ns["_reconcile_vanished_drafts"](now=t)
    assert [a[0] for a in rec["reads"]] == ["draft-states"], "one read for three open cards"
    sent_at = t + 10                                  # he sends dB from Outlook
    states["dB"] = "gone"
    settled_at = None
    while settled_at is None and t < sent_at + 600:
        t += 5                                        # ROUTER_POLL_S
        if t >= sent_at + 70:                         # Sent Items trails the send by a pass
            convs["cB"] = [{"from": {"address": OWNER}, "sent": "2026-09-21T14:13:30Z", "text": "Yes."}]
        if ns["_reconcile_vanished_drafts"](now=t):
            settled_at = t
    assert settled_at is not None and settled_at - sent_at <= 120
    assert rec["lines"] == [("2", ":incoming_envelope: Sent from Outlook.\n"
                                  ":white_check_mark: Off your list: Reply about the review")]
    passes = [a for a in rec["reads"] if a[0] == "draft-states"]
    assert len(passes) <= 3, "a pass a minute, not one per router tick"


def test_a_row_past_its_click_window_is_read_on_the_slow_cadence():
    """A row still recorded live after its card's 48 hours is read every
    VANISHED_STALE_CHECK_S, not every minute."""
    old = dict(_live("1", "cOld"), posted_at=POSTED - 3 * 86400)
    ns, rec = _vanished_ns({"dOld": old}, states={"dOld": "draft"})
    t = POSTED
    ns["_reconcile_vanished_drafts"](now=t)
    ns["_reconcile_vanished_drafts"](now=t + ns["VANISHED_DRAFT_CHECK_S"])
    assert len([a for a in rec["reads"] if a[0] == "draft-states"]) == 1
    ns["_reconcile_vanished_drafts"](now=t + ns["VANISHED_STALE_CHECK_S"])
    assert len([a for a in rec["reads"] if a[0] == "draft-states"]) == 2


def test_a_gmail_draft_sent_or_deleted_there_settles_its_card():
    """The same seam serves Gmail: the draft read by its account, the thread
    for a message carrying SENT after the card. Its rows close as a send
    from Gmail, its offered times are held from the sent text, and no
    Outlook filing runs."""
    confirms = {"r1111111": _live("1", "tSent", email_system="gmail", gmail_email=GMAIL_OWNER),
                "r2222222": _live("2", "tGone", email_system="gmail", gmail_email=GMAIL_OWNER),
                "r3333333": _live("3", "tNoAcct", email_system="gmail")}
    threads = {"tSent": [{"label_ids": ["INBOX"], "date": "Sun, 20 Sep 2026 09:00:00 +0000", "body": "Hi"},
                         {"label_ids": ["SENT"], "date": LATER_RFC, "to": "kit@example.org", "cc": "",
                          "body": "Tuesday at 10 works.\n\nOn Sun, Sep 20, 2026 Kit wrote:\n> Hi\n"}],
               "tGone": [{"label_ids": ["SENT"], "date": "Sun, 20 Sep 2026 09:00:00 +0000", "body": "x"}]}
    ns, rec = _vanished_ns(confirms, states={"r1111111": "gone", "r2222222": "gone", "r3333333": "gone"},
                           threads=threads)
    t0 = POSTED + 600
    assert ns["_reconcile_vanished_drafts"](force=True, now=t0) == 1
    assert rec["lines"] == [("1", ":incoming_envelope: Sent from Gmail.\n"
                                  ":white_check_mark: Off your list: Reply about the review")]
    assert rec["closed"] == [("tSent", "gmail_send", LATER)]
    assert rec["filed"] == []
    (conv, kw), = rec["held"]
    assert conv == "tSent" and kw["body"].strip() == "Tuesday at 10 works." and kw["recipients"] == "kit@example.org"
    asked = [a for a in rec["reads"] if a[0] == "draft-states"]
    assert asked == [("draft-states", "--email", GMAIL_OWNER, "--message-id", "r1111111",
                      "--message-id", "r2222222")], "no account, no read"
    assert ns["_reconcile_vanished_drafts"](force=True, now=t0 + ns["VANISHED_DELETE_GRACE_S"] + 1) == 1
    assert rec["lines"][-1] == ("2", ":wastebasket: Deleted in Gmail; not sent.")


def _unclear(ts, conv, at=POSTED, **extra):
    """The row after a press that began at `at` and got no clear answer."""
    return _live(ts, conv, **{"status": "retired", "status_at": at, "unsure": True, "unsure_at": at,
                              "ea_channel": "main", "thread_ts": f"t{ts}", **extra})


def test_a_draft_that_left_after_a_send_with_no_answer_is_not_called_unsent():
    """The check looks for the mail of an unclear send: found, the card and
    the conversation say "Sent." and the rows close. Not found, the card
    says that it may have gone out, no row closes, Home does not say that
    it was sent, and the mail is not looked for again."""
    import home_items
    gmail = {"email_system": "gmail", "gmail_email": GMAIL_OWNER}
    confirms = {"dA": _unclear("1", "cA"), "dC": _unclear("3", "cC"),
                "r1": _unclear("2", "tB", **gmail), "r2": _unclear("4", "tD", **gmail)}
    convs = {"cC": [{"from": {"address": OWNER}, "sent": LATER, "text": "Yes.", "to": [], "cc": []}]}
    threads = {"tD": [{"label_ids": ["SENT"], "date": LATER_RFC, "to": "", "cc": "", "body": "Yes."}]}
    ns, rec = _vanished_ns(confirms, states=dict.fromkeys(confirms, "gone"), convs=convs,
                           threads=threads)
    unclear, grace = ns["_SEND_UNSURE"], ns["VANISHED_DELETE_GRACE_S"]

    def check(at):
        return ns["_reconcile_vanished_drafts"](force=True, now=at)
    t0 = POSTED + 600
    assert check(t0) == 2
    assert sorted((ts, text.split("\n")[0]) for ts, text in rec["lines"]) == [
        ("3", ":white_check_mark: Sent."), ("4", ":white_check_mark: Sent.")]
    assert [(d, path) for d, path, *_ in rec["sent"]] == [("dC", "button"), ("r2", "button")]
    assert sorted(c for c, *_ in rec["closed"]) == ["cC", "tD"]
    assert rec["said"][0][:4] == ("main", "t3", "DM", "3")
    assert rec["said"][0][4].startswith(":white_check_mark: Sent.")
    rec["lines"].clear(), rec["closed"].clear(), rec["moved"].clear()
    assert check(t0 + grace + 1) == 2
    assert sorted(rec["lines"]) == [("1", unclear), ("2", unclear)]
    assert rec["closed"] == rec["moved"] == [] and len(rec["sent"]) == len(rec["said"]) == 2
    assert {confirms[d]["status"] for d in ("dA", "r1")} == {"retired"}
    assert all(confirms[d]["sent"] is True for d in ("dC", "r2")), "found in Sent: Home says so"
    assert home_items.sent_of({d: confirms[d] for d in ("dA", "r1")}, now=POSTED) == []
    rec["reads"].clear()
    assert check(t0 + 3 * grace) == 0 and rec["reads"] == [], "a settled row is not read again"


def test_the_mail_of_an_unclear_send_is_looked_for_since_its_press():
    """Another mail of the owner's in the conversation, sent between the
    card and the press, is not it. A mail sent before a newer card of the
    same draft went up is."""
    def mail(minute):
        return [{"from": {"address": OWNER}, "sent": f"2026-09-21T14:{minute:02d}:00Z", "text": "Yes."}]
    card = datetime.fromtimestamp(POSTED, timezone.utc)
    assert (card.hour, card.minute) == (14, 13)
    press = POSTED + 600                                       # 14:23
    confirms = {"dOther": _unclear("1", "cOther", at=press),
                "dNewer": _unclear("2", "cNewer", at=press, status="live", posted_at=press + 900)}
    ns, rec = _vanished_ns(confirms, states=dict.fromkeys(confirms, "gone"),
                           convs={"cOther": mail(20), "cNewer": mail(24)})
    assert ns["_reconcile_vanished_drafts"](force=True, now=press + 1200) == 1
    assert [d for d, *_ in rec["sent"]] == ["dNewer"] and [c for c, *_ in rec["closed"]] == ["cNewer"]
    assert rec["held"][0][1]["since"] == press
    assert confirms["dOther"]["status"] == "retired"


def test_a_press_that_was_cut_off_says_that_its_result_is_not_known():
    """The bot stopped while it sent: no result ever comes. A press that
    may still run is left alone."""
    press = POSTED + 600
    row = {"status": "sending", "status_at": press, "ea_channel": "main"}
    confirms = {"dSent": _live("1", "cSent", thread_ts="t1", **row),
                "dLater": _live("2", "cLater", thread_ts="t2", _action="approve_schedule_send", **row)}
    convs = {c: [{"from": {"address": OWNER}, "sent": "2026-09-21T14:23:30Z", "text": "Yes."}]
             for c in ("cSent", "cLater")}
    ns, rec = _vanished_ns(confirms, states=dict.fromkeys(confirms, "gone"), convs=convs)

    def check(at):
        return ns["_reconcile_vanished_drafts"](force=True, now=at)
    lost = press + ns["PRESS_LOST_S"]
    assert check(lost - 1) == 0 and rec["lines"] == rec["reads"] == []
    assert check(lost) == 0
    unsure, cut_off = ns["_SEND_UNSURE"], ns["_SCHEDULE_UNSURE"]
    assert rec["lines"] == [("1", unsure), ("2", cut_off)]
    assert [a[:4] for a in rec["said"]] == [("main", "t1", "DM", "1"), ("main", "t2", "DM", "2")]
    assert [a[4] for a in rec["said"]] == [unsure, cut_off]
    # The send is then looked for, since its press; a schedule sent nothing.
    assert check(lost + 60) == 1
    assert [d for d, *_ in rec["sent"]] == ["dSent"] and confirms["dSent"]["status"] == "consumed"
    assert confirms["dLater"]["status"] == "retired" and "unsure" not in confirms["dLater"]


def test_a_delete_that_was_cut_off_gives_the_draft_back():
    """The bot stopped during No reply needed: Send works again, and a draft
    that did go is then found gone. A delete that may still run is left alone."""
    at = POSTED + 600
    confirms = {"dA": _live("1", "cA", status="deleting", was="live", status_at=at),
                "dB": _live("", "cB", status="deleting", was="retired", status_at=at)}
    ns, rec = _vanished_ns(confirms, states=dict.fromkeys(confirms, "draft"))
    lost = at + ns["PRESS_LOST_S"]
    ns["_reconcile_vanished_drafts"](force=True, now=lost - 1)
    assert {r["status"] for r in confirms.values()} == {"deleting"} and rec["reads"] == []
    ns["_reconcile_vanished_drafts"](force=True, now=lost)
    assert (confirms["dA"]["status"], confirms["dB"]["status"]) == ("live", "retired")
    ns["_reconcile_vanished_drafts"](force=True, now=lost + 60)
    assert "dA" in rec["reads"][0] and "dB" not in rec["reads"][0] and rec["lines"] == []


def test_the_mail_of_an_unclear_send_is_not_looked_for_after_cancel_or_a_day():
    confirms = {"dCancelled": _unclear("1", "c1", unsure="closed"), "dOld": _unclear("2", "c2")}
    ns, rec = _vanished_ns(confirms, states=dict.fromkeys(confirms, "gone"))
    assert ns["_reconcile_vanished_drafts"](force=True, now=POSTED + ns["UNSURE_LOOK_S"] + 1) == 0
    assert rec["reads"] == rec["lines"] == []
    ns["_reconcile_vanished_drafts"](force=True, now=POSTED + 600)
    assert "dOld" in rec["reads"][0] and "dCancelled" not in rec["reads"][0]


def test_a_press_that_ends_unclear_during_the_reads_is_judged_by_the_next_pass():
    """What the pass found was for the card as it was: it settles nothing
    with the words of a send from the mail program."""
    confirms = {"dSent": _live("1", "cSent", ea_channel="main", thread_ts="t1")}
    press = POSTED + 420
    convs = {"cSent": [{"from": {"address": OWNER}, "sent": LATER, "text": "Yes."}]}
    ns, rec = _vanished_ns(confirms, states={"dSent": "gone"}, convs=convs)
    real = ns["_draft_states"]

    def states_then_press(drafts):
        confirms["dSent"].update(_unclear("1", "cSent", at=press))
        return real(drafts)
    ns["_draft_states"] = states_then_press
    assert ns["_reconcile_vanished_drafts"](force=True, now=POSTED + 600) == 0
    assert rec["lines"] == rec["closed"] == rec["sent"] == []
    ns["_draft_states"] = real
    assert ns["_reconcile_vanished_drafts"](force=True, now=POSTED + 660) == 1
    assert rec["lines"][0][1].startswith(":white_check_mark: Sent.") and rec["sent"][0][1] == "button"
    assert len(rec["said"]) == 1


def test_a_send_click_in_the_same_moment_keeps_its_card():
    """The pass claims the row before it acts: a row a Send click moved to
    sending since the read is left to that click."""
    confirms = {"dSent": _live("1", "cSent")}
    convs = {"cSent": [{"from": {"address": OWNER}, "sent": LATER, "text": "Yes."}]}
    ns, rec = _vanished_ns(confirms, states={"dSent": "gone"}, convs=convs)
    real = ns["_draft_states"]

    def states_then_click(drafts):
        got = real(drafts)
        confirms["dSent"]["status"] = "sending"
        return got
    ns["_draft_states"] = states_then_click
    assert ns["_reconcile_vanished_drafts"](force=True, now=POSTED + 600) == 0
    assert rec["lines"] == [] and rec["closed"] == []


KIT, PAT = "kit.lowell44@example.org", "pat.ibarra52@example.org"
MADE = "2026-09-21T14:12:00Z"        # the draft, a minute before its card


def _waits(ts="1", conv="cX", **extra):
    """A live card whose draft is still in Drafts."""
    return _live(ts, conv, summary={"To": KIT, "Subject": "RE: The review"}, **extra)


def _his(conv="cX", **extra):
    """His own mail in the thread, as list-mail gives a sent one."""
    return {"conversation_id": conv, "subject": "RE: The review", "from": OWNER, "to": [KIT.upper()],
            "cc": [], "received": LATER, "sent_copy": True, "is_draft": False, **extra}


def test_his_own_answer_in_the_thread_closes_the_card_and_leaves_the_draft():
    """He answered in Outlook and the draft stayed in Drafts: the card says
    so and is filed, nothing is recorded as sent, no row closes on the
    draft's account, and one listing of sent mail serves every open card."""
    confirms = {"dA": _waits(), "dB": _waits("2", "cB"), "dC": _waits("3", "")}
    ns, rec = _vanished_ns(confirms, states=dict.fromkeys(confirms, "draft"),
                           changed=dict.fromkeys(confirms, MADE), sent=[_his()])
    assert ns["_reconcile_vanished_drafts"](force=True, now=POSTED + 600) == 1
    assert rec["lines"] == [("1", ":incoming_envelope: You answered this in Outlook. "
                                  "The draft is still in your Drafts.")]
    assert rec["moved"] == [("DM", "1")]
    assert confirms["dA"]["status"] == "retired" and confirms["dA"]["answered"] is True
    assert "sent" not in confirms["dA"], "a later revision posts a new card, and nothing reads as sent"
    assert confirms["dB"]["status"] == confirms["dC"]["status"] == "live"
    assert rec["sent"] == rec["closed"] == rec["held"] == rec["filed"] == rec["offered"] == rec["said"] == []
    assert [a[0] for a in rec["reads"]] == ["draft-states", "list-mail", "draft-states"], "no thread is read"
    assert rec["reads"][2][1:] == ("--message-id", "dA"), "the matched draft once more, before its card closes"
    import draft_outcomes
    import home_items
    assert home_items.sent_of(confirms, now=POSTED + 600) == [
        {"rows": [], "conv": "cX", "at": POSTED + 400}], "Home: answered, and no draft sent"
    assert draft_outcomes.line_kind(rec["lines"][0][1]) == "handled"
    assert ns["_reconcile_vanished_drafts"](force=True, now=POSTED + 900) == 0 and len(rec["lines"]) == 1


def test_his_own_answer_in_gmail_closes_the_card():
    confirms = {"r1111111": _waits(conv="tX", email_system="gmail", gmail_email=GMAIL_OWNER)}
    confirms["r1111111"]["summary"]["To"] = f'"Lowell, Kit" <{KIT}>'
    ns, rec = _vanished_ns(confirms, states={"r1111111": "draft"}, changed={"r1111111": MADE},
                           sent=[{"thread_id": "tX", "subject": "Re: The review", "from": GMAIL_OWNER,
                                  "to": f"Pat <{PAT}>", "cc": f"Kit <{KIT}>", "date": LATER_RFC,
                                  "sent_copy": True}])
    assert ns["_reconcile_vanished_drafts"](force=True, now=POSTED + 600) == 1
    assert rec["lines"] == [("1", ":incoming_envelope: You answered this in Gmail. "
                                  "The draft is still in your Drafts.")]
    assert rec["reads"][1] == ("gmail", "search", "--email", GMAIL_OWNER, "--query",
                               f"in:sent after:{int(POSTED)} {{to:{KIT} cc:{KIT}}}", "--max-results", "50")
    assert rec["sent"] == []


def test_a_gmail_automatic_reply_with_a_plain_subject_is_no_answer():
    confirms = {"r1111111": _waits(conv="tX", email_system="gmail", gmail_email=GMAIL_OWNER)}
    mail = {"thread_id": "tX", "subject": "Re: The review", "from": GMAIL_OWNER, "to": KIT, "cc": "",
            "date": LATER_RFC, "sent_copy": True, "automatic": True}
    ns, rec = _vanished_ns(confirms, states={"r1111111": "draft"}, changed={"r1111111": MADE}, sent=[mail])
    assert ns["_reconcile_vanished_drafts"](force=True, now=POSTED + 600) == 0
    mail["automatic"] = False
    assert ns["_reconcile_vanished_drafts"](force=True, now=POSTED + 900) == 1


def test_the_owners_own_address_on_the_draft_is_no_one_to_answer():
    confirms = {"dA": _waits()}
    confirms["dA"]["summary"]["To"] = f"{KIT}, {OWNER.upper()}"
    ns, rec = _vanished_ns(confirms, states={"dA": "draft"}, changed={"dA": MADE}, sent=[_his()])
    assert ns["_reconcile_vanished_drafts"](force=True, now=POSTED + 600) == 1


def test_the_listing_goes_back_to_the_oldest_open_card():
    """The answer to the older card came before the newer card went up."""
    confirms = {"dOld": _waits(), "dNew": _waits("2", "cB", posted_at=POSTED + 3600)}
    ns, rec = _vanished_ns(confirms, states=dict.fromkeys(confirms, "draft"),
                           changed=dict.fromkeys(confirms, MADE), sent=[_his()])
    assert ns["_reconcile_vanished_drafts"](force=True, now=POSTED + 4000) == 1
    assert (confirms["dOld"]["status"], confirms["dNew"]["status"]) == ("retired", "live")


def test_a_draft_sent_or_changed_while_the_sent_mail_is_read_keeps_its_card():
    """The listing takes seconds. A draft he sends in them is the next
    pass's own Sent from Outlook; one that was revised, or whose card was
    drawn again, is a newer draft than his answer."""
    for then in ({"states": "gone"}, {"changed": "2026-09-21T14:21:00Z"}, {"states": None}, {"fingerprint": "f2"}):
        confirms, states, changed = {"dA": _waits(fingerprint="f1")}, {"dA": "draft"}, {"dA": MADE}
        ns, rec = _vanished_ns(confirms, states=states, changed=changed, sent=[_his()])
        real = ns["_sent_listing"]

        def listing_then(*a):
            got = real(*a)
            if "states" in then:
                states.update(dA=then["states"]) if then["states"] else states.clear()
            if "changed" in then:
                changed["dA"] = then["changed"]
            if "fingerprint" in then:
                confirms["dA"]["fingerprint"] = then["fingerprint"]
            return got
        ns["_sent_listing"] = listing_then
        assert ns["_reconcile_vanished_drafts"](force=True, now=POSTED + 600) == 0, then
        assert confirms["dA"]["status"] == "live" and rec["lines"] == rec["moved"] == [], then


def test_a_reply_that_went_out_from_another_draft_is_not_called_his_answer(monkeypatch):
    """Another draft of the thread went out by its own Send card or from
    the send queue: the mail may be that one, so the words name nobody."""
    from preprocessor import scheduled_sends
    monkeypatch.setattr(scheduled_sends, "where_it_stands", lambda d: ("sent" if d == "dQueued" else "", ""))
    gone = {"status": "consumed", "status_at": POSTED + 390}
    neutral = "A reply already went out in this thread. The draft is still in your Drafts."
    his = "You answered this in Outlook. The draft is still in your Drafts."
    for other, row, said in (("dOther", {**gone, "sent": True}, neutral), ("dQueued", gone, neutral),
                             ("dOther", gone, his),                                    # deleted
                             ("dOther", {**gone, "sent": True, "_conv": "cB"}, his),   # another thread
                             ("dOther", {**gone, "sent": True, "status_at": POSTED - 9}, his)):
        confirms = {"dA": _waits(), other: {**_live("2", "cX"), **row}}
        ns, rec = _vanished_ns(confirms, states={"dA": "draft"}, changed={"dA": MADE}, sent=[_his()])
        assert ns["_reconcile_vanished_drafts"](force=True, now=POSTED + 600) == 1
        assert rec["lines"] == [("1", f":incoming_envelope: {said}")], (other, row)
        import draft_outcomes
        assert draft_outcomes.line_kind(rec["lines"][0][1]) == "handled"


def test_mail_that_is_no_answer_to_the_same_people_leaves_the_card():
    """Sent before the card or before the draft's last change, to somebody
    else, in another thread, a forward, an automatic reply, a meeting
    response, a mail the mailbox does not show as sent, a failed read, a
    draft with no time or a To line with no address: nothing changes."""
    def left(*mails, changed=MADE, to=KIT, **row):
        confirms = {"dA": _waits(**row)}
        confirms["dA"]["summary"]["To"] = to
        before = dict(confirms["dA"])
        ns, rec = _vanished_ns(confirms, states={"dA": "draft"}, sent=None if mails == (None,) else list(mails),
                               changed={"dA": changed} if changed else {})
        assert ns["_reconcile_vanished_drafts"](force=True, now=POSTED + 600) == 0
        return confirms["dA"] == before and rec["lines"] == rec["moved"] == []
    assert left(_his(received="2026-09-21T14:13:00Z")), "before the card"
    assert left(_his(), changed="2026-09-21T14:21:00Z"), "before the last revision"
    assert left(_his(to=[PAT])) and left(_his(), to=f"{KIT}, {PAT}"), "not everyone on the draft"
    assert left(_his("cOther"))
    assert left(_his(subject="Fwd: The review")) and left(_his(subject="Automatic reply: The review"))
    assert left(_his(subject="Accepted: The review"))
    assert left(_his(sent_copy=False)) and left(_his(is_draft=True))
    assert left(None), "a read that fails"
    assert left(_his(), changed="") and left(_his(), to="Kit Lowell") and left(_his(), to="")
    assert left(_his(), unsure=True), "its last send may have gone out: its own words stay"


def test_a_press_under_way_wins_over_his_own_answer():
    confirms = {"dA": _waits()}
    ns, rec = _vanished_ns(confirms, states={"dA": "draft"}, changed={"dA": MADE}, sent=[_his()])
    real = ns["_draft_states"]

    def states_then_click(drafts):
        got = real(drafts)
        confirms["dA"].update(status="sending", status_at=POSTED + 600)
        return got
    ns["_draft_states"] = states_then_click
    assert ns["_reconcile_vanished_drafts"](force=True, now=POSTED + 600) == 0
    assert confirms["dA"]["status"] == "sending" and rec["lines"] == rec["moved"] == []


def test_sent_mail_is_listed_every_five_minutes_and_only_for_a_card_in_its_window():
    confirms = {"dA": _waits(), "dOld": dict(_waits("2", "cOld"), posted_at=POSTED - 3 * 86400)}
    ns, rec = _vanished_ns(confirms, states=dict.fromkeys(confirms, "draft"),
                           changed=dict.fromkeys(confirms, MADE), sent=[_his("cOld")])
    for minute in range(10):
        ns["_reconcile_vanished_drafts"](now=POSTED + 60 * minute)
    assert len([a for a in rec["reads"] if a[0] == "list-mail"]) == 2
    assert confirms["dOld"]["status"] == "live"


def test_sent_mail_is_listed_every_five_minutes_when_the_loop_runs_unevenly():
    """The bot's loop sleeps five seconds and then reads for a few: the
    minute's pass and the five minutes' pass never fall due together."""
    confirms = {"dA": _waits()}
    ns, rec = _vanished_ns(confirms, states={"dA": "draft"}, changed={"dA": MADE}, sent=[])
    t = POSTED
    while t < POSTED + 3600:
        before = len(rec["reads"])
        ns["_reconcile_vanished_drafts"](now=t)
        t += 5.7 + 2 * (len(rec["reads"]) - before)
    assert 11 <= len([a for a in rec["reads"] if a[0] == "list-mail"]) <= 13


def test_a_row_moves_only_while_it_is_as_the_pass_read_it():
    ns, _rec = _vanished_ns({}, states={})
    data = {"d1": {"status": "live", "status_at": 1.0}, "d2": {"status": "sending", "status_at": 2.0}}
    ns["_load_draft_confirms"] = lambda: data
    move, seen = ns["_move_draft_row"], {k: dict(v) for k, v in data.items()}
    assert move("d1", seen["d1"], 9.0, status="consumed") is True
    assert data["d1"] == {"status": "consumed", "status_at": 9.0}
    assert move("d1", seen["d1"], 9.0, status="consumed") is False
    data["d2"]["status_at"] = 3.0           # another press since the read
    assert move("d2", seen["d2"], 9.0, status="consumed") is False and data["d2"]["status"] == "sending"
    assert move("", {}, 9.0) is move("dNone", {}, 9.0) is False


def test_a_draft_outcome_names_its_closed_rows_once():
    """Each draft outcome closes its rows first and names them on its one
    status line; none posts an 'Off your list' line per row in the thread."""
    for fn in ("_execute_send", "handle_sent_myself", "handle_draft_handled",
               "_reconcile_vanished_drafts"):
        body = _fn_src(fn)
        i_close = body.index("_close_ledger_for_draft(")
        assert "announced=closed" in body[i_close:i_close + 300], fn
        assert "_with_closed(" in body[i_close:], fn
    row = _fn_src("_close_ledger_row")
    i = row.index("if announced is not None:")
    assert row.index("return", i) < row.index("Off your list"), "a collected row posts nothing"
    ns = {"_card_short": lambda label, v: str(v)}
    exec(_fn_src("_with_closed"), ns)
    assert ns["_with_closed"]("Sent.", []) == "Sent."
    assert ns["_with_closed"]("Sent.", ["A", "B"]) == ("Sent.\n:white_check_mark: Off your list: A"
                                                        "\n:white_check_mark: Off your list: B")


def test_a_send_files_an_applicant_conversation():
    ex = _fn_src("_execute_send")
    ok = ex[ex.index('if send_data.get("status") == "sent":'):]
    assert ok.index("_close_ledger_for_draft(") < ok.index("_file_admissions_after_send(conversation_id)")
    assert 'if email_system != "gmail":' in ok
    assert "_file_admissions_after_send(conversation_id)" in _fn_src("handle_sent_myself")
    f = _fn_src("_file_admissions_after_send")
    assert '"admissions_filter.py"' in f and '"file-conversation"' in f
    assert "_reconcile_vanished_drafts()" in BOT_SRC


@contextlib.contextmanager
def _registry():
    """The bot's registry functions on a scratch confirmations file, the
    card stubbed at its boundary: (their namespace, the cards' new lines)."""
    import types
    with tempfile.TemporaryDirectory() as td:
        updates = []
        ns = {
            "json": json, "os": os, "re": re, "time": __import__("time"), "_atomic": _atomic,
            "threading": __import__("threading"),
            "EA_DIR": Path(td), "MAX_CONFIRM_AGE_HOURS": 48,
            "_private_state": lambda name, _d=Path(td): _d / "state" / name,
            "log": types.SimpleNamespace(info=lambda *a, **k: None, debug=lambda *a, **k: None,
                                         warning=lambda *a, **k: None, error=lambda *a, **k: None),
        }
        start = BOT_SRC.index("# Draft-confirmation registry")
        end = BOT_SRC.index("def _replace_buttons_with_status")
        exec(compile(BOT_SRC[start:end], "bot[block]", "exec"), ns)
        # the status replacer, stubbed at the boundary
        def _replace(channel, ts, text):
            updates.append((channel, ts, text)); ns["_retire_confirmation_message"](channel, ts)
        ns["_replace_buttons_with_status"] = _replace
        yield ns, updates


def test_only_a_draft_marked_as_sent_reads_as_sent_on_home():
    """The real registry: a send marks its row and Home reads it; a later
    mark without `sent`, a scheduled draft and one that was deleted because
    it was rewritten are finished and give no "Sent" line."""
    import home_items
    with _registry() as (ns, _updates):
        ns["_owner_draft_rows"] = lambda d: [f"task-{d}"]
        note, mark, load = (ns[f] for f in ("_note_draft_confirmation", "_mark_draft_confirmation",
                                            "_load_draft_confirms"))

        def on_home():
            return home_items.sent_of(load())
        for d in ("dSent", "dLater", "dRewritten"):
            note(d, "DM1", f"1.{d}", "C1", "")
        assert on_home() == []
        mark("dSent", "consumed", sent=True)
        mark("dLater", "consumed")
        assert ns["_retire_deleted_drafts"](["dRewritten"], "test") == 1
        assert {e["status"] for e in load().values()} == {"consumed"}
        (line,) = on_home()
        assert line["rows"] == ["task-dSent"] and line["at"] == load()["dSent"]["status_at"]
        went = int(line["at"]) - 3600                       # the mail's own time, found an hour later
        mark("dSent", "consumed", sent=True, sent_at=datetime.fromtimestamp(went, timezone.utc).isoformat())
        assert on_home() == [{"rows": ["task-dSent"], "at": went}]
        mark("dSent", "consumed", sent=True)
        assert on_home()[0]["at"] > went, "the time of an earlier mark does not stay"
        mark("dSent", "consumed")
        assert on_home() == [] and "sent" not in load()["dSent"]


def test_a_deleted_draft_retires_its_live_block():
    """A rewrite that deletes a draft after its block was posted must not
    leave a live Send button (it can only 404). The block becomes a status
    line and the id is finished."""
    with _registry() as (ns, updates):
        note, retire, state = ns["_note_draft_confirmation"], ns["_retire_deleted_drafts"], ns["_draft_confirmation_state"]
        note("rA", "DM1", "1.1", "C1", "", email_system="gmail", gmail_email="kit.kowalczyk1@example.com")
        note("rB", "DM1", "1.2", "C1", "", email_system="gmail", gmail_email="kit.kowalczyk1@example.com")
        assert retire(["rA"], "test") == 1
        assert state("rA") == "consumed" and state("rB") == "live"
        assert updates[-1][:2] == ("DM1", "1.1") and "deleted" in updates[-1][2]
        assert retire(["rB", "rNOPE"], "test") == 1
        assert state("rB") == "consumed"
        assert [u[:2] for u in updates] == [("DM1", "1.1"), ("DM1", "1.2")]
        assert retire(["rA"], "test") == 0, "idempotent"


def test_deleted_records_are_handled_in_both_lanes_and_the_sweep():
    assert '_retire_deleted_drafts(net["deleted"], label)' in _fn_src("_surface_run_drafts")
    assert '_retire_deleted_drafts(net["deleted"], "resident")' in _fn_src("_resident_post_run_detection")
    sweep = _fn_src("_sweep_late_resident_drafts")
    assert 'ev.get("action") == "deleted"' in sweep and '_retire_deleted_drafts([ev.get("draft_id") or ""], "sweep")' in sweep


def test_a_journal_prune_never_replays_settled_drafts():
    """The journal prunes itself to its newest half while the bot runs, and
    the sweep's offset then points past its end. read_records started over
    at 0 and every surviving cron or unlabelled draft, settled weeks ago,
    got a Send block and a preflight 404 at the channel root. The sweep now
    reads a shrunk journal by time: records from after its last pass still
    get their button, an orphan inside its grace still gets one later, and
    history stays history."""
    import collections
    import types
    from datetime import datetime, timedelta, timezone
    clock = [datetime.now(timezone.utc).timestamp()]
    posted, retired = [], []
    ns = {
        "time": types.SimpleNamespace(time=lambda: clock[0]),
        "datetime": datetime, "timezone": timezone, "re": re,
        "_RECENT_RESIDENT_COMPLETIONS": collections.deque(maxlen=12),
        "LATE_DRAFT_WINDOW_S": 900, "ORPHAN_DRAFT_GRACE_S": 300,
        "_SWEEP_JOURNAL_START": [], "_SWEEP_LAST_PASS": [], "_LATE_DRAFTS_SEEN": set(),
        "_resident_dispatch_live": lambda: False, "_load_draft_confirms": dict,
        "_retire_deleted_drafts": lambda ids, label: retired.extend(ids),
        "_anchor_owns": lambda c, ts: False,
        "_post_new_draft": lambda ch, tts, did, system, acct: posted.append((ch, did)) or True,
        "log": types.SimpleNamespace(info=lambda *a: None, warning=lambda *a: None),
        "CHANNEL_ID": "EA",
    }
    exec(_fn_src("_sweep_late_resident_drafts"), ns)
    sweep = ns["_sweep_late_resident_drafts"]
    pkg = types.ModuleType("preprocessor")
    pkg.draft_events = de
    pkg.resident_bridge = types.SimpleNamespace(inflight_busy=lambda: False)
    saved_pkg = sys.modules.get("preprocessor")
    saved_run = os.environ.pop(de.RUN_ID_ENV, None)
    sys.modules["preprocessor"] = pkg
    try:
        with tempfile.TemporaryDirectory() as td:
            de.JOURNAL = Path(td) / "draft-events.jsonl"
            old = (datetime.now(timezone.utc) - timedelta(days=9)).strftime("%Y-%m-%dT%H:%M:%SZ")
            lines = []
            for i in range(40):
                run = f"cron-morning-briefing-{i}" if i % 3 else ""
                action = "deleted" if i % 7 == 0 else "created"
                lines.append(json.dumps({"ts": old, "action": action, "draft_id": f"AAMkOLD{i}=",
                                         "verb": "create-reply", "run_id": run}))
            de.JOURNAL.write_text("\n".join(lines) + "\n")
            assert sweep() == 0, "the first pass only sets the baseline"
            clock[0] += 5
            os.environ[de.RUN_ID_ENV] = "cron-morning-briefing-today"
            de.record("created", "AAMkFRESH=", verb="create-reply")
            del os.environ[de.RUN_ID_ENV]
            de.record("created", "AAMkORPHAN=", verb="create-draft")
            before = de.offset()
            de._prune()
            assert de.offset() < before and de.offset() < ns["_SWEEP_JOURNAL_START"][0]
            clock[0] += 5
            assert sweep() == 1
            assert posted == [("EA", "AAMkFRESH=")], "the fresh cron draft only, no history"
            assert retired == [], "a settled delete is not retired again"
            assert ns["_SWEEP_JOURNAL_START"][0] <= de.offset()
            clock[0] += 400
            assert sweep() == 1 and posted[-1] == ("EA", "AAMkORPHAN="), \
                "an orphan inside its grace at the prune still gets its block"
            assert sweep() == 0 and len(posted) == 2
            de.record("created", "AAMkNEXT=", verb="create-draft")
            clock[0] += 400
            assert sweep() == 1 and posted[-1] == ("EA", "AAMkNEXT=")
    finally:
        if saved_pkg is None:
            sys.modules.pop("preprocessor", None)
        else:
            sys.modules["preprocessor"] = saved_pkg
        os.environ.pop(de.RUN_ID_ENV, None)
        if saved_run is not None:
            os.environ[de.RUN_ID_ENV] = saved_run



def test_dm_pointer_never_unfurls_the_block_it_points_at():
    """The breadcrumb links to the :lock: block in the DM. Slack unfurls a
    message permalink as a copy of that message, buttons included and
    clickable; a click on the copy edits the breadcrumb and can consume the
    staged payload while the real block stays live. The pointer posts with
    unfurls off, and the click handlers resolve an unfurl click back to the
    message it shows."""
    crumb = _fn_src("_post_dm_breadcrumb")
    assert "unfurl=False" in crumb
    # the Slack frontend resolves an unfurl click to the card it shows
    # (tests/test_slack_frontend.py::test_resolve_card_unfurl_redirect)
    assert "return ev.card" in _fn_src("_clicked_card")
    # nothing reads the clicked container message directly: every handler
    # reads ev.card, which the Slack frontend resolves through the unfurl
    assert 'body["message"]["ts"]' not in BOT_SRC, "a handler still reads the clicked container"
    assert BOT_SRC.count("_clicked_confirmation(body)") == 0
    guard = _fn_src("_reject_if_stale_confirmation")
    assert "card = _clicked_card(ev)" in guard
    assert "_CARDS.posted_at(card)" in guard and "FRONTEND.message_posted_at(card)" in guard


def test_no_send_all_card_is_posted_and_an_old_one_sends_nothing():
    """The Send-all card was posted 25 times in five weeks and pressed none:
    its drafts were always settled on their own cards first. The bot builds
    it no more, and a press on one still in a store sends nothing."""
    import types
    for gone in ("def _bulk_card(", "_queue_bulk_candidate(", "_post_bulk_card(",
                 "_retire_empty_bulk_cards(", "bulk-send-batches.json",
                 '_chat.CardAction("approve_bulk_send"'):
        assert gone not in BOT_SRC, gone
    assert "sendable" not in _fn_src("_note_draft_confirmation")
    lines, sends = [], []
    ns = {"_verify_button_user": lambda ev: True,
          "_replace_buttons_with_status": lambda ch, ts, text: lines.append((ch, ts, text)),
          "_execute_send": lambda *a, **k: sends.append(a),
          "app": types.SimpleNamespace(action=lambda _key: (lambda fn: fn))}
    block = bot_source.block("RETIRED_BULK_LINE = ", "\n\n\n#")
    exec(compile(block, "bot[retired bulk]", "exec"), ns)
    ev = types.SimpleNamespace(card=types.SimpleNamespace(channel="dm", id="7.7"), value="b1")
    ns["handle_retired_bulk_card"](ev)
    assert lines == [("dm", "7.7", ":information_source: Nothing was sent. Each draft has its own card.")]
    assert sends == []
    reg = BOT_SRC[BOT_SRC.index("RETIRED_BULK_LINE = "):]
    assert reg.index('@app.action("approve_bulk_send")') < reg.index("def handle_retired_bulk_card")
    assert reg.index('@app.action("dismiss_bulk_send")') < reg.index("def handle_retired_bulk_card")


if __name__ == "__main__":
    import pytest

    sys.exit(pytest.main([__file__, "-q"]))
