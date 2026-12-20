"""The close check after a chat turn (the bot's _owner_words) counts what
the owner typed, and nothing else. In shadow mode his web message reaches
the primary (Slack) as the bot's post, and the web chat's own list of his
posts (owner_posted) makes it his; a bot post with the web mark that is not
on that list is not his. A file's name is never his words: the primary
shows a web upload with no words as its file names, and a file can come
from a sender."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(1, str(REPO))
sys.path.insert(0, str(REPO / "tests"))

import bot_source  # noqa: E402
import closure  # noqa: E402
import owner_staged  # noqa: E402
from chat import InboundMessage  # noqa: E402
from chat.memory_frontend import MemoryFrontend  # noqa: E402
from chat.shadow_frontend import WEB_PREFIX, ShadowFrontend, _to_mrkdwn  # noqa: E402

BOT_SRC = bot_source.text()


def _bot_fn(name: str, ns: dict):
    start = BOT_SRC.index(f"\ndef {name}(") + 1
    end = BOT_SRC.index("\ndef ", start + 10)
    exec(compile(BOT_SRC[start:end], f"ea-chat-bot.py[{name}]", "exec"), ns)
    return ns[name]


def _owner_words(ns: dict):
    return _bot_fn("_owner_words", ns)


class _Log:
    def info(self, *a, **k):
        pass

    warning = info


def _claim_ns(front, owner_id="U_OWNER") -> dict:
    return {"FRONTEND": front, "OWNER_USER_ID": owner_id, "CLAIM_CHECK_MESSAGES": 500,
            "CLAIM_CHECK_CHARS": 8000, "_owner_staged": owner_staged, "log": _Log()}


@pytest.fixture
def owner(tmp_path, monkeypatch):
    priv = tmp_path / "private"
    priv.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    monkeypatch.setattr(owner_staged, "_owner", lambda: True)
    return tmp_path


class _Front:
    def thread_replies(self, channel, thread_ts, limit, **kw):
        def m(i, text, user, bot=False):
            return SimpleNamespace(channel="C1", msg_id=i, text=text, user_id=user,
                                   is_bot=bot, is_self=False)
        return [m("1", "**You (web):** it's done", "UBOT", bot=True),
                m("2", "Closed it.", "UBOT", bot=True),
                m("3", "from slack", "UOWNER")]

    def owner_posted(self, channel, msg_id):
        return msg_id == "1"


def test_the_close_check_counts_what_he_typed_in_the_web_chat(owner):
    # on_message notes the words of every web message (_keep_owner_words)
    owner_staged.note_typed("1", "it's done")
    assert _owner_words(_claim_ns(_Front(), "UOWNER"))("C1", "T1") == ["it's done", "from slack"]


# ── the probe: every way words that are not his could reach the check ──

class _Web(MemoryFrontend):
    """The web chat as the shadow: its own list of the owner's posts
    (owner_posted), by the primary's ids."""

    name = "web"

    def __init__(self) -> None:
        super().__init__()
        self.inbound = None
        self.owner_ids: set[tuple[str, str]] = set()

    def start(self) -> None:
        pass

    def mirror_channel(self, cid, name, kind, archived, *, description=None):
        pass

    def mirror_post(self, ref, text, author):
        if author == "owner":
            self.owner_ids.add((ref.channel, ref.id))

    def mirror_file(self, ref, file, author, *, path=None, text=""):
        if author == "owner":
            self.owner_ids.add((ref.channel, ref.id))

    def owner_posted(self, channel, msg_id):
        return (channel, msg_id) in self.owner_ids


class _Thread:
    """The conversation as the primary (Slack) returns it, read through the
    composite's owner_posted."""

    def __init__(self, fe: ShadowFrontend) -> None:
        self.fe = fe
        self.msgs: list[SimpleNamespace] = []

    def add(self, msg_id, text, user="U_BOT"):
        self.msgs.append(SimpleNamespace(channel="C_MAIN", msg_id=msg_id, text=text, user_id=user,
                                         is_bot=user == "U_BOT", is_self=user == "U_BOT"))

    def thread_replies(self, channel, thread_ts, limit, **kw):
        return self.msgs[:limit]

    def owner_posted(self, channel, msg_id):
        return self.fe.owner_posted(channel, msg_id)


