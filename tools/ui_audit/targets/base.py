"""Pluggable TargetAdapter interface.

A TargetAdapter is the ONLY boundary between ui_audit and a web application.
It never imports host-application internals: it either points at an existing URL
or starts a server in an isolated subprocess and yields a URL.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from contextlib import AbstractContextManager

from ..config_loader import TargetInfo


class TargetAdapter(ABC):
    """Lifecycle wrapper that provides a reachable HTTP URL for auditing."""

    name: str = "generic"

    @abstractmethod
    def start(self) -> AbstractContextManager[TargetInfo]:
        """Return a context manager yielding TargetInfo and cleaning up on exit."""
