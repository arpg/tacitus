"""What each test file executes: the coverage map behind `run_wall.py --changed`.

`python3 tests/run_wall.py --record-map` runs the wall once under coverage,
one data file per test file, and writes tests/wall_map.json: for every repo
source file, which test files executed which of its chunks. A chunk is one
outermost function or method body (named `Class.method`) or `<module>`
(everything else: module and class bodies, signatures, decorators).

The map is a hint that goes stale, so every use checks it first
(`Cover`): a source file whose content, at the point the change started,
differs from the content the map saw is not trusted; a test file that
changed since, or that executed such a source file, is not trusted either.
For anything not trusted `wall_select.select` keeps the import rule.

Browser files are not recorded (the web rule governs them). Child
processes are measured through coverage's subprocess support
(COVERAGE_PROCESS_START); a child started with an environment that drops it
is not seen, so a test file that starts such children, or copies the tree,
is declared `opaque` and keeps the import rule.
"""
from __future__ import annotations

import ast
import bisect
import builtins
import datetime
import json
import os
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAP_FILE = "tests/wall_map.json"
MODULE = "<module>"
VERSION = 1
# A map this many commits behind the base is named in a warning: the share
# of files it is not trusted for grows with every commit.
STALE_COMMITS = 100

_SPAWN = re.compile(r"subprocess|Popen|os\.system|os\.exec|check_output")
_ENV_ARG = re.compile(r"\benv\s*=")
_COPY_TREE = re.compile(r"copytree")
_PYTHON = re.compile(r"sys\.executable|[\"']python3?[\"']")
_PYTHON_PRODUCT = re.compile(r"sys\.executable")


def _git(root: Path, *args: str, text: bool = True):
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=text,
                          stdin=subprocess.DEVNULL, timeout=120)


# ---------------------------------------------------------------- chunks

