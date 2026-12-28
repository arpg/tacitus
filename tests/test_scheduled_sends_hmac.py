#!/usr/bin/env python3
"""The scheduled-send credential must be a real signature, not a magic prefix.

`~/.ea/state/scheduled-sends.json` is writable by the prompt-injectable user
(ea-bot) and `scheduled_sends.py check` runs as crh with the Graph token. A
literal marker string in that file would let anyone who can write it send
mail as the user with no Slack button.

These tests pin the credential: an HMAC over (draft_id, send_after,
fingerprint) keyed by a file only crh can read, verified in `cmd_check` AND in
`graph_client._validate_library_token`, with every failure mode closed. The
fingerprint is the content of the draft the owner reviewed: a queued draft
whose content changed is dropped, and a version 1 token (no content bound)
is dropped too.

Nothing here touches live state: EA_DIR is repointed at a sandbox before the
modules that read it are imported, and every test rebinds the module paths.
"""
import io
import json
import os
import stat
import sys
import tempfile
import time
import traceback
import types
from contextlib import contextmanager, redirect_stdout
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "preprocessor"))

_SANDBOX = tempfile.mkdtemp(prefix="ea-sched-send-tests-")
os.environ["EA_DIR"] = _SANDBOX
# The send path's draft locks live in the owner-private directory.
os.environ["EA_PRIVATE_DIR"] = os.path.join(_SANDBOX, "private")
# _post_slack is a no-op without these; keep it that way even if the runner has
# them exported.
os.environ.pop("SLACK_BOT_TOKEN", None)
os.environ.pop("EA_SLACK_CHANNEL_ID", None)

import scheduled_sends as S  # noqa: E402

DRAFT = "AAMkADraftIdExample="
WHEN = "2020-01-01T00:00"          # in the past: "due" for cmd_check
FP = "sha256:" + "ab" * 32          # the reviewed content
OTHER_FP = "sha256:" + "cd" * 32    # the same draft after an edit


@contextmanager
def _sandbox(with_key: bool = True):
    """Point the module at a private EA_DIR and capture Slack posts."""
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        (tmp / "state").mkdir()
        (tmp / "auth").mkdir()
        # The owner's record of each Schedule click starts empty.
        private = Path(os.environ["EA_PRIVATE_DIR"])
        private.mkdir(mode=0o700, exist_ok=True)
        (private / S.PRESS_FILE).unlink(missing_ok=True)
        old = (S.SENDS_FILE, S.HMAC_KEY_FILE, S._post_slack)
        S.SENDS_FILE = tmp / "state" / "scheduled-sends.json"
        S.HMAC_KEY_FILE = tmp / "auth" / "scheduled-send-hmac.key"
        posts: list[str] = []
        S._post_slack = posts.append
        if with_key:
            S.HMAC_KEY_FILE.write_bytes(b"0123456789abcdef0123456789abcdef0123456789")
            S.HMAC_KEY_FILE.chmod(0o600)
        try:
            yield tmp, posts
        finally:
            S.SENDS_FILE, S.HMAC_KEY_FILE, S._post_slack = old


class _FakeGraph:
    """Stands in for graph_client so a test can never reach the network, and a
    forged entry that slips through is loud instead of silent."""

    def __init__(self, result=None, current=FP):
        self.calls = []
        self.reads = []
        self.result = result or {"status": "sent"}
        self.current = current       # the draft's content fingerprint now

    def draft_fingerprint(self, message_id):
        self.reads.append(message_id)
        return self.current

    def send_draft(self, message_id, confirm_token=None, fingerprint=None):
        self.calls.append((message_id, confirm_token))
        if fingerprint != self.current:
            return {"status": "changed"}
        return self.result


@contextmanager
def _fake_graph_client(result=None, current=FP):
    fake = _FakeGraph(result, current)
    had = "graph_client" in sys.modules
    prev = sys.modules.get("graph_client")
    sys.modules["graph_client"] = fake
    try:
        yield fake
    finally:
        if had:
            sys.modules["graph_client"] = prev
        else:
            del sys.modules["graph_client"]


def _run_check() -> dict:
    buf = io.StringIO()
    with redirect_stdout(buf):
        S.cmd_check(None)
    return json.loads(buf.getvalue())


def _entry(token, draft_id=DRAFT, send_after=WHEN, **extra):
    e = {"draft_id": draft_id, "send_after": send_after,
         "description": "follow up with Eli", "ledger_id": "",
         "confirm_token": token, "fingerprint": FP,
         "created": "2026-08-22T09:00:00"}
    e.update(extra)
    return e


# ── the credential itself ────────────────────────────────────────────

def test_token_round_trip():
    with _sandbox():
        tok = S.make_send_token(DRAFT, WHEN, FP)
        assert tok.startswith(S.TOKEN_PREFIX)
        assert S.verify_send_token(tok, DRAFT, WHEN, fingerprint=FP)
        assert S.verify_send_token(tok, DRAFT, fingerprint=FP)          # send_after optional


def test_token_is_bound_to_the_draft_and_the_time():
    with _sandbox():
        tok = S.make_send_token(DRAFT, WHEN, FP)
        # replayed onto another draft
        assert not S.verify_send_token(tok, "AAMkOtherDraft=", WHEN, fingerprint=FP)
        # the queue entry re-timed to fire early
        assert not S.verify_send_token(tok, DRAFT, "2019-01-01T00:00", fingerprint=FP)
        # the signed time inside the token edited
        parts = tok.split(":", 3)
        forged = ":".join(parts[:3] + ["2019-01-01T00:00"])
        assert not S.verify_send_token(forged, DRAFT, fingerprint=FP)
        # one flipped hex digit in the MAC
        mac = list(parts[2])
        mac[0] = "0" if mac[0] != "0" else "1"
        assert not S.verify_send_token(
            ":".join(parts[:2] + ["".join(mac), parts[3]]), DRAFT, WHEN, fingerprint=FP)


