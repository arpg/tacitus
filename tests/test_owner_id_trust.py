"""Owner processes take no mail id from resident space on trust.

An id the owner reads from a file the resident writes (a staged event, the
draft journal, a ledger row, a deferred send) goes into a Graph path only
when it is a plain mail id; graph_client checks every id it puts into a
path; the mail tools refuse a non-plain id option whoever runs them; an
owner-side draft edit outside the CLI holds the draft lock; and the
Handled button closes nothing while the draft it deletes is still there.
Nothing here reaches the network."""
import contextlib
import json
import os
import subprocess
import sys
import tempfile
import time
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("EA_DIR", tempfile.mkdtemp(prefix="ea-test-oid-"))
sys.path.insert(0, str(ROOT / "preprocessor"))
import graph_client as gc  # noqa: E402
import mail_mediation as mm  # noqa: E402
import draft_events as de  # noqa: E402

PLAIN = "AAMkAQQQQQQQQQQQQQAQQQQQQQQQQQQQQQQQQQQQQQQQQQQQAAAAAAQQ_QQQQ-QQQQ="
BAD = [PLAIN + "/send", PLAIN + "/attachments/x", "../events/x", PLAIN + " ", " " + PLAIN,
       PLAIN + "?x", PLAIN + "%2F", "", None, ["x"]]
import bot_source  # noqa: E402  (the bot's source, its parts included)
BOT_SRC = bot_source.text()


def _fn_src(name: str) -> str:
    start = BOT_SRC.index(f"\ndef {name}(")
    ends = [i for i in (BOT_SRC.find("\ndef ", start + 1), BOT_SRC.find("\n@", start + 1),
                        BOT_SRC.find("\n# ", start + 1)) if i > 0]
    return BOT_SRC[start:min(ends)]


# ── graph_client: every id in a path ────────────────────────────────────

def test_the_id_pattern_is_the_mediators():
    assert gc._PLAIN_ID_RE.pattern == mm._ID_RE.pattern
    assert gc._LONG_PLAIN_ID_RE.pattern == mm._LONG_ID_RE.pattern


@pytest.mark.parametrize("bad", BAD)
def test_graph_client_refuses_a_non_plain_id_before_any_request(bad, monkeypatch):
    calls = []
    monkeypatch.setattr(gc, "_direct", lambda *a, **k: calls.append(a))
    monkeypatch.setattr(gc, "_headers", lambda: {})
    monkeypatch.setattr(gc, "_validate_library_token", lambda *a: True)
    for fn, args in ((gc.get_message_full, (bad,)), (gc.get_attachments, (bad,)),
                     (gc.update_draft, (bad, "x")), (gc.delete_draft, (bad,)),
                     (gc.set_draft_recipients, (bad, ["a@example.org"])),
                     (gc.get_event, (bad,)), (gc.delete_event, (bad, "tok")),
                     (gc.clear_hold, (bad,)), (gc.download_attachment, (bad, PLAIN)),
                     (gc.download_attachment, (PLAIN, bad))):
        with pytest.raises(ValueError):
            fn(*args)
    if bad:  # an empty reply target makes a new draft, not a reply
        with pytest.raises(ValueError):
            gc.create_draft("s", "body", [], None, bad)
    assert calls == []


def test_a_plain_id_passes(monkeypatch):
    seen = []
    monkeypatch.setattr(gc, "graph_get", lambda ep, *a, **k: seen.append(ep) or {"id": PLAIN})
    gc.get_event(PLAIN)
    gc.get_message_full(PLAIN)
    assert seen == [f"/me/events/{PLAIN}", f"/me/messages/{PLAIN}"]
    assert gc._id("x" * 3000, long=True)


# ── the mail tools refuse a non-plain id option, whoever runs them ──────

