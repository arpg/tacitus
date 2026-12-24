"""Built-in mechanical UX checks (chrome budget, overflow, occlusion, touch, typography, a11y, runtime)."""
from __future__ import annotations

from typing import Any

from .base import Check, Finding


def _severity(cfg: dict[str, Any], default: str = "warning") -> str:
    mode = str(cfg.get("mode", default)).lower()
    if mode == "shadow":
        return "info"
    return mode if mode in ("blocker", "warning", "info") else default


class ChromeBudgetCheck(Check):
    id = "chrome_budget"
    name = "Chrome-to-Content Viewport Budget"

    def evaluate(self, *, dom_metrics, runtime, meta, cfg) -> list[Finding]:
        findings: list[Finding] = []
        step = meta.get("step", "")
        for pat in cfg.get("skip_steps_matching", []):
            if pat in step:
                return findings
        if dom_metrics.get("has_open_dialog") or dom_metrics.get("has_active_drawer"):
            return findings

        sev = _severity(cfg, "warning")
        cat = meta.get("viewport", {}).get("category", "desktop")
        chrome_ratio = float(dom_metrics.get("chrome", {}).get("area_ratio", 0.0))
        max_ratio = float(cfg.get("max_chrome_area_ratio", {}).get(cat, 0.45))

        if chrome_ratio > max_ratio:
            findings.append(
                Finding(
                    check_id=self.id,
                    severity=sev,
                    code="chrome_area_exceeded",
                    message=(
                        f"Visible menus/chrome occupy {chrome_ratio * 100:.1f}% of the viewport "
                        f"(budget for {cat}: <= {max_ratio * 100:.0f}%)."
                    ),
                    evidence={
                        "chrome_area_ratio": chrome_ratio,
                        "max_chrome_area_ratio": max_ratio,
                        "chrome_regions": [
                            {"selector": r["selector"], "area_ratio": r["area_ratio"]}
                            for r in dom_metrics.get("chrome", {}).get("regions", [])
                        ],
                    },
                )
            )

        content = dom_metrics.get("content")
        if content and content.get("unobstructed_rect"):
            urect = content["unobstructed_rect"]
            min_h = float(cfg.get("min_content_height_px", {}).get(cat, 240))
            min_w = float(cfg.get("min_content_width_px", {}).get(cat, 260))
            if urect["height"] < min_h:
                findings.append(
                    Finding(
                        check_id=self.id,
                        severity=sev,
                        code="content_height_cramped",
                        message=(
                            f"Unobstructed primary content height is only {urect['height']:.0f}px "
                            f"(minimum for {cat}: {min_h:.0f}px)."
                        ),
                        selector=content.get("selector"),
                        rect=urect,
                        evidence={"unobstructed_height_px": urect["height"], "min_height_px": min_h},
                    )
                )
            if urect["width"] < min_w:
                findings.append(
                    Finding(
                        check_id=self.id,
                        severity=sev,
                        code="content_width_cramped",
                        message=(
                            f"Unobstructed primary content width is only {urect['width']:.0f}px "
                            f"(minimum for {cat}: {min_w:.0f}px)."
                        ),
                        selector=content.get("selector"),
                        rect=urect,
                        evidence={"unobstructed_width_px": urect["width"], "min_width_px": min_w},
                    )
                )

        return findings


class OverflowCheck(Check):
    id = "overflow"
    name = "Horizontal Overflow & Edge Clipping"

    def evaluate(self, *, dom_metrics, runtime, meta, cfg) -> list[Finding]:
        findings: list[Finding] = []
        sev = _severity(cfg, "blocker")
        tol_x = float(cfg.get("horizontal_tolerance_px", 2))

        root_ox = float(dom_metrics.get("root_overflow_x_px", 0.0))
        if root_ox > tol_x:
            findings.append(
                Finding(
                    check_id=self.id,
                    severity=sev,
                    code="root_horizontal_overflow",
                    message=f"Document overflows viewport horizontally by {root_ox:.0f}px.",
                    evidence={"root_overflow_x_px": root_ox},
                )
            )

        for dlg in dom_metrics.get("dialogs", []):
            if dlg.get("clipped_x") or dlg.get("clipped_y"):
                findings.append(
                    Finding(
                        check_id=self.id,
                        severity=sev,
                        code="dialog_clipped",
                        message=f"Open dialog '{dlg.get('name') or dlg.get('selector')}' extends outside the viewport.",
                        selector=dlg.get("selector"),
                        rect=dlg.get("rect"),
                        evidence={"clipped_x": dlg.get("clipped_x"), "clipped_y": dlg.get("clipped_y")},
                    )
                )
            if not dlg.get("has_close_affordance"):
                findings.append(
                    Finding(
                        check_id=self.id,
                        severity="warning" if sev == "blocker" else sev,
                        code="dialog_no_close_control",
                        message=f"Open dialog '{dlg.get('name') or dlg.get('selector')}' has no obvious Close/Cancel button.",
                        selector=dlg.get("selector"),
                        rect=dlg.get("rect"),
                    )
                )

        for el in dom_metrics.get("interactive", []):
            if el.get("clipped_x") or el.get("clipped_y"):
                findings.append(
                    Finding(
                        check_id=self.id,
                        severity=sev,
                        code="control_clipped",
                        message=(
                            f"Interactive control '{el.get('name') or el.get('selector')}' "
                            f"is clipped at the viewport edge."
                        ),
                        selector=el.get("selector"),
                        rect=el.get("visible_rect"),
                        evidence={"rect": el.get("rect"), "clipped_x": el.get("clipped_x"), "clipped_y": el.get("clipped_y")},
                    )
                )

        return findings


class OcclusionCheck(Check):
    id = "occlusion"
    name = "Control Occlusion & Overlap"

    @staticmethod
    def _overlap_area(a: dict[str, float], b: dict[str, float]) -> float:
        x1 = max(a["x"], b["x"])
        y1 = max(a["y"], b["y"])
        x2 = min(a["x"] + a["width"], b["x"] + b["width"])
        y2 = min(a["y"] + a["height"], b["y"] + b["height"])
        return max(0.0, x2 - x1) * max(0.0, y2 - y1)

    def evaluate(self, *, dom_metrics, runtime, meta, cfg) -> list[Finding]:
        findings: list[Finding] = []
        sev = _severity(cfg, "warning")
        items = dom_metrics.get("interactive", [])

        for el in items:
            if el.get("occluded"):
                findings.append(
                    Finding(
                        check_id=self.id,
                        severity=sev,
                        code="control_occluded",
                        message=(
                            f"Control '{el.get('name') or el.get('selector')}' center point is covered by "
                            f"'{el.get('occluded_by')}'."
                        ),
                        selector=el.get("selector"),
                        rect=el.get("visible_rect"),
                        evidence={"occluded_by": el.get("occluded_by")},
                    )
                )

        thresh = float(cfg.get("overlap_area_ratio_threshold", 0.25))
        seen_pairs: set[tuple[int, int]] = set()
        for i in range(len(items)):
            a = items[i]
            ra = a["visible_rect"]
            area_a = max(1.0, ra["width"] * ra["height"])
            for j in range(i + 1, len(items)):
                b = items[j]
                rb = b["visible_rect"]
                ov = self._overlap_area(ra, rb)
                if ov <= 0:
                    continue
                area_b = max(1.0, rb["width"] * rb["height"])
                smaller = min(area_a, area_b)
                if ov / smaller >= 0.95 and max(area_a, area_b) > smaller * 1.4:
                    continue
                if ov / smaller >= thresh and (i, j) not in seen_pairs:
                    seen_pairs.add((i, j))
                    findings.append(
                        Finding(
                            check_id=self.id,
                            severity=sev,
                            code="controls_overlapping",
                            message=(
                                f"Controls '{a.get('name') or a.get('selector')}' and "
                                f"'{b.get('name') or b.get('selector')}' overlap by {ov / smaller * 100:.0f}%."
                            ),
                            selector=a.get("selector"),
                            rect=ra,
                            evidence={"other_selector": b.get("selector"), "overlap_ratio": round(ov / smaller, 2)},
                        )
                    )
                    if len(seen_pairs) >= 8:
                        return findings

        return findings


