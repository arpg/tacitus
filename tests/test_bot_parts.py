"""The chat bot's parts (preprocessor/chatbot/, docs/dev/bot-split.md): code
moved out of ea-chat-bot.py stays reachable and wired as it was, in every
commit, a later edit of a function's body included. This is the wiring
half of `scripts/dev/bot_split.py check` (its structure), pinned in the
wall; the other half, that a move changes no function, is `check` on the
commits that move code, which needs git and the commit before.

- every top-level name of the bot and its parts is defined in one file;
- ea-chat-bot.py imports back every name a part defines, so `bot.<name>`
  and every call in the bot resolve as before the move, and each name it
  imports exists in the part;
- a part never imports ea-chat-bot.py, and the parts import each other in
  one direction only;
- each part's BOUND names are bound by one chatbot.bind call in the bot,
  with the same names, each to the bot's object of that name, after the
  bot made each of them;
- a part with handlers registers them on the bot's registry: it imports
  `app` from the package, which the bot sets to its registry right where
  it makes it, before it imports such a part;
- every name a part's code reads is defined, imported or bound in the
  part itself;
- every part imports, and the release smoke compiles it.
"""
import ast
import builtins
import importlib
import symtable
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BOT = ROOT / "ea-chat-bot.py"
PKG = ROOT / "preprocessor" / "chatbot"
PARTS = sorted(p for p in PKG.glob("*.py") if p.name != "__init__.py")
BOT_TREE = ast.parse(BOT.read_text(encoding="utf-8"))


def _tree(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"))


def _bound(part: Path) -> set:
    for n in _tree(part).body:
        if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "BOUND" for t in n.targets):
            return set(ast.literal_eval(n.value))
    return set()


def _defined(part: Path) -> set:
    """What the part's own code defines at top level: its functions,
    classes and assignments, without BOUND and the names it is bound."""
    out = set()
    for n in _tree(part).body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.add(n.name)
        elif isinstance(n, (ast.Assign, ast.AnnAssign)):
            targets = n.targets if isinstance(n, ast.Assign) else [n.target]
            for t in targets:
                for x in ast.walk(t):
                    if isinstance(x, ast.Name):
                        out.add(x.id)
    return out - {"BOUND", "log"} - _bound(part)


def _bound_by_imports(part: Path) -> set:
    out = set()
    for n in _tree(part).body:
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            out |= {(a.asname or a.name).split(".")[0] for a in n.names}
    return out


def _bot_imports_of(module: str) -> list:
    return [n for n in BOT_TREE.body if isinstance(n, ast.ImportFrom) and n.module == module]


def test_there_are_parts_and_the_bot_imports_each_one():
    assert PARTS, "no part modules under preprocessor/chatbot/"
    for part in PARTS:
        assert len(_bot_imports_of(f"preprocessor.chatbot.{part.stem}")) == 1, part.stem


@pytest.mark.parametrize("part", PARTS, ids=lambda p: p.stem)
def test_the_bot_imports_back_every_name_the_part_defines(part):
    (imp,) = _bot_imports_of(f"preprocessor.chatbot.{part.stem}")
    got = {a.asname or a.name for a in imp.names}
    assert all(a.asname is None for a in imp.names), "a part's names keep their own names in the bot"
    assert _defined(part) <= got, sorted(_defined(part) - got)
    assert got <= _defined(part) | _bound_by_imports(part), sorted(got - _defined(part) - _bound_by_imports(part))


def test_each_top_level_name_is_defined_in_one_file():
    """A function, class or value lives in the bot or in one part, never in
    two: the bot's import of a part's name would hide the bot's own, and a
    second part's copy would drift from the first."""
    where = {}
    for path in [BOT] + PARTS:
        names = _defined(path) if path != BOT else {
            nm for n in BOT_TREE.body if not isinstance(n, (ast.Import, ast.ImportFrom))
            for nm in ([n.name] if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                       else [x.id for x in ast.walk(n) if isinstance(x, ast.Name)
                             and isinstance(x.ctx, ast.Store)] if isinstance(n, (ast.Assign, ast.AnnAssign))
                       else [])}
        for nm in names:
            where.setdefault(nm, []).append(path.name)
    assert {nm: f for nm, f in where.items() if len(f) > 1} == {}


@pytest.mark.parametrize("part", PARTS, ids=lambda p: p.stem)
def test_a_part_never_imports_the_bot(part):
    text = part.read_text(encoding="utf-8")
    assert "ea-chat-bot" not in "".join(
        ast.unparse(n) for n in _tree(part).body if isinstance(n, (ast.Import, ast.ImportFrom)))
    assert "ea_chat_bot" not in text and "spec_from_file_location" not in text