def test_id_error_and_its_exemptions():
    assert mm.id_error(["delete-draft", "--message-id", PLAIN]) is None
    assert "plain mail id" in mm.id_error(["delete-draft", "--message-id", PLAIN + "/send"])
    assert "plain mail id" in mm.id_error([f"--event-id={PLAIN}/x"])
    assert mm.id_error(["create-reply", "--conversation-id", ""], allow_empty=True) is None
    assert mm.id_error(["create-reply", "--conversation-id", ""]) is not None
    # request-confirm's --message-id is a token subject, not a mail id.
    mm.refuse_unplain_ids("graph_actions", "request-confirm",
                          ["request-confirm", "--message-id", "acct@example.org:Lunch / talk"])
    with pytest.raises(SystemExit) as e:
        mm.refuse_unplain_ids("graph_actions", "delete-draft",
                              ["delete-draft", "--message-id", PLAIN + "/send"])
    assert e.value.code == 2


@pytest.mark.parametrize("tool", ["graph_actions", "gmail_client", "google_calendar_client"])
def test_each_mail_tool_calls_the_check_after_parsing(tool):
    src = (ROOT / "preprocessor" / f"{tool}.py").read_text()
    main = src[src.rindex("parse_args()"):]
    assert f'refuse_unplain_ids("{tool}"' in main
    assert main.index("check_child_parse") < main.index("refuse_unplain_ids")


# ── the draft journal ──────────────────────────────────────────────────

def test_the_journal_drops_a_record_whose_draft_id_is_not_plain(tmp_path, monkeypatch):
    monkeypatch.setattr(de, "JOURNAL", tmp_path / "draft-events.jsonl")
    lines = [{"action": "created", "draft_id": PLAIN, "run_id": "r1"},
             {"action": "created", "draft_id": PLAIN + "/send", "run_id": "r1"},
             {"action": "created", "draft_id": "../x", "run_id": "r1"},
             {"action": "created", "draft_id": ["x"], "run_id": "r1"},
             ["not", "a", "record"],
             {"action": "created", "draft_id": "r6253984462940915209", "system": "gmail"}]
    de.JOURNAL.write_text("".join(json.dumps(x) + "\n" for x in lines))
    ids = [ev["draft_id"] for _, ev in de.read_records(0)]
    assert ids == [PLAIN, "r6253984462940915209"]
    assert de.known_draft_ids() == {PLAIN, "r6253984462940915209"}
    assert [e["draft_id"] for e in de.read_since(0)] == ids


# ── the bot: staged ids ────────────────────────────────────────────────

def _bot_ns(**extra):
    ns = {"json": json, "Path": Path, "SCRIPT_DIR": ROOT, "re": __import__("re")}
    exec(compile(_fn_src("_plain_mail_id"), "ea-chat-bot.py", "exec"), ns)
    ns.update(extra)
    return ns


def test_the_bots_id_test_is_the_mediators():
    ns = _bot_ns()
    assert ns["_plain_mail_id"](PLAIN) is True          # the import works here
    assert ns["_plain_mail_id"]("r6253984462940915209") is True
    for bad in BAD:
        assert ns["_plain_mail_id"](bad) is False


def test_the_bot_refuses_a_staged_event_id_that_is_not_plain(monkeypatch):
    ran = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: ran.append(a))
    ns = _bot_ns()
    exec(compile(_fn_src("_read_calendar_event"), "ea-chat-bot.py", "exec"), ns)
    for bad in (PLAIN + "/attachments/x", PLAIN + " ", " " + PLAIN, "a b", "../x"):
        assert "not a plain" in ns["_read_calendar_event"](bad)["error"]
        assert "not a plain" in ns["_read_calendar_event"](bad, "acct@example.org")["error"]
    assert "names no event_id" in ns["_read_calendar_event"]("  ")["error"]
    assert ran == []


def test_the_bot_refuses_a_deferred_send_with_a_non_plain_draft_id():
    posts = []
    ns = _bot_ns(FRONTEND=types.SimpleNamespace(post=lambda **k: posts.append(k["text"])),
                 datetime=__import__("datetime").datetime)
    ns["_fetch_draft_body"] = lambda d: pytest.fail("the draft was read")
    exec(compile(_fn_src("_post_schedule_send_confirmation"), "ea-chat-bot.py", "exec"), ns)
    ns["_post_schedule_send_confirmation"]("C1", "1.0", PLAIN + "/send", "2099-01-01T09:00")
    assert posts and "not a plain draft id" in posts[0]


# ── the Handled button ─────────────────────────────────────────────────

def _handled_ns(confirms=None, **more):
    """No reply needed with the bot's own registry functions over `confirms`."""
    rows = confirms if confirms is not None else {}
    ns = _bot_ns(**{"subprocess": subprocess, "threading": __import__("threading"), "time": time,
                    "_load_draft_confirms": lambda: json.loads(json.dumps(rows)),
                    "_save_draft_confirms": rows.update, "_draft_confirm_lock": contextlib.nullcontext(),
                    "MAX_CONFIRM_AGE_HOURS": 48, "_reply_scheduled": lambda d: ("", ""), "_GMAIL_ACCOUNT": "",
                    "_draft_events": types.SimpleNamespace(read_since=lambda n: [], system_of=de.system_of),
                    "log": __import__("logging").getLogger("t"),
                    "app": types.SimpleNamespace(action=lambda name: lambda fn: fn), **more})
    parts = ["HANDLED_DELETE_TIMEOUT_S = 120", bot_source.defs("_ERROR_URL_RE", "_wait_for_delete"),
             bot_source.defs("_claim_draft_for_send", "_move_draft_row"), _fn_src("_draft_confirmation_state"),
             _fn_src("_mail_client_name"), bot_source.defs("_ERROR_LIMITED", "_plain_error"),
             bot_source.defs("_draft_home", "_reply_draft_account"), _fn_src("_draft_account"),
             bot_source.defs("_only_gmail", "handle_draft_handled")]
    exec(compile("\n".join(parts), "ea-chat-bot.py", "exec"), ns)
    return ns


def _handled_delete(*args):
    return _handled_ns()["_handled_delete_draft"](*args)


@pytest.mark.parametrize("rc,ok", [(0, True), (3, False), (1, False)])
def test_handled_delete_reports_a_busy_lock_as_failure(rc, ok, monkeypatch):
    seen = {}

    def fake_run(cmd, **kw):
        seen["timeout"] = kw.get("timeout")
        return subprocess.CompletedProcess(cmd, rc, "" if rc else '{"status": "deleted"}', "")
    monkeypatch.setattr(subprocess, "run", fake_run)
    got, why = _handled_delete(PLAIN)
    assert (got == 0) is ok
    if rc == 3:
        assert "being sent" in why
    import draft_lock
    assert seen["timeout"] > draft_lock.WAIT_S + 30


GMAIL = "sam@example.org"
AGAIN = "Try again in a minute, or delete it in {}."


@pytest.mark.parametrize("args,cmd", [
    ((PLAIN,), ["graph_actions.py", "delete-draft", "--message-id", PLAIN]),
    ((PLAIN, "outlook", ""), ["graph_actions.py", "delete-draft", "--message-id", PLAIN]),
    (("r-1234", "gmail", GMAIL), ["mail_actions.py", "delete-draft", "--provider", "gmail",
                                  "--account", GMAIL, "--draft-id", "r-1234"])])
def test_handled_deletes_in_the_mail_program_the_draft_is_in(args, cmd, monkeypatch):
    ran = []
    monkeypatch.setattr(subprocess, "run", lambda c, **kw: (
        ran.append(c), subprocess.CompletedProcess(c, 0, '{"status": "deleted"}', ""))[1])
    assert _handled_delete(*args) == (0, "")
    assert ran == [["python3", str(ROOT / "preprocessor" / cmd[0]), *cmd[1:]]]


def test_a_gmail_draft_of_no_known_account_is_not_asked_for(monkeypatch):
    """Another account's "not found" would be no proof."""
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("a verb ran"))
    rc, why = _handled_delete("r-1234", "gmail", "")
    assert rc and why.startswith("Nothing was done:") and "Gmail" in why and "Outlook" not in why


