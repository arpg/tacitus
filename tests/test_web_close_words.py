"""The close check after a chat turn counts what the owner typed in the web
chat. In shadow mode his web message reaches the primary (Slack) as the
bot's post; the check read only the owner's own Slack posts, found no word
of his, and kept the rows open (2026-12-10)."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(1, str(REPO))
sys.path.insert(0, str(REPO / "tests"))

import bot_source  # noqa: E402
import owner_staged  # noqa: E402

BOT_SRC = bot_source.text()


def _owner_words(ns: dict):
    start = BOT_SRC.index("\ndef _owner_words(") + 1
    end = BOT_SRC.index("\ndef ", start + 10)
    exec(compile(BOT_SRC[start:end], "ea-chat-bot.py[_owner_words]", "exec"), ns)
    return ns["_owner_words"]


class _Front:
    def thread_replies(self, channel, thread_ts, limit):
        def m(i, text, user, bot=False):
            return SimpleNamespace(channel="C1", msg_id=i, text=text, user_id=user,
                                   is_bot=bot, is_self=False)
        return [m("1", "**You (web):** it's done", "UBOT", bot=True),
                m("2", "Closed it.", "UBOT", bot=True),
                m("3", "from slack", "UOWNER")]

    def owner_posted(self, channel, msg_id):
        return msg_id == "1"


def test_the_close_check_counts_what_he_typed_in_the_web_chat(tmp_path, monkeypatch):
    priv = tmp_path / "private"
    priv.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    ns = {"FRONTEND": _Front(), "OWNER_USER_ID": "UOWNER", "CLAIM_CHECK_MESSAGES": 500,
          "CLAIM_CHECK_CHARS": 8000, "_owner_staged": owner_staged,
          "log": SimpleNamespace(warning=lambda *a, **k: None)}
    assert _owner_words(ns)("C1", "T1") == ["it's done", "from slack"]
