"""Tripwire: an owner-side writer never touches a decoy behind its target name,
with a symlink or a hard link at that name. The writers and the harness are
in tests/tripwire_writers.py."""
from __future__ import annotations

import pytest

from tripwire_writers import _cases, _check_the_decoy, _private_sandbox  # noqa: F401  (a fixture)


@pytest.mark.parametrize("w, mode, kind", list(_cases("symlink", "hardlink")))
def test_the_decoy_behind_the_name_is_never_touched(w, mode, kind, monkeypatch):
    _check_the_decoy(w, mode, kind, monkeypatch)
