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


def bind_private_state() -> None:
    """Make the parts importable alone, outside the bot. A part that keeps a
    store makes the store's path as it is imported, with
    private_state._private_state, and the bot binds that part its EA tree
    before it imports any other (docs/dev/bot-split.md). A test that
    imports a part alone calls this first: private_state gets the test's
    own tree (EA_DIR, a scratch one from conftest.py) unless it has one."""
    import os
    from preprocessor.chatbot import private_state
    if private_state.EA_DIR is None:
        private_state.EA_DIR = Path(os.environ["EA_DIR"])


def files() -> list[Path]:
    """ea-chat-bot.py first, then the part modules by name."""
    return [BOT] + sorted(p for p in PARTS.glob("*.py") if p.name != "__init__.py")


def part(name: str) -> Path:
    """The file of one part module, preprocessor/chatbot/<name>.py."""
    return PARTS / f"{name}.py"


def text() -> str:
    """The bot's whole source, each file followed by END_OF_FILE."""
    return "".join(p.read_text(encoding="utf-8") + END_OF_FILE for p in files())


def defs(first: str, last: str) -> str:
    """The text of the top-level statements from the one that defines
    `first` to the one that defines `last`, comments between them
    included, in the file that holds both: a block named by what it
    defines, the same in the bot or in the part a move put it in."""
    import ast
    for p in files():
        t = p.read_text(encoding="utf-8")
        where = {}
        for n in ast.parse(t).body:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names = [n.name]
            elif isinstance(n, (ast.Assign, ast.AnnAssign)):
                names = [x.id for tg in (n.targets if isinstance(n, ast.Assign) else [n.target])
                         for x in ast.walk(tg) if isinstance(x, ast.Name)]
            else:
                continue
            for nm in names:
                where.setdefault(nm, n)
        if first not in where:
            continue
        if last not in where or where[last].lineno < where[first].lineno:
            raise ValueError(f"{p.name} defines {first!r} and not {last!r} after it")
        a, b = where[first], where[last]
        start = min([a.lineno] + [d.lineno for d in getattr(a, "decorator_list", [])])
        return "".join(t.splitlines(keepends=True)[start - 1:b.end_lineno])
    raise ValueError(f"no file of the bot defines {first!r}")


def block(start: str, end: str) -> str:
    """The text from `start` up to `end`, in the first file that holds
    `start`. In a part, a block whose `end` is not in the part's file (it
    stayed in ea-chat-bot.py, or went to another part) ends where the
    part's file ends; in ea-chat-bot.py, `end` must follow."""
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
