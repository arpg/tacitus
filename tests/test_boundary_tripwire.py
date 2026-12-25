"""Tripwire: an owner-side writer never touches a decoy behind its target name.

The writers and the harness are in tests/tripwire_writers.py. Here: each
writer writes its target, no writer follows a link at a name beside the
target, and every module with an owner write is listed.
tests/test_boundary_tripwire_links.py has the links at the target name.
"""
from __future__ import annotations

import os

import pytest

from tripwire_writers import (  # noqa: F401  (_private_sandbox is a fixture)
    CHILD_FILE, ROOT, UNLISTED, WRITERS, _WRITE_CALL, _case, _cases, _check_the_decoy, _label,
    _owner, _private_sandbox, rio)


@pytest.mark.parametrize("w, mode", list(_cases()))
def test_the_writer_writes_its_target(w, mode, monkeypatch):
    """The line runs the writer: with the name clear, the target appears,
    and every resident_io child ran the program the mode names."""
    programs = _owner(monkeypatch, mode)
    m, target = _case(w, monkeypatch)
    w.call(m, target)
    assert os.path.lexists(target), f"{w.module} did not write {target.name}"
    assert not target.is_symlink()
    want = {"child": [["-c", rio._CHILD]], "child-file": [[str(CHILD_FILE)]], "fallback": []}[mode]
    assert all(p in want for p in programs), f"{mode}: a child ran {programs[0][:1]}"


@pytest.mark.parametrize("w, mode, kind", list(_cases("sidenames")))
def test_the_decoy_behind_the_name_is_never_touched(w, mode, kind, monkeypatch):
    _check_the_decoy(w, mode, kind, monkeypatch)


@pytest.mark.parametrize("mode", ["child", "child-file"])
def test_the_child_modes_reach_the_child(mode, monkeypatch):
    programs = _owner(monkeypatch, mode)
    m, target = _case(WRITERS[0], monkeypatch)
    WRITERS[0].call(m, target)
    assert programs == [["-c", rio._CHILD] if mode == "child" else [str(CHILD_FILE)]]


def test_every_writer_has_its_own_label():
    labels = [_label(i, w) for i, w in enumerate(WRITERS)]
    assert len(set(labels)) == len(labels)


def test_every_module_with_an_owner_write_is_listed():
    """A module that gains a resident_io or atomic_io write gets a line in
    WRITERS (or a reason in UNLISTED), in tests/tripwire_writers.py."""
    listed = {f"preprocessor/{w.module.replace('.', '/')}.py" for w in WRITERS}
    sources = sorted((ROOT / "preprocessor").rglob("*.py")) + sorted((ROOT / "scripts").glob("*.py"))
    sources.append(ROOT / "ea-chat-bot.py")
    missing = []
    for src in sources:
        rel = str(src.relative_to(ROOT))
        if "/tests/" in f"/{rel}" or rel in listed or rel in UNLISTED:
            continue
        if _WRITE_CALL.search(src.read_text(errors="replace")):
            missing.append(rel)
    assert not missing, f"add a W(...) line to WRITERS (or a reason to UNLISTED) for: {missing}"
    stale = [rel for rel in UNLISTED if not (ROOT / rel).exists()]
    assert not stale, f"UNLISTED names files that are gone: {stale}"