def test_token_is_bound_to_the_content():
    with _sandbox():
        tok = S.make_send_token(DRAFT, WHEN, FP)
        # the entry re-pointed at other content
        assert not S.verify_send_token(tok, DRAFT, WHEN, fingerprint=OTHER_FP)
        # no fingerprint at all: fail closed
        for missing in (None, ""):
            assert not S.verify_send_token(tok, DRAFT, WHEN, fingerprint=missing)
        try:
            S.make_send_token(DRAFT, WHEN, "")
            assert False, "minting without a fingerprint must fail"
        except ValueError:
            pass


def test_legacy_bare_marker_is_not_a_credential():
    with _sandbox():
        for token in ("pre-approved:anything", "pre-approved:", "pre-approved",
                      "pre-approved:v1:", "pre-approved:v1:deadbeef",
                      f"pre-approved:v1:{'a' * 64}:{WHEN}", "", None):
            assert not S.verify_send_token(token, DRAFT, WHEN, fingerprint=FP), token


def test_missing_key_fails_closed():
    with _sandbox(with_key=False):
        try:
            S.make_send_token(DRAFT, WHEN, FP)
            assert False, "minting must fail without the key"
        except S.ApprovalKeyError:
            pass
        assert not S.verify_send_token(f"pre-approved:v1:{'a' * 64}:{WHEN}", DRAFT, fingerprint=FP)


def test_unreadable_or_short_key_fails_closed():
    with _sandbox():
        good = S.make_send_token(DRAFT, WHEN, FP)
        S.HMAC_KEY_FILE.chmod(0o000)
        try:
            if os.geteuid() != 0:          # root reads it regardless
                assert not S.verify_send_token(good, DRAFT, WHEN, fingerprint=FP)
        finally:
            S.HMAC_KEY_FILE.chmod(stat.S_IRUSR | stat.S_IWUSR)
        S.HMAC_KEY_FILE.write_bytes(b"short")
        assert not S.verify_send_token(good, DRAFT, WHEN, fingerprint=FP)


# ── cmd_check: the gate the cron actually runs ───────────────────────

def test_check_refuses_a_forged_legacy_entry():
    """The exact exploit from the finding: ea-bot writes the queue file with a
    bare marker and a past time. Nothing may be sent."""
    with _sandbox() as (_tmp, posts):
        S._save_sends([_entry("pre-approved:anything")])
        with _fake_graph_client() as fake:
            out = _run_check()
        assert fake.calls == [], "a forged entry reached graph_client"
        assert out["sent"] == 0 and out["refused"] == 1 and out["remaining"] == 0
        assert S._load_sends() == []            # dropped, not left to retry
        assert any("REFUSED" in p for p in posts), posts


class _Gone(RuntimeError):
    response = types.SimpleNamespace(status_code=404)


def test_a_send_with_no_answer_is_never_called_not_sent():
    """The draft is read before another try: one that is gone went out, and
    is not sent again."""
    with _sandbox() as (_tmp, posts):
        S._save_sends([_entry(S.make_send_token(DRAFT, WHEN, FP))])
        with _fake_graph_client({"status": "unsure", "error": "no answer"}) as fake:
            assert _run_check()["remaining"] == 1
            assert S.where_it_stands(DRAFT) == ("scheduled", WHEN)

            def gone(_id):
                raise _Gone("404")
            fake.draft_fingerprint = gone
            assert _run_check() == {"checked": 1, "sent": 0, "refused": 1, "remaining": 0}
            assert len(fake.calls) == 1
        assert S.where_it_stands(DRAFT) == ("unsure", ""), "Reply writes no second mail"
        S.note_card(DRAFT, [])                      # a new Schedule click starts anew
        assert S.where_it_stands(DRAFT) == ("", "")
        assert "may have gone out" in posts[0] and "probably went out" in posts[1]
        assert not any("nothing was sent" in p or "failed" in p for p in posts), posts


def test_a_send_given_up_says_what_is_known():
    for result, words in (({"status": "unsure"}, "look in Sent before you send it again"),
                          (_Gone("404"), "it was sent or deleted"),
                          (RuntimeError("no network"), "nothing was sent")):
        with _sandbox() as (_tmp, posts):
            S._save_sends([_entry(S.make_send_token(DRAFT, WHEN, FP))])
            with _fake_graph_client(result) as fake:
                if isinstance(result, Exception):
                    def fail(_id):
                        raise result
                    fake.draft_fingerprint = fail
                for _ in range(S.MAX_SEND_ATTEMPTS):
                    _run_check()
            assert S._load_sends() == [] and "GIVEN UP" in posts[-1] and words in posts[-1], posts
            assert ("nothing was sent" in posts[-1]) == (words == "nothing was sent")
            assert S.where_it_stands(DRAFT) == ("unsure" if isinstance(result, dict) else "", "")


def test_a_send_with_no_answer_that_then_goes_out_is_sent():
    with _sandbox():
        S._save_sends([_entry(S.make_send_token(DRAFT, WHEN, FP))])
        with _fake_graph_client({"status": "unsure"}) as fake:
            _run_check()
            fake.result = {"status": "sent"}
            assert _run_check()["sent"] == 1
        assert S.where_it_stands(DRAFT) == ("sent", "")


def test_check_refuses_a_forged_entry_even_before_the_key_exists():
    """The deploy window: no key file yet. A legacy/forged entry is still
    dropped on its shape, not held and re-alarmed every five minutes."""
    with _sandbox(with_key=False) as (_tmp, posts):
        S._save_sends([_entry("pre-approved:anything")])
        with _fake_graph_client() as fake:
            out = _run_check()
        assert fake.calls == [] and out["refused"] == 1 and out["remaining"] == 0
        assert any("REFUSED" in p for p in posts), posts


def test_check_refuses_an_entry_retimed_after_signing():
    with _sandbox() as (_tmp, posts):
        tok = S.make_send_token(DRAFT, "2030-01-01T09:00", FP)
        S._save_sends([_entry(tok, send_after=WHEN)])   # moved into the past
        with _fake_graph_client() as fake:
            out = _run_check()
        assert fake.calls == [] and out["refused"] == 1
        assert any("REFUSED" in p for p in posts), posts


def test_check_refuses_a_token_minted_for_another_draft():
    with _sandbox():
        tok = S.make_send_token("AAMkSomeOtherDraft=", WHEN, FP)
        S._save_sends([_entry(tok)])
        with _fake_graph_client() as fake:
            out = _run_check()
        assert fake.calls == [] and out["refused"] == 1


def test_check_sends_a_properly_signed_entry():
    with _sandbox():
        tok = S.make_send_token(DRAFT, WHEN, FP)
        S._save_sends([_entry(tok)])
        with _fake_graph_client() as fake:
            out = _run_check()
        assert fake.calls == [(DRAFT, tok)]
        assert fake.reads == [DRAFT], "the cron re-reads the draft before sending"
        assert out["sent"] == 1 and out["refused"] == 0 and out["remaining"] == 0


def test_a_ledger_fault_after_the_send_is_a_list_not_updated(monkeypatch, capsys):
    """The mail is out: the entry leaves the queue and is never tried again,
    the entries after it still go, and the owner hears that the list, not
    the mail, has the problem."""
    second = "AAMkSecondDraft="

    def fault(ledger_id, description, draft_id="", entry=None):
        if draft_id == DRAFT:
            raise RuntimeError("database is locked")

    with _sandbox() as (_tmp, posts):
        monkeypatch.setattr(S, "_update_ledger", fault)
        S._save_sends([_entry(S.make_send_token(d, WHEN, FP), draft_id=d) for d in (DRAFT, second)])
        with _fake_graph_client() as fake:
            assert _run_check() == {"checked": 2, "sent": 2, "refused": 0, "remaining": 0}
            assert S._load_sends() == []
            _run_check()
        assert [c[0] for c in fake.calls] == [DRAFT, second], "a mail that went out is not sent again"
        (post,) = posts
        assert "was sent" in post and "list was not updated" in post
        assert not any(w in post.lower() for w in ("not sent", "nothing was sent", "failed", "given up")), post
        assert "database is locked" in capsys.readouterr().err

        # The notice fails too: the pass still ends, with the same queue.
        def no_chat(text):
            raise RuntimeError("chat settings refused")

        monkeypatch.setattr(S, "_post_slack", no_chat)
        S._save_sends([_entry(S.make_send_token(d, WHEN, FP), draft_id=d) for d in (DRAFT, second)])
        with _fake_graph_client() as fake:
            assert _run_check() == {"checked": 2, "sent": 2, "refused": 0, "remaining": 0}
            assert S._load_sends() == []
        assert [c[0] for c in fake.calls] == [DRAFT, second]
        err = capsys.readouterr().err
        assert "database is locked" in err and "chat settings refused" in err


def test_check_drops_a_draft_whose_content_changed_after_approval():
    """update-draft, attach-file and remove-attachment are SAFE verbs: a
    queued draft can change after the click. The signed fingerprint no
    longer matches the draft, so nothing is sent, the entry is dropped and
    the owner is told."""
    with _sandbox() as (_tmp, posts):
        tok = S.make_send_token(DRAFT, WHEN, FP)
        S._save_sends([_entry(tok)])
        with _fake_graph_client(current=OTHER_FP) as fake:
            out = _run_check()
        assert fake.calls == [], "a changed draft reached send_draft"
        assert out["sent"] == 0 and out["refused"] == 1 and out["remaining"] == 0
        assert S._load_sends() == []
        assert any("changed after you approved it" in p for p in posts), posts


def test_check_drops_a_draft_that_changes_between_the_read_and_the_send():
    """send_draft checks the content once more right before the send and
    answers "changed"; the cron drops that entry the same way."""
    with _sandbox() as (_tmp, posts):
        tok = S.make_send_token(DRAFT, WHEN, FP)
        S._save_sends([_entry(tok)])
        with _fake_graph_client(result={"status": "changed"}) as fake:
            out = _run_check()
        assert fake.calls == [(DRAFT, tok)]
        assert out["sent"] == 0 and out["refused"] == 1 and out["remaining"] == 0
        assert any("changed after you approved it" in p for p in posts), posts


def test_check_refuses_an_entry_repointed_at_other_content():
    """ea-bot edits the stored fingerprint to match its edited draft. The
    signature covers the fingerprint, so the entry no longer verifies."""
    with _sandbox() as (_tmp, posts):
        tok = S.make_send_token(DRAFT, WHEN, FP)
        S._save_sends([_entry(tok, fingerprint=OTHER_FP)])
        with _fake_graph_client(current=OTHER_FP) as fake:
            out = _run_check()
        assert fake.calls == [] and out["refused"] == 1
        assert any("REFUSED" in p for p in posts), posts


def test_check_drops_a_version_1_entry():
    """A version 1 token signed only (draft_id, send_after) and binds no
    content. Decision: fail closed. The entry is dropped with an alert that
    says to schedule it again; nothing is sent, even with a valid v1 MAC."""
    import hashlib
    import hmac as _hmac
    with _sandbox() as (_tmp, posts):
        key = S._load_key()
        v1 = "\x00".join(("ea-scheduled-send", "v1", DRAFT, WHEN)).encode()
        mac = _hmac.new(key, v1, hashlib.sha256).hexdigest()
        tok = f"{S.LEGACY_TOKEN_PREFIX}{mac}:{WHEN}"
        S._save_sends([_entry(tok)])
        with _fake_graph_client() as fake:
            out = _run_check()
        assert fake.calls == [] and fake.reads == []
        assert out["sent"] == 0 and out["refused"] == 1 and out["remaining"] == 0
        assert any("Schedule it again" in p for p in posts), posts
        assert not S.verify_send_token(tok, DRAFT, WHEN, fingerprint=FP)


def test_check_leaves_future_entries_alone():
    with _sandbox():
        tok = S.make_send_token(DRAFT, "2099-01-01T09:00", FP)
        S._save_sends([_entry(tok, send_after="2099-01-01T09:00")])
        with _fake_graph_client() as fake:
            out = _run_check()
        assert fake.calls == [] and out["remaining"] == 1


def test_check_holds_everything_when_the_key_is_missing():
    """Operational failure, not an attack: hold and alarm, never send."""
    with _sandbox(with_key=True) as (_tmp, posts):
        tok = S.make_send_token(DRAFT, WHEN, FP)
        S._save_sends([_entry(tok)])
        S.HMAC_KEY_FILE.unlink()
        with _fake_graph_client() as fake:
            out = _run_check()
        assert fake.calls == []
        assert out["sent"] == 0 and out["remaining"] == 1   # kept for retry
        assert any("key unavailable" in p for p in posts), posts


def test_check_survives_a_malformed_send_after():
    """One unparseable entry must not abort the pass and strand the rest."""
    with _sandbox():
        tok = S.make_send_token(DRAFT, WHEN, FP)
        S._save_sends([_entry("pre-approved:x", draft_id="bad", send_after="soon"),
                       _entry(tok)])
        with _fake_graph_client() as fake:
            out = _run_check()
        assert fake.calls == [(DRAFT, tok)]
        assert out["sent"] == 1 and out["refused"] == 1


def test_add_refuses_an_unsigned_entry():
    import argparse
    with _sandbox():
        args = argparse.Namespace(draft_id=DRAFT, send_after=WHEN,
                                  description="x", ledger_id=None,
                                  confirm_token="pre-approved:anything",
                                  fingerprint=FP)
        buf = io.StringIO()
        with redirect_stdout(buf):
            S.cmd_add(args)
        assert "refused" in json.loads(buf.getvalue())["error"]
        assert S._load_sends() == []
        args.confirm_token = S.make_send_token(DRAFT, WHEN, FP)
        args.fingerprint = OTHER_FP          # signed for other content
        buf = io.StringIO()
        with redirect_stdout(buf):
            S.cmd_add(args)
        assert "refused" in json.loads(buf.getvalue())["error"]
        args.fingerprint = FP
        buf = io.StringIO()
        with redirect_stdout(buf):
            S.cmd_add(args)
        assert json.loads(buf.getvalue())["status"] == "scheduled"
        assert [e["fingerprint"] for e in S._load_sends()] == [FP]


# ── the library gate (graph_client) ──────────────────────────────────

def _graph_client():
    import graph_client
    return graph_client


def test_library_gate_refuses_the_bare_prefix():
    gc = _graph_client()
    with _sandbox():
        for token in ("pre-approved:", "pre-approved:anything",
                      "pre-approved:" + "x" * 64):
            assert not gc._validate_library_token(token, "send", DRAFT), token
            assert not gc._validate_library_token(token, "event", "Subject"), token


def test_library_gate_verifies_the_scheduled_send_hmac():
    gc = _graph_client()
    with _sandbox():
        tok = S.make_send_token(DRAFT, WHEN, FP)
        assert gc._validate_library_token(tok, "send", DRAFT, FP)
        assert gc._validate_library_token(tok, "send", DRAFT, FP)   # not one-time
        assert not gc._validate_library_token(tok, "send", "AAMkOther=", FP)
        # bound to the content too, and a send with no fingerprint fails
        assert not gc._validate_library_token(tok, "send", DRAFT, OTHER_FP)
        assert not gc._validate_library_token(tok, "send", DRAFT)
        # a send credential is not a calendar credential
        assert not gc._validate_library_token(tok, "event", DRAFT)
        assert not gc._validate_library_token(tok, "delete_event", DRAFT)
        # ...including the reschedule action, which consults the gate on
        # every change and not only an attendee change
        assert not gc._validate_library_token(tok, "update_event", DRAFT)


def test_library_gate_fails_closed_without_the_key():
    gc = _graph_client()
    with _sandbox() as (_tmp, _posts):
        tok = S.make_send_token(DRAFT, WHEN, FP)
        S.HMAC_KEY_FILE.unlink()
        assert not gc._validate_library_token(tok, "send", DRAFT, FP)


def test_inprocess_approval_is_one_time_and_bound():
    gc = _graph_client()
    tok = gc.issue_inprocess_approval("send", DRAFT, FP)
    assert tok not in ("", None) and not tok.startswith("pre-approved:")
    assert not gc._validate_library_token(tok, "send", "AAMkOther=", FP)  # wrong id
    tok2 = gc.issue_inprocess_approval("event", "Faculty meeting")
    assert not gc._validate_library_token(tok2, "send", "Faculty meeting", FP)
    tok4 = gc.issue_inprocess_approval("send", DRAFT, FP)
    assert not gc._validate_library_token(tok4, "send", DRAFT, OTHER_FP)  # other content
    tok5 = gc.issue_inprocess_approval("send", DRAFT)
    assert not gc._validate_library_token(tok5, "send", DRAFT)        # no content bound
    tok3 = gc.issue_inprocess_approval("send", DRAFT, FP)
    assert gc._validate_library_token(tok3, "send", DRAFT, FP)
    assert not gc._validate_library_token(tok3, "send", DRAFT, FP)    # consumed
    # a calendar approval needs no fingerprint
    tok6 = gc.issue_inprocess_approval("event", "Faculty meeting")
    assert gc._validate_library_token(tok6, "event", "Faculty meeting")