class TouchTargetsCheck(Check):
    id = "touch_targets"
    name = "Touch & Pointer Target Size"

    def evaluate(self, *, dom_metrics, runtime, meta, cfg) -> list[Finding]:
        findings: list[Finding] = []
        sev = _severity(cfg, "warning")
        has_touch = bool(meta.get("viewport", {}).get("has_touch", False))
        min_w = float(cfg.get("min_touch_width_px", 40) if has_touch else cfg.get("min_pointer_size_px", 24))
        min_h = float(cfg.get("min_touch_height_px", 40) if has_touch else cfg.get("min_pointer_size_px", 24))
        tol = float(cfg.get("subpixel_tolerance_px", 0.5))
        ignore_inline = bool(cfg.get("ignore_inline_links", True))

        for el in dom_metrics.get("interactive", []):
            if ignore_inline and el.get("is_inline_link"):
                continue
            if el.get("tag") == "input" and el.get("type") in ("checkbox", "radio"):
                continue
            r = el["rect"]
            if r["width"] < min_w - tol or r["height"] < min_h - tol:
                findings.append(
                    Finding(
                        check_id=self.id,
                        severity=sev,
                        code="small_touch_target" if has_touch else "small_pointer_target",
                        message=(
                            f"Control '{el.get('name') or el.get('selector')}' is {r['width']:.1f}×{r['height']:.1f}px "
                            f"(minimum: {min_w:.0f}×{min_h:.0f}px)."
                        ),
                        selector=el.get("selector"),
                        rect=el.get("visible_rect"),
                        evidence={"width": r["width"], "height": r["height"], "min_w": min_w, "min_h": min_h},
                    )
                )

        return findings


class TypographyCheck(Check):
    id = "typography"
    name = "Typography & Control Wrapping"

    def evaluate(self, *, dom_metrics, runtime, meta, cfg) -> list[Finding]:
        findings: list[Finding] = []
        sev = _severity(cfg, "warning")
        is_mobile = bool(meta.get("viewport", {}).get("is_mobile", False))
        min_input_font = float(cfg.get("min_mobile_input_font_px", 16))
        max_lines = int(cfg.get("max_short_button_lines", 2))
        max_chars = int(cfg.get("short_button_max_chars", 24))

        for el in dom_metrics.get("interactive", []):
            tag = el.get("tag")
            if is_mobile and tag in ("input", "textarea", "select"):
                if el.get("type") not in ("checkbox", "radio", "range", "color", "file"):
                    fs = float(el.get("font_size_px", 0))
                    if 0 < fs < min_input_font:
                        findings.append(
                            Finding(
                                check_id=self.id,
                                severity=sev,
                                code="mobile_input_zoom_risk",
                                message=(
                                    f"Mobile input '{el.get('name') or el.get('selector')}' has font-size {fs:.1f}px "
                                    f"(< {min_input_font:.0f}px triggers iOS Safari auto-zoom)."
                                ),
                                selector=el.get("selector"),
                                rect=el.get("visible_rect"),
                                evidence={"font_size_px": fs, "min_font_size_px": min_input_font},
                            )
                        )

            if tag in ("button", "a") and not el.get("is_inline_link"):
                tlen = int(el.get("text_len", 0))
                lines = int(el.get("estimated_lines", 1))
                if 1 <= tlen <= max_chars and lines > max_lines:
                    findings.append(
                        Finding(
                            check_id=self.id,
                            severity=sev,
                            code="short_control_wrapped",
                            message=(
                                f"Short control '{el.get('name') or el.get('selector')}' ({tlen} chars) "
                                f"wrapped onto {lines} lines."
                            ),
                            selector=el.get("selector"),
                            rect=el.get("visible_rect"),
                            evidence={"text_len": tlen, "estimated_lines": lines},
                        )
                    )

        return findings


