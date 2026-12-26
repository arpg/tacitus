"""What the owner typed, what a tap sent and what he pasted back.

Three kinds of text reach the bot under the owner's name (owner_words.py):
words he typed, a tap's fixed text (the Claude button, a status action, a
Home step) and a return block pasted from the Claude app. Only his typed
words are proof for a privacy rule, a tier, a rule raise, a close on his
word or a letter decision. A hand-off file for the Claude app holds what
code let its turn read (handoff_file.py, `handoff_reads`). Every name,
address and line here is invented."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(1, str(REPO))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import item_context as ic  # noqa: E402
import letters_work as lw  # noqa: E402
import owner_trust  # noqa: E402
from letters_fake import FakeStore, a_case  # noqa: E402

RUN = "run-letter-1"


@pytest.fixture
def registry(tmp_path, monkeypatch):
    """The owner's process with the bot's registry of live turns; `put`
    writes one run's entry as the bot does."""
    priv = tmp_path / "private"
    priv.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: True)
    monkeypatch.setattr(ic._ot, "is_owner_process", lambda: True)
    import resident_io
    monkeypatch.setattr(resident_io, "_owner_check", lambda: False)   # the scratch tree is written directly
    monkeypatch.setenv("EA_DIR", str(tmp_path))
    for d in ("state", "config", "letters"):
        (tmp_path / d).mkdir()
    monkeypatch.setattr(lw, "EA_DIR", tmp_path)
    monkeypatch.setattr(lw, "owner_rules", lambda: [])
    monkeypatch.setattr(lw, "_ledger_row", lambda i: {})

    def put(run: str = RUN, *, words: str = "", typed: bool = True, order: bool = False, handoff=False):
        data = {run: {"lane": "mono", "owner_typed": typed, "owner_words": words, "work_order": order,
                      "handoff": handoff, "started_at": time.time()}}
        owner_trust.write_owner_file(priv / ic.INFLIGHT_FILE, json.dumps(data).encode(), mode=0o600)
        monkeypatch.setenv("EA_RUN_ID", run)
    return put


def _cli(st, *argv) -> tuple[int, dict]:
    import contextlib
    import io
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = lw.main(list(argv), store=st)
    return rc, json.loads(out.getvalue())


# ── the honest letter flow, pinned before the words check ────────────

def test_he_says_yes_in_chat_and_the_letter_proceeds_in_that_turn(registry):
    registry(words="Yes, write it. She was the best student in my lab this year.")
    st = FakeStore([a_case()])
    rc, out = _cli(st, "decide", "--case", "lc-1", "--answer", "yes", "--owner-said", "Yes, write it")
    assert rc == 0 and out["answer"] == "yes"
    assert st.cases["lc-1"]["decision"] == "accepted"
    assert {d["state"] for d in st.cases["lc-1"]["destinations"]} == {"accepted"}


def test_a_letter_decision_needs_his_typed_words_in_the_turn(registry):
    """A quote the turn's message does not hold, a tap's turn (no words) and
    a run the registry does not name are refused; nothing changes."""
    for words, typed in (("Can you look at the letter case?", True), ("", False)):
        registry(words=words, typed=typed)
        st = FakeStore([a_case()])
        rc, out = _cli(st, "decide", "--case", "lc-1", "--answer", "yes", "--owner-said", "Yes, write it")
        assert rc == 2 and "did not say it in those words" in out["error"], words
        assert st.cases["lc-1"]["decision"] == ""
    registry(words="Yes, write it.")
    import os
    os.environ["EA_RUN_ID"] = "run-not-registered"
    st = FakeStore([a_case()])
    assert _cli(st, "decide", "--case", "lc-1", "--answer", "yes", "--owner-said", "Yes, write it")[0] == 2
    os.environ["EA_RUN_ID"] = "cron-letters-20261130"
    assert _cli(st, "decide", "--case", "lc-1", "--answer", "yes", "--owner-said", "Yes, write it")[0] == 2
    assert st.cases["lc-1"]["decision"] == ""


