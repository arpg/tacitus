"""Canary Bug Calibration Suite: 1 clean baseline + 8 synthetic UX defects.

Verifies empirically that mechanical checks (and optionally the Qwen4 VLM judge)
catch real UX bugs with high recall and zero false positives on clean UI.
"""
from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

from ..config_loader import ViewportSpec, load_rubric, load_thresholds
from ..engine import run_audit
from ..journeys import load_journeys
from ..judge import VLMProvider, judge_run_bundle
from ..targets import UrlTarget


@dataclass(frozen=True)
class CanaryCase:
    id: str
    description: str
    expected_codes: tuple[str, ...]
    expect_clean: bool
    html: str


_BASE_STYLE = """
  * { box-sizing: border-box; }
  body { margin: 0; font: 16px/1.45 -apple-system, BlinkMacSystemFont, sans-serif; color: #111827; background: #ffffff; }
  header { height: 56px; background: #111827; color: #ffffff; display: flex; align-items: center; padding: 0 16px; font-weight: 600; }
  main { padding: 16px; min-height: 600px; }
  h1 { margin: 0 0 12px; font-size: 22px; color: #111827; }
  p { margin: 0 0 14px; color: #1f2937; }
  button { min-width: 48px; min-height: 44px; padding: 10px 16px; font-size: 16px; border-radius: 8px;
           border: 1px solid #1f2937; background: #1d4ed8; color: #ffffff; cursor: pointer; }
  input { min-height: 44px; font-size: 16px; padding: 8px 12px; border: 1px solid #4b5563; border-radius: 8px; width: 100%; }
"""


def _page(body: str, extra_css: str = "") -> str:
    return (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<style>{_BASE_STYLE}\n{extra_css}</style></head><body>{body}</body></html>"
    )


CANARY_CASES: list[CanaryCase] = [
    CanaryCase(
        id="clean_baseline",
        description="Clean accessible mobile screen with comfortable chrome, contrast, and touch targets.",
        expected_codes=(),
        expect_clean=True,
        html=_page(
            "<header>Clean App</header>"
            "<main><h1>Inbox Summary</h1>"
            "<p>Everything is readable, spacious, and easy to tap on mobile.</p>"
            "<label for='note'>Quick note</label>"
            "<input id='note' type='text' placeholder='Type a reply'>"
            "<div style='margin-top:16px'><button type='button'>Save Draft</button></div></main>"
        ),
    ),
    CanaryCase(
        id="bloated_chrome",
        description="Menus and header consume ~60% of the mobile viewport height.",
        expected_codes=("chrome_area_exceeded",),
        expect_clean=False,
        html=_page(
            "<header>Top Bar</header>"
            "<nav aria-label='Mega Menu'><ul><li>Home</li><li>Settings</li><li>Reports</li><li>Help</li></ul></nav>"
            "<main><h1>Content</h1><p>Barely any vertical space left for reading.</p></main>",
            extra_css="header { height: 140px; } nav { height: 380px; background: #1f2937; color: #fff; padding: 16px; }",
        ),
    ),
    CanaryCase(
        id="horizontal_overflow",
        description="Wide uncontained element forces horizontal overflow on 390px phone.",
        expected_codes=("root_horizontal_overflow",),
        expect_clean=False,
        html=_page(
            "<header>App</header>"
            "<main><h1>Wide Table</h1><div style='width:680px;background:#e5e7eb;padding:12px;'>Wide unscrollable row overflowing 390px viewport</div></main>"
        ),
    ),
    CanaryCase(
        id="occluded_cta",
        description="Fixed floating banner covers the center of the primary action button.",
        expected_codes=("control_occluded",),
        expect_clean=False,
        html=_page(
            "<header>App</header>"
            "<main><h1>Confirm</h1>"
            "<button id='cta' type='button'>Submit Order</button>"
            "<div id='banner'>Floating cookie/status banner blocking CTA</div></main>",
            extra_css=(
                "#cta { position: fixed; top: 180px; left: 20px; width: 180px; height: 48px; z-index: 1; }"
                "#banner { position: fixed; top: 170px; left: 10px; width: 240px; height: 70px; "
                "background: #b91c1c; color: #fff; padding: 12px; z-index: 10; }"
            ),
        ),
    ),
    CanaryCase(
        id="tiny_touch_targets",
        description="Compact 20x20px mobile buttons fail touch target minimums.",
        expected_codes=("small_touch_target",),
        expect_clean=False,
        html=_page(
            "<header>App</header>"
            "<main><h1>Toolbar</h1>"
            "<button id='tiny1' type='button' aria-label='Edit'>E</button>"
            "<button id='tiny2' type='button' aria-label='Share'>S</button></main>",
            extra_css="button { min-width: 0; min-height: 0; width: 20px; height: 20px; padding: 0; font-size: 11px; margin-right: 12px; }",
        ),
    ),
    CanaryCase(
        id="ios_zoom_input",
        description="Mobile text input uses 12px font size, triggering iOS Safari auto-zoom.",
        expected_codes=("mobile_input_zoom_risk",),
        expect_clean=False,
        html=_page(
            "<header>App</header>"
            "<main><h1>Search</h1><label for='q'>Query</label><input id='q' type='text' placeholder='Search...'></main>",
            extra_css="input { font-size: 12px; }",
        ),
    ),
    CanaryCase(
        id="clipped_modal",
        description="Open dialog overflows viewport width and lacks any close button.",
        expected_codes=("dialog_clipped", "dialog_no_close_control"),
        expect_clean=False,
        html=_page(
            "<header>App</header><main><h1>Background</h1></main>"
            "<dialog open aria-label='Broken Modal'><h2>Wide Dialog</h2><p>Extends off the right edge with no Close button.</p></dialog>",
            extra_css="dialog { width: 520px; left: 40px; margin: 0; top: 120px; border: 2px solid #111; background: #fff; padding: 16px; }",
        ),
    ),
    CanaryCase(
        id="low_contrast_text",
        description="Light gray text on white background violates WCAG 2.1 AA contrast.",
        expected_codes=("low_color_contrast",),
        expect_clean=False,
        html=_page(
            "<header>App</header>"
            "<main><h1>Subtle Notice</h1><p id='faint'>This important instruction is nearly invisible light gray text.</p></main>",
            extra_css="#faint { color: #c4c4c4; background: #ffffff; }",
        ),
    ),
    CanaryCase(
        id="collapsed_button_wrap",
        description="Narrow column crushes a short 2-word button into 4 stacked lines.",
        expected_codes=("short_control_wrapped",),
        expect_clean=False,
        html=_page(
            "<header>App</header>"
            "<main><h1>Crushed Column</h1>"
            "<div style='width:48px'><button type='button'>Schedule New Call Now</button></div></main>",
            extra_css="button { width: 48px; min-width: 0; padding: 4px; font-size: 14px; line-height: 1.2; overflow-wrap: break-word; }",
        ),
    ),
]