class AccessibilityCheck(Check):
    id = "accessibility"
    name = "WCAG Contrast, Labels, Landmarks & axe-core"

    def evaluate(self, *, dom_metrics, runtime, meta, cfg) -> list[Finding]:
        findings: list[Finding] = []
        sev = _severity(cfg, "warning")
        a11y = dom_metrics.get("a11y") or {}

        if cfg.get("check_contrast", True):
            for ci in a11y.get("contrast_issues", []):
                findings.append(
                    Finding(
                        check_id=self.id,
                        severity=sev,
                        code="low_color_contrast",
                        message=(
                            f"Low contrast ({ci['contrast_ratio']:.1f}:1 < {ci['required_ratio']:.1f}:1) "
                            f"on '{ci.get('text') or ci.get('selector')}'."
                        ),
                        selector=ci.get("selector"),
                        rect=ci.get("rect"),
                        evidence=ci,
                    )
                )

        if cfg.get("check_unnamed_controls", True):
            for uc in a11y.get("unnamed_controls", []):
                findings.append(
                    Finding(
                        check_id=self.id,
                        severity=sev,
                        code="unnamed_interactive_control",
                        message=f"Interactive control '{uc.get('selector')}' has no accessible name or aria-label.",
                        selector=uc.get("selector"),
                        rect=uc.get("rect"),
                    )
                )

        if cfg.get("check_landmarks", True):
            if a11y and not a11y.get("has_lang", True):
                findings.append(
                    Finding(
                        check_id=self.id,
                        severity="info",
                        code="missing_html_lang",
                        message="Document <html> element is missing a lang attribute.",
                    )
                )
            if a11y and not a11y.get("has_main_landmark", True):
                findings.append(
                    Finding(
                        check_id=self.id,
                        severity="info",
                        code="missing_main_landmark",
                        message="Page has no <main> or [role='main'] landmark.",
                    )
                )

        # Optional axe-core enrichment when axe.min.js was injected
        blocker_impacts = set(cfg.get("axe_blocker_impacts", ["critical", "serious"]))
        for v in a11y.get("axe_violations", []):
            impact = str(v.get("impact") or "moderate").lower()
            v_sev = "blocker" if (sev != "info" and impact in blocker_impacts) else sev
            findings.append(
                Finding(
                    check_id=self.id,
                    severity=v_sev,
                    code=f"axe_{v.get('id', 'violation')}",
                    message=f"[axe/{impact}] {v.get('help', '')} ({v.get('node_count', 1)} node(s))",
                    selector=v.get("first_target"),
                    evidence=v,
                )
            )

        return findings


class RuntimeErrorsCheck(Check):
    id = "runtime"
    name = "Runtime Console & Network Hygiene"

    def evaluate(self, *, dom_metrics, runtime, meta, cfg) -> list[Finding]:
        findings: list[Finding] = []
        sev = _severity(cfg, "blocker")

        if cfg.get("fail_on_page_error", True):
            for err in runtime.get("page_errors", []):
                findings.append(
                    Finding(
                        check_id=self.id,
                        severity=sev,
                        code="uncaught_page_error",
                        message=f"Uncaught page error: {err.get('message', '')[:160]}",
                        evidence=err,
                    )
                )

        if cfg.get("fail_on_console_error", True):
            for err in runtime.get("console_errors", []):
                findings.append(
                    Finding(
                        check_id=self.id,
                        severity=sev,
                        code="console_error",
                        message=f"Console error: {err.get('text', '')[:160]}",
                        evidence=err,
                    )
                )

        if cfg.get("fail_on_failed_request", True):
            for req in runtime.get("failed_requests", []):
                findings.append(
                    Finding(
                        check_id=self.id,
                        severity=sev,
                        code="failed_request",
                        message=f"Failed network request: {req.get('method')} {req.get('url')} ({req.get('failure')})",
                        evidence=req,
                    )
                )

        return findings


BUILTIN_CHECKS: list[Check] = [
    ChromeBudgetCheck(),
    OverflowCheck(),
    OcclusionCheck(),
    TouchTargetsCheck(),
    TypographyCheck(),
    AccessibilityCheck(),
    RuntimeErrorsCheck(),
]