def test_his_card_turn_changes_nothing_and_needs_no_words(registry):
    """After his tap on the letter's card (Yes, ask for materials; No), the
    card's own turn runs decide to write the brief: the decision is his
    already, so no words are needed."""
    registry(words="", typed=False)
    st = FakeStore([a_case(decision="accepted")])
    rc, out = _cli(st, "decide", "--case", "lc-1", "--answer", "materials", "--owner-said", "Yes, ask for materials")
    assert rc == 0 and out["answer"] == "materials"
    st = FakeStore([a_case()])
    st.decline("lc-1", "owner", "no (Action requests)")
    rc, out = _cli(st, "decide", "--case", "lc-1", "--answer", "no", "--owner-said", "No", "--no-reply")
    assert rc == 0 and out["answer"] == "no"


def test_a_pasted_order_prepares_work_but_never_approves_or_declines(registry, tmp_path):
    """In a run that carries out a pasted return block: a yes and a form
    answer are recorded with "(work order)"; a decline waits for his tap on
    the card; an approval is refused."""
    registry(words="Please do this.", order=True)
    st = FakeStore([a_case()])
    rc, out = _cli(st, "decide", "--case", "lc-1", "--answer", "no", "--owner-said", "Decline the letter")
    assert rc == 2 and "waits for the owner's tap" in out["error"]
    assert st.cases["lc-1"]["decision"] == ""
    rc, out = _cli(st, "decide", "--case", "lc-1", "--answer", "yes", "--owner-said", "Yes, write it")
    assert rc == 0 and st.cases["lc-1"]["decision"] == "accepted"
    assert st.events[-1][:3] == ("accept", "lc-1", "Yes, write it (work order)")
    rc, out = _cli(st, "approve", "--case", "lc-1", "--owner-said", "Approve it")
    assert rc == 2 and "cannot approve a letter" in out["error"]
    # his own words around the block still count where an order may act
    registry(words="Approve it, I read the PDF.", order=True)
    rc, out = _cli(st, "approve", "--case", "lc-1", "--owner-said", "Approve it")
    assert rc == 2, "an order's run never approves, even on words he typed around it"


def test_the_words_check_reads_the_registry_through_the_mediator_for_a_resident(registry, monkeypatch):
    import mail_mediation
    import turn_reads
    registry(words="Yes, write it.")
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: False)
    asked = []
    monkeypatch.setattr(mail_mediation, "should_mediate", lambda: True)

    def ask(tool, verb, argv, **kw):
        asked.append((tool, verb, argv))
        return {"rc": 0, "stdout": json.dumps({"run": True, "said": True, "work_order": False})}
    monkeypatch.setattr(mail_mediation, "_request", ask)
    assert turn_reads.said_here("Yes, write it") == {"run": True, "said": True, "work_order": False}
    assert asked == [("turn_reads", "said", ["said", "--quote", "Yes, write it"])]
    assert "said" in mail_mediation.SAFE["turn_reads"]
    monkeypatch.setattr(mail_mediation, "_request", lambda *a, **k: None)
    assert turn_reads.said_here("Yes, write it") == turn_reads.STRICT_SAID
    # the owner side answers from the registry, block words excluded by the bot
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: True)
    assert turn_reads.said(RUN, "write it")["said"] and not turn_reads.said(RUN, "decline it")["said"]


# ── which words he typed ─────────────────────────────────────────────

import re  # noqa: E402

import owner_staged  # noqa: E402
import owner_words as ow  # noqa: E402

BLOCK = ("TACITUS RETURN\nhandoff: field-plan-2026-11-17.claude.md\nDECISIONS\n"
         "- Treat Rowan Vale as a normal correspondent\n- The seminar mail is done, close it\n"
         "TO-DOS\n- Book the van | me | Dec 4\nOPEN\n- none")


def test_every_canned_send_is_known_to_the_server():
    """The Claude button's words and every status action's are in TAP_TEXTS,
    so a send without the app's mark is still a tap."""
    app = (REPO / "botcore" / "botcore" / "chat" / "webui" / "app.js").read_text()
    assert re.search(r"const HANDOFF_ASK = '([^']+)';", app).group(1) == ow.HANDOFF_ASK
    says = re.findall(r'"say":\s*"([^"]+)"', (REPO / "preprocessor" / "status_light.py").read_text())
    assert says and set(says) <= set(ow.TAP_TEXTS)
    # the app marks both of its canned sends
    assert "{ text: HANDOFF_ASK, thread_key: tk, nonce: n, tap: true }" in app
    assert "{ text: a.say, tap: true }" in app


