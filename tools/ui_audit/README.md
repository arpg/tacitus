# `tools/ui_audit` — Orthogonal Responsive UI Audit & Pluggable VLM UX Gate

A standalone, app-agnostic pre-deployment UI screening suite with zero new Python dependencies (reuses Playwright and PyYAML).

It communicates with any web UI **exclusively over HTTP + Playwright** (zero imports from `botcore/`, `preprocessor/`, or `tests/`), so rapid frontend iteration does not break the suite.

---

## Architecture Overview (v1 → v4)

| Layer | Capabilities |
|---|---|
| **v1 — Core & Mechanical Invariants** | `TargetAdapter` (`url`, `cmd`, `tacitus_stub`), 6 device viewports (`viewports.yaml`), 8 semantic ARIA-driven generic journeys (`J1`–`J8`), `probe.js` (exact 2D chrome union area, mobile zoom-out overflow, `Range.getClientRects()` text-wrap counting, active drawer/modal scoping, `elementsFromPoint` occlusion), allowlist + shadow-mode registry, self-contained `report.html` with interactive SVG overlays. |
| **v2 — Diff Engine & Pluggable VLM Judge** | `compare` (SHA-256 screen diffs, chrome deltas, new vs. resolved findings, side-by-side `diff_report.html`), pluggable `VLMProvider` defaulting to OpenAI-compatible `qwen4` (vLLM/SGLang/Ollama `/v1`), bounded concurrency (`<= 4`), `<think>` tag stripping, and content-hashed result caching. |
| **v3 — Deep Ergonomics & Stress Matrix** | Built-in offline WCAG 2.1 AA probe (effective-background contrast ratio, unnamed controls, landmarks, dialog focus) + optional `axe-core` (`--axe-path`), stress variants (`default`, `dark`, `large_text` 150%, `reduced_motion`), multi-engine support (`--browser chromium --browser webkit`). |
| **v4 — CI Gate, Trends & Calibration** | Manual-dispatch `.github/workflows/ui-audit.yml`, policy gate & Markdown PR summaries (`gate`), append-only baseline trend tracking + SVG chart (`trend`), and an 8-bug + 1-clean **canary calibration suite** (`calibrate`) to verify mechanical and VLM recall/precision. |

---

## Configuring a VLM Endpoint (Optional, Zero Secrets in Repo)

The mechanical checks require **no model tokens**. When you opt in to VLM rubric review (`judge`, `compare --judge`, `calibrate --judge`), configure your endpoint via environment variables, CLI flags, or a local untracked profile at `~/.config/ui-audit/profile.env`:

```bash
# ~/.config/ui-audit/profile.env  (auto-loaded when present; never committed)
UI_AUDIT_VLM_BASE_URL=https://your-vlm-host.example.org/v1
UI_AUDIT_VLM_MODEL=qwen4-vl
UI_AUDIT_VLM_API_KEY_FILE=~/.vlm_api_key
UI_AUDIT_VLM_MAX_CONCURRENCY=2
```

Verify connectivity (read-only `GET /v1/models`, never loads or evicts models):
```bash
python3 -m tools.ui_audit health
```

---

## Common Workflows

```bash
# 1. Run mechanical responsive audit against the local web chat stub server
python3 -m tools.ui_audit run --target tacitus_stub

# 2. Or audit ANY live/staging URL (completely app-agnostic)
python3 -m tools.ui_audit run --url https://your-staging-app.example.com

# 3. Stress pass: light + dark + 150% Dynamic Type text scaling
python3 -m tools.ui_audit run \
  --target tacitus_stub \
  --viewport phone --viewport desktop \
  --variant default --variant dark --variant large_text

# 4. Run pluggable VLM review on an archived Run Bundle (reuses ~/.config/ui-audit/profile.env)
python3 -m tools.ui_audit judge /tmp/ui-audit-runs/<run-id> --vlm-concurrency 2 --check-model

# 5. Diff main vs. branch with optional diff-aware VLM review + gate decision
python3 -m tools.ui_audit compare /tmp/ui-audit-runs/base /tmp/ui-audit-runs/head \
  --judge --vlm-concurrency 2 --fail-on-blocker

# 6. Re-run mechanical checks offline after editing config/thresholds.yaml
python3 -m tools.ui_audit check /tmp/ui-audit-runs/<run-id>

# 7. Track chrome & issue trends across commits
python3 -m tools.ui_audit trend append /tmp/ui-audit-runs/<run-id> --history /tmp/ui-audit-history.jsonl
python3 -m tools.ui_audit trend report /tmp/ui-audit-history.jsonl --out /tmp/ui-audit-trends.html

# 8. Verify auditor + VLM recall/precision against 8 injected canary bugs + 1 clean baseline
python3 -m tools.ui_audit calibrate
python3 -m tools.ui_audit calibrate --judge --vlm-concurrency 2
```

---

## Swapping VLM Providers

- `--vlm-provider qwen4` *(default)* — OpenAI-compatible `/v1/chat/completions` with `enable_thinking=False` for fast, reliable JSON verdicts and polite concurrency cap (`<= 4`).
- `--vlm-provider openai --host http://127.0.0.1:8080/v1 --model ...` — Any OpenAI-compatible multimodal server (vLLM, SGLang, mlx-vlm, LM Studio).
- `--vlm-provider ollama --host http://127.0.0.1:11434 --model qwen4-vl` — Native Ollama `/api/chat`.
- `--vlm-provider command --vlm-cmd "./my_vlm_adapter.sh"` — Any external CLI (pipes JSON `{system_prompt, user_prompt, image_paths}` on stdin).
- `--vlm-provider mock` — Deterministic offline dry-run.
- Python API: `tools.ui_audit.judge.register_provider("my_vlm", MyProvider)`.
