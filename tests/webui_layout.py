"""The web app's layout rules, checked by geometry (tests/test_webui_no_overlap*.py,
tests/test_webui_popovers.py): what a person sees as a collision, as a
class, at every window size the app meets.

`RULES` runs in the page and answers each place the screen breaks a rule:

  - overlap: two controls a person can see (buttons, links, fields,
    options, toggles) never share pixels, and no control is partly under
    another element, save one that scrolls under an overlay above its
    scroller (the conversation under its header, a list under a popover)
    or under its scroller's own sticky header (a dialog's title bar);
  - clipped: a control is cut by its scroll container only along an axis
    that container scrolls and has room to show it (a row of chips that
    scrolls sideways may cut a chip at its end; a row a chip is taller
    than may not cut it at its foot);
  - overlay: an element drawn over a scroller (a header, a popover, a
    sticky heading) is opaque and drawn above it, so nothing that scrolls
    under it shows through;
  - popover: a popover or a dialog lies inside what the screen shows, has
    an edge a person can see (a border that stands out from it, or a scrim
    behind it), its parts (a search field, filters, a list) do not
    overlap, and one that covers most of a pane dims the rest of it;
  - place: the top row's control is whole inside its row with room for a
    word of its name, a picked project's colour shows under the row, and
    the open Projects menu marks the row the control names.

`SIZES` is the grid: the computer's windows, the phones' screens (the
owner's foldable among them) and the keyboard-up sizes of the short-screen
tests. `open_app` opens the app at one of them on made-up data that
reaches the edges: thirty projects, one with a long name, a topic with a
long title, a long reply, a mail digest, and a status light with a
warning, a notice to read and a long history (status_summary). Made-up data only.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import home_fixtures as F  # noqa: E402
from webui_browser import FAKE_VIEWPORT, echoed, first_drawn, settled, wait_for  # noqa: E402

# (width, height, how): a computer's window, a phone's screen (touch), or a
# phone with its keyboard up (touch; the third number is the height the
# keyboard leaves), as tests/test_webui_short_screen.py has them.
DESKTOP = [(1187, 857), (1440, 900), (1024, 700), (1280, 600)]
PHONES = [(382, 678), (594, 820), (669, 380), (867, 587), (951, 585)]  # the foldable open on its side, as an app and in Safari
KEYBOARD = [(951, 400, 230), (867, 587, 241), (669, 380, 220), (382, 678, 306), (382, 678, 400), (594, 820, 420)]
SIZES = [(w, h, 0) for w, h in DESKTOP] + [(w, h, 0) for w, h in PHONES] + list(KEYBOARD)
# The grid by area for every_state, a file of its own each (tests/test_webui_no_overlap.py and its _short, _phones and
# _keyboard siblings), so no file nears the wall's soft limit; together they are SIZES, each size once.
AREAS = {"windows": [(1187, 857, 0), (1440, 900, 0)], "short windows": [(1024, 700, 0), (1280, 600, 0)],
         "phones": [(w, h, 0) for w, h in PHONES], "keyboard": list(KEYBOARD)}
TOUCH = {"has_touch": True, "is_mobile": True, "device_scale_factor": 2}

LONG_PROJECT = "A project whose name runs on well past what the control at the top can hold"
LONG_TITLE = ("Plan the spring review with every session, room, speaker and coffee break written out on one "
              "long line so the header has to cut it somewhere")
LONG_ASK = "Summarise the field notes"
PROJECTS = [f"Project {i:02d}" for i in range(1, 29)] + [LONG_PROJECT]


def status_summary():
    """The status light's summary at the edges: a warning, a notice to read
    with Got it, and two weeks of history (an entry still so, reports with
    their details, entries with changes, long words), as the bot sends it."""
    import time
    now = time.time()
    hist = [{"key": f"mail-service@{int(now - 7200)}", "id": "mail-service", "level": "warn",
             "title": "Outlook is not answering", "line": "Outlook is not answering, so mail is not read for now.",
             "since": now - 7200, "until": None, "how": "", "details": True,
             "changes": [{"at": now - 3600, "what": "back", "level": "warn", "title": "Outlook is not answering"}]}]
    for i in range(1, 25):
        at = now - i * 13 * 3600
        if i % 3 == 0:
            hist.append({"key": f"event:{i}", "id": f"event:{i}", "level": "info", "title": "Nightly look at open items",
                         "line": "Tacitus went through the open items overnight.", "since": at, "until": at,
                         "how": "event", "changes": [], "details": True})
        else:
            hist.append({"key": f"service:x@{int(at)}", "id": "service:x", "level": "problem" if i % 2 else "warn",
                         "title": "A service that keeps a rather long name is not answering at all",
                         "line": "One of the services Tacitus uses is not answering.", "since": at - 5400, "until": at,
                         "how": "read" if i % 5 == 0 else "fixed", "details": i % 4 == 0,
                         "changes": [{"at": at - 3600, "what": "changed", "level": "problem",
                                      "title": "A service that keeps a rather long name stopped answering"}]})
    conds = [{"id": "notice:9", "level": "warn", "title": "Your rules changed",
              "line": "A standing rule or a setting that guides Tacitus changed since yesterday.",
              "todo": "Read the list. If you did not ask for a change, tell Tacitus to undo it. Tap Got it once you have looked.",
              "since": now - 1800, "read": True},
             {"id": "mail-service", "level": "warn", "title": "Outlook is not answering",
              "line": "Outlook is not answering, so mail is not read for now.",
              "todo": "Nothing to do. Tacitus keeps trying, and the light clears when Outlook answers again.",
              "since": now - 7200, "read": False}]
    return {"level": "warn", "line": "2 things need a look", "conditions": conds, "history": hist, "news": 1,
            "as_of": now}


# The font a run draws with, for a layout another machine's fonts break (os.environ WEBUI_FONT).
FONT = """;document.addEventListener('DOMContentLoaded', () => { const s = document.createElement('style');
  s.textContent = `html, body, button, input, textarea, select { font-family: ${%s} !important; }`; document.head.append(s); });"""


def size_id(size) -> str:
    w, h, kb = size
    return f"{w}x{h}" + (f"-kb{kb}" if kb else "")


def touch(size) -> bool:
    return tuple(size[:2]) not in DESKTOP or bool(size[2])


def seed(stub) -> None:
    """The made-up data that reaches the edges (module doc)."""
    import webui_stub_server as W
    for name in PROJECTS:
        stub.add_room(name)
    t = stub.add(W.MAIN, LONG_TITLE, author="owner", at=None)
    stub.add(W.MAIN, "Here is the plan, session by session.", thread_key=t["thread_key"])
    ask = stub.add(W.ROOM, LONG_ASK, author="owner")
    stub.add(W.ROOM, "\n\n".join(f"Note {i}: the sensor on the north ridge read a steady value through the "
                                 f"night and the battery held." for i in range(1, 41)), thread_key=ask["thread_key"])
    stub.add(W.DIGEST, ":newspaper: Your morning digest: two worth a look.")
    # Everything's list holds the long project's thread, woken by a reply: its tag, the header's and Recent's.
    import time
    long_room = room_of(stub, LONG_PROJECT)
    woke = stub.add(long_room, LONG_ASK + " for the long project", author="owner", at=time.time() - 2 * 86400)
    stub.add(long_room, "One more note on it this morning.", thread_key=woke["thread_key"], at=time.time() - 3600)
    for i in range(1, 15):  # enough topics that Earlier's list must scroll
        for ch in (W.MAIN, W.ROOM):
            t = stub.add(ch, f"Topic {i:02d}: a question about the plan for week {i}", author="owner")
            stub.add(ch, f"An answer about week {i}.", thread_key=t["thread_key"])


def open_app(app, size, scheme="light", **kw):
    """(page, stub, errors): the app on Home at `size` on the edge data, the
    keyboard's visual viewport faked on a touch screen."""
    import webui_stub_server as W
    w, h, _kb = size
    ctx = {"timezone_id": F.ZONE_NAME, "color_scheme": scheme, **(TOUCH if touch(size) else {})}
    kw.setdefault("home", F.payload("normal", dm=W.DM, main=W.MAIN))
    kw.setdefault("home_src", lambda tz: F.sources("normal", dm=W.DM, main=W.MAIN))
    kw.setdefault("status", status_summary())
    font = os.environ.get("WEBUI_FONT")  # another machine's font (CI's is wider): WEBUI_FONT="DejaVu Sans"
    if font:
        ctx["bypass_csp"] = True
    more = kw.pop("setup", None)  # a test's own data, after the edge data

    def setup(stub):
        seed(stub)
        if more:
            more(stub)
    page, stub, errors = app(viewport={"width": w, "height": h}, context=ctx, setup=setup,
                             init=(FAKE_VIEWPORT if touch(size) else "") + (FONT % json.dumps(font) if font else "") or None, **kw)
    page.wait_for_selector("html[data-placed]", state="attached")
    if touch(size):
        page.evaluate(f"__vv.width = {w}; __vv.height = {h}; dispatchEvent(new Event('resize'))")
    first_drawn(page)
    return page, stub, errors


