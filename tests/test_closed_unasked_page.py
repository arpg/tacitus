"""The web app's Settings page "Closed without asking"
(preprocessor/closed_unasked_page.py, /api/settings/closed).

Pinned here:
  1. The page lists every close made without a card in the last 30 days,
     the standing ones first, each by the title Home gives it (a kept item
     by its fixed name), with its evidence in plain words and whether it
     still stands.
  2. Not done reopens a standing close through Home's own reopen, which
     records the veto for the signal; a row that is not a standing close
     is refused, and nothing runs.
  3. Each kind of evidence shows the owner's hand, what it does now and
     what it still needs; a hand saved from the page lands in the owner's
     file through closure_policy.set_hand.
  4. The write path is the owner's alone: a process that is not his
     saves nothing and shows no control, a quiet hand in the resident's
     copy is not taken, the HTTP route needs the owner's sign-in and the
     app's own origin and refuses a relayed save, and the page's code
     reads no staged request.
Made-up data only.
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preprocessor"))
sys.path.insert(1, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import closure  # noqa: E402
import closure_policy as cp  # noqa: E402
import closed_unasked_page as page_mod  # noqa: E402
import home_screen  # noqa: E402
import ledger as ledger_mod  # noqa: E402
from plain_words import JARGON  # noqa: E402

SIG = "llm:reconcile-elsewhere"
NOW = datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture
def ea(tmp_path, monkeypatch):
    d = tmp_path / "ea"
    (d / "state").mkdir(parents=True)
    (d / "config").mkdir()
    priv = tmp_path / "priv"
    priv.mkdir(mode=0o700)
    monkeypatch.setenv("EA_DIR", str(d))
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    monkeypatch.setattr(cp, "_is_owner", lambda: True)
    monkeypatch.setattr(ledger_mod, "DB_PATH", d / "state" / "obligations-ledger.db")
    # the keep check reads the install's mail records: none here
    monkeypatch.setattr(page_mod, "_mark_keep", lambda rows: None)
    cp.forget()
    yield d
    cp.forget()


def _db(ea: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(ea / "state" / "obligations-ledger.db"))
    conn.row_factory = sqlite3.Row
    conn.executescript(ledger_mod.SCHEMA)
    for m in ledger_mod.MIGRATIONS:
        try:
            conn.execute(m)
        except sqlite3.OperationalError:
            pass
    closure.ensure_schema(conn)
    return conn


def _add(conn, rid, desc=""):
    born = _iso(NOW - timedelta(days=40))
    conn.execute(
        "INSERT INTO ledger (id, type, status, description, conversation_id, date_identified, "
        "last_action, metadata, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (rid, "response_needed", "open", desc or f"Answer about {rid}", f"conv-{rid}", born, "", "{}",
         born, born))
    conn.commit()


def _ev(conn, eid, kind, ts, *, signal="", tier="", actor="t", evidence=None):
    closure.record_event(conn, eid, kind, tier=tier, signal=signal, actor=actor, evidence=evidence,
                         ts=_iso(ts))


def _policy(ea: Path, data: dict | None = None) -> None:
    data = {"version": 1, "signals": {}, **(data or {})}
    (ea / "state" / cp.POLICY_FILE).write_text(json.dumps(data))
    owner = cp.owner_path()
    owner.write_text(json.dumps(data))
    owner.chmod(0o600)
    cp.forget()


def _quiet_close(conn, ea, rid, desc=""):
    """A real quiet close: the owner's quiet hand on SIG, then its evidence."""
    _add(conn, rid, desc)
    if cp.hand_of(cp.load(), SIG) != cp.QUIET:
        cp.set_hand(SIG, cp.QUIET)
    res = closure.propose_or_promote(conn, rid, signal=SIG, actor="reconcile", note="answered there")
    conn.commit()
    assert (res["action"], res["tier"]) == ("closed", closure.QUIET)


def _fe(reopen=None):
    calls = []
    home = types.SimpleNamespace(hooks=types.SimpleNamespace(reopen=reopen), changed=lambda: calls.append("changed"))
    return types.SimpleNamespace(home=home, settings_pages={}, cfg={}), calls