def test_button_send_path_still_passes_the_library_gate():
    """The live path: the Slack Send button -> graph_actions.cmd_send_draft
    -> graph_client.send_draft. The CLI mints a process-local approval
    rather than a forgeable marker string, and the send still goes
    through."""
    from unittest.mock import patch
    import argparse
    import graph_actions as ga
    gc = _graph_client()
    mid = "AAMkDraftToSend="
    with _sandbox() as (tmp, _posts):
        ga.PENDING_CONFIRMS_FILE = tmp / "pending-confirmations.json"
        ga.PENDING_CONFIRMS_LOCK = tmp / "pending-confirmations.lock"
        token = ga._create_confirmation("send", mid, "test", fingerprint=FP)
        posted = []
        buf = io.StringIO()
        with patch.object(gc, "preflight_check",
                          return_value={"ok": True, "warnings": [],
                                        "errors": [], "draft_summary": {}}), \
             patch.object(gc, "draft_fingerprint", return_value=FP), \
             patch.object(gc, "graph_post",
                          side_effect=lambda ep, body: posted.append(ep) or {}), \
             redirect_stdout(buf):
            ga.cmd_send_draft(argparse.Namespace(message_id=mid,
                                                 confirm_token=token))
        out = json.loads(buf.getvalue())
        assert out.get("status") == "sent", out
        assert posted == [f"/me/messages/{mid}/send"]
        # and the same CLI token cannot be replayed
        buf = io.StringIO()
        with redirect_stdout(buf):
            ga.cmd_send_draft(argparse.Namespace(message_id=mid,
                                                 confirm_token=token))
        assert "BLOCKED" in buf.getvalue()


def test_button_send_refuses_a_draft_changed_after_the_click():
    """The token carries the reviewed fingerprint; send_draft reads the
    draft again right before the send and posts nothing when it changed."""
    from unittest.mock import patch
    import argparse
    import graph_actions as ga
    gc = _graph_client()
    mid = "AAMkDraftEdited="
    with _sandbox() as (tmp, _posts):
        ga.PENDING_CONFIRMS_FILE = tmp / "pending-confirmations.json"
        ga.PENDING_CONFIRMS_LOCK = tmp / "pending-confirmations.lock"
        posted = []
        ok = {"ok": True, "warnings": [], "errors": [], "draft_summary": {}}
        token = ga._create_confirmation("send", mid, "test", fingerprint=FP)
        buf = io.StringIO()
        with patch.object(gc, "preflight_check", return_value=ok), \
             patch.object(gc, "draft_fingerprint", return_value=OTHER_FP), \
             patch.object(gc, "graph_post",
                          side_effect=lambda ep, body: posted.append(ep) or {}), \
             redirect_stdout(buf):
            ga.cmd_send_draft(argparse.Namespace(message_id=mid, confirm_token=token))
        assert json.loads(buf.getvalue())["status"] == "changed"
        assert posted == []
        # a send token minted with no fingerprint never sends
        bare = ga._create_confirmation("send", mid, "test")
        buf = io.StringIO()
        with patch.object(gc, "graph_post",
                          side_effect=lambda ep, body: posted.append(ep) or {}), \
             redirect_stdout(buf):
            ga.cmd_send_draft(argparse.Namespace(message_id=mid, confirm_token=bare))
        assert "BLOCKED" in buf.getvalue() and posted == []
        # nor does a direct library call with no fingerprint
        assert gc.send_draft(mid, confirm_token=gc.issue_inprocess_approval(
            "send", mid))["status"] == "blocked"


def test_send_draft_is_blocked_by_a_forged_token():
    """End of the exploit chain: even if a forged entry reached graph_client,
    send_draft must refuse it before any Graph call."""
    gc = _graph_client()
    with _sandbox():
        result = gc.send_draft(DRAFT, confirm_token="pre-approved:anything")
        assert result["status"] == "blocked"


# ── schedule-send mints what check accepts ───────────────────────────

def test_schedule_send_mints_a_token_check_accepts():
    from unittest.mock import patch
    import argparse
    import graph_actions as ga
    with _sandbox() as (tmp, _posts):
        ga.PENDING_CONFIRMS_FILE = tmp / "pending-confirmations.json"
        ga.PENDING_CONFIRMS_LOCK = tmp / "pending-confirmations.lock"
        token = ga._create_confirmation("send", DRAFT, "test", fingerprint=FP)
        args = argparse.Namespace(draft_id=DRAFT, send_after="2030-04-21T09:00",
                                  description="Eli follow-up",
                                  ledger_id=None, confirm_token=token)
        seen = {}

        def fake_run(cmd, **kw):
            seen["cmd"] = cmd
            return type("P", (), {"stdout": "{}", "stderr": ""})()

        buf = io.StringIO()
        with patch("subprocess.run", side_effect=fake_run), \
             patch.object(ga.graph, "draft_fingerprint", return_value=FP), \
             redirect_stdout(buf):
            ga.cmd_schedule_send(args)
        flag = [c for c in seen["cmd"] if c.startswith("--confirm-token=")]
        assert flag, seen["cmd"]
        assert f"--fingerprint={FP}" in seen["cmd"]
        minted = flag[0].split("=", 1)[1]
        assert S.verify_send_token(minted, DRAFT, "2030-04-21T09:00", fingerprint=FP)
        # ...and it is useless for any other draft, time or content
        assert not S.verify_send_token(minted, "AAMkOther=", "2030-04-21T09:00", fingerprint=FP)
        assert not S.verify_send_token(minted, DRAFT, "2020-01-01T00:00", fingerprint=FP)
        assert not S.verify_send_token(minted, DRAFT, "2030-04-21T09:00",
                                       fingerprint=OTHER_FP)


