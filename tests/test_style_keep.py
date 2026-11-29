"""Style samples of mail kept from hosted models (style_profiles.py).

The profiles database is resident space, read by every hosted lane through
`style_profiles.py get`. No text of mail kept below full goes into it: the
owner's write pass keeps a kept message's sample and closing line in the
owner-private store, moves out what the database still holds of a contact
the keep list takes later, and only the local writer, or a chat turn the
owner started with his proof and `chat_reads` at `full`, gets them back.

Made-up people, domains and words only; nothing reaches the network or the
real private directory."""
import io
import json
import sys
from contextlib import redirect_stdout
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "preprocessor"))
import draft_ab as ab  # noqa: E402
import ea_written  # noqa: E402
import email_writer as ew  # noqa: E402
import item_context  # noqa: E402
import mail_privacy as mp  # noqa: E402
import owner_staged as ost  # noqa: E402
import owner_trust  # noqa: E402
import privacy_rules as pr  # noqa: E402
import project_store  # noqa: E402
import remote_llm as rl  # noqa: E402
import resident_io  # noqa: E402
import style_profiles as sp  # noqa: E402

ME = "owner@example.edu"
KEPT = "lee.kept@kept.example.org"          # its domain goes on the keep list
OPEN = "sam.open@partner.example.net"
KEPT_TEXT = "Hi Lee,\n\nThe tunnel survey moves to the north shaft on Friday.\n\nBest, Kit"
OPEN_TEXT = "Hi Sam,\n\nThe draft is in the shared folder now, page four.\n\nCheers, Kit"
GROUP_TEXT = "Hi Sam,\n\nThe quarry samples stay sealed until the review.\n\nThanks, Kit"
SECRET = ("tunnel survey", "north shaft", "quarry samples")
NO_EA = ea_written.Matcher([])


def _cfg(priv, *, domains=(), **over):
    cfg = {"endpoint": "https://llm.example.edu/v1", "model": "m-1", "mail": "sealed", "drafting": "remote",
           "keep_from_frontier": {"domains": list(domains), "addresses": [], "admissions": True}}
    cfg.update(over)
    owner_trust.write_owner_file(priv / rl.CONFIG_FILE, json.dumps(cfg).encode(), mode=0o600)
    mp._INDEX_CACHE.update(mtime=None, index=None)
    pr.reset()


@pytest.fixture
def env(tmp_path, monkeypatch):
    priv = tmp_path / "private"
    priv.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    ea = tmp_path / "ea"
    (ea / "config").mkdir(parents=True)
    (ea / "state").mkdir()
    monkeypatch.setenv("EA_DIR", str(ea))
    monkeypatch.setenv("EA_RUN_ID", "run-s")
    monkeypatch.setattr(rl, "_owner", lambda: True)
    monkeypatch.setattr(rl, "_breaker", lambda *a: None)
    monkeypatch.setattr(mp, "_user_addresses", lambda: {ME})
    monkeypatch.setattr(resident_io, "_owner_check", lambda: False)
    monkeypatch.setattr(sp, "DB_PATH", ea / "state" / "style-profiles.db")
    _cfg(priv, domains=["kept.example.org"])
    return {"priv": priv, "ea": ea, "db": ea / "state" / "style-profiles.db", "mp": monkeypatch}


def _sent(to, sent_at, body, conv, cc=()):
    return {"id": f"s-{sent_at}", "conversationId": conv, "sentDateTime": sent_at,
            "from": {"emailAddress": {"address": ME, "name": "Kit Owner"}},
            "toRecipients": [{"emailAddress": {"address": a, "name": n}} for a, n in to],
            "ccRecipients": [{"emailAddress": {"address": a}} for a in cc],
            "body": {"contentType": "text", "content": body}}


MAIL = [_sent([(KEPT, "Lee Kept")], "2026-11-02T10:00:00Z", KEPT_TEXT, "c-k"),
        _sent([(OPEN, "Sam Open")], "2026-11-02T11:00:00Z", OPEN_TEXT, "c-o"),
        _sent([(OPEN, "Sam Open")], "2026-11-02T12:00:00Z", GROUP_TEXT, "c-g", cc=[KEPT])]


def _as_resident(env):
    env["mp"].setattr(rl, "_owner", lambda: False)


def _as_owner(env):
    env["mp"].setattr(rl, "_owner", lambda: True)


def _get(contact) -> str:
    """What `style_profiles.py get --contact` prints: every hosted lane's
    read (the chat lane, the email-author subagent, the scheduling
    agent's tool, a Codex turn)."""
    out = io.StringIO()
    with redirect_stdout(out):
        assert sp.main(["get", "--contact", contact]) == 0
    return out.getvalue()


def _file_bytes(db: Path) -> bytes:
    return b"".join(Path(str(db) + s).read_bytes() for s in ("", "-wal", "-journal")
                    if Path(str(db) + s).exists())


def _no_secret(text) -> bool:
    text = text if isinstance(text, str) else text.decode("utf-8", "replace")
    return not any(s in text for s in SECRET) and "Best, Kit" not in text