def test_the_parts_import_each_other_in_one_direction():
    edges = {}
    for part in PARTS:
        edges[part.stem] = {n.module.rsplit(".", 1)[1] for n in ast.walk(_tree(part))
                            if isinstance(n, ast.ImportFrom) and (n.module or "").startswith("preprocessor.chatbot.")}
    seen, stack = set(), []

    def visit(m):
        assert m not in stack, f"the parts import in a cycle: {' -> '.join(stack + [m])}"
        if m in seen:
            return
        stack.append(m)
        for dep in edges.get(m, ()):
            visit(dep)
        stack.pop()
        seen.add(m)
    for m in edges:
        visit(m)


def test_each_bound_name_is_bound_once_with_the_bots_object_of_that_name():
    calls = {}
    for n in BOT_TREE.body:
        if isinstance(n, ast.Expr) and isinstance(n.value, ast.Call) and ast.unparse(n.value.func) == "_chatbot.bind":
            part = ast.unparse(n.value.args[0])
            assert part not in calls, f"{part} is bound twice"
            calls[part] = n.value
    for part in PARTS:
        bound = _bound(part)
        call = calls.pop(f"_{part.stem}_part", None)
        if not bound:
            assert call is None, part.stem
            continue
        assert call is not None, f"{part.stem} lists BOUND names and the bot never binds them"
        assert {k.arg for k in call.keywords} == bound, part.stem
        for k in call.keywords:
            assert isinstance(k.value, ast.Name) and k.value.id == k.arg, (part.stem, k.arg)
    assert not calls, f"bind calls for no part: {sorted(calls)}"


def _bot_line_of(pred) -> list:
    return [n.lineno for n in BOT_TREE.body if pred(n)]


def test_each_part_is_bound_after_the_bot_made_every_name_it_is_bound_to():
    """A bind call can come after the part's import (docs/dev/bot-split.md,
    a late bind): every name it gives is made by a statement above it."""
    first_made = {}
    for n in BOT_TREE.body:
        targets = []
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            targets = [n.name]
        elif isinstance(n, (ast.Assign, ast.AnnAssign)):
            for tg in (n.targets if isinstance(n, ast.Assign) else [n.target]):
                targets += [x.id for x in ast.walk(tg) if isinstance(x, ast.Name)]
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            targets = [(a.asname or a.name).split(".")[0] for a in n.names]
        elif isinstance(n, (ast.If, ast.Try, ast.For, ast.With)):
            targets = [x.id for x in ast.walk(n) if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Store)]
        for nm in targets:
            first_made.setdefault(nm, n.lineno)
    for n in BOT_TREE.body:
        if isinstance(n, ast.Expr) and isinstance(n.value, ast.Call) and ast.unparse(n.value.func) == "_chatbot.bind":
            part = ast.unparse(n.value.args[0])
            assert first_made.get(part, 10 ** 9) < n.lineno, f"{part} is bound before it is imported"
            for k in n.value.keywords:
                assert first_made.get(k.arg, 10 ** 9) < n.lineno, (part, k.arg)


def _handler_parts() -> list:
    return [p for p in PARTS if any(isinstance(d, ast.Call) and ast.unparse(d.func).startswith("app.")
                                    for n in _tree(p).body if hasattr(n, "decorator_list")
                                    for d in n.decorator_list)]


def test_a_part_with_handlers_registers_them_on_the_bots_registry():
    """The decorators run as the part is imported: the part imports `app`
    from the package, and the bot puts its registry there right after it
    makes it, before it imports any part with handlers."""
    if not _handler_parts():
        return
    (made,) = _bot_line_of(lambda n: isinstance(n, ast.Assign) and ast.unparse(n) == "app = FRONTEND.registry")
    (shared,) = _bot_line_of(lambda n: isinstance(n, ast.Assign) and ast.unparse(n) == "_chatbot.app = app")
    assert made < shared
    assert all(not (made < ln < shared) for ln in _bot_line_of(lambda n: not isinstance(n, ast.Expr))), \
        "the registry goes on the package right where the bot makes it"
    for part in _handler_parts():
        assert any(isinstance(n, ast.ImportFrom) and n.module == "preprocessor.chatbot"
                   and [a.name for a in n.names] == ["app"] for n in _tree(part).body), part.stem
        (imp,) = _bot_imports_of(f"preprocessor.chatbot.{part.stem}")
        assert imp.lineno > shared, f"{part.stem} is imported before the bot shares its registry"