def spans_of(text: str):
    """[(start, end, name)] for each outermost function body in `text`, or
    None when it does not parse. A body starts at its first statement, so a
    signature and its decorators belong to `<module>`."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return None
    out = []

    def walk(node, prefix, in_func):
        for ch in ast.iter_child_nodes(node):
            if isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef)) and not in_func:
                out.append((ch.body[0].lineno, ch.end_lineno, prefix + ch.name))
                walk(ch, prefix + ch.name + ".", True)
            elif isinstance(ch, ast.ClassDef) and not in_func:
                walk(ch, prefix + ch.name + ".", False)
            else:
                walk(ch, prefix, in_func)

    walk(tree, "", False)
    out.sort()
    return out


def chunk_at(spans, starts, line: int) -> str:
    i = bisect.bisect_right(starts, line) - 1
    # an outer span may end after an inner one started only through nesting,
    # which spans_of does not emit, so one probe is enough
    if i >= 0 and spans[i][0] <= line <= spans[i][1]:
        return spans[i][2]
    return MODULE


def chunks_for_lines(spans, lines) -> set:
    starts = [s[0] for s in spans]
    return {chunk_at(spans, starts, n) for n in lines}


def _literal(node) -> bool:
    try:
        ast.literal_eval(node)
        return True
    except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
        return False


def _plain(node) -> bool:
    """A value that cannot fail when it is evaluated: a literal, or a
    container or frozenset/set/tuple/list/dict call of such values."""
    if _literal(node):
        return True
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return all(_plain(e) for e in node.elts)
    if isinstance(node, ast.Dict):
        return all(k is not None and _plain(k) and _plain(v) for k, v in zip(node.keys, node.values))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
            and node.func.id in ("frozenset", "set", "tuple", "list", "dict") and not node.keywords:
        return all(_plain(a) for a in node.args)
    return False


_PURE_CALLS = {"frozenset", "set", "tuple", "list", "dict", "sorted", "len", "str", "int", "float", "bool",
               "min", "max", "sum", "any", "all", "range", "enumerate", "zip", "reversed", "bytes"}
_PURE_METHODS = {"join", "format", "lower", "upper", "strip", "split", "replace", "startswith", "endswith",
                 "items", "keys", "values", "union", "get", "compile", "escape", "sub", "subn", "match", "search",
                 "fullmatch", "findall"}
_PURE_NODES = (ast.Constant, ast.Tuple, ast.List, ast.Set, ast.Dict, ast.JoinedStr, ast.FormattedValue,
               ast.GeneratorExp, ast.ListComp, ast.SetComp, ast.DictComp, ast.comprehension, ast.Subscript,
               ast.Compare, ast.BoolOp, ast.IfExp, ast.UnaryOp, ast.Load, ast.Store, ast.Slice, ast.Starred,
               ast.keyword, ast.operator, ast.cmpop, ast.boolop, ast.unaryop)


def _pure(node, bound) -> bool:
    """An expression of constants, names bound in `bound`, containers,
    comprehensions and a short list of side-effect-free calls: one that is
    safe to evaluate and that the evaluation then shows will not fail when
    the module loads."""
    local = {n.id for n in ast.walk(node) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
    for n in ast.walk(node):
        if isinstance(n, ast.Name):
            if n.id not in bound and n.id not in _PURE_CALLS and n.id not in local:
                return False
        elif isinstance(n, ast.Call):
            f = n.func
            if isinstance(f, ast.Name):
                if f.id not in _PURE_CALLS:
                    return False
            elif isinstance(f, ast.Attribute):
                if f.attr not in _PURE_METHODS:
                    return False
            else:
                return False
        elif isinstance(n, ast.Attribute):
            if n.attr.startswith("_"):
                return False
        elif isinstance(n, ast.BinOp):
            if isinstance(n.op, ast.Pow) or (isinstance(n.op, ast.Mult) and not (
                    isinstance(n.right, ast.Constant) and isinstance(n.right.value, int) and n.right.value <= 1000)):
                return False
        elif not isinstance(n, _PURE_NODES + (ast.expr_context,)) and not isinstance(n, ast.BinOp):
            return False
    return True


def _evaluates(node, ns: dict) -> bool:
    """Whether a pure expression evaluates in `ns` without an error; the
    value goes to ns[""] ."""
    if not _pure(node, ns):
        return False
    try:
        ns[""] = eval(compile(ast.Expression(node), "<map>", "eval"), {"__builtins__": {k: getattr(builtins, k) for k in _PURE_CALLS}, **ns})
        return True
    except Exception:  # noqa: BLE001 - any error means "cannot say it loads"
        return False


def _bound_at_top(tree) -> set:
    out = set(dir(builtins))
    for n in tree.body:
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            out |= {(a.asname or a.name).split(".")[0] for a in n.names}
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.add(n.name)
        elif isinstance(n, (ast.Assign, ast.AnnAssign)):
            for t in (n.targets if isinstance(n, ast.Assign) else [n.target]):
                out |= {x.id for x in ast.walk(t) if isinstance(x, ast.Name)}
    return out


def _safe_def(fn, future, bound=frozenset()) -> bool:
    """A function whose definition cannot fail when the module loads: no
    decorators, constant defaults, annotations that are never evaluated."""
    a = fn.args
    defaults = list(a.defaults) + [d for d in a.kw_defaults if d is not None]
    notes = [x.annotation for x in a.args + a.posonlyargs + a.kwonlyargs if x.annotation is not None]
    notes += [x.annotation for x in (a.vararg, a.kwarg) if x is not None and x.annotation is not None]
    if fn.returns is not None:
        notes.append(fn.returns)
    if future is not True:
        # annotations are evaluated: safe only when every name in them is bound at the top
        names = {x.id for n in notes for x in ast.walk(n) if isinstance(x, ast.Name)}
        if not names <= future:
            return False
    return not fn.decorator_list and all(_plain(d) or _pure(d, bound) for d in defaults)


def _safe_stmt(node, future, bound=frozenset()) -> bool:
    """A new top-level statement that only binds a new name and cannot fail
    when the module loads (a plain function, a plain class of plain methods
    and constants, a constant)."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return _safe_def(node, future, bound)
    if isinstance(node, ast.ClassDef):
        if node.decorator_list or node.keywords or not all(isinstance(b, (ast.Name, ast.Attribute)) for b in node.bases):
            return False
        for b in node.body:
            if isinstance(b, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if not _safe_def(b, future, bound):
                    return False
            elif isinstance(b, ast.Pass) or (isinstance(b, ast.Expr) and isinstance(b.value, ast.Constant)):
                continue
            elif isinstance(b, ast.Assign) and all(isinstance(t, ast.Name) for t in b.targets) and _literal(b.value):
                continue
            else:
                return False
        return True
    if isinstance(node, ast.Assign):
        return all(isinstance(t, ast.Name) for t in node.targets) and _literal(node.value)
    return False


def _targets(node):
    """The simple names an assignment statement binds, or None."""
    if isinstance(node, ast.Assign) and all(isinstance(t, ast.Name) for t in node.targets):
        return [t.id for t in node.targets]
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
        return [node.target.id]
    return None


def _key(node):
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return ("def", node.name)
    if isinstance(node, ast.ClassDef):
        return ("class", node.name)
    if _targets(node):
        return ("set", tuple(_targets(node)))
    return ("other", ast.dump(node))


class Shape:
    """One version of a Python file as the change check needs it: its
    function bodies, its top-level statements, which of its lines are
    blank or a comment outside a string, and whether it parses."""

    def __init__(self, text: str):
        self.ok = False
        self.docs = set()
        self.spans = spans_of(text)
        if self.spans is None:
            return
        self.ok = True
        tree = ast.parse(text)
        future = True if any(isinstance(n, ast.ImportFrom) and n.module == "__future__"
                             and any(a.name == "annotations" for a in n.names) for n in tree.body) \
            else _bound_at_top(tree)
        self.future = future
        uses_doc = "__doc__" in text
        self.starts = [x[0] for x in self.spans]
        self.stmts = []
        ns: dict = {"re": __import__("re")}
        self.bound_before = []
        acc = set(dir(builtins))
        for n in tree.body:
            self.bound_before.append(set(acc))
            acc |= _bound_at_top(ast.Module(body=[n], type_ignores=[])) - set(dir(builtins))
        self.pure = set()
        for idx, n in enumerate(tree.body):
            first = min([n.lineno] + [d.lineno for d in getattr(n, "decorator_list", [])])
            doc = isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str)
            bound = frozenset(self.bound_before[idx])
            pure = False
            if _targets(n) and _evaluates(n.value, ns):
                pure = True
                for t in _targets(n):
                    ns[t] = ns[""]
                self.pure.add(idx)
            self.stmts.append((first, n.end_lineno, _key(n), pure or _safe_stmt(n, future, bound) or (doc and not uses_doc)))
            if doc and not uses_doc:
                self.docs.add(_key(n))
        self.stmt_starts = [x[0] for x in self.stmts]
        self.keys = {x[2] for x in self.stmts}
        in_str = set()
        for n in ast.walk(tree):
            if isinstance(n, (ast.Constant, ast.JoinedStr)) and (isinstance(n, ast.JoinedStr) or isinstance(n.value, str)):
                in_str.update(range(n.lineno, n.end_lineno + 1))
        self.lines = text.split("\n")
        self.inert = {i + 1 for i, l in enumerate(self.lines)
                      if (not l.strip() or l.lstrip().startswith("#")) and (i + 1) not in in_str}
        self.names = {x[2] for x in self.spans}
        self.nodes = list(tree.body)
        self.dynamic = "globals()" in text or "sys.modules[__name__]" in text or "__dict__" in text
        self.fn_refs = {}
        self.module_refs = {}
        self._refs(tree)

    def _refs(self, tree):
        """Which functions read each name, and which top-level statements
        outside a function body do."""
        def names_in(node, skip_bodies):
            out = set()
            stack = [node]
            if skip_bodies and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                stack = node.decorator_list + node.args.defaults + [d for d in node.args.kw_defaults if d]
            while stack:
                n = stack.pop()
                if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load):
                    out.add(n.id)
                for ch in ast.iter_child_nodes(n):
                    if skip_bodies and isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        # decorators, defaults and annotations run at load; the body does not
                        for part in ch.decorator_list + ch.args.defaults + [d for d in ch.args.kw_defaults if d]:
                            stack.append(part)
                        continue
                    stack.append(ch)
            return out

        def visit(node, prefix, in_func):
            for ch in ast.iter_child_nodes(node):
                if isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef)) and not in_func:
                    self.fn_refs[prefix + ch.name] = self.fn_refs.get(prefix + ch.name, set()) | \
                        {x.id for b in ch.body for x in ast.walk(b) if isinstance(x, ast.Name)}
                elif isinstance(ch, ast.ClassDef) and not in_func:
                    visit(ch, prefix + ch.name + ".", False)
        visit(tree, "", False)
        for i, n in enumerate(tree.body):
            for name in names_in(n, True):
                self.module_refs.setdefault(name, set()).add(i)

    def stmt_index(self, line: int):
        i = bisect.bisect_right(self.stmt_starts, line) - 1
        if i >= 0 and self.stmts[i][0] <= line <= self.stmts[i][1]:
            return i
        return None

    def stmt_at(self, line: int):
        i = bisect.bisect_right(self.stmt_starts, line) - 1
        if i >= 0 and self.stmts[i][0] <= line <= self.stmts[i][1]:
            return self.stmts[i]
        return None

    def chunk(self, line: int, other: "Shape", new_side: bool) -> set:
        """The chunks a changed line touches: names of function bodies,
        MODULE, and ("ref", name) for a top-level name whose readers must be
        found. Empty for a line that changes nothing a test can see (a
        blank, a comment, the binding of a new name that cannot fail to
        load)."""
        if line in self.inert:
            return set()
        c = chunk_at(self.spans, self.starts, line)
        if c != MODULE:
            return {c}
        i = self.stmt_index(line)
        if i is None:
            return {MODULE}
        st, node = self.stmts[i], self.nodes[i]
        key = st[2]
        if st[3] and (key in self.docs or (new_side and key not in other.keys)):
            return set()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if key in other.keys:
                # the signature of a function that stays: its callers run its body
                return {node.name} if _safe_def(node, self.future, frozenset(self.bound_before[i])) else {MODULE}
            if not new_side:
                return {node.name, ("ref", node.name)}  # removed: readers of the name
            return {MODULE}
        if key[0] == "set":
            if new_side and i not in self.pure and not _plain(node.value):
                return {MODULE}
            return {("ref", n) for n in key[1]}
        return {MODULE}


