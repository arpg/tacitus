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


# ---------------------------------------------------------------- recording

def opaque_files(graph) -> set:
    """The repo files whose child processes may run with an environment that
    carries no coverage hook, or in a copy of the tree: a file that spawns
    with an `env=` argument and never names os.environ, or copies a tree."""
    out = set()
    for rel, f in graph.facts.items():
        t = f.text
        if (_SPAWN.search(t) and _ENV_ARG.search(t) and "os.environ" not in t) or _COPY_TREE.search(t):
            out.add(rel)
    return out


def opaque_tests(graph) -> list:
    bad = opaque_files(graph)
    return sorted(t for t in graph.test_files if graph.forward_closure({t}) & bad)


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
    blobs = blob_ids(root, set(chunks_out) | set(tests))
    head = _git(root, "rev-parse", "HEAD").stdout.strip()
    return {
        "version": VERSION,
        "commit": head,
        "made": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%MZ"),
        "tests": {t: blobs.get(t, "") for t in tests},
        "files": {rel: {"blob": blobs.get(rel, ""), "chunks": c} for rel, c in chunks_out.items()},
    }


def write(data: dict, root: Path = ROOT) -> Path:
    """The map, sorted and compact, one source file per line (a small diff
    when it is made again)."""
    p = root / MAP_FILE
    head = {k: v for k, v in data.items() if k not in ("files", "tests")}
    lines = ["{" + ",".join(f'{json.dumps(k)}:{json.dumps(v)}' for k, v in head.items()) + ",",
             '"tests":' + json.dumps(data["tests"], separators=(",", ":"), sort_keys=True) + ",",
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
        blobs = tree_blobs(self.root, base)
        self.dirty = {rel for rel, v in self.files.items() if blobs.get(rel) != v["blob"]}
        self.opaque = set(opaque)
        tainted = {t for t, b in data["tests"].items() if blobs.get(t) != b}
        for rel in self.dirty:
            for idx in self.files[rel]["chunks"].get(MODULE, ()):
                tainted.add(self.tests[idx])
        self.tainted = set() if assume_fresh else tainted
        self._methods = None

    # how far behind the base the map is
    def commits_behind(self) -> int | None:
        got = _git(self.root, "rev-list", "--count", f"{self.data['commit']}..{self.base}")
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
        """The test files that executed what this change touches in `rel`,
        or None when the map cannot say (the import rule then decides)."""
        if not self.usable(rel):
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
            return {self.tests[i] for i in everything}  # the file is gone
        s_old, s_new = spans_of(old), spans_of(new)
        if s_old is None or s_new is None:
            return None
        args = ["diff", "-U0", "--no-renames", "--no-ext-diff", self.base] + ([self.new] if self.new else []) + ["--", rel]
        diff = _git(self.root, *args)
        if diff.returncode != 0:
            return None
        names_old, names_new = set(), set()
        st_old, st_new = [s[0] for s in s_old], [s[0] for s in s_new]
        for m in re.finditer(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", diff.stdout, re.M):
            a, b, c, d = int(m[1]), int(m[2] or 1), int(m[3]), int(m[4] or 1)
            o = range(a, a + b) if b else (a, a + 1)
            n = range(c, c + d) if d else (c, c + 1)
            names_old |= {chunk_at(s_old, st_old, x) for x in o if x >= 1}
            names_new |= {chunk_at(s_new, st_new, x) for x in n if x >= 1}
        names = names_old | names_new
        hit: set = set()
        known = {s[2] for s in s_old} | {MODULE}
        for name in names:
            hit.update(chunks.get(name, ()))
            # a method that is new may override one a test already calls
            if name not in known and name != MODULE and "." in name:
                hit.update(self._method_index().get(_bare(name), ()))
        return {self.tests[i] for i in hit}

    def untrusted(self, test: str) -> bool:
        """A test file the import rule must still govern."""
        return test in self.tainted or test in self.opaque or test not in self.data["tests"]
