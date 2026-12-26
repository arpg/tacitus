"""Two sentences the owner typed again and again, as buttons on a Home item
(docs/webchat.md, The item unfolded): Reply with times on a thread whose
record asks to meet, Send an invite on one whose record carries the one
time they took (home_items.meeting_tap).

Pinned here:
  1. where each shows: one list on, an open reply, a question with a reply
     behind it, or a to-do with a mail thread; Reply with times for a
     request, times they offered or a move, Send an invite for a
     confirmation with one dated time still ahead; never on a kept item,
     a thread the owner answered since, a draft that waits for his Send, a
     row that waits on them, while a note's turn runs, or after that tap's
     turn answered today; with one list off, neither.
  2. where it sits: in the opened item's choices alone, never on the
     folded row; at most one of them, so no row has more than three buttons.
  3. a tap runs Hooks.tap with the item's note_info (and the agreed time
     for an invite), refused while a note's turn runs, and an item that
     does not offer it refuses it.
  4. the bot posts the tap's fixed words in the item's one conversation,
     marked as a tap's and never kept as his typed words, records the
     turn as a note with its tap, and runs one turn whose direction is
     code's: the solver's times for a reply, a staged invite for the
     Create button and no email for an invite.
  5. the quick briefing's next step says the invite comes next once they
     took a time.
Made-up data only."""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import home_fixtures as F  # noqa: E402
import home_items as I  # noqa: E402
import home_screen as H  # noqa: E402
import test_one_list as T  # noqa: E402
from plain_words import JARGON  # noqa: E402
import bot_source  # noqa: E402  (the bot's source, its parts included)


@pytest.fixture(autouse=True)
def no_deeper_module(monkeypatch):
    monkeypatch.setattr(I, "_deeper_mod", lambda: None)


def _iso(days: float) -> str:
    """A time `days` from the fixtures' clock, as a record writes it."""
    return datetime.fromtimestamp(F.at(13, 10) + days * 86400, F.ZONE).replace(microsecond=0).isoformat()


def _src(sched="request", times=None, one=True, **brief) -> H.Sources:
    """One list's afternoon with response-r1's thread record set: its kind
    and the times its latest message from them names."""
    src = T.one_list(cases=[], one_list=one)
    tb = src.rows["response-r1"]["thread_brief"]
    tb.update(scheduling=sched, offered_times=list(times or []), **brief)
    src.replies[0]["scheduling"] = sched
    return src


def _ids(it: dict) -> list[str]:
    return [c["id"] for c in it["choices"] if c["id"] != "not_mine"]


def test_reply_with_times_shows_where_the_thread_asks_to_meet():
    for sched in ("request", "proposes-times", "reschedule"):
        it = I.item(_src(sched, [_iso(2)] if sched == "proposes-times" else []), "reply:response-r1")
        assert _ids(it) == ["times"], sched
        assert T.acts(it) == ["done", "later", "not_needed"]                             # the row keeps no turn
        assert it["choices"][0] == {"id": "times", "label": "Reply with times", "style": "primary"}
    for sched in ("none", "poll", "cancellation", "booking-link"):
        assert _ids(I.item(_src(sched), "reply:response-r1")) == [], sched


def test_send_an_invite_shows_where_the_record_carries_the_one_time_they_took():
    it = I.item(_src("confirmation", [_iso(2)]), "reply:response-r1")
    assert _ids(it) == ["invite"]
    assert it["choices"][0] == {"id": "invite", "label": "Send an invite", "style": "primary"}
    assert it["brief"]["next"] == I.INVITE_NEXT
    picked = datetime.fromisoformat(_iso(2))
    assert f"They picked {picked:%A} at {picked.hour % 12 or 12}:{picked:%M} {picked:%p}." in it["brief"]["standing"]
    for times in ([], [_iso(2), _iso(3)], [_iso(-1)], [_iso(2)[:10]], ["next Tuesday"]):
        it = I.item(_src("confirmation", times), "reply:response-r1")
        assert _ids(it) == [], times                                             # no one time ahead: no invite
        assert it["brief"]["next"] != I.INVITE_NEXT
        assert "times from your calendar" not in it["brief"]["next"]                   # a confirmation asks no times
        assert not any(x.startswith(("They picked", "They offered")) for x in it["brief"]["standing"])


def test_no_invite_is_offered_where_the_calendar_is_only_read(monkeypatch):
    import accounts
    backend = ["graph"]
    monkeypatch.setattr(accounts, "configured", lambda kind, **kw: backend[0] if kind == "calendar" else "graph")

    def tap(src):
        return I.meeting_tap(I.find(src, "reply:response-r1"), src)
    assert tap(_src("confirmation", [_iso(2)])) == "invite"
    backend[0] = "macos"
    assert tap(_src("confirmation", [_iso(2)])) == ""
    assert tap(_src("request")) == "times"                                       # a reply needs no calendar write