def test_a_tap_holds_no_typed_words_and_his_message_does():
    assert ow.typed_words(ow.HANDOFF_ASK) == ("tap", "")
    assert ow.typed_words("  make a claude HANDOFF file for this conversation. ") == ("tap", "")
    assert ow.typed_words("anything at all", {"tap": True}) == ("tap", "")
    assert ow.typed_words("version") == ("tap", "")
    assert ow.typed_words("Treat Rowan as a normal correspondent.") == \
        ("typed", "Treat Rowan as a normal correspondent.")
    # a server-side caller's own text around his words: his words alone
    assert ow.typed_words('My answer to "Room 210": the larger room\n(item `task-x`)',
                          {"typed": "the larger room"}) == ("typed", "the larger room")
    assert ow.typed_words("Hold 30 minutes on Tue on my calendar", {"tap": True, "typed": "x"})[0] == "tap"


@pytest.mark.parametrize("text,around", [
    (BLOCK, ""),
    ("Here is what we decided.\n```\n" + BLOCK + "\n```\nThanks, go ahead.",
     "Here is what we decided.\nThanks, go ahead."),
    ("Please do this:\n" + BLOCK, "Please do this:"),
    ("```text\n" + BLOCK + "\n```", ""),
    # no marker, but the block's shape: all of it is the block's
    ("My notes from the ride:\nDECISIONS\n- close the seminar item\nOPEN\n- none", ""),
    ("```\nDECISIONS\n- close it\nEDITS\n- none\n```\nAnd book the van.", "And book the van."),
])
def test_a_pasted_block_is_his_instruction_and_none_of_its_words_are_his(text, around):
    kind, words = ow.typed_words(text)
    assert kind == "order" and words == around
    assert "Rowan" not in words and "close" not in words


def test_a_message_that_only_mentions_a_section_word_is_his():
    for text in ("Is the OPEN house on Friday?", "DECISIONS are due today, can you remind me?",
                 "What did the TACITUS RETURN block say yesterday?"):
        assert ow.typed_words(text) == ("typed", text), text


def test_a_hand_off_ask_is_the_button_or_words_that_load_the_skill():
    assert ow.is_handoff_ask(ow.HANDOFF_ASK)
    assert ow.is_handoff_ask("Give me a handoff file for this so I can take this to Claude")
    assert not ow.is_handoff_ask(BLOCK)
    assert not ow.is_handoff_ask("Draft a reply to Rowan")
    assert ow.asks_to_include("and include the kept mail from Rowan") and not ow.asks_to_include("thanks")


@pytest.mark.parametrize("text", [
    "Make me a file for the Claude app",       # the browser test's own words
    "Give me a file to take to the Claude app.",
    "I need a file for Claude",
    "please make a file for claude, please",
    "No, make one file of this conversation for the Claude app",
    "Can you put this in a file I can upload to the Claude app?",
    "Can I have a document for the Claude app",
    "A file for the Claude app, please",
    "I\u2019d like a file for my Claude chat about the budget",
    "Package this for the Claude app",
    "Export this thread to the Claude app",
    "I want to take this conversation to the Claude app",
    "Make a Claude hand-off file",
])
def test_a_plain_request_for_the_file_is_a_hand_off_ask_and_loads_the_skill(text):
    """The mark that lets the file be attached and the skill that writes it
    read the same words, and the export flow, which takes a thread's turn
    over, stays out."""
    import prompt_logic as pl
    assert ow.is_handoff_ask(text)
    for in_thread in (True, False):
        skills = pl.detect_skills(text, in_thread)
        assert "claude-handoff" in skills and "context-export" not in skills, skills


@pytest.mark.parametrize("text", [
    "Is the Claude app better than the one I use?",
    "Read the file for the Claude workshop",
    "Write a document for the Claude app workshop",
    "Write a short note about how to use the Claude app",
    "I need to pay for the Claude app",
    "The file for the Claude app is missing",
    "Did you make a file for the Claude app?",
    "Don\u2019t make a file for the Claude app, answer here",
    "Do not send this to the Claude app",
    "Make a file for Claude and Rowan",        # a person of that name
    "Send the file for Claude, Rowan and Sam",
    "Send this to Claude",
    "Draft a letter for Claude",
    "Make a file for Rowan. Claude is not set up here",
    "Put the budget file in the shared folder",
])
def test_talk_about_claude_is_no_hand_off_ask(text):
    """A match changes how the turn reads mail, so only a request counts."""
    import prompt_logic as pl
    assert not ow.is_handoff_ask(text)
    assert "claude-handoff" not in pl.detect_skills(text, False)


