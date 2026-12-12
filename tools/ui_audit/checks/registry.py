"""Pluggable Check registry, allowlist filtering, and offline Run Bundle re-evaluator."""
from __future__ import annotations

import fnmatch
import json
from pathlib import Path
from typing import Any

from ..config_loader import load_thresholds
from .base import Check, Finding
from .builtin import BUILTIN_CHECKS

_EXTRA_CHECKS: list[Check] = []


def register_check(check: Check) -> None:
    """Register an additional mechanical Check at runtime."""
    _EXTRA_CHECKS.append(check)


def all_checks() -> list[Check]:
    return [*BUILTIN_CHECKS, *_EXTRA_CHECKS]


def _matches_allowlist(finding: Finding, allowlist: list[dict[str, Any]], meta: dict[str, Any]) -> dict[str, Any] | None:
    vp_name = meta.get("viewport", {}).get("name", "")
    step = meta.get("step", "")
    for rule in allowlist:
        if rule.get("check_id") and rule["check_id"] != finding.check_id:
            continue
        if rule.get("code") and rule["code"] != finding.code:
            continue
        if rule.get("selector"):
            if not finding.selector or not fnmatch.fnmatch(finding.selector, rule["selector"]):
                continue
        if rule.get("viewport") and not fnmatch.fnmatch(vp_name, rule["viewport"]):
            continue
        if rule.get("step") and not fnmatch.fnmatch(step, rule["step"]):
            continue
        return rule
    return None


def run_checks_on_checkpoint(
    *,
    dom_metrics: dict[str, Any],
    runtime: dict[str, Any],
    meta: dict[str, Any],
    thresholds: dict[str, Any] | None = None,
) -> dict[str, Any]:
    thresholds = thresholds or load_thresholds()
    checks_cfg = thresholds.get("checks", {})
    allowlist = thresholds.get("allowlist") or []
    findings: list[Finding] = []
    suppressed: list[dict[str, Any]] = []

    for check in all_checks():
        cfg = checks_cfg.get(check.id, {})
        if str(cfg.get("mode", "warning")).lower() == "off":
            continue
        for f in check.evaluate(dom_metrics=dom_metrics, runtime=runtime, meta=meta, cfg=cfg):
            matched = _matches_allowlist(f, allowlist, meta)
            if matched:
                suppressed.append({**f.to_dict(), "allowlist_reason": matched.get("reason", "")})
            else:
                findings.append(f)

    counts = {"blocker": 0, "warning": 0, "info": 0}
    for f in findings:
        counts[f.severity] = counts.get(f.severity, 0) + 1

    return {
        "counts": counts,
        "suppressed_count": len(suppressed),
        "findings": [f.to_dict() for f in findings],
        "suppressed": suppressed,
    }


def recheck_run_bundle(run_dir: Path, thresholds: dict[str, Any] | None = None) -> dict[str, Any]:
    """Re-run all mechanical checks against an existing Run Bundle without launching a browser."""
    run_dir = Path(run_dir).resolve()
    manifest_path = run_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    thresholds = thresholds or load_thresholds()

    totals = {"blocker": 0, "warning": 0, "info": 0}
    for cp in manifest.get("checkpoints", []):
        cp_dir = run_dir / cp["rel_dir"]
        dom_metrics = json.loads((cp_dir / "dom_metrics.json").read_text(encoding="utf-8"))
        runtime = json.loads((cp_dir / "runtime.json").read_text(encoding="utf-8"))
        meta = json.loads((cp_dir / "meta.json").read_text(encoding="utf-8"))
        result = run_checks_on_checkpoint(
            dom_metrics=dom_metrics, runtime=runtime, meta=meta, thresholds=thresholds
        )
        (cp_dir / "checks.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        cp["counts"] = result["counts"]
        for sev in totals:
            totals[sev] += result["counts"].get(sev, 0)

    manifest["totals"] = totals
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest
