"""One function says where the EA tree is.

owner_trust.ea_dir() reads EA_DIR and gives its default, `~/.ea`. For a
test file run by hand with no tree named, the default is a path that
cannot exist, so such a run reaches none of the person's files. A module
with a default of its own does not get that answer. So no Python file
under preprocessor/, scripts/, deploy/, botcore/ or ea_plugins/, nor
ea-chat-bot.py, may spell the default, but the ones in ALLOWED, each with
its reason. `.ea` under another account's home, and `~/.ea/...` as a word
in a text, are not the default and are not counted. Shell files and
tests/ are outside this check. tests/test_private_dir_default.py does the
same for the owner-private directory.
"""
import ast
import importlib.util
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))
sys.path.insert(0, str(REPO / "preprocessor"))

import boundary_lint as bl  # noqa: E402

# {file: (how many times it spells the default, why it may)}. A count, so
# a new use in a listed file fails too.
ALLOWED = {
    "preprocessor/owner_trust.py": (2, "default_ea_dir, the one place that says it, and install_ea_dir, which "
                                       "reads the account's passwd home and not HOME"),
    "preprocessor/update_status.py": (1, "the updater's own module, which answers when the rest of the tree "
                                         "does not load"),
    "preprocessor/install_overlay.py": (2, "the account's passwd home and not HOME: the render runs through "
                                           "sudo, which may keep the caller's HOME"),
    "preprocessor/published_apps.py": (1, "setup runs it alone, isolated from the rest of the tree"),
    "preprocessor/home_briefing_queue.py": (1, "every ledger write loads it, with the standard library alone "
                                               "(tests/test_home_deeper.py)"),
    "preprocessor/style_analysis.py": (1, "a prefix taken off a path that is shown, never opened"),
    "ea_plugins/mail.py": (1, "a plugin's own process, which may run without the core's modules"),
    "scripts/ea-doctor.py": (1, "the default of an option; it answers when a module of the tree does not load"),
    "scripts/boundary-audit.py": (1, "the default of an option; it loads the modules it checks one by one"),
    "scripts/install/user_init.py": (1, "setup runs before the install exists and stands alone"),
    "scripts/install/setup_accounts.py": (3, "setup runs before the install exists and stands alone"),
    "deploy/docker/crontab.py": (1, "the container's scheduler, at its start: the home is an argument"),
}

# What gives a default by itself: a call of one of these is not a spelling.
READERS = {"ea_dir", "default_ea_dir", "install_ea_dir", "resident_home"}


def _name(call) -> str:
    f = call.func
    return f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")


def _text(node) -> str:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else ""


def _reads_ea_dir(node) -> bool:
    """`os.environ.get("EA_DIR"...)`, `os.getenv("EA_DIR"...)` or
    `os.environ["EA_DIR"]`."""
    if isinstance(node, ast.Call):
        return _name(node) in ("get", "getenv") and bool(node.args) and _text(node.args[0]) == "EA_DIR"
    return isinstance(node, ast.Subscript) and _text(node.slice) == "EA_DIR"


def _asks_the_reader(node) -> bool:
    return any(isinstance(n, ast.Call) and _name(n) in READERS for n in ast.walk(node))


def _own_home(node, held=frozenset()) -> bool:
    """The home of this process, somewhere in `node`: Path.home(),
    expanduser, HOME in the environment, the passwd entry of its uid, or
    one of the `held` names."""
    return any((isinstance(n, ast.Call) and _name(n) in ("home", "expanduser", "expandvars", "geteuid", "getuid"))
               or _text(n) == "HOME" or (isinstance(n, ast.Name) and n.id in held)
               for n in ast.walk(node))


# The calls that an expression for the home itself is made of, and no more.
HOME_CALLS = {"home", "expanduser", "expandvars", "geteuid", "getuid", "getpwuid", "get", "getenv",
              "Path", "str", "resolve", "realpath"}


def _is_home(node, held) -> bool:
    """`node` is the home itself and not a path under it."""
    return _own_home(node, held) and all(
        (_name(n) in HOME_CALLS or _name(n) in held) if isinstance(n, ast.Call)
        else not isinstance(n, (ast.BinOp, ast.JoinedStr)) and _text(n) in ("", "HOME", "$HOME", "~")
        for n in ast.walk(node))


