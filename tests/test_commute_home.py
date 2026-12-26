"""The commute's place in Home and the web chat: the web block's
`home.commute` switch (off by default, kept through a Settings save and
never shown there), Home's tick handing the morning pick to commute.tick,
the server call that prepares a batch's text for Copy for Claude (and
its refusal for a device below "all"), and item_context's `commute`
purpose: the keep level's view, or every part at full by the owner-side
`handoff_reads`, never by a caller's word."""
from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import commute  # noqa: E402
import home_fixtures as F  # noqa: E402
import home_screen as H  # noqa: E402
import item_context as ic  # noqa: E402
import owner_trust  # noqa: E402
import remote_llm  # noqa: E402
from test_home_screen import FakeFE  # noqa: E402
from test_web_frontend import call, make, owner  # noqa: E402

CARD = {"show": True, "title": "For your commute",
        "under": "About 15 minutes with Claude. Pick one. Tacitus does the work after.",
        "lines": [{"n": 1, "line": "Your points for 2 letters: Dana Reyes and Lee Park. About 10 minutes.",
                   "state": "prepared", "left_out": "", "button": "Copy for Claude",
                   "file": {"id": "owner-commute-x", "name": "commute-letter-points-2026-12-01.txt",
                            "mimetype": "text/plain; charset=utf-8", "size": 900}}],
        "said": [], "again": None, "wait": "Getting it ready. This takes a few seconds.",
        "copied": "Copied. Open Claude, paste it, then start voice.", "not_today": "Not today", "started": ""}


def test_the_switch_is_off_by_default_and_never_on_the_settings_page():
    assert "commute" not in H.home_settings({})
    assert "commute" not in H.home_settings({"home": {"commute": "loud"}})
    assert H.home_settings({"home": {"commute": "shadow"}})["commute"] == "shadow"
    on = H.home_settings({"home": {"commute": "on"}})
    assert on["commute"] == "on" and "commute" not in H._page(on)


def test_a_settings_save_keeps_the_switch(monkeypatch):
    import web_notify_settings as wns
    block = {"web": {"home": {"tone": "dry", "commute": "shadow"}}}
    monkeypatch.setattr(wns, "_rewrite", lambda change, what: change(block))
    fe = FakeFE()
    fe.cfg = dict(block["web"])
    fe.home = H.Home(fe, sources=lambda tz: F.sources(), background=False)
    H.HomeSettings(fe).save({"briefing": "post"})
    assert block["web"]["home"]["commute"] == "shadow"


class FakeCommute:
    def __init__(self):
        self.calls = []

    def tick(self, mode, **kw):
        self.calls.append(("tick", mode, kw))

    def ready(self, now, **kw):
        self.calls.append(("ready", kw["store"], kw["channel"], kw["changed"]))
        return {"built": [], "gone": [], "removed": []}

    def orders(self):
        self.calls.append(("orders",))

    def sweep(self, now, store):
        self.calls.append(("sweep", store))
        return []

    def prepare(self, n, **kw):
        self.calls.append(("prepare", n, kw.get("channel"), kw.get("tap")))
        return {"ok": True, "file": {"id": "f3", "name": "commute-answers-2026-12-01.txt",
                                     "mimetype": "text/plain; charset=utf-8", "size": 10}}

    def act(self, n, what, **kw):
        self.calls.append((what, n))
        return {"ok": True, "said": "Not today. The list comes back tomorrow."}

    def card(self, now):
        return dict(CARD)


def test_homes_tick_hands_the_morning_pick_to_the_commute(monkeypatch):
    cm = FakeCommute()
    monkeypatch.setattr(H, "_commute", lambda: cm)
    monkeypatch.setattr(H, "_live_web_block", lambda: None)
    fe = FakeFE()
    home = H.Home(fe, clock=lambda: F.at(7, 30), sources=lambda tz: F.sources(), background=False)
    home.tick()
    home.tick()
    assert cm.calls == [("sweep", fe.store)]                # off: the day's sweep of unsent files, once
    cm.calls.clear()
    home.settings["commute"] = "shadow"
    home.tick()
    (what, mode, kw), = cm.calls
    assert (what, mode, kw["home_mode"]) == ("tick", "shadow", "normal") and kw["briefed"] is False
    fe.store.home_set("report:morning-briefing", {"text": "The briefing.", "at": F.at(6, 45)})
    home.tick()
    assert cm.calls[-1][2]["briefed"] is True


