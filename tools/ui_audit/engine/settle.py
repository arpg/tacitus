"""App-agnostic page quiescence (settle) detector.

Waits for:
  1. Optional target-provided settle selector (if present in DOM; safely ignored if absent)
  2. Document fonts ready
  3. DOM mutation quiet window (no structural mutations for quiet_ms)
  4. Two requestAnimationFrame ticks so layout & paint have committed
"""
from __future__ import annotations

import time
from typing import Any


_QUIET_JS = """({quietMs, maxWaitMs}) => new Promise((resolve) => {
  const start = performance.now();
  let lastMutation = start;
  const obs = new MutationObserver(() => { lastMutation = performance.now(); });
  if (document.documentElement) {
    obs.observe(document.documentElement, {
      subtree: true, childList: true, attributes: true,
      attributeFilter: ['class', 'style', 'hidden', 'open', 'aria-expanded', 'data-view']
    });
  }
  function tick() {
    const now = performance.now();
    if (now - lastMutation >= quietMs || now - start >= maxWaitMs) {
      obs.disconnect();
      requestAnimationFrame(() => requestAnimationFrame(() => resolve({
        waited_ms: Math.round(now - start),
        settled: (now - lastMutation) >= quietMs,
      })));
      return;
    }
    setTimeout(tick, 40);
  }
  setTimeout(tick, quietMs);
})"""


def settle_page(
    page: Any,
    *,
    settle_selector: str | None = None,
    quiet_ms: int = 220,
    max_wait_ms: int = 4000,
) -> dict[str, Any]:
    """Wait until the page looks visually and structurally settled."""
    t0 = time.monotonic()

    # Optional readiness hint: only wait if the attribute/selector pattern exists on the page.
    if settle_selector:
        try:
            # Check if the attribute exists at all (e.g., data-calls on <html>) before waiting.
            has_hint = page.evaluate(
                """(sel) => {
                  const m = sel.match(/\\[([a-zA-Z0-9_-]+)=/);
                  if (!m) return Boolean(document.querySelector(sel));
                  return document.documentElement && document.documentElement.hasAttribute(m[1]);
                }""",
                settle_selector,
            )
            if has_hint:
                page.wait_for_selector(settle_selector, state="attached", timeout=min(max_wait_ms, 3000))
        except Exception:
            pass

    try:
        page.evaluate("() => document.fonts ? document.fonts.ready.then(() => true) : true")
    except Exception:
        pass

    info = {"waited_ms": 0, "settled": True}
    try:
        info = page.evaluate(_QUIET_JS, {"quietMs": quiet_ms, "maxWaitMs": max_wait_ms})
    except Exception:
        info = {"waited_ms": int((time.monotonic() - t0) * 1000), "settled": False}

    return info