def _cli_reopen(ea: Path):
    """Home's reopen as the bot runs it (close_cards._reopen_closed): the
    ledger's own update to open."""
    def reopen(lid: str) -> dict:
        env = dict(os.environ, EA_DIR=str(ea))
        env.pop("EA_RUN_ID", None)
        r = subprocess.run([sys.executable, str(ROOT / "preprocessor" / "ledger.py"), "update", "--id", lid,
                            "--status", "open", "--last-action", "reopened by the owner from the close note"],
                           env=env, capture_output=True, text=True, timeout=60)
        out = json.loads(r.stdout[r.stdout.find("{"):] or "{}")
        ok = (out.get("entry") or {}).get("status") == "open"
        return {"ok": ok, "said": "Not done. Tacitus holds it for a week, or until something changes."}
    return reopen


def _by(got: dict) -> dict:
    return {s["signal"]: s for s in got["signals"]}


def _words(got: dict) -> list[str]:
    out = [c[k] for c in got["closes"] for k in ("title", "why", "state")]
    for s in got["signals"]:
        out += [s["name"], s["now"], *s["lines"]]
    return out


# ── 1. the list ───────────────────────────────────────────────────────

def test_the_page_lists_each_close_with_its_title_evidence_and_whether_it_stands(ea):
    conn = _db(ea)
    _policy(ea)
    for rid, desc in (("response-a", "Send the budget table"), ("response-b", "Confirm the room"),
                      ("response-c", "Review the draft plan"), ("response-d", "Pick a date")):
        _add(conn, rid, desc)
    _ev(conn, "response-a", "close", NOW - timedelta(days=3), signal=SIG, tier=closure.QUIET)
    _ev(conn, "response-b", "close", NOW - timedelta(days=2), signal="user_archived", tier=closure.PROMOTED)
    _ev(conn, "response-b", "reopen", NOW - timedelta(days=1), signal="user_archived", actor="owner")
    _ev(conn, "response-c", "close", NOW - timedelta(hours=5), signal="quiet_week+task", tier=closure.QUIET)
    _ev(conn, "response-c", "renew", NOW - timedelta(hours=4), actor=closure.RENEW_ACTOR)
    _ev(conn, "response-d", "close", NOW - timedelta(hours=2), signal="user_archived", tier=closure.DECISIVE)
    _ev(conn, "response-a", "close", NOW - timedelta(days=45), signal=SIG, tier=closure.QUIET)  # older than the page
    conn.execute("UPDATE ledger SET status='completed' WHERE id='response-a'")
    conn.commit()
    got = page_mod.WebSettings(_fe()[0]).get()
    assert got["days"] == 30 and got["more"] == 0 and got["on"] is True
    assert [(c["id"], c["title"], c["why"], c["state"], c["undo"]) for c in got["closes"]] == [
        ("response-a", "Send the budget table", "You answered it in another conversation", "Still closed", True),
        ("response-c", "Review the draft plan", "Nothing new came for a week", "New mail opened it again", False),
        ("response-b", "Confirm the room", "You moved its mail out of your inbox", "You opened it again", False)]
    assert abs(got["closes"][0]["at"] - (NOW - timedelta(days=3)).timestamp()) < 2
    for text in _words(got):
        assert not JARGON.search(text), text
        assert "llm:" not in text and "_" not in text, text


def test_a_kept_item_is_named_as_home_names_it_and_never_by_its_text(ea, monkeypatch):
    conn = _db(ea)
    _policy(ea)
    _quiet_close(conn, ea, "response-k", "A made-up private matter")

    def keep(rows):
        for r in rows:
            r["keep_level"] = "local"
    monkeypatch.setattr(page_mod, "_mark_keep", keep)
    got = page_mod.WebSettings(_fe()[0]).get()
    assert got["closes"][0]["title"] == home_screen.kept_name()
    assert "private matter" not in json.dumps(got)


def test_when_the_keep_check_cannot_run_a_mail_item_reads_kept(monkeypatch):
    rows = [{"id": "response-a", "conversation_id": "conv-a", "description": "x"},
            {"id": "work-b", "conversation_id": "", "description": "y"}]
    kg = types.SimpleNamespace(levels=lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no store")))
    monkeypatch.setattr(home_screen, "_keep", lambda: kg)
    page_mod._mark_keep(rows)
    assert rows[0]["keep_level"] == "local" and "keep_level" not in rows[1]


def test_with_nothing_closed_the_page_shows_the_watched_kind_and_the_ones_that_start_quiet(ea):
    _db(ea)
    _policy(ea)
    got = page_mod.WebSettings(_fe()[0]).get()
    assert got["closes"] == []
    by = _by(got)
    assert (by[SIG]["hand"], by[SIG]["now"]) == ("auto", "Asks you first")
    assert by[SIG]["lines"] == [
        "Asks you first. You have answered none yet. It needs 10 more Done answers in a row "
        "before it closes without asking."]
    # the kinds that start out closing without asking are listed, and first
    quiet = [s["signal"] for s in got["signals"] if s["now"] == "Closes without asking"]
    assert sorted(quiet) == sorted(cp.SEEDED) and [s["signal"] for s in got["signals"][:len(quiet)]] == quiet
    assert by["user_archived"]["now"] == "Closes some without asking"
    assert by["user_archived"]["lines"] == [
        "On other mail: Asks you first. You have answered none yet. It needs 10 more Done answers in a row "
        "before it closes without asking.",
        "After a new message opened the item again: Closes without asking now. You have answered none yet."]
    assert set(by) == {SIG} | set(cp.SEEDED) | {b for b in cp.SEEDED_RENEWED if cp.in_loop(b)}
    for text in _words(got):
        assert not JARGON.search(text), text
        assert "llm:" not in text and "_" not in text and "Other evidence" not in text, text


def test_every_kind_the_page_can_show_from_the_start_has_a_name_in_plain_words():
    known = set(cp.WATCHED) | set(cp.SEEDED) | set(cp.LLM_LOOP) | {b for b in cp.SEEDED_RENEWED if cp.in_loop(b)}
    assert not sorted(known - set(page_mod.NAMES))
    names = [page_mod.name(s) for s in page_mod.NAMES]
    assert len(set(names)) == len(names)
    for text in names + [page_mod.name("some_new:sign-al")]:
        assert not JARGON.search(text) and "_" not in text and ":" not in text, text
    assert page_mod.name("some_new:sign-al+task") == "Other evidence (some new sign al)"


def test_with_no_policy_yet_only_the_watched_kind_shows(ea):
    _db(ea)
    got = page_mod.WebSettings(_fe()[0]).get()
    assert [(s["signal"], s["now"]) for s in got["signals"]] == [(SIG, "Asks you first")]


# ── 2. Not done ───────────────────────────────────────────────────────

def test_not_done_reopens_the_row_and_records_the_veto_for_its_signal(ea):
    conn = _db(ea)
    _policy(ea)
    _quiet_close(conn, ea, "response-a", "Send the budget table")
    fe, calls = _fe(_cli_reopen(ea))
    page = page_mod.WebSettings(fe)
    assert page.get()["closes"][0]["undo"] is True
    out = page.save({"undo": "response-a"}, who={"credential": "cookie"})
    assert out["saved"] is True and out["said"].startswith("Not done.")
    assert calls == ["changed"]
    assert [(c["state"], c["undo"]) for c in out["closes"]] == [("You opened it again", False)]
    row = conn.execute("SELECT status, metadata FROM ledger WHERE id='response-a'").fetchone()
    assert row["status"] == "open"
    assert SIG in json.loads(row["metadata"])["close_vetoes"]
    kinds = [r[0] for r in conn.execute("SELECT kind FROM ledger_events WHERE entry_id='response-a' ORDER BY seq")]
    assert kinds[-1] == "reopen" or "reopen" in kinds
    # a second Not done on the same row finds no standing close
    with pytest.raises(ValueError, match="changed since you opened this page"):
        page.save({"undo": "response-a"})


def test_not_done_takes_only_a_close_that_stands_on_this_page(ea):
    conn = _db(ea)
    _policy(ea)
    _add(conn, "response-x", "His own close")
    _ev(conn, "response-x", "close", NOW - timedelta(hours=1), signal="user_stated", tier=closure.DECISIVE)
    conn.execute("UPDATE ledger SET status='completed' WHERE id='response-x'")
    conn.commit()
    ran = []
    page = page_mod.WebSettings(_fe(lambda lid: ran.append(lid) or {"ok": True})[0])
    for body in ({"undo": "response-x"}, {"undo": "no-such-row"}, {"undo": ""}):
        with pytest.raises(ValueError, match="changed since you opened this page"):
            page.save(body)
    for body in ({"undo": 5}, {"undo": "response-x", "extra": 1}, {}, None, "response-x", {"hand": "quiet"},
                 {"signal": SIG, "hand": "loud"}, {"signal": SIG, "hand": "quiet", "x": 1}):
        with pytest.raises(ValueError) as e:
            page.save(body)
        assert not JARGON.search(str(e.value))
    assert ran == []


def test_a_reopen_that_does_not_happen_says_so(ea):
    conn = _db(ea)
    _policy(ea)
    _quiet_close(conn, ea, "response-a")
    with pytest.raises(ValueError, match="Nothing was done"):
        page_mod.WebSettings(_fe(lambda lid: {"ok": False})[0]).save({"undo": "response-a"})
    with pytest.raises(ValueError, match="cannot do that from here"):
        page_mod.WebSettings(_fe(None)[0]).save({"undo": "response-a"})


# ── 3. the hand ───────────────────────────────────────────────────────

def test_a_hand_set_on_the_page_lands_in_the_owners_file(ea):
    _db(ea)
    _policy(ea)
    page = page_mod.WebSettings(_fe()[0])
    out = page.save({"signal": SIG, "hand": "quiet"}, who={"credential": "cookie"})
    assert out["saved"] is True and out["said"] == "Saved."
    s = _by(out)[SIG]
    assert (s["hand"], s["now"]) == ("quiet", "Closes without asking")
    assert s["lines"] == ["Closes without asking now. You have answered none yet."]
    assert json.loads(cp.owner_path().read_text())["hand"][SIG]["to"] == "quiet"
    s = _by(page.save({"signal": SIG, "hand": "ask"}))[SIG]
    assert (s["hand"], s["now"]) == ("ask", "Asks you first")
    assert s["lines"] == ["Asks you first, because you set it. You have answered none yet."]
    s = _by(page.save({"signal": SIG, "hand": "auto"}))[SIG]
    assert (s["hand"], s["now"]) == ("auto", "Asks you first")
    assert SIG not in json.loads(cp.owner_path().read_text())["hand"]


def test_the_page_sets_only_a_kind_the_record_can_move(ea):
    _db(ea)
    _policy(ea)
    page = page_mod.WebSettings(_fe()[0])
    for sig in ("user_stated", "llm:chat", SIG + "+task", "", "Not A Signal"):
        with pytest.raises(ValueError, match="no such kind of evidence"):
            page.save({"signal": sig, "hand": "quiet"})
    assert not json.loads(cp.owner_path().read_text()).get("hand")


def test_each_kind_of_item_says_what_it_still_needs(ea):
    conn = _db(ea)
    _policy(ea, {"signals": {"quiet_week": {"state": "quiet", "since": _iso(NOW)}}})
    for i in range(6):   # six confirmed on mail that asks for work
        at = NOW - timedelta(days=6 - i)
        _ev(conn, f"task-AbCdEfGhIjK{i}", "propose", at, signal=SIG, tier=closure.PROPOSAL)
        _ev(conn, f"task-AbCdEfGhIjK{i}", "confirm", at + timedelta(minutes=1), signal=SIG, tier=closure.PROPOSAL)
    conn.commit()
    got = page_mod.WebSettings(_fe()[0]).get()
    by = _by(got)
    order = [s["now"] for s in got["signals"]]   # what closes without asking comes first
    assert order == sorted(order, key=["Closes without asking", "Closes some without asking", "Asks you first"].index)
    assert by["quiet_week"]["now"] == "Closes without asking"
    assert by[SIG]["now"] == "Asks you first"
    assert by[SIG]["lines"][0].startswith("On other mail: Asks you first. You have answered none yet.")
    line = by[SIG]["lines"][1]
    assert line.startswith("On mail that asks for work: Asks you first. You agreed with 6 of its last 6. "
                           "It needs 4 more Done answers in a row before it closes without asking")
    for text in _words(got):
        assert not JARGON.search(text), text


# ── 4. the write path is the owner's alone ────────────────────────────

def test_a_process_that_is_not_the_owners_saves_nothing_and_shows_no_control(ea, monkeypatch):
    conn = _db(ea)
    _policy(ea)
    _quiet_close(conn, ea, "response-a")
    before = cp.owner_path().read_text()
    mirror = (ea / "state" / cp.POLICY_FILE).read_text()
    monkeypatch.setattr(cp, "_is_owner", lambda: False)
    cp.forget()
    ran = []
    page = page_mod.WebSettings(_fe(lambda lid: ran.append(lid) or {"ok": True})[0])
    for body in ({"signal": SIG, "hand": "quiet"}, {"signal": SIG, "hand": "auto"}, {"undo": "response-a"}):
        with pytest.raises(ValueError, match="only the part of .* that runs as you"):
            page.save(body)
    assert ran == []
    assert cp.owner_path().read_text() == before
    assert (ea / "state" / cp.POLICY_FILE).read_text() == mirror
    got = page.get()
    assert got["signals"] == [] and got["on"] is False and len(got["closes"]) == 1


def test_a_quiet_hand_in_the_residents_copy_is_not_taken(ea):
    _db(ea)
    _policy(ea)
    (ea / "state" / cp.POLICY_FILE).write_text(json.dumps(
        {"version": 1, "signals": {"calendar_event_match": {"state": "promoted"}},
         "hand": {SIG: {"to": "quiet", "at": "2026-09-01T00:00:00Z"}}}))
    cp.forget()
    by = _by(page_mod.WebSettings(_fe()[0]).get())
    assert (by[SIG]["hand"], by[SIG]["now"]) == ("auto", "Asks you first")
    assert "calendar_event_match" not in by


def test_the_route_needs_the_owner_and_the_apps_own_origin_and_refuses_a_relayed_save(ea, tmp_path):
    from test_web_frontend import call, make, owner
    _db(ea)
    _policy(ea)
    fe = make(tmp_path)
    fe.ping_s = 0.2
    fe.start()
    try:
        fe.home = _fe()[0].home
        home_screen.HomeSettings(fe)
        assert isinstance(fe.settings_pages["closed"], page_mod.WebSettings)
        path, body = "/api/settings/closed", {"signal": SIG, "hand": "quiet"}
        assert call(fe, "GET", path)[0] == 401
        assert call(fe, "POST", path, body)[0] == 401
        for origin in ("https://evil.example.test", None, "null"):
            assert owner(fe, "POST", path, body, {"Origin": origin})[0] == 403, origin
        assert owner(fe, "POST", path, body, {"Sec-Fetch-Site": "cross-site"})[0] == 403
        status, _h, raw = owner(fe, "POST", path, body, {"X-Tacitus-Relay": "1"})
        assert status == 403 and "own web chat" in json.loads(raw)["error"]
        assert not json.loads(cp.owner_path().read_text()).get("hand")
        assert owner(fe, "GET", path, headers={"X-Tacitus-Relay": "1"})[0] == 200   # a relayed phone may read it
        status, _h, raw = owner(fe, "POST", path, {"signal": "user_stated", "hand": "quiet"})
        assert status == 400 and "no such kind of evidence" in json.loads(raw)["error"]
        status, _h, raw = owner(fe, "POST", path, body)
        assert status == 200 and _by(json.loads(raw))[SIG]["hand"] == "quiet"
        assert json.loads(cp.owner_path().read_text())["hand"][SIG]["to"] == "quiet"
    finally:
        fe.stop()


def test_the_page_takes_no_request_from_the_assistants_space():
    """The page's writes start at its `save` alone, which the settings route
    calls on the owner's click: its code reads no staged file, runs no
    resident command and names no path a model turn can write."""
    src = (ROOT / "preprocessor" / "closed_unasked_page.py").read_text(encoding="utf-8")
    code = src.split('"""', 2)[2]
    for word in ("pending-", "resident_io", "_rio", "mirror_path", "subprocess", "os.environ", " open(",
                 "read_text", "json.load"):
        assert word not in code, word
    # the hand is written in one place, behind the owner check
    assert code.count("set_hand(") == 1
    save = code[code.index("    def save("):]
    assert save.index("if not _cp._owner():") < save.index("_reopen(lid)") < save.index("set_hand(")
    # nothing else in the tree calls the hand: the shell verb and this page
    callers = sorted(p.name for p in (ROOT / "preprocessor").rglob("*.py")
                     if "set_hand(" in p.read_text(encoding="utf-8"))
    assert callers == ["closed_unasked_page.py", "closure_policy.py"]
    bot = (ROOT / "ea-chat-bot.py").read_text(encoding="utf-8")
    assert "set_hand" not in bot and "closed_unasked_page" not in bot


def test_the_assistants_shell_cannot_set_a_hand(ea, monkeypatch):
    """`closure_policy.py hand` in a process that is not the owner's
    refuses, exits 1 and writes neither file."""
    _policy(ea)
    before = cp.owner_path().read_text()
    mirror = (ea / "state" / cp.POLICY_FILE).read_text()
    monkeypatch.setattr(cp, "_is_owner", lambda: False)
    cp.forget()
    assert cp.main(["hand", SIG, "quiet"]) == 1
    assert cp.owner_path().read_text() == before
    assert (ea / "state" / cp.POLICY_FILE).read_text() == mirror