def test_a_change_to_the_switch_needs_no_restart(monkeypatch):
    cm = FakeCommute()
    monkeypatch.setattr(H, "_commute", lambda: cm)
    live = {"web": {"home": {}}}
    monkeypatch.setattr(H, "_live_web_block", lambda: live["web"])
    fe = FakeFE()
    home = H.Home(fe, clock=lambda: F.at(7, 30), sources=lambda tz: F.sources(), background=False)
    home.tick()
    assert [c[0] for c in cm.calls] == ["sweep"]
    cm.calls.clear()
    live["web"] = {"home": {"commute": "shadow"}}                     # chat.json edited by hand
    home.tick()
    assert [c[:2] for c in cm.calls] == [("tick", "shadow")]
    live["web"] = {"home": {"commute": "off"}}
    home.tick()
    assert len(cm.calls) == 1 and "commute" not in home.settings
    # another process reads no file: Home keeps what it holds
    monkeypatch.setattr(H, "_live_web_block", lambda: None)
    home.settings["commute"] = "on"
    assert home.commute_mode() == "on"


def test_the_server_call_prepares_starts_and_hides_only_when_on(monkeypatch):
    cm = FakeCommute()
    monkeypatch.setattr(H, "_commute", lambda: cm)
    monkeypatch.setattr(H, "_live_web_block", lambda: None)
    fe = FakeFE()
    fe.owner_id = "U1"
    fe.dm_channel = lambda uid: "D-owner"
    home = H.Home(fe, clock=lambda: F.at(7, 30), sources=lambda tz: F.sources(), background=False)
    assert home.commute("prepare", 1) == {"ok": False, "said": "The commute is not turned on."}
    assert home.commute_card() == {"show": False, "lines": []}
    home.settings["commute"] = "on"
    assert home.commute("prepare", 1)["file"]["name"].endswith(".txt")
    assert home.commute("not_today", 0)["ok"]
    assert cm.calls == [("prepare", 1, "D-owner", True), ("not_today", 0)]
    assert fe.changed == 2                                  # Home is read again after each


class RouteHome:
    def __init__(self):
        self.calls = []

    def payload(self, tz="", checkin=False, full=""):
        return {"greeting": {"text": "Morning."}, "commute": dict(CARD)}

    def tick(self):
        return {}

    def commute(self, act, n):
        self.calls.append((act, n))
        return {"ok": True, "commute": "commute-x", "file": {"id": "f9", "name": "c.txt",
                                                            "mimetype": "text/plain; charset=utf-8", "size": 5}}

    def commute_card(self):
        return dict(CARD)


@pytest.fixture
def served(tmp_path):
    f = make(tmp_path)
    f.home = RouteHome()
    f.start()
    yield f
    f.stop()


def test_the_endpoint_answers_with_the_text_for_the_copy(served):
    status, _h, raw = owner(served, "GET", "/api/home/commute")
    assert status == 200 and json.loads(raw)["title"] == "For your commute"
    status, _h, raw = owner(served, "POST", "/api/home/commute", {"act": "prepare", "batch": 2})
    got = json.loads(raw)
    assert status == 200 and got["file"] == {"id": "f9", "name": "c.txt", "mimetype": "text/plain; charset=utf-8",
                                              "size": 5}
    assert served.home.calls == [("prepare", 2)]
    for bad in ({"act": "send", "batch": 1}, {"act": "prepare", "batch": "1"}, {"act": "prepare", "batch": 99},
                {"act": "prepare", "batch": True}):
        assert owner(served, "POST", "/api/home/commute", bad)[0] == 400
    deny = {"X-Tacitus-Relay": "0123456789abcdef", "X-Tacitus-Relay-Cards": "deny"}
    assert owner(served, "POST", "/api/home/commute", {"act": "prepare", "batch": 1}, deny)[0] == 403
    assert call(served, "POST", "/api/home/commute", {"act": "prepare", "batch": 1})[0] in (401, 403)
    assert served.home.calls == [("prepare", 2)]