def room_of(stub, name: str) -> str:
    return next(cid for cid, c in stub.channels.items() if (c.get("project") or {}).get("name") == name)


def go(page, hash_: str) -> None:
    """The address `hash_`, as a link in the app goes there, once drawn."""
    page.evaluate(f"goTo({json.dumps(hash_)})")
    wait_for(lambda: page.evaluate("location.hash") != "" and page.evaluate("S.placed"))
    settled(page)


def talk(page) -> None:
    """Bring chat into view if Today was opened."""
    from playwright.sync_api import expect
    if page.evaluate("$('today-tray').open"):  # one on its way out is closed
        page.locator("#today-close").click()
    expect(page.locator("#composer")).to_be_visible()
    settled(page)


def keyboard_up(page, size, field="#text") -> None:
    """The keyboard comes up for `field`, a field a person can see and tap:
    the window shrinks with it, as on iOS 27. A state with no such field
    fails here (the app counts a field focused in the last second as still
    focused, so the field before it would otherwise stand in)."""
    from playwright.sync_api import expect
    w, _h, kb = size
    expect(page.locator(field)).to_be_visible()
    page.focus(field)
    page.set_viewport_size({"width": w, "height": kb})
    page.evaluate(f"__vv.height = {kb}; __vv.dispatchEvent(new Event('resize'))")
    wait_for(lambda: "kb" in page.evaluate("document.body.className").split())  # a pane's field takes the pane whole too
    expect(page.locator(field)).to_be_focused()
    settled(page)