def _held(tree) -> set[str]:
    """The names in one module that hold the home, and its functions that
    return it. A name counts in the whole module."""
    held, before = set(), None
    while held != before:
        before = set(held)
        for n in ast.walk(tree):
            if isinstance(n, (ast.Assign, ast.AnnAssign, ast.NamedExpr)) and n.value and _is_home(n.value, held):
                targets = n.targets if isinstance(n, ast.Assign) else [n.target]
                held |= {t.id for t in targets if isinstance(t, ast.Name)}
            elif isinstance(n, ast.FunctionDef) and any(
                    isinstance(r, ast.Return) and r.value and _is_home(r.value, held) for r in ast.walk(n)):
                held.add(n.name)
    return held


def _ea_piece(node) -> bool:
    """`.ea` as a path piece of a string in `node`."""
    return any(".ea" in _text(n).split("/") and not any(c.isspace() for c in _text(n)) for n in ast.walk(node))


def _spells(node, held) -> bool:
    # a default beside the read of EA_DIR, in the call or after `or`
    if isinstance(node, ast.Call) and _reads_ea_dir(node):
        default = node.args[1] if len(node.args) > 1 else \
            next((k.value for k in node.keywords if k.arg == "default"), None)
        return default is not None and not _asks_the_reader(default) \
            and not (isinstance(default, ast.Constant) and not default.value)
    if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or) and any(map(_reads_ea_dir, node.values[:-1])):
        last = node.values[-1]
        return not (_asks_the_reader(last) or (isinstance(last, ast.Constant) and not last.value)
                    or (isinstance(last, ast.Call) and _name(last) in ("get", "getenv")))
    # `.ea` under this process's own home, whatever stands around it
    if isinstance(node, (ast.BinOp, ast.Call, ast.JoinedStr)):
        return _own_home(node, held) and _ea_piece(node) and not _asks_the_reader(node)
    return False


def spelled(source: str) -> list[int]:
    """The lines of `source` that spell the default, once per line: the
    innermost expression that does."""
    lines = set()
    tree = ast.parse(source)
    held = _held(tree)

    def visit(node) -> bool:
        inside = [visit(c) for c in ast.iter_child_nodes(node)]
        if any(inside):
            return True
        if _spells(node, held):
            lines.add(node.lineno)
            return True
        return False

    visit(tree)
    return sorted(lines)


# What is scanned: the code an install runs. tests/ and shell files are
# outside it.
SCANNED = ("preprocessor/", "scripts/", "deploy/", "botcore/", "ea_plugins/")
SCANNED_FILES = ("ea-chat-bot.py",)


def _scan() -> dict:
    found = {}
    for rel in bl.repo_files(REPO):
        if not rel.endswith(".py") or not (rel.startswith(SCANNED) or rel in SCANNED_FILES):
            continue
        text = (REPO / rel).read_text(encoding="utf-8", errors="replace")
        if "EA_DIR" not in text and ".ea" not in text:
            continue
        lines = spelled(text)
        if lines:
            found[rel] = lines
    return found


def test_only_the_listed_files_spell_the_default():
    found = _scan()
    new = {rel: lines for rel, lines in found.items()
           if rel not in ALLOWED or len(lines) > ALLOWED[rel][0]}
    assert not new, ("these spell the EA tree's default themselves; call owner_trust.ea_dir() "
                     f"(or default_ea_dir() for the default alone): {new}")


def test_the_list_only_shrinks():
    found = _scan()
    for rel, (count, why) in ALLOWED.items():
        assert why.strip() and len(found.get(rel, [])) == count, \
            f"{rel}: listed for {count}, holds {len(found.get(rel, []))}; lower the count or drop the entry"


@pytest.mark.parametrize("line", [
    'p = Path(os.environ.get("EA_DIR", Path.home() / ".ea"))',
    'p = Path(os.environ.get("EA_DIR", str(Path.home() / ".ea"))) / "state"',
    'p = Path(os.environ.get("EA_DIR") or Path.home() / ".ea")',
    'p = Path(arg or os.environ.get("EA_DIR") or (home / ".ea"))',
    'p = os.getenv("EA_DIR", os.path.expanduser("~/.ea"))',
    'p = os.environ.get("EA_DIR", "/home/made-up/.ea")',
    'p = Path(os.environ["EA_DIR"]) if "EA_DIR" in os.environ else Path.home() / ".ea"',
    'p = Path.home() / ".ea" / "state" / "x.json"',
    'p = Path("~/.ea/state").expanduser()',
    'p = os.path.join(os.environ["HOME"], ".ea", "state")',
    'p = f"{Path.home()}/.ea/state"',
    'p = Path(pwd.getpwuid(os.geteuid()).pw_dir) / ".ea"',
    'p = os.path.expandvars("$HOME/.ea")',
])
def test_what_counts_as_spelling_it(line):
    assert spelled(line + "\n") == [1]


