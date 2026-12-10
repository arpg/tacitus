"""Configuration loader and shared schema helpers."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None


CONFIG_DIR = Path(__file__).resolve().parent / "config"


def load_yaml_or_json(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        return json.loads(text)
    if yaml is None:
        raise RuntimeError(f"PyYAML is required to load {path}")
    data = yaml.safe_load(text)
    return data if isinstance(data, dict) else {}


@dataclass(frozen=True)
class ViewportSpec:
    name: str
    label: str
    width: int
    height: int
    device_scale_factor: float = 1.0
    is_mobile: bool = False
    has_touch: bool = False
    category: str = "desktop"

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "label": self.label,
            "width": self.width,
            "height": self.height,
            "device_scale_factor": self.device_scale_factor,
            "is_mobile": self.is_mobile,
            "has_touch": self.has_touch,
            "category": self.category,
        }


@dataclass(frozen=True)
class VariantSpec:
    name: str
    label: str
    color_scheme: str = "light"
    font_scale: float = 1.0
    reduced_motion: str = "no-preference"

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "label": self.label,
            "color_scheme": self.color_scheme,
            "font_scale": self.font_scale,
            "reduced_motion": self.reduced_motion,
        }


def load_viewports(path: Path | None = None, only: list[str] | None = None) -> list[ViewportSpec]:
    raw = load_yaml_or_json(path or (CONFIG_DIR / "viewports.yaml"))
    specs = [ViewportSpec(**item) for item in raw.get("viewports", [])]
    if only:
        wanted = set(only)
        specs = [v for v in specs if v.name in wanted]
        missing = wanted - {v.name for v in specs}
        if missing:
            raise ValueError(f"Unknown viewport(s): {', '.join(sorted(missing))}")
    return specs


def load_variants(path: Path | None = None, only: list[str] | None = None) -> list[VariantSpec]:
    raw = load_yaml_or_json(path or (CONFIG_DIR / "variants.yaml"))
    specs = [VariantSpec(**item) for item in raw.get("variants", [])]
    if only:
        wanted = set(only)
        specs = [v for v in specs if v.name in wanted]
        missing = wanted - {v.name for v in specs}
        if missing:
            raise ValueError(f"Unknown variant(s): {', '.join(sorted(missing))}")
    return specs


def load_thresholds(path: Path | None = None) -> dict[str, Any]:
    return load_yaml_or_json(path or (CONFIG_DIR / "thresholds.yaml"))


def load_rubric(path: Path | None = None) -> dict[str, Any]:
    return load_yaml_or_json(path or (CONFIG_DIR / "rubric.yaml"))


@dataclass
class TargetInfo:
    """Runtime description yielded by a TargetAdapter when ready."""

    name: str
    url: str
    init_scripts: list[str] = field(default_factory=list)
    settle_selector: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