def test_owner_staged_keeps_what_he_typed_and_whether_he_started_the_turn():
    owner_staged.remember("m-tap", "", started=False, handoff=True)
    assert not owner_staged.holds("m-tap") and owner_staged.handoff_ask("m-tap")
    assert owner_staged.recall("m-tap") is None
    owner_staged.remember("m-order", "", started=True)
    assert owner_staged.holds("m-order") and owner_staged.recall("m-order") is None
    owner_staged.remember("m-typed", "Treat Rowan as a normal correspondent.")
    assert owner_staged.holds("m-typed") and owner_staged.typed("m-typed").startswith("Treat")
    assert owner_staged.recall("m-typed") == "Treat Rowan as a normal correspondent."
    assert not owner_staged.holds("m-typed")


def test_the_history_check_reads_each_message_as_he_typed_it(tmp_path, monkeypatch):
    """A later turn's check of a quote against his messages (the bot's
    _owner_words) reads a Home answer as his words alone, a tap's text as
    none and a pasted block's words as none."""
    priv = tmp_path / "private"
    priv.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    monkeypatch.setattr(owner_staged, "_owner", lambda: True)
    owner_staged.note_typed("w2", "the larger room")
    said = owner_staged.typed_of([("w1", "The poster is printed."),
                                  ("w2", 'My answer to "Close the poster item": the larger room'),
                                  ("w3", ow.HANDOFF_ASK),
                                  ("w4", "Go ahead.\n" + BLOCK)])
    assert said == ["The poster is printed.", "the larger room", "Go ahead."]
    import closure
    assert not closure.said_in("The seminar mail is done, close it", said)
    assert not closure.said_in("Close the poster item", said)
    assert closure.said_in("go ahead", said)


# ── the bot's side ──────────────────────────────────────────────────

import bot_source  # noqa: E402  (the bot's source, its parts included)
BOT_SRC = bot_source.text()


def _bot_fn(name: str, ns: dict):
    start = BOT_SRC.index(f"\ndef {name}(") + 1
    end = BOT_SRC.index("\ndef ", start + 10)
    exec(compile(BOT_SRC[start:end], f"ea-chat-bot.py[{name}]", "exec"), ns)
    return ns[name]


class _Log:
    def info(self, *a, **k):
        pass

    warning = info


def _keep_ns() -> dict:
    ns = {"_owner_staged": owner_staged, "_TURN_WORDS": {}, "_TURN_WORDS_MAX": 256, "_OWNER_SENT": {},
          "log": _Log()}
    _bot_fn("_keep_owner_words", ns)
    return ns


def test_the_bot_keeps_a_tap_as_no_words_and_a_block_as_his_turn_without_its_words(tmp_path, monkeypatch):
    priv = tmp_path / "private"
    priv.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    ns = _keep_ns()
    keep = ns["_keep_owner_words"]
    assert keep("t1", ow.HANDOFF_ASK, {"source": "web", "tap": True})["kind"] == "tap"
    assert not owner_staged.holds("t1") and owner_staged.handoff_ask("t1")
    assert ns["_TURN_WORDS"]["t1"]["handoff"] and ns["_TURN_WORDS"]["t1"]["mode"] == "off"
    rec = keep("t2", "Thanks.\n" + BLOCK, {"source": "web"})
    assert rec == {"kind": "order", "words": "Thanks.", "handoff": False}
    assert owner_staged.holds("t2"), "he sent it: his turn for reading"
    words = owner_staged.recall("t2")
    assert not owner_staged.owner_said("Treat Rowan Vale as a normal correspondent", words)
    assert keep("t3", "Treat Rowan as a normal correspondent.", {})["kind"] == "typed"
    assert owner_staged.holds("t3")
    assert "user_msg = ORDER_NOTE + " in BOT_SRC          # the turn reads the block as his order, as data


