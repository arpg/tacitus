"""Prompt builder, bounded-concurrency runner, and content-hashed cache for VLM judging."""
from __future__ import annotations

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..config_loader import load_rubric
from .providers import VLMProvider

_RESPONSE_SCHEMA_TEXT = """Respond ONLY with a valid JSON object matching this exact schema:
{
  "overall_score": <number from 1.0 to 5.0>,
  "verdict": "<pass | warn | fail>",
  "summary": "<1-2 concise sentences summarizing visual usability>",
  "findings": [
    {
      "severity": "<blocker | warning | nit>",
      "criterion": "<criterion id from the rubric>",
      "observation": "<what is visibly wrong>",
      "evidence": "<specific visible region/text/control in the screenshot>",
      "suggested_fix": "<concrete UI/CSS/layout improvement>"
    }
  ]
}
If there are no concrete usability issues, return "findings": [] and verdict "pass".
Keep each text field concise (1 sentence max, at most 5 findings)."""


def build_prompts(
    *,
    rubric: dict[str, Any],
    meta: dict[str, Any],
    dom_metrics: dict[str, Any],
    checks: dict[str, Any],
    diff_context: dict[str, Any] | None = None,
) -> tuple[str, str]:
    is_diff = diff_context is not None
    criteria = [
        c for c in rubric.get("criteria", []) if is_diff or not c.get("diff_only", False)
    ]
    criteria_lines = "\n".join(
        f"- `{c['id']}` ({c['name']}, weight {c.get('weight', 1.0)}): {c['description'].strip()}"
        for c in criteria
    )
    sev_lines = "\n".join(
        f"- `{k}`: {v}" for k, v in (rubric.get("severity_definitions") or {}).items()
    )

    system_prompt = (
        f"{rubric.get('system_guidance', '').strip()}\n\n"
        f"Severity definitions:\n{sev_lines}\n\n"
        f"{_RESPONSE_SCHEMA_TEXT}"
    )

    vp = meta.get("viewport", {})
    compact_metrics = {
        "viewport": f"{vp.get('width')}x{vp.get('height')} ({vp.get('category')}, touch={vp.get('has_touch')})",
        "variant": meta.get("variant", "default"),
        "journey": f"{meta.get('journey_id')} / {meta.get('step')}",
        "description": meta.get("description", ""),
        "chrome_area_pct": round(float(dom_metrics.get("chrome", {}).get("area_ratio", 0.0)) * 100, 1),
        "content_area_pct": round(
            float((dom_metrics.get("content") or {}).get("unobstructed_area_ratio") or 0.0) * 100, 1
        ),
        "root_overflow_x_px": dom_metrics.get("root_overflow_x_px", 0.0),
        "has_open_dialog": dom_metrics.get("has_open_dialog", False),
        "mechanical_findings": [
            {"severity": f["severity"], "code": f["code"], "message": f["message"]}
            for f in checks.get("findings", [])[:8]
        ],
    }

    if is_diff:
        header = (
            "You are given TWO screenshots of the SAME screen and viewport:\n"
            "  Image 1: BEFORE (baseline)\n"
            "  Image 2: AFTER (proposed change)\n"
            "Focus on usability regressions or improvements introduced in AFTER compared to BEFORE.\n"
        )
        compact_metrics["diff_deltas"] = diff_context
    else:
        header = "Evaluate the attached screenshot for usability and responsive layout quality.\n"

    user_prompt = (
        f"{header}\n"
        f"Context & measured DOM metrics:\n```json\n{json.dumps(compact_metrics, indent=2)}\n```\n\n"
        f"Rubric criteria:\n{criteria_lines}\n"
    )
    return system_prompt, user_prompt


def _normalize_result(raw: dict[str, Any]) -> dict[str, Any]:
    findings = []
    for item in raw.get("findings") or []:
        if not isinstance(item, dict):
            continue
        sev = str(item.get("severity", "warning")).lower()
        if sev not in ("blocker", "warning", "nit"):
            sev = "warning"
        findings.append(
            {
                "severity": sev,
                "criterion": str(item.get("criterion", "general")),
                "observation": str(item.get("observation", "")),
                "evidence": str(item.get("evidence", "")),
                "suggested_fix": str(item.get("suggested_fix", "")),
            }
        )
    verdict = str(raw.get("verdict", "pass")).lower()
    if verdict not in ("pass", "warn", "fail"):
        verdict = "fail" if any(f["severity"] == "blocker" for f in findings) else ("warn" if findings else "pass")
    try:
        score = float(raw.get("overall_score", 3.0))
    except (TypeError, ValueError):
        score = 3.0
    return {
        "overall_score": round(max(1.0, min(5.0, score)), 2),
        "verdict": verdict,
        "summary": str(raw.get("summary", "")),
        "findings": findings,
        "provider": raw.get("_provider", ""),
        "model": raw.get("_model", ""),
    }


def _cache_key(provider: VLMProvider, sys_p: str, usr_p: str, images: list[Path]) -> str:
    h = hashlib.sha256()
    h.update(provider.name.encode())
    h.update(str(getattr(provider, "model", "")).encode())
    h.update(sys_p.encode())
    h.update(usr_p.encode())
    for img in images:
        h.update(img.read_bytes())
    return h.hexdigest()[:24]


def _eval_with_cache(
    *,
    provider: VLMProvider,
    sys_p: str,
    usr_p: str,
    images: list[Path],
    cache_dir: Path | None,
) -> tuple[dict[str, Any], bool]:
    key = _cache_key(provider, sys_p, usr_p, images)
    cache_file = (cache_dir / f"{key}.json") if cache_dir else None
    if cache_file and cache_file.is_file():
        return json.loads(cache_file.read_text(encoding="utf-8")), True

    raw = provider.evaluate(system_prompt=sys_p, user_prompt=usr_p, image_paths=images)
    norm = _normalize_result(raw)
    if cache_file:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(json.dumps(norm, indent=2), encoding="utf-8")
    return norm, False


def _effective_workers(provider: VLMProvider, requested: int) -> int:
    cap = max(1, int(getattr(provider, "max_concurrency", 4)))
    return max(1, min(int(requested), cap))


def judge_run_bundle(
    run_dir: Path,
    *,
    provider: VLMProvider,
    rubric: dict[str, Any] | None = None,
    viewports: list[str] | None = None,
    only_with_mechanical_findings: bool = False,
    limit: int | None = None,
    concurrency: int = 2,
    cache_dir: Path | None = None,
) -> dict[str, Any]:
    """Run VLM UX evaluation over checkpoints in an existing Run Bundle and write judge.json."""
    run_dir = Path(run_dir).resolve()
    rubric = rubric or load_rubric()
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))

    vp_filter = set(viewports) if viewports else None
    tasks: list[dict[str, Any]] = []
    for cp in manifest.get("checkpoints", []):
        if vp_filter and cp["viewport"] not in vp_filter:
            continue
        if only_with_mechanical_findings and sum(cp.get("counts", {}).values()) == 0:
            continue
        if limit is not None and len(tasks) >= limit:
            break
        cp_dir = run_dir / cp["rel_dir"]
        screen = cp_dir / "screen.png"
        if not screen.is_file():
            continue
        tasks.append({"cp": cp, "cp_dir": cp_dir, "screen": screen})

    workers = _effective_workers(provider, concurrency)
    cache_hits = 0

    def _run_one(idx: int, item: dict[str, Any]) -> tuple[int, dict[str, Any], bool]:
        cp = item["cp"]
        cp_dir = item["cp_dir"]
        meta = json.loads((cp_dir / "meta.json").read_text(encoding="utf-8"))
        dom_metrics = json.loads((cp_dir / "dom_metrics.json").read_text(encoding="utf-8"))
        checks = json.loads((cp_dir / "checks.json").read_text(encoding="utf-8"))
        sys_p, usr_p = build_prompts(rubric=rubric, meta=meta, dom_metrics=dom_metrics, checks=checks)
        hit = False
        try:
            norm, hit = _eval_with_cache(
                provider=provider,
                sys_p=sys_p,
                usr_p=usr_p,
                images=[item["screen"]],
                cache_dir=cache_dir,
            )
            status = "ok"
            error = None
        except Exception as exc:
            norm = {"overall_score": 0.0, "verdict": "error", "summary": str(exc), "findings": []}
            status = "error"
            error = str(exc)
        return (
            idx,
            {
                "viewport": cp["viewport"],
                "step_slug": cp["step_slug"],
                "rel_dir": cp["rel_dir"],
                "status": status,
                "error": error,
                "cached": hit,
                **norm,
            },
            hit,
        )

    ordered: list[dict[str, Any] | None] = [None] * len(tasks)
    if workers == 1 or len(tasks) <= 1:
        for i, t in enumerate(tasks):
            idx, rec, hit = _run_one(i, t)
            ordered[idx] = rec
            cache_hits += int(hit)
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = [pool.submit(_run_one, i, t) for i, t in enumerate(tasks)]
            for fut in as_completed(futs):
                idx, rec, hit = fut.result()
                ordered[idx] = rec
                cache_hits += int(hit)

    results = [r for r in ordered if r is not None]
    counts = {"blocker": 0, "warning": 0, "nit": 0}
    for r in results:
        for f in r.get("findings", []):
            counts[f["severity"]] = counts.get(f["severity"], 0) + 1

    out = {
        "mode": "single",
        "rubric_version": rubric.get("version", "1.0"),
        "provider": provider.name,
        "model": getattr(provider, "model", ""),
        "concurrency": workers,
        "cache_hits": cache_hits,
        "judged_at": datetime.now(timezone.utc).isoformat(),
        "evaluated_count": len(results),
        "finding_counts": counts,
        "results": results,
    }
    (run_dir / "judge.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    return out


def judge_diff_report(
    base_dir: Path,
    head_dir: Path,
    diff_data: dict[str, Any],
    *,
    provider: VLMProvider,
    rubric: dict[str, Any] | None = None,
    only_changed: bool = True,
    limit: int | None = None,
    concurrency: int = 2,
    cache_dir: Path | None = None,
) -> dict[str, Any]:
    """Run diff-aware before/after VLM evaluation on paired checkpoints (courtesy concurrency bounded)."""
    base_dir = Path(base_dir).resolve()
    head_dir = Path(head_dir).resolve()
    rubric = rubric or load_rubric()

    tasks: list[dict[str, Any]] = []
    for item in diff_data.get("pairs", []):
        if only_changed and not item.get("screenshot_changed") and not item.get("new_findings"):
            continue
        if limit is not None and len(tasks) >= limit:
            break
        head_cp_dir = head_dir / item["head_rel_dir"]
        head_png = head_cp_dir / "screen.png"
        if not head_png.is_file():
            continue
        tasks.append({"item": item, "head_cp_dir": head_cp_dir, "head_png": head_png})

    workers = _effective_workers(provider, concurrency)
    cache_hits = 0

    def _run_one(idx: int, task: dict[str, Any]) -> tuple[int, dict[str, Any], bool]:
        item = task["item"]
        head_cp_dir = task["head_cp_dir"]
        images: list[Path] = []
        base_rel = item.get("base_rel_dir")
        if base_rel:
            base_png = base_dir / base_rel / "screen.png"
            if base_png.is_file():
                images.append(base_png)
        images.append(task["head_png"])

        meta = json.loads((head_cp_dir / "meta.json").read_text(encoding="utf-8"))
        dom_metrics = json.loads((head_cp_dir / "dom_metrics.json").read_text(encoding="utf-8"))
        checks = json.loads((head_cp_dir / "checks.json").read_text(encoding="utf-8"))

        diff_ctx = (
            {
                "chrome_area_delta_pct": item.get("chrome_delta_pct"),
                "new_mechanical_findings": item.get("new_findings", [])[:8],
                "resolved_mechanical_findings": len(item.get("resolved_findings", [])),
            }
            if len(images) == 2
            else None
        )

        sys_p, usr_p = build_prompts(
            rubric=rubric, meta=meta, dom_metrics=dom_metrics, checks=checks, diff_context=diff_ctx
        )
        hit = False
        try:
            norm, hit = _eval_with_cache(
                provider=provider, sys_p=sys_p, usr_p=usr_p, images=images, cache_dir=cache_dir
            )
            status = "ok"
            error = None
        except Exception as exc:
            norm = {"overall_score": 0.0, "verdict": "error", "summary": str(exc), "findings": []}
            status = "error"
            error = str(exc)
        return (
            idx,
            {
                "viewport": item["viewport"],
                "step_slug": item["step_slug"],
                "head_rel_dir": item["head_rel_dir"],
                "base_rel_dir": base_rel,
                "status": status,
                "error": error,
                "cached": hit,
                **norm,
            },
            hit,
        )

    ordered: list[dict[str, Any] | None] = [None] * len(tasks)
    if workers == 1 or len(tasks) <= 1:
        for i, t in enumerate(tasks):
            idx, rec, hit = _run_one(i, t)
            ordered[idx] = rec
            cache_hits += int(hit)
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = [pool.submit(_run_one, i, t) for i, t in enumerate(tasks)]
            for fut in as_completed(futs):
                idx, rec, hit = fut.result()
                ordered[idx] = rec
                cache_hits += int(hit)

    results = [r for r in ordered if r is not None]
    counts = {"blocker": 0, "warning": 0, "nit": 0}
    for r in results:
        for f in r.get("findings", []):
            counts[f["severity"]] = counts.get(f["severity"], 0) + 1

    return {
        "mode": "diff",
        "rubric_version": rubric.get("version", "1.0"),
        "provider": provider.name,
        "model": getattr(provider, "model", ""),
        "concurrency": workers,
        "cache_hits": cache_hits,
        "judged_at": datetime.now(timezone.utc).isoformat(),
        "evaluated_count": len(results),
        "finding_counts": counts,
        "results": results,
    }
