"""Generic user journeys (J1-J8) built strictly on semantic roles and affordances."""
from __future__ import annotations

import re

from .base import DESTRUCTIVE_RE, Journey, JourneyContext, slugify


def _find_list_rows(page) -> list[dict]:
    """Generically discover clickable list/feed rows (skipping narrow filter pills/chips)."""
    return page.evaluate(
        """() => {
          const vw = window.innerWidth, vh = window.innerHeight;
          const candidates = [
            ...document.querySelectorAll(
              "section a, section button, [role='list'] [role='listitem'], [role='listbox'] [role='option'], main a, main button"
            ),
          ];
          const rows = [];
          for (const el of candidates) {
            if (el.closest("nav, header, footer, dialog, form")) continue;
            if (el.hidden || el.closest("[hidden]")) continue;
            // Skip toggle/filter chips (aria-pressed / role=tab / role=switch)
            if (el.hasAttribute("aria-pressed") || el.getAttribute("role") === "switch" || el.getAttribute("role") === "tab") {
              continue;
            }
            const r = el.getBoundingClientRect();
            if (r.width < 150 || r.height < 36) continue;
            if (r.right <= 0 || r.left >= vw || r.bottom <= 0 || r.top >= vh) continue;
            const txt = (el.innerText || el.getAttribute("aria-label") || "").trim().replace(/\\s+/g, " ");
            if (txt.length < 4) continue;
            rows.push({
              x: r.left + r.width / 2,
              y: r.top + r.height / 2,
              width: r.width,
              height: r.height,
              text: txt.slice(0, 60),
            });
          }
          // Prefer taller/wider full-row items first
          rows.sort((a, b) => (b.width * b.height) - (a.width * a.height));
          return rows.slice(0, 12);
        }"""
    )


def _find_menu_toggle(ctx: JourneyContext):
    candidates = ctx.page.locator(
        "button[aria-label*='menu' i], button[aria-label*='navigation' i], "
        "button[aria-label*='sidebar' i], button[aria-controls]"
    )
    for i in range(min(candidates.count(), 10)):
        el = candidates.nth(i)
        label = ctx.accessible_label(el)
        if DESTRUCTIVE_RE.search(label):
            continue
        if re.search(r"menu|nav|sidebar|drawer|channels", label, re.I) and ctx.is_visible_in_viewport(el):
            return el
    return None


class J1Landing(Journey):
    id = "j1_landing"
    name = "Initial Landing & First Impression"
    description = "Cold load audit of above-the-fold layout, chrome footprint, and runtime hygiene."

    def run(self, ctx: JourneyContext) -> str:
        ctx.capture("landing_default", "Initial settled view right after page load.")
        return "Captured initial landing view."


class J2Navigation(Journey):
    id = "j2_navigation"
    name = "Navigation Chrome & Menu Expansion"
    description = "Audits menu toggles/drawers on narrow screens and persistent nav/resizers on wide screens."

    def run(self, ctx: JourneyContext) -> str:
        page = ctx.page
        notes: list[str] = []
        toggle = _find_menu_toggle(ctx)

        if toggle is not None:
            if ctx.safe_click(toggle):
                ctx.capture("nav_open", "Navigation menu/drawer expanded via its toggle button.")
                notes.append("opened nav toggle")
                try:
                    page.keyboard.press("Escape")
                    ctx.settle()
                except Exception:
                    pass
                try:
                    vp = page.viewport_size or {"width": ctx.viewport.width, "height": ctx.viewport.height}
                    page.mouse.click(vp["width"] - 8, vp["height"] // 2)
                    ctx.settle()
                except Exception:
                    pass
                ctx.capture("nav_closed", "View after dismissing the navigation menu.")
        else:
            sep = page.locator("[role='separator'][aria-orientation='vertical']").first
            if sep.count() > 0 and ctx.is_visible_in_viewport(sep):
                box = sep.bounding_box()
                if box:
                    cx = box["x"] + box["width"] / 2
                    cy = box["y"] + box["height"] / 2
                    try:
                        page.mouse.move(cx, cy)
                        page.mouse.down()
                        page.mouse.move(cx + 120, cy, steps=5)
                        page.mouse.up()
                        ctx.settle()
                        ctx.capture("nav_resized_wide", "Persistent navigation dragged wider to test content squeeze.")
                        page.mouse.dblclick(cx + 120, cy)
                        ctx.settle()
                        notes.append("dragged vertical nav separator")
                    except Exception:
                        pass
            if not notes:
                ctx.capture("nav_persistent", "Persistent navigation layout (no collapsible menu toggle visible).")
                notes.append("persistent nav audited")

        return "; ".join(notes)


class J3Destinations(Journey):
    id = "j3_destinations"
    name = "Top-Level Destination Crawl"
    description = "Visits visible top-level navigation links and tabs to audit secondary surfaces."

    def __init__(self, max_destinations: int = 5) -> None:
        self.max_destinations = max_destinations

    def run(self, ctx: JourneyContext) -> str:
        page = ctx.page
        visited: list[str] = []
        seen_labels: set[str] = set()

        nav_items = page.locator("nav a[href], [role='tablist'] [role='tab'], nav button")
        count = min(nav_items.count(), 25)
        targets: list[tuple[int, str]] = []
        for i in range(count):
            el = nav_items.nth(i)
            if not ctx.is_visible_in_viewport(el):
                continue
            label = ctx.accessible_label(el)
            if not label or DESTRUCTIVE_RE.search(label):
                continue
            try:
                if el.get_attribute("aria-haspopup") in ("dialog", "menu"):
                    continue
            except Exception:
                pass
            if re.search(r"^(menu|close|cancel|mark all|new message|new room|install)$", label, re.I):
                continue
            key = slugify(label)
            if key in seen_labels:
                continue
            seen_labels.add(key)
            targets.append((i, label))
            if len(targets) >= self.max_destinations:
                break

        for idx, label in targets:
            el = nav_items.nth(idx)
            if ctx.safe_click(el):
                ctx.capture(f"dest_{slugify(label)}", f"Navigated to top-level destination '{label}'.")
                visited.append(label)
                ctx.dismiss_top_dialog()

        if not visited:
            return "Skipped: no visible non-dialog top-level navigation destinations found."
        return f"Visited {len(visited)} destination(s): {', '.join(visited)}"


class J4Drilldown(Journey):
    id = "j4_drilldown"
    name = "List-to-Detail Drilldown & Back Flow"
    description = "Clicks items in a list/feed view to verify detail rendering and Back navigation."

    def run(self, ctx: JourneyContext) -> str:
        page = ctx.page
        rows = _find_list_rows(page)
        if not rows:
            return "Skipped: no visible list/feed rows found for drilldown."

        picked = next((r for r in rows if not DESTRUCTIVE_RE.search(r["text"])), None)
        if not picked:
            return "Skipped: all visible rows matched destructive filter."

        page.mouse.click(picked["x"], picked["y"])
        ctx.settle()
        ctx.capture("detail_open", f"Opened list item '{picked['text']}'.")

        back_btn = page.locator("button[aria-label*='back' i], a[aria-label*='back' i]").first
        if back_btn.count() > 0 and ctx.is_visible_in_viewport(back_btn):
            if ctx.safe_click(back_btn):
                ctx.capture("detail_returned", "Returned to list view via Back control.")
                return f"Opened '{picked['text']}' and returned via Back button."

        return f"Opened '{picked['text']}' (split-pane or inline detail view)."


class J5InputKeyboard(Journey):
    id = "j5_input_keyboard"
    name = "Primary Input & Virtual Keyboard Squeeze"
    description = "Focuses primary text input, tests multi-line growth, and emulates mobile soft keyboard height."

    def _find_visible_input(self, ctx: JourneyContext):
        page = ctx.page
        inputs = page.locator("textarea, input[type='text'], input[type='search'], [contenteditable='true']")
        for i in range(min(inputs.count(), 10)):
            el = inputs.nth(i)
            if ctx.is_visible_in_viewport(el):
                return el
        return None

    def run(self, ctx: JourneyContext) -> str:
        page = ctx.page
        field = self._find_visible_input(ctx)

        # On mobile list-first layouts, drill into the first real list row to reach the detail composer.
        if field is None:
            rows = _find_list_rows(page)
            picked = next((r for r in rows if not DESTRUCTIVE_RE.search(r["text"])), None)
            if picked:
                page.mouse.click(picked["x"], picked["y"])
                ctx.settle()
                field = self._find_visible_input(ctx)

        if field is None:
            return "Skipped: no visible text input or composer found."

        try:
            field.click(timeout=2000)
            field.fill("Quick layout check on this input field.")
            ctx.settle()
            ctx.capture("input_short", "Primary text input focused with short text.")

            tag = field.evaluate("(el) => el.tagName.toLowerCase()")
            if tag == "textarea":
                field.fill(
                    "Line one of a multi-line message to test composer growth.\n"
                    "Line two checks whether adjacent controls stay visible.\n"
                    "Line three ensures content above does not collapse completely.\n"
                    "Line four checks scrolling and maximum height caps."
                )
                ctx.settle()
                ctx.capture("input_multiline", "Multi-line text entered in primary composer.")

            if ctx.viewport.is_mobile and ctx.viewport.height >= 600:
                kb_height = max(320, int(ctx.viewport.height * 0.50))
                page.set_viewport_size({"width": ctx.viewport.width, "height": kb_height})
                field.scroll_into_view_if_needed()
                ctx.settle()
                ctx.capture(
                    "input_keyboard_open",
                    f"Simulated mobile virtual keyboard (viewport shrunk to {ctx.viewport.width}x{kb_height}).",
                    simulated_keyboard_height=kb_height,
                )
                page.set_viewport_size({"width": ctx.viewport.width, "height": ctx.viewport.height})
                ctx.settle()
        finally:
            try:
                field.fill("")
            except Exception:
                pass

        return "Tested text input focus, growth, and keyboard squeeze."


class J6Overlays(Journey):
    id = "j6_overlays"
    name = "Dialogs, Sheets & Overlays Exploration"
    description = "Discovers visible dialog/menu triggers (including drawer-hosted ones), audits overlays, and verifies dismissal."

    def __init__(self, max_overlays: int = 4) -> None:
        self.max_overlays = max_overlays

    def _collect_triggers(self, ctx: JourneyContext):
        triggers = ctx.page.locator(
            "button[aria-haspopup='dialog'], button[aria-haspopup='menu'], "
            "button[aria-label*='settings' i], button[aria-label*='find' i], button[aria-label*='search' i]"
        )
        found: list[tuple[int, str]] = []
        seen: set[str] = set()
        for i in range(min(triggers.count(), 18)):
            el = triggers.nth(i)
            if ctx.is_visible_in_viewport(el):
                label = ctx.accessible_label(el) or f"dialog_{i}"
                if not DESTRUCTIVE_RE.search(label) and slugify(label) not in seen:
                    seen.add(slugify(label))
                    found.append((i, label))
        return triggers, found

    def run(self, ctx: JourneyContext) -> str:
        page = ctx.page
        opened: list[str] = []

        triggers, visible_indices = self._collect_triggers(ctx)
        # If collapsed nav hides Settings/Find on narrow/tablet screens, open nav once to discover them.
        if not visible_indices:
            toggle = _find_menu_toggle(ctx)
            if toggle is not None and ctx.safe_click(toggle):
                triggers, visible_indices = self._collect_triggers(ctx)

        for idx, label in visible_indices[: self.max_overlays]:
            el = triggers.nth(idx)
            if not ctx.safe_click(el):
                continue
            dlg = page.locator("dialog[open], [role='dialog']:visible, [role='menu']:visible").last
            try:
                if dlg.count() > 0 and dlg.is_visible(timeout=500):
                    slug = slugify(label)
                    ctx.capture(f"overlay_{slug}", f"Opened overlay via '{label}'.")
                    opened.append(label)

                    sub_btns = dlg.locator("button:visible")
                    for j in range(min(sub_btns.count(), 6)):
                        sb = sub_btns.nth(j)
                        sl = ctx.accessible_label(sb)
                        if not sl or DESTRUCTIVE_RE.search(sl):
                            continue
                        if re.search(r"^(close|cancel|back|done|ok)$", sl, re.I):
                            continue
                        if ctx.safe_click(sb, timeout_ms=1000):
                            ctx.capture(f"overlay_{slug}_sub", f"Drilled into '{sl}' inside '{label}'.")
                            break
            finally:
                ctx.dismiss_top_dialog()

        if not opened:
            return "Skipped: no visible dialog/overlay triggers found at this viewport."
        return f"Audited {len(opened)} overlay(s): {', '.join(opened)}"


class J7ScrollStress(Journey):
    id = "j7_scroll_stress"
    name = "Scroll Depth & Sticky Chrome Audit"
    description = "Scrolls the primary content container to mid and bottom positions to catch sticky chrome stacking."

    def _find_scroller(self, page):
        return page.evaluate(
            """() => {
              const candidates = [...document.querySelectorAll("main, [role='main'], section, div")].filter((el) => {
                if (el.hidden || el.closest("[hidden], dialog")) return false;
                const cs = getComputedStyle(el);
                const r = el.getBoundingClientRect();
                return (cs.overflowY === "auto" || cs.overflowY === "scroll") &&
                       el.scrollHeight > el.clientHeight + 60 &&
                       r.width > 180 && r.height > 150;
              });
              candidates.sort((a, b) => (b.clientWidth * b.clientHeight) - (a.clientWidth * a.clientHeight));
              const target = candidates[0];
              if (!target) {
                const maxY = document.documentElement.scrollHeight - window.innerHeight;
                return maxY > 60 ? { mode: "window", maxY } : null;
              }
              target.setAttribute("data-ui-audit-scroller", "1");
              return { mode: "element", maxY: target.scrollHeight - target.clientHeight };
            }"""
        )

    def run(self, ctx: JourneyContext) -> str:
        page = ctx.page
        scroll_info = self._find_scroller(page)

        # If landing view is short, drill into the first list item to find a scrollable detail view.
        if not scroll_info:
            rows = _find_list_rows(page)
            picked = next((r for r in rows if not DESTRUCTIVE_RE.search(r["text"])), None)
            if picked:
                page.mouse.click(picked["x"], picked["y"])
                ctx.settle()
                scroll_info = self._find_scroller(page)

        if not scroll_info:
            return "Skipped: no container with sufficient vertical scroll depth (>60px)."

        for label, frac in [("scroll_mid", 0.5), ("scroll_bottom", 1.0)]:
            y = int(scroll_info["maxY"] * frac)
            if scroll_info["mode"] == "window":
                page.evaluate("(top) => window.scrollTo(0, top)", y)
            else:
                page.evaluate(
                    "(top) => { const el = document.querySelector('[data-ui-audit-scroller=\"1\"]'); if (el) el.scrollTop = top; }",
                    y,
                )
            ctx.settle()
            ctx.capture(label, f"Primary content scrolled to {int(frac * 100)}% ({y}px).")

        return f"Audited scroll positions up to {scroll_info['maxY']}px."


class J8Controls(Journey):
    id = "j8_controls"
    name = "Non-Destructive Control & Disclosure Sweep"
    description = "Tests visible disclosures, segmented controls, and switches for layout stability."

    def __init__(self, max_controls: int = 4) -> None:
        self.max_controls = max_controls

    def run(self, ctx: JourneyContext) -> str:
        page = ctx.page
        controls = page.locator(
            "[aria-expanded], [role='switch'], [aria-pressed], details > summary"
        )
        toggled: list[str] = []
        for i in range(min(controls.count(), 20)):
            if len(toggled) >= self.max_controls:
                break
            el = controls.nth(i)
            if not ctx.is_visible_in_viewport(el):
                continue
            label = ctx.accessible_label(el) or f"control_{i}"
            if DESTRUCTIVE_RE.search(label):
                continue
            if ctx.safe_click(el):
                ctx.capture(f"control_{slugify(label)}", f"Toggled interactive control '{label}'.")
                toggled.append(label)
                ctx.safe_click(el)

        if not toggled:
            return "Skipped: no visible non-destructive disclosure/switch controls found on initial screen."
        return f"Swept {len(toggled)} control(s): {', '.join(toggled)}"


GENERIC_JOURNEYS: list[Journey] = [
    J1Landing(),
    J2Navigation(),
    J3Destinations(),
    J4Drilldown(),
    J5InputKeyboard(),
    J6Overlays(),
    J7ScrollStress(),
    J8Controls(),
]