def _unresolved(text: str) -> dict:
    """{name: the function that reads it} for each global the module's code
    reads that the module never defines, imports or assigns, and that is no
    builtin: Python finds such a name only when the line runs."""
    top = symtable.symtable(text, "<part>", "exec")
    defined = {s.get_name() for s in top.get_symbols()
               if s.is_assigned() or s.is_imported() or s.is_namespace()}
    defined |= set(dir(builtins)) | {"__file__", "__name__", "__doc__", "__spec__", "__package__",
                                     "__conditional_annotations__"}

    def assigned_as_global(table):
        for s in table.get_symbols():
            if s.is_global() and s.is_assigned():
                defined.add(s.get_name())
        for child in table.get_children():
            assigned_as_global(child)
    out = {s.get_name(): "<module>" for s in top.get_symbols()
           if s.is_referenced() and s.get_name() not in defined}

    def read(table):
        for s in table.get_symbols():
            if s.is_referenced() and s.is_global() and s.get_name() not in defined:
                out.setdefault(s.get_name(), table.get_name())
        for child in table.get_children():
            read(child)
    for child in top.get_children():
        assigned_as_global(child)
    for child in top.get_children():
        read(child)
    return out


@pytest.mark.parametrize("part", PARTS, ids=lambda p: p.stem)
def test_every_name_a_part_reads_is_defined_imported_or_bound_in_it(part):
    """A part reads each name from its own module: its own code, an import,
    or a BOUND placeholder the bot binds. A name only the bot has would
    fail at the line that reads it, a press or a turn later; a name that
    moved to another part is imported from it or bound."""
    assert _unresolved(part.read_text(encoding="utf-8")) == {}
    broken = part.read_text(encoding="utf-8") + "\n\ndef _probe():\n    return _a_name_no_file_has\n"
    assert _unresolved(broken) == {"_a_name_no_file_has": "_probe"}


def test_bind_refuses_a_part_whose_handlers_are_on_another_registry():
    from preprocessor import chatbot

    class Part:
        __name__ = "part"
        BOUND = ()
        app = object()
    with pytest.raises(RuntimeError):
        chatbot.bind(Part)
    Part.app = chatbot.app
    chatbot.bind(Part)


def test_bind_takes_exactly_the_bound_names():
    from preprocessor import chatbot

    class Part:
        __name__ = "part"
        BOUND = ("A", "B")
        A = B = None
    chatbot.bind(Part, A=1, B=2)
    assert (Part.A, Part.B) == (1, 2)
    with pytest.raises(TypeError):
        chatbot.bind(Part, A=1)
    with pytest.raises(TypeError):
        chatbot.bind(Part, A=1, B=2, C=3)


@pytest.fixture(scope="module")
def _store_paths(tmp_path_factory):
    """A part that keeps a store makes its path as it is imported, with
    private_state._private_state, which the bot binds its EA tree before it
    imports any other part: here a scratch one, and a scratch owner-private
    directory."""
    sys.path.insert(0, str(ROOT / "preprocessor"))
    sys.path.insert(0, str(ROOT))
    scratch = tmp_path_factory.mktemp("parts")
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("EA_PRIVATE_DIR", str(scratch / "private"))
        from preprocessor.chatbot import private_state
        mp.setattr(private_state, "EA_DIR", scratch / "ea")
        yield


@pytest.mark.parametrize("part", PARTS, ids=lambda p: p.stem)
def test_every_part_imports_and_has_every_name_the_bot_imports(part, _store_paths):
    """The imports a part makes resolve, as they do inside the bot
    (preprocessor/ on sys.path, as ea-chat-bot.py puts it)."""
    mod = importlib.import_module(f"preprocessor.chatbot.{part.stem}")
    (imp,) = _bot_imports_of(f"preprocessor.chatbot.{part.stem}")
    missing = [a.name for a in imp.names if not hasattr(mod, a.name)]
    assert not missing, missing


def test_the_release_smoke_and_ci_compile_every_part():
    """scripts/update.py's smoke compiles each entry point before a release
    is switched in, and CI's syntax check compiles the bot; the parts run
    in the bot, so both compile them too."""
    update = (ROOT / "scripts" / "update.py").read_text(encoding="utf-8")
    smoke = update[update.index("def smoke("):update.index("\ndef ", update.index("def smoke(") + 1)]
    assert '(tree / "preprocessor" / "chatbot").glob("*.py")' in smoke
    workflow = ROOT / ".github" / "workflows" / "ci.yml"
    if workflow.exists():  # an installed tree and the container's copy carry no workflows
        assert ("python3 -m py_compile ea-chat-bot.py preprocessor/chatbot/*.py"
                in workflow.read_text(encoding="utf-8"))