@pytest.mark.parametrize("said,accounts,want", [
    ({"status": "deleted"}, [GMAIL, "kim@example.org"], (0, "")),
    ({"error": "Gmail API error: 404 Not Found"}, [GMAIL], (0, "it is not there")),
    ({"error": "Gmail API error: 404 Not Found"}, [GMAIL, "kim@example.org"],
     (1, "Nothing was done: I do not know which Gmail account this draft is in. Delete it in Gmail."))])
def test_a_guessed_gmail_account_is_no_proof_that_the_draft_is_gone(said, accounts, want, monkeypatch):
    """With no known account the verb asks the one the bot drafts in. Its
    "not found" counts only when there is no other account."""
    import preprocessor.institution as institution
    ran, rows = [], {"r-1234": {"status": "live", "posted_at": time.time()}}
    monkeypatch.setattr(institution, "own_gmail_accounts", lambda *a: accounts)
    monkeypatch.setattr(subprocess, "run", lambda c, **kw: (
        ran.append(c), subprocess.CompletedProcess(c, 0, json.dumps(said), ""))[1])
    ns = _handled_ns(rows, _GMAIL_ACCOUNT=GMAIL)
    home = ns["_draft_home"]("r-1234", {"email_system": "gmail"})
    assert home == ("gmail", "")
    assert ns["_reply_draft_account"]("r-1234", {"email_system": "gmail"}) == ("gmail", GMAIL)
    assert ns["_handled_delete_draft"]("r-1234", *home) == want
    assert [c[c.index("--account") + 1] for c in ran] == [GMAIL]
    assert rows["r-1234"]["status"] == ("live" if want[0] else "deleting")


def test_a_card_that_names_no_mail_program_is_looked_up():
    """The draft's row, then the draft journal; both presses of No reply
    needed ask the same function."""
    journal = types.SimpleNamespace(
        read_since=lambda n: [], system_of=lambda evs, d: ("gmail", GMAIL) if d == "r-2" else ("outlook", ""))
    ns = _handled_ns({"r-1": {"email_system": "gmail", "gmail_email": "kim@example.org"}}, _draft_events=journal)
    for card, want in (({"draft_id": "r-1"}, ("gmail", "kim@example.org")),
                       ({"draft_id": "r-1", "email_system": "gmail"}, ("gmail", "kim@example.org")),
                       ({"draft_id": "r-2"}, ("gmail", GMAIL)), ({"draft_id": PLAIN}, ("outlook", ""))):
        assert ns["_draft_home"](card["draft_id"], card) == ns["_draft_account"](card) == want
    for name in ("handle_draft_handled", "_reply_close_no_reply"):
        assert "_draft_home(draft_id, " in _fn_src(name)


@pytest.mark.parametrize("system,rc,said,want", [
    ("outlook", 0, {"status": "refused", "error": "could not read the message: 404 Client Error: Not Found for "
                    "url: https://example.org/x"}, (0, "it is not there")),
    ("gmail", 1, {"error": "Gmail API error: <HttpError 404 when requesting https://example.org/x returned "
                  '"Requested entity was not found.">'}, (0, "it is not there")),
    ("outlook", 0, {"status": "refused", "error": "not a draft: this verb changes drafts only"},
     (1, "Nothing was done: it is not a draft any more, so it may have been sent. Look in Outlook.")),
    ("outlook", 0, {"status": "refused", "error": "could not read the message: 503 Server Error"},
     (1, "Outlook did not answer, so the draft may still be there. Nothing else was done. " + AGAIN.format("Outlook"))),
    ("gmail", 1, {"error": "Gmail API error: <HttpError 403 when requesting https://example.org/drafts/r404 "
                  'returned "Rate Limit Exceeded">'},
     (1, "Nothing was done: the draft was not deleted (Gmail is limiting requests for now). " + AGAIN.format("Gmail"))),
    ("gmail", 1, {"error": f"No Gmail credentials for {GMAIL}"},
     (1, "Nothing was done: the draft was not deleted (the Gmail sign-in needs you). " + AGAIN.format("Gmail"))),
    ("outlook", 0, [{"status": "deleted"}],
     (1, "Outlook did not answer, so the draft may still be there. Nothing else was done. " + AGAIN.format("Outlook"))),
    ("gmail", 0, {}, (1, "Gmail did not answer, so the draft may still be there. Nothing else was done. "
                      + AGAIN.format("Gmail")))])
def test_handled_delete_says_when_it_deleted_nothing(system, rc, said, want, monkeypatch):
    """Outlook's verb exits 0 when it refuses. Only a clear "deleted" is a
    delete, and only a draft that is not there lets the owner finish."""
    monkeypatch.setattr(subprocess, "run",
                        lambda cmd, **kw: subprocess.CompletedProcess(cmd, rc, json.dumps(said), ""))
    assert _handled_delete(PLAIN, system, GMAIL) == want


def test_handled_delete_with_no_answer_claims_nothing(monkeypatch):
    def late(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 1)
    monkeypatch.setattr(subprocess, "run", late)
    rc, why = _handled_delete(PLAIN, "gmail", GMAIL)
    assert rc == 1 and why.startswith("Gmail did not answer, so the draft may still be there.")


@pytest.mark.parametrize("draft_id,row,queued,why", [
    ("", {}, "", "Nothing was done: this card names no draft."),
    ("r-1", {"status": "sending"}, "", "Nothing was done: the draft is being sent now."),
    ("r-1", {"status": "deleting"}, "", "The draft is being deleted now. One moment."),
    ("r-1", {"status": "consumed", "sent": True}, "", "Nothing was done: this reply was already scheduled or sent."),
    ("r-1", {"status": "consumed"}, "scheduled", "Nothing was done: this reply was already scheduled or sent.")])
def test_no_reply_needed_deletes_no_draft_that_a_send_has(draft_id, row, queued, why, monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("a verb ran"))
    rows = {"r-1": dict(row, posted_at=time.time())}
    before = json.dumps(rows)
    ns = _handled_ns(rows, _reply_scheduled=lambda d: (queued, ""))
    rc, said = ns["_handled_delete_draft"](draft_id, "gmail", GMAIL)
    assert rc and said == why and json.dumps(rows) == before


GLASS = "hourglass_flowing_sand"


def _press_real(monkeypatch, answer, during):
    """No reply needed pressed on a live Send card, with the bot's own
    registry and handlers. `during(press, rows)` runs while the delete is
    on its way: (what happened, in order; the draft's row after it)."""
    did, rows = [], {"r-1": {"status": "live", "posted_at": time.time(), "message_ts": "m1"}}

    class Now:
        def __init__(self, target=None, daemon=None):
            self.start = target
    ns = _handled_ns(
        rows, _verify_button_user=lambda ev: True, _reject_if_stale_confirmation=lambda *a: False,
        _card_value=lambda ev: ev.value, _card_ref=lambda ch, mid: mid,
        _execute_send=lambda *a, **k: did.append("sent"),
        FRONTEND=types.SimpleNamespace(
            fail_card=lambda ref, text: did.append(("failed", text)) or True,
            react=lambda ch, mid, name: did.append(("on", name)),
            unreact=lambda ch, mid, name: did.append(("off", name)), post=lambda **k: did.append("post")),
        _replace_buttons_with_status=lambda ch, mid, text: did.append(("status", text)),
        _close_ledger_for_draft=lambda *a, **k: did.append("closed"),
        _mark_draft_confirmation=lambda d, st: rows[d].update(status=st),
        _with_closed=lambda text, closed: text)
    ns["threading"] = types.SimpleNamespace(Thread=Now)
    for name in ("handle_approve_send", "handle_approve_schedule_send", "handle_cancel_send", "handle_sent_myself"):
        exec(compile(_fn_src(name), "ea-chat-bot.py", "exec"), ns)

    def press(name):
        ns[name](types.SimpleNamespace(user_id="U1", card=types.SimpleNamespace(channel="C1", id="m1"), value={
            "thread_ts": "1.0", "draft_id": "r-1", "email_system": "gmail", "gmail_email": GMAIL,
            "send_after": "2099-01-01T09:00"}))

    def run(cmd, **kw):
        assert "delete" not in did, "a second verb ran"
        did.append("delete")
        during(press, rows)
        return subprocess.CompletedProcess(cmd, 0, json.dumps(answer), "")
    monkeypatch.setattr(subprocess, "run", run)
    press("handle_draft_handled")
    return did, rows["r-1"]


