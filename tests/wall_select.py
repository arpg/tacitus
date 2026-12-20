"""Which test files a change can affect (`run_wall.py --changed`,
`webui_stress.py --changed`).

The rule, from data and not from guesses:

  1. A test file is selected when it changed.
  2. A file that changed selects every test file that reaches it: through an
     import (a module name, directly or through other repo files), through
     a string that names the module or the file (`"ledger"`, `"x.py"`, a
     path or a file name for a file that is not Python), or through a
     folder it reads by glob or walk (`ROOT / "docs"` with a `.glob(`).
  3. A small core always runs (CORE), and so does each test that scans the
     whole tree (it reads every file, so any file can change its result).
  4. A change to a shared root (EVERYTHING) or to a file nothing places
     selects every file.
  5. Browser files (test_webui*.py) are selected only when the web app,
     its server (web_frontend.py and what it imports), the stub server or a
     browser test changed; the import graph does not select them.
  6. With the coverage map (tests/wall_map.json, made by `run_wall.py
     --record-map`), a changed Python file selects the test files that
     executed the functions the change touches, in place of every file that
     imports it; the files that name a changed file still count. The import
     rule stays for a file the map does not know (new), beside the map's names
     for a file that changed since the map, and for a test file that ran a
     function that changed since. A
     test file the map has no record of (new, or changed since) and each that
     starts children the map cannot see always runs: the import rule is blind
     to what a child process or a helper reaches.

Over-selecting is safe; under-selecting is a bug. When unsure, the answer
is every file. tests/test_wall_select.py proves the rule on made-up
modules and on real past commits.
"""
from __future__ import annotations

import ast
import fnmatch
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BROWSER = "test_webui*.py"

# The files that run on every change: the lints, the boundary and budget
# checks, the bot split check, the prompt and pack fixtures. Names, so a
# renamed file fails test_wall_select until this list is fixed.
CORE = (
    "test_boundary_lint.py", "test_boundary_audit.py", "test_boundary_tripwire.py",
    "test_bot_parts.py", "test_webui.py",
    "test_prompt_size.py", "test_prompt_logic.py", "test_context_packs.py", "test_packs.py",
    "test_run_agent_prompt_assembly.py", "test_install_overlay.py",
    "test_no_institution_strings.py", "test_no_owner_data.py", "test_changelog_fragments.py",
    "test_emdash_rewrite_scope.py",
)

# A change here selects every test file: a root every test stands on.
EVERYTHING = (
    "tests/conftest.py", "tests/__init__.py", "tests/run_wall.py", "tests/live_paths/*", "requirements*.txt", "CLAUDE.md", "skills/*", "prompts/*",
    "pytest.ini", "pyproject.toml", "setup.cfg", "tox.ini",
)

# Files no test can read by name that still change nothing a test checks
# beyond what the core and the whole-tree scans cover.
INERT = ("changelog.d/*", "docs/*", "*.md", "LICENSE", "AUTHORS", "assets/*", "site/*")

# Source that reads folders and files from the tree.
_WALKERS = {"glob", "rglob", "iterdir", "listdir", "walk", "scandir"}
_TREE_WORDS = ("repo_files", "ls-files")


def _tracked(root: Path) -> list[str]:
    got = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                         capture_output=True, stdin=subprocess.DEVNULL, timeout=120)
    if got.returncode == 0:
        return sorted(n for n in got.stdout.decode("utf-8", "surrogateescape").split("\0")
                      if n and (root / n).is_file())
    return sorted(str(p.relative_to(root)) for p in root.rglob("*")
                  if p.is_file() and ".git" not in p.parts and "__pycache__" not in p.parts)


def module_names(rel: str, roots: list[str]) -> set[str]:
    """The dotted names a .py file answers to, from each folder the tests
    put on sys.path (the repo root, preprocessor, tests, botcore, ...)."""
    out = set()
    for r in roots:
        base = r.rstrip("/") + "/" if r else ""
        if not rel.startswith(base) or not rel.endswith(".py"):
            continue
        parts = rel[len(base):-3].split("/")
        if parts[-1] == "__init__":
            parts = parts[:-1]
        if parts and all(p.isidentifier() for p in parts):
            out.add(".".join(parts))
    return out


def _assigns(tree: ast.AST) -> dict:
    """Module-level `NAME = expr` (the last one wins)."""
    out = {}
    for n in tree.body:
        if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
            out[n.targets[0].id] = n.value
    return out