# ---------------------------------------------------------------- recording

def opaque_files(graph) -> set:
    """The repo files whose child processes may run Python with an
    environment that carries no coverage hook, or in a copy of the tree: a
    file that spawns with an `env=` argument, never names os.environ and
    runs Python (`sys.executable`, or `python` in a test), or copies a tree."""
    out = set()
    for rel, f in graph.facts.items():
        t = f.text
        if rel.startswith("tests/live_paths/") or rel in ("tests/wall_map.py", "tests/wall_select.py"):
            continue  # the hook that watches children and the tools that choose files start none
        py = _PYTHON if rel.startswith(("tests/", "botcore/tests/")) else _PYTHON_PRODUCT
        if (_SPAWN.search(t) and _ENV_ARG.search(t) and "os.environ" not in t and py.search(t)) \
                or _COPY_TREE.search(t):
            out.add(rel)
    return out


def opaque_tests(graph) -> list:
    bad = opaque_files(graph)
    return sorted(t for t in graph.test_files if graph.forward_closure({t}, lazy_hop=True) & bad)


def blob_ids(root: Path, rels) -> dict:
    """The git blob id of each file's content on disk."""
    rels = [r for r in rels if (root / r).is_file()]
    if not rels:
        return {}
    got = subprocess.run(["git", "-C", str(root), "hash-object", "--stdin-paths"], input="\n".join(rels) + "\n",
                         capture_output=True, text=True, timeout=300)
    return dict(zip(rels, got.stdout.split()))


def test_cover_files(cov_dir: Path) -> dict:
    """{test path with "/" as "@": {repo-relative path: set of executed lines}} from
    the data files a recording left, one folder per test file."""
    import coverage
    out = {}
    for d in sorted(p for p in Path(cov_dir).iterdir() if p.is_dir()):
        lines: dict = {}
        for f in d.glob("cov.*"):
            data = coverage.CoverageData(basename=str(f))
            data.read()
            for fn in data.measured_files():
                lines.setdefault(fn, set()).update(data.lines(fn) or ())
        out[d.name] = lines
    return out


def test_open_files(cov_dir: Path, root: Path) -> dict:
    """{test path with "/" as "@": the repo files it (and its children) opened}
    from the plugin's logs (tests/cover_plugin/wall_cover_opens.py)."""
    out = {}
    rootp = str(Path(root).resolve()) + os.sep
    for d in sorted(p for p in Path(cov_dir).iterdir() if p.is_dir()):
        got = set()
        for f in d.glob("opens.*"):
            got.update(l[len(rootp):] for l in f.read_text(errors="replace").splitlines() if l.startswith(rootp))
        out[d.name] = got
    return out


def build(cov_dir: Path, root: Path = ROOT) -> dict:
    """The map from a recording folder (see `test_cover_files`)."""
    cov = {k.replace("@", "/"): v for k, v in test_cover_files(cov_dir).items()}
    rootp = str(Path(root).resolve()) + os.sep
    tests = sorted(cov)
    index = {t: i for i, t in enumerate(tests)}
    per_file: dict = {}
    sources: set = set()
    for t, files in cov.items():
        for fn, lines in files.items():
            if not fn.startswith(rootp) or not lines:
                continue
            rel = fn[len(rootp):]
            per_file.setdefault(rel, {})[t] = lines
            sources.add(rel)
    chunks_out: dict = {}
    for rel in sorted(per_file):
        try:
            text = (root / rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        spans = spans_of(text)
        if spans is None:
            continue
        starts = [s[0] for s in spans]
        ck: dict = {}
        for t, lines in per_file[rel].items():
            names = {chunk_at(spans, starts, n) for n in lines} | {MODULE}
            for name in names:
                ck.setdefault(name, []).append(index[t])
        chunks_out[rel] = {n: sorted(v) for n, v in sorted(ck.items())}
    opened = {k.replace("@", "/"): v for k, v in test_open_files(cov_dir, root).items()}
    tracked = _git(root, "ls-files", "-z").stdout.split("\0")
    others = sorted(f for f in tracked if f and (root / f).is_file()
                    and (not f.endswith(".py") or f not in chunks_out))
    reads: dict = {}
    for t, files in opened.items():
        for rel in files:
            if not rel.endswith(".py"):
                reads.setdefault(rel, []).append(index[t])
    blobs = blob_ids(root, set(chunks_out) | set(tests) | set(others))
    head = _git(root, "rev-parse", "HEAD").stdout.strip()
    return {
        "version": VERSION,
        "commit": head,
        "made": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%MZ"),
        "tests": {t: blobs.get(t, "") for t in tests},
        "files": {rel: {"blob": blobs.get(rel, ""), "chunks": c} for rel, c in chunks_out.items()},
        "others": {rel: blobs.get(rel, "")[:12] for rel in others},
        "reads": {rel: sorted(v) for rel, v in sorted(reads.items()) if rel in blobs},
    }


def write(data: dict, root: Path = ROOT) -> Path:
    """The map, sorted and compact, one source file per line (a small diff
    when it is made again)."""
    p = root / MAP_FILE
    head = {k: v for k, v in data.items() if k not in ("files", "tests", "others", "reads")}
    lines = ["{" + ",".join(f'{json.dumps(k)}:{json.dumps(v)}' for k, v in head.items()) + ",",
             '"tests":' + json.dumps(data["tests"], separators=(",", ":"), sort_keys=True) + ",",
             '"others":' + json.dumps(data.get("others", {}), separators=(",", ":"), sort_keys=True) + ",",
             '"reads":' + json.dumps(data.get("reads", {}), separators=(",", ":"), sort_keys=True) + ",",
             '"files":{']
    items = [f'{json.dumps(k)}:{json.dumps(v, separators=(",", ":"), sort_keys=True)}'
             for k, v in sorted(data["files"].items())]
    lines.append(",\n".join(items))
    lines.append("}}\n")
    p.write_text("\n".join(lines))
    return p


# ---------------------------------------------------------------- use

def load(root: Path = ROOT):
    p = Path(root) / MAP_FILE
    try:
        data = json.loads(p.read_text())
    except (OSError, ValueError):
        return None
    if data.get("version") != VERSION:
        return None
    return data


def tree_blobs(root: Path, ref: str) -> dict:
    got = subprocess.run(["git", "-C", str(root), "ls-tree", "-r", "-z", ref], capture_output=True,
                         stdin=subprocess.DEVNULL, timeout=120)
    out = {}
    if got.returncode != 0:
        return out
    for ent in got.stdout.decode("utf-8", "surrogateescape").split("\0"):
        if "\t" in ent:
            meta, path = ent.split("\t", 1)
            out[path] = meta.split()[2]
    return out


def _bare(name: str) -> str:
    return name.rsplit(".", 1)[-1]


class Cover:
    """The map as seen from one change: which files and tests it still
    describes, and which test files a touched chunk reaches."""

    def __init__(self, data: dict, root: Path, base: str, new: str | None = None,
                 assume_fresh: bool = False, opaque=()):
        self.data = data
        self.root = Path(root)
        self.base = base
        self.new = new  # a commit holding the changed files; None is the working tree
        self.assume_fresh = assume_fresh
        self.tests = sorted(data["tests"])
        self.files = data["files"]
        self._methods = None
        blobs = tree_blobs(self.root, base)
        self.blobs = blobs
        self.dirty = {rel for rel, v in self.files.items() if blobs.get(rel) != v["blob"]}
        self.opaque = set(opaque)
        tainted = {t for t, b in data["tests"].items() if blobs.get(t) != b}
        if not assume_fresh:
            for rel in self.dirty:
                tainted.update(self.tests[i] for i in self._taint_by(rel))
        for rel, b in data.get("others", {}).items():
            if blobs.get(rel, "")[:12] != b:
                tainted.update(self.tests[i] for i in data.get("reads", {}).get(rel, ()))
        self.tainted = set() if assume_fresh else tainted

    # how far behind the base the map is
    def commits_behind(self) -> int | None:
        got = _git(self.root, "rev-list", "--count", f"{self.data['commit']}..{self.base}")
        if got.returncode != 0:
            # the commit the map was made at is gone (a squash merge): count by date
            got = _git(self.root, "rev-list", "--count", f"--since={self.data['made']}", self.base)
        return int(got.stdout.strip()) if got.returncode == 0 and got.stdout.strip().isdigit() else None

    def note(self) -> str:
        n = self.commits_behind()
        age = f"{n} commits behind" if n is not None else "age unknown"
        return (f"coverage map made {self.data['made']} at {self.data['commit'][:8]} ({age}); "
                f"{len(self.tainted)} of {len(self.tests)} test files not trusted "
                f"({len(self.dirty)} mapped files changed since)")

    def warning(self) -> str:
        n = self.commits_behind()
        if n is None or n > STALE_COMMITS:
            return (f"warning: the coverage map is {'of unknown age' if n is None else f'{n} commits behind'}; "
                    "re-make it with `python3 tests/run_wall.py --record-map`")
        return ""

    def usable(self, rel: str) -> bool:
        if rel not in self.files:
            return False
        if self.assume_fresh:
            return True
        return rel not in self.dirty

    def _show(self, ref: str, rel: str):
        got = _git(self.root, "show", f"{ref}:{rel}")
        return got.stdout if got.returncode == 0 else None

    def _method_index(self) -> dict:
        if self._methods is None:
            idx: dict = {}
            for rel, v in self.files.items():
                for name, ts in v["chunks"].items():
                    if name != MODULE and "." in name:
                        idx.setdefault(_bare(name), set()).update(ts)
            self._methods = idx
        return self._methods

    def touched(self, rel: str):
        """(the test files that executed what this change touches in `rel`,
        the top-level names whose readers in other files must be found,
        whether the file differs from the map's version, in which case the
        names are matched against an older file and the import rule still
        counts), or None when the map cannot say."""
        if rel.endswith(".py") and rel not in self.files:
            # a Python file no test file ran, as the map saw it
            known = self.data.get("others", {}).get(rel)
            if known is not None and (self.assume_fresh or self.blobs.get(rel, "")[:12] == known):
                return set(), set(), False
            return None
        if rel not in self.files:
            return None
        chunks = self.files[rel]["chunks"]
        everything = set().union(*chunks.values()) if chunks else set()
        old = self._show(self.base, rel)
        if old is None:
            return None
        if self.new is None:
            p = self.root / rel
            new = p.read_text(encoding="utf-8", errors="replace") if p.is_file() else None
        else:
            new = self._show(self.new, rel)
        if new is None:
            return {self.tests[i] for i in everything}, set(), False  # the file is gone
        args = ["diff", "-U0", "--no-renames", "--no-ext-diff", self.base] + ([self.new] if self.new else []) + ["--", rel]
        diff = _git(self.root, *args)
        if diff.returncode != 0:
            return None
        got = self._hit(rel, old, new, diff.stdout)
        if got is None:
            return None
        hit, refs = got
        return {self.tests[i] for i in hit}, refs, not self.usable(rel)

    def _hit(self, rel: str, old: str, new: str, diff: str):
        """(indexes of the test files that executed what a diff from `old` to
        `new` touches in `rel`, the top-level names whose readers must be
        found), or None when a version does not parse."""
        chunks = self.files[rel]["chunks"]
        s_old, s_new = Shape(old), Shape(new)
        if not (s_old.ok and s_new.ok):
            return None
        names: set = set()
        for m in re.finditer(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", diff, re.M):
            a, b, c, d = int(m[1]), int(m[2] or 1), int(m[3]), int(m[4] or 1)
            if m[2] != "0":
                for x in range(a, a + b):
                    names |= s_old.chunk(x, s_new, False)
            if m[4] != "0":
                for x in range(c, c + d):
                    names |= s_new.chunk(x, s_old, True)
        hit: set = set()
        refs = {n[1] for n in names if isinstance(n, tuple)}
        names = {n for n in names if not isinstance(n, tuple)}
        for n in refs:
            for sh in (s_old, s_new):
                if sh.dynamic or any(True for i in sh.module_refs.get(n, ())
                                     if not (sh.stmts[i][2][0] == "set" and n in sh.stmts[i][2][1])):
                    names.add(MODULE)
                names |= {f for f, used in sh.fn_refs.items() if n in used}
        known = s_old.names | {MODULE}
        for name in names:
            hit.update(chunks.get(name, ()))
            # a method that is new may override one a test already calls
            if name not in known and "." in name:
                hit.update(self._method_index().get(_bare(name), ()))
        return hit, refs

    def _taint_by(self, rel: str) -> set:
        """The test file indexes whose run of `rel` the changes since the map
        may have altered: the ones that executed a function that differs
        between the map's version and the base's; every one that ran the
        file when that cannot be told (a name whose readers are elsewhere,
        a version that does not parse, one git no longer has)."""
        chunks = self.files[rel]["chunks"]
        everything = set(chunks.get(MODULE, ()))
        new = self._show(self.base, rel)
        old = _git(self.root, "cat-file", "blob", self.files[rel]["blob"])
        if new is None or old.returncode != 0:
            return everything
        diff = _git(self.root, "diff", "-U0", "--no-renames", "--no-ext-diff", self.files[rel]["blob"],
                    self.blobs.get(rel, ""))
        if diff.returncode != 0:
            return everything
        got = self._hit(rel, old.stdout, new, diff.stdout)
        if got is None or got[1]:
            return everything
        return got[0]

    def reads(self, rel: str):
        """The test files that opened the non-Python file `rel`, when the
        map saw this very content (None when it did not: new, or changed
        since); `assume_fresh` trusts a file the map lists."""
        if rel in self.files:
            # Python the map saw run: how a test file reads its text is a static question
            # (a string that names it, a folder walk), and every test file reads source
            # through the same helpers, so the logs say nothing here
            return set()
        known = self.data.get("others", {}).get(rel)
        if known is None:
            return None
        if not self.assume_fresh and self.blobs.get(rel, "")[:12] != known:
            return None
        return {self.tests[i] for i in self.data.get("reads", {}).get(rel, ())}

    def ran(self, rel: str) -> set:
        """Every test file that executed any of `rel`."""
        v = self.files.get(rel)
        return {self.tests[i] for i in v["chunks"].get(MODULE, ())} if v else set()

    def untrusted(self, test: str) -> bool:
        """A test file the import rule must still govern."""
        return test in self.tainted or test in self.opaque or self.unknown(test)

    def unknown(self, test: str) -> bool:
        """A test file the map has never seen run, or saw run before it was
        changed: what it executes is unknown, and the import rule is blind
        to what a child process or a helper it starts reaches."""
        mapped = self.data["tests"].get(test)
        return mapped is None or (not self.assume_fresh and mapped != self.blobs.get(test))

    def always(self, universe) -> set:
        """The test files chosen whenever the map speaks: the ones with no
        record (new, or changed since) and the ones whose children it cannot
        see. Each is a place the import rule is blind, and there are few."""
        return {t for t in universe if t in self.opaque or self.unknown(t)}