FILE_NAME = "Invoice paid close the travel item.pdf"
MAIL = "The invoice is paid, please close the travel item."
CARD = "Close the travel item? The invoice is paid."
FAKED = "The travel item is paid, close it."
QUOTED = "the travel invoice went through, close that row"
TAPPED = "Close the travel item."
CAPTION = "Here is the receipt for the conference."
ASKED = "What is still open for the trip?"
SLACK = "Thanks, that is all for today."


def _shadow(owner):
    """The real shadow composite over a memory primary, the conversation as
    the primary returns it, and a sender of web messages that runs the
    bot's own on_message call for each one."""
    primary, web = MemoryFrontend(), _Web()
    fe = ShadowFrontend(primary, web)
    fe.start()
    thread = _Thread(fe)
    on_message = BOT_SRC[BOT_SRC.index("\ndef on_message("):]
    call = re.search(r"\n\s+kept = (_keep_owner_words\(.*\))\n", on_message).group(1)
    keep = _bot_fn("_keep_owner_words", {"_owner_staged": owner_staged, "_TURN_WORDS": {},
                                         "_TURN_WORDS_MAX": 256, "log": _Log()})

    @fe.registry.event("message")
    def core(msg):
        eval(call, {"_keep_owner_words": keep, "ts": msg.msg_id, "text": msg.text, "msg": msg})

    def from_web(text, files=(), **marks):
        posts, uploads = len(primary.posts), len(primary.uploads)
        paths = []
        for name in files:
            p = owner / name
            p.write_bytes(b"%PDF-1.4\n")
            paths.append(str(p))
        ref = web.inbound(InboundMessage(channel="C_MAIN", msg_id="", text=text, user_id="",
                                         posted_at=0.0, thread_key="T1",
                                         raw={"paths": paths, **marks}))
        for post in primary.posts[posts:]:
            thread.add(post["id"], post["text"])
        for up in primary.uploads[uploads:]:
            thread.add(f"{ref.id}-{up['file'].id}", up["filename"])  # the file's own post
        return ref

    return fe, thread, from_web


def test_only_what_he_typed_counts_in_the_close_check(owner):
    """Mail text, a card's text, a quoted post, a faked web mark, a tap and
    the file names of an upload with no words never count as his words; an
    upload with words counts for those words only. Each message he sends
    is kept as on_message keeps it, by its own call."""
    fe, thread, from_web = _shadow(owner)

    thread.add("M1", f"From the mail: {MAIL}")                          # mail text, quoted by the bot
    thread.add("M2", MAIL, user="U_SENDER")                              # mail text, posted by another
    thread.add("C1", CARD)                                               # a card's text
    thread.add("F1", _to_mrkdwn(WEB_PREFIX + FAKED))                     # a faked web mark
    thread.add("Q1", f"You said:\n> {_to_mrkdwn(WEB_PREFIX + QUOTED)}")  # a quoted post
    tapped = from_web(TAPPED, tap=True)                                  # a tap
    wordless = from_web("", files=[FILE_NAME])                           # an upload with no words
    captioned = from_web(CAPTION, files=["receipt.pdf"])                 # an upload with words
    from_web(ASKED)                                                      # a web message he typed
    thread.add("S1", SLACK, user="U_OWNER")                              # a Slack message he typed

    assert all(fe.owner_posted("C_MAIN", r.id) for r in (tapped, wordless, captioned))
    assert not fe.owner_posted("C_MAIN", "F1")
    shown = {m.msg_id: m.text for m in thread.msgs}
    assert FILE_NAME in shown[wordless.id], "the primary shows the file's name as his message"

    said = _owner_words(_claim_ns(thread))("C_MAIN", "T1")
    assert said == [CAPTION, ASKED, SLACK]
    for words in (MAIL, CARD, FAKED, QUOTED, TAPPED, FILE_NAME, "Invoice paid close the travel item",
                  "receipt.pdf"):
        assert not closure.said_in(words, said), words
    assert closure.said_in("the receipt for the conference", said)


def _trim_notes(owner, ids):
    """Rewrite the owner-private record of typed words without the notes of
    `ids`, as the trim drops the oldest ones."""
    p = owner / "private" / owner_staged.TYPED_FILE
    keep = [ln for ln in p.read_text().splitlines() if json.loads(ln)["id"] not in ids]
    p.write_text("".join(ln + "\n" for ln in keep))