def status_sheet(page, stub=None, deep: bool = False) -> None:
    """The status sheet open on its history: with `deep`, scrolled to its
    middle with a report's Details open (its text the stub's)."""
    if stub is not None:
        stub.status_details["event:12"] = {"id": "event:12", "log": [], "log_from": "",
                                           "detail": "Reconcile: 12 rows in 3 groups; 2 notes rewritten.\n" * 6}
    page.click("#light-nav")
    page.wait_for_selector("#status[open] #status-history-list > li")
    wait_for(lambda: "news" not in (page.get_attribute("#light-nav", "class") or ""))  # the bot heard the sheet open
    if deep:
        item = page.locator("#status-history-list > li[data-key='event:12']")
        item.scroll_into_view_if_needed()
        item.locator("summary").click()
        page.wait_for_selector("#status-history-list > li[data-key='event:12'] details[open]")
    settled(page)


def reset(page) -> None:
    """Every popover and dialog closed, the pointer off every control, by
    the page's own calls (closing them is what test_webui_popovers checks)."""
    page.evaluate("""() => { document.querySelectorAll('dialog[open]').forEach((d) => d.close());
        if (typeof popClose === 'function') popClose(false);
        if (!document.getElementById('tag-box').hidden) setTag(S.tag);
        closeStrip(); }""")
    page.mouse.move(1, 1)
    settled(page)


# -- the states a person reaches ----------------------------------------------

