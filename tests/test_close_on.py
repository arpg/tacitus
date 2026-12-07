"""inbox_as_completion's `close_on` (which mail states close a row) and
`close_moves_mail` (whether a close archives its mail or marks it read)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "preprocessor"))

import ledger  # noqa: E402
import ledger_sync as ls  # noqa: E402


def test_close_on_reads_the_list_and_falls_back_to_enabled():
    assert ls.close_on_of({}) == ls.LEFT_INBOX
    assert ls.close_on_of({"enabled": False}) == frozenset()
    assert ls.close_on_of({"enabled": True, "close_on": ["deleted"]}) == {"deleted"}
    assert ls.close_on_of({"close_on": ["read", "bogus"]}) == {"read"}
    assert ls.close_on_of({"close_on": []}) == frozenset()


def _row(rid="response-x", meta=None):
    # id, description, source_message_id, last_action, conversation_id, date, metadata
    return (rid, "Reply to a colleague", "m1", "", "c1", "2026-12-01T00:00:00Z", meta)


def _quiet(monkeypatch):
    monkeypatch.setattr(ls, "archive_heard", lambda rid: True)
    monkeypatch.setattr(ls, "_archive_predates_row", lambda *a, **k: False)
    monkeypatch.setattr(ls, "_moved_by_ea", lambda *a, **k: False)
    monkeypatch.setattr(ls, "_mark_inbox_seen", lambda *a, **k: False)
    monkeypatch.setattr(ls, "_clear_ea_move", lambda *a, **k: False)


def test_an_archive_is_not_counted_when_close_on_names_only_deleted(monkeypatch):
    _quiet(monkeypatch)
    monkeypatch.setattr(ls, "_left_how", lambda mid: "moved")
    t = ls._Tally()
    outcome, writes = ls._judge(_row(), ls.ARCHIVED, "m1", "", t, frozenset({"deleted"}))
    assert outcome == "not_counted" and writes == [] and t.not_counted == ["response-x"]


def test_read_in_the_inbox_closes_only_mail_seen_unread_before(monkeypatch):
    _quiet(monkeypatch)
    marks = {}
    monkeypatch.setattr(ls, "_set_metadata", lambda rid, raw, **f: marks.update(f) or True)
    monkeypatch.setattr(ls, "_is_read", lambda mid: False)
    t = ls._Tally()
    outcome, writes = ls._judge(_row(), ls.IN_INBOX, "m1", "", t, frozenset({"read"}))
    assert outcome == "in_inbox" and marks == {"inbox_unread_seen": True}
    # Read now, but this row was never seen unread: no close.
    monkeypatch.setattr(ls, "_is_read", lambda mid: True)
    outcome, _ = ls._judge(_row(), ls.IN_INBOX, "m1", "", ls._Tally(), frozenset({"read"}))
    assert outcome == "in_inbox"


def test_read_in_the_inbox_is_ignored_without_read_in_close_on(monkeypatch):
    _quiet(monkeypatch)
    monkeypatch.setattr(ls, "_is_read", lambda mid: (_ for _ in ()).throw(AssertionError("read")))
    outcome, _ = ls._judge(_row(meta='{"inbox_unread_seen": true}'), ls.IN_INBOX, "m1", "",
                           ls._Tally(), frozenset({"deleted"}))
    assert outcome == "in_inbox"


def test_a_close_marks_read_in_place_when_close_moves_mail_is_off(monkeypatch):
    calls = []
    monkeypatch.setattr(ledger, "_close_moves_mail", lambda: False)
    monkeypatch.setattr(ledger, "_archive_email", lambda mid: calls.append(("archive", mid)))
    monkeypatch.setattr(ledger, "_archive_conversation", lambda cid: calls.append(("archive", cid)))
    monkeypatch.setattr(ledger, "_mark_read", lambda mid, gmail: calls.append(("read", mid)) or
                        {"marked_read": True})
    monkeypatch.setattr(ledger, "_unread_through", lambda cid, mid: ["m0"])
    row = {"id": "response-x", "source_message_id": "m1", "conversation_id": "c1",
           "gmail_thread_id": None, "email_archived": 0}
    out = ledger._archive_after_close(None, row, ["response-x"], False)
    assert calls == [("read", "m1"), ("read", "m0")]
    assert out["email_read"] == {"marked_read": True}


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-q"]))
