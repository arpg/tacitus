"""Base Journey protocol and capability-gated semantic discovery helpers.

All generic journeys interact with the UI solely through ARIA roles, native
HTML landmarks, and visible accessible names—never app-specific CSS classes
or element IDs.
"""
from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Callable

from ..config_loader import TargetInfo, ViewportSpec

DESTRUCTIVE_RE = re.compile(
    r"\b(delete|remove|destroy|send|publish|submit|approve|revoke|reset|sign out|log out|logout|clear all|purge)\b",
    re.I,
)


def slugify(text: str, fallback: str = "item") -> str:
    s = re.sub(r"[^a-z0-9]+", "_", (text or "").lower()).strip("_")
    return (s[:32] or fallback)


@dataclass
class JourneyContext:
    page: Any
    target: TargetInfo
    viewport: ViewportSpec
    capture_fn: Callable[..., dict[str, Any]]
    settle_fn: Callable[[], dict[str, Any]]

    def capture(self, step_name: str, description: str = "", **extra: Any) -> dict[str, Any]:
        return self.capture_fn(step_name, description, extra_meta=extra)

    def settle(self) -> dict[str, Any]:
        return self.settle_fn()

    def is_visible_in_viewport(self, locator: Any) -> bool:
        try:
            if not locator.is_visible(timeout=400):
                return False
            box = locator.bounding_box()
            if not box or box["width"] < 2 or box["height"] < 2:
                return False
            vp = self.page.viewport_size or {"width": self.viewport.width, "height": self.viewport.height}
            cx = box["x"] + box["width"] / 2
            cy = box["y"] + box["height"] / 2
            return 0 <= cx <= vp["width"] and 0 <= cy <= vp["height"]
        except Exception:
            return False

    def accessible_label(self, locator: Any) -> str:
        try:
            return (
                locator.evaluate(
                    """(el) => (
                      el.getAttribute('aria-label') ||
                      el.innerText ||
                      el.getAttribute('title') ||
                      el.getAttribute('placeholder') ||
                      ''
                    ).trim().replace(/\\s+/g, ' ')"""
                )
                or ""
            )
        except Exception:
            return ""

    def safe_click(self, locator: Any, *, timeout_ms: int = 2000) -> bool:
        try:
            if not self.is_visible_in_viewport(locator):
                return False
            locator.click(timeout=timeout_ms)
            self.settle()
            return True
        except Exception:
            return False

    def dismiss_top_dialog(self) -> None:
        """Close any currently open <dialog> or [role='dialog'] via Escape or its Close button."""
        page = self.page
        for _ in range(3):
            open_dialog = page.locator("dialog[open], [role='dialog']:visible").last
            try:
                if open_dialog.count() == 0 or not open_dialog.is_visible(timeout=200):
                    return
            except Exception:
                return
            try:
                page.keyboard.press("Escape")
                self.settle()
                if not open_dialog.is_visible(timeout=200):
                    continue
            except Exception:
                pass
            close_btn = open_dialog.locator(
                "button[aria-label*='close' i], button[aria-label*='cancel' i], button:has-text('Close'), button:has-text('Cancel'), button:has-text('Done')"
            ).first
            if not self.safe_click(close_btn, timeout_ms=1000):
                return


class Journey(ABC):
    """A self-contained, repeatable user workflow producing named checkpoints."""

    id: str = ""
    name: str = ""
    description: str = ""

    @abstractmethod
    def run(self, ctx: JourneyContext) -> str:
        """Execute journey steps and return a brief human-readable summary note."""
