"""CLI entrypoint for the orthogonal UI Audit suite (v1-v4, pluggable VLM).

Subcommands:
  run        Launch target (URL, command, or tacitus_stub), run (engines x variants x viewports x journeys),
             evaluate mechanical checks, optionally run VLM judge, and write report.html.
  check      Re-run mechanical checks on an archived Run Bundle (offline, no browser).
  judge      Run the pluggable VLM judge (default: qwen4 via OpenAI-compatible /v1 API)
             with bounded concurrency and content-hash caching.
  compare    Diff two Run Bundles (base vs. head), optionally run diff-aware VLM judge,
             and write side-by-side diff_report.html + optional Markdown PR summary.
  gate       Evaluate a Run Bundle or Diff directory against thresholds.yaml gate policy.
  trend      Append a run to baseline JSONL history or render a static SVG trend report.
  calibrate  Run the 8-bug + 1-clean canary calibration suite (mechanical + optional VLM).
  health     Read-only VLM healthcheck (GET /v1/models; never loads or evicts models).
  report     Regenerate report.html from an archived Run Bundle.
"""
from __future__ import annotations

import argparse
import json
import shlex
import sys
import tempfile
from datetime import datetime
from pathlib import Path

from .calibration import run_calibration
from .checks import recheck_run_bundle
from .config_loader import load_rubric, load_thresholds, load_variants, load_viewports
from .engine import run_audit
from .gate import (
    evaluate_diff_gate,
    evaluate_run_gate,
    render_diff_markdown,
    render_run_markdown,
)
from .journeys import load_journeys
from .judge import create_provider, judge_diff_report, judge_run_bundle
from .report import (
    append_trend,
    compare_runs,
    write_diff_report,
    write_run_report,
    write_trend_report,
)
from .targets import CommandTarget, UrlTarget, tacitus_stub_target


def _default_out_dir(prefix: str = "run") -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return Path(tempfile.gettempdir()) / "ui-audit-runs" / f"{prefix}-{stamp}"


def _build_target(args: argparse.Namespace):
    if args.url:
        return UrlTarget(args.url, name=args.target_name or "url")
    if args.cmd:
        return CommandTarget(shlex.split(args.cmd), name=args.target_name or "command")
    if args.target == "tacitus_stub":
        return tacitus_stub_target(dismiss_welcome=not args.show_welcome)
    raise SystemExit("Provide --url <URL>, --cmd <server command>, or --target tacitus_stub.")


def _build_provider(args: argparse.Namespace):
    kw: dict = {}
    base_url = getattr(args, "vlm_base_url", None) or getattr(args, "host", None)
    if base_url:
        kw["base_url"] = base_url
    if getattr(args, "vlm_model", None):
        kw["model"] = args.vlm_model
    if getattr(args, "vlm_api_key", None):
        kw["api_key"] = args.vlm_api_key
    if getattr(args, "vlm_api_key_env", None):
        kw["api_key_env"] = args.vlm_api_key_env
    if getattr(args, "vlm_api_key_file", None):
        kw["api_key_file"] = args.vlm_api_key_file
    if getattr(args, "vlm_env_file", None):
        kw["env_file"] = args.vlm_env_file
    if getattr(args, "vlm_cmd", None):
        kw["command"] = args.vlm_cmd
    if getattr(args, "vlm_concurrency", None) is not None and args.vlm_provider in ("qwen4", "openai"):
        kw["max_concurrency"] = args.vlm_concurrency
    return create_provider(args.vlm_provider, **kw)