def test_schedule_send_refuses_a_draft_changed_since_the_card():
    from unittest.mock import patch
    import argparse
    import graph_actions as ga
    with _sandbox() as (tmp, _posts):
        ga.PENDING_CONFIRMS_FILE = tmp / "pending-confirmations.json"
        ga.PENDING_CONFIRMS_LOCK = tmp / "pending-confirmations.lock"
        token = ga._create_confirmation("send", DRAFT, "test", fingerprint=FP)
        args = argparse.Namespace(draft_id=DRAFT, send_after="2030-04-21T09:00",
                                  description="x", ledger_id=None, confirm_token=token)
        buf = io.StringIO()
        with patch("subprocess.run") as run, \
             patch.object(ga.graph, "draft_fingerprint", return_value=OTHER_FP), \
             redirect_stdout(buf):
            ga.cmd_schedule_send(args)
        assert not run.called, "a changed draft was queued"
        assert json.loads(buf.getvalue())["status"] == "changed"


def test_schedule_send_refuses_without_the_key_and_keeps_the_token():
    from unittest.mock import patch
    import argparse
    import graph_actions as ga
    with _sandbox(with_key=False) as (tmp, _posts):
        ga.PENDING_CONFIRMS_FILE = tmp / "pending-confirmations.json"
        ga.PENDING_CONFIRMS_LOCK = tmp / "pending-confirmations.lock"
        token = ga._create_confirmation("send", DRAFT, "test")
        args = argparse.Namespace(draft_id=DRAFT, send_after="2030-04-21T09:00",
                                  description="x", ledger_id=None,
                                  confirm_token=token)
        buf = io.StringIO()
        with patch("subprocess.run") as run, redirect_stdout(buf):
            ga.cmd_schedule_send(args)
        assert not run.called
        assert json.loads(buf.getvalue())["status"] == "blocked"
        # the user's one-time approval was not burned by our own misconfiguration
        assert token in ga._load_pending()


def test_check_keeps_an_entry_the_send_did_not_send():
    """send_draft answers "error" when another edit holds the draft lock (or
    any other failure that sent nothing). The entry stays queued, the ledger
    row stays open, and the owner is told it is tried again."""
    with _sandbox() as (_tmp, posts):
        tok = S.make_send_token(DRAFT, WHEN, FP)
        S._save_sends([_entry(tok)])
        with _fake_graph_client(result={"status": "error", "error": "draft is busy"}) as fake:
            out = _run_check()
        assert fake.calls == [(DRAFT, tok)]
        assert out["sent"] == 0 and out["remaining"] == 1
        assert len(S._load_sends()) == 1
        assert any("not sent yet" in p for p in posts), posts


