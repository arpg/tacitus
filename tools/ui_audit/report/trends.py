"""Append-only baseline trend tracking (JSONL history + self-contained SVG trend chart)."""
from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any


def summarize_for_trend(run_dir: Path, label: str | None = None) -> dict[str, Any]:
    run_dir = Path(run_dir).resolve()
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    cps = manifest.get("checkpoints", [])
    chrome_vals = [float(c.get("chrome_area_ratio", 0.0)) * 100 for c in cps]

    judge_path = run_dir / "judge.json"
    vlm_mean = None
    vlm_blockers = 0
    if judge_path.is_file():
        jd = json.loads(judge_path.read_text(encoding="utf-8"))
        scores = [float(r["overall_score"]) for r in jd.get("results", []) if r.get("status") == "ok" and r.get("overall_score")]
        if scores:
            vlm_mean = round(sum(scores) / len(scores), 2)
        vlm_blockers = jd.get("finding_counts", {}).get("blocker", 0)

    return {
        "timestamp": manifest.get("finished_at") or manifest.get("started_at"),
        "git_sha": manifest.get("git_sha") or "local",
        "label": label or manifest.get("git_sha") or run_dir.name,
        "target": manifest.get("target", {}).get("name", "unknown"),
        "checkpoints": manifest.get("checkpoint_count", 0),
        "blockers": manifest.get("totals", {}).get("blocker", 0),
        "warnings": manifest.get("totals", {}).get("warning", 0),
        "mean_chrome_pct": round(sum(chrome_vals) / len(chrome_vals), 1) if chrome_vals else 0.0,
        "max_chrome_pct": round(max(chrome_vals), 1) if chrome_vals else 0.0,
        "vlm_mean_score": vlm_mean,
        "vlm_blockers": vlm_blockers,
    }


def append_trend(run_dir: Path, history_file: Path, *, label: str | None = None) -> dict[str, Any]:
    history_file = Path(history_file).resolve()
    history_file.parent.mkdir(parents=True, exist_ok=True)
    record = summarize_for_trend(run_dir, label=label)
    with history_file.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record) + "\n")
    return record


def load_trend_history(history_file: Path) -> list[dict[str, Any]]:
    history_file = Path(history_file).resolve()
    if not history_file.is_file():
        return []
    rows = []
    for line in history_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            rows.append(json.loads(line))
    return rows


def _svg_line_chart(title: str, labels: list[str], values: list[float], color: str, unit: str = "") -> str:
    w, h, pad = 540, 180, 32
    max_v = max(values) if values else 1.0
    max_v = max(max_v, 1.0)
    n = len(values)
    pts = []
    for i, v in enumerate(values):
        x = pad + (i / max(1, n - 1)) * (w - 2 * pad) if n > 1 else w / 2
        y = h - pad - (v / max_v) * (h - 2 * pad)
        pts.append((x, y, v, labels[i]))

    poly = " ".join(f"{x:.1f},{y:.1f}" for x, y, _, _ in pts)
    dots = "".join(
        f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4" fill="{color}"><title>{html.escape(lbl)}: {v}{unit}</title></circle>'
        for x, y, v, lbl in pts
    )
    return (
        f'<div class="chart"><h3>{html.escape(title)}</h3>'
        f'<svg viewBox="0 0 {w} {h}" width="100%" height="180">'
        f'<line x1="{pad}" y1="{h-pad}" x2="{w-pad}" y2="{h-pad}" stroke="#2a3140"/>'
        f'<line x1="{pad}" y1="{pad}" x2="{pad}" y2="{h-pad}" stroke="#2a3140"/>'
        f'<polyline fill="none" stroke="{color}" stroke-width="2.5" points="{poly}"/>'
        f'{dots}'
        f'<text x="{pad}" y="18" fill="#98a2b3" font-size="11">max: {max_v:.1f}{unit}</text>'
        f'</svg></div>'
    )


def write_trend_report(history_file: Path, out_html: Path) -> Path:
    rows = load_trend_history(history_file)
    out_html = Path(out_html).resolve()
    out_html.parent.mkdir(parents=True, exist_ok=True)
    labels = [str(r.get("label") or r.get("git_sha") or i) for i, r in enumerate(rows)]

    charts = [
        _svg_line_chart("Mean Chrome Footprint (%)", labels, [float(r.get("mean_chrome_pct", 0)) for r in rows], "#3b82f6", "%"),
        _svg_line_chart("Max Chrome Footprint (%)", labels, [float(r.get("max_chrome_pct", 0)) for r in rows], "#60a5fa", "%"),
        _svg_line_chart("Mechanical Blockers", labels, [float(r.get("blockers", 0)) for r in rows], "#f04438"),
        _svg_line_chart("Mechanical Warnings", labels, [float(r.get("warnings", 0)) for r in rows], "#f79009"),
    ]

    table_rows = "".join(
        f"<tr><td>{html.escape(str(r.get('timestamp', ''))[:19])}</td>"
        f"<td><code>{html.escape(str(r.get('label', '')))}</code></td>"
        f"<td>{r.get('checkpoints', 0)}</td>"
        f"<td>{r.get('mean_chrome_pct', 0)}% / {r.get('max_chrome_pct', 0)}%</td>"
        f"<td>{r.get('blockers', 0)}</td><td>{r.get('warnings', 0)}</td>"
        f"<td>{r.get('vlm_mean_score') if r.get('vlm_mean_score') is not None else '-'}</td></tr>"
        for r in reversed(rows)
    )

    doc = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>UI Audit Trends</title>
<style>
body {{ margin:0; padding:24px; background:#0f1117; color:#e6ebf5; font:14px/1.45 -apple-system,sans-serif; }}
.charts {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(360px,1fr)); gap:16px; margin-bottom:24px; }}
.chart {{ background:#181c25; border:1px solid #2a3140; border-radius:10px; padding:12px 16px; }}
h3 {{ margin:0 0 8px; font-size:14px; }}
table {{ width:100%; border-collapse:collapse; background:#181c25; border:1px solid #2a3140; border-radius:10px; overflow:hidden; }}
th, td {{ padding:8px 12px; border-bottom:1px solid #2a3140; text-align:left; font-size:13px; }}
th {{ background:#131720; color:#98a2b3; }}
</style></head><body>
<h1>UI Audit Baseline Trends ({len(rows)} runs)</h1>
<div class="charts">{"".join(charts)}</div>
<table><thead><tr><th>Timestamp</th><th>Label</th><th>Checkpoints</th><th>Chrome (Mean/Max)</th><th>Blockers</th><th>Warnings</th><th>VLM Avg</th></tr></thead>
<tbody>{table_rows}</tbody></table>
</body></html>"""
    out_html.write_text(doc, encoding="utf-8")
    return out_html