@pytest.mark.parametrize("answer,end,after", [
    ({"status": "deleted"}, ["closed", ("status", ":white_check_mark: No reply needed. The draft is deleted.")],
     "retired"),
    ({"error": "No Gmail credentials"}, [("failed", "Nothing was done: the draft was not deleted (the Gmail sign-in "
                                          "needs you). " + AGAIN.format("Gmail"))], "live")])
def test_nothing_sends_a_draft_while_it_is_being_deleted(answer, end, after, monkeypatch):
    """Every other press on the card during the delete, a second No reply
    needed too, says that it is under way and does nothing. Only a delete
    that fails gives Send back."""
    others = ("handle_approve_send", "handle_approve_schedule_send", "handle_cancel_send", "handle_sent_myself",
              "handle_draft_handled")
    did, row = _press_real(monkeypatch, answer, lambda press, rows: [press(name) for name in others])
    assert did == [("on", GLASS), "delete", *[("failed", "The draft is being deleted now. One moment.")] * len(others),
                   ("off", GLASS), *end]
    assert row["status"] == after


def test_a_reply_that_went_out_during_the_delete_keeps_its_sent_card(monkeypatch):
    did, row = _press_real(monkeypatch, {"error": "404 Not Found"},
                           lambda press, rows: rows["r-1"].update(status="consumed", sent=True))
    assert did == [("on", GLASS), "delete", ("off", GLASS),
                   ("failed", "Nothing was done: this reply was already scheduled or sent.")]
    assert row["status"] == "consumed" and row["sent"] is True


def _press_handled(got, *, keeps_cards=True, value=None):
    """A press of No reply needed on a Gmail draft's Send card whose delete
    gives `got`: what the bot did, in order."""
    did = []

    class Now:
        def __init__(self, target=None, daemon=None):
            self.start = target
    fe = types.SimpleNamespace(
        react=lambda *a: None, unreact=lambda *a: None,
        fail_card=lambda ref, text: did.append(("failed", ref, text)) or keeps_cards,
        post=lambda **k: did.append(("post", k["thread_ts"], k["text"])))
    ns = _handled_ns(
        FRONTEND=fe, _GMAIL_ACCOUNT="", _verify_button_user=lambda ev: True,
        _card_value=lambda ev: ev.value, _card_ref=lambda ch, mid: mid,
        _replace_buttons_with_status=lambda ch, mid, text: did.append(("status", mid, text)),
        _mark_draft_confirmation=lambda d, st: did.append(("marked", d, st)),
        _close_ledger_for_draft=lambda *a, **k: did.append(("closed", a[3])),
        _with_closed=lambda text, closed: text)
    ns["threading"] = types.SimpleNamespace(Thread=Now)
    ns["_handled_delete_draft"] = lambda *a: (did.append(("delete", *a)), got)[1]
    exec(compile(_fn_src("handle_draft_handled"), "ea-chat-bot.py", "exec"), ns)
    ns["handle_draft_handled"](types.SimpleNamespace(
        value={"thread_ts": "1.0", "draft_id": "r-1", "email_system": "gmail", "gmail_email": GMAIL, **(value or {})},
        card=types.SimpleNamespace(channel="C1", id="m1")))
    return did


