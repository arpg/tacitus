"""Playwright audit runner: executes (engines x variants x viewports x journeys) and writes Run Bundles."""
from __future__ import annotations

import json
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..checks.registry import run_checks_on_checkpoint
from ..config_loader import VariantSpec, ViewportSpec, load_thresholds
from ..journeys.base import Journey, JourneyContext
from ..targets.base import TargetAdapter
from .settle import settle_page

PROBE_JS = (Path(__file__).resolve().parent / "probe.js").read_text(encoding="utf-8")
DEFAULT_AXE_VENDOR = Path(__file__).resolve().parents[1] / "vendor" / "axe.min.js"


def _git_sha(cwd: Path | None = None) -> str | None:
    try:
        res = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        return res.stdout.strip() or None
    except Exception:
        return None


def _attach_runtime_listeners(page: Any, bucket: dict[str, list[dict[str, Any]]]) -> None:
    def on_console(msg: Any) -> None:
        if msg.type in ("error", "warning"):
            bucket["console"].append({"type": msg.type, "text": msg.text})

    def on_pageerror(err: Any) -> None:
        bucket["page_errors"].append({"message": str(err)})

    def on_requestfailed(req: Any) -> None:
        failure = req.failure
        if failure and "ERR_ABORTED" in str(failure):
            return
        bucket["failed_requests"].append(
            {"url": req.url, "method": req.method, "failure": str(failure or "")}
        )

    page.on("console", on_console)
    page.on("pageerror", on_pageerror)
    page.on("requestfailed", on_requestfailed)


def _run_axe_if_available(page: Any, axe_source: str | None) -> list[dict[str, Any]]:
    if not axe_source:
        return []
    try:
        has_axe = page.evaluate("() => typeof window.axe !== 'undefined'")
        if not has_axe:
            page.add_script_tag(content=axe_source)
        res = page.evaluate(
            """() => window.axe.run(document, {
              runOnly: { type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21aa'] }
            }).then((r) => r.violations.map((v) => ({
              id: v.id,
              impact: v.impact,
              help: v.help,
              node_count: v.nodes.length,
              first_target: (v.nodes[0] && v.nodes[0].target && v.nodes[0].target.join(' ')) || ''
            })))"""
        )
        return res if isinstance(res, list) else []
    except Exception:
        return []


def run_audit(
    *,
    target: TargetAdapter,
    viewports: list[ViewportSpec],
    journeys: list[Journey],
    out_dir: Path,
    thresholds: dict[str, Any] | None = None,
    browser_engine: str = "chromium",
    browser_engines: list[str] | None = None,
    color_scheme: str = "light",
    variants: list[VariantSpec] | None = None,
    axe_path: Path | None = None,
    headed: bool = False,
) -> Path:
    """Execute the full UI audit matrix and write an immutable Run Bundle to out_dir."""
    from playwright.sync_api import sync_playwright

    thresholds = thresholds or load_thresholds()
    engines = list(browser_engines) if browser_engines else [browser_engine]
    active_variants = list(variants) if variants else [
        VariantSpec(name="default", label=f"{color_scheme} 100%", color_scheme=color_scheme, font_scale=1.0)
    ]

    axe_file = axe_path or (DEFAULT_AXE_VENDOR if DEFAULT_AXE_VENDOR.is_file() else None)
    axe_source = axe_file.read_text(encoding="utf-8") if (axe_file and axe_file.is_file()) else None

    out_dir = Path(out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    checkpoints_root = out_dir / "checkpoints"
    checkpoints_root.mkdir(parents=True, exist_ok=True)

    started_at = datetime.now(timezone.utc).isoformat()
    t0 = time.monotonic()
    checkpoint_index: list[dict[str, Any]] = []
    journey_logs: list[dict[str, Any]] = []
    skipped_engines: list[dict[str, str]] = []

    with target.start() as target_info:
        with sync_playwright() as p:
            for eng in engines:
                launcher = getattr(p, eng, None)
                if launcher is None:
                    raise ValueError(f"Unsupported Playwright browser engine: {eng}")
                try:
                    browser = launcher.launch(headless=not headed)
                except Exception as exc:
                    if len(engines) > 1:
                        skipped_engines.append({"engine": eng, "reason": str(exc).splitlines()[0]})
                        continue
                    raise

                try:
                    for var in active_variants:
                        for vp in viewports:
                            # Namespace viewport folder only when multiple engines or non-default variants run.
                            vp_key = vp.name
                            if len(engines) > 1:
                                vp_key = f"{eng}__{vp_key}"
                            if len(active_variants) > 1 or var.name != "default":
                                vp_key = f"{vp_key}__{var.name}"

                            for journey in journeys:
                                j_t0 = time.monotonic()
                                ctx_kwargs: dict[str, Any] = {
                                    "viewport": {"width": vp.width, "height": vp.height},
                                    "device_scale_factor": vp.device_scale_factor,
                                    "has_touch": vp.has_touch,
                                    "color_scheme": var.color_scheme,
                                    "reduced_motion": var.reduced_motion,
                                }
                                # Firefox in Playwright does not support is_mobile; pass it for Chromium & WebKit.
                                if eng != "firefox":
                                    ctx_kwargs["is_mobile"] = vp.is_mobile

                                ctx = browser.new_context(**ctx_kwargs)
                                for script in target_info.init_scripts:
                                    ctx.add_init_script(script)
                                if abs(var.font_scale - 1.0) > 0.01:
                                    pct = round(var.font_scale * 100)
                                    ctx.add_init_script(
                                        f"document.addEventListener('DOMContentLoaded', () => {{ "
                                        f"if (document.documentElement) document.documentElement.style.fontSize = '{pct}%'; }});"
                                    )

                                page = ctx.new_page()
                                runtime_bucket: dict[str, list[dict[str, Any]]] = {
                                    "console": [],
                                    "page_errors": [],
                                    "failed_requests": [],
                                }
                                _attach_runtime_listeners(page, runtime_bucket)

                                captured_here: list[dict[str, Any]] = []

                                def _capture(
                                    step_name: str,
                                    description: str = "",
                                    extra_meta: dict[str, Any] | None = None,
                                ) -> dict[str, Any]:
                                    settle_info = settle_page(page, settle_selector=target_info.settle_selector)
                                    step_slug = f"{journey.id}__{step_name}"
                                    cp_dir = checkpoints_root / vp_key / step_slug
                                    cp_dir.mkdir(parents=True, exist_ok=True)

                                    cur_vp = page.viewport_size or {"width": vp.width, "height": vp.height}
                                    dom_metrics = page.evaluate(PROBE_JS, cur_vp)
                                    if axe_source:
                                        dom_metrics.setdefault("a11y", {})["axe_violations"] = _run_axe_if_available(
                                            page, axe_source
                                        )

                                    screenshot_path = cp_dir / "screen.png"
                                    page.screenshot(path=str(screenshot_path), animations="disabled")

                                    runtime_snap = {
                                        "console_errors": [c for c in runtime_bucket["console"] if c["type"] == "error"],
                                        "console_warnings": [c for c in runtime_bucket["console"] if c["type"] == "warning"],
                                        "page_errors": list(runtime_bucket["page_errors"]),
                                        "failed_requests": list(runtime_bucket["failed_requests"]),
                                    }
                                    meta = {
                                        "viewport": vp.to_dict(),
                                        "viewport_key": vp_key,
                                        "browser_engine": eng,
                                        "variant": var.name,
                                        "variant_spec": var.to_dict(),
                                        "journey_id": journey.id,
                                        "journey_name": journey.name,
                                        "step": step_name,
                                        "step_slug": step_slug,
                                        "description": description,
                                        "settle": settle_info,
                                        "extra": extra_meta or {},
                                    }

                                    checks_result = run_checks_on_checkpoint(
                                        dom_metrics=dom_metrics,
                                        runtime=runtime_snap,
                                        meta=meta,
                                        thresholds=thresholds,
                                    )

                                    (cp_dir / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
                                    (cp_dir / "dom_metrics.json").write_text(json.dumps(dom_metrics, indent=2), encoding="utf-8")
                                    (cp_dir / "runtime.json").write_text(json.dumps(runtime_snap, indent=2), encoding="utf-8")
                                    (cp_dir / "checks.json").write_text(json.dumps(checks_result, indent=2), encoding="utf-8")

                                    summary = {
                                        "viewport": vp_key,
                                        "viewport_base": vp.name,
                                        "viewport_category": vp.category,
                                        "browser_engine": eng,
                                        "variant": var.name,
                                        "journey_id": journey.id,
                                        "step": step_name,
                                        "step_slug": step_slug,
                                        "description": description,
                                        "rel_dir": str(cp_dir.relative_to(out_dir)),
                                        "chrome_area_ratio": dom_metrics.get("chrome", {}).get("area_ratio", 0.0),
                                        "content_area_ratio": (dom_metrics.get("content") or {}).get("unobstructed_area_ratio"),
                                        "root_overflow_x_px": dom_metrics.get("root_overflow_x_px", 0.0),
                                        "counts": checks_result["counts"],
                                    }
                                    captured_here.append(summary)
                                    checkpoint_index.append(summary)
                                    return summary

                                j_ctx = JourneyContext(
                                    page=page,
                                    target=target_info,
                                    viewport=vp,
                                    capture_fn=_capture,
                                    settle_fn=lambda: settle_page(page, settle_selector=target_info.settle_selector),
                                )

                                status = "ok"
                                note = ""
                                try:
                                    page.goto(target_info.url, wait_until="domcontentloaded", timeout=15000)
                                    settle_page(page, settle_selector=target_info.settle_selector)
                                    note = journey.run(j_ctx) or ""
                                except Exception as exc:
                                    status = "error"
                                    note = f"{type(exc).__name__}: {exc}"
                                    try:
                                        _capture("journey_error", f"Journey raised {type(exc).__name__}: {exc}")
                                    except Exception:
                                        pass
                                finally:
                                    ctx.close()

                                journey_logs.append(
                                    {
                                        "viewport": vp_key,
                                        "browser_engine": eng,
                                        "variant": var.name,
                                        "journey_id": journey.id,
                                        "status": status,
                                        "note": note,
                                        "checkpoints": len(captured_here),
                                        "elapsed_s": round(time.monotonic() - j_t0, 2),
                                    }
                                )
                finally:
                    browser.close()

    totals = {"blocker": 0, "warning": 0, "info": 0}
    for cp in checkpoint_index:
        for sev in totals:
            totals[sev] += cp["counts"].get(sev, 0)

    manifest = {
        "schema_version": "1.1",
        "started_at": started_at,
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "elapsed_s": round(time.monotonic() - t0, 2),
        "git_sha": _git_sha(),
        "browser_engine": engines[0],
        "browser_engines": engines,
        "skipped_engines": skipped_engines,
        "axe_enabled": Boolean_flag(axe_source),
        "variants": [v.to_dict() for v in active_variants],
        "color_scheme": active_variants[0].color_scheme,
        "target": {
            "name": target_info.name,
            "url": target_info.url,
            "metadata": target_info.metadata,
        },
        "viewports": [v.to_dict() for v in viewports],
        "journeys": [{"id": j.id, "name": j.name} for j in journeys],
        "totals": totals,
        "checkpoint_count": len(checkpoint_index),
        "checkpoints": checkpoint_index,
        "journey_logs": journey_logs,
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return out_dir


def Boolean_flag(val: Any) -> bool:
    return bool(val)