def test_the_registry_carries_his_words_the_order_mark_and_the_hand_off(monkeypatch):
    ns = _keep_ns()
    entries: dict = {}
    ns.update(_dispatch_lock=__import__("threading").Lock(), _active_dispatches=entries, time=time,
              _prune_dispatches_locked=lambda: None, _persist_inflight_locked=lambda: None,
              DISPATCH_TTL_S=60)
    reg = _bot_fn("_register_dispatch", ns)
    ns["_keep_owner_words"]("r1", "Yes, write it.\n" + BLOCK, {})
    reg("run-1", "main", "t", msg_ts="r1")
    ns["_keep_owner_words"]("r2", ow.HANDOFF_ASK, {"tap": True})
    reg("run-2", "main", "t", msg_ts="r2")
    e1, e2 = entries["run-1"], entries["run-2"]
    assert (e1["owner_typed"], e1["owner_words"], e1["work_order"], e1["handoff"]) == \
        (True, "Yes, write it.", True, False)
    assert (e2["owner_typed"], e2["owner_words"], e2["work_order"], e2["handoff"]) == (False, "", False, True)


# ── what a hand-off reads, and what its file may hold ────────────────

import context_world as W  # noqa: E402
import handoff_file as hf  # noqa: E402
import keep_gate  # noqa: E402
import ledger  # noqa: E402
import remote_llm as rl  # noqa: E402
from test_mail_privacy import _sealed, priv  # noqa: E402,F401


def _settings(priv, **kv) -> None:
    cfg = json.loads((priv / rl.CONFIG_FILE).read_text())
    cfg.update(kv)
    owner_trust.write_owner_file(priv / rl.CONFIG_FILE, json.dumps(cfg).encode(), mode=0o600)


@pytest.fixture
def world(tmp_path, monkeypatch, priv):  # noqa: F811
    """The invented ledger, the owner's process with the gate sealed and
    `chat_reads` at full, and one chat thread ("main", "t5") that is the
    conversation of two kept items: one kept on the machine, one at facts."""
    path = W.build(tmp_path / "obligations-ledger.db")
    monkeypatch.setattr(ledger, "_is_owner", lambda: False)
    monkeypatch.setattr(ledger, "DB_PATH", path)
    monkeypatch.setattr(ic._ot, "is_owner_process", lambda: True)
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: True)
    import resident_io
    monkeypatch.setattr(resident_io, "_owner_check", lambda: False)   # the scratch tree is written directly
    _sealed(priv)
    _settings(priv, chat_reads="full")
    import item_threads
    monkeypatch.setattr(item_threads, "threads", lambda **k: {
        "conv-kept": {"channel": "main", "thread": "t5"}, "conv-facts": {"channel": "main", "thread": "t5"},
        "conv-room": {"channel": "main", "thread": "t9"}})
    return priv


def _registry(priv, **runs) -> None:
    now = time.time()
    owner_trust.write_owner_file(priv / ic.INFLIGHT_FILE, json.dumps(
        {rid: dict(e, started_at=now) for rid, e in runs.items()}).encode(), mode=0o600)


def test_a_hand_off_reads_by_its_own_setting_never_by_chat_reads(world):
    """A hand-off's run, tapped or typed, reads as a lane on its own with
    `handoff_reads` off, though `chat_reads` is full; with `full` it reads
    any mail at full. His typed turn still reads by `chat_reads`."""
    _registry(world, **{"run-hand": {"owner_typed": False, "handoff": True},
                        "run-typed": {"owner_typed": True}, "run-tap": {"owner_typed": False}})
    assert ic.run_turn("run-hand") is None and ic.run_turn("run-tap") is None
    assert ic.run_turn("run-typed").reads == "full"
    owner_staged.remember("h1", "", started=False, handoff=True)
    owner_staged.remember("h2", "make a claude handoff file and include the kept mail from Jo Brandt",
                          started=False, handoff=True)
    assert ic.owner_turn("h1") is None and ic.owner_turn("h2") is None
    assert ic.reads("local", "hosted", "chat_item", turn=ic.run_turn("run-hand")) == "local"
    # his typed words still prove an item he names (the include exception), a tap's none
    assert ic.typed_turn("h2").reads == "full" and ic.typed_turn("h1") is None
    _settings(world, handoff_reads="full")
    assert ic.run_turn("run-hand").reads == "full" and ic.owner_turn("h1").reads == "full"
    assert ic.reads("local", "hosted", "chat_item", turn=ic.run_turn("run-hand")) == "full"
    assert ic.run_turn("run-tap") is None, "the setting widens a hand-off, never a tap's other turns"
    assert rl.config()["handoff_reads"] == "full" and rl.SWITCHES["handoff_reads"] == ("off", "full")


