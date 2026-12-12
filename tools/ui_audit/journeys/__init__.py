"""Journey registry & dynamic discovery (generic + optional custom drop-ins)."""
from __future__ import annotations

import importlib.util
from pathlib import Path

from .base import Journey, JourneyContext
from .generic import GENERIC_JOURNEYS

CUSTOM_DIR = Path(__file__).resolve().parent / "custom"


def _load_custom_journeys() -> list[Journey]:
    if not CUSTOM_DIR.is_dir():
        return []
    found: list[Journey] = []
    for py in sorted(CUSTOM_DIR.glob("*.py")):
        if py.name.startswith("_"):
            continue
        spec = importlib.util.spec_from_file_location(f"ui_audit_custom_{py.stem}", py)
        if spec is None or spec.loader is None:
            continue
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        for obj in vars(mod).values():
            if isinstance(obj, Journey):
                found.append(obj)
            elif isinstance(obj, type) and issubclass(obj, Journey) and obj is not Journey:
                found.append(obj())
    return found


def load_journeys(only: list[str] | None = None, include_custom: bool = True) -> list[Journey]:
    all_journeys = list(GENERIC_JOURNEYS)
    if include_custom:
        all_journeys.extend(_load_custom_journeys())
    if only:
        wanted = set(only)
        selected = [j for j in all_journeys if j.id in wanted]
        missing = wanted - {j.id for j in selected}
        if missing:
            raise ValueError(f"Unknown journey(s): {', '.join(sorted(missing))}")
        return selected
    return all_journeys


__all__ = ["Journey", "JourneyContext", "GENERIC_JOURNEYS", "load_journeys"]