@pytest.mark.parametrize("keeps_cards", [True, False])
def test_a_delete_that_fails_leaves_the_send_card_and_the_row(keeps_cards):
    why = "Nothing was done: the draft was not deleted (the Gmail sign-in needs you)."
    did = _press_handled((1, why), keeps_cards=keeps_cards)
    assert did == [("delete", "r-1", "gmail", GMAIL), ("failed", "m1", why)] + (
        [] if keeps_cards else [("post", "m1", f":warning: {why}")])


@pytest.mark.parametrize("why,line", [
    ("", ":white_check_mark: No reply needed. The draft is deleted."),
    ("it is not there", ":white_check_mark: No reply needed.")])
def test_handled_says_deleted_only_of_a_draft_it_deleted(why, line):
    assert _press_handled((0, why)) == [
        ("delete", "r-1", "gmail", GMAIL), ("marked", "r-1", "retired"), ("closed", "r-1"), ("status", "m1", line)]


def test_handled_closes_and_archives_only_after_the_delete():
    body = _fn_src("handle_draft_handled")
    assert "timeout=20, cwd=str(SCRIPT_DIR))" not in body.split("archive-conversation")[0]
    i_del = body.index("_handled_delete_draft(draft_id, system, account)")
    i_fail = body.index("if rc != 0:")
    i_ret = body.index("return", i_fail)
    i_close = body.index("_close_ledger_for_draft(")
    i_arch = body.index("archive-conversation")
    i_done = body.index("No reply needed. The draft is deleted.")
    i_retired = body.index('_mark_draft_confirmation(draft_id, "retired")')
    assert i_del < i_fail < i_ret < min(i_close, i_arch, i_done, i_retired)
    assert "@app.action(\"draft_handled\")\ndef handle_draft_handled(" in BOT_SRC


# ── draft_ab: the owner-side edit holds the draft lock ─────────────────

def test_draft_ab_update_holds_the_draft_lock(tmp_path, monkeypatch):
    import draft_ab as ab
    import draft_lock
    monkeypatch.setenv("EA_PRIVATE_DIR", str(tmp_path / "private"))
    (tmp_path / "private").mkdir(mode=0o700)
    seen = []

    class G:
        def update_draft(self, mid, body):
            # A second holder cannot take the lock while the edit runs.
            with pytest.raises(draft_lock.Busy):
                with draft_lock.hold([mid], wait_s=0):
                    pass
            seen.append((mid, body))

    assert ab._update_locked(G(), PLAIN, "new body") is True
    assert seen == [(PLAIN, "new body")]
    with draft_lock.hold([PLAIN], wait_s=0):
        monkeypatch.setattr(draft_lock, "WAIT_S", 0.0)
        assert ab._update_locked(G(), PLAIN, "other") is False
    assert seen == [(PLAIN, "new body")]
    src = (ROOT / "preprocessor" / "draft_ab.py").read_text()
    assert src.count("graph.update_draft(") == 1, "every update goes through _update_locked"


# ── owner readers of ledger rows ───────────────────────────────────────

def test_ledger_sync_skips_a_row_whose_id_is_not_plain(monkeypatch):
    import ledger_sync as ls
    monkeypatch.setattr(ls, "_graph", lambda: pytest.fail("Graph was called"))
    state, live, note = ls._message_inbox_state(PLAIN + "/send", "inbox")
    assert state == ls.UNKNOWN and live is None and "plain" in note
    assert ls._thread_last_modified(PLAIN + "/move", "") is None


def test_the_dashboard_and_pdf_and_fingerprint_readers_check_ids():
    for f in ("project_dashboard.py", "email_to_pdf.py", "draft_fingerprint.py"):
        assert "is_plain_id(" in (ROOT / "preprocessor" / f).read_text(), f
    import draft_fingerprint as dfp
    with pytest.raises(ValueError):
        dfp.outlook_fingerprint(PLAIN + "/send", types.SimpleNamespace(
            graph_get=lambda *a, **k: pytest.fail("read")))
