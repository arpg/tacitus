"""Target adapters package."""
from .base import TargetAdapter
from .tacitus_stub import CommandTarget, tacitus_stub_target
from .url import UrlTarget

__all__ = ["TargetAdapter", "UrlTarget", "CommandTarget", "tacitus_stub_target"]
