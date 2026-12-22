"""The chat bot's source text as the tests read it: ea-chat-bot.py, then
each module its code moved to (preprocessor/chatbot/, docs/dev/bot-split.md).

A test that reads the bot's text for a function, a block or a string
reads `text()`, so it finds the code wherever the code now lives. After
each file comes a line of its own, `def _end_of_file():`, so a slice from
one def to the next stops at the end of the file the def is in. In
ea-chat-bot.py each part's import block and each late bind stands as a
line of its own, `def _part_block():`, so a slice of the bot's own code
stops where a part's code began, and never takes the bot's wiring. A
block between two markers is `block(start, end)`: when a part took the
start of an old block and the rest stayed in ea-chat-bot.py, the block
ends where the part's file ends; when a part took its end, it ends where
that part's code began in the bot.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BOT = ROOT / "ea-chat-bot.py"
PARTS = ROOT / "preprocessor" / "chatbot"
END_OF_FILE = "\n\ndef _end_of_file():\n    pass\n"
PART_BLOCK = "def _part_block():\n    pass\n"
# The first line of a part's import block or a late bind in the bot
# (scripts/dev/bot_split.py writes them; the blocks of the parts written as
# new code name the part alone).
_BLOCK_HEAD = re.compile(r"^# ── (?:Moved to |Bound: )?preprocessor/chatbot/", re.M)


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


def read(path: Path) -> str:
    """One file of the bot as the tests read it: ea-chat-bot.py with each
    part's import block and each late bind as PART_BLOCK, a part as it is."""
    import ast
    t = path.read_text(encoding="utf-8")
    if path != BOT:
        return t
    lines = t.splitlines(keepends=True)
    stmts = [(n.lineno, n.end_lineno, _wiring(n)) for n in ast.parse(t).body]
    out, ln = [], 1
    for m in _BLOCK_HEAD.finditer(t):
        head = t.count("\n", 0, m.start()) + 1
        if head < ln:
            continue
        # The block: its comment lines, then the wiring statements after
        # them, up to the first statement that is the bot's own code.
        end = head
        for s, e, wiring in stmts:
            if s > head:
                if not wiring:
                    break
                end = e
        out += lines[ln - 1:head - 1] + [PART_BLOCK]
        ln = end + 1
    return "".join(out + lines[ln - 1:])


def _wiring(n) -> bool:
    """A statement of a part's import block or late bind in the bot."""
    import ast
    if isinstance(n, ast.ImportFrom):
        return (n.module or "").startswith("preprocessor.chatbot") or (
            n.module == "preprocessor" and [a.name for a in n.names] == ["chatbot"])
    return (isinstance(n, ast.Expr) and isinstance(n.value, ast.Call)
            and ast.unparse(n.value.func) == "_chatbot.bind")


def text() -> str:
    """The bot's whole source, each file followed by END_OF_FILE."""
    return "".join(read(p) + END_OF_FILE for p in files())


def defs(first: str, last: str) -> str:
    """The text of the top-level statements from the one that defines
    `first` to the one that defines `last`, comments between them
    included, in the file that holds both: a block named by what it
    defines, the same in the bot or in the part a move put it in."""
    import ast
    for p in files():
        t = p.read_text(encoding="utf-8")
        where, bound = {}, set()
        for n in ast.parse(t).body:
            if isinstance(n, ast.Assign) and [ast.unparse(x) for x in n.targets] == ["BOUND"]:
                bound = set(ast.literal_eval(n.value))
        for n in ast.parse(t).body:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names = [n.name]
            elif isinstance(n, (ast.Assign, ast.AnnAssign)):
                names = [x.id for tg in (n.targets if isinstance(n, ast.Assign) else [n.target])
                         for x in ast.walk(tg) if isinstance(x, ast.Name)]
                # a part's placeholder for a name the bot binds it is not its own
                names = [nm for nm in names if nm not in bound]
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


# The message turn: its five phases in the order they run, then the state
# they share and handle_message_async, which calls them and holds the
# exception handlers and the `finally` (docs/dev/bot-split.md, Part 5).
TURN = ("_turn_gate", "_turn_session", "_turn_prompt", "_turn_run", "_turn_after", "TurnState",
        "handle_message_async")

# The prompt phase's four templates (turn_prompt.py).
TEMPLATES = ("scheduling_prompt", "reply_prompt", "main_prompt", "continuation_prompt")


def turn() -> str:
    """The message turn's code (TURN), each function found by its name
    wherever it lives, the bot or a part, one after the other."""
    return "\n".join(defs(n, n) for n in TURN)


def templates() -> str:
    """The four templates the prompt phase builds, one builder after the other."""
    return "\n".join(defs(n, n) for n in TEMPLATES)


def block(start: str, end: str) -> str:
    """The text from `start` up to `end`, in the first file that holds
    `start`. In a part, a block whose `end` is not in the part's file (it
    stayed in ea-chat-bot.py, or went to another part) ends where the
    part's file ends; in ea-chat-bot.py, a block whose `end` went to a
    part ends at the first part block after `start`."""
    for p in files():
        t = read(p)
        i = t.find(start)
        if i < 0:
            continue
        j = t.find(end, i)
        if j < 0 and p == BOT:
            j = t.find(PART_BLOCK, i)
            if j < 0 or end not in text():
                raise ValueError(f"{end!r} does not follow {start!r} in {BOT.name}")
        return t[i:j if j >= 0 else len(t)]
    raise ValueError(f"no file of the bot holds {start!r}")