def states(page, stub, size):
    """(name, a step that reaches it) for each state the size can show (every_state)."""
    import webui_stub_server as W
    w, h, kb = size
    long_room = room_of(stub, LONG_PROJECT)
    long_topic = next(m["thread_key"] for m in stub.messages if m["text"] == LONG_TITLE)
    notes = next(m["thread_key"] for m in stub.messages if m["text"] == LONG_ASK)
    wide, hover = w >= 900 and not touch(size), not touch(size)

    def home():
        go(page, "#/home")

    def hovered():
        main_talk()
        page.hover("#all-rooms")

    def main_talk():
        go(page, f"#/{W.MAIN}")
        talk(page)

    def long_title():
        go(page, f"#/{W.MAIN}/{long_topic}")
        talk(page)

    def project_long():
        go(page, f"#/{long_room}")
        talk(page)

    def notes_half():
        go(page, f"#/{W.ROOM}/{notes}")
        talk(page)
        page.wait_for_selector("#messages .msg >> nth=1")
        page.evaluate("(b => { b.scrollTop = (b.scrollHeight - b.clientHeight) / 2; })($('messages'))")

    def project():
        go(page, f"#/{W.ROOM}")
        talk(page)
        page.wait_for_selector("#messages .trow")

    long_woke = next(m["thread_key"] for m in stub.messages if m["text"] == LONG_ASK + " for the long project")

    def from_everything():
        go(page, "#/home")
        go(page, f"#/{long_room}/{long_woke}")
        talk(page)
        page.wait_for_selector("#thread-proj:not([hidden])")

    def recent():  # where the screen shows it (not under 480px tall)
        main_talk()
        if page.evaluate("Boolean($('recent-all')) && getComputedStyle($('recent')).display !== 'none'"):
            page.click("#recent-all")
            page.wait_for_selector("#recent-all[aria-pressed='true']")

    def search():
        project()
        page.click("#talk-find")
        page.fill("#talk-q", "week 1")
        page.wait_for_selector("#messages .trow")

    def tag():
        main_talk()
        page.click("#tag")
        page.wait_for_selector("#tag-box .sheet-item")

    def more():
        main_talk()
        page.click("#all-rooms")
        page.wait_for_selector("#explorer[open] .ex-row")

    def more_found():
        more()
        page.fill("#ex-q", "project 1")
        page.wait_for_selector("#explorer[open] .ex-row")

    def colour():
        more()
        page.click("#explorer .ex-row.room .ex-menu >> nth=0")
        page.wait_for_selector("#room-menu[open] .swatches")

    def to_read():
        home()
        page.click(".h-read-menu")  # on its folded line, under the action list
        page.wait_for_selector("#room-menu[open]")

    def item():  # an item's thread on the right (on a phone, the whole screen)
        go(page, "#/item/reply%3Aresponse-r2")
        page.wait_for_selector("#item .i-ctx[data-item='reply:response-r2'] [data-part='brief'] p")

    def item_half():
        item()
        page.evaluate("(b => { b.scrollTop = (b.scrollHeight - b.clientHeight) / 2; })($('item-body'))")

    def folds_open():  # every part under the list unfolded
        home()
        page.evaluate("document.querySelectorAll('.h-page details.h-card').forEach((d) => { d.open = true; })")

    def settings(sub=None):
        def step():
            main_talk()
            page.click("#open-settings")
            page.wait_for_selector("#settings[open]")
            if sub:
                page.click(f"#go-{sub}")
                page.wait_for_selector(f"#settings[data-page='{sub}']")
        return step

    def find():
        main_talk()
        page.click("#search-open")
        page.fill("#find-q", "project")
        page.wait_for_selector("#find-list .f-row")

    def offer():
        main_talk()
        page.fill("#text", "Where does the example project stand?")
        page.press("#text", "Enter")
        m = wait_for(lambda: next(x for x in stub.messages if x["text"] == "Where does the example project stand?"))
        go(page, f"#/{W.MAIN}/{m['thread_key']}")
        echoed(page, stub, "Where does the example project stand?")
        page.wait_for_selector("#messages .suggest")

    def strip():
        notes_half()
        page.hover("#messages .msg >> nth=0")
        page.click("#messages .msg >> nth=0 >> .msg-act")
        page.wait_for_selector("#msg-strip")

    def keyed(step, field="#text"):
        def go():
            step()
            keyboard_up(page, size, field)
        return go

    if kb:
        return [("conversation", keyed(main_talk)), ("a project's thread from everything", keyed(from_everything)),
                ("long title", keyed(long_title)),
                ("long project", keyed(project_long)), ("a project's threads", keyed(project)),
                ("long reply halfway", keyed(notes_half)), ("project tag", keyed(tag)),
                ("the project explorer", keyed(more, "#ex-q")), ("an item's thread", keyed(item, "#item-text"))]
    states = [("home", home), ("conversation", main_talk), ("long title", long_title),
              ("long project", project_long), ("a project's threads", project), ("long reply halfway", notes_half),
              ("a project's thread from everything", from_everything), ("recent, narrowed", recent),
              ("search in a conversation", search), ("project tag", tag),
              ("the project explorer", more), ("the explorer, searched", more_found), ("a colour's menu", colour), ("to read's menu", to_read),
              ("settings", settings()), ("settings: notifications", settings("notify")),
              ("settings: home", settings("home")), ("settings: models", settings("routing")),
              ("settings: transcripts", settings("transcripts")), ("find", find),
              ("an item's thread", item), ("an item's thread halfway", item_half), ("the parts under the list unfolded", folds_open)]
    if hover:
        states += [("the control hovered", hovered), ("message options", strip)]
    states.append(("the move offer", offer))  # last: its topic becomes the newest
    return states


