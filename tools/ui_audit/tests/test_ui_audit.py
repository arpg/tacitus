"""Self-contained tests for tools/ui_audit (v1-v4, pluggable Qwen4 defaults, canaries, gate & trends)."""
from __future__ import annotations

import ast
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.ui_audit.calibration import run_calibration
from tools.ui_audit.checks import recheck_run_bundle, run_checks_on_checkpoint
from tools.ui_audit.config_loader import VariantSpec, ViewportSpec, load_thresholds, load_variants
from tools.ui_audit.engine import run_audit
from tools.ui_audit.gate import (
    evaluate_diff_gate,
    evaluate_run_gate,
    render_diff_markdown,
    render_run_markdown,
)
from tools.ui_audit.journeys import load_journeys
from tools.ui_audit.judge import (
    DEFAULT_MAX_CONCURRENCY,
    DEFAULT_VLM_BASE_URL,
    DEFAULT_VLM_MODEL,
    Qwen4OpenAIProvider,
    VLMProvider,
    create_provider,
    judge_diff_report,
    judge_run_bundle,
    register_provider,
)
from tools.ui_audit.judge.providers import extract_json_object, resolve_api_key
from tools.ui_audit.report import (
    append_trend,
    compare_runs,
    write_diff_report,
    write_run_report,
    write_trend_report,
)
from tools.ui_audit.targets import UrlTarget


