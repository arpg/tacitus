"""The chat bot's source text as the tests read it: ea-chat-bot.py, then
each module its code moved to (preprocessor/chatbot/, docs/dev/bot-split.md).

A test that reads the bot's text for a function, a block or a string
reads `text()`, so it finds the code wherever the code now lives. After
each file comes a line of its own, `def _end_of_file():`, so a slice from
one def to the next stops at the end of the file the def is in. A block
between two markers is `block(start, end)`: when a part took the start of
an old block and the rest stayed in ea-chat-bot.py, the block ends where
the part's file ends.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BOT = ROOT / "ea-chat-bot.py"
PARTS = ROOT / "preprocessor" / "chatbot"
END_OF_FILE = "\n\ndef _end_of_file():\n    pass\n"


def files() -> list[Path]:
    """ea-chat-bot.py first, then the part modules by name."""
    return [BOT] + sorted(p for p in PARTS.glob("*.py") if p.name != "__init__.py")


def part(name: str) -> Path:
    """The file of one part module, preprocessor/chatbot/<name>.py."""
    return PARTS / f"{name}.py"


def text() -> str:
    """The bot's whole source, each file followed by END_OF_FILE."""
    return "".join(p.read_text(encoding="utf-8") + END_OF_FILE for p in files())


def block(start: str, end: str) -> str:
    """The text from `start` up to `end`, in the first file that holds
    `start`. In a part, a block whose `end` stayed in ea-chat-bot.py ends
    where the part's file ends; in ea-chat-bot.py, `end` must follow."""
    for p in files():
        t = p.read_text(encoding="utf-8")
        i = t.find(start)
        if i < 0:
            continue
        j = t.find(end, i)
        if j < 0 and p == BOT:
            raise ValueError(f"{end!r} does not follow {start!r} in {BOT.name}")
        return t[i:j if j >= 0 else len(t)]
    raise ValueError(f"no file of the bot holds {start!r}")