def _add_vlm_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--vlm-provider",
        default="qwen4",
        help="Pluggable VLM provider (default: qwen4; also: openai, ollama, command, mock).",
    )
    parser.add_argument(
        "--vlm-base-url",
        "--host",
        dest="vlm_base_url",
        default=None,
        help="Override VLM base URL (or UI_AUDIT_VLM_BASE_URL / ~/.config/ui-audit/profile.env).",
    )
    parser.add_argument(
        "--vlm-model",
        "--model",
        dest="vlm_model",
        default=None,
        help="Override VLM model name (or UI_AUDIT_VLM_MODEL).",
    )
    parser.add_argument("--vlm-api-key", default=None, help="Explicit VLM API key.")
    parser.add_argument(
        "--vlm-api-key-env",
        "--api-key-env",
        dest="vlm_api_key_env",
        default=None,
        help="Environment variable holding VLM API key (default: UI_AUDIT_VLM_API_KEY).",
    )
    parser.add_argument(
        "--vlm-api-key-file",
        type=Path,
        default=None,
        help="Path to file holding VLM API key (or UI_AUDIT_VLM_API_KEY_FILE).",
    )
    parser.add_argument(
        "--vlm-env-file",
        type=Path,
        default=None,
        help="Optional local dotenv profile (auto-loads ~/.config/ui-audit/profile.env if present).",
    )
    parser.add_argument("--vlm-cmd", default=None, help="CLI command when --vlm-provider=command.")
    parser.add_argument(
        "--vlm-concurrency",
        type=int,
        default=2,
        help="Concurrent VLM requests (clamped <= 4 on qwen4 provider).",
    )
    parser.add_argument(
        "--vlm-cache-dir",
        type=str,
        default=str(Path(tempfile.gettempdir()) / "ui-audit-vlm-cache"),
        help="Content-hashed VLM cache directory (pass 'none' or '' to disable).",
    )
    parser.add_argument("--rubric", type=Path, default=None, help="Custom rubric YAML/JSON path.")


def _cache_dir(args: argparse.Namespace) -> Path | None:
    raw = getattr(args, "vlm_cache_dir", None)
    if not raw or str(raw).strip().lower() in ("", "none", "off", "false"):
        return None
    return Path(raw)


def cmd_run(args: argparse.Namespace) -> int:
    target = _build_target(args)
    viewports = load_viewports(args.viewports_file, only=args.viewport)
    journeys = load_journeys(only=args.journey, include_custom=not args.generic_only)
    thresholds = load_thresholds(args.thresholds_file)
    variants = load_variants(args.variants_file, only=args.variant) if args.variant else None
    out_dir = Path(args.out) if args.out else _default_out_dir(target.name)

    engines = args.browser or ["chromium"]

    run_dir = run_audit(
        target=target,
        viewports=viewports,
        journeys=journeys,
        out_dir=out_dir,
        thresholds=thresholds,
        browser_engines=engines,
        color_scheme=args.color_scheme,
        variants=variants,
        axe_path=args.axe_path,
        headed=args.headed,
    )

    if args.judge:
        provider = _build_provider(args)
        rubric = load_rubric(args.rubric)
        judge_run_bundle(
            run_dir,
            provider=provider,
            rubric=rubric,
            only_with_mechanical_findings=args.judge_issues_only,
            concurrency=args.vlm_concurrency,
            cache_dir=_cache_dir(args),
        )

    report_path = write_run_report(run_dir)
    decision = evaluate_run_gate(run_dir, thresholds=thresholds)
    if args.summary_md:
        Path(args.summary_md).write_text(render_run_markdown(run_dir, decision), encoding="utf-8")

    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    totals = manifest["totals"]
    print(f"UI Audit complete: {manifest['checkpoint_count']} checkpoints in {manifest['elapsed_s']}s")
    print(f"  Blockers: {totals['blocker']}  Warnings: {totals['warning']}  Info: {totals['info']}")
    print(f"  Bundle:   {run_dir}")
    print(f"  Report:   {report_path}")
    if args.fail_on_blocker and not decision.passed:
        return 1
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    thresholds = load_thresholds(args.thresholds_file)
    manifest = recheck_run_bundle(args.run_dir, thresholds=thresholds)
    report_path = write_run_report(args.run_dir)
    totals = manifest["totals"]
    print(f"Rechecked {manifest['checkpoint_count']} checkpoints -> Blockers: {totals['blocker']}  Warnings: {totals['warning']}")
    print(f"  Report: {report_path}")
    return 1 if (args.fail_on_blocker and totals["blocker"] > 0) else 0


def cmd_judge(args: argparse.Namespace) -> int:
    provider = _build_provider(args)
    if args.check_model:
        hc = provider.healthcheck()
        if not hc.get("ok"):
            print(f"Model preflight failed: {json.dumps(hc)}", file=sys.stderr)
            return 2
    rubric = load_rubric(args.rubric)
    res = judge_run_bundle(
        args.run_dir,
        provider=provider,
        rubric=rubric,
        viewports=args.viewport,
        only_with_mechanical_findings=args.issues_only,
        limit=args.limit,
        concurrency=args.vlm_concurrency,
        cache_dir=_cache_dir(args),
    )
    report_path = write_run_report(args.run_dir)
    print(
        f"VLM Judge ({res['provider']}/{res.get('model')}) evaluated {res['evaluated_count']} checkpoints "
        f"(cache_hits={res.get('cache_hits', 0)}, concurrency={res.get('concurrency', 1)}): {res['finding_counts']}"
    )
    print(f"  Report: {report_path}")
    return 1 if (args.fail_on_blocker and res["finding_counts"].get("blocker", 0) > 0) else 0


def cmd_compare(args: argparse.Namespace) -> int:
    thresholds = load_thresholds(args.thresholds_file)
    diff_data = compare_runs(args.base_dir, args.head_dir)
    out_dir = Path(args.out) if args.out else _default_out_dir("diff")
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "diff.json").write_text(json.dumps(diff_data, indent=2), encoding="utf-8")

    judge_data = None
    if args.judge:
        provider = _build_provider(args)
        rubric = load_rubric(args.rubric)
        judge_data = judge_diff_report(
            args.base_dir,
            args.head_dir,
            diff_data,
            provider=provider,
            rubric=rubric,
            only_changed=not args.judge_all,
            limit=args.limit,
            concurrency=args.vlm_concurrency,
            cache_dir=_cache_dir(args),
        )
        (out_dir / "diff_judge.json").write_text(json.dumps(judge_data, indent=2), encoding="utf-8")

    report_path = write_diff_report(
        args.base_dir, args.head_dir, diff_data, out_dir / "diff_report.html", judge_data=judge_data
    )
    decision = evaluate_diff_gate(diff_data, judge_data=judge_data, thresholds=thresholds)
    md = render_diff_markdown(diff_data, decision, judge_data=judge_data)
    (out_dir / "summary.md").write_text(md, encoding="utf-8")
    if args.summary_md:
        Path(args.summary_md).write_text(md, encoding="utf-8")

    rc = diff_data["regression_counts"]
    print(
        f"Diff complete: {diff_data['changed_screenshots']}/{diff_data['total_checkpoints']} screens changed, "
        f"+{rc['blocker']} blockers, +{rc['warning']} warnings, -{diff_data['resolved_count']} resolved"
    )
    print(f"  Gate:        {'PASS' if decision.passed else 'FAIL'}")
    print(f"  Diff report: {report_path}")
    return 1 if (args.fail_on_blocker and not decision.passed) else 0


def cmd_gate(args: argparse.Namespace) -> int:
    thresholds = load_thresholds(args.thresholds_file)
    target_dir = Path(args.bundle_dir).resolve()
    if (target_dir / "diff.json").is_file():
        diff_data = json.loads((target_dir / "diff.json").read_text(encoding="utf-8"))
        jd_path = target_dir / "diff_judge.json"
        judge_data = json.loads(jd_path.read_text(encoding="utf-8")) if jd_path.is_file() else None
        decision = evaluate_diff_gate(diff_data, judge_data=judge_data, thresholds=thresholds)
        md = render_diff_markdown(diff_data, decision, judge_data=judge_data)
    else:
        decision = evaluate_run_gate(target_dir, thresholds=thresholds)
        md = render_run_markdown(target_dir, decision)

    if args.summary_md:
        Path(args.summary_md).write_text(md, encoding="utf-8")
    print(md)
    return 0 if decision.passed else 1


def cmd_trend(args: argparse.Namespace) -> int:
    if args.trend_cmd == "append":
        rec = append_trend(args.run_dir, args.history, label=args.label)
        print(f"Appended trend entry ({rec['label']}): chrome={rec['mean_chrome_pct']}%/{rec['max_chrome_pct']}%, blockers={rec['blockers']}, warnings={rec['warnings']}")
        return 0
    if args.trend_cmd == "report":
        out = write_trend_report(args.history, args.out)
        print(f"Wrote trend report: {out}")
        return 0
    return 2


def cmd_calibrate(args: argparse.Namespace) -> int:
    out_dir = Path(args.out) if args.out else _default_out_dir("calibrate")
    provider = _build_provider(args) if args.judge else None
    rubric = load_rubric(args.rubric) if args.judge else None
    summary = run_calibration(out_dir, provider=provider, rubric=rubric, concurrency=args.vlm_concurrency)
    print(
        f"Calibration ({summary['total_cases']} cases): "
        f"mechanical recall={summary['mechanical_caught']}/{summary['mechanical_expected']} "
        f"({summary['mechanical_recall']*100:.0f}%), clean_FP={summary['clean_baseline_false_positives']}"
    )
    if summary["vlm_enabled"]:
        print(
            f"  VLM recall={summary['vlm_recall']*100:.0f}%, clean_baseline_ok={summary['vlm_clean_baseline_ok']}"
        )
    for c in summary["cases"]:
        mark = "PASS" if c["mechanical_pass"] else "FAIL"
        vlm_s = f" | VLM={c['vlm']['verdict']} ({c['vlm']['overall_score']}/5)" if c["vlm"] else ""
        print(f"  [{mark}] {c['id']:22s} found={c['found_codes']}{vlm_s}")
    print(f"  Results: {out_dir / 'calibration.json'}")
    return 0 if summary["all_mechanical_passed"] else 1


def cmd_health(args: argparse.Namespace) -> int:
    provider = _build_provider(args)
    hc = provider.healthcheck()
    print(json.dumps(hc, indent=2))
    return 0 if hc.get("ok") else 1


def cmd_report(args: argparse.Namespace) -> int:
    out = write_run_report(args.run_dir, out_file=args.out)
    print(f"Wrote {out}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="ui-audit", description="Orthogonal responsive UI audit & VLM UX gate.")
    sub = ap.add_subparsers(dest="subcmd", required=True)

    p_run = sub.add_parser("run", help="Capture screenshots, DOM metrics, mechanical checks, and report.html.")
    p_run.add_argument("--url", default=None, help="Audit any running HTTP(S) URL directly.")
    p_run.add_argument("--cmd", default=None, help="Start a local server command that prints its URL.")
    p_run.add_argument("--target", default="tacitus_stub", help="Built-in target preset (default: tacitus_stub).")
    p_run.add_argument("--target-name", default=None, help="Display name for the report.")
    p_run.add_argument("--show-welcome", action="store_true", help="Do not pre-dismiss welcome state.")
    p_run.add_argument("--viewport", action="append", default=None, help="Filter to specific viewport name(s).")
    p_run.add_argument("--journey", action="append", default=None, help="Filter to specific journey ID(s).")
    p_run.add_argument("--variant", action="append", default=None, help="Stress variant(s) from variants.yaml (default, dark, large_text, reduced_motion).")
    p_run.add_argument("--generic-only", action="store_true", help="Ignore custom drop-in journeys.")
    p_run.add_argument("--viewports-file", type=Path, default=None)
    p_run.add_argument("--variants-file", type=Path, default=None)
    p_run.add_argument("--thresholds-file", type=Path, default=None)
    p_run.add_argument("--axe-path", type=Path, default=None, help="Optional path to axe.min.js for full axe-core WCAG enrichment.")
    p_run.add_argument("--browser", action="append", default=None, choices=["chromium", "webkit", "firefox"], help="Browser engine(s) to run (repeatable).")
    p_run.add_argument("--color-scheme", default="light", choices=["light", "dark"])
    p_run.add_argument("--headed", action="store_true")
    p_run.add_argument("--out", default=None, help="Output Run Bundle directory (default: /tmp/ui-audit-runs/...).")
    p_run.add_argument("--summary-md", default=None, help="Write Markdown summary to this path.")
    p_run.add_argument("--judge", action="store_true", help="Also run the VLM judge after capture.")
    p_run.add_argument("--judge-issues-only", action="store_true", help="Only send mechanically-flagged screens to VLM.")
    p_run.add_argument("--fail-on-blocker", action="store_true", help="Exit 1 if gate fails.")
    _add_vlm_args(p_run)
    p_run.set_defaults(func=cmd_run)

    p_chk = sub.add_parser("check", help="Re-run mechanical checks on an archived Run Bundle.")
    p_chk.add_argument("run_dir", type=Path)
    p_chk.add_argument("--thresholds-file", type=Path, default=None)
    p_chk.add_argument("--fail-on-blocker", action="store_true")
    p_chk.set_defaults(func=cmd_check)

    p_jdg = sub.add_parser("judge", help="Run pluggable VLM UX judge on an archived Run Bundle.")
    p_jdg.add_argument("run_dir", type=Path)
    p_jdg.add_argument("--viewport", action="append", default=None)
    p_jdg.add_argument("--issues-only", action="store_true")
    p_jdg.add_argument("--limit", type=int, default=None)
    p_jdg.add_argument("--check-model", action="store_true", help="Verify model via GET /v1/models before judging.")
    p_jdg.add_argument("--fail-on-blocker", action="store_true")
    _add_vlm_args(p_jdg)
    p_jdg.set_defaults(func=cmd_judge)

    p_cmp = sub.add_parser("compare", help="Compare base vs. head Run Bundles (with optional diff-aware VLM judge).")
    p_cmp.add_argument("base_dir", type=Path)
    p_cmp.add_argument("head_dir", type=Path)
    p_cmp.add_argument("--out", default=None)
    p_cmp.add_argument("--thresholds-file", type=Path, default=None)
    p_cmp.add_argument("--summary-md", default=None, help="Write Markdown PR diff summary to this path.")
    p_cmp.add_argument("--judge", action="store_true")
    p_cmp.add_argument("--judge-all", action="store_true", help="Judge unchanged screens too.")
    p_cmp.add_argument("--limit", type=int, default=None)
    p_cmp.add_argument("--fail-on-blocker", action="store_true")
    _add_vlm_args(p_cmp)
    p_cmp.set_defaults(func=cmd_compare)

    p_gate = sub.add_parser("gate", help="Evaluate a Run Bundle or Diff directory against thresholds.yaml gate policy.")
    p_gate.add_argument("bundle_dir", type=Path)
    p_gate.add_argument("--thresholds-file", type=Path, default=None)
    p_gate.add_argument("--summary-md", default=None)
    p_gate.set_defaults(func=cmd_gate)

    p_trend = sub.add_parser("trend", help="Append runs to JSONL trend history or render SVG trend report.")
    t_sub = p_trend.add_subparsers(dest="trend_cmd", required=True)
    p_ta = t_sub.add_parser("append", help="Append one Run Bundle summary to history.jsonl.")
    p_ta.add_argument("run_dir", type=Path)
    p_ta.add_argument("--history", type=Path, required=True)
    p_ta.add_argument("--label", default=None)
    p_tr = t_sub.add_parser("report", help="Render static SVG trend HTML from history.jsonl.")
    p_tr.add_argument("history", type=Path)
    p_tr.add_argument("--out", type=Path, required=True)
    p_trend.set_defaults(func=cmd_trend)

    p_cal = sub.add_parser("calibrate", help="Run the 8-bug + 1-clean canary calibration suite.")
    p_cal.add_argument("--out", default=None)
    p_cal.add_argument("--judge", action="store_true", help="Also measure VLM recall & precision on canaries.")
    _add_vlm_args(p_cal)
    p_cal.set_defaults(func=cmd_calibrate)

    p_hlth = sub.add_parser("health", help="Read-only VLM endpoint preflight (GET /v1/models).")
    _add_vlm_args(p_hlth)
    p_hlth.set_defaults(func=cmd_health)

    p_rep = sub.add_parser("report", help="Regenerate HTML report for a Run Bundle.")
    p_rep.add_argument("run_dir", type=Path)
    p_rep.add_argument("--out", type=Path, default=None)
    p_rep.set_defaults(func=cmd_report)

    return ap


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