def test_a_commute_text_opens_only_where_a_choice_on_home_may_be_made(served):
    """Every reader of /api/files is signed in as the owner (his tailnet
    login or the pair cookie); the relay client adds that cookie for every
    approved device, and a device paired on the relay's origin or the
    hosted copy runs code the bot does not serve. A commute text goes to
    none of those below "all"; any other file is as before."""
    store = served.store
    commute = store.add_file("owner-commute-Zq8vYtqk3e0_x7Rr1pPf2a9b", "D", "commute-answers-2026-12-01.txt",
                             b"TACITUS COMMUTE", "text/plain; charset=utf-8")
    plain = store.add_file(None, "D", "notes.md", b"# Notes", "text/markdown")
    deny = {"X-Tacitus-Relay": "0123456789abcdef", "X-Tacitus-Relay-Cards": "deny"}
    allow = {"X-Tacitus-Relay": "0123456789abcdef", "X-Tacitus-Relay-Cards": "allow"}
    url = f"/api/files/{commute['id']}"
    assert owner(served, "GET", url)[0] == 200
    assert owner(served, "GET", url, headers=allow)[0] == 200
    status, _h, raw = owner(served, "GET", url, headers=deny)
    assert status == 403 and b"COMMUTE" not in raw
    assert owner(served, "GET", f"/api/files/{plain['id']}", headers=deny)[0] == 200
    assert call(served, "GET", url)[0] == 401                         # not signed in as the owner


def test_homes_tick_with_the_commute_on_makes_its_files_ahead(monkeypatch):
    cm = FakeCommute()
    monkeypatch.setattr(H, "_commute", lambda: cm)
    monkeypatch.setattr(H, "_live_web_block", lambda: None)
    fe = FakeFE()
    fe.owner_id = "U1"
    fe.dm_channel = lambda uid: "D-owner"
    home = H.Home(fe, clock=lambda: F.at(7, 30), sources=lambda tz: F.sources(), background=False)
    home.settings["commute"] = "on"
    home.tick()
    assert [c[0] for c in cm.calls] == ["tick", "ready"]
    _what, store, channel, changed = cm.calls[1]
    assert store is fe.store and channel == "D-owner" and changed == home.changed


def _src(hour, minute=0, state="normal", card=CARD):
    src = F.work_hours(F.sources(state))                    # his work day runs 08:00 to 17:30
    src.now = F.at(hour, minute)
    src.commute = card
    return src


def test_homes_payload_carries_the_card_on_a_normal_morning_and_never_away():
    """Where the card shows is the commute's own window (commute.card's
    `show`); Today adds only that a trip or a vacation has no commute."""
    with F.on(date(2026, 12, 1)):
        assert H.build(_src(7, 30))["commute"] == CARD                        # before his day begins: the commute
        assert H.build(_src(10, 30))["commute"] == CARD
        assert H.build(_src(18, 0, card={**CARD, "show": False}))["commute"] is None  # past its window
        assert H.build(_src(7, 30, "travel"))["commute"] is None
        assert H.build(_src(7, 30, "vacation"))["commute"] is None
        assert H.build(_src(7, 30, card={**CARD, "show": False}))["commute"] is None
        assert H.build(_src(7, 30, card={}))["commute"] is None


def test_homes_own_payload_reads_the_card_only_with_the_commute_on(monkeypatch):
    cm = FakeCommute()
    monkeypatch.setattr(H, "_commute", lambda: cm)
    monkeypatch.setattr(H, "_live_web_block", lambda: None)
    with F.on(date(2026, 12, 1)):
        fe = FakeFE()
        home = H.Home(fe, clock=lambda: F.at(10, 30), sources=lambda tz: F.work_hours(F.sources()),
                      background=False)
        assert home.payload()["commute"] is None
        home.settings["commute"] = "on"
        home._cache.clear()
        assert home.payload()["commute"] == CARD


def test_the_commute_waits_while_claude_is_not_set_up_and_comes_back(monkeypatch):
    """The front end's one answer (claude_on, a conversation's Claude button)
    decides: no card, no pick and no text made."""
    cm = FakeCommute()
    cm.NEEDS_CLAUDE = commute.NEEDS_CLAUDE
    monkeypatch.setattr(H, "_commute", lambda: cm)
    monkeypatch.setattr(H, "_live_web_block", lambda: {"home": {"commute": "on"}})
    src = F.work_hours(F.sources())
    with F.on(date(2026, 12, 1)):
        fe = FakeFE()
        fe.owner_id, fe.dm_channel = "U1", lambda uid: "D-owner"
        fe.claude_on = lambda: False
        home = H.Home(fe, clock=lambda: F.at(7, 30), sources=lambda tz: src, background=False)
        assert home.tick()["commute"] is None
        assert home.commute_mode() == "off" and home.commute_card() == {"show": False, "lines": []}
        assert home.commute("prepare", 1) == {"ok": False, "said": commute.NEEDS_CLAUDE}
        assert [c[0] for c in cm.calls] == ["sweep", "orders"]        # no pick, no text
        assert home._live_sources("").commute_on is False             # no For my commute on an opened item
        cm.calls.clear()
        fe.claude_on = lambda: True                                   # set up later, no restart
        home._cache.clear()
        assert home.tick()["commute"] == CARD
        assert [c[0] for c in cm.calls] == ["tick", "ready"]
        assert home.commute("prepare", 1)["ok"]
        assert home._live_sources("").commute_on is True
        monkeypatch.setattr(H, "_live_web_block", lambda: {"home": {}})
        fe.claude_on = lambda: False
        assert home.commute("prepare", 1)["said"] == "The commute is not turned on."


