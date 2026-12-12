"""Compare two Run Bundles (base vs. head) for regressions, metric deltas, and changed screens."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _sha256(path: Path) -> str | None:
    if not path.is_file():
        return None
    h = hashlib.sha256()
    h.update(path.read_bytes())
    return h.hexdigest()


def _finding_key(f: dict[str, Any]) -> tuple[str, str, str]:
    return (
        str(f.get("check_id", "")),
        str(f.get("code", "")),
        str(f.get("selector") or f.get("message", "")[:80]),
    )


def compare_runs(base_dir: Path, head_dir: Path) -> dict[str, Any]:
    """Produce a structured diff between two Run Bundles."""
    base_dir = Path(base_dir).resolve()
    head_dir = Path(head_dir).resolve()
    base_manifest = json.loads((base_dir / "manifest.json").read_text(encoding="utf-8"))
    head_manifest = json.loads((head_dir / "manifest.json").read_text(encoding="utf-8"))

    base_map = {(c["viewport"], c["step_slug"]): c for c in base_manifest.get("checkpoints", [])}
    head_list = head_manifest.get("checkpoints", [])

    pairs: list[dict[str, Any]] = []
    regression_counts = {"blocker": 0, "warning": 0, "info": 0}
    resolved_total = 0
    changed_screens = 0

    for hcp in head_list:
        key = (hcp["viewport"], hcp["step_slug"])
        bcp = base_map.get(key)
        h_dir = head_dir / hcp["rel_dir"]
        h_checks = json.loads((h_dir / "checks.json").read_text(encoding="utf-8"))
        h_findings = h_checks.get("findings", [])
        h_hash = _sha256(h_dir / "screen.png")

        b_findings: list[dict[str, Any]] = []
        b_hash: str | None = None
        b_chrome: float | None = None
        if bcp:
            b_dir = base_dir / bcp["rel_dir"]
            b_checks = json.loads((b_dir / "checks.json").read_text(encoding="utf-8"))
            b_findings = b_checks.get("findings", [])
            b_hash = _sha256(b_dir / "screen.png")
            b_chrome = float(bcp.get("chrome_area_ratio", 0.0))

        b_keys = {_finding_key(f) for f in b_findings}
        h_keys = {_finding_key(f) for f in h_findings}

        new_findings = [f for f in h_findings if _finding_key(f) not in b_keys]
        resolved_findings = [f for f in b_findings if _finding_key(f) not in h_keys]
        resolved_total += len(resolved_findings)
        for f in new_findings:
            sev = f.get("severity", "warning")
            regression_counts[sev] = regression_counts.get(sev, 0) + 1

        screen_changed = (b_hash is None) or (h_hash != b_hash)
        if screen_changed:
            changed_screens += 1

        h_chrome = float(hcp.get("chrome_area_ratio", 0.0))
        chrome_delta_pct = round((h_chrome - b_chrome) * 100, 1) if b_chrome is not None else None

        pairs.append(
            {
                "viewport": hcp["viewport"],
                "step_slug": hcp["step_slug"],
                "description": hcp.get("description", ""),
                "head_rel_dir": hcp["rel_dir"],
                "base_rel_dir": bcp["rel_dir"] if bcp else None,
                "is_new_checkpoint": bcp is None,
                "screenshot_changed": screen_changed,
                "head_chrome_pct": round(h_chrome * 100, 1),
                "base_chrome_pct": round(b_chrome * 100, 1) if b_chrome is not None else None,
                "chrome_delta_pct": chrome_delta_pct,
                "new_findings": new_findings,
                "resolved_findings": resolved_findings,
            }
        )

    return {
        "compared_at": datetime.now(timezone.utc).isoformat(),
        "base_dir": str(base_dir),
        "head_dir": str(head_dir),
        "base_sha": base_manifest.get("git_sha"),
        "head_sha": head_manifest.get("git_sha"),
        "total_checkpoints": len(pairs),
        "changed_screenshots": changed_screens,
        "regression_counts": regression_counts,
        "resolved_count": resolved_total,
        "pairs": pairs,
    }