def test_strict_orthogonality_no_app_imports():
    """tools/ui_audit must never import botcore, preprocessor, or host tests."""
    audit_root = REPO_ROOT / "tools" / "ui_audit"
    forbidden = {"botcore", "preprocessor", "tests", "ea_plugins"}
    for py in audit_root.rglob("*.py"):
        if "tests" in py.parts:
            continue
        tree = ast.parse(py.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    assert top not in forbidden, f"{py} imports forbidden module {top}"
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                top = node.module.split(".")[0]
                assert top not in forbidden, f"{py} imports forbidden module {top}"


def test_qwen4_profile_loading_defaults_and_concurrency_cap(monkeypatch, tmp_path: Path):
    """Default qwen4 provider reads local dotenv profile, normalizes /v1, and caps concurrency <= 4."""
    monkeypatch.delenv("UI_AUDIT_VLM_BASE_URL", raising=False)
    monkeypatch.delenv("UI_AUDIT_VLM_MODEL", raising=False)
    monkeypatch.delenv("UI_AUDIT_VLM_API_KEY", raising=False)
    monkeypatch.delenv("UI_AUDIT_VLM_API_KEY_FILE", raising=False)
    monkeypatch.delenv("UI_AUDIT_VLM_MAX_CONCURRENCY", raising=False)

    key_file = tmp_path / "fake_key"
    key_file.write_text("secret-from-file\n", encoding="utf-8")
    env_file = tmp_path / "profile.env"
    env_file.write_text(
        f"UI_AUDIT_VLM_BASE_URL=https://vlm.example.invalid\n"
        f"UI_AUDIT_VLM_MODEL=qwen4-test\n"
        f"UI_AUDIT_VLM_API_KEY_FILE={key_file}\n"
        f"UI_AUDIT_VLM_MAX_CONCURRENCY=12\n",
        encoding="utf-8",
    )

    p = create_provider("qwen4", env_file=env_file)
    assert isinstance(p, Qwen4OpenAIProvider)
    assert p.base_url == "https://vlm.example.invalid/v1"
    assert p.model == "qwen4-test"
    assert p.api_key == "secret-from-file"
    assert p.max_concurrency == DEFAULT_MAX_CONCURRENCY  # clamped <= 4

    # Missing profile falls back cleanly to local defaults
    p_default = create_provider("qwen4", env_file=tmp_path / "nonexistent.env")
    assert p_default.base_url == DEFAULT_VLM_BASE_URL
    assert p_default.model == DEFAULT_VLM_MODEL

    # Explicit env var wins over file
    monkeypatch.setenv("CUSTOM_KEY_ENV", "from-env")
    assert resolve_api_key(api_key_env="CUSTOM_KEY_ENV", api_key_file=key_file) == "from-env"


def test_qwen4_json_extractor_strips_think_and_fences():
    raw = (
        "<think>Looking at the mobile screenshot, the top nav takes 55% height.</think>\n"
        "```json\n"
        '{"overall_score": 2.5, "verdict": "warn", "summary": "Cramped header.", "findings": []}\n'
        "```"
    )
    parsed = extract_json_object(raw)
    assert parsed["verdict"] == "warn"
    assert parsed["overall_score"] == 2.5


def test_qwen4_provider_wire_format_healthcheck_and_cache(tmp_path: Path):
    """Verify Qwen4OpenAIProvider sends OpenAI-compatible multi-image payload, healthcheck, and caches repeats."""
    calls = {"post": 0, "get_models": 0}
    received: dict = {}

    class FakeVLMHandler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            calls["get_models"] += 1
            body = json.dumps({"data": [{"id": "qwen4-vl"}, {"id": "other-vlm"}]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            calls["post"] += 1
            length = int(self.headers.get("Content-Length", "0"))
            received["path"] = self.path
            received["auth"] = self.headers.get("Authorization")
            received["body"] = json.loads(self.rfile.read(length).decode("utf-8"))
            resp = {
                "choices": [
                    {
                        "message": {
                            "content": (
                                "<think>Comparing image 1 and image 2.</think>\n"
                                '{"overall_score": 4.0, "verdict": "warn", "summary": "Header grew.", '
                                '"findings": [{"severity": "warning", "criterion": "chrome_vs_content", '
                                '"observation": "Header taller", "evidence": "top bar", "suggested_fix": "reduce padding"}]}'
                            )
                        }
                    }
                ]
            }
            payload = json.dumps(resp).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    srv = HTTPServer(("127.0.0.1", 0), FakeVLMHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        provider = create_provider(
            "qwen4",
            base_url=f"http://127.0.0.1:{srv.server_address[1]}",
            model="qwen4-vl",
            api_key="test-key",
            env_file=tmp_path / "none.env",
        )
        hc = provider.healthcheck()
        assert hc["ok"] is True
        assert "qwen4-vl" in hc["available_models"]
        assert calls["get_models"] == 1

        # Build a minimal Run Bundle to verify cache_dir avoids duplicate VLM calls
        run_dir = tmp_path / "run"
        cp_dir = run_dir / "checkpoints" / "phone" / "j1_landing__landing_default"
        cp_dir.mkdir(parents=True)
        (cp_dir / "screen.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
        (cp_dir / "meta.json").write_text(json.dumps({"viewport": {"width": 390, "height": 844, "category": "mobile"}, "journey_id": "j1_landing", "step": "landing_default"}))
        (cp_dir / "dom_metrics.json").write_text(json.dumps({"chrome": {"area_ratio": 0.1}, "root_overflow_x_px": 0}))
        (cp_dir / "checks.json").write_text(json.dumps({"counts": {"blocker": 0, "warning": 0, "info": 0}, "findings": []}))
        (run_dir / "manifest.json").write_text(json.dumps({
            "checkpoints": [{"viewport": "phone", "step_slug": "j1_landing__landing_default", "rel_dir": "checkpoints/phone/j1_landing__landing_default", "counts": {"blocker": 0, "warning": 0, "info": 0}}]
        }))

        cache_dir = tmp_path / "cache"
        r1 = judge_run_bundle(run_dir, provider=provider, cache_dir=cache_dir)
        r2 = judge_run_bundle(run_dir, provider=provider, cache_dir=cache_dir)

        assert calls["post"] == 1  # second call served 100% from cache!
        assert r1["cache_hits"] == 0
        assert r2["cache_hits"] == 1
        assert received["path"] == "/v1/chat/completions"
        assert received["auth"] == "Bearer test-key"
        assert received["body"]["model"] == "qwen4-vl"
    finally:
        srv.shutdown()
        srv.server_close()


def test_custom_vlm_provider_registration():
    class CustomProvider(VLMProvider):
        name = "custom_test"

        def evaluate(self, *, system_prompt, user_prompt, image_paths):
            return {"overall_score": 5.0, "verdict": "pass", "summary": "Custom ok", "findings": []}

    register_provider("custom_test", CustomProvider)
    p = create_provider("custom_test")
    res = p.evaluate(system_prompt="s", user_prompt="u", image_paths=[])
    assert res["verdict"] == "pass"


def test_allowlist_and_shadow_mode():
    dom = {
        "viewport": {"width": 390, "height": 844},
        "has_open_dialog": False,
        "dialogs": [],
        "root_overflow_x_px": 0,
        "chrome": {"area_ratio": 0.60, "regions": [{"selector": "nav", "area_ratio": 0.60}]},
        "content": {"selector": "main", "unobstructed_rect": {"x": 0, "y": 500, "width": 390, "height": 344}},
        "interactive": [
            {
                "selector": "button#badge-close",
                "tag": "button",
                "type": "button",
                "name": "Dismiss",
                "text_len": 1,
                "rect": {"x": 10, "y": 10, "width": 20, "height": 20},
                "visible_rect": {"x": 10, "y": 10, "width": 20, "height": 20},
                "font_size_px": 14,
                "estimated_lines": 1,
                "is_inline_link": False,
                "clipped_x": False,
                "clipped_y": False,
                "occluded": False,
                "occluded_by": None,
            }
        ],
        "a11y": {"has_lang": True, "has_main_landmark": True, "unnamed_controls": [], "contrast_issues": []},
    }
    meta = {"viewport": {"name": "phone", "category": "mobile", "is_mobile": True, "has_touch": True}, "step": "landing_default"}
    thresholds = load_thresholds()
    thresholds["checks"]["chrome_budget"]["mode"] = "shadow"
    thresholds["allowlist"] = [
        {"check_id": "touch_targets", "selector": "button#badge-*", "reason": "Compact badge dismiss"}
    ]
    res = run_checks_on_checkpoint(
        dom_metrics=dom,
        runtime={"console_errors": [], "page_errors": [], "failed_requests": []},
        meta=meta,
        thresholds=thresholds,
    )
    # Chrome budget downgraded to info in shadow mode; badge-close suppressed via allowlist
    assert res["counts"]["blocker"] == 0
    assert res["counts"]["warning"] == 0
    assert res["counts"]["info"] == 1
    assert res["suppressed_count"] == 1


def test_canary_calibration_suite_100_percent_recall_zero_fp(tmp_path: Path):
    """Run all 9 canary pages (1 clean + 8 injected defects) and verify 100% mechanical recall and 0 clean FPs."""
    pytest.importorskip("playwright.sync_api")
    summary = run_calibration(tmp_path / "cal", provider=create_provider("mock"))
    assert summary["total_cases"] == 9
    assert summary["clean_baseline_false_positives"] == 0, f"Clean baseline had FPs: {summary['cases'][0]}"
    assert summary["mechanical_recall"] == 1.0, f"Missed canaries: {[c for c in summary['cases'] if not c['mechanical_pass']]}"
    assert summary["all_mechanical_passed"] is True
    assert summary["vlm_enabled"] is True


def test_variants_diff_gate_and_trends_end_to_end(tmp_path: Path):
    """Verify stress variants (default + dark + large_text), diff gating, PR summary, and trend SVG report."""
    pytest.importorskip("playwright.sync_api")

    clean_html = """<!doctype html><html lang="en"><head><meta name="viewport" content="width=device-width,initial-scale=1">
    <style>
      body { margin: 0; font: 16px sans-serif; background: #fff; color: #111; }
      header { height: 56px; background: #222; color: #fff; display: flex; align-items: center; padding: 0 12px; }
      main { padding: 16px; min-height: 600px; }
      button { min-width: 48px; min-height: 44px; font-size: 16px; background: #1d4ed8; color: #fff; border: none; }
    </style></head><body>
      <header>App Header</header>
      <main><h1>Clean Page</h1><button type="button">Primary Action</button></main>
    </body></html>"""

    regressed_html = clean_html.replace("height: 56px;", "height: 360px;").replace(
        "min-height: 600px;", "min-height: 600px; width: 650px;"
    )

    state = {"html": clean_html}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            body = state["html"].encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    vp = [ViewportSpec(name="phone", label="Phone", width=390, height=844, is_mobile=True, has_touch=True, category="mobile")]
    variants = load_variants(only=["default", "dark", "large_text"])
    journeys = load_journeys(only=["j1_landing"])

    try:
        base_dir = run_audit(target=UrlTarget(url, name="base"), viewports=vp, journeys=journeys, variants=variants, out_dir=tmp_path / "base")
        state["html"] = regressed_html
        head_dir = run_audit(target=UrlTarget(url, name="head"), viewports=vp, journeys=journeys, variants=variants, out_dir=tmp_path / "head")

        # 3 variants x 1 viewport x 1 journey = 3 checkpoints
        assert json.loads((base_dir / "manifest.json").read_text())["checkpoint_count"] == 3
        recheck_run_bundle(head_dir)
        assert write_run_report(head_dir).is_file()

        # Single-run gate
        base_gate = evaluate_run_gate(base_dir)
        head_gate = evaluate_run_gate(head_dir)
        assert base_gate.passed is True
        assert head_gate.passed is False
        assert "UI Audit Summary (FAIL)" in render_run_markdown(head_dir, head_gate)

        # Diff + diff gate + PR markdown
        diff = compare_runs(base_dir, head_dir)
        diff_judge = judge_diff_report(base_dir, head_dir, diff, provider=create_provider("mock"))
        diff_gate = evaluate_diff_gate(diff, judge_data=diff_judge)
        assert diff_gate.passed is False
        md = render_diff_markdown(diff, diff_gate, judge_data=diff_judge)
        assert "UI Audit Diff Gate (FAIL)" in md
        assert write_diff_report(base_dir, head_dir, diff, tmp_path / "diff.html", judge_data=diff_judge).is_file()

        # Trend history + SVG chart
        hist = tmp_path / "history.jsonl"
        append_trend(base_dir, hist, label="v1-base")
        append_trend(head_dir, hist, label="v2-head")
        trend_html = write_trend_report(hist, tmp_path / "trends.html")
        content = trend_html.read_text(encoding="utf-8")
        assert "UI Audit Baseline Trends (2 runs)" in content
        assert "<polyline" in content
    finally:
        srv.shutdown()
        srv.server_close()