def run_calibration(
    out_dir: Path,
    *,
    provider: VLMProvider | None = None,
    rubric: dict[str, Any] | None = None,
    concurrency: int = 2,
) -> dict[str, Any]:
    """Run all canary cases and measure mechanical (and optional VLM) recall & precision."""
    out_dir = Path(out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    case_map = {c.id: c for c in CANARY_CASES}

    class CanaryHandler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            cid = self.path.strip("/")
            case = case_map.get(cid)
            if case is None:
                self.send_response(404)
                self.end_headers()
                return
            body = case.html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = HTTPServer(("127.0.0.1", 0), CanaryHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base_url = f"http://127.0.0.1:{srv.server_address[1]}"
    vp = [
        ViewportSpec(
            name="phone",
            label="Calibration Phone (390×844)",
            width=390,
            height=844,
            device_scale_factor=2,
            is_mobile=True,
            has_touch=True,
            category="mobile",
        )
    ]
    journeys = load_journeys(only=["j1_landing"])
    thresholds = load_thresholds()
    rubric = rubric or load_rubric()

    results: list[dict[str, Any]] = []
    mech_expected_total = 0
    mech_caught_total = 0
    clean_false_positives = 0
    vlm_bug_total = 0
    vlm_bug_caught = 0
    vlm_clean_ok = True

    try:
        for case in CANARY_CASES:
            c_dir = out_dir / case.id
            run_audit(
                target=UrlTarget(f"{base_url}/{case.id}", name=case.id),
                viewports=vp,
                journeys=journeys,
                out_dir=c_dir,
                thresholds=thresholds,
            )
            manifest = json.loads((c_dir / "manifest.json").read_text(encoding="utf-8"))
            cp = manifest["checkpoints"][0]
            checks = json.loads((c_dir / cp["rel_dir"] / "checks.json").read_text(encoding="utf-8"))
            found_codes = {f["code"] for f in checks.get("findings", [])}
            non_info = [f for f in checks.get("findings", []) if f["severity"] in ("blocker", "warning")]

            if case.expect_clean:
                mech_ok = len(non_info) == 0
                clean_false_positives += len(non_info)
                missing_codes: list[str] = []
            else:
                mech_expected_total += len(case.expected_codes)
                caught = [c for c in case.expected_codes if c in found_codes]
                missing_codes = [c for c in case.expected_codes if c not in found_codes]
                mech_caught_total += len(caught)
                mech_ok = len(missing_codes) == 0

            vlm_entry = None
            if provider is not None:
                jr = judge_run_bundle(c_dir, provider=provider, rubric=rubric, concurrency=concurrency)
                r0 = (jr.get("results") or [{}])[0]
                vlm_findings = r0.get("findings", [])
                flagged = r0.get("verdict") in ("warn", "fail") or len(vlm_findings) > 0
                if case.expect_clean:
                    vlm_clean_ok = vlm_clean_ok and (r0.get("verdict") == "pass" or not any(f["severity"] == "blocker" for f in vlm_findings))
                else:
                    vlm_bug_total += 1
                    if flagged:
                        vlm_bug_caught += 1
                vlm_entry = {
                    "verdict": r0.get("verdict"),
                    "overall_score": r0.get("overall_score"),
                    "finding_count": len(vlm_findings),
                    "summary": r0.get("summary", ""),
                }

            results.append(
                {
                    "id": case.id,
                    "description": case.description,
                    "expect_clean": case.expect_clean,
                    "expected_codes": list(case.expected_codes),
                    "found_codes": sorted(found_codes),
                    "missing_codes": missing_codes,
                    "mechanical_pass": mech_ok,
                    "vlm": vlm_entry,
                }
            )
    finally:
        srv.shutdown()
        srv.server_close()

    summary = {
        "total_cases": len(CANARY_CASES),
        "mechanical_recall": round(mech_caught_total / max(1, mech_expected_total), 3),
        "mechanical_caught": mech_caught_total,
        "mechanical_expected": mech_expected_total,
        "clean_baseline_false_positives": clean_false_positives,
        "all_mechanical_passed": all(r["mechanical_pass"] for r in results),
        "vlm_enabled": provider is not None,
        "vlm_recall": round(vlm_bug_caught / max(1, vlm_bug_total), 3) if provider else None,
        "vlm_clean_baseline_ok": vlm_clean_ok if provider else None,
        "cases": results,
    }
    (out_dir / "calibration.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary
