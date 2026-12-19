"""Self-contained static HTML contact sheet & interactive overlay viewer."""
from __future__ import annotations

import html
import json
import os
from pathlib import Path
from typing import Any


def _rel_img(from_file: Path, target_img: Path) -> str:
    return os.path.relpath(target_img, from_file.parent).replace(os.sep, "/")


def _svg_overlays(dom_metrics: dict[str, Any], checks: dict[str, Any]) -> str:
    vp = dom_metrics.get("viewport") or {"width": 1, "height": 1}
    vw, vh = max(1, vp["width"]), max(1, vp["height"])
    parts = [f'<svg class="overlay" viewBox="0 0 {vw} {vh}" preserveAspectRatio="none">']

    # Chrome regions (blue)
    for r in dom_metrics.get("chrome", {}).get("regions", []):
        rc = r["rect"]
        parts.append(
            f'<rect class="ov-chrome" x="{rc["x"]}" y="{rc["y"]}" width="{rc["width"]}" height="{rc["height"]}">'
            f'<title>Chrome: {html.escape(r["selector"])} ({r["area_ratio"]*100:.1f}%)</title></rect>'
        )

    # Unobstructed content region (green)
    content = dom_metrics.get("content") or {}
    urect = content.get("unobstructed_rect")
    if urect:
        parts.append(
            f'<rect class="ov-content" x="{urect["x"]}" y="{urect["y"]}" '
            f'width="{urect["width"]}" height="{urect["height"]}">'
            f'<title>Unobstructed content: {urect["width"]:.0f}×{urect["height"]:.0f}px</title></rect>'
        )

    # Mechanical violations (red/amber)
    for f in checks.get("findings", []):
        rc = f.get("rect")
        if not rc:
            continue
        cls = "ov-blocker" if f["severity"] == "blocker" else "ov-warning"
        parts.append(
            f'<rect class="ov-finding {cls}" x="{rc["x"]}" y="{rc["y"]}" '
            f'width="{rc["width"]}" height="{rc["height"]}">'
            f'<title>[{html.escape(f["severity"])}] {html.escape(f["message"])}</title></rect>'
        )

    parts.append("</svg>")
    return "".join(parts)


_STYLE = """
:root { --bg: #0f1117; --card: #181c25; --border: #2a3140; --text: #e6ebf5; --muted: #98a2b3;
        --red: #f04438; --amber: #f79009; --green: #12b76a; --blue: #3b82f6; }
* { box-sizing: border-box; }
body { margin: 0; font: 14px/1.45 -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
       background: var(--bg); color: var(--text); }
header.top { position: sticky; top: 0; z-index: 20; background: #131720ee; backdrop-filter: blur(8px);
             border-bottom: 1px solid var(--border); padding: 12px 20px; display: flex; flex-wrap: wrap;
             gap: 12px; align-items: center; justify-content: space-between; }
h1 { margin: 0; font-size: 16px; }
.meta { color: var(--muted); font-size: 12px; }
.controls { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }
select, label.tog { background: var(--card); border: 1px solid var(--border); color: var(--text);
                    padding: 5px 10px; border-radius: 6px; font-size: 12px; cursor: pointer; }
.summary { display: flex; gap: 10px; flex-wrap: wrap; padding: 14px 20px 4px; }
.pill { padding: 4px 10px; border-radius: 999px; font-size: 12px; font-weight: 600;
        background: var(--card); border: 1px solid var(--border); }
.pill.blocker { border-color: var(--red); color: #fda29b; }
.pill.warning { border-color: var(--amber); color: #fec84b; }
.pill.ok { border-color: var(--green); color: #6ce9a6; }
.grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(380px, 1fr)); gap: 16px; padding: 16px 20px 40px; }
.card { background: var(--card); border: 1px solid var(--border); border-radius: 10px; overflow: hidden;
        display: flex; flex-direction: column; }
.card-head { padding: 10px 12px; border-bottom: 1px solid var(--border); display: flex; justify-content: space-between; gap: 8px; }
.card-title { font-weight: 600; font-size: 13px; }
.card-sub { color: var(--muted); font-size: 11px; margin-top: 2px; }
.badges { display: flex; gap: 6px; align-items: center; flex-wrap: wrap; padding: 8px 12px; background: #141821; }
.badge { font-size: 11px; padding: 2px 7px; border-radius: 4px; background: #232938; color: var(--text); }
.badge.blocker { background: #4a151b; color: #fda29b; }
.badge.warning { background: #472d0b; color: #fec84b; }
.badge.ok { background: #0f3a25; color: #6ce9a6; }
.stage { position: relative; background: #090b10; display: flex; justify-content: center; padding: 10px; }
.shot-wrap { position: relative; display: inline-block; max-width: 100%; line-height: 0; }
.shot-wrap img { display: block; max-width: 100%; max-height: 480px; width: auto; height: auto; border-radius: 4px;
                 border: 1px solid #2b3344; }
.shot-wrap svg.overlay { position: absolute; inset: 0; width: 100%; height: 100%; pointer-events: none; }
body.hide-chrome .ov-chrome { display: none; }
body.hide-content .ov-content { display: none; }
body.hide-findings .ov-finding { display: none; }
.ov-chrome { fill: rgba(59, 130, 246, 0.22); stroke: #3b82f6; stroke-width: 2; }
.ov-content { fill: rgba(18, 183, 106, 0.08); stroke: #12b76a; stroke-width: 2; stroke-dasharray: 6 4; }
.ov-blocker { fill: rgba(240, 68, 56, 0.20); stroke: #f04438; stroke-width: 3; }
.ov-warning { fill: rgba(247, 144, 9, 0.18); stroke: #f79009; stroke-width: 2.5; }
.findings { padding: 10px 12px; font-size: 12px; display: flex; flex-direction: column; gap: 6px; }
.f-row { padding: 6px 8px; border-radius: 6px; background: #121620; border-left: 3px solid var(--border); }
.f-row.blocker { border-left-color: var(--red); }
.f-row.warning { border-left-color: var(--amber); }
.f-row.vlm { border-left-color: var(--blue); }
.f-code { font-weight: 600; font-size: 11px; color: var(--muted); }
.pair-stage { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; padding: 10px; background: #090b10; }
.pair-col { text-align: center; }
.pair-col .cap { font-size: 11px; color: var(--muted); margin-bottom: 4px; }
.pair-col img { max-width: 100%; max-height: 360px; border-radius: 4px; border: 1px solid #2b3344; }
"""


def write_run_report(run_dir: Path, out_file: Path | None = None) -> Path:
    """Build a static self-contained HTML contact sheet for a single Run Bundle."""
    run_dir = Path(run_dir).resolve()
    out_file = (out_file or (run_dir / "report.html")).resolve()
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))

    judge_map: dict[tuple[str, str], dict[str, Any]] = {}
    judge_path = run_dir / "judge.json"
    judge_meta: dict[str, Any] | None = None
    if judge_path.is_file():
        judge_meta = json.loads(judge_path.read_text(encoding="utf-8"))
        for r in judge_meta.get("results", []):
            judge_map[(r["viewport"], r["step_slug"])] = r

    vp_names = sorted({c["viewport"] for c in manifest.get("checkpoints", [])})
    j_names = sorted({c["journey_id"] for c in manifest.get("checkpoints", [])})

    cards_html: list[str] = []
    for cp in manifest.get("checkpoints", []):
        cp_dir = run_dir / cp["rel_dir"]
        dom_metrics = json.loads((cp_dir / "dom_metrics.json").read_text(encoding="utf-8"))
        checks = json.loads((cp_dir / "checks.json").read_text(encoding="utf-8"))
        img_src = _rel_img(out_file, cp_dir / "screen.png")
        overlay_svg = _svg_overlays(dom_metrics, checks)

        b_cnt = checks["counts"].get("blocker", 0)
        w_cnt = checks["counts"].get("warning", 0)
        sev_tag = "blocker" if b_cnt else ("warning" if w_cnt else "ok")
        chrome_pct = round(float(dom_metrics.get("chrome", {}).get("area_ratio", 0.0)) * 100, 1)
        content_pct = round(
            float((dom_metrics.get("content") or {}).get("unobstructed_area_ratio") or 0.0) * 100, 1
        )
        ov_x = dom_metrics.get("root_overflow_x_px", 0)

        f_rows: list[str] = []
        for f in checks.get("findings", []):
            f_rows.append(
                f'<div class="f-row {html.escape(f["severity"])}">'
                f'<div class="f-code">{html.escape(f["severity"].upper())} · {html.escape(f["check_id"])}.{html.escape(f["code"])}</div>'
                f'<div>{html.escape(f["message"])}</div></div>'
            )

        jr = judge_map.get((cp["viewport"], cp["step_slug"]))
        vlm_badge = ""
        if jr:
            vlm_badge = f'<span class="badge">VLM {jr.get("overall_score", "-")}/5 ({html.escape(str(jr.get("verdict", "")))})</span>'
            if jr.get("summary"):
                f_rows.append(
                    f'<div class="f-row vlm"><div class="f-code">VLM SUMMARY ({html.escape(str(jr.get("model") or jr.get("provider")))})</div>'
                    f'<div>{html.escape(jr["summary"])}</div></div>'
                )
            for vf in jr.get("findings", []):
                f_rows.append(
                    f'<div class="f-row vlm"><div class="f-code">VLM {html.escape(vf["severity"].upper())} · {html.escape(vf["criterion"])}</div>'
                    f'<div>{html.escape(vf["observation"])}</div>'
                    f'<div class="card-sub">Fix: {html.escape(vf["suggested_fix"])}</div></div>'
                )

        if not f_rows:
            f_rows.append('<div class="card-sub">No mechanical or VLM issues flagged.</div>')

        cards_html.append(
            f'<article class="card" data-vp="{html.escape(cp["viewport"])}" '
            f'data-journey="{html.escape(cp["journey_id"])}" data-sev="{sev_tag}">'
            f'<div class="card-head"><div><div class="card-title">{html.escape(cp["viewport"])} · {html.escape(cp["step_slug"])}</div>'
            f'<div class="card-sub">{html.escape(cp.get("description", ""))}</div></div></div>'
            f'<div class="badges">'
            f'<span class="badge">Chrome {chrome_pct}%</span>'
            f'<span class="badge">Content {content_pct}%</span>'
            f'<span class="badge">OverflowX {ov_x}px</span>'
            f'<span class="badge {"blocker" if b_cnt else "ok"}">{b_cnt} blockers</span>'
            f'<span class="badge {"warning" if w_cnt else "ok"}">{w_cnt} warnings</span>'
            f'{vlm_badge}'
            f'</div>'
            f'<div class="stage"><div class="shot-wrap"><img src="{html.escape(img_src)}" loading="lazy" alt="{html.escape(cp["step_slug"])}">{overlay_svg}</div></div>'
            f'<div class="findings">{"".join(f_rows)}</div>'
            f'</article>'
        )

    totals = manifest.get("totals", {})
    vp_opts = "".join(f'<option value="{html.escape(v)}">{html.escape(v)}</option>' for v in vp_names)
    j_opts = "".join(f'<option value="{html.escape(j)}">{html.escape(j)}</option>' for j in j_names)
    vlm_pill = (
        f'<span class="pill">VLM ({html.escape(str(judge_meta.get("provider")))}): {judge_meta.get("evaluated_count", 0)} judged</span>'
        if judge_meta
        else '<span class="pill">VLM: not run yet</span>'
    )

    doc = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>UI Audit Report · {html.escape(manifest.get("target", {}).get("name", ""))}</title>
<style>{_STYLE}</style></head>
<body class="hide-content">
<header class="top">
  <div>
    <h1>UI Audit Contact Sheet · {html.escape(manifest.get("target", {}).get("name", "target"))}</h1>
    <div class="meta">git {html.escape(str(manifest.get("git_sha") or "n/a"))} · {html.escape(str(manifest.get("browser_engine")))} · {manifest.get("checkpoint_count", 0)} checkpoints in {manifest.get("elapsed_s", 0)}s</div>
  </div>
  <div class="controls">
    <select id="f-vp"><option value="">All viewports</option>{vp_opts}</select>
    <select id="f-j"><option value="">All journeys</option>{j_opts}</select>
    <select id="f-sev"><option value="">All severities</option><option value="issues">Issues only</option><option value="blocker">Blockers only</option></select>
    <label class="tog"><input type="checkbox" id="t-chrome" checked> Chrome overlay</label>
    <label class="tog"><input type="checkbox" id="t-content"> Content box</label>
    <label class="tog"><input type="checkbox" id="t-findings" checked> Violations</label>
  </div>
</header>
<div class="summary">
  <span class="pill {"blocker" if totals.get("blocker") else "ok"}">Blockers: {totals.get("blocker", 0)}</span>
  <span class="pill {"warning" if totals.get("warning") else "ok"}">Warnings: {totals.get("warning", 0)}</span>
  <span class="pill">Info: {totals.get("info", 0)}</span>
  {vlm_pill}
</div>
<main class="grid">{"".join(cards_html)}</main>
<script>
const vp = document.getElementById('f-vp'), jr = document.getElementById('f-j'), sv = document.getElementById('f-sev');
function applyFilters() {{
  document.querySelectorAll('.card').forEach((c) => {{
    const okVp = !vp.value || c.dataset.vp === vp.value;
    const okJ = !jr.value || c.dataset.journey === jr.value;
    const okS = !sv.value || (sv.value === 'issues' ? c.dataset.sev !== 'ok' : c.dataset.sev === 'blocker');
    c.style.display = (okVp && okJ && okS) ? '' : 'none';
  }});
}}
[vp, jr, sv].forEach((el) => el.addEventListener('change', applyFilters));
document.getElementById('t-chrome').addEventListener('change', (e) => document.body.classList.toggle('hide-chrome', !e.target.checked));
document.getElementById('t-content').addEventListener('change', (e) => document.body.classList.toggle('hide-content', !e.target.checked));
document.getElementById('t-findings').addEventListener('change', (e) => document.body.classList.toggle('hide-findings', !e.target.checked));
</script>
</body></html>"""
    out_file.write_text(doc, encoding="utf-8")
    return out_file


def write_diff_report(
    base_dir: Path,
    head_dir: Path,
    diff_data: dict[str, Any],
    out_file: Path,
    judge_data: dict[str, Any] | None = None,
) -> Path:
    """Build a static side-by-side BEFORE/AFTER comparison report."""
    base_dir = Path(base_dir).resolve()
    head_dir = Path(head_dir).resolve()
    out_file = Path(out_file).resolve()
    out_file.parent.mkdir(parents=True, exist_ok=True)

    judge_map = {
        (r["viewport"], r["step_slug"]): r for r in (judge_data or {}).get("results", [])
    }

    cards: list[str] = []
    for item in diff_data.get("pairs", []):
        head_img = _rel_img(out_file, head_dir / item["head_rel_dir"] / "screen.png")
        base_img = (
            _rel_img(out_file, base_dir / item["base_rel_dir"] / "screen.png")
            if item.get("base_rel_dir")
            else None
        )
        new_f = item.get("new_findings", [])
        res_f = item.get("resolved_findings", [])
        sev = "blocker" if any(f["severity"] == "blocker" for f in new_f) else ("warning" if new_f else "ok")
        delta = item.get("chrome_delta_pct")
        delta_txt = f"{delta:+.1f}%" if delta is not None else "new"

        rows = [
            f'<div class="f-row {html.escape(f["severity"])}"><div class="f-code">NEW {html.escape(f["severity"].upper())} · {html.escape(f["check_id"])}.{html.escape(f["code"])}</div><div>{html.escape(f["message"])}</div></div>'
            for f in new_f
        ]
        jr = judge_map.get((item["viewport"], item["step_slug"]))
        if jr:
            rows.append(
                f'<div class="f-row vlm"><div class="f-code">VLM DIFF ({jr.get("overall_score", "-")}/5 · {html.escape(str(jr.get("verdict", "")))})</div>'
                f'<div>{html.escape(str(jr.get("summary", "")))}</div></div>'
            )
            for vf in jr.get("findings", []):
                rows.append(
                    f'<div class="f-row vlm"><div class="f-code">VLM {html.escape(vf["severity"].upper())} · {html.escape(vf["criterion"])}</div>'
                    f'<div>{html.escape(vf["observation"])}</div></div>'
                )
        if not rows:
            rows.append('<div class="card-sub">No new regressions detected.</div>')

        base_col = (
            f'<div class="pair-col"><div class="cap">BEFORE ({item.get("base_chrome_pct")}% chrome)</div><img src="{html.escape(base_img)}" loading="lazy"></div>'
            if base_img
            else '<div class="pair-col"><div class="cap">BEFORE</div><div class="card-sub">(new checkpoint)</div></div>'
        )
        head_col = f'<div class="pair-col"><div class="cap">AFTER ({item.get("head_chrome_pct")}% chrome)</div><img src="{html.escape(head_img)}" loading="lazy"></div>'

        cards.append(
            f'<article class="card" data-sev="{sev}" data-changed="{1 if item.get("screenshot_changed") else 0}">'
            f'<div class="card-head"><div><div class="card-title">{html.escape(item["viewport"])} · {html.escape(item["step_slug"])}</div>'
            f'<div class="card-sub">{html.escape(item.get("description", ""))}</div></div></div>'
            f'<div class="badges">'
            f'<span class="badge">Chrome Δ {delta_txt}</span>'
            f'<span class="badge {"warning" if item.get("screenshot_changed") else "ok"}">{"Changed" if item.get("screenshot_changed") else "Identical"}</span>'
            f'<span class="badge {"blocker" if new_f else "ok"}">+{len(new_f)} new</span>'
            f'<span class="badge ok">-{len(res_f)} resolved</span>'
            f'</div>'
            f'<div class="pair-stage">{base_col}{head_col}</div>'
            f'<div class="findings">{"".join(rows)}</div>'
            f'</article>'
        )

    rc = diff_data.get("regression_counts", {})
    doc = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>UI Audit Diff Report</title><style>{_STYLE}</style></head>
<body>
<header class="top">
  <div>
    <h1>UI Audit Diff · {html.escape(str(diff_data.get("base_sha") or "base"))} → {html.escape(str(diff_data.get("head_sha") or "head"))}</h1>
    <div class="meta">{diff_data.get("changed_screenshots", 0)}/{diff_data.get("total_checkpoints", 0)} screenshots changed</div>
  </div>
</header>
<div class="summary">
  <span class="pill {"blocker" if rc.get("blocker") else "ok"}">New Blockers: {rc.get("blocker", 0)}</span>
  <span class="pill {"warning" if rc.get("warning") else "ok"}">New Warnings: {rc.get("warning", 0)}</span>
  <span class="pill ok">Resolved: {diff_data.get("resolved_count", 0)}</span>
</div>
<main class="grid">{"".join(cards)}</main>
</body></html>"""
    out_file.write_text(doc, encoding="utf-8")
    return out_file
