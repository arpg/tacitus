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
    "no record", "another python", "another platform", "another machine", "record is a link",
    "folder is a link", "folder others can write", "record others can write", "tree others can write",
    "record is not json"])
def test_anything_amiss_changes_nothing(tmp_path, monkeypatch, spoil):
    tree = _release(tmp_path, {"another python": {"python": "cpython-29"},
                               "another platform": {"platform": "made-up-os"},
                               "another machine": {"machine": "made-up-cpu"}}.get(spoil))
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
    assert (pp.TARGET, pp.MANIFEST) == (rp.TARGET, rp.MANIFEST)


# ── every module that imports a package imports the hook first ───────

def _local_names() -> set[str]:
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


def _imports(node) -> list[str]:
    if isinstance(node, ast.Import):
        return [a.name.split(".")[0] for a in node.names]
    if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
        if node.module == "preprocessor":
            return [a.name for a in node.names]
        return [node.module.split(".")[0]]
    return []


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


def _violations(files, local) -> list[str]:
    stdlib = set(sys.stdlib_module_names)
    wrong = []
    for f in files:
        tree = ast.parse(Path(f).read_text(encoding="utf-8"))
        outside = [(n.lineno, m) for n in ast.walk(tree) for m in _imports(n)
                   if m not in stdlib and m not in local]
        if not outside:
            continue
        hooks = [s.lineno for s in _module_level(tree) if "release_packages" in _imports(s)]
        first_top = min((s.lineno for s in _module_level(tree)
                         for m in _imports(s) if m not in stdlib and m not in local), default=None)
        if not hooks:
            wrong.append(f"{Path(f).name}: imports {outside[0][1]} (line {outside[0][0]}) "
                         "and never release_packages")
        elif first_top is not None and min(hooks) > first_top:
            wrong.append(f"{Path(f).name}: imports a package at line {first_top}, "
                         f"before release_packages (line {min(hooks)})")
    return wrong


def test_every_module_that_imports_a_package_imports_the_hook_first():
    wrong = _violations(_code_files(), _local_names())
    assert not wrong, "\n".join(wrong)


def test_the_check_names_a_module_without_the_hook_or_with_it_too_late(tmp_path):
    (tmp_path / "late.py").write_text("import os\nimport made_up_client\nimport release_packages\n")
    (tmp_path / "none.py").write_text("def f():\n    import made_up_client\n")
    (tmp_path / "ok.py").write_text("try:\n    import release_packages\nexcept ModuleNotFoundError:\n"
                                    "    from preprocessor import release_packages\nimport made_up_client\n")
    (tmp_path / "lazy.py").write_text("import release_packages\n\ndef f():\n    import made_up_client\n")
    got = _violations(sorted(tmp_path.glob("*.py")), set())
    assert got == ["late.py: imports a package at line 2, before release_packages (line 3)",
                   "none.py: imports made_up_client (line 2) and never release_packages"]


def test_the_bot_takes_the_release_s_packages_before_it_imports_botcore():
    """ea-chat-bot.py imports no package itself; its first module of
    preprocessor/ that imports the hook comes before botcore's chat
    modules, which import requests and the Slack client."""
    tree = ast.parse((REPO / "ea-chat-bot.py").read_text(encoding="utf-8"))
    hooked = {f.stem for f in (REPO / "preprocessor").glob("*.py")
              if "release_packages" in f.read_text(encoding="utf-8")}
    order = [(s.lineno, m) for s in _module_level(tree) for m in _imports(s)]
    first_hooked = min(ln for ln, m in order if m in hooked)
    first_botcore = min((ln for ln, m in order if m == "botcore"), default=10 ** 9)
    assert first_hooked < first_botcore


def test_the_updater_never_takes_a_release_s_packages():
    """The requirement check reads the interpreter's own packages: no
    module the updater loads imports the hook."""
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import update; update._install_plan(); "
            "update._pinned(); update._notes_module(); import resident_io, ea_config; "
            "print('release_packages' in sys.modules or 'preprocessor.release_packages' in sys.modules)")
    r = subprocess.run([sys.executable, "-I", "-c", code, str(REPO / "scripts")], capture_output=True,
                       text=True, cwd=str(REPO))
    assert r.stdout.strip() == "False", r.stderr