@pytest.mark.parametrize("held", [
    "home = Path.home()",
    'home = Path(os.environ["HOME"])',
    'user = os.path.expanduser("~")\nhome = Path(user)',
])
@pytest.mark.parametrize("line", [
    'p = home / ".ea"',
    'p = Path(os.environ["EA_DIR"]) if os.environ.get("EA_DIR") else home / ".ea"',
])
def test_a_home_held_in_a_name_counts(held, line):
    source = f"{held}\n{line}\n"
    assert spelled(source) == [source.count("\n")]


def test_a_home_that_a_function_returns_counts():
    source = ("def _home():\n    return Path(pwd.getpwuid(os.geteuid()).pw_dir)\n"
              "def roots():\n    h = _home()\n    return h / '.ea' / 'docs'\n")
    assert spelled(source) == [5]


def test_a_name_that_holds_another_path_does_not_count():
    assert spelled("home = Path.home() / 'work'\np = home / '.ea'\n") == []
    assert spelled("home = owner_trust.resident_home()\np = home / '.ea'\n") == []


@pytest.mark.parametrize("line", [
    'p = owner_trust.ea_dir() / "state"',
    'p = Path(os.environ.get("EA_DIR") or owner_trust.default_ea_dir())',
    'p = Path(os.environ.get("EA_DIR", owner_trust.resident_home() / ".ea"))',
    'p = os.environ.get("EA_DIR", "")',
    'p = os.environ.get("EA_DIR") or ""',
    'named = os.environ.get("EA_DIR") or os.environ.get("EA_PRIVATE_DIR")',
    'p = BOT_HOME / ".ea" / "state"',
    'print("the file is in ~/.ea/config")',
    'p = Path.home() / ".ea-private"',
])
def test_what_does_not_count(line):
    assert spelled(line + "\n") == []


# Modules that read it at import, one at each call, and one as a string.
READ = [
    ("onboarding", lambda m: m.EA_DIR),
    ("ea_channels", lambda m: m.EA_DIR),
    ("home_screen", lambda m: m._ea_dir()),
    ("poll_filler", lambda m: Path(m.EA_DIR)),
]


@pytest.mark.parametrize("module, get", READ)
def test_the_modules_follow_owner_trust(module, get, monkeypatch, tmp_path):
    """The setting when it is set, and without it the one default,
    whatever that is."""
    import owner_trust
    monkeypatch.setattr(owner_trust, "default_ea_dir", lambda: tmp_path / "made-up-default")
    for value, want in ((str(tmp_path / "set"), "set"), (None, "made-up-default")):
        if value:
            monkeypatch.setenv("EA_DIR", value)
        else:
            monkeypatch.delenv("EA_DIR")
        assert get(_fresh(module, monkeypatch)) == tmp_path / want


def _fresh(module: str, monkeypatch):
    """A new copy of `module`, which leaves the loaded one as it is."""
    spec = importlib.util.spec_from_file_location(f"fresh_{module}", REPO / "preprocessor" / f"{module}.py")
    mod = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, mod)
    spec.loader.exec_module(mod)
    return mod


def test_the_default_is_the_home_of_the_account_and_none_for_a_hand_run_test(monkeypatch, tmp_path):
    import owner_trust
    monkeypatch.delenv("EA_DIR", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(owner_trust, "hand_run_test", lambda: False)
    assert owner_trust.ea_dir() == owner_trust.default_ea_dir() == tmp_path / ".ea"
    monkeypatch.setattr(owner_trust, "hand_run_test", lambda: True)
    assert owner_trust.ea_dir() == owner_trust.default_ea_dir() == Path(owner_trust.NO_EA_DIR)
    monkeypatch.setenv("EA_DIR", str(tmp_path / "set"))
    assert owner_trust.ea_dir() == tmp_path / "set"


def test_an_empty_ea_dir_is_the_current_folder(monkeypatch):
    """Set but empty is not "unset" here, as it is for EA_PRIVATE_DIR."""
    import owner_trust
    monkeypatch.setattr(owner_trust, "default_ea_dir", lambda: pytest.fail("the default was used"))
    monkeypatch.setenv("EA_DIR", "")
    assert owner_trust.ea_dir() == Path("")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