def test_a_kept_message_leaves_no_text_in_the_database(env):
    r = sp.update_from_messages(MAIL, matcher=NO_EA)
    assert r["kept"] == 2, "the keep-list contact's message and the one copied to them"
    assert _no_secret(_file_bytes(env["db"]))
    _as_resident(env)
    out = _get(KEPT)
    assert _no_secret(out)
    p = json.loads(out)
    assert p["found"] and p["recent_examples"] == []
    assert p["closing"] == "Best" and p["sign_off"] == "Best, then the name"
    assert p["messages"] == 1 and p["median_words"] > 0 and p["greeting"] == "Hi {name},"
    # the colleague's own mail is there; the message copied to the kept
    # contact is not
    p = json.loads(_get(OPEN))
    assert [e["snippet"] for e in p["recent_examples"]] == [sp._own_text(OPEN_TEXT)]
    assert p["closings_seen"] == {"Cheers, Kit": 1, "Thanks": 1} and _no_secret(json.dumps(p))


def test_a_contact_nobody_keeps_is_unchanged(env, tmp_path):
    only_open = [MAIL[1]]
    _as_resident(env)
    sp.update_from_messages(only_open, db_path=tmp_path / "before.db", matcher=NO_EA)
    before = _get(OPEN)
    _as_owner(env)
    sp.update_from_messages(only_open, db_path=env["db"], matcher=NO_EA)
    _as_resident(env)
    assert _get(OPEN) == before
    assert json.loads(before)["recent_examples"][0]["snippet"].startswith("Hi Sam,")
    assert not (env["priv"] / sp.KEPT_DB).exists(), "no kept store when nothing is kept"


def test_a_contact_the_keep_list_takes_later_is_moved_out(env):
    _cfg(env["priv"])                                   # nobody kept yet
    sp.update_from_messages(MAIL[:2], matcher=NO_EA)
    assert b"tunnel survey" in _file_bytes(env["db"])
    assert "tunnel survey" in _get(KEPT)
    _cfg(env["priv"], domains=["kept.example.org"])     # the owner adds the domain
    sp.update_from_messages([], matcher=NO_EA)          # the next write pass
    assert _no_secret(_file_bytes(env["db"]))
    _as_resident(env)
    p = json.loads(_get(KEPT))
    assert p["recent_examples"] == [] and p["closing"] == "Best" and _no_secret(json.dumps(p))
    assert "shared folder" in _get(OPEN)
    # the owner's own model still has all of it
    _as_owner(env)
    p = sp.profile_for(KEPT, reader="local", purpose="draft_brief")
    assert [e["snippet"] for e in p["recent_examples"]] == [sp._own_text(KEPT_TEXT)]
    assert p["closing"] == "Best, Kit" and p["sign_off"] == "Best, Kit, then the name"
    # a second pass moves nothing twice and loses nothing
    sp.update_from_messages([], matcher=NO_EA)
    assert sp.profile_for(KEPT, reader="local", purpose="draft_brief")["closing"] == "Best, Kit"


def test_the_first_owner_sync_takes_older_samples_out(env, monkeypatch):
    # written before the keep decision: everything in the database
    _as_resident(env)
    sp.update_from_messages(MAIL, matcher=NO_EA)
    assert "quarry samples" in _get(OPEN) and json.loads(_get(OPEN))["closing"] == "Thanks, Kit"
    # the first owner sync reads back FIRST_PURGE_DAYS once, then its window
    _as_owner(env)
    asked = []

    def fetch(days):
        asked.append(days)
        return MAIL
    monkeypatch.setattr(sp, "_fetch_sent", fetch)
    monkeypatch.setattr(sp, "_ea_matcher", lambda ea: NO_EA)
    out = io.StringIO()
    with redirect_stdout(out):
        assert sp.cmd_sync(type("A", (), {"days": 21})()) == 0
        assert sp.cmd_sync(type("A", (), {"days": 21})()) == 0
    assert asked == [sp.FIRST_PURGE_DAYS, 21]
    assert _no_secret(_file_bytes(env["db"])) and b"Thanks, Kit" not in _file_bytes(env["db"])
    _as_resident(env)
    for contact in (KEPT, OPEN):
        text = _get(contact)
        assert _no_secret(text) and "Thanks, Kit" not in text, contact
    assert "shared folder" in _get(OPEN)


def test_a_message_that_reads_full_again_comes_back(env):
    sp.update_from_messages(MAIL[2:], matcher=NO_EA)
    assert "quarry samples" not in _get(OPEN)
    _cfg(env["priv"])                                   # the domain leaves the keep list
    sp.update_from_messages(MAIL[2:], reprocess=True, matcher=NO_EA)
    assert "quarry samples" in _get(OPEN)
    assert sp._kept_rows(OPEN) == []


def test_the_local_writer_gets_the_kept_samples(env, tmp_path, monkeypatch):
    sp.update_from_messages(MAIL, matcher=NO_EA)
    monkeypatch.setattr(ab, "_style_profile", lambda addr: json.dumps({"found": True, "contact": addr,
                                                                      "from": "the resident's read"}))
    monkeypatch.setattr(ab, "sender_note", lambda: "")
    text = ew.writer_profile(KEPT)
    assert "tunnel survey" in text and '"closing": "Best, Kit"' in text
    assert "quarry samples" in ew.writer_profile(OPEN), "a message copied to a kept contact"
    assert "the resident's read" in ew.writer_profile("pat@unknown.example.com"), "nothing kept: as before"
    seen = {}

    def chat(messages, **kw):
        seen["system"] = messages[0]["content"]
        return {"content": "Hi Lee,\n\nFriday works.\n\nKit", "contents": ["x"], "latency_ms": 5}
    work = tmp_path / "work"
    work.mkdir(mode=0o700)
    ans, code = ew.write(KEPT, "Recipient: Lee. SAY: Friday works.", str(work / "b.txt"), chat=chat)
    assert code == 0, ans
    assert "tunnel survey" in seen["system"]


def test_a_chat_turn_the_owner_started_reads_them_only_with_the_proof(env, monkeypatch):
    sp.update_from_messages(MAIL, matcher=NO_EA)

    def has(turn=None, purpose="chat_item"):
        p = sp.profile_for(KEPT, reader="hosted", purpose=purpose, turn=turn)
        return not _no_secret(json.dumps(p))
    # a lane that runs on its own, and a turn with no proof
    assert not has()
    assert not has(item_context.OwnerTurn("m-1", "", "full")), "a turn made by hand carries no seal"
    # the proof: the bot keeps the owner's typed message for this id
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: True)
    ost.remember("m-1", "How do I usually write to Lee?")
    try:
        assert not has(item_context.owner_turn("m-1")), "chat_reads is off by default"
        _cfg(env["priv"], domains=["kept.example.org"], chat_reads="full")
        turn = item_context.owner_turn("m-1")
        assert item_context.proven(turn) and turn.reads == "full"
        assert has(turn)
        assert not has(turn, purpose="handoff"), "a lane's purpose never takes the proof"
        assert item_context.owner_turn("m-2") is None, "no typed message, no proof"
    finally:
        ost.recall("m-1")


def test_the_project_pack_names_the_closing_word_only(env, monkeypatch):
    sp.update_from_messages(MAIL[:2], matcher=NO_EA)
    conn = project_store._get_db(env["ea"] / "state" / "projects.db")
    now = "2026-11-02T00:00:00Z"
    conn.execute("INSERT INTO projects (id, name, domain, status, created_at, updated_at) "
                 "VALUES ('survey', 'Tunnel Survey', 'research', 'active', ?, ?)", (now, now))
    for addr, name in ((KEPT, "Lee Kept"), (OPEN, "Sam Open")):
        conn.execute("INSERT INTO people (email, name, created_at, updated_at) VALUES (?, ?, ?, ?)",
                     (addr, name, now, now))
        conn.execute("INSERT INTO project_people (project_id, email) VALUES ('survey', ?)", (addr,))
    conn.commit()
    brief = project_store.build_pack("survey", conn=conn)["brief"]
    assert "Lee Kept [voice: Hi {name}, / sign-off Best, then the name" in brief
    assert "Sam Open [voice: Hi {name}, / sign-off Cheers, Kit, then the name" in brief
    assert "Best, Kit" not in brief
    # the owner's own chat turn, with his choice on record
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: True)
    _cfg(env["priv"], domains=["kept.example.org"], chat_reads="full")
    ost.remember("m-3", "What is going on with the tunnel survey?")
    try:
        brief = project_store.build_pack("survey", conn=conn, turn=item_context.owner_turn("m-3"))["brief"]
        assert "sign-off Best, Kit, then the name" in brief
    finally:
        ost.recall("m-3")
    # a resident's pack (the CLI) cannot open the owner store at all
    _as_resident(env)
    brief = project_store.build_pack("survey", conn=conn, turn=item_context.OwnerTurn("m-3", "", "full"))["brief"]
    assert "Best, Kit" not in brief
    conn.close()


def test_a_purge_of_mail_the_ea_wrote_reaches_the_kept_store(env):
    sp.update_from_messages(MAIL[:1], matcher=NO_EA)
    assert sp._kept_rows(KEPT)
    ea = ea_written.Matcher([{"ts": "2026-11-02T09:59:00Z", "conversation_id": "c-k", "text": KEPT_TEXT}])
    assert sp.purge_ea_written(MAIL[:1], matcher=ea)["purged"] == 1
    assert sp._kept_rows(KEPT) == [] and sp.get_profile(KEPT) is None


def test_the_closing_word_is_one_of_the_fixed_words():
    assert sp.closing_word("Best, Kit") == "Best"
    assert sp.closing_word("All the best, see you Monday") == "All the best"
    assert sp.closing_word("Thank you, Kit") == "Thank you"
    assert sp.closing_word("Cheers") == "Cheers"
    assert sp.closing_word("See you then") == ""