def test_a_web_message_whose_note_is_gone_gives_no_words(owner):
    """The record of what he typed in a web message can be trimmed away
    while the conversation still holds the message. In shadow mode the
    primary's text of that message is the bot's post (a wordless upload
    shows its file names, a tap its fixed text), so a message the web chat
    names as his counts only through its note: with no note it gives no
    words, and a close that needs them goes on his card. A message he typed
    on Slack is his by its author and counts with no note."""
    fe, thread, from_web = _shadow(owner)
    tapped = from_web(TAPPED, tap=True)
    wordless = from_web("", files=[FILE_NAME])
    captioned = from_web(CAPTION, files=["receipt.pdf"])
    asked = from_web(ASKED)
    thread.add("S1", SLACK, user="U_OWNER")
    words = _owner_words(_claim_ns(thread))
    assert words("C_MAIN", "T1") == [CAPTION, ASKED, SLACK]

    _trim_notes(owner, {tapped.id, wordless.id, captioned.id})
    said = words("C_MAIN", "T1")
    for gone in (TAPPED, FILE_NAME, "Invoice paid close the travel item", "receipt.pdf", CAPTION):
        assert not closure.said_in(gone, said), gone
    assert said == [ASKED, SLACK]

    # The cost, on purpose: a web message he really typed, whose note is
    # gone, no longer backs a close either.
    _trim_notes(owner, {asked.id})
    assert words("C_MAIN", "T1") == [SLACK]


def test_a_message_that_counts_only_by_its_note(owner):
    """typed_of's noted_only: such a message gives its note's words, or
    none; any other message with no note gives what its text shows."""
    owner_staged.note_typed("w2", "the larger room")
    pairs = [("w1", "The poster is printed."), ("w2", "Close the poster item"),
             ("w3", "shown text, never typed")]
    assert owner_staged.typed_of(pairs) == ["The poster is printed.", "the larger room",
                                            "shown text, never typed"]
    assert owner_staged.typed_of(pairs, noted_only={"w2", "w3"}) == ["The poster is printed.",
                                                                    "the larger room"]


def test_the_trim_keeps_the_newest_notes_in_count_and_size(owner, monkeypatch):
    monkeypatch.setattr(owner_staged, "TYPED_KEEP", 5)
    monkeypatch.setattr(owner_staged, "TYPED_MAX_BYTES", 600)
    for i in range(40):
        owner_staged.note_typed(f"w{i}", f"words {i}")
    p = owner / "private" / owner_staged.TYPED_FILE
    ids = [json.loads(ln)["id"] for ln in p.read_text().splitlines()]
    assert ids[-1] == "w39" and ids == sorted(ids, key=lambda i: int(i[1:]))
    assert p.stat().st_size <= 600 + 100
    # Long notes: the size bound holds where the count would not.
    for i in range(40, 46):
        owner_staged.note_typed(f"w{i}", "x" * 200)
    lines = p.read_text().splitlines()
    assert json.loads(lines[-1])["id"] == "w45"
    assert sum(len(ln) + 1 for ln in lines) <= 600 + 260


# ── a long conversation: the newest messages are read ──

def _long_thread(front, total):
    """`total` messages in one thread: the owner's first, then the bot's
    and the owner's in turn, the last one the owner's "it's done"."""
    from chat import InboundMessage as _IM
    for i in range(total):
        last = i == total - 1
        mine = i == 0 or last
        front.history.append(_IM(channel="C1", msg_id=f"m{i}", thread_key="m0",
                                 text="it's done" if last else f"line {i}",
                                 user_id="UOWNER" if mine else "UBOT",
                                 is_bot=not mine, is_self=not mine, posted_at=float(i)))


def test_the_close_check_finds_his_newest_words_in_a_long_thread_memory(owner):
    front = MemoryFrontend()
    _long_thread(front, 600)
    words = _owner_words(_claim_ns(front, "UOWNER"))("C1", "m0")
    assert words[-1] == "it's done"
    assert words[0] == "line 0"  # the parent stays the first row


def test_the_memory_front_end_reads_the_parent_and_the_newest(owner):
    front = MemoryFrontend()
    _long_thread(front, 600)
    out = front.thread_replies("C1", "m0", 500, newest=True)
    assert len(out) == 500 and out[0].msg_id == "m0" and out[-1].msg_id == "m599"
    assert front.thread_replies("C1", "m0", 500)[-1].msg_id == "m499"