def one_list_sources(tz=""):
    """The edge data's sources as one list reads them (WebFrontend.one_list,
    on wherever Home runs): an opened item takes a note, so it has its box."""
    import webui_stub_server as W
    got = F.sources("normal", dm=W.DM, main=W.MAIN)
    got.one_list = True
    return got


def every_state(app, size) -> tuple[list[str], list]:
    """At `size`, on the edge data with every Settings page there: each of
    `states` reached in turn from the last, every popover closed first, and
    with the keyboard up the screen given back to it whole. The breaks of
    RULES, each named by its state, and the page's errors."""
    page, stub, errors = open_app(app, size, settings=True, push=True, home_src=one_list_sources,
                                  transcripts={"folders": [{"path": "~/Documents/Zoom", "problem": ""}], "auto_import": False})
    found = []
    for name, step in states(page, stub, size):
        reset(page)
        if size[2]:
            page.set_viewport_size({"width": size[0], "height": size[1]})
            page.evaluate(f"document.activeElement.blur(); __vv.height = {size[1]}; __vv.dispatchEvent(new Event('resize'))")
        try:
            step()
        except AssertionError as e:  # the state a step could not reach, by name
            raise AssertionError(f"[{name}] at {size_id(size)}: {e}") from e
        found += [f"[{name}] {v}" for v in violations(page)]
    return found, errors


# -- the rules, in the page -------------------------------------------------

