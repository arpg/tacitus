"""preprocessor/release_packages.py: a release's own Python packages go
first on the path of that release's processes, and only when the folder
and its record are the owner's and name this interpreter
(docs/updates.md, "New packages"). And every module that imports a
package from outside the standard library imports it first."""
from __future__ import annotations

import ast
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
HOOK = REPO / "preprocessor" / "release_packages.py"


def _hook():
    spec = importlib.util.spec_from_file_location("release_packages_under_test", HOOK)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _release(tmp_path: Path, record: dict | None = None) -> Path:
    tree = tmp_path / "v0.1.3"
    (tree / ".packages" / "made_up_client").mkdir(parents=True)
    (tree / ".packages" / "made_up_client" / "__init__.py").write_text("VERSION = '1.2.3'\n")
    os.chmod(tree, 0o750)
    os.chmod(tree / ".packages", 0o755)
    rp = _hook()
    doc = dict(rp.interpreter(), release="v0.1.3", installed=[{"name": "made-up-client", "version": "1.2.3"}])
    if record is not None:
        doc.update(record)
    (tree / ".packages.json").write_text(json.dumps(doc))
    os.chmod(tree / ".packages.json", 0o644)
    return tree


def test_the_folder_goes_before_the_interpreter_s_own_packages(tmp_path, monkeypatch):
    tree = _release(tmp_path)
    rp = _hook()
    path = ["/x/scripts", "/usr/lib/python3.12", "/home/o/.local/lib/python3.12/site-packages",
            "/usr/lib/python3/dist-packages"]
    monkeypatch.setattr(sys, "path", list(path))
    assert rp.activate(str(tree)) == str(tree / ".packages")
    assert sys.path == path[:2] + [str(tree / ".packages")] + path[2:]
    assert rp.activate(str(tree)) and sys.path.count(str(tree / ".packages")) == 1
    assert rp.ACTIVE == str(tree / ".packages")
    monkeypatch.setattr(sys, "path", ["/x/scripts"])
    rp.activate(str(tree))
    assert sys.path == ["/x/scripts", str(tree / ".packages")]


@pytest.mark.parametrize("spoil", [
    "no record", "another python", "another platform", "another machine", "another environment",
    "record is a link", "folder is a link", "folder others can write", "record others can write",
    "tree others can write", "record is not json"])
def test_anything_amiss_changes_nothing(tmp_path, monkeypatch, spoil):
    tree = _release(tmp_path, {"another python": {"python": "cpython-29"},
                               "another platform": {"platform": "made-up-os"},
                               "another machine": {"machine": "made-up-cpu"},
                               "another environment": {"prefix": "/made-up/venv"}}.get(spoil))
    if spoil == "no record":
        (tree / ".packages.json").unlink()
    elif spoil == "record is a link":
        real = tmp_path / "elsewhere.json"
        os.replace(tree / ".packages.json", real)
        (tree / ".packages.json").symlink_to(real)
    elif spoil == "folder is a link":
        os.replace(tree / ".packages", tmp_path / "pk")
        (tree / ".packages").symlink_to(tmp_path / "pk")
    elif spoil == "folder others can write":
        os.chmod(tree / ".packages", 0o777)
    elif spoil == "record others can write":
        os.chmod(tree / ".packages.json", 0o666)
    elif spoil == "tree others can write":
        os.chmod(tree, 0o770)
    elif spoil == "record is not json":
        (tree / ".packages.json").write_text("{not json")
    rp = _hook()
    before = list(sys.path)
    monkeypatch.setattr(sys, "path", list(before))
    assert rp.activate(str(tree)) == "" and sys.path == before and rp.ACTIVE == ""


@pytest.mark.parametrize("whose", ["tree", "folder", "record"])
def test_a_folder_another_account_owns_never_goes_on_the_path(tmp_path, monkeypatch, whose):
    """The tree, the folder and the record must belong to this account or
    to root. Seen from another account (os.geteuid patched to a uid that
    owns none of them), or with one of the three owned by another uid
    (os.lstat and os.fstat patched for it), nothing is taken."""
    tree = _release(tmp_path)
    rp = _hook()
    me = os.geteuid()
    stranger = me + 4242 if me + 4242 != 0 else me + 4243
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(os, "geteuid", lambda: stranger)
    assert rp.packages_dir(str(tree)) == ""
    monkeypatch.setattr(os, "geteuid", lambda: me)
    assert rp.packages_dir(str(tree)) == str(tree / ".packages"), "the same tree as its owner"
    target = {"tree": str(tree), "folder": str(tree / ".packages"), "record": str(tree / ".packages.json")}[whose]
    real_lstat, real_fstat = os.lstat, os.fstat

    def as_stranger(st):
        fields = list(st)
        fields[4] = stranger                       # st_uid
        return os.stat_result(fields)

    def lstat(p, *a, **kw):
        st = real_lstat(p, *a, **kw)
        return as_stranger(st) if os.fspath(p) == target else st

    def fstat(fd):
        st = real_fstat(fd)
        same = real_lstat(target)
        return as_stranger(st) if (st.st_ino, st.st_dev) == (same.st_ino, same.st_dev) else st
    monkeypatch.setattr(os, "lstat", lstat)
    monkeypatch.setattr(os, "fstat", fstat)
    assert rp.activate(str(tree)) == "" and rp.ACTIVE == ""


def test_a_checkout_has_nothing_to_add_and_the_import_never_fails(tmp_path):
    rp = _hook()
    assert rp.packages_dir(str(REPO)) == "" and rp.ACTIVE == ""
    assert rp.packages_dir(str(tmp_path / "gone")) == ""


def test_a_process_of_the_release_imports_its_own_copy_first(tmp_path):
    """A made-up package the interpreter also has, at another version: the
    release's own copy wins in the release's process, and a process of
    another tree never sees the folder."""
    tree = _release(tmp_path)
    (tree / "preprocessor").mkdir()
    (tree / "preprocessor" / "release_packages.py").write_text(HOOK.read_text())
    os.chmod(tree / "preprocessor", 0o755)
    site = tmp_path / "lib" / "site-packages" / "made_up_client"
    site.mkdir(parents=True)
    (site / "__init__.py").write_text("VERSION = '1.0'\n")
    code = ("import sys; sys.path.append(sys.argv[2]); sys.path.insert(0, sys.argv[1]); "
            "import release_packages, made_up_client; print(made_up_client.VERSION)")
    r = subprocess.run([sys.executable, "-I", "-c", code, str(tree / "preprocessor"), str(site.parent)],
                       capture_output=True, text=True)
    assert r.stdout.strip() == "1.2.3", r.stderr
    r = subprocess.run([sys.executable, "-I", "-c", code, str(REPO / "preprocessor"), str(site.parent)],
                       capture_output=True, text=True)
    assert r.stdout.strip() == "1.0", r.stderr


def test_the_record_and_the_hook_agree_on_the_interpreter():
    sys.path.insert(0, str(REPO / "scripts"))
    import pinned_packages as pp
    rp = _hook()
    assert pp.interpreter() == rp.interpreter()
    assert pp.interpreter()["prefix"] == os.path.normpath(sys.prefix)
    assert (pp.TARGET, pp.MANIFEST) == (rp.TARGET, rp.MANIFEST)


# ── every module that imports a package imports the hook first ───────

def _local_names() -> set[str]:
    """The top-level names of this repository's own modules (botcore is
    looked through separately: _tainted_botcore)."""
    names = {"preprocessor", "botcore", "ea_plugins", "tests", "__future__"}
    for base in (REPO, REPO / "scripts", REPO / "scripts" / "install", REPO / "botcore", REPO / "tests",
                 REPO / "tests" / "release", REPO / "tests" / "live_paths"):
        for f in base.iterdir():
            if f.suffix == ".py":
                names.add(f.stem)
            elif f.is_dir() and (f / "__init__.py").exists():
                names.add(f.name)
    names.update(f.stem for f in (REPO / "preprocessor").rglob("*.py"))
    names.update(d.name for d in (REPO / "preprocessor").iterdir() if d.is_dir())
    return names