def _chain(node: ast.AST, names: dict, depth: int = 0):
    """(file_based, string parts) of a path expression: whether it starts at
    this file (`__file__`) and the strings joined onto it."""
    if depth > 8 or node is None:
        return False, []
    if isinstance(node, ast.Constant):
        return False, [node.value] if isinstance(node.value, str) else []
    if isinstance(node, ast.Name):
        if node.id == "__file__":
            return True, []
        if node.id in names:
            return _chain(names[node.id], names, depth + 1)
        return False, []
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        lf, lp = _chain(node.left, names, depth + 1)
        rf, rp = _chain(node.right, names, depth + 1)
        return lf or rf, lp + rp
    if isinstance(node, ast.Attribute):
        return _chain(node.value, names, depth + 1)
    if isinstance(node, ast.Call):
        fb, parts = _chain(node.func, names, depth + 1)
        if isinstance(node.func, ast.Attribute) and node.func.attr in ("joinpath", "with_name"):
            parts += [a.value for a in node.args if isinstance(a, ast.Constant) and isinstance(a.value, str)]
        if isinstance(node.func, ast.Attribute) and node.func.attr == "join":
            fb2 = False
            for a in node.args:
                f2, p2 = _chain(a, names, depth + 1)
                fb2, parts = fb2 or f2, parts + p2
            fb = fb or fb2
        elif not isinstance(node.func, ast.Attribute):
            for a in node.args:
                f2, p2 = _chain(a, names, depth + 1)
                fb, parts = fb or f2, parts + p2
        return fb, parts
    return False, []


@dataclass
class Facts:
    """What one Python file says about its own reach."""
    imports: set = field(default_factory=set)      # dotted names imported when the file loads
    lazy: set = field(default_factory=set)         # dotted names imported inside a function
    strings: set = field(default_factory=set)      # string constants, docstrings left out
    dynamic: set = field(default_factory=set)      # names handed to import_module / __import__
    walks: set = field(default_factory=set)        # folders it globs or walks, from this file
    whole_tree: bool = False                       # reads every file in the repo
    text: str = ""