FILE = b"# Applicant question: talk-through\n\n## For Claude: how to run this conversation\n- Keep it short.\n"


def test_a_hand_off_file_holds_the_kept_view_and_names_what_it_left_out(world, monkeypatch):
    seen = []
    import item_work
    monkeypatch.setattr(item_work, "decision", lambda rule, **kw: seen.append((rule, kw)) or "rec-1")
    out = hf.build(FILE, name="applicant-2026-11-30.claude.md", channel="main", thread="t5",
                   run_id="run-hand", mode="off").decode()
    head, _, body = out.partition("\n\n")
    assert head.startswith("> From Tacitus: mail kept on this machine is in this file only as its keep level allows.")
    assert "> - A message on 2026-03-08: kept on this machine; not in this file." in head
    assert "only who sent it, when and its subject are in this file" in head
    assert "@" not in out and "jo.brandt" not in out.lower() and "Say when the deadline is" not in out
    assert body.startswith("# Applicant question: talk-through")
    ((rule, kw),) = seen
    assert rule == "claude_file" and kw["run_id"] == "run-hand"
    assert kw["inputs"] == {"handoff_reads": "off", "typed": False, "file": "applicant-2026-11-30.claude.md"}
    assert {(i["key"], i["keep"], i["view"]) for i in kw["items"]} == {
        ("conv:conv-kept", "local", "fixed line"), ("conv:conv-facts", "facts", "facts")}


def test_a_kept_item_he_typed_to_include_goes_in_and_the_file_says_so(world, monkeypatch):
    import item_work
    monkeypatch.setattr(item_work, "decision", lambda rule, **kw: "rec-2")
    words = "Make a claude handoff file, and include the kept mail from Jo Brandt."
    owner_staged.remember("h3", words, started=False, handoff=True)
    proof = ic.typed_turn("h3")
    out = hf.build(FILE, name="x.claude.md", channel="main", thread="t5", run_id="", mode="off",
                   words=words, proof=proof).decode()
    assert "> - The owner asked to include 1 kept message: at the end of this file." in out
    assert "## Kept mail the owner asked to include" in out and "Say when the deadline is." in out
    assert "Conversation id:" not in out and "ledger.py" not in out
    assert "A message on 2026-03-08: kept on this machine" not in out
    # the facts item his words did not name keeps its kept view
    assert "only who sent it, when and its subject are in this file" in out
    # words that name it but do not ask for it, a tap, or a pasted block's words: nothing goes in
    for w, pr in (("Make a claude handoff file about Jo Brandt.", proof), ("", None)):
        assert "## Kept mail" not in hf.build(FILE, name="x.claude.md", channel="main", thread="t5",
                                               run_id="", mode="off", words=w, proof=pr).decode()


def test_by_the_owners_setting_the_file_says_it_may_hold_kept_mail(world, monkeypatch):
    seen = []
    import item_work
    monkeypatch.setattr(item_work, "decision", lambda rule, **kw: seen.append(kw) or "rec-3")
    out = hf.build(FILE, name="x.claude.md", channel="main", thread="t5", run_id="run-hand", mode="full").decode()
    assert out.splitlines()[0] == "> From Tacitus: by the owner's setting, this file may include mail kept on this machine."
    assert "## Kept mail" not in out
    assert seen[0]["inputs"]["handoff_reads"] == "full"
    assert {(i["keep"], i["view"]) for i in seen[0]["items"]} == {("local", "full"), ("facts", "full")}


def test_a_thread_about_no_kept_item_says_so():
    assert hf.header([], "off") == "> From Tacitus: no mail kept on this machine is in this file.\n"


def test_the_run_threads_come_from_the_release_log(world):
    import mail_privacy as mp
    rl.append(mp.RELEASES, {"run_id": "run-hand", "flagged_threads": ["conv-summary"]})
    rl.append(mp.RELEASES, {"run_id": "run-other", "flagged_threads": ["conv-room"]})
    assert hf.candidates("main", "t5", "run-hand") == ["conv:conv-kept", "conv:conv-facts", "conv:conv-summary"]


