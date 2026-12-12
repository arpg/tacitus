"""Base types for pluggable mechanical UX checks."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


@dataclass
class Finding:
    check_id: str
    severity: str  # "blocker" | "warning" | "info"
    code: str
    message: str
    selector: str | None = None
    rect: dict[str, float] | None = None
    evidence: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "check_id": self.check_id,
            "severity": self.severity,
            "code": self.code,
            "message": self.message,
            "selector": self.selector,
            "rect": self.rect,
            "evidence": self.evidence,
        }


class Check(ABC):
    """A deterministic mechanical check operating purely on saved DOM + runtime metrics."""

    id: str = ""
    name: str = ""

    @abstractmethod
    def evaluate(
        self,
        *,
        dom_metrics: dict[str, Any],
        runtime: dict[str, Any],
        meta: dict[str, Any],
        cfg: dict[str, Any],
    ) -> list[Finding]:
        """Return zero or more mechanical findings for one checkpoint."""