def facts_of(rel: str, text: str) -> Facts:
    f = Facts(text=text)
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        f.whole_tree = True  # a file that does not parse is placed by nobody
        return f
    pkg = rel.rsplit("/", 1)[0].replace("/", ".") if "/" in rel else ""
    names = _assigns(tree)
    docs = {id(n.body[0].value) for n in ast.walk(tree)
            if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and n.body and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
    in_func = {id(c) for fn in ast.walk(tree) if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
               for c in ast.walk(fn)}
    for n in ast.walk(tree):
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            bucket = f.lazy if id(n) in in_func else f.imports
            if isinstance(n, ast.Import):
                for a in n.names:
                    bucket.add(a.name)
            else:
                mod = n.module or ""
                if n.level:
                    up = pkg.split(".")
                    up = up[:len(up) - (n.level - 1)] if n.level > 1 else up
                    mod = ".".join(p for p in (".".join(up), mod) if p)
                if mod:
                    bucket.add(mod)
                for a in n.names:
                    bucket.add(f"{mod}.{a.name}" if mod else a.name)
        elif isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs:
            f.strings.add(n.value)
        elif isinstance(n, ast.Call):
            fn = n.func
            name = fn.attr if isinstance(fn, ast.Attribute) else fn.id if isinstance(fn, ast.Name) else ""
            if name in ("import_module", "__import__") and n.args and isinstance(n.args[0], ast.Constant) \
                    and isinstance(n.args[0].value, str):
                f.dynamic.add(n.args[0].value)
            if name in _WALKERS:
                # a method (`X.glob(...)`) walks its receiver, a function (`os.walk(X)`) its argument
                target = fn.value if isinstance(fn, ast.Attribute) and name in ("glob", "rglob", "iterdir") \
                    else (n.args[0] if n.args else None)
                if isinstance(fn, ast.Attribute) and name in ("glob", "rglob") and \
                        isinstance(fn.value, ast.Name) and fn.value.id in ("glob", "fnmatch"):
                    target = n.args[0] if n.args else None  # glob.glob(path)
                file_based, parts = _chain(target, names)
                if file_based:
                    folder = "/".join(p.strip("/") for p in parts if p.strip("/") and "*" not in p)
                    own = rel.rsplit("/", 1)[0] if "/" in rel else ""
                    if folder:
                        f.walks |= {folder, f"{own}/{folder}".strip("/")}
                    elif name == "rglob" or name == "walk":
                        f.whole_tree = True
                    else:
                        f.walks.add(own)
    if any(w in text for w in _TREE_WORDS):
        f.whole_tree = True
    return f


@dataclass
class Selection:
    tests: list          # every test file chosen, browser files included
    total: int           # every test file there is
    lines: list          # one line per rule that chose something
    everything: bool = False

    @property
    def share(self) -> float:
        return len(self.tests) / self.total if self.total else 1.0


class Graph:
    """The reach of every file in a checkout, built once per root."""

    def __init__(self, root: Path = ROOT):
        self.root = Path(root)
        self.files = _tracked(self.root)
        self.roots = ["", "preprocessor", "tests", "botcore", "relay", "scripts", "ea_plugins", "botcore/tests"]
        self.dirs = {p for f in self.files for p in self._parents(f)}
        self.py = [f for f in self.files if f.endswith(".py")]
        self.test_files = sorted(f for f in self.py if self._is_test(f))
        self.facts = {}
        for rel in self.py:
            try:
                text = (self.root / rel).read_text(encoding="utf-8", errors="replace")
            except OSError:
                text = ""
            self.facts[rel] = facts_of(rel, text)
        self.by_module: dict = {}
        for rel in self.py:
            for name in module_names(rel, self.roots):
                self.by_module.setdefault(name, set()).add(rel)
        self.basenames: dict = {}
        for rel in self.py:
            self.basenames.setdefault(rel.rsplit("/", 1)[-1], set()).add(rel)
        self.mentioned_by = {}
        self.strong = {rel: self._resolve(self.facts[rel].imports) for rel in self.py}
        self.lazy = {rel: self._resolve(self.facts[rel].lazy | self.facts[rel].dynamic)
                     | self.named_by_strings(self.facts[rel].strings) for rel in self.py}
        self.forward = {rel: (self.strong[rel] | self.lazy[rel]) - {rel} for rel in self.py}
        self.reverse_strong: dict = {}
        self.reverse_lazy: dict = {}
        for a in self.py:
            for b in self.strong[a] - {a}:
                self.reverse_strong.setdefault(b, set()).add(a)
            for b in self.lazy[a] - {a}:
                self.reverse_lazy.setdefault(b, set()).add(a)
        self.scanners = sorted(t for t in self.test_files if self.facts[t].whole_tree)
        self.web = self._web_files()

    @staticmethod
    def _parents(rel: str):
        parts = rel.split("/")[:-1]
        return ["/".join(parts[:i + 1]) for i in range(len(parts))]

    @staticmethod
    def _is_test(rel: str) -> bool:
        name = rel.rsplit("/", 1)[-1]
        return fnmatch.fnmatch(name, "test_*.py") and rel in (f"tests/{name}", f"botcore/tests/{name}")

    def _resolve(self, names) -> set:
        out = set()
        for name in names:
            parts = name.split(".")
            for i in range(1, len(parts) + 1):
                out |= self.by_module.get(".".join(parts[:i]), set())
        return out

    def named_by_strings(self, strings) -> set:
        """The non-test Python files a string constant names (`"x.py"`,
        `"preprocessor/x.py"`, a command line with either)."""
        out = set()
        for s in strings:
            for m in re.finditer(r"([\w.-]+)\.py\b", s):
                for p in self.basenames.get(m.group(1) + ".py", ()):
                    if not self._is_test(p) and p.rsplit("/", 1)[-1] != "__init__.py":
                        out.add(p)
        return out

    def reaches(self, seeds: set) -> set:
        """Every file that loads a seed, directly or through other files
        that load it (module-level imports, any depth), and every file that
        loads a file that imports a seed inside a function (one hop: a
        function-level import is no sure path, so it is followed once)."""
        start = set(seeds)
        for s in seeds:
            start |= self.reverse_lazy.get(s, set())
        seen, todo = set(start), list(start)
        while todo:
            for up in self.reverse_strong.get(todo.pop(), ()):
                if up not in seen:
                    seen.add(up)
                    todo.append(up)
        return seen

    def forward_closure(self, seeds: set, lazy_hop: bool = False) -> set:
        """What the seeds load at import, any depth; with `lazy_hop`, also
        what those files import inside a function, one hop."""
        seen, todo = set(seeds), list(seeds)
        while todo:
            for dn in self.strong.get(todo.pop(), ()):
                if dn not in seen:
                    seen.add(dn)
                    todo.append(dn)
        if lazy_hop:
            for rel in list(seen):
                seen |= self.lazy.get(rel, set())
        return seen

    def _web_files(self) -> set:
        """The web app: its folder, its server (web_frontend.py and what it
        imports), the stub server, the browser fixtures and what they
        import, and the browser files."""
        server = self.forward_closure({"botcore/botcore/chat/web_frontend.py"}, lazy_hop=True)
        fixtures = self.forward_closure({f for f in self.py if f.rsplit("/", 1)[-1] in
                                         ("webui_stub_server.py", "webui_browser.py", "webui_layout.py")})
        web = server | fixtures
        web |= {f for f in self.files if f.startswith("botcore/botcore/chat/webui/")}
        return web

    def readers(self, rel: str, names) -> set:
        """The files that load `rel` (any depth) and spell one of `names`."""
        if not names:
            return set()
        word = re.compile(r"\b(?:%s)\b" % "|".join(re.escape(n) for n in names))
        up = self.reaches({rel}) - {rel}
        return {f for f in up if word.search(self.facts[f].text)}

    def mentions(self, rel: str) -> set:
        """The Python files whose text names `rel` by path, or by file name."""
        name = rel.rsplit("/", 1)[-1]
        if name == "__init__.py":
            return set()
        out = set()
        for p, f in self.facts.items():
            if any(rel in s or name in s for s in f.strings):
                out.add(p)
        return out

    def walkers_of(self, rel: str) -> set:
        """The Python files that glob or walk a folder holding `rel`."""
        out = set()
        folders = set(self._parents(rel))
        for p, f in self.facts.items():
            if f.walks & folders:
                out.add(p)
        return out


def _match(rel: str, patterns) -> bool:
    return any(fnmatch.fnmatch(rel, pat) for pat in patterns)


def select(changed: list, graph: Graph | None = None, root: Path = ROOT, cover=None) -> Selection:
    g = graph or Graph(root)
    universe = g.test_files
    total = len(universe)
    lines: list = []

    def everything(why: str) -> Selection:
        return Selection(list(universe), total, [f"everything: {why}"], True)

    if not changed:
        return Selection([], total, ["nothing changed: no test file chosen"])
    chosen: dict = {}  # test file -> the rule that chose it first

    def pick(files, why):
        n = 0
        for t in files:
            if t in universe and t not in chosen:
                chosen[t] = why
                n += 1
        return n

    web_changed = []
    map_hits: dict = {}
    by_rule: dict = {}
    for rel in changed:
        if _match(rel, EVERYTHING):
            return everything(f"{rel} is a root every test stands on")
        seeds: set = set()
        direct: set = set()
        text_seeds: set = set()
        if rel.endswith(".py"):
            seeds |= {rel}
            for name in module_names(rel, g.roots):
                seeds |= g.by_module.get(name, set())
            text_seeds = g.mentions(rel) - {rel}
            seeds |= text_seeds
        else:
            # a file that is not Python reaches a test only through a test that names it, a
            # folder a test reads, or a module that names it (that module's direct importers)
            for m in g.mentions(rel):
                if g._is_test(m):
                    seeds.add(m)
                    text_seeds.add(m)
                else:
                    direct |= g.reverse_strong.get(m, set()) | g.reverse_lazy.get(m, set())
        seeds |= g.walkers_of(rel)
        placed = bool(seeds or direct) or rel in universe or rel in g.web
        if not placed and not _match(rel, INERT):
            return everything(f"{rel} is read by no test file and no import places it")
        reach = g.reaches(seeds) | direct | seeds
        if cover is not None and not rel.endswith(".py"):
            read = cover.reads(rel)
            if read is not None:
                # the map saw which test files opened this one (a listing of its folder
                # changes only when a file comes or goes, and that has no map entry); a
                # test file that names it still counts, and so does the import rule for
                # a test file the map cannot vouch for
                tests = {t for t in read if t in universe} | (text_seeds & set(universe)) \
                    | {t for t in reach if t in universe and cover.untrusted(t)}
                by_rule.setdefault(rel, set()).update(tests)
                map_hits[rel] = (len(tests), len({t for t in reach if t in universe}))
                if rel in g.web:
                    web_changed.append(rel)
                continue
        got = cover.touched(rel) if cover is not None and rel.endswith(".py") and rel not in universe else None
        if got is not None:
            hit, names, stale = got
            for f2 in g.readers(rel, names):
                # a file that reads a changed name: itself when a test, else what ran it
                hit = hit | ({f2} if f2 in universe else cover.ran(f2))
            # the map says what ran the touched code; the import rule stays for the
            # test files the map does not describe and for the files that name this one
            walk = g.walkers_of(rel)
            via_text = g.reaches(walk) | walk | {t for t in text_seeds if t in universe} | (cover.reads(rel) or set())
            old_only = {t for t in reach if t in universe and cover.untrusted(t)}
            mapped = {t for t in hit if t in universe}
            tests = mapped | old_only | {t for t in via_text if t in universe}
            if stale:
                # the file changed since the map: its names still say what ran, but the
                # import rule stays beside them
                tests |= {t for t in reach if t in universe}
            by_rule.setdefault(rel, set()).update(tests)
            map_hits[rel] = (len(mapped), len({t for t in reach if t in universe}))
            if rel in g.web:
                web_changed.append(rel)
            continue
        by_rule.setdefault(rel, set()).update(t for t in reach if t in universe)
        if rel in g.web:
            web_changed.append(rel)
    # 1 and 2: the files that changed and the files that reach what changed
    for rel in changed:
        if rel in universe:
            pick([rel], "changed")
    reach_all = set()
    for rel, tests in by_rule.items():
        reach_all |= tests
    non_browser = {t for t in reach_all if not Graph._browser(t)}
    mapped_all = set().union(*(by_rule[r] for r in map_hits)) if map_hits else set()
    if map_hits:
        always = cover.always([t for t in universe if not Graph._browser(t)])
        n = pick(sorted(always), "no map record, or children the map cannot see")
        lines.append(f"test files the map cannot vouch for (new, changed since, or starting children): {n} files")
    n = pick(sorted(non_browser & mapped_all), "the coverage map: it ran code that changed")
    if n:
        lines.append(f"coverage map, {len(map_hits)} changed file(s): {n} files ran what changed "
                     f"(the import rule alone would take {sum(v[1] for v in map_hits.values())} file-reaches)")
    n = pick(sorted(non_browser), "imports or reads a file that changed")
    if n:
        lines.append(f"imports or reads a changed file: {n} files")
    n = pick([f"tests/{t}" for t in CORE], "core")
    lines.append(f"always-run core: {n} files")
    n = pick(g.scanners, "scans the whole tree")
    if n:
        lines.append(f"scans the whole tree: {n} files")
    # 5: browser files
    browser = [t for t in universe if Graph._browser(t)]
    changed_browser = [t for t in browser if t in changed]
    if web_changed:
        n = pick(browser, "web app changed")
        lines.append(f"web app changed ({web_changed[0]}{' and more' if len(web_changed) > 1 else ''}): {n} browser files")
    elif changed_browser:
        lines.append(f"browser files that changed: {len(changed_browser)}")
    sel = [t for t in universe if t in chosen]
    left = total - len(sel)
    lines.append(f"left out: {left} of {total} files")
    return Selection(sel, total, lines)


def _is_browser(rel: str) -> bool:
    return fnmatch.fnmatch(rel.rsplit("/", 1)[-1], BROWSER)


Graph._browser = staticmethod(_is_browser)


def merge_base(base: str = "origin/main", root: Path = ROOT) -> str | None:
    got = subprocess.run(["git", "-C", str(root), "merge-base", base, "HEAD"], capture_output=True, text=True,
                         stdin=subprocess.DEVNULL, timeout=120)
    return got.stdout.strip() if got.returncode == 0 and got.stdout.strip() else None


def changed_files(base: str = "origin/main", root: Path = ROOT) -> list | None:
    """The files that differ from `base` at the point this branch left it,
    in the working tree too, and the new ones; None when git cannot say."""
    def git(*args):
        return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=120)
    mb = merge_base(base, root)
    if mb is None:
        return None
    diff = git("diff", "--name-only", "--no-renames", mb)
    new = git("ls-files", "--others", "--exclude-standard")
    if diff.returncode != 0 or new.returncode != 0:
        return None
    return sorted({n for n in (diff.stdout + new.stdout).splitlines() if n})