def test_a_claude_file_is_attached_only_from_a_hand_off_turn_as_codes_copy(tmp_path, monkeypatch):
    """The bot attaches <name>.claude.md (the app's Send to Claude) only from
    a hand-off ask's turn, as handoff_file's copy; any other turn's stays a
    path with one line; a PDF goes as it always did."""
    import reply_files as RF
    from preprocessor import handoff_file as phf
    from preprocessor import chat_outbox as so
    home = tmp_path / "home"
    docs = home / ".ea" / "docs" / "p"
    docs.mkdir(parents=True)
    (docs / "plan-2026-11-30.claude.md").write_bytes(b"# Plan\n")
    (docs / "plan.pdf").write_bytes(b"%PDF")
    monkeypatch.setattr(so, "materialize_for_owner", lambda path, **kw: Path(path))
    monkeypatch.setattr(so, "discard_materialized", lambda p: None)
    built = []

    def build(data, **kw):
        built.append(kw)
        return b"> From Tacitus: header\n\n" + data
    monkeypatch.setattr(phf, "build", build)
    uploads, posts = [], []
    fe = type("FE", (), {"upload": lambda self, ch, path, **kw: uploads.append((kw["filename"], Path(path).read_bytes())),
                         "post": lambda self, **kw: posts.append(kw["text"])})()
    import os as _os
    import hashlib
    ns = {"os": _os, "log": _Log(), "FRONTEND": fe, "EA_BOT_HOME": str(home), "_reply_files": RF,
          "_SENT_FILES": RF.SentLog(), "_file_digest": lambda p: hashlib.sha256(Path(p).read_bytes()).hexdigest()}
    _bot_fn("_handoff_copy", ns)
    attach = _bot_fn("_attach_reply_files", ns)
    reply = "The file is `~/.ea/docs/p/plan-2026-11-30.claude.md` and the PDF is ~/.ea/docs/p/plan.pdf."
    assert attach("main", "t5", reply, (), "mono") == 1
    assert uploads == [("plan.pdf", b"%PDF")] and built == []
    assert posts == [":information_source: plan-2026-11-30.claude.md is not attached: a file for Claude "
                     "comes only when you ask for one. To get it, type: make a Claude handoff file."]
    assert ow.is_handoff_ask(posts[0].split("type: ")[1]), "the words the notice gives work"
    asked = {"handoff": True, "mode": "off", "words": "", "proof": None}
    (docs / "plan-2026-11-30.claude.md").write_bytes(b"# Plan v2\n")
    assert attach("main", "t6", reply, (), "mono", handoff=asked, run_id="run-h") == 2
    assert ("plan-2026-11-30.claude.md", b"> From Tacitus: header\n\n# Plan v2\n") in uploads
    assert built[0]["mode"] == "off" and built[0]["run_id"] == "run-h" and built[0]["thread"] == "t6"
    assert not list(Path(__import__("tempfile").gettempdir()).glob("claude-file-*.md")), "the copy is removed"
    # a file the resident stages for upload is never offered to Claude
    assert RF.plain_name("plan-2026-11-30.claude.md") == "plan-2026-11-30.md"
    assert "if _reply_files.is_handoff_name(filename or os.path.basename(str(file))):" in BOT_SRC


def test_a_close_quoted_from_a_pasted_block_stays_his_to_confirm(tmp_path, monkeypatch):
    """The claim check reads his typed words only: a close quoting the
    block goes to his card; one quoting words he typed around it closes."""
    import types
    monkeypatch.setenv("EA_PRIVATE_DIR", str(tmp_path))
    msgs = [types.SimpleNamespace(msg_id="T1", text="Done from the ride, thanks.\n" + BLOCK, user_id="U-OWNER",
                                  is_bot=False, is_self=False),
            types.SimpleNamespace(msg_id="T2", text="Closed it.", user_id="B-BOT", is_bot=True, is_self=True)]
    fe = types.SimpleNamespace(thread_replies=lambda channel, thread, limit, **kw: msgs)
    ns = {"FRONTEND": fe, "OWNER_USER_ID": "U-OWNER", "_owner_staged": owner_staged,
          "CLAIM_CHECK_MESSAGES": 500, "CLAIM_CHECK_CHARS": 8000,
          "log": types.SimpleNamespace(warning=lambda *a: None)}
    said = _bot_fn("_owner_words", ns)("D1", "T1")
    assert said == ["Done from the ride, thanks."]
    import closure
    assert not closure.said_in("The seminar mail is done, close it", said)
    assert closure.said_in("done from the ride", said)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
