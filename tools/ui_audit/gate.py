"""Pre-deployment gate evaluator and compact Markdown PR summary generator."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config_loader import load_thresholds


@dataclass
class GateDecision:
    passed: bool
    mode: str  # "single" | "diff"
    reasons: list[str] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "mode": self.mode,
            "reasons": self.reasons,
            "metrics": self.metrics,
        }


def evaluate_run_gate(
    run_dir: Path,
    *,
    thresholds: dict[str, Any] | None = None,
) -> GateDecision:
    run_dir = Path(run_dir).resolve()
    thresholds = thresholds or load_thresholds()
    policy = thresholds.get("gate", {})
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    totals = manifest.get("totals", {})
    judge_path = run_dir / "judge.json"
    judge = json.loads(judge_path.read_text(encoding="utf-8")) if judge_path.is_file() else None

    reasons: list[str] = []
    if policy.get("fail_on_blockers", True) and totals.get("blocker", 0) > 0:
        reasons.append(f"Mechanical blockers found: {totals['blocker']}")

    vlm_blockers = (judge or {}).get("finding_counts", {}).get("blocker", 0)
    if policy.get("fail_on_vlm_blockers", False) and vlm_blockers > 0:
        reasons.append(f"VLM blockers found: {vlm_blockers}")

    chrome_vals = [float(c.get("chrome_area_ratio", 0.0)) * 100 for c in manifest.get("checkpoints", [])]
    metrics = {
        "checkpoints": manifest.get("checkpoint_count", 0),
        "blockers": totals.get("blocker", 0),
        "warnings": totals.get("warning", 0),
        "info": totals.get("info", 0),
        "max_chrome_pct": round(max(chrome_vals), 1) if chrome_vals else 0.0,
        "mean_chrome_pct": round(sum(chrome_vals) / len(chrome_vals), 1) if chrome_vals else 0.0,
        "vlm_blockers": vlm_blockers,
        "vlm_evaluated": (judge or {}).get("evaluated_count", 0),
    }
    return GateDecision(passed=len(reasons) == 0, mode="single", reasons=reasons, metrics=metrics)


def evaluate_diff_gate(
    diff_data: dict[str, Any],
    *,
    judge_data: dict[str, Any] | None = None,
    thresholds: dict[str, Any] | None = None,
) -> GateDecision:
    thresholds = thresholds or load_thresholds()
    policy = thresholds.get("gate", {})
    rc = diff_data.get("regression_counts", {})
    reasons: list[str] = []

    if policy.get("fail_on_new_blockers", True) and rc.get("blocker", 0) > 0:
        reasons.append(f"New mechanical blockers introduced: +{rc['blocker']}")

    max_new_warn = policy.get("max_new_warnings")
    if max_new_warn is not None and rc.get("warning", 0) > int(max_new_warn):
        reasons.append(f"New mechanical warnings (+{rc['warning']}) exceed cap ({max_new_warn})")

    max_chrome_reg = policy.get("max_chrome_regression_pct")
    worst_chrome_delta = 0.0
    worst_chrome_screen = ""
    for p in diff_data.get("pairs", []):
        d = p.get("chrome_delta_pct")
        if d is not None and d > worst_chrome_delta:
            worst_chrome_delta = float(d)
            worst_chrome_screen = f"{p['viewport']}/{p['step_slug']}"
    if max_chrome_reg is not None and worst_chrome_delta > float(max_chrome_reg):
        reasons.append(
            f"Chrome footprint grew by +{worst_chrome_delta:.1f}pp on {worst_chrome_screen} "
            f"(limit: +{float(max_chrome_reg):.1f}pp)"
        )

    vlm_blockers = (judge_data or {}).get("finding_counts", {}).get("blocker", 0)
    if policy.get("fail_on_vlm_blockers", False) and vlm_blockers > 0:
        reasons.append(f"Diff-aware VLM blockers found: {vlm_blockers}")

    metrics = {
        "total_checkpoints": diff_data.get("total_checkpoints", 0),
        "changed_screenshots": diff_data.get("changed_screenshots", 0),
        "new_blockers": rc.get("blocker", 0),
        "new_warnings": rc.get("warning", 0),
        "resolved": diff_data.get("resolved_count", 0),
        "worst_chrome_delta_pct": round(worst_chrome_delta, 1),
        "worst_chrome_screen": worst_chrome_screen,
        "vlm_blockers": vlm_blockers,
        "vlm_evaluated": (judge_data or {}).get("evaluated_count", 0),
    }
    return GateDecision(passed=len(reasons) == 0, mode="diff", reasons=reasons, metrics=metrics)


def render_run_markdown(run_dir: Path, decision: GateDecision) -> str:
    run_dir = Path(run_dir).resolve()
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    status = "PASS" if decision.passed else "FAIL"
    m = decision.metrics
    lines = [
        f"## UI Audit Summary ({status})",
        "",
        f"- **Target:** `{manifest.get('target', {}).get('name', 'unknown')}` (`git {manifest.get('git_sha') or 'n/a'}`)",
        f"- **Coverage:** {m['checkpoints']} checkpoints · engines: {', '.join(manifest.get('browser_engines', [manifest.get('browser_engine', 'chromium')]))}",
        f"- **Mechanical:** **{m['blockers']} blockers**, {m['warnings']} warnings, {m['info']} info (shadow)",
        f"- **Chrome Footprint:** mean {m['mean_chrome_pct']}%, max {m['max_chrome_pct']}%",
    ]
    if m.get("vlm_evaluated"):
        lines.append(f"- **VLM Review:** {m['vlm_evaluated']} screens judged ({m['vlm_blockers']} blockers)")
    if decision.reasons:
        lines.append("")
        lines.append("### Gate Failures")
        for r in decision.reasons:
            lines.append(f"- {r}")

    # Highlight top worst checkpoints
    flagged = [
        c for c in manifest.get("checkpoints", [])
        if c.get("counts", {}).get("blocker", 0) or c.get("counts", {}).get("warning", 0)
    ]
    flagged.sort(key=lambda c: (-c["counts"].get("blocker", 0), -c["counts"].get("warning", 0)))
    if flagged:
        lines.extend(["", "### Top Flagged Checkpoints", "", "| Viewport | Checkpoint | Chrome % | Blockers | Warnings |", "|---|---|---:|---:|---:|"])
        for c in flagged[:10]:
            lines.append(
                f"| `{c['viewport']}` | `{c['step_slug']}` | {c['chrome_area_ratio']*100:.1f}% | "
                f"{c['counts'].get('blocker', 0)} | {c['counts'].get('warning', 0)} |"
            )
    return "\n".join(lines) + "\n"


def render_diff_markdown(diff_data: dict[str, Any], decision: GateDecision, judge_data: dict[str, Any] | None = None) -> str:
    status = "PASS" if decision.passed else "FAIL"
    m = decision.metrics
    lines = [
        f"## UI Audit Diff Gate ({status})",
        "",
        f"- **Compare:** `{diff_data.get('base_sha') or 'base'}` → `{diff_data.get('head_sha') or 'head'}`",
        f"- **Visual Changes:** {m['changed_screenshots']}/{m['total_checkpoints']} screenshots changed",
        f"- **Regressions:** **+{m['new_blockers']} blockers**, +{m['new_warnings']} warnings, -{m['resolved']} resolved",
        f"- **Worst Chrome Growth:** +{m['worst_chrome_delta_pct']:.1f}pp ({m['worst_chrome_screen'] or 'none'})",
    ]
    if judge_data:
        fc = judge_data.get("finding_counts", {})
        lines.append(
            f"- **VLM Diff Review ({judge_data.get('model') or judge_data.get('provider')}):** "
            f"{judge_data.get('evaluated_count', 0)} screens · {fc.get('blocker', 0)} blockers, "
            f"{fc.get('warning', 0)} warnings, {fc.get('nit', 0)} nits"
        )
    if decision.reasons:
        lines.append("")
        lines.append("### Gate Failures")
        for r in decision.reasons:
            lines.append(f"- {r}")

    reg_pairs = [p for p in diff_data.get("pairs", []) if p.get("new_findings")]
    if reg_pairs:
        lines.extend(["", "### Newly Introduced Mechanical Findings", "", "| Viewport | Checkpoint | Chrome Δ | New Findings |", "|---|---|---:|---|"])
        for p in reg_pairs[:12]:
            delta = f"{p['chrome_delta_pct']:+.1f}pp" if p.get("chrome_delta_pct") is not None else "new"
            summary = "; ".join(f"{f['severity']}:{f['code']}" for f in p["new_findings"][:3])
            lines.append(f"| `{p['viewport']}` | `{p['step_slug']}` | {delta} | {summary} |")

    if judge_data:
        vlm_hits = [r for r in judge_data.get("results", []) if r.get("findings")]
        if vlm_hits:
            lines.extend(["", "### VLM Review Highlights", ""])
            for r in vlm_hits[:8]:
                f0 = r["findings"][0]
                lines.append(
                    f"- **`{r['viewport']}/{r['step_slug']}`** ({r.get('overall_score', '-')}/5): "
                    f"[{f0['severity']}] {f0['observation']}"
                )
    return "\n".join(lines) + "\n"