def make_cover(g: "Graph", base_commit: str, new: str | None = None, assume_fresh: bool = False, root: Path = ROOT):
    """The coverage map read for a change that starts at `base_commit`, or
    None when there is no map."""
    import wall_map
    data = wall_map.load(root)
    if data is None:
        return None
    return wall_map.Cover(data, root, base_commit, new=new, assume_fresh=assume_fresh,
                          opaque=wall_map.opaque_tests(g))


def commit_files(commit: str, root: Path = ROOT) -> list:
    got = subprocess.run(["git", "-C", str(root), "diff-tree", "--no-commit-id", "--name-only", "-r",
                          "--no-renames", "-m", "--first-parent", commit],
                         capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)
    return sorted({n for n in got.stdout.splitlines() if n})


def choose(argv: list, root: Path = ROOT) -> tuple:
    """(Selection, error) for `--changed [<base>]` in `argv`."""
    base = "origin/main"
    for i, a in enumerate(argv):
        if a == "--changed" and i + 1 < len(argv) and not argv[i + 1].startswith("-"):
            base = argv[i + 1]
        elif a.startswith("--changed="):
            base = a.split("=", 1)[1]
    files = changed_files(base, root)
    g = Graph(root)
    if files is None:
        return Selection(list(g.test_files), len(g.test_files),
                         [f"everything: git cannot tell what changed from {base}"], True), None
    cover = None if "--no-map" in argv else make_cover(g, merge_base(base, root), root=root)
    sel = select(files, g, cover=cover)
    if cover is not None:
        sel.lines.insert(0, cover.note())
        warn = cover.warning()
        if warn:
            sel.lines.insert(0, warn)
    else:
        sel.lines.insert(0, "no coverage map: the import rule alone (python3 tests/run_wall.py --record-map)")
    sel.lines.insert(0, f"changed from {base}: {len(files)} files")
    return sel, None


def sample_commits(n: int = 30, root: Path = ROOT, depth: int = 600) -> list:
    """`n` commits of the first-parent history, evenly spread over the last
    `depth`, each with a change that is not only a changelog fragment."""
    got = subprocess.run(["git", "-C", str(root), "log", "--first-parent", "-n", str(depth), "--format=%h"],
                         capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)
    commits = [c for c in got.stdout.split() if c]
    if len(commits) <= n:
        return commits
    return [commits[i * len(commits) // n] for i in range(n)]


def main(argv: list) -> int:
    """`python3 tests/wall_select.py [--sample N [--assume-fresh]] [<base>]`:
    what `--changed` would choose now, or for N past commits the share of
    the wall chosen by the import rule alone and by the coverage map, and
    whether every test file the commit changed is chosen. The map is of
    this checkout's HEAD, so a past commit meets it stale for each file
    changed since; `--assume-fresh` reads it as if made just before each
    commit (the case of a change on a fresh map)."""
    import statistics
    g = Graph(ROOT)
    if "--sample" in argv:
        n = int(argv[argv.index("--sample") + 1])
        fresh = "--assume-fresh" in argv
        imp_shares, map_shares, missed = [], [], 0
        for c in sample_commits(n):
            files = commit_files(c)
            imp = select(files, g)
            cover = make_cover(g, c + "^", new=c, assume_fresh=fresh)
            sel = select(files, g, cover=cover) if cover is not None else imp
            imp_shares.append(imp.share)
            map_shares.append(sel.share)
            tests_in = [f for f in files if f in set(g.test_files)]
            lost = [t for t in tests_in if t not in set(sel.tests)]
            missed += len(lost)
            print(f"  {c}  {len(files):3d} files changed -> imports {len(imp.tests):3d} map {len(sel.tests):3d} "
                  f"of {sel.total} test files ({imp.share:.0%} -> {sel.share:.0%}); "
                  f"{len(tests_in)} changed test files, {len(tests_in) - len(lost)} chosen")
        if map_shares:
            print(f"  {len(map_shares)} commits: imports only median {statistics.median(imp_shares):.0%}, "
                  f"worst {max(imp_shares):.0%}; with the map median {statistics.median(map_shares):.0%}, "
                  f"worst {max(map_shares):.0%}; changed test files left out: {missed}")
        return 1 if missed else 0
    sel, _ = choose(["--changed"] + [a for a in argv if not a.startswith("-")], ROOT)
    for line in sel.lines:
        print(f"  {line}")
    print(f"  {len(sel.tests)} of {sel.total} test files")
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main(sys.argv[1:]))