# The top-level module of each requirement, for an import a string names
# (importlib.import_module("pypdf"), the Slack client's _slack_module):
# test_every_requirement_has_its_module_named holds it to the lists.
REQUIREMENT_MODULES = {
    "msal": "msal", "msal-extensions": "msal_extensions", "requests": "requests", "urllib3": "urllib3",
    "beautifulsoup4": "bs4", "google-api-python-client": "googleapiclient",
    "google-auth-httplib2": "google_auth_httplib2", "google-auth-oauthlib": "google_auth_oauthlib",
    "ortools": "ortools", "python-docx": "docx", "openpyxl": "openpyxl", "pyyaml": "yaml",
    "playwright": "playwright", "pypdf": "pypdf", "numpy": "numpy", "slack-bolt": "slack_bolt",
    "slack-sdk": "slack_sdk"}


def _imports(node) -> list[str]:
    if isinstance(node, ast.Import):
        return [a.name.split(".")[0] for a in node.names]
    if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
        if node.module == "preprocessor":
            return [a.name for a in node.names]
        return [node.module.split(".")[0]]
    return []


def _dotted(node, modname: str = "", is_pkg: bool = False) -> list[str]:
    """The modules an import node may load, as dotted names: the module,
    and each imported name as a submodule of it (relative imports resolved
    against `modname`)."""
    if isinstance(node, ast.Import):
        return [a.name for a in node.names]
    if not isinstance(node, ast.ImportFrom):
        return []
    if node.level:
        base = modname.split(".") if is_pkg else modname.split(".")[:-1]
        base = base[:len(base) - (node.level - 1)] if node.level > 1 else base
        mod = ".".join(base + ([node.module] if node.module else []))
    else:
        mod = node.module or ""
    return [mod] + [f"{mod}.{a.name}" for a in node.names]


def _literal_imports(tree: ast.Module) -> list[tuple[int, str]]:
    """(line, module) of each requirement's module a string names as the
    argument of a call whose name says import or module, a module-level
    constant resolved."""
    consts = {t.id: s.value.value for s in tree.body if isinstance(s, ast.Assign)
              and isinstance(s.value, ast.Constant) and isinstance(s.value.value, str)
              for t in s.targets if isinstance(t, ast.Name)}
    wanted = set(REQUIREMENT_MODULES.values())
    out = []
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call) or not n.args:
            continue
        callee = getattr(n.func, "attr", None) or getattr(n.func, "id", None) or ""
        if "import" not in callee.lower() and "module" not in callee.lower():
            continue
        a = n.args[0]
        text = a.value if isinstance(a, ast.Constant) and isinstance(a.value, str) else \
            consts.get(a.id) if isinstance(a, ast.Name) else None
        if text and text.split(".")[0] in wanted:
            out.append((n.lineno, text.split(".")[0]))
    return out


def _botcore_modules(root: Path) -> dict[str, tuple[Path, bool]]:
    out = {}
    for f in sorted(root.rglob("*.py")):
        rel = f.relative_to(root.parent)
        if "tests" in rel.parts:
            continue
        parts = list(rel.with_suffix("").parts)
        pkg = parts[-1] == "__init__"
        if pkg:
            parts = parts[:-1]
        out[".".join(parts)] = (f, pkg)
    return out


def _tainted_botcore(root: Path = REPO / "botcore" / "botcore") -> set[str]:
    """botcore's modules that import a package from outside the standard
    library (requests, cryptography, the Slack client), themselves or
    through another botcore module, lazily or not."""
    stdlib, local = set(sys.stdlib_module_names), _local_names()
    mods = _botcore_modules(root)
    direct, deps = set(), {}
    for name, (f, pkg) in mods.items():
        tree = ast.parse(f.read_text(encoding="utf-8"))
        if any(m not in stdlib and m not in local for n in ast.walk(tree) for m in _imports(n)) \
                or _literal_imports(tree):
            direct.add(name)
        refs = set()
        for n in ast.walk(tree):
            for d in _dotted(n, name, pkg):
                parts = d.split(".")
                refs.update(".".join(parts[:i]) for i in range(1, len(parts) + 1))
        deps[name] = {r for r in refs if r in mods and r != name}
    tainted = set(direct)
    while True:
        more = {m for m, ds in deps.items() if m not in tainted and ds & tainted}
        if not more:
            return tainted
        tainted |= more


def _module_level(tree: ast.Module):
    """The statements that run when the module is imported: the body and
    what an if or a try at module level holds, in order."""
    def walk(stmts):
        for s in stmts:
            yield s
            if isinstance(s, (ast.If, ast.Try)):
                for part in ("body", "orelse", "finalbody"):
                    yield from walk(getattr(s, part, []))
                for h in getattr(s, "handlers", []):
                    yield from walk(h.body)
    yield from walk(tree.body)


def _code_files() -> list[Path]:
    files = [REPO / "ea-chat-bot.py"] + sorted((REPO / "preprocessor").rglob("*.py"))
    files += sorted(p for p in (REPO / "scripts").rglob("*.py") if "dev" not in p.relative_to(REPO).parts)
    return files


def _violations(files, local, tainted=frozenset()) -> list[str]:
    """Each module that imports from outside the standard library (a
    package, a string naming one, or a botcore module that does) with no
    hook before it: release_packages itself, a module that imports it
    first, or the __init__ of its package."""
    stdlib = set(sys.stdlib_module_names) | {"tomllib"}      # in the library from Python 3.11
    trees = {Path(f): ast.parse(Path(f).read_text(encoding="utf-8")) for f in files}

    def outside(nodes):
        out = []
        for n in nodes:
            out += [(n.lineno, m) for m in _imports(n) if m not in stdlib and m not in local]
            out += [(n.lineno, d) for d in _dotted(n) if d in tainted][:1]
        return out

    hooked: dict[Path, int] = {}
    while True:
        names = {f.stem: ln for f, ln in hooked.items() if f.name != "__init__.py"}
        names.update({f.parent.name: ln for f, ln in hooked.items() if f.name == "__init__.py"})
        grew = False
        for f, tree in trees.items():
            if f in hooked:
                continue
            init = f.parent / "__init__.py"
            if f.name != "__init__.py" and init in hooked:
                hooked[f], grew = 0, True
                continue
            lines = [s.lineno for s in _module_level(tree)
                     if any(m == "release_packages" or m in names for m in _imports(s))]
            if lines:
                hooked[f], grew = min(lines), True
        if not grew:
            break
    wrong = []
    for f, tree in sorted(trees.items()):
        found = sorted(outside(ast.walk(tree)) + _literal_imports(tree))
        if not found:
            continue
        top = sorted(outside(_module_level(tree)))
        if f not in hooked:
            wrong.append(f"{f.name}: imports {found[0][1]} (line {found[0][0]}) and never release_packages")
        elif top and hooked[f] > top[0][0]:
            wrong.append(f"{f.name}: imports a package at line {top[0][0]}, "
                         f"before release_packages (line {hooked[f]})")
    return wrong


def test_every_module_that_imports_a_package_imports_the_hook_first():
    wrong = _violations(_code_files(), _local_names(), _tainted_botcore())
    assert not wrong, "\n".join(wrong)


def test_botcore_is_looked_through():
    """botcore imports requests, cryptography and the Slack client; a
    module that imports one of those botcore modules needs the hook as a
    package does."""
    tainted = _tainted_botcore()
    for m in ("botcore.chat.slack_frontend", "botcore.chat.relay_crypto", "botcore.chat.web_push",
              "botcore.chat.web_frontend", "botcore.chat.relay_client"):
        assert m in tainted, m
    assert "botcore.chat.text" not in tainted


def test_every_requirement_has_its_module_named():
    sys.path.insert(0, str(REPO / "scripts" / "install"))
    import install_plan as ip
    names = {re.sub(r"[-_.]+", "-", n).lower() for f in ("requirements.txt", "requirements-slack.txt")
             for n, _f, _o in ip.requirement_lines((REPO / f).read_text())}
    assert names <= set(REQUIREMENT_MODULES), names - set(REQUIREMENT_MODULES)