def test_the_command_line_says_why_nothing_shows(monkeypatch, capsys):
    import model_routing
    snap = type("Snap", (), {"full": False})()
    monkeypatch.setattr(commute, "live_snap", lambda **kw: snap)
    monkeypatch.setattr(commute, "candidates", lambda *a: [])
    monkeypatch.setattr(commute, "pick", lambda *a, **kw: [])
    monkeypatch.setattr(commute, "load_record", dict)

    def unread(_model):
        raise model_routing.SetUpUnread("not read", "not read")
    codex_alone, claude_alone = (lambda m: m == "codex"), (lambda m: m == model_routing.BASE)
    for answer, note in ((codex_alone, True), (claude_alone, False), (unread, False)):
        monkeypatch.setattr(model_routing, "is_set_up", answer)
        commute._show(F.at(7, 30), False)
        assert (commute.NEEDS_CLAUDE in capsys.readouterr().out) is note
        commute._show(F.at(7, 30), True)
        assert json.loads(capsys.readouterr().out).get("note") == (commute.NEEDS_CLAUDE if note else None)


def test_a_device_that_may_not_open_the_file_gets_no_card(served):
    status, _h, raw = owner(served, "GET", "/api/home")
    assert status == 200 and json.loads(raw)["commute"] == CARD
    for refused in ({"X-Tacitus-Relay": "0123456789abcdef", "X-Tacitus-Relay-Cards": "deny"},
                    {"X-Tacitus-Relay": "0123456789abcdef"}):
        got = json.loads(owner(served, "GET", "/api/home", headers=refused)[2])
        assert got["commute"] is None and got["greeting"] == {"text": "Morning."}
        assert json.loads(owner(served, "GET", "/api/home/commute", headers=refused)[2])["show"] is False
    allow = {"X-Tacitus-Relay": "0123456789abcdef", "X-Tacitus-Relay-Cards": "allow"}
    assert json.loads(owner(served, "GET", "/api/home", headers=allow)[2])["commute"] == CARD


def test_the_web_store_takes_a_file_out_with_its_bytes(served):
    store = served.store
    row = store.add_file("owner-commute-Zq8vYtqk3e0_x7Rr1pPf2a9b", "D", "commute-plan-2026-12-01.txt",
                         b"TACITUS COMMUTE", "text/plain; charset=utf-8")
    disk = Path(row["path"])
    assert disk.exists() and store.remove_file(row["id"]) is True
    assert store.file(row["id"]) is None and not disk.exists()
    assert store.remove_file(row["id"]) is False
    assert owner(served, "GET", f"/api/files/{row['id']}")[0] == 404


def _part(name="row", keep="summary", provenance="assistant"):
    return ic.make_part(name, "ledger", {}, keep=keep, provenance=provenance)


def test_the_commute_purpose_reads_each_keep_level_unless_the_owners_setting_says_full(monkeypatch):
    text = _part("mail_text", keep="full", provenance="mail")
    want = {"full": "full", "summary": "summary", "facts": "facts", "local": "fixed line"}
    monkeypatch.setattr(remote_llm, "config", lambda: {"handoff_reads": "off"})
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: True)
    for level, view in want.items():
        assert ic.view(_part(), level, "hosted", "commute") == view
    assert ic.view(text, "full", "hosted", "commute") == "none"
    monkeypatch.setattr(remote_llm, "config", lambda: {"handoff_reads": "full"})
    for level in want:
        assert ic.view(_part(), level, "hosted", "commute") == "full"
        assert ic.view(text, level, "hosted", "commute") == "full"
    # the setting names only the commute's purpose
    assert ic.view(_part(), "local", "hosted", "review") == "fixed line"
    assert ic.view(text, "full", "hosted", "review") == "none"
    # another process never reads it full
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: False)
    assert ic.view(_part(), "local", "hosted", "commute") == "fixed line"