@contextmanager
def _scratch_ledger(tmp, rows, named_now):
    """A scratch ledger with open task `rows`; the owner's record of the
    draft names `named_now` at the time the send goes out."""
    import sqlite3
    import ledger
    db_path = tmp / "state" / "obligations-ledger.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(ledger.SCHEMA)
    for m in ledger.MIGRATIONS:
        try:
            conn.execute(m)
        except sqlite3.OperationalError:
            pass
    now = "2026-11-20T17:00:00Z"
    for rid, desc in rows:
        conn.execute("INSERT INTO ledger (id, type, status, description, conversation_id, "
                     "source_message_id, date_identified, last_action, metadata, created_at, "
                     "updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                     (rid, "task", "open", desc, "", "", now, "", "{}", now, now))
    conn.commit()
    conn.close()
    old = (ledger.DB_PATH, S._owner_rows, ledger._row_written)
    ledger.DB_PATH = db_path
    ledger._row_written = lambda rid, created: None
    S._owner_rows = lambda draft_id: list(named_now) if draft_id == DRAFT else []
    try:
        yield ledger
    finally:
        ledger.DB_PATH, S._owner_rows, ledger._row_written = old


def _bound(tok, rows, **extra):
    """A queue entry as the Schedule click writes it: its rows, signed, and
    the owner's record of that click."""
    sig = S.rows_signature(tok, rows)
    assert S.note_press(extra.get("draft_id", DRAFT), sig)
    return _entry(tok, rows=list(rows), rows_sig=sig, **extra)


THREE = (("task-named", "Send the agenda"), ("task-staged", "Renew the parking permit"),
         ("task-later", "Pay the conference fee"))


def test_a_sent_entry_closes_the_rows_the_click_bound_and_proposes_the_rest():
    """The rows a scheduled send closes are the rows the owner's click
    bound to it. Before, the send closed every row the owner's record of
    the draft named when it went out, so a row a lane named on a draft
    verb after the click closed with no word of the owner's. A row named
    after the click, and a row only the queue entry names (from the file
    the resident staged), are proposed for his tap."""
    import closure
    with _sandbox() as (tmp, _posts):
        with _scratch_ledger(tmp, THREE, ["task-named", "task-later"]) as ledger:
            tok = S.make_send_token(DRAFT, WHEN, FP)
            S._save_sends([_bound(tok, ["task-named"], ledger_id="task-staged")])
            with _fake_graph_client():
                out = _run_check()
            assert out["sent"] == 1
            named, staged, later = (ledger.get_entry(r) for r in
                                    ("task-named", "task-staged", "task-later"))
        assert named["status"] == "completed"
        assert named["closed_by"]["signal"] == "linked_scheduled_send"
        for row in (staged, later):
            assert row["status"] == "open"
            assert row["close_proposal"]["signal"] == "linked_scheduled_send"
            assert row["close_proposal"]["why"] == S.STAGED_ROW_WHY
        assert closure.LINKED_SIGNALS >= {"linked_scheduled_send"}


def test_a_row_list_edited_in_the_queue_file_closes_nothing():
    """The queue file is the resident's to write. A list that no longer
    matches its signature (a row added, or the list and signature of
    another entry) binds no row: the mail still goes out, as the owner
    approved, and each row is proposed."""
    with _sandbox() as (tmp, _posts):
        with _scratch_ledger(tmp, THREE, ["task-named"]) as ledger:
            tok = S.make_send_token(DRAFT, WHEN, FP)
            good = _bound(tok, ["task-named"])
            other = S.make_send_token(DRAFT, "2021-02-02T00:00", FP)
            for bad in ({**good, "rows": ["task-named", "task-later"]},
                        {**good, "rows": ["task-later"]},
                        {**good, "rows": "task-named"},
                        {**good, "rows_sig": S.rows_signature(other, ["task-named"])},
                        {**good, "rows_sig": 7}):
                assert S.signed_rows(bad) is None, bad
            assert S.signed_rows(good) == ["task-named"]
            S._save_sends([{**good, "rows": ["task-named", "task-later"]}])
            with _fake_graph_client() as fake:
                out = _run_check()
            assert out["sent"] == 1 and len(fake.calls) == 1
            named, later = ledger.get_entry("task-named"), ledger.get_entry("task-later")
        assert named["status"] == "open" and named["close_proposal"]["why"] == S.STAGED_ROW_WHY
        assert later["status"] == "open" and "close_proposal" not in later


def test_home_hears_of_a_scheduled_send_only_when_its_mail_went_out():
    """The press queues the mail; the send, days later, gives the "Sent"
    line on the rows its card named. A send with no clear answer, a refused
    one and an entry with an edited list give none, and a new press on the
    draft starts again."""
    with _sandbox() as (tmp, _posts):
        with _scratch_ledger(tmp, THREE, ["task-named"]):
            tok = S.make_send_token(DRAFT, WHEN, FP)
            good = _bound(tok, ["task-named"])
            assert S.sent_rows() == [], "queued is not sent"
            for result in ({"status": "unsure"}, {"status": "blocked"}, {"status": "changed"}):
                S._save_sends([dict(good)])
                with _fake_graph_client(result):
                    _run_check()
                assert S.sent_rows() == [], result
            S._save_sends([{**good, "rows": ["task-named", "task-later"]}])
            with _fake_graph_client():
                assert _run_check()["sent"] == 1
            assert S.sent_rows() == []
            S._save_sends([dict(good)])
            before = time.time()
            with _fake_graph_client():
                assert _run_check()["sent"] == 1
            (row,) = S.sent_rows()
            assert row["rows"] == ["task-named"] and before <= row["at"] <= time.time()
            assert S.signed_rows(good) == ["task-named"], "the click's record stays"
            _bound(tok, ["task-named"])
            assert S.sent_rows() == []
            (Path(os.environ["EA_PRIVATE_DIR"]) / S.PRESS_FILE).write_text("not json")
            assert S.sent_rows() == []


def test_home_hears_of_a_row_the_card_named_and_the_send_does_not_close():
    """A row the item's turn bound to the draft is on the card and not in the
    signed list: the send leaves it open with no proposal, and Home still
    says that the mail went."""
    with _sandbox() as (tmp, _posts):
        with _scratch_ledger(tmp, THREE, []) as ledger:
            tok = S.make_send_token(DRAFT, WHEN, FP)
            assert S.note_card(DRAFT, ["task-named", "not a row"])
            S._save_sends([_bound(tok, [])])
            assert S.sent_rows() == [], "queued is not sent"
            with _fake_graph_client():
                assert _run_check()["sent"] == 1
            assert [r["rows"] for r in S.sent_rows()] == [["task-named"]]
            row = ledger.get_entry("task-named")
        assert row["status"] == "open" and "close_proposal" not in row
        # The next click on the draft starts again, and the list the newest
        # click signed stays until the queue has the next one.
        old = _bound(tok, ["task-later"])
        assert S.note_card(DRAFT, ["task-staged"])
        assert S.sent_rows() == [] and S.signed_rows(old) == ["task-later"]


def test_where_a_draft_stands_in_the_queue():
    """Reply reads it: a draft that waits is not written again, and one that
    went out is known to have, also when its card named no row."""
    with _sandbox() as (tmp, _posts):
        with _scratch_ledger(tmp, THREE, []):
            assert S.where_it_stands(DRAFT) == ("", "")
            S._save_sends([_bound(S.make_send_token(DRAFT, WHEN, FP), [])])
            assert S.where_it_stands(DRAFT) == ("scheduled", WHEN)
            assert S.where_it_stands("another") == ("", "")
            with _fake_graph_client():
                assert _run_check()["sent"] == 1
            assert S.where_it_stands(DRAFT) == ("sent", "") and S.sent_rows() == []
            S.SENDS_FILE.write_text("not json")
            try:
                S.where_it_stands(DRAFT)
            except ValueError:
                pass
            else:
                raise AssertionError("a queue that cannot be read does not say that the draft is free")


def _add(when, fp=FP):
    import argparse
    out = io.StringIO()
    with redirect_stdout(out):
        S.cmd_add(argparse.Namespace(draft_id=DRAFT, send_after=when, description="Agenda", ledger_id=None,
                                     confirm_token=S.make_send_token(DRAFT, when, fp), fingerprint=fp,
                                     closes=[], rows_sig=""))
    return json.loads(out.getvalue())


def test_a_second_press_hears_when_the_queued_mail_goes_out():
    """The same mail in the queue is the answer `already`, with its own time
    and the queue as it was. An entry that `check` never sends (other
    content, or no valid signature) is not called scheduled."""
    first, second = "2030-04-21T09:00", "2030-04-22T09:00"
    with _sandbox():
        assert _add(first)["status"] == "scheduled"
        assert _add(second) == {"status": "already", "send_after": first}
        (kept,) = S._load_sends()
        assert kept["send_after"] == first
        got = _add(second, "sha256:other")
        assert "status" not in got and "earlier version" in got["error"]
        for bad in ({"send_after": second}, {"confirm_token": "pre-approved:x"}, {"send_after": None},
                    {"fingerprint": "sha256:other"}):
            S._save_sends([{**kept, **bad}])
            got = _add(second)
            assert "status" not in got and "earlier version" in got["error"], bad


def test_an_entry_queued_before_lists_were_signed_still_sends_and_proposes_its_rows():
    with _sandbox() as (tmp, _posts):
        with _scratch_ledger(tmp, THREE, ["task-named"]) as ledger:
            tok = S.make_send_token(DRAFT, WHEN, FP)
            S._save_sends([_entry(tok, ledger_id="task-staged")])
            with _fake_graph_client():
                out = _run_check()
            assert out["sent"] == 1
            named, staged = ledger.get_entry("task-named"), ledger.get_entry("task-staged")
        assert named["status"] == "open" and staged["status"] == "open"
        assert named["close_proposal"]["signal"] == "linked_scheduled_send"
        assert staged["close_proposal"]["signal"] == "linked_scheduled_send"


def test_the_schedule_click_signs_the_rows_the_draft_names_then():
    """schedule-send binds the rows the owner's record of the draft names
    at the click, no wider than the rows the card held when it went up,
    and `add` stores what check then verifies."""
    from unittest.mock import patch
    import argparse
    import graph_actions as ga
    with _sandbox() as (tmp, _posts):
        ga.PENDING_CONFIRMS_FILE = tmp / "pending-confirmations.json"
        ga.PENDING_CONFIRMS_LOCK = tmp / "pending-confirmations.lock"
        for card_rows, want, shown in (
                (None, ["task-named", "task-later"], ["task-named", "task-later"]),
                (json.dumps(["task-named", "task-bound"]), ["task-named"], ["task-named", "task-bound"]),
                ("not json", [], [])):
            token = ga._create_confirmation("send", DRAFT, "test", fingerprint=FP)
            args = argparse.Namespace(draft_id=DRAFT, send_after="2030-04-21T09:00",
                                      description="Agenda", ledger_id=None, confirm_token=token,
                                      card_rows=card_rows)
            seen = {}

            def fake_run(cmd, **kw):
                seen["cmd"] = cmd
                # On record before the queue step, which may never answer.
                assert S._presses()[DRAFT]["shown"] == shown
                return type("P", (), {"stdout": '{"status": "scheduled"}', "stderr": ""})()

            with patch("subprocess.run", side_effect=fake_run), \
                 patch.object(ga.graph, "draft_fingerprint", return_value=FP), \
                 patch.object(ga._draft_events, "owner_ledger_ids",
                              return_value=["task-named", "task-later"]), \
                 redirect_stdout(io.StringIO()):
                ga.cmd_schedule_send(args)
            flags = dict(c.split("=", 1) for c in seen["cmd"]
                         if c.startswith(("--confirm-token=", "--rows-sig=")))
            closes = [c.split("=", 1)[1] for c in seen["cmd"] if c.startswith("--closes=")]
            assert closes == want, (card_rows, closes)
            assert S._presses()[DRAFT]["shown"] == shown, "the card's rows, only for Home"
            entry = {"draft_id": DRAFT, "confirm_token": flags["--confirm-token"], "rows": closes,
                     "rows_sig": flags["--rows-sig"]}
            assert S.signed_rows(entry) == want
            assert S.signed_rows({**entry, "rows": closes + ["task-extra"]}) is None
        # `add` keeps the list and its signature in the entry
        tok = S.make_send_token(DRAFT, "2030-04-21T09:00", FP)
        add = argparse.Namespace(draft_id=DRAFT, send_after="2030-04-21T09:00", description="Agenda",
                                 ledger_id=None, confirm_token=tok, fingerprint=FP,
                                 closes=["task-named"], rows_sig=S.rows_signature(tok, ["task-named"]))
        with redirect_stdout(io.StringIO()):
            S.cmd_add(add)
        assert S.note_press(DRAFT, add.rows_sig)
        assert S.signed_rows(S._load_sends()[0]) == ["task-named"]


def test_a_list_signed_at_an_earlier_click_on_the_same_draft_binds_nothing():
    """The credential is the same for the same draft, time and content, so
    the list of an earlier click (cancelled since) would verify on the
    entry of a later, narrower one. Only the list the newest click signed
    counts, by the owner's own record; with no record, none does."""
    with _sandbox() as (tmp, _posts):
        tok = S.make_send_token(DRAFT, WHEN, FP)
        wide = _bound(tok, ["task-named", "task-later"])
        assert S.signed_rows(wide) == ["task-named", "task-later"]
        narrow = _bound(tok, ["task-named"])
        assert S.signed_rows(narrow) == ["task-named"]
        assert S.signed_rows({**narrow, "rows": wide["rows"], "rows_sig": wide["rows_sig"]}) is None
        mode = (Path(os.environ["EA_PRIVATE_DIR"]) / S.PRESS_FILE).stat().st_mode & 0o777
        assert mode == 0o600
        (Path(os.environ["EA_PRIVATE_DIR"]) / S.PRESS_FILE).unlink()
        assert S.signed_rows(narrow) is None


def test_the_bot_hands_the_cards_rows_to_the_schedule_click():
    """The bot gives schedule-send the rows its registry kept when the
    card went up, and an empty list for a card with none on record, so a
    row the draft came to name between the card and the click is never
    signed."""
    src = (HERE.parent / "preprocessor" / "chatbot" / "send.py").read_text()
    body = src[src.index("def _execute_schedule_send("):]
    body = body[:body.index("\ndef ", 10)]
    assert 'card_rows = row.get("rows") if fingerprint and isinstance(row.get("rows"), list) else []' in body
    assert 'cmd.append(f"--card-rows={json.dumps(card_rows)}")' in body
    assert "if card_rows is not None" not in body
    # What that flag does at the click, for each shape the registry holds.
    from unittest.mock import patch
    import graph_actions as ga
    with patch.object(ga._draft_events, "owner_ledger_ids", return_value=["task-named", "task-later"]):
        assert ga._schedule_rows(DRAFT, json.dumps(["task-named"])) == ["task-named"]
        assert ga._schedule_rows(DRAFT, json.dumps([])) == []
        assert ga._schedule_rows(DRAFT, None) == ["task-named", "task-later"]
