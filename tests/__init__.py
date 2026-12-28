"""Runs before any test file, also with --noconftest: the run gets folders
of its own in place of the owner's (_own_folders.py)."""
from . import _own_folders  # noqa: F401