def test_the_check_names_a_module_without_the_hook_or_with_it_too_late(tmp_path):
    (tmp_path / "late.py").write_text("import os\nimport made_up_client\nimport release_packages\n")
    (tmp_path / "none.py").write_text("def f():\n    import made_up_client\n")
    (tmp_path / "ok.py").write_text("try:\n    import release_packages\nexcept ModuleNotFoundError:\n"
                                    "    from preprocessor import release_packages\nimport made_up_client\n")
    (tmp_path / "lazy.py").write_text("import release_packages\n\ndef f():\n    import made_up_client\n")
    (tmp_path / "through.py").write_text("import ok\nimport made_up_client\n")
    (tmp_path / "dynamic.py").write_text("import importlib\nLIB = 'pypdf'\n\n"
                                         "def f():\n    return importlib.import_module(LIB)\n")
    (tmp_path / "via_botcore.py").write_text("from botcore.chat import made_up_frontend as _m\n")
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("import release_packages\n")
    (pkg / "member.py").write_text("import made_up_client\n")
    got = _violations(sorted(tmp_path.rglob("*.py")), {"ok", "pkg", "botcore"}, {"botcore.chat.made_up_frontend"})
    assert got == ["dynamic.py: imports pypdf (line 5) and never release_packages",
                   "late.py: imports a package at line 2, before release_packages (line 3)",
                   "none.py: imports made_up_client (line 2) and never release_packages",
                   "via_botcore.py: imports botcore.chat.made_up_frontend (line 1) and never release_packages"]


def test_the_bot_takes_the_release_s_packages_before_it_imports_chat_or_botcore():
    """ea-chat-bot.py imports no package itself; its first module of
    preprocessor/ that imports the hook comes before the chat package and
    botcore's chat modules, which import requests and the Slack client."""
    tree = ast.parse((REPO / "ea-chat-bot.py").read_text(encoding="utf-8"))
    hooked = {f.stem for f in (REPO / "preprocessor").glob("*.py")
              if "release_packages" in f.read_text(encoding="utf-8")}
    order = [(s.lineno, m) for s in _module_level(tree) for m in _imports(s)]
    first_hooked = min(ln for ln, m in order if m in hooked)
    first_chat = min((ln for ln, m in order if m in ("botcore", "chat")), default=10 ** 9)
    assert first_hooked < first_chat


def test_the_doctor_s_package_rows_see_the_release_s_packages(tmp_path, monkeypatch):
    """ea-doctor.py imports the hook at its top, before any row runs, so
    `slack: packages` reads the folder the services take."""
    tree = ast.parse((REPO / "scripts" / "ea-doctor.py").read_text(encoding="utf-8"))
    first_def = min(s.lineno for s in tree.body if isinstance(s, ast.FunctionDef))
    hooks = [s.lineno for s in _module_level(tree) if "release_packages" in _imports(s)]
    assert hooks and min(hooks) < first_def
    tree_dir = _release(tmp_path)
    info = tree_dir / ".packages" / "made_up_slack-1.0.dist-info"
    info.mkdir()
    (info / "METADATA").write_text("Metadata-Version: 2.1\nName: made-up-slack\nVersion: 1.0\n")
    req = tmp_path / "requirements-slack.txt"
    req.write_text("made-up-slack>=1.0\n")
    sys.path.insert(0, str(REPO / "scripts" / "install"))
    import install_plan as ip
    monkeypatch.setattr(sys, "path", list(sys.path))
    assert ip.missing([req]) == ["made-up-slack"]
    assert _hook().activate(str(tree_dir))
    assert ip.missing([req]) == []


def test_the_updater_never_takes_a_release_s_packages():
    """The requirement check reads the interpreter's own packages: no
    module the updater loads imports the hook."""
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import update; update._install_plan(); "
            "update._pinned(); update._notes_module(); import resident_io, ea_config; "
            "print('release_packages' in sys.modules or 'preprocessor.release_packages' in sys.modules)")
    r = subprocess.run([sys.executable, "-I", "-c", code, str(REPO / "scripts")], capture_output=True,
                       text=True, cwd=str(REPO))
    assert r.stdout.strip() == "False", r.stderr