def test_the_utc_and_the_local_forms_of_a_time_both_count():
    zulu = datetime.fromtimestamp(F.at(13, 10) + 86400, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    naive = _iso(1)[:19]
    for t in (zulu, naive):
        assert I.agreed_time({"scheduling": "confirmation", "offered_times": [t]}, _src()) == t


def test_neither_shows_where_the_owner_has_nothing_to_tap_for():
    assert _ids(I.item(_src(user_replied_after_latest=True), "reply:response-r1")) == []
    src = _src()
    src.replies[0]["queued"] = {"outcome": "drafted", "draft_id": "d-1"}
    assert _ids(I.item(src, "reply:response-r1")) == []                          # its draft waits for Send
    src = _src()
    src.rows["response-r1"]["keep_level"] = "local"
    src.replies[0]["keep_level"] = "local"
    assert "times" not in _ids(I.item(src, "reply:response-r1"))                 # kept: no model turn from a tap
    off = I.item(_src(one=False), "reply:response-r1")
    assert "times" not in _ids(off) and "invite" not in _ids(off)                # one list off: as before
    src = _src()
    src.rows["response-r1"]["type"] = "waiting"
    assert "times" not in [c["id"] for c in I.choices(I.find(src, "reply:response-r1"), src)]


def test_a_note_at_work_hides_it_and_the_taps_own_answer_hides_it_for_the_day():
    def noted(state, tap=""):
        return T._noted(state, **({"tap": tap} if tap else {}))
    assert _ids(I.item(_with_notes(noted("working")), "reply:response-r1")) == []
    assert _ids(I.item(_with_notes(noted("answered", "times")), "reply:response-r1")) == []
    assert _ids(I.item(_with_notes(noted("drafted", "times")), "reply:response-r1")) == []
    assert _ids(I.item(_with_notes(noted("failed", "times")), "reply:response-r1")) == ["times"]   # again
    assert _ids(I.item(_with_notes(noted("answered")), "reply:response-r1")) == ["times"]          # his own note
    last = I.item(_with_notes(noted("working", "times")), "reply:response-r1")["note"]["last"]
    assert last["tap"] == "times"                                                # the app says "You tapped"


def _with_notes(notes, src=None):
    src = src or _src()
    src.notes = notes
    return src


def test_a_to_do_with_a_meeting_thread_offers_it_and_a_question_without_a_reply_does_not():
    src = _src()
    src.rows["deadline-w1"]["thread_brief"].update(scheduling="request")
    it = I.item(src, "item:deadline-w1")
    assert _ids(it) == ["times"] and T.acts(it) == ["done", "later", "waiting"]
    src.rows["deadline-w1"]["conversation_id"] = ""
    assert _ids(I.item(src, "item:deadline-w1")) == []                           # no mail thread to reply on


def test_no_row_of_any_item_holds_more_than_three_buttons():
    """The folded row (acts) and the opened item's choices are rows of their
    own; the fixed note is at most one button, on the choices' row."""
    for sched, times in (("request", []), ("confirmation", [_iso(2)])):
        src = _src(sched, times)
        src.rows["deadline-w1"]["thread_brief"].update(scheduling=sched, offered_times=times)
        for x in H.build(src)["left"]:
            it = I.item(src, x["ref"])
            if it is None:
                continue
            assert len(it.get("acts") or []) <= 3, x["ref"]
            assert len(it["choices"]) <= 3, (x["ref"], _ids(it))
            assert len([c for c in it["choices"] if c["id"] in I.TAPS]) <= 1


def test_the_words_are_plain():
    for text in (I.TIMES["label"], I.INVITE["label"], I.INVITE_NEXT, *I.TAPS.values()):
        assert not JARGON.search(text), text
        assert "—" not in text and "–" not in text, text
        assert len(text.split()) <= 20


# ── the tap on Home ───────────────────────────────────────────────────

def _home(src):
    h, seen, _clock, fe = T._home(src)
    seen["taps"] = []
    h.hooks.tap = lambda info, which: seen["taps"].append((info, which)) or \
        {"ok": True, "said": "Tacitus is working on it."}
    return h, seen, fe


def test_a_tap_runs_the_hook_with_the_items_note_info():
    h, seen, _fe = _home(_src())
    it = h.item("reply:response-r1")
    got, _after = h.act("reply:response-r1", "times", "", it["version"])
    assert got == {"ok": True, "said": "Tacitus is working on it."}
    ((info, which),) = seen["taps"]
    assert which == "times" and (info["key"], info["lid"], info["conv"], info["reply"]) == \
        ("conv-r1", "response-r1", "conv-r1", True)
    assert "time" not in info and seen["notes"] == [] and seen["drafts"] == []
    when = _iso(2)
    h, seen, _fe = _home(_src("confirmation", [when]))
    got, _after = h.act("reply:response-r1", "invite")
    assert got["ok"] and seen["taps"][0][0]["time"] == when and seen["taps"][0][1] == "invite"


def test_a_tap_the_item_does_not_offer_or_while_a_note_works_starts_nothing():
    h, seen, _fe = _home(_src())
    got, _after = h.act("reply:response-r1", "invite")                           # it asks to meet: no invite
    assert got["said"] == I.NO_CHOICE and seen["taps"] == []
    got, _after = h.act("reply:response-r2", "times")                            # no meeting on it
    assert got["said"] == I.NO_CHOICE and seen["taps"] == []
    h, seen, _fe = _home(_with_notes(T._noted("working")))
    got, _after = h.act("reply:response-r1", "times")
    assert not got["ok"] and seen["taps"] == []
    h, seen, _fe = _home(_src())
    h.hooks.tap = None
    got, _after = h.act("reply:response-r1", "times")
    assert not got["ok"] and "cannot do that" in got["said"]


# ── the bot: the tap's one turn ───────────────────────────────────────

class _TapWeb(T._NoteWeb):
    def web_message(self, channel, text, thread_key, nonce=None, **marks):
        self.calls.setdefault("marks", []).append(marks)
        return super().web_message(channel, text, thread_key, nonce)


def _tap_ns():
    ns, calls, notes, kept, _fe = T._note_ns()
    fe = _TapWeb(calls)
    ns["FRONTEND"] = fe
    return ns, calls, notes, kept, fe


def test_the_bot_posts_the_taps_words_as_a_tap_and_runs_one_turn_for_solver_times():
    ns, calls, notes, _kept, fe = _tap_ns()
    got = ns["_home_tap"](dict(T.ITEM), "times")
    assert got == {"ok": True, "said": "Tacitus is working on it."}
    assert calls["owner"] == [("main", I.TAPS["times"], "p1")]                   # in the item's one conversation
    assert calls["marks"] == [{"tap": True}]                                     # a tap's words, not his typing
    assert "remembered" not in calls                                             # never kept as his typed words
    assert calls["noted"] == [("n1", "")]                                        # and noted as none for a close check
    assert fe.dispatched == 0
    ((channel, thread, msg, prompt, user, reply),) = calls["turns"]
    assert (channel, thread, msg, user, reply) == ("main", "p1", "n1", "U1", True)
    assert "Ledger item response-ana" in prompt and "--ledger-id response-ana" in prompt
    assert "scheduling_engine.py propose-meeting" in prompt and "Never write a time that no solver call" in prompt
    assert "note-reply --id response-ana --outcome drafted" in prompt and "Never send mail" in prompt
    assert "The owner's note (his words" not in prompt                          # no words of his to quote
    (rec,) = ns["_home_notes"]()
    assert rec["tap"] == "times" and rec["state"] == "working" and rec["asked"] == I.TAPS["times"]
    assert not ns["_home_tap"](dict(T.ITEM), "times")["ok"] and len(calls["turns"]) == 1   # one at a time


def test_the_bot_stages_an_invite_for_the_create_button_and_writes_no_email():
    ns, calls, _notes, _kept, _fe = _tap_ns()
    when = "2026-03-05T14:00:00-07:00"
    assert ns["_home_tap"](dict(T.ITEM, time=when), "invite")["ok"]
    ((_c, _t, _m, prompt, _u, _r),) = calls["turns"]
    assert json.dumps(when) in prompt and "pending-event.json" in prompt
    assert '"conversation_id": "conv-ana"' in prompt
    assert "never create the event yourself" in prompt and "Write no email" in prompt
    assert "validate-draft" in prompt
    assert calls["owner"][0][1] == I.TAPS["invite"] and ns["_home_notes"]()[0]["tap"] == "invite"


def test_the_bot_takes_no_tap_on_a_kept_item_an_unknown_tap_or_with_one_list_off():
    ns, calls, _notes, _kept, fe = _tap_ns()
    assert not ns["_home_tap"](dict(T.ITEM, kept="local"), "times")["ok"]
    assert not ns["_home_tap"](dict(T.ITEM), "send")["ok"]
    fe.one_list = False
    assert not ns["_home_tap"](dict(T.ITEM), "times")["ok"]
    assert calls["turns"] == [] and calls["owner"] == []


def test_the_bot_wires_the_hook():
    src = bot_source.text()
    assert "_home_of.hooks.tap = _home_tap" in src
