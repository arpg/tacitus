"""The owner-private stores: the path of an owner-only store in the
owner-only private directory, with the one-time copy of an older store
from the resident's state directory. A part that keeps a store makes its
path with it as the part is imported, so it is imported here, not bound.

Moved from ea-chat-bot.py with every body unchanged (docs/dev/bot-split.md).
"""
import json
import logging
import os
from pathlib import Path
from preprocessor import chat as _chat, resident_io as _resident_io

# Bound by ea-chat-bot.py when it imports this module (chatbot.bind):
# the bot's own objects, made once at its start and never replaced.
BOUND = ("EA_DIR",)
EA_DIR = None


def _private_state(name: str) -> Path:
    """The path of an owner-only store in the owner-only private dir, out of
    the LLM user's reach (~/.ea/state is ea-bot-owned and group-writable).
    When the store is not there yet but an older copy is in ~/.ea/state,
    that copy is read once with the resident's access, taken only when it
    is a JSON object, and written over (mode 0600); the move is logged and
    the old file is left for the doctor to flag."""
    new = _chat.private_dir() / name
    old = EA_DIR / "state" / name
    try:
        if not new.exists():
            text = _resident_io.read_text(old)
            if text is not None:
                if not isinstance(json.loads(text), dict):
                    raise ValueError("not a JSON object")
                new.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                fd = os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as f:
                    f.write(text.encode("utf-8"))
                logging.getLogger("ea-chat-bot").info(
                    f"private state: copied {old} to {new}; remove the old copy")
    except FileExistsError:
        pass
    except (OSError, ValueError) as e:
        logging.getLogger("ea-chat-bot").warning(
            f"private state: did not copy {old} to {new}: {e}")
    return new
