/* Pure, read-only, app-agnostic DOM geometry, layout & offline WCAG probe.
 *
 * Returns a JSON-serializable snapshot of:
 *   - viewport dimensions & horizontal overflow (incl. mobile zoom-out detection)
 *   - visible chrome regions & exact 2D union area ratio
 *   - primary content region & unobstructed dimensions
 *   - open dialogs / active drawer overlays
 *   - visible interactive controls (rects, exact text-line wrap, clipping, occlusion)
 *   - offline WCAG 2.1 AA accessibility metrics (contrast, unnamed controls, landmarks, dialog focus)
 */
(expectedVp) => {
  const vw = window.innerWidth;
  const vh = window.innerHeight;
  const targetVw = expectedVp && expectedVp.width ? Math.min(vw, expectedVp.width) : vw;
  const vpArea = Math.max(1, vw * vh);

  function round1(n) {
    return Math.round(n * 10) / 10;
  }

  function toRect(r) {
    return {
      x: round1(r.left),
      y: round1(r.top),
      width: round1(r.width),
      height: round1(r.height),
    };
  }

  function clipToViewport(r) {
    const x1 = Math.max(0, r.left);
    const y1 = Math.max(0, r.top);
    const x2 = Math.min(vw, r.right);
    const y2 = Math.min(vh, r.bottom);
    if (x2 <= x1 || y2 <= y1) return null;
    return { x: x1, y: y1, width: x2 - x1, height: y2 - y1 };
  }

  function unionArea(rects) {
    if (!rects.length) return 0;
    const xs = [];
    for (const r of rects) {
      xs.push(r.x, r.x + r.width);
    }
    xs.sort((a, b) => a - b);
    let area = 0;
    for (let i = 0; i < xs.length - 1; i++) {
      const x1 = xs[i];
      const x2 = xs[i + 1];
      const dx = x2 - x1;
      if (dx <= 0.01) continue;
      const ys = [];
      for (const r of rects) {
        if (r.x <= x1 + 0.01 && r.x + r.width >= x2 - 0.01) {
          ys.push([r.y, r.y + r.height]);
        }
      }
      if (!ys.length) continue;
      ys.sort((a, b) => a[0] - b[0]);
      let curStart = ys[0][0];
      let curEnd = ys[0][1];
      let ySum = 0;
      for (let j = 1; j < ys.length; j++) {
        if (ys[j][0] <= curEnd) {
          curEnd = Math.max(curEnd, ys[j][1]);
        } else {
          ySum += curEnd - curStart;
          curStart = ys[j][0];
          curEnd = ys[j][1];
        }
      }
      ySum += curEnd - curStart;
      area += dx * ySum;
    }
    return area;
  }

  function isRendered(el) {
    if (!el || el.nodeType !== 1) return false;
    if (el.hidden || el.closest("[hidden], [inert], [aria-hidden='true']")) return false;
    const cs = getComputedStyle(el);
    if (cs.display === "none" || cs.visibility === "hidden" || parseFloat(cs.opacity) <= 0.01) {
      return false;
    }
    const r = el.getBoundingClientRect();
    return r.width > 0.5 && r.height > 0.5;
  }

  function hasClippedZeroByAncestor(el, rect) {
    let cur = el.parentElement;
    while (cur && cur !== document.documentElement) {
      const cs = getComputedStyle(cur);
      const ox = cs.overflowX;
      const oy = cs.overflowY;
      if (ox === "hidden" || ox === "clip" || oy === "hidden" || oy === "clip") {
        const pr = cur.getBoundingClientRect();
        if (pr.width <= 0.5 || pr.height <= 0.5) return true;
        if (rect.right <= pr.left + 0.5 || rect.left >= pr.right - 0.5) return true;
        if (rect.bottom <= pr.top + 0.5 || rect.top >= pr.bottom - 0.5) return true;
      }
      cur = cur.parentElement;
    }
    return false;
  }

  function accessibleName(el) {
    const aria = el.getAttribute("aria-label");
    if (aria && aria.trim()) return aria.trim().slice(0, 80);
    const labelledBy = el.getAttribute("aria-labelledby");
    if (labelledBy) {
      const text = labelledBy
        .split(/\s+/)
        .map((id) => document.getElementById(id)?.innerText || "")
        .join(" ")
        .trim();
      if (text) return text.slice(0, 80);
    }
    const title = el.getAttribute("title");
    const txt = (el.innerText || el.value || el.getAttribute("placeholder") || title || "").trim();
    if (txt) return txt.replace(/\s+/g, " ").slice(0, 80);
    // Check wrapped <label> or <label for=id>
    if (el.id) {
      const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (lbl && lbl.innerText) return lbl.innerText.trim().slice(0, 80);
    }
    const wrapLabel = el.closest("label");
    if (wrapLabel && wrapLabel.innerText) return wrapLabel.innerText.trim().slice(0, 80);
    const imgAlt = el.querySelector("img[alt]")?.getAttribute("alt");
    if (imgAlt && imgAlt.trim()) return imgAlt.trim().slice(0, 80);
    return "";
  }

  function shortSelector(el) {
    const tag = el.tagName.toLowerCase();
    const id = el.id ? `#${el.id}` : "";
    const role = el.getAttribute("role") ? `[role="${el.getAttribute("role")}"]` : "";
    const label = el.getAttribute("aria-label");
    if (id) return `${tag}${id}`;
    if (label) return `${tag}[aria-label="${label.slice(0, 40)}"]`;
    return `${tag}${role}`;
  }

  function insideVerticalScroller(el) {
    let cur = el.parentElement;
    while (cur && cur !== document.body && cur !== document.documentElement) {
      const cs = getComputedStyle(cur);
      if ((cs.overflowY === "auto" || cs.overflowY === "scroll") && cur.scrollHeight > cur.clientHeight + 2) {
        return cur;
      }
      cur = cur.parentElement;
    }
    return null;
  }

  // Exact rendered text-line counter via Range.getClientRects() (immune to icons/padding).
  function countTextLines(el) {
    const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT, null);
    const tops = [];
    let node;
    while ((node = walker.nextNode())) {
      if (!node.nodeValue || !node.nodeValue.trim()) continue;
      const parent = node.parentElement;
      if (!parent || !isRendered(parent)) continue;
      const range = document.createRange();
      range.selectNodeContents(node);
      for (const r of range.getClientRects()) {
        if (r.width > 1 && r.height > 1) {
          tops.push(r.top);
        }
      }
    }
    if (!tops.length) return 1;
    tops.sort((a, b) => a - b);
    let lines = 1;
    let prev = tops[0];
    for (let i = 1; i < tops.length; i++) {
      if (tops[i] - prev > 4) {
        lines++;
        prev = tops[i];
      }
    }
    return lines;
  }

  // Color parsing & WCAG 2.1 relative luminance / contrast ratio.
  function parseRGBA(str) {
    if (!str) return null;
    const m = str.match(/rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)(?:\s*,\s*([\d.]+))?\s*\)/i);
    if (!m) return null;
    return [parseFloat(m[1]), parseFloat(m[2]), parseFloat(m[3]), m[4] !== undefined ? parseFloat(m[4]) : 1];
  }

  function compositeOver(fg, bg) {
    const a = fg[3];
    return [
      fg[0] * a + bg[0] * (1 - a),
      fg[1] * a + bg[1] * (1 - a),
      fg[2] * a + bg[2] * (1 - a),
      1,
    ];
  }

  function effectiveBg(el) {
    const layers = [];
    let cur = el;
    while (cur && cur.nodeType === 1) {
      const c = parseRGBA(getComputedStyle(cur).backgroundColor);
      if (c && c[3] > 0.01) {
        layers.push(c);
        if (c[3] >= 0.99) break;
      }
      cur = cur.parentElement;
    }
    const isDark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
    let base = isDark ? [18, 18, 22, 1] : [255, 255, 255, 1];
    for (let i = layers.length - 1; i >= 0; i--) {
      base = compositeOver(layers[i], base);
    }
    return base;
  }

  function relLum(rgb) {
    const chan = rgb.slice(0, 3).map((v) => {
      const s = v / 255;
      return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
    });
    return 0.2126 * chan[0] + 0.7152 * chan[1] + 0.0722 * chan[2];
  }

  function contrastRatio(fg, bg) {
    const compFg = fg[3] < 0.99 ? compositeOver(fg, bg) : fg;
    const l1 = relLum(compFg);
    const l2 = relLum(bg);
    return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
  }

  // 1. Open dialogs / modal overlays & slide-out modal nav drawers
  const openDialogEls = [
    ...document.querySelectorAll("dialog[open], [role='dialog'], [role='alertdialog']"),
  ].filter((el) => isRendered(el) && clipToViewport(el.getBoundingClientRect()));

  const topDialog = openDialogEls.length ? openDialogEls[openDialogEls.length - 1] : null;

  // Detect an active slide-out modal drawer (fixed/absolute <nav> sitting above the page on narrow screens)
  let activeDrawerOverlay = null;
  if (!topDialog) {
    for (const nav of document.querySelectorAll("nav, [role='navigation']")) {
      if (!isRendered(nav)) continue;
      const cs = getComputedStyle(nav);
      if (cs.position !== "fixed" && cs.position !== "absolute") continue;
      const vis = clipToViewport(nav.getBoundingClientRect());
      if (!vis) continue;
      // Full-height overlay drawer (not a bottom tab bar)
      if (vis.height >= vh * 0.65 && vis.width >= 160 && vis.width < vw * 0.95) {
        const z = parseInt(cs.zIndex, 10) || 0;
        if (z > 0) {
          activeDrawerOverlay = nav;
          break;
        }
      }
    }
  }

  const dialogs = openDialogEls.map((el) => {
    const r = el.getBoundingClientRect();
    const hasClose = Boolean(
      el.querySelector(
        "button[aria-label*='close' i], button[aria-label*='cancel' i], button[aria-label*='dismiss' i], button[type='submit'], [data-close]"
      ) ||
        [...el.querySelectorAll("button")].some((b) =>
          /^(close|cancel|done|ok|dismiss|back)$/i.test((b.innerText || "").trim())
        )
    );
    return {
      selector: shortSelector(el),
      name: accessibleName(el),
      rect: toRect(r),
      clipped_x: r.left < -2 || r.right > targetVw + 2,
      clipped_y: r.top < -2 || r.bottom > vh + 2,
      has_close_affordance: hasClose,
      contains_active_focus: el.contains(document.activeElement),
    };
  });

  // 2. Chrome classification (semantic landmarks + edge-docked sticky/fixed bars)
  const chromeSet = new Set();
  const chromeCandidates = [
    ...document.querySelectorAll(
      "[data-ui-audit='chrome'], nav, header, footer, [role='navigation'], [role='banner'], [role='tablist'], [role='toolbar'], [role='contentinfo'], form"
    ),
  ];

  for (const el of chromeCandidates) {
    if (el.getAttribute("data-ui-audit") === "ignore" || el.getAttribute("data-ui-audit") === "content") continue;
    if (topDialog && !topDialog.contains(el)) continue;
    if (!isRendered(el)) continue;
    const raw = el.getBoundingClientRect();
    const vis = clipToViewport(raw);
    if (!vis) continue;
    if (hasClippedZeroByAncestor(el, raw)) continue;

    if (el.tagName === "FORM") {
      if (el.closest("dialog")) continue;
      if (vis.height / vh > 0.35) continue;
    }

    if (vis.width * vis.height > vpArea * 0.92 && el.tagName !== "NAV") continue;
    chromeSet.add(el);
  }

  for (const el of document.querySelectorAll("div, section, aside")) {
    if (chromeSet.has(el)) continue;
    if (el.getAttribute("data-ui-audit") === "ignore" || el.getAttribute("data-ui-audit") === "content") continue;
    if (topDialog && !topDialog.contains(el)) continue;
    const cs = getComputedStyle(el);
    if (cs.position !== "fixed" && cs.position !== "sticky") continue;
    if (!isRendered(el)) continue;
    const raw = el.getBoundingClientRect();
    const vis = clipToViewport(raw);
    if (!vis) continue;
    const areaRatio = (vis.width * vis.height) / vpArea;
    if (areaRatio > 0.02 && areaRatio < 0.65) {
      chromeSet.add(el);
    }
  }

  const chromeEls = [...chromeSet].filter((el) => {
    let p = el.parentElement;
    while (p) {
      if (chromeSet.has(p)) return false;
      p = p.parentElement;
    }
    return true;
  });

  const chromeRegions = [];
  const chromeVisRects = [];
  for (const el of chromeEls) {
    const raw = el.getBoundingClientRect();
    const vis = clipToViewport(raw);
    if (!vis) continue;
    chromeVisRects.push(vis);
    chromeRegions.push({
      selector: shortSelector(el),
      tag: el.tagName.toLowerCase(),
      name: accessibleName(el),
      rect: { x: round1(vis.x), y: round1(vis.y), width: round1(vis.width), height: round1(vis.height) },
      area_ratio: round1(((vis.width * vis.height) / vpArea) * 1000) / 1000,
    });
  }

  const chromeArea = unionArea(chromeVisRects);
  const chromeAreaRatio = Math.min(1, chromeArea / vpArea);

  // 3. Primary content region
  let contentEl =
    document.querySelector("[data-ui-audit='content']") ||
    [...document.querySelectorAll("main, [role='main']")].find(
      (el) => isRendered(el) && clipToViewport(el.getBoundingClientRect())
    );

  if (!contentEl) {
    let bestArea = 0;
    for (const el of document.querySelectorAll("section, article, div")) {
      if (chromeSet.has(el) || el.closest("nav, header, footer, dialog")) continue;
      if (!isRendered(el)) continue;
      const vis = clipToViewport(el.getBoundingClientRect());
      if (!vis) continue;
      const a = vis.width * vis.height;
      if (a > bestArea && a < vpArea * 0.98) {
        bestArea = a;
        contentEl = el;
      }
    }
  }

  let contentInfo = null;
  if (contentEl) {
    const raw = contentEl.getBoundingClientRect();
    const vis = clipToViewport(raw);
    if (vis) {
      const overlappingChrome = chromeVisRects
        .map((c) => {
          const x1 = Math.max(vis.x, c.x);
          const y1 = Math.max(vis.y, c.y);
          const x2 = Math.min(vis.x + vis.width, c.x + c.width);
          const y2 = Math.min(vis.y + vis.height, c.y + c.height);
          return x2 > x1 && y2 > y1 ? { x: x1, y: y1, width: x2 - x1, height: y2 - y1 } : null;
        })
        .filter(Boolean);
      const overlapArea = unionArea(overlappingChrome);
      const contentBoxArea = vis.width * vis.height;
      const unobstructedArea = Math.max(0, contentBoxArea - overlapArea);

      let topCut = vis.y;
      let bottomCut = vis.y + vis.height;
      let leftCut = vis.x;
      let rightCut = vis.x + vis.width;
      for (const c of overlappingChrome) {
        if (c.width >= vis.width * 0.6) {
          if (c.y <= vis.y + 8) topCut = Math.max(topCut, c.y + c.height);
          else if (c.y + c.height >= vis.y + vis.height - 8) bottomCut = Math.min(bottomCut, c.y);
        } else if (c.height >= vis.height * 0.6) {
          if (c.x <= vis.x + 8) leftCut = Math.max(leftCut, c.x + c.width);
          else if (c.x + c.width >= vis.x + vis.width - 8) rightCut = Math.min(rightCut, c.x);
        }
      }
      contentInfo = {
        selector: shortSelector(contentEl),
        rect: { x: round1(vis.x), y: round1(vis.y), width: round1(vis.width), height: round1(vis.height) },
        unobstructed_rect: {
          x: round1(leftCut),
          y: round1(topCut),
          width: round1(Math.max(0, rightCut - leftCut)),
          height: round1(Math.max(0, bottomCut - topCut)),
        },
        unobstructed_area_ratio: round1((unobstructedArea / vpArea) * 1000) / 1000,
      };
    }
  }

  // 4. Horizontal overflow (catches both desktop scrollWidth overflow and mobile zoom-out overflow)
  const docEl = document.documentElement;
  const rootOverflowX = Math.max(0, round1(docEl.scrollWidth - targetVw));

  // 5. Visible interactive controls (scoped to topmost active dialog or active overlay drawer)
  const INTERACTIVE_SEL =
    "a[href], button, input:not([type='hidden']), textarea, select, [role='button'], [role='link'], [role='tab'], [role='switch'], [role='checkbox'], [role='menuitem'], summary";

  const scopeRoot = topDialog || activeDrawerOverlay || document;
  const interactive = [];
  const unnamedControls = [];

  for (const el of scopeRoot.querySelectorAll(INTERACTIVE_SEL)) {
    if (el.getAttribute("data-ui-audit") === "ignore") continue;
    if (el.disabled || el.getAttribute("aria-disabled") === "true") continue;
    if (!isRendered(el)) continue;
    const r = el.getBoundingClientRect();
    const vis = clipToViewport(r);
    if (!vis) continue;
    if (hasClippedZeroByAncestor(el, r)) continue;
    const scroller = insideVerticalScroller(el);
    const visRatio = (vis.width * vis.height) / Math.max(1, r.width * r.height);
    if (scroller && visRatio < 0.5) continue;

    const cs = getComputedStyle(el);
    const fontSize = parseFloat(cs.fontSize) || 0;
    const text = (el.innerText || "").trim().replace(/\s+/g, " ");
    const name = accessibleName(el);
    const estLines = text ? countTextLines(el) : 1;

    if (!name && !(el.tagName === "INPUT" && el.getAttribute("placeholder"))) {
      unnamedControls.push({
        selector: shortSelector(el),
        tag: el.tagName.toLowerCase(),
        rect: { x: round1(vis.x), y: round1(vis.y), width: round1(vis.width), height: round1(vis.height) },
      });
    }

    // Hit-test center point for occlusion (also treat sibling inside same interactive container carefully).
    const cx = Math.min(vw - 1, Math.max(1, vis.x + vis.width / 2));
    const cy = Math.min(vh - 1, Math.max(1, vis.y + vis.height / 2));
    const hits = document.elementsFromPoint(cx, cy);
    let occluded = false;
    let occludedBy = null;
    for (const h of hits) {
      if (h === el || el.contains(h) || h.contains(el)) {
        occluded = false;
        break;
      }
      const hcs = getComputedStyle(h);
      if (hcs.pointerEvents === "none") continue;
      // If hit element is a tiny decorative/non-interactive child inside the same parent button/row wrapper, skip.
      if (el.parentElement && el.parentElement === h.parentElement && h.tagName === "SPAN" && !h.onclick) {
        continue;
      }
      occluded = true;
      occludedBy = shortSelector(h);
      break;
    }

    const clippedX = r.left < -2 || r.right > targetVw + 2;
    const clippedY = !scroller && (r.top < -2 || r.bottom > vh + 2);
    const isInlineLink = el.tagName === "A" && cs.display === "inline";

    interactive.push({
      selector: shortSelector(el),
      tag: el.tagName.toLowerCase(),
      type: (el.getAttribute("type") || "").toLowerCase(),
      role: el.getAttribute("role") || "",
      name,
      text_len: text.length,
      rect: toRect(r),
      visible_rect: { x: round1(vis.x), y: round1(vis.y), width: round1(vis.width), height: round1(vis.height) },
      font_size_px: round1(fontSize),
      estimated_lines: estLines,
      is_inline_link: isInlineLink,
      in_scroller: Boolean(scroller),
      clipped_x: clippedX,
      clipped_y: clippedY,
      occluded,
      occluded_by: occludedBy,
    });
  }

  // 6. Offline WCAG 2.1 AA contrast & landmark audit
  const contrastIssues = [];
  const textEls = scopeRoot.querySelectorAll("h1, h2, h3, h4, p, button, a[href], label, li, th, td, summary");
  let checkedContrast = 0;
  for (const el of textEls) {
    if (checkedContrast >= 80) break;
    if (el.getAttribute("data-ui-audit") === "ignore") continue;
    if (!isRendered(el)) continue;
    // Check elements that directly own text so we don't duplicate ancestor/child text.
    const ownText = [...el.childNodes]
      .filter((n) => n.nodeType === 3)
      .map((n) => (n.nodeValue || "").trim())
      .join(" ")
      .trim();
    if (ownText.length < 2) continue;
    const vis = clipToViewport(el.getBoundingClientRect());
    if (!vis || vis.width < 4 || vis.height < 4) continue;
    checkedContrast++;

    const cs = getComputedStyle(el);
    const fg = parseRGBA(cs.color);
    if (!fg) continue;
    const bg = effectiveBg(el);
    const cr = contrastRatio(fg, bg);
    const fs = parseFloat(cs.fontSize) || 14;
    const fw = parseInt(cs.fontWeight, 10) || 400;
    const isLarge = fs >= 24 || (fs >= 18.66 && fw >= 700);
    const minReq = isLarge ? 3.0 : 4.5;
    if (cr < minReq) {
      contrastIssues.push({
        selector: shortSelector(el),
        text: ownText.slice(0, 50),
        contrast_ratio: round1(cr),
        required_ratio: minReq,
        font_size_px: round1(fs),
        rect: { x: round1(vis.x), y: round1(vis.y), width: round1(vis.width), height: round1(vis.height) },
      });
    }
  }

  const a11y = {
    has_lang: Boolean(document.documentElement && document.documentElement.getAttribute("lang")),
    has_main_landmark: Boolean(document.querySelector("main, [role='main']")),
    has_h1: Boolean(document.querySelector("h1")),
    unnamed_controls: unnamedControls.slice(0, 15),
    contrast_issues: contrastIssues.slice(0, 15),
    axe_violations: [],
  };

  return {
    url: location.href,
    title: document.title,
    viewport: { width: vw, height: vh },
    has_open_dialog: Boolean(topDialog),
    has_active_drawer: Boolean(activeDrawerOverlay),
    dialogs,
    root_overflow_x_px: rootOverflowX,
    chrome: {
      area_ratio: round1(chromeAreaRatio * 1000) / 1000,
      regions: chromeRegions,
    },
    content: contentInfo,
    interactive_count: interactive.length,
    interactive,
    a11y,
  };
}
