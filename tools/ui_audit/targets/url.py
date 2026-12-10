"""Generic URL target adapter: audits any reachable HTTP(S) web application."""
from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

from ..config_loader import TargetInfo
from .base import TargetAdapter


class UrlTarget(TargetAdapter):
    name = "url"

    def __init__(
        self,
        url: str,
        *,
        name: str = "url",
        init_scripts: list[str] | None = None,
        settle_selector: str | None = None,
    ) -> None:
        self.url = url
        self.name = name
        self.init_scripts = list(init_scripts or [])
        self.settle_selector = settle_selector

    @contextmanager
    def start(self) -> Iterator[TargetInfo]:
        yield TargetInfo(
            name=self.name,
            url=self.url,
            init_scripts=self.init_scripts,
            settle_selector=self.settle_selector,
        )