RULES = r"""() => {
  const out = new Set();
  const say = (rule, msg) => out.add(`${rule}: ${msg}`);
  const vv = window.visualViewport;
  const VW = { l: 0, t: vv ? vv.offsetTop : 0, r: innerWidth,
    b: vv && vv.height > 0 ? Math.min(innerHeight, vv.offsetTop + vv.height) : innerHeight };
  const CONTROLS = 'button, a[href], input:not([type=hidden]):not([type=file]), textarea, select, summary, [role=option], label.toggle';
  const cs = (el, p) => getComputedStyle(el, p);
  const label = (el) => {
    if (!el || !el.tagName) return '?';
    let s = el.tagName.toLowerCase();
    if (el.id) s += '#' + el.id; else if (el.classList.length) s += '.' + [...el.classList].slice(0, 2).join('.');
    const t = (el.getAttribute('aria-label') || el.placeholder || el.textContent || '').trim().replace(/\s+/g, ' ').slice(0, 28);
    return t ? `${s} "${t}"` : s;
  };
  const R = (el) => { const r = el.getBoundingClientRect(); return { l: r.left, t: r.top, r: r.right, b: r.bottom }; };
  const cut = (a, b) => ({ l: Math.max(a.l, b.l), t: Math.max(a.t, b.t), r: Math.min(a.r, b.r), b: Math.min(a.b, b.b) });
  const none = (a, e = 0.5) => a.r - a.l <= e || a.b - a.t <= e;
  const inner = (el) => { const r = R(el), s = cs(el);
    return { l: r.l + parseFloat(s.borderLeftWidth), t: r.t + parseFloat(s.borderTopWidth),
      r: r.r - parseFloat(s.borderRightWidth), b: r.b - parseFloat(s.borderBottomWidth) }; };
  const modal = (el) => el.tagName === 'DIALOG' && el.open && el.matches(':modal');
  const scrollsOn = (el, ax) => { const s = cs(el), o = ax === 'x' ? s.overflowX : s.overflowY;
    return /auto|scroll/.test(o) && (ax === 'x' ? el.scrollWidth > el.clientWidth + 1 : el.scrollHeight > el.clientHeight + 1); };
  const scrolls = (el) => scrollsOn(el, 'x') || scrollsOn(el, 'y');
  const seen = (el) => { const s = cs(el); return s.visibility === 'visible' && +s.opacity > 0.05; };
  // The ancestors whose overflow clips `el`, nearest first: an absolute box skips those under its containing block.
  function clippers(el) {
    const list = [];
    let cur = el, skip = false;
    for (let a = el.parentElement; a && a !== document.body && a !== document.documentElement; a = a.parentElement) {
      const p = cs(cur).position;
      if (p === 'fixed' || modal(cur)) return list;
      if (p === 'absolute') skip = true;
      const s = cs(a);
      const cb = s.position !== 'static' || s.transform !== 'none' || s.containerType !== 'normal' || /layout|paint|strict|content/.test(s.contain);
      if (skip && !cb) continue;
      skip = false;
      if (s.overflowX !== 'visible' || s.overflowY !== 'visible') list.push(a);
      cur = a;
    }
    return list;
  }
  const parse = (c) => {
    let m = /rgba?\(([\d.]+)[, ]+([\d.]+)[, ]+([\d.]+)(?:[, /]+([\d.]+%?))?/.exec(c);
    if (m) return [+m[1], +m[2], +m[3], m[4] === undefined ? 1 : m[4].endsWith('%') ? parseFloat(m[4]) / 100 : +m[4]];
    m = /color\(srgb ([\d.e-]+) ([\d.e-]+) ([\d.e-]+)(?: \/ ([\d.]+%?))?/.exec(c);
    if (m) return [m[1] * 255, m[2] * 255, m[3] * 255, m[4] === undefined ? 1 : m[4].endsWith('%') ? parseFloat(m[4]) / 100 : +m[4]];
    return [0, 0, 0, 0];
  };
  const lum = ([r, g, b]) => [r, g, b].map((v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; })
    .reduce((s, v, i) => s + v * [0.2126, 0.7152, 0.0722][i], 0);
  const contrast = (a, b) => { const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p); return (x + 0.05) / (y + 0.05); };
  // An element's own fill, and the fill a person sees behind it (the first opaque one up its ancestors).
  const fill = (el) => parse(cs(el).backgroundColor);
  const under = (el) => { for (let a = el; a; a = a.parentElement) { const f = fill(a); if (f[3] >= 0.98) return f; } return [255, 255, 255, 1]; };
  const opaque = (el) => fill(el)[3] >= 0.98 || cs(el).backgroundImage !== 'none';
  // In a sticky box inside the scroller `sc`: its own header, which what scrolls in `sc` passes under.
  const stuckIn = (el, sc) => { for (let a = el; a && a !== sc; a = a.parentElement) if (cs(a).position === 'sticky') return true; return false; };

  // The controls a person can see, each with the part of it the screen shows and what covers it.
  const controls = [];
  for (const el of document.querySelectorAll(CONTROLS)) {
    const r = R(el);
    if (r.r - r.l < 1 || r.b - r.t < 1 || !seen(el) || el.closest('[inert]')) continue;
    let vis = r, gone = false;
    const cuts = [];
    const cs_ = clippers(el);
    for (const a of cs_) {
      const ir = inner(a), part = cut(vis, ir), v = vis; // what the nearer clippers left of it
      if (none(part)) { gone = true; break; }
      vis = part;
      for (const [side, d, ax] of [['left', ir.l - v.l, 'x'], ['right', v.r - ir.r, 'x'], ['top', ir.t - v.t, 'y'], ['bottom', v.b - ir.b, 'y']]) {
        if (d <= 1.5) continue;
        const room = ax === 'x' ? a.clientWidth >= r.r - r.l - 1 : a.clientHeight >= r.b - r.t - 1; // it can show the whole control
        if (!(scrollsOn(a, ax) && room)) cuts.push(`${label(el)} is cut at its ${side} by ${label(a)}`);
      }
    }
    vis = cut(vis, VW);
    if (gone || none(vis, 8)) continue; // gone, or a sliver at a scroller's edge: nothing a person aims at
    const sc = cs_.find((a) => scrolls(a));
    for (const [side, d] of [['left', VW.l - r.l], ['right', r.r - VW.r], ['top', VW.t - r.t], ['bottom', r.b - VW.b]]) {
      if (d > 1.5 && !sc) cuts.push(`${label(el)} runs ${Math.round(d)}px past the screen's ${side}`);
    }
    // the corners a little in, past a rounded corner's curve, where nothing of the control is drawn to hit
    const rad = parseFloat(cs(el).borderTopLeftRadius) || 0, ix = Math.min((vis.r - vis.l) / 2, Math.max(2, rad * 0.35 + 2)),
      iy = Math.min((vis.b - vis.t) / 2, Math.max(2, rad * 0.35 + 2));
    const xs = [vis.l + ix, (vis.l + vis.r) / 2, vis.r - ix], ys = [vis.t + iy, (vis.t + vis.b) / 2, vis.b - iy];
    let own = 0;
    const over = new Set();
    for (const x of xs) for (const y of ys) {
      const hit = document.elementFromPoint(x, y);
      if (!hit) continue;
      if (hit === el || el.contains(hit) || hit.contains(el)) own++; else over.add(hit);
    }
    if (!own) continue; // wholly under something (a dialog, a popover): not seen
    cuts.forEach((m) => say('clipped', m));
    controls.push({ el, vis, sc });
    for (const hit of over) {
      if (sc && (!sc.contains(hit) || stuckIn(hit, sc))) continue; // it scrolls under an overlay above its scroller, or under its header
      const who = hit.closest(CONTROLS) || hit;
      say('overlap', `${label(el)} is partly under ${label(who)}`);
    }
  }
  for (let i = 0; i < controls.length; i++) for (let j = i + 1; j < controls.length; j++) {
    const a = controls[i], b = controls[j];
    if (a.el.contains(b.el) || b.el.contains(a.el)) continue;
    const c = cut(a.vis, b.vis);
    if (c.r - c.l <= 2 || c.b - c.t <= 2) continue;
    if ((a.sc && !a.sc.contains(b.el)) || (b.sc && !b.sc.contains(a.el))) continue;
    if (a.sc && a.sc === b.sc && stuckIn(a.el, a.sc) !== stuckIn(b.el, b.sc)) continue; // one scrolls under the other's header
    say('overlap', `${label(a.el)} and ${label(b.el)} share pixels`);
  }

  // Overlays: whatever is drawn over a scroller is opaque and above it.
  const scrollers = [...document.querySelectorAll('*')].filter((el) => scrolls(el) && seen(el) && !none(cut(R(el), VW)));
  const lifted = [...document.querySelectorAll('*')].filter((el) => { const p = cs(el).position;
    return (p === 'absolute' || p === 'fixed' || p === 'sticky' || modal(el)) && seen(el) && !none(R(el), 1); });
  for (const s of scrollers) {
    const box = cut(inner(s), VW);
    for (const e of lifted) {
      if (e.contains(s) || (s.contains(e) && cs(e).position !== 'sticky') || e.classList.contains('scrim')) continue; // a sticky heading in it counts; a scrim dims by design
      const o = clippers(e).reduce((v, a) => cut(v, inner(a)), cut(R(e), box)); // the part its own scroller shows
      if (none(o, 2)) continue;
      const hit = document.elementFromPoint((o.l + o.r) / 2, (o.t + o.b) / 2);
      if (!hit || !e.contains(hit)) {
        const topLayer = (x) => Boolean(x.closest && [...document.querySelectorAll('dialog[open]')].some((d) => modal(d) && d.contains(x)));
        if (hit && s.contains(hit) && !(topLayer(s) && !topLayer(e)) && !e.contains(hit) && !hit.contains(e) && cs(e).pointerEvents !== 'none')
          say('overlay', `${label(hit)} in ${label(s)} draws over ${label(e)}`);
        continue;
      }
      if (!opaque(e) && !(e.children.length === 1 && opaque(e.children[0])))
        say('overlay', `${label(e)} over ${label(s)} is see-through (fill ${fill(e).map((v, i) => (i < 3 ? Math.round(v) : v.toFixed(2))).join(',')})`);
    }
  }

  // Popovers and dialogs.
  const pops = [...document.querySelectorAll('dialog[open], #tag-box, #msg-strip, .popover')].filter((p) => !p.hidden && seen(p) && !none(R(p), 1));
  for (const p of pops) {
    const r = R(p);
    for (const [side, d] of [['left', VW.l - r.l], ['right', r.r - VW.r], ['top', VW.t - r.t], ['bottom', r.b - VW.b]])
      if (d > 1) say('popover', `${label(p)} runs ${Math.round(d)}px past the screen's ${side}`);
    const s = cs(p), bg = under(p);
    const edge = ['Top', 'Right', 'Bottom', 'Left'].some((k) => parseFloat(s[`border${k}Width`]) >= 1
      && contrast(parse(s[`border${k}Color`]), bg) >= 1.25 && parse(s[`border${k}Color`])[3] > 0.5);
    const scrim = modal(p) ? parse(cs(p, '::backdrop').backgroundColor)[3] >= 0.15
      : [...document.querySelectorAll('.scrim')].some((x) => !x.hidden && seen(x) && !none(R(x)));
    if (!edge && !scrim) say('popover', `${label(p)} has no edge a person can see (no border that stands out, no scrim)`);
    if (!opaque(p) && !(p.children.length === 1 && opaque(p.children[0]))) say('popover', `${label(p)} is see-through`);
    let parts = [...p.children];
    if (parts.length === 1 && parts[0].children.length > 1) parts = [...parts[0].children];
    // A sticky header over a popover that scrolls is an overlay (the rule above checks it is opaque), not a part beside the rest.
    parts = parts.filter((c) => seen(c) && !c.hidden && !['absolute', 'fixed'].includes(cs(c).position)
      && !(cs(c).position === 'sticky' && scrollsOn(p, 'y')) && !none(R(c), 1));
    const pin = inner(p);
    for (let i = 0; i < parts.length; i++) {
      const a = R(parts[i]);
      if (!scrollsOn(p, 'y') && (a.b > pin.b + 1.5 || a.t < pin.t - 1.5) && cs(p).overflowY !== 'visible')
        say('popover', `${label(p)} cuts its part ${label(parts[i])}`);
      for (let j = i + 1; j < parts.length; j++) {
        const c = cut(a, R(parts[j]));
        if (c.r - c.l > 1 && c.b - c.t > 1) say('popover', `${label(p)}: its parts ${label(parts[i])} and ${label(parts[j])} overlap`);
      }
    }
    // A popover that covers most of a scroller dims the rest of it: nothing of the scroller shows beside it undimmed.
    if (!modal(p)) for (const sc of scrollers) {
      if (sc.contains(p) || p.contains(sc)) continue;
      const box = cut(inner(sc), VW), o = cut(r, box);
      if (none(o) || (o.r - o.l) * (o.b - o.t) < 0.4 * (box.r - box.l) * (box.b - box.t)) continue;
      let bare = 0;
      for (let y = box.t + 1; y < box.b; y += 3) for (let x = box.l + 1; x < box.r; x += 24) {
        if (x >= r.l && x <= r.r && y >= r.t && y <= r.b) continue;
        const hit = document.elementFromPoint(x, y);
        if (hit && sc.contains(hit)) bare++;
      }
      if (bare) say('popover', `${label(p)} covers most of ${label(sc)} and leaves the rest undimmed`);
    }
  }

  // The top row's control: whole inside its row and the screen, its name with room for a word; a picked project's
  // colour under the row; in the open Projects menu at most one row is marked, and it is the one the control names.
  const ctl = document.getElementById('all-rooms'), bar = document.getElementById('channels'), name = document.getElementById('talk-name');
  const ctlAt = ctl && cut(R(ctl), VW), ctlHit = ctlAt && !none(ctlAt) && document.elementFromPoint((ctlAt.l + ctlAt.r) / 2, (ctlAt.t + ctlAt.b) / 2);
  if (ctl && seen(ctl) && ctlHit && ctl.contains(ctlHit)) { // the control as a person sees it, not under a dialog
    const c = R(ctl), b = R(bar);
    if (c.l < b.l - 1 || c.r > b.r + 1 || c.t < b.t - 1 || c.b > b.b + 1 || c.r > VW.r + 1) say('place', `${label(ctl)} is not whole inside the top row`);
    if (name.clientWidth < 40) say('place', `the control's name is ${name.clientWidth}px wide`);
    if (document.body.classList.contains('lensed') && !/inset/.test(cs(bar).boxShadow)) say('place', 'a project is picked and the top row has no line in its colour');
  }
  const menu = document.getElementById('explorer');
  if (menu && menu.open && name) {
    const titles = (sel) => [...menu.querySelectorAll(sel)].map((r) => r.querySelector('.f-title').firstChild.textContent);
    const cur = titles('.ex-row[aria-current]');
    if (cur.length > 1 || (cur.length === 1 && cur[0] !== name.textContent) || (!cur.length && titles('.ex-row').includes(name.textContent)))
      say('place', `the menu marks ${JSON.stringify(cur)} while the control says "${name.textContent}"`);
  }
  return [...out];
}"""


def violations(page) -> list[str]:
    """Each break of RULES once the page has settled: asked again for a
    moment while any shows, so a screen still moving (a dialog fading in, a
    resize's second layout) answers as it comes to rest."""
    settled(page)
    seen = {"last": []}

    def clean():
        seen["last"] = page.evaluate(RULES)
        return not seen["last"]
    try:
        wait_for(clean, 1.5)
    except AssertionError:
        pass
    return seen["last"]
