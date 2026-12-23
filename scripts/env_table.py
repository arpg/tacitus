#!/usr/bin/env python3
"""The table of EA_* environment names (docs/settings-env.md), made from
the code: each name, the files that read it, and its default where one
call shows it.

  python3 scripts/env_table.py            # print the table
  python3 scripts/env_table.py --write    # rewrite docs/settings-env.md
  python3 scripts/env_table.py --check    # exit 1 when a name is missing
                                          # from, or extra in, the file

tests/test_env_table.py runs the check. Test files are not read: a name
that only a test sets is not a setting.
"""
from __future__ import annotations

import argparse
import ast
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
DOC = REPO / "docs" / "settings-env.md"
SUFFIXES = (".py", ".sh", ".js")
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "tests", "_local", "dist", "build"}
NAME_RE = re.compile(r"(?<![A-Za-z0-9_])EA_[A-Z0-9]+(?:_[A-Z0-9]+)*(?![A-Za-z0-9_])")
# A default one call shows: a Python environ.get("EA_X", d) or
# getenv("EA_X", d) (read with ast), and a shell ${EA_X:-d} or ${EA_X-d}.
SHELL_DEFAULT = r"\$\{{{name}:?-((?:[^}}$\n]|\$\{{[^}}\n]*\}})*)\}}"
MAX_FILES = 6
# A default no one call shows, because one function gives it: the name,
# the default in words, and the function (file:function) that holds it.
# tests/test_env_table.py checks that the function exists and that no
# call shows another default for the name.
STATED = {
    "EA_PRIVATE_DIR": ("~/.ea-private", "preprocessor/owner_trust.py:default_private_dir"),
}


def source_files() -> list[Path]:
    out = []
    for p in sorted(REPO.rglob("*")):
        rel = p.relative_to(REPO)
        if (any(part in SKIP_DIRS or part.startswith(".") for part in rel.parts[:-1])
                or p.suffix not in SUFFIXES or not p.is_file()):
            continue
        out.append(p)
    return out


def default_in(path: Path, text: str, name: str) -> str:
    """The default one call in this file gives `name`, or ""."""
    if path.suffix == ".py":
        try:
            tree = ast.parse(text)
        except SyntaxError:
            return ""
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and len(node.args) >= 2):
                continue
            fn = node.func
            called = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "")
            first = node.args[0]
            if called in ("get", "getenv") and isinstance(first, ast.Constant) and first.value == name:
                return ast.unparse(node.args[1])[:60]
    elif path.suffix == ".sh":
        m = re.search(SHELL_DEFAULT.format(name=name), text)
        if m:
            return m.group(1)[:60]
    return ""


def scan() -> dict[str, dict]:
    """{name: {"files": [relative paths], "default": str}}"""
    found: dict[str, dict] = {}
    for p in source_files():
        try:
            text = p.read_text(errors="replace")
        except OSError:
            continue
        rel = str(p.relative_to(REPO))
        for name in set(NAME_RE.findall(text)):
            row = found.setdefault(name, {"files": [], "default": ""})
            row["files"].append(rel)
            if not row["default"]:
                row["default"] = default_in(p, text, name)
    for name, (words, _) in STATED.items():
        if name in found and not found[name]["default"]:
            found[name]["default"] = words
    return found


def render(found: dict[str, dict]) -> str:
    lines = [
        "# Environment settings",
        "",
        "Every `EA_*` name the code reads, made by `scripts/env_table.py` from the",
        "source: the files that mention it and its default where one call shows it.",
        "A name with no default has none in the code, or sets it in more than one",
        "form. `tests/test_env_table.py` fails when a name is in the code and not",
        "here. Run `python3 scripts/env_table.py --write` to remake this file.",
        "",
        "| Name | Read in | Default |",
        "|---|---|---|",
    ]
    for name in sorted(found):
        files = found[name]["files"]
        shown = ", ".join(f"`{f}`" for f in files[:MAX_FILES])
        if len(files) > MAX_FILES:
            shown += f", and {len(files) - MAX_FILES} more"
        default = found[name]["default"].replace("|", "\\|")
        lines.append(f"| `{name}` | {shown} | {'`' + default + '`' if default else ''} |")
    return "\n".join(lines) + "\n"


def documented_names(text: str) -> set[str]:
    return set(re.findall(r"^\| `(EA_[A-Z0-9_]+)` \|", text, re.M))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args(argv)
    found = scan()
    if a.check:
        have = documented_names(DOC.read_text()) if DOC.exists() else set()
        missing, extra = sorted(set(found) - have), sorted(have - set(found))
        for n in missing:
            print(f"missing from {DOC.name}: {n}")
        for n in extra:
            print(f"not in the code: {n}")
        return 1 if missing or extra else 0
    text = render(found)
    if a.write:
        DOC.write_text(text)
        print(f"wrote {DOC} ({len(found)} names)")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
